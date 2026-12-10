"""Focused contracts for runtime and skill installation alignment."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from circuit_weaver import drc_runner, kicad_bridge, skill_installer
from circuit_weaver import runtime_info as runtime_info_module


def test_runtime_info_is_json_safe_and_uses_this_interpreter() -> None:
    payload = runtime_info_module.runtime_info()
    json.dumps(payload)

    assert payload["runtime"]["python_executable"] == str(Path(sys.executable).resolve())
    assert payload["runtime"]["import_path"].endswith("runtime_info.py")
    assert payload["runtime"]["package_version"] == payload["runtime"]["module_version"]
    assert payload["runtime"]["version_alignment"] in {"aligned", "distribution_module_mismatch", "source_checkout"}
    assert payload["mcp"]["command"] == [str(Path(sys.executable).resolve()), "-m", "circuit_weaver.mcp_server"]
    assert payload["runtime"]["cli_command"] == [str(Path(sys.executable).resolve()), "-m", "circuit_weaver"]
    capabilities = payload["capabilities"]["mcp_tools"]
    assert len(capabilities) >= 14
    assert {"start_project", "run_workflow", "workflow_status", "cancel_workflow", "library_access"}.issubset(
        {item["name"] for item in capabilities}
    )
    assert all(item["signature"].startswith(item["name"] + "(") for item in capabilities)
    assert all(item["description"] for item in capabilities)
    assert "client_configs" not in payload


def test_install_manifest_binds_interpreter_and_keeps_schema_one_readable(tmp_path: Path) -> None:
    destination_root = tmp_path / "destination"
    skill_dir = destination_root / "demo"
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text("prior skill\n", encoding="utf-8")
    hashes = {"SKILL.md": skill_installer._file_hash(skill_file)}

    skill_installer._write_manifest(skill_dir, "demo", hashes)
    manifest_path = skill_dir / skill_installer._MANIFEST_NAME
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert payload["schema"] == 2
    assert payload["python_executable"] == str(Path(sys.executable).resolve())
    assert payload["python_version"] == sys.version.split()[0]
    assert payload["package_version"] == runtime_info_module._package_version()
    assert payload["package_location"].endswith("circuit_weaver")
    assert payload["mcp_command"] == [str(Path(sys.executable).resolve()), "-m", "circuit_weaver.mcp_server"]
    assert payload["cli_command"] == [str(Path(sys.executable).resolve()), "-m", "circuit_weaver"]
    assert skill_installer._read_manifest(skill_dir, "demo") == hashes

    payload["schema"] = 1
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    assert skill_installer._read_manifest(skill_dir, "demo") == hashes

    source_root = tmp_path / "source"
    source_skill = source_root / "demo"
    source_skill.mkdir(parents=True)
    (source_skill / "SKILL.md").write_text("updated skill\n", encoding="utf-8")
    outcome = skill_installer._copy_skill(source_root, destination_root, "demo")

    assert outcome["status"] == "installed"
    upgraded = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert upgraded["schema"] == 2


def test_external_config_audit_omits_environment_values(tmp_path: Path, monkeypatch) -> None:
    claude = tmp_path / "claude"
    claude.mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config = claude / "config.json"
    config.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "circuit-weaver": {
                        "command": sys.executable,
                        "args": ["-m", "circuit_weaver.mcp_server", "private-positional-value",
                                 "--api-key", "do-not-report-argument"],
                        "env": {"API_TOKEN": "do-not-report"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "missing-opencode"))

    reports = runtime_info_module._audit_mcp_configs()

    assert len(reports) == 1
    assert reports[0]["client"] == "claude"
    assert reports[0]["config_path"] == str(config)
    assert reports[0]["uses_server_module"]
    assert reports[0]["matches_current_python"]
    assert "private-positional-value" not in json.dumps(reports)
    assert "env" not in json.dumps(reports)
    assert "do-not-report" not in json.dumps(reports)
    assert "do-not-report-argument" not in json.dumps(reports)


def test_runtime_reports_distribution_module_version_mismatch(monkeypatch) -> None:
    monkeypatch.setattr(runtime_info_module, "_distribution_version", lambda: "0.35.0")

    payload = runtime_info_module.runtime_info()

    assert payload["runtime"]["version_alignment"] == "distribution_module_mismatch"
    assert payload["runtime"]["distribution_version"] == "0.35.0"
    assert payload["runtime"]["module_version"] != "0.35.0"


def test_runtime_reports_native_tool_paths_without_running_probes(monkeypatch) -> None:
    from circuit_weaver import autoroute

    monkeypatch.setattr(
        runtime_info_module,
        "_kicad_python_candidate",
        lambda: ("C:/KiCad/python.exe", "known_install_path"),
    )
    monkeypatch.setattr(autoroute, "_find_kicad_cli", lambda: "C:/KiCad/kicad-cli.exe")
    monkeypatch.setattr(autoroute, "_find_java", lambda: "C:/Java/bin/java.exe")
    monkeypatch.setattr(autoroute, "_find_freerouting_jar", lambda: Path("C:/Freerouting/freerouting.jar"))
    monkeypatch.setattr(
        autoroute,
        "_find_freerouting_command",
        lambda: ["C:/Java/bin/java.exe", "-jar", "C:/Freerouting/freerouting.jar"],
    )

    def no_launch(*_args, **_kwargs):
        raise AssertionError("path-only discovery must not start a process")

    monkeypatch.setattr(runtime_info_module, "_source_revision", lambda: {})
    monkeypatch.setattr(drc_runner.subprocess, "run", no_launch)
    monkeypatch.setattr(kicad_bridge.subprocess, "run", no_launch)

    native = runtime_info_module.runtime_info(probe_native=False)["capabilities"]["native_tools"]

    assert native["discovery"] == "path_only_no_version_probe"
    # Unprobed is "unknown", not "no": a false here once described machines
    # whose board stages ran fine.
    assert native["kicad_python"] == {
        "path": "C:/KiCad/python.exe",
        "candidate_source": "known_install_path",
        "found": True,
        "pcbnew_verified": None,
        "pcbnew_probe": "not_run",
    }
    assert native["kicad_cli"] == {"path": "C:/KiCad/kicad-cli.exe", "available": True, "version": None}
    assert native["java"]["path"] == "C:/Java/bin/java.exe"
    assert native["freerouting"]["available"] is True
    assert native["freerouting"]["jar_path"] == str(Path("C:/Freerouting/freerouting.jar"))


def _fake_native_paths(monkeypatch) -> None:
    from circuit_weaver import autoroute

    monkeypatch.setattr(
        runtime_info_module, "_kicad_python_candidate", lambda: ("fake-kicad-python", "configured_path")
    )
    monkeypatch.setattr(autoroute, "_find_kicad_cli", lambda: "fake-kicad-cli")
    monkeypatch.setattr(runtime_info_module, "_source_revision", lambda: {})
    monkeypatch.setattr(autoroute, "_find_java", lambda: None)
    monkeypatch.setattr(autoroute, "_find_freerouting_jar", lambda: None)
    monkeypatch.setattr(autoroute, "_find_freerouting_command", lambda: None)


def test_runtime_reports_the_kicad_version_and_a_real_pcbnew_import(monkeypatch) -> None:
    _fake_native_paths(monkeypatch)
    monkeypatch.setenv("KICAD_CONFIG_HOME", "user-kicad-settings")
    launches = []

    def run(command, **options):
        launches.append((command, options))
        if command[1:] == ["version"]:
            return SimpleNamespace(returncode=0, stdout="10.0.4\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="CW_PCBNEW_READY\n", stderr="")

    monkeypatch.setattr(drc_runner.subprocess, "run", run)
    monkeypatch.setattr(kicad_bridge.subprocess, "run", run)

    native = runtime_info_module.runtime_info()["capabilities"]["native_tools"]

    assert native["discovery"] == "paths_with_kicad_probes"
    assert native["kicad_cli"] == {"path": "fake-kicad-cli", "available": True, "version": "10.0.4"}
    assert native["kicad_python"]["pcbnew_verified"] is True
    assert native["kicad_python"]["pcbnew_probe"] == "imported"
    version_options = next(options for command, options in launches if command[1:] == ["version"])
    # Every probe is bounded, and KiCad's first-start settings go to a
    # throwaway folder so a read-only report leaves the user's untouched.
    assert all(0 < options["timeout"] <= 5 for _command, options in launches)
    assert version_options["env"]["KICAD_CONFIG_HOME"] != "user-kicad-settings"
    assert not Path(version_options["env"]["KICAD_CONFIG_HOME"]).exists()


@pytest.mark.parametrize(
    ("failure", "verified", "outcome"),
    [
        (SimpleNamespace(returncode=1, stdout="", stderr="ModuleNotFoundError: pcbnew"), False, "import_failed"),
        (OSError("not an executable"), False, "launch_failed"),
        (subprocess.TimeoutExpired("fake-kicad-python", 5), None, "timed_out"),
        (RuntimeError("unexpected"), None, "probe_error"),
    ],
)
def test_runtime_survives_failed_kicad_probes_and_says_what_happened(
    monkeypatch, failure, verified, outcome
) -> None:
    _fake_native_paths(monkeypatch)

    def run(_command, **_options):
        if isinstance(failure, BaseException):
            raise failure
        return failure

    monkeypatch.setattr(drc_runner.subprocess, "run", run)
    monkeypatch.setattr(kicad_bridge.subprocess, "run", run)

    native = runtime_info_module.runtime_info()["capabilities"]["native_tools"]

    assert native["kicad_cli"] == {"path": "fake-kicad-cli", "available": True, "version": None}
    assert native["kicad_python"]["found"] is True
    # A probe that did not finish answers nothing; only a real failure is False.
    assert native["kicad_python"]["pcbnew_verified"] is verified
    assert native["kicad_python"]["pcbnew_probe"] == outcome


def test_runtime_does_not_probe_a_kicad_it_did_not_find(monkeypatch) -> None:
    from circuit_weaver import autoroute

    _fake_native_paths(monkeypatch)
    monkeypatch.setattr(runtime_info_module, "_kicad_python_candidate", lambda: (None, None))
    monkeypatch.setattr(autoroute, "_find_kicad_cli", lambda: None)

    def no_launch(*_args, **_kwargs):
        raise AssertionError("nothing was discovered to probe")

    monkeypatch.setattr(drc_runner.subprocess, "run", no_launch)
    monkeypatch.setattr(kicad_bridge.subprocess, "run", no_launch)

    native = runtime_info_module.runtime_info()["capabilities"]["native_tools"]

    assert native["kicad_cli"] == {"path": None, "available": False, "version": None}
    assert native["kicad_python"]["found"] is False
    assert native["kicad_python"]["pcbnew_verified"] is None
    assert native["kicad_python"]["pcbnew_probe"] == "not_run"


@pytest.mark.skip_category("optional-tool")
def test_runtime_reports_the_installed_kicad_version(kicad_cli) -> None:
    expected = subprocess.run(
        [kicad_cli, "version"], capture_output=True, text=True, timeout=60, check=True
    ).stdout.strip()

    native = runtime_info_module.runtime_info()["capabilities"]["native_tools"]

    assert native["discovery"] == "paths_with_kicad_probes"
    assert native["kicad_cli"]["version"] == expected.splitlines()[0]
    assert native["kicad_python"]["pcbnew_verified"] is (
        {"imported": True, "import_failed": False, "launch_failed": False}.get(native["kicad_python"]["pcbnew_probe"])
    )


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def _checkout(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "checkout"
    package = repo / "src" / "circuit_weaver"
    package.mkdir(parents=True)
    _git(repo, "init", "-b", "work")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "commit.gpgsign", "false")
    (package / "__init__.py").write_text("__version__ = '0'\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "package")
    return repo, package


@pytest.mark.skip_category("optional-tool")
@pytest.mark.skipif(shutil.which("git") is None, reason="git executable is required")
def test_source_revision_names_the_commit_branch_and_tracked_changes(tmp_path: Path, monkeypatch) -> None:
    repo, package = _checkout(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    # A hook exports its own repository; the report must describe this package's.
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "another-repository" / ".git"))

    assert runtime_info_module._source_revision(package) == {
        "source_commit": head, "source_branch": "work", "source_dirty": False,
    }

    (repo / "notes.txt").write_text("untracked\n", encoding="utf-8")
    assert runtime_info_module._source_revision(package)["source_dirty"] is False

    (package / "__init__.py").write_text("__version__ = '1'\n", encoding="utf-8")
    assert runtime_info_module._source_revision(package) == {
        "source_commit": head, "source_branch": "work", "source_dirty": True,
    }

    monkeypatch.delenv("GIT_DIR")
    _git(repo, "checkout", "--detach", "--force", head)
    assert runtime_info_module._source_revision(package) == {
        "source_commit": head, "source_branch": None, "source_dirty": False,
    }


@pytest.mark.skip_category("optional-tool")
@pytest.mark.skipif(shutil.which("git") is None, reason="git executable is required")
def test_source_revision_is_empty_for_a_package_the_repository_does_not_track(tmp_path: Path) -> None:
    # An installed copy inside a virtual environment that sits in some
    # repository must not be reported as that repository's commit.
    repo, _package = _checkout(tmp_path)
    (repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    installed = repo / ".venv" / "site-packages" / "circuit_weaver"
    installed.mkdir(parents=True)
    (installed / "__init__.py").write_text("__version__ = '0'\n", encoding="utf-8")

    assert runtime_info_module._source_revision(installed) == {
        "source_commit": None, "source_branch": None, "source_dirty": None,
    }


def test_source_revision_is_empty_without_git_and_never_raises(tmp_path: Path, monkeypatch) -> None:
    package = tmp_path / "checkout" / "src" / "circuit_weaver"
    package.mkdir(parents=True)
    (tmp_path / "checkout" / ".git").mkdir()
    empty = {"source_commit": None, "source_branch": None, "source_dirty": None}

    monkeypatch.setattr(runtime_info_module.shutil, "which", lambda _name: None)
    assert runtime_info_module._source_revision(package) == empty

    monkeypatch.setattr(runtime_info_module.shutil, "which", lambda name: name)

    def broken(*_args, **_kwargs):
        raise OSError("git cannot start")

    monkeypatch.setattr(runtime_info_module.subprocess, "run", broken)
    assert runtime_info_module._source_revision(package) == empty

    def slow(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(runtime_info_module.subprocess, "run", slow)
    assert runtime_info_module._source_revision(package) == empty


def test_runtime_info_carries_the_source_revision(monkeypatch) -> None:
    revision = {"source_commit": "0123abc", "source_branch": "work", "source_dirty": True}
    monkeypatch.setattr(runtime_info_module, "_source_revision", lambda: revision)

    runtime = runtime_info_module.runtime_info(probe_native=False)["runtime"]

    assert {key: runtime[key] for key in revision} == revision


def test_kicad_python_discovery_does_not_call_plain_python_a_kicad_runtime(monkeypatch) -> None:
    monkeypatch.delenv("CIRCUIT_WEAVER_KICAD_PYTHON", raising=False)
    monkeypatch.delenv("KICAD_PYTHON", raising=False)
    monkeypatch.setattr(runtime_info_module.shutil, "which", lambda _candidate: None)
    monkeypatch.setattr(Path, "is_file", lambda _path: False)
    monkeypatch.setattr(runtime_info_module.importlib.util, "find_spec", lambda _name: None)

    assert runtime_info_module._kicad_python_candidate() == (None, None)


def test_kicad_python_discovery_prefers_known_install_path_without_probe(monkeypatch) -> None:
    monkeypatch.delenv("CIRCUIT_WEAVER_KICAD_PYTHON", raising=False)
    monkeypatch.delenv("KICAD_PYTHON", raising=False)
    known_path = "C:/Program Files/KiCad/10.0/bin/python.exe"
    monkeypatch.setattr(
        runtime_info_module.shutil,
        "which",
        lambda candidate: known_path if candidate == known_path else None,
    )
    monkeypatch.setattr(Path, "is_file", lambda _path: False)
    monkeypatch.setattr(
        runtime_info_module.importlib.util,
        "find_spec",
        lambda _name: (_ for _ in ()).throw(AssertionError("must not probe current Python when KiCad path exists")),
    )

    path, source = runtime_info_module._kicad_python_candidate()

    assert path == str(Path(known_path).resolve())
    assert source == "known_install_path"


def test_known_legacy_codex_skill_moves_to_canonical_agents_path_safely(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source"
    source_skill = source / "demo"
    source_skill.mkdir(parents=True)
    (source_skill / "SKILL.md").write_text("new canonical skill\n", encoding="utf-8")
    (source_skill / "guide.md").write_text("unchanged support file\n", encoding="utf-8")
    legacy = tmp_path / ".codex" / "skills" / "demo"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text("known old skill\n", encoding="utf-8")
    (legacy / "guide.md").write_text("unchanged support file\n", encoding="utf-8")
    old_hash = skill_installer._file_hash(legacy / "SKILL.md")
    monkeypatch.setitem(skill_installer._LEGACY_PRISTINE_SKILL_MD_HASHES, "demo", frozenset({old_hash}))
    destination_root = tmp_path / ".agents" / "skills"

    outcome = skill_installer._copy_skill(
        source,
        destination_root,
        "demo",
        legacy_source_dir=legacy,
    )

    assert outcome["status"] == "installed"
    assert not legacy.exists()
    assert (destination_root / "demo" / "SKILL.md").read_text(encoding="utf-8") == "new canonical skill\n"
    manifest = json.loads((destination_root / "demo" / skill_installer._MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["schema"] == 2


def test_legacy_codex_skill_with_custom_file_is_not_moved_or_overwritten(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source"
    source_skill = source / "demo"
    source_skill.mkdir(parents=True)
    (source_skill / "SKILL.md").write_text("new canonical skill\n", encoding="utf-8")
    (source_skill / "guide.md").write_text("canonical support file\n", encoding="utf-8")
    legacy = tmp_path / ".codex" / "skills" / "demo"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text("known old skill\n", encoding="utf-8")
    (legacy / "guide.md").write_text("user customization\n", encoding="utf-8")
    old_hash = skill_installer._file_hash(legacy / "SKILL.md")
    monkeypatch.setitem(skill_installer._LEGACY_PRISTINE_SKILL_MD_HASHES, "demo", frozenset({old_hash}))
    destination_root = tmp_path / ".agents" / "skills"

    outcome = skill_installer._copy_skill(
        source,
        destination_root,
        "demo",
        legacy_source_dir=legacy,
    )

    assert outcome["status"] == "conflict"
    assert legacy.is_dir()
    assert (legacy / "guide.md").read_text(encoding="utf-8") == "user customization\n"
    assert not (destination_root / "demo").exists()
