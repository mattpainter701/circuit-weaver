"""The place stage's time limit: a fixed 300 s, which an author may raise for a large board."""

from pathlib import Path

import pytest

from circuit_weaver import project_workflow as workflow


class _Stop(Exception):
    pass


@pytest.mark.parametrize(
    "value",
    [0, 299, 7201, True, "600", float("nan"), float("inf")],
)
def test_place_timeout_rejects_values_outside_its_bounds(value):
    with pytest.raises(workflow.WorkflowError) as exc:
        workflow._normalize_options({"place_timeout": value})
    assert exc.value.code == "invalid_options"


@pytest.mark.parametrize("value", [300, 1800, 7200])
def test_place_timeout_accepts_its_documented_bounds(value):
    assert workflow._normalize_options({"place_timeout": value})["place_timeout"] == value


def _captured_place_timeout(tmp_path: Path, monkeypatch, options):
    seen = {}

    def fake_cli(stage, args, cwd, timeout):
        seen["stage"], seen["timeout"] = stage, timeout
        raise _Stop

    board = tmp_path / "built.kicad_pcb"
    board.write_text("(kicad_pcb)", encoding="utf-8")
    monkeypatch.setattr(workflow, "_latest_board", lambda *_args, **_kw: board)
    monkeypatch.setattr(workflow, "_has_spec", lambda _root: False)
    monkeypatch.setattr(workflow, "_stage_requires_spec", lambda _stage: False)
    monkeypatch.setattr(workflow, "_attempt_dir", lambda root, stage: tmp_path)
    monkeypatch.setattr(workflow, "_cli", fake_cli)
    with pytest.raises(_Stop):
        workflow._execute_stage(tmp_path, "place", workflow._normalize_options(options), [])
    return seen


def test_place_stage_keeps_its_default_limit(tmp_path, monkeypatch):
    seen = _captured_place_timeout(tmp_path, monkeypatch, {})
    assert seen == {"stage": "place", "timeout": 300}


def test_place_stage_uses_the_authored_limit(tmp_path, monkeypatch):
    seen = _captured_place_timeout(tmp_path, monkeypatch, {"place_timeout": 1800.5})
    assert seen == {"stage": "place", "timeout": 1801}


@pytest.mark.parametrize("value", ["fab", "", 1, True, None])
def test_reference_labels_rejects_unknown_values(value):
    with pytest.raises(workflow.WorkflowError) as exc:
        workflow._normalize_options({"reference_labels": value})
    assert exc.value.code == "invalid_options"


@pytest.mark.parametrize("value,flag", [("silkscreen", False), ("fabrication", True)])
def test_reference_labels_reaches_the_place_command(tmp_path, monkeypatch, value, flag):
    seen = {}

    def fake_cli(stage, args, cwd, timeout):
        seen["args"] = args
        raise _Stop

    board = tmp_path / "built.kicad_pcb"
    board.write_text("(kicad_pcb)", encoding="utf-8")
    monkeypatch.setattr(workflow, "_latest_board", lambda *_args, **_kw: board)
    monkeypatch.setattr(workflow, "_has_spec", lambda _root: False)
    monkeypatch.setattr(workflow, "_stage_requires_spec", lambda _stage: False)
    monkeypatch.setattr(workflow, "_attempt_dir", lambda root, stage: tmp_path)
    monkeypatch.setattr(workflow, "_cli", fake_cli)
    with pytest.raises(_Stop):
        workflow._execute_stage(tmp_path, "place", workflow._normalize_options({"reference_labels": value}), [])
    assert ("--references-on-fab" in seen["args"]) is flag
    assert "--tidy-references" in seen["args"]
