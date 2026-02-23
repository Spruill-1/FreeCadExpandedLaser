# SPDX-License-Identifier: LGPL-2.1-or-later
"""
panel_extractor.py — Extract flat panels from 3D bodies.

Given a set of flat solid bodies (e.g., plywood sheets positioned in 3D space),
validates each is a flat body, auto-detects thickness, computes layer count, and
transforms the primary face to the XY plane as a 2D outline.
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
class Panel:
    """Represents one extracted flat panel from a 3D body."""

    label: str  # Human-readable name (from document object label)
    body: object  # Reference to the original FreeCAD document object
    outline: object  # Part.Wire — the 2D outline on the XY plane
    face_2d: object  # Part.Face — the 2D face on the XY plane
    thickness: float  # Material thickness of this body (mm)
    layer_count: int  # Number of layers = body_thickness / material_thickness
    width: float  # Panel dimension along X (after flattening)
    height: float  # Panel dimension along Y (after flattening)
    normal: "FreeCAD.Vector" = None  # Original face normal in 3D
    placement_3d: "FreeCAD.Placement" = None  # Transform from 2D back to 3D
    transform_to_2d: "FreeCAD.Matrix" = None  # 3D → 2D transform matrix
    face_3d: object = None  # The original 3D primary face


# ---------------------------------------------------------------------------
# Core functions
# ---------------------------------------------------------------------------


def validate_flat_body(shape, tolerance=0.1):
    """
    Check that a shape is a flat body: a solid/shell with exactly two large
    parallel planar faces and thin edge faces.

    Returns (is_valid, primary_face, opposite_face, thickness, error_msg).
    """
    if not shape.Solids and not shape.Shells:
        return False, None, None, 0.0, "Shape has no solids or shells"

    # Get all planar faces
    planar_faces = []
    for i, face in enumerate(shape.Faces):
        surface = face.Surface
        if hasattr(surface, "isPlanar") and surface.isPlanar():
            planar_faces.append((i, face))
        elif surface.TypeId == "Part::GeomPlane":
            planar_faces.append((i, face))

    if len(planar_faces) < 2:
        return False, None, None, 0.0, f"Only {len(planar_faces)} planar faces found, need at least 2"

    # Sort by area descending — the two largest should be the main faces
    planar_faces.sort(key=lambda x: x[1].Area, reverse=True)

    # Find the two largest faces that are parallel to each other
    for i in range(len(planar_faces)):
        face_a = planar_faces[i][1]
        normal_a = _face_normal(face_a)
        for j in range(i + 1, len(planar_faces)):
            face_b = planar_faces[j][1]
            normal_b = _face_normal(face_b)

            # Check if normals are parallel (same or opposite direction)
            dot = abs(normal_a.dot(normal_b))
            if dot > 1.0 - tolerance * 0.01:  # Nearly parallel
                # Compute thickness as distance between face planes
                thickness = _distance_between_parallel_faces(face_a, face_b, normal_a)
                if thickness < tolerance:
                    continue  # Faces are coplanar, skip

                return True, face_a, face_b, thickness, None

    return False, None, None, 0.0, "No pair of parallel planar faces found"


def compute_layer_count(body_thickness, material_thickness, warn_tolerance=0.1):
    """
    Compute number of layers from body thickness / material thickness.

    Returns (layer_count, is_exact, remainder).
    """
    if material_thickness <= 0:
        raise ValueError("Material thickness must be positive")

    ratio = body_thickness / material_thickness
    layer_count = round(ratio)
    remainder = abs(ratio - layer_count)
    is_exact = remainder < warn_tolerance

    if layer_count < 1:
        layer_count = 1
        is_exact = False

    return layer_count, is_exact, remainder


def flatten_face_to_xy(face, normal=None):
    """
    Transform a 3D planar face to the XY plane (Z=0).

    Returns (face_2d, outline_wire, transform_matrix, inverse_matrix).
    """
    if normal is None:
        normal = _face_normal(face)

    # Compute rotation that maps the face normal to the Z axis
    z_axis = FreeCAD.Vector(0, 0, 1)
    rotation = FreeCAD.Rotation(normal, z_axis)

    # Build the transformation matrix
    mat = FreeCAD.Matrix()
    # Apply the rotation
    rot_mat = rotation.toMatrix()

    # Rotate the face
    face_copy = face.copy()
    face_copy.transformShape(rot_mat)

    # Now the face should be (approximately) in the XY plane
    # Translate so the bounding box minimum is at the origin
    bb = face_copy.BoundBox
    translation = FreeCAD.Vector(-bb.XMin, -bb.YMin, -bb.ZMin)
    face_copy.translate(translation)

    # Build the combined transform matrix
    trans_mat = FreeCAD.Matrix()
    trans_mat.move(translation)
    transform = trans_mat.multiply(rot_mat)

    # Flatten to Z=0 (remove any small Z residuals)
    face_2d = _flatten_z(face_copy)

    # Extract the outer wire
    if face_2d.Wires:
        outline = face_2d.Wires[0]  # Outer wire is first
    else:
        outline = Part.Wire(face_2d.Edges)

    # Compute inverse transform (2D → 3D)
    inverse = transform.inverse()

    return face_2d, outline, transform, inverse


def extract_panel(doc_object, material_thickness):
    """
    Extract a Panel from a FreeCAD document object.

    Args:
        doc_object: FreeCAD document object with a .Shape attribute.
        material_thickness: User-specified material thickness in mm.

    Returns:
        Panel object, or raises ValueError with details.
    """
    shape = doc_object.Shape

    # Validate flat body
    is_valid, primary_face, opposite_face, thickness, err = validate_flat_body(shape)
    if not is_valid:
        raise ValueError(f"Body '{doc_object.Label}' is not a valid flat body: {err}")

    # Compute layer count
    layer_count, is_exact, remainder = compute_layer_count(thickness, material_thickness)
    if not is_exact:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Body '{doc_object.Label}' thickness {thickness:.2f}mm is not an "
            f"exact multiple of material thickness {material_thickness:.2f}mm "
            f"(ratio={thickness / material_thickness:.2f}, using {layer_count} layers)\n"
        )

    # Get face normal
    normal = _face_normal(primary_face)

    # Flatten to XY
    face_2d, outline, transform, inverse = flatten_face_to_xy(primary_face, normal)

    # Get dimensions
    bb = face_2d.BoundBox
    width = bb.XLength
    height = bb.YLength

    return Panel(
        label=doc_object.Label,
        body=doc_object,
        outline=outline,
        face_2d=face_2d,
        thickness=thickness,
        layer_count=layer_count,
        width=width,
        height=height,
        normal=normal,
        placement_3d=FreeCAD.Placement(inverse),
        transform_to_2d=transform,
        face_3d=primary_face,
    )


def extract_panels(doc_objects, material_thickness):
    """
    Extract panels from a list of document objects.

    Returns (panels, warnings) where warnings is a list of strings.
    """
    panels = []
    warnings = []

    for obj in doc_objects:
        if not hasattr(obj, "Shape"):
            warnings.append(f"'{obj.Label}' has no Shape, skipping")
            continue
        try:
            panel = extract_panel(obj, material_thickness)
            panels.append(panel)
        except ValueError as e:
            warnings.append(str(e))

    return panels, warnings


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _face_normal(face):
    """Get the outward normal of a planar face at its center of mass."""
    uv = face.Surface.parameter(face.CenterOfMass)
    return face.normalAt(uv[0], uv[1])


def _distance_between_parallel_faces(face_a, face_b, normal):
    """Compute the distance between two parallel planar faces along their normal."""
    # Project center of mass of each face onto the normal direction
    com_a = face_a.CenterOfMass
    com_b = face_b.CenterOfMass
    diff = com_b.sub(com_a)
    return abs(diff.dot(normal))


def _flatten_z(shape):
    """
    Flatten a shape to Z=0 by projecting all points onto the XY plane.
    Creates a new face from the flattened wires.
    """
    new_wires = []
    for wire in shape.Wires:
        new_edges = []
        for edge in wire.Edges:
            # Get edge vertices
            v1 = edge.Vertexes[0].Point
            v2 = edge.Vertexes[-1].Point

            p1 = FreeCAD.Vector(v1.x, v1.y, 0)
            p2 = FreeCAD.Vector(v2.x, v2.y, 0)

            if p1.distanceToPoint(p2) < 1e-6:
                continue

            curve = edge.Curve
            type_id = curve.TypeId if hasattr(curve, "TypeId") else type(curve).__name__

            if "Line" in type_id:
                new_edges.append(Part.makeLine(p1, p2))
            elif "Circle" in type_id or "Arc" in type_id:
                # For arcs/circles, sample points and create a BSpline
                params = edge.ParameterRange
                n_samples = max(8, int(abs(params[1] - params[0]) / (math.pi / 8)))
                points = []
                for i in range(n_samples + 1):
                    t = params[0] + (params[1] - params[0]) * i / n_samples
                    pt = edge.valueAt(t)
                    points.append(FreeCAD.Vector(pt.x, pt.y, 0))
                if len(points) >= 2:
                    try:
                        bspline = Part.BSplineCurve()
                        bspline.interpolate(points)
                        new_edges.append(bspline.toShape())
                    except Exception:
                        new_edges.append(Part.makeLine(p1, p2))
            elif "BSpline" in type_id or "Bezier" in type_id:
                params = edge.ParameterRange
                n_samples = max(8, int(abs(params[1] - params[0]) * 4))
                points = []
                for i in range(n_samples + 1):
                    t = params[0] + (params[1] - params[0]) * i / n_samples
                    pt = edge.valueAt(t)
                    points.append(FreeCAD.Vector(pt.x, pt.y, 0))
                if len(points) >= 2:
                    try:
                        bspline = Part.BSplineCurve()
                        bspline.interpolate(points)
                        new_edges.append(bspline.toShape())
                    except Exception:
                        new_edges.append(Part.makeLine(p1, p2))
            else:
                # Fallback: straight line
                new_edges.append(Part.makeLine(p1, p2))

        if new_edges:
            try:
                new_wire = Part.Wire(new_edges)
                new_wires.append(new_wire)
            except Exception:
                pass

    if not new_wires:
        raise ValueError("Could not flatten shape to Z=0")

    # First wire is outer boundary, rest are holes
    try:
        if len(new_wires) == 1:
            return Part.Face(new_wires[0])
        else:
            return Part.Face(new_wires)
    except Exception:
        return Part.Face(new_wires[0])
