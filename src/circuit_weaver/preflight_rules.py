"""Validate fabrication-preflight design limits against native board geometry."""

from __future__ import annotations

import math
from collections import Counter
from typing import Any


def _finding(code: str, message: str, *references: str) -> dict[str, Any]:
    return {"code": code, "severity": "error", "message": message, "references": list(references)}


def _number(value: Any, name: str, *, minimum: float = 0.0) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result) or result < minimum:
        raise ValueError(f"{name} must be finite and at least {minimum:g}")
    return result


def _reference(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{name} must be a non-empty trimmed string")
    return value


def _parse_pad_id(value: Any) -> tuple[str, str]:
    text = _reference(value, "bypass pin")
    if "." not in text:
        raise ValueError(f"bypass pin {text!r} must use REFERENCE.PIN form")
    ref, pin = text.rsplit(".", 1)
    if not ref or not pin:
        raise ValueError(f"bypass pin {text!r} must use REFERENCE.PIN form")
    return ref, pin


def _validate_geometry(geometry: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(geometry, dict):
        raise ValueError("geometry must be an object")
    pads, paste, routes = geometry.get("pads"), geometry.get("paste"), geometry.get("routes")
    if not isinstance(pads, list) or not pads:
        raise ValueError("geometry.pads must be a non-empty list")
    if not isinstance(paste, list):
        raise ValueError("geometry.paste must be a list")
    if not isinstance(routes, list):
        raise ValueError("geometry.routes must be a list")
    clean_pads: list[dict[str, Any]] = []
    for index, item in enumerate(pads):
        if not isinstance(item, dict):
            raise ValueError(f"geometry.pads[{index}] must be an object")
        ref = _reference(item.get("ref"), f"geometry.pads[{index}].ref")
        if item.get("pin") == "":
            continue  # Unnumbered mechanical pads are not rule targets.
        pin = _reference(item.get("pin"), f"geometry.pads[{index}].pin")
        net = item.get("net")
        if not isinstance(net, str):
            raise ValueError(f"geometry.pads[{index}].net must be a string")
        x = _number(item.get("x"), f"geometry.pads[{index}].x", minimum=-math.inf)
        y = _number(item.get("y"), f"geometry.pads[{index}].y", minimum=-math.inf)
        value = item.get("value", "")
        if not isinstance(value, str):
            raise ValueError(f"geometry.pads[{index}].value must be a string")
        clean_pads.append({**item, "ref": ref, "pin": pin, "net": net, "x": x, "y": y, "value": value})
    for index, item in enumerate(paste):
        if not isinstance(item, dict) or not isinstance(item.get("ref"), str):
            raise ValueError(f"geometry.paste[{index}] must have a reference")
        dnp = item.get("dnp")
        if not isinstance(dnp, bool):
            raise ValueError(f"geometry.paste[{index}].dnp must be boolean")
    clean_routes: list[dict[str, Any]] = []
    for index, item in enumerate(routes):
        if not isinstance(item, dict):
            raise ValueError(f"geometry.routes[{index}] must be an object")
        net = item.get("net")
        if not isinstance(net, str):
            raise ValueError(f"geometry.routes[{index}].net must be a string")
        length = _number(item.get("length"), f"geometry.routes[{index}].length")
        vias_value = item.get("vias")
        if isinstance(vias_value, bool) or not isinstance(vias_value, int) or vias_value < 0:
            raise ValueError(f"geometry.routes[{index}].vias must be a non-negative integer")
        clean_routes.append({**item, "net": net, "length": length, "vias": vias_value})
    return clean_pads, paste, clean_routes


def _validate_bypass(item: Any, index: int) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError(f"bypass[{index}] must be an object")
    allowed = {"pin", "net", "return_net", "capacitors", "max_mm", "value", "pad_uuid"}
    unknown = set(item) - allowed
    missing = {"pin", "net", "return_net", "capacitors", "max_mm"} - set(item)
    if unknown or missing:
        raise ValueError(f"bypass[{index}] has unknown keys {sorted(unknown)} or missing keys {sorted(missing)}")
    ref, pin = _parse_pad_id(item["pin"])
    net = _reference(item["net"], f"bypass[{index}].net")
    return_net = _reference(item["return_net"], f"bypass[{index}].return_net")
    if net == return_net:
        raise ValueError(f"bypass[{index}] net and return_net must differ")
    caps = item["capacitors"]
    if not isinstance(caps, list) or not caps:
        raise ValueError(f"bypass[{index}].capacitors must be a non-empty list")
    cap_refs = [_reference(cap, f"bypass[{index}].capacitors[{pos}]") for pos, cap in enumerate(caps)]
    if len(set(cap_refs)) != len(cap_refs):
        raise ValueError(f"bypass[{index}].capacitors contains duplicate references")
    limit = _number(item["max_mm"], f"bypass[{index}].max_mm")
    value = item.get("value")
    if "value" in item:
        value = _reference(value, f"bypass[{index}].value")
    return {
        "pin": f"{ref}.{pin}",
        "ref": ref,
        "pin_number": pin,
        "pad_uuid": _reference(item["pad_uuid"], f"bypass[{index}].pad_uuid") if "pad_uuid" in item else None,
        "net": net,
        "return_net": return_net,
        "capacitors": cap_refs,
        "max_mm": limit,
        "value": value,
    }


def _validate_route(item: Any, index: int) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError(f"routes[{index}] must be an object")
    allowed = {"net", "max_mm", "max_vias"}
    unknown = set(item) - allowed
    if unknown or "net" not in item or not ("max_mm" in item or "max_vias" in item):
        raise ValueError(f"routes[{index}] has unknown keys {sorted(unknown)} or lacks net and a limit")
    net = _reference(item["net"], f"routes[{index}].net")
    length = _number(item["max_mm"], f"routes[{index}].max_mm") if "max_mm" in item else None
    vias = item.get("max_vias")
    if "max_vias" in item and (isinstance(vias, bool) or not isinstance(vias, int) or vias < 0):
        raise ValueError(f"routes[{index}].max_vias must be a non-negative integer")
    return {"net": net, "max_mm": length, "max_vias": vias}


def audit_rules(geometry: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """Evaluate bypass-distance and routed-net limits using native geometry."""
    findings: list[dict[str, Any]] = []
    measurements: list[dict[str, Any]] = []
    counts = {"bypass_rules": 0, "route_rules": 0, "measurements": 0, "passed_measurements": 0}
    try:
        pads, paste, routes = _validate_geometry(geometry)
        if not isinstance(plan, dict):
            raise ValueError("plan must be an object")
        unknown = set(plan) - {"bypass", "routes"}
        if unknown:
            raise ValueError(f"plan has unknown keys {sorted(unknown)}")
        if not plan:
            raise ValueError("plan must contain bypass or routes rules")
        bypass_rules = plan.get("bypass", [])
        route_rules = plan.get("routes", [])
        if not isinstance(bypass_rules, list) or not isinstance(route_rules, list):
            raise ValueError("plan.bypass and plan.routes must be lists")
        if not bypass_rules and not route_rules:
            raise ValueError("plan must contain at least one rule")
        bypass = [_validate_bypass(item, i) for i, item in enumerate(bypass_rules)]
        route_limits = [_validate_route(item, i) for i, item in enumerate(route_rules)]
        keys = [("bypass", item["pin"], item["pad_uuid"]) for item in bypass]
        keys.extend(("route", item["net"]) for item in route_limits)
        duplicates = [key for key, count in Counter(keys).items() if count > 1]
        if duplicates:
            raise ValueError(f"plan contains duplicate rule {duplicates[0]}")
    except (TypeError, ValueError, OverflowError) as exc:
        findings.append(_finding("invalid_preflight_rules", f"Invalid preflight rules or geometry: {exc}"))
        return {"passed": False, "counts": counts, "findings": findings, "measurements": measurements}

    counts["bypass_rules"] = len(bypass)
    counts["route_rules"] = len(route_limits)
    pad_map: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for pad in pads:
        pad_map.setdefault((pad["ref"], pad["pin"]), []).append(pad)

    # Connector shields and multiple lands often share a number. Resolve ambiguity
    # only for the named targets, and require explicit native fitted status.
    population: dict[str, list[bool]] = {}
    for row in paste:
        population.setdefault(row["ref"], []).append(row["dnp"])
    for rule in bypass:
        target_id = rule["pin"]
        target_matches = pad_map.get((rule["ref"], rule["pin_number"]), [])
        if rule["pad_uuid"] is not None:
            target_matches = [pad for pad in target_matches if pad.get("uuid") == rule["pad_uuid"]]
        if len(target_matches) != 1:
            findings.append(
                _finding(
                    "bypass_pad_missing" if not target_matches else "bypass_pad_ambiguous",
                    f"Target pad {target_id} is {'missing' if not target_matches else 'ambiguous'}",
                    target_id,
                )
            )
            measurements.append(
                {
                    "kind": "bypass_distance",
                    "target": target_id,
                    "observed": None,
                    "limit": rule["max_mm"],
                    "unit": "mm",
                    "source": "target pad unavailable",
                    "passed": False,
                }
            )
            continue
        target = target_matches[0]
        if target["net"] != rule["net"]:
            findings.append(
                _finding(
                    "bypass_pad_net_mismatch",
                    f"Target pad {target_id} is on {target['net']!r}, expected {rule['net']!r}",
                    target_id,
                )
            )
            measurements.append(
                {
                    "kind": "bypass_distance",
                    "target": target_id,
                    "observed": None,
                    "limit": rule["max_mm"],
                    "unit": "mm",
                    "source": "target pad net mismatch",
                    "passed": False,
                }
            )
            continue

        eligible: list[tuple[float, str, dict[str, Any]]] = []
        for cap_ref in rule["capacitors"]:
            if population.get(cap_ref) != [False] or cap_ref == rule["ref"]:
                continue
            cap_pads = [pad for pad in pads if pad["ref"] == cap_ref]
            if len(cap_pads) != 2 or len({pad["pin"] for pad in cap_pads}) != 2:
                continue
            pair = {pad["net"] for pad in cap_pads}
            if pair != {rule["net"], rule["return_net"]}:
                continue
            if rule["value"] is not None and not all(pad["value"] == rule["value"] for pad in cap_pads):
                continue
            candidate_pads = [pad for pad in cap_pads if pad["net"] == rule["net"]]
            if len(candidate_pads) != 1:
                continue
            capacitor_pad = candidate_pads[0]
            distance = math.hypot(capacitor_pad["x"] - target["x"], capacitor_pad["y"] - target["y"])
            eligible.append((distance, cap_ref, capacitor_pad))
        if not eligible:
            findings.append(
                _finding(
                    "bypass_capacitor_missing",
                    f"No named fitted capacitor qualifies for {target_id}",
                    target_id,
                    *rule["capacitors"],
                )
            )
            measurements.append(
                {
                    "kind": "bypass_distance",
                    "target": target_id,
                    "observed": None,
                    "limit": rule["max_mm"],
                    "unit": "mm",
                    "source": "no eligible named capacitor",
                    "passed": False,
                }
            )
            continue
        distance, cap_ref, cap_pad = min(eligible, key=lambda pair: pair[:2])
        passed = distance <= rule["max_mm"]
        measurements.append(
            {
                "kind": "bypass_distance",
                "target": target_id,
                "observed": distance,
                "limit": rule["max_mm"],
                "unit": "mm",
                "source": f"{target_id} to {cap_ref} same-net pad",
                "net": rule["net"],
                "return_net": rule["return_net"],
                "pad_uuid": target.get("uuid", ""),
                "capacitor_pad": f"{cap_ref}.{cap_pad['pin']}",
                "pin_xy_mm": [target["x"], target["y"]],
                "capacitor_xy_mm": [cap_pad["x"], cap_pad["y"]],
                "passed": passed,
            }
        )
        if not passed:
            findings.append(
                _finding(
                    "bypass_distance_exceeded",
                    f"Nearest eligible capacitor {cap_ref} is {distance:.6f} mm from {target_id}, "
                    f"limit {rule['max_mm']:.6f} mm",
                    target_id,
                    cap_ref,
                )
            )

    for rule in route_limits:
        matches = [route for route in routes if route["net"] == rule["net"]]
        if len(matches) != 1:
            findings.append(
                _finding(
                    "route_missing" if not matches else "route_ambiguous",
                    f"Route for net {rule['net']} is {'missing' if not matches else 'ambiguous'}",
                    rule["net"],
                )
            )
            for kind, limit, observed in (
                ("route_length", rule["max_mm"], None),
                ("route_vias", rule["max_vias"], None),
            ):
                if limit is not None:
                    measurements.append(
                        {
                            "kind": kind,
                            "target": rule["net"],
                            "observed": observed,
                            "limit": limit,
                            "unit": "mm" if kind == "route_length" else "vias",
                            "source": "route unavailable",
                            "passed": False,
                        }
                    )
            continue
        route = matches[0]
        if route["length"] <= 0:
            findings.append(
                _finding("route_zero_length", f"Net {rule['net']} has no positive copper route length", rule["net"])
            )
        for kind, limit, observed in (
            ("route_length", rule["max_mm"], route["length"]),
            ("route_vias", rule["max_vias"], route["vias"]),
        ):
            if limit is None:
                continue
            passed = observed <= limit and route["length"] > 0
            measurements.append(
                {
                    "kind": kind,
                    "target": rule["net"],
                    "observed": observed,
                    "limit": limit,
                    "unit": "mm" if kind == "route_length" else "vias",
                    "source": "summed copper excluding via barrels" if kind == "route_length" else "native via count",
                    "passed": passed,
                }
            )
            if observed > limit:
                findings.append(
                    _finding(
                        "route_limit_exceeded",
                        f"Net {rule['net']} {kind} is {observed}, limit {limit}",
                        rule["net"],
                    )
                )

    counts["measurements"] = len(measurements)
    counts["passed_measurements"] = sum(bool(item["passed"]) for item in measurements)
    result = {"passed": not findings, "counts": counts, "findings": findings, "measurements": measurements}
    if bypass and geometry.get("map_contours"):
        result["map_contours"] = geometry["map_contours"]
    return result
