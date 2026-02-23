# SPDX-License-Identifier: LGPL-2.1-or-later
"""
laserlap_export.py — Export handler registered via Init.py.

Provides the export() function called by FreeCAD's File → Export when the
user selects "LaserLap DXF" or "LaserLap SVG" file type.
"""

import os

import FreeCAD
import Part


def export(objectslist, filename):
    """
    Export LaserLap objects to DXF or SVG.

    This is called by FreeCAD's export mechanism when the user selects
    a LaserLap export type.

    Args:
        objectslist: List of document objects to export.
        filename: Output file path.
    """
    ext = os.path.splitext(filename)[1].lower()

    # Filter to LaserLap output objects
    cut_objects = [
        o for o in objectslist
        if hasattr(o, "Shape") and o.Label.startswith("LL_")
        and not o.Label.endswith("_Label")
    ]
    engrave_objects = [
        o for o in objectslist
        if hasattr(o, "Shape") and o.Label.startswith("LL_")
        and o.Label.endswith("_Label")
    ]

    # If no LL_ objects selected, export all shape objects
    if not cut_objects:
        cut_objects = [o for o in objectslist if hasattr(o, "Shape")]

    if ext == ".dxf":
        _export_dxf(filename, cut_objects, engrave_objects)
    elif ext == ".svg":
        _export_svg(filename, cut_objects, engrave_objects)
    else:
        FreeCAD.Console.PrintError(
            f"LaserLap: Unsupported export format '{ext}'\n"
        )


def _export_dxf(filename, cut_objects, engrave_objects):
    """Export to DXF via FreeCAD's importDXF module."""
    try:
        import importDXF
        all_objects = cut_objects + engrave_objects
        importDXF.export(all_objects, filename)
        FreeCAD.Console.PrintMessage(f"LaserLap: Exported DXF to {filename}\n")
    except Exception as e:
        FreeCAD.Console.PrintError(f"LaserLap: DXF export failed: {e}\n")


def _export_svg(filename, cut_objects, engrave_objects):
    """Export to SVG with color-coded cut/engrave groups."""
    cut_color = "#FF0000"
    engrave_color = "#0000FF"

    # Try to get colors from LaserLap feature
    doc = FreeCAD.ActiveDocument
    if doc:
        for o in doc.Objects:
            if hasattr(o, "CutColor"):
                cut_color = o.CutColor
                engrave_color = o.EngraveColor
                break

    all_shapes = []
    for obj in cut_objects + engrave_objects:
        if hasattr(obj, "Shape"):
            all_shapes.append(obj.Shape)

    if not all_shapes:
        FreeCAD.Console.PrintWarning("LaserLap: No shapes to export\n")
        return

    compound = Part.Compound(all_shapes)
    bb = compound.BoundBox

    margin = 5
    width = bb.XLength + 2 * margin
    height = bb.YLength + 2 * margin

    svg_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width:.2f}mm" height="{height:.2f}mm" '
        f'viewBox="{bb.XMin - margin:.2f} {bb.YMin - margin:.2f} '
        f'{width:.2f} {height:.2f}">',
    ]

    # Cut group
    svg_lines.append(f'  <g id="cut" stroke="{cut_color}" fill="none" stroke-width="0.1">')
    for obj in cut_objects:
        if hasattr(obj, "Shape"):
            svg_lines.extend(_shape_to_svg(obj.Shape, "    "))
    svg_lines.append("  </g>")

    # Engrave group
    if engrave_objects:
        svg_lines.append(
            f'  <g id="engrave" stroke="{engrave_color}" fill="none" stroke-width="0.1">'
        )
        for obj in engrave_objects:
            if hasattr(obj, "Shape"):
                svg_lines.extend(_shape_to_svg(obj.Shape, "    "))
        svg_lines.append("  </g>")

    svg_lines.append("</svg>")

    with open(filename, "w") as f:
        f.write("\n".join(svg_lines))

    FreeCAD.Console.PrintMessage(f"LaserLap: Exported SVG to {filename}\n")


def _shape_to_svg(shape, indent=""):
    """Convert a Part.Shape to SVG path elements."""
    paths = []
    for wire in shape.Wires:
        d_parts = []
        first = True
        for edge in wire.Edges:
            start = edge.Vertexes[0].Point
            end = edge.Vertexes[-1].Point
            if first:
                d_parts.append(f"M {start.x:.4f},{start.y:.4f}")
                first = False
            curve_type = edge.Curve.TypeId if hasattr(edge.Curve, "TypeId") else ""
            if "Line" in curve_type:
                d_parts.append(f"L {end.x:.4f},{end.y:.4f}")
            elif "Circle" in curve_type:
                radius = edge.Curve.Radius
                mid_param = (edge.ParameterRange[0] + edge.ParameterRange[1]) / 2
                mid = edge.valueAt(mid_param)
                cross = (
                    (mid.x - start.x) * (end.y - start.y)
                    - (mid.y - start.y) * (end.x - start.x)
                )
                sweep = 1 if cross > 0 else 0
                d_parts.append(
                    f"A {radius:.4f},{radius:.4f} 0 0,{sweep} "
                    f"{end.x:.4f},{end.y:.4f}"
                )
            else:
                params = edge.ParameterRange
                n = max(8, int(abs(params[1] - params[0]) * 4))
                for i in range(1, n + 1):
                    t = params[0] + (params[1] - params[0]) * i / n
                    pt = edge.valueAt(t)
                    d_parts.append(f"L {pt.x:.4f},{pt.y:.4f}")
        if d_parts:
            if wire.isClosed():
                d_parts.append("Z")
            paths.append(f'{indent}<path d="{" ".join(d_parts)}"/>')
    return paths
