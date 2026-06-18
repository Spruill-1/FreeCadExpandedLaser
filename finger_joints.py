# SPDX-License-Identifier: LGPL-2.1-or-later
"""
finger_joints.py — Generate rectangular finger (box) joint profiles.

Creates simple rectangular interleaving tabs along an edge for use at
corner (L), T, and X joints where panels meet.  These are distinct from
the curved puzzle-tab profiles in joint_generator.py — those are reserved
for split-seam joints within a single panel.

Profile geometry (seen from the side, fingers protruding perpendicular):

    ┌──┐    ┌──┐    ┌──┐
    │  │    │  │    │  │      ← knob (finger protrusions)
  ──┘  └────┘  └────┘  └──   ← base line (panel edge)

Mating side:

  ──┐  ┌────┐  ┌────┐  ┌──
    │  │    │  │    │  │      ← socket (cutouts)
    └──┘    └──┘    └──┘
"""

import math
from typing import List, Tuple

import FreeCAD
import Part

from joint_generator import JointParams


_KNOB_OVERLAP = 0.1  # mm of inward overlap to guarantee fuse connectivity


def _scale(vec, factor):
    """Return a new vector = vec * factor."""
    return FreeCAD.Vector(vec.x * factor, vec.y * factor, vec.z * factor)


def _thin_tab_guard_settings(params):
    """Return (enabled, min_width_mm) for thin-tab suppression."""
    enabled = bool(
        getattr(
            params,
            "prevent_thin_tabs",
            getattr(params, "PreventThinTabs", False),
        )
    )
    try:
        min_width = float(
            getattr(
                params,
                "min_tab_width",
                getattr(params, "MinTabFeatureWidth", 0.0),
            )
        )
    except Exception:
        min_width = 0.0
    return enabled and min_width > 1e-6, max(0.0, min_width)


def _shape_overlap_area(shape_a, shape_b):
    """Return overlapping area between two planar shapes."""
    try:
        overlap = shape_a.common(shape_b)
    except Exception:
        return 0.0

    try:
        overlap_faces = list(getattr(overlap, "Faces", []) or [])
        if overlap_faces:
            return sum(float(face.Area) for face in overlap_faces)
        return float(getattr(overlap, "Area", 0.0) or 0.0)
    except Exception:
        return 0.0


def compute_finger_positions(edge_length, params=None):
    """Return a list of ``(t_start, t_end)`` pairs (distances from edge start).

    These fractional positions can be reused on any edge of the same
    length to guarantee that mating parts have identical finger placement.
    """
    if params is None:
        params = JointParams()

    edge_margin = params.edge_margin
    if edge_margin <= 0:
        edge_margin = params.tab_height + params.tab_width / 2

    num_fingers = params.num_tabs
    if num_fingers <= 0:
        usable = edge_length - 2 * edge_margin
        if usable <= 0:
            usable = edge_length * 0.8
        num_fingers = max(params.min_tabs, int(usable / (params.tab_width * 2)))

    usable = edge_length - 2 * edge_margin
    if usable < params.tab_width:
        margin = edge_length * 0.1
        usable = edge_length - 2 * margin
    else:
        margin = edge_margin

    thin_guard_enabled, min_tab_width = _thin_tab_guard_settings(params)
    if thin_guard_enabled and usable > 1e-9:
        max_fingers = int(usable // (2.0 * min_tab_width))
        if max_fingers <= 0:
            return []
        if num_fingers > max_fingers:
            num_fingers = max(1, max_fingers)

    pair_width = usable / num_fingers
    finger_width = pair_width * 0.5

    positions = []
    for i in range(num_fingers):
        t_start = margin + i * pair_width
        t_end = t_start + finger_width
        if thin_guard_enabled and (t_end - t_start) + 1e-9 < min_tab_width:
            continue
        positions.append((t_start, t_end))
    return positions


def compute_complementary_finger_positions(edge_length, params=None):
    """Return two complementary position sets for a full-coverage box joint.

    Returns ``(set_a, set_b)`` — two lists of ``(t_start, t_end)`` pairs
    that together cover the **entire** edge from 0 to *edge_length* with
    no gaps.  Assign ``set_a`` to one panel's knobs and ``set_b`` to the
    mating panel's knobs so that every position along the edge is filled
    by exactly one panel's protrusion.

    Unlike :func:`compute_finger_positions` (which leaves margins at both
    ends), this function covers the full edge for gap-free corner joints.
    """
    if params is None:
        params = JointParams()

    tab_width = params.tab_width
    # Total segments — each panel gets half
    total_segments = max(4, round(edge_length / tab_width))
    # Ensure even so both panels get the same count
    if total_segments % 2 != 0:
        total_segments += 1

    segment_width = edge_length / total_segments

    set_a = []
    set_b = []

    for i in range(total_segments):
        t_start = i * segment_width
        t_end = (i + 1) * segment_width
        if i % 2 == 0:
            set_a.append((t_start, t_end))
        else:
            set_b.append((t_start, t_end))

    return set_a, set_b


def generate_finger_rects(edge_start, edge_end, params=None, flip_perp=False,
                          finger_positions=None):
    """
    Generate rectangular finger-joint profiles along a straight edge.

    Returns (knob_rects, socket_rects) where each is a list of Part.Face
    rectangles representing the finger protrusions / cutouts.

    Fingers alternate along the edge: finger, gap, finger, gap, ...

    Args:
        edge_start, edge_end: Edge endpoints (Vector, 2D).
        params: JointParams controlling finger size.
        flip_perp: If True, negate the perpendicular direction so fingers
                   protrude on the opposite side of the edge.  This allows
                   controlling protrusion direction **without** reversing
                   the edge traversal order (which would shift finger
                   positions).
        finger_positions: Optional list of ``(t_start, t_end)`` pairs from
                          :func:`compute_finger_positions`.  When provided
                          the finger placement matches exactly, ensuring
                          mating parts interlock.
    """
    if params is None:
        params = JointParams()

    edge_vec = edge_end.sub(edge_start)
    edge_length = edge_vec.Length
    edge_dir = FreeCAD.Vector(edge_vec)
    edge_dir.normalize()

    # Perpendicular direction (90° CCW in XY plane)
    perp_dir = FreeCAD.Vector(-edge_dir.y, edge_dir.x, 0)
    if flip_perp:
        perp_dir = FreeCAD.Vector(-perp_dir.x, -perp_dir.y, -perp_dir.z)

    if finger_positions is None:
        finger_positions = compute_finger_positions(edge_length, params)

    finger_height = params.tab_height
    clearance = params.clearance

    knob_rects = []
    socket_rects = []

    for t_start, t_end in finger_positions:
        # Knob rectangle — starts slightly inside the face (-overlap)
        # so the fuse creates a connected shape.  Net protrusion above
        # the edge is still finger_height.
        p1 = edge_start.add(_scale(edge_dir, t_start)).add(
            _scale(perp_dir, -_KNOB_OVERLAP)
        )
        p2 = edge_start.add(_scale(edge_dir, t_end)).add(
            _scale(perp_dir, -_KNOB_OVERLAP)
        )
        p3 = p2.add(_scale(perp_dir, finger_height + _KNOB_OVERLAP))
        p4 = p1.add(_scale(perp_dir, finger_height + _KNOB_OVERLAP))

        try:
            wire = Part.makePolygon([p1, p2, p3, p4, p1])
            knob_rects.append(Part.Face(wire))
        except Exception:
            pass

        # Socket rectangle (enlarged by clearance on each side)
        s1 = edge_start.add(_scale(edge_dir, t_start - clearance))
        s2 = edge_start.add(_scale(edge_dir, t_end + clearance))
        s3 = s2.add(_scale(perp_dir, finger_height + clearance))
        s4 = s1.add(_scale(perp_dir, finger_height + clearance))

        try:
            wire = Part.makePolygon([s1, s2, s3, s4, s1])
            socket_rects.append(Part.Face(wire))
        except Exception:
            pass

    return knob_rects, socket_rects


def apply_finger_joints_to_panel(panel_face, edge_start, edge_end,
                                  side="knob", params=None,
                                  finger_positions=None):
    """
    Apply rectangular finger joints along an edge of a panel face.

    The perpendicular direction for fingers is automatically determined so that:
    - "knob" fingers protrude OUTWARD (away from the panel face center)
    - "socket" cutouts are removed from INSIDE the panel face

    Args:
        panel_face: Part.Face — the panel to modify.
        edge_start, edge_end: Edge endpoints (Vector, 2D).
        side: "knob" (rectangular protrusions added) or
              "socket" (rectangular cutouts removed).
        params: JointParams controlling finger size.
        finger_positions: Optional pre-computed ``(t_start, t_end)`` list
                          from :func:`compute_finger_positions`.  Pass the
                          same list to both the knob and socket sides of a
                          joint so the fingers interlock exactly.

    Returns:
        Modified Part.Face with rectangular fingers applied.
    """
    if params is None:
        from joint_generator import JointParams
        params = JointParams()
    thin_guard_enabled, min_tab_width = _thin_tab_guard_settings(params)

    # Determine which way fingers should protrude based on the face center
    edge_vec = edge_end.sub(edge_start)
    edge_dir = FreeCAD.Vector(edge_vec)
    edge_dir.normalize()
    default_perp = FreeCAD.Vector(-edge_dir.y, edge_dir.x, 0)

    try:
        face_center = panel_face.CenterOfMass
    except Exception:
        bb = panel_face.BoundBox
        face_center = FreeCAD.Vector(
            (bb.XMin + bb.XMax) / 2, (bb.YMin + bb.YMax) / 2, 0
        )

    edge_mid = edge_start.add(_scale(edge_vec, 0.5))
    to_center = face_center.sub(edge_mid)
    perp_points_inward = default_perp.dot(to_center) > 0

    # For knobs: perp must point OUTWARD (away from face center)
    # For sockets: perp must point INWARD (toward face center)
    # Use flip_perp instead of reversing edge direction so that finger
    # positions stay identical for both the knob and socket pieces.
    if side == "knob":
        # Flip perp if it currently points inward (we need outward)
        knob_rects, _ = generate_finger_rects(
            edge_start, edge_end, params, flip_perp=perp_points_inward,
            finger_positions=finger_positions,
        )

        result = panel_face
        for rect in knob_rects:
            if thin_guard_enabled:
                overlap_area = _shape_overlap_area(panel_face, rect)
                overlap_width = overlap_area / max(1e-6, _KNOB_OVERLAP)
                if overlap_width + 1e-9 < min_tab_width:
                    continue
            try:
                result = result.fuse(rect)
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Failed to fuse finger: {e}\n"
                )
        return result

    else:  # socket
        # Flip perp if it currently points outward (we need inward)
        _, socket_rects = generate_finger_rects(
            edge_start, edge_end, params, flip_perp=not perp_points_inward,
            finger_positions=finger_positions,
        )

        result = panel_face
        socket_depth = max(
            1e-6,
            float(getattr(params, "tab_height", 0.0)) + max(0.0, float(getattr(params, "clearance", 0.0))),
        )
        for rect in socket_rects:
            if thin_guard_enabled:
                cut_area = _shape_overlap_area(panel_face, rect)
                cut_width = cut_area / socket_depth
                if cut_width + 1e-9 < min_tab_width:
                    continue
            try:
                result = result.cut(rect)
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Failed to cut finger socket: {e}\n"
                )
        return result
