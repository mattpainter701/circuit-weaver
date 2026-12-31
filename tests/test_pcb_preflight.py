"""Exercise the same evidence path through the library, command and MCP."""

from __future__ import annotations

import hashlib
import json
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from circuit_weaver import pcb_preflight as preflight
from circuit_weaver import preflight_cam as cam
from circuit_weaver.mcp_server import _preflight_board_tool


def _assembly(folder):
    board = folder / "example.kicad_pcb"
    board.write_text("""(kicad_pcb (footprint "Resistor:R_0805"
        (layer "F.Cu") (at 1 2 90) (property "Reference" "R3")
        (property "Value" "1M") (pad "1" smd) (pad "2" smd)))""")
    bom = folder / "bom.csv"
    bom.write_text("Designator,Value,Footprint\nR3,1M,R_0805\n")
    cpl = folder / "cpl.csv"
    cpl.write_text("Designator,X,Y,Side,Rotation\nR3,1,2,Top,90\n")
    return board, bom, cpl


def _cam_set(folder):
    folder.mkdir()
    roles = [
        "Copper,L1,Top",
        "Copper,L2,Bot",
        "Profile",
        "Legend,Top",
        "Legend,Bot",
        "SolderMask,Top",
        "SolderMask,Bot",
        *cam.PASTE,
    ]
    entries = []
    for i, role in enumerate(roles):
        name = f"layer-{i}.gbr"
        contents = f"%TF.CreationDate,2024-01-01T01:00:00+00:00*%\n{role}*\n"
        if role in cam.PASTE:
            side = role.split(",")[1]
            contents = f"%TF.FileFunction,Paste,{side}*%\n%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\n"
            if side == "Top":
                contents += "%ADD10C,0.02*%\nD10*\n%TO.C,R3*%\nX100Y200D03*\n%TD*%\n"
        (folder / name).write_text(contents + "M02*\n")
        entries.append({"Path": name, "FileFunction": role})
    job = {"GeneralSpecs": {"LayerNumber": 2, "BoardThickness": 1.6}, "FilesAttributes": entries}
    (folder / "board.gbrjob").write_text(json.dumps(job))
    (folder / "board.drl").write_text(
        "M48\n; #@! TF.FileFunction,Plated,1,2,PTH\nMETRIC\nT1C0.400\n%\nG90\nT1\nX1.0Y-2.0\nM30\n"
    )
    return folder


def _geometry():
    vertices = [(0, 0), (0, 5), (5, 5), (5, 0)]
    return {
        "layers": 2,
        "thickness": 1.6,
        "dnp_paste_removed": 0,
        "paste": [{"ref": "R3", "dnp": False, "top": 1, "bottom": 0}],
        "profile": [{"start": p, "end": vertices[(i + 1) % 4], "mid": None} for i, p in enumerate(vertices)],
        "drills": [dict(ref="via", plated=True, x=1, y=2, width=0.4, length=0.4, angle=0)],
        "pads": [dict(ref="R3", pin="1", net="CLK", x=1, y=2)],
        "routes": [dict(net="CLK", length=11.5, vias=1)],
    }


@pytest.fixture
def native(monkeypatch):
    geometry = _geometry()
    monkeypatch.setattr(preflight, "inspect_geometry", lambda *a, **kw: geometry)
    monkeypatch.setattr(preflight, "_kicad_cli_path", lambda: Path("test-cli"))
    monkeypatch.setattr(cam, "_plot", lambda cli, board, folder, layers, timeout: _cam_set(folder))
    return geometry


def test_full_report_and_flat_zip(tmp_path, native):
    board, bom, cpl = _assembly(tmp_path)
    files = _cam_set(tmp_path / "cam")
    with zipfile.ZipFile(tmp_path / "plots.zip", "w", zipfile.ZIP_DEFLATED) as out:
        for member in files.iterdir():
            out.write(member, member.name)
    plan = {"routes": [{"net": "CLK", "max_mm": 11.5, "max_vias": 1}]}
    report = preflight.preflight_pcb(
        board, bom=bom, cpl=cpl, check_values=True, fabrication=tmp_path / "plots.zip", plan=plan
    )
    assert report["passed"], report["findings"]
    assert report["status"] == "passed" and not report["manufacturing_approval"]
    assert not report["incomplete"] and not report["not_requested"]
    assert report["checks"]["artwork"]["counts"]["matching_layers"] == 9
    assert report["checks"]["layout"]["counts"]["passed_measurements"] == 2
    assert report["inputs"][0]["sha256"] == hashlib.sha256(board.read_bytes()).hexdigest()
    assert str(tmp_path) not in json.dumps(report)


def test_wrong_plot_stencil_drill_and_limit_are_all_reported(tmp_path, native):
    board, *_ = _assembly(tmp_path)
    files = _cam_set(tmp_path / "cam")
    (files / "layer-0.gbr").write_text("wrong copper")
    native["paste"][0]["dnp"] = True
    native["drills"][0]["plated"] = False
    native["profile"].pop()
    report = preflight.preflight_pcb(board, fabrication=files, plan={"routes": [{"net": "CLK", "max_vias": 0}]})
    assert report["status"] == "failed"
    codes = {item["code"] for item in report["findings"]}
    assert {"plot_mismatch", "invalid_profile", "drill_plating_mismatch", "route_limit_exceeded"} <= codes
    assert any("dnp" in c for c in codes)


def test_rejects_job_that_aliases_a_role_drops_a_layer_or_adds_stale_copper(tmp_path, native):
    board, *_ = _assembly(tmp_path)
    files = _cam_set(tmp_path / "cam")
    job = files / "board.gbrjob"
    original = json.loads(job.read_text())
    for change in ({"Path": "../bad.gbr"}, {"FileFunction": "Profile"}, {"Path": "layer-1.gbr"}):
        data = json.loads(json.dumps(original))
        data["FilesAttributes"][0].update(change)
        job.write_text(json.dumps(data))
        report = preflight.preflight_pcb(board, fabrication=files)
        assert report["status"] == "error" and report["incomplete"]
    job.write_text(json.dumps(original))
    (files / "stale.g1").write_text("orphan")
    assert "Unlisted" in preflight.preflight_pcb(board, fabrication=files)["findings"][0]["message"]


def test_only_volatile_plot_metadata_is_ignored(tmp_path):
    a, b = tmp_path / "a.gbr", tmp_path / "b.gbr"
    a.write_bytes(b"%TF.CreationDate,2025-02-02T02:39:00Z*%\nX12D03*\n")
    b.write_bytes(b"%TF.CreationDate,2025-02-03T02:39:00Z*%\r\nX12D03*\r\n")
    assert cam._plot_digest(a) == cam._plot_digest(b)
    b.write_bytes(b"%TF.CreationDate,2025-02-03T02:39:00Z*%X22D03*\nX12D03*\n")
    assert cam._plot_digest(a) != cam._plot_digest(b)


def test_archive_rejects_non_local_names_unsupported_types_and_aliases(tmp_path):
    board, *_ = _assembly(tmp_path)
    archive = tmp_path / "test.zip"
    for names in (
        ["../escape.gbr"],
        [r"..\escape.gbr"],
        ["COM1.gbr"],
        ["stream:x.drl"],
        ["a.GBR", "a.gbr"],
        ["a.GBR", "link.drl"],
        ["folder/"],
        ["other.html"],
    ):
        with zipfile.ZipFile(archive, "w") as out:
            for name in names:
                entry = zipfile.ZipInfo(name)
                if name == "link.drl":
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                out.writestr(entry, "test")
        result = preflight.preflight_pcb(board, fabrication=archive)
        assert result["status"] == "error" and "CAM" in result["findings"][0]["message"]
    assert not (tmp_path / "escape.gbr").exists()


def test_incomplete_inputs_and_duplicate_plan_keys(tmp_path):
    board, bom, cpl = _assembly(tmp_path)
    plan = tmp_path / "plan.json"
    for doc in ('{"routes":[],"routes":[]}', '{"bypass":NaN}', "[]", "{"):
        plan.write_text(doc)
        assert preflight.preflight_pcb(board, plan=plan)["status"] == "error"
    for kwargs in ({}, {"bom": bom}, {"cpl": cpl}, {"drills": tmp_path}, {"check_values": True}):
        assert not preflight.preflight_pcb(board, **kwargs)["passed"]


def test_changed_input_invalidates_report(tmp_path, monkeypatch):
    board, bom, cpl = _assembly(tmp_path)
    original = preflight.audit_assembly

    def change_during_audit(*args, **kwargs):
        bom.write_text("changed")
        return original(*args, **kwargs)

    monkeypatch.setattr(preflight, "audit_assembly", change_during_audit)
    report = preflight.preflight_pcb(board, bom=bom, cpl=cpl)
    assert not report["passed"] and report["checks"]["assembly"]["passed"]
    assert "Inputs changed" in report["findings"][0]["message"]


def test_mcp_rejects_relative_paths_and_compares_literal_values(tmp_path):
    board, bom, cpl = _assembly(tmp_path)
    assert json.loads(_preflight_board_tool(str(board), "relative.csv", str(cpl)))["status"] == "error"
    bom.write_text("Designator,Comment\nR3,1m\n")
    checked = json.loads(_preflight_board_tool(str(board), str(bom), str(cpl), check_values=True))
    assert checked["findings"][0]["code"] == "bom_value_mismatch"
    assert not checked["passed"]
    assert json.loads(_preflight_board_tool(str(board), str(bom), str(cpl)))["passed"]


def test_cli_strict_warnings_and_protected_inputs(tmp_path):
    board, bom, cpl = _assembly(tmp_path)
    cpl.write_text("Designator,X,Y,Side,Rotation\nR3,1,2.2,Top,90\n")
    original = board.read_bytes()
    html = tmp_path / "audit.html"
    for options, code in (([], 0), (["--strict"], 1)):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "circuit_weaver",
                "preflight-pcb",
                str(board),
                "--bom",
                str(bom),
                "--cpl",
                str(cpl),
                "--html",
                str(html),
                *options,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == code, result.stderr
        report = json.loads(result.stdout)
        assert report["totals"] == {"errors": 0, "warnings": 1}
        assert report["status"] == "review_required" and report["passed"] == (code == 0)
        assert "R3" in html.read_text(encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "circuit_weaver",
            "preflight-pcb",
            str(board),
            "--bom",
            str(bom),
            "--cpl",
            str(cpl),
            "--html",
            str(board),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1 and json.loads(result.stdout)["status"] == "error"
    assert board.read_bytes() == original


def test_native_profile_error_or_reversed_duplicate_blocks_artwork():
    board = _geometry()
    board["profile_error"] = "invalid native polygon"
    with pytest.raises(ValueError, match="invalid native polygon"):
        cam._profile(board)
    board = _geometry()
    edge = board["profile"][0]
    board["profile"] = [edge, dict(start=edge["end"], end=edge["start"], mid=None)]
    with pytest.raises(ValueError, match="Duplicate"):
        cam._profile(board)
