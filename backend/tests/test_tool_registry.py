import json
import unittest
from pydantic import Field

from tool_registry import Registry, Spec, Target, Contract, Risk


class Args(Target):
    value: str = Field(default="", max_length=100)


class Result(Contract):
    ok: bool


def fixture(operation="read", kind="file", risk=Risk.LOW, name=None):
    return Spec(id="fixture."+(name or operation), version=1, description="Тест без исполнения",
                operation=operation, kind=kind, risk=risk, inputs=Args, outputs=Result,
                timeout=2, max_output=256, cancellable=True, repeat="never",
                precondition="Изолированный объект", postcondition="Без изменений")


def command(tool="read", resource="root", path="a.txt", **extra):
    return json.dumps(dict(version=1, tool="fixture."+tool,
                           arguments=dict(resource=resource, path=path, **extra)))


class RegistryTests(unittest.TestCase):
    def test_closed(self):
        with self.assertRaises(ValueError):
            Registry().parse(command())
        with self.assertRaises(ValueError):
            Registry([fixture(), fixture()])
        with self.assertRaises(ValueError):
            Registry([fixture("delete")])

    def test_synthetic_catalog(self):
        specs = [fixture("status","synthetic",name=name) for name in ("echo","slow","fail")]
        specs.extend([fixture(),fixture("create","directory",Risk.MEDIUM),
                      fixture("modify",risk=Risk.MEDIUM),fixture("delete",risk=Risk.HIGH),
                      fixture("launch","application",Risk.MEDIUM)])
        registry=Registry(specs)
        for spec in specs:
            proposal=registry.parse(command(spec.id.split(".")[1]))
            self.assertEqual(proposal.spec,spec)
            self.assertEqual(registry.result(spec.id,{"ok":spec.id!="fixture.fail"}).ok,
                             spec.id!="fixture.fail")
            with self.assertRaises(ValueError):
                Registry().parse(proposal.canonical)

    def test_wire(self):
        registry = Registry([fixture()])
        self.assertEqual(registry.parse(command()).args.path, "a.txt")
        self.assertTrue(registry.result("fixture.read", {"ok": True}).ok)
        with self.assertRaises(ValueError):
            registry.result("fixture.read", {"ok": 1})
        for raw in [command("shell"), command(approved=True), command(value=2),
                    command().replace('"version": 1', '"version": true'),
                    command().replace('{','{"version":1,',1), command()+command(),
                    command()[:-1], "assistant: "+command(), command(value="a"*101),
                    command(path="x"*17000), "["*2000+"]"*2000, command(path=float("nan"))]:
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                registry.parse(raw)
