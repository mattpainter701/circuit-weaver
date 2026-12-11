"""Create a small real board from a JSON layout: parts at given positions, optional tracks.

Executed by the native KiCad interpreter, never imported by the application.

    python make_layout_pcb.py <footprint-root> <output.kicad_pcb> <layout.json>

Layout keys: ``origin`` [x, y], ``size`` [w, h], ``parts`` (``ref``, ``footprint``,
``nets`` by pad order, ``at`` [x, y] board-relative, optional ``rotation`` and
``locked``) and ``tracks`` (``net``, ``from``, ``to``, optional ``layer`` and
``width``), all in millimetres.
"""

import json
import sys
from pathlib import Path

import pcbnew

root, output = Path(sys.argv[1]), Path(sys.argv[2])
layout = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
ox, oy = layout.get("origin", [100, 70])
width, height = layout["size"]


def point(x, y):
    return pcbnew.VECTOR2I(pcbnew.FromMM(ox + x), pcbnew.FromMM(oy + y))


board = pcbnew.BOARD()
corners = [(0, 0), (width, 0), (width, height), (0, height)]
for index, start in enumerate(corners):
    edge = pcbnew.PCB_SHAPE(board)
    edge.SetShape(pcbnew.SHAPE_T_SEGMENT)
    edge.SetStart(point(*start))
    edge.SetEnd(point(*corners[(index + 1) % 4]))
    edge.SetLayer(pcbnew.Edge_Cuts)
    edge.SetWidth(pcbnew.FromMM(0.05))
    board.Add(edge)

nets = {}


def net(name):
    if name not in nets:
        nets[name] = pcbnew.NETINFO_ITEM(board, name)
        board.Add(nets[name])
    return nets[name]


for part in layout["parts"]:
    library, name = part["footprint"].split(":")
    footprint = pcbnew.FootprintLoad(str(root / f"{library}.pretty"), name)
    if footprint is None:
        raise RuntimeError(f"Missing test footprint: {part['footprint']}")
    board.Add(footprint)
    footprint.SetReference(part["ref"])
    footprint.SetPosition(point(*part["at"]))
    footprint.SetOrientationDegrees(part.get("rotation", 0))
    footprint.SetLocked(bool(part.get("locked", True)))
    for pad in footprint.Pads():
        if pad.GetNumber().isdigit() and 0 < int(pad.GetNumber()) <= len(part["nets"]):
            name = part["nets"][int(pad.GetNumber()) - 1]
            if name:
                pad.SetNet(net(name))

for row in layout.get("tracks", []):
    track = pcbnew.PCB_TRACK(board)
    track.SetStart(point(*row["from"]))
    track.SetEnd(point(*row["to"]))
    track.SetWidth(pcbnew.FromMM(row.get("width", 0.25)))
    track.SetLayer(board.GetLayerID(row.get("layer", "F.Cu")))
    track.SetNet(net(row["net"]))
    board.Add(track)

output.parent.mkdir(parents=True, exist_ok=True)
assert pcbnew.SaveBoard(str(output), board)
print(json.dumps({"board": str(output), "version": pcbnew.Version()}))
