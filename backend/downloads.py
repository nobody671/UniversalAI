"""Only pinned releases can be fetched. No redirects via the HTTP client."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from threading import Event
import time
from uuid import uuid4

import httpx

from catalog import RELEASES, release_url
from gguf import inspect_header
from library import Selection, check_path
from providers import ProviderError
from windows_runtime import lock_source


CDN = {"us.aws.cdn.hf.co", "cas-bridge.xethub.hf.co", "cdn-lfs.huggingface.co"}


def redirect(raw):
    url = httpx.URL(raw)
    if (url.scheme != "https" or url.host not in CDN or url.port is not None
            or url.userinfo or url.fragment or "\\" in raw):
        raise ProviderError("Перенаправление за пределы доверенного источника запрещено.")
    return url


async def transfer(client, card, out, progress):
    start, size = out.tell(), card["size"]
    if start == size:
        return
    if start > size:
        raise ProviderError("Размер частичного файла не совпадает.")
    url = release_url(card)
    headers = {"Accept-Encoding": "identity"}
    if start:
        headers["Range"] = f"bytes={start}-"
    # Check immutable LFS object identity on every attempt, before following the signed URL.
    async with client.stream("GET", url, headers=headers) as origin:
        if (origin.status_code not in (302, 307) or
                origin.headers.get("x-linked-etag", "").strip('"') != card["sha256"]
                or origin.headers.get("x-linked-size") != str(size)):
            raise ProviderError("Источник или версия файла не подтверждены. Загрузка остановлена.")
        target = redirect(origin.headers.get("location", ""))
    async with client.stream("GET", target, headers=headers) as response:
        if start and (response.status_code != 206 or
                      response.headers.get("content-range") != f"bytes {start}-{size-1}/{size}"):
            raise ProviderError("Сервер не подтвердил позицию продолжения. Данные не дописаны.")
        if (not start and response.status_code != 200 or
                response.headers.get("content-encoding","identity") != "identity" or
                int(response.headers.get("content-length", size-start)) != size-start):
            raise ProviderError("Неожиданный ответ сервера или размер файла.")
        t = time.monotonic()
        async for chunk in response.aiter_bytes(256*1024):
            if out.tell()+len(chunk)>size or out.write(chunk)!=len(chunk):
                raise ProviderError("Размер потока не соответствует каталогу.")
            progress(out.tell(), int((out.tell()-start)/max(.01,time.monotonic()-t)))
            await asyncio.sleep(0)
        if out.tell()!=size:
            raise ProviderError("Загрузка прервалась. Можно продолжить.")


def verify(path, card):
    if path.stat().st_size != card["size"]:
        raise ProviderError("Размер файла не совпадает.")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != card["sha256"]:
            raise ProviderError("Контрольная сумма SHA-256 не совпадает. Файл отклонён.")
    meta = inspect_header(path, Event())
    if (meta["kind"] != "model" or meta["parts"] != 1 or meta["quant"] != card["quant"]
            or meta["architecture"] != card["family"]):
        raise ProviderError("Метаданные GGUF не соответствуют карточке.")


def file_id(path):
    return identity(path.lstat())


def identity(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or
            getattr(info,"st_file_attributes",0) & 1024):
        raise ProviderError("Небезопасный путь файла.")
    return f"{info.st_dev}-{info.st_ino}-{info.st_birthtime_ns}"


def delete_owned(path, expected, modified):
    # Mark exactly the opened object for deletion, avoiding a path substitution after checking.
    import ctypes as c
    from ctypes import wintypes as w
    import msvcrt
    from windows_runtime import kernel, INVALID
    handle = kernel.CreateFileW(str(path), 0x80010000, 0, None, 3, 0x00200000, None)
    if handle == INVALID:
        raise ProviderError("Не удалось открыть файл монопольно. Закройте его и повторите.")
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(w.HANDLE(handle))
        raise
    try:
        info = os.fstat(fd)
        if identity(info) != expected or (modified is not None and info.st_mtime_ns != modified):
            raise ProviderError("Нельзя удалить подменённый файл.")
        disposition = w.BOOL(1)
        if not kernel.SetFileInformationByHandle(w.HANDLE(handle),4,c.byref(disposition),c.sizeof(disposition)):
            raise ProviderError("Удаление файла не подтверждено.")
    finally:
        os.close(fd)

class Downloads:
    def __init__(self, library, base, transport=None):
        self.library = library
        self.default = base / "models"
        self.transport = transport
        self.lock = asyncio.Lock()
        self.active = {}
        row = library.db.execute("SELECT value FROM preferences WHERE id=4").fetchone()
        self.rows = json.loads(row[0]) if row else {}
        for record in self.rows.values():
            if record["state"] not in ("ready", "error", "cancelled"):
                record.update(state="paused", speed=0)

    def save(self):
        with self.library.db:
            self.library.db.execute("INSERT OR REPLACE INTO preferences VALUES(4,?)", (json.dumps(self.rows),))

    def submit(self, uid, folder=None):
        if uid not in RELEASES or uid in self.active:
            raise ProviderError("Загрузка недоступна или уже выполняется.")
        card = RELEASES[uid]
        entry = self.rows.get(uid)
        if not entry:
            if any(f.get("sha256")==card["sha256"] for f in self.library.snapshot()["entries"]):
                raise ProviderError("Сборка уже зарегистрирована. Откройте «Мои модели».")
            directory = Path(folder) if folder else self.default
            if not folder:
                check_path(directory.parent, True)
                directory.mkdir(exist_ok=True)
            check_path(directory, True)
            entry = dict(folder=str(directory), token=uuid4().hex, received=0,
                         sha=card["sha256"], revision=card["revision"], filename=card["filename"])
            self.rows[uid] = entry
        if entry["sha"]!=card["sha256"] or entry["revision"]!=card["revision"] or entry["filename"]!=card["filename"]:
            raise ProviderError("Версия изменилась. Старый файл не будет продолжен.")
        entry.update(state="queued", speed=0, error="")
        self.save()
        task = asyncio.create_task(self.run(uid, entry, card))
        self.active[uid] = task
        task.add_done_callback(lambda _: self.active.pop(uid, None))
        return task

    def stop(self, uid, cancel=False):
        task = self.active.get(uid)
        if not task or self.rows[uid]["state"] not in ("queued","running"):
            raise ProviderError("Загрузка уже остановлена или проверяется.")
        self.rows[uid].update(state="cancelled" if cancel else "paused", speed=0)
        self.save()
        task.cancel()

    def paths(self, entry):
        root = Path(entry["folder"])
        if (not re.fullmatch("[0-9a-f]{32}",entry["token"]) or
                not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.gguf", entry["filename"])):
            raise ProviderError("Неверная запись загрузки.")
        check_path(root, True)
        return root, root / (".universalai-"+entry["token"]+".part"), root / entry["filename"]

    async def run(self, uid, entry, card):
        try:
            async with self.lock:
                root, partial, target = self.paths(entry)
                with lock_source(root, folder=True):
                    if os.path.lexists(target):
                        check_path(target,False)
                        if entry.get("identity") != file_id(target):
                            raise ProviderError("Имя занято. Добавьте существующий GGUF или выберите другую папку.")
                    else:
                        if entry.get("modified"):
                            raise ProviderError("Загруженный файл отсутствует. Проверьте папку или удалите запись загрузки.")
                        entry["state"] = "running"
                        existing = os.path.lexists(partial)
                        if existing and entry.get("identity") != file_id(partial):
                            raise ProviderError("Частичный файл заменён.")
                        offset = partial.stat().st_size if existing else 0
                        if shutil.disk_usage(root).free < card["size"]-offset + 16*1024**2:
                            raise ProviderError("Недостаточно места на диске.")
                        with partial.open("r+b" if existing else "x+b") as out:
                            if existing and entry["identity"] != file_id(partial):
                                raise ProviderError("Частичный файл изменился.")
                            entry.update(identity=file_id(partial), received=out.seek(0,2))
                            self.save()
                            async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                    timeout=30, transport=self.transport) as client:
                                await transfer(client,card,out,lambda n,v:entry.update(received=n,speed=v))
                            out.flush()
                            os.fsync(out.fileno())
                        entry.update(state="checking",speed=0)
                        with lock_source(partial):
                            await asyncio.to_thread(verify,partial,card)
                        if file_id(partial)!=entry["identity"] or os.path.lexists(target):
                            raise ProviderError("Файл изменился или имя занято.")
                        # Windows rename fails if the destination appeared in the meantime.
                        partial.rename(target)
                        entry["modified"] = target.stat().st_mtime_ns
                        self.save()
                    entry.update(state="checking",speed=0)
                    with lock_source(target):
                        if file_id(target)!=entry["identity"]:
                            raise ProviderError("Файл заменён.")
                        await asyncio.to_thread(verify,target,card)
                        result = await self.library.register(Selection(paths=[str(target)],folder=False))
                        if result.get("error"):
                            raise ProviderError(result["error"])
                    entry.update(state="ready", received=card["size"], modified=target.stat().st_mtime_ns)
        except asyncio.CancelledError:
            if entry["state"]!="cancelled":
                entry["state"]="paused"
        except ProviderError as exc:
            entry.update(state="error",error=str(exc))
        except httpx.HTTPError:
            entry.update(state="error",error="Ошибка соединения. Проверьте сеть и продолжите загрузку.")
        except Exception:
            entry.update(state="error",error="Проверьте доступ к файлу, свободное место и возможность регистрации.")
        finally:
            entry["speed"]=0
            self.save()

    async def close(self):
        for task in list(self.active.values()):
            task.cancel()
        await asyncio.gather(*list(self.active.values()), return_exceptions=True)

    def remove(self, uid, pool):
        if uid in self.active:
            raise ProviderError("Сначала остановите загрузку.")
        row = self.rows[uid]
        card = RELEASES[uid]
        if row["filename"]!=card["filename"] or row["sha"]!=card["sha256"]:
            raise ProviderError("Запись не соответствует каталогу.")
        root, partial, target = self.paths(row)
        if any(s.model.get("path")==str(target) for s in pool.sessions.values()):
            raise ProviderError("Сначала выгрузите модель в разделе «Ресурсы».")
        with lock_source(root, folder=True):
            for path in (partial,target):
                if os.path.lexists(path) and file_id(path)==row.get("identity"):
                    if path==target:
                        # Only remove the exact downloaded version, never a user's edited replacement.
                        if path.stat().st_mtime_ns != row.get("modified"):
                            raise ProviderError("Файл изменился. Удаление запрещено.")
                    delete_owned(path,row["identity"],row.get("modified") if path==target else None)
                    break
            else:
                if row.get("identity") and (os.path.lexists(target) or os.path.lexists(partial)):
                    raise ProviderError("Файл заменён. Удаление запрещено.")
                path = None
        if path == target:
            with self.library.db:
                self.library.db.execute("DELETE FROM library_sources WHERE location=? AND folder=0",
                                        (os.path.normcase(str(target)),))
        del self.rows[uid]
        self.save()
