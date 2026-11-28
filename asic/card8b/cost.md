# 8B inference card: cost estimate

What one card costs to build, what the chip costs to develop, and where the
numbers are weak. Compiled 2026-11-28 from four web research passes and the
[engine model](../heddle3/engine.md). It is a first estimate for planning. No
supplier has quoted anything.

Each figure is marked **[sourced]** (a page states it), **[snippet]** (seen
only in a search summary; the page was not opened), **[model]** (from our
engine model) or **[estimate]** (our own judgement). Most totals are
estimates built on a few sourced anchors.

## Summary

| | 1,000 cards | 100,000 cards |
|---|---:|---:|
| Memory, six 16 Gb GDDR7 | $300 (150-900) | $140 (110-210) |
| Rest of the card: flash, power, board, cooler, assembly | $173 (104-297) | $90 (54-146) |
| Our chip, packaged and tested | $30 (18-50) | $23 (14-40) |
| **Cost to build one card** | **about $500 (270-1,250)** | **about $250 (180-400)** |
| Chip programme, one-time | $34M (19-68M) | $34M (19-68M) |
| Programme cost per card | $34,000 | $340 |

Figures are likely values with low-high ranges in brackets, all [estimate].

Three things follow:

1. **The chip is the cheap part of each card.** About $23 of a $250 build.
   Memory is more than half.
2. **The programme cost decides the business.** Spread over 100,000 cards it
   adds $340 each, which puts the card above the launch price of an RTX 5070
   ($549 [snippet]). It needs roughly a million cards to fall to $34 each.
3. **Memory supply is a risk in its own right.** No distributor has stock, one
   16 Gb part is already end of life, and we found no evidence that a small
   buyer can get an allocation.

## Memory

| Item | Figure | Mark |
|---|---|---|
| 16 Gb GDDR7, price to graphics-card makers | about $20 per chip, one Taiwanese press report quoted by GamersNexus, September 2026 | [sourced], secondary, low confidence |
| 24 Gb GDDR7 | $60-70 per chip, same report | [sourced], secondary |
| DigiKey list price, Micron 16 Gb 28 Gbps | $150 each at 1,260 pieces, no stock, no backorders | [sourced] |
| GDDR6 8 Gb spot price | $12.54 average, 16 November 2026 | [sourced] |
| Direction | Graphics memory prices rising; GDDR7 output limited | [sourced], TrendForce |
| Parts | Samsung K4VAF325ZC (28 and 32 Gbps), Micron MT68A512M32DF (marked end of life September 2026), 266-ball package | [sourced] |
| Power per device | Not published. Planning figure 1.5-2.5 W | [estimate] |

The $20 report puts GDDR7 below the GDDR6 spot price per gigabyte. One of the
two is not a price a new buyer would pay. Treat the 100,000-card memory line
as optimistic until a vendor quotes.

## Rest of the card

All lines are [estimate], anchored on a published cost model of a 220 W
graphics card (Igor's Lab, June 2026: board $24, power stages $50, cooler and
fans $67, assembly and test $20) scaled down to a slot-powered card.

| Line | 1,000 cards | 100,000 cards |
|---|---:|---:|
| Flash, 32-64 GB, plus boot memory | $22 | $16 |
| Power: 3-4 phase core rail, memory and auxiliary rails | $32 | $21 |
| Board: 10 layers, low-loss material | $60 | $22 |
| Bracket, heatsink and fan, backplate, pads | $20 | $12 |
| Clocks, supervisor, connectors, passives | $14 | $9 |
| Assembly, X-ray, test | $25 | $10 |
| **Total** | **$173** | **$90** |

- **Flash is inflated this year.** One vendor's chief executive described
  low-end modules going from $1.50 to $20 in twelve months [sourced,
  secondary]. A turn is forecast for early 2027.
- **Flash type sets a chip requirement.** Loading 5-9 GB in seconds needs UFS
  or NVMe, about 5 s and 2-3 s. eMMC takes about 30 s. Either fast option
  needs its own interface on our chip, which the architecture does not yet
  include.

## The chip

### Size

| Block | Size | Basis |
|---|---|---|
| 12,800 multipliers with their adders | 20-28 million gates | [estimate] from about 1.1 thousand gates per multiplier, plus pipelining |
| Float datapath, 128 lanes | 10-20 million gates | [estimate]; one published figure: a multi-format fused multiply-add unit is 52 thousand gates [sourced] |
| Input registers, control, memory and PCIe controllers | 8-12 million gates | [estimate] |
| **Logic total** | **40-65 million gates** | |
| Logic area at 5 nm | 2.5-4.5 mm² | [estimate] at 15-20 million gates per mm² |
| On-chip memory, 6.3 MB | 1.5-2.1 mm² | [model] size, [estimate] density |
| Six GDDR7 interfaces | 18-30 mm² | [estimate]; no vendor publishes this |
| PCIe x4 interface | 1-2 mm² | [estimate] |
| **Die** | **about 36 mm² (25-50)** | |

The die is set by its connections, not its logic. Six memory devices need
about 510 signal connections [estimate from the public pin list, to be
checked against the standard], so the package needs 1,000 to 1,300 balls. The
logic and memory together are under 7 mm². More multipliers or float lanes
would cost almost nothing.

### Process

- **GDDR7 interface designs are listed only for TSMC's 5, 4 and 3 nm
  processes** [sourced, catalogue listings]. Cadence sells the interface and
  controller, Rambus a controller. We found none on an older process. Absence
  of a listing is not proof.
- **GDDR6 interfaces at 16 Gbps exist down to 12 nm** [sourced].

### Cost per chip, 5 nm

| Item | Low | Likely | High | Basis |
|---|---:|---:|---:|---|
| Die | $6.50 | $10.60 | $22 | [estimate]: wafer $17,000-27,700, 25-50 mm², yield 95-97% |
| Package | $7 | $11 | $17 | [estimate]; get a quote |
| Test | $0.30 | $0.60 | $1 | [estimate] from $100 per tester hour [sourced] |
| Interface royalties | $0.10 | $0.50 | $2 | [snippet], generic range |
| **Total** | **$14** | **$23** | **$40** | |

### One-time programme cost, 5 nm

All lines [estimate], in millions of dollars.

| Item | Low | Likely | High |
|---|---:|---:|---:|
| Interface licences: GDDR7, PCIe, clocking | 3 | 6 | 10 |
| Design and verification | 8 | 15 | 30 |
| Design software and compute | 1.5 | 3 | 6 |
| Masks | 5 | 7 | 15 |
| Prototype wafers | 0.3 | 0.8 | 2 |
| Package and test development | 0.5 | 1.2 | 3 |
| Qualification | 0.3 | 0.7 | 1.5 |
| **Total** | **19** | **34** | **68** |

- Licence fees are not public. The line is scaled from a 2017 academic paper
  and one analyst figure.
- Design-house fees are not public either.
- Schedule: about 24-30 months from start to production, 30-36 with a second
  mask set [estimate].

This replaces the "$50 million to $250 million" range quoted earlier in the
project. That range describes large general-purpose chips with their
software.

### Power

| Part | Watts | Mark |
|---|---:|---|
| Logic, 50 million gates at 250 MHz | 1-3 | [estimate] |
| Six GDDR7 interfaces | 6-12 | [estimate]; unpublished |
| Six memory devices | 9-15 | [estimate]; unpublished |
| PCIe, flash, fan | 2-3 | [estimate] |
| Power conversion loss | 2-5 | [estimate] |
| **Card** | **20-38** | |

This is lower than the 45-70 W in the architecture document and still fits
slot power. Both rest on unpublished memory and interface figures. Neither
should be quoted outside the project.

## An alternative worth pricing: GDDR6 on 12 nm

| | GDDR7 on 5 nm | GDDR6 on 12 nm |
|---|---|---|
| Memory | 6 × 16 Gb GDDR7, 12 GB, 672 GB/s | 8 × 16 Gb GDDR6 at 16 Gbps, 16 GB, 512 GB/s |
| Speed, 7B file, 2,048-token context | 138 tokens/s [model] | 108 tokens/s [model] |
| Speed, 8B file, 2,048-token context | about 123 [model, scaled] | about 96 [model, scaled] |
| Programme cost | $34M (19-68M) | about $12-18M [estimate] |
| Masks | $5-6.5M [sourced] | $1.4-1.8M [sourced] |
| Memory supply | constrained, no spot market | spot market exists |

The older process roughly halves the programme cost and removes the hardest
supply problem. It lands just under the 100 tokens/s target for a full 8B
file in a model whose speeds are already upper bounds. It would comfortably
serve a 7B or smaller tier.

## What to do next to firm this up

1. Ask Cadence and Rambus for GDDR7 and GDDR6 interface availability by
   process, area, power and licence terms. This one answer fixes the process,
   the die size and most of the programme cost.
2. Ask Samsung, SK hynix and Micron sales, and one broker, whether a new
   customer can buy GDDR7 at 6,000 and 600,000 pieces, and at what price.
3. Ask two design houses for a budgetary turnkey quote from this document
   and the engine design.
4. Get board, assembly and package quotes.
5. Price catalogue parts (power stages, flash, clocks) through the DigiKey,
   Mouser and LCSC interfaces once their keys are available on this machine.

## Sources

- Memory: [GamersNexus](https://gamersnexus.net/gpus/nvidia-has-gpus-if-you-have-coin),
  [DigiKey listing](https://www.digikey.com/en/products/detail/micron-technology-inc/MT68A512M32DF-28-A/29306427),
  [DRAMeXchange](https://www.dramexchange.com/),
  [TrendForce](https://www.trendforce.com/presscenter/news/20260930-13258.html),
  [Micron end of life](https://xenospectrum.com/en/micron-gddr7-2gb-eol-rtx50/)
- Card: [Igor's Lab cost model](https://www.igorslab.de/sapphire-radeon-rx-9070-gre-lueckenfueller-kalkulatorisches-ventil-oder-doch-beides/11/),
  [board pricing](https://atlaspcb.com/blog/multilayer-pcb-cost-scaling-optimization),
  [assembly pricing](https://atlaspcb.com/blog/pcba-cost-breakdown-assembly-pricing-optimization),
  [flash prices](https://originalpricing.com/ssd-prices-november-2026/)
- Interface designs: [GDDR7 on N4P](https://www.design-reuse.com/sip/gddr7-memory-phy-for-tsmc-n4p-ip-55809/),
  [Rambus controller](https://www.rambus.com/interface-ip/gddr/gddr7-controller/),
  [GDDR6 at 12 nm](https://design-reuse.com/news/50110/openedges-six-semi-gddr6-phy-12nm.html),
  [licence fee anchors](https://people.csail.mit.edu/moein/papers/Moonwalk.pdf)
- Chip costs: [wafer and mask prices](https://siliconanalysts.com/data/wafer-pricing),
  [design cost ranges](https://anysilicon.com/news/how-much-does-asic-design-cost-in-2026-real-price-ranges-by-process-node/),
  [unit cost method](https://anysilicon.com/calculate-asic-unit-cost/),
  [5 nm density](https://www.angstronomics.com/p/the-truth-of-tsmc-5nm),
  [float unit sizes](https://arxiv.org/pdf/2007.01530),
  [shuttle prices](https://europractice-ic.com/schedules-prices-2025/)
