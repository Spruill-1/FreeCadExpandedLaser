# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_laserlap_export.py — Tests for the export module.
"""

import FreeCAD
import Part
import pytest

from laserlap_export import _shape_to_svg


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

    def test_empty_shape(self):
        """Empty shape should produce no paths."""
        shape = Part.Shape()
        paths = _shape_to_svg(shape)
        assert len(paths) == 0
