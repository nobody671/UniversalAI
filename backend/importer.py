"""GGUF import is an explicit storage operation on a private adapter."""
import asyncio
import hashlib
import os
from pathlib import Path
import shutil

from library import check_path
from llamacpp import obstacle, validate_source
from provider import Ollama
from providers import ProviderError
from windows_runtime import lock_source


class Importer:
    def __init__(self, storage=None):
        self.storage = Path(storage or os.environ.get("OLLAMA_MODELS") or
                            Path(os.environ["USERPROFILE"])/".ollama"/"models")
        self.task = None
        self.progress = dict(state="idle",message="")

    def start(self, item):
        if self.task and not self.task.done():
            raise ProviderError("Дождитесь окончания импорта.")
        if reason := obstacle(item):
            raise ProviderError(reason)
        self.progress = dict(state="hash", message="Проверяем GGUF…")
        self.task = asyncio.create_task(self.run(item))
        return self.task

    def cancel(self):
        if self.task and not self.task.done() and self.progress["state"] in ("hash","copy"):
            self.task.cancel()
            self.progress.update(state="cancelled",message="Импорт остановлен. Уже переданные блоки могут остаться в Ollama.")

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def run(self, item):
        server = Ollama(self.storage)
        path = Path(item["path"])
        try:
            check_path(self.storage, True)
            check_path(path,False)
            with lock_source(path):
                await asyncio.to_thread(validate_source,item)
                hasher = hashlib.sha256()
                with path.open("rb") as f:
                    while data := f.read(1024**2):
                        hasher.update(data)
                        await asyncio.sleep(0)
                digest = hasher.hexdigest()
                name = "universalai-" + digest[:20] + ":latest"
                url = "blobs/sha256:" + digest
                client = await server.connect()

                async def check_name():
                    if not await asyncio.to_thread(server.owns_listener):
                        raise ProviderError("Сервер импорта недоступен.")
                    tags = (await client.get("tags")).raise_for_status().json()["models"]
                    if any(m["name"].casefold()==name for m in tags):
                        raise ProviderError("Имя уже занято. Проверьте существующую модель "+name)

                await check_name()
                head = await client.head(url)
                if head.status_code == 404:
                    if shutil.disk_usage(self.storage).free < item["size"] + 64*1024**2:
                        raise ProviderError("Недостаточно места в хранилище Ollama.")
                    self.progress.update(state="copy",message="Передаём веса в Ollama…")

                    async def chunks():
                        with path.open("rb") as stream:
                            while chunk := stream.read(1024**2):
                                yield chunk

                    (await client.post(url, content=chunks(), headers={"Content-Length":str(item["size"]),
                         "Content-Type":"application/octet-stream"}, timeout=120)).raise_for_status()
                elif head.status_code != 200:
                    raise ProviderError("Не удалось проверить наличие весов.")
                await check_name()
                self.progress.update(state="commit",message="Ollama завершает импорт…")
                result = await client.post("create",json=dict(model=name,stream=False,
                    files={"model.gguf":"sha256:"+digest}), timeout=180)
                if result.raise_for_status().json().get("status")!="success":
                    raise ProviderError("Движок не подтвердил импорт.")
                if not any(m["name"]==name for m in await server.models()):
                    raise ProviderError("После импорта модель отсутствует в списке.")
                self.progress.update(state="ready",message="Импортировано в Ollama · "+name)
        except ProviderError as exc:
            self.progress.update(state="error",message=str(exc))
        except Exception:
            self.progress.update(state="error",message="Ошибка импорта. Проверьте GGUF, путь хранилища и версию Ollama.")
        finally:
            await server.reset()
