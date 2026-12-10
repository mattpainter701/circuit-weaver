"""Placement must say when a design has ground domains it does not keep apart.

The engine places by connectivity, functional block and category only. A
galvanically isolated design therefore gets its domains interleaved while every
gate stays green. Until placement separates domains, each placement surface
(readiness report, review artifacts, native place result) carries a warning
that names the domains. Single-domain designs must be left exactly as before.

The fixture is a minimal isolated link: a controller on the logic side, a
receiver in an isolated domain, an isolator spanning both, and one header per
side. Every part exists only in the project's own ``components.json``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from circuit_weaver import erc_runner
from circuit_weaver.component_db import ComponentDef, PinDef, partition_ground_domains
from circuit_weaver.dispatcher import _load_spec_file, generate_artifacts, spec_to_yaml_text, validate_design
from circuit_weaver.pcb_layout import _layout_review, place_pcb
from circuit_weaver.placement_optimizer import PlacementConfig
from circuit_weaver.placement_pipeline import (
    PLACEMENT_CONTEXT_FILENAME,
    PLACEMENT_RESULT_FILENAME,
    generate_placement_review,
)
from circuit_weaver.placement_readiness import (
    GROUND_DOMAIN_PLACEMENT_CODE,
    ground_domain_placement_finding,
    placement_readiness_issues,
)

CODE = "ground-domains-not-separated"
ISOLATOR = "CWTEST_PLACE_ISOLATOR_8"
RECEIVER = "CWTEST_PLACE_RECEIVER_8"
HEADER = "CWTEST_PLACE_HEADER_4"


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


def _spec(*, isolated_ground: str = "GND_ISO", **extra) -> dict:
    """An isolated link; ``isolated_ground="GND"`` gives the single-domain twin."""
    spec = {
        "project": "CW_Test_Placement_Domains",
        "auto_repair": False,
        "components_db": "parts/components.json",
        "interface": [
            {
                "ic": RECEIVER,
                "ref": "U1",
                "pin_nets_extra": {"1": "RX_ISO", "2": isolated_ground, "6": "LINE_P", "7": "LINE_N"},
                "power_pins_extra": {"8": "VDD_3P3_ISO", "5": isolated_ground},
                "no_connects": ["3", "4"],
            },
            {
                "ic": ISOLATOR,
                "ref": "U2",
                "pin_nets_extra": {"7": "RX_ISO", "2": "RX_OUT"},
                "power_pins_extra": {"1": "VDD_3P3", "4": "GND", "8": "VDD_3P3_ISO", "5": isolated_ground},
                "no_connects": ["3", "6"],
            },
        ],
        "connectors": [
            {"ic": HEADER, "ref": "J1", "pin_nets_extra": {"1": "RX_OUT", "2": "VDD_3P3", "3": "GND", "4": "GND"}},
            {
                "ic": HEADER,
                "ref": "J2",
                "pin_nets_extra": {"1": "LINE_P", "2": "LINE_N", "3": "VDD_3P3_ISO", "4": isolated_ground},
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


def _validate(spec: dict, **kwargs) -> dict:
    return validate_design(
        spec, check_determinism=False, use_kicad=False, check_native_export=False, **kwargs
    ).to_dict()


def _readiness(report: dict) -> list[dict]:
    return [m for m in report["categories"]["placement_readiness"] if m["code"] == CODE]


def _part(ref: str, pin_nets: dict[str, str], power_pins: dict[str, str] | None = None, *, pins: int = 8,
          category: str = "other") -> ComponentDef:
    return ComponentDef(
        mpn=f"GENERIC_{ref}",
        source_ref=ref,
        ref_prefix=ref.rstrip("0123456789"),
        category=category,
        footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm" if pins > 2 else "Resistor_SMD:R_0402_1005Metric",
        pins=[PinDef(str(i), f"P{i}", "passive", "L") for i in range(1, pins + 1)],
        pin_nets=pin_nets,
        power_pins=power_pins or {},
    )


def _two_domain_parts(isolated_ground: str = "GND_ISO") -> list[ComponentDef]:
    return [
        _part("U1", {"1": "SIG_A"}, {"8": "VDD", "4": "GND"}),
        _part("U2", {"1": "SIG_A", "2": "SIG_B"},
              {"8": "VDD", "4": "GND", "5": isolated_ground, "6": "VDD_ISO"}),
        _part("U3", {"1": "SIG_B"}, {"8": "VDD_ISO", "4": isolated_ground}),
        # No ground pin of its own: the domain comes from the nets it touches.
        _part("R1", {"1": "SIG_B", "2": "VDD_ISO"}, pins=2),
    ]


# --------------------------------------------------------------------------
# The domain model shared with validation
# --------------------------------------------------------------------------


def test_parts_are_grouped_by_the_ground_they_return_to():
    partition = partition_ground_domains([*_two_domain_parts(), _part("TP1", {"1": "FLOATING"}, pins=1)])

    assert [(d["id"], d["ground_nets"], d["refs"]) for d in partition["domains"]] == [
        ("GND", ["GND"], ["U1"]),
        ("GND_ISO", ["GND_ISO"], ["R1", "U3"]),
    ]
    assert partition["spanning"] == [{"ref": "U2", "domains": ["GND", "GND_ISO"]}]
    assert partition["unassigned"] == ["TP1"]


def test_declared_bridges_merge_domains_and_unknown_nets_merge_nothing():
    parts = _two_domain_parts()

    joined = partition_ground_domains(parts, [{"nets": ["GND", "GND_ISO"], "reason": "net tie"}])
    assert [d["ground_nets"] for d in joined["domains"]] == [["GND", "GND_ISO"]]
    assert joined["domains"][0]["refs"] == ["R1", "U1", "U2", "U3"]
    assert joined["spanning"] == []

    # Validation rejects this declaration; it must not hide the second domain.
    typo = partition_ground_domains(parts, [{"nets": ["GND", "GND_ISOO"], "reason": "net tie"}])
    assert [d["id"] for d in typo["domains"]] == ["GND", "GND_ISO"]


# --------------------------------------------------------------------------
# The finding itself
# --------------------------------------------------------------------------


def test_single_domain_design_has_no_finding():
    assert ground_domain_placement_finding(_two_domain_parts(isolated_ground="GND")) is None
    assert ground_domain_placement_finding([]) is None
    assert (
        ground_domain_placement_finding(
            _two_domain_parts(), [{"nets": ["GND", "GND_ISO"], "reason": "net tie"}]
        )
        is None
    )


def test_two_domain_finding_names_domains_and_what_placement_did_not_do():
    finding = ground_domain_placement_finding(_two_domain_parts())

    assert finding["code"] == GROUND_DOMAIN_PLACEMENT_CODE == CODE
    assert finding["level"] == "warning"
    assert finding["domain_count"] == 2
    assert [(d["id"], d["part_count"]) for d in finding["domains"]] == [("GND", 1), ("GND_ISO", 2)]
    assert finding["spanning_parts"] == [{"ref": "U2", "domains": ["GND", "GND_ISO"]}]
    assert finding["placement_separates_domains"] is False
    assert finding["inter_domain_clearance_declared"] is False
    assert "2 ground domains (GND, GND_ISO)" in finding["message"]
    assert "U2" in finding["message"]
    assert "does not keep ground domains apart" in finding["message"]
    assert "no clearance" in finding["message"]
    assert "placed_extents" not in finding


def test_finding_measures_whether_domain_extents_overlap_on_a_placement():
    parts = [*_two_domain_parts(), _part("U4", {"1": "SIG_A"}, {"8": "VDD", "4": "GND"})]

    interleaved = ground_domain_placement_finding(
        parts, positions={"U1": (0, 0), "U4": (20, 10), "U3": (10, 5), "R1": (12, 5), "U2": (10, 0)}
    )
    apart = ground_domain_placement_finding(
        parts, positions={"U1": (0, 0), "U4": (5, 10), "U3": (20, 5), "R1": (22, 5), "U2": (12, 5)}
    )

    assert interleaved["placed_extents"]["overlapping_domain_pairs"] == [["GND", "GND_ISO"]]
    assert "extents of 1 domain pair(s) overlap" in interleaved["message"]
    assert apart["placed_extents"]["overlapping_domain_pairs"] == []
    # Luck is not separation: the engine still enforced nothing.
    assert apart["placement_separates_domains"] is False
    assert "does not keep ground domains apart" in apart["message"]


# --------------------------------------------------------------------------
# Validation report and placement_readiness.json
# --------------------------------------------------------------------------


def test_validation_warns_for_two_domains_without_blocking(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    report = _validate(_load(tmp_path, _spec()))

    findings = _readiness(report)
    assert [m["level"] for m in findings] == ["warning"]
    assert "GND, GND_ISO" in findings[0]["message"] and "U2" in findings[0]["message"]
    assert findings[0]["suggestion"]
    assert report["valid"], "the finding must not block the design"
    assert not [m for m in report["categories"]["placement_readiness"] if m["level"] == "error"]


def test_validation_is_silent_for_one_domain_and_for_declared_bridges(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    single = _validate(_load(tmp_path, _spec(isolated_ground="GND")))
    assert single["categories"]["placement_readiness"] == []

    barrier_cap = [{"ref": "C9", "value": "4.7nF", "pin_nets_extra": {"1": "GND", "2": "GND_ISO"}}]
    bridged = _validate(
        _load(
            tmp_path,
            _spec(passives=barrier_cap, ground_bridges=[{"nets": ["GND", "GND_ISO"], "reason": "Net tie"}]),
        )
    )
    assert not _readiness(bridged)


def test_strict_validation_counts_the_warning_like_any_other(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    loaded = _load(tmp_path, _spec())

    assert _validate(copy.deepcopy(loaded))["valid"] is True
    strict = _validate(copy.deepcopy(loaded), strict=True)

    assert _readiness(strict)
    assert strict["valid"] is False


def test_blocking_readiness_issues_do_not_include_the_warning():
    """Callers of placement_readiness_issues treat every returned issue as an error."""
    from circuit_weaver.design_ir import DesignIR

    assert placement_readiness_issues([], DesignIR(), _two_domain_parts()) == []


@pytest.fixture
def passing_erc(monkeypatch):
    def run(root, *args, **kwargs):
        return erc_runner.ErcResult(status="ok", schematic=str(root), errors=0, violations=[])

    monkeypatch.setattr(erc_runner, "run_erc", run)


def test_generate_reports_two_domains_in_readiness_and_review_artifacts(tmp_path, monkeypatch, passing_erc):
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out"
    result = generate_artifacts(_load(tmp_path, _spec()), output_dir=out, export_svg=False)

    readiness = json.loads((out / "placement_readiness.json").read_text(encoding="utf-8"))
    assert readiness["ready"] is True
    assert readiness["blocking"] == []
    assert readiness["summary"]["warnings"] == 1
    assert [w["code"] for w in readiness["warnings"]] == [CODE]
    assert "GND, GND_ISO" in readiness["warnings"][0]["message"]

    placed = json.loads((out / PLACEMENT_RESULT_FILENAME).read_text(encoding="utf-8"))
    (finding,) = placed["review_warnings"]
    assert finding["code"] == CODE
    assert [d["id"] for d in finding["domains"]] == ["GND", "GND_ISO"]
    assert "U2" in [item["ref"] for item in finding["spanning_parts"]]
    assert set(finding["placed_extents"]) == {"model", "domains", "overlapping_domain_pairs"}
    # Generated support parts are placed too, so they are counted in a domain.
    placed_refs = set(placed["placements"])
    listed = {ref for d in finding["domains"] for ref in d["refs"]}
    listed |= {item["ref"] for item in finding["spanning_parts"]} | set(finding["unassigned_refs"])
    assert listed == placed_refs

    context = json.loads((out / PLACEMENT_CONTEXT_FILENAME).read_text(encoding="utf-8"))
    assert context["review_warnings"] == placed["review_warnings"]
    # A warning, not a review blocker: the gate is decided by blockers alone.
    assert CODE not in json.dumps(context["review_gate"])
    assert result["placement_review"]["review_warnings"] == placed["review_warnings"]


def test_generate_leaves_single_domain_outputs_without_any_domain_finding(tmp_path, monkeypatch, passing_erc):
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out"
    generate_artifacts(_load(tmp_path, _spec(isolated_ground="GND")), output_dir=out, export_svg=False)

    readiness = json.loads((out / "placement_readiness.json").read_text(encoding="utf-8"))
    assert readiness["warnings"] == []
    assert readiness["summary"]["warnings"] == 0
    for name in (PLACEMENT_RESULT_FILENAME, PLACEMENT_CONTEXT_FILENAME):
        text = (out / name).read_text(encoding="utf-8")
        assert "review_warnings" not in text
        assert CODE not in text


# --------------------------------------------------------------------------
# Placement review pipeline and native place stage
# --------------------------------------------------------------------------


def test_review_gate_and_status_are_the_same_with_and_without_the_warning(tmp_path):
    config = PlacementConfig(iterations=4, seed=7)
    two = generate_placement_review(
        _two_domain_parts(), tmp_path / "two", config=config, include_auto_bypass=False
    )
    one = generate_placement_review(
        _two_domain_parts(isolated_ground="GND"), tmp_path / "one", config=config, include_auto_bypass=False
    )

    assert [w["code"] for w in two["review_warnings"]] == [CODE]
    assert "review_warnings" not in one
    assert two["status"] == one["status"]
    assert two["review_gate"] == one["review_gate"]


def test_declared_bridges_silence_the_warning_without_moving_a_part(tmp_path):
    config = PlacementConfig(iterations=200, seed=7)
    reported = generate_placement_review(
        _two_domain_parts(), tmp_path / "reported", config=config, include_auto_bypass=False
    )
    bridged = generate_placement_review(
        _two_domain_parts(),
        tmp_path / "bridged",
        config=config,
        include_auto_bypass=False,
        ground_bridges=[{"nets": ["GND", "GND_ISO"], "reason": "net tie"}],
    )

    assert "review_warnings" in reported and "review_warnings" not in bridged
    # The declaration only changes what is reported: the search is identical.
    assert reported["placements"] == bridged["placements"]
    assert reported["optimizer"] == bridged["optimizer"]


def test_layout_review_adds_the_domain_warning_only_for_several_domains():
    bounds = {"width": 40, "height": 30}
    placements = {ref: {"x": 5.0 + 8 * index, "y": 10.0, "rotation": 0}
                  for index, ref in enumerate(("U1", "U2", "U3", "R1"))}

    def review(parts, **kwargs):
        for part in parts:
            part.placement_width_mm, part.placement_height_mm = 5.0, 4.0
        return _layout_review(placements, parts, [], bounds, **kwargs)

    two = review(_two_domain_parts())
    one = review(_two_domain_parts(isolated_ground="GND"))
    bridged = review(_two_domain_parts(), ground_bridges=[{"nets": ["GND", "GND_ISO"], "reason": "net tie"}])

    assert two["ground_domains"]["code"] == CODE
    assert two["ground_domains"]["message"] in two["warnings"]
    assert two["status"] == "review_required"
    assert "ground_domains" not in one and "ground_domains" not in bridged
    assert one == bridged
    assert not [text for text in one["warnings"] if "ground domain" in text]


def _native_footprints(isolated_ground: str) -> list[dict]:
    def footprint(ref: str, x: float, nets: list[str]) -> dict:
        return {"ref": ref, "footprint": "IC", "x": x, "y": 10, "rotation": 0, "layer": "front",
                "locked": False, "width": 3, "height": 2,
                "pads": [{"number": str(index + 1), "net": net, "local_x": index - 1.5, "local_y": 0}
                         for index, net in enumerate(nets)]}

    return [
        footprint("U1", 8, ["SIG_A", "VDD", "GND", "GND"]),
        footprint("U2", 16, ["SIG_A", "GND", isolated_ground, "SIG_B"]),
        footprint("U3", 24, ["SIG_B", "VDD_ISO", isolated_ground, isolated_ground]),
    ]


@pytest.mark.parametrize("isolated_ground, expected_domains", [("GND_ISO", ["GND", "GND_ISO"]), ("GND", None)])
def test_native_place_result_reports_domains_and_still_succeeds(
    tmp_path, monkeypatch, isolated_ground, expected_domains
):
    from circuit_weaver.drc_runner import DrcResult

    source = tmp_path / "input.kicad_pcb"
    source.write_bytes(b"source board")
    monkeypatch.setattr("circuit_weaver.pcb_layout.preflight_pcb", lambda _path: {"routable": True})

    def native(operation, **kwargs):
        if operation == "inspect":
            return {"status": "ok", "rectangular_outline": True, "track_count": 0, "zone_count": 0,
                    "bounds": {"x": 0, "y": 0, "width": 36, "height": 30},
                    "footprints": _native_footprints(isolated_ground)}
        Path(kwargs["output"]).write_bytes(b"placed board")
        return {"status": "ok"}

    monkeypatch.setattr("circuit_weaver.pcb_layout.run_kicad", native)
    monkeypatch.setattr("circuit_weaver.pcb_layout.run_drc", lambda *a, **k: DrcResult(status="ok", board=str(a[0])))

    result = place_pcb(source, tmp_path / "placed.kicad_pcb", iterations=40, seed=7)

    assert result["status"] == "ok", "the warning must not fail the stage"
    review = result["placement"]["layout_review"]
    if expected_domains is None:
        assert "ground_domains" not in review
        assert not [text for text in review["warnings"] if "ground domain" in text]
    else:
        assert [d["id"] for d in review["ground_domains"]["domains"]] == expected_domains
        assert review["ground_domains"]["spanning_parts"] == [{"ref": "U2", "domains": expected_domains}]
        assert review["ground_domains"]["message"] in review["warnings"]
        assert "placed_extents" in review["ground_domains"]
