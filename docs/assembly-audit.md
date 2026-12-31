# Check assembly files against a KiCad board

Run this check after the last layout change and after separating parts for manual assembly. It reads the PCB and CSVs without changing them. It works with externally prepared files and does not need the original design spec or a running KiCad instance.

```sh
circuit-weaver audit-assembly controller.kicad_pcb --bom machine.csv --cpl placement.csv --hand-fit manual.csv --invert-y
```

Use comma-separated, UTF-8 files. Quote a group of references in a single CSV field, such as `"C1,C2,C3"`. Each reference must contain letters followed by digits. Keep accessory descriptions in a separate column or notes.

| Input | Contents |
| --- | --- |
| `--bom` | Machine-fitted parts only. Group by `Designator` or `References`. With a `Footprint` column, use KiCad package names with or without the library prefix. |
| `--cpl` | One placement per row with `Designator,Mid X,Mid Y,Layer,Rotation`. Use millimetres, Top or Bottom, and degrees. |
| `--hand-fit` | Optional CSV with a `Designator` column listing manually fitted parts omitted from both machine files. |

The default coordinates follow Circuit Weaver's exporter. They are measured from the auxiliary origin with Y increasing downwards. Use `--invert-y` when the placement export has positive Y upwards.

The command prints a JSON report with reference counts and findings. Exit code 1 indicates inconsistent or unreadable inputs. Check for missing or extra references, duplicate placements, wrong packages or board sides, and manually fitted or do-not-populate parts in machine files. Board-only and non-electrical footprints are excluded. The audit respects KiCad BOM and placement exclusions.

Exit code 0 means that these checks passed. Review warnings for midpoint differences above 0.02 mm on either axis or rotations differing by more than 0.2 degrees. A connector's pickup centre can differ from the footprint anchor, and an assembler may specify a package rotation offset. Confirm both against the assembly preview. The audit does not establish supplier part identity, stock, electrical correctness, routing quality or fabrication approval.

Add `--check-values` when the BOM and PCB use the same literal values. To include Gerbers, stencil, drills or layout limits in one offline report, use [PCB preflight](preflight-pcb.md).
