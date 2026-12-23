"""Opt-in local trials. Synthetic chats and temporary storage only."""
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import psutil
from live_llamacpp import (ROOT, FILE, OLD, HASH, digest, Store, Library, Selection,
                           Original, Direct, Manager, Providers, Send, Preferences, resources)
from storage import Policy

now = time.perf_counter
MiB = 2**20
PROMPT = "Write a numbered list of 35 short facts about oceans, one per line."
LONG = "Count from one to one thousand in order, one number per line. Do not stop early."


async def trial(folder, parallel):
    assert digest() == HASH
    store = Store(folder / "resource.db")
    library = Library(store)
    await library.register(Selection(paths=[str(FILE)], folder=False))
    primary, files = Original(), Direct(ROOT, library)
    provider = Providers(primary, files)
    store.save_policy(Policy(mode="manual", retention="pressure", parallel=1))
    manager = Manager(store, provider)
    pool = manager.pool
    seen, samples = set(), []

    async def monitor():
        while True:
            stats = await asyncio.to_thread(resources)
            rss = 0
            for session in list(pool.sessions.values()):
                proc = session.worker.process
                if proc and proc.poll() is None:
                    try:
                        owner = psutil.Process(proc.pid)
                        for p in [owner, *owner.children(recursive=True)]:
                            seen.add(p.pid)
                            rss += p.memory_info().rss
                    except psutil.NoSuchProcess:
                        pass
            samples.append((stats["ram"], stats["gpu"], rss))
            await asyncio.sleep(.10)

    async def ask(name, prompt, stop=None, ready=None):
        req = Send(id=str(uuid4()), chat=str(uuid4()), text=prompt, preferences=Preferences(model=name))
        t = now()
        stream = await manager.generate(req)
        first = last = cancelled = None
        answer = ""
        async for line in stream.body_iterator:
            event = json.loads(line)
            if event.get("delta"):
                first = first or now()
                last = now()
                # Wait for a measurable interval of peer output before interrupting.
                if ready and last-first >= .10:
                    ready.set()
                answer += event["delta"]
                if stop and not cancelled and stop.is_set() and last-first > .35:
                    cancelled = now()
                    manager.interrupt(req.id)
        metrics = event.get("metrics", {})
        print("O" if name == OLD else "L", event["status"], event.get("error"), metrics,
              "end-to-end TTFT", round(first-t,3) if first else None, "elapsed", round(now()-t,3),
              "cancel", round(now()-cancelled,3) if cancelled else None, flush=True)
        assert event["status"] == ("cancelled" if stop else "done")
        assert store.history(req.chat)[0]["answer"] == answer
        return first, last, answer, metrics

    def report(label):
        print(label, "MiB free RAM min, VRAM min, worker tree RSS max",
              min(s[0] for s in samples)//MiB, min(s[1] for s in samples)//MiB,
              max(s[2] for s in samples)//MiB, flush=True)
        samples.clear()

    watch = asyncio.create_task(monitor())
    try:
        assert any(m["name"] == OLD and m["digest"] == "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"
                   for m in await primary.models())
        key = (await files.models())[0]["name"]
        before = await asyncio.to_thread(resources)
        print("before MiB", before["ram"]//MiB, before["gpu"]//MiB, flush=True)
        for name in (OLD, key):
            cold = await ask(name, "Reply with only this code: MANGO48931")
            adapter = provider.resolve(name)
            pid = adapter.worker.process.pid
            warm = await ask(name, "Reply with only this code: BLUE83742")
            assert not cold[3]["reused"] and warm[3]["reused"]
            assert adapter.worker.process.pid == pid
            assert len(adapter.worker.sent) == 2 and "MANGO48931" not in str(adapter.worker.sent)
            assert "MANGO48931" not in warm[2].upper() and "BLUE83742" in warm[2].upper()
            print("PASS isolated", pid, flush=True)
            report("resident")
        assert len(pool.sessions) == 2 and all(s.state == "idle" for s in pool.sessions.values())
        start = now()
        seq = await asyncio.gather(ask(OLD, PROMPT), ask(key, PROMPT))
        assert min(x[1] for x in seq) <= max(x[0] for x in seq)
        print("serial wall", round(now()-start,3), flush=True)
        report("serial")
        if parallel:
            pool.policy = Policy().effective()
            start = now()
            pair = await asyncio.gather(ask(OLD, PROMPT), ask(key, PROMPT))
            overlap = min(x[1] for x in pair) - max(x[0] for x in pair)
            print("parallel wall", round(now()-start,3), "overlap", round(overlap,3), flush=True)
            report("parallel")
            assert overlap > 0
            for victim, other in [(OLD, key), (key, OLD)]:
                gate = asyncio.Event()
                async def peer():
                    return await ask(other, PROMPT, ready=gate)
                a, b = await asyncio.gather(ask(victim, LONG, gate), peer())
                print("peer seconds before/after last victim token",
                      round(a[1]-b[0], 4), round(b[1]-a[1], 4), flush=True)
                assert b[0] < a[1] < b[1]
                assert len(pool.sessions) == 1
                await ask(victim, "Reply with one word: ready")
            report("independent cancellation")
        pool.policy = Policy(mode="manual", residents=1, retention="timer", seconds=1)
        await pool.maintain()
        assert len(pool.sessions) == 1
        await asyncio.sleep(1.2)
        await pool.maintain()
        assert not pool.sessions
        print("PASS limit, idle timeout", flush=True)
    finally:
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        await pool.close()
        await provider.reset()
        store.db.close()
        await asyncio.sleep(.5)
        after = await asyncio.to_thread(resources)
        print("after MiB", after["ram"]//MiB, after["gpu"]//MiB, "still alive",
              [p for p in seen if psutil.pid_exists(p)], flush=True)
        assert not any(psutil.pid_exists(p) for p in seen)
        assert digest() == HASH


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=ROOT/"tests") as tmp:
        asyncio.run(trial(Path(tmp), "--parallel" in sys.argv))
