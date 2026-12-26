"""Windows v1: only existing local objects. Never follow a reparse point."""
from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import re
import unicodedata

from windows_runtime import kernel, INVALID


class Info(c.Structure):
    _fields_ = [("attrs", w.DWORD), ("created", w.FILETIME), ("access", w.FILETIME),
                ("modified", w.FILETIME), ("volume", w.DWORD), ("high", w.DWORD),
                ("low", w.DWORD), ("links", w.DWORD), ("index_hi", w.DWORD), ("index", w.DWORD)]


def parts(relative):
    if not relative:
        return ()
    result = relative.replace("/", "\\").split("\\")
    for item in result:
        if (not item or item.endswith((" ", ".")) or item.startswith(" ")
                or any(ch in '<>:"|?*~' or unicodedata.category(ch).startswith("C") for ch in item)
                or re.fullmatch(r"(?i)(con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])",
                                item.split(".")[0].rstrip())):
            raise ValueError("Недопустимый компонент пути")
    return tuple(result)


@contextmanager
def locked(root: str, relative: str, kind: str):
    if not re.match(r"^[A-Z]:\\", root) or len(root)<=3 or "/" in root:
        raise ValueError("Выберите локальный объект")
    chain = parts(root[3:]) + parts(relative)
    path = Path(root[:3])
    if kernel.GetDriveTypeW(str(path)) != 3:
        raise ValueError("Требуется локальный диск")
    ids = []
    with ExitStack() as stack:
        for i, item in enumerate(chain):
            path /= item
            file = i == len(chain)-1 and kind != "directory"
            handle = kernel.CreateFileW(str(path), 0x80, 1 if file else 3, None, 3, 0x02200000, None)
            if handle == INVALID:
                raise ValueError("Объект отсутствует или занят")
            handle = w.HANDLE(handle)
            stack.callback(kernel.CloseHandle, handle)
            info = Info()
            buf = c.create_unicode_buffer(32768)
            if (not kernel.GetFileInformationByHandle(handle, c.byref(info))
                    or info.attrs & 1024 or bool(info.attrs & 16) == file
                    or not info.volume or not (info.index_hi or info.index)
                    or (file and info.links != 1)
                    or not kernel.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
                    or buf.value != "\\\\?\\" + str(path)):
                raise ValueError("Ссылка, неоднозначное имя или неподходящий тип объекта")
            ids.append((info.volume, info.index_hi, info.index,
                        info.created.dwHighDateTime, info.created.dwLowDateTime))
        state = (info.modified.dwHighDateTime, info.modified.dwLowDateTime, info.high, info.low)
        yield str(path), tuple(ids), state, handle
