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

    if overlap is None:
        return 0.0

    try:
        area = float(getattr(overlap, "Area", 0.0) or 0.0)
    except Exception:
        area = 0.0
    if area > 1e-9:
        return area

    try:
        faces = getattr(overlap, "Faces", None) or []
    except Exception:
        faces = []
    if not faces:
        return 0.0

    try:
        return max(0.0, float(sum(float(getattr(face, "Area", 0.0) or 0.0) for face in faces)))
    except Exception:
        return 0.0


def _points_close(a, b, tol=1e-4):
    """Return True when two points are within tolerance."""
    try:
        return a.sub(b).Length <= tol
    except Exception:
        return False


def _append_point_unique(points, point, tol=1e-7):
    """Append point unless it duplicates the previous point."""
    if not points:
        points.append(FreeCAD.Vector(point))
        return
    if points[-1].sub(point).Length <= tol:
        return
    points.append(FreeCAD.Vector(point))


def _normalize_intervals(intervals, edge_length, min_width=0.0):
    """Clamp/sort/merge edge intervals and enforce minimum width."""
    clamped = []
    length = max(0.0, float(edge_length))
    min_w = max(0.0, float(min_width))

    for start, end in intervals:
        lo = max(0.0, min(float(start), float(end)))
        hi = min(length, max(float(start), float(end)))
        if hi - lo <= 1e-9:
            continue
        if (hi - lo) + 1e-9 < min_w:
            continue
        clamped.append((lo, hi))

    if not clamped:
        return []

    clamped.sort(key=lambda pair: pair[0])
    merged = [clamped[0]]
    for lo, hi in clamped[1:]:
        prev_lo, prev_hi = merged[-1]
        if lo <= prev_hi + 1e-7:
            merged[-1] = (prev_lo, max(prev_hi, hi))
        else:
            merged.append((lo, hi))
    return merged


def _find_outer_edge_index(face, edge_start, edge_end, tol=1e-4):
    """Find matching outer-wire edge index and whether direction is reversed."""
    try:
        outer = face.OuterWire if hasattr(face, "OuterWire") else face.Wires[0]
    except Exception:
        return None, None, None

    edges = list(getattr(outer, "Edges", []) or [])
    for idx, edge in enumerate(edges):
        try:
            p0 = edge.Vertexes[0].Point
            p1 = edge.Vertexes[-1].Point
        except Exception:
            continue
        if _points_close(p0, edge_start, tol=tol) and _points_close(p1, edge_end, tol=tol):
            return edges, idx, False
        if _points_close(p0, edge_end, tol=tol) and _points_close(p1, edge_start, tol=tol):
            return edges, idx, True
    return edges, None, None


def _extract_inner_wires(face):
    """Return copies of inner wires from a face."""
    inner = []
    if face is None:
        return inner
    try:
        outer = face.OuterWire if hasattr(face, "OuterWire") else face.Wires[0]
    except Exception:
        outer = None
    for w in getattr(face, "Wires", []) or []:
        if outer is not None:
            try:
                if w.isSame(outer):
                    continue
            except Exception:
                pass
        try:
            inner.append(w.copy())
        except Exception:
            inner.append(w)
    return inner


def _wire_signed_area_xy(wire):
    """Return signed polygon area for a wire projected on XY."""
    if wire is None or not getattr(wire, "Edges", None):
        return 0.0
    points = []
    for edge in wire.Edges:
        try:
            points.append(edge.Vertexes[0].Point)
        except Exception:
            return 0.0
    try:
        points.append(wire.Edges[-1].Vertexes[-1].Point)
    except Exception:
        return 0.0
    if len(points) < 3:
        return 0.0
    area2 = 0.0
    for idx in range(len(points) - 1):
        p0 = points[idx]
        p1 = points[idx + 1]
        area2 += float(p0.x) * float(p1.y) - float(p1.x) * float(p0.y)
    return area2 * 0.5


def _build_featured_edge_path(edge_start, edge_end, intervals, feature_dir, depth):
    """Build a polyline path by inserting rectangular features along an edge."""
    edge_vec = edge_end.sub(edge_start)
    edge_length = edge_vec.Length
    if edge_length <= 1e-9:
        return None

    edge_dir = FreeCAD.Vector(edge_vec)
    edge_dir.normalize()
    path = []
    _append_point_unique(path, edge_start)

    cursor = 0.0
    for t_start, t_end in intervals:
        if t_start > cursor + 1e-9:
            _append_point_unique(path, edge_start.add(_scale(edge_dir, t_start)))

        base_start = edge_start.add(_scale(edge_dir, t_start))
        base_end = edge_start.add(_scale(edge_dir, t_end))
        _append_point_unique(path, base_start)
        _append_point_unique(path, base_start.add(_scale(feature_dir, depth)))
        _append_point_unique(path, base_end.add(_scale(feature_dir, depth)))
        _append_point_unique(path, base_end)
        cursor = t_end

    _append_point_unique(path, edge_end)
    return path


def _rebuild_face_with_replaced_edge(face, edge_index, replacement_path):
    """Return a new face by replacing one outer-wire edge with a polyline path."""
    try:
        outer = face.OuterWire if hasattr(face, "OuterWire") else face.Wires[0]
    except Exception:
        return None
    edges = list(getattr(outer, "Edges", []) or [])
    if edge_index is None or edge_index < 0 or edge_index >= len(edges):
        return None
    if not replacement_path or len(replacement_path) < 2:
        return None

    try:
        new_edges = []
        for idx, edge in enumerate(edges):
            if idx != edge_index:
                try:
                    new_edges.append(edge.copy())
                except Exception:
                    new_edges.append(edge)
                continue

            for p0, p1 in zip(replacement_path[:-1], replacement_path[1:]):
                if p0.sub(p1).Length <= 1e-9:
                    continue
                new_edges.append(Part.makeLine(p0, p1))

        new_outer = Part.Wire(new_edges)
        orig_signed = _wire_signed_area_xy(outer)
        new_signed = _wire_signed_area_xy(new_outer)
        if orig_signed != 0.0 and new_signed != 0.0 and (orig_signed * new_signed) < 0:
            new_outer.reverse()
        inner_wires = _extract_inner_wires(face)
        wires = [new_outer] + inner_wires if inner_wires else [new_outer]
        rebuilt = Part.Face(wires)
        if float(rebuilt.Area) < 0.0:
            new_outer.reverse()
            wires = [new_outer] + inner_wires if inner_wires else [new_outer]
            rebuilt = Part.Face(wires)
        return rebuilt
    except Exception:
        return None


def _feature_intervals_for_side(edge_length, side, params, finger_positions=None):
    """Build local edge intervals and depth for knob/socket rectangular features."""
    if finger_positions is None:
        finger_positions = compute_finger_positions(edge_length, params)
    positions = list(finger_positions or [])
    if not positions:
        return [], 0.0

    clearance = max(0.0, float(getattr(params, "clearance", 0.0)))
    tab_height = max(0.0, float(getattr(params, "tab_height", 0.0)))
    if side == "socket":
        intervals = [(ts - clearance * 0.5, te + clearance * 0.5) for ts, te in positions]
        depth = max(1e-6, tab_height + clearance)
    else:
        intervals = [(ts, te) for ts, te in positions]
        depth = max(1e-6, tab_height)
    return intervals, depth


def _apply_finger_joints_wire_core(panel_face, edge_start, edge_end, side, params,
                                   finger_positions, perp_points_inward):
    """Try wire-based rectangular finger editing; return None on unsupported cases."""
    edge_vec = edge_end.sub(edge_start)
    edge_length = edge_vec.Length
    if edge_length <= 1e-9:
        return panel_face

    intervals, depth = _feature_intervals_for_side(
        edge_length,
        side,
        params,
        finger_positions=finger_positions,
    )
    if not intervals:
        return panel_face

    thin_guard_enabled, min_tab_width = _thin_tab_guard_settings(params)
    min_width = min_tab_width if thin_guard_enabled else 0.0
    intervals = _normalize_intervals(intervals, edge_length, min_width=min_width)
    if not intervals:
        return panel_face

    default_perp = FreeCAD.Vector(-edge_vec.y, edge_vec.x, 0)
    default_perp.normalize()
    if side == "knob":
        feature_dir = _scale(default_perp, -1.0 if perp_points_inward else 1.0)
    else:
        feature_dir = _scale(default_perp, 1.0 if perp_points_inward else -1.0)

    edges, edge_index, reversed_edge = _find_outer_edge_index(panel_face, edge_start, edge_end)
    if not edges or edge_index is None:
        return None

    match_edge = edges[edge_index]
    wire_start = match_edge.Vertexes[0].Point
    wire_end = match_edge.Vertexes[-1].Point
    wire_length = wire_end.sub(wire_start).Length
    if wire_length <= 1e-9:
        return None

    mapped_intervals = intervals
    if reversed_edge:
        mapped_intervals = [(wire_length - hi, wire_length - lo) for lo, hi in intervals]
        mapped_intervals = _normalize_intervals(mapped_intervals, wire_length, min_width=min_width)
        if not mapped_intervals:
            return panel_face

    path = _build_featured_edge_path(
        wire_start,
        wire_end,
        mapped_intervals,
        feature_dir,
        depth,
    )
    if not path:
        return None

    return _rebuild_face_with_replaced_edge(panel_face, edge_index, path)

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

    try:
        edge_length = float(edge_length)
    except Exception:
        return [], []
    if edge_length <= 1e-9:
        return [], []

    try:
        tab_width = float(getattr(params, "tab_width", 0.0) or 0.0)
    except Exception:
        tab_width = 0.0
    if tab_width <= 1e-9:
        tab_width = 1.0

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
                                  finger_positions=None,
                                  prefer_wire=False):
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
    edge_length = edge_vec.Length
    if edge_length <= 1e-9:
        return panel_face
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

    if prefer_wire:
        wire_result = _apply_finger_joints_wire_core(
            panel_face,
            edge_start,
            edge_end,
            side,
            params,
            finger_positions,
            perp_points_inward,
        )
        if wire_result is not None:
            return wire_result

    # For knobs: perp must point OUTWARD (away from face center)
    # For sockets: perp must point INWARD (toward face center)
    # Use flip_perp instead of reversing edge direction so that finger
    # positions stay identical for both the knob and socket pieces.
    if side == "knob":
        active_positions = (
            list(finger_positions)
            if finger_positions is not None
            else compute_finger_positions(edge_length, params)
        )
        # Flip perp if it currently points inward (we need outward)
        knob_rects, _ = generate_finger_rects(
            edge_start, edge_end, params, flip_perp=perp_points_inward,
            finger_positions=active_positions,
        )
        width_hints = []
        for t_start, t_end in active_positions:
            try:
                width_hints.append(max(0.0, float(t_end) - float(t_start)))
            except Exception:
                width_hints.append(0.0)

        result = panel_face
        for idx, rect in enumerate(knob_rects):
            if thin_guard_enabled:
                width_hint = width_hints[idx] if idx < len(width_hints) else 0.0
                if width_hint <= 1e-9:
                    try:
                        bb = rect.BoundBox
                        width_hint = max(float(bb.XLength), float(bb.YLength))
                    except Exception:
                        width_hint = 0.0
                if width_hint + 1e-9 < min_tab_width:
                    continue
            try:
                result = result.fuse(rect)
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Failed to fuse finger: {e}\n"
                )
        return result

    else:  # socket
        active_positions = (
            list(finger_positions)
            if finger_positions is not None
            else compute_finger_positions(edge_length, params)
        )
        # Flip perp if it currently points outward (we need inward)
        _, socket_rects = generate_finger_rects(
            edge_start, edge_end, params, flip_perp=not perp_points_inward,
            finger_positions=active_positions,
        )
        clearance = max(0.0, float(getattr(params, "clearance", 0.0)))
        width_hints = []
        for t_start, t_end in active_positions:
            try:
                base_w = max(0.0, float(t_end) - float(t_start))
            except Exception:
                base_w = 0.0
            width_hints.append(base_w + 2.0 * clearance)

        result = panel_face
        socket_depth = max(
            1e-6,
            float(getattr(params, "tab_height", 0.0)) + max(0.0, float(getattr(params, "clearance", 0.0))),
        )
        for idx, rect in enumerate(socket_rects):
            if thin_guard_enabled:
                width_hint = width_hints[idx] if idx < len(width_hints) else 0.0
                if width_hint <= 1e-9:
                    try:
                        bb = rect.BoundBox
                        width_hint = max(float(bb.XLength), float(bb.YLength))
                    except Exception:
                        width_hint = 0.0
                if width_hint + 1e-9 < min_tab_width:
                    continue
            try:
                result = result.cut(rect)
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Failed to cut finger socket: {e}\n"
                )
        return result
