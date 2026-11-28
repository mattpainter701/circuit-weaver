"""Integer machine, stage 1: every weight-matrix product computed exactly.

Matrix products are where a chip spends its time and its memory traffic. Here
each one is done in integers taken straight from the model file:

    input   x  ->  16-bit integers a with one scale s        (a = round(x / s))
    block      ->  I = sum(scale_g * value_j * a_j)   and   J = sum(low_g * a_j)
    row     Y  =   sum over blocks of  D * I - E * J         (64-bit integer)
    output     =   Y * s / 2**24

`value`, `scale` and `low` are the small integers stored in the file. D and E
are the file's half-precision block scales times 2**24, which makes them whole
numbers. Y is therefore exact, with no rounding and no dependence on the order
of addition, so hardware can be checked against it bit for bit.

Everything between matrix products (normalization, rotation, attention
weights, the activation function) is still the float32 reference. Giving those
exact definitions is the remaining part of stage 1.
"""
import numpy as np

import reader
from model import Reference

F32 = np.float32
ACTIVATION_BITS = 16
LIMIT = ACTIVATION_BITS - 1
SCALE_BITS = 24  # a half-precision number times 2**24 is always an integer


def integer_form(raw, kind, shape):
    """Per-row integer tables for one weight matrix: weights W, block scales D, and optional L, E."""
    rows, cols = shape
    p = reader.parts(raw, kind)
    per_block = p["value"].shape[1] * p["value"].shape[2]
    if cols % per_block:
        raise ValueError("matrix rows do not fall on block boundaries")
    blocks = cols // per_block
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
    if bound.sum(axis=1).max() * (2 ** LIMIT - 1) >= 2.0 ** 62:
        raise ValueError("row sum could overflow 64 bits")
    return form


def to_integers(x):
    """A float32 vector as 16-bit integers and their scale."""
    top = np.max(np.abs(x))
    scale = F32(1) if top == 0 else F32(top) / F32(2 ** LIMIT - 1)
    return np.rint(x / scale).astype(np.int64), scale


def row_sums(form, a):
    """Exact 64-bit row sums Y for integer input `a`."""
    a = a.reshape(-1, form["per_block"])
    total = (form["D"] * np.einsum("rbj,bj->rb", form["W"], a, dtype=np.int64, casting="unsafe")).sum(axis=1)
    if "L" in form:
        total -= (form["E"] * np.einsum("rbj,bj->rb", form["L"], a, dtype=np.int64, casting="unsafe")).sum(axis=1)
    return total


class Machine(Reference):
    """The reference with every matrix product replaced by the exact integer kernel."""

    def _matrix(self, file, name):
        shape, kind, _, _ = file.tensors[name]
        if len(shape) != 2 or reader.TYPES[kind][0] in ("F32", "F16"):
            raise ValueError(f"{name} is not stored as integers; the machine cannot multiply by it")
        return integer_form(file.raw(name), kind, shape)

    def _times(self, matrix, x):
        a, scale = to_integers(x)
        return (row_sums(matrix, a).astype(np.float64) * (np.float64(scale) / 2 ** SCALE_BITS)).astype(F32)
