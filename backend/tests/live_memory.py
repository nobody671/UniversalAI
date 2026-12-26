"""Only the two approved builds, isolated chat database and explicit synthetic prompts."""
import asyncio
import json
from pathlib import Path
import tempfile
from uuid import uuid4

from live_llamacpp import (ROOT, FILE, OLD, HASH, digest, Store, Library, Selection,
                           Original, Direct, Manager, Providers, Send, Preferences)
from live_soak import DIGEST, sensors
from memory import Command, Options
from memory_schema import validate
from storage import Policy


async def run(folder):
    assert digest()==HASH
    path = folder/"test.db"
    s = Store(path,isolated_v3=True)
    lib = Library(s)
    await lib.register(Selection(paths=[str(FILE)],folder=False))
    s.save_policy(Policy(mode="manual",retention="release"))
    m = Manager(s,Providers(Original(),Direct(ROOT,lib))).memory
    p,q = [m.execute(Command(action="project",text=t))["created"] for t in ("One","Two")]
    for scope,color in [(p,"BLUE"),(q,"RED")]:
        m.execute(Command(action="save",project=scope,text="Lighthouse color is "+color))
    task = m.execute(Command(action="save",project=p,kind="task",goal="Identify lighthouse color",
                               text="Plan",constraints="One word"))["items"][0]
    m.execute(Command(action="settings",options=Options(mode="auto")))
    s.db.close()
    s = Store(path)
    lib = Library(s)
    original, direct = Original(),Direct(ROOT,lib)
    provider = Providers(original,direct)
    mgr = Manager(s,provider)
    try:
        assert any(row["name"]==OLD and row["digest"]==DIGEST for row in await original.models())
        key = (await direct.models())[0]["name"]
        async def send(name,scope,private=False):
            req = Send(id=str(uuid4()),chat=str(uuid4()),preferences=Preferences(model=name,language="English"),
                       text="What is the lighthouse color? One word." if not private else "Lighthouse test TEMP_4719. Say OK.",
                       project=scope,temporary=private,task=task["id"] if scope==p else None)
            stream = await mgr.generate(req)
            frames = [json.loads(line) async for line in stream.body_iterator]
            last = frames[-1]
            assert last["status"]=="done",last.get("error")
            messages=provider.resolve(name).worker.sent
            payload=messages[-1]["content"]
            if private:
                assert "RED" not in payload and "BLUE" not in payload
                assert not s.history(req.chat)
                mgr.forget_temporary(req)
                return
            row=s.history(req.chat)[0]
            expected = "BLUE" if scope==p else "RED"
            assert expected in payload and ("BLUE" if scope==q else "RED") not in payload
            assert all(value in payload for item in row["used"] for value in item.values())
            assert ("One word" in str(row["used"])) == (scope==p)
            print(last["metrics"]["route"]["engine"],"scope",scope==p,"sent",len(row["used"]),
                  "recall",expected in row["answer"].upper(),"first",last["metrics"]["first"],flush=True)
        for name,scope in [(OLD,p),(key,p),(key,q),(OLD,q)]:
            sensors()
            await send(name,scope)
        await send(key,"",True)
        validate(s.db,3)
        assert not any(b"TEMP_4719" in f.read_bytes() for f in folder.iterdir() if f.is_file())
        assert digest()==HASH
        print("PASS isolated projects, restart, payload, tasks, private mode, integrity")
    finally:
        await mgr.pool.close()
        await provider.reset()
        s.db.close()


if __name__=="__main__":
    with tempfile.TemporaryDirectory(dir=ROOT/"tests") as tmp:
        asyncio.run(run(Path(tmp)))
