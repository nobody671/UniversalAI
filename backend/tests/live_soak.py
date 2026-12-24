"""Explicit supervised GPU trial. No downloads or production database."""
import asyncio
import csv
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import psutil
from live_llamacpp import (ROOT, FILE, OLD, HASH, digest, Store, Library, Selection,
                           Original, Direct, Manager, Providers, Send, Preferences)
from roles import Routing, save_settings
from storage import Policy
from windows_job import Job

M = 2**20
now = time.monotonic
BASE = ROOT / "tests" / "multimodel"
DIGEST = "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def sensors():
    output = subprocess.check_output(["nvidia-smi", "--query-gpu=temperature.gpu,memory.free,utilization.gpu",
                                      "--format=csv,noheader,nounits"], timeout=4, text=True)
    temp, free, load = map(float, output.strip().split(","))
    ram = psutil.virtual_memory().available // M
    require(0 < temp < 80 and ram >= 4096 and free >= 1024, (temp, ram, free))
    return temp, ram, free, load


def sample(root):
    rss = handles = count = private = 0
    for p in [root, *root.children(recursive=True)]:
        try:
            rss += p.memory_info().rss
            if p.name().lower()=="python.exe":
                private += p.memory_info().private
            handles += p.num_handles()
            count += 1
            for sock in p.net_connections(kind="inet"):
                if sock.raddr:
                    require(ipaddress.ip_address(sock.raddr.ip).is_loopback, "nonlocal socket")
        except psutil.NoSuchProcess:
            continue
    return (rss//M, handles, count), private//M


async def exercise(folder, seconds):
    require(digest() == HASH, "GGUF")
    db = Store(folder/"trial.db")
    lib = Library(db)
    await lib.register(Selection(paths=[str(FILE)], folder=False))
    primary, direct = Original(), Direct(ROOT, lib)
    providers = Providers(primary, direct)
    db.save_policy(Policy(mode="manual", retention="pressure", residents=2, parallel=2))
    mgr = Manager(db, providers)
    beat = folder/"heartbeat"
    watch = asyncio.create_task(mgr.pool.watch())
    try:
        require(any(m["name"] == OLD and m["digest"] == DIGEST for m in await primary.models()), "digest")
        key = (await direct.models())[0]["name"]
        save_settings(db, Routing(mode="multiple", assignments={"chat":OLD, "coding":OLD, "review":key}))
        started = now()
        pref = Preferences(model=OLD, language="English")
        n = 0
        with (folder/"turns.jsonl").open("x", encoding="utf8") as log:
            async def send(role, prompt, stop=False):
                req = Send(id=str(uuid4()), chat=str(uuid4()), text=prompt, role=role, preferences=pref)
                start = now()
                first = cancel = None
                stream = await mgr.generate(req)
                async for line in stream.body_iterator:
                    e = json.loads(line)
                    if e.get("delta") and first is None:
                        first = now()
                        if stop:
                            cancel = now()
                            mgr.interrupt(req.id)
                require(e["status"] == ("cancelled" if stop else "done") and first, e.get("error") or e["status"])
                require(db.history(req.chat)[0]["status"] == e["status"], "history")
                route = e["metrics"]["route"]
                require(route["role"] == role and route["key"] == (key if role=="review" else OLD), "route")
                print(json.dumps(dict(cycle=n,role=role,first=round(first-start,3),status=e["status"],
                                      elapsed=round(now()-start,3),cancel=round(now()-cancel,3) if cancel else None)),
                      file=log, flush=True)
                beat.touch()

            while now()-started < seconds:
                n += 1
                begin = now()
                async with asyncio.timeout(65):
                    await send("chat", "Name a planet in one word.")
                    await asyncio.gather(send("review","Review 2+2=4. Reply OK or incorrect."),
                                         send("coding","Write Python double(x) in a single line."))
                    if n % 3 == 0:
                        await send("review" if n%2 else "chat", "List 1000 cities, one per line.", True)
                    if n % 5 == 0:
                        await send("chat","List 25 short facts about oceans, one per line.")
                require(not mgr.jobs and not mgr.scheduler.waiting, "pending tasks")
                beat.touch()
                if n%10 == 0 or n == 1:
                    print("cycle", n, round(now()-started), "s", flush=True)
                await asyncio.sleep(max(0,min(30-(now()-begin),seconds-(now()-started))))
        require(db.db.execute("PRAGMA integrity_check").fetchone()[0]=="ok" and digest()==HASH,"integrity")
    finally:
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        await mgr.pool.close()
        await providers.reset()
        db.db.close()


def run(seconds):
    print("baseline", sensors(),flush=True)
    folder = BASE / uuid4().hex
    folder.mkdir(parents=True)
    print("trial",folder.name,flush=True)
    beat = folder/"heartbeat"
    beat.touch()
    start = now()
    proc = subprocess.Popen([sys.executable,"-B","-X","utf8",__file__,"worker",folder.name,str(seconds)])
    job = None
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
                require(high<6 and time.time()-beat.stat().st_mtime < 80 and now()-start<seconds+120, "watchdog")
                data = sensors()
                if proc.poll() is not None:
                    break
                try:
                    snapshot, private = sample(root)
                except psutil.NoSuchProcess:
                    break
                require(snapshot[0]<6144 and snapshot[2]<20 and private<1024, "process limits")
                writer.writerow((round(now()-start,2),*data,*snapshot,cpu,private))
                out.flush()
                time.sleep(3)
        require(proc.wait(timeout=8)==0,"worker failed")
        print("PASS",round(now()-start,2),flush=True)
    finally:
        if job:
            job.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


if __name__=="__main__":
    if sys.argv[1:] in (["pilot"],["hour"]):
        run(30 if sys.argv[1]=="pilot" else 3600)
    elif len(sys.argv)==4 and sys.argv[1]=="worker" and len(sys.argv[2])==32 and sys.argv[2].isalnum():
        asyncio.run(exercise(BASE/sys.argv[2],int(sys.argv[3])))
    else:
        sys.exit("pilot | hour")
