"""Adversarial tests for transactional generated-artifact ownership."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from circuit_weaver import dispatcher, project_state, project_workflow
from circuit_weaver.project_state import (
    get_project_state_summary,
    load_project_state,
    record_generation_state,
)

pytestmark = pytest.mark.skip_category("platform")


def _seed_owned_output(project: Path) -> tuple[Path, Path, Path, Path]:
    project.mkdir()
    spec = project / "design.yaml"
    spec.write_text("project: Transactional\nblocks: []\n", encoding="utf-8")
    output = project / "output"
    output.mkdir()
    root = output / "Transactional.kicad_sch"
    stale_sheet = output / "obsolete_power.kicad_sch"
    stale_mcu = output / "sdkconfig.defaults"
    root.write_text("(kicad_sch old-root)", encoding="utf-8")
    stale_sheet.write_text("(kicad_sch stale-sheet)", encoding="utf-8")
    stale_mcu.write_text("CONFIG_OLD_BOARD=y\n", encoding="utf-8")
    record_generation_state(
        output,
        project_name="Transactional",
        spec_path=spec,
        output_dir=output,
        phase="generated",
        artifacts=[root, stale_sheet, stale_mcu],
    )
    return spec, output, root, stale_sheet


def _successful_staged_generation(_spec: dict, *, output_dir: str | Path, **_kwargs) -> dict:
    output = Path(output_dir)
    root = output / "Transactional.kicad_sch"
    validation = output / "validation_report.json"
    root.write_text("(kicad_sch new-root)", encoding="utf-8")
    validation.write_text(json.dumps({"valid": True}), encoding="utf-8")
    # Deliberately return an incomplete legacy list: the public transaction
    # must inventory the complete staging tree instead of trusting it.
    return {
        "output_dir": str(output),
        "project": "Transactional",
        "root_schematic": str(root),
        "files": [str(root)],
        "validation_report": str(validation),
        "valid": True,
    }


def test_success_removes_only_obsolete_owned_files_and_records_complete_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, output, root, stale_sheet = _seed_owned_output(tmp_path / "project")
    stale_mcu = output / "sdkconfig.defaults"
    user_file = output / "customer-notes.txt"
    user_file.write_text("do not touch\n", encoding="utf-8")
    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _successful_staged_generation)

    result = dispatcher.generate_artifacts(
        {"project": "Transactional", "blocks": []},
        output_dir=output,
        spec_path=spec,
    )

    validation = output / "validation_report.json"
    assert root.read_text(encoding="utf-8") == "(kicad_sch new-root)"
    assert not stale_sheet.exists()
    assert not stale_mcu.exists()
    assert user_file.read_text(encoding="utf-8") == "do not touch\n"
    assert set(result["files"]) == {str(root), str(validation)}
    assert Path(result["root_schematic"]) == root
    assert Path(result["validation_report"]) == validation

    state = load_project_state(output)
    assert state is not None
    assert {Path(record["path"]).name for record in state.artifacts} == {
        "Transactional.kicad_sch",
        "validation_report.json",
    }
    summary = get_project_state_summary(output)
    assert summary["status"] == "generated"
    assert summary["reconciliation"]["dirty"] is False


def test_failed_staged_generation_preserves_prior_owned_and_unowned_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, output, root, stale_sheet = _seed_owned_output(tmp_path / "project")
    user_file = output / "customer-notes.txt"
    user_file.write_text("keep me\n", encoding="utf-8")

    def fail_after_partial_write(_spec: dict, *, output_dir: str | Path, **_kwargs):
        staging = Path(output_dir)
        (staging / "partial.kicad_sch").write_text("partial", encoding="utf-8")
        (staging / "circuit-weaver.log").write_text(
            "unique failed-run diagnostic marker\n", encoding="utf-8"
        )
        raise RuntimeError("simulated generator failure")

    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", fail_after_partial_write)

    with pytest.raises(RuntimeError, match="simulated generator failure"):
        dispatcher.generate_artifacts(
            {"project": "Transactional", "blocks": []},
            output_dir=output,
            spec_path=spec,
        )

    assert root.read_text(encoding="utf-8") == "(kicad_sch old-root)"
    assert stale_sheet.read_text(encoding="utf-8") == "(kicad_sch stale-sheet)"
    assert (output / "sdkconfig.defaults").is_file()
    assert user_file.read_text(encoding="utf-8") == "keep me\n"
    assert not (output / "partial.kicad_sch").exists()
    assert (output / "circuit-weaver.log").read_text(encoding="utf-8").count(
        "unique failed-run diagnostic marker"
    ) == 1
    state = load_project_state(output)
    assert state is not None
    assert state.status == "generation_failed"
    assert {Path(record["path"]).name for record in state.artifacts} == {
        "Transactional.kicad_sch",
        "obsolete_power.kicad_sch",
        "sdkconfig.defaults",
    }


def test_successful_staging_refuses_to_overwrite_unowned_path_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, output, root, stale_sheet = _seed_owned_output(tmp_path / "project")
    collision = output / "validation_report.json"
    collision.write_text('{"customer_owned": true}\n', encoding="utf-8")
    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _successful_staged_generation)

    with pytest.raises(FileExistsError, match="not recorded as Circuit Weaver-owned"):
        dispatcher.generate_artifacts(
            {"project": "Transactional", "blocks": []},
            output_dir=output,
            spec_path=spec,
        )

    assert collision.read_text(encoding="utf-8") == '{"customer_owned": true}\n'
    assert root.read_text(encoding="utf-8") == "(kicad_sch old-root)"
    assert stale_sheet.is_file()


def test_publication_rejects_nested_live_parent_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, output, root, stale_sheet = _seed_owned_output(tmp_path / "project")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("do not touch\n", encoding="utf-8")
    try:
        (output / "reports").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symlink creation is unavailable: {exc}")

    def generate_nested_report(_spec: dict, *, output_dir: str | Path, **_kwargs) -> dict:
        staging = Path(output_dir)
        report = staging / "reports" / "validation.json"
        report.parent.mkdir()
        report.write_text('{"valid": true}\n', encoding="utf-8")
        return {"output_dir": str(staging), "project": "Transactional", "files": [str(report)]}

    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", generate_nested_report)

    with pytest.raises(ValueError, match="Refusing to write output outside"):
        dispatcher.generate_artifacts(
            {"project": "Transactional", "blocks": []},
            output_dir=output,
            spec_path=spec,
        )

    assert sentinel.read_text(encoding="utf-8") == "do not touch\n"
    assert not (outside / "validation.json").exists()
    assert root.read_text(encoding="utf-8") == "(kicad_sch old-root)"
    assert stale_sheet.is_file()


def test_failed_state_commit_rolls_back_published_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, output, root, stale_sheet = _seed_owned_output(tmp_path / "project")
    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _successful_staged_generation)
    real_record = project_state.record_generation_state

    def fail_generated_commit(*args, **kwargs):
        if kwargs.get("phase") == "generated":
            raise OSError("simulated state commit failure")
        return real_record(*args, **kwargs)

    monkeypatch.setattr(project_state, "record_generation_state", fail_generated_commit)

    with pytest.raises(OSError, match="state commit failure"):
        dispatcher.generate_artifacts(
            {"project": "Transactional", "blocks": []},
            output_dir=output,
            spec_path=spec,
        )

    assert root.read_text(encoding="utf-8") == "(kicad_sch old-root)"
    assert stale_sheet.read_text(encoding="utf-8") == "(kicad_sch stale-sheet)"
    assert not (output / "validation_report.json").exists()
    state = load_project_state(output)
    assert state is not None
    assert state.status == "generation_failed"


def test_success_merges_staging_diagnostics_into_retained_live_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, output, _root, _stale_sheet = _seed_owned_output(tmp_path / "project")
    live_log = output / "circuit-weaver.log"
    live_log.write_text("prior diagnostic\n", encoding="utf-8")

    def generate_with_unique_log(spec_payload: dict, *, output_dir: str | Path, **kwargs):
        result = _successful_staged_generation(spec_payload, output_dir=output_dir, **kwargs)
        (Path(output_dir) / "circuit-weaver.log").write_text(
            "unique current-run diagnostic marker\n", encoding="utf-8"
        )
        return result

    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", generate_with_unique_log)

    result = dispatcher.generate_artifacts(
        {"project": "Transactional", "blocks": []},
        output_dir=output,
        spec_path=spec,
    )

    content = live_log.read_text(encoding="utf-8")
    assert "prior diagnostic" in content
    assert content.count("unique current-run diagnostic marker") == 1
    assert str(live_log) in result["files"]
    state = load_project_state(output)
    assert state is not None
    log_record = next(record for record in state.artifacts if Path(record["path"]).name == live_log.name)
    assert log_record["kind"] == "generation_log"
    assert log_record["reconciliation_policy"] == "append_only"


def test_transaction_preserves_relative_public_result_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, _output, _root, _stale_sheet = _seed_owned_output(tmp_path / "project")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _successful_staged_generation)

    result = dispatcher.generate_artifacts(
        {"project": "Transactional", "blocks": []},
        output_dir=Path("project") / "output",
        spec_path=spec,
    )

    assert result["output_dir"] == str(Path("project") / "output")
    assert result["root_schematic"] == str(
        Path("project") / "output" / "Transactional.kicad_sch"
    )
    assert all(not Path(path).is_absolute() for path in result["files"])


def test_deep_output_keeps_native_staging_and_replacement_paths_below_max_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A final path that fits Windows must not fail from verbose internal names."""
    filename = "UnseenScale_Multichannel_Analog_Setpoint_Card.kicad_pro"
    # Reproduce the failing workflow's 235-character published project path.
    padding = 235 - len(str(tmp_path / "generated" / filename)) - 1
    assert padding > 0
    parent = tmp_path / ("x" * padding)
    output = parent / "generated"
    observed: list[Path] = []

    def generate(_spec: dict, *, output_dir: str | Path, **_kwargs) -> dict:
        path = Path(output_dir) / filename
        observed.append(path)
        assert len(str(path)) < 260
        path.write_text("native project", encoding="utf-8")
        return {"output_dir": str(output_dir), "project": "Deep", "files": [str(path)]}

    original_replace = dispatcher.os.replace

    def replace(source, destination, *args, **kwargs):
        for candidate in (Path(source), Path(destination)):
            if candidate.name == filename:
                observed.append(candidate)
                assert len(str(candidate)) < 260
        return original_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", generate)
    monkeypatch.setattr(dispatcher.os, "replace", replace)
    # The second generation exercises backup and replacement of owned output.
    for _ in range(2):
        dispatcher.generate_artifacts({"project": "Deep", "blocks": []}, output_dir=output)
    assert (output / filename).read_text(encoding="utf-8") == "native project"
    assert any(path.parent.name.startswith(".cw-b-") for path in observed)
    assert any(path.parent.name.startswith(".cw-s-") for path in observed)


def _rejected_by_final_erc(_spec: dict, *, output_dir: str | Path, **_kwargs):
    """Stage a complete schematic set, then fail exactly as final KiCad ERC does."""
    staging = Path(output_dir)
    (staging / "Transactional.kicad_sch").write_text("(kicad_sch rejected-root)", encoding="utf-8")
    (staging / "power.kicad_sch").write_text("(kicad_sch rejected-sheet)", encoding="utf-8")
    (staging / "Transactional.kicad_pro").write_text("{}", encoding="utf-8")
    (staging / "CircuitWeaver.kicad_sym").write_text("(kicad_symbol_lib)", encoding="utf-8")
    (staging / "sym-lib-table").write_text("(sym_lib_table)", encoding="utf-8")
    (staging / "Transactional_bom.csv").write_text("ref,value\n", encoding="utf-8")
    erc = {
        "status": "ok",
        "schematic": "Transactional.kicad_sch",
        "errors": 1,
        "warnings": 0,
        "skip_reason": "",
        "violations": [
            {
                "type": "power_pin_not_driven",
                "description": "Input Power pin not driven by any Output Power pins",
                "severity": "error",
                "sheet": "/power/",
                "net": "VDD_3P3",
                "items": [{"description": "Symbol U1 Pin 1 [VDD, Power input, Line]", "net": "VDD_3P3"}],
            }
        ],
    }
    (staging / dispatcher.ERC_REPORT_FILENAME).write_text(json.dumps(erc), encoding="utf-8")
    raise dispatcher.KiCadVerificationError("Final KiCad ERC found 1 error(s)", erc=erc)


def _generate(output: Path, spec: Path):
    return dispatcher.generate_artifacts({"project": "Transactional", "blocks": []}, output_dir=output, spec_path=spec)


def test_final_erc_rejection_keeps_the_schematic_apart_from_accepted_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Failing closed used to delete the only file the ERC report referred to.
    spec, output, root, stale_sheet = _seed_owned_output(tmp_path / "project")
    inventory_before = project_state._inventory(tmp_path / "project")
    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _rejected_by_final_erc)

    with pytest.raises(dispatcher.KiCadVerificationError) as info:
        _generate(output, spec)

    rejected = output / dispatcher.REJECTED_OUTPUT_DIR
    kept_root = ".circuit-weaver/rejected/Transactional.kicad_sch"
    assert sorted(path.name for path in rejected.iterdir()) == [
        "CircuitWeaver.kicad_sym",
        "REJECTED.txt",
        "Transactional.kicad_pro",
        "Transactional.kicad_sch",
        "power.kicad_sch",
        "sym-lib-table",
    ]
    assert (rejected / "Transactional.kicad_sch").read_text(encoding="utf-8") == "(kicad_sch rejected-root)"
    assert "not design output" in (rejected / "REJECTED.txt").read_text(encoding="utf-8")
    assert info.value.rejected_schematic == kept_root
    assert kept_root in str(info.value)
    report = json.loads((output / dispatcher.ERC_REPORT_FILENAME).read_text(encoding="utf-8"))
    assert report["rejected_schematic"] == kept_root
    assert (output / report["rejected_schematic"]).is_file()

    # The fail-closed contract is unchanged: nothing rejected is published,
    # the earlier accepted output is intact and still the only recorded one.
    assert root.read_text(encoding="utf-8") == "(kicad_sch old-root)"
    assert stale_sheet.read_text(encoding="utf-8") == "(kicad_sch stale-sheet)"
    assert not (output / "power.kicad_sch").exists()
    assert not (output / "Transactional.kicad_pro").exists()
    assert not (output / "Transactional_bom.csv").exists()
    state = load_project_state(output)
    assert state is not None
    assert state.status == "generation_failed"
    assert {Path(record["path"]).name for record in state.artifacts} == {
        "Transactional.kicad_sch",
        "obsolete_power.kicad_sch",
        "sdkconfig.defaults",
    }
    # Readers of accepted output do not see the rejected set.
    assert project_state._inventory(tmp_path / "project") == inventory_before
    assert project_workflow._hierarchical_schematic_inputs(tmp_path / "project", root) == sorted(
        [root, stale_sheet], key=lambda path: str(path).casefold()
    )
    assert not any(
        ".circuit-weaver" in path.parts for path in project_workflow._custom_footprint_inputs(tmp_path / "project")
    )


def test_final_erc_rejection_leaves_no_schematic_in_a_new_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "project" / "output"
    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _rejected_by_final_erc)

    with pytest.raises(dispatcher.KiCadVerificationError):
        dispatcher.generate_artifacts({"project": "Transactional", "blocks": []}, output_dir=output)

    outside_rejected = [
        path.relative_to(output).as_posix()
        for path in output.rglob("*")
        if path.is_file() and ".circuit-weaver" not in path.relative_to(output).parts
    ]
    assert dispatcher.ERC_REPORT_FILENAME in outside_rejected
    assert not [name for name in outside_rejected if name.endswith((".kicad_sch", ".kicad_pro", ".kicad_sym"))]
    assert (output / dispatcher.REJECTED_OUTPUT_DIR / "Transactional.kicad_sch").is_file()


@pytest.mark.parametrize("next_run", ["fails_for_another_reason", "succeeds"])
def test_rejected_schematic_does_not_outlive_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, next_run: str
) -> None:
    spec, output, _root, _stale_sheet = _seed_owned_output(tmp_path / "project")
    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _rejected_by_final_erc)
    with pytest.raises(dispatcher.KiCadVerificationError):
        _generate(output, spec)
    assert (output / dispatcher.REJECTED_OUTPUT_DIR).is_dir()

    if next_run == "succeeds":
        monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _successful_staged_generation)
        _generate(output, spec)
    else:

        def fail_before_erc(_spec: dict, *, output_dir: str | Path, **_kwargs):
            raise RuntimeError("simulated generator failure")

        monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", fail_before_erc)
        with pytest.raises(RuntimeError, match="simulated generator failure"):
            _generate(output, spec)

    # A schematic from an earlier rejection would misdescribe this run.
    assert not (output / ".circuit-weaver").exists()
    assert not (output / dispatcher.ERC_REPORT_FILENAME).exists()


def test_rejection_never_replaces_a_folder_it_did_not_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, output, root, _stale_sheet = _seed_owned_output(tmp_path / "project")
    foreign = output / dispatcher.REJECTED_OUTPUT_DIR
    foreign.mkdir(parents=True)
    (foreign / "notes.txt").write_text("not ours\n", encoding="utf-8")
    monkeypatch.setattr(dispatcher, "_generate_artifacts_in_place", _rejected_by_final_erc)

    with pytest.raises(dispatcher.KiCadVerificationError) as info:
        _generate(output, spec)

    assert [path.name for path in foreign.iterdir()] == ["notes.txt"]
    assert info.value.rejected_schematic == ""
    assert "rejected_schematic" not in json.loads(
        (output / dispatcher.ERC_REPORT_FILENAME).read_text(encoding="utf-8")
    )
    assert root.read_text(encoding="utf-8") == "(kicad_sch old-root)"
