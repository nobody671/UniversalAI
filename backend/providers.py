"""Routing by stable keys. Unqualified names retain the original provider."""
import asyncio


class ProviderError(Exception):
    """Only raise with safe user-facing messages, never raw subprocess output."""


class Providers:
    def __init__(self, default, files):
        self.default = default
        self.files = files
        self.adapters = {p.key: p for p in (default, files)}
        self.states = {}

    def resolve(self, name):
        if not name.startswith("@"):
            return self.default
        key, sep, identifier = name[1:].partition(":")
        if not sep or not identifier or key not in self.adapters or key == self.default.key:
            raise ProviderError("Неизвестный источник модели. Выберите модель заново.")
        return self.adapters[key]

    async def models(self):
        async def list_one(adapter):
            try:
                rows = await adapter.models()
                reason = getattr(adapter, "unavailable", None)
                self.states[adapter.engine] = reason or "Доступен"
                return rows
            except Exception:
                self.states[adapter.engine] = "Недоступен"
                return []
        groups = await asyncio.gather(*(list_one(p) for p in self.adapters.values()))
        return [model for group in groups for model in group]

    async def details(self, name):
        return await self.resolve(name).details(name)

    async def reset(self):
        await asyncio.gather(*(adapter.reset() for adapter in self.adapters.values()))
