"""Import evidence and routing rendering regressions."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from circuit_weaver import import_verification, routing_preview


def test_native_import_verification_records_checks_and_conversion_notes(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "board.kicad_pro"
    for filename in ("board.kicad_pro", "board.kicad_pcb", "board.kicad_sch", "board.kicad_dru"):
        (tmp_path / filename).write_text("original", encoding="utf8")
    notes = tmp_path / "conversion.txt"
    notes.write_text("Review the original layer mapping.", encoding="utf8")
    monkeypatch.setattr(import_verification, "_find_cli", lambda _: "kicad-cli")
    monkeypatch.setattr(import_verification, "_version", lambda *_: ("10.0.4", 10))
    commands = []

    def fake_run(command, **_):
        commands.append(command)
        report = (
            {"sheets": [{"violations": [{"type": "off_grid"}]}]}
            if command[1] == "sch"
            else {"violations": [], "unconnected_items": [{}], "schematic_parity": [{}]}
        )
        Path(command[command.index("--output") + 1]).write_text(json.dumps(report), encoding="utf8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(import_verification.subprocess, "run", fake_run)
    output = tmp_path / "native-checks.json"
    result = import_verification.verify_import(project, output, import_report=notes)
    assert result["status"] == "review_required"
    assert result["finding_counts"] == {"erc": 1, "drc": 0, "unconnected": 1, "schematic_parity": 1}
    assert "--schematic-parity" in commands[1]
    evidence = json.loads(output.read_text(encoding="utf8"))
    assert set(evidence["source_sha256"]) == {
        "board.kicad_pro", "board.kicad_pcb", "board.kicad_sch", "board.kicad_dru",
    }
    assert evidence["conversion_report"]["text"] == notes.read_text(encoding="utf8")
    assert project.read_text(encoding="utf8") == "original"


def test_routing_preview_preserves_long_arc_and_checks_source_hashes(tmp_path: Path, monkeypatch) -> None:
    arc = {"start": [1, 0], "mid": [-1, 0], "end": [0, -1], "center": [0, 0]}
    points = routing_preview._track_points(arc)
    assert points[0] == arc["start"] and points[-1] == arc["end"]
    assert max(y for _, y in points) == pytest.approx(1)
    assert min(x for x, _ in points) == pytest.approx(-1)
    board = tmp_path / "board.kicad_pcb"
    output = tmp_path / "routing.png"
    board.write_text("source", encoding="utf8")

    def fake_native(staged, *, routing):
        assert staged != board and routing
        return {"version": "10.0"}

    def fake_draw(data, staged):
        assert data == {"version": "10.0"}
        staged.write_bytes(b"png")
        return [{"layer": "F.Cu", "tracks": 1, "vias": 0}]

    monkeypatch.setattr(
        routing_preview, "_run_native_polygon", lambda staged, _python, _timeout, *, routing: fake_native(
            staged, routing=routing,
        ),
    )
    monkeypatch.setattr(routing_preview, "_draw_routing", fake_draw)
    result = routing_preview.render_routing_png(board, output)
    assert result["layers"] == [{"layer": "F.Cu", "tracks": 1, "vias": 0}]
    assert output.read_bytes() == b"png"
    assert board.read_text(encoding="utf8") == "source"
    with pytest.raises(FileExistsError):
        routing_preview.render_routing_png(board, output)
