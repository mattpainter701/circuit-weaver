# Validation Codes

Circuit Weaver's validation pipeline runs a set of check categories. Each produces a `ValidationCheckResult` with status `PASS`, `WARN`, or `FAIL` and zero or more `ValidationIssue` items.

In `--strict` mode, warnings are promoted to errors.

## Hard-Gated Categories

Three validation categories are **hard-gated** at generation time — `generate_artifacts` always blocks on errors in any of them, regardless of `--no-require-valid`:

| Category | Purpose |
|-|-|
| `structural` | IR integrity: every block has a ref, every interface has a target. |
| `implementation` | Resolution results: footprints bound, symbols complete, pins consistent. |
| `placement_readiness` | **Sprint 41** — schematic is physically wired enough to forward-annotate to a PCB. |

`placement_readiness` promotes the following previously-soft codes:

- `single-pin-net` — a non-power signal net terminates at a single pin.
- `undriven-net` — a net has only input-side contributors and no driver.
- `i2c-missing-pullup` — an I2C_SDA / I2C_SCL net has no pull-up (a template strap or a resistor from the net to a supply rail).
- `spi-floating-cs` — a chip-select pin is unhandled.
- `uart-unpaired` — a TX net has no matching RX (or vice versa).
- `floating-enable` — a regulator enable is unconnected (the part won't start).
- `floating-power-pin` — an IC power pin has no rail assignment.
- `unverified-pinout` — a stub-pinout IC lacks an explicit pin_map / `pinout_verified: true`.
- `orphan-interface` — **new Sprint 41** — a block declared an interface whose net no other block consumes.

The category also carries one **warning**, which never blocks generation or placement:

- `ground-domains-not-separated` — the design has more than one [ground domain](#ground-domains) after `ground_bridges` merging. Automatic placement does not keep ground domains apart and the design cannot yet declare a clearance between them, so parts of different domains can be placed side by side. See [ground domains in placement](#ground-domains-in-placement).

`--no-require-valid` still bypasses **soft** electrical warnings: crystal-load tolerance, rc/lc-filter cutoff hints, cap-voltage derating hints, power-budget definition gaps, thermal margin warnings, signal-integrity termination hints.

## Check Categories

### feedback-divider

**What it checks:** Voltage divider ratios on regulator feedback (VREF) pins.

**Severity:** Error if divider ratio produces Vout outside ±10% of target.

**Fix:** Adjust R_top or R_bottom to match the regulator's datasheet formula: `Vout = Vref × (1 + R1/R2)`.

---

### rc-lc-filter

**What it checks:** RC and LC filter cutoff frequencies against expected ranges.

**Severity:** Warning if cutoff is far from typical application values.

**Fix:** Recalculate component values using `fc = 1 / (2π × R × C)` or `fc = 1 / (2π × √(L × C))`.

---

### crystal-load

**What it checks:** Crystal oscillator load capacitor coverage — whether the correct CL value is present.

**Severity:** Warning if load caps are missing or values don't match the crystal's specified CL.

**Fix:** Calculate: `CL_ext = 2 × CL_spec − Cstray` (Cstray ≈ 3–5 pF). Typical: 12 pF spec → 18–22 pF external caps.

---

### decoupling

**What it checks:** Bypass capacitor presence on every IC power pin. A capacitor counts only when it returns to the part's own ground for that rail; a capacitor to another ground domain (for example across an isolation barrier), or on a different rail of the same part, is not coverage.

**Severity:** Warning per uncovered power pin.

**Fix:** Add a 100 nF ceramic capacitor (C0G or X7R) close to each VCC/GND pair. Bulk caps (10–100 µF) for regulators.

**Capacitors placed in the design.** Circuit Weaver adds one decoupling capacitor per supply rail of each part that declares supply pins (`power_pins`, in a spec `power_pins_extra`). A capacitor the design already places takes the place of that automatic capacitor, so the rail does not get two:

- The capacitor is a two-terminal `C` part of the design, connected between the net of the part's supply pin and the part's own ground for that rail. A capacitor on another net or to another ground domain does not count.
- Its capacitance is one the automatic pass would accept on that rail: 10 nF to 1 µF by default, the declared bounds when the part data recommends a range, exactly the recommended value when the part data cites a datasheet value. A 10 µF bulk capacitor on the rail is not a decoupling capacitor for any one part.
- The match is one-to-one. Each capacitor serves one part, and each rail of a part takes one capacitor. One capacitor on a rail shared by five parts covers one of them; the other four still get an automatic capacitor. Spare capacitors change nothing.
- Each capacitor, in reference order (`C2` before `C10`), goes to the first part not yet served in this order: a part in the capacitor's own `section`, a part with no capacitor of its own on that rail from its catalog entry or template, then reference order.
- When the part data recommends several capacitors on a rail, a design capacitor counts as one of them and the rest are still added.
- The bulk capacitor added to a part with three or more supply rails is separate and is still added.

`decoupling-explicit` (info) names, per part, the design capacitors that were matched to it.

**Switching automatic decoupling off.** `decoupling: false` on a block, or at the top level of the design, stops the automatic capacitors for that part (see [design IR schema](design-ir-schema.md#switching-it-off-decoupling-false)). The check still runs for such a part, and more strictly: a supply pin is covered only by the part's own catalog or template capacitor, or by a design capacitor matched to that part under the one-to-one rule above. A capacitor shared with other parts on the rail does not pass all of them, and a part that is switched off is matched before the others. `decoupling-option` (error) reports a block whose `decoupling` value is not `true` or `false`.

**Package.** Automatic capacitors are 0402 (decoupling) and 0805 (bulk) unless the design names other packages under `decoupling.footprint` and `decoupling.bulk_footprint` (see [design IR schema](design-ir-schema.md#package-of-automatic-capacitors)).

---

### ground-domains

**What it checks:** Every differently named ground net (`GND`, `AGND`, `GND_ISO`, `PGND_MOTOR` ...) is its own ground domain. A supply rail belongs to the ground that its single-ground parts return to. Any two-terminal part whose ends sit in different domains joins them.

Automatic decoupling uses the same rule: each capacitor returns to the ground pin of the same part. On a part with several grounds (an isolator, a mixed-signal converter) the return is the ground that other parts on that rail use. When no single return can be determined the capacitor is not added.

**Sub-codes:**
- `ground-domain-bridge` — a part joins two ground domains. **Error** when Circuit Weaver added the part (support capacitor or strap); **warning** when the design spec placed it.
- `decoupling-return-unresolved` — warning: no capacitor was added for a rail because its return ground is ambiguous. A capacitor placed in the design from that rail to one of the part's grounds resolves it (see [decoupling](#decoupling)).
- `ground-bridge-declared` — info: a join listed under `ground_bridges` (see [design IR schema](design-ir-schema.md#ground-bridges-ground_bridges)).
- `ground-bridge-unknown-net` — error: a `ground_bridges` entry names a net no part uses.

**Fix:** Return the part to the ground of its own domain, or declare the capacitor explicitly. If the join is deliberate (a net tie, a safety capacitor across a barrier), list the nets under `ground_bridges` with a reason.

#### Ground domains in placement

**What it checks:** Whether the design still has more than one ground domain once `ground_bridges` are merged. A part belongs to the domain of its own ground pins. A part without a ground pin takes the domain its other nets return to. A part wired to two or more domains (an isolator, an isolated converter) spans them.

**Sub-code:** `ground-domains-not-separated` — **warning**, category `placement_readiness`. The message lists the domains and the parts that span them. It states that placement did not keep the domains apart and that no clearance between them is declared. It is reported in three places:

| Where | Field |
|-|-|
| `validate` and `placement_readiness.json` | `warnings[]` and `summary.warnings`; `ready` is unaffected |
| `placement_result.json` and `placement_review_context.json` | `review_warnings[]`, with the parts of each domain and `placed_extents` |
| `place-pcb` and the workflow `place` stage | `placement.layout_review.ground_domains`, and its message in `layout_review.warnings` |

`placed_extents.overlapping_domain_pairs` lists the domain pairs whose bounding boxes overlap on that placement. The box covers the centres of the parts wired to exactly one domain. An empty list is a measurement of one placement; it does not mean the domains were separated on purpose or that any clearance holds.

A single-domain design gets no finding and none of these fields, apart from an empty `warnings` list in `placement_readiness.json`. Because it is a warning, `validate --strict` fails on a multi-domain design.

**Fix:** Review the board by hand: group each domain, put the spanning parts on the boundary, and enforce the required clearance and creepage in the KiCad design rules. If the grounds are joined on purpose, declare them under `ground_bridges`. Field connectors can be pinned to an edge with a `placement` constraint ([place-pcb](cli-reference.md#place-pcb)). Domain-aware placement and a declared clearance are proposed in [ground-domain placement](proposals/placement-ground-domains.md).

---

### inductor-selection

**What it checks:** Switching converter inductor values are within plausible range (0.1 µH – 100 µH).

**Severity:** Warning if outside range.

**Fix:** Recalculate using the converter datasheet's inductor selection formula. Verify Isat > Ipeak × 1.3.

---

### cap-voltage

**What it checks:** Capacitor voltage derating — whether the rated voltage is at least 1.25× the rail voltage (80% derating rule).

**Severity:** Warning if rated voltage is too close to operating voltage.

**Fix:** Select a capacitor with voltage rating ≥ 2× nominal rail voltage (especially for X7R MLCCs, which lose capacitance under DC bias).

---

### net-connectivity

**What it checks:** Net integrity — single-pin nets (dangling wires) and undriven nets (no output or passive driver).

**Sub-codes:**
- `single-pin-net` — Net with only one connection (likely a dangling wire or missing connection).
- `undriven-net` — Net has inputs but no output or passive driver.

**Severity:** Error for single-pin nets, warning for undriven nets.

**Fix:** Connect the dangling wire to its intended destination, or add a no-connect flag if intentional.

---

### enable-pins

**What it checks:** Enable/shutdown pin connectivity on voltage regulators (EN, SHDN, CE pins).

**Sub-codes:**
- `floating-enable` — Enable pin left floating on a regulator.

**Severity:** Warning. A floating enable pin may cause the regulator to not start or oscillate.

**Fix:** Tie EN high through a resistor divider (for delayed startup) or directly to VIN. Tie SHDN high or connect to a control signal.

---

### bus-completeness

**What it checks:** Communication bus integrity — I2C pull-ups, SPI chip select, UART TX/RX pairing.

**Sub-codes:**
- `i2c-missing-pullup` — I2C SDA or SCL line without a pull-up resistor. A template strap or a non-zero resistor placed in the spec from the line to a supply rail counts; a resistor to ground or to another signal does not.
- `spi-floating-cs` — SPI chip select pin left floating.
- `uart-unpaired` — UART TX without matching RX (or vice versa).

**Severity:** Warning.

**Fix:** Add 4.7 kΩ pull-ups for I2C at 3.3V/100 kHz (2.2 kΩ for 400 kHz). Connect SPI CS to a GPIO or tie high/low. Ensure UART TX connects to the peer's RX.

---

### pin-type-conflicts

**What it checks:** Electrical rule check (ERC) for output-to-output driver conflicts on the same net.

**Sub-codes:**
- `output-conflict` — Multiple output drivers on the same net (bus contention).

**Severity:** Error.

**Fix:** Only one output driver per net. Use tri-state buffers or mux if multiple sources need to share a net.

---

## ValidationIssue Fields

Each issue contains:

| Field | Type | Description |
|-|-|-|
| `code` | string | Check code or sub-code (e.g., `single-pin-net`) |
| `level` | string | `error` or `warning` |
| `ref` | string | Component reference designator (e.g., `U1`) |
| `mpn` | string | Manufacturer part number |
| `message` | string | Human-readable description |
| `suggestion` | string | Actionable fix guidance (may be empty) |
