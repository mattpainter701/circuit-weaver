from pathlib import Path

from circuit_weaver.stencil_audit import audit_stencil


def _gerber(side: str, body: str = "") -> str:
    return (
        f"%TF.FileFunction,Paste,{side}*%\n%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\n" "G01*\n%ADD10R,1X1*%\n" + body + "M02*\n"
    )


def _audit(tmp_path: Path, contents: list[tuple[str, str]], expected: list[dict]) -> dict:
    files = []
    for name, content in contents:
        path = tmp_path / name
        path.write_text(content, encoding="ascii")
        files.append(path)
    return audit_stencil(files, expected)


def test_matching_counts_and_empty_expected_side_pass(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        [
            ("top.gtp", _gerber("Top", "%TO.C,U1*%\nX10Y10D03*\n%TO.C,Q1*%\nG36*\nX1Y1D02*\nX2Y2D01*\nG37*\n")),
            ("bottom.gbp", _gerber("Bot")),
        ],
        [{"ref": "U1", "dnp": False, "top": 1, "bottom": 0}, {"ref": "Q1", "dnp": False, "top": 1, "bottom": 0}],
    )
    assert result["passed"]
    assert result["counts"]["actual"]["top"] == {"Q1": 1, "U1": 1}


def test_dnp_leak_and_missing_pad_fail(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        [("top.gtp", _gerber("Top", "%TO.C,R1*%\nX1Y2D03*\n%TO.C,C1*%\n"))],
        [{"ref": "R1", "dnp": True, "top": 2, "bottom": 0}, {"ref": "C1", "dnp": False, "top": 1, "bottom": 0}],
    )
    codes = {finding["code"] for finding in result["findings"]}
    assert not result["passed"]
    assert "dnp_leak" in codes
    assert "paste_count_mismatch" in codes
    assert "R1" not in result["counts"]["expected"]["top"]


def test_fitted_dnp_is_omitted_from_expected_summary(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        [("top.gtp", _gerber("Top"))],
        [{"ref": "U1", "dnp": True, "top": 2, "bottom": 0}],
    )
    assert result["passed"]
    assert result["counts"]["expected"] == {"top": {}, "bottom": {}}


def test_synthetic_roundrect_aperture_macro_does_not_change_feature_count(tmp_path: Path) -> None:
    macro = (
        "%AMRoundRect*\n0 Rectangle with rounded corners*\n"
        "1,1,$1+$1,$2,$3*\n4,1,4,$2,$3,$4,$5,$6,$7,$8,$9,$2,$3,0*%\n"
        "%ADD10RoundRect,0.20X0.30X-0.20X0.30X0.20X-0.30X0.20X-0.30X-0.20X0*%\n"
    )
    result = _audit(
        tmp_path,
        [("top.gtp", _gerber("Top", macro + "%TO.C,U1*%\nG01*\nX1Y2D03*\n"))],
        [{"ref": "U1", "dnp": False, "top": 1, "bottom": 0}],
    )
    assert result["passed"]
    assert result["counts"]["actual"]["top"] == {"U1": 1}


def test_conflicting_or_unsupported_x2_headers_fail(tmp_path: Path) -> None:
    valid = _gerber("Top", "%TO.C,U1*%\nX1Y2D03*\n")
    variants = [
        valid.replace("%MOMM*%", "%MOIN*%"),
        valid.replace("%MOMM*%", "%MOMM*%\n%MOIN*%"),
        valid.replace("%LPD*%", "%LPC*%"),
        valid.replace("%LPD*%", "%LPD*%\n%LPC*%"),
        valid.replace("%TF.FileFunction,Paste,Top*%", "%TF.FileFunction,Paste,Top*%\n%TF.FileFunction,Paste,Bot*%"),
        valid.replace("%FSLAX46Y46*%", "%FSLAX46Y46*%\n%FSTIX46Y46*%"),
    ]
    for index, content in enumerate(variants):
        result = _audit(
            tmp_path,
            [(f"invalid-{index}.gtp", content)],
            [{"ref": "U1", "dnp": False, "top": 1, "bottom": 0}],
        )
        assert not result["passed"]


def test_duplicate_or_nonterminal_eof_fails(tmp_path: Path) -> None:
    base = _gerber("Top", "%TO.C,U1*%\nX1Y2D03*\n")
    for index, suffix in enumerate(("M02*\nM02*\n", "M02*\nG01*\n")):
        result = _audit(tmp_path, [(f"eof-{index}.gtp", base.replace("M02*\n", suffix))], [])
        assert not result["passed"]


def test_interpolated_drawing_outside_region_fails_closed(tmp_path: Path) -> None:
    for index, operation in enumerate(("G01X1Y2D01*", "G02X1Y2D01*", "G03X1Y2D01*")):
        result = _audit(
            tmp_path,
            [(f"stroke-{index}.gtp", _gerber("Top", f"%TO.C,U1*%\n{operation}\n"))],
            [{"ref": "U1", "dnp": False, "top": 1, "bottom": 0}],
        )
        assert not result["passed"]


def test_wrong_side_extra_and_unassigned_fail(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        [
            (
                "top.gtp",
                _gerber("Top", "%TO.C,U1*%\nX1Y1D03*\n%TO.C,X99*%\nX2Y2D03*\n%TD*%\nX3Y3D03*\n"),
            ),
            ("bottom.gbp", _gerber("Bot")),
        ],
        [{"ref": "U1", "dnp": False, "top": 0, "bottom": 1}],
    )
    codes = {finding["code"] for finding in result["findings"]}
    assert {"wrong_side", "extra_reference", "unassigned_paste"} <= codes


def test_unsupported_stroke_fails_closed(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        [("top.gtp", _gerber("Top", "%TO.C,R1*%\nX1Y1D02*\nX2Y2D01*\n"))],
        [{"ref": "R1", "dnp": False, "top": 1, "bottom": 0}],
    )
    assert not result["passed"]
    assert result["findings"][0]["code"] == "unsupported_or_invalid_gerber"


def test_bad_header_and_duplicate_expected_reference_fail(tmp_path: Path) -> None:
    bad = _audit(tmp_path, [("top.gtp", "M02*\n")], [])
    duplicate = audit_stencil(
        [], [{"ref": "R1", "dnp": False, "top": 0, "bottom": 0}, {"ref": "r1", "dnp": False, "top": 0, "bottom": 0}]
    )
    assert not bad["passed"]
    assert not duplicate["passed"]
