"""Canonical specs keep component pin overrides; validation sees project footprints."""

from __future__ import annotations

import json
from pathlib import Path

from circuit_weaver.design_ir import design_ir_to_spec, normalize_design_spec
from circuit_weaver.dispatcher import _load_spec_file, spec_to_yaml_text, validate_design

PART = {
    "mpn": "CWTEST_PROJECT_FP_PART",
    "ref_prefix": "U",
    "value": "Project footprint part",
    "category": "sensor",
    "footprint": "CWTEST_LIB:CWTEST_FP",
    "pins": [
        {"number": "1", "name": "VDD", "electrical_type": "power_in", "side": "L"},
        {"number": "2", "name": "GND", "electrical_type": "power_in", "side": "L"},
        {"number": "3", "name": "OUT", "electrical_type": "passive", "side": "R"},
    ],
}

FOOTPRINT = """(footprint "CWTEST_FP" (version 20240108) (generator "test") (layer "F.Cu") (attr smd)
  (pad "1" smd rect (at -1 0) (size 0.6 0.6) (layers "F.Cu" "F.Mask" "F.Paste"))
  (pad "2" smd rect (at 0 0) (size 0.6 0.6) (layers "F.Cu" "F.Mask" "F.Paste"))
  (pad "3" smd rect (at 1 0) (size 0.6 0.6) (layers "F.Cu" "F.Mask" "F.Paste"))
)
"""


def _spec() -> dict:
    return {
        "project": "CW_Test_Footprints",
        "auto_repair": False,
        "sensors": [
            {
                "ic": PART["mpn"],
                "ref": "U1",
                "pin_nets_extra": {"3": "SENSE_OUT"},
                "power_pins_extra": {"1": "VDD_3P3", "2": "GND"},
                "no_connects": [],
            }
        ],
    }


def _codes(report) -> list[str]:
    return [m["code"] for msgs in report.to_dict()["categories"].values() for m in msgs]


def test_canonical_spec_round_trips_component_pin_overrides() -> None:
    first = normalize_design_spec(_spec())
    canonical = design_ir_to_spec(first)
    again = normalize_design_spec(canonical)

    (block,) = [b for b in again.blocks if b.ref == "U1"]
    assert block.params["pin_nets_extra"] == {"3": "SENSE_OUT"}
    assert block.params["power_pins_extra"] == {"1": "VDD_3P3", "2": "GND"}
    assert canonical == design_ir_to_spec(again), "canonical form must be a fixed point"


def test_validation_resolves_footprints_from_project_fp_lib_table(tmp_path: Path, monkeypatch) -> None:
    # Run as a machine without KiCad (CI): no system roots, no global tables.
    # Project libraries must still be searched and still be authoritative.
    from circuit_weaver import footprint_lib

    monkeypatch.setattr(footprint_lib, "_KICAD_FOOTPRINT_PATHS", {})
    monkeypatch.setattr(footprint_lib, "_global_library_table_entries", lambda *_a, **_k: {})
    for name in ("KICAD_FOOTPRINT_DIR", "KICAD10_FOOTPRINT_DIR", "KICAD9_FOOTPRINT_DIR", "KICAD8_FOOTPRINT_DIR"):
        monkeypatch.delenv(name, raising=False)

    project = tmp_path / "proj"
    (project / "CWTEST_LIB.pretty").mkdir(parents=True)
    (project / "CWTEST_LIB.pretty" / "CWTEST_FP.kicad_mod").write_text(FOOTPRINT, encoding="utf-8")
    (project / "fp-lib-table").write_text(
        '(fp_lib_table (version 7) (lib (name "CWTEST_LIB") (type "KiCad") '
        '(uri "${KIPRJMOD}/CWTEST_LIB.pretty") (options "") (descr "")))\n',
        encoding="utf-8",
    )
    (project / "components.json").write_text(json.dumps([PART]), encoding="utf-8")
    spec_path = project / "design.yaml"
    spec_path.write_text(spec_to_yaml_text(_spec()), encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    report = validate_design(
        _load_spec_file(spec_path), check_determinism=False, use_kicad=False, check_native_export=False
    )

    assert "unresolved-component" not in _codes(report)
    assert "footprint-library-missing" not in _codes(report)

    # A footprint missing from a library the project table names is reported,
    # even with no system KiCad libraries to search.
    (project / "CWTEST_LIB.pretty" / "CWTEST_FP.kicad_mod").unlink()
    report = validate_design(
        _load_spec_file(spec_path), check_determinism=False, use_kicad=False, check_native_export=False
    )
    assert "footprint-library-missing" in _codes(report)
