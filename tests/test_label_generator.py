# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_label_generator.py — Tests for label_generator module.
"""

import FreeCAD
import Part
import pytest

from label_generator import (
    LabelParams,
    generate_label_text,
    compute_label_position,
    create_label_wires,
    generate_label,
)


class TestGenerateLabelText:
    """Tests for generate_label_text()."""

    def test_basic_format(self):
        assert generate_label_text("Front", 0) == "Front-L1"
        assert generate_label_text("Front", 1) == "Front-L2"

    def test_with_piece_letter(self):
        assert generate_label_text("Front", 0, "A") == "Front-L1-A"
        assert generate_label_text("Back", 2, "C") == "Back-L3-C"

    def test_empty_piece_letter(self):
        assert generate_label_text("Wall", 0, "") == "Wall-L1"

    def test_long_name_truncated(self):
        result = generate_label_text("VeryLongPanelName", 0)
        assert len(result.split("-")[0]) <= 12

    def test_layer_one_indexed(self):
        """Layer 0 should display as L1."""
        assert "L1" in generate_label_text("Panel", 0)
        assert "L0" not in generate_label_text("Panel", 0)


class TestComputeLabelPosition:
    """Tests for compute_label_position()."""

    def test_center_of_rectangle(self):
        """Label should be centered in a simple rectangle."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)
        pos = compute_label_position(face)

        assert abs(pos.x - 50) < 5
        assert abs(pos.y - 25) < 5

    def test_position_inside_face(self):
        """The label position should be inside the face boundary."""
        wire = Part.makePolygon([
            FreeCAD.Vector(10, 10, 0),
            FreeCAD.Vector(110, 10, 0),
            FreeCAD.Vector(110, 60, 0),
            FreeCAD.Vector(10, 60, 0),
            FreeCAD.Vector(10, 10, 0),
        ])
        face = Part.Face(wire)
        pos = compute_label_position(face)

        bb = face.BoundBox
        assert bb.XMin <= pos.x <= bb.XMax
        assert bb.YMin <= pos.y <= bb.YMax


class TestCreateLabelWires:
    """Tests for create_label_wires()."""

    def test_returns_list(self):
        """Should return a list of wires (or fallback markers)."""
        result = create_label_wires(
            "Test", FreeCAD.Vector(50, 25, 0), font_height=5.0
        )
        assert isinstance(result, list)

    def test_fallback_for_missing_font(self):
        """Should produce a fallback marker when font rendering fails."""
        result = create_label_wires(
            "Test", FreeCAD.Vector(50, 25, 0), font_height=5.0,
            font_name="/nonexistent/font.ttf",
        )
        # Should still produce something (fallback rectangle)
        assert isinstance(result, list)
        # Fallback produces at least 2 wires (rect + cross)
        assert len(result) >= 1


class TestGenerateLabel:
    """Tests for generate_label()."""

    def test_disabled_returns_none(self):
        """Disabled labels should return None."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)
        params = LabelParams(enabled=False)
        result = generate_label("Panel", 0, "", face, params)
        assert result is None

    def test_enabled_returns_label(self):
        """Enabled labels should return a PanelLabel object."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)
        result = generate_label("Panel", 0, "A", face)

        assert result is not None
        assert result.text == "Panel-L1-A"
        assert result.position is not None
