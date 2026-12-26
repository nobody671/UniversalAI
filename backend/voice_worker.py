"""Isolate blocking platform calls. Anonymous pipes only."""
import asyncio
import base64
import json
import sys
from types import SimpleNamespace
MIB = 1024**2

class SystemSpeech:
    name = "Windows Speech"


    def choices(self):
        from winrt.windows.media.speechsynthesis import SpeechSynthesizer
        return [v.display_name for v in SpeechSynthesizer.all_voices if v.language.startswith("ru")]

    async def run(self, req):
        from winrt.windows.media.speechsynthesis import SpeechSynthesizer
        from winrt.windows.storage.streams import DataReader
        if not req.text.strip() or req.voice not in self.choices():
            return dict(error="Выберите доступный голос.")
        synth = SpeechSynthesizer()
        try:
            synth.voice = next(v for v in SpeechSynthesizer.all_voices if v.display_name == req.voice)
            stream = await synth.synthesize_text_to_stream_async(req.text)
            try:
                if not 0 < stream.size <= 8 * MIB:
                    raise ValueError()
                reader = DataReader(stream)
                try:
                    data = bytearray(await reader.load_async(stream.size))
                    reader.read_bytes(data)
                    return dict(wav=base64.b64encode(data).decode("ascii"))
                finally:
                    reader.close()
            finally:
                stream.close()
        finally:
            synth.close()



if __name__ == "__main__":
    engine = SystemSpeech()
    request = json.loads(sys.stdin.buffer.read())
    result = asyncio.run(engine.run(SimpleNamespace(**request))) if request else engine.choices()
    sys.stdout.buffer.write(json.dumps(result).encode())
