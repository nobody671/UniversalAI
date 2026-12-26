"""Best-effort hardware telemetry. Never pool memory from different devices."""
import asyncio
import os
from pathlib import Path
import subprocess
import time

import psutil
from windows_job import Job


_retry_after = 0.0


def gpu_snapshot():
    # subprocess.run() drains pipes after timeout, which can block on a stalled driver.
    global _retry_after
    if time.monotonic() < _retry_after:
        return b""
    # Do not pile up further requests across app restarts during a driver stall.
    if sum(p.info["name"] == "nvidia-smi.exe" for p in psutil.process_iter(["name"])) >= 2:
        _retry_after = time.monotonic() + 10
        return b""
    exe = Path(os.environ["SystemRoot"]) / "System32/nvidia-smi.exe"
    child = subprocess.Popen([str(exe), "--query-gpu=memory.free,memory.total,utilization.gpu",
                              "--format=csv,noheader,nounits"], stdout=subprocess.PIPE,
                             stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    job = None
    try:
        job = Job(child)
        if child.wait(timeout=2):
            return b""
        return child.stdout.read(8192)
    except subprocess.TimeoutExpired:
        _retry_after = time.monotonic() + 60
        return b""
    finally:
        if job:
            job.close()
        elif child.poll() is None:
            child.kill()
        child.stdout.close()


def resources():
    measured = time.monotonic()
    ram = psutil.virtual_memory()
    data = dict(ram=ram.available, total=ram.total, gpu=None, cpu=psutil.cpu_percent(), devices=[])
    try:
        for line in gpu_snapshot().splitlines():
            free, total, load = map(int, line.split(b","))
            if not (0 <= free <= total and total and 0 <= load <= 100):
                raise ValueError()
            data["devices"].append(dict(gpu=free * 2**20, gpuTotal=total * 2**20, load=load))
        if len(data["devices"]) == 1:
            data.update(data["devices"][0])
    except (OSError, KeyError, AttributeError, IndexError, ValueError, subprocess.SubprocessError):
        pass
    data.update(measured=measured, confidence="single" if data["gpu"] is not None else "unknown")
    return data


class Monitor:
    def __init__(self, probe=resources):
        self.probe = probe
        self.pending = None
        self.last = None

    async def sample(self, fresh=False):
        if not fresh and self.last and time.monotonic() - self.last["measured"] < .75:
            return self.last
        if not self.pending or self.pending.done():
            self.pending = asyncio.create_task(asyncio.to_thread(self.probe))
        self.last = await asyncio.shield(self.pending)
        return self.last
