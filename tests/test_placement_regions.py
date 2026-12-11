"""Authored placement regions keep each isolated section of a board in its own rectangle.

A ``kind: placement_region`` record names a rectangle and the parts confined to
it, by ground domain or by explicit members. The optimizer keeps the courtyard
of every confined part inside its region through seeding, cost, legalization,
refinement and connector slot swaps; a region that cannot hold its parts is a
blocking finding. Designs without regions must place exactly as before.

Fixtures are generic: sections built from an IC, a few passives and a header,
joined by isolator-type parts wired to two grounds. No real product is modelled.
"""

from __future__ import annotations

import json
import sys
import types

import pytest

from circuit_weaver import placement_optimizer as optimizer
from circuit_weaver.component_db import ComponentDef, PinDef
from circuit_weaver.design_ir import _normalize_pcb_constraints
from circuit_weaver.placement_optimizer import PlacementConfig, optimize_placement
from circuit_weaver.placement_regions import design_region_review, resolve_region_membership
from circuit_weaver.placement_scoring import select_scorer

HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical"
SOIC = "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
R0603 = "Resistor_SMD:R_0603_1608Metric"


def _part(ref: str, nets: dict[str, str], power: dict[str, str] | None = None, *, pins: int = 8,
          category: str = "other", footprint: str | None = None, parent: str = "") -> ComponentDef:
    comp = ComponentDef(
        mpn=f"GENERIC_{ref}", source_ref=ref, ref_prefix=ref.rstrip("0123456789"), category=category,
        footprint=footprint or (SOIC if pins > 2 else R0603),
        pins=[PinDef(str(i), f"P{i}", "passive", "L") for i in range(1, pins + 1)],
        pin_nets=nets, power_pins=power or {},
    )
    if parent:
        comp.placement_parent_ref = parent
    return comp


def _header(ref: str, nets: list[str]) -> ComponentDef:
    return _part(ref, {str(i + 1): net for i, net in enumerate(nets)}, pins=4, category="connector",
                 footprint=HEADER)


def _section(suffix: str, ground: str, supply: str, link: str) -> list[ComponentDef]:
    """One section: an IC, two passives and a header, all returning to ``ground``."""
    return [
        _part(f"U{suffix}", {"1": link, "2": f"LINE_{suffix}"}, {"8": supply, "4": ground}),
        _part(f"R{suffix}", {"1": link, "2": supply}, pins=2),
        _part(f"C{suffix}", {"1": supply, "2": ground}, pins=2),
        _header(f"J{suffix}", [f"LINE_{suffix}", supply, ground, ground]),
    ]


def _two_domain() -> list[ComponentDef]:
    return [
        *_section("1", "GND", "VDD", "SIG_A"),
        # The isolator spans both grounds.
        _part("U9", {"1": "SIG_A", "2": "SIG_B"}, {"8": "VDD", "4": "GND", "5": "GND_ISO", "6": "VDD_ISO"}),
        *_section("2", "GND_ISO", "VDD_ISO", "SIG_B"),
    ]


BOARD = {"kind": "placement", "target": "board", "board_width_mm": 60, "board_height_mm": 36}
MAIN = {"kind": "placement_region", "id": "main", "x_mm": 0, "y_mm": 0, "width_mm": 26, "height_mm": 36,
        "domain": "GND", "reason": "Logic section"}
ISO = {"kind": "placement_region", "id": "iso", "x_mm": 34, "y_mm": 0, "width_mm": 26, "height_mm": 36,
       "domain": "GND_ISO", "reason": "Isolated section"}
BARRIER_PART = {"kind": "placement", "target": "U9", "x": 30, "y": 18}


def _place(parts, constraints, *, seed=1, iterations=600, **kwargs):
    config = PlacementConfig(iterations=iterations, seed=seed, scoring_backend="python")
    return optimize_placement(parts, config=config, constraints=constraints, **kwargs)


def _boxes(result) -> dict[str, tuple[float, float, float, float]]:
    rows = result["placements"]
    return {ref: (row["x"] - optimizer._rotated_dimensions(row["width_mm"], row["height_mm"], row["rotation"])[0] / 2,
                  row["y"] - optimizer._rotated_dimensions(row["width_mm"], row["height_mm"], row["rotation"])[1] / 2,
                  row["x"] + optimizer._rotated_dimensions(row["width_mm"], row["height_mm"], row["rotation"])[0] / 2,
                  row["y"] + optimizer._rotated_dimensions(row["width_mm"], row["height_mm"], row["rotation"])[1] / 2)
            for ref, row in rows.items()}


def _inside(box, region) -> bool:
    left, top = region["x_mm"], region["y_mm"]
    right, bottom = left + region["width_mm"], top + region["height_mm"]
    tolerance = 1e-6
    return (box[0] >= left - tolerance and box[1] >= top - tolerance
            and box[2] <= right + tolerance and box[3] <= bottom + tolerance)


# --------------------------------------------------------------------------
# Normalization fails closed
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change, message",
    [
        ({"reason": ""}, "must state reason"),
        ({"width_mm": 0}, "positive"),
        ({"height_mm": -4}, "positive"),
        ({"domain": None}, "must name a ground domain"),
        ({"members": "U1"}, "members must be a list"),
        ({"members": ["U1", "U1"]}, "lists a part twice"),
        ({"colour": "red"}, "unknown key"),
        ({"id": "bad id!"}, ".id must be"),
    ],
)
def test_a_malformed_region_is_rejected_at_normalization(change, message):
    record = {**MAIN, **change}
    record = {key: value for key, value in record.items() if value is not None}
    with pytest.raises(ValueError, match=message):
        _normalize_pcb_constraints([BOARD, record])


@pytest.mark.parametrize(
    "second, message",
    [
        ({**ISO, "id": "main"}, "share the id 'main'"),
        ({**ISO, "x_mm": 20}, "overlap"),
        ({**ISO, "domain": "GND"}, "both claim ground domain GND"),
        ({**ISO, "domain": None, "members": ["U1"]}, None),
    ],
)
def test_regions_that_contradict_each_other_are_rejected(second, message):
    first = {**MAIN, "members": ["U1"]}
    second = {key: value for key, value in second.items() if value is not None}
    if message is None:
        message = "U1 is listed in placement regions 'main' and 'iso'"
    with pytest.raises(ValueError, match=message):
        _normalize_pcb_constraints([BOARD, first, second])


def test_a_valid_region_normalizes_to_a_stable_record():
    (_, region) = _normalize_pcb_constraints([BOARD, {**MAIN, "members": ["R1"]}])
    assert region == {"kind": "placement_region", "target": "", "id": "main", "x_mm": 0.0, "y_mm": 0.0,
                      "width_mm": 26.0, "height_mm": 36.0, "reason": "Logic section", "domain": "GND",
                      "members": ["R1"]}
    # Normalizing again changes nothing (canonical specs are re-read).
    assert _normalize_pcb_constraints([BOARD, region])[1] == region


# --------------------------------------------------------------------------
# Validation against the design's parts
# --------------------------------------------------------------------------


def _codes(review) -> list[str]:
    return sorted(row["code"] for row in review["errors"])


def test_validation_rejects_what_cannot_be_enforced():
    parts = _two_domain()
    unknown_domain = design_region_review([BOARD, {**ISO, "domain": "GND_FIELD"}], parts)
    assert _codes(unknown_domain) == ["placement-region-unknown-domain"]
    unknown_member = design_region_review([BOARD, {**ISO, "members": ["U77"]}], parts)
    assert _codes(unknown_member) == ["placement-region-unknown-member"]
    conflict = design_region_review([BOARD, MAIN, {**ISO, "members": ["R1"]}], parts)
    assert _codes(conflict) == ["placement-region-member-conflict"]
    spanning = design_region_review([BOARD, MAIN, {**ISO, "members": ["U9"]}], parts)
    assert _codes(spanning) == ["placement-region-member-spans-domains"]
    outside = design_region_review([BOARD, {**ISO, "x_mm": 40}], parts)
    assert _codes(outside) == ["placement-region-outside-board"]
    no_board = design_region_review([MAIN], parts)
    assert _codes(no_board) == ["placement-region-without-board"]
    fixed_outside = design_region_review([BOARD, MAIN, {"kind": "placement", "target": "U1", "x": 40, "y": 5}],
                                         parts)
    assert _codes(fixed_outside) == ["placement-region-fixed-part-outside"]
    assert design_region_review([BOARD], parts) is None


def test_unassigned_parts_follow_their_owner_or_their_strongest_connection():
    parts = [
        *_two_domain(),
        # R7 has its own ground; R5 and TP1 have no ground evidence at all.
        _part("R7", {"1": "SENSE_P", "2": "GND_ISO"}, pins=2),
        _part("R5", {"1": "SENSE_P", "2": "PROBE"}, pins=2),
        _part("TP1", {"1": "PROBE"}, pins=1),
        _part("C5", {"1": "SENSE_X", "2": "SENSE_Y"}, pins=2, parent="U2"),
        _part("R6", {"1": "FLOAT_1", "2": "FLOAT_2"}, pins=2),
    ]
    membership = resolve_region_membership(_normalize_pcb_constraints([BOARD, MAIN, ISO])[1:], parts,
                                           fixed_refs={"U9"})
    inferred = {row["ref"]: row for row in membership["inferred"]}
    assert inferred["C5"] == {"ref": "C5", "region": "iso", "via": "support_owner", "owner": "U2"}
    assert inferred["R5"]["region"] == "iso" and inferred["R5"]["via"] == "connection"
    assert inferred["R5"]["shared_nets"] == ["SENSE_P"]
    # TP1 joins through R5 once R5 is confined.
    assert inferred["TP1"] == {"ref": "TP1", "region": "iso", "via": "connection", "shared_nets": ["PROBE"]}
    assert membership["unconfined"] == [{"ref": "R6", "reason": "no signal net shared with a confined part"}]
    assert membership["spanning"] == [{"ref": "U9", "domains": ["GND", "GND_ISO"], "fixed": True}]
    assert membership["warnings"] == []
    assert membership["uncovered_domains"] == []


def test_an_unfixed_spanning_part_gets_a_warning():
    regions = _normalize_pcb_constraints([BOARD, MAIN, ISO])[1:]
    membership = resolve_region_membership(regions, _two_domain())
    assert [(row["code"], row["subject"]) for row in membership["warnings"]] == [
        ("placement-region-spanning-part-not-fixed", "U9")]
    assert "fix its position on the barrier" in membership["warnings"][0]["message"]
    result = _place(_two_domain(), [BOARD, MAIN, ISO])
    assert membership["warnings"][0]["message"] in result["constraint_evaluation"]["warnings"]
    assert result["placement_regions"]["spanning_parts"] == [{"ref": "U9", "domains": ["GND", "GND_ISO"],
                                                              "fixed": False}]


# --------------------------------------------------------------------------
# The optimizer keeps every confined part inside its region
# --------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_every_confined_part_is_placed_inside_its_region(seed):
    result = _place(_two_domain(), [BOARD, MAIN, ISO, BARRIER_PART], seed=seed)

    assert result["quality"]["review_required"] is False, result["constraint_evaluation"]
    report = result["placement_regions"]
    assert report["status"] == "satisfied" and report["parts_outside_region"] == []
    members = {row["id"]: row["members"] for row in report["regions"]}
    assert members == {"main": ["C1", "J1", "R1", "U1"], "iso": ["C2", "J2", "R2", "U2"]}
    boxes = _boxes(result)
    for region in (MAIN, ISO):
        for ref in members[region["id"]]:
            assert _inside(boxes[ref], region), (ref, boxes[ref])
            assert result["placements"][ref]["region"] == region["id"]
    assert "region" not in result["placements"]["U9"]
    measured = report["measured"]
    assert measured["overlapping_domain_pairs"] == []
    # The 8 mm gap between the regions is a floor for any two parts of different domains.
    assert measured["min_inter_domain_courtyard_distance_mm"] >= 8.0 - 1e-6
    assert result["search"]["scoring"] == {"backend": "python"}


def test_field_connectors_are_pulled_to_the_board_edge_their_region_reaches():
    result = _place(_two_domain(), [BOARD, MAIN, ISO, BARRIER_PART], iterations=800)
    edges = {row["ref"]: row for row in result["placement_regions"]["connector_edges"]}
    assert edges["J1"]["edges"] == ["left", "top", "bottom"] and edges["J1"]["status"] == "preferred"
    assert edges["J2"]["edges"] == ["right", "top", "bottom"]
    boxes = _boxes(result)
    margin = PlacementConfig().edge_clearance_mm
    for ref, edge_names in (("J1", ("left", "top", "bottom")), ("J2", ("right", "top", "bottom"))):
        box = boxes[ref]
        distances = {"left": box[0] - margin, "right": 60 - margin - box[2], "top": box[1] - margin,
                     "bottom": 36 - margin - box[3]}
        assert min(distances[name] for name in edge_names) <= 0.5, (ref, box)


def test_authored_edge_and_fixed_connectors_keep_their_constraints():
    edge = {"kind": "placement", "target": "J2", "edge": "top", "rotation": 0, "max_distance_mm": 0.5}
    fixed = {"kind": "placement", "target": "J1", "x": 8, "y": 20}
    result = _place(_two_domain(), [BOARD, MAIN, ISO, BARRIER_PART, edge, fixed])
    edges = {row["ref"]: row for row in result["placement_regions"]["connector_edges"]}
    assert edges["J1"]["status"] == edges["J2"]["status"] == "authored_constraint"
    assert (result["placements"]["J1"]["x"], result["placements"]["J1"]["y"]) == (8.0, 20.0)
    assert _boxes(result)["J2"][1] <= PlacementConfig().edge_clearance_mm + 0.5 + 1e-6
    assert result["constraint_evaluation"]["violations"] == []


def test_a_region_that_touches_no_board_edge_gives_its_connector_no_edge_preference():
    inner = {**ISO, "x_mm": 34, "y_mm": 4, "width_mm": 22, "height_mm": 28}
    result = _place(_two_domain(), [BOARD, MAIN, inner, BARRIER_PART])
    row = next(r for r in result["placement_regions"]["connector_edges"] if r["ref"] == "J2")
    assert row["status"] == "region_touches_no_edge" and row["edges"] == []
    assert "touches no board edge" in row["message"]
    assert _inside(_boxes(result)["J2"], inner)


def test_a_region_too_small_for_its_parts_is_a_blocking_finding():
    tiny = {**ISO, "width_mm": 8, "height_mm": 8}
    result = _place(_two_domain(), [BOARD, MAIN, tiny, BARRIER_PART])

    report = result["placement_regions"]
    assert report["status"] == "blocked"
    assert [row["code"] for row in report["blockers"]] == ["placement-region-capacity"]
    assert "Enlarge the region" in report["blockers"][0]["message"]
    assert result["quality"]["review_required"] is True
    assert any(row.get("code") == "placement-region-capacity" for row in result["constraint_evaluation"]["unsupported"])
    # No search is run on regions that cannot be honoured.
    assert "search" not in result


def test_a_part_larger_than_its_region_and_a_fixed_part_outside_it_block():
    narrow = {**ISO, "width_mm": 3}
    result = _place(_two_domain(), [BOARD, MAIN, narrow, BARRIER_PART])
    assert any("does not fit in placement region 'iso'" in row["message"]
               for row in result["placement_regions"]["blockers"])
    fixed = {"kind": "placement", "target": "U1", "x": 25, "y": 18}
    result = _place(_two_domain(), [BOARD, MAIN, ISO, BARRIER_PART, fixed])
    assert [row["code"] for row in result["placement_regions"]["blockers"]] == [
        "placement-region-fixed-part-outside"]
    assert result["quality"]["review_required"] is True


def test_regions_need_a_declared_board_outline():
    result = _place(_two_domain(), [MAIN, ISO])
    assert [row["code"] for row in result["placement_regions"]["blockers"]] == ["placement-region-without-board"]
    assert result["quality"]["review_required"] is True


def test_legalization_and_refinement_never_move_a_confined_part_out():
    parts = _two_domain()
    config, plan = optimizer._build_constraint_plan(
        parts, PlacementConfig(), [BOARD, MAIN, ISO, BARRIER_PART])
    state = optimizer._init_placements(parts, config, {}, {}, plan)
    assert all(optimizer._region_excess(p) == 0 for p in state), "seeding starts inside the region"
    # Pile every iso part onto one spot at the region boundary.
    for placement in state:
        if placement.region_id == "iso":
            placement.x, placement.y = 34.0, 18.0
    legal, _moved = optimizer._legalize_overlaps(optimizer._quantize_state(state), config, plan)
    assert all(optimizer._region_excess(p) <= 1e-9 for p in legal)
    assert optimizer._overlapping_pairs(legal, config.min_component_gap_mm) == []
    refined, _ = optimizer._refine_placement(
        optimizer._quantize_state(legal), config, optimizer._build_connectivity_pairs(parts), plan,
        evaluation_budget=400,
    )
    assert all(optimizer._region_excess(p) <= 0.001 for p in refined)
    # A swap proposal only pairs parts of one region.
    import random

    rng = random.Random(5)
    for _ in range(300):
        proposal = optimizer._perturb(refined, config, rng)
        # Every move, block move and swap proposal stays inside the regions.
        assert all(optimizer._region_excess(p) <= 0.001 for p in proposal)


def _slot_part(ref: str, nets: dict[str, str], offsets: dict[str, tuple[float, float]], x: float, category: str):
    """A part with complete native pad geometry, eligible for connector slot refinement."""
    pads = [{"number": number, "net": nets[number], "shape": 0, "attribute": 0, "size_iu": [1_000_000, 1_000_000],
             "drill_iu": [600_000, 600_000], "drill_shape": 1, "layers": [0, 31], "local_orientation_deg": 0.0,
             "offset_iu": [0, 0], "local_position_iu": [int(dx * 1e6), int(dy * 1e6)], "known_shape": True}
            for number, (dx, dy) in offsets.items()]
    comp = ComponentDef(mpn=ref, source_ref=ref, footprint="Test:Slot", category=category,
                        pins=[PinDef(number, number, "passive", "L") for number in nets], pin_nets=dict(nets))
    comp.placement_pin_offsets = dict(offsets)
    comp.placement_native_pad_geometry = pads
    comp.placement_geometry_status = "board_geometry"
    placement = optimizer.ComponentPlacement(
        ref, x, 20.0, width=2.54, height=5.08, category=category, geometry_status="board_geometry",
        pin_offsets=dict(offsets), pin_nets=dict(nets), native_footprint_id="Test:Slot", native_pad_geometry=pads,
        native_reference_locked=False,
    )
    return comp, placement


def test_connector_slot_refinement_only_swaps_within_one_region():
    def fixture(left_region: str, right_region: str):
        header = {"1": (0.0, -1.27), "2": (0.0, 1.27)}
        c1, j1 = _slot_part("J-left", {"1": "COMMON", "2": "LOAD-B"}, header, 10.0, "connector")
        c2, j2 = _slot_part("J-right", {"1": "COMMON", "2": "LOAD-A"}, header, 20.0, "connector")
        o1, u1 = _slot_part("U-alpha", {"1": "LOAD-A"}, {"1": (0.0, 0.0)}, 10.0, "digital")
        o2, u2 = _slot_part("U-beta", {"1": "LOAD-B"}, {"1": (0.0, 0.0)}, 20.0, "digital")
        j1.region_id, j2.region_id = left_region, right_region
        components = [c1, c2, o1, o2]
        config = PlacementConfig(board_width_mm=40, board_height_mm=40, min_component_gap_mm=0.0)
        return optimizer._refine_interchangeable_connector_slots(
            components, [j1, j2, u1, u2], config, optimizer._build_connectivity_pairs(components),
            optimizer._ConstraintPlan())

    _, same = fixture("", "")
    assert same["accepted"] is True and same["moved_refs"] == ["J-left", "J-right"]
    _, one_region = fixture("west", "west")
    assert one_region["accepted"] is True
    _, two_regions = fixture("west", "east")
    assert two_regions["accepted"] is False and two_regions["moved_refs"] == []
    assert two_regions["groups"] == []


# --------------------------------------------------------------------------
# Native scorer selection
# --------------------------------------------------------------------------


@pytest.fixture
def fake_native(monkeypatch):
    module = types.ModuleType("circuit_weaver_placement")
    module.MODEL_VERSION = 1
    module.PlacementState = object
    monkeypatch.setitem(sys.modules, "circuit_weaver_placement", module)
    return module


def test_regions_use_the_python_scorer_in_auto_mode_and_refuse_rust(fake_native):
    assert select_scorer("auto") is not None, "the wheel is used without regions"
    assert select_scorer("auto", has_regions=True) is None
    assert select_scorer("python", has_regions=True) is None
    with pytest.raises(RuntimeError, match="does not model placement regions"):
        select_scorer("rust", has_regions=True)
    config = PlacementConfig(iterations=20, seed=1, scoring_backend="rust")
    with pytest.raises(RuntimeError, match="does not model placement regions"):
        optimize_placement(_two_domain(), config=config, constraints=[BOARD, MAIN, ISO, BARRIER_PART])
    auto = optimize_placement(_two_domain(), config=PlacementConfig(iterations=20, seed=1, scoring_backend="auto"),
                              constraints=[BOARD, MAIN, ISO, BARRIER_PART])
    assert auto["search"]["scoring"] == {"backend": "python"}


# --------------------------------------------------------------------------
# Designs without regions are untouched
# --------------------------------------------------------------------------


def test_region_code_is_never_entered_without_region_records(monkeypatch):
    def must_not_run(*_args, **_kwargs):
        raise AssertionError("a design without placement_region records must not enter the region path")

    monkeypatch.setattr(optimizer, "_apply_placement_regions", must_not_run)
    monkeypatch.setattr(optimizer, "_region_family_grid_seed_positions", must_not_run)
    monkeypatch.setattr(optimizer, "_cost_regions", must_not_run)
    monkeypatch.setattr(optimizer, "_region_result", must_not_run)
    for parts in (_two_domain(), [*_section("1", "GND", "VDD", "SIG_A"), *_section("2", "GND", "VDD", "SIG_B")]):
        result = _place(parts, [BOARD, BARRIER_PART], iterations=200)
        assert "placement_regions" not in result
        assert all("region" not in row for row in result["placements"].values())
        assert not [row for row in result["constraint_evaluation"]["applied"] if row["kind"] == "placement_region"]


def test_ground_bridges_change_nothing_without_regions():
    plain = _place(_two_domain(), [BOARD, BARRIER_PART], iterations=200)
    bridged = _place(_two_domain(), [BOARD, BARRIER_PART], iterations=200,
                     ground_bridges=[{"nets": ["GND", "GND_ISO"], "reason": "net tie"}])
    assert json.dumps(plain, sort_keys=True) == json.dumps(bridged, sort_keys=True)


# --------------------------------------------------------------------------
# Reports and the ground-domain warning
# --------------------------------------------------------------------------


