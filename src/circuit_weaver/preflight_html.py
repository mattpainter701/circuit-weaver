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


def _xy(value: Any) -> tuple[float, float] | None:
    if (
        not isinstance(value, (tuple, list))
        or len(value) != 2
        or any(type(n) not in (int, float) or not -1e6 < n < 1e6 for n in value)
    ):
        return None
    return float(value[0]), float(value[1])


def _bypass_map(section: Mapping[str, Any]) -> tuple[str, set[int]]:
    """Link pad pairs and their numeric rows, without scripts or external resources."""
    points = []
    segments = []
    for index, item in enumerate(section["measurements"]):
        if not isinstance(item, Mapping) or item.get("kind") != "bypass_distance":
            continue
        p, c = _xy(item.get("pin_xy_mm")), _xy(item.get("capacitor_xy_mm"))
        value, limit = item.get("observed"), item.get("limit")
        if not p or not c or not _xy((value, limit)):
            continue
        points.extend([p, c])
        segments.append((limit - value, index, p, c, item))
    if not segments:
        return "", set()
    paths = []
    contours = section.get("map_contours")
    for contour in contours if isinstance(contours, list) else []:
        if not isinstance(contour, list) or len(contour) < 3:
            continue
        ring = [point for coord in contour if (point := _xy(coord))]
        if len(ring) == len(contour):
            paths.append("M" + "L".join(f"{x:.6f},{y:.6f}" for x, y in ring) + "Z")
            points.extend(ring)
    xs, ys = zip(*points)
    # Uniform scale keeps the distances visually comparable, including on
    # narrow screens. Coordinates use KiCad's top view with Y increasing down.
    x0, y0 = min(xs), min(ys)
    w, h = max(xs) - x0, max(ys) - y0
    unit = max(w / 950, h / 500, 0.001)
    width, height = max(w, unit * 440), max(h, unit * 220)
    left, top = x0 - (width - w) / 2 - 24 * unit, y0 - (height - h) / 2 - 24 * unit
    board = (
        f'<path fill="#e7eff3" fill-rule="evenodd" stroke="#8097a5" stroke-width="{unit}" d="{"".join(paths)}"/>'
        if paths
        else ""
    )
    segments.sort(key=lambda segment: segment[0])
    closest = {i for _, i, *_ in [s for s in segments if s[-1].get("passed")][:3]}
    links = []
    for margin, i, (x, y), (cx, cy), item in reversed(segments):
        label = f'{item["target"]} → {item.get("capacitor_pad","")}'
        tooltip = f'{label} · {item.get("net","")} · {item["observed"]:.4f} mm · {margin:+.4f} mm margin'
        colour = "#ad282a" if not item.get("passed") else "#a35305" if i in closest else "#116761"
        dx, dy = (cx - x) / unit, (cy - y) / unit
        tx = max(84 - (x - left) / unit, min(0, (left + width - x) / unit - 38))
        ty = 32 if (y - top) / unit < 40 else -17
        links.append(
            f'<a id="pair-{i}" href="#measure-{i}" class="pair" aria-label="{_text(tooltip)}">'
            f'<title>{_text(tooltip)}</title><g transform="translate({x} {y}) scale({unit})" color="{colour}">'
            f'<path d="M0 0 L{dx} {dy}" stroke="transparent" stroke-width="14" stroke-linecap="round"/>'
            f'<path d="M0 0 L{dx} {dy}" stroke="currentColor" stroke-width="2.5"/>'
            f'<circle r="4" fill="currentColor" stroke="#fff"/>'
            f'<rect x="{dx-3.2}" y="{dy-3.2}" width="6.4" height="6.4" fill="white" '
            'stroke="currentColor" stroke-width="2"/>'
            f'<g class="callout"><circle r="10" fill="none" stroke="#164ec9" stroke-width="2"/>'
            f'<rect x="{tx-80}" y="{ty-17}" width="160" height="24" rx="5" fill="#14345a"/>'
            f'<text x="{tx}" y="{ty}" text-anchor="middle" fill="white" font-size="13">{_text(label[:22])}</text>'
            "</g></g></a>"
        )
    svg = (
        f'<svg role="group" aria-label="Bypass measurements in board coordinates" '
        f'viewBox="{left} {top} {width+48*unit} {height+48*unit}">{board}{"".join(links)}</svg>'
    )
    return (
        '<figure class="bypass"><figcaption><strong>Bypass placement</strong> · Top view, Y increases down. '
        "Select a pair to see its measurement or a pin in the table to locate it here.</figcaption>"
        '<input type="checkbox" id="enlarge"><label for="enlarge">Enlarge map and scroll</label>'
        '<div class="map-frame" role="region" aria-label="Placement map" tabindex="0">'
        + svg
        + '</div><p>● Supply pad &nbsp; □ Capacitor pad &nbsp; <b style="color:#a35305">Amber</b> marks up to three '
        'passing pairs with the least margin. <b style="color:#ad282a">Red</b> marks failures. '
        "Lines show straight distances, independent of trace routing.</p></figure>",
        {i for _, i, *_ in segments},
    )


def _layout_budgets(section: Any) -> str:
    if not isinstance(section, Mapping):
        return ""
    measurements = section.get("measurements")
    if not isinstance(measurements, list):
        return ""
    diagram, located = _bypass_map(section)
    rows = []
    for index, item in enumerate(measurements):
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
                index,
            )
        )
    if not rows:
        return ""
    rows.sort(key=lambda row: (row[0], row[1].casefold(), row[2].casefold()))
    body = []
    for margin, target, kind, observed, limit, unit, source, passed, index in rows:
        link = f'<a href="#pair-{index}">{_text(target)}</a>' if index in located else _text(target)
        state = "Within budget" if passed else "Over budget"
        body.append(
            f'<tr id="measure-{index}">'
            f"<th scope=\"row\">{link}</th><td>{_text(kind.replace('_', ' '))}</td>"
            f"<td>{_text(_format_measurement(observed, unit))} {_text(unit, '')}</td>"
            f"<td>{_text(_format_measurement(limit, unit))} {_text(unit, '')}</td>"
            f"<td>{_text(_format_measurement(margin, unit))} {_text(unit, '')}</td>"
            f"<td>{_text(source, '')}</td>"
            f"<td><span class=\"status {_status_class(passed)}\">{state}</span></td></tr>"
        )
    return (
        diagram + '<div class="table-wrap"><table><caption>Layout budget measurements, sorted by '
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
.bypass {{ margin: 1.5rem 0; color: #425466; font-size: .92rem; }}
.bypass label {{ display: inline-block; padding: .55rem .4rem; cursor: pointer; }}
.bypass .map-frame {{ overflow: auto; max-height: min(65vh,36rem); background: #f7fafb;
  border: 1px solid #d4e1e7; border-radius: .6rem; }}
.bypass svg {{ display: block; width: 100%; max-height: min(64vh,34rem); }}
@media screen {{
#enlarge:checked ~ .map-frame svg {{ width: max(180%,80rem); max-height: none; }}
}}
.bypass .pair {{ cursor: pointer; scroll-margin-top: 40vh; }}
.bypass .callout {{ visibility: hidden; pointer-events: none; }}
.pair:is(:target, :hover, :focus) .callout {{ visibility: visible; }}
.bypass svg:has(.pair:target) .pair:not(:target,:hover,:focus) {{ opacity: .35; }}
tr:target {{ background: #fff1c8; scroll-margin-top: 25vh; }}
th a {{ color: #145395; text-underline-offset: 3px; }}
@media print {{
.bypass label, #enlarge {{ display: none; }}
.bypass .map-frame {{ overflow: visible; max-height: none; }}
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
