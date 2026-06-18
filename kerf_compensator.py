# SPDX-License-Identifier: LGPL-2.1-or-later
"""
kerf_compensator.py — Apply laser kerf compensation to cut outlines.

Offsets all cut edges by kerf_width / 2:
  - Outward for external perimeters and tab knobs
  - Inward for sockets, slots, and peg holes
"""

from typing import List, Optional

import FreeCAD
import Part


def apply_kerf_compensation(face, kerf_width, inner_kerf_width=None):
    """
    Apply kerf compensation to a 2D face.

    The outer wire is offset outward (enlarged) by kerf/2, and any inner
    wires (holes, slots, sockets) are offset inward (enlarged hole) by kerf/2.

    Args:
        face: Part.Face — the 2D panel face with all features.
        kerf_width: Laser beam kerf width in mm.
        inner_kerf_width: Optional kerf override for inner wires (holes).
                         If None, uses kerf_width.

    Returns:
        Modified Part.Face with kerf compensation applied.
    """
    if kerf_width <= 0:
        return face

    outer_offset = kerf_width / 2
    if inner_kerf_width is None:
        inner_kerf_width = kerf_width
    inner_offset = max(0.0, float(inner_kerf_width)) / 2.0

    try:
        # Get outer wire and inner wires
        outer_wire = face.OuterWire if hasattr(face, "OuterWire") else face.Wires[0]
        inner_wires = [w for w in face.Wires if not w.isSame(outer_wire)]

        # Offset outer wire outward (positive offset = outward for CCW wires)
        outer_compensated = _offset_wire(outer_wire, outer_offset)

        # Offset inner wires inward (shrinking drawn holes) so that after
        # the laser kerf enlarges the physical hole, it matches nominal.
        # Inner wires are CW; negative offset moves the boundary toward
        # the hole center, making the drawn hole smaller.
        inner_compensated = []
        for wire in inner_wires:
            compensated = _offset_wire(wire, -inner_offset)
            if compensated:
                inner_compensated.append(compensated)

        # Rebuild face
        if inner_compensated:
            all_wires = [outer_compensated] + inner_compensated
            return Part.Face(all_wires)
        else:
            return Part.Face(outer_compensated)

    except Exception as e:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Kerf compensation failed, using uncompensated geometry: {e}\n"
        )
        return face


def apply_kerf_to_wire(wire, kerf_width, direction="outward"):
    """
    Apply kerf compensation to a single wire.

    Args:
        wire: Part.Wire to offset.
        kerf_width: Kerf width in mm.
        direction: "outward" (enlarge) or "inward" (shrink).

    Returns:
        Offset Part.Wire.
    """
    if kerf_width <= 0:
        return wire

    offset = kerf_width / 2
    if direction == "inward":
        offset = -offset

    return _offset_wire(wire, offset)


def _offset_wire(wire, offset):
    """
    Offset a 2D wire by the given distance.

    Positive offset = outward (for CCW wires) / inward (for CW wires).
    Uses Part's makeOffset2D which delegates to OCCT's BRepOffsetAPI_MakeOffset.

    Args:
        wire: Part.Wire on the XY plane.
        offset: Offset distance in mm (positive = outward for CCW).

    Returns:
        Offset Part.Wire.
    """
    try:
        result = wire.makeOffset2D(offset)
        if result and result.Edges:
            return result
    except Exception:
        pass

    # Fallback: try with different join type
    try:
        result = wire.makeOffset2D(offset, join=1)  # Arc join
        if result and result.Edges:
            return result
    except Exception:
        pass

    # Last resort: return original
    FreeCAD.Console.PrintWarning(
        f"LaserLap: Wire offset by {offset:.3f}mm failed, using original\n"
    )
    return wire


def compensate_peg_hole(hole_face, kerf_width):
    """
    Apply kerf compensation to a peg hole.

    Peg holes need to be enlarged (inward offset) so the cut hole matches
    the intended size after the kerf removes material.

    Args:
        hole_face: Part.Face of the peg hole.
        kerf_width: Kerf width in mm.

    Returns:
        Enlarged Part.Face.
    """
    if kerf_width <= 0:
        return hole_face

    try:
        wire = hole_face.OuterWire if hasattr(hole_face, "OuterWire") else hole_face.Wires[0]
        enlarged = _offset_wire(wire, kerf_width / 2)
        return Part.Face(enlarged)
    except Exception:
        return hole_face


def compensate_peg_piece(peg_face, kerf_width):
    """
    Apply kerf compensation to a peg piece (loose dowel).

    Peg pieces need to be shrunk (inward offset) so the actual cut piece
    matches the intended size after the kerf removes material.

    Args:
        peg_face: Part.Face of the peg piece.
        kerf_width: Kerf width in mm.

    Returns:
        Shrunk Part.Face.
    """
    if kerf_width <= 0:
        return peg_face

    try:
        wire = peg_face.OuterWire if hasattr(peg_face, "OuterWire") else peg_face.Wires[0]
        shrunk = _offset_wire(wire, -kerf_width / 2)
        return Part.Face(shrunk)
    except Exception:
        return peg_face
