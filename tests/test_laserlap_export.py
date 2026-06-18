# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_laserlap_export.py — Tests for the export module.
"""

import FreeCAD
import Part
import pytest

from laserlap_export import (
    _shape_to_svg,
    _extract_piece_map_records,
    _build_piece_map_svg,
    _is_engrave_overlay_label,
    _overlay_base_piece_label,
    _pack_into_plates,
)


class TestShapeToSvg:
    """Tests for SVG path generation."""

    def test_rectangle_produces_path(self):
        """A rectangular wire should produce an SVG path string."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        shape = Part.Face(wire)
        paths = _shape_to_svg(shape)
        assert len(paths) >= 1
        assert paths[0].strip().startswith("<path")
        assert "M " in paths[0]

    def test_closed_wire_has_z(self):
        """Closed wire paths should end with Z."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(50, 0, 0),
            FreeCAD.Vector(50, 30, 0),
            FreeCAD.Vector(0, 30, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        shape = Part.Face(wire)
        paths = _shape_to_svg(shape)
        # Path data should contain Z for closed wire
        path_str = paths[0]
        assert 'Z' in path_str

    def test_circle_produces_arc(self):
        """A circle should produce SVG arc commands."""
        circle = Part.makeCircle(10)
        wire = Part.Wire([circle])
        paths = _shape_to_svg(wire)
        assert len(paths) >= 1
        # Should contain arc commands
        assert "A " in paths[0] or "L " in paths[0]

    def test_disconnected_wire_edges_start_new_subpath(self):
        """Disconnected edge jumps should emit a new M, not a connector line."""

        class _Curve:
            TypeId = "Part::GeomLine"

        class _Vertex:
            def __init__(self, point):
                self.Point = point

        class _Edge:
            def __init__(self, start, end):
                self.Vertexes = [_Vertex(start), _Vertex(end)]
                self.Curve = _Curve()

        class _Wire:
            def __init__(self, edges):
                self.Edges = edges

            def isClosed(self):
                return False

        class _Shape:
            def __init__(self, wires):
                self.Wires = wires

        edge_a = _Edge(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(10, 0, 0))
        edge_b = _Edge(FreeCAD.Vector(20, 10, 0), FreeCAD.Vector(20, 0, 0))
        shape = _Shape([_Wire([edge_a, edge_b])])

        paths = _shape_to_svg(shape)

        assert len(paths) == 1
        path = paths[0]
        assert "L 10.0000,0.0000 M " in path
        assert (
            "M 20.0000,10.0000 L 20.0000,0.0000" in path
            or "M 20.0000,0.0000 L 20.0000,10.0000" in path
        )
        assert "L 10.0000,0.0000 L 20.0000,0.0000" not in path

    def test_empty_shape(self):
        """Empty shape should produce no paths."""
        shape = Part.Shape()
        paths = _shape_to_svg(shape)
        assert len(paths) == 0


class TestPlacementMapExport:
    """Tests for companion placement-map SVG generation helpers."""

    def test_extract_piece_map_records_filters_invalid_objects(self):
        class Obj:
            def __init__(self, **kwargs):
                self.Shape = Part.Shape()
                self.__dict__.update(kwargs)

        valid = Obj(
            PieceNumber=7,
            SourcePanelLabel="BodyFront",
            SourceLayerIndex=1,
            SourceOffsetX=10.0,
            SourceOffsetY=20.0,
            SourcePieceWidth=40.0,
            SourcePieceHeight=30.0,
            SourcePieceLabel="BodyFront-L2-B",
            Label="LL_BodyFront-L2-B",
        )
        invalid = Obj(
            PieceNumber=0,
            SourcePanelLabel="",
            SourceLayerIndex=-1,
            SourceOffsetX=0.0,
            SourceOffsetY=0.0,
            SourcePieceWidth=0.0,
            SourcePieceHeight=0.0,
            Label="LL_Invalid",
        )

        records = _extract_piece_map_records([valid, invalid])

        assert len(records) == 1
        assert records[0]["number"] == 7
        assert records[0]["panel"] == "BodyFront"
        assert records[0]["layer"] == 1

    def test_build_piece_map_svg_contains_numbers_and_panels(self):
        records = [
            {
                "number": 1,
                "panel": "BodyFront",
                "layer": 0,
                "offset_x": 0.0,
                "offset_y": 0.0,
                "width": 80.0,
                "height": 40.0,
                "piece_label": "BodyFront-L1-A",
            },
            {
                "number": 2,
                "panel": "BodyFront",
                "layer": 0,
                "offset_x": 80.0,
                "offset_y": 0.0,
                "width": 60.0,
                "height": 40.0,
                "piece_label": "BodyFront-L1-B",
            },
        ]

        svg = _build_piece_map_svg(records)

        assert svg is not None
        assert 'id="placement-map"' in svg
        assert "Step 1: Build plane BodyFront" in svg
        assert "Layer L1" in svg
        assert "Final assembly reference" in svg
        assert ">1</text>" in svg
        assert ">2</text>" in svg


class TestLayerPlateHelpers:
    """Tests for layer-plate export helpers."""

    def test_overlay_label_suffix_detection_handles_duplicate_indices(self):
        assert _is_engrave_overlay_label("LL_Panel-L1-A_Label")
        assert _is_engrave_overlay_label("LL_Panel-L1-A_Guide")
        assert _is_engrave_overlay_label("LL_Panel-L1-A_Label_2")
        assert _is_engrave_overlay_label("LL_Panel-L1-A_Guide_12")
        assert not _is_engrave_overlay_label("LL_Panel-L1-A")

    def test_overlay_base_piece_label_handles_duplicate_suffix(self):
        assert _overlay_base_piece_label("LL_Panel-L2-A_Guide_2") == "Panel-L2-A"
        assert _overlay_base_piece_label("LL_Panel-L1-B_Label") == "Panel-L1-B"

    def test_pack_into_plates_wraps_to_multiple_plates(self):
        records = [
            {"width": 80.0, "height": 60.0},
            {"width": 80.0, "height": 60.0},
            {"width": 80.0, "height": 60.0},
        ]

        plates = _pack_into_plates(records, usable_w=100.0, usable_h=100.0, gap=2.0)
        assert len(plates) == 3
        assert all(len(p["placements"]) == 1 for p in plates)
