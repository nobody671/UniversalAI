"""Authenticated loopback session for the desktop."""
from contextlib import asynccontextmanager
from pathlib import Path
import asyncio
import os
import re
import secrets
import socket
import sys
import threading
import time
from collections import deque
from typing import Literal

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chat import Manager, mount
from library import Library, mount_library
from llamacpp import LlamaCpp
from providers import Providers
from provider import Ollama
from management import Management, mount_management
from storage import Store
from voice import mount_voice
from permission_api import mount_permissions

HOST = "127.0.0.1"
ORIGIN = "app://universalai"


class Health(BaseModel):
    status: Literal["ok"] = "ok"


def create_api(port: int, token: bytes) -> FastAPI:
    folder = Path(os.environ["LOCALAPPDATA"]) / "UniversalAI"
    profile = os.environ.get("UNIVERSAL_TEST", "")
    if profile == "executor":
        filename = f"tests/executor/{secrets.token_hex(16)}/chat.db"
    elif re.fullmatch(r"trial-[a-f0-9]{32}", profile):
        filename = f"tests/multimodel/{profile}/chat.db"
    else:
        # Never route a misspelled test profile to the user's database.
        filename = {"": "data/universalai.db", "1": "tests/smoke.db", "direct": "tests/direct.db"}[profile]
    store = Store(folder / filename, isolated_v3=bool(profile), new_profile=True)
    library = Library(store)
    runtime_root = folder / "tests" / "isolated" if os.environ.get("UNIVERSAL_TEST") == "1" else folder
    provider = Providers(Ollama(), LlamaCpp(runtime_root, library))

    @asynccontextmanager
    async def lifetime(app):
        watch = asyncio.create_task(manager.pool.watch())
        try:
            yield
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
            if manager.lab:
                await manager.lab.close()
            await operations.close()
            await manager.pool.close()
            await provider.reset()
            for tmp in manager.temporary.values():
                tmp.db.close()
            store.db.close()

    api = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifetime)
    manager = Manager(store, provider)
    test = bool(os.environ.get("UNIVERSAL_TEST"))
    operations = Management(library, folder / "tests" / "isolated" if test else folder, manager,
                            folder / "tests" / "isolated-ollama" if test else None)
    mount_management(api, operations)
    if profile == "executor":
        from task_lab import mount_lab
        mount_lab(api, manager, (folder / filename).parent)
    mount(api, manager)
    mount_voice(api, manager.pool)
    mount_permissions(api, manager.gate, manager.lab)
    mount_library(api, library, provider, manager.monitor, manager)

    @api.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return Response(status_code=422)
    arrivals: deque[float] = deque()

    @api.middleware("http")
    async def guard(request: Request, call_next):
        now = time.monotonic()
        while arrivals and arrivals[0] <= now - 1:
            arrivals.popleft()
        if len(arrivals) >= 30:
            return Response(status_code=429)
        arrivals.append(now)
        headers = request.headers
        if (headers.getlist("host") != [f"{HOST}:{port}"]
                or headers.getlist("origin") != [ORIGIN]):
            return Response(status_code=403)
        auth = headers.getlist("authorization")
        if len(auth) != 1 or not secrets.compare_digest(
            auth[0].encode("latin1"), b"Bearer " + token
        ):
            return Response(status_code=401)
        size = headers.get("content-length", "0")
        limit = 1284096 if request.url.path == "/v1/speech" else 65536
        if ("transfer-encoding" in headers or not size.isdecimal() or len(size) > len(str(limit))
                or int(size) > limit or (request.method != "POST" and size != "0")
                or (request.method == "POST" and headers.get("content-type") != "application/json")
                or request.url.query or len(request.scope["raw_path"]) > 128):
            return Response(status_code=400)
        return await call_next(request)

    @api.get("/v1/health")
    async def health() -> Health:
        return Health()

    return api


def main() -> None:
    token = sys.stdin.buffer.readline(66).rstrip(b"\r\n")
    if not re.fullmatch(b"[0-9a-f]{64}", token):
        raise SystemExit(2)
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            create_api(port, token), host=HOST, port=port, http="h11", ws="none",
            proxy_headers=False, access_log=False, log_level="critical",
            limit_concurrency=16, h11_max_incomplete_event_size=8192,
            timeout_keep_alive=2, timeout_graceful_shutdown=1,
        ))

        def watch_owner() -> None:
            # The main process exclusively owns the writing end, even on crash.
            try:
                sys.stdin.buffer.read(1)
            finally:
                server.should_exit = True
                time.sleep(3)
                os._exit(1)

        threading.Thread(target=watch_owner, daemon=True).start()
        print(port, os.getpid(), flush=True)
        server.run(sockets=[sock])


if __name__ == "__main__":
    main()
