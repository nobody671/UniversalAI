"""Explicit local benchmark. Uses synthetic text and a temporary SQLite database."""
import asyncio
import os
import sys
import tempfile
import time
import uuid
import psutil
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chat import Manager, Send, Cancel
from hardware import resources
from provider import Ollama
from storage import Store, Preferences


async def main():
    provider = Ollama()
    try:
        models = await provider.models()
        name = sys.argv[1]
        assert any(m["name"] == name and m["digest"] == "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0" for m in models)
        with tempfile.TemporaryDirectory(dir=os.environ["LOCALAPPDATA"]) as folder:
            store = Store(Path(folder) / "test.db")
            manager = Manager(store, provider)
            chat = str(uuid.uuid4())
            for index, text in enumerate(["Назови столицу Франции и объясни по-русски, чем известен этот город, в трёх предложениях.",
                                          "Напиши длинный рассказ на 1000 слов о космосе.",
                                          "Какой город мы обсуждали? Одно слово.",
                                          "Напиши длинный рассказ про поездку в Италию.",
                                          "Назови столицу Италии по-русски."]):
                req = Send(id=str(uuid.uuid4()), chat=chat, text=text, preferences=Preferences(model=name))
                before = await asyncio.to_thread(resources)
                samples = [before]
                resident = []

                async def monitor():
                    while True:
                        samples.append(await asyncio.to_thread(resources))
                        worker = next((s.worker for s in manager.pool.sessions.values()), provider)
                        if worker.process and worker.process.poll() is None:
                            tree = psutil.Process(worker.process.pid)
                            resident.append(sum(p.memory_info().rss for p in [tree, *tree.children(recursive=True)]))
                        await asyncio.sleep(.2)

                sampler = asyncio.create_task(monitor())
                response = await manager.generate(req)
                import json
                answer = ""
                stop = None
                async for line in response.body_iterator:
                    event = json.loads(line)
                    answer += event.get("delta", "")
                    if index in (1, 3) and len(answer) > 40 and not stop:
                        worker = next(iter(manager.pool.sessions.values())).worker
                        server = psutil.Process(worker.process.pid)
                        owned = [server, *server.children(recursive=True)]
                        stop = time.monotonic()
                        if index == 1:
                            await manager.cancel(Cancel(id=req.id))
                        else:
                            server.kill()
                sampler.cancel()
                await asyncio.gather(sampler, return_exceptions=True)
                print(index, event, answer[:350], flush=True)
                if stop:
                    print("stop seconds", time.monotonic() - stop, "server stopped", worker.process is None)
                    assert event["status"] == ("cancelled" if index == 1 else "error")
                    assert worker.process is None
                    assert not psutil.wait_procs(owned, timeout=4)[1]
                    print("after stop", await asyncio.to_thread(resources))
                else:
                    assert event["status"] == "done"
                assert not manager.jobs
                print("max runner RSS", max(resident, default=0), "baseline", before, "samples", len(samples), "min available",
                      {k: min(v[k] or 0 for v in samples) for k in ("gpu", "ram")}, flush=True)
            await manager.pool.close()
            store.db.close()
    finally:
        await provider.reset()


asyncio.run(main())
