# SPDX-License-Identifier: LGPL-2.1-or-later
"""
label_generator.py — Generate laser-engraved assembly labels for panels.

Places text labels (panel name + layer + piece ID) on the inside face of
each sub-panel. Labels are output as separate wire geometry on an "Engrave"
layer, distinct from cut geometry.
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
class LabelParams:
    """Parameters for label generation."""

    enabled: bool = True
    font_height: float = 5.0  # Text height in mm
    font_name: str = ""  # Empty = FreeCAD default font
    cut_color: str = "#FF0000"  # DXF/SVG color for cut lines
    engrave_color: str = "#0000FF"  # DXF/SVG color for engrave lines
    margin: float = 3.0  # Minimum distance from label to panel edge (mm)


@dataclass
class PanelLabel:
    """A generated label for one panel piece."""

    text: str  # Label text, e.g., "Front-L1-A"
    position: "FreeCAD.Vector"  # Center position on the panel (2D)
    wires: List[object] = field(default_factory=list)  # Part.Wire objects for the text
    font_height: float = 5.0


# ---------------------------------------------------------------------------
# Main functions
# ---------------------------------------------------------------------------


def generate_label_text(panel_label, layer_index, piece_letter=""):
    """
    Generate the label text string for a panel piece.

    Format: "PanelName-L{layer}-{piece}" e.g., "Front-L1-A"
    If no splitting (single piece), omit the piece letter: "Front-L1"

    Args:
        panel_label: Name of the panel (from document object label).
        layer_index: 0-based layer index.
        piece_letter: Piece letter ('A', 'B', etc.) or empty for unsplit panels.

    Returns:
        Label text string.
    """
    # Truncate long panel names
    name = panel_label[:12] if len(panel_label) > 12 else panel_label

    layer_str = f"L{layer_index + 1}"

    if piece_letter:
        return f"{name}-{layer_str}-{piece_letter}"
    else:
        return f"{name}-{layer_str}"


def compute_label_position(face, margin=3.0):
    """
    Compute the best position for a label within a panel face.

    Places the label at the center of the face's interior, offset from
    edges and avoiding holes.

    Args:
        face: Part.Face — the panel piece face.
        margin: Minimum distance from edge.

    Returns:
        FreeCAD.Vector — label center position.
    """
    bb = face.BoundBox
    center = FreeCAD.Vector(
        (bb.XMin + bb.XMax) / 2,
        (bb.YMin + bb.YMax) / 2,
        0,
    )

    # Verify the center is inside the face
    if _point_in_face(center, face):
        return center

    # If center is not inside (e.g., L-shaped piece), find a valid point
    # by searching a grid within the bounding box
    step = min(bb.XLength, bb.YLength) / 10
    best_point = center
    best_dist = 0

    for xi in range(11):
        for yi in range(11):
            x = bb.XMin + margin + (bb.XLength - 2 * margin) * xi / 10
            y = bb.YMin + margin + (bb.YLength - 2 * margin) * yi / 10
            pt = FreeCAD.Vector(x, y, 0)

            if _point_in_face(pt, face):
                # Prefer points closer to the center
                dist = pt.distanceToPoint(center)
                if best_dist == 0 or dist < best_dist:
                    best_point = pt
                    best_dist = dist

    return best_point


def create_label_wires(text, position, font_height, font_name=""):
    """
    Create wire outlines for label text.

    Uses Part.makeWireString to convert text to wire geometry.

    Args:
        text: Label text string.
        position: Center position for the label (Vector).
        font_height: Text height in mm.
        font_name: Font file path (empty for default).

    Returns:
        List of Part.Wire objects representing the text.
    """
    try:
        # Part.makeWireString returns a list of lists of wires (one per character)
        if font_name:
            char_wires = Part.makeWireString(text, font_name, font_height)
        else:
            # Use FreeCAD's default font — try common paths
            char_wires = _make_wire_string_default(text, font_height)

        if not char_wires:
            return _make_fallback_label(text, position, font_height)

        # Flatten the list of lists
        all_wires = []
        for char_wire_list in char_wires:
            if isinstance(char_wire_list, list):
                all_wires.extend(char_wire_list)
            else:
                all_wires.append(char_wire_list)

        if not all_wires:
            return _make_fallback_label(text, position, font_height)

        # Compute the bounding box of all text wires
        compound = Part.Compound([w for w in all_wires if w.Edges])
        if not compound.Edges:
            return _make_fallback_label(text, position, font_height)

        text_bb = compound.BoundBox
        text_center = FreeCAD.Vector(
            (text_bb.XMin + text_bb.XMax) / 2,
            (text_bb.YMin + text_bb.YMax) / 2,
            0,
        )

        # Translate to center on the target position
        offset = position.sub(text_center)
        translated_wires = []
        for wire in all_wires:
            if wire.Edges:
                w_copy = wire.copy()
                w_copy.translate(offset)
                translated_wires.append(w_copy)

        return translated_wires

    except Exception as e:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Failed to create text wires for '{text}': {e}\n"
        )
        return _make_fallback_label(text, position, font_height)


def generate_label(panel_label, layer_index, piece_letter, face, params=None):
    """
    Generate a complete label for a panel piece.

    Args:
        panel_label: Panel name.
        layer_index: 0-based layer index.
        piece_letter: Piece letter or "".
        face: Part.Face of the panel piece.
        params: LabelParams.

    Returns:
        PanelLabel object, or None if labels are disabled.
    """
    if params is None:
        params = LabelParams()

    if not params.enabled:
        return None

    text = generate_label_text(panel_label, layer_index, piece_letter)
    position = compute_label_position(face, params.margin)
    wires = create_label_wires(text, position, params.font_height, params.font_name)

    return PanelLabel(
        text=text,
        position=position,
        wires=wires,
        font_height=params.font_height,
    )


def determine_inside_face_normal(body, all_bodies):
    """
    Determine which face normal points "inside" the enclosure.

    Heuristic: the inside face normal points toward the geometric center
    (centroid) of all bodies' bounding boxes.

    Args:
        body: The FreeCAD document object.
        all_bodies: List of all FreeCAD document objects in the assembly.

    Returns:
        FreeCAD.Vector — the inward-pointing normal.
    """
    # Compute assembly centroid
    centroids = []
    for b in all_bodies:
        if hasattr(b, "Shape"):
            bb = b.Shape.BoundBox
            centroids.append(
                FreeCAD.Vector(bb.Center.x, bb.Center.y, bb.Center.z)
            )

    if not centroids:
        return FreeCAD.Vector(0, 0, 1)

    assembly_center = FreeCAD.Vector(
        sum(c.x for c in centroids) / len(centroids),
        sum(c.y for c in centroids) / len(centroids),
        sum(c.z for c in centroids) / len(centroids),
    )

    # Find the face normal that points most toward the assembly center
    body_center = FreeCAD.Vector(
        body.Shape.BoundBox.Center.x,
        body.Shape.BoundBox.Center.y,
        body.Shape.BoundBox.Center.z,
    )

    toward_center = assembly_center.sub(body_center)
    if toward_center.Length < 1e-6:
        return FreeCAD.Vector(0, 0, 1)
    toward_center.normalize()

    return toward_center


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _point_in_face(point, face):
    """Check if a 2D point is inside a face (approximately)."""
    try:
        # Use a small vertical line and check intersection
        dist = face.distToShape(Part.Vertex(point))
        return dist[0] < 0.1  # Within 0.1mm = inside
    except Exception:
        return True  # Assume inside if check fails


def _make_wire_string_default(text, height):
    """Try to create wire string using common default font paths."""
    import os

    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "C:/Windows/Fonts/arial.ttf",
    ]

    # Try FreeCAD's resource path
    try:
        fc_path = FreeCAD.getResourceDir()
        font_paths.insert(0, os.path.join(fc_path, "Mod", "Draft", "Resources", "fonts", "DroidSans.ttf"))
    except Exception:
        pass

    for font_path in font_paths:
        if os.path.exists(font_path):
            try:
                result = Part.makeWireString(text, font_path, height)
                if result:
                    return result
            except Exception:
                continue

    return None


def _make_fallback_label(text, position, font_height):
    """
    Create a simple fallback label when font rendering fails.

    Draws a small rectangle with a cross inside as a visual marker, since
    we can't render actual text.
    """
    w = len(text) * font_height * 0.6
    h = font_height * 1.2

    try:
        rect = Part.makePolygon([
            FreeCAD.Vector(position.x - w / 2, position.y - h / 2, 0),
            FreeCAD.Vector(position.x + w / 2, position.y - h / 2, 0),
            FreeCAD.Vector(position.x + w / 2, position.y + h / 2, 0),
            FreeCAD.Vector(position.x - w / 2, position.y + h / 2, 0),
            FreeCAD.Vector(position.x - w / 2, position.y - h / 2, 0),
        ])
        return [rect]
    except Exception:
        return []
