"""Only trusted core operations assign priority. Cancellation bypasses scheduling."""
import asyncio
from dataclasses import dataclass
from enum import IntEnum
import time

from providers import ProviderError


class Priority(IntEnum):
    INTERACTIVE = 0
    LONG = 1
    BACKGROUND = 2


@dataclass
class Ticket:
    priority: Priority
    created: float
    retry: float = 0
    reason: str = ""
    title: str = ""

    def rank(self, now):
        return max(0, self.priority - int((now-self.created)/5)), self.created


class Scheduler:
    def __init__(self, pool):
        self.pool = pool
        self.waiting = {}

    async def acquire(self, req, source, model, cost, placement, emit, priority=Priority.INTERACTIVE):
        ticket = Ticket(priority, time.monotonic(), title=model.get("label") or model.get("name", ""))
        self.waiting[req.id] = ticket
        try:
            while True:
                now = time.monotonic()
                if now - ticket.created >= 20:
                    raise ProviderError((ticket.reason or "Очередь занята") +
                                        ". Попробуйте позже, уменьшите контекст или выберите меньшую модель.")
                ready = [t for t in self.waiting.values() if t.retry <= now]
                if ready and min(ready, key=lambda t: t.rank(now)) is ticket:
                    session, reason = await self.pool.claim(source, model, cost, req, placement)
                    if session:
                        if ticket.reason:
                            emit(dict(status="loading"))
                        return session
                    if reason != ticket.reason:
                        emit(dict(status="queued", reason=reason))
                        ticket.reason = reason
                    # Retry together at the next pending wake-up. Independent timers
                    # let older background jobs bypass a waiting user by milliseconds.
                    checked = time.monotonic()
                    ticket.retry = min((t.retry for t in self.waiting.values()
                                        if t.retry > checked), default=checked + .25)
                await asyncio.sleep(.05)
        finally:
            self.waiting.pop(req.id, None)
