# SPDX-License-Identifier: LGPL-2.1-or-later
"""
laserlap_export.py — Export handler registered via Init.py.

Provides the export() function called by FreeCAD's File → Export when the
user selects "LaserLap DXF" or "LaserLap SVG" file type.
"""

import os
import re
from xml.sax.saxutils import escape

import FreeCAD
import Part

_ENGRAVE_OVERLAY_SUFFIX_RE = re.compile(r"_(Label|Guide)(?:_\d+)?$", re.IGNORECASE)


def _is_engrave_overlay_label(label_text):
    """Return True for overlay labels like *_Label, *_Guide, *_Label_2, etc."""
    return bool(_ENGRAVE_OVERLAY_SUFFIX_RE.search(str(label_text or "")))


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
        if hasattr(o, "Shape")
        and o.Label.startswith("LL_")
        and not _is_engrave_overlay_label(o.Label)
    ]
    engrave_objects = [
        o for o in objectslist
        if hasattr(o, "Shape")
        and o.Label.startswith("LL_")
        and _is_engrave_overlay_label(o.Label)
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


def _export_svg(filename, cut_objects, engrave_objects, export_layer_plates=None):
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
    map_filename = _export_svg_piece_map(filename, cut_objects)
    if map_filename:
        FreeCAD.Console.PrintMessage(
            f"LaserLap: Exported placement map to {map_filename}\n"
        )
    plate_filenames = _export_svg_layer_plates(
        filename,
        cut_objects,
        engrave_objects,
        cut_color,
        engrave_color,
        export_layer_plates=export_layer_plates,
    )
    for plate_filename in plate_filenames:
        FreeCAD.Console.PrintMessage(
            f"LaserLap: Exported nested layer plate to {plate_filename}\n"
        )


def _shape_to_svg(shape, indent=""):
    """Convert a Part.Shape to SVG path elements."""
    paths = []
    tol = 1e-5

    for wire in shape.Wires:
        d_parts = []
        current = None
        subpath_start = None
        closed_wire = bool(wire.isClosed())

        for edge in wire.Edges:
            start = edge.Vertexes[0].Point
            end = edge.Vertexes[-1].Point

            reversed_edge = False
            if current is None:
                d_parts.append(f"M {start.x:.4f},{start.y:.4f}")
                subpath_start = start
            else:
                dist_to_start = (start - current).Length
                dist_to_end = (end - current).Length

                if dist_to_end + tol < dist_to_start:
                    start, end = end, start
                    reversed_edge = True
                    dist_to_start = dist_to_end

                # Disconnected edge in this wire: start a new SVG subpath
                # instead of drawing an unintended connector segment.
                if dist_to_start > tol:
                    if (
                        closed_wire and subpath_start is not None
                        and (current - subpath_start).Length <= tol
                    ):
                        d_parts.append("Z")
                    d_parts.append(f"M {start.x:.4f},{start.y:.4f}")
                    subpath_start = start

            curve_type = edge.Curve.TypeId if hasattr(edge.Curve, "TypeId") else ""
            if "Line" in curve_type:
                d_parts.append(f"L {end.x:.4f},{end.y:.4f}")
            else:
                # Export all non-line curves as polyline segments for
                # maximum compatibility with downstream laser software.
                try:
                    params = edge.ParameterRange
                    # ~1 mm segment target, minimum 8 points per edge
                    n = max(8, int(edge.Length / 1.0))
                    t0, t1 = params[0], params[1]
                    if reversed_edge:
                        t0, t1 = t1, t0
                    for i in range(1, n + 1):
                        t = t0 + (t1 - t0) * i / n
                        pt = edge.valueAt(t)
                        d_parts.append(f"L {pt.x:.4f},{pt.y:.4f}")
                except Exception:
                    d_parts.append(f"L {end.x:.4f},{end.y:.4f}")
            current = end

        if d_parts:
            if (
                closed_wire and subpath_start is not None and current is not None
                and (current - subpath_start).Length <= tol
            ):
                d_parts.append("Z")
            paths.append(f'{indent}<path d="{" ".join(d_parts)}"/>')
    return paths


def _extract_piece_map_records(cut_objects):
    """Extract per-piece placement metadata records from cut objects."""
    records = []
    for obj in cut_objects:
        if not hasattr(obj, "Shape"):
            continue
        try:
            number = int(getattr(obj, "PieceNumber", 0))
            panel = str(getattr(obj, "SourcePanelLabel", "") or "")
            layer = int(getattr(obj, "SourceLayerIndex", -1))
            offset_x = float(getattr(obj, "SourceOffsetX", 0.0))
            offset_y = float(getattr(obj, "SourceOffsetY", 0.0))
            width = float(getattr(obj, "SourcePieceWidth", 0.0))
            height = float(getattr(obj, "SourcePieceHeight", 0.0))
            piece_label = str(getattr(obj, "SourcePieceLabel", obj.Label))
        except Exception:
            continue

        if number <= 0 or not panel or layer < 0 or width <= 0 or height <= 0:
            continue

        records.append({
            "number": number,
            "panel": panel,
            "layer": layer,
            "offset_x": offset_x,
            "offset_y": offset_y,
            "width": width,
            "height": height,
            "piece_label": piece_label,
        })
    return records


def _build_piece_map_svg(records):
    """Build an instruction-book SVG: per-plane/layer steps + assembly references."""
    if not records:
        return None

    page_w = 420.0
    margin = 10.0
    content_w = page_w - (2.0 * margin)
    text_color = "#1A3A8A"
    line_color = "#1A3A8A"
    view_fill_palette = (
        "#EEF4FF",
        "#FFF3E8",
        "#EAF9ED",
        "#F6EDFF",
        "#FFF9E5",
        "#F0F4F8",
    )

    groups = {}
    for rec in records:
        panel = str(rec["panel"])
        layer = int(rec["layer"])
        groups.setdefault(panel, {}).setdefault(layer, []).append(rec)

    body = []
    cursor_y = margin
    body.append(
        f'  <text x="{margin:.2f}" y="{cursor_y + 5.0:.2f}" font-size="5.2" '
        f'font-weight="bold" fill="{text_color}" stroke="none">'
        "LaserLap Build Instructions</text>"
    )
    cursor_y += 11.0

    step_index = 1
    sorted_panels = sorted(groups.keys())
    for panel in sorted_panels:
        layers = groups.get(panel, {})
        if not layers:
            continue
        panel_name = escape(panel)
        body.append(
            f'  <text x="{margin:.2f}" y="{cursor_y + 4.2:.2f}" font-size="4.4" '
            f'font-weight="bold" fill="{text_color}" stroke="none">'
            f"Step {step_index}: Build plane {panel_name}</text>"
        )
        cursor_y += 7.0

        layer_blocks = []
        for layer_idx in sorted(layers.keys()):
            pieces = layers[layer_idx]
            x_min = min(float(p["offset_x"]) for p in pieces)
            y_min = min(float(p["offset_y"]) for p in pieces)
            x_max = max(float(p["offset_x"]) + float(p["width"]) for p in pieces)
            y_max = max(float(p["offset_y"]) + float(p["height"]) for p in pieces)
            layer_blocks.append({
                "layer": int(layer_idx),
                "pieces": pieces,
                "x_min": x_min,
                "y_min": y_min,
                "y_max": y_max,
                "w": max(1.0, x_max - x_min),
                "h": max(1.0, y_max - y_min),
            })

        max_dim = max(max(block["w"], block["h"]) for block in layer_blocks)
        scale = min(1.0, 110.0 / max(1.0, max_dim))

        x = margin
        y = cursor_y
        row_h = 0.0
        section_bottom = y
        for block in layer_blocks:
            frame_w = max(20.0, block["w"] * scale)
            frame_h = max(20.0, block["h"] * scale)
            block_w = frame_w + 8.0
            block_h = frame_h + 12.0

            if x > margin and (x + block_w) > (margin + content_w):
                x = margin
                y += row_h + 8.0
                row_h = 0.0

            body.append(
                f'  <text x="{x:.2f}" y="{y + 3.6:.2f}" font-size="3.2" '
                f'fill="{text_color}" stroke="none">Layer L{int(block["layer"]) + 1}</text>'
            )
            frame_x = x + 2.0
            frame_y = y + 5.0
            body.append(
                f'  <rect x="{frame_x:.3f}" y="{frame_y:.3f}" '
                f'width="{frame_w:.3f}" height="{frame_h:.3f}" '
                f'stroke="{line_color}" fill="none" stroke-width="0.16" stroke-dasharray="1.2,1.2"/>'
            )

            for p in block["pieces"]:
                rx = frame_x + (float(p["offset_x"]) - block["x_min"]) * scale
                ry = frame_y + (block["y_max"] - (float(p["offset_y"]) + float(p["height"]))) * scale
                rw = max(0.6, float(p["width"]) * scale)
                rh = max(0.6, float(p["height"]) * scale)
                body.append(
                    f'  <rect x="{rx:.3f}" y="{ry:.3f}" width="{rw:.3f}" height="{rh:.3f}" '
                    f'stroke="{line_color}" fill="none" stroke-width="0.15"/>'
                )
                num_size = max(2.0, min(4.4, min(rw, rh) * 0.34))
                tx = rx + (rw * 0.5)
                ty = ry + (rh * 0.58)
                body.append(
                    f'  <text x="{tx:.3f}" y="{ty:.3f}" font-size="{num_size:.2f}" '
                    f'text-anchor="middle" fill="{line_color}" stroke="none">{int(p["number"])}</text>'
                )

            x += block_w + 10.0
            row_h = max(row_h, block_h)
            section_bottom = max(section_bottom, y + block_h)

        cursor_y = section_bottom + 11.0
        step_index += 1

    body.append(
        f'  <text x="{margin:.2f}" y="{cursor_y + 4.2:.2f}" font-size="4.4" '
        f'font-weight="bold" fill="{text_color}" stroke="none">'
        "Final assembly reference</text>"
    )
    cursor_y += 7.0

    panel_names = set(sorted_panels)
    panel_bounds = _extract_source_panel_bounds(panel_names)

    if panel_bounds:
        view_specs = [
            ("Top (X/Y)", "xmin", "xmax", "ymin", "ymax"),
            ("Front (X/Z)", "xmin", "xmax", "zmin", "zmax"),
            ("Side (Y/Z)", "ymin", "ymax", "zmin", "zmax"),
        ]
        view_gap = 8.0
        view_w = (content_w - (2.0 * view_gap)) / 3.0
        view_h = 84.0

        for view_idx, spec in enumerate(view_specs):
            title, a_min_key, a_max_key, b_min_key, b_max_key = spec
            vx = margin + view_idx * (view_w + view_gap)
            vy = cursor_y
            body.append(
                f'  <rect x="{vx:.3f}" y="{vy:.3f}" width="{view_w:.3f}" height="{view_h:.3f}" '
                f'stroke="{line_color}" fill="none" stroke-width="0.18"/>'
            )
            body.append(
                f'  <text x="{vx + 2.0:.2f}" y="{vy + 4.0:.2f}" font-size="3.1" '
                f'fill="{text_color}" stroke="none">{escape(title)}</text>'
            )

            data_x0 = vx + 3.0
            data_y0 = vy + 7.0
            data_w = view_w - 6.0
            data_h = view_h - 10.0

            min_a = min(float(pb[a_min_key]) for pb in panel_bounds)
            max_a = max(float(pb[a_max_key]) for pb in panel_bounds)
            min_b = min(float(pb[b_min_key]) for pb in panel_bounds)
            max_b = max(float(pb[b_max_key]) for pb in panel_bounds)
            span_a = max(1.0, max_a - min_a)
            span_b = max(1.0, max_b - min_b)
            scale = min(data_w / span_a, data_h / span_b)

            for pb_idx, pb in enumerate(sorted(panel_bounds, key=lambda x: x["label"])):
                rx = data_x0 + (float(pb[a_min_key]) - min_a) * scale
                rw = max(0.8, (float(pb[a_max_key]) - float(pb[a_min_key])) * scale)
                ry = data_y0 + (max_b - float(pb[b_max_key])) * scale
                rh = max(0.8, (float(pb[b_max_key]) - float(pb[b_min_key])) * scale)
                fill = view_fill_palette[pb_idx % len(view_fill_palette)]
                body.append(
                    f'  <rect x="{rx:.3f}" y="{ry:.3f}" width="{rw:.3f}" height="{rh:.3f}" '
                    f'stroke="{line_color}" fill="{fill}" fill-opacity="0.45" stroke-width="0.14"/>'
                )
                label_x = rx + min(rw * 0.5, 20.0)
                label_y = ry + min(max(2.4, rh * 0.55), max(2.4, rh - 0.5))
                body.append(
                    f'  <text x="{label_x:.3f}" y="{label_y:.3f}" font-size="2.4" '
                    f'fill="{text_color}" stroke="none">{escape(pb["label"])}</text>'
                )
        cursor_y += view_h + 8.0
    else:
        body.append(
            f'  <text x="{margin:.2f}" y="{cursor_y + 4.2:.2f}" font-size="3.1" '
            f'fill="{text_color}" stroke="none">'
            "Source 3D panel bounds unavailable in this document context.</text>"
        )
        cursor_y += 10.0

    height = max(120.0, cursor_y + margin)
    svg_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{page_w:.2f}mm" '
        f'height="{height:.2f}mm" viewBox="0 0 {page_w:.2f} {height:.2f}">',
        f'  <g id="placement-map" stroke="{line_color}" fill="none" stroke-width="0.15">',
    ]
    svg_lines.extend(body)
    svg_lines.extend(["  </g>", "</svg>"])
    return "\n".join(svg_lines)


def _extract_source_panel_bounds(panel_names):
    """Collect source-panel 3D bounds for final assembly reference diagrams."""
    if not panel_names:
        return []
    doc = FreeCAD.ActiveDocument
    if not doc:
        return []

    feature = None
    for obj in getattr(doc, "Objects", []):
        sources = list(getattr(obj, "Sources", []) or [])
        if not sources:
            continue
        if hasattr(obj, "TotalPieces") and hasattr(obj, "JointSummary"):
            feature = obj
            break
        if feature is None:
            feature = obj
    if feature is None:
        return []

    out = []
    for src in list(getattr(feature, "Sources", []) or []):
        label = str(getattr(src, "Label", "") or "")
        if not label or label not in panel_names:
            continue
        if not hasattr(src, "Shape"):
            continue
        try:
            bb = src.Shape.BoundBox
            out.append({
                "label": label,
                "xmin": float(bb.XMin),
                "xmax": float(bb.XMax),
                "ymin": float(bb.YMin),
                "ymax": float(bb.YMax),
                "zmin": float(bb.ZMin),
                "zmax": float(bb.ZMax),
            })
        except Exception:
            continue
    return out


def _export_svg_piece_map(filename, cut_objects):
    """Write companion placement-map SVG next to the main export."""
    records = _extract_piece_map_records(cut_objects)
    if not records:
        return None

    svg_text = _build_piece_map_svg(records)
    if not svg_text:
        return None

    base, _ = os.path.splitext(filename)
    map_filename = f"{base}_placement_map.svg"
    with open(map_filename, "w") as f:
        f.write(svg_text)
    return map_filename


def _doc_export_settings():
    """Read envelope and export settings from the active LaserLap feature."""
    settings = {
        "envelope_w": 300.0,
        "envelope_h": 300.0,
        "margin": 5.0,
        "piece_gap": 2.0,
        "export_layer_plates": True,
    }

    doc = FreeCAD.ActiveDocument
    if not doc:
        return settings

    for obj in getattr(doc, "Objects", []):
        if not hasattr(obj, "EnvelopeWidth") or not hasattr(obj, "EnvelopeHeight"):
            continue
        try:
            settings["envelope_w"] = float(getattr(obj, "EnvelopeWidth", settings["envelope_w"]))
            settings["envelope_h"] = float(getattr(obj, "EnvelopeHeight", settings["envelope_h"]))
            settings["margin"] = max(0.0, float(getattr(obj, "EnvelopeMargin", settings["margin"])))
            settings["piece_gap"] = max(0.0, float(getattr(obj, "PieceGap", settings["piece_gap"])))
            settings["export_layer_plates"] = bool(
                getattr(obj, "ExportLayerPlates", settings["export_layer_plates"])
            )
        except Exception:
            pass
        break

    return settings


def _layer_index_from_piece_label(piece_label):
    """Extract 0-based layer index from a piece label like Panel-L2-A."""
    if not piece_label:
        return 0
    m = re.search(r"-L(\d+)", str(piece_label))
    if not m:
        return 0
    try:
        return max(0, int(m.group(1)) - 1)
    except Exception:
        return 0


def _overlay_base_piece_label(label_text):
    """Return the source piece label for an engrave overlay label."""
    raw = str(label_text or "")
    if raw.startswith("LL_"):
        raw = raw[3:]
    # Duplicate overlays are emitted as ..._Label_2 / ..._Guide_2.
    tail = raw.rsplit("_", 1)
    if len(tail) == 2 and tail[1].isdigit():
        raw = tail[0]
    for suffix in ("_Label", "_Guide"):
        if raw.endswith(suffix):
            return raw[:-len(suffix)]
    return raw


def _extract_layer_plate_records(cut_objects, engrave_objects):
    """Build per-piece records for layer-aware plate nesting."""
    overlays_by_piece = {}
    for obj in engrave_objects:
        if not hasattr(obj, "Shape"):
            continue
        base = _overlay_base_piece_label(getattr(obj, "Label", ""))
        if not base:
            continue
        overlays_by_piece.setdefault(base, []).append(obj.Shape)

    records = []
    for obj in cut_objects:
        if not hasattr(obj, "Shape"):
            continue
        shape = obj.Shape
        bb = shape.BoundBox
        w = float(bb.XLength)
        h = float(bb.YLength)
        if w <= 0.0 or h <= 0.0:
            continue

        piece_label = str(getattr(obj, "SourcePieceLabel", "") or "")
        if not piece_label:
            piece_label = str(getattr(obj, "Label", ""))
            if piece_label.startswith("LL_"):
                piece_label = piece_label[3:]

        try:
            layer = int(getattr(obj, "SourceLayerIndex", _layer_index_from_piece_label(piece_label)))
        except Exception:
            layer = _layer_index_from_piece_label(piece_label)
        records.append({
            "obj": obj,
            "shape": shape,
            "piece_label": piece_label,
            "layer": max(0, layer),
            "width": w,
            "height": h,
            "overlays": overlays_by_piece.get(piece_label, []),
        })

    return records


def _place_on_plate(plate, record, usable_w, usable_h, gap):
    """Try placing one record on a shelf-packed plate."""
    w = float(record["width"])
    h = float(record["height"])
    x = float(plate["cursor_x"])
    y = float(plate["cursor_y"])
    row_h = float(plate["row_height"])

    if x > 0.0 and x + w > usable_w + 1e-6:
        x = 0.0
        y += row_h + gap
        row_h = 0.0

    if y + h > usable_h + 1e-6:
        return False

    plate["placements"].append({"record": record, "x": x, "y": y})
    plate["cursor_x"] = x + w + gap
    plate["cursor_y"] = y
    plate["row_height"] = max(row_h, h)
    return True


def _pack_into_plates(records, usable_w, usable_h, gap):
    """Pack records into one or more plates using first-fit shelf packing."""
    if not records:
        return []

    ordered = sorted(
        records,
        key=lambda r: (float(r["height"]), float(r["width"])),
        reverse=True,
    )

    plates = []
    for rec in ordered:
        placed = False
        for plate in plates:
            if _place_on_plate(plate, rec, usable_w, usable_h, gap):
                placed = True
                break

        if placed:
            continue

        new_plate = {
            "placements": [],
            "cursor_x": 0.0,
            "cursor_y": 0.0,
            "row_height": 0.0,
        }
        if not _place_on_plate(new_plate, rec, usable_w, usable_h, gap):
            # Oversized piece fallback: force placement on its own plate.
            new_plate["placements"].append({"record": rec, "x": 0.0, "y": 0.0})
        plates.append(new_plate)

    return plates


def _translate_shape(shape, dx, dy):
    """Return a translated copy of shape."""
    moved = shape.copy()
    moved.translate(FreeCAD.Vector(float(dx), float(dy), 0.0))
    return moved


def _write_plate_svg(filename, placements, plate_w, plate_h, margin,
                     cut_color, engrave_color):
    """Write one nested plate SVG file."""
    cut_shapes = []
    engrave_shapes = []

    for placement in placements:
        rec = placement["record"]
        x = float(placement["x"])
        y = float(placement["y"])
        shape = rec["shape"]
        bb = shape.BoundBox
        dx = margin + x - bb.XMin
        dy = margin + y - bb.YMin

        try:
            cut_shapes.append(_translate_shape(shape, dx, dy))
        except Exception:
            continue

        for ov_shape in rec.get("overlays", []):
            try:
                engrave_shapes.append(_translate_shape(ov_shape, dx, dy))
            except Exception:
                continue

    svg_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{plate_w:.2f}mm" height="{plate_h:.2f}mm" '
        f'viewBox="0 0 {plate_w:.2f} {plate_h:.2f}">',
    ]

    svg_lines.append(f'  <g id="cut" stroke="{cut_color}" fill="none" stroke-width="0.1">')
    for shape in cut_shapes:
        svg_lines.extend(_shape_to_svg(shape, "    "))
    svg_lines.append("  </g>")

    if engrave_shapes:
        svg_lines.append(
            f'  <g id="engrave" stroke="{engrave_color}" fill="none" stroke-width="0.1">'
        )
        for shape in engrave_shapes:
            svg_lines.extend(_shape_to_svg(shape, "    "))
        svg_lines.append("  </g>")

    svg_lines.append("</svg>")

    with open(filename, "w") as f:
        f.write("\n".join(svg_lines))


def _export_svg_layer_plates(filename, cut_objects, engrave_objects,
                             cut_color, engrave_color,
                             export_layer_plates=None):
    """Export companion SVGs grouped by layer and nested into plate-sized sheets."""
    settings = _doc_export_settings()
    if export_layer_plates is not None:
        settings["export_layer_plates"] = bool(export_layer_plates)
    if not settings["export_layer_plates"]:
        return []

    records = _extract_layer_plate_records(cut_objects, engrave_objects)
    if not records:
        return []

    plate_w = max(1.0, float(settings["envelope_w"]))
    plate_h = max(1.0, float(settings["envelope_h"]))
    margin = max(0.0, float(settings["margin"]))
    usable_w = max(1.0, plate_w - 2.0 * margin)
    usable_h = max(1.0, plate_h - 2.0 * margin)
    gap = max(0.0, float(settings["piece_gap"]))

    by_layer = {}
    for rec in records:
        by_layer.setdefault(int(rec["layer"]), []).append(rec)

    base, _ = os.path.splitext(filename)
    written = []
    for layer in sorted(by_layer.keys()):
        plates = _pack_into_plates(by_layer[layer], usable_w, usable_h, gap)
        for idx, plate in enumerate(plates, start=1):
            plate_filename = f"{base}_L{int(layer) + 1}_plate{idx}.svg"
            _write_plate_svg(
                plate_filename,
                plate["placements"],
                plate_w,
                plate_h,
                margin,
                cut_color,
                engrave_color,
            )
            written.append(plate_filename)

    return written
