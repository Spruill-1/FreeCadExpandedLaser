# SPDX-License-Identifier: LGPL-2.1-or-later
# LaserLap - Double-Layer Interlocking Panel Add-on for FreeCAD
# GUI initialization

import os
import sys
import FreeCAD
import FreeCADGui


class LaserLapWorkbench(FreeCADGui.Workbench):
    """Double-layer interlocking panel workbench for laser cutting."""

    MenuText = "LaserLap"
    ToolTip = (
        "Generate double-layer interlocking panels for laser cutting. "
        "Supports puzzle joints, bricklaying corners, T-joints, cross-laps, "
        "alignment pegs, kerf compensation, and engraved labels."
    )

    def __init__(self):
        # Resolve our addon directory at instance creation time,
        # avoiding module-level variables which don't survive exec()+class scope.
        addon_dir = None
        for p in sys.path:
            candidate = os.path.join(p, "Resources", "icons", "LaserLapWorkbench.svg")
            if os.path.isfile(candidate):
                addon_dir = p
                break
        if addon_dir is None:
            addon_dir = os.path.join(
                FreeCAD.getUserAppDataDir(), "Mod", "LaserLap"
            )
        self.Icon = os.path.join(
            addon_dir, "Resources", "icons", "LaserLapWorkbench.svg"
        )

    def Initialize(self):
        """Called when the workbench is first activated."""
        import laserlap_commands

        self.appendToolbar(
            "LaserLap",
            [
                "LaserLap_Create",
                "LaserLap_EditSplits",
                "LaserLap_Preview",
                "LaserLap_ExportDXF",
                "LaserLap_ExportSVG",
            ],
        )
        self.appendMenu(
            ["&LaserLap"],
            [
                "LaserLap_Create",
                "LaserLap_EditSplits",
                "LaserLap_Preview",
                "Separator",
                "LaserLap_ExportDXF",
                "LaserLap_ExportSVG",
            ],
        )
        FreeCAD.Console.PrintMessage("LaserLap workbench loaded\n")

    def Activated(self):
        pass

    def Deactivated(self):
        pass

    def GetClassName(self):
        return "Gui::PythonWorkbench"


FreeCADGui.addWorkbench(LaserLapWorkbench())
