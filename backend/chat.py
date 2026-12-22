import asyncio
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Annotated

import httpx
import psutil
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import Field

from provider import Provider
from storage import Preferences, Store, Strict, pack

ID = Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]


class Chat(Strict):
    chat: ID


class Rename(Chat):
    title: str = Field(min_length=1, max_length=80)


class Cancel(Strict):
    id: ID


class Send(Chat):
    id: ID
    text: str = Field(min_length=1, max_length=16000)
    preferences: Preferences


def resources():
    ram = psutil.virtual_memory()
    data = dict(ram=ram.available, total=ram.total, gpu=None)
    try:
        exe = Path(os.environ["SystemRoot"]) / "System32/nvidia-smi.exe"
        result = subprocess.run([str(exe), "--query-gpu=memory.free,memory.total,utilization.gpu",
                                 "--format=csv,noheader,nounits"], capture_output=True,
                                timeout=2, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        free, total, load = map(int, result.stdout.splitlines()[0].split(b","))
        data.update(gpu=free * 2**20, gpuTotal=total * 2**20, load=load)
    except (OSError, KeyError, AttributeError, IndexError, ValueError, subprocess.SubprocessError):
        pass
    return data


def admit(model, stats, context):
    budget = stats["ram"] - 2**30 + max(0, (stats["gpu"] or 0) - 768 * 2**20)
    if stats["ram"] < 2**30 or budget < model["size"] + context * 262144 + 512 * 2**20:
        raise ValueError("Недостаточно свободной памяти. Закройте лишние приложения.")


class Manager:
    def __init__(self, store: Store, provider: Provider):
        self.store = store
        self.provider = provider
        self.slot = asyncio.Lock()
        self.jobs = {}

    async def cancel(self, req: Cancel):
        job = self.jobs.get(req.id)
        if job:
            job[1].set()
        return {"found": bool(job)}

    async def generate(self, req: Send):
        if req.id in self.jobs or any(chat == req.chat for chat, _ in self.jobs.values()):
            raise HTTPException(409)
        if len(self.jobs) >= 3:
            raise HTTPException(429)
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
        if self.slot.locked():
            emit({"status": "queued"})
        async with self.slot:
            emit({"status": "loading"})
            prefs = req.preferences
            answer, status, metrics = "", "error", {}
            error = None
            started = False
            try:
                async with asyncio.timeout(240):
                    messages, skipped = pack(prefs, self.store.history(req.chat), req.text)
                    model = next((m for m in await self.provider.models() if m["name"] == prefs.model), None)
                    if not model:
                        raise ValueError("Локальная модель недоступна")
                    admit(model, await asyncio.to_thread(resources), prefs.context)
                    self.store.begin(req)
                    started = True
                    metrics["skipped"] = skipped
                    start = time.perf_counter()
                    async for part in self.provider.stream(prefs.model, messages, prefs.context):
                        if part.get("delta"):
                            if not answer:
                                metrics["first"] = round(time.perf_counter() - start, 3)
                            answer += part["delta"]
                            if len(answer) > 65536:
                                raise RuntimeError()
                            emit(dict(status="streaming", delta=part["delta"], metrics=metrics.copy()))
                        elif part.get("done") and answer:
                            metrics.update(part)
                            status = "done"
                    if status != "done":
                        error = "Движок не вернул текст"
            except asyncio.CancelledError:
                status = "cancelled"
            except (TimeoutError, httpx.TimeoutException):
                error = "Истекло время ожидания модели"
            except (httpx.HTTPError, json.JSONDecodeError):
                error = "Нет связи с движком или повреждён ответ"
            except ValueError as exc:
                error = str(exc) if str(exc).startswith(("Локальная", "Сократите", "Недостаточно", "Размер", "Нужна")) else "Некорректный ответ"
            except Exception:
                error = "Ошибка движка или локального хранилища"
            finally:
                if started:
                    self.store.finish(req.id, answer, status, metrics)
                if status != "done":
                    await self.provider.reset()
            emit(dict(status=status, error=error, metrics=metrics))


def mount(api, manager):
    store = manager.store

    @api.post("/v1/state")
    async def state():
        return store.snapshot()

    @api.post("/v1/models")
    async def models():
        stats = await asyncio.to_thread(resources)
        try:
            return dict(resources=stats, models=await manager.provider.models(), available=True)
        except Exception:
            return dict(resources=stats, models=[], available=False)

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

