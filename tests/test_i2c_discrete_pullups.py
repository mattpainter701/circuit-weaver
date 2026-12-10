"""Discrete resistors placed in the spec count as I2C pull-ups.

The I2C missing-pull-up check (and the auto-repair pass that synthesizes
pull-ups) used to recognise only straps created by templates. A resistor from
the signal to a supply rail is a pull-up; one to ground or to another signal is
not.
"""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from circuit_weaver.component_db import ComponentDef, PinDef
from circuit_weaver.design_loader import compile_design_ir
from circuit_weaver.validator import run_validation_checks

SENSOR = "CWTEST_I2C_SENSOR_4P"
HEADER = "CWTEST_I2C_HEADER_4P"
PARTS = [
    {
        "mpn": SENSOR,
        "ref_prefix": "U",
        "value": "I2C sensor",
        "category": "sensor",
        "footprint": "Package_TO_SOT_SMD:SOT-23-6",
        "pins": [
            {"number": "1", "name": "VDD", "electrical_type": "power_in", "side": "L"},
            {"number": "2", "name": "GND", "electrical_type": "power_in", "side": "L"},
            {"number": "3", "name": "SCL", "electrical_type": "input", "side": "R"},
            {"number": "4", "name": "SDA", "electrical_type": "bidirectional", "side": "R"},
        ],
    },
    {
        "mpn": HEADER,
        "ref_prefix": "J",
        "value": "Header",
        "category": "connector",
        "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        "pins": [{"number": str(i), "name": f"P{i}", "electrical_type": "passive", "side": "L"} for i in range(1, 5)],
    },
]


def _sensor() -> ComponentDef:
    return ComponentDef(
        mpn="I2C_SENSOR",
        ref_prefix="U",
        source_ref="U1",
        pins=[
            PinDef("1", "VDD", "power_in", "L"),
            PinDef("2", "GND", "power_in", "L"),
            PinDef("3", "SCL", "input", "R"),
            PinDef("4", "SDA", "bidirectional", "R"),
        ],
        pin_nets={"3": "SENS_SCL", "4": "SENS_SDA"},
        power_pins={"1": "VDD_3P3", "2": "GND"},
    )


def _resistor(ref: str, value: str, first: str, second: str) -> ComponentDef:
    return ComponentDef(
        mpn=f"R_Small_{value}",
        ref_prefix="R",
        source_ref=ref,
        value=value,
        category="passive",
        pins=[PinDef("1", "~", "passive", "L"), PinDef("2", "~", "passive", "R")],
        pin_nets={"1": first, "2": second},
    )


def _missing_pullups(components: list[ComponentDef]) -> list[str]:
    result = next(r for r in run_validation_checks(components) if r.code == "bus-completeness")
    return sorted(issue.message for issue in result.issues if issue.code == "i2c-missing-pullup")


def test_discrete_resistors_to_a_supply_rail_are_pullups():
    components = [
        _sensor(),
        _resistor("R1", "4.7k", "SENS_SCL", "VDD_3P3"),
        # Orientation does not matter.
        _resistor("R2", "4.7k", "VDD_3P3", "SENS_SDA"),
    ]
    assert _missing_pullups(components) == []


@pytest.mark.parametrize(
    ("other_end", "value"),
    [
        ("GND", "4.7k"),  # pull-down
        ("MCU_SDA", "33R"),  # series resistor
        ("VDD_3P3", "0R"),  # jumper, not a pull-up
    ],
)
def test_pulldown_series_and_jumper_resistors_are_not_pullups(other_end, value):
    components = [
        _sensor(),
        _resistor("R1", "4.7k", "SENS_SCL", "VDD_3P3"),
        _resistor("R2", value, "SENS_SDA", other_end),
    ]
    missing = _missing_pullups(components)
    assert "I2C signal 'SENS_SDA' has no pull-up resistor" in missing
    assert "I2C signal 'SENS_SCL' has no pull-up resistor" not in missing


def _spec(tmp_path: Path, *, auto_repair: bool) -> dict:
    parts = tmp_path / "components.json"
    parts.write_text(json.dumps(PARTS), encoding="utf-8")
    return {
        "project": "CW_Test_I2C_Pullups",
        "auto_repair": auto_repair,
        "components_db": str(parts),
        "sensors": [
            {
                "ic": SENSOR,
                "ref": "U1",
                "pin_nets_extra": {"3": "SENS_SCL", "4": "SENS_SDA"},
                "power_pins_extra": {"1": "VDD_3P3", "2": "GND"},
            }
        ],
        "connectors": [
            {
                "ic": HEADER,
                "ref": "J1",
                "pin_nets_extra": {"1": "SENS_SCL", "2": "SENS_SDA", "3": "VDD_3P3", "4": "GND"},
            }
        ],
        "passives": [
            {"ref": "R1", "value": "4.7k", "pin_nets_extra": {"1": "SENS_SCL", "2": "VDD_3P3"}},
            {"ref": "R2", "value": "4.7k", "pin_nets_extra": {"1": "SENS_SDA", "2": "VDD_3P3"}},
        ],
    }


def test_validate_accepts_spec_pullups(tmp_path):
    from circuit_weaver.dispatcher import validate_design

    with redirect_stdout(io.StringIO()):
        report = validate_design(
            _spec(tmp_path, auto_repair=False), check_determinism=False, use_kicad=False, check_native_export=False
        ).to_dict()
    codes = [m["code"] for msgs in report["categories"].values() for m in msgs]
    assert "i2c-missing-pullup" not in codes
    assert report["valid"]


def test_auto_repair_does_not_add_a_second_set_of_pullups(tmp_path):
    with redirect_stdout(io.StringIO()):
        compiled = compile_design_ir(_spec(tmp_path, auto_repair=True), use_kicad=False)
    refs = sorted(comp.source_ref for comp in compiled.components)
    assert refs == ["J1", "R1", "R2", "U1"]
