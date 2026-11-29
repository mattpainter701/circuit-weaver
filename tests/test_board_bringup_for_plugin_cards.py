"""Regression coverage for taking a plug-in card (card-edge board) to a placed PCB.

Found while laying out a DDR5 UDIMM:
1. generated KiCad projects did not carry the design's own footprint
   libraries or custom DRC rules, so build-pcb could not resolve them;
2. build-pcb seeded every footprint 5 mm from the edge, so a card-edge
   connector (wider than the board minus 10 mm) could never be built;
3. the placer applied edge clearance to every side of every part, so card-edge
   fingers could never sit on the contact edge;
4. place-pcb re-allocated designators without the generated manifest, so a
   board annotated from the generated schematic no longer matched its design.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from circuit_weaver import erc_runner
from circuit_weaver.dispatcher import _load_spec_file, generate_artifacts, spec_to_yaml_text, validate_design
from circuit_weaver.placement_optimizer import (
    ComponentPlacement,
    PlacementConfig,
    _build_constraint_plan,
    _inside_board,
)

PART = {
    "mpn": "CWTEST_CARD_PART",
    "ref_prefix": "U",
    "value": "Card part",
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
RULES = '(version 1)\n(rule "fine" (constraint clearance (min 0.1mm)))\n'


def _project(root: Path, *, rules: int = 1) -> Path:
    (root / "CWTEST_LIB.pretty").mkdir(parents=True)
    (root / "CWTEST_LIB.pretty" / "CWTEST_FP.kicad_mod").write_text(FOOTPRINT, encoding="utf-8")
    (root / "fp-lib-table").write_text(
        '(fp_lib_table (version 7) (lib (name "CWTEST_LIB") (type "KiCad") '
        '(uri "${KIPRJMOD}/CWTEST_LIB.pretty") (options "") (descr "test lib")))\n',
        encoding="utf-8",
    )
    for index in range(rules):
        (root / f"rules{index}.kicad_dru").write_text(RULES, encoding="utf-8")
    (root / "components.json").write_text(json.dumps([PART]), encoding="utf-8")
    spec = {
        "project": "CW_Card",
        "auto_repair": False,
        "sensors": [{"ic": PART["mpn"], "ref": "U1", "pin_nets_extra": {"3": "SENSE_OUT"},
                     "power_pins_extra": {"1": "VDD_3P3", "2": "GND"}}],
        "passives": [{"ref": "R1", "value": "10k", "footprint": "Resistor_SMD:R_0402_1005Metric",
                      "pin_nets_extra": {"1": "SENSE_OUT", "2": "GND"}}],
    }
    path = root / "design.yaml"
    path.write_text(spec_to_yaml_text(spec), encoding="utf-8")
    return path


@pytest.fixture
def quiet_erc(monkeypatch):
    monkeypatch.setattr(
        erc_runner, "run_erc", lambda root, *a, **k: erc_runner.ErcResult(status="ok", schematic=str(root))
    )


# 1. vendored footprint libraries and design rules ---------------------------------


def test_generated_project_carries_design_footprints_and_rules(tmp_path, quiet_erc, monkeypatch):
    spec_path = _project(tmp_path / "proj")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "proj" / "output"

    generate_artifacts(_load_spec_file(spec_path), output_dir=out, export_svg=False)

    table = (out / "fp-lib-table").read_text(encoding="utf-8")
    assert '(uri "${KIPRJMOD}/CWTEST_LIB.pretty")' in table, "library must be vendored inside the project"
    assert (out / "CWTEST_LIB.pretty" / "CWTEST_FP.kicad_mod").read_text(encoding="utf-8") == FOOTPRINT
    assert (out / "CW_Card.kicad_dru").read_text(encoding="utf-8") == RULES


def test_ambiguous_design_rules_fail_closed(tmp_path, quiet_erc, monkeypatch):
    spec_path = _project(tmp_path / "proj", rules=2)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError):
        generate_artifacts(_load_spec_file(spec_path), output_dir=tmp_path / "proj" / "output", export_svg=False)

    # Validation's trial generation reports the cause, so the refusal is explainable.
    report = validate_design(
        _load_spec_file(spec_path), check_determinism=False, use_kicad=False, check_native_export=False
    )
    messages = [m["message"] for msgs in report.to_dict()["categories"].values() for m in msgs]
    assert any("Ambiguous design rules" in m for m in messages)


# 2. build-pcb seed margin ---------------------------------------------------------


class _Geometry(SimpleNamespace):
    pass


class _Library:
    def __init__(self, sizes):
        self.sizes = sizes

    def geometry(self, footprint):
        w, h = self.sizes[footprint]
        return _Geometry(width_mm=w, height_mm=h, center_x_mm=0.0, center_y_mm=0.0,
                         source="footprint_file", confidence="verified")


def test_seed_edge_margin_is_explicit_and_lets_card_edges_fit():
    from circuit_weaver.schematic_pcb import _pack_components, _SeedPackingFailure

    library = _Library({"edge": (127.9, 3.4), "chip": (8.0, 11.0)})
    components = [{"reference": "J1", "footprint": "edge"}, {"reference": "U1", "footprint": "chip"}]

    with pytest.raises(_SeedPackingFailure):
        _pack_components(copy.deepcopy(components), 133.35, 31.25, library)  # default 5 mm border

    result = _pack_components(copy.deepcopy(components), 133.35, 31.25, library, edge_margin_mm=0.5)
    assert result["status"] == "placed"
    assert result["edge_margin_mm"] == 0.5


# 3. flush_edge in the placer --------------------------------------------------------


def test_flush_edge_waives_clearance_on_that_side_only():
    config = PlacementConfig(board_width_mm=133.35, board_height_mm=31.25, edge_clearance_mm=1.0)
    fingers = ComponentPlacement(ref="J1", x=66.0, y=31.25 - 1.6, width=127.9, height=3.2)

    assert not _inside_board(fingers, config)
    fingers.flush_edge = "bottom"
    assert _inside_board(fingers, config)

    # The other three sides keep their clearance.
    fingers.x = 127.9 / 2 + 0.2
    assert not _inside_board(fingers, config)
    fingers.flush_edge = "top"
    fingers.x = 66.0
    assert not _inside_board(fingers, config)


def test_flush_edge_constraint_is_parsed_and_validated():
    from circuit_weaver.component_db import ComponentDef

    comps = [ComponentDef(mpn="EDGE", source_ref="J1", ref_prefix="J", category="connector")]
    config = PlacementConfig(board_width_mm=133.35, board_height_mm=31.25)
    _, plan = _build_constraint_plan(comps, config, [
        {"kind": "placement", "target": "J1", "x_mm": 66.0, "y_mm": 29.7, "flush_edge": "bottom"},
    ])
    assert plan.flush == {"J1": "bottom"}

    _, bad = _build_constraint_plan(comps, config, [
        {"kind": "placement", "target": "J1", "x_mm": 66.0, "y_mm": 29.7, "flush_edge": "sideways"},
    ])
    assert bad.flush == {}
    assert any("flush_edge" in item["reason"] for item in bad.unsupported)


# 4. place-pcb binds design intent to the generated manifest ------------------------


def test_design_intent_reuses_the_generated_manifest(tmp_path, quiet_erc, monkeypatch):
    from circuit_weaver.design_loader import compile_design_ir
    from circuit_weaver.pcb_layout import _generated_assembly_manifest

    spec_path = _project(tmp_path / "proj")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "proj" / "output"
    generate_artifacts(_load_spec_file(spec_path), output_dir=out, export_svg=False)
    generated = json.loads((out / "assembly_manifest.json").read_text(encoding="utf-8"))

    spec = _load_spec_file(spec_path)
    rebuilt = _generated_assembly_manifest(spec, compile_design_ir(spec, enrich_parts=False).components)
    assert rebuilt is not None
    assert [i.reference for i in rebuilt.items] == [i["reference"] for i in generated["items"]]

    # A manifest that no longer matches its recorded hash is not trusted.
    (out / "assembly_manifest.json").write_text(json.dumps({**generated, "item_count": 0}), encoding="utf-8")
    assert _generated_assembly_manifest(spec, compile_design_ir(spec, enrich_parts=False).components) is None
