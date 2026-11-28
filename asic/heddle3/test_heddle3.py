"""Checks that need no model download and no server: NumPy and `regex` only."""
import collections
import struct
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import engine
import machine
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


def half(data, at, num=F32):
    return num(struct.unpack_from("<e", data, at)[0])


def scales_k4(q, j):
    if j < 4:
        return q[j] & 63, q[j + 4] & 63
    return (q[j + 4] & 0xF) | ((q[j - 4] >> 6) << 4), (q[j + 4] >> 4) | ((q[j] >> 6) << 4)


def slow_decode(name, b, num=F32):
    """One block decoded value by value, following the published C definitions.

    With `num=Fraction` the arithmetic is exact instead of float32.
    """
    y = [num(0)] * (32 if name in ("Q4_0", "Q5_0", "Q8_0") else 256)
    if name == "Q8_0":
        d = half(b, 0, num)
        return [d * num(struct.unpack_from("<b", b, 2 + j)[0]) for j in range(32)]
    if name in ("Q4_0", "Q5_0"):
        d, qs = half(b, 0, num), b[-16:]
        high = struct.unpack_from("<I", b, 2)[0] if name == "Q5_0" else 0
        centre = 16 if name == "Q5_0" else 8
        for j in range(16):
            y[j] = d * num(((qs[j] & 0xF) | (((high >> j) << 4) & 0x10)) - centre)
            y[j + 16] = d * num(((qs[j] >> 4) | ((high >> (j + 12)) & 0x10)) - centre)
        return y
    if name == "Q6_K":
        ql, qh, d = b[0:128], b[128:192], half(b, 208, num)
        sc = struct.unpack_from("<16b", b, 192)
        for part in range(2):
            for n in range(32):
                h, g, base = qh[32 * part + n], n // 16 + 8 * part, 128 * part + n
                a, c = ql[64 * part + n], ql[64 * part + n + 32]
                y[base] = d * num(sc[g]) * num(((a & 0xF) | ((h & 3) << 4)) - 32)
                y[base + 32] = d * num(sc[g + 2]) * num(((c & 0xF) | (((h >> 2) & 3) << 4)) - 32)
                y[base + 64] = d * num(sc[g + 4]) * num(((a >> 4) | (((h >> 4) & 3) << 4)) - 32)
                y[base + 96] = d * num(sc[g + 6]) * num(((c >> 4) | (((h >> 6) & 3) << 4)) - 32)
        return y
    d, low, packed = half(b, 0, num), half(b, 2, num), b[4:16]
    bitmap, qs = (b[16:48], b[48:176]) if name == "Q5_K" else (bytes(32), b[16:144])
    for pair in range(4):
        for which in range(2):
            scale, floor = scales_k4(packed, 2 * pair + which)
            for n in range(32):
                value = (qs[32 * pair + n] >> (4 * which)) & 0xF
                value += 16 * ((bitmap[n] >> (2 * pair + which)) & 1)
                y[64 * pair + 32 * which + n] = d * num(scale) * num(value) - low * num(floor)
    return y


def tiny_model(rng, arch="qwen2", quantized=False):
    """Metadata and tensors of a two-layer model small enough to check by hand.

    With `quantized`, every matrix is stored as Q8_0 blocks instead of float32.
    """
    width, heads, kv, hidden, vocab = (32, 4, 2, 64, 12) if quantized else (16, 4, 2, 24, 12)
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
    tensors = {name: (0, value.shape, value.tobytes()) for name, value in values.items()}
    if quantized:
        for name, shape in shapes.items():
            if len(shape) == 2:
                blocks = rng.integers(0, 256, (shape[0] * shape[1] // 32, 34), dtype=np.uint8)
                blocks[:, 0:2] = np.frombuffer(rng.uniform(0.002, 0.006, len(blocks)).astype("<f2").tobytes(),
                                               np.uint8).reshape(-1, 2)
                tensors[name] = (8, shape, blocks.tobytes())
    return meta, values, tensors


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

    def test_integer_row_sums_are_exact(self):
        for kind, (name, per_block, size) in reader.TYPES.items():
            if name in ("F32", "F16"):
                continue
            rows, blocks = 3, 2
            raw = bytearray(self.rng.integers(0, 256, rows * blocks * size, dtype=np.uint8).tobytes())
            for start in range(0, len(raw), size):
                for at in ({"Q6_K": [208]}.get(name, [0, 2] if name in ("Q4_K", "Q5_K") else [0])):
                    struct.pack_into("<e", raw, start + at, float(self.rng.uniform(-0.05, 0.05)))
            form = machine.integer_form(bytes(raw), kind, (rows, blocks * per_block))
            a = self.rng.integers(-32767, 32768, blocks * per_block)
            got = machine.row_sums(form, a)
            for row in range(rows):
                exact = Fraction(0)
                for block in range(blocks):
                    at = (row * blocks + block) * size
                    weights = slow_decode(name, bytes(raw[at:at + size]), Fraction)
                    exact += sum(w * int(v) for w, v in zip(weights, a[block * per_block:(block + 1) * per_block]))
                self.assertEqual(Fraction(int(got[row]), 2 ** 24), exact, name)

    def test_a_scale_that_is_not_a_number_is_refused(self):
        raw = bytearray(self.rng.integers(0, 256, 2 * 34, dtype=np.uint8).tobytes())
        struct.pack_into("<e", raw, 0, 0.01)
        struct.pack_into("<e", raw, 34, float("inf"))
        for build in (machine.integer_form, engine.tables):
            with self.assertRaises(ValueError):
                build(bytes(raw), 8, (1, 64))

    def test_engine_units_give_the_machine_row_sums_within_their_registers(self):
        for kind, (name, per_block, size) in reader.TYPES.items():
            if name in ("F32", "F16"):
                continue
            rows, blocks = 3, 2
            raw = bytearray(self.rng.integers(0, 256, rows * blocks * size, dtype=np.uint8).tobytes())
            for start in range(0, len(raw), size):
                for at in ({"Q6_K": [208]}.get(name, [0, 2] if name in ("Q4_K", "Q5_K") else [0])):
                    struct.pack_into("<e", raw, start + at, float(self.rng.uniform(-0.05, 0.05)))
            p = reader.parts(bytes(raw), kind)
            groups, per, code, scale, minimum = engine.LAYOUT[name]
            self.assertEqual((p["value"].shape[1:], "scale" in p, "floor" in p), ((groups, per), bool(scale), minimum))
            form = machine.integer_form(bytes(raw), kind, (rows, blocks * per_block))
            units = engine.tables(bytes(raw), kind, (rows, blocks * per_block))
            self.assertTrue(np.array_equal(units["D"], form["D"]), name)
            peak = {}
            for a in (self.rng.integers(-32767, 32768, blocks * per_block),
                      np.full(blocks * per_block, 32767), np.sign(units["code"][0].reshape(-1) + 0.5) * 32767):
                a = a.astype(np.int64)
                self.assertTrue(np.array_equal(engine.sums(units, a, peak), machine.row_sums(form, a)), name)
            for stage, bits in engine.register_bits(name).items():
                self.assertLess(peak[stage], 2 ** (bits - 1), (name, stage))

    def test_engine_repeats_the_machine_and_does_the_predicted_work(self):
        meta, _, tensors = tiny_model(self.rng, quantized=True)
        write_gguf(self.path, meta, tensors)
        file = reader.File(self.path)
        exact, units = machine.Machine(file), engine.Engine(file)
        shape, expected = engine.describe(file), collections.Counter()
        for position, token in enumerate([3, 1, 4, 1, 5, 9, 2, 6]):
            self.assertTrue(np.array_equal(units.step(token).view(np.uint32), exact.step(token).view(np.uint32)))
            expected += engine.predict(shape, position)
            self.assertEqual(+units.work, expected, position)
        seconds = engine.timing(expected)
        self.assertAlmostEqual(seconds["total"], sum(v for k, v in seconds.items() if k != "total"))

    def test_machine_follows_the_reference_and_refuses_float_matrices(self):
        meta, _, tensors = tiny_model(self.rng, quantized=True)
        write_gguf(self.path, meta, tensors)
        tokens = [3, 1, 4, 1, 5, 9, 2, 6]
        exact = machine.Machine(reader.File(self.path))
        rounded = Reference(reader.File(self.path), activation_bits=16)
        first = [exact.step(token) for token in tokens]
        gap = max(np.abs(got - rounded.step(token)).max() for got, token in zip(first, tokens))
        self.assertLess(gap, 5e-3)
        exact.reset()  # a second run from a clear state repeats every bit
        for got, token in zip(first, tokens):
            self.assertTrue(np.array_equal(exact.step(token).view(np.uint32), got.view(np.uint32)))
        meta, _, tensors = tiny_model(self.rng)
        other = Path(self.dir.name) / "float.gguf"
        write_gguf(other, meta, tensors)
        with self.assertRaises(ValueError):
            machine.Machine(reader.File(other))

    def test_functions_are_correctly_rounded(self):
        import mpmath
        values = np.concatenate([self.rng.uniform(-20, 20, 400), self.rng.uniform(-1e-3, 1e-3, 100),
                                 [0.0, 1.0, -1.0, 88.0, -104.0, 1e5]]).astype(F32)
        for name, true in (("exp", mpmath.exp), ("sin", mpmath.sin), ("cos", mpmath.cos)):
            got = machine.rounded(name, values)
            with mpmath.workprec(300):
                for x, y in zip(values, got):
                    if not np.isfinite(y):  # past the largest float32 the result is infinity
                        continue
                    exact = true(mpmath.mpf(float(x)))
                    error = abs(exact - mpmath.mpf(float(y)))
                    for neighbour in (np.nextafter(y, F32(np.inf)), np.nextafter(y, F32(-np.inf))):
                        self.assertLessEqual(error, abs(exact - mpmath.mpf(float(neighbour))), (name, x))
        self.assertEqual(machine.rounded_power(F32(4.0), 1, 2), F32(2.0))
        # A sum keeps 32 running totals, then adds those first to last. Nothing else is rearranged.
        self.assertEqual(machine.total(np.array([1e8, 1.0, -1e8], F32)), F32(0.0))
        spread = np.zeros(64, F32)
        spread[0], spread[1], spread[32] = 1e8, 1.0, -1e8
        self.assertEqual(machine.total(spread), F32(1.0))  # 1e8 and -1e8 share a total and cancel first
        for count in (1, 31, 32, 33, 200):
            values = self.rng.normal(0, 1e3, (3, count)).astype(F32)
            lanes = [[F32(0)] * 32 for _ in range(3)]
            for row in range(3):
                for index in range(count):
                    lanes[row][index % 32] = lanes[row][index % 32] + values[row, index]
            for row in range(3):
                slow = lanes[row][0]
                for lane in lanes[row][1:]:
                    slow = slow + lane
                self.assertEqual(machine.total(values, axis=1)[row].view(np.uint32), slow.view(np.uint32), count)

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
