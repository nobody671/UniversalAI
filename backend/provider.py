"""Local inference boundary. Only this adapter knows Ollama's wire format."""
import asyncio
import json
import os
import re
import socket
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Protocol

import httpx
import psutil
from windows_job import Job

# Test evidence is tied to exact weights and template, independent of user-defined tags.
VERIFIED = {"0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0": "Apache 2.0"}


class Provider(Protocol):
    async def models(self) -> list[dict]: ...
    def stream(self, name: str, messages: list[dict], context: int) -> AsyncIterator[dict]: ...
    async def reset(self) -> None: ...


def local(item: dict) -> bool:
    name = item.get("name", "")
    return bool(re.fullmatch(r"[a-zA-Z0-9_][\w.-]*(?:/[\w.-]+)?(?::[\w.-]+)?", name)
                and "cloud" not in name.lower()
                and not item.get("remote_host") and not item.get("remote_model")
                and item.get("size", 0) > 0
                and item.get("details", {}).get("format") == "gguf")


class Ollama:
    def __init__(self):
        self.process = None
        self.client = None
        self.lock = asyncio.Lock()
        self.job = None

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
            env.update(OLLAMA_HOST=address, OLLAMA_NO_CLOUD="1", OLLAMA_NUM_PARALLEL="1",
                       OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_KEEP_ALIVE="0", OLLAMA_DEBUG="0")
            self.process = subprocess.Popen(
                [str(exe), "serve"], env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                self.job = Job(self.process)
            except OSError:
                self.process.kill()
                raise
            client = httpx.AsyncClient(base_url=f"http://{address}/api/", trust_env=False,
                                       follow_redirects=False, timeout=5)
            try:
                for _ in range(60):
                    if self.process.poll() is not None:
                        break
                    try:
                        (await client.get("version")).raise_for_status()
                        if self.process.poll() is None:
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
        if self.process and self.process.poll() is None:
            await asyncio.to_thread(stop_tree, self.process)
        if self.job:
            self.job.close()
            self.job = None
        self.process = None

    async def reset(self):
        async with self.lock:
            await self._close()

    async def models(self):
        client = await self.connect()
        tags, active = await asyncio.gather(client.get("tags"), client.get("ps"))
        running = {m["digest"]: m for m in active.raise_for_status().json()["models"]}
        return [dict(name=m["name"], size=m["size"], digest=m["digest"],
                     verified=VERIFIED.get(m["digest"]),
                     loaded=m["digest"] in running,
                     vram=running.get(m["digest"], {}).get("size_vram"),
                     quant=m["details"].get("quantization_level"))
                for m in tags.raise_for_status().json()["models"] if local(m)]

    async def stream(self, name, messages, context):
        client = await self.connect()
        info = (await client.post("show", json={"model": name})).raise_for_status().json()
        if info.get("remote_host") or info.get("remote_model") or "completion" not in info.get("capabilities", []):
            raise ValueError("Нужна локальная текстовая модель")
        maximum = next((v for k, v in info.get("model_info", {}).items()
                        if k.endswith(".context_length")), None)
        if not maximum or context > maximum:
            raise ValueError("Размер контекста не поддерживается моделью")
        payload = dict(model=name, messages=messages, stream=True, keep_alive=0,
                       options={"num_ctx": context, "num_predict": min(context // 2, 2048)})
        if "thinking" in info.get("capabilities", []):
            payload["think"] = False
        async with client.stream("POST", "chat", json=payload, timeout=90) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line:
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise RuntimeError("Ошибка генерации")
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


def stop_tree(process):
    # Only the private server and its descendants. Never touch a shared runtime.
    try:
        children = psutil.Process(process.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    process.terminate()
    for child in children:
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    process.wait(timeout=2)
    if psutil.wait_procs(children, timeout=2)[1]:
        raise RuntimeError("Движок ещё занят")

