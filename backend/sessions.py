"""One private worker per resident allocation. Only this pool releases workers."""
import asyncio
from dataclasses import dataclass, field
import time
from uuid import uuid4

from budget import Cost, shortage, MIB


@dataclass
class Session:
    source: object
    worker: object
    model: dict
    cost: Cost
    context: int
    placement: str
    task: str
    uid: str = field(default_factory=lambda: str(uuid4()))
    state: str = "loading"
    touched: float = field(default_factory=time.monotonic)
    vram: int | None = None

    def matches(self, model, context, placement):
        return (all(self.model.get(k) == model.get(k) for k in ("name", "digest", "version"))
                and self.context == context and self.placement == placement)


class Pool:
    def __init__(self, monitor, policy):
        self.monitor = monitor
        self.policy = policy.effective()
        self.sessions: dict[str, Session] = {}
        self.lock = asyncio.Lock()
        self.auxiliary: dict[str, Cost] = {}
        self.notice = ""
        self.cooldown = 0.0

    def total(self):
        return sum((s.cost for s in self.sessions.values()), sum(self.auxiliary.values(), Cost()))

    async def reserve_auxiliary(self, key: str, cost: Cost):
        async with self.lock:
            stats = await self.monitor.sample(fresh=True)
            reason = shortage(stats, cost, self.total() + cost, self.policy.cap(stats))
            if not reason:
                self.auxiliary[key] = cost
            return reason

    async def claim(self, source, model, cost, req, placement):
        # Serialized check + reservation. No inference runs under the lock.
        async with self.lock:
            sessions = list(self.sessions.values())
            active = [s for s in sessions if s.task]
            if self.policy.parallel and len(active) >= self.policy.parallel:
                return None, "Лимит одновременных ответов"
            if any(s.source is source for s in active) and not getattr(source, "parallel_workers", False):
                return None, "Параллельная работа этого движка не проверена"
            if any(s.state == "loading" for s in sessions):
                return None, "Ожидаем завершения загрузки"
            context = req.preferences.context
            same = next((s for s in sessions if s.model["name"] == model["name"]), None)
            if same and same.task:
                return None, "Модель занята"
            if any(s.state == "uncertain" for s in sessions):
                return None, "Выгрузка не подтверждена"
            reuse = same and same.matches(model, context, placement)
            if same and (not reuse or not await self.alive(same)):
                await self.evict(same, "Обновление сеанса")
                return None, self.notice
            if time.monotonic() < self.cooldown:
                return None, "Проверяем освобождение памяти"
            stats = await self.monitor.sample(True)
            new = Cost() if reuse else cost
            # Extra margin on a cold reload prevents oscillation at the eviction boundary.
            margin = 128 * MIB if not reuse and self.cooldown and time.monotonic() < self.cooldown + 5 else 0
            reason = shortage(stats, new, self.total() + new, self.policy.cap(stats), margin)
            if self.policy.residents and len(sessions) + int(not reuse) > self.policy.residents:
                reason = "Достигнут лимит моделей"
            if reason:
                idle = [s for s in sessions if not s.task and s is not same]
                if idle and not shortage(stats | {"ram": stats.get("total", stats["ram"]),
                                                  "gpu": stats.get("gpuTotal", stats.get("gpu"))},
                                         cost, cost, self.policy.cap(stats)):
                    await self.evict(min(idle, key=lambda s: s.touched), reason)
                return None, reason
            if reuse:
                same.task, same.state = req.id, "active"
                return same, ""
            worker = source.spawn() if hasattr(source, "spawn") else source
            if any(s.worker is worker for s in sessions):
                return None, "Движок занят"
            worker.expected = model.get("digest")
            session = Session(source, worker, model, cost, context, placement, req.id)
            self.sessions[session.uid] = session
            return session, ""

    async def alive(self, s):
        if not hasattr(s.worker, "resident"):
            return True
        try:
            ok, s.vram = await s.worker.resident(s.model)
            return ok
        except Exception:
            return False

    async def evict(self, s, reason):
        self.notice = f"{reason} · выгрузка {s.model.get('label') or s.model['name']}"
        await self._drop(s)
        self.cooldown = time.monotonic() + .35

    async def maintain(self):
        async with self.lock:
            idle = sorted((s for s in self.sessions.values() if not s.task), key=lambda s: s.touched)
            if not idle:
                return
            policy = self.policy
            for s in idle:
                expired = policy.retention == "timer" and time.monotonic() - s.touched >= policy.seconds
                if s.state == "uncertain" or expired or policy.retention == "release" or not await self.alive(s):
                    await self.evict(s, "Завершение сеанса")
                    return
            stats = await self.monitor.sample(True)
            reason = shortage(stats, Cost(), self.total(), policy.cap(stats))
            if reason or (policy.residents and len(self.sessions) > policy.residents):
                await self.evict(idle[0], reason or "Изменён лимит моделей")

    async def watch(self):
        while True:
            await asyncio.sleep(2)
            try:
                await self.maintain()
            except Exception:
                self.notice = "Не удалось подтвердить освобождение памяти. Повторяем проверку."

    async def _drop(self, s):
        s.state = "releasing"
        try:
            await s.worker.reset()
        except BaseException:
            s.state = "uncertain"
            raise
        self.sessions.pop(s.uid, None)

    async def release(self, uid):
        async with self.lock:
            session = self.sessions.get(uid)
            if not session or session.task:
                return False
            await self._drop(session)
            return True

    async def finish(self, s, success):
        async with self.lock:
            s.task = ""
            if success and self.policy.retention != "release" and await self.alive(s):
                s.state, s.touched = "idle", time.monotonic()
            else:
                await self._drop(s)

    async def close(self):
        async with self.lock:
            for s in list(self.sessions.values()):
                await self._drop(s)
