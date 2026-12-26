import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Policy(Strict):
    mode: Literal["auto", "manual"] = "auto"
    residents: int = Field(0, ge=0)
    parallel: int = Field(1, ge=0)
    unit: Literal["GiB", "%"] = "GiB"
    ram: float = Field(0, ge=0, allow_inf_nan=False)
    gpu: float = Field(0, ge=0, allow_inf_nan=False)
    retention: Literal["release", "timer", "pressure"] = "timer"
    seconds: int = Field(300, ge=1, le=86400)

    @model_validator(mode="after")
    def check_budget(self):
        if max(self.ram, self.gpu) > (100 if self.unit == "%" else 2**30):
            raise ValueError("Недопустимый бюджет")
        return self

    def effective(self):
        return Policy(parallel=2) if self.mode == "auto" else self

    def cap(self, stats):
        from budget import Cost, GIB
        def convert(value, total):
            if not value:
                return 0
            return max(1, int(value * (stats.get(total, 0) / 100 if self.unit == "%" else GIB)))
        return Cost(convert(self.ram, "total"), convert(self.gpu, "gpuTotal"))


class Preferences(Strict):
    placement: Literal["gpu", "cpu"] = "gpu"
    model: str = Field("", max_length=160)
    context: int = Field(4096, ge=1024, le=16384, multiple_of=512)
    name: str = Field("UniversalAI", max_length=48)
    user: str = Field("", max_length=48)
    language: str = Field("русский", min_length=1, max_length=32)
    address: Literal["ты", "вы"] = "ты"
    tone: Literal["Дружелюбный", "Деловой", "Нейтральный"] = "Дружелюбный"
    detail: Literal["Кратко", "Сбалансированно", "Подробно"] = "Сбалансированно"
    humor: bool = False
    instruction: str = Field("", max_length=600)

    def prompt(self):
        return (f"Ты {self.name}. Язык ответа — {self.language}. "
                f"Обращайся на {self.address}. Имя собеседника: {self.user or 'не задано'}. "
                f"Стиль: {self.tone}. {self.detail}. "
                f"{'Умеренный юмор' if self.humor else 'Без юмора'}. {self.instruction}")


def pack(prefs, history, text, instruction=""):
    # Conservative UTF-8 byte budget, with space for chat template and response.
    system = prefs.prompt() + ("\n" + instruction if instruction else "")
    remaining = prefs.context - min(2048, prefs.context // 2) - 128
    remaining -= len(system.encode()) + len(text.encode())
    if remaining < 0:
        raise ValueError("Сократите сообщение или увеличьте контекст")
    pairs = []
    for row in reversed(history):
        if row["status"] != "done":
            continue
        remaining -= len(row["question"].encode()) + len(row["answer"].encode()) + 64
        if remaining < 0:
            break
        pairs.append(row)
    messages = [dict(role="system", content=system)]
    for row in reversed(pairs):
        messages.extend([dict(role="user", content=row["question"]),
                         dict(role="assistant", content=row["answer"])])
    messages.append(dict(role="user", content=text))
    return messages, len(history) - len(pairs)


def backup_v1(db: sqlite3.Connection, path: Path) -> None:
    target = path.with_name(f"{path.stem}.before-v2-{uuid4().hex}.db")
    pending = target.with_suffix(".partial")
    pending.touch(exist_ok=False)
    with closing(sqlite3.connect(pending)) as copy:
        db.backup(copy)
        if (copy.execute("PRAGMA user_version").fetchone()[0] != 1
                or copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or copy.execute("PRAGMA foreign_key_check").fetchone()):
            raise RuntimeError("Резервная копия не прошла проверку. Переход на v2 остановлен.")
    pending.rename(target)


class Store:
    def __init__(self, path: Path, *, isolated_v3=False, new_profile=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=.2)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > 4:
            self.db.close()
            raise RuntimeError("База создана более новой версией")
        if version == 1:
            try:
                backup_v1(self.db, path)
            except Exception:
                self.db.close()
                raise
        if not version:
            self.db.executescript("""
                BEGIN;
                CREATE TABLE conversations(id TEXT PRIMARY KEY, title TEXT NOT NULL,
                    updated TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE turns(id TEXT PRIMARY KEY, chat TEXT NOT NULL
                    REFERENCES conversations(id) ON DELETE CASCADE,
                    question TEXT, answer TEXT, model TEXT, status TEXT, metrics TEXT,
                    created TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE INDEX by_chat ON turns(chat);
                CREATE TABLE preferences(id INTEGER PRIMARY KEY, value TEXT NOT NULL);
                PRAGMA user_version=1;
                COMMIT;
            """)
        if version < 2:
            self.db.executescript("""
                BEGIN;
                CREATE TABLE library_sources(
                    id TEXT PRIMARY KEY, location TEXT UNIQUE NOT NULL, path TEXT NOT NULL,
                    folder INTEGER NOT NULL, snapshot TEXT NOT NULL, checked TEXT NOT NULL
                );
                PRAGMA user_version=2;
                COMMIT;
            """)
        self.v3 = version in (3, 4)
        if (isolated_v3 or (new_profile and version==0)) and not self.v3:
            from memory_schema import upgrade
            try:
                upgrade(self.db,path,fresh=version==0)
                self.v3 = True
            except BaseException:
                self.db.close()
                raise
        with self.db:
            self.db.execute("UPDATE turns SET status='interrupted' WHERE status='running'")

    def policy(self):
        row = self.db.execute("SELECT value FROM preferences WHERE id=2").fetchone()
        return Policy.model_validate_json(row[0]) if row else Policy()

    def save_policy(self, policy):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO preferences VALUES(2,?)", (policy.model_dump_json(),))

    def snapshot(self):
        fields = "id,title,project" if self.v3 else "id,title"
        chats = self.db.execute(f"SELECT {fields} FROM conversations ORDER BY updated DESC,rowid DESC")
        row = self.db.execute("SELECT value FROM preferences WHERE id=1").fetchone()
        prefs = Preferences.model_validate_json(row[0]) if row else Preferences()
        return dict(chats=list(map(dict, chats)), preferences=prefs)

    def save(self, prefs):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO preferences VALUES(1,?)", (prefs.model_dump_json(),))

    def history(self, chat):
        rows = self.db.execute("SELECT * FROM turns WHERE chat=? ORDER BY rowid", (chat,))
        result = [dict(dict(row), metrics=json.loads(row["metrics"])) for row in rows]
        if self.v3:
            from memory import render
            by_id = {r["id"]:r for r in result}
            for item in self.db.execute("""SELECT n.*,u.turn FROM used_notes u
                    JOIN turns t ON t.id=u.turn JOIN notes n ON n.id=u.note
                    WHERE t.chat=? ORDER BY u.rowid""",(chat,)):
                turn = by_id[item["turn"]]
                if "first" in turn["metrics"]:
                    turn.setdefault("used",[]).append(render(item))
                else:
                    turn["metrics"].pop("memoryCount",None)
        return result

    def edit(self, chat, title):
        with self.db:
            if title:
                self.db.execute("UPDATE conversations SET title=? WHERE id=?", (title, chat))
            else:
                self.db.execute("DELETE FROM conversations WHERE id=?", (chat,))

    def begin(self, req, label=None, metrics=None, notes=()):
        with self.db:
            if self.v3:
                self.db.execute("INSERT OR IGNORE INTO conversations(id,title,project) VALUES(?,?,?)",
                                (req.chat,req.text[:42],req.project))
                if not self.db.execute("SELECT 1 FROM conversations WHERE id=? AND project=?",
                                       (req.chat,req.project)).fetchone():
                    raise ValueError("Недопустимый проект")
            else:
                self.db.execute("INSERT OR IGNORE INTO conversations(id,title) VALUES(?,?)",
                                (req.chat, req.text[:42]))
            self.db.execute("UPDATE conversations SET updated=CURRENT_TIMESTAMP WHERE id=?", (req.chat,))
            self.db.execute("""INSERT INTO turns(id,chat,question,model,answer,status,metrics)
                                VALUES(?,?,?,?,'','running',?)""",
                            (req.id, req.chat, req.text, label or req.preferences.model, json.dumps(metrics or {})))

            if notes:
                self.db.executemany("INSERT INTO used_notes VALUES(?,?)",[(req.id,key) for key in notes])

    def finish(self, uid, answer, status, metrics):
        with self.db:
            self.db.execute("UPDATE turns SET answer=?, status=?, metrics=? WHERE id=?",
                            (answer, status, json.dumps(metrics), uid))

