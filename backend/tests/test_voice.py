import asyncio
import base64
import unittest
from uuid import uuid4

from budget import Cost, GIB
from sessions import Pool
from storage import Policy
from voice import Speech, VoiceManager, Whisper


class Monitor:
    async def sample(self, fresh):
        return dict(ram=8*GIB, total=16*GIB)


class Fixture:
    name = "fixture"
    cost = Cost(GIB)

    async def run(self, req):
        await asyncio.sleep(0.1)
        return dict(text="fixture")


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.pool = Pool(Monitor(), Policy())
        self.manager = VoiceManager(self.pool, {k: [Fixture()] for k in ("tts", "stt")})

    def test_strict(self):
        for invalid in [dict(path="record.wav"), dict(pcm="A"*1280001),
                        dict(language="--output"), dict(text="a"*321)]:
            with self.assertRaises(ValueError):
                Speech(kind="stt", id=uuid4(), engine="fixture", **invalid)

    async def test_cancel_one(self):
        stt = Speech(kind="stt", id=uuid4(), engine="fixture")
        tts = Speech(kind="tts", id=uuid4(), engine="fixture")
        a, b = [asyncio.create_task(self.manager.execute(r)) for r in (stt, tts)]
        await asyncio.sleep(.01)
        self.assertEqual(self.pool.total(), Cost(2*GIB))
        self.assertIn("error", await self.manager.execute(stt))
        self.assertFalse(self.manager.stop(str(uuid4())))
        self.assertTrue(self.manager.stop(str(stt.id)))
        self.assertIn("error", await a)
        self.assertEqual(await b, dict(text="fixture"))
        self.assertEqual(self.pool.total(), Cost())
        self.assertFalse(self.manager.running)

    async def test_low_budget(self):
        self.pool.policy = Policy(mode="manual", ram=.25)
        r = await self.manager.execute(Speech(kind="tts", id=uuid4(), engine="fixture"))
        self.assertIn("RAM", r["error"])
        self.assertEqual(self.pool.total(), Cost())

    async def test_silence(self):
        for raw in (bytes(6400), bytes(1), bytes(6401)):
            r = await Whisper().run(Speech(kind="stt", id=uuid4(), engine="fixture",
                                          pcm=base64.b64encode(raw).decode()))
            self.assertIn("error", r)

    async def test_stale_engine(self):
        r = await self.manager.execute(Speech(kind="stt", id=uuid4(), engine="else"))
        self.assertIn("error", r)
        self.assertFalse(self.pool.auxiliary)
