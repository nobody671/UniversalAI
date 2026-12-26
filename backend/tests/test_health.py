import http.client
import os
import secrets
import subprocess
import sys
import unittest
from pathlib import Path


class HealthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.token = secrets.token_hex(32)
        cls.child = subprocess.Popen(
            [sys.executable, "-I", "-B", str(Path(__file__).parents[1] / "main.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            env=dict(os.environ, UNIVERSAL_TEST="1"),
        )
        cls.child.stdin.write(cls.token + "\n")
        cls.child.stdin.flush()
        cls.port = int(cls.child.stdout.readline().split()[0])
        for _ in range(50):
            try:
                if cls.call() == 200:
                    return
            except ConnectionRefusedError:
                pass
        raise RuntimeError("Not ready")

    @classmethod
    def tearDownClass(cls):
        cls.child.stdin.close()
        cls.child.stdout.close()
        if cls.child.wait(5) != 0:
            raise RuntimeError("Unclean exit")

    @classmethod
    def call(cls, path="/v1/health", **extra):
        headers = {"Authorization": "Bearer " + cls.token, "Origin": "app://universalai"}
        headers.update(extra)
        connection = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=3)
        try:
            connection.request("GET", path, headers={k: v for k, v in headers.items() if v})
            response = connection.getresponse()
            assert not response.getheader("Access-Control-Allow-Origin")
            body = response.read()
            if response.status == 200:
                assert body == b'{"status":"ok"}'
            return response.status
        finally:
            connection.close()

    def test_auth(self):
        for value in (None, "Bearer wrong", "Bearer é"):
            self.assertEqual(self.call(Authorization=value), 401)

    def test_boundary(self):
        self.assertEqual(self.call(Origin="https://invalid.example"), 403)
        self.assertEqual(self.call(Origin=None), 403)
        self.assertEqual(self.call(Host="other"), 403)

    def test_health(self):
        self.assertEqual(self.call(), 200)
        self.assertEqual(self.call("/docs"), 404)
        self.assertEqual(self.call("/v1/health?x=1"), 400)

    def test_chat_guard(self):
        for token, body, expected in [
            ("wrong", b"{}", 401),
            (self.token, b'{"chat":"bad","url":"https://invalid.example"}', 422),
            (self.token, b"x" * 65537, 400),
        ]:
            with self.subTest(expected=expected):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
                try:
                    conn.request("POST", "/v1/send", body, {
                        "Origin": "app://universalai", "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    })
                    self.assertEqual(conn.getresponse().status, expected)
                finally:
                    conn.close()

    def test_audio_boundary(self):
        for token, body, expected in [
            ("wrong", b"{}", 401),
            (self.token, b'{"path":"sample.wav"}', 422),
            (self.token, b" " * 65537 + b"{}", 422),
            (self.token, b" " * 1284097, 400),
        ]:
            with self.subTest(expected=expected):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
                try:
                    conn.request("POST", "/v1/speech", body, {
                        "Origin": "app://universalai", "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    })
                    self.assertEqual(conn.getresponse().status, expected)
                finally:
                    conn.close()

    def test_limit(self):
        self.assertIn(429, [self.call() for _ in range(31)])
