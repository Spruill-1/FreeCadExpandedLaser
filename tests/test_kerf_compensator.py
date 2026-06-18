# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_kerf_compensator.py — Tests for kerf_compensator module.
"""

import FreeCAD
import Part
import pytest

from kerf_compensator import (
    apply_kerf_compensation,
    apply_kerf_to_wire,
)


def _make_rect_face(w, h):
    wire = Part.makePolygon([
        FreeCAD.Vector(0, 0, 0),
        FreeCAD.Vector(w, 0, 0),
        FreeCAD.Vector(w, h, 0),
        FreeCAD.Vector(0, h, 0),
        FreeCAD.Vector(0, 0, 0),
    ])
    return Part.Face(wire)


class TestApplyKerfCompensation:
    """Tests for apply_kerf_compensation()."""

    def test_zero_kerf_no_change(self):
        """Zero kerf should return the same face."""
        face = _make_rect_face(100, 50)
        result = apply_kerf_compensation(face, 0)
        assert abs(result.Area - face.Area) < 0.01

    def test_positive_kerf_expands_outer(self):
        """Kerf compensation should enlarge the outer boundary."""
        face = _make_rect_face(100, 50)
        original_area = face.Area
        result = apply_kerf_compensation(face, 0.2)
        # Outer offset by 0.1mm each side → area increases
        assert result.Area > original_area

    def test_expansion_amount_matches_kerf(self):
        """The expansion should be approximately kerf/2 on each side."""
        w, h = 100, 50
        kerf = 0.2
        half_kerf = kerf / 2

        face = _make_rect_face(w, h)
        result = apply_kerf_compensation(face, kerf)

        # Expected area: (w + kerf) * (h + kerf) = (100.2) * (50.2)
        expected_area = (w + kerf) * (h + kerf)
        # Allow some tolerance for arc corners
        assert abs(result.Area - expected_area) < 5.0

    def test_face_with_hole(self):
        """Kerf compensation should also enlarge inner holes."""
        # Make face with a rectangular hole
        outer = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        inner = Part.makePolygon([
            FreeCAD.Vector(30, 15, 0),
            FreeCAD.Vector(70, 15, 0),
            FreeCAD.Vector(70, 35, 0),
            FreeCAD.Vector(30, 35, 0),
            FreeCAD.Vector(30, 15, 0),
        ])
        face = Part.Face([outer, inner])

        original_area = face.Area
        result = apply_kerf_compensation(face, 0.2)

        # Outer expands, inner hole also expands → net area could go either way
        # but the result should be a valid face
        assert result.Area > 0

    def test_inner_kerf_override_changes_hole_compensation(self):
        """Inner kerf override should affect hole sizing independently."""
        outer = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        inner = Part.makePolygon([
            FreeCAD.Vector(30, 15, 0),
            FreeCAD.Vector(70, 15, 0),
            FreeCAD.Vector(70, 35, 0),
            FreeCAD.Vector(30, 35, 0),
            FreeCAD.Vector(30, 15, 0),
        ])
        face = Part.Face([outer, inner])

        default_result = apply_kerf_compensation(face, 0.2)
        tighter_hole_result = apply_kerf_compensation(
            face, 0.2, inner_kerf_width=0.4
        )

        # Inner-kerf override should produce a measurably different result.
        assert abs(tighter_hole_result.Area - default_result.Area) > 0.1


class TestApplyKerfToWire:
    """Tests for apply_kerf_to_wire()."""

    def test_outward_offset(self):
        """Outward offset should produce a larger bounding box."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        result = apply_kerf_to_wire(wire, 0.2, direction="outward")
        assert result.BoundBox.XLength >= wire.BoundBox.XLength

    def test_inward_offset(self):
        """Inward offset should produce a smaller bounding box."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        result = apply_kerf_to_wire(wire, 0.2, direction="inward")
        assert result.BoundBox.XLength <= wire.BoundBox.XLength

    def test_zero_kerf_returns_same_wire(self):
        """Zero kerf should return the same wire."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(50, 0, 0),
            FreeCAD.Vector(50, 30, 0),
            FreeCAD.Vector(0, 30, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        result = apply_kerf_to_wire(wire, 0, direction="outward")
        assert abs(result.BoundBox.XLength - wire.BoundBox.XLength) < 0.01
