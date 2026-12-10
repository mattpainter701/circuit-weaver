"""Native-board scenarios for removal-only copper cleanup.

Runs in KiCad's own Python, exactly as the worker does: pcbnew cannot be
imported by an interpreter with a different ABI, so the pytest process spawns
this file with the interpreter the runtime discovered.

Usage: python native_copper_cleanup_scenarios.py <circuit_weaver package dir> <scenario>
"""

from __future__ import annotations

import sys


def _point(pcbnew, x, y):
    return pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))


def _add_net(pcbnew, board, name):
    net = pcbnew.NETINFO_ITEM(board, name)
    board.Add(net)
    return net


def _add_fp(pcbnew, board, reference, pad_specs):
    fp = pcbnew.FOOTPRINT(board)
    fp.SetReference(reference)
    board.Add(fp)
    layer_set = pcbnew.LSET()
    layer_set.AddLayer(pcbnew.F_Cu)
    for number, x, net in pad_specs:
        pad = pcbnew.PAD(fp)
        pad.SetNumber(str(number))
        pad.SetSize(_point(pcbnew, 1.0, 1.0))
        pad.SetShape(pcbnew.PAD_SHAPE_RECT)
        pad.SetPosition(_point(pcbnew, x, 0))
        pad.SetLayerSet(layer_set)
        pad.SetNet(net)
        fp.Add(pad)
    return fp


def _add_track(pcbnew, board, net, start, end, *, locked=False):
    track = pcbnew.PCB_TRACK(board)
    track.SetStart(_point(pcbnew, *start))
    track.SetEnd(_point(pcbnew, *end))
    track.SetWidth(pcbnew.FromMM(0.2))
    track.SetLayer(pcbnew.F_Cu)
    track.SetNet(net)
    if locked:
        track.SetLocked(True)
    board.Add(track)
    return track


def _uuid(item):
    try:
        return str(item.m_Uuid.AsString())
    except AttributeError:
        return str(item.GetUuid().AsString())


def refuses_selected_net_without_native_pads(pcbnew, cleanup):
    board = pcbnew.BOARD()
    target = _add_net(pcbnew, board, "TARGET")
    _add_fp(pcbnew, board, "J1", [("1", 1.0, target), ("2", 5.0, target)])
    _add_track(pcbnew, board, target, (0.0, 0.0), (6.0, 0.0))
    before = {_uuid(item) for item in board.GetTracks()}

    report = cleanup(board, pcbnew, ["MISSING"], [
        {"from_ref": "J1", "from_pad": "1", "to_ref": "J1", "to_pad": "2"},
    ])

    assert report["status"] == "refused", report
    assert report["reason"] == "every selected net must have at least one native footprint pad", report
    assert {_uuid(item) for item in board.GetTracks()} == before


def removes_duplicate_and_preserves_unselected_locked_copper(pcbnew, cleanup):
    board = pcbnew.BOARD()
    target = _add_net(pcbnew, board, "TARGET")
    other = _add_net(pcbnew, board, "OTHER")
    _add_fp(pcbnew, board, "J1", [("1", 1.0, target), ("2", 5.0, target)])
    _add_fp(pcbnew, board, "J2", [("1", 1.0, other), ("2", 5.0, other)])
    first = _add_track(pcbnew, board, target, (0.0, 0.0), (6.0, 0.0), locked=True)
    duplicate = _add_track(pcbnew, board, target, (0.0, 0.0), (6.0, 0.0))
    untouched = _add_track(pcbnew, board, other, (0.0, 0.0), (6.0, 0.0))

    report = cleanup(board, pcbnew, ["TARGET"], [
        {"from_ref": "J1", "from_pad": "1", "to_ref": "J1", "to_pad": "2"},
        {"from_ref": "J2", "from_pad": "1", "to_ref": "J2", "to_pad": "2"},
    ])

    remaining = {_uuid(item) for item in board.GetTracks()}
    assert _uuid(duplicate) in report["removed_uuids"], report
    assert _uuid(first) in remaining and _uuid(untouched) in remaining, report
    assert report["all_pads_connected"] is True, report
    assert report["protected_paths_preserved"] is True, report
    assert all(row["status"] == "connected" for row in report["protected_connections"]), report
    assert report["unselected_copper_preserved"] is True, report
    assert report["output_copper_is_subset"] is True, report
    assert report["locked_copper_preserved"] is True, report


SCENARIOS = {
    scenario.__name__: scenario
    for scenario in (
        refuses_selected_net_without_native_pads,
        removes_duplicate_and_preserves_unselected_locked_copper,
    )
}


def main(argv):
    package_dir, name = argv[1:3]
    import pcbnew

    # The worker imports its native helpers as top-level modules; do the same
    # so the scenario exercises the module under the import it ships with.
    sys.path.insert(0, package_dir)
    from _native_copper_cleanup import cleanup

    SCENARIOS[name](pcbnew, cleanup)
    print(f"CW_SCENARIO_OK={name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
