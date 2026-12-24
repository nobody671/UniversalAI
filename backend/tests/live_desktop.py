"""Run Electron smoke scenarios inside an owned, monitored Windows job."""
import csv
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import psutil
from live_soak import BASE, sample, sensors, require, Job, now

if __name__ == "__main__":
    modes = {"endurance":["endurance"],"first":["fresh","resumeUI","breakUI","recoverUI"]}
    key = sys.argv[1]
    desktop = Path(__file__).resolve().parents[2]/"apps"/"desktop"
    folder = BASE / uuid4().hex
    folder.mkdir(parents=True)
    print("monitor",folder.name,sensors(),flush=True)
    started = now()
    proc = subprocess.Popen(["node","tests/smoke.cjs",*modes[key]], cwd=desktop)
    job = None
    samples = 0
    try:
        job = Job(proc)
        root = psutil.Process(proc.pid)
        high = 0
        with (folder/"stats.csv").open("x",newline="") as out:
            writer = csv.writer(out)
            writer.writerow("seconds temp ramFree gpuFree gpuLoad rss handles processes cpu private".split())
            while proc.poll() is None:
                cpu = psutil.cpu_percent()
                high = high+1 if cpu>85 else 0
                require(high<6 and now()-started < (2800 if key=="endurance" else 360),"watchdog")
                data = sensors()
                if proc.poll() is not None:
                    break
                try:
                    snap, private = sample(root)
                except psutil.NoSuchProcess:
                    break
                require(snap[0]<6144 and snap[2]<35, "desktop limits")
                writer.writerow((round(now()-started,2),*data,*snap,cpu,private))
                out.flush()
                samples+=1
                time.sleep(3 if key=="endurance" else .4)
        require(proc.wait(timeout=10)==0,"desktop failed")
        print("PASS samples",samples,flush=True)
    finally:
        if job:
            job.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
