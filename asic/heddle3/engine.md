# Heddle 3 engine design

[`machine.py`](machine.py) fixes every result a chip must produce. This
document fixes how the chip produces them: its units, the order of work for
one token, where data lives, and how fast a given design runs.
[`engine.py`](engine.py) is the same design as a program. It is a model, not
RTL. No hardware exists.

Figures are marked **[checked]** (the offline tests or a run on a real file
confirm them), **[counted]** (exact operation counts from a file's header),
**[model]** (output of the first-order timing model below) or **[assumed]**
(a design input nobody has verified).

## What was checked

| Check | Result |
|---|---|
| Engine output against `Machine` | Bit-identical logits on a small test model and on 9 tokens of the real Qwen2.5 0.5B file, which exercises the Q4_K, Q6_K, Q5_0 and Q8_0 units [checked] |
| Engine row sums against `Machine` row sums | Equal for all six encodings on random blocks and worst-case inputs [checked] |
| Register widths | Every intermediate value stayed inside its stated register on worst-case inputs [checked] |
| Operation counts | The counts predicted from the file header equal the counts the engine tallies while running, token by token [checked] |

## Units

| Unit | Does | Size |
|---|---|---|
| Block decoder | Splits a stored block into its scales and codes. Pure wiring and shifts | one per memory stream |
| Narrow multipliers | Weight code (at most 8 bits signed) times a 16-bit input, summed per group | 12,800 proposed [assumed] |
| Group and block stage | Group sum times the group's 6- or 8-bit scale; block sum times the block's 11-bit significand, shifted; added into a 64-bit row sum | one small multiplier per group in flight |
| Wide multiply | 16-bit by 16-bit, for attention. Done on the narrow multipliers in two passes | shared |
| Float datapath | Single-precision add, multiply, divide, square root, compare, conversions, and correctly rounded `exp` | 128 values per cycle proposed [assumed] |
| Row scaler | Rule 4: 64-bit sum to double, one double multiply, to single | one; rows arrive slowly |
| `sin` and `cos` | Correctly rounded, 128 values per token | one, slow is fine |

A block scale is a half-precision number. Times 2^24 it is exactly an 11-bit
significand shifted left by up to 29 places, so the per-block multiply is
11 bits wide. A scale that is infinite or not a number is refused when the
model is loaded.

Register widths, signed, for the largest value each stage can reach [checked]:

| Encoding | Group sum | Block sum | Minimum sum |
|---|---:|---:|---:|
| Q4_0, Q5_0 | 24, 25 | 24, 25 | |
| Q8_0 | 28 | 28 | |
| Q4_K | 25 | 34 | 30 |
| Q5_K | 26 | 35 | 30 |
| Q6_K | 25 | 36 | |

Q4_K and Q5_K store a per-group minimum. Every value in a group shares it, so
its contribution needs only the total of that group's inputs, computed once
per input vector and reused by every row.

## Order of work for one token

Each layer runs the same sequence. One step finishes before the next starts,
because each needs the previous result.

1. Normalize the running vector. Round it to 16-bit integers once.
2. Stream the query, key and value matrices past the multipliers. All three
   use the same integers.
3. Rotate queries and keys. Round queries, keys and values to 16-bit integers,
   one scale per head. Append keys and values to the context memory.
4. Read every remembered key. Multiply against the queries (wide).
5. Scale the scores, take each head's maximum, subtract, `exp`, sum, divide.
   Round the weights to 16-bit integers.
6. Read every remembered value. Multiply against the weights (wide).
7. Stream the attention output matrix. Add to the running vector.
8. Normalize. Round once. Stream the gate and up matrices on the same
   integers.
9. Gate: `x / (1 + exp(-x))` times the up result. Round. Stream the down
   matrix. Add to the running vector.

After the last layer: normalize, round, stream the output matrix. The result
is one score per vocabulary entry, handed to the host or an on-chip sampler.

Rounding once for products that share an input is the only place the engine
departs from the order `machine.py` is written in. The results are identical
[checked].

## Where data lives

| Data | Place | Size for Qwen2.5 Coder 7B |
|---|---|---|
| Weights | DRAM, in the file's own block format, laid out in the order above so one token is one sweep | 4.37 GB [counted] |
| Remembered keys and values | DRAM, appended per token: 16-bit values and one float32 scale per head | 58 KB per token; 1.9 GB at 32,768 tokens [counted] |
| Running vector, gate and up results, integer inputs | On-chip memory | 0.2 MB [counted] |
| Attention scores and integer weights, one row per head per remembered token | On-chip memory | 0.34 MB at 2,048 tokens; 5.5 MB at 32,768 [counted] |
| Vocabulary scores | On-chip memory or streamed to the host | 0.6 MB [counted] |

Weights stay in file format, so flashing a model is a copy with a table of
where each matrix starts. Weights and a full context fit in the 12 GB the
[card architecture](../card8b/architecture.md) proposes, with about 5 GB
spare. How blocks are spread across the six memory devices is not designed.

## Work per token

Qwen2.5 Coder 7B, Q4_K_M [counted]:

| Tokens remembered | Weight bytes | Narrow products | Wide products | Context bytes read | Float operations |
|---:|---:|---:|---:|---:|---:|
| 1 | 4.37 GB | 7.07 billion | 0.0002 billion | 0.06 MB | 8 million |
| 2,048 | 4.37 GB | 7.07 billion | 0.41 billion | 119 MB | 29 million |
| 8,192 | 4.37 GB | 7.07 billion | 1.64 billion | 477 MB | 92 million |
| 32,768 | 4.37 GB | 7.07 billion | 6.58 billion | 1,908 MB | 342 million |

Weight work is constant. Attention work grows in step with the context: at a
full context the wide products, each worth two narrow ones, exceed the weight
products.

## Speed

The timing model adds four phases per token: weight streaming (the slower of
memory and multipliers), attention (the slower of context reads and
multipliers), the float datapath, and first-to-last sums. It assumes a
250 MHz clock, memory read at its full raw rate of 672 GB/s whenever weights
are streaming, and float addition in two cycles [assumed]. It leaves out
pipeline start-up, control, and memory protocol overhead. Treat its speeds as
upper bounds.

Tokens per second, Qwen2.5 Coder 7B (7.07 billion weights), Q4_K_M [model]:

| Design | Empty context | 2,048 | 8,192 | 32,768 |
|---|---:|---:|---:|---:|
| 3,200 multipliers, 32 float lanes | 93 | 77 | 50 | 21 |
| 6,400 multipliers, 64 float lanes | 121 | 104 | 73 | 33 |
| **12,800 multipliers, 128 float lanes** | **122** | **110** | **84** | **44** |
| Same, memory at 768 GB/s | 135 | 120 | 90 | 45 |
| Same at 672 GB/s, if sums did not have to run first to last | 152 | 142 | 119 | 72 |

Where one token's time goes in the proposed design [model]:

| Tokens remembered | Weights | Attention | Float | Sums | Total |
|---:|---:|---:|---:|---:|---:|
| 1 | 6.50 ms | 0.00 | 0.07 | 1.63 | 8.21 ms |
| 2,048 | 6.50 ms | 0.26 | 0.27 | 2.09 | 9.12 ms |
| 32,768 | 6.50 ms | 4.11 | 3.28 | 8.97 | 22.87 ms |

## Findings

1. **3,200 multipliers is not enough.** The card architecture derived that
   figure from average demand. Work is serial, and the multipliers sit idle
   while anything else runs, so at 3,200 they, not the memory, set the weight
   phase: 77 tokens/s at 2,048 tokens. From 6,400 up, memory sets it.
2. **The rule that sums run first to last costs 1.6 ms per token before any
   context exists.** Each addition waits for the one before. Fifty-seven
   normalizations of 3,584 values each take 1.63 ms at two cycles per addition,
   and the attention sums add more as the context grows. That is 20 to 39% of
   the token time in the proposed design. It is a consequence of rule 2 in
   `machine.py`, not of the model.
3. **The 100 tokens/s target holds only at short contexts.** An 8-billion-weight
   file scales the weight phase to about 7.4 ms, giving roughly 100 tokens/s
   at 2,048 tokens with no margin, and about 127 if finding 2 is fixed
   [model, scaled from the 7B file]. Speed falls as the context fills, as it
   does on a GPU.
4. **The memory has to be read at close to its raw rate.** The weight phase
   alone is 73% of a 10 ms token for an 8B file. The RTX 5070 reached 78%
   overall on the same memory. There is little room for protocol overhead at
   28 Gbps.

## Proposed change to the specification

Replace "sums run from the first element to the last" with a fixed number of
interleaved partial sums: value `i` goes to running total `i mod 32`, and the
32 totals are then added first to last. The result is still exactly defined
and independent of the hardware schedule, and the 32 totals advance side by
side. In the model this removes nearly all of the sums column.

It changes result bits, so the three comparisons with Ollama must be re-run
before it is adopted. It has not been made.

## Limits

- This is a counting and timing model. No unit has been designed at gate
  level, and no area or power figure follows from it yet. Power needs energy
  per operation from a chosen process.
- The clock, the float addition latency and the memory rate are assumptions.
- The embedding row decode (one row per token) is not counted.
- Prompt processing is not modelled. It can reuse each weight for many
  tokens, which is where spare multipliers pay off.
- Only the `qwen2` 7B and 14B files were sized, and only Q4_K_M.
- The engine model ran real weights on the 0.5B file only. Larger files were
  sized from their headers.

## Use

```sh
python asic/heddle3/engine.py <file.gguf>
python asic/heddle3/engine.py <file.gguf> --context 2048 --multipliers 6400 --float-lanes 64
```

The output is JSON: model sizes, register widths, and for each context the
work per token, milliseconds per phase and tokens per second.
