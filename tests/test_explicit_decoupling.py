"""Capacitors the designer places count as decoupling; they are not duplicated.

Every fixture is a generic part: an eight-pin IC with its supply pins declared
through ``power_pins`` (in a spec: ``power_pins_extra``) and two-terminal
capacitors wired between a rail and a ground.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from circuit_weaver.assembly_manifest import build_assembly_manifest
from circuit_weaver.component_db import (
    BypassCap,
    ComponentDef,
    PassiveRecommendation,
    PinDef,
    auto_generate_bypass_caps,
    explicit_decoupling_allocation,
)
from circuit_weaver.design_loader import compile_design_ir
from circuit_weaver.dispatcher import _load_spec_file, spec_to_yaml_text, validate_design
from circuit_weaver.validator import run_validation_checks

FP_0402 = "Capacitor_SMD:C_0402_1005Metric"
GENERIC_IC = "CWTEST_LOGIC_8"
HEADER = "CWTEST_HEADER_4"


def _ic(ref: str, rails=("VDD_3P3",), ground: str = "GND", section: str = "", **extra) -> ComponentDef:
    power_pins = {str(index + 1): rail for index, rail in enumerate(rails)}
    power_pins["8"] = ground
    return ComponentDef(
        mpn=GENERIC_IC,
        ref_prefix="U",
        source_ref=ref,
        pins=[PinDef(str(i), f"P{i}", "passive", "L") for i in range(1, 9)],
        power_pins=power_pins,
        functional_section=section,
        **extra,
    )


def _cap(ref: str, rail: str = "VDD_3P3", ground: str = "GND", value: str = "100nF", section: str = "") -> ComponentDef:
    return ComponentDef(
        mpn="C_Small",
        ref_prefix="C",
        source_ref=ref,
        value=value,
        footprint="Capacitor_SMD:C_0603_1608Metric",
        pins=[PinDef("1", "~", "passive", "L"), PinDef("2", "~", "passive", "R")],
        pin_nets={"1": rail, "2": ground},
        functional_section=section,
    )


def _auto_caps(components: list[ComponentDef]) -> dict[str, list[tuple[str, str, str]]]:
    """Run the automatic pass and return each IC's own capacitors."""
    auto_generate_bypass_caps(components)
    return {
        comp.source_ref: [(cap.net, cap.gnd_net, cap.value) for cap in comp.bypass_caps]
        for comp in components
        if comp.ref_prefix == "U"
    }


def _decoupling_status(components: list[ComponentDef]) -> str:
    return next(result.status for result in run_validation_checks(components) if result.code == "decoupling")


# --------------------------------------------------------------------------
# One capacitor in the design stands in for one automatic capacitor
# --------------------------------------------------------------------------


def test_capacitor_placed_in_the_design_is_not_duplicated():
    components = [_ic("U1"), _cap("C1")]

    assert _auto_caps(components) == {"U1": []}
    assert _decoupling_status(components) == "PASS"


def test_without_a_design_capacitor_the_automatic_one_is_unchanged():
    components = [_ic("U1")]

    assert _auto_caps(components) == {"U1": [("VDD_3P3", "GND", "100nF")]}
    assert components[0].bypass_caps[0].footprint == FP_0402


def test_one_capacitor_on_a_shared_rail_covers_one_part_only():
    components = [_ic(f"U{index}") for index in range(1, 6)] + [_cap("C1")]

    caps = _auto_caps(components)

    assert caps["U1"] == []
    assert all(caps[ref] == [("VDD_3P3", "GND", "100nF")] for ref in ("U2", "U3", "U4", "U5"))
    assert _decoupling_status(components) == "PASS"


def test_capacitors_are_matched_in_reference_order_not_list_order():
    # C2 before C10, U2 before U10, whatever order the spec lists them in.
    components = [_ic("U10"), _ic("U2"), _ic("U1"), _cap("C10"), _cap("C2")]

    allocation = explicit_decoupling_allocation(components)

    by_id = {id(comp): comp.source_ref for comp in components}
    assert {(by_id[part], cap.source_ref) for (part, _rail), cap in allocation.items()} == {("U1", "C2"), ("U2", "C10")}
    assert _auto_caps(components) == {"U10": [("VDD_3P3", "GND", "100nF")], "U2": [], "U1": []}


def test_spare_capacitors_add_nothing_and_remove_nothing():
    components = [_ic("U1"), _ic("U2"), _cap("C1"), _cap("C2"), _cap("C3")]

    assert _auto_caps(components) == {"U1": [], "U2": []}
    assert len(explicit_decoupling_allocation(components)) == 2


def test_each_rail_of_a_part_is_matched_separately():
    components = [_ic("U1", rails=("VDD_3P3", "VDD_1P8")), _cap("C1")]

    assert _auto_caps(components) == {"U1": [("VDD_1P8", "GND", "100nF")]}


def test_a_capacitor_on_another_net_or_another_ground_does_not_count():
    other_net = [_ic("U1"), _cap("C1", rail="VDD_3P3_AUX")]
    other_ground = [_ic("U1"), _cap("C1", ground="GND_ISO")]

    assert _auto_caps(other_net) == {"U1": [("VDD_3P3", "GND", "100nF")]}
    assert _auto_caps(other_ground) == {"U1": [("VDD_3P3", "GND", "100nF")]}
    assert not explicit_decoupling_allocation(other_ground)


def test_only_a_capacitance_the_automatic_pass_would_accept_counts():
    # The default policy is 100 nF, accepted from 10 nF to 1 uF. A bulk
    # capacitor on the rail is not a decoupling capacitor for any one part.
    for value, counts in (("10nF", True), ("1uF", True), ("4.7nF", False), ("2.2uF", False), ("10uF", False)):
        components = [_ic("U1"), _cap("C1", value=value)]
        expected = [] if counts else [("VDD_3P3", "GND", "100nF")]
        assert _auto_caps(components) == {"U1": expected}, value


def test_a_capacitor_goes_to_a_part_of_its_own_section_first():
    components = [_ic("U1", section="channel_a"), _ic("U2", section="channel_b"), _cap("C1", section="channel_b")]

    assert _auto_caps(components) == {"U1": [("VDD_3P3", "GND", "100nF")], "U2": []}


def test_a_part_with_its_own_catalog_capacitor_is_served_last():
    catalog = BypassCap("1", "VDD_3P3", "GND", "100nF", FP_0402)
    components = [_ic("U1", bypass_caps=[catalog]), _ic("U2"), _cap("C1")]

    caps = _auto_caps(components)

    # U1 keeps its catalog capacitor; the design capacitor serves U2.
    assert caps == {"U1": [("VDD_3P3", "GND", "100nF")], "U2": []}


def test_a_two_terminal_part_never_takes_a_capacitor():
    bead = ComponentDef(
        mpn="FB",
        ref_prefix="FB",
        source_ref="FB1",
        pins=[PinDef("1", "~", "passive", "L"), PinDef("2", "~", "passive", "R")],
        power_pins={"1": "VDD_3P3", "2": "VDD_3P3_AUX"},
        category="power",
    )
    components = [bead, _ic("U1"), _cap("C1")]

    assert _auto_caps(components) == {"U1": []}
    assert bead.bypass_caps == []


def test_repeated_passes_and_the_assembly_manifest_add_nothing():
    components = [_ic("U1"), _ic("U2"), _ic("U3"), _cap("C1"), _cap("C2")]
    first = _auto_caps(components)

    again = copy.deepcopy(components)
    assert _auto_caps(again) == first == {"U1": [], "U2": [], "U3": [("VDD_3P3", "GND", "100nF")]}

    manifest = build_assembly_manifest(components)
    capacitors = [item for item in manifest.items if item.reference.startswith("C")]
    # Two design capacitors plus the one automatic capacitor of U3.
    assert len(capacitors) == 3


def test_the_bulk_capacitor_of_a_many_rail_part_is_still_added():
    rails = ("VDD_3P3", "VDD_1P8", "VDD_1P2")
    components = [_ic("U1", rails=rails)] + [_cap(f"C{i}", rail=rail) for i, rail in enumerate(rails, start=1)]

    caps = _auto_caps(components)

    assert [value for _net, _ground, value in caps["U1"]] == ["10uF"]


# --------------------------------------------------------------------------
# Part data that asks for specific capacitors is still honoured
# --------------------------------------------------------------------------


def _recommendation(policy: str, value: float, **extra) -> PassiveRecommendation:
    payload = {
        "family": "regulator_io_cap",
        "role": "decoupling",
        "precedence_policy": policy,
        "confidence": "heuristic" if policy == "bounded_fallback" else "single_source",
        "provenance": "https://example.test/generic-ic.pdf",
        "value": value,
        "unit": "F",
        "net": "VDD_3P3",
    }
    payload.update(extra)
    return PassiveRecommendation(**payload)


def test_a_design_capacitor_counts_as_one_of_several_recommended():
    recommended = _recommendation("datasheet", 100e-9, count=2)
    components = [_ic("U1", passive_recommendations=[recommended]), _cap("C1")]

    assert _auto_caps(components) == {"U1": [("VDD_3P3", "GND", "100nF")]}
    assert _auto_caps(copy.deepcopy(components)) == {"U1": [("VDD_3P3", "GND", "100nF")]}


def test_a_design_capacitor_of_another_value_does_not_replace_a_datasheet_value():
    recommended = _recommendation("datasheet", 1e-6)
    components = [_ic("U1", passive_recommendations=[recommended]), _cap("C1", value="100nF")]

    assert _auto_caps(components) == {"U1": [("VDD_3P3", "GND", "1uF")]}


def test_conflicting_part_data_is_still_reported_beside_a_design_capacitor():
    conflict = [_recommendation("datasheet", 1e-6), _recommendation("datasheet", 2.2e-6)]
    component = _ic("U1", passive_recommendations=conflict)

    assert _auto_caps([component, _cap("C1", value="1uF")]) == {"U1": []}
    assert component.passive_synthesis_findings


# --------------------------------------------------------------------------
# Through a design spec: power_pins_extra plus the designer's own capacitors
# --------------------------------------------------------------------------


def _pin(number: int, name: str, etype: str, side: str) -> dict:
    return {"number": str(number), "name": name, "electrical_type": etype, "side": side}


PARTS = [
    {
        "mpn": GENERIC_IC,
        "ref_prefix": "U",
        "value": "Logic",
        "category": "digital",
        "footprint": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
        "pins": [
            _pin(1, "VDD", "power_in", "L"),
            _pin(2, "A", "input", "L"),
            _pin(3, "B", "input", "L"),
            _pin(4, "NC1", "no_connect", "L"),
            _pin(5, "NC2", "no_connect", "R"),
            _pin(6, "Y", "output", "R"),
            _pin(7, "NC3", "no_connect", "R"),
            _pin(8, "GND", "power_in", "R"),
        ],
    },
    {
        "mpn": HEADER,
        "ref_prefix": "J",
        "value": "Header",
        "category": "connector",
        "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        "pins": [_pin(i, f"P{i}", "passive", "L") for i in range(1, 5)],
    },
]


def _logic(ref: str, out: str, **extra) -> dict:
    return {
        "ic": GENERIC_IC,
        "ref": ref,
        "pin_nets_extra": {"2": "SIG_A", "3": "SIG_B", "6": out},
        "power_pins_extra": {"1": "VDD_3P3", "8": "GND"},
        "no_connects": ["4", "5", "7"],
        **extra,
    }


def _design(capacitors: list[dict], **extra) -> dict:
    spec = {
        "project": "CW_Test_Explicit_Decoupling",
        "auto_repair": False,
        "components_db": "parts/components.json",
        "digital": [_logic("U1", "OUT_1"), _logic("U2", "OUT_2")],
        "connectors": [
            {"ic": HEADER, "ref": "J1", "pin_nets_extra": {"1": "SIG_A", "2": "SIG_B", "3": "VDD_3P3", "4": "GND"}},
            {"ic": HEADER, "ref": "J2", "pin_nets_extra": {"1": "OUT_1", "2": "OUT_2", "3": "VDD_3P3", "4": "GND"}},
        ],
        "passives": capacitors,
    }
    spec.update(extra)
    return spec


def _spec_cap(ref: str, value: str = "100nF", **extra) -> dict:
    return {
        "ref": ref,
        "value": value,
        "footprint": "Capacitor_SMD:C_0603_1608Metric",
        "pin_nets_extra": {"1": "VDD_3P3", "2": "GND"},
        **extra,
    }


def _load(tmp_path: Path, spec: dict) -> dict:
    parts = tmp_path / "parts" / "components.json"
    parts.parent.mkdir(parents=True, exist_ok=True)
    parts.write_text(json.dumps(PARTS), encoding="utf-8")
    spec_path = tmp_path / "design.yaml"
    spec_path.write_text(spec_to_yaml_text(spec), encoding="utf-8")
    return _load_spec_file(spec_path)


def _validate(spec: dict) -> dict:
    return validate_design(spec, check_determinism=False, use_kicad=False, check_native_export=False).to_dict()


def _messages(report: dict, code: str) -> list[dict]:
    return [m for messages in report["categories"].values() for m in messages if m["code"] == code]


def _own_caps(compiled) -> dict[str, list[tuple[str, str, str]]]:
    return {
        comp.source_ref: [(cap.net, cap.value, cap.footprint) for cap in comp.bypass_caps]
        for comp in compiled.components
        if comp.ref_prefix == "U"
    }


def test_spec_capacitors_replace_the_automatic_ones_part_for_part(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    loaded = _load(tmp_path, _design([_spec_cap("C1"), _spec_cap("C2")]))

    compiled = compile_design_ir(copy.deepcopy(loaded), use_kicad=False)
    report = _validate(loaded)

    assert _own_caps(compiled) == {"U1": [], "U2": []}
    assert report["valid"]
    assert not _messages(report, "decoupling")
    assert not _messages(report, "missing-bypass-cap-for-rail")
    explicit = _messages(report, "decoupling-explicit")
    assert [(m["subject"], m["level"]) for m in explicit] == [("U1", "info"), ("U2", "info")]
    assert "C1 on VDD_3P3" in explicit[0]["message"] and "C2 on VDD_3P3" in explicit[1]["message"]


def test_one_spec_capacitor_leaves_the_other_part_its_automatic_capacitor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    loaded = _load(tmp_path, _design([_spec_cap("C1")]))

    compiled = compile_design_ir(copy.deepcopy(loaded), use_kicad=False)
    report = _validate(loaded)

    assert _own_caps(compiled) == {"U1": [], "U2": [("VDD_3P3", "100nF", FP_0402)]}
    assert not _messages(report, "decoupling")
    assert [m["subject"] for m in _messages(report, "decoupling-explicit")] == ["U1"]


def test_a_design_without_spec_capacitors_compiles_as_before(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    loaded = _load(tmp_path, _design([]))

    compiled = compile_design_ir(copy.deepcopy(loaded), use_kicad=False)
    report = _validate(loaded)

    automatic = [("VDD_3P3", "100nF", FP_0402)]
    assert _own_caps(compiled) == {"U1": automatic, "U2": automatic}
    assert not _messages(report, "decoupling-explicit")


def test_a_spec_capacitor_resolves_an_ambiguous_decoupling_return(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # U1 sits on two grounds and nothing else uses its rail, so the automatic
    # pass cannot tell where a capacitor on VDD_AUX would return.
    two_grounds = _logic("U1", "OUT_1")
    two_grounds["power_pins_extra"] = {"1": "VDD_AUX", "8": "GND", "7": "GND_ISO"}
    two_grounds["no_connects"] = ["4", "5"]
    spec = _design([], digital=[two_grounds, _logic("U2", "OUT_2")])

    unresolved = _validate(_load(tmp_path, spec))
    spec["passives"] = [_spec_cap("C1", pin_nets_extra={"1": "VDD_AUX", "2": "GND"})]
    resolved = _validate(_load(tmp_path, spec))

    assert [m["subject"] for m in _messages(unresolved, "decoupling-return-unresolved")] == ["U1"]
    assert not _messages(resolved, "decoupling-return-unresolved")
    assert [m["subject"] for m in _messages(resolved, "decoupling-explicit")] == ["U1"]
