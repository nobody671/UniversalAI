"""Synthetic cross-component checks. No external files or running engines."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from budget import Cost, GIB
from chat import Manager
from library import Selection, Library
from llamacpp import validate_source
from providers import ProviderError
from roles import Routing, save_settings
from scheduler import Priority, Scheduler
from sessions import Pool
from storage import Policy, Store
from test_chat import Fake, turn
from test_library import fixture
from test_resources import Worker


class Pressure(unittest.IsolatedAsyncioTestCase):
    async def test_unlimited_never_bypasses_memory(self):
        normal = dict(total=32*GIB, ram=20*GIB, gpu=6*GIB, gpuTotal=8*GIB)
        monitor = SimpleNamespace(sample=AsyncMock(return_value=normal))
        pool = Pool(monitor, Policy(mode="manual", parallel=0, residents=0))
        source = Worker()
        async def take(name):
            return await pool.claim(source, dict(name=name), Cost(GIB, GIB), turn(name), "gpu")
        first, _ = await take("a")
        first.state = "active"
        for limits, expected in [({"ram":GIB}, "RAM"), ({"gpu":GIB}, "VRAM"),
                                 ({"ram":GIB,"gpu":GIB}, "RAM"), ({"measured":-10}, "устарело")]:
            monitor.sample.return_value = normal | limits
            session, reason = await take("b")
            self.assertIsNone(session)
            self.assertIn(expected, reason)
            self.assertEqual(list(pool.sessions.values()), [first])
        monitor.sample.return_value = normal
        second, _ = await take("b")
        await pool.finish(second, True)
        pool.policy = Policy(mode="manual", residents=1, gpu=1.5)
        await pool.maintain()
        second.worker.reset.assert_awaited_once()
        first.worker.reset.assert_not_awaited()
        await pool.finish(first, False)
        self.assertFalse(pool.sessions)

    async def test_blocked_task_allows_other_engine(self):
        async def claim(source, *args):
            return (None, "busy") if source=="busy" else ("granted","")
        scheduler = Scheduler(SimpleNamespace(claim=claim))
        ready = asyncio.Event()
        waiting = asyncio.create_task(scheduler.acquire(SimpleNamespace(id="user"), "busy", {},
                                                        Cost(), "cpu", lambda _: ready.set()))
        await asyncio.wait_for(ready.wait(),1)
        result = await asyncio.wait_for(scheduler.acquire(SimpleNamespace(id="other"), "free", {},
                                        Cost(), "cpu", lambda _: None, Priority.BACKGROUND),1)
        self.assertEqual(result,"granted")
        waiting.cancel()
        await asyncio.gather(waiting,return_exceptions=True)
        self.assertFalse(scheduler.waiting)

    async def test_interactive_first_on_release(self):
        # Both requests are waiting for the same occupied resource.
        blocked = True
        order = []
        async def claim(source, model, cost, request, placement):
            if blocked:
                return None, "busy"
            order.append(request.id)
            return object(), ""
        scheduler = Scheduler(SimpleNamespace(claim=claim))
        tasks = []
        clock = SimpleNamespace(monotonic=lambda:instant)
        patcher = patch("scheduler.time",clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        for priority, instant in [(Priority.BACKGROUND,10.0),(Priority.INTERACTIVE,10.1)]:
            queued = asyncio.Event()
            tasks.append(asyncio.create_task(scheduler.acquire(
                SimpleNamespace(id=priority.name), None, {}, Cost(), "cpu",
                lambda frame: queued.set(), priority)))
            await asyncio.wait_for(queued.wait(),1)
        blocked = False
        instant = 10.26
        await asyncio.sleep(.16)
        instant = 10.4
        await asyncio.wait_for(asyncio.gather(*tasks),2)
        self.assertEqual(order, ["INTERACTIVE","BACKGROUND"])
        self.assertFalse(scheduler.waiting)


class Pipeline(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root/"test.db")
        self.addCleanup(self.store.db.close)
        self.manager = Manager(self.store, Fake())
        self.manager.monitor.sample = AsyncMock(return_value=dict(total=24*GIB,ram=12*GIB,gpu=None))
        self.addAsyncCleanup(self.manager.pool.close)

    async def send(self, req):
        stream = await self.manager.generate(req)
        async with asyncio.timeout(3):
            events = [json.loads(s) async for s in stream.body_iterator]
        self.assertFalse(self.manager.jobs)
        self.assertFalse(self.manager.scheduler.waiting)
        return events[-1]

    async def test_missing_drive_after_assignment(self):
        path = self.root/"external.gguf"
        raw = fixture(path)
        lib = Library(self.store)
        choice = Selection(paths=[str(path)],folder=False)
        item = (await lib.register(choice))["entries"][0]
        offline = path.with_suffix(".offline")
        path.rename(offline)
        with self.assertRaises(ProviderError):
            validate_source(item)
        self.assertIn("error", await lib.register(choice))
        self.assertEqual(lib.snapshot()["entries"], [item])
        offline.rename(path)
        validate_source(item)
        self.assertEqual(path.read_bytes(),raw)

    async def test_oom_then_retry(self):
        async def oom(*args):
            yield {"delta":"partial"}
            raise ProviderError("Недостаточно VRAM")
        req = turn("first")
        with patch.object(self.manager.provider,"stream",oom):
            event = await self.send(req)
        self.assertIn("VRAM", event["error"])
        self.assertFalse(self.manager.pool.sessions)
        retry = turn("retry").model_copy(update={"chat":req.chat})
        response = await self.send(retry)
        self.assertEqual(response["status"],"done")
        self.assertEqual(response["metrics"]["route"]["included"],[])
        self.assertEqual([x["status"] for x in self.store.history(req.chat)],["error","done"])

    async def test_unavailable_handoff_no_silent_fallback(self):
        first = turn("goal")
        await self.send(first)
        save_settings(self.store,Routing(mode="multiple",assignments={"review":"gone"},allowed=["fixture"]))
        before = self.store.history(first.chat)
        req = turn("review").model_copy(update={"parent":first.id,"chat":first.chat})
        failure = await self.send(req)
        self.assertEqual(failure["status"],"error")
        self.assertEqual(self.store.history(first.chat),before)
        req.override = "fixture"
        result = await self.send(req)
        self.assertEqual(result["metrics"]["route"]["included"], [first.id])

    async def test_tight_context_keeps_original(self):
        first = turn("X"*1100)
        self.assertEqual((await self.send(first))["status"],"done")
        req = turn("review").model_copy(update={"parent":first.id,"chat":first.chat})
        req.preferences.context = 1024
        self.assertEqual((await self.send(req))["status"],"error")
        self.assertEqual(len(self.store.history(first.chat)),1)
        req.preferences.context = 4096
        self.assertEqual((await self.send(req))["metrics"]["route"]["root"],first.id)

    async def test_engine_diagnostics_no_disclosure(self):
        import httpx
        from llamacpp import events
        from provider import Ollama
        from providers import reject_response

        detail = "out of memory: private-source"
        def server(req):
            if req.url.path.endswith("/show"):
                return httpx.Response(200,json=dict(capabilities=["completion"],model_info={"demo.context_length":4096}))
            return httpx.Response(500,json=dict(error=detail))
        async with httpx.AsyncClient(base_url="http://127.0.0.1",transport=httpx.MockTransport(server)) as client:
            adapter = Ollama()
            adapter.connect = AsyncMock(return_value=client)
            with self.assertRaisesRegex(ProviderError,"уменьшите контекст") as err:
                await anext(adapter.stream("fixture",[],4096))
            self.assertNotIn("private-source",str(err.exception))
        data = "data: " + json.dumps(dict(error=dict(message=detail))) + "\n"
        with self.assertRaisesRegex(ProviderError,"памяти") as err:
            await anext(events(httpx.Response(200,text=data)))
        self.assertNotIn("private-source",str(err.exception))
        with self.assertRaisesRegex(ProviderError,"^safe$"):
            await reject_response(httpx.Response(500,text="private-source"),"safe")
