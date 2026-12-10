from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

import circuit_weaver
import circuit_weaver.autoroute


def test_suite_targets_its_declared_package_and_exports_subprocess_contract() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    source_package = repo_root / "src" / "circuit_weaver"
    source_target = Path(circuit_weaver.__file__).resolve().is_relative_to(source_package)
    mode = os.environ["CIRCUIT_WEAVER_TEST_PACKAGE"]
    assert source_target is (mode == "source")
    assert os.environ["CIRCUIT_WEAVER_TEST_PYTHON"] == sys.executable
    if mode == "source":
        assert os.environ["PYTHONPATH"].split(os.pathsep)[0] == str(repo_root / "src")


def test_python_subprocess_imports_the_same_circuit_weaver_target() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", "import circuit_weaver; print(circuit_weaver.__file__)"],
        capture_output=True,
        check=True,
        text=True,
    )
    assert Path(completed.stdout.strip()).resolve() == Path(circuit_weaver.__file__).resolve()


def test_unclassified_call_phase_skip_fails_the_test_run() -> None:
    test_dir = Path(__file__).parent / f".skip-contract-{uuid4().hex}"
    test_dir.mkdir()
    test_file = test_dir / "test_unclassified_skip.py"
    test_file.write_text(
        "import pytest\n\ndef test_runtime_skip():\n    pytest.skip('unclassified contract fixture')\n",
        encoding="utf-8",
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", str(test_file), "-q"],
            capture_output=True,
            check=False,
            text=True,
        )
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)
    assert completed.returncode != 0
    assert "unclassified pytest skips" in completed.stdout


def test_kicad_cli_fixture_returns_what_the_runtime_discovers(monkeypatch, request) -> None:
    # A KiCad that is installed but not on PATH must reach the tests: the
    # fixture has no lookup of its own to disagree with ``runtime-info``.
    monkeypatch.setattr(circuit_weaver.autoroute, "_find_kicad_cli", lambda: "runtime-discovered-cli")
    assert request.getfixturevalue("kicad_cli") == "runtime-discovered-cli"


def test_kicad_cli_fixture_skips_only_when_the_runtime_finds_no_kicad(monkeypatch, request) -> None:
    monkeypatch.setattr(circuit_weaver.autoroute, "_find_kicad_cli", lambda: None)
    monkeypatch.delenv("CW_REQUIRE_NATIVE_PCB_TESTS", raising=False)
    with pytest.raises(pytest.skip.Exception, match="KiCad CLI is not available"):
        request.getfixturevalue("kicad_cli")


def test_kicad_cli_fixture_fails_when_native_tests_are_required(monkeypatch, request) -> None:
    monkeypatch.setattr(circuit_weaver.autoroute, "_find_kicad_cli", lambda: None)
    monkeypatch.setenv("CW_REQUIRE_NATIVE_PCB_TESTS", "1")
    with pytest.raises(pytest.fail.Exception, match="KiCad CLI is not available"):
        request.getfixturevalue("kicad_cli")


def test_tests_do_not_carry_their_own_kicad_cli_lookup() -> None:
    # PATH-only lookups skipped the board round trips on a default Windows
    # install, and each private install-folder list drifts from the runtime's.
    lookup = re.compile(r"""which\(\s*["']kicad-cli|bin/kicad-cli\.exe""")
    offenders = sorted(
        path.name
        for path in Path(__file__).parent.rglob("*.py")
        if path.resolve() != Path(__file__).resolve() and lookup.search(path.read_text(encoding="utf-8"))
    )
    assert offenders == [], f"use the kicad_cli fixture instead of a private lookup: {offenders}"
