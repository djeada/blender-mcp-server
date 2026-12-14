"""Add named attachment sockets (hand, head, back) to a humanoid armature and attach equipment to them.

A socket is a short bone that does not deform anything, named "socket_<place>" and parented to the bone it follows. Bones
are the one form of socket that survives every export (glTF, FBX), so a game engine finds "socket_hand.R" in the
skeleton and attaches whatever it likes. Equipment is bone-parented to the socket, so it follows the pose and the clip.

Args:
    operation (str): add, list, equip or release. Default: list
    armature (str): Armature object with humanoid bone names (as made by humanoid-rig). Required
    sockets (list[str]): add: which to make, from hand.L, hand.R, head, back. Default: all four
    on_exists (str): add: error, or replace (sockets that hold no equipment are rebuilt). Default: error
    item (str): equip, release: the object to attach or let go. Required for both
    socket (str): equip: a socket by place ("hand.R") or bone name ("socket_hand.R"). Required
    offset (list[float]): equip: three numbers, metres in the socket's own axes. Default: [0, 0, 0]
    rotation (list[float]): equip: three numbers, degrees about X, Y and Z of the socket's axes. Default: [0, 0, 0]
    replace (bool): equip: take the item from whatever it is parented to now. Default: false

Result (every operation gives operation and armature, then):
    add: sockets (name, bone, parent, position), created, replaced, notes.
    list: sockets (name, parent, position, world_position, items), count.
    equip: item, socket, parent, position (world), offset, rotation.
    release: item, socket, position (world).

The sockets sit where equipment belongs: the hand sockets 40% of the way along each hand bone (the palm), the head
socket at the middle of the head bone, and the back socket on the back at chest height (on the surface of the bound
mesh when there is one, else a body depth of 5% of the figure's height behind the chest bone).
Every socket's axes are the figure's in the rest pose: Z up, facing -Y, X toward the figure's left. An item that
is modelled upright and facing -Y therefore stands upright in the rest pose with offset and rotation at zero, and
turns with the bone from there. Aim a held item with rotation. An item keeps its own scale.
Equip puts the item's origin at the socket (plus offset) in the pose the rig has at that moment, and the item
keeps that place relative to the socket in every pose and every frame after.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree

OPERATIONS = ("list", "add", "equip", "release")
KNOWN = {"operation", "armature", "sockets", "on_exists", "item", "socket", "offset", "rotation", "replace"}
PLACES = ("hand.L", "hand.R", "head", "back")
PARENT = {"hand.L": "hand.L", "hand.R": "hand.R", "head": "head", "back": "chest"}
PREFIX = "socket_"
GRIP = 0.4  # how far along the hand bone the palm is
BODY_DEPTH = 0.05  # of the figure's height: chest bone to back, when no mesh says otherwise
MAX_OFFSET = 10.0
MAX_VERTICES = 2_000_000


# --- arguments


def read_arguments(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    operation = args.get("operation", "list")
    if operation not in OPERATIONS:
        raise ValueError(f"'operation' must be one of {', '.join(OPERATIONS)}")
    if not isinstance(args.get("armature"), str) or not 1 <= len(args["armature"]) <= 63:
        raise ValueError("'armature' must be the name of an armature object")
    wanted = {"operation": operation, "armature": args["armature"]}
    sockets = args.get("sockets", list(PLACES))
    if (
        not isinstance(sockets, list)
        or not sockets
        or len(set(sockets)) != len(sockets)
        or any(place not in PLACES for place in sockets)
    ):
        raise ValueError(f"'sockets' must be a list of different places from {', '.join(PLACES)}")
    wanted["sockets"] = sockets
    policy = args.get("on_exists", "error")
    if policy not in ("error", "replace"):
        raise ValueError("'on_exists' must be error or replace")
    wanted["on_exists"] = policy
    for key in ("item", "socket"):
        if args.get(key) is not None:
            if not isinstance(args[key], str) or not 1 <= len(args[key]) <= 63:
                raise ValueError(f"'{key}' must be a name of 1 to 63 characters")
            wanted[key] = args[key]
    if operation in ("equip", "release") and "item" not in wanted:
        raise ValueError(f"'item' is required to {operation}")
    if operation == "equip" and "socket" not in wanted:
        raise ValueError("'socket' is required to equip")
    for key, limit in (("offset", MAX_OFFSET), ("rotation", 3600.0)):
        value = args.get(key, [0.0, 0.0, 0.0])
        if (
            not isinstance(value, list)
            or len(value) != 3
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)
            or any(abs(v) > limit for v in value)
        ):
            raise ValueError(f"'{key}' must be three numbers, each at most {limit:g} in size")
        wanted[key] = [float(v) for v in value]
    if not isinstance(args.get("replace", False), bool):
        raise ValueError("'replace' must be true or false")
    wanted["replace"] = args.get("replace", False)
    return wanted


# --- reading the rig


def armature_of(name):
    rig = bpy.data.objects.get(name)
    if rig is None or rig.type != "ARMATURE":
        raise ValueError(f"No armature object named '{name}'")
    return rig


def socket_bones(rig):
    return [bone for bone in rig.data.bones if bone.name.startswith(PREFIX)]


def holders(rig, bone_name):
    """Objects parented to a bone of this rig."""
    return [o for o in bpy.data.objects if o.parent == rig and o.parent_type == "BONE" and o.parent_bone == bone_name]


def rig_height(rig):
    return max(max(b.head_local.z, b.tail_local.z) for b in rig.data.bones) - min(
        min(b.head_local.z, b.tail_local.z) for b in rig.data.bones
    )


def bound_surfaces(rig):
    """BVH trees of the meshes this rig deforms, built from their rest-pose faces in the rig's own space."""
    trees, total = [], 0
    for obj in bpy.data.objects:
        if obj.type != "MESH" or not any(m.type == "ARMATURE" and m.object == rig for m in obj.modifiers):
            continue
        total += len(obj.data.vertices)
        if total > MAX_VERTICES:
            return []
        to_rig = rig.matrix_world.inverted() @ obj.matrix_world
        points = [to_rig @ v.co for v in obj.data.vertices]
        trees.append(BVHTree.FromPolygons(points, [p.vertices[:] for p in obj.data.polygons]))
    return trees


def farthest_back(trees, origin):
    """How far the outermost surface behind a point is, going toward +Y; None when nothing is in the way."""
    reach, found = 0.0, None
    for _ in range(8):  # a pack or a cape adds surfaces behind the body
        hits = [
            h
            for h in (
                tree.ray_cast(origin + Vector((0.0, reach + 1e-4, 0.0)), Vector((0.0, 1.0, 0.0))) for tree in trees
            )
            if h[0] is not None
        ]
        if not hits:
            break
        reach += 1e-4 + min(h[3] for h in hits)
        found = reach
    return found


def place_of(rig, place, height, trees):
    """Where a socket goes, in the rig's rest space, and a note when it had to guess."""
    follow = rig.data.bones[PARENT[place]]
    if place.startswith("hand"):
        return follow.head_local + (follow.tail_local - follow.head_local) * GRIP, None
    centre = (follow.head_local + follow.tail_local) / 2
    if place == "head":
        return centre, None
    depth = farthest_back(trees, centre) if trees else None
    if depth is None:
        return centre + Vector(
            (0.0, BODY_DEPTH * height, 0.0)
        ), "no bound mesh to measure: the back socket sits a typical body depth behind the chest bone"
    return centre + Vector((0.0, depth, 0.0)), None


def listed(rig, bone):
    world = rig.matrix_world @ rig.pose.bones[bone.name].matrix
    return {
        "name": bone.name,
        "parent": bone.parent.name if bone.parent else None,
        "position": [round(v, 5) for v in bone.head_local],
        "world_position": [round(v, 5) for v in world.translation],
        "items": sorted(o.name for o in holders(rig, bone.name)),
    }


def listing(wanted):
    rig = armature_of(wanted["armature"])
    sockets = [listed(rig, bone) for bone in socket_bones(rig)]
    return {"operation": "list", "armature": rig.name, "sockets": sockets, "count": len(sockets)}


# --- add


def adding(wanted):
    rig = armature_of(wanted["armature"])
    data = rig.data
    if rig.mode != "OBJECT":
        raise ValueError(f"'{rig.name}' is in {rig.mode.lower()} mode: switch to object mode first")
    wanted_bones = [(PREFIX + place, place) for place in wanted["sockets"]]
    for _, place in wanted_bones:
        if data.bones.get(PARENT[place]) is None:
            raise ValueError(f"'{rig.name}' has no bone '{PARENT[place]}': sockets need humanoid-rig's bone names")
    present = [name for name, _ in wanted_bones if data.bones.get(name)]
    if present and wanted["on_exists"] == "error":
        raise ValueError(f"'{rig.name}' already has {', '.join(present)}; pass on_exists replace to rebuild them")
    for name in present:
        taken = holders(rig, name)
        if taken:
            raise ValueError(f"{name} holds {', '.join(sorted(o.name for o in taken))}: release it first")
    bpy.context.view_layer.update()
    height = rig_height(rig)
    trees = bound_surfaces(rig) if "back" in wanted["sockets"] else []
    spots = {place: place_of(rig, place, height, trees) for _, place in wanted_bones}
    length = max(0.02, 0.025 * height)
    view_layer = bpy.context.view_layer
    previous_active = view_layer.objects.active
    previous_selection = [o for o in view_layer.objects if o.select_get()]
    try:
        for other in previous_selection:
            other.select_set(False)
        view_layer.objects.active = rig
        rig.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            for name in present:
                data.edit_bones.remove(data.edit_bones[name])
            for name, place in wanted_bones:
                edit = data.edit_bones.new(name)
                edit.head = spots[place][0]
                # along +Y with no roll, which makes the bone's axes those of the rest pose
                edit.tail = spots[place][0] + Vector((0.0, length, 0.0))
                edit.roll = 0.0
                edit.parent = data.edit_bones[PARENT[place]]
                edit.use_connect = False
                edit.use_deform = False
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")
    finally:
        rig.select_set(False)
        for other in previous_selection:
            if other.name in view_layer.objects:
                other.select_set(True)
        view_layer.objects.active = previous_active
    notes = sorted({spots[place][1] for _, place in wanted_bones if spots[place][1]})
    return {
        "operation": "add",
        "armature": rig.name,
        "sockets": [
            {
                "name": name,
                "bone": name,
                "parent": PARENT[place],
                "position": [round(v, 5) for v in data.bones[name].head_local],
            }
            for name, place in wanted_bones
        ],
        "created": [name for name, _ in wanted_bones if name not in present],
        "replaced": present,
        "notes": notes,
    }


# --- equip and release


def socket_named(rig, name):
    bone = rig.data.bones.get(name if name.startswith(PREFIX) else PREFIX + name)
    if bone is None:
        have = ", ".join(b.name for b in socket_bones(rig)) or "none"
        raise ValueError(f"'{rig.name}' has no socket '{name}' (it has: {have}). Add it with operation add")
    return bone


def item_of(name, rig):
    item = bpy.data.objects.get(name)
    if item is None:
        raise ValueError(f"No object named '{name}'")
    cursor = rig
    while cursor is not None:  # a rig carried by the item would make a loop
        if cursor == item:
            raise ValueError(f"'{item.name}' is '{rig.name}' or carries it: it cannot be attached to its own socket")
        cursor = cursor.parent
    return item


def equipping(wanted):
    rig = armature_of(wanted["armature"])
    bone = socket_named(rig, wanted["socket"])
    item = item_of(wanted["item"], rig)
    if item.parent is not None and not wanted["replace"]:
        raise ValueError(f"'{item.name}' is already parented to '{item.parent.name}'; pass replace to take it")
    view_layer = bpy.context.view_layer
    view_layer.update()
    scale = item.matrix_world.to_scale()
    pose = rig.matrix_world @ rig.pose.bones[bone.name].matrix
    local = (
        Matrix.Translation(Vector(wanted["offset"]))
        @ Euler([math.radians(a) for a in wanted["rotation"]], "XYZ").to_matrix().to_4x4()
    )
    desired = pose @ local @ Matrix.Diagonal((*scale, 1.0))
    item.parent = None
    item.matrix_parent_inverse = Matrix.Identity(4)
    item.parent = rig
    item.parent_type = "BONE"
    item.parent_bone = bone.name
    view_layer.update()
    # Blender places a bone's children from the bone's tail, whatever the pose: ask it rather than assume
    item.matrix_basis = Matrix.Identity(4)
    view_layer.update()
    carried = item.matrix_world.copy()
    item.matrix_parent_inverse = carried.inverted() @ desired
    item.matrix_basis = Matrix.Identity(4)
    view_layer.update()
    return {
        "operation": "equip",
        "armature": rig.name,
        "item": item.name,
        "socket": bone.name,
        "parent": rig.name,
        "position": [round(v, 5) for v in item.matrix_world.translation],
        "offset": wanted["offset"],
        "rotation": wanted["rotation"],
    }


def releasing(wanted):
    rig = armature_of(wanted["armature"])
    item = bpy.data.objects.get(wanted["item"])
    if item is None:
        raise ValueError(f"No object named '{wanted['item']}'")
    if item.parent != rig or item.parent_type != "BONE" or not item.parent_bone.startswith(PREFIX):
        raise ValueError(f"'{item.name}' is not attached to a socket of '{rig.name}'")
    socket = item.parent_bone
    bpy.context.view_layer.update()
    world = item.matrix_world.copy()
    item.parent = None
    item.parent_type = "OBJECT"
    item.parent_bone = ""
    item.matrix_parent_inverse = Matrix.Identity(4)
    item.matrix_world = world
    bpy.context.view_layer.update()
    return {
        "operation": "release",
        "armature": rig.name,
        "item": item.name,
        "socket": socket,
        "position": [round(v, 5) for v in item.matrix_world.translation],
    }


def humanoid_sockets(args):
    wanted = read_arguments(args)
    handler = {"list": listing, "add": adding, "equip": equipping, "release": releasing}[wanted["operation"]]
    return handler(wanted)


try:
    __result__ = humanoid_sockets(args)
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
