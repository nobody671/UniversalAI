"""Estimate one allocation and compare physical headroom and logical limits separately."""
from dataclasses import dataclass
import time

from compatibility import memory, GIB, MIB


@dataclass(frozen=True)
class Cost:
    ram: int = 0
    gpu: int = 0

    def __add__(self, other):
        return Cost(self.ram + other.ram, self.gpu + other.gpu)


def estimate(model, context, placement):
    plan = memory(model, {"ram": 0, "gpu": None}, context)
    work = plan["cpuNeed"] - GIB
    if placement == "cpu":
        return Cost(work)
    # A provider with dynamic offload also needs room for host-side weights.
    return Cost(work if placement == "dynamic" else GIB, work)


def reserves(stats):
    return Cost(min(4 * GIB, max(GIB, stats.get("total", 0) // 8)),
                min(GIB, max(768 * MIB, stats.get("gpuTotal", 0) // 8)))


def shortage(stats, new, total, cap=Cost(), margin=0):
    if time.monotonic() - stats.get("measured", time.monotonic()) > 3:
        return "Измерение устарело"
    guard = reserves(stats)
    for field, label in (("ram", "RAM"), ("gpu", "VRAM")):
        need, limit = getattr(total, field), getattr(cap, field)
        if not need:
            continue
        if limit and need > limit:
            return f"Превышен лимит {label} на {(need-limit)/GIB:.2f} ГиБ"
        available = stats.get(field)
        if available is None:
            return f"Свободная {label} неизвестна"
        # Compare reserved bytes with device capacity independently from current free bytes.
        # The latter already reflects resident pages, so only add incremental demand there.
        capacity = stats.get("total" if field == "ram" else "gpuTotal")
        deficit = getattr(new, field) + getattr(guard, field) + margin - available
        if capacity:
            deficit = max(deficit, need + getattr(guard, field) - capacity)
        if deficit > 0:
            return f"Недостаточно {label}, требуется ещё {deficit/GIB:.2f} ГиБ"
    return ""
