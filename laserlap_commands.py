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

import FreeCAD
import FreeCADGui
import Part


ICON_DIR = os.path.join(os.path.dirname(__file__), "Resources", "icons")


# ---------------------------------------------------------------------------
# Create command
# ---------------------------------------------------------------------------


class LaserLap_Create:
    """Create a LaserLap feature from selected flat bodies."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICON_DIR, "LaserLapWorkbench.svg"),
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

        FreeCAD.ActiveDocument.openTransaction("Create LaserLap")
        obj = makeLaserLap(sources)
        FreeCAD.ActiveDocument.commitTransaction()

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
            "Pixmap": os.path.join(ICON_DIR, "LaserLapWorkbench.svg"),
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
    """Show 3D exploded preview of the multi-layer assembly."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICON_DIR, "LaserLapWorkbench.svg"),
            "MenuText": "Preview Assembly",
            "ToolTip": (
                "Show exploded 3D preview with color-coded layers "
                "(Layer A = blue, Layer B = orange, joints = green)"
            ),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        doc = FreeCAD.ActiveDocument

        # Find all LaserLap output objects
        cut_objects = [
            o for o in doc.Objects
            if o.Label.startswith("LL_") and not o.Label.endswith("_Label")
            and "Peg" not in o.Label
        ]

        if not cut_objects:
            FreeCAD.Console.PrintWarning(
                "LaserLap: No output pieces found. Run Create first.\n"
            )
            return

        # Color-code by layer
        for obj in cut_objects:
            if not hasattr(obj, "ViewObject"):
                continue
            label = obj.Label
            try:
                if "-L1" in label or "-L1-" in label:
                    obj.ViewObject.ShapeColor = (0.29, 0.56, 0.85)  # Blue
                elif "-L2" in label or "-L2-" in label:
                    obj.ViewObject.ShapeColor = (0.91, 0.58, 0.23)  # Orange
                elif "-L3" in label or "-L3-" in label:
                    obj.ViewObject.ShapeColor = (0.35, 0.76, 0.35)  # Green
                else:
                    obj.ViewObject.ShapeColor = (0.7, 0.7, 0.7)  # Gray
                obj.ViewObject.Transparency = 30
            except Exception:
                pass

        FreeCADGui.SendMsgToActiveView("ViewFit")
        FreeCAD.Console.PrintMessage("LaserLap: Preview updated\n")


# ---------------------------------------------------------------------------
# Export DXF command
# ---------------------------------------------------------------------------


class LaserLap_ExportDXF:
    """Export LaserLap output to DXF with separate Cut and Engrave layers."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICON_DIR, "LaserLapWorkbench.svg"),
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
            if o.Label.startswith("LL_") and not o.Label.endswith("_Label")
        ]
        engrave_objects = [
            o for o in doc.Objects
            if o.Label.startswith("LL_") and o.Label.endswith("_Label")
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
            _export_dxf(filename, cut_objects, engrave_objects)
            FreeCAD.Console.PrintMessage(
                f"LaserLap: Exported {len(cut_objects)} cut pieces + "
                f"{len(engrave_objects)} labels to {filename}\n"
            )
        except Exception as e:
            FreeCAD.Console.PrintError(f"LaserLap: DXF export failed: {e}\n")


# ---------------------------------------------------------------------------
# Export SVG command
# ---------------------------------------------------------------------------


class LaserLap_ExportSVG:
    """Export LaserLap output to SVG with color-coded cut/engrave."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICON_DIR, "LaserLapWorkbench.svg"),
            "MenuText": "Export SVG",
            "ToolTip": "Export panels to SVG with color-coded cut/engrave lines",
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        doc = FreeCAD.ActiveDocument

        cut_objects = [
            o for o in doc.Objects
            if o.Label.startswith("LL_") and not o.Label.endswith("_Label")
        ]
        engrave_objects = [
            o for o in doc.Objects
            if o.Label.startswith("LL_") and o.Label.endswith("_Label")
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

        # Get colors from the LaserLap feature if available
        cut_color = "#FF0000"
        engrave_color = "#0000FF"
        for o in doc.Objects:
            if hasattr(o, "CutColor"):
                cut_color = o.CutColor
                engrave_color = o.EngraveColor
                break

        try:
            _export_svg(filename, cut_objects, engrave_objects, cut_color, engrave_color)
            FreeCAD.Console.PrintMessage(
                f"LaserLap: Exported {len(cut_objects)} cut pieces + "
                f"{len(engrave_objects)} labels to {filename}\n"
            )
        except Exception as e:
            FreeCAD.Console.PrintError(f"LaserLap: SVG export failed: {e}\n")


# ---------------------------------------------------------------------------
# Export implementations
# ---------------------------------------------------------------------------


def _export_dxf(filename, cut_objects, engrave_objects):
    """
    Export to DXF with separate layers for cut and engrave geometry.

    Uses FreeCAD's importDXF module for the actual writing.
    """
    import importDXF

    # Export all objects together — importDXF handles the geometry
    all_objects = cut_objects + engrave_objects
    importDXF.export(all_objects, filename)

    # Note: For true layer separation, a custom DXF writer would be needed.
    # The importDXF module writes all objects to the same layer.
    # Post-processing or a custom exporter could separate them by label suffix.
    FreeCAD.Console.PrintMessage(
        "LaserLap: Note — for separate Cut/Engrave layers in DXF, "
        "consider post-processing with a DXF library or using SVG export.\n"
    )


def _export_svg(filename, cut_objects, engrave_objects, cut_color, engrave_color):
    """
    Export to SVG with color-coded groups for cut and engrave.

    Generates SVG directly for full control over colors and grouping.
    """
    # Compute overall bounding box
    all_shapes = []
    for obj in cut_objects + engrave_objects:
        if hasattr(obj, "Shape"):
            all_shapes.append(obj.Shape)

    if not all_shapes:
        return

    compound = Part.Compound(all_shapes)
    bb = compound.BoundBox

    margin = 5  # mm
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
        svg_lines.extend(_shape_to_svg_paths(obj.Shape, "    "))
    svg_lines.append("  </g>")

    # Engrave group
    if engrave_objects:
        svg_lines.append(
            f'  <g id="engrave" stroke="{engrave_color}" fill="none" stroke-width="0.1">'
        )
        for obj in engrave_objects:
            svg_lines.extend(_shape_to_svg_paths(obj.Shape, "    "))
        svg_lines.append("  </g>")

    svg_lines.append("</svg>")

    with open(filename, "w") as f:
        f.write("\n".join(svg_lines))


def _shape_to_svg_paths(shape, indent=""):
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
                # Convert arc to SVG arc
                radius = edge.Curve.Radius
                # Sample midpoint to determine arc direction
                mid_param = (edge.ParameterRange[0] + edge.ParameterRange[1]) / 2
                mid = edge.valueAt(mid_param)

                # Determine sweep direction
                cross = (
                    (mid.x - start.x) * (end.y - start.y)
                    - (mid.y - start.y) * (end.x - start.x)
                )
                sweep = 1 if cross > 0 else 0
                large = 0  # Assume small arc

                d_parts.append(
                    f"A {radius:.4f},{radius:.4f} 0 {large},{sweep} "
                    f"{end.x:.4f},{end.y:.4f}"
                )
            else:
                # BSpline/Bezier — sample and use line segments
                params = edge.ParameterRange
                n = max(8, int(abs(params[1] - params[0]) * 4))
                for i in range(1, n + 1):
                    t = params[0] + (params[1] - params[0]) * i / n
                    pt = edge.valueAt(t)
                    d_parts.append(f"L {pt.x:.4f},{pt.y:.4f}")

        if d_parts:
            # Close path if wire is closed
            if wire.isClosed():
                d_parts.append("Z")
            d = " ".join(d_parts)
            paths.append(f'{indent}<path d="{d}"/>')

    # Handle loose edges (not in wires)
    if not shape.Wires and shape.Edges:
        for edge in shape.Edges:
            start = edge.Vertexes[0].Point
            end = edge.Vertexes[-1].Point
            d = f"M {start.x:.4f},{start.y:.4f} L {end.x:.4f},{end.y:.4f}"
            paths.append(f'{indent}<path d="{d}"/>')

    return paths


# ---------------------------------------------------------------------------
# Task Panel (basic)
# ---------------------------------------------------------------------------


class LaserLapTaskPanel:
    """Basic task panel for LaserLap configuration."""

    def __init__(self, feature_obj=None):
        self.obj = feature_obj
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

        # Labels checkbox
        self.labels_check = QtWidgets.QCheckBox("Generate Engraved Labels")
        self.labels_check.setChecked(True if not feature_obj else feature_obj.ShowLabels)
        layout.addWidget(self.labels_check)

        # Effective area info
        eff_w = self.ew_spin.value() - 2 * self.margin_spin.value()
        eff_h = self.eh_spin.value() - 2 * self.margin_spin.value()
        self.info_label = QtWidgets.QLabel(
            f"Effective cutting area: {eff_w:.0f} x {eff_h:.0f} mm"
        )
        layout.addWidget(self.info_label)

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

    def accept(self):
        """Apply settings and recompute."""
        if self.obj:
            FreeCAD.ActiveDocument.openTransaction("Configure LaserLap")
            self.obj.MaterialThickness = self.mat_spin.value()
            self.obj.EnvelopeWidth = self.ew_spin.value()
            self.obj.EnvelopeHeight = self.eh_spin.value()
            self.obj.EnvelopeMargin = self.margin_spin.value()
            self.obj.KerfWidth = self.kerf_spin.value()
            self.obj.AlignmentPegs = self.pegs_check.isChecked()
            self.obj.GenerateAllPegs = self.all_pegs_check.isChecked()
            self.obj.MinPegsPerPiece = self.minpeg_spin.value()
            self.obj.ShowLabels = self.labels_check.isChecked()
            FreeCAD.ActiveDocument.recompute()
            FreeCAD.ActiveDocument.commitTransaction()

        FreeCADGui.Control.closeDialog()

    def reject(self):
        FreeCADGui.Control.closeDialog()


# ---------------------------------------------------------------------------
# Register commands
# ---------------------------------------------------------------------------


FreeCADGui.addCommand("LaserLap_Create", LaserLap_Create())
FreeCADGui.addCommand("LaserLap_EditSplits", LaserLap_EditSplits())
FreeCADGui.addCommand("LaserLap_Preview", LaserLap_Preview())
FreeCADGui.addCommand("LaserLap_ExportDXF", LaserLap_ExportDXF())
FreeCADGui.addCommand("LaserLap_ExportSVG", LaserLap_ExportSVG())
