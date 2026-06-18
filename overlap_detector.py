# SPDX-License-Identifier: LGPL-2.1-or-later
"""
overlap_detector.py — Detect overlaps between flat bodies and classify joints.

Given a set of flat 3D bodies positioned in space, detect where they overlap
(share volume) and classify each joint as L-joint, T-joint, or X-joint based
on whether the overlap region sits at each body's edge or interior.
"""

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Dict, List, Optional, Set, Tuple

import FreeCAD
import Part


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


class JointType(Enum):
    """Classification of a joint between two panels."""

    L_JOINT = auto()  # Corner: both bodies terminate at the overlap
    T_JOINT = auto()  # Divider meets wall: one body terminates, other continues
    X_JOINT = auto()  # Crossing: both bodies continue through the overlap


@dataclass
class Joint:
    """Represents a detected joint between two bodies."""

    joint_type: JointType
    body_a: object  # First FreeCAD document object
    body_b: object  # Second FreeCAD document object
    overlap_solid: object  # Part.Shape — the overlap volume
    joint_axis: "FreeCAD.Vector"  # Direction along which the joint runs
    joint_length: float  # Length of the joint edge
    # For T-joints: which body is the wall (continues) vs. divider (terminates)
    wall_body: object = None  # The body that continues (T-joint only)
    divider_body: object = None  # The body that terminates (T-joint only)
    # Position info
    overlap_center: "FreeCAD.Vector" = None
    overlap_bbox: object = None  # Part.BoundBox


@dataclass
class JointGraph:
    """Graph of panels and their joints."""

    panels: List[object]  # List of document objects
    joints: List[Joint]  # List of all detected joints
    adjacency: Dict[str, List[Joint]] = field(default_factory=dict)

    def joints_for(self, label):
        """Get all joints involving a panel with the given label."""
        return self.adjacency.get(label, [])

    def connected_panels(self, label):
        """Get labels of all panels connected to the given panel."""
        result = []
        for j in self.joints_for(label):
            other = j.body_b.Label if j.body_a.Label == label else j.body_a.Label
            result.append(other)
        return result


# ---------------------------------------------------------------------------
# Main detection function
# ---------------------------------------------------------------------------


def detect_overlaps(doc_objects, tolerance=0.01):
    """
    Detect all overlapping regions between pairs of flat bodies.

    Args:
        doc_objects: List of FreeCAD document objects with .Shape attribute.
        tolerance: Minimum overlap volume to consider (mm³).

    Returns:
        JointGraph with all detected joints and adjacency info.
    """
    joints = []
    adjacency = {}

    for i in range(len(doc_objects)):
        for j in range(i + 1, len(doc_objects)):
            body_a = doc_objects[i]
            body_b = doc_objects[j]

            if not hasattr(body_a, "Shape") or not hasattr(body_b, "Shape"):
                continue

            # Skip parent-child pairs inside the same Part Design Body.
            # In FreeCAD, a Body and its child Pad have identical shapes;
            # detecting them as overlapping creates false joints.
            if _same_body_tree(body_a, body_b):
                continue

            # Quick bounding box check first
            bb_a = body_a.Shape.BoundBox
            bb_b = body_b.Shape.BoundBox
            if not _bboxes_overlap(bb_a, bb_b):
                continue

            # Compute boolean intersection
            try:
                overlap = body_a.Shape.common(body_b.Shape)
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Could not compute intersection of "
                    f"'{body_a.Label}' and '{body_b.Label}': {e}\n"
                )
                continue

            # Check if there's a meaningful overlap volume
            if not overlap.Solids:
                continue
            volume = sum(s.Volume for s in overlap.Solids)
            if volume < tolerance:
                continue

            # Skip pairs that are essentially the same solid (overlap ≈ 100%
            # of the smaller body).  This catches Body / child-feature
            # duplicates that _same_body_tree might miss.
            vol_a = body_a.Shape.Volume if body_a.Shape.Solids else 0
            vol_b = body_b.Shape.Volume if body_b.Shape.Solids else 0
            if vol_a > 0 and vol_b > 0:
                smaller = min(vol_a, vol_b)
                if volume / smaller > 0.95:
                    continue

            # Classify the joint
            joint = _classify_joint(body_a, body_b, overlap)
            joints.append(joint)

            # Build adjacency
            for label in (body_a.Label, body_b.Label):
                if label not in adjacency:
                    adjacency[label] = []
                adjacency[label].append(joint)

    return JointGraph(panels=list(doc_objects), joints=joints, adjacency=adjacency)


# ---------------------------------------------------------------------------
# Joint classification
# ---------------------------------------------------------------------------


def _classify_joint(body_a, body_b, overlap_shape):
    """
    Classify a joint between two bodies based on overlap position.

    The key insight: if the overlap touches the boundary of a body's bounding
    box along the joint axis, then that body terminates at the joint (edge).
    If the overlap is fully interior, the body continues through (interior).
    """
    overlap_bb = overlap_shape.BoundBox
    bb_a = body_a.Shape.BoundBox
    bb_b = body_b.Shape.BoundBox

    # Determine joint axis (the axis along which overlap is thinnest — this is
    # where the two panels' material overlaps)
    joint_axis, joint_length, thin_axis = _determine_joint_geometry(overlap_bb)

    # Check if overlap is at the edge or interior of each body
    a_at_edge = _overlap_at_body_edge(overlap_bb, bb_a, tolerance=1.0)
    b_at_edge = _overlap_at_body_edge(overlap_bb, bb_b, tolerance=1.0)

    # Classify
    if a_at_edge and b_at_edge:
        joint_type = JointType.L_JOINT
    elif a_at_edge and not b_at_edge:
        joint_type = JointType.T_JOINT
    elif not a_at_edge and b_at_edge:
        joint_type = JointType.T_JOINT
    else:
        joint_type = JointType.X_JOINT

    # Determine wall vs. divider for T-joints
    wall_body = None
    divider_body = None
    if joint_type == JointType.T_JOINT:
        if a_at_edge:
            divider_body = body_a
            wall_body = body_b
        else:
            divider_body = body_b
            wall_body = body_a

    return Joint(
        joint_type=joint_type,
        body_a=body_a,
        body_b=body_b,
        overlap_solid=overlap_shape,
        joint_axis=joint_axis,
        joint_length=joint_length,
        wall_body=wall_body,
        divider_body=divider_body,
        overlap_center=FreeCAD.Vector(
            overlap_bb.Center.x, overlap_bb.Center.y, overlap_bb.Center.z
        ),
        overlap_bbox=overlap_bb,
    )


def _determine_joint_geometry(overlap_bb):
    """
    Determine the joint axis and length from the overlap bounding box.

    The overlap region between two flat panels is typically a thin rectangular
    solid. The longest dimension is the joint length, the thinnest is the
    material thickness direction.

    Returns (joint_axis_vector, joint_length, thin_axis_index).
    """
    dims = [
        (overlap_bb.XLength, FreeCAD.Vector(1, 0, 0), 0),
        (overlap_bb.YLength, FreeCAD.Vector(0, 1, 0), 1),
        (overlap_bb.ZLength, FreeCAD.Vector(0, 0, 1), 2),
    ]
    dims.sort(key=lambda x: x[0])

    # Thinnest dimension = material thickness overlap direction
    thin_axis = dims[0][2]
    # Longest dimension = joint runs along this axis
    joint_length = dims[2][0]
    joint_axis = dims[2][1]

    return joint_axis, joint_length, thin_axis


def _overlap_at_body_edge(overlap_bb, body_bb, tolerance=1.0):
    """
    Check if the overlap region sits at the edge of the body's bounding box.

    We check all 6 faces of the body's bounding box. If the overlap's extent
    reaches within tolerance of any body bounding box face, the body terminates
    at this joint.

    For L-joints: the panel edge is at this overlap.
    For T-joints: one panel's edge is here but the other panel continues.
    """
    # Check each axis
    checks = [
        (overlap_bb.XMin, overlap_bb.XMax, body_bb.XMin, body_bb.XMax),
        (overlap_bb.YMin, overlap_bb.YMax, body_bb.YMin, body_bb.YMax),
        (overlap_bb.ZMin, overlap_bb.ZMax, body_bb.ZMin, body_bb.ZMax),
    ]

    for o_min, o_max, b_min, b_max in checks:
        # Skip axes where the overlap spans most of the body (that's the
        # joint-length or body-width axis, not the edge we're looking for)
        body_span = b_max - b_min
        overlap_span = o_max - o_min

        if body_span < tolerance:
            continue  # Thin axis, skip

        # The overlap is "at the edge" on this axis if it reaches close to
        # either end of the body on an axis where the overlap doesn't span
        # the full body
        if overlap_span / body_span > 0.8:
            continue  # Overlap spans most of this axis — not an edge indicator

        touches_min = abs(o_min - b_min) < tolerance
        touches_max = abs(o_max - b_max) < tolerance

        if touches_min or touches_max:
            return True

    return False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _bboxes_overlap(bb_a, bb_b):
    """Quick check if two bounding boxes overlap."""
    return (
        bb_a.XMin <= bb_b.XMax
        and bb_a.XMax >= bb_b.XMin
        and bb_a.YMin <= bb_b.YMax
        and bb_a.YMax >= bb_b.YMin
        and bb_a.ZMin <= bb_b.ZMax
        and bb_a.ZMax >= bb_b.ZMin
    )


def _same_body_tree(obj_a, obj_b):
    """
    Return True if *obj_a* and *obj_b* live inside the same Part Design Body.

    In FreeCAD Part Design, selecting a Body also exposes its child features
    (Pad, Pocket, …).  The Body and its final child have identical shapes,
    so we must skip such pairs to avoid false overlaps.
    """
    # InList / OutList traversal: if A is in B's tree or vice versa
    try:
        if obj_a in obj_b.OutList or obj_b in obj_a.OutList:
            return True
        # Check if they share a common Part Design Body parent
        parents_a = set()
        for p in getattr(obj_a, "InListRecursive", []):
            if hasattr(p, "TypeId") and "PartDesign::Body" in p.TypeId:
                parents_a.add(p.Name)
        for p in getattr(obj_b, "InListRecursive", []):
            if hasattr(p, "TypeId") and "PartDesign::Body" in p.TypeId:
                if p.Name in parents_a:
                    return True
    except Exception:
        pass
    return False


def assign_layer_roles(joint_graph):
    """
    Assign consistent layer roles across the joint graph for bricklaying.

    For a closed loop of panels (e.g., 4 walls of a box), the layers must
    alternate consistently. This uses graph coloring (2-coloring) to assign
    "role A" or "role B" to each panel, where adjacent panels get opposite
    roles.

    Returns:
        dict mapping panel label → role (0 or 1).
        If the graph has an odd cycle (impossible to 2-color), returns None
        and prints a warning.
    """
    roles = {}
    labels = [obj.Label for obj in joint_graph.panels]

    if not labels:
        return roles

    # BFS-based 2-coloring
    from collections import deque

    unvisited = set(labels)
    odd_cycle_reported = False

    while unvisited:
        start = next(iter(unvisited))
        queue = deque([(start, 0)])
        roles[start] = 0
        unvisited.discard(start)

        while queue:
            current, role = queue.popleft()

            for joint in joint_graph.joints_for(current):
                other = (
                    joint.body_b.Label
                    if joint.body_a.Label == current
                    else joint.body_a.Label
                )

                if other in roles:
                    # Check consistency
                    if roles[other] == role and not odd_cycle_reported:
                        odd_cycle_reported = True
                        FreeCAD.Console.PrintWarning(
                            "LaserLap: Joint graph contains an odd cycle — "
                            "consistent bricklaying is impossible. "
                            f"Conflict edge: '{current}' ↔ '{other}'. "
                            "Forced assignment will be used at one corner.\n"
                        )
                        # Force it anyway — user will need to accept suboptimal
                        # joints at one corner
                else:
                    opposite = 1 - role
                    roles[other] = opposite
                    unvisited.discard(other)
                    queue.append((other, opposite))

    return roles
