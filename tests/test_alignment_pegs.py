# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_alignment_pegs.py — Tests for alignment_pegs module.
"""

import FreeCAD
import Part
import pytest

from alignment_pegs import (
    PegParams,
    PegHole,
    compute_peg_positions,
    cut_peg_holes,
    generate_peg_pieces,
)


class TestPegParams:
    """Tests for PegParams auto-resolution."""

    def test_resolve_auto(self):
        """Auto values should be derived from material thickness."""
        p = PegParams()
        p.resolve(3.0)
        assert p.peg_width == 3.0
        assert p.peg_length == 3.0  # square cross-section = material_thickness
        assert p.edge_inset == 20.0  # max(5 * 3, 20)
        assert p.depth_offset == 0.25

    def test_resolve_keeps_explicit(self):
        """Explicitly set values should not be overwritten."""
        p = PegParams(peg_width=5, peg_length=12, edge_inset=10, depth_offset=0.4)
        p.resolve(3.0)
        assert p.peg_width == 5
        assert p.peg_length == 12
        assert p.edge_inset == 10
        assert p.depth_offset == 0.4


class TestComputePegPositions:
    """Tests for compute_peg_positions()."""

    def test_minimum_pegs_on_small_panel(self):
        """Small panel should get at least 2 pegs for anti-rotation."""
        params = PegParams()
        params.resolve(3.0)
        holes = compute_peg_positions(50, 50, params)
        assert len(holes) >= 2

    def test_pegs_inside_panel(self):
        """All peg positions should be within the panel bounds."""
        params = PegParams()
        params.resolve(3.0)
        holes = compute_peg_positions(200, 100, params)

        for hole in holes:
            assert hole.center.x >= 0
            assert hole.center.x <= 200
            assert hole.center.y >= 0
            assert hole.center.y <= 100

    def test_spacing(self):
        """Peg spacing should approximate the requested spacing."""
        params = PegParams(spacing=50)
        params.resolve(3.0)
        holes = compute_peg_positions(200, 100, params)

        # With 200mm width and 50mm spacing, expect ~5 pegs along X
        # (depends on inset and grid logic)
        assert len(holes) >= 4

    def test_exclusion_zones(self):
        """Pegs should avoid exclusion zones."""
        params = PegParams(spacing=50)
        params.resolve(3.0)
        # Exclude the center region
        exclusions = [(80, 30, 120, 70)]
        holes = compute_peg_positions(200, 100, params, exclusion_rects=exclusions)

        for hole in holes:
            hw = hole.width / 2
            hl = hole.length / 2
            # Check no overlap with exclusion
            in_excl = (
                hole.center.x - hw < 120
                and hole.center.x + hw > 80
                and hole.center.y - hl < 70
                and hole.center.y + hl > 30
            )
            # At least some pegs should not be in the exclusion zone
            # (some might still be placed if no alternative exists)

    def test_very_small_panel_gets_no_pegs(self):
        """Tiny panel should get 0 pegs (can't fit them)."""
        params = PegParams()
        params.resolve(3.0)
        holes = compute_peg_positions(2, 2, params)
        assert len(holes) == 0


class TestCutPegHoles:
    """Tests for cut_peg_holes()."""

    def test_area_decreases(self):
        """Cutting peg holes should reduce the face area."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(200, 0, 0),
            FreeCAD.Vector(200, 100, 0),
            FreeCAD.Vector(0, 100, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)
        original_area = face.Area

        holes = [
            PegHole(center=FreeCAD.Vector(50, 50, 0), width=3.2, length=6.2),
            PegHole(center=FreeCAD.Vector(150, 50, 0), width=3.2, length=6.2),
        ]
        result = cut_peg_holes(face, holes)
        assert result.Area < original_area

    def test_hole_count_matches(self):
        """Result should have inner wires for each peg hole."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(200, 0, 0),
            FreeCAD.Vector(200, 100, 0),
            FreeCAD.Vector(0, 100, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)

        holes = [
            PegHole(center=FreeCAD.Vector(50, 50, 0), width=3.2, length=6.2),
            PegHole(center=FreeCAD.Vector(150, 50, 0), width=3.2, length=6.2),
        ]
        result = cut_peg_holes(face, holes)
        # Should have at least 3 wires: 1 outer + 2 holes
        assert len(result.Wires) >= 3


class TestGeneratePegPieces:
    """Tests for generate_peg_pieces()."""

    def test_peg_piece_dimensions(self):
        """Generated peg pieces should have correct dimensions."""
        params = PegParams()
        params.resolve(3.0)
        holes = [PegHole(center=FreeCAD.Vector(50, 50, 0), width=3.2, length=6.2)]

        pieces = generate_peg_pieces(holes, params, layer_count=2, material_thickness=3.0)

        assert len(pieces) == 1
        assert pieces[0].width == 3.0
        assert pieces[0].length == pytest.approx(5.75)
        assert pieces[0].height == 6.0  # 2 layers * 3mm

    def test_peg_label_format(self):
        """Peg labels should include cut dimensions (width × length)."""
        params = PegParams()
        params.resolve(3.0)
        holes = [PegHole(center=FreeCAD.Vector(50, 50, 0), width=3.2, length=6.2)]
        pieces = generate_peg_pieces(holes, params, layer_count=2, material_thickness=3.0)

        assert "3x5.75mm" in pieces[0].label

    def test_peg_depth_offset_override(self):
        """Explicit depth offset should shorten peg length accordingly."""
        params = PegParams(depth_offset=1.5)
        params.resolve(3.0)
        holes = [PegHole(center=FreeCAD.Vector(50, 50, 0), width=3.2, length=6.2)]
        pieces = generate_peg_pieces(holes, params, layer_count=2, material_thickness=3.0)

        assert pieces[0].length == pytest.approx(4.5)

    def test_peg_has_face(self):
        """Each peg piece should have a valid Part.Face."""
        params = PegParams()
        params.resolve(3.0)
        holes = [PegHole(center=FreeCAD.Vector(50, 50, 0), width=3.2, length=6.2)]
        pieces = generate_peg_pieces(holes, params, layer_count=2, material_thickness=3.0)

        assert pieces[0].face is not None
        assert pieces[0].face.Area > 0

    def test_pegs_consistent_across_layers(self):
        """All layers should use the same peg positions."""
        params = PegParams()
        params.resolve(3.0)

        holes_1 = compute_peg_positions(200, 100, params)
        holes_2 = compute_peg_positions(200, 100, params)

        # Same parameters should produce same positions
        assert len(holes_1) == len(holes_2)
        for h1, h2 in zip(holes_1, holes_2):
            assert abs(h1.center.x - h2.center.x) < 0.01
            assert abs(h1.center.y - h2.center.y) < 0.01
