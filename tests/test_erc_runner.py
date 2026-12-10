"""Tests for erc_runner.py — Task 118."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from circuit_weaver.erc_runner import (
    ErcResult,
    ErcViolation,
    _classify_severity,
    _parse_erc_json,
    run_erc,
)

# ---------------------------------------------------------------------------
# _classify_severity
# ---------------------------------------------------------------------------


def test_classify_severity_error_string():
    assert _classify_severity("unknown_type", "error") == "error"


def test_classify_severity_warning_string():
    assert _classify_severity("unknown_type", "warning") == "warning"


def test_classify_severity_known_error_type_overrides_warning():
    """Known error types should be promoted to 'error' even if kicad-cli says 'warning'."""
    assert _classify_severity("pin_not_connected", "warning") == "error"
    assert _classify_severity("missing_power_flag", "warning") == "error"


def test_classify_severity_unknown_type_stays_warning():
    assert _classify_severity("some_informational_note", "warning") == "warning"


# ---------------------------------------------------------------------------
# _parse_erc_json
# ---------------------------------------------------------------------------


def test_parse_erc_json_clean():
    raw = {"violations": [], "coordinator": {"errors": 0, "warnings": 0}}
    result = _parse_erc_json(raw, "test.kicad_sch")
    assert result.status == "ok"
    assert result.errors == 0
    assert result.warnings == 0
    assert result.violations == []


def test_parse_erc_json_with_violations():
    raw = {
        "violations": [
            {
                "type": "pin_not_connected",
                "description": "Pin unconnected",
                "severity": "error",
                "items": [{"description": "U1 pin 3"}],
            },
            {
                "type": "simulation_hint",
                "description": "Informational note",
                "severity": "warning",
                "items": [],
            },
        ]
    }
    result = _parse_erc_json(raw, "board.kicad_sch")
    assert result.status == "ok"
    assert result.errors == 1
    assert result.warnings == 1
    assert len(result.violations) == 2
    assert result.violations[0].type == "pin_not_connected"
    assert result.violations[0].severity == "error"


def test_parse_erc_json_kicad_sheet_schema_flattens_all_sheets():
    """KiCad 8+ emits violations inside each entry in the ``sheets`` list."""
    raw = {
        "$schema": "https://schemas.kicad.org/erc.v1.json",
        "kicad_version": "10.0.4",
        "sheets": [
            {
                "path": "/",
                "uuid_path": "/root",
                "violations": [
                    {
                        "type": "pin_not_connected",
                        "description": "Pin unconnected",
                        "severity": "error",
                        "items": [{"description": "Symbol U1 pin 3"}],
                    }
                ],
            },
            {
                "path": "/Power/",
                "uuid_path": "/root/power",
                "violations": [
                    {
                        "type": "footprint_link_issues",
                        "description": "Footprint library is unavailable",
                        "severity": "warning",
                        "items": [],
                    }
                ],
            },
            {"path": "/Logic/", "uuid_path": "/root/logic", "violations": []},
        ],
    }

    result = _parse_erc_json(raw, "hierarchical.kicad_sch")

    assert result.status == "ok"
    assert result.errors == 1
    assert result.warnings == 1
    assert [violation.type for violation in result.violations] == [
        "pin_not_connected",
        "footprint_link_issues",
    ]


def test_parse_erc_json_empty_violations_key():
    raw = {}  # missing 'violations' key entirely
    result = _parse_erc_json(raw, "sch.kicad_sch")
    assert result.status == "ok"
    assert result.errors == 0


# ---------------------------------------------------------------------------
# run_erc — no KiCad CLI
# ---------------------------------------------------------------------------


def test_run_erc_missing_schematic(tmp_path):
    result = run_erc(tmp_path / "nonexistent.kicad_sch")
    assert result.status == "failed"
    assert "not found" in result.skip_reason.lower()


def test_run_erc_no_kicad_cli(tmp_path):
    sch = tmp_path / "test.kicad_sch"
    sch.write_text("(kicad_sch)")
    with patch("circuit_weaver.erc_runner._kicad_cli_path", return_value=None):
        result = run_erc(sch)
    assert result.status == "skipped"
    assert "KiCad CLI" in result.skip_reason or "not available" in result.skip_reason


# ---------------------------------------------------------------------------
# run_erc — mocked kicad-cli success
# ---------------------------------------------------------------------------


def test_run_erc_success(tmp_path):
    sch = tmp_path / "design.kicad_sch"
    sch.write_text("(kicad_sch)")

    erc_json = json.dumps(
        {
            "violations": [
                {
                    "type": "pin_not_connected",
                    "description": "Pin unconnected",
                    "severity": "error",
                    "items": [],
                }
            ]
        }
    )

    def fake_run(cmd, **kwargs):
        # Write ERC JSON to the --output path from the command
        out_idx = cmd.index("--output") + 1
        Path(cmd[out_idx]).write_text(erc_json, encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    fake_cli = tmp_path / "kicad-cli"
    with patch("circuit_weaver.erc_runner._kicad_cli_path", return_value=fake_cli):
        with patch("circuit_weaver.erc_runner.subprocess.run", side_effect=fake_run):
            result = run_erc(sch)

    assert result.status == "ok"
    assert result.errors == 1
    assert result.warnings == 0


def test_run_erc_nonzero_exit_fails_even_with_json_output(tmp_path):
    sch = tmp_path / "design.kicad_sch"
    sch.write_text("(kicad_sch)")

    def fake_run(cmd, **kwargs):
        out_idx = cmd.index("--output") + 1
        Path(cmd[out_idx]).write_text('{"sheets": []}', encoding="utf-8")
        return MagicMock(returncode=2, stdout="", stderr="Failed to load schematic")

    fake_cli = tmp_path / "kicad-cli"
    with patch("circuit_weaver.erc_runner._kicad_cli_path", return_value=fake_cli):
        with patch("circuit_weaver.erc_runner.subprocess.run", side_effect=fake_run):
            result = run_erc(sch)

    assert result.status == "failed"
    assert "exited 2" in result.skip_reason
    assert "Failed to load schematic" in result.skip_reason


# ---------------------------------------------------------------------------
# run_erc — mocked kicad-cli timeout
# ---------------------------------------------------------------------------


def test_run_erc_timeout(tmp_path):
    sch = tmp_path / "design.kicad_sch"
    sch.write_text("(kicad_sch)")
    fake_cli = tmp_path / "kicad-cli"

    with patch("circuit_weaver.erc_runner._kicad_cli_path", return_value=fake_cli):
        with patch(
            "circuit_weaver.erc_runner.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="kicad-cli", timeout=60),
        ):
            result = run_erc(sch)

    assert result.status == "failed"
    assert "timed out" in result.skip_reason.lower()


# ---------------------------------------------------------------------------
# ErcResult.to_dict
# ---------------------------------------------------------------------------


def test_erc_result_to_dict_roundtrip():
    result = ErcResult(
        status="ok",
        schematic="board.kicad_sch",
        errors=1,
        warnings=2,
        violations=[ErcViolation(type="pin_not_connected", description="desc", severity="error")],
    )
    d = result.to_dict()
    assert d["status"] == "ok"
    assert d["errors"] == 1
    assert d["warnings"] == 2
    assert len(d["violations"]) == 1
    assert d["violations"][0]["type"] == "pin_not_connected"


# ---------------------------------------------------------------------------
# Violation location: sheet and net
# ---------------------------------------------------------------------------


def test_parse_erc_json_keeps_the_sheet_of_each_violation():
    raw = {
        "sheets": [
            {"path": "/", "violations": [{"type": "pin_not_connected", "severity": "error", "items": []}]},
            {"path": "/Power/", "violations": [{"type": "power_pin_not_driven", "severity": "error", "items": []}]},
        ]
    }

    result = _parse_erc_json(raw, "hierarchical.kicad_sch")

    assert [(violation.type, violation.sheet) for violation in result.violations] == [
        ("pin_not_connected", "/"),
        ("power_pin_not_driven", "/Power/"),
    ]
    assert [row["sheet"] for row in result.to_dict()["violations"]] == ["/", "/Power/"]
    # The legacy flat schema names no sheet.
    flat = _parse_erc_json({"violations": [{"type": "pin_not_connected", "severity": "error"}]}, "flat.kicad_sch")
    assert flat.to_dict()["violations"][0]["sheet"] == ""
    assert flat.to_dict()["violations"][0]["net"] is None


def _power_symbol(reference: str, net: str) -> str:
    return f"""  (symbol (lib_id "Project:sheet__{net}") (at 95.25 96.52 90)
    (uuid "29c7cf06-8177-5dc4-8454-6b78c9ec7540")
    (property "Reference" "{reference}" (at 101.60 96.52 0)
      (effects (font (size 1.27 1.27)) hide)
    )
    (property "Value" "{net}" (at 99.06 96.52 0))
    (instances (project "Demo" (path "/root/sheet" (reference "{reference}") (unit 1))))
  )
"""


_NETLIST = """(export (version "E")
  (components (comp (ref "U1") (value "Logic IC")))
  (nets
    (net (code "1") (name "GND") (class "Default")
      (node (ref "J1") (pin "2") (pintype "passive"))
      (node (ref "U1") (pin "2") (pinfunction "GND_2") (pintype "power_in")))
    (net (code "2") (name "/power/VDD \\"3P3\\"") (class "Default")
      (node (ref "U1") (pin "1") (pinfunction "VDD_1") (pintype "power_in")))))
"""


def _hierarchical_schematic(tmp_path: Path) -> Path:
    root = tmp_path / "design.kicad_sch"
    root.write_text(
        '(kicad_sch (lib_symbols (symbol "Project:sheet__GND" (power)\n'
        '  (property "Reference" "#PWR" (at 0 0 0)) (property "Value" "LIBRARY_DEFAULT" (at 0 0 0))))\n'
        '  (sheet (at 10 10) (property "Sheetname" "power") (property "Sheetfile" "power.kicad_sch")))\n',
        encoding="utf-8",
    )
    (tmp_path / "power.kicad_sch").write_text(
        "(kicad_sch\n"
        + _power_symbol("#PWR0007", "GND_ISO")
        + _power_symbol("#PWR0008", "VDD_A")
        + _power_symbol("#PWR0008", "VDD_B")
        + _power_symbol("#FLG0001", "PWR_FLAG")
        + ")\n",
        encoding="utf-8",
    )
    return root


def _run_erc_with(tmp_path: Path, violations: list[dict], netlist):
    root = _hierarchical_schematic(tmp_path)
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        output = Path(cmd[cmd.index("--output") + 1])
        if cmd[1:3] == ["sch", "erc"]:
            output.write_text(json.dumps({"sheets": [{"path": "/power/", "violations": violations}]}), encoding="utf-8")
            return MagicMock(returncode=0, stdout="", stderr="")
        assert cmd[1:4] == ["sch", "export", "netlist"]
        if isinstance(netlist, BaseException):
            raise netlist
        if netlist is None:
            return MagicMock(returncode=1, stdout="", stderr="cannot export")
        output.write_text(netlist, encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("circuit_weaver.erc_runner._kicad_cli_path", return_value=tmp_path / "kicad-cli"):
        with patch("circuit_weaver.erc_runner.subprocess.run", side_effect=fake_run):
            return run_erc(root), calls


def _undriven(*descriptions: str) -> dict:
    return {
        "type": "power_pin_not_driven",
        "description": "Input Power pin not driven by any Output Power pins",
        "severity": "error",
        "items": [{"description": text, "pos": {"x": 1.0, "y": 1.0}} for text in descriptions],
    }


def test_run_erc_names_the_net_of_a_symbol_pin_and_of_a_hidden_power_pin(tmp_path):
    # The report used to give only "#PWR0007" and a coordinate: no rail to look for.
    result, calls = _run_erc_with(
        tmp_path,
        [
            _undriven("Symbol U1 Pin 2 [GND, Power input, Line]"),
            _undriven("Symbol U1 Pin 1 [VDD, Power input, Line]"),
            _undriven("Symbol #PWR0007 Hidden pin  [Power input, Line]"),
        ],
        _NETLIST,
    )

    assert result.status == "ok" and result.errors == 3
    rows = result.to_dict()["violations"]
    assert [(row["sheet"], row["net"]) for row in rows] == [
        ("/power/", "GND"),
        ("/power/", '/power/VDD "3P3"'),
        # A power symbol is not in the netlist; its value in the sub-sheet names the net.
        ("/power/", "GND_ISO"),
    ]
    assert [row["items"][0]["net"] for row in rows] == ["GND", '/power/VDD "3P3"', "GND_ISO"]
    assert len(calls) == 2


def test_run_erc_leaves_the_net_unset_when_it_is_not_one_net(tmp_path):
    result, _calls = _run_erc_with(
        tmp_path,
        [
            # Two pins on different nets, a reference used for two rails, a
            # pin KiCad's netlist does not know, a power flag and a non-pin item.
            _undriven("Symbol U1 Pin 1 [VDD, Power input, Line]", "Symbol U1 Pin 2 [GND, Power input, Line]"),
            _undriven("Symbol #PWR0008 Hidden pin  [Power input, Line]"),
            _undriven("Symbol U9 Pin 4 [EN, Input, Line]"),
            _undriven("Symbol #FLG0001 Pin 1 [pwr, Power output, Line]"),
            _undriven("Global Label 'VDD_A'"),
        ],
        _NETLIST,
    )

    rows = result.to_dict()["violations"]
    assert [row["net"] for row in rows] == [None, None, None, None, None]
    assert [item.get("net") for item in rows[0]["items"]] == ['/power/VDD "3P3"', "GND"]
    assert all("net" not in item for row in rows[1:] for item in row["items"])


def test_run_erc_does_not_export_a_netlist_without_symbol_pins(tmp_path):
    result, calls = _run_erc_with(
        tmp_path,
        [_undriven("Symbol #PWR0007 Hidden pin  [Power input, Line]"), _undriven("Global Label 'VDD_A'")],
        _NETLIST,
    )

    assert [violation.net for violation in result.violations] == ["GND_ISO", None]
    assert [cmd[1:3] for cmd in calls] == [["sch", "erc"]]


def test_run_erc_verdict_survives_a_failed_net_lookup(tmp_path):
    for failure in (None, OSError("cannot start"), subprocess.TimeoutExpired("kicad-cli", 30), "not a netlist"):
        result, _calls = _run_erc_with(tmp_path, [_undriven("Symbol U1 Pin 2 [GND, Power input, Line]")], failure)

        # A lookup that fails must not turn "ERC found errors" into "ERC failed".
        assert result.status == "ok"
        assert result.errors == 1
        assert result.violations[0].net is None
        assert result.violations[0].sheet == "/power/"
