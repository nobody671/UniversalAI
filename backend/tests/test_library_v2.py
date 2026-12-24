import unittest

from catalog import RELEASES, release_url


class CatalogTests(unittest.TestCase):
    def test_pins(self):
        for card in RELEASES.values():
            self.assertIn(card["revision"], release_url(card))
            for bad in [dict(repository="../x"), dict(filename="/a.gguf"), dict(revision="main"),
                        dict(sha256="wrong"), dict(size=0)]:
                with self.assertRaises(ValueError):
                    release_url(card | bad)

from recommendations import rank
from storage import Policy
from budget import GIB


class Recommendations(unittest.TestCase):
    def test_file_identity(self):
        from compatibility import assess

        card = next(iter(RELEASES.values()))
        meta = dict(name="display", path="test.gguf", sha256=card["sha256"], size=card["size"],
                    architecture=card["family"], quant=card["quant"], directoryChecked=True,
                    format="GGUF v3", parts=1, context=8192)
        model = dict(name="provider-key", path=meta["path"], family=card["family"],
                     version=card["version"], engine=card["engine"], size=meta["size"])
        stats = dict(ram=9*GIB, total=12*GIB, gpu=None)
        result = rank([model], [meta], "chat", 4096, stats, Policy(), assigned="provider-key")
        self.assertEqual(result[0]["name"], "provider-key")
        self.assertTrue(result[0]["tested"])
        for digest, expected in [(card["sha256"], "tested"), (None, "likely")]:
            report = assess(dict(meta,sha256=digest),card["engine"],card["version"],stats,4096)
            self.assertEqual(report["status"], expected)

    def test_rank(self):
        item = dict(name="mine",size=GIB)
        stats = dict(ram=9*GIB, total=12*GIB, gpu=None)
        result = rank([item], [], "chat",4096, stats,Policy())
        self.assertEqual((result[0]["name"],result[0]["device"]),("mine","CPU"))
        self.assertFalse(result[0]["tested"])
        self.assertTrue(rank([item], [], "chat",4096, stats,Policy(mode="manual",ram=.5))[0]["wait"])
        self.assertFalse(rank([item], [], "vision",4096, stats,Policy()))

import hashlib
from io import BytesIO
import httpx
from downloads import redirect, transfer
from providers import ProviderError


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_range(self):
        raw = b"sample"
        card = dict(next(iter(RELEASES.values())), size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        def server(req):
            if req.url.host=="huggingface.co":
                return httpx.Response(302,headers={"location":"https://us.aws.cdn.hf.co/test",
                    "x-linked-etag":tag, "x-linked-size":"6"})
            self.assertEqual(req.headers["range"],"bytes=3-")
            return httpx.Response(status, content=raw[3:],headers={"content-range":span})
        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
            for tag,status,span in [(card["sha256"],206,"bytes 3-5/6"),("changed",206,"bytes 3-5/6"),
                                    (card["sha256"],200,""),(card["sha256"],206,"bytes 2-4/6")]:
                out = BytesIO()
                out.write(raw[:3])
                if tag==card["sha256"] and status==206 and span=="bytes 3-5/6":
                    await transfer(client,card,out,lambda *_:None)
                    self.assertEqual(out.getvalue(),raw)
                else:
                    with self.assertRaises(ProviderError):
                        await transfer(client,card,out,lambda *_:None)
                    self.assertEqual(out.getvalue(),raw[:3])

    def test_redirect(self):
        for url in ("http://us.aws.cdn.hf.co/file","https://127.0.0.1/x","https://us.aws.cdn.hf.co.evil.test",
                    "https://x@us.aws.cdn.hf.co/file","https://us.aws.cdn.hf.co:8888/f"):
            with self.assertRaises(ProviderError):
                redirect(url)

import asyncio
from pathlib import Path
import tempfile
from unittest.mock import patch
from downloads import Downloads
from storage import Store
from library import Library
from test_library import fixture


class Installation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root/"test.db")
        self.addCleanup(self.store.db.close)
        self.library = Library(self.store)
        self.raw = fixture(self.root/"fixture.gguf")
        self.card = dict(next(iter(RELEASES.values())), filename="result.gguf",family="sample",
                         size=len(self.raw),sha256=hashlib.sha256(self.raw).hexdigest())
        patcher = patch.dict(RELEASES,{"test":self.card})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.jobs = Downloads(self.library,self.root,httpx.MockTransport(self.server))

    def server(self,req):
        if req.url.host=="huggingface.co":
            return httpx.Response(302,headers={"location":"https://us.aws.cdn.hf.co/test",
                "x-linked-etag":self.card["sha256"],"x-linked-size":str(len(self.raw))})
        return httpx.Response(200,content=self.raw)

    async def test_confirmation_is_bound_and_single_use(self):
        from fastapi import FastAPI
        from management import Management, mount_management

        service = Management(self.library, self.root, None, self.root)
        service.jobs = self.jobs
        self.addAsyncCleanup(service.close)
        api = FastAPI()
        mount_management(api, service)
        request = dict(action="download", id="test")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as client:
            async def submit(body, ticket):
                return (await client.post("/v1/manage", json=dict(request=body, ticket=ticket))).json()

            ticket = (await client.post("/v1/preview", json=request)).json()["ticket"]
            self.assertIn("error", await submit(dict(request, folder=str(self.root)), ticket))
            self.assertIn("error", await submit(request, ticket))
            self.assertFalse(self.jobs.rows)
            ticket = (await client.post("/v1/preview", json=request)).json()["ticket"]
            self.assertIn("rows", await submit(request, ticket))
            await self.jobs.active["test"]
            self.assertEqual(self.jobs.rows["test"]["state"], "ready")
            self.assertIn("error", await submit(request, ticket))

    async def test_complete(self):
        await self.jobs.submit("test")
        self.assertEqual(self.jobs.rows["test"]["state"],"ready", self.jobs.rows)
        self.assertEqual(self.library.snapshot()["entries"][0]["sha256"],self.card["sha256"])
        self.assertEqual(Downloads(self.library,self.root).rows["test"]["state"],"ready")
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM turns").fetchone()[0],0)

    async def test_collision(self):
        target = self.root/"result.gguf"
        target.write_bytes(b"existing")
        await self.jobs.submit("test",self.root)
        self.assertEqual(target.read_bytes(),b"existing")
        self.assertEqual(self.jobs.rows["test"]["state"],"error")

    async def test_invalid(self):
        self.raw = b"x"*len(self.raw)
        await self.jobs.submit("test")
        self.assertIn("SHA-256",self.jobs.rows["test"]["error"])
        self.assertFalse(self.library.snapshot()["entries"])

from recommendations import admission
from types import SimpleNamespace
from budget import Cost


class Budgets(unittest.TestCase):
    def test_limit(self):
        pool = SimpleNamespace(policy=Policy(mode="manual",residents=1),total=lambda: Cost(GIB,0),
                               sessions={"a": SimpleNamespace(model={"name":"a"})})
        stats = dict(ram=10*GIB,total=12*GIB,gpu=None)
        item = dict(name="b",size=GIB)
        self.assertIn("лимит", admission(item,"cpu",4096,stats,pool))
        self.assertIn("неизвестна", admission(item,"gpu",4096,stats,pool))

class Recovery(unittest.IsolatedAsyncioTestCase):
    setUp = Installation.setUp
    server = Installation.server
    async def test_cancel_stalled(self):
        started = asyncio.Event()
        async def stall(request):
            started.set()
            await asyncio.Event().wait()
        self.jobs.transport = httpx.MockTransport(stall)
        task = self.jobs.submit("test")
        await asyncio.wait_for(started.wait(),3)
        self.jobs.stop("test",True)
        await task
        self.assertEqual(self.jobs.rows["test"]["state"],"cancelled")
        self.assertFalse(self.library.snapshot()["entries"])

    async def test_restart_resume(self):
        from downloads import file_id
        async def broken(request):
            raise httpx.ReadError("offline")
        self.jobs.transport = httpx.MockTransport(broken)
        await self.jobs.submit("test")
        row = self.jobs.rows["test"]
        _,part,_ = self.jobs.paths(row)
        part.write_bytes(self.raw[:10])
        self.assertEqual(file_id(part), row["identity"])
        def resumed(req):
            if req.url.host=="huggingface.co":
                return self.server(req)
            self.assertEqual(req.headers["range"],"bytes=10-")
            return httpx.Response(206,content=self.raw[10:],headers={"content-range":f"bytes 10-{len(self.raw)-1}/{len(self.raw)}"})
        recovered = Downloads(self.library,self.root,httpx.MockTransport(resumed))
        await recovered.submit("test")
        self.assertEqual(recovered.rows["test"]["state"],"ready",recovered.rows)
        recovered.remove("test",SimpleNamespace(sessions={}))
        self.assertFalse((self.root/"models"/"result.gguf").exists())
        self.assertFalse(self.library.snapshot()["entries"])

    async def test_protect_replaced(self):
        await self.jobs.submit("test")
        path = self.root/"models"/"result.gguf"
        path.rename(self.root/"original.gguf")
        path.write_bytes(b"other")
        with self.assertRaises(ProviderError):
            self.jobs.remove("test",SimpleNamespace(sessions={}))
        self.assertEqual(path.read_bytes(),b"other")

    async def test_no_space(self):
        with patch("downloads.shutil.disk_usage",return_value=SimpleNamespace(free=0)):
            await self.jobs.submit("test")
        self.assertIn("места",self.jobs.rows["test"]["error"])

    async def test_queue_and_pause(self):
        await self.jobs.lock.acquire()
        task = self.jobs.submit("test")
        await asyncio.sleep(0)
        self.jobs.stop("test")
        self.jobs.lock.release()
        await task
        self.assertEqual(self.jobs.rows["test"]["state"],"paused")
        await self.jobs.submit("test")
        self.assertEqual(self.jobs.rows["test"]["state"],"ready")

    async def test_disk_registration_dedup(self):
        from library import Selection
        await self.library.register(Selection(paths=[str(self.root/"fixture.gguf")],folder=False))
        with self.assertRaises(ProviderError):
            self.jobs.submit("test")
        with self.assertRaises(ProviderError):
            self.jobs.submit("https://example.invalid/x")

    async def test_interrupted_import(self):
        from library import Selection
        from importer import Importer
        lib = await self.library.register(Selection(paths=[str(self.root/"fixture.gguf")],folder=False))
        service = Importer(self.root)
        entered = asyncio.Event()
        async def hold(_):
            entered.set()
            await asyncio.Event().wait()
        with patch("importer.Ollama.connect",hold):
            task=service.start(lib["entries"][0])
            await asyncio.wait_for(entered.wait(),3)
            service.cancel()
            await asyncio.gather(task,return_exceptions=True)
            self.assertEqual(service.progress["state"],"cancelled")
            self.assertEqual((self.root/"fixture.gguf").read_bytes(),self.raw)
