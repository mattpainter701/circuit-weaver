"""Read-only reconciliation of assembly, KiCad fabrication files and design limits."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import zipfile
import zlib
from argparse import ArgumentParser, Namespace
from pathlib import Path
from typing import Any

from .assembly_audit import audit_assembly
from .board_review import parse_review_plan
from .drc_runner import _kicad_cli_path
from .preflight_cam import GERBER_SUFFIX, audit_cam, inspect_geometry
from .preflight_rules import audit_rules

_CAM = ("artwork", "stencil", "drills")
_MAX_BYTES = 256 * 1024 * 1024
_MAX_FILES = 128
_INPUT_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    OverflowError,
    RecursionError,
    zlib.error,
    EOFError,
    zipfile.BadZipFile,
    NotImplementedError,
)


def _member(name: str, *, drills_only: bool = False) -> str:
    # Reject aliases, device names, alternate streams and nesting on every host.
    if (
        not name
        or any(c in name for c in '/\\:*?"<>|\0')
        or any(ord(c) < 32 for c in name)
        or name.rstrip(" .") != name
        or name.split(".")[0].rstrip().upper()
        in {"AUX", "CON", "PRN", "NUL", *(f"{prefix}{n}" for prefix in ("LPT", "COM") for n in "0123456789¹²³")}
    ):
        raise ValueError(f"Unsafe CAM filename {name!r}")
    if name.lower().endswith(".drl") or (
        not drills_only and (name.lower().endswith(".gbrjob") or GERBER_SUFFIX.search(name))
    ):
        return name
    raise ValueError(f"Unexpected CAM file {name!r}. Supply a flat KiCad plot and drill set.")


def _unpack(source: Path, dest: Path) -> None:
    dest.mkdir()
    with zipfile.ZipFile(source) as archive:
        files = archive.infolist()
        if len(files) > _MAX_FILES or sum(f.file_size for f in files) > _MAX_BYTES:
            raise ValueError("CAM archive exceeds the file count or expanded size limit")
        seen: set[str] = set()
        for info in files:
            name = _member(info.orig_filename)
            mode = stat.S_IFMT(info.external_attr >> 16)
            if (
                info.filename != name
                or name.casefold() in seen
                or mode not in (0, stat.S_IFREG)
                or info.flag_bits & 1
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            ):
                raise ValueError(f"Duplicate or unsupported CAM member {name!r}")
            seen.add(name.casefold())
            with (dest / name).open("xb") as output:
                output.write(archive.read(info))


class _Snapshot:
    """Use the same bytes for evidence and checks. Recheck the supplied inputs on return."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.records: list[dict[str, str]] = []
        self.files: dict[Path, str] = {}
        self.directories: dict[Path, set[Path]] = {}
        self.absent: set[Path] = set()

    def copy(self, path: Path, role: str, folder: str | None = None) -> Path:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > _MAX_BYTES:
            raise ValueError(f"Expected a regular {role} file up to 256 MiB: {path.name}")
        target = self.root / (folder or role) / path.name
        target.parent.mkdir(exist_ok=True)
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        self.records.append({"role": role, "name": path.name, "sha256": digest})
        self.files[path] = digest
        target.write_bytes(data)
        return target

    def board(self, path: Path) -> Path:
        if path.suffix.lower() != ".kicad_pcb":
            raise ValueError("Expected a .kicad_pcb board")
        board = self.copy(path, "board")
        for suffix in (".kicad_pro", ".kicad_dru"):
            sidecar = path.with_suffix(suffix)
            if sidecar.exists():
                self.copy(sidecar, "project" if suffix == ".kicad_pro" else "rules", "board")
            else:
                self.absent.add(sidecar)
        return board

    def cam(self, path: Path, role: str) -> Path:
        if role == "fabrication" and path.is_file() and path.suffix.lower() == ".zip":
            dest = self.root / "unpacked"
            _unpack(self.copy(path, "fabrication"), dest)
            return dest
        if not path.is_dir() or path.is_symlink():
            raise ValueError(f"Expected a flat {role} directory")
        members = set(path.iterdir())
        if len(members) > _MAX_FILES or sum(p.stat().st_size for p in members) > _MAX_BYTES:
            raise ValueError("CAM directory exceeds the file count or size limit")
        if len({p.name.casefold() for p in members}) != len(members):
            raise ValueError("Duplicate CAM filenames")
        self.directories[path] = members
        if not members:
            raise ValueError(f"Empty {role} directory")
        for p in sorted(members):
            _member(p.name, drills_only=role == "drills")
            self.copy(p, role)
        return self.root / role

    def verify(self) -> None:
        if (
            any(p.exists() for p in self.absent)
            or any(set(p.iterdir()) != names for p, names in self.directories.items())
            or any(
                p.is_symlink() or hashlib.sha256(p.read_bytes()).hexdigest() != digest
                for p, digest in self.files.items()
            )
        ):
            raise ValueError("Inputs changed during preflight. Rerun on a stable set of files.")


def preflight_pcb(
    board_path: str | Path,
    *,
    bom: str | Path | None = None,
    cpl: str | Path | None = None,
    hand_fit: str | Path | None = None,
    invert_y: bool = False,
    check_values: bool = False,
    fabrication: str | Path | None = None,
    drills: str | Path | None = None,
    plan: dict[str, Any] | str | Path | None = None,
    strict: bool = False,
    kicad_python_path: str | Path | None = None,
    kicad_cli: str | Path | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """Check explicitly supplied evidence. A passing result never authorizes manufacture."""
    checks: dict[str, Any] = {}
    assembly = any(arg is not None for arg in (bom, cpl, hand_fit)) or invert_y or check_values
    requested = (
        (["assembly"] if assembly else [])
        + (list(_CAM) if fabrication is not None else [])
        + (["layout"] if plan is not None else [])
    )
    report: dict[str, Any] = {
        "schema_version": 1,
        "board": Path(board_path).name,
        "strict": strict,
        "manufacturing_approval": False,
        "checks": checks,
        "requested": requested,
        "not_requested": [s for s in ("assembly", *_CAM, "layout") if s not in requested],
        "settings": {"invert_y": invert_y, "check_values": check_values},
    }
    errors = []
    try:
        with tempfile.TemporaryDirectory(prefix="cw-preflight-") as temp:
            work = Path(temp)
            snapshot = _Snapshot(work)
            report["inputs"] = snapshot.records
            if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
                raise ValueError("Timeout must be a positive number of seconds")
            if drills is not None and fabrication is None:
                raise ValueError("Drill files require fabrication plots")
            if not requested:
                raise ValueError("Supply a BOM and CPL, fabrication files or a layout plan")
            staged = snapshot.board(Path(board_path))
            if assembly:
                if bom is None or cpl is None:
                    raise ValueError("Assembly checks require both BOM and CPL files")
                checks["assembly"] = audit_assembly(
                    staged,
                    snapshot.copy(Path(bom), "bom"),
                    snapshot.copy(Path(cpl), "cpl"),
                    hand_fit=snapshot.copy(Path(hand_fit), "hand_fit") if hand_fit is not None else None,
                    invert_y=invert_y,
                    check_values=check_values,
                )
            if plan is not None:
                if isinstance(plan, dict):
                    document = json.dumps(plan, sort_keys=True, allow_nan=False)
                    snapshot.records.append(
                        {"role": "plan", "name": "inline.json", "sha256": hashlib.sha256(document.encode()).hexdigest()}
                    )
                else:
                    document = snapshot.copy(Path(plan), "plan").read_text(encoding="utf-8-sig")
                rules = parse_review_plan(document)
            if fabrication is not None:
                plots = snapshot.cam(Path(fabrication), "fabrication")
                holes = snapshot.cam(Path(drills), "drills") if drills is not None else plots
            if plan is not None or fabrication is not None:
                geometry = inspect_geometry(staged, work, python=kicad_python_path, timeout=timeout)
                report["kicad_version"] = geometry.get("kicad_version")
                if plan is not None:
                    checks["layout"] = audit_rules(geometry, rules)
                if fabrication is not None:
                    cli = Path(kicad_cli) if kicad_cli is not None else _kicad_cli_path()
                    if not cli:
                        raise ValueError("KiCad CLI not found. Set CIRCUIT_WEAVER_KICAD_CLI.")
                    checks.update(audit_cam(staged, work, plots, holes, geometry, cli=cli, timeout=timeout))
            snapshot.verify()
    except _INPUT_ERRORS as exc:
        errors.append(
            {
                "section": "inputs",
                "severity": "error",
                "code": "preflight_incomplete",
                "references": [],
                "message": str(exc),
            }
        )
    findings = [{**f, "section": name} for name, section in checks.items() for f in section["findings"]] + errors
    missing = [s for s in requested if s not in checks]
    totals = {severity + "s": sum(f["severity"] == severity for f in findings) for severity in ("error", "warning")}
    failed = bool(totals["errors"] or any(not check["passed"] for check in checks.values()))
    status = (
        "error" if errors or missing else "failed" if failed else "review_required" if totals["warnings"] else "passed"
    )
    report.update(
        status=status,
        passed=status == "passed" or (status == "review_required" and not strict),
        findings=findings,
        totals=totals,
        incomplete=missing,
    )
    return report


def add_preflight_arguments(parser: ArgumentParser) -> None:
    parser.add_argument("pcb", type=Path, help="KiCad board to reconcile")
    parser.add_argument("--bom", type=Path, help="Grouped machine BOM CSV")
    parser.add_argument("--cpl", type=Path, help="Machine placement CSV in mm")
    parser.add_argument("--hand-fit", type=Path, help="Manually fitted designators CSV")
    parser.add_argument(
        "--invert-y", action="store_true", help="Use positive-up CPL Y relative to the auxiliary origin"
    )
    parser.add_argument("--check-values", action="store_true", help="Require literal BOM values to match PCB values")
    parser.add_argument("--fabrication", type=Path, help="Flat KiCad Gerber job directory or ZIP with drills")
    parser.add_argument(
        "--drills", type=Path, help="Separate flat Excellon directory if drills are outside the plot set"
    )
    parser.add_argument("--plan", type=Path, help="JSON bypass and routed-net limits")
    parser.add_argument("--strict", action="store_true", help="Return nonzero on review warnings too")
    parser.add_argument("--html", type=Path, help="Also write a standalone HTML review report")


def run_preflight(args: Namespace) -> dict[str, Any]:
    report = preflight_pcb(
        args.pcb,
        bom=args.bom,
        cpl=args.cpl,
        hand_fit=args.hand_fit,
        invert_y=args.invert_y,
        check_values=args.check_values,
        fabrication=args.fabrication,
        drills=args.drills,
        plan=args.plan,
        strict=args.strict,
    )
    if args.html is not None:
        from .preflight_html import render_preflight

        path = args.html
        try:
            sources = (args.pcb, args.bom, args.cpl, args.hand_fit, args.plan, args.fabrication, args.drills)
            if (
                path.suffix.lower() != ".html"
                or path.is_symlink()
                or any(
                    p is not None and (path.resolve() == p.resolve() or path.resolve().parent == p.resolve())
                    for p in sources
                )
            ):
                raise ValueError("Use an .html output separate from all input files and CAM directories")
            path.parent.mkdir(exist_ok=True, parents=True)
            with tempfile.TemporaryDirectory(dir=path.parent) as temp:
                staged = Path(temp) / "report.html"
                staged.write_text(render_preflight(report), encoding="utf-8")
                os.replace(staged, path)
        except (OSError, ValueError) as exc:
            report.update(passed=False, status="error")
            report["totals"]["errors"] += 1
            report["findings"].append(
                {
                    "section": "report",
                    "severity": "error",
                    "code": "html_write_failed",
                    "references": [],
                    "message": str(exc),
                }
            )
    return report
