"""Local inference boundary. Only this adapter knows Ollama's wire format."""
import asyncio
import json
import os
import re
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Protocol

import httpx
import psutil
from windows_runtime import start_owned
from providers import ProviderError, engine_error, reject_response

from catalog import VERIFIED
from gguf import dimensions


class Provider(Protocol):
    key: str
    engine: str
    version: str | None
    def spawn(self) -> "Provider": ...
    async def resident(self, model: dict) -> tuple[bool, int | None]: ...
    async def models(self) -> list[dict]: ...
    async def details(self, name: str) -> dict: ...
    def stream(self, name: str, messages: list[dict], context: int, placement: str) -> AsyncIterator[dict]: ...
    async def reset(self) -> None: ...


def local(item: dict) -> bool:
    name = item.get("name", "")
    return bool(re.fullmatch(r"[a-zA-Z0-9_][\w.-]*(?:/[\w.-]+)?(?::[\w.-]+)?", name)
                and "cloud" not in name.lower()
                and not item.get("remote_host") and not item.get("remote_model")
                and item.get("size", 0) > 0
                and item.get("details", {}).get("format") == "gguf")


class Ollama:
    key = "ollama"
    engine = "Ollama"
    version = None
    dynamic = True
    managed = False
    expected = None

    def __init__(self, storage=None):
        self.storage = storage
        self.process = None
        self.client = None
        self.lock = asyncio.Lock()
        self.job = None

    def spawn(self):
        worker = type(self)()
        worker.storage = self.storage
        worker.managed = True
        return worker

    def owns_listener(self):
        if not self.process or self.process.poll() is not None:
            return False
        return any(s.status == psutil.CONN_LISTEN and s.laddr == ("127.0.0.1", self.port)
                   for s in psutil.Process(self.process.pid).net_connections(kind="tcp"))

    async def resident(self, model):
        if not self.client or not await asyncio.to_thread(self.owns_listener):
            return False, None
        rows = (await self.client.get("ps")).raise_for_status().json()["models"]
        active = next((m for m in rows if m["digest"] == model["digest"]), None)
        return bool(active), active.get("size_vram") if active else None

    async def connect(self) -> httpx.AsyncClient:
        async with self.lock:
            if self.process and self.process.poll() is None and self.client:
                return self.client
            await self._close()
            exe = Path(os.environ["LOCALAPPDATA"]) / "Programs/Ollama/ollama.exe"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            address = f"127.0.0.1:{port}"
            env = {k: os.environ[k] for k in ("SystemRoot", "USERPROFILE", "LOCALAPPDATA",
                   "TEMP", "TMP", "APPDATA", "OLLAMA_MODELS") if k in os.environ}
            if self.storage:
                env["OLLAMA_MODELS"] = str(self.storage)
            env.update(OLLAMA_HOST=address, OLLAMA_NO_CLOUD="1", OLLAMA_NUM_PARALLEL="1",
                       OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_KEEP_ALIVE="0", OLLAMA_DEBUG="0")
            self.port = port
            self.process, self.job = start_owned([str(exe), "serve"], exe.parent, env, capture=False)
            client = httpx.AsyncClient(base_url=f"http://{address}/api/", trust_env=False,
                                       follow_redirects=False, timeout=5)
            try:
                for _ in range(60):
                    if self.process.poll() is not None:
                        break
                    try:
                        if not await asyncio.to_thread(self.owns_listener):
                            await asyncio.sleep(.1)
                            continue
                        self.version = (await client.get("version")).raise_for_status().json().get("version")
                        if await asyncio.to_thread(self.owns_listener):
                            self.client = client
                            return client
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(.1)
                raise RuntimeError("Движок не запустился")
            except BaseException:
                await client.aclose()
                await self._close()
                raise

    async def _close(self):
        if self.client:
            await self.client.aclose()
            self.client = None
        if self.job:
            self.job.close()
            self.job = None
        if self.process:
            await asyncio.to_thread(self.process.wait, 4)
        self.process = None

    async def reset(self):
        async with self.lock:
            await self._close()

    async def models(self):
        client = await self.connect()
        tags, active = await asyncio.gather(client.get("tags"), client.get("ps"))
        running = {m["digest"]: m for m in active.raise_for_status().json()["models"]}
        return [dict(name=m["name"], size=m["size"], digest=m["digest"],
                     version=self.version, engine=self.engine,
                     verified=VERIFIED.get(m["digest"], {}).get("license")
                     if self.version and VERIFIED.get(m["digest"], {}).get("version") == self.version else None,
                     family=m["details"].get("family"), parameters=m["details"].get("parameter_size"),
                     format=m["details"].get("format"), modified=m.get("modified_at"),
                     loaded=m["digest"] in running,
                     vram=running.get(m["digest"], {}).get("size_vram"),
                     quant=m["details"].get("quantization_level"))
                for m in tags.raise_for_status().json()["models"] if local(m)]

    async def details(self, name: str) -> dict:
        if not any(model["name"] == name for model in await self.models()):
            raise ValueError("Модель недоступна")
        client = await self.connect()
        info = (await client.post("show", json={"model": name})).raise_for_status().json()
        if info.get("remote_host") or info.get("remote_model"):
            raise ValueError("Ожидалась локальная модель")
        metadata = info.get("model_info", {})
        arch = metadata.get("general.architecture")
        return dict(context=metadata.get(f"{arch}.context_length"), architecture=arch,
                    dimensions=dimensions(metadata, arch),
                    capabilities=info.get("capabilities", []), version=self.version,
                    text="completion" in info.get("capabilities", []),
                    images="vision" in info.get("capabilities", []))

    async def stream(self, name, messages, context, placement="gpu"):
        client = await self.connect()
        info = (await client.post("show", json={"model": name})).raise_for_status().json()
        if info.get("remote_host") or info.get("remote_model") or "completion" not in info.get("capabilities", []):
            raise ValueError("Нужна локальная текстовая модель")
        maximum = next((v for k, v in info.get("model_info", {}).items()
                        if k.endswith(".context_length")), None)
        if not maximum or context > maximum:
            raise ValueError("Размер контекста не поддерживается моделью")
        if self.managed:
            tags = (await client.get("tags")).raise_for_status().json()["models"]
            if not await asyncio.to_thread(self.owns_listener):
                raise ProviderError("Не подтверждён локальный сервер модели.")
            if not any(local(m) and m["name"] == name and m["digest"] == self.expected for m in tags):
                raise ProviderError("Изменилась сборка модели. Обновите список.")
        payload = dict(model=name, messages=messages, stream=True, keep_alive=-1 if self.managed else 0,
                       options={"num_ctx": context, "num_predict": min(context // 2, 2048)})
        if placement == "cpu":
            payload["options"]["num_gpu"] = 0
        if "thinking" in info.get("capabilities", []):
            payload["think"] = False
        async with client.stream("POST", "chat", json=payload, timeout=90) as response:
            if response.status_code != 200:
                await reject_response(response, "Локальный движок отклонил запрос.")
            async for line in response.aiter_lines():
                if not line:
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise engine_error(data["error"])
                if text := data.get("message", {}).get("content"):
                    yield {"delta": text}
                if data.get("done"):
                    duration = data.get("eval_duration")
                    count = data.get("eval_count", 0)
                    yield {"done": True, "tokens": count,
                           "speed": round(count * 1e9 / duration, 2) if duration else None,
                           "limit": data.get("done_reason") == "length"}
                    return
            raise RuntimeError("Поток оборвался")
