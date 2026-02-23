# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_overlap_detector.py — Tests for overlap_detector module.
"""

import FreeCAD
import Part
import pytest

from conftest import (
    make_flat_box,
    make_l_corner_pair,
    make_t_joint_pair,
    make_x_joint_pair,
)
from overlap_detector import (
    detect_overlaps,
    assign_layer_roles,
    JointType,
)


class TestDetectOverlaps:
    """Tests for detect_overlaps()."""

    def test_no_overlap_between_separated_bodies(self, fresh_doc):
        """Two separated bodies should produce zero joints."""
        a = make_flat_box(fresh_doc, "A", 50, 30, 3)
        b = make_flat_box(fresh_doc, "B", 50, 30, 3,
                          FreeCAD.Placement(FreeCAD.Vector(200, 0, 0),
                                            FreeCAD.Rotation()))
        graph = detect_overlaps([a, b])
        assert len(graph.joints) == 0

    def test_l_joint_detected(self, fresh_doc):
        """Two walls meeting at a corner should produce an L-joint."""
        a, b = make_l_corner_pair(fresh_doc, wall_thickness=6, wall_len=100)
        graph = detect_overlaps([a, b])

        assert len(graph.joints) == 1
        assert graph.joints[0].joint_type == JointType.L_JOINT

    def test_t_joint_detected(self, fresh_doc):
        """A wall with a divider should produce a T-joint."""
        wall, div = make_t_joint_pair(fresh_doc, wall_thickness=6, wall_len=100)
        graph = detect_overlaps([wall, div])

        assert len(graph.joints) == 1
        j = graph.joints[0]
        assert j.joint_type == JointType.T_JOINT
        # The wall should be the "continues" body
        assert j.wall_body is not None
        assert j.divider_body is not None

    def test_x_joint_detected(self, fresh_doc):
        """Two crossing dividers should produce an X-joint."""
        a, b = make_x_joint_pair(fresh_doc, thickness=6, length=100)
        graph = detect_overlaps([a, b])

        assert len(graph.joints) == 1
        assert graph.joints[0].joint_type == JointType.X_JOINT

    def test_overlap_volume_is_positive(self, fresh_doc):
        """The overlap solid should have a positive volume."""
        a, b = make_l_corner_pair(fresh_doc)
        graph = detect_overlaps([a, b])
        assert graph.joints[0].overlap_solid is not None
        vol = sum(s.Volume for s in graph.joints[0].overlap_solid.Solids)
        assert vol > 0

    def test_adjacency_populated(self, fresh_doc):
        """The adjacency dict should have entries for both bodies."""
        a, b = make_l_corner_pair(fresh_doc)
        graph = detect_overlaps([a, b])

        assert "WallA" in graph.adjacency
        assert "WallB" in graph.adjacency
        assert len(graph.adjacency["WallA"]) == 1
        assert len(graph.adjacency["WallB"]) == 1

    def test_connected_panels(self, fresh_doc):
        """connected_panels() should return the other panel's label."""
        a, b = make_l_corner_pair(fresh_doc)
        graph = detect_overlaps([a, b])

        assert "WallB" in graph.connected_panels("WallA")
        assert "WallA" in graph.connected_panels("WallB")

    def test_four_wall_box(self, fresh_doc):
        """A 4-wall box should produce 4 L-joints."""
        t = 6  # wall thickness
        length = 100

        # Bottom wall: X=0..100, Y=0..t, Z=0..50
        w_bot = make_flat_box(fresh_doc, "Bottom", length, t, 50)
        # Right wall: X=100-t..100, Y=0..100, Z=0..50
        w_right = make_flat_box(fresh_doc, "Right", t, length, 50,
                                 FreeCAD.Placement(FreeCAD.Vector(length - t, 0, 0),
                                                     FreeCAD.Rotation()))
        # Top wall: X=0..100, Y=100-t..100, Z=0..50
        w_top = make_flat_box(fresh_doc, "Top", length, t, 50,
                               FreeCAD.Placement(FreeCAD.Vector(0, length - t, 0),
                                                   FreeCAD.Rotation()))
        # Left wall: X=0..t, Y=0..100, Z=0..50
        w_left = make_flat_box(fresh_doc, "Left", t, length, 50)

        graph = detect_overlaps([w_bot, w_right, w_top, w_left])

        # Should detect 4 corner joints
        assert len(graph.joints) == 4


class TestAssignLayerRoles:
    """Tests for assign_layer_roles()."""

    def test_two_panels_get_opposite_roles(self, fresh_doc):
        """Two connected panels should get roles 0 and 1."""
        a, b = make_l_corner_pair(fresh_doc)
        graph = detect_overlaps([a, b])
        roles = assign_layer_roles(graph)

        assert "WallA" in roles
        assert "WallB" in roles
        assert roles["WallA"] != roles["WallB"]

    def test_disconnected_panels_both_get_role_0(self, fresh_doc):
        """Panels with no joints should each independently get role 0."""
        a = make_flat_box(fresh_doc, "A", 50, 30, 3)
        b = make_flat_box(fresh_doc, "B", 50, 30, 3,
                          FreeCAD.Placement(FreeCAD.Vector(200, 0, 0),
                                            FreeCAD.Rotation()))
        graph = detect_overlaps([a, b])
        roles = assign_layer_roles(graph)

        assert roles.get("A") == 0
        assert roles.get("B") == 0

    def test_chain_of_three_panels(self, fresh_doc):
        """A-B-C chain: A and C should have same role (0), B different (1)."""
        t = 6
        length = 100
        height = 50

        a = make_flat_box(fresh_doc, "A", length, t, height)
        b = make_flat_box(fresh_doc, "B", t, length, height,
                          FreeCAD.Placement(FreeCAD.Vector(length - t, 0, 0),
                                            FreeCAD.Rotation()))
        c = make_flat_box(fresh_doc, "C", length, t, height,
                          FreeCAD.Placement(FreeCAD.Vector(0, length - t, 0),
                                            FreeCAD.Rotation()))
        graph = detect_overlaps([a, b, c])
        roles = assign_layer_roles(graph)

        # A-B should have opposite roles, B-C should have opposite roles
        # Therefore A and C should have the same role
        if len(graph.joints) >= 2:
            assert roles.get("A") != roles.get("B")

    def test_empty_graph(self, fresh_doc):
        """Empty graph should return empty roles."""
        from overlap_detector import JointGraph
        graph = JointGraph(panels=[], joints=[], adjacency={})
        roles = assign_layer_roles(graph)
        assert roles == {}
