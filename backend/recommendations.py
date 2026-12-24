"""Pure ranking over registered models and pinned catalog entries."""
from budget import Cost, estimate, shortage
from catalog import RELEASES, VERIFIED


def rank(models, entries, task, context, stats, policy, reserved=Cost(), assigned=None):
    rows = []
    files = {f["path"]: f for f in entries}
    known = {f.get("sha256") for f in entries}
    cards = {**VERIFIED, **{c["sha256"]:c for c in RELEASES.values()}}
    for model in models:
        if model.get("blocked"):
            continue
        meta = files.get(model.get("path"), {})
        card = cards.get(meta.get("sha256") or model.get("digest"))
        item = meta | model  # Keep the provider key even when GGUF contains general.name.
        rows.append((item, card, None))
    for uid, card in RELEASES.items():
        if card["sha256"] not in known:
            rows.append((dict(card, version=None), card, uid))
    options = []
    for item, card, uid in rows:
        if task == "vision" or (not uid and item.get("context") and item["context"] < context):
            continue
        tested = bool(card and card["engine"] == item.get("engine") and card["version"] == item.get("version")
                      and card["context"] == context and card["task"] == task
                      and card["size"] == item["size"] and card["quant"] == item.get("quant")
                      and card["family"] == item.get("family"))
        warm = bool(item.get("loaded"))
        costs = []
        for device in ("gpu", "cpu"):
            cost = estimate(item, context, device)
            new = Cost() if warm else cost
            reason = shortage(stats, new, reserved+new, policy.cap(stats))
            costs.append((bool(reason), device.upper(), reason, cost))
        wait, device, reason, cost = min(costs,key=lambda v:v[0])
        pinned = not uid and assigned == item["name"]
        note = ("Назначена на роль. " if pinned else "") + (
            "Есть испытание для задачи. " if tested else "Пригодность для этой задачи не подтверждена. ")
        note += reason or ("Уже в памяти. " if warm else f"Предварительно хватает памяти для {device}. ")
        if wait:
            note += ". Освободите память или сократите контекст."
        if uid:
            note += " Требуется скачивание и доступный движок."
        options.append(((wait, bool(uid), not pinned, not tested, not warm, item["size"]),
                        dict(name=item["name"], label=item.get("label") or item["name"], release=uid,
                             reason=note, tested=tested, wait=wait, device=device, cost=cost)))
    return [v for _,v in sorted(options,key=lambda pair:pair[0])[:3]]


def admission(item, device, context, stats, pool):
    cost = estimate(item, context, device)
    matching = next((s for s in pool.sessions.values()
                     if s.model["name"]==item["name"] and s.placement==device and
                     s.context==context and s.state in ("idle","active")), None)
    if matching:
        return "Модель занята. Запрос попадёт в очередь." if matching.task else "Можно повторно использовать сеанс."
    reason = shortage(stats, cost, pool.total()+cost, pool.policy.cap(stats))
    limit = pool.policy.residents
    if reason or (limit and len(pool.sessions)>=limit):
        possible = shortage(dict(stats, ram=stats["total"],gpu=stats.get("gpuTotal")), cost, cost, pool.policy.cap(stats))
        if possible:
            return possible + ". Попробуйте меньшую модель или контекст."
        return (reason or "Достигнут лимит моделей") + ". Может потребоваться ожидание или выгрузка свободного сеанса."
    return "По оценке текущих бюджетов загрузка возможна. Перед запуском проверим ещё раз."
