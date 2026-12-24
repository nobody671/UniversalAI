"""Only the core resolves a requested role into a local model."""
from dataclasses import dataclass
import re
from typing import Protocol

from budget import Cost, estimate, shortage
from catalog import VERIFIED
from providers import ProviderError, Providers
from roles import Role, Routing, check


@dataclass(frozen=True)
class Decision:
    role: Role
    model: str
    reason: str


def choose(config: Routing, base: str, role: Role, override: str | None = None):
    if role == "vision":
        raise ProviderError("Ввод изображений ещё не подключён. Выберите текстовую роль.")
    if override:
        return Decision(role, override, "Разовый выбор")
    if config.mode == "single":
        if not base:
            raise ProviderError("Выберите общую модель.")
        return Decision(role, base, "Общая модель")
    if name := config.assignments.get(role):
        return Decision(role, name, "Назначение роли")
    if not config.allowed:
        raise ProviderError("Для роли нет назначения. Выберите модель в разделе «Роли» или на один запрос.")
    return None


class Classifier(Protocol):
    async def classify(self, text: str, previous: Role) -> tuple[Role, str]: ...


class Rules:
    async def classify(self, text, previous):
        t = text.casefold().replace("ё", "е").strip()
        if re.search(r"\b(проверь|проверить|оцени|проанализируй|реценз|ревью|найди (?:в .+? )?(?:ошиб|баг|недочет)|review|check|audit|critique|spot (?:bugs|errors))", t):
            return "review", "Запрошена проверка"
        if re.match(r"(?:пожалуйста,? )?(?:объясни|расскажи|почему|что такое|как работает|explain|what is|how does)", t):
            return "chat", "Запрошено объяснение"
        if re.search(r"\b(исправь|доработай|отрефактор|реализуй|запрограммируй|отладь|оптимизируй|debug|implement|refactor|fix|code a)\b", t) or re.search(
                r"\b(напиш|сдела|созда|добав|сгенерир|перепиш|состав|write|create|build|generate|add|make|develop|need|нуж|хочу).*?"
                r"\b(код|функци|метод|класс|программ|скрипт|тест|запрос sql|алгоритм|приложен|бота|python|sql|javascript|typescript|code|function|script|class|program|app|tests?|api|regex)", t, re.S):
            return "coding", "Запрошена работа с кодом"
        if re.match(r"(продолж|дальше|еще вариант|так же|continue|go on|another version)", t):
            return previous, "Продолжение предыдущей роли"
        return "chat", "Общий вопрос"


async def describe(source, name, role):
    adapter = source.resolve(name) if isinstance(source, Providers) else source
    model = next((dict(m) for m in await adapter.models() if m["name"] == name), None)
    if not model:
        raise ProviderError(getattr(adapter, "unavailable", None) or "Модель недоступна. Проверьте назначение роли.")
    if model.get("blocked"):
        raise ProviderError(model["blocked"])
    if hasattr(adapter, "details"):
        model.update(await adapter.details(name))
    check(role, model)
    return adapter, model


def placement_for(adapter, model, prefs, stats):
    if getattr(adapter, "dynamic", False):
        return "dynamic" if stats["gpu"] is not None else "cpu"
    return prefs.placement if model.get("external") else "cpu"


async def resolve(source, pool, config, prefs, role, override):
    fixed = choose(config, prefs.model, role, override)
    options = []
    stats = await pool.monitor.sample()
    for name in ([fixed.model] if fixed else dict.fromkeys(config.allowed)):
        try:
            adapter, model = await describe(source, name, role)
            if model.get("context") and prefs.context > model["context"]:
                raise ProviderError("Размер контекста превышает предел модели.")
            placement = placement_for(adapter, model, prefs, stats)
            cost = estimate(model, prefs.context, placement)
            if fixed:
                return fixed, adapter, model, placement, cost
            warm = any(s.state == "idle" and s.matches(model, prefs.context, placement)
                       for s in pool.sessions.values())
            card = VERIFIED.get(model.get("digest"), {})
            tested = bool(card and card["task"] == role and card["engine"] == model.get("engine")
                          and card["version"] == model.get("version") and prefs.context <= card["context"])
            cap = pool.policy.cap(stats)
            if shortage(dict(stats, ram=stats["total"], gpu=stats.get("gpuTotal")), cost, cost, cap):
                continue
            new = Cost() if warm else cost
            wait = bool(shortage(stats, new, pool.total()+new, cap))
            score = (wait, not tested, not warm, cost.gpu + cost.ram)
            note = "Автоподбор · " + ("проверено для роли" if tested else "качество роли не проверено")
            if warm:
                note += " · в памяти"
            options.append((score, Decision(role, name, note), adapter, model, placement, cost))
        except Exception:
            if fixed:
                raise
    if not options:
        raise ProviderError("Нет доступной разрешённой модели. Проверьте возможности, контекст и лимиты памяти.")
    return min(options, key=lambda row: row[0])[1:]
