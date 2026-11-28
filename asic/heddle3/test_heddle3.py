"""Checks that need no model download and no server: NumPy and `regex` only."""
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np
import reader
from model import Reference
from tokenizer import Tokenizer

F32 = np.float32


def write_gguf(path, metadata, tensors):
    """Write a small GGUF file. `tensors` maps a name to (encoding id, shape, bytes)."""
    def text(value):
        data = value.encode("utf-8")
        return struct.pack("<Q", len(data)) + data

    def scalar(value):
        if isinstance(value, bool):
            return 7, struct.pack("<?", value)
        if isinstance(value, int):
            return 4, struct.pack("<I", value)
        if isinstance(value, float):
            return 6, struct.pack("<f", value)
        return 8, text(value)

    out = struct.pack("<IIQQ", reader.MAGIC, 3, len(tensors), len(metadata))
    for key, value in metadata.items():
        out += text(key)
        if isinstance(value, list):
            kind = scalar(value[0])[0] if not isinstance(value[0], int) else 5
            body = b"".join(struct.pack("<i", v) if kind == 5 else scalar(v)[1] for v in value)
            out += struct.pack("<IIQ", 9, kind, len(value)) + body
        else:
            kind, body = scalar(value)
            out += struct.pack("<I", kind) + body
    offset, blobs = 0, []
    for name, (kind, shape, data) in tensors.items():
        out += text(name) + struct.pack("<I", len(shape)) + struct.pack(f"<{len(shape)}Q", *reversed(shape))
        out += struct.pack("<IQ", kind, offset)
        padded = data + b"\0" * (-len(data) % 32)
        blobs.append(padded)
        offset += len(padded)
    out += b"\0" * (-len(out) % 32)
    Path(path).write_bytes(out + b"".join(blobs))


def half(data, at):
    return F32(struct.unpack_from("<e", data, at)[0])


def scales_k4(q, j):
    if j < 4:
        return q[j] & 63, q[j + 4] & 63
    return (q[j + 4] & 0xF) | ((q[j - 4] >> 6) << 4), (q[j + 4] >> 4) | ((q[j] >> 6) << 4)


def slow_decode(name, b):
    """One block decoded value by value, following the published C definitions."""
    y = [F32(0)] * (32 if name in ("Q4_0", "Q5_0", "Q8_0") else 256)
    if name == "Q8_0":
        d = half(b, 0)
        return [d * F32(struct.unpack_from("<b", b, 2 + j)[0]) for j in range(32)]
    if name in ("Q4_0", "Q5_0"):
        d, qs = half(b, 0), b[-16:]
        high = struct.unpack_from("<I", b, 2)[0] if name == "Q5_0" else 0
        centre = 16 if name == "Q5_0" else 8
        for j in range(16):
            y[j] = d * F32(((qs[j] & 0xF) | (((high >> j) << 4) & 0x10)) - centre)
            y[j + 16] = d * F32(((qs[j] >> 4) | ((high >> (j + 12)) & 0x10)) - centre)
        return y
    if name == "Q6_K":
        ql, qh, d = b[0:128], b[128:192], half(b, 208)
        sc = struct.unpack_from("<16b", b, 192)
        for part in range(2):
            for n in range(32):
                h, g, base = qh[32 * part + n], n // 16 + 8 * part, 128 * part + n
                a, c = ql[64 * part + n], ql[64 * part + n + 32]
                y[base] = d * F32(sc[g]) * F32(((a & 0xF) | ((h & 3) << 4)) - 32)
                y[base + 32] = d * F32(sc[g + 2]) * F32(((c & 0xF) | (((h >> 2) & 3) << 4)) - 32)
                y[base + 64] = d * F32(sc[g + 4]) * F32(((a >> 4) | (((h >> 4) & 3) << 4)) - 32)
                y[base + 96] = d * F32(sc[g + 6]) * F32(((c >> 4) | (((h >> 6) & 3) << 4)) - 32)
        return y
    d, low, packed = half(b, 0), half(b, 2), b[4:16]
    bitmap, qs = (b[16:48], b[48:176]) if name == "Q5_K" else (bytes(32), b[16:144])
    for pair in range(4):
        for which in range(2):
            scale, floor = scales_k4(packed, 2 * pair + which)
            for n in range(32):
                value = (qs[32 * pair + n] >> (4 * which)) & 0xF
                value += 16 * ((bitmap[n] >> (2 * pair + which)) & 1)
                y[64 * pair + 32 * which + n] = d * F32(scale) * F32(value) - low * F32(floor)
    return y


def tiny_model(rng, arch="qwen2", kind=0):
    """Metadata and float tensors of a two-layer model small enough to check by hand."""
    width, heads, kv, hidden, vocab = 16, 4, 2, 24, 12
    narrow = width * kv // heads  # width of the shared key and value projections
    meta = {"general.architecture": arch, f"{arch}.block_count": 2, f"{arch}.embedding_length": width,
            f"{arch}.attention.head_count": heads, f"{arch}.attention.head_count_kv": kv,
            f"{arch}.context_length": 8, f"{arch}.attention.layer_norm_rms_epsilon": 1e-6,
            f"{arch}.rope.freq_base": 100.0}
    shapes = {"token_embd.weight": (vocab, width), "output_norm.weight": (width,), "output.weight": (vocab, width)}
    for n in range(2):
        shapes.update({f"blk.{n}.attn_norm.weight": (width,), f"blk.{n}.ffn_norm.weight": (width,),
                       f"blk.{n}.attn_q.weight": (width, width), f"blk.{n}.attn_q.bias": (width,),
                       f"blk.{n}.attn_k.weight": (narrow, width), f"blk.{n}.attn_k.bias": (narrow,),
                       f"blk.{n}.attn_v.weight": (narrow, width), f"blk.{n}.attn_v.bias": (narrow,),
                       f"blk.{n}.attn_output.weight": (width, width), f"blk.{n}.ffn_gate.weight": (hidden, width),
                       f"blk.{n}.ffn_up.weight": (hidden, width), f"blk.{n}.ffn_down.weight": (width, hidden)})
    values = {name: rng.normal(0, 0.4, shape).astype(F32) for name, shape in shapes.items()}
    return meta, values, {name: (kind, value.shape, value.tobytes()) for name, value in values.items()}


def plain_forward(meta, w, tokens):
    """The whole sequence at once in float64, written independently of model.py."""
    width, heads, kv = meta["qwen2.embedding_length"], meta["qwen2.attention.head_count"], 2
    dim, count = width // heads, len(tokens)
    w = {name: value.astype(np.float64) for name, value in w.items()}

    def norm(x, gain):
        return x / np.sqrt((x * x).mean(axis=-1, keepdims=True) + 1e-6) * gain

    def rotate(x):  # x: (time, heads, dim)
        angle = np.arange(count)[:, None] * 100.0 ** (-2.0 * np.arange(dim // 2) / dim)
        cos, sin = np.cos(angle)[:, None], np.sin(angle)[:, None]
        a, b = x[..., :dim // 2], x[..., dim // 2:]
        return np.concatenate([a * cos - b * sin, a * sin + b * cos], axis=-1)

    x = w["token_embd.weight"][tokens]
    for n in range(2):
        h = norm(x, w[f"blk.{n}.attn_norm.weight"])
        q = rotate((h @ w[f"blk.{n}.attn_q.weight"].T + w[f"blk.{n}.attn_q.bias"]).reshape(count, heads, dim))
        k = rotate((h @ w[f"blk.{n}.attn_k.weight"].T + w[f"blk.{n}.attn_k.bias"]).reshape(count, kv, dim))
        v = (h @ w[f"blk.{n}.attn_v.weight"].T + w[f"blk.{n}.attn_v.bias"]).reshape(count, kv, dim)
        mixed = np.zeros((count, heads, dim))
        for head in range(heads):
            shared = head // (heads // kv)
            score = q[:, head] @ k[:, shared].T / np.sqrt(dim)
            score[np.triu_indices(count, 1)] = -np.inf
            weight = np.exp(score - score.max(axis=1, keepdims=True))
            mixed[:, head] = (weight / weight.sum(axis=1, keepdims=True)) @ v[:, shared]
        x = x + mixed.reshape(count, width) @ w[f"blk.{n}.attn_output.weight"].T
        h = norm(x, w[f"blk.{n}.ffn_norm.weight"])
        gate = h @ w[f"blk.{n}.ffn_gate.weight"].T
        x = x + (gate / (1 + np.exp(-gate)) * (h @ w[f"blk.{n}.ffn_up.weight"].T)) @ w[f"blk.{n}.ffn_down.weight"].T
    return norm(x, w["output_norm.weight"]) @ w["output.weight"].T


class Heddle3Test(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(7)
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "model.gguf"

    def test_every_encoding_matches_its_value_by_value_definition(self):
        for kind, (name, _, size) in reader.TYPES.items():
            if name in ("F32", "F16"):
                continue
            for _ in range(20):
                block = bytearray(self.rng.integers(0, 256, size, dtype=np.uint8).tobytes())
                for at in ({"Q6_K": [208]}.get(name, [0, 2] if name in ("Q4_K", "Q5_K") else [0])):
                    struct.pack_into("<e", block, at, float(self.rng.uniform(-2, 2)))  # keep scales finite
                want = np.array(slow_decode(name, bytes(block)), dtype=F32)
                got = reader.dequantize(bytes(block), kind)
                self.assertTrue(np.array_equal(got.view(np.uint32), want.view(np.uint32)), name)

    def test_file_round_trip_and_refusals(self):
        meta, values, tensors = tiny_model(self.rng)
        meta.update({"note": "héllo", "flag": True, "list": ["a", "bc"], "numbers": [3, -4]})
        write_gguf(self.path, meta, tensors)
        file = reader.File(self.path)
        self.assertEqual(file.metadata["note"], "héllo")
        self.assertEqual((file.metadata["flag"], file.metadata["list"], list(file.metadata["numbers"])),
                         (True, ["a", "bc"], [3, -4]))
        for name, value in values.items():
            self.assertTrue(np.array_equal(file.tensor(name), value), name)
        del file
        tensors["blk.0.attn_q.weight"] = (10, (16, 16), bytes(100))  # an encoding the reader does not know
        write_gguf(self.path, meta, tensors)
        with self.assertRaises(ValueError):
            reader.File(self.path)
        self.path.write_bytes(b"NOPE" + bytes(60))
        with self.assertRaises(ValueError):
            reader.File(self.path)

    def test_cached_steps_equal_an_independent_whole_sequence_computation(self):
        meta, values, tensors = tiny_model(self.rng)
        write_gguf(self.path, meta, tensors)
        tokens = [3, 1, 4, 1, 5, 9, 2, 6]
        model = Reference(reader.File(self.path), cache_half=False)
        got = np.stack([model.step(token) for token in tokens])
        self.assertLess(np.abs(got - plain_forward(meta, values, tokens)).max(), 2e-4)
        with self.assertRaises(RuntimeError):
            model.step(0)  # the context is full
        model.reset()
        self.assertTrue(np.array_equal(model.step(3), got[0]))
        narrow = Reference(reader.File(self.path), activation_bits=16, cache_half=False)
        shift = np.abs(np.stack([narrow.step(token) for token in tokens]) - got).max()
        self.assertTrue(0 < shift < 1e-2, shift)
        coarse = Reference(reader.File(self.path), activation_bits=4, cache_half=False)
        self.assertGreater(np.abs(np.stack([coarse.step(token) for token in tokens]) - got).max(), shift)

    def test_unlisted_architecture_is_refused(self):
        meta, _, tensors = tiny_model(self.rng, arch="mystery")
        write_gguf(self.path, meta, tensors)
        with self.assertRaises(ValueError):
            Reference(reader.File(self.path))

    def test_tokenizer_merges_and_special_tokens(self):
        meta = {"tokenizer.ggml.model": "gpt2", "tokenizer.ggml.pre": "qwen2",
                "tokenizer.ggml.tokens": ["a", "b", "c", "Ġ", "ab", "abc", "Ġab", "<|x|>"],
                "tokenizer.ggml.token_type": [1, 1, 1, 1, 1, 1, 1, 3],
                "tokenizer.ggml.merges": ["a b", "ab c", "Ġ ab"]}
        tokenizer = Tokenizer(meta)
        self.assertEqual(tokenizer.encode("abc ab<|x|>cb a"), [5, 6, 7, 2, 1, 3, 0])
        self.assertEqual(tokenizer.decode([5, 6, 7, 2, 1, 3, 0]), "abc ab<|x|>cb a")
        with self.assertRaises(ValueError):
            Tokenizer(dict(meta, **{"tokenizer.ggml.pre": "unknown"}))


if __name__ == "__main__":
    unittest.main()
