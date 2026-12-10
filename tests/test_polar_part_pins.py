"""Diodes and LEDs: pin numbers must be the footprint's pad numbers.

The board build requires a symbol's pin numbers to equal its footprint's pads.
KiCad's two-terminal polar footprints number their pads 1 (cathode) and 2
(anode), so a catalog part whose pins are numbered ``A`` / ``K`` generates a
schematic that cannot become a board.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from circuit_weaver.subcircuits.topology_builders import build_passive_diode

_IC_DATA = Path(__file__).resolve().parents[1] / "src" / "circuit_weaver" / "ic_data"


def _polar_catalog_parts() -> list[tuple[str, dict]]:
    parts = []
    for path in sorted(_IC_DATA.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            continue
        for mpn, entry in data.items():
            if isinstance(entry, dict) and entry.get("topology") in {"diode", "led"}:
                parts.append((mpn, entry))
    return parts


def test_catalog_has_polar_parts_to_check():
    assert _polar_catalog_parts()


@pytest.mark.parametrize(
    ("mpn", "entry"),
    _polar_catalog_parts(),
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_catalog_polar_part_pins_are_pad_numbers(mpn: str, entry: dict):
    numbers = {str(pin["number"]) for pin in entry["pins"]}
    assert numbers == {"1", "2"}, f"{mpn}: pin numbers {sorted(numbers)} are not footprint pads 1 and 2"

    params = {"ref": "D1", "anode_net": "NODE_A", "cathode_net": "NODE_K"}
    component = build_passive_diode({**entry, "_mpn": mpn}, params).components[0]
    by_name = {pin.name: str(pin.number) for pin in component.pins}
    assert component.pin_nets == {by_name["A"]: "NODE_A", by_name["K"]: "NODE_K"}
    # KiCad convention for two-terminal polar footprints: pad 1 is the cathode.
    assert by_name == {"K": "1", "A": "2"}


def test_builder_takes_polarity_from_part_data_not_from_pin_letters():
    data = {
        "topology": "diode",
        "footprint": "Diode_SMD:D_SOD-123",
        "pins": [
            {"number": "1", "name": "CATHODE", "type": "passive", "side": "L"},
            {"number": "2", "name": "ANODE", "type": "passive", "side": "R"},
        ],
        "pin_roles": {"anode": "2", "cathode": "1"},
    }
    params = {"ic": "GENERIC_DIODE", "anode_net": "IN", "cathode_net": "OUT"}
    component = build_passive_diode(data, params).components[0]
    assert component.pin_nets == {"2": "IN", "1": "OUT"}


def test_builder_fails_closed_when_polarity_is_not_in_the_part_data():
    data = {
        "topology": "diode",
        "pins": [
            {"number": "1", "name": "P1", "type": "passive", "side": "L"},
            {"number": "2", "name": "P2", "type": "passive", "side": "R"},
        ],
    }
    with pytest.raises(ValueError, match="does not identify the anode pin"):
        build_passive_diode(data, {"ic": "UNLABELLED", "anode_net": "IN", "cathode_net": "OUT"})
