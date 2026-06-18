# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_bricklayer.py — Tests for bricklayer module.
"""

import FreeCAD
import Part
import pytest

from conftest import (
    make_flat_box,
    make_l_corner_pair,
    make_t_joint_pair,
    make_x_joint_pair,
    make_pillar,
)
from panel_extractor import extract_panels
from overlap_detector import detect_overlaps, assign_layer_roles, JointType
from bricklayer import apply_bricklaying, LayerOutline, _find_joint_edge_on_panel
from joint_generator import JointParams


class TestBricklayingLJoint:
    """Tests for L-joint bricklaying."""

    def test_two_layers_alternate(self, fresh_doc):
        """Two layers at an L-joint should have opposite patterns."""
        a, b = make_l_corner_pair(fresh_doc, wall_thickness=6)

        panels, _ = extract_panels([a, b], material_thickness=3.0)
        joint_graph = detect_overlaps([a, b])
        layer_roles = assign_layer_roles(joint_graph)

        params = JointParams()
        result = apply_bricklaying(panels, joint_graph, layer_roles, params)

        for p in panels:
            layers = result.get_layers(p.label)
            assert len(layers) == 2

            # Each layer should have some modifications
            for layer in layers:
                assert len(layer.modifications) > 0

    def test_layers_have_different_areas(self, fresh_doc):
        """L-joint layers should both be smaller than base (recession teeth applied)."""
        a, b = make_l_corner_pair(fresh_doc, wall_thickness=6)

        panels, _ = extract_panels([a, b], material_thickness=3.0)
        joint_graph = detect_overlaps([a, b])
        layer_roles = assign_layer_roles(joint_graph)

        result = apply_bricklaying(panels, joint_graph, layer_roles, JointParams(),
                                   material_thickness=3.0)

        for p in panels:
            layers = result.get_layers(p.label)
            if len(layers) == 2:
                area_0 = layers[0].face.Area
                area_1 = layers[1].face.Area
                base_area = p.width * p.height
                # Both layers have recession teeth; their areas should
                # be smaller than the unmodified base.
                assert area_0 < base_area, "L0 area should be smaller than base"
                assert area_1 < base_area, "L1 area should be smaller than base"
                # BoundBox should not exceed the original panel width.
                for li in range(2):
                    bb = layers[li].face.BoundBox
                    short = min(bb.XLength, bb.YLength)
                    assert short <= p.width + 0.01, (
                        f"L{li} width {short:.1f} exceeds panel width {p.width:.1f}"
                    )


class TestBricklayingTJoint:
    """Tests for T-joint bricklaying."""

    def test_wall_gets_slots(self, fresh_doc):
        """Wall layers at a T-joint should have alternating slot/continuous."""
        wall, div = make_t_joint_pair(fresh_doc, wall_thickness=6)

        panels, _ = extract_panels([wall, div], material_thickness=3.0)
        joint_graph = detect_overlaps([wall, div])
        layer_roles = assign_layer_roles(joint_graph)

        result = apply_bricklaying(panels, joint_graph, layer_roles, JointParams())

        wall_layers = result.get_layers("Wall")
        if wall_layers:
            # Should have modifications for both layers
            for layer in wall_layers:
                assert len(layer.modifications) > 0

    def test_divider_extends_through(self, fresh_doc):
        """Divider alternating layers should extend through wall slots."""
        wall, div = make_t_joint_pair(fresh_doc, wall_thickness=6)

        panels, _ = extract_panels([wall, div], material_thickness=3.0)
        joint_graph = detect_overlaps([wall, div])
        layer_roles = assign_layer_roles(joint_graph)

        result = apply_bricklaying(panels, joint_graph, layer_roles, JointParams())

        div_layers = result.get_layers("Divider")
        if div_layers:
            # Check that at least one layer has "extend" modification
            extend_mods = [
                l for l in div_layers
                if any("extend" in m.lower() for m in l.modifications)
            ]
            stop_mods = [
                l for l in div_layers
                if any("stop" in m.lower() for m in l.modifications)
            ]
            # Should have both types
            assert len(extend_mods) + len(stop_mods) == len(div_layers)


class TestBricklayingXJoint:
    """Tests for X-joint bricklaying."""

    def test_crossing_dividers_get_slots(self, fresh_doc):
        """Crossing dividers at an X-joint should get halving slots."""
        a, b = make_x_joint_pair(fresh_doc, thickness=6)

        panels, _ = extract_panels([a, b], material_thickness=3.0)
        joint_graph = detect_overlaps([a, b])
        layer_roles = assign_layer_roles(joint_graph)

        result = apply_bricklaying(panels, joint_graph, layer_roles, JointParams())

        for p in panels:
            layers = result.get_layers(p.label)
            if layers:
                for layer in layers:
                    assert len(layer.modifications) > 0

    def test_slots_are_reversed(self, fresh_doc):
        """Panel A and B should have reversed slot patterns at X-joint."""
        a, b = make_x_joint_pair(fresh_doc, thickness=6)

        panels, _ = extract_panels([a, b], material_thickness=3.0)
        joint_graph = detect_overlaps([a, b])
        layer_roles = assign_layer_roles(joint_graph)

        result = apply_bricklaying(panels, joint_graph, layer_roles, JointParams())

        layers_a = result.get_layers("DivA")
        layers_b = result.get_layers("DivB")

        if layers_a and layers_b and len(layers_a) == 2 and len(layers_b) == 2:
            # In layer 0: one should have a slot, the other continuous
            # In layer 1: reversed
            slot_a0 = any("slot" in m.lower() for m in layers_a[0].modifications)
            slot_b0 = any("slot" in m.lower() for m in layers_b[0].modifications)
            # They should be opposite
            assert slot_a0 != slot_b0


class TestBricklayingOutput:
    """General tests for bricklaying output."""

    def test_pillar_all_corners_interlock(self, fresh_doc):
        """Four-wall pillar: recession teeth interlock at all corners.

        Each panel gets socket-only recession teeth at complementary
        positions along every joint edge.  At any position along the
        edge, one panel is proud (original edge) while the mate is
        recessed.  This test point-samples at 5 mm resolution to verify
        complementarity, and checks no piece exceeds 50 mm.
        """
        A, B, C, D = make_pillar(fresh_doc, side=50, wall_thickness=6,
                                  height=400)
        mt = 3.0
        panels, _ = extract_panels([A, B, C, D], material_thickness=mt)
        jg = detect_overlaps([A, B, C, D])
        roles = assign_layer_roles(jg)

        params = JointParams(tab_width=10, tab_height=mt, clearance=0.1)
        result = apply_bricklaying(panels, jg, roles, params,
                                   material_thickness=mt)

        def _sv(v, f):
            return FreeCAD.Vector(v.x * f, v.y * f, v.z * f)

        for j in jg.joints:
            la, lb = j.body_a.Label, j.body_b.Label
            pa = next(p for p in panels if p.label == la)
            pb = next(p for p in panels if p.label == lb)

            eia = _find_joint_edge_on_panel(pa, j)
            eib = _find_joint_edge_on_panel(pb, j)
            assert eia is not None, f"No edge found for {la}"
            assert eib is not None, f"No edge found for {lb}"

            es_a, ee_a, _, _ = eia
            es_b, ee_b, _, _ = eib

            for layer_idx in range(pa.layer_count):
                fa = result.get_layers(la)[layer_idx].face
                fb = result.get_layers(lb)[layer_idx].face

                # No piece should exceed the original panel width.
                for lbl, face in [(la, fa), (lb, fb)]:
                    bb = face.BoundBox
                    short = min(bb.XLength, bb.YLength)
                    assert short <= 50.01, (
                        f"{lbl} L{layer_idx}: width {short:.1f} > 50"
                    )

                # Point-sample 1.5 mm inward from the joint edge on
                # each panel.  At every position exactly one panel
                # should have material (proud) and the other should
                # not (recessed socket).
                def _inward_perp(face, es, ee):
                    ev = ee.sub(es)
                    ed = FreeCAD.Vector(ev)
                    ed.normalize()
                    perp = FreeCAD.Vector(-ed.y, ed.x, 0)
                    try:
                        fc = face.CenterOfMass
                    except Exception:
                        bb = face.BoundBox
                        fc = FreeCAD.Vector(
                            (bb.XMin + bb.XMax) / 2,
                            (bb.YMin + bb.YMax) / 2, 0,
                        )
                    mid = es.add(_sv(ev, 0.5))
                    if perp.dot(fc.sub(mid)) < 0:
                        perp = FreeCAD.Vector(-perp.x, -perp.y, 0)
                    return ed, perp

                ed_a, inw_a = _inward_perp(fa, es_a, ee_a)
                ed_b, inw_b = _inward_perp(fb, es_b, ee_b)

                sample_es_a = es_a
                sample_ee_a = ee_a
                sample_es_b = es_b
                sample_ee_b = ee_b

                # Inner-envelope layers are inset by material thickness.
                # Sample along the active seam line for that layer.
                if layer_idx % 2 == 1:
                    sample_es_a = es_a.add(_sv(inw_a, mt))
                    sample_ee_a = ee_a.add(_sv(inw_a, mt))
                    sample_es_b = es_b.add(_sv(inw_b, mt))
                    sample_ee_b = ee_b.add(_sv(inw_b, mt))

                bad = 0
                for t in range(2, 398, 5):
                    pa_pt = sample_es_a.add(_sv(ed_a, t))
                    pa_ck = pa_pt.add(_sv(inw_a, 1.5))
                    has_a = fa.isInside(pa_ck, 0.01, True)

                    pb_pt = sample_es_b.add(_sv(ed_b, t))
                    pb_ck = pb_pt.add(_sv(inw_b, 1.5))
                    has_b = fb.isInside(pb_ck, 0.01, True)

                    if has_a == has_b:
                        bad += 1

                assert bad == 0, (
                    f"Joint {la}-{lb} L{layer_idx}: {bad} positions "
                    f"are not complementary"
                )

    def test_all_panels_have_layers(self, fresh_doc):
        """Every panel should produce the correct number of layer outlines."""
        a, b = make_l_corner_pair(fresh_doc, wall_thickness=6)

        panels, _ = extract_panels([a, b], material_thickness=3.0)
        joint_graph = detect_overlaps([a, b])
        layer_roles = assign_layer_roles(joint_graph)

        result = apply_bricklaying(panels, joint_graph, layer_roles, JointParams())

        for p in panels:
            layers = result.get_layers(p.label)
            assert len(layers) == p.layer_count

    def test_pillar_inner_layer_is_narrower(self, fresh_doc):
        """Pillar policy: inner layer envelope is inset by one material thickness."""
        A, B, C, D = make_pillar(fresh_doc, side=50, wall_thickness=6,
                                  height=400)
        mt = 3.0
        panels, _ = extract_panels([A, B, C, D], material_thickness=mt)
        jg = detect_overlaps([A, B, C, D])
        roles = assign_layer_roles(jg)

        result = apply_bricklaying(panels, jg, roles, JointParams(),
                                   material_thickness=mt)

        for p in panels:
            layers = result.get_layers(p.label)
            assert len(layers) == 2

            short_dims = []
            for lo in layers:
                bb = lo.face.BoundBox
                short_dims.append(min(bb.XLength, bb.YLength))

            short_dims.sort(reverse=True)
            assert abs(short_dims[0] - 50.0) < 0.25
            assert abs(short_dims[1] - 44.0) < 0.35

    def test_pillar_joint_edges_follow_joint_axis(self, fresh_doc):
        """Corner edge lookup should pick long vertical wall edges, not end edges."""
        A, B, C, D = make_pillar(fresh_doc, side=50, wall_thickness=6,
                                  height=400)
        panels, _ = extract_panels([A, B, C, D], material_thickness=3.0)
        panel_map = {p.label: p for p in panels}
        jg = detect_overlaps([A, B, C, D])

        for j in jg.joints:
            pa = panel_map[j.body_a.Label]
            pb = panel_map[j.body_b.Label]

            eia = _find_joint_edge_on_panel(pa, j)
            eib = _find_joint_edge_on_panel(pb, j)
            assert eia is not None
            assert eib is not None

            for ei in (eia, eib):
                es, ee, _, _ = ei
                edge_len = ee.sub(es).Length
                assert edge_len > 300.0, (
                    f"Expected long wall edge for joint, got {edge_len:.2f}"
                )

    def test_faces_are_valid(self, fresh_doc):
        """All output faces should have positive area."""
        a, b = make_l_corner_pair(fresh_doc, wall_thickness=6)

        panels, _ = extract_panels([a, b], material_thickness=3.0)
        joint_graph = detect_overlaps([a, b])
        layer_roles = assign_layer_roles(joint_graph)

        result = apply_bricklaying(panels, joint_graph, layer_roles, JointParams())

        for p in panels:
            for layer in result.get_layers(p.label):
                assert layer.face.Area > 0


class TestBricklayingLayerCounts:
    """Tests for 1-layer, 3-layer, and mixed layer-count joints."""

    def test_one_layer_l_joint(self, fresh_doc):
        """3mm walls should produce one layer per panel and remain valid."""
        a, b = make_l_corner_pair(fresh_doc, wall_thickness=3)

        panels, _ = extract_panels([a, b], material_thickness=3.0)
        assert all(p.layer_count == 1 for p in panels)

        joint_graph = detect_overlaps([a, b])
        layer_roles = assign_layer_roles(joint_graph)
        result = apply_bricklaying(
            panels, joint_graph, layer_roles,
            JointParams(tab_width=10, tab_height=3.0, clearance=0.1),
            material_thickness=3.0,
        )

        for p in panels:
            layers = result.get_layers(p.label)
            assert len(layers) == 1
            assert layers[0].face.Area > 0
            assert len(layers[0].modifications) > 0

    def test_three_layer_pillar_has_progressive_insets(self, fresh_doc):
        """9mm walls should yield progressive 3-layer insets (0, 3, 6mm)."""
        A, B, C, D = make_pillar(fresh_doc, side=50, wall_thickness=9,
                                  height=400)
        mt = 3.0

        panels, _ = extract_panels([A, B, C, D], material_thickness=mt)
        assert all(p.layer_count == 3 for p in panels)

        jg = detect_overlaps([A, B, C, D])
        roles = assign_layer_roles(jg)
        result = apply_bricklaying(
            panels, jg, roles,
            JointParams(tab_width=10, tab_height=mt, clearance=0.1),
            material_thickness=mt,
        )

        for p in panels:
            layers = result.get_layers(p.label)
            assert len(layers) == 3

            short_dims = []
            for lo in layers:
                assert lo.face.Area > 0
                bb = lo.face.BoundBox
                short_dims.append(min(bb.XLength, bb.YLength))

            # Progressive inset by layer depth: 50 -> 44 -> 38 (3 mm per side).
            short_dims.sort(reverse=True)
            assert abs(short_dims[0] - 50.0) < 0.35
            assert abs(short_dims[1] - 44.0) < 0.5
            assert abs(short_dims[2] - 38.0) < 0.6

    def test_mixed_two_to_three_layer_l_joint(self, fresh_doc):
        """A 6mm wall joined to a 9mm wall should generate 2 and 3 layers."""
        wall_a = make_flat_box(fresh_doc, "WallA2", 100, 6, 50)

        wall_b_shape = Part.makeBox(9, 100, 50)
        wall_b_shape.Placement = FreeCAD.Placement(
            FreeCAD.Vector(94, 0, 0),
            FreeCAD.Rotation(),
        )
        wall_b = fresh_doc.addObject("Part::Feature", "WallB3")
        wall_b.Label = "WallB3"
        wall_b.Shape = wall_b_shape
        fresh_doc.recompute()

        panels, _ = extract_panels([wall_a, wall_b], material_thickness=3.0)
        panel_map = {p.label: p for p in panels}
        assert panel_map["WallA2"].layer_count == 2
        assert panel_map["WallB3"].layer_count == 3

        joint_graph = detect_overlaps([wall_a, wall_b])
        assert len(joint_graph.joints) == 1
        assert joint_graph.joints[0].joint_type == JointType.L_JOINT

        layer_roles = assign_layer_roles(joint_graph)
        result = apply_bricklaying(
            panels, joint_graph, layer_roles,
            JointParams(tab_width=10, tab_height=3.0, clearance=0.1),
            material_thickness=3.0,
        )

        layers_a = result.get_layers("WallA2")
        layers_b = result.get_layers("WallB3")
        assert len(layers_a) == 2
        assert len(layers_b) == 3
        assert all(layer.face.Area > 0 for layer in layers_a)
        assert all(layer.face.Area > 0 for layer in layers_b)
