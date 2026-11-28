# 8B inference card: cost estimate

What one card costs to build, what the chip costs to develop, and where the
numbers are weak. Compiled 2026-11-28 from four web research passes and the
[engine model](../heddle3/engine.md). It is a first estimate for planning. No
supplier has quoted anything.

**Decision, 2026-11-28: the card uses GDDR6 memory and a chip on a
12 nm-class process.** The GDDR7 option it was weighed against is kept below
for the record.

Each figure is marked **[sourced]** (a page states it), **[snippet]** (seen
only in a search summary; the page was not opened), **[model]** (from our
engine model) or **[estimate]** (our own judgement). Most totals are
estimates built on a few sourced anchors.

## Summary

| | 1,000 cards | 100,000 cards |
|---|---:|---:|
| Memory, eight 16 Gb GDDR6 (16 GB) | $240 (200-320) | $200 (130-260) |
| Rest of the card: flash, power, board, cooler, assembly | $180 (108-305) | $95 (57-152) |
| Our chip, packaged and tested | $25 (15-40) | $18 (12-30) |
| **Cost to build one card** | **about $445 (320-665)** | **about $310 (200-440)** |
| Chip programme, one-time | $16M (10-34M) | $16M (10-34M) |
| Programme cost per card | $16,000 | $160 |

Figures are likely values with low-high ranges in brackets, all [estimate].

1. **Memory is about two thirds of each card.** The chip is about $18.
2. **The programme cost still decides the business.** At 100,000 cards it
   adds $160 each, for about $470 all-in, against an RTX 5070 at $549 retail
   [snippet]. At a million cards it adds $16.
3. **The memory price is today's spot price, which is high.** GDDR6 spot was
   about a third of this a year ago [snippet]. The memory line could fall a
   long way, or rise.

## Memory

| Item | Figure | Mark |
|---|---|---|
| GDDR6 8 Gb spot price | $12.54 average (range 10.30-18.00), 16 November 2026. That is about $12.50 per GB, so $200 for 16 GB | [sourced], DRAMeXchange |
| Same, December 2025 | about $3.94 | [snippet] |
| Direction | Graphics memory prices rising through 2026 | [sourced], TrendForce |
| Parts | 16 Gb GDDR6 at 16 Gbps from Samsung, SK hynix and Micron. Part numbers and faster grades still to be confirmed from datasheets | not yet researched |
| Power per device | Not researched. Planning figure 1.5-2.5 W | [estimate] |

The research pass priced GDDR7 in detail and GDDR6 only by its spot price.
Contract pricing, exact parts, speed grades and power for GDDR6 are the first
gaps to close.

## Rest of the card

All lines are [estimate], anchored on a published cost model of a 220 W
graphics card (Igor's Lab, June 2026: board $24, power stages $50, cooler and
fans $67, assembly and test $20) scaled down to a slot-powered card. About $5
is added over the six-device version for two more memory devices.

| Line | 1,000 cards | 100,000 cards |
|---|---:|---:|
| Flash, 32-64 GB, plus boot memory | $22 | $16 |
| Power: 3-4 phase core rail, memory and auxiliary rails | $34 | $23 |
| Board: 10 layers | $62 | $23 |
| Bracket, heatsink and fan, backplate, pads | $21 | $13 |
| Clocks, supervisor, connectors, passives | $15 | $10 |
| Assembly, X-ray, test | $26 | $10 |
| **Total** | **$180** | **$95** |

- **Flash is inflated this year.** One vendor's chief executive described
  low-end modules going from $1.50 to $20 in twelve months [sourced,
  secondary]. A turn is forecast for early 2027.
- **Flash type sets a chip requirement.** Loading 5-9 GB in seconds needs UFS
  or NVMe, about 5 s and 2-3 s. eMMC takes about 30 s. Either fast option
  needs its own interface on our chip, which the architecture does not yet
  include.
- GDDR6 at 16 Gbps is easier on the board than GDDR7. The board line may be
  high.

## The chip, 12 nm

### Size

| Block | Size | Basis |
|---|---|---|
| 12,800 multipliers with their adders | 20-28 million gates | [estimate] from about 1.1 thousand gates per multiplier, plus pipelining |
| Float datapath, 128 lanes | 10-20 million gates | [estimate]; one published figure: a multi-format fused multiply-add unit is 52 thousand gates [sourced] |
| Input registers, control, memory and PCIe controllers | 8-12 million gates | [estimate] |
| **Logic total** | **40-65 million gates** | |
| Logic area at 12 nm | 10-13 mm² | [estimate] at 4-5 million gates per mm² |
| On-chip memory, 6.3 MB | 5-7 mm² | [model] size, [estimate] density |
| Eight GDDR6 interfaces | 24-40 mm² | [estimate]; no vendor publishes this |
| PCIe x4 interface | 1-2 mm² | [estimate] |
| **Die** | **about 52 mm² (40-65)** | |

Eight memory devices need about 500 signal connections [estimate, to be
checked against the GDDR6 standard], so the package needs 1,000 to 1,300
balls. The interfaces are about half the die.

### Process and interface designs

- **GDDR6 interfaces at 16 Gbps exist on 12 nm** [sourced]: OpenEdges
  (silicon-proven, 2021) and Cadence on TSMC 12 nm and Samsung 14 nm
  [snippet].
- A 22 Gbps GDDR6 interface is listed only on 5 nm [snippet]. Whether a
  20 Gbps one exists on 12 nm is not known. It would be worth about 22% more
  speed.

### Cost per chip

| Item | Low | Likely | High | Basis |
|---|---:|---:|---:|---|
| Die | $3.10 | $4.90 | $8.20 | [estimate]: wafer $5,000-7,800, 40-65 mm², yield 95-98% |
| Package | $8 | $12 | $18 | [estimate]; get a quote |
| Test | $0.30 | $0.60 | $1 | [estimate] from $100 per tester hour [sourced] |
| Interface royalties | $0.10 | $0.50 | $2 | [snippet], generic range |
| **Total** | **$12** | **$18** | **$30** | |

### One-time programme cost

All lines [estimate], in millions of dollars.

| Item | Low | Likely | High |
|---|---:|---:|---:|
| Interface licences: GDDR6, PCIe, clocking | 1.5 | 2.5 | 4 |
| Design and verification | 5 | 8 | 18 |
| Design software and compute | 1 | 2 | 4 |
| Masks | 1.4 | 1.8 | 4 |
| Prototype wafers | 0.2 | 0.4 | 1 |
| Package and test development | 0.5 | 1 | 2.5 |
| Qualification | 0.3 | 0.6 | 1.2 |
| **Total** | **10** | **16** | **34** |

- Licence fees are not public. The line is scaled from a 2017 academic paper
  that put a 16 nm memory interface at $750,000 and a PCIe interface at
  $775,000 [sourced].
- Mask cost of $1.4-1.8 million is [sourced] from one analyst site. The high
  case allows a second mask set.
- Design-house fees are not public.
- A 16 nm shuttle run for a test chip costs about €30,000 for the first
  square millimetre [sourced, Europractice 2025 list].
- Schedule: about 24-30 months from start to production [estimate].

This replaces the "$50 million to $250 million" range quoted earlier in the
project. That range describes large general-purpose chips with their
software.

### Power

| Part | Watts | Mark |
|---|---:|---|
| Logic, 50 million gates at 250 MHz | 2-5 | [estimate] |
| Eight GDDR6 interfaces | 8-14 | [estimate]; unpublished |
| Eight memory devices | 12-20 | [estimate]; not researched |
| PCIe, flash, fan | 2-3 | [estimate] |
| Power conversion loss | 3-6 | [estimate] |
| **Card** | **27-48** | |

It fits slot power. It rests on unpublished memory and interface figures and
should not be quoted outside the project.

## What GDDR6 gives up, and gains

| | GDDR6 on 12 nm (chosen) | GDDR7 on 5 nm |
|---|---|---|
| Memory | 8 × 16 Gb at 16 Gbps, 16 GB, 512 GB/s | 6 × 16 Gb at 28 Gbps, 12 GB, 672 GB/s |
| Speed, 7B file, 2,048-token context | 108 tokens/s [model] | 138 tokens/s [model] |
| Speed, 8B file, 2,048-token context | about 96 [model, scaled] | about 123 [model, scaled] |
| Larger models | a 14B file fits, at about 54 tokens/s [model] | a 14B file does not fit with a long context |
| Programme cost | $16M (10-34M) | $34M (19-68M) |
| Chip, each | $18 | $23 |
| Memory per card at 100,000 | $200 at spot [sourced basis] | $140, from one press report of $20 per chip; low confidence |
| Memory supply | spot market exists | no distributor stock; Micron's 16 Gb part is end of life |
| Build cost at 100,000 | about $310 | about $250 |
| All-in at 100,000 | about $470 | about $590 |

The speeds are upper bounds from a first-order model. With GDDR6 the card
sits right at the 100 tokens/s line for 7-8B models, with no margin for
memory protocol overhead. The product claim should be worded with that in
mind until an interface vendor confirms achievable read efficiency.

## What to do next to firm this up

1. Ask OpenEdges and Cadence for GDDR6 interface availability on 12 nm:
   maximum rate, area, power and licence terms. This fixes the die size, the
   speed and most of the programme cost.
2. Ask Samsung, SK hynix and Micron sales, and one broker, for 16 Gb GDDR6
   contract pricing at 8,000 and 800,000 pieces, speed grades and datasheets.
3. Ask two design houses for a budgetary turnkey quote from this document
   and the engine design.
4. Get board, assembly and package quotes.
5. Price catalogue parts (power stages, flash, clocks) through the DigiKey,
   Mouser and LCSC interfaces once their keys are available on this machine.

## Sources

- Memory: [DRAMeXchange](https://www.dramexchange.com/),
  [TrendForce](https://www.trendforce.com/presscenter/news/20260930-13258.html),
  [GamersNexus on GDDR7 pricing](https://gamersnexus.net/gpus/nvidia-has-gpus-if-you-have-coin),
  [DigiKey GDDR7 listing](https://www.digikey.com/en/products/detail/micron-technology-inc/MT68A512M32DF-28-A/29306427),
  [Micron GDDR7 end of life](https://xenospectrum.com/en/micron-gddr7-2gb-eol-rtx50/)
- Card: [Igor's Lab cost model](https://www.igorslab.de/sapphire-radeon-rx-9070-gre-lueckenfueller-kalkulatorisches-ventil-oder-doch-beides/11/),
  [board pricing](https://atlaspcb.com/blog/multilayer-pcb-cost-scaling-optimization),
  [assembly pricing](https://atlaspcb.com/blog/pcba-cost-breakdown-assembly-pricing-optimization),
  [flash prices](https://originalpricing.com/ssd-prices-november-2026/)
- Interface designs: [GDDR6 at 12 nm](https://design-reuse.com/news/50110/openedges-six-semi-gddr6-phy-12nm.html),
  [GDDR7 on N4P](https://www.design-reuse.com/sip/gddr7-memory-phy-for-tsmc-n4p-ip-55809/),
  [Rambus GDDR7 controller](https://www.rambus.com/interface-ip/gddr/gddr7-controller/),
  [licence fee anchors](https://people.csail.mit.edu/moein/papers/Moonwalk.pdf)
- Chip costs: [wafer and mask prices](https://siliconanalysts.com/data/wafer-pricing),
  [design cost ranges](https://anysilicon.com/news/how-much-does-asic-design-cost-in-2026-real-price-ranges-by-process-node/),
  [unit cost method](https://anysilicon.com/calculate-asic-unit-cost/),
  [float unit sizes](https://arxiv.org/pdf/2007.01530),
  [shuttle prices](https://europractice-ic.com/schedules-prices-2025/)
