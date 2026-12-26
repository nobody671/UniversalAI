"""Private to Electron main. No endpoint to submit or execute an action."""
from typing import Literal
import time

from tool_registry import Contract, Risk


class Selection(Contract):
    action: Literal["level", "revoke", "reset", "review"]
    key: str


class Confirmation(Selection):
    token: str
    choice: Literal["once", "task", "session", "temporary", "permanent", "reject", "block"]


def snapshot(gate):
    with gate.lock:
        return dict(mode=gate.mode, durable=gate.db is not None, tools=len(gate.registry.catalog),
                    rules=[dict(id=r.id, deny=r.deny, tool=r.tool, operation=r.operation,
                                resource=gate.resources[r.resource].root, project=r.project,
                                duration=r.duration, recursive=r.recursive, expires=r.expires,
                                limit=r.limit, exact=bool(r.exact))
                           for r in gate.rules.values() if not r.expires or r.expires>time.time()],
                    pending=[task for task,(_,p) in gate.pending.items()
                             if not p.approved and p.deadline>time.monotonic()])


def review(gate, task):
    with gate.lock:
        if task not in gate.pending:
            return None
        token, p = gate.pending[task]
        if p.approved or p.epoch!=gate.epoch or p.deadline<=time.monotonic():
            return None
        proposal = gate.registry.parse(p.canonical)
        risk = {Risk.LOW:"низкий",Risk.MEDIUM:"средний",Risk.HIGH:"высокий"}[p.risk]
        choices = ["once"]
        if p.risk == Risk.LOW and not p.rule:
            choices.append("task")
            if not p.scope.private:
                choices.append("session")
                if gate.db is not None:
                    choices.extend(["temporary","permanent"])
        details = (f"Задача {task} · проект {p.scope.project or 'без проекта'}\n"
                   f"{proposal.spec.description} · риск {risk}\nОбъект: {p.path}\n"
                   f"Аргументы: {proposal.args.model_dump_json()}")
        if len(details)>1400 or any(ord(ch)<32 and ch!="\n" or 0x202a<=ord(ch)<=0x202e
                                    or 0x2066<=ord(ch)<=0x2069 for ch in details):
            return None
        if not p.scope.private:
            choices.append("block")
        return dict(token=token, choices=choices, details=details)


def mount_permissions(api, gate, lab=None):
    @api.post("/v1/permissions")
    async def state():
        return snapshot(gate)

    @api.post("/v1/permissionPreview")
    async def preview(req: Selection):
        return review(gate, req.key) if req.action=="review" else None

    @api.post("/v1/permissionChange")
    async def change(req: Confirmation):
        with gate.lock:
            if req.action=="review":
                view = review(gate,req.key)
                if not view or view["token"]!=req.token:
                    return False
                if req.choice=="reject":
                    gate.decide(req.token,False)
                    return True
                if req.choice not in view["choices"]:
                    return False
                try:
                    if req.choice=="block":
                        return gate.forbid(req.key,req.token)
                    return gate.decide(req.token, True, req.choice)
                except (ValueError, OSError):
                    return False
            if req.choice!="once":
                return False
            if req.action=="reset":
                gate.revoke()
                if lab:
                    lab.stop_all()
            elif req.action=="revoke":
                gate.revoke(req.key)
            elif req.action=="level" and req.key in ("0","1","2","3","4"):
                gate.level(int(req.key))
            else:
                return False
            return True
