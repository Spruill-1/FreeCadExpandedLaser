#!/usr/bin/env python3
"""
LaserLap Worked Example — Scripted Demo
=========================================
This script demonstrates the full LaserLap pipeline via FreeCADCmd.

It creates a simple open-top box from 4 flat wall panels (3 mm plywood),
processes them through LaserLap to produce interlocking multi-layer
laser cut outlines, and exports to SVG.

Run with:
    /path/to/FreeCADCmd  demo_walkthrough.py
"""

import os
import sys

import FreeCAD
import Part

# --- Step 1: Create a new document -------------------------------------------
print("\n=== STEP 1: Create FreeCAD document ===")
doc = FreeCAD.newDocument("LaserLapDemo")
print(f"  Created document: {doc.Name}")

# --- Step 2: Build four wall panels in 3D ------------------------------------
print("\n=== STEP 2: Build four 3 mm-thick wall panels (open-top box 100×80×60) ===")
THICK = 3.0  # material thickness per layer (mm)
LAYERS = 2   # each wall is 6 mm total  → 2 layers of 3 mm

# Panel dimensions (width × height × thickness)
# Front wall:  100 wide × 60 tall × 6 deep
front = doc.addObject("Part::Box", "Front")
front.Length = 100
front.Width  = THICK * LAYERS   # 6 mm total
front.Height = 60
front.Placement.Base = FreeCAD.Vector(0, 0, 0)

# Back wall:   100 wide × 60 tall × 6 deep
back = doc.addObject("Part::Box", "Back")
back.Length = 100
back.Width  = THICK * LAYERS
back.Height = 60
back.Placement.Base = FreeCAD.Vector(0, 80 - THICK * LAYERS, 0)

# Left wall:   80 wide × 60 tall × 6 deep  (overlaps front/back at corners)
left = doc.addObject("Part::Box", "Left")
left.Length = THICK * LAYERS
left.Width  = 80
left.Height = 60
left.Placement.Base = FreeCAD.Vector(0, 0, 0)

# Right wall:  80 wide × 60 tall × 6 deep
right = doc.addObject("Part::Box", "Right")
right.Length = THICK * LAYERS
right.Width  = 80
right.Height = 60
right.Placement.Base = FreeCAD.Vector(100 - THICK * LAYERS, 0, 0)

doc.recompute()
print(f"  Front: {front.Shape.Volume:.0f} mm³  ({front.Length}×{front.Width}×{front.Height})")
print(f"  Back:  {back.Shape.Volume:.0f} mm³")
print(f"  Left:  {left.Shape.Volume:.0f} mm³")
print(f"  Right: {right.Shape.Volume:.0f} mm³")

# --- Step 3: Create the LaserLap feature -------------------------------------
print("\n=== STEP 3: Create LaserLap parametric feature ===")
from laserlap_feature import LaserLapFeature, makeLaserLap

ll = makeLaserLap(sources=[front, back, left, right])
print(f"  Feature created: {ll.Label}")
print(f"  Sources: {[s.Label for s in ll.Sources]}")

# --- Step 4: Configure parameters --------------------------------------------
print("\n=== STEP 4: Configure parameters ===")
ll.MaterialThickness = THICK
ll.EnvelopeWidth  = 400          # generous laser bed
ll.EnvelopeHeight = 400
ll.KerfWidth      = 0.15         # typical CO₂ kerf
ll.TabWidth       = 10
ll.TabHeight      = 5
ll.NeckWidth      = 6
ll.JointClearance = 0.1
ll.AlignmentPegs  = True
ll.PegSpacing     = 50
ll.ShowLabels     = True
ll.LabelHeight    = 4
print(f"  Material thickness: {ll.MaterialThickness} mm")
print(f"  Kerf width:         {ll.KerfWidth} mm")
print(f"  Envelope:           {ll.EnvelopeWidth} × {ll.EnvelopeHeight} mm")

# --- Step 5: Recompute to run the pipeline ------------------------------------
print("\n=== STEP 5: Recompute (runs full pipeline) ===")
doc.recompute()

# --- Step 6: Inspect results --------------------------------------------------
print("\n=== STEP 6: Inspect results ===")
print(f"  Total pieces: {ll.TotalPieces}")
print(f"  Total pegs:   {ll.TotalPegs}")
print(f"  Joint summary: {ll.JointSummary}")

# List all output objects
ll_objects = [o for o in doc.Objects if o.Label.startswith("LL_")]
print(f"\n  Output objects ({len(ll_objects)}):")
for o in ll_objects:
    bb = o.Shape.BoundBox
    kind = "engrave" if o.Label.endswith("_Label") else "cut"
    print(f"    {o.Label:30s}  [{kind:7s}]  "
          f"bbox {bb.XLength:.1f} × {bb.YLength:.1f} mm")

# --- Step 7: Export to SVG ----------------------------------------------------
print("\n=== STEP 7: Export to SVG ===")
output_dir = os.path.dirname(os.path.abspath(__file__))
svg_path = os.path.join(output_dir, "demo_output.svg")

from laserlap_export import export as ll_export
ll_export(ll_objects, svg_path)
print(f"  SVG written to: {svg_path}")

if os.path.exists(svg_path):
    size = os.path.getsize(svg_path)
    print(f"  File size: {size:,} bytes")

# --- Step 8: Save FreeCAD file ------------------------------------------------
print("\n=== STEP 8: Save project ===")
fcstd_path = os.path.join(output_dir, "demo_box.FCStd")
doc.saveAs(fcstd_path)
print(f"  Project saved to: {fcstd_path}")

print("\n=== DEMO COMPLETE ===")
print("You can now open demo_box.FCStd in FreeCAD GUI to see the result.")
print("The SVG file demo_output.svg can be sent directly to a laser cutter.")
