"""Verify KiCad plots against an independent native replot of a private PCB snapshot."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .board_review import parse_review_plan
from .drill_audit import audit_drills
from .kicad_bridge import find_kicad_python
from .stencil_audit import audit_stencil

PASTE = ("SolderPaste,Top", "SolderPaste,Bot")
GERBER_SUFFIX = re.compile(r"\.(?:gbr|ger|gt[losmp]|gb[losmp]|gm\d+|g\d+|pho)$", re.I)


def _run(command: list[str], stage: str, timeout: int) -> None:
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{stage} timed out after {timeout} seconds") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-600:]
        raise ValueError(f"{stage} failed (exit {result.returncode}): {detail}")


def inspect_geometry(board: Path, work: Path, *, python: str | Path | None, timeout: int) -> dict[str, Any]:
    """Load native positions, pad layers and holes. Only work on a scratch board."""
    exe = find_kicad_python(python)
    if not exe:
        raise ValueError("KiCad Python with pcbnew was not found. Set CIRCUIT_WEAVER_KICAD_PYTHON.")
    output = work / "geometry.json"
    stencil = work / "stencil" / board.name
    stencil.parent.mkdir()
    _run(
        [exe, str(Path(__file__).with_name("_preflight_geometry.py")), str(board), str(output), str(stencil)],
        "KiCad geometry inspection",
        timeout,
    )
    geometry = json.loads(output.read_text(encoding="utf-8"))
    removed = sum(row["top"] + row["bottom"] for row in geometry["paste"] if row["dnp"])
    if bool(removed) != stencil.is_file() or removed != geometry["dnp_paste_removed"]:
        raise ValueError("Native DNP stencil copy does not account for every DNP paste opening")
    if removed:
        for suffix in (".kicad_pro", ".kicad_dru"):
            original = board.with_suffix(suffix)
            if original.is_file():
                shutil.copyfile(original, stencil.with_suffix(suffix))
    return geometry


def layer_names(count: int) -> str:
    if isinstance(count, bool) or count < 2 or count > 32 or count % 2:
        raise ValueError(f"Unsupported copper layer count {count}")
    return ",".join(
        [
            "F.Cu",
            *(f"In{i}.Cu" for i in range(1, count - 1)),
            "B.Cu",
            "F.Mask",
            "B.Mask",
            "F.Paste",
            "B.Paste",
            "F.Silkscreen",
            "B.Silkscreen",
            "Edge.Cuts",
        ]
    )


def _plot(cli: Path, board: Path, dest: Path, layers: str, timeout: int) -> None:
    dest.mkdir()
    _run(
        [str(cli), "pcb", "export", "gerbers", "-o", str(dest) + os.sep, "-l", layers, str(board)],
        "KiCad reference plot",
        timeout,
    )


def _safe_member(directory: Path, name: str) -> Path:
    if not isinstance(name, str) or not name or name in {".", ".."} or any(c in name for c in "/\\:\0"):
        raise ValueError("Gerber job must reference local files by basename")
    path = directory / name
    if path.is_symlink() or not path.is_file() or path.resolve().parent != directory.resolve():
        raise ValueError(f"Missing or nonlocal plot {name!r}")
    if not path.stat().st_size:
        raise ValueError(f"Empty plot {name!r}")
    return path


def job_files(directory: Path, geometry: dict[str, Any], *, paste_only: bool = False) -> dict[str, Path]:
    """Check job metadata, one-to-one role mapping and the complete set of layers."""
    jobs = [p for p in directory.iterdir() if p.suffix.lower() == ".gbrjob"]
    if len(jobs) != 1:
        raise ValueError("Expected one .gbrjob in the plot directory")
    job = parse_review_plan(_safe_member(directory, jobs[0].name).read_text(encoding="utf-8-sig"))
    specs = job.get("GeneralSpecs")
    if not isinstance(specs, dict):
        raise ValueError("Missing Gerber job general specifications")
    count = geometry["layers"]
    if type(specs.get("LayerNumber")) is not int or specs.get("LayerNumber") != count:
        raise ValueError("Gerber job copper layer count differs from the board")
    thickness = specs.get("BoardThickness")
    if type(thickness) not in (float, int) or abs(thickness - geometry["thickness"]) > 0.001:
        raise ValueError("Gerber job board thickness differs from the board")
    wanted = set(PASTE)
    if not paste_only:
        wanted.update(
            {
                "Profile",
                "SolderMask,Top",
                "SolderMask,Bot",
                "Legend,Top",
                "Legend,Bot",
                "Copper,L1,Top",
                f"Copper,L{count},Bot",
            }
        )
        wanted.update(f"Copper,L{i},Inr" for i in range(2, count))
    roles: dict[str, Path] = {}
    seen: set[str] = set()
    entries = job.get("FilesAttributes")
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError("Invalid Gerber job file list")
    for entry in entries:
        role = entry.get("FileFunction")
        path = _safe_member(directory, entry.get("Path"))
        if not isinstance(role, str) or role not in wanted:
            raise ValueError(f"Unsupported plot role {role!r} in Gerber job")
        if role in roles or path.name.casefold() in seen:
            raise ValueError(f"Duplicate Gerber role or filename for {role}")
        roles[role] = path
        seen.add(path.name.casefold())
    if missing := wanted - roles.keys():
        raise ValueError("Missing Gerber layers: " + ", ".join(sorted(missing)))
    extras = sorted(p.name for p in directory.iterdir() if GERBER_SUFFIX.search(p.name) and p not in roles.values())
    if extras:
        raise ValueError("Unlisted Gerber layers: " + ", ".join(extras))
    return roles


def _plot_digest(path: Path) -> str:
    # Match only the two complete volatile KiCad lines. Do not strip aperture,
    # origin, project, polarity, net or component attributes.
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for raw in stream:
            line = raw.rstrip(b"\r\n")
            if re.fullmatch(rb"%TF\.CreationDate,[0-9T:.+\-Z]+\*%", line):
                continue
            if re.fullmatch(rb"G04 Created by KiCad \(PCBNEW [^*]+\) date [0-9 :\-]+\*", line):
                continue
            h.update(line + b"\n")
    return h.hexdigest()


def plot_variant(
    cli: Path, board: Path, work: Path, geometry: dict[str, Any], plots: dict[str, Path], *, timeout: int
) -> None:
    """Replace only the two private paste plots, preserving the full-set job."""
    if not geometry["dnp_paste_removed"]:
        return
    variant = work / "variant-plots"
    _plot(cli, work / "stencil" / board.name, variant, "F.Paste,B.Paste", timeout)
    variant_roles = job_files(variant, geometry, paste_only=True)
    for key in PASTE:
        shutil.copyfile(variant_roles[key], plots[key])


def _profile(geometry: dict[str, Any]) -> dict[str, int]:
    """Reject dangling and branching Edge.Cuts centerlines, including open slots."""
    if geometry.get("profile_error"):
        raise ValueError(geometry["profile_error"])
    adj: dict[tuple[float, ...], list[tuple[float, ...]]] = {}
    unique = set()
    for edge in geometry["profile"]:
        a, b = (tuple(round(t, 6) for t in edge[key]) for key in ("start", "end"))
        edge_key = (min(a, b), max(a, b), tuple(edge["mid"] or []))
        if edge_key in unique:
            raise ValueError("Duplicate Edge.Cuts primitive")
        unique.add(edge_key)
        if a == b and not edge["mid"]:
            raise ValueError("Zero length outline segment")
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    if not adj or any(len(nb) != 2 for nb in adj.values()):
        raise ValueError("Edge.Cuts contains missing, open or branching outlines")
    loops = 0
    while adj:
        loops += 1
        todo = [next(iter(adj))]
        while todo:
            todo.extend(adj.pop(todo.pop(), []))
    return {"closed_contours": loops, "profile_edges": len(geometry["profile"])}


def audit_cam(
    board: Path, work: Path, plots: Path, drills: Path, geometry: dict[str, Any], *, cli: Path, timeout: int
) -> dict[str, Any]:
    if geometry.get("unsupported_vias"):
        raise ValueError("Blind, buried and microvia drill spans are unsupported")
    roles = job_files(plots, geometry)
    native = work / "reference"
    _plot(cli, board, native, layer_names(geometry["layers"]), timeout)
    expected = job_files(native, geometry)
    plot_variant(cli, board, work, geometry, expected, timeout=timeout)
    findings = []
    rows = []
    for role, path in sorted(roles.items()):
        match = _plot_digest(path) == _plot_digest(expected[role])
        rows.append({"role": role, "file": path.name, "matches": match})
        if not match:
            findings.append(
                {
                    "severity": "error",
                    "code": "plot_mismatch",
                    "references": [path.name],
                    "message": f"{role} differs from the current board's native plot. "
                    "Check the board revision, KiCad version, layer and plot settings.",
                }
            )
    counts = {"layers": len(rows), "matching_layers": sum(r["matches"] for r in rows)}
    try:
        counts.update(_profile(geometry))
    except ValueError as exc:
        findings.append({"severity": "error", "code": "invalid_profile", "references": [], "message": str(exc)})
    drill_files = sorted(p for p in drills.iterdir() if p.suffix.lower() == ".drl")
    if not drill_files:
        raise ValueError("No .drl files in the drill directory")
    if plots != drills and any(p.suffix.lower() == ".drl" for p in plots.iterdir()):
        raise ValueError("Two drill locations provided. Keep exactly one set of drill files.")
    stencil = audit_stencil([roles[key] for key in PASTE], geometry["paste"])
    stencil["counts"]["dnp_openings_removed"] = geometry["dnp_paste_removed"]
    return {
        "artwork": {"passed": not findings, "counts": counts, "findings": findings, "layers": rows},
        "stencil": stencil,
        "drills": audit_drills(
            [_safe_member(drills, p.name) for p in drill_files], geometry["drills"], layers=geometry["layers"]
        ),
    }
