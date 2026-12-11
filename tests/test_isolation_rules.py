"""A design must be able to state, and have checked, the distance between isolated domains.

Without a record for it, tracks of two galvanically isolated sections could
run at the default clearance and KiCad DRC stayed clean. ``kind: isolation``
declares the copper distance between two ground domains; it is rendered as a
two-sided KiCad rule so that DRC fails when copper of one domain comes closer
to copper of the other. The numbers are always authored.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from circuit_weaver.component_db import ComponentDef, PinDef
from circuit_weaver.design_ir import DesignIR, normalize_design_spec
from circuit_weaver.drc_runner import _kicad_cli_path, run_drc
from circuit_weaver.evidence import EvidenceLedger
from circuit_weaver.kicad_bridge import find_kicad_python
from circuit_weaver.pcb_constraints import (
    PcbIsolationError,
    compile_isolation_constraints,
    compile_pcb_constraints,
    render_kicad_dru_report,
)
from circuit_weaver.pcb_isolation import (
    AUTHORED_DISTANCE_NOTE,
    assign_board_nets,
    isolation_plan,
    net_domain_map,
    probe_isolation_rules,
)
from circuit_weaver.placement_readiness import ground_domain_placement_finding

RECORD = {"kind": "isolation", "domains": ["GND", "GND_ISO"], "clearance_mm": 3.0, "reason": "Authored test gap"}


def _spec(*constraints: dict) -> dict:
    return {
        "project": "CW_Test_Isolation",
        "passives": [{"ref": "R1", "value": "10k", "pin_nets_extra": {"1": "SIG", "2": "GND"}}],
        "pcb_constraints": list(constraints),
    }


def _part(ref: str, pin_nets: dict[str, str], power_pins: dict[str, str] | None = None, *, pins: int = 8):
    return ComponentDef(
        mpn=f"GENERIC_{ref}", source_ref=ref, ref_prefix=ref.rstrip("0123456789"),
        footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm" if pins > 2 else "Resistor_SMD:R_0603_1608Metric",
        pins=[PinDef(str(i), f"P{i}", "passive", "L") for i in range(1, pins + 1)],
        pin_nets=pin_nets, power_pins=power_pins or {},
    )


def _parts(*extra: ComponentDef) -> list[ComponentDef]:
    """A logic section, an isolated section, and one part spanning both."""
    return [
        _part("U1", {"1": "SIG_A"}, {"8": "VDD", "4": "GND"}),
        _part("U2", {"1": "SIG_A", "2": "SIG_B"}, {"8": "VDD", "4": "GND", "5": "GND_ISO", "6": "VDD_ISO"}),
        _part("U3", {"1": "SIG_B", "2": "LED_K"}, {"8": "VDD_ISO", "4": "GND_ISO"}),
        *extra,
    ]


def _ir(*constraints: dict, ground_bridges=None) -> DesignIR:
    return DesignIR(pcb_constraints=list(constraints), ground_bridges=list(ground_bridges or []))


# --------------------------------------------------------------------------
# The record
# --------------------------------------------------------------------------


def test_record_is_normalized_and_keeps_only_what_was_authored():
    ir = normalize_design_spec(_spec({**RECORD, "creepage_mm": 4, "evidence_ids": ["EV-DOC-0123456789ab"]}))

    assert ir.pcb_constraints == [{
        "kind": "isolation", "target": "", "domains": ["GND", "GND_ISO"], "clearance_mm": 3.0,
        "creepage_mm": 4.0, "reason": "Authored test gap", "evidence_ids": ["EV-DOC-0123456789ab"],
    }]


@pytest.mark.parametrize("change, expected", [
    ({"clearance_mm": None}, "clearance_mm is required; the tool supplies no default distance"),
    ({"clearance_mm": 0}, "clearance_mm must be greater than zero"),
    ({"clearance_mm": -1.5}, "clearance_mm must be greater than zero"),
    ({"clearance_mm": True}, "clearance_mm must be a finite number"),
    ({"clearance_mm": "3mm"}, "clearance_mm must be a finite number"),
    ({"clearance_mm": float("nan")}, "clearance_mm must be a finite number"),
    ({"creepage_mm": 0}, "creepage_mm must be greater than zero"),
    ({"creepage_mm": 2.0}, "creepage_mm cannot be smaller than clearance_mm"),
    ({"reason": ""}, "must state reason"),
    ({"reason": None}, "must state reason"),
    ({"domains": ["GND"]}, "exactly two different ground nets"),
    ({"domains": ["GND", "GND"]}, "exactly two different ground nets"),
    ({"domains": ["GND", "GND_ISO", "GND_B"]}, "exactly two different ground nets"),
    ({"domains": "GND"}, "must list one ground net of each of two domains"),
    ({"target": "U1"}, "takes domains, not a target"),
    ({"clearence_mm": 3}, "unknown key"),
    ({"evidence_ids": "EV-1"}, "evidence_ids must be a list"),
])
def test_malformed_records_are_rejected_when_the_spec_is_normalized(change, expected):
    with pytest.raises(ValueError, match=expected.replace("(", r"\(")):
        normalize_design_spec(_spec({**RECORD, **change}))


# --------------------------------------------------------------------------
# Net to domain
# --------------------------------------------------------------------------


def test_every_net_is_assigned_to_the_domain_of_its_single_ground_users():
    mapping = net_domain_map(_parts(
        _part("R1", {"1": "LED_K", "2": "LED_A"}, pins=2),      # reached through a two-terminal part
        _part("R2", {"1": "LED_A", "2": "VDD_ISO"}, pins=2),
        _part("TP1", {"1": "FLOATING"}, pins=1),                 # no evidence at all
    ))

    assert [(d["id"], d["nets"]) for d in mapping["domains"]] == [
        ("GND", ["GND", "SIG_A", "VDD"]),
        ("GND_ISO", ["GND_ISO", "LED_A", "LED_K", "SIG_B", "VDD_ISO"]),
    ]
    assert mapping["spanning_nets"] == {}
    assert mapping["unassigned_nets"] == ["FLOATING"]


def test_a_net_used_by_single_ground_parts_of_two_domains_is_reported_not_assigned():
    mapping = net_domain_map(_parts(_part("U4", {"1": "SIG_A"}, {"8": "VDD_ISO", "4": "GND_ISO"})))

    assert mapping["spanning_nets"] == {"SIG_A": {"GND": ["U1"], "GND_ISO": ["U4"]}}
    assert "SIG_A" not in mapping["net_domain"]


def test_a_two_terminal_part_between_two_domains_assigns_nothing():
    # A barrier capacitor joins known nets of both sides; neither side changes.
    plain = net_domain_map(_parts())
    with_cap = net_domain_map(_parts(_part("C9", {"1": "VDD", "2": "VDD_ISO"}, pins=2)))

    assert with_cap["net_domain"] == plain["net_domain"]


def test_board_nets_the_design_does_not_name_take_the_domain_of_their_part():
    plan = isolation_plan([RECORD], _parts(), None)

    bound = assign_board_nets(
        plan, ["GND", "GND_ISO", "SIG_A", "SIG_B", "VDD", "VDD_ISO", "LED_K", "unconnected-(U3-Pad7)", "Net-(X)"],
        {"unconnected-(U3-Pad7)": ["U3"], "Net-(X)": ["U2"]},
    )

    assert bound["nets"]["GND_ISO"] == ["GND_ISO", "LED_K", "SIG_B", "VDD_ISO", "unconnected-(U3-Pad7)"]
    assert bound["inferred_from_parts"] == {"unconnected-(U3-Pad7)": "GND_ISO"}
    # U2 spans both domains, so a net that exists only on it has no side.
    assert bound["unassigned"] == ["Net-(X)"]


# --------------------------------------------------------------------------
# Fail closed against the design
# --------------------------------------------------------------------------


def _codes(plan: dict) -> list[str]:
    return [row["code"] for row in plan["errors"]]


def test_unknown_domain_net_is_an_error():
    plan = isolation_plan([{**RECORD, "domains": ["GND", "GND_ISOO"]}], _parts())

    assert _codes(plan) == ["isolation-unknown-domain"] and plan["ready"] is False
    assert "GND_ISOO" in plan["errors"][0]["message"]
    # A signal net is not a domain either.
    assert _codes(isolation_plan([{**RECORD, "domains": ["GND", "SIG_B"]}], _parts())) == ["isolation-unknown-domain"]


def test_a_pair_merged_by_ground_bridges_is_an_error():
    plan = isolation_plan([RECORD], _parts(), [{"nets": ["GND", "GND_ISO"], "reason": "net tie"}])

    assert _codes(plan) == ["isolation-domains-bridged"]
    assert "one domain" in plan["errors"][0]["message"]


def test_a_signal_net_on_both_sides_of_a_covered_pair_is_an_error():
    parts = _parts(_part("U4", {"1": "SIG_A"}, {"8": "VDD_ISO", "4": "GND_ISO"}))

    plan = isolation_plan([RECORD], parts)

    assert _codes(plan) == ["isolation-net-spans-domains"]
    assert "SIG_A" in plan["errors"][0]["message"] and "U1" in plan["errors"][0]["message"]
    # Without a record there is nothing to enforce and nothing to reject.
    assert isolation_plan([], parts)["errors"] == []


def test_record_for_every_pair_needs_two_domains_and_covers_all_of_them():
    three = _parts(_part("U5", {"1": "SIG_C"}, {"8": "VDD_B", "4": "GND_B"}))
    everywhere = {key: value for key, value in RECORD.items() if key != "domains"}

    plan = isolation_plan([everywhere], three)
    assert [pair["domains"] for pair in plan["pairs"]] == [["GND", "GND_B"], ["GND", "GND_ISO"], ["GND_B", "GND_ISO"]]
    assert plan["uncovered_pairs"] == [] and plan["ready"]

    one_domain = [_part("U1", {"1": "SIG_A"}, {"8": "VDD", "4": "GND"})]
    assert _codes(isolation_plan([everywhere], one_domain)) == ["isolation-no-domains"]


def test_a_pair_covered_twice_is_an_error_and_uncovered_pairs_are_listed():
    three = _parts(_part("U5", {"1": "SIG_C"}, {"8": "VDD_B", "4": "GND_B"}))

    twice = isolation_plan([RECORD, {**RECORD, "domains": ["GND_ISO", "GND"], "clearance_mm": 5}], three)
    assert _codes(twice) == ["isolation-duplicate-pair"]

    partial = isolation_plan([RECORD], three)
    assert partial["ready"] and partial["uncovered_pairs"] == [["GND", "GND_B"], ["GND_B", "GND_ISO"]]


def test_nets_without_domain_evidence_are_a_warning_naming_them():
    plan = isolation_plan([RECORD], _parts(_part("TP1", {"1": "FLOATING"}, pins=1)))

    assert plan["ready"] and [row["code"] for row in plan["warnings"]] == ["isolation-net-unassigned"]
    assert "FLOATING" in plan["warnings"][0]["message"]


def test_compilation_refuses_a_plan_with_errors():
    with pytest.raises(PcbIsolationError, match="isolation-unknown-domain"):
        compile_isolation_constraints(_ir({**RECORD, "domains": ["GND", "NOPE"]}), _parts())


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def test_record_renders_as_a_two_sided_rule_and_nothing_is_left_unemitted():
    compilation, report = compile_isolation_constraints(_ir({**RECORD, "creepage_mm": 4.5}), _parts())
    rendered = render_kicad_dru_report(compilation)

    (constraint,) = compilation.constraints
    assert constraint.klass == "isolation" and constraint.id.startswith("PCBC-ISOLATION-")
    assert rendered["status"] == "complete" and rendered["unemitted"] == []
    assert rendered["emitted_ids"] == [constraint.id]
    text = rendered["text"]
    assert f'(rule "{constraint.id}"' in text
    assert (
        "(condition \"(A.NetName == 'GND' || A.NetName == 'SIG_A' || A.NetName == 'VDD') && "
        "(B.NetName == 'GND_ISO' || B.NetName == 'LED_K' || B.NetName == 'SIG_B' || B.NetName == 'VDD_ISO')\")"
    ) in text
    assert "(constraint clearance (min 3mm))" in text and "(constraint creepage (min 4.5mm))" in text
    assert "distances are authored in the design spec" in text
    assert "no standard compliance is claimed" in text
    assert report["note"] == AUTHORED_DISTANCE_NOTE and "no default distance" in report["note"]
    assert report["rules"][0]["distance_source"] == "authored"
    assert report["rules"][0]["net_counts"] == {"GND": 3, "GND_ISO": 4}


def test_no_creepage_rule_is_written_unless_the_design_states_one():
    compilation, _ = compile_isolation_constraints(_ir(RECORD), _parts())

    assert "creepage" not in render_kicad_dru_report(compilation)["text"]


def test_a_rule_that_cannot_be_written_is_reported_as_not_emitted():
    quoted, _ = compile_isolation_constraints(
        _ir(RECORD), _parts(), board_nets=["GND", "GND_ISO", "SIG_A", "IT'S"], net_refs={"IT'S": ["U3"]},
    )
    empty, _ = compile_isolation_constraints(_ir(RECORD), _parts(), board_nets=["GND", "SIG_A"])

    for compilation, reason in (
        (quoted, "isolation_net_name_cannot_be_quoted_in_a_kicad_rule"),
        (empty, "isolation_domain_has_no_nets_on_the_board"),
    ):
        rendered = render_kicad_dru_report(compilation)
        (constraint,) = compilation.constraints
        assert rendered["status"] == "partial" and rendered["emitted_ids"] == []
        assert rendered["unemitted"] == [{"id": constraint.id, "klass": "isolation", "reason": reason}]
        assert "(rule" not in rendered["text"]
        assert f'# circuit-weaver-unrendered-constraints ["{constraint.id}"]' in rendered["text"]


def test_one_domain_isolated_from_two_others_does_not_conflict_with_itself():
    three = _parts(_part("U5", {"1": "SIG_C"}, {"8": "VDD_B", "4": "GND_B"}))
    compilation, _ = compile_isolation_constraints(
        _ir(RECORD, {**RECORD, "domains": ["GND", "GND_B"], "clearance_mm": 5}), three)

    assert compilation.ready and len(compilation.constraints) == 2
    assert render_kicad_dru_report(compilation)["rule_count"] == 2


def test_full_constraint_compilation_carries_isolation_beside_the_other_classes():
    compilation = compile_pcb_constraints(
        _ir(RECORD), components=_parts(), fab_profile="jlcpcb", fab_profile_evidence_id="EV-FAB-0123456789ab",
    )
    rendered = render_kicad_dru_report(compilation)

    isolation = [item for item in compilation.constraints if item.klass == "isolation"]
    assert len(isolation) == 1 and isolation[0].id in rendered["emitted_ids"]
    assert not [row for row in rendered["unemitted"] if row["klass"] == "isolation"]


# --------------------------------------------------------------------------
# The placement warning
# --------------------------------------------------------------------------


def test_warning_says_a_clearance_is_declared_and_placement_still_does_not_separate():
    without = ground_domain_placement_finding(_parts())
    declared = ground_domain_placement_finding(_parts(), pcb_constraints=[RECORD])

    assert without["inter_domain_clearance_declared"] is False and "no clearance" in without["message"]
    assert declared["inter_domain_clearance_declared"] is True
    assert declared["placement_separates_domains"] is False
    assert "declares a clearance between every pair" in declared["message"]
    assert "does not keep ground domains apart" in declared["message"]
    assert "authored" in declared["message"]


def test_warning_is_not_dropped_while_any_domain_pair_is_uncovered_or_the_record_is_unusable():
    three = _parts(_part("U5", {"1": "SIG_C"}, {"8": "VDD_B", "4": "GND_B"}))

    partial = ground_domain_placement_finding(three, pcb_constraints=[RECORD])
    unusable = ground_domain_placement_finding(_parts(), pcb_constraints=[{**RECORD, "domains": ["GND", "NOPE"]}])

    assert partial["inter_domain_clearance_declared"] is False
    assert unusable["inter_domain_clearance_declared"] is False


# --------------------------------------------------------------------------
# Real KiCad
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def native():
    python = find_kicad_python()
    roots = [Path(os.getenv("KICAD_FOOTPRINT_DIR", "/usr/share/kicad/footprints"))]
    roots += [Path(f"C:/Program Files/KiCad/{v}/share/kicad/footprints") for v in ("10.0", "9.0", "8.0")]
    root = next((p for p in roots if (p / "Resistor_SMD.pretty").is_dir()), None)
    if not python or not root or _kicad_cli_path() is None:
        reason = "Isolation rule tests require KiCad pcbnew, kicad-cli and the standard footprints"
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    return python, root


def _rules(*, creepage: bool = False) -> tuple[str, list]:
    record = {**RECORD, **({"creepage_mm": 3.0} if creepage else {})}
    compilation, _ = compile_isolation_constraints(_ir(record), _parts())
    return render_kicad_dru_report(compilation)["text"], list(compilation.constraints)


def _board(tmp_path: Path, native, name: str, gap_mm: float, *, order=("SIG_A", "SIG_B"), rules: str = "") -> Path:
    """Two parallel tracks, one per domain, whose copper edges are ``gap_mm`` apart."""
    python, root = native
    width = 0.25
    tracks = [
        {"net": order[0], "from": [8, 10], "to": [20, 10], "width": width},
        {"net": order[1], "from": [8, 10 + gap_mm + width], "to": [20, 10 + gap_mm + width], "width": width},
    ]
    resistor = "Resistor_SMD:R_0603_1608Metric"
    layout = tmp_path / f"{name}.json"
    layout.write_text(json.dumps({"size": [40, 30], "tracks": tracks, "parts": [
        {"ref": "R1", "footprint": resistor, "nets": ["SIG_A", "GND"], "at": [4, 5]},
        {"ref": "R2", "footprint": resistor, "nets": ["SIG_B", "GND_ISO"], "at": [36, 25]},
    ]}), encoding="utf-8")
    board = tmp_path / f"{name}.kicad_pcb"
    fixture = Path(__file__).parent / "fixtures" / "make_layout_pcb.py"
    subprocess.run([python, str(fixture), str(root), str(board), str(layout)], check=True, capture_output=True,
                   timeout=120)
    if rules:
        board.with_suffix(".kicad_dru").write_text(rules, encoding="utf-8")
    return board


def _rule_violations(board: Path) -> list[tuple[str, str]]:
    drc = run_drc(board, evidence_ledger=EvidenceLedger())
    assert drc.status == "ok", drc.failure_reason
    return sorted((row["type"], row["description"]) for row in drc.raw_report["violations"]
                  if row["severity"] == "error")


@pytest.mark.skip_category("optional-tool")
def test_tracks_of_two_domains_closer_than_the_clearance_fail_kicad_drc_and_pass_when_moved_apart(tmp_path, native):
    rules, (constraint,) = _rules()

    close = _rule_violations(_board(tmp_path, native, "close", 1.0, rules=rules))
    apart = _rule_violations(_board(tmp_path, native, "apart", 3.2, rules=rules))
    unruled = _rule_violations(_board(tmp_path, native, "unruled", 1.0))

    assert [kind for kind, _ in close] == ["clearance"]
    assert f"rule '{constraint.id}' clearance 3.0000 mm; actual 1.0000 mm" in close[0][1]
    assert apart == []
    # The same copper is clean without the record: this is the gap being closed.
    assert unruled == []


@pytest.mark.skip_category("optional-tool")
def test_rule_applies_whichever_domain_kicad_meets_first(tmp_path, native):
    rules, _ = _rules()

    swapped = _rule_violations(_board(tmp_path, native, "swapped", 1.0, order=("SIG_B", "SIG_A"), rules=rules))

    assert [kind for kind, _ in swapped] == ["clearance"]


@pytest.mark.skip_category("optional-tool")
def test_rule_leaves_copper_of_one_domain_alone(tmp_path, native):
    rules, _ = _rules()

    same_domain = _rule_violations(_board(tmp_path, native, "same", 1.0, order=("SIG_A", "VDD"), rules=rules))

    assert same_domain == []


@pytest.mark.skip_category("optional-tool")
def test_declared_creepage_is_checked_by_kicad_as_well(tmp_path, native):
    rules, (constraint,) = _rules(creepage=True)

    close = _rule_violations(_board(tmp_path, native, "close", 1.0, rules=rules))

    assert [kind for kind, _ in close] == ["clearance", "creepage"]
    assert all(f"rule '{constraint.id}'" in text for _, text in close)


@pytest.mark.skip_category("optional-tool")
def test_probe_proves_the_rules_load_and_catches_a_file_kicad_silently_ignores(native):
    rules, (constraint,) = _rules(creepage=True)
    probe_rows = [{"id": constraint.id, "nets": ["GND", "GND_ISO"], "creepage": True}]

    good = probe_isolation_rules(rules, probe_rows)
    # KiCad reports no error for a rules file it cannot parse; it just drops it.
    broken = probe_isolation_rules(rules.replace("(constraint clearance", "(constraint clearence"), probe_rows)

    assert good["status"] == "active" and good["inactive"] == []
    assert good["active"] == [{"id": constraint.id, "checked": ["clearance", "creepage"], "not_reported": []}]
    assert broken["status"] == "inactive"
    assert broken["inactive"][0]["id"] == constraint.id and "clearance" in broken["inactive"][0]["not_reported"]
