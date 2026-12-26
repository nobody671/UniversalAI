"""Offline test schema only. No application profile lookup or startup migration."""
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
from threading import Lock
from uuid import uuid4

from memory_schema import validate


class CheckpointError(RuntimeError):
    pass


def _open(path: Path):
    if not path.is_file() or path.is_symlink() or path.is_junction():
        raise ValueError("Нужна существующая изолированная база")
    db = sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, timeout=.1, check_same_thread=False)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA locking_mode=EXCLUSIVE")
        db.execute("BEGIN EXCLUSIVE")
        db.commit()
        return db
    except BaseException:
        db.close()
        raise


def upgrade_fixture(path: Path):
    with closing(_open(path)) as db:
        validate(db, 4)
        for table in ("permission_rules", "permission_resources"):
            db.execute(f"SELECT id,body FROM {table} LIMIT 0")
        backup = path.with_name(path.stem+".before-v5-"+uuid4().hex+".db")
        backup.touch(exist_ok=False)
        with closing(sqlite3.connect(backup)) as copy:
            db.backup(copy)
            validate(copy, 4)
        with db:
            db.execute("BEGIN EXCLUSIVE")
            db.execute("CREATE TABLE task_snapshots(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("CREATE TABLE task_claims(operation TEXT PRIMARY KEY, task TEXT NOT NULL)")
            db.execute("PRAGMA user_version=5")
            validate(db, 5)
        return backup


class Checkpoints:
    """One exclusive owner per isolated test DB. Other processes fail closed."""
    def __init__(self, path: Path):
        self._lock = Lock()
        self._db = _open(path)
        try:
            validate(self._db, 5)
            self._recover()
        except BaseException:
            self.close()
            raise

    def _recover(self):
        # Recovery only seals snapshots. Never parse commands into executable plans.
        with self._db as db:
            db.execute("BEGIN EXCLUSIVE")
            rows = db.execute("SELECT id,body FROM task_snapshots").fetchall()
            for key, body in rows:
                snapshot = json.loads(body)
                state = snapshot["state"]
                if snapshot["task"]["id"] != key or snapshot["task"]["private"]:
                    raise CheckpointError("Неверная область снимка")
                if state in ("completed", "failed", "partial", "unknown", "timeout",
                             "cancelled", "interrupted"):
                    continue
                ops = snapshot["operations"]
                index = next(i for i, op in enumerate(ops) if op["state"] != "completed")
                current = ops[index]
                if current["state"] != state:
                    raise CheckpointError("Несогласованное состояние")
                if state in ("running", "verifying"):
                    target = "unknown"
                elif state in ("ready", "waiting_approval", "paused", "waiting_resources"):
                    target = "interrupted"
                else:
                    raise CheckpointError("Неизвестное состояние")
                current.update(state=target, reason="Сбой, требуется ручная проверка")
                snapshot["state"] = "partial" if index and target == "interrupted" else target
                db.execute("UPDATE task_snapshots SET body=? WHERE id=?", (json.dumps(snapshot),key))

    def close(self):
        with self._lock:
            self._db.close()

    def read(self, task_id):
        with self._lock:
            row = self._db.execute("SELECT body FROM task_snapshots WHERE id=?", (task_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def save(self, steps, progress, *, create=False, claim=None):
        if progress.task.private:
            raise CheckpointError("Временная задача")
        snapshot = asdict(progress)
        snapshot["commands"] = [s.command for s in steps]
        body = json.dumps(snapshot, ensure_ascii=False)
        key = progress.task.id
        try:
            with self._lock, self._db as db:
                if create:
                    db.execute("INSERT INTO task_snapshots VALUES(?,?)", (key, body))
                elif db.execute("UPDATE task_snapshots SET body=? WHERE id=?", (body,key)).rowcount != 1:
                    raise CheckpointError("Контрольная точка отсутствует")
                if claim:
                    db.execute("INSERT INTO task_claims VALUES(?,?)", (claim,key))
        except sqlite3.Error:
            raise CheckpointError("Не удалось записать состояние или обнаружен повтор") from None
