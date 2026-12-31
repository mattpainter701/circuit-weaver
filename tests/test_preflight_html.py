"""Synthetic tests for the dependency-free preflight evidence renderer."""

from circuit_weaver.preflight_html import render_preflight


def _report():
    return {
        "schema_version": 1,
        "status": "review_required",
        "passed": False,
        "manufacturing_approval": False,
        "board": "sensor-board.kicad_pcb",
        "inputs": [{"role": "board", "name": "sensor-board.kicad_pcb", "sha256": "abc123"}],
        "checks": {
            "artwork": {"passed": True, "counts": {"layers": 11, "matching_layers": 11}, "findings": []},
            "stencil": {
                "passed": True,
                "counts": {
                    "expected": {"top": {"U1": 12, "R1": 2}, "bottom": {}},
                    "actual": {"top": {"U1": 12, "R1": 2}, "bottom": {}},
                    "dnp_openings_removed": 3,
                },
                "findings": [],
            },
            "layout": {
                "passed": False,
                "counts": {"measurements": 2, "passed_measurements": 1},
                "measurements": [
                    {
                        "target": "U1.1",
                        "kind": "bypass_distance",
                        "observed": 3.0,
                        "limit": 2.5,
                        "unit": "mm",
                        "source": "U1.1 to C4 same-net pad",
                        "passed": False,
                    },
                    {"target": "USB", "kind": "route_vias", "observed": 1, "limit": 2, "unit": "vias", "passed": True},
                ],
            },
        },
        "findings": [
            {
                "section": "layout",
                "severity": "error",
                "code": "too_far",
                "message": "U1.1 exceeds its bypass budget",
                "references": ["U1.1", "C4"],
            }
        ],
        "not_requested": ["Electrical simulation"],
        "totals": {"errors": 1, "warnings": 0},
        "strict": True,
    }


def test_report_is_self_contained_accessible_and_escapes_untrusted_text():
    report = _report()
    report["board"] = 'board <img src=x onerror="alert(1)">.kicad_pcb'
    report["findings"][0]["message"] = '<script>alert("bad")</script>'
    output = render_preflight(report)
    assert output.startswith("<!doctype html>")
    assert '<html lang="en">' in output
    assert '<meta name="color-scheme" content="light">' in output
    assert "<style>" in output and "<script" not in output
    assert "<img src=x" not in output
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in output
    assert "&lt;script&gt;alert(&quot;bad&quot;)&lt;/script&gt;" in output
    assert "manufacturing approval" in output.lower()
    assert "Not granted" in output
    assert "<caption>Source files used as evidence</caption>" in output
    assert "Electrical simulation" in output
    assert "layout" in output
    assert "Expected paste features" in output
    assert "Observed paste features" in output
    assert "DNP openings removed" in output
    assert "U1</th>" not in output


def test_layout_budgets_are_sorted_by_smallest_margin_and_progress_is_shown():
    output = render_preflight(_report())
    assert "1 of 2" in output
    assert 'max="2" value="1"' in output
    assert "sorted by smallest remaining margin" in output
    assert output.index("U1.1</th>") < output.index("USB</th>")
    assert "-0.5 mm" in output
    assert "U1.1 to C4 same-net pad" in output
    assert 'Observed</th><th scope="col">Limit</th><th scope="col">Margin</th>' in output


def test_assembly_warnings_change_section_state_and_show_counts():
    report = _report()
    report["checks"]["assembly"] = {
        "passed": True,
        "counts": {
            "pcb_references": 12,
            "expected_bom_references": 10,
            "bom_references": 10,
            "dnp_references": 2,
            "hand_fit_references": 1,
        },
        "findings": [{"severity": "warning", "code": "cpl_review", "message": "Confirm placement origin."}],
    }
    report["findings"].append(
        {"section": "assembly", "severity": "warning", "code": "cpl_review", "message": "Confirm placement origin."}
    )
    report["totals"] = {"errors": 1, "warnings": 1}
    output = render_preflight(report)
    assert '<h2 id="section-assembly">Assembly</h2>' in output
    assert '<span class="status review">Review required</span>' in output
    assert "PCB references" in output
    assert "Expected BOM references" in output
    assert "Hand-fit references" in output
    assert output.count("Confirm placement origin.") == 1


def test_failed_incomplete_and_tiny_layout_margin_are_clear():
    report = _report()
    report["status"] = "passed"
    report["passed"] = True
    report["totals"] = {"errors": 0, "warnings": 0}
    report["findings"] = []
    report["checks"]["layout"]["measurements"] = [
        {
            "target": "U2.1",
            "kind": "bypass_distance",
            "observed": 1.0000004,
            "limit": 1.0000005,
            "unit": "mm",
            "source": "U2.1 to C2 pad",
            "passed": True,
        }
    ]
    html = render_preflight(report)
    assert '<span class="status passed">Overall Passed</span>' in html
    assert "&lt;0.000001 mm" in html
    assert "1 mm" in html

    report["status"] = "review_required"
    report["totals"] = {"errors": 0, "warnings": 1}
    assert "Overall Review required" in render_preflight(report)
    report["status"] = "failed"
    report["totals"] = {"errors": 1, "warnings": 0}
    report["passed"] = False
    assert "Overall Failed" in render_preflight(report)
    report["status"] = "error"
    report["totals"] = {"errors": 1, "warnings": 0}
    assert "Overall Incomplete" in render_preflight(report)


def test_absent_sections_are_reported_without_inventing_checks():
    output = render_preflight({"status": "passed", "passed": True, "checks": {}, "findings": [], "not_requested": []})
    assert "No check sections were supplied." in output
    assert "No findings were reported" in output
    assert "Not run" not in output


def test_linked_placement_map_uses_escaped_labels_and_safe_svg_coordinates():
    report = {
        "checks": {
            "layout": {
                "passed": True,
                "measurements": [
                    {
                        "kind": "bypass_distance",
                        "target": "U1.1",
                        "observed": 1.25,
                        "limit": 2,
                        "unit": "mm",
                        "pin_xy_mm": [0, 1],
                        "capacitor_xy_mm": [1.25, 1],
                        "net": '"><script>x</script>',
                        "capacitor_pad": "C2.1",
                        "passed": True,
                    }
                ],
                "map_contours": [[[0, 0], [0, 5], [10, 5], [10, 0]]],
            }
        }
    }
    output = render_preflight(report)
    assert 'href="#measure-0"' in output and 'id="measure-0"' in output
    assert 'href="#pair-0"' in output and 'id="pair-0"' in output
    assert 'fill-rule="evenodd"' in output and "Enlarge map" in output
    assert "<script" not in output and "&lt;script&gt;" in output
    report["checks"]["layout"]["measurements"][0]["pin_xy_mm"] = ['1" onload="bad', 0]
    output = render_preflight(report)
    assert 'href="#pair-' not in output and "onload=" not in output
