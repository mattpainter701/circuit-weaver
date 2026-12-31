"""Compare metric Excellon drill exports with native board hole expectations."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

_TOOL = re.compile(r"^T(\d+)C(\d+(?:\.\d+)?)$", re.IGNORECASE)
_COORD = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
_ROUND_RECORD = re.compile(rf"^X({_COORD})Y({_COORD})$", re.IGNORECASE)
_SLOT_RECORD = re.compile(rf"^X({_COORD})Y({_COORD})G85X({_COORD})Y({_COORD})$", re.IGNORECASE)
# Coordinates and drill sizes are emitted on a 0.001 mm grid by the audited metric format.
# The 0.000501 mm coordinate/diameter tolerance covers the half-tick and binary float error.
_DEFAULT_POSITION_TOLERANCE = 0.000501
_DEFAULT_SIZE_TOLERANCE = 0.000501
_DEFAULT_LENGTH_TOLERANCE = 0.00101
_DEFAULT_ANGLE_TOLERANCE = 0.1


def _finding(code: str, severity: str, message: str, *references: str) -> dict[str, Any]:
    return {"code": code, "severity": severity, "message": message, "references": list(references)}


def _finite_number(value: Any) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("number must be finite")
    return result


def _class_from_text(text: str) -> bool | None:
    fields = {token.strip() for token in text.upper().split(",")[1:]}
    plated = bool(fields & {"PLATED", "PTH"})
    nonplated = bool(fields & {"NONPLATED", "NON-PLATED", "NPTH"})
    return plated if plated != nonplated else None


def _parse_file(path: Path, findings: list[dict[str, Any]], layers: int | None) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    source = path.name
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        findings.append(
            _finding(
                "drill_file_unreadable", "error", f"Cannot read drill file {source} ({type(exc).__name__})", source
            )
        )
        return hits

    header_class: bool | None = None
    pending_class: bool | None = None
    separate = False
    header_started = header_done = False
    tools: dict[str, tuple[float, bool | None]] = {}
    current_tool: str | None = None
    metric = False
    absolute = False
    ended = False
    for line_number, raw_line in enumerate(raw.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        upper = line.upper()
        ref = f"{source}:{line_number}"
        if upper.startswith(";"):
            if "TF.FILEFUNCTION" in upper:
                classification = _class_from_text(upper)
                fields = [value.strip() for value in upper.split(",")]
                if layers is not None and fields[2:4] != ["1", str(layers)]:
                    findings.append(
                        _finding("drill_span_mismatch", "error", f"Expected layers 1 to {layers} at {ref}", source)
                    )
                separate = fields[-1] in {"PTH", "NPTH"}
                if classification is None:
                    findings.append(
                        _finding(
                            "ambiguous_file_plating", "error", f"Unrecognized file plating metadata at {ref}", source
                        )
                    )
                else:
                    if header_class is not None and header_class != classification:
                        findings.append(
                            _finding(
                                "conflicting_file_plating",
                                "error",
                                f"Conflicting file plating metadata at {ref}",
                                source,
                            )
                        )
                    header_class = classification
            if "TA.APERFUNCTION" in upper:
                pending_class = _class_from_text(upper)
                if pending_class is None or (separate and header_class != pending_class):
                    findings.append(
                        _finding("ambiguous_tool_plating", "error", f"Invalid tool plating at {ref}", source)
                    )
            continue
        if ended:
            findings.append(
                _finding("drill_data_after_terminator", "error", f"Record appears after M30 at {ref}", source)
            )
            continue
        if upper == "M48" and not header_started:
            header_started = True
            continue
        if upper == "%" and header_started and not header_done:
            header_done = True
            continue
        header_record = upper in {"FMAT,2", "METRIC"} or _TOOL.fullmatch(line) is not None
        if not header_started or header_record != (not header_done):
            findings.append(
                _finding("invalid_drill_header", "error", f"Unexpected header or body record at {ref}", source)
            )
        if upper == "FMAT,2":
            continue
        if upper == "METRIC":
            if metric:
                findings.append(
                    _finding("duplicate_drill_mode", "error", f"Duplicate METRIC declaration at {ref}", source)
                )
            metric = True
            continue
        if upper == "G90":
            if absolute:
                findings.append(
                    _finding("duplicate_drill_mode", "error", f"Duplicate G90 declaration at {ref}", source)
                )
            absolute = True
            continue
        if upper in {"G05", "G5"}:
            continue
        if upper == "M30":
            ended = True
            continue
        if (
            upper.startswith("INCH")
            or upper.startswith("METRIC,")
            or upper.startswith("ICI,")
            or upper.startswith("G91")
        ):
            findings.append(
                _finding("unsupported_drill_format", "error", f"Unsupported units or incremental mode at {ref}", source)
            )
            continue
        if upper.startswith("FMAT,"):
            findings.append(
                _finding(
                    "unsupported_drill_format", "error", f"Unsupported Excellon format declaration at {ref}", source
                )
            )
            continue
        match = _TOOL.fullmatch(line)
        if match:
            try:
                key = f"T{int(match.group(1))}"
            except ValueError:
                findings.append(_finding("invalid_drill_tool", "error", f"Invalid tool number at {ref}", source))
                continue
            diameter = float(match.group(2))
            if not math.isfinite(diameter) or diameter <= 0:
                findings.append(
                    _finding("invalid_drill_tool", "error", f"Tool diameter must be positive at {ref}", source)
                )
            elif key in tools:
                findings.append(
                    _finding("duplicate_drill_tool", "error", f"Duplicate tool definition {key} at {ref}", source)
                )
            else:
                tools[key] = (diameter, pending_class)
                pending_class = None
            continue
        selection = re.fullmatch(r"T(\d+)", upper)
        if selection:
            current_tool = f"T{int(selection.group(1))}"
            if current_tool not in tools:
                findings.append(_finding("unknown_drill_tool", "error", f"Undeclared drill tool at {ref}", source))
            continue
        slot_match = _SLOT_RECORD.fullmatch(upper)
        round_match = _ROUND_RECORD.fullmatch(upper)
        if slot_match or round_match:
            slot = slot_match is not None
            if not metric or not absolute:
                findings.append(
                    _finding(
                        "unsupported_drill_format", "error", f"Drill coordinates before METRIC/G90 at {ref}", source
                    )
                )
                continue
            if current_tool is None or current_tool not in tools:
                findings.append(_finding("unknown_drill_tool", "error", f"No declared tool selected at {ref}", source))
                continue
            points = slot_match.groups() if slot else round_match.groups()
            try:
                parsed = [(float(points[0]), -float(points[1]))]
                if slot:
                    parsed.append((float(points[2]), -float(points[3])))
            except (ValueError, OverflowError):
                findings.append(_finding("malformed_drill_record", "error", f"Invalid coordinate at {ref}", source))
                continue
            if not all(math.isfinite(value) for point in parsed for value in point):
                findings.append(_finding("malformed_drill_record", "error", f"Non-finite coordinate at {ref}", source))
                continue
            if slot and parsed[0] == parsed[1]:
                findings.append(_finding("malformed_drill_record", "error", f"Zero-length slot at {ref}", source))
                continue
            diameter, tool_class = tools[current_tool]
            x0, y0 = parsed[0]
            x1, y1 = parsed[-1]
            length = diameter + math.hypot(x1 - x0, y1 - y0) if slot else diameter
            angle = math.degrees(math.atan2(-(y1 - y0), x1 - x0)) % 180 if slot else 0.0
            center_x, center_y = (x0 + x1) / 2, (y0 + y1) / 2
            if not all(math.isfinite(value) for value in (center_x, center_y, length, angle)):
                findings.append(
                    _finding("malformed_drill_record", "error", f"Unrepresentable drill geometry at {ref}", source)
                )
                continue
            hits.append(
                {
                    "x": center_x,
                    "y": center_y,
                    "width": diameter,
                    "length": length,
                    "angle": angle,
                    "plated": tool_class if tool_class is not None else header_class,
                    "reference": ref,
                    "tool": current_tool,
                }
            )
            continue
        if upper.startswith(("G", "M", "X", "Y", "R")) or "G85" in upper:
            findings.append(
                _finding(
                    "malformed_drill_record" if upper.startswith(("X", "Y")) else "unsupported_drill_command",
                    "error",
                    f"Unsupported or malformed command {line!r} at {ref}",
                    source,
                )
            )
        else:
            findings.append(
                _finding("unsupported_drill_record", "error", f"Unsupported record {line!r} at {ref}", source)
            )

    if not metric:
        findings.append(_finding("unsupported_drill_format", "error", f"{source} is not declared METRIC", source))
    if not absolute:
        findings.append(_finding("unsupported_drill_format", "error", f"{source} is not declared G90 absolute", source))
    if not ended:
        findings.append(_finding("unterminated_drill_file", "error", f"{source} has no M30 terminator", source))
    for hit in hits:
        if hit["plated"] is None:
            findings.append(
                _finding("ambiguous_drill_plating", "error", f"Cannot determine plating for {hit['reference']}", source)
            )
    return hits


def _angle_difference(a: float, b: float) -> float:
    return abs((a - b + 90.0) % 180.0 - 90.0)


def _bucket_key(plated: bool, x: float, y: float, width: float) -> tuple[bool, int, int]:
    return plated, math.floor(x / width), math.floor(y / width)


def _nearby_indices(
    buckets: dict[tuple[bool, int, int], list[int]], plated: bool, x: float, y: float, width: float
) -> list[int]:
    cell_x, cell_y = math.floor(x / width), math.floor(y / width)
    return [
        index for dx in (-1, 0, 1) for dy in (-1, 0, 1) for index in buckets.get((plated, cell_x + dx, cell_y + dy), ())
    ]


def audit_drills(files: list[Path], expected: list[dict[str, Any]], *, layers: int | None = None) -> dict[str, Any]:
    """Audit metric decimal absolute Excellon drill files against native hole geometry.

    Coordinates use KiCad board space (positive Y down). Excellon Y values are inverted.
    Supported records are tool definitions/selections, round hits, and two-point G85 slots.
    """
    findings: list[dict[str, Any]] = []
    normalized_expected: list[dict[str, Any]] = []
    if not isinstance(files, list):
        files = []
        findings.append(_finding("invalid_drill_files", "error", "Drill files must be supplied as a list"))
    elif not all(isinstance(path, (str, Path)) for path in files):
        findings.append(_finding("invalid_drill_files", "error", "Every drill file must be a path string or Path"))
        files = [path for path in files if isinstance(path, (str, Path))]
    if not isinstance(expected, list):
        findings.append(_finding("invalid_expected_hole", "error", "Expected holes must be supplied as a list"))
        expected = []
    for index, item in enumerate(expected):
        try:
            if not isinstance(item, dict):
                raise ValueError("hole must be an object")
            ref = item["ref"]
            plated = item["plated"]
            if not isinstance(ref, str) or not ref or not isinstance(plated, bool):
                raise ValueError("ref must be a non-empty string and plated must be bool")
            row = {"ref": ref, "plated": plated}
            for key in ("x", "y", "width", "length", "angle"):
                row[key] = _finite_number(item[key])
            if row["width"] <= 0 or row["length"] < row["width"]:
                raise ValueError("hole dimensions must be positive and length >= width")
            normalized_expected.append(row)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            findings.append(
                _finding("invalid_expected_hole", "error", f"Invalid expected hole at index {index}: {exc}")
            )

    found = [hit for path in files for hit in _parse_file(Path(path), findings, layers)]
    if not files:
        findings.append(_finding("no_drill_files", "error", "No drill files were supplied"))
    if len({str(Path(path).resolve()) for path in files}) != len(files):
        findings.append(_finding("duplicate_drill_file", "error", "The same drill file was supplied more than once"))

    exact_buckets: dict[tuple[bool, int, int], list[int]] = {}
    diagnostic_buckets: dict[tuple[bool, int, int], list[int]] = {}
    for index, hit in enumerate(found):
        exact_buckets.setdefault(
            _bucket_key(hit["plated"], hit["x"], hit["y"], _DEFAULT_POSITION_TOLERANCE), []
        ).append(index)
        diagnostic_buckets.setdefault(_bucket_key(hit["plated"], hit["x"], hit["y"], 0.05), []).append(index)

    edges: list[list[int]] = []
    hit_to_expected: dict[int, list[int]] = {}
    diagnostic: list[list[int]] = []
    for exp_index, exp in enumerate(normalized_expected):
        candidate_indices = _nearby_indices(
            exact_buckets, exp["plated"], exp["x"], exp["y"], _DEFAULT_POSITION_TOLERANCE
        )
        candidates = []
        for idx in candidate_indices:
            hit = found[idx]
            if abs(hit["x"] - exp["x"]) > _DEFAULT_POSITION_TOLERANCE:
                continue
            if abs(hit["y"] - exp["y"]) > _DEFAULT_POSITION_TOLERANCE:
                continue
            if abs(hit["width"] - exp["width"]) > _DEFAULT_SIZE_TOLERANCE:
                continue
            if abs(hit["length"] - exp["length"]) > _DEFAULT_LENGTH_TOLERANCE:
                continue
            if exp["length"] - exp["width"] > _DEFAULT_LENGTH_TOLERANCE:
                if _angle_difference(hit["angle"], exp["angle"]) > _DEFAULT_ANGLE_TOLERANCE:
                    continue
            candidates.append(idx)
            hit_to_expected.setdefault(idx, []).append(exp_index)
        edges.append(candidates)
        nearby = []
        for plated in (False, True):
            for idx in _nearby_indices(diagnostic_buckets, plated, exp["x"], exp["y"], 0.05):
                hit = found[idx]
                if math.hypot(hit["x"] - exp["x"], hit["y"] - exp["y"]) < 0.05:
                    nearby.append(idx)
        diagnostic.append(nearby)

    ambiguous_expected = {exp_index for exp_index, candidates in enumerate(edges) if len(candidates) > 1}
    for idx, expected_indices in hit_to_expected.items():
        if len(expected_indices) > 1:
            ambiguous_expected.update(expected_indices)
    used: set[int] = set()
    for exp_index in ambiguous_expected:
        exp = normalized_expected[exp_index]
        used.update(edges[exp_index])
        findings.append(
            _finding(
                "ambiguous_hole_match",
                "error",
                f"Multiple expected holes or drill hits overlap the match tolerance for {exp['ref']}",
                exp["ref"],
            )
        )

    matched = 0
    for exp_index, exp in enumerate(normalized_expected):
        if exp_index in ambiguous_expected:
            continue
        if len(edges[exp_index]) == 1:
            used.add(edges[exp_index][0])
            matched += 1
            continue
        near_any = [found[idx] for idx in diagnostic[exp_index]]
        wrong_plating = [hit for hit in near_any if hit["plated"] != exp["plated"]]
        near = [hit for hit in near_any if hit["plated"] == exp["plated"]]
        if not near and wrong_plating:
            hit = min(wrong_plating, key=lambda h: math.hypot(h["x"] - exp["x"], h["y"] - exp["y"]))
            findings.append(
                _finding(
                    "drill_plating_mismatch",
                    "error",
                    f"Expected hole {exp['ref']} has wrong plating",
                    exp["ref"],
                    hit["reference"],
                )
            )
            continue
        near = [hit for hit in near if math.hypot(hit["x"] - exp["x"], hit["y"] - exp["y"]) < 0.05]
        if near:
            hit = min(near, key=lambda h: math.hypot(h["x"] - exp["x"], h["y"] - exp["y"]))
            diffs: list[tuple[str, str]] = []
            if (
                abs(hit["width"] - exp["width"]) > _DEFAULT_SIZE_TOLERANCE
                or abs(hit["length"] - exp["length"]) > _DEFAULT_LENGTH_TOLERANCE
            ):
                diffs.append(("size", "size"))
            if (
                exp["length"] - exp["width"] > _DEFAULT_LENGTH_TOLERANCE
                and _angle_difference(hit["angle"], exp["angle"]) > _DEFAULT_ANGLE_TOLERANCE
            ):
                diffs.append(("slot_orientation", "slot orientation"))
            if math.hypot(hit["x"] - exp["x"], hit["y"] - exp["y"]) > _DEFAULT_POSITION_TOLERANCE:
                diffs.append(("position", "position"))
            if hit["plated"] != exp["plated"]:
                diffs.append(("plating", "plating"))
            code = "drill_" + ("_and_".join(code for code, _ in diffs) if diffs else "mismatch")
            details = ", ".join(label for _, label in diffs) or "geometry"
            findings.append(
                _finding(
                    code,
                    "error",
                    f"Expected hole {exp['ref']} differs in {details}",
                    exp["ref"],
                    hit["reference"],
                )
            )
        else:
            findings.append(
                _finding("missing_drill", "error", f"No drill hit matches expected hole {exp['ref']}", exp["ref"])
            )

    for idx, hit in enumerate(found):
        if idx not in used:
            findings.append(
                _finding(
                    "extra_drill",
                    "error",
                    f"Unexpected drill hit at {hit['x']:.4f},{hit['y']:.4f} mm",
                    hit["reference"],
                )
            )

    counts = {
        "files": len(files),
        "expected": len(normalized_expected),
        "found": len(found),
        "matched": matched,
        "expected_pth": sum(row["plated"] for row in normalized_expected),
        "expected_npth": sum(not row["plated"] for row in normalized_expected),
        "found_pth": sum(bool(hit["plated"]) for hit in found),
        "found_npth": sum(not bool(hit["plated"]) for hit in found),
    }
    return {"passed": not any(item["severity"] == "error" for item in findings), "counts": counts, "findings": findings}
