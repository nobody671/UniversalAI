"""Explicit, hash-pinned installation. Never called by the app."""
from pathlib import Path
import hashlib
import io
import zipfile
import httpx

ROOT = Path(__file__).resolve().parents[1] / ".tools/voice"
MODEL = "ggml-small-q5_1.bin"
DIGEST = "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb"
ARCHIVE = "ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b"


def fetch(url, size, digest):
    for _ in range(6):
        host = httpx.URL(url).host
        if not url.startswith("https://") or not (host in {
            "github.com", "release-assets.githubusercontent.com", "huggingface.co"
        } or host.endswith(".hf.co")):
            raise ValueError("Unexpected download location")
        with httpx.stream("GET", url, timeout=60, trust_env=False) as response:
            if response.is_redirect:
                url = str(response.next_request.url)
                continue
            if response.status_code != 200:
                raise ValueError(response.status_code)
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > size:
                    raise ValueError("Unexpected size")
            if len(data) == size and hashlib.sha256(data).hexdigest() == digest:
                return data
            raise ValueError("Integrity check failed")
    raise ValueError("Too many redirects")


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    if not (ROOT / "whisper-cli.exe").exists():
        data = fetch("https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip",
                     9168428, ARCHIVE)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                file = Path(name).name
                if file == "whisper-cli.exe" or file.endswith(".dll"):
                    with (ROOT / file).open("xb") as target:
                        target.write(archive.read(name))
                    print(file)
    if not (ROOT / MODEL).exists():
        data = fetch("https://huggingface.co/ggerganov/whisper.cpp/resolve/"
                     "5359861c739e955e79d9a303bcbc70fb988958b1/" + MODEL, 190085487, DIGEST)
        with (ROOT / MODEL).open("xb") as target:
            target.write(data)
    print("Model OK:", hashlib.sha256((ROOT / MODEL).read_bytes()).hexdigest() == DIGEST)
