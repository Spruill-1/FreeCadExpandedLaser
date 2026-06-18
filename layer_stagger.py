# SPDX-License-Identifier: LGPL-2.1-or-later
"""
layer_stagger.py — Stagger split positions across layers.

For N-layer panels, each layer's split lines are offset by interval/N so
that no two layers ever have aligned seams. This ensures structural integrity
across the double/multi-layer wall.
"""

from typing import Dict, List, Tuple

import FreeCAD

from panel_splitter import SplitLine


def stagger_splits(base_splits, layer_count, layer_index, panel_width, panel_height,
                   exclusion_zones=None, min_piece_size=20.0,
                   panel_phase=0.0):
    """
    Compute staggered split positions for a specific layer.

    Takes the base splits (computed for layer 0) and offsets them for the
    given layer index, ensuring no alignment between layers.

    Args:
        base_splits: List of SplitLine from the auto-splitter (layer 0 positions).
        layer_count: Total number of layers for this panel.
        layer_index: 0-based index of the current layer.
        panel_width: Panel width in mm.
        panel_height: Panel height in mm.
        exclusion_zones: List of (position, width) tuples to avoid.
        min_piece_size: Minimum sub-panel dimension (mm). Splits that would
                        create pieces smaller than this are skipped.

    Returns:
        List of SplitLine for this layer, with positions staggered.
    """
    if layer_count <= 1 and abs(panel_phase) < 1e-9:
        return list(base_splits)

    staggered = []

    for split in base_splits:
        if split.axis == "x":
            panel_dim = panel_width
        else:
            panel_dim = panel_height

        # Compute number of pieces on this axis
        axis_splits = [s for s in base_splits if s.axis == split.axis]
        num_pieces = len(axis_splits) + 1
        interval = panel_dim / num_pieces

        # Offset for this layer: base layer stagger plus optional per-panel
        # phase to decorrelate seam positions between adjacent panels.
        if layer_count <= 0:
            layer_fraction = 0.0
        else:
            # Keep phase on discrete layer slots so staggering remains
            # envelope-safe across thin strips and highly split panels.
            phase = panel_phase % 1.0
            slot = int((phase * layer_count) + 0.5) % layer_count
            layer_fraction = ((layer_index + slot) % layer_count) / layer_count
        offset = layer_fraction * interval
        # Circular shift within panel extent.
        # Wrapping must be by full panel_dim (not interval), otherwise large
        # phases can collapse neighboring splits and create oversized pieces.
        new_pos = (split.position + offset) % panel_dim

        # Keep split away from outer boundaries by at least min_piece_size.
        # Use iterative interval shifts to preserve split count instead of
        # dropping lines that start near boundaries after staggering.
        while new_pos >= panel_dim - min_piece_size:
            new_pos -= interval
        while new_pos <= min_piece_size:
            new_pos += interval

        # Validate against exclusion zones
        if exclusion_zones:
            new_pos = _avoid_exclusions(new_pos, exclusion_zones, interval * 0.1)

        # Validate minimum piece size
        if new_pos < min_piece_size or new_pos > panel_dim - min_piece_size:
            continue  # Skip this split — would create too-small piece

        staggered.append(
            SplitLine(position=new_pos, axis=split.axis, is_manual=split.is_manual)
        )

    return staggered


def stagger_all_layers(base_splits, layer_count, panel_width, panel_height,
                       exclusion_zones=None, min_piece_size=20.0,
                       panel_phase=0.0):
    """
    Compute staggered splits for all layers of a panel.

    Args:
        base_splits: Base split positions (for layer 0).
        layer_count: Number of layers.
        panel_width, panel_height: Panel dimensions.
        exclusion_zones: Zones to avoid.
        min_piece_size: Minimum piece dimension.

    Returns:
        Dict mapping layer_index → List[SplitLine].
    """
    result = {}
    for layer_idx in range(layer_count):
        result[layer_idx] = stagger_splits(
            base_splits, layer_count, layer_idx,
            panel_width, panel_height,
            exclusion_zones, min_piece_size,
            panel_phase,
        )
    return result


def validate_stagger(splits_by_layer, tolerance=2.0):
    """
    Verify that no two layers have aligned splits.

    Args:
        splits_by_layer: Dict[int, List[SplitLine]] from stagger_all_layers.
        tolerance: Minimum distance between splits on different layers
                   to be considered "not aligned" (mm).

    Returns:
        List of warning strings (empty if all good).
    """
    warnings = []
    layers = sorted(splits_by_layer.keys())

    for i in range(len(layers)):
        for j in range(i + 1, len(layers)):
            splits_i = splits_by_layer[layers[i]]
            splits_j = splits_by_layer[layers[j]]

            for si in splits_i:
                for sj in splits_j:
                    if si.axis != sj.axis:
                        continue
                    if abs(si.position - sj.position) < tolerance:
                        warnings.append(
                            f"Layer {layers[i]} and Layer {layers[j]} have "
                            f"aligned splits on {si.axis}-axis at "
                            f"{si.position:.1f}mm / {sj.position:.1f}mm "
                            f"(distance={abs(si.position - sj.position):.1f}mm)"
                        )

    return warnings


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _avoid_exclusions(position, exclusion_zones, max_shift):
    """Nudge a position to avoid exclusion zones."""
    for zone_pos, zone_width in exclusion_zones:
        zone_min = zone_pos - zone_width / 2
        zone_max = zone_pos + zone_width / 2

        if zone_min <= position <= zone_max:
            shift_left = zone_min - position - 1.0
            shift_right = zone_max - position + 1.0

            if abs(shift_left) <= max_shift:
                return position + shift_left
            elif abs(shift_right) <= max_shift:
                return position + shift_right

    return position
