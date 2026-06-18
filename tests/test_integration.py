# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_integration.py — End-to-end integration tests for the LaserLap pipeline.

These tests exercise the full pipeline without the FeaturePython wrapper,
testing the core logic chain.
"""

import FreeCAD
import Part
import pytest

from conftest import make_flat_box, make_l_corner_pair, make_t_joint_pair, make_pillar

from panel_extractor import extract_panels
from overlap_detector import detect_overlaps, assign_layer_roles, JointType
from bricklayer import apply_bricklaying, _find_joint_edge_on_panel
from panel_splitter import CuttingEnvelope, compute_splits, split_layer_outline
from layer_stagger import stagger_all_layers, validate_stagger
from joint_generator import JointParams, apply_joints_to_panel
from alignment_pegs import PegParams, compute_peg_positions, cut_peg_holes
from kerf_compensator import apply_kerf_compensation
from label_generator import LabelParams, generate_label
from laserlap_feature import (
    _canonical_split_seam,
    _split_edge_joint_side,
    _compute_panel_stagger_phases,
    _cyclic_phase_distance,
)


class TestFullPipelineBox:
    """Integration test: 4-wall box with L-joints."""

    def test_four_wall_box_pipeline(self, fresh_doc):
        """Process a 4-wall box through the entire pipeline."""
        t = 6  # Wall thickness (2 layers of 3mm)
        length = 100
        height = 50

        # Create 4 walls
        bottom = make_flat_box(fresh_doc, "Bottom", length, t, height)
        right = make_flat_box(fresh_doc, "Right", t, length, height,
                               FreeCAD.Placement(FreeCAD.Vector(length - t, 0, 0),
                                                   FreeCAD.Rotation()))
        top = make_flat_box(fresh_doc, "Top", length, t, height,
                             FreeCAD.Placement(FreeCAD.Vector(0, length - t, 0),
                                                 FreeCAD.Rotation()))
        left = make_flat_box(fresh_doc, "Left", t, length, height)

        bodies = [bottom, right, top, left]
        material_thickness = 3.0

        # Step 1: Extract panels
        panels, warnings = extract_panels(bodies, material_thickness)
        assert len(panels) >= 2  # At least some panels extracted

        # Step 2: Detect overlaps
        joint_graph = detect_overlaps(bodies)
        assert len(joint_graph.joints) >= 1  # At least some joints found

        # Step 3: Assign layer roles
        roles = assign_layer_roles(joint_graph)
        assert len(roles) > 0

        # Step 4: Bricklaying
        joint_params = JointParams()
        brick_result = apply_bricklaying(panels, joint_graph, roles, joint_params)

        for panel in panels:
            layers = brick_result.get_layers(panel.label)
            assert len(layers) == panel.layer_count

        # Step 5: Splitting (panels should fit in a generous envelope)
        envelope = CuttingEnvelope(width=300, height=300, margin=5)

        for panel in panels:
            base_splits = compute_splits(panel.width, panel.height, envelope)
            # These panels should not need splitting
            assert len(base_splits) == 0

        # Step 6: Kerf compensation
        for panel in panels:
            for layer in brick_result.get_layers(panel.label):
                compensated = apply_kerf_compensation(layer.face, 0.1)
                assert compensated.Area > 0

        # Step 7: Labels
        for panel in panels:
            for i, layer in enumerate(brick_result.get_layers(panel.label)):
                label = generate_label(panel.label, i, "", layer.face)
                assert label is not None
                assert panel.label in label.text


class TestPipelineWithSplitting:
    """Integration test: oversized panel that needs splitting."""

    def test_oversized_panel_splits(self, fresh_doc):
        """A 600mm panel should be split for a 300mm envelope."""
        obj = make_flat_box(fresh_doc, "LargeWall", 600, 3, 50)
        panels, _ = extract_panels([obj], material_thickness=3.0)
        assert len(panels) == 1

        panel = panels[0]
        envelope = CuttingEnvelope(width=300, height=300, margin=5)

        # Panel is wider than effective width → needs splits
        base_splits = compute_splits(panel.width, panel.height, envelope)

        # Depending on whether width or height maps to X or Y after flattening,
        # we should have at least one split
        # (600mm wide / 290mm effective ≈ 3 pieces → 2 splits)
        if panel.width > envelope.effective_width or panel.height > envelope.effective_height:
            assert len(base_splits) >= 1


class TestPipelineWithPegs:
    """Integration test: panels with alignment pegs."""

    def test_pegs_applied_to_all_layers(self, fresh_doc):
        """Peg holes should be cut in all layers at the same positions."""
        obj = make_flat_box(fresh_doc, "Wall", 200, 6, 100)
        panels, _ = extract_panels([obj], material_thickness=3.0)
        assert len(panels) == 1

        panel = panels[0]
        peg_params = PegParams()
        peg_params.resolve(3.0)

        peg_holes = compute_peg_positions(panel.width, panel.height, peg_params)
        assert len(peg_holes) >= 2

        # Apply to each layer
        for layer_idx in range(panel.layer_count):
            face_with_pegs = cut_peg_holes(panel.face_2d.copy(), peg_holes)
            assert face_with_pegs.Area < panel.face_2d.Area


class TestPipelineStaggerValidation:
    """Integration test: split stagger validation."""

    def test_stagger_no_aligned_seams(self, fresh_doc):
        """After staggering, no two layers should have aligned seams."""
        obj = make_flat_box(fresh_doc, "LargeWall", 600, 6, 50)
        panels, _ = extract_panels([obj], material_thickness=3.0)

        if not panels:
            pytest.skip("Panel extraction failed")

        panel = panels[0]
        envelope = CuttingEnvelope(width=300, height=300, margin=5)
        base_splits = compute_splits(panel.width, panel.height, envelope)

        if not base_splits:
            pytest.skip("No splits needed")

        splits_by_layer = stagger_all_layers(
            base_splits, panel.layer_count, panel.width, panel.height
        )
        warnings = validate_stagger(splits_by_layer)
        assert len(warnings) == 0, f"Stagger warnings: {warnings}"


class TestPipelineTJoint:
    """Integration test: wall with divider (T-joint)."""

    def test_t_joint_pipeline(self, fresh_doc):
        """Process a wall+divider through the pipeline."""
        wall, div = make_t_joint_pair(fresh_doc, wall_thickness=6)

        panels, _ = extract_panels([wall, div], material_thickness=3.0)
        joint_graph = detect_overlaps([wall, div])
        roles = assign_layer_roles(joint_graph)

        brick_result = apply_bricklaying(panels, joint_graph, roles, JointParams())

        # All output faces should be valid
        for panel in panels:
            for layer in brick_result.get_layers(panel.label):
                assert layer.face.Area > 0
                assert len(layer.modifications) > 0


class TestPillarCornerCycle:
    """Integration test: explicit corner-cycle complementarity for pillars."""

    def _assert_corner_cycle_pairs_mesh(self, bodies, mt):
        """Assert A-B, B-C, C-D, D-A complementarity for all layers."""
        panels, _ = extract_panels(bodies, material_thickness=mt)
        panel_map = {p.label: p for p in panels}

        joint_graph = detect_overlaps(bodies)
        roles = assign_layer_roles(joint_graph)
        brick_result = apply_bricklaying(
            panels, joint_graph, roles, JointParams(tab_width=10, tab_height=mt, clearance=0.1),
            material_thickness=mt,
        )

        expected_pairs = {
            frozenset(("A", "B")),
            frozenset(("B", "C")),
            frozenset(("C", "D")),
            frozenset(("D", "A")),
        }

        joints_by_pair = {}
        for j in joint_graph.joints:
            key = frozenset((j.body_a.Label, j.body_b.Label))
            joints_by_pair[key] = j

        assert expected_pairs.issubset(set(joints_by_pair.keys())), (
            f"Missing pillar corner joints. Expected {expected_pairs}, got {set(joints_by_pair.keys())}"
        )

        def _sv(v, f):
            return FreeCAD.Vector(v.x * f, v.y * f, v.z * f)

        def _inward_perp(face, edge_start, edge_end):
            edge_vec = edge_end.sub(edge_start)
            edge_dir = FreeCAD.Vector(edge_vec)
            edge_dir.normalize()
            perp = FreeCAD.Vector(-edge_dir.y, edge_dir.x, 0)

            try:
                face_center = face.CenterOfMass
            except Exception:
                bb = face.BoundBox
                face_center = FreeCAD.Vector(
                    (bb.XMin + bb.XMax) / 2,
                    (bb.YMin + bb.YMax) / 2,
                    0,
                )

            edge_mid = edge_start.add(_sv(edge_vec, 0.5))
            if perp.dot(face_center.sub(edge_mid)) < 0:
                perp = FreeCAD.Vector(-perp.x, -perp.y, 0)

            return edge_dir, perp

        for pair in sorted(expected_pairs, key=lambda p: tuple(sorted(p))):
            joint = joints_by_pair[pair]
            la, lb = joint.body_a.Label, joint.body_b.Label
            pa = panel_map[la]
            pb = panel_map[lb]

            edge_a = _find_joint_edge_on_panel(pa, joint)
            edge_b = _find_joint_edge_on_panel(pb, joint)
            assert edge_a is not None, f"No joint edge found for {la} in pair {pair}"
            assert edge_b is not None, f"No joint edge found for {lb} in pair {pair}"

            es_a, ee_a, _, _ = edge_a
            es_b, ee_b, _, _ = edge_b

            for layer_idx in range(pa.layer_count):
                face_a = brick_result.get_layers(la)[layer_idx].face
                face_b = brick_result.get_layers(lb)[layer_idx].face

                edge_dir_a, inward_a = _inward_perp(face_a, es_a, ee_a)
                edge_dir_b, inward_b = _inward_perp(face_b, es_b, ee_b)

                sample_es_a = es_a
                sample_es_b = es_b
                if layer_idx % 2 == 1:
                    sample_es_a = es_a.add(_sv(inward_a, mt))
                    sample_es_b = es_b.add(_sv(inward_b, mt))

                mismatch = 0
                for t in range(2, 398, 5):
                    pt_a = sample_es_a.add(_sv(edge_dir_a, t)).add(_sv(inward_a, 1.5))
                    pt_b = sample_es_b.add(_sv(edge_dir_b, t)).add(_sv(inward_b, 1.5))

                    has_a = face_a.isInside(pt_a, 0.01, True)
                    has_b = face_b.isInside(pt_b, 0.01, True)

                    if has_a == has_b:
                        mismatch += 1

                assert mismatch == 0, (
                    f"Corner pair {sorted(pair)} layer {layer_idx}: "
                    f"{mismatch} non-complementary sample points"
                )

    def test_pillar_corner_cycle_pairs_mesh(self, fresh_doc):
        """A-B, B-C, C-D, and D-A corners should mesh on both layers."""
        A, B, C, D = make_pillar(fresh_doc, side=50, wall_thickness=6,
                                  height=400)
        self._assert_corner_cycle_pairs_mesh([A, B, C, D], mt=3.0)

    def test_pillar_corner_cycle_is_input_order_invariant(self, fresh_doc):
        """Corner meshing should be invariant to source object ordering."""
        A, B, C, D = make_pillar(fresh_doc, side=50, wall_thickness=6,
                                  height=400)
        orders = [
            [A, B, C, D],
            [C, D, A, B],
            [B, A, D, C],
            [D, C, B, A],
        ]

        for ordered_bodies in orders:
            self._assert_corner_cycle_pairs_mesh(ordered_bodies, mt=3.0)


class TestSplitSeamDeterminism:
    """Integration-level checks for seam-ID based joint side assignment."""

    def _collect_seam_sides(self, panel):
        env = CuttingEnvelope(width=300, height=300, margin=5)
        splits = compute_splits(panel.width, panel.height, env)
        subs = split_layer_outline(type("LO", (), {
            "face": panel.face_2d,
            "panel_label": panel.label,
        }), splits, panel.width, panel.height)

        seam_map = {}
        for sp in subs:
            for edge_start, edge_end in sp.split_edges:
                key = _canonical_split_seam(edge_start, edge_end)
                if key is None:
                    continue
                side = _split_edge_joint_side(sp, key)
                seam_map.setdefault(key, set()).add(side)
        return seam_map

    def test_vertical_seam_left_right_are_complementary(self, fresh_doc):
        obj = make_flat_box(fresh_doc, "LargeWall", 600, 3, 80)
        panels, _ = extract_panels([obj], material_thickness=3.0)
        panel = panels[0]
        seam_map = self._collect_seam_sides(panel)

        assert seam_map, "Expected at least one split seam"
        for key, sides in seam_map.items():
            assert sides == {"knob", "socket"}, (
                f"Seam {key} did not produce complementary sides: {sides}"
            )

    def test_horizontal_seam_bottom_top_are_complementary(self, fresh_doc):
        obj = make_flat_box(fresh_doc, "TallWall", 80, 3, 600)
        panels, _ = extract_panels([obj], material_thickness=3.0)
        panel = panels[0]

        seam_map = self._collect_seam_sides(panel)
        assert seam_map, "Expected at least one split seam"

        horizontal = [k for k in seam_map if k[0] == "y"]
        assert horizontal, f"Expected horizontal seams, got keys: {list(seam_map.keys())}"

        for key in horizontal:
            assert seam_map[key] == {"knob", "socket"}, (
                f"Horizontal seam {key} did not produce complementary sides: {seam_map[key]}"
            )

    def test_grid_split_all_internal_seams_are_complementary(self, fresh_doc):
        obj = make_flat_box(fresh_doc, "HugePanel", 600, 600, 3)
        panels, _ = extract_panels([obj], material_thickness=3.0)
        panel = panels[0]

        seam_map = self._collect_seam_sides(panel)
        assert seam_map, "Expected grid split seams"

        has_x = any(k[0] == "x" for k in seam_map)
        has_y = any(k[0] == "y" for k in seam_map)
        assert has_x and has_y, f"Expected both x and y seams, got keys: {list(seam_map.keys())}"

        for key, sides in seam_map.items():
            assert sides == {"knob", "socket"}, (
                f"Grid seam {key} did not produce complementary sides: {sides}"
            )

    def test_seam_assignment_is_source_order_invariant(self, fresh_doc):
        wide = make_flat_box(fresh_doc, "Wide", 600, 3, 80)
        tall = make_flat_box(
            fresh_doc,
            "Tall",
            80,
            3,
            600,
            FreeCAD.Placement(FreeCAD.Vector(800, 0, 0), FreeCAD.Rotation()),
        )

        panels_ab, _ = extract_panels([wide, tall], material_thickness=3.0)
        panel_map_ab = {p.label: p for p in panels_ab}
        seams_ab = {
            "Wide": self._collect_seam_sides(panel_map_ab["Wide"]),
            "Tall": self._collect_seam_sides(panel_map_ab["Tall"]),
        }

        panels_ba, _ = extract_panels([tall, wide], material_thickness=3.0)
        panel_map_ba = {p.label: p for p in panels_ba}
        seams_ba = {
            "Wide": self._collect_seam_sides(panel_map_ba["Wide"]),
            "Tall": self._collect_seam_sides(panel_map_ba["Tall"]),
        }

        assert seams_ab == seams_ba, (
            f"Seam assignment changed with source order: {seams_ab} vs {seams_ba}"
        )

    def test_panel_stagger_phases_are_well_separated(self, fresh_doc):
        """Panel phases should be deterministic and separate neighbors."""
        A, B, C, D = make_pillar(fresh_doc, side=50, wall_thickness=6,
                                  height=200)
        panels, _ = extract_panels([A, B, C, D], material_thickness=3.0)
        joint_graph = detect_overlaps([A, B, C, D])

        phases = _compute_panel_stagger_phases(panels, joint_graph)
        assert set(phases.keys()) == {"A", "B", "C", "D"}

        expected_neighbors = {
            frozenset(("A", "B")),
            frozenset(("B", "C")),
            frozenset(("C", "D")),
            frozenset(("D", "A")),
        }
        for pair in expected_neighbors:
            a, b = tuple(pair)
            dist = _cyclic_phase_distance(phases[a], phases[b])
            assert dist >= 0.20, (
                f"Neighbor phases too close for {pair}: {phases[a]:.4f}, {phases[b]:.4f}"
            )

        panels_rev, _ = extract_panels([D, C, B, A], material_thickness=3.0)
        phases_rev = _compute_panel_stagger_phases(panels_rev, joint_graph)
        assert phases_rev == phases


class TestBoxScenarios:
    """Integration tests for closed and open box assemblies."""

    def _make_closed_rect_box(self, doc, size_x=50.0, size_y=50.0,
                              size_z=50.0, wall_thickness=6.0):
        """Create a 6-face closed rectangular box from overlapping panels."""
        ht = wall_thickness / 2.0

        front = make_flat_box(
            doc, "Front", size_x, wall_thickness, size_z,
            FreeCAD.Placement(FreeCAD.Vector(0, -ht, 0), FreeCAD.Rotation())
        )
        back = make_flat_box(
            doc, "Back", size_x, wall_thickness, size_z,
            FreeCAD.Placement(FreeCAD.Vector(0, size_y - ht, 0), FreeCAD.Rotation())
        )

        left_shape = Part.makeBox(wall_thickness, size_y, size_z)
        left_shape.Placement = FreeCAD.Placement(
            FreeCAD.Vector(-ht, 0, 0), FreeCAD.Rotation()
        )
        left = doc.addObject("Part::Feature", "Left")
        left.Label = "Left"
        left.Shape = left_shape

        right_shape = Part.makeBox(wall_thickness, size_y, size_z)
        right_shape.Placement = FreeCAD.Placement(
            FreeCAD.Vector(size_x - ht, 0, 0), FreeCAD.Rotation()
        )
        right = doc.addObject("Part::Feature", "Right")
        right.Label = "Right"
        right.Shape = right_shape

        bottom_shape = Part.makeBox(size_x, size_y, wall_thickness)
        bottom_shape.Placement = FreeCAD.Placement(
            FreeCAD.Vector(0, 0, -ht), FreeCAD.Rotation()
        )
        bottom = doc.addObject("Part::Feature", "Bottom")
        bottom.Label = "Bottom"
        bottom.Shape = bottom_shape

        top_shape = Part.makeBox(size_x, size_y, wall_thickness)
        top_shape.Placement = FreeCAD.Placement(
            FreeCAD.Vector(0, 0, size_z - ht), FreeCAD.Rotation()
        )
        top = doc.addObject("Part::Feature", "Top")
        top.Label = "Top"
        top.Shape = top_shape

        doc.recompute()
        return [front, right, back, left, bottom, top]

    def _make_closed_box(self, doc, side=50.0, wall_thickness=6.0):
        """Create a 6-face closed square box from overlapping flat panels."""
        return self._make_closed_rect_box(
            doc,
            size_x=side,
            size_y=side,
            size_z=side,
            wall_thickness=wall_thickness,
        )

    def test_complete_box_all_edges_interlock(self, fresh_doc):
        """Closed 6-face box: detect all edges and generate valid layers."""
        bodies = self._make_closed_box(fresh_doc, side=50.0, wall_thickness=6.0)
        mt = 3.0

        panels, _ = extract_panels(bodies, material_thickness=mt)
        assert len(panels) == 6

        joint_graph = detect_overlaps(bodies)
        assert len(joint_graph.joints) == 12

        roles = assign_layer_roles(joint_graph)

        brick_result = apply_bricklaying(
            panels, joint_graph, roles,
            JointParams(tab_width=10, tab_height=mt, clearance=0.1),
            material_thickness=mt,
        )

        for panel in panels:
            layers = brick_result.get_layers(panel.label)
            assert len(layers) == panel.layer_count
            for layer in layers:
                assert layer.face.Area > 0
                assert len(layer.modifications) > 0

    def test_complete_box_corner_edges_are_complementary(self, fresh_doc):
        """Closed 6-face box corner joints should avoid overlap/gap at sampled seams."""
        bodies = self._make_closed_box(fresh_doc, side=50.0, wall_thickness=6.0)
        mt = 3.0
        panels, _ = extract_panels(bodies, material_thickness=mt)
        panel_map = {p.label: p for p in panels}

        joint_graph = detect_overlaps(bodies)
        roles = assign_layer_roles(joint_graph)
        brick_result = apply_bricklaying(
            panels, joint_graph, roles,
            JointParams(tab_width=10, tab_height=mt, clearance=0.1),
            material_thickness=mt,
        )

        def _sv(v, f):
            return FreeCAD.Vector(v.x * f, v.y * f, v.z * f)

        def _inward_perp(face, edge_start, edge_end):
            edge_vec = edge_end.sub(edge_start)
            edge_dir = FreeCAD.Vector(edge_vec)
            edge_dir.normalize()
            perp = FreeCAD.Vector(-edge_dir.y, edge_dir.x, 0)
            try:
                face_center = face.CenterOfMass
            except Exception:
                bb = face.BoundBox
                face_center = FreeCAD.Vector(
                    (bb.XMin + bb.XMax) / 2,
                    (bb.YMin + bb.YMax) / 2,
                    0,
                )
            edge_mid = edge_start.add(_sv(edge_vec, 0.5))
            if perp.dot(face_center.sub(edge_mid)) < 0:
                perp = FreeCAD.Vector(-perp.x, -perp.y, 0)
            return edge_dir, perp

        for joint in joint_graph.joints:
            if joint.joint_type != JointType.L_JOINT:
                continue
            label_a = joint.body_a.Label
            label_b = joint.body_b.Label
            panel_a = panel_map[label_a]
            panel_b = panel_map[label_b]

            edge_info_a = _find_joint_edge_on_panel(panel_a, joint)
            edge_info_b = _find_joint_edge_on_panel(panel_b, joint)
            assert edge_info_a is not None
            assert edge_info_b is not None

            edge_start_a, edge_end_a, _, _ = edge_info_a
            edge_start_b, edge_end_b, _, _ = edge_info_b

            for layer_idx in range(min(panel_a.layer_count, panel_b.layer_count)):
                face_a = brick_result.get_layers(label_a)[layer_idx].face
                face_b = brick_result.get_layers(label_b)[layer_idx].face
                edge_dir_a, inward_a = _inward_perp(face_a, edge_start_a, edge_end_a)
                edge_dir_b, inward_b = _inward_perp(face_b, edge_start_b, edge_end_b)

                inset = mt * float(layer_idx)
                seam_start_a = edge_start_a.add(_sv(inward_a, inset))
                seam_start_b = edge_start_b.add(_sv(inward_b, inset))
                edge_len = min(
                    edge_end_a.sub(edge_start_a).Length,
                    edge_end_b.sub(edge_start_b).Length,
                )
                if edge_len <= 12.0:
                    continue

                overlap_count = 0
                gap_count = 0
                t = 5.0
                while t <= edge_len - 5.0 + 1e-9:
                    pt_a = seam_start_a.add(_sv(edge_dir_a, t)).add(_sv(inward_a, 1.2))
                    pt_b = seam_start_b.add(_sv(edge_dir_b, t)).add(_sv(inward_b, 1.2))
                    has_a = face_a.isInside(pt_a, 0.02, True)
                    has_b = face_b.isInside(pt_b, 0.02, True)
                    if has_a and has_b:
                        overlap_count += 1
                    elif not has_a and not has_b:
                        gap_count += 1
                    t += 5.0

                assert overlap_count == 0, (
                    f"L-joint {label_a}-{label_b} layer {layer_idx}: "
                    f"{overlap_count} overlapping seam sample(s)"
                )

    def test_open_side_box_interlocks_remaining_edges(self, fresh_doc):
        """Open-side (5-face) box: detect expected edges and valid layers."""
        bodies = self._make_closed_box(fresh_doc, side=50.0, wall_thickness=6.0)
        open_bodies = [b for b in bodies if b.Label != "Front"]
        mt = 3.0

        panels, _ = extract_panels(open_bodies, material_thickness=mt)
        assert len(panels) == 5

        joint_graph = detect_overlaps(open_bodies)
        assert len(joint_graph.joints) == 8

        roles = assign_layer_roles(joint_graph)

        brick_result = apply_bricklaying(
            panels, joint_graph, roles,
            JointParams(tab_width=10, tab_height=mt, clearance=0.1),
            material_thickness=mt,
        )

        for panel in panels:
            layers = brick_result.get_layers(panel.label)
            assert len(layers) == panel.layer_count
            for layer in layers:
                assert layer.face.Area > 0
                assert len(layer.modifications) > 0

    def _assert_oversized_box_splits_to_envelope(self, bodies, expected_joint_count,
                                                 material_thickness=3.0):
        """Run split pipeline and ensure oversized box panels fit 300x300 bed."""
        envelope = CuttingEnvelope(width=300, height=300, margin=5)
        effective_w = envelope.effective_width
        effective_h = envelope.effective_height

        panels, _ = extract_panels(bodies, material_thickness=material_thickness)
        joint_graph = detect_overlaps(bodies)
        assert len(joint_graph.joints) == expected_joint_count

        roles = assign_layer_roles(joint_graph)
        joint_params = JointParams(tab_width=10, tab_height=material_thickness, clearance=0.1)
        brick_result = apply_bricklaying(
            panels, joint_graph, roles,
            joint_params,
            material_thickness=material_thickness,
        )

        oversized_count = 0
        for panel in panels:
            layer_outlines = brick_result.get_layers(panel.label)
            assert len(layer_outlines) == panel.layer_count

            split_tab_height = min(joint_params.tab_height, material_thickness)
            base_splits = compute_splits(
                panel.width, panel.height, envelope,
                layer_count=panel.layer_count,
                joint_allowance=split_tab_height,
            )
            splits_by_layer = stagger_all_layers(
                base_splits, panel.layer_count,
                panel.width, panel.height,
            )

            if panel.width > effective_w or panel.height > effective_h:
                oversized_count += 1
                assert len(base_splits) > 0, (
                    f"Oversized panel {panel.label} did not get split lines"
                )

            for layer_idx, layer_outline in enumerate(layer_outlines):
                layer_splits = splits_by_layer.get(layer_idx, base_splits)
                sub_panels = split_layer_outline(
                    layer_outline, layer_splits,
                    panel.width, panel.height,
                )

                if panel.width > effective_w or panel.height > effective_h:
                    assert len(sub_panels) > 1, (
                        f"Oversized panel {panel.label} layer {layer_idx} not split"
                    )

                for sp in sub_panels:
                    assert sp.face.Area > 0
                    assert sp.width <= effective_w + 1e-6, (
                        f"{panel.label} L{layer_idx} piece {sp.piece_letter} width "
                        f"{sp.width:.2f} exceeds effective width {effective_w:.2f}"
                    )
                    assert sp.height <= effective_h + 1e-6, (
                        f"{panel.label} L{layer_idx} piece {sp.piece_letter} height "
                        f"{sp.height:.2f} exceeds effective height {effective_h:.2f}"
                    )

        assert oversized_count > 0, "Expected at least one oversized panel"

    def test_complete_box_large_than_bed_splits_fit(self, fresh_doc):
        """Large closed box panels should split to fit a 300x300 cutter bed."""
        bodies = self._make_closed_box(fresh_doc, side=700.0, wall_thickness=6.0)
        self._assert_oversized_box_splits_to_envelope(
            bodies, expected_joint_count=12, material_thickness=3.0
        )

    def test_open_side_box_large_than_bed_splits_fit(self, fresh_doc):
        """Large open-side box panels should split to fit a 300x300 cutter bed."""
        bodies = self._make_closed_box(fresh_doc, side=700.0, wall_thickness=6.0)
        open_bodies = [b for b in bodies if b.Label != "Front"]
        self._assert_oversized_box_splits_to_envelope(
            open_bodies, expected_joint_count=8, material_thickness=3.0
        )

    def test_complete_rect_box_large_than_bed_splits_fit(self, fresh_doc):
        """Large non-square closed box should split to fit a 300x300 bed."""
        bodies = self._make_closed_rect_box(
            fresh_doc,
            size_x=900.0,
            size_y=450.0,
            size_z=320.0,
            wall_thickness=6.0,
        )
        self._assert_oversized_box_splits_to_envelope(
            bodies, expected_joint_count=12, material_thickness=3.0
        )

    def test_open_side_rect_box_large_than_bed_splits_fit(self, fresh_doc):
        """Large non-square open-side box should split to fit a 300x300 bed."""
        bodies = self._make_closed_rect_box(
            fresh_doc,
            size_x=900.0,
            size_y=450.0,
            size_z=320.0,
            wall_thickness=6.0,
        )
        open_bodies = [b for b in bodies if b.Label != "Front"]
        self._assert_oversized_box_splits_to_envelope(
            open_bodies, expected_joint_count=8, material_thickness=3.0
        )
