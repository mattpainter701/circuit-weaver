"""Train the Heddle 2 demonstration model and write `model.json`.

The network is a small decoder-only transformer with ternary weight matrices.
Its forward pass uses the reference machine's integer arithmetic exactly:
floor shifts, clamps, table-driven normalization and power-of-two attention
weights. Gradients pass straight through those steps. `--verify` replays
held-out text on the reference machine and requires identical outputs.

Needs PyTorch and NumPy. Training is not bit-reproducible across machines;
the committed `model.json` is the authority. By default the corpus and split
are those of Heddle 1, so the two models can be compared directly.

Larger models: pass the size options and `--corpus FILE` to train on the raw
bytes of any file with a 256-symbol vocabulary. A CUDA device is used when one
is present. Example for a GPU:

    python asic/heddle2/train.py --corpus enwik8 --width 256 --layers 4 --heads 4 \
        --hidden 512 --context 128 --batch 128 --steps 40000 --output big.json
"""
import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import torch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "heddle"))
import compile as packer  # noqa: E402
import train as first  # noqa: E402  Heddle 1 corpus and alphabet
import vm  # noqa: E402

CONFIG = {"vocab": 32, "context": 32, "width": 64, "heads": 2, "hidden": 128, "layers": 2, "norm_adjust": -1}
TABLE_SCALE = 24.0


def ste(exact, soft):
    """Use the exact value going forward and the smooth one for gradients."""
    return soft + (exact - soft).detach()


def shifted(x, shift, low=-127):
    return torch.clamp(ste(torch.floor(x / 2 ** shift), x / 2 ** shift), low, 127)


def ternary(weights):
    cut = 0.7 * weights.abs().mean()
    return ste(torch.sign(weights) * (weights.abs() > cut), weights)


def norm_adjust(width):
    """Immediate for RSQRT that puts a normalized vector's typical magnitude near 32."""
    return round(2 - math.log2(width) / 2)


def scale_factor(acc, adjust, root, tables):
    """Mantissa and shift of RSQRT (root) or RECIP, as integer tensors."""
    acc = acc.long()
    bits = (acc.unsqueeze(-1) >= tables["powers"]).sum(-1)
    if root:
        bits = bits + (bits & 1)
    top = torch.where(bits >= 8, acc >> (bits - 8).clamp(min=0), acc << (8 - bits).clamp(min=0))
    table = tables["rsqrt" if root else "recip"]
    mantissa = table[(top - (64 if root else 128)).clamp(0, len(table) - 1)]
    mantissa = torch.where(acc > 0, mantissa, torch.zeros_like(mantissa))
    shift = torch.where(acc > 0, ((bits >> 1) if root else bits) + adjust, torch.zeros_like(bits)).clamp(0, 31)
    return mantissa, shift


def scaled(x, mantissa, shift):
    factor = (mantissa.double() / 2.0 ** shift.double()).unsqueeze(-1).to(x.dtype)
    exact = torch.floor(x.double() * mantissa.unsqueeze(-1).double() / 2.0 ** shift.unsqueeze(-1).double())
    return torch.clamp(ste(exact.to(x.dtype), x * factor), -127, 127)


class Model(torch.nn.Module):
    def __init__(self, config, seed):
        super().__init__()
        torch.manual_seed(seed)
        self.config = config
        d, f, v, t = config["width"], config["hidden"], config["vocab"], config["context"]
        # Tables are stored at unit scale and multiplied up, so one learning rate suits every parameter.
        self.token = torch.nn.Parameter(torch.randn(v, d))
        self.position = torch.nn.Parameter(torch.randn(t, d) * 0.5)
        self.layers = torch.nn.ModuleList()
        for _ in range(config["layers"]):
            self.layers.append(torch.nn.ParameterDict({
                name: torch.nn.Parameter(torch.randn(rows, cols) * cols ** -0.5)
                for name, rows, cols in (("query", d, d), ("key", d, d), ("value", d, d), ("project", d, d),
                                         ("expand", f, d), ("reduce", d, f))}))
        self.output = torch.nn.Parameter(torch.randn(v, d) * d ** -0.5)
        self.alpha = torch.nn.Parameter(torch.tensor(0.08))
        self.shift = [dict.fromkeys(("query", "key", "value", "project", "expand", "reduce", "score"), 4)
                      for _ in range(config["layers"])]
        self.out_shift = 4
        self.observe = None  # set to a dict to record pre-shift magnitudes for calibration
        for name, values in (("powers", [2 ** n for n in range(40)]), ("rsqrt", vm.RSQRT_TABLE),
                             ("recip", vm.RECIP_TABLE), ("pow2", vm.POW2)):
            self.register_buffer(name, torch.tensor(values), persistent=False)

    @property
    def tables(self):
        return {"powers": self.powers, "rsqrt": self.rsqrt, "recip": self.recip}

    def table(self, values):
        values = values * TABLE_SCALE
        return torch.clamp(ste(torch.round(values), values), -127, 127)

    def norm(self, x):
        mantissa, shift = scale_factor((x * x).sum(-1), self.config["norm_adjust"], True, self.tables)
        return scaled(x, mantissa, shift)

    def linear(self, x, weights, shift, key, relu=False):
        acc = x @ ternary(weights).T
        if self.observe is not None:
            self.observe[key] = acc.detach().pow(2).mean().sqrt().item()
        return shifted(acc, shift, 0 if relu else -127)

    def forward(self, tokens):
        heads, t = self.config["heads"], tokens.shape[1]
        causal = torch.tril(torch.ones(t, t, dtype=torch.bool, device=tokens.device))
        x = torch.clamp(self.table(self.token)[tokens] + self.table(self.position)[:t], -127, 127)
        for number, (layer, shift) in enumerate(zip(self.layers, self.shift)):
            h = self.norm(x)
            q, k, v = (self.linear(h, layer[name], shift[name], (number, name)) for name in ("query", "key", "value"))
            mixed = []
            for qh, kh, vh in zip(q.chunk(heads, -1), k.chunk(heads, -1), v.chunk(heads, -1)):
                acc = qh @ kh.transpose(1, 2)
                if self.observe is not None:
                    self.observe[(number, "score")] = acc.detach().pow(2).mean().sqrt().item()
                score = shifted(acc, shift["score"])
                gap = score.masked_fill(~causal, -1000).max(-1, keepdim=True).values - score
                steps = gap.detach().long().clamp(0, 254)
                exact = (self.pow2[steps & 7] >> (steps >> 3)).to(x.dtype)
                weight = ste(exact, 127 * torch.exp2(-gap / 8)).masked_fill(~causal, 0)
                mantissa, down = scale_factor(weight.detach().sum(-1), 0, False, self.tables)
                mixed.append(shifted(scaled(weight, mantissa, down) @ vh, 7))
            x = torch.clamp(x + self.linear(torch.cat(mixed, -1), layer["project"], shift["project"],
                                            (number, "project")), -127, 127)
            h = self.norm(x)
            u = self.linear(h, layer["expand"], shift["expand"], (number, "expand"), relu=True)
            x = torch.clamp(x + self.linear(u, layer["reduce"], shift["reduce"], (number, "reduce")), -127, 127)
        return self.linear(self.norm(x), self.output, self.out_shift, "output")

    def calibrate(self, tokens, targets):
        """Choose each fixed shift so the value it produces has the target magnitude."""
        self.observe = {}
        with torch.no_grad():
            self(tokens)
        for key, rms in self.observe.items():
            name = key[1] if isinstance(key, tuple) else key
            shift = max(0, round(math.log2(max(rms, 1) / targets.get(name, 32))))
            if key == "output":
                self.out_shift = shift
            else:
                self.shift[key[0]][name] = shift
        self.observe = None

    def export(self, scale, facts):
        """Integer description consumed by compile.py."""
        def trits(weights):
            cut = 0.7 * weights.abs().mean()
            return "".join("+" if w > cut else "-" if w < -cut else "0" for w in weights.detach().flatten().tolist())

        def bytes_of(values):
            return torch.clamp(torch.round(values * TABLE_SCALE), -127, 127).long().flatten().tolist()

        gumbel = [-math.log(-math.log((i + 0.5) / 32)) for i in range(32)]
        model = {key: self.config[key] for key in ("vocab", "context", "width", "heads", "hidden", "norm_adjust")}
        model.update({
            "schema": 1,
            "alphabet": first.ALPHABET if self.config["vocab"] == 32 else "bytes",
            "token_table": bytes_of(self.token),
            "position_table": bytes_of(self.position),
            "layers": [dict({name: trits(layer[name]) for name in layer}, shift=dict(shift))
                       for layer, shift in zip(self.layers, self.shift)],
            "output": {"matrix": trits(self.output), "shift": {"matrix": self.out_shift}},
            "sampler": [min(127, round((g - gumbel[0]) / scale)) for g in gumbel],
            "training": facts,
        })
        return model


class Data:
    """Training rows drawn at random and a fixed held-out set, as token tensors."""

    def __init__(self, context, corpus, device, held_rows=2000):
        self.context, self.device = context, device
        if corpus is None:  # Heddle 1 text: non-overlapping rows, every tenth block of each file held out
            docs = first.corpus()
            self.digest = hashlib.sha256("\x00".join(docs).encode()).hexdigest()
            self.source = {"corpus_rev": first.CORPUS_REV}
            train, held = [], []
            for doc in docs:
                ids = [first.ALPHABET.index(char) for char in doc]
                for start in range(0, len(ids), 2000):
                    rows = held if (start // 2000) % 10 == 9 else train
                    chunk = ids[start:start + 2000]
                    rows.extend(chunk[i:i + context + 1] for i in range(0, len(chunk) - context, context))
            self.rows, self.stream = torch.tensor(train, device=device), None
            self.held = torch.tensor(held, device=device)
        else:  # raw bytes: the last twentieth of the file is held out
            data = np.fromfile(corpus, dtype=np.uint8)
            self.digest = hashlib.sha256(data.tobytes()).hexdigest()
            self.source = {"corpus_file": Path(corpus).name, "corpus_bytes": int(len(data))}
            cut = len(data) - len(data) // 20
            self.stream, self.rows = torch.from_numpy(data[:cut].astype(np.int64)).to(device), None
            tail = torch.from_numpy(data[cut:].astype(np.int64))
            count = min(held_rows, (len(tail) - 1) // context)
            self.held = tail[:count * context + 1].unfold(0, context + 1, context).contiguous().to(device)
        self.train_rows = len(self.rows) if self.rows is not None else (len(self.stream) - 1) // context

    def sample(self, batch, generator):
        if self.rows is not None:
            return self.rows[torch.randint(0, len(self.rows), (batch,), generator=generator)]
        starts = torch.randint(0, len(self.stream) - self.context - 1, (batch,), generator=generator)
        return self.stream[starts.to(self.device).unsqueeze(1) + torch.arange(self.context + 1, device=self.device)]


def bits(model, rows, batch=256):
    """Mean cross-entropy in bits over every position, and over the second half of the context."""
    total = late = 0.0
    with torch.no_grad():
        for start in range(0, len(rows), batch):
            part = rows[start:start + batch]
            logits = model(part[:, :-1]) * model.alpha
            loss = torch.nn.functional.cross_entropy(logits.transpose(1, 2), part[:, 1:], reduction="none")
            total += loss.sum().item()
            late += loss[:, loss.shape[1] // 2:].sum().item()
    count = len(rows) * (rows.shape[1] - 1)
    return total / count / math.log(2), late / (count / 2) / math.log(2)


def verify(description, rows, limit):
    """Run held-out rows on the reference machine; every logit must equal the training forward pass."""
    image, addr = packer.build(description)
    model = restore(description)
    lanes, checked = image.lanes, 0
    for row in rows[:limit].cpu():
        machine = vm.Machine(image)
        with torch.no_grad():
            expect = model(row[:-1].unsqueeze(0))[0].long().tolist()
        for position, token in enumerate(row[:-1].tolist()):
            chosen = machine.step(token)
            got = machine.act[addr["logit"] * lanes:addr["logit"] * lanes + image.vocab]
            if got != expect[position] or chosen != max(range(image.vocab), key=lambda i: (got[i], -i)):
                raise SystemExit(f"machine and training forward pass differ at position {position}")
            checked += 1
    return checked


def restore(description):
    """Rebuild a Model, on the CPU, whose forward pass reproduces an exported description."""
    config = {key: description[key] for key in ("vocab", "context", "width", "heads", "hidden", "norm_adjust")}
    model = Model(dict(config, layers=len(description["layers"])), 0)
    code = {"+": 1.0, "-": -1.0, "0": 0.0}

    def fill(parameter, text):
        parameter.data = torch.tensor([code[c] for c in text]).reshape(parameter.shape)

    for parameter, key in ((model.token, "token_table"), (model.position, "position_table")):
        parameter.data = torch.tensor(description[key], dtype=torch.float32).reshape(parameter.shape) / TABLE_SCALE
    for layer, source, shift in zip(model.layers, description["layers"], model.shift):
        for name in layer:
            fill(layer[name], source[name])
        shift.update(source["shift"])
    fill(model.output, description["output"]["matrix"])
    model.out_shift = description["output"]["shift"]["matrix"]
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--steps", type=int, default=10000)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--batch", type=int, default=64)
    parser.add_argument("--rate", type=float, default=2e-2)
    parser.add_argument("--corpus", type=Path, help="train on the bytes of this file (vocabulary 256)")
    for name in ("width", "layers", "heads", "hidden", "context"):
        parser.add_argument(f"--{name}", type=int, default=CONFIG[name])
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--verify-rows", type=int, default=40, help="held-out rows replayed on the reference machine")
    parser.add_argument("--output", type=Path, default=HERE / "model.json")
    parser.add_argument("--verify", action="store_true", help="only check an existing model file on the machine")
    args = parser.parse_args()
    if args.threads:
        torch.set_num_threads(args.threads)
    if args.verify:
        description = json.loads(args.output.read_text())
        corpus = None if description["vocab"] == 32 else args.corpus
        data = Data(description["context"], corpus, "cpu")
        print(f"reference machine matches the training forward pass on "
              f"{verify(description, data.held, args.verify_rows)} tokens")
        return
    config = {name: getattr(args, name) for name in ("width", "layers", "heads", "hidden", "context")}
    config.update(vocab=256 if args.corpus else 32, norm_adjust=norm_adjust(args.width))
    data = Data(args.context, args.corpus, args.device)
    model = Model(config, args.seed).to(args.device)
    generator = torch.Generator().manual_seed(args.seed)
    probe = data.sample(256, generator)[:, :-1]
    model.calibrate(probe, {"score": 16})
    optimizer = torch.optim.Adam(model.parameters(), lr=args.rate)
    schedule = torch.optim.lr_scheduler.OneCycleLR(optimizer, args.rate, total_steps=args.steps, pct_start=0.05)
    for step in range(1, args.steps + 1):
        if step == args.steps // 10:
            model.calibrate(probe, {"score": 16})
        part = data.sample(args.batch, generator)
        loss = torch.nn.functional.cross_entropy((model(part[:, :-1]) * model.alpha).transpose(1, 2), part[:, 1:])
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        schedule.step()
        if step % 500 == 0:
            print(f"step {step} loss {loss.item() / math.log(2):.3f} bits", flush=True)
    scale = model.alpha.item()
    held_all, held_late = bits(model, data.held)
    train_all, _ = bits(model, data.sample(2000, generator))
    facts = dict(data.source, **{
        "corpus_sha256": data.digest,
        "train_rows": data.train_rows, "held_out_rows": len(data.held),
        "steps": args.steps, "seed": args.seed, "rate": args.rate, "batch": args.batch, "device": args.device,
        "held_out_bits_per_char": round(held_all, 4),
        "held_out_bits_per_char_second_half": round(held_late, 4),
        "train_bits_per_char": round(train_all, 4),
        "logit_scale": round(scale, 6),
    })
    description = model.export(scale, facts)
    args.output.write_text(json.dumps(description, indent=1) + "\n")
    ternary_count, table_bytes = packer.counts(description)
    print(f"held-out {held_all:.3f} bits per character ({held_late:.3f} with at least half the context); "
          f"{ternary_count} ternary weights, {table_bytes} table bytes")
    print(f"reference machine matches the training forward pass on "
          f"{verify(description, data.held, args.verify_rows)} tokens")


if __name__ == "__main__":
    np.seterr(all="raise")
    main()
