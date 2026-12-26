import asyncio
import json
import time
from pathlib import Path
from memory import Memory, mount_memory, attach, candidate
from typing import Annotated

import httpx
from hardware import Monitor
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import Field

from provider import Provider
from providers import ProviderError, Providers
from budget import reserves
from router import Classifier, Rules, describe, resolve
from roles import Key, Role, Routing, save_settings, settings
from tasks import context, link
from sessions import Pool
from scheduler import Scheduler
from storage import Policy, Preferences, Store, Strict

ID = Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]


class Chat(Strict):
    chat: ID
    temporary: bool = False
    project: str = Field("", pattern=r"^(?:[a-f0-9-]{36})?$")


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
    role: Role | None = None
    override: Key | None = None
    parent: ID | None = None
    task: ID | None = None


class Manager:
    def __init__(self, store: Store, provider: Provider | Providers, classifier: Classifier | None = None):
        self.classifier = classifier or Rules()
        self.monitor = Monitor()
        self.store = store
        self.memory = Memory(store) if store.v3 else None
        self.provider = provider
        self.pool = Pool(self.monitor, store.policy())
        from permission_gate import Gate
        from tool_registry import Registry
        self.gate = Gate(Registry(), store.db)
        self.scheduler = Scheduler(self.pool)
        self.jobs = {}
        self.temporary = {}
        self.lab = None

    def transcript(self, req, create=False):
        if req.temporary:
            if req.project or self.store.history(req.chat):
                raise HTTPException(409)
            if create and req.chat not in self.temporary:
                if len(self.temporary)>=8:
                    raise HTTPException(409)
                self.temporary[req.chat] = Store(Path(":memory:"))
                self.temporary[req.chat].db.execute("PRAGMA temp_store=MEMORY")
            return self.temporary.get(req.chat)
        if req.chat in self.temporary:
            raise HTTPException(409)
        if self.memory:
            row = self.store.db.execute("SELECT project FROM conversations WHERE id=?",(req.chat,)).fetchone()
            if (row and row[0]!=req.project) or not self.store.db.execute(
                    "SELECT 1 FROM projects WHERE id=?",(req.project,)).fetchone():
                raise HTTPException(409)
        elif req.project:
            raise HTTPException(409)
        return self.store

    def forget_temporary(self, req):
        if not req.temporary or any(chat == req.chat for chat,_ in self.jobs.values()):
            raise HTTPException(409)
        if self.lab and req.chat in self.temporary:
            self.lab.forget(req.chat)
        session = self.temporary.pop(req.chat,None)
        if session:
            session.db.close()
        return {"closed":True}

    async def cancel(self, req: Cancel):
        return self.interrupt(req.id)

    def interrupt(self, uid):
        job = self.jobs.get(uid)
        if job:
            self.gate.end(uid)
            job[1].set()
        return {"found": bool(job)}

    async def generate(self, req: Send):
        if req.id in self.jobs or any(chat == req.chat for chat, _ in self.jobs.values()):
            raise HTTPException(409)
        self.transcript(req,create=True)
        config = settings(self.store)
        stop = asyncio.Event()
        from permission_gate import Scope
        self.gate.begin(Scope(req.project, req.id, req.id, req.temporary))
        self.jobs[req.id] = (req.chat, stop)

        async def events():
            queue = asyncio.Queue()
            task = asyncio.create_task(self.run(req, queue, config))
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
                self.gate.end(req.id)
                self.jobs.pop(req.id, None)
                queue.put_nowait(None)

        return StreamingResponse(events(), media_type="application/x-ndjson")

    async def run(self, req, queue, config):
        emit = queue.put_nowait
        answer, status, metrics = "", "error", {}
        error = None
        started = False
        session = None
        try:
            async with asyncio.timeout(240):
                transcript = self.transcript(req)
                history = transcript.history(req.chat)
                route, required = link(history, req.parent, req.id)
                if req.parent:
                    task = next(r["metrics"].get("task") for r in history if r["id"]==req.parent)
                    if task:
                        if not self.store.db.execute("SELECT 1 FROM used_notes WHERE turn=? AND note=?",
                                                     (req.parent,task)).fetchone():
                            raise ProviderError("Задача изменилась. Выберите её заново и отправьте новый запрос.")
                        if req.task and req.task!=task:
                            raise ProviderError("Нельзя менять задачу при передаче. Начните отдельный запрос.")
                        req = req.model_copy(update={"task":task})
                if req.task and (req.temporary or not self.memory or not self.memory.options().enabled):
                    raise ProviderError("Для продолжения задачи включите использование памяти.")
                start_route = time.perf_counter()
                if req.role:
                    role, why = req.role, "Выбор пользователя"
                elif req.parent:
                    role, why = "review", "Передача на проверку"
                elif config.automatic:
                    previous = next((r["metrics"].get("route", {}).get("role", "chat")
                                     for r in reversed(history) if r["status"] == "done"), "chat")
                    role, why = await self.classifier.classify(req.text, previous)
                else:
                    role, why = config.manual, "Ручной режим"
                decision, adapter, model, placement, cost = await resolve(
                    self.provider, self.pool, config, req.preferences, role, req.override)
                prefs = req.preferences.model_copy(update={"model": decision.model})
                req = req.model_copy(update={"preferences": prefs})
                question = self.lab.context(req) if self.lab else req.text
                messages, skipped, included = context(prefs, history, question, role, required)
                route.update(role=role, key=prefs.model, engine=model.get("engine"),
                             reason=why + " · " + decision.reason, included=included,
                             ms=round((time.perf_counter()-start_route)*1000, 2))
                metrics["route"] = route
                waiting = any(s.task and s.model["name"] == prefs.model for s in self.pool.sessions.values())
                emit(dict(status="queued" if waiting else "loading", metrics=metrics.copy(),
                          model=model.get("label") or prefs.model))
                session = await self.scheduler.acquire(req, adapter, model, cost, placement, emit)
                if self.lab:
                    current = self.lab.context(req)
                    if current != question:
                        messages, skipped, included = context(prefs, history, current, role, required)
                        route["included"] = included
                metrics["reused"] = session.state == "active"
                metrics["placement"] = placement

                try:
                    notes = attach(self.memory, req, messages, metrics)
                except ValueError:
                    raise ProviderError("Проверьте доступность задачи и проект.") from None
                transcript.begin(req, model.get("label"), metrics, notes)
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
                            transcript.finish(req.id, answer, "running", metrics)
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
                    transcript.finish(req.id, answer, status, metrics)
            finally:
                if session:
                    cleanup = asyncio.create_task(self.pool.finish(session, status == "done"))
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        await cleanup
        suggestion = None
        if status=="done":
            try:
                suggestion = candidate(self.memory,req)
            except Exception:
                suggestion = "failed"
        emit(dict(status=status, error=error, metrics=metrics, suggestion=suggestion))


def mount(api, manager):
    store = manager.store
    mount_memory(api, manager)

    @api.post("/v1/state")
    async def state():
        projects = [dict(p) for p in store.db.execute("SELECT id,title FROM projects WHERE id!='' ORDER BY title")] if store.v3 else []
        return dict(store.snapshot(), taskLab=bool(manager.lab), routing=settings(store),projects=projects,memory=store.v3)

    @api.post("/v1/roles")
    async def configure_roles(req: Routing):
        try:
            if req.mode == "multiple":
                for role, name in req.assignments.items():
                    await describe(manager.provider, name, role)
                for name in set(req.allowed) - set(req.assignments.values()):
                    await describe(manager.provider, name, "chat")
        except ProviderError as exc:
            return dict(error=str(exc))
        except Exception:
            return dict(error="Модель недоступна. Проверьте движок и назначение.")
        save_settings(store, req)
        return dict(routing=req)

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
        transcript = manager.transcript(req)
        return transcript.history(req.chat) if transcript else []

    @api.post("/v1/endTemporary")
    async def end_temporary(req: Chat):
        return manager.forget_temporary(req)

    @api.post("/v1/save")
    async def save(req: Preferences):
        store.save(req)

    def edit(req, title=None):
        if req.temporary or manager.transcript(req) is not store:
            raise HTTPException(409)
        chat = req.chat
        if any(active == chat for active, _ in manager.jobs.values()):
            raise HTTPException(409)
        store.edit(chat, title)
        if manager.lab and title is None:
            manager.lab.forget(chat)

    @api.post("/v1/rename")
    async def rename(req: Rename):
        edit(req, req.title)

    @api.post("/v1/delete")
    async def remove(req: Chat):
        edit(req)

    api.post("/v1/send")(manager.generate)
    api.post("/v1/cancel")(manager.cancel)

