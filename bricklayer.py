# SPDX-License-Identifier: LGPL-2.1-or-later
"""
bricklayer.py — Generate cross-layer bricklaying joint modifications.

Handles three joint types for N-layer panels:
  - L-joints (corners): alternating layer extensions
  - T-joints (divider meets wall): through-slots in alternating wall layers
  - X-joints (crossing dividers): double halving cross-laps

Each joint type modifies the 2D outlines of each panel's layers differently.
"""

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import FreeCAD
import Part

from overlap_detector import Joint, JointType
from joint_generator import JointParams, apply_joints_to_panel, _scale
from finger_joints import (
    apply_finger_joints_to_panel,
    compute_complementary_finger_positions,
    compute_finger_positions,
)

_ENABLE_BRICKLAYER_WIRE_CORE = False


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class LayerOutline:
    """A single layer's 2D outline for a panel, after joint modifications."""

    panel_label: str
    layer_index: int  # 0-based (0 = outermost)
    face: object  # Part.Face — the modified 2D face
    outline: object  # Part.Wire — outer wire of the face
    modifications: List[str] = field(default_factory=list)  # Description of mods applied


@dataclass
class BricklayResult:
    """Complete set of layer outlines for all panels after joint processing."""

    layer_outlines: Dict[str, List[LayerOutline]] = field(default_factory=dict)
    # Keyed by panel label → list of LayerOutline (one per layer)

    def get_layers(self, panel_label):
        """Get all layer outlines for a panel."""
        return self.layer_outlines.get(panel_label, [])


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def apply_bricklaying(panels, joint_graph, layer_roles, joint_params=None,
                      material_thickness=None):
    """
    Apply bricklaying joint modifications to all panels.

    Processes joints in order: X-joints first, then T-joints, then L-joints
    to prevent modification conflicts.

    Args:
        panels: List of Panel objects (from panel_extractor).
        joint_graph: JointGraph (from overlap_detector).
        layer_roles: Dict mapping panel label → role (0 or 1) from
                     assign_layer_roles().
        joint_params: JointParams for puzzle-tab generation.
        material_thickness: If set, overrides tab_height in joint_params
                            for bricklaying joints so knobs equal the
                            material thickness.

    Returns:
        BricklayResult with all modified layer outlines.
    """
    if joint_params is None:
        joint_params = JointParams()

    # For bricklaying joints the finger height must equal the material
    # thickness so that knobs interlock precisely with the adjacent layer.
    if material_thickness is not None and material_thickness > 0:
        from dataclasses import replace
        joint_params = replace(joint_params, tab_height=material_thickness)

    result = BricklayResult()

    # Initialize base outlines for all layers of all panels
    for panel in panels:
        outlines = []
        for layer_idx in range(panel.layer_count):
            outlines.append(
                LayerOutline(
                    panel_label=panel.label,
                    layer_index=layer_idx,
                    face=panel.face_2d.copy(),
                    outline=panel.outline.copy(),
                )
            )
        result.layer_outlines[panel.label] = outlines

    # Sort joints by type for processing order
    x_joints = [j for j in joint_graph.joints if j.joint_type == JointType.X_JOINT]
    t_joints = [j for j in joint_graph.joints if j.joint_type == JointType.T_JOINT]
    l_joints = [j for j in joint_graph.joints if j.joint_type == JointType.L_JOINT]

    # Process in order: X → T → L
    panel_map = {p.label: p for p in panels}

    for joint in x_joints:
        _apply_x_joint(joint, panel_map, result, layer_roles, joint_params)

    for joint in t_joints:
        _apply_t_joint(joint, panel_map, result, layer_roles, joint_params)

    # Assign a corner parity (0 or 1) to each L-joint so that joints
    # sharing a panel get opposite parities.  This ensures each panel
    # receives *opposite* tooth phases on its two L-joint edges, which
    # is required for a closed-loop assembly to mesh correctly.
    corner_parities = _compute_corner_parities(l_joints)

    for joint in l_joints:
        parity = corner_parities.get(id(joint), 0)
        _apply_l_joint(joint, panel_map, result, layer_roles, joint_params,
                        corner_parity=parity)

    # Unify compound faces into single faces.
    # fuse() operations (knob additions) create a Compound of many small
    # co-planar faces.  FreeCAD renders each sub-face separately, making
    # the knobs appear as "phantom dots".  Rebuilding a single Part.Face
    # from the outer boundary wire fixes the rendering.
    for label, outlines in result.layer_outlines.items():
        for lo in outlines:
            lo.face = _unify_coplanar_faces(lo.face)
            lo.outline = (
                lo.face.OuterWire
                if hasattr(lo.face, "OuterWire")
                else lo.face.Wires[0]
            )

    return result


# ---------------------------------------------------------------------------
# Corner-parity assignment
# ---------------------------------------------------------------------------


def _compute_corner_parities(l_joints):
    """Assign a 0/1 parity to each L-joint so that joints sharing a panel
    receive opposite parities.

    This is a 2-colouring of the *joint adjacency graph* (two joints are
    adjacent when they act on the same panel).  For an even-length closed
    loop (e.g. a 4-wall pillar) the colouring is always perfect.  For odd
    loops one edge will be forced; the BFS still completes, but the
    assembly at that corner will not be perfectly complementary — this is
    an inherent limitation of bricklaying on odd-walled structures.

    Returns:
        dict mapping ``id(joint)`` → 0 or 1.
    """
    if not l_joints:
        return {}

    # Map each panel label to the joints it participates in.
    panel_to_joints = {}  # label → [joint, …]
    for j in l_joints:
        for lbl in (j.body_a.Label, j.body_b.Label):
            panel_to_joints.setdefault(lbl, []).append(j)

    parity = {}   # id(joint) → 0 | 1
    visited = set()

    for start in l_joints:
        if id(start) in visited:
            continue
        parity[id(start)] = 0
        visited.add(id(start))
        queue = [start]
        while queue:
            curr = queue.pop(0)
            cp = parity[id(curr)]
            for lbl in (curr.body_a.Label, curr.body_b.Label):
                for neigh in panel_to_joints.get(lbl, []):
                    if id(neigh) not in visited:
                        parity[id(neigh)] = 1 - cp
                        visited.add(id(neigh))
                        queue.append(neigh)
    return parity


# ---------------------------------------------------------------------------
# L-joint (corner) processing
# ---------------------------------------------------------------------------


def _apply_l_joint(joint, panel_map, result, layer_roles, joint_params,
                   corner_parity=0):
    """
    Apply L-joint (corner) modifications using interlocking recession teeth.

    At a corner where Panel A meets Panel B, each layer of each panel
    receives **sockets** (recession teeth) cut inward from the joint edge
    at complementary positions.  At every position along the edge one
    panel keeps its original edge (proud) while the other is recessed by
    ``tab_height`` (= material thickness).  This creates interlocking
    finger teeth without any piece exceeding its original dimensions.

    The socket sets still swap between layers for bricklaying tooth phase,
    but layer insets are cumulative by stack depth so multi-layer walls
    nest concentrically (e.g. for 2 mm material: L1=0, L2=2, L3=4 mm).

    ``corner_parity`` (0 or 1) flips the socket set for this corner
    relative to the base role assignment.  Joints sharing a panel are
    given opposite parities so that every panel ends up with opposite
    tooth phases on its two L-joint edges — essential for a closed-loop
    assembly.
    """
    label_a = joint.body_a.Label
    label_b = joint.body_b.Label

    if label_a not in panel_map or label_b not in panel_map:
        return

    panel_a = panel_map[label_a]
    panel_b = panel_map[label_b]

    # Find the joint edge on each panel's 2D outline
    edge_info_a = _find_joint_edge_on_panel(panel_a, joint)
    edge_info_b = _find_joint_edge_on_panel(panel_b, joint)

    if edge_info_a is None or edge_info_b is None:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Could not locate joint edge for L-joint "
            f"between '{label_a}' and '{label_b}'\n"
        )
        return

    edge_start_a, edge_end_a, edge_dir_a, perp_dir_a = edge_info_a
    edge_start_b, edge_end_b, edge_dir_b, perp_dir_b = edge_info_b

    # Compute two complementary position sets that together cover the
    # full edge with no gaps.
    try:
        edge_length_a = float(edge_end_a.sub(edge_start_a).Length)
    except Exception:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Invalid L-joint seam length for '{label_a}'/'{label_b}', skipping joint.\n"
        )
        return
    if edge_length_a <= 1e-9:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Degenerate L-joint seam for '{label_a}'/'{label_b}', skipping joint.\n"
        )
        return
    try:
        set_a, set_b = compute_complementary_finger_positions(
            edge_length_a, joint_params
        )
    except Exception as e:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Failed to compute L-joint finger positions for "
            f"'{label_a}'/'{label_b}': {e}\n"
        )
        return
    if not set_a and not set_b:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Empty L-joint finger pattern for '{label_a}'/'{label_b}', skipping joint.\n"
        )
        return

    # Determine whether edges A and B traverse the same physical
    # direction.  When anti-aligned, the complementary assignment must
    # be swapped for Panel B so that positions remain physically matched.
    edge_dir_a_2d = edge_end_a.sub(edge_start_a)
    edge_dir_b_2d = edge_end_b.sub(edge_start_b)
    if panel_a.placement_3d and panel_b.placement_3d:
        edge_dir_a_3d = panel_a.placement_3d.Rotation.multVec(edge_dir_a_2d)
        edge_dir_b_3d = panel_b.placement_3d.Rotation.multVec(edge_dir_b_2d)
    else:
        edge_dir_a_3d = edge_dir_a_2d
        edge_dir_b_3d = edge_dir_b_2d
    same_direction = edge_dir_a_3d.dot(edge_dir_b_3d) > 0

    # Pre-compute the position sets for Panel B.
    if same_direction:
        set_a_for_b, set_b_for_b = set_a, set_b
    else:
        set_a_for_b, set_b_for_b = set_b, set_a

    # -------------------------------------------------------------------
    # Modify each layer — each panel receives SOCKETS ONLY (no knobs).
    # Assignment is resolved *per joint* so Panel A and Panel B always
    # get complementary socket sets on every layer, even when global panel
    # role coloring is imperfect on odd cycles.
    # -------------------------------------------------------------------
    for layer_idx in range(panel_a.layer_count):
        layer = result.layer_outlines[label_a][layer_idx]
        inset_depth = joint_params.tab_height * float(layer_idx)
        edge_start_for_layer = edge_start_a
        edge_end_for_layer = edge_end_a
        if inset_depth > 0:
            layer.face = _cut_back_face_at_edge(
                layer.face, edge_start_a, edge_end_a, perp_dir_a, inset_depth
            )
            inward_a = _scale(perp_dir_a, -inset_depth)
            edge_start_for_layer = edge_start_a.add(inward_a)
            edge_end_for_layer = edge_end_a.add(inward_a)
            layer.modifications.append(
                f"L-joint inner-envelope inset by {inset_depth:.1f}mm"
            )

        a_uses_primary_phase = ((layer_idx + int(corner_parity)) % 2 == 0)
        socket_positions_a = set_b if a_uses_primary_phase else set_a

        layer.face = apply_finger_joints_to_panel(
            layer.face, edge_start_for_layer, edge_end_for_layer,
            side="socket", params=joint_params,
            finger_positions=socket_positions_a,
        )
        layer.modifications.append(
            f"L-joint recession teeth with '{label_b}' "
            f"({'primary' if a_uses_primary_phase else 'secondary'} set)"
        )
        layer.outline = (layer.face.OuterWire
                         if hasattr(layer.face, "OuterWire")
                         else layer.face.Wires[0])

    for layer_idx in range(panel_b.layer_count):
        layer = result.layer_outlines[label_b][layer_idx]
        inset_depth = joint_params.tab_height * float(layer_idx)
        edge_start_for_layer = edge_start_b
        edge_end_for_layer = edge_end_b
        if inset_depth > 0:
            layer.face = _cut_back_face_at_edge(
                layer.face, edge_start_b, edge_end_b, perp_dir_b, inset_depth
            )
            inward_b = _scale(perp_dir_b, -inset_depth)
            edge_start_for_layer = edge_start_b.add(inward_b)
            edge_end_for_layer = edge_end_b.add(inward_b)
            layer.modifications.append(
                f"L-joint inner-envelope inset by {inset_depth:.1f}mm"
            )

        # Panel B always uses the complementary set to Panel A.
        a_uses_primary_phase = ((layer_idx + int(corner_parity)) % 2 == 0)
        socket_positions_b = set_a_for_b if a_uses_primary_phase else set_b_for_b

        layer.face = apply_finger_joints_to_panel(
            layer.face, edge_start_for_layer, edge_end_for_layer,
            side="socket", params=joint_params,
            finger_positions=socket_positions_b,
        )
        layer.modifications.append(
            f"L-joint recession teeth with '{label_a}' "
            f"({'complementary-primary' if a_uses_primary_phase else 'complementary-secondary'} set)"
        )
        layer.outline = (layer.face.OuterWire
                         if hasattr(layer.face, "OuterWire")
                         else layer.face.Wires[0])


# ---------------------------------------------------------------------------
# T-joint (divider meets wall) processing
# ---------------------------------------------------------------------------


def _apply_t_joint(joint, panel_map, result, layer_roles, joint_params):
    """
    Apply T-joint (through-joint) modifications.

    Divider passes through alternating wall layers:
    - Wall odd layers: get a slot cut through them (divider passes through)
    - Wall even layers: remain continuous (act as stop face)
    - Divider odd layers: extend by wall's per-layer thickness (pass through)
    - Divider even layers: stop at wall's inner surface (butt against continuous layer)
    """
    wall_label = joint.wall_body.Label if joint.wall_body else None
    divider_label = joint.divider_body.Label if joint.divider_body else None

    if not wall_label or not divider_label:
        return
    if wall_label not in panel_map or divider_label not in panel_map:
        return

    wall_panel = panel_map[wall_label]
    divider_panel = panel_map[divider_label]

    wall_layer_thickness = wall_panel.thickness / wall_panel.layer_count
    divider_layer_thickness = divider_panel.thickness / divider_panel.layer_count

    # Find slot position on wall (where divider intersects)
    slot_info = _find_joint_edge_on_panel(wall_panel, joint)
    divider_edge_info = _find_joint_edge_on_panel(divider_panel, joint)

    if slot_info is None or divider_edge_info is None:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Could not locate T-joint edges for "
            f"wall '{wall_label}' / divider '{divider_label}'\n"
        )
        return

    slot_start, slot_end, slot_dir, slot_perp = slot_info
    div_start, div_end, div_dir, div_perp = divider_edge_info

    # Modify wall layers — alternating slot/continuous
    for layer_idx in range(wall_panel.layer_count):
        layer = result.layer_outlines[wall_label][layer_idx]
        gets_slot = layer_idx % 2 == 0  # Odd layers (0, 2, 4...) get slots

        if gets_slot:
            # Cut a slot through this wall layer
            slot_width = divider_layer_thickness + joint_params.clearance * 2
            layer.face = _cut_slot_in_face(
                layer.face, slot_start, slot_end, slot_perp,
                slot_width, wall_panel.height  # Full height slot
            )
            layer.modifications.append(
                f"T-joint slot for divider '{divider_label}' "
                f"(width={slot_width:.1f}mm)"
            )

            # Add rectangular finger-joint sockets along slot edges
            layer.face = apply_finger_joints_to_panel(
                layer.face, slot_start, slot_end, side="socket", params=joint_params
            )
        else:
            layer.modifications.append(
                f"T-joint continuous (stop face for '{divider_label}')"
            )

        layer.outline = layer.face.OuterWire if hasattr(layer.face, "OuterWire") else layer.face.Wires[0]

    # Modify divider layers — alternating extend/stop
    for layer_idx in range(divider_panel.layer_count):
        layer = result.layer_outlines[divider_label][layer_idx]
        extends = layer_idx % 2 == 0  # Match wall slot layers

        if extends and layer_idx < wall_panel.layer_count:
            # Extend through the wall slot
            layer.face = _extend_face_at_edge(
                layer.face, div_start, div_end, div_perp, wall_layer_thickness
            )
            layer.modifications.append(
                f"T-joint extend through wall '{wall_label}' "
                f"by {wall_layer_thickness:.1f}mm"
            )
            # Knobs at the NEW outer edge (after extension)
            new_div_start = div_start.add(_scale(div_perp, wall_layer_thickness))
            new_div_end = div_end.add(_scale(div_perp, wall_layer_thickness))
            layer.face = apply_finger_joints_to_panel(
                layer.face, new_div_start, new_div_end, side="knob", params=joint_params
            )
        else:
            layer.modifications.append(
                f"T-joint stop at wall '{wall_label}' inner surface"
            )

        layer.outline = layer.face.OuterWire if hasattr(layer.face, "OuterWire") else layer.face.Wires[0]


# ---------------------------------------------------------------------------
# X-joint (crossing dividers) processing
# ---------------------------------------------------------------------------


def _apply_x_joint(joint, panel_map, result, layer_roles, joint_params):
    """
    Apply X-joint (double halving cross-lap) modifications.

    Two dividers crossing — each has alternating slotted/continuous layers:
    - Divider A odd layers: full-depth slot at crossing
    - Divider A even layers: continuous at crossing
    - Divider B: reversed (even layers slotted, odd continuous)
    - The slots mesh together like interlocking fingers.
    """
    label_a = joint.body_a.Label
    label_b = joint.body_b.Label

    if label_a not in panel_map or label_b not in panel_map:
        return

    panel_a = panel_map[label_a]
    panel_b = panel_map[label_b]

    layer_thickness_a = panel_a.thickness / panel_a.layer_count
    layer_thickness_b = panel_b.thickness / panel_b.layer_count

    role_a = layer_roles.get(label_a, 0)

    # Find crossing position on each panel
    cross_info_a = _find_joint_edge_on_panel(panel_a, joint)
    cross_info_b = _find_joint_edge_on_panel(panel_b, joint)

    if cross_info_a is None or cross_info_b is None:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Could not locate X-joint edges for "
            f"'{label_a}' and '{label_b}'\n"
        )
        return

    cross_start_a, cross_end_a, cross_dir_a, cross_perp_a = cross_info_a
    cross_start_b, cross_end_b, cross_dir_b, cross_perp_b = cross_info_b

    # Modify panel A layers
    for layer_idx in range(panel_a.layer_count):
        layer = result.layer_outlines[label_a][layer_idx]
        gets_slot = (layer_idx % 2 == 0) == (role_a == 0)

        if gets_slot:
            slot_width = layer_thickness_b + joint_params.clearance * 2
            # Half-depth slot from one side
            slot_depth = panel_a.width * 0.5  # Half the panel width
            layer.face = _cut_slot_in_face(
                layer.face, cross_start_a, cross_end_a, cross_perp_a,
                slot_width, slot_depth
            )
            layer.modifications.append(
                f"X-joint slot for '{label_b}' (halving cross-lap)"
            )
        else:
            layer.modifications.append(
                f"X-joint continuous at crossing with '{label_b}'"
            )

        layer.outline = layer.face.OuterWire if hasattr(layer.face, "OuterWire") else layer.face.Wires[0]

    # Modify panel B layers — reversed pattern
    for layer_idx in range(panel_b.layer_count):
        layer = result.layer_outlines[label_b][layer_idx]
        gets_slot = (layer_idx % 2 == 0) != (role_a == 0)  # Reversed

        if gets_slot:
            slot_width = layer_thickness_a + joint_params.clearance * 2
            slot_depth = panel_b.width * 0.5
            layer.face = _cut_slot_in_face(
                layer.face, cross_start_b, cross_end_b, cross_perp_b,
                slot_width, slot_depth
            )
            layer.modifications.append(
                f"X-joint slot for '{label_a}' (halving cross-lap)"
            )
        else:
            layer.modifications.append(
                f"X-joint continuous at crossing with '{label_a}'"
            )

        layer.outline = layer.face.OuterWire if hasattr(layer.face, "OuterWire") else layer.face.Wires[0]


# ---------------------------------------------------------------------------
# Geometry modification helpers
# ---------------------------------------------------------------------------


def _unify_coplanar_faces(shape):
    """
    Convert a compound / shell of co-planar faces into a single Part.Face.

    After sequential ``fuse()`` operations (adding knob rectangles), the
    result is a Compound of many small co-planar faces.  FreeCAD draws
    each face independently, making the knobs look like scattered dots
    rather than proper teeth.

    Uses ``Part.Shell.removeSplitter()`` which reliably merges co-planar
    adjacent faces — including disconnected knob rectangles that only
    share an edge with the main face — into a single unified face.
    """
    if shape.ShapeType == "Face":
        return shape

    faces = shape.Faces
    if len(faces) <= 1:
        return faces[0] if faces else shape

    # --- Primary: Shell + removeSplitter -------------------------------
    try:
        shell = Part.Shell(faces)
        unified = shell.removeSplitter()
        result_faces = unified.Faces
        if len(result_faces) == 1:
            return result_faces[0]
    except Exception:
        pass

    # --- Fallback: boundary-edge reconstruction ------------------------
    edge_list = list(shape.Edges)
    edge_counts = [0] * len(edge_list)
    for face in faces:
        for fe in face.Edges:
            for i, e in enumerate(edge_list):
                if fe.isSame(e):
                    edge_counts[i] += 1
                    break

    boundary_edges = [edge_list[i] for i, c in enumerate(edge_counts) if c == 1]

    if not boundary_edges:
        return shape

    try:
        sorted_groups = Part.sortEdges(boundary_edges)
        wires = [Part.Wire(g) for g in sorted_groups]
        wires.sort(key=lambda w: w.Length, reverse=True)
        return Part.Face(wires) if len(wires) == 1 else Part.Face(wires)
    except Exception as exc:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Could not unify compound face ({len(faces)} faces): "
            f"{exc}\n"
        )
        return shape


def _find_joint_edge_on_panel(panel, joint):
    """
    Find the edge of a panel's 2D outline that corresponds to a 3D joint.

    Transforms the joint's overlap center to the panel's 2D coordinate system,
    then finds the closest edge on the panel outline.

    Returns (edge_start, edge_end, edge_dir, perp_dir) or None.
    """
    # Transform the overlap center to the panel's 2D space
    if panel.transform_to_2d is None:
        return None

    overlap_center_3d = joint.overlap_center
    center_2d = panel.transform_to_2d.multVec(overlap_center_3d)
    center_2d.z = 0

    # Transform joint axis direction to panel 2D space; this helps pick the
    # correct edge when the overlap center is near a corner.
    joint_axis_2d = _transform_direction_to_2d(panel.transform_to_2d,
                                               joint.joint_axis)

    # Find the best edge on the panel outline.
    # Primary criterion: distance of overlap center to edge.
    # Secondary criterion: alignment of edge direction with joint axis.
    best_edge = None
    best_score = float("inf")

    alignment_penalty = max(float(panel.width), float(panel.height), 1.0)

    for edge in panel.outline.Edges:
        v1 = edge.Vertexes[0].Point
        v2 = edge.Vertexes[-1].Point
        # Point-to-segment distance
        dist = _point_to_segment_distance(center_2d, v1, v2)

        edge_vec = v2.sub(v1)
        edge_len = edge_vec.Length
        alignment = 1.0
        if joint_axis_2d is not None and edge_len > 1e-9:
            edge_dir = FreeCAD.Vector(edge_vec)
            edge_dir.normalize()
            alignment = abs(edge_dir.dot(joint_axis_2d))

        score = dist + (1.0 - alignment) * alignment_penalty

        if score < best_score:
            best_score = score
            best_edge = edge

    if best_edge is None:
        return None

    v1 = best_edge.Vertexes[0].Point
    v2 = best_edge.Vertexes[-1].Point
    edge_start = FreeCAD.Vector(v1.x, v1.y, 0)
    edge_end = FreeCAD.Vector(v2.x, v2.y, 0)

    edge_dir = edge_end.sub(edge_start)
    edge_dir.normalize()

    # Perpendicular direction (pointing outward from panel center)
    perp_dir = FreeCAD.Vector(-edge_dir.y, edge_dir.x, 0)

    # Ensure perp_dir points outward (away from panel center)
    panel_center = FreeCAD.Vector(panel.width / 2, panel.height / 2, 0)
    to_center = panel_center.sub(edge_start)
    if perp_dir.dot(to_center) > 0:
        perp_dir = _scale(perp_dir, -1)

    return edge_start, edge_end, edge_dir, perp_dir


def _extend_face_at_edge(face, edge_start, edge_end, outward_dir, distance):
    """
    Extend a face outward at a specific edge by adding a rectangular strip.

    Creates a rectangle along the edge extending outward by 'distance',
    then fuses it with the face.
    """
    if distance <= 1e-9:
        return face

    # Wire-first path: represent the extension as one full-width knob interval
    # along the target edge. Keep boolean fallback for unsupported topology.
    try:
        edge_length = edge_end.sub(edge_start).Length
        if _ENABLE_BRICKLAYER_WIRE_CORE and edge_length > 1e-9 and _face_wire_core_safe(face):
            params = JointParams(
                tab_width=edge_length,
                tab_height=float(distance),
                neck_width=max(1e-6, edge_length),
                clearance=0.0,
                num_tabs=1,
                min_tabs=1,
                edge_margin=0.0,
            )
            rewritten = apply_finger_joints_to_panel(
                face,
                edge_start,
                edge_end,
                side="knob",
                params=params,
                finger_positions=[(0.0, float(edge_length))],
                prefer_wire=True,
            )
            if (
                rewritten is not None
                and getattr(rewritten, "ShapeType", "") == "Face"
                and hasattr(rewritten, "OuterWire")
                and len(getattr(rewritten, "Wires", []) or []) == 1
                and len(getattr(getattr(rewritten, "OuterWire", None), "Edges", []) or []) == 4
                and float(getattr(rewritten, "Area", 0.0) or 0.0) > float(face.Area) + 1e-6
            ):
                return rewritten
    except Exception:
        pass

    # Fallback: boolean fuse (legacy behavior).
    p1 = edge_start
    p2 = edge_end
    p3 = edge_end.add(_scale(outward_dir, distance))
    p4 = edge_start.add(_scale(outward_dir, distance))

    try:
        rect_wire = Part.makePolygon([p1, p2, p3, p4, p1])
        rect_face = Part.Face(rect_wire)
        return face.fuse(rect_face)
    except Exception as e:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Failed to extend face at edge: {e}\n"
        )
        return face


def _cut_back_face_at_edge(face, edge_start, edge_end, outward_dir, distance):
    """
    Cut back a face at a specific edge by removing a rectangular strip
    from the inside.

    Creates a rectangle along the edge extending inward by 'distance',
    then subtracts it from the face.
    """
    if distance <= 1e-9:
        return face

    # Wire-first path: represent inset as one full-width socket interval.
    try:
        edge_length = edge_end.sub(edge_start).Length
        if _ENABLE_BRICKLAYER_WIRE_CORE and edge_length > 1e-9 and _face_wire_core_safe(face):
            params = JointParams(
                tab_width=edge_length,
                tab_height=float(distance),
                neck_width=max(1e-6, edge_length),
                clearance=0.0,
                num_tabs=1,
                min_tabs=1,
                edge_margin=0.0,
            )
            rewritten = apply_finger_joints_to_panel(
                face,
                edge_start,
                edge_end,
                side="socket",
                params=params,
                finger_positions=[(0.0, float(edge_length))],
                prefer_wire=True,
            )
            if (
                rewritten is not None
                and getattr(rewritten, "ShapeType", "") == "Face"
                and hasattr(rewritten, "OuterWire")
                and len(getattr(rewritten, "Wires", []) or []) == 1
                and len(getattr(getattr(rewritten, "OuterWire", None), "Edges", []) or []) == 4
                and float(getattr(rewritten, "Area", 0.0) or 0.0) < float(face.Area) - 1e-6
            ):
                return rewritten
    except Exception:
        pass

    inward_dir = _scale(outward_dir, -1)
    p1 = edge_start
    p2 = edge_end
    p3 = edge_end.add(_scale(inward_dir, distance))
    p4 = edge_start.add(_scale(inward_dir, distance))

    try:
        rect_wire = Part.makePolygon([p1, p2, p3, p4, p1])
        rect_face = Part.Face(rect_wire)
        return face.cut(rect_face)
    except Exception as e:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Failed to cut back face at edge: {e}\n"
        )
        return face


def _face_wire_core_safe(face):
    """Return True when a face is simple enough for conservative wire edits."""
    if face is None:
        return False
    try:
        outer = face.OuterWire if hasattr(face, "OuterWire") else face.Wires[0]
    except Exception:
        return False

    wires = list(getattr(face, "Wires", []) or [])
    edges = list(getattr(outer, "Edges", []) or [])
    if len(wires) != 1:
        return False
    if len(edges) != 4:
        return False
    for edge in edges:
        if len(getattr(edge, "Vertexes", []) or []) < 2:
            return False
    return True


def _cut_slot_in_face(face, slot_center_start, slot_center_end, perp_dir,
                       slot_width, slot_depth):
    """
    Cut a rectangular slot through a face.

    The slot is centered on the line from slot_center_start to slot_center_end,
    with the given width (perpendicular to the slot line) and depth
    (along perp_dir).
    """
    slot_dir = slot_center_end.sub(slot_center_start)
    slot_dir.normalize()

    half_w = slot_width / 2

    # Slot rectangle corners
    offset = _scale(slot_dir, half_w)
    p1 = slot_center_start.sub(offset)
    p2 = slot_center_start.add(offset)
    p3 = slot_center_start.add(offset).add(_scale(perp_dir, slot_depth))
    p4 = slot_center_start.sub(offset).add(_scale(perp_dir, slot_depth))

    try:
        slot_wire = Part.makePolygon([p1, p2, p3, p4, p1])
        slot_face = Part.Face(slot_wire)
        return face.cut(slot_face)
    except Exception as e:
        FreeCAD.Console.PrintWarning(
            f"LaserLap: Failed to cut slot in face: {e}\n"
        )
        return face


def _point_to_segment_distance(point, seg_start, seg_end):
    """Compute minimum distance from a point to a line segment in 2D."""
    seg = seg_end.sub(seg_start)
    seg_len_sq = seg.x * seg.x + seg.y * seg.y

    if seg_len_sq < 1e-12:
        return point.sub(seg_start).Length

    t = max(0, min(1, point.sub(seg_start).dot(seg) / seg_len_sq))
    projection = seg_start.add(_scale(seg, t))
    return point.sub(projection).Length


def _transform_direction_to_2d(transform, direction_3d):
    """Transform a 3D direction vector into panel 2D coordinates."""
    if transform is None or direction_3d is None:
        return None
    try:
        origin = FreeCAD.Vector(0, 0, 0)
        p0 = transform.multVec(origin)
        p1 = transform.multVec(direction_3d)
        vec = p1.sub(p0)
        vec.z = 0
        if vec.Length < 1e-9:
            return None
        vec.normalize()
        return vec
    except Exception:
        return None
