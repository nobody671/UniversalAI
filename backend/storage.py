import json
import sqlite3
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Preferences(Strict):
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


def pack(prefs, history, text):
    # Conservative UTF-8 byte budget, with space for chat template and response.
    system = prefs.prompt()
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


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=.2)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            raise RuntimeError("База создана более новой версией")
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
        with self.db:
            self.db.execute("UPDATE turns SET status='interrupted' WHERE status='running'")

    def snapshot(self):
        chats = self.db.execute("SELECT id,title FROM conversations ORDER BY updated DESC,rowid DESC")
        row = self.db.execute("SELECT value FROM preferences WHERE id=1").fetchone()
        prefs = Preferences.model_validate_json(row[0]) if row else Preferences()
        return dict(chats=list(map(dict, chats)), preferences=prefs)

    def save(self, prefs):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO preferences VALUES(1,?)", (prefs.model_dump_json(),))

    def history(self, chat):
        rows = self.db.execute("SELECT * FROM turns WHERE chat=? ORDER BY rowid", (chat,))
        return [dict(dict(row), metrics=json.loads(row["metrics"])) for row in rows]

    def edit(self, chat, title):
        with self.db:
            if title:
                self.db.execute("UPDATE conversations SET title=? WHERE id=?", (title, chat))
            else:
                self.db.execute("DELETE FROM conversations WHERE id=?", (chat,))

    def begin(self, req):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO conversations(id,title) VALUES(?,?)",
                            (req.chat, req.text[:42]))
            self.db.execute("UPDATE conversations SET updated=CURRENT_TIMESTAMP WHERE id=?", (req.chat,))
            self.db.execute("""INSERT INTO turns(id,chat,question,model,answer,status,metrics)
                                VALUES(?,?,?,?,'','running','{}')""",
                            (req.id, req.chat, req.text, req.preferences.model))

    def finish(self, uid, answer, status, metrics):
        with self.db:
            self.db.execute("UPDATE turns SET answer=?, status=?, metrics=? WHERE id=?",
                            (answer, status, json.dumps(metrics), uid))

