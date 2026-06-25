# SPDX-License-Identifier: LGPL-2.1-or-later
"""
laserlap_commands.py — FreeCAD GUI commands for the LaserLap workbench.

Registers all toolbar/menu commands:
  - LaserLap_Create: Select bodies → create LaserLap feature
  - LaserLap_EditSplits: Interactive split-line editor
  - LaserLap_Preview: 3D exploded preview
  - LaserLap_ExportDXF: Export to DXF
  - LaserLap_ExportSVG: Export to SVG
"""

import os
import json
import re
from xml.sax.saxutils import escape

import FreeCAD
import FreeCADGui
import Part


ICON_DIR = os.path.join(os.path.dirname(__file__), "Resources", "icons")
_ENGRAVE_OVERLAY_SUFFIX_RE = re.compile(r"_(Label|Guide)(?:_?\d+)?$", re.IGNORECASE)
_ICON_CREATE = os.path.join(ICON_DIR, "LaserLapCreate.svg")
_ICON_EDIT_SPLITS = os.path.join(ICON_DIR, "LaserLapEditSplits.svg")
_ICON_PREVIEW = os.path.join(ICON_DIR, "LaserLapPreview.svg")
_ICON_EXPORT_DXF = os.path.join(ICON_DIR, "LaserLapExportDXF.svg")
_ICON_EXPORT_SVG = os.path.join(ICON_DIR, "LaserLapExportSVG.svg")


def _debug_log_candidate_paths():
    """Return candidate log paths, most preferred first."""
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

    # Preserve order while de-duplicating.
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
    """Append one exception record to the persistent LaserLap debug log."""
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
    """Print traceback to console and persist it to disk for later sharing."""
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


class _BusyDialog:
    """Modeless indeterminate progress dialog for long UI-thread operations."""

    def __init__(self, message):
        self._message = str(message or "LaserLap: Working...")
        self._dialog = None

    def __enter__(self):
        if not bool(getattr(FreeCAD, "GuiUp", False)):
            return self
        try:
            from PySide import QtWidgets, QtCore
            # If a LaserLap phase-progress dialog is already visible, avoid
            # stacking an additional indeterminate dialog on top.
            app = QtWidgets.QApplication.instance()
            if app is not None:
                for widget in list(app.topLevelWidgets() or []):
                    if not isinstance(widget, QtWidgets.QProgressDialog):
                        continue
                    if not bool(widget.isVisible()):
                        continue
                    try:
                        label_text = str(widget.labelText() or "")
                    except Exception:
                        label_text = ""
                    if "LaserLap:" in label_text:
                        return self
            parent = FreeCADGui.getMainWindow()
            dialog = QtWidgets.QProgressDialog(
                self._message,
                "",
                0,
                0,
                parent,
            )
            dialog.setWindowModality(QtCore.Qt.NonModal)
            dialog.setMinimumDuration(0)
            dialog.setCancelButton(None)
            dialog.setAutoClose(False)
            dialog.setAutoReset(False)
            dialog.setValue(0)
            dialog.show()
            self._dialog = dialog
            try:
                FreeCADGui.updateGui()
            except Exception:
                pass
            if app is not None:
                app.processEvents()
        except Exception:
            self._dialog = None
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._dialog is not None:
            try:
                self._dialog.close()
            except Exception:
                pass
            self._dialog = None
        if bool(getattr(FreeCAD, "GuiUp", False)):
            try:
                FreeCADGui.updateGui()
            except Exception:
                pass
            try:
                from PySide import QtWidgets, QtCore
                app = QtWidgets.QApplication.instance()
                if app is not None:
                    app.processEvents()
            except Exception:
                pass
        return False


# ---------------------------------------------------------------------------
# Create command
# ---------------------------------------------------------------------------


class LaserLap_Create:
    """Create a LaserLap feature from selected flat bodies."""

    def GetResources(self):
        return {
            "Pixmap": _ICON_CREATE,
            "MenuText": "Create LaserLap",
            "ToolTip": (
                "Select multiple flat 3D bodies (panels/walls/dividers) and "
                "create a LaserLap feature that generates interlocking "
                "multi-layer laser-cut panels."
            ),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        sel = FreeCADGui.Selection.getSelection()

        if not sel:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Please select flat 3D bodies first\n"
            )
            # Show task panel for body selection
            panel = LaserLapTaskPanel()
            FreeCADGui.Control.showDialog(panel)
            return

        # Validate selection — all must have Shape
        sources = [obj for obj in sel if hasattr(obj, "Shape")]
        if not sources:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Selected objects have no Shape property\n"
            )
            return

        if len(sources) < 2:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Select at least 2 flat bodies for joint detection. "
                "Proceeding with single body (splitting/layering only).\n"
            )

        # Create the feature
        from laserlap_feature import makeLaserLap

        doc = FreeCAD.ActiveDocument
        opened_tx = False
        try:
            doc.openTransaction("Create LaserLap")
            opened_tx = True
            obj = makeLaserLap(sources)
            doc.commitTransaction()
            opened_tx = False
        except Exception:
            if doc and opened_tx:
                try:
                    doc.abortTransaction()
                except Exception:
                    pass
            _report_exception_with_traceback("Create feature failed")
            return

        if obj:
            FreeCAD.Console.PrintMessage(
                f"LaserLap: Created feature with {len(sources)} source bodies\n"
            )
            # Show task panel for configuration
            panel = LaserLapTaskPanel(obj)
            FreeCADGui.Control.showDialog(panel)


# ---------------------------------------------------------------------------
# Edit Splits command
# ---------------------------------------------------------------------------


class LaserLap_EditSplits:
    """Interactive split-line editor for manual split placement."""

    def GetResources(self):
        return {
            "Pixmap": _ICON_EDIT_SPLITS,
            "MenuText": "Edit Splits",
            "ToolTip": "Manually adjust panel split-line positions",
        }

    def IsActive(self):
        sel = FreeCADGui.Selection.getSelection()
        return any(
            hasattr(obj, "Proxy") and hasattr(obj.Proxy, "__class__")
            and obj.Proxy.__class__.__name__ == "LaserLapFeature"
            for obj in sel
        ) if sel else False

    def Activated(self):
        sel = FreeCADGui.Selection.getSelection()
        for obj in sel:
            if (
                hasattr(obj, "Proxy")
                and hasattr(obj.Proxy, "__class__")
                and obj.Proxy.__class__.__name__ == "LaserLapFeature"
            ):
                obj.SplitMode = "Manual"
                FreeCAD.Console.PrintMessage(
                    "LaserLap: Manual split mode enabled. "
                    "Click on panel edges to place split lines. "
                    "(Interactive editor to be implemented.)\n"
                )
                # TODO: Implement interactive click-to-split tool
                break


# ---------------------------------------------------------------------------
# Preview command
# ---------------------------------------------------------------------------


class LaserLap_Preview:
    """Build assembled 3D preview tree from generated LaserLap cut pieces."""

    def GetResources(self):
        return {
            "Pixmap": _ICON_PREVIEW,
            "MenuText": "Preview Assembly",
            "ToolTip": (
                "Rebuild a grouped 3D assembly preview tree "
                "(panel → layer → piece) in original model space"
            ),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        doc = FreeCAD.ActiveDocument
        if doc is None:
            return

        feature_obj = _find_laserlap_feature(doc)
        if feature_obj is None:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Select a LaserLap feature (or keep one in the document) first.\n"
            )
            return

        # Always build the full assembly preview. Implicitly filtering by the
        # current tree selection can look like missing geometry.
        selected_panel_labels = None

        preview_full_solids = bool(getattr(feature_obj, "PreviewFullSolids", True))
        if not preview_full_solids:
            FreeCAD.Console.PrintWarning(
                "LaserLap: Face-only preview is disabled to avoid zero-depth artifacts; "
                "building solids.\n"
            )
            preview_full_solids = True

        placed_count = 0
        try:
            with _BusyDialog("LaserLap: Building assembly preview..."):
                doc.openTransaction("LaserLap Assembly Preview")
                placed_count = rebuild_assembly_preview_from_feature(
                    doc,
                    feature_obj,
                    build_solids=preview_full_solids,
                    selected_panel_labels=selected_panel_labels,
                    offset_from_sources=True,
                    hide_flat_layout=True,
                )
                doc.recompute()
                doc.commitTransaction()
        except Exception:
            try:
                doc.abortTransaction()
            except Exception:
                pass
            _report_exception_with_traceback("Assembly preview failed")
            return

        if placed_count <= 0:
            return

        FreeCADGui.SendMsgToActiveView("ViewFit")
        FreeCAD.Console.PrintMessage(
            f"LaserLap: Assembly preview updated ({placed_count} pieces)\n"
        )


def _is_laserlap_feature_object(obj):
    """Return True if the object is a LaserLap feature."""
    return bool(
        obj
        and hasattr(obj, "Proxy")
        and hasattr(obj.Proxy, "__class__")
        and obj.Proxy.__class__.__name__ == "LaserLapFeature"
    )


def _find_laserlap_feature(doc):
    """Find the active LaserLap feature (prefer selected object)."""
    for obj in FreeCADGui.Selection.getSelection():
        if _is_laserlap_feature_object(obj):
            return obj
    for obj in doc.Objects:
        if _is_laserlap_feature_object(obj):
            return obj
    return None


def _collect_preview_piece_objects(doc, feature_obj=None):
    """Collect cut-piece outputs for preview, preferring current layout group."""
    candidate_objects = []
    seen_candidate_names = set()

    def _add_candidate(obj):
        if obj is None:
            return
        name = str(getattr(obj, "Name", "") or "")
        key = name or str(id(obj))
        if key in seen_candidate_names:
            return
        seen_candidate_names.add(key)
        candidate_objects.append(obj)

    # Prefer grouped output objects when available, but also include
    # document-wide LL_* objects so preview remains complete if group
    # membership is partial/stale.
    layout_group = _find_output_layout_group(doc)
    if layout_group is not None and hasattr(layout_group, "Group"):
        for obj in list(getattr(layout_group, "Group", []) or []):
            _add_candidate(obj)
    for obj in list(getattr(doc, "Objects", []) or []):
        _add_candidate(obj)

    base_pieces = []
    owner_name = str(getattr(feature_obj, "Name", "") or "")

    for obj in candidate_objects:
        if not hasattr(obj, "Shape"):
            continue
        label = str(getattr(obj, "Label", "") or "")
        if not label.startswith("LL_"):
            continue
        if _is_engrave_overlay_label(label):
            continue
        if not hasattr(obj, "SourcePanelLabel") or not hasattr(obj, "SourceLayerIndex"):
            continue
        panel_label = str(getattr(obj, "SourcePanelLabel", "") or "")
        if not panel_label:
            continue
        base_pieces.append(obj)

    pieces = list(base_pieces)
    if owner_name and base_pieces:
        tagged = [
            obj for obj in base_pieces
            if hasattr(obj, "SourceFeatureName")
        ]
        tagged_matches = [
            obj for obj in tagged
            if str(getattr(obj, "SourceFeatureName", "") or "") == owner_name
        ]
        if tagged_matches:
            pieces = tagged_matches
        elif tagged:
            # Tagged outputs exist, but none match this feature. Keep untagged
            # pieces only as a conservative legacy fallback.
            pieces = [
                obj for obj in base_pieces
                if not hasattr(obj, "SourceFeatureName")
            ]
            if not pieces:
                pieces = list(base_pieces)

    # Defensive dedupe: keep one piece per logical identity.
    deduped = {}
    duplicate_count = 0
    for obj in pieces:
        source_body_name = str(getattr(obj, "SourceBodyName", "") or "")
        if not source_body_name:
            source_body_name = str(getattr(obj, "SourcePanelLabel", "") or "")
        piece_owner = str(getattr(obj, "SourceFeatureName", "") or "")
        try:
            src_off_x = round(float(getattr(obj, "SourceOffsetX", 0.0) or 0.0), 4)
        except Exception:
            src_off_x = 0.0
        try:
            src_off_y = round(float(getattr(obj, "SourceOffsetY", 0.0) or 0.0), 4)
        except Exception:
            src_off_y = 0.0
        try:
            src_w = round(float(getattr(obj, "SourcePieceWidth", 0.0) or 0.0), 4)
        except Exception:
            src_w = 0.0
        try:
            src_h = round(float(getattr(obj, "SourcePieceHeight", 0.0) or 0.0), 4)
        except Exception:
            src_h = 0.0
        key = (
            piece_owner,
            source_body_name,
            int(getattr(obj, "SourceLayerIndex", 0)),
            str(getattr(obj, "SourcePieceLabel", getattr(obj, "Label", "")) or ""),
            str(getattr(obj, "SourcePieceLetter", "") or ""),
            src_off_x,
            src_off_y,
            src_w,
            src_h,
        )
        try:
            piece_number = int(getattr(obj, "PieceNumber", 0))
        except Exception:
            piece_number = 0
        owner_rank = 1 if (owner_name and piece_owner == owner_name) else 0
        rank = (owner_rank, piece_number, str(getattr(obj, "Name", "") or ""))
        existing = deduped.get(key)
        if existing is None:
            deduped[key] = (rank, obj)
            continue
        duplicate_count += 1
        if rank > existing[0]:
            deduped[key] = (rank, obj)

    if duplicate_count > 0:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Ignored {duplicate_count} duplicate preview piece record(s).\n"
        )
    pieces = [entry[1] for entry in deduped.values()]
    return pieces


def _find_output_layout_group(doc):
    """Return the LL_OutputLayout group when present."""
    direct = doc.getObject("LL_OutputLayout")
    if direct is not None:
        return direct
    for obj in getattr(doc, "Objects", []):
        if not hasattr(obj, "Group"):
            continue
        name = str(getattr(obj, "Name", "") or "")
        label = str(getattr(obj, "Label", "") or "")
        if name.startswith("LL_OutputLayout") or label.startswith("LL_OutputLayout"):
            return obj
    return None


def _find_tree_index_by_text(model, wanted_text, parent_index):
    """Depth-first search for a tree/model row matching text."""
    try:
        row_count = int(model.rowCount(parent_index))
    except Exception:
        return None

    for row in range(row_count):
        try:
            idx = model.index(row, 0, parent_index)
        except Exception:
            continue
        try:
            text = str(model.data(idx) or "")
        except Exception:
            text = ""
        if text == wanted_text:
            return idx
        child = _find_tree_index_by_text(model, wanted_text, idx)
        if child is not None:
            return child
    return None


def _collapse_object_in_tree(obj):
    """Best-effort collapse of an object row in the FreeCAD tree view."""
    if not bool(getattr(FreeCAD, "GuiUp", False)) or obj is None:
        return
    try:
        from PySide import QtWidgets, QtCore
        mw = FreeCADGui.getMainWindow()
        FreeCADGui.updateGui()
    except Exception:
        return
    if mw is None:
        return

    candidates = [str(getattr(obj, "Label", "") or ""), str(getattr(obj, "Name", "") or "")]
    candidates = [c for c in candidates if c]
    if not candidates:
        return

    for tree in mw.findChildren(QtWidgets.QTreeView):
        model = tree.model()
        if model is None:
            continue
        for text in candidates:
            idx = _find_tree_index_by_text(model, text, QtCore.QModelIndex())
            if idx is None:
                continue
            try:
                tree.setExpanded(idx, False)
            except Exception:
                continue


def _set_flat_layout_visibility(doc, visible):
    """Show/hide flat LL_ output objects while keeping assembly preview visible."""
    target = bool(visible)
    layout_group = _find_output_layout_group(doc)
    if layout_group is not None:
        if hasattr(layout_group, "ViewObject"):
            try:
                layout_group.ViewObject.Visibility = target
            except Exception:
                pass
        for child in list(getattr(layout_group, "Group", []) or []):
            if not hasattr(child, "ViewObject"):
                continue
            try:
                child.ViewObject.Visibility = target
            except Exception:
                continue
        if not target:
            _collapse_object_in_tree(layout_group)
        return

    # Legacy fallback for older docs where LL_* objects are not grouped.
    for obj in getattr(doc, "Objects", []):
        label = str(getattr(obj, "Label", "") or "")
        name = str(getattr(obj, "Name", "") or "")
        is_preview_root = label.startswith("LL_AssemblyPreview") or name.startswith("LL_AssemblyPreview")
        if not label.startswith("LL_") or is_preview_root:
            continue
        if not hasattr(obj, "ViewObject"):
            continue
        try:
            obj.ViewObject.Visibility = target
        except Exception:
            continue


def _is_engrave_overlay_label(label_text):
    """Return True for overlay labels like *_Label, *_Guide, *_Label_2, etc."""
    return bool(_ENGRAVE_OVERLAY_SUFFIX_RE.search(str(label_text or "")))


def _selected_source_panel_labels(feature_obj):
    """Return labels of selected source bodies belonging to this feature."""
    if feature_obj is None:
        return set()
    source_objs = list(getattr(feature_obj, "Sources", []) or [])
    if not source_objs:
        return set()
    source_ids = {id(o): str(getattr(o, "Label", "") or "") for o in source_objs}
    labels = set()
    for obj in FreeCADGui.Selection.getSelection():
        key = id(obj)
        if key in source_ids and source_ids[key]:
            labels.add(source_ids[key])
    return labels


def rebuild_assembly_preview_from_feature(doc, feature_obj, build_solids=True,
                                          selected_panel_labels=None,
                                          offset_from_sources=True,
                                          hide_flat_layout=False,
                                          warn_if_missing=True):
    """Rebuild assembly preview from current LL_* cut objects."""
    cut_objects = _collect_preview_piece_objects(doc, feature_obj=feature_obj)
    selected = set(selected_panel_labels or [])
    if selected:
        cut_objects = [
            o for o in cut_objects
            if str(getattr(o, "SourcePanelLabel", "") or "") in selected
        ]

    if not cut_objects:
        if warn_if_missing:
            FreeCAD.Console.PrintWarning(
                "LaserLap: No cut-piece outputs found with source metadata. Recompute LaserLap first.\n"
            )
        return 0

    placed_count = _rebuild_assembly_preview_tree(
        doc,
        feature_obj,
        cut_objects,
        build_solids=bool(build_solids),
        offset_from_sources=bool(offset_from_sources),
    )
    if hide_flat_layout:
        _set_flat_layout_visibility(doc, visible=False)
    return int(placed_count)


def _remove_object_tree(doc, obj):
    """Recursively remove an object and any grouped children."""
    for child in list(getattr(obj, "Group", [])):
        _remove_object_tree(doc, child)
    try:
        doc.removeObject(obj.Name)
    except Exception:
        pass


def _safe_tree_name(text, default="Item"):
    """Convert arbitrary text to a safe FreeCAD object-name fragment."""
    raw = str(text or "")
    clean = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in raw).strip("_")
    if not clean:
        clean = default
    if clean[0].isdigit():
        clean = f"_{clean}"
    return clean[:50]


def _unique_object_name(doc, base):
    """Return an unused document object name derived from base."""
    stem = _safe_tree_name(base, "Obj")
    if not doc.getObject(stem):
        return stem
    idx = 2
    while doc.getObject(f"{stem}_{idx}"):
        idx += 1
    return f"{stem}_{idx}"


def _layer_color(layer_idx):
    """Deterministic display color by layer index."""
    palette = [
        (0.29, 0.56, 0.85),  # blue
        (0.91, 0.58, 0.23),  # orange
        (0.35, 0.76, 0.35),  # green
        (0.72, 0.45, 0.82),  # purple
        (0.80, 0.72, 0.34),  # olive
    ]
    if layer_idx < 0:
        return (0.7, 0.7, 0.7)
    return palette[layer_idx % len(palette)]


def _extrude_shape_to_solid(shape, vector):
    """Extrude planar shape faces into solids along the given vector."""
    if shape is None:
        return None

    try:
        if vector.Length <= 1e-9:
            return shape
    except Exception:
        return shape

    # Prefer direct extrusion first; this preserves holes and avoids
    # face-by-face overlap artifacts when the source shape is already a face.
    try:
        prism = shape.extrude(vector)
        prism_solids = list(getattr(prism, "Solids", []) or [])
        if prism_solids:
            if len(prism_solids) == 1:
                return prism_solids[0]
            return Part.Compound(prism_solids)
    except Exception:
        prism = None

    solids = []
    faces = list(getattr(shape, "Faces", []) or [])

    for face in faces:
        try:
            prism = face.extrude(vector)
        except Exception:
            continue

        prism_solids = list(getattr(prism, "Solids", []) or [])
        if prism_solids:
            solids.extend(prism_solids)
            continue

        for shell in list(getattr(prism, "Shells", []) or []):
            try:
                solids.append(Part.makeSolid(shell))
            except Exception:
                continue

    if solids:
        if len(solids) == 1:
            return solids[0]
        try:
            return Part.Compound(solids)
        except Exception:
            return solids[0]

    # Final fallback when shape has no faces / no solid result.
    try:
        prism = shape.extrude(vector)
        if getattr(prism, "Solids", []):
            return prism
    except Exception:
        pass

    return shape


def _shape_has_solids(shape):
    """Return True if shape contains at least one solid."""
    try:
        return bool(getattr(shape, "Solids", []) or [])
    except Exception:
        return False


def _init_bounds():
    """Return mutable [xmin, ymin, zmin, xmax, ymax, zmax] bounds."""
    return [float("inf"), float("inf"), float("inf"),
            float("-inf"), float("-inf"), float("-inf")]


def _accumulate_bounds(bounds, bb):
    """Expand bounds using a FreeCAD BoundBox."""
    if bounds is None or bb is None:
        return
    try:
        bounds[0] = min(bounds[0], float(bb.XMin))
        bounds[1] = min(bounds[1], float(bb.YMin))
        bounds[2] = min(bounds[2], float(bb.ZMin))
        bounds[3] = max(bounds[3], float(bb.XMax))
        bounds[4] = max(bounds[4], float(bb.YMax))
        bounds[5] = max(bounds[5], float(bb.ZMax))
    except Exception:
        return


def _bounds_valid(bounds):
    """Return True when bounds contain at least one valid point."""
    if not bounds:
        return False
    return bounds[0] <= bounds[3] and bounds[1] <= bounds[4] and bounds[2] <= bounds[5]


def _bounds_center(bounds):
    """Return center vector of bounds."""
    return FreeCAD.Vector(
        (bounds[0] + bounds[3]) * 0.5,
        (bounds[1] + bounds[4]) * 0.5,
        (bounds[2] + bounds[5]) * 0.5,
    )


def _source_bounds(source_objects):
    """Compute aggregate bounds from source panel objects."""
    bounds = _init_bounds()
    for obj in source_objects:
        if not hasattr(obj, "Shape"):
            continue
        try:
            _accumulate_bounds(bounds, obj.Shape.BoundBox)
        except Exception:
            continue
    return bounds if _bounds_valid(bounds) else None


def _preview_offset_vector(source_objects, preview_bounds, enabled):
    """Compute translation so preview appears adjacent to source geometry."""
    if not enabled or not _bounds_valid(preview_bounds):
        return FreeCAD.Vector(0, 0, 0)
    src_bounds = _source_bounds(source_objects)
    if not _bounds_valid(src_bounds):
        return FreeCAD.Vector(0, 0, 0)

    source_width = max(1.0, src_bounds[3] - src_bounds[0])
    side_gap = max(10.0, source_width * 0.08)
    source_center = _bounds_center(src_bounds)
    preview_center = _bounds_center(preview_bounds)
    return FreeCAD.Vector(
        (src_bounds[3] + side_gap) - preview_bounds[0],
        source_center.y - preview_center.y,
        source_center.z - preview_center.z,
    )


def _compute_assembly_center(source_objects):
    """Estimate assembly center from source-object bounding boxes."""
    centers = []
    for obj in source_objects:
        if not hasattr(obj, "Shape"):
            continue
        try:
            bb = obj.Shape.BoundBox
            centers.append(FreeCAD.Vector(bb.Center.x, bb.Center.y, bb.Center.z))
        except Exception:
            continue

    if not centers:
        return FreeCAD.Vector(0, 0, 0)

    return FreeCAD.Vector(
        sum(c.x for c in centers) / len(centers),
        sum(c.y for c in centers) / len(centers),
        sum(c.z for c in centers) / len(centers),
    )


def _load_preview_nominal_brep_map(feature_obj):
    """Parse the feature's nominal-geometry cache for assembly preview."""
    raw = str(getattr(feature_obj, "PreviewNominalBrepMap", "") or "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for key, value in data.items():
        label = str(key or "")
        brep = str(value or "")
        if not label or not brep:
            continue
        out[label] = brep
    return out


def _panel_stack_vectors(panel, assembly_center, material_thickness, preview_layer_gap=0.0):
    """Return (interior_dir, exterior_origin_shift, layer_step) for layer stacking."""
    normal = FreeCAD.Vector(getattr(panel, "normal", FreeCAD.Vector(0, 0, 1)))
    if normal.Length <= 1e-9:
        normal = FreeCAD.Vector(0, 0, 1)
    else:
        normal.normalize()

    try:
        face_center = FreeCAD.Vector(panel.face_3d.CenterOfMass)
    except Exception:
        try:
            bb = panel.body.Shape.BoundBox
            face_center = FreeCAD.Vector(bb.Center.x, bb.Center.y, bb.Center.z)
        except Exception:
            face_center = FreeCAD.Vector(0, 0, 0)

    to_center = assembly_center.sub(face_center)
    normal_points_to_center = normal.dot(to_center) > 0.0

    # interior_dir points toward the assembly interior.
    if normal_points_to_center:
        interior_dir = FreeCAD.Vector(normal)
    else:
        interior_dir = normal * -1.0

    layer_count = max(1, int(getattr(panel, "layer_count", 1)))
    layer_gap = max(0.0, float(preview_layer_gap))
    layer_step = max(0.001, float(material_thickness) + layer_gap)
    total_stack = max(
        float(material_thickness),
        layer_count * float(material_thickness) + max(0, layer_count - 1) * layer_gap,
    )

    # placement_3d maps local 2D geometry onto the selected reference face.
    # If that face is interior-facing, shift back one full stack to start at exterior.
    if normal_points_to_center:
        exterior_origin = interior_dir * (-total_stack)
    else:
        exterior_origin = FreeCAD.Vector(0, 0, 0)

    return interior_dir, exterior_origin, layer_step


def _rebuild_assembly_preview_tree(doc, feature_obj, cut_objects, build_solids=True,
                                   offset_from_sources=True):
    """Create grouped assembly-preview objects in original model space."""
    from panel_extractor import extract_panels

    material_thickness = max(0.001, float(getattr(feature_obj, "MaterialThickness", 1.0)))
    source_objects = list(getattr(feature_obj, "Sources", []) or [])
    panels, warnings = extract_panels(source_objects, material_thickness)
    for w in warnings:
        FreeCAD.Console.PrintWarning(f"LaserLap: {w}\n")
    if not panels:
        raise RuntimeError("No valid source panels available for assembly placement")
    label_counts = {}
    for panel in panels:
        key = str(getattr(panel, "label", "") or "")
        label_counts[key] = int(label_counts.get(key, 0)) + 1

    def _panel_key(panel):
        body = getattr(panel, "body", None)
        body_name = str(getattr(body, "Name", "") or "")
        return body_name or str(getattr(panel, "label", "") or "")

    panel_map_by_key = {}
    panel_map_by_label = {}
    panel_display_by_key = {}
    for panel in panels:
        key = _panel_key(panel)
        label = str(getattr(panel, "label", "") or "")
        panel_map_by_key[key] = panel
        if label not in panel_map_by_label:
            panel_map_by_label[label] = panel

        body = getattr(panel, "body", None)
        display = str(getattr(body, "Label", "") or label)
        if int(label_counts.get(label, 0)) > 1:
            body_name = str(getattr(body, "Name", "") or "")
            if body_name:
                display = f"{display} [{body_name}]"
        panel_display_by_key[key] = display

    assembly_center = _compute_assembly_center(source_objects)
    preview_layer_gap = 0.02  # tiny visual gap to avoid z-fighting on touching layers
    panel_stack_cache = {
        _panel_key(panel): _panel_stack_vectors(
            panel,
            assembly_center,
            material_thickness,
            preview_layer_gap=preview_layer_gap,
        )
        for panel in panels
    }
    nominal_brep_map = _load_preview_nominal_brep_map(feature_obj)

    existing_roots = []
    for obj in list(getattr(doc, "Objects", []) or []):
        if not hasattr(obj, "Group"):
            continue
        name = str(getattr(obj, "Name", "") or "")
        label = str(getattr(obj, "Label", "") or "")
        if name.startswith("LL_AssemblyPreview") or label.startswith("LL_AssemblyPreview"):
            existing_roots.append(obj)
    for old_root in existing_roots:
        _remove_object_tree(doc, old_root)

    root = doc.addObject(
        "App::DocumentObjectGroup",
        _unique_object_name(doc, "LL_AssemblyPreview"),
    )
    root.Label = "LL_AssemblyPreview"

    missing_layout_shift = False
    skipped = 0
    placed = 0
    panel_groups = {}
    layer_groups = {}
    preview_entries = []
    preview_bounds = _init_bounds()

    ordered = sorted(
        cut_objects,
        key=lambda o: (
            str(getattr(o, "SourceBodyName", "") or ""),
            str(getattr(o, "SourcePanelLabel", "") or ""),
            int(getattr(o, "SourceLayerIndex", 0)),
            int(getattr(o, "PieceNumber", 0)),
            str(getattr(o, "SourcePieceLabel", getattr(o, "Label", "")) or ""),
        ),
    )

    for src_piece in ordered:
        source_panel_label = str(getattr(src_piece, "SourcePanelLabel", "") or "")
        source_body_name = str(getattr(src_piece, "SourceBodyName", "") or "")
        panel = None
        panel_key = ""
        if source_body_name:
            panel = panel_map_by_key.get(source_body_name)
            if panel is not None:
                panel_key = source_body_name
        if panel is None and source_panel_label:
            panel = panel_map_by_label.get(source_panel_label)
            if panel is not None:
                panel_key = _panel_key(panel)
        if panel is None:
            skipped += 1
            continue
        panel_group_label = str(
            panel_display_by_key.get(panel_key, source_panel_label or getattr(panel, "label", ""))
            or source_panel_label
            or getattr(panel, "label", "")
        )

        piece_label = str(
            getattr(src_piece, "SourcePieceLabel", getattr(src_piece, "Label", ""))
            or getattr(src_piece, "Label", "")
        )

        try:
            layer_idx = max(0, int(getattr(src_piece, "SourceLayerIndex", 0)))
        except Exception:
            layer_idx = 0

        nominal_from_cache = False
        try:
            nominal_brep = str(nominal_brep_map.get(piece_label, "") or "")
            if nominal_brep:
                local_shape = Part.Shape()
                local_shape.importBrepFromString(nominal_brep)
                nominal_from_cache = True
            else:
                local_shape = src_piece.Shape.copy()
        except Exception:
            skipped += 1
            continue

        if hasattr(src_piece, "SourceLayoutDX") and hasattr(src_piece, "SourceLayoutDY"):
            dx = float(getattr(src_piece, "SourceLayoutDX", 0.0))
            dy = float(getattr(src_piece, "SourceLayoutDY", 0.0))
        else:
            # Legacy output objects created before layout shift metadata.
            dx = 0.0
            dy = 0.0
            missing_layout_shift = True

        if (not nominal_from_cache) and (abs(dx) > 1e-9 or abs(dy) > 1e-9):
            local_shape.translate(FreeCAD.Vector(-dx, -dy, 0))

        shape_3d = local_shape.copy()
        shape_3d.transformShape(panel.placement_3d.toMatrix())

        interior_dir, exterior_origin, layer_step = panel_stack_cache.get(
            panel_key,
            (FreeCAD.Vector(0, 0, 1), FreeCAD.Vector(0, 0, 0), material_thickness),
        )
        layer_shift = exterior_origin + (interior_dir * (float(layer_idx) * layer_step))
        if layer_shift.Length > 1e-9:
            shape_3d.translate(layer_shift)
        if build_solids:
            shape_3d = _extrude_shape_to_solid(
                shape_3d,
                interior_dir * material_thickness,
            )
            if not _shape_has_solids(shape_3d):
                # Depth-safe fallback: retry with tiny bias to avoid
                # occasional OCCT no-solid results on nearly-coplanar inputs.
                retry_vec = interior_dir * max(0.05, material_thickness)
                shape_3d = _extrude_shape_to_solid(shape_3d, retry_vec)

        if panel_key not in panel_groups:
            panel_group = doc.addObject(
                "App::DocumentObjectGroup",
                _unique_object_name(doc, f"LLA_Panel_{panel_key}"),
            )
            panel_group.Label = panel_group_label
            root.addObject(panel_group)
            panel_groups[panel_key] = panel_group

        layer_key = (panel_key, layer_idx)
        if layer_key not in layer_groups:
            layer_group = doc.addObject(
                "App::DocumentObjectGroup",
                _unique_object_name(doc, f"{panel_groups[panel_key].Name}_L{layer_idx + 1}"),
            )
            layer_group.Label = f"L{layer_idx + 1}"
            panel_groups[panel_key].addObject(layer_group)
            layer_groups[layer_key] = layer_group

        try:
            piece_number = int(getattr(src_piece, "PieceNumber", 0))
        except Exception:
            piece_number = 0

        _accumulate_bounds(preview_bounds, shape_3d.BoundBox)
        preview_entries.append({
            "panel_key": panel_key,
            "panel_label": panel_group_label,
            "layer_idx": layer_idx,
            "piece_label": piece_label,
            "piece_number": piece_number,
            "shape": shape_3d,
        })
        placed += 1

    preview_shift = _preview_offset_vector(
        source_objects,
        preview_bounds,
        enabled=offset_from_sources,
    )
    apply_preview_shift = preview_shift.Length > 1e-9

    for entry in preview_entries:
        panel_key = entry["panel_key"]
        panel_label = entry["panel_label"]
        layer_idx = int(entry["layer_idx"])
        piece_label = entry["piece_label"]
        piece_number = int(entry["piece_number"])

        if panel_key not in panel_groups:
            panel_group = doc.addObject(
                "App::DocumentObjectGroup",
                _unique_object_name(doc, f"LLA_Panel_{panel_key}"),
            )
            panel_group.Label = panel_label
            root.addObject(panel_group)
            panel_groups[panel_key] = panel_group

        layer_key = (panel_key, layer_idx)
        if layer_key not in layer_groups:
            layer_group = doc.addObject(
                "App::DocumentObjectGroup",
                _unique_object_name(doc, f"{panel_groups[panel_key].Name}_L{layer_idx + 1}"),
            )
            layer_group.Label = f"L{layer_idx + 1}"
            panel_groups[panel_key].addObject(layer_group)
            layer_groups[layer_key] = layer_group

        shape_for_doc = entry["shape"].copy()
        if apply_preview_shift:
            shape_for_doc.translate(preview_shift)

        preview_piece = doc.addObject(
            "Part::Feature",
            _unique_object_name(doc, f"LLA_{piece_label}"),
        )
        preview_piece.Shape = shape_for_doc
        preview_piece.Label = (
            piece_label if piece_number <= 0 else f"{piece_label} #{piece_number}"
        )
        if hasattr(preview_piece, "ViewObject"):
            try:
                preview_piece.ViewObject.ShapeColor = _layer_color(layer_idx)
                preview_piece.ViewObject.Transparency = 0
            except Exception:
                pass

        layer_groups[layer_key].addObject(preview_piece)

    if missing_layout_shift:
        FreeCAD.Console.PrintWarning(
            "LaserLap: Some pieces are missing layout-shift metadata; "
            "preview placement may be approximate. Recompute LaserLap to refresh metadata.\n"
        )
    if skipped:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Skipped {skipped} piece(s) missing source panel mapping.\n"
        )

    return placed


# ---------------------------------------------------------------------------
# Export DXF command
# ---------------------------------------------------------------------------


class LaserLap_ExportDXF:
    """Export LaserLap output to DXF with separate Cut and Engrave layers."""

    def GetResources(self):
        return {
            "Pixmap": _ICON_EXPORT_DXF,
            "MenuText": "Export DXF",
            "ToolTip": "Export panels to DXF with Cut and Engrave layers",
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        doc = FreeCAD.ActiveDocument

        # Gather output objects
        cut_objects = [
            o for o in doc.Objects
            if hasattr(o, "Shape")
            and o.Label.startswith("LL_")
            and not _is_engrave_overlay_label(o.Label)
        ]
        engrave_objects = [
            o for o in doc.Objects
            if hasattr(o, "Shape")
            and o.Label.startswith("LL_")
            and _is_engrave_overlay_label(o.Label)
        ]

        if not cut_objects:
            FreeCAD.Console.PrintWarning(
                "LaserLap: No output pieces found. Run Create first.\n"
            )
            return

        # Ask for output path
        from PySide import QtWidgets

        filename, _ = QtWidgets.QFileDialog.getSaveFileName(
            None, "Export LaserLap DXF", "", "DXF Files (*.dxf)"
        )
        if not filename:
            return

        if not filename.endswith(".dxf"):
            filename += ".dxf"

        try:
            with _BusyDialog("LaserLap: Exporting DXF..."):
                _export_dxf(filename, cut_objects, engrave_objects)
            FreeCAD.Console.PrintMessage(
                f"LaserLap: Exported {len(cut_objects)} cut pieces + "
                f"{len(engrave_objects)} labels to {filename}\n"
            )
        except Exception:
            _report_exception_with_traceback("DXF export failed")


# ---------------------------------------------------------------------------
# Export SVG command
# ---------------------------------------------------------------------------


class LaserLap_ExportSVG:
    """Export LaserLap output to SVG with color-coded cut/engrave."""

    def GetResources(self):
        return {
            "Pixmap": _ICON_EXPORT_SVG,
            "MenuText": "Export SVG",
            "ToolTip": "Export panels to SVG with color-coded cut/engrave lines",
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        doc = FreeCAD.ActiveDocument

        cut_objects = [
            o for o in doc.Objects
            if hasattr(o, "Shape")
            and o.Label.startswith("LL_")
            and not _is_engrave_overlay_label(o.Label)
        ]
        engrave_objects = [
            o for o in doc.Objects
            if hasattr(o, "Shape")
            and o.Label.startswith("LL_")
            and _is_engrave_overlay_label(o.Label)
        ]

        if not cut_objects:
            FreeCAD.Console.PrintWarning(
                "LaserLap: No output pieces found. Run Create first.\n"
            )
            return

        from PySide import QtWidgets

        filename, _ = QtWidgets.QFileDialog.getSaveFileName(
            None, "Export LaserLap SVG", "", "SVG Files (*.svg)"
        )
        if not filename:
            return

        if not filename.endswith(".svg"):
            filename += ".svg"

        export_options = _prompt_svg_export_options(doc)
        if export_options is None:
            return

        # Get colors from the LaserLap feature if available
        cut_color = "#FF0000"
        engrave_color = "#0000FF"
        for o in doc.Objects:
            if hasattr(o, "CutColor"):
                cut_color = o.CutColor
                engrave_color = o.EngraveColor
                break

        try:
            with _BusyDialog("LaserLap: Exporting SVG..."):
                _export_svg(
                    filename,
                    cut_objects,
                    engrave_objects,
                    cut_color,
                    engrave_color,
                    export_layer_plates=export_options["export_layer_plates"],
                )
            FreeCAD.Console.PrintMessage(
                f"LaserLap: Exported {len(cut_objects)} cut pieces + "
                f"{len(engrave_objects)} labels to {filename}\n"
            )
        except Exception:
            _report_exception_with_traceback("SVG export failed")


# ---------------------------------------------------------------------------
# Export implementations
# ---------------------------------------------------------------------------


def _export_dxf(filename, cut_objects, engrave_objects):
    """Delegate DXF writing to the shared export module."""
    from laserlap_export import _export_dxf as _core_export_dxf
    _core_export_dxf(filename, cut_objects, engrave_objects)


def _find_export_settings_feature(doc):
    """Find a LaserLap feature object that carries export-related properties."""
    if not doc:
        return None
    for obj in getattr(doc, "Objects", []):
        if (
            hasattr(obj, "EnvelopeWidth")
            and hasattr(obj, "EnvelopeHeight")
            and hasattr(obj, "ExportLayerPlates")
        ):
            return obj
    return None


def _prompt_svg_export_options(doc):
    """Prompt for export-only SVG options. Returns dict or None if cancelled."""
    from PySide import QtWidgets

    feature = _find_export_settings_feature(doc)
    default_layer_plates = bool(
        getattr(feature, "ExportLayerPlates", True)
    ) if feature else True

    response = QtWidgets.QMessageBox.question(
        None,
        "LaserLap SVG Output",
        (
            "Main SVG will be exported as nested plates.\n"
            "Also export per-layer nested plate SVG companion files?\n"
            "This writes files like *_L1_plate1.svg next to the main SVG."
        ),
        QtWidgets.QMessageBox.Yes
        | QtWidgets.QMessageBox.No
        | QtWidgets.QMessageBox.Cancel,
        QtWidgets.QMessageBox.Yes if default_layer_plates else QtWidgets.QMessageBox.No,
    )

    if response == QtWidgets.QMessageBox.Cancel:
        return None

    export_layer_plates = response == QtWidgets.QMessageBox.Yes
    if feature and hasattr(feature, "ExportLayerPlates"):
        try:
            feature.ExportLayerPlates = export_layer_plates
        except Exception:
            pass

    return {"export_layer_plates": export_layer_plates}


def _export_svg(filename, cut_objects, engrave_objects, cut_color, engrave_color,
                export_layer_plates=None):
    """Delegate SVG writing to the shared export module."""
    from laserlap_export import _export_svg as _core_export_svg
    _core_export_svg(
        filename,
        cut_objects,
        engrave_objects,
        export_layer_plates=export_layer_plates,
    )


def _shape_to_svg_paths(shape, indent=""):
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
            # Close only genuinely closed subpaths to avoid synthetic
            # diagonals when upstream geometry returns disconnected edge order.
            if (
                closed_wire and subpath_start is not None and current is not None
                and (current - subpath_start).Length <= tol
            ):
                d_parts.append("Z")
            d = " ".join(d_parts)
            paths.append(f'{indent}<path d="{d}"/>')

    # Handle loose edges (not in wires)
    if not shape.Wires and shape.Edges:
        for edge in shape.Edges:
            start = edge.Vertexes[0].Point
            end = edge.Vertexes[-1].Point
            curve_type = edge.Curve.TypeId if hasattr(edge.Curve, "TypeId") else ""

            d_parts = [f"M {start.x:.4f},{start.y:.4f}"]
            if "Line" in curve_type:
                d_parts.append(f"L {end.x:.4f},{end.y:.4f}")
            else:
                try:
                    params = edge.ParameterRange
                    n = max(8, int(edge.Length / 1.0))
                    for i in range(1, n + 1):
                        t = params[0] + (params[1] - params[0]) * i / n
                        pt = edge.valueAt(t)
                        d_parts.append(f"L {pt.x:.4f},{pt.y:.4f}")
                except Exception:
                    d_parts.append(f"L {end.x:.4f},{end.y:.4f}")
            d = " ".join(d_parts)
            paths.append(f'{indent}<path d="{d}"/>')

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
    """Build SVG markup for a 2D placement map of numbered cut pieces."""
    if not records:
        return None

    groups = {}
    for rec in records:
        key = (rec["panel"], rec["layer"])
        groups.setdefault(key, []).append(rec)

    keys = sorted(groups.keys(), key=lambda k: (k[1], k[0]))
    margin = 10.0
    panel_gap = 18.0
    row_gap = 24.0
    title_h = 8.0
    text_h = 4.0
    max_row_w = 260.0

    placed = []
    cursor_x = margin
    cursor_y = margin + title_h
    row_h = 0.0
    total_w = 0.0
    total_h = 0.0

    for key in keys:
        panel, layer = key
        pieces = groups[key]
        x_min = min(p["offset_x"] for p in pieces)
        y_min = min(p["offset_y"] for p in pieces)
        x_max = max(p["offset_x"] + p["width"] for p in pieces)
        y_max = max(p["offset_y"] + p["height"] for p in pieces)
        block_w = max(1.0, x_max - x_min)
        block_h = max(1.0, y_max - y_min)
        total_block_h = block_h + title_h

        if cursor_x > margin and cursor_x + block_w > (margin + max_row_w):
            cursor_x = margin
            cursor_y += row_h + row_gap
            row_h = 0.0

        placed.append({
            "panel": panel,
            "layer": layer,
            "pieces": pieces,
            "x_min": x_min,
            "y_min": y_min,
            "y_max": y_max,
            "x": cursor_x,
            "y": cursor_y,
            "w": block_w,
            "h": block_h,
        })

        cursor_x += block_w + panel_gap
        row_h = max(row_h, total_block_h)
        total_w = max(total_w, cursor_x)
        total_h = max(total_h, cursor_y + total_block_h)

    width = max(120.0, total_w + margin)
    height = max(80.0, total_h + margin)

    svg_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.2f}mm" '
        f'height="{height:.2f}mm" viewBox="0 0 {width:.2f} {height:.2f}">',
        '  <g id="placement-map" stroke="#0000FF" fill="none" stroke-width="0.15">',
    ]

    for block in placed:
        panel = escape(block["panel"])
        layer_name = f"L{int(block['layer']) + 1}"
        title_y = block["y"] - 2.0
        svg_lines.append(
            f'    <text x="{block["x"]:.3f}" y="{title_y:.3f}" '
            f'font-size="{text_h:.2f}" fill="#0000FF" stroke="none">'
            f'{panel} ({layer_name})</text>'
        )
        svg_lines.append(
            f'    <rect x="{block["x"]:.3f}" y="{block["y"]:.3f}" '
            f'width="{block["w"]:.3f}" height="{block["h"]:.3f}" '
            'stroke-dasharray="1.2,1.2"/>'
        )

        for p in block["pieces"]:
            rx = block["x"] + (p["offset_x"] - block["x_min"])
            ry = block["y"] + (block["y_max"] - (p["offset_y"] + p["height"]))
            rw = p["width"]
            rh = p["height"]
            svg_lines.append(
                f'    <rect x="{rx:.3f}" y="{ry:.3f}" width="{rw:.3f}" height="{rh:.3f}"/>'
            )

            n_size = max(2.2, min(4.6, min(rw, rh) * 0.22))
            tx = rx + min(1.8, rw * 0.2)
            ty = ry + min(max(2.2, n_size), rh - 0.6)
            svg_lines.append(
                f'    <text x="{tx:.3f}" y="{ty:.3f}" font-size="{n_size:.2f}" '
                f'fill="#0000FF" stroke="none">{int(p["number"])}</text>'
            )

    svg_lines.extend([
        "  </g>",
        "</svg>",
    ])
    return "\n".join(svg_lines)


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


# ---------------------------------------------------------------------------
# Task Panel (basic)
# ---------------------------------------------------------------------------


class LaserLapTaskPanel:
    """Basic task panel for LaserLap configuration."""

    def __init__(self, feature_obj=None):
        self.obj = feature_obj
        self._preview_applied = False
        self._initial_settings = (
            self._snapshot_feature_settings()
            if feature_obj else None
        )
        from PySide import QtWidgets

        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)

        # Title
        title = QtWidgets.QLabel("<b>LaserLap Configuration</b>")
        layout.addWidget(title)

        # Material thickness
        mat_layout = QtWidgets.QHBoxLayout()
        mat_layout.addWidget(QtWidgets.QLabel("Material Thickness (mm):"))
        self.mat_spin = QtWidgets.QDoubleSpinBox()
        self.mat_spin.setRange(0.1, 50.0)
        self.mat_spin.setSingleStep(0.5)
        self.mat_spin.setDecimals(1)
        self.mat_spin.setValue(3.0 if not feature_obj else float(feature_obj.MaterialThickness))
        mat_layout.addWidget(self.mat_spin)
        layout.addLayout(mat_layout)

        # Envelope width
        ew_layout = QtWidgets.QHBoxLayout()
        ew_layout.addWidget(QtWidgets.QLabel("Envelope Width (mm):"))
        self.ew_spin = QtWidgets.QDoubleSpinBox()
        self.ew_spin.setRange(10, 5000)
        self.ew_spin.setSingleStep(10)
        self.ew_spin.setDecimals(0)
        self.ew_spin.setValue(300 if not feature_obj else float(feature_obj.EnvelopeWidth))
        ew_layout.addWidget(self.ew_spin)
        layout.addLayout(ew_layout)

        # Envelope height
        eh_layout = QtWidgets.QHBoxLayout()
        eh_layout.addWidget(QtWidgets.QLabel("Envelope Height (mm):"))
        self.eh_spin = QtWidgets.QDoubleSpinBox()
        self.eh_spin.setRange(10, 5000)
        self.eh_spin.setSingleStep(10)
        self.eh_spin.setDecimals(0)
        self.eh_spin.setValue(300 if not feature_obj else float(feature_obj.EnvelopeHeight))
        eh_layout.addWidget(self.eh_spin)
        layout.addLayout(eh_layout)

        # Margin
        margin_layout = QtWidgets.QHBoxLayout()
        margin_layout.addWidget(QtWidgets.QLabel("Envelope Margin (mm):"))
        self.margin_spin = QtWidgets.QDoubleSpinBox()
        self.margin_spin.setRange(0, 50)
        self.margin_spin.setSingleStep(1)
        self.margin_spin.setDecimals(1)
        self.margin_spin.setValue(5.0 if not feature_obj else float(feature_obj.EnvelopeMargin))
        margin_layout.addWidget(self.margin_spin)
        layout.addLayout(margin_layout)

        # Kerf
        kerf_layout = QtWidgets.QHBoxLayout()
        kerf_layout.addWidget(QtWidgets.QLabel("Kerf Width (mm):"))
        self.kerf_spin = QtWidgets.QDoubleSpinBox()
        self.kerf_spin.setRange(0, 5)
        self.kerf_spin.setSingleStep(0.05)
        self.kerf_spin.setDecimals(2)
        self.kerf_spin.setValue(0.1 if not feature_obj else float(feature_obj.KerfWidth))
        kerf_layout.addWidget(self.kerf_spin)
        layout.addLayout(kerf_layout)

        peg_kerf_layout = QtWidgets.QHBoxLayout()
        peg_kerf_layout.addWidget(QtWidgets.QLabel("Peg Kerf Width (mm):"))
        self.peg_kerf_spin = QtWidgets.QDoubleSpinBox()
        self.peg_kerf_spin.setRange(0, 5)
        self.peg_kerf_spin.setSingleStep(0.01)
        self.peg_kerf_spin.setDecimals(3)
        self.peg_kerf_spin.setValue(
            0.0 if not feature_obj else float(getattr(feature_obj, "PegKerfWidth", 0.0))
        )
        self.peg_kerf_spin.setToolTip(
            "Kerf override for alignment peg holes/pieces.\n"
            "0 means use the main Kerf Width."
        )
        peg_kerf_layout.addWidget(self.peg_kerf_spin)
        layout.addLayout(peg_kerf_layout)

        # Piece gap in output layout / exports
        gap_layout = QtWidgets.QHBoxLayout()
        gap_layout.addWidget(QtWidgets.QLabel("Piece Gap (mm):"))
        self.gap_spin = QtWidgets.QDoubleSpinBox()
        self.gap_spin.setRange(0, 50)
        self.gap_spin.setSingleStep(0.5)
        self.gap_spin.setDecimals(1)
        self.gap_spin.setValue(
            2.0 if not feature_obj else float(getattr(feature_obj, "PieceGap", 2.0))
        )
        self.gap_spin.setToolTip(
            "Minimum separation between output pieces in arranged layout.\n"
            "Increase this if your laser software merges nearby outlines."
        )
        gap_layout.addWidget(self.gap_spin)
        layout.addLayout(gap_layout)

        nesting_layout = QtWidgets.QHBoxLayout()
        nesting_layout.addWidget(QtWidgets.QLabel("Nesting Aggressiveness (%):"))
        self.nesting_aggressiveness_spin = QtWidgets.QDoubleSpinBox()
        self.nesting_aggressiveness_spin.setRange(0.0, 100.0)
        self.nesting_aggressiveness_spin.setSingleStep(5.0)
        self.nesting_aggressiveness_spin.setDecimals(0)
        self.nesting_aggressiveness_spin.setSuffix(" %")
        self.nesting_aggressiveness_spin.setValue(
            100.0 if not feature_obj else (
                max(0.0, min(1.0, float(getattr(feature_obj, "NestingAggressiveness", 1.0))))
                * 100.0
            )
        )
        self.nesting_aggressiveness_spin.setToolTip(
            "Controls panel mixing while nesting output pieces.\n"
            "0%: one panel at a time (easiest to review, least aggressive).\n"
            "50%: balanced mixing.\n"
            "100%: aggressively mix panels for best material usage."
        )
        nesting_layout.addWidget(self.nesting_aggressiveness_spin)
        layout.addLayout(nesting_layout)

        # Split density / aggressiveness
        density_layout = QtWidgets.QHBoxLayout()
        density_layout.addWidget(QtWidgets.QLabel("Split Density:"))
        self.split_density_spin = QtWidgets.QDoubleSpinBox()
        self.split_density_spin.setRange(1.0, 4.0)
        self.split_density_spin.setSingleStep(0.05)
        self.split_density_spin.setDecimals(2)
        self.split_density_spin.setValue(
            1.15 if not feature_obj else float(getattr(feature_obj, "SplitDensity", 1.15))
        )
        self.split_density_spin.setToolTip(
            "Auto-split aggressiveness.\n"
            "Higher values create smaller, more pieces for better nesting."
        )
        density_layout.addWidget(self.split_density_spin)
        layout.addLayout(density_layout)

        self.prevent_thin_tabs_check = QtWidgets.QCheckBox("Prevent Super-Thin Tabs/Notches")
        self.prevent_thin_tabs_check.setChecked(
            True if not feature_obj else bool(getattr(feature_obj, "PreventThinTabs", True))
        )
        self.prevent_thin_tabs_check.setToolTip(
            "Skip very narrow finger tabs/notches that are hard to cut or assemble."
        )
        layout.addWidget(self.prevent_thin_tabs_check)

        min_tab_width_layout = QtWidgets.QHBoxLayout()
        min_tab_width_layout.addWidget(QtWidgets.QLabel("Min Tab Feature Width (mm):"))
        self.min_tab_feature_width_spin = QtWidgets.QDoubleSpinBox()
        self.min_tab_feature_width_spin.setRange(0.0, 10.0)
        self.min_tab_feature_width_spin.setSingleStep(0.1)
        self.min_tab_feature_width_spin.setDecimals(2)
        self.min_tab_feature_width_spin.setValue(
            0.8 if not feature_obj else float(getattr(feature_obj, "MinTabFeatureWidth", 0.8))
        )
        self.min_tab_feature_width_spin.setToolTip(
            "Minimum width of finger tabs/notches to keep when thin-tab guard is enabled."
        )
        min_tab_width_layout.addWidget(self.min_tab_feature_width_spin)
        layout.addLayout(min_tab_width_layout)

        threads_layout = QtWidgets.QHBoxLayout()
        threads_layout.addWidget(QtWidgets.QLabel("Planning Threads:"))
        self.planning_threads_spin = QtWidgets.QSpinBox()
        self.planning_threads_spin.setRange(0, 64)
        self.planning_threads_spin.setValue(
            0 if not feature_obj else int(getattr(feature_obj, "MaxPlanningThreads", 0))
        )
        self.planning_threads_spin.setToolTip(
            "Worker threads for split/stagger/peg planning.\n"
            "0 = auto (conservative cap for UI responsiveness)."
        )
        threads_layout.addWidget(self.planning_threads_spin)
        layout.addLayout(threads_layout)

        # Alignment pegs checkbox
        self.pegs_check = QtWidgets.QCheckBox("Generate Alignment Pegs")
        self.pegs_check.setChecked(True if not feature_obj else feature_obj.AlignmentPegs)
        layout.addWidget(self.pegs_check)

        # Generate all peg shapes checkbox
        self.all_pegs_check = QtWidgets.QCheckBox("Generate Individual Peg Shapes")
        self.all_pegs_check.setChecked(
            True if not feature_obj else feature_obj.GenerateAllPegs
        )
        self.all_pegs_check.setToolTip(
            "When checked, each peg is output as its own shape.\n"
            "When unchecked, one peg per size is shown labelled with the count."
        )
        layout.addWidget(self.all_pegs_check)

        # Min pegs per piece
        minpeg_layout = QtWidgets.QHBoxLayout()
        minpeg_layout.addWidget(QtWidgets.QLabel("Min Pegs Per Piece:"))
        self.minpeg_spin = QtWidgets.QSpinBox()
        self.minpeg_spin.setRange(1, 20)
        self.minpeg_spin.setValue(
            2 if not feature_obj else int(feature_obj.MinPegsPerPiece)
        )
        self.minpeg_spin.setToolTip("Minimum alignment peg holes per sub-panel piece")
        minpeg_layout.addWidget(self.minpeg_spin)
        layout.addLayout(minpeg_layout)

        peg_offset_layout = QtWidgets.QHBoxLayout()
        peg_offset_layout.addWidget(QtWidgets.QLabel("Peg Depth Offset (mm):"))
        self.peg_depth_offset_spin = QtWidgets.QDoubleSpinBox()
        self.peg_depth_offset_spin.setRange(0.0, 5.0)
        self.peg_depth_offset_spin.setSingleStep(0.05)
        self.peg_depth_offset_spin.setDecimals(2)
        self.peg_depth_offset_spin.setValue(
            0.25 if not feature_obj else float(getattr(feature_obj, "PegDepthOffset", 0.25))
        )
        self.peg_depth_offset_spin.setToolTip(
            "Shorten peg long axis by this amount so pegs do not protrude.\n"
            "Applied to generated peg pieces only (not peg holes)."
        )
        peg_offset_layout.addWidget(self.peg_depth_offset_spin)
        layout.addLayout(peg_offset_layout)

        peg_safe_layout = QtWidgets.QHBoxLayout()
        peg_safe_layout.addWidget(QtWidgets.QLabel("Peg Safe Boundary (mm):"))
        self.peg_safe_boundary_spin = QtWidgets.QDoubleSpinBox()
        self.peg_safe_boundary_spin.setRange(0.0, 10.0)
        self.peg_safe_boundary_spin.setSingleStep(0.1)
        self.peg_safe_boundary_spin.setDecimals(2)
        self.peg_safe_boundary_spin.setValue(
            0.75 if not feature_obj else float(getattr(feature_obj, "PegSafeBoundary", 0.75))
        )
        self.peg_safe_boundary_spin.setToolTip(
            "Minimum distance from each piece edge to peg-hole rectangle.\n"
            "Peg holes are skipped when this clearance cannot be maintained."
        )
        peg_safe_layout.addWidget(self.peg_safe_boundary_spin)
        layout.addLayout(peg_safe_layout)

        label_mode_layout = QtWidgets.QHBoxLayout()
        label_mode_layout.addWidget(QtWidgets.QLabel("Engrave Labels:"))
        self.label_mode_combo = QtWidgets.QComboBox()
        self.label_mode_combo.addItems(["Numbers", "Full Labels", "None"])
        if not feature_obj:
            label_mode_value = "Numbers"
        else:
            raw_mode = str(getattr(feature_obj, "EngraveLabelMode", "") or "")
            if raw_mode not in {"Numbers", "Full Labels", "None"}:
                if bool(getattr(feature_obj, "OverlapGuides", False)):
                    raw_mode = "Numbers"
                elif bool(getattr(feature_obj, "ShowLabels", True)):
                    raw_mode = "Full Labels"
                else:
                    raw_mode = "None"
            label_mode_value = raw_mode
        idx = self.label_mode_combo.findText(label_mode_value)
        self.label_mode_combo.setCurrentIndex(0 if idx < 0 else idx)
        self.label_mode_combo.setToolTip(
            "Numbers: compact engraved piece numbers (default).\n"
            "Full Labels: panel/layer/piece text.\n"
            "None: no engraved labels."
        )
        label_mode_layout.addWidget(self.label_mode_combo)
        layout.addLayout(label_mode_layout)

        # Number mirror compensation (for numeric label mode)
        self.number_mirror_check = QtWidgets.QCheckBox(
            "Mirror-Compensate Number Labels"
        )
        self.number_mirror_check.setChecked(
            True if not feature_obj else bool(
                getattr(feature_obj, "GuideNumberMirrorCompensation", True)
            )
        )
        self.number_mirror_check.setToolTip(
            "Flip numeric labels horizontally to counter mirrored imports."
        )
        layout.addWidget(self.number_mirror_check)

        number_mode_layout = QtWidgets.QHBoxLayout()
        number_mode_layout.addWidget(QtWidgets.QLabel("Number Placement:"))
        self.number_mode_combo = QtWidgets.QComboBox()
        self.number_mode_combo.addItems(["Fast", "Balanced", "Precise"])
        if not feature_obj:
            number_mode_value = "Fast"
        else:
            raw_number_mode = str(getattr(feature_obj, "NumberPlacementMode", "") or "")
            if raw_number_mode not in {"Fast", "Balanced", "Precise"}:
                raw_number_mode = "Fast"
            number_mode_value = raw_number_mode
        number_idx = self.number_mode_combo.findText(number_mode_value)
        self.number_mode_combo.setCurrentIndex(0 if number_idx < 0 else number_idx)
        self.number_mode_combo.setToolTip(
            "Fast: prioritizes generation speed.\n"
            "Balanced: moderate search for placement quality.\n"
            "Precise: slowest but strictest placement checks."
        )
        number_mode_layout.addWidget(self.number_mode_combo)
        layout.addLayout(number_mode_layout)

        self.preview_solids_check = QtWidgets.QCheckBox(
            "Assembly Preview Uses Full Solids (slower)"
        )
        self.preview_solids_check.setChecked(True)
        self.preview_solids_check.setEnabled(False)
        self.preview_solids_check.setToolTip(
            "Always on to prevent zero-depth artifacts.\n"
            "For speed, select only the source panels you want to preview."
        )
        layout.addWidget(self.preview_solids_check)

        # Effective area info
        eff_w = self.ew_spin.value() - 2 * self.margin_spin.value()
        eff_h = self.eh_spin.value() - 2 * self.margin_spin.value()
        self.info_label = QtWidgets.QLabel(
            f"Effective cutting area: {eff_w:.0f} x {eff_h:.0f} mm"
        )
        layout.addWidget(self.info_label)

        self.preview_button = QtWidgets.QPushButton("Update Preview")
        self.preview_button.setEnabled(bool(feature_obj))
        self.preview_button.setAutoDefault(False)
        self.preview_button.setDefault(False)
        self.preview_button.setFocusPolicy(QtCore.Qt.NoFocus)
        self.preview_button.setToolTip(
            "Apply current values and recompute to preview output.\n"
            "Use OK to commit; Cancel will revert previewed changes."
        )
        self.preview_button.clicked.connect(self._update_preview)
        layout.addWidget(self.preview_button)

        # Update info when values change
        self.ew_spin.valueChanged.connect(self._update_info)
        self.eh_spin.valueChanged.connect(self._update_info)
        self.margin_spin.valueChanged.connect(self._update_info)

        # Joint summary (if feature exists)
        if feature_obj and feature_obj.JointSummary:
            summary = QtWidgets.QLabel(f"Joints: {feature_obj.JointSummary}")
            summary.setWordWrap(True)
            layout.addWidget(summary)

        layout.addStretch()

    def _update_info(self):
        eff_w = self.ew_spin.value() - 2 * self.margin_spin.value()
        eff_h = self.eh_spin.value() - 2 * self.margin_spin.value()
        self.info_label.setText(
            f"Effective cutting area: {max(0, eff_w):.0f} x {max(0, eff_h):.0f} mm"
        )

    def _snapshot_feature_settings(self):
        """Capture current object settings for cancel/revert."""
        if not self.obj:
            return {}

        return {
            "MaterialThickness": float(self.obj.MaterialThickness),
            "EnvelopeWidth": float(self.obj.EnvelopeWidth),
            "EnvelopeHeight": float(self.obj.EnvelopeHeight),
            "EnvelopeMargin": float(self.obj.EnvelopeMargin),
            "KerfWidth": float(self.obj.KerfWidth),
            "PegKerfWidth": float(getattr(self.obj, "PegKerfWidth", 0.0)),
            "PieceGap": float(getattr(self.obj, "PieceGap", 2.0)),
            "NestingAggressiveness": max(
                0.0,
                min(1.0, float(getattr(self.obj, "NestingAggressiveness", 1.0))),
            ),
            "SplitDensity": float(getattr(self.obj, "SplitDensity", 1.15)),
            "MaxPlanningThreads": int(getattr(self.obj, "MaxPlanningThreads", 0)),
            "EngraveLabelMode": (
                str(getattr(self.obj, "EngraveLabelMode", "Numbers") or "Numbers")
                if str(getattr(self.obj, "EngraveLabelMode", "Numbers") or "Numbers")
                in {"Numbers", "Full Labels", "None"}
                else "Numbers"
            ),
            "NumberPlacementMode": (
                str(getattr(self.obj, "NumberPlacementMode", "Fast") or "Fast")
                if str(getattr(self.obj, "NumberPlacementMode", "Fast") or "Fast")
                in {"Fast", "Balanced", "Precise"}
                else "Fast"
            ),
            "GuideNumberMirrorCompensation": bool(
                getattr(self.obj, "GuideNumberMirrorCompensation", True)
            ),
            "ExportLayerPlates": bool(getattr(self.obj, "ExportLayerPlates", True)),
            "PreviewFullSolids": bool(getattr(self.obj, "PreviewFullSolids", True)),
            "AlignmentPegs": bool(self.obj.AlignmentPegs),
            "GenerateAllPegs": bool(self.obj.GenerateAllPegs),
            "MinPegsPerPiece": int(self.obj.MinPegsPerPiece),
            "PegDepthOffset": float(getattr(self.obj, "PegDepthOffset", 0.25)),
            "PegSafeBoundary": float(getattr(self.obj, "PegSafeBoundary", 0.75)),
            "PreventThinTabs": bool(getattr(self.obj, "PreventThinTabs", True)),
            "MinTabFeatureWidth": float(getattr(self.obj, "MinTabFeatureWidth", 0.8)),
        }

    def _collect_form_settings(self):
        """Read current UI values into a settings dict."""
        return {
            "MaterialThickness": self.mat_spin.value(),
            "EnvelopeWidth": self.ew_spin.value(),
            "EnvelopeHeight": self.eh_spin.value(),
            "EnvelopeMargin": self.margin_spin.value(),
            "KerfWidth": self.kerf_spin.value(),
            "PegKerfWidth": self.peg_kerf_spin.value(),
            "PieceGap": self.gap_spin.value(),
            "NestingAggressiveness": (
                max(0.0, min(100.0, self.nesting_aggressiveness_spin.value())) / 100.0
            ),
            "SplitDensity": self.split_density_spin.value(),
            "MaxPlanningThreads": self.planning_threads_spin.value(),
            "EngraveLabelMode": self.label_mode_combo.currentText(),
            "NumberPlacementMode": self.number_mode_combo.currentText(),
            "GuideNumberMirrorCompensation": self.number_mirror_check.isChecked(),
            "ExportLayerPlates": (
                bool(getattr(self.obj, "ExportLayerPlates", True))
                if self.obj else True
            ),
            "PreviewFullSolids": True,
            "AlignmentPegs": self.pegs_check.isChecked(),
            "GenerateAllPegs": self.all_pegs_check.isChecked(),
            "MinPegsPerPiece": self.minpeg_spin.value(),
            "PegDepthOffset": self.peg_depth_offset_spin.value(),
            "PegSafeBoundary": self.peg_safe_boundary_spin.value(),
            "PreventThinTabs": self.prevent_thin_tabs_check.isChecked(),
            "MinTabFeatureWidth": self.min_tab_feature_width_spin.value(),
        }

    @staticmethod
    def _setting_values_equal(left, right):
        """Return True when two setting values should be treated as equal."""
        if isinstance(left, bool) or isinstance(right, bool):
            return bool(left) == bool(right)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            return abs(float(left) - float(right)) <= 1e-6
        return str(left) == str(right)

    def _settings_equal(self, current_settings, requested_settings):
        """Return True when current and requested settings are equivalent."""
        if not isinstance(current_settings, dict) or not isinstance(requested_settings, dict):
            return False
        all_keys = set(current_settings.keys()) | set(requested_settings.keys())
        for key in all_keys:
            if not self._setting_values_equal(
                current_settings.get(key),
                requested_settings.get(key),
            ):
                return False
        return True

    def _ensure_optional_properties(self):
        """Backfill newer properties for legacy documents."""
        if not hasattr(self.obj, "PieceGap"):
            self.obj.addProperty(
                "App::PropertyLength", "PieceGap", "Output Layout",
                "Minimum gap between separate output pieces in layout (mm)"
            ).PieceGap = 2.0
        if not hasattr(self.obj, "PegKerfWidth"):
            self.obj.addProperty(
                "App::PropertyLength", "PegKerfWidth", "Kerf",
                "Kerf width override for alignment pegs/peg holes (0 = use KerfWidth)"
            ).PegKerfWidth = 0.0
        if not hasattr(self.obj, "PegDepthOffset"):
            self.obj.addProperty(
                "App::PropertyLength", "PegDepthOffset", "Pegs",
                "Shorten peg depth axis to avoid protruding past panel faces (mm)"
            ).PegDepthOffset = 0.25
        if not hasattr(self.obj, "PegSafeBoundary"):
            self.obj.addProperty(
                "App::PropertyLength", "PegSafeBoundary", "Pegs",
                "Minimum boundary margin from piece edges to peg-hole rectangle (mm)"
            ).PegSafeBoundary = 0.75
        if not hasattr(self.obj, "SplitDensity"):
            self.obj.addProperty(
                "App::PropertyFloat", "SplitDensity", "Splitting",
                "Auto-split aggressiveness (>1 creates smaller, more pieces)"
            ).SplitDensity = 1.15
        if not hasattr(self.obj, "MaxPlanningThreads"):
            self.obj.addProperty(
                "App::PropertyInteger", "MaxPlanningThreads", "Performance",
                "Maximum worker threads for panel planning (0 = auto)"
            ).MaxPlanningThreads = 0
        if not hasattr(self.obj, "OverlapGuides"):
            self.obj.addProperty(
                "App::PropertyBool", "OverlapGuides", "Labels",
                "Draw overlapping-layer guide outlines instead of pegs+labels"
            ).OverlapGuides = False
        if not hasattr(self.obj, "EngraveLabelMode"):
            self.obj.addProperty(
                "App::PropertyEnumeration", "EngraveLabelMode", "Labels",
                "Engraved label style: numbers or full text"
            ).EngraveLabelMode = ["Numbers", "Full Labels", "None"]
            if bool(getattr(self.obj, "OverlapGuides", False)):
                self.obj.EngraveLabelMode = "Numbers"
            elif bool(getattr(self.obj, "ShowLabels", True)):
                self.obj.EngraveLabelMode = "Full Labels"
            else:
                self.obj.EngraveLabelMode = "None"
        if not hasattr(self.obj, "GuideNumberMirrorCompensation"):
            self.obj.addProperty(
                "App::PropertyBool", "GuideNumberMirrorCompensation", "Labels",
                "Mirror overlap-guide numbers horizontally to counter mirrored imports"
            ).GuideNumberMirrorCompensation = True
        if not hasattr(self.obj, "NumberPlacementMode"):
            self.obj.addProperty(
                "App::PropertyEnumeration", "NumberPlacementMode", "Labels",
                "Numeric label placement quality/speed tradeoff"
            ).NumberPlacementMode = ["Fast", "Balanced", "Precise"]
            self.obj.NumberPlacementMode = "Fast"
        if not hasattr(self.obj, "ExportLayerPlates"):
            self.obj.addProperty(
                "App::PropertyBool", "ExportLayerPlates", "Output Layout",
                "Export per-layer plate SVGs sized to the cutting envelope"
            ).ExportLayerPlates = True
        if not hasattr(self.obj, "NestingAggressiveness"):
            self.obj.addProperty(
                "App::PropertyFloat", "NestingAggressiveness", "Output Layout",
                "0 = keep panels separate on plates, 1 = aggressively mix panels while nesting"
            ).NestingAggressiveness = 1.0
        if not hasattr(self.obj, "PreviewFullSolids"):
            self.obj.addProperty(
                "App::PropertyBool", "PreviewFullSolids", "Preview",
                "Assembly preview builds full-thickness solids (slower)"
            ).PreviewFullSolids = True
        if not hasattr(self.obj, "PreventThinTabs"):
            self.obj.addProperty(
                "App::PropertyBool", "PreventThinTabs", "Joints",
                "Skip very narrow finger tabs/notches that are hard to cut reliably"
            ).PreventThinTabs = True
        if not hasattr(self.obj, "MinTabFeatureWidth"):
            self.obj.addProperty(
                "App::PropertyLength", "MinTabFeatureWidth", "Joints",
                "Minimum finger-tab/notch width to keep when thin-tab guard is enabled (mm)"
            ).MinTabFeatureWidth = 0.8

    def _apply_settings_to_object(self, settings):
        """Apply settings dict to the LaserLap feature object."""
        self.obj.MaterialThickness = settings["MaterialThickness"]
        self.obj.EnvelopeWidth = settings["EnvelopeWidth"]
        self.obj.EnvelopeHeight = settings["EnvelopeHeight"]
        self.obj.EnvelopeMargin = settings["EnvelopeMargin"]
        self.obj.KerfWidth = settings["KerfWidth"]
        self.obj.PegKerfWidth = settings["PegKerfWidth"]
        self.obj.PieceGap = settings["PieceGap"]
        self.obj.NestingAggressiveness = max(
            0.0, min(1.0, float(settings.get("NestingAggressiveness", 1.0)))
        )
        self.obj.SplitDensity = settings["SplitDensity"]
        self.obj.MaxPlanningThreads = settings["MaxPlanningThreads"]
        self.obj.EngraveLabelMode = settings["EngraveLabelMode"]
        self.obj.NumberPlacementMode = settings["NumberPlacementMode"]
        # Keep legacy flags coherent for older documents/tools.
        self.obj.OverlapGuides = False
        self.obj.ShowLabels = (settings["EngraveLabelMode"] == "Full Labels")
        self.obj.GuideNumberMirrorCompensation = settings["GuideNumberMirrorCompensation"]
        self.obj.ExportLayerPlates = settings["ExportLayerPlates"]
        self.obj.PreviewFullSolids = settings["PreviewFullSolids"]
        self.obj.AlignmentPegs = settings["AlignmentPegs"]
        self.obj.GenerateAllPegs = settings["GenerateAllPegs"]
        self.obj.MinPegsPerPiece = settings["MinPegsPerPiece"]
        self.obj.PegDepthOffset = settings["PegDepthOffset"]
        self.obj.PegSafeBoundary = settings["PegSafeBoundary"]
        self.obj.PreventThinTabs = settings["PreventThinTabs"]
        self.obj.MinTabFeatureWidth = settings["MinTabFeatureWidth"]

    def _update_preview(self):
        """Apply current settings and recompute without committing."""
        if not self.obj or not FreeCAD.ActiveDocument:
            return

        try:
            self._ensure_optional_properties()
            requested_settings = self._collect_form_settings()
            if self._settings_equal(
                self._snapshot_feature_settings(),
                requested_settings,
            ):
                FreeCAD.Console.PrintMessage("LaserLap: Preview already up to date\n")
                return
            self._apply_settings_to_object(requested_settings)
            FreeCAD.ActiveDocument.recompute()
            self._preview_applied = True
            FreeCAD.Console.PrintMessage("LaserLap: Preview updated\n")
        except Exception:
            _report_exception_with_traceback("Preview update failed")

    def accept(self):
        """Apply settings and recompute."""
        if self.obj:
            doc = FreeCAD.ActiveDocument
            opened_tx = False
            try:
                self._ensure_optional_properties()
                requested_settings = self._collect_form_settings()
                if self._settings_equal(
                    self._snapshot_feature_settings(),
                    requested_settings,
                ):
                    FreeCAD.Console.PrintMessage(
                        "LaserLap: Settings unchanged; skipped recompute\n"
                    )
                else:
                    if doc:
                        doc.openTransaction("Configure LaserLap")
                        opened_tx = True
                    self._apply_settings_to_object(requested_settings)
                    if doc:
                        doc.recompute()
                        doc.commitTransaction()
                        opened_tx = False
            except Exception:
                if doc and opened_tx:
                    try:
                        doc.abortTransaction()
                    except Exception:
                        pass
                _report_exception_with_traceback("Apply settings failed")
                return
            self._preview_applied = False

        FreeCADGui.Control.closeDialog()

    def reject(self):
        if self.obj and self._preview_applied and self._initial_settings:
            doc = FreeCAD.ActiveDocument
            if doc:
                doc.openTransaction("Revert LaserLap Preview")
            self._ensure_optional_properties()
            self._apply_settings_to_object(self._initial_settings)
            if doc:
                doc.recompute()
                doc.commitTransaction()
        FreeCADGui.Control.closeDialog()


# ---------------------------------------------------------------------------
# Register commands
# ---------------------------------------------------------------------------


FreeCADGui.addCommand("LaserLap_Create", LaserLap_Create())
FreeCADGui.addCommand("LaserLap_EditSplits", LaserLap_EditSplits())
FreeCADGui.addCommand("LaserLap_Preview", LaserLap_Preview())
FreeCADGui.addCommand("LaserLap_ExportDXF", LaserLap_ExportDXF())
FreeCADGui.addCommand("LaserLap_ExportSVG", LaserLap_ExportSVG())
