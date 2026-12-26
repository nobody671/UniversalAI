import asyncio
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from fastapi import HTTPException
from budget import GIB
from chat import Manager, Send
from memory import Command
from providers import ProviderError
from storage import Store, Preferences
from task_lab import Lab, Request, State
from voice import VoiceManager, Speech
from test_voice import Fixture


class Stats:
    ram = gpu = 8*GIB

    async def sample(self, fresh):
        return dict(ram=self.ram, gpu=self.gpu, total=16*GIB, gpuTotal=8*GIB)


class Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        store = Store(root/"chat.db", isolated_v3=True)
        self.addCleanup(store.db.close)
        self.manager = Manager(store, None)
        self.manager.pool.monitor = self.stats = Stats()
        self.manager.lab = self.lab = Lab(self.manager, root)
        self.addAsyncCleanup(self.lab.close)
        self.req = Request(chat=str(uuid4()), action="start")

    def start(self, **kw):
        self.req = self.req.model_copy(update=kw)
        data = self.lab.command(self.req)
        self.req = self.req.model_copy(update={"key":data["key"]})
        return self.lab.lookup(self.req)

    def act(self, action):
        t = self.lab.lookup(self.req)
        token = t.gate.pending.get(self.req.key, ("",))[0]
        return self.lab.command(self.req.model_copy(update=dict(action=action,ticket=token)))

    async def test_memory(self):
        memory = self.manager.memory
        project = memory.execute(Command(action="project",text="lab"))["created"]
        with memory.db:
            key = memory.save(Command(action="save", project=project, kind="task",
                                      goal="marker", constraints="local", text="test"))
        t = self.start(project=project,note=key)
        req = Send(chat=self.req.chat,id=str(uuid4()),task=key,project=project,
                   preferences=Preferences(),text="review")
        self.act("approve")
        await t.driver
        for model in ("a","b"):
            req.preferences.model = model
            text = self.lab.context(req)
            self.assertIn("marker",text)
            self.assertIn("local",text)
            self.assertIn('"completed": 1',text)
        with self.assertRaises(HTTPException):
            self.lab.context(req.model_copy(update={"project":""}))
        memory.execute(Command(action="archive", project=project, uid=key))
        with self.assertRaises(ProviderError):
            self.lab.context(req)
        self.assertTrue(self.lab.events)
        self.assertNotIn("marker",str(self.lab.events))

    async def test_private(self):
        t = self.start(temporary=True)
        self.act("approve")
        await t.driver
        self.manager.forget_temporary(self.req)
        self.assertFalse(self.lab.events or self.lab.items or self.manager.temporary)
        self.assertFalse(self.manager.store.history(self.req.chat))

    async def test_pressure(self):
        for attr in ("ram","gpu"):
            setattr(self.stats, attr, 1)
            t = self.start(scenario="accelerated")
            self.act("approve")
            await asyncio.sleep(.05)
            self.assertEqual(t.status()["state"],State.BLOCKED)
            setattr(self.stats, attr, 8*GIB)
            await asyncio.wait_for(t.driver,2)
            self.assertEqual(t.count,1)
            self.act("cancel")
            self.assertFalse(self.manager.pool.auxiliary)

    async def test_concurrent_voice(self):
        t = self.start(scenario="slow")
        self.act("approve")
        voice = VoiceManager(self.manager.pool, {"tts":[Fixture()]})
        audio = asyncio.create_task(voice.execute(Speech(kind="tts",id=uuid4(),engine="fixture")))
        await asyncio.sleep(.04)
        self.act("cancel")
        await t.driver
        self.assertEqual(t.status()["state"],State.UNKNOWN)
        self.assertEqual(await audio,dict(text="fixture"))
        self.assertFalse(self.manager.pool.auxiliary)

    async def test_late(self):
        t = self.start(scenario="hang")
        self.act("approve")
        await asyncio.sleep(4.3)
        self.assertEqual(t.status()["state"],State.UNKNOWN)
        self.assertTrue(t.status()["busy"])
        await t.driver
        self.assertEqual(t.status()["done"],0)
        self.assertFalse(self.manager.pool.auxiliary)

    async def test_old_approval_and_stop(self):
        t = self.start(scenario="ram")
        ticket = t.gate.pending[self.req.key][0]
        self.act("pause")
        self.act("resume")
        with self.assertRaises(HTTPException):
            self.lab.command(self.req.model_copy(update=dict(action="approve",ticket=ticket)))
        self.act("approve")
        await asyncio.sleep(.05)
        self.lab.stop_all()
        await t.driver
        self.assertEqual(t.status()["state"], State.CANCELLED)
        self.assertIn(State.BLOCKED, [e["state"] for e in self.lab.events])
        self.assertFalse(self.manager.pool.auxiliary)

    async def test_all_steps_and_denial(self):
        t = self.start()
        for i in range(3):
            self.act("approve")
            await t.driver
            self.assertEqual(t.job.progress.completed,i+1)
        self.assertEqual(t.status()["state"],State.COMPLETED)
        self.assertEqual(len({e["operation"] for e in self.lab.events}),3)
        self.act("dismiss")
        t = self.start()
        self.assertEqual(self.act("deny")["state"],State.FAILED)
        self.assertEqual(t.count,0)
