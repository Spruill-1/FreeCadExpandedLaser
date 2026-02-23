# SPDX-License-Identifier: LGPL-2.1-or-later
"""
joint_generator.py — Generate puzzle-piece interlocking tab profiles.

Creates parametric puzzle-tab (jigsaw) profiles along a straight edge using
arc segments. Used for both split-seam joints and corner/T/X joints.
Each joint produces a matched pair: knobs on one side, sockets on the other.
"""

import math
from dataclasses import dataclass
from typing import List, Tuple

import FreeCAD
import Part


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class JointParams:
    """Parameters controlling puzzle-tab geometry."""

    tab_width: float = 10.0  # Width of each tab along the edge (mm)
    tab_height: float = 5.0  # How far the tab protrudes perpendicular to edge (mm)
    neck_width: float = 6.0  # Width of the tab's neck (narrower than the head) (mm)
    clearance: float = 0.1  # Fit clearance — sockets are enlarged by this amount (mm)
    num_tabs: int = 0  # 0 = auto-compute from edge length
    min_tabs: int = 1  # Minimum number of tabs per edge
    edge_margin: float = 0.0  # 0 = auto (tab_height + tab_width/2)


# ---------------------------------------------------------------------------
# Main generation functions
# ---------------------------------------------------------------------------


def generate_puzzle_tabs(
    edge_start,
    edge_end,
    params=None,
    flip_perp=False,
):
    """
    Generate puzzle-tab profiles along a straight edge.

    The edge runs from edge_start to edge_end (FreeCAD.Vector, 2D on XY plane).
    Produces interlocking knob and socket profiles.

    Args:
        edge_start: Start point of the edge (Vector).
        edge_end: End point of the edge (Vector).
        params: JointParams controlling geometry. Uses defaults if None.
        flip_perp: If True, negate the perpendicular direction so tabs
                   protrude on the opposite side of the edge.

    Returns:
        (knob_wires, socket_wires): Lists of Part.Wire objects.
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

    # Auto-compute margin: must be at least tab_height so that
    # perpendicular protrusions of end teeth stay within the panel.
    edge_margin = params.edge_margin
    if edge_margin <= 0:
        edge_margin = params.tab_height + params.tab_width / 2

    # Compute number of tabs
    num_tabs = params.num_tabs
    if num_tabs <= 0:
        # Auto: fill the edge with tabs, respecting margins and spacing
        usable = edge_length - 2 * edge_margin
        if usable <= 0:
            usable = edge_length * 0.8
        # Alternate: tab, gap, tab, gap... Each tab+gap = 2 * tab_width
        num_tabs = max(params.min_tabs, int(usable / (params.tab_width * 2)))

    # Compute tab positions (centers along the edge)
    usable = edge_length - 2 * edge_margin
    if usable < params.tab_width:
        # Edge too short for margins, use full length
        margin = edge_length * 0.1
        usable = edge_length - 2 * margin
    else:
        margin = edge_margin

    if num_tabs == 1:
        tab_centers = [margin + usable / 2]
    else:
        spacing = usable / num_tabs
        tab_centers = [margin + spacing * (i + 0.5) for i in range(num_tabs)]

    knob_wires = []
    socket_wires = []

    for center_t in tab_centers:
        center = edge_start.add(edge_dir.multiply(center_t))
        # Reset edge_dir since multiply modifies in place
        edge_dir = FreeCAD.Vector(edge_vec)
        edge_dir.normalize()

        knob = _make_puzzle_tab_profile(
            center, edge_dir, perp_dir, params, clearance=0
        )
        socket = _make_puzzle_tab_profile(
            center, edge_dir, perp_dir, params, clearance=params.clearance
        )

        if knob:
            knob_wires.append(knob)
        if socket:
            socket_wires.append(socket)

    return knob_wires, socket_wires


def generate_mating_profiles(edge_start, edge_end, params=None, flip_perp=False):
    """
    Generate a complete mating pair of edge profiles.

    Returns (side_a_face_mod, side_b_face_mod) — two Part.Face objects that
    should be fused/cut with the respective panel faces.

    side_a gets knobs (protrusions).
    side_b gets sockets (cutouts).
    """
    knob_wires, socket_wires = generate_puzzle_tabs(
        edge_start, edge_end, params, flip_perp=flip_perp
    )

    knob_faces = []
    socket_faces = []

    for w in knob_wires:
        try:
            knob_faces.append(Part.Face(w))
        except Exception:
            pass

    for w in socket_wires:
        try:
            socket_faces.append(Part.Face(w))
        except Exception:
            pass

    return knob_faces, socket_faces


def apply_joints_to_panel(panel_face, edge_start, edge_end, side="knob", params=None):
    """
    Apply puzzle joints along an edge of a panel face.

    The perpendicular direction for tabs is automatically determined so that:
    - "knob" tabs protrude OUTWARD (away from the panel face center)
    - "socket" cutouts are removed from INSIDE the panel face

    Args:
        panel_face: Part.Face — the panel to modify.
        edge_start, edge_end: Edge endpoints (Vector, 2D).
        side: "knob" (protrusions added) or "socket" (cutouts removed).
        params: JointParams.

    Returns:
        Modified Part.Face with tabs applied.
    """
    if params is None:
        params = JointParams()

    # Determine which way tabs should protrude: away from the face center
    # for knobs, into the face for sockets.
    edge_vec = edge_end.sub(edge_start)
    edge_dir = FreeCAD.Vector(edge_vec)
    edge_dir.normalize()
    default_perp = FreeCAD.Vector(-edge_dir.y, edge_dir.x, 0)

    # Find the face center of mass
    try:
        face_center = panel_face.CenterOfMass
    except Exception:
        bb = panel_face.BoundBox
        face_center = FreeCAD.Vector(
            (bb.XMin + bb.XMax) / 2, (bb.YMin + bb.YMax) / 2, 0
        )

    # Check if default perp points toward or away from the face center
    edge_mid = edge_start.add(_scale(edge_vec, 0.5))
    to_center = face_center.sub(edge_mid)
    perp_points_inward = default_perp.dot(to_center) > 0

    # For knobs: we want perp to point OUTWARD (away from center)
    # For sockets: we want perp to point INWARD (toward center)
    # Use flip_perp to control direction without reversing edge traversal,
    # so that tab positions stay identical for both mating pieces.
    if side == "knob":
        knob_faces, _ = generate_mating_profiles(
            edge_start, edge_end, params, flip_perp=perp_points_inward
        )

        result = panel_face
        for face in knob_faces:
            try:
                result = result.fuse(face)
            except Exception as e:
                FreeCAD.Console.PrintWarning(f"LaserLap: Failed to fuse knob: {e}\n")
        return result

    else:  # socket
        _, socket_faces = generate_mating_profiles(
            edge_start, edge_end, params, flip_perp=not perp_points_inward
        )

        result = panel_face
        for face in socket_faces:
            try:
                result = result.cut(face)
            except Exception as e:
                FreeCAD.Console.PrintWarning(f"LaserLap: Failed to cut socket: {e}\n")
        return result


# ---------------------------------------------------------------------------
# Profile construction
# ---------------------------------------------------------------------------


def _make_puzzle_tab_profile(center, edge_dir, perp_dir, params, clearance=0):
    """
    Create a single puzzle tab profile as a closed wire.

    The profile looks like a jigsaw puzzle piece tab: a narrow neck opening
    to a wider rounded head.

    Profile geometry (seen from above, tab protruding upward):

        ╭───────╮       ← head (wider, rounded top)
        │       │
        ╰─╮   ╭─╯       ← neck (narrower)
          │   │
      ────╯   ╰────     ← base (sits on the edge line)

    Args:
        center: Center point of the tab on the edge line.
        edge_dir: Unit vector along the edge.
        perp_dir: Unit vector perpendicular to edge (direction tab protrudes).
        params: JointParams.
        clearance: Extra size for sockets (0 for knobs).

    Returns:
        Part.Wire — closed profile of the tab.
    """
    tw = params.tab_width / 2 + clearance
    th = params.tab_height + clearance
    nw = params.neck_width / 2 + clearance

    # Key points (relative to center, in edge_dir / perp_dir coordinates)
    # Base points (on the edge line)
    base_left = center.add(_scale(edge_dir, -tw))
    base_right = center.add(_scale(edge_dir, tw))

    # Neck points (slightly above base, narrower)
    neck_height = th * 0.3
    neck_left = center.add(_scale(edge_dir, -nw)).add(_scale(perp_dir, neck_height))
    neck_right = center.add(_scale(edge_dir, nw)).add(_scale(perp_dir, neck_height))

    # Head points (top of tab, wider than neck)
    head_width = tw * 0.9
    head_left = center.add(_scale(edge_dir, -head_width)).add(_scale(perp_dir, th))
    head_right = center.add(_scale(edge_dir, head_width)).add(_scale(perp_dir, th))

    # Head top center — must protrude beyond head_left/head_right to form a
    # non-degenerate arc (otherwise the three points are collinear)
    head_top = center.add(_scale(perp_dir, th * 1.15))

    # Build the profile with arcs for the head
    try:
        edges = []

        # Left side: base_left → neck_left (straight)
        edges.append(Part.makeLine(base_left, neck_left))

        # Left side: neck_left → head_left (curve outward)
        mid_left = center.add(_scale(edge_dir, -head_width * 1.1)).add(
            _scale(perp_dir, neck_height + (th - neck_height) * 0.5)
        )
        arc_left = Part.Arc(
            neck_left, mid_left, head_left
        ).toShape()
        edges.append(arc_left)

        # Top: head_left → head_right (arc over the top)
        arc_top = Part.Arc(head_left, head_top, head_right).toShape()
        edges.append(arc_top)

        # Right side: head_right → neck_right (curve inward)
        mid_right = center.add(_scale(edge_dir, head_width * 1.1)).add(
            _scale(perp_dir, neck_height + (th - neck_height) * 0.5)
        )
        arc_right = Part.Arc(
            head_right, mid_right, neck_right
        ).toShape()
        edges.append(arc_right)

        # Right side: neck_right → base_right (straight)
        edges.append(Part.makeLine(neck_right, base_right))

        # Bottom: base_right → base_left (straight, closing the profile)
        edges.append(Part.makeLine(base_right, base_left))

        return Part.Wire(edges)

    except Exception as e:
        FreeCAD.Console.PrintWarning(f"LaserLap: Failed to create tab profile: {e}\n")
        # Fallback: simple rectangle
        try:
            points = [base_left, neck_left, head_left, head_right, neck_right, base_right, base_left]
            return Part.makePolygon(points)
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _scale(vec, factor):
    """Return a new vector = vec * factor (without modifying original)."""
    return FreeCAD.Vector(vec.x * factor, vec.y * factor, vec.z * factor)
