"""Closed catalog. A proposal is data, never a dispatch target."""
from dataclasses import dataclass
from enum import IntEnum
import json
import re
from types import MappingProxyType
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class Contract(BaseModel):
    # No automatic trimming of paths or conversion of strings to numbers.
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class Envelope(Contract):
    version: StrictInt = Field(ge=1, le=1)
    tool: str = Field(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$", max_length=64)
    arguments: dict


class Target(Contract):
    resource: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    path: str = Field(default="", max_length=240)


class Risk(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    RESTRICTED = 4


class Spec(Contract):
    id: str
    version: StrictInt = Field(ge=1, le=1)
    description: str = Field(min_length=1, max_length=120)
    operation: Literal["read", "list", "create", "modify", "delete", "launch", "status"]
    kind: Literal["file", "directory", "application", "synthetic"]
    risk: Risk
    inputs: type[Target]
    outputs: type[Contract]
    precondition: str = Field(min_length=1)
    postcondition: str = Field(min_length=1)
    timeout: int = Field(gt=0, le=120)
    max_output: int = Field(gt=0, le=65536)
    cancellable: bool
    repeat: Literal["safe", "never"]

    @property
    def changes(self):
        return self.operation not in {"read", "list", "status"}


@dataclass(frozen=True)
class Proposal:
    spec: Spec
    args: Target
    canonical: str


def unique(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("Повтор поля JSON")
        values[key] = value
    return values


def bounded(value, depth=1):
    if depth > 8:
        raise ValueError("Превышена глубина JSON")
    if type(value) is str:
        if len(value.encode()) > 4096 or "\0" in value:
            raise ValueError("Недопустимая строка")
    elif type(value) in (dict, list):
        if len(value) > 64:
            raise ValueError("Слишком много элементов")
        if isinstance(value, dict):
            for k in value:
                bounded(k, depth)
            value = value.values()
        for v in value:
            bounded(v, depth+1)
    elif type(value) is float:
        raise ValueError("Дробные и специальные числа не поддерживаются")


class Registry:
    def __init__(self, specs=()):
        catalog = {}
        for spec in specs:
            if not isinstance(spec, Spec) or spec.id in catalog:
                raise ValueError("Некорректная или повторная регистрация")
            if not re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*", spec.id) or len(spec.id)>64:
                raise ValueError("Недопустимое имя")
            floor = Risk.HIGH if spec.operation == "delete" else Risk.MEDIUM if spec.changes else Risk.LOW
            if spec.risk < floor or (spec.changes and spec.repeat != "never"):
                raise ValueError("Недопустимая политика риска или повтора")
            catalog[spec.id] = spec
        self.catalog = MappingProxyType(catalog)

    def parse(self, raw: str) -> Proposal:
        if type(raw) is not str or len(raw)>16384 or len(raw.encode())>16384:
            raise ValueError("Некорректный размер предложения")
        try:
            obj = json.loads(raw, object_pairs_hook=unique)
            bounded(obj)
            env = Envelope.model_validate(obj)
        except (ValueError, RecursionError):
            raise ValueError("Ожидалось одно строгое предложение версии 1") from None
        spec = self.catalog.get(env.tool)
        if spec is None:
            raise ValueError("Инструмент не зарегистрирован")
        try:
            args = spec.inputs.model_validate(env.arguments)
        except ValueError:
            raise ValueError("Аргументы не соответствуют инструменту") from None
        return Proposal(spec, args, json.dumps(obj, sort_keys=True, separators=(",", ":")))

    def result(self, name, raw):
        spec = self.catalog[name]
        result = spec.outputs.model_validate(raw)
        if len(result.model_dump_json().encode()) > spec.max_output:
            raise ValueError("Превышен размер результата")
        return result
