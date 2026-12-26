"""Short lived, independent STT/TTS jobs. No audio paths, history or logging."""
import asyncio
import json
import sys
from pathlib import Path
import base64
import hashlib
import io
import subprocess
import wave
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from budget import Cost, MIB
from setup_voice import ROOT, MODEL, DIGEST
from windows_job import Job


class Speech(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    kind: Literal["stt", "tts"]
    engine: str = Field(max_length=64)
    voice: str = Field(default="", max_length=512)
    language: Literal["ru", "en", "auto"] = "ru"
    text: str = Field(default="", max_length=320)
    pcm: str = Field(default="", max_length=1280000)


class Whisper:
    name = "Whisper.cpp · Small Q5_1"
    cost = Cost(1024 * MIB)

    async def choices(self):
        return [MODEL] if (ROOT / MODEL).is_file() and (ROOT / "whisper-cli.exe").is_file() else []

    async def run(self, req):
        pcm = base64.b64decode(req.pcm, validate=True)
        if not 6400 <= len(pcm) <= 960000 or len(pcm) % 2:
            return dict(error="Удерживайте микрофон от 0,2 до 30 секунд.")
        if max(map(abs, memoryview(pcm).cast("h"))) < 100:
            return dict(error="Тишина. Проверьте микрофон.")
        def valid():
            with (ROOT / MODEL).open("rb") as file:
                return hashlib.file_digest(file, "sha256").hexdigest() == DIGEST
        if not await asyncio.to_thread(valid):
            return dict(error="Проверка модели речи не пройдена.")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", ""))
            wav.writeframes(pcm)
        out = await pipe([str(ROOT / "whisper-cli.exe"), "-m", MODEL, "-l", req.language,
                          "-ng", "-t", "6", "-nt", "-np", "-otxt", "-of", "-",
                          "-ac", "768" if len(pcm) <= 320000 else "0", "-f", "-"], buf.getvalue(), ROOT)
        text = out.decode("utf8").strip()
        return dict(text=text) if text else dict(error="Речь не распознана.")


async def pipe(args, data, cwd):
    proc = subprocess.Popen(args, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    job = None
    try:
        job = Job(proc)
        out, _ = await asyncio.to_thread(proc.communicate, data)
        if proc.returncode:
            raise RuntimeError()
        return out
    finally:
        if proc.poll() is None:
            proc.kill()
            await asyncio.to_thread(proc.wait, 2)
        if job:
            job.close()


class SystemSpeech:
    name = "Windows Speech"
    cost = Cost(192 * MIB)

    async def request(self, data):
        folder = Path(__file__).resolve().parent
        out = await asyncio.wait_for(pipe([sys.executable, "-I", "-B", "voice_worker.py"],
                                           json.dumps(data).encode(), folder), 10)
        return json.loads(out)

    def choices(self):
        return self.request({})

    async def run(self, req):
        return await self.request(dict(text=req.text, voice=req.voice))


class VoiceManager:
    def __init__(self, pool, engines=None):
        self.pool = pool
        self.engines = engines or {"stt": [Whisper()], "tts": [SystemSpeech()]}
        self.running = {}
        self.discovery = asyncio.Lock()

    async def options(self):
        result = {}
        for kind, engines in self.engines.items():
            result[kind] = {}
            for engine in engines:
                try:
                    result[kind][engine.name] = await engine.choices()
                except Exception:
                    result[kind][engine.name] = []
        return result

    async def execute(self, req):
        engine = next((e for e in self.engines[req.kind] if e.name == req.engine), None)
        if not engine or req.kind in self.running or (req.kind == "tts" and req.pcm):
            return dict(error="Движок занят или недоступен.")
        key = str(req.id)
        if key in (s[0] for s in self.running.values()):
            return dict(error="Повтор запроса.")
        async def work():
            reason = await self.pool.reserve_auxiliary(key, engine.cost)
            if reason:
                return dict(error=reason + ". Освободите память или используйте текст.")
            return await engine.run(req)
        task = asyncio.create_task(work())
        self.running[req.kind] = key, task
        try:
            return await asyncio.wait_for(task, 45)
        except asyncio.CancelledError:
            return dict(error="Остановлено.")
        except Exception:
            return dict(error="Ошибка голосового движка. Проверьте установку и выбор модели.")
        finally:
            self.pool.auxiliary.pop(key, None)
            self.running.pop(req.kind, None)

    def stop(self, key):
        for uid, task in self.running.values():
            if uid == key:
                task.cancel()
                return True
        return False


def mount_voice(api, pool):
    manager = VoiceManager(pool)

    @api.post("/v1/voices")
    async def options():
        if manager.discovery.locked():
            return {"stt": {}, "tts": {}}
        async with manager.discovery:
            return await manager.options()

    @api.post("/v1/speech")
    async def speech(req: Speech):
        return await manager.execute(req)

    class Stop(BaseModel):
        id: UUID

    @api.post("/v1/stopSpeech")
    async def stop(req: Stop):
        return manager.stop(str(req.id))
