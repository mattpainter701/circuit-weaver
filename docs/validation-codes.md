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

- `ground-domains-not-separated` — the design has more than one [ground domain](#ground-domains) after `ground_bridges` merging. Without [placement regions](#placement-regions) automatic placement does not keep ground domains apart, so parts of different domains can be placed side by side. The message says whether the design declares a clearance between every pair of domains ([isolation between domains](#isolation-between-domains)) and what its placement regions cover. See [ground domains in placement](#ground-domains-in-placement).
- `placement-region-spanning-part-not-fixed` — a part spans two ground domains, the design has placement regions, and the part has no fixed position ([placement regions](#placement-regions)).

Errors of [placement regions](#placement-regions) (`placement-region-*`) are in this category too and block readiness.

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

**Sub-code:** `ground-domains-not-separated` — **warning**, category `placement_readiness`. The message lists the domains and the parts that span them. It states that placement did not keep the domains apart, and either that no clearance between them is declared or, when `kind: isolation` records cover every pair of domains, that a clearance is declared and checked by KiCad DRC (`inter_domain_clearance_declared`). The warning stays in both cases: placement does not use the declared distance. It is reported in three places:

| Where | Field |
|-|-|
| `validate` and `placement_readiness.json` | `warnings[]` and `summary.warnings`; `ready` is unaffected |
| `placement_result.json` and `placement_review_context.json` | `review_warnings[]`, with the parts of each domain and `placed_extents` |
| `place-pcb` and the workflow `place` stage | `placement.layout_review.ground_domains`, and its message in `layout_review.warnings` |

`placed_extents.overlapping_domain_pairs` lists the domain pairs whose bounding boxes overlap on that placement. The box covers the centres of the parts wired to exactly one domain. An empty list is a measurement of one placement; it does not mean the domains were separated on purpose or that any clearance holds.

A single-domain design gets no finding and none of these fields, apart from an empty `warnings` list in `placement_readiness.json`. Because it is a warning, `validate --strict` fails on a multi-domain design.

With `kind: placement_region` records the warning changes:

- `validate` keeps it (nothing is placed yet). The message says whether the regions cover every domain and that the place stage measures them; the finding carries `placement_regions` with `source: declared`.
- On a placement (`placement_result.json`, `place`) it is dropped when every domain present is covered by a region, no region finding blocks, and no part lies outside its region. Otherwise it stays, says which domains are uncovered or how many parts are outside, and carries `placement_regions` with `source: placement`.

**Fix:** Declare a [placement region](#placement-regions) per domain, fix the spanning parts on the boundary, and declare the required distance with a `kind: isolation` record and the barrier with a copper `kind: keepout` ([design IR schema](design-ir-schema.md#pcb-constraints)). If the grounds are joined on purpose, declare them under `ground_bridges`. Field connectors can be pinned to an edge with a `placement` constraint ([place-pcb](cli-reference.md#place-pcb)); a connector confined to a region is drawn to the board edges that region reaches.

#### Placement regions

**What it checks:** `kind: placement_region` records ([design IR schema](design-ir-schema.md#placement-regions-kind-placement_region)) against the parts of the design (including generated support parts) and the declared board outline.

**Sub-codes** (category `placement_readiness`):
- `placement-region-unknown-domain` — error: `domain` is not a ground net of any part.
- `placement-region-duplicate-domain` — error: two regions name domains that `ground_bridges` join into one.
- `placement-region-unknown-member` — error: `members` names a part the design does not have.
- `placement-region-member-conflict` — error: a member belongs to another region through its ground domain.
- `placement-region-member-spans-domains` — error: a member spans two or more ground domains; such parts are never confined.
- `placement-region-outside-board` — error: the rectangle leaves the board outline.
- `placement-region-without-board` — error: the design declares no board outline, so the rectangle describes nothing.
- `placement-region-fixed-part-outside` — error: a confined part is fixed outside its region (validate checks the fixed point; placement checks the real courtyard).
- `placement-region-spanning-part-not-fixed` — warning: a part that spans domains has no fixed position. It is placed freely; fix it across the barrier.
- `placement-region-membership-inferred` — info: a part with no ground evidence was confined through its support owner or the signal nets it shares with a region.

Refused earlier, when the spec is normalized: a missing `reason`, a non-positive size, neither `domain` nor `members`, unknown keys, a repeated `id`, overlapping regions, two regions for one ground net, and a part listed in two regions.

**At placement.** The same findings, measured with the real courtyards, plus `placement-region-capacity` (the courtyards of a region's parts, with the part gap, need more area than the region has, or a part fits in no orientation), block the placement: the search is not run, `quality.review_required` is true, `placement_result.json` has `placement_regions.status: blocked`, and `place` fails with `placement-region-blocked` naming the region. A courtyard outside its region after the search is a hard defect (`constraint_evaluation.violations[].kind: placement_region`).

`placement_regions` in `placement_result.json` (review and `place`) lists each region and its members, `inferred_memberships`, `unconfined_parts`, `spanning_parts`, `uncovered_domains`, `connector_edges`, `parts_outside_region`, `blockers` and `measured` (`overlapping_domain_pairs`, `min_inter_domain_courtyard_distance_mm` and the closest pair). `placement_readiness.json` lists the regions, their members and the inferred memberships under `placement_regions`.

**Fix:** Correct the record, enlarge or move the region, or move the fixed part.

#### Isolation between domains

**What it checks:** Each `kind: isolation` record in `pcb_constraints` against the design's ground domains. Every net is assigned to a domain: a ground net to its own, any other net to the domain of the parts that use it and have exactly one ground. A net reached only through two-terminal parts takes the domain on their far side when they agree.

**Sub-codes** (category `electrical`):
- `isolation-declared` — info: a record was accepted. The message gives the two domains, the authored clearance and creepage, and the reason.
- `isolation-unknown-domain` — error: `domains` names a net that is not a ground net of any part.
- `isolation-domains-bridged` — error: the two domains are declared one domain by `ground_bridges`.
- `isolation-no-domains` — error: a record without `domains` applies to every pair of domains, and the design has fewer than two.
- `isolation-duplicate-pair` — error: two records cover the same pair of domains.
- `isolation-net-spans-domains` — error: a net is used by single-ground parts of both domains. A net cannot be on both sides of a barrier.
- `isolation-net-unassigned` — warning: nets with no ground-domain evidence, which the rules do not cover. The message lists them.

A record without `clearance_mm` or `reason`, with a non-positive distance, with `creepage_mm` below `clearance_mm`, or with unknown keys is rejected earlier, when the spec is normalized.

The distances are authored. Circuit Weaver supplies no default and claims no compliance with any safety standard; KiCad DRC measures copper against the authored numbers on the placed and routed board.

**On the board.** The workflow `build` stage (`build-pcb --design`) writes one KiCad rule per covered pair into `<board>.kicad_dru` and reports it under `validation.isolation_rules`. KiCad ignores a rules file it cannot parse without any error, so `build` first proves each rule on a probe board (`kicad_probe`) and publishes nothing when KiCad does not report it. `place` and `route` fail with `isolation-distance-violated` when copper of the two domains is closer than declared.

**Fix:** Correct the domain nets or the record. For `isolation-net-spans-domains`, find the part that connects a net of one side to the other side.

#### Copper keep-outs and pours

**What it checks:** `kind: keepout` records that exclude copper and `kind: copper_pour` regions.

**Sub-codes:**
- `copper-pour-unknown-net` — error (`electrical`): a region names a net no part uses.
- `copper-pour-conflict` — error (`electrical`): two regions overlap on a shared layer, or a region reaches into a keep-out that excludes `copper_pour`.
- `pad-in-copper-keepout` — returned by `place-pcb`, `autoroute` and the workflow `place` and `route` stages, before any routing: a pad lies inside an area that excludes `tracks` or `pads`. The message names each part, pad, area and layer. A courtyard over the area is not a finding.

Malformed records (unknown `excludes` value or layer, no rectangle, no `reason` on a copper keep-out, a repeated `id`) are rejected when the spec is normalized. `build` rejects a keep-out that reaches outside the board outline.

**Fix:** Move the part or the area. A part may straddle an area that excludes copper only, with its pads on either side.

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
