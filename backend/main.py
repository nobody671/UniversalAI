"""One private health endpoint per desktop session."""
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
from pydantic import BaseModel

HOST = "127.0.0.1"
ORIGIN = "app://universalai"


class Health(BaseModel):
    status: Literal["ok"] = "ok"


def create_api(port: int, token: bytes) -> FastAPI:
    api = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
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
        if ("transfer-encoding" in headers or headers.get("content-length", "0") != "0"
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
