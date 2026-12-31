"""Render a self-contained HTML evidence report for fabrication preflight."""

from __future__ import annotations

import html
import math
from collections.abc import Mapping
from typing import Any

_SECTIONS = (
    ("assembly", "Assembly"),
    ("artwork", "Artwork"),
    ("drills", "Drills and slots"),
    ("stencil", "Paste stencil"),
    ("layout", "Layout budgets"),
)


def _text(value: Any, fallback: str = "—") -> str:
    if value is None or value == "":
        value = fallback
    return html.escape(str(value), quote=True)


def _passed(section: Any) -> bool | None:
    if not isinstance(section, Mapping) or not isinstance(section.get("passed"), bool):
        return None
    return section["passed"]


def _status_class(passed: bool | None) -> str:
    return "unknown" if passed is None else "pass" if passed else "fail"


def _section_status(section: Any) -> tuple[str, str]:
    passed = _passed(section)
    if passed is None:
        return "Incomplete", "unknown"
    findings = section.get("findings", []) if isinstance(section, Mapping) else []
    if isinstance(findings, list):
        severities = {str(item.get("severity", "")).casefold() for item in findings if isinstance(item, Mapping)}
        if "error" in severities:
            return "Failed", "fail"
        if passed and "warning" in severities:
            return "Review required", "review"
    return ("Passed", "pass") if passed else ("Failed", "fail")


def _format_measurement(value: float, unit: str) -> str:
    number = float(value)
    if unit == "mm":
        rendered = f"{number:.6f}".rstrip("0").rstrip(".")
        if number != 0 and float(rendered or "0") == 0:
            return "−<0.000001" if number < 0 else "<0.000001"
        return rendered
    if number.is_integer():
        return str(int(number))
    return f"{number:.6f}".rstrip("0").rstrip(".")


def _counts(section: Any) -> str:
    if not isinstance(section, Mapping) or not isinstance(section.get("counts"), Mapping):
        return ""
    values = section["counts"]
    preferred = (
        "measurements",
        "passed_measurements",
        "layers",
        "matching_layers",
        "expected",
        "matched",
        "expected_pth",
        "found_pth",
        "expected_npth",
        "found_npth",
        "files",
        "vias",
        "pads",
        "routes",
        "profile_edges",
        "closed_contours",
        "pcb_references",
        "electrical_references",
        "expected_bom_references",
        "bom_references",
        "expected_cpl_references",
        "cpl_references",
        "dnp_references",
        "mechanical_or_board_only_references",
        "hand_fit_references",
        "dnp_openings_removed",
    )
    pairs = [
        (key, values[key])
        for key in preferred
        if key in values and isinstance(values[key], (str, int, float)) and not isinstance(values[key], bool)
    ]
    for source_key, label in (("expected", "Expected paste features"), ("actual", "Observed paste features")):
        by_side = values.get(source_key)
        if isinstance(by_side, Mapping):
            total = sum(
                number
                for side_counts in by_side.values()
                if isinstance(side_counts, Mapping)
                for number in side_counts.values()
                if isinstance(number, int) and not isinstance(number, bool)
            )
            pairs.append((label, total))
    if not pairs:
        return ""
    markup = (
        '<dl class="metrics">'
        + "".join(f"<div><dt>{_text(_count_label(key))}</dt><dd>{_text(value)}</dd></div>" for key, value in pairs)
        + "</dl>"
    )
    progress = None
    if (
        isinstance(values.get("measurements"), int)
        and values["measurements"] > 0
        and isinstance(values.get("passed_measurements"), int)
    ):
        progress = ("Measurements passed", values["passed_measurements"], values["measurements"])
    elif (
        isinstance(values.get("layers"), int)
        and values["layers"] > 0
        and isinstance(values.get("matching_layers"), int)
    ):
        progress = ("Artwork layers matched", values["matching_layers"], values["layers"])
    elif isinstance(values.get("expected"), int) and values["expected"] > 0 and isinstance(values.get("matched"), int):
        progress = ("Drills matched", values["matched"], values["expected"])
    if progress:
        label, done, total = progress
        done = max(0, min(done, total))
        markup += (
            f'<p><label for="progress-{_text(label.casefold().replace(" ", "-"))}">{_text(label)}'
            f' <strong>{done} of {total}</strong></label><br>'
            f'<progress id="progress-{_text(label.casefold().replace(" ", "-"))}" '
            f'max="{total}" value="{done}">{done} of {total}</progress></p>'
        )
    return markup


def _count_label(key: str) -> str:
    labels = {
        "pcb_references": "PCB references",
        "expected_bom_references": "Expected BOM references",
        "bom_references": "BOM references",
        "expected_cpl_references": "Expected CPL references",
        "cpl_references": "CPL references",
        "dnp_references": "DNP references",
        "dnp_openings_removed": "DNP openings removed",
        "expected_pth": "Expected PTH drills",
        "found_pth": "Found PTH drills",
        "expected_npth": "Expected NPTH drills",
        "found_npth": "Found NPTH drills",
        "hand_fit_references": "Hand-fit references",
    }
    return labels.get(key, key.replace("_", " ").capitalize())


def _findings(rows: Any) -> str:
    if not isinstance(rows, list) or not rows:
        return '<p class="quiet">No findings were reported.</p>'
    rendered = []
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        severity = str(item.get("severity", "info")).casefold()
        if severity not in {"error", "warning", "info"}:
            severity = "info"
        refs = item.get("references", [])
        section = item.get("section")
        section_label = f'<span class="finding-section">{_text(section)}</span> ' if section else ""
        if isinstance(refs, (list, tuple)):
            reference_html = "".join(f"<li>{_text(ref)}</li>" for ref in refs)
        else:
            reference_html = f"<li>{_text(refs)}</li>" if refs else ""
        rendered.append(
            '<li class="finding">'
            f'{section_label}<span class="severity {severity}">{_text(severity.capitalize())}</span> '
            f'<code>{_text(item.get("code", "finding"))}</code> '
            f'<span>{_text(item.get("message", "No message supplied."))}</span>'
            + (f'<ul class="refs" aria-label="References">{reference_html}</ul>' if reference_html else "")
            + "</li>"
        )
    if not rendered:
        return '<p class="quiet">No findings were reported.</p>'
    return '<ul class="findings">' + "".join(rendered) + "</ul>"


def _layout_budgets(section: Any) -> str:
    if not isinstance(section, Mapping):
        return ""
    measurements = section.get("measurements")
    if not isinstance(measurements, list):
        return ""
    rows = []
    for item in measurements:
        if not isinstance(item, Mapping):
            continue
        observed, limit = item.get("observed"), item.get("limit")
        if (
            isinstance(observed, bool)
            or isinstance(limit, bool)
            or not isinstance(observed, (int, float))
            or not isinstance(limit, (int, float))
            or not math.isfinite(float(observed))
            or not math.isfinite(float(limit))
        ):
            continue
        margin = float(limit) - float(observed)
        unit = str(item.get("unit", ""))
        rows.append(
            (
                margin,
                str(item.get("target", "")),
                str(item.get("kind", "")),
                observed,
                limit,
                unit,
                item.get("source", ""),
                item.get("passed") is True,
            )
        )
    if not rows:
        return ""
    rows.sort(key=lambda row: (row[0], row[1].casefold(), row[2].casefold()))
    body = []
    for margin, target, kind, observed, limit, unit, source, passed in rows:
        state = "Within budget" if passed else "Over budget"
        body.append(
            "<tr>"
            f"<th scope=\"row\">{_text(target)}</th><td>{_text(kind.replace('_', ' '))}</td>"
            f"<td>{_text(_format_measurement(observed, unit))} {_text(unit, '')}</td>"
            f"<td>{_text(_format_measurement(limit, unit))} {_text(unit, '')}</td>"
            f"<td>{_text(_format_measurement(margin, unit))} {_text(unit, '')}</td>"
            f"<td>{_text(source, '')}</td>"
            f"<td><span class=\"status {_status_class(passed)}\">{state}</span></td></tr>"
        )
    return (
        '<div class="table-wrap"><table><caption>Layout budget measurements, sorted by '
        "smallest remaining margin</caption>"
        '<thead><tr><th scope="col">Target</th><th scope="col">Measurement</th>'
        '<th scope="col">Observed</th><th scope="col">Limit</th><th scope="col">Margin</th>'
        '<th scope="col">Source</th><th scope="col">Result</th></tr></thead><tbody>'
        + "".join(body)
        + "</tbody></table></div>"
    )


def render_preflight(report: dict) -> str:
    """Return an accessible, offline HTML rendering of a preflight result."""
    if not isinstance(report, dict):
        raise TypeError("report must be a dictionary")
    checks = report.get("checks") if isinstance(report.get("checks"), Mapping) else {}
    supplied_status = str(report.get("status", "error")).casefold()

    section_cards = []
    for key, title in _SECTIONS:
        if key not in checks:
            continue
        section = checks[key]
        status_label, status_class = _section_status(section)
        description = _counts(section)
        budgets = _layout_budgets(section) if key == "layout" else ""
        section_cards.append(
            f'<section class="panel" aria-labelledby="section-{key}">'
            f'<div class="section-head"><h2 id="section-{key}">{title}</h2>'
            f'<span class="status {status_class}">{status_label}</span></div>'
            f"{description}{budgets}</section>"
        )

    inputs = report.get("inputs", [])
    input_rows = []
    if isinstance(inputs, list):
        for item in inputs:
            if not isinstance(item, Mapping):
                continue
            input_rows.append(
                f"<tr><th scope=\"row\">{_text(item.get('role'))}</th>"
                f"<td>{_text(item.get('name'))}</td><td><code>{_text(item.get('sha256'))}</code></td></tr>"
            )
    empty_input_row = '<tr><td colspan="3">No input hashes supplied.</td></tr>'
    inputs_html = (
        '<div class="table-wrap"><table><caption>Source files used as evidence</caption>'
        '<thead><tr><th scope="col">Role</th><th scope="col">File</th><th scope="col">SHA-256</th></tr></thead>'
        f'<tbody>{"".join(input_rows) or empty_input_row}</tbody></table></div>'
    )

    not_requested = report.get("not_requested", [])
    if isinstance(not_requested, list) and not_requested:
        omitted = "<ul>" + "".join(f"<li>{_text(item)}</li>" for item in not_requested) + "</ul>"
    else:
        omitted = '<p class="quiet">No sections were explicitly marked as not requested.</p>'

    findings = report.get("findings", [])
    totals = report.get("totals") if isinstance(report.get("totals"), Mapping) else {}
    finding_rows = findings if isinstance(findings, list) else []
    error_count = sum(
        1
        for finding in finding_rows
        if isinstance(finding, Mapping) and str(finding.get("severity", "")).casefold() == "error"
    )
    warning_count = sum(
        1
        for finding in finding_rows
        if isinstance(finding, Mapping) and str(finding.get("severity", "")).casefold() == "warning"
    )
    error_total = totals.get("errors", error_count)
    warning_total = totals.get("warnings", warning_count)
    passed = report.get("passed") is True
    if supplied_status in {"error", "incomplete"} or report.get("incomplete") or not checks:
        overall, overall_label = "incomplete", "Incomplete"
    elif supplied_status == "failed" or error_total:
        overall, overall_label = "failed", "Failed"
    elif supplied_status == "review_required" or warning_total or report.get("passed") is False:
        overall, overall_label = "review_required", "Review required"
    elif supplied_status == "passed" and passed:
        overall, overall_label = "passed", "Passed"
    else:
        overall, overall_label = "incomplete", "Incomplete"
    version = report.get("schema_version", "unknown")
    strict = "Strict preflight was enabled." if report.get("strict") is True else "Strict preflight was not enabled."
    global_findings = _findings(findings)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>Fabrication preflight evidence — {_text(report.get("board"))}</title>
<style>
:root {{
  color-scheme: light;
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  color: #17212b;
  background: #f4f7fa;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; line-height: 1.55; }}
main {{ max-width: 1120px; margin: 0 auto; padding: 2rem 1.25rem 3rem; }}
h1, h2, h3 {{ line-height: 1.2; }} h1 {{ margin: 0 0 .4rem; font-size: clamp(1.8rem, 4vw, 2.5rem); }}
h2 {{ margin: 0; font-size: 1.3rem; }} h3 {{ margin: 1.4rem 0 .6rem; font-size: 1rem; }}
p {{ margin: .45rem 0; }} .lede {{ color: #425466; }}
.hero, .panel {{ background: #fff; border: 1px solid #d7e0e8; border-radius: .75rem; box-shadow: 0 2px 8px #17212b0a; }}
.hero {{ padding: 1.5rem; border-top: 5px solid #59758e; }} .hero.passed {{ border-top-color: #18794e; }}
.hero.review_required, .hero.failed {{ border-top-color: #b42318; }}
.hero.incomplete {{ border-top-color: #9a6b00; }}
.panel {{ padding: 1.25rem; margin-top: 1rem; }}
.summary {{ display: flex; align-items: center; flex-wrap: wrap; gap: .65rem 1rem; margin: 1rem 0; }}
.status {{ display: inline-block; border-radius: 999px; padding: .2rem .65rem;
  font-size: .88rem; font-weight: 700; white-space: nowrap; }}
.status.pass {{ color: #125c3b; background: #e6f5ed; }} .status.fail {{ color: #8c1d16; background: #fdecea; }}
.status.review {{ color: #815400; background: #fff3cd; }}
.status.review_required {{ color: #815400; background: #fff3cd; }}
.status.failed {{ color: #8c1d16; background: #fdecea; }}
.status.passed {{ color: #125c3b; background: #e6f5ed; }}
.status.incomplete {{ color: #46586a; background: #edf1f5; }}
.status.unknown {{ color: #46586a; background: #edf1f5; }}
.section-head {{ display: flex; align-items: center; justify-content: space-between; gap: 1rem; }}
.metrics {{ display: flex; flex-wrap: wrap; gap: .6rem; margin: 1rem 0; }}
.metrics div {{ min-width: 8rem; padding: .6rem .8rem; border: 1px solid #e0e7ed;
  border-radius: .45rem; background: #f8fafc; }}
.metrics dt {{ color: #536577; font-size: .8rem; }}
.metrics dd {{ margin: .1rem 0 0; font-weight: 700; font-variant-numeric: tabular-nums; }}
.table-wrap {{ overflow-x: auto; margin: 1rem 0; }}
table {{ width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }}
caption {{ text-align: left; font-weight: 700; padding: .4rem 0 .65rem; }}
th, td {{ padding: .65rem .7rem; text-align: left; vertical-align: top;
  border-bottom: 1px solid #e0e7ed; }}
thead th {{ background: #edf3f7; }} tbody tr:nth-child(even) {{ background: #fafcfd; }}
code {{ overflow-wrap: anywhere; color: #253d52; }}
.findings {{ list-style: none; padding: 0; margin: .5rem 0; }}
.finding {{ padding: .75rem 0; border-top: 1px solid #e8edf1; }}
.severity {{ font-size: .78rem; font-weight: 700; text-transform: uppercase; letter-spacing: .03em; }}
.finding-section {{ color: #536577; font-size: .82rem; }}
.severity.error {{ color: #9b1c14; }} .severity.warning {{ color: #815400; }} .severity.info {{ color: #3d5f7c; }}
.refs {{ margin: .35rem 0 0 1.25rem; color: #536577; }} .quiet {{ color: #536577; }}
.notice {{ padding: .8rem 1rem; border-left: 4px solid #9a6b00; background: #fff8e6; }}
.scope {{ color: #425466; }} footer {{ margin-top: 1.5rem; color: #536577; font-size: .9rem; }}
@media print {{
.table-wrap {{ overflow: visible; }} body {{ font-size: 9pt; }} tr, .finding {{ break-inside: avoid; }}
}}
@media (prefers-reduced-motion: reduce) {{ *, *::before, *::after {{ scroll-behavior: auto !important; }} }}
</style>
</head>
<body>
<main>
<header class="hero {overall}">
<p class="eyebrow">Circuit Weaver · fabrication evidence · schema {_text(version)}</p>
<h1>Preflight report</h1>
<p class="lede">Board <strong>{_text(report.get("board"))}</strong>
{("· KiCad " + _text(report["kicad_version"])) if report.get("kicad_version") else ""}</p>
<div class="summary"><span class="status {overall}">Overall {_text(overall_label)}</span>
<span>{_text(error_total)} errors</span><span>{_text(warning_total)} warnings</span>
<span>{_text(strict)}</span></div>
<p class="notice">Manufacturing approval <strong>Not granted</strong>.
This report covers only the checks listed below. Fabrication requires a separate release decision.</p>
</header>
<section class="panel" aria-labelledby="findings-heading">
<h2 id="findings-heading">Findings</h2>{global_findings}</section>
{('<p class="notice">Incomplete checks include ' + _text(", ".join(report["incomplete"])) + '</p>')
if report.get("incomplete") else ""}
{''.join(section_cards) or '<section class="panel"><h2>Checks</h2><p>No check sections were supplied.</p></section>'}
<section class="panel" aria-labelledby="inputs-heading">
<h2 id="inputs-heading">Evidence inputs</h2>{inputs_html}</section>
<section class="panel" aria-labelledby="omitted-heading">
<h2 id="omitted-heading">Not requested</h2>{omitted}</section>
<section class="panel scope" aria-labelledby="scope-heading">
<h2 id="scope-heading">Scope and review notes</h2>
<p>Check readability, polarity, orientation, panelization and assembly fit with the fabricator.
Run ERC, DRC and electrical validation separately. Review each warning before release.</p>
</section>
<footer>Generated from the supplied preflight report. This file is self-contained and can be opened offline.</footer>
</main>
</body>
</html>"""
