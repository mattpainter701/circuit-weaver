"""Regression coverage for three plug-in-board gaps.

1. Project-local ``components_db`` parts must resolve during validate/generate
   (they were dropped by the DesignIR -> engine-spec round trip).
2. A failing final KiCad ERC must leave its violations behind.
3. A design may declare pull-ups that another board provides
   (``external_pullups``), and that declaration is itself validated.

The fixture is a tiny plug-in I2C module: a 4-pin board connector that
receives power and the bus from a host, plus one I2C sensor. Both parts exist
only in the project's own ``components.json``.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from circuit_weaver import erc_runner
from circuit_weaver.component_db import BUILTIN_REGISTRY
from circuit_weaver.design_ir import design_ir_to_spec, normalize_design_spec
from circuit_weaver.design_loader import compile_design_ir
from circuit_weaver.dispatcher import (
    ERC_REPORT_FILENAME,
    REJECTED_OUTPUT_DIR,
    KiCadVerificationError,
    _load_spec_file,
    generate_artifacts,
    spec_to_yaml_text,
    validate_design,
)
from circuit_weaver.project_spec import resolve_components_db_path

HEADER = "CWTEST_MODULE_HEADER_4P"
SENSOR = "CWTEST_I2C_SENSOR_4P"

PARTS = [
    {
        "mpn": HEADER,
        "ref_prefix": "J",
        "value": "Module header",
        "category": "connector",
        "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        "pins": [
            {"number": "1", "name": "VDD", "electrical_type": "power_out", "side": "L"},
            {"number": "2", "name": "GND", "electrical_type": "power_in", "side": "L"},
            {"number": "3", "name": "SCL", "electrical_type": "passive", "side": "L"},
            {"number": "4", "name": "SDA", "electrical_type": "passive", "side": "L"},
        ],
    },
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
        "bypass_caps": [
            {"pin": "1", "net": "VDD_3P3", "gnd_net": "GND", "value": "100nF",
             "footprint": "Capacitor_SMD:C_0402_1005Metric"}
        ],
    },
]

PULLUPS = [{"nets": ["SMB_SCL", "SMB_SDA"], "provided_by": "Host board", "rail": "VDD_3P3"}]


def _spec(components_db: str | None = "parts/components.json", **extra) -> dict:
    spec = {
        "project": "CW_Test_Module",
        "auto_repair": False,
        "connectors": [
            {
                "ic": HEADER,
                "ref": "J1",
                "pin_nets_extra": {"3": "SMB_SCL", "4": "SMB_SDA"},
                "power_pins_extra": {"1": "VDD_3P3", "2": "GND"},
            }
        ],
        "sensors": [
            {
                "ic": SENSOR,
                "ref": "U1",
                "pin_nets_extra": {"3": "SMB_SCL", "4": "SMB_SDA"},
                "power_pins_extra": {"1": "VDD_3P3", "2": "GND"},
            }
        ],
    }
    if components_db is not None:
        spec["components_db"] = components_db
    spec.update(extra)
    return spec


def _write_project(root: Path, spec: dict, parts_rel: str = "parts/components.json") -> Path:
    parts = root / parts_rel
    parts.parent.mkdir(parents=True, exist_ok=True)
    parts.write_text(json.dumps(PARTS), encoding="utf-8")
    spec_path = root / "design.yaml"
    spec_path.write_text(spec_to_yaml_text(spec), encoding="utf-8")
    return spec_path


def _codes(report, category: str | None = None) -> list[str]:
    data = report.to_dict() if hasattr(report, "to_dict") else report
    cats = data["categories"]
    names = [category] if category else list(cats)
    return [m["code"] for name in names for m in cats[name]]


def _validate(spec: dict):
    return validate_design(spec, check_determinism=False, use_kicad=False, check_native_export=False)


@pytest.fixture
def elsewhere(tmp_path, monkeypatch):
    """Run from an unrelated working directory, as an agent usually does."""
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.chdir(other)
    return other


# --------------------------------------------------------------------------
# 1. components_db
# --------------------------------------------------------------------------


def test_relative_components_db_resolves_against_spec_directory(tmp_path, elsewhere):
    spec_path = _write_project(tmp_path / "proj", _spec(external_pullups=PULLUPS))

    report = _validate(_load_spec_file(spec_path))

    assert "unresolved-component" not in _codes(report), "project parts became stubs"
    assert report.valid


def test_sibling_components_json_is_used_without_declaration(tmp_path, elsewhere):
    spec_path = _write_project(
        tmp_path / "proj", _spec(components_db=None, external_pullups=PULLUPS), parts_rel="components.json"
    )

    report = _validate(_load_spec_file(spec_path))

    assert "unresolved-component" not in _codes(report)


def test_cwd_relative_components_db_still_works(tmp_path, monkeypatch):
    # Historical behaviour: a path written relative to the repository root.
    root = tmp_path / "repo"
    _write_project(root / "designs" / "mod", _spec(), parts_rel="parts/components.json")
    monkeypatch.chdir(root)
    spec = _load_spec_file(root / "designs" / "mod" / "design.yaml")
    spec["components_db"] = "designs/mod/parts/components.json"

    assert "unresolved-component" not in _codes(_validate(spec))


def test_missing_components_db_fails_closed(tmp_path, elsewhere):
    spec_path = _write_project(tmp_path / "proj", _spec(components_db="parts/nope.json"))

    with pytest.raises(FileNotFoundError, match="nope.json"):
        _validate(_load_spec_file(spec_path))
    with pytest.raises(FileNotFoundError):
        resolve_components_db_path("parts/nope.json", spec_path)


def test_project_parts_do_not_leak_into_builtin_registry(tmp_path, elsewhere):
    spec_path = _write_project(tmp_path / "proj", _spec())
    compile_design_ir(_load_spec_file(spec_path), use_kicad=False)

    assert BUILTIN_REGISTRY.get(SENSOR) is None
    assert BUILTIN_REGISTRY.get(HEADER) is None


def test_source_path_is_runtime_only(tmp_path, elsewhere):
    spec = _load_spec_file(_write_project(tmp_path / "proj", _spec(external_pullups=PULLUPS)))
    assert spec["_source_path"]

    canonical = design_ir_to_spec(normalize_design_spec(spec))

    assert canonical["components_db"] == "parts/components.json"
    assert canonical["external_pullups"] == PULLUPS
    assert "_source_path" not in canonical
    assert "_source_path" not in spec_to_yaml_text(spec)


# --------------------------------------------------------------------------
# 2. ERC evidence on failure
# --------------------------------------------------------------------------


def _fake_erc(errors: int):
    def run(root, *args, **kwargs):
        violations = [
            erc_runner.ErcViolation(
                type="pin_to_pin",
                description="Pins of type Power output and Power output are connected",
                severity="error",
                items=[{"description": f"Symbol J1 Pin {n}"}],
            )
            for n in range(errors)
        ]
        return erc_runner.ErcResult(status="ok", schematic=str(root), errors=errors, violations=violations)

    return run


def test_failed_erc_keeps_violations_and_clears_on_success(tmp_path, elsewhere, monkeypatch):
    spec = _load_spec_file(_write_project(tmp_path / "proj", _spec(external_pullups=PULLUPS)))
    out = tmp_path / "out"

    monkeypatch.setattr(erc_runner, "run_erc", _fake_erc(2))
    with pytest.raises(KiCadVerificationError) as info:
        generate_artifacts(copy.deepcopy(spec), output_dir=out, export_svg=False)

    assert "pin_to_pin x2" in str(info.value)
    assert len(info.value.erc["violations"]) == 2
    report = json.loads((out / ERC_REPORT_FILENAME).read_text(encoding="utf-8"))
    assert report["errors"] == 2
    assert not Path(report["schematic"]).is_absolute(), "report must not point into the deleted staging dir"

    monkeypatch.setattr(erc_runner, "run_erc", _fake_erc(0))
    result = generate_artifacts(copy.deepcopy(spec), output_dir=out, export_svg=False)

    assert result["kicad_verified"] is True
    assert not (out / ERC_REPORT_FILENAME).exists(), "stale failure evidence survived a passing run"

    # The published canonical spec must resolve the same project parts.
    canonical = _load_spec_file(out / "canonical_spec.yaml")
    assert "unresolved-component" not in _codes(_validate(canonical))


SUPPLY_HEADER = "CWTEST_SUPPLY_HEADER_2P"
LOGIC_IC = "CWTEST_LOGIC_IC_4P"
UNDRIVEN_RAIL_PARTS = [
    {
        "mpn": SUPPLY_HEADER,
        "ref_prefix": "J",
        "value": "Header",
        "category": "connector",
        "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
        "pins": [
            {"number": "1", "name": "P1", "electrical_type": "passive", "side": "L"},
            {"number": "2", "name": "P2", "electrical_type": "passive", "side": "L"},
        ],
    },
    {
        "mpn": LOGIC_IC,
        "ref_prefix": "U",
        "value": "Logic IC",
        "category": "logic",
        "footprint": "Package_TO_SOT_SMD:SOT-23-6",
        "pins": [
            {"number": "1", "name": "VDD", "electrical_type": "power_in", "side": "L"},
            {"number": "2", "name": "GND", "electrical_type": "power_in", "side": "L"},
            {"number": "3", "name": "A", "electrical_type": "input", "side": "R"},
            {"number": "4", "name": "Y", "electrical_type": "output", "side": "R"},
        ],
    },
]


def _undriven_rail_project(root: Path, *, supply_key: str) -> dict:
    """One IC on rails fed from a passive header. As plain nets the rails have no driver."""
    spec = {
        "project": "CW_Test_Undriven_Rail",
        "auto_repair": False,
        "components_db": "parts/components.json",
        "connectors": [
            {"ic": SUPPLY_HEADER, "ref": "J1", supply_key: {"1": "VDD_3P3", "2": "GND"}},
            {"ic": SUPPLY_HEADER, "ref": "J2", "pin_nets_extra": {"1": "SIG_A", "2": "SIG_Y"}},
        ],
        "ics": [{"ic": LOGIC_IC, "ref": "U1", "pin_nets_extra": {"3": "SIG_A", "4": "SIG_Y"}}],
    }
    spec["ics"][0].setdefault(supply_key, {}).update({"1": "VDD_3P3", "2": "GND"})
    (root / "parts").mkdir(parents=True, exist_ok=True)
    (root / "parts" / "components.json").write_text(json.dumps(UNDRIVEN_RAIL_PARTS), encoding="utf-8")
    spec_path = root / "design.yaml"
    spec_path.write_text(spec_to_yaml_text(spec), encoding="utf-8")
    return _load_spec_file(spec_path)


@pytest.mark.skip_category("optional-tool")
def test_kicad_rejection_names_the_rail_and_keeps_the_schematic_to_open(tmp_path, elsewhere, monkeypatch, kicad_cli):
    monkeypatch.setattr(erc_runner, "_kicad_cli_path", lambda: Path(kicad_cli))
    out = tmp_path / "out"

    with pytest.raises(KiCadVerificationError) as info:
        generate_artifacts(
            _undriven_rail_project(tmp_path / "proj", supply_key="pin_nets_extra"), output_dir=out, export_svg=False
        )

    report = json.loads((out / ERC_REPORT_FILENAME).read_text(encoding="utf-8"))
    undriven = [row for row in report["violations"] if row["type"] == "power_pin_not_driven"]
    assert {row["net"] for row in undriven} == {"VDD_3P3", "GND"}
    assert all(row["sheet"].startswith("/") and row["sheet"] != "/" for row in undriven), "U1 is on a sub-sheet"
    # Fail closed: the output holds no schematic. The rejected one is kept apart and opens in KiCad.
    published = [path for path in out.rglob("*") if path.is_file() and ".circuit-weaver" not in path.parts]
    assert not [path.name for path in published if path.suffix in {".kicad_sch", ".kicad_pro"}]
    kept = out / report["rejected_schematic"]
    assert kept.parent == out / REJECTED_OUTPUT_DIR
    assert info.value.rejected_schematic == report["rejected_schematic"]
    reopened = erc_runner.run_erc(kept)
    assert reopened.status == "ok"
    assert sorted(v.net for v in reopened.violations if v.type == "power_pin_not_driven") == ["GND", "VDD_3P3"]

    # Declared as power pins the rails get their flag, and the rejection evidence is withdrawn.
    result = generate_artifacts(
        _undriven_rail_project(tmp_path / "proj", supply_key="power_pins_extra"), output_dir=out, export_svg=False
    )
    assert result["kicad_verified"] is True
    assert not (out / REJECTED_OUTPUT_DIR).exists()
    assert not (out / ERC_REPORT_FILENAME).exists()

    # Without its flags KiCad reports the hidden pin of a power symbol, which
    # no netlist lists. That item carried only "#PWR…" and a coordinate.
    unflagged = tmp_path / "unflagged"
    unflagged.mkdir()
    for source in out.iterdir():
        if source.suffix not in {".kicad_sch", ".kicad_pro", ".kicad_sym"} and source.name != "sym-lib-table":
            continue
        text = source.read_text(encoding="utf-8")
        if source.suffix == ".kicad_sch":
            while (flag := re.search(r'\(symbol\s*\(lib_id\s+"[^"]*PWR_FLAG"\)', text)) is not None:
                text = text.replace(erc_runner._balanced_block(text, flag.start()), "", 1)
        (unflagged / source.name).write_text(text, encoding="utf-8")
    hidden = [
        violation
        for violation in erc_runner.run_erc(unflagged / Path(result["root_schematic"]).name).violations
        if any("#PWR" in str(item.get("description")) for item in violation.items)
    ]
    assert hidden, "KiCad should report the undriven power-symbol pins"
    assert {violation.net for violation in hidden} <= {"VDD_3P3", "GND"}
    assert all(violation.sheet for violation in hidden)


def test_mcp_generate_reports_erc_violations(tmp_path, elsewhere, monkeypatch):
    from circuit_weaver.mcp_server import _generate_artifacts_tool

    _write_project(tmp_path / "proj", _spec())
    spec = _spec(components_db=str(tmp_path / "proj" / "parts" / "components.json"), external_pullups=PULLUPS)
    monkeypatch.setattr(erc_runner, "run_erc", _fake_erc(1))

    payload = json.loads(_generate_artifacts_tool(json.dumps(spec), str(tmp_path / "mcp_out")))

    assert payload["status"] == "error"
    assert payload["error"]["code"] == "kicad_erc_failed"
    assert payload["error"]["erc"]["violations"][0]["type"] == "pin_to_pin"


# --------------------------------------------------------------------------
# 3. external_pullups
# --------------------------------------------------------------------------


def test_host_bus_without_declaration_still_requires_pullups(tmp_path, elsewhere):
    report = _validate(_load_spec_file(_write_project(tmp_path / "proj", _spec())))

    assert "i2c-missing-pullup" in _codes(report)
    assert not report.valid


def test_declared_external_pullups_pass_and_are_reported(tmp_path, elsewhere):
    report = _validate(_load_spec_file(_write_project(tmp_path / "proj", _spec(external_pullups=PULLUPS))))

    assert "i2c-missing-pullup" not in _codes(report)
    declared = [m for m in report.to_dict()["categories"]["electrical"] if m["code"] == "external-pullup-declared"]
    assert {m["subject"] for m in declared} == {"SMB_SCL", "SMB_SDA"}
    assert all(m["level"] == "info" and "Host board" in m["message"] for m in declared)
    assert report.valid


def test_external_pullup_must_leave_the_board(tmp_path, elsewhere):
    spec = _spec(external_pullups=PULLUPS)
    spec["connectors"][0]["pin_nets_extra"] = {"4": "SMB_SDA"}  # SCL no longer reaches the connector
    spec["connectors"][0]["no_connects"] = ["3"]

    codes = _codes(_validate(_load_spec_file(_write_project(tmp_path / "proj", spec))))

    assert "external-pullup-not-at-boundary" in codes


def test_external_pullup_unknown_net_is_an_error(tmp_path, elsewhere):
    pullups = [{"nets": ["SMB_SCL", "SMB_SDA", "SMB_TYPO"], "provided_by": "Host board"}]
    report = _validate(_load_spec_file(_write_project(tmp_path / "proj", _spec(external_pullups=pullups))))

    assert "external-pullup-unknown-net" in _codes(report)
    assert not report.valid


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"nets": ["SMB_SCL"]}, "provided_by"),
        ({"nets": [], "provided_by": "Host"}, "at least one"),
        ({"nets": ["SMB_SCL"], "provided_by": "Host", "value": "2k2"}, "unknown key"),
    ],
)
def test_malformed_declarations_are_rejected(entry, message):
    with pytest.raises(ValueError, match=message):
        normalize_design_spec(_spec(external_pullups=[entry]))


def test_auto_repair_does_not_add_pullups_for_external_nets(tmp_path, elsewhere):
    base = _spec(auto_repair=True)
    plain = compile_design_ir(_load_spec_file(_write_project(tmp_path / "a", base)), use_kicad=False)
    declared = compile_design_ir(
        _load_spec_file(_write_project(tmp_path / "b", _spec(auto_repair=True, external_pullups=PULLUPS))),
        use_kicad=False,
    )

    def i2c_repairs(compiled):
        kinds = [a.get("kind") if isinstance(a, dict) else a.kind for a in compiled.repair_actions]
        return [kind for kind in kinds if kind == "i2c_pullups"]

    assert i2c_repairs(plain), "fixture should trigger the synthesized pull-up repair when nothing is declared"
    assert not i2c_repairs(declared)
