"""Integer machine: a complete, exactly defined way to run a GGUF model.

Every result is fixed bit for bit by the rules below, so hardware can be
checked against this file without a tolerance.

1. Bulk arithmetic is exact integer arithmetic.
   - Matrix products: the input becomes 16-bit integers `a` with one scale `s`
     (`a = round(x / s)`, ties to even, `s = max|x| / 32767`). Each row is the
     64-bit sum `Y = sum(D * I - E * J)` over blocks, where `I` and `J` are
     sums of the file's stored integers times `a`, and `D`, `E` are the file's
     half-precision block scales times 2**24.
   - Attention: queries, keys and values are 16-bit integers with one scale
     per head. Keys and values are remembered in that form. Scores and the
     weighted mix of values are 64-bit integer sums.
2. Everything else is IEEE 754 single-precision arithmetic, one operation at a
   time, in the order written in `Machine.step`: add, subtract, multiply,
   divide, square root, and conversions. No fused multiply-add. A sum keeps
   32 running totals that start at zero: value `i` is added to total
   `i mod 32`, and the 32 totals are then added from the first to the last.
   The totals advance side by side, so hardware need not wait on one long
   chain of additions.
3. `exp`, `sin`, `cos` and the one power used for the rotation table are
   correctly rounded: the true value rounded to the nearest single-precision
   number. That definition depends on no library, and for the one-argument
   functions a hardware unit can be tested on every possible input.
4. An integer sum becomes a float by IEEE conversion to double precision, one
   double multiplication by the scale, and IEEE conversion to single.

Needs NumPy and mpmath. mpmath settles the rare result that lies within a hair
of a rounding boundary.
"""
import mpmath
import numpy as np
import reader
from model import Reference

F32 = np.float32
ACTIVATION_BITS = 16
LIMIT = ACTIVATION_BITS - 1
TOP = 2 ** LIMIT - 1
SCALE_BITS = 24  # a half-precision number times 2**24 is always an integer
SUM_LANES = 32   # running totals in a float sum
FUNCTIONS = {"exp": (np.exp, mpmath.exp), "sin": (np.sin, mpmath.sin), "cos": (np.cos, mpmath.cos)}


def rounded(name, x):
    """A function of float32 values, correctly rounded to float32."""
    x = np.asarray(x, F32)
    quick, slow = FUNCTIONS[name]
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        wide = quick(x.astype(np.float64))
        slack = np.abs(wide) * 2.0 ** -45  # far wider than the library's own error
        low, high = (wide - slack).astype(F32), (wide + slack).astype(F32)
    out = low.copy()
    for index in np.flatnonzero((low != high) & np.isfinite(wide)):  # too close to a boundary to trust
        with mpmath.workprec(240):
            true = slow(mpmath.mpf(float(x.flat[index])))
            middle = (mpmath.mpf(float(low.flat[index])) + mpmath.mpf(float(high.flat[index]))) / 2
            out.flat[index] = low.flat[index] if true < middle else high.flat[index]
    return out


def rounded_power(base, numerator, denominator):
    """base ** (numerator / denominator), correctly rounded to float32."""
    with mpmath.workprec(240):
        true = mpmath.power(mpmath.mpf(float(base)), mpmath.mpf(numerator) / denominator)
        near = F32(float(true))  # close; its neighbour on the far side of the true value may be closer
        other = np.nextafter(near, F32(np.inf) if mpmath.mpf(float(near)) < true else F32(-np.inf))
        return near if abs(true - mpmath.mpf(float(near))) <= abs(true - mpmath.mpf(float(other))) else other


def total(values, axis=-1):
    """Float32 sum in SUM_LANES running totals, then those totals from the first to the last."""
    values = np.moveaxis(np.asarray(values, F32), axis, -1)
    count = values.shape[-1]
    rows = -(-count // SUM_LANES) + 1  # one leading row of zeros: every total starts at zero
    padded = np.zeros(values.shape[:-1] + (rows * SUM_LANES,), F32)
    padded[..., SUM_LANES:SUM_LANES + count] = values
    lanes = np.cumsum(padded.reshape(values.shape[:-1] + (rows, SUM_LANES)), axis=-2, dtype=F32)[..., -1, :]
    return np.cumsum(lanes, axis=-1, dtype=F32)[..., -1]


def integer_form(raw, kind, shape):
    """Per-row integer tables for one weight matrix: weights W, block scales D, and optional L, E."""
    rows, cols = shape
    p = reader.parts(raw, kind)
    per_block = p["value"].shape[1] * p["value"].shape[2]
    if cols % per_block:
        raise ValueError("matrix rows do not fall on block boundaries")
    blocks = cols // per_block
    if not all(np.isfinite(p[key]).all() for key in ("step", "floor") if key in p):
        raise ValueError("a block scale is not a finite number")
    weights = p["value"] * p["scale"][:, :, None] if "scale" in p else p["value"]
    if np.abs(weights).max() > np.iinfo(np.int16).max:
        raise ValueError("integer weight does not fit 16 bits")
    form = {"per_block": per_block,
            "W": weights.astype(np.int16).reshape(rows, blocks, per_block),
            "D": np.rint(p["step"].astype(np.float64) * 2 ** SCALE_BITS).astype(np.int64).reshape(rows, blocks)}
    bound = np.abs(form["W"]).sum(axis=2, dtype=np.float64) * np.abs(form["D"])
    if "floor" in p:
        lows = np.broadcast_to(p["low"][:, :, None], p["value"].shape)
        form["L"] = lows.astype(np.int8).reshape(rows, blocks, per_block)
        form["E"] = np.rint(p["floor"].astype(np.float64) * 2 ** SCALE_BITS).astype(np.int64).reshape(rows, blocks)
        bound = bound + np.abs(form["L"]).sum(axis=2, dtype=np.float64) * np.abs(form["E"])
    # Largest value any row sum can reach must fit the 64-bit accumulator.
    if bound.sum(axis=1).max() * TOP >= 2.0 ** 62:
        raise ValueError("row sum could overflow 64 bits")
    return form


def to_integers(x):
    """A float32 vector as 16-bit integers and their scale."""
    top = np.max(np.abs(x))
    scale = F32(1) if top == 0 else F32(top) / F32(TOP)
    return np.rint(x / scale).astype(np.int64), scale


def rows_to_integers(x):
    """Each row of a float32 array as 16-bit integers with its own scale."""
    top = np.max(np.abs(x), axis=-1, keepdims=True)
    scale = np.where(top == 0, F32(1), top / F32(TOP)).astype(F32)
    return np.rint(x / scale).astype(np.int64), scale[..., 0]


def row_sums(form, a):
    """Exact 64-bit row sums Y for integer input `a`."""
    a = a.reshape(-1, form["per_block"])
    out = (form["D"] * np.einsum("rbj,bj->rb", form["W"], a, dtype=np.int64, casting="unsafe")).sum(axis=1)
    if "L" in form:
        out -= (form["E"] * np.einsum("rbj,bj->rb", form["L"], a, dtype=np.int64, casting="unsafe")).sum(axis=1)
    return out


def from_sum(value, scale):
    """Rule 4: an integer sum and its scale as float32."""
    return (value.astype(np.float64) * (np.float64(scale) / 2 ** SCALE_BITS)).astype(F32)


class Machine(Reference):
    def __init__(self, file):
        super().__init__(file, cache_half=False)
        # Rotation rates: one correctly rounded power, then repeated float32 multiplication.
        base = file.metadata.get(f"{self.arch}.rope.freq_base", 10000.0)
        ratio = rounded_power(F32(base), -2, self.head_dim)
        self.rotation_steps = np.ones(self.head_dim // 2, F32)
        for index in range(1, len(self.rotation_steps)):
            self.rotation_steps[index] = self.rotation_steps[index - 1] * ratio
        self.inverse_root = F32(1) / np.sqrt(F32(self.head_dim))

    def reset(self):
        self.position = 0
        self.memory = [{"k": [], "ks": [], "v": [], "vs": []} for _ in range(self.layers)]

    def _matrix(self, file, name):
        shape, kind, _, _ = file.tensors[name]
        if len(shape) != 2 or reader.TYPES[kind][0] in ("F32", "F16"):
            raise ValueError(f"{name} is not stored as integers; the machine cannot multiply by it")
        return integer_form(file.raw(name), kind, shape)

    def _times(self, matrix, x):
        a, scale = to_integers(x)
        return from_sum(row_sums(matrix, a), scale)

    def _norm(self, x, gain):
        mean = total(x * x) / F32(len(x))
        return (x * (F32(1) / np.sqrt(mean + self.eps))) * gain

    def _turn(self, x, cos, sin):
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
        heads, shared, dim = self.heads, self.kv_heads, self.head_dim
        group = heads // shared
        angle = F32(self.position) * self.rotation_steps
        cos, sin = rounded("cos", angle), rounded("sin", angle)
        x = self.embed[token].astype(F32)
        for w, memory in zip(self.blocks, self.memory):
            h = self._norm(x, w["attn_norm"])
            q = self._turn((self._times(w["q"], h) + w["qb"]).reshape(heads, dim), cos, sin)
            k = self._turn((self._times(w["k"], h) + w["kb"]).reshape(shared, dim), cos, sin)
            v = (self._times(w["v"], h) + w["vb"]).reshape(shared, dim)
            (qi, qs), (ki, ks), (vi, vs) = rows_to_integers(q), rows_to_integers(k), rows_to_integers(v)
            for key, value in (("k", ki), ("ks", ks), ("v", vi), ("vs", vs)):
                memory[key].append(value)
            keys, key_scale = np.stack(memory["k"]), np.stack(memory["ks"])        # (time, head, dim), (time, head)
            values, value_scale = np.stack(memory["v"]), np.stack(memory["vs"])
            dots = np.einsum("kgd,tkd->kgt", qi.reshape(shared, group, dim), keys)   # exact
            score = ((dots.astype(F32) * qs.reshape(shared, group, 1)) * key_scale.T[:, None, :]) * self.inverse_root
            raised = rounded("exp", score - score.max(axis=2, keepdims=True))
            weight = raised / total(raised, axis=2)[..., None]
            ci, cs = rows_to_integers(weight * value_scale.T[:, None, :])
            mixed = np.einsum("kgt,tkd->kgd", ci, values).astype(F32) * cs[..., None]  # exact sum, then scale
            x = (x + self._times(w["o"], mixed.reshape(self.width))) + w["ob"]
            h = self._norm(x, w["ffn_norm"])
            gate, up = self._times(w["gate"], h), self._times(w["up"], h)
            with np.errstate(over="ignore"):
                hidden = (gate / (F32(1) + rounded("exp", -gate))) * up
            x = x + self._times(w["down"], hidden)
        self.position += 1
        return self._times(self.out, self._norm(x, self.out_norm))
