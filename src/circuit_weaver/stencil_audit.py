"""Read-only comparison of KiCad X2 paste Gerbers with PCB paste counts."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

_COMPONENT = re.compile(r"%TO\.C,([^*%]+)")
_FUNCTION = re.compile(r"%TF\.FileFunction,([^*%]+)\*%", re.IGNORECASE)
_FORMAT = re.compile(r"%FS[LT]A[XY]\d\d[XY]\d\d\*%", re.IGNORECASE)


def _finding(code: str, message: str, references: list[str] | None = None) -> dict[str, Any]:
    return {"code": code, "severity": "error", "message": message, "references": references or []}


def _parse_gerber(path: Path) -> tuple[str, Counter[str], int]:
    try:
        text = path.read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read ASCII Gerber: {exc}") from exc
    if not text.strip():
        raise ValueError("empty file has no X2 headers")

    function_headers = _FUNCTION.findall(text)
    if len(function_headers) != 1:
        raise ValueError("expected exactly one X2 Paste Top/Bot FileFunction")
    file_function = function_headers[0].strip()
    side_match = re.fullmatch(r"Paste,(Top|Bot)", file_function, re.IGNORECASE)
    if not side_match:
        raise ValueError(f"unsupported paste FileFunction {file_function!r}")
    side = "top" if side_match.group(1).casefold() == "top" else "bottom"

    format_headers = re.findall(r"%FS[^*]*\*%", text, re.IGNORECASE)
    if len(format_headers) != 1 or not _FORMAT.fullmatch(format_headers[0]):
        raise ValueError("expected exactly one supported Gerber FS format declaration")
    unit_headers = re.findall(r"%MO[^*]*\*%", text, re.IGNORECASE)
    if unit_headers != ["%MOMM*%"]:
        raise ValueError("expected exactly one millimeter unit declaration and no unit switches")
    polarity_headers = re.findall(r"%LP[^*]*\*%", text, re.IGNORECASE)
    if polarity_headers != ["%LPD*%"]:
        raise ValueError("expected exactly one positive-polarity declaration and no polarity switches")

    # Aperture macros define shapes but do not plot features. Remove complete
    # macro definitions before tokenization so their primitive asterisks cannot
    # be mistaken for Gerber commands.
    macro_pattern = re.compile(r"%AM[^*]*\*.*?\*%", re.DOTALL | re.IGNORECASE)
    text_without_macros = macro_pattern.sub("", text)

    # In X2, the percent after an asterisk closes an extended command. Remove
    # that delimiter before splitting on the ordinary command terminator.
    commands = [command.strip() for command in text_without_macros.replace("*%", "*").split("*") if command.strip()]
    end_markers = [index for index, command in enumerate(commands) if command == "M02"]
    if len(end_markers) != 1:
        raise ValueError("expected exactly one Gerber end-of-file M02")
    if end_markers[0] != len(commands) - 1:
        raise ValueError("Gerber command found after M02 end-of-file marker")

    counts: Counter[str] = Counter()
    unassigned = 0
    ref: str | None = None
    in_region = False
    region_ref: str | None = None
    region_segments = 0
    for command in commands:
        if not command or command.startswith(("G04", "0 ")):
            continue
        if command.startswith("%"):
            match = _COMPONENT.fullmatch(command)
            if match:
                ref = match.group(1).strip()
                if not ref:
                    raise ValueError("empty component reference attribute")
                continue
            if command == "%TD":
                ref = None
                continue
            if command.startswith(("%TF.", "%TA.", "%TO.", "%TD", "%FS", "%MO", "%LP", "%ADD")):
                if command.startswith("%TO.C,"):
                    raise ValueError("malformed X2 component attribute")
                continue
            else:
                raise ValueError(f"unsupported extended Gerber command {command[:40]!r}")

        if command == "G36":
            if in_region:
                raise ValueError("nested G36 regions are unsupported")
            in_region = True
            region_ref = ref
            region_segments = 0
            continue
        if command == "G37":
            if not in_region:
                raise ValueError("G37 without G36")
            if region_segments == 0:
                raise ValueError("empty G36/G37 region")
            if region_ref is None:
                unassigned += 1
            else:
                counts[region_ref] += 1
            in_region = False
            region_ref = None
            continue
        if command == "M02":
            continue
        if command in {"G01", "G02", "G03"}:
            continue

        # Aperture selection is Dnn, while geometry operations end in D01/02/03.
        operation = re.search(r"D0([123])$", command)
        if operation:
            op = operation.group(1)
            if op == "3":
                if in_region:
                    raise ValueError("D03 flash inside a region is ambiguous")
                if ref is None:
                    unassigned += 1
                else:
                    counts[ref] += 1
                continue
            if op in {"1", "2"} and in_region:
                region_segments += 1
                continue
            if op == "2":
                continue
            raise ValueError("paste geometry uses drawn strokes outside a closed region")

        if re.fullmatch(r"D\d{2,3}", command):
            continue
        raise ValueError(f"unsupported Gerber command {command[:60]!r}")
    if in_region:
        raise ValueError("G36 region has no closing G37")
    return side, counts, unassigned


def audit_stencil(files: list[Path], expected: list[dict[str, Any]]) -> dict[str, Any]:
    """Audit X2 paste files against rows {ref,dnp,top,bottom}.

    Counts are discrete Gerber flashes or closed regions. This deliberately does
    not infer pad identity or compare coordinates, aperture area, or shape.
    """
    findings: list[dict[str, Any]] = []
    expected_counts: dict[str, dict[str, int]] = {"top": {}, "bottom": {}}
    dnp: set[str] = set()
    seen: set[str] = set()
    try:
        for row in expected:
            ref = row["ref"]
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("expected row has an empty or invalid ref")
            ref = ref.strip()
            key = ref.casefold()
            if key in seen:
                raise ValueError(f"duplicate expected reference {ref}")
            seen.add(key)
            top, bottom, is_dnp = row["top"], row["bottom"], row["dnp"]
            if type(top) is not int or type(bottom) is not int or top < 0 or bottom < 0 or type(is_dnp) is not bool:
                raise ValueError(f"invalid expected counts or DNP flag for {ref}")
            if is_dnp:
                dnp.add(ref)
                continue
            expected_counts["top"][ref] = top
            expected_counts["bottom"][ref] = bottom
    except (KeyError, TypeError, ValueError) as exc:
        findings.append(_finding("invalid_expected", str(exc)))
        return {
            "passed": False,
            "counts": {"expected": expected_counts, "actual": {"top": {}, "bottom": {}}},
            "findings": findings,
        }

    actual: dict[str, Counter[str]] = {"top": Counter(), "bottom": Counter()}
    unassigned = 0
    seen_sides: set[str] = set()
    for path in files:
        if not isinstance(path, Path):
            findings.append(_finding("invalid_file", "file list entries must be pathlib.Path values"))
            continue
        try:
            side, counts, unassigned_count = _parse_gerber(path)
        except ValueError as exc:
            findings.append(_finding("unsupported_or_invalid_gerber", f"{path.name}: {exc}"))
            continue
        if side in seen_sides:
            findings.append(_finding("duplicate_side_file", f"multiple paste files supplied for {side}"))
        seen_sides.add(side)
        actual[side].update(counts)
        unassigned += unassigned_count
    if unassigned:
        findings.append(_finding("unassigned_paste", f"{unassigned} paste feature(s) have no X2 component reference"))

    ref_by_key = {ref.casefold(): ref for refs in expected_counts.values() for ref in refs}
    ref_by_key.update({ref.casefold(): ref for ref in dnp})
    for side in ("top", "bottom"):
        normalized_actual: Counter[str] = Counter()
        for ref, count in actual[side].items():
            canonical = ref_by_key.get(ref.casefold())
            if canonical is None:
                findings.append(
                    _finding("extra_reference", f"paste feature(s) belong to unexpected reference {ref}", [ref])
                )
                continue
            normalized_actual[canonical] += count
            if canonical in dnp:
                findings.append(
                    _finding(
                        "dnp_leak",
                        f"DNP reference {canonical} has {count} plotted {side} paste feature(s)",
                        [canonical],
                    )
                )
            if canonical in dnp:
                continue
            expected_here = expected_counts[side][canonical]
            expected_other_side = expected_counts["bottom" if side == "top" else "top"][canonical]
            if count and not expected_here and expected_other_side:
                findings.append(
                    _finding(
                        "wrong_side",
                        f"{canonical} has paste on {side} but is expected on the opposite side",
                        [canonical],
                    )
                )
        actual[side] = normalized_actual
        for ref, expected_count in expected_counts[side].items():
            observed = normalized_actual.get(ref, 0)
            if observed != expected_count:
                findings.append(
                    _finding(
                        "paste_count_mismatch",
                        f"{ref} {side} paste count is {observed}, expected {expected_count}",
                        [ref],
                    )
                )

    return {
        "passed": not any(item["severity"] == "error" for item in findings),
        "counts": {
            "expected": expected_counts,
            "actual": {side: dict(sorted(actual[side].items())) for side in ("top", "bottom")},
            "unassigned": unassigned,
        },
        "findings": findings,
    }
