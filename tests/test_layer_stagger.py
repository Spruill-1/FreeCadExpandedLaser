# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_layer_stagger.py — Tests for layer_stagger module.
"""

import pytest

from panel_splitter import SplitLine
from layer_stagger import stagger_splits, stagger_all_layers, validate_stagger


class TestStaggerSplits:
    """Tests for stagger_splits()."""

    def test_layer_0_unchanged(self):
        """Layer 0 should return the base splits unmodified."""
        base = [SplitLine(position=100, axis="x")]
        result = stagger_splits(base, layer_count=2, layer_index=0,
                                 panel_width=200, panel_height=100)
        assert len(result) == 1
        assert result[0].position == 100

    def test_layer_1_offset(self):
        """Layer 1 of a 2-layer panel should have shifted splits."""
        base = [SplitLine(position=100, axis="x")]
        result = stagger_splits(base, layer_count=2, layer_index=1,
                                 panel_width=200, panel_height=100)
        assert len(result) == 1
        assert result[0].position != 100  # Should be shifted

    def test_single_layer_no_stagger(self):
        """Single layer should return base splits unchanged."""
        base = [SplitLine(position=150, axis="x")]
        result = stagger_splits(base, layer_count=1, layer_index=0,
                                 panel_width=300, panel_height=100)
        assert len(result) == 1
        assert result[0].position == 150

    def test_three_layers_all_different(self):
        """Three layers should have three different split positions."""
        base = [SplitLine(position=150, axis="x")]
        positions = []
        for i in range(3):
            result = stagger_splits(base, layer_count=3, layer_index=i,
                                     panel_width=300, panel_height=100)
            if result:
                positions.append(result[0].position)

        # All positions should be distinct
        assert len(set(round(p, 1) for p in positions)) == len(positions)

    def test_empty_base_splits(self):
        """No base splits should return empty list."""
        result = stagger_splits([], layer_count=2, layer_index=1,
                                 panel_width=200, panel_height=100)
        assert result == []

    def test_panel_phase_changes_layer0_positions(self):
        """Per-panel phase should decorrelate layer-0 seam positions."""
        base = [SplitLine(position=100, axis="x")]
        no_phase = stagger_splits(
            base, layer_count=2, layer_index=0,
            panel_width=200, panel_height=100,
            panel_phase=0.0,
        )
        with_phase = stagger_splits(
            base, layer_count=2, layer_index=0,
            panel_width=200, panel_height=100,
            panel_phase=0.37,
        )

        assert len(no_phase) == 1
        assert len(with_phase) == 1
        assert no_phase[0].position != with_phase[0].position

    def test_panel_phase_is_deterministic(self):
        """Same panel phase should always produce the same split positions."""
        base = [SplitLine(position=100, axis="x")]
        a = stagger_splits(
            base, layer_count=3, layer_index=1,
            panel_width=240, panel_height=100,
            panel_phase=0.12345,
        )
        b = stagger_splits(
            base, layer_count=3, layer_index=1,
            panel_width=240, panel_height=100,
            panel_phase=0.12345,
        )

        assert len(a) == len(b)
        for sa, sb in zip(a, b):
            assert sa.axis == sb.axis
            assert sa.position == sb.position


class TestStaggerAllLayers:
    """Tests for stagger_all_layers()."""

    def test_returns_dict_for_all_layers(self):
        base = [SplitLine(position=100, axis="x")]
        result = stagger_all_layers(base, layer_count=3,
                                     panel_width=200, panel_height=100)
        assert set(result.keys()) == {0, 1, 2}

    def test_each_layer_has_splits(self):
        base = [SplitLine(position=100, axis="x")]
        result = stagger_all_layers(base, layer_count=2,
                                     panel_width=200, panel_height=100)
        for layer_idx, splits in result.items():
            assert len(splits) >= 1


class TestValidateStagger:
    """Tests for validate_stagger()."""

    def test_not_aligned_no_warnings(self):
        """Well-staggered splits should produce no warnings."""
        splits_by_layer = {
            0: [SplitLine(position=100, axis="x")],
            1: [SplitLine(position=150, axis="x")],
        }
        warnings = validate_stagger(splits_by_layer)
        assert len(warnings) == 0

    def test_aligned_gives_warning(self):
        """Aligned splits should produce a warning."""
        splits_by_layer = {
            0: [SplitLine(position=100, axis="x")],
            1: [SplitLine(position=100.5, axis="x")],  # Within tolerance
        }
        warnings = validate_stagger(splits_by_layer, tolerance=2.0)
        assert len(warnings) == 1

    def test_different_axes_no_warning(self):
        """Splits on different axes should not trigger alignment warnings."""
        splits_by_layer = {
            0: [SplitLine(position=100, axis="x")],
            1: [SplitLine(position=100, axis="y")],
        }
        warnings = validate_stagger(splits_by_layer)
        assert len(warnings) == 0
