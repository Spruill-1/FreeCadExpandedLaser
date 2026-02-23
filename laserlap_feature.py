# SPDX-License-Identifier: LGPL-2.1-or-later
"""
laserlap_feature.py — Parametric FreeCAD document object for LaserLap.

Ties together the entire pipeline: overlap detection → panel extraction →
bricklaying → splitting → staggering → joint generation → peg holes →
kerf compensation → label generation → output shapes.
"""

import os
import hashlib
from typing import Dict, List, Optional

import FreeCAD
import Part

from panel_extractor import extract_panels, Panel
from overlap_detector import detect_overlaps, assign_layer_roles, JointGraph
from bricklayer import apply_bricklaying, BricklayResult, _unify_coplanar_faces
from panel_splitter import CuttingEnvelope, compute_splits, split_layer_outline
from layer_stagger import stagger_all_layers, validate_stagger
from joint_generator import JointParams
from finger_joints import apply_finger_joints_to_panel
from alignment_pegs import PegParams, compute_peg_positions, cut_peg_holes, generate_peg_pieces
from kerf_compensator import apply_kerf_compensation, compensate_peg_piece
from label_generator import LabelParams, generate_label


# ---------------------------------------------------------------------------
# FeaturePython object
# ---------------------------------------------------------------------------


class LaserLapFeature:
    """
    Parametric FreeCAD object that generates multi-layer interlocking panels.

    This is the main document object for the LaserLap workbench. It takes a set
    of flat 3D bodies as input and produces a complete set of laser-cut 2D
    panel outlines with joints, pegs, labels, and kerf compensation.
    """

    def __init__(self, obj):
        """Initialize the LaserLap feature with default properties."""
        obj.Proxy = self

        # --- Input ---
        obj.addProperty(
            "App::PropertyLinkList", "Sources", "Input",
            "Flat 3D bodies to process"
        )

        # --- Cutting Envelope ---
        obj.addProperty(
            "App::PropertyLength", "EnvelopeWidth", "Envelope",
            "Cutting envelope width (mm)"
        ).EnvelopeWidth = 300.0
        obj.addProperty(
            "App::PropertyLength", "EnvelopeHeight", "Envelope",
            "Cutting envelope height (mm)"
        ).EnvelopeHeight = 300.0
        obj.addProperty(
            "App::PropertyLength", "EnvelopeMargin", "Envelope",
            "Safety margin inset from envelope edges (mm)"
        ).EnvelopeMargin = 5.0

        # --- Material ---
        obj.addProperty(
            "App::PropertyLength", "MaterialThickness", "Material",
            "Thickness of one layer of material (mm)"
        ).MaterialThickness = 3.0

        # --- Kerf ---
        obj.addProperty(
            "App::PropertyLength", "KerfWidth", "Kerf",
            "Laser beam kerf width for compensation (mm)"
        ).KerfWidth = 0.1

        # --- Joints ---
        obj.addProperty(
            "App::PropertyLength", "TabWidth", "Joints",
            "Width of each puzzle tab along the edge (mm)"
        ).TabWidth = 10.0
        obj.addProperty(
            "App::PropertyLength", "TabHeight", "Joints",
            "Height of each puzzle tab protrusion (mm)"
        ).TabHeight = 5.0
        obj.addProperty(
            "App::PropertyLength", "NeckWidth", "Joints",
            "Width of the puzzle tab neck (mm)"
        ).NeckWidth = 6.0
        obj.addProperty(
            "App::PropertyLength", "JointClearance", "Joints",
            "Fit clearance for joints (mm)"
        ).JointClearance = 0.1

        # --- Splitting ---
        obj.addProperty(
            "App::PropertyEnumeration", "SplitMode", "Splitting",
            "Panel splitting mode"
        ).SplitMode = ["Auto", "Manual"]
        obj.SplitMode = "Auto"
        obj.addProperty(
            "App::PropertyLength", "StaggerOffset", "Splitting",
            "Override stagger offset (0 = auto)"
        ).StaggerOffset = 0.0

        # --- Alignment Pegs ---
        obj.addProperty(
            "App::PropertyBool", "AlignmentPegs", "Pegs",
            "Generate alignment peg holes and pieces"
        ).AlignmentPegs = True
        obj.addProperty(
            "App::PropertyLength", "PegWidth", "Pegs",
            "Peg width (0 = auto: material thickness)"
        ).PegWidth = 0.0
        obj.addProperty(
            "App::PropertyLength", "PegLength", "Pegs",
            "Peg cross-section length (0 = auto: material thickness)"
        ).PegLength = 0.0
        obj.addProperty(
            "App::PropertyLength", "PegClearance", "Pegs",
            "Peg hole clearance per side (mm)"
        ).PegClearance = 0.1
        obj.addProperty(
            "App::PropertyLength", "PegSpacing", "Pegs",
            "Center-to-center peg spacing (mm)"
        ).PegSpacing = 100.0
        obj.addProperty(
            "App::PropertyBool", "GenerateAllPegs", "Pegs",
            "Generate individual peg shapes (vs. one labelled with count)"
        ).GenerateAllPegs = True
        obj.addProperty(
            "App::PropertyInteger", "MinPegsPerPiece", "Pegs",
            "Minimum peg holes per piece (for anti-rotation)"
        ).MinPegsPerPiece = 2

        # --- Labels ---
        obj.addProperty(
            "App::PropertyBool", "ShowLabels", "Labels",
            "Generate engraved assembly labels"
        ).ShowLabels = True
        obj.addProperty(
            "App::PropertyLength", "LabelHeight", "Labels",
            "Label text height (mm)"
        ).LabelHeight = 5.0
        obj.addProperty(
            "App::PropertyString", "LabelFont", "Labels",
            "Label font file path (empty = default)"
        ).LabelFont = ""
        obj.addProperty(
            "App::PropertyString", "CutColor", "Labels",
            "DXF/SVG color for cut lines"
        ).CutColor = "#FF0000"
        obj.addProperty(
            "App::PropertyString", "EngraveColor", "Labels",
            "DXF/SVG color for engrave lines"
        ).EngraveColor = "#0000FF"

        # --- Output (read-only info) ---
        obj.addProperty(
            "App::PropertyInteger", "TotalPieces", "Output",
            "Total number of pieces to cut"
        ).TotalPieces = 0
        obj.setPropertyStatus("TotalPieces", "ReadOnly")
        obj.addProperty(
            "App::PropertyInteger", "TotalPegs", "Output",
            "Total number of peg pieces"
        ).TotalPegs = 0
        obj.setPropertyStatus("TotalPegs", "ReadOnly")
        obj.addProperty(
            "App::PropertyString", "JointSummary", "Output",
            "Summary of detected joints"
        ).JointSummary = ""
        obj.setPropertyStatus("JointSummary", "ReadOnly")

    def execute(self, obj):
        """
        Run the full LaserLap pipeline.

        Pipeline:
        1. Extract panels from source bodies
        2. Detect overlaps and classify joints
        3. Assign layer roles for bricklaying
        4. Apply bricklaying joint modifications
        5. Compute and apply panel splits
        6. Stagger splits across layers
        7. Apply puzzle-tab joints at split seams
        8. Generate alignment peg holes
        9. Apply kerf compensation
        10. Generate labels
        11. Create output shapes in the document
        """
        if not obj.Sources:
            FreeCAD.Console.PrintMessage("LaserLap: No source bodies selected\n")
            return

        material_thickness = float(obj.MaterialThickness)
        if material_thickness <= 0:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Material thickness must be positive\n"
            )
            return

        FreeCAD.Console.PrintMessage("LaserLap: Starting pipeline...\n")

        # 1. Extract panels
        panels, warnings = extract_panels(obj.Sources, material_thickness)
        for w in warnings:
            FreeCAD.Console.PrintWarning(f"LaserLap: {w}\n")

        if not panels:
            FreeCAD.Console.PrintWarning("LaserLap: No valid panels extracted\n")
            return

        FreeCAD.Console.PrintMessage(
            f"LaserLap: Extracted {len(panels)} panels\n"
        )

        # 2. Detect overlaps
        joint_graph = detect_overlaps(obj.Sources)
        joint_summary = _build_joint_summary(joint_graph)
        obj.JointSummary = joint_summary
        FreeCAD.Console.PrintMessage(f"LaserLap: {joint_summary}\n")

        # 3. Assign layer roles
        layer_roles = assign_layer_roles(joint_graph)

        # 4. Build joint params
        joint_params = JointParams(
            tab_width=float(obj.TabWidth),
            tab_height=float(obj.TabHeight),
            neck_width=float(obj.NeckWidth),
            clearance=float(obj.JointClearance),
        )

        # 5. Apply bricklaying
        bricklay_result = apply_bricklaying(
            panels, joint_graph, layer_roles, joint_params,
            material_thickness=material_thickness,
        )
        FreeCAD.Console.PrintMessage(
            "LaserLap: Bricklaying joint modifications applied\n"
        )

        # 6. Compute splits
        envelope = CuttingEnvelope(
            width=float(obj.EnvelopeWidth),
            height=float(obj.EnvelopeHeight),
            margin=float(obj.EnvelopeMargin),
        )

        # 7-10. Process each panel's layers
        peg_params = PegParams(
            peg_width=float(obj.PegWidth),
            peg_length=float(obj.PegLength),
            clearance=float(obj.PegClearance),
            spacing=float(obj.PegSpacing),
            min_pegs=int(obj.MinPegsPerPiece),
        )
        peg_params.resolve(material_thickness)
        generate_all_pegs = obj.GenerateAllPegs

        label_params = LabelParams(
            enabled=obj.ShowLabels,
            font_height=float(obj.LabelHeight),
            font_name=obj.LabelFont,
            cut_color=obj.CutColor,
            engrave_color=obj.EngraveColor,
        )

        kerf = float(obj.KerfWidth)

        all_output_shapes = []
        all_label_wires = []
        all_peg_pieces = []
        total_pieces = 0

        panel_map = {p.label: p for p in panels}
        panel_phase_map = _compute_panel_stagger_phases(panels, joint_graph)

        for panel in panels:
            layer_outlines = bricklay_result.get_layers(panel.label)
            if not layer_outlines:
                continue

            # Re-order layers so the widest (extending) layer is always
            # L1.  This gives the user a consistent labelling convention:
            # L1 = wider piece, L2 = narrower piece.
            layer_outlines = sorted(
                layer_outlines,
                key=lambda lo: lo.face.BoundBox.DiagonalLength,
                reverse=True,
            )
            # Re-index so layer_index matches the new order
            for new_idx, lo in enumerate(layer_outlines):
                lo.layer_index = new_idx

            # Compute base splits for this panel.
            # Account for stagger and finger-joint protrusions so that
            # even the worst-case staggered sub-panel fits the envelope.
            split_tab_height = min(joint_params.tab_height,
                                   material_thickness)
            base_splits = compute_splits(
                panel.width, panel.height, envelope,
                layer_count=panel.layer_count,
                joint_allowance=split_tab_height,
            )

            # Stagger splits across layers
            panel_phase = panel_phase_map.get(panel.label, 0.0)
            splits_by_layer = stagger_all_layers(
                base_splits, panel.layer_count,
                panel.width, panel.height,
                panel_phase=panel_phase,
            )

            # Validate stagger
            stagger_warnings = validate_stagger(splits_by_layer)
            for sw in stagger_warnings:
                FreeCAD.Console.PrintWarning(f"LaserLap: {panel.label}: {sw}\n")

            # Compute peg positions so that every sub-panel in every
            # layer gets at least min_pegs.  Pegs must be at the same
            # absolute positions for all layers so the holes align.
            #
            # Strategy: collect all split positions across all layers,
            # build the set of regions that any layer might produce, and
            # place pegs per-region.  Because every actual sub-panel is
            # a union of one or more of these micro-regions, every piece
            # is guaranteed to contain at least min_pegs.
            panel_peg_holes = []
            if obj.AlignmentPegs:
                panel_peg_holes = _compute_pegs_for_split_regions(
                    panel, splits_by_layer, peg_params,
                )

            for layer_idx, layer_outline in enumerate(layer_outlines):
                # Get staggered splits for this layer
                layer_splits = splits_by_layer.get(layer_idx, base_splits)

                # Split the layer
                sub_panels = split_layer_outline(
                    layer_outline, layer_splits,
                    panel.width, panel.height,
                )

                for sp in sub_panels:
                    face = sp.face

                    # Normalise after split (cut() returns Shell)
                    face = _unify_coplanar_faces(face)

                    # Apply finger joints at split seam edges.
                    # Use material_thickness as tab_height so the finger
                    # fits the mating panel and stays within the envelope.
                    import dataclasses as _dc
                    split_params = _dc.replace(
                        joint_params,
                        tab_height=split_tab_height,
                    )
                    for edge_start, edge_end in sp.split_edges:
                        seam_key = _canonical_split_seam(edge_start, edge_end)
                        if seam_key is None:
                            seam_side = "knob" if sp.piece_index % 2 == 0 else "socket"
                        else:
                            seam_side = _split_edge_joint_side(sp, seam_key)
                        face = apply_finger_joints_to_panel(
                            face, edge_start, edge_end,
                            side=seam_side,
                            params=split_params,
                        )

                    # Merge finger-joint faces into the outer boundary so
                    # that kerf compensation sees a single outer wire.
                    face = _unify_coplanar_faces(face)

                    # Cut peg holes that fall within this sub-panel's region.
                    # Positions are computed from the full panel so they
                    # align across all layers.
                    peg_holes = []
                    if panel_peg_holes:
                        sp_bb = face.BoundBox
                        for ph in panel_peg_holes:
                            # Check if this peg center falls inside the
                            # sub-panel's bounding box (with small tolerance).
                            cx, cy = ph.center.x, ph.center.y
                            if (sp_bb.XMin - 0.1 <= cx <= sp_bb.XMax + 0.1 and
                                    sp_bb.YMin - 0.1 <= cy <= sp_bb.YMax + 0.1):
                                from alignment_pegs import PegHole
                                peg_holes.append(PegHole(
                                    center=FreeCAD.Vector(ph.center),
                                    width=ph.width, length=ph.length,
                                ))
                        if peg_holes:
                            face = cut_peg_holes(face, peg_holes)

                    # Final normalisation before kerf (cut() may
                    # return Shell/Compound after peg holes).
                    face = _unify_coplanar_faces(face)

                    # Kerf compensation
                    if kerf > 0:
                        face = apply_kerf_compensation(face, kerf)

                    # Store output shape
                    piece_letter = sp.piece_letter if len(sub_panels) > 1 else ""
                    label_text = f"{panel.label}-L{layer_idx + 1}"
                    if piece_letter:
                        label_text += f"-{piece_letter}"

                    all_output_shapes.append({
                        "label": label_text,
                        "face": face,
                        "panel_label": panel.label,
                        "layer_index": layer_idx,
                        "piece_letter": piece_letter,
                        "offset_x": float(getattr(sp, "offset_x", 0.0)),
                        "offset_y": float(getattr(sp, "offset_y", 0.0)),
                        "piece_width": float(getattr(sp, "width", face.BoundBox.XLength)),
                        "piece_height": float(getattr(sp, "height", face.BoundBox.YLength)),
                    })
                    total_pieces += 1

                    # Accumulate peg pieces for this sub-panel
                    if peg_holes:
                        pegs = generate_peg_pieces(
                            peg_holes, peg_params,
                            panel.layer_count, material_thickness
                        )
                        if kerf > 0:
                            for peg in pegs:
                                if peg.face:
                                    peg.face = compensate_peg_piece(peg.face, kerf)
                        all_peg_pieces.extend(pegs)

                    # Generate label
                    if label_params.enabled:
                        label = generate_label(
                            panel.label, layer_idx, piece_letter,
                            face, label_params,
                        )
                        if label and label.wires:
                            all_label_wires.append((f"{label_text}_Label", label.wires))

        # 11. Create output shapes in the document
        _create_output_objects(
            obj, all_output_shapes, all_label_wires,
            all_peg_pieces, generate_all_pegs,
        )

        obj.TotalPieces = total_pieces
        obj.TotalPegs = len(all_peg_pieces)

        FreeCAD.Console.PrintMessage(
            f"LaserLap: Complete — {total_pieces} pieces, "
            f"{len(all_peg_pieces)} pegs\n"
        )

    def onChanged(self, obj, prop):
        """React to property changes."""
        pass

    def dumps(self):
        """Serialize for save."""
        return None

    def loads(self, state):
        """Deserialize from save."""
        return None


# ---------------------------------------------------------------------------
# View Provider
# ---------------------------------------------------------------------------


class ViewProviderLaserLap:
    """View provider for LaserLap feature."""

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        pass

    def getIcon(self):
        return os.path.join(
            os.path.dirname(__file__),
            "Resources", "icons", "LaserLapWorkbench.svg",
        )

    def getDefaultDisplayMode(self):
        return "Flat Lines"

    def dumps(self):
        return None

    def loads(self, state):
        return None


# ---------------------------------------------------------------------------
# Factory function
# ---------------------------------------------------------------------------


def makeLaserLap(sources=None):
    """
    Create a new LaserLap feature in the active document.

    Args:
        sources: Optional list of document objects to use as source bodies.

    Returns:
        The new LaserLap document object.
    """
    doc = FreeCAD.ActiveDocument
    if doc is None:
        FreeCAD.Console.PrintError("LaserLap: No active document\n")
        return None

    obj = doc.addObject("App::FeaturePython", "LaserLap")
    LaserLapFeature(obj)

    if FreeCAD.GuiUp:
        ViewProviderLaserLap(obj.ViewObject)

    if sources:
        obj.Sources = sources

    doc.recompute()
    return obj


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _compute_pegs_for_split_regions(panel, splits_by_layer, peg_params):
    """Place pegs so every sub-panel in every layer gets at least min_pegs.

    Collects **all** split positions across all layers, builds the
    finest-grain regions, and runs ``compute_peg_positions`` on each
    region independently.  Because every actual sub-panel is a
    contiguous union of one or more of these micro-regions, it is
    guaranteed to contain at least ``min_pegs`` peg holes.

    Positions are returned in absolute panel coordinates so the same
    holes appear on every layer.
    """
    from alignment_pegs import PegHole

    # Gather all unique y-split and x-split positions across every layer.
    all_x_positions = set()
    all_y_positions = set()
    for splits in splits_by_layer.values():
        for s in splits:
            if s.axis == "x":
                all_x_positions.add(round(s.position, 4))
            else:
                all_y_positions.add(round(s.position, 4))

    x_bounds = sorted(all_x_positions)
    y_bounds = sorted(all_y_positions)

    # Build micro-region boundaries
    x_edges = [0.0] + x_bounds + [panel.width]
    y_edges = [0.0] + y_bounds + [panel.height]

    all_holes = []
    seen = set()  # avoid duplicate positions

    for yi in range(len(y_edges) - 1):
        for xi in range(len(x_edges) - 1):
            region_x0 = x_edges[xi]
            region_x1 = x_edges[xi + 1]
            region_y0 = y_edges[yi]
            region_y1 = y_edges[yi + 1]
            region_w = region_x1 - region_x0
            region_h = region_y1 - region_y0

            if region_w < 1.0 or region_h < 1.0:
                continue

            # Compute pegs for this region using its local dimensions
            region_holes = compute_peg_positions(region_w, region_h, peg_params)

            # Translate from local region coords to absolute panel coords
            for rh in region_holes:
                abs_center = FreeCAD.Vector(
                    rh.center.x + region_x0,
                    rh.center.y + region_y0,
                    0,
                )
                key = (round(abs_center.x, 2), round(abs_center.y, 2))
                if key in seen:
                    continue
                seen.add(key)
                all_holes.append(PegHole(
                    center=abs_center,
                    width=rh.width,
                    length=rh.length,
                ))

    return all_holes


def _compute_panel_stagger_phase(panel_label):
    """Return a deterministic pseudo-random phase in [0, 1) per panel."""
    if not panel_label:
        return 0.0
    digest = hashlib.sha1(panel_label.encode("utf-8")).digest()
    value = int.from_bytes(digest[:4], byteorder="big", signed=False)
    return (value % 1000000) / 1000000.0


def _compute_panel_stagger_phases(panels, joint_graph=None):
    """Return deterministic, well-separated stagger phases for all panels.

    Uses evenly spaced phase slots over [0, 1) and assigns panels to slots
    deterministically.  When joint connectivity is available, neighboring
    panels are preferentially assigned to far-apart phases.
    """
    labels = sorted({p.label for p in panels if getattr(p, "label", None)})
    if not labels:
        return {}

    n = len(labels)
    if n == 1:
        return {labels[0]: 0.0}

    slots = [(idx + 0.5) / n for idx in range(n)]

    neighbors = {label: set() for label in labels}
    if joint_graph is not None:
        try:
            for joint in getattr(joint_graph, "joints", []):
                a = getattr(getattr(joint, "body_a", None), "Label", None)
                b = getattr(getattr(joint, "body_b", None), "Label", None)
                if a in neighbors and b in neighbors and a != b:
                    neighbors[a].add(b)
                    neighbors[b].add(a)
        except Exception:
            pass

    # Place high-degree labels first for better separation quality.
    order = sorted(labels, key=lambda lbl: (-len(neighbors[lbl]), lbl))

    phases = {}
    used_slots = set()

    for label in order:
        available = [s for s in slots if s not in used_slots]
        if not available:
            break

        placed_neighbor_phases = [phases[nlbl] for nlbl in neighbors[label] if nlbl in phases]

        if not placed_neighbor_phases:
            # Deterministic pseudo-random pick among available slots.
            digest = hashlib.sha1(label.encode("utf-8")).digest()
            value = int.from_bytes(digest[:4], byteorder="big", signed=False)
            chosen = sorted(available)[value % len(available)]
        else:
            def score(slot):
                dists = [_cyclic_phase_distance(slot, p) for p in placed_neighbor_phases]
                return (min(dists), sum(dists), -slot)

            chosen = max(available, key=score)

        phases[label] = chosen
        used_slots.add(chosen)

    return phases


def _cyclic_phase_distance(a, b):
    """Distance between two phases on a unit circle."""
    delta = abs(float(a) - float(b)) % 1.0
    return min(delta, 1.0 - delta)


def _canonical_split_seam(edge_start, edge_end, tol=1e-6):
    """Return a canonical seam key for vertical/horizontal split edges."""
    dx = abs(edge_end.x - edge_start.x)
    dy = abs(edge_end.y - edge_start.y)

    if dx <= tol:
        x = round((edge_start.x + edge_end.x) * 0.5, 4)
        y0 = round(min(edge_start.y, edge_end.y), 4)
        y1 = round(max(edge_start.y, edge_end.y), 4)
        return ("x", x, y0, y1)

    if dy <= tol:
        y = round((edge_start.y + edge_end.y) * 0.5, 4)
        x0 = round(min(edge_start.x, edge_end.x), 4)
        x1 = round(max(edge_start.x, edge_end.x), 4)
        return ("y", y, x0, x1)

    return None


def _split_edge_joint_side(sub_panel, seam_key, tol=1e-4):
    """Assign deterministic split-seam side from piece position vs seam."""
    axis = seam_key[0]

    if axis == "x":
        seam_x = seam_key[1]
        right = sub_panel.offset_x + sub_panel.width
        if right <= seam_x + tol:
            return "knob"
        return "socket"

    seam_y = seam_key[1]
    top = sub_panel.offset_y + sub_panel.height
    if top <= seam_y + tol:
        return "knob"
    return "socket"


def _extract_layer_index(label_text):
    """Extract 1-based layer index from labels like 'Panel-L2-A'."""
    if not label_text or "-L" not in label_text:
        return 1
    try:
        tail = label_text.split("-L", 1)[1]
        digits = []
        for ch in tail:
            if ch.isdigit():
                digits.append(ch)
            else:
                break
        if not digits:
            return 1
        return max(1, int("".join(digits)))
    except Exception:
        return 1


def _panel_group_bounds(pieces, seam_gap):
    """Compute panel-local placement bounds and split-column/row ranks."""
    if not pieces:
        return {
            "x_min": 0.0,
            "x_max": 0.0,
            "y_min": 0.0,
            "y_max": 0.0,
            "width": 0.0,
            "height": 0.0,
            "x_rank": {},
            "y_rank": {},
        }

    x_vals = sorted({round(float(rec.get("offset_x", 0.0)), 4) for rec in pieces})
    y_vals = sorted({round(float(rec.get("offset_y", 0.0)), 4) for rec in pieces})
    x_rank = {x: idx for idx, x in enumerate(x_vals)}
    y_rank = {y: idx for idx, y in enumerate(y_vals)}

    x_min = min(float(rec.get("offset_x", 0.0)) for rec in pieces)
    y_min = min(float(rec.get("offset_y", 0.0)) for rec in pieces)
    x_max = max(float(rec.get("offset_x", 0.0)) + float(rec.get("piece_width", 0.0)) for rec in pieces)
    y_max = max(float(rec.get("offset_y", 0.0)) + float(rec.get("piece_height", 0.0)) for rec in pieces)

    width = max(0.0, x_max - x_min) + max(0, len(x_vals) - 1) * seam_gap
    height = max(0.0, y_max - y_min) + max(0, len(y_vals) - 1) * seam_gap

    return {
        "x_min": x_min,
        "x_max": x_max,
        "y_min": y_min,
        "y_max": y_max,
        "width": width,
        "height": height,
        "x_rank": x_rank,
        "y_rank": y_rank,
    }


def _piece_target_position(piece_record, panel_bounds, panel_origin_x, panel_top_y,
                           seam_gap):
    """Return target (x_min, y_max) for a piece in panel-local assembly layout."""
    off_x = float(piece_record.get("offset_x", 0.0))
    off_y = float(piece_record.get("offset_y", 0.0))
    key_x = round(off_x, 4)
    key_y = round(off_y, 4)

    col = panel_bounds["x_rank"].get(key_x, 0)
    row = panel_bounds["y_rank"].get(key_y, 0)

    local_x = (off_x - panel_bounds["x_min"]) + col * seam_gap
    local_y = (off_y - panel_bounds["y_min"]) + row * seam_gap

    target_x_min = panel_origin_x + local_x
    target_y_max = panel_top_y - local_y
    return target_x_min, target_y_max


def _build_joint_summary(joint_graph):
    """Build a human-readable summary of detected joints."""
    from overlap_detector import JointType

    l_count = sum(1 for j in joint_graph.joints if j.joint_type == JointType.L_JOINT)
    t_count = sum(1 for j in joint_graph.joints if j.joint_type == JointType.T_JOINT)
    x_count = sum(1 for j in joint_graph.joints if j.joint_type == JointType.X_JOINT)

    parts = []
    if l_count:
        parts.append(f"{l_count} L-joint{'s' if l_count > 1 else ''}")
    if t_count:
        parts.append(f"{t_count} T-joint{'s' if t_count > 1 else ''}")
    if x_count:
        parts.append(f"{x_count} X-joint{'s' if x_count > 1 else ''}")

    if parts:
        return f"Detected {', '.join(parts)} across {len(joint_graph.panels)} panels"
    else:
        return f"{len(joint_graph.panels)} panels, no joints detected"


def _create_output_objects(parent_obj, output_shapes, label_wires, peg_pieces,
                           generate_all_pegs=True):
    """
    Create output document objects as children of the LaserLap feature.

    Lays out pieces in per-layer grids.  Inside each layer, pieces from the
    same panel are positioned close to their assembled-relative locations, with
    a small additional seam gap so split edges remain human-readable.

    If generate_all_pegs is True, each peg is output as its own shape.
    Otherwise, pegs are grouped by size and one instance is labeled with the count.
    """
    doc = parent_obj.Document
    SPACING = 12.0  # mm gap between panel blocks
    LAYER_SPACING = 30.0  # mm vertical gap between layer grids
    PANEL_SEAM_GAP = 2.0  # mm extra separation between split tiles

    # Remove old output objects (simple approach: delete children with our prefix)
    old_objects = [o for o in doc.Objects
                   if hasattr(o, "Label") and o.Label.startswith("LL_")]
    for old in old_objects:
        doc.removeObject(old.Name)

    # Build a map from label_text -> label_wires for pairing with cut shapes
    label_map = {}
    for label_text, wires in label_wires:
        # label_text is like "Front-L1_Label", the cut piece is "Front-L1"
        base = label_text.replace("_Label", "")
        label_map[base] = (label_text, wires)

    # Normalise shape records to a single dict format.
    norm_shapes = []
    for item in output_shapes:
        if isinstance(item, dict):
            record = dict(item)
            if "label" not in record or "face" not in record:
                continue
            record.setdefault("panel_label", record["label"].split("-L")[0])
            record.setdefault("layer_index", _extract_layer_index(record["label"]) - 1)
            record.setdefault("piece_letter", "")
            record.setdefault("offset_x", 0.0)
            record.setdefault("offset_y", 0.0)
            record.setdefault("piece_width", record["face"].BoundBox.XLength)
            record.setdefault("piece_height", record["face"].BoundBox.YLength)
            norm_shapes.append(record)
        else:
            try:
                label_text, face = item
            except Exception:
                continue
            layer_index = _extract_layer_index(label_text) - 1
            panel_label = label_text.split("-L")[0]
            norm_shapes.append({
                "label": label_text,
                "face": face,
                "panel_label": panel_label,
                "layer_index": layer_index,
                "piece_letter": "",
                "offset_x": 0.0,
                "offset_y": 0.0,
                "piece_width": face.BoundBox.XLength,
                "piece_height": face.BoundBox.YLength,
            })

    # Arrange by layer grid.
    # Each row fills left-to-right; when a row exceeds a reasonable width, wrap.
    MAX_ROW_WIDTH = 1200.0  # mm before wrapping to next row
    cursor_x = 0.0
    cursor_y = 0.0
    row_height = 0.0

    placed_label_bases = set()

    layers = sorted({max(0, int(rec["layer_index"])) for rec in norm_shapes})
    for layer_idx in layers:
        layer_shapes = [rec for rec in norm_shapes if max(0, int(rec["layer_index"])) == layer_idx]
        if not layer_shapes:
            continue

        panels = {}
        for rec in layer_shapes:
            panels.setdefault(rec["panel_label"], []).append(rec)

        for panel_label in sorted(panels.keys()):
            pieces = panels[panel_label]
            panel_bounds = _panel_group_bounds(pieces, PANEL_SEAM_GAP)
            panel_block_w = panel_bounds["width"]
            panel_block_h = panel_bounds["height"]

            if cursor_x > 0 and cursor_x + panel_block_w > MAX_ROW_WIDTH:
                cursor_x = 0.0
                cursor_y -= row_height + SPACING
                row_height = 0.0

            panel_origin_x = cursor_x
            panel_top_y = cursor_y

            for rec in pieces:
                label_text = rec["label"]
                face = rec["face"]
                bb = face.BoundBox

                target = _piece_target_position(
                    rec,
                    panel_bounds,
                    panel_origin_x,
                    panel_top_y,
                    PANEL_SEAM_GAP,
                )

                dx = target[0] - bb.XMin
                dy = target[1] - bb.YMax

                try:
                    moved_face = face.copy()
                    moved_face.translate(FreeCAD.Vector(dx, dy, 0))
                    piece_obj = doc.addObject("Part::Feature", f"LL_{label_text}")
                    piece_obj.Label = f"LL_{label_text}"
                    piece_obj.Shape = moved_face
                except Exception as e:
                    FreeCAD.Console.PrintWarning(
                        f"LaserLap: Failed to create output for '{label_text}': {e}\n"
                    )

                if label_text in label_map:
                    lbl_name, lbl_wires = label_map[label_text]
                    try:
                        if lbl_wires:
                            compound = Part.Compound(lbl_wires)
                            moved_lbl = compound.copy()
                            moved_lbl.translate(FreeCAD.Vector(dx, dy, 0))
                            label_obj = doc.addObject("Part::Feature", f"LL_{lbl_name}")
                            label_obj.Label = f"LL_{lbl_name}"
                            label_obj.Shape = moved_lbl
                            placed_label_bases.add(label_text)
                    except Exception as e:
                        FreeCAD.Console.PrintWarning(
                            f"LaserLap: Failed to create label '{lbl_name}': {e}\n"
                        )

            cursor_x += panel_block_w + SPACING
            row_height = max(row_height, panel_block_h)

        # End of one layer block
        cursor_x = 0.0
        cursor_y -= row_height + LAYER_SPACING
        row_height = 0.0

    # Place any unmatched labels (shouldn't happen, but be safe)
    for label_text, wires in label_wires:
        base = label_text.replace("_Label", "")
        if base in placed_label_bases:
            continue
        try:
            if wires:
                compound = Part.Compound(wires)
                label_obj = doc.addObject("Part::Feature", f"LL_{label_text}")
                label_obj.Label = f"LL_{label_text}"
                label_obj.Shape = compound
        except Exception as e:
            FreeCAD.Console.PrintWarning(
                f"LaserLap: Failed to create label '{label_text}': {e}\n"
            )

    # Place peg pieces after the layer grids
    cursor_y -= SPACING * 2
    cursor_x = 0.0

    if generate_all_pegs:
        # Emit every individual peg shape
        for idx, peg in enumerate(peg_pieces):
            try:
                if peg.face:
                    pf = peg.face.copy()
                    pbb = pf.BoundBox
                    # Wrap to next row if needed
                    if cursor_x > 0 and cursor_x + pbb.XLength > MAX_ROW_WIDTH:
                        cursor_x = 0.0
                        cursor_y -= row_height + SPACING
                        row_height = 0.0
                    dx = cursor_x - pbb.XMin
                    dy = cursor_y - pbb.YMin - pbb.YLength
                    pf.translate(FreeCAD.Vector(dx, dy, 0))
                    peg_name = f"{peg.label}_{idx + 1}"
                    peg_obj = doc.addObject("Part::Feature", f"LL_{peg_name}")
                    peg_obj.Label = f"LL_{peg_name}"
                    peg_obj.Shape = pf
                    cursor_x += pbb.XLength + SPACING
                    row_height = max(row_height, pbb.YLength)
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Failed to create peg '{peg.label}_{idx}': {e}\n"
                )
    else:
        # Group pegs by label and emit one instance with count
        peg_groups = {}
        for peg in peg_pieces:
            if peg.label not in peg_groups:
                peg_groups[peg.label] = {"count": 0, "face": peg.face}
            peg_groups[peg.label]["count"] += 1

        for peg_label, info in peg_groups.items():
            try:
                if info["face"]:
                    pf = info["face"].copy()
                    pbb = pf.BoundBox
                    dx = cursor_x - pbb.XMin
                    dy = cursor_y - pbb.YMin - pbb.YLength
                    pf.translate(FreeCAD.Vector(dx, dy, 0))
                    peg_obj = doc.addObject("Part::Feature", f"LL_{peg_label}_x{info['count']}")
                    peg_obj.Label = f"LL_{peg_label}_x{info['count']}"
                    peg_obj.Shape = pf
                    cursor_x += pbb.XLength + SPACING
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Failed to create peg '{peg_label}': {e}\n"
                )
