"""Synthetic GGUF, mock loopback transport. No model execution."""
from pathlib import Path
import tempfile
import unittest
from threading import Event

import httpx
from gguf import inspect_header
from llamacpp import authorize, events, file_key, obstacle, validate_source, verify_runtime
from providers import ProviderError
from test_library import fixture


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_auth_fail_closed(self):
        for status in (200, 404, 500):
            async with httpx.AsyncClient(base_url="http://127.0.0.1",
                    transport=httpx.MockTransport(lambda req: httpx.Response(status))) as client:
                with self.assertRaises(ProviderError):
                    await authorize(client, {})
        def fake(req):
            return httpx.Response(401, headers={"access-control-allow-origin": "*"})
        async with httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(fake)) as client:
            with self.assertRaises(ProviderError):
                await authorize(client, {})

    async def test_sse(self):
        data = 'data: {"choices":[{"delta":{"content":"Привет"}}]}\n\n'
        end = 'data: {"choices":[{"finish_reason":"stop"}],"usage":{"completion_tokens":2}}\n'
        response = httpx.Response(200, text=data + end + "data: [DONE]\n")
        rows = [e async for e in events(response)]
        self.assertEqual(rows[0]["delta"], "Привет")
        self.assertEqual(rows[1]["tokens"], 2)
        for malformed in (data, data + end, "data: [DONE]", "invalid"):
            with self.assertRaises(ProviderError):
                _ = [e async for e in events(httpx.Response(200, text=malformed))]

    def test_identity_and_modification(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "пример модели.gguf"
            raw = fixture(f)
            item = dict(inspect_header(f, Event()), path=str(f))
            self.assertIsNone(obstacle(item))
            validate_source(item)
            self.assertNotEqual(file_key(item), file_key(dict(item, size=1)))
            self.assertTrue(obstacle(dict(item, parts=2)))
            self.assertTrue(obstacle(dict(item, kind="mmproj")))
            f.write_bytes(raw + b"changed")
            with self.assertRaises(ProviderError):
                validate_source(item)
            f.unlink()
            with self.assertRaises(ProviderError):
                validate_source(item)

    def test_runtime_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "fixture.exe"
            exe.write_bytes(b"fixture")
            with self.assertRaises(ProviderError):
                verify_runtime(exe, {"fixture.exe":"incorrect"})
            with self.assertRaises(ProviderError):
                verify_runtime(exe, {})
