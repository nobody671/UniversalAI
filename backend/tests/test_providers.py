"""Isolated provider routing and backwards compatibility tests."""
import json
from pathlib import Path
import tempfile
import unittest

from providers import Providers, ProviderError
from storage import Store


class Stub:
    def __init__(self, key, fail=False):
        self.key = self.engine = key
        self.fail = fail
        self.stopped = False

    async def models(self):
        if self.fail:
            raise OSError()
        return [self.key]

    async def reset(self):
        self.stopped = True


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_isolation(self):
        for fail in (True, False):
            a, b = Stub("primary", fail), Stub("extra", not fail)
            providers = Providers(a, b)
            self.assertEqual(await providers.models(), ["extra" if fail else "primary"])
            self.assertIs(providers.resolve("old:1"), a)
            self.assertIs(providers.resolve("@extra:old:1"), b)
            for name in ("@other:x", "@extra:", "@primary:1"):
                with self.assertRaises(ProviderError):
                    providers.resolve(name)
            await providers.reset()
            self.assertTrue(a.stopped and b.stopped)

    def test_existing_preferences(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "old.db")
            with store.db:
                store.db.execute("INSERT INTO preferences VALUES(1,?)", (json.dumps(
                    {"model":"old:1", "name":"Test", "instruction":"sample"}),))
            old = store.snapshot()["preferences"]
            self.assertEqual((old.name, old.model, old.placement), ("Test", "old:1", "gpu"))
            old.model = "@extra:example"
            store.save(old)
            store.db.close()
            store = Store(Path(d) / "old.db")
            self.assertEqual(store.snapshot()["preferences"].instruction, "sample")
            self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 2)
            store.db.close()
