"""Capacitors the designer places count as decoupling; they are not duplicated.

Every fixture is a generic part: an eight-pin IC with its supply pins declared
through ``power_pins`` (in a spec: ``power_pins_extra``) and two-terminal
capacitors wired between a rail and a ground.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from circuit_weaver.assembly_manifest import build_assembly_manifest
from circuit_weaver.component_db import (
    BypassCap,
    ComponentDef,
    DecouplingPolicy,
    PassiveRecommendation,
    PinDef,
    auto_generate_bypass_caps,
    explicit_decoupling_allocation,
)
from circuit_weaver.design_ir import design_ir_to_spec, normalize_design_spec
from circuit_weaver.design_loader import compile_design_ir
from circuit_weaver.dispatcher import _load_spec_file, spec_to_yaml_text, validate_design
from circuit_weaver.project_spec import resolve_project_spec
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


# --------------------------------------------------------------------------
# decoupling: false, per part and per design
# --------------------------------------------------------------------------

OFF = DecouplingPolicy(auto=False)


def _decoupling_issues(components: list[ComponentDef]) -> list[tuple[str, str]]:
    result = next(result for result in run_validation_checks(components) if result.code == "decoupling")
    return [(issue.ref, issue.message) for issue in result.issues]


def test_a_part_switched_off_gets_no_capacitor_and_is_reported_until_covered():
    alone = [_ic("U1", decoupling_policy=OFF)]
    covered = [_ic("U1", decoupling_policy=OFF), _cap("C1")]

    assert _auto_caps(alone) == {"U1": []}
    issues = _decoupling_issues(alone)
    assert [ref for ref, _message in issues] == ["U1"]
    assert "VDD_3P3" in issues[0][1] and "switched off" in issues[0][1]

    assert _auto_caps(covered) == {"U1": []}
    assert _decoupling_issues(covered) == []


def test_a_part_switched_off_is_matched_before_the_others():
    components = [_ic("U1"), _ic("U2", decoupling_policy=OFF), _cap("C1")]

    assert _auto_caps(components) == {"U1": [("VDD_3P3", "GND", "100nF")], "U2": []}
    assert _decoupling_issues(components) == []


def test_one_capacitor_does_not_pass_five_parts_switched_off():
    components = [_ic(f"U{index}", decoupling_policy=OFF) for index in range(1, 6)] + [_cap("C1")]

    assert all(caps == [] for caps in _auto_caps(components).values())
    assert [ref for ref, _message in _decoupling_issues(components)] == ["U2", "U3", "U4", "U5"]


def test_a_bulk_capacitor_does_not_cover_a_part_switched_off():
    components = [_ic("U1", decoupling_policy=OFF), _cap("C1", value="10uF")]

    assert [ref for ref, _message in _decoupling_issues(components)] == ["U1"]


def test_switching_off_keeps_catalog_capacitors_and_skips_the_bulk_capacitor():
    catalog = BypassCap("1", "VDD_3P3", "GND", "100nF", FP_0402)
    rails = ("VDD_3P3", "VDD_1P8", "VDD_1P2")
    component = _ic("U1", rails=rails, bypass_caps=[catalog], decoupling_policy=OFF)

    assert _auto_caps([component]) == {"U1": [("VDD_3P3", "GND", "100nF")]}
    assert component.bypass_caps == [catalog]
    # The catalog capacitor covers its rail; the other two are reported.
    assert sorted(message.split(" ")[0] for _ref, message in _decoupling_issues([component])) == [
        "VDD_1P2",
        "VDD_1P8",
    ]


def test_switching_off_holds_through_the_assembly_manifest_pass():
    components = [_ic("U1", decoupling_policy=OFF), _ic("U2")]

    manifest = build_assembly_manifest(components)

    # Only U2's automatic capacitor; the manifest pass adds none for U1.
    assert len([item for item in manifest.items if item.reference.startswith("C")]) == 1


def test_block_decoupling_false_switches_off_that_part_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = _design([], digital=[_logic("U1", "OUT_1"), _logic("U2", "OUT_2", decoupling=False)])
    loaded = _load(tmp_path, spec)

    compiled = compile_design_ir(copy.deepcopy(loaded), use_kicad=False)
    report = _validate(loaded)

    assert _own_caps(compiled) == {"U1": [("VDD_3P3", "100nF", FP_0402)], "U2": []}
    assert [m["subject"] for m in _messages(report, "decoupling")] == ["U2"]
    assert not _messages(report, "decoupling-return-unresolved")

    spec["passives"] = [_spec_cap("C1")]
    covered = _validate(_load(tmp_path, spec))
    compiled = compile_design_ir(_load(tmp_path, spec), use_kicad=False)

    # The one capacitor goes to the part that depends on it, not to U1.
    assert _own_caps(compiled) == {"U1": [("VDD_3P3", "100nF", FP_0402)], "U2": []}
    assert not _messages(covered, "decoupling")
    assert [m["subject"] for m in _messages(covered, "decoupling-explicit")] == ["U2"]


@pytest.mark.parametrize("declared", [False, {"auto": False}])
def test_design_decoupling_false_is_the_default_a_part_can_override(tmp_path, monkeypatch, declared):
    monkeypatch.chdir(tmp_path)
    spec = _design(
        [],
        decoupling=declared,
        digital=[_logic("U1", "OUT_1"), _logic("U2", "OUT_2", decoupling=True)],
    )
    loaded = _load(tmp_path, spec)

    compiled = compile_design_ir(copy.deepcopy(loaded), use_kicad=False)
    report = _validate(loaded)

    assert _own_caps(compiled) == {"U1": [], "U2": [("VDD_3P3", "100nF", FP_0402)]}
    assert [m["subject"] for m in _messages(report, "decoupling")] == ["U1"]


def test_design_decoupling_declaration_is_validated():
    for bad in ("off", 0, {"auto": "no"}, {"automatic": False}):
        with pytest.raises((TypeError, ValueError)):
            normalize_design_spec(_design([], decoupling=bad))


def test_block_decoupling_must_be_a_boolean(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = _design([], digital=[_logic("U1", "OUT_1", decoupling="false"), _logic("U2", "OUT_2")])
    loaded = _load(tmp_path, spec)

    compiled = compile_design_ir(copy.deepcopy(loaded), use_kicad=False)
    report = _validate(loaded)

    # A mistyped value changes nothing and is an error, never a silent switch.
    assert _own_caps(compiled)["U1"] == [("VDD_3P3", "100nF", FP_0402)]
    assert [(m["subject"], m["level"]) for m in _messages(report, "decoupling-option")] == [("U1", "error")]
    assert not report["valid"]


def test_design_decoupling_round_trips_through_canonical_spec():
    canonical = design_ir_to_spec(normalize_design_spec(_design([], decoupling=False)))

    assert canonical["decoupling"] == {"auto": False}
    assert normalize_design_spec(canonical).decoupling == {"auto": False}
    assert "decoupling" not in design_ir_to_spec(normalize_design_spec(_design([])))


def test_a_category_named_decoupling_is_still_a_category(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = _design([])
    del spec["passives"]
    spec["decoupling"] = [_spec_cap("C1"), _spec_cap("C2")]

    compiled = compile_design_ir(_load(tmp_path, spec), use_kicad=False)

    assert compiled.ir.decoupling == {}
    assert {c.source_ref: c.functional_section for c in compiled.components if c.ref_prefix == "C"} == {
        "C1": "decoupling",
        "C2": "decoupling",
    }
    assert _own_caps(compiled) == {"U1": [], "U2": []}


def test_template_block_takes_decoupling_false_and_keeps_its_own_capacitors():
    block = {"type": "ldo", "ref": "U1", "vin": 5, "vout": 3.3}

    def _compile(**extra):
        spec = {"project": "CW_Test_Template_Decoupling", "auto_repair": False, "power": [dict(block, **extra)]}
        report = validate_design(spec, check_determinism=False, use_kicad=False, check_native_export=False).to_dict()
        regulator = compile_design_ir(spec, use_kicad=False).components[0]
        return regulator, report

    default, _report = _compile()
    switched_off, report = _compile(decoupling=False)

    template_caps = [cap for cap in default.bypass_caps if cap.pin != "auto"]
    assert template_caps and [cap for cap in default.bypass_caps if cap.pin == "auto"]
    assert switched_off.bypass_caps == template_caps
    assert not _messages(report, "template-param")
    assert not _messages(report, "decoupling")


def test_a_spec_resolved_without_the_canonical_step_honours_design_decoupling():
    spec = {
        "project": "CW_Test_Direct_Resolve",
        "decoupling": False,
        "power": [{"type": "ldo", "ref": "U1", "vin": 5, "vout": 3.3}],
    }

    components, _metadata = resolve_project_spec(spec, use_kicad=False)

    assert components[0].decoupling_policy == OFF
    assert auto_generate_bypass_caps(components) == 0

# --------------------------------------------------------------------------
# The package of automatic capacitors is design data
# --------------------------------------------------------------------------

FP_0603 = "Capacitor_SMD:C_0603_1608Metric"
FP_0805 = "Capacitor_SMD:C_0805_2012Metric"
FP_1206 = "Capacitor_SMD:C_1206_3216Metric"
THREE_RAILS = ("VDD_3P3", "VDD_1P8", "VDD_1P2")


def _packages(component: ComponentDef) -> dict[str, set[str]]:
    auto_generate_bypass_caps([component])
    packages: dict[str, set[str]] = {}
    for cap in component.bypass_caps:
        packages.setdefault(cap.value, set()).add(cap.footprint)
    return packages


def test_without_a_declaration_the_packages_are_0402_and_0805():
    assert _packages(_ic("U1", rails=THREE_RAILS)) == {"100nF": {FP_0402}, "10uF": {FP_0805}}


def test_the_design_names_the_packages_of_automatic_capacitors():
    policy = DecouplingPolicy(footprint=FP_0603, bulk_footprint=FP_1206)

    assert _packages(_ic("U1", rails=THREE_RAILS, decoupling_policy=policy)) == {
        "100nF": {FP_0603},
        "10uF": {FP_1206},
    }


def test_each_package_is_declared_on_its_own():
    only_decoupling = DecouplingPolicy(footprint=FP_0603)
    only_bulk = DecouplingPolicy(bulk_footprint=FP_1206)

    assert _packages(_ic("U1", rails=THREE_RAILS, decoupling_policy=only_decoupling)) == {
        "100nF": {FP_0603},
        "10uF": {FP_0805},
    }
    assert _packages(_ic("U1", rails=THREE_RAILS, decoupling_policy=only_bulk)) == {
        "100nF": {FP_0402},
        "10uF": {FP_1206},
    }


def test_a_package_named_by_the_part_data_wins_over_the_design_default():
    part_package = "Capacitor_SMD:C_0201_0603Metric"
    recommended = _recommendation("datasheet", 100e-9, footprint=part_package)
    component = _ic("U1", passive_recommendations=[recommended], decoupling_policy=DecouplingPolicy(footprint=FP_0603))

    assert _packages(component) == {"100nF": {part_package}}


def test_a_recommended_value_without_a_package_takes_the_design_package_for_its_size():
    policy = DecouplingPolicy(footprint=FP_0603, bulk_footprint=FP_1206)
    small = _ic("U1", passive_recommendations=[_recommendation("datasheet", 220e-9)], decoupling_policy=policy)
    large = _ic("U2", passive_recommendations=[_recommendation("datasheet", 2.2e-6)], decoupling_policy=policy)

    assert _packages(small) == {"220nF": {FP_0603}}
    assert _packages(large) == {"2.2uF": {FP_1206}}


def test_design_decoupling_packages_reach_every_part_and_the_manifest(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = _design([], decoupling={"footprint": FP_0603, "bulk_footprint": FP_1206})
    loaded = _load(tmp_path, spec)

    compiled = compile_design_ir(copy.deepcopy(loaded), use_kicad=False)
    report = _validate(loaded)

    automatic = [("VDD_3P3", "100nF", FP_0603)]
    assert _own_caps(compiled) == {"U1": automatic, "U2": automatic}
    assert report["valid"] and not _messages(report, "decoupling")
    manifest = build_assembly_manifest(compiled.components)
    assert {item.footprint for item in manifest.items if item.reference.startswith("C")} == {FP_0603}


def test_design_packages_combine_with_a_part_switched_off_and_leave_design_capacitors_alone(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = _design(
        [_spec_cap("C1", footprint=FP_0805)],
        decoupling={"footprint": FP_0603},
        digital=[_logic("U1", "OUT_1"), _logic("U2", "OUT_2", decoupling=False)],
    )

    compiled = compile_design_ir(_load(tmp_path, spec), use_kicad=False)

    # C1 serves U2 (switched off); U1 keeps an automatic capacitor in 0603.
    assert _own_caps(compiled) == {"U1": [("VDD_3P3", "100nF", FP_0603)], "U2": []}
    designer_capacitor = next(comp for comp in compiled.components if comp.source_ref == "C1")
    assert designer_capacitor.footprint == FP_0805


def test_design_decoupling_packages_are_validated_and_round_trip():
    for bad in ({"footprint": "C_0603_1608Metric"}, {"footprint": ""}, {"footprint": 603}, {"bulk_footprint": ":C"}):
        with pytest.raises(ValueError):
            normalize_design_spec(_design([], decoupling=bad))

    declared = {"auto": True, "footprint": FP_0603, "bulk_footprint": FP_1206}
    canonical = design_ir_to_spec(normalize_design_spec(_design([], decoupling=declared)))

    assert canonical["decoupling"] == declared
    assert normalize_design_spec(canonical).decoupling == declared


def test_an_unknown_declared_package_is_reported(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    class _Library:
        roots = [Path("footprints")]

        def footprint_exists(self, footprint: str) -> bool:
            return footprint != "Capacitor_SMD:C_0603_Typo"

    monkeypatch.setattr("circuit_weaver.footprint_lib.KiCadFootprintLibrary", _Library)
    spec = _design([], decoupling={"footprint": "Capacitor_SMD:C_0603_Typo", "bulk_footprint": FP_1206})

    report = _validate(_load(tmp_path, spec))

    missing = [m for m in _messages(report, "footprint-library-missing") if m["subject"].startswith("decoupling.")]
    assert [(m["subject"], m["level"]) for m in missing] == [("decoupling.footprint", "warning")]