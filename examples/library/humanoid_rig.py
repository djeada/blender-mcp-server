"""Build a humanoid armature from stored landmarks and bind the mesh with deterministic weights.

Args:
    object (str): Mesh with the "humanoid_landmarks" and "humanoid_radii" custom properties, as made
        by humanoid-base-mesh (apply proportion edits first).
    name (str): Armature object name. Default: "<object>_Rig"
    weights (str): distance (smooth weights from each bone's distance and thickness), or none (bind
        with empty groups to paint later). Default: distance
    max_influences (int): Bones per vertex, 1 to 8. Default: 4
    ik (bool): Add IK targets and poles for arms and legs (not deforming). Default: false
    fingers (bool): Two bones for each of the index, middle, ring and pinky fingers (anatomical bodies only;
        the thumb always has its bone). Default: false

Result:
    armature, mesh, bones (deforming bone names), control_bones, vertex_groups, max_influences,
    unweighted_vertices and notes.

Bones (Z up, figure facing -Y): root at the soles (not deforming), then hips, spine, chest, neck,
head, and per side shoulder, upper_arm, forearm, hand, thumb, thigh, shin, foot, toe with .L/.R
suffixes. Every bone's Z axis points forward (-Y), or up for the feet and toes, so mirrored bones
rotate symmetrically. The rest pose is the mesh's own pose. The mesh is parented to the armature
with a volume-preserving Armature modifier first in its stack. Vertex groups are named after the bones.

Distance weights follow the surface, so a hand resting beside a thigh stays with the arm, and a vertex
only blends bones at most two joints apart. Adjacent limb bones use the same radius at the joint.
Armpits, groin, neck and thumbs usually need manual cleanup.
Refused when the mesh already has an Armature modifier, a parent, or shape keys.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
import numpy as np
from mathutils import Vector

MAX_VERTICES = 200000
SHARPNESS = 7.0  # higher keeps each vertex closer to one bone
FINGERS = ("index", "middle", "ring", "pinky")
FINGER_THICKNESS = 0.0122  # radius in metres on a 1.8 m figure with hands of size 1
CENTRE = [
    ("hips", "pelvis", "spine", None),
    ("spine", "spine", "chest", "hips"),
    ("chest", "chest", "upper_chest", "spine"),
    ("neck", "upper_chest", "neck_top", "chest"),
    ("head", "neck_top", "crown_top", "neck"),
]
SIDE = [
    ("shoulder", "clavicle", "shoulder", "chest"),
    ("upper_arm", "shoulder", "elbow", "shoulder"),
    ("forearm", "elbow", "wrist", "upper_arm"),
    ("hand", "wrist", "fingers_tip", "forearm"),
    ("thumb", "thumb", "thumb_tip", "hand"),
    ("thigh", "hip", "knee", "hips"),
    ("shin", "knee", "ankle", "thigh"),
    ("foot", "ankle", "ball", "shin"),
    ("toe", "ball", "toe", "foot"),
]


def with_fingers(marks, radii):
    """Add radii for the finger joints and end each hand bone at the knuckles."""
    needed = [f"{finger}_{part}.{side}" for finger in FINGERS for part in ("base", "mid", "tip") for side in "LR"]
    if any(name not in marks for name in needed):
        raise ValueError("fingers needs finger landmarks: rebuild with humanoid-base-mesh body=anatomical")
    for name in needed:
        # The hand's own radius follows the figure's size and hand proportion.
        radii[name] = radii[f"palm.{name[-1]}"] * (FINGER_THICKNESS / 0.04)
    for side in "LR":
        radii[f"knuckles.{side}"] = radii[f"palm.{side}"]
        marks[f"knuckles.{side}"] = [
            (marks[f"middle_base.{side}"][i] + marks[f"ring_base.{side}"][i]) / 2 for i in range(3)
        ]


def bone_table(marks, radii, fingers=False):
    table = []
    for bone, head, tail, parent in CENTRE:
        table.append((bone, head, tail, parent))
    for side in ("L", "R"):
        for bone, head, tail, parent in SIDE:
            parent_name = parent if parent in ("chest", "hips") else f"{parent}.{side}"
            end = "knuckles" if fingers and bone == "hand" else tail
            table.append((f"{bone}.{side}", f"{head}.{side}", f"{end}.{side}", parent_name))
        for finger in FINGERS if fingers else ():
            for index, (head, tail) in enumerate((("base", "mid"), ("mid", "tip")), 1):
                parent_name = f"hand.{side}" if index == 1 else f"{finger}_01.{side}"
                table.append(
                    (f"{finger}_0{index}.{side}", f"{finger}_{head}.{side}", f"{finger}_{tail}.{side}", parent_name)
                )
    missing = sorted({name for _b, h, t, _p in table for name in (h, t) if name not in marks or name not in radii})
    if missing:
        raise ValueError(f"The landmarks lack {', '.join(missing[:6])}; build the mesh with humanoid-base-mesh")
    return table


def segment_scores(points, a, b, start_radius, end_radius):
    """Distance to the nearest point of the bone, divided by its radius there."""
    a, b = np.array(a, dtype=float), np.array(b, dtype=float)
    ab = b - a
    length = float(ab @ ab)
    t = np.clip((points - a) @ ab / length, 0.0, 1.0) if length else np.zeros(len(points))
    distance = np.linalg.norm(points - a - t[:, None] * ab, axis=1)
    if start_radius == end_radius:
        return distance / max(1e-4, start_radius)
    # Ease the taper to zero slope at both pivots so it cannot pull the blend off the joint.
    radius = start_radius + (end_radius - start_radius) * t * t * (3 - 2 * t)
    return distance / np.maximum(1e-4, radius)


def bone_scores(points, table, marks, radii):
    """Distance over thickness from every vertex (row) to every bone (column)."""
    columns = []
    for bone, head, tail, _parent in table:
        r0, r1 = radii[head], radii[tail]
        if "." not in bone:  # The spine, neck and head use the mean width of each region.
            r0 = r1 = (r0 + r1) / 2
        score = segment_scores(points, marks[head], marks[tail], r0, r1)
        if bone == "head":  # face, jaw and skull lie far from the bone, near the neck
            for start, end, radius in (("jaw", "chin", "jaw"), ("brow", "chin", "head"), ("head", "crown", "head")):
                if start in marks and end in marks and radius in radii:
                    # The skull itself reaches further from its axis than the face from the chin.
                    reach = radii[radius] * (1.2 if end == "crown" else 0.95)
                    np.minimum(score, segment_scores(points, marks[start], marks[end], reach, reach), out=score)
        columns.append(score)
    return np.stack(columns, axis=1)


def related_bones(table):
    """Which bones may share a vertex: those at most two joints apart in the skeleton."""
    index = {bone: i for i, (bone, *_rest) in enumerate(table)}
    near = np.eye(len(table), dtype=bool)
    for bone, _head, _tail, parent in table:
        if parent:
            near[index[bone], index[parent]] = near[index[parent], index[bone]] = True
    related = (near.astype(int) @ near.astype(int)) > 0
    # Fingers are separate surfaces: one must never move another, although both hang from the hand.
    digit = [bone.split("_0")[0] + bone[-2:] if bone.split("_0")[0] in FINGERS else None for bone in index]
    for i, first in enumerate(digit):
        for j, second in enumerate(digit):
            if first and second and first != second:
                related[i, j] = False
    return related


def connected_labels(labels, a, b):
    """Name each run of connected vertices with the same label by its smallest vertex index."""
    same = labels[a] == labels[b]
    a, b = a[same], b[same]
    part = np.arange(len(labels))
    while True:
        before = part.copy()
        np.minimum.at(part, part[a], part[b])
        np.minimum.at(part, part[b], part[a])
        while not np.array_equal(part, part[part]):
            part = part[part]
        if np.array_equal(part, before):
            return part


def follow_surface(owners, scores, related, a, b):
    """Relabel patches that the surface does not connect to their bone's part of the skeleton.

    Straight-line distance gives fingers resting beside a thigh to the leg. Such a patch is not the bone's
    largest one and borders only unrelated bones, so it takes the bones of its neighbours instead.
    """
    part = connected_labels(owners, a, b)
    size = np.bincount(part, minlength=len(owners))
    largest = np.zeros(scores.shape[1], dtype=int)
    np.maximum.at(largest, owners, size[part])
    border = owners[a] != owners[b]
    ends = np.concatenate([a[border], b[border]]), np.concatenate([b[border], a[border]])
    bordering = np.bincount(part[ends[0]], minlength=len(owners))
    friendly = np.bincount(part[ends[0]], weights=related[owners[ends[0]], owners[ends[1]]], minlength=len(owners))
    stray = (size[part] < largest[owners]) & (bordering[part] > 0) & (friendly[part] < 0.05 * bordering[part])
    owners = owners.copy()
    both = np.concatenate([a, b]), np.concatenate([b, a])
    while stray.any():
        edge = stray[both[0]] & ~stray[both[1]]
        if not edge.any():
            break
        vertex, label = both[0][edge], owners[both[1][edge]]
        order = np.lexsort((scores[vertex, label], vertex))  # the nearest of the neighbouring bones
        vertex, label = vertex[order], label[order]
        first = np.concatenate([[True], vertex[1:] != vertex[:-1]])
        owners[vertex[first]] = label[first]
        stray[vertex[first]] = False
    return owners


def distance_weights(mesh, table, marks, radii, limit):
    """Soft-min of distance over thickness: one bone inside a limb, blended across joints."""
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    points = points.reshape(-1, 3).astype(float)
    edges = np.empty(len(mesh.edges) * 2, dtype=np.int32)
    mesh.edges.foreach_get("vertices", edges)
    a, b = edges.reshape(-1, 2).T.astype(int)
    table = sorted(table)  # ties between equally near bones go to the first name
    scores = bone_scores(points, table, marks, radii)
    related = related_bones(table)
    owners = follow_surface(np.argmin(scores, axis=1), scores, related, a, b)
    allowed = np.where(related[owners], scores, np.inf)
    nearest = np.argsort(allowed, axis=1, kind="stable")[:, :limit]
    chosen = np.take_along_axis(allowed, nearest, axis=1)
    raw = np.exp(-SHARPNESS * (chosen - chosen[:, :1]))
    raw[raw <= 0.01] = 0.0
    raw /= raw.sum(axis=1, keepdims=True)
    names = [bone for bone, *_rest in table]
    return [
        [(names[bone], weight) for bone, weight in zip(bones, weights, strict=True) if weight > 0]
        for bones, weights in zip(nearest.tolist(), raw.tolist(), strict=True)
    ]


def _rest_pole_angle(upper, lower, pole):
    """Return the pole angle at which IK leaves the rest pose unchanged, whatever way the joint bends."""
    axis = (upper.tail_local - upper.head_local).normalized()
    plane_normal = (lower.tail_local - upper.head_local).cross(pole - upper.head_local)
    toward_pole = plane_normal.cross(axis)
    x_axis = upper.matrix_local.to_3x3().col[0]
    return -math.atan2(x_axis.cross(toward_pole).dot(axis), x_axis.dot(toward_pole))


def make_armature(name, obj, table, marks, ik):
    data = bpy.data.armatures.new(name)
    rig = bpy.data.objects.new(name, data)
    for collection in obj.users_collection:
        collection.objects.link(rig)
    rig.matrix_world = obj.matrix_world.copy()
    view_layer = bpy.context.view_layer
    previous_active = view_layer.objects.active
    previous_selection = [o for o in view_layer.objects if o.select_get()]
    controls = []
    try:
        view_layer.update()
        for other in previous_selection:
            other.select_set(False)
        view_layer.objects.active = rig
        rig.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            root = data.edit_bones.new("root")
            root.head = Vector((0, 0, 0))
            root.tail = Vector((0, 0.1 * max(0.3, marks["crown_top"][2]), 0))
            root.use_deform = False
            for bone, head, tail, parent in table:
                edit = data.edit_bones.new(bone)
                edit.head = Vector(marks[head])
                edit.tail = Vector(marks[tail])
                direction = (edit.tail - edit.head).normalized()
                edit.align_roll(Vector((0, 0, 1)) if abs(direction.y) > 0.7 else Vector((0, -1, 0)))
                edit.parent = data.edit_bones[parent] if parent else root
                edit.use_connect = parent is not None and (data.edit_bones[parent].tail - edit.head).length < 1e-5
            if ik:
                for side in ("L", "R"):
                    for limb, end, middle, length in (
                        ("hand", "forearm", "upper_arm", 0.08),
                        ("foot", "shin", "thigh", 0.08),
                    ):
                        target = data.edit_bones.new(f"{limb}_ik.{side}")
                        source = data.edit_bones[f"{limb}.{side}"]
                        target.head = source.head.copy()
                        target.tail = source.head + Vector((0, 0, length))
                        target.parent = root
                        target.use_deform = False
                        pole = data.edit_bones.new(f"{middle}_pole.{side}")
                        joint = data.edit_bones[f"{end}.{side}"].head
                        # Elbows point back (+Y), knees forward (-Y).
                        pole.head = joint + Vector((0, 0.4 if limb == "hand" else -0.4, 0))
                        pole.tail = pole.head + Vector((0, 0, length))
                        pole.parent = root
                        pole.use_deform = False
                        controls += [target.name, pole.name]
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")
        if ik:
            for side in ("L", "R"):
                for end, limb, middle in (("forearm", "hand", "upper_arm"), ("shin", "foot", "thigh")):
                    constraint = rig.pose.bones[f"{end}.{side}"].constraints.new("IK")
                    constraint.target = rig
                    constraint.subtarget = f"{limb}_ik.{side}"
                    constraint.pole_target = rig
                    constraint.pole_subtarget = f"{middle}_pole.{side}"
                    constraint.pole_angle = _rest_pole_angle(
                        data.bones[f"{middle}.{side}"],
                        data.bones[f"{end}.{side}"],
                        data.bones[f"{middle}_pole.{side}"].head_local,
                    )
                    constraint.chain_count = 2
    except Exception:
        bpy.data.objects.remove(rig)
        bpy.data.armatures.remove(data)
        raise
    finally:
        rig.select_set(False)
        for other in previous_selection:
            if other.name in view_layer.objects:
                other.select_set(True)
        view_layer.objects.active = previous_active
    return rig, controls


def humanoid_rig(params):
    obj = bpy.data.objects.get(params["object"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if obj.mode != "OBJECT":
        raise ValueError(f"'{obj.name}' must be in Object Mode")
    if obj.library or obj.data.library:
        raise ValueError(f"'{obj.name}' is linked from another file")
    if obj.parent is not None:
        raise ValueError(f"'{obj.name}' already has a parent")
    if any(m.type == "ARMATURE" for m in obj.modifiers):
        raise ValueError(f"'{obj.name}' already has an Armature modifier")
    if obj.data.shape_keys:
        raise ValueError(f"'{obj.name}' has shape keys; apply proportion edits in apply mode before rigging")
    if len(obj.data.vertices) > MAX_VERTICES:
        raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
    if bpy.context.view_layer.objects.get(obj.name) != obj:
        raise ValueError(f"'{obj.name}' is not in the current view layer")
    marks, radii = obj.get("humanoid_landmarks"), obj.get("humanoid_radii")
    if marks is None or radii is None:
        raise ValueError(f"'{obj.name}' has no humanoid landmarks; build it with humanoid-base-mesh")
    marks, radii = marks.to_dict(), radii.to_dict()
    fingers = bool(params.get("fingers", False))
    if fingers:
        with_fingers(marks, radii)
    weights_mode = params.get("weights", "distance")
    if weights_mode not in ("distance", "none"):
        raise ValueError("weights must be distance or none")
    limit = params.get("max_influences", 4)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 8:
        raise ValueError("max_influences must be an integer from 1 to 8")
    name = params.get("name") or f"{obj.name}_Rig"
    if bpy.data.objects.get(name) is not None:
        raise ValueError(f"An object named '{name}' already exists")
    table = bone_table(marks, radii, fingers)
    clashing = [bone for bone, *_rest in table if obj.vertex_groups.get(bone)]
    if clashing:
        raise ValueError(f"'{obj.name}' already has vertex groups named like bones: {', '.join(clashing[:5])}")

    rig, controls = make_armature(name, obj, table, marks, bool(params.get("ik", False)))
    groups = {bone: obj.vertex_groups.new(name=bone) for bone, *_rest in table}
    unweighted = len(obj.data.vertices)
    if weights_mode == "distance":
        for index, pairs in enumerate(distance_weights(obj.data, table, marks, radii, limit)):
            for bone, weight in pairs:
                groups[bone].add([index], weight, "REPLACE")
        unweighted = 0
    modifier = obj.modifiers.new("Armature", "ARMATURE")
    modifier.object = rig
    modifier.use_vertex_groups = True
    modifier.use_bone_envelopes = False
    modifier.use_deform_preserve_volume = True
    notes = ["Distance weights are a starting point; check armpits, groin, neck and thumbs"]
    if weights_mode == "none":
        notes = ["Vertex groups are empty; paint weights before posing"]
    if obj.modifiers[0] != modifier:
        if hasattr(obj.modifiers, "move"):  # Blender 4.0 and later
            obj.modifiers.move(len(obj.modifiers) - 1, 0)
        else:
            notes.append("Move the Armature modifier to the top of the stack")
    world = obj.matrix_world.copy()
    obj.parent = rig
    obj.matrix_parent_inverse = rig.matrix_world.inverted()
    obj.matrix_world = world
    return {
        "armature": rig.name,
        "mesh": obj.name,
        "bones": [bone for bone, *_rest in table],
        "control_bones": ["root", *controls],
        "vertex_groups": len(groups),
        "max_influences": limit,
        "unweighted_vertices": unweighted,
        "notes": notes,
    }


try:
    __result__ = humanoid_rig(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
