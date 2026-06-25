# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_finger_joints.py — Tests for finger-joint thin-tab guarding.
"""

import FreeCAD
import Part

from finger_joints import apply_finger_joints_to_panel, compute_finger_positions
from joint_generator import JointParams


class TestThinTabGuard:
    """Thin-tab suppression should be optional and deterministic."""

    def test_default_behavior_keeps_short_edge_tab(self):
        params = JointParams(
            tab_width=10.0,
            tab_height=2.0,
            min_tabs=1,
        )

        positions = compute_finger_positions(2.0, params=params)
        assert len(positions) == 1
        width = float(positions[0][1] - positions[0][0])
        assert width < 1.0

    def test_guard_skips_tab_when_min_width_cannot_be_met(self):
        params = JointParams(
            tab_width=10.0,
            tab_height=2.0,
            min_tabs=1,
        )
        params.prevent_thin_tabs = True
        params.min_tab_width = 1.0

        positions = compute_finger_positions(2.0, params=params)
        assert positions == []

    def test_guard_reduces_count_to_meet_min_width(self):
        params = JointParams(
            tab_width=10.0,
            tab_height=5.0,
            min_tabs=1,
        )
        params.prevent_thin_tabs = True
        params.min_tab_width = 12.0

        positions = compute_finger_positions(100.0, params=params)
        assert len(positions) == 3
        assert min((b - a) for (a, b) in positions) >= 12.0 - 1e-6

    def test_guarded_knob_application_does_not_crash(self):
        base = Part.makePlane(50.0, 30.0)
        edge_start = FreeCAD.Vector(0, 0, 0)
        edge_end = FreeCAD.Vector(50, 0, 0)

        params = JointParams(
            tab_width=10.0,
            tab_height=3.0,
            min_tabs=1,
        )
        params.prevent_thin_tabs = True
        params.min_tab_width = 0.5

        result = apply_finger_joints_to_panel(
            base,
            edge_start,
            edge_end,
            side="knob",
            params=params,
        )

        assert result is not None
        assert float(result.Area) > float(base.Area)
