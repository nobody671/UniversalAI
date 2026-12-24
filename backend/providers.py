"""Routing by stable keys. Unqualified names retain the original provider."""
import asyncio


class ProviderError(Exception):
    """Only raise with safe user-facing messages, never raw subprocess output."""


def engine_error(detail, fallback="Движок сообщил об ошибке генерации."):
    """Classify a small diagnostic without exposing third-party text or local paths."""
    if isinstance(detail, dict):
        detail = detail.get("message", "")
    text = detail[:4096].casefold() if isinstance(detail, str) else ""
    if any(term in text for term in ("out of memory", "cannot allocate memory",
                                    "requires more system memory", "insufficient memory")):
        return ProviderError("Движку не хватило памяти. Выгрузите свободную модель, "
                             "уменьшите контекст или выберите меньшую модель.")
    return ProviderError(fallback)


async def reject_response(response, fallback):
    data = bytearray()
    async with asyncio.timeout(3):
        async for chunk in response.aiter_bytes(chunk_size=4096):
            data.extend(chunk)
            if len(data) >= 4096:
                break
    raise engine_error(data.decode("utf8", errors="ignore"), fallback)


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
