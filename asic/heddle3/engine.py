"""Engine model: the integer machine arranged as hardware units, with its work counted.

`machine.py` fixes every result. This file fixes how a chip would produce
them, and what that costs:

- `Engine` runs a model through the units a chip would have: a block decoder,
  narrow multipliers (8-bit code by 16-bit input), wide multipliers (16 by 16,
  for attention), per-block scale multipliers and a float datapath. Its output
  must equal `Machine`'s bit for bit. It counts every byte read and every
  operation performed.
- `predict` gives the same counts from a file's header alone, so a model too
  large to run here can still be sized.
- `timing` turns counts into seconds per token for a stated design: clock,
  number of multipliers, memory rate and float datapath width.

The timing is a first-order model. Phases run one after another, each at the
rate of its slowest resource. Pipeline start-up, control and memory protocol
overhead are not modelled, so real speed will be lower.
"""
import argparse
import collections
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reader  # noqa: E402
from machine import F32, SUM_LANES, TOP, Machine, from_sum, rounded, rows_to_integers, to_integers, total  # noqa: E402

# encoding -> groups per block, values per group, largest |code|, largest |group scale|, has a per-group minimum
LAYOUT = {
    "Q4_0": (1, 32, 8, None, False),
    "Q5_0": (1, 32, 16, None, False),
    "Q8_0": (1, 32, 128, None, False),
    "Q4_K": (8, 32, 15, 63, True),
    "Q5_K": (8, 32, 31, 63, True),
    "Q6_K": (16, 16, 32, 128, False),
}
MINIMUM_TOP = 63  # largest per-group minimum code
# What one design can do. Every figure here is an assumption to be replaced by a design study.
DESIGN = {
    "clock": 250e6,          # cycles per second
    "multipliers": 12800,    # narrow multipliers, each one product per cycle; a wide product takes two
    "memory": 512e9,         # bytes per second from the DRAM: eight GDDR6 devices at 16 Gbps, raw
    "float_lanes": 128,      # values per cycle through the float datapath
    "add_latency": 2,        # cycles for one float32 addition; sets the pace of the running totals in a sum
}


def register_bits(name):
    """Signed register widths that hold the largest value each integer stage can reach."""
    groups, per, code, scale, minimum = LAYOUT[name]
    group = per * code * TOP
    bits = {"group_sum": group, "block_sum": groups * (scale or 1) * group}
    if minimum:
        bits["minimum_sum"] = groups * MINIMUM_TOP * per * TOP
    return {key: int(value).bit_length() + 1 for key, value in bits.items()}


def scaled(step):
    """A half-precision scale times 2**24, exactly: an 11-bit significand shifted left."""
    bits = step.astype(np.float16).view(np.uint16).astype(np.int64)
    exponent, fraction = (bits >> 10) & 31, bits & 1023
    if (exponent == 31).any():
        raise ValueError("a block scale is not a finite number")
    significand = np.where(exponent > 0, fraction + 1024, fraction)
    return np.where(bits >> 15, -significand, significand) << np.maximum(exponent - 1, 0)


def tables(raw, kind, shape):
    """One weight matrix as the engine holds it: the file's own fields, row by row."""
    rows, cols = shape
    name = reader.TYPES[kind][0]
    groups, per, _, scale, minimum = LAYOUT[name]
    if cols % (groups * per):
        raise ValueError("matrix rows do not fall on block boundaries")
    blocks = cols // (groups * per)
    p = reader.parts(raw, kind)
    out = {"name": name, "rows": rows, "cols": cols, "blocks": blocks, "bytes": len(raw),
           "code": p["value"].astype(np.int8).reshape(rows, blocks, groups, per),
           "D": scaled(p["step"]).reshape(rows, blocks)}
    size = np.abs(out["code"]).sum(axis=3, dtype=np.float64)
    if scale:
        out["scale"] = p["scale"].reshape(rows, blocks, groups)
        size = size * np.abs(out["scale"])
    bound = size.sum(axis=2) * np.abs(out["D"])
    if minimum:
        out["low"] = p["low"].reshape(rows, blocks, groups)
        out["E"] = scaled(p["floor"]).reshape(rows, blocks)
        bound = bound + out["low"].sum(axis=2, dtype=np.float64) * per * np.abs(out["E"])
    # Largest value any row sum can reach must fit the 64-bit accumulator.
    if bound.sum(axis=1).max() * TOP >= 2.0 ** 62:
        raise ValueError("row sum could overflow 64 bits")
    return out


def sums(matrix, a, peak=None):
    """Row sums Y for integer input `a`, stage by stage as the units compute them.

    `peak`, when given, receives the largest magnitude seen at each stage.
    """
    groups, per = matrix["code"].shape[2:]
    a = a.reshape(matrix["blocks"], groups, per)
    # Narrow multipliers: each group's codes times its inputs, added up.
    group = np.einsum("rbgj,bgj->rbg", matrix["code"], a, dtype=np.int64, casting="unsafe")
    # Group scale, then the block's sum.
    block = (group * matrix["scale"]).sum(axis=2) if "scale" in matrix else group.sum(axis=2)
    out = (matrix["D"] * block).sum(axis=1)
    seen = {"group_sum": group, "block_sum": block}
    if "low" in matrix:
        # Every value in a group shares one minimum, so this needs only each group's input total.
        minimum = (matrix["low"] * a.sum(axis=2)).sum(axis=2)
        out -= (matrix["E"] * minimum).sum(axis=1)
        seen["minimum_sum"] = minimum
    if peak is not None:
        for key, value in seen.items():
            peak[key] = max(peak.get(key, 0), int(np.abs(value).max()))
    return out


def product_work(name, rows, cols, size):
    """Counts for one matrix product."""
    groups, per, _, scale, minimum = LAYOUT[name]
    blocks = rows * cols // (groups * per)
    return collections.Counter({
        "weight_bytes": size, "narrow": rows * cols,
        "group_products": blocks * groups * (bool(scale) + minimum),
        "block_products": blocks * (1 + minimum),
        "scale": rows,  # rule 4: integer sum to float
    })


def integers_work(size, rows=1):
    """Counts for turning `size` floats into 16-bit integers with `rows` scales."""
    return collections.Counter({"compare": size, "div": size + rows, "convert": size, "passes": size})


def sum_steps(count):
    """Additions one after another in a sum of `count` values: along a running total, then across the totals."""
    return -(-count // SUM_LANES) + SUM_LANES - 1


def norm_work(width):
    return collections.Counter({"mul": 3 * width, "add": width + SUM_LANES, "div": 2, "sqrt": 1,
                                "passes": 2 * width, "chain": sum_steps(width)})


def describe(file):
    """Sizes of a model, read from the file's header and tensor table only."""
    meta, arch = file.metadata, file.metadata["general.architecture"]
    width = int(meta[f"{arch}.embedding_length"])
    heads = int(meta[f"{arch}.attention.head_count"])
    layers = int(meta[f"{arch}.block_count"])
    out = {"architecture": arch, "layers": layers, "width": width, "heads": heads,
           "kv_heads": int(meta.get(f"{arch}.attention.head_count_kv", heads)), "head_dim": width // heads,
           "context": int(meta[f"{arch}.context_length"]),
           "hidden": file.tensors["blk.0.ffn_gate.weight"][0][0], "vocabulary": file.tensors["token_embd.weight"][0][0]}
    names = [f"blk.{n}.{part}.weight" for n in range(layers)
             for part in ("attn_q", "attn_k", "attn_v", "attn_output", "ffn_gate", "ffn_up", "ffn_down")]
    names.append("output.weight" if "output.weight" in file.tensors else "token_embd.weight")
    out["matrices"] = [(file.kind(name), *file.tensors[name][0], file.tensors[name][3]) for name in names]
    out["bias_values"] = sum(file.tensors[f"blk.{n}.{part}.bias"][0][0] for n in range(layers)
                             for part in ("attn_q", "attn_k", "attn_v", "attn_output")
                             if f"blk.{n}.{part}.bias" in file.tensors)
    return out


def predict(shape, position):
    """Counts for the token at `position` (0 is the first), without running anything."""
    layers, width, heads, shared, dim, hidden = (shape[key] for key in
                                                 ("layers", "width", "heads", "kv_heads", "head_dim", "hidden"))
    time, narrow = position + 1, shared * dim
    pairs = heads * time  # one score per head per remembered position
    work = collections.Counter({"mul": dim // 2, "sincos": dim, "passes": dim // 2, "add": shape["bias_values"]})
    for name, rows, cols, size in shape["matrices"]:
        work += product_work(name, rows, cols, size)
    cache = 2 * (narrow * 2 + shared * 4)  # keys and values at 16 bits, one float32 scale per head each
    layer = collections.Counter({
        # rotate queries and keys
        "mul": 2 * (width + narrow), "add": width + narrow, "passes": width + narrow,
        "cache_write": cache, "cache_read": time * cache, "wide": 2 * pairs * dim,
    })
    # scores, exponentials, weights; the mix back to floats; the two residual additions; the gated product
    layer += collections.Counter({"convert": pairs + width, "mul": 4 * pairs + width, "compare": pairs,
                                  "add": 2 * pairs + heads * (SUM_LANES - 1), "exp": pairs, "div": pairs,
                                  "head_chain": heads * sum_steps(time), "passes": 3 * pairs + width})
    layer += collections.Counter({"add": 2 * width, "passes": 2 * width})
    layer += collections.Counter({"exp": hidden, "add": hidden, "div": hidden, "mul": hidden, "passes": hidden})
    for size, rows in ((width, 1), (width, heads), (narrow, shared), (narrow, shared), (pairs, heads),
                       (width, 1), (width, 1), (hidden, 1)):
        layer += integers_work(size, rows)
    layer += norm_work(width) + norm_work(width)
    for key, value in layer.items():
        work[key] += layers * value
    return work + norm_work(width) + integers_work(width)


def scratch_bytes(shape, context):
    """On-chip working memory: the largest vectors alive at once, and attention's per-position rows."""
    vectors = 4 * shape["width"] + 2 * 4 * shape["hidden"] + 2 * shape["hidden"]  # x; gate and up; integer input
    return {"vectors": vectors, "attention_rows": shape["heads"] * context * (4 + 2),  # scores, integer weights
            "logits": 4 * shape["vocabulary"]}


def cache_bytes(shape, context):
    """DRAM taken by remembered keys and values at a full context."""
    return shape["layers"] * context * 2 * (shape["kv_heads"] * shape["head_dim"] * 2 + shape["kv_heads"] * 4)


def timing(work, design=DESIGN):
    """Seconds for one token, by phase, for a design."""
    products = design["multipliers"] * design["clock"]
    out = {"weights": max(work["weight_bytes"] / design["memory"], work["narrow"] / products),
           "attention": max(work["cache_read"] / design["memory"], 2 * work["wide"] / products),
           "float": work["passes"] / (design["float_lanes"] * design["clock"]),
           # A normalization is one sum. Attention has one per head; each needs SUM_LANES adders of the datapath.
           "sums": (work["chain"] + work["head_chain"] / max(1, design["float_lanes"] // SUM_LANES))
           * design["add_latency"] / design["clock"]}
    out["total"] = sum(out.values())
    return out


class Engine(Machine):
    """`Machine`, computed through the engine's units. `work` holds running totals."""

    def __init__(self, file):
        self.work, self.peak = collections.Counter(), {}
        super().__init__(file)

    def _matrix(self, file, name):
        shape, kind, _, _ = file.tensors[name]
        if len(shape) != 2 or reader.TYPES[kind][0] not in LAYOUT:
            raise ValueError(f"{name} is not stored as integers; the engine cannot multiply by it")
        return tables(file.raw(name), kind, shape)

    def _count(self, kind, value, passes=False):
        self.work[kind] += np.size(value)
        if passes:
            self.work["passes"] += np.size(value)
        return value

    def _integers(self, x, rows=False):
        """Floats to 16-bit integers: one scale for the vector, or one per row."""
        self.work += integers_work(x.size, x.size // x.shape[-1] if rows else 1)
        return rows_to_integers(x) if rows else to_integers(x)

    def _product(self, matrix, a, scale):
        self.work += product_work(matrix["name"], matrix["rows"], matrix["cols"], matrix["bytes"])
        peak = self.peak.setdefault(matrix["name"], {})
        return from_sum(sums(matrix, a, peak), scale)

    def _times(self, matrix, x):
        return self._product(matrix, *self._integers(x))

    def _bias(self, x, bias):
        # A missing bias is the scalar zero. Adding it is kept so the bits match; it needs no adder.
        if np.ndim(bias):
            self.work["add"] += x.size
        return x + bias

    def _norm(self, x, gain):
        self.work += norm_work(len(x))
        return super()._norm(x, gain)

    def _turn(self, x, cos, sin):
        self.work += collections.Counter({"mul": 2 * x.size, "add": x.size, "passes": x.size})
        return super()._turn(x, cos, sin)

    def step(self, token):
        """Consume one token and return the logits for the next one."""
        if self.position >= self.context:
            raise RuntimeError("context is full")
        count, heads, shared, dim = self._count, self.heads, self.kv_heads, self.head_dim
        group = heads // shared
        angle = count("mul", F32(self.position) * self.rotation_steps, passes=True)
        cos, sin = count("sincos", rounded("cos", angle)), count("sincos", rounded("sin", angle))
        x = self.embed[token].astype(F32)
        for w, memory in zip(self.blocks, self.memory):
            a, s = self._integers(self._norm(x, w["attn_norm"]))  # one rounding feeds all three products
            q = self._turn(self._bias(self._product(w["q"], a, s), w["qb"]).reshape(heads, dim), cos, sin)
            k = self._turn(self._bias(self._product(w["k"], a, s), w["kb"]).reshape(shared, dim), cos, sin)
            v = self._bias(self._product(w["v"], a, s), w["vb"]).reshape(shared, dim)
            (qi, qs), (ki, ks) = self._integers(q, rows=True), self._integers(k, rows=True)
            vi, vs = self._integers(v, rows=True)
            for key, value in (("k", ki), ("ks", ks), ("v", vi), ("vs", vs)):
                memory[key].append(value)
            self.work["cache_write"] += 2 * (ki.size + vi.size) + 4 * (ks.size + vs.size)
            keys, key_scale = np.stack(memory["k"]), np.stack(memory["ks"])
            values, value_scale = np.stack(memory["v"]), np.stack(memory["vs"])
            self.work["cache_read"] += 2 * (keys.size + values.size) + 4 * (key_scale.size + value_scale.size)
            # Wide multipliers: every query against every remembered key.
            dots = np.einsum("kgd,tkd->kgt", qi.reshape(shared, group, dim), keys)
            self.work["wide"] += dots.size * dim
            score = count("convert", dots.astype(F32), passes=True)
            score = count("mul", score * qs.reshape(shared, group, 1))
            score = count("mul", count("mul", score * key_scale.T[:, None, :]) * self.inverse_root)
            best = count("compare", score).max(axis=2, keepdims=True)
            raised = count("exp", rounded("exp", count("add", score - best)), passes=True)
            self.work["add"] += raised.size + heads * (SUM_LANES - 1)   # each head's sum
            self.work["head_chain"] += heads * sum_steps(self.position + 1)
            weight = count("div", raised / total(raised, axis=2)[..., None], passes=True)
            ci, cs = self._integers(count("mul", weight * value_scale.T[:, None, :]), rows=True)
            # Wide multipliers again: integer weights against remembered values.
            mixed = np.einsum("kgt,tkd->kgd", ci, values)
            self.work["wide"] += ci.size * dim
            mixed = count("mul", count("convert", mixed.astype(F32), passes=True) * cs[..., None])
            x = self._bias(count("add", x + self._times(w["o"], mixed.reshape(self.width)), passes=True), w["ob"])
            a, s = self._integers(self._norm(x, w["ffn_norm"]))  # one rounding feeds both products
            gate, up = self._product(w["gate"], a, s), self._product(w["up"], a, s)
            with np.errstate(over="ignore"):
                raised = count("add", F32(1) + count("exp", rounded("exp", -gate)))
            hidden = count("mul", count("div", gate / raised, passes=True) * up)
            x = count("add", x + self._times(w["down"], hidden), passes=True)
        self.position += 1
        return self._times(self.out, self._norm(x, self.out_norm))


def report(path, contexts, design=DESIGN, rate=100.0):
    """Work and timing for a model file at several context fills, from its header."""
    shape = describe(reader.File(path))
    out = {"file": Path(path).name[:19], "design": design,
           "model": {key: value for key, value in shape.items() if key != "matrices"},
           "register_bits": {name: register_bits(name) for name in sorted({m[0] for m in shape["matrices"]})},
           "contexts": []}
    for context in contexts:
        work = predict(shape, context - 1)
        seconds = timing(work, design)
        out["contexts"].append({
            "tokens_remembered": context,
            "work_per_token": dict(sorted(work.items())),
            "milliseconds": {key: round(1e3 * value, 3) for key, value in seconds.items()},
            "tokens_per_second": round(1 / seconds["total"], 1),
            "share_of_time_reading_weights": round(seconds["weights"] / seconds["total"], 3),
            f"multipliers_busy_at_{rate:g}_per_second":
                round((work["narrow"] + 2 * work["wide"]) * rate / design["clock"]),
            "cache_megabytes": round(cache_bytes(shape, context) / 1e6, 1),
            "scratch_kilobytes": {key: round(value / 1e3, 1) for key, value in scratch_bytes(shape, context).items()},
        })
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", type=Path)
    parser.add_argument("--context", type=int, nargs="+", default=[1, 2048, 8192, 32768],
                        help="tokens remembered, including the one being computed")
    for key, value in DESIGN.items():
        parser.add_argument("--" + key.replace("_", "-"), type=float, default=value)
    args = parser.parse_args()
    chosen = {key: getattr(args, key) for key in DESIGN}
    print(json.dumps(report(args.file, args.context, chosen), indent=1))
