# 8B inference card: cost and value

What one card costs to build, what the chip costs to develop, what the card
is worth to a buyer, and where the numbers are weak. Compiled 2026-11-28 from
eight web research passes and the [engine model](../heddle3/engine.md). It is
an estimate for planning. No supplier has quoted anything.

**Decisions, 2026-11-28:** GDDR6 memory with the chip on a 12 nm-class
process; then target the 20 Gbps GDDR6 speed grade, with 16 Gbps as the
fallback the design must still work at.

Each figure is marked **[sourced]** (a page or datasheet states it),
**[snippet]** (seen only in a search summary), **[model]** (from our engine
model) or **[estimate]** (our own judgement). Most totals are estimates built
on a few sourced anchors.

## Summary

| | 1,000 cards | 100,000 cards |
|---|---:|---:|
| Memory, eight 16 Gb GDDR6 (16 GB) | $180 (140-290) | $150 (110-230) |
| Rest of the card | $160 (95-270) | $75 (50-130) |
| Our chip, packaged and tested | $25 (15-40) | $18 (12-30) |
| **Cost to build one card** | **about $365 (250-600)** | **about $245 (170-390)** |
| Chip programme, one-time | $18M (11-36M) | $18M (11-36M) |
| Programme cost per card | $18,000 | $180 |

Likely values with low-high ranges, all [estimate]. This is about $65 a card
lower than the first version of this document, from three changes described
under "What brought the cost down".

1. **A 16 GB graphics card now sells for $680 to $1,566** [sourced, Amazon US
   lowest new prices, 11 November 2026]. A card built for $245 has room for a
   price of $399 to $599 with a real margin.
2. **The programme is recovered at roughly 70,000 cards** at a $499 price
   sold direct [estimate: $18M over $254 a card]. A sales channel's share
   raises that.
3. **Memory supply is the largest risk.** TrendForce reports suppliers
   scaling back GDDR6 and gradually leaving the market [sourced]. See Risks.

## Speed by memory grade

Tokens per second at a 2,048-token context [model, upper bounds]:

| GDDR6 grade | Memory rate | 7B file | Full 8B | 14B file |
|---|---:|---:|---:|---:|
| 16 Gbps (fallback) | 512 GB/s | 108 | 96 | 54 |
| 18 Gbps | 576 GB/s | 120 | 107 | 60 |
| **20 Gbps (target)** | **640 GB/s** | **132** | **118** | **66** |

For comparison, measured in Ollama on Llama 3.1 8B at Q4_K_M [sourced]: RTX
5060 Ti 16 GB 75, RTX 5070 Ti 125. Our own RTX 5070 measured 119 on a 7B
file.

## The faster interface

The memory devices are not the obstacle. The same 180-ball parts reach
20 Gbps at 1.35 V, 18 at 1.25 V and 16 at 1.20 V [sourced, SK hynix
datasheet]. The obstacle is the interface block on our chip.

| Interface | Rate | Process | Status |
|---|---|---|---|
| OpenEdges | 16 Gbps | 12 nm | Silicon-proven 2021 [sourced]. Missing from the vendor's current list; confirm it is still sold |
| Innosilicon | 16 Gbps | GlobalFoundries 12 nm | Taped out 2019 [sourced] |
| Innosilicon | 20 Gbps | "advanced FinFET", node not named | Claimed [sourced]; one summary gives its range as 14/12 nm to 3 nm [snippet] |
| Cadence | 16 Gbps | TSMC 12 nm, Samsung 14 nm, TSMC 7/6 nm | [snippet] for 12/14 nm; "up to 20 Gbps possible with modifications" [snippet] |
| Cadence | 22 Gbps | TSMC 5 nm only | Silicon-proven [sourced] |

- **16 Gbps on 12 nm is confirmed. 20 Gbps on 12 nm is not confirmed by
  anything we could open.** Two vendors hint at it.
- The plan: buy 20 Gbps-grade memory, lay out the card for 20 Gbps, and ask
  Innosilicon and Cadence for a 20 Gbps interface on a 12-14 nm process. If
  neither can supply one, the same card ships at 16 Gbps.
- Interface licence [estimate]: about $2M at 16 Gbps, about $4M at 20 Gbps.
  A custom port, if forced, adds roughly $3-6M and 12-18 months.
- We cannot design this block ourselves. It is analog circuit work for a
  specialist team, and no open design exists.

## Memory

| Item | Figure | Mark |
|---|---|---|
| Parts | Samsung K4ZAF325BC-SC20 and SK hynix H56G42AS8DX014, both 20 Gbps, same 180-ball package, so one footprint takes either | [sourced] |
| Broker stock | 16,800 pieces of the Samsung 20 Gbps part, 10-day lead; 25,760 of the 16 Gbps part; none of the SK hynix 20 Gbps part | [sourced], Fusion Worldwide, undated |
| Authorised distributors | No stock. Micron's GDDR6 parts are marked obsolete | [sourced] |
| 16 Gb spot price | $18.23 in May 2026, $19.32 in April; about 22% cheaper per GB than 8 Gb parts | [sourced], Silicon Data |
| 8 Gb spot price | $12.54 on 16 November 2026, up from $2.80 a year earlier | [sourced] |
| Premium for faster grades | None found | |
| Outlook | Prices rising into 2027. One analyst expects +43% in 2027, then -53% in 2028 | [sourced], Bernstein via secondary |
| Power, sustained read | 870 mA at 1.35 V per device at 16 Gbps, so 1.2 W plus output drive; about 12 W for eight. About 15 W at 20 Gbps | [sourced] at 16 Gbps; [estimate] at 20 |

The controller needs about 577 signal connections for eight devices
[sourced ball-out, our count].

## Rest of the card

[estimate], anchored on a published cost model of a 220 W graphics card
(Igor's Lab, June 2026).

| Line | 1,000 cards | 100,000 cards |
|---|---:|---:|
| Boot memory only; the model loads from the host | $2 | $1 |
| Power: 3-4 phase core rail, memory and auxiliary rails | $34 | $23 |
| Board: 8 layers | $50 | $17 |
| Bracket, heatsink and fan, backplate, pads | $21 | $13 |
| Clocks, supervisor, connectors, passives | $15 | $10 |
| Assembly, X-ray, test | $26 | $10 |
| Allowance | $12 | $1 |
| **Total** | **$160** | **$75** |

The cooler and assembly lines are lean against the published model and are
more likely to rise than fall.

## What brought the cost down

| Change | Saving per card | Evidence |
|---|---:|---|
| Price memory at the 16 Gb rate instead of twice the 8 Gb rate | about $50 | medium: two spot data points |
| Drop the on-card flash. The model loads from the host's own drive over PCIe in 1-3 s; a small boot memory remains | about $15 | medium-high: link rates are standard; Hailo's cards load from the host [sourced] |
| 8-layer board instead of 10 | about $6 | low-medium: vendor layer pricing; Micron says GDDR6 allows fewer layers [snippet] |
| GlobalFoundries 12 nm instead of TSMC 12 nm | about $1, and $0.4M of masks | low-medium |
| Multi-layer masks for low volume | $0.5-0.9M one-time, adds about $0.50 a die | low |
| Grants | $0.25-0.3M realistic | low |

Not credible today: open-source design tools or open interface designs at
12 nm, wire-bond packaging at these speeds, a second memory source from
China (no GDDR6 product found), and moving the logic to 28 nm (no GDDR6
interface exists there, and the larger die cancels the cheaper wafer).

Dropping flash changes the product slightly: the card holds no model while
powered off, and the driver reloads it at start-up.

## The chip, 12 nm

| Block | Size | Basis |
|---|---|---|
| Logic: 12,800 multipliers, 128-lane float datapath, control | 40-65 million gates, 10-13 mm² | [estimate] |
| On-chip memory, 6.3 MB | 5-7 mm² | [model] size, [estimate] density |
| Eight GDDR6 interfaces | 24-40 mm² | [estimate]; no vendor publishes this |
| PCIe x4 interface | 1-2 mm² | [estimate] |
| **Die** | **about 52 mm² (40-65)** | |

| Cost per chip | Low | Likely | High |
|---|---:|---:|---:|
| Die | $3.10 | $4.90 | $8.20 |
| Package, 1,200-1,400 balls | $8 | $12 | $18 |
| Test and royalties | $0.40 | $1.10 | $3 |
| **Total** | **$12** | **$18** | **$30** |

One-time programme cost, in millions of dollars [estimate]:

| Item | Low | Likely | High |
|---|---:|---:|---:|
| Interface licences: GDDR6 at 20 Gbps, PCIe, clocking | 2.5 | 4.5 | 8 |
| Design and verification | 5 | 8 | 18 |
| Design software and compute | 1 | 2 | 4 |
| Masks | 1 | 1.5 | 4 |
| Prototype wafers, package and test development, qualification | 1 | 2 | 4.5 |
| **Total** | **11** | **18** | **36** |

At 16 Gbps the licence line is about $2M lower. Licence and design-house
fees are not public; these lines are the least certain.

## Power

| Part | Watts | Mark |
|---|---:|---|
| Eight memory devices | 12-16 | [sourced] at 16 Gbps, [estimate] at 20 |
| Eight GDDR6 interfaces | 8-14 | [estimate]; unpublished |
| Logic | 2-5 | [estimate] |
| PCIe, fan | 1-2 | [estimate] |
| Power conversion loss | 3-6 | [estimate] |
| **Card** | **27-43** | |

## A prototype at full memory speed

The Achronix VectorPath S7t-VG6 development card carries a programmable chip
with eight built-in GDDR6 interfaces and 16 GB of GDDR6, 512 GB/s in total
[sourced]. That is this card's memory system, for sale today at a list price
of $8,495 in 2023 [sourced]. The plan assumed a prototype could only run
slowly. On this board the memory side can run at product speed. Whether its
logic can host 12,800 multipliers at 250 MHz is not yet checked.

## What the card is worth

| | This card (target) | RTX 5060 Ti 16 GB | RTX 5070 Ti 16 GB |
|---|---|---|---|
| Street price, November 2026 | $399-599 [proposed] | $830 [sourced] | $1,566 [sourced] |
| Speed, 8B model, single user | 96-118 [model] | 75 [sourced] | 125 [sourced] |
| Power while generating | 27-43 W [estimate] | 173 W [sourced] | not found |
| Tokens per second per watt | about 3 [derived] | 0.47 [sourced] | |
| Power cable, slots | none, one | required, two | required, two or more |

- **Price.** Below every 16 GB graphics card on sale, at comparable
  single-user speed.
- **Efficiency.** About six times the tokens per watt of the one graphics
  card with a published measurement. Against that card the saving is about
  135 W: roughly $210 a year running continuously at the US residential
  rate, $70 at eight hours a day [derived from sourced tariffs].
- **Fit.** One slot and no power cable. Eight to ten slot-powered cards fit
  a standard 2U server [sourced for a comparable 72 W card], and small or
  industrial PCs that cannot take a graphics card can take this.
- **Privacy at a fixed cost.** Against small hosted proprietary models at
  $0.25-0.40 per million output tokens, a $499 card pays back in about five
  to eight months of continuous use [derived].

What a sceptical buyer will say:

- **Hosted open 8B models are very cheap.** At $0.04-0.08 per million tokens
  [sourced], payback is two to four years of continuous use. Against those,
  the case is privacy and control, not cost.
- **Graphics cards serve many users at once far better.** With batching, one
  RTX 5060 Ti reaches about 2,100 tokens/s in aggregate [sourced]. Our
  engine handles one stream at a time. It is a single-user or
  few-user device unless batching is designed in.
- **It only runs language models, up to about 14B.**
- **Nothing is built.** Speed and power are modelled.

## Risks

| Risk | Detail | Response |
|---|---|---|
| GDDR6 is being wound down | Suppliers scaling back; Micron's parts obsolete; Samsung's page shows a discontinuation banner; no vendor longevity statement found | Ask Samsung and SK hynix for a supply commitment before committing to the chip. Samsung is reported ramping GDDR6 for a car maker [snippet]. Consider a lifetime buy |
| 20 Gbps interface may not exist on 12 nm | Only 16 Gbps is confirmed | Card and memory are specified for 20; the fallback is 16 on the same hardware |
| Memory price | Rising through 2027 | Price the card as memory plus margin |
| Memory read efficiency | Speeds assume the full raw rate | First question for the interface vendor |
| Single-stream only | Weak against batching | Evaluate batched generation in the engine design |

## What to do next

1. Ask Innosilicon and Cadence: GDDR6 interface at 20 Gbps on a 12-14 nm
   process, with area, power, achievable read efficiency and licence terms.
   Ask OpenEdges whether its 12 nm interface is still offered.
2. Ask Samsung and SK hynix sales for 16 Gb GDDR6 20 Gbps contract pricing at
   8,000 and 800,000 pieces and a statement of how long the part will be
   made. Ask the broker for a quote on its stock.
3. Price the Achronix development card and check whether the engine fits it.
4. Ask two design houses for a budgetary turnkey quote.
5. Get board, assembly and package quotes.

## Sources

- Memory parts and power: [SK hynix datasheet](https://www.uttc.com.tw/wp-content/uploads/2025/12/H56G42AXXXX014_rev1.1.pdf),
  [Samsung GDDR6](https://semiconductor.samsung.com/dram/gddr/gddr6/),
  [broker stock](https://api.fusionww.com/v1/catalog/products/K4ZAF325BC-SC20)
- Memory prices and outlook: [DRAMeXchange](https://www.dramexchange.com/),
  [Silicon Data](https://www.silicondata.com/blog/may-2026-ram-price-update),
  [TrendForce](https://www.trendforce.com/presscenter/news/20260930-13258.html),
  [Bernstein forecast](https://www.notebookcheck.net/DRAM-crisis-Analysts-expect-drastic-price-drop-in-2028.1337992.0.html)
- Interface designs: [OpenEdges 12 nm](https://design-reuse.com/news/50110/openedges-six-semi-gddr6-phy-12nm.html),
  [Innosilicon](https://innosilicon.com/ip-solution/gddr6x&6),
  [Cadence 22 Gbps on N5](https://www.design-reuse.com/news/news53025.html)
- Prototype: [Achronix Speedster7t](https://achronix.com/speedster7t),
  [VectorPath card price](https://www.design-reuse.com/news/news54081.html)
- Card: [Igor's Lab cost model](https://www.igorslab.de/sapphire-radeon-rx-9070-gre-lueckenfueller-kalkulatorisches-ventil-oder-doch-beides/11/),
  [board layer pricing](https://atlaspcb.com/blog/multilayer-pcb-cost-scaling-optimization),
  [Hailo host loading](https://github.com/hailo-ai/hailort)
- Chip: [wafer and mask prices](https://siliconanalysts.com/data/wafer-pricing),
  [design cost ranges](https://anysilicon.com/news/how-much-does-asic-design-cost-in-2026-real-price-ranges-by-process-node/),
  [shuttle prices](https://europractice-ic.com/schedules-prices-2026/)
- Market: [GPU street prices](https://computingforgeeks.com/gpu-prices/),
  [GPU speeds in Ollama](https://computingforgeeks.com/rtx-5070-ti-vs-5060-ti-local-ai/),
  [GPU power measurement](https://inventivehq.com/blog/gpu-power-limit-tokens-per-watt),
  [batched throughput](https://arxiv.org/html/2601.09527v1),
  [hosted model prices](https://openrouter.ai/meta-llama/llama-3.1-8b-instruct),
  [US electricity prices](https://www.eia.gov/electricity/monthly/epm_table_grapher.php?t=epmt_5_3),
  [slot-powered card density](https://lenovopress.lenovo.com/lp1717-thinksystem-nvidia-l4-24gb-pcie-gen4-passive-gpu)
