"""Build a humanoid armature from stored landmarks and bind the mesh with deterministic weights.

Args:
    object (str): Mesh with the "humanoid_landmarks" and "humanoid_radii" custom properties, as made
        by humanoid-base-mesh (apply proportion edits first).
    name (str): Armature object name. Default: "<object>_Rig"
    weights (str): distance (smooth weights from each bone's distance and thickness), or none (bind
        with empty groups to paint later). Default: distance
    max_influences (int): Bones per vertex, 1 to 8. Default: 4
    ik (bool): Add IK targets and poles for arms and legs (not deforming). Default: false

Result:
    armature, mesh, bones (deforming bone names), control_bones, vertex_groups, max_influences,
    unweighted_vertices and notes.

Bones (Z up, figure facing -Y): root at the soles (not deforming), then hips, spine, chest, neck,
head, and per side shoulder, upper_arm, forearm, hand, thumb, thigh, shin, foot, toe with .L/.R
suffixes. Every bone's Z axis points forward (-Y), or up for the feet and toes, so mirrored bones
rotate symmetrically. The rest pose is the mesh's own pose. The mesh is parented to the armature
with an Armature modifier first in its stack; vertex groups are named after the bones.

Distance weights are deterministic but not production quality: armpits, groin, the neck and
the thumb usually need manual cleanup, and nothing prevents candy-wrapper twisting at the wrist.
Refused when the mesh already has an Armature modifier, a parent, or shape keys.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
from mathutils import Vector

MAX_VERTICES = 200000
SHARPNESS = 7.0  # higher keeps each vertex closer to one bone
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


def bone_table(marks, radii):
    table = []
    for bone, head, tail, parent in CENTRE:
        table.append((bone, head, tail, parent))
    for side in ("L", "R"):
        for bone, head, tail, parent in SIDE:
            parent_name = parent if parent in ("chest", "hips") else f"{parent}.{side}"
            table.append((f"{bone}.{side}", f"{head}.{side}", f"{tail}.{side}", parent_name))
    missing = sorted({name for _b, h, t, _p in table for name in (h, t) if name not in marks or name not in radii})
    if missing:
        raise ValueError(f"The landmarks lack {', '.join(missing[:6])}; build the mesh with humanoid-base-mesh")
    return table


def segment_distance(point, a, b):
    ab = b - a
    t = 0.0 if ab.length_squared == 0 else max(0.0, min(1.0, (point - a).dot(ab) / ab.length_squared))
    return (point - (a + ab * t)).length


def distance_weights(mesh, table, marks, radii, limit):
    """Soft-min of distance over thickness: one bone inside a limb, blended across joints."""
    bones = [
        (bone, Vector(marks[head]), Vector(marks[tail]), max(1e-4, (radii[head] + radii[tail]) / 2))
        for bone, head, tail, _parent in table
    ]
    result = []
    for vertex in mesh.vertices:
        scores = sorted((segment_distance(vertex.co, a, b) / r, bone) for bone, a, b, r in bones)[:limit]
        best = scores[0][0]
        raw = [(bone, math.exp(-SHARPNESS * (score - best))) for score, bone in scores]
        raw = [(bone, w) for bone, w in raw if w > 0.01]
        total = sum(w for _b, w in raw)
        result.append([(bone, w / total) for bone, w in raw])
    return result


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
    weights_mode = params.get("weights", "distance")
    if weights_mode not in ("distance", "none"):
        raise ValueError("weights must be distance or none")
    limit = params.get("max_influences", 4)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 8:
        raise ValueError("max_influences must be an integer from 1 to 8")
    name = params.get("name") or f"{obj.name}_Rig"
    if bpy.data.objects.get(name) is not None:
        raise ValueError(f"An object named '{name}' already exists")
    clashing = [bone for bone, *_rest in bone_table(marks, radii) if obj.vertex_groups.get(bone)]
    if clashing:
        raise ValueError(f"'{obj.name}' already has vertex groups named like bones: {', '.join(clashing[:5])}")

    table = bone_table(marks, radii)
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
