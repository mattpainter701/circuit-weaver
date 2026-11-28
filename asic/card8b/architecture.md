# 8B inference card: architecture

A PCI Express card that runs any published language model of up to about
8 billion parameters at 100 tokens per second or better, and appears to the
host as an Ollama-style target. It is the first size tier of a family sold by
parameter capacity. This document is a proposal. Nothing in it has been built.

Each figure is marked **[measured]** (run on our RTX 5070 this project),
**[derived]** (arithmetic from measured or cited figures), **[cited]** (from a
web search summary, not yet opened at the source) or **[estimate]** (an
engineering guess that needs a datasheet or a design study).

## Target

| Requirement | Value | Basis |
|---|---|---|
| Model size | up to 8 billion weights, unmodified GGUF files | product decision |
| Formats | Q4_K_M and Q8_0 files | product decision |
| Speed | 100 tokens/s generation at Q4_K_M, at a 2,048-token context. At the 20 Gbps target the model gives 132 for a 7.07-billion-weight file and about 118 for a full 8 billion; at the 16 Gbps fallback, 108 and 96 | product decision; figures from the engine model, upper bounds |
| Host | PCIe card, llama.cpp backend, shows up in Ollama | product decision |
| Power | slot power only, no auxiliary cable (75 W limit) | proposed here [cited limit] |
| Memory | GDDR6 at 20 Gbps, falling back to 16 Gbps, with the chip on a 12 nm-class process | decided 2026-11-28 on cost and supply; see [cost](cost.md) |

## The benchmark to beat

The RTX 5070 in the development machine is an 8B-class card today.

| RTX 5070 | Value |
|---|---|
| Qwen2.5 Coder 7B, Q4_K_M, generation | 119 tokens/s [measured] |
| Same model, prompt processing | about 4,600 tokens/s [measured] |
| Weight bytes read per token, that file | 4.37 GB [measured from the file] |
| Effective weight read rate | about 525 GB/s [derived: 119 × 4.37] |
| Memory | 12 GB GDDR7, 192-bit bus, 672 GB/s at 28 Gbps [cited] |
| Board power, launch price | 250 W, $549 [cited] |

The card reaches 78% of its raw memory rate while generating [derived]. Speed
is set by reading weights, not by arithmetic.

## What 8B at 100 tokens/s requires

| Quantity | Q4_K_M | Q8_0 | Basis |
|---|---:|---:|---|
| Bits per weight | 4.9 | 8.5 | [measured] on 7B, 14B and 0.5B files |
| Weight bytes per token | 4.9 GB | 8.5 GB | [derived] |
| Read rate for 100 tokens/s | 490 GB/s | 850 GB/s | [derived] |
| Raw memory rate needed at 78% efficiency | 630 GB/s | 1,090 GB/s | [derived] |
| Weight memory | 4.9 GB | 8.5 GB | [derived] |

Consequence: eight GDDR6 devices deliver 640 GB/s raw at 20 Gbps and
512 GB/s at 16 Gbps. The first meets the Q4_K_M requirement with a little
margin; the second sits just under it. Q8_0 files run at about 55 to 70
tokens/s [derived]. The 100 tokens/s promise should be stated for Q4_K_M.

## Block diagram

```mermaid
flowchart LR
    Host[Host PC: driver, model files on its own drive] <-->|PCIe x4| Bridge[PCIe endpoint]
    subgraph Chip[Inference chip]
        Bridge --> Control[Control: image loader, sequencer, sampler]
        Control --> Engine[Engine: integer dot-product lanes, 16-bit activations]
        Engine <--> Act[On-chip activation and scratch memory]
        Engine <--> PHY[Eight GDDR6 interfaces]
    end
    PHY <--> DRAM[8 x 16 Gb GDDR6 at 20 Gbps: weights and context cache, 16 GB]
    Control <--> Boot[Small boot memory: firmware only]
    Slot[75 W from the slot] --> Power[Power stages] --> Chip
    Power --> DRAM
```

## Design decisions

### Memory: eight 16 Gb GDDR6 devices, 16 GB

| Option | Capacity | Raw rate | Assessment |
|---|---:|---:|---|
| 8 × GDDR6 at 20 Gbps | 16 GB | 640 GB/s [derived] | **Target.** The memory parts exist and are in broker stock [cited]. An interface for our chip at this rate on 12 nm is not yet confirmed |
| 8 × GDDR6 at 16 Gbps | 16 GB | 512 GB/s [derived] | **Fallback on the same card.** Interface designs are silicon-proven on 12 nm [cited] |
| 6 × GDDR7 at 28-32 Gbps | 12 GB | 672-768 GB/s [cited/derived] | Faster, but interface designs are listed only on 5 nm-class processes and the memory is supply-constrained |
| LPDDR5X, DDR5 | | | About 30 LPDDR5X channels or 10 DDR5 channels for the same rate: too many pins [derived] |

- The same memory part runs at 20 Gbps at 1.35 V, 18 at 1.25 V and 16 at
  1.20 V [cited, SK hynix datasheet]. Samsung and SK hynix parts share one
  180-ball footprint.
- Eight devices need about 577 signal connections on the chip [cited
  ball-out, our count].
- GDDR7 was the first proposal. It was dropped on 2026-11-28: it forces a
  5 nm-class chip at roughly twice the programme cost, and no distributor
  had stock. The [cost estimate](cost.md) has the comparison.
- 16 GB holds 4.9 GB of Q4_K_M weights plus a full context cache with about
  9 GB spare, or 8.5 GB of Q8_0 weights [derived].
- The spare capacity lets the same card load a 14-billion-weight Q4_K_M file
  (8.5 GB) at about 54 tokens/s [model]. Capacity is no longer what limits
  the tier; read rate is.
- An RTX 5070 reads its memory about 30% faster. This card does not beat it
  on speed. It competes on power, size and price.

### Model storage: on the host, loaded into DRAM at start-up

The card carries no model storage. The driver reads the model file from the
host's own drive and sends it over PCIe: 5 to 9 GB takes about 1.5 to 3 s on
a four-lane third-generation link and half that on fourth-generation
[derived], if the host drive keeps up. A small boot memory holds firmware.
This removes a flash device and the interface it would have needed on the
chip. The cost is that the card is empty after power-off until the driver
reloads it. Changing model is a file copy on the host.

### Engine: integer lanes sized by the memory, not the other way round

- One token of an 8B model is about 8 × 10⁹ multiply-accumulates of a 4- to
  8-bit weight by a 16-bit activation. At 100 tokens/s that is 8 × 10¹¹ per
  second, which is 3,200 multipliers at 250 MHz on average [derived].
- Average demand is not enough. Work is serial, so the multipliers must keep
  pace with the memory while weights stream. The [engine
  model](../heddle3/engine.md) puts 3,200 multipliers at 86 tokens/s on the
  7B file and proposes 12,800 with a 128-wide float datapath: 108 tokens/s at
  a 2,048-token context, about 96 for a full 8B file [model, upper bound].
- Speed falls as the context fills: 57 tokens/s at 32,768 tokens in the same
  model. Attention work grows with the context, as on a GPU.
- Sixteen-bit activations with one scale per vector, multiplied in exact
  integers, matched Ollama at 130 of 130 positions on a 7B model [measured,
  Heddle 3]. Twelve bits also held on that test.
- The logic for this is small: about 50 million gates, 10 to 13 mm² at
  12 nm [estimate]. The chip's size and cost are set by the eight memory
  interfaces and the PCIe interface, which are licensed high-speed analog
  blocks.
- Prompt processing can read each weight once for many tokens. More lanes buy
  prompt speed directly; the lane count is the main compute parameter to
  settle in the design study.

### Host interface: PCIe x4, llama.cpp backend

Token traffic is tiny. The link is sized for loading a model in seconds, not
for inference. It now carries every model load, so four lanes are kept. The driver exposes the card to llama.cpp, which Ollama already
uses, so Ollama needs no changes [design intent, unbuilt].

### Power and mechanics

| Item | 8B card | RTX 5070 |
|---|---:|---:|
| Board power | 27-43 W [estimate; memory share from a datasheet] | 250 W [cited] |
| Auxiliary power cable | none (slot limit 75 W [cited]) | required |
| Size | single slot, half length [estimate] | two slots or more |

The power estimate is the weakest number in this document. It rests on
unverified per-device memory power and interface power. It must be replaced by
datasheet figures before anyone quotes it.

## Where the card wins and where it does not

| | Dedicated 8B card | Mid-range GPU |
|---|---|---|
| Memory cost | similar; 16 GB of GDDR6 | 12 GB of GDDR7 |
| Power, cooling, size, weight | much lower, if the estimate holds | high |
| Chip | small logic, interface-limited | large general-purpose die |
| Flexibility | language models up to its tier only | everything |
| Speed on 7-8B | about 118 to 132 tokens/s at 20 Gbps, 96 to 108 at 16 [model, upper bound] | 119 tokens/s measured |
| Up-front cost | a chip development programme | none to the buyer |

The honest pitch is not "faster than a GPU". It is "GPU-class speed for one
job at a fraction of the power, size and unit cost".

## The size tiers

Memory capacity and read rate scale with parameter count [derived, at 4.9 bits
per weight]. The engine and software are the same across tiers.

| Tier | Weights | Read rate at 100 tokens/s | Memory system |
|---|---:|---:|---|
| 4B | 2.5 GB | 245 GB/s | 4 × GDDR6 |
| **8B** | 4.9 GB | 490 GB/s | 8 × GDDR6 at 20 Gbps (640 GB/s) |
| 16B | 9.8 GB | 980 GB/s | beyond GDDR6 on one chip; needs GDDR7 or two memory groups [estimate] |

## Open questions

1. Real power of GDDR6 devices and their interfaces at 16-20 Gbps.
2. Licence terms, area and power of a GDDR6 interface on 12 nm, and whether
   one exists at 20 Gbps. This sets the programme cost more than anything else.
3. Memory pricing. GDDR6 spot prices roughly tripled between autumn 2025 and
   2026 by one account [cited]; contract pricing is unknown to us.
4. Whether 12-bit activations are enough across families, which would shrink
   the datapath. Sixteen bits is confirmed at 7B on one family.
5. Multiplier count for acceptable prompt-processing speed. Generation needs
   about 12,800 [model].
6. How weights and the context cache are spread across the eight devices. The
   cache needs 1.9 GB at 32,768 tokens for the 7B file [counted].
7. Whether the memory can be read at close to its raw rate. An 8B file's
   weight phase alone is 77% of a 10 ms token at 640 GB/s and 96% at
   512 GB/s [derived].
8. How long GDDR6 will be made. Suppliers are reported to be scaling it back
   [cited]. This is the largest open risk; see the [cost estimate](cost.md).

## Sources

- GDDR7: [AnandTech on the JEDEC standard](https://anandtech.com/show/21287),
  [Wikipedia](https://en.wikipedia.org/wiki/GDDR7_SDRAM)
- RTX 5070: [Tom's Hardware review](https://www.tomshardware.com/pc-components/gpus/nvidia-geforce-rtx-5070-review-founders-edition),
  [TechPowerUp specifications](https://techpowerup.com/gpu-specs/details.c4218)
- Memory prices: [Tom's Hardware, GDDR6 spot prices](https://www.tomshardware.com/pc-components/gpus/new-rumor-suggests-8gb-radeons-could-get-usd20-price-hikes-16gb-usd40-rising-gddr6-spot-prices-add-fuel-to-the-gpu-pricing-fire),
  [Capital & Compute](https://capitalandcompute.net/gpu-prices/vram/)
- Slot and connector power: [Intel Arc power article](https://www.intel.com/content/www/us/en/support/articles/000092523/graphics.html),
  [TechSpot](https://www.techspot.com/trivia/27-without-attaching-additional-power-cables-how-much-can/)
- Our measurements: [Heddle 3](../heddle3/README.md)
