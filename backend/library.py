"""User-selected GGUF references. The only writes are SQLite snapshots."""
import asyncio
import json
import hashlib
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field

from catalog import RELEASES, VERIFIED
from hardware import Monitor
from compatibility import assess
from gguf import Cancelled, InvalidGGUF, inspect_header
from storage import Strict


class Selection(Strict):
    paths: list[str] = Field(min_length=1, max_length=32)
    folder: bool
    recursive: bool = True


class Reference(Strict):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Criteria(Strict):
    task: Literal["chat", "coding", "review", "vision"]
    context: int = Field(ge=1024, le=16384)


class Analysis(Strict):
    context: int = Field(ge=1024, le=16384, multiple_of=512)
    name: str = Field(default="", max_length=160)


def describe_groups(entries):
    groups, projectors = {}, {}
    for item in entries:
        path = Path(item["path"])
        folder = os.path.normcase(str(path.parent))
        if item["kind"] == "mmproj":
            projectors.setdefault((folder, item["name"].casefold()), []).append(str(path))
        if item["kind"] != "model" or item["parts"] == 1:
            continue
        match = re.fullmatch(r"(.+)-(\d{5})-of-(\d{5})", path.stem, re.I)
        if match and (int(match[2]), int(match[3])) != (item["part"], item["parts"]):
            item["groupError"] = "Номер части в имени расходится с заголовком."
        ident = ("prefix", match[1].casefold()) if match else ("metadata", item["name"].casefold())
        groups.setdefault((folder, ident), []).append(item)
    for group in groups.values():
        parts = {v["part"] for v in group}
        first = next((v for v in group if v["part"] == 1), group[0])
        error = None
        fields = ("parts", "architecture", "quant", "context", "totalTensors", "format")
        if len(parts) != len(group):
            error = "Повторяются номера частей. Набор неоднозначен."
        elif any(v.get("groupError") for v in group) or any(
                len({v[k] for v in group if v.get(k)}) > 1 for k in fields):
            error = "Противоречивые метаданные частей GGUF."
        elif len(parts) != first["parts"]:
            error = f"Неполный набор GGUF. Найдено {len(parts)} из {first['parts']} частей."
        elif any(not v.get("directoryChecked") for v in group):
            error = "Обновите все части для проверки структуры."
        elif first.get("totalTensors") and sum(v["tensors"] for v in group) != first["totalTensors"]:
            error = "Сумма тензоров расходится с заголовком набора."
        total = sum(v["size"] for v in group)
        for item in group:
            item["present"] = len(parts)
            if error:
                item["groupError"] = error
            else:
                item.update(weightBytes=total, dimensions=first["dimensions"], name=first["name"])
                for key in ("architecture", "quant", "context"):
                    item[key] = first.get(key) or item.get(key)
    for item in entries:
        if item["kind"] == "model":
            folder = os.path.normcase(os.path.dirname(item["path"]))
            item["projectors"] = projectors.get((folder, item["name"].casefold()), [])


def check_path(path: Path, folder: bool):
    if (not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts
            or (os.name == "nt" and (len(path.drive) != 2 or ":" in str(path)[2:]))):
        raise ValueError("Invalid path")
    for item in [*reversed(path.parents), path]:
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ValueError("Link not allowed")
    if folder:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Not a folder")
    elif not stat.S_ISREG(info.st_mode) or path.suffix.lower() != ".gguf" or info.st_nlink > 1:
        raise ValueError("Not a standalone GGUF")


def scan(selection: Selection, stop: Event):
    result = []
    visited = 0
    for raw in {os.path.normcase(str(Path(p))): p for p in selection.paths}.values():
        root = Path(raw)
        check_path(root, selection.folder)
        files, skipped, warnings = [], 0, []
        stack = [(root, selection.folder)]
        while stack:
            if stop.is_set():
                raise Cancelled
            path, folder = stack.pop()
            try:
                check_path(path, folder)
                if folder:
                    with os.scandir(path) as items:
                        for item in items:
                            if stop.is_set():
                                raise Cancelled
                            visited += 1
                            if visited > 10000:
                                raise OverflowError
                            sub = item.is_dir(follow_symlinks=False)
                            if (sub and selection.recursive) or (not sub and item.name.lower().endswith(".gguf")):
                                stack.append((Path(item.path), sub))
                else:
                    if len(files) >= 500:
                        raise OverflowError
                    metadata = inspect_header(path, stop)
                    if any(c["size"] == metadata["size"] for c in RELEASES.values()):
                        digest = hashlib.sha256()
                        with path.open("rb") as src:
                            while chunk := src.read(1024**2):
                                if stop.is_set():
                                    raise Cancelled
                                digest.update(chunk)
                        metadata["sha256"] = digest.hexdigest()
                    files.append(dict(path=str(path), **metadata))
            except (OSError, ValueError) as exc:
                if path == root:
                    raise
                skipped += 1
                if len(warnings) < 5:
                    reason = str(exc) if isinstance(exc, InvalidGGUF) else "Недоступно или не поддерживается."
                    warnings.append(f"{path.name} — {reason}")
        result.append((root, dict(files=files, recursive=selection.recursive, skipped=skipped, warnings=warnings)))
    return result


class Library:
    def __init__(self, store):
        self.db = store.db
        self.stop = None

    def snapshot(self):
        sources, entries = [], {}
        for row in self.db.execute("SELECT * FROM library_sources ORDER BY rowid"):
            data = json.loads(row["snapshot"])
            sources.append(dict(id=row["id"], path=row["path"], folder=bool(row["folder"]),
                                recursive=data.get("recursive", True), warnings=data.get("warnings", []),
                                checked=row["checked"], skipped=data["skipped"], count=len(data["files"])))
            for item in data["files"]:
                key = os.path.normcase(item["path"])
                if key not in entries or entries[key]["checked"] <= row["checked"]:
                    entries[key] = dict(item, checked=row["checked"])
        describe_groups(entries.values())
        return dict(sources=sources, entries=list(entries.values()),
                    verified=[dict(digest=k, **v) for k, v in VERIFIED.items()],
                    releases=[dict(id=k, **v) for k, v in RELEASES.items()])

    async def register(self, selection: Selection):
        if self.stop is not None:
            raise HTTPException(409)
        stop = self.stop = Event()
        try:
            rows = await asyncio.to_thread(scan, selection, stop)
            if stop.is_set():
                raise Cancelled
            changed = 0
            existing = {os.path.normcase(item["path"]) for item in self.snapshot()["entries"]}
            with self.db:
                for root, data in rows:
                    prior = self.db.execute("SELECT snapshot FROM library_sources WHERE location=?",
                                            (os.path.normcase(str(root)),)).fetchone()
                    if prior:
                        def signatures(snapshot):
                            return {f["path"]: (f["size"], f.get("modifiedNs")) for f in snapshot["files"]}
                        old, new = signatures(json.loads(prior[0])), signatures(data)
                        changed += sum(old.get(p) != new.get(p) for p in old.keys() | new.keys())
                    self.db.execute("""INSERT INTO library_sources VALUES(?,?,?,?,?,?)
                        ON CONFLICT(location) DO UPDATE SET snapshot=excluded.snapshot, folder=excluded.folder,
                        checked=excluded.checked""", (uuid4().hex, os.path.normcase(str(root)),
                        str(root), selection.folder, json.dumps(data), datetime.now(timezone.utc).isoformat()))
            snapshot = self.snapshot()
            added = sum(os.path.normcase(item["path"]) not in existing for item in snapshot["entries"])
            return dict(snapshot, changed=changed, added=added)
        except Cancelled:
            return dict(error="Чтение отменено. Библиотека не изменилась.")
        except OverflowError:
            return dict(error="Слишком много объектов. Выберите папку меньшего размера.")
        except InvalidGGUF as exc:
            return dict(error=str(exc) + " Снимок не изменён.")
        except (ValueError, OSError):
            return dict(error="Путь недоступен, содержит ссылку или GGUF не поддерживается. Записи сохранены без изменений.")
        finally:
            stop.set()
            self.stop = None


def mount_library(api, library, provider, monitor=None, manager=None):
    monitor = monitor or Monitor()

    @api.post("/v1/library")
    async def listing():
        from roles import settings
        from llamacpp import file_key
        from budget import estimate
        config = settings(manager.store)
        data = library.snapshot()
        for card in data["verified"] + data["releases"]:
            card["gpuEstimate"] = estimate(card,card["context"],"gpu").gpu
            card["cpuEstimate"] = estimate(card,card["context"],"cpu").ram
        for item in data["entries"]:
            key = file_key(item)
            item["key"] = key
            item["roles"] = [role for role, name in config.assignments.items() if name == key]
            item["enabled"] = key in config.allowed
        return data

    @api.post("/v1/assess")
    async def assessment(req: Analysis):
        try:
            models = await provider.models()
        except Exception:
            models = []
        selected = next((m for m in models if m["name"] == req.name), None)
        if selected:
            try:
                selected.update(await provider.details(req.name))
            except Exception:
                pass  # The tag alone cannot supply cache geometry.
        stats = await monitor.sample()
        files = library.snapshot()["entries"]
        from recommendations import admission
        from router import placement_for
        prefs = manager.store.snapshot()["preferences"]
        reports = dict(models={}, files={})
        for model in models:
            external = model.get("external")
            item = next((f for f in files if f["path"] == model.get("path")), model) if external else model
            report = assess(item, model["engine"], model.get("version"), stats, req.context)
            if report["status"] != "blocked":
                placement = placement_for(provider.resolve(model["name"]), model, prefs, stats)
                report["budget"] = admission(item | {"name":model["name"]}, placement, req.context, stats, manager.pool)
            reports["files" if external else "models"][model.get("path") or model["name"]] = report
        return reports

    # Only Electron main can submit paths, from a native selection or a trusted file drop.
    api.post("/v1/register")(library.register)

    @api.post("/v1/refresh")
    async def refresh(req: Reference):
        source = library.db.execute("SELECT * FROM library_sources WHERE id=?", (req.id,)).fetchone()
        if not source:
            raise HTTPException(404)
        return await library.register(Selection(paths=[source["path"]], folder=bool(source["folder"]),
                                                recursive=json.loads(source["snapshot"]).get("recursive", True)))

    @api.post("/v1/forget")
    async def forget(req: Reference):
        if library.stop:
            raise HTTPException(409)
        with library.db:
            library.db.execute("DELETE FROM library_sources WHERE id=?", (req.id,))
        return library.snapshot()

    @api.post("/v1/stopScan")
    async def cancel():
        if library.stop:
            library.stop.set()

    @api.post("/v1/recommend")
    async def suggest(req: Criteria):
        models = await provider.models()
        stats = await monitor.sample()
        from recommendations import rank
        from roles import settings
        config = settings(manager.store)
        assigned = config.assignments.get(req.task) if config.mode == "multiple" else manager.store.snapshot()["preferences"].model
        for model in models:
            model["loaded"] = any(s.model["name"] == model["name"] and s.context == req.context
                                  and s.state in ("idle","active") for s in manager.pool.sessions.values())
        return rank(models, library.snapshot()["entries"], req.task, req.context,
                    stats, manager.pool.policy, manager.pool.total(), assigned)
