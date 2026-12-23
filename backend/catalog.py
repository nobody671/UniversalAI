"""Offline test evidence. A tag alone does not establish model identity."""
VERIFIED = {
    "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0": {
        "name": "qwen3:4b-instruct-2507-q4_K_M", "family": "qwen3", "quant": "Q4_K_M",
        "engine": "Ollama", "version": "0.23.4", "license": "Apache 2.0", "size": 2497293803,
        "task": "chat", "context": 4096, "ram": 8 * 2**30, "gpu": 4 * 2**30,
        "evidence": "Русский чат, остановка, восстановление · RTX 4060 Ti · 4096 токенов",
    }
}


def recommend(models, stats, task, context):
    """Match only tested configurations. These are conservative filters, not admission."""
    for model in models:
        card = VERIFIED.get(model.get("digest"))
        if not card or card["task"] != task:
            continue
        if card.get("version") != model.get("version"):
            return {"reason": "Для текущей версии движка нет подтверждённого испытания."}
        if any(str(model.get(k)).lower() != str(card[k]).lower() for k in ("engine", "family", "quant")):
            continue
        if context > card["context"]:
            return {"reason": "Для такого контекста нет подтверждённого испытания."}
        if stats["ram"] < card["ram"] or (stats["gpu"] or 0) < card["gpu"]:
            return {"reason": f"Фильтр подбора требует {card['ram']/2**30:g} ГиБ свободной RAM "
                    f"и {card['gpu']/2**30:g} ГиБ VRAM. Проверьте варианты CPU и меньшего контекста в «Моих моделях»."}
        return {"name": model["name"], "reason": card["evidence"] + ". Запас RAM и VRAM достаточен по оценке."}
    return {"reason": "Нет установленной сборки с подтверждённым испытанием для этой задачи."}
