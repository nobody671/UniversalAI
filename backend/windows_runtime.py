"""Windows-only process and handle boundaries for a private server."""
import asyncio
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager, ExitStack
from pathlib import Path
import secrets
import subprocess

import psutil

from providers import ProviderError
from windows_job import Job

kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.CreateNamedPipeW.restype = kernel.CreateFileW.restype = w.HANDLE
INVALID = w.HANDLE(-1).value


@contextmanager
def lock_source(path: Path, folder=False):
    # Deny rename of each parent and writes/deletion of the selected file while in use.
    with ExitStack() as stack:
        for directory in [*reversed(path.parents), path]:
            if directory == Path(path.anchor):
                continue
            file = directory == path and not folder
            handle = kernel.CreateFileW(str(directory), 0x80000000 if file else 0,
                                        1 if file else 3, None, 3, 0x02200000, None)
            if handle == INVALID:
                raise ProviderError("Не удалось защитить путь от изменений. Закройте редакторы файла.")
            stack.callback(kernel.CloseHandle, w.HANDLE(handle))
            if directory.lstat().st_file_attributes & 1024:
                raise ProviderError("Ссылки и перенаправления пути запрещены.")
        yield


class SecretPipe:
    """Single local byte pipe. Send only to the exact child that opened it."""
    def __init__(self):
        self.name = r"\\.\pipe\universalai-" + secrets.token_hex(24)
        handle = kernel.CreateNamedPipeW(self.name, 2 | 0x80000, 1 | 8, 1, 4096, 0, 0, None)
        if handle == INVALID:
            raise ProviderError("Защищённый канал недоступен.")
        self.handle = w.HANDLE(handle)

    async def deliver(self, process, key):
        pid, written = w.ULONG(), w.DWORD()
        async with asyncio.timeout(12):
            while process.poll() is None:
                if kernel.GetNamedPipeClientProcessId(self.handle, c.byref(pid)) and pid.value:
                    if pid.value != process.pid:
                        raise ProviderError("Неизвестный получатель ключа.")
                    data = (key + "\n").encode("ascii")
                    if kernel.WriteFile(self.handle, data, len(data), c.byref(written), None) and written.value == len(data):
                        return
                    break
                await asyncio.sleep(.01)
        raise ProviderError("Не удалось передать ключ серверу. Проверьте комплект библиотек.")

    def close(self):
        if self.handle:
            kernel.CloseHandle(self.handle)
            self.handle = None


def start_owned(args, cwd, env, capture=True):
    proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE if capture else subprocess.DEVNULL, stderr=subprocess.STDOUT,
                            creationflags=subprocess.CREATE_NO_WINDOW | 4)  # CREATE_SUSPENDED
    job = None
    try:
        job = Job(proc)
        psutil.Process(proc.pid).resume()
        return proc, job
    except BaseException:
        if job:
            job.close()
        proc.kill()
        proc.wait(timeout=3)
        if proc.stdout:
            proc.stdout.close()
        raise
