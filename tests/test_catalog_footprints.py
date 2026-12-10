"""Every catalog part must name a KiCad library footprint its pins fit.

The board build binds a part by its ``Library:Name`` footprint and requires
the symbol pin numbers to equal the footprint pad numbers. A catalog entry that
breaks either rule validates with a warning and then stops the build.

The allow-lists below record the entries that already broke a rule when these
checks were added. They only shrink: fix the part data, then remove the entry.
"""

from __future__ import annotations

import json
import os
import re
from importlib.resources import files

import pytest

from circuit_weaver.component_db import BUILTIN_REGISTRY
from circuit_weaver.footprint_lib import KiCadFootprintLibrary
from circuit_weaver.schematic_pcb import _footprint_pad_records
from circuit_weaver.subcircuits.power_mux import PowerMuxTemplate
from circuit_weaver.subcircuits.usb_c_connector import USBCConnectorTemplate

_LIBRARY_QUALIFIED = re.compile(r"[^:/\\\s]+:[^:/\\]+")

# Entries that stand for a group of passives and have no package of their own.
_NO_FOOTPRINT = {
    "bus_interface.json:PULLUPS_ONLY",
    "bus_interface.json:RESISTORS_ONLY",
}

# 23 entries whose footprint is a bare package name with no library.
_KNOWN_UNQUALIFIED = {
    "amplifier.json:PAM8302AASCR",
    "amplifier.json:MAX98357AETE+T",
    "connector.json:USB4125-GF-A",
    "linear_regulator.json:TLV75518",
    "linear_regulator.json:LM2776",
    "linear_regulator.json:ICL7660",
    "linear_regulator.json:MCP73831T-2ACI/OT",
    "linear_regulator.json:TP4056",
    "misc.json:SSD1306",
    "misc.json:ST7789V",
    "misc.json:ESP32-S3-WROOM-1",
    "misc.json:nRF52840-MODULE",
    "misc.json:LTC4357CMS8",
    "misc.json:BQ27441-G1A",
    "misc.json:KSZ9031",
    "misc.json:DP83867",
    "misc.json:CYUSB3014",
    "misc.json:USB2514B",
    "oscillator.json:SI5351A",
    "switching_regulator.json:AP62300",
    "switching_regulator.json:TPS62088",
    "switching_regulator.json:TPS61230A",
    "switching_regulator.json:MT3608",
}

# 22 entries in Library:Name form that the KiCad 10.0 standard libraries do not
# satisfy: 14 name a footprint the libraries do not hold, 8 have pin numbers
# that differ from the footprint's pad numbers.
_KNOWN_LIBRARY_MISMATCHES = {
    # Footprint not in the standard libraries.
    "connector.json:USB_A_4P",
    "connector.json:E72-2G4M20S1E",
    "connector.json:EKMB1303111",
    "custom.json:SJ-3523-SMT-TR",
    "custom.json:SS12D00G4",
    "custom.json:TL3342F160QG",
    "misc.json:DRV8833",
    "misc.json:BME688",
    "oscillator.json:ABM8G",
    "switching_regulator.json:TPS63020",
    "switching_regulator.json:TPS63000",
    "builtin:RT6150A",
    "builtin:TPS63020DSJR",
    "builtin:W25Q128JVSIQ",
    # Pin numbers differ from pad numbers.
    "misc.json:RP2040",
    "builtin:AP2112K-3.3TRG1",
    "builtin:ATmega328P-AU",
    "builtin:JTAG-14PIN",
    "builtin:MPU6050",
    "builtin:RJ45-MAGJACK",
    "builtin:RP2040",
    "builtin:microSD-slot",
}


def _catalog() -> dict[str, tuple[str, set[str]]]:
    """Return ``store:part -> (footprint, pin numbers)`` for both part stores.

    The JSON files are read as shipped, not through the loader, so a user's own
    overlay cannot change what is checked.
    """
    entries: dict[str, tuple[str, set[str]]] = {}
    data_dir = files("circuit_weaver").joinpath("ic_data")
    for item in sorted(data_dir.iterdir(), key=lambda entry: entry.name):
        if not item.name.endswith(".json"):
            continue
        for part, entry in json.loads(item.read_text(encoding="utf-8")).items():
            if isinstance(entry, dict) and isinstance(entry.get("pins"), list):
                entries[f"{item.name}:{part}"] = (
                    str(entry.get("footprint") or ""),
                    {str(pin["number"]) for pin in entry["pins"]},
                )
    for part in BUILTIN_REGISTRY.all_mpns():
        component = BUILTIN_REGISTRY.get(part)
        assert component is not None
        entries[f"builtin:{part}"] = (component.footprint, {pin.number for pin in component.pins})
    return entries


def test_every_catalog_footprint_names_its_library():
    catalog = _catalog()
    assert len(catalog) > 100
    without = {part for part, (footprint, _pins) in catalog.items() if not footprint}
    unqualified = {
        part for part, (footprint, _pins) in catalog.items()
        if footprint and not _LIBRARY_QUALIFIED.fullmatch(footprint)
    }
    assert without == _NO_FOOTPRINT
    assert len(_KNOWN_UNQUALIFIED) == 23
    assert unqualified - _KNOWN_UNQUALIFIED == set(), "new catalog footprint without a Library:Name form"
    assert _KNOWN_UNQUALIFIED - unqualified == set(), "fixed entries must leave the allow-list"


def test_allow_lists_name_only_catalog_parts():
    catalog = _catalog()
    assert len(_KNOWN_LIBRARY_MISMATCHES) == 22
    assert (_NO_FOOTPRINT | _KNOWN_UNQUALIFIED | _KNOWN_LIBRARY_MISMATCHES) <= set(catalog)
    assert not _KNOWN_UNQUALIFIED & _KNOWN_LIBRARY_MISMATCHES


@pytest.mark.parametrize("part,footprint,pins", [
    (
        "misc.json:TPS2113ADRBR",
        "Package_SON:VSON-8-1EP_3x3mm_P0.65mm_EP1.65x2.4mm",
        set("123456789"),
    ),
    (
        "connector.json:USB_C_SIMPLE",
        "Connector_USB:USB_C_Receptacle_GCT_USB4085",
        {"A1", "A4", "A5", "A6", "A7", "A8", "A9", "A12",
         "B1", "B4", "B5", "B6", "B7", "B8", "B9", "B12", "SH"},
    ),
])
def test_power_mux_and_usb_c_parts_bind_library_footprints(part, footprint, pins):
    assert _catalog()[part] == (footprint, pins)
    assert part not in _KNOWN_UNQUALIFIED | _KNOWN_LIBRARY_MISMATCHES


@pytest.mark.parametrize("template,params,grounded", [
    (PowerMuxTemplate(), {"ic": "TPS2113ADRBR"}, "9"),
    (USBCConnectorTemplate(), {"ic": "USB_C_SIMPLE"}, "SH"),
])
def test_template_accounts_for_every_pin_of_the_bound_footprint(template, params, grounded):
    """A pad added for the footprint must be wired by the template, from data."""
    component = template.generate(params).components[0]
    numbers = {pin.number for pin in component.pins}
    handled = set(component.pin_nets) | set(component.power_pins) | set(component.explicit_no_connects)
    assert handled == numbers
    assert component.power_pins[grounded] == "GND"


def test_usb_c_receptacle_pairs_both_orientations_of_the_data_lines():
    component = USBCConnectorTemplate().generate({"ic": "USB_C_SIMPLE"}).components[0]
    assert component.pin_nets["A6"] == component.pin_nets["B6"] == "USB_DP"
    assert component.pin_nets["A7"] == component.pin_nets["B7"] == "USB_DN"
    assert component.explicit_no_connects == {"A8", "B8"}


def _kicad_10_library() -> KiCadFootprintLibrary:
    library = KiCadFootprintLibrary()
    sentinel = library.resolve("Resistor_SMD:R_0402_1005Metric") if library.roots else None
    if sentinel is None:
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail("Catalog footprint checks require KiCad standard footprint libraries")
        pytest.skip("Catalog footprint checks require KiCad standard footprint libraries")
    file_format = re.search(r"\(version (\d{8})\)", sentinel.read_text(encoding="utf-8"))
    if file_format is None or int(file_format.group(1)) < 20250101:
        # Pad names differ between library generations (KiCad 8 and 9 files
        # carry a 2024 format date). The allow-list was reviewed against the
        # KiCad 10 libraries only.
        pytest.skip("Catalog footprint allow-list was reviewed against KiCad 10 libraries")
    return library


@pytest.mark.skip_category("optional-tool")
def test_catalog_footprints_resolve_and_their_pads_equal_the_pins():
    library = _kicad_10_library()
    problems = {}
    for part, (footprint, pins) in sorted(_catalog().items()):
        if part in _NO_FOOTPRINT | _KNOWN_UNQUALIFIED | _KNOWN_LIBRARY_MISMATCHES:
            continue
        path = library.resolve(footprint)
        if path is None:
            problems[part] = f"{footprint} is not in the KiCad libraries"
            continue
        pads = {
            record["number"]
            for record in _footprint_pad_records(path.read_text(encoding="utf-8"))
            if record["number"]
        }
        if pads != pins:
            problems[part] = (
                f"{footprint}: pins without a pad {sorted(pins - pads)}, pads without a pin {sorted(pads - pins)}"
            )
    assert problems == {}
