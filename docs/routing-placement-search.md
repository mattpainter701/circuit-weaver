# PCB placement and routing search

Use a real KiCad board with footprints, pads, nets, and a rectangular Edge.Cuts
outline. Lock parts whose physical position must stay fixed, such as connectors.

```sh
circuit-weaver place-pcb board.kicad_pcb -o placed.kicad_pcb --seed 7
circuit-weaver autoroute placed.kicad_pcb --attempts 3 --routed-board routed.kicad_pcb
```

The first command places real footprints and checks physical DRC, allowing only
the expected unrouted connections. The second exports DSN, routes, imports SES,
and publishes the finished PCB only after KiCad DRC passes. Original files remain
unchanged. Project settings and custom rules travel with the output, and changing
the source or settings during routing prevents board publication. Existing output
requires `--overwrite`.

Use `--stop-at-first-clean` with `--routed-board` to finish as soon as a
zero-open router candidate passes a complete native KiCad DRC with no findings.
Failed checks leave the remaining search and recovery available. The default
search compares all attempts within the time budget for copper length and vias.
The JSON search report records the selected attempt, native check times and
stopping reason. This option also works with `--repair-open-connections`.

The [routing sample gallery](../samples/routing/README.md) includes frozen
inputs and verified outputs for running the two routing policies on the same placement.

## Tool setup

Install KiCad with its Python API and standard footprint libraries. Windows
KiCad 8/9/10 Python installations and Linux `/usr/bin/python3` are discovered
automatically; use `--kicad-python-path` or `CIRCUIT_WEAVER_KICAD_PYTHON` to select
another installation. The application Python does not need to import pcbnew.

Install [Freerouting](https://github.com/freerouting/freerouting/releases) and its
required Java runtime. Set `CIRCUIT_WEAVER_FREEROUTING` to the JAR or launcher and
`CIRCUIT_WEAVER_JAVA` to Java when it is not on PATH. A portable installation may
instead use `~/.freerouting/freerouting.jar` and `~/.freerouting/runtime/bin/java`
(`java.exe` on Windows). CI pins Freerouting 2.4.1 for the general corpus and
2.5.0 for unseen scale workflows, using Java 25.

## Placement scoring

From the source checkout, install the native companion into the Python environment
that runs Circuit Weaver. Building from source requires a stable Rust toolchain.
Linux and Windows wheels are also available in the pull request CI artifacts
named `placement-wheel-ubuntu-latest` and `placement-wheel-windows-latest`.

```sh
python -m pip install ./native/placement
```

Placement uses the companion automatically when installed. To select an engine
explicitly, set `CIRCUIT_WEAVER_PLACEMENT_BACKEND` to `rust` or `python`.
Python callers can also supply `PlacementConfig(scoring_backend="rust")`.
An explicit Rust selection requires the companion. The result's
`placement.search.scoring` records the engine and, for Rust, the number of
evaluations, topology snapshots and footprint poses transferred. Geometry,
rotated pad endpoints, pair overlaps and label space persist across candidate
moves. Both engines use the same move generator, legalization, hard-defect
ranking, and native KiCad placement and routing gates.

To reproduce a paired end-to-end measurement, supply a saved general-scale
case directory containing the unplaced board, design, project settings and
`native-contracts.json`. Each engine places the same input with seed 7 and
6,000 iterations, then routes its saved board independently. The comparison
reports wall time, exact footprint and reference-label poses, saved copper
length, vias, design-rule checks, and verified paths.

```sh
python benchmarks/general_scale/compare_placement.py runs/distributed_facility_gateway --output placement-study
```

### Larger-board measurements

On Windows with Python 3.13 and KiCad 10.0.4, a serial repeat alternated
engine order by board. Each time covers the full placement command, including
reference tidying and KiCad checks. Each board used seed 7 and 6,000 iterations.
The unplaced boards, project rules, designs and signal contracts came from
[CI run 45445836930](https://github.com/mattpainter701/circuit-weaver/actions/runs/45445836930).

| Board | Footprints | Python placement | Rust placement | Speedup | Routed copper, Python → Rust | Vias, Python → Rust |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Distributed facility gateway | 187 | 79.98 s | 29.25 s | 2.73× | 10,328.81 → 10,328.81 mm | 214 → 214 |
| Serial relay output card | 268 | 132.58 s | 37.35 s | 3.55× | 27,705.68 → 27,708.91 mm | 833 → 839 |
| Multichannel analog setpoint card | 438 | 181.47 s | 62.36 s | 2.91× | 20,555.50 → 20,321.30 mm | 532 → 530 |

All 893 footprint poses and reference-label poses matched in the saved boards.
At 1,800 pixels wide, the three pairs of front placement plots also matched
pixel for pixel. Rust loaded one topology snapshot per board and updated an
average of 2.2–4.4 poses per evaluation.

The copper measurements come from the first paired end-to-end runs, which
executed board jobs concurrently and routed every placement independently
with Freerouting 2.5.0. All six routed boards passed native DRC and the
43 Gateway, 160 Relay, and 110 Setpoint signal-path contracts. Gateway's
track and via geometry matched exactly. The Relay and Setpoint route differences
show the variation between router runs on identical placements.

## Supported scope

`place-pcb` currently accepts unrouted rectangular boards without copper zones.
It preserves locked footprints, board sides, and pad/net identity. Real courtyard
envelopes include off-center footprint origins. Its connectivity cost uses rotated
pad endpoints, so orientation affects the search. DRC checks actual copper and
project constraints after placement and again after routing. Passing these checks
does not replace review of switching loops, high-speed constraints, thermal design,
silkscreen warnings, or fabrication readiness. Placement and routing do not keep
ground domains apart or apply a clearance between them; a board with several
ground domains is reported as `ground-domains-not-separated`
([validation codes](validation-codes.md#ground-domains-in-placement)). Padless generated placement previews
must first be forward-annotated into a real electrical PCB. `build-pcb` provides
a prototype path from the generated root schematic using local library
footprints and exact pin/pad checks; it grants no manufacturing approval. See
the [automated workflow demo](automation-validation.md) for a repeatable run.

## Placement

`PlacementConfig` adds `restarts=3` and `refinement_passes=2`. All restarts share
the existing `iterations` budget. Each restart has its own seed, cooling schedule,
and progressively smaller local moves. Final refinement tries small translations,
rotations, whole-block moves, and attractions toward electrically connected blocks.
Each restart also has a refinement evaluation budget of the larger of 512 and
its allocated annealing iterations. Rejected candidates count against that
budget, and family candidate generation stops when it is exhausted. The search
report records each budget and actual count.
Every accepted refinement improves the lexicographic pair `(hard defects, cost)`.
Candidate selection uses the same pair after legalization. A legalized initial
layout remains available even when every annealed candidate is worse.

Before annealing, a second starting layout tries four synchronous weighted
relaxation passes over the existing connectivity graph. Movable primary blocks
translate with their support families toward connected neighbors. Connector,
USB, debug and RF category anchors stay in place during relaxation. Ordinary
legalization and annealing may move category-only anchors; authored fixed
positions, edge-distance limits and rotation constraints remain enforced.
The candidate is legalized and selected only if the same hard-defect-first rank
improves on the original baseline; the report retains both ranks. This starting
layout does not resize the board or alter nets, footprints, fonts or constraints.

After the ordinary search, a bounded assignment candidate can exchange existing
slots among native connectors with matching footprint, pad geometry, rotation,
side and shared-pad nets. Each connector must have one private signal pad whose
other endpoints belong to one known support family. The candidate minimizes
summed native pad distances and must improve the ordinary placement rank.
Locked fields, authored constraints, owned support children and incomplete or
ambiguous native geometry exclude a connector. Groups above 256 parts are skipped.
References and pad nets stay attached to their original components; native label
cleanup and DRC still gate publication. The distance objective estimates routing
effort and does not prove routed length or electrical performance.

Fixed components reserve space first, including fixed support parts. Movable
support parts follow owners displaced during legalization. The edge-to-edge gap
is split between courtyard envelopes, and non-orthogonal rotations use a
conservative enclosing rectangle. Fixed coordinates retain their supplied
precision; movable coordinates are evaluated at their published precision.
Unresolved or impossible constraints remain visible as review blockers.

With native reference cleanup enabled, placement starts with a gap floor derived
from the actual reference text heights, including silk clearance and additional
room between labels and bodies. A larger authored minimum gap still applies.
If this preferred spacing cannot produce an optimizer-valid layout, one additional
search uses the authored or feedback gap with the same seed and iteration budget.
Both searches and the effective gap are reported; the fallback must pass every
ordinary placement and native check.
Later attempts increase the effective gap when a complete native report proves
that labels need more space. Font sizes, board dimensions and final native label
and DRC checks remain unchanged.

When native pad locations are available, support parts start beside their
owner's shared non-ground pads, with the configured body clearance. Dedicated
signals take priority over recognized shared supply rails in both seeding and
parent-affinity measurements. A reset pull-up follows its reset pad even when
its other terminal shares the MCU supply. Equivalent decouplers start beside
successive real shared-rail pad endpoints, spreading them around an IC's supply
pins. Missing pad evidence retains the deterministic support-ring fallback.
Assembly support records retain their authored owner pin. Native placement
uses its actual numbered pad when its net matches, so capacitors on a shared
rail can remain associated with different digital and analog supply pins.
Legacy records, symbolic pin labels and ambiguous duplicate physical pads
retain the net-based fallback. Local supply/ground endpoint pairs receive a
placement preference without adding a global attraction between ground nets.
These two-leg straight-line measurements are reported separately from routed
copper length.
For supports sharing several dedicated nets, affinity uses the worst of each
net's nearest endpoint distances, so one short connection cannot hide a long one.
Related support parts receive bounded cohesion and row/column alignment
preferences using their owner and dedicated signal-net family. A reset pull-up
and filter capacitor can form one local cell despite their different roles;
shared ground and supply rails alone do not establish a group.
Compactness measures the occupied envelope and centering using rotated movable
courtyards, including support parts. Primary owners retain the radial cohesion
term to balance the influence of large blocks and their passive banks.
For multiple movable owner/support families, refinement tries bounded row or
column alignment candidates with a channel derived from the configured body
clearance and component gap. It can recenter the complete free envelope in the
same candidate. Fixed or edge-constrained parts preserve their positions, and
every candidate uses the existing hard-constraint rank.

`--tidy-references` searches nearby horizontal native reference positions and
places the most constrained fields first. Locked fields reserve their positions;
obsolete positions of movable fields do not block cleanup. A label must remain
associated with its own component rather than a nearer component with the same
designator prefix. An IC label can sit beside its support capacitors, while two
neighboring capacitor or resistor labels remain distinguishable. Native checks
also cover courtyard, pad/mask, silkscreen, reference and board-edge collisions.
After finding a legal label slot, cleanup considers nearby alternatives with a
clearer distance advantage over same-prefix neighbors. Both the soft penalty
and additional courtyard distance are limited to 0.75 times the native label
height. The first legal slot remains the fallback; font size, locked fields and
all physical/association checks are preserved.

If that placement leaves unresolved labels, the native placement command tries
up to three private candidates using the requested seed, seed + 1 and seed + 2.
Each candidate receives the requested iteration budget and must pass physical
DRC and native reference checks. Only the first passing candidate is published;
exhaustion preserves any existing destination. Results record attempted seeds,
label counts and the selected seed. Without `--tidy-references`, placement keeps
its single-attempt behavior.

The existing objective still balances thermal separation, connectivity, parent
affinity, edge access, compactness, and zoning. Shared-net attractions are divided
by fanout minus one to prevent a large bus overwhelming point-to-point nets.
Spec-based placement uses library courtyard geometry when available and explicit
estimates otherwise. Real-board placement uses geometry and pad locations from
the board. Neither search is a signal-integrity solver.

```sh
circuit-weaver optimize-placement design.yaml --iterations 6000 --restarts 4 --seed 7 --json
circuit-weaver placement-viewer design.yaml -o placement.html --restarts 4 --seed 7
python benchmarks/placement_search.py --output .test-tmp/placement-search.json
```

## Historical search comparison

The earlier search-only comparison at `bff0f74` uses full generated physical assembly inventories from
three checked-in examples, seed 7, 3,000 total annealing iterations, and the same
declared constraints. The baseline is commit `2d036c3`. HPWL is the sum of
component-center net bounding-box width plus height, excluding ground nets.

| Example | Parts | Original HPWL (mm) | Upgraded HPWL (mm) | Reduction |
|---|---:|---:|---:|---:|
| USB regulated supply | 17 | 99.11 | 92.77 | 6.4% |
| IoT sensor node | 27 | 239.24 | 228.17 | 4.6% |
| Motor controller | 10 | 55.03 | 50.25 | 8.7% |

Both versions have zero overlaps and zero declared-constraint violations in
these runs. This small corpus demonstrates these particular seeded outcomes;
it does not establish improvements for every board or predict routed length.
Refinement performs additional evaluations beyond the annealing budget and
increases runtime. Use fewer restarts/refinement passes when latency matters.

## Routing

```sh
circuit-weaver autoroute board.dsn --attempts 3 --timeout 600 -o selected.ses
```

The default remains one attempt. With multiple attempts on native KiCad boards, the first uses
stable footprint-reference order in an isolated DSN copy; later attempts also try
descending reference order and the original export order. Shared-image placement
records follow the same order. Only declaration order changes: pad geometry,
coordinates, net assignments, outlines, and routing rules remain intact. Search
evidence records the actual order used. The original exported DSN is preserved.

Builds advertising `-random_seed` use consecutive seeds (zero-based if unspecified).
Other builds cycle through supported optimizer settings unless a strategy was
explicitly selected. Older engines use greedy, global and hybrid modes;
Freerouting 2.5+ uses global optimization with sequential or prioritized item
ordering and rejects removed greedy, hybrid and random modes before routing.
Those strategies affect enabled optimization;
they provide no primary-routing variation when optimizer threads are zero.
Native declaration-order variants provide that variation without enabling the
optimizer. Direct caller-provided DSNs are routed unchanged. An explicit seed
requires advertised seed support. `--routed-board` defaults to disabled optimization;
other multiple-attempt runs default to one optimizer thread. The timeout is a shared
budget for routing attempts; capability probes and optional DSN export have
their existing separate limits. Each attempt receives the remaining time divided
by the remaining attempts, so time saved by early completion can be reused.

On Freerouting 2.4+, zero optimizer threads explicitly sets
`--router.optimizer.enabled=false`; a positive count sets the nested optimizer
thread cap. The legacy `-mt` spelling alone does not reliably control the modern
optimizer stage or its worker pool. Older engines retain their legacy flags.

Each candidate must pass existing SES syntax, semantic, source correlation,
connection-statistics, and reported-clearance checks. Candidates with clearance
violations or unknown completeness are rejected. Remaining candidates are ranked
by incomplete connections, whether clearance was reported clear, measured copper
centerline length, via count, and trace segment count. A shorter valid route may
use more vias; fewer vias break equal-length ties. Length is summed
from every validated SES wire polyline using the session's own physical
resolution; per-net lengths are retained in the routing statistics. Via barrels
and copper inside pads are excluded. Unsupported geometry or units report an
unavailable measurement instead of a partial or zero length. Unknown metrics
rank after known metrics. Ties retain the
earlier candidate. A session with unreported clearance still requires review;
partial results retain their partial status.

Candidates stay in an isolated temporary directory until selection. The winner
is published atomically, losing sessions are removed, and all-attempt failure
preserves any existing output. A changing source DSN aborts publication. The
returned `search` object explains the selection and failed attempts. The final
artifact is a Specctra session by default. `--routed-board` performs the import
and native DRC automatically when the input is a real PCB. No fabrication
readiness or controlled-impedance guarantee is inferred.

### Bounded native recovery

The opt-in open-connection recovery workflow retains rejected candidates in
private quarantine. Ordinary recovery runs first. If it stalls, bidirectional
search tries 0.5, 0.25 and 0.125 mm grids within the existing shared deadline,
link limits and 150,000-state cap per native request. Each accepted proposal
must preserve source copper, placement, labels and geometry, acknowledge the
requested search bounds, and reduce opens under fresh full native DRC.

For a fresh two-layer board with an authored `.kicad_pro` and without zones or
authored routing, recovery can
use a bounded fanout profile in the last existing portfolio attempt when
Freerouting 2.5+ is available and at least three attempts were requested.
Four-layer boards, source wiring and ambiguous exports disable this profile.
With three eligible attempts, the first ordinary placement order gets 40% of
the shared time budget. If it times out after closing at least three quarters
of its initial connections, the second attempt can continue from the verified
session. Only the first attempt's generated tracks and vias are movable. The
original placement, pin assignments, board rules and source files stay fixed.
This continuation gets half the remaining time. It starts with a rip-up cost
of 400, the cost reached on the fourth ordinary pass of Freerouting 2.5. This
helps preserve completed connections when the new router process starts.
The descending placement order gets one third of the remaining time after an
ordinary result, or one eighth after a timed-out partial it cannot continue.
If the continuation returns a valid session with opens, the last attempt
reuses the same verified starting copper with the router's ordinary rip-up
cost. Otherwise the last attempt uses bounded fanout. It tries one pass of
1–3 mm pad escapes, allowing up to 1.5 seconds per pin within its overall
deadline. Each attempt records its
actual input and time allowance.

Freerouting's fanout can generate narrower tracks even with automatic neckdown
disabled. The private fanout DSN requests an extra 0.05 mm between copper
features for subsequent track widening. This adjustment applies to general
clearance rules and preserves typed exceptions. KiCad checks the authored
rules on the resulting board. Quarantine repair inventories the native copper
and widens unlocked generated straight tracks to the board or net-class minimum.
A fresh, complete DRC can identify widened tracks for clearance repair. If it
finds only open connections and recognized dangling copper, the widened board
proceeds directly to dangling cleanup. Clearance pruning and dangling-track
and via cleanup share one 64-item cap.
Unknown faults reject the candidate. Recovery must then close every remaining
connection, serialize the result with routing disabled, and pass the ordinary
session import and full native DRC before publication.

Native reports include diagnostic completeness. KiCad caps findings per error
code, even when all-track-errors reporting is requested. A report reaching a
known cap remains useful failure evidence, but cannot authorize clearance
pruning or establish acceptance. Width repair uses native track inventory
rather than treating the capped diagnostic list as a complete inventory.

Native placement also reserves nearby reference-label space with a bounded
soft preference. It uses the actual horizontal text bounds and courtyard
geometry, including the existing silkscreen margins and same-prefix label
association rule. This estimate ignores other movable labels; native reference
cleanup and physical DRC remain the publication gates. Hidden and locked
reference fields do not receive this preference, and text size is preserved.

The AP62300 default enable policy follows its documented floating-EN automatic
startup option. This avoids connecting the 8 V maximum EN input directly to
higher input rails. An explicit enable-net choice retains precedence; other
regulators keep their existing default. See the manufacturer's
[AP62300 datasheet](https://www.diodes.com/datasheet/download/AP62300.pdf),
TSOT26 pin descriptions and absolute maximum ratings (pages 3–4).

## Local return connections

For a routed board with a known local-return detour, `refine-pcb` accepts an
explicit JSON connection plan. It adds same-net copper without moving components,
text or existing tracks. A per-connection `max_length_mm` can bound the new
planar path. The bounded search may add front-side tracks or a back-side link
through vias. Native copper collision checks screen candidates, and full KiCad
DRC plus native label checks gate publication. Unsupported geometry or no legal
local path fails while retaining the input and any previous output.
The current search requires two copper layers, no copper zones, front-accessible
endpoint pads and supported native copper shapes; same-net through vias can be
reused without adding another hole.

The automated workflow accepts `--return-paths plan.json` to run this optional
phase after routing and before delivery gates and previews. It retains
`routed-base.kicad_pcb`, renders the refined `routed.kicad_pcb`, checks the plan's
source/copy hashes, and records refinement evidence. This adds one stage to the
usual workflow. Existing routes are retained so adding a legal same-net link
cannot remove an already available copper path; independent path extraction is
still needed to assess the requested return improvement.

## Protected copper cleanup

`cleanup-pcb` accepts explicit net names and protected pad pairs. It measures
their native copper paths before changing anything, removes redundant unlocked
segments and transitions, and can replace several local vias with a shared pair.
Every trial preserves selected-net pad connectivity and the original protected
path ceilings. Unselected nets, locked copper, component poses and labels are
retained. The bounded proposal search uses native copper/mask geometry; full
KiCad DRC and native reference checks remain final publication gates.

The geometry graph includes track intersections, actual copper-shape contacts,
interior pad/track contacts and via layer transitions. Heap ties use a stable
ordering so mixed pad and coordinate nodes cannot interrupt shortest-path checks.
The path lengths are geometric proxies, not loop inductance or current-capacity
analysis. Current cleanup supports two-layer boards without zones or copper arcs.

The workflow's optional `--cleanup-plan cleanup.json` runs after routing and any
return refinement. It retains both intermediates when both phases are enabled;
all delivery checks and previews use the final cleaned board. The combined mode
adds two stages to the usual workflow. Input plan and board/project/rule hashes
are verified throughout, including native save/reload checks.

## Filled ground planes after routing

Use `plane-pcb` with an explicit ground-plane plan to add filled GND pours after
return refinement and copper cleanup. The native operation retains all original
tracks and vias and checks protected paths using their original trace geometry.
KiCad fills both outer-layer zones with thermal pad connections and removes
unconnected islands. Saved filled polygons, connectivity, original placement and
labels, full native DRC and source/settings hashes gate publication. The current
bounded operation accepts two-layer rectangular boards without existing zones.
The automated workflow's `--ground-plane` option retains its intermediate boards
and renders the final filled board; see [workflow validation](automation-validation.md).

After filling, `plane-cleanup-pcb` can remove unlocked straight traces already
covered by native same-net plane copper. Full copper-shape containment is checked
before deletion and again after refill and save/reload. Protected route geometry,
all vias, locked copper, other nets, plane settings, placement and labels are
preserved. Full DRC and native connectivity gate publication. The workflow's
`--plane-cleanup` option retains the filled intermediate board and renders the
final cleaned board; measured protected paths remain trace-only.

## Real-board regression corpus

When ordinary native reference cleanup leaves conflicts, a local assignment
search tries alternative positions for only the conflicting reference fields.
It considers at most eight labels per overlap neighborhood, 25,000 candidate
centers and 50,000 search nodes, with movement limited to 8 mm. Native obstacle,
association and board-edge checks remain active. The candidate is accepted only
if it reduces conflicts without introducing new ones and preserves footprint,
pad, copper and other text geometry. Failure leaves the ordinary cleanup result
in place for the existing placement retry and final native gates.

`tests/test_native_pcb_workflow.py` executes the public CLI against real KiCad and
Freerouting for five circuits: LED, resistor divider, RC filter with custom width
rules, back-side RC components, and a SOIC fanout network. The corpus starts with
overlapping movable parts, an offset outline, and locked through-hole connectors.
It requires legal placement, complete routing, zero final DRC errors, preserved
pad/net identity and board sides, unchanged locked placements, and unchanged
source files. CI and release jobs run it on KiCad 8, 9, and 10; missing tools fail
those jobs. Tool-independent tests cover timeout, malformed outputs, stale inputs,
and preservation of existing output on failure.

Current router final-stage summaries establish connection and clearance counts;
missing via/trace counts are measured from the validated SES. Each routing process
gets isolated settings and disabled analytics. On Freerouting 2.4+, automatic
necking and the default fine-pitch fanout pass are disabled so routing uses the
imported DSN widths/vias. Final KiCad DRC remains the acceptance gate.
Native-board autorouting adds a 0.01 mm clearance margin to generic DSN rules,
preserving typed exceptions, to accommodate observed export/router/import
geometry differences. The result reports the applied margin. This does not change native board/project rules or
caller-provided DSN files; the imported board must still pass native DRC.

Native-board routing also reads the matching KiCad project's copper-to-edge
minimum and supplies it separately to the supported FreeRouting CLI. KiCad's
DSN export does not carry that minimum reliably. The routing result records the
native value and its transport; the board outline and authored rules stay
unchanged. Native repair checks include the track or via radius in its edge
distance. Custom `.kicad_dru` `edge_clearance` constraints currently block
automatic routing because a single board-wide setting cannot represent their
conditional rules. Read-only inspection remains available. Standalone DSN
inputs have no native project context from which to recover a missing rule.

## Comparing placement and routing on the same net

**Unreleased, November 2026.** Connected-copper repair now accounts for diagonal
travel and layer changes when searching for a connection. Via checks look up nearby
silkscreen and drill obstacles before applying the native clearance tests. Straight
grid runs produce one track per run. The source checkout includes a net comparison
view for reviewing placement and routing together.

Run the comparison with KiCad's bundled Python. Both snapshots share board
coordinates and a common scale. The SVG shows selected-net pad positions, motion
of uniquely identified pads, trace centerlines by layer and via locations.
The lengths sum the native tracks and arcs on that net. Pours are outside the
view. Use the native DRC report to check connectivity.

```sh
python benchmarks/compare_net_layouts.py placed.kicad_pcb routed.kicad_pcb \
    --net SPI_CLK --labels "Placed" "Routed" -o spi-clock.svg
```

On a retained 438-footprint Setpoint board, native recovery closed the final
`DAC_SYNC_14` connection in 57,561 expanded states, down from 65,184. The new
route used 14 vias and 93.91 mm of trace. The previous route used 14 vias and
93.41 mm. A Relay supply repair used more states (11,622 versus 8,548).
Both revised boards passed KiCad 10.0.4 DRC with zero opens and zero violations.

The [KiCadRoutingTools v0.24.2 search](https://github.com/drandyhaas/KiCadRoutingTools/blob/v0.24.2/rust_router/src/router.rs)
informed the octile-distance and target-bounds approach. Its standalone router
also closed Setpoint with 14 vias and 102.53 mm of trace when run on the isolated
board with the project's widths, drill and clearance, `--keep-input-copper`,
`--escalation off` and `--strict-sizes`. Its default escalation used one
undersized via on the same net. All comparisons used the original project rules
for final DRC. On the five small placement fixtures both routers passed DRC.
On the SOIC fanout fixture the upstream router used 129.79 mm of trace and four
vias. Circuit Weaver used 141.43 mm and two vias.

**Rust performance work.** Profiling the Setpoint repair found that testing
possible vias repeatedly scanned the same silk and drills. Indexing those
envelopes cut that cost while retaining exact native shape checks. Three
alternating unprofiled replays on the same host had median repair times of
20.30 seconds on the previous implementation and 3.63 seconds on the revision.
After indexing,
the segment-clearance path accounted for 5.4 of 9.6 profiled seconds across
about 210,000 calls. A Rust prototype should take a snapshot of layer obstacles
once per search and handle neighbor generation, spatial queries and frontier
updates together. Crossing the Python boundary once per edge would retain much of
the measured overhead. Compare the prototype against the Python reference on
Setpoint, Relay and the small boards, measuring full repair time, opens, DRC,
length, vias and retained source copper. Keep KiCad responsible for reading
project rules, verifying geometry and validating the saved result.

Placement has a similar boundary. The three designs in
`benchmarks/placement_search.py` spent 5.3 profiled seconds in 10,674 candidate
cost evaluations. Sampling every fiftieth overlap calculation gave 213 actual
layouts, 119 with positive overlap. Over that batch the Python overlap scorer
took 3.67 ms, the upstream Rust scorer including array preparation took
2.47 ms, and the same Rust call with prepacked arrays took 0.21 ms. The largest
absolute score difference was below 0.00000000001. Those are median timings for
one scoring term on 10–30-part boards. The companion described above now scores
the full objective with a persistent board model. The paired larger-board
benchmark measures saved placement and routed copper. The
[upstream placement kernels](https://github.com/drandyhaas/KiCadRoutingTools/blob/v0.24.2/rust_router/src/placement_kernels.rs)
informed the original overlap experiment.
