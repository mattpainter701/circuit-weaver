# 8B inference card: plan

The [architecture](architecture.md) says what to build. This is the order to
build it in, what each stage proves, and where to stop and decide. Durations
and costs are rough estimates for planning, not quotes.

## Principle

Spend almost nothing until software has proved the product, then prove the
hardware on rented or reprogrammable silicon, and commit to a chip only when
both are in hand. Every stage ends in something that runs.

## Stages

| # | Stage | What it delivers | Proves | Rough effort |
|---|---|---|---|---|
| 0 | Reference (**done**) | Heddle 3: reads unmodified GGUF files, matches Ollama within Ollama's own backend-to-backend spread | We can define "correct" for a published model | done |
| 1 | Integer machine (**specification done**, checked on 0.5B, 1B and 7B models; **engine design drafted** as a counting and timing model; more families still to add) | Exact integer specification of the engine: 16-bit activations, weights in file encodings. More model families. GPU-backed reference so 7B files are compared with Ollama directly | The chip's arithmetic gives the same answers on real 7-8B models | 4-8 weeks, software |
| 2 | Software card | A llama.cpp backend talking to a software model of the card. `ollama run` works through it | The product experience and the driver, before any hardware | 6-10 weeks, software |
| 3 | FPGA prototype | Engine RTL on an FPGA board with PCIe, checked against the integer machine. Runs a small model at full speed, or an 8B model slowly | The engine, loader and driver on real hardware | 3-5 months; boards in the low thousands of dollars |
| 4 | Chip design study (first [cost estimate](cost.md) drafted from public figures) | Process and interface-IP choice, lane count, power from datasheets, unit cost, programme cost. Vendor quotes | Whether the business case closes | 6-10 weeks; needs vendor conversations |
| 5 | Chip and card | Chip design, card design, bring-up | The product | 18-30 months; about $18 million (11 to 36) [estimate] |

Notes on honesty of the table:

- **Stage 3 may run the memory at product speed.** One development card on
  sale carries a programmable chip with eight GDDR6 interfaces and 16 GB,
  512 GB/s in total: this card's memory system. Whether its logic can hold
  the engine at speed is not yet checked. See the [cost estimate](cost.md).
- **Stage 5's cost is the least certain number here.** The
  [cost estimate](cost.md) puts the chip programme at about $18 million
  (11 to 36) for GDDR6 at 20 Gbps on a 12 nm-class process, and one card at
  about $245 to build at 100,000 units. Nothing in it is a supplier quote.

## Decision gates

| After stage | Question | Stop or change course if |
|---|---|---|
| 1 | Do 16-bit integer activations preserve answers on 7-8B models across families? | Wider activations are needed and the datapath cost changes materially |
| 2 | Does the card behave as a normal Ollama target? | llama.cpp's backend interface cannot express the device cleanly |
| 3 | Does the engine match the integer machine on hardware? | Not until fixed; nothing later is trustworthy otherwise |
| 4 | Does unit cost plus programme cost beat a mid-range GPU for buyers who only want inference? | Memory cost dominates so heavily that the price gap to a GPU is too small |

Gate 4 is the real business decision. Everything before it is cheap enough to
do without outside money.

## What the existing work contributes

| Existing piece | Role from here |
|---|---|
| Heddle 3 reference | The acceptance standard for every later stage |
| Heddle 2 engine, contract and checks | The method and test structure, reused. The instruction set is replaced |
| Heddle 1 shuttle tile and layout flow | Proof the team can take a design through place-and-route. Not on the product path |
| Circuit Weaver PCIe card draft | Starting point for the stage 3 and stage 5 card schematics |

## Risks

| Risk | Effect | Response |
|---|---|---|
| Memory prices | Memory is about 60% of the build cost; prices moved sharply in 2026 | Price the card as memory plus margin; get contract quotes in stage 4 |
| GDDR6 being wound down | Suppliers are reported scaling back production; no longevity statement found | Get a supply commitment from Samsung or SK hynix before committing to the chip; consider a lifetime buy |
| GPUs get cheaper or faster | The comparison point moves | Compete on power, size and price, not speed |
| Model architectures change | A new family needs operations the engine lacks | Engine is programmable by image, as in Heddle 2; keep headroom in the instruction set |
| Interface IP cost or availability | Could decide the process node and the budget | First item in stage 4 |
| Larger models become the norm | 8B tier loses appeal | The tier family; 16B reuses engine and software |
| Programme cost | No product without funding | Stages 1-3 produce a working demo to raise on |

## Immediate next actions

1. Start stage 2: a llama.cpp backend against the software model.
2. Add model families beyond `qwen2` and `llama`.
3. Send the vendor enquiries listed in the [cost estimate](cost.md): GDDR6
   interface terms, memory supply, design-house and board quotes.
4. Engine RTL, one unit at a time, checked against the [engine
   model](../heddle3/engine.md).

Done so far: the integer machine, the `llama` family, the 7B comparison with
Ollama on the RTX 5070, and the engine design.
