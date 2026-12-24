"""Synthetic metadata only. These fixtures contain no model weights."""
import struct
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from catalog import recommend
from gguf import Cancelled, inspect_header
from library import Library, Selection, scan
from storage import Preferences, Store


def string(text):
    data = text.encode()
    return struct.pack("<Q", len(data)) + data


def fixture(path, kind="model", **extra):
    fields = {"general.architecture": "sample", "general.type": kind,
              "general.name": "Образец", "general.file_type": 15, "sample.context_length": 2048,
              **extra}
    data = struct.pack("<4sIQQ", b"GGUF", 3, 1, len(fields))
    for key, value in fields.items():
        data += string(key)
        data += struct.pack("<II", 4, value) if isinstance(value, int) else struct.pack("<I", 8) + string(value)
    data += string("fixture") + struct.pack("<IQIQ", 1, 1, 0, 0)
    data += bytes(-len(data) % 32 + 4)
    path.write_bytes(data)
    return data


class LibraryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "library.db"
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.db.close())
        self.library = Library(self.store)
        self.file = self.root / "sample.gguf"
        self.original = fixture(self.file)
        self.folder = Selection(paths=[str(self.root)], folder=True)

    async def test_scope(self):
        nested = self.root / "sub"
        nested.mkdir()
        fixture(nested / "second.gguf")
        result = await self.library.register(Selection(paths=[str(self.root)], folder=True, recursive=False))
        self.assertFalse(result["sources"][0]["recursive"])
        self.assertEqual(len(result["entries"]), 1)
        self.assertEqual(len((await self.library.register(self.folder))["entries"]), 2)

    async def test_persistence_and_duplicates(self):
        await self.library.register(self.folder)
        single = Selection(paths=[str(self.file)], folder=False)
        self.assertEqual((await self.library.register(single))["added"], 0)
        self.assertEqual((await self.library.register(single))["added"], 0)
        self.store.db.close()
        self.store = Store(self.path)
        result = Library(self.store).snapshot()
        self.assertEqual(len(result["sources"]), 2)
        self.assertEqual(len(result["entries"]), 1)
        item = result["entries"][0]
        self.assertEqual((item["quant"], item["context"], item["name"]), ("Q4_K_M", 2048, "Образец"))
        self.assertEqual(self.file.read_bytes(), self.original)

    async def test_v1_migration(self):
        self.store.save(Preferences(user="Fixture"))
        self.store.db.execute("INSERT INTO conversations(id, title) VALUES('c', 'sample')")
        self.store.db.execute("INSERT INTO turns(id,chat,answer,status,metrics) VALUES('t','c','hello','done','{}')")
        self.store.db.executescript("DROP TABLE library_sources; PRAGMA user_version=1;")
        self.store.db.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.snapshot()["preferences"].user, "Fixture")
        self.assertFalse(Library(self.store).snapshot()["entries"])
        self.assertEqual(self.store.history("c")[0]["answer"], "hello")
        backup, = self.root.glob("library.before-v2-*.db")
        with closing(sqlite3.connect(backup)) as copy:
            self.assertEqual(copy.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(copy.execute("SELECT answer FROM turns").fetchone()[0], "hello")

    async def test_backup_failure_preserves_v1(self):
        self.store.db.executescript("DROP TABLE library_sources; PRAGMA user_version=1;")
        self.store.db.close()
        with patch("storage.backup_v1", side_effect=OSError("full disk")):
            with self.assertRaises(OSError):
                Store(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='library_sources'").fetchone())

    async def test_cancel(self):
        stop = Event()
        stop.set()
        with self.assertRaises(Cancelled):
            scan(self.folder, stop)
        self.assertFalse(self.library.snapshot()["entries"])

    async def test_cancel_before_commit(self):
        def cancel_after_header(path, stop):
            item = inspect_header(path, stop)
            stop.set()
            return item

        with patch("library.inspect_header", side_effect=cancel_after_header):
            result = await self.library.register(Selection(paths=[str(self.file)], folder=False))
        self.assertIn("отменено", result["error"])
        self.assertFalse(self.library.snapshot()["sources"])
        self.assertIsNone(self.library.stop)

    async def test_hard_link(self):
        alias = self.root / "alias.gguf"
        alias.hardlink_to(self.file)
        with patch("library.inspect_header") as reader:
            result = await self.library.register(self.folder)
            reader.assert_not_called()
        self.assertEqual(result["sources"][0]["skipped"], 2)

    async def test_projector_and_parts(self):
        fixture(self.root / "visual.gguf", "mmproj")
        sub = self.root / "sub"
        sub.mkdir()
        for i in range(2):
            fixture(sub / f"part{i}.gguf", **{"split.count": 3, "split.no": i})
        rows = (await self.library.register(self.folder))["entries"]
        main = next(r for r in rows if r["path"] == str(self.file))
        self.assertEqual(main["projectors"], [str(self.root / "visual.gguf")])
        self.assertEqual([r["present"] for r in rows if r["parts"] == 3], [2, 2])

    async def test_missing_and_invalid(self):
        single = Selection(paths=[str(self.file)], folder=False)
        await self.library.register(single)
        self.file.unlink()
        self.assertIn("error", await self.library.register(single))
        self.assertEqual(len(self.library.snapshot()["entries"]), 1)
        self.file.write_bytes(b"GGUF" + b"\xff" * 100)
        with self.assertRaises(ValueError):
            inspect_header(self.file, Event())
        sources = (await self.library.register(self.folder))["sources"]
        self.assertEqual(next(s for s in sources if s["folder"])["skipped"], 1)

    async def test_refresh_changes_and_warnings(self):
        await self.library.register(self.folder)
        self.assertEqual((await self.library.register(self.folder))["changed"], 0)
        self.file.write_bytes(b"broken")
        result = await self.library.register(self.folder)
        self.assertEqual(result["changed"], 1)
        self.assertIn("сигнатуры", result["sources"][0]["warnings"][0])
        single = Selection(paths=[str(self.file)], folder=False)
        self.assertIn("сигнатуры", (await self.library.register(single))["error"])

    async def test_reject_unsafe_selection(self):
        for path in [self.root / ".." / "outside.gguf", self.path, Path("relative.gguf")]:
            result = await self.library.register(Selection(paths=[str(path)], folder=False))
            self.assertIn("error", result)

    def test_suggestion(self):
        card = dict(task="chat", engine="sample", quant="Q4", family="toy",
                    context=4096, ram=8, gpu=4, evidence="Fixture")
        model = dict(card, name="example", digest="test")
        with patch.dict("catalog.VERIFIED", {"test":card}, clear=True):
            stats = dict(ram=10, gpu=6)
            self.assertEqual(recommend([model], stats, "chat", 4096)["name"], "example")
            for changes, memory, task, context in [
                ({"digest":"unknown"}, stats, "chat", 4096), ({"quant":"other"}, stats, "chat", 4096),
                ({"family":"other"}, stats, "chat", 4096), ({}, stats, "code", 4096),
                ({}, stats, "chat", 8192), ({}, dict(ram=1, gpu=1), "chat", 4096),
            ]:
                self.assertNotIn("name", recommend([model | changes], memory, task, context))
