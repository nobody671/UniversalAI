"""Explicit v2 -> v3 upgrade. No side effects on import."""
from contextlib import closing
from pathlib import Path
import sqlite3
from uuid import uuid4


SCHEMA = """
CREATE TABLE projects(id TEXT PRIMARY KEY, title TEXT NOT NULL UNIQUE);
INSERT INTO projects VALUES('','');
ALTER TABLE conversations ADD COLUMN project TEXT NOT NULL DEFAULT '';
CREATE INDEX scope_chats ON conversations(project,updated);
CREATE TABLE notes(
 rownum INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, project TEXT NOT NULL REFERENCES projects(id),
 kind TEXT NOT NULL CHECK(kind IN ('fact','task')),
 text TEXT NOT NULL, goal TEXT NOT NULL, constraints TEXT NOT NULL, next_step TEXT NOT NULL,
 source TEXT REFERENCES turns(id) ON DELETE CASCADE,
 origin TEXT NOT NULL, status TEXT NOT NULL, slot TEXT NOT NULL,
 created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE INDEX scope_notes ON notes(project,kind,updated);
CREATE INDEX note_sources ON notes(source);
CREATE INDEX note_slots ON notes(project,slot,status);
CREATE TABLE used_notes(turn TEXT REFERENCES turns(id) ON DELETE CASCADE,
 note TEXT REFERENCES notes(id) ON DELETE CASCADE, PRIMARY KEY(turn,note));
CREATE INDEX note_turns ON used_notes(note);
CREATE VIRTUAL TABLE note_search USING fts5(body, scope, tokenize='unicode61');
CREATE TRIGGER note_insert AFTER INSERT ON notes WHEN new.status='active' BEGIN
 INSERT INTO note_search(rowid,body,scope) VALUES(new.rowid,
 new.goal||' '||new.constraints||' '||new.text||' '||new.next_step,
 'scope'||replace(new.project,'-',''));
END;
CREATE TRIGGER note_delete AFTER DELETE ON notes BEGIN
 DELETE FROM note_search WHERE rowid=old.rowid;
END;
CREATE TRIGGER note_update AFTER UPDATE ON notes BEGIN
 DELETE FROM used_notes WHERE note=old.id;
 DELETE FROM note_search WHERE rowid=old.rowid;
 INSERT INTO note_search(rowid,body,scope) SELECT new.rowid,
 new.goal||' '||new.constraints||' '||new.text||' '||new.next_step,
 'scope'||replace(new.project,'-','') WHERE new.status='active';
END;
PRAGMA user_version=3;
"""


def validate(db, version):
    if (db.execute("PRAGMA user_version").fetchone()[0]!=version
            or db.execute("PRAGMA integrity_check").fetchone()[0]!="ok"
            or db.execute("PRAGMA foreign_key_check").fetchone()):
        raise RuntimeError("Не пройдена проверка SQLite")


def upgrade(db, path: Path, *, fresh=False):
    validate(db,2)
    if db.in_transaction:
        raise RuntimeError("База занята")
    tables = ("conversations","turns","preferences","library_sources")
    def counts(conn):
        return tuple(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables)
    original = counts(db)
    backup = None
    if not fresh and str(path)!=":memory:":
        backup = path.with_name(f"{path.stem}.before-v3-{uuid4().hex}.db")
        partial = backup.with_suffix(".partial")
        partial.touch(exist_ok=False)
        with closing(sqlite3.connect(partial)) as copy:
            db.backup(copy)
            validate(copy,2)
            if counts(copy)!=original:
                raise RuntimeError("Неполная резервная копия")
        partial.rename(backup)
    try:
        db.executescript("BEGIN IMMEDIATE;\n"+SCHEMA)
        validate(db,3)
        if counts(db)!=original:
            raise RuntimeError("Изменилось число записей")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return backup


def migrate_existing(path: Path):
    """Call only offline with explicit authorization. Never create an absent database."""
    if not path.is_file() or path.is_symlink() or path.is_junction():
        raise ValueError("Ожидался файл существующей SQLite")
    with closing(sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=1)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA locking_mode=EXCLUSIVE")
        db.execute("BEGIN EXCLUSIVE")
        db.commit()
        return upgrade(db,path)
