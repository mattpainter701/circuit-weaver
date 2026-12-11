"""Declared copper distances between galvanically isolated ground domains.

``kind: isolation`` records in ``pcb_constraints`` state the clearance (and
optionally the creepage) required between the copper of two ground domains.
This module validates the records, maps every net to its domain, and reports
what each record covers. Rendering to KiCad rules lives in ``pcb_constraints``.

The distances are always authored. Nothing here supplies a default, and
nothing here claims that a board meets a safety standard.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .component_db import ComponentDef, component_ground_nets, is_ground_net, partition_ground_domains

ISOLATION_KEYS = frozenset(
    {"kind", "target", "id", "domains", "clearance_mm", "creepage_mm", "reason", "evidence_ids"}
)
AUTHORED_DISTANCE_NOTE = (
    "Isolation distances are authored in the design spec. The tool supplies no default distance and "
    "makes no claim of compliance with any safety standard; it only checks copper against these numbers."
)


def _kind(raw: Mapping[str, Any]) -> str:
    return str(raw.get("kind") or raw.get("type") or "").strip().lower()


def _positive(value: Any, where: str, *, required: bool) -> float | None:
    if value is None:
        if required:
            raise ValueError(f"{where} is required; the tool supplies no default distance")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{where} must be a finite number of millimetres")
    if float(value) <= 0:
        raise ValueError(f"{where} must be greater than zero")
    return float(value)


def normalize_isolation(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    """Validate one ``kind: isolation`` record, failing closed.

    ``domains`` names one ground net of each of the two domains; omitted, the
    record applies to every pair of ground domains in the design.
    """
    where = f"pcb_constraints[{index}] (isolation)"
    unknown = sorted(str(key) for key in set(raw) - ISOLATION_KEYS)
    if unknown:
        valid = ", ".join(sorted(ISOLATION_KEYS))
        raise ValueError(f"{where} has unknown key(s) {', '.join(unknown)}. Expected: {valid}")
    if str(raw.get("target") or "").strip():
        raise ValueError(f"{where} takes domains, not a target")
    record: dict[str, Any] = {"kind": "isolation", "target": ""}
    if raw.get("id") is not None:
        record["id"] = str(raw["id"]).strip()
    if "domains" in raw and raw["domains"] is not None:
        domains_raw = raw["domains"]
        if not isinstance(domains_raw, list):
            raise ValueError(f"{where}.domains must list one ground net of each of two domains")
        domains = [str(net).strip() for net in domains_raw]
        if len(domains) != 2 or any(not net for net in domains) or domains[0] == domains[1]:
            raise ValueError(f"{where}.domains must name exactly two different ground nets")
        record["domains"] = domains
    record["clearance_mm"] = _positive(raw.get("clearance_mm"), f"{where}.clearance_mm", required=True)
    creepage = _positive(raw.get("creepage_mm"), f"{where}.creepage_mm", required=False)
    if creepage is not None:
        if creepage < record["clearance_mm"]:
            raise ValueError(f"{where}.creepage_mm cannot be smaller than clearance_mm")
        record["creepage_mm"] = creepage
    reason = str(raw.get("reason") or "").strip()
    if not reason:
        raise ValueError(f"{where} must state reason (the requirement these distances come from)")
    record["reason"] = reason
    evidence = raw.get("evidence_ids")
    if evidence is not None:
        if not isinstance(evidence, list) or any(not isinstance(item, str) or not item.strip() for item in evidence):
            raise ValueError(f"{where}.evidence_ids must be a list of evidence IDs")
        record["evidence_ids"] = [item.strip() for item in evidence]
    return record


def isolation_records(constraints: Iterable[Any]) -> list[dict[str, Any]]:
    """Return the normalized isolation records of a design, in spec order."""
    return [
        normalize_isolation(raw, index)
        for index, raw in enumerate(constraints or ())
        if isinstance(raw, Mapping) and _kind(raw) == "isolation"
    ]


def _component_nets(comp: ComponentDef) -> list[str]:
    nets = [*comp.pin_nets.values(), *comp.power_pins.values()]
    nets += [net for cap in comp.bypass_caps for net in (cap.net, cap.gnd_net)]
    nets += [net for strap in comp.straps for net in (strap.net, strap.rail)]
    return [str(net) for net in nets if net]


def net_domain_map(
    components: Sequence[ComponentDef],
    ground_bridges: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assign every net of a design to the ground domain its copper belongs to.

    - A ground net belongs to its own domain (after ``ground_bridges`` merging).
    - Any other net belongs to the domain of the parts that use it and are
      wired to exactly one ground domain. Two-terminal parts are not used as
      witnesses: one may be the very part that crosses a barrier.
    - A net still without a domain takes the domain on the far side of the
      two-terminal parts it meets, when they all agree.

    Returns ``domains`` (``id``, ``ground_nets``, ``nets``), ``net_domain``,
    ``spanning_nets`` (nets with evidence for two domains, with the parts that
    give it) and ``unassigned_nets`` (no evidence at all).
    """
    components = list(components)
    partition = partition_ground_domains(components, ground_bridges)
    domain_of_ground = {net: domain["id"] for domain in partition["domains"] for net in domain["ground_nets"]}
    witnesses: dict[str, dict[str, set[str]]] = {}
    all_nets: set[str] = set()
    for comp in components:
        ref = str(comp.source_ref or comp.mpn or "")
        nets = _component_nets(comp)
        all_nets.update(nets)
        if len(comp.pins) == 2:
            continue
        own = {domain_of_ground[net] for net in component_ground_nets(comp) if net in domain_of_ground}
        if len(own) != 1:
            continue
        domain = next(iter(own))
        for net in nets:
            if not is_ground_net(net):
                witnesses.setdefault(net, {}).setdefault(domain, set()).add(ref)

    net_domain: dict[str, str] = dict(domain_of_ground)
    spanning: dict[str, dict[str, list[str]]] = {}
    for net, by_domain in witnesses.items():
        if len(by_domain) == 1:
            net_domain[net] = next(iter(by_domain))
        else:
            spanning[net] = {domain: sorted(refs) for domain, refs in sorted(by_domain.items())}

    two_terminal = [
        (str(comp.source_ref or comp.mpn or ""), sorted(set(_component_nets(comp))))
        for comp in components
        if len(comp.pins) == 2
    ]
    changed = True
    while changed:
        changed = False
        candidates: dict[str, dict[str, set[str]]] = {}
        for ref, nets in two_terminal:
            if len(nets) != 2:
                continue
            for net, other in (nets, nets[::-1]):
                if net in net_domain or net in spanning or is_ground_net(net) or other not in net_domain:
                    continue
                candidates.setdefault(net, {}).setdefault(net_domain[other], set()).add(ref)
        for net, by_domain in sorted(candidates.items()):
            if len(by_domain) == 1:
                net_domain[net] = next(iter(by_domain))
            else:
                spanning[net] = {domain: sorted(refs) for domain, refs in sorted(by_domain.items())}
            changed = True

    return {
        "domains": [
            {
                "id": domain["id"],
                "ground_nets": list(domain["ground_nets"]),
                "nets": sorted(net for net, owner in net_domain.items() if owner == domain["id"]),
            }
            for domain in partition["domains"]
        ],
        "net_domain": dict(sorted(net_domain.items())),
        "spanning_nets": dict(sorted(spanning.items())),
        "unassigned_nets": sorted(all_nets - set(net_domain) - set(spanning)),
        "partition": partition,
    }


def isolation_plan(
    constraints: Iterable[Any],
    components: Sequence[ComponentDef],
    ground_bridges: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve a design's isolation records against its ground domains.

    Returns ``pairs`` (one row per covered pair of domains, with both net
    lists and the authored distances), ``errors`` and ``warnings`` (each a
    ``{code, subject, message}`` row) and the net-to-domain ``map``. With any
    error the plan must not be rendered: ``ready`` is false.
    """
    records = isolation_records(constraints)
    mapping = net_domain_map(components, ground_bridges)
    if not records:
        return {"records": [], "pairs": [], "errors": [], "warnings": [], "map": mapping, "ready": True,
                "uncovered_pairs": _all_pairs(mapping)}
    domain_of_ground = {net: domain["id"] for domain in mapping["domains"] for net in domain["ground_nets"]}
    nets_of = {domain["id"]: domain["nets"] for domain in mapping["domains"]}
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    pairs: dict[tuple[str, str], dict[str, Any]] = {}

    def error(code: str, subject: str, message: str) -> None:
        errors.append({"code": code, "subject": subject, "message": message})

    for index, record in enumerate(records):
        label = record.get("id") or f"isolation record {index + 1}"
        if "domains" in record:
            unknown = [net for net in record["domains"] if net not in domain_of_ground]
            if unknown:
                error("isolation-unknown-domain", ", ".join(record["domains"]),
                      f"{label} names {', '.join(unknown)}, which is not a ground net used by any part of the design")
                continue
            first, second = (domain_of_ground[net] for net in record["domains"])
            if first == second:
                error("isolation-domains-bridged", ", ".join(record["domains"]),
                      f"{label} asks for isolation between {record['domains'][0]} and {record['domains'][1]}, "
                      "which ground_bridges declares to be one domain")
                continue
            wanted = [tuple(sorted((first, second)))]
        else:
            wanted = [tuple(pair) for pair in _all_pairs(mapping)]
            if not wanted:
                error("isolation-no-domains", "design",
                      f"{label} applies to every pair of ground domains, but the design has fewer than two")
                continue
        for pair in wanted:
            if pair in pairs:
                error("isolation-duplicate-pair", " / ".join(pair),
                      f"Ground domains {pair[0]} and {pair[1]} are covered by more than one isolation record")
                continue
            pairs[pair] = {
                "domains": list(pair),
                "nets": {pair[0]: list(nets_of[pair[0]]), pair[1]: list(nets_of[pair[1]])},
                "clearance_mm": record["clearance_mm"],
                **({"creepage_mm": record["creepage_mm"]} if "creepage_mm" in record else {}),
                "reason": record["reason"],
                "evidence_ids": list(record.get("evidence_ids", [])),
                "distance_source": "authored",
            }

    covered = {domain for pair in pairs for domain in pair}
    for net, by_domain in mapping["spanning_nets"].items():
        if len(covered & set(by_domain)) >= 2 and any(
            tuple(sorted((a, b))) in pairs for a in by_domain for b in by_domain if a != b
        ):
            detail = "; ".join(f"{domain}: {', '.join(refs)}" for domain, refs in by_domain.items())
            error("isolation-net-spans-domains", net,
                  f"Net {net} is used by parts of ground domains that must be isolated ({detail}). "
                  "A net cannot belong to both sides of an isolation barrier")
    if pairs and mapping["unassigned_nets"]:
        shown = ", ".join(mapping["unassigned_nets"][:12])
        more = len(mapping["unassigned_nets"]) - 12
        warnings.append({
            "code": "isolation-net-unassigned", "subject": "design",
            "message": (
                f"{len(mapping['unassigned_nets'])} net(s) have no ground-domain evidence and are not covered by "
                f"the isolation rules: {shown}" + (f" and {more} more" if more > 0 else "")
            ),
        })
    all_pairs = [tuple(pair) for pair in _all_pairs(mapping)]
    return {
        "records": records,
        "pairs": [pairs[pair] for pair in sorted(pairs)],
        "errors": errors,
        "warnings": warnings,
        "map": mapping,
        "ready": not errors,
        "uncovered_pairs": [list(pair) for pair in all_pairs if pair not in pairs],
    }


def _all_pairs(mapping: Mapping[str, Any]) -> list[list[str]]:
    ids = [domain["id"] for domain in mapping["domains"]]
    return [[first, second] for index, first in enumerate(ids) for second in ids[index + 1:]]


def isolation_covers_every_domain_pair(
    constraints: Iterable[Any],
    components: Sequence[ComponentDef],
    ground_bridges: Iterable[Mapping[str, Any]] | None = None,
) -> bool:
    """True when the design declares a usable clearance for every pair of its ground domains."""
    try:
        plan = isolation_plan(constraints, components, ground_bridges)
    except ValueError:
        return False
    return bool(plan["pairs"]) and plan["ready"] and not plan["uncovered_pairs"]


def _probe_board(pairs: Sequence[tuple[str, str]]) -> str:
    """A minimal board with one pair of tracks, 0.1 mm apart, per rule to prove."""
    nets: list[str] = []
    for pair in pairs:
        for net in pair:
            if net not in nets:
                nets.append(net)
    rows = [f'  (net {index + 1} "{net}")' for index, net in enumerate(nets)]
    for index, (first, second) in enumerate(pairs):
        y = 5 + 5 * index
        for net, offset in ((first, 0.0), (second, 0.3)):
            rows.append(
                f"  (segment (start 5 {y + offset:g}) (end 15 {y + offset:g}) (width 0.2) "
                f'(layer "F.Cu") (net {nets.index(net) + 1}))'
            )
    height = 10 + 5 * len(pairs)
    return (
        '(kicad_pcb (version 20240108) (generator "circuit-weaver-rule-probe") (generator_version "8.0")\n'
        "  (general (thickness 1.6))\n"
        '  (paper "A4")\n'
        '  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))\n'
        "  (setup (pad_to_mask_clearance 0))\n"
        '  (net 0 "")\n'
        + "\n".join(rows)
        + f'\n  (gr_rect (start 0 0) (end 20 {height}) (stroke (width 0.05) (type default)) (fill none) '
        '(layer "Edge.Cuts"))\n)\n'
    )


def probe_isolation_rules(
    rules_text: str, rules: Sequence[Mapping[str, Any]], *, timeout: float = 60,
) -> dict[str, Any]:
    """Prove with KiCad that every isolation rule in ``rules_text`` loads and fires.

    KiCad ignores a rules file it cannot parse without reporting an error, so
    a written rule is not evidence of an enforced one. Each row of ``rules``
    gives a rule ``id``, one net of each side (``nets``) and whether it carries
    ``creepage``. A probe board holds two tracks of those nets 0.1 mm apart;
    the rule counts as active only when KiCad DRC reports it by name.
    """
    import json
    import subprocess
    import tempfile
    from pathlib import Path

    from .drc_runner import _kicad_cli_path

    cli = _kicad_cli_path()
    if cli is None:
        return {"status": "unavailable", "reason": "KiCad CLI not available", "active": [], "inactive": []}
    with tempfile.TemporaryDirectory(prefix="cw-rule-probe-") as folder:
        board = Path(folder) / "probe.kicad_pcb"
        board.write_text(_probe_board([tuple(row["nets"]) for row in rules]), encoding="utf-8")
        board.with_suffix(".kicad_dru").write_text(rules_text, encoding="utf-8")
        report = Path(folder) / "probe.json"
        try:
            process = subprocess.run(
                [str(cli), "pcb", "drc", "--format", "json", "--all-track-errors", "--output", str(report), str(board)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False,
            )
            raw = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else None
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return {"status": "failed", "reason": f"KiCad rule probe did not run: {exc}", "active": [], "inactive": []}
    if process.returncode != 0 or not isinstance(raw, dict) or not isinstance(raw.get("violations"), list):
        return {"status": "failed", "reason": "KiCad rule probe produced no DRC report", "active": [], "inactive": []}
    seen = {
        (str(row.get("type")), rule["id"])
        for row in raw["violations"] if isinstance(row, dict)
        for rule in rules
        if f"rule '{rule['id']}'" in str(row.get("description") or "")
    }
    active, inactive = [], []
    for rule in rules:
        wanted = ["clearance", *(["creepage"] if rule.get("creepage") else [])]
        missing = [kind for kind in wanted if (kind, rule["id"]) not in seen]
        (inactive if missing else active).append({"id": rule["id"], "checked": wanted, "not_reported": missing})
    return {
        "status": "active" if not inactive else "inactive",
        "kicad_version": str(raw.get("kicad_version") or "unknown"),
        "active": active,
        "inactive": inactive,
        "method": "two tracks of the two domains 0.1 mm apart on a probe board must be reported under the rule name",
    }


def assign_board_nets(
    plan: Mapping[str, Any],
    board_nets: Iterable[str],
    net_refs: Mapping[str, Iterable[str]] | None = None,
) -> dict[str, Any]:
    """Bind the plan's domains to the nets that exist on a board.

    A board net the design does not name (a tool-named single-pad net, for
    example) takes the domain of the parts it sits on when they all belong to
    one domain. ``net_refs`` maps each board net to the references on it.
    Returns per-domain board nets and the board nets left without a domain.
    """
    board_nets = sorted({str(net) for net in board_nets if net})
    mapping = plan["map"]
    net_domain = dict(mapping["net_domain"])
    domain_of_ref = {ref: domain["id"] for domain in mapping["partition"]["domains"] for ref in domain["refs"]}
    by_domain: dict[str, list[str]] = {domain["id"]: [] for domain in mapping["domains"]}
    inferred: dict[str, str] = {}
    unassigned: list[str] = []
    for net in board_nets:
        domain = net_domain.get(net)
        if domain is None and net not in mapping["spanning_nets"]:
            owners = {domain_of_ref.get(str(ref)) for ref in (net_refs or {}).get(net, ())}
            if len(owners) == 1 and None not in owners:
                domain = next(iter(owners))
                inferred[net] = domain
        if domain is None:
            unassigned.append(net)
        else:
            by_domain[domain].append(net)
    missing = sorted(net for net in net_domain if net not in set(board_nets))
    return {"nets": by_domain, "inferred_from_parts": inferred, "unassigned": unassigned,
            "design_nets_not_on_board": missing}
