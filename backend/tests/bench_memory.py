"""Synthetic index only, never opens a user profile."""
import sys
import statistics
import tempfile
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from storage import Store
from memory import Memory, Command


def run(folder):
    dbpath = folder/"benchmark.db"
    s = Store(dbpath,isolated_v3=True)
    m = Memory(s)
    project = m.execute(Command(action="project",text="Тест"))["created"]
    targets = {"Куда отправится экспедиция?":"Экспедиция планирует посетить Байкал",
               "Напомни, как называется корабль":"Корабль называется Меридиан",
               "Что выбрать для отчёта?":"Формат отчёта PDF",
               "Какой напиток я люблю?":"Я предпочитаю чай",
               "Какого цвета маяк?":"Маяк зелёный"}
    for answer in targets.values():
        m.execute(Command(action="save",project=project,text=answer))
    before = len(targets)
    try:
        for size in (1000,10000,100000):
            with s.db:
                s.db.executemany("""INSERT INTO notes(id,project,kind,text,goal,constraints,next_step,
                    origin,status,slot,created,updated) VALUES(?,?,'fact',?,'','','','manual','active','',?,?)""",
                    ((str(uuid4()),project,"Локальная заметка объект"+str(i),str(i),str(i))
                     for i in range(before,size)))
            before = size
            times = []
            for i in range(50):
                start = time.perf_counter()
                hits = m.search.find(project,"объект"+str(size-i-1),12)
                times.append((time.perf_counter()-start)*1000)
                assert hits
            correct = sum(any(r["text"]==text for r in m.search.find(project,q,5)) for q,text in targets.items())
            t=time.perf_counter()
            m.search.find(project,"локальная",12)
            print(size,"p50/p95 ms",round(statistics.median(times),2),round(sorted(times)[47],2),
                  "broad ms",round((time.perf_counter()-t)*1000,2),"top5",correct,"/5",
                  "MiB",round(dbpath.stat().st_size/2**20,2),flush=True)
    finally:
        s.db.close()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
