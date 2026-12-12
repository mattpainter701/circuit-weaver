"""Authored placement regions: which rectangle of the board each part must stay in.

A ``kind: placement_region`` record in ``pcb_constraints`` names a rectangle and
the parts confined to it, either by ground domain (every part whose ground
evidence puts it in that domain) or by explicit ``members``, or both. Placement
keeps the courtyard of every confined part inside its rectangle. The records are
pure data here: this module validates them, resolves which part belongs to which
region, and measures a placement against them. The optimizer enforces them.

Coordinates are millimetres from the top-left corner of the board outline, the
same frame ``kind: placement`` and ``kind: keepout`` use.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

REGION_KIND = "placement_region"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_RECT_KEYS = {
    f"{name}{suffix}"
    for name in ("x", "y", "width", "height", "x1", "y1", "x2", "y2")
    for suffix in ("", "_mm")
}
_ALLOWED_KEYS = {"kind", "type", "id", "target", "domain", "members", "reason", "evidence_ids", *_RECT_KEYS}
# Categories a connector-like part has; a ``J`` reference counts as well.
CONNECTOR_CATEGORIES = frozenset({"connector", "usb", "rf"})
EDGES = ("left", "right", "top", "bottom")


def _kind(raw: Mapping[str, Any]) -> str:
    return str(raw.get("kind") or raw.get("type") or "").strip().lower()


def is_region_record(raw: Any) -> bool:
    return isinstance(raw, Mapping) and _kind(raw) == REGION_KIND


def normalize_placement_region(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    """Validate one ``kind: placement_region`` record, failing closed."""
    from .pcb_keepouts import rectangle_of

    where = f"pcb_constraints[{index}] (placement_region)"
    record = dict(raw)
    unknown = sorted(str(key) for key in set(record) - _ALLOWED_KEYS)
    if unknown:
        raise ValueError(
            f"{where} has unknown key(s) {', '.join(unknown)}. Expected: id, x_mm, y_mm, width_mm, height_mm, "
            "domain and/or members, reason"
        )
    target = str(record.get("target") or "").strip()
    region_id = str(record.get("id") or "").strip()
    if target and region_id and target != region_id:
        raise ValueError(f"{where} names the region by id; target '{target}' differs from id '{region_id}'")
    region_id = region_id or target
    if not _ID_RE.fullmatch(region_id):
        raise ValueError(f"{where}.id must be 1-64 letters, digits, '_', '-' or '.', starting with a letter or digit")
    for key in ("width_mm", "width", "height_mm", "height"):
        value = record.get(key)
        if value is not None and not isinstance(value, bool) and isinstance(value, (int, float)) and value <= 0:
            raise ValueError(f"{where}.{key} must be a positive number of millimetres")
    rectangle = rectangle_of(record)
    if rectangle is None:
        raise ValueError(
            f"{where} must declare a rectangle with positive size: x_mm, y_mm, width_mm, height_mm"
        )
    reason = str(record.get("reason") or "").strip()
    if not reason:
        raise ValueError(f"{where} must state reason (what the region holds and why)")
    domain = record.get("domain")
    if domain is not None and (not isinstance(domain, str) or not domain.strip()):
        raise ValueError(f"{where}.domain must be the name of a ground net, for example GND_ISO")
    domain = domain.strip() if isinstance(domain, str) else ""
    members_raw = record.get("members")
    members: list[str] = []
    if members_raw is not None:
        if not isinstance(members_raw, list) or not all(isinstance(ref, str) and ref.strip() for ref in members_raw):
            raise ValueError(f"{where}.members must be a list of part references, for example [U5, R7]")
        members = [ref.strip() for ref in members_raw]
        if len(set(members)) != len(members):
            raise ValueError(f"{where}.members lists a part twice")
    if not domain and not members:
        raise ValueError(f"{where} must name a ground domain (domain: <ground net>) or list members, or both")
    evidence = record.get("evidence_ids", [])
    if not isinstance(evidence, list):
        raise ValueError(f"{where}.evidence_ids must be a list")
    normalized: dict[str, Any] = {
        "kind": REGION_KIND,
        "target": "",
        "id": region_id,
        **rectangle,
        "reason": reason,
    }
    if domain:
        normalized["domain"] = domain
    if members:
        normalized["members"] = members
    if evidence:
        normalized["evidence_ids"] = list(evidence)
    return normalized


def _overlap(first: Mapping[str, float], second: Mapping[str, float]) -> bool:
    from .pcb_keepouts import rectangles_overlap

    return rectangles_overlap(first, second)


def placement_regions(constraints: Iterable[Any]) -> list[dict[str, Any]]:
    """Return the normalized regions in spec order, rejecting sets that contradict themselves.

    Two regions with one id, two regions that overlap, two regions for one
    ground net, and a part listed under ``members`` of two regions are errors.
    """
    regions: list[dict[str, Any]] = []
    for index, raw in enumerate(constraints or ()):
        if is_region_record(raw):
            regions.append(normalize_placement_region(raw, index))
    seen_ids: set[str] = set()
    seen_domains: dict[str, str] = {}
    seen_members: dict[str, str] = {}
    for position, region in enumerate(regions):
        if region["id"] in seen_ids:
            raise ValueError(f"pcb_constraints: two placement regions share the id '{region['id']}'")
        seen_ids.add(region["id"])
        domain = region.get("domain")
        if domain:
            if domain in seen_domains:
                raise ValueError(
                    f"pcb_constraints: placement regions '{seen_domains[domain]}' and '{region['id']}' "
                    f"both claim ground domain {domain}"
                )
            seen_domains[domain] = region["id"]
        for ref in region.get("members", []):
            if ref in seen_members:
                raise ValueError(
                    f"pcb_constraints: part {ref} is listed in placement regions '{seen_members[ref]}' "
                    f"and '{region['id']}'"
                )
            seen_members[ref] = region["id"]
        for other in regions[:position]:
            if _overlap(region, other):
                raise ValueError(f"pcb_constraints: placement regions '{other['id']}' and '{region['id']}' overlap")
    return regions


def region_bounds(region: Mapping[str, Any]) -> tuple[float, float, float, float]:
    """``(left, top, right, bottom)`` of a normalized region."""
    left, top = float(region["x_mm"]), float(region["y_mm"])
    return left, top, left + float(region["width_mm"]), top + float(region["height_mm"])


def region_outside_board(region: Mapping[str, Any], width_mm: float, height_mm: float) -> bool:
    left, top, right, bottom = region_bounds(region)
    tolerance = 1e-6
    return left < -tolerance or top < -tolerance or right > width_mm + tolerance or bottom > height_mm + tolerance


def touched_edges(
    region: Mapping[str, Any], width_mm: float, height_mm: float, edge_clearance_mm: float = 0.0,
) -> list[str]:
    """Board edges a region reaches: its side lies within the edge clearance of the outline."""
    left, top, right, bottom = region_bounds(region)
    reach = max(0.0, edge_clearance_mm) + 0.01
    found = []
    if left <= reach:
        found.append("left")
    if right >= width_mm - reach:
        found.append("right")
    if top <= reach:
        found.append("top")
    if bottom >= height_mm - reach:
        found.append("bottom")
    return found


def _is_supply_net(net: str, supply_nets: set[str]) -> bool:
    from .component_db import is_ground_net
    from .placement_optimizer import _is_power_rail

    return is_ground_net(net) or net in supply_nets or _is_power_rail(net)


def is_connector_part(ref: str, category: str) -> bool:
    return str(category or "").lower() in CONNECTOR_CATEGORIES or str(ref or "").upper().startswith("J")


def resolve_region_membership(
    regions: list[dict[str, Any]],
    components: Iterable[Any],
    ground_bridges: Iterable[Mapping[str, Any]] | None = None,
    *,
    fixed_refs: Iterable[str] = (),
) -> dict[str, Any]:
    """Decide which region confines each part.

    Membership comes from the region's ground ``domain`` (the parts
    :func:`component_db.partition_ground_domains` puts in it, after
    ``ground_bridges``) and from its explicit ``members``. A part without
    ground evidence follows its support owner, else the region it shares the
    most signal nets with; a tie or no connection leaves it free. Parts that
    span two or more domains are never confined.

    Returns ``regions`` (each with its ``members``), ``assignment`` (ref to
    region id), ``inferred``, ``unconfined``, ``spanning``, ``errors``,
    ``warnings``, ``domains`` and ``uncovered_domains``.
    """
    from .component_db import partition_ground_domains

    components = [comp for comp in components if getattr(comp, "source_ref", "")]
    partition = partition_ground_domains(components, ground_bridges)
    refs = {str(comp.source_ref) for comp in components}
    net_domain = {net: domain["id"] for domain in partition["domains"] for net in domain["ground_nets"]}
    domain_refs = {domain["id"]: list(domain["refs"]) for domain in partition["domains"]}
    spanning = {item["ref"]: list(item["domains"]) for item in partition["spanning"]}
    fixed = set(fixed_refs)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    assignment: dict[str, str] = {}
    source: dict[str, str] = {}
    region_domain: dict[str, str] = {}
    region_by_domain: dict[str, str] = {}

    for region in regions:
        domain = region.get("domain")
        if not domain:
            continue
        domain_id = net_domain.get(domain)
        if domain_id is None:
            errors.append({
                "code": "placement-region-unknown-domain", "subject": region["id"],
                "message": (f"Placement region '{region['id']}' names domain {domain}, which is not a ground net "
                            "of any part in the design"),
            })
            continue
        if domain_id in region_by_domain:
            errors.append({
                "code": "placement-region-duplicate-domain", "subject": region["id"],
                "message": (f"Placement regions '{region_by_domain[domain_id]}' and '{region['id']}' both claim "
                            f"ground domain {domain_id} (the domains are joined by ground_bridges)"),
            })
            continue
        region_by_domain[domain_id] = region["id"]
        region_domain[region["id"]] = domain_id
        for ref in domain_refs.get(domain_id, []):
            assignment[ref] = region["id"]
            source[ref] = "domain"

    for region in regions:
        for ref in region.get("members", []):
            if ref not in refs:
                errors.append({
                    "code": "placement-region-unknown-member", "subject": region["id"],
                    "message": f"Placement region '{region['id']}' lists {ref}, which is not a part of the design",
                })
            elif ref in spanning:
                errors.append({
                    "code": "placement-region-member-spans-domains", "subject": ref,
                    "message": (f"{ref} spans ground domains {', '.join(spanning[ref])} and cannot be confined to "
                                f"placement region '{region['id']}'; fix its position on the barrier instead"),
                })
            elif ref in assignment and assignment[ref] != region["id"]:
                errors.append({
                    "code": "placement-region-member-conflict", "subject": ref,
                    "message": (f"{ref} belongs to placement region '{assignment[ref]}' by its ground domain and is "
                                f"also listed in region '{region['id']}'"),
                })
            else:
                assignment[ref] = region["id"]
                source[ref] = "member"

    # Parts without ground evidence: support owner first, then connection.
    by_ref = {str(comp.source_ref): comp for comp in components}
    supply_nets = {str(net) for comp in components for net in (getattr(comp, "power_pins", {}) or {}).values() if net}
    nets_of: dict[str, set[str]] = {}
    for comp in components:
        nets = {str(net) for net in (*(comp.pin_nets or {}).values(), *(comp.power_pins or {}).values()) if net}
        nets_of[str(comp.source_ref)] = {net for net in nets if not _is_supply_net(net, supply_nets)}
    pending = [ref for ref in partition["unassigned"] if ref in refs and ref not in assignment]
    inferred: list[dict[str, Any]] = []
    reasons: dict[str, str] = {}
    changed = True
    while changed and pending and regions:
        changed = False
        for ref in list(pending):
            owner = str(getattr(by_ref[ref], "placement_parent_ref", "") or "").strip()
            if owner and owner in assignment:
                assignment[ref] = assignment[owner]
                inferred.append({"ref": ref, "region": assignment[ref], "via": "support_owner", "owner": owner})
                pending.remove(ref)
                changed = True
                continue
            if owner:
                reasons[ref] = f"support owner {owner} is not confined to a region"
                continue
            weights: dict[str, int] = {}
            shared: dict[str, set[str]] = {}
            for other, region_id in assignment.items():
                common = nets_of.get(ref, set()) & nets_of.get(other, set())
                if common:
                    weights[region_id] = weights.get(region_id, 0) + len(common)
                    shared.setdefault(region_id, set()).update(common)
            if not weights:
                reasons[ref] = "no signal net shared with a confined part"
                continue
            best = max(weights.values())
            leaders = sorted(region_id for region_id, weight in weights.items() if weight == best)
            if len(leaders) > 1:
                reasons[ref] = f"equally connected to regions {', '.join(leaders)}"
                continue
            assignment[ref] = leaders[0]
            inferred.append({"ref": ref, "region": leaders[0], "via": "connection",
                             "shared_nets": sorted(shared[leaders[0]])})
            pending.remove(ref)
            changed = True
    unconfined = [{"ref": ref, "reason": reasons.get(ref, "no ground evidence")} for ref in sorted(pending)]

    for ref, domains in sorted(spanning.items()):
        if ref not in fixed:
            warnings.append({
                "code": "placement-region-spanning-part-not-fixed", "subject": ref,
                "message": (f"{ref} spans ground domains {', '.join(domains)} and is not confined to a region; "
                            "fix its position on the barrier between its regions with kind: placement x/y"),
            })

    rows = []
    for region in regions:
        members = sorted(ref for ref, region_id in assignment.items() if region_id == region["id"])
        rows.append({
            "id": region["id"], "x_mm": region["x_mm"], "y_mm": region["y_mm"],
            "width_mm": region["width_mm"], "height_mm": region["height_mm"],
            "domain": region.get("domain", ""), "domain_id": region_domain.get(region["id"], ""),
            "explicit_members": list(region.get("members", [])), "reason": region["reason"],
            "members": members,
        })
    uncovered = [domain["id"] for domain in partition["domains"] if domain["id"] not in region_by_domain]
    return {
        "regions": rows,
        "assignment": dict(sorted(assignment.items())),
        "inferred": sorted(inferred, key=lambda row: row["ref"]),
        "unconfined": unconfined,
        "spanning": [
            {"ref": ref, "domains": domains, "fixed": ref in fixed} for ref, domains in sorted(spanning.items())
        ],
        "errors": errors,
        "warnings": warnings,
        "domains": [{"id": domain["id"], "ground_nets": list(domain["ground_nets"]), "refs": list(domain["refs"])}
                    for domain in partition["domains"]],
        "uncovered_domains": uncovered if len(partition["domains"]) > 1 else [],
    }


def design_region_review(pcb_constraints: Iterable[Any], components: Iterable[Any],
                         ground_bridges: Iterable[Mapping[str, Any]] | None = None) -> dict[str, Any] | None:
    """Check a design's placement regions before any placement; ``None`` without regions.

    ``components`` should be the placement inventory (primary and generated
    support parts). Returns ``errors`` and ``warnings`` as ``{code, subject,
    message}`` rows and a ``summary`` for ``placement_readiness.json``. Exact
    courtyard checks need real footprint geometry and happen at placement.
    """
    from .placement_optimizer import _position_values, board_dimensions_from_constraints

    constraints = [raw for raw in (pcb_constraints or ()) if isinstance(raw, Mapping)]
    if not any(is_region_record(raw) for raw in constraints):
        return None
    regions = placement_regions(constraints)
    fixed: dict[str, tuple[float, float]] = {}
    for raw in constraints:
        if _kind(raw) not in {"", "placement"}:
            continue
        target = str(raw.get("target") or raw.get("ref") or "").strip()
        x, y = _position_values(raw)
        if target and x is not None and y is not None:
            fixed[target] = (x, y)
    membership = resolve_region_membership(regions, list(components), ground_bridges, fixed_refs=fixed)
    errors = list(membership["errors"])
    width, height = board_dimensions_from_constraints(constraints)
    if width is None or height is None:
        errors.append({
            "code": "placement-region-without-board", "subject": "board",
            "message": ("Placement regions are board coordinates, but the design declares no board outline "
                        "(kind: placement, target: board, board_width_mm, board_height_mm)"),
        })
    else:
        for region in regions:
            if region_outside_board(region, width, height):
                errors.append({
                    "code": "placement-region-outside-board", "subject": region["id"],
                    "message": f"Placement region '{region['id']}' lies outside the {width:g} x {height:g} mm board",
                })
    for row in membership["regions"]:
        left, top, right, bottom = region_bounds(row)
        for ref in row["members"]:
            if ref in fixed:
                x, y = fixed[ref]
                if not (left <= x <= right and top <= y <= bottom):
                    errors.append({
                        "code": "placement-region-fixed-part-outside", "subject": ref,
                        "message": (f"{ref} is fixed at ({x:g}, {y:g}) mm, outside placement region '{row['id']}' "
                                    "it is confined to"),
                    })
    summary = {
        "regions": [{key: row[key] for key in ("id", "x_mm", "y_mm", "width_mm", "height_mm", "domain",
                                               "domain_id", "reason", "members")} for row in membership["regions"]],
        "inferred_memberships": membership["inferred"],
        "unconfined_parts": membership["unconfined"],
        "spanning_parts": membership["spanning"],
        "uncovered_domains": membership["uncovered_domains"],
        "measurement": "Measured by the place stage (placement_result regions block).",
    }
    return {"errors": errors, "warnings": list(membership["warnings"]), "summary": summary,
            "inferred": membership["inferred"]}


def courtyard_clearance(first: tuple[float, float, float, float], second: tuple[float, float, float, float]) -> float:
    """Edge-to-edge distance between two ``(left, top, right, bottom)`` boxes; 0 when they touch or overlap."""
    dx = max(0.0, max(first[0], second[0]) - min(first[2], second[2]))
    dy = max(0.0, max(first[1], second[1]) - min(first[3], second[3]))
    return math.hypot(dx, dy)


def measure_domain_separation(
    domains: list[Mapping[str, Any]],
    boxes: Mapping[str, tuple[float, float, float, float]],
) -> dict[str, Any]:
    """Measure how far apart the placed courtyards of different ground domains are.

    ``boxes`` maps a reference to its placed courtyard ``(left, top, right,
    bottom)``. Only parts that belong to exactly one domain are counted.
    """
    from .placement_readiness import _placed_domain_extents

    centres = {ref: ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2) for ref, box in boxes.items()}
    extents = _placed_domain_extents([dict(domain) for domain in domains], centres)
    closest: dict[str, Any] | None = None
    for index, first in enumerate(domains):
        for second in domains[index + 1:]:
            for left_ref in first["refs"]:
                if left_ref not in boxes:
                    continue
                for right_ref in second["refs"]:
                    if right_ref not in boxes:
                        continue
                    distance = courtyard_clearance(boxes[left_ref], boxes[right_ref])
                    if closest is None or distance < closest["distance_mm"]:
                        closest = {"distance_mm": distance, "refs": [left_ref, right_ref],
                                   "domains": [first["id"], second["id"]]}
    if closest is not None:
        closest["distance_mm"] = round(closest["distance_mm"], 3)
    return {
        "overlapping_domain_pairs": extents["overlapping_domain_pairs"],
        "domain_extents": extents["domains"],
        "extent_model": extents["model"],
        "min_inter_domain_courtyard_distance_mm": closest["distance_mm"] if closest else None,
        "closest_inter_domain_pair": closest,
    }


__all__ = [
    "CONNECTOR_CATEGORIES",
    "REGION_KIND",
    "courtyard_clearance",
    "is_connector_part",
    "is_region_record",
    "measure_domain_separation",
    "normalize_placement_region",
    "placement_regions",
    "region_bounds",
    "region_outside_board",
    "resolve_region_membership",
    "touched_edges",
]
