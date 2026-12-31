"""Read-only consistency checks for KiCad assembly deliverables."""

from __future__ import annotations

import csv
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .pcb_assembly_inventory import _children, _parse


def _value(node: list[Any], key: str, default: str = "") -> str:
    for item in _children(node, key):
        if len(item) > 1 and isinstance(item[1], str):
            return item[1]
    return default


def _truth(value: str) -> bool:
    return value.strip().casefold() in {"yes", "true", "1", "on"}


def _designators(value: str) -> list[str]:
    parts = [part.strip() for part in value.split(",")]
    if not value.strip() or any(not re.fullmatch(r"[A-Za-z]+\d+", part) for part in parts):
        raise ValueError(f"invalid designator group {value!r}")
    return parts


def _read_csv(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        if not reader.fieldnames:
            raise ValueError(f"{path.name} has no CSV header")
        reader.fieldnames = [name.strip() for name in reader.fieldnames]
        keys = [re.sub(r"[^a-z0-9]", "", name.casefold()) for name in reader.fieldnames]
        if len(set(keys)) != len(keys) or "" in keys:
            raise ValueError(f"{path.name} has empty or duplicate CSV headers")
        rows = list(reader)
        if any(None in row or None in row.values() for row in rows):
            raise ValueError(f"{path.name} has a row with the wrong number of columns")
    if not rows:
        raise ValueError(f"{path.name} has no data rows")
    return rows, [str(name).strip() for name in reader.fieldnames]


def _column(headers: list[str], *names: str) -> str:
    normalized = {re.sub(r"[^a-z0-9]", "", h.casefold()): h for h in headers}
    for name in names:
        found = normalized.get(re.sub(r"[^a-z0-9]", "", name.casefold()))
        if found:
            return found
    raise ValueError(f"CSV is missing a required column ({' or '.join(names)})")


def _millimeters(text: str) -> float:
    raw = text.strip().casefold().removesuffix("mm").strip()
    value = float(raw)
    if not math.isfinite(value) or not (-1e7 < value < 1e7):
        raise ValueError("coordinate outside supported range")
    return value


def _layer(value: str) -> str:
    layer = value.strip().casefold().replace(" ", "")
    if layer in {"top", "front", "f.cu", "front.cu"}:
        return "top"
    if layer in {"bottom", "back", "b.cu", "back.cu"}:
        return "bottom"
    return layer


def _finite_number(value: str, field: str) -> float:
    number = float(value.strip())
    if not math.isfinite(number):
        raise ValueError(f"{field} must be finite")
    return number


def _failure(message: str) -> dict[str, Any]:
    return {
        "passed": False,
        "counts": {},
        "findings": [{"severity": "error", "code": "invalid_input", "message": message, "references": []}],
    }


def audit_assembly(
    pcb: Path,
    bom: Path,
    cpl: Path,
    *,
    hand_fit: Path | None = None,
    invert_y: bool = False,
    check_values: bool = False,
) -> dict[str, Any]:
    """Compare PCB footprints, grouped BOM, CPL, and optional hand-fit list.

    The function is read-only. Missing, empty, or malformed inputs fail closed
    with a JSON-safe report instead of raising parser exceptions.
    """
    try:
        board_root = _parse(Path(pcb).read_text(encoding="utf-8"))
        if not isinstance(board_root, list):
            raise ValueError("invalid PCB root")
        origin_nodes = _children(board_root, "aux_axis_origin")
        for setup in _children(board_root, "setup"):
            origin_nodes.extend(_children(setup, "aux_axis_origin"))
        if len(origin_nodes) > 1:
            raise ValueError("PCB has multiple auxiliary axis origins")
        if origin_nodes and len(origin_nodes[0]) < 3:
            raise ValueError("PCB auxiliary axis origin is malformed")
        origin_x = (
            _finite_number(str(origin_nodes[0][1]), "PCB auxiliary X origin")
            if origin_nodes and len(origin_nodes[0]) > 2
            else 0.0
        )
        origin_y = (
            _finite_number(str(origin_nodes[0][2]), "PCB auxiliary Y origin")
            if origin_nodes and len(origin_nodes[0]) > 2
            else 0.0
        )
        footprints: dict[str, dict[str, Any]] = {}
        duplicate_board: list[str] = []
        missing_board_refs = 0
        for fp in _children(board_root, "footprint"):
            if not isinstance(fp, list):
                continue
            ref = ""
            for prop in _children(fp, "property"):
                if len(prop) > 2 and prop[1] == "Reference":
                    ref = str(prop[2]).strip()
                    break
            if not ref:
                texts = _children(fp, "fp_text")
                ref = next((str(t[2]).strip() for t in texts if len(t) > 2 and t[1] == "reference"), "")
            pads = _children(fp, "pad")
            electrical = any(len(pad) > 2 and pad[2] in {"smd", "thru_hole", "connect"} for pad in pads)
            if not ref:
                missing_board_refs += int(electrical)
                continue
            if ref in footprints:
                duplicate_board.append(ref)
                continue
            attrs = {
                str(value).casefold() for attr in _children(fp, "attr") for value in attr[1:] if isinstance(value, str)
            }
            props = {
                str(p[1]).casefold(): str(p[2])
                for p in _children(fp, "property")
                if len(p) > 2 and isinstance(p[1], str)
            }
            at = _children(fp, "at")
            if electrical and (not ref or ref.startswith("REF**")):
                missing_board_refs += 1
                continue
            if electrical and (not at or len(at[0]) < 3):
                raise ValueError(f"electrical PCB footprint {ref} is missing a complete (at x y) position")
            x = _finite_number(str(at[0][1]), f"{ref} PCB X") if at and len(at[0]) > 1 else None
            y = _finite_number(str(at[0][2]), f"{ref} PCB Y") if at and len(at[0]) > 2 else None
            angle = _finite_number(str(at[0][3]), f"{ref} PCB rotation") if at and len(at[0]) > 3 else 0.0
            layer = _value(fp, "layer")
            normalized_layer = _layer(layer)
            if electrical and normalized_layer not in {"top", "bottom"}:
                raise ValueError(f"electrical PCB footprint {ref} has missing or invalid layer {layer!r}")
            value = props.get("value", "")
            dnp = (
                "dnp" in attrs
                or _truth(props.get("dnp", ""))
                or value.strip().casefold().startswith(("dnp", "dnf", "do not populate"))
            )
            footprints[ref] = {
                "electrical": electrical,
                "board_only": "board_only" in attrs,
                "exclude_bom": "exclude_from_bom" in attrs,
                "exclude_pos": "exclude_from_pos_files" in attrs,
                "dnp": dnp,
                "x": x,
                "y": y,
                "angle": angle,
                "layer": normalized_layer,
                "value": value.strip(),
                "package": str(fp[1]) if len(fp) > 1 else "",
            }
        if missing_board_refs:
            raise ValueError(f"PCB has {missing_board_refs} electrical footprint(s) with missing references")
        electrical_count = sum(bool(f["electrical"] and not f["board_only"]) for f in footprints.values())
        if not electrical_count:
            raise ValueError("PCB contains no referenced assembly-eligible electrical footprints")
        bom_rows, bom_headers = _read_csv(Path(bom))
        bom_designator_col = _column(bom_headers, "Designator", "Reference", "References", "Refs")
        bom_refs: list[str] = []
        package_mismatches: set[str] = set()
        package_col = next((h for h in bom_headers if h.casefold() == "footprint"), "")
        val_col = next((h for h in bom_headers if h.casefold() in {"comment", "value", "part"}), "")
        if check_values:
            val_col = _column(bom_headers, "Value", "Comment", "Part")
        value_mismatches: set[str] = set()
        bom_dnp_refs: set[str] = set()
        for row in bom_rows:
            refs = _designators(row.get(bom_designator_col, ""))
            if not refs:
                raise ValueError("BOM has a row with no designators")
            for ref in refs:
                bom_refs.append(ref)
                if val_col and row[val_col].strip().casefold().startswith(("dnp", "dnf", "do not populate")):
                    bom_dnp_refs.add(ref)
                if check_values and ref in footprints:
                    if not row[val_col].strip() or row[val_col].strip() != footprints[ref]["value"]:
                        value_mismatches.add(ref)
                if package_col and ref in footprints:
                    specified = row[package_col].strip().casefold()
                    actual = footprints[ref]["package"].casefold()
                    if specified not in {actual, actual.split(":")[-1]}:
                        package_mismatches.add(ref)
        cpl_rows, cpl_headers = _read_csv(Path(cpl))
        cpl_ref_col = _column(cpl_headers, "Designator", "Reference", "Ref", "Refs")
        xcol = _column(cpl_headers, "Mid X", "X", "X (mm)")
        ycol = _column(cpl_headers, "Mid Y", "Y", "Y (mm)")
        layercol = _column(cpl_headers, "Layer", "Side")
        rotcol = _column(cpl_headers, "Rotation", "Rot")
        cpl_refs: list[str] = []
        cpl_positions: dict[str, tuple[float, float, str, float]] = {}
        for row in cpl_rows:
            refs_in_row = _designators(row.get(cpl_ref_col, ""))
            if len(refs_in_row) != 1:
                raise ValueError("CPL rows must contain exactly one designator")
            ref = refs_in_row[0]
            cpl_refs.append(ref)
            cpl_layer = _layer(row.get(layercol, ""))
            if cpl_layer not in {"top", "bottom"}:
                raise ValueError(f"CPL row for {ref} has invalid layer {row.get(layercol, '')!r}")
            position = (
                _millimeters(row.get(xcol, "")),
                _millimeters(row.get(ycol, "")),
                cpl_layer,
                _finite_number(row.get(rotcol, ""), f"{ref} CPL rotation"),
            )
            cpl_positions.setdefault(ref, position)

        hand_refs: list[str] = []
        if hand_fit is not None:
            hand_rows, hand_headers = _read_csv(Path(hand_fit))
            hand_ref_col = _column(hand_headers, "Designator", "Reference", "Ref", "Refs")
            for row in hand_rows:
                hand_refs.extend(_designators(row.get(hand_ref_col, "")))
            if not hand_refs:
                raise ValueError("hand-fit CSV contains no designators")

        bom_counts, cpl_counts, hand_counts = Counter(bom_refs), Counter(cpl_refs), Counter(hand_refs)
        electrical_refs = {r for r, f in footprints.items() if f["electrical"] and not f["board_only"]}
        expected_bom = {
            r for r in electrical_refs if not footprints[r]["exclude_bom"] and not footprints[r]["dnp"]
        } - set(hand_refs)
        expected_cpl = {r for r in expected_bom if not footprints[r]["exclude_pos"]}
        findings: list[dict[str, Any]] = []

        def add(code: str, refs: set[str] | list[str], message: str, severity: str = "error") -> None:
            refs_sorted = sorted(set(refs))
            findings.append({"severity": severity, "code": code, "message": message, "references": refs_sorted})

        if duplicate_board:
            add("duplicate_pcb_reference", duplicate_board, "PCB contains duplicate footprint references.")
        for name, counts in (("BOM", bom_counts), ("CPL", cpl_counts), ("hand-fit list", hand_counts)):
            duplicated = {ref for ref, count in counts.items() if count > 1}
            if duplicated:
                add(
                    "duplicate_" + name.lower().replace(" ", "_") + "_reference",
                    duplicated,
                    f"{name} contains duplicate designators.",
                )
        bom_set, cpl_set = set(bom_refs), set(cpl_refs)
        if missing := expected_bom - bom_set:
            add("missing_bom_reference", missing, "PCB assembly footprints are missing from the BOM.")
        if extra := bom_set - expected_bom:
            add(
                "unexpected_bom_reference",
                extra,
                "BOM designators are DNP, excluded, hand-fit, or absent from the eligible PCB assembly inventory.",
            )
        if value_mismatches:
            add("bom_value_mismatch", value_mismatches, "BOM value is empty or differs from the PCB value.")
        if package_mismatches:
            add("bom_footprint_mismatch", package_mismatches, "BOM footprint differs from the board package.")
        if bom_dnp_refs:
            add("dnp_in_bom", bom_dnp_refs, "DNP components must be omitted from the machine-assembly BOM.")
        if missing := expected_cpl - cpl_set:
            add("missing_cpl_reference", missing, "Required placed components are missing from the CPL.")
        if extra := cpl_set - expected_cpl:
            add(
                "unexpected_cpl_reference",
                extra,
                "CPL designators are DNP, excluded, mechanical, or absent from the PCB assembly inventory.",
            )
        if overlap := set(hand_refs) & cpl_set:
            add("hand_fit_in_cpl", overlap, "Hand-fit components must be excluded from the machine-placement CPL.")
        if dnp_hand := {r for r in set(hand_refs) & electrical_refs if footprints[r]["dnp"]}:
            add("dnp_in_hand_fit", dnp_hand, "DNP components must be omitted from the hand-fit list.")
        if unknown := set(hand_refs) - electrical_refs:
            add(
                "unknown_hand_fit_reference",
                unknown,
                "Hand-fit list contains references without an electrical PCB footprint.",
            )
        for ref in sorted(cpl_set & set(footprints)):
            f = footprints[ref]
            x, y, layer, rotation = cpl_positions[ref]
            expected_x = f["x"] - origin_x if f["x"] is not None else None
            expected_y = f["y"] - origin_y if f["y"] is not None else None
            if expected_y is not None and invert_y:
                expected_y = -expected_y
            if (
                expected_x is not None
                and expected_y is not None
                and (abs(x - expected_x) > 0.02 or abs(y - expected_y) > 0.02)
            ):
                # CPL midpoint can legitimately differ from the footprint
                # anchor for asymmetric connector/mechanical packages. Flag
                # for review while keeping the audit focused on firm failures.
                add(
                    "cpl_coordinate_mismatch",
                    [ref],
                    "CPL midpoint differs from the PCB footprint anchor after auxiliary-origin adjustment. "
                    f"Expected ({expected_x:.4f}, {expected_y:.4f}) mm, found ({x:.4f}, {y:.4f}) mm. "
                    "Confirm the package-specific origin and configured Y-axis handling.",
                    "warning",
                )
            if f["layer"] and layer and f["layer"] != layer:
                add("cpl_layer_mismatch", [ref], "CPL side does not match the PCB footprint layer.")
            if abs(((rotation - f["angle"] + 180) % 360) - 180) > 0.2:
                add(
                    "cpl_rotation_mismatch",
                    [ref],
                    "CPL rotation differs from the PCB footprint by more than 0.2 degrees. "
                    f"Expected {f['angle']:.3f}, found {rotation:.3f}.",
                    "warning",
                )
        report_counts = {
            "pcb_references": len(footprints),
            "electrical_references": len(electrical_refs),
            "expected_bom_references": len(expected_bom),
            "bom_references": len(bom_refs),
            "expected_cpl_references": len(expected_cpl),
            "cpl_references": len(cpl_refs),
            "dnp_references": sum(bool(f["dnp"]) for f in footprints.values()),
            "mechanical_or_board_only_references": sum(
                not f["electrical"] or f["board_only"] for f in footprints.values()
            ),
            "hand_fit_references": len(hand_refs),
        }
        return {
            "passed": not any(f["severity"] == "error" for f in findings),
            "counts": report_counts,
            "findings": findings,
        }
    except (OSError, UnicodeError, csv.Error, ValueError, TypeError, IndexError) as exc:
        return _failure(str(exc))
