# SPDX-License-Identifier: LGPL-2.1-or-later
"""
conftest.py — Shared fixtures and setup for LaserLap tests.

These tests require FreeCAD to be importable. Run them either:
  1. Inside FreeCAD's built-in Python: FreeCADCmd -t tests/
  2. With pytest using the FreeCAD build on sys.path:
       PYTHONPATH=/path/to/FreeCAD/build/lib pytest tests/
"""

import os
import sys

# Ensure the LaserLap package root is on sys.path so modules can be imported
LASERLAP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LASERLAP_ROOT not in sys.path:
    sys.path.insert(0, LASERLAP_ROOT)

# Add FreeCAD build lib to path if not already available
FREECAD_BUILD_LIB = os.path.expanduser("~/FreeCADNesting/build/lib")
if os.path.isdir(FREECAD_BUILD_LIB) and FREECAD_BUILD_LIB not in sys.path:
    sys.path.insert(0, FREECAD_BUILD_LIB)

import FreeCAD
import Part

import pytest


# ---------------------------------------------------------------------------
# Geometry builder helpers
# ---------------------------------------------------------------------------


def make_flat_box(doc, label, width, height, thickness, placement=None):
    """
    Create a flat rectangular solid (sheet / plate) in the document.

    Returns the document object.
    """
    shape = Part.makeBox(width, height, thickness)
    if placement:
        shape.Placement = placement
    obj = doc.addObject("Part::Feature", label)
    obj.Label = label
    obj.Shape = shape
    doc.recompute()
    return obj


def make_l_corner_pair(doc, wall_thickness=6.0, wall_len=100.0, wall_height=50.0):
    """
    Create two flat walls meeting at an L-corner (90° butt joint).

    Wall A runs along the X axis.
    Wall B runs along the Y axis.
    They share overlap volume at the corner.

    Returns (wall_a, wall_b).
    """
    # Wall A: a plate along XZ, lying flat → width=wall_len, height=wall_height
    # In 3D: X=0..wall_len, Y=0..wall_thickness, Z=0..wall_height
    a = make_flat_box(doc, "WallA", wall_len, wall_thickness, wall_height)

    # Wall B: a plate along YZ, butting against the end of A
    # In 3D: X=wall_len - wall_thickness..wall_len, Y=0..wall_len, Z=0..wall_height
    b_shape = Part.makeBox(wall_thickness, wall_len, wall_height)
    b_shape.Placement = FreeCAD.Placement(
        FreeCAD.Vector(wall_len - wall_thickness, 0, 0),
        FreeCAD.Rotation(),
    )
    b = doc.addObject("Part::Feature", "WallB")
    b.Label = "WallB"
    b.Shape = b_shape
    doc.recompute()
    return a, b


def make_t_joint_pair(doc, wall_thickness=6.0, wall_len=100.0,
                       wall_height=50.0, divider_pos=50.0):
    """
    Create a wall with a divider making a T-joint.

    Wall runs along the X axis.
    Divider is perpendicular, meeting the wall's inner face at divider_pos.

    Returns (wall, divider).
    """
    # Wall: X=0..wall_len, Y=0..wall_thickness, Z=0..wall_height
    wall = make_flat_box(doc, "Wall", wall_len, wall_thickness, wall_height)

    # Divider: perpendicular to wall, coming from Y direction
    div_shape = Part.makeBox(wall_thickness, wall_len / 2, wall_height)
    div_shape.Placement = FreeCAD.Placement(
        FreeCAD.Vector(divider_pos - wall_thickness / 2, 0, 0),
        FreeCAD.Rotation(),
    )
    div = doc.addObject("Part::Feature", "Divider")
    div.Label = "Divider"
    div.Shape = div_shape
    doc.recompute()
    return wall, div


def make_pillar(doc, side=50.0, wall_thickness=6.0, height=400.0):
    """
    Create a rectangular pillar from four walls: A (bottom), B (right),
    C (top), D (left).  Each wall is *wall_thickness* mm thick and they
    overlap at the corners by half the wall_thickness.

    Returns (A, B, C, D).
    """
    ht = wall_thickness / 2.0
    A = make_flat_box(doc, "A", side, wall_thickness, height,
                       FreeCAD.Placement(FreeCAD.Vector(0, -ht, 0),
                                          FreeCAD.Rotation()))
    b_shape = Part.makeBox(wall_thickness, side, height)
    b_shape.Placement = FreeCAD.Placement(
        FreeCAD.Vector(side - ht, 0, 0), FreeCAD.Rotation())
    B = doc.addObject("Part::Feature", "B")
    B.Label = "B"
    B.Shape = b_shape
    doc.recompute()

    C = make_flat_box(doc, "C", side, wall_thickness, height,
                       FreeCAD.Placement(FreeCAD.Vector(0, side - ht, 0),
                                          FreeCAD.Rotation()))

    d_shape = Part.makeBox(wall_thickness, side, height)
    d_shape.Placement = FreeCAD.Placement(
        FreeCAD.Vector(-ht, 0, 0), FreeCAD.Rotation())
    D = doc.addObject("Part::Feature", "D")
    D.Label = "D"
    D.Shape = d_shape
    doc.recompute()

    return A, B, C, D


def make_x_joint_pair(doc, thickness=6.0, length=100.0, height=50.0):
    """
    Create two crossing dividers making an X-joint.

    Returns (divider_a, divider_b).
    """
    # Divider A: along X, centered at origin
    a = make_flat_box(doc, "DivA", length, thickness, height,
                       FreeCAD.Placement(FreeCAD.Vector(0, (length - thickness) / 2, 0),
                                          FreeCAD.Rotation()))

    # Divider B: along Y, crossing A at center
    b_shape = Part.makeBox(thickness, length, height)
    b_shape.Placement = FreeCAD.Placement(
        FreeCAD.Vector((length - thickness) / 2, 0, 0),
        FreeCAD.Rotation(),
    )
    b = doc.addObject("Part::Feature", "DivB")
    b.Label = "DivB"
    b.Shape = b_shape
    doc.recompute()
    return a, b


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fresh_doc():
    """Create a fresh FreeCAD document for each test, cleaned up afterward."""
    doc = FreeCAD.newDocument("TestDoc")
    yield doc
    FreeCAD.closeDocument(doc.Name)
