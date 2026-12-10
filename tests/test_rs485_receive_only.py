"""RS-485 template: configurable ground, separate DE/RE_N, receive-only nodes."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout

from circuit_weaver.subcircuits.rs485_transceiver import RS485_TRANSCEIVER_IC_DATABASE, RS485TransceiverTemplate

# The template's default transceiver (whatever part it ships with).
IC = RS485_TRANSCEIVER_IC_DATABASE[
    next(p["default"] for p in RS485TransceiverTemplate.param_schema if p["name"] == "ic")
]


def _component(**params: object):
    return RS485TransceiverTemplate().generate({"ref": "U7", **params}).components[0]


def test_default_half_duplex_behaviour_is_unchanged():
    component = _component()

    assert component.power_pins[IC["pin_gnd"]] == "GND"
    assert component.pin_nets[IC["pin_de"]] == component.pin_nets[IC["pin_re_n"]] == "RS485_DE_U7"
    assert component.pin_nets[IC["pin_di"]] == "RS485_TXD_U7"
    assert {strap.role for strap in component.straps} == {"bias"}
    assert {(cap.net, cap.gnd_net) for cap in component.bypass_caps} == {("VDD_3P3", "GND")}


def test_ground_net_is_configurable_for_every_ground_connection():
    component = _component(vdd_net="VDD_3P3_ISO", gnd_net="GND_ISO", termination=True)

    assert component.power_pins[IC["pin_gnd"]] == "GND_ISO"
    assert {(cap.net, cap.gnd_net) for cap in component.bypass_caps} == {("VDD_3P3_ISO", "GND_ISO")}
    bias_b = next(strap for strap in component.straps if strap.pin == "RBIAS_B")
    assert bias_b.rail == "GND_ISO"
    nets = {*component.power_pins.values(), *component.pin_nets.values()}
    nets |= {net for strap in component.straps for net in (strap.net, strap.rail)}
    nets |= {net for cap in component.bypass_caps for net in (cap.net, cap.gnd_net)}
    assert "GND" not in nets


def test_de_and_re_n_can_be_driven_separately():
    component = _component(de_net="LINK_DE", re_n_net="LINK_RE_N")

    assert component.pin_nets[IC["pin_de"]] == "LINK_DE"
    assert component.pin_nets[IC["pin_re_n"]] == "LINK_RE_N"


def test_receive_only_node_disables_the_driver_and_does_not_load_the_bus():
    component = _component(mode="receive_only", vdd_net="VDD_3P3_ISO", gnd_net="GND_ISO", rxd_net="RX_ISO")

    # Driver permanently disabled (DE low), receiver permanently enabled (RE_N low).
    assert component.pin_nets[IC["pin_de"]] == "GND_ISO"
    assert component.pin_nets[IC["pin_re_n"]] == "GND_ISO"
    # DI is not driven: it is an explicit no-connect, not a dangling net.
    assert IC["pin_di"] not in component.pin_nets
    assert IC["pin_di"] in component.explicit_no_connects
    # No failsafe bias and no termination on a listen-only node.
    assert component.straps == []
    assert {(cap.net, cap.gnd_net) for cap in component.bypass_caps} == {("VDD_3P3_ISO", "GND_ISO")}


def test_receive_only_rejects_a_driver_enable_net_and_unknown_modes():
    template = RS485TransceiverTemplate()

    assert template.validate_params({"mode": "receive_only", "de_net": "LINK_DE"})
    assert template.validate_params({"mode": "listen"})
    assert not template.validate_params({"mode": "receive_only"})


def test_isolated_receive_only_node_validates_without_ground_bridges(tmp_path):
    from circuit_weaver.dispatcher import validate_design

    header = {
        "mpn": "CWTEST_HEADER_4",
        "ref_prefix": "J",
        "value": "Header",
        "category": "connector",
        "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        "pins": [{"number": str(i), "name": f"P{i}", "electrical_type": "passive", "side": "L"} for i in range(1, 5)],
    }
    parts = tmp_path / "components.json"
    parts.write_text(json.dumps([header]), encoding="utf-8")
    spec = {
        "project": "CW_Test_Listen_Only",
        "auto_repair": False,
        "components_db": str(parts),
        "interface": [
            {
                "type": "rs485_transceiver",
                "ref": "U1",
                "mode": "receive_only",
                "vdd_net": "VDD_3P3_ISO",
                "gnd_net": "GND_ISO",
                "rxd_net": "RX_ISO",
                "bus_net_prefix": "LINE",
            }
        ],
        "connectors": [
            {
                "ic": "CWTEST_HEADER_4",
                "ref": "J1",
                "pin_nets_extra": {"1": "LINE_A_U1", "2": "LINE_B_U1", "3": "VDD_3P3_ISO", "4": "GND_ISO"},
            },
            {"ic": "CWTEST_HEADER_4", "ref": "J2", "pin_nets_extra": {"1": "RX_ISO", "2": "GND_ISO"},
             "no_connects": ["3", "4"]},
        ],
    }

    with redirect_stdout(io.StringIO()):
        report = validate_design(spec, check_determinism=False, use_kicad=False, check_native_export=False).to_dict()

    codes = [m["code"] for msgs in report["categories"].values() for m in msgs if m["level"] == "error"]
    assert codes == []
    assert report["valid"]
