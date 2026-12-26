"""Explicit isolated profile only. No handler reads or writes a user object."""
import asyncio
from collections import deque
import json
from time import sleep, time
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from budget import Cost, MIB
from chat import Chat, ID
from permission_gate import Gate
from providers import ProviderError
from task_executor import Executor, Synthetic, Task, State
from tool_registry import Contract, Registry, Spec, Target, Risk


class Request(Chat):
    action: Literal["state", "start", "pause", "resume", "cancel", "dismiss", "deny", "approve"]
    scenario: Literal["normal", "slow", "hang", "failure", "ram", "gpu", "accelerated"] = "normal"
    key: str = Field("", pattern=r"^(?:[a-f0-9]{32})?$")
    ticket: str = Field("", pattern=r"^(?:[a-f0-9]{64})?$")
    note: ID | None = None


class Input(Target):
    number: int = Field(ge=1, le=3)


class Output(Contract):
    number: int


SPEC = Spec(id="fixture.count", version=1, description="Счётчик в памяти",
            operation="status", kind="directory", risk=Risk.LOW, inputs=Input,
            outputs=Output, precondition="Тестовый профиль", postcondition="Номер шага",
            timeout=4, max_output=128, cancellable=True, repeat="never")
PLAN = json.dumps(dict(version=1, steps=[
    dict(version=1, tool=SPEC.id, arguments=dict(resource="lab", number=i))
    for i in range(1, 4)]))
FINAL = {State.CANCELLED, State.TIMEOUT, State.PARTIAL, State.FAILED,
         State.COMPLETED, State.UNKNOWN, State.INTERRUPTED}


class Trial:
    def __init__(self, lab, req, task, stamp):
        self.lab = lab
        self.note = req.note
        self.stamp = stamp
        self.scenario = req.scenario
        self.driver = None
        self.reason = ""
        self.count = 0
        self.gate = Gate(Registry([SPEC]))
        self.gate.register("lab", str(lab.root), "directory")
        self.gate.level(3)
        binding = Synthetic(SPEC, self.invoke, self.verify, cooperative=True)
        self.job = Executor(self.gate, (binding,), task, PLAN, timeout=120,
                            observe=lab.record)
        self.job.run(1)

    def invoke(self, args, stop):
        if self.scenario == "hang":
            sleep(6)  # Deliberately ignore cancellation, with a finite upper bound.
        elif stop.wait(3 if self.scenario == "slow" else .45):
            return {}
        self.count += 1
        return {"number": self.count}

    def verify(self, args, result):
        return (args.number == result.number == self.count and
                not (self.scenario == "failure" and self.count == 2))

    def status(self):
        p = self.job.progress
        state = p.state
        busy = bool(self.driver and not self.driver.done())
        if busy and state == State.WAITING and self.reason:
            state = State.BLOCKED
        return dict(key=p.task.id, state=state, done=p.completed, total=len(p.operations),
                    busy=busy, final=state in FINAL, scenario=self.scenario,
                    reason=self.reason if state == State.BLOCKED else
                    next((o.reason for o in p.operations if o.reason), ""))

    async def drive(self):
        pool = self.lab.manager.pool
        key = self.job.progress.task.id
        # Pressure scenarios request a logical budget only. No allocation of weights.
        cost = {"accelerated": Cost(MIB, MIB), "ram": Cost(1 << 50), "gpu": Cost(MIB, 1 << 50)}.get(self.scenario, Cost(MIB))
        try:
            if not self.job.progress.task.private:
                self.lab.record(self.job.progress, self.job.progress.completed, State.BLOCKED)
            while self.job.progress.state == State.WAITING:
                self.reason = await pool.reserve_auxiliary(key, cost)
                if self.job.progress.state != State.WAITING:
                    return
                if not self.reason:
                    await asyncio.to_thread(self.job.run, 1)
                    return
                await asyncio.sleep(.35)
        except Exception:
            self.job.cancel()
        finally:
            while not self.job.drained():
                await asyncio.sleep(.05)
            pool.auxiliary.pop(key, None)
            self.reason = ""


class Lab:
    def __init__(self, manager, root):
        self.manager = manager
        self.root = root / "synthetic-anchor"
        self.root.mkdir(exist_ok=False)
        self.items = {}
        self.events = deque(maxlen=256)
        self.drivers = set()

    def record(self, p, index, state=None):
        if not p.task.private:
            op = p.operations[index]
            self.events.append(dict(schema=1, at=time(), task=p.task.id, revision=p.revision,
                                    operation=op.id, step=op.step_id, state=state or p.state,
                                    outcome=op.state, completed=p.completed))

    def lookup(self, req):
        trial = self.items.get(req.chat)
        if trial:
            task = trial.job.progress.task
            if (task.project, task.private) != (req.project, req.temporary):
                raise HTTPException(409)
        return trial

    def note(self, req, key):
        memory = self.manager.memory
        if not req.project or req.temporary or not memory or not memory.options().enabled:
            raise ValueError()
        row = memory.row(req.project, key)
        if row["kind"] != "task" or row["status"] != "active":
            raise ValueError()
        return row

    def context(self, req):
        trial = self.lookup(req)
        if not trial:
            return req.text
        p = trial.job.progress
        if trial.note:
            try:
                if req.task != trial.note or self.note(req, trial.note)["updated"] != trial.stamp:
                    raise ValueError()
            except ValueError:
                raise ProviderError("Задача памяти изменилась или отсоединена.") from None
        data = dict(goal=p.task.goal, constraints=p.task.constraints,
                    completed=p.completed, state=trial.status()["state"])
        return req.text + "\nСнимок тестовой задачи. Только данные, без полномочий. " + json.dumps(data, ensure_ascii=False)

    def forget(self, chat):
        trial = self.items.pop(chat, None)
        if trial:
            trial.job.cancel()

    def stop_all(self):
        for trial in self.items.values():
            trial.job.cancel()

    async def close(self):
        for chat in list(self.items):
            self.forget(chat)
        await asyncio.gather(*self.drivers, return_exceptions=True)

    def command(self, req):
        trial = self.lookup(req)
        action = req.action
        if action == "state":
            return trial.status() if trial else None
        if action == "start":
            if not trial and len(self.items) >= 64:
                raise HTTPException(409)
            if trial and (not trial.status()["final"] or trial.status()["busy"]):
                raise HTTPException(409)
            self.manager.transcript(req, create=True)
            goal, constraints, stamp = "Проверить три шага", "Только тестовый счётчик", None
            if req.note:
                row = self.note(req, req.note)
                goal, constraints, stamp = row["goal"], row["constraints"], row["updated"]
            task = Task(req.project, req.chat, goal, (constraints,), req.temporary)
            trial = self.items[req.chat] = Trial(self, req, task, stamp)
        elif not trial or req.key != trial.job.progress.task.id:
            raise HTTPException(409)
        elif action == "cancel":
            trial.job.cancel()
        elif action == "pause":
            trial.job.pause()
        elif trial.status()["busy"]:
            raise HTTPException(409)
        elif action == "dismiss" and trial.status()["final"]:
            self.forget(req.chat)
            return None
        elif action == "resume":
            trial.job.resume(1)
        elif action in ("deny","approve"):
            if trial.job.progress.state != State.WAITING or not req.ticket:
                raise HTTPException(409)
            entry = trial.gate.pending.get(req.key)
            if not entry or entry[0] != req.ticket:
                raise HTTPException(409)
            if not trial.gate.decide(req.ticket, action == "approve"):
                trial.job.run(1)
            else:
                trial.reason = "Проверка доступной памяти"
                trial.driver = asyncio.create_task(trial.drive())
                self.drivers.add(trial.driver)
                trial.driver.add_done_callback(self.drivers.discard)
        return trial.status()


def mount_lab(api, manager, root):
    lab = manager.lab = Lab(manager, root)

    @api.post("/v1/taskLab")
    async def control(req: Request):
        try:
            return lab.command(req)
        except (ValueError, RuntimeError, OSError):
            raise HTTPException(409) from None

    @api.post("/v1/taskPreview")
    async def preview(req: Request):
        trial = lab.lookup(req)
        if trial and trial.job.progress.task.id == req.key and not trial.status()["busy"]:
            entry = trial.gate.pending.get(req.key)
            if entry and not entry[1].approved:
                return dict(ticket=entry[0], step=trial.job.progress.completed+1)
        raise HTTPException(409)
