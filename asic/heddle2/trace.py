"""Write memory images and the expected write trace for the engine testbench."""
import argparse
import random
from pathlib import Path

import compile as packer
import vm


def random_model(seed, vocab=16, context=8, width=16, heads=2, hidden=24, layers=1):
    """A small untrained model. The engine must run any valid image, not only the trained one."""
    rng = random.Random(seed)

    def trits(rows, cols):
        return "".join(rng.choice("+-00") for _ in range(rows * cols))

    def table(count, spread):
        return [rng.randint(-spread, spread) for _ in range(count)]

    shift = {"query": 2, "key": 2, "value": 2, "project": 2, "expand": 2, "reduce": 3, "score": 6}
    return {
        "schema": 1, "alphabet": "".join(chr(97 + i) for i in range(vocab)), "vocab": vocab, "context": context,
        "width": width, "heads": heads, "hidden": hidden, "norm_adjust": 0,
        "token_table": table(vocab * width, 100), "position_table": table(context * width, 60),
        "layers": [{"query": trits(width, width), "key": trits(width, width), "value": trits(width, width),
                    "project": trits(width, width), "expand": trits(hidden, width), "reduce": trits(width, hidden),
                    "shift": dict(shift)} for _ in range(layers)],
        "output": {"matrix": trits(vocab, width), "shift": {"matrix": 1}},
        "sampler": sorted(table(32, 40)),
    }


def write(output, model, tokens=48, seed=5):
    """Run requests on the reference machine and record every activation write and result.

    Record kinds in the trace: 0 activation write, 1 result, 2 clear, 3 a start that must be refused
    because the context is full.
    """
    image, _ = packer.build(model)
    trace, lines, requests = [], [], []
    machine = vm.Machine(image, trace, noise=True)
    rng = random.Random(seed)
    for number in range(tokens):
        if machine.full:
            requests.append("400")
            lines.append("3_0000_0000000000000000")
        if machine.full or number == 2 * tokens // 3 or rng.random() < 0.03:
            machine.clear()
            requests.append("200")
            lines.append("2_0000_0000000000000000")
        token = rng.randrange(image.vocab)
        sample = int(number >= tokens // 4 and rng.random() < 0.5)
        del trace[:]
        result = machine.step(token, bool(sample))
        requests.append(f"{sample << 8 | token:03x}")
        lines.extend(f"0_{word:04x}_{value:016x}" for word, value in trace)
        lines.append(f"1_0000_{result:016x}")
    (output / "p.hex").write_text("\n".join(f"{word:08x}" for word in image.program) + "\n")
    (output / "w.hex").write_text("\n".join(f"{word:04x}" for word in image.weights) + "\n")
    (output / "image.hex").write_text("\n".join(f"{byte:02x}" for byte in image.pack()) + "\n")
    (output / "requests.hex").write_text("\n".join(requests) + "\n")
    (output / "trace.hex").write_text("\n".join(line.replace("_", "") for line in lines) + "\n")
    (output / "tb_params.vh").write_text(
        f"`define TB_P_WORDS {len(image.program)}\n`define TB_W_WORDS {len(image.weights)}\n"
        f"`define TB_A_WORDS {image.a_words}\n`define TB_REQUESTS {len(requests)}\n`define TB_TRACE {len(lines)}\n"
        f"`define TB_CONTEXT {image.context}\n`define TB_SEED 31'h{image.seed:08x}\n"
        f"`define TB_IMAGE_BYTES {len(image.pack())}\n"
    )
    kinds = [line[0] for line in lines]
    return {"tokens": tokens, "writes": kinds.count("0"), "clears": kinds.count("2"), "refused": kinds.count("3"),
            "sampled": sum(1 for r in requests if r[0] == "1")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", type=Path, default=packer.MODEL)
    parser.add_argument("--random", type=int, metavar="SEED", help="use a small untrained model instead")
    parser.add_argument("--large", action="store_true", help="with --random: a byte-level model of 425,984 weights")
    parser.add_argument("--tokens", type=int, default=48)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    large = {"vocab": 256, "context": 64, "width": 128, "heads": 4, "hidden": 256, "layers": 3}
    chosen = (random_model(args.random, **(large if args.large else {})) if args.random is not None
              else packer.load(args.model))
    print(write(args.output, chosen, args.tokens))
