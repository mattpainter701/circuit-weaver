"""Memory traffic of a GGUF model: what a chip must read to produce one token.

Every weight matrix is read once per token. The embedding table is the
exception: one row is looked up, unless the file reuses it as the output
matrix. The bytes per token times the token rate is the read rate the weight
memory has to sustain, before any compute is considered. Reads only the
file's header and tensor table.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reader  # noqa: E402


def budget(path, rate=100.0):
    file = reader.File(path)
    arch = file.metadata["general.architecture"]
    tied = "output.weight" not in file.tensors
    per_token = weights = stored = 0
    kinds = {}
    for name, (shape, _, _, size) in file.tensors.items():
        count = 1
        for extent in shape:
            count *= extent
        stored += size
        kinds[file.kind(name)] = kinds.get(file.kind(name), 0) + size
        if name == "token_embd.weight" and not tied:
            per_token += size // shape[0]  # one row
            continue
        per_token += size
        weights += count
    return {
        "file": Path(path).name[:19],
        "name": file.metadata.get("general.name"),
        "architecture": arch,
        "layers": int(file.metadata[f"{arch}.block_count"]),
        "width": int(file.metadata[f"{arch}.embedding_length"]),
        "weights_read_per_token": weights,
        "bits_per_weight": round(8 * per_token / weights, 3),
        "megabytes_stored": round(stored / 1e6, 1),
        "megabytes_read_per_token": round(per_token / 1e6, 1),
        "gigabytes_per_second_at_rate": round(per_token * rate / 1e9, 2),
        "rate": rate,
        "megabytes_by_encoding": {kind: round(size / 1e6, 1) for kind, size in sorted(kinds.items())},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--rate", type=float, default=100.0, help="target tokens per second")
    args = parser.parse_args()
    for path in args.files:
        print(json.dumps(budget(path, args.rate), indent=1))
