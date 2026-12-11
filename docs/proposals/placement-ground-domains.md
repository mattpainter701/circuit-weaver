# Proposal: ground-domain placement and inter-domain clearance

Status: proposal. Tracks issue #78 (placement ignores ground domains; connectors are not placed at a board edge).

Implemented so far:

- Stage 0: placement reports `ground-domains-not-separated`
  ([validation codes](../validation-codes.md#ground-domains-in-placement)).
- Stage 1: `kind: isolation` records, the net-to-domain map, two-sided KiCad rules written by `build`
  ([validation codes](../validation-codes.md#isolation-between-domains)).
- Part of stage 4: an authored copper keep-out (`kind: keepout` with `excludes`) reaches the board as a KiCad rule area
  and the router respects it. The strip is authored, not derived from domain regions.
- Outside the staged plan: `kind: copper_pour` regions, so each domain can have its own ground pour
  ([design IR schema](../design-ir-schema.md#pcb-constraints)).
- Stage 2, authored: `kind: placement_region` records
  ([design IR schema](../design-ir-schema.md#placement-regions-kind-placement_region),
  [validation codes](../validation-codes.md#placement-regions)). The author draws the floorplan; the optimizer keeps
  each part in its region. Option B's automatic floorplan (step 2, slicing the board by area share) is not built.
- Stage 5: a connector confined to a region, without an authored edge or fixed position, is drawn to the board edges
  its region touches.

Today an isolated board is laid out by declaring one region per domain, fixing the parts that span domains across the
barrier, drawing the barrier as a copper keep-out and declaring the distance; the workflow then enforces all of them
through `route`. Without regions, placement still interleaves domains. The sections below describe the engine before
stage 1 unless they say otherwise.

## The gap

On a design with several galvanically isolated sections, `build`, `place` and `route` complete and KiCad DRC is clean, while parts of different sections are interleaved, field connectors sit inside the board, and tracks of different domains run at the default clearance. The engine has a ground-domain model for validation and decoupling. Placement, rule export and routing do not use it.

## What the engine does today

### Ground-domain model

| Piece | Where | Behaviour |
|-|-|-|
| Ground net test | `component_db.is_ground_net` | By name: `GND`, `AGND`, `PGND`, `VSS` ... and `<prefix>_*`. |
| A part's grounds | `component_db.component_ground_nets` | Ground nets on the part's own pins. |
| Net to ground | `component_db.infer_rail_returns` | Every non-ground net on a part with exactly one ground (and more than two pins) returns to that ground. |
| Domain partition | `component_db.partition_ground_domains` (new) | Domains after `ground_bridges` merging; per domain the parts wired to it; `spanning` parts (two or more domains); `unassigned` parts (no ground evidence). |
| Bridge check | `dispatcher._validate_ground_domains` | `ground-domain-bridge`, `ground-bridge-declared`, `ground-bridge-unknown-net`. |
| Declared joins | `design_ir._normalize_ground_bridges` | `ground_bridges: [{nets, reason}]`. |

`partition_ground_domains` repeats the union-find of `_validate_ground_domains` (same rule: a declaration naming an unused net merges nothing). The validator should call the shared function when it is next touched.

### Placement

Two entry points share one optimizer:

- Review artifacts: `placement_pipeline.generate_placement_review` flattens the assembly manifest (`build_placement_inventory`) and calls `placement_optimizer.optimize_placement`.
- Native board: `pcb_layout.place_pcb` → `_place_pcb_once` builds one `ComponentDef` per footprint from pad nets, copies `block_id`, `functional_section` and support ownership from the design (`_design_intent`), and calls the same `optimize_placement`.

`optimize_placement` runs `_build_constraint_plan` → `_init_placements` (category anchors `_ZONE_ANCHORS`; for 40 or more root parts `_family_grid_seed_positions`) → `_topology_relaxed_seed` → annealing with `_perturb` → `_legalize_overlaps` → `_refine_placement` → `_refine_interchangeable_connector_slots` → `_build_result`. Candidates are ranked by `(hard defects, cost)`; the cost is `_total_cost` or the native scorer.

Cost terms and what they do to ground domains:

| Term | Effect on domains |
|-|-|
| `_cost_connectivity` | Attracts parts that share nets. `_net_weight` gives ground nets 0 and supply rails 0.5, so a domain is held together only by its signals. Isolators and isolated converters share nets with both sides and pull the two domains toward each other. |
| `_cost_functional_grouping` | Cohesion of root parts with the same `block_id`, else the same `functional_section` (`_functional_group_key`). Pair distance is capped at 20 mm, weight 0.2. A spec block is usually one IC, and the section is the spec section the block sits under (`power`, `connectors` ...), which is ignored whenever `block_id` is set. Neither identifies an isolated channel. In the generated samples the only multi-part group is a pull-up pair. |
| `_cost_zone` | Pulls each part to its category anchor. Every connector of every domain is pulled to the same anchor, and so is every part with an unknown category. This works against separation. |
| `_cost_compactness` | Pulls all movable parts into one centred island. |
| `_cost_edge_affinity` | Soft pull of `connector`, `usb`, `debug` and `rf` parts to the nearest edge: `8 * (distance - target)^2`. |
| `_cost_noise_separation` | The only pairwise repulsion: power roots against RF, clock, analog and sensor roots inside 12 mm, by category. |
| `_cost_supplied_constraints` | Authored keepouts, edge rules and `near` affinities. |

No term repels parts of different domains, and there is no region or partition concept. The grid seed orders `block`/`section` units by connectivity only.

Placement constraints that `_build_constraint_plan` applies: `kind: placement` with board size and gaps, fixed `x`/`y`, `edge` (optional `rotation`, `max_distance_mm`), or `near` with `max_distance_mm`; and `kind: keepout` rectangles, which exclude every part. All other kinds are recorded as `deferred`.

### Connectors at an edge

The mechanism exists and needs no code:

```yaml
pcb_constraints:
  - {kind: placement, target: J3, edge: right, rotation: 0, max_distance_mm: 0.5}
```

Without it a connector only has the soft nearest-edge term, which loses to connectivity and compactness on a dense board, and applies only when the part's category is `connector`, `usb`, `debug` or `rf` (the native path uses the design category, or `connector` for a `J` reference when no design is given). `pcb_layout._layout_review` already warns for each connector without an authored edge and rotation.

### Rules and routing

- `pcb_constraints.compile_pcb_constraints` compiles `width`, `clearance`, `via`, `net_class`, `length`, `keepout`, `diff_pair` and `impedance` records with `net:` or `net_class:` targets. `render_kicad_dru_report` renders one-sided conditions (`A.NetName == ...`, `A.NetClass == ...`). A clearance between two named groups of nets cannot be expressed.
- Only `pcb_handoff.generate_authoritative_board` writes the rendered `.kicad_dru`. The workflow `build` stage (`schematic_pcb.py`) sets one default net-class clearance (`clearance_mm`) and does not compile `pcb_constraints`.
- `autoroute.export_dsn` uses KiCad's Specctra export. Freerouting sees the board's net classes, not `.kicad_dru` rules. Post-route `drc_runner.run_drc` does apply `.kicad_dru`.

Since stage 1:

- `pcb_isolation.net_domain_map` assigns every net to a domain and `isolation_plan` resolves the records against it.
  `pcb_constraints.compile_isolation_constraints` makes one `isolation` constraint per covered pair and
  `render_kicad_dru_report` renders it two-sided. A constraint that cannot be rendered is listed in `unemitted`.
- The workflow `build` stage (`build-pcb --design`) writes `<board>.kicad_dru` with these rules only, proves on a probe
  board that KiCad applies them, and writes authored copper keep-outs as rule areas. `compile_pcb_constraints` is still
  not part of the workflow.
- KiCad's Specctra export carries rule areas as `keepout` records, so Freerouting keeps out of an authored barrier.
  It still does not read `.kicad_dru`: a domain-to-domain distance is enforced by the post-route DRC, and made routable
  by a barrier at least as wide as the declared clearance.

### Native scorer

`placement_scoring._model` compiles the cost into indexed terms for `native/placement` (`model.rs` `Model`, `score.rs` `total_cost`). `select_scorer` requires `MODEL_VERSION == 1`. `Model` is deserialized without `deny_unknown_fields`, so an older wheel ignores a field it does not know. `tests/test_placement_scoring.py` checks parity and is skipped when the wheel is not installed.

## Why domains were not fed into the existing grouping

1. Functional grouping is cohesion with a 20 mm cap. It cannot stop two groups from overlapping, so it cannot meet "domains do not interleave".
2. The group key is exclusive (`block_id`, else section). Adding the domain needs a second group family, which changes `_functional_groups`, the zone softening in `_cost_zone` and `_model`, the reported metrics, and the cost of every evaluation (all pairs of a domain's root parts).
3. Parts that span two domains need a position between two groups. A cohesion term has no notion of a boundary.
4. The result could not be checked against the native scorer here, and a separation term needs a new scorer input.

## Options

### A. Domain as a second cohesion group

Add `ground_domain` to `ComponentPlacement` and return domain groups from `_functional_groups`. The native `groups` list is generic, so the Rust code would not change. Cheap, single-domain designs unchanged (no group is added). It does not separate domains and is quadratic in domain size. Useful only as a secondary term under option B.

### B. Domain regions (recommended)

A floorplan step before seeding, for multi-domain designs only:

1. Take domains, spanning parts and unassigned parts from `partition_ground_domains`.
2. Give each domain a rectangle sized by its courtyard area share, by slicing the usable board. Order the slices so that domains joined by spanning parts are adjacent. Leave a gap of at least the declared clearance between rectangles.
3. Constrain each single-domain part to its rectangle: a cost on the distance outside it (the shape of the existing edge rule) and a hard defect in `_placement_hard_defects`, honoured by `_legalize_overlaps` and by every move in `_refine_placement`.
4. Constrain each spanning part to the strip between its two rectangles.
5. Assign unassigned parts to the domain of their support owner, else of their strongest connection, and report them.
6. Restrict `_refine_interchangeable_connector_slots` to connectors of one domain.

Touches `placement_optimizer.py` (`_ConstraintPlan`, `_init_placements`, `_family_grid_seed_positions`, `_total_cost`, `_placement_hard_defects`, `_legalize_overlaps`, `_refine_placement`, `_build_result`), `placement_scoring._model`, the native `Model` and `total_cost`, both callers (to pass `ground_bridges`), and the viewer if regions are drawn.

Native scorer: a region term must exist on both sides. Until it does, `select_scorer` must return the Python scorer when a plan has regions in `auto` mode and raise in `rust` mode. An older wheel would otherwise ignore the regions and score differently without any error.

### C. Per-domain keepouts

Reuse `keepouts` with a domain scope. This is option B with a less direct model: keepouts are counted per intersection, not by distance, so the search gets no gradient.

### D. Authored constraints only

A user can already fix or edge-pin individual parts. There is no way to name a group or a region, so a design needs one constraint per part. Not a solution, but together with a manual layout it is today's workaround.

## Declared inter-domain clearance

Implemented (stage 1). Values are always authored; the tool supplies no default and makes no compliance claim.

```yaml
pcb_constraints:
  - kind: isolation
    domains: [GND, GND_ISO_CH1]   # one ground net of each domain; omit for every pair of domains
    clearance_mm: 6.4             # copper to copper between nets of the two domains
    creepage_mm: 8.0              # optional surface distance
    reason: "Reinforced insulation, 300 V working voltage"   # required
    evidence_ids: []              # optional
```

Fail closed: an unknown domain net, a pair already merged by `ground_bridges`, a missing `reason`, a non-positive number, or a signal net used by single-ground parts of two domains is an error.

Also an error: a pair covered by two records, and a record for every pair in a design with fewer than two domains.
Creepage below clearance and unknown keys are rejected with the other malformed cases.

What was built:

- `design_ir._normalize_pcb_constraint` and `pcb_contracts.PCB_CONSTRAINT_CLASSES` carry the new class.
- The net-to-domain map is `pcb_isolation.net_domain_map`. It reports nets with evidence for two domains
  (`spanning_nets`) and nets with none (`unassigned_nets`, a warning). `infer_rail_returns` is unchanged.
- Rendering uses two-sided conditions with `clearance` and `creepage` constraints. Membership is written as enumerated
  net names (`A.NetName == '...' || ...`), not as a net class per domain. A net class would have to be assigned through
  patterns in the project file, which the workflow treats as authored and which changes the classes exported to the
  router for every design. Enumerated names keep the rule inside the rules file. Checked against `kicad-cli pcb drc`
  10.0: the rule fires whichever domain KiCad meets first, `creepage` is accepted, and net names with `/`, spaces and
  parentheses match. A name containing a quote or backslash cannot be written and leaves the rule in `unemitted`.
- KiCad drops a rules file it cannot parse and reports nothing. `build` therefore proves every rule on a probe board
  (two tracks of the two domains 0.1 mm apart must be reported under the rule name) and publishes nothing otherwise.
  This is also what fails closed on a KiCad version that does not know a constraint.
- The workflow `build` stage writes the rules after its footprint DRC. Seed positions are not a placement, so the rules
  are first evaluated by the DRC of `place`, then of `route`.
- The warning: `inter_domain_clearance_declared` is true only when every remaining domain pair is covered.

Still open:

- Placement: a region gap derived from the declared clearance (authored regions leave the gap to the author; the
  measured minimum courtyard distance between domains is reported).
- Routing: Freerouting does not read the rule. An authored keep-out strip between the sections keeps the router out of
  the gap. Deriving the strip from domain regions, cut around spanning footprints, or writing class-to-class clearances
  into the DSN, is stage 4.
- Observed with Freerouting 2.4.1: it never routed into a keep-out area, on either layer. When a net had to detour
  around an area on all layers that was about 3 mm or more in both directions, it left the net unrouted, and `route`
  failed without publishing a board. Narrower areas, single-layer areas and a full barrier that no net crosses routed
  normally.

Open question: `ground_bridges` merges domains for validation. A net tie really makes one domain. A safety capacitor across a barrier does not remove the isolation requirement, yet today it hides the second domain from placement and from the warning. `ground_bridges` needs a way to say that isolation is retained, or such joins need a different declaration.

## Risks

- Tight boards: no legal region split may exist. That must be a reported, blocking finding, not a silent fall back to interleaving.
- Inference depends on net names and on single-ground parts. Wrongly named grounds or unassigned parts give wrong regions; the partition must stay visible in every report.
- Single-domain designs must not move. Guard: with one domain the new code path is not entered; keep a byte comparison of `placement_result.json` in the test suite.
- Two scorers can drift. No native-enabled run with regions until the parity test covers them.
- Legalization, reference tidy retries and slot refinement can move a part across a boundary after the search. Each must treat the region as hard.
- Outline source: the review pipeline may place on a derived canvas (`board_dimension_source: derived_review`). Regions on a derived canvas are not evidence about the real board.
- Isolation is a safety property. The tool reports distances it measured against authored numbers; it does not certify them.

## Staged plan

| Stage | Change | Acceptance |
|-|-|-|
| 0 (done) | `ground-domains-not-separated` warning in `validate`, `placement_readiness.json`, placement review files and `place-pcb`; `placed_extents.overlapping_domain_pairs` | `tests/test_placement_ground_domains.py`: two-domain design warns in all surfaces and no stage fails; single-domain and bridged designs get nothing; a bridge declaration changes no placement. |
| 1 (done) | `kind: isolation` schema and validation; net-to-domain map; DRU rendering; `build` writes the rules | `tests/test_isolation_rules.py`, `tests/test_isolated_board_workflow.py`: normalization rejects each malformed case; a fixture board with tracks of two domains closer than the clearance fails KiCad DRC and passes when moved apart; no record lands in `unemitted`; the warning says a clearance is declared and placement still does not separate. |
| 2 (authored regions done) | Domain regions in the Python optimizer; native scorer bypassed when regions exist | Generic two-domain and five-domain fixtures: `overlapping_domain_pairs == []`; minimum courtyard distance between parts of different domains is at least the declared clearance; every spanning part lies in the strip between its two regions; an impossible split is a blocking finding; `placement_result.json` of the single-domain samples is byte-identical before and after; all `tests/test_placement*.py` pass unchanged. The warning is dropped only when the measurement holds. |
| 3 | Region term in `native/placement`, `MODEL_VERSION` 2 | `tests/test_placement_scoring.py` parity cases include regions; the Python and native runs select the same layout on the fixtures; wheels rebuilt. |
| 4 (authored strip done) | Routing honours the gap (keepout strip or DSN clearance classes) | Done for a strip the design authors as a copper keep-out (`tests/test_copper_keepouts.py`, `tests/test_isolated_board_workflow.py`: a two-domain fixture routes and passes DRC with the isolation rules and no copper enters the strip). Open: the strip derived from regions; the five-domain fixture; no track of one domain enters another domain's region. |
| 5 (done for authored regions) | Field connectors of a domain default to the outer edge of that domain's region, through the existing edge rule, only when no edge is authored | Connectors of each domain end within `max_distance_mm` of a board edge inside their region; authored edge and fixed constraints are unchanged. |
