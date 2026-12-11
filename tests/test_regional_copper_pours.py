"""Each isolated section must be able to have its own ground pour.

The pour command knew one net over the whole board outline, which on a board
with isolated sections would flood one ground across the barrier. A design can
now author ``kind: copper_pour`` regions: a net, its layers and a rectangle.
Several regions are poured in one run; regions of different nets that overlap,
and a region that reaches into a copper keep-out, are refused. Without regions
the command is the whole-board, single-net command it was.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from circuit_weaver import dispatcher
from circuit_weaver.design_ir import normalize_design_spec
from circuit_weaver.drc_runner import _kicad_cli_path
from circuit_weaver.kicad_bridge import find_kicad_python, run_kicad
from circuit_weaver.pcb_ground_plane import (
    _validate_plan,
    _validate_regional_plan,
    add_copper_pours,
    design_copper_pours,
)
from circuit_weaver.pcb_keepouts import copper_keepouts, copper_pours, pour_conflicts

RESISTOR = "Resistor_SMD:R_0603_1608Metric"
FILL = {"protected_connections": [], "edge_clearance_mm": 0.5, "clearance_mm": 0.25, "min_thickness_mm": 0.2,
        "thermal_gap_mm": 0.25, "thermal_spoke_width_mm": 0.3}
BARRIER = {"kind": "keepout", "id": "barrier", "x_mm": 18, "y_mm": 0, "width_mm": 4, "height_mm": 30,
           "excludes": ["tracks", "vias", "copper_pour"], "reason": "Barrier between two sections"}
LEFT = {"kind": "copper_pour", "id": "logic_gnd", "net": "GND", "layers": ["F.Cu"],
        "x_mm": 0, "y_mm": 0, "width_mm": 18, "height_mm": 30}
RIGHT = {"kind": "copper_pour", "id": "iso_gnd", "net": "GND_ISO", "layers": ["F.Cu"],
         "x_mm": 22, "y_mm": 0, "width_mm": 18, "height_mm": 30}


def _spec(*constraints: dict) -> dict:
    return {
        "project": "CW_Test_Pours",
        "passives": [{"ref": "R1", "value": "10k", "pin_nets_extra": {"1": "SIG", "2": "GND"}}],
        "pcb_constraints": list(constraints),
    }


# --------------------------------------------------------------------------
# The record
# --------------------------------------------------------------------------


def test_regions_are_read_from_the_design_in_spec_order():
    ir = normalize_design_spec(_spec(BARRIER, LEFT, RIGHT))

    assert copper_pours(ir.pcb_constraints) == [
        {"id": "logic_gnd", "net": "GND", "layers": ["F.Cu"],
         "x_mm": 0.0, "y_mm": 0.0, "width_mm": 18.0, "height_mm": 30.0},
        {"id": "iso_gnd", "net": "GND_ISO", "layers": ["F.Cu"],
         "x_mm": 22.0, "y_mm": 0.0, "width_mm": 18.0, "height_mm": 30.0},
    ]


@pytest.mark.parametrize("change, expected", [
    ({"net": ""}, "must name the net to pour"),
    ({"layers": None}, "layers must list the copper layers"),
    ({"layers": ["F.Cu", "Front"]}, "unknown copper layer"),
    ({"layers": ["F.Cu", "F.Cu"]}, "repeats a layer"),
    ({"width_mm": 0}, "must declare a rectangle"),
    ({"x_mm": None}, "must declare a rectangle"),
    ({"id": "two words"}, ".id must be"),
])
def test_malformed_regions_are_rejected_when_the_spec_is_normalized(change, expected):
    with pytest.raises(ValueError, match=expected):
        normalize_design_spec(_spec({**LEFT, **change}))


def test_two_regions_may_not_share_an_id():
    with pytest.raises(ValueError, match="two copper pours share the id 'logic_gnd'"):
        normalize_design_spec(_spec(LEFT, {**RIGHT, "id": "logic_gnd"}))


# --------------------------------------------------------------------------
# Refusals
# --------------------------------------------------------------------------


def _conflicts(*constraints: dict) -> list[str]:
    records = normalize_design_spec(_spec(*constraints)).pcb_constraints
    return pour_conflicts(copper_pours(records), copper_keepouts(records))


def test_regions_of_different_nets_that_overlap_on_a_layer_are_refused():
    assert _conflicts(LEFT, {**RIGHT, "x_mm": 17}) == [
        "copper pours 'logic_gnd' (GND) and 'iso_gnd' (GND_ISO) overlap on a shared layer"]
    # Sharing an edge is not an overlap, and neither is the same area on different layers.
    assert _conflicts(LEFT, {**RIGHT, "x_mm": 18}) == []
    assert _conflicts({**LEFT, "layers": ["B.Cu"]}, {**RIGHT, "x_mm": 5}) == []
    assert _conflicts({**LEFT, "layers": ["F.Cu", "B.Cu"]}, {**RIGHT, "x_mm": 5}) != []


def test_a_region_that_reaches_into_a_copper_keepout_is_refused():
    assert _conflicts(BARRIER, {**LEFT, "width_mm": 19}) == [
        "copper pour 'logic_gnd' (GND) reaches into keep-out 'barrier'"]
    assert _conflicts(BARRIER, LEFT, RIGHT) == []
    # An area that only keeps tracks out does not restrict pours ...
    assert _conflicts({**BARRIER, "excludes": ["tracks"]}, {**LEFT, "width_mm": 19}) == []
    # ... and one limited to another layer does not restrict this one.
    assert _conflicts({**BARRIER, "layers": ["B.Cu"]}, {**RIGHT, "x_mm": 20, "width_mm": 20}) == []


def test_reading_the_design_fails_closed_on_any_conflict():
    with pytest.raises(ValueError, match="reaches into keep-out 'barrier'"):
        design_copper_pours(_spec(BARRIER, {**LEFT, "width_mm": 19}))
    with pytest.raises(ValueError, match="overlap on a shared layer"):
        design_copper_pours(_spec(LEFT, {**RIGHT, "x_mm": 10}))

    regions, keepouts = design_copper_pours(_spec(BARRIER, LEFT, RIGHT))
    assert [row["id"] for row in regions] == ["logic_gnd", "iso_gnd"] and [k["id"] for k in keepouts] == ["barrier"]
    assert design_copper_pours(_spec()) == ([], [])


def test_command_refuses_conflicting_regions_before_reading_any_board(tmp_path):
    regions = copper_pours([LEFT, {**RIGHT, "x_mm": 10}])

    result = add_copper_pours(tmp_path / "missing.kicad_pcb", tmp_path / "out.kicad_pcb", FILL, regions)

    assert result["status"] == "error" and "overlap on a shared layer" in result["message"]


def test_validation_reports_unknown_nets_and_conflicts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    report = dispatcher.validate_design(
        _spec(BARRIER, {**LEFT, "width_mm": 19}, {**RIGHT, "net": "GND_FIELD"}),
        check_determinism=False, use_kicad=False, check_native_export=False,
    ).to_dict()

    found = {(row["code"], row["level"], row["subject"]) for row in report["categories"]["electrical"]
             if row["code"].startswith("copper-pour-")}
    assert found == {("copper-pour-unknown-net", "error", "iso_gnd"),
                     ("copper-pour-conflict", "error", "pcb_constraints")}


# --------------------------------------------------------------------------
# The plan and the command
# --------------------------------------------------------------------------


def test_fill_settings_for_regions_carry_no_net_or_layers_and_the_whole_board_plan_is_unchanged():
    whole = {**FILL, "net": "GND", "layers": ["F.Cu", "B.Cu"]}

    assert _validate_regional_plan(FILL) == FILL
    with pytest.raises(ValueError, match="each region names its own net and layers"):
        _validate_regional_plan(whole)
    assert _validate_plan(whole) == whole
    with pytest.raises(ValueError, match="Ground-plane plan must contain only"):
        _validate_plan(FILL)


def _run_plane_command(monkeypatch, tmp_path, plan: dict, *extra: str) -> tuple[list, dict]:
    calls: list = []
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    def whole_board(board, output, loaded, **kwargs):
        calls.append(("whole_board", loaded, kwargs))
        return {"status": "ok"}

    def regional(board, output, loaded, regions, **kwargs):
        calls.append(("regions", loaded, [row["id"] for row in regions], kwargs))
        return {"status": "ok"}

    monkeypatch.setattr("circuit_weaver.pcb_ground_plane.add_ground_plane", whole_board)
    monkeypatch.setattr("circuit_weaver.pcb_ground_plane.add_copper_pours", regional)
    monkeypatch.setattr(sys, "argv", ["circuit-weaver", "plane-pcb", "in.kicad_pcb", "-o", "out.kicad_pcb",
                                      "--plan", str(plan_path), *extra])
    with pytest.raises(SystemExit) as stop:
        dispatcher.main()
    return calls, {"exit": stop.value.code}


def test_without_regions_the_command_is_the_whole_board_single_net_command(tmp_path, monkeypatch, capsys):
    whole = {**FILL, "net": "GND", "layers": ["F.Cu", "B.Cu"]}
    design = tmp_path / "design.json"
    design.write_text(json.dumps(_spec(BARRIER)), encoding="utf-8")

    plain, _ = _run_plane_command(monkeypatch, tmp_path, whole)
    with_design, _ = _run_plane_command(monkeypatch, tmp_path, whole, "--design", str(design))

    expected = ("whole_board", whole, {"overwrite": False, "kicad_python_path": None})
    assert plain == [expected] and with_design == [expected]


def test_with_authored_regions_the_command_pours_them_and_passes_the_keepouts(tmp_path, monkeypatch, capsys):
    design = tmp_path / "design.json"
    design.write_text(json.dumps(_spec(BARRIER, LEFT, RIGHT)), encoding="utf-8")

    calls, status = _run_plane_command(monkeypatch, tmp_path, FILL, "--design", str(design), "--pre-route")

    ((mode, plan, ids, kwargs),) = calls
    assert (mode, plan, ids, status["exit"]) == ("regions", FILL, ["logic_gnd", "iso_gnd"], 0)
    assert [row["id"] for row in kwargs["keepouts"]] == ["barrier"] and kwargs["pre_route"] is True

    # A conflicting design never reaches the board.
    design.write_text(json.dumps(_spec(BARRIER, {**LEFT, "width_mm": 19})), encoding="utf-8")
    refused, status = _run_plane_command(monkeypatch, tmp_path, FILL, "--design", str(design))
    assert refused == [] and status["exit"] == 1
    assert "reaches into keep-out 'barrier'" in capsys.readouterr().out


# --------------------------------------------------------------------------
# Real KiCad
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def native():
    python = find_kicad_python()
    roots = [Path(os.getenv("KICAD_FOOTPRINT_DIR", "/usr/share/kicad/footprints"))]
    roots += [Path(f"C:/Program Files/KiCad/{v}/share/kicad/footprints") for v in ("10.0", "9.0", "8.0")]
    root = next((p for p in roots if (p / "Resistor_SMD.pretty").is_dir()), None)
    if not python or not root or _kicad_cli_path() is None:
        reason = "Regional pour tests require KiCad pcbnew, kicad-cli and the standard footprints"
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    return python, root


def _board(tmp_path: Path, native, *, routed: bool) -> Path:
    """Two sections of two resistors each, either side of x = 20 mm, with the barrier written."""
    python, root = native
    parts = [
        {"ref": "R1", "footprint": RESISTOR, "nets": ["SIG_A", "GND"], "at": [4, 10]},
        {"ref": "R2", "footprint": RESISTOR, "nets": ["SIG_A", "GND"], "at": [14, 20]},
        {"ref": "R3", "footprint": RESISTOR, "nets": ["SIG_B", "GND_ISO"], "at": [26, 10]},
        {"ref": "R4", "footprint": RESISTOR, "nets": ["SIG_B", "GND_ISO"], "at": [36, 20]},
    ]
    tracks = [
        {"net": "SIG_A", "from": [3.175, 10], "to": [13.175, 20]},
        {"net": "GND", "from": [4.825, 10], "to": [14.825, 20]},
        {"net": "SIG_B", "from": [25.175, 10], "to": [35.175, 20]},
        {"net": "GND_ISO", "from": [26.825, 10], "to": [36.825, 20]},
    ] if routed else []
    layout = tmp_path / "layout.json"
    layout.write_text(json.dumps({"size": [40, 30], "parts": parts, "tracks": tracks}), encoding="utf-8")
    plain = tmp_path / "plain.kicad_pcb"
    fixture = Path(__file__).parent / "fixtures" / "make_layout_pcb.py"
    subprocess.run([python, str(fixture), str(root), str(plain), str(layout)], check=True, capture_output=True,
                   timeout=120)
    board = tmp_path / "board.kicad_pcb"
    written = run_kicad("add_rule_areas", board=str(plain), output=str(board), python_path=python,
                        areas=copper_keepouts([BARRIER]))
    assert written["status"] == "ok", written
    return board


@pytest.mark.skip_category("optional-tool")
@pytest.mark.parametrize("routed", [True, False])
def test_each_section_gets_its_own_pour_in_one_run_and_the_barrier_stays_free(tmp_path, native, routed):
    board = _board(tmp_path, native, routed=routed)
    regions, keepouts = design_copper_pours(_spec(BARRIER, LEFT, RIGHT))
    original = board.read_bytes()

    result = add_copper_pours(board, tmp_path / "poured.kicad_pcb", FILL, regions, keepouts=keepouts,
                              pre_route=not routed, kicad_python_path=native[0])

    assert result["status"] == "ok", result
    assert board.read_bytes() == original
    report = result["copper_pours"]
    assert report["saved_fill_geometry_verified"] is True and report["keepout_areas_preserved"] is True
    assert report["tracks_preserved"] is True and report["nets"] == ["GND", "GND_ISO"]
    logic, isolated = report["regions"]
    assert (logic["id"], logic["net"], [row["layer_name"] for row in logic["zone_stats"]]) == (
        "logic_gnd", "GND", ["F.Cu"])
    assert (isolated["id"], isolated["net"], [row["layer_name"] for row in isolated["zone_stats"]]) == (
        "iso_gnd", "GND_ISO", ["F.Cu"])
    for region, limit in ((logic, 18 * 30), (isolated, 18 * 30)):
        for row in region["zone_stats"]:
            assert 0 < row["area_mm2"] < limit and row["island_count"] == 0 and row["net"] == region["net"]
    assert report["unconnected_pads_by_net"] == {"GND": [], "GND_ISO": []}
    assert result["routing_complete"] is routed
    assert result["drc"]["status"] == "ok" and (result["drc"]["passed"] is True or not routed)

    # On the saved board: two filled zones, one barrier, and no fill inside it.
    poured = (tmp_path / "poured.kicad_pcb").read_text(encoding="utf-8")
    assert poured.count('(name "cw-pour:logic_gnd")') == 1 and poured.count('(name "cw-pour:iso_gnd")') == 1
    after = run_kicad("inspect", board=str(tmp_path / "poured.kicad_pcb"), python_path=native[0])
    assert after["zone_count"] == 3 and after["rule_area_count"] == 1
    assert [row["name"] for row in after["rule_areas"]] == ["cw-keepout:barrier"]
    xs = [float(x) for x in _filled_polygon_x(poured)]
    assert xs and not [x for x in xs if 118.0 < x < 122.0], "copper was poured inside the barrier"
    assert min(xs) < 118.0 and max(xs) > 122.0


def _filled_polygon_x(board_text: str) -> list[str]:
    """X coordinates of every filled-polygon vertex in a saved board."""
    xs: list[str] = []
    for block in re.findall(r"\(filled_polygon.*?\n\t\t\)", board_text, flags=re.S):
        xs += re.findall(r"\(xy (-?[0-9.]+) -?[0-9.]+\)", block)
    return xs


def _fill_extent_x(board: Path) -> dict[str, tuple[float, float]]:
    """Board-relative x extent of the filled copper of each named zone."""
    extents = {}
    for zone in re.findall(r"\(zone.*?\n\t\)", board.read_text(encoding="utf-8"), flags=re.S):
        xs = [float(x) - 100 for x in _filled_polygon_x(zone)]
        if xs:
            extents[re.search(r'\(name "([^"]+)"', zone).group(1)] = (round(min(xs), 2), round(max(xs), 2))
    return extents


@pytest.mark.skip_category("optional-tool")
def test_pours_keep_the_isolation_distance_of_the_rules_that_travel_with_the_board(tmp_path, native):
    board = _board(tmp_path, native, routed=True)
    regions, keepouts = design_copper_pours(_spec(BARRIER, LEFT, RIGHT))
    # The two regions end 4 mm apart, either side of the barrier.
    rule = (
        '(version 1)\n(rule "PCBC-ISOLATION-000000000000"\n'
        "  (condition \"(A.NetName == 'GND' || A.NetName == 'SIG_A') && "
        "(B.NetName == 'GND_ISO' || B.NetName == 'SIG_B')\")\n"
        "  (constraint clearance (min {gap}mm))\n)\n"
    )

    def pour(gap: int) -> dict:
        board.with_suffix(".kicad_dru").write_text(rule.format(gap=gap), encoding="utf-8")
        result = add_copper_pours(board, tmp_path / f"gap{gap}.kicad_pcb", FILL, regions, keepouts=keepouts,
                                  kicad_python_path=native[0])
        # Published only after KiCad DRC passed with this rules file beside the board.
        assert result["status"] == "ok" and result["drc"]["passed"] is True, result
        assert (tmp_path / f"gap{gap}.kicad_dru").read_text(encoding="utf-8") == rule.format(gap=gap)
        return _fill_extent_x(tmp_path / f"gap{gap}.kicad_pcb")

    within, wider = pour(3), pour(5)

    # A distance the regions already keep leaves both pours at their authored edges.
    assert within["cw-pour:logic_gnd"][1] == 18.0 and within["cw-pour:iso_gnd"][0] == 22.0
    # A larger one is honoured by the fill itself: the copper ends at least 5 mm apart.
    assert wider["cw-pour:iso_gnd"][0] - wider["cw-pour:logic_gnd"][1] >= 5.0


@pytest.mark.skip_category("optional-tool")
def test_the_board_itself_refuses_a_region_in_a_keepout_and_overlapping_nets(tmp_path, native):
    board = _board(tmp_path, native, routed=False)
    into_barrier = copper_pours([{**LEFT, "width_mm": 19}])
    overlapping = copper_pours([{**LEFT, "width_mm": 10}, {**RIGHT, "x_mm": 5, "width_mm": 10}])
    outside = copper_pours([{**RIGHT, "width_mm": 30}])
    unknown_net = copper_pours([{**LEFT, "net": "GND_FIELD"}])

    def native_only(regions):
        # Straight to the board, as if the design-level check had been skipped.
        return run_kicad("add_copper_pours", board=str(board), output=str(tmp_path / "refused.kicad_pcb"),
                         plan=FILL, regions=regions, pre_route=True, python_path=native[0])

    for regions, expected in (
        (into_barrier, "reaches into the copper keep-out cw-keepout:barrier"),
        (overlapping, "overlap on a shared layer"),
        (outside, "inside the board outline"),
        (unknown_net, "board has no assigned 'GND_FIELD' net"),
    ):
        refused = native_only(regions)
        assert refused["status"] == "error" and expected in refused["message"], refused
    assert not (tmp_path / "refused.kicad_pcb").exists()


@pytest.mark.skip_category("optional-tool")
def test_a_region_with_nothing_of_its_net_inside_is_refused_not_left_floating(tmp_path, native):
    board = _board(tmp_path, native, routed=False)
    # GND_ISO has no pad on the left side: the pour would be a floating island.
    wrong_side = copper_pours([{**LEFT, "net": "GND_ISO"}])

    result = add_copper_pours(board, tmp_path / "poured.kicad_pcb", FILL, wrong_side, pre_route=True,
                              kicad_python_path=native[0])

    assert result["status"] == "error"
    assert "zone on F.Cu has no native copper connection" in result["message"]
    assert not (tmp_path / "poured.kicad_pcb").exists()

    # The same holds per layer: these parts have no copper on the back.
    back_too = copper_pours([{**LEFT, "layers": ["F.Cu", "B.Cu"]}])
    result = add_copper_pours(board, tmp_path / "poured.kicad_pcb", FILL, back_too, pre_route=True,
                              kicad_python_path=native[0])
    assert result["status"] == "error"
    assert "GND zone on B.Cu has no native copper connection" in result["message"]
    assert not (tmp_path / "poured.kicad_pcb").exists()
