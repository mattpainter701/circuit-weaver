"""The workflow must enforce authored isolation on a board with isolated sections.

``validate, generate, build, place, route`` used to finish with a clean DRC on
such a board while nothing kept the copper of the two sections apart. With an
authored barrier keep-out and an isolation record the routed board carries the
barrier, the rules file travels with every stage, and a layout that breaks the
declared distance stops the workflow. A design without these records must get
the board it always got.

The fixture is a minimal isolated link built from generic parts: a header and
a receiver per side and an isolator across the barrier, all at authored
positions. Real KiCad and Freerouting, no mocks.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from circuit_weaver import project_workflow as workflow
from circuit_weaver import schematic_pcb
from circuit_weaver.autoroute import _find_freerouting_command
from circuit_weaver.dispatcher import _load_spec_file, spec_to_yaml_text, validate_design
from circuit_weaver.drc_runner import _kicad_cli_path
from circuit_weaver.kicad_bridge import find_kicad_python, run_kicad

ISOLATOR = "CWTEST_ISO_LINK_ISOLATOR_8"
RECEIVER = "CWTEST_ISO_LINK_RECEIVER_8"
HEADER = "CWTEST_ISO_LINK_HEADER_4"
SOIC = "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"


def _pin(number: int, name: str, etype: str, side: str) -> dict:
    return {"number": str(number), "name": name, "electrical_type": etype, "side": side}


PARTS = [
    {"mpn": ISOLATOR, "ref_prefix": "U", "value": "Isolator", "category": "interface", "footprint": SOIC,
     "pins": [_pin(1, "VDD1", "power_in", "L"), _pin(2, "OUT", "output", "L"), _pin(3, "NC1", "no_connect", "L"),
              _pin(4, "GND1", "power_in", "L"), _pin(5, "GND2", "power_in", "R"), _pin(6, "NC2", "no_connect", "R"),
              _pin(7, "IN", "input", "R"), _pin(8, "VDD2", "power_in", "R")]},
    {"mpn": RECEIVER, "ref_prefix": "U", "value": "Receiver", "category": "interface", "footprint": SOIC,
     "pins": [_pin(1, "OUT", "output", "R"), _pin(2, "EN", "input", "L"), _pin(3, "NC1", "no_connect", "L"),
              _pin(4, "NC2", "no_connect", "L"), _pin(5, "GND", "power_in", "L"), _pin(6, "INP", "input", "L"),
              _pin(7, "INN", "input", "L"), _pin(8, "VDD", "power_in", "R")]},
    {"mpn": HEADER, "ref_prefix": "J", "value": "Header", "category": "connector",
     "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
     "pins": [_pin(i, f"P{i}", "passive", "L") for i in range(1, 5)]},
]

# Every part is placed on purpose: logic side left, isolated side right, the
# isolator centred on x = 25 mm so its two pad rows sit 3 mm apart across it.
PLACEMENT = [
    {"kind": "placement", "target": "board", "board_width_mm": 50, "board_height_mm": 30},
    {"kind": "placement", "target": "J1", "x": 6, "y": 11, "rotation": 0},
    {"kind": "placement", "target": "U2", "x": 25, "y": 15, "rotation": 0},
    {"kind": "placement", "target": "U1", "x": 36, "y": 15, "rotation": 0},
    {"kind": "placement", "target": "J2", "x": 45, "y": 11, "rotation": 0},
]
BARRIER = {"kind": "keepout", "id": "barrier", "x_mm": 23.75, "y_mm": 0, "width_mm": 2.5, "height_mm": 30,
           "excludes": ["tracks", "vias", "copper_pour"], "reason": "Barrier between the logic and isolated sides"}
ISOLATION = {"kind": "isolation", "domains": ["GND", "GND_ISO"], "clearance_mm": 2.5, "creepage_mm": 2.5,
             "reason": "Authored test distance across the barrier"}


def _spec(*constraints: dict) -> dict:
    return {
        "project": "CW_Test_Isolated_Link",
        "auto_repair": False,
        "decoupling": False,
        "components_db": "parts/components.json",
        "interface": [
            {"ic": RECEIVER, "ref": "U1",
             "pin_nets_extra": {"1": "RX_ISO", "2": "GND_ISO", "6": "LINE_P", "7": "LINE_N"},
             "power_pins_extra": {"8": "VDD_3P3_ISO", "5": "GND_ISO"}, "no_connects": ["3", "4"]},
            {"ic": ISOLATOR, "ref": "U2", "pin_nets_extra": {"7": "RX_ISO", "2": "RX_OUT"},
             "power_pins_extra": {"1": "VDD_3P3", "4": "GND", "8": "VDD_3P3_ISO", "5": "GND_ISO"},
             "no_connects": ["3", "6"]},
        ],
        "connectors": [
            {"ic": HEADER, "ref": "J1", "pin_nets_extra": {"1": "RX_OUT", "2": "VDD_3P3", "3": "GND", "4": "GND"}},
            {"ic": HEADER, "ref": "J2",
             "pin_nets_extra": {"1": "LINE_P", "2": "LINE_N", "3": "VDD_3P3_ISO", "4": "GND_ISO"}},
        ],
        "pcb_constraints": [*PLACEMENT, *constraints],
    }


@pytest.fixture(scope="module")
def native_tools():
    python = find_kicad_python()
    if not python or _kicad_cli_path() is None or not _find_freerouting_command():
        reason = "The isolated-board workflow requires KiCad (pcbnew, kicad-cli) and Freerouting"
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    return python


def _project(root: Path, *constraints: dict) -> Path:
    (root / "parts").mkdir(parents=True)
    (root / "parts" / "components.json").write_text(json.dumps(PARTS), encoding="utf-8")
    (root / "design.yaml").write_text(spec_to_yaml_text(_spec(*constraints)), encoding="utf-8")
    return root


def _run(root: Path, stages: list[str]) -> dict:
    return workflow.run_workflow(root, stages=stages, options={"route_max_passes": 20, "route_timeout": 120})


def _stage(root: Path, stage: str) -> dict:
    state = json.loads((root / ".circuit-weaver" / "project.json").read_text(encoding="utf-8"))
    return state["workflow"]["runner"]["stages"][stage]["result"]


def _stage_error(root: Path) -> str:
    state = json.loads((root / ".circuit-weaver" / "project.json").read_text(encoding="utf-8"))
    return json.dumps(state["workflow"]["runner"], default=str)


def _electrical(root: Path, monkeypatch) -> list[dict]:
    monkeypatch.chdir(root)
    report = validate_design(
        _load_spec_file(root / "design.yaml"), check_determinism=False, use_kicad=False, check_native_export=False,
    ).to_dict()
    return [row for row in report["categories"]["electrical"] if row["code"].startswith("isolation-")]


def test_validation_reports_an_accepted_record_with_its_authored_distances(tmp_path, monkeypatch):
    (declared,) = _electrical(_project(tmp_path / "ok", ISOLATION), monkeypatch)

    assert (declared["code"], declared["level"], declared["subject"]) == ("isolation-declared", "info", "GND / GND_ISO")
    assert "clearance 2.5 mm, creepage 2.5 mm" in declared["message"]
    assert "authored" in declared["message"] and "no default distance" in declared["message"]
    assert "claims no standard compliance" in declared["message"]
    assert _electrical(_project(tmp_path / "none"), monkeypatch) == []


def test_validation_rejects_records_that_could_not_be_enforced(tmp_path, monkeypatch):
    unknown = _electrical(_project(tmp_path / "unknown", {**ISOLATION, "domains": ["GND", "GND_FIELD"]}), monkeypatch)
    bridged_root = _project(tmp_path / "bridged", ISOLATION)
    spec = _spec(ISOLATION)
    spec["ground_bridges"] = [{"nets": ["GND", "GND_ISO"], "reason": "Net tie"}]
    (bridged_root / "design.yaml").write_text(spec_to_yaml_text(spec), encoding="utf-8")
    bridged = _electrical(bridged_root, monkeypatch)

    assert [(row["code"], row["level"]) for row in unknown] == [("isolation-unknown-domain", "error")]
    assert [(row["code"], row["level"]) for row in bridged] == [("isolation-domains-bridged", "error")]


@pytest.mark.skip_category("optional-tool")
def test_barrier_and_isolation_rules_are_applied_checked_and_reported_through_route(tmp_path, native_tools):
    root = _project(tmp_path / "isolated", BARRIER, ISOLATION)

    result = _run(root, ["validate", "generate", "build", "place", "route"])

    assert result["ok"] is True, result
    build = _stage(root, "build")["validation"]
    # build: the barrier is on the board and the rules are proven to load.
    keepouts = build["copper_keepouts"]
    assert keepouts["status"] == "written" and keepouts["saved_and_reloaded"] is True
    assert [(a["id"], a["layers"], a["excludes"]) for a in keepouts["areas"]] == [
        ("barrier", ["F.Cu", "B.Cu"], ["tracks", "vias", "copper_pour"])]
    rules = build["isolation_rules"]
    assert rules["status"] == "written" and rules["unemitted"] == []
    assert rules["requested_ids"] == rules["emitted_ids"] and len(rules["emitted_ids"]) == 1
    assert rules["kicad_probe"]["status"] == "active"
    assert rules["kicad_probe"]["active"][0]["checked"] == ["clearance", "creepage"]
    assert rules["domains"] == {
        "GND": ["GND", "RX_OUT", "VDD_3P3"],
        "GND_ISO": ["GND_ISO", "LINE_N", "LINE_P", "RX_ISO", "VDD_3P3_ISO"],
    }
    assert rules["nets_without_domain"] == [] and rules["uncovered_domain_pairs"] == []
    assert rules["rules"][0]["distance_source"] == "authored"
    assert "no default distance" in rules["note"] and "no claim of compliance" in rules["note"]
    assert build["authored_rules_drc"]["status"] == "ok"

    # The same rules file travels with the board through every stage.
    rule_files = [root / f"{name}.kicad_dru" for name in ("prototype", "placed", "routed")]
    assert all(path.is_file() for path in rule_files)
    assert len({path.read_bytes() for path in rule_files}) == 1
    assert f'(rule "{rules["emitted_ids"][0]}"' in rule_files[0].read_text(encoding="utf-8")

    # place: areas unchanged, no pad inside, and the warning names the declaration.
    place = _stage(root, "place")
    assert place["placement"]["copper_keepouts"]["status"] == "clear"
    assert place["placement"]["layout_review"]["ground_domains"]["inter_domain_clearance_declared"] is True

    # route: clean DRC under the isolation rules, barrier still present and empty.
    route = _stage(root, "route")
    assert route["drc"]["passed"] is True and route["routing_complete"] is True
    assert route["copper_keepouts"]["status"] == "clear"
    assert [a["name"] for a in route["copper_keepouts"]["areas"]] == ["cw-keepout:barrier"]
    final = run_kicad("inspect", board=str(root / "routed.kicad_pcb"), include_route_geometry=True,
                      python_path=native_tools)
    assert final["track_count"] > 0
    assert [(a["name"], a["x_mm"], a["width_mm"]) for a in final["rule_areas"]] == [("cw-keepout:barrier", 23.75, 2.5)]
    assert final["rule_area_pad_conflicts"] == []
    inside = [t for t in final["tracks"]
              if min(t["start_mm"][0], t["end_mm"][0]) < 26.25 and max(t["start_mm"][0], t["end_mm"][0]) > 23.75]
    assert inside == [] and [v for v in final["vias"] if 23.75 < v["x_mm"] < 26.25] == []
    # No net is routed on both sides of the barrier.
    sides: dict[str, set[str]] = {}
    for track in final["tracks"]:
        sides.setdefault(track["net"], set()).add("left" if track["start_mm"][0] < 25 else "right")
    assert all(len(found) == 1 for found in sides.values())
    assert {net for net, found in sides.items() if found == {"right"}} <= set(rules["domains"]["GND_ISO"])


@pytest.mark.skip_category("optional-tool")
def test_layout_that_breaks_the_declared_distance_stops_at_place_and_says_so(tmp_path, native_tools):
    # The isolator's own pad rows are 3 mm apart; 3.5 mm cannot be met with it.
    root = _project(tmp_path / "too_close", {**ISOLATION, "clearance_mm": 3.5, "creepage_mm": 3.5})

    result = _run(root, ["validate", "generate", "build", "place"])

    assert result["ok"] is False
    assert result["error"]["code"] == "isolation-distance-violated", result
    assert "authored isolation distance" in result["error"]["message"]
    assert "PCBC-ISOLATION-" in result["error"]["message"]
    assert (root / "prototype.kicad_dru").is_file()
    assert not (root / "placed.kicad_pcb").exists()

    # Without the record the same layout is accepted: the record is what enforces it.
    plain = _project(tmp_path / "undeclared")
    assert _run(plain, ["validate", "generate", "build", "place"])["ok"] is True
    assert not (plain / "prototype.kicad_dru").exists()


@pytest.mark.skip_category("optional-tool")
def test_isolation_record_that_cannot_be_enforced_stops_the_build(tmp_path, native_tools):
    root = _project(tmp_path / "unknown", {**ISOLATION, "domains": ["GND", "GND_FIELD"]})

    result = _run(root, ["validate"])

    assert result["ok"] is False and result["error"]["code"] == "validation_failed"
    # The build refuses on its own too, before any board is written.
    schematic_root = _project(tmp_path / "direct")
    assert _run(schematic_root, ["validate", "generate"])["ok"] is True
    built = schematic_pcb.schematic_to_pcb(
        workflow._root_schematic(schematic_root), tmp_path / "direct.kicad_pcb", width_mm=50, height_mm=30,
        project_root=schematic_root, kicad_python_path=native_tools,
        design_spec=_load_spec_file(root / "design.yaml"),
    )
    assert built["status"] == "error" and "isolation-unknown-domain" in built["message"]
    assert not (tmp_path / "direct.kicad_pcb").exists()


def _board_identity(path: Path) -> list[str]:
    """Every line of the board, without what KiCad regenerates on each save.

    KiCad writes fresh UUIDs and orders footprints by them, so two builds of
    one schematic differ in identifiers and block order and in nothing else.
    """
    text = re.sub(r'\(uuid "[0-9a-f-]+"\)', '(uuid "")', path.read_text(encoding="utf-8"))
    return sorted(text.splitlines())


def _placed_parts(path: Path, python: str) -> list[dict]:
    inspected = run_kicad("inspect", board=str(path), python_path=python)
    assert inspected["zone_count"] == 0 and inspected["rule_areas"] == [] and inspected["track_count"] == 0
    return sorted(inspected["footprints"], key=lambda row: row["ref"])


@pytest.mark.skip_category("optional-tool")
def test_design_without_the_new_records_gets_the_board_it_always_got(tmp_path, native_tools, monkeypatch):
    # Old-style records only: an outline, fixed positions, and a parts-only keep-out.
    legacy_keepout = {"kind": "keepout", "target": "mounting", "x": 1, "y": 24, "width": 4, "height": 4}
    root = _project(tmp_path / "legacy", legacy_keepout)
    assert _run(root, ["validate", "generate"])["ok"] is True
    schematic = workflow._root_schematic(root)
    spec = _load_spec_file(root / "design.yaml")
    assert schematic_pcb._authored_board_rules(spec, 50, 30) is None

    def must_not_run(*_args, **_kwargs):
        raise AssertionError("a design without copper keep-outs or isolation records must not enter this path")

    monkeypatch.setattr(schematic_pcb, "_write_authored_board_rules", must_not_run)
    common = {"width_mm": 50, "height_mm": 30, "project_root": root, "kicad_python_path": native_tools}
    before = schematic_pcb.schematic_to_pcb(schematic, tmp_path / "before" / "board.kicad_pcb", **common)
    after = schematic_pcb.schematic_to_pcb(schematic, tmp_path / "after" / "board.kicad_pcb", design_spec=spec,
                                           **common)

    assert before["status"] == after["status"] == "ok", (before, after)
    # Same copper, footprints, nets and outline; same sidecars; same report.
    assert _board_identity(tmp_path / "before" / "board.kicad_pcb") == _board_identity(
        tmp_path / "after" / "board.kicad_pcb")
    assert sorted(p.name for p in (tmp_path / "before").iterdir()) == sorted(
        p.name for p in (tmp_path / "after").iterdir())
    assert not (tmp_path / "after" / "board.kicad_dru").exists()
    assert (tmp_path / "before" / "board.kicad_pro").read_bytes() == (
        tmp_path / "after" / "board.kicad_pro").read_bytes()
    strip = {"board_sha256", "native_timeouts_seconds"}
    assert {k: v for k, v in before["validation"].items() if k not in strip} == {
        k: v for k, v in after["validation"].items() if k not in strip}
    assert "copper_keepouts" not in after["validation"] and "isolation_rules" not in after["validation"]
    assert before["seed_packing"] == after["seed_packing"] and before["counts"] == after["counts"]
    # Each part has the same footprint, position, rotation, pads and nets.
    assert _placed_parts(tmp_path / "before" / "board.kicad_pcb", native_tools) == _placed_parts(
        tmp_path / "after" / "board.kicad_pcb", native_tools)

    # The whole workflow on that design publishes no rules file and no areas.
    monkeypatch.undo()
    assert _run(root, ["build", "place", "route"])["ok"] is True, _stage_error(root)
    assert not list(root.glob("*.kicad_dru"))
    assert "copper_keepouts" not in json.dumps(_stage(root, "build")) + json.dumps(_stage(root, "route"))
    assert "isolation_rules" not in json.dumps(_stage(root, "build"))
    assert '(zone' not in (root / "routed.kicad_pcb").read_text(encoding="utf-8")


@pytest.mark.skip_category("optional-tool")
def test_build_sets_the_requested_default_track_width_and_via_size(tmp_path, native_tools):
    # A board with 0.4 mm pitch parts needs narrower tracks and smaller vias than the 0.2 mm /
    # 0.6 mm defaults to escape the pins; the workflow could set only the clearance.
    root = _project(tmp_path / "netclass")
    assert _run(root, ["validate", "generate"])["ok"] is True
    options = {"clearance_mm": 0.127, "track_width_mm": 0.15, "via_diameter_mm": 0.45, "via_drill_mm": 0.25,
               "hole_clearance_mm": 0.2}
    result = workflow.run_workflow(root, stages=["build"], options=options)
    assert result["ok"] is True, _stage_error(root)
    board = workflow._latest_board(root, "place")
    project = json.loads(board.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
    default = next(c for c in project["net_settings"]["classes"] if c["name"] == "Default")
    assert (default["clearance"], default["track_width"], default["via_diameter"], default["via_drill"]) == (
        0.127, 0.15, 0.45, 0.25)
    # The board minimums admit that netclass; KiCad's built-in minimums are larger, and its DRC
    # rejected every track and via drawn with it.
    rules = project["board"]["design_settings"]["rules"]
    assert (rules["min_track_width"], rules["min_via_diameter"], rules["min_through_hole_diameter"],
            rules["min_hole_clearance"]) == (0.15, 0.45, 0.25, 0.2)


@pytest.mark.parametrize("options", [{"track_width_mm": 0}, {"via_diameter_mm": -1}, {"via_drill_mm": True},
                                     {"track_width_mm": float("nan")}])
def test_netclass_options_must_be_finite_positive(options):
    with pytest.raises(workflow.WorkflowError) as exc:
        workflow._normalize_options(options)
    assert exc.value.code == "invalid_options"


def test_via_drill_must_be_smaller_than_the_via(tmp_path):
    from circuit_weaver.schematic_pcb import schematic_to_pcb

    schematic = tmp_path / "board.kicad_sch"
    schematic.write_text("(kicad_sch)", encoding="utf-8")
    result = schematic_to_pcb(schematic, tmp_path / "out.kicad_pcb", via_diameter_mm=0.4, via_drill_mm=0.4)
    assert result["status"] == "error" and "via_drill_mm" in result["message"]


@pytest.mark.skip_category("optional-tool")
def test_named_net_classes_reach_the_project_and_the_router_input(tmp_path, native_tools):
    # Every track was drawn at the default width, power rails included; a board needs wider
    # tracks on its supply nets. Named classes assign nets by pattern, and KiCad's Specctra
    # export carries their width to the router.
    from circuit_weaver.autoroute import export_dsn

    root = _project(tmp_path / "classes")
    assert _run(root, ["validate", "generate"])["ok"] is True
    options = {"clearance_mm": 0.127, "track_width_mm": 0.15, "via_diameter_mm": 0.45, "via_drill_mm": 0.25,
               "net_classes": [{"name": "Power", "patterns": ["VDD_*"], "track_width_mm": 0.5}]}
    result = workflow.run_workflow(root, stages=["build"], options=options)
    assert result["ok"] is True, _stage_error(root)
    board = workflow._latest_board(root, "place")
    project = json.loads(board.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
    power = next(c for c in project["net_settings"]["classes"] if c["name"] == "Power")
    assert power["track_width"] == 0.5 and power["clearance"] == 0.127
    assert {"netclass": "Power", "pattern": "VDD_*"} in project["net_settings"]["netclass_patterns"]
    dsn = tmp_path / "board.dsn"
    exported = export_dsn(board, dsn)
    assert exported["status"] == "ok", exported
    text = dsn.read_text(encoding="utf-8")
    power_class = re.search(r'\(class "?Power"?(.*?)\(circuit', text, re.S)
    assert power_class is not None, "Specctra export has no Power class"
    assert "VDD_3P3" in power_class.group(1) and "GND" not in power_class.group(1).split()
    assert re.search(r'\(class "?Power"?.*?\(rule\s*\(width 500', text, re.S)


@pytest.mark.parametrize("classes", [
    [{"name": "Default", "patterns": ["X"]}],
    [{"name": "P", "patterns": []}],
    [{"name": "P", "patterns": ["X"], "track_width_mm": 0}],
    [{"name": "P", "patterns": ["X"]}, {"name": "P", "patterns": ["Y"]}],
    [{"name": "P", "patterns": ["X"], "colour": "red"}],
])
def test_named_net_classes_are_checked(classes):
    with pytest.raises(workflow.WorkflowError) as exc:
        workflow._normalize_options({"net_classes": classes})
    assert exc.value.code == "invalid_options"
