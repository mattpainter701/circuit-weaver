"""Read-only KiCad board geometry inventory for fabrication preflight.

This file is intentionally standalone. Run it with KiCad's Python as
``python _preflight_geometry.py board.kicad_pcb output.json``.
"""

from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict


def _mm(point, pcbnew):
    return (float(pcbnew.ToMM(point.x)), float(pcbnew.ToMM(point.y)))


def _num(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("non-finite native geometry")
    return value


def _xy(point, pcbnew):
    x, y = _mm(point, pcbnew)
    return [_num(x), _num(y)]


def _has_layer(layer_set, layer):
    try:
        return bool(layer_set.Contains(layer))
    except (AttributeError, RuntimeError, TypeError):
        try:
            return int(layer) in {int(v) for v in layer_set.Seq()}
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            raise ValueError("KiCad cannot report pad layers") from exc


def _native_dnp(fp):
    for name in ("IsDNP", "GetDNP"):
        fn = getattr(fp, name, None)
        if callable(fn):
            return bool(fn())
    raise ValueError("KiCad cannot report native DNP status")


def _text_dnp(fp):
    if str(fp.GetValue()).strip().casefold().startswith(("dnp", "dnf", "do not populate")):
        return True
    return (
        any(
            str(field.GetName()).casefold() == "dnp"
            and str(field.GetText()).strip().casefold() in {"yes", "true", "1", "on"}
            for field in fp.GetFields()
        )
        if hasattr(fp, "GetFields")
        else False
    )


def _profile(board, pcbnew):
    rows, errors = [], []
    drawings = list(board.GetDrawings())
    for fp in board.GetFootprints():
        if hasattr(fp, "GraphicalItems"):
            drawings.extend(fp.GraphicalItems())
    for item in drawings:
        try:
            if int(item.GetLayer()) != int(pcbnew.Edge_Cuts):
                continue
            kind = item.GetClass()
            if kind == "PCB_SHAPE":
                shape = int(item.GetShape())
                if shape == int(pcbnew.SHAPE_T_SEGMENT):
                    rows.append({"start": _xy(item.GetStart(), pcbnew), "end": _xy(item.GetEnd(), pcbnew), "mid": None})
                elif shape == int(pcbnew.SHAPE_T_RECT):
                    a, b = item.GetStart(), item.GetEnd()
                    x1, y1 = _mm(a, pcbnew)
                    x2, y2 = _mm(b, pcbnew)
                    corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
                    for i, (x, y) in enumerate(corners):
                        xx, yy = corners[(i + 1) % 4]
                        rows.append({"start": [_num(x), _num(y)], "end": [_num(xx), _num(yy)], "mid": None})
                elif shape == int(pcbnew.SHAPE_T_ARC):
                    start, mid, end = item.GetStart(), item.GetArcMid(), item.GetEnd()
                    rows.append({"start": _xy(start, pcbnew), "end": _xy(end, pcbnew), "mid": _xy(mid, pcbnew)})
                elif shape == int(getattr(pcbnew, "SHAPE_T_CIRCLE", -1)):
                    cx, cy = _xy(item.GetCenter(), pcbnew)
                    radius = _num(pcbnew.ToMM(item.GetRadius()))
                    if radius <= 0:
                        raise ValueError("zero radius")
                    rows.append({"start": [cx + radius, cy], "end": [cx + radius, cy], "mid": [cx - radius, cy]})
                else:
                    errors.append("unsupported Edge.Cuts shape " + str(shape))
            elif kind == "PCB_TEXT":
                errors.append("unsupported Edge.Cuts text object")
            else:
                errors.append("unsupported Edge.Cuts object " + str(kind))
        except (AttributeError, RuntimeError, TypeError, ValueError, OverflowError) as exc:
            errors.append("unreadable Edge.Cuts object: " + type(exc).__name__)
    return rows, list(dict.fromkeys(errors))


def collect(board, pcbnew):
    """Collect fabrication-relevant native geometry from a loaded board."""
    drills, paste, pads = [], [], []
    footprints = list(board.GetFootprints())
    for fp in footprints:
        ref = str(fp.GetReference())
        paste_top = 0
        paste_bottom = 0
        dnp = _native_dnp(fp)
        if not dnp and _text_dnp(fp):
            raise ValueError(f"{ref} has a DNP label without the native KiCad DNP flag. Reconcile population first.")
        for pad in fp.Pads():
            pin = str(pad.GetNumber())
            try:
                pad_name = str(pad.GetName())
            except (AttributeError, RuntimeError, TypeError):
                pad_name = ""
            pad_ref = f"{ref}.{pin or pad_name}" if (pin or pad_name) else f"{ref}."
            pos = pad.GetPosition()
            x, y = _xy(pos, pcbnew)
            net = str(pad.GetNetname() or "")
            value = str(fp.GetValue())
            pads.append(
                {
                    "ref": ref,
                    "pin": pin,
                    "net": net,
                    "x": x,
                    "y": y,
                    "value": value,
                    "uuid": pad.m_Uuid.AsString() if hasattr(pad, "m_Uuid") else "",
                }
            )
            layers = pad.GetLayerSet()
            paste_top += int(_has_layer(layers, pcbnew.F_Paste))
            paste_bottom += int(_has_layer(layers, pcbnew.B_Paste))
            drill = pad.GetDrillSize()
            dx, dy = _num(pcbnew.ToMM(drill.x)), _num(pcbnew.ToMM(drill.y))
            if max(dx, dy) > 0:
                plated = int(pad.GetAttribute()) != int(pcbnew.PAD_ATTRIB_NPTH)
                angle = 0.0
                if abs(dx - dy) >= 1e-9:
                    angle = _num(float(pad.GetOrientationDegrees()) + (90.0 if dy > dx else 0.0)) % 180.0
                drills.append(
                    {
                        "ref": pad_ref,
                        "plated": plated,
                        "x": x,
                        "y": y,
                        "width": min(dx, dy),
                        "length": max(dx, dy),
                        "angle": angle,
                    }
                )
        paste.append({"ref": ref, "dnp": dnp, "top": paste_top, "bottom": paste_bottom})

    unsupported_vias = 0
    routes_by_net = defaultdict(lambda: {"length": 0.0, "vias": 0, "layers": set()})
    for track in board.GetTracks():
        try:
            net = str(track.GetNetname() or "")
            entry = routes_by_net[net]
            via = int(track.Type()) == int(pcbnew.PCB_VIA_T)
            if via:
                entry["vias"] += 1
                if hasattr(track, "GetViaType") and track.GetViaType() != pcbnew.VIATYPE_THROUGH:
                    unsupported_vias += 1
                try:
                    stack = list(board.GetEnabledLayers().CuStack().Seq())
                    top, bottom = int(track.TopLayer()), int(track.BottomLayer())
                    first, last = sorted((stack.index(top), stack.index(bottom)))
                    for via_layer in stack[first : last + 1]:
                        entry["layers"].add(str(board.GetLayerName(int(via_layer))))
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    pass
                dia = float(pcbnew.ToMM(track.GetDrillValue()))
                pos = _xy(track.GetPosition(), pcbnew)
                drills.append(
                    {"ref": "via", "plated": True, "x": pos[0], "y": pos[1], "width": dia, "length": dia, "angle": 0.0}
                )
            else:
                getter = getattr(track, "GetLength", None)
                if callable(getter):
                    length = float(pcbnew.ToMM(getter()))
                else:
                    a, b = _mm(track.GetStart(), pcbnew), _mm(track.GetEnd(), pcbnew)
                    length = math.dist(a, b)
                entry["length"] += _num(length)
                layer = int(track.GetLayer())
                try:
                    entry["layers"].add(str(board.GetLayerName(layer)))
                except (AttributeError, RuntimeError, TypeError):
                    entry["layers"].add(str(layer))
        except (AttributeError, RuntimeError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Cannot measure a routed item") from exc
    routes = [
        {"net": net, "length": _num(value["length"]), "vias": value["vias"], "layers": sorted(value["layers"])}
        for net, value in sorted(routes_by_net.items())
    ]
    profile, errors = _profile(board, pcbnew)
    thickness = float(pcbnew.ToMM(board.GetDesignSettings().GetBoardThickness()))
    return {
        "layers": int(board.GetCopperLayerCount()),
        "thickness": _num(thickness),
        "unsupported_vias": unsupported_vias,
        "drills": drills,
        "paste": paste,
        "pads": pads,
        "routes": routes,
        "profile": profile,
        **({"profile_error": "; ".join(errors)} if errors else {}),
    }


def _write_stencil_board(input_path, output_path, pcbnew):
    """Save a private board copy with paste removed from native-DNP pads."""
    source = os.path.normcase(os.path.realpath(input_path))
    target = os.path.normcase(os.path.realpath(output_path))
    if source == target or os.path.exists(output_path):
        raise ValueError("stencil output must be a new path distinct from the source board")
    board = pcbnew.LoadBoard(input_path)
    if board is None:
        raise ValueError("could not reload PCB board for stencil copy")
    removed = 0
    for fp in board.GetFootprints():
        dnp = _native_dnp(fp)
        if not dnp:
            continue
        for pad in fp.Pads():
            layers = pad.GetLayerSet()
            has_paste = int(_has_layer(layers, pcbnew.F_Paste)) + int(_has_layer(layers, pcbnew.B_Paste))
            if not has_paste:
                continue
            layers.RemoveLayer(pcbnew.F_Paste)
            layers.RemoveLayer(pcbnew.B_Paste)
            pad.SetLayerSet(layers)
            removed += has_paste
    if removed:
        if pcbnew.SaveBoard(output_path, board) is False:
            raise OSError("KiCad failed to save stencil board copy")
    return removed


def _map_contours(outlines, pcbnew):
    """Return KiCad's tessellated board contours for a bounded review graphic."""
    contours = []
    remaining = 20000
    for index in range(outlines.OutlineCount()):
        for hole in range(-1, outlines.HoleCount(index)):
            chain = outlines.COutline(index) if hole == -1 else outlines.CHole(index, hole)
            remaining -= chain.PointCount()
            if remaining < 0:
                return []
            contours.append([_xy(chain.CPoint(i), pcbnew) for i in range(chain.PointCount())])
    return contours


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (2, 3):
        raise SystemExit("usage: _preflight_geometry.py BOARD OUTPUT_JSON [STENCIL_BOARD]")
    import pcbnew

    board = pcbnew.LoadBoard(argv[0])
    if board is None:
        raise SystemExit("could not load PCB board")
    result = collect(board, pcbnew)
    result["kicad_version"] = str(pcbnew.GetBuildVersion())
    if not result.get("profile_error"):
        # Endpoint degree alone cannot reject a self-crossing bow tie. Ask
        # KiCad to build the polygon set without inferring a missing outline.
        try:
            outlines = pcbnew.SHAPE_POLY_SET()
            if not board.GetBoardPolygonOutlines(outlines, False) or not outlines.OutlineCount():
                result["profile_error"] = "KiCad cannot build a valid board polygon from Edge.Cuts"
        except (RuntimeError, AttributeError, TypeError) as exc:
            result["profile_error"] = f"Native outline validation unavailable: {exc}"
        if not result.get("profile_error"):
            try:
                result["map_contours"] = _map_contours(outlines, pcbnew)
            except (RuntimeError, AttributeError, TypeError, ValueError, IndexError):
                # A missing preview must not invalidate numeric rule evidence.
                result["map_contours"] = []
    if len(argv) == 3:
        result["dnp_paste_removed"] = _write_stencil_board(argv[0], argv[2], pcbnew)
    with open(argv[1], "w", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
