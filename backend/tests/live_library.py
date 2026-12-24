"""Explicit opt-in only. One pinned release, dedicated test storage, no chat or generation."""
import asyncio
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from catalog import RELEASES
from downloads import Downloads, verify
from library import Library, Selection
from storage import Store

BASE = Path(os.environ["LOCALAPPDATA"])/"UniversalAI"/"tests"/"library-v2"
UID = "q25-small-q4km"
CARD = RELEASES[UID]


async def download():
    BASE.mkdir(exist_ok=True)
    store = Store(BASE/"downloads.db")
    lib = Library(store)
    jobs = Downloads(lib,BASE)
    try:
        if UID in jobs.rows:
            raise RuntimeError("Single test download already attempted")
        t = time.monotonic()
        await jobs.submit(UID)
        row = jobs.rows[UID]
        print(row["state"],row["received"],row["error"],"seconds",round(time.monotonic()-t,2))
        assert row["state"]=="ready"
        assert lib.snapshot()["entries"][0]["sha256"] == CARD["sha256"]
        assert not store.snapshot()["chats"]
    finally:
        await jobs.close()
        store.db.close()


if __name__=="__main__" and sys.argv[1:]==["--download-once"]:
    asyncio.run(download())


async def import_trial():
    from importer import Importer
    from provider import Ollama
    storage = BASE / "isolated-ollama"
    storage.mkdir(parents=True,exist_ok=True)
    file = BASE.parent/"models"/CARD["filename"]
    verify(file,CARD)
    store = Store(BASE/"imports.db")
    lib = Library(store)
    importer = Importer(storage)
    probe = Ollama(storage)
    try:
        result = await lib.register(Selection(paths=[str(file)],folder=False))
        item = result["entries"][0]
        t = time.monotonic()
        await importer.start(item)
        print(importer.progress,round(time.monotonic()-t,2),flush=True)
        assert importer.progress["state"]=="ready"
        models = await probe.models()
        assert len(models)==1 and not models[0]["loaded"]
        await importer.start(item)
        assert "занято" in importer.progress["message"]
        verify(file,CARD)
        assert len((await probe.models()))==1
        print("PASS isolated import, collision, original hash, no generation")
    finally:
        await importer.close()
        await probe.reset()
        store.db.close()


if __name__=="__main__" and sys.argv[1:]==["--import"]:
    asyncio.run(import_trial())
