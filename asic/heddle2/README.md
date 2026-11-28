# Heddle 2: a scalable base for burned-in models

Heddle 2 separates the model from the hardware. A model is an **image**: a
short program plus its weights. One fixed engine runs any image, so a bigger
or different model means writing a new image, not designing new logic. The
image is written once into non-volatile memory and stays there; nothing is
loaded into RAM at power-up beyond what the product's memory technology needs.

[Heddle 1](../heddle/README.md) wired each weight into gates. It proved the
flow, and its layout showed that approach does not scale. Heddle 2 is the
base to build on.

## Status

| Part | State |
|---|---|
| Contract: image format, stores, 13 instructions | Written in [spec.md](spec.md), executable as [`vm.py`](vm.py) |
| Engine RTL | Matches the reference machine write for write, in RTL and as a gate netlist |
| Demonstration model | A two-layer ternary transformer, trained and running on the engine |
| Second model on the same engine | An untrained model of a different shape, used as a test |
| Chip top level, memory blocks, host port, layout | **Not built** |
| Non-volatile weight store | **Not available on the open IHP process.** See below |

Nothing here has been placed, routed or fabricated.

The engine runs only models built for its own ternary format. Running
published models unchanged is the job of [Heddle 3](../heddle3/README.md).

## How a model gets burned in

The engine reads its program and weights through two plain memory ports. What
sits behind them is a product decision, and it can change without touching
the engine.

| Behind the weight port | Burned in when | Reachable today | Limit |
|---|---|---|---|
| SRAM loaded by the host | every power-up | yes, on the open IHP kit | not burned in; a stand-in for bring-up |
| Flash chip on the card, copied in at power-up | once, on the card | yes, with a loader that is not built yet | card-level, not in the chip |
| Embedded flash, RRAM or MRAM | once, in the chip | commercial processes only | tens of megabytes on one chip |
| One-time fuses | once, in the chip | experimental on an open process | about 100 µm² per bit there |
| Mask ROM or wired logic | at fabrication | Heddle 1 | fixed forever |

Findings behind that table, from a survey done for this project. Items marked
[read] were opened at the source; [cited] ones come from search excerpts and
need a click-through before anyone relies on them.

- No open process offers a silicon-proven non-volatile memory block to a
  shuttle user. The IHP open kit has none [read]. The closest are an eFuse
  compiler for GF180MCU that its authors call "still not verified in silicon"
  [read] and paid ReRAM options on SkyWater 130 nm [cited].
- Embedded flash stops at 28 nm; below that foundries offer MRAM, RRAM or
  phase-change memory [cited].
- The largest non-volatile memories reported on one logic chip are about 24 MB
  of embedded flash and 40 MB of phase-change memory [cited]. At two bits per
  ternary weight, 24 MB holds about 96 million weights.
- A 16-billion-weight model needs about 4 GB at two bits per weight. That is
  more than a hundred times the largest embedded memory found, so at that
  scale the weights must sit in separate or stacked memory.

## The scaling rule that follows

The engine spends one memory read on every weight for every token. Token rate
is therefore set by how fast the weight store can be read:

    tokens per second = weight-store read rate in bits per second / (2 × weights)

| Model | Weight bits read per token | At the demo's rate (8 lanes, 25 MHz) | At 300 MB/s, a fast serial flash chip [read] |
|---|---:|---:|---:|
| Demonstration, 67,584 weights | 135 kbit | 1,727 tokens/s as simulated | far faster than the engine |
| 100 million weights | 200 Mbit | about 0.5 s per token | about 12 tokens/s |
| 16 billion weights | 32 Gbit | about 80 s per token | about 13 s per token |

The first two columns are arithmetic from the image. The demo rate is the
simulated 14,474 clocks per token at the shuttle's 25 MHz. The last column
assumes the memory is the only limit.

This is the real constraint on "writable after fabrication" at large scale.
Memory you can rewrite is memory you must read, and reading 4 GB per token is
slow from any non-volatile store. Chips that hardwire weights avoid the read
entirely, which is why that approach exists. The base keeps both paths open:
the weight port can be backed by a mask-programmed array later without
changing the engine or the image format. Raising `LANES` and the clock moves
the engine's own limit; it does not move the memory's.

## How it works

```mermaid
flowchart LR
    Host[Host: token in, token out] --> Engine
    P[Program store] --> Engine[Engine: fetch, loop, accumulate]
    W[Weight store: ternary rows and byte tables] --> Engine
    Engine <--> A[Activation memory: vectors and attention history]
```

- The engine fetches an eight-word instruction, runs its loop over the stores
  and fetches the next. It contains no model-specific logic.
- `MATVEC` is where the weights are used. Each clock reads one weight word
  and one activation word and adds, subtracts or skips `LANES` values at once.
- The other instructions cover what a transformer needs: table lookup,
  saturating add, attention scores, attention weights that halve every eight
  score steps, a reciprocal and a reciprocal square root for normalization,
  weighted mixing, per-position storage and output selection.
- Activations are signed bytes. All arithmetic is integer and exactly defined,
  so training, the reference machine and the hardware agree bit for bit.

## Demonstration model

A decoder-only transformer: 2 layers, width 64, 2 heads,
hidden size 128, a 32-character context and the Heddle 1 alphabet.
It has 67,584 ternary weights and 4,128 table bytes. Its image is
65 instructions, 10,513 weight words (168 kbit) and needs
1,108 activation words (71 kbit).

| Model, same text and held-out split | Weights | Bits per character |
|---|---:|---:|
| Heddle 1, four-character context | 18,432 ternary | 2.96 |
| Previous two characters table | | 2.88 |
| **Heddle 2 demonstration** | 67,584 ternary | **2.80** |
| Heddle 2, positions with at least half the context | | 2.75 |
| Previous three characters table | | 2.19 |

Lower is better. The Heddle 2 figure averages over every position of each
held-out row, including the first, which has no context. It is 0.16 bits
better than Heddle 1 with 3.7 times the weights, and still short of a
three-character table. It is a demonstration that the base runs a real
transformer, not a useful language model. Training loss was 2.61, so the
model also overfits its small corpus. The committed model is the best of four
training runs with different learning rates and lengths, chosen on the
held-out set, so its figure is slightly optimistic.

Sampled text after the prompt `the board `:

```text
boand-spromet. - recor
```

`train.py` needs PyTorch. Its forward pass is the machine's arithmetic, and it
finishes by replaying held-out text on the reference machine and requiring
identical logits.

### Training larger models

The trainer takes the model size as options and uses a CUDA device when one
is present. `--corpus FILE` trains on the raw bytes of any file with a
256-symbol vocabulary. The result is an ordinary model file that
`compile.py` turns into an image for the same engine.

```sh
python asic/heddle2/train.py --corpus <text-file> --width 256 --layers 4 --heads 4 \
    --hidden 512 --context 128 --batch 128 --steps 40000 --verify-rows 2 --output big.json
```

This path has been exercised on a CPU for 150 steps only, to confirm that a
byte-level model of 425,984 weights trains, exports and reproduces its logits
on the reference machine. No larger model has been trained to convergence, and
no GPU run has been made. The reference machine is plain Python, so keep
`--verify-rows` small for big models.

## Verification

`sh asic/heddle2/check.sh` needs Python 3.10 or later, Icarus Verilog and
Yosys. It does not need PyTorch.

| Check | What it establishes |
|---|---|
| `test_heddle2.py` | Images survive packing; `MATVEC` equals plain ternary arithmetic; attention weights are masked, ordered and sum to 110…129; scale factors stay within 2% of the exact ratios; a full context refuses requests and a clear restores the power-on behaviour; uninitialized activation memory never changes a result |
| Engine RTL, untrained model of another shape | 400 tokens, 17,200 activation writes, 55 clears, 42 refused requests and 141 sampled results equal the reference machine, in order |
| Engine RTL, trained model | 16 tokens and 4,928 activation writes equal the reference machine |
| Engine RTL, larger untrained model | A byte-level model with 425,984 weights, 3 layers, 4 heads and a 64-token context: 3 tokens and 3,168 activation writes equal the reference machine, at 79,824 clocks per token |
| Engine gate netlist | 120 tokens and 5,160 activation writes on the Yosys netlist |
| Training forward pass | 1,280 held-out tokens give identical logits on the reference machine (`python asic/heddle2/train.py --verify`) |

The testbench starts activation memory from a fixed noise pattern, so stale
contents are exercised. As a control, one stored value in the weight image was
changed and the unmodified trace replayed: the comparison failed at the ninth
write.

## Size and speed of the engine

Mapped to the IHP SG13G2 typical-corner library with Yosys and ABC, the engine
is 17,129 cells and 207,222 µm². That is a fixed cost: it does not grow with
the model. It has not been optimized, and its 20-bit address fields are wider
than a shuttle-sized model needs.

The demonstration model takes 14,474 clocks per token in simulation. About
8,450 of those are weight reads. The rest is attention, which this revision
runs three clocks per word.

## Limits

- No top level, memory blocks, host port, timing or layout. The stores are
  testbench models.
- The engine's token input and output are 8 bits, so the vocabulary is limited
  to 256 although the image format allows more.
- Only 8 lanes have been simulated. The RTL is written for the parameter but
  other values are unverified.
- The instruction set covers this transformer. Running an existing published
  model would need more instructions; [spec.md](spec.md) lists the likely ones.
- Activations are 8 bits. Larger models may need more.
- The context cannot slide. When it fills, the host clears it and re-sends
  the tail of the text.
- The token rates above are simulation arithmetic, not measurements.

## Next steps, in order

1. A chip top level: host port that installs an image and exchanges tokens,
   with SRAM blocks standing in for the weight store.
2. A power-up loader that copies the image from a flash chip on the card, so
   the card behaves as burned in on today's process.
3. Layout of that top level on a shuttle slot.
4. A choice of memory technology and process for the first build beyond the
   shuttle, using the scaling rule above.
