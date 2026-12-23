"""Isolated test profiles and synthetic GGUF directories, no model data."""
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from compatibility import GIB, MIB, assess, memory, kv_stride
from gguf import inspect_header
from library import describe_groups
from test_library import fixture


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.stats = dict(ram=10 * GIB, gpu=6 * GIB)
        self.model = dict(family="sample", quant="Q4_K_M", context=4096, format="gguf",
                          size=2 * GIB, engine="demo", version="1", capabilities=["completion"])
        self.tested = dict(self.model, digest="known")
        self.profiles = patch.dict("compatibility.VERIFIED", {"known": self.model}, clear=True)
        self.profiles.start()
        self.addCleanup(self.profiles.stop)

    def report(self, model, version="1", context=4096):
        return assess(model, "demo", version, self.stats, context)

    def test_evidence(self):
        self.assertEqual(self.report(self.tested)["status"], "tested")
        for changed in (dict(digest="unseen"), dict(size=1), dict(path="file", directoryChecked=True)):
            self.assertEqual(self.report(self.tested | changed)["status"], "likely")
        self.assertEqual(self.report(self.tested, context=2048)["status"], "likely")
        for version in (None, "2"):
            self.assertEqual(self.report(self.tested, version)["status"], "unknown")
        for changed in (dict(family=None), dict(quant=None), dict(context=None)):
            self.assertEqual(self.report(self.tested | changed)["status"], "unknown")

    def test_obstacles(self):
        for changed in (dict(format="other"), dict(context=2048), dict(capabilities=[]),
                        dict(kind="mmproj"), dict(groupError="incomplete")):
            self.assertEqual(self.report(self.tested | changed)["status"], "blocked")
        self.assertIsNone(self.report(dict(self.tested, kind="mmproj"))["memory"])
        self.assertEqual(self.report(dict(self.tested, context=2048))["memory"]["best"]["context"], 2048)

    def test_kv(self):
        dims = {"block_count": 32, "embedding_length": 2048, "attention.head_count": 16,
                "attention.head_count_kv": 4}
        self.assertEqual(kv_stride(dims), 65536)
        self.assertIsNone(kv_stride(dict(dims, block_count=0)))
        self.assertIsNone(kv_stride({}))
        result = memory(dict(self.model, dimensions=dims), self.stats, 4096)
        self.assertEqual(result["cache"], 256 * MIB)
        self.assertGreater(result["gpuNeed"], result["weights"] + result["cache"])
        self.assertEqual(result["placement"], "GPU")

    def test_alternatives(self):
        cpu = memory(self.model, dict(self.stats, gpu=None), 4096)
        self.assertEqual(cpu["best"]["placement"], "CPU")
        self.assertTrue(cpu["approximate"])
        small = memory(self.model, dict(ram=2 * GIB, gpu=4 * GIB, load=99), 4096)
        self.assertIsNone(small["placement"])
        self.assertLess(small["best"]["context"], 4096)
        self.assertTrue(any("загружен" in msg for msg in small["advice"]))
        self.assertIsNone(memory(self.model, dict(ram=GIB, gpu=GIB), 4096)["best"])
        self.stats.update(ram=GIB, gpu=GIB)
        self.assertEqual(self.report(self.tested)["status"], "tested")

    def test_split(self):
        with tempfile.TemporaryDirectory() as root:
            entries = []
            for n in range(2):
                path = Path(root) / f"demo-0000{n+1}-of-00002.gguf"
                fixture(path, **{"split.count": 2, "split.no": n, "split.tensors.count": 2})
                entries.append(dict(inspect_header(path, Event()), path=str(path)))
            describe_groups(entries)
            self.assertEqual(entries[1]["weightBytes"], sum(v["size"] for v in entries))
            for changes in (dict(part=1), dict(quant="different"), dict(totalTensors=3)):
                pair = [entries[0].copy(), entries[1] | changes]
                describe_groups(pair)
                self.assertIn("groupError", pair[0])
            describe_groups(entries[:1])
            self.assertIn("Неполный", entries[0]["groupError"])

    def test_directory(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "fixture.gguf"
            raw = fixture(path, **{"clip.vision.projector_type": "fixture"})
            self.assertEqual(inspect_header(path, Event())["kind"], "mmproj")
            for bad in (raw[:-4], raw.replace(b"GGUF", b"FAKE"), raw[:4] + bytes(4) + raw[8:]):
                path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    inspect_header(path, Event())
            fixture(path, **{"general.alignment": 3})
            with self.assertRaises(ValueError):
                inspect_header(path, Event())
