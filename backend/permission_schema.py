"""Explicit offline upgrade only. Never called on application startup."""
from contextlib import closing
from pathlib import Path
import sqlite3
from uuid import uuid4

from memory_schema import validate


def upgrade(path: Path):
    if not path.is_file() or path.is_symlink() or path.is_junction():
        raise ValueError("Ожидался файл v3")
    with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, timeout=.2)) as db:
        db.execute("PRAGMA locking_mode=EXCLUSIVE")
        db.execute("BEGIN EXCLUSIVE")
        db.commit()
        validate(db, 3)
        db.execute("SELECT id FROM projects LIMIT 1")
        backup = path.with_name(path.stem+".before-v4-"+uuid4().hex+".db")
        backup.touch(exist_ok=False)
        with closing(sqlite3.connect(backup)) as copy:
            db.backup(copy)
            validate(copy, 3)
        db.execute("BEGIN EXCLUSIVE")
        for table in ("permission_resources", "permission_rules"):
            db.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.execute("PRAGMA user_version=4")
        validate(db, 4)
        db.commit()
        return backup
