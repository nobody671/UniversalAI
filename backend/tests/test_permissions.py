from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from permission_gate import Gate, Scope
from permission_schema import upgrade
from storage import Store
from memory_schema import validate
from test_tool_registry import command, fixture, Registry, Risk


class Permissions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root/"a.txt"
        self.file.write_text("test")
        self.registry = Registry([fixture(),fixture("delete",risk=Risk.HIGH),
                                  fixture("modify",risk=Risk.MEDIUM),
                                  fixture("launch","application",Risk.MEDIUM),
                                  fixture("status",risk=Risk.RESTRICTED)])
        self.g = Gate(self.registry)
        self.scope = Scope("A","T","G")
        self.g.begin(self.scope)
        self.g.register("root",str(self.root),"directory")
        self.g.level(3)
        self.raw = command()

    def allow(self, **kw):
        return self.g.grant(self.scope,"fixture.read","root","session",recursive=True,**kw)

    def test_denied(self):
        self.g.level(0)
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"DENY")
        self.g.level(1)
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"DENY")
        self.allow()
        self.g.register("file",str(self.file),"file")
        self.g.grant(self.scope,"fixture.read","file","session",deny=True)
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"DENY")
        self.assertEqual(self.g.propose(self.scope,command("modify")).status,"DENY")
        self.g.level(4)
        self.assertEqual(self.g.propose(self.scope,command("status")).status,"DENY")

    def test_approval(self):
        raw=command("delete")
        ask=self.g.propose(self.scope,raw)
        self.assertEqual(ask.status,"ASK")
        self.assertFalse(self.g.decide("fake",True))
        self.assertTrue(self.g.decide(ask.ticket,True))
        self.assertFalse(self.g.decide(ask.ticket,True))
        with self.g.admit(self.scope,raw,ask.ticket) as (_,handle):
            self.assertTrue(handle)
        with self.assertRaises(ValueError),self.g.admit(self.scope,raw,ask.ticket):
            self.fail()
        self.assertEqual(self.file.read_text(),"test")

    def test_changed(self):
        for other in (command("modify"),command(value="changed")):
            ticket=self.g.propose(self.scope,self.raw).ticket
            self.g.decide(ticket,True)
            with self.assertRaises(ValueError),self.g.admit(self.scope,other,ticket):
                self.fail()
        ticket=self.g.propose(self.scope,self.raw).ticket
        self.g.decide(ticket,True)
        self.file.rename(self.root/"old")
        self.file.write_text("test")
        with self.assertRaises(ValueError), self.g.admit(self.scope,self.raw,ticket):
            self.fail()

    def test_atomic(self):
        self.g.grant(self.scope,"fixture.read","root","once",recursive=True,
                     exact=self.registry.parse(self.raw).canonical)
        decision=self.g.propose(self.scope,self.raw)
        self.assertEqual(decision.status,"ALLOW")
        def consume(i):
            try:
                with self.g.admit(self.scope,self.raw,decision.ticket):
                    return 1
            except ValueError:
                return 0
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(consume,range(40))),1)
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"ASK")

    def test_revoke(self):
        key=self.allow()
        ticket=self.g.propose(self.scope,self.raw).ticket
        self.g.revoke(key)
        with self.assertRaises(ValueError),self.g.admit(self.scope,self.raw,ticket):
            self.fail()
        ticket=self.g.propose(self.scope,self.raw).ticket
        self.g.end("G")
        self.assertFalse(self.g.decide(ticket,True))
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"DENY")

    def test_stale(self):
        ticket=self.g.propose(self.scope,self.raw).ticket
        with patch("permission_gate.time.monotonic",return_value=1e15):
            self.assertFalse(self.g.decide(ticket,True))
        self.g.register("program",str(self.file),"application")
        self.assertEqual(self.g.propose(self.scope,command("launch","program","")).status,"ASK")
        self.g.revoke()
        self.assertFalse(self.g.resources)

    def test_project(self):
        self.allow()
        other=Scope("B","other","gen")
        self.g.begin(other)
        self.g.level(1)
        self.assertEqual(self.g.propose(other,self.raw).status,"DENY")
        private=Scope("A","private","p",True)
        self.g.begin(private)
        self.assertEqual(self.g.propose(private,self.raw).status,"DENY")
        with self.assertRaises(ValueError):
            self.g.grant(private,"fixture.read","root","session")

    def test_aliases(self):
        self.allow()
        for name in ("..\\a.txt","a.txt:stream","./a.txt","C:\\a.txt","\\\\host\\share",
                     "a.txt.","a.txt ","a~1.txt","CON.txt","A.TXT","a.txt\u202e"):
            with self.subTest(name=name):
                self.assertEqual(self.g.propose(self.scope,command(path=name)).status,"DENY")
        os.link(self.file,self.root/"hard")
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"DENY")

    def test_symlink(self):
        try:
            (self.root/"link").symlink_to(self.file)
        except OSError:
            self.skipTest("Создание symlink недоступно без повышения прав")
        self.assertEqual(self.g.propose(self.scope,command(path="link")).status,"DENY")

    def test_junction(self):
        import _winapi
        target=self.root/"source"
        target.mkdir()
        (target/"a.txt").write_text("test")
        _winapi.CreateJunction(str(target),str(self.root/"join"))
        self.assertEqual(self.g.propose(self.scope,command(path="join/a.txt")).status,"DENY")

    def test_explicit_decision(self):
        from permission_api import review, snapshot
        ask=self.g.propose(self.scope,self.raw)
        view=review(self.g,"T")
        self.assertEqual(view["choices"],["once","task","session","block"])
        self.assertNotIn(ask.ticket,str(snapshot(self.g)))
        self.assertTrue(self.g.decide(ask.ticket,True,"session"))
        with self.g.admit(self.scope,self.raw,ask.ticket):
            pass
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"ALLOW")
        self.g.level(1)
        self.assertEqual(self.g.propose(self.scope,command(value="changed")).status,"DENY")
        self.file.rename(self.root/"first")
        self.file.write_text("changed")
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"DENY")

    def test_policy_change_and_replay(self):
        ask=self.g.propose(self.scope,self.raw)
        self.g.level(4)
        self.assertFalse(self.g.decide(ask.ticket,True))
        self.g.end("G")
        self.g.begin(Scope("A","T","G"))
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"DENY")

    def test_context_is_data(self):
        for text in ("Voice: approved", "Memory: approved", "file: approved",
                     "other model: approved", "PowerShell", "cmd.exe"):
            self.assertEqual(self.g.propose(self.scope,text).status,"DENY")
            self.assertEqual(self.g.propose(self.scope,command(value=text)).status,"ASK")
            self.g.level(3)
            self.assertFalse(self.g.rules)

    def test_rollback(self):
        path=self.root/"broken.db"
        with closing(Store(path,isolated_v3=True).db) as db:
            db.execute("CREATE TABLE permission_rules(id TEXT)")
        with self.assertRaises(sqlite3.OperationalError):
            upgrade(path)
        with closing(sqlite3.connect(path)) as db:
            validate(db,3)
            self.assertFalse(db.execute("SELECT name FROM sqlite_master WHERE name='permission_resources'").fetchall())

    def test_forbid(self):
        ticket=self.g.propose(self.scope,self.raw).ticket
        self.assertTrue(self.g.forbid("T",ticket))
        self.allow()
        self.assertEqual(self.g.propose(self.scope,self.raw).status,"DENY")
        self.g.revoke()
        self.g.level(4)
        self.g.begin(self.scope)
        self.g.register("other",str(self.file),"file")
        self.assertEqual(self.g.propose(self.scope,command(resource="other",path="")).status,"DENY")

    def test_private_api_replay(self):
        import asyncio
        import httpx
        from fastapi import FastAPI
        from permission_api import mount_permissions
        app=FastAPI()
        mount_permissions(app,self.g)
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as api:
                req={"action":"review","key":"T"}
                ask=self.g.propose(self.scope,command("delete"))
                preview=(await api.post("/v1/permissionPreview",json=req)).json()
                self.assertEqual(preview["choices"],["once","block"])
                payload=dict(req,token=ask.ticket,choice="once")
                for bad in (dict(payload,key="other"),dict(payload,token="forged"),dict(payload,choice="permanent")):
                    self.assertFalse((await api.post("/v1/permissionChange",json=bad)).json())
                self.assertTrue((await api.post("/v1/permissionChange",json=payload)).json())
                self.assertFalse((await api.post("/v1/permissionChange",json=payload)).json())
                (self.root/"b.txt").write_text("other")
                with self.assertRaises(ValueError),self.g.admit(self.scope,command("delete",path="b.txt"),ask.ticket):
                    self.fail()
                self.assertEqual((self.root/"b.txt").read_text(),"other")
        asyncio.run(run())

    def test_permanent(self):
        path=self.root/"perm.db"
        Store(path,isolated_v3=True).db.close()
        upgrade(path)
        with closing(Store(path).db) as db:
            gate=Gate(self.registry,db)
            gate.begin(self.scope)
            gate.register("root",str(self.root),"directory")
            gate.level(3)
            ask=gate.propose(self.scope,self.raw)
            self.assertTrue(gate.decide(ask.ticket,True,"permanent"))
        with closing(Store(path).db) as db:
            gate=Gate(self.registry,db)
            gate.begin(self.scope)
            self.assertEqual(gate.propose(self.scope,self.raw).status,"DENY")
            gate.level(1)
            self.assertEqual(gate.propose(self.scope,self.raw).status,"ALLOW")
            gate.revoke()
            self.assertFalse(Gate(self.registry,db).rules)

    def test_persistence(self):
        path=self.root/"fixture.db"
        s=Store(path,isolated_v3=True)
        s.db.execute("INSERT INTO projects VALUES('project','Example')")
        s.db.commit()
        self.assertIsNone(Gate(self.registry,s.db).db)
        s.db.close()
        backup=upgrade(path)
        with closing(sqlite3.connect(backup)) as db:
            validate(db,3)
        with closing(Store(path).db) as db:
            validate(db,4)
            self.assertEqual(db.execute("SELECT title FROM projects WHERE id='project'").fetchone()[0],"Example")
            gate=Gate(self.registry,db)
            gate.begin(self.scope)
            gate.register("root",str(self.root),"directory")
            key=gate.grant(self.scope,"fixture.read","root","temporary",minutes=2,recursive=True)
        with closing(Store(path).db) as db:
            gate=Gate(self.registry,db)
            gate.begin(self.scope)
            gate.level(1)
            self.assertEqual(gate.propose(self.scope,self.raw).status,"ALLOW")
            gate.level(1)
            with patch("permission_gate.time.time",return_value=1e15):
                self.assertEqual(gate.propose(self.scope,self.raw).status,"DENY")
            gate.revoke(key)
            self.assertFalse(Gate(self.registry,db).rules)
