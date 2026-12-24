"""Offline test evidence. A tag alone does not establish model identity."""
VERIFIED = {
    "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0": {
        "author":"Qwen", "publisher":"Ollama", "parameters":"4B", "name": "qwen3:4b-instruct-2507-q4_K_M", "family": "qwen3", "quant": "Q4_K_M",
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


# Only reviewed, immutable releases. Never accept a repository or URL from IPC.
RELEASES = {
    "q25-small-q4km": dict(
        name="Qwen2.5 0.5B Instruct", author="Qwen", publisher="Qwen", license="Apache-2.0",
        repository="Qwen/Qwen2.5-0.5B-Instruct-GGUF", revision="9217f5db79a29953eb74d5343926648285ec7e67",
        filename="qwen2.5-0.5b-instruct-q4_k_m.gguf", size=491400032,
        sha256="74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db",
        family="qwen2", parameters="0.5B", quant="Q4_K_M", context=4096,
        engine="llama.cpp", version="b13368", task="chat",
        evidence="Проверены текстовый чат, переключение и отмена. Качество проверки кода не оценено."),
}


def release_url(card):
    import re
    if not (re.fullmatch(r"[\w-]+/[\w.-]+", card["repository"], re.ASCII)
            and re.fullmatch(r"[a-f0-9]{40}", card["revision"])
            and re.fullmatch(r"[\w-][\w.-]*\.gguf", card["filename"], re.ASCII)
            and re.fullmatch(r"[a-f0-9]{64}", card["sha256"]) and card["size"] > 0):
        raise ValueError("Invalid release")
    return f"https://huggingface.co/{card['repository']}/resolve/{card['revision']}/{card['filename']}"
