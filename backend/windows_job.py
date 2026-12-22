"""Keep a private inference server and its runners tied to the Python process."""
import ctypes as c
from ctypes import wintypes as w


class Job:
    def __init__(self, process):
        kernel = c.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = w.HANDLE
        self.handle = w.HANDLE(kernel.CreateJobObjectW(None, None))
        self.close_handle = kernel.CloseHandle
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, Windows x64.
        limits = c.create_string_buffer(144)
        w.DWORD.from_buffer(limits, 16).value = 0x2000  # KILL_ON_JOB_CLOSE
        if not (self.handle and kernel.SetInformationJobObject(self.handle, 9, limits, 144)
                and kernel.AssignProcessToJobObject(self.handle, w.HANDLE(process._handle))):
            error = c.WinError(c.get_last_error())
            self.close()
            raise error

    def close(self):
        if self.handle:
            self.close_handle(self.handle)
            self.handle = None

