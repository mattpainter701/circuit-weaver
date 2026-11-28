"""Read GGUF model files and decode their quantized tensors.

GGUF is the file format llama.cpp and Ollama load. This reader takes a file
exactly as published, so a model needs no conversion or retraining. Only the
tensor encodings listed in TYPES are accepted; any other encoding is an error
rather than a guess. NumPy is the only dependency.
"""
import struct
from pathlib import Path

import numpy as np

MAGIC = 0x46554747  # "GGUF", little-endian
SCALARS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
STRING, ARRAY = 8, 9
# encoding id: (name, weights per block, bytes per block)
TYPES = {
    0: ("F32", 1, 4),
    1: ("F16", 1, 2),
    2: ("Q4_0", 32, 18),
    6: ("Q5_0", 32, 22),
    8: ("Q8_0", 32, 34),
    12: ("Q4_K", 256, 144),
    13: ("Q5_K", 256, 176),
    14: ("Q6_K", 256, 210),
}
F32 = np.float32


def _half(column):
    """Little-endian half-precision values from a two-byte-wide column of bytes."""
    return np.ascontiguousarray(column).view("<f2").astype(F32)


def _scales_k4(packed):
    """Unpack the eight 6-bit scales and eight 6-bit minimums of a Q4_K or Q5_K block."""
    blocks = len(packed)
    scale, low = np.empty((blocks, 8), np.uint8), np.empty((blocks, 8), np.uint8)
    scale[:, :4] = packed[:, 0:4] & 63
    low[:, :4] = packed[:, 4:8] & 63
    scale[:, 4:] = (packed[:, 8:12] & 0x0F) | ((packed[:, 0:4] >> 6) << 4)
    low[:, 4:] = (packed[:, 8:12] >> 4) | ((packed[:, 4:8] >> 6) << 4)
    return scale, low


def parts(raw, kind):
    """The stored integers and scales of a quantized tensor, before any arithmetic.

    Returns a dict: `value` (blocks, groups, values per group) of small integers,
    `step` (blocks, 1) half-precision block scale, and for some encodings `scale`
    (blocks, groups) integer group scales, `floor` (blocks, 1) and `low`
    (blocks, groups) for a per-group minimum. A weight equals
    step * scale * value - floor * low.
    """
    raw = np.frombuffer(raw, np.uint8) if not isinstance(raw, np.ndarray) else raw
    name, _, size = TYPES[kind]
    block = raw.reshape(-1, size)
    count = len(block)
    if name == "Q8_0":  # one scale, then 32 signed bytes
        value = np.ascontiguousarray(block[:, 2:]).view(np.int8).astype(np.int16)
        return {"step": _half(block[:, 0:2]), "value": value.reshape(count, 1, 32)}
    if name in ("Q4_0", "Q5_0"):  # one scale, then 32 unsigned values centred on zero
        nibbles = block[:, size - 16:]
        value = np.concatenate([nibbles & 0x0F, nibbles >> 4], axis=1).astype(np.int16)
        if name == "Q5_0":  # 32 extra top bits, one per value
            bitmap = np.ascontiguousarray(block[:, 2:6]).view("<u4")
            value |= ((bitmap >> np.arange(32, dtype=np.uint32)) & 1).astype(np.int16) << 4
        return {"step": _half(block[:, 0:2]), "value": (value - (8 if name == "Q4_0" else 16)).reshape(count, 1, 32)}
    if name == "Q6_K":  # 16 groups of 16 six-bit values, one signed 8-bit scale per group
        low = block[:, 0:128].reshape(count, 2, 2, 32)
        high = block[:, 128:192].reshape(count, 2, 1, 32)
        pieces = [(low[:, :, 0] & 0x0F) | ((high[:, :, 0] & 3) << 4),
                  (low[:, :, 1] & 0x0F) | (((high[:, :, 0] >> 2) & 3) << 4),
                  (low[:, :, 0] >> 4) | (((high[:, :, 0] >> 4) & 3) << 4),
                  (low[:, :, 1] >> 4) | (((high[:, :, 0] >> 6) & 3) << 4)]
        value = (np.stack(pieces, axis=2).astype(np.int16) - 32).reshape(count, 16, 16)
        scale = np.ascontiguousarray(block[:, 192:208]).view(np.int8).astype(np.int16)
        return {"step": _half(block[:, 208:210]), "scale": scale, "value": value}
    if name not in ("Q4_K", "Q5_K"):
        raise ValueError(f"{name} tensors hold no integer codes")
    # Q4_K and Q5_K: 8 groups of 32 values, each with a 6-bit scale and a 6-bit minimum
    scale, low = _scales_k4(block[:, 4:16])
    start = 16 if name == "Q4_K" else 48
    nibbles = block[:, start:start + 128].reshape(count, 4, 32)
    value = np.stack([nibbles & 0x0F, nibbles >> 4], axis=2)  # a pair of groups shares 32 bytes
    if name == "Q5_K":  # the fifth bit of every value sits in a separate bitmap
        bitmap = block[:, 16:48].reshape(count, 1, 1, 32)
        shifts = np.arange(8, dtype=np.uint8).reshape(1, 4, 2, 1)
        value = value | (((bitmap >> shifts) & 1) << 4)
    return {"step": _half(block[:, 0:2]), "floor": _half(block[:, 2:4]), "scale": scale.astype(np.int16),
            "low": low.astype(np.int16), "value": value.reshape(count, 8, 32).astype(np.int16)}


def dequantize(raw, kind):
    """Decode the bytes of one tensor to float32 values, in file order.

    Each step is a float32 operation in the order llama.cpp performs it, so the
    values equal that program's own decoding.
    """
    raw = np.frombuffer(raw, np.uint8) if not isinstance(raw, np.ndarray) else raw
    name = TYPES[kind][0]
    if name == "F32":
        return np.ascontiguousarray(raw).view("<f4").astype(F32)
    if name == "F16":
        return np.ascontiguousarray(raw).view("<f2").astype(F32)
    p = parts(raw, kind)
    value = p["value"].astype(F32)
    if "scale" not in p:
        return (p["step"][:, :, None] * value).reshape(-1)
    out = (p["step"] * p["scale"].astype(F32))[:, :, None] * value
    if "floor" in p:
        out = out - (p["floor"] * p["low"].astype(F32))[:, :, None]
    return out.reshape(-1)


class File:
    """A GGUF file: `metadata`, and tensors by name."""

    def __init__(self, path):
        self.path = Path(path)
        self.data = np.memmap(self.path, dtype=np.uint8, mode="r")
        self._at = 0
        magic, self.version = self._unpack("<II")
        if magic != MAGIC or self.version not in (2, 3):
            raise ValueError("not a GGUF file of a supported version")
        tensor_count, pair_count = self._unpack("<QQ")
        self.metadata = {}
        for _ in range(pair_count):
            key = self._string()
            self.metadata[key] = self._value(self._unpack("<I")[0])
        entries = []
        for _ in range(tensor_count):
            name = self._string()
            dims = self._unpack(f"<{self._unpack('<I')[0]}Q")
            kind, offset = self._unpack("<IQ")
            entries.append((name, tuple(reversed(dims)), kind, offset))
        align = self.metadata.get("general.alignment", 32)
        base = (self._at + align - 1) // align * align
        self.tensors = {}
        for name, shape, kind, offset in entries:
            if kind not in TYPES:
                raise ValueError(f"tensor {name} uses unsupported encoding {kind}")
            _, per_block, size = TYPES[kind]
            count = int(np.prod(shape))
            if count % per_block:
                raise ValueError(f"tensor {name} is not a whole number of blocks")
            self.tensors[name] = (shape, kind, base + offset, count // per_block * size)
        if max(start + size for _, _, start, size in self.tensors.values()) > len(self.data):
            raise ValueError("file is shorter than its tensor table says")

    def _unpack(self, layout):
        values = struct.unpack_from(layout, self.data, self._at)
        self._at += struct.calcsize(layout)
        return values

    def _string(self):
        length, = self._unpack("<Q")
        text = self.data[self._at:self._at + length].tobytes().decode("utf-8")
        self._at += length
        return text

    def _value(self, kind):
        if kind in SCALARS:
            return self._unpack(SCALARS[kind])[0]
        if kind == STRING:
            return self._string()
        if kind != ARRAY:
            raise ValueError(f"unknown metadata type {kind}")
        inner, count = self._unpack("<IQ")
        if inner in SCALARS:
            width = struct.calcsize(SCALARS[inner])
            values = np.frombuffer(self.data[self._at:self._at + count * width].tobytes(), SCALARS[inner])
            self._at += count * width
            return values
        return [self._value(inner) for _ in range(count)]

    def kind(self, name):
        """Encoding name of a tensor, such as "Q4_K"."""
        return TYPES[self.tensors[name][1]][0]

    def raw(self, name):
        shape, _, start, size = self.tensors[name]
        return self.data[start:start + size]

    def tensor(self, name):
        """A tensor decoded to float32, shaped with the output dimension first."""
        shape, kind, _, _ = self.tensors[name]
        return dequantize(self.raw(name), kind).reshape(shape)
