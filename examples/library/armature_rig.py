"""Build a skeleton from joint positions you give and bind any mesh to it: characters, creatures, props, machines.

Args:
    bones (list): 1 to 200 of {name, head: [x, y, z], tail: [x, y, z], parent?, deform?}. Positions are in
        world space. A parent must be listed before its children. deform=false makes a control bone.
    object (str): Mesh to bind; omit to make the armature only.
    name (str): Armature object name. Default: <object>_Rig, or Rig
    weights (str): auto (Blender's bone heat, for connected organic meshes), distance (each vertex follows the
        nearest bones, works on any mesh), rigid (each separate part of the mesh follows one bone: machines,
        robots, armour) or none. Default: auto
    max_influences (int): Bones per vertex for distance weights, 1 to 8. Default: 4
    ik (list): Optional IK chains {bone, length}: adds a control bone at the tail of `bone`.

Result:
    armature, mesh, bones, control_bones, weights (the method used), unweighted_vertices and notes.
    auto falls back to distance, and says so, when bone heat fails.

Refused when the mesh already has an Armature modifier, a parent or a vertex group named like a bone.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
import numpy as np
from mathutils import Vector

MAX_BONES = 200
MAX_VERTICES = 200000
SHARPNESS = 6.0


def point(value, label):
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or not all(isinstance(v, (int, float)) and math.isfinite(v) and abs(v) <= 1e5 for v in value)
    ):
        raise ValueError(f"{label} must be three finite numbers")
    return Vector(value)


def parse_bones(entries):
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_BONES:
        raise ValueError(f"bones must list 1 to {MAX_BONES} bones")
    bones, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - {"name", "head", "tail", "parent", "deform"}:
            raise ValueError("Each bone is {name, head, tail, parent?, deform?}")
        name = entry.get("name")
        if not isinstance(name, str) or not 0 < len(name.encode()) <= 60 or name in seen:
            raise ValueError("Each bone needs a unique name of at most 60 bytes")
        head, tail = point(entry.get("head"), f"{name}.head"), point(entry.get("tail"), f"{name}.tail")
        if (tail - head).length < 1e-4:
            raise ValueError(f"Bone '{name}' has no length")
        parent = entry.get("parent")
        if parent is not None and parent not in seen:
            raise ValueError(f"The parent of '{name}' must be a bone listed before it")
        seen.add(name)
        bones.append((name, head, tail, parent, bool(entry.get("deform", True))))
    return bones


def parse_ik(chains, bones):
    parents = {name: parent for name, _h, _t, parent, _d in bones}
    parsed = []
    for chain in chains or []:
        if not isinstance(chain, dict) or set(chain) != {"bone", "length"} or chain["bone"] not in parents:
            raise ValueError("Each ik entry is {bone: an existing bone, length: bones in the chain}")
        length, name = chain["length"], chain["bone"]
        depth = 0
        while name is not None:
            depth, name = depth + 1, parents[name]
        if isinstance(length, bool) or not isinstance(length, int) or not 1 <= length <= depth:
            raise ValueError(f"The IK chain from '{chain['bone']}' can be 1 to {depth} bones long")
        if f"{chain['bone']}_ik" in parents:
            raise ValueError(f"A bone named '{chain['bone']}_ik' already exists")
        parsed.append((chain["bone"], length))
    return parsed


class Selection:
    """Make objects active and selected for operators, then put the user's selection back."""

    def __init__(self, active, *others):
        self.active, self.others = active, others

    def __enter__(self):
        layer = bpy.context.view_layer
        self.previous = layer.objects.active
        self.selected = [o for o in layer.objects if o.select_get()]
        for obj in self.selected:
            obj.select_set(False)
        for obj in (self.active, *self.others):
            obj.select_set(True)
        layer.objects.active = self.active

    def __exit__(self, *_error):
        layer = bpy.context.view_layer
        for obj in (self.active, *self.others):
            obj.select_set(False)
        for obj in self.selected:
            if obj.name in layer.objects:
                obj.select_set(True)
        layer.objects.active = self.previous


def make_armature(name, collections, bones, chains):
    data = bpy.data.armatures.new(name)
    rig = bpy.data.objects.new(name, data)
    for collection in collections:
        collection.objects.link(rig)
    controls = []
    try:
        bpy.context.view_layer.update()
        with Selection(rig):
            bpy.ops.object.mode_set(mode="EDIT")
            try:
                for bone, head, tail, parent, deform in bones:
                    edit = data.edit_bones.new(bone)
                    edit.head, edit.tail = head, tail
                    edit.use_deform = deform
                    if parent:
                        edit.parent = data.edit_bones[parent]
                        edit.use_connect = (edit.parent.tail - head).length < 1e-5
                    if not deform:
                        controls.append(bone)
                for bone, _length in chains:
                    source = data.edit_bones[bone]
                    target = data.edit_bones.new(f"{bone}_ik")
                    target.head = source.tail.copy()
                    target.tail = source.tail + Vector((0, 0, max(0.05, source.length * 0.4)))
                    target.use_deform = False
                    controls.append(target.name)
            finally:
                bpy.ops.object.mode_set(mode="OBJECT")
        for bone, length in chains:
            constraint = rig.pose.bones[bone].constraints.new("IK")
            constraint.target, constraint.subtarget = rig, f"{bone}_ik"
            constraint.chain_count = length
    except Exception:
        bpy.data.objects.remove(rig)
        bpy.data.armatures.remove(data)
        raise
    return rig, controls


def world_points(obj):
    mesh = obj.data
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    points = points.reshape(-1, 3).astype(float)
    matrix = np.array(obj.matrix_world)
    return points @ matrix[:3, :3].T + matrix[:3, 3]


def bone_distances(points, deforming):
    columns = []
    for _name, head, tail, _parent, _deform in deforming:
        a, ab = np.array(head), np.array(tail - head)
        t = np.clip((points - a) @ ab / float(ab @ ab), 0.0, 1.0)
        columns.append(np.linalg.norm(points - a - t[:, None] * ab, axis=1))
    return np.stack(columns, axis=1)


def parts_of(mesh):
    """Label each vertex with the connected piece of the mesh it belongs to."""
    edges = np.empty(len(mesh.edges) * 2, dtype=np.int32)
    mesh.edges.foreach_get("vertices", edges)
    a, b = edges.reshape(-1, 2).T
    part = np.arange(len(mesh.vertices))
    while True:
        before = part.copy()
        np.minimum.at(part, a, part[b])
        np.minimum.at(part, b, part[a])
        part = part[part]
        if np.array_equal(part, before):
            return part


def computed_weights(obj, deforming, method, limit):
    """{bone: {weight: [vertex indices]}} so that groups are filled in few calls."""
    distances = bone_distances(world_points(obj), deforming)
    result = {name: {} for name, *_rest in deforming}
    if method == "rigid":
        parts = parts_of(obj.data)
        for label in np.unique(parts):
            members = np.flatnonzero(parts == label)
            bone = deforming[int(np.argmin(distances[members].mean(axis=0)))][0]
            result[bone].setdefault(1.0, []).extend(members.tolist())
        return result
    nearest = np.argsort(distances, axis=1, kind="stable")[:, :limit]
    chosen = np.take_along_axis(distances, nearest, axis=1)
    scale = np.maximum(chosen[:, :1], 1e-4)
    raw = np.exp(-SHARPNESS * (chosen - chosen[:, :1]) / scale)
    raw[raw <= 0.02] = 0.0
    raw /= raw.sum(axis=1, keepdims=True)
    for vertex, (bones, weights) in enumerate(zip(nearest.tolist(), np.round(raw, 3).tolist(), strict=True)):
        for bone, weight in zip(bones, weights, strict=True):
            if weight > 0:
                result[deforming[bone][0]].setdefault(weight, []).append(vertex)
    return result


def unweighted(obj, names):
    groups = {group.index for group in obj.vertex_groups if group.name in names}
    return sum(1 for v in obj.data.vertices if not any(g.group in groups and g.weight > 0 for g in v.groups))


def auto_weights(obj, rig):
    """Blender's bone heat. Returns whether every vertex received a weight."""
    names = {bone.name for bone in rig.data.bones if bone.use_deform}
    with Selection(rig, obj):
        try:
            bpy.ops.object.parent_set(type="ARMATURE_AUTO")
        except RuntimeError:
            return False
    return unweighted(obj, names) == 0


def unbind(obj):
    for modifier in [m for m in obj.modifiers if m.type == "ARMATURE"]:
        obj.modifiers.remove(modifier)
    world = obj.matrix_world.copy()
    obj.parent = None
    obj.matrix_world = world


def armature_rig(params):
    bones = parse_bones(params.get("bones"))
    chains = parse_ik(params.get("ik"), bones)
    method = params.get("weights", "auto")
    if method not in ("auto", "distance", "rigid", "none"):
        raise ValueError("weights must be auto, distance, rigid or none")
    limit = params.get("max_influences", 4)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 8:
        raise ValueError("max_influences must be an integer from 1 to 8")
    obj = None
    deforming = [bone for bone in bones if bone[4]]
    if params.get("object"):
        obj = bpy.data.objects.get(params["object"])
        if obj is None or obj.type != "MESH":
            raise ValueError(f"'{params['object']}' is not a mesh object")
        if obj.mode != "OBJECT" or obj.library or obj.data.library:
            raise ValueError(f"'{obj.name}' must be a local mesh in Object Mode")
        if obj.parent is not None or any(m.type == "ARMATURE" for m in obj.modifiers):
            raise ValueError(f"'{obj.name}' already has a parent or an Armature modifier")
        if len(obj.data.vertices) > MAX_VERTICES:
            raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
        if bpy.context.view_layer.objects.get(obj.name) != obj:
            raise ValueError(f"'{obj.name}' is not in the current view layer")
        clashing = [name for name, *_rest in bones if obj.vertex_groups.get(name)]
        if clashing:
            raise ValueError(f"'{obj.name}' already has vertex groups named like bones: {', '.join(clashing[:5])}")
        if method != "none" and not deforming:
            raise ValueError("No bone deforms; set deform=true on at least one")
    name = params.get("name") or (f"{obj.name}_Rig" if obj else "Rig")
    if bpy.data.objects.get(name) is not None:
        raise ValueError(f"An object named '{name}' already exists")

    collections = obj.users_collection if obj else [bpy.context.scene.collection]
    rig, controls = make_armature(name, collections, bones, chains)
    notes, used, missing = [], None, None
    if obj is not None:
        names = {bone[0] for bone in deforming}
        used = method
        if method == "auto":
            bpy.context.view_layer.update()
            if not auto_weights(obj, rig):
                unbind(obj)
                for group in [g for g in obj.vertex_groups if g.name in names]:
                    obj.vertex_groups.remove(group)
                used = "distance"
                notes.append("Bone heat could not weight every vertex, so distance weights were used instead")
        if used != "auto":
            groups = {bone: obj.vertex_groups.new(name=bone) for bone, *_rest in deforming}
            if used != "none":
                for bone, batches in computed_weights(obj, deforming, used, limit).items():
                    for weight, indices in batches.items():
                        groups[bone].add(indices, weight, "REPLACE")
            modifier = obj.modifiers.new("Armature", "ARMATURE")
            modifier.object = rig
            world = obj.matrix_world.copy()
            obj.parent = rig
            obj.matrix_parent_inverse = rig.matrix_world.inverted()
            obj.matrix_world = world
        missing = unweighted(obj, names)
        if used == "none":
            notes.append("Vertex groups are empty; paint weights before posing")
        elif used != "rigid":
            notes.append("Pose each joint and look; weights near neighbouring limbs may need cleanup")
    return {
        "armature": rig.name,
        "mesh": obj.name if obj else None,
        "bones": [bone[0] for bone in bones],
        "control_bones": controls,
        "weights": used,
        "unweighted_vertices": missing,
        "notes": notes,
    }


try:
    __result__ = armature_rig(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
