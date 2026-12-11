# Design IR Schema

The Design Intermediate Representation (IR) is the canonical internal format that Circuit Weaver uses to represent a hardware design. It is compiled from the user-facing YAML spec and consumed by the validator, generator, and diff engine.

## YAML Spec → Design IR

```
user YAML spec → normalize → compile → DesignIR
                                          ├─ metadata
                                          ├─ blocks[]
                                          ├─ interfaces[]
                                          ├─ approved_overrides[]
                                          └─ pcb_constraints[]
```

## Top-Level Structure

```yaml
# User-facing YAML spec (input format)
project: "my-design"
version: "1.0"
author: "Engineer Name"

power:
  - section: power
    template: buck
    ref: U1
    ic: AP62300
    params:
      vout: 3.3
      iout_max: 1.2

digital:
  - section: digital
    template: mcu
    ref: U2
    ic: STM32G030F6P6
    params:
      speed_mhz: 64

interfaces:
  - block_id: U1
    name: VOUT
    direction: output
    description: "3.3V regulated supply"

approved_overrides:
  - ref: R1
    field: value
    old: "10k"
    new: "4.7k"
    reason: "Adjusted feedback divider for 3.3V output"

pcb_constraints:
  - type: placement
    ref: C1
    constraint: "within 3mm of U1 pin 5"
```

## DesignIR Dataclass

```python
@dataclass
class DesignIR:
    metadata: dict[str, Any]
    # {"project": str, "version": str, "author": str, ...}

    blocks: list[DesignBlock]
    # Each circuit block (IC + its support passives)

    interfaces: list[DesignInterface]
    # Cross-block connections and boundary ports

    approved_overrides: list[dict[str, Any]]
    # PCB-feedback-approved component substitutions

    pcb_constraints: list[dict[str, Any]]
    # Layout constraints fed back from PCB review

    external_pullups: list[dict[str, Any]]
    # Off-board pull-ups the design relies on (see below)

    ground_bridges: list[dict[str, Any]]
    # Deliberate joins between ground domains (see below)

    decoupling: dict[str, Any]
    # Design default for automatic decoupling (see below)

    components_db: str      # project-local part registry, as authored
    source_path: str        # runtime only: where the spec was loaded from
```

## DesignBlock

Each block represents one subcircuit — an IC and its surrounding passives.

```python
@dataclass
class DesignBlock:
    id: str                    # Unique block identifier
    section: str               # Grouping: "power", "digital", "analog", "comms"
    kind: str                  # "template" (from library) or "component" (raw part)
    ref: str                   # Reference designator (e.g., "U1")
    template_type: str         # Template name (e.g., "buck", "ldo", "i2c_bus")
    ic: str                    # IC MPN (e.g., "AP62300")
    params: dict[str, Any]     # Template parameters (vout, iout_max, etc.)
    value: str                 # Component value (for raw components)
    description: str           # Human-readable description
    mpn: str                   # Manufacturer part number
    required_support: dict     # Support passive requirements
    part_bindings: dict        # Bound part selections
    presentation_group: str    # Schematic grouping hint
    interfaces: list[DesignInterface]  # Block's boundary ports
```

### Block `params` (template-specific)

Parameters vary by template. See [docs/templates.md](templates.md) for per-template parameter schemas. Common parameters:

| Parameter | Type | Description |
|-|-|-|
| `vout` | float | Output voltage (regulators) |
| `vin_min` / `vin_max` | float | Input voltage range |
| `iout_max` | float | Maximum output current (A) |
| `fsw` | float | Switching frequency (Hz) |
| `speed_khz` | int | Bus speed (I2C/SPI) |
| `bus_capacitance_pf` | float | Bus capacitance for pull-up calculation |

## Bare Passives

A resistor, capacitor, inductor or ferrite bead needs no `ic`. Give it a `ref`,
a `value` and its two nets:

```yaml
analog:
  - ref: R1
    value: 10k
    footprint: Resistor_SMD:R_0603_1608Metric   # optional
    section: channel_a                          # optional
    pin_nets_extra: {"1": SENSE_A, "2": GND}
```

- It is accepted under any category. The reference designator must name the
  part: its letters are `R`, `C`, `L` or `FB`.
- It is drawn on the sheet named by its `section`, next to the other blocks of
  that section. Without `section` the category it is listed under names the
  sheet, so an item under `passives:` stays on the `passives` sheet.
- Without `footprint` the package comes from a size in the value text
  (`100nF 0603`), otherwise 0402 for resistors and capacitors and 0805 for
  inductors.
- Under `passives:` only, the kind is also read from the footprint or the value
  text when the designator does not name it.

Any other item without `ic` or `type` is rejected with `missing-ic`, including
an item whose designator names something else (`U7`, `RN1`) and an item with no
`value`. A bare passive is never given an automatic decoupling capacitor of its
own.

## DesignInterface

Interfaces define connections between blocks or to the outside world.

```python
@dataclass
class DesignInterface:
    block_id: str        # Which block owns this interface
    name: str            # Interface name (e.g., "VOUT", "SDA", "GND")
    direction: str       # "input", "output", "bidirectional", "passive"
    description: str     # Human-readable description
```

## Approved Overrides

Component substitutions accepted from PCB feedback:

```yaml
approved_overrides:
  - ref: "R1"           # Reference designator
    field: "value"       # Field being overridden
    old: "10k"          # Original value
    new: "4.7k"         # Approved replacement
    reason: "..."       # Justification
```

## PCB Constraints

Layout constraints fed back from PCB review:

```yaml
pcb_constraints:
  - type: "placement"          # placement | routing | clearance
    ref: "C1"                  # Component reference
    constraint: "within 3mm of U1 pin 5"
  - type: "routing"
    net: "VBUS"
    constraint: "minimum 0.5mm trace width"
```

Records with `kind` are machine-read. `kind: placement` fixes the board outline, a part's position, edge or neighbour. The first three kinds below describe copper; `kind: placement_region` confines parts. Their coordinates are millimetres from the top-left corner of the board outline, the frame `kind: placement` uses.

### Keep-out areas (`kind: keepout`)

```yaml
pcb_constraints:
  - kind: keepout
    id: barrier                     # names the area on the board
    x_mm: 23.75                     # or x1/y1/x2/y2 corners
    y_mm: 0
    width_mm: 2.5
    height_mm: 30
    excludes: [tracks, vias, copper_pour]   # default: [footprints]
    layers: [F.Cu, B.Cu]            # optional; default: every copper layer
    reason: "Barrier between the logic and isolated sections"
```

| Field | Meaning |
|-|-|
| `excludes` | Any of `footprints`, `tracks`, `vias`, `copper_pour`, `pads`. Omitted, the area excludes `footprints` only, as before this field existed. |
| `layers` | Copper layers the area applies to, by KiCad name. Only with a copper exclusion. |
| `reason` | Required when copper is excluded. |
| `id` | Letters, digits, `_`, `-`, `.`; unique among copper keep-outs. Defaults to `target`, else `keepout_<n>`. |

- `footprints` keeps parts out during placement. An area without it does not: a part may straddle it with its pads on either side.
- Any of `tracks`, `vias`, `copper_pour`, `pads` makes the area a KiCad rule area named `cw-keepout:<id>` with the matching restrictions. The workflow `build` stage (`build-pcb --design`) writes it after the footprint check, `place` and `route` keep it, and each stage lists it under `copper_keepouts` in its report.
- KiCad's Specctra export carries the area to the router and KiCad DRC reports copper inside it (`items_not_allowed`).
- A pad inside an area that excludes `tracks` or `pads` stops `place` and `route` with `pad-in-copper-keepout` ([validation codes](validation-codes.md#copper-keep-outs-and-pours)).
- Recovery passes that add or repair copper natively after routing (`route_repair_open_connections`, the whole-board `ground_plane` option) refuse a board that carries rule areas.

### Isolation between ground domains (`kind: isolation`)

```yaml
pcb_constraints:
  - kind: isolation
    domains: [GND, GND_ISO]   # one ground net of each domain; omit for every pair of domains
    clearance_mm: 6.4         # copper to copper between nets of the two domains; required
    creepage_mm: 8.0          # optional surface distance, not below clearance_mm
    reason: "Reinforced insulation, 300 V working voltage"   # required
    evidence_ids: []          # optional
```

Copper of one domain closer than `clearance_mm` to copper of the other is a KiCad DRC error on the placed and routed board; this covers tracks, vias, pads and pours. The numbers are authored: there is no default, and the tool does not claim that a board meets a safety standard. Validation and the build fail closed on a record that could not be enforced ([validation codes](validation-codes.md#isolation-between-domains)).

`build` writes one rule per covered pair to `<board>.kicad_dru`, which each later stage copies beside its board. A rule lists the nets of both sides by name in its condition, so no net class or project setting changes. A source project that already has a design-rules file is refused; the two are not merged.

### Copper pours in a region (`kind: copper_pour`)

```yaml
pcb_constraints:
  - kind: copper_pour
    id: iso_gnd
    net: GND_ISO
    layers: [F.Cu]
    x_mm: 26.25
    y_mm: 0
    width_mm: 23.75
    height_mm: 30
```

`plane-pcb --design design.yaml` pours every region in one run, each net inside its own rectangle on its own layers, as zones named `cw-pour:<id>`. The `--plan` file then holds the fill settings and `protected_connections` only. Without `--design`, or when the design has no `copper_pour` record, `plane-pcb` pours the plan's single net over the whole board as before.

Refused, before the board is changed: regions that overlap on a shared layer, a region that reaches into a keep-out excluding `copper_pour`, a region outside the outline, a net the board does not have, and a pour that nothing of its net connects to on a layer. The rules file that travels with the board applies to pours as well: KiCad's zone filler keeps a pour back from copper of another domain by the distance an `isolation` record declares, and the poured board is published only after it passes KiCad DRC with those rules.

### Placement regions (`kind: placement_region`)

A rectangle that the courtyard of every part it confines must stay inside. Use one per isolated section (and,
optionally, one for the main section) to keep ground domains apart during automatic placement.

```yaml
pcb_constraints:
  - {kind: placement, target: board, board_width_mm: 80, board_height_mm: 40}   # required with regions
  - kind: placement_region
    id: iso_a                   # letters, digits, '_', '-', '.'; unique
    x_mm: 41.25                 # or x1/y1/x2/y2 corners
    y_mm: 0
    width_mm: 38.75
    height_mm: 40
    domain: GND_ISO_A           # a ground net: every part whose ground evidence puts it in that domain
    members: [R7]               # optional explicit references; domain and members may be combined
    reason: "Isolated section A"   # required
  - {kind: placement, target: U5, x: 40, y: 20, rotation: 270}   # parts spanning two domains: fix them on the barrier
```

| Field | Meaning |
|-|-|
| `domain` | A ground net. The region confines the parts `partition_ground_domains` assigns to that domain, after `ground_bridges`. |
| `members` | Part references confined to the region. A part that spans two domains cannot be a member. |
| `reason` | Required. |

Membership:

- A part with no ground evidence follows its support owner, else the region it shares the most signal nets (not
  grounds, not supply rails) with. A tie or no connection leaves it free. Every inference is reported.
- Parts that span two or more domains (isolators, isolated converters) are never confined. Fix them across the
  barrier with `kind: placement` x/y; an unfixed one gets the warning `placement-region-spanning-part-not-fixed`.
- A region may also cover the main domain, so the logic parts keep to their area.

Placement keeps every confined courtyard inside its region in seeding, cost, legalization, every search move, the
reference-tidy retries and connector slot swaps (connectors trade slots only within one region). A part outside its
region is a hard defect. A connector (category `connector`, `usb` or `rf`, or a `J` reference) confined to a region
without an authored edge or fixed position is drawn to the board edges the region touches; a region that touches no
board edge gives it no preference. Regions are scored by the Python scorer: `auto` uses it, `rust` is refused.

Refused when the spec is loaded: a missing `reason`, a non-positive size, neither `domain` nor `members`, an unknown
key, two regions with one id, overlapping regions, two regions for one ground net, and a part listed in two regions.
Reported by `validate` and blocking at `place` ([validation codes](validation-codes.md#placement-regions)): an unknown
domain or part, a part in two regions, a region off the board or without a declared outline, a fixed part outside its
region, and a region whose parts cannot fit.

`placement_result.json` (review and `place`) carries a `placement_regions` block: each region with its members,
inferred memberships, unconfined and spanning parts, connector edge preferences, parts outside their region, and the
measured `overlapping_domain_pairs` and `min_inter_domain_courtyard_distance_mm`. `placement_readiness.json` lists the
regions and their members. Coordinates are relative to the board outline's top-left corner.

## Project-Local Parts (`components_db`)

Parts the shipped catalog does not cover live in a JSON registry owned by the
design (format: `ComponentRegistry.load_json`).

```yaml
components_db: parts/components.json   # file or directory of *.json
```

- A relative path resolves against the spec file's directory first, then the
  current working directory.
- Without `components_db`, a `components.json` beside the spec is used.
- A declared registry that cannot be found is an error; it is never ignored.
- Parts load into a per-design overlay of the builtin registry, so they are
  not visible to other designs resolved in the same process.

## External Pull-ups (`external_pullups`)

Some boards rely on pull-ups that another board supplies: a memory module's
sideband bus is pulled up by the motherboard, an add-in card's SMBus by the
host. Declare those nets instead of fitting duplicate on-board resistors:

```yaml
external_pullups:
  - nets: [HSCL, HSDA]
    provided_by: "Host motherboard (JEDEC DDR5 sideband)"   # required
    rail: VDD_IO_1V0                                        # optional
    reference: "JESD308"                                    # optional
```

Declared nets skip the I2C missing-pull-up check and are never given
synthesized pull-ups by `auto_repair`. The declaration is itself validated:

| Code | Level | Meaning |
|---|---|---|
| `external-pullup-declared` | info | Accepted; the assumption is reported in every validation run |
| `external-pullup-unknown-net` | error | No component uses the named net |
| `external-pullup-not-at-boundary` | error | No connector carries the net off the board |

Entries without `provided_by`, with an empty `nets` list, or with unknown keys
are rejected when the spec is normalized.

## Ground Bridges (`ground_bridges`)

Each differently named ground net is a separate ground domain. Validation
reports any part that joins two of them (`ground-domain-bridge`), and automatic
decoupling never does. When the design joins grounds on purpose, for example
with a net tie or a safety capacitor across an isolation barrier, declare it:

```yaml
ground_bridges:
  - nets: [GND, GND_ISO]                                   # two or more nets
    reason: "Safety capacitor across the isolation barrier" # required
```

Declared nets are treated as one domain, and each declaration is reported as
`ground-bridge-declared` (info) in every validation run. A declaration naming a
net that no part uses is an error. Entries with fewer than two nets, without
`reason`, or with unknown keys are rejected when the spec is normalized.

Placement uses the same merged domains. A design that still has more than one
ground domain gets the `ground-domains-not-separated` warning, because automatic
placement does not keep domains apart
([validation codes](validation-codes.md#ground-domains-in-placement)).

## Automatic Decoupling

A part that declares supply pins (`power_pins`, in a spec `power_pins_extra`)
gets one 100 nF capacitor per supply rail, returning to the part's own ground,
and a 10 µF bulk capacitor when it has three or more rails. The top-level
`decoupling` key and a block's own `decoupling` control this as design data. The same supply-pin
declaration is what places the KiCad power flags, so it cannot be left out to
avoid the capacitors.

A capacitor the design already places takes the place of the automatic one:

```yaml
digital:
  - ic: MY_LOGIC_IC
    ref: U1
    section: logic
    power_pins_extra: {"1": VDD_3P3, "8": GND}
  - ref: C1                    # counts as U1's decoupling capacitor
    value: 100nF
    footprint: Capacitor_SMD:C_0603_1608Metric
    section: logic
    pin_nets_extra: {"1": VDD_3P3, "2": GND}
```

The capacitor must sit between the net of the supply pin and the part's own
ground for that rail, and have a capacitance the automatic pass would accept
there (10 nF to 1 µF by default). Capacitors are matched to parts one-to-one,
so one capacitor on a rail shared by five parts covers one of them and the
other four still get an automatic capacitor. The full matching rule is under
[decoupling](validation-codes.md#decoupling); validation lists each match as
`decoupling-explicit`.

### Switching it off (`decoupling: false`)

To place a part's decoupling capacitors yourself, switch the automatic ones
off on that block, or for the whole design with a block able to switch them
back on:

```yaml
decoupling: false              # design default; same as {auto: false}

digital:
  - ic: MY_LOGIC_IC
    ref: U1                    # no automatic capacitors (design default)
    power_pins_extra: {"1": VDD_3P3, "8": GND}
  - ic: MY_LOGIC_IC
    ref: U2
    decoupling: true           # this part keeps its automatic capacitors
    power_pins_extra: {"1": VDD_3P3, "8": GND}
```

- `decoupling` on a block is `true` or `false` and works on component and
  template blocks alike. It is the same key the `connector` template uses for
  its input capacitor.
- A block's own value wins over the design default. Without either, automatic
  decoupling is on.
- Only capacitors of the automatic pass are affected, including the bulk
  capacitor of a part with three or more rails. Capacitors that a template
  builds or that a part's catalog entry lists stay.
- A part that is switched off is still checked. Decoupling coverage reports
  each supply pin until a capacitor of the design is matched to that part, one
  capacitor per part on the rail: a single capacitor does not pass five parts.
  Such parts are matched before parts that still have automatic decoupling.
- A value that is not a boolean is an error: `decoupling-option` on a block,
  and a rejected spec at the design level, as is an unknown key in the mapping.
- At the top level a list named `decoupling` is a category of blocks, like any
  other category name.

### Package of automatic capacitors

Automatic capacitors use 0402 for decoupling and 0805 for bulk unless the
design states otherwise:

```yaml
decoupling:
  footprint: Capacitor_SMD:C_0603_1608Metric        # decoupling capacitors
  bulk_footprint: Capacitor_SMD:C_1206_3216Metric   # bulk capacitors
```

- Either key may be given alone, with or without `auto`.
- A package that a part's own data names for a recommended capacitor still
  wins. A recommended value with no package takes `footprint` below 1 µF and
  `bulk_footprint` from 1 µF up.
- Capacitors the design places itself, and capacitors a template builds, keep
  their own packages.
- A package must be written `Library:Footprint`; anything else is rejected when
  the spec is normalized. A package missing from the local KiCad footprint
  libraries is reported as `footprint-library-missing` on `decoupling.footprint`
  or `decoupling.bulk_footprint`.

## Compilation

The YAML spec is compiled to Design IR by `compile_design_ir()`:

1. **Normalize** — standardize field names, resolve aliases
2. **Resolve components** — look up ICs in registry → KiCad lib → JSON DB → EasyEDA
3. **Expand templates** — each block's template generates support passives
4. **Build interfaces** — extract boundary ports from block definitions
5. **Carry overrides** — merge `approved_overrides` and `pcb_constraints`

The resulting `DesignIR` is consumed by:
- `validate_design()` — runs the 10-check validation pipeline
- `generate_artifacts()` — produces KiCad schematic files
- `diff_designs()` — compares two IR instances structurally
