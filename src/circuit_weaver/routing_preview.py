"""PNG routing view using the same native board geometry as the layer preview."""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any

from .pcb_preview import _copy_isolated_board, _publish_staged_file, _run_native_polygon, _source_hashes

_TRACE_COLORS = ("#ffb17d", "#73d6ed", "#c7aef8", "#82e0b5")


def _track_points(track: dict[str, Any]) -> list[list[float]]:
    start, end = track["start"], track["end"]
    if "center" not in track:
        return [start, end]
    cx, cy = track["center"]
    start_angle, mid_angle, end_angle = (
        math.atan2(y - cy, x - cx) for x, y in (start, track["mid"], end)
    )
    sweep = (end_angle - start_angle) % math.tau
    if (mid_angle - start_angle) % math.tau > sweep:
        sweep -= math.tau
    radius = math.hypot(start[0] - cx, start[1] - cy)
    steps = max(2, math.ceil(abs(sweep) / (math.pi / 90)))
    return [
        start,
        *[
            [cx + radius * math.cos(start_angle + sweep * i / steps),
             cy + radius * math.sin(start_angle + sweep * i / steps)]
            for i in range(1, steps)
        ],
        end,
    ]


def _draw_routing(data: dict[str, Any], output: Path) -> list[dict[str, Any]]:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError(
            'Routing PNG export needs Pillow. Install it with python -m pip install "circuit-weaver[preview]".'
        ) from exc

    layers = data["routing"]
    panels = [layer for layer in layers if layer["tracks"] or layer["name"] in {"F.Cu", "B.Cu"}]
    bounds = data["bounds"]
    scale = min(2160 / bounds["width"], 590 / bounds["height"])
    panel_height = max(1, round(bounds["height"] * scale))
    draw_width = bounds["width"] * scale
    image = Image.new("RGB", (2400, 208 + len(panels) * (panel_height + 103)), "#101b25")
    draw = ImageDraw.Draw(image)
    draw.text((120, 30), "PCB routing", font=ImageFont.load_default(size=60), fill="#f2f6f8")
    draw.text(
        (120, 106), "Native KiCad tracks and vias | top-side orientation | pads and fills omitted",
        font=ImageFont.load_default(size=27), fill="#b3c5d1",
    )
    stats = []
    for index, layer in enumerate(panels):
        top = 220 + index * (panel_height + 103)
        left = (2400 - draw_width) / 2
        color = _TRACE_COLORS[index % len(_TRACE_COLORS)]

        def point(position: list[float]) -> tuple[float, float]:
            return left + (position[0] - bounds["x"]) * scale, top + (position[1] - bounds["y"]) * scale

        def disk(center: tuple[float, float], diameter: float, fill: str) -> None:
            x, y = center
            radius = diameter * scale / 2
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)

        title = f'{layer["name"]}  |  {len(layer["tracks"])} tracks  |  {len(layer["vias"])} vias'
        draw.text((120, top - 54), title, font=ImageFont.load_default(size=33), fill=color)
        for outline in data["outlines"]:
            draw.polygon([point(p) for p in outline["points"]], fill="#172d39", outline="#567380", width=2)
            for hole in outline["holes"]:
                draw.polygon([point(p) for p in hole], fill="#101b25", outline="#567380", width=2)
        for track in layer["tracks"]:
            points = [point(p) for p in _track_points(track)]
            draw.line(points, fill=color, width=max(1, round(track["width"] * scale)), joint="curve")
            for end in (points[0], points[-1]):
                disk(end, track["width"], color)
        for position, diameter, drill in layer["vias"]:
            disk(point(position), diameter, "#edf6f8")
            disk(point(position), drill, "#172d39")
        stats.append({"layer": layer["name"], "tracks": len(layer["tracks"]), "vias": len(layer["vias"])})
    image.save(output, format="PNG")
    return stats


def render_routing_png(
    source: str | Path, output: str | Path, *, kicad_python_path: str | Path | None = None,
    timeout: float = 120, overwrite: bool = False,
) -> dict[str, Any]:
    """Render the routed layers and verify that the source bytes stayed unchanged."""
    board = Path(source).resolve()
    destination = Path(output).resolve()
    if not board.is_file() or board.suffix.lower() != ".kicad_pcb" or destination.suffix.lower() != ".png":
        raise ValueError("Provide an existing .kicad_pcb source and a .png output.")
    if destination.exists() and not overwrite:
        raise FileExistsError(f"Output exists: {destination}")
    hashes = _source_hashes(board)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cw-routing-", dir=destination.parent) as directory:
        folder = Path(directory)
        staged_board = _copy_isolated_board(board, folder)
        if _source_hashes(staged_board) != hashes:
            raise RuntimeError("Board or its project settings changed while staging the render.")
        data = _run_native_polygon(staged_board, kicad_python_path, timeout, routing=True)
        staging = folder / "routing.png"
        stats = _draw_routing(data, staging)
        if _source_hashes(board) != hashes:
            raise RuntimeError("Board or its project settings changed during the render.")
        _publish_staged_file(staging, destination, overwrite=overwrite)
    return {"status": "ok", "path": str(destination), "input_sha256": hashes, "layers": stats}
