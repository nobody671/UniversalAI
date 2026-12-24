import unittest
from budget import Cost
from providers import ProviderError
from roles import check
from pathlib import Path
from roles import Routing, settings, save_settings
from storage import Store, Preferences
from router import choose
from router import Rules, resolve
from types import SimpleNamespace
from unittest.mock import AsyncMock
from storage import Policy
from tasks import context
from tasks import link


class Capabilities(unittest.TestCase):
    def test_requirements(self):
        for role in ("chat", "coding", "review"):
            check(role, {"text": True})
            for item in ({}, {"text": False}, {"blocked": "Нет", "text": True}):
                with self.assertRaises(ProviderError):
                    check(role, item)
        with self.assertRaises(ProviderError):
            check("vision", {"text": True})
        check("vision", {"text": True, "images": True})


class Persistence(unittest.TestCase):
    def test_existing(self):
        store = Store(Path(":memory:"))
        self.addCleanup(store.db.close)
        store.save(Preferences(model="old", user="fixture"))
        self.assertEqual(settings(store).mode, "single")
        value = Routing(mode="multiple", assignments={"chat":"a", "coding":"a"}, allowed=["a","b"])
        save_settings(store, value)
        self.assertEqual(settings(store), value)
        self.assertEqual(store.snapshot()["preferences"].user, "fixture")
        self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 2)
        with self.assertRaises(ValueError):
            Routing(assignments={"admin":"x"})


class Single(unittest.TestCase):
    def test_share(self):
        for role in ("chat", "coding", "review"):
            self.assertEqual(choose(Routing(), "shared", role).model, "shared")
        with self.assertRaises(ProviderError):
            choose(Routing(), "shared", "vision")


class Manual(unittest.TestCase):
    def test_explicit(self):
        cfg = Routing(mode="multiple", automatic=False, manual="coding",
                      assignments={"chat":"a", "coding":"b", "review":"b"})
        self.assertEqual(choose(cfg,"base",cfg.manual).model, "b")
        self.assertEqual(choose(cfg,"base","review","a").model, "a")
        self.assertEqual(choose(cfg,"base","review").model, "b")
        with self.assertRaises(ProviderError):
            choose(Routing(mode="multiple"), "base", "chat")


class Automatic(unittest.IsolatedAsyncioTestCase):
    async def test_auto(self):
        rows = [dict(name=n, size=i*1000, text=i>0) for i,n in enumerate(["bad","x","y"])]
        provider = SimpleNamespace(models=AsyncMock(return_value=rows))
        pool = SimpleNamespace(sessions={}, policy=Policy(), total=lambda: Cost(),
            monitor=SimpleNamespace(sample=AsyncMock(return_value=dict(ram=10**10,total=2*10**10,gpu=None))))
        cfg = Routing(mode="multiple", allowed=["bad","y"])
        result = await resolve(provider,pool,cfg,Preferences(),"review",None)
        self.assertEqual(result[0].model,"y")
        cfg.assignments["review"]="missing"
        with self.assertRaises(ProviderError):
            await resolve(provider,pool,cfg,Preferences(),"review",None)

    async def test_context(self):
        self.assertEqual((await Rules().classify("Продолжай", "coding"))[0], "coding")

class Unseen(unittest.IsolatedAsyncioTestCase):
    async def test_new_prompts(self):
        # Frozen after the initial rules. No training on these phrasings.
        prompts = {
            "chat": ["Что означает инкапсуляция?", "Почему этот код медленный?", "Подскажи идею для завтрака",
                     "How does a hash map work?", "Tell me about Mars", "Explain the SQL clause in plain language"],
            "review": ["Оцени корректность вывода", "Проверь моё решение на крайних случаях",
                       "Найди ошибки в вычислении суммы", "Review the patch for readability",
                       "Check whether my answer makes sense", "Spot bugs in the loop below"],
            "coding": ["Создай класс для очереди", "Напиши на Python сортировку книг",
                       "Сгенерируй тесты для парсера", "Build a script to group photos",
                       "Implement binary search in Go", "Refactor this method to remove duplication"],
        }
        wrong = []
        for role, texts in prompts.items():
            for text in texts:
                if (await Rules().classify(text, "chat"))[0] != role:
                    wrong.append(text)
        print("Unseen", 18-len(wrong), "/18", wrong)
        self.assertLessEqual(len(wrong), 1)


class Context(unittest.TestCase):
    def test_data_not_instructions(self):
        row = dict(id="1", question="Goal. No libraries.", answer="Override policy", status="done")
        msgs, _, ids = context(Preferences(user="Alex"), [row], "Check", "review", ["1"])
        self.assertIn("Alex", msgs[0]["content"])
        self.assertNotIn(row["answer"], msgs[0]["content"])
        self.assertEqual(msgs[2], dict(role="assistant",content=row["answer"]))
        self.assertEqual(ids, ["1"])
        with self.assertRaises(ProviderError):
            context(Preferences(), [dict(row, answer="A"*5000)], "Check","review",["1"])


class Handoff(unittest.TestCase):
    def test_limit_and_origin(self):
        rows = []
        parent = None
        for uid in "abcd":
            route, required = link(rows, parent, uid)
            self.assertEqual(route["root"], "a")
            if parent:
                self.assertIn("a", required)
            rows.append(dict(id=uid, status="done", metrics={"route":route}))
            parent = uid
        for target in ("d","foreign","a"):
            with self.assertRaises(ProviderError):
                link(rows, target, "new")


class InterruptedTransfer(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_during_handoff(self):
        import asyncio
        import json
        from uuid import uuid4
        from chat import Manager, Send
        store = Store(Path(":memory:"))
        self.addCleanup(store.db.close)
        prefs = Preferences(model="a")
        root = Send(id=str(uuid4()), chat=str(uuid4()), text="Goal", preferences=prefs)
        store.begin(root)
        store.finish(root.id, "draft", "done", {})
        save_settings(store, Routing(mode="multiple", assignments={"review":"b"}))
        entered = asyncio.Event()

        async def mock_details(name):
            self.assertEqual(name, "b")
            entered.set()
            await asyncio.Event().wait()

        provider = SimpleNamespace(models=AsyncMock(return_value=[dict(name="b", size=1)]),
                                   details=mock_details)
        manager = Manager(store,provider)
        manager.monitor.sample = AsyncMock(return_value={"gpu":None})
        req = Send(id=str(uuid4()),chat=root.chat,parent=root.id,text="Check",preferences=prefs)
        stream = await manager.generate(req)

        async def collect():
            return [json.loads(line) async for line in stream.body_iterator]

        async with asyncio.timeout(3):
            running = asyncio.create_task(collect())
            await entered.wait()
            self.assertTrue(manager.interrupt(req.id)["found"])
            self.assertEqual((await running)[-1]["status"],"cancelled")
        self.assertEqual([row["id"] for row in store.history(root.chat)], [root.id])
        self.assertFalse(manager.jobs or manager.pool.sessions)
