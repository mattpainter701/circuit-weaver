"""The reference and the integer machine with matrix products on a graphics card.

A 7B model does not fit in ordinary memory as floats. Here each weight matrix
stays on the card as the small integers stored in the file, one byte per
weight, and is expanded a slice at a time when it is used. The arithmetic is
that of `model.py` and `machine.py`; only where it runs differs. Everything
between matrix products still runs in NumPy. Needs PyTorch with CUDA.
"""
import numpy as np
import reader
import torch
from machine import SCALE_BITS, Machine, from_sum, to_integers
from model import Reference

F32 = np.float32
DEVICE = "cuda"
SLICE = 48_000_000  # weights expanded at once


def load(file, name):
    """Move one matrix to the card as stored integers and scales."""
    shape, kind, _, _ = file.tensors[name]
    if reader.TYPES[kind][0] in ("F32", "F16"):
        return {"float": torch.from_numpy(file.tensor(name)).to(DEVICE), "rows": shape[0]}
    p = reader.parts(file.raw(name), kind)
    groups, per_group = p["value"].shape[1:]
    if shape[1] % (groups * per_group):
        raise ValueError("matrix rows do not fall on block boundaries")
    blocks = shape[1] // (groups * per_group)
    out = {"rows": shape[0], "blocks": blocks, "value": torch.from_numpy(p["value"].astype(np.int8)).to(DEVICE)}
    for key in ("step", "floor", "scale", "low"):
        if key in p:
            out[key] = torch.from_numpy(p[key]).to(DEVICE)
    return out


def chunks(matrix):
    """Row ranges small enough to expand, with the matching block ranges."""
    cols = matrix["value"][0].numel() * matrix["blocks"]
    rows = max(1, SLICE // cols)
    for start in range(0, matrix["rows"], rows):
        stop = min(matrix["rows"], start + rows)
        yield slice(start * matrix["blocks"], stop * matrix["blocks"]), stop - start


class GpuReference(Reference):
    """Float32 products, weights decoded exactly as `reader.dequantize` decodes them."""

    def _matrix(self, file, name):
        return load(file, name)

    def _times(self, matrix, x):
        v = torch.from_numpy(self._quantize(x).astype(F32)).to(DEVICE)
        if "float" in matrix:
            return (matrix["float"] @ v).cpu().numpy()
        out = []
        for part, rows in chunks(matrix):
            value = matrix["value"][part].float()
            if "scale" in matrix:
                weights = (matrix["step"][part] * matrix["scale"][part].float())[:, :, None] * value
            else:
                weights = matrix["step"][part][:, :, None] * value
            if "floor" in matrix:
                weights = weights - (matrix["floor"][part] * matrix["low"][part].float())[:, :, None]
            out.append(weights.reshape(rows, -1) @ v)
        return torch.cat(out).cpu().numpy()


class GpuMachine(Machine):
    """Exact integer products. Block sums stay below 2**53, so float64 holds them exactly."""

    def _matrix(self, file, name):
        matrix = load(file, name)
        if "float" in matrix:
            raise ValueError(f"{name} is not stored as integers; the machine cannot multiply by it")
        for key, scaled in (("step", "D"), ("floor", "E")):
            if key in matrix:
                if not torch.isfinite(matrix[key]).all():
                    raise ValueError("a block scale is not a finite number")
                matrix[scaled] = torch.round(matrix[key].double() * 2 ** SCALE_BITS).long()
        # Largest value any row sum can reach must fit the 64-bit accumulator.
        size = matrix["value"].abs().sum(dim=2, dtype=torch.float64)
        if "scale" in matrix:
            size = size * matrix["scale"].abs().double()
        bound = size.sum(dim=1) * matrix["D"].abs().double().flatten()
        if "floor" in matrix:
            per_group = matrix["value"].shape[2]
            bound = bound + matrix["low"].double().sum(dim=1) * per_group * matrix["E"].abs().double().flatten()
        if bound.reshape(matrix["rows"], -1).sum(dim=1).max().item() * 32767 >= 2.0 ** 62:
            raise ValueError("row sum could overflow 64 bits")
        return matrix

    def _times(self, matrix, x):
        a, scale = to_integers(x)
        a = torch.from_numpy(a).to(DEVICE).double().reshape(matrix["blocks"], -1)
        out = []
        for part, rows in chunks(matrix):
            value = matrix["value"][part].double()
            if "scale" in matrix:
                value = value * matrix["scale"][part].double()[:, :, None]
            sums = torch.einsum("rbj,bj->rb", value.reshape(rows, matrix["blocks"], -1), a)
            total = (matrix["D"][part].reshape(rows, -1) * sums.long()).sum(dim=1)
            if "floor" in matrix:
                # every value in a group shares one minimum, so the second sum needs only group totals
                grouped = a.reshape(matrix["blocks"], matrix["low"].shape[1], -1).sum(dim=2)
                lows = (matrix["low"][part].double().reshape(rows, matrix["blocks"], -1) * grouped).sum(dim=2)
                total = total - (matrix["E"][part].reshape(rows, -1) * lows.long()).sum(dim=1)
            out.append(total)
        return from_sum(torch.cat(out).cpu().numpy(), scale)
