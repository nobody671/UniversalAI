"""Authenticated server scoped to one allocation."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import threading
import time

import httpx
import psutil

from contextlib import ExitStack
from compatibility import memory
from gguf import inspect_header
from library import check_path
from providers import ProviderError, engine_error, reject_response
from windows_runtime import SecretPipe, lock_source, start_owned


def runtime(base):
    manifest = json.loads((base / "runtime.json").read_text(encoding="utf-8-sig"))
    build, platform = manifest["version"], manifest["platform"]
    if not re.fullmatch(r"b[0-9]+", build) or not re.fullmatch(r"win-x64-[a-zA-Z0-9.-]+", platform):
        raise ValueError()
    folder = base / build / platform
    check_path(folder, True)
    exe = folder / "llama-server.exe"
    if not exe.is_file() or exe.name not in manifest["files"]:
        raise ValueError()
    return exe, manifest


def verify_runtime(exe, expected):
    actual = [exe, *exe.parent.glob("*.dll")]
    if {p.name for p in actual} != set(expected):
        raise ProviderError("Изменился комплект DLL движка. Проверьте установку.")
    for path in actual:
        if path.lstat().st_file_attributes & 1024:
            raise ProviderError("Ссылка в составе движка запрещена.")
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != expected[path.name]:
                raise ProviderError("Контрольная сумма компонента движка не совпадает.")


def file_key(item):
    identity = [os.path.normcase(item["path"]), item["size"], item.get("modifiedNs")]
    return "@llamacpp:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def obstacle(item):
    if item.get("groupError"):
        return item["groupError"]
    if item["parts"] != 1 or re.search(r"-\d{5}-of-\d{5}\.gguf$", item["path"], re.I):
        return "Запуск нескольких частей пока отключён. Выберите одиночный GGUF."
    if not item.get("directoryChecked") or not item.get("modifiedNs"):
        return "Обновите снимок источника."
    if not item.get("context") or not item.get("architecture"):
        return "Нет данных о контексте или архитектуре."
    if item["kind"] != "model" or item["architecture"] == "clip":
        return "Вспомогательный компонент нельзя использовать для чата."


def validate_source(item):
    path = Path(item["path"])
    try:
        check_path(path, False)
        now = inspect_header(path, threading.Event())
        if any(now[k] != item.get(k) for k in now):
            raise ValueError()
    except (OSError, ValueError):
        raise ProviderError("GGUF изменился или недоступен. Обновите источник и выберите модель заново.") from None


async def authorize(client, headers):
    route = "v1/chat/completions"
    for probe in ({}, {"Authorization": "Bearer invalid"}, {"Origin": "https://invalid.example"}):
        response = await client.post(route, json={}, headers=probe)
        if response.status_code not in (401, 403) or response.headers.get("access-control-allow-origin") in ("*", "https://invalid.example"):
            raise ProviderError("Защита локального API не подтверждена.")
    if (await client.get("v1/models", headers=headers)).status_code != 200:
        raise ProviderError("Сервер отклонил ключ доступа.")


async def events(response):
    done = False
    usage = {}
    async for line in response.aiter_lines():
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:") or len(line) > 262144:
            raise ProviderError("Повреждён поток ответа.")
        data = line[5:].strip()
        if data == "[DONE]":
            if done:
                yield dict(done=True, **usage)
                return
            break
        obj = json.loads(data)
        if obj.get("error"):
            raise engine_error(obj["error"])
        if obj.get("choices"):
            choice = obj["choices"][0]
            text = choice.get("delta", {}).get("content")
            if text:
                yield {"delta": text}
            if choice.get("finish_reason"):
                done = True
                usage["limit"] = choice["finish_reason"] == "length"
        timings = obj.get("timings") or {}
        count = (obj.get("usage") or {}).get("completion_tokens") or timings.get("predicted_n")
        if count:
            usage["tokens"] = count
        if timings.get("predicted_per_second"):
            usage["speed"] = round(timings["predicted_per_second"], 2)
    raise ProviderError("Поток прерван до завершения ответа.")


class LlamaCpp:
    key = "llamacpp"
    engine = "llama.cpp"

    def __init__(self, folder, library):
        self.locks = ExitStack()
        self.managed = False
        self.headers = None
        self.base = folder / "runtimes" / self.engine
        self.library = library
        self.process = self.job = self.client = self.reader = None
        self.version = self.active = self.unavailable = None
        self.port = self.layers = 0

    def spawn(self):
        worker = type(self)(self.base.parent.parent, self.library)
        worker.exe, worker.hashes, worker.version = self.exe, self.hashes, self.version
        worker.managed = True
        return worker

    async def resident(self, model):
        return bool(self.active and await asyncio.to_thread(self.owns_listener)), None

    async def models(self):
        try:
            self.exe, config = runtime(self.base)
            self.version, self.hashes = config["version"], config["files"]
            self.unavailable = None
        except (KeyError, TypeError, OSError, ValueError):
            self.version = None
            self.unavailable = "Нет проверенной установки llama.cpp"
        result = []
        for item in self.library.snapshot()["entries"]:
            key = file_key(item)
            result.append(dict(name=key, label=f"{item['name']} · {self.engine}", external=True,
                               path=item["path"], blocked=self.unavailable or obstacle(item),
                               engine=self.engine, version=self.version, size=item["size"],
                               family=item["architecture"], parameters=item.get("parameters"),
                               format=item["format"], quant=item["quant"], digest=None,
                               loaded=self.active == key, vram=None))
        return result

    def lookup(self, name):
        for item in self.library.snapshot()["entries"]:
            if file_key(item) == name:
                return item
        raise ProviderError("Ссылка на GGUF устарела. Выберите модель заново.")

    async def details(self, name):
        item = self.lookup(name)
        return dict(dimensions=item.get("dimensions", {}), context=item.get("context"), architecture=item["architecture"],
                    text=not obstacle(item), images=False, capabilities=["Текст · предварительно"], version=self.version)

    def read_log(self, stream):
        # Never retain prompts, keys, filenames or raw diagnostics.
        with stream:
            for line in iter(lambda: stream.readline(4096), b""):
                match = re.search(rb"offloaded (\d+)/(\d+) layers to GPU", line)
                if match:
                    self.layers = int(match[1])

    async def reset(self):
        self.active = self.headers = None
        if self.job:
            self.job.close()
            self.job = None
        if self.process:
            await asyncio.to_thread(self.process.wait, 4)
            self.process = None
        self.locks.close()
        if self.reader:
            await asyncio.to_thread(self.reader.join, 1)
            self.reader = None
        if self.client:
            await self.client.aclose()
            self.client = None

    def owns_listener(self):
        if self.process.poll() is not None:
            raise ProviderError("Движок завершился. Проверьте GGUF, память и библиотеки.")
        connections = psutil.Process(self.process.pid).net_connections(kind="tcp")
        listeners = [s.laddr for s in connections if s.status == psutil.CONN_LISTEN]
        if listeners and listeners != [("127.0.0.1", self.port)]:
            raise ProviderError("Адрес локального сервера не подтверждён.")
        return bool(listeners)

    async def start(self, exe, path, context, gpu):
        self.layers = 0
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "LOCALAPPDATA") if k in os.environ}
        key = secrets.token_hex(32)
        pipe = SecretPipe()
        try:
            args = [str(exe), "--model", str(path), "--alias", "local", "--host", "127.0.0.1",
                    "--port", str(self.port), "--api-key-file", pipe.name, "--offline",
                    "--no-webui", "--no-slots", "--no-agent", "--no-ui-mcp-proxy", "--no-mmproj",
                    "--cors-origins", "localhost", "--no-cors-credentials", "--no-cache-prompt",
                    "--no-jinja", "--ctx-size", str(context), "--parallel", "1", "--fit", "off", "--verbosity", "4",
                    "--gpu-layers", "all" if gpu else "0"]
            if not gpu:
                args.extend(["--device", "none"])
            self.process, self.job = start_owned(args, exe.parent, env)
            self.reader = threading.Thread(target=self.read_log, args=(self.process.stdout,), daemon=True)
            self.reader.start()
            await pipe.deliver(self.process, key)
        finally:
            pipe.close()
        self.client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.port}/", trust_env=False,
                                        follow_redirects=False, timeout=5)
        async with asyncio.timeout(90):
            while True:
                await asyncio.sleep(.1)
                if not await asyncio.to_thread(self.owns_listener):
                    continue
                try:
                    response = await self.client.get("health")
                except httpx.ConnectError:
                    continue
                if response.status_code == 200:
                    break
                if response.status_code != 503:
                    raise ProviderError("Неверный ответ проверки готовности.")
        headers = {"Authorization": "Bearer " + key}
        await authorize(self.client, headers)
        if gpu and not self.layers:
            raise ProviderError("Выгрузка слоёв на GPU не подтверждена. Проверьте ускорение или выберите CPU.")
        return headers

    async def stream(self, name, messages, context, placement="gpu"):
        from hardware import resources
        item = self.lookup(name)
        reason = self.unavailable or obstacle(item)
        if reason:
            raise ProviderError(reason)
        if context > item["context"]:
            raise ProviderError("Контекст превышает предел GGUF.")
        gpu = placement == "gpu"
        if not self.managed:
            stats = await asyncio.to_thread(resources)
            plan = memory(item, stats, context)
            if (gpu and plan["placement"] != "GPU") or (not gpu and stats["ram"] < plan["cpuNeed"]):
                raise ProviderError("Недостаточно данных или памяти. " + " ".join(plan["advice"]))
        path = Path(item["path"])
        start = time.perf_counter()
        try:
            if self.active is None:
                await asyncio.to_thread(verify_runtime, self.exe, self.hashes)
                check_path(path, False)
                self.locks.enter_context(lock_source(path))
                await asyncio.to_thread(validate_source, item)
                self.headers = await self.start(self.exe, path, context, gpu)
                self.active = name
            elif self.active != name or not await asyncio.to_thread(self.owns_listener):
                raise ProviderError("Сеанс модели недоступен.")
            else:
                await asyncio.to_thread(validate_source, item)
                await authorize(self.client, self.headers)
            elapsed = round(time.perf_counter() - start, 3)
            payload = dict(model="local", messages=messages, stream=True,
                           stream_options={"include_usage": True}, max_tokens=min(context // 2, 2048))
            async with self.client.stream("POST", "v1/chat/completions", json=payload,
                                          headers=self.headers, timeout=90) as response:
                if response.status_code != 200:
                    await reject_response(response, "Движок отклонил запрос. Проверьте шаблон и контекст GGUF.")
                async for part in events(response):
                    if part.get("done"):
                        part.update(load=elapsed, gpuLayers=self.layers)
                    yield part
        except (ValueError, OSError, psutil.Error):
            raise ProviderError("Не удалось открыть GGUF или запустить защищённый сервер. Обновите источник и проверьте установку.") from None
        finally:
            if not self.managed:
                await self.reset()
