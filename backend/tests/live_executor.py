"""Opt-in local trial. Synthetic counter and speech, separate profile, approved weights only."""
import asyncio
import audioop
import base64
import io
import json
from pathlib import Path
import tempfile
from time import perf_counter
from uuid import uuid4
import wave

from live_llamacpp import (ROOT, FILE, OLD, HASH, digest, Store, Library, Selection,
                           Original, Direct, Manager, Providers, Send, Preferences)
from live_soak import DIGEST, sensors
from memory import Command
from roles import Routing, save_settings
from storage import Policy
from task_lab import Lab, Request, State
from voice import SystemSpeech, Whisper, VoiceManager, Speech


async def run(folder):
    assert digest() == HASH
    print("before temp/free RAM/free GPU/load",sensors(),flush=True)
    store = Store(folder/"test.db", isolated_v3=True)
    library = Library(store)
    await library.register(Selection(paths=[str(FILE)], folder=False))
    store.save_policy(Policy(mode="manual", retention="pressure", residents=1))
    original, direct = Original(), Direct(ROOT, library)
    provider = Providers(original,direct)
    mgr = Manager(store,provider)
    lab = mgr.lab = Lab(mgr,folder)
    try:
        assert any(m["name"]==OLD and m["digest"]==DIGEST for m in await original.models())
        key = (await direct.models())[0]["name"]
        save_settings(store, Routing(mode="multiple", assignments={"chat":OLD, "review":key}))
        project = mgr.memory.execute(Command(action="project",text="trial"))["created"]
        with store.db:
            note = mgr.memory.save(Command(action="save",project=project,kind="task",
                goal="CHECK-481",constraints="LOCAL-731",text="Counter test"))
        chat = str(uuid4())
        cmd = Request(chat=chat,project=project,note=note,action="start")
        task = lab.command(cmd)["key"]
        trial = lab.lookup(cmd)
        lab.command(cmd.model_copy(update=dict(action="approve",key=task,ticket=trial.gate.pending[task][0])))
        await asyncio.wait_for(trial.driver,10)
        assert trial.count == 1
        parent = None
        for role, name in (("chat",OLD), ("review",key), ("chat",OLD)):
            req = Send(chat=chat,project=project,id=str(uuid4()),task=note,role=role,
                parent=parent,preferences=Preferences(model=OLD,context=8192,detail="Кратко"),
                text="Ответь одним словом OK.")
            start = perf_counter()
            response = await mgr.generate(req)
            first = None
            async for line in response.body_iterator:
                e = json.loads(line)
                if e.get("delta") and first is None:
                    first = perf_counter()
                    if parent and name==OLD:
                        lab.command(cmd.model_copy(update=dict(action="cancel",key=task)))
                        assert trial.job.progress.state==State.PARTIAL
                        print("stop during generation ms",round(1000*(perf_counter()-first),2),flush=True)
            assert e["status"]=="done",e.get("error")
            route = e["metrics"]["route"]
            assert route["key"]==name and len(mgr.pool.sessions)<=1
            sent = provider.resolve(name).worker.sent
            assert all(x in sent[-1]["content"] for x in ("CHECK-481","LOCAL-731",'"completed": 1'))
            if parent:
                assert route["parent"]==parent and sent[-2]["content"]==store.history(chat)[-2]["answer"]
            print(role,route["engine"],"TTFT",round(first-start,3),"s",sensors(),flush=True)
            parent=req.id
        assert trial.count==1 and not mgr.jobs and not mgr.pool.auxiliary
        await mgr.pool.close()
        voice = VoiceManager(mgr.pool)
        names = await SystemSpeech().choices()
        name = next(n for n in names if "Irina" in n or "Pavel" in n)
        start = perf_counter()
        response = await voice.execute(Speech(kind="tts",id=uuid4(),engine=SystemSpeech.name,
            text="Останови задачу.",voice=name))
        with wave.open(io.BytesIO(base64.b64decode(response["wav"]))) as w:
            pcm = audioop.ratecv(w.readframes(w.getnframes()),2,1,w.getframerate(),16000,None)[0]
        result = await voice.execute(Speech(kind="stt",id=uuid4(),engine=Whisper.name,
            pcm=base64.b64encode(pcm).decode()))
        print("synthetic voice",result,"seconds",round(perf_counter()-start,3),flush=True)
        assert result["text"].lower().strip(" .!?")=="останови задачу"
        assert not voice.running and not mgr.pool.auxiliary and digest()==HASH
    finally:
        await lab.close()
        await mgr.pool.close()
        await provider.reset()
        store.db.close()


if __name__=="__main__":
    with tempfile.TemporaryDirectory(dir=ROOT/"tests") as tmp:
        asyncio.run(asyncio.wait_for(run(Path(tmp)),180))
