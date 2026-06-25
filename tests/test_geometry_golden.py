# SPDX-License-Identifier: LGPL-2.1-or-later
"""
test_geometry_golden.py — Golden geometry signatures for staged planar rewrite.

These tests lock baseline shape signatures (area/topology/wire metrics) for
high-risk pipeline paths before boolean-removal refactors.
"""

try:
    from conftest import make_flat_box, make_l_corner_pair, make_t_joint_pair
except ImportError:  # pragma: no cover - fallback for direct module execution
    from tests.conftest import make_flat_box, make_l_corner_pair, make_t_joint_pair

from panel_extractor import extract_panels
from overlap_detector import detect_overlaps, assign_layer_roles
from bricklayer import apply_bricklaying, _unify_coplanar_faces
from panel_splitter import CuttingEnvelope, compute_splits, split_layer_outline
from layer_stagger import stagger_all_layers
from joint_generator import JointParams
from finger_joints import apply_finger_joints_to_panel
from alignment_pegs import PegParams, compute_peg_positions, cut_peg_holes
from kerf_compensator import apply_kerf_compensation
from laserlap_feature import _canonical_split_seam, _split_edge_joint_side


def _face_signature(face):
    """Return a compact, deterministic signature for a planar face."""
    outer = face.OuterWire if hasattr(face, "OuterWire") else face.Wires[0]
    inner_wires = [w for w in face.Wires if not w.isSame(outer)]
    bb = face.BoundBox
    return {
        "area": round(float(face.Area), 3),
        "outer_len": round(float(outer.Length), 3),
        "wire_count": len(face.Wires),
        "outer_edges": len(outer.Edges),
        "bbox_w": round(float(bb.XLength), 3),
        "bbox_h": round(float(bb.YLength), 3),
        "outer_edge_lengths": sorted(round(float(e.Length), 3) for e in outer.Edges),
        "inner_wire_lengths": sorted(round(float(w.Length), 3) for w in inner_wires),
    }


def _split_seam_signatures(doc):
    """Build signatures for split-seam pieces after seam finger joints."""
    obj = make_flat_box(doc, "LargeWall", 600, 3, 80)
    panels, _ = extract_panels([obj], material_thickness=3.0)
    panel = panels[0]

    env = CuttingEnvelope(width=300, height=300, margin=5)
    split_params = JointParams(
        tab_width=10.0,
        tab_height=3.0,
        neck_width=6.0,
        clearance=0.1,
    )
    base_splits = compute_splits(
        panel.width,
        panel.height,
        env,
        layer_count=panel.layer_count,
        joint_allowance=min(split_params.tab_height, 3.0),
        split_density=1.15,
    )
    splits_by_layer = stagger_all_layers(
        base_splits,
        panel.layer_count,
        panel.width,
        panel.height,
    )
    layer_splits = splits_by_layer.get(0, base_splits)
    layer_outline = type("LayerOutlineProxy", (), {
        "face": panel.face_2d,
        "panel_label": panel.label,
    })

    out = {}
    for sp in split_layer_outline(layer_outline, layer_splits, panel.width, panel.height):
        face = _unify_coplanar_faces(sp.face)
        for edge_start, edge_end in sp.split_edges:
            seam_key = _canonical_split_seam(edge_start, edge_end)
            if seam_key is None:
                seam_side = "knob" if sp.piece_index % 2 == 0 else "socket"
            else:
                seam_side = _split_edge_joint_side(sp, seam_key)
            face = apply_finger_joints_to_panel(
                face,
                edge_start,
                edge_end,
                side=seam_side,
                params=split_params,
                prefer_wire=(seam_side == "knob" and len(sp.split_edges) == 1),
            )
        face = _unify_coplanar_faces(face)
        out[sp.piece_letter] = _face_signature(face)
    return out


def _l_joint_signatures(doc):
    """Build signatures for the L-joint bricklayer output layers."""
    a, b = make_l_corner_pair(
        doc,
        wall_thickness=6.0,
        wall_len=100.0,
        wall_height=50.0,
    )
    panels, _ = extract_panels([a, b], material_thickness=3.0)
    graph = detect_overlaps([a, b])
    roles = assign_layer_roles(graph)
    result = apply_bricklaying(
        panels,
        graph,
        roles,
        JointParams(tab_width=10.0, tab_height=3.0, neck_width=6.0, clearance=0.1),
        material_thickness=3.0,
    )

    out = {}
    for p in sorted(panels, key=lambda item: item.label):
        for layer in result.get_layers(p.label):
            out[f"{p.label}-L{layer.layer_index + 1}"] = _face_signature(layer.face)
    return out


def _t_joint_signatures(doc):
    """Build signatures for the T-joint bricklayer output layers."""
    wall, div = make_t_joint_pair(
        doc,
        wall_thickness=6.0,
        wall_len=100.0,
        wall_height=50.0,
        divider_pos=50.0,
    )
    panels, _ = extract_panels([wall, div], material_thickness=3.0)
    graph = detect_overlaps([wall, div])
    roles = assign_layer_roles(graph)
    result = apply_bricklaying(
        panels,
        graph,
        roles,
        JointParams(tab_width=10.0, tab_height=3.0, neck_width=6.0, clearance=0.1),
        material_thickness=3.0,
    )

    out = {}
    for p in sorted(panels, key=lambda item: item.label):
        for layer in result.get_layers(p.label):
            out[f"{p.label}-L{layer.layer_index + 1}"] = _face_signature(layer.face)
    return out


def _peg_kerf_signatures(doc):
    """Build signatures for nominal+kerfed peg-hole output on a flat panel."""
    obj = make_flat_box(doc, "PegPanel", 200, 3, 100)
    panels, _ = extract_panels([obj], material_thickness=3.0)
    panel = panels[0]
    params = PegParams(
        peg_width=3.0,
        peg_length=4.0,
        clearance=0.2,
        spacing=50.0,
        min_pegs=2,
    )
    params.resolve(3.0)
    holes = compute_peg_positions(panel.width, panel.height, params)
    nominal = cut_peg_holes(panel.face_2d.copy(), holes)
    kerfed = apply_kerf_compensation(nominal, 0.1, inner_kerf_width=0.1)
    return {
        "hole_count": len(holes),
        "nominal": _face_signature(nominal),
        "kerfed": _face_signature(kerfed),
    }


class TestGeometryGoldens:
    """Golden snapshots for refactor-equivalence checks."""

    def test_split_seam_signatures_match_golden(self, fresh_doc):
        expected = {
            "A": {
                "area": 12096.0,
                "outer_len": 478.0,
                "wire_count": 1,
                "outer_edges": 16,
                "bbox_w": 153.0,
                "bbox_h": 80.0,
                "outer_edge_lengths": [
                    3.0, 3.0, 3.0, 3.0, 3.0, 3.0, 8.0, 10.667,
                    10.667, 10.667, 10.667, 10.667, 18.667, 80.0,
                    150.0, 150.0,
                ],
                "inner_wire_lengths": [],
            },
            "B": {
                "area": 11994.94,
                "outer_len": 496.6,
                "wire_count": 1,
                "outer_edges": 28,
                "bbox_w": 153.0,
                "bbox_h": 80.0,
                "outer_edge_lengths": [
                    3.0, 3.0, 3.0, 3.0, 3.0, 3.0, 3.1, 3.1, 3.1, 3.1,
                    3.1, 3.1, 7.9, 8.0, 10.467, 10.467, 10.667, 10.667,
                    10.667, 10.667, 10.667, 10.867, 10.867, 10.867,
                    18.567, 18.667, 150.0, 150.0,
                ],
                "inner_wire_lengths": [],
            },
            "C": {
                "area": 11994.94,
                "outer_len": 496.6,
                "wire_count": 1,
                "outer_edges": 28,
                "bbox_w": 153.0,
                "bbox_h": 80.0,
                "outer_edge_lengths": [
                    3.0, 3.0, 3.0, 3.0, 3.0, 3.0, 3.1, 3.1, 3.1, 3.1,
                    3.1, 3.1, 7.9, 8.0, 10.467, 10.467, 10.667, 10.667,
                    10.667, 10.667, 10.667, 10.867, 10.867, 10.867,
                    18.567, 18.667, 150.0, 150.0,
                ],
                "inner_wire_lengths": [],
            },
            "D": {
                "area": 11898.94,
                "outer_len": 478.6,
                "wire_count": 1,
                "outer_edges": 16,
                "bbox_w": 150.0,
                "bbox_h": 80.0,
                "outer_edge_lengths": [
                    3.1, 3.1, 3.1, 3.1, 3.1, 3.1, 7.9, 10.467,
                    10.467, 10.867, 10.867, 10.867, 18.567, 80.0,
                    150.0, 150.0,
                ],
                "inner_wire_lengths": [],
            },
        }
        assert _split_seam_signatures(fresh_doc) == expected

    def test_l_joint_signatures_match_golden(self, fresh_doc):
        expected = {
            "WallA-L1": {
                "area": 4920.95,
                "outer_len": 312.4,
                "wire_count": 1,
                "outer_edges": 14,
                "bbox_w": 100.0,
                "bbox_h": 50.0,
                "outer_edge_lengths": [
                    3.1, 3.1, 3.1, 3.1, 3.1, 8.133, 8.133, 8.233,
                    8.433, 8.533, 8.533, 50.0, 96.9, 100.0,
                ],
                "inner_wire_lengths": [],
            },
            "WallA-L2": {
                "area": 4770.95,
                "outer_len": 306.4,
                "wire_count": 1,
                "outer_edges": 14,
                "bbox_w": 97.0,
                "bbox_h": 50.0,
                "outer_edge_lengths": [
                    3.1, 3.1, 3.1, 3.1, 3.1, 8.133, 8.133, 8.233,
                    8.433, 8.533, 8.533, 50.0, 93.9, 97.0,
                ],
                "inner_wire_lengths": [],
            },
            "WallB-L1": {
                "area": 4920.95,
                "outer_len": 312.4,
                "wire_count": 1,
                "outer_edges": 14,
                "bbox_w": 50.0,
                "bbox_h": 100.0,
                "outer_edge_lengths": [
                    3.1, 3.1, 3.1, 3.1, 3.1, 8.133, 8.133, 8.233,
                    8.433, 8.533, 8.533, 50.0, 96.9, 100.0,
                ],
                "inner_wire_lengths": [],
            },
            "WallB-L2": {
                "area": 4770.95,
                "outer_len": 306.4,
                "wire_count": 1,
                "outer_edges": 14,
                "bbox_w": 50.0,
                "bbox_h": 97.0,
                "outer_edge_lengths": [
                    3.1, 3.1, 3.1, 3.1, 3.1, 8.133, 8.133, 8.233,
                    8.433, 8.533, 8.533, 50.0, 93.9, 97.0,
                ],
                "inner_wire_lengths": [],
            },
        }
        assert _l_joint_signatures(fresh_doc) == expected

    def test_t_joint_signatures_match_golden(self, fresh_doc):
        expected = {
            "Divider-L1": {
                "area": 2701.0,
                "outer_len": 212.0,
                "wire_count": 1,
                "outer_edges": 10,
                "bbox_w": 50.0,
                "bbox_h": 56.0,
                "outer_edge_lengths": [3.0, 3.0, 3.0, 3.0, 8.0, 17.0, 25.0, 50.0, 50.0, 50.0],
                "inner_wire_lengths": [],
            },
            "Divider-L2": {
                "area": 2500.0,
                "outer_len": 200.0,
                "wire_count": 1,
                "outer_edges": 4,
                "bbox_w": 50.0,
                "bbox_h": 50.0,
                "outer_edge_lengths": [50.0, 50.0, 50.0, 50.0],
                "inner_wire_lengths": [],
            },
            "Wall-L1": {
                "area": 4946.68,
                "outer_len": 306.2,
                "wire_count": 1,
                "outer_edges": 9,
                "bbox_w": 100.0,
                "bbox_h": 50.0,
                "outer_edge_lengths": [1.6, 3.1, 3.1, 6.3, 17.2, 24.9, 50.0, 100.0, 100.0],
                "inner_wire_lengths": [],
            },
            "Wall-L2": {
                "area": 5000.0,
                "outer_len": 300.0,
                "wire_count": 1,
                "outer_edges": 4,
                "bbox_w": 100.0,
                "bbox_h": 50.0,
                "outer_edge_lengths": [50.0, 50.0, 100.0, 100.0],
                "inner_wire_lengths": [],
            },
        }
        assert _t_joint_signatures(fresh_doc) == expected

    def test_peg_and_kerf_signatures_match_golden(self, fresh_doc):
        expected = {
            "hole_count": 4,
            "nominal": {
                "area": 19940.16,
                "outer_len": 600.0,
                "wire_count": 5,
                "outer_edges": 4,
                "bbox_w": 200.0,
                "bbox_h": 100.0,
                "outer_edge_lengths": [100.0, 100.0, 200.0, 200.0],
                "inner_wire_lengths": [15.6, 15.6, 15.6, 15.6],
            },
            "kerfed": {
                "area": 19973.248,
                "outer_len": 600.314,
                "wire_count": 5,
                "outer_edges": 8,
                "bbox_w": 200.1,
                "bbox_h": 100.1,
                "outer_edge_lengths": [0.079, 0.079, 0.079, 0.079, 100.0, 100.0, 200.0, 200.0],
                "inner_wire_lengths": [15.2, 15.2, 15.2, 15.2],
            },
        }
        assert _peg_kerf_signatures(fresh_doc) == expected
