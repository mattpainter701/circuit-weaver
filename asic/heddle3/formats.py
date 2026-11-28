"""How narrow can a chip's activations be before a real model's output changes?

Runs the float reference and integer-datapath variants over the same text and
reports, for each variant, how its predictions differ from the float ones and
what it does to the model's own score on that text. Needs no Ollama server.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reader  # noqa: E402
from model import Reference, log_softmax  # noqa: E402
from tokenizer import Tokenizer  # noqa: E402

# (label, activation bits, values per scale; None means one scale for the whole vector)
VARIANTS = [("16-bit, one scale per vector", 16, None), ("12-bit, one scale per vector", 12, None),
            ("8-bit, one scale per 32 values", 8, 32), ("8-bit, one scale per vector", 8, None),
            ("6-bit, one scale per vector", 6, None)]


def score(file, ids, bits, block):
    """Log-probabilities at every position, shape (positions, vocabulary)."""
    model = Reference(file, bits, activation_block=block)
    return np.stack([log_softmax(model.step(token)) for token in ids[:-1]])


def run(path, text, limit):
    file = reader.File(path)
    ids = Tokenizer(file.metadata).encode(text)[:limit]
    target = np.array(ids[1:])
    rows = np.arange(len(target))
    base = score(file, ids, None, None)
    base_bits = float(-base[rows, target].mean() / np.log(2))
    results = [{"variant": "float32", "bits_per_token": round(base_bits, 4)}]
    top = base.argmax(axis=1)
    for label, bits, block in VARIANTS:
        got = score(file, ids, bits, block)
        divergence = (np.exp(base) * (base - got)).sum(axis=1)  # KL(float || variant) per position
        results.append({
            "variant": label,
            "bits_per_token": round(float(-got[rows, target].mean() / np.log(2)), 4),
            "same_top_choice": f"{int((got.argmax(axis=1) == top).sum())}/{len(top)}",
            "mean_divergence_nats": float(f"{divergence.mean():.3g}"),
            "worst_logprob_shift_of_top_choice": float(f"{np.abs(got[rows, top] - base[rows, top]).max():.3g}"),
        })
    return {"file": Path(path).name[:19], "tokens": len(ids), "results": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="GGUF model file")
    parser.add_argument("text", type=Path, help="UTF-8 text to score")
    parser.add_argument("--tokens", type=int, default=400)
    args = parser.parse_args()
    print(json.dumps(run(args.file, args.text.read_text(encoding="utf-8"), args.tokens), indent=1))
