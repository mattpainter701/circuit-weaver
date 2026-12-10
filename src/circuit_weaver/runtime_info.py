"""Read-only runtime and installation provenance diagnostics."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # Python 3.10
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment,misc]


# Long enough for a cold KiCad start, short enough to keep the report quick.
_PROBE_TIMEOUT_SECONDS = 5.0
_GIT_LOCATION_VARIABLES = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_NAMESPACE",
        "GIT_PREFIX",
    }
)


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _package_version() -> str:
    try:
        from . import __version__

        return __version__
    except ImportError:
        try:
            return metadata.version("circuit-weaver")
        except metadata.PackageNotFoundError:
            return "source-checkout"


def _distribution_version() -> str | None:
    try:
        return metadata.version("circuit-weaver")
    except metadata.PackageNotFoundError:
        return None


def _git_output(directory: Path, *arguments: str) -> str | None:
    """Run one read-only git query; None when git is absent, slow or refuses."""
    git = shutil.which("git")
    if not git:
        return None
    # A hook or wrapper may export another repository's location.
    environment = {key: value for key, value in os.environ.items() if key not in _GIT_LOCATION_VARIABLES}
    try:
        result = subprocess.run(
            [git, "--no-optional-locks", "-C", str(directory), *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
            env=environment,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def _source_revision(package_dir: Path | None = None) -> dict[str, Any]:
    """Name the git commit this package is running from.

    Every value is None unless the package files are tracked by a git
    checkout, so an installed wheel, or a virtual environment that merely sits
    inside some other repository, never borrows a commit that is not its own.
    """
    revision: dict[str, Any] = {"source_commit": None, "source_branch": None, "source_dirty": None}
    package_dir = Path(__file__).resolve().parent if package_dir is None else Path(package_dir)
    try:
        in_work_tree = any((parent / ".git").exists() for parent in (package_dir, *package_dir.parents))
    except OSError:
        return revision
    if not in_work_tree:
        return revision
    if _git_output(package_dir, "ls-files", "--error-unmatch", "--", "__init__.py") is None:
        return revision
    status = _git_output(package_dir, "status", "--porcelain=v2", "--branch", "--untracked-files=no")
    if status is None:
        # Too slow or unsupported: the commit alone is still worth reporting.
        commit = (_git_output(package_dir, "rev-parse", "--verify", "HEAD") or "").strip()
        revision["source_commit"] = commit or None
        return revision
    dirty = False
    for line in status.splitlines():
        if line.startswith("# branch.oid "):
            commit = line.removeprefix("# branch.oid ").strip()
            revision["source_commit"] = None if commit == "(initial)" else commit
        elif line.startswith("# branch.head "):
            branch = line.removeprefix("# branch.head ").strip()
            revision["source_branch"] = None if branch == "(detached)" else branch
        elif line and not line.startswith("#"):
            dirty = True
    if revision["source_commit"] is not None:
        revision["source_dirty"] = dirty
    return revision


def _kicad_python_candidate() -> tuple[str | None, str | None]:
    """Find a configured/known KiCad Python, without importing pcbnew or spawning it."""
    configured = [os.getenv("CIRCUIT_WEAVER_KICAD_PYTHON"), os.getenv("KICAD_PYTHON")]
    known = [
        *(f"C:/Program Files/KiCad/{version}/bin/python.exe" for version in ("10.0", "9.0", "8.0")),
        "/usr/bin/python3",
        "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3",
    ]
    for candidate in dict.fromkeys(str(value) for value in configured if value):
        resolved = shutil.which(candidate)
        if resolved:
            return str(Path(resolved).resolve()), "configured_path"
        path = Path(os.path.expandvars(os.path.expanduser(candidate.strip().strip('"'))))
        if path.is_file():
            return str(path.resolve()), "configured_path"
    for candidate in known:
        resolved = shutil.which(candidate)
        if resolved:
            return str(Path(resolved).resolve()), "known_install_path"
        path = Path(candidate)
        if path.is_file():
            return str(path.resolve()), "known_install_path"
    try:
        pcbnew_spec = importlib.util.find_spec("pcbnew")
    except (ImportError, ValueError):
        pcbnew_spec = None
    if pcbnew_spec is not None:
        return str(Path(sys.executable).resolve()), "current_interpreter_pcbnew_discovered"
    return None, None


def _kicad_cli_version(kicad_cli: str | None) -> str | None:
    """Ask the discovered CLI for its version; None when it cannot be asked.

    KiCad writes default settings on its first start. The probe gets a
    throwaway settings folder so a read-only report leaves the user's alone.
    """
    if not kicad_cli:
        return None
    from .drc_runner import _kicad_cli_version as ask

    try:
        with tempfile.TemporaryDirectory(prefix="cw-runtime-info-", ignore_cleanup_errors=True) as settings:
            text = ask(
                Path(kicad_cli),
                _PROBE_TIMEOUT_SECONDS,
                env={**os.environ, "KICAD_CONFIG_HOME": settings},
            )
    except Exception:  # A diagnostic report must survive any probe failure.
        return None
    lines = (text or "").strip().splitlines()
    return (lines[0].strip()[:200] or None) if lines else None


def _pcbnew_probe(kicad_python: str | None) -> tuple[bool | None, str]:
    """Import pcbnew in the reported interpreter; (verdict, outcome), never raising.

    The verdict is None when nothing answered the question: no interpreter was
    found, or the probe did not finish. False always means a real failure.
    """
    if not kicad_python:
        return None, "not_run"
    from .kicad_bridge import _pcbnew_import_outcome

    try:
        outcome = _pcbnew_import_outcome(kicad_python, _PROBE_TIMEOUT_SECONDS)
    except Exception:  # A diagnostic report must survive any probe failure.
        return None, "probe_error"
    if outcome == "timed_out":
        return None, outcome
    return outcome == "imported", outcome


def _native_tools(*, probe: bool = False) -> dict[str, Any]:
    """Discover optional native tools.

    Paths come from the filesystem alone. With ``probe`` the discovered KiCad
    is also asked for its version and whether its Python imports pcbnew; each
    probe is time-limited and a failure is reported, never raised.
    """
    from .autoroute import _find_freerouting_command, _find_freerouting_jar, _find_java, _find_kicad_cli

    kicad_python, kicad_python_source = _kicad_python_candidate()
    kicad_cli = _find_kicad_cli()
    java = _find_java()
    freerouting_command = _find_freerouting_command()
    freerouting_jar = _find_freerouting_jar()
    kicad_cli_version: str | None = None
    pcbnew_verified, pcbnew_probe = None, "not_run"
    if probe:
        # The two KiCad starts are independent; overlapping them keeps the report quick.
        with ThreadPoolExecutor(max_workers=1) as background:
            version_job = background.submit(_kicad_cli_version, kicad_cli)
            pcbnew_verified, pcbnew_probe = _pcbnew_probe(kicad_python)
            kicad_cli_version = version_job.result()
    return {
        "discovery": "paths_with_kicad_probes" if probe else "path_only_no_version_probe",
        "kicad_python": {
            "path": kicad_python,
            "candidate_source": kicad_python_source if kicad_python else None,
            "found": kicad_python is not None,
            "pcbnew_verified": pcbnew_verified,
            "pcbnew_probe": pcbnew_probe,
        },
        "kicad_cli": {
            "path": kicad_cli,
            "available": kicad_cli is not None,
            "version": kicad_cli_version,
        },
        "java": {"path": java, "available": java is not None},
        "freerouting": {
            "command": freerouting_command,
            "jar_path": str(freerouting_jar) if freerouting_jar is not None else None,
            "available": freerouting_command is not None,
        },
    }


def _skill_installations() -> list[dict[str, Any]]:
    """Describe known skill copies and compare them to this import's bundle."""
    from .skill_installer import (
        _MANIFEST_NAME,
        _build_platform_paths,
        _find_skills_source,
        _managed_target,
        _UnsafeManagedPath,
    )

    source, _ = _find_skills_source()
    canonical: dict[str, str] = {}
    if source is not None:
        for skill_dir in sorted(source.iterdir()):
            if skill_dir.is_dir() and (skill_dir / "SKILL.md").is_file():
                canonical[skill_dir.name] = _sha256(skill_dir / "SKILL.md") or ""

    _, destinations, aliases = _build_platform_paths()
    records: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for platform, root in destinations.items():
        candidate_roots = [root, *(Path(alias) / "skills" for alias in aliases.get(platform, ()))]
        for candidate_root in candidate_roots:
            if not candidate_root.is_dir():
                continue
            for skill_name, expected_hash in canonical.items():
                skill_dir = candidate_root / skill_name
                skill_file = skill_dir / "SKILL.md"
                if not skill_file.exists():
                    continue
                key = (platform, str(skill_dir.resolve(strict=False)))
                if key in seen:
                    continue
                seen.add(key)
                installed_hash = _sha256(skill_file)
                manifest_path = skill_dir / _MANIFEST_NAME
                manifest: dict[str, Any] = {}
                try:
                    value = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if isinstance(value, dict):
                        manifest = value
                except (OSError, json.JSONDecodeError):
                    pass
                file_drift: list[str] = []
                managed_files = manifest.get("files", {})
                if isinstance(managed_files, dict):
                    for relative, installed_digest in managed_files.items():
                        if not isinstance(relative, str) or not isinstance(installed_digest, str):
                            continue
                        try:
                            candidate = _managed_target(skill_dir, relative)
                        except _UnsafeManagedPath:
                            file_drift.append(relative)
                            continue
                        if _sha256(candidate) != installed_digest:
                            file_drift.append(relative)
                drift = []
                if installed_hash != expected_hash:
                    drift.append("skill_content")
                if manifest and manifest.get("package_version") != _package_version():
                    drift.append("package_version")
                if manifest and manifest.get("python_executable") != str(Path(sys.executable).resolve()):
                    drift.append("python_executable")
                if file_drift:
                    drift.append("managed_files")
                records.append(
                    {
                        "platform": platform,
                        "path": str(skill_dir),
                        "installed": True,
                        "provenance": "manifest" if manifest else "legacy_or_unmanaged",
                        "package_version": manifest.get("package_version"),
                        "python_executable": manifest.get("python_executable"),
                        "skill_sha256": installed_hash,
                        "expected_skill_sha256": expected_hash,
                        "file_drift": sorted(file_drift),
                        "drift": sorted(set(drift)),
                    }
                )
    return records


def _audit_mcp_configs() -> list[dict[str, Any]]:
    """Read known JSON client configs and report matching server entries safely."""
    home = Path.home()
    roots = {
        "claude": Path(os.environ.get("CLAUDE_CONFIG_DIR", home / ".claude")),
        "codex": home / ".codex",
        "opencode": Path(os.environ.get("OPENCODE_CONFIG_DIR", home / ".config" / "opencode")),
    }
    candidates = {
        "claude": [
            roots["claude"] / "config.json",
            roots["claude"] / "claude_desktop_config.json",
            home / ".claude.json",
        ],
        "codex": [roots["codex"] / "config.toml", roots["codex"] / "mcp.json"],
        "opencode": [roots["opencode"] / "opencode.json", roots["opencode"] / "config.json"],
    }
    reports: list[dict[str, Any]] = []
    for client, paths in candidates.items():
        for path in paths:
            if not path.is_file():
                continue
            try:
                if path.suffix.lower() == ".toml":
                    if tomllib is None:
                        continue
                    payload = tomllib.loads(path.read_text(encoding="utf-8"))
                elif path.suffix.lower() == ".json":
                    payload = json.loads(path.read_text(encoding="utf-8"))
                else:
                    continue
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            servers = (
                {}
                if not isinstance(payload, dict)
                else (
                    payload.get("mcpServers", {})
                    if "mcpServers" in payload
                    else (payload.get("mcp_servers", payload.get("mcp", {})))
                )
            )
            if not isinstance(servers, dict):
                continue
            for name, value in servers.items():
                if not isinstance(value, dict):
                    continue
                serialized = json.dumps(value, ensure_ascii=False).lower()
                if (
                    "circuit-weaver" not in str(name).lower()
                    and "circuit_weaver" not in serialized
                    and "circuit-weaver" not in serialized
                ):
                    continue
                command = value.get("command")
                args = value.get("args", [])
                if isinstance(command, list):
                    args = command[1:] + (args if isinstance(args, list) else [])
                    command = command[0] if command else None
                # Client launch arguments and environment values may contain credentials.
                # Only report whether this server uses the standard module invocation.
                uses_module = isinstance(args, list) and args[:2] == ["-m", "circuit_weaver.mcp_server"]
                try:
                    matches_python = (
                        isinstance(command, str) and Path(command).resolve() == Path(sys.executable).resolve()
                    )
                except (OSError, RuntimeError, ValueError):
                    matches_python = False
                reports.append(
                    {
                        "client": client,
                        "config_path": str(path),
                        "server_name": str(name),
                        "uses_server_module": uses_module,
                        "matches_current_python": matches_python,
                    }
                )
    return reports


def _mcp_tool_capabilities() -> list[dict[str, str]]:
    """Read MCP tool names, signatures, and descriptions from server source."""
    source_path = Path(__file__).with_name("mcp_server.py")
    try:
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    except (OSError, SyntaxError):
        return []
    tools: list[dict[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr == "tool"
            for decorator in node.decorator_list
        ):
            continue
        signature = ast.unparse(node.args)
        tools.append(
            {
                "name": node.name,
                "signature": f"{node.name}({signature})",
                "description": ast.get_docstring(node) or "",
            }
        )
    return tools


def issue_draft() -> dict[str, Any]:
    """Build a local worksheet. Only explicit scalar diagnostics cross into the report."""
    native = _native_tools()
    return {
        "runtime": {
            "circuit_weaver": _package_version(),
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "mcp_module_found": importlib.util.find_spec("mcp") is not None,
            "tool_discovery": {
                "kicad_python_candidate_found": native["kicad_python"]["found"],
                "kicad_cli_found": native["kicad_cli"]["available"],
                "java_found": native["java"]["available"],
                "freerouting_command_found": native["freerouting"]["available"],
            },
        },
        "stage_and_interface": "",
        "minimal_steps_or_public_fixture": "",
        "expected": "",
        "observed_and_exit_code": "",
        "reviewed_diagnostic_excerpt": "",
        "workaround_or_fix_and_retest": "",
    }


def runtime_info(*, audit_external: bool = False, probe_native: bool = True) -> dict[str, Any]:
    """Return JSON-safe runtime, capability, skill provenance, and MCP details.

    ``audit_external`` enables read-only inspection of known JSON MCP client
    configs. It never changes those files and excludes environment variables.

    ``probe_native`` asks the discovered KiCad for its version and whether its
    Python imports pcbnew. Pass False to report paths only, without starting
    KiCad.
    """
    from . import __version__

    mcp_available = importlib.util.find_spec("mcp") is not None
    module_version = __version__
    distribution_version = _distribution_version()
    if distribution_version is None:
        version_alignment = "source_checkout"
    elif distribution_version == module_version:
        version_alignment = "aligned"
    else:
        version_alignment = "distribution_module_mismatch"
    result: dict[str, Any] = {
        "runtime": {
            "package": "circuit-weaver",
            "package_version": module_version,
            "module_version": module_version,
            "distribution_version": distribution_version,
            "version_alignment": version_alignment,
            "import_path": str(Path(__file__).resolve()),
            **_source_revision(),
            "cli_command": [str(Path(sys.executable).resolve()), "-m", "circuit_weaver"],
            "path_cli_executable": shutil.which("circuit-weaver"),
            "python_executable": str(Path(sys.executable).resolve()),
            "python_version": sys.version.split()[0],
        },
        "capabilities": {
            "mcp": mcp_available,
            "mcp_transport": ["stdio", "sse"] if mcp_available else [],
            "mcp_tools": _mcp_tool_capabilities() if mcp_available else [],
            "native_tools": _native_tools(probe=probe_native),
        },
        "skills": _skill_installations(),
        "mcp": {
            "transport": "stdio",
            "protocol": "Model Context Protocol",
            "command": [str(Path(sys.executable).resolve()), "-m", "circuit_weaver.mcp_server"],
        },
    }
    if audit_external:
        result["client_configs"] = _audit_mcp_configs()
    return result
