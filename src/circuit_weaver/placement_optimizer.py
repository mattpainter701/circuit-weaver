"""PCB placement optimizer using simulated annealing.

Multi-objective optimizer that considers thermal, signal integrity,
DFM clearance, and cost constraints. Reads thermal/SI spec data from
Sprint 15's spec harvester output.

Usage:
    from circuit_weaver.placement_optimizer import optimize_placement
    placements = optimize_placement(components, board_width=100, board_height=80)
"""

from __future__ import annotations

import heapq
import json
import logging
import math
import random
import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from typing import Any

from .component_db import ComponentDef
from .pcb_export import _build_net_component_map

log = logging.getLogger(__name__)

# Footprint size estimates (mm) — width, height
_FOOTPRINT_SIZES: dict[str, tuple[float, float]] = {
    "0201": (0.6, 0.3),
    "0402": (1.0, 0.5),
    "0603": (1.6, 0.8),
    "0805": (2.0, 1.25),
    "1206": (3.2, 1.6),
    "2512": (6.3, 3.2),
    "1210": (3.2, 2.5),
    "SOT-23": (4.0, 3.0),
    "SOT-89": (4.5, 3.5),
    "SOT-223": (6.5, 3.5),
    "SOIC-8": (6.0, 5.0),
    "SOIC-16": (10.0, 6.0),
    "TSSOP-8": (4.4, 3.0),
    "TSSOP-16": (5.0, 4.4),
    "QFN-16": (3.0, 3.0),
    "QFN-20": (4.0, 4.0),
    "QFN-24": (4.0, 4.0),
    "QFN-32": (6.0, 6.0),
    "QFN-48": (7.0, 7.0),
    "LQFP-48": (9.0, 9.0),
    "LQFP-64": (12.0, 12.0),
    "LQFP-100": (16.0, 16.0),
    "BGA-256": (23.0, 23.0),
    "BGA": (15.0, 15.0),
    "ESP32-WROOM": (18.0, 25.5),
    "USB-C": (9.0, 7.5),
}

# Category placement anchors are absolute millimetres from named board edges.
# ``center`` is deliberately explicit; unknown categories use the general anchor
# and never silently acquire digital placement semantics.
_ZONE_ANCHORS: dict[str, tuple[str, float, str, float]] = {
    "power": ("left", 20.0, "top", 22.0),
    "regulator": ("left", 20.0, "top", 22.0),
    "power_management": ("left", 20.0, "top", 22.0),
    "poe": ("left", 20.0, "center", 0.0),
    "motor": ("left", 20.0, "bottom", 20.0),
    "motor_driver": ("left", 20.0, "bottom", 20.0),
    "digital": ("center", 0.0, "center", 0.0),
    "mcu": ("center", 0.0, "center", 0.0),
    "fpga": ("center", 0.0, "center", 0.0),
    "analog": ("center", 0.0, "bottom", 25.0),
    "audio": ("right", 30.0, "bottom", 24.0),
    "audio_amplifier": ("right", 30.0, "bottom", 24.0),
    "comms": ("right", 28.0, "center", 0.0),
    "communication": ("right", 28.0, "center", 0.0),
    "ethernet": ("right", 20.0, "center", 0.0),
    "usb": ("center", 0.0, "bottom", 8.0),
    "rf": ("right", 18.0, "top", 15.0),
    "transceiver": ("right", 28.0, "top", 22.0),
    "clock": ("center", 0.0, "top", 22.0),
    "connector": ("center", 0.0, "bottom", 7.0),
    "debug": ("left", 22.0, "bottom", 8.0),
    "sensor": ("right", 24.0, "bottom", 24.0),
    "sensors": ("right", 24.0, "bottom", 24.0),
    "storage": ("right", 34.0, "center", 0.0),
    "protection": ("left", 9.0, "center", 0.0),
    "passive": ("center", 0.0, "bottom", 18.0),
    "other": ("center", 0.0, "center", 0.0),
}


def _axis_anchor_mm(edge: str, offset_mm: float, extent_mm: float) -> float:
    # Very small auto-sized boards cannot sustain the nominal edge distance.
    # Saturate at 22.5% of the axis while retaining the absolute distance
    # on ordinary boards.
    effective_offset = min(offset_mm, extent_mm * 0.225)
    if edge == "left" or edge == "top":
        return effective_offset
    if edge == "right" or edge == "bottom":
        return extent_mm - effective_offset
    if edge == "center":
        return extent_mm / 2.0
    raise ValueError(f"unknown placement edge {edge!r}")


def _zone_center_mm(category: str, config: PlacementConfig) -> tuple[float, float]:
    anchor = _ZONE_ANCHORS.get(category, _ZONE_ANCHORS["other"])
    return (
        _axis_anchor_mm(anchor[0], anchor[1], config.board_width_mm),
        _axis_anchor_mm(anchor[2], anchor[3], config.board_height_mm),
    )


_PLACEMENT_CONSTRAINT_KINDS = {"placement", "keepout"}
_BOARD_TARGETS = {"board", "board_outline", "pcb", "outline"}
_EDGES = {"left", "right", "top", "bottom"}
_WITHIN_RE = re.compile(
    r"\bwithin\s+(?P<distance>\d+(?:\.\d+)?)\s*mm\s+of\s+(?P<ref>[A-Za-z]+\d+)\b",
    re.IGNORECASE,
)
_EDGE_RE = re.compile(r"\b(left|right|top|bottom)\s+edge\b", re.IGNORECASE)
_FOOTPRINT_DIMENSION_RE = re.compile(
    r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)MM\b",
    re.IGNORECASE,
)

_GROUND_NET_PREFIXES = ("GND", "AGND", "DGND", "PGND", "VSS", "GNDA", "GNDD")
_POWER_NET_PREFIXES = ("VDD", "VCC", "VBUS", "VIN", "VBAT", "VSYS", "AVDD", "DVDD")
_CRITICAL_SUPPORT_ROLES = {
    "decoupling",
    "bootstrap",
    "bootstrap_cap",
    "feedback",
    "crystal_load",
    "input_cap",
    "output_cap",
    "inductor",
}
_POWER_LOOP_ROLES = {"decoupling", "input_cap", "output_cap"}
_HIGH_SPEED_NET_TOKENS = (
    "USB",
    "ETH",
    "RGMII",
    "RMII",
    "MII",
    "SPI",
    "QSPI",
    "I2C",
    "UART",
    "CLK",
    "XTAL",
    "SCL",
    "SDA",
    "MOSI",
    "MISO",
    "SCK",
    "TX",
    "RX",
    "DP",
    "DM",
)


@dataclass
class PlacementConfig:
    """Configuration for the placement optimizer."""

    board_width_mm: float = 100.0
    board_height_mm: float = 80.0
    edge_clearance_mm: float = 1.0
    min_component_gap_mm: float = 0.5
    support_body_clearance_mm: float = 1.5
    strategy: str = "balanced"  # simple, thermal, si, cost, balanced
    ambient_temp_c: float = 25.0
    iterations: int = 5000
    initial_temp: float = 100.0
    cooling_rate: float = 0.995
    seed: int | None = None
    restarts: int = 3
    refinement_passes: int = 2
    scoring_backend: str | None = None


@dataclass
class ComponentPlacement:
    """Placement state for a single component."""

    ref: str
    x: float
    y: float
    rotation: float = 0.0
    layer: str = "front"
    width: float = 2.0
    height: float = 1.0
    category: str = "other"
    is_power: bool = False
    thermal_dissipation_w: float = 0.0
    requires_impedance_control: bool = False
    parent_ref: str = ""
    placement_role: str = ""
    block_id: str = ""
    functional_section: str = ""
    locked: bool = False
    constraint_locked: bool = False
    edge_constrained: bool = False
    rotation_locked: bool = False
    geometry_status: str = "estimated"
    net_pad_offsets: dict[str, list[tuple[float, float]]] | None = None
    parent_pin: str = ""
    pin_offsets: dict[str, tuple[float, float]] | None = None
    pin_nets: dict[str, str] | None = None
    reference_size_mm: tuple[float, float] | None = None
    native_footprint_id: str = ""
    native_pad_geometry: list[dict[str, Any]] | None = None
    native_reference_locked: bool | None = None
    native_surface_copper_layer_id: int | None = None
    native_surface_copper_side: str | None = None
    native_board_copper_layer_ids: list[int] | None = None
    native_board_copper_layer_inventory_complete: bool | None = None
    native_known_copper_layer_ids: list[int] | None = None
    native_known_copper_layer_inventory_complete: bool | None = None
    native_footprint_is_smd: bool | None = None
    native_opposite_courtyard_known: bool | None = None
    native_opposite_courtyard_present: bool | None = None
    # Authored placement region confining this courtyard: (left, top, right, bottom).
    region_id: str = ""
    region_bounds: tuple[float, float, float, float] | None = None
    native_surface_cache: tuple[tuple[Any, ...], str | None] | None = field(
        default=None, repr=False, compare=False
    )


@dataclass
class _ConstraintPlan:
    """Normalized machine-applicable placement constraints."""

    supplied_count: int = 0
    board_dimension_source: str = "default"
    fixed: dict[str, dict[str, Any]] = field(default_factory=dict)
    edges: dict[str, dict[str, Any]] = field(default_factory=dict)
    affinities: list[dict[str, Any]] = field(default_factory=list)
    keepouts: list[dict[str, Any]] = field(default_factory=list)
    applied: list[dict[str, Any]] = field(default_factory=list)
    deferred: list[dict[str, Any]] = field(default_factory=list)
    unsupported: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Authored ``kind: placement_region`` records, resolved against the parts.
    # Empty for a design without regions; every region code path checks this.
    regions: list[dict[str, Any]] = field(default_factory=list)
    region_of: dict[str, str] = field(default_factory=dict)
    region_edges: dict[str, list[str]] = field(default_factory=dict)
    region_report: dict[str, Any] | None = None
    region_blockers: list[dict[str, Any]] = field(default_factory=list)


def component_part_number(comp: ComponentDef) -> str:
    """Return the original BOM MPN when available, else the registry MPN."""
    return str(comp.source_mpn or comp.mpn or "").strip()


def estimate_footprint_size(footprint: str, reference: str = "") -> tuple[float, float]:
    """Estimate a physical courtyard from one KiCad footprint identifier."""
    fp = str(footprint or "").upper()
    normalized_fp = fp.replace("_", "-")
    for pattern, size in _FOOTPRINT_SIZES.items():
        if pattern.upper() in normalized_fp:
            return size
    dimensions = [
        (float(match.group(1)), float(match.group(2))) for match in _FOOTPRINT_DIMENSION_RE.finditer(normalized_fp)
    ]
    if dimensions:
        return max(dimensions, key=lambda size: size[0] * size[1])
    # Default based on category
    if not fp:
        # Missing geometry is rendered as an obvious placeholder and blocked
        # elsewhere; do not let a reference prefix imply physical accuracy.
        return (4.0, 3.0)
    prefix = str(reference or "")[:1].upper()
    if prefix in ("R", "C", "L"):
        return (1.6, 0.8)  # 0603 default
    if prefix == "U":
        return (12.0, 12.0)  # conservative generic IC/courtyard
    if prefix == "J":
        return (8.0, 5.0)  # connector
    return (2.0, 2.0)


def estimate_component_size(comp: ComponentDef) -> tuple[float, float]:
    """Estimate component physical size using the shared footprint model."""
    width = getattr(comp, "placement_width_mm", None)
    height = getattr(comp, "placement_height_mm", None)
    if all(isinstance(v, (float, int)) and math.isfinite(v) and v > 0 for v in (width, height)):
        return float(width), float(height)
    return estimate_footprint_size(comp.footprint, comp.source_ref)


# Backward-compatible private alias for integrations that imported the old
# helper.  The viewer now consumes the public helper so both use one table.
_estimate_size = estimate_component_size


def _load_thermal_specs(specs_dir: Path | None) -> dict[str, dict]:
    """Load thermal specs from specs/ic_thermal.json if available."""
    if not specs_dir:
        return {}
    path = specs_dir / "ic_thermal.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load_si_specs(specs_dir: Path | None) -> dict[str, dict]:
    """Load SI specs from specs/si_params.json if available."""
    if not specs_dir:
        return {}
    path = specs_dir / "si_params.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _finite_number(value: Any) -> float | None:
    """Return a finite float for numeric constraint input, else ``None``."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _constraint_kind(raw: dict[str, Any]) -> str:
    return str(raw.get("kind") or raw.get("type") or "").strip().lower()


def _constraint_target(raw: dict[str, Any]) -> str:
    return str(raw.get("target") or raw.get("ref") or "").strip()


def _is_board_dimension_constraint(raw: dict[str, Any]) -> bool:
    """Recognize legacy/placement outline declarations, excluding keepouts."""
    if _constraint_kind(raw) not in {"", "placement"}:
        return False
    target = _constraint_target(raw).lower()
    nested = raw.get("board") if isinstance(raw.get("board"), dict) else {}
    explicit_board_keys = "board_width_mm" in raw or "board_height_mm" in raw or bool(nested)
    return target in _BOARD_TARGETS or explicit_board_keys


def _position_values(raw: dict[str, Any]) -> tuple[float | None, float | None]:
    nested = raw.get("position") if isinstance(raw.get("position"), dict) else {}
    x = _finite_number(raw.get("x_mm", raw.get("x", nested.get("x_mm", nested.get("x")))))
    y = _finite_number(raw.get("y_mm", raw.get("y", nested.get("y_mm", nested.get("y")))))
    return x, y


def _derived_review_board(components: list[ComponentDef], config: PlacementConfig) -> tuple[float, float]:
    """Build a compact review canvas when no mechanical outline was supplied."""
    if not components:
        return (30.0, 25.0)
    packing_margin = config.min_component_gap_mm + 0.75
    expanded_area = 0.0
    largest_width = 0.0
    largest_height = 0.0
    for component in components:
        width, height = estimate_component_size(component)
        expanded_area += (width + 2 * packing_margin) * (height + 2 * packing_margin)
        largest_width = max(largest_width, width)
        largest_height = max(largest_height, height)

    # A 32% density leaves room for support rings, routing channels, and
    # interactive edits while avoiding the mostly-empty legacy 100x80 canvas.
    required_area = expanded_area / 0.32
    aspect_ratio = 1.35
    width = math.sqrt(required_area * aspect_ratio)
    height = required_area / width
    width = max(30.0, largest_width + 2 * config.edge_clearance_mm + 8.0, width)
    height = max(25.0, largest_height + 2 * config.edge_clearance_mm + 8.0, height)
    width = min(100.0, math.ceil(width / 5.0) * 5.0)
    height = min(80.0, math.ceil(height / 5.0) * 5.0)
    return (width, height)


def _constraint_board_size(raw: dict[str, Any]) -> tuple[float | None, float | None]:
    """Return the (width, height) one board-outline constraint declares, if any."""
    target = _constraint_target(raw).lower()
    nested = raw.get("board") if isinstance(raw.get("board"), dict) else {}
    width = _finite_number(
        raw.get("board_width_mm", nested.get("width_mm", raw.get("width_mm") if target in _BOARD_TARGETS else None))
    )
    height = _finite_number(
        raw.get(
            "board_height_mm", nested.get("height_mm", raw.get("height_mm") if target in _BOARD_TARGETS else None)
        )
    )
    return width, height


def board_dimensions_from_constraints(constraints: Any) -> tuple[float | None, float | None]:
    """Return the board outline declared by design ``pcb_constraints``.

    Later declarations override earlier ones, exactly as placement applies
    them. Either value is ``None`` when no constraint declares it.
    """
    width: float | None = None
    height: float | None = None
    for raw in constraints if isinstance(constraints, list) else ():
        if not isinstance(raw, dict) or not _is_board_dimension_constraint(raw):
            continue
        candidate_width, candidate_height = _constraint_board_size(raw)
        width = candidate_width if candidate_width is not None else width
        height = candidate_height if candidate_height is not None else height
    return width, height


def _board_dimensions(
    config: PlacementConfig,
    constraints: list[dict[str, Any]],
    plan: _ConstraintPlan,
) -> PlacementConfig:
    width = float(config.board_width_mm)
    height = float(config.board_height_mm)
    for raw in constraints:
        if not isinstance(raw, dict) or not _is_board_dimension_constraint(raw):
            continue
        target = _constraint_target(raw).lower()
        candidate_width, candidate_height = _constraint_board_size(raw)
        if candidate_width is not None:
            width = candidate_width
        if candidate_height is not None:
            height = candidate_height
        if candidate_width is not None or candidate_height is not None:
            plan.board_dimension_source = "constraints"
            plan.applied.append(
                {
                    "kind": "board_outline",
                    "target": target or "board",
                    "width_mm": width,
                    "height_mm": height,
                }
            )

    for name, value in (("board_width_mm", width), ("board_height_mm", height)):
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a positive finite number")
    if config.edge_clearance_mm < 0 or config.min_component_gap_mm < 0 or config.support_body_clearance_mm < 0:
        raise ValueError("Placement clearances must be non-negative")
    return replace(config, board_width_mm=width, board_height_mm=height)


def _normalize_keepout(raw: dict[str, Any], index: int) -> dict[str, Any] | None:
    x = _finite_number(raw.get("x_mm", raw.get("x")))
    y = _finite_number(raw.get("y_mm", raw.get("y")))
    width = _finite_number(raw.get("width_mm", raw.get("width")))
    height = _finite_number(raw.get("height_mm", raw.get("height")))
    x1 = _finite_number(raw.get("x1_mm", raw.get("x1")))
    y1 = _finite_number(raw.get("y1_mm", raw.get("y1")))
    x2 = _finite_number(raw.get("x2_mm", raw.get("x2")))
    y2 = _finite_number(raw.get("y2_mm", raw.get("y2")))
    if None not in (x1, y1, x2, y2):
        left, right = sorted((float(x1), float(x2)))
        top, bottom = sorted((float(y1), float(y2)))
        x, y, width, height = left, top, right - left, bottom - top
    if None in (x, y, width, height) or float(width) <= 0 or float(height) <= 0:
        return None
    return {
        "id": str(raw.get("id") or _constraint_target(raw) or f"keepout_{index + 1}"),
        "x_mm": float(x),
        "y_mm": float(y),
        "width_mm": float(width),
        "height_mm": float(height),
    }


def _build_constraint_plan(
    components: list[ComponentDef],
    config: PlacementConfig,
    constraints: list[dict[str, Any]] | None,
    ground_bridges: list[dict[str, Any]] | None = None,
) -> tuple[PlacementConfig, _ConstraintPlan]:
    """Normalize the documented placement subset and expose everything else."""
    raw_constraints = [item for item in (constraints or []) if isinstance(item, dict)]
    region_records: list[tuple[int, dict[str, Any]]] = []
    plan = _ConstraintPlan(supplied_count=len(raw_constraints))
    if (config.board_width_mm, config.board_height_mm) != (100.0, 80.0):
        plan.board_dimension_source = "config"
    else:
        derived_width, derived_height = _derived_review_board(components, config)
        config = replace(
            config,
            board_width_mm=derived_width,
            board_height_mm=derived_height,
        )
        plan.board_dimension_source = "derived_review"
    effective_config = _board_dimensions(config, raw_constraints, plan)
    refs = {str(comp.source_ref or "").strip() for comp in components if comp.source_ref}

    for index, raw in enumerate(raw_constraints):
        kind = _constraint_kind(raw)
        target = _constraint_target(raw)
        target_lower = target.lower()
        if kind == "placement_region":
            region_records.append((index, raw))
            continue
        if kind not in _PLACEMENT_CONSTRAINT_KINDS:
            if kind == "" and _is_board_dimension_constraint(raw):
                kind = "placement"
            else:
                plan.deferred.append(
                    {
                        "index": index,
                        "kind": kind or "unspecified",
                        "target": target,
                        "reason": "Constraint belongs to a non-placement stage.",
                    }
                )
                continue

        has_board_keys = (
            target_lower in _BOARD_TARGETS
            or "board_width_mm" in raw
            or "board_height_mm" in raw
            or isinstance(raw.get("board"), dict)
        )
        if kind in {"", "placement"} and has_board_keys:
            # Already recorded by _board_dimensions. A board entry may also
            # carry clearance policy, which is applied below.
            edge_clearance = _finite_number(raw.get("edge_clearance_mm"))
            min_gap = _finite_number(raw.get("min_component_gap_mm"))
            if edge_clearance is not None or min_gap is not None:
                if edge_clearance is not None and edge_clearance < 0:
                    raise ValueError("edge_clearance_mm must be non-negative")
                if min_gap is not None and min_gap < 0:
                    raise ValueError("min_component_gap_mm must be non-negative")
                effective_config = replace(
                    effective_config,
                    edge_clearance_mm=(
                        edge_clearance if edge_clearance is not None else effective_config.edge_clearance_mm
                    ),
                    min_component_gap_mm=(min_gap if min_gap is not None else effective_config.min_component_gap_mm),
                )
                plan.applied.append(
                    {
                        "kind": "board_clearance",
                        "target": target or "board",
                        "edge_clearance_mm": effective_config.edge_clearance_mm,
                        "min_component_gap_mm": effective_config.min_component_gap_mm,
                    }
                )
            continue

        if kind == "keepout":
            from .pcb_keepouts import keepout_excludes_footprints

            if not keepout_excludes_footprints(raw):
                # The area keeps copper out, not parts: a part may straddle it.
                plan.deferred.append(
                    {
                        "index": index,
                        "kind": kind,
                        "target": target,
                        "reason": "Keep-out excludes copper only; parts are not kept out of it.",
                    }
                )
                continue
            keepout = _normalize_keepout(raw, index)
            if keepout is None:
                plan.unsupported.append(
                    {
                        "index": index,
                        "kind": kind,
                        "target": target,
                        "reason": "Rectangular keepout requires x/y/width/height (mm).",
                    }
                )
            else:
                plan.keepouts.append(keepout)
                plan.applied.append({"kind": "keepout", "target": target, **keepout})
            continue

        if not target or target not in refs:
            plan.unsupported.append(
                {
                    "index": index,
                    "kind": kind,
                    "target": target,
                    "reason": "Placement target is missing from the assembly inventory.",
                }
            )
            continue

        description = str(raw.get("constraint") or raw.get("description") or "")
        x, y = _position_values(raw)
        rotation = _finite_number(raw.get("rotation"))
        layer = str(raw.get("layer") or "front").lower()
        if x is not None and y is not None:
            if layer not in {"front", "back"}:
                plan.unsupported.append(
                    {
                        "index": index,
                        "kind": kind,
                        "target": target,
                        "reason": "Fixed placement layer must be 'front' or 'back'.",
                    }
                )
                continue
            fixed = {
                "x_mm": x,
                "y_mm": y,
                "rotation": (rotation or 0.0) % 360,
                "layer": layer,
            }
            if target in plan.fixed:
                plan.warnings.append(f"Later fixed placement replaced an earlier constraint for {target}.")
            plan.fixed[target] = fixed
            plan.applied.append({"kind": "fixed_position", "target": target, **fixed})
            continue

        edge = str(raw.get("edge") or "").lower()
        edge_match = _EDGE_RE.search(description)
        if not edge and edge_match:
            edge = edge_match.group(1).lower()
        if edge in _EDGES:
            edge_rotation = None
            if "rotation" in raw:
                edge_rotation = _finite_number(raw.get("rotation"))
                if edge_rotation is None:
                    plan.unsupported.append(
                        {
                            "index": index,
                            "kind": kind,
                            "target": target,
                            "reason": "Edge placement rotation must be a finite number of degrees.",
                        }
                    )
                    continue
                edge_rotation %= 360.0
            tolerance = _finite_number(raw.get("max_distance_mm", raw.get("tolerance_mm", 1.0)))
            plan.edges[target] = {
                "edge": edge,
                "max_distance_mm": max(0.0, tolerance or 0.0),
                **({"rotation": edge_rotation} if edge_rotation is not None else {}),
            }
            plan.applied.append({"kind": "edge", "target": target, **plan.edges[target]})
            continue

        near = str(raw.get("near") or raw.get("near_ref") or "").strip()
        max_distance = _finite_number(raw.get("max_distance_mm", raw.get("distance_mm")))
        within_match = _WITHIN_RE.search(description)
        if within_match and "pin" in description.lower() and not near:
            plan.unsupported.append(
                {
                    "index": index,
                    "kind": kind,
                    "target": target,
                    "reason": (
                        "Pin-relative placement requires resolved footprint pad coordinates; "
                        "the component-center optimizer cannot apply it safely."
                    ),
                }
            )
            continue
        if within_match:
            near = near or within_match.group("ref")
            max_distance = max_distance or float(within_match.group("distance"))
        if near and max_distance is not None and max_distance >= 0 and near in refs:
            affinity = {"target": target, "near": near, "max_distance_mm": max_distance}
            plan.affinities.append(affinity)
            plan.applied.append({"kind": "affinity", **affinity})
            continue

        plan.unsupported.append(
            {
                "index": index,
                "kind": kind,
                "target": target,
                "reason": ("Placement constraint needs fixed x/y, a named edge, or near/max_distance_mm."),
            }
        )

    if region_records:
        _apply_placement_regions(plan, components, effective_config, raw_constraints, ground_bridges)
    return effective_config, plan


def _apply_placement_regions(
    plan: _ConstraintPlan,
    components: list[ComponentDef],
    config: PlacementConfig,
    raw_constraints: list[dict[str, Any]],
    ground_bridges: list[dict[str, Any]] | None,
) -> None:
    """Resolve authored placement regions into the plan, recording every blocking finding.

    Only called when the design has ``kind: placement_region`` records. A
    finding that makes the regions unusable (an invalid record, a region off
    the board or too small for its parts, a fixed part outside its region)
    goes to ``plan.unsupported`` as well, so the placement is never reported
    as ready.
    """
    from .placement_regions import (
        is_connector_part,
        placement_regions,
        region_bounds,
        region_outside_board,
        resolve_region_membership,
        touched_edges,
    )

    def block(code: str, subject: str, message: str) -> None:
        plan.region_blockers.append({"code": code, "subject": subject, "message": message})
        plan.unsupported.append({"index": None, "kind": "placement_region", "code": code, "target": subject,
                                 "reason": message})

    try:
        regions = placement_regions(raw_constraints)
    except ValueError as exc:
        block("placement-region-invalid", "pcb_constraints", str(exc))
        return
    if plan.board_dimension_source == "derived_review":
        block("placement-region-without-board", "board",
              "Placement regions are board coordinates; declare the board outline (kind: placement, target: board, "
              "board_width_mm, board_height_mm) so the regions describe the real board.")
        return
    membership = resolve_region_membership(regions, components, ground_bridges, fixed_refs=plan.fixed)
    for error in membership["errors"]:
        block(error["code"], error["subject"], error["message"])
    width, height = config.board_width_mm, config.board_height_mm
    sizes = {str(comp.source_ref): estimate_component_size(comp) for comp in components if comp.source_ref}
    gap = config.min_component_gap_mm
    rows: list[dict[str, Any]] = []
    for region in membership["regions"]:
        left, top, right, bottom = region_bounds(region)
        if region_outside_board(region, width, height):
            block("placement-region-outside-board", region["id"],
                  f"Placement region '{region['id']}' ({left:g}, {top:g}) to ({right:g}, {bottom:g}) mm lies outside "
                  f"the {width:g} x {height:g} mm board.")
        region_width, region_height = right - left, bottom - top
        area = region_width * region_height
        needed = 0.0
        for ref in region["members"]:
            part_width, part_height = sizes.get(ref, (0.0, 0.0))
            needed += (part_width + gap) * (part_height + gap)
            fits = (part_width <= region_width and part_height <= region_height) or (
                part_height <= region_width and part_width <= region_height)
            if not fits:
                block("placement-region-capacity", region["id"],
                      f"{ref} ({part_width:g} x {part_height:g} mm) does not fit in placement region "
                      f"'{region['id']}' ({region_width:g} x {region_height:g} mm) in any orientation.")
        if needed > area + 1e-9:
            block("placement-region-capacity", region["id"],
                  f"Placement region '{region['id']}' holds {region_width:g} x {region_height:g} mm "
                  f"({area:.1f} mm2), but its {len(region['members'])} part(s) need at least {needed:.1f} mm2 of "
                  f"courtyard with the {gap:g} mm part gap. Enlarge the region or move parts out of it.")
        for ref in region["members"]:
            fixed = plan.fixed.get(ref)
            if fixed is None:
                continue
            part_width, part_height = _rotated_dimensions(*sizes.get(ref, (0.0, 0.0)), float(fixed["rotation"]))
            x, y = float(fixed["x_mm"]), float(fixed["y_mm"])
            if (x - part_width / 2 < left - 1e-6 or x + part_width / 2 > right + 1e-6
                    or y - part_height / 2 < top - 1e-6 or y + part_height / 2 > bottom + 1e-6):
                block("placement-region-fixed-part-outside", ref,
                      f"{ref} is fixed at ({x:g}, {y:g}) mm, so its courtyard leaves placement region "
                      f"'{region['id']}' it is confined to. Move the fixed position or the region.")
        rows.append({**region, "bounds": (left, top, right, bottom),
                     "touched_edges": touched_edges(region, width, height, config.edge_clearance_mm),
                     "courtyard_area_needed_mm2": round(needed, 2), "area_mm2": round(area, 2)})
    plan.regions = rows
    plan.region_of = dict(membership["assignment"])
    region_by_id = {row["id"]: row for row in rows}
    connector_edges: list[dict[str, Any]] = []
    for comp in components:
        ref = str(comp.source_ref or "")
        region_id = plan.region_of.get(ref)
        if not region_id or not is_connector_part(ref, comp.category):
            continue
        if ref in plan.fixed or ref in plan.edges:
            connector_edges.append({"ref": ref, "region": region_id, "edges": [], "status": "authored_constraint"})
            continue
        edges = list(region_by_id[region_id]["touched_edges"])
        if edges:
            plan.region_edges[ref] = edges
            connector_edges.append({"ref": ref, "region": region_id, "edges": edges, "status": "preferred"})
        else:
            connector_edges.append({"ref": ref, "region": region_id, "edges": [], "status": "region_touches_no_edge",
                                    "message": f"Placement region '{region_id}' touches no board edge; {ref} gets "
                                               "no edge preference."})
    for warning in membership["warnings"]:
        plan.warnings.append(warning["message"])
    for row in rows:
        plan.applied.append({"kind": "placement_region", "target": row["id"], "x_mm": row["x_mm"],
                             "y_mm": row["y_mm"], "width_mm": row["width_mm"], "height_mm": row["height_mm"],
                             "member_count": len(row["members"])})
    plan.region_report = {
        "model": "authored_rectangle_courtyard_containment",
        "regions": [{key: value for key, value in row.items() if key != "bounds"} for row in rows],
        "inferred_memberships": membership["inferred"],
        "unconfined_parts": membership["unconfined"],
        "spanning_parts": membership["spanning"],
        "uncovered_domains": membership["uncovered_domains"],
        "domains": membership["domains"],
        "connector_edges": connector_edges,
        "warnings": membership["warnings"],
        "blockers": plan.region_blockers,
    }


def _region_excess(placement: ComponentPlacement) -> float:
    """Total distance (mm) the courtyard extends past its region's sides; 0 when free or inside."""
    if placement.region_bounds is None:
        return 0.0
    width, height = _effective_dimensions(placement)
    left, top, right, bottom = placement.region_bounds
    return (
        max(0.0, left - (placement.x - width / 2))
        + max(0.0, (placement.x + width / 2) - right)
        + max(0.0, top - (placement.y - height / 2))
        + max(0.0, (placement.y + height / 2) - bottom)
    )


def _region_box(placement: ComponentPlacement, config: PlacementConfig) -> tuple[float, float, float, float]:
    """Where the courtyard may go: the region, inside the board's edge clearance."""
    left, top, right, bottom = placement.region_bounds or (0.0, 0.0, config.board_width_mm, config.board_height_mm)
    margin = config.edge_clearance_mm
    return (max(left, margin), max(top, margin),
            min(right, config.board_width_mm - margin), min(bottom, config.board_height_mm - margin))


def _clamp_into_region(placement: ComponentPlacement, config: PlacementConfig) -> None:
    if placement.region_bounds is None:
        return
    width, height = _effective_dimensions(placement)
    left, top, right, bottom = _region_box(placement, config)
    placement.x = max(left + width / 2, min(placement.x, right - width / 2))
    placement.y = max(top + height / 2, min(placement.y, bottom - height / 2))


def _family_seed_net_edges(
    owners: list[str], weight: float, *, clique_limit: int = 32,
) -> list[tuple[str, str, float]]:
    """Build a bounded deterministic approximation of one net's owner graph.

    Normal fanout keeps the existing weighted clique. For high fanout, a cycle
    retains every owner and gives each the same total incident attraction as
    the normalized clique, while avoiding quadratic edge creation.
    """
    if len(owners) < 2:
        return []
    if len(owners) <= clique_limit:
        edge_weight = weight / (len(owners) - 1)
        return [(left, right, edge_weight) for left, right in combinations(owners, 2)]

    edge_weight = weight / 2
    return [
        (owners[index], owners[(index + 1) % len(owners)], edge_weight)
        for index in range(len(owners))
    ]


def _family_grid_seed_positions(
    components: list[ComponentDef], config: PlacementConfig,
) -> dict[str, tuple[float, float]]:
    """Return a compact, connection-aware seed for large owner-family sets."""
    roots = [
        component for component in components
        if component.source_ref and not str(getattr(component, "placement_parent_ref", "") or "").strip()
    ]
    if len(roots) < 40 or config.strategy == "simple":
        return {}

    family_children: dict[str, list[ComponentDef]] = {}
    root_refs = {str(component.source_ref) for component in roots}
    for component in components:
        parent_ref = str(getattr(component, "placement_parent_ref", "") or "").strip()
        if parent_ref in root_refs:
            family_children.setdefault(parent_ref, []).append(component)

    def _category(component: ComponentDef) -> str:
        category = str(component.category or "other").lower()
        if category not in _ZONE_ANCHORS:
            category = "passive" if str(component.source_ref)[0] in "RCL" else "other"
        return category

    def _group_key(component: ComponentDef) -> tuple[str, str]:
        block = str(getattr(component, "block_id", "") or "").strip().casefold()
        section = str(getattr(component, "functional_section", "") or "").strip().casefold()
        if block:
            return ("block", block)
        if section:
            return ("section", section)
        return ("family", str(component.source_ref))

    # Precompute owner-plus-support extents. Grid pitch uses these family
    # extents, avoiding board-wide spacing when the fitted layout is compact.
    family_records: dict[str, dict[str, Any]] = {}
    for root in roots:
        ref = str(root.source_ref)
        width, height = estimate_component_size(root)
        children = family_children.get(ref, [])
        max_child_width = max((estimate_component_size(child)[0] for child in children), default=0.0)
        max_child_height = max((estimate_component_size(child)[1] for child in children), default=0.0)
        support_rings = max(0, math.ceil(len(children) / 8) - 1)
        gap = config.min_component_gap_mm + 0.6
        half_width = width / 2 + (max_child_width / 2 + gap + support_rings * (max_child_width + 0.6)
                                  if children else 0.0)
        half_height = height / 2 + (max_child_height / 2 + gap + support_rings * (max_child_height + 0.6)
                                    if children else 0.0)
        family_records[ref] = {
            "component": root,
            "group": _group_key(root),
            "category": _category(root),
            "half_width": half_width,
            "half_height": half_height,
        }

    # Derive root-family connectivity directly from named nets. Shared grounds
    # and voltage rails provide no local placement identity and are excluded.
    root_by_ref = {str(component.source_ref): str(component.source_ref) for component in roots}
    for component in components:
        ref = str(component.source_ref or "")
        parent_ref = str(getattr(component, "placement_parent_ref", "") or "").strip()
        if ref and parent_ref in family_records:
            root_by_ref[ref] = parent_ref
    root_edges: dict[tuple[str, str], float] = {}
    for net, refs in _build_net_component_map(components).items():
        weight = _net_weight(net)
        if weight <= 0.5 or _is_voltage_rail(net):
            continue
        owners = sorted({root_by_ref[ref] for ref in refs if ref in root_by_ref and root_by_ref[ref] in family_records})
        if len(owners) < 2:
            continue
        for left, right, edge_weight in _family_seed_net_edges(owners, weight):
            edge = tuple(sorted((left, right)))
            root_edges[edge] = root_edges.get(edge, 0.0) + edge_weight

    # Authored block/section members form one ordering unit. Unlabeled roots
    # remain individual units; category is a stable tie-breaker for isolates.
    units: dict[tuple[str, str], list[str]] = {}
    unit_of: dict[str, tuple[str, str]] = {}
    for ref, record in family_records.items():
        unit = record["group"]
        units.setdefault(unit, []).append(ref)
        unit_of[ref] = unit
    for refs in units.values():
        refs.sort()

    unit_edges: dict[tuple[str, str], float] = {}
    root_adjacency: dict[str, dict[str, float]] = {}
    for (left, right), weight in root_edges.items():
        root_adjacency.setdefault(left, {})[right] = weight
        root_adjacency.setdefault(right, {})[left] = weight
        first, second = unit_of[left], unit_of[right]
        if first == second:
            continue
        edge = tuple(sorted((first, second)))
        unit_edges[edge] = unit_edges.get(edge, 0.0) + weight

    unit_adjacency: dict[tuple[str, str], dict[tuple[str, str], float]] = {}
    for (left, right), weight in unit_edges.items():
        unit_adjacency.setdefault(left, {})[right] = weight
        unit_adjacency.setdefault(right, {})[left] = weight

    def _unit_category(unit: tuple[str, str]) -> str:
        return min(family_records[ref]["category"] for ref in units[unit])

    def _unit_key(unit: tuple[str, str]) -> tuple[Any, ...]:
        return (unit[0], unit[1], _unit_category(unit), min(units[unit]))

    # Greedy deterministic graph walk: each next unit has the strongest total
    # connection to the already placed prefix. This maps electrical neighbors
    # to nearby cells while explicit units stay contiguous.
    ordered_units: list[tuple[str, str]] = []
    remaining = set(units)
    while remaining:
        if not ordered_units:
            current = min(
                remaining,
                key=lambda unit: (-sum(unit_adjacency.get(unit, {}).values()), _unit_key(unit)),
            )
        else:
            prefix = set(ordered_units)
            previous_category = _unit_category(ordered_units[-1])
            current = min(
                remaining,
                key=lambda unit: (
                    -sum(weight for neighbor, weight in unit_adjacency.get(unit, {}).items() if neighbor in prefix),
                    _unit_category(unit) != previous_category,
                    _unit_key(unit),
                ),
            )
        ordered_units.append(current)
        remaining.remove(current)

    unit_layouts: dict[tuple[str, str], dict[str, Any]] = {}
    for unit in ordered_units:
        pending = set(units[unit])
        placed_in_unit: set[str] = set()
        ordered_members: list[str] = []
        while pending:
            if not placed_in_unit:
                current_ref = min(
                    pending,
                    key=lambda ref: (-sum(root_adjacency.get(ref, {}).values()), ref),
                )
            else:
                current_ref = min(
                    pending,
                    key=lambda ref: (
                        -sum(
                            weight
                            for neighbor, weight in root_adjacency.get(ref, {}).items()
                            if neighbor in placed_in_unit
                        ),
                        ref,
                    ),
                )
            ordered_members.append(current_ref)
            pending.remove(current_ref)
            placed_in_unit.add(current_ref)

        # Authored block/section members stay in one compact tile. The outer
        # grid spaces connected tiles while preserving internal cohesion.
        local_columns = min(
            len(ordered_members),
            max(1, math.ceil(math.sqrt(len(ordered_members) * config.board_width_mm / config.board_height_mm))),
        )
        local_rows = math.ceil(len(ordered_members) / local_columns)
        local_slots = []
        for index in range(len(ordered_members)):
            row, offset = divmod(index, local_columns)
            column = offset if row % 2 == 0 else local_columns - 1 - offset
            local_slots.append((row, column))
        local_gap = max(config.min_component_gap_mm, min(2.0, min(config.board_width_mm, config.board_height_mm) / 100))
        local_column_widths = [0.0] * local_columns
        local_row_heights = [0.0] * local_rows
        for ref, (row, column) in zip(ordered_members, local_slots, strict=True):
            record = family_records[ref]
            local_column_widths[column] = max(local_column_widths[column], record["half_width"] * 2)
            local_row_heights[row] = max(local_row_heights[row], record["half_height"] * 2)
        local_width = sum(local_column_widths) + local_gap * max(0, local_columns - 1)
        local_height = sum(local_row_heights) + local_gap * max(0, local_rows - 1)
        offsets: dict[str, tuple[float, float]] = {}
        cursor = -local_width / 2
        column_centers = []
        for width in local_column_widths:
            column_centers.append(cursor + width / 2)
            cursor += width + local_gap
        cursor = -local_height / 2
        row_centers = []
        for height in local_row_heights:
            row_centers.append(cursor + height / 2)
            cursor += height + local_gap
        for ref, (row, column) in zip(ordered_members, local_slots, strict=True):
            offsets[ref] = (column_centers[column], row_centers[row])
        unit_layouts[unit] = {
            "refs": ordered_members,
            "width": local_width,
            "height": local_height,
            "offsets": offsets,
        }

    family_count = len(ordered_units)
    if family_count == 0:
        return {}
    # Keep a small routing lane between family tiles, bounded on large boards.
    gap = max(config.min_component_gap_mm, min(2.0, min(config.board_width_mm, config.board_height_mm) / 100))
    usable_width = max(0.0, config.board_width_mm - 2 * config.edge_clearance_mm)
    usable_height = max(0.0, config.board_height_mm - 2 * config.edge_clearance_mm)
    def _grid(columns: int) -> tuple[float, float, list[float], list[float], list[tuple[int, int]]]:
        rows = math.ceil(family_count / columns)
        slots = []
        for index in range(family_count):
            row, offset = divmod(index, columns)
            column = offset if row % 2 == 0 else columns - 1 - offset
            slots.append((row, column))
        column_widths = [0.0] * columns
        row_heights = [0.0] * rows
        for unit, (row, column) in zip(ordered_units, slots, strict=True):
            layout = unit_layouts[unit]
            column_widths[column] = max(column_widths[column], layout["width"])
            row_heights[row] = max(row_heights[row], layout["height"])
        packed_width = sum(column_widths) + gap * max(0, columns - 1)
        packed_height = sum(row_heights) + gap * max(0, rows - 1)
        return packed_width, packed_height, column_widths, row_heights, slots

    board_aspect = usable_width / usable_height if usable_height > 0 else config.board_width_mm / config.board_height_mm
    ideal_columns = max(1, math.ceil(math.sqrt(family_count * board_aspect)))
    column_radius = max(4, math.ceil(ideal_columns / 2))
    candidate_columns = {
        1,
        family_count,
        *range(max(1, ideal_columns - column_radius), min(family_count, ideal_columns + column_radius) + 1),
    }
    candidates = []
    for columns in sorted(candidate_columns):
        packed_width, packed_height, column_widths, row_heights, slots = _grid(columns)
        if packed_width <= 0 or packed_height <= 0:
            continue
        fit_scale = min(
            usable_width / packed_width if packed_width else 1.0,
            usable_height / packed_height if packed_height else 1.0,
        )
        # Preserve natural cell pitch whenever it fits. Shrink only when every
        # candidate would otherwise exceed the authored board outline.
        scale = min(1.0, fit_scale)
        aspect_error = abs(math.log(max(1e-9, (packed_width / packed_height) / board_aspect)))
        shrink = max(0.0, 1.0 - fit_scale)
        candidates.append((shrink, aspect_error, packed_width * packed_height, columns,
                           column_widths, row_heights, slots, packed_width, packed_height, scale))
    if not candidates:
        return {}
    (
        _shrink,
        _aspect_error,
        _natural_area,
        _columns,
        column_widths,
        row_heights,
        slots,
        packed_width,
        packed_height,
        scale,
    ) = min(candidates)
    scaled_width = packed_width * scale
    scaled_height = packed_height * scale
    origin_x = (config.board_width_mm - scaled_width) / 2
    origin_y = (config.board_height_mm - scaled_height) / 2
    column_starts = []
    cursor = origin_x
    for width in column_widths:
        column_starts.append(cursor)
        cursor += (width + gap) * scale
    row_starts = []
    cursor = origin_y
    for height in row_heights:
        row_starts.append(cursor)
        cursor += (height + gap) * scale

    result: dict[str, tuple[float, float]] = {}
    for unit, (row, column) in zip(ordered_units, slots, strict=True):
        layout = unit_layouts[unit]
        center_x = column_starts[column] + column_widths[column] * scale / 2
        center_y = row_starts[row] + row_heights[row] * scale / 2
        for ref in layout["refs"]:
            record = family_records[ref]
            offset_x, offset_y = layout["offsets"][ref]
            x = center_x + offset_x
            y = center_y + offset_y
            x = max(config.edge_clearance_mm + record["half_width"],
                    min(x, config.board_width_mm - config.edge_clearance_mm - record["half_width"]))
            y = max(config.edge_clearance_mm + record["half_height"],
                    min(y, config.board_height_mm - config.edge_clearance_mm - record["half_height"]))
            result[ref] = (x, y)
    return result


_EDGE_ORDER = ("left", "right", "top", "bottom")


def _region_seed_config(region: dict[str, Any], config: PlacementConfig) -> PlacementConfig:
    """A seeding canvas the size of one region; its origin is the region's top-left corner."""
    left, top, right, bottom = region["bounds"]
    return replace(config, board_width_mm=right - left, board_height_mm=bottom - top, edge_clearance_mm=0.0)


def _region_family_grid_seed_positions(
    components: list[ComponentDef],
    config: PlacementConfig,
    regions: dict[str, dict[str, Any]],
    region_of: dict[str, str],
) -> dict[str, tuple[float, float]]:
    """Family-grid seed per region (and one for the free parts), so each family starts in its region."""

    def family_region(component: ComponentDef) -> str:
        root = str(getattr(component, "placement_parent_ref", "") or "").strip() or str(component.source_ref)
        return region_of.get(root, "")

    result = _family_grid_seed_positions([c for c in components if not family_region(c)], config)
    for region_id, region in sorted(regions.items()):
        members = [c for c in components if family_region(c) == region_id]
        left, top = region["bounds"][0], region["bounds"][1]
        for ref, (x, y) in _family_grid_seed_positions(members, _region_seed_config(region, config)).items():
            result[ref] = (x + left, y + top)
    return result


def _init_placements(
    components: list[ComponentDef],
    config: PlacementConfig,
    thermal_specs: dict[str, dict],
    si_specs: dict[str, dict],
    constraint_plan: _ConstraintPlan | None = None,
) -> list[ComponentPlacement]:
    """Create initial placement state with zone-based positions."""
    placements: list[ComponentPlacement] = []
    placement_by_ref: dict[str, ComponentPlacement] = {}
    plan_regions = (
        {row["id"]: row for row in constraint_plan.regions} if constraint_plan and constraint_plan.regions else {}
    )
    region_of = constraint_plan.region_of if plan_regions else {}
    if plan_regions:
        family_grid = _region_family_grid_seed_positions(components, config, plan_regions, region_of)
    else:
        family_grid = _family_grid_seed_positions(components, config)
    zone_counters: dict[str, int] = {}
    support_counters: dict[str, int] = {}
    support_seed_counters: dict[tuple[str, str, str, tuple[str, ...]], int] = {}

    # Owners must be placed before generated support parts so bypass,
    # bootstrap, feedback, and strap parts start next to the correct IC.
    ordered = sorted(
        enumerate(components),
        key=lambda item: (bool(getattr(item[1], "placement_parent_ref", "")), item[0]),
    )

    for _original_index, comp in ordered:
        if not comp.source_ref:
            continue

        w, h = estimate_component_size(comp)
        cat = (comp.category or "other").lower()
        if cat not in _ZONE_ANCHORS:
            cat = "passive" if comp.source_ref[0] in "RCL" else "other"
        parent_ref = str(getattr(comp, "placement_parent_ref", "") or "")
        placement_role = str(getattr(comp, "placement_role", "") or "")
        parent = placement_by_ref.get(parent_ref)

        if parent is not None:
            support_idx = support_counters.get(parent_ref, 0)
            support_counters[parent_ref] = support_idx + 1
            # Walk clockwise around the owner. The first support part lands
            # on the owner's power-entry side; later parts fan out in a tight
            # ring instead of falling into a board-wide passive bank.
            offsets = ((-1, 0), (0, -1), (1, 0), (0, 1), (-1, -1), (1, -1), (1, 1), (-1, 1))
            ox, oy = offsets[support_idx % len(offsets)]
            ring = support_idx // len(offsets)
            radius_x = parent.width / 2 + w / 2 + config.min_component_gap_mm + 0.6 + ring * (w + 0.6)
            radius_y = parent.height / 2 + h / 2 + config.min_component_gap_mm + 0.6 + ring * (h + 0.6)
            x = parent.x + ox * radius_x
            y = parent.y + oy * radius_y
            seed_index = 0
            support_role = placement_role.strip().casefold()
            parent_pin = str(getattr(comp, "placement_parent_pin", "") or "").strip()
            if parent_pin or support_role in _POWER_LOOP_ROLES:
                shared_nets = _shared_support_nets(parent, getattr(comp, "placement_pad_offsets", None))
                seed_key = (parent_ref, support_role, parent_pin, tuple(shared_nets))
                seed_index = support_seed_counters.get(seed_key, 0)
                support_seed_counters[seed_key] = seed_index + 1
            pad_seed = _support_seed_position(
                parent,
                w,
                h,
                getattr(comp, "placement_pad_offsets", None),
                config,
                endpoint_index=seed_index,
                parent_pin=parent_pin,
            )
            if pad_seed is not None:
                x, y = pad_seed
        else:
            seeded_position = family_grid.get(comp.source_ref)
            if seeded_position is not None:
                x, y = seeded_position
            else:
                seed_region = plan_regions.get(region_of.get(comp.source_ref, "")) if plan_regions else None
                if seed_region is not None:
                    # Category anchors scaled to the region the part is confined to.
                    zone_cx, zone_cy = _zone_center_mm(cat, _region_seed_config(seed_region, config))
                    zone_cx += seed_region["bounds"][0]
                    zone_cy += seed_region["bounds"][1]
                    counter_key = f"{seed_region['id']}\x00{cat}"
                else:
                    zone_cx, zone_cy = _zone_center_mm(cat, config)
                    counter_key = cat

                idx = zone_counters.get(counter_key, 0)
                zone_counters[counter_key] = idx + 1
                cols = max(1, int(math.sqrt(idx + 1)))
                row, col = divmod(idx, cols)
                offset_x = col * (w + config.min_component_gap_mm + 1.0)
                offset_y = row * (h + config.min_component_gap_mm + 1.0)
                x = zone_cx + offset_x
                y = zone_cy + offset_y

        x = max(
            config.edge_clearance_mm + w / 2,
            min(x, config.board_width_mm - config.edge_clearance_mm - w / 2),
        )
        y = max(
            config.edge_clearance_mm + h / 2,
            min(y, config.board_height_mm - config.edge_clearance_mm - h / 2),
        )

        fixed = (constraint_plan.fixed if constraint_plan else {}).get(comp.source_ref)
        edge_constraint = (constraint_plan.edges if constraint_plan else {}).get(comp.source_ref)
        rotation = (
            float(fixed.get("rotation", 0.0))
            if fixed
            else float(edge_constraint.get("rotation", 0.0))
            if edge_constraint
            else 0.0
        )
        layer = str(fixed.get("layer", "front")) if fixed else str(getattr(comp, "placement_layer", "front"))
        effective_w, effective_h = _rotated_dimensions(w, h, rotation)
        if edge_constraint:
            edge = edge_constraint["edge"]
            if edge == "left":
                x = config.edge_clearance_mm + effective_w / 2
            elif edge == "right":
                x = config.board_width_mm - config.edge_clearance_mm - effective_w / 2
            elif edge == "top":
                y = config.edge_clearance_mm + effective_h / 2
            elif edge == "bottom":
                y = config.board_height_mm - config.edge_clearance_mm - effective_h / 2
        region = plan_regions.get(region_of.get(comp.source_ref, "")) if plan_regions else None
        if region is not None and not fixed:
            box_left, box_top, box_right, box_bottom = _region_box(
                ComponentPlacement(ref=comp.source_ref, x=x, y=y, region_bounds=tuple(region["bounds"])), config
            )
            preferred_edges = constraint_plan.region_edges.get(comp.source_ref) if constraint_plan else None
            if preferred_edges and not edge_constraint:
                # Seed a field connector on the board edge its region reaches.
                distances = {"left": x - box_left, "right": box_right - x, "top": y - box_top,
                             "bottom": box_bottom - y}
                nearest = min(preferred_edges, key=lambda name: (distances[name], _EDGE_ORDER.index(name)))
                if nearest == "left":
                    x = box_left + effective_w / 2
                elif nearest == "right":
                    x = box_right - effective_w / 2
                elif nearest == "top":
                    y = box_top + effective_h / 2
                else:
                    y = box_bottom - effective_h / 2
            x = max(box_left + effective_w / 2, min(x, box_right - effective_w / 2))
            y = max(box_top + effective_h / 2, min(y, box_bottom - effective_h / 2))
        if fixed:
            x = float(fixed["x_mm"])
            y = float(fixed["y_mm"])

        mpn = component_part_number(comp)
        thermal = thermal_specs.get(mpn, {})
        si = si_specs.get(mpn, {})
        pin_nets = {
            **(getattr(comp, "power_pins", {}) or {}),
            **(getattr(comp, "pin_nets", {}) or {}),
        }

        placement = ComponentPlacement(
            ref=comp.source_ref,
            x=x,
            y=y,
            rotation=rotation,
            layer=layer,
            width=w,
            height=h,
            category=cat,
            is_power=cat in {"power", "regulator", "poe"},
            thermal_dissipation_w=thermal.get("pdiss_max_w", 0.0)
            if isinstance(thermal.get("pdiss_max_w"), (int, float))
            else 0.0,
            requires_impedance_control=si.get("requires_impedance_control", False),
            parent_ref=parent_ref,
            parent_pin=str(getattr(comp, "placement_parent_pin", "") or ""),
            placement_role=placement_role,
            block_id=str(getattr(comp, "block_id", "") or "").strip(),
            functional_section=str(getattr(comp, "functional_section", "") or "").strip(),
            locked=bool(fixed),
            constraint_locked=bool(fixed),
            edge_constrained=bool(edge_constraint),
            rotation_locked=bool(edge_constraint and "rotation" in edge_constraint and not fixed),
            net_pad_offsets=getattr(comp, "placement_pad_offsets", None),
            pin_offsets=getattr(comp, "placement_pin_offsets", None),
            pin_nets=pin_nets,
            reference_size_mm=getattr(comp, "placement_reference_size_mm", None),
            native_footprint_id=str(getattr(comp, "placement_native_footprint_id", "") or ""),
            native_pad_geometry=getattr(comp, "placement_native_pad_geometry", None),
            native_reference_locked=getattr(comp, "placement_native_reference_locked", None),
            native_surface_copper_layer_id=getattr(
                comp, "placement_native_surface_copper_layer_id", None
            ),
            native_surface_copper_side=getattr(comp, "placement_native_surface_copper_side", None),
            native_board_copper_layer_ids=getattr(
                comp, "placement_native_board_copper_layer_ids", None
            ),
            native_board_copper_layer_inventory_complete=getattr(
                comp, "placement_native_board_copper_layer_inventory_complete", None
            ),
            native_known_copper_layer_ids=getattr(
                comp, "placement_native_known_copper_layer_ids", None
            ),
            native_known_copper_layer_inventory_complete=getattr(
                comp, "placement_native_known_copper_layer_inventory_complete", None
            ),
            native_footprint_is_smd=getattr(comp, "placement_native_footprint_is_smd", None),
            native_opposite_courtyard_known=getattr(
                comp, "placement_native_opposite_courtyard_known", None
            ),
            native_opposite_courtyard_present=getattr(
                comp, "placement_native_opposite_courtyard_present", None
            ),
            geometry_status=str(getattr(comp, "placement_geometry_status", "estimated") or "estimated"),
            region_id=region["id"] if region is not None else "",
            region_bounds=tuple(region["bounds"]) if region is not None else None,
        )
        placements.append(placement)
        placement_by_ref[placement.ref] = placement

    return placements


def _proven_native_surface(placement: ComponentPlacement) -> str | None:
    """Return the physical surface only for complete, native, solid SMD pads.

    The native inspector must explicitly identify the footprint's copper
    surface, each pad's copper layers, and confirm no opposite-side courtyard.
    Every pad must be known, non-drilled SMD geometry on that one surface.
    Missing, mixed, through-hole, NPTH, or otherwise unfamiliar metadata
    remains blocking.
    """
    side = str(placement.layer).lower()
    surface_layer = placement.native_surface_copper_layer_id
    native_side = placement.native_surface_copper_side
    board_copper_layers = placement.native_board_copper_layer_ids
    board_layer_signature = tuple(board_copper_layers) if isinstance(board_copper_layers, list) else ()
    known_copper_layers = placement.native_known_copper_layer_ids
    known_layer_signature = tuple(known_copper_layers) if isinstance(known_copper_layers, list) else ()
    pads = placement.native_pad_geometry
    pad_signature = _native_pad_geometry_signature(pads)
    cached = placement.native_surface_cache
    cache_key = (
        side,
        surface_layer,
        native_side,
        board_layer_signature,
        known_layer_signature,
        placement.geometry_status,
        placement.native_footprint_id,
        placement.native_board_copper_layer_inventory_complete,
        placement.native_known_copper_layer_inventory_complete,
        placement.native_footprint_is_smd,
        placement.native_opposite_courtyard_known,
        placement.native_opposite_courtyard_present,
        placement.width,
        placement.height,
        pad_signature,
    )
    if cached is not None and cached[0] == cache_key:
        return cached[1]

    def cache(value: str | None) -> str | None:
        placement.native_surface_cache = (cache_key, value)
        return value

    if (placement.geometry_status != "board_geometry" or not placement.native_footprint_id
            or placement.native_footprint_is_smd is not True
            or placement.native_opposite_courtyard_known is not True
            or placement.native_opposite_courtyard_present is not False):
        return cache(None)
    if (type(surface_layer) is not int or native_side not in {"front", "back"}
            or native_side != side):
        return cache(None)
    if (not isinstance(board_copper_layers, list) or not board_copper_layers
            or any(type(value) is not int or value < 0 for value in board_copper_layers)
            or len(set(board_copper_layers)) != len(board_copper_layers)
            or placement.native_board_copper_layer_inventory_complete is not True
            or surface_layer not in board_copper_layers):
        return cache(None)
    if (not isinstance(known_copper_layers, list) or not known_copper_layers
            or any(type(value) is not int or value < 0 for value in known_copper_layers)
            or len(set(known_copper_layers)) != len(known_copper_layers)
            or placement.native_known_copper_layer_inventory_complete is not True
            or not set(board_copper_layers) <= set(known_copper_layers)
            or surface_layer not in known_copper_layers):
        return cache(None)
    known_copper_set = set(known_copper_layers)
    if not isinstance(pads, list) or not pads:
        return cache(None)
    if (not math.isfinite(placement.width) or not math.isfinite(placement.height)
            or placement.width <= 0 or placement.height <= 0):
        return cache(None)
    for pad in pads:
        if not isinstance(pad, dict) or pad.get("surface_shape_known") is not True:
            return cache(None)
        if pad.get("known_shape") is not True:
            ratio = pad.get("roundrect_radius_ratio")
            if (pad.get("native_roundrect") is not True
                    or type(ratio) not in (int, float)
                    or not math.isfinite(float(ratio)) or not 0.0 <= float(ratio) <= 0.5):
                return cache(None)
        if type(pad.get("attribute")) is not int or pad["attribute"] != 1:  # pcbnew.PAD_ATTRIB_SMD
            return cache(None)
        if (type(pad.get("shape")) is not int or not isinstance(pad.get("number"), str)
                or not pad["number"]):
            return cache(None)
        size = pad.get("size_iu")
        drill = pad.get("drill_iu")
        layers = pad.get("layers")
        if (not isinstance(size, list) or len(size) != 2
                or any(type(value) is not int or value <= 0 for value in size)):
            return cache(None)
        if (not isinstance(drill, list) or len(drill) != 2
                or any(type(value) is not int or value != 0 for value in drill)):
            return cache(None)
        if (not isinstance(layers, list) or not layers
                or any(type(value) is not int or value < 0 for value in layers)
                or len(set(layers)) != len(layers)):
            return cache(None)
        copper_layers = pad.get("copper_layers")
        # Include disabled-but-known copper layers in the pad mask. A pad
        # spanning an inner copper layer remains mixed even when the current
        # board stack has that layer disabled.
        actual_copper_layers = sorted(set(layers) & known_copper_set)
        if (not isinstance(copper_layers, list) or copper_layers != actual_copper_layers
                or actual_copper_layers != [surface_layer]):
            return cache(None)
    return cache(side)


def _native_pad_geometry_signature(pads: Any) -> tuple[Any, ...]:
    """Build a value signature so in-place native-pad mutations invalidate proof."""
    fields = (
        "known_shape", "surface_shape_known", "native_roundrect",
        "roundrect_radius_ratio", "attribute", "shape", "number", "size_iu",
        "drill_iu", "layers", "copper_layers",
    )

    def freeze(value: Any) -> Any:
        if value is None or type(value) in (bool, int, float, str):
            return (type(value).__name__, value)
        if isinstance(value, (list, tuple)):
            return (type(value).__name__, tuple(freeze(item) for item in value))
        return ("unsupported", type(value).__module__, type(value).__qualname__, repr(value))

    if not isinstance(pads, list):
        return ("invalid-container", type(pads).__module__, type(pads).__qualname__, repr(pads))
    return tuple(
        ("pad", tuple((name, freeze(pad.get(name))) for name in fields))
        if isinstance(pad, dict)
        else ("invalid-pad", type(pad).__module__, type(pad).__qualname__, repr(pad))
        for pad in pads
    )


def _proven_opposite_native_smd_sides(
    a: ComponentPlacement,
    b: ComponentPlacement,
    *,
    surface_cache: dict[int, str | None] | None = None,
    a_index: int | None = None,
    b_index: int | None = None,
) -> bool:
    """Prove both native bodies are mounted on distinct PCB surfaces."""
    if str(a.layer).lower() == str(b.layer).lower():
        return False

    def proven(placement: ComponentPlacement, index: int | None) -> str | None:
        if surface_cache is None or index is None:
            return _proven_native_surface(placement)
        if index not in surface_cache:
            surface_cache[index] = _proven_native_surface(placement)
        return surface_cache[index]

    first_side = proven(a, a_index)
    second_side = proven(b, b_index)
    return first_side is not None and second_side is not None and first_side != second_side


def _overlap_area(
    a: ComponentPlacement,
    b: ComponentPlacement,
    gap: float = 0.0,
    *,
    _surface_cache: dict[int, str | None] | None = None,
    _a_index: int | None = None,
    _b_index: int | None = None,
) -> float:
    """Calculate overlap area between two components (including gap)."""
    if _proven_opposite_native_smd_sides(
        a, b, surface_cache=_surface_cache, a_index=_a_index, b_index=_b_index
    ):
        return 0.0
    aw, ah = _effective_dimensions(a)
    bw, bh = _effective_dimensions(b)
    # Split the requested edge-to-edge gap between the two courtyards.
    ax1, ay1 = a.x - (aw + gap) / 2, a.y - (ah + gap) / 2
    ax2, ay2 = a.x + (aw + gap) / 2, a.y + (ah + gap) / 2
    bx1, by1 = b.x - (bw + gap) / 2, b.y - (bh + gap) / 2
    bx2, by2 = b.x + (bw + gap) / 2, b.y + (bh + gap) / 2

    dx = min(ax2, bx2) - max(ax1, bx1)
    dy = min(ay2, by2) - max(ay1, by1)
    if dx > 0 and dy > 0:
        return dx * dy
    return 0.0


def _overlapping_pairs(
    placements: list[ComponentPlacement],
    gap: float = 0.0,
) -> list[tuple[int, int, float]]:
    """Return exact positive courtyard overlaps using an x-axis sweep.

    Placement scoring calls this for every annealing candidate. A full pair
    scan dominates large boards even when most courtyards are far apart. The
    sweep only skips pairs whose expanded x intervals cannot overlap; all
    surviving candidates still pass through the canonical overlap geometry.
    Results retain the original pair order for deterministic cost sums.
    """
    if gap < 0:
        # Configuration rejects negative spacing, but keep this private
        # geometry helper exactly equivalent for direct callers too.
        return [
            (i, j, area)
            for i in range(len(placements))
            for j in range(i + 1, len(placements))
            if (area := _overlap_area(placements[i], placements[j], gap)) > 0
        ]
    boxes = []
    for index, placement in enumerate(placements):
        width, height = _effective_dimensions(placement)
        half_width, half_height = (width + gap) / 2, (height + gap) / 2
        boxes.append(
            (
                placement.x - half_width,
                placement.x + half_width,
                placement.y - half_height,
                placement.y + half_height,
                index,
                placement,
            )
        )
    boxes.sort(key=lambda box: (box[0], box[4]))

    active: dict[int, tuple[float, float, float, float, int, ComponentPlacement]] = {}
    expiry: list[tuple[float, int]] = []
    pairs: list[tuple[int, int, float]] = []
    # Keep proof reuse local to this unchanged placement sweep. Direct geometry
    # calls continue to validate current native pad contents on every call.
    surface_cache: dict[int, str | None] = {}
    for box in boxes:
        left, right, top, bottom, index, placement = box
        while expiry and expiry[0][0] <= left:
            _end, old_index = heapq.heappop(expiry)
            active.pop(old_index, None)
        for other_index in sorted(active):
            other = active[other_index]
            if bottom <= other[2] or top >= other[3]:
                continue
            first_index, second_index = sorted((other_index, index))
            first, second = placements[first_index], placements[second_index]
            area = _overlap_area(
                first, second, gap, _surface_cache=surface_cache,
                _a_index=first_index, _b_index=second_index,
            )
            if area > 0:
                pairs.append((min(index, other_index), max(index, other_index), area))
        active[index] = box
        heapq.heappush(expiry, (right, index))
    pairs.sort(key=lambda pair: (pair[0], pair[1]))
    return pairs


def _effective_dimensions(placement: ComponentPlacement) -> tuple[float, float]:
    """Conservative axis-aligned extent, including non-orthogonal rotation."""
    return _rotated_dimensions(placement.width, placement.height, placement.rotation)


def _rotated_dimensions(width: float, height: float, rotation: float) -> tuple[float, float]:
    rotation %= 180
    if rotation == 0:
        return width, height
    if rotation == 90:
        return height, width
    angle = math.radians(rotation)
    cosine, sine = abs(math.cos(angle)), abs(math.sin(angle))
    return (
        round(width * cosine + height * sine, 12),
        round(width * sine + height * cosine, 12),
    )


def _rectangle_clearance(a: ComponentPlacement, b: ComponentPlacement) -> float:
    """Return edge-to-edge clearance between rotated rectangular courtyards."""
    aw, ah = _effective_dimensions(a)
    bw, bh = _effective_dimensions(b)
    dx = max(0.0, abs(a.x - b.x) - (aw + bw) / 2)
    dy = max(0.0, abs(a.y - b.y) - (ah + bh) / 2)
    return math.hypot(dx, dy)


def _support_body_clearance_applies(a: ComponentPlacement, b: ComponentPlacement) -> bool:
    """Whether 2D body-spacing applies to this pair of board surfaces."""
    return not _proven_opposite_native_smd_sides(a, b)


def _is_parent_support_pair(a: ComponentPlacement, b: ComponentPlacement) -> bool:
    return a.parent_ref == b.ref or b.parent_ref == a.ref


def _intersects_keepout(placement: ComponentPlacement, keepout: dict[str, Any]) -> bool:
    width, height = _effective_dimensions(placement)
    left = placement.x - width / 2
    right = placement.x + width / 2
    top = placement.y - height / 2
    bottom = placement.y + height / 2
    keepout_left = float(keepout["x_mm"])
    keepout_top = float(keepout["y_mm"])
    keepout_right = keepout_left + float(keepout["width_mm"])
    keepout_bottom = keepout_top + float(keepout["height_mm"])
    return right > keepout_left and left < keepout_right and bottom > keepout_top and top < keepout_bottom


def _cost_overlap(placements: list[ComponentPlacement], gap: float) -> float:
    """Penalty for overlapping components."""
    total = sum(area for _i, _j, area in _overlapping_pairs(placements, gap))
    return total * 1000.0  # Heavy penalty


def _cost_support_body_clearance(placements: list[ComponentPlacement], config: PlacementConfig) -> float:
    by_ref = {placement.ref: placement for placement in placements}
    total = 0.0
    for support in placements:
        if not support.parent_ref:
            continue
        parent = by_ref.get(support.parent_ref)
        if parent is None:
            continue
        if not _support_body_clearance_applies(support, parent):
            continue
        clearance = _rectangle_clearance(support, parent)
        if clearance < config.support_body_clearance_mm:
            total += (config.support_body_clearance_mm - clearance) ** 2 * 10_000.0
    return total


def _cost_keepouts(placements: list[ComponentPlacement], constraint_plan: _ConstraintPlan | None) -> float:
    if not constraint_plan or not constraint_plan.keepouts:
        return 0.0
    return 100_000.0 * sum(
        1 for placement in placements for keepout in constraint_plan.keepouts if _intersects_keepout(placement, keepout)
    )


def _cost_boundary(placements: list[ComponentPlacement], config: PlacementConfig) -> float:
    """Penalty for components outside board boundary."""
    total = 0.0
    for p in placements:
        margin = config.edge_clearance_mm
        width, height = _effective_dimensions(p)
        if p.x - width / 2 < margin:
            total += (margin - (p.x - width / 2)) ** 2
        if p.x + width / 2 > config.board_width_mm - margin:
            total += ((p.x + width / 2) - (config.board_width_mm - margin)) ** 2
        if p.y - height / 2 < margin:
            total += (margin - (p.y - height / 2)) ** 2
        if p.y + height / 2 > config.board_height_mm - margin:
            total += ((p.y + height / 2) - (config.board_height_mm - margin)) ** 2
    return total * 500.0


def _cost_thermal(placements: list[ComponentPlacement]) -> float:
    """Penalty for hot components placed too close together."""
    total = 0.0
    hot = [p for p in placements if p.thermal_dissipation_w > 0.1]
    for i in range(len(hot)):
        for j in range(i + 1, len(hot)):
            dist = math.hypot(hot[i].x - hot[j].x, hot[i].y - hot[j].y)
            combined_heat = hot[i].thermal_dissipation_w + hot[j].thermal_dissipation_w
            if dist < 15.0:  # Within 15mm
                total += combined_heat * (15.0 - dist)
    return total * 10.0


def _cost_zone(
    placements: list[ComponentPlacement],
    config: PlacementConfig,
    connectivity_pairs: dict[tuple[str, str], float] | None = None,
) -> float:
    """Penalty for drifting from category zones, softened by family affinity.

    Category anchors are useful for isolated components, but can split a
    connected block when its members have different categories. Scale the
    anchor term by the root's bounded electrical and explicit grouping degree;
    generated support parts also inherit their owner's affinity.
    """
    total = 0.0
    by_ref = {placement.ref: placement for placement in placements}
    root_affinity: dict[str, float] = {}
    for (left, right), weight in (connectivity_pairs or {}).items():
        if not math.isfinite(weight) or weight <= 0:
            continue
        if left in by_ref:
            root_affinity[left] = root_affinity.get(left, 0.0) + weight
        if right in by_ref:
            root_affinity[right] = root_affinity.get(right, 0.0) + weight

    for members in _functional_groups(placements).values():
        if len(members) < 2:
            continue
        for member in members:
            root_affinity[member.ref] = root_affinity.get(member.ref, 0.0) + min(len(members) - 1, 3)

    for p in placements:
        ideal_x, ideal_y = _zone_center_mm(p.category, config)
        dist = math.hypot(p.x - ideal_x, p.y - ideal_y)
        root_ref = p.parent_ref or p.ref
        affinity = root_affinity.get(root_ref, 0.0)
        # Keep at least 30% of the original anchor pull. The square-root
        # response prevents high-fanout nets from erasing category intent.
        attraction = max(0.3, 1.0 / (1.0 + math.sqrt(affinity)))
        if p.parent_ref:
            attraction = min(attraction, 0.3)
        total += dist * 0.1 * attraction
    return total


def _net_weight(net_name: str) -> float:
    upper = (net_name or "").upper()
    if not upper or upper.startswith(_GROUND_NET_PREFIXES):
        return 0.0
    if upper.startswith(_POWER_NET_PREFIXES):
        return 0.5
    if any(token in upper for token in _HIGH_SPEED_NET_TOKENS):
        return 3.0
    return 1.0


def _is_voltage_rail(net_name: str) -> bool:
    return bool(
        re.search(
            r"(?<![A-Z0-9])\+?\d+(?:\.\d+)?V\d*(?![A-Z0-9])",
            (net_name or "").upper(),
        )
    )


def _build_connectivity_pairs(components: list[ComponentDef]) -> dict[tuple[str, str], float]:
    """Collapse shared nets into weighted functional-block attractions.

    Generated passives inherit their owner's identity here. Treating every
    decoupler on a power rail as an independent graph vertex creates a dense
    all-to-all clique that overwhelms useful block-to-block connectivity.
    """
    pair_weights: dict[tuple[str, str], float] = {}
    owner_by_ref = {
        str(component.source_ref): str(getattr(component, "placement_parent_ref", "") or component.source_ref)
        for component in components
        if component.source_ref
    }
    for net_name, refs in _build_net_component_map(components).items():
        block_refs = sorted({owner_by_ref.get(ref, ref) for ref in refs})
        if len(block_refs) < 2:
            continue
        weight = _net_weight(net_name)
        if weight <= 0:
            continue
        for a, b in combinations(block_refs, 2):
            key = tuple(sorted((a, b)))
            # A shared bus must not grow quadratically stronger than an
            # equally important point-to-point net as its fanout increases.
            pair_weights[key] = pair_weights.get(key, 0.0) + weight / (len(block_refs) - 1)
    return pair_weights


def _cost_connectivity(
    placements: list[ComponentPlacement],
    connectivity_pairs: dict[tuple[str, str], float],
) -> float:
    """Penalty for placing connected components far apart."""
    if placements and all(p.net_pad_offsets is not None for p in placements):
        # Real-board placement evaluates the rotated pad endpoints. Component
        # centers cannot distinguish a useful 180-degree rotation from one
        # that points every signal pad away from its destination.
        endpoints: dict[str, list[tuple[float, float]]] = {}
        for p in placements:
            angle = math.radians(p.rotation)
            c, s = math.cos(angle), math.sin(angle)
            for net, offsets in (p.net_pad_offsets or {}).items():
                endpoints.setdefault(net, []).extend((p.x + x * c + y * s, p.y - x * s + y * c) for x, y in offsets)
        total = 0.0
        for net, points in endpoints.items():
            if len(points) < 2:
                continue
            xs, ys = zip(*points)
            hpwl = max(xs) - min(xs) + max(ys) - min(ys)
            total += hpwl * hpwl * _net_weight(net) / (len(points) - 1)
        return total * 0.2
    if not connectivity_pairs:
        return 0.0
    placement_by_ref = {p.ref: p for p in placements}
    total = 0.0
    for (ref_a, ref_b), weight in connectivity_pairs.items():
        a = placement_by_ref.get(ref_a)
        b = placement_by_ref.get(ref_b)
        if a is None or b is None:
            continue
        dx = a.x - b.x
        dy = a.y - b.y
        total += (dx * dx + dy * dy) * weight
    return total * 0.2


def _cost_parent_affinity(placements: list[ComponentPlacement]) -> float:
    """Keep generated support parts close to the IC they electrically serve."""
    by_ref = {placement.ref: placement for placement in placements}
    total = 0.0
    for placement in placements:
        if not placement.parent_ref:
            continue
        parent = by_ref.get(placement.parent_ref)
        if parent is None:
            total += 10_000.0
            continue
        distance, _distance_model = _parent_affinity_distance(parent, placement)
        role = placement.placement_role.strip().casefold()
        critical = role in _CRITICAL_SUPPORT_ROLES
        preferred = 4.0 if critical else 8.0
        weight = 35.0 if critical else 12.0
        total += distance * weight
        if distance > preferred:
            total += (distance - preferred) ** 2 * weight * 5.0
        loop = _local_power_loop_geometry(parent, placement)
        if loop is not None:
            # A capped quadratic reward makes both local legs matter while
            # keeping distant shared pads from dominating the full board.
            total += 20.0 * (min(loop["supply_leg_mm"], 12.0) ** 2 + min(loop["return_leg_mm"], 12.0) ** 2)
        else:
            pin_distance = _parent_pin_distance(parent, placement)
            if pin_distance is not None:
                total += 20.0 * min(pin_distance, 12.0) ** 2

    # Keep a regulator output capacitor near the inductor terminal on their
    # shared supply rail. Both parts must belong to the same owner block.
    outputs = [p for p in placements if p.placement_role.strip().casefold() == "output_cap"]
    inductors = [p for p in placements if p.placement_role.strip().casefold() == "inductor"]
    for output in outputs:
        for inductor in inductors:
            if output.parent_ref and output.parent_ref == inductor.parent_ref:
                distance = _support_power_rail_distance(output, inductor)
                if distance is not None:
                    total += 16.0 * min(distance, 12.0) ** 2
    return total


def _rotated_net_endpoints(
    placement: ComponentPlacement,
    net: str,
) -> list[tuple[float, float]]:
    offsets = (placement.net_pad_offsets or {}).get(net, [])
    angle = math.radians(placement.rotation)
    cosine, sine = math.cos(angle), math.sin(angle)
    return [(placement.x + x * cosine + y * sine, placement.y - x * sine + y * cosine) for x, y in offsets]


def _rotated_local_endpoint(
    placement: ComponentPlacement,
    offset: tuple[float, float],
) -> tuple[float, float]:
    angle = math.radians(placement.rotation)
    cosine, sine = math.cos(angle), math.sin(angle)
    x, y = offset
    return placement.x + x * cosine + y * sine, placement.y - x * sine + y * cosine


def _parent_pin_distance(
    parent: ComponentPlacement,
    support: ComponentPlacement,
) -> float | None:
    """Distance from an explicitly associated owner pin to the support pad."""
    pin = support.parent_pin.strip()
    if not pin or parent.pin_offsets is None or parent.pin_nets is None:
        return None
    offset = parent.pin_offsets.get(pin)
    net = parent.pin_nets.get(pin)
    support_offsets = (support.net_pad_offsets or {}).get(net or "", [])
    if offset is None or not net or not support_offsets:
        return None
    parent_point = _rotated_local_endpoint(parent, offset)
    return min(math.hypot(parent_point[0] - x, parent_point[1] - y) for x, y in _rotated_net_endpoints(support, net))


def _support_power_rail_distance(
    first: ComponentPlacement,
    second: ComponentPlacement,
) -> float | None:
    if first.net_pad_offsets is None or second.net_pad_offsets is None:
        return None
    shared_rails = sorted(
        net
        for net in first.net_pad_offsets.keys() & second.net_pad_offsets.keys()
        if _is_power_rail(net) and first.net_pad_offsets.get(net) and second.net_pad_offsets.get(net)
    )
    distances = [
        math.hypot(ax - bx, ay - by)
        for net in shared_rails
        for ax, ay in _rotated_net_endpoints(first, net)
        for bx, by in _rotated_net_endpoints(second, net)
    ]
    return min(distances) if distances else None


def _is_ground_net(net_name: str) -> bool:
    return (net_name or "").upper().startswith(_GROUND_NET_PREFIXES)


def _is_power_rail(net_name: str) -> bool:
    upper = (net_name or "").upper()
    return upper.startswith(_POWER_NET_PREFIXES) or _is_voltage_rail(upper)


def _local_power_loop_geometry(
    parent: ComponentPlacement,
    support: ComponentPlacement,
) -> dict[str, Any] | None:
    """Return local straight-line supply/return pad distances for a decoupler.

    This is a placement proxy based only on actual shared pad coordinates. It
    does not estimate routed copper length or electrical loop performance.
    """
    if support.placement_role.strip().casefold() not in _POWER_LOOP_ROLES or support.net_pad_offsets is None:
        return None
    shared = (parent.net_pad_offsets or {}).keys() & support.net_pad_offsets.keys()
    rails = sorted(net for net in support.net_pad_offsets if _is_power_rail(net))
    grounds = sorted(net for net in shared if _is_ground_net(net))
    owner_pin = support.parent_pin.strip()
    owner_pin_net = (parent.pin_nets or {}).get(owner_pin)
    owner_offset = (parent.pin_offsets or {}).get(owner_pin)
    if owner_pin_net in rails:
        rails = [owner_pin_net]
    if not rails or not grounds:
        return None

    candidates: list[tuple[float, float, float, str, str]] = []
    for rail in rails:
        if owner_pin and owner_pin_net == rail and owner_offset is not None:
            parent_rail = [_rotated_local_endpoint(parent, owner_offset)]
        else:
            parent_rail = _rotated_net_endpoints(parent, rail)
        if not parent_rail:
            continue
        support_rail = _rotated_net_endpoints(support, rail)
        if not parent_rail or not support_rail:
            continue
        supply_leg = min(math.hypot(px - sx, py - sy) for px, py in parent_rail for sx, sy in support_rail)
        for ground in grounds:
            parent_ground = _rotated_net_endpoints(parent, ground)
            support_ground = _rotated_net_endpoints(support, ground)
            if not parent_ground or not support_ground:
                continue
            return_leg = min(math.hypot(px - sx, py - sy) for px, py in parent_ground for sx, sy in support_ground)
            loop_mm = supply_leg + return_leg
            candidates.append((loop_mm, supply_leg, return_leg, rail, ground))
    if not candidates:
        return None
    loop_mm, supply_leg, return_leg, rail, ground = min(candidates)
    return {
        "supply_net": rail,
        "ground_net": ground,
        "owner_pin": owner_pin if owner_pin and owner_pin_net == rail and owner_offset is not None else "",
        "supply_leg_mm": supply_leg,
        "return_leg_mm": return_leg,
        "geometric_loop_mm": loop_mm,
    }


def _parent_affinity_distance(
    parent: ComponentPlacement,
    support: ComponentPlacement,
) -> tuple[float, str]:
    """Measure support proximity at shared non-ground pads, falling back to centers.

    Ground-only coincidence is deliberately not treated as a placement anchor:
    the shared return plane connects nearly every block and would pull unrelated
    support parts toward arbitrary ground pads.
    """
    if parent.net_pad_offsets is not None and support.net_pad_offsets is not None:
        common_signal_nets = _shared_support_nets(parent, support.net_pad_offsets)
        per_net_distances = []
        for net in common_signal_nets:
            endpoint_distances = [
                math.hypot(parent_point[0] - support_point[0], parent_point[1] - support_point[1])
                for parent_point in _rotated_net_endpoints(parent, net)
                for support_point in _rotated_net_endpoints(support, net)
            ]
            if endpoint_distances:
                per_net_distances.append(min(endpoint_distances))
        if per_net_distances:
            return max(per_net_distances), "pad_endpoints"
    return math.hypot(parent.x - support.x, parent.y - support.y), "component_centers"


def _shared_support_nets(
    parent: ComponentPlacement,
    support_pad_offsets: dict[str, list[tuple[float, float]]] | None,
) -> list[str]:
    if parent.net_pad_offsets is None or support_pad_offsets is None:
        return []
    common = sorted(
        net
        for net in parent.net_pad_offsets.keys() & support_pad_offsets.keys()
        if _net_weight(net) > 0 and parent.net_pad_offsets.get(net) and support_pad_offsets.get(net)
    )
    dedicated_signals = [net for net in common if _net_weight(net) > 0.5 and not _is_voltage_rail(net)]
    return dedicated_signals or common


def _support_seed_position(
    parent: ComponentPlacement,
    support_width: float,
    support_height: float,
    support_pad_offsets: dict[str, list[tuple[float, float]]] | None,
    config: PlacementConfig,
    *,
    endpoint_index: int = 0,
    parent_pin: str = "",
) -> tuple[float, float] | None:
    """Seed supports at real shared pads, balancing equivalent decouplers."""
    if parent.net_pad_offsets is None or support_pad_offsets is None:
        return None
    shared = _shared_support_nets(parent, support_pad_offsets)
    directions: list[tuple[float, float, str, float]] = []
    pin_offset = (parent.pin_offsets or {}).get(parent_pin) if parent_pin else None
    pin_net = (parent.pin_nets or {}).get(parent_pin) if parent_pin else None
    if pin_offset is not None and pin_net in shared:
        x, y = _rotated_local_endpoint(parent, pin_offset)
        x -= parent.x
        y -= parent.y
        distance = math.hypot(x, y)
        if distance > 1e-6:
            directions.append((x / distance, y / distance, pin_net, distance))
    else:
        for net in shared:
            for x, y in _rotated_net_endpoints(parent, net):
                x -= parent.x
                y -= parent.y
                distance = math.hypot(x, y)
                if distance > 1e-6:
                    directions.append((x / distance, y / distance, net, distance))
    if not directions:
        return None

    # Keep the strongest shared net and its outermost physical pad row. For
    # equivalent bypass parts, rotate through those real pads in angular order
    # instead of stacking every seed beside the same tied endpoint.
    strongest = max(
        directions,
        key=lambda item: (item[3], item[2], item[1], item[0]),
    )
    net_anchors = [item for item in directions if item[2] == strongest[2]]
    farthest_radius = max(item[3] for item in net_anchors)
    anchors = [item for item in net_anchors if math.isclose(item[3], farthest_radius, abs_tol=1e-6)]
    anchors.sort(key=lambda item: (math.atan2(item[1], item[0]), item[0], item[1]))
    anchor_index = endpoint_index % len(anchors)
    ux, uy, _net, _radius = anchors[anchor_index]
    parent_width, parent_height = _effective_dimensions(parent)
    separation = max(config.min_component_gap_mm, config.support_body_clearance_mm)
    half_width = (parent_width + support_width) / 2
    half_height = (parent_height + support_height) / 2

    def clearance(distance: float) -> float:
        dx = max(0.0, abs(ux * distance) - half_width)
        dy = max(0.0, abs(uy * distance) - half_height)
        return math.hypot(dx, dy)

    low, high = 0.0, max(half_width, half_height, 1.0)
    while clearance(high) < config.support_body_clearance_mm:
        high *= 2
    for _ in range(48):
        middle = (low + high) / 2
        if clearance(middle) < config.support_body_clearance_mm:
            low = middle
        else:
            high = middle
    body_clearance_distance = high
    gap_distances = []
    if abs(ux) > 1e-9:
        gap_distances.append((half_width + config.min_component_gap_mm) / abs(ux))
    if abs(uy) > 1e-9:
        gap_distances.append((half_height + config.min_component_gap_mm) / abs(uy))
    distance = max(body_clearance_distance, min(gap_distances))
    ring = endpoint_index // len(anchors)
    distance += ring * (max(support_width, support_height) + separation)
    return parent.x + ux * distance, parent.y + uy * distance


def _cost_edge_affinity(placements: list[ComponentPlacement], config: PlacementConfig) -> float:
    """Penalize externally accessible and antenna parts placed deep inside the board."""
    total = 0.0
    for placement in placements:
        if placement.category not in {"connector", "usb", "debug", "rf"}:
            continue
        width, height = _effective_dimensions(placement)
        distances = (
            placement.x - width / 2,
            config.board_width_mm - (placement.x + width / 2),
            placement.y - height / 2,
            config.board_height_mm - (placement.y + height / 2),
        )
        nearest_edge = max(0.0, min(distances))
        target = config.edge_clearance_mm + (3.0 if placement.category == "rf" else 1.0)
        if nearest_edge > target:
            total += (nearest_edge - target) ** 2 * (20.0 if placement.category == "rf" else 8.0)
    return total


def _cost_noise_separation(placements: list[ComponentPlacement]) -> float:
    """Keep RF/clock/analog circuitry away from switching power blocks."""
    noisy = [p for p in placements if p.category in {"power", "regulator", "poe"} and not p.parent_ref]
    sensitive = [
        p for p in placements if p.category in {"rf", "clock", "analog", "sensor", "sensors"} and not p.parent_ref
    ]
    total = 0.0
    for source in noisy:
        for victim in sensitive:
            distance = math.hypot(source.x - victim.x, source.y - victim.y)
            if distance < 12.0:
                total += (12.0 - distance) ** 2 * 8.0
    return total


def _cost_compactness(placements: list[ComponentPlacement], config: PlacementConfig) -> float:
    """Discourage sparse island placement when connectivity data is incomplete."""
    content = [
        placement
        for placement in placements
        if placement.category not in {"connector", "usb", "debug", "rf"} and not placement.constraint_locked
    ]
    owners = [placement for placement in content if not placement.parent_ref]
    if len(content) < 2:
        return 0.0
    # Primary parts determine island cohesion. Every movable courtyard,
    # including support parts, determines the occupied envelope and its center.
    radial_members = owners if len(owners) >= 2 else content
    center_x = sum(placement.x for placement in radial_members) / len(radial_members)
    center_y = sum(placement.y for placement in radial_members) / len(radial_members)
    radial = sum(math.hypot(placement.x - center_x, placement.y - center_y) for placement in radial_members)
    bounds = [
        (
            placement.x - _effective_dimensions(placement)[0] / 2,
            placement.y - _effective_dimensions(placement)[1] / 2,
            placement.x + _effective_dimensions(placement)[0] / 2,
            placement.y + _effective_dimensions(placement)[1] / 2,
        )
        for placement in content
    ]
    min_x = min(bound[0] for bound in bounds)
    min_y = min(bound[1] for bound in bounds)
    max_x = max(bound[2] for bound in bounds)
    max_y = max(bound[3] for bound in bounds)
    content_center_x = (min_x + max_x) / 2
    content_center_y = (min_y + max_y) / 2
    board_center_x = config.board_width_mm / 2
    board_center_y = config.board_height_mm / 2
    centering = (content_center_x - board_center_x) ** 2 + (content_center_y - board_center_y) ** 2
    area = (max_x - min_x) * (max_y - min_y)
    if len(owners) < 2:
        return radial * 2.5 + area + centering * 0.25
    return radial * 2.5 + area * 0.4 + centering * 20.0


def _functional_group_key(placement: ComponentPlacement) -> tuple[str, str] | None:
    """Use the narrowest available design grouping identifier."""
    block_id = placement.block_id.strip()
    if block_id:
        return ("block_id", block_id.casefold())
    section = placement.functional_section.strip()
    if section:
        return ("functional_section", section.casefold())
    return None


def _functional_groups(
    placements: list[ComponentPlacement],
) -> dict[tuple[str, str], list[ComponentPlacement]]:
    groups: dict[tuple[str, str], list[ComponentPlacement]] = {}
    for placement in placements:
        if placement.parent_ref:
            continue
        key = _functional_group_key(placement)
        if key is not None:
            groups.setdefault(key, []).append(placement)
    return groups


def _functional_group_metrics(
    placements: list[ComponentPlacement],
) -> list[dict[str, Any]]:
    metrics = []
    for (kind, key), members in sorted(_functional_groups(placements).items()):
        if len(members) < 2:
            continue
        distances = [math.hypot(a.x - b.x, a.y - b.y) for a, b in combinations(members, 2)]
        metrics.append(
            {
                "grouping": kind,
                "id": key,
                "refs": sorted(member.ref for member in members),
                "member_count": len(members),
                "mean_pairwise_distance_mm": round(sum(distances) / len(distances), 2),
                "max_pairwise_distance_mm": round(max(distances, default=0.0), 2),
            }
        )
    return metrics


def _cost_functional_grouping(placements: list[ComponentPlacement]) -> float:
    """Encourage functional blocks to stay compact with a bounded influence.

    Pair distances are capped at 20 mm so an isolated block cannot dominate
    electrical, thermal, or hard mechanical objectives.
    """
    total = 0.0
    for members in _functional_groups(placements).values():
        if len(members) < 2:
            continue
        pair_cost = sum(min(math.hypot(a.x - b.x, a.y - b.y), 20.0) ** 2 for a, b in combinations(members, 2))
        total += pair_cost / (len(members) - 1) * 0.2
    return total


def _support_peer_groups(
    placements: list[ComponentPlacement],
) -> list[list[ComponentPlacement]]:
    """Infer local support families from owner pins and signal topology."""
    candidates: dict[tuple[str, str], list[ComponentPlacement]] = {}
    placements_by_ref = {placement.ref: placement for placement in placements}
    for placement in placements:
        if not placement.parent_ref:
            continue
        owner_pin = placement.parent_pin.strip()
        parent = placements_by_ref.get(placement.parent_ref)
        parent_pin_nets = parent.pin_nets or {} if parent is not None else {}
        owner_net = next(
            (net for number, net in parent_pin_nets.items() if str(number).strip().casefold() == owner_pin.casefold()),
            None,
        )
        support_nets = set((placement.net_pad_offsets or {}).keys())
        support_nets.update((placement.pin_nets or {}).values())
        if owner_pin and owner_net and owner_net in support_nets:
            candidates.setdefault((placement.parent_ref, f"owner_pin:{owner_pin.casefold()}"), []).append(placement)
        net_families = set()
        for net in placement.net_pad_offsets or {}:
            # Ground and shared supply rails do not identify a local functional
            # relationship: unrelated pullups and remote decouplers often share them.
            if _net_weight(net) <= 0.5 or _is_voltage_rail(net):
                continue
            net_families.add(re.sub(r"\d+", "", net).casefold())
        net_families = sorted(net_families)
        for net_family in net_families:
            candidates.setdefault((placement.parent_ref, net_family), []).append(placement)

    groups = []
    seen_groups: set[tuple[str, ...]] = set()
    for (_parent_ref, _family), members in candidates.items():
        unique_members = list({member.ref: member for member in members}.values())
        if len(unique_members) < 2:
            continue
        group_refs = tuple(sorted(member.ref for member in unique_members))
        if group_refs not in seen_groups:
            seen_groups.add(group_refs)
            groups.append(unique_members)
    return groups


def _same_owner_pin_supports(members: list[ComponentPlacement]) -> bool:
    if len(members) < 2:
        return False
    first = members[0]
    return bool(
        first.parent_ref
        and first.parent_pin.strip()
        and all(
            member.parent_ref == first.parent_ref
            and member.parent_pin.strip().casefold() == first.parent_pin.strip().casefold()
            for member in members
        )
    )


def _cost_support_peer_alignment(placements: list[ComponentPlacement]) -> float:
    """Keep topology-matched support peers locally aligned with bounded weight."""
    total = 0.0
    for members in _support_peer_groups(placements):
        span_x = max(member.x for member in members) - min(member.x for member in members)
        span_y = max(member.y for member in members) - min(member.y for member in members)
        same_owner_pin = _same_owner_pin_supports(members) and all(
            member.placement_role.strip().casefold() in _POWER_LOOP_ROLES for member in members
        )
        align_y = True if same_owner_pin else span_x >= span_y
        pair_cost = 0.0
        for a, b in combinations(members, 2):
            dx, dy = abs(a.x - b.x), abs(a.y - b.y)
            distance = math.hypot(dx, dy)
            lateral = dy if align_y else dx
            lateral_weight = 4.0 if same_owner_pin else 0.5
            pair_cost += min(distance, 10.0) ** 2 * 0.05 + min(lateral, 10.0) ** 2 * lateral_weight
        total += pair_cost / (len(members) - 1)
    return total


_LABEL_PROXY_STEP_MM = 0.5
_LABEL_PROXY_RADIUS_MM = 3.0
_LABEL_PROXY_COURTYARD_MARGIN_MM = 0.2
_LABEL_PROXY_BOARD_MARGIN_MM = 0.4
_LABEL_PROXY_TARGET_SLOTS = 2
_LABEL_PROXY_MISSING_SLOT_COST = 250.0
_LABEL_SPACE_GRID_MM = 4.0
_LABEL_SPACE_GRID_MAX_CELLS = 4096


def _point_box_distance_sq(point: tuple[float, float], box: tuple[float, float, float, float]) -> float:
    dx = max(box[0] - point[0], 0.0, point[0] - box[2])
    dy = max(box[1] - point[1], 0.0, point[1] - box[3])
    return dx * dx + dy * dy


def _placement_courtyard_box(
    placement: ComponentPlacement, margin_mm: float = _LABEL_PROXY_COURTYARD_MARGIN_MM
) -> tuple[float, float, float, float]:
    width, height = _effective_dimensions(placement)
    return (
        placement.x - width / 2 - margin_mm,
        placement.y - height / 2 - margin_mm,
        placement.x + width / 2 + margin_mm,
        placement.y + height / 2 + margin_mm,
    )


def _proxy_label_centers(
    placement: ComponentPlacement,
) -> list[tuple[float, float]]:
    """Sample face/corner label slots over the native worker's 0–3 mm range."""
    size = placement.reference_size_mm
    if not size or len(size) != 2:
        return []
    text_width, text_height = (float(size[0]), float(size[1]))
    if not all(math.isfinite(value) and value > 0 for value in (text_width, text_height)):
        return []
    courtyard = _placement_courtyard_box(placement)
    return list(_proxy_label_centers_for_geometry(courtyard, text_width, text_height))


@lru_cache(maxsize=4096)
def _proxy_label_centers_for_geometry(
    courtyard: tuple[float, float, float, float], text_width: float, text_height: float,
) -> tuple[tuple[float, float], ...]:
    """Cache pure label candidates for identical courtyard and text geometry."""
    left = courtyard[0] - text_width / 2
    right = courtyard[2] + text_width / 2
    top = courtyard[1] - text_height / 2
    bottom = courtyard[3] + text_height / 2
    center_x = (courtyard[0] + courtyard[2]) / 2
    center_y = (courtyard[1] + courtyard[3]) / 2
    centers: set[tuple[float, float]] = set()
    rings = int(round(_LABEL_PROXY_RADIUS_MM / _LABEL_PROXY_STEP_MM))
    for ring in range(rings + 1):
        offset = ring * _LABEL_PROXY_STEP_MM
        left_x, right_x = left - offset, right + offset
        top_y, bottom_y = top - offset, bottom + offset
        centers.update(
            {
                (left_x, top_y),
                (center_x, top_y),
                (right_x, top_y),
                (left_x, center_y),
                (right_x, center_y),
                (left_x, bottom_y),
                (center_x, bottom_y),
                (right_x, bottom_y),
            }
        )
    return tuple(sorted(
        centers,
        key=lambda point: (
            _point_box_distance_sq(point, courtyard),
            point[1],
            point[0],
        ),
    ))


@lru_cache(maxsize=8192)
def _cached_reference_label_slots(
    own_box: tuple[float, float, float, float],
    text_width: float,
    text_height: float,
    board_width: float,
    board_height: float,
    obstacle_boxes: tuple[tuple[float, float, float, float], ...],
    peer_boxes: tuple[tuple[float, float, float, float], ...],
) -> int:
    """Count slots in an exact, local geometry context shared across score calls."""
    centers = _proxy_label_centers_for_geometry(own_box, text_width, text_height)
    feasible: set[tuple[float, float]] = set()
    for center in centers:
        label_box = (
            center[0] - text_width / 2,
            center[1] - text_height / 2,
            center[0] + text_width / 2,
            center[1] + text_height / 2,
        )
        if (
            label_box[0] < _LABEL_PROXY_BOARD_MARGIN_MM
            or label_box[1] < _LABEL_PROXY_BOARD_MARGIN_MM
            or label_box[2] > board_width - _LABEL_PROXY_BOARD_MARGIN_MM
            or label_box[3] > board_height - _LABEL_PROXY_BOARD_MARGIN_MM
        ):
            continue
        if any(_overlap_boxes(label_box, box) for box in obstacle_boxes):
            continue
        own_distance = _point_box_distance_sq(center, own_box)
        if any(_point_box_distance_sq(center, box) < own_distance for box in peer_boxes):
            continue
        feasible.add(center)
        if len(feasible) >= _LABEL_PROXY_TARGET_SLOTS:
            break
    return len(feasible)


def _reference_label_space_metrics(
    placements: list[ComponentPlacement], config: PlacementConfig
) -> list[dict[str, Any]]:
    """Estimate nearby associated text slots; native silkscreen validation remains authoritative."""
    with_size = [placement for placement in placements if placement.reference_size_mm]
    if not with_size:
        return []
    courtyards = {placement.ref: _placement_courtyard_box(placement) for placement in placements}
    layer_indexes: dict[str, _BoxGridIndex] = {}
    class_indexes: dict[tuple[str, str], _BoxGridIndex] = {}
    layer_indices: dict[str, list[int]] = {}
    class_indices: dict[tuple[str, str], list[int]] = {}
    placement_indices = {id(placement): index for index, placement in enumerate(placements)}
    for index, placement in enumerate(placements):
        layer = placement.layer.casefold()
        prefix = _reference_class_prefix(placement.ref)
        layer_indices.setdefault(layer, []).append(index)
        class_indices.setdefault((prefix, layer), []).append(index)
    for layer, indices in layer_indices.items():
        layer_indexes[layer] = _BoxGridIndex({index: courtyards[placements[index].ref] for index in indices})
    for key, indices in class_indices.items():
        class_indexes[key] = _BoxGridIndex({index: courtyards[placements[index].ref] for index in indices})

    metrics: list[dict[str, Any]] = []
    for placement in with_size:
        size = placement.reference_size_mm
        if not size or len(size) != 2:
            continue
        text_width, text_height = float(size[0]), float(size[1])
        own_box = courtyards[placement.ref]
        layer = placement.layer.casefold()
        class_key = (_reference_class_prefix(placement.ref), layer)
        obstacle_index = layer_indexes[layer]
        peer_index = class_indexes[class_key]
        placement_index = placement_indices[id(placement)]
        # Every possible label box lies within this courtyard expansion. This
        # query deliberately excludes unchanged far obstacles from the cache key.
        obstacle_query = (
            own_box[0] - text_width - _LABEL_PROXY_RADIUS_MM,
            own_box[1] - text_height - _LABEL_PROXY_RADIUS_MM,
            own_box[2] + text_width + _LABEL_PROXY_RADIUS_MM,
            own_box[3] + text_height + _LABEL_PROXY_RADIUS_MM,
        )
        obstacle_boxes = tuple(
            sorted(
                courtyards[placements[index].ref]
                for index in obstacle_index.query(obstacle_query)
                if index != placement_index
            )
        )
        # Candidate centers are at most half a text size plus the proxy radius
        # from the own box; a closer peer must intersect this expanded square.
        max_distance = math.hypot(
            text_width / 2 + _LABEL_PROXY_RADIUS_MM,
            text_height / 2 + _LABEL_PROXY_RADIUS_MM,
        )
        peer_expansion_x = text_width / 2 + _LABEL_PROXY_RADIUS_MM + max_distance
        peer_expansion_y = text_height / 2 + _LABEL_PROXY_RADIUS_MM + max_distance
        peer_query = (
            own_box[0] - peer_expansion_x,
            own_box[1] - peer_expansion_y,
            own_box[2] + peer_expansion_x,
            own_box[3] + peer_expansion_y,
        )
        peer_boxes = tuple(
            sorted(
                courtyards[placements[index].ref]
                for index in peer_index.query(peer_query)
                if index != placement_index
            )
        )
        slot_count = _cached_reference_label_slots(
            own_box,
            text_width,
            text_height,
            config.board_width_mm,
            config.board_height_mm,
            obstacle_boxes,
            peer_boxes,
        )
        metrics.append(
            {
                "ref": placement.ref,
                "nearby_associated_slots": slot_count,
                "target_slots": _LABEL_PROXY_TARGET_SLOTS,
                "model": "sampled_face_corner_proxy",
            }
        )
    return metrics


class _BoxGridIndex:
    """Deterministic conservative index for exact axis-aligned box queries."""

    def __init__(self, boxes: dict[int, tuple[float, float, float, float]]) -> None:
        self._boxes = boxes
        self._cells: dict[tuple[int, int], set[int]] = {}
        self._overflow: set[int] = set()
        for index, box in boxes.items():
            if self._cell_count(box) > _LABEL_SPACE_GRID_MAX_CELLS:
                self._overflow.add(index)
                continue
            for cell in self._covered_cells(box):
                self._cells.setdefault(cell, set()).add(index)

    @staticmethod
    def _cell_bounds(box: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
        left, top, right, bottom = box
        return (
            math.floor(left / _LABEL_SPACE_GRID_MM),
            math.floor(top / _LABEL_SPACE_GRID_MM),
            math.floor(right / _LABEL_SPACE_GRID_MM),
            math.floor(bottom / _LABEL_SPACE_GRID_MM),
        )

    @classmethod
    def _cell_count(cls, box: tuple[float, float, float, float]) -> int:
        first_x, first_y, last_x, last_y = cls._cell_bounds(box)
        return (last_x - first_x + 1) * (last_y - first_y + 1)

    @staticmethod
    def _covered_cells(box: tuple[float, float, float, float]):
        first_x, first_y, last_x, last_y = _BoxGridIndex._cell_bounds(box)
        for x_cell in range(first_x, last_x + 1):
            for y_cell in range(first_y, last_y + 1):
                yield x_cell, y_cell

    def query(self, box: tuple[float, float, float, float]) -> list[int]:
        if self._cell_count(box) > _LABEL_SPACE_GRID_MAX_CELLS:
            return sorted(self._boxes)
        candidates: set[int] = set()
        candidates.update(self._overflow)
        for cell in self._covered_cells(box):
            candidates.update(self._cells.get(cell, ()))
        return sorted(candidates)


def _reference_class_prefix(ref: str) -> str:
    for index, char in enumerate(ref):
        if char.isdigit():
            return ref[:index].casefold() or ref.casefold()
    return ref.casefold()


def _overlap_boxes(first: tuple[float, float, float, float], second: tuple[float, float, float, float]) -> bool:
    return first[0] < second[2] and first[2] > second[0] and first[1] < second[3] and first[3] > second[1]


def _cost_reference_label_space(placements: list[ComponentPlacement], config: PlacementConfig) -> float:
    """Bounded preference for preserving a few nearby, associated label slots."""
    return sum(
        min(
            max(0, _LABEL_PROXY_TARGET_SLOTS - metric["nearby_associated_slots"]) * _LABEL_PROXY_MISSING_SLOT_COST,
            _LABEL_PROXY_TARGET_SLOTS * _LABEL_PROXY_MISSING_SLOT_COST,
        )
        for metric in _reference_label_space_metrics(placements, config)
    )


def _distance_to_edge(placement: ComponentPlacement, edge: str, config: PlacementConfig) -> float:
    width, height = _effective_dimensions(placement)
    if edge == "left":
        return placement.x - width / 2 - config.edge_clearance_mm
    if edge == "right":
        return config.board_width_mm - config.edge_clearance_mm - (placement.x + width / 2)
    if edge == "top":
        return placement.y - height / 2 - config.edge_clearance_mm
    return config.board_height_mm - config.edge_clearance_mm - (placement.y + height / 2)


def _cost_supplied_constraints(
    placements: list[ComponentPlacement],
    config: PlacementConfig,
    constraint_plan: _ConstraintPlan | None,
) -> float:
    if not constraint_plan:
        return 0.0
    by_ref = {placement.ref: placement for placement in placements}
    total = _cost_keepouts(placements, constraint_plan)
    for ref, edge_rule in constraint_plan.edges.items():
        placement = by_ref.get(ref)
        if placement is None:
            continue
        distance = max(0.0, _distance_to_edge(placement, edge_rule["edge"], config))
        total += distance * distance * 2_000.0
    for affinity in constraint_plan.affinities:
        target = by_ref.get(affinity["target"])
        neighbor = by_ref.get(affinity["near"])
        if target is None or neighbor is None:
            continue
        distance = math.hypot(target.x - neighbor.x, target.y - neighbor.y)
        maximum = float(affinity["max_distance_mm"])
        if distance > maximum:
            total += (distance - maximum) ** 2 * 5_000.0
    if constraint_plan.regions:
        total += _cost_regions(placements, by_ref, config, constraint_plan)
    return total


def _cost_regions(
    placements: list[ComponentPlacement],
    by_ref: dict[str, ComponentPlacement],
    config: PlacementConfig,
    constraint_plan: _ConstraintPlan,
) -> float:
    """Distance outside the authored region (the edge-rule shape), and the region-edge pull of field connectors."""
    total = 0.0
    for placement in placements:
        excess = _region_excess(placement)
        if excess > 0:
            total += (excess * excess + excess) * 2_000.0
    for ref, edges in constraint_plan.region_edges.items():
        placement = by_ref.get(ref)
        if placement is None:
            continue
        distance = min(max(0.0, _distance_to_edge(placement, edge, config)) for edge in edges)
        total += distance * distance * 2_000.0
    return total


def _total_cost(
    placements: list[ComponentPlacement],
    config: PlacementConfig,
    connectivity_pairs: dict[tuple[str, str], float] | None = None,
    constraint_plan: _ConstraintPlan | None = None,
) -> float:
    """Compute total placement cost based on strategy."""
    cost = _cost_overlap(placements, config.min_component_gap_mm)
    cost += _cost_boundary(placements, config)
    cost += _cost_parent_affinity(placements)
    cost += _cost_support_body_clearance(placements, config)
    cost += _cost_edge_affinity(placements, config)
    cost += _cost_functional_grouping(placements)
    cost += _cost_support_peer_alignment(placements)
    cost += _cost_reference_label_space(placements, config)
    cost += _cost_supplied_constraints(placements, config, constraint_plan)

    if config.strategy in ("thermal", "balanced"):
        cost += _cost_thermal(placements)
    if config.strategy in ("si", "balanced"):
        cost += _cost_connectivity(placements, connectivity_pairs or {})
        cost += _cost_noise_separation(placements)
    if config.strategy in ("cost", "balanced"):
        cost += _cost_zone(placements, config, connectivity_pairs)
        cost += _cost_compactness(placements, config)

    return cost


def _perturb(
    placements: list[ComponentPlacement],
    config: PlacementConfig,
    rng: random.Random,
    move_scale: float = 1.0,
) -> list[ComponentPlacement]:
    """Create a neighbor solution by moving one component."""
    new = [ComponentPlacement(**p.__dict__) for p in placements]
    movable = [index for index, placement in enumerate(new) if not placement.constraint_locked]
    if not movable:
        return new
    idx = rng.choice(movable)
    p = new[idx]

    move_type = rng.random()
    if move_type < 0.22:
        # Translate an electrical block as a unit. Moving only an owner first
        # creates a large parent-affinity barrier, which previously trapped
        # complete power/sensor islands in their initial corner zones.
        root_ref = p.parent_ref or p.ref
        root = next((placement for placement in new if placement.ref == root_ref), None)
        group = (
            []
            if root is not None and root.constraint_locked
            else [
                placement
                for placement in new
                if (placement.ref == root_ref or placement.parent_ref == root_ref) and not placement.constraint_locked
            ]
        )
        if group:
            dx = rng.gauss(0, 8.0 * move_scale)
            dy = rng.gauss(0, 8.0 * move_scale)
            margin = config.edge_clearance_mm
            minimum_dx = max(margin + _effective_dimensions(item)[0] / 2 - item.x for item in group)
            maximum_dx = min(
                config.board_width_mm - margin - _effective_dimensions(item)[0] / 2 - item.x for item in group
            )
            minimum_dy = max(margin + _effective_dimensions(item)[1] / 2 - item.y for item in group)
            maximum_dy = min(
                config.board_height_mm - margin - _effective_dimensions(item)[1] / 2 - item.y for item in group
            )
            confined = [item for item in group if item.region_bounds is not None]
            if confined:
                # A block move keeps every confined member inside its region.
                boxes = [(item, _region_box(item, config), _effective_dimensions(item)) for item in confined]
                minimum_dx = max(minimum_dx, *(box[0] + size[0] / 2 - item.x for item, box, size in boxes))
                maximum_dx = min(maximum_dx, *(box[2] - size[0] / 2 - item.x for item, box, size in boxes))
                minimum_dy = max(minimum_dy, *(box[1] + size[1] / 2 - item.y for item, box, size in boxes))
                maximum_dy = min(maximum_dy, *(box[3] - size[1] / 2 - item.y for item, box, size in boxes))
                if minimum_dx > maximum_dx:
                    minimum_dx = maximum_dx = 0.0
                if minimum_dy > maximum_dy:
                    minimum_dy = maximum_dy = 0.0
            dx = max(minimum_dx, min(dx, maximum_dx))
            dy = max(minimum_dy, min(dy, maximum_dy))
            for item in group:
                item.x += dx
                item.y += dy
            return new
    if move_type < 0.55:
        # Small move
        p.x += rng.gauss(0, 2.0 * move_scale)
        p.y += rng.gauss(0, 2.0 * move_scale)
    elif move_type < 0.75:
        # Occasional broad moves let sparse zone seeds converge on a compact
        # layout instead of remaining isolated across a large default canvas.
        p.x += rng.gauss(0, 8.0)
        p.y += rng.gauss(0, 8.0)
    elif move_type < 0.9 and len(movable) > 1:
        # Swap two components
        # Parts swap only within one region (every part has region "" without regions).
        compatible = [
            index for index in movable
            if bool(new[index].parent_ref) == bool(p.parent_ref) and new[index].region_id == p.region_id
        ]
        other = rng.choice(compatible)
        if other != idx:
            new[idx].x, new[other].x = new[other].x, new[idx].x
            new[idx].y, new[other].y = new[other].y, new[idx].y
            _clamp_into_region(new[other], config)
    else:
        # Rotate
        if not p.rotation_locked:
            p.rotation = rng.choice([0, 90, 180, 270])

    # Clamp to board using the rotated footprint extent.
    margin = config.edge_clearance_mm
    width, height = _effective_dimensions(p)
    p.x = max(margin + width / 2, min(p.x, config.board_width_mm - margin - width / 2))
    p.y = max(margin + height / 2, min(p.y, config.board_height_mm - margin - height / 2))
    _clamp_into_region(p, config)

    return new


def _inside_board(
    placement: ComponentPlacement,
    config: PlacementConfig,
    constraint_plan: _ConstraintPlan | None = None,
) -> bool:
    width, height = _effective_dimensions(placement)
    # The edge clearance keeps movable parts off the board edge. A part fixed by the author
    # (an edge connector whose face must be flush with the edge) only has to lie on the
    # board; KiCad's copper-to-edge rule still checks its pads.
    margin = 0.0 if placement.constraint_locked else config.edge_clearance_mm
    inside = (
        placement.x - width / 2 >= margin
        and placement.x + width / 2 <= config.board_width_mm - margin
        and placement.y - height / 2 >= margin
        and placement.y + height / 2 <= config.board_height_mm - margin
    )
    return inside and not any(
        _intersects_keepout(placement, keepout) for keepout in (constraint_plan.keepouts if constraint_plan else [])
    )


def _legalize_overlaps(
    state: list[ComponentPlacement],
    config: PlacementConfig,
    constraint_plan: _ConstraintPlan | None = None,
) -> tuple[list[ComponentPlacement], int]:
    """Deterministically move colliding parts to the nearest free location.

    Parts are taken owners first, in reference order. Inside placement regions the
    free space is bounded, and in reference order the many small parts without an
    owner (C..., R...) can claim a region before its ICs (U...) and leave no hole
    large enough for them. When that leaves parts unplaced, the pass is repeated with
    the largest parts first (connectors pulled to their region edge before them), and
    the result with fewer unplaced parts is kept. Every placement that legalized in
    reference order is therefore unchanged, and region-free designs never repeat.
    """
    legalized, moved, unresolved = _legalize_overlaps_ordered(state, config, constraint_plan)
    if unresolved and constraint_plan is not None and constraint_plan.regions:
        retry, retry_moved, retry_unresolved = _legalize_overlaps_ordered(
            state, config, constraint_plan, size_first=True)
        if retry_unresolved < unresolved:
            return retry, retry_moved
    return legalized, moved


def _legalize_overlaps_ordered(
    state: list[ComponentPlacement],
    config: PlacementConfig,
    constraint_plan: _ConstraintPlan | None = None,
    *,
    size_first: bool = False,
) -> tuple[list[ComponentPlacement], int, int]:
    """One legalization pass; returns the placements, moved count and unplaced count.

    Simulated annealing is a proposal engine, not a packing guarantee.  This
    final legalization pass processes owners before their support parts and
    searches an expanding 0.5 mm grid, preventing a visually plausible result
    from still containing physically overlapping courtyards.
    """
    legalized: list[ComponentPlacement] = []
    moved = 0
    step = max(0.5, min(config.min_component_gap_mm, 1.0))
    max_ring = int(math.ceil(max(config.board_width_mm, config.board_height_mm) / step))

    edge_preferred = set(constraint_plan.region_edges) if size_first and constraint_plan else set()
    unresolved = 0

    def _footprint_area(placement: ComponentPlacement) -> float:
        width, height = _effective_dimensions(placement)
        return width * height

    ordered = [
        placement
        for _index, placement in sorted(
            enumerate(state),
            key=lambda item: (
                not item[1].constraint_locked,
                bool(item[1].parent_ref),
                item[1].ref not in edge_preferred if size_first else False,
                -_footprint_area(item[1]) if size_first else 0.0,
                item[0],
            ),
        )
    ]

    class _SpatialIndex:
        """Conservative board-cell index for exact legalization checks."""

        cell_mm = 4.0

        def __init__(self) -> None:
            self.cells: dict[tuple[int, int], set[int]] = {}

        @classmethod
        def _covered_cells(cls, placement: ComponentPlacement, margin: float = 0.0):
            width, height = _effective_dimensions(placement)
            left = math.floor((placement.x - width / 2 - margin) / cls.cell_mm)
            right = math.floor((placement.x + width / 2 + margin) / cls.cell_mm)
            top = math.floor((placement.y - height / 2 - margin) / cls.cell_mm)
            bottom = math.floor((placement.y + height / 2 + margin) / cls.cell_mm)
            for x_cell in range(left, right + 1):
                for y_cell in range(top, bottom + 1):
                    yield x_cell, y_cell

        def add(self, index: int, placement: ComponentPlacement) -> None:
            for cell in self._covered_cells(placement):
                self.cells.setdefault(cell, set()).add(index)

        def query(self, placement: ComponentPlacement, margin: float) -> list[int]:
            candidates: set[int] = set()
            for cell in self._covered_cells(placement, margin):
                candidates.update(self.cells.get(cell, ()))
            return sorted(candidates)

    spatial = _SpatialIndex()
    interaction_margin = max(
        config.min_component_gap_mm,
        config.support_body_clearance_mm,
    )
    for original in ordered:
        placement = ComponentPlacement(**original.__dict__)
        # Follow an owner displaced by legalization instead of leaving its
        # passives stranded around the owner's old coordinates.
        parent = next((p for p in legalized if p.ref == placement.parent_ref), None)
        old_parent = next((p for p in state if p.ref == placement.parent_ref), None)
        if parent is not None and old_parent is not None and not placement.constraint_locked:
            placement.x += parent.x - old_parent.x
            placement.y += parent.y - old_parent.y
        part_max_ring = max_ring
        if placement.region_bounds is not None and not placement.constraint_locked:
            # Search from inside the region, and only as far as the region reaches.
            _clamp_into_region(placement, config)
            box = _region_box(placement, config)
            part_max_ring = int(math.ceil(max(box[2] - box[0], box[3] - box[1], step) / step)) + 1
        desired_x, desired_y = placement.x, placement.y

        def is_free() -> bool:
            if placement.region_bounds is not None and _region_excess(placement) > 1e-9:
                return False
            if not _inside_board(placement, config, constraint_plan):
                return False
            edge = (constraint_plan.edges if constraint_plan else {}).get(placement.ref)
            if edge and _distance_to_edge(placement, edge["edge"], config) > edge["max_distance_mm"] + 0.001:
                return False
            if (
                edge
                and "rotation" in edge
                and abs((placement.rotation - edge["rotation"] + 180.0) % 360.0 - 180.0) > 0.001
            ):
                return False
            for other_index in spatial.query(placement, interaction_margin):
                other = legalized[other_index]
                if _overlap_area(placement, other, config.min_component_gap_mm) > 0:
                    return False
                if (
                    _is_parent_support_pair(placement, other)
                    and _support_body_clearance_applies(placement, other)
                    and _rectangle_clearance(placement, other) < config.support_body_clearance_mm
                ):
                    return False
            return True

        # Machine-fixed positions are preserved exactly. Any impossible or
        # colliding fixed constraint is surfaced in the result violations.
        if placement.constraint_locked:
            spatial.add(len(legalized), placement)
            legalized.append(placement)
            continue
        if not is_free():
            found = False
            seen: set[tuple[float, float]] = set()
            for ring in range(1, part_max_ring + 1):
                offsets: list[tuple[int, int]] = []
                for delta in range(-ring, ring + 1):
                    offsets.extend(((delta, -ring), (delta, ring), (-ring, delta), (ring, delta)))
                offsets = sorted(
                    set(offsets),
                    key=lambda value: (value[0] ** 2 + value[1] ** 2, value[1], value[0]),
                )
                for dx, dy in offsets:
                    candidate = (round(desired_x + dx * step, 3), round(desired_y + dy * step, 3))
                    if candidate in seen:
                        continue
                    seen.add(candidate)
                    placement.x, placement.y = candidate
                    if is_free():
                        found = True
                        break
                if found:
                    break
            if found:
                moved += 1
            else:
                placement.x, placement.y = desired_x, desired_y
                unresolved += 1
        spatial.add(len(legalized), placement)
        legalized.append(placement)

    return legalized, moved, unresolved


def _constraint_evaluation(
    state: list[ComponentPlacement],
    config: PlacementConfig,
    plan: _ConstraintPlan,
) -> dict[str, Any]:
    by_ref = {placement.ref: placement for placement in state}
    violations: list[dict[str, Any]] = []
    for ref, fixed in sorted(plan.fixed.items()):
        placement = by_ref.get(ref)
        if placement is None:
            continue
        if not _inside_board(placement, config):
            violations.append(
                {"kind": "fixed_position", "target": ref, "reason": "Fixed footprint is outside the board."}
            )
        if any(_intersects_keepout(placement, keepout) for keepout in plan.keepouts):
            violations.append(
                {"kind": "fixed_position", "target": ref, "reason": "Fixed footprint intersects a keepout."}
            )
        if abs(placement.x - float(fixed["x_mm"])) > 0.001 or abs(placement.y - float(fixed["y_mm"])) > 0.001:
            violations.append(
                {"kind": "fixed_position", "target": ref, "reason": "Fixed coordinate was not preserved."}
            )

    for ref, edge_rule in sorted(plan.edges.items()):
        placement = by_ref.get(ref)
        if placement is None:
            continue
        distance = max(0.0, _distance_to_edge(placement, edge_rule["edge"], config))
        if distance > float(edge_rule["max_distance_mm"]) + 0.001:
            violations.append(
                {
                    "kind": "edge",
                    "target": ref,
                    "reason": f"Footprint is {distance:.2f} mm from the requested {edge_rule['edge']} edge.",
                }
            )
        if "rotation" in edge_rule:
            rotation_delta = abs((placement.rotation - float(edge_rule["rotation"]) + 180.0) % 360.0 - 180.0)
            if rotation_delta > 0.001:
                violations.append(
                    {
                        "kind": "edge_orientation",
                        "target": ref,
                        "reason": (
                            f"Footprint rotation is {placement.rotation:.2f}°; "
                            f"the requested edge orientation is {float(edge_rule['rotation']):.2f}°."
                        ),
                    }
                )

    for affinity in plan.affinities:
        target = by_ref.get(affinity["target"])
        neighbor = by_ref.get(affinity["near"])
        if target is None or neighbor is None:
            continue
        distance = math.hypot(target.x - neighbor.x, target.y - neighbor.y)
        maximum = float(affinity["max_distance_mm"])
        if distance > maximum + 0.001:
            violations.append(
                {
                    "kind": "affinity",
                    "target": affinity["target"],
                    "reason": (f"Center is {distance:.2f} mm from {affinity['near']} " f"(maximum {maximum:.2f} mm)."),
                }
            )

    for placement in state:
        for keepout in plan.keepouts:
            if _intersects_keepout(placement, keepout):
                violations.append(
                    {
                        "kind": "keepout",
                        "target": placement.ref,
                        "reason": f"Footprint intersects keepout {keepout['id']}.",
                    }
                )

    if plan.regions:
        for placement in state:
            excess = _region_excess(placement)
            if excess > 0.001:
                violations.append(
                    {
                        "kind": "placement_region",
                        "target": placement.ref,
                        "reason": (
                            f"Courtyard extends {excess:.2f} mm outside placement region {placement.region_id}."
                        ),
                    }
                )

    return {
        "supplied_count": plan.supplied_count,
        "board_dimension_source": plan.board_dimension_source,
        "effective_board": {
            "width_mm": config.board_width_mm,
            "height_mm": config.board_height_mm,
            "edge_clearance_mm": config.edge_clearance_mm,
            "min_component_gap_mm": config.min_component_gap_mm,
            "dimensions_verified": plan.board_dimension_source in {"config", "constraints"},
        },
        "applied_count": len(plan.applied),
        "applied": plan.applied,
        "deferred": plan.deferred,
        "unsupported": plan.unsupported,
        "warnings": plan.warnings,
        "keepouts": plan.keepouts,
        "violations": violations,
        "all_placement_constraints_applied": not plan.unsupported,
        "all_applied_constraints_satisfied": not violations,
    }


def _validate_config(config: PlacementConfig) -> None:
    """Reject invalid search budgets and geometry before any optimization."""
    for name in ("board_width_mm", "board_height_mm", "initial_temp"):
        raw = getattr(config, name)
        value = _finite_number(raw) if isinstance(raw, (int, float)) else None
        if value is None or value <= 0:
            raise ValueError(f"{name} must be a finite positive number")
    for name in ("edge_clearance_mm", "min_component_gap_mm", "support_body_clearance_mm"):
        raw = getattr(config, name)
        value = _finite_number(raw) if isinstance(raw, (int, float)) else None
        if value is None or value < 0:
            raise ValueError(f"{name} must be a finite nonnegative number")
    for name, minimum, maximum in (("iterations", 0, 1_000_000), ("restarts", 1, 32), ("refinement_passes", 0, 20)):
        value = getattr(config, name)
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be an integer from {minimum} through {maximum}")
    rate = _finite_number(config.cooling_rate) if isinstance(config.cooling_rate, (int, float)) else None
    if rate is None or not 0 < rate <= 1:
        raise ValueError("cooling_rate must be greater than zero and at most one")
    if config.strategy not in {"simple", "balanced", "thermal", "si", "cost"}:
        raise ValueError("Unknown placement strategy")
    if config.seed is not None and (isinstance(config.seed, bool) or not isinstance(config.seed, int)):
        raise ValueError("seed must be an integer or None")


def _quantize_state(state: list[ComponentPlacement]) -> list[ComponentPlacement]:
    # Score precisely the coordinates that will be published. Fixed positions
    # retain supplied precision, and edge-normal coordinates remain exact.
    quantized = [
        replace(p, x=round(p.x, 2), y=round(p.y, 2))
        if not p.constraint_locked and not p.edge_constrained
        else replace(p)
        for p in state
    ]
    for p in quantized:
        if p.region_bounds is not None and not p.constraint_locked and not p.edge_constrained:
            _quantize_into_region(p)
    return quantized


def _quantize_into_region(placement: ComponentPlacement) -> None:
    """Rounding to 0.01 mm must not push a courtyard that fitted its region across the boundary."""
    width, height = _effective_dimensions(placement)
    left, top, right, bottom = placement.region_bounds
    rounding = 0.0101  # at most one 0.01 mm step; a real violation is left for the hard-defect check
    if 0 < left - (placement.x - width / 2) <= rounding:
        placement.x = math.ceil(round((left + width / 2) * 100, 6)) / 100
    elif 0 < placement.x + width / 2 - right <= rounding:
        placement.x = math.floor(round((right - width / 2) * 100, 6)) / 100
    if 0 < top - (placement.y - height / 2) <= rounding:
        placement.y = math.ceil(round((top + height / 2) * 100, 6)) / 100
    elif 0 < placement.y + height / 2 - bottom <= rounding:
        placement.y = math.floor(round((bottom - height / 2) * 100, 6)) / 100


def _placement_rank(
    state: list[ComponentPlacement],
    config: PlacementConfig,
    pairs: dict[tuple[str, str], float],
    plan: _ConstraintPlan,
    scorer=None,
) -> tuple[int, float]:
    """Hard defects outrank every weighted placement preference."""
    return _placement_hard_defects(state, config, plan), (scorer or _total_cost)(state, config, pairs, plan)


def _placement_hard_defects(
    state: list[ComponentPlacement], config: PlacementConfig, plan: _ConstraintPlan,
) -> int:
    """Compute only rank's primary key before paying for soft preference costs."""
    by_ref = {p.ref: p for p in state}
    defects = sum(not _inside_board(p, config) for p in state)
    defects += len(_overlapping_pairs(state, config.min_component_gap_mm))
    for p in state:
        if p.parent_ref:
            parent = by_ref.get(p.parent_ref)
            defects += parent is None or (
                _support_body_clearance_applies(p, parent)
                and _rectangle_clearance(p, parent) + 0.001 < config.support_body_clearance_mm
            )
    defects += len(_constraint_evaluation(state, config, plan)["violations"])
    return int(defects)


def _topology_relaxed_seed(
    state: list[ComponentPlacement],
    pairs: dict[tuple[str, str], float],
    config: PlacementConfig,
    constraint_plan: _ConstraintPlan,
    *,
    passes: int = 4,
    blend: float = 0.5,
) -> tuple[list[ComponentPlacement], dict[str, int]]:
    """Relax movable primary families toward connected neighbors synchronously.

    This is only a deterministic seed candidate. The caller legalizes it and
    accepts it only when the ordinary hard-defect-first placement rank beats
    the original legalized baseline. Mechanical connector anchors, authored
    fixed/edge placements, and owner/support relative geometry are preserved.
    """
    if passes < 0 or not math.isfinite(blend) or not 0.0 <= blend <= 1.0:
        raise ValueError("topology seed passes and blend must be finite and within range")
    candidate = [replace(placement) for placement in state]
    by_ref = {placement.ref: placement for placement in candidate}
    families: dict[str, list[ComponentPlacement]] = {}
    for placement in candidate:
        if placement.parent_ref:
            families.setdefault(placement.parent_ref, []).append(placement)
        else:
            families.setdefault(placement.ref, []).append(placement)

    adjacency: dict[str, dict[str, float]] = {}
    for (left, right), weight in pairs.items():
        if left not in by_ref or right not in by_ref or not math.isfinite(weight) or weight <= 0:
            continue
        adjacency.setdefault(left, {})[right] = weight
        adjacency.setdefault(right, {})[left] = weight

    anchor_categories = {"connector", "usb", "debug", "rf"}
    authored_edges = constraint_plan.edges
    movable_roots: set[str] = set()
    for root, family in families.items():
        owner = by_ref.get(root)
        if owner is None or owner.parent_ref or owner.category in anchor_categories:
            continue
        if any(
            member.locked
            or member.constraint_locked
            or member.edge_constrained
            or member.rotation_locked
            or member.ref in authored_edges
            for member in family
        ):
            continue
        movable_roots.add(root)

    moved_roots: set[str] = set()
    for _pass in range(passes):
        positions = {ref: (placement.x, placement.y) for ref, placement in by_ref.items()}
        deltas: dict[str, tuple[float, float]] = {}
        for root in sorted(movable_roots):
            owner = by_ref[root]
            neighbors = [
                (other, weight)
                for other, weight in adjacency.get(root, {}).items()
                if other != root and other in positions
            ]
            total_weight = sum(weight for _, weight in neighbors)
            if total_weight <= 0:
                continue
            target_x = sum(positions[other][0] * weight for other, weight in neighbors) / total_weight
            target_y = sum(positions[other][1] * weight for other, weight in neighbors) / total_weight
            proposed_x = (target_x - owner.x) * blend
            proposed_y = (target_y - owner.y) * blend
            family = families[root]
            min_dx = max(
                config.edge_clearance_mm + _effective_dimensions(member)[0] / 2 - member.x
                for member in family
            )
            max_dx = min(
                config.board_width_mm - config.edge_clearance_mm - _effective_dimensions(member)[0] / 2 - member.x
                for member in family
            )
            min_dy = max(
                config.edge_clearance_mm + _effective_dimensions(member)[1] / 2 - member.y
                for member in family
            )
            max_dy = min(
                config.board_height_mm - config.edge_clearance_mm - _effective_dimensions(member)[1] / 2 - member.y
                for member in family
            )
            for member in family:
                if member.region_bounds is None:
                    continue
                box = _region_box(member, config)
                member_width, member_height = _effective_dimensions(member)
                min_dx = max(min_dx, box[0] + member_width / 2 - member.x)
                max_dx = min(max_dx, box[2] - member_width / 2 - member.x)
                min_dy = max(min_dy, box[1] + member_height / 2 - member.y)
                max_dy = min(max_dy, box[3] - member_height / 2 - member.y)
            if min_dx > max_dx or min_dy > max_dy:
                continue
            dx = max(min_dx, min(proposed_x, max_dx))
            dy = max(min_dy, min(proposed_y, max_dy))
            if dx or dy:
                deltas[root] = (dx, dy)

        if not deltas:
            break
        # Jacobi-style updates: every target in this pass used the same
        # previous state, so results do not depend on component iteration order.
        for root, (dx, dy) in deltas.items():
            for member in families[root]:
                member.x += dx
                member.y += dy
            moved_roots.add(root)

    return candidate, {"eligible_families": len(movable_roots), "moved_families": len(moved_roots)}


def _courtyard_envelope_center(
    placements: list[ComponentPlacement],
) -> tuple[float, float]:
    bounds = []
    for placement in placements:
        width, height = _effective_dimensions(placement)
        bounds.append(
            (placement.x - width / 2, placement.y - height / 2, placement.x + width / 2, placement.y + height / 2)
        )
    return (
        (min(item[0] for item in bounds) + max(item[2] for item in bounds)) / 2,
        (min(item[1] for item in bounds) + max(item[3] for item in bounds)) / 2,
    )


def _family_alignment_candidates(
    state: list[ComponentPlacement],
    config: PlacementConfig,
    *,
    max_candidates: int | None = None,
) -> list[list[ComponentPlacement]]:
    """Align distinct owner families, optionally recentering the whole layout."""
    if max_candidates is not None and max_candidates <= 0:
        return []
    excluded = {"connector", "usb", "debug", "rf", "passive"}
    roots = [placement for placement in state if not placement.parent_ref and placement.category not in excluded]
    families: list[tuple[str, list[int], tuple[float, float], tuple[float, float, float, float]]] = []
    roots.sort(key=lambda placement: placement.ref)
    for root in roots:
        members = [
            index
            for index, placement in enumerate(state)
            if placement.ref == root.ref or placement.parent_ref == root.ref
        ]
        if len(members) < 2 or any(
            state[index].constraint_locked or state[index].edge_constrained for index in members
        ):
            continue
        member_placements = [state[index] for index in members]
        bounds = (
            min(member.x - _effective_dimensions(member)[0] / 2 for member in member_placements),
            min(member.y - _effective_dimensions(member)[1] / 2 for member in member_placements),
            max(member.x + _effective_dimensions(member)[0] / 2 for member in member_placements),
            max(member.y + _effective_dimensions(member)[1] / 2 for member in member_placements),
        )
        families.append((root.ref, members, _courtyard_envelope_center(member_placements), bounds))

    candidates = []
    can_recenter = not any(placement.constraint_locked or placement.edge_constrained for placement in state)
    nearest_pairs = heapq.nsmallest(
        8,
        (
            (
                math.dist(first[2], second[2]),
                first[0],
                second[0],
                first,
                second,
            )
            for first_index, first in enumerate(families)
            for second in families[first_index + 1 :]
        ),
        key=lambda pair: pair[:3],
    )
    for _distance, _first_ref, _second_ref, first, second in nearest_pairs:
        _first_ref, first_members_indices, first_center, first_bounds = first
        _second_ref, second_members_indices, second_center, second_bounds = second
        align_y = abs(first_center[0] - second_center[0]) >= abs(first_center[1] - second_center[1])
        coordinate = 1 if align_y else 0
        delta = second_center[coordinate] - first_center[coordinate]
        separation_delta = second_center[0] - first_center[0] if align_y else second_center[1] - first_center[1]
        if align_y:
            gap = second_bounds[0] - first_bounds[2] if separation_delta >= 0 else first_bounds[0] - second_bounds[2]
        else:
            gap = second_bounds[1] - first_bounds[3] if separation_delta >= 0 else first_bounds[1] - second_bounds[3]
        channel = max(
            2 * config.support_body_clearance_mm,
            4 * config.min_component_gap_mm,
        )
        spread = max(0.0, channel - gap) / 2
        for fraction in (0.5, 1.0):
            if max_candidates is not None and len(candidates) >= max_candidates:
                return candidates
            candidate = [replace(placement) for placement in state]
            shift = delta * fraction / 2
            for index in first_members_indices:
                if align_y:
                    candidate[index].y += shift
                else:
                    candidate[index].x += shift
            for index in second_members_indices:
                if align_y:
                    candidate[index].y -= shift
                else:
                    candidate[index].x -= shift
            if separation_delta >= 0:
                spread_first, spread_second = -spread * fraction, spread * fraction
            else:
                spread_first, spread_second = spread * fraction, -spread * fraction
            for index in first_members_indices:
                if align_y:
                    candidate[index].x += spread_first
                else:
                    candidate[index].y += spread_first
            for index in second_members_indices:
                if align_y:
                    candidate[index].x += spread_second
                else:
                    candidate[index].y += spread_second
            candidate = _quantize_state(candidate)
            candidates.append(candidate)

            if can_recenter:
                if max_candidates is not None and len(candidates) >= max_candidates:
                    return candidates
                center_x, center_y = _courtyard_envelope_center(candidate)
                dx = config.board_width_mm / 2 - center_x
                dy = config.board_height_mm / 2 - center_y
                recentered = [replace(placement) for placement in candidate]
                for placement in recentered:
                    placement.x += dx
                    placement.y += dy
                candidates.append(_quantize_state(recentered))
    return candidates


_POWER_SUPPORT_MAX_TARGETS = 16
_POWER_SUPPORT_MAX_RAW = 128
_POWER_SUPPORT_MAX_FULL_RANK = 3
_POWER_SUPPORT_RAYS = tuple((math.cos(math.radians(a)), math.sin(math.radians(a))) for a in range(0, 360, 45))
_POWER_SUPPORT_ROTATIONS = (0.0, 90.0, 180.0, 270.0)


def _power_support_native_maps_complete_unchecked(p: ComponentPlacement) -> bool:
    if (p.geometry_status != "board_geometry" or not p.native_footprint_id
            or p.native_board_copper_layer_inventory_complete is not True
            or p.native_known_copper_layer_inventory_complete is not True
            or p.native_surface_copper_side not in {"front", "back"}
            or p.layer.casefold() != p.native_surface_copper_side.casefold()
            or p.native_surface_copper_layer_id is None
            or p.native_surface_copper_layer_id not in (p.native_board_copper_layer_ids or [])
            or p.native_surface_copper_layer_id not in (p.native_known_copper_layer_ids or [])
            or p.native_footprint_is_smd is not True
            or not isinstance(p.native_pad_geometry, list) or not p.native_pad_geometry
            or not isinstance(p.pin_offsets, dict) or not isinstance(p.pin_nets, dict)
            or not isinstance(p.net_pad_offsets, dict)):
        return False
    rows = p.native_pad_geometry
    numbers = [str(row.get("number", "")) for row in rows if isinstance(row, dict)]
    if (len(numbers) != len(rows) or not all(numbers) or len(numbers) != len(set(numbers))
            or set(numbers) != set(p.pin_offsets) or set(numbers) != set(p.pin_nets)):
        return False
    frame_delta = None
    grouped: dict[str, list[tuple[float, float]]] = {}
    for row in rows:
        number, net, pos = str(row["number"]), row.get("net"), row.get("local_position_iu")
        if not isinstance(net, str) or not isinstance(pos, (list, tuple)) or len(pos) != 2:
            return False
        if (not isinstance(row.get("copper_layers"), (list, tuple)) or not row["copper_layers"]
                or p.native_surface_copper_layer_id not in row["copper_layers"]):
            return False
        try:
            native_xy = (float(pos[0]) / 1_000_000.0, float(pos[1]) / 1_000_000.0)
            offset = p.pin_offsets[number]
            if not isinstance(offset, (list, tuple)) or len(offset) != 2:
                return False
            mapped_xy = (float(offset[0]), float(offset[1]))
        except (KeyError, TypeError, ValueError, OverflowError):
            return False
        if (not all(math.isfinite(value) for value in (*native_xy, *mapped_xy))
                or p.pin_nets[number] != net):
            return False
        delta = (native_xy[0] - mapped_xy[0], native_xy[1] - mapped_xy[1])
        if frame_delta is None:
            frame_delta = delta
        elif max(abs(delta[0] - frame_delta[0]), abs(delta[1] - frame_delta[1])) > 1e-6:
            return False
        if net:
            grouped.setdefault(net, []).append(mapped_xy)
    declared = {str(net): list(offsets) for net, offsets in p.net_pad_offsets.items() if offsets}
    if set(declared) != set(grouped):
        return False
    for net, expected in grouped.items():
        remaining = list(declared[net])
        if len(remaining) != len(expected):
            return False
        for x, y in expected:
            match = next((i for i, point in enumerate(remaining) if len(point) == 2
                          and abs(float(point[0]) - x) <= 1e-6
                          and abs(float(point[1]) - y) <= 1e-6), None)
            if match is None:
                return False
            remaining.pop(match)
    return True


def _power_support_native_maps_complete(p: ComponentPlacement) -> bool:
    """Treat malformed native geometry as unproven instead of raising."""
    try:
        return _power_support_native_maps_complete_unchecked(p)
    except (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError):
        return False


def _power_support_state_maps_complete(state: list[ComponentPlacement]) -> bool:
    """Prove complete physical pad endpoints for global rail/return HPWL."""
    if not state:
        return False
    for placement in state:
        if (placement.geometry_status != "board_geometry" or not placement.native_footprint_id
                or placement.native_board_copper_layer_inventory_complete is not True
                or placement.native_known_copper_layer_inventory_complete is not True
                or not isinstance(placement.native_board_copper_layer_ids, list)
                or not isinstance(placement.native_known_copper_layer_ids, list)
                or not isinstance(placement.native_pad_geometry, list)
                or not isinstance(placement.pin_offsets, dict)
                or not isinstance(placement.net_pad_offsets, dict)):
            return False
        try:
            board_layers = set(placement.native_board_copper_layer_ids)
            known_layers = set(placement.native_known_copper_layer_ids)
            if (not board_layers or not known_layers or not board_layers <= known_layers
                    or any(isinstance(layer, bool) or not isinstance(layer, int)
                           for layer in board_layers | known_layers)):
                return False
            rows = placement.native_pad_geometry
            counts: dict[str, int] = {}
            grouped_native: dict[str, list[tuple[float, float]]] = {}
            for row in rows:
                if not isinstance(row, dict):
                    return False
                number = row.get("number")
                net = row.get("net")
                pos = row.get("local_position_iu")
                layers = row.get("copper_layers")
                if (not isinstance(number, str) or not isinstance(net, str)
                        or not isinstance(pos, (list, tuple)) or len(pos) != 2
                        or not isinstance(layers, (list, tuple))):
                    return False
                if (any(isinstance(layer, bool) or not isinstance(layer, int) for layer in layers)
                        or not set(layers) <= known_layers or (net and not set(layers))):
                    return False
                native_xy = (float(pos[0]) / 1_000_000.0, float(pos[1]) / 1_000_000.0)
                if not all(math.isfinite(value) for value in native_xy):
                    return False
                if not number and net:
                    return False
                counts[number] = counts.get(number, 0) + 1
                if net:
                    grouped_native.setdefault(net, []).append(native_xy)
            unique_numbers = {number for number, count in counts.items() if number and count == 1}
            if set(placement.pin_offsets) != unique_numbers:
                return False
            frame_delta = None
            for number in sorted(unique_numbers):
                offset = placement.pin_offsets[number]
                if not isinstance(offset, (list, tuple)) or len(offset) != 2:
                    return False
                mapped_xy = (float(offset[0]), float(offset[1]))
                row = next(row for row in rows if row["number"] == number)
                native_xy = tuple(float(value) / 1_000_000.0 for value in row["local_position_iu"])
                delta = (native_xy[0] - mapped_xy[0], native_xy[1] - mapped_xy[1])
                if frame_delta is None:
                    frame_delta = delta
                elif max(abs(delta[0] - frame_delta[0]), abs(delta[1] - frame_delta[1])) > 1e-6:
                    return False
            declared = placement.net_pad_offsets
            if any(not isinstance(net, str) or not isinstance(points, list) for net, points in declared.items()):
                return False
            normalized_declared = {net: points for net, points in declared.items() if points}
            if set(normalized_declared) != set(grouped_native):
                return False
            if grouped_native and frame_delta is None:
                return False
            dx, dy = frame_delta or (0.0, 0.0)
            for net, expected in grouped_native.items():
                remaining = list(normalized_declared[net])
                if len(remaining) != len(expected):
                    return False
                for x, y in expected:
                    target = (x - dx, y - dy)
                    match = next((i for i, point in enumerate(remaining)
                                  if isinstance(point, (list, tuple)) and len(point) == 2
                                  and all(math.isfinite(float(value)) for value in point)
                                  and abs(float(point[0]) - target[0]) <= 1e-6
                                  and abs(float(point[1]) - target[1]) <= 1e-6), None)
                    if match is None:
                        return False
                    remaining.pop(match)
        except (KeyError, TypeError, ValueError, OverflowError, StopIteration):
            return False
    return True


def _power_support_pair(parent: ComponentPlacement, support: ComponentPlacement) -> tuple[str, str] | None:
    if parent.net_pad_offsets is None or support.net_pad_offsets is None:
        return None
    common = {n for n in parent.net_pad_offsets.keys() & support.net_pad_offsets.keys()
              if parent.net_pad_offsets.get(n) and support.net_pad_offsets.get(n)}
    rails = sorted(n for n in common if n.upper().startswith(_POWER_NET_PREFIXES) or _is_voltage_rail(n))
    returns = sorted(n for n in common if n.upper().startswith(_GROUND_NET_PREFIXES))
    if len(rails) != 1 or len(returns) != 1:
        return None
    if len(support.net_pad_offsets[rails[0]]) != 1 or len(support.net_pad_offsets[returns[0]]) != 1:
        return None
    return rails[0], returns[0]


def _power_support_eligibility(state: list[ComponentPlacement], support: ComponentPlacement,
                               plan: _ConstraintPlan) -> tuple[ComponentPlacement, str, str] | None:
    if (support.placement_role.strip().casefold() not in _POWER_LOOP_ROLES or not support.parent_ref
            or support.locked or support.constraint_locked or support.edge_constrained
            or support.native_reference_locked is not False or support.ref in plan.fixed or support.ref in plan.edges
            or not _power_support_native_maps_complete(support)):
        return None
    parent = next((p for p in state if p.ref == support.parent_ref), None)
    if (parent is None or not _power_support_native_maps_complete(parent)
            or parent.layer.casefold() != support.layer.casefold()):
        return None
    nets = _power_support_pair(parent, support)
    return (parent, *nets) if nets else None


def _power_support_legs(parent: ComponentPlacement, support: ComponentPlacement,
                        rail: str, return_net: str) -> tuple[float, float]:
    p_rail, s_rail = _rotated_net_endpoints(parent, rail), _rotated_net_endpoints(support, rail)
    p_gnd, s_gnd = _rotated_net_endpoints(parent, return_net), _rotated_net_endpoints(support, return_net)
    if not p_rail or not s_rail or not p_gnd or not s_gnd:
        raise ValueError("native rail/return pad endpoints are incomplete")
    return (min(math.dist(a, b) for a in p_rail for b in s_rail),
            min(math.dist(a, b) for a in p_gnd for b in s_gnd))


def _power_net_hpwl(state: list[ComponentPlacement], net: str) -> float | None:
    points = [point for p in state for point in _rotated_net_endpoints(p, net)]
    if len(points) < 2:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return max(xs) - min(xs) + max(ys) - min(ys)


def _power_support_joint_candidates(state: list[ComponentPlacement], support: ComponentPlacement,
                                    config: PlacementConfig, plan: _ConstraintPlan
                                    ) -> list[tuple[list[ComponentPlacement], tuple[int, int, int, int]]]:
    eligible = _power_support_eligibility(state, support, plan)
    if not eligible:
        return []
    parent, rail, return_net = eligible
    parent_rail, parent_return = _rotated_net_endpoints(parent, rail), _rotated_net_endpoints(parent, return_net)
    support_rail, support_return = _rotated_net_endpoints(support, rail), _rotated_net_endpoints(support, return_net)
    if not parent_rail or not parent_return or len(support_rail) != 1 or len(support_return) != 1:
        return []
    near_rail = sorted(parent_rail, key=lambda p: (math.dist(p, support_rail[0]), p))[:2]
    near_return = sorted(parent_return, key=lambda p: (math.dist(p, support_return[0]), p))[:2]
    pairs = sorted(((math.dist(a, support_rail[0]) + math.dist(b, support_return[0]), a, b)
                    for a in near_rail for b in near_return), key=lambda row: (row[0], row[1], row[2]))
    pair_rows = []
    for _distance, a, b in pairs:
        if (a, b) not in pair_rows:
            pair_rows.append((a, b))
        if len(pair_rows) == 2:
            break
    gap = max(config.min_component_gap_mm, config.support_body_clearance_mm)
    diagonal = math.hypot(config.board_width_mm, config.board_height_mm)
    rotations = ((support.rotation,) if support.rotation_locked else
                 tuple((support.rotation + d) % 360.0 for d in _POWER_SUPPORT_ROTATIONS))
    result, seen = [], set()
    for pair_i, (owner_rail, owner_return) in enumerate(pair_rows):
        for rotation_i, rotation in enumerate(rotations):
            oriented = replace(support, x=0.0, y=0.0, rotation=rotation)
            sr, sg = _rotated_net_endpoints(oriented, rail), _rotated_net_endpoints(oriented, return_net)
            if len(sr) != 1 or len(sg) != 1:
                continue
            bx = ((owner_rail[0] - sr[0][0]) + (owner_return[0] - sg[0][0])) / 2.0
            by = ((owner_rail[1] - sr[0][1]) + (owner_return[1] - sg[0][1])) / 2.0
            for ray_i, (ux, uy) in enumerate(_POWER_SUPPORT_RAYS):
                def clear(distance: float) -> bool:
                    trial = replace(oriented, x=bx + ux * distance, y=by + uy * distance)
                    return (_overlap_area(parent, trial, gap) <= 0
                            and (not _support_body_clearance_applies(parent, trial)
                                 or _rectangle_clearance(parent, trial) + 1e-9 >= config.support_body_clearance_mm))
                low, high = 0.0, 0.0
                if not clear(0.0):
                    high = max(gap, 0.25)
                    while high <= diagonal and not clear(high):
                        low, high = high, high * 2.0
                    if high > diagonal:
                        continue
                    for _ in range(18):
                        mid = (low + high) / 2.0
                        if clear(mid):
                            high = mid
                        else:
                            low = mid
                for step_i, extra in enumerate((0.0, gap)):
                    x, y = round(bx + ux * (high + extra), 2), round(by + uy * (high + extra), 2)
                    key = (x, y, rotation, support.layer)
                    if key in seen:
                        continue
                    seen.add(key)
                    candidate = [replace(p) for p in state]
                    moved = next(p for p in candidate if p.ref == support.ref)
                    moved.x, moved.y, moved.rotation, moved.layer = x, y, rotation, support.layer
                    result.append((candidate, (pair_i, rotation_i, ray_i, step_i)))
                    if len(result) >= _POWER_SUPPORT_MAX_RAW:
                        return result
    return result


def _power_support_prefilter(candidate: list[ComponentPlacement], baseline: list[ComponentPlacement],
                             support_ref: str, parent_ref: str, rail: str, return_net: str,
                             config: PlacementConfig, plan: _ConstraintPlan,
                             old_legs: tuple[float, float], old_hpwl: tuple[float, float]
                             ) -> tuple[float, float, float, float] | None:
    moved = next((p for p in candidate if p.ref == support_ref), None)
    if moved is None or not _inside_board(moved, config, plan):
        return None
    original = next(p for p in baseline if p.ref == support_ref)
    if moved.layer != original.layer:
        return None
    for other in candidate:
        if other.ref == support_ref:
            continue
        if _overlap_area(moved, other, config.min_component_gap_mm) > 0:
            return None
        if (_is_parent_support_pair(moved, other) and _support_body_clearance_applies(moved, other)
                and _rectangle_clearance(moved, other) + 1e-9 < config.support_body_clearance_mm):
            return None
    owner = next((p for p in candidate if p.ref == parent_ref), None)
    if owner is None:
        return None
    legs = _power_support_legs(owner, moved, rail, return_net)
    if legs[0] > old_legs[0] + 1e-6 or legs[1] > old_legs[1] + 1e-6 or sum(legs) >= sum(old_legs) - 1e-6:
        return None
    hpwl = (_power_net_hpwl(candidate, rail), _power_net_hpwl(candidate, return_net))
    if (hpwl[0] is None or hpwl[1] is None or hpwl[0] > old_hpwl[0] + 1e-6
            or hpwl[1] > old_hpwl[1] + 1e-6):
        return None
    return legs[0], legs[1], hpwl[0], hpwl[1]


def _power_support_refinement_targets(state: list[ComponentPlacement], config: PlacementConfig,
                                     plan: _ConstraintPlan) -> list[str]:
    measured = []
    for support in sorted(state, key=lambda p: p.ref):
        eligible = _power_support_eligibility(state, support, plan)
        if eligible:
            parent, rail, ret = eligible
            legs = _power_support_legs(parent, support, rail, ret)
            measured.append((-(legs[0] + legs[1]), support.ref))
    return [ref for _loop, ref in sorted(measured)[:_POWER_SUPPORT_MAX_TARGETS]]




def _refine_placement(
    state: list[ComponentPlacement],
    config: PlacementConfig,
    pairs: dict[tuple[str, str], float],
    plan: _ConstraintPlan,
    *,
    scorer=None,
    skip_worse_hard_defects: bool = True,
    evaluation_budget: int | None = None,
) -> tuple[list[ComponentPlacement], int]:
    """Polish legal candidates with deterministic component and block moves."""
    if evaluation_budget is not None and (
        isinstance(evaluation_budget, bool) or not isinstance(evaluation_budget, int) or evaluation_budget < 0
    ):
        raise ValueError("evaluation_budget must be a non-negative integer or None")
    rank = _placement_rank(state, config, pairs, plan, scorer)
    evaluations = 0
    budget_exhausted = False

    def score_candidate(candidate: list[ComponentPlacement]) -> tuple[int, float] | None:
        defects = _placement_hard_defects(candidate, config, plan)
        if skip_worse_hard_defects and defects > rank[0]:
            return None
        return defects, (scorer or _total_cost)(candidate, config, pairs, plan)

    for pass_index in range(config.refinement_passes):
        step = 1.0 / (2**pass_index)
        changed = False
        # Prioritize at most 16 eligible native-pad power loops by measured
        # baseline loop length. Each target gets at most 128 cheap proposals
        # and at most three full-rank evaluations, all charged to this budget.
        support_targets = (_power_support_refinement_targets(state, config, plan)
                           if _power_support_state_maps_complete(state) else [])
        for support_ref in support_targets:
            if evaluation_budget is not None and evaluations >= evaluation_budget:
                budget_exhausted = True
                break
            by_ref = {item.ref: item for item in state}
            support = by_ref.get(support_ref)
            if support is None:
                continue
            eligible = _power_support_eligibility(state, support, plan)
            if eligible is None:
                continue
            parent, rail, return_net = eligible
            old_legs = _power_support_legs(parent, support, rail, return_net)
            old_hpwl = (_power_net_hpwl(state, rail), _power_net_hpwl(state, return_net))
            if old_hpwl[0] is None or old_hpwl[1] is None:
                continue
            proposals = _power_support_joint_candidates(state, support, config, plan)
            shortlist = []
            for candidate, stable_key in proposals:
                metrics = _power_support_prefilter(candidate, state, support_ref, parent.ref,
                                                   rail, return_net, config, plan, old_legs, old_hpwl)
                if metrics is None:
                    continue
                loop_length = metrics[0] + metrics[1]
                moved = next(item for item in candidate if item.ref == support_ref)
                displacement = math.hypot(moved.x - support.x, moved.y - support.y)
                shortlist.append((loop_length, displacement, stable_key, candidate))
            shortlist.sort(key=lambda row: (row[0], row[1], row[2]))
            for _loop, _distance, _key, candidate in shortlist[:_POWER_SUPPORT_MAX_FULL_RANK]:
                if evaluation_budget is not None and evaluations >= evaluation_budget:
                    budget_exhausted = True
                    break
                evaluations += 1
                candidate_rank = score_candidate(candidate)
                if candidate_rank is not None and candidate_rank < rank:
                    state, rank = candidate, candidate_rank
                    changed = True
            if budget_exhausted:
                break
        if budget_exhausted:
            break
        for index, placement in enumerate(state):
            if evaluation_budget is not None and evaluations >= evaluation_budget:
                budget_exhausted = True
                break
            if placement.constraint_locked:
                continue
            groups = [[index]]
            peers = next(
                (members for members in _support_peer_groups(state) if placement in members),
                [],
            )
            if len(peers) > 1:
                others = [peer for peer in peers if peer.ref != placement.ref]
                span_x = max(peer.x for peer in peers) - min(peer.x for peer in peers)
                span_y = max(peer.y for peer in peers) - min(peer.y for peer in peers)
                power_pin_peers = _same_owner_pin_supports(peers) and all(
                    peer.placement_role.strip().casefold() in _POWER_LOOP_ROLES for peer in peers
                )
                align_y = True if power_pin_peers else span_x >= span_y
                own_width, own_height = _effective_dimensions(placement)
                peer_moves = []
                for peer in others:
                    peer_width, peer_height = _effective_dimensions(peer)
                    if align_y:
                        gap_center = (own_width + peer_width) / 2 + config.min_component_gap_mm
                        peer_moves.extend(
                            (peer.x + direction * gap_center - placement.x, peer.y - placement.y)
                            for direction in (-1, 1)
                        )
                        peer_moves.append((0.0, peer.y - placement.y))
                    else:
                        gap_center = (own_height + peer_height) / 2 + config.min_component_gap_mm
                        peer_moves.extend(
                            (peer.x - placement.x, peer.y + direction * gap_center - placement.y)
                            for direction in (-1, 1)
                        )
                        peer_moves.append((peer.x - placement.x, 0.0))
            else:
                peer_moves = []
            family = [i for i, p in enumerate(state) if p.ref == placement.ref or p.parent_ref == placement.ref]
            if len(family) > 1 and not any(state[i].constraint_locked for i in family):
                groups.append(family)
            for group in groups:
                moves = [(step, 0), (-step, 0), (0, step), (0, -step), *peer_moves]
                if not placement.parent_ref:
                    by_ref = {p.ref: p for p in state}
                    neighbors = []
                    for (a, b), weight in pairs.items():
                        other = b if a == placement.ref else a if b == placement.ref else None
                        if other in by_ref:
                            neighbors.append((by_ref[other], weight))
                    total_weight = sum(weight for _, weight in neighbors)
                    if total_weight:
                        dx = sum((p.x - state[index].x) * w for p, w in neighbors) / total_weight
                        dy = sum((p.y - state[index].y) * w for p, w in neighbors) / total_weight
                        # Try a connected-block attraction as well as fine
                        # steps. Only a legal improvement can be accepted.
                        moves.extend([(dx / 2, dy / 2), (dx / 2, 0), (0, dy / 2)])
                if len(group) > 1 and not placement.parent_ref:
                    family_members = [state[i] for i in group]
                    family_bounds = [
                        (
                            member.x - _effective_dimensions(member)[0] / 2,
                            member.y - _effective_dimensions(member)[1] / 2,
                            member.x + _effective_dimensions(member)[0] / 2,
                            member.y + _effective_dimensions(member)[1] / 2,
                        )
                        for member in family_members
                    ]
                    family_center = (
                        (min(bound[0] for bound in family_bounds) + max(bound[2] for bound in family_bounds)) / 2,
                        (min(bound[1] for bound in family_bounds) + max(bound[3] for bound in family_bounds)) / 2,
                    )
                    content = [
                        member
                        for member in state
                        if member.category not in {"connector", "usb", "debug", "rf"} and not member.constraint_locked
                    ]
                    content_bounds = [
                        (
                            member.x - _effective_dimensions(member)[0] / 2,
                            member.y - _effective_dimensions(member)[1] / 2,
                            member.x + _effective_dimensions(member)[0] / 2,
                            member.y + _effective_dimensions(member)[1] / 2,
                        )
                        for member in content
                    ]
                    if content_bounds:
                        layout_center = (
                            (min(bound[0] for bound in content_bounds) + max(bound[2] for bound in content_bounds)) / 2,
                            (min(bound[1] for bound in content_bounds) + max(bound[3] for bound in content_bounds)) / 2,
                        )
                        dx, dy = layout_center[0] - family_center[0], layout_center[1] - family_center[1]
                        moves.extend((dx * fraction, dy * fraction) for fraction in (0.25, 0.5))

                    other_owners = [
                        member
                        for member in state
                        if not member.parent_ref
                        and member.ref != placement.ref
                        and member.category not in {"connector", "usb", "debug", "rf"}
                    ]
                    if other_owners:
                        target_x = sum(member.x for member in other_owners) / len(other_owners)
                        target_y = sum(member.y for member in other_owners) / len(other_owners)
                        dx, dy = target_x - placement.x, target_y - placement.y
                        moves.extend((dx * fraction, dy * fraction) for fraction in (0.125, 0.25, 0.375))
                for dx, dy in moves:
                    if evaluation_budget is not None and evaluations >= evaluation_budget:
                        budget_exhausted = True
                        break
                    candidate = [replace(p) for p in state]
                    for i in group:
                        candidate[i].x += dx
                        candidate[i].y += dy
                    candidate = _quantize_state(candidate)
                    evaluations += 1
                    candidate_rank = score_candidate(candidate)
                    if candidate_rank is None:
                        continue
                    if candidate_rank < rank:
                        state, rank = candidate, candidate_rank
                        changed = True
                if budget_exhausted:
                    break
            if budget_exhausted:
                break
            if not placement.rotation_locked:
                for rotation in (90, 180, 270):
                    if evaluation_budget is not None and evaluations >= evaluation_budget:
                        budget_exhausted = True
                        break
                    candidate = [replace(p) for p in state]
                    candidate[index].rotation = (state[index].rotation + rotation) % 360
                    evaluations += 1
                    candidate_rank = score_candidate(candidate)
                    if candidate_rank is None:
                        continue
                    if candidate_rank < rank:
                        state, rank = candidate, candidate_rank
                        changed = True
            if budget_exhausted:
                break
        if budget_exhausted:
            break
        remaining_budget = None if evaluation_budget is None else evaluation_budget - evaluations
        for candidate in _family_alignment_candidates(
            state, config, max_candidates=remaining_budget
        ):
            if evaluation_budget is not None and evaluations >= evaluation_budget:
                budget_exhausted = True
                break
            evaluations += 1
            candidate_rank = score_candidate(candidate)
            if candidate_rank is None:
                continue
            if candidate_rank < rank:
                state, rank = candidate, candidate_rank
                changed = True
        if not changed:
            break
    return state, evaluations


def _routing_estimate(state: list[ComponentPlacement], components: list[ComponentDef]) -> dict[str, Any]:
    """Center-based net spans are routing estimates, never routed copper lengths."""
    by_ref = {p.ref: p for p in state}
    spans = []
    for name, refs in sorted(_build_net_component_map(components).items()):
        points = [by_ref[ref] for ref in sorted(set(refs)) if ref in by_ref]
        if len(points) < 2 or _net_weight(name) <= 0:
            continue
        span = max(p.x for p in points) - min(p.x for p in points)
        span += max(p.y for p in points) - min(p.y for p in points)
        spans.append({"net": name, "component_count": len(points), "hpwl_mm": round(span, 3)})
    return {
        "model": "component_center_hpwl",
        "estimated": True,
        "excludes_ground_nets": True,
        "total_hpwl_mm": round(sum(row["hpwl_mm"] for row in spans), 3),
        "nets": spans,
    }


_CONNECTOR_SLOT_REFINEMENT_MAX_GROUP_SIZE = 256


def _native_slot_geometry_signature(placement: ComponentPlacement) -> tuple[Any, ...] | None:
    """Fail closed unless exact native footprint and pad geometry are available."""
    if placement.geometry_status != "board_geometry" or not placement.native_footprint_id:
        return None
    pads = placement.native_pad_geometry
    offsets = placement.pin_offsets
    nets = placement.pin_nets
    if not isinstance(pads, list) or not pads or not isinstance(offsets, dict) or not isinstance(nets, dict):
        return None
    numbers = [str(row.get("number", "")) for row in pads if isinstance(row, dict)]
    if len(numbers) != len(pads) or not all(numbers) or len(numbers) != len(set(numbers)):
        return None
    if set(numbers) != set(offsets) or set(numbers) != set(nets):
        return None
    normalized = []
    for row in sorted(pads, key=lambda item: str(item["number"])):
        if row.get("known_shape") is not True:
            return None
        try:
            size = tuple(int(value) for value in row["size_iu"])
            drill = tuple(int(value) for value in row["drill_iu"])
            layers = tuple(sorted(int(value) for value in row["layers"]))
            local = tuple(int(value) for value in row["local_position_iu"])
            offset = tuple(int(value) for value in row["offset_iu"])
            orientation = round(float(row["local_orientation_deg"]) % 360.0, 6)
            shape = int(row["shape"])
            attribute = int(row["attribute"])
            drill_shape = int(row["drill_shape"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        if len(size) != 2 or len(drill) != 2 or len(local) != 2 or len(offset) != 2 or not layers:
            return None
        # Circle, rectangle and oval are fully described by dimensions and
        # local angle here. Reject shape families needing extra parameters.
        if shape not in {0, 1, 2} or offset != (0, 0):
            return None
        normalized.append((str(row["number"]), shape, attribute, size, drill,
                           drill_shape, layers, orientation, local, offset))
    try:
        courtyard = (round(float(placement.width), 6), round(float(placement.height), 6))
        rotation = round(float(placement.rotation) % 360.0, 6)
    except (TypeError, ValueError, OverflowError):
        return None
    return (placement.native_footprint_id, courtyard, placement.layer, rotation, tuple(normalized))


def _slot_hungarian(costs: list[list[float]]) -> list[int]:
    """Return deterministic minimum-cost column per row (square finite matrix)."""
    n = len(costs)
    if any(len(row) != n for row in costs):
        raise ValueError("slot assignment cost matrix must be square")
    if any(not math.isfinite(float(cost)) for row in costs for cost in row):
        raise ValueError("slot assignment costs must all be finite")
    if n == 0:
        return []
    u, v = [0.0] * (n + 1), [0.0] * (n + 1)
    p, way = [0] * (n + 1), [0] * (n + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minimum = [math.inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta, j1 = math.inf, 0
            for j in range(1, n + 1):
                if used[j]:
                    continue
                current = costs[i0 - 1][j - 1] - u[i0] - v[j]
                if current < minimum[j] - 1e-12:
                    minimum[j], way[j] = current, j0
                if minimum[j] < delta - 1e-12 or (abs(minimum[j] - delta) <= 1e-12 and j < j1):
                    delta, j1 = minimum[j], j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minimum[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    assignment = [0] * n
    for j in range(1, n + 1):
        assignment[p[j] - 1] = j - 1
    return assignment


def _native_support_family_root(
    ref: str,
    by_ref: dict[str, ComponentPlacement],
    parent_refs: dict[str, set[str]],
) -> str | None:
    """Resolve an external net endpoint to a known nonconnector ownership root."""
    seen: set[str] = set()
    current = by_ref.get(ref)
    if current is None or current.category == "connector":
        return None
    while True:
        parents = parent_refs.get(current.ref, set())
        if len(parents) > 1:
            return None
        parent_ref = next(iter(parents), "")
        if not parent_ref:
            break
        if current.ref in seen:
            return None
        seen.add(current.ref)
        parent = by_ref.get(parent_ref)
        if parent is None or parent.category == "connector":
            return None
        current = parent
    return current.ref if current.ref not in seen and current.category != "connector" else None


def _refine_interchangeable_connector_slots(
    components: list[ComponentDef],
    state: list[ComponentPlacement],
    config: PlacementConfig,
    pairs: dict[tuple[str, str], float],
    plan: _ConstraintPlan,
    *,
    scorer=None,
    max_group_size: int = _CONNECTOR_SLOT_REFINEMENT_MAX_GROUP_SIZE,
) -> tuple[list[ComponentPlacement], dict[str, Any]]:
    """Assign eligible native connector references to existing equivalent slots.

    No geometry is invented: a complete interchangeable component placement is
    permuted among its group's already occupied slots. The caller's ordinary
    whole-placement rank is the sole acceptance test.
    """
    metadata: dict[str, Any] = {
        "algorithm": "native_private_net_support_family_euclidean_hungarian",
        "max_group_size": max_group_size,
        "assignment_complexity_bound": "O(n^3) Hungarian per group",
        "execution_order": "final candidate after all annealing and refinement restarts",
        "groups": [],
        "eligible_component_count": 0,
        "moved_refs": [],
        "geometry_multiset_preserved": True,
        "accepted": False,
    }
    if max_group_size < 1:
        raise ValueError("max_group_size must be positive")
    by_ref = {placement.ref: placement for placement in state}
    comp_by_ref = {comp.source_ref: comp for comp in components if comp.source_ref}
    parent_refs: dict[str, set[str]] = {}
    for comp in components:
        ref = str(getattr(comp, "source_ref", "") or "")
        parent_ref = str(getattr(comp, "placement_parent_ref", "") or "")
        if ref and parent_ref:
            parent_refs.setdefault(ref, set()).add(parent_ref)
    for placement in state:
        if placement.parent_ref:
            parent_refs.setdefault(placement.ref, set()).add(str(placement.parent_ref))
    parented = {parent for parents in parent_refs.values() for parent in parents}
    parented.discard("")
    # Count endpoints only from complete native pad inventories. If one board
    # footprint has duplicate/missing pad identity, missing offsets, or a net
    # map disagreement, all nets it touches become ambiguous and cannot be
    # treated as private/shared from a partial count.
    net_endpoints: dict[str, list[tuple[str, str, tuple[float, float]]]] = {}
    ambiguous_nets: set[str] = set()
    complete_refs: set[str] = set()
    for placement in state:
        rows = placement.native_pad_geometry
        native_nets: dict[str, str] = {}
        implicated = {str(net) for net in (placement.pin_nets or {}).values() if net}
        duplicate = False
        if isinstance(rows, list) and rows:
            numbers = []
            for row in rows:
                if not isinstance(row, dict) or "number" not in row or "net" not in row:
                    duplicate = True
                    continue
                number, net = str(row["number"]), str(row["net"] or "")
                implicated.update({net} if net else set())
                numbers.append(number)
                if number in native_nets:
                    duplicate = True
                native_nets[number] = net
            connected_native = {number: net for number, net in native_nets.items() if net}
            valid = (
                not duplicate and len(numbers) == len(set(numbers))
                and placement.pin_offsets is not None
                and set(numbers) == set(placement.pin_offsets)
                and connected_native == (placement.pin_nets or {})
            )
        else:
            valid = False
        if valid:
            complete_refs.add(placement.ref)
        else:
            ambiguous_nets.update(implicated)
    for placement in state:
        if placement.ref not in complete_refs:
            continue
        for row in placement.native_pad_geometry or []:
            pad_number, net = str(row["number"]), str(row["net"] or "")
            offset = (placement.pin_offsets or {}).get(pad_number)
            if not net:
                continue
            if offset is None:
                ambiguous_nets.add(net)
                continue
            try:
                local = (float(offset[0]), float(offset[1]))
            except (TypeError, ValueError, IndexError):
                ambiguous_nets.add(net)
                continue
            net_endpoints.setdefault(net, []).append((placement.ref, pad_number, local))

    buckets: dict[tuple[Any, ...], list[ComponentPlacement]] = {}
    private_endpoints: dict[str, list[tuple[str, str, tuple[float, float]]]] = {}
    private_pad_numbers: dict[str, str] = {}
    ineligible_reasons: dict[str, int] = {}
    for placement in sorted(state, key=lambda row: row.ref):
        comp = comp_by_ref.get(placement.ref)
        reason = None
        if comp is None or placement.category != "connector":
            reason = "not_native_connector_inventory"
        elif _native_slot_geometry_signature(placement) is None:
            reason = "incomplete_or_unknown_native_geometry"
        elif placement.native_reference_locked is not False:
            reason = "native_reference_lock_unknown_or_locked"
        elif (placement.locked or placement.constraint_locked or placement.edge_constrained
              or placement.rotation_locked or placement.ref in plan.fixed or placement.ref in plan.edges):
            reason = "authored_mechanical_constraint"
        elif placement.parent_ref or placement.ref in parented:
            reason = "owned_support_family"
        elif any(affinity["target"] == placement.ref or affinity["near"] == placement.ref
                 for affinity in plan.affinities):
            reason = "authored_affinity_constraint"
        else:
            pads = placement.native_pad_geometry or []
            private = []
            for pad in pads:
                number = str(pad.get("number", ""))
                net = str((placement.pin_nets or {}).get(number, "") or "")
                ends = net_endpoints.get(net, []) if net and net not in ambiguous_nets else []
                source_count = sum(ref == placement.ref for ref, _, _ in ends)
                external = [endpoint for endpoint in ends if endpoint[0] != placement.ref]
                support_roots = {
                    _native_support_family_root(ref, by_ref, parent_refs)
                    for ref, _, _ in external
                }
                if (net and source_count == 1 and external and None not in support_roots
                        and len(support_roots) == 1):
                    private.append((number, net, ends))
            if len(private) != 1:
                reason = "requires_exactly_one_private_pad_net"
        if reason:
            ineligible_reasons[reason] = ineligible_reasons.get(reason, 0) + 1
            continue
        private_number, _private_net, ends = private[0]
        external = [endpoint for endpoint in ends if endpoint[0] != placement.ref]
        if (not external or any(ref not in by_ref or by_ref[ref].geometry_status != "board_geometry"
                                for ref, _pad, _offset in external)):
            ineligible_reasons["private_net_external_pad_missing"] = ineligible_reasons.get(
                "private_net_external_pad_missing", 0) + 1
            continue
        support_family_root = _native_support_family_root(
            external[0][0], by_ref, parent_refs
        )
        if (support_family_root is None or any(
                _native_support_family_root(ref, by_ref, parent_refs) != support_family_root
                for ref, _pad, _offset in external)):
            ineligible_reasons["private_net_support_family_mismatch"] = ineligible_reasons.get(
                "private_net_support_family_mismatch", 0) + 1
            continue
        shared_map = tuple(sorted(
            (str(row["number"]), str((placement.pin_nets or {}).get(str(row["number"]), "")))
            for row in (placement.native_pad_geometry or []) if str(row["number"]) != private_number
        ))
        if any(not net or net in ambiguous_nets or len(net_endpoints.get(net, [])) < 2
               for _, net in shared_map):
            ineligible_reasons["shared_pad_net_missing"] = ineligible_reasons.get(
                "shared_pad_net_missing", 0) + 1
            continue
        signature = _native_slot_geometry_signature(placement)
        group_key = (signature, private_number, shared_map)
        if placement.region_id:
            # Connectors trade slots only within one placement region.
            group_key += (placement.region_id,)
        buckets.setdefault(group_key, []).append(placement)
        private_endpoints[placement.ref] = external
        private_pad_numbers[placement.ref] = private_number
    metadata["ineligible_reasons"] = ineligible_reasons
    metadata["eligible_component_count"] = sum(len(group) for group in buckets.values())
    candidate = [replace(placement) for placement in state]
    candidate_by_ref = {placement.ref: placement for placement in candidate}
    slot_rows = {placement.ref: (placement.x, placement.y, placement.rotation, placement.layer)
                 for placement in state}
    assignment_rows = []
    for group_key, group in sorted(buckets.items(), key=lambda item: repr(item[0])):
        refs = sorted(row.ref for row in group)
        if len(refs) < 2:
            continue
        if len(refs) > max_group_size:
            metadata["groups"].append({"size": len(refs), "skipped": "group_size_limit"})
            continue
        slots = [slot_rows[ref] for ref in refs]
        cost_matrix = []
        for ref in refs:
            owner_points = [
                _rotated_local_endpoint(by_ref[owner_ref], owner_offset)
                for owner_ref, _owner_pad, owner_offset in private_endpoints[ref]
            ]
            row_costs = []
            for slot_x, slot_y, slot_rotation, _slot_layer in slots:
                angle = math.radians(slot_rotation)
                local_offset = candidate_by_ref[ref].pin_offsets[private_pad_numbers[ref]]
                slot_pad_x = slot_x + local_offset[0] * math.cos(angle) + local_offset[1] * math.sin(angle)
                slot_pad_y = slot_y - local_offset[0] * math.sin(angle) + local_offset[1] * math.cos(angle)
                row_costs.append(sum(math.hypot(owner_x - slot_pad_x, owner_y - slot_pad_y)
                                     for owner_x, owner_y in owner_points))
            cost_matrix.append(row_costs)
        columns = _slot_hungarian(cost_matrix)
        mapping = {ref: refs[columns[index]] for index, ref in enumerate(refs)}
        baseline_euclidean = sum(cost_matrix[index][index] for index in range(len(refs)))
        assigned_euclidean = sum(cost_matrix[index][columns[index]] for index in range(len(refs)))
        group_slots_before = sorted(slot_rows[ref] for ref in refs)
        for ref, slot_ref in mapping.items():
            slot = slot_rows[slot_ref]
            moved = candidate_by_ref[ref]
            moved.x, moved.y, moved.rotation, moved.layer = slot
            if ref != slot_ref:
                assignment_rows.append({"ref": ref, "from_slot_ref": ref, "to_slot_ref": slot_ref})
        group_slots_after = sorted((candidate_by_ref[ref].x, candidate_by_ref[ref].y,
                                    candidate_by_ref[ref].rotation, candidate_by_ref[ref].layer)
                                   for ref in refs)
        metadata["geometry_multiset_preserved"] &= group_slots_before == group_slots_after
        metadata["groups"].append({"size": len(refs), "mapping": mapping,
                                   "matching_cost_evaluations": len(refs) * sum(
                                       len(private_endpoints[ref]) for ref in refs),
                                   "cost_matrix_entries": len(refs) ** 2,
                                   "assignment_cubic_size_bound": len(refs) ** 3,
                                   "euclidean_cost_before_mm": baseline_euclidean,
                                   "euclidean_cost_after_mm": assigned_euclidean})
    if not assignment_rows:
        metadata["candidate_rank"] = None
        metadata["baseline_rank"] = None
        return state, metadata
    if not metadata["geometry_multiset_preserved"]:
        metadata["candidate_rank"] = None
        metadata["baseline_rank"] = None
        metadata["accepted"] = False
        metadata["rejected_reason"] = "slot_geometry_multiset_changed"
        return state, metadata
    baseline_rank = _placement_rank(state, config, pairs, plan, scorer)
    candidate_rank = _placement_rank(candidate, config, pairs, plan, scorer)
    metadata["baseline_rank"] = {"hard_defects": baseline_rank[0], "cost": baseline_rank[1]}
    metadata["candidate_rank"] = {"hard_defects": candidate_rank[0], "cost": candidate_rank[1]}
    metadata["moved_refs"] = sorted(row["ref"] for row in assignment_rows)
    metadata["assignment"] = assignment_rows
    metadata["accepted"] = candidate_rank < baseline_rank
    if not metadata["accepted"]:
        metadata["rejected_reason"] = "ordinary_placement_rank_not_improved"
    return (candidate if metadata["accepted"] else state), metadata


def optimize_placement(
    components: list[ComponentDef],
    *,
    config: PlacementConfig | None = None,
    specs_dir: str | Path | None = None,
    constraints: list[dict[str, Any]] | None = None,
    ground_bridges: list[dict[str, Any]] | None = None,
) -> dict:
    """Run simulated annealing placement optimizer.

    Args:
        components: List of ComponentDef from compiled design.
        config: Optimizer configuration (defaults to balanced strategy).
        specs_dir: Path to specs/ directory with thermal/SI JSON files.
        constraints: Machine-readable placement/keepout constraints. Routing
            constraints are reported as deferred and never claimed as applied.
        ground_bridges: The design's declared ground joins. Used only to
            resolve ``kind: placement_region`` records by ground domain.

    Returns:
        {
            "status": "ok",
            "placements": {ref: {x, y, rotation, layer}},
            "board_width_mm": float,
            "board_height_mm": float,
            "iterations": int,
            "final_cost": float,
            "initial_cost": float,
            "strategy": str,
            "thermal_warnings": [...],
        }
    """
    if config is None:
        config = PlacementConfig()
    _validate_config(config)
    config, constraint_plan = _build_constraint_plan(components, config, constraints, ground_bridges)
    _validate_config(config)

    specs_path = Path(specs_dir) if specs_dir else None
    thermal_specs = _load_thermal_specs(specs_path)
    si_specs = _load_si_specs(specs_path)
    connectivity_pairs = _build_connectivity_pairs(components)

    state = _init_placements(components, config, thermal_specs, si_specs, constraint_plan)

    if not state:
        constraint_evaluation = _constraint_evaluation(state, config, constraint_plan)
        return {
            "status": "ok",
            "placements": {},
            "board_width_mm": config.board_width_mm,
            "board_height_mm": config.board_height_mm,
            "iterations": 0,
            "final_cost": 0.0,
            "initial_cost": 0.0,
            "strategy": config.strategy,
            "thermal_warnings": [],
            "constraint_evaluation": constraint_evaluation,
            "quality": {
                "overlaps": [],
                "outside_board": [],
                "missing_parents": [],
                "support_body_violations": [],
                "max_support_distance_mm": 0.0,
                "support_distance_model": "none",
                "support_distances": [],
                "local_power_loop_distances": [],
                "max_local_power_loop_mm": 0.0,
                "reference_label_space": {
                    "model": "sampled_face_corner_proxy",
                    "estimated": True,
                    "references": [],
                    "objective_cost": 0.0,
                },
                "legalization_moves": 0,
                "review_required": bool(constraint_evaluation["unsupported"] or constraint_evaluation["violations"]),
            },
        }

    if config.strategy == "simple" or constraint_plan.region_blockers:
        # Skip optimization, return initial zone-based placement. Regions that
        # cannot be honoured block the placement; searching would only hide it.
        legalized, moved = _legalize_overlaps(_quantize_state(state), config, constraint_plan)
        return _build_result(
            _quantize_state(legalized),
            config,
            0,
            0.0,
            0.0,
            legalization_moves=moved,
            constraint_plan=constraint_plan,
        )

    # Keep the legal initial layout as a fallback. Every trial is compared
    # after legalization, so a cheaper but physically worse layout cannot win.
    from .placement_scoring import select_scorer

    native_scorer = select_scorer(config.scoring_backend, has_regions=bool(constraint_plan.regions))
    score = native_scorer or _total_cost
    initial_state = state
    original_baseline, original_baseline_moves = _legalize_overlaps(
        _quantize_state(state), config, constraint_plan
    )
    original_baseline = _quantize_state(original_baseline)
    original_baseline_rank = _placement_rank(original_baseline, config, connectivity_pairs, constraint_plan, score)
    relaxed, relaxed_counts = _topology_relaxed_seed(
        original_baseline, connectivity_pairs, config, constraint_plan, passes=4, blend=0.5
    )
    relaxed, relaxed_moves = _legalize_overlaps(_quantize_state(relaxed), config, constraint_plan)
    relaxed = _quantize_state(relaxed)
    relaxed_rank = _placement_rank(relaxed, config, connectivity_pairs, constraint_plan, score)
    topology_seed_accepted = relaxed_rank < original_baseline_rank
    baseline = relaxed if topology_seed_accepted else original_baseline
    baseline_moves = relaxed_moves if topology_seed_accepted else original_baseline_moves
    baseline_rank = relaxed_rank if topology_seed_accepted else original_baseline_rank
    initial_cost = score(initial_state, config, connectivity_pairs, constraint_plan)
    winner = baseline
    winner_rank = baseline_rank
    winner_index, winner_moves = 0, baseline_moves
    trials = [
        {
            "candidate": 0,
            "kind": "topology_relaxed_seed" if topology_seed_accepted else "legalized_baseline",
            "defects": baseline_rank[0],
            "cost": round(baseline_rank[1], 2),
            "iterations": 0,
        }
    ]
    refinement_evaluations = 0
    refinement_evaluation_budgets: list[int] = []
    restarts = min(config.restarts, config.iterations)
    seed_rng = random.Random(config.seed)
    for restart in range(restarts):
        budget = config.iterations // restarts + (restart < config.iterations % restarts)
        trial_seed = config.seed if restart == 0 else seed_rng.getrandbits(63)
        rng = random.Random(trial_seed)
        state = [replace(p) for p in baseline]
        current_cost = score(state, config, connectivity_pairs, constraint_plan)
        best_state, best_cost = state, current_cost
        temp = config.initial_temp
        for i in range(budget):
            scale = max(0.1, 1.0 - i / max(1, budget))
            candidate = _perturb(state, config, rng, move_scale=scale)
            candidate_cost = score(candidate, config, connectivity_pairs, constraint_plan)
            delta = candidate_cost - current_cost
            if delta < 0 or rng.random() < math.exp(-delta / max(temp, 0.001)):
                state, current_cost = candidate, candidate_cost
                if current_cost < best_cost:
                    best_state, best_cost = state, current_cost
            temp *= config.cooling_rate**restarts
        candidate, moved = _legalize_overlaps(_quantize_state(best_state), config, constraint_plan)
        refinement_budget = max(512, budget)
        candidate, evaluations = _refine_placement(
            _quantize_state(candidate),
            config,
            connectivity_pairs,
            constraint_plan,
            scorer=score,
            evaluation_budget=refinement_budget,
        )
        refinement_evaluation_budgets.append(refinement_budget)
        refinement_evaluations += evaluations
        rank = _placement_rank(candidate, config, connectivity_pairs, constraint_plan, score)
        trials.append(
            {
                "candidate": restart + 1,
                "kind": "annealed",
                "seed": trial_seed,
                "iterations": budget,
                "refinement_evaluation_budget": refinement_budget,
                "refinement_evaluations": evaluations,
                "defects": rank[0],
                "cost": round(rank[1], 2),
            }
        )
        if rank < winner_rank:
            winner, winner_rank = candidate, rank
            winner_index, winner_moves = restart + 1, moved
    slot_refined, slot_metadata = _refine_interchangeable_connector_slots(
        components, winner, config, connectivity_pairs, constraint_plan, scorer=score,
    )
    if slot_metadata["accepted"]:
        winner = slot_refined
        winner_rank = _placement_rank(winner, config, connectivity_pairs, constraint_plan, score)
        winner_index = len(trials)
        trials.append({"candidate": winner_index, "kind": "native_connector_slot_refinement",
                       "defects": winner_rank[0], "cost": round(winner_rank[1], 2), "iterations": 0})
    result = _build_result(
        winner,
        config,
        config.iterations,
        initial_cost,
        winner_rank[1],
        legalization_moves=winner_moves,
        constraint_plan=constraint_plan,
    )
    result["search"] = {
        "scoring": (
            {"backend": "rust", "evaluations": native_scorer.evaluations,
             "snapshots": native_scorer.snapshots, "pose_updates": native_scorer.pose_updates}
            if native_scorer else {"backend": "python"}
        ),
        "selected_candidate": winner_index,
        "restarts": restarts,
        "iteration_budget": config.iterations,
        "refinement_evaluation_budgets": refinement_evaluation_budgets,
        "refinement_evaluations": refinement_evaluations,
        "topology_seed": {
            "passes": 4,
            "blend": 0.5,
            **relaxed_counts,
            "accepted": topology_seed_accepted,
            "fallback_baseline_rank": {
                "hard_defects": original_baseline_rank[0],
                "cost": round(original_baseline_rank[1], 2),
            },
            "candidate_rank": {
                "hard_defects": relaxed_rank[0],
                "cost": round(relaxed_rank[1], 2),
            },
            "legalization_moves": relaxed_moves,
        },
        "candidates": trials,
        "native_connector_slot_refinement": slot_metadata,
    }
    result["routing_estimate"] = {
        "initial": _routing_estimate(baseline, components),
        "final": _routing_estimate(winner, components),
    }
    return result


def _build_result(
    state: list[ComponentPlacement],
    config: PlacementConfig,
    iterations: int,
    initial_cost: float,
    final_cost: float,
    *,
    legalization_moves: int = 0,
    constraint_plan: _ConstraintPlan | None = None,
) -> dict:
    """Build the result dict from optimizer state."""
    placements = {}
    thermal_warnings = []
    overlap_pairs: list[list[str]] = []
    outside_board: list[str] = []
    missing_parents: list[str] = []
    support_body_violations: list[dict[str, Any]] = []
    support_distances: list[dict[str, Any]] = []
    local_power_loop_distances: list[dict[str, Any]] = []
    by_ref = {placement.ref: placement for placement in state}

    for idx, first in enumerate(state):
        for second in state[idx + 1 :]:
            if _overlap_area(first, second, config.min_component_gap_mm) > 0:
                overlap_pairs.append([first.ref, second.ref])
        if first.parent_ref:
            parent = by_ref.get(first.parent_ref)
            if parent is None:
                missing_parents.append(first.ref)
            else:
                support_distance, distance_model = _parent_affinity_distance(parent, first)
                support_distances.append(
                    {
                        "support_ref": first.ref,
                        "parent_ref": parent.ref,
                        "distance_mm": round(support_distance, 2),
                        "model": distance_model,
                    }
                )
                loop = _local_power_loop_geometry(parent, first)
                if loop is not None:
                    local_power_loop_distances.append(
                        {
                            "support_ref": first.ref,
                            "parent_ref": parent.ref,
                            "supply_net": loop["supply_net"],
                            "ground_net": loop["ground_net"],
                            "owner_pin": loop["owner_pin"],
                            "supply_leg_mm": round(loop["supply_leg_mm"], 2),
                            "return_leg_mm": round(loop["return_leg_mm"], 2),
                            "geometric_loop_mm": round(loop["geometric_loop_mm"], 2),
                            "model": "rotated_pad_endpoint_sum",
                        }
                    )
                clearance = _rectangle_clearance(first, parent)
                if (_support_body_clearance_applies(first, parent)
                        and clearance + 0.001 < config.support_body_clearance_mm):
                    support_body_violations.append(
                        {
                            "support_ref": first.ref,
                            "parent_ref": parent.ref,
                            "clearance_mm": round(clearance, 2),
                            "required_mm": config.support_body_clearance_mm,
                        }
                    )
        if not _inside_board(first, config):
            outside_board.append(first.ref)

    for p in state:
        placements[p.ref] = {
            "x": p.x if p.constraint_locked or p.edge_constrained else round(p.x, 2),
            "y": p.y if p.constraint_locked or p.edge_constrained else round(p.y, 2),
            "rotation": p.rotation,
            "layer": p.layer,
            "locked": p.locked,
            "constraint_locked": p.constraint_locked,
            "edge_constrained": p.edge_constrained,
            "rotation_locked": p.rotation_locked,
            "width_mm": p.width,
            "height_mm": p.height,
            "geometry_status": p.geometry_status,
        }
        if p.region_id:
            placements[p.ref]["region"] = p.region_id
        if p.thermal_dissipation_w > 1.0:
            thermal_warnings.append(f"{p.ref}: {p.thermal_dissipation_w}W dissipation — ensure adequate copper area")

    plan = constraint_plan or _ConstraintPlan()
    constraint_evaluation = _constraint_evaluation(state, config, plan)
    label_space_metrics = _reference_label_space_metrics(state, config)
    result = {
        "status": "ok",
        "placements": placements,
        "board_width_mm": config.board_width_mm,
        "board_height_mm": config.board_height_mm,
        "iterations": iterations,
        "final_cost": round(final_cost, 2),
        "initial_cost": round(initial_cost, 2),
        "strategy": config.strategy,
        "thermal_warnings": thermal_warnings,
        "constraint_evaluation": constraint_evaluation,
        "functional_grouping": {
            "model": "bounded_pairwise_center_distance",
            "groups": _functional_group_metrics(state),
            "objective_cost": round(_cost_functional_grouping(state), 2),
        },
        "quality": {
            "overlaps": overlap_pairs,
            "outside_board": sorted(outside_board),
            "missing_parents": sorted(missing_parents),
            "support_body_violations": support_body_violations,
            "max_support_distance_mm": round(max((item["distance_mm"] for item in support_distances), default=0.0), 2),
            "support_distance_model": (
                next(iter({item["model"] for item in support_distances}))
                if len({item["model"] for item in support_distances}) == 1
                else "mixed"
                if support_distances
                else "none"
            ),
            "support_distances": support_distances,
            "local_power_loop_distances": local_power_loop_distances,
            "reference_label_space": {
                "model": "sampled_face_corner_proxy",
                "estimated": True,
                "references": label_space_metrics,
                "objective_cost": round(_cost_reference_label_space(state, config), 2),
            },
            "max_local_power_loop_mm": round(
                max(
                    (item["geometric_loop_mm"] for item in local_power_loop_distances),
                    default=0.0,
                ),
                2,
            ),
            "legalization_moves": legalization_moves,
            "review_required": bool(
                overlap_pairs
                or outside_board
                or missing_parents
                or support_body_violations
                or constraint_evaluation["unsupported"]
                or constraint_evaluation["violations"]
            ),
        },
    }
    if plan.region_report is not None or plan.region_blockers:
        result["placement_regions"] = _region_result(state, plan)
    return result


def _region_result(state: list[ComponentPlacement], plan: _ConstraintPlan) -> dict[str, Any]:
    """Regions, their members, inferred memberships and what the placement measured against them."""
    from .placement_regions import measure_domain_separation

    report = dict(plan.region_report or {"regions": [], "blockers": plan.region_blockers})
    boxes = {
        placement.ref: _placement_box(placement)
        for placement in state
    }
    outside = sorted(
        ({"ref": placement.ref, "region": placement.region_id, "excess_mm": round(_region_excess(placement), 3)}
         for placement in state if _region_excess(placement) > 0.001),
        key=lambda row: row["ref"],
    )
    measured = measure_domain_separation(report.get("domains", []), boxes)
    regions = []
    for region in report.get("regions", []):
        members = [boxes[ref] for ref in region.get("members", []) if ref in boxes]
        regions.append({
            **region,
            "placed_member_extent": (
                {
                    "min_x_mm": round(min(box[0] for box in members), 3),
                    "min_y_mm": round(min(box[1] for box in members), 3),
                    "max_x_mm": round(max(box[2] for box in members), 3),
                    "max_y_mm": round(max(box[3] for box in members), 3),
                }
                if members else None
            ),
        })
    report["regions"] = regions
    report["parts_outside_region"] = outside
    report["measured"] = measured
    report["status"] = "blocked" if plan.region_blockers or outside else "satisfied"
    return report


def _placement_box(placement: ComponentPlacement) -> tuple[float, float, float, float]:
    width, height = _effective_dimensions(placement)
    return (placement.x - width / 2, placement.y - height / 2, placement.x + width / 2, placement.y + height / 2)
