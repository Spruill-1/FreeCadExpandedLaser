# SPDX-License-Identifier: LGPL-2.1-or-later
"""
laserlap_feature.py — Parametric FreeCAD document object for LaserLap.

Ties together the entire pipeline: overlap detection → panel extraction →
bricklaying → splitting → staggering → joint generation → peg holes →
kerf compensation → label generation → output shapes.
"""

import os
import json
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional

import FreeCAD
import Part

from panel_extractor import extract_panels, Panel
from overlap_detector import detect_overlaps, assign_layer_roles, JointGraph, JointType
from bricklayer import (
    apply_bricklaying,
    BricklayResult,
    _unify_coplanar_faces,
    _find_joint_edge_on_panel,
)
from panel_splitter import CuttingEnvelope, compute_splits, split_layer_outline
from layer_stagger import stagger_all_layers, validate_stagger
from joint_generator import JointParams
from finger_joints import apply_finger_joints_to_panel
from alignment_pegs import PegParams, compute_peg_positions, cut_peg_holes, generate_peg_pieces
from kerf_compensator import apply_kerf_compensation, compensate_peg_piece
from label_generator import LabelParams, generate_label, create_label_wires


# Cache numeric glyph wires so placement attempts don't repeatedly invoke
# expensive font outline generation.
_NUMBER_FONT_WIRE_CACHE = {}
_NUMBER_PLACEMENT_HINT_CACHE = {}
_NUMBER_FONT_WIRE_CACHE_MAX = 256
_NUMBER_PLACEMENT_HINT_CACHE_MAX = 2048


def _debug_log_candidate_paths():
    """Return candidate log-file paths for pipeline exception traces."""
    candidates = []

    try:
        base_dir = str(FreeCAD.getUserAppDataDir() or "").strip()
    except Exception:
        base_dir = ""
    if base_dir:
        candidates.append(os.path.join(base_dir, "LaserLap", "logs", "laserlap_debug.log"))

    candidates.append(
        os.path.join(os.path.dirname(__file__), "logs", "laserlap_debug.log")
    )

    try:
        import tempfile
        candidates.append(
            os.path.join(tempfile.gettempdir(), "LaserLap", "logs", "laserlap_debug.log")
        )
    except Exception:
        pass

    seen = set()
    ordered = []
    for path in candidates:
        norm = os.path.normcase(os.path.normpath(path))
        if norm in seen:
            continue
        seen.add(norm)
        ordered.append(path)
    return ordered


def _append_debug_log(context, traceback_text):
    """Append one traceback record to the first writable debug-log path."""
    from datetime import datetime

    for log_path in _debug_log_candidate_paths():
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(f"[{datetime.now().isoformat(timespec='seconds')}] {context}\n")
                handle.write((traceback_text or "").rstrip())
                handle.write("\n\n")
            return log_path
        except Exception:
            continue
    return None


def _report_exception_with_traceback(context):
    """Print traceback to console and persist it to disk for debugging."""
    import traceback

    trace = traceback.format_exc()
    log_path = _append_debug_log(context, trace)
    FreeCAD.Console.PrintError(f"LaserLap: {context}.\n{trace}\n")
    if log_path:
        FreeCAD.Console.PrintError(
            f"LaserLap: Debug log written to {log_path}\n"
        )
    else:
        FreeCAD.Console.PrintError(
            "LaserLap: Failed to write debug log to disk.\n"
        )


class _PipelineProgress:
    """Best-effort GUI progress indicator for long-running pipeline phases."""

    def __init__(self):
        self._indicator = None
        self._active = False
        self._dialog = None
        self._current = 0
        self._total = 0

    def _pump_gui(self):
        if not bool(getattr(FreeCAD, "GuiUp", False)):
            return
        try:
            import FreeCADGui  # type: ignore
            FreeCADGui.updateGui()
        except Exception:
            pass
        try:
            from PySide import QtWidgets  # type: ignore
            app = QtWidgets.QApplication.instance()
            if app is not None:
                app.processEvents()
        except Exception:
            pass

    def start(self, message, total_steps):
        if not bool(getattr(FreeCAD, "GuiUp", False)):
            return
        try:
            total = max(1, int(total_steps))
        except Exception:
            total = 1
        self._current = 0
        self._total = total
        try:
            self._indicator = FreeCAD.Base.ProgressIndicator()
            self._indicator.start(str(message or "LaserLap"), total)
            self._active = True
        except Exception:
            self._indicator = None
            self._active = False
        try:
            from PySide import QtWidgets, QtCore  # type: ignore
            parent = None
            try:
                import FreeCADGui  # type: ignore
                parent = FreeCADGui.getMainWindow()
            except Exception:
                parent = None
            self._dialog = QtWidgets.QProgressDialog(
                str(message or "LaserLap"),
                "",
                0,
                total,
                parent,
            )
            self._dialog.setWindowModality(QtCore.Qt.NonModal)
            self._dialog.setMinimumDuration(0)
            self._dialog.setCancelButton(None)
            self._dialog.setAutoClose(True)
            self._dialog.setAutoReset(True)
            self._dialog.setValue(0)
            self._dialog.show()
        except Exception:
            self._dialog = None
        self._pump_gui()

    def advance(self, steps=1, message=None):
        if not self._active or self._indicator is None:
            return
        try:
            count = max(1, int(steps))
        except Exception:
            count = 1
        for _ in range(count):
            try:
                self._indicator.next()
            except Exception:
                break
        self._current = min(self._total, self._current + count)
        if self._dialog is not None:
            try:
                if message:
                    self._dialog.setLabelText(str(message))
                self._dialog.setValue(int(self._current))
            except Exception:
                pass
        self._pump_gui()

    def stop(self):
        if self._dialog is not None:
            try:
                self._dialog.setValue(int(self._total))
                self._dialog.close()
            except Exception:
                pass
            self._dialog = None
        if self._active and self._indicator is not None:
            try:
                self._indicator.stop()
            except Exception:
                pass
        self._active = False
        self._indicator = None
        self._pump_gui()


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
        obj.addProperty(
            "App::PropertyLength", "PegKerfWidth", "Kerf",
            "Kerf width override for alignment pegs/peg holes (0 = use KerfWidth)"
        ).PegKerfWidth = 0.0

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
        obj.addProperty(
            "App::PropertyBool", "PreventThinTabs", "Joints",
            "Skip very narrow finger tabs/notches that are hard to cut reliably"
        ).PreventThinTabs = True
        obj.addProperty(
            "App::PropertyLength", "MinTabFeatureWidth", "Joints",
            "Minimum finger-tab/notch width to keep when thin-tab guard is enabled (mm)"
        ).MinTabFeatureWidth = 0.8

        # --- Splitting ---
        obj.addProperty(
            "App::PropertyEnumeration", "SplitMode", "Splitting",
            "Panel splitting mode"
        ).SplitMode = ["Auto", "Manual"]
        obj.SplitMode = "Auto"
        obj.addProperty(
            "App::PropertyFloat", "SplitDensity", "Splitting",
            "Auto-split aggressiveness (>1 creates smaller, more pieces)"
        ).SplitDensity = 1.15
        obj.addProperty(
            "App::PropertyInteger", "MaxPlanningThreads", "Performance",
            "Maximum worker threads for panel planning (0 = auto)"
        ).MaxPlanningThreads = 0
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
            "App::PropertyLength", "PegDepthOffset", "Pegs",
            "Shorten peg depth axis to avoid protruding past panel faces (mm)"
        ).PegDepthOffset = 0.25
        obj.addProperty(
            "App::PropertyLength", "PegClearance", "Pegs",
            "Peg hole clearance per side (mm)"
        ).PegClearance = 0.1
        obj.addProperty(
            "App::PropertyLength", "PegSafeBoundary", "Pegs",
            "Minimum boundary margin from piece edges to peg-hole rectangle (mm)"
        ).PegSafeBoundary = 0.75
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
        obj.addProperty(
            "App::PropertyBool", "OverlapGuides", "Labels",
            "Draw overlapping-layer guide outlines instead of pegs+labels"
        ).OverlapGuides = False
        obj.addProperty(
            "App::PropertyEnumeration", "EngraveLabelMode", "Labels",
            "Engraved label style: numbers or full text"
        ).EngraveLabelMode = ["Numbers", "Full Labels", "None"]
        obj.EngraveLabelMode = "Numbers"
        obj.addProperty(
            "App::PropertyBool", "GuideNumberMirrorCompensation", "Labels",
            "Mirror overlap-guide numbers horizontally to counter mirrored imports"
        ).GuideNumberMirrorCompensation = True
        obj.addProperty(
            "App::PropertyEnumeration", "NumberPlacementMode", "Labels",
            "Numeric label placement quality/speed tradeoff"
        ).NumberPlacementMode = ["Fast", "Balanced", "Precise"]
        obj.NumberPlacementMode = "Fast"

        # --- Output layout ---
        obj.addProperty(
            "App::PropertyLength", "PieceGap", "Output Layout",
            "Minimum gap between separate output pieces in layout (mm)"
        ).PieceGap = 2.0
        obj.addProperty(
            "App::PropertyBool", "ExportLayerPlates", "Output Layout",
            "Export per-layer plate SVGs sized to the cutting envelope"
        ).ExportLayerPlates = True
        obj.addProperty(
            "App::PropertyFloat", "NestingAggressiveness", "Output Layout",
            "0 = keep panels separate on plates, 1 = aggressively mix panels while nesting"
        ).NestingAggressiveness = 1.0
        obj.addProperty(
            "App::PropertyBool", "PreviewFullSolids", "Preview",
            "Assembly preview builds full-thickness solids (slower)"
        ).PreviewFullSolids = True
        obj.addProperty(
            "App::PropertyString", "PreviewNominalBrepMap", "Preview",
            "JSON map of source piece labels to nominal pre-kerf BREP strings"
        ).PreviewNominalBrepMap = "{}"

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
        """Run the full LaserLap pipeline and persist failures with traceback."""
        progress = _PipelineProgress()
        estimated_steps = 6 + max(1, len(list(getattr(obj, "Sources", []) or [])))
        progress.start("LaserLap: Building panels...", estimated_steps)
        try:
            self._execute_pipeline(obj, progress=progress)
        except Exception:
            _report_exception_with_traceback("Pipeline execute failed")
            raise
        finally:
            progress.stop()

    def _execute_pipeline(self, obj, progress=None):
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

        # Backward compatibility for documents created before PieceGap existed.
        if not hasattr(obj, "PieceGap"):
            obj.addProperty(
                "App::PropertyLength", "PieceGap", "Output Layout",
                "Minimum gap between separate output pieces in layout (mm)"
            ).PieceGap = 2.0
        if not hasattr(obj, "ExportLayerPlates"):
            obj.addProperty(
                "App::PropertyBool", "ExportLayerPlates", "Output Layout",
                "Export per-layer plate SVGs sized to the cutting envelope"
            ).ExportLayerPlates = True
        if not hasattr(obj, "NestingAggressiveness"):
            obj.addProperty(
                "App::PropertyFloat", "NestingAggressiveness", "Output Layout",
                "0 = keep panels separate on plates, 1 = aggressively mix panels while nesting"
            ).NestingAggressiveness = 1.0
        if not hasattr(obj, "PreviewFullSolids"):
            obj.addProperty(
                "App::PropertyBool", "PreviewFullSolids", "Preview",
                "Assembly preview builds full-thickness solids (slower)"
            ).PreviewFullSolids = True
        if not hasattr(obj, "PreviewNominalBrepMap"):
            obj.addProperty(
                "App::PropertyString", "PreviewNominalBrepMap", "Preview",
                "JSON map of source piece labels to nominal pre-kerf BREP strings"
            ).PreviewNominalBrepMap = "{}"
        if not hasattr(obj, "PreventThinTabs"):
            obj.addProperty(
                "App::PropertyBool", "PreventThinTabs", "Joints",
                "Skip very narrow finger tabs/notches that are hard to cut reliably"
            ).PreventThinTabs = True
        if not hasattr(obj, "MinTabFeatureWidth"):
            obj.addProperty(
                "App::PropertyLength", "MinTabFeatureWidth", "Joints",
                "Minimum finger-tab/notch width to keep when thin-tab guard is enabled (mm)"
            ).MinTabFeatureWidth = 0.8
        if not hasattr(obj, "OverlapGuides"):
            obj.addProperty(
                "App::PropertyBool", "OverlapGuides", "Labels",
                "Draw overlapping-layer guide outlines instead of pegs+labels"
            ).OverlapGuides = False
        if not hasattr(obj, "EngraveLabelMode"):
            obj.addProperty(
                "App::PropertyEnumeration", "EngraveLabelMode", "Labels",
                "Engraved label style: numbers or full text"
            ).EngraveLabelMode = ["Numbers", "Full Labels", "None"]
            if bool(getattr(obj, "OverlapGuides", False)):
                obj.EngraveLabelMode = "Numbers"
            elif bool(getattr(obj, "ShowLabels", True)):
                obj.EngraveLabelMode = "Full Labels"
            else:
                obj.EngraveLabelMode = "None"
        if not hasattr(obj, "GuideNumberMirrorCompensation"):
            obj.addProperty(
                "App::PropertyBool", "GuideNumberMirrorCompensation", "Labels",
                "Mirror overlap-guide numbers horizontally to counter mirrored imports"
            ).GuideNumberMirrorCompensation = True
        if not hasattr(obj, "SplitDensity"):
            obj.addProperty(
                "App::PropertyFloat", "SplitDensity", "Splitting",
                "Auto-split aggressiveness (>1 creates smaller, more pieces)"
            ).SplitDensity = 1.15
        if not hasattr(obj, "MaxPlanningThreads"):
            obj.addProperty(
                "App::PropertyInteger", "MaxPlanningThreads", "Performance",
                "Maximum worker threads for panel planning (0 = auto)"
            ).MaxPlanningThreads = 0
        if not hasattr(obj, "PegKerfWidth"):
            obj.addProperty(
                "App::PropertyLength", "PegKerfWidth", "Kerf",
                "Kerf width override for alignment pegs/peg holes (0 = use KerfWidth)"
            ).PegKerfWidth = 0.0
        if not hasattr(obj, "PegDepthOffset"):
            obj.addProperty(
                "App::PropertyLength", "PegDepthOffset", "Pegs",
                "Shorten peg depth axis to avoid protruding past panel faces (mm)"
            ).PegDepthOffset = 0.25
        if not hasattr(obj, "PegSafeBoundary"):
            obj.addProperty(
                "App::PropertyLength", "PegSafeBoundary", "Pegs",
                "Minimum boundary margin from piece edges to peg-hole rectangle (mm)"
            ).PegSafeBoundary = 0.75
        if not hasattr(obj, "NumberPlacementMode"):
            obj.addProperty(
                "App::PropertyEnumeration", "NumberPlacementMode", "Labels",
                "Numeric label placement quality/speed tradeoff"
            ).NumberPlacementMode = ["Fast", "Balanced", "Precise"]
            obj.NumberPlacementMode = "Fast"

        engrave_label_mode = _resolve_engrave_label_mode(obj)
        number_placement_mode = _resolve_number_placement_mode(obj)
        number_mirror = bool(getattr(obj, "GuideNumberMirrorCompensation", True))
        obj.PreviewNominalBrepMap = "{}"

        FreeCAD.Console.PrintMessage("LaserLap: Starting pipeline...\n")
        if engrave_label_mode == "numbers":
            FreeCAD.Console.PrintMessage("LaserLap: Engrave labels = numbers\n")
        elif engrave_label_mode == "full":
            FreeCAD.Console.PrintMessage("LaserLap: Engrave labels = full text\n")
        else:
            FreeCAD.Console.PrintMessage("LaserLap: Engrave labels = none\n")
        if progress is not None:
            progress.advance(message="LaserLap: Extracting panels...")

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
        if progress is not None:
            progress.advance(message="LaserLap: Detecting joints...")

        # 2. Detect overlaps
        joint_graph = detect_overlaps(obj.Sources)
        joint_summary = _build_joint_summary(joint_graph)
        obj.JointSummary = joint_summary
        FreeCAD.Console.PrintMessage(f"LaserLap: {joint_summary}\n")
        if progress is not None:
            progress.advance(message="LaserLap: Applying bricklaying...")

        # 3. Assign layer roles
        layer_roles = assign_layer_roles(joint_graph)

        # 4. Build joint params
        joint_params = JointParams(
            tab_width=float(obj.TabWidth),
            tab_height=float(obj.TabHeight),
            neck_width=float(obj.NeckWidth),
            clearance=float(obj.JointClearance),
        )
        thin_tab_guard = bool(getattr(obj, "PreventThinTabs", True))
        min_tab_feature_width = max(0.0, float(getattr(obj, "MinTabFeatureWidth", 0.8)))
        setattr(joint_params, "prevent_thin_tabs", thin_tab_guard)
        setattr(joint_params, "min_tab_width", min_tab_feature_width)

        # 5. Apply bricklaying
        bricklay_result = apply_bricklaying(
            panels, joint_graph, layer_roles, joint_params,
            material_thickness=material_thickness,
        )
        FreeCAD.Console.PrintMessage(
            "LaserLap: Bricklaying joint modifications applied\n"
        )
        if progress is not None:
            progress.advance(message="LaserLap: Planning/splitting panels...")
        fit_warnings = _validate_corner_joint_fit(
            panels,
            joint_graph,
            bricklay_result,
            material_thickness=material_thickness,
            sample_step=max(5.0, float(joint_params.tab_width) * 0.5),
        )
        for warning in fit_warnings[:12]:
            FreeCAD.Console.PrintWarning(f"LaserLap: {warning}\n")
        if len(fit_warnings) > 12:
            FreeCAD.Console.PrintWarning(
                f"LaserLap: ... {len(fit_warnings) - 12} additional fit warning(s)\n"
            )

        # 6. Compute splits
        envelope = CuttingEnvelope(
            width=float(obj.EnvelopeWidth),
            height=float(obj.EnvelopeHeight),
            margin=float(obj.EnvelopeMargin),
        )
        split_density = max(1.0, float(getattr(obj, "SplitDensity", 1.15)))

        # 7-10. Process each panel's layers
        peg_params = PegParams(
            peg_width=float(obj.PegWidth),
            peg_length=float(obj.PegLength),
            clearance=float(obj.PegClearance),
            spacing=float(obj.PegSpacing),
            min_pegs=int(obj.MinPegsPerPiece),
            depth_offset=float(getattr(obj, "PegDepthOffset", 0.25)),
        )
        peg_params.resolve(material_thickness)
        generate_all_pegs = obj.GenerateAllPegs

        label_params = LabelParams(
            enabled=(engrave_label_mode == "full"),
            font_height=float(obj.LabelHeight),
            font_name=obj.LabelFont,
            cut_color=obj.CutColor,
            engrave_color=obj.EngraveColor,
        )

        kerf = float(obj.KerfWidth)
        peg_kerf = float(getattr(obj, "PegKerfWidth", 0.0))
        if peg_kerf <= 0:
            peg_kerf = kerf
        peg_safe_boundary = max(0.0, float(getattr(obj, "PegSafeBoundary", 0.75)))

        all_output_shapes = []
        all_label_wires = []
        all_peg_pieces = []
        total_pieces = 0
        ambiguous_peg_assignments = 0
        tile_edge_rejections = 0

        panel_phase_map = _compute_panel_stagger_phases(panels, joint_graph)
        split_tab_height = min(joint_params.tab_height, material_thickness)
        import dataclasses as _dc
        split_params = _dc.replace(
            joint_params,
            tab_height=split_tab_height,
        )
        setattr(split_params, "prevent_thin_tabs", thin_tab_guard)
        setattr(split_params, "min_tab_width", min_tab_feature_width)

        # Prepare panel-layer geometry ordering first (shape access),
        # then compute split/stagger/peg planning in parallel.
        prepared_panels = []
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

            prepared_panels.append({
                "panel": panel,
                "layer_outlines": layer_outlines,
            })

        panel_plans = {}
        alignment_pegs_enabled = bool(obj.AlignmentPegs)
        cpu_count = max(1, int(os.cpu_count() or 1))
        panel_count = max(1, len(prepared_panels))
        try:
            requested_threads = int(getattr(obj, "MaxPlanningThreads", 0))
        except Exception:
            requested_threads = 0

        if requested_threads > 0:
            # Explicit override: trust user request, but clamp to safe bounds.
            worker_count = min(max(1, requested_threads), cpu_count, panel_count)
        else:
            # Auto mode should favor responsiveness over max throughput.
            # A small cap avoids oversubscription stalls on high-core machines.
            auto_cap = 4
            if panel_count <= 2:
                worker_count = 1
            else:
                worker_count = min(cpu_count, panel_count, auto_cap)

        if worker_count > 1:
            FreeCAD.Console.PrintMessage(
                f"LaserLap: Parallel panel planning with {worker_count} worker(s)\n"
            )
        if worker_count > 1 and prepared_panels:
            try:
                with ThreadPoolExecutor(max_workers=worker_count) as executor:
                    futures = {}
                    for prep in prepared_panels:
                        panel = prep["panel"]
                        panel_phase = panel_phase_map.get(panel.label, 0.0)
                        fut = executor.submit(
                            _build_panel_processing_plan,
                            panel,
                            envelope,
                            split_tab_height,
                            split_density,
                            panel_phase,
                            alignment_pegs_enabled,
                            peg_params,
                            peg_safe_boundary,
                        )
                        futures[fut] = panel.label

                    for fut in as_completed(futures):
                        panel_label = futures[fut]
                        panel_plans[panel_label] = fut.result()
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Parallel panel planning disabled ({e}); "
                    "falling back to sequential planning.\n"
                )
                panel_plans = {}

        panel_work_items = []
        for panel_idx, prep in enumerate(prepared_panels):
            panel = prep["panel"]
            layer_outlines = prep["layer_outlines"]
            plan = panel_plans.get(panel.label)
            if plan is None:
                panel_phase = panel_phase_map.get(panel.label, 0.0)
                plan = _build_panel_processing_plan(
                    panel,
                    envelope,
                    split_tab_height,
                    split_density,
                    panel_phase,
                    alignment_pegs_enabled,
                    peg_params,
                    peg_safe_boundary,
                )
                panel_plans[panel.label] = plan
            panel_work_items.append((panel_idx, panel, layer_outlines, plan))

        panel_results = {}
        if worker_count > 1 and panel_work_items:
            FreeCAD.Console.PrintMessage(
                f"LaserLap: Parallel panel processing with {worker_count} worker(s)\n"
            )
            try:
                with ThreadPoolExecutor(max_workers=worker_count) as executor:
                    futures = {}
                    for panel_idx, panel, layer_outlines, plan in panel_work_items:
                        fut = executor.submit(
                            _process_panel_geometry_output,
                            panel,
                            layer_outlines,
                            plan,
                            split_params,
                            kerf,
                            peg_kerf,
                            peg_params,
                            material_thickness,
                            peg_safe_boundary,
                        )
                        futures[fut] = panel_idx
                    for fut in as_completed(futures):
                        panel_results[futures[fut]] = fut.result()
            except Exception as e:
                FreeCAD.Console.PrintWarning(
                    f"LaserLap: Parallel panel processing disabled ({e}); "
                    "falling back to sequential processing.\n"
                )
                panel_results = {}

        if not panel_results and panel_work_items:
            for panel_idx, panel, layer_outlines, plan in panel_work_items:
                panel_results[panel_idx] = _process_panel_geometry_output(
                    panel,
                    layer_outlines,
                    plan,
                    split_params,
                    kerf,
                    peg_kerf,
                    peg_params,
                    material_thickness,
                    peg_safe_boundary,
                )

        for panel_idx, panel, _layer_outlines, _plan in panel_work_items:
            result = panel_results.get(panel_idx)
            if result is None:
                continue

            panel_label = str(result.get("panel_label", panel.label) or panel.label)
            for sw in result.get("stagger_warnings", []) or []:
                FreeCAD.Console.PrintWarning(f"LaserLap: {panel_label}: {sw}\n")

            ambiguous_peg_assignments += int(result.get("ambiguous_peg_assignments", 0) or 0)
            tile_edge_rejections += int(result.get("tile_edge_rejections", 0) or 0)

            panel_output_shapes = list(result.get("output_shapes", []) or [])
            panel_peg_pieces = list(result.get("peg_pieces", []) or [])

            for rec in panel_output_shapes:
                face = rec.get("face")
                if face is None:
                    continue
                label_text = str(rec.get("label", "") or "")
                layer_idx = int(rec.get("layer_index", 0) or 0)
                piece_letter = str(rec.get("piece_letter", "") or "")

                piece_number = total_pieces + 1
                rec["piece_number"] = piece_number
                all_output_shapes.append(rec)
                total_pieces += 1

                if engrave_label_mode == "numbers":
                    index_wires = _generate_piece_index_wires(
                        piece_number, face, label_params,
                        avoid_wires=None,
                        mirror_x=number_mirror,
                        placement_mode=number_placement_mode,
                    )
                    if index_wires:
                        all_label_wires.append((f"{label_text}_Label", index_wires))
                elif engrave_label_mode == "full":
                    label = generate_label(
                        panel_label, layer_idx, piece_letter,
                        face, label_params,
                    )
                    if label and label.wires:
                        all_label_wires.append((f"{label_text}_Label", label.wires))

            all_peg_pieces.extend(panel_peg_pieces)

            if progress is not None:
                progress.advance(message=f"LaserLap: Processing panel {panel_label}...")

        if ambiguous_peg_assignments > 0:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Skipped "
                f"{ambiguous_peg_assignments} peg hole assignment(s) "
                "that overlapped multiple pieces.\n"
            )
        if tile_edge_rejections > 0:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Skipped "
                f"{tile_edge_rejections} peg hole candidate(s) "
                "too close to tile edges across layers.\n"
            )

        preview_nominal_map = {}
        if kerf > 0 or peg_kerf > 0:
            preview_nominal_map = _build_preview_nominal_brep_map(all_output_shapes)
        try:
            obj.PreviewNominalBrepMap = json.dumps(
                preview_nominal_map, separators=(",", ":")
            )
        except Exception:
            obj.PreviewNominalBrepMap = "{}"

        # 11. Create output shapes in the document
        piece_gap = max(0.0, float(getattr(obj, "PieceGap", 2.0)))
        nesting_aggressiveness = max(
            0.0,
            min(1.0, float(getattr(obj, "NestingAggressiveness", 1.0))),
        )
        _create_output_objects(
            obj, all_output_shapes, all_label_wires,
            all_peg_pieces, generate_all_pegs,
            piece_gap=piece_gap,
            nesting_aggressiveness=nesting_aggressiveness,
        )
        if progress is not None:
            progress.advance(message="LaserLap: Building assembly preview...")
        preview_count = _auto_rebuild_default_assembly_preview(obj)
        if progress is not None:
            progress.advance(message="LaserLap: Finalizing...")

        obj.TotalPieces = total_pieces
        obj.TotalPegs = len(all_peg_pieces)

        if preview_count > 0:
            FreeCAD.Console.PrintMessage(
                f"LaserLap: Assembly preview refreshed ({preview_count} pieces)\n"
            )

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

    try:
        doc.recompute()
    except Exception:
        _report_exception_with_traceback(
            "Recompute failed while creating feature"
        )
        raise
    return obj


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _auto_rebuild_default_assembly_preview(feature_obj):
    """Refresh assembled preview and hide flat layout outputs in GUI sessions."""
    if not getattr(FreeCAD, "GuiUp", False):
        return 0
    doc = getattr(feature_obj, "Document", None)
    if doc is None:
        return 0

    try:
        from laserlap_commands import rebuild_assembly_preview_from_feature
    except Exception as e:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Preview helper unavailable ({e}); skipping auto-preview.\n"
        )
        return 0

    try:
        placed = rebuild_assembly_preview_from_feature(
            doc,
            feature_obj,
            build_solids=True,
            selected_panel_labels=None,
            offset_from_sources=True,
            hide_flat_layout=True,
            warn_if_missing=False,
        )
        return int(placed or 0)
    except Exception as e:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Auto preview refresh failed ({e}); keeping flat layout visible.\n"
        )
        return 0


def _resolve_engrave_label_mode(obj):
    """Resolve engrave label mode with backward compatibility."""
    raw = str(getattr(obj, "EngraveLabelMode", "") or "").strip().lower()
    if raw in {"numbers", "number", "numeric"}:
        return "numbers"
    if raw in {"full labels", "full label", "full", "text", "full text"}:
        return "full"
    if raw in {"none", "off", "disabled"}:
        return "none"

    # Legacy behavior fallback:
    # - OverlapGuides=True meant numeric marker mode.
    # - ShowLabels=True meant full text labels.
    if bool(getattr(obj, "OverlapGuides", False)):
        return "numbers"
    if bool(getattr(obj, "ShowLabels", True)):
        return "full"
    return "none"


def _resolve_number_placement_mode(obj):
    """Resolve numeric label placement mode with safe fallback."""
    raw = str(getattr(obj, "NumberPlacementMode", "") or "").strip().lower()
    if raw in {"fast", "speed", "quick"}:
        return "fast"
    if raw in {"balanced", "balance", "normal", "default"}:
        return "balanced"
    if raw in {"precise", "quality", "slow"}:
        return "precise"
    return "fast"


def _number_placement_profile(mode):
    """Return candidate/clearance profile for numeric label placement."""
    if mode == "precise":
        return {
            "scales": (1.00, 0.86, 0.74, 0.62, 0.52, 0.42, 0.34),
            "max_candidates": None,
            "check_boundary_clearance": True,
            "rescue": True,
        }
    if mode == "balanced":
        return {
            "scales": (1.00, 0.86, 0.74, 0.62, 0.52),
            "max_candidates": 36,
            "check_boundary_clearance": True,
            "rescue": True,
        }
    return {
        "scales": (1.00, 0.84, 0.70, 0.56, 0.44),
        "max_candidates": 20,
        "check_boundary_clearance": False,
        "rescue": False,
    }


def _cache_set_limited(cache, key, value, max_size):
    """Set a cache key and trim aggressively when it grows too large."""
    if len(cache) >= max_size:
        cache.clear()
    cache[key] = value


def _build_panel_processing_plan(panel, envelope, split_tab_height, split_density,
                                 panel_phase, alignment_pegs_enabled, peg_params,
                                 peg_safe_boundary=0.0):
    """Compute split/stagger/peg planning for one panel."""
    base_splits = compute_splits(
        panel.width, panel.height, envelope,
        layer_count=panel.layer_count,
        joint_allowance=split_tab_height,
        split_density=split_density,
    )

    splits_by_layer = stagger_all_layers(
        base_splits, panel.layer_count,
        panel.width, panel.height,
        panel_phase=panel_phase,
    )

    stagger_warnings = validate_stagger(splits_by_layer)

    panel_peg_holes = []
    if alignment_pegs_enabled:
        # Compute peg positions so every sub-panel in every layer gets at
        # least min_pegs. Pegs share absolute coordinates across layers.
        panel_peg_holes = _compute_pegs_for_split_regions(
            panel, splits_by_layer, peg_params,
            tile_edge_margin=peg_safe_boundary,
        )

    return {
        "base_splits": base_splits,
        "splits_by_layer": splits_by_layer,
        "stagger_warnings": stagger_warnings,
        "panel_peg_holes": panel_peg_holes,
    }


def _process_panel_geometry_output(panel, layer_outlines, plan, split_params,
                                   kerf, peg_kerf, peg_params, material_thickness,
                                   peg_safe_boundary=0.0):
    """Build kerf/peg-ready piece geometry for one panel."""
    base_splits = plan["base_splits"]
    splits_by_layer = plan["splits_by_layer"]
    panel_peg_holes = list(plan.get("panel_peg_holes", []) or [])

    prepared_layers = []
    panel_tile_wires = []

    for layer_idx, layer_outline in enumerate(layer_outlines):
        layer_splits = splits_by_layer.get(layer_idx, base_splits)
        sub_panels = split_layer_outline(
            layer_outline, layer_splits,
            panel.width, panel.height,
        )

        prepared_sub_panels = []
        for sp in sub_panels:
            face = sp.face
            face = _unify_coplanar_faces(face)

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
                    prefer_wire=(seam_side == "knob" and len(sp.split_edges) == 1),
                )

            face = _unify_coplanar_faces(face)

            if peg_safe_boundary > 1e-9:
                for wire in getattr(face, "Wires", []) or []:
                    if wire and getattr(wire, "Edges", None):
                        try:
                            panel_tile_wires.append(wire.copy())
                        except Exception:
                            panel_tile_wires.append(wire)

            prepared_sub_panels.append({
                "sub_panel": sp,
                "face": face,
            })

        prepared_layers.append({
            "layer_index": layer_idx,
            "sub_panels": prepared_sub_panels,
        })

    tile_edge_rejections = 0
    filtered_panel_peg_holes = panel_peg_holes
    if panel_peg_holes and peg_safe_boundary > 1e-9 and panel_tile_wires:
        tile_edge_shape = _shape_from_wires(panel_tile_wires)
        if tile_edge_shape is not None:
            filtered_panel_peg_holes = []
            for ph in panel_peg_holes:
                if _peg_hole_clear_of_tile_edges(
                    ph, tile_edge_shape, peg_safe_boundary
                ):
                    filtered_panel_peg_holes.append(ph)
                else:
                    tile_edge_rejections += 1

    output_shapes = []
    peg_pieces = []
    ambiguous_peg_assignments = 0

    for layer_data in prepared_layers:
        layer_idx = layer_data["layer_index"]
        prepared_sub_panels = layer_data["sub_panels"]

        peg_holes_by_piece = {}
        if filtered_panel_peg_holes and prepared_sub_panels:
            peg_holes_by_piece, ambiguous_count = _assign_peg_holes_to_subpanels(
                [rec["face"] for rec in prepared_sub_panels],
                filtered_panel_peg_holes,
                safe_boundary=peg_safe_boundary,
            )
            ambiguous_peg_assignments += int(ambiguous_count)

        for piece_idx, rec in enumerate(prepared_sub_panels):
            sp = rec["sub_panel"]
            face = rec["face"]
            peg_holes = list(peg_holes_by_piece.get(piece_idx, [])) if peg_holes_by_piece else []
            if peg_holes:
                face = cut_peg_holes(face, peg_holes)

            face = _unify_coplanar_faces(face)
            nominal_brep = ""
            try:
                nominal_brep = face.exportBrepToString()
            except Exception:
                nominal_brep = ""

            if kerf > 0 or (peg_holes and peg_kerf > 0):
                inner_kerf = peg_kerf if peg_holes else kerf
                face = apply_kerf_compensation(
                    face,
                    kerf,
                    inner_kerf_width=inner_kerf,
                )

            piece_letter = sp.piece_letter if len(prepared_sub_panels) > 1 else ""
            label_text = f"{panel.label}-L{layer_idx + 1}"
            if piece_letter:
                label_text += f"-{piece_letter}"

            output_shapes.append({
                "label": label_text,
                "face": face,
                "nominal_brep": nominal_brep,
                "panel_label": panel.label,
                "source_body_name": str(getattr(getattr(panel, "body", None), "Name", "") or ""),
                "layer_index": layer_idx,
                "piece_letter": piece_letter,
                "piece_number": 0,
                "offset_x": float(getattr(sp, "offset_x", 0.0)),
                "offset_y": float(getattr(sp, "offset_y", 0.0)),
                "piece_width": float(getattr(sp, "width", face.BoundBox.XLength)),
                "piece_height": float(getattr(sp, "height", face.BoundBox.YLength)),
            })

            if peg_holes:
                pegs = generate_peg_pieces(
                    peg_holes, peg_params,
                    panel.layer_count, material_thickness
                )
                if peg_kerf > 0:
                    for peg in pegs:
                        if peg.face:
                            peg.face = compensate_peg_piece(peg.face, peg_kerf)
                peg_pieces.extend(pegs)

    return {
        "panel_label": str(getattr(panel, "label", "") or ""),
        "stagger_warnings": list(plan.get("stagger_warnings", []) or []),
        "output_shapes": output_shapes,
        "peg_pieces": peg_pieces,
        "ambiguous_peg_assignments": int(ambiguous_peg_assignments),
        "tile_edge_rejections": int(tile_edge_rejections),
    }


def _compute_pegs_for_split_regions(panel, splits_by_layer, peg_params, tile_edge_margin=0.0):
    """Plan seam-safe peg positions from split micro-regions.

    The planner considers split lines across *all* staggered layers and only
    keeps hole candidates that:
    - clear every split seam by a geometric margin,
    - clear panel outer edges by ``edge_inset``,
    - clear every tile edge by ``tile_edge_margin`` when provided,
    - satisfy a global minimum center-to-center spacing.

    Returned positions are panel-absolute, so all layers share the same peg
    coordinates without holes straddling any layer seam.
    """
    from alignment_pegs import PegHole

    # Gather all unique split positions across all layers.
    # Any peg must clear these seam lines so it never straddles a seam,
    # regardless of layer staggering.
    all_x_positions = set()
    all_y_positions = set()
    for splits in splits_by_layer.values():
        for s in splits:
            if s.axis == "x":
                all_x_positions.add(round(float(s.position), 4))
            else:
                all_y_positions.add(round(float(s.position), 4))

    x_bounds = sorted(all_x_positions)
    y_bounds = sorted(all_y_positions)

    # Build micro-region boundaries.
    x_edges = [0.0] + x_bounds + [float(panel.width)]
    y_edges = [0.0] + y_bounds + [float(panel.height)]

    seam_buffer = max(0.25, float(getattr(peg_params, "clearance", 0.0)) + 0.25)
    edge_clearance = max(0.0, float(getattr(peg_params, "edge_inset", 0.0)))
    tile_margin = max(0.0, float(tile_edge_margin))
    seam_buffer = max(seam_buffer, tile_margin)
    edge_clearance = max(edge_clearance, tile_margin)
    min_spacing = _peg_hole_min_spacing(peg_params)
    min_region_w = max(
        1.0,
        float(getattr(peg_params, "peg_length", 0.0))
        + (2.0 * float(getattr(peg_params, "clearance", 0.0)))
        + 0.5,
    )
    min_region_h = max(
        1.0,
        float(getattr(peg_params, "peg_width", 0.0))
        + (2.0 * float(getattr(peg_params, "clearance", 0.0)))
        + 0.5,
    )

    # Region-local planning: at most one peg target per region.
    region_params = PegParams(
        peg_width=float(peg_params.peg_width),
        peg_length=float(peg_params.peg_length),
        clearance=float(peg_params.clearance),
        spacing=float(peg_params.spacing),
        edge_inset=float(peg_params.edge_inset),
        min_pegs=1,
        depth_offset=float(getattr(peg_params, "depth_offset", 0.25)),
    )

    candidates = []
    seen = set()

    for yi in range(len(y_edges) - 1):
        for xi in range(len(x_edges) - 1):
            region_x0 = x_edges[xi]
            region_x1 = x_edges[xi + 1]
            region_y0 = y_edges[yi]
            region_y1 = y_edges[yi + 1]
            region_w = region_x1 - region_x0
            region_h = region_y1 - region_y0

            if region_w < min_region_w or region_h < min_region_h:
                continue

            region_holes = compute_peg_positions(region_w, region_h, region_params)
            for rh in region_holes:
                abs_hole = PegHole(
                    center=FreeCAD.Vector(
                        float(rh.center.x) + region_x0,
                        float(rh.center.y) + region_y0,
                        0.0,
                    ),
                    width=float(rh.width),
                    length=float(rh.length),
                    angle=float(getattr(rh, "angle", 0.0) or 0.0),
                )
                if not _peg_hole_clear_of_panel_edges(
                    abs_hole,
                    float(panel.width),
                    float(panel.height),
                    edge_clearance,
                ):
                    continue
                if not _peg_hole_clear_of_split_seams(
                    abs_hole,
                    all_x_positions,
                    all_y_positions,
                    seam_buffer,
                ):
                    continue
                key = (
                    round(abs_hole.center.x, 2),
                    round(abs_hole.center.y, 2),
                    round(abs_hole.width, 2),
                    round(abs_hole.length, 2),
                )
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(abs_hole)

    # Fallback: if region planning yields nothing, try whole-panel placement.
    if not candidates:
        for rh in compute_peg_positions(float(panel.width), float(panel.height), peg_params):
            abs_hole = PegHole(
                center=FreeCAD.Vector(float(rh.center.x), float(rh.center.y), 0.0),
                width=float(rh.width),
                length=float(rh.length),
                angle=float(getattr(rh, "angle", 0.0) or 0.0),
            )
            if not _peg_hole_clear_of_panel_edges(
                abs_hole,
                float(panel.width),
                float(panel.height),
                edge_clearance,
            ):
                continue
            if not _peg_hole_clear_of_split_seams(
                abs_hole,
                all_x_positions,
                all_y_positions,
                seam_buffer,
            ):
                continue
            candidates.append(abs_hole)

    # Prefer holes farthest from seam lines; then enforce global spacing.
    candidates.sort(
        key=lambda h: (
            -_peg_hole_nearest_seam_distance(h, all_x_positions, all_y_positions),
            float(h.center.y),
            float(h.center.x),
        )
    )

    accepted = []
    for hole in candidates:
        if _peg_hole_too_close(hole, accepted, min_spacing):
            continue
        accepted.append(hole)

    # Ensure at least a baseline peg count when possible.
    target_count = max(1, int(getattr(peg_params, "min_pegs", 1)))
    if len(accepted) < target_count:
        fallback_sorted = sorted(
            [
                h for h in candidates
                if not _peg_hole_too_close(h, accepted, min_spacing * 0.85)
            ],
            key=lambda h: (
                -_peg_hole_nearest_seam_distance(h, all_x_positions, all_y_positions),
                float(h.center.y),
                float(h.center.x),
            ),
        )
        for hole in fallback_sorted:
            if hole in accepted:
                continue
            if _peg_hole_too_close(hole, accepted, min_spacing * 0.85):
                continue
            accepted.append(hole)
            if len(accepted) >= target_count:
                break

    return accepted


def _peg_hole_clear_of_panel_edges(peg_hole, panel_width, panel_height, edge_clearance):
    """Return True if a peg hole keeps the requested clearance from panel edges."""
    try:
        cx = float(peg_hole.center.x)
        cy = float(peg_hole.center.y)
        hw = float(peg_hole.width) * 0.5
        hl = float(peg_hole.length) * 0.5
        pw = float(panel_width)
        ph = float(panel_height)
        margin = max(0.0, float(edge_clearance))
    except Exception:
        return False

    if cx - hw < margin:
        return False
    if cy - hl < margin:
        return False
    if (pw - (cx + hw)) < margin:
        return False
    if (ph - (cy + hl)) < margin:
        return False
    return True


def _peg_hole_clear_of_split_seams(peg_hole, x_splits, y_splits, seam_buffer):
    """Return True if the peg hole does not intersect any split seam line."""
    try:
        cx = float(peg_hole.center.x)
        cy = float(peg_hole.center.y)
        hw = float(peg_hole.width) * 0.5
        hl = float(peg_hole.length) * 0.5
        gap = max(0.0, float(seam_buffer))
    except Exception:
        return False

    for x_pos in x_splits:
        if abs(cx - float(x_pos)) < (hw + gap):
            return False
    for y_pos in y_splits:
        if abs(cy - float(y_pos)) < (hl + gap):
            return False
    return True


def _peg_hole_nearest_seam_distance(peg_hole, x_splits, y_splits):
    """Return nearest clearance distance from a hole rectangle to any seam."""
    try:
        cx = float(peg_hole.center.x)
        cy = float(peg_hole.center.y)
        hw = float(peg_hole.width) * 0.5
        hl = float(peg_hole.length) * 0.5
    except Exception:
        return 0.0

    nearest = float("inf")
    for x_pos in x_splits:
        nearest = min(nearest, abs(cx - float(x_pos)) - hw)
    for y_pos in y_splits:
        nearest = min(nearest, abs(cy - float(y_pos)) - hl)
    if nearest == float("inf"):
        return 1e9
    return float(nearest)


def _peg_hole_min_spacing(peg_params):
    """Compute a conservative global peg-hole spacing guard."""
    try:
        spacing = max(0.0, float(getattr(peg_params, "spacing", 0.0)))
        peg_w = max(0.1, float(getattr(peg_params, "peg_width", 0.1)))
        peg_l = max(0.1, float(getattr(peg_params, "peg_length", 0.1)))
    except Exception:
        return 10.0

    hole_span = max(peg_w, peg_l)
    return max(
        6.0,
        min(25.0, spacing * 0.35) if spacing > 0 else 6.0,
        hole_span * 4.0,
    )


def _peg_hole_too_close(candidate_hole, accepted_holes, min_spacing):
    """Return True when candidate center is too close to any accepted center."""
    if not accepted_holes:
        return False
    try:
        cx = float(candidate_hole.center.x)
        cy = float(candidate_hole.center.y)
        min_dist_sq = float(min_spacing) * float(min_spacing)
    except Exception:
        return True

    for existing in accepted_holes:
        try:
            dx = cx - float(existing.center.x)
            dy = cy - float(existing.center.y)
        except Exception:
            continue
        if (dx * dx + dy * dy) < min_dist_sq:
            return True
    return False


def _assign_peg_holes_to_subpanels(subpanel_faces, panel_peg_holes, safe_boundary=0.0):
    """Assign peg holes to exactly one sub-panel, skipping ambiguous overlaps.

    A hole is assigned only when it fits exactly one sub-panel face after
    boundary-margin checks. If it fits multiple faces (overlap ambiguity), it
    is skipped to prevent duplicate holes on overlapping items.

    Returns:
        (holes_by_index, ambiguous_count)
    """
    from alignment_pegs import PegHole

    holes_by_index = {idx: [] for idx in range(len(subpanel_faces))}
    ambiguous_count = 0
    if not subpanel_faces or not panel_peg_holes:
        return holes_by_index, ambiguous_count

    margin = max(0.0, float(safe_boundary))

    for ph in panel_peg_holes:
        fit_indices = []
        for idx, face in enumerate(subpanel_faces):
            if face is None:
                continue
            try:
                bb = face.BoundBox
                cx = float(ph.center.x)
                cy = float(ph.center.y)
                if (
                    cx < bb.XMin - 0.1 or cx > bb.XMax + 0.1
                    or cy < bb.YMin - 0.1 or cy > bb.YMax + 0.1
                ):
                    continue
            except Exception:
                continue

            if _peg_hole_fits_face(face, ph, boundary_margin=margin):
                fit_indices.append(idx)

        if len(fit_indices) == 1:
            target = fit_indices[0]
            holes_by_index[target].append(
                PegHole(
                    center=FreeCAD.Vector(ph.center),
                    width=float(ph.width),
                    length=float(ph.length),
                    angle=float(getattr(ph, "angle", 0.0) or 0.0),
                )
            )
        elif len(fit_indices) > 1:
            ambiguous_count += 1

    return holes_by_index, ambiguous_count


def _peg_hole_rect_face(peg_hole):
    """Build a rectangular face for a PegHole in panel-local 2D space."""
    try:
        cx = float(peg_hole.center.x)
        cy = float(peg_hole.center.y)
        width = float(peg_hole.width)
        length = float(peg_hole.length)
        angle = float(getattr(peg_hole, "angle", 0.0) or 0.0)
    except Exception:
        return None

    if width <= 1e-9 or length <= 1e-9:
        return None

    hw = width * 0.5
    hl = length * 0.5
    points = [
        FreeCAD.Vector(cx - hw, cy - hl, 0),
        FreeCAD.Vector(cx + hw, cy - hl, 0),
        FreeCAD.Vector(cx + hw, cy + hl, 0),
        FreeCAD.Vector(cx - hw, cy + hl, 0),
    ]

    if abs(angle) > 1e-9:
        import math
        rad = math.radians(angle)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        rotated = []
        for p in points:
            dx = p.x - cx
            dy = p.y - cy
            rotated.append(
                FreeCAD.Vector(
                    cx + dx * cos_a - dy * sin_a,
                    cy + dx * sin_a + dy * cos_a,
                    0.0,
                )
            )
        points = rotated

    try:
        wire = Part.makePolygon(points + [points[0]])
        return Part.Face(wire)
    except Exception:
        return None


def _peg_hole_fits_face(face, peg_hole, coverage_ratio=0.995, boundary_margin=0.0):
    """Return True when hole lies inside face and clears boundaries by margin."""
    if face is None or peg_hole is None:
        return False

    hole_face = _peg_hole_rect_face(peg_hole)
    if hole_face is None:
        return False

    try:
        hole_area = float(hole_face.Area)
    except Exception:
        return False
    if hole_area <= 1e-9:
        return False

    try:
        overlap = face.common(hole_face)
    except Exception:
        return False

    try:
        overlap_faces = list(getattr(overlap, "Faces", []) or [])
        if overlap_faces:
            overlap_area = sum(float(f.Area) for f in overlap_faces)
        else:
            overlap_area = float(getattr(overlap, "Area", 0.0) or 0.0)
    except Exception:
        return False

    if overlap_area < hole_area * float(coverage_ratio):
        return False

    margin = max(0.0, float(boundary_margin))
    if margin <= 1e-9:
        return True

    boundary_shape = _shape_from_wires(getattr(face, "Wires", []) or [])
    if boundary_shape is None:
        return False

    return _shape_clear_of_shape(hole_face, boundary_shape, margin)


def _peg_hole_clear_of_tile_edges(peg_hole, tile_edge_shape, min_clearance):
    """Return True when peg hole clears a global tile-edge boundary shape."""
    margin = max(0.0, float(min_clearance))
    if margin <= 1e-9 or tile_edge_shape is None:
        return True

    hole_face = _peg_hole_rect_face(peg_hole)
    if hole_face is None:
        return False

    return _shape_clear_of_shape(hole_face, tile_edge_shape, margin)


def _vec_scaled(vec, factor):
    """Return a new vector scaled by factor without mutating the input."""
    return FreeCAD.Vector(vec.x * factor, vec.y * factor, vec.z * factor)


def _edge_inward_axes(face, edge_start, edge_end):
    """Return (edge_dir, inward_perp, edge_length) for a seam edge."""
    edge_vec = edge_end.sub(edge_start)
    edge_length = edge_vec.Length
    if edge_length <= 1e-9:
        return None

    edge_dir = FreeCAD.Vector(edge_vec)
    edge_dir.normalize()
    inward = FreeCAD.Vector(-edge_dir.y, edge_dir.x, 0)

    try:
        face_center = face.CenterOfMass
    except Exception:
        bb = face.BoundBox
        face_center = FreeCAD.Vector(
            (bb.XMin + bb.XMax) * 0.5,
            (bb.YMin + bb.YMax) * 0.5,
            0.0,
        )

    edge_mid = edge_start.add(_vec_scaled(edge_vec, 0.5))
    if inward.dot(face_center.sub(edge_mid)) < 0:
        inward = _vec_scaled(inward, -1.0)

    return edge_dir, inward, edge_length


def _validate_corner_joint_fit(panels, joint_graph, bricklay_result,
                               material_thickness=3.0, sample_step=5.0):
    """Detect corner joints where both sides overlap or gap at the same seam span."""
    if not panels or joint_graph is None or bricklay_result is None:
        return []

    panel_map = {p.label: p for p in panels if getattr(p, "label", None)}
    warnings = []
    step = max(1.0, float(sample_step))
    mt = max(0.001, float(material_thickness))

    for joint in getattr(joint_graph, "joints", []):
        if getattr(joint, "joint_type", None) != JointType.L_JOINT:
            continue

        label_a = str(getattr(getattr(joint, "body_a", None), "Label", "") or "")
        label_b = str(getattr(getattr(joint, "body_b", None), "Label", "") or "")
        panel_a = panel_map.get(label_a)
        panel_b = panel_map.get(label_b)
        if panel_a is None or panel_b is None:
            continue

        edge_info_a = _find_joint_edge_on_panel(panel_a, joint)
        edge_info_b = _find_joint_edge_on_panel(panel_b, joint)
        if edge_info_a is None or edge_info_b is None:
            continue

        edge_start_a, edge_end_a, _, _ = edge_info_a
        edge_start_b, edge_end_b, _, _ = edge_info_b
        layers_a = bricklay_result.get_layers(label_a)
        layers_b = bricklay_result.get_layers(label_b)
        layer_count = min(len(layers_a), len(layers_b))

        for layer_idx in range(layer_count):
            face_a = layers_a[layer_idx].face
            face_b = layers_b[layer_idx].face
            axes_a = _edge_inward_axes(face_a, edge_start_a, edge_end_a)
            axes_b = _edge_inward_axes(face_b, edge_start_b, edge_end_b)
            if axes_a is None or axes_b is None:
                continue

            edge_dir_a, inward_a, edge_len_a = axes_a
            edge_dir_b, inward_b, edge_len_b = axes_b
            seam_inset = mt * float(layer_idx)
            seam_start_a = edge_start_a.add(_vec_scaled(inward_a, seam_inset))
            seam_start_b = edge_start_b.add(_vec_scaled(inward_b, seam_inset))
            sample_len = min(edge_len_a, edge_len_b)
            if sample_len <= 3.0:
                continue

            sample_margin = min(2.0, sample_len * 0.10)
            probe_depth = max(0.6, min(1.5, mt * 0.5))
            overlap_count = 0
            gap_count = 0
            sample_count = 0
            t = sample_margin
            t_end = sample_len - sample_margin
            while t <= t_end + 1e-9:
                pt_a = seam_start_a.add(_vec_scaled(edge_dir_a, t)).add(_vec_scaled(inward_a, probe_depth))
                pt_b = seam_start_b.add(_vec_scaled(edge_dir_b, t)).add(_vec_scaled(inward_b, probe_depth))
                has_a = _point_inside_face(face_a, pt_a, tol=0.06)
                has_b = _point_inside_face(face_b, pt_b, tol=0.06)
                if has_a == has_b:
                    if has_a:
                        overlap_count += 1
                    else:
                        gap_count += 1
                sample_count += 1
                t += step

            if sample_count and (overlap_count > 0 or gap_count > 0):
                warnings.append(
                    f"Corner fit check {label_a}-{label_b} L{layer_idx + 1}: "
                    f"{overlap_count} overlap and {gap_count} gap sample(s)"
                )

    return warnings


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


def _overlay_base_label(label_text):
    """Return piece base label for overlay objects (labels/guides)."""
    if not label_text:
        return ""
    for suffix in ("_Label", "_Guide"):
        if label_text.endswith(suffix):
            return label_text[:-len(suffix)]
        idx = label_text.rfind(suffix)
        if idx >= 0:
            tail = label_text[idx + len(suffix):]
            if tail.isdigit():
                return label_text[:idx]
            if tail.startswith("_") and tail[1:].isdigit():
                return label_text[:idx]
    return label_text


def _build_preview_nominal_brep_map(output_shapes):
    """Build label -> nominal (pre-kerf) BREP mapping for preview assembly."""
    mapping = {}
    for rec in output_shapes:
        if not isinstance(rec, dict):
            continue
        label = str(rec.get("label", "") or "")
        brep = str(rec.get("nominal_brep", "") or "")
        if not label or not brep:
            continue
        mapping[label] = brep
    return mapping


def _generate_overlap_guide_wires(current_face, layer_outlines, layer_idx):
    """Generate engrave wires showing the overlapping smaller layer.

    Guides are only generated on pieces that have a smaller companion layer.
    This keeps the outline meaningful for glue placement and avoids drawing
    a guide that coincides with the cut perimeter.
    """
    if current_face is None or not layer_outlines or len(layer_outlines) < 2:
        return []
    if layer_idx < 0 or layer_idx >= len(layer_outlines):
        return []

    try:
        current_piece_area = float(current_face.Area)
        current_layer_area = float(layer_outlines[layer_idx].face.Area)
    except Exception:
        return []
    if current_piece_area <= 1e-6 or current_layer_area <= 1e-6:
        return []

    # Prefer the nearest layer that is meaningfully smaller.
    candidate = None
    candidate_dist = None
    for idx, lo in enumerate(layer_outlines):
        if idx == layer_idx:
            continue
        try:
            area = float(lo.face.Area)
        except Exception:
            continue
        # Compare full-layer areas to identify which companion layer is
        # actually smaller/larger, independent of this piece size.
        if area >= current_layer_area * 0.995:
            continue
        dist = abs(idx - layer_idx)
        if candidate is None or dist < candidate_dist:
            candidate = lo.face
            candidate_dist = dist

    if candidate is None:
        return []

    try:
        overlap = current_face.common(candidate)
    except Exception:
        return []

    faces = getattr(overlap, "Faces", [])
    if not faces:
        return []

    overlap_area = sum(f.Area for f in faces)
    if overlap_area <= 1e-6:
        return []

    # If overlap almost equals the current piece, the guide would mostly lie
    # on top of the cut perimeter and is not useful.
    if overlap_area >= current_piece_area * 0.995:
        return []

    wires = []
    for f in faces:
        for w in getattr(f, "Wires", []):
            if w and w.Edges:
                wires.append(w.copy())

    return wires


def _point_inside_face(face, point, tol=0.08):
    """Return True when a point lies on/inside a face (2D planar check)."""
    try:
        if face.isInside(point, tol, False):
            return True
        return face.distToShape(Part.Vertex(point))[0] <= tol
    except Exception:
        return True


def _wire_inside_face(face, wire, tol=0.08):
    """Return True if wire vertices and edge midpoints lie inside the face."""
    if not wire or not getattr(wire, "Edges", None):
        return False

    try:
        for v in getattr(wire, "Vertexes", []):
            if not _point_inside_face(face, v.Point, tol=tol):
                return False

        for edge in wire.Edges:
            params = getattr(edge, "ParameterRange", None)
            if params:
                t_mid = (params[0] + params[1]) * 0.5
                pt_mid = edge.valueAt(t_mid)
            else:
                sv = edge.Vertexes[0].Point
                ev = edge.Vertexes[-1].Point
                pt_mid = FreeCAD.Vector(
                    (sv.x + ev.x) * 0.5,
                    (sv.y + ev.y) * 0.5,
                    (sv.z + ev.z) * 0.5,
                )
            if not _point_inside_face(face, pt_mid, tol=tol):
                return False
    except Exception:
        return False

    return True


def _wires_inside_face(face, wires, tol=0.08):
    """Return True if all non-empty wires lie inside the face."""
    valid = [w for w in wires if w and getattr(w, "Edges", None)]
    if not valid:
        return False
    return all(_wire_inside_face(face, w, tol=tol) for w in valid)


def _shape_from_wires(wires):
    """Build a compound shape from a wire list, or None."""
    clean = [w for w in wires if w and getattr(w, "Edges", None)]
    if not clean:
        return None
    try:
        return Part.Compound(clean)
    except Exception:
        return None


def _shape_clear_of_shape(shape, obstacle_shape, min_clearance):
    """Return True when shape keeps a minimum distance from obstacle."""
    if obstacle_shape is None:
        return True
    if shape is None:
        return False
    try:
        distance = shape.distToShape(obstacle_shape)[0]
        return float(distance) >= float(min_clearance)
    except Exception:
        return False


def _face_number_signature(face):
    """Build a compact signature used to reuse prior placement hints."""
    if face is None:
        return None
    try:
        bb = face.BoundBox
        wire_count = len(getattr(face, "Wires", []) or [])
        edge_count = 0
        for w in getattr(face, "Wires", []) or []:
            edge_count += len(getattr(w, "Edges", []) or [])
        outer_len = float(getattr(getattr(face, "OuterWire", None), "Length", 0.0))
        return (
            round(float(bb.XLength), 3),
            round(float(bb.YLength), 3),
            round(float(face.Area), 3),
            int(wire_count),
            int(edge_count),
            round(outer_len, 3),
        )
    except Exception:
        return None


def _piece_number_candidate_positions(face, margin=2.0, max_candidates=None):
    """Generate prioritized candidate positions for piece index text."""
    bb = face.BoundBox
    center = FreeCAD.Vector(
        (bb.XMin + bb.XMax) * 0.5,
        (bb.YMin + bb.YMax) * 0.5,
        0,
    )
    if bb.XLength <= 1e-6 or bb.YLength <= 1e-6:
        return [center]

    search_dx = max(0.0, min(16.0, bb.XLength * 0.50))
    search_dy = max(0.0, min(16.0, bb.YLength * 0.50))
    steps = 5
    candidates = []
    seen = set()

    def _push(pt):
        key = (round(pt.x, 3), round(pt.y, 3))
        if key in seen:
            return
        seen.add(key)
        if _point_inside_face(face, pt):
            candidates.append(pt)

    # Phase 1: strongly prefer top-left style placement.
    for row in range(steps):
        y = bb.YMax - margin - (search_dy * row / max(1, steps - 1))
        for col in range(steps):
            x = bb.XMin + margin + (search_dx * col / max(1, steps - 1))
            _push(FreeCAD.Vector(x, y, 0))

    # Phase 2: wider full-face search for difficult narrow/irregular pieces.
    gx = 7
    gy = 7
    span_x = max(0.0, bb.XLength - 2 * margin)
    span_y = max(0.0, bb.YLength - 2 * margin)
    for row in range(gy):
        y = bb.YMax - margin - (span_y * row / max(1, gy - 1))
        for col in range(gx):
            # serpentine scan keeps near-neighbor candidates grouped
            cc = col if row % 2 == 0 else (gx - 1 - col)
            x = bb.XMin + margin + (span_x * cc / max(1, gx - 1))
            _push(FreeCAD.Vector(x, y, 0))

    if _point_inside_face(face, center):
        _push(center)

    if max_candidates is not None:
        try:
            cap = max(1, int(max_candidates))
        except Exception:
            cap = None
        if cap and len(candidates) > cap:
            # Keep front-of-list priority and preserve center as last fallback.
            if _point_inside_face(face, center):
                trimmed = candidates[: max(0, cap - 1)]
                if center not in trimmed:
                    trimmed.append(center)
                return trimmed[:cap]
            return candidates[:cap]

    return candidates


def _mirror_wires_about_vertical_axis(wires, axis_x):
    """Mirror wires across the vertical axis x=axis_x."""
    clean = [w for w in wires if w and getattr(w, "Edges", None)]
    if not clean:
        return []

    out = []
    plane_point = FreeCAD.Vector(float(axis_x), 0.0, 0.0)
    plane_normal = FreeCAD.Vector(1.0, 0.0, 0.0)
    for wire in clean:
        try:
            mirrored = wire.mirror(plane_point, plane_normal)
            if mirrored and getattr(mirrored, "Edges", None):
                out.append(mirrored)
        except Exception:
            continue
    return out


def _cached_number_font_wires(text, font_height, font_name="", mirror_x=False):
    """Return cached normalized numeric wires (centered near origin)."""
    txt = "".join(ch for ch in str(text) if ch.isdigit())
    if not txt:
        return []

    try:
        key = (
            txt,
            round(float(font_height), 3),
            str(font_name or ""),
            bool(mirror_x),
        )
    except Exception:
        key = (txt, float(font_height), str(font_name or ""), bool(mirror_x))

    if key in _NUMBER_FONT_WIRE_CACHE:
        return [w.copy() for w in _NUMBER_FONT_WIRE_CACHE[key]]

    try:
        base_wires = create_label_wires(
            txt,
            FreeCAD.Vector(0, 0, 0),
            max(0.70, float(font_height)),
            font_name or "",
        )
    except Exception:
        base_wires = []

    clean = [w for w in base_wires if w and getattr(w, "Edges", None)]
    if not clean:
        return []

    if mirror_x:
        mirrored = _mirror_wires_about_vertical_axis(clean, 0.0)
        if mirrored:
            clean = mirrored

    # Orientation disambiguator under the whole number.
    try:
        comp = Part.Compound(clean)
        bb = comp.BoundBox
        ul_pad = max(0.08, bb.XLength * 0.04)
        ul_drop = max(0.08, float(font_height) * 0.16)
        x0 = bb.XMin + ul_pad
        x1 = bb.XMax - ul_pad
        y = bb.YMin - ul_drop
        if x1 > x0 + 0.2:
            ul = Part.makeLine(
                FreeCAD.Vector(x0, y, 0),
                FreeCAD.Vector(x1, y, 0),
            )
            clean.append(Part.Wire([ul]))
    except Exception:
        pass

    normalized = [w.copy() for w in clean if w and getattr(w, "Edges", None)]
    if normalized:
        _cache_set_limited(
            _NUMBER_FONT_WIRE_CACHE,
            key,
            [w.copy() for w in normalized],
            _NUMBER_FONT_WIRE_CACHE_MAX,
        )
    return [w.copy() for w in normalized]


def _create_number_font_wires(text, position, font_height, font_name="", mirror_x=False):
    """Create numeric wires from cached glyphs, translated to position."""
    base = _cached_number_font_wires(
        text,
        font_height,
        font_name=font_name,
        mirror_x=mirror_x,
    )
    if not base:
        return []

    out = []
    offset = FreeCAD.Vector(float(position.x), float(position.y), 0.0)
    for wire in base:
        try:
            w = wire.copy()
            w.translate(offset)
            out.append(w)
        except Exception:
            continue
    return out


def _rotate_wires_about_point(wires, center, angle_deg):
    """Rotate wires about a point in XY plane."""
    if not wires:
        return []
    out = []
    axis = FreeCAD.Vector(0, 0, 1)
    for w in wires:
        try:
            wc = w.copy()
            wc.rotate(center, axis, float(angle_deg))
            out.append(wc)
        except Exception:
            continue
    return out


def _generate_piece_index_wires(piece_number, face, label_params, avoid_wires=None,
                                mirror_x=True, placement_mode="fast"):
    """Generate small numeric marker wires for overlap-guide assembly mode."""
    if face is None or piece_number <= 0:
        return []

    mode = str(placement_mode or "").strip().lower()
    if mode not in {"fast", "balanced", "precise"}:
        mode = "fast"
    profile = _number_placement_profile(mode)

    text = str(int(piece_number))
    base_font_height = max(
        1.2,
        min(5.2, float(getattr(label_params, "font_height", 5.0)) * 0.72),
    )
    margin = max(1.5, min(4.0, float(getattr(label_params, "margin", 3.0))))
    font_name = str(getattr(label_params, "font_name", "") or "")
    candidates = _piece_number_candidate_positions(
        face,
        margin=margin,
        max_candidates=profile.get("max_candidates"),
    )
    if not candidates:
        return []

    boundary_shape = (
        _shape_from_wires(getattr(face, "Wires", []))
        if profile.get("check_boundary_clearance", True)
        else None
    )
    avoid_shape = _shape_from_wires(avoid_wires or [])

    scales = tuple(profile.get("scales", ()) or (1.00, 0.84, 0.70, 0.56, 0.44))
    attempts = []
    tried = set()

    placement_key = None
    face_sig = _face_number_signature(face)
    if face_sig is not None:
        placement_key = (
            face_sig,
            mode,
            round(float(base_font_height), 3),
            round(float(margin), 3),
            str(font_name or ""),
            bool(mirror_x),
            bool(avoid_shape is not None),
        )
        hint = _NUMBER_PLACEMENT_HINT_CACHE.get(placement_key)
        if hint:
            try:
                h_scale, h_pos = int(hint[0]), int(hint[1])
                if 0 <= h_scale < len(scales) and 0 <= h_pos < len(candidates):
                    attempts.append((h_scale, h_pos))
                    tried.add((h_scale, h_pos))
            except Exception:
                pass

    for scale_idx in range(len(scales)):
        for pos_idx in range(len(candidates)):
            key = (scale_idx, pos_idx)
            if key in tried:
                continue
            attempts.append(key)
            tried.add(key)

    for scale_idx, pos_idx in attempts:
        scale = scales[scale_idx]
        font_height = max(0.70, base_font_height * scale)
        boundary_clearance = max(0.12, font_height * 0.08)
        guide_clearance = max(0.10, font_height * 0.06)
        position = candidates[pos_idx]
        base_wires = _create_number_font_wires(
            text,
            position,
            font_height,
            font_name=font_name,
            mirror_x=mirror_x,
        )
        if not base_wires:
            continue

        clean = base_wires
        shape = _shape_from_wires(clean)
        if shape is None:
            continue
        if not _wires_inside_face(face, clean, tol=0.10):
            continue
        if (
            profile.get("check_boundary_clearance", True)
            and not _shape_clear_of_shape(shape, boundary_shape, boundary_clearance)
        ):
            continue
        if not _shape_clear_of_shape(shape, avoid_shape, guide_clearance):
            continue

        if placement_key is not None:
            _cache_set_limited(
                _NUMBER_PLACEMENT_HINT_CACHE,
                placement_key,
                (scale_idx, pos_idx),
                _NUMBER_PLACEMENT_HINT_CACHE_MAX,
            )
        return [w.copy() for w in clean]

    # Last-pass rescue: centered tiny text with relaxed boundary padding.
    if profile.get("rescue", False) and candidates:
        center = candidates[-1]
        rescue_wires = _create_number_font_wires(
            text,
            center,
            font_height=max(0.60, base_font_height * 0.24),
            font_name=font_name,
            mirror_x=mirror_x,
        )
        rescue_shape = _shape_from_wires(rescue_wires)
        if (
            rescue_wires
            and rescue_shape is not None
            and _wires_inside_face(face, rescue_wires, tol=0.08)
            and _shape_clear_of_shape(rescue_shape, boundary_shape, 0.05)
            and _shape_clear_of_shape(rescue_shape, avoid_shape, 0.04)
        ):
            return [w.copy() for w in rescue_wires]

    # If no safe placement fits this shape, skip numbering instead of
    # emitting geometry outside cut paths.
    return []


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
            "x_nom_start": {},
            "y_nom_start": {},
        }

    x_vals = sorted({round(float(rec.get("offset_x", 0.0)), 4) for rec in pieces})
    y_vals = sorted({round(float(rec.get("offset_y", 0.0)), 4) for rec in pieces})
    x_rank = {x: idx for idx, x in enumerate(x_vals)}
    y_rank = {y: idx for idx, y in enumerate(y_vals)}

    x_min = min(float(rec.get("offset_x", 0.0)) for rec in pieces)
    y_min = min(float(rec.get("offset_y", 0.0)) for rec in pieces)

    col_stats = {}
    row_stats = {}
    for rec in pieces:
        key_x = round(float(rec.get("offset_x", 0.0)), 4)
        key_y = round(float(rec.get("offset_y", 0.0)), 4)
        pw = float(rec.get("piece_width", 0.0))
        ph = float(rec.get("piece_height", 0.0))
        lx = max(0.0, float(rec.get("_left_extra", 0.0)))
        rx = max(0.0, float(rec.get("_right_extra", 0.0)))
        by = max(0.0, float(rec.get("_bottom_extra", 0.0)))
        ty = max(0.0, float(rec.get("_top_extra", 0.0)))

        c = col_stats.setdefault(key_x, {"nom_width": 0.0, "left": 0.0, "right": 0.0})
        c["nom_width"] = max(c["nom_width"], pw)
        c["left"] = max(c["left"], lx)
        c["right"] = max(c["right"], rx)

        r = row_stats.setdefault(key_y, {"nom_height": 0.0, "bottom": 0.0, "top": 0.0})
        r["nom_height"] = max(r["nom_height"], ph)
        r["bottom"] = max(r["bottom"], by)
        r["top"] = max(r["top"], ty)

    # Build nominal starts by offsets, then push neighbors apart so actual
    # cut geometry (including finger-joint protrusions) preserves seam_gap.
    x_nom_start = {}
    prev_key = None
    for idx, key in enumerate(x_vals):
        start = (key - x_min) + idx * seam_gap
        if prev_key is not None:
            prev = col_stats[prev_key]
            cur = col_stats[key]
            prev_actual_max = x_nom_start[prev_key] + prev["nom_width"] + prev["right"]
            cur_actual_min = start - cur["left"]
            min_allowed = prev_actual_max + seam_gap
            if cur_actual_min < min_allowed:
                start += (min_allowed - cur_actual_min)
        x_nom_start[key] = start
        prev_key = key

    y_nom_start = {}
    prev_key = None
    for idx, key in enumerate(y_vals):
        start = (key - y_min) + idx * seam_gap
        if prev_key is not None:
            prev = row_stats[prev_key]
            cur = row_stats[key]
            prev_actual_max = y_nom_start[prev_key] + prev["nom_height"] + prev["top"]
            cur_actual_min = start - cur["bottom"]
            min_allowed = prev_actual_max + seam_gap
            if cur_actual_min < min_allowed:
                start += (min_allowed - cur_actual_min)
        y_nom_start[key] = start
        prev_key = key

    # Normalise starts so layout block begins at (0,0) in actual extents.
    x_actual_min = min((x_nom_start[k] - col_stats[k]["left"]) for k in x_vals) if x_vals else 0.0
    if abs(x_actual_min) > 1e-9:
        for k in x_nom_start:
            x_nom_start[k] -= x_actual_min

    y_actual_min = min((y_nom_start[k] - row_stats[k]["bottom"]) for k in y_vals) if y_vals else 0.0
    if abs(y_actual_min) > 1e-9:
        for k in y_nom_start:
            y_nom_start[k] -= y_actual_min

    x_actual_min = min((x_nom_start[k] - col_stats[k]["left"]) for k in x_vals) if x_vals else 0.0
    x_actual_max = max((x_nom_start[k] + col_stats[k]["nom_width"] + col_stats[k]["right"]) for k in x_vals) if x_vals else 0.0
    y_actual_min = min((y_nom_start[k] - row_stats[k]["bottom"]) for k in y_vals) if y_vals else 0.0
    y_actual_max = max((y_nom_start[k] + row_stats[k]["nom_height"] + row_stats[k]["top"]) for k in y_vals) if y_vals else 0.0

    width = max(0.0, x_actual_max - x_actual_min)
    height = max(0.0, y_actual_max - y_actual_min)

    return {
        "x_min": x_min,
        "x_max": x_min + width,
        "y_min": y_min,
        "y_max": y_min + height,
        "width": width,
        "height": height,
        "x_rank": x_rank,
        "y_rank": y_rank,
        "x_nom_start": x_nom_start,
        "y_nom_start": y_nom_start,
    }


def _piece_target_position(piece_record, panel_bounds, panel_origin_x, panel_top_y,
                           seam_gap):
    """Return target (x_min, y_max) for a piece in panel-local assembly layout."""
    off_x = float(piece_record.get("offset_x", 0.0))
    off_y = float(piece_record.get("offset_y", 0.0))
    key_x = round(off_x, 4)
    key_y = round(off_y, 4)
    left_extra = max(0.0, float(piece_record.get("_left_extra", 0.0)))
    top_extra = max(0.0, float(piece_record.get("_top_extra", 0.0)))

    if key_x in panel_bounds.get("x_nom_start", {}):
        local_nominal_x = panel_bounds["x_nom_start"][key_x] + (off_x - key_x)
    else:
        col = panel_bounds["x_rank"].get(key_x, 0)
        local_nominal_x = (off_x - panel_bounds["x_min"]) + col * seam_gap

    if key_y in panel_bounds.get("y_nom_start", {}):
        local_nominal_y = panel_bounds["y_nom_start"][key_y] + (off_y - key_y)
    else:
        row = panel_bounds["y_rank"].get(key_y, 0)
        local_nominal_y = (off_y - panel_bounds["y_min"]) + row * seam_gap

    # Align by actual geometry extents so protruding split fingers preserve
    # spacing and don't create touching/conjoined imports downstream.
    target_x_min = panel_origin_x + local_nominal_x - left_extra
    target_y_max = panel_top_y - local_nominal_y + top_extra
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
                           generate_all_pegs=True, piece_gap=2.0,
                           nesting_aggressiveness=1.0):
    """
    Create output document objects as children of the LaserLap feature.

    Lays out pieces in per-layer nested plate previews so users can inspect and
    approve nesting before export. NestingAggressiveness controls panel mixing
    while packing (0 = keep panels separate, 1 = aggressively mix).

    If generate_all_pegs is True, each peg is output as its own shape.
    Otherwise, pegs are grouped by size and one instance is labeled with the count.
    """
    doc = parent_obj.Document
    PANEL_SEAM_GAP = max(0.0, float(piece_gap))  # split-tile separation (mm)
    SPACING = max(12.0, PANEL_SEAM_GAP * 2.0)  # gap between preview plates
    LAYER_SPACING = max(30.0, PANEL_SEAM_GAP * 5.0)  # vertical gap per layer

    # Remove old output objects (simple approach: delete children with our prefix)
    old_objects = [o for o in doc.Objects
                   if hasattr(o, "Label") and o.Label.startswith("LL_")]
    for old in old_objects:
        try:
            doc.removeObject(old.Name)
        except Exception:
            continue

    layout_group = None
    try:
        layout_group = doc.addObject("App::DocumentObjectGroup", "LL_OutputLayout")
        layout_group.Label = "LL_OutputLayout"
    except Exception:
        layout_group = None

    def _attach_to_layout_group(obj):
        if layout_group is None or obj is None:
            return
        try:
            layout_group.addObject(obj)
        except Exception:
            return

    # Build a map from cut-piece label -> list of engrave overlays
    # (text labels and/or overlap guides).
    overlay_map = {}
    for overlay_text, wires in label_wires:
        base = _overlay_base_label(overlay_text)
        overlay_map.setdefault(base, []).append((overlay_text, wires))

    # Normalise shape records to a single dict format.
    norm_shapes = []
    for item in output_shapes:
        if isinstance(item, dict):
            record = dict(item)
            if "label" not in record or "face" not in record:
                continue
            if "nominal_brep" not in record or not record.get("nominal_brep"):
                nominal_face = record.get("nominal_face")
                if nominal_face is not None:
                    try:
                        record["nominal_brep"] = nominal_face.exportBrepToString()
                    except Exception:
                        record["nominal_brep"] = ""
                else:
                    record["nominal_brep"] = ""
            record.setdefault("panel_label", record["label"].split("-L")[0])
            record.setdefault("source_body_name", "")
            record.setdefault("layer_index", _extract_layer_index(record["label"]) - 1)
            record.setdefault("piece_letter", "")
            record.setdefault("offset_x", 0.0)
            record.setdefault("offset_y", 0.0)
            record.setdefault("piece_width", record["face"].BoundBox.XLength)
            record.setdefault("piece_height", record["face"].BoundBox.YLength)
            record.setdefault("piece_number", 0)
            _bb = record["face"].BoundBox
            _ox = float(record.get("offset_x", 0.0))
            _oy = float(record.get("offset_y", 0.0))
            _pw = float(record.get("piece_width", _bb.XLength))
            _ph = float(record.get("piece_height", _bb.YLength))
            record["_left_extra"] = max(0.0, _ox - _bb.XMin)
            record["_right_extra"] = max(0.0, _bb.XMax - (_ox + _pw))
            record["_bottom_extra"] = max(0.0, _oy - _bb.YMin)
            record["_top_extra"] = max(0.0, _bb.YMax - (_oy + _ph))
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
                "nominal_brep": "",
                "panel_label": panel_label,
                "source_body_name": "",
                "layer_index": layer_index,
                "piece_letter": "",
                "offset_x": 0.0,
                "offset_y": 0.0,
                "piece_width": face.BoundBox.XLength,
                "piece_height": face.BoundBox.YLength,
                "piece_number": 0,
                "_left_extra": 0.0,
                "_right_extra": 0.0,
                "_bottom_extra": 0.0,
                "_top_extra": 0.0,
            })

    # Arrange by nested plate layout so in-document preview mirrors export nesting.
    MAX_ROW_WIDTH = 1200.0  # mm before wrapping to next row
    plate_w = max(50.0, float(getattr(parent_obj, "EnvelopeWidth", 300.0)))
    plate_h = max(50.0, float(getattr(parent_obj, "EnvelopeHeight", 300.0)))
    plate_margin = max(0.0, float(getattr(parent_obj, "EnvelopeMargin", 5.0)))
    usable_w = max(1.0, plate_w - (2.0 * plate_margin))
    usable_h = max(1.0, plate_h - (2.0 * plate_margin))
    nesting_scale = max(0.0, min(1.0, float(nesting_aggressiveness)))

    try:
        from laserlap_export import _pack_into_plates as _pack_layer_plates
    except Exception as e:
        _pack_layer_plates = None
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Nested preview packer unavailable ({e}); falling back to one-piece plates.\n"
        )

    cursor_x = 0.0
    cursor_y = 0.0
    row_height = 0.0
    placed_label_bases = set()
    nested_peg_records = []
    if generate_all_pegs:
        for idx, peg in enumerate(peg_pieces):
            face = getattr(peg, "face", None)
            if face is None:
                continue
            nested_peg_records.append({
                "label": f"{peg.label}_{idx + 1}",
                "face": face,
                "is_peg": True,
            })
    else:
        peg_groups = {}
        for peg in peg_pieces:
            if peg.label not in peg_groups:
                peg_groups[peg.label] = {"count": 0, "face": peg.face}
            peg_groups[peg.label]["count"] += 1
        for peg_label, info in peg_groups.items():
            face = info.get("face")
            if face is None:
                continue
            nested_peg_records.append({
                "label": f"{peg_label}_x{info['count']}",
                "face": face,
                "is_peg": True,
            })

    layers = sorted({max(0, int(rec["layer_index"])) for rec in norm_shapes})
    first_layer_idx = layers[0] if layers else 0
    if not layers and nested_peg_records:
        layers = [first_layer_idx]
    for layer_idx in layers:
        layer_shapes = [rec for rec in norm_shapes if max(0, int(rec["layer_index"])) == layer_idx]

        pack_records = []
        for rec in layer_shapes:
            face = rec.get("face")
            if face is None:
                continue
            bb = face.BoundBox
            w = float(bb.XLength)
            h = float(bb.YLength)
            if w <= 0.0 or h <= 0.0:
                continue
            pack_records.append({
                "width": w,
                "height": h,
                "panel": str(rec.get("panel_label", "") or ""),
                "rec": rec,
            })

        if nested_peg_records and layer_idx == first_layer_idx:
            for rec in nested_peg_records:
                face = rec.get("face")
                if face is None:
                    continue
                bb = face.BoundBox
                w = float(bb.XLength)
                h = float(bb.YLength)
                if w <= 0.0 or h <= 0.0:
                    continue
                pack_records.append({
                    "width": w,
                    "height": h,
                    "panel": "__Pegs__",
                    "rec": rec,
                })

        if not pack_records:
            continue

        if _pack_layer_plates is not None:
            layer_plates = _pack_layer_plates(
                pack_records,
                usable_w,
                usable_h,
                PANEL_SEAM_GAP,
                nesting_aggressiveness=nesting_scale,
            )
        else:
            layer_plates = [
                {
                    "placements": [{"record": rec, "x": 0.0, "y": 0.0}],
                    "cursor_x": 0.0,
                    "cursor_y": 0.0,
                    "row_height": 0.0,
                }
                for rec in pack_records
            ]

        if not layer_plates:
            continue

        for plate in layer_plates:
            if cursor_x > 0 and cursor_x + plate_w > MAX_ROW_WIDTH:
                cursor_x = 0.0
                cursor_y -= row_height + SPACING
                row_height = 0.0

            plate_top_y = cursor_y
            for placement in list(plate.get("placements", []) or []):
                packed_rec = placement.get("record", {})
                rec = packed_rec.get("rec", packed_rec)
                if not isinstance(rec, dict):
                    continue

                label_text = str(rec.get("label", "") or "")
                face = rec.get("face")
                if not label_text or face is None:
                    continue
                bb = face.BoundBox

                packed_x = float(placement.get("x", 0.0) or 0.0)
                packed_y = float(placement.get("y", 0.0) or 0.0)
                packed_h = float(packed_rec.get("height", bb.YLength) or bb.YLength)

                target_left = cursor_x + plate_margin + packed_x
                target_bottom = plate_top_y - plate_margin - packed_y - packed_h
                dx = target_left - bb.XMin
                dy = target_bottom - bb.YMin

                if bool(rec.get("is_peg", False)):
                    try:
                        moved_face = face.copy()
                        moved_face.translate(FreeCAD.Vector(dx, dy, 0))
                        peg_obj = doc.addObject("Part::Feature", f"LL_{label_text}")
                        peg_obj.Label = f"LL_{label_text}"
                        peg_obj.Shape = moved_face
                        _attach_to_layout_group(peg_obj)
                    except Exception as e:
                        FreeCAD.Console.PrintWarning(
                            f"LaserLap: Failed to create peg '{label_text}': {e}\n"
                        )
                    continue

                try:
                    moved_face = face.copy()
                    moved_face.translate(FreeCAD.Vector(dx, dy, 0))
                    piece_obj = doc.addObject("Part::Feature", f"LL_{label_text}")
                    piece_obj.Label = f"LL_{label_text}"
                    piece_obj.Shape = moved_face
                    piece_obj.addProperty(
                        "App::PropertyInteger", "PieceNumber", "LaserLap",
                        "Piece index used by SVG placement-map export"
                    ).PieceNumber = int(rec.get("piece_number", 0))
                    piece_obj.addProperty(
                        "App::PropertyString", "SourcePanelLabel", "LaserLap",
                        "Source panel label before output layout"
                    ).SourcePanelLabel = str(rec.get("panel_label", ""))
                    piece_obj.addProperty(
                        "App::PropertyString", "SourceBodyName", "LaserLap",
                        "Source body object name before output layout"
                    ).SourceBodyName = str(rec.get("source_body_name", "") or "")
                    piece_obj.addProperty(
                        "App::PropertyInteger", "SourceLayerIndex", "LaserLap",
                        "0-based source layer index before output layout"
                    ).SourceLayerIndex = int(rec.get("layer_index", 0))
                    piece_obj.addProperty(
                        "App::PropertyString", "SourcePieceLetter", "LaserLap",
                        "Source piece letter before output layout"
                    ).SourcePieceLetter = str(rec.get("piece_letter", ""))
                    piece_obj.addProperty(
                        "App::PropertyFloat", "SourceOffsetX", "LaserLap",
                        "Source split-region X offset before output layout (mm)"
                    ).SourceOffsetX = float(rec.get("offset_x", 0.0))
                    piece_obj.addProperty(
                        "App::PropertyFloat", "SourceOffsetY", "LaserLap",
                        "Source split-region Y offset before output layout (mm)"
                    ).SourceOffsetY = float(rec.get("offset_y", 0.0))
                    piece_obj.addProperty(
                        "App::PropertyFloat", "SourcePieceWidth", "LaserLap",
                        "Source split-region width before output layout (mm)"
                    ).SourcePieceWidth = float(rec.get("piece_width", 0.0))
                    piece_obj.addProperty(
                        "App::PropertyFloat", "SourcePieceHeight", "LaserLap",
                        "Source split-region height before output layout (mm)"
                    ).SourcePieceHeight = float(rec.get("piece_height", 0.0))
                    piece_obj.addProperty(
                        "App::PropertyString", "SourcePieceLabel", "LaserLap",
                        "Source piece label before output layout"
                    ).SourcePieceLabel = str(label_text)
                    piece_obj.addProperty(
                        "App::PropertyString", "SourceFeatureName", "LaserLap",
                        "Owning LaserLap feature object name"
                    ).SourceFeatureName = str(getattr(parent_obj, "Name", "") or "")
                    piece_obj.addProperty(
                        "App::PropertyFloat", "SourceLayoutDX", "LaserLap",
                        "Applied output-layout X translation from source piece (mm)"
                    ).SourceLayoutDX = float(dx)
                    piece_obj.addProperty(
                        "App::PropertyFloat", "SourceLayoutDY", "LaserLap",
                        "Applied output-layout Y translation from source piece (mm)"
                    ).SourceLayoutDY = float(dy)
                    _attach_to_layout_group(piece_obj)
                except Exception as e:
                    FreeCAD.Console.PrintWarning(
                        f"LaserLap: Failed to create output for '{label_text}': {e}\n"
                    )

                if label_text in overlay_map:
                    for idx, (ov_name, ov_wires) in enumerate(overlay_map[label_text]):
                        try:
                            if ov_wires:
                                compound = Part.Compound(ov_wires)
                                moved_overlay = compound.copy()
                                moved_overlay.translate(FreeCAD.Vector(dx, dy, 0))
                                obj_name = f"LL_{ov_name}" if idx == 0 else f"LL_{ov_name}_{idx + 1}"
                                overlay_obj = doc.addObject("Part::Feature", obj_name)
                                overlay_obj.Label = obj_name
                                overlay_obj.Shape = moved_overlay
                                overlay_obj.addProperty(
                                    "App::PropertyString", "SourcePieceLabel", "LaserLap",
                                    "Owning cut-piece label for this overlay"
                                ).SourcePieceLabel = str(label_text)
                                overlay_obj.addProperty(
                                    "App::PropertyString", "SourcePanelLabel", "LaserLap",
                                    "Owning source panel label for this overlay"
                                ).SourcePanelLabel = str(rec.get("panel_label", ""))
                                overlay_obj.addProperty(
                                    "App::PropertyInteger", "SourceLayerIndex", "LaserLap",
                                    "Owning source layer index for this overlay"
                                ).SourceLayerIndex = int(rec.get("layer_index", 0))
                                overlay_obj.addProperty(
                                    "App::PropertyString", "SourceFeatureName", "LaserLap",
                                    "Owning LaserLap feature object name"
                                ).SourceFeatureName = str(getattr(parent_obj, "Name", "") or "")
                                _attach_to_layout_group(overlay_obj)
                                placed_label_bases.add(label_text)
                        except Exception as e:
                            FreeCAD.Console.PrintWarning(
                                f"LaserLap: Failed to create overlay '{ov_name}': {e}\n"
                            )

            cursor_x += plate_w + SPACING
            row_height = max(row_height, plate_h)

        # End of one layer block
        cursor_x = 0.0
        cursor_y -= row_height + LAYER_SPACING
        row_height = 0.0

    # Place any unmatched labels (shouldn't happen, but be safe)
    for label_text, wires in label_wires:
        base = _overlay_base_label(label_text)
        if base in placed_label_bases:
            continue
        try:
            if wires:
                compound = Part.Compound(wires)
                label_obj = doc.addObject("Part::Feature", f"LL_{label_text}")
                label_obj.Label = f"LL_{label_text}"
                label_obj.Shape = compound
                label_obj.addProperty(
                    "App::PropertyString", "SourcePieceLabel", "LaserLap",
                    "Owning cut-piece label for this overlay"
                ).SourcePieceLabel = str(base)
                label_obj.addProperty(
                    "App::PropertyString", "SourceFeatureName", "LaserLap",
                    "Owning LaserLap feature object name"
                ).SourceFeatureName = str(getattr(parent_obj, "Name", "") or "")
                _attach_to_layout_group(label_obj)
        except Exception as e:
            FreeCAD.Console.PrintWarning(
                f"LaserLap: Failed to create label '{label_text}': {e}\n"
            )
