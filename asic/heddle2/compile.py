"""Turn an integer model description into a Heddle 2 image.

The model file lists a decoder-only transformer with ternary weight matrices.
This module lays out activation memory, packs the weights and emits the
program that the machine runs for each token. A larger model produces a longer
weight section and different operand values; the instruction set is unchanged.
Only the Python standard library is used.
"""
import argparse
import json
from pathlib import Path

import vm

HERE = Path(__file__).resolve().parent
MODEL = HERE / "model.json"
LANES = 8


def load(path=MODEL):
    return json.loads(Path(path).read_text())


def matrix(text, rows, cols):
    """Decode a matrix stored as one character per weight: '+', '-' or '0'."""
    if len(text) != rows * cols or set(text) - set("+-0"):
        raise ValueError("malformed ternary matrix")
    return [[{"+": 1, "-": -1, "0": 0}[char] for char in text[r * cols:(r + 1) * cols]] for r in range(rows)]


class Builder:
    def __init__(self, lanes):
        self.lanes, self.program, self.weights = lanes, [], [0]  # weight word 0 is reserved as "no table"

    def emit(self, op, dst=0, a=0, b=0, n1=0, n2=0, n3=0, flag=0, imm=0):
        self.program += [op | flag << 8 | (imm & 0xFFFF) << 16, dst, a, b, 0, n1, n2, n3]

    def trits(self, rows):
        """Append a ternary matrix and return its weight-word address."""
        at = len(self.weights)
        for row in rows:
            if len(row) % self.lanes:
                raise ValueError("matrix width must be a whole number of words")
            for start in range(0, len(row), self.lanes):
                self.weights.append(sum((1 if t > 0 else 3 if t < 0 else 0) << 2 * k
                                        for k, t in enumerate(row[start:start + self.lanes])))
        return at

    def table(self, values):
        """Append signed bytes, four weight words per activation word, and return the address."""
        at, per_word = len(self.weights), self.lanes // 4
        if len(values) % self.lanes:
            raise ValueError("table length must be a whole number of activation words")
        for start in range(0, len(values), per_word):
            self.weights.append(sum((v & 0xFF) << 8 * k for k, v in enumerate(values[start:start + per_word])))
        return at


def build(model):
    """Return (image, activation memory map) for a model description."""
    lanes = LANES
    vocab, context, width, heads, hidden = (model[key] for key in ("vocab", "context", "width", "heads", "hidden"))
    for size in (vocab, context, width, hidden, width // heads):
        if size % lanes:
            raise ValueError("every dimension must be a multiple of the lane count")
    d, t, f, v, dh = width // lanes, context // lanes, hidden // lanes, vocab // lanes, width // heads // lanes
    names = [("x", d), ("h", d), ("q", d), ("k", d), ("v", d), ("o", d), ("tmp", d), ("u", f), ("score", t),
             ("weight", t), ("logit", v)]
    names += [(f"{kind}{layer}", context * d) for layer in range(len(model["layers"])) for kind in ("keys", "values")]
    at, addr = 0, {}
    for name, words in names:
        addr[name], at = at, at + words
    out = Builder(lanes)

    def linear(dst, src, name, layer, rows, cols, relu=0):
        where = out.trits(matrix(layer[name], rows, cols))
        out.emit(vm.MATVEC, addr[dst], addr[src], where, rows, cols // lanes, flag=relu, imm=layer["shift"][name])

    def norm(adjust):
        out.emit(vm.SUM, a=addr["x"], n1=d, flag=1)
        out.emit(vm.RSQRT, imm=adjust)
        out.emit(vm.SCALE, addr["h"], addr["x"], n1=d)

    out.emit(vm.EMBED, addr["x"], out.table(model["token_table"]), n1=d)
    out.emit(vm.EMBED, addr["tmp"], out.table(model["position_table"]), n1=d, flag=1)
    out.emit(vm.ADD, addr["x"], addr["x"], addr["tmp"], n1=d)
    for number, layer in enumerate(model["layers"]):
        norm(model["norm_adjust"])
        for dst, name in (("q", "query"), ("k", "key"), ("v", "value")):
            linear(dst, "h", name, layer, width, width)
        out.emit(vm.COPY, addr[f"keys{number}"], addr["k"], n1=d, n2=d, flag=1)
        out.emit(vm.COPY, addr[f"values{number}"], addr["v"], n1=d, n2=d, flag=1)
        for head in range(heads):
            out.emit(vm.DOT, addr["score"], addr["q"] + head * dh, addr[f"keys{number}"] + head * dh,
                     n1=dh, n2=context, n3=d, imm=layer["shift"]["score"])
            out.emit(vm.EXPW, addr["weight"], addr["score"], n1=context)
            out.emit(vm.SUM, a=addr["weight"], n1=t)
            out.emit(vm.RECIP)
            out.emit(vm.SCALE, addr["weight"], addr["weight"], n1=t)
            out.emit(vm.MIX, addr["o"] + head * dh, addr["weight"], addr[f"values{number}"] + head * dh,
                     n1=dh, n2=context, n3=d, imm=7)
        linear("tmp", "o", "project", layer, width, width)
        out.emit(vm.ADD, addr["x"], addr["x"], addr["tmp"], n1=d)
        norm(model["norm_adjust"])
        linear("u", "h", "expand", layer, hidden, width, relu=1)
        linear("tmp", "u", "reduce", layer, width, hidden)
        out.emit(vm.ADD, addr["x"], addr["x"], addr["tmp"], n1=d)
    norm(model["norm_adjust"])
    linear("logit", "h", "matrix", model["output"], vocab, width)
    out.emit(vm.OUT, a=addr["logit"], b=out.table(model["sampler"]), n1=vocab)
    out.emit(vm.END)
    return vm.Image(lanes, out.program, out.weights, at, vocab, context), addr


def counts(model):
    """(ternary weights, table bytes) in a model description."""
    w, f = model["width"], model["hidden"]
    ternary = len(model["layers"]) * (4 * w * w + 2 * w * f) + model["vocab"] * w
    return ternary, len(model["token_table"]) + len(model["position_table"]) + len(model["sampler"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="image file to write")
    parser.add_argument("--model", type=Path, default=MODEL)
    args = parser.parse_args()
    image, _ = build(load(args.model))
    args.output.write_bytes(image.pack())
    print(f"{len(image.program) // 8} instructions, {len(image.weights)} weight words, "
          f"{image.a_words} activation words")
