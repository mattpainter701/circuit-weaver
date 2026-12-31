import csv
import json

import pytest

from circuit_weaver.assembly_audit import audit_assembly


def _fixture(tmp_path):
    pcb = tmp_path / "board.kicad_pcb"
    pcb.write_text(
        """(kicad_pcb
      (footprint "R_0603"
        (layer "F.Cu") (at 10 20 0) (property "Reference" "R1")
        (property "Value" "10k") (pad "1" smd) (pad "2" smd))
      (footprint "R_0603"
        (layer "F.Cu") (at 12 22 0) (property "Reference" "R3")
        (property "Value" "10k") (pad "1" smd) (pad "2" smd))
      (footprint "C_0603"
        (layer "B.Cu") (at 30 40 90) (property "Reference" "C1")
        (property "Value" "DNP 100nF") (pad "1" smd))
      (footprint "Mount"
        (layer "F.Cu") (at 1 2 0) (property "Reference" "H1")
        (attr board_only exclude_from_bom exclude_from_pos_files))
      (footprint "R_0603"
        (layer "F.Cu") (at 2 3 0) (property "Reference" "R2")
        (property "Value" "1k") (attr exclude_from_bom exclude_from_pos_files)
        (pad "1" smd))
    )""",
        encoding="utf-8",
    )
    bom = tmp_path / "bom.csv"
    with bom.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Comment", "Designator"])
        w.writerow(["10k", "R1,R3"])
    cpl = tmp_path / "cpl.csv"
    cpl.write_text(
        "Designator,Mid X,Mid Y,Layer,Rotation\nR1,10mm,-20mm,Top,0\nR3,12mm,-22mm,Top,0\n", encoding="utf-8"
    )
    return pcb, bom, cpl


def test_audit_accepts_grouped_bom_and_hand_fit_exclusion(tmp_path):
    pcb, bom, cpl = _fixture(tmp_path)
    bom.write_text('Comment,Designator\n10k,"R1,R3"\n', encoding="utf-8")
    hand = tmp_path / "hand-fit.csv"
    hand.write_text("Designator,Value\nR2,1k\n", encoding="utf-8")
    report = audit_assembly(pcb, bom, cpl, hand_fit=hand)
    assert report["passed"]
    assert report["counts"]["dnp_references"] == 1
    assert report["counts"]["mechanical_or_board_only_references"] == 1
    assert json.loads(json.dumps(report)) == report


def test_dnp_is_omitted_from_bom_and_cpl(tmp_path):
    pcb, bom, cpl = _fixture(tmp_path)
    bom.write_text("Comment,Designator\n10k,R1\nDNP 100nF,C1\n", encoding="utf-8")
    cpl.write_text(
        "Designator,Mid X,Mid Y,Layer,Rotation\nR1,10mm,-20mm,Top,0\nC1,30mm,-40mm,Bottom,90\n", encoding="utf-8"
    )
    report = audit_assembly(pcb, bom, cpl)
    codes = {finding["code"] for finding in report["findings"]}
    assert not report["passed"]
    assert "dnp_in_bom" in codes
    assert "unexpected_cpl_reference" in codes


def test_duplicate_stale_position_layer_and_count_mismatch_are_reported(tmp_path):
    pcb, bom, cpl = _fixture(tmp_path)
    cpl.write_text(
        "Designator,Mid X,Mid Y,Layer,Rotation\nR1,11mm,-20mm,Bottom,0\nR1,10mm,-20mm,Top,0\nR9,0mm,0mm,Top,0\n",
        encoding="utf-8",
    )
    report = audit_assembly(pcb, bom, cpl)
    codes = {finding["code"] for finding in report["findings"]}
    assert "duplicate_cpl_reference" in codes
    assert "cpl_coordinate_mismatch" in codes
    assert "cpl_layer_mismatch" in codes
    assert "unexpected_cpl_reference" in codes
    assert report["counts"]["expected_cpl_references"] != report["counts"]["cpl_references"]


def test_auxiliary_origin_and_explicit_y_inversion(tmp_path):
    pcb, bom, cpl = _fixture(tmp_path)
    text = pcb.read_text(encoding="utf-8").replace("(kicad_pcb", "(kicad_pcb (setup (aux_axis_origin 1 2))", 1)
    pcb.write_text(text, encoding="utf-8")
    cpl.write_text("Designator,Mid X,Mid Y,Layer,Rotation\nR1,9mm,18mm,Top,0\nR3,11mm,20mm,Top,0\n", encoding="utf-8")
    assert not audit_assembly(pcb, bom, cpl)["findings"]
    cpl.write_text("Designator,Mid X,Mid Y,Layer,Rotation\nR1,9mm,-18mm,Top,0\nR3,11mm,-20mm,Top,0\n", encoding="utf-8")
    assert not audit_assembly(pcb, bom, cpl, invert_y=True)["findings"]


@pytest.mark.parametrize("designator", ["J8 cage", "R1 R2", "", "R1,,R2"])
def test_invalid_designator_tokens_fail_closed(tmp_path, designator):
    pcb, bom, cpl = _fixture(tmp_path)
    escaped = designator.replace('"', '""')
    bom.write_text(f'Comment,Designator\nvalue,"{escaped}"\n', encoding="utf-8")
    report = audit_assembly(pcb, bom, cpl)
    assert not report["passed"]
    assert report["findings"][0]["code"] == "invalid_input"


@pytest.mark.parametrize(
    "cpl_text",
    [
        "Designator,Mid X,Mid Y,Layer,Rotation\nR1,nan,-20,Top,0\n",
        "Designator,Mid X,Mid Y,Layer,Rotation\nR1,10,-20,Top,inf\n",
        "Designator,Mid X,Mid Y,Layer,Rotation\nR1,10,-20,inner,0\n",
        "Designator,Mid X,Mid Y,Layer\nR1,10,-20,Top\n",
    ],
)
def test_invalid_cpl_coordinates_rotation_or_layer_fail_closed(tmp_path, cpl_text):
    pcb, bom, cpl = _fixture(tmp_path)
    cpl.write_text(cpl_text, encoding="utf-8")
    report = audit_assembly(pcb, bom, cpl)
    assert not report["passed"]
    assert report["findings"][0]["code"] == "invalid_input"


@pytest.mark.parametrize(
    "board_text",
    [
        '(kicad_pcb (footprint "R_0603" (layer "F.Cu") (at 0 0 0) (pad "1" smd)))',
        '(kicad_pcb (footprint "R_0603" (layer "F.Cu") (property "Reference" "R1") (pad "1" smd)))',
        '(kicad_pcb (footprint "R_0603" (layer "F.Cu") (at 0 0 nan) (property "Reference" "R1") (pad "1" smd)))',
        '(kicad_pcb (footprint "R_0603" (layer "In1.Cu") (at 0 0 0) (property "Reference" "R1") (pad "1" smd)))',
        '(kicad_pcb (footprint "R_0603" (layer "F.Cu") (at 0 0 0) (property "Reference" "REF**") (pad "1" smd)))',
        "(kicad_pcb)",
    ],
)
def test_missing_reference_position_or_electrical_footprint_fails_closed(tmp_path, board_text):
    pcb, bom, cpl = _fixture(tmp_path)
    pcb.write_text(board_text, encoding="utf-8")
    report = audit_assembly(pcb, bom, cpl)
    assert not report["passed"]
    assert report["findings"][0]["code"] == "invalid_input"


def test_malformed_empty_csv_and_stale_positions_fail_closed(tmp_path):
    pcb, bom, cpl = _fixture(tmp_path)
    bom.write_text("", encoding="utf-8")
    assert not audit_assembly(pcb, bom, cpl)["passed"]
    bom.write_text("Comment,Designator\n10k,R1\n", encoding="utf-8")
    cpl.write_text("Designator,Mid X,Mid Y,Layer,Rotation\n", encoding="utf-8")
    assert not audit_assembly(pcb, bom, cpl)["passed"]


def test_cli_catches_wrong_package_even_with_matching_counts(tmp_path, monkeypatch, capsys):
    import sys

    from circuit_weaver.dispatcher import main

    pcb, bom, cpl = _fixture(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["circuit-weaver", "audit-assembly", str(pcb), "--bom", str(bom), "--cpl", str(cpl), "--invert-y"]
    )
    for package, status in [("R_0603", 0), ("R_0805", 1)]:
        bom.write_text(f'Designator,Footprint\n"R1,R3",{package}\n', encoding="utf-8")
        with pytest.raises(SystemExit) as result:
            main()
        assert result.value.code == status
        report = json.loads(capsys.readouterr().out)
        assert report["passed"] == (status == 0)
        if status:
            assert report["findings"][0]["code"] == "bom_footprint_mismatch"
            assert report["findings"][0]["references"] == ["R1", "R3"]
        else:
            assert not report["findings"]


@pytest.mark.parametrize(
    "csv_text", ["Designator,Comment\nR1\n", "Designator,Designator\nR1,R3\n", 'Designator\n"R1,R3\n']
)
def test_ragged_or_ambiguous_csv_fails_closed(tmp_path, csv_text):
    pcb, bom, cpl = _fixture(tmp_path)
    bom.write_text(csv_text, encoding="utf-8")
    assert audit_assembly(pcb, bom, cpl)["findings"][0]["code"] == "invalid_input"


def test_missing_reference_among_valid_footprints_is_detected(tmp_path):
    pcb, bom, cpl = _fixture(tmp_path)
    source = pcb.read_text(encoding="utf-8")
    pcb.write_text(source.replace('(property "Reference" "C1")', ""), encoding="utf-8")
    assert not audit_assembly(pcb, bom, cpl)["passed"]
