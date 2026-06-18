# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_finger_joints.py — Tests for finger-joint thin-tab guarding.
"""

from finger_joints import compute_finger_positions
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
