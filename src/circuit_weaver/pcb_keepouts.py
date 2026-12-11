"""Authored board areas: copper keep-outs and regional copper pours.

Pure data handling for the ``pcb_constraints`` records that describe an area of
the board: ``kind: keepout`` (what the area excludes) and ``kind: copper_pour``
(a net poured inside a rectangle). Nothing here touches a board; the native
workers consume the normalized records.

Coordinates are millimetres from the top-left corner of the board outline, the
same frame ``kind: placement`` uses.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

# What a keep-out area may exclude. ``footprints`` is the long-standing
# behaviour (parts stay out during placement); the others exclude copper.
KEEPOUT_EXCLUSIONS = ("footprints", "tracks", "vias", "copper_pour", "pads")
COPPER_EXCLUSIONS = frozenset({"tracks", "vias", "copper_pour", "pads"})
DEFAULT_EXCLUSIONS = ("footprints",)
RULE_AREA_NAME_PREFIX = "cw-keepout:"
POUR_ZONE_NAME_PREFIX = "cw-pour:"

_COPPER_LAYER_RE = re.compile(r"^(?:F|B|In[1-9][0-9]?)\.Cu$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_KEEPOUT_COPPER_KEYS = ("excludes", "layers")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _kind(raw: Mapping[str, Any]) -> str:
    return str(raw.get("kind") or raw.get("type") or "").strip().lower()


def rectangle_of(raw: Mapping[str, Any]) -> dict[str, float] | None:
    """Return the rectangle a record declares, or ``None`` when it declares none.

    Accepts ``x``/``y``/``width``/``height`` or two corners ``x1``/``y1``/``x2``/``y2``,
    each with or without the ``_mm`` suffix, exactly as placement keep-outs do.
    """

    def read(name: str) -> float | None:
        return _number(raw.get(f"{name}_mm", raw.get(name)))

    x, y, width, height = read("x"), read("y"), read("width"), read("height")
    x1, y1, x2, y2 = read("x1"), read("y1"), read("x2"), read("y2")
    if None not in (x1, y1, x2, y2):
        left, right = sorted((x1, x2))
        top, bottom = sorted((y1, y2))
        x, y, width, height = left, top, right - left, bottom - top
    if None in (x, y, width, height) or width <= 0 or height <= 0:
        return None
    return {"x_mm": x, "y_mm": y, "width_mm": width, "height_mm": height}


def _layers(raw: Any, where: str, *, required: bool) -> list[str]:
    if raw is None:
        if required:
            raise ValueError(f"{where}.layers must list the copper layers, for example [F.Cu, B.Cu]")
        return []
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{where}.layers must be a non-empty list of copper layer names")
    layers = [str(layer).strip() for layer in raw]
    bad = [layer for layer in layers if not _COPPER_LAYER_RE.fullmatch(layer)]
    if bad:
        raise ValueError(
            f"{where}.layers has unknown copper layer(s) {', '.join(bad)}. "
            "Use KiCad names such as F.Cu, In1.Cu, B.Cu"
        )
    if len(set(layers)) != len(layers):
        raise ValueError(f"{where}.layers repeats a layer")
    return layers


def _area_id(raw: Mapping[str, Any], where: str, fallback: str) -> str:
    value = str(raw.get("id") or raw.get("target") or raw.get("ref") or fallback).strip()
    if not _ID_RE.fullmatch(value):
        raise ValueError(f"{where}.id must be 1-64 letters, digits, '_', '-' or '.', starting with a letter or digit")
    return value


def keepout_exclusions(raw: Mapping[str, Any]) -> tuple[str, ...]:
    """Return what a keep-out record excludes; parts only when it does not say."""
    value = raw.get("excludes")
    if value is None:
        return DEFAULT_EXCLUSIONS
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item).strip().lower() for item in value)


def keepout_excludes_footprints(raw: Mapping[str, Any]) -> bool:
    """True when placement must keep parts out of this area (the default)."""
    return "footprints" in keepout_exclusions(raw)


def normalize_keepout(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    """Validate the copper fields of one ``kind: keepout`` record, failing closed.

    A record that names neither ``excludes`` nor ``layers`` is returned
    untouched: it keeps parts out during placement, as it always did.
    """
    record = dict(raw)
    if not any(key in record for key in _KEEPOUT_COPPER_KEYS):
        return record
    where = f"pcb_constraints[{index}] (keepout)"
    excludes_raw = record.get("excludes")
    if "excludes" in record:
        if isinstance(excludes_raw, str):
            excludes_raw = [excludes_raw]
        if not isinstance(excludes_raw, list) or not excludes_raw:
            raise ValueError(f"{where}.excludes must be a non-empty list drawn from: {', '.join(KEEPOUT_EXCLUSIONS)}")
        excludes = [str(item).strip().lower() for item in excludes_raw]
        unknown = sorted(set(excludes) - set(KEEPOUT_EXCLUSIONS))
        if unknown:
            raise ValueError(
                f"{where}.excludes has unknown value(s) {', '.join(unknown)}. "
                f"Expected: {', '.join(KEEPOUT_EXCLUSIONS)}"
            )
        if len(set(excludes)) != len(excludes):
            raise ValueError(f"{where}.excludes repeats a value")
        record["excludes"] = [name for name in KEEPOUT_EXCLUSIONS if name in excludes]
    else:
        record["excludes"] = list(DEFAULT_EXCLUSIONS)
    copper = [name for name in record["excludes"] if name in COPPER_EXCLUSIONS]
    if not copper:
        if "layers" in record:
            raise ValueError(
                f"{where}.layers applies only when the area excludes copper (tracks, vias, copper_pour, pads)"
            )
        return record
    if rectangle_of(record) is None:
        raise ValueError(f"{where} excludes copper and must declare a rectangle: x_mm, y_mm, width_mm, height_mm")
    reason = str(record.get("reason") or "").strip()
    if not reason:
        raise ValueError(f"{where} excludes copper and must state reason (why copper is kept out of this area)")
    record["reason"] = reason
    if "layers" in record:
        record["layers"] = _layers(record["layers"], where, required=False)
    record["id"] = _area_id(record, where, f"keepout_{index + 1}")
    return record


def copper_keepouts(constraints: Iterable[Any]) -> list[dict[str, Any]]:
    """Return the keep-out areas that must be written to the board, in spec order.

    Each row is ``{id, x_mm, y_mm, width_mm, height_mm, excludes, layers, reason}``;
    an empty ``layers`` list means every copper layer of the board.
    """
    areas: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(constraints or ()):
        if not isinstance(raw, Mapping) or _kind(raw) != "keepout":
            continue
        record = normalize_keepout(raw, index)
        excludes = [name for name in record.get("excludes", DEFAULT_EXCLUSIONS)]
        if not any(name in COPPER_EXCLUSIONS for name in excludes):
            continue
        if record["id"] in seen:
            raise ValueError(f"pcb_constraints: two copper keep-outs share the id '{record['id']}'")
        seen.add(record["id"])
        areas.append({
            "id": record["id"],
            **rectangle_of(record),
            "excludes": excludes,
            "layers": list(record.get("layers") or []),
            "reason": record["reason"],
        })
    return areas


def normalize_copper_pour(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    """Validate one ``kind: copper_pour`` record, failing closed."""
    record = dict(raw)
    where = f"pcb_constraints[{index}] (copper_pour)"
    net = str(record.get("net") or "").strip()
    if not net:
        raise ValueError(f"{where} must name the net to pour")
    record["net"] = net
    record["layers"] = _layers(record.get("layers"), where, required=True)
    if rectangle_of(record) is None:
        raise ValueError(f"{where} must declare a rectangle: x_mm, y_mm, width_mm, height_mm")
    record["id"] = _area_id(record, where, f"pour_{index + 1}")
    return record


def copper_pours(constraints: Iterable[Any]) -> list[dict[str, Any]]:
    """Return the authored regional pours as ``{id, net, layers, x_mm, ...}`` rows."""
    pours: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(constraints or ()):
        if not isinstance(raw, Mapping) or _kind(raw) != "copper_pour":
            continue
        record = normalize_copper_pour(raw, index)
        if record["id"] in seen:
            raise ValueError(f"pcb_constraints: two copper pours share the id '{record['id']}'")
        seen.add(record["id"])
        pours.append({"id": record["id"], "net": record["net"], "layers": list(record["layers"]),
                      **rectangle_of(record)})
    return pours


def rectangles_overlap(first: Mapping[str, float], second: Mapping[str, float]) -> bool:
    """True when two rectangles share interior area (touching edges do not count)."""
    return (
        first["x_mm"] < second["x_mm"] + second["width_mm"]
        and second["x_mm"] < first["x_mm"] + first["width_mm"]
        and first["y_mm"] < second["y_mm"] + second["height_mm"]
        and second["y_mm"] < first["y_mm"] + first["height_mm"]
    )


def _share_layer(first: Iterable[str], second: Iterable[str]) -> bool:
    first, second = set(first), set(second)
    return not first or not second or bool(first & second)


def pour_conflicts(pours: Iterable[Mapping[str, Any]], keepouts: Iterable[Mapping[str, Any]]) -> list[str]:
    """Explain every reason a set of regional pours must be refused.

    Two regions of different nets may not overlap on a shared layer, and a
    region may not reach into an area that keeps copper pours out.
    """
    pours, problems = list(pours), []
    for index, first in enumerate(pours):
        for second in pours[index + 1:]:
            if not _share_layer(first["layers"], second["layers"]) or not rectangles_overlap(first, second):
                continue
            if first["net"] != second["net"]:
                problems.append(
                    f"copper pours '{first['id']}' ({first['net']}) and '{second['id']}' ({second['net']}) "
                    "overlap on a shared layer"
                )
            else:
                problems.append(f"copper pours '{first['id']}' and '{second['id']}' of {first['net']} overlap; "
                                "declare one region instead")
        for area in keepouts:
            if ("copper_pour" in area["excludes"] and _share_layer(first["layers"], area["layers"])
                    and rectangles_overlap(first, area)):
                problems.append(f"copper pour '{first['id']}' ({first['net']}) reaches into keep-out '{area['id']}'")
    return problems
