"""Unit tests for the stdlib-only KiCad geometry worker."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

MODULE_PATH = Path(__file__).parents[1] / "src/circuit_weaver/_preflight_geometry.py"
spec = importlib.util.spec_from_file_location("preflight_geometry", MODULE_PATH)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class Point:
    def __init__(self, x, y):
        self.x, self.y = x, y


class Layers:
    def __init__(self, values):
        self.values = set(values)

    def Contains(self, layer):
        return layer in self.values

    def Seq(self):
        return iter(self.values)


class FakePcbnew:
    Edge_Cuts = 44
    F_Paste, B_Paste = 1, 2
    PAD_ATTRIB_NPTH = 4
    PCB_VIA_T = 3
    SHAPE_T_SEGMENT, SHAPE_T_RECT, SHAPE_T_ARC = 0, 1, 2

    @staticmethod
    def ToMM(value):
        return value / 1_000_000

    @staticmethod
    def GetLayerName(layer):
        return {0: "F.Cu", 31: "B.Cu"}.get(layer, str(layer))


class Pad:
    def __init__(self, number, pos, drill=(0, 0), attr=0, layers=(1,), net=""):
        self.number, self.pos, self.drill = number, pos, drill
        self.attr, self.layers, self.net = attr, layers, net

    def GetNumber(self):
        return self.number

    def GetPosition(self):
        return self.pos

    def GetNetname(self):
        return self.net

    def GetLayerSet(self):
        return Layers(self.layers)

    def GetDrillSize(self):
        return Point(*self.drill)

    def GetAttribute(self):
        return self.attr

    def GetOrientationDegrees(self):
        return 30


class Footprint:
    def __init__(self, ref, pads, dnp=False):
        self.ref, self.pads, self.dnp = ref, pads, dnp

    def GetReference(self):
        return self.ref

    def GetValue(self):
        return "1uF"

    def IsDNP(self):
        return self.dnp

    def Pads(self):
        return self.pads


class Track:
    def __init__(self, net, layer, length, via=False):
        self.net, self.layer, self.length, self.via = net, layer, length, via

    def GetNetname(self):
        return self.net

    def GetLayer(self):
        return self.layer

    def Type(self):
        return 3 if self.via else 0

    def GetLength(self):
        return self.length

    def GetDrillValue(self):
        return 300_000

    def GetPosition(self):
        return Point(9_000_000, 8_000_000)


class Board:
    def __init__(self):
        self.fp = [
            Footprint("J1", [Pad("1", Point(1_000_000, 2_000_000), (800_000, 1_200_000), layers=(1,), net="USB")]),
            Footprint(
                "R1",
                [Pad("1", Point(3_000_000, 4_000_000), layers=(2,)), Pad("", Point(5_000_000, 6_000_000), layers=())],
                True,
            ),
        ]
        self.tracks = [Track("USB", 0, 10_000_000), Track("USB", 31, 2_000_000), Track("USB", 0, 0, via=True)]

    def GetFootprints(self):
        return self.fp

    def GetTracks(self):
        return self.tracks

    def GetDrawings(self):
        return []

    def GetCopperLayerCount(self):
        return 4

    def GetLayerName(self, layer):
        return {0: "F.Cu", 31: "B.Cu"}.get(layer, str(layer))

    def GetDesignSettings(self):
        return SimpleNamespace(GetBoardThickness=lambda: 1_600_000)


def test_collect_keeps_repeated_and_unnumbered_pads_and_dnp_paste():
    result = worker.collect(Board(), FakePcbnew)
    assert result["layers"] == 4
    assert result["thickness"] == 1.6
    assert [p["pin"] for p in result["pads"]] == ["1", "1", ""]
    assert result["pads"][0]["value"] == "1uF"
    assert result["paste"] == [
        {"ref": "J1", "dnp": False, "top": 1, "bottom": 0},
        {"ref": "R1", "dnp": True, "top": 0, "bottom": 1},
    ]
    slot = result["drills"][0]
    assert (slot["width"], slot["length"], slot["angle"]) == (0.8, 1.2, 120)
    route = result["routes"][0]
    assert route == {"net": "USB", "length": 12, "vias": 1, "layers": ["B.Cu", "F.Cu"]}
    assert result["drills"][1]["ref"] == "via"


def test_vertical_slot_axis_adds_quarter_turn_and_normalizes_angle():
    class RotatedPad(Pad):
        def GetOrientationDegrees(self):
            return 100

    class RotatedFootprint(Footprint):
        def __init__(self):
            super().__init__("J2", [RotatedPad("A", Point(0, 0), (700_000, 1_500_000), layers=())])

    board = Board()
    board.fp = [RotatedFootprint()]
    board.tracks = []
    result = worker.collect(board, FakePcbnew)
    assert result["drills"][0]["angle"] == 10


def test_profile_reports_unknown_edge_geometry_without_losing_known_rows():
    class Drawing:
        def GetLayer(self):
            return 44

        def GetClass(self):
            return "PCB_SHAPE"

        def GetShape(self):
            return 99

    board = Board()
    board.GetDrawings = lambda: [Drawing()]
    result = worker.collect(board, FakePcbnew)
    assert result["profile"] == []
    assert "unsupported Edge.Cuts shape 99" in result["profile_error"]


def test_profile_preserves_segment_and_arc_midpoint():
    class Drawing:
        def __init__(self, shape):
            self.shape = shape

        def GetLayer(self):
            return 44

        def GetClass(self):
            return "PCB_SHAPE"

        def GetShape(self):
            return self.shape

        def GetStart(self):
            return Point(1_000_000, 2_000_000)

        def GetEnd(self):
            return Point(4_000_000, 5_000_000)

        def GetArcMid(self):
            return Point(2_500_000, 1_000_000)

    FakePcbnew.SHAPE_T_SEGMENT = 0
    FakePcbnew.SHAPE_T_RECT = 1
    FakePcbnew.SHAPE_T_ARC = 2
    board = Board()
    board.GetDrawings = lambda: [Drawing(0), Drawing(2)]
    result = worker.collect(board, FakePcbnew)
    assert result["profile"] == [
        {"start": [1, 2], "end": [4, 5], "mid": None},
        {"start": [1, 2], "end": [4, 5], "mid": [2.5, 1]},
    ]
    assert "profile_error" not in result


def test_value_only_dnp_requires_native_flag():
    import pytest

    board = Board()
    board.fp[0].GetValue = lambda: "DNP 10k"
    with pytest.raises(ValueError, match="native KiCad DNP"):
        worker.collect(board, FakePcbnew)
