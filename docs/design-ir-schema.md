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
