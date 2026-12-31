"""Automatic support parts must never join two ground domains.

The fixture is a minimal galvanically isolated link: a receiver in an isolated
domain (``VDD_3P3_ISO`` / ``GND_ISO``), an isolator spanning both domains, and
one header per side. Every part exists only in the project's own
``components.json`` and every supply/ground pin is declared through
``power_pins_extra``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from circuit_weaver.component_db import BypassCap, ComponentDef, PinDef, auto_generate_bypass_caps
from circuit_weaver.design_ir import design_ir_to_spec, normalize_design_spec
from circuit_weaver.design_loader import compile_design_ir
from circuit_weaver.dispatcher import _load_spec_file, spec_to_yaml_text, validate_design
from circuit_weaver.validator import run_validation_checks

ISOLATOR = "CWTEST_ISOLATOR_8"
RECEIVER = "CWTEST_RECEIVER_8"
HEADER = "CWTEST_HEADER_4"


def _pin(number: int, name: str, etype: str, side: str) -> dict:
    return {"number": str(number), "name": name, "electrical_type": etype, "side": side}


PARTS = [
    {
        "mpn": ISOLATOR,
        "ref_prefix": "U",
        "value": "Isolator",
        "category": "interface",
        "footprint": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
        "pins": [
            _pin(1, "VDD1", "power_in", "L"),
            _pin(2, "OUT", "output", "L"),
            _pin(3, "NC1", "no_connect", "L"),
            _pin(4, "GND1", "power_in", "L"),
            _pin(5, "GND2", "power_in", "R"),
            _pin(6, "NC2", "no_connect", "R"),
            _pin(7, "IN", "input", "R"),
            _pin(8, "VDD2", "power_in", "R"),
        ],
    },
    {
        "mpn": RECEIVER,
        "ref_prefix": "U",
        "value": "Receiver",
        "category": "interface",
        "footprint": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
        "pins": [
            _pin(1, "OUT", "output", "R"),
            _pin(2, "EN", "input", "L"),
            _pin(3, "NC1", "no_connect", "L"),
            _pin(4, "NC2", "no_connect", "L"),
            _pin(5, "GND", "power_in", "L"),
            _pin(6, "INP", "input", "L"),
            _pin(7, "INN", "input", "L"),
            _pin(8, "VDD", "power_in", "R"),
        ],
        # Catalog data commonly carries a default return named GND.
        "bypass_caps": [
            {"pin": "8", "net": "VDD_3P3", "gnd_net": "GND", "value": "100nF",
             "footprint": "Capacitor_SMD:C_0402_1005Metric"}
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


def _spec(**extra) -> dict:
    spec = {
        "project": "CW_Test_Isolated_Link",
        "auto_repair": False,
        "components_db": "parts/components.json",
        "interface": [
            {
                "ic": RECEIVER,
                "ref": "U1",
                "pin_nets_extra": {"1": "RX_ISO", "2": "GND_ISO", "6": "LINE_P", "7": "LINE_N"},
                "power_pins_extra": {"8": "VDD_3P3_ISO", "5": "GND_ISO"},
                "no_connects": ["3", "4"],
            },
            {
                "ic": ISOLATOR,
                "ref": "U2",
                "pin_nets_extra": {"7": "RX_ISO", "2": "RX_OUT"},
                "power_pins_extra": {"1": "VDD_3P3", "4": "GND", "8": "VDD_3P3_ISO", "5": "GND_ISO"},
                "no_connects": ["3", "6"],
            },
        ],
        "connectors": [
            {"ic": HEADER, "ref": "J1", "pin_nets_extra": {"1": "RX_OUT", "2": "VDD_3P3", "3": "GND", "4": "GND"}},
            {
                "ic": HEADER,
                "ref": "J2",
                "pin_nets_extra": {"1": "LINE_P", "2": "LINE_N", "3": "VDD_3P3_ISO", "4": "GND_ISO"},
            },
        ],
    }
    spec.update(extra)
    return spec


def _load(tmp_path: Path, spec: dict) -> dict:
    parts = tmp_path / "parts" / "components.json"
    parts.parent.mkdir(parents=True, exist_ok=True)
    parts.write_text(json.dumps(PARTS), encoding="utf-8")
    spec_path = tmp_path / "design.yaml"
    spec_path.write_text(spec_to_yaml_text(spec), encoding="utf-8")
    return _load_spec_file(spec_path)


def _validate(spec: dict):
    return validate_design(spec, check_determinism=False, use_kicad=False, check_native_export=False).to_dict()


def _messages(report: dict, code: str) -> list[dict]:
    return [m for msgs in report["categories"].values() for m in msgs if m["code"] == code]


def _is_ground(net: str) -> bool:
    return net.upper().startswith(("GND", "PGND"))


def _domain_of(net: str, isolated: set[str]) -> str:
    return "iso" if net in isolated else "primary"


ISOLATED_NETS = {"VDD_3P3_ISO", "GND_ISO"}


def _assert_no_part_crosses_domains(components: list[ComponentDef]) -> None:
    for comp in components:
        for cap in comp.bypass_caps:
            assert not (_is_ground(cap.net) and _is_ground(cap.gnd_net)), cap
            assert _domain_of(cap.net, ISOLATED_NETS) == _domain_of(cap.gnd_net, ISOLATED_NETS), (
                comp.source_ref,
                cap,
            )
        for strap in comp.straps:
            assert _domain_of(strap.net, ISOLATED_NETS) == _domain_of(strap.rail, ISOLATED_NETS), strap


# --------------------------------------------------------------------------
# Generation: automatic decoupling stays inside each ground domain
# --------------------------------------------------------------------------


def test_power_pins_extra_decoupling_returns_to_each_parts_own_ground(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    compiled = compile_design_ir(_load(tmp_path, _spec()), use_kicad=False)

    _assert_no_part_crosses_domains(compiled.components)
    caps = {
        (comp.source_ref, cap.net, cap.gnd_net)
        for comp in compiled.components
        for cap in comp.bypass_caps
    }
    assert ("U1", "VDD_3P3_ISO", "GND_ISO") in caps
    assert ("U2", "VDD_3P3", "GND") in caps
    assert ("U2", "VDD_3P3_ISO", "GND_ISO") in caps
    # A ground pin is a return, never a rail to decouple.
    assert not [cap for cap in caps if _is_ground(cap[1])]


def test_validation_passes_with_no_ground_bridge(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    report = _validate(_load(tmp_path, _spec()))

    assert report["valid"]
    assert not _messages(report, "ground-domain-bridge")
    assert not _messages(report, "decoupling")


def test_prefixed_grounds_are_returns_not_rails():
    comp = ComponentDef(
        mpn="ISO_ONLY_PART",
        ref_prefix="U",
        source_ref="U5",
        pins=[PinDef(str(i), f"P{i}", "passive", "L") for i in range(1, 9)],
        power_pins={"1": "VDD_5V_ISO", "2": "GND_ISO", "3": "PGND_ISO"},
    )

    auto_generate_bypass_caps([comp])

    # Two grounds on one part with nothing else on the rail: the return is
    # ambiguous, so the cap is withheld with a finding instead of guessed.
    assert comp.bypass_caps == []
    assert comp.passive_synthesis_findings

    from circuit_weaver.component_db import is_ground_net, unresolved_decoupling_returns

    assert is_ground_net("GND_ISO") and is_ground_net("PGND_ISO") and not is_ground_net("VDD_5V_ISO")
    assert [(c.source_ref, rail) for c, rail, _grounds in unresolved_decoupling_returns([comp])] == [
        ("U5", "VDD_5V_ISO")
    ]


def test_ambiguous_multi_domain_rail_is_withheld_and_reported(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = _spec()
    # Nothing but the isolator uses VDD_3P3 now, so its return is unknowable.
    spec["connectors"][0] = {"ic": HEADER, "ref": "J1", "pin_nets_extra": {"1": "RX_OUT", "3": "GND", "4": "GND"},
                             "no_connects": ["2"]}
    loaded = _load(tmp_path, spec)

    compiled = compile_design_ir(copy.deepcopy(loaded), use_kicad=False)
    isolator = next(comp for comp in compiled.components if comp.source_ref == "U2")
    assert not [cap for cap in isolator.bypass_caps if cap.net == "VDD_3P3"]
    assert isolator.passive_synthesis_findings
    _assert_no_part_crosses_domains(compiled.components)

    report = _validate(loaded)
    unresolved = _messages(report, "decoupling-return-unresolved")
    assert [m["subject"] for m in unresolved] == ["U2"]
    assert "VDD_3P3" in unresolved[0]["message"]


def test_catalog_bypass_cap_follows_the_parts_remapped_ground(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    compiled = compile_design_ir(_load(tmp_path, _spec()), use_kicad=False)

    receiver = next(comp for comp in compiled.components if comp.source_ref == "U1")
    assert set(receiver.power_pins.values()) | set(receiver.pin_nets.values()) >= {"GND_ISO"}
    assert "GND" not in set(receiver.power_pins.values()) | set(receiver.pin_nets.values())
    assert {cap.gnd_net for cap in receiver.bypass_caps} == {"GND_ISO"}


# --------------------------------------------------------------------------
# Validation: a cap to the wrong ground is neither coverage nor silent
# --------------------------------------------------------------------------


def _isolated_receiver(*caps: BypassCap) -> ComponentDef:
    return ComponentDef(
        mpn="ISO_RX",
        ref_prefix="U",
        source_ref="U1",
        pins=[PinDef(str(i), f"P{i}", "passive", "L") for i in range(1, 9)],
        power_pins={"8": "VDD_3P3_ISO", "5": "GND_ISO"},
        bypass_caps=list(caps),
    )


def test_decoupling_coverage_ignores_a_cap_to_another_ground():
    wrong = _isolated_receiver(
        BypassCap("8", "VDD_3P3_ISO", "GND", "100nF", "Capacitor_SMD:C_0402_1005Metric"),
    )
    right = _isolated_receiver(
        BypassCap("8", "VDD_3P3_ISO", "GND_ISO", "100nF", "Capacitor_SMD:C_0402_1005Metric"),
    )

    def _status(comp: ComponentDef) -> str:
        return next(r.status for r in run_validation_checks([comp]) if r.code == "decoupling")

    assert _status(wrong) == "WARN"
    assert _status(right) == "PASS"


def test_decoupling_coverage_ignores_a_cap_on_another_rail_of_the_same_part():
    isolator = ComponentDef(
        mpn="ISO",
        ref_prefix="U",
        source_ref="U2",
        pins=[PinDef(str(i), f"P{i}", "passive", "L") for i in range(1, 9)],
        power_pins={"1": "VDD_3P3", "4": "GND", "8": "VDD_3P3_ISO", "5": "GND_ISO"},
        bypass_caps=[BypassCap("auto", "VDD_3P3_ISO", "GND_ISO", "100nF", "Capacitor_SMD:C_0402_1005Metric")],
    )

    result = next(r for r in run_validation_checks([isolator]) if r.code == "decoupling")

    assert result.status == "WARN"
    assert any("VDD_3P3 " in issue.message for issue in result.issues)


def test_tool_added_cap_across_the_barrier_is_a_validation_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    parts = copy.deepcopy(PARTS)
    # A two-domain catalog part whose curated caps all return to GND: the
    # override splits its grounds, so the VDD2 cap would cross the barrier.
    parts[0]["bypass_caps"] = [
        {"pin": "8", "net": "VDD_3P3", "gnd_net": "GND", "value": "100nF",
         "footprint": "Capacitor_SMD:C_0402_1005Metric"}
    ]
    loaded = _load(tmp_path, _spec())
    (tmp_path / "parts" / "components.json").write_text(json.dumps(parts), encoding="utf-8")

    report = _validate(loaded)

    bridges = _messages(report, "ground-domain-bridge")
    assert bridges and all(m["level"] == "error" for m in bridges)
    assert "GND_ISO" in bridges[0]["message"] and "added by Circuit Weaver" in bridges[0]["message"]
    assert not report["valid"]


def test_spec_cap_across_the_barrier_warns_unless_declared(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    barrier_cap = [{"ref": "C9", "value": "4.7nF", "pin_nets_extra": {"1": "GND", "2": "GND_ISO"}}]

    undeclared = _validate(_load(tmp_path, _spec(passives=barrier_cap)))
    declared = _validate(
        _load(
            tmp_path,
            _spec(
                passives=barrier_cap,
                ground_bridges=[{"nets": ["GND", "GND_ISO"], "reason": "Safety capacitor across the barrier"}],
            ),
        )
    )

    assert [m["level"] for m in _messages(undeclared, "ground-domain-bridge")] == ["warning"]
    assert not _messages(declared, "ground-domain-bridge")
    assert [m["level"] for m in _messages(declared, "ground-bridge-declared")] == ["info"]


def test_ground_bridge_declarations_are_validated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    report = _validate(_load(tmp_path, _spec(ground_bridges=[{"nets": ["GND", "GND_MISSING"], "reason": "x"}])))
    assert [m["level"] for m in _messages(report, "ground-bridge-unknown-net")] == ["error"]

    for bad in ([{"nets": ["GND"], "reason": "x"}], [{"nets": ["GND", "GND_ISO"]}], [{"nets": ["A", "B"], "why": 1}]):
        with pytest.raises(ValueError):
            normalize_design_spec(_spec(ground_bridges=bad))


def test_ground_bridges_round_trip_through_canonical_spec():
    entry = {"nets": ["GND", "GND_ISO"], "reason": "Safety capacitor across the barrier"}
    canonical = design_ir_to_spec(normalize_design_spec(_spec(ground_bridges=[entry])))
    assert canonical["ground_bridges"] == [entry]
