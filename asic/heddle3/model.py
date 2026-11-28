"""Reference forward pass for an unmodified GGUF language model.

This is the behaviour a chip has to reproduce: the arithmetic llama.cpp
performs for the same file, written out plainly in float32. Architectures are
accepted only when listed in ARCHITECTURES, each with the facts that differ
between them; an unlisted architecture is an error.

`activation_bits` models a hardware datapath: before every weight matrix the
input vector is rounded to signed integers of that width. One scale covers
the whole vector, or each run of `activation_block` values. Multiplying those integers by the stored weight codes is
integer arithmetic, so this shows what an integer engine would compute.
NumPy only.
"""
import numpy as np

F32 = np.float32
# architecture name in the file -> how positions are rotated into queries and keys
ARCHITECTURES = {"qwen2": {"rotation": "split_halves"}, "llama": {"rotation": "adjacent_pairs"}}


def rms_norm(x, gain, eps):
    return x * (F32(1) / np.sqrt(np.mean(x * x, dtype=F32) + eps)) * gain


class Reference:
    def __init__(self, file, activation_bits=None, cache_half=True, activation_block=None):
        meta, arch = file.metadata, file.metadata["general.architecture"]
        if arch not in ARCHITECTURES:
            raise ValueError(f"unsupported architecture {arch}")
        self.arch, self.bits, self.block = arch, activation_bits, activation_block
        self.rotation = ARCHITECTURES[arch]["rotation"]
        # llama.cpp stores remembered keys and values in half precision unless told otherwise.
        self.cache_type = np.float16 if cache_half else F32
        self.layers = int(meta[f"{arch}.block_count"])
        self.width = int(meta[f"{arch}.embedding_length"])
        self.heads = int(meta[f"{arch}.attention.head_count"])
        self.kv_heads = int(meta.get(f"{arch}.attention.head_count_kv", self.heads))
        self.context = int(meta[f"{arch}.context_length"])
        self.eps = F32(meta[f"{arch}.attention.layer_norm_rms_epsilon"])
        self.head_dim = self.width // self.heads
        self.embed = file.tensor("token_embd.weight")
        self.blocks = []
        for number in range(self.layers):
            def get(name, at=number):
                return file.tensor(f"blk.{at}.{name}")

            def mat(name, at=number):
                return self._matrix(file, f"blk.{at}.{name}")

            def bias(name, at=number):
                return get(name) if f"blk.{at}.{name}" in file.tensors else F32(0)

            self.blocks.append({
                "attn_norm": get("attn_norm.weight"), "ffn_norm": get("ffn_norm.weight"),
                "q": mat("attn_q.weight"), "k": mat("attn_k.weight"), "v": mat("attn_v.weight"),
                "qb": bias("attn_q.bias"), "kb": bias("attn_k.bias"), "vb": bias("attn_v.bias"),
                "o": mat("attn_output.weight"), "ob": bias("attn_output.bias"),
                "gate": mat("ffn_gate.weight"), "up": mat("ffn_up.weight"), "down": mat("ffn_down.weight"),
            })
        self.out_norm = file.tensor("output_norm.weight")
        # A file without a separate output matrix reuses the embedding table for it.
        self.out = self._matrix(file, "output.weight" if "output.weight" in file.tensors else "token_embd.weight")
        # Rotation angles, built by repeated float32 multiplication as llama.cpp builds them.
        base = F32(meta.get(f"{arch}.rope.freq_base", 10000.0))
        ratio = F32(np.power(base, F32(-2.0) / F32(self.head_dim), dtype=F32))
        steps = np.ones(self.head_dim // 2, F32)
        for index in range(1, len(steps)):
            steps[index] = steps[index - 1] * ratio
        self.rotation_steps = steps
        self.reset()

    def reset(self):
        self.position = 0
        shape = (self.layers, 0, self.kv_heads, self.head_dim)
        self.keys, self.values = np.zeros(shape, F32), np.zeros(shape, F32)

    def _matrix(self, file, name):
        """Load a weight matrix in the form `_times` uses."""
        return file.tensor(name)

    def _times(self, matrix, x):
        """A weight matrix times a vector."""
        return matrix @ self._quantize(x)

    def _quantize(self, x):
        """Round a vector to `activation_bits` signed integers, one scale per block of values."""
        if self.bits is None:
            return x
        parts = x.reshape(-1, self.block or x.size)
        top = np.max(np.abs(parts), axis=1, keepdims=True)
        scale = np.where(top == 0, F32(1), top / F32(2 ** (self.bits - 1) - 1))
        return (np.rint(parts / scale) * scale).astype(F32).reshape(x.shape)

    def _rotate(self, x):
        """Rotate each head's vector by the current position.

        Families differ in which two values form a rotated pair: value i with
        value i + half, or neighbours 2i and 2i + 1.
        """
        angle = (F32(self.position) * self.rotation_steps).astype(F32)
        cos, sin = np.cos(angle, dtype=F32), np.sin(angle, dtype=F32)
        if self.rotation == "adjacent_pairs":
            out = np.empty_like(x)
            a, b = x[:, 0::2], x[:, 1::2]
            out[:, 0::2], out[:, 1::2] = a * cos - b * sin, a * sin + b * cos
            return out
        half = self.head_dim // 2
        a, b = x[:, :half], x[:, half:]
        return np.concatenate([a * cos - b * sin, a * sin + b * cos], axis=1)

    def step(self, token):
        """Consume one token and return the logits for the next one."""
        if self.position >= self.context:
            raise RuntimeError("context is full")
        x = self.embed[token].astype(F32)
        group = self.heads // self.kv_heads
        keys, values = [], []
        for number, w in enumerate(self.blocks):
            h = rms_norm(x, w["attn_norm"], self.eps)
            q = self._rotate((self._times(w["q"], h) + w["qb"]).reshape(self.heads, self.head_dim))
            k = self._rotate((self._times(w["k"], h) + w["kb"]).reshape(self.kv_heads, self.head_dim))
            v = (self._times(w["v"], h) + w["vb"]).reshape(self.kv_heads, self.head_dim)
            k, v = k.astype(self.cache_type).astype(F32), v.astype(self.cache_type).astype(F32)
            keys.append(k)
            values.append(v)
            all_k = np.concatenate([self.keys[number], k[None]])      # (time, kv head, dim)
            all_v = np.concatenate([self.values[number], v[None]])
            grouped = q.reshape(self.kv_heads, group, self.head_dim)
            score = np.einsum("kgd,tkd->kgt", grouped, all_k) / np.sqrt(F32(self.head_dim))
            score = np.exp(score - score.max(axis=2, keepdims=True))
            weight = score / score.sum(axis=2, keepdims=True)
            mixed = np.einsum("kgt,tkd->kgd", weight, all_v).reshape(self.width).astype(F32)
            x = x + self._times(w["o"], mixed) + w["ob"]
            h = rms_norm(x, w["ffn_norm"], self.eps)
            gate = self._times(w["gate"], h)
            hidden = gate / (F32(1) + np.exp(-gate)) * self._times(w["up"], h)   # SiLU(gate) * up
            x = x + self._times(w["down"], hidden.astype(F32))
        self.keys = np.concatenate([self.keys, np.stack(keys)[:, None]], axis=1)
        self.values = np.concatenate([self.values, np.stack(values)[:, None]], axis=1)
        self.position += 1
        return self._times(self.out, rms_norm(x, self.out_norm, self.eps))


def log_softmax(logits):
    shifted = logits.astype(np.float64) - np.max(logits)
    return shifted - np.log(np.sum(np.exp(shifted)))
