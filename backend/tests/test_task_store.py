from contextlib import closing
import sqlite3

from memory_schema import validate
from permission_schema import upgrade
from storage import Store
from task_store import Checkpoints, CheckpointError, upgrade_fixture
from task_executor import Task, State
import test_task_control as control


class Persistence(control.unittest.TestCase):
    setUp = control.Control.setUp
    job = control.Control.job
    approve = control.Control.approve

    def database(self):
        path = self.root/"test.db"
        with closing(Store(path, isolated_v3=True).db) as db:
            db.execute("INSERT INTO projects VALUES('p','Example')")
            db.commit()
        upgrade(path)
        return path

    def test_backup_and_rollback(self):
        path = self.database()
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE task_claims(id)")
        with self.assertRaises(sqlite3.Error):
            upgrade_fixture(path)
        with closing(sqlite3.connect(path)) as db:
            validate(db,4)
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='task_snapshots'").fetchone())
            db.execute("DROP TABLE task_claims")
        backup = upgrade_fixture(path)
        for file, version in ((backup,4),(path,5)):
            with closing(sqlite3.connect(file)) as db:
                validate(db,version)
                self.assertEqual(db.execute("SELECT title FROM projects WHERE id='p'").fetchone()[0],"Example")
        with self.assertRaises(RuntimeError):
            upgrade_fixture(path)

    def test_checkpoints(self):
        path = self.database()
        upgrade_fixture(path)
        with closing(Checkpoints(path)) as store:
            with self.assertRaises(sqlite3.OperationalError):
                Checkpoints(path)
            job = self.job(store=store)
            key = job.progress.task.id
            self.approve(job)
            self.assertEqual(store.read(key)["state"],State.WAITING)
            job.run(1)
            self.assertEqual(store.read(key)["state"],State.COMPLETED)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT task FROM task_claims").fetchall(),[(key,)])

    def test_private(self):
        path = self.database()
        upgrade_fixture(path)
        before = path.read_bytes()
        with closing(Checkpoints(path)) as store:
            task = Task("p","c","private sentinel",private=True)
            job = self.job(task=task,store=store)
            self.approve(job)
            job.run(1)
            self.assertIsNone(store.read(task.id))
        self.assertEqual(before,path.read_bytes())

    def test_write_failure(self):
        path = self.database()
        upgrade_fixture(path)
        store = Checkpoints(path)
        job = self.job(store=store)
        self.approve(job)
        store.close()
        with self.assertRaises(CheckpointError):
            job.run(1)
        self.assertFalse(self.calls or self.gate.tasks or self.gate.pending)
        self.assertEqual(job.run(1).state,State.FAILED)

    def test_restart_duplicate(self):
        path = self.database()
        upgrade_fixture(path)
        task = Task("p","c","goal")
        with closing(Checkpoints(path)) as store:
            job = self.job(task=task,store=store)
            self.approve(job)
            job.run(1)
        with closing(Checkpoints(path)) as store:
            gate = control.Gate(self.gate.registry)
            with self.assertRaises(CheckpointError):
                self.job(task=task,gate=gate,store=store)
            self.assertFalse(gate.tasks)
            self.assertEqual(len(self.calls),1)

    def test_crashes(self):
        import subprocess
        import sys
        import time

        path = self.database()
        upgrade_fixture(path)
        start = time.perf_counter()
        for stage, expected, effects in (
                ("approved", State.INTERRUPTED, 0), ("intent", State.UNKNOWN, 0),
                ("invoke", State.UNKNOWN, 0), ("effect", State.UNKNOWN, 1),
                ("verify", State.UNKNOWN, 1), ("verified", State.UNKNOWN, 1),
                ("between", State.PARTIAL, 1), ("complete", State.COMPLETED, 2)):
            with self.subTest(stage=stage):
                child = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c",
                    "import sys; sys.path.insert(0,'tests'); import task_crash_fixture as f; f.main()",
                    str(path),stage], capture_output=True,text=True,timeout=10)
                self.assertEqual(child.returncode,37,child.stderr)
                key, token, *markers = child.stdout.splitlines()
                self.assertEqual(markers,["effect"]*effects)
                self.assertFalse(self.gate.decide(token, True))
                with closing(Checkpoints(path)) as store:
                    data = store.read(key)
                    self.assertEqual(data["state"],expected)
                    self.assertEqual(data["task"]["constraints"],["local"])
                    self.assertNotIn(token,str(data))
                    if stage in ("between","complete"):
                        self.assertEqual(data["operations"][0]["result"],'{"ok":true}')
                with closing(Checkpoints(path)) as reopened:
                    self.assertEqual(reopened.read(key),data)
                with closing(sqlite3.connect(path)) as db:
                    validate(db,5)
        print("8 crashes + recovery",round(time.perf_counter()-start,3),"s")

    def test_loss_after_effect(self):
        path = self.database()
        upgrade_fixture(path)
        store = Checkpoints(path)
        def effect(args, stop):
            self.calls.append(1)
            store.close()
            return {"ok":True}
        job = self.job(effect,store=store)
        self.approve(job)
        with self.assertRaises(CheckpointError):
            job.run(1)
        self.assertEqual(job.run(1).state,State.UNKNOWN)
        self.assertFalse(self.gate.tasks or self.gate.active)
        with closing(Checkpoints(path)) as reopened:
            self.assertEqual(reopened.read(job.progress.task.id)["state"],State.UNKNOWN)
        self.assertEqual(self.calls,[1])
