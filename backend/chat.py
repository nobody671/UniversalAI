import asyncio
import json
import time
from typing import Annotated

import httpx
from hardware import Monitor
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import Field

from provider import Provider
from providers import ProviderError, Providers
from budget import estimate, reserves
from sessions import Pool
from scheduler import Scheduler
from storage import Policy, Preferences, Store, Strict, pack

ID = Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]


class Chat(Strict):
    chat: ID


class Rename(Chat):
    title: str = Field(min_length=1, max_length=80)


class Cancel(Strict):
    id: ID


class ModelQuery(Strict):
    name: str = Field(min_length=1, max_length=160)


class Send(Chat):
    id: ID
    text: str = Field(min_length=1, max_length=16000)
    preferences: Preferences


class Manager:
    def __init__(self, store: Store, provider: Provider | Providers):
        self.monitor = Monitor()
        self.store = store
        self.provider = provider
        self.pool = Pool(self.monitor, store.policy())
        self.scheduler = Scheduler(self.pool)
        self.jobs = {}

    async def cancel(self, req: Cancel):
        return self.interrupt(req.id)

    def interrupt(self, uid):
        job = self.jobs.get(uid)
        if job:
            job[1].set()
        return {"found": bool(job)}

    async def generate(self, req: Send):
        if req.id in self.jobs or any(chat == req.chat for chat, _ in self.jobs.values()):
            raise HTTPException(409)
        stop = asyncio.Event()
        self.jobs[req.id] = (req.chat, stop)

        async def events():
            queue = asyncio.Queue()
            task = asyncio.create_task(self.run(req, queue))
            signal = asyncio.create_task(stop.wait())
            watcher = asyncio.create_task(supervise(task, signal, queue))
            try:
                while True:
                    event = await queue.get()
                    if event is None:
                        return
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            finally:
                stop.set()
                await asyncio.gather(watcher, return_exceptions=True)

        async def supervise(task, signal, queue):
            try:
                await asyncio.wait([task, signal], return_when=asyncio.FIRST_COMPLETED)
                if not task.done():
                    task.cancel()
                await task
            except asyncio.CancelledError:
                queue.put_nowait({"status": "cancelled"})
            except Exception:
                queue.put_nowait({"status": "error", "error": "Ошибка сохранения или запуска"})
            finally:
                signal.cancel()
                self.jobs.pop(req.id, None)
                queue.put_nowait(None)

        return StreamingResponse(events(), media_type="application/x-ndjson")

    async def run(self, req, queue):
        emit = queue.put_nowait
        prefs = req.preferences
        waiting = any(s.task and s.model["name"] == prefs.model for s in self.pool.sessions.values())
        emit({"status": "queued" if waiting else "loading"})
        answer, status, metrics = "", "error", {}
        error = None
        started = False
        session = None
        try:
            async with asyncio.timeout(240):
                messages, skipped = pack(prefs, self.store.history(req.chat), req.text)
                adapter = self.provider.resolve(prefs.model) if isinstance(self.provider, Providers) else self.provider
                model = next((m for m in await adapter.models() if m["name"] == prefs.model), None)
                if not model:
                    raise ProviderError(getattr(adapter, "unavailable", None) or "Локальная модель недоступна. Обновите источник и выбор.")
                if model.get("blocked"):
                    raise ProviderError(model["blocked"])
                if hasattr(adapter, "details"):
                    model.update(await adapter.details(prefs.model))
                if model.get("context") and prefs.context > model["context"]:
                    raise ProviderError("Размер контекста превышает предел модели.")
                placement = prefs.placement if model.get("external") else "cpu"
                if getattr(adapter, "dynamic", False):
                    stats = await self.monitor.sample()
                    placement = "dynamic" if stats["gpu"] is not None else "cpu"
                cost = estimate(model, prefs.context, placement)
                session = await self.scheduler.acquire(req, adapter, model, cost, placement, emit)
                metrics["reused"] = session.state == "active"
                metrics["placement"] = placement

                self.store.begin(req, model.get("label"))
                started = True
                metrics["skipped"] = skipped
                start = time.perf_counter()
                checkpoint = start
                async for part in session.worker.stream(prefs.model, messages, prefs.context, placement):
                    if part.get("delta"):
                        if not answer:
                            session.state = "active"
                            metrics["first"] = round(time.perf_counter() - start, 3)
                        answer += part["delta"]
                        if len(answer) > 65536:
                            raise RuntimeError()
                        if time.perf_counter() - checkpoint > 1:
                            self.store.finish(req.id, answer, "running", metrics)
                            checkpoint = time.perf_counter()
                        emit(dict(status="streaming", delta=part["delta"], metrics=metrics.copy()))
                    elif part.get("done") and answer:
                        metrics.update(part)
                        status = "done"
                if status != "done":
                    error = "Движок не вернул текст"
        except asyncio.CancelledError:
            status = "cancelled"
        except ProviderError as exc:
            status, error = "error", str(exc)
        except (TimeoutError, httpx.TimeoutException):
            error = "Истекло время ожидания модели"
        except (httpx.HTTPError, json.JSONDecodeError):
            error = "Нет связи с движком или повреждён ответ"
        except ValueError as exc:
            error = str(exc) if str(exc).startswith(("Локальная", "Сократите", "Недостаточно", "Размер", "Нужна")) else "Некорректный ответ"
        except Exception:
            error = "Ошибка движка или локального хранилища"
        finally:
            try:
                if started:
                    self.store.finish(req.id, answer, status, metrics)
            finally:
                if session:
                    cleanup = asyncio.create_task(self.pool.finish(session, status == "done"))
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        await cleanup
        emit(dict(status=status, error=error, metrics=metrics))


def mount(api, manager):
    store = manager.store

    @api.post("/v1/state")
    async def state():
        return store.snapshot()

    @api.post("/v1/models")
    async def models():
        stats = await manager.monitor.sample()
        try:
            rows = await manager.provider.models()
            for session in manager.pool.sessions.values():
                for row in rows:
                    if row["name"] == session.model["name"]:
                        row.update(loaded=session.state in ("idle", "active"), vram=session.vram)
            states = getattr(manager.provider, "states", {})
            return dict(resources=stats, models=rows, engines=states,
                        available=not states or "Доступен" in states.values())
        except Exception:
            return dict(resources=stats, models=[], available=False)

    @api.post("/v1/resources")
    async def report():
        stats = await manager.monitor.sample()
        pool = manager.pool
        policy = pool.policy
        now = time.monotonic()
        sessions = [dict(id=s.uid, title=s.model.get("label") or s.model["name"],
                         state=s.state, task=s.task, placement=s.placement, context=s.context,
                         cost=s.cost, vram=s.vram, engine=s.model.get("engine"),
                         remaining=max(0, round(policy.seconds - now + s.touched))
                         if s.state == "idle" and policy.retention == "timer" else None)
                    for s in pool.sessions.values()]
        waiting = [dict(id=uid, title=t.title, reason=t.reason, seconds=round(now-t.created))
                   for uid, t in manager.scheduler.waiting.items()]
        return dict(stats=stats, age=round(now-stats["measured"], 1), guard=reserves(stats),
                    sessions=sessions, waiting=waiting, policy=store.policy(), effective=policy,
                    notice=pool.notice, reserved=pool.total())

    @api.post("/v1/policy")
    async def configure(req: Policy):
        async with manager.pool.lock:
            store.save_policy(req)
            manager.pool.policy = req.effective()
        await manager.pool.maintain()
        return req

    @api.post("/v1/release")
    async def unload(req: Cancel):
        return {"released": await manager.pool.release(req.id)}

    @api.post("/v1/details")
    async def details(req: ModelQuery):
        try:
            return await manager.provider.details(req.name)
        except Exception:
            raise HTTPException(503) from None

    @api.post("/v1/history")
    async def history(req: Chat):
        return store.history(req.chat)

    @api.post("/v1/save")
    async def save(req: Preferences):
        store.save(req)

    def edit(chat, title=None):
        if any(active == chat for active, _ in manager.jobs.values()):
            raise HTTPException(409)
        store.edit(chat, title)

    @api.post("/v1/rename")
    async def rename(req: Rename):
        edit(req.chat, req.title)

    @api.post("/v1/delete")
    async def remove(req: Chat):
        edit(req.chat)

    api.post("/v1/send")(manager.generate)
    api.post("/v1/cancel")(manager.cancel)

