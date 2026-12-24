"""Opt-in real routing trial, synthetic turns only, no production storage."""
import asyncio
import json
from pathlib import Path
import tempfile
import time
from uuid import uuid4

import psutil
from live_llamacpp import (ROOT, FILE, OLD, HASH, digest, Store, Library, Selection,
                           Original, Direct, Manager, Providers, Send, Preferences, resources)
from roles import Routing, save_settings, settings
from storage import Policy


async def run(folder, count):
    assert digest() == HASH
    path = folder / f"router-{count}.db"
    store = Store(path)
    library = Library(store)
    await library.register(Selection(paths=[str(FILE)], folder=False))
    primary, files = Original(), Direct(ROOT, library)
    provider = Providers(primary, files)
    chat = str(uuid4())
    store.save_policy(Policy(mode="manual", retention="pressure", residents=count))
    manager = Manager(store, provider)
    pids = set()
    try:
        assert any(m["name"] == OLD and m["digest"] == "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"
                   for m in await primary.models())
        key = (await files.models())[0]["name"]
        config = Routing(mode="multiple", assignments={"chat":OLD, "coding":OLD, "review":key})
        save_settings(store, config)
        prefs = Preferences(model=OLD, name="TestBot", language="English", detail="Кратко",
                            instruction="Reply in under 25 words. No explanation.")
        before = await asyncio.to_thread(resources)
        print("limit",count,"initial free MiB",before["ram"]//2**20,before["gpu"]//2**20,flush=True)

        async def send(text, role, name, parent=None, cancel=False, role_override=None, **extra):
            req = Send(id=str(uuid4()), chat=chat, preferences=prefs, text=text, parent=parent, role=role_override, **extra)
            start = time.perf_counter()
            first = stop = None
            response = await manager.generate(req)
            async for line in response.body_iterator:
                e = json.loads(line)
                if e.get("delta") and first is None:
                    first = time.perf_counter()
                    if cancel:
                        stop = time.perf_counter()
                        manager.interrupt(req.id)
            end = time.perf_counter()
            assert e["status"] == ("cancelled" if cancel else "done"), e
            route = e["metrics"]["route"]
            assert route["role"] == role and route["key"] == name
            worker = provider.resolve(name).worker
            assert prefs.name in worker.sent[0]["content"]
            if parent:
                previous = store.history(chat)[-2]
                assert worker.sent[-2] == {"role":"assistant", "content":previous["answer"]}
                assert any(m["role"]=="user" and "no imports" in m["content"] for m in worker.sent)
                assert route["parent"] == parent and route["root"] == root
            assert len(manager.pool.sessions) <= count
            if worker.process:
                pids.add(worker.process.pid)
            stats = await asyncio.to_thread(resources)
            print(role,route["engine"],"route ms",route["ms"],"TTFT",round(first-start,3),
                  "reuse",e["metrics"]["reused"],"sessions",len(manager.pool.sessions),
                  "free MiB",stats["ram"]//2**20,stats["gpu"]//2**20,
                  "cancel ms",round(1000*(end-stop),1) if stop else None,flush=True)
            return req.id

        await send("What is 2+2? Only the number.", "chat", OLD)
        pid = primary.worker.process.pid
        root = await send("Write a Python function double(x). Constraint: no imports. One line only.", "coding", OLD)
        assert primary.worker.process.pid == pid
        review = await send("Review this function. Only reply OK or name a defect.", "review", key, root)
        assert len(manager.pool.sessions) == count
        await send("Return the final corrected Python function, one line.", "coding", OLD,
                   review, role_override="coding")
        assert (primary.worker.process.pid == pid) == (count == 2)
        await send("Name a color.", "chat", key, override=key)
        await send("List one hundred colors.", "chat", OLD, cancel=True)
        assert settings(store) == config and not manager.jobs
    finally:
        await manager.pool.close()
        await provider.reset()
        store.db.close()
    reopened = Store(path)
    try:
        history = reopened.history(chat)
        assert settings(reopened) == config and len(history) == 6 and history[-1]["status"] == "cancelled"
        assert history[3]["metrics"]["route"]["root"] == root
        assert reopened.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        reopened.db.close()
    assert digest() == HASH and not any(psutil.pid_exists(p) for p in pids)
    print("PASS handoff, same PID across roles, override, cancellation, SQLite, SHA-256, cleanup",flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=ROOT / "tests") as tmp:
        for count in (1, 2):
            asyncio.run(run(Path(tmp), count))
