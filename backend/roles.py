"""Domain capabilities and preferences, independent of provider wire formats."""
from typing import Annotated, Literal

from pydantic import Field

from providers import ProviderError
from storage import Strict

Role = Literal["chat", "coding", "review", "vision"]
Key = Annotated[str, Field(min_length=1, max_length=160)]
INSTRUCTIONS = {
    "chat": "",
    "coding": "Помоги написать или исправить код. Не заявляй о его запуске.",
    "review": "Проверь результат по исходным требованиям. Объясни ошибки и предложи исправления.",
}


def check(role: Role, model: dict):
    if model.get("blocked"):
        raise ProviderError(model["blocked"])
    if role == "vision" and not model.get("images"):
        raise ProviderError("Поддержка изображений не подтверждена.")
    if model.get("text") is not True:
        raise ProviderError("Текстовая генерация не подтверждена. Проверьте возможности модели.")


class Routing(Strict):
    mode: Literal["single", "multiple"] = "single"
    automatic: bool = True
    manual: Role = "chat"
    assignments: dict[Role, Key] = Field(default_factory=dict)
    allowed: list[Key] = Field(default_factory=list, max_length=128)


def settings(store):
    row = store.db.execute("SELECT value FROM preferences WHERE id=3").fetchone()
    return Routing.model_validate_json(row[0]) if row else Routing()


def save_settings(store, config: Routing):
    with store.db:
        store.db.execute("INSERT OR REPLACE INTO preferences VALUES(3,?)", (config.model_dump_json(),))
