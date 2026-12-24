"""Offline estimates. No inference and no filesystem access."""
from catalog import RELEASES, VERIFIED

MIB = 2**20
GIB = 1024 * MIB


def kv_stride(dims: dict) -> int | None:
    """Bytes/token for a conventional FP16 key/value cache."""
    layers, width, heads, kv, key, value = (dims.get(k) for k in (
        "block_count", "embedding_length", "attention.head_count",
        "attention.head_count_kv", "attention.key_length", "attention.value_length"))
    if not all(type(n) is int and 0 < n <= 65536 for n in (layers, heads, kv)) or kv > heads:
        return None
    if type(width) is int and 0 < width <= 2**20 and width % heads == 0:
        key = width // heads if key is None else key
        value = width // heads if value is None else value
    if not all(type(n) is int and 0 < n <= 65536 for n in (key, value)):
        return None
    stride = 2 * layers * kv * (key + value)
    return stride if stride <= 64 * MIB else None


def memory(item: dict, stats: dict, context: int) -> dict:
    stride = kv_stride(item.get("dimensions", {}))
    weights = item.get("weightBytes", item["size"])
    free = stats["ram"]
    gpu = stats.get("gpu")
    maximum = item.get("context")
    limit = min(context, maximum) if maximum else context

    def plan(n):
        cache = (stride or 256 * 1024) * n
        buffers = 512 * MIB + n * 32768
        work = weights + cache + buffers
        # Reserve headroom separately on each device. Never pool RAM and VRAM.
        gpu_need = work + 768 * MIB
        cpu_need = work + GIB
        placement = None
        if gpu is not None and gpu >= gpu_need and free >= 2 * GIB:
            placement = "GPU"
        elif free >= cpu_need:
            placement = "CPU"
        return dict(context=n, placement=placement, cache=cache, buffers=buffers,
                    gpuNeed=gpu_need, hostNeed=2 * GIB, cpuNeed=cpu_need)

    current = plan(context)
    options = [plan(n) for n in range(limit // 512 * 512, 1023, -512)]
    best = next((p for p in options if p["placement"] == "GPU"), None)
    if not best:
        best = next((p for p in options if p["placement"]), None)
    advice = []
    if not stride:
        advice.append("Геометрия KV-кэша неизвестна. Условный расчёт по 256 КиБ на токен.")
    if gpu is None:
        advice.append("Свободная VRAM неизвестна. Оценён только вариант CPU.")
    elif gpu < current["gpuNeed"]:
        advice.append(f"Для GPU с резервом не хватает {(current['gpuNeed'] - gpu) / GIB:.2f} ГиБ VRAM.")
    if free < current["hostNeed"]:
        advice.append("Для варианта GPU мало свободной RAM.")
    if free < current["cpuNeed"]:
        advice.append(f"Для CPU с резервом не хватает {(current['cpuNeed'] - free) / GIB:.2f} ГиБ RAM.")
    if best:
        advice.append(f"По памяти попробуйте {best['placement']} и контекст {best['context']} токенов.")
    elif limit >= 1024:
        advice.append("Освободите память или выберите меньшую сборку. Даже 1024 токена не проходят оценку доступных вариантов.")
    else:
        advice.append("Предел модели ниже минимального окна приложения в 1024 токена.")
    if stats.get("load", 0) >= 90:
        advice.append("GPU сильно загружен. Повторите оценку после завершения других задач.")
    return dict(**current, weights=weights, ram=free, gpu=gpu, load=stats.get("load"),
                approximate=not stride, best=best, advice=advice)


def assess(item: dict, engine: str, version: str | None, stats: dict, context: int) -> dict:
    external = "path" in item
    arch = item.get("architecture") or item.get("family")
    quant = item.get("quant")
    reasons, issues = [], []
    if external and not item.get("directoryChecked"):
        issues.append("Старый снимок. Обновите источник для проверки структуры GGUF.")
    if item.get("kind", "model") != "model":
        issues.append("Дополнительный компонент не предназначен для самостоятельного чата.")
    if item.get("groupError"):
        issues.append(item["groupError"])
    if item.get("format") not in ("gguf", "GGUF v2", "GGUF v3"):
        issues.append("Формат не распознан как поддерживаемый GGUF.")
    if item.get("capabilities") is not None and "completion" not in item["capabilities"]:
        issues.append("Движок не заявил текстовую генерацию.")
    if item.get("family") and item.get("architecture") and item["family"] != item["architecture"]:
        issues.append("Архитектура в описании движка расходится с метаданными.")
    if not arch:
        reasons.append("Архитектура неизвестна.")
    if not quant or quant.startswith("type "):
        reasons.append("Квантизация неизвестна.")
    if not item.get("context"):
        reasons.append("Предел контекста неизвестен.")
    elif context > item["context"]:
        issues.append(f"Запрошено {context} токенов при пределе {item['context']}.")
    if item.get("projectors"):
        reasons.append("Связь с проектором не проверена. Его память и изображения не учтены.")
    if item.get("loaded"):
        reasons.append("Модель уже в памяти. Расчёт для новой загрузки может завышать дефицит.")
    evidence = {c["sha256"]: c for c in RELEASES.values()} if external else VERIFIED
    profiles = [c for c in (*VERIFIED.values(), *RELEASES.values()) if c["engine"] == engine and c.get("version") == version and version]
    matches = [c for c in profiles if c["family"] == arch and c["quant"] == quant]
    if not profiles:
        reasons.append("Нет испытаний для этой версии движка." if version else "Версия движка недоступна.")
    elif not matches:
        reasons.append("Для этой пары архитектуры и квантизации нет испытаний на данной версии.")
    else:
        reasons.append("Архитектура и квантизация встречались в испытаниях этой версии.")
    card = evidence.get(item.get("sha256" if external else "digest"))
    identified = (item.get("format") == "GGUF v3" and item.get("parts") == 1 if external else
                  item.get("capabilities") and item.get("version") == version
                  and item.get("engine") == engine and item.get("format") == "gguf")
    tested = bool(card and card in matches and card["context"] == context and item.get("context")
                  and identified and item["size"] == card["size"] and not issues)
    if external:
        reasons.append("Оценка по снимку. Перед загрузкой файл будет проверен повторно.")
    elif card and not tested:
        reasons.append(f"Испытана конфигурация {card['engine']} {card['version']}, {card['context']} токенов.")
    if issues:
        status = "blocked"
    elif tested:
        status = "tested"
    elif matches and item.get("context") and item["format"] != "GGUF v2":
        status = "likely"
    else:
        status = "unknown"
    if item.get("format") == "GGUF v2":
        reasons.append("Для GGUF v2 нет подтверждения поддержки.")
    budget = None
    if (not item.get("groupError") and item.get("kind", "model") == "model" and item["size"] > 0
            and (not external or item.get("directoryChecked"))):
        budget = memory(item, stats, context)
    return dict(status=status, engine=engine, version=version, reasons=issues + reasons, memory=budget)
