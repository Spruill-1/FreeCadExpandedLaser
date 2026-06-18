# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_panel_splitter.py — Tests for panel_splitter module.
"""

import math

import FreeCAD
import Part
import pytest

from panel_splitter import (
    CuttingEnvelope,
    SplitLine,
    compute_splits,
    split_panel_face,
)


class TestCuttingEnvelope:
    """Tests for CuttingEnvelope."""

    def test_effective_dimensions(self):
        env = CuttingEnvelope(width=300, height=200, margin=10)
        assert env.effective_width == 280
        assert env.effective_height == 180

    def test_zero_margin(self):
        env = CuttingEnvelope(width=300, height=200, margin=0)
        assert env.effective_width == 300
        assert env.effective_height == 200

    def test_minimum_effective(self):
        """Very large margin should clamp effective to 1.0."""
        env = CuttingEnvelope(width=10, height=10, margin=10)
        assert env.effective_width == 1.0
        assert env.effective_height == 1.0


class TestComputeSplits:
    """Tests for compute_splits()."""

    def test_no_split_needed(self):
        """Panel fits in envelope → no splits."""
        env = CuttingEnvelope(width=300, height=300, margin=5)
        splits = compute_splits(200, 200, env)
        assert len(splits) == 0

    def test_one_x_split(self):
        """Panel wider than envelope → at least one x-split."""
        env = CuttingEnvelope(width=300, height=300, margin=5)
        # 600mm wide panel needs to be split
        splits = compute_splits(600, 200, env)
        x_splits = [s for s in splits if s.axis == "x"]
        assert len(x_splits) >= 1

    def test_one_y_split(self):
        """Panel taller than envelope → at least one y-split."""
        env = CuttingEnvelope(width=300, height=300, margin=5)
        splits = compute_splits(200, 600, env)
        y_splits = [s for s in splits if s.axis == "y"]
        assert len(y_splits) >= 1

    def test_both_axes_split(self):
        """Panel oversize in both axes → splits in both."""
        env = CuttingEnvelope(width=300, height=300, margin=5)
        splits = compute_splits(600, 600, env)
        x_splits = [s for s in splits if s.axis == "x"]
        y_splits = [s for s in splits if s.axis == "y"]
        assert len(x_splits) >= 1
        assert len(y_splits) >= 1

    def test_split_positions_within_panel(self):
        """All split positions should be within panel dimensions."""
        env = CuttingEnvelope(width=300, height=300, margin=5)
        splits = compute_splits(800, 400, env)
        for s in splits:
            if s.axis == "x":
                assert 0 < s.position < 800
            else:
                assert 0 < s.position < 400

    def test_split_density_increases_split_count(self):
        """Higher split density should yield more split lines."""
        env = CuttingEnvelope(width=300, height=300, margin=5)
        base = compute_splits(600, 200, env, split_density=1.0)
        dense = compute_splits(600, 200, env, split_density=1.6)
        base_x = [s for s in base if s.axis == "x"]
        dense_x = [s for s in dense if s.axis == "x"]
        assert len(dense_x) > len(base_x)

    def test_split_density_scales_total_grid_not_per_axis_squared(self):
        """Density should scale total grid size without axis-by-axis blow-up."""
        env = CuttingEnvelope(width=300, height=300, margin=5)
        density = 1.35
        base = compute_splits(
            900, 450, env,
            layer_count=3,
            joint_allowance=2.0,
            split_density=1.0,
        )
        dense = compute_splits(
            900, 450, env,
            layer_count=3,
            joint_allowance=2.0,
            split_density=density,
        )

        def _grid_piece_count(splits):
            x = 1 + len([s for s in splits if s.axis == "x"])
            y = 1 + len([s for s in splits if s.axis == "y"])
            return x * y

        base_count = _grid_piece_count(base)
        dense_count = _grid_piece_count(dense)
        target = math.ceil(base_count * density)

        assert dense_count >= target
        # Allow moderate overshoot due integer piece counts while still
        # preventing density^2 escalation.
        assert dense_count <= math.ceil(target * 1.25)


class TestSplitPanelFace:
    """Tests for split_panel_face()."""

    def _make_rect_face(self, w, h):
        wire = Part.makePolygon([
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(w, 0, 0),
            FreeCAD.Vector(w, h, 0),
            FreeCAD.Vector(0, h, 0),
            FreeCAD.Vector(0, 0, 0),
        ])
        return Part.Face(wire)

    def test_no_splits_returns_whole(self):
        """No splits should return a single sub-panel."""
        face = self._make_rect_face(100, 50)
        subs = split_panel_face(face, [], 100, 50)
        assert len(subs) == 1
        assert subs[0].piece_letter == "A"

    def test_one_x_split_gives_two_pieces(self):
        """One x-split should give 2 pieces."""
        face = self._make_rect_face(200, 100)
        splits = [SplitLine(position=100, axis="x")]
        subs = split_panel_face(face, splits, 200, 100)
        assert len(subs) == 2

    def test_pieces_cover_full_area(self):
        """Sum of piece areas should equal original panel area."""
        face = self._make_rect_face(300, 100)
        splits = [SplitLine(position=100, axis="x"), SplitLine(position=200, axis="x")]
        subs = split_panel_face(face, splits, 300, 100)

        total_area = sum(sp.face.Area for sp in subs)
        assert abs(total_area - face.Area) < 1.0

    def test_piece_letters_sequential(self):
        """Sub-panels should have sequential letters: A, B, C..."""
        face = self._make_rect_face(300, 100)
        splits = [SplitLine(position=100, axis="x"), SplitLine(position=200, axis="x")]
        subs = split_panel_face(face, splits, 300, 100)

        letters = [sp.piece_letter for sp in subs]
        assert letters == ["A", "B", "C"]

    def test_split_edges_tracked(self):
        """Sub-panels at split boundaries should have split_edges populated."""
        face = self._make_rect_face(200, 100)
        splits = [SplitLine(position=100, axis="x")]
        subs = split_panel_face(face, splits, 200, 100)

        # First piece has a right split edge, second has a left split edge
        assert any(len(sp.split_edges) > 0 for sp in subs)

    def test_grid_split(self):
        """Splitting both axes should produce a grid of pieces."""
        face = self._make_rect_face(200, 200)
        splits = [
            SplitLine(position=100, axis="x"),
            SplitLine(position=100, axis="y"),
        ]
        subs = split_panel_face(face, splits, 200, 200)
        assert len(subs) == 4  # 2x2 grid
