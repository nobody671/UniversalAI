"""Best-effort hardware telemetry. Never pool memory from different devices."""
import asyncio
import os
from pathlib import Path
import subprocess
import time

import psutil


def resources():
    measured = time.monotonic()
    ram = psutil.virtual_memory()
    data = dict(ram=ram.available, total=ram.total, gpu=None, cpu=psutil.cpu_percent(), devices=[])
    try:
        exe = Path(os.environ["SystemRoot"]) / "System32/nvidia-smi.exe"
        result = subprocess.run([str(exe), "--query-gpu=memory.free,memory.total,utilization.gpu",
                                 "--format=csv,noheader,nounits"], capture_output=True,
                                timeout=2, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        for line in result.stdout.splitlines():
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
