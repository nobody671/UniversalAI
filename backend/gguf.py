"""Bounded GGUF metadata reader. No mappings, tensor data, templates or inference."""
import os
import struct
from pathlib import Path
from threading import Event

SCALARS = "BbHhIif?xxQqd"
QUANTS = {0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0", 8: "Q5_0",
          9: "Q5_1", 10: "Q2_K", 11: "Q3_K_S", 12: "Q3_K_M", 13: "Q3_K_L",
          14: "Q4_K_S", 15: "Q4_K_M", 16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K",
          32: "BF16"}
FIELDS = {"general.name", "general.architecture", "general.type", "general.file_type",
          "general.license", "general.size_label", "split.no", "split.count",
          "clip.projector_type", "clip.vision.projector_type", "clip.has_vision_encoder",
          "general.alignment", "split.tensors.count"}
DIMENSIONS = ("block_count", "embedding_length", "attention.head_count",
              "attention.head_count_kv", "attention.key_length", "attention.value_length")


def dimensions(meta, arch):
    return {key: meta.get(f"{arch}.{key}") for key in DIMENSIONS}


class Cancelled(Exception):
    pass


class InvalidGGUF(ValueError):
    pass


def inspect_header(path: Path, stop: Event) -> dict:
    with path.open("rb") as f:
        stat = os.fstat(f.fileno())
        limit = min(stat.st_size, 128 * 1024**2)

        def require(condition, reason="Повреждены метаданные или структура GGUF либо превышен лимит чтения."):
            if not condition:
                raise InvalidGGUF(reason)

        def number(fmt):
            size = struct.calcsize("<" + fmt)
            require(f.tell() + size <= limit)
            raw = f.read(size)
            require(len(raw) == size)
            return struct.unpack("<" + fmt, raw)[0]

        def string(maximum=0):
            size = number("Q")
            require(f.tell() + size <= limit)
            if maximum and size <= maximum:
                return f.read(size).decode("utf-8")
            f.seek(size, 1)
            return None

        def value(kind, keep):
            if kind == 8:
                return string(512 if keep else 0)
            if kind == 9:
                item, count = number("I"), number("Q")
                require(count <= 2_000_000 and item < len(SCALARS) and item != 9)
                if item == 8:
                    for i in range(count):
                        if not i % 1024 and stop.is_set():
                            raise Cancelled
                        string()
                else:
                    f.seek(count * struct.calcsize("<" + SCALARS[item]), 1)
                    require(f.tell() <= limit)
                return None
            require(kind < len(SCALARS))
            return number(SCALARS[kind])

        require(f.read(4) == b"GGUF", "Нет сигнатуры GGUF.")
        version, tensors, count = number("I"), number("Q"), number("Q")
        require(version in (2, 3), "Поддерживается чтение GGUF v2/v3 little-endian.")
        require(0 < tensors <= 200_000 and count <= 16384)
        meta = {}
        for _ in range(count):
            if stop.is_set():
                raise Cancelled
            key = string(512)
            require(key)
            keep = key in FIELDS or key.endswith(tuple("." + k for k in (*DIMENSIONS, "context_length")))
            item = value(number("I"), keep)
            if keep:
                require(key not in meta)
                if key == "clip.has_vision_encoder":
                    require(type(item) is bool)
                elif key in ("general.name", "general.architecture", "general.type",
                             "general.license", "general.size_label") or key.endswith(".projector_type"):
                    require(isinstance(item, str) or item is None)
                else:
                    require(type(item) is int and 0 <= item <= 2**32 - 1)
                    if key not in ("general.file_type", "split.no"):
                        require(item > 0)
                meta[key] = item

        arch = meta.get("general.architecture")
        require(arch or meta.get("split.no", 0) > 0, "В заголовке не указана архитектура GGUF.")
        kind = meta.get("general.type", "model")
        if (meta.get("clip.projector_type") or meta.get("clip.vision.projector_type")
                or (arch == "clip" and meta.get("clip.has_vision_encoder"))):
            kind = "mmproj"
        file_type = meta.get("general.file_type")
        parts = meta.get("split.count", 1)
        part = meta.get("split.no", 0)
        require(type(parts) is int and type(part) is int and 0 <= part < parts <= 4096)
        require(parts == 1 or "split.no" in meta)
        alignment = meta.get("general.alignment", 32)
        require(alignment <= 65536 and alignment & (alignment - 1) == 0)
        offsets = set()
        for i in range(tensors):
            if not i % 256 and stop.is_set():
                raise Cancelled
            require(string(512))
            dims = number("I")
            require(1 <= dims <= 4)
            for _ in range(dims):
                require(number("Q") > 0)
            number("I")  # Tensor encoding is not the overall file quantization.
            offset = number("Q")
            require(offset % alignment == 0 and offset not in offsets)
            offsets.add(offset)
        start = (f.tell() + alignment - 1) // alignment * alignment
        require(start + max(offsets) < stat.st_size, "Данные тензора выходят за пределы файла.")
        after = os.fstat(f.fileno())
        if after.st_mtime_ns != stat.st_mtime_ns or after.st_size != stat.st_size:
            raise ValueError("Changed during read")
        return dict(name=str(meta.get("general.name") or path.stem), architecture=arch or "",
                    dimensions=dimensions(meta, arch), tensors=tensors, totalTensors=meta.get("split.tensors.count"),
                    modifiedNs=str(stat.st_mtime_ns), directoryChecked=True,
                    format=f"GGUF v{version}", size=stat.st_size, parts=parts, part=part + 1,
                    kind=kind, parameters=meta.get("general.size_label"),
                    license=meta.get("general.license"), context=meta.get(f"{arch}.context_length"),
                    quant=QUANTS.get(file_type, f"type {file_type}" if file_type is not None else None))
