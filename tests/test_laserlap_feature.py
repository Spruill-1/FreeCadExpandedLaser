# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_laserlap_feature.py — Focused tests for LaserLap feature helpers.
"""

import FreeCAD
import Part

from laserlap_feature import (
    _assign_peg_holes_to_subpanels,
    _build_preview_nominal_brep_map,
    _compute_pegs_for_split_regions,
    _create_output_objects,
    _number_placement_profile,
    _peg_hole_clear_of_tile_edges,
    _peg_hole_fits_face,
    _piece_number_candidate_positions,
    _resolve_number_placement_mode,
    _shape_from_wires,
)
from alignment_pegs import PegHole, PegParams
from panel_splitter import SplitLine


class _Dummy:
    pass


class TestNumberPlacementMode:
    """Tests for numeric-label placement mode helpers."""

    def test_resolve_defaults_to_fast(self):
        obj = _Dummy()
        assert _resolve_number_placement_mode(obj) == "fast"

    def test_resolve_accepts_supported_modes(self):
        obj = _Dummy()

        obj.NumberPlacementMode = "Fast"
        assert _resolve_number_placement_mode(obj) == "fast"

        obj.NumberPlacementMode = "Balanced"
        assert _resolve_number_placement_mode(obj) == "balanced"

        obj.NumberPlacementMode = "Precise"
        assert _resolve_number_placement_mode(obj) == "precise"

    def test_fast_profile_uses_smaller_search_budget(self):
        fast = _number_placement_profile("fast")
        precise = _number_placement_profile("precise")

        assert fast["check_boundary_clearance"] is False
        assert len(fast["scales"]) < len(precise["scales"])
        assert fast["max_candidates"] < precise["max_candidates"] if precise["max_candidates"] else True


class TestNumberCandidateBudget:
    """Tests for candidate-generation budget capping."""

    def test_candidate_cap_is_honored(self):
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(120, 0, 0),
            FreeCAD.Vector(120, 80, 0),
            FreeCAD.Vector(0, 80, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)

        capped = _piece_number_candidate_positions(face, margin=2.0, max_candidates=10)
        uncapped = _piece_number_candidate_positions(face, margin=2.0, max_candidates=None)

        assert len(capped) <= 10
        assert len(uncapped) >= len(capped)


class TestOutputLayoutGrouping:
    """Tests for output-object grouping in the document tree."""

    def test_outputs_fold_under_layout_parent(self, fresh_doc):
        parent = fresh_doc.addObject("App::FeaturePython", "LaserLapTest")
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(50, 0, 0),
            FreeCAD.Vector(50, 30, 0),
            FreeCAD.Vector(0, 30, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)

        _create_output_objects(
            parent,
            [("PanelA-L1-A", face)],
            [],
            [],
            generate_all_pegs=True,
            piece_gap=2.0,
        )

        layout_group = fresh_doc.getObject("LL_OutputLayout")
        assert layout_group is not None
        children = list(getattr(layout_group, "Group", []) or [])
        assert children

        child_names = {obj.Name for obj in children}
        loose_ll = [
            obj for obj in fresh_doc.Objects
            if str(getattr(obj, "Label", "") or "").startswith("LL_")
            and str(getattr(obj, "Label", "") or "") != "LL_OutputLayout"
        ]
        assert all(obj.Name in child_names for obj in loose_ll)

    def test_output_piece_stores_nominal_shape_for_preview(self, fresh_doc):
        parent = fresh_doc.addObject("App::FeaturePython", "LaserLapTest")
        nominal_wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(50, 0, 0),
            FreeCAD.Vector(50, 30, 0),
            FreeCAD.Vector(0, 30, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        kerfed_wire = Part.makePolygon([
            FreeCAD.Vector(-0.1, -0.1, 0),
            FreeCAD.Vector(50.1, -0.1, 0),
            FreeCAD.Vector(50.1, 30.1, 0),
            FreeCAD.Vector(-0.1, 30.1, 0),
            FreeCAD.Vector(-0.1, -0.1, 0),
        ])
        nominal_face = Part.Face(nominal_wire)
        kerfed_face = Part.Face(kerfed_wire)
        nominal_brep = nominal_face.exportBrepToString()
        output_records = [{
            "label": "PanelA-L1-A",
            "face": kerfed_face,
            "nominal_brep": nominal_brep,
            "panel_label": "PanelA",
            "source_body_name": "BodyPanelA",
            "layer_index": 0,
            "piece_letter": "A",
            "piece_number": 1,
            "offset_x": 0.0,
            "offset_y": 0.0,
            "piece_width": 50.0,
            "piece_height": 30.0,
        }]

        preview_map = _build_preview_nominal_brep_map(output_records)
        assert preview_map.get("PanelA-L1-A") == nominal_brep
        mapped_shape = Part.Shape()
        mapped_shape.importBrepFromString(preview_map["PanelA-L1-A"])
        assert abs(float(mapped_shape.Area) - float(nominal_face.Area)) < 1e-6

        _create_output_objects(
            parent,
            output_records,
            [],
            [],
            generate_all_pegs=True,
            piece_gap=2.0,
        )

        piece = next(
            (
                obj for obj in fresh_doc.Objects
                if hasattr(obj, "SourcePieceLabel")
                and str(getattr(obj, "SourcePieceLabel", "")) == "PanelA-L1-A"
            ),
            None,
        )
        assert piece is not None
        assert abs(float(piece.Shape.Area) - float(kerfed_face.Area)) < 1e-6
        assert hasattr(piece, "SourceBodyName")
        assert str(getattr(piece, "SourceBodyName", "") or "") == "BodyPanelA"


class TestPegHoleContainment:
    """Tests for peg-hole containment filtering on final sub-panel faces."""

    def test_peg_hole_must_be_fully_inside_face(self):
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 60, 0),
            FreeCAD.Vector(0, 60, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)

        inside = PegHole(center=FreeCAD.Vector(50, 30, 0), width=4.0, length=6.0)
        crossing = PegHole(center=FreeCAD.Vector(1.0, 30, 0), width=4.0, length=6.0)
        near_edge = PegHole(center=FreeCAD.Vector(3.0, 30, 0), width=4.0, length=6.0)

        assert _peg_hole_fits_face(face, inside)
        assert not _peg_hole_fits_face(face, crossing)
        assert _peg_hole_fits_face(face, near_edge)
        assert not _peg_hole_fits_face(face, near_edge, boundary_margin=1.2)

    def test_peg_hole_clears_global_tile_edges(self):
        left_tile = Part.Face(Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(50, 0, 0),
            FreeCAD.Vector(50, 40, 0),
            FreeCAD.Vector(0, 40, 0),
            FreeCAD.Vector(0, 0, 0),
        ]))
        right_tile = Part.Face(Part.makePolygon([
            FreeCAD.Vector(50, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 40, 0),
            FreeCAD.Vector(50, 40, 0),
            FreeCAD.Vector(50, 0, 0),
        ]))
        tile_edge_shape = _shape_from_wires([
            left_tile.OuterWire,
            right_tile.OuterWire,
        ])

        near_seam = PegHole(center=FreeCAD.Vector(52.0, 20.0, 0), width=2.0, length=2.0)
        far_from_seam = PegHole(center=FreeCAD.Vector(25.0, 20.0, 0), width=2.0, length=2.0)

        assert not _peg_hole_clear_of_tile_edges(near_seam, tile_edge_shape, 3.0)
        assert _peg_hole_clear_of_tile_edges(far_from_seam, tile_edge_shape, 3.0)


class TestPegPlanningSpacing:
    """Tests for peg planning seam-clearance and spacing guards."""

    def test_pegs_clear_all_layer_seams_and_spacing(self):
        panel = _Dummy()
        panel.width = 360.0
        panel.height = 180.0

        params = PegParams(
            peg_width=2.0,
            peg_length=2.0,
            clearance=0.1,
            spacing=60.0,
            edge_inset=20.0,
            min_pegs=2,
            depth_offset=0.25,
        )
        params.resolve(2.0)

        splits_by_layer = {
            0: [
                SplitLine(position=120.0, axis="x"),
                SplitLine(position=240.0, axis="x"),
                SplitLine(position=90.0, axis="y"),
            ],
            1: [
                SplitLine(position=180.0, axis="x"),
                SplitLine(position=60.0, axis="y"),
                SplitLine(position=120.0, axis="y"),
            ],
        }

        holes = _compute_pegs_for_split_regions(panel, splits_by_layer, params)
        assert holes

        seam_buffer = max(0.25, float(params.clearance) + 0.25)
        min_spacing = max(
            6.0,
            min(25.0, float(params.spacing) * 0.35),
            max(float(params.peg_width), float(params.peg_length)) * 4.0,
        )
        x_seams = {120.0, 180.0, 240.0}
        y_seams = {60.0, 90.0, 120.0}

        for hole in holes:
            half_w = float(hole.width) * 0.5
            half_l = float(hole.length) * 0.5
            for x in x_seams:
                assert abs(float(hole.center.x) - x) >= (half_w + seam_buffer) - 1e-6
            for y in y_seams:
                assert abs(float(hole.center.y) - y) >= (half_l + seam_buffer) - 1e-6

        for i in range(len(holes)):
            for j in range(i + 1, len(holes)):
                dx = float(holes[i].center.x) - float(holes[j].center.x)
                dy = float(holes[i].center.y) - float(holes[j].center.y)
                assert (dx * dx + dy * dy) >= (min_spacing * min_spacing) - 1e-6

    def test_pegs_respect_safe_boundary_from_all_tile_edges(self):
        panel = _Dummy()
        panel.width = 360.0
        panel.height = 180.0

        params = PegParams(
            peg_width=2.0,
            peg_length=2.0,
            clearance=0.1,
            spacing=60.0,
            edge_inset=0.0,
            min_pegs=2,
            depth_offset=0.25,
        )
        params.resolve(2.0)

        splits_by_layer = {
            0: [
                SplitLine(position=120.0, axis="x"),
                SplitLine(position=240.0, axis="x"),
                SplitLine(position=90.0, axis="y"),
            ],
            1: [
                SplitLine(position=180.0, axis="x"),
                SplitLine(position=60.0, axis="y"),
                SplitLine(position=120.0, axis="y"),
            ],
        }

        safe_boundary = 5.0
        holes = _compute_pegs_for_split_regions(
            panel, splits_by_layer, params, tile_edge_margin=safe_boundary
        )
        assert holes

        x_seams = {120.0, 180.0, 240.0}
        y_seams = {60.0, 90.0, 120.0}

        for hole in holes:
            cx = float(hole.center.x)
            cy = float(hole.center.y)
            half_w = float(hole.width) * 0.5
            half_l = float(hole.length) * 0.5
            for x in x_seams:
                assert abs(cx - x) >= (half_w + safe_boundary) - 1e-6
            for y in y_seams:
                assert abs(cy - y) >= (half_l + safe_boundary) - 1e-6
            assert (cx - half_w) >= safe_boundary - 1e-6
            assert (cy - half_l) >= safe_boundary - 1e-6
            assert (panel.width - (cx + half_w)) >= safe_boundary - 1e-6
            assert (panel.height - (cy + half_l)) >= safe_boundary - 1e-6


class TestPegHoleAssignment:
    """Tests for assigning peg holes to subpanels without overlap leakage."""

    def test_assigns_each_hole_to_single_matching_subpanel(self):
        left = Part.Face(Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(40, 0, 0),
            FreeCAD.Vector(40, 30, 0),
            FreeCAD.Vector(0, 30, 0),
            FreeCAD.Vector(0, 0, 0),
        ]))
        right = Part.Face(Part.makePolygon([
            FreeCAD.Vector(40, 0, 0),
            FreeCAD.Vector(80, 0, 0),
            FreeCAD.Vector(80, 30, 0),
            FreeCAD.Vector(40, 30, 0),
            FreeCAD.Vector(40, 0, 0),
        ]))

        holes = [
            PegHole(center=FreeCAD.Vector(20, 15, 0), width=4.0, length=4.0),
            PegHole(center=FreeCAD.Vector(60, 15, 0), width=4.0, length=4.0),
        ]

        assigned, ambiguous = _assign_peg_holes_to_subpanels(
            [left, right], holes, safe_boundary=0.5
        )

        assert ambiguous == 0
        assert len(assigned[0]) == 1
        assert len(assigned[1]) == 1
        assert float(assigned[0][0].center.x) == 20.0
        assert float(assigned[1][0].center.x) == 60.0

    def test_skips_ambiguous_hole_that_fits_multiple_subpanels(self):
        left = Part.Face(Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(70, 0, 0),
            FreeCAD.Vector(70, 30, 0),
            FreeCAD.Vector(0, 30, 0),
            FreeCAD.Vector(0, 0, 0),
        ]))
        right = Part.Face(Part.makePolygon([
            FreeCAD.Vector(30, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 30, 0),
            FreeCAD.Vector(30, 30, 0),
            FreeCAD.Vector(30, 0, 0),
        ]))

        ambiguous_hole = PegHole(center=FreeCAD.Vector(50, 15, 0), width=4.0, length=4.0)

        assigned, ambiguous = _assign_peg_holes_to_subpanels(
            [left, right], [ambiguous_hole], safe_boundary=0.5
        )

        assert ambiguous == 1
        assert assigned[0] == []
        assert assigned[1] == []
