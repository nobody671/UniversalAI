from budget import Cost, estimate, shortage, GIB
from hardware import Monitor, resources
from llamacpp import LlamaCpp
from pathlib import Path
from provider import Ollama
from scheduler import Priority, Ticket, Scheduler
from sessions import Pool
from storage import Policy, Store, Preferences
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import Mock, patch
import asyncio
import tempfile
import time
import unittest


class HardwareTests(unittest.IsolatedAsyncioTestCase):
    async def test_coalesce(self):
        probe = Mock(return_value=dict(measured=time.monotonic()))
        monitor = Monitor(probe)
        await asyncio.gather(*(monitor.sample() for _ in range(10)))
        await monitor.sample()
        self.assertEqual(probe.call_count, 1)
        await monitor.sample(True)
        self.assertEqual(probe.call_count, 2)

    def test_multi_and_invalid(self):
        for raw in (b"10,20,1\n30,40,2", b"unknown", b"50,20,1"):
            with patch("hardware.gpu_snapshot", return_value=raw):
                self.assertIsNone(resources()["gpu"])

    def test_skip_repeated_gpu_queries(self):
        stale = SimpleNamespace(info={"name": "nvidia-smi.exe"})
        with patch("hardware.psutil.process_iter",return_value=[stale,stale]), \
                patch("hardware.subprocess.Popen") as launch, patch("hardware._retry_after", 0):
            self.assertIsNone(resources()["gpu"])
            launch.assert_not_called()

    def test_driver_timeout(self):
        import subprocess
        with patch("hardware.psutil.process_iter",return_value=[]), patch("hardware.subprocess.Popen") as launch, \
                patch("hardware.Job") as job, patch("hardware._retry_after", 0):
            launch.return_value.wait.side_effect = subprocess.TimeoutExpired("probe", 2)
            for _ in range(2):
                self.assertIsNone(resources()["gpu"])
            launch.assert_called_once()
            job.return_value.close.assert_called_once()


class BudgetTests(unittest.TestCase):
    def test_separate(self):
        cost = estimate({"size": 3*GIB}, 4096, "gpu")
        stats = dict(ram=64*GIB, gpu=GIB)
        self.assertIn("VRAM", shortage(stats, cost, cost))
        self.assertIn("RAM", shortage(dict(ram=GIB, gpu=64*GIB), cost, cost))
        self.assertIn("неизвестна", shortage(dict(stats, gpu=None), cost, cost))
        self.assertFalse(shortage(stats, Cost(), cost))
        self.assertIn("лимит", shortage(stats, Cost(), cost, Cost(gpu=GIB)))

    def test_context_and_cpu(self):
        small, big = [estimate({"size": GIB}, n, "cpu") for n in (1024, 8192)]
        self.assertGreater(big.ram, small.ram)
        self.assertFalse(shortage(dict(ram=12*GIB), big, big))
        self.assertTrue(shortage(dict(ram=12*GIB, measured=0), big, big))


class SettingsTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"test.db"
            store = Store(path)
            store.save(Preferences(user="sample"))
            self.assertEqual(store.policy().mode, "auto")
            policy = Policy(mode="manual", unit="%", ram=25, gpu=50, residents=123, parallel=0)
            store.save_policy(policy)
            store.db.close()
            store = Store(path)
            self.assertEqual(store.policy(), policy)
            self.assertEqual(store.snapshot()["preferences"].user, "sample")
            self.assertEqual(policy.cap(dict(total=16*GIB, gpuTotal=4*GIB)), Cost(4*GIB, 2*GIB))
            store.db.close()

    def test_validation(self):
        for args in (dict(unit="%", ram=101), dict(seconds=0), dict(parallel=-1), dict(ram=float("inf"))):
            with self.assertRaises(ValueError):
                Policy(**args)
        self.assertEqual(Policy(residents=1).effective().residents, 0)


class Worker:
    parallel_workers = True

    def __init__(self):
        self.reset = AsyncMock()

    def spawn(self):
        return Worker()


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stats = dict(total=32*GIB, ram=20*GIB, gpu=6*GIB)
        self.pool = Pool(SimpleNamespace(sample=AsyncMock(return_value=self.stats)), Policy())
        self.source = Worker()

    async def take(self, name, size=1):
        req = SimpleNamespace(id=name, preferences=Preferences())
        return (await self.pool.claim(self.source, dict(name=name), Cost(GIB, size*GIB), req, "gpu"))[0]

    async def test_atomic_and_targeted(self):
        a,b = await asyncio.gather(self.take("a"), self.take("b"))
        self.assertIsNone(b)
        a.state = "active"
        self.assertFalse(await self.pool.release(a.uid))
        b = await self.take("b")
        self.assertIsNot(a.worker, b.worker)
        await self.pool.finish(a, False)
        a.worker.reset.assert_awaited_once()
        b.worker.reset.assert_not_called()
        await self.pool.finish(b, True)
        again = await self.take("b")
        self.assertIs(again, b)
        self.assertEqual(self.pool.total(), Cost(GIB, GIB))
        await self.pool.close()

    async def test_uncertain_release(self):
        a = await self.take("a")
        a.worker.reset.side_effect = OSError()
        with self.assertRaises(OSError):
            await self.pool.finish(a, False)
        self.assertEqual(self.pool.total().ram, GIB)
        self.assertEqual(a.state, "uncertain")


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_workers(self):
        files = LlamaCpp(Path("fixture"), None)
        files.exe, files.hashes = "mock", {}
        for source in (files, Ollama()):
            a,b = source.spawn(), source.spawn()
            self.assertTrue(a.managed and b.managed)
            self.assertFalse(source.managed)
            self.assertIsNot(a, b)
            self.assertEqual(await a.resident({}), (False, None))
            await a.reset()
            await b.reset()


class EvictionTests(unittest.IsolatedAsyncioTestCase):
    setUp = SessionTests.setUp
    take = SessionTests.take

    async def test_timer_and_busy(self):
        a = await self.take("a")
        await self.pool.finish(a, True)
        a.touched -= 310
        again = await self.take("a")
        await self.pool.maintain()
        self.assertIs(again, a)
        a.worker.reset.assert_not_called()
        await self.pool.finish(a, True)
        a.touched -= 310
        await self.pool.maintain()
        a.worker.reset.assert_awaited_once()

    async def test_pressure_lru(self):
        self.pool.policy = Policy(mode="manual", retention="pressure", residents=2)
        a = await self.take("a")
        await self.pool.finish(a, True)
        b = await self.take("b")
        await self.pool.finish(b, True)
        self.assertIsNone(await self.take("c"))
        a.worker.reset.assert_awaited_once()
        b.worker.reset.assert_not_called()
        self.stats["gpu"] = 1
        await self.pool.maintain()
        b.worker.reset.assert_awaited_once()
        self.assertIsNone(await self.take("c"))

    async def test_no_eviction_for_impossible_request(self):
        a = await self.take("a")
        await self.pool.finish(a, True)
        self.pool.policy = Policy(mode="manual", gpu=2)
        self.assertIsNone(await self.take("b", 3))
        a.worker.reset.assert_not_called()

    async def test_residents_independent_of_parallel(self):
        self.pool.policy = Policy(mode="manual", parallel=1, residents=0)
        for i in range(4):
            a = await self.take(str(i))
            a.state = "active"
            self.assertIsNone(await self.take("other"))
            await self.pool.finish(a, True)
        self.assertEqual(len(self.pool.sessions), 4)
        self.source.parallel_workers = False
        self.pool.policy = Policy(mode="manual", parallel=0)
        self.assertIsNotNone(await self.take("0"))
        self.assertIsNone(await self.take("1"))
        await self.pool.close()

    async def test_physical_capacity(self):
        self.stats.update(gpuTotal=6*GIB)
        a = await self.take("a", 4)
        a.state = "active"
        self.assertIsNone(await self.take("b", 2))

    async def test_release(self):
        self.pool.policy = Policy(mode="manual", retention="release")
        a = await self.take("a")
        await self.pool.finish(a, True)
        self.assertFalse(self.pool.sessions)


class SchedulingTests(unittest.IsolatedAsyncioTestCase):
    def test_age(self):
        urgent = Ticket(Priority.INTERACTIVE, 10)
        old = Ticket(Priority.BACKGROUND, 1)
        self.assertLess(urgent.rank(10), old.rank(10))
        self.assertLess(old.rank(12), urgent.rank(12))

    async def test_cancel_wait(self):
        scheduler = Scheduler(SimpleNamespace(claim=AsyncMock(return_value=(None, "Недостаточно RAM"))))
        frames = []
        task = asyncio.create_task(scheduler.acquire(SimpleNamespace(id="a"), None, {}, Cost(), "cpu", frames.append))
        await asyncio.sleep(.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(scheduler.waiting)
        self.assertEqual(frames[0]["reason"], "Недостаточно RAM")

    async def test_timeout_and_alternatives(self):
        from providers import ProviderError
        scheduler = Scheduler(SimpleNamespace(claim=AsyncMock(return_value=(None, "Недостаточно VRAM"))))
        with patch("scheduler.time") as clock:
            clock.monotonic.side_effect = [0, 0, 0, 21]
            with self.assertRaisesRegex(ProviderError, "VRAM.*контекст"):
                await scheduler.acquire(SimpleNamespace(id="a"), None, {}, Cost(), "gpu", lambda _: None)
        self.assertFalse(scheduler.waiting)
