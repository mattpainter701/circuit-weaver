# Heddle 3: reference for unmodified Hugging Face models

The product goal is a model-neutral accelerator card: the user flashes any
language model of up to about 16 billion parameters and the card appears as an
Ollama-style target at 100 tokens per second or better. No model is retrained
for it.

This directory is the first step: a plain reference that reads a model file
exactly as published and computes what llama.cpp computes. It is the
specification a chip will be checked against. It is software only. No
hardware exists for it yet.

[Heddle 2](../heddle2/README.md) proved the method on a toy: a written
contract, an exact reference, and an engine checked against it. Its
instruction set runs only a custom ternary model, so it cannot serve this
goal as it stands.

## What is verified

Measured on one machine with an RTX 5070, Ollama 0.40.17, and the official
`Qwen/Qwen2.5-0.5B-Instruct-GGUF` files pulled from Hugging Face. The
reference read the same files Ollama loaded.

| Check | Result |
|---|---|
| Weight decoding | Bit-identical to the official `gguf` package on all 630,167,424 values of each file, covering the Q4_K, Q6_K, Q5_0, Q8_0 and F32 encodings |
| Tokenizer | 16 texts, 5,097 tokens identical to the Hugging Face tokenizer, and decoded back exactly |
| Prompt token counts | Equal to Ollama's on all 6 prompts |
| Forward pass | Agrees with Ollama as closely as Ollama's two backends agree with each other (table below) |

Ollama generated up to 24 tokens greedily for each of 6 prompts, with every
sampling adjustment off, and reported log-probabilities. The reference was fed
the same tokens. "Gap" is the absolute difference in the log-probability of
the token Ollama chose, in nats. Ollama's two backends can be compared only
until their texts part ways, which is why those rows cover fewer positions.

| File | Compared | Same top choice | Mean gap | Worst gap |
|---|---|---:|---:|---:|
| Q4_K_M | reference vs Ollama on the GPU | 128 of 131 | 0.015 | 0.14 |
| Q4_K_M | reference vs Ollama on the CPU | 129 of 131 | 0.021 | 0.16 |
| Q4_K_M | Ollama GPU vs Ollama CPU | 109 positions comparable | 0.022 | 0.12 |
| Q8_0 | reference vs Ollama on the GPU | 129 of 131 | 0.018 | 0.20 |
| Q8_0 | reference vs Ollama on the CPU | 129 of 131 | 0.017 | 0.15 |
| Q8_0 | Ollama GPU vs Ollama CPU | 121 positions comparable | 0.018 | 0.10 |

What this shows, and what it does not:

- The reference is not bit-identical to llama.cpp, and nothing can be:
  llama.cpp's own GPU and CPU runs of one file differ from each other by the
  same amount.
- Where the reference's top choice differed, its two candidates were within
  0.11 nats of each other.
- Among the ten most likely alternatives per position the worst gap was about
  0.6, on unlikely tokens.
- The cause of the remaining gap was not isolated. Storing keys and values in
  half precision, as llama.cpp does by default, and rounding activations to
  8 bits in blocks of 32 were each tried; neither closed it.

A chip therefore cannot be accepted by comparing it with llama.cpp bit for
bit. Its exact contract has to be an integer machine of our own, held to the
float reference within a stated tolerance. That machine has been started below.

## The integer machine

`machine.py` is a complete, exactly defined way to run a model file. Every
result is fixed bit for bit, so hardware can be checked against it without a
tolerance. Its rules:

1. **Bulk arithmetic is exact integer arithmetic.** For a matrix product the
   input becomes 16-bit integers with one scale, and each row is a 64-bit sum
   of the file's stored integers times those inputs. Attention works the same
   way: queries, keys and values are 16-bit integers with one scale per head,
   keys and values are remembered in that form, and scores and the weighted
   mix are integer sums. These sums do not depend on the order of addition.
2. **Everything else is single-precision IEEE arithmetic in a written order**:
   add, subtract, multiply, divide, square root and conversions. A sum keeps
   32 running totals: value `i` joins total `i mod 32`, and the totals are
   then added first to last.
3. **`exp`, `sin`, `cos` and one power are correctly rounded**: the true value
   rounded to the nearest single-precision number. That depends on no library,
   and a hardware unit for a one-argument function can be tested on every
   possible input.
4. **An integer sum becomes a float** by three IEEE steps: convert to double,
   multiply by the scale, convert to single.

A matrix stored as floating point is refused.

| Check | Result |
|---|---|
| Row sums against exact rational arithmetic | Equal for all six quantized encodings |
| `exp`, `sin`, `cos` against 300-bit arithmetic | Nearest single-precision value on every tested input |
| Repeat run from a cleared state | Identical bits |
| Qwen2.5 0.5B, Q4_K_M, vs Ollama | Same top choice at 128 of 131 positions, mean gap 0.0150 (float reference: 128, 0.0149) |
| Llama 3.2 1B, Q4_K_M, vs Ollama | 142 of 144, mean gap 0.0119 (float reference: 142, 0.0117) |
| Qwen2.5 Coder 7B, Q4_K_M, vs Ollama | 130 of 130, mean gap 0.0065 (float reference: 130, 0.0065) |

The three Ollama rows were re-run after rule 2 changed to 32 running totals.
Top choices and mean gaps came out the same to the digits shown.

Making the whole computation exact, including 16-bit keys and values, cost
nothing measurable against Ollama.

What this specification does not yet settle:

- It defines results, not a hardware schedule. The engine design below
  proposes one.
- Float steps remain. They are a small share of the work and are exactly
  defined, but a chip needs single-precision units for them, including a
  correctly rounded exponential.
- The test for correct rounding samples inputs; it is not exhaustive.
- Keys and values at 16 bits per number set the context memory: two bytes per
  stored value.

## The engine design

[`engine.md`](engine.md) arranges the machine as hardware units and sizes
them. `engine.py` is the same design as a program: its output equals the
machine's bit for bit on the test model and on the real 0.5B file, and it
counts every byte read and every operation. The same counts come from a
file's header alone, which is how the 7B and 14B files were sized. It is a
model, not RTL.

Tokens per second for Qwen2.5 Coder 7B from its first-order timing model,
which assumes a 250 MHz clock and memory read at its raw 512 GB/s (eight
GDDR6 devices, the chosen memory). These are upper bounds:

| Design | Empty context | 2,048 tokens | 32,768 tokens |
|---|---:|---:|---:|
| 3,200 multipliers, 32 float lanes | 106 | 86 | 22 |
| 12,800 multipliers, 128 float lanes | 115 | 108 | 57 |

- 3,200 multipliers, the earlier estimate, is too few. Work is serial, so
  units must be sized for their own phase, not for average demand.
- The model changed the specification. Sums first ran from the first element
  to the last, which cost 1.6 ms of every token at 7B, a fifth of the time.
  Rule 2 now keeps 32 running totals, which costs 0.1 ms.
- Speed falls as the context fills, because attention work grows with it.

## The 7B check, and a second model family

The same comparison was run on the size the first card is built for, and on a
second family. For 7B the weights stay on the graphics card as stored
integers and are expanded as they are used (`gpu.py`); its integer products
equal the processor's exactly.

| Model | Implementation | Same top choice as Ollama | Mean gap | Worst gap |
|---|---|---:|---:|---:|
| Qwen2.5 Coder 7B, Q4_K_M | float reference | 130 of 130 | 0.0065 | 0.053 |
| | **integer machine, 16-bit** | **130 of 130** | **0.0065** | 0.053 |
| | integer matrix products only | 130 of 130 | 0.0065 | 0.053 |
| | 12-bit activations | 130 of 130 | 0.0080 | 0.055 |
| | 8-bit, one scale per 32 values | 128 of 130 | 0.0080 | 0.076 |
| | 8-bit, one scale per vector | 124 of 130 | 0.059 | 0.39 |
| | Ollama GPU vs Ollama CPU | 103 of 105 comparable | 0.012 | 0.11 |
| Llama 3.2 1B, Q4_K_M | float reference | 142 of 144 | 0.012 | 0.075 |
| | integer machine, 16-bit | 142 of 144 | 0.012 | 0.075 |
| | Ollama GPU vs Ollama CPU | 109 of 111 comparable | 0.023 | 0.17 |

- **Sixteen-bit activations hold at 7B.** The integer machine is
  indistinguishable from the float reference, and both sit closer to Ollama's
  GPU run than Ollama's CPU run does.
- Twelve bits also kept every top choice on this test. Eight bits with one
  scale per vector did not.
- The Llama family differs in how positions are rotated, in its tokenizer
  rules, and in reusing the embedding table as the output matrix. All three
  are handled as per-family data. Its tokenizer matched Hugging Face's on
  2,030 tokens.
- This is 130 to 144 positions per model from six short prompts. It supports
  the datapath choice; it is not a quality benchmark.

## What a chip must read per token

`budget.py` reads a file's tensor table and adds up the bytes a single token
touches. Every weight matrix is read once per token.

| File | Weights read | Bits per weight | Read per token | Needed for 100 tokens/s |
|---|---:|---:|---:|---:|
| Qwen2.5 0.5B, labelled Q4_K_M | 0.49 billion | 6.35 | 0.39 GB | 39 GB/s |
| Qwen2.5 0.5B, Q8_0 | 0.49 billion | 8.50 | 0.53 GB | 53 GB/s |
| Qwen2.5 Coder 7B, Q4_K_M | 7.07 billion | 4.95 | 4.37 GB | 437 GB/s |
| Qwen2.5 Coder 14B, Q4_K_M | 13.99 billion | 4.89 | 8.54 GB | 854 GB/s |

- Measured on the same card, the 7B file ran at 119 tokens per second and the
  14B file at 62 with a 2,048-token context. Multiplied by the bytes above,
  both come to about 525 GB/s. Generation speed on this card is set by how
  fast it reads weights.
- A 16-billion-weight file at 4.89 bits per weight is about 9.8 GB per token,
  so 100 tokens per second needs about 980 GB/s. That is 1.9 times what this
  card delivers. This figure is derived, not measured.
- The label on a file does not fix its encodings. The 0.5B "Q4_K_M" file
  stores most matrices as Q5_0, so it costs 6.35 bits per weight.

## How wide the chip's numbers must be

`formats.py` models an integer datapath: before every weight matrix the input
vector is rounded to signed integers. It scored 400 tokens of text on the
Q4_K_M file. This is a model of the arithmetic, not an integer machine.

| Activations | Bits per token | Same top choice as float | Mean divergence (nats) |
|---|---:|---:|---:|
| float32 | 5.496 | | |
| 16-bit, one scale per vector | 5.496 | 399 of 399 | 0.0000016 |
| 12-bit, one scale per vector | 5.498 | 396 of 399 | 0.00012 |
| 8-bit, one scale per 32 values | 5.502 | 390 of 399 | 0.0019 |
| 8-bit, one scale per vector | 5.643 | 343 of 399 | 0.067 |
| 6-bit, one scale per vector | 6.259 | 247 of 399 | 0.51 |

Sixteen-bit activations with one scale per vector left every top choice
unchanged on this text. That is the starting point for the chip's datapath:
weights stay in their file encoding, and each block reduces to integer sums.
The 7B check below confirms it at the target size.

## Use

The reference needs NumPy and `regex`; the machine also needs `mpmath`. The comparison also needs a running
Ollama server with the model pulled.

```sh
ollama pull hf.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF:Q4_K_M
python asic/heddle3/verify.py hf.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF:Q4_K_M
python asic/heddle3/verify.py hf.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF:Q4_K_M --noise-floor
python asic/heddle3/budget.py <file.gguf>
python asic/heddle3/formats.py <file.gguf> <text-file>
python asic/heddle3/test_heddle3.py
```

`verify.py` finds the file through Ollama's API and names the device on every
request. Left unset, Ollama reuses whichever copy of the model is already
loaded, which silently turns a GPU comparison into a CPU one.

| File | Contents |
|---|---|
| `reader.py` | GGUF parser and weight decoders for F32, F16, Q4_0, Q5_0, Q8_0, Q4_K, Q5_K and Q6_K |
| `tokenizer.py` | Byte-pair tokenizer built from the vocabulary inside the file |
| `model.py` | Float32 forward pass with a key/value cache and the integer-datapath model |
| `machine.py` | The integer machine: the exact specification |
| `engine.py`, `engine.md` | The engine design: units, order of work, memory layout, operation counts and a timing model |
| `gpu.py` | The same two forward passes with matrix products on a graphics card, for models too large for memory. Needs PyTorch with CUDA |
| `verify.py`, `budget.py`, `formats.py` | The three measurements above |
| `test_heddle3.py` | Offline tests: every decoder against a value-by-value transcription of its definition, file round trip, the cached forward pass against an independent whole-sequence computation, the machine's exactness, the engine against the machine, and refusals |

## Limits

- Two families are accepted, `qwen2` and `llama`, with three models compared
  against Ollama. Mistral's older tokenizer, Gemma and others are refused
  until each is added and checked.
- The graphics-card path is checked by running it, not by the offline tests.
- Q5_K, Q4_0 and F16 decoding is covered by the offline tests only; no real
  file using them was read.
- The 14B file was sized, not run.
- Chat templates, sampling, stop conditions and context shifting are the
  host's job and are not modelled.
- The engine exists as a design and a counting model only. No RTL, memory
  system or driver exists for this target. The Heddle 2 engine does not run
  these models.

## What reaching the product target takes

- **Memory.** The model is stored in flash on the card and copied at power-up
  into high-bandwidth DRAM, where it runs. Flash is far too slow to read a
  whole model 100 times a second. Sixteen billion weights need 16 to 24 GB of
  DRAM read at about 1 TB/s.
- **Process.** Memory of that kind needs interfaces no open shuttle offers, so
  the chip is an advanced-node design. The shuttle work stays a proof of
  method.
- **Software.** Ollama runs models through llama.cpp. A device that
  implements a llama.cpp backend would appear in Ollama without changes to
  Ollama.

## Next steps

1. More families, and longer comparison texts.
2. Engine RTL for one unit at a time, checked against `engine.py`.
3. A llama.cpp backend running against a software model of the chip.
