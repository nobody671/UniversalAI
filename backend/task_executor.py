"""In-memory execution contracts. Only PlanInput comes from an untrusted source."""
from asyncio import CancelledError
from collections.abc import Callable
from threading import Event, Lock, Thread, Timer
from time import perf_counter as monotonic, sleep
from math import isfinite
from types import MappingProxyType
from dataclasses import dataclass, field, replace
from enum import StrEnum
import json
from uuid import uuid4

from pydantic import Field

from permission_gate import Gate, Scope
from task_store import Checkpoints, CheckpointError
from tool_registry import Contract, Registry, Spec, Target, bounded, unique


def uid():
    return uuid4().hex


class PlanInput(Contract):
    version: int = Field(ge=1, le=1)
    steps: list[dict] = Field(min_length=1, max_length=20)


class State(StrEnum):
    CREATED = "created"
    VALIDATING = "validating"
    READY = "ready"
    WAITING = "waiting_approval"
    BLOCKED = "waiting_resources"
    PAUSED = "paused"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    RUNNING = "running"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Task:
    project: str
    conversation: str
    goal: str
    constraints: tuple[str, ...] = ()
    private: bool = False
    id: str = field(default_factory=uid, init=False)

    def __post_init__(self):
        if (not self.conversation or not self.goal.strip() or type(self.constraints) is not tuple
                or not all(type(c) is str for c in self.constraints)):
            raise ValueError("Нужны цель, диалог и неизменяемые ограничения")


@dataclass(frozen=True, slots=True)
class Step:
    spec: Spec
    command: str
    id: str = field(default_factory=uid, init=False)


@dataclass(frozen=True, slots=True)
class Operation:
    step_id: str
    id: str = field(default_factory=uid)
    state: State = State.READY
    result: str | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Progress:
    task: Task
    revision: int
    state: State
    operations: tuple[Operation, ...]

    @property
    def completed(self):
        return sum(op.state == State.COMPLETED for op in self.operations)

# Terminal states deliberately have no outgoing edges.
_EDGES = {
    State.CREATED: {State.VALIDATING},
    State.VALIDATING: {State.READY, State.FAILED},
    State.READY: {State.WAITING, State.RUNNING, State.FAILED, State.PARTIAL},
    State.WAITING: {State.RUNNING, State.FAILED, State.PARTIAL},
    State.RUNNING: {State.VERIFYING, State.UNKNOWN},
    State.VERIFYING: {State.COMPLETED, State.UNKNOWN, State.FAILED, State.PARTIAL},
}


IDLE = {State.READY, State.WAITING, State.BLOCKED, State.PAUSED}
for source in IDLE:
    _EDGES.setdefault(source, set()).update({State.CANCELLED, State.TIMEOUT, State.FAILED, State.INTERRUPTED})
    if source != State.PAUSED:
        _EDGES[source].add(State.PAUSED)
_EDGES[State.PAUSED].add(State.READY)
_EDGES[State.READY].add(State.BLOCKED)
_EDGES[State.BLOCKED].add(State.READY)
_EDGES[State.WAITING].add(State.BLOCKED)


def transition(current: State, target: State) -> State:
    if target not in _EDGES.get(current, ()):
        raise ValueError(f"Недопустимый переход {current} → {target}")
    return target


def advance(progress: Progress, target: State, *, reason="", result=None) -> Progress:
    """Only the current operation can change. Completed operations stay immutable."""
    i = progress.completed
    if i >= len(progress.operations) or progress.state != progress.operations[i].state:
        raise ValueError("Нет активного шага")
    if target == State.PARTIAL or (target == State.COMPLETED) != (result is not None):
        raise ValueError("Несогласованный результат")
    op = replace(progress.operations[i], state=transition(progress.state, target),
                 reason=reason, result=result)
    overall = target
    if target in (State.FAILED, State.TIMEOUT, State.CANCELLED, State.INTERRUPTED) and i:
        overall = State.PARTIAL
    elif target == State.COMPLETED and i+1 < len(progress.operations):
        overall = State.READY
    return replace(progress, state=overall,
                   operations=progress.operations[:i]+(op,)+progress.operations[i+1:])

@dataclass(frozen=True, slots=True)
class Plan:
    steps: tuple[Step, ...]
    progress: Progress


def compile_plan(registry: Registry, task: Task, raw: str, revision=1) -> Plan:
    state = transition(State.CREATED, State.VALIDATING)
    try:
        if type(raw) is not str or len(raw)>65536 or len(raw.encode())>65536:
            raise ValueError()
        data = json.loads(raw, object_pairs_hook=unique)
        bounded(data)
        proposal = PlanInput.model_validate(data)
        steps = []
        seen = set()
        for item in proposal.steps:
            parsed = registry.parse(json.dumps(item, ensure_ascii=False))
            # The stored representation is what Gate will parse again.
            stable = registry.parse(parsed.canonical)
            key = (stable.spec.id, stable.args.model_dump_json())
            if key in seen:
                raise ValueError()
            seen.add(key)
            steps.append(Step(stable.spec, stable.canonical))
    except (ValueError, RecursionError):
        raise ValueError("План отклонён до запуска: формат, лимит, повтор или инструмент") from None
    return Plan(tuple(steps), Progress(task, revision, transition(state, State.READY),
                                       tuple(Operation(s.id) for s in steps)))

@dataclass(frozen=True)
class Synthetic:
    # Trusted test bindings only. Neither handler nor verifier is supplied by the plan.
    spec: Spec
    invoke: Callable[..., dict]
    verify: Callable[[Target, Contract], bool]
    cooperative: bool = False


class Executor:
    """One task per instance. No public dispatch by tool name or supplied result."""
    def __init__(self, gate: Gate, bindings: tuple[Synthetic, ...], task: Task, raw: str,
                 *, timeout: float | None = None, available: Event | None = None,
                 store: Checkpoints | None = None, observe=None):
        self._observe = observe if not task.private else None
        self._store = None if task.private else store
        if timeout is not None and (not isfinite(timeout) or not 0 < timeout <= 86400):
            raise ValueError("Недопустимый срок")
        self._deadline = monotonic() + timeout if timeout else float("inf")
        self._available = available
        self._pause = False
        self._cancel = False
        self._worker = None
        self._timer = None
        self._lock = Lock()
        self._gate = gate
        self._bindings = MappingProxyType({b.spec.id:b for b in bindings})
        if len(self._bindings) != len(bindings) or any(
                not b.spec.id.startswith("fixture.") or gate.registry.catalog.get(b.spec.id) != b.spec
                for b in bindings):
            raise ValueError("Нужны уникальные синтетические контракты реестра")
        self._plan = self._compile(task, raw, 1)
        self._progress = self._plan.progress
        self._scope = Scope(task.project, task.id, uid(), task.private)
        self._ticket = ""
        with gate.lock:
            if task.id in gate.execution_ids:
                raise ValueError("Задача уже зарегистрирована")
            gate.begin(self._scope)
            gate.execution_ids.add(task.id)
        if self._store:
            try:
                self._store.save(self._plan.steps, self.progress, create=True)
            except Exception:
                gate.end(self._scope.generation)
                raise
        self._claimed = set()
        self._reserved = set()
        if timeout:
            self._timer = Timer(timeout, self._expire)
            self._timer.daemon = True
            self._timer.start()

    def _compile(self, task, raw, revision):
        plan = compile_plan(self._gate.registry, task, raw, revision)
        if any(s.spec.id not in self._bindings for s in plan.steps):
            raise ValueError("Нет синтетического обработчика")
        return plan

    @property
    def progress(self):
        return self._progress

    def _move(self, target, **fields):
        updated = advance(self._progress, target, **fields)
        if self._store and target != State.RUNNING:
            self._save(self._plan.steps, updated)
        index = self.progress.completed
        self._progress = updated
        if self._observe:
            self._observe(updated, index)

    def _save(self, steps, progress, **options):
        try:
            self._store.save(steps, progress, **options)
        except CheckpointError:
            self._gate.end(self._scope.generation)
            if self._timer:
                self._timer.cancel()
            state = State.UNKNOWN if self.progress.state in (State.RUNNING, State.VERIFYING) else State.FAILED
            self._progress = advance(self.progress, state, reason="Ошибка контрольной точки")
            raise

    def revise(self, raw: str, revision: int):
        """Replace only an unstarted plan. Never erase a possibly applied effect."""
        with self._lock, self._gate.lock:
            current = self.progress
            if (current.revision != revision or current.completed or
                    current.state not in (State.READY, State.WAITING) or
                    self._gate.tasks.get(self._scope.generation) != self._scope):
                raise ValueError("Эту версию нельзя заменить")
            plan = self._compile(current.task, raw, revision+1)
            if self._store:
                self._save(plan.steps, plan.progress)
            self._gate.end(self._scope.generation)
            self._scope = Scope(current.task.project, current.task.id, uid(), current.task.private)
            self._gate.begin(self._scope)
            self._ticket = ""
            self._plan = plan
            self._progress = plan.progress
            return self.progress

    def cancel(self):
        with self._gate.lock:
            self._cancel = True
            self._gate.end(self._scope.generation)
        self._settle()

    def pause(self):
        # A pause takes effect at a safe boundary, never by replaying a step.
        with self._gate.lock:
            self._pause = True
            if self._gate.tasks.get(self._scope.generation) == self._scope:
                self._gate.pending.pop(self._scope.task, None)
        self._settle()

    def resume(self, revision):
        with self._lock:
            if self.progress.state != State.PAUSED or revision != self.progress.revision:
                raise ValueError("Нет приостановленной версии")
            self._pause = False
            self._move(State.READY)
        return self.run(revision)

    def drained(self, timeout=0):
        worker = self._worker
        if worker:
            worker.join(timeout)
        return not worker or not worker.is_alive()

    def _boundary(self):
        if self.progress.state not in IDLE:
            return
        if self._cancel:
            self._move(State.CANCELLED, reason="Отмена до запуска")
        elif monotonic() >= self._deadline:
            self._move(State.TIMEOUT, reason="Истёк срок задачи")
        elif self._gate.tasks.get(self._scope.generation) != self._scope:
            self._move(State.FAILED, reason="Доступ отозван")
        elif self._pause and self.progress.state != State.PAUSED:
            self._ticket = ""
            self._move(State.PAUSED)

    def _finish(self):
        with self._gate.lock:
            try:
                self._boundary()
            except BaseException:
                self._lock.release()
                raise
            if self.progress.state not in IDLE:
                if self._timer:
                    self._timer.cancel()
                self._gate.end(self._scope.generation)
            self._lock.release()

    def _expire(self):
        while (remaining := self._deadline - monotonic()) > 0:
            sleep(remaining)
        self._settle()

    def _settle(self):
        with self._gate.lock:
            if self._lock.acquire(blocking=False):
                self._finish()

    def run(self, revision: int) -> Progress:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Задача уже выполняется")
        try:
            if revision != self.progress.revision:
                raise ValueError("План изменён")
            while self.progress.state in IDLE:
                with self._gate.lock:
                    self._boundary()
                    if self.progress.state not in IDLE or self.progress.state == State.PAUSED:
                        break
                    if self._available is not None and not self._available.is_set():
                        if self.progress.state != State.BLOCKED:
                            self._gate.pending.pop(self._scope.task, None)
                            self._ticket = ""
                            self._move(State.BLOCKED)
                        break
                    if self.progress.state == State.BLOCKED:
                        self._move(State.READY)
                self._step()
                if self.progress.state == State.WAITING:
                    break
        finally:
            self._finish()
        return self.progress

    def _step(self):
        step = self._plan.steps[self.progress.completed]
        binding = self._bindings[step.spec.id]
        operation = self.progress.operations[self.progress.completed]
        key = (self.progress.revision, step.id, operation.id)
        with self._gate.lock:
            self._boundary()
            if self.progress.state not in (State.READY, State.WAITING):
                return
            if not self._ticket:
                decision = self._gate.propose(self._scope, step.command, binding=key)
                if decision.status == "DENY":
                    self._move(State.FAILED, reason=decision.reason)
                    return
                self._ticket = decision.ticket
                if decision.status == "ASK":
                    self._move(State.WAITING)
                    return
            elif self._gate.waiting(self._scope, self._ticket):
                return

        stop, invoked, done = Event(), Event(), Event()
        outcome = []

        def work(args):
            # Private mailbox per attempt. A late worker cannot publish progress.
            try:
                if stop.is_set() or monotonic() >= deadline:
                    return
                output = binding.invoke(args, stop) if binding.cooperative else binding.invoke(args)
                invoked.set()
                if stop.is_set() or type(output) is not dict:
                    return
                bounded(output)
                result = self._gate.registry.result(step.spec.id, output)
                if binding.verify(args, result) is True:
                    outcome.append(result.model_dump_json())
            except (Exception, CancelledError):
                pass
            finally:
                done.set()

        # Commit intent before the last admission. A crash in this gap is ambiguous.
        if self._store:
            claim = None if operation.id in self._reserved else operation.id
            self._save(self._plan.steps, advance(self.progress, State.RUNNING), claim=claim)
            self._reserved.add(operation.id)
        try:
            with self._gate.lock:
                self._boundary()
                if self.progress.state not in (State.READY, State.WAITING):
                    return
                with self._gate.admit(self._scope, step.command, self._ticket,
                                      binding=key, stop=stop) as (proposal, _):
                    self._ticket = ""
                    if proposal.spec != binding.spec or proposal.canonical != step.command:
                        raise ValueError()
                    if operation.id in self._claimed:
                        raise ValueError("Операция уже передана")
                    self._claimed.add(operation.id)
                    deadline = min(self._deadline, monotonic() + step.spec.timeout)
                    self._move(State.RUNNING)
                    worker = Thread(target=work, args=(proposal.args,), daemon=True)
                    worker.start()
                    self._worker = worker
            while not done.wait(.005):
                if stop.is_set() or monotonic() >= deadline:
                    break
            if monotonic() >= deadline or (stop.is_set() and not outcome):
                stop.set()
                self._move(State.UNKNOWN, reason="Истёк срок" if monotonic() >= deadline
                           else "Запрошена остановка, эффект неизвестен")
            elif not invoked.is_set():
                self._move(State.UNKNOWN, reason="После запуска результат неизвестен")
            else:
                self._move(State.VERIFYING)
                if outcome:
                    self._move(State.COMPLETED, result=outcome[0])
                else:
                    self._move(State.UNKNOWN if step.spec.changes else State.FAILED,
                               reason="Результат не подтверждён")
        except CheckpointError:
            raise
        except (Exception, CancelledError):
            if self.progress.state in (State.RUNNING, State.VERIFYING):
                stop.set()
                self._move(State.UNKNOWN, reason="После запуска результат неизвестен")
            else:
                self._move(State.FAILED, reason="Допуск отсутствует или устарел")
        finally:
            with self._gate.lock:
                self._gate.active.pop(self._scope.generation, None)
