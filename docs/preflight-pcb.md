# Check a PCB against the files you plan to send

Run `preflight-pcb` after editing a board, changing population or receiving revised assembly files. Supply any combination of an assembly pair, a fabrication set and a layout plan. Circuit Weaver checks copies of the supplied files and records their SHA-256 hashes. It reports which checks ran, which were omitted, and which could not finish.

```sh
circuit-weaver preflight-pcb controller.kicad_pcb \
  --bom machine.csv --cpl placement.csv --hand-fit manual.csv --invert-y --check-values \
  --fabrication controller_gerbers.zip --plan limits.json \
  --html review/index.html > review.json
```

Open the optional HTML report offline to read findings, review margins and check input hashes. Keep it outside the CAM directory. Treat reports as project data. They can contain designators, net names, filenames and tool diagnostics.

| JSON status | Exit code | What to do |
| --- | --- | --- |
| `passed` | 0 | Check coverage and continue engineering review. |
| `review_required` | 0, or 1 with `--strict` | Inspect the warnings, including pickup centre and rotation differences. |
| `failed` | 1 | Correct discrepancies or revise unsupported assumptions, then rerun. |
| `error` | 1 | Resolve incomplete inputs or tool errors. Discard results from a run whose inputs changed. |

Use the JSON `passed` flag for automation and inspect `requested`, `not_requested`, `incomplete` and `findings`. Strict mode promotes warnings to a failing exit without changing their severity. A preflight never grants manufacturing approval. Continue to run ERC, DRC, schematic parity, electrical review and the project's readiness process.

## Assembly

The [assembly audit](assembly-audit.md) runs without native KiCad. Supply both a grouped BOM and a placement CSV. Use `--invert-y` for a positive-up CPL and `--hand-fit` for parts deliberately omitted from machine assembly.

Add `--check-values` to compare each PCB value with the first available BOM column in the order `Value`, `Comment`, `Part`. Whitespace at the ends is ignored. Case and units matter, so `1M` differs from `1m` and `100nF` differs from `0.1uF`. Leave the option off if your assembler uses different value conventions. Check supplier codes, approved substitutions, polarity and stock separately.

## Fabrication

Use a matching KiCad CLI and Python with `pcbnew`. Native preflight has been exercised with KiCad 10. Set `CIRCUIT_WEAVER_KICAD_CLI` and `CIRCUIT_WEAVER_KICAD_PYTHON` if discovery selects a different installation.

- Supply a flat KiCad job directory or a flat ZIP containing just the job, listed plots and drills. For separate directories use `--fabrication plots/ --drills holes/`. Point at the ZIP when an export directory also contains the ZIP. Each CAM set is limited to 128 regular files and 256 MiB expanded, with stored or deflated ZIP entries.
- Include one `.gbrjob`, all copper layers, the profile, and top and bottom mask, legend and paste plots. Use KiCad's default X2, millimetre and absolute-origin settings. The job must agree with the board's layer count and thickness. The outline check asks KiCad to build the board polygon without inferring missing edges and counts closed chains of segments, rectangles, circular arcs and circles. It cannot establish that contours are free from intersections or that cutouts meet a fabricator's rules.
- Each plot is compared with a fresh native plot from a private board snapshot. Only KiCad creation timestamps and line endings are normalized. Even a harmless formatting, version or plot-setting change can require regeneration. Use the same KiCad version and sidecars. This is a reproducibility check for native exports.
- Paste counts use X2 component attributes, flashes and regions, with one opening per fitted paste pad and side. Paste on a native DNP footprint fails. A DNP label without KiCad's native flag requires reconciliation. Windowed stencils, vendor edits and unsupported plotting constructs need separate review.
- Use metric decimal absolute Excellon `.drl` with plating metadata, through drills and G85 slots. Prefer separate PTH and NPTH files. The audit compares centres, plating, diameter, slot length and orientation with native holes. Blind, buried and microvia spans, incremental coordinates and routed slot programs are outside this check.

### Export a stencil without DNP paste

After the existing readiness checks are satisfied, run the normal export with the optional flag.

```sh
circuit-weaver export-gerbers controller.kicad_pcb --output build/cam --omit-dnp-paste
```

The exporter derives only the two paste layers from a private copy with native DNP paste disabled. The copper, mask, legend, profile and drills come from the original snapshot. A fresh preflight must pass before the exporter publishes this set. The input board keeps its editable paste definitions. The flag preserves the existing readiness and evidence requirements. Without the flag, KiCad's normal export behaviour is unchanged.

## Layout limits

Author limits from the design requirements. The values below illustrate the JSON format for `--plan limits.json`.

```json
{
  "bypass": [
    {
      "pin": "U1.5",
      "net": "3V3",
      "return_net": "GND",
      "capacitors": ["C1", "C2"],
      "value": "100nF",
      "max_mm": 4.0
    }
  ],
  "routes": [
    {"net": "CLK", "max_mm": 35.0, "max_vias": 2}
  ]
}
```

Use exact net and reference names. Name the actual capacitor candidates for each supply pin. Each eligible candidate must be fitted, have two numbered pads across the named supply and return, and match the optional literal value. The tool measures the shortest straight-line pad-centre distance to a qualified supply pad before rounding. If several lands share a pin number, add `"pad_uuid"` with the chosen native pad UUID from the PCB. Check the selected land against the package drawing.

The offline report plots each measured pair in KiCad's top-view coordinates. Select a pin in the budget table to locate it on the map, or a pair on the map to go to its measurement. Use **Enlarge map and scroll** on smaller screens. The lines join pad centres. They do not follow the routed traces. The background outline is omitted when KiCad cannot provide bounded preview geometry.

Route rules accept a maximum track length, a maximum via count, or both. Length sums all routed tracks and arcs on the net, excluding via barrels. A missing or zero-length route fails. These limits screen geometry. They do not prove connectivity, shortest path, loop inductance, signal integrity, return continuity or isolation.

## Python and MCP

```python
from circuit_weaver.pcb_preflight import preflight_pcb

report = preflight_pcb("controller.kicad_pcb", fabrication="controller_gerbers.zip", strict=True)
if not report["passed"]:
    print(report["findings"])
```

The read-only MCP tool `preflight_board` accepts absolute paths in `board_path`, `bom`, `cpl`, `hand_fit`, `fabrication` and `drills`. Provide inline JSON through `plan_json`. Options include `check_values`, `invert_y` and `strict`. Examine the report's `passed` field even if the tool invocation succeeds.
