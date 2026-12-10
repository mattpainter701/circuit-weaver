# Report and debug a workflow problem

Start with the first failed step. Save the command, exit code, expected artifact and what you saw instead. For a UI bug include the interface, browser or agent client and the keyboard or pointer action that triggered it.

| Where the failure occurred | What to inspect locally |
| --- | --- |
| Installation or tool discovery | Run `python -m circuit_weaver --version`. On a checkout with lifecycle commands, `runtime-info --json` shows the actual interpreter, installed skill paths, the source commit of a git checkout, the KiCad version and whether KiCad's Python imports `pcbnew`. A discovered tool still needs a successful native invocation. |
| Stopped or interrupted design | Run `circuit-weaver workflow status ./sensor --json` for checkpointed work. Inspect `circuit-weaver log-status ./sensor` and `circuit-weaver log-view ./sensor` for project history. Copy the first actionable diagnostic. |
| Validation or native-tool failure | Keep stdout and stderr separate. Record the failing stage, finding code, exit status and tool version. Reduce private input to a public sample or a small synthetic design. Repeat the same step after the fix. |

From a checkout with this feature, generate a **local draft** in a new file of your choice:

```sh
python -m circuit_weaver runtime-info --issue-draft > my-issue.json
```

The worksheet includes versions, platform, and booleans for MCP and native tool discovery. Fill in the blank fields, review any excerpt you add, and keep the file locally until you choose to share it. On an older install, use `--version` and fill out the same fields by hand. Full runtime output, command histories, and design logs can contain usernames, project paths, customer identifiers or circuit details.

Search the [toolkit tracker](https://github.com/mattpainter701/circuit-weaver/issues) for matching reports. Add new evidence to a match or [report a workflow problem](https://github.com/mattpainter701/circuit-weaver/issues/new?template=workflow-problem.yml). For a broken web page or download use the [website tracker](https://github.com/mattpainter701/circuit-weaver-website/issues). For a sensitive problem, retain the draft privately and arrange an appropriate disclosure channel before sharing.

At handoff, record the issue or local draft, any workaround, and the original command's result after remediation. An unresolved report should say what remains blocked and what result would close it.
