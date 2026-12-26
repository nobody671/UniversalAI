"""One gate per profile. No executors, model callbacks or renderer-issued grants."""
from contextlib import contextmanager
from dataclasses import dataclass, replace, field
import hashlib
import secrets
import threading
import time
from typing import Literal

from pydantic import Field

from permission_paths import locked
from tool_registry import Contract, Registry, Risk


class Resource(Contract):
    id: str
    root: str
    kind: Literal["file", "directory", "application", "synthetic"]
    identity: tuple[tuple[int, ...], ...]
    state: tuple[int, ...]


class Rule(Contract):
    id: str
    project: str
    resource: str
    tool: str
    version: int
    operation: str
    duration: Literal["once", "task", "session", "temporary", "permanent"]
    deny: bool
    recursive: bool = False
    task: str = ""
    expires: float = 0
    limit: int = Field(default=0, ge=0, le=10000)
    exact: str = ""
    bound: tuple = ()


@dataclass(frozen=True)
class Scope:
    project: str
    task: str
    generation: str
    private: bool = False
    nonce: str = field(default_factory=lambda: secrets.token_hex(16))


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str
    ticket: str = ""


@dataclass(frozen=True)
class Pending:
    scope: Scope
    canonical: str
    path: str
    identity: tuple
    state: tuple
    epoch: int
    deadline: float
    rule: str
    risk: Risk
    approved: bool
    binding: tuple = ()


class Gate:
    def __init__(self, registry: Registry, db=None):
        self.registry = registry
        self.lock = threading.RLock()
        self.mode = 0
        self.epoch = 0
        self.tasks = {}
        self.pending = {}
        self.active = {}
        self.execution_ids = set()
        self.rules = {}
        self.resources = {}
        self.db = db if db is not None and db.execute("PRAGMA user_version").fetchone()[0]==4 else None
        if self.db is not None:
            for table, rows, schema in (("permission_resources", self.resources, Resource),
                                        ("permission_rules", self.rules, Rule)):
                for key, body in self.db.execute(f"SELECT id,body FROM {table}"):
                    row = schema.model_validate_json(body)
                    if row.id != key:
                        raise ValueError("Повреждена политика")
                    rows[key] = row

    def change(self):
        self.epoch += 1
        self.pending.clear()

    def level(self, mode):
        if type(mode) is not int or not 0 <= mode <= 4:
            raise ValueError("Недопустимый режим")
        with self.lock:
            if mode < self.mode:
                self._signal()
            self.mode = mode
            self.change()

    def begin(self, scope):
        with self.lock:
            if (not scope.task or not scope.generation or scope.generation in self.tasks or
                    any(t.task == scope.task for t in self.tasks.values())):
                raise ValueError("Недопустимая задача")
            self.tasks[scope.generation] = scope

    def end(self, generation):
        with self.lock:
            active = self.active.get(generation)
            if active:
                active[1].set()
            scope = self.tasks.pop(generation, None)
            if scope:
                self.pending.pop(scope.task, None)
                self.rules = {k:r for k,r in self.rules.items() if r.task != scope.task}

    def register(self, key, root, kind):
        # Trusted picker only. No path registration via proposal or public API.
        with self.lock:
            if key in self.resources:
                raise ValueError("Ресурс уже существует")
            with locked(root, "", kind) as (path, identity, state, _):
                self.resources[key] = Resource(id=key, root=path, identity=identity, state=state, kind=kind)
            self.change()

    def _save(self, rule):
        if rule.duration in ("temporary", "permanent"):
            if self.db is None:
                raise ValueError("Для сохранения нужна SQLite v4")
            resource = self.resources[rule.resource]
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO permission_resources VALUES(?,?)",
                                (resource.id, resource.model_dump_json()))
                self.db.execute("INSERT OR REPLACE INTO permission_rules VALUES(?,?)",
                                (rule.id, rule.model_dump_json()))
        self.rules[rule.id] = rule

    def _signal(self, key=None):
        for rule, stop in self.active.values():
            if key is None or rule == key:
                stop.set()

    def revoke(self, key=None):
        with self.lock:
            self._signal(key)
            self.change()
            if key is None:
                self.mode = 0
            elif key not in self.rules:
                return
            if self.db is not None:
                try:
                    with self.db:
                        if key is None:
                            self.db.execute("DELETE FROM permission_rules WHERE json_extract(body,'$.deny')=0")
                        else:
                            self.db.execute("DELETE FROM permission_rules WHERE id=?", (key,))
                        self.db.execute("DELETE FROM permission_resources WHERE id NOT IN "
                                        "(SELECT json_extract(body,'$.resource') FROM permission_rules)")
                except Exception:
                    self.mode = 0
                    raise
            if key is None:
                # Emergency stop must not turn a deny into a permission when re-enabled.
                self.rules = {k:r for k,r in self.rules.items() if r.deny}
                keep = {r.resource for r in self.rules.values()}
                self.resources = {k:r for k,r in self.resources.items() if k in keep}
                self.tasks.clear()
            else:
                del self.rules[key]

    def grant(self, scope, tool, resource, duration, *, deny=False, recursive=False,
              minutes=0, limit=0, exact="", bound=()):
        """Only for trusted policy administration, never deserialized from a model."""
        with self.lock:
            spec = self.registry.catalog[tool]
            obj = self.resources[resource]
            if (self.tasks.get(scope.generation) != scope or
                    (scope.private and duration not in ("task","once")) or
                    (recursive and obj.kind != "directory") or
                    (duration == "once" and not exact) or
                    (duration == "temporary" and not 1 <= minutes <= 1440) or
                    (not deny and spec.risk >= Risk.HIGH)):
                raise ValueError("Недопустимая область разрешения")
            if exact:
                target = self.registry.parse(exact)
                if target.spec.id != tool or target.args.resource != resource:
                    raise ValueError("Разрешение не соответствует действию")
                with locked(obj.root, target.args.path, spec.kind) as (_, ids, _, _):
                    if ids[:len(obj.identity)] != obj.identity or (bound and bound != ids[-1]):
                        raise ValueError("Объект изменился")
                    bound = ids[-1]
            rule = Rule(id=secrets.token_hex(16), project=scope.project, resource=resource,
                        tool=tool, version=spec.version, operation=spec.operation, duration=duration,
                        task=scope.task if duration in ("once","task") else "",
                        expires=time.time()+minutes*60 if duration=="temporary" else 0,
                        limit=1 if duration=="once" else limit, deny=deny, recursive=recursive,
                        exact=hashlib.sha256(exact.encode()).hexdigest() if exact else "", bound=bound)
            self._save(rule)
            self.change()
            return rule.id

    @contextmanager
    def _check(self, scope, raw):
        if self.mode == 0 or self.tasks.get(scope.generation) != scope:
            raise ValueError("Инструменты выключены или задача завершена")
        proposal = self.registry.parse(raw)
        spec, args = proposal.spec, proposal.args
        root = self.resources.get(args.resource)
        if not root or spec.risk == Risk.RESTRICTED:
            raise ValueError("Ресурс или операция не разрешены")
        if (spec.changes and self.mode < 3) or (spec.kind == "application" and args.path):
            raise ValueError("Недопустимое действие в этом режиме")
        if (args.path and root.kind != "directory") or (not args.path and spec.kind != root.kind):
            raise ValueError("Неподходящий тип объекта")
        with locked(root.root, args.path, spec.kind) as (path, ids, state, handle):
            if (ids[:len(root.identity)] != root.identity or
                    (root.kind != "directory" and state != root.state)):
                raise ValueError("Объект изменился. Выберите его заново")
            match = ""
            for rule in self.rules.values():
                if (rule.project != scope.project or rule.operation != spec.operation or
                        (rule.task and rule.task != scope.task) or
                        (rule.expires and rule.expires <= time.time())):
                    continue
                obj = self.resources[rule.resource]
                same = ids[-1] == obj.identity[-1] or path.casefold()==obj.root.casefold()
                below = (obj.identity[-1] in ids[:-1] or
                         path.casefold().startswith(obj.root.casefold()+"\\"))
                if rule.deny and (same or (below and rule.recursive)):
                    raise ValueError("Для этого объекта установлен явный запрет")
                if (not rule.deny and rule.tool==spec.id and rule.version==spec.version and
                        obj.id==args.resource and (not args.path or rule.recursive) and
                        (not scope.private or rule.task==scope.task) and
                        (not rule.bound or rule.bound==ids[-1]) and
                        (not rule.exact or rule.exact==hashlib.sha256(proposal.canonical.encode()).hexdigest())):
                    match = rule.id
            if not match and self.mode < 3:
                raise ValueError("Нет разрешения на эту операцию")
            yield proposal, path, ids, state, match, handle

    def propose(self, scope, raw, *, binding=()):
        with self.lock:
            try:
                with self._check(scope, raw) as (proposal, path, ids, state, match, _):
                    if scope.task in self.pending and self.pending[scope.task][1].deadline > time.monotonic():
                        return Decision("DENY", "У задачи уже есть ожидающий запрос")
                    ticket = secrets.token_hex(32)
                    risk = proposal.spec.risk
                    auto = bool(match and risk == Risk.LOW)
                    self.pending[scope.task] = ticket, Pending(scope, proposal.canonical, path, ids,
                        state, self.epoch, time.monotonic()+60, match, risk, auto, binding)
                    return Decision("ALLOW" if auto else "ASK",
                                    "Есть разрешение" if auto else "Требуется подтверждение точного действия",ticket)
            except (ValueError, OSError) as exc:
                return Decision("DENY", str(exc) if isinstance(exc, ValueError) else "Объект недоступен")

    def forbid(self, task, ticket):
        """Explicit ban for this operation and object, including other aliases in this project."""
        with self.lock:
            entry = self.pending.get(task)
            if not entry or entry[0]!=ticket:
                return False
            p = entry[1]
            if p.approved or p.epoch!=self.epoch or p.deadline<=time.monotonic():
                return False
            with self._check(p.scope, p.canonical) as (proposal, path, ids, state, _, _):
                if (path, ids, state)!=(p.path, p.identity, p.state):
                    return False
                target = proposal.args.resource
                if proposal.args.path:
                    target = secrets.token_hex(16)
                    self.register(target, path, proposal.spec.kind)
                self.grant(p.scope, proposal.spec.id, target,
                           "task" if p.scope.private else "session", deny=True)
                return True

    def decide(self, ticket, allow, duration="once"):
        with self.lock:
            for task, (key, p) in list(self.pending.items()):
                if key == ticket and not p.approved:
                    del self.pending[task]
                    if allow is True and p.epoch==self.epoch and time.monotonic()<p.deadline:
                        if duration != "once":
                            if p.risk != Risk.LOW or p.rule:
                                return False
                            with self._check(p.scope, p.canonical) as (proposal, path, ids, state, _, _):
                                if (path, ids, state) != (p.path, p.identity, p.state):
                                    return False
                                grant = self.grant(p.scope, proposal.spec.id, proposal.args.resource,
                                                   duration, recursive=bool(proposal.args.path),
                                                   exact=p.canonical, bound=ids[-1], minutes=15)
                                p = replace(p, epoch=self.epoch, rule=grant)
                        self.pending[task] = key, replace(p, approved=True)
                        return True
            return False

    def waiting(self, scope, ticket):
        with self.lock:
            entry = self.pending.get(scope.task)
            return bool(entry and entry[0] == ticket and entry[1].scope == scope and
                        not entry[1].approved and entry[1].deadline > time.monotonic())

    @contextmanager
    def admit(self, scope, raw, ticket, *, binding=(), stop=None):
        """One atomic admission. Caller must keep this context for the immediate handoff."""
        with self.lock:
            entry = self.pending.get(scope.task)
            if not entry or ticket != entry[0]:
                raise ValueError("Нет актуального подтверждения")
            _, pending = self.pending.pop(scope.task)
            with self._check(scope, raw) as (proposal, path, ids, state, match, handle):
                if (not pending.approved or binding != pending.binding or time.monotonic() >= pending.deadline or
                    (scope, proposal.canonical, path, ids, state, self.epoch, match) !=
                    (pending.scope, pending.canonical, pending.path, pending.identity,
                     pending.state, pending.epoch, pending.rule)):
                    raise ValueError("Подтверждение устарело или объект изменился")
                rule = self.rules.get(match)
                if rule and rule.limit:
                    if rule.limit == 1:
                        self.revoke(rule.id)
                    else:
                        self._save(rule.model_copy(update={"limit":rule.limit-1}))
                if stop is not None:
                    self.active[scope.generation] = (match, stop)
                yield proposal, handle
