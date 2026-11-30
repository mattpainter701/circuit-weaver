"""Run native checks on an editable PCB import without changing its sources."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .design_import import inventory_design
from .pcb_preview import _find_cli, _version
from .project_state import file_sha256, write_json_atomic


def verify_import(
    project: str | Path, output: str | Path, *, import_report: str | Path | None = None,
    kicad_cli: str | Path | None = None, timeout: float = 120,
) -> dict[str, Any]:
    """Record complete native ERC, DRC, and schematic parity reports for a KiCad project."""
    source = Path(project).resolve()
    destination = Path(output).resolve()
    if not source.is_file() or source.suffix.lower() != ".kicad_pro" or destination.suffix.lower() != ".json":
        raise ValueError("Provide an existing .kicad_pro source and a .json report output.")
    schematic, board = (source.with_suffix(suffix) for suffix in (".kicad_sch", ".kicad_pcb"))
    if not schematic.is_file() or not board.is_file():
        raise FileNotFoundError("Native verification requires the matching KiCad schematic and PCB.")

    def source_hashes() -> dict[str, str]:
        files = {
            str(record["path"]): str(record["sha256"])
            for record in inventory_design(source.parent, source.parent)
            if record["kind"] in {"schematic", "pcb", "kicad_project"}
        }
        rules = source.with_suffix(".kicad_dru")
        if rules.is_file():
            files[rules.name] = file_sha256(rules)
        return files

    hashes = source_hashes()
    if destination.parent == source.parent and destination.name in hashes:
        raise ValueError("Verification output must be separate from the imported sources.")
    conversion = None
    if import_report is not None:
        notes = Path(import_report)
        with notes.open("rb") as handle:
            raw = handle.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("The conversion report exceeds 256 KiB.")
        if destination == notes.resolve():
            raise ValueError("Verification output must be separate from the conversion report.")
        conversion = {"filename": notes.name, "text": raw.decode("utf-8-sig", errors="replace")}

    cli = _find_cli(kicad_cli)
    if cli is None:
        raise RuntimeError("KiCad CLI is unavailable for native import verification.")
    version, _ = _version(cli, timeout)
    with tempfile.TemporaryDirectory(prefix="cw-import-check-") as stage:
        reports = {}
        for check, command, input_file in (
            ("erc", ["sch", "erc"], schematic),
            ("drc", ["pcb", "drc", "--schematic-parity"], board),
        ):
            report = Path(stage) / f"{check}.json"
            run = subprocess.run(
                [cli, *command, "--severity-all", "--format", "json", "--output", str(report), str(input_file)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf8", errors="replace",
                timeout=timeout, check=False,
            )
            if run.returncode != 0 or not report.is_file():
                raise RuntimeError(f"Native {check.upper()} did not complete: {(run.stderr or run.stdout)[-800:]}")
            reports[check] = json.loads(report.read_text(encoding="utf-8-sig"))

    if source_hashes() != hashes:
        raise RuntimeError("Imported design or project rules changed during verification.")
    erc_count = sum(len(sheet["violations"]) for sheet in reports["erc"]["sheets"])
    counts = {
        "erc": erc_count,
        "drc": len(reports["drc"]["violations"]),
        "unconnected": len(reports["drc"]["unconnected_items"]),
        "schematic_parity": len(reports["drc"]["schematic_parity"]),
    }
    has_conversion_notes = bool(conversion and conversion["text"].strip())
    status = "review_required" if any(counts.values()) or has_conversion_notes else "checks_clear"
    result = {
        "status": status, "report": str(destination), "kicad_version": version, "finding_counts": counts,
    }
    write_json_atomic(destination, {
        **result, "source_sha256": hashes, "conversion_report": conversion, "native": reports,
        "scope": "KiCad ERC, PCB DRC, and schematic parity. This report does not certify fabrication readiness.",
    })
    return result
