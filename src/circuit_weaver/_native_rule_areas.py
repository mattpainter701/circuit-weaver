"""Native KiCad rule areas (keep-out zones) written from authored board areas.

The caller supplies KiCad's pcbnew module. An authored copper keep-out becomes
one rule area carrying the matching restrictions; it is never a filled zone.
"""
from __future__ import annotations

import hashlib

NAME_PREFIX = "cw-keepout:"
_FLAGS = (
    ("tracks", "DoNotAllowTracks"),
    ("vias", "DoNotAllowVias"),
    ("pads", "DoNotAllowPads"),
    ("copper_pour", "DoNotAllowZoneFills"),
    ("footprints", "DoNotAllowFootprints"),
)
# A pad cannot be reached, or may not exist, where these are excluded.
_PAD_BLOCKING = ("tracks", "pads")


def is_rule_area(zone):
    for name in ("GetIsRuleArea", "IsRuleArea"):
        member = getattr(zone, name, None)
        if callable(member):
            return bool(member())
    return False


def _flag(zone, suffix, value=None):
    # KiCad 8 names the pour restriction ...CopperPour; 9 and 10 ...ZoneFills.
    names = [suffix] + (["DoNotAllowCopperPour"] if suffix == "DoNotAllowZoneFills" else [])
    for name in names:
        member = getattr(zone, ("Get" if value is None else "Set") + name, None)
        if callable(member):
            return bool(member()) if value is None else member(bool(value))
    raise ValueError(f"this KiCad version cannot express the rule-area restriction {suffix}")


def _copper_layers(board):
    stack = board.GetEnabledLayers().CuStack()
    seq = getattr(stack, "Seq", None)
    return {str(board.GetLayerName(int(raw))): int(raw) for raw in (seq() if callable(seq) else stack)}


def describe(board, pcbnew):
    """Return every rule area on the board, sorted by name then geometry."""
    copper = {layer_id: name for name, layer_id in _copper_layers(board).items()}
    rows = []
    for zone in board.Zones():
        if not is_rule_area(zone):
            continue
        box = zone.Outline().BBox()
        name = str(zone.GetZoneName())
        rows.append({
            "name": name,
            "id": name[len(NAME_PREFIX):] if name.startswith(NAME_PREFIX) else "",
            "layers": [copper[layer] for layer in sorted(int(v) for v in zone.GetLayerSet().Seq()) if layer in copper],
            "excludes": [key for key, suffix in _FLAGS if _flag(zone, suffix)],
            "x_mm": round(float(pcbnew.ToMM(box.GetLeft())), 6),
            "y_mm": round(float(pcbnew.ToMM(box.GetTop())), 6),
            "width_mm": round(float(pcbnew.ToMM(box.GetWidth())), 6),
            "height_mm": round(float(pcbnew.ToMM(box.GetHeight())), 6),
            "outline_sha256": hashlib.sha256(zone.Outline().Format(False).encode("utf-8")).hexdigest(),
        })
    return sorted(rows, key=lambda row: (row["name"], row["x_mm"], row["y_mm"], row["outline_sha256"]))


def _pad_overlaps(pad, zone, layer, pcbnew):
    box = pad.GetBoundingBox()
    area = zone.Outline().BBox()
    if (box.GetRight() <= area.GetLeft() or area.GetRight() <= box.GetLeft()
            or box.GetBottom() <= area.GetTop() or area.GetBottom() <= box.GetTop()):
        return False
    try:
        shape = pcbnew.SHAPE_POLY_SET()
        pad.TransformShapeToPolygon(shape, layer, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
        shape.BooleanIntersection(zone.Outline())
        return float(shape.Area()) > 0.0
    except (AttributeError, RuntimeError, TypeError, ValueError):
        # No exact pad outline from this KiCad build: the overlapping bounding
        # boxes stand, which can only report more, never less.
        return True


def pad_conflicts(board, pcbnew):
    """List pads whose copper lies inside an area that excludes tracks or pads."""
    copper = {layer_id: name for name, layer_id in _copper_layers(board).items()}
    conflicts = []
    for zone in board.Zones():
        if not is_rule_area(zone):
            continue
        blocking = [key for key, suffix in _FLAGS if key in _PAD_BLOCKING and _flag(zone, suffix)]
        if not blocking:
            continue
        layers = [int(v) for v in zone.GetLayerSet().Seq() if int(v) in copper]
        for footprint in board.GetFootprints():
            for pad in footprint.Pads():
                hit = next((layer for layer in layers
                            if pad.IsOnLayer(layer) and _pad_overlaps(pad, zone, layer, pcbnew)), None)
                if hit is None:
                    continue
                conflicts.append({
                    "area": str(zone.GetZoneName()), "reference": str(footprint.GetReference()),
                    "pad": str(pad.GetNumber()), "net": str(pad.GetNetname()), "layer": copper[hit],
                    "excludes": blocking,
                })
    return sorted(conflicts, key=lambda row: (row["area"], row["reference"], row["pad"], row["layer"]))


def add(board, pcbnew, areas, origin_iu):
    """Add one rule area per authored keep-out; coordinates are board-relative mm."""
    copper = _copper_layers(board)
    existing = {str(zone.GetZoneName()) for zone in board.Zones()}
    if not isinstance(areas, list) or not areas:
        raise ValueError("rule-area operation requires at least one authored area")
    added = []
    for area in areas:
        name = NAME_PREFIX + str(area["id"])
        if name in existing:
            raise ValueError(f"board already has a rule area named {name}")
        existing.add(name)
        layers = list(area.get("layers") or copper)
        missing = [layer for layer in layers if layer not in copper]
        if missing:
            raise ValueError(f"keep-out {area['id']} names copper layer(s) this board does not have: "
                             + ", ".join(missing))
        excludes = set(area["excludes"])
        if excludes - {key for key, _ in _FLAGS} or not excludes:
            raise ValueError(f"keep-out {area['id']} has an unknown or empty exclusion list")
        zone = pcbnew.ZONE(board)
        zone.SetIsRuleArea(True)
        layer_set = pcbnew.LSET()
        for layer in layers:
            layer_set.AddLayer(copper[layer])
        zone.SetLayerSet(layer_set)
        for key, suffix in _FLAGS:
            _flag(zone, suffix, key in excludes)
        zone.SetZoneName(name)
        x0 = origin_iu[0] + pcbnew.FromMM(float(area["x_mm"]))
        y0 = origin_iu[1] + pcbnew.FromMM(float(area["y_mm"]))
        x1, y1 = x0 + pcbnew.FromMM(float(area["width_mm"])), y0 + pcbnew.FromMM(float(area["height_mm"]))
        outline = zone.Outline()
        outline.NewOutline()
        for point in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            outline.Append(pcbnew.VECTOR2I(int(point[0]), int(point[1])))
        board.Add(zone)
        added.append(name)
    return added
