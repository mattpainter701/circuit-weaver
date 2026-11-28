# Heddle 2 base contract, version 1

This is the interface a model and the hardware agree on. A model is delivered
as an **image**. The engine runs any valid image. Changing or enlarging a model
must not require a change below this line; if it does, that is a new contract
version. [`vm.py`](vm.py) is the executable form of this document and wins any
disagreement.

## Stores

| Store | Word | Written | Holds |
|---|---|---|---|
| Program (P) | 32 bits | when the model is installed | instructions, eight words each |
| Weights (W) | 2 × LANES bits | when the model is installed | ternary weights and byte tables |
| Activations (A) | 8 × LANES bits | by the engine while it runs | every intermediate vector and the attention history |

All three are read synchronously: an address presented in one clock returns
data in the next. P and W are read-only to the engine. A model is "burned in"
by writing P and W once into whatever non-volatile memory the product uses.
The engine cannot tell which technology is behind them.

- A weight word holds LANES ternary weights, two bits each, lowest bits
  first: `0` is zero, `1` is +1, `3` is −1. The code `2` is reserved and reads
  as zero.
- Four consecutive weight words also read as LANES signed bytes, lowest byte
  first. Embedding tables and the sampler table are stored this way.
- An activation word holds LANES signed bytes. Every vector occupies a whole
  number of words, so every dimension is a multiple of LANES.
- Values written to A are clamped to −127…127.
- The engine never assumes A is initialized. Positions beyond the current one
  are masked wherever they could affect a result.

## Image file

Little-endian. A 32-byte header, then the P words, then the W words.

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | magic `HDL2` |
| 4 | 2 | contract version, 1 |
| 6 | 2 | LANES |
| 8 | 4 | number of P words |
| 12 | 4 | number of W words |
| 16 | 4 | A words the program needs |
| 20 | 4 | sampler seed, non-zero, 31 bits |
| 24 | 2 | vocabulary size |
| 26 | 2 | context length in tokens |
| 28 | 4 | flags, zero |

## Machine state

`token` (the input), `pos` (tokens consumed since the last clear), `acc` (a
signed accumulator), a scale factor of an 8-bit mantissa and a 5-bit shift,
`out` (the chosen token) and a 31-bit sampler generator. A request runs the
program from its first instruction to `END`. A clear sets `pos` to zero and
reseeds the sampler. A request is refused while `pos` equals the context
length.

## Instructions

Each instruction is eight P words: `head, dst, a, b, reserved, n1, n2, n3`.
`head` holds the opcode in bits 7…0, one flag in bit 8 and a signed 16-bit
immediate in bits 31…16. Addresses are word addresses in the named store.
`>>` is an arithmetic shift that rounds toward minus infinity.

| Code | Name | Effect |
|---:|---|---|
| 0 | `END` | `pos += 1`; the request is complete |
| 1 | `EMBED` | Copy `n1` words of row `token` (or row `pos` if the flag is set) of the byte table at W address `a` to A address `dst` |
| 2 | `ADD` | `dst[i] = clamp(a[i] + b[i])` over `n1` words |
| 3 | `MATVEC` | For each of `n1` rows of `n2` weight words at W address `b`: sum weight × activation over the vector at `a`, shift right by the immediate, clamp (to 0…127 if the flag is set), store one byte at `dst` |
| 4 | `DOT` | For `t` in `0…n2−1`: sum the products of the `n1`-word vectors at `a` and at `b + t × n3`, shift right by the immediate, clamp, store one byte at `dst` |
| 5 | `MIX` | For each element of an `n1`-word result: sum `a[t]` × the element of the vector at `b + t × n3` over `t` in `0…n2−1`, shift right by the immediate, clamp, store at `dst` |
| 6 | `EXPW` | Let `top` be the largest of scores `a[0…pos]`. For `t` in `0…n1−1` store `POW2[gap mod 8] >> (gap div 8)` with `gap = top − a[t]`, or 0 if `t > pos` |
| 7 | `SUM` | `acc` = sum of the bytes of `n1` words at `a`, or of their squares if the flag is set |
| 8 | `RECIP` | Scale factor such that `x × mantissa >> shift` ≈ `128 x / acc`; the immediate is added to the shift |
| 9 | `RSQRT` | Scale factor such that `x × mantissa >> shift` ≈ `128 x / √acc`; the immediate is added to the shift |
| 10 | `SCALE` | `dst[i] = clamp(a[i] × mantissa >> shift)` over `n1` words |
| 11 | `COPY` | Copy `n1` words from `a` to `dst`, or to `dst + pos × n2` if the flag is set |
| 12 | `OUT` | `out` = index of the largest of `n1` bytes at `a`, first one on ties. When sampling, each byte first receives the byte of the 32-byte table at W address `b` selected by the generator's low five bits. The generator advances once per byte either way |

Other opcodes are reserved. An image that contains one is invalid: the
reference machine rejects it, and the engine skips the instruction.

### Scale factors

`RECIP` and `RSQRT` normalize `acc` to its top eight bits and look the
mantissa up in a fixed table. With `bits` the bit length of `acc` (rounded up
to even for `RSQRT`) and `top` those eight bits:

- `RECIP`: mantissa `min(255, 32768 div top)`, shift `bits + immediate`.
- `RSQRT`: mantissa `min(255, isqrt(4194304 div top))`, shift
  `bits / 2 + immediate`.

The shift is clamped to 0…31. If `acc` is zero or negative the mantissa and
shift are zero. `POW2` is `127, 116, 107, 98, 90, 82, 76, 69`: attention
weights halve every eight score steps. These tables belong to the contract,
not to a model. [`tables.py`](tables.py) writes them into the engine from the
reference machine.

### Sampler

A 31-bit Fibonacci generator with polynomial x³¹ + x²⁸ + 1, advanced five
steps per byte examined by `OUT`. It is the Heddle 1 generator.

## What a model may change freely

Vocabulary, context length, width, number of heads and layers, hidden size,
every weight and table, every shift, the order of operations, and the amount
of A memory. All of these are operands or data in the image.

## What requires a new contract version

- A new instruction or a change to an existing one. Likely candidates for real
  language models: rotary position encoding, an activation function other
  than ReLU, per-channel gains, key-value attention over grouped heads.
- Values wider than a signed byte in A.
- A different ternary packing in W.

## What is a hardware parameter, not a contract change

- `LANES`: how many weights and activations move per clock. It appears in the
  image header because it fixes the word layout; an image is compiled for one
  lane count.
- The width of addresses and counters (`XW` in the RTL).
- The technology behind P and W.
