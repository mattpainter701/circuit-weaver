from circuit_weaver.drill_audit import audit_drills


def _write_drill(path, body, *, classification="Plated"):
    plating = "PTH" if classification == "Plated" else "NPTH"
    path.write_text(
        f"""M48
; #@! TF.FileFunction,{classification},1,4,{plating}
FMAT,2
METRIC
; #@! TA.AperFunction,{classification},{plating},ComponentDrill
T1C1.000
%
G90
G05
T1
{body}
M30
""",
        encoding="utf-8",
    )
    return path


def _expected(ref="J1", **changes):
    value = {"ref": ref, "plated": True, "x": 10.0, "y": 20.0, "width": 1.0, "length": 1.0, "angle": 0.0}
    value.update(changes)
    return value


def test_round_hit_compares_absolute_metric_coordinates_and_tool_size(tmp_path):
    drill = _write_drill(tmp_path / "holes.drl", "X10.000Y-20.000")
    result = audit_drills([drill], [_expected()])
    assert result["passed"]
    assert result["counts"]["matched"] == 1
    assert result["counts"]["found_pth"] == 1


def test_g85_slot_checks_center_dimensions_and_axis_angle(tmp_path):
    # A 1 mm-wide, 2 mm-long slot at 30 degrees has 1 mm centerline travel.
    drill = _write_drill(tmp_path / "slots.drl", "X9.567Y-20.250G85X10.433Y-19.750")
    expected = _expected(x=10.0, y=20.0, width=1.0, length=2.0, angle=30.0)
    assert audit_drills([drill], [expected])["passed"]
    expected["angle"] = 210.0
    assert audit_drills([drill], [expected])["passed"]  # Slot axes are undirected.


def test_wrong_slot_orientation_and_plating_are_errors(tmp_path):
    drill = _write_drill(tmp_path / "slots.drl", "X10.000Y-19.500G85X10.000Y-20.500")
    expected = _expected(width=1.0, length=2.0, angle=0.0)
    assert "drill_slot_orientation" in {f["code"] for f in audit_drills([drill], [expected])["findings"]}

    wrong = _write_drill(tmp_path / "npth.drl", "X10.000Y-20.000", classification="NonPlated")
    codes = {f["code"] for f in audit_drills([wrong], [_expected()])["findings"]}
    assert "drill_plating_mismatch" in codes


def test_duplicates_missing_extra_and_wrong_size_fail_closed(tmp_path):
    drill = _write_drill(tmp_path / "duplicates.drl", "X10Y-20\nX10Y-20\nX40Y-40")
    expected = [_expected(), _expected("J2", x=30.0, y=30.0)]
    result = audit_drills([drill], expected)
    codes = {f["code"] for f in result["findings"]}
    assert {"extra_drill", "missing_drill"} <= codes
    assert not result["passed"]

    wrong_size = _write_drill(tmp_path / "wrongsize.drl", "X10Y-20")
    wrong_size.write_text(wrong_size.read_text().replace("T1C1.000", "T1C1.200"), encoding="utf-8")
    codes = {f["code"] for f in audit_drills([wrong_size], [_expected()])["findings"]}
    assert any("size" in code for code in codes)


def test_malformed_unsupported_and_unterminated_files_do_not_pass(tmp_path):
    drill = _write_drill(tmp_path / "bad.drl", "X10Y-20G85X11Y-20\nG41")
    drill.write_text(drill.read_text().replace("M30\n", ""), encoding="utf-8")
    codes = {f["code"] for f in audit_drills([drill], [_expected(length=2.0)])["findings"]}
    assert "unsupported_drill_command" in codes
    assert "unterminated_drill_file" in codes

    inch = _write_drill(tmp_path / "inch.drl", "X10Y-20")
    inch.write_text(inch.read_text().replace("METRIC", "INCH"), encoding="utf-8")
    assert not audit_drills([inch], [_expected()])["passed"]


def test_incremental_coordinate_modes_repeat_commands_and_trailing_data_fail_closed(tmp_path):
    for record in (
        "X10Y-20G85X11Y-20R2",
        "R10X10Y-20",
        "G91",
        "G90.1",
        "METRIC,LZ",
    ):
        drill = _write_drill(tmp_path / (str(len(record)) + ".drl"), "X10Y-20\n" + record)
        result = audit_drills([drill], [_expected()])
        assert not result["passed"], record
        assert any(f["severity"] == "error" for f in result["findings"])

    after_end = _write_drill(tmp_path / "after-end.drl", "X10Y-20")
    after_end.write_text(after_end.read_text().replace("M30\n", "M30\nX40Y-40\n"), encoding="utf-8")
    assert "drill_data_after_terminator" in {f["code"] for f in audit_drills([after_end], [_expected()])["findings"]}


def test_finding_codes_are_machine_safe_and_paths_are_sanitized(tmp_path):
    bad = _write_drill(tmp_path / "bad-command.drl", "G41")
    result = audit_drills([bad], [_expected()])
    assert all(" " not in finding["code"] for finding in result["findings"])
    assert all(str(tmp_path) not in finding["message"] for finding in result["findings"])
    missing = tmp_path / "does-not-exist.drl"
    result = audit_drills([missing], [])
    assert all(str(tmp_path) not in finding["message"] for finding in result["findings"])


def test_duplicate_tool_definitions_and_nonfinite_expected_values_fail_closed(tmp_path):
    drill = _write_drill(tmp_path / "duplicate-tool.drl", "X10Y-20")
    drill.write_text(drill.read_text().replace("T1C1.000", "T1C1.000\nT1C1.000"), encoding="utf-8")
    assert "duplicate_drill_tool" in {f["code"] for f in audit_drills([drill], [_expected()])["findings"]}
    assert not audit_drills([drill], [_expected(x=float("inf"))])["passed"]


def test_combined_file_uses_per_tool_plating_metadata(tmp_path):
    path = tmp_path / "combined.drl"
    path.write_text(
        """M48
; #@! TF.FileFunction,Plated,1,4,Through
FMAT,2
METRIC
; #@! TA.AperFunction,Plated,PTH,ComponentDrill
T1C0.800
; #@! TA.AperFunction,NonPlated,NPTH,ComponentDrill
T2C1.000
%
G90
G05
T1
X10Y-20
T2
X30Y-40
M30
""",
        encoding="utf-8",
    )
    expected = [
        _expected(width=0.8, length=0.8),
        _expected("H1", plated=False, x=30.0, y=40.0, width=1.0, length=1.0),
    ]
    assert audit_drills([path], expected)["passed"]


def test_one_reference_can_own_multiple_holes(tmp_path):
    drill = _write_drill(tmp_path / "multi.drl", "X10Y-20\nX11Y-20")
    expected = [_expected(), _expected(x=11.0)]
    assert audit_drills([drill], expected)["passed"]


def test_invalid_expectations_and_empty_input_report_findings():
    result = audit_drills([], [{"ref": "J1", "plated": 1}])
    assert not result["passed"]
    assert {item["code"] for item in result["findings"]} >= {"invalid_expected_hole", "no_drill_files"}


def test_rejects_wrong_layer_span_and_conflicting_plating(tmp_path):
    drill = _write_drill(tmp_path / "board.drl", "X10.0Y-20.0")
    assert not audit_drills([drill], [_expected()], layers=2)["passed"]
    drill.write_text(drill.read_text().replace("Plated,PTH,ComponentDrill", "NonPlated,NPTH,ComponentDrill"))
    assert not audit_drills([drill], [_expected(plated=False)], layers=4)["passed"]
