"""Placement regions on real boards: place keeps each section in its rectangle, route stays clean.

The fixtures are generic isolated designs: a logic section across the top of
the board and one or more isolated sections below it, each with a regulator,
four passives and a header, joined to the logic section by an isolator-type
part that spans both grounds. The isolators are fixed across a barrier strip;
every other part is placed automatically into its region. Real KiCad and
Freerouting, no mocks.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from circuit_weaver import project_workflow as workflow
from circuit_weaver.autoroute import _find_freerouting_command
from circuit_weaver.dispatcher import spec_to_yaml_text
from circuit_weaver.drc_runner import _kicad_cli_path
from circuit_weaver.kicad_bridge import find_kicad_python, run_kicad
from circuit_weaver.pcb_layout import _rotated_offset
from circuit_weaver.placement_optimizer import _rotated_dimensions

ISOLATOR = "CWTEST_REGION_FLOW_ISOLATOR_8"
REGULATOR = "CWTEST_REGION_FLOW_LDO_5"
HEADER_4 = "CWTEST_REGION_FLOW_HEADER_4"
HEADER_6 = "CWTEST_REGION_FLOW_HEADER_6"
SOIC = "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
SECTIONS = "ABCD"


def _pin(number: int, name: str, etype: str, side: str) -> dict:
    return {"number": str(number), "name": name, "electrical_type": etype, "side": side}


PARTS = [
    {"mpn": ISOLATOR, "ref_prefix": "U", "value": "Isolator", "category": "interface", "footprint": SOIC,
     "pins": [_pin(1, "VDD1", "power_in", "L"), _pin(2, "OUT", "output", "L"), _pin(3, "NC1", "no_connect", "L"),
              _pin(4, "GND1", "power_in", "L"), _pin(5, "GND2", "power_in", "R"), _pin(6, "NC2", "no_connect", "R"),
              _pin(7, "IN", "input", "R"), _pin(8, "VDD2", "power_in", "R")]},
    {"mpn": REGULATOR, "ref_prefix": "U", "value": "LDO", "category": "power",
     "footprint": "Package_TO_SOT_SMD:SOT-23-5",
     "pins": [_pin(1, "VIN", "power_in", "L"), _pin(2, "GND", "power_in", "L"), _pin(3, "EN", "input", "L"),
              _pin(4, "NC", "no_connect", "R"), _pin(5, "VOUT", "power_out", "R")]},
    {"mpn": HEADER_4, "ref_prefix": "J", "value": "Header4", "category": "connector",
     "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
     "pins": [_pin(i, f"P{i}", "passive", "L") for i in range(1, 5)]},
    {"mpn": HEADER_6, "ref_prefix": "J", "value": "Header6", "category": "connector",
     "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x06_P2.54mm_Vertical",
     "pins": [_pin(i, f"P{i}", "passive", "L") for i in range(1, 7)]},
]

STRIP_MM = 2.5
BARRIER_Y = 20.0  # centre of the strip between the logic section and the isolated sections
R0603 = "Resistor_SMD:R_0603_1608Metric"
C0603 = "Capacitor_SMD:C_0603_1608Metric"


def _layout(sections: int, width: float, height: float) -> dict:
    """Regions, barrier strips and fixed isolators for ``sections`` isolated sections."""
    top, bottom = BARRIER_Y - STRIP_MM / 2, BARRIER_Y + STRIP_MM / 2
    iso_width = (width - (sections - 1) * STRIP_MM) / sections
    regions = [{"kind": "placement_region", "id": "logic", "x_mm": 0, "y_mm": 0, "width_mm": width,
                "height_mm": top, "domain": "GND", "reason": "Logic section above the barrier"}]
    strips = [{"kind": "keepout", "id": "barrier_logic", "x_mm": 0, "y_mm": top, "width_mm": width,
               "height_mm": STRIP_MM, "excludes": ["tracks", "vias", "copper_pour"],
               "reason": "Barrier between the logic section and the isolated sections"}]
    fixed = []
    for index, name in enumerate(SECTIONS[:sections]):
        left = index * (iso_width + STRIP_MM)
        regions.append({"kind": "placement_region", "id": f"iso_{name.lower()}", "x_mm": round(left, 4),
                        "y_mm": bottom, "width_mm": round(iso_width, 4), "height_mm": height - bottom,
                        "domain": f"GND_ISO_{name}", "reason": f"Isolated section {name}"})
        if index:
            strips.append({"kind": "keepout", "id": f"barrier_{name.lower()}", "x_mm": round(left - STRIP_MM, 4),
                           "y_mm": bottom, "width_mm": STRIP_MM, "height_mm": height - bottom,
                           "excludes": ["tracks", "vias", "copper_pour"],
                           "reason": f"Barrier between isolated sections {SECTIONS[index - 1]} and {name}"})
        # Rotation 270 puts the logic-side pins (1-4) above the strip.
        fixed.append({"kind": "placement", "target": f"U{index + 1}", "x": round(left + iso_width / 2, 4),
                      "y": BARRIER_Y, "rotation": 270})
    return {"regions": regions, "strips": strips, "fixed": fixed}


def _spec(sections: int, width: float, height: float, *, regions: bool = True, barrier: bool = True) -> dict:
    layout = _layout(sections, width, height)
    interface, power, connectors, passives = [], [], [], []
    rx_nets = []
    for index, name in enumerate(SECTIONS[:sections]):
        n = index + 1
        ground, vin, v3, line, sig, rx = (f"GND_ISO_{name}", f"VIN_ISO_{name}", f"VDD_ISO_{name}", f"LINE_{name}",
                                          f"SIG_ISO_{name}", f"RX_{name}")
        rx_nets.append(rx)
        interface.append({"ic": ISOLATOR, "ref": f"U{n}", "pin_nets_extra": {"2": rx, "7": sig},
                          "power_pins_extra": {"1": "VDD_3V3", "4": "GND", "8": v3, "5": ground},
                          "no_connects": ["3", "6"]})
        power.append({"ic": REGULATOR, "ref": f"U{10 + n}", "pin_nets_extra": {"3": vin},
                      "power_pins_extra": {"1": vin, "2": ground, "5": v3}, "no_connects": ["4"]})
        connectors.append({"ic": HEADER_4, "ref": f"J{n + 1}",
                           "pin_nets_extra": {"1": line, "2": vin, "3": ground, "4": ground}})
        passives.extend([
            {"ref": f"C{10 * n + 1}", "value": "1uF", "footprint": C0603, "pin_nets_extra": {"1": vin, "2": ground}},
            {"ref": f"C{10 * n + 2}", "value": "1uF", "footprint": C0603, "pin_nets_extra": {"1": v3, "2": ground}},
            {"ref": f"R{10 * n + 1}", "value": "100", "footprint": R0603, "pin_nets_extra": {"1": line, "2": sig}},
            {"ref": f"R{10 * n + 2}", "value": "10k", "footprint": R0603, "pin_nets_extra": {"1": sig, "2": v3}},
            {"ref": f"R{n}", "value": "10k", "footprint": R0603, "pin_nets_extra": {"1": rx, "2": "VDD_3V3"}},
        ])
    if sections == 1:
        connectors.append({"ic": HEADER_4, "ref": "J1",
                           "pin_nets_extra": {"1": rx_nets[0], "2": "VDD_3V3", "3": "GND", "4": "GND"}})
    else:
        pins = {str(i + 1): net for i, net in enumerate(rx_nets)}
        pins.update({str(len(rx_nets) + 1): "VDD_3V3", str(len(rx_nets) + 2): "GND"})
        connectors.append({"ic": HEADER_6, "ref": "J1", "pin_nets_extra": pins})
    passives.append({"ref": "C1", "value": "1uF", "footprint": C0603, "pin_nets_extra": {"1": "VDD_3V3", "2": "GND"}})
    constraints = [{"kind": "placement", "target": "board", "board_width_mm": width, "board_height_mm": height},
                   *layout["fixed"]]
    if regions:
        constraints.extend(layout["regions"])
    if barrier:
        constraints.extend(layout["strips"])
        constraints.append({"kind": "isolation", "clearance_mm": 2.5, "creepage_mm": 2.5,
                            "reason": "Authored test distance across every barrier"})
    return {
        "project": f"CW_Test_Region_Flow_{sections}",
        "auto_repair": False,
        "decoupling": False,
        "components_db": "parts/components.json",
        "interface": interface,
        "power": power,
        "connectors": connectors,
        "passives": passives,
        "pcb_constraints": constraints,
    }


@pytest.fixture(scope="module")
def native_tools():
    python = find_kicad_python()
    if not python or _kicad_cli_path() is None or not _find_freerouting_command():
        reason = "The placement-region workflow requires KiCad (pcbnew, kicad-cli) and Freerouting"
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    return python


def _project(root: Path, spec: dict) -> Path:
    (root / "parts").mkdir(parents=True)
    (root / "parts" / "components.json").write_text(json.dumps(PARTS), encoding="utf-8")
    (root / "design.yaml").write_text(spec_to_yaml_text(spec), encoding="utf-8")
    return root


def _run(root: Path, stages: list[str]) -> dict:
    return workflow.run_workflow(root, stages=stages, options={"route_max_passes": 20, "route_timeout": 300,
                                                               "iterations": 2000})


def _stage(root: Path, stage: str) -> dict:
    state = json.loads((root / ".circuit-weaver" / "project.json").read_text(encoding="utf-8"))
    return state["workflow"]["runner"]["stages"][stage]["result"]


def _runner(root: Path) -> str:
    state = json.loads((root / ".circuit-weaver" / "project.json").read_text(encoding="utf-8"))
    return json.dumps(state["workflow"]["runner"], default=str)[:6000]


def _courtyards(board: Path, python: str) -> dict[str, tuple[float, float, float, float]]:
    """Board-relative placed courtyard envelope of every footprint, read back from KiCad."""
    inspected = run_kicad("inspect", board=str(board), python_path=python)
    assert inspected["status"] == "ok", inspected
    origin = inspected["bounds"]
    boxes = {}
    for item in inspected["footprints"]:
        dx, dy = _rotated_offset(item["courtyard_center_x"], item["courtyard_center_y"], item["rotation"])
        width, height = _rotated_dimensions(item["courtyard_width"], item["courtyard_height"], item["rotation"])
        cx, cy = item["x"] + dx - origin["x"], item["y"] + dy - origin["y"]
        boxes[item["ref"]] = (cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)
    return boxes


def _assert_parts_inside_regions(boxes, report, tolerance=0.01):
    assert report["status"] == "satisfied", report
    assert report["parts_outside_region"] == []
    confined = 0
    for region in report["regions"]:
        left, top = region["x_mm"], region["y_mm"]
        right, bottom = left + region["width_mm"], top + region["height_mm"]
        assert region["members"], region
        for ref in region["members"]:
            box = boxes[ref]
            assert (box[0] >= left - tolerance and box[1] >= top - tolerance and box[2] <= right + tolerance
                    and box[3] <= bottom + tolerance), (ref, region["id"], box)
            confined += 1
    return confined


def _assert_connectors_at_region_edges(boxes, report, width, height, margin=1.0, slack=1.0):
    rows = [row for row in report["connector_edges"] if row["status"] == "preferred"]
    assert rows
    for row in rows:
        box = boxes[row["ref"]]
        distance = {"left": box[0], "right": width - box[2], "top": box[1], "bottom": height - box[3]}
        assert min(distance[edge] for edge in row["edges"]) <= margin + slack, (row, box)


@pytest.mark.skip_category("optional-tool")
def test_place_keeps_every_part_of_a_two_domain_board_inside_its_region(tmp_path, native_tools):
    width, height = 50.0, 40.0
    root = _project(tmp_path / "two", _spec(1, width, height, barrier=False))

    result = _run(root, ["validate", "generate", "build", "place"])

    assert result["ok"] is True, _runner(root)
    readiness = json.loads(next(root.rglob("placement_readiness.json")).read_text(encoding="utf-8"))
    assert [row["id"] for row in readiness["placement_regions"]["regions"]] == ["logic", "iso_a"]
    assert "U11" in readiness["placement_regions"]["regions"][1]["members"]
    assert readiness["placement_regions"]["spanning_parts"] == [
        {"ref": "U1", "domains": ["GND", "GND_ISO_A"], "fixed": True}]

    place = _stage(root, "place")["placement"]
    report = place["placement_regions"]
    boxes = _courtyards(root / "placed.kicad_pcb", native_tools)
    assert _assert_parts_inside_regions(boxes, report) == len(boxes) - 1  # all but the fixed isolator
    assert report["measured"]["overlapping_domain_pairs"] == []
    assert report["measured"]["min_inter_domain_courtyard_distance_mm"] >= STRIP_MM - 0.01
    _assert_connectors_at_region_edges(boxes, report, width, height)
    # Every domain is covered and held, so the place stage drops the domain warning.
    assert "ground_domains" not in place["layout_review"]
    assert place["search"]["scoring"] == {"backend": "python"}


@pytest.mark.skip_category("optional-tool")
def test_five_domain_board_with_barriers_places_routes_and_passes_drc(tmp_path, native_tools):
    width, height = 100.0, 50.0
    root = _project(tmp_path / "five", _spec(4, width, height))

    result = _run(root, ["validate", "generate", "build", "place", "route"])

    assert result["ok"] is True, _runner(root)
    place = _stage(root, "place")["placement"]
    report = place["placement_regions"]
    assert [row["id"] for row in report["regions"]] == ["logic", "iso_a", "iso_b", "iso_c", "iso_d"]
    assert report["uncovered_domains"] == [] and len(report["domains"]) == 5
    assert {row["ref"] for row in report["spanning_parts"]} == {"U1", "U2", "U3", "U4"}
    boxes = _courtyards(root / "placed.kicad_pcb", native_tools)
    assert _assert_parts_inside_regions(boxes, report) == len(boxes) - 4
    assert report["measured"]["overlapping_domain_pairs"] == []
    assert report["measured"]["min_inter_domain_courtyard_distance_mm"] >= STRIP_MM - 0.01
    _assert_connectors_at_region_edges(boxes, report, width, height)
    assert "ground_domains" not in place["layout_review"]

    route = _stage(root, "route")
    assert route["drc"]["passed"] is True and route["routing_complete"] is True, _runner(root)
    assert route["copper_keepouts"]["status"] == "clear"
    routed = run_kicad("inspect", board=str(root / "routed.kicad_pcb"), include_route_geometry=True,
                       python_path=native_tools)
    assert routed["track_count"] > 0 and routed["rule_area_pad_conflicts"] == []
    # The routed board still has every part inside its region.
    _assert_parts_inside_regions(_courtyards(root / "routed.kicad_pcb", native_tools), report)
    # No copper enters a barrier strip.
    origin = routed["bounds"]
    strips = [(a["x_mm"] - origin["x"], a["y_mm"] - origin["y"], a["width_mm"], a["height_mm"])
              for a in routed["rule_areas"]]
    assert len(strips) == 4
    for x, y, w, h in strips:
        for track in routed["tracks"]:
            xs = sorted((track["start_mm"][0] - origin["x"], track["end_mm"][0] - origin["x"]))
            ys = sorted((track["start_mm"][1] - origin["y"], track["end_mm"][1] - origin["y"]))
            assert not (xs[1] > x and xs[0] < x + w and ys[1] > y and ys[0] < y + h), (track, (x, y, w, h))
