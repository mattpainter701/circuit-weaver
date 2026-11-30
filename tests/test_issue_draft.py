"""Exercise the public reporting command and its disclosure boundary."""

import json
import subprocess
import sys

from circuit_weaver import __version__, runtime_info


def test_issue_draft_selects_only_tool_presence(monkeypatch):
    private = "/private/client-design/secret"
    tools = {
        "kicad_python": {"found": False, "path": private},
        "kicad_cli": {"available": True, "path": private},
        "java": {"available": False, "path": private},
        "freerouting": {"available": True, "command": [private]},
    }
    monkeypatch.setattr(runtime_info, "_native_tools", lambda: tools)
    draft = runtime_info.issue_draft()
    assert private not in json.dumps(draft)
    assert draft["runtime"]["tool_discovery"] == {
        "kicad_python_candidate_found": False,
        "kicad_cli_found": True,
        "java_found": False,
        "freerouting_command_found": True,
    }


def test_local_issue_draft_from_cli(tmp_path):
    cmd = [sys.executable, "-m", "circuit_weaver", "runtime-info", "--issue-draft"]
    result = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True, check=True)
    draft = json.loads(result.stdout)
    assert set(draft["runtime"]) == {"circuit_weaver", "python", "platform", "mcp_module_found", "tool_discovery"}
    assert draft["runtime"]["circuit_weaver"] == __version__
    assert draft["reviewed_diagnostic_excerpt"] == ""
    assert list(tmp_path.iterdir()) == []
    assert subprocess.run([*cmd, "--audit-external"], cwd=tmp_path, capture_output=True).returncode == 2
