"""Only Electron main can submit confirmed disk or network operations."""
import secrets
from typing import Literal

from pydantic import Field

from catalog import RELEASES
from downloads import Downloads
from importer import Importer
from llamacpp import obstacle, validate_source
from providers import ProviderError
from storage import Strict


class Action(Strict):
    action: Literal["download","resume","pause","cancel","remove","import","stopImport"]
    id: str = Field(max_length=160)
    folder: str | None = Field(default=None,max_length=2048)


class Management:
    def __init__(self, library, base, manager, storage=None):
        self.jobs = Downloads(library,base)
        self.importer = Importer(storage)
        self.manager = manager
        self.pending = None

    async def close(self):
        await self.jobs.close()
        await self.importer.close()

    def status(self):
        return dict(rows=[dict(id=k,**{field:row.get(field) for field in
                    ("folder","filename","state","received","speed","error")},size=RELEASES[k]["size"])
                    for k,row in self.jobs.rows.items() if k in RELEASES],
                    importing=self.importer.progress)

    def preview(self, req):
        action, uid = req.action, req.id
        if action=="import":
            item = self.manager.provider.files.lookup(uid)
            if reason := obstacle(item):
                raise ProviderError(reason)
            return (f"Импортировать {item['path']} в Ollama?\nХранилище: {self.importer.storage}\n"
                    f"Возможна дополнительная копия весов ({item['size']/2**30:.2f} ГиБ). "
                    "Прямое подключение через llama.cpp копии не требует. Оригинал останется на месте.")
        if uid not in RELEASES:
            raise ProviderError("Нет записи в каталоге.")
        card = RELEASES[uid]
        row = self.jobs.rows.get(uid)
        if action=="remove":
            if uid in self.jobs.active:
                raise ProviderError("Сначала остановите загрузку.")
            if not row:
                raise ProviderError("Запись не найдена.")
            root, partial, target = self.jobs.paths(row)
            path = target if row.get("modified") else partial
            return f"Удалить запись загрузки и принадлежащий ей файл, если он существует?\n{path}\nНазначения этой модели могут стать недоступны."
        from budget import estimate
        cost = estimate(card,card["context"],"gpu")
        folder = row["folder"] if row else req.folder or self.jobs.default
        return (f"{card['name']} · {card['quant']} · {card['license']}\n"
                f"Источник: huggingface.co/{card['repository']}\n"
                f"Размер: {card['size']:,} байт\nПапка: {folder}\n"
                f"Оценка VRAM без системного запаса: {cost.gpu/2**30:.2f} ГиБ.\n"
                "Проверить и добавить в библиотеку без запуска. При наличии полной загрузки сеть не потребуется.")

    def execute(self, req):
        action, uid = req.action, req.id
        if action=="stopImport":
            self.importer.cancel()
        elif action=="import":
            self.importer.start(self.manager.provider.files.lookup(uid))
        elif action in ("cancel","pause"):
            self.jobs.stop(uid,action=="cancel")
        elif action=="remove":
            self.jobs.remove(uid,self.manager.pool)
        else:
            self.jobs.submit(uid,req.folder)
        return self.status()


def mount_management(api, service):
    from chat import ModelQuery

    @api.post("/v1/checkFile")
    async def check_file(req: ModelQuery):
        import asyncio
        try:
            item = service.manager.provider.files.lookup(req.name)
            await asyncio.to_thread(validate_source, item)
            return {"message":"Файл доступен · метаданные совпадают"}
        except Exception:
            return {"message":"Файл изменился или недоступен. Обновите источник."}

    @api.post("/v1/transfers")
    async def transfers():
        return service.status()

    @api.post("/v1/preview")
    async def preview(req: Action):
        try:
            message = service.preview(req)
            ticket = secrets.token_hex(24)
            service.pending = (ticket, req, message)
            return dict(message=message, ticket=ticket)
        except ProviderError as exc:
            return dict(error=str(exc))
        except Exception:
            return dict(error="Проверьте доступность файла и папки.")

    class Confirmed(Strict):
        request: Action
        ticket: str = ""

    @api.post("/v1/manage")
    async def manage(req: Confirmed):
        try:
            if req.request.action not in ("stopImport","pause","cancel"):
                saved, service.pending = service.pending, None
                if saved != (req.ticket, req.request, service.preview(req.request)):
                    return dict(error="Состояние изменилось. Подтвердите действие ещё раз.")
            return service.execute(req.request)
        except ProviderError as exc:
            return dict(error=str(exc))
        except Exception:
            return dict(error="Операция недоступна. Проверьте папку, файл и свободное место.")
