"""Synthetic speech only, no audio files or recording devices."""
import asyncio
import audioop
import base64
import io
import re
import statistics
import sys
import time
import wave
from pathlib import Path
from uuid import uuid4

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voice import Speech, Whisper, SystemSpeech

phrases = [
    "Сегодня утром я прочитал интересную книгу",
    "Напомни мне завтра купить молоко и хлеб",
    "Расскажи как устроена солнечная система",
    "Сколько времени занимает поездка на поезде",
    "Давай продолжим обсуждение нашего проекта",
    "Открой настройки и проверь доступную память",
    "Привет как у тебя сегодня дела",
    "Почему зимой на улице так холодно",
    "Помоги составить план работы на неделю",
    "Можешь объяснить это простыми словами",
    "Встреча назначена на пятницу после обеда",
    "Как изменить размер окна приложения",
    "Подготовь краткое описание этой задачи",
    "Какие модели доступны на моём компьютере",
    "Проверь пожалуйста подключение к сети",
    "Москва столица России",
    "У меня есть двадцать три вопроса",
    "Выбери другую модель для программирования",
    "Можно ли сохранить историю разговора",
    "В Санкт Петербурге сегодня идёт дождь",
    "Что такое оперативная память",
    "Напиши пример на языке Пайтон",
    "Мне нужна помощь с переводом текста",
    "Сколько будет восемь плюс девять",
    "Найди ошибку в этом предложении",
    "Мы закончили первый этап разработки",
    "Как работает искусственный интеллект",
    "Придумай название для нового проекта",
    "Что ты знаешь о городе Екатеринбурге",
    "Объясни разницу между звуком и светом",
]


def distance(a, b):
    row = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        prev, row = row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(row[-1]+1, prev[j]+1, prev[j-1]+(x != y)))
    return row[-1]


async def main(count):
    stt, tts = Whisper(), SystemSpeech()
    names = await tts.choices()
    print(names, flush=True)
    proc = psutil.Process()
    peak = 0
    async def watch():
        nonlocal peak
        while True:
            try:
                peak = max(peak, sum(p.memory_info().rss for p in proc.children(recursive=True)))
            except psutil.Error:
                pass
            await asyncio.sleep(.05)
    monitor = asyncio.create_task(watch())
    times, speech, words, errors = [], [], 0, 0
    for i in range(count):
        text = phrases[i % len(phrases)]
        start = time.perf_counter()
        response = await tts.run(Speech(kind="tts", id=uuid4(), engine=tts.name,
                                        text=text, voice=names[(i+i//30) % len(names)]))
        speech.append(time.perf_counter()-start)
        with wave.open(io.BytesIO(base64.b64decode(response["wav"]))) as w:
            assert w.getnchannels() == 1 and w.getsampwidth() == 2
            pcm = audioop.ratecv(w.readframes(w.getnframes()), 2, 1, w.getframerate(), 16000, None)[0]
        start = time.perf_counter()
        result = await asyncio.wait_for(stt.run(Speech(kind="stt", id=uuid4(), engine=stt.name,
                                            pcm=base64.b64encode(pcm).decode())), 45)
        times.append(time.perf_counter()-start)
        def tokens(t):
            return re.findall(r"\w+", t.lower().replace("ё", "е"))
        words += len(tokens(text))
        errors += distance(tokens(text), tokens(result.get("text", "")))
        if not i or (i+1) % 10 == 0:
            print(i+1, result, "WER", errors/words, "seconds STT/TTS median", statistics.median(times),
                  statistics.median(speech), "max", max(times), max(speech), "peak child MiB",
                  peak/2**20, "parent MiB", proc.memory_info().rss/2**20, flush=True)
    monitor.cancel()
    assert errors / words < .15


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1])))
