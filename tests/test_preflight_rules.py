import json

from circuit_weaver.preflight_rules import audit_rules


def _geometry():
    return {
        "pads": [
            {"ref": "U1", "pin": "5", "net": "3V3", "x": 10.0, "y": 10.0, "value": "MCU"},
            {"ref": "C1", "pin": "1", "net": "3V3", "x": 12.0, "y": 10.0, "value": "100nF"},
            {"ref": "C1", "pin": "2", "net": "GND", "x": 12.5, "y": 10.0, "value": "100nF"},
            {"ref": "C2", "pin": "1", "net": "3V3", "x": 14.02, "y": 10.0, "value": "100nF"},
            {"ref": "C2", "pin": "2", "net": "GND", "x": 14.52, "y": 10.0, "value": "100nF"},
            {"ref": "C3", "pin": "1", "net": "3V3", "x": 10.5, "y": 10.0, "value": "1uF"},
            {"ref": "C3", "pin": "2", "net": "GND", "x": 11.0, "y": 10.0, "value": "1uF"},
            {"ref": "C4", "pin": "1", "net": "3V3", "x": 10.1, "y": 10.0, "value": "100nF"},
            {"ref": "C4", "pin": "2", "net": "GND", "x": 10.6, "y": 10.0, "value": "100nF"},
            {"ref": "C5", "pin": "1", "net": "5V", "x": 10.01, "y": 10.0, "value": "100nF"},
            {"ref": "C5", "pin": "2", "net": "GND", "x": 10.51, "y": 10.0, "value": "100nF"},
        ],
        "paste": [{"ref": f"C{i}", "dnp": i == 4} for i in range(1, 6)],
        "routes": [
            {"net": "REFCLK", "length": 44.5, "vias": 4, "layers": ["F.Cu", "In1.Cu"]},
            {"net": "GPIO", "length": 0.0, "vias": 0, "layers": []},
        ],
    }


def _bypass(**overrides):
    rule = {
        "pin": "U1.5",
        "net": "3V3",
        "return_net": "GND",
        "capacitors": ["C1", "C2", "C3", "C4", "C5"],
        "max_mm": 4.0,
        "value": "100nF",
    }
    rule.update(overrides)
    return rule


def test_nearest_eligible_fitted_capacitor_and_exact_boundary_pass():
    result = audit_rules(_geometry(), {"bypass": [_bypass()]})
    assert result["passed"]
    assert result["measurements"][0]["observed"] == 2.0
    assert result["measurements"][0]["source"].endswith("C1 same-net pad")
    assert json.loads(json.dumps(result)) == result


def test_unrounded_distance_just_over_limit_fails():
    result = audit_rules(_geometry(), {"bypass": [_bypass(max_mm=4.0, capacitors=["C2"])]})
    measurement = result["measurements"][0]
    assert measurement["observed"] == 4.02
    assert not measurement["passed"]
    assert "bypass_distance_exceeded" in {finding["code"] for finding in result["findings"]}


def test_unqualified_wrong_value_rail_and_dnp_candidates_are_ignored():
    result = audit_rules(_geometry(), {"bypass": [_bypass(capacitors=["C3", "C4", "C5"])]})
    assert not result["passed"]
    assert result["measurements"][0]["observed"] is None
    assert result["findings"][0]["code"] == "bypass_capacitor_missing"


def test_bypass_target_missing_or_wrong_net_fails_closed():
    missing = audit_rules(_geometry(), {"bypass": [_bypass(pin="U9.8")]})
    assert "bypass_pad_missing" in {finding["code"] for finding in missing["findings"]}
    wrong = audit_rules(_geometry(), {"bypass": [_bypass(net="5V")]})
    assert "bypass_pad_net_mismatch" in {finding["code"] for finding in wrong["findings"]}


def test_routes_enforce_length_and_vias_and_allow_zero_via_limit():
    result = audit_rules(_geometry(), {"routes": [{"net": "REFCLK", "max_mm": 45.0, "max_vias": 4}]})
    assert result["passed"]
    assert result["counts"]["passed_measurements"] == 2
    too_many = audit_rules(_geometry(), {"routes": [{"net": "REFCLK", "max_vias": 3}]})
    assert not too_many["passed"]
    zero_ok = audit_rules(_geometry(), {"routes": [{"net": "REFCLK", "max_vias": 0}]})
    assert not zero_ok["passed"]
    assert zero_ok["measurements"][0]["observed"] == 4


def test_missing_zero_length_duplicate_and_ambiguous_routes_fail():
    missing = audit_rules(_geometry(), {"routes": [{"net": "NOPE", "max_mm": 1.0}]})
    assert "route_missing" in {finding["code"] for finding in missing["findings"]}
    zero = audit_rules(_geometry(), {"routes": [{"net": "GPIO", "max_mm": 1.0}]})
    assert "route_zero_length" in {finding["code"] for finding in zero["findings"]}
    geometry = _geometry()
    geometry["routes"].append({"net": "REFCLK", "length": 2.0, "vias": 0})
    ambiguous = audit_rules(geometry, {"routes": [{"net": "REFCLK", "max_vias": 3}]})
    assert "route_ambiguous" in {finding["code"] for finding in ambiguous["findings"]}


def test_invalid_empty_duplicate_and_unknown_rules_fail_closed():
    for plan in (
        {},
        {"bypass": []},
        {"bypass": [_bypass(max_mm=-1)]},
        {"bypass": [_bypass(max_mm=float("nan"))]},
        {"bypass": [_bypass(), _bypass()]},
        {"routes": [{"net": "X", "max_vias": -1}]},
        {"wat": []},
    ):
        result = audit_rules(_geometry(), plan)
        assert not result["passed"]
        assert result["findings"][0]["code"] == "invalid_preflight_rules"


def test_duplicate_pad_identity_and_empty_pad_geometry_are_rejected():
    geometry = _geometry()
    geometry["pads"].append(dict(geometry["pads"][0]))
    assert not audit_rules(geometry, {"bypass": [_bypass()]})["passed"]
    assert audit_rules(geometry, {"routes": [{"net": "REFCLK", "max_vias": 4}]})["passed"]
    geometry["pads"] = []
    assert not audit_rules(geometry, {"routes": [{"net": "REFCLK", "max_vias": 4}]})["passed"]


def test_select_duplicated_land_by_uuid_and_refuse_unknown_uuid():
    geometry = _geometry()
    geometry["pads"][0]["uuid"] = "land1"
    geometry["pads"].append({**geometry["pads"][0], "uuid": "land2", "x": 9.0})
    assert not audit_rules(geometry, {"bypass": [_bypass()]})["passed"]
    assert not audit_rules(geometry, {"bypass": [_bypass(pad_uuid="stale")]})["passed"]
    result = audit_rules(geometry, {"bypass": [_bypass(pad_uuid="land2")]})
    assert result["passed"] and result["measurements"][0]["observed"] == 3.0


def test_require_positive_fitted_evidence_and_literal_values():
    geometry = _geometry()
    assert not audit_rules(geometry, {"bypass": [_bypass(value="100NF")]})["passed"]
    geometry["paste"] = []
    assert not audit_rules(geometry, {"bypass": [_bypass()]})["passed"]
    assert not audit_rules(geometry, {"routes": [{"net": "REFCLK", "max_vias": None}]})["passed"]


def test_map_keeps_exact_pair_coordinates_return_and_native_pad():
    board = _geometry()
    board["map_contours"] = [[[0, 0], [0, 100], [40, 40]]]
    board["pads"][0]["uuid"] = "land1"
    report = audit_rules(board, {"bypass": [_bypass()]})
    assert report["map_contours"] == board["map_contours"]
    pair = report["measurements"][0]
    assert pair["pin_xy_mm"] == [10, 10] and pair["capacitor_xy_mm"] == [12, 10]
    assert pair["capacitor_pad"] == "C1.1" and pair["pad_uuid"] == "land1"
    assert pair["return_net"] == "GND" and pair["net"] == "3V3"
