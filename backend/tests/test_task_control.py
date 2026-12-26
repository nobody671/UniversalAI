import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from permission_gate import Gate
from task_executor import Executor, Synthetic, Task, State
from test_task_executor import fixture, Registry, command, plan


class Control(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root/"a.txt").write_text("fixture")
        self.spec = fixture()
        self.gate = Gate(Registry([self.spec]))
        self.gate.level(3)
        self.gate.register("root", str(self.root), "directory")
        self.raw = plan(command())
        self.calls = []

    def job(self, handler=None, task=None, gate=None, **options):
        def record(args, stop):
            self.calls.append(args.value)
            return {"ok": True}
        binding = Synthetic(self.spec, handler or record, lambda a, r: r.ok, True)
        return Executor(gate or self.gate, (binding,), task or Task("p","c","goal"),
                        self.raw, **options)

    def approve(self, job):
        self.assertEqual(job.run(1).state, State.WAITING)
        self.assertTrue(self.gate.decide(self.gate.pending[job.progress.task.id][0], True))

    def test_idle_control(self):
        ready = Event()
        job = self.job(available=ready)
        self.assertEqual(job.run(1).state, State.BLOCKED)
        ready.set()
        self.approve(job)
        job.pause()
        self.assertEqual(job.progress.state, State.PAUSED)
        self.assertFalse(self.gate.pending)
        self.assertEqual(job.resume(1).state, State.WAITING)
        job.cancel()
        self.assertEqual(job.progress.state, State.CANCELLED)
        self.assertFalse(self.gate.tasks or self.gate.pending or self.calls)

    def test_timeout_waiting(self):
        job = self.job(timeout=.1)
        self.approve(job)
        job._timer.join(1)
        self.assertEqual(job.progress.state, State.TIMEOUT)
        self.assertFalse(self.gate.pending or self.gate.tasks)

    def test_stop(self):
        for mode in ("cancel","timeout","revoke"):
            started = Event()
            def slow(args, stop):
                started.set()
                stop.wait(2)
                return {"ok":True}
            job = self.job(slow, timeout=.2 if mode=="timeout" else None)
            key = self.gate.grant(job._scope, self.spec.id, "root","task",recursive=True)
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(job.run, 1)
                self.assertTrue(started.wait(1))
                start = time.perf_counter()
                if mode=="cancel":
                    other = self.job()
                    self.approve(other)
                    job.cancel()
                    self.assertEqual(other.run(1).state, State.COMPLETED)
                elif mode=="revoke":
                    self.gate.revoke(key)
                self.assertEqual(future.result(1).state, State.UNKNOWN)
                self.assertTrue(job.drained(1))
                print(mode, round((time.perf_counter()-start)*1000,1), "ms")
                self.assertFalse(self.gate.active or self.gate.tasks)

    def test_pause_between_steps(self):
        self.raw = plan(command(value="a"), command(value="b"))
        def handler(args, stop):
            job.pause()
            return {"ok":True}
        job = self.job(handler)
        self.approve(job)
        self.assertEqual(job.run(1).state, State.PAUSED)
        self.assertEqual(job.progress.completed, 1)
        self.assertEqual(job.resume(1).state, State.WAITING)
        job.cancel()
        self.assertEqual(job.progress.state, State.PARTIAL)

    def test_duplicate_owners(self):
        task = Task("p", "c", "one")
        def attempt(_):
            try:
                return self.job(task=task)
            except ValueError:
                return None
        with ThreadPoolExecutor(8) as pool:
            jobs = list(filter(None,pool.map(attempt, range(40))))
        self.assertEqual(len(jobs),1)
        self.approve(jobs[0])
        self.assertEqual(jobs[0].run(1).state,State.COMPLETED)
        self.assertIsNone(attempt(0))
        self.assertEqual(len(self.calls),1)

    def test_late_result(self):
        entered, release = Event(), Event()
        def late(args, stop):
            entered.set()
            release.wait(2)
            self.calls.append("late")
            return {"ok":True}
        job = self.job(late)
        self.approve(job)
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(job.run, 1)
            self.assertTrue(entered.wait(1))
            job.cancel()
            snapshot = result.result(1)
            self.assertEqual(snapshot.state, State.UNKNOWN)
            self.assertFalse(job.drained())
            release.set()
            self.assertTrue(job.drained(1))
            self.assertEqual(job.run(1), snapshot)
            self.assertEqual(self.calls, ["late"])

    def test_revoke_waiters(self):
        for available in (Event(), None):
            job = self.job(available=available)
            self.assertEqual(job.run(1).state, State.BLOCKED if available else State.WAITING)
            self.gate.revoke()
            self.assertFalse(self.gate.pending or self.gate.tasks)
            self.assertEqual(job.run(1).state, State.FAILED)
            self.assertFalse(self.calls)
            self.gate.level(3)
            self.gate.register("root", str(self.root), "directory")

    def test_contract_timeout(self):
        self.spec = self.spec.model_copy(update={"timeout":1})
        self.gate = Gate(Registry([self.spec]))
        self.gate.register("root", str(self.root), "directory")
        self.gate.level(3)
        def block(args, stop):
            stop.wait(3)
            return {"ok":True}
        job = self.job(block)
        self.approve(job)
        start = time.perf_counter()
        self.assertEqual(job.run(1).state, State.UNKNOWN)
        self.assertTrue(job.drained(1))
        print("contract timeout", round((time.perf_counter()-start)*1000,1), "ms")
