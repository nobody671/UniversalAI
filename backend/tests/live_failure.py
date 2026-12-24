"""Opt-in real faults limited to private workers on the two agreed models."""
import asyncio
import json
import sys
from pathlib import Path
import tempfile
import time
from uuid import uuid4

import psutil
from live_llamacpp import (ROOT, FILE, OLD, HASH, digest, Store, Library, Selection,
                           Original, Direct, Manager, Providers, Send, Preferences)
from live_soak import BASE, DIGEST, sensors, require, sample
from storage import Policy
from roles import Routing, save_settings, settings


async def run(folder):
    require(digest()==HASH,"input hash")
    store = Store(folder/"fault.db")
    lib = Library(store)
    await lib.register(Selection(paths=[str(FILE)],folder=False))
    primary, direct = Original(), Direct(ROOT, lib)
    source = Providers(primary,direct)
    mgr = Manager(store,source)
    history = {}
    seen = set()
    try:
        require(any(m["digest"]==DIGEST and m["name"]==OLD for m in await primary.models()),"build")
        key = (await direct.models())[0]["name"]
        config = Routing(mode="multiple",assignments={"chat":OLD, "coding":OLD, "review":key})
        save_settings(store,config)
        prefs = Preferences(model=OLD, name="Trial")
        store.save(prefs)
        async def send(role, text, action=None, streaming=None):
            req = Send(id=str(uuid4()), chat=str(uuid4()), preferences=prefs, text=text,role=role)
            stream = await mgr.generate(req)
            first = None
            answer = ""
            stopped = None
            async for line in stream.body_iterator:
                e = json.loads(line)
                if action=="cancel" and e.get("status")=="queued" and not stopped:
                    stopped = time.monotonic()
                    mgr.interrupt(req.id)
                if e.get("delta"):
                    first = first or time.monotonic()
                    answer += e["delta"]
                    if streaming:
                        streaming.set()
                    if action=="fault" and len(answer)>12 and not stopped:
                        victim = source.resolve(OLD if role=="chat" else key).worker.process
                        require(victim.poll() is None and len(mgr.pool.sessions)==2,"private workers")
                        require(all(s.task for s in mgr.pool.sessions.values()),"peer not active")
                        stopped = time.monotonic()
                        victim.kill()
            expected = {"cancel":"cancelled","fault":"error"}.get(action,"done")
            require(e["status"]==expected,(role,action,e["status"],e.get("error")))
            if action=="cancel":
                require(stopped and not first and not store.history(req.chat),"queued work executed")
            else:
                history[req.chat] = store.history(req.chat)
                require(history[req.chat][0]["answer"]==answer and answer,"persistent answer")
            print(role,action or "complete",expected,round(time.monotonic()-stopped,3) if stopped else "",flush=True)
            return first,stopped,time.monotonic()

        for ram,gpu in [(0.25,0),(0,0.25),(.25,.25)]:
            mgr.pool.policy = Policy(mode="manual",parallel=0,residents=0,ram=ram,gpu=gpu)
            await send("review","Reply OK.","cancel")
            require(not mgr.pool.sessions and not mgr.jobs and not mgr.scheduler.waiting,"budget bypass")
        mgr.pool.policy=Policy(mode="manual",parallel=2,residents=2,retention="pressure")
        for role in ["chat","review"]:
            await send(role,"Reply in one word.")
        for victim,peer in [("review","chat"),("chat","review")]:
            # Start the surviving generation first, then interrupt the other private process.
            ready = asyncio.Event()
            async with asyncio.TaskGroup() as group:
                ongoing=group.create_task(send(peer,"Write a numbered list of 120 facts about oceans, one per line.", streaming=ready))
                await asyncio.wait_for(ready.wait(),15)
                _,stopped,_=await send(victim,"Count from 1 to 1000.","fault")
            first,_,end=ongoing.result()
            require(first<stopped<end,"no overlap")
            require(len(mgr.pool.sessions)==1 and not mgr.jobs,"session isolation")
            await send(victim,"Reply OK.")
            print("PASS peer survived and victim restarted", victim,flush=True)
        mgr.pool.policy=Policy(mode="manual",residents=1)
        await mgr.pool.maintain()
        require(len(mgr.pool.sessions)==1,"lowering limit")
        await send("coding","Write Python double(x) in one line.")
        require(len(mgr.pool.sessions)==1,"limit not respected")
    finally:
        seen.update(p for p in psutil.Process().children(recursive=True) if p.name()!="nvidia-smi.exe")
        await mgr.pool.close()
        await source.reset()
        store.db.close()
    store = Store(folder/"fault.db")
    try:
        require(store.db.execute("PRAGMA integrity_check").fetchone()[0]=="ok","integrity")
        require(settings(store)==config and store.snapshot()["preferences"]==prefs,"profile")
        require(all(store.history(chat)==rows for chat,rows in history.items()),"history")
        require(digest()==HASH,"GGUF changed")
        await asyncio.sleep(.5)
        require(not any(p.is_running() for p in seen),"leftover")
        print("PASS history",len(history),"roles, settings, integrity, hash, cleanup")
    finally:
        store.db.close()


async def main():
    BASE.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        async with asyncio.timeout(180):
            trial=asyncio.create_task(run(Path(folder)))
            try:
                while not trial.done():
                    await asyncio.to_thread(sensors)
                    await asyncio.to_thread(sample,psutil.Process())
                    await asyncio.wait([trial],timeout=.8)
                await trial
            finally:
                trial.cancel()
                await asyncio.gather(trial,return_exceptions=True)


if __name__=="__main__":
    # This hook belongs only to the standalone test interpreter.
    attempts = []
    def local_only(event, args):
        if event not in ("socket.connect", "socket.getaddrinfo","socket.sendto"):
            return
        target = args[0] if event=="socket.getaddrinfo" else args[1][0]
        if target not in ("127.0.0.1","::1",b"127.0.0.1",b"::1",None):
            attempts.append(event)
            raise PermissionError("non-local network disabled")
    sys.addaudithook(local_only)
    asyncio.run(main())
    require(not attempts,"external network attempt")
    print("PASS no external Python socket attempts")
