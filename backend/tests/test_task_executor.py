from asyncio import CancelledError
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path
import tempfile
import unittest

from permission_gate import Gate
from task_executor import (Task, Step, Operation, PlanInput, State, Progress, advance,
                           transition, compile_plan, Executor, Synthetic)
from test_tool_registry import command, fixture, Registry, Risk


class Contracts(unittest.TestCase):
    def test_separate_ids(self):
        task = Task("project", "chat", "goal", ("local",))
        step = Step(fixture(), command())
        op = Operation(step.id)
        self.assertEqual(len({task.id, step.id, op.id}), 3)
        with self.assertRaises(FrozenInstanceError):
            op.state = State.COMPLETED

    def test_no_control_fields(self):
        for key in ("project", "task_id", "state", "result", "approved", "verified", "revision"):
            with self.assertRaises(ValueError):
                PlanInput.model_validate({"version":1,"steps":[{}],key:True})




class States(unittest.TestCase):
    def setUp(self):
        self.p = Progress(Task("", "chat", "goal"), 1, State.READY,
                          (Operation("a"), Operation("b")))

    def test_partial(self):
        p = advance(advance(self.p, State.RUNNING), State.VERIFYING)
        p = advance(p, State.COMPLETED, result="{}")
        self.assertEqual(p.completed, 1)
        p = advance(p, State.FAILED)
        self.assertEqual(p.state, State.PARTIAL)
        self.assertEqual(p.operations[0].result, "{}")

    def test_forbidden(self):
        for terminal in (State.UNKNOWN, State.COMPLETED, State.PARTIAL, State.FAILED):
            for target in State:
                with self.assertRaises(ValueError):
                    transition(terminal, target)
        with self.assertRaises(ValueError):
            advance(self.p, State.COMPLETED, result="{}")
        with self.assertRaises(ValueError):
            advance(self.p, State.RUNNING, result="forged")




def plan(*commands):
    return '{"version":1,"steps":[' + ",".join(commands) + ']}'


class Plans(unittest.TestCase):
    def test_bad_tail_rejects_all(self):
        registry = Registry([fixture()])
        task = Task("", "chat", "goal")
        for raw in (plan(), plan(command(),command("shell")), plan(command(),command(value="")),
                    plan(command(approved=True)),plan(command()).replace('"version":1','"version":1,"version":1'),
                    plan(*[command(value=str(i)) for i in range(21)]), " "*65537, "[]"*300):
            with self.assertRaises(ValueError):
                compile_plan(registry,task,raw)

    def test_limit(self):
        p = compile_plan(Registry([fixture()]),Task("", "chat", "goal"),
                         plan(*[command(value=str(i)) for i in range(20)]))
        self.assertEqual(len(p.steps),20)
        self.assertEqual(len({o.id for o in p.progress.operations}),20)




class Execution(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root/"a.txt").write_text("unchanged")
        self.read = fixture()
        self.modify = fixture("modify",risk=Risk.MEDIUM)
        self.gate = Gate(Registry([self.read,self.modify]))
        self.gate.register("root",str(self.root),"directory")
        self.gate.level(3)
        self.calls = []
        self.task = Task("project","conversation","goal")
        self.raw = plan(command(value="1"),command(value="2"),command(value="3"))

    def setup_job(self, invoke=None, verify=None, raw=None, spec=None):
        def record(args):
            self.calls.append(args.value)
            return {"ok":True}
        binding = Synthetic(spec or self.read,invoke or record,verify or (lambda args,out: out.ok))
        return Executor(self.gate,(binding,),self.task,raw or self.raw)

    def confirm(self, job, duration="once"):
        self.assertEqual(job.run(1).state,State.WAITING)
        ticket = self.gate.pending[self.task.id][0]
        self.assertTrue(self.gate.decide(ticket,True,duration))

    def test_order(self):
        job = self.setup_job()
        for i in range(3):
            self.confirm(job)
            self.assertEqual(job.progress.completed,i)
        self.assertEqual(job.run(1).state,State.COMPLETED)
        job.run(1)
        self.assertEqual(self.calls,["1","2","3"])
        self.assertFalse(self.gate.tasks)

    def test_no_handler(self):
        with self.assertRaises(ValueError):
            self.setup_job(raw=plan(command(),command("modify")))
        self.assertFalse(self.calls)
        self.assertFalse(self.gate.tasks)

    def test_revision(self):
        job = self.setup_job()
        self.confirm(job)
        old = self.gate.pending[self.task.id][0]
        job.revise(plan(command(value="new")),1)
        self.assertFalse(self.gate.decide(old,True))
        with self.assertRaises(ValueError):
            job.run(1)
        self.assertEqual(job.run(2).state,State.WAITING)
        self.assertEqual(job.run(2).state,State.WAITING)
        self.assertFalse(self.calls)
        self.gate.decide(self.gate.pending[self.task.id][0],True)
        self.assertEqual(job.run(2).state,State.COMPLETED)
        self.assertEqual(self.calls,["new"])
        with self.assertRaises(ValueError):
            job.revise(self.raw,2)

    def test_revocation(self):
        job = self.setup_job()
        self.confirm(job)
        self.gate.revoke()
        self.assertEqual(job.run(1).state,State.FAILED)
        self.assertFalse(self.calls)

    def test_admission_binding(self):
        job = self.setup_job()
        self.confirm(job)
        ticket,pending = self.gate.pending[self.task.id]
        with self.assertRaises(ValueError),self.gate.admit(pending.scope,pending.canonical,ticket):
            self.fail()
        self.assertEqual(job.run(1).state,State.FAILED)
        self.assertFalse(self.calls)

    def test_substitution(self):
        job = self.setup_job()
        self.confirm(job)
        f = self.root/"a.txt"
        f.rename(self.root/"original")
        f.write_text("changed")
        self.assertEqual(job.run(1).state,State.FAILED)
        self.assertFalse(self.calls)

    def test_race(self):
        job = self.setup_job()
        self.confirm(job)
        def run(i):
            try:
                job.run(1)
            except RuntimeError:
                pass
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(run,range(40)))
        self.assertEqual(self.calls,["1"])
        self.assertEqual(job.progress.state,State.WAITING)
        self.gate.decide(self.gate.pending[self.task.id][0],False)
        self.assertEqual(job.run(1).state,State.PARTIAL)

    def test_denied(self):
        self.gate.level(0)
        self.assertEqual(self.setup_job().run(1).state,State.FAILED)
        self.assertFalse(self.calls)

    def test_false_success(self):
        # The handler claims success but the independent synthetic counter has not changed.
        counter = []
        job = self.setup_job(invoke=lambda args: {"ok":True},
                             verify=lambda args,out: out.ok and counter==[args.value],
                             raw=plan(command("modify")),spec=self.modify)
        self.confirm(job)
        p = job.run(1)
        self.assertEqual(p.state,State.UNKNOWN)
        self.assertIsNone(p.operations[0].result)

    def test_confirmed_effect(self):
        counter = []
        def change(args):
            counter.append(args.value)
            return {"ok": True}
        job = self.setup_job(invoke=change,verify=lambda args,out: out.ok and counter==[args.value],
                             raw=plan(command("modify",value="change")),spec=self.modify)
        self.confirm(job)
        self.assertEqual(job.run(1).state,State.COMPLETED)
        self.assertEqual(counter,["change"])

    def test_bad_output(self):
        for bad in (None,{"ok":1},{"ok":True,"approved":True},{"ok":False},{"ok":"x"*5000}):
            self.task = Task("project","conversation","goal")
            job = self.setup_job(invoke=lambda args: bad)
            self.confirm(job)
            self.assertEqual(job.run(1).state,State.FAILED)
            self.assertIsNone(job.progress.operations[0].result)
            self.assertEqual(job.progress.completed,0)

    def test_effect_then_interruption(self):
        for error in (TimeoutError,CancelledError,RuntimeError):
            self.task = Task("project","conversation","goal")
            effects = []
            def change(args):
                effects.append(args.value)
                raise error("not for display")
            job = self.setup_job(invoke=change,spec=self.modify,
                                 raw=plan(command("modify",value="a"),command("modify",value="b")))
            self.confirm(job)
            self.assertEqual(job.run(1).state,State.UNKNOWN)
            self.assertEqual(job.run(1).state,State.UNKNOWN)
            self.assertEqual(effects,["a"])
            self.assertNotIn("not for display",job.progress.operations[0].reason)

    def test_observation_failure(self):
        job = self.setup_job(verify=lambda args,out: out.ok and args.value=="1")
        self.confirm(job)
        self.confirm(job)
        self.assertEqual(job.run(1).state,State.PARTIAL)
        self.assertEqual(job.progress.completed,1)
        self.assertEqual(self.calls,["1","2"])

    def test_100_tasks(self):
        for i in range(100):
            self.task = Task("A","chat",str(i))
            job = self.setup_job(raw=plan(command(value=str(i))))
            self.confirm(job)
            self.assertEqual(job.run(1).state,State.COMPLETED)
            self.assertFalse(self.gate.pending or self.gate.tasks)
        self.assertEqual(len(self.calls),100)

    def test_auto_does_not_skip_policy(self):
        def read(args):
            self.calls.append(args.value)
            return {"ok":True}

        def verify(args, out):
            # A trusted user revokes access between steps.
            self.gate.revoke(key)
            return out.ok

        job = self.setup_job(invoke=read,verify=verify)
        self.gate.level(1)
        key = self.gate.grant(job._scope,"fixture.read","root","task",recursive=True)
        self.assertEqual(job.run(1).state,State.PARTIAL)
        self.assertEqual(self.calls,["1"])

    def test_concurrent_instances(self):
        job = self.setup_job()
        self.confirm(job)
        with self.assertRaises(ValueError):
            self.setup_job(raw=plan(command(value="other")))
        self.assertEqual(job.run(1).completed,1)
        self.assertEqual(self.calls,["1"])

    def test_nonfixture(self):
        spec = fixture().model_copy(update={"id":"external.read"})
        engine = Gate(Registry([spec]))
        with self.assertRaises(ValueError):
            Executor(engine,(Synthetic(spec,lambda a: {},lambda a,r: True),),
                     self.task,self.raw.replace("fixture.read","external.read"))
        self.assertFalse(engine.tasks)
