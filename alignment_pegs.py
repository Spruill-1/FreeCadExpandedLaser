# SPDX-License-Identifier: LGPL-2.1-or-later
"""
alignment_pegs.py — Generate rectangular alignment peg holes and matching pegs.

Places rectangular holes through all layers of a panel at auto-placed grid
positions (with manual override). Generates matching loose peg pieces to be
cut from scrap material.
"""

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import FreeCAD
import Part


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class PegParams:
    """Parameters for alignment peg generation."""

    peg_width: float = 0.0  # 0 = auto (material_thickness)
    peg_length: float = 0.0  # 0 = auto (2 * material_thickness)
    clearance: float = 0.1  # Holes are oversized by this amount per side (mm)
    spacing: float = 100.0  # Center-to-center grid spacing (mm)
    edge_inset: float = 0.0  # 0 = auto (max(3 * material_thickness, 15mm))
    min_pegs: int = 2  # Minimum pegs per panel (for anti-rotation)
    depth_offset: float = 0.25  # Shorten peg long axis to avoid protruding

    def resolve(self, material_thickness):
        """Fill in auto values based on material thickness.

        The peg is a rectangular dowel inserted perpendicularly through
        all panel layers.  It is laser-cut from the same sheet stock, so
        its cross-section is ``peg_width × material_thickness``.  By
        default both ``peg_width`` and ``peg_length`` are set equal to
        ``material_thickness`` giving a square cross-section and a
        square hole.
        """
        if self.peg_width <= 0:
            self.peg_width = material_thickness
        if self.peg_length <= 0:
            self.peg_length = material_thickness
        if self.edge_inset <= 0:
            # Must be large enough to clear finger joints (tab_height +
            # extension) plus generous clearance.  5× material thickness
            # or 20 mm, whichever is larger.
            self.edge_inset = max(material_thickness * 5, 20.0)
        if self.depth_offset < 0:
            self.depth_offset = 0.0


@dataclass
class PegHole:
    """A single peg hole position."""

    center: "FreeCAD.Vector"  # Center of the hole (2D, on XY plane)
    width: float  # Hole width (includes clearance)
    length: float  # Hole length (includes clearance)
    angle: float = 0.0  # Rotation angle in degrees


@dataclass
class PegPiece:
    """A loose peg to be cut from material."""

    width: float  # Peg width (nominal, no clearance)
    length: float  # Peg length (nominal)
    height: float  # Peg height = N * material_thickness
    face: object = None  # Part.Face — 2D outline for cutting
    label: str = ""


# ---------------------------------------------------------------------------
# Main functions
# ---------------------------------------------------------------------------


def compute_peg_positions(panel_width, panel_height, params, exclusion_rects=None):
    """
    Auto-place alignment peg positions within a panel.

    Pegs are placed in the interior of the panel, well away from edges
    where finger joints / puzzle tabs may exist.  When only 2 pegs are
    needed (the common case for small panels), they are placed at 1/3 and
    2/3 along the longer axis, centered on the shorter axis.

    Args:
        panel_width: Panel width in mm.
        panel_height: Panel height in mm.
        params: PegParams (should be .resolve()'d first).
        exclusion_rects: Optional list of (x_min, y_min, x_max, y_max) tuples —
                         regions to avoid (joint zones, split seams, etc.).

    Returns:
        List of PegHole objects.
    """
    inset = params.edge_inset
    usable_w = panel_width - 2 * inset
    usable_h = panel_height - 2 * inset

    hole_w = params.peg_width + 2 * params.clearance
    hole_l = params.peg_length + 2 * params.clearance

    if usable_w < params.peg_length or usable_h < params.peg_width:
        # Panel too small for pegs with the current inset — try with smaller inset
        inset = min(panel_width, panel_height) * 0.15
        usable_w = panel_width - 2 * inset
        usable_h = panel_height - 2 * inset
        if usable_w < params.peg_length or usable_h < params.peg_width:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Panel too small for alignment pegs\n"
            )
            return []

    # For the common case (small panels), place pegs at 1/3 and 2/3
    # along the longer axis, centered on the shorter axis.
    # This keeps them well away from edges where joints live.
    if panel_width >= panel_height:
        # Longer axis is X
        long_dim = panel_width
        short_dim = panel_height
        is_x_long = True
    else:
        long_dim = panel_height
        short_dim = panel_width
        is_x_long = False

    # Determine how many pegs we need along the long axis
    n_long = max(params.min_pegs, int(usable_w / params.spacing) + 1
                 if is_x_long
                 else int(usable_h / params.spacing) + 1)

    # Always 1 row along the short axis (centered)
    n_short = 1

    # Positions along long axis: evenly spaced within center 40% of the panel
    center_zone_start = long_dim * 0.30
    center_zone_end = long_dim * 0.70
    center_zone = center_zone_end - center_zone_start

    if n_long == 1:
        long_positions = [long_dim / 2]
    else:
        step = center_zone / (n_long - 1) if n_long > 1 else 0
        long_positions = [center_zone_start + i * step for i in range(n_long)]

    # Short axis: centered
    short_positions = [short_dim / 2]

    holes = []
    for lp in long_positions:
        for sp_pos in short_positions:
            if is_x_long:
                center = FreeCAD.Vector(lp, sp_pos, 0)
            else:
                center = FreeCAD.Vector(sp_pos, lp, 0)

            # Check against exclusion zones
            if exclusion_rects and _in_exclusion_zone(
                center, hole_w, hole_l, exclusion_rects
            ):
                continue

            holes.append(PegHole(center=center, width=hole_w, length=hole_l))

    return holes


def cut_peg_holes(face, peg_holes):
    """
    Cut rectangular peg holes into a 2D face.

    Args:
        face: Part.Face to modify.
        peg_holes: List of PegHole objects.

    Returns:
        Modified Part.Face with holes cut.
    """
    if face is None or not peg_holes:
        return face

    try:
        base_outer = (
            face.OuterWire.copy()
            if hasattr(face, "OuterWire")
            else face.Wires[0].copy()
        )
    except Exception:
        return face

    inner_wires = []
    for w in getattr(face, "Wires", []):
        try:
            if w.isSame(face.OuterWire):
                continue
        except Exception:
            pass
        try:
            inner_wires.append(w.copy())
        except Exception:
            inner_wires.append(w)

    try:
        result = Part.Face([base_outer] + inner_wires) if inner_wires else Part.Face(base_outer)
    except Exception:
        result = face

    for hole in peg_holes:
        try:
            hole_face = _make_rect_face(
                hole.center, hole.width, hole.length, hole.angle
            )
            hole_wire = (
                hole_face.OuterWire.copy()
                if hasattr(hole_face, "OuterWire")
                else hole_face.Wires[0].copy()
            )
            if not _wire_is_fully_inside_face(result, hole_wire):
                raise ValueError("hole wire not fully inside face")

            candidate_inner = list(inner_wires)
            candidate_inner.append(hole_wire)
            candidate = Part.Face([base_outer] + candidate_inner)
            if float(candidate.Area) >= float(result.Area) - 1e-6:
                # Inner-wire orientation must be opposite the outer boundary.
                # Try flipping once before rejecting this hole.
                hole_wire.reverse()
                candidate_inner[-1] = hole_wire
                candidate = Part.Face([base_outer] + candidate_inner)
                if float(candidate.Area) >= float(result.Area) - 1e-6:
                    raise ValueError("hole subtraction did not reduce area")

            result = candidate
            inner_wires = candidate_inner
        except Exception as e:
            FreeCAD.Console.PrintWarning(
                f"LaserLap: Failed to cut peg hole at "
                f"({hole.center.x:.1f}, {hole.center.y:.1f}): {e}\n"
            )

    return result


def generate_peg_pieces(peg_holes, params, layer_count, material_thickness):
    """
    Generate the loose peg pieces to be laser-cut.

    Each peg is a rectangular dowel inserted perpendicular to the panel
    surface through all layers.  When cut from a flat sheet of
    *material_thickness*, the cut profile is:

        width  = peg_width   (cross-section dimension in the hole)
        length = layer_count × material_thickness - depth_offset

    The sheet thickness provides the other cross-section dimension of
    the dowel, which equals *material_thickness* and matches the hole's
    other dimension.

    Args:
        peg_holes: List of PegHole for the panel.
        params: PegParams.
        layer_count: Number of layers in this panel.
        material_thickness: Per-layer thickness.

    Returns:
        List of PegPiece objects.
    """
    peg_height = layer_count * material_thickness
    # The 2D cut profile: width = peg_width, length = panel depth minus offset.
    cut_width = params.peg_width
    cut_length = max(0.1, peg_height - max(0.0, float(getattr(params, "depth_offset", 0.0))))
    pieces = []

    for i, hole in enumerate(peg_holes):
        center = FreeCAD.Vector(cut_width / 2, cut_length / 2, 0)
        try:
            peg_face = _make_rect_face(
                center, cut_width, cut_length, hole.angle
            )
        except Exception:
            peg_face = None

        pieces.append(
            PegPiece(
                width=cut_width,
                length=cut_length,
                height=peg_height,
                face=peg_face,
                label=f"Peg_{_format_mm_value(cut_width)}x{_format_mm_value(cut_length)}mm",
            )
        )

    return pieces


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_rect_face(center, width, length, angle=0):
    """Create a rectangular Part.Face centered at the given point."""
    hw = width / 2
    hl = length / 2

    points = [
        FreeCAD.Vector(center.x - hw, center.y - hl, 0),
        FreeCAD.Vector(center.x + hw, center.y - hl, 0),
        FreeCAD.Vector(center.x + hw, center.y + hl, 0),
        FreeCAD.Vector(center.x - hw, center.y + hl, 0),
        FreeCAD.Vector(center.x - hw, center.y - hl, 0),  # Close
    ]

    if angle != 0:
        # Rotate points around center
        rad = math.radians(angle)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        rotated = []
        for p in points:
            dx = p.x - center.x
            dy = p.y - center.y
            rotated.append(
                FreeCAD.Vector(
                    center.x + dx * cos_a - dy * sin_a,
                    center.y + dx * sin_a + dy * cos_a,
                    0,
                )
            )
        points = rotated

    wire = Part.makePolygon(points)
    return Part.Face(wire)


def _wire_is_fully_inside_face(face, wire, tol=0.02):
    """Return True when all wire vertices/midpoints lie on or inside the face."""
    if face is None or wire is None or not getattr(wire, "Edges", None):
        return False

    sample_points = []
    try:
        sample_points.extend(v.Point for v in wire.Vertexes)
    except Exception:
        return False

    for edge in wire.Edges:
        try:
            t0, t1 = edge.ParameterRange
            sample_points.append(edge.valueAt((t0 + t1) * 0.5))
        except Exception:
            try:
                sv = edge.Vertexes[0].Point
                ev = edge.Vertexes[-1].Point
                sample_points.append(
                    FreeCAD.Vector(
                        (sv.x + ev.x) * 0.5,
                        (sv.y + ev.y) * 0.5,
                        (sv.z + ev.z) * 0.5,
                    )
                )
            except Exception:
                continue

    for pt in sample_points:
        try:
            if not face.isInside(pt, tol, True):
                return False
        except Exception:
            return False
    return True


def _format_mm_value(value):
    """Format mm values compactly (e.g. 3, 5.75, 0.5)."""
    txt = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return txt if txt else "0"


def _in_exclusion_zone(center, width, length, exclusion_rects):
    """Check if a peg hole overlaps any exclusion rectangle."""
    hw = width / 2
    hl = length / 2
    peg_xmin = center.x - hw
    peg_xmax = center.x + hw
    peg_ymin = center.y - hl
    peg_ymax = center.y + hl

    for ex_xmin, ex_ymin, ex_xmax, ex_ymax in exclusion_rects:
        if (
            peg_xmin < ex_xmax
            and peg_xmax > ex_xmin
            and peg_ymin < ex_ymax
            and peg_ymax > ex_ymin
        ):
            return True

    return False
