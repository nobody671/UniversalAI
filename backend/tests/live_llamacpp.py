"""Explicit two-model trial on synthetic conversation and a private database."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
from unittest.mock import patch

import httpx
import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chat import Manager, Send, Cancel
from hardware import resources
from library import Library, Selection
from llamacpp import LlamaCpp
from provider import Ollama
from providers import Providers
from storage import Preferences, Store, Policy

ROOT = Path(os.environ["LOCALAPPDATA"]) / "UniversalAI"
FILE = ROOT / "tests/models/qwen2.5-0.5b-instruct-q4_k_m.gguf"
HASH = "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"
OLD = "qwen3:4b-instruct-2507-q4_K_M"


def digest():
    with FILE.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Record:
    # Observe the actual worker rather than the discovery adapter.
    def spawn(self):
        self.worker = super().spawn()
        return self.worker

    # Observe the actual normalized request before forwarding it unmodified.
    async def stream(self, name, messages, context, placement):
        self.sent = messages
        async for part in super().stream(name, messages, context, placement):
            yield part


class Direct(Record, LlamaCpp):
    pass


class Original(Record, Ollama):
    pass


async def run(folder):
    assert digest() == HASH
    store = Store(folder / "test.db")
    library = Library(store)
    direct, original = Direct(ROOT, library), Original()
    providers = Providers(original, direct)
    store.save_policy(Policy(mode="manual", retention="release"))
    manager = Manager(store, providers)
    chat = str(uuid4())
    try:
        assert any(m["name"] == OLD and m["digest"] == "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"
                   for m in await original.models())
        await library.register(Selection(paths=[str(FILE)], folder=False))
        key = (await direct.models())[0]["name"]
        prefs = Preferences(user="Fixture", name="TestBot", language="English", instruction="Use English.")

        # Stop after the OS child exists but before the chat endpoint is ready.
        loading = Send(id=str(uuid4()), chat=str(uuid4()), text="Loading test",
                       preferences=Preferences(model=key))
        startup = await manager.generate(loading)

        async def consume():
            return [json.loads(line) async for line in startup.body_iterator]

        reader = asyncio.create_task(consume())
        async with asyncio.timeout(30):
            while (not hasattr(direct, "worker") or direct.worker.process is None) and not reader.done():
                await asyncio.sleep(.01)
            assert direct.worker.process and not direct.worker.active
            child = direct.worker.process
            await manager.cancel(Cancel(id=loading.id))
            frames = await reader
            assert frames[-1]["status"] == "cancelled" and not any(e.get("delta") for e in frames)
            assert child.poll() is not None and not manager.jobs
            print("PASS cancelled during startup, private server stopped", flush=True)

        async def send(name, prompt, action="", placement="gpu"):
            prefs.model, prefs.placement = name, placement
            store.save(prefs)
            req = Send(id=str(uuid4()), chat=chat, text=prompt, preferences=store.snapshot()["preferences"])
            before = await asyncio.to_thread(resources)
            samples, seen, rss, external = [before], set(), [], []
            async def monitor():
                while True:
                    proc = direct.worker.process
                    if proc and proc.poll() is None:
                        seen.add(proc.pid)
                        try:
                            running = psutil.Process(proc.pid)
                            rss.append(running.memory_info().rss)
                            for c in running.net_connections(kind="inet"):
                                if c.raddr and c.raddr.ip not in ("127.0.0.1", "::1"):
                                    external.append(c.raddr.ip)
                        except psutil.NoSuchProcess:
                            pass
                    samples.append(await asyncio.to_thread(resources))
                    await asyncio.sleep(.08)
            watcher = asyncio.create_task(monitor())
            start = time.monotonic()
            stopped = None
            answer = ""
            try:
                response = await manager.generate(req)
                async for line in response.body_iterator:
                    event = json.loads(line)
                    answer += event.get("delta", "")
                    if action and stopped is None and event.get("delta"):
                        stopped = time.monotonic()
                        if action == "kill":
                            direct.worker.process.kill()
                        else:
                            await manager.cancel(Cancel(id=req.id))
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            print(placement, action or "normal", event, answer[:80], "seconds", round(time.monotonic()-start,3),
                  "stop", round(time.monotonic()-stopped,3) if stopped else None, flush=True)
            assert not action or stopped is not None, (action, "no live interruption", event)
            assert event["status"] == {"kill":"error","cancel":"cancelled","":"done"}[action], (action,event)
            assert not manager.jobs and not external
            assert prefs.name in providers.resolve(name).worker.sent[0]["content"]
            if name == key:
                assert seen and direct.worker.process is None and not any(psutil.pid_exists(p) for p in seen)
                with socket.socket() as sock:
                    sock.settimeout(1)
                    assert sock.connect_ex(("127.0.0.1", direct.worker.port)) != 0
                after = await asyncio.to_thread(resources)
                print("pid", seen, "samples", len(samples), "rss", max(rss), "freeVRAM",
                      before["gpu"], min(v["gpu"] for v in samples), after["gpu"], "nonlocal", external, flush=True)
                if not action:
                    assert bool(event["metrics"]["gpuLayers"]) == (placement == "gpu")
            return answer

        requests = []
        transport = httpx.AsyncClient.send

        async def observe(client, request, **kwargs):
            if request.url.path in ("/api/chat", "/v1/chat/completions"):
                body = json.loads(request.content)
                if body.get("messages"):
                    requests.append((request.url.path, body["messages"]))
            return await transport(client, request, **kwargs)

        with patch.object(httpx.AsyncClient, "send", observe):
            first = await send(OLD, "In our story a little cat is called Mango. What is the cat's name? One word.")
            second = await send(key, "What is the name of the cat in our story? One word.")
            assert direct.worker.sent[2]["content"] == first and "Mango" in direct.worker.sent[1]["content"]
            third = await send(OLD, "What was the cat called? One word.")
            assert original.worker.sent[4]["content"] == second and len(original.worker.sent) == 6
        assert [p for p, _ in requests] == ["/api/chat", "/v1/chat/completions", "/api/chat"]
        assert requests[1][1] == direct.worker.sent and requests[2][1] == original.worker.sent
        print("PASS context in HTTP bodies both ways. Model recall:",
              ["mango" in s.lower() for s in (first,second,third)], flush=True)
        for action in ("cancel","kill"):
            await send(key, "Count from one to five hundred, one number per line.", action)
        await send(key, "What is 2 + 2?", placement="cpu")
        await send(key, "Write two sentences about the moon.")
        store.db.close()
        store = Store(folder / "test.db")
        assert store.snapshot()["preferences"] == prefs and len(store.history(chat)) == 7
        assert digest() == HASH and len(list((ROOT/"tests/models").glob("*.gguf"))) == 1
        print("PASS persistence, recovery, original SHA-256, one test GGUF")
    finally:
        await providers.reset()
        store.db.close()


async def orphan_trial(folder):
    """Test child dies while its server is loaded. Job close should release the port."""
    store = Store(folder / "orphan.db")
    library = Library(store)
    await library.register(Selection(paths=[str(FILE)], folder=False))
    direct = LlamaCpp(ROOT, library)
    name = (await direct.models())[0]["name"]
    async for part in direct.stream(name, [{"role":"user","content":"Count to one thousand."}], 4096):
        if part.get("delta"):
            print(direct.process.pid, direct.port, flush=True)
            os._exit(37)  # Simulate abrupt loss of this isolated Python owner.


if __name__ == "__main__" and sys.argv[1:] == ["--child"]:
    asyncio.run(orphan_trial(Path.cwd()))
elif __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=ROOT / "tests") as tmp:
        asyncio.run(run(Path(tmp)))
        child = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--child"],
                               cwd=tmp, capture_output=True, timeout=120)
        assert child.returncode == 37, child.stderr[-800:]
        pid, port = map(int, child.stdout.split())
        for _ in range(50):
            if not psutil.pid_exists(pid):
                break
            time.sleep(.1)
        assert not psutil.pid_exists(pid)
        with socket.socket() as sock:
            sock.settimeout(1)
            assert sock.connect_ex(("127.0.0.1", port)) != 0
        print("PASS abrupt Python exit, private child stopped and port closed")
