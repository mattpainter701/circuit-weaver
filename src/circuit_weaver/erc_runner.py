"""ERC runner — invokes kicad-cli sch erc headlessly and parses results.

Degrades gracefully when KiCad CLI is not installed.  All public functions
return an :class:`ErcResult` so callers never need to handle subprocess
exceptions directly.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

_logger = logging.getLogger(__name__)

# Error type substrings that indicate a hard electrical error rather than
# an informational warning. Kept conservative — only well-known categories.
_ERROR_TYPES = frozenset(
    {
        "pin_not_connected",
        "pin_unconnected",
        "no_connect_connected",
        "wire_not_connected",
        "bus_definition_conflict",
        "bus_entry_needed",
        "duplicate_reference",
        "duplicate_sheet_names",
        "power_pin_not_driven",
        "conflicting_netclasses",
        "missing_power_flag",
        "label_dangling",
        "undefined_netclass",
    }
)


@dataclass
class ErcViolation:
    """A single ERC violation from kicad-cli output.

    ``sheet`` is the hierarchical sheet path KiCad reported it on (``/`` is
    the root sheet, empty when KiCad did not say). ``net`` is the net every
    named pin of the violation is on, or None when it could not be determined
    or the pins are on different nets; each resolved item also carries its own
    ``net``.
    """

    type: str
    description: str
    severity: str  # "error" | "warning"
    items: list[dict] = field(default_factory=list)
    sheet: str = ""
    net: str | None = None


@dataclass
class ErcResult:
    """Parsed result from a kicad-cli ERC run.

    ``status`` values:
    - ``"ok"``      — ERC ran successfully (violations may still be present).
    - ``"skipped"`` — KiCad CLI not available; no ERC was performed.
    - ``"failed"``  — ERC attempted but could not complete (timeout, parse error).
    """

    status: str
    schematic: str = ""
    errors: int = 0
    warnings: int = 0
    violations: list[ErcViolation] = field(default_factory=list)
    skip_reason: str = ""

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "schematic": self.schematic,
            "errors": self.errors,
            "warnings": self.warnings,
            "skip_reason": self.skip_reason,
            "violations": [
                {
                    "type": v.type,
                    "description": v.description,
                    "severity": v.severity,
                    "sheet": v.sheet,
                    "net": v.net,
                    "items": v.items,
                }
                for v in self.violations
            ],
        }


def _kicad_cli_path() -> Path | None:
    """Locate kicad-cli on PATH or at known Windows installation paths."""
    from_path = shutil.which("kicad-cli")
    if from_path:
        return Path(from_path)
    for ver in ("10.0", "9.0", "8.0"):
        candidate = Path(f"C:/Program Files/KiCad/{ver}/bin/kicad-cli.exe")
        if candidate.exists():
            return candidate
    return None


def run_erc(schematic: str | Path, *, timeout: int = 60) -> ErcResult:
    """Run KiCad CLI ERC on *schematic* and return structured results.

    Degrades gracefully:
    - Returns ``status="skipped"`` when KiCad CLI is not installed.
    - Returns ``status="failed"`` when the schematic is missing or the
      subprocess times out / produces unparseable output.
    """
    schematic = Path(schematic)

    if not schematic.exists():
        _logger.warning("ERC skipped — schematic not found: %s", schematic)
        return ErcResult(status="failed", skip_reason=f"Schematic not found: {schematic}")

    cli = _kicad_cli_path()
    if cli is None:
        _logger.warning("KiCad CLI not found — ERC skipped. Install KiCad 8+ to enable ERC.")
        return ErcResult(
            status="skipped",
            skip_reason="KiCad CLI not available",
            schematic=str(schematic),
        )

    # Write ERC JSON to a temp file that kicad-cli can overwrite.
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        proc = subprocess.run(
            [str(cli), "sch", "erc", "--output", str(tmp_path), "--format", "json", str(schematic)],
            capture_output=True,
            text=True,
            timeout=timeout,
        )

        if not tmp_path.exists() or tmp_path.stat().st_size == 0:
            _logger.warning("kicad-cli ERC produced no output (exit %d)", proc.returncode)
            return ErcResult(
                status="failed",
                schematic=str(schematic),
                skip_reason=f"kicad-cli exited {proc.returncode} with no output",
            )

        # Without --exit-code-violations, a non-zero status is an operational
        # failure (parse/load/CLI error), not an ERC verdict.  Do not bless a
        # partial or stale JSON file that the failed process happened to leave.
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            suffix = f": {detail[:500]}" if detail else ""
            _logger.warning("kicad-cli ERC failed with exit %d%s", proc.returncode, suffix)
            return ErcResult(
                status="failed",
                schematic=str(schematic),
                skip_reason=f"kicad-cli exited {proc.returncode}{suffix}",
            )

        raw = json.loads(tmp_path.read_text(encoding="utf-8"))
        result = _parse_erc_json(raw, str(schematic))
        _annotate_violation_nets(result, cli, schematic, timeout)
        _logger.info(
            "ERC: %d error(s), %d warning(s) in %s",
            result.errors,
            result.warnings,
            schematic.name,
        )
        # Log to design.log via bridge
        from .logging_bridge import get_design_logger

        dl = get_design_logger()
        if dl:
            dl.log_erc_drc(
                check_type="erc",
                file=str(schematic),
                errors=result.errors,
                warnings=result.warnings,
                details=[v.description for v in result.violations[:5]],
            )
        return result

    except subprocess.TimeoutExpired:
        _logger.warning("kicad-cli ERC timed out after %ds", timeout)
        return ErcResult(
            status="failed",
            schematic=str(schematic),
            skip_reason=f"kicad-cli ERC timed out after {timeout}s",
        )
    except (json.JSONDecodeError, OSError) as exc:
        _logger.warning("ERC output parse error: %s", exc)
        return ErcResult(
            status="failed",
            schematic=str(schematic),
            skip_reason=f"ERC output parse error: {exc}",
        )
    finally:
        tmp_path.unlink(missing_ok=True)


def _parse_erc_json(raw: dict, schematic: str) -> ErcResult:
    """Parse kicad-cli ERC JSON into :class:`ErcResult`."""
    violations: list[ErcViolation] = []

    # KiCad 8+ groups violations by schematic sheet.  Older fixtures and
    # callers used a flat top-level ``violations`` list, so retain that shape
    # as a compatibility fallback when no sheet collection is present.
    sheets = raw.get("sheets")
    if isinstance(sheets, list):
        raw_violations = [
            (str(sheet.get("path") or ""), violation)
            for sheet in sheets
            if isinstance(sheet, dict)
            for violation in (sheet.get("violations", []) or [])
        ]
    else:
        raw_violations = [("", violation) for violation in raw.get("violations", []) or []]

    for sheet_path, v in raw_violations:
        vtype = v.get("type", "unknown")
        severity = _classify_severity(vtype, v.get("severity", "warning"))
        violations.append(
            ErcViolation(
                type=vtype,
                description=v.get("description", ""),
                severity=severity,
                items=v.get("items", []),
                sheet=sheet_path,
            )
        )

    errors = sum(1 for v in violations if v.severity == "error")
    warnings = sum(1 for v in violations if v.severity == "warning")

    return ErcResult(
        status="ok",
        schematic=schematic,
        errors=errors,
        warnings=warnings,
        violations=violations,
    )


def _classify_severity(vtype: str, raw_severity: str) -> str:
    """Map a violation type + raw severity to canonical 'error' | 'warning'.

    KiCad's JSON uses strings like ``"error"``, ``"warning"``, ``"ignore"``.
    We also up-classify known error types regardless of what kicad-cli reported,
    since some versions emit them as warnings.
    """
    if raw_severity.lower() in ("error", "err"):
        return "error"
    if vtype.lower() in _ERROR_TYPES:
        return "error"
    return "warning"


# KiCad names a pin in an ERC item as ``Symbol U1 Pin 3 [VDD, Power input, Line]``
# and the unnumbered pin of a power symbol as ``Symbol #PWR01 Hidden pin  [Power input, Line]``.
_PIN_ITEM = re.compile(r"^Symbol\s+(?P<ref>\S+)\s+(?:Hidden pin|Pin)(?:\s+(?P<pin>[^\s\[]+))?")
_QUOTED = r'"((?:[^"\\]|\\.)*)"'
_NETLIST_TOKEN = re.compile(
    rf"\(name\s+{_QUOTED}\)|\(node\s*\(ref\s+{_QUOTED}\)\s*\(pin\s+{_QUOTED}\)"
)
_PLACED_SYMBOL = re.compile(r'\(symbol\s*\(lib_id\s+"')
_REFERENCE_PROPERTY = re.compile(rf'\(property\s+"Reference"\s+{_QUOTED}')
_INSTANCE_REFERENCE = re.compile(rf"\(reference\s+{_QUOTED}\)")
_VALUE_PROPERTY = re.compile(rf'\(property\s+"Value"\s+{_QUOTED}')
_SHEET_FILE = re.compile(rf'\(property\s+"Sheet ?file"\s+{_QUOTED}')
_MAX_SHEET_FILES = 500
_NET_LOOKUP_TIMEOUT_SECONDS = 30.0


def _unquote(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


def _item_pin(item: object) -> tuple[str, str] | None:
    if not isinstance(item, dict):
        return None
    match = _PIN_ITEM.match(str(item.get("description") or ""))
    if match is None:
        return None
    reference, pin = match.group("ref"), match.group("pin") or ""
    # Only a power symbol is identified without a pin number: its value is the net.
    return (reference, pin) if pin or reference.startswith("#") else None


def _netlist_pin_nets(cli: Path, schematic: Path, timeout: float) -> dict[tuple[str, str], str]:
    """Map (reference, pin number) to its net name using KiCad's own netlist."""
    with tempfile.TemporaryDirectory(prefix="cw-erc-net-", ignore_cleanup_errors=True) as folder:
        netlist = Path(folder) / "erc.net"
        proc = subprocess.run(
            [str(cli), "sch", "export", "netlist", "--format", "kicadsexpr", "--output", str(netlist), str(schematic)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0 or not netlist.is_file():
            return {}
        text = netlist.read_text(encoding="utf-8", errors="replace")
    start = text.find("(nets")
    if start < 0:
        return {}
    pins: dict[tuple[str, str], str] = {}
    net: str | None = None
    for match in _NETLIST_TOKEN.finditer(text, start):
        name, ref, pin = match.groups()
        if name is not None:
            net = _unquote(name)
        elif net:
            pins[(_unquote(ref), _unquote(pin))] = net
    return pins


def _balanced_block(text: str, start: int) -> str:
    """Return the parenthesised expression that opens at ``start``."""
    depth = 0
    quoted = False
    index = start
    while index < len(text):
        char = text[index]
        if quoted:
            if char == "\\":
                index += 1
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
        index += 1
    return text[start:]


def _power_symbol_nets(schematic: Path) -> dict[str, str]:
    """Map each power-symbol reference (``#PWR...``) to the net it names.

    A power symbol is absent from the netlist: its value is the net. Only
    references that name exactly one net across the hierarchy are returned.
    """
    values: dict[str, set[str]] = {}
    pending = [schematic]
    seen: set[Path] = set()
    while pending and len(seen) < _MAX_SHEET_FILES:
        sheet = pending.pop()
        try:
            resolved = sheet.resolve()
            if resolved in seen or not resolved.is_file():
                continue
            seen.add(resolved)
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        pending.extend(resolved.parent / _unquote(name) for name in _SHEET_FILE.findall(text))
        for placed in _PLACED_SYMBOL.finditer(text):
            block = _balanced_block(text, placed.start())
            value = _VALUE_PROPERTY.search(block)
            if value is None:
                continue
            references = set(_REFERENCE_PROPERTY.findall(block)) | set(_INSTANCE_REFERENCE.findall(block))
            for reference in references:
                # #FLG symbols are power flags: they mark a net, they do not name one.
                if reference.startswith("#") and not reference.startswith("#FLG"):
                    values.setdefault(_unquote(reference), set()).add(_unquote(value.group(1)))
    return {reference: next(iter(nets)) for reference, nets in values.items() if len(nets) == 1}


def _annotate_violation_nets(result: ErcResult, cli: Path, schematic: Path, timeout: float) -> None:
    """Add the net name to every violation whose pins can be traced to one.

    Best effort: the ERC verdict never depends on it, so any failure leaves
    the nets unset instead of changing the result.
    """
    try:
        _resolve_violation_nets(result, cli, schematic, min(float(timeout), _NET_LOOKUP_TIMEOUT_SECONDS))
    except Exception as exc:  # A lookup failure must not turn a verdict into an operational error.
        _logger.warning("Could not determine ERC violation nets: %s", exc)


def _resolve_violation_nets(result: ErcResult, cli: Path, schematic: Path, timeout: float) -> None:
    pins = {
        pin
        for violation in result.violations
        for item in violation.items or []
        if (pin := _item_pin(item))
    }
    if not pins:
        return
    pin_nets: dict[tuple[str, str], str] = {}
    power_nets: dict[str, str] = {}
    if any(not ref.startswith("#") for ref, _pin in pins):
        pin_nets = _netlist_pin_nets(cli, schematic, timeout)
    if any(ref.startswith("#") for ref, _pin in pins):
        power_nets = _power_symbol_nets(schematic)
    for violation in result.violations:
        nets: set[str] = set()
        unresolved = False
        for item in violation.items or []:
            pin = _item_pin(item)
            if pin is None:
                continue
            net = power_nets.get(pin[0]) if pin[0].startswith("#") else pin_nets.get(pin)
            if net:
                item["net"] = net
                nets.add(net)
            else:
                unresolved = True
        if len(nets) == 1 and not unresolved:
            violation.net = next(iter(nets))
