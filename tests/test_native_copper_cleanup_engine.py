"""Focused geometry and native-board tests for removal-only copper cleanup."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import circuit_weaver
from circuit_weaver._native_copper_cleanup import _limits_from_baseline
from circuit_weaver._native_copper_graph import CopperGraph, node_key, segment_intersections
from circuit_weaver.kicad_bridge import find_kicad_python

SCENARIOS = Path(__file__).parent / "fixtures" / "native_copper_cleanup_scenarios.py"


def test_geometry_splits_crossings_t_junctions_and_overlaps():
    assert segment_intersections((0, 0), (4, 0), (2, -1), (2, 1)) == [0.5]
    assert segment_intersections((0, 0), (4, 0), (2, 0), (6, 0)) == [0.5, 1.0]


def test_protected_baseline_cap_does_not_preadd_geometry_tolerance():
    connection = {"from_ref": "J1", "from_pad": "1", "to_ref": "J2", "to_pad": "1"}
    row = {"from_ref": "J1", "from_pad": "1", "to_ref": "J2", "to_pad": "1",
           "status": "connected", "baseline_length_mm": 12.5}
    limits = _limits_from_baseline([connection], [row])
    assert limits["J1.1->J2.1"] == 12.5


@pytest.mark.skip_category("optional-tool")
def test_native_cleanup_refuses_selected_net_without_native_pads():
    _run_native_scenario("refuses_selected_net_without_native_pads")


def test_shortest_path_equal_cost_pad_and_coordinate_nodes_has_stable_tiebreak():
    graph = object.__new__(CopperGraph)
    from collections import defaultdict
    graph.adj = defaultdict(list)
    pad = ("PAD", "J1", "1", "N")
    left = node_key(0, 0, "F.Cu")
    right = node_key(0, 1, "F.Cu")
    destination = node_key(2, 0, "F.Cu")
    graph._add_edge(pad, left, 1.0, "N")
    graph._add_edge(pad, right, 1.0, "N")
    graph._add_edge(left, destination, 1.0, "N")
    graph._add_edge(right, destination, 1.0, "N")
    route = graph.shortest("N", pad, [destination])
    assert route["length_mm"] == pytest.approx(2.0)
    assert route["path"][0] == pad


def _run_native_scenario(name: str) -> None:
    """Run one pcbnew scenario in the KiCad Python the runtime discovers.

    Importing pcbnew into the pytest process only works when pytest itself
    runs under KiCad's interpreter, so these tests used to skip on every host
    where KiCad ships its own Python, whatever CIRCUIT_WEAVER_KICAD_PYTHON said.
    """
    native_python = find_kicad_python()
    if not native_python:
        reason = "Native copper cleanup engine requires KiCad pcbnew Python"
        if os.getenv("CW_REQUIRE_NATIVE_PCB_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    package = Path(circuit_weaver.__file__).resolve().parent
    completed = subprocess.run(
        [native_python, str(SCENARIOS), str(package), name],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert f"CW_SCENARIO_OK={name}" in completed.stdout, completed.stdout + completed.stderr


@pytest.mark.skip_category("optional-tool")
def test_native_cleanup_removes_duplicate_and_preserves_unselected_locked_copper():
    _run_native_scenario("removes_duplicate_and_preserves_unselected_locked_copper")
