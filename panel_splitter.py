# SPDX-License-Identifier: LGPL-2.1-or-later
"""
panel_splitter.py — Split oversized panels to fit the laser cutting envelope.

When a panel exceeds the effective cutting area (envelope minus margins),
split it into sub-panels with equal-interval cuts perpendicular to the
oversize axis.
"""

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import FreeCAD
import Part

_ENABLE_SPLITTER_WIRE_CORE = True


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class CuttingEnvelope:
    """Laser cutter bed / cutting envelope specification."""

    width: float = 300.0  # Envelope width in mm
    height: float = 300.0  # Envelope height in mm
    margin: float = 5.0  # Safety margin inset from each edge (mm)

    @property
    def effective_width(self):
        return max(1.0, self.width - 2 * self.margin)

    @property
    def effective_height(self):
        return max(1.0, self.height - 2 * self.margin)


@dataclass
class SplitLine:
    """A single split line across a panel."""

    position: float  # Distance along the split axis from panel origin (mm)
    axis: str  # "x" or "y" — which axis the split is perpendicular to
    is_manual: bool = False  # True if user-placed, False if auto-generated


@dataclass
class SubPanel:
    """A piece of a panel after splitting."""

    parent_label: str  # Label of the original panel
    piece_index: int  # 0-based index within the split
    piece_letter: str  # 'A', 'B', 'C', etc.
    face: object  # Part.Face — the sub-panel 2D geometry
    outline: object  # Part.Wire — outer wire
    width: float
    height: float
    offset_x: float = 0.0  # Offset from parent panel origin
    offset_y: float = 0.0
    split_edges: List[Tuple] = field(default_factory=list)
    # List of (start_point, end_point) for edges that were split (for joint generation)


# ---------------------------------------------------------------------------
# Main splitting functions
# ---------------------------------------------------------------------------


def compute_splits(panel_width, panel_height, envelope, exclusion_zones=None,
                   layer_count=1, joint_allowance=0.0, split_density=1.0):
    """
    Compute automatic split lines for a panel that doesn't fit the envelope.

    Args:
        panel_width: Panel width in mm.
        panel_height: Panel height in mm.
        envelope: CuttingEnvelope specification.
        exclusion_zones: Optional list of (position, width) tuples — regions
                         where splits should not be placed (e.g., joint zones).
        layer_count: Number of stagger layers.  When > 1 the split count is
                     increased so that even the worst-case staggered sub-panel
                     fits inside the envelope.
        joint_allowance: Extra space (mm) reserved per split edge for finger-
                         joint protrusions (typically ``material_thickness``).
        split_density: Additional split aggressiveness factor. Values > 1.0
                       force smaller/more pieces to improve nesting.

    Returns:
        List of SplitLine objects (may be empty if panel fits).
    """
    eff_w = envelope.effective_width
    eff_h = envelope.effective_height

    try:
        density = max(1.0, float(split_density))
    except Exception:
        density = 1.0

    x_oversize = panel_width > eff_w
    y_oversize = panel_height > eff_h

    x_pieces = (
        _compute_axis_piece_count(
            panel_width, eff_w,
            layer_count=layer_count,
            joint_allowance=joint_allowance,
        )
        if x_oversize else 1
    )
    y_pieces = (
        _compute_axis_piece_count(
            panel_height, eff_h,
            layer_count=layer_count,
            joint_allowance=joint_allowance,
        )
        if y_oversize else 1
    )

    # Apply density to the total piece grid, not each axis independently.
    # This avoids density^2 blow-up when both axes need splitting.
    if density > 1.0 and (x_oversize or y_oversize):
        x_pieces, y_pieces = _apply_density_to_piece_grid(
            panel_width, panel_height,
            eff_w, eff_h,
            x_pieces, y_pieces,
            x_oversize, y_oversize,
            density,
        )

    splits = []
    if x_oversize and x_pieces > 1:
        splits.extend(_axis_splits_from_piece_count(
            panel_width, x_pieces, "x", exclusion_zones
        ))
    if y_oversize and y_pieces > 1:
        splits.extend(_axis_splits_from_piece_count(
            panel_height, y_pieces, "y", exclusion_zones
        ))

    return splits


def _compute_axis_splits(panel_dim, envelope_dim, axis, exclusion_zones=None,
                         layer_count=1, joint_allowance=0.0, split_density=1.0):
    """Compute equal-interval splits along one axis.

    When *layer_count* > 1 the split positions will be staggered across
    layers.  The worst-case sub-panel size after staggering is:

        interval × (2L − 1) / L

    where L = layer_count and interval = panel_dim / num_pieces.
    We also reserve *joint_allowance* per split edge for finger-joint
    protrusions, so the usable envelope dimension is reduced accordingly.
    """
    num_pieces = _compute_axis_piece_count(
        panel_dim,
        envelope_dim,
        layer_count=layer_count,
        joint_allowance=joint_allowance,
    )

    try:
        density = max(1.0, float(split_density))
    except Exception:
        density = 1.0
    if density > 1.0 and num_pieces > 1:
        num_pieces = int(math.ceil(num_pieces * density))

    return _axis_splits_from_piece_count(
        panel_dim, num_pieces, axis, exclusion_zones
    )


def _compute_axis_piece_count(panel_dim, envelope_dim, layer_count=1, joint_allowance=0.0):
    """Return the minimum number of pieces needed along one axis."""
    # Reserve space for one finger-joint protrusion on the end piece
    # (the worst-case stagger piece is always at a panel end, so it
    # only has one split edge).
    usable = envelope_dim - joint_allowance
    if usable <= 0:
        usable = 1.0

    if layer_count > 1:
        # stagger factor: worst-case piece is (2L-1)/L * interval
        stagger_factor = (2 * layer_count - 1) / layer_count
        return max(1, int(math.ceil(panel_dim * stagger_factor / usable)))

    return max(1, int(math.ceil(panel_dim / usable)))


def _axis_splits_from_piece_count(panel_dim, num_pieces, axis, exclusion_zones=None):
    """Build split lines for a known piece count along an axis."""
    if num_pieces <= 1:
        return []

    interval = panel_dim / num_pieces
    splits = []
    for i in range(1, num_pieces):
        pos = interval * i

        if exclusion_zones:
            pos = _adjust_for_exclusions(pos, exclusion_zones, interval * 0.1)

        splits.append(SplitLine(position=pos, axis=axis, is_manual=False))
    return splits


def _apply_density_to_piece_grid(panel_width, panel_height, eff_w, eff_h,
                                 x_pieces, y_pieces, x_oversize, y_oversize, density):
    """Increase total grid pieces by density while avoiding per-axis blow-up."""
    target_total = int(math.ceil(float(x_pieces * y_pieces) * float(density)))
    if target_total <= x_pieces * y_pieces:
        return x_pieces, y_pieces

    x_cur = int(max(1, x_pieces))
    y_cur = int(max(1, y_pieces))

    while x_cur * y_cur < target_total:
        if x_oversize and not y_oversize:
            x_cur += 1
            continue
        if y_oversize and not x_oversize:
            y_cur += 1
            continue
        if not x_oversize and not y_oversize:
            break

        # Prefer splitting the axis with the larger current normalized tile size.
        ratio_x = (panel_width / x_cur) / max(1e-6, eff_w)
        ratio_y = (panel_height / y_cur) / max(1e-6, eff_h)
        if ratio_x >= ratio_y:
            x_cur += 1
        else:
            y_cur += 1

    return x_cur, y_cur


def _adjust_for_exclusions(position, exclusion_zones, max_shift):
    """Shift a split position to avoid exclusion zones."""
    for zone_pos, zone_width in exclusion_zones:
        zone_min = zone_pos - zone_width / 2
        zone_max = zone_pos + zone_width / 2

        if zone_min <= position <= zone_max:
            # Try shifting left or right
            shift_left = zone_min - position
            shift_right = zone_max - position

            if abs(shift_left) <= max_shift:
                return position + shift_left - 1.0  # 1mm clearance
            elif abs(shift_right) <= max_shift:
                return position + shift_right + 1.0
            # Can't avoid it — keep position as-is
    return position


def split_panel_face(face, splits, panel_width, panel_height):
    """
    Split a 2D panel face along the given split lines.

    Args:
        face: Part.Face — the panel face to split.
        splits: List of SplitLine objects.
        panel_width: Panel width in mm.
        panel_height: Panel height in mm.

    Returns:
        List of SubPanel objects.
    """
    if not splits:
        # No splitting needed — return the whole panel as one piece
        # Use provided panel dims (not bounding box) so pegs stay in
        # the nominal interior, unaffected by joint protrusions.
        return [
            SubPanel(
                parent_label="",  # Will be filled by caller
                piece_index=0,
                piece_letter="A",
                face=face,
                outline=face.OuterWire if hasattr(face, "OuterWire") else face.Wires[0],
                width=panel_width,
                height=panel_height,
                offset_x=0.0,
                offset_y=0.0,
            )
        ]

    # Separate splits by axis
    x_splits = sorted([s for s in splits if s.axis == "x"], key=lambda s: s.position)
    y_splits = sorted([s for s in splits if s.axis == "y"], key=lambda s: s.position)

    # Use the face's actual bounding box for outer bounds so that
    # L-joint extensions/knobs beyond the original panel dimensions
    # are not clipped by the splitting.
    bb = face.BoundBox
    PAD = 10.0  # Extra padding to ensure cuts go well beyond the face

    # The split positions along each axis, plus sentinels for the outermost pieces.
    x_positions = [s.position for s in x_splits]
    y_positions = [s.position for s in y_splits]

    # Build grid boundaries — split positions define interior boundaries;
    # the outer boundaries are inferred from the face bounding box.
    x_bounds = x_positions  # interior split lines only
    y_bounds = y_positions

    sub_panels = []
    piece_idx = 0

    # For each grid cell, extract the sub-panel by cutting away everything
    # outside the cell's region.  Using cut() instead of common() preserves
    # protrusions (knobs) that extend beyond the original panel dimensions.
    x_regions = _build_regions(x_bounds, bb.XMin - PAD, bb.XMax + PAD)
    y_regions = _build_regions(y_bounds, bb.YMin - PAD, bb.YMax + PAD)

    # Also build grid-cell rectangles based on original panel dims and split
    # positions.  These give the "nominal" dimensions of each piece before
    # any joint extensions/knobs, which is what peg placement needs.
    nominal_x_bounds = [0.0] + list(x_positions) + [panel_width]
    nominal_y_bounds = [0.0] + list(y_positions) + [panel_height]

    for yi, (y_lo, y_hi) in enumerate(y_regions):
        for xi, (x_lo, x_hi) in enumerate(x_regions):
            try:
                piece_shape = _cut_to_region(
                    face, bb, x_lo, x_hi, y_lo, y_hi, PAD
                )
                if piece_shape is None or not piece_shape.Faces:
                    continue

                piece_face = piece_shape
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Failed to split panel piece [{xi},{yi}]: {e}\n"
                )
                continue

            # Nominal (pre-joint) dimensions from the grid cell
            nom_x0 = nominal_x_bounds[xi]
            nom_x1 = nominal_x_bounds[xi + 1]
            nom_y0 = nominal_y_bounds[yi]
            nom_y1 = nominal_y_bounds[yi + 1]

            # Determine which edges are split edges (for joint generation)
            # Use nominal panel dimensions (not padded bounding box) so that
            # finger joints span only the real panel extent and teeth don't
            # protrude past the panel corners.
            split_edges = []
            if xi > 0:
                sx = x_positions[xi - 1]
                split_edges.append((
                    FreeCAD.Vector(sx, nom_y0, 0),
                    FreeCAD.Vector(sx, nom_y1, 0),
                ))
            if xi < len(x_regions) - 1:
                sx = x_positions[xi]
                split_edges.append((
                    FreeCAD.Vector(sx, nom_y0, 0),
                    FreeCAD.Vector(sx, nom_y1, 0),
                ))
            if yi > 0:
                sy = y_positions[yi - 1]
                split_edges.append((
                    FreeCAD.Vector(nom_x0, sy, 0),
                    FreeCAD.Vector(nom_x1, sy, 0),
                ))
            if yi < len(y_regions) - 1:
                sy = y_positions[yi]
                split_edges.append((
                    FreeCAD.Vector(nom_x0, sy, 0),
                    FreeCAD.Vector(nom_x1, sy, 0),
                ))

            piece_letter = chr(ord("A") + piece_idx)
            sub_panels.append(
                SubPanel(
                    parent_label="",
                    piece_index=piece_idx,
                    piece_letter=piece_letter,
                    face=piece_face,
                    outline=(piece_face.OuterWire
                             if hasattr(piece_face, "OuterWire")
                             else (piece_face.Wires[0]
                                   if piece_face.Wires
                                   else None)),
                    width=nom_x1 - nom_x0,
                    height=nom_y1 - nom_y0,
                    offset_x=nom_x0,
                    offset_y=nom_y0,
                    split_edges=split_edges,
                )
            )
            piece_idx += 1

    return sub_panels


def split_layer_outline(layer_outline, splits, panel_width, panel_height):
    """
    Split a LayerOutline into sub-panels.

    Args:
        layer_outline: LayerOutline from bricklayer.
        splits: List of SplitLine objects.
        panel_width, panel_height: Panel dimensions.

    Returns:
        List of SubPanel objects with parent_label set.
    """
    sub_panels = split_panel_face(
        layer_outline.face, splits, panel_width, panel_height
    )
    for sp in sub_panels:
        sp.parent_label = layer_outline.panel_label

    return sub_panels


# ---------------------------------------------------------------------------
# Splitting helpers
# ---------------------------------------------------------------------------


def _build_regions(split_positions, lower_sentinel, upper_sentinel):
    """
    Build a list of (lo, hi) ranges from interior split positions.

    For example, split_positions=[200] with sentinels (-10, 410)
    returns [(-10, 200), (200, 410)].
    """
    boundaries = [lower_sentinel] + list(split_positions) + [upper_sentinel]
    return [(boundaries[i], boundaries[i + 1])
            for i in range(len(boundaries) - 1)]


def _cut_to_region(face, face_bb, x_lo, x_hi, y_lo, y_hi, pad):
    """
    Extract a region from *face* by cutting away everything outside
    the rectangle [x_lo, x_hi] × [y_lo, y_hi].

    Uses ``cut()`` instead of ``common()`` because ``cut()`` correctly
    preserves protrusions (finger-joint knobs) in compound shapes
    that ``common()`` would lose.

    Returns the trimmed shape, or None if the result is empty.
    """
    V = FreeCAD.Vector

    if _ENABLE_SPLITTER_WIRE_CORE:
        wire_result = _clip_face_to_rect_wire_core(face, x_lo, x_hi, y_lo, y_hi)
        if wire_result is not None:
            return wire_result

    result = face

    # Cut away the region below y_lo
    if y_lo > face_bb.YMin - pad:
        bottom = _make_large_rect(
            face_bb.XMin - pad, face_bb.YMin - pad,
            face_bb.XMax + pad, y_lo, pad
        )
        result = result.cut(bottom)

    # Cut away the region above y_hi
    if y_hi < face_bb.YMax + pad:
        top = _make_large_rect(
            face_bb.XMin - pad, y_hi,
            face_bb.XMax + pad, face_bb.YMax + pad, pad
        )
        result = result.cut(top)

    # Cut away the region left of x_lo
    if x_lo > face_bb.XMin - pad:
        left = _make_large_rect(
            face_bb.XMin - pad, face_bb.YMin - pad,
            x_lo, face_bb.YMax + pad, pad
        )
        result = result.cut(left)

    # Cut away the region right of x_hi
    if x_hi < face_bb.XMax + pad:
        right = _make_large_rect(
            x_hi, face_bb.YMin - pad,
            face_bb.XMax + pad, face_bb.YMax + pad, pad
        )
        result = result.cut(right)

    if not result.Faces:
        return None

    return result


def _make_large_rect(x_min, y_min, x_max, y_max, pad):
    """Create a Part.Face rectangle for cutting."""
    V = FreeCAD.Vector
    wire = Part.makePolygon([
        V(x_min, y_min, 0),
        V(x_max, y_min, 0),
        V(x_max, y_max, 0),
        V(x_min, y_max, 0),
        V(x_min, y_min, 0),
    ])
    return Part.Face(wire)


def _clip_face_to_rect_wire_core(face, x_min, x_max, y_min, y_max):
    """Clip a simple planar face against an axis-aligned rectangle via wires."""
    if face is None:
        return None
    if x_max <= x_min or y_max <= y_min:
        return None

    points = _outer_polygon_points_xy(face)
    if points is None or len(points) < 3:
        return None

    clipped = _clip_polygon_to_rect(points, x_min, x_max, y_min, y_max)
    if clipped is None or len(clipped) < 3:
        return None

    try:
        wire = Part.makePolygon(clipped + [clipped[0]])
        clipped_face = Part.Face(wire)
        if float(getattr(clipped_face, "Area", 0.0) or 0.0) <= 1e-9:
            return None
        return clipped_face
    except Exception:
        return None


def _outer_polygon_points_xy(face):
    """Return ordered XY vertices for a simple outer wire, else None."""
    try:
        outer = face.OuterWire if hasattr(face, "OuterWire") else face.Wires[0]
    except Exception:
        return None

    # Conservative guard: only wire-core clip simple single-wire polygon faces.
    wires = list(getattr(face, "Wires", []) or [])
    if len(wires) != 1:
        return None

    # Prefer OCCT-provided ordered vertex sequence.
    points = []
    ordered_verts = list(getattr(outer, "OrderedVertexes", []) or [])
    if ordered_verts:
        for v in ordered_verts:
            try:
                p = v.Point
                points.append(FreeCAD.Vector(float(p.x), float(p.y), 0.0))
            except Exception:
                return None
    else:
        for edge in getattr(outer, "Edges", []) or []:
            try:
                verts = list(getattr(edge, "Vertexes", []) or [])
                if len(verts) < 2:
                    return None
                p = verts[0].Point
                points.append(FreeCAD.Vector(float(p.x), float(p.y), 0.0))
            except Exception:
                return None

    # Conservative: skip non-linear edges in wire-core clip path.
    for edge in getattr(outer, "Edges", []) or []:
        curve = getattr(edge, "Curve", None)
        curve_type = str(getattr(curve, "__class__", type(curve)).__name__)
        if curve_type and "Line" not in curve_type:
            return None

    if len(points) < 3:
        return None
    return _dedupe_polygon_points(points)


def _dedupe_polygon_points(points, tol=1e-9):
    """Remove consecutive duplicate points from a polygon point list."""
    if not points:
        return []
    out = [FreeCAD.Vector(points[0])]
    for p in points[1:]:
        if out[-1].sub(p).Length <= tol:
            continue
        out.append(FreeCAD.Vector(p))
    if len(out) > 1 and out[0].sub(out[-1]).Length <= tol:
        out.pop()
    return out


def _clip_polygon_to_rect(points, x_min, x_max, y_min, y_max):
    """Sutherland-Hodgman clip of polygon points to an axis-aligned rectangle."""
    if not points or len(points) < 3:
        return None

    clipped = list(points)
    clipped = _clip_polygon_boundary(
        clipped,
        inside_fn=lambda p: float(p.x) >= float(x_min) - 1e-9,
        intersect_fn=lambda s, e: _intersect_with_x(s, e, x_min),
    )
    clipped = _clip_polygon_boundary(
        clipped,
        inside_fn=lambda p: float(p.x) <= float(x_max) + 1e-9,
        intersect_fn=lambda s, e: _intersect_with_x(s, e, x_max),
    )
    clipped = _clip_polygon_boundary(
        clipped,
        inside_fn=lambda p: float(p.y) >= float(y_min) - 1e-9,
        intersect_fn=lambda s, e: _intersect_with_y(s, e, y_min),
    )
    clipped = _clip_polygon_boundary(
        clipped,
        inside_fn=lambda p: float(p.y) <= float(y_max) + 1e-9,
        intersect_fn=lambda s, e: _intersect_with_y(s, e, y_max),
    )
    if not clipped or len(clipped) < 3:
        return None
    return _dedupe_polygon_points(clipped)


def _clip_polygon_boundary(points, inside_fn, intersect_fn):
    """Clip polygon against one half-plane boundary."""
    if not points:
        return []

    output = []
    s = points[-1]
    s_inside = bool(inside_fn(s))
    for e in points:
        e_inside = bool(inside_fn(e))
        if e_inside:
            if not s_inside:
                ip = intersect_fn(s, e)
                if ip is not None:
                    output.append(ip)
            output.append(FreeCAD.Vector(e))
        elif s_inside:
            ip = intersect_fn(s, e)
            if ip is not None:
                output.append(ip)
        s = e
        s_inside = e_inside
    return output


def _intersect_with_x(start, end, x_const):
    """Intersect segment with vertical line x = x_const."""
    try:
        sx = float(start.x)
        sy = float(start.y)
        ex = float(end.x)
        ey = float(end.y)
        x_const = float(x_const)
    except Exception:
        return None
    dx = ex - sx
    if abs(dx) <= 1e-12:
        return None
    t = (x_const - sx) / dx
    t = max(0.0, min(1.0, t))
    return FreeCAD.Vector(
        sx + dx * t,
        sy + (ey - sy) * t,
        0.0,
    )


def _intersect_with_y(start, end, y_const):
    """Intersect segment with horizontal line y = y_const."""
    try:
        sx = float(start.x)
        sy = float(start.y)
        ex = float(end.x)
        ey = float(end.y)
        y_const = float(y_const)
    except Exception:
        return None
    dy = ey - sy
    if abs(dy) <= 1e-12:
        return None
    t = (y_const - sy) / dy
    t = max(0.0, min(1.0, t))
    return FreeCAD.Vector(
        sx + (ex - sx) * t,
        sy + dy * t,
        0.0,
    )
