"""Authored keep-out areas that exclude copper must reach the real board.

A ``kind: keepout`` record used to keep parts out during placement and nothing
else, so a "barrier" drawn in the spec left tracks free to cross it. The record
now says what it excludes; when that includes copper it becomes a KiCad rule
area that survives placement and routing, that the router respects, and that
KiCad DRC enforces. A record that does not say stays what it was.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from circuit_weaver.autoroute import _find_freerouting_command, autoroute_pcb
from circuit_weaver.component_db import ComponentDef, PinDef
from circuit_weaver.design_ir import normalize_design_spec
from circuit_weaver.drc_runner import run_drc
from circuit_weaver.evidence import EvidenceLedger
from circuit_weaver.kicad_bridge import find_kicad_python, run_kicad
from circuit_weaver.pcb_keepouts import copper_keepouts
from circuit_weaver.pcb_layout import copper_keepout_report, place_pcb
from circuit_weaver.placement_optimizer import PlacementConfig, _build_constraint_plan
from circuit_weaver.schematic_pcb import _authored_board_rules

RESISTOR = "Resistor_SMD:R_0603_1608Metric"
BARRIER = {
    "kind": "keepout", "id": "barrier", "x_mm": 18, "y_mm": 0, "width_mm": 4, "height_mm": 30,
    "excludes": ["tracks", "vias", "copper_pour"], "reason": "Barrier between two sections",
}


def _spec(*constraints: dict) -> dict:
    return {
        "project": "CW_Test_Keepouts",
        "passives": [{"ref": "R1", "value": "10k", "pin_nets_extra": {"1": "SIG", "2": "GND"}}],
        "pcb_constraints": list(constraints),
    }


# --------------------------------------------------------------------------
# The record
# --------------------------------------------------------------------------


def test_a_keepout_that_does_not_say_what_it_excludes_is_left_exactly_as_authored():
    record = {"kind": "keepout", "target": "antenna", "x": 1, "y": 2, "width": 3, "height": 4}

    ir = normalize_design_spec(_spec(record))

    assert ir.pcb_constraints == [record]
    assert copper_keepouts(ir.pcb_constraints) == []


def test_copper_keepout_is_normalized_with_canonical_order_and_all_layers_by_default():
    ir = normalize_design_spec(_spec({**BARRIER, "excludes": ["copper_pour", "Tracks", "vias"]}))

    assert copper_keepouts(ir.pcb_constraints) == [{
        "id": "barrier", "x_mm": 18.0, "y_mm": 0.0, "width_mm": 4.0, "height_mm": 30.0,
        "excludes": ["tracks", "vias", "copper_pour"], "layers": [],
        "reason": "Barrier between two sections",
    }]


@pytest.mark.parametrize("change, expected", [
    ({"excludes": ["tracks", "silkscreen"]}, "unknown value(s) silkscreen"),
    ({"excludes": []}, "non-empty list"),
    ({"excludes": ["tracks", "tracks"]}, "repeats a value"),
    ({"reason": "  "}, "must state reason"),
    ({"width_mm": None}, "must declare a rectangle"),
    ({"height_mm": 0}, "must declare a rectangle"),
    ({"layers": ["F.Cu", "Top"]}, "unknown copper layer(s) Top"),
    ({"layers": []}, "non-empty list of copper layer names"),
    ({"layers": ["F.Cu", "F.Cu"]}, "repeats a layer"),
    ({"id": "has space"}, ".id must be"),
    ({"excludes": ["footprints"], "layers": ["F.Cu"]}, "applies only when the area excludes copper"),
])
def test_malformed_copper_keepouts_are_rejected_when_the_spec_is_normalized(change, expected):
    with pytest.raises(ValueError, match=expected.replace("(", r"\(").replace(")", r"\)")):
        normalize_design_spec(_spec({**BARRIER, **change}))


def test_two_copper_keepouts_may_not_share_an_id():
    ir = normalize_design_spec(_spec(BARRIER, {**BARRIER, "x_mm": 30}))
    with pytest.raises(ValueError, match="share the id 'barrier'"):
        copper_keepouts(ir.pcb_constraints)


def test_build_rejects_a_keepout_outside_the_board_and_ignores_specs_without_copper_keepouts():
    assert _authored_board_rules(None, 40, 30) is None
    assert _authored_board_rules(_spec({"kind": "keepout", "x": 1, "y": 1, "width": 2, "height": 2}), 40, 30) is None
    assert _authored_board_rules(_spec(BARRIER), 40, 30)["keepouts"][0]["id"] == "barrier"
    with pytest.raises(ValueError, match="reaches outside the 20 x 30 mm board outline"):
        _authored_board_rules(_spec(BARRIER), 20, 30)


# --------------------------------------------------------------------------
# Placement: parts are kept out only when the area says so
# --------------------------------------------------------------------------


def _part(ref: str) -> ComponentDef:
    return ComponentDef(mpn=ref, source_ref=ref, footprint=RESISTOR,
                        pins=[PinDef("1", "1", "passive", "L"), PinDef("2", "2", "passive", "R")],
                        pin_nets={"1": "A", "2": "B"})


def _plan(*constraints: dict):
    config = PlacementConfig(board_width_mm=40, board_height_mm=30)
    return _build_constraint_plan([_part("R1")], config, list(constraints))[1]


def test_placement_keeps_parts_out_by_default_and_when_footprints_are_excluded():
    plain = _plan({"kind": "keepout", "x": 1, "y": 2, "width": 3, "height": 4})
    both = _plan({**BARRIER, "excludes": ["footprints", "tracks"]})

    assert [row["id"] for row in plain.keepouts] == ["keepout_1"]
    assert [row["id"] for row in both.keepouts] == ["barrier"]


def test_placement_lets_parts_straddle_an_area_that_excludes_copper_only():
    plan = _plan(BARRIER)

    assert plan.keepouts == []
    assert plan.deferred == [{"index": 0, "kind": "keepout", "target": "",
                              "reason": "Keep-out excludes copper only; parts are not kept out of it."}]


# --------------------------------------------------------------------------
# The stage report
# --------------------------------------------------------------------------


def _area(name="cw-keepout:barrier"):
    return {"name": name, "id": "barrier", "layers": ["F.Cu", "B.Cu"], "excludes": ["tracks", "vias"],
            "x_mm": 118.0, "y_mm": 70.0, "width_mm": 4.0, "height_mm": 30.0, "outline_sha256": "0" * 64}


def test_report_is_absent_without_areas_and_names_each_pad_inside_one():
    assert copper_keepout_report({"rule_areas": [], "rule_area_pad_conflicts": []}) is None
    assert copper_keepout_report({}) is None

    clear = copper_keepout_report({"rule_areas": [_area()], "rule_area_pad_conflicts": []})
    assert clear["status"] == "clear" and clear["count"] == 1

    blocked = copper_keepout_report({"rule_areas": [_area()], "rule_area_pad_conflicts": [
        {"area": "cw-keepout:barrier", "reference": "U3", "pad": "4", "net": "X", "layer": "F.Cu",
         "excludes": ["tracks"]},
    ]})
    assert blocked["status"] == "blocked"
    assert "U3 pad 4 in cw-keepout:barrier (F.Cu)" in blocked["message"]


def test_report_says_when_a_stage_lost_or_changed_an_area():
    lost = copper_keepout_report({"rule_areas": []}, {"rule_areas": [_area()]})
    moved = copper_keepout_report({"rule_areas": [{**_area(), "x_mm": 119.0}]}, {"rule_areas": [_area()]})

    assert lost["status"] == moved["status"] == "changed"
    assert "changed or were lost" in lost["message"]


# --------------------------------------------------------------------------
# Real KiCad and Freerouting
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def native():
    python = find_kicad_python()
    roots = [Path(os.getenv("KICAD_FOOTPRINT_DIR", "/usr/share/kicad/footprints"))]
    roots += [Path(f"C:/Program Files/KiCad/{v}/share/kicad/footprints") for v in ("10.0", "9.0", "8.0")]
    root = next((p for p in roots if (p / "Resistor_SMD.pretty").is_dir()), None)
    if not python or not root:
        reason = "Copper keep-out board tests require KiCad pcbnew and its standard footprints"
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    return python, root


def _board(tmp_path: Path, native, name: str, parts: list[dict], tracks: list[dict] = ()) -> Path:
    python, root = native
    layout = tmp_path / f"{name}.json"
    layout.write_text(json.dumps({"size": [40, 30], "parts": parts, "tracks": list(tracks)}), encoding="utf-8")
    board = tmp_path / f"{name}.kicad_pcb"
    fixture = Path(__file__).parent / "fixtures" / "make_layout_pcb.py"
    subprocess.run([python, str(fixture), str(root), str(board), str(layout)], check=True, capture_output=True,
                   timeout=120)
    return board


def _resistor(ref: str, x: float, y: float, nets=("SIG", "GND")) -> dict:
    return {"ref": ref, "footprint": RESISTOR, "nets": list(nets), "at": [x, y]}


def _with_areas(board: Path, native, *areas: dict) -> tuple[Path, dict]:
    output = board.with_name(board.stem + "_areas.kicad_pcb")
    result = run_kicad("add_rule_areas", board=str(board), output=str(output), python_path=native[0],
                       areas=copper_keepouts(areas))
    return output, result


def _violation_types(board: Path) -> list[str]:
    drc = run_drc(board, evidence_ledger=EvidenceLedger())
    assert drc.status == "ok", drc.failure_reason
    return sorted(row["type"] for row in drc.raw_report["violations"] if row["severity"] == "error")


@pytest.mark.skip_category("optional-tool")
def test_area_is_written_as_a_rule_area_with_the_authored_restrictions_and_layers(tmp_path, native):
    board = _board(tmp_path, native, "plain", [_resistor("R1", 5, 14), _resistor("R2", 35, 14)])
    front = {**BARRIER, "id": "front_only", "x_mm": 30, "width_mm": 2, "y_mm": 20, "height_mm": 5,
             "excludes": ["copper_pour"], "layers": ["F.Cu"]}

    output, result = _with_areas(board, native, BARRIER, front)

    assert result["status"] == "ok", result
    assert result["saved_rule_areas_verified"] is True
    assert result["added_rule_areas"] == ["cw-keepout:barrier", "cw-keepout:front_only"]
    assert result["rule_area_count"] == 2 and result["zone_count"] == 2
    barrier, front_only = result["rule_areas"]
    # The board outline starts at (100, 70); authored coordinates are board-relative.
    assert (barrier["x_mm"], barrier["y_mm"], barrier["width_mm"], barrier["height_mm"]) == (118.0, 70.0, 4.0, 30.0)
    assert barrier["layers"] == ["F.Cu", "B.Cu"] and barrier["excludes"] == ["tracks", "vias", "copper_pour"]
    assert front_only["layers"] == ["F.Cu"] and front_only["excludes"] == ["copper_pour"]
    assert result["rule_area_pad_conflicts"] == []
    # Nothing but the areas was added, and the source board is untouched.
    before = run_kicad("inspect", board=str(board), python_path=native[0])
    assert before["rule_area_count"] == 0 and before["rule_areas"] == []
    assert [f["pads"] for f in result["footprints"]] == [f["pads"] for f in before["footprints"]]


@pytest.mark.skip_category("optional-tool")
def test_unknown_layer_and_duplicate_area_are_refused_by_the_board(tmp_path, native):
    board = _board(tmp_path, native, "plain", [_resistor("R1", 5, 14)])

    _, inner = _with_areas(board, native, {**BARRIER, "layers": ["In1.Cu"]})
    assert inner["status"] == "error" and "does not have: In1.Cu" in inner["message"]

    once, first = _with_areas(board, native, BARRIER)
    assert first["status"] == "ok"
    _, again = _with_areas(once, native, BARRIER)
    assert again["status"] == "error" and "already has a rule area named cw-keepout:barrier" in again["message"]


@pytest.mark.skip_category("optional-tool")
def test_kicad_drc_flags_a_track_inside_the_area_and_passes_one_outside(tmp_path, native):
    parts = [_resistor("R1", 5, 14)]
    outside = _board(tmp_path, native, "outside", parts, [{"net": "SIG", "from": [8, 8], "to": [14, 8]}])
    crossing = _board(tmp_path, native, "crossing", parts, [{"net": "SIG", "from": [8, 8], "to": [25, 8]}])

    clean, _ = _with_areas(outside, native, BARRIER)
    dirty, _ = _with_areas(crossing, native, BARRIER)

    assert _violation_types(clean) == []
    # The same track is legal until the area exists.
    assert _violation_types(crossing) == []
    assert _violation_types(dirty) == ["items_not_allowed"]


@pytest.mark.skip_category("optional-tool")
def test_a_pad_inside_a_copper_keepout_blocks_placement_and_routing_naming_part_and_pad(tmp_path, native):
    # R2's pad 1 sits in the barrier; its courtyard alone would not matter.
    board = _board(tmp_path, native, "inside", [_resistor("R1", 5, 14), _resistor("R2", 22.5, 14)])
    kept, result = _with_areas(board, native, BARRIER)

    assert [(row["reference"], row["pad"], row["area"]) for row in result["rule_area_pad_conflicts"]] == [
        ("R2", "1", "cw-keepout:barrier")]

    placed = place_pcb(kept, tmp_path / "placed.kicad_pcb", iterations=50, kicad_python_path=native[0])
    assert placed["status"] == "error" and placed["code"] == "pad-in-copper-keepout"
    assert "R2 pad 1 in cw-keepout:barrier (F.Cu)" in placed["message"]
    assert not (tmp_path / "placed.kicad_pcb").exists()

    if _find_freerouting_command():
        routed = autoroute_pcb(kept, output_path=str(tmp_path / "r.ses"),
                               routed_board_path=str(tmp_path / "routed.kicad_pcb"), kicad_python_path=native[0])
        assert routed["status"] == "error" and routed["code"] == "pad-in-copper-keepout"
        assert "R2 pad 1" in routed["message"]
        assert not (tmp_path / "r.ses").exists() and not (tmp_path / "routed.kicad_pcb").exists()


@pytest.mark.skip_category("optional-tool")
def test_a_courtyard_over_a_copper_only_area_is_allowed_and_the_area_survives_placement(tmp_path, native):
    # A two-pad part straddles a narrow strip: body over it, pads on either side.
    board = _board(tmp_path, native, "straddle", [_resistor("R1", 5, 14), _resistor("R2", 20, 14)])
    strip = {**BARRIER, "x_mm": 19.9, "width_mm": 0.2}
    kept, result = _with_areas(board, native, strip)
    assert result["rule_area_pad_conflicts"] == []

    placed = place_pcb(kept, tmp_path / "placed.kicad_pcb", iterations=50, kicad_python_path=native[0])

    assert placed["status"] == "ok", placed
    report = placed["placement"]["copper_keepouts"]
    assert report["status"] == "clear" and [row["name"] for row in report["areas"]] == ["cw-keepout:barrier"]
    after = run_kicad("inspect", board=str(tmp_path / "placed.kicad_pcb"), python_path=native[0])
    assert after["rule_areas"] == result["rule_areas"]


def _route(board: Path, tmp_path: Path, native, name: str) -> tuple[dict, dict]:
    routed = tmp_path / f"{name}_routed.kicad_pcb"
    result = autoroute_pcb(board, output_path=str(tmp_path / f"{name}.ses"), routed_board_path=str(routed),
                           max_passes=20, timeout_seconds=120, kicad_python_path=native[0])
    assert result["status"] == "ok", result.get("message")
    geometry = run_kicad("inspect", board=str(routed), include_route_geometry=True, python_path=native[0])
    return result, geometry


def _copper_in(geometry: dict, area: dict, layer_ids=None) -> list[dict]:
    """Track segments and vias whose centreline enters the rectangle (board-relative mm)."""
    left, top = 100 + area["x_mm"], 70 + area["y_mm"]
    right, bottom = left + area["width_mm"], top + area["height_mm"]

    def inside(x, y):
        return left < x < right and top < y < bottom

    hits = []
    for track in geometry["tracks"]:
        if layer_ids is not None and track["layer_id"] not in layer_ids:
            continue
        (x0, y0), (x1, y1) = track["start_mm"], track["end_mm"]
        if any(inside(x0 + (x1 - x0) * step / 200, y0 + (y1 - y0) * step / 200) for step in range(201)):
            hits.append(track)
    hits += [via for via in geometry["vias"] if inside(via["x_mm"], via["y_mm"])]
    return hits


@pytest.mark.skip_category("optional-tool")
def test_freerouting_keeps_tracks_and_vias_out_of_the_area_it_would_otherwise_cross(tmp_path, native):
    if not _find_freerouting_command():
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail("Freerouting is required")
        pytest.skip("Freerouting is required to prove the router respects keep-out areas")
    parts = [_resistor("R1", 5, 14), _resistor("R2", 35, 14)]
    block = {**BARRIER, "id": "block", "x_mm": 19, "y_mm": 13, "width_mm": 2, "height_mm": 2}
    plain = _board(tmp_path, native, "plain", parts)
    kept, _ = _with_areas(plain, native, block)

    _, direct = _route(plain, tmp_path, native, "plain")
    result, detoured = _route(kept, tmp_path, native, "kept")

    # Without the area the shortest route runs straight through that square.
    assert _copper_in(direct, block)
    # The Specctra file handed to the router carries the area on both layers.
    dsn = (tmp_path / "plain_areas_autoroute.dsn").read_text(encoding="utf-8")
    assert dsn.count("(keepout ") == 2 and "polygon F.Cu" in dsn and "polygon B.Cu" in dsn
    assert _copper_in(detoured, block) == []
    assert detoured["track_count"] > 0
    assert result["drc"]["passed"] is True
    assert result["copper_keepouts"]["status"] == "clear"
    assert detoured["rule_areas"] == run_kicad("inspect", board=str(kept), python_path=native[0])["rule_areas"]


@pytest.mark.skip_category("optional-tool")
def test_freerouting_changes_layer_to_pass_an_area_that_excludes_one_layer_only(tmp_path, native):
    if not _find_freerouting_command():
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail("Freerouting is required")
        pytest.skip("Freerouting is required to prove the router respects keep-out areas")
    front = {**BARRIER, "layers": ["F.Cu"], "excludes": ["tracks", "vias"]}
    kept, _ = _with_areas(_board(tmp_path, native, "plain", [_resistor("R1", 5, 14), _resistor("R2", 35, 14)]),
                          native, front)

    result, geometry = _route(kept, tmp_path, native, "front")

    front_id = next(row["id"] for row in geometry["copper_layers"] if row["name"] == "F.Cu")
    assert _copper_in(geometry, front, layer_ids={front_id}) == []
    assert [via for via in geometry["vias"] if 118 < via["x_mm"] < 122] == []
    # The nets still cross the strip, on the layer the area leaves free.
    assert _copper_in(geometry, front)
    assert result["drc"]["passed"] is True
