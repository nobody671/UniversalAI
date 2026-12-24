import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
from pydantic import ValidationError

from chat import Manager, Send, Cancel
from budget import estimate, shortage
from provider import local
from storage import Store, Preferences, pack


class Fake:
    async def models(self):
        return [{"name": "fixture", "size": 1, "text": True}]

    async def stream(self, name, messages, context, placement):
        yield {"delta": "ответ"}
        if messages[-1]["content"] == "wait":
            await asyncio.sleep(10)
        yield {"done": True}

    async def reset(self):
        pass


def turn(text):
    return Send(chat=str(uuid4()), id=str(uuid4()), text=text, preferences=Preferences(model="fixture"))


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.db.close())
        self.manager = Manager(self.store, Fake())
        from unittest.mock import AsyncMock
        self.manager.monitor.sample = AsyncMock(return_value=dict(ram=16*2**30, gpu=None))

    def test_cloud(self):
        row = dict(name="test:4b", size=50, details={"format": "gguf"})
        self.assertTrue(local(row))
        for change in (dict(name="test:cloud"), dict(name="test:4b-cloud"), dict(remote_host="x"),
                       dict(remote_model="x"), dict(name="../x"), dict(size=0)):
            self.assertFalse(local(row | change))

    def test_budget(self):
        need = estimate({"size": 4_000_000_000}, 4096, "cpu")
        self.assertTrue(shortage({"ram": 2_000_000_000, "gpu": None}, need, need))
        with self.assertRaises(ValueError):
            pack(Preferences(), [], "я" * 3000)

    def test_context_and_persona(self):
        for size in (0, 2049, 32768):
            with self.assertRaises(ValidationError):
                Preferences(context=size)
        prefs = Preferences(context=1024, user="Илья", instruction="Пиши кратко")
        previous = dict(question="старое", answer="я" * 900, status="done")
        messages, omitted = pack(prefs, [previous], "Привет")
        self.assertIn("Илья", messages[0]["content"])
        self.assertIn("Пиши кратко", messages[0]["content"])
        self.assertEqual(omitted, 1)
        self.assertEqual(len(messages), 2)

    async def test_unavailable_model(self):
        req = turn("Привет")
        req.preferences.model = "not-installed"
        stream = (await self.manager.generate(req)).body_iterator
        self.assertEqual([json.loads(s)["status"] async for s in stream][-1], "error")
        self.assertFalse(self.manager.jobs)
        self.assertFalse(self.store.history(req.chat))

    def test_interrupted(self):
        req = turn("пример")
        self.store.begin(req)
        self.store.db.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.history(req.chat)[0]["status"], "interrupted")
        self.assertEqual(self.store.history(str(uuid4())), [])

    async def test_history(self):
        req = turn("вопрос")
        response = await self.manager.generate(req)
        self.assertEqual([json.loads(s)["status"] async for s in response.body_iterator][-1], "done")
        self.store.save(req.preferences)
        self.store.db.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.snapshot()["preferences"], req.preferences)
        history = self.store.history(req.chat)
        self.assertEqual(pack(Preferences(model="another"), history, "ещё")[0][-2]["content"], "ответ")
        self.store.edit(req.chat, "новое")
        self.assertEqual(self.store.snapshot()["chats"][0]["title"], "новое")
        self.store.edit(req.chat, None)
        self.assertFalse(self.store.history(req.chat))

    async def test_queue(self):
        first, second = turn("wait"), turn("2")
        a = (await self.manager.generate(first)).body_iterator
        await anext(a)
        await anext(a)
        b = (await self.manager.generate(second)).body_iterator
        self.assertEqual(json.loads(await anext(b))["status"], "queued")
        for req, stream in [(second, b), (first, a)]:
            await self.manager.cancel(Cancel(id=req.id))
            self.assertEqual([json.loads(s)["status"] async for s in stream][-1], "cancelled")
        self.assertFalse(self.manager.jobs)
        self.assertFalse(self.manager.pool.sessions)

