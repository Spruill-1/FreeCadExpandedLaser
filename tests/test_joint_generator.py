# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_joint_generator.py — Tests for joint_generator module (puzzle tabs).
"""

import FreeCAD
import Part
import pytest

from joint_generator import (
    JointParams,
    generate_puzzle_tabs,
    generate_mating_profiles,
    apply_joints_to_panel,
)


class TestJointParams:
    """Tests for JointParams defaults."""

    def test_defaults(self):
        p = JointParams()
        assert p.tab_width == 10.0
        assert p.tab_height == 5.0
        assert p.neck_width == 6.0
        assert p.clearance == 0.1

    def test_custom(self):
        p = JointParams(tab_width=15, tab_height=8, clearance=0.2)
        assert p.tab_width == 15
        assert p.tab_height == 8
        assert p.clearance == 0.2


class TestGeneratePuzzleTabs:
    """Tests for generate_puzzle_tabs()."""

    def test_generates_wires(self):
        """Should produce non-empty knob and socket wire lists."""
        start = FreeCAD.Vector(0, 0, 0)
        end = FreeCAD.Vector(100, 0, 0)
        knobs, sockets = generate_puzzle_tabs(start, end)

        assert len(knobs) > 0
        assert len(sockets) > 0

    def test_knob_socket_counts_match(self):
        """Number of knobs must equal number of sockets."""
        start = FreeCAD.Vector(0, 0, 0)
        end = FreeCAD.Vector(100, 0, 0)
        knobs, sockets = generate_puzzle_tabs(start, end)

        assert len(knobs) == len(sockets)

    def test_socket_wider_than_knob(self):
        """Socket profiles should be slightly wider due to clearance."""
        start = FreeCAD.Vector(0, 0, 0)
        end = FreeCAD.Vector(100, 0, 0)
        params = JointParams(clearance=0.5)
        knobs, sockets = generate_puzzle_tabs(start, end, params)

        # Compare bounding boxes
        for k, s in zip(knobs, sockets):
            k_bb = k.BoundBox
            s_bb = s.BoundBox
            # Socket should be wider in at least one dimension
            assert s_bb.XLength >= k_bb.XLength or s_bb.YLength >= k_bb.YLength

    def test_auto_tab_count_increases_with_edge_length(self):
        """Longer edges should get more tabs."""
        params = JointParams(tab_width=10)
        short_knobs, _ = generate_puzzle_tabs(
            FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(50, 0, 0), params
        )
        long_knobs, _ = generate_puzzle_tabs(
            FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(200, 0, 0), params
        )

        assert len(long_knobs) >= len(short_knobs)

    def test_explicit_tab_count(self):
        """Setting num_tabs should override auto-computation."""
        params = JointParams(num_tabs=3)
        knobs, _ = generate_puzzle_tabs(
            FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(200, 0, 0), params
        )
        assert len(knobs) == 3

    def test_vertical_edge(self):
        """Tabs should work on a vertical edge (along Y axis)."""
        start = FreeCAD.Vector(0, 0, 0)
        end = FreeCAD.Vector(0, 100, 0)
        knobs, sockets = generate_puzzle_tabs(start, end)
        assert len(knobs) > 0

    def test_diagonal_edge(self):
        """Tabs should work on a diagonal edge."""
        start = FreeCAD.Vector(0, 0, 0)
        end = FreeCAD.Vector(70.7, 70.7, 0)
        knobs, sockets = generate_puzzle_tabs(start, end)
        assert len(knobs) > 0

    def test_very_short_edge(self):
        """Very short edges should still produce at least one tab."""
        start = FreeCAD.Vector(0, 0, 0)
        end = FreeCAD.Vector(15, 0, 0)
        knobs, _ = generate_puzzle_tabs(start, end, JointParams(min_tabs=1))
        assert len(knobs) >= 1


class TestGenerateMatingProfiles:
    """Tests for generate_mating_profiles()."""

    def test_returns_faces(self):
        """Should produce Part.Face objects for boolean operations."""
        start = FreeCAD.Vector(0, 0, 0)
        end = FreeCAD.Vector(100, 0, 0)
        knob_faces, socket_faces = generate_mating_profiles(start, end)

        assert all(hasattr(f, "Area") for f in knob_faces)
        assert all(hasattr(f, "Area") for f in socket_faces)


class TestApplyJointToPanel:
    """Tests for apply_joints_to_panel()."""

    def test_knob_increases_area(self):
        """Fusing knobs should increase the panel area."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)
        original_area = face.Area

        # Use the top edge so tabs protrude outward (+Y beyond Y=50)
        modified = apply_joints_to_panel(
            face,
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(100, 50, 0),
            side="knob",
        )
        # Fusing tabs should increase area
        assert modified.Area > original_area

    def test_socket_decreases_area(self):
        """Cutting sockets should decrease the panel area."""
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            FreeCAD.Vector(100, 50, 0),
            FreeCAD.Vector(0, 50, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        face = Part.Face(wire)
        original_area = face.Area

        # Use the bottom edge so sockets are cut from inside the panel
        modified = apply_joints_to_panel(
            face,
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(100, 0, 0),
            side="socket",
        )
        assert modified.Area < original_area
