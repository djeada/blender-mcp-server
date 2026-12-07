"""Move a humanoid's joints to given positions, for example to match a reference, and bend the mesh to follow.

Args:
    object (str): Mesh with "humanoid_landmarks" and "humanoid_radii" (humanoid-base-mesh), not yet rigged.
    joints (dict): Joint name to [x, y, z] in object space. Names: pelvis, spine, chest, upper_chest,
        neck_top, crown_top, and clavicle, shoulder, elbow, wrist, thumb, thumb_tip, fingers_tip, hip, knee,
        ankle, ball, toe. A paired name without .L or .R gives the left (+X) joint and mirrors it to the right.

Result:
    name, moved (joints that changed place), joints (every joint's new position), affected,
    max_displacement, max_edge_stretch, symmetry_error (null when not symmetric) and warnings.

Joints you do not give keep their offset from the joint before them, so moving an elbow carries the forearm
and hand with it; the hand and thumb also turn with the forearm. Each bone turns and stretches along its own
length, and cross-sections keep their thickness: use humanoid-proportions for bulk. Vertices follow the
nearest bones along the surface, blended across joints. The mesh and its stored landmarks are changed, so
rig and fit armor afterwards. Large turns can pinch a joint; check with blender_view_capture.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.kdtree import KDTree

MAX_VERTICES = 200000
SHARPNESS = 7.0  # higher keeps each vertex closer to one bone
INFLUENCES = 4
CENTRE = ("pelvis", "spine", "chest", "upper_chest", "neck_top", "crown_top")
PAIRED = (
    "clavicle",
    "shoulder",
    "elbow",
    "wrist",
    "thumb",
    "thumb_tip",
    "fingers_tip",
    "hip",
    "knee",
    "ankle",
    "ball",
    "toe",
)
# Each joint after the one it hangs from. Paired joints take their side's suffix.
CHAIN = (
    ("spine", "pelvis"),
    ("chest", "spine"),
    ("upper_chest", "chest"),
    ("neck_top", "upper_chest"),
    ("crown_top", "neck_top"),
    ("clavicle", "upper_chest"),
    ("shoulder", "clavicle"),
    ("elbow", "shoulder"),
    ("wrist", "elbow"),
    ("fingers_tip", "wrist"),
    ("thumb", "wrist"),
    ("thumb_tip", "thumb"),
    ("hip", "pelvis"),
    ("knee", "hip"),
    ("ankle", "knee"),
    ("ball", "ankle"),
    ("toe", "ball"),
)
HAND = ("fingers_tip", "thumb", "thumb_tip")  # these turn with the forearm
# bone, from, to, bone it hangs from (humanoid-rig's skeleton)
CENTRE_BONES = (
    ("hips", "pelvis", "spine", None),
    ("spine", "spine", "chest", "hips"),
    ("chest", "chest", "upper_chest", "spine"),
    ("neck", "upper_chest", "neck_top", "chest"),
    ("head", "neck_top", "crown_top", "neck"),
)
SIDE_BONES = (
    ("shoulder", "clavicle", "shoulder", "chest"),
    ("upper_arm", "shoulder", "elbow", "shoulder"),
    ("forearm", "elbow", "wrist", "upper_arm"),
    ("hand", "wrist", "fingers_tip", "forearm"),
    ("thumb", "thumb", "thumb_tip", "hand"),
    ("thigh", "hip", "knee", "hips"),
    ("shin", "knee", "ankle", "thigh"),
    ("foot", "ankle", "ball", "shin"),
    ("toe", "ball", "toe", "foot"),
)
# Landmarks that are not joints move with one bone.
CARRIED = {"jaw": "head", "head": "head", "crown": "head", "brow": "head", "chin": "head", "neck": "neck"}
CARRIED_PAIRED = {"eye": "head", "ear": "head", "palm": "hand", "heel": "foot"}
CARRIED_PAIRED.update(
    {f"{finger}_{part}": "hand" for finger in ("index", "middle", "ring", "pinky") for part in ("base", "mid", "tip")}
)


def sided(name, side):
    return name if name in CENTRE else f"{name}.{side}"


def bone_table():
    table = list(CENTRE_BONES)
    for side in "LR":
        for bone, head, tail, parent in SIDE_BONES:
            above = parent if parent in ("chest", "hips") else f"{parent}.{side}"
            table.append((f"{bone}.{side}", f"{head}.{side}", f"{tail}.{side}", above))
    return sorted(table)  # ties between equally near bones go to the first name


def editable_mesh(name):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{name}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{name}' must be in Object Mode")
    if obj.library or obj.data.library:
        raise ValueError(f"'{name}' is linked from another file")
    if obj.data.users - int(obj.data.use_fake_user) > 1:
        raise ValueError(f"'{name}' shares its mesh data with other objects; make it single-user first")
    if obj.data.shape_keys:
        raise ValueError(f"'{name}' has shape keys; place joints before adding them, or apply them first")
    if any(m.type == "ARMATURE" for m in obj.modifiers):
        raise ValueError(f"'{name}' is already rigged; place joints before humanoid-rig")
    if len(obj.data.vertices) > MAX_VERTICES:
        raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
    return obj


def requested(joints, marks):
    """Return {joint: position} with both sides spelled out."""
    if not isinstance(joints, dict) or not joints:
        raise ValueError("joints must map at least one joint name to [x, y, z]")
    wanted, explicit = {}, {}
    for name, value in joints.items():
        base, _dot, side = name.partition(".")
        if not (base in CENTRE and not side) and not (base in PAIRED and side in ("", "L", "R")):
            raise ValueError(f"Unknown joint '{name}'. Joints are {', '.join(CENTRE + PAIRED)}")
        if (
            not isinstance(value, (list, tuple))
            or len(value) != 3
            or not all(isinstance(v, (int, float)) and math.isfinite(v) and abs(v) <= 1e3 for v in value)
        ):
            raise ValueError(f"joints.{name} must be three finite numbers no larger than 1000")
        position = Vector(value)
        if base in CENTRE or side:
            explicit[name] = position
        else:
            if position.x < 0:
                raise ValueError(f"joints.{name} gives the left joint, so its x cannot be negative; or use {name}.R")
            wanted[f"{name}.L"] = position
            wanted[f"{name}.R"] = Vector((-position.x, position.y, position.z))
    wanted.update(explicit)  # a sided name wins over the pair
    missing = sorted(n for n in wanted if n not in marks)
    if missing:
        raise ValueError(f"The landmarks lack {', '.join(missing[:6])}; build the mesh with humanoid-base-mesh")
    return wanted


def turn(old_from, old_to, new_from, new_to):
    old, new = old_to - old_from, new_to - new_from
    if old.length < 1e-9 or new.length < 1e-9:
        return Matrix.Identity(3)
    return old.rotation_difference(new).to_matrix()


def placed(marks, wanted):
    """New joint positions: the given ones, and the rest carried along from the joint before them."""
    joints = {"pelvis": wanted.get("pelvis", marks["pelvis"]).copy()}
    for side in "LR":
        for name, above in CHAIN:
            key, parent = sided(name, side), sided(above, side)
            if key in joints:
                continue
            if key in wanted:
                joints[key] = wanted[key].copy()
                continue
            offset = marks[key] - marks[parent]
            if name in HAND:
                elbow, wrist = f"elbow.{side}", f"wrist.{side}"
                offset = turn(marks[elbow], marks[wrist], joints[elbow], joints[wrist]) @ offset
            joints[key] = joints[parent] + offset
    return joints


def bone_transform(old_head, old_tail, new_head, new_tail):
    """How one bone moves: its swing, the ends of the old bone, and the change of length."""
    old, new = old_tail - old_head, new_tail - new_head
    if old.length < 1e-9 or new.length < 1e-9:
        return Matrix.Identity(3), old_head, new_head, Vector((0, 0, 1)), 0.0, 0.0
    swing = old.rotation_difference(new).to_matrix()
    return swing, old_head, new_head, old.normalized(), old.length, new.length - old.length


def moved_by(transform, points):
    """Apply a bone's move to rows of points. Only what lies between the joints stretches; past them it is rigid."""
    swing, origin, target, along, length, longer = transform
    local = points - np.array(origin)
    if length:
        along = np.array(along)
        local = local + np.outer(np.clip(local @ along / length, 0.0, 1.0) * longer, along)
    return local @ np.array(swing).T + np.array(target)


def segment_distances(points, a, b):
    """Distance from every row of points to the segment from a to b."""
    a, b = np.array(a, dtype=float), np.array(b, dtype=float)
    ab = b - a
    length = float(ab @ ab)
    t = np.clip((points - a) @ ab / length, 0.0, 1.0) if length else np.zeros(len(points))
    return np.linalg.norm(points - a - t[:, None] * ab, axis=1)


def bone_scores(points, table, marks, radii):
    """Distance over thickness from every vertex (row) to every bone (column)."""
    columns = []
    for bone, head, tail, _parent in table:
        score = segment_distances(points, marks[head], marks[tail]) / max(1e-4, (radii[head] + radii[tail]) / 2)
        if bone == "head":  # face, jaw and skull lie far from the bone, near the neck
            for start, end, radius in (("jaw", "chin", "jaw"), ("brow", "chin", "head"), ("head", "crown", "head")):
                if start in marks and end in marks and radius in radii:
                    # The skull itself reaches further from its axis than the face from the chin.
                    reach = max(1e-4, radii[radius] * (1.2 if end == "crown" else 0.95))
                    np.minimum(score, segment_distances(points, marks[start], marks[end]) / reach, out=score)
        columns.append(score)
    return np.stack(columns, axis=1)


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
    """Give patches that the surface does not connect to their bone's part of the skeleton to their neighbours."""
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
        order = np.lexsort((scores[vertex, label], vertex))
        vertex, label = vertex[order], label[order]
        first = np.concatenate([[True], vertex[1:] != vertex[:-1]])
        owners[vertex[first]] = label[first]
        stray[vertex[first]] = False
    return owners


def deformed(points, edges, table, marks, radii, joints):
    a, b = edges.T
    scores = bone_scores(points, table, marks, radii)
    index = {bone: i for i, (bone, *_rest) in enumerate(table)}
    near = np.eye(len(table), dtype=bool)
    for bone, _head, _tail, parent in table:
        if parent:
            near[index[bone], index[parent]] = near[index[parent], index[bone]] = True
    related = (near.astype(int) @ near.astype(int)) > 0  # at most two joints apart
    owners = follow_surface(np.argmin(scores, axis=1), scores, related, a, b)
    allowed = np.where(related[owners], scores, np.inf)
    nearest = np.argsort(allowed, axis=1, kind="stable")[:, :INFLUENCES]
    chosen = np.take_along_axis(allowed, nearest, axis=1)
    raw = np.exp(-SHARPNESS * (chosen - chosen[:, :1]))
    raw[raw <= 0.01] = 0.0
    weights = np.zeros_like(scores)
    np.put_along_axis(weights, nearest, raw / raw.sum(axis=1, keepdims=True), axis=1)

    moves = np.zeros_like(points)
    transforms = {}
    for column, (bone, head, tail, _parent) in enumerate(table):
        transforms[bone] = bone_transform(marks[head], marks[tail], joints[head], joints[tail])
        moves += weights[:, column : column + 1] * (moved_by(transforms[bone], points) - points)
    return points + moves, transforms


def mirror_pairs(points, tolerance):
    """Each vertex's mirror across X = 0, or None when the mesh is not symmetric."""
    tree = KDTree(len(points))
    for index, position in enumerate(points.tolist()):
        tree.insert(position, index)
    tree.balance()
    pairs = []
    for x, y, z in points.tolist():
        _co, index, distance = tree.find((-x, y, z))
        if distance > tolerance:
            return None
        pairs.append(index)
    return np.array(pairs, dtype=np.int64)


def place(params):
    obj = editable_mesh(params["object"])
    mesh = obj.data
    stored, radii = obj.get("humanoid_landmarks"), obj.get("humanoid_radii")
    if stored is None or radii is None:
        raise ValueError(f"'{obj.name}' has no humanoid landmarks; build it with humanoid-base-mesh")
    marks = {key: Vector(value) for key, value in stored.to_dict().items()}
    radii = radii.to_dict()
    table = bone_table()
    needed = {name for _bone, head, tail, _parent in table for name in (head, tail)}
    missing = sorted(name for name in needed if name not in marks or name not in radii)
    if missing:
        raise ValueError(f"The landmarks lack {', '.join(missing[:6])}; build the mesh with humanoid-base-mesh")
    wanted = requested(params.get("joints"), marks)
    joints = placed(marks, wanted)
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    points = points.reshape(-1, 3).astype(float)
    size = max(float(np.abs(points).max(initial=0.0)), 1e-6)
    short = [bone for bone, head, tail, _p in table if (joints[tail] - joints[head]).length < 1e-4 * size]
    if short:
        raise ValueError(f"These positions leave no length for: {', '.join(short)}")

    edges = np.empty(len(mesh.edges) * 2, dtype=np.int32)
    mesh.edges.foreach_get("vertices", edges)
    edges = edges.reshape(-1, 2).astype(int)
    after, transforms = deformed(points, edges, table, marks, radii, joints)

    warnings = []
    mirrored = all(
        (joints[n] - Vector((-joints[o].x, joints[o].y, joints[o].z))).length < 1e-5 * size
        for n, o in [(c, c) for c in CENTRE] + [(f"{p}.L", f"{p}.R") for p in PAIRED]
    )
    pairs = mirror_pairs(points, 1e-4 * size)
    flip = np.array([-1.0, 1.0, 1.0])
    if mirrored and pairs is not None:
        after = (after + after[pairs] * flip) / 2  # rounding and ties must not break the symmetry
    elif not mirrored:
        warnings.append("The two sides were given different positions, so the mesh is no longer symmetric")

    lengths = np.linalg.norm(points[edges[:, 0]] - points[edges[:, 1]], axis=1)
    real = lengths > 1e-9
    stretched = np.linalg.norm(after[edges[:, 0]] - after[edges[:, 1]], axis=1)[real] / lengths[real]
    stretch = float(stretched.max(initial=1.0))
    if stretch > 3:
        warnings.append("Edges stretched more than threefold; look at the joints, or move them less at once")
    distances = np.linalg.norm(after - points, axis=1)

    updated = dict(joints)
    carried = dict(CARRIED)
    for name, bone in CARRIED_PAIRED.items():
        for side in "LR":  # the head is one bone; hands and feet come in pairs
            carried[f"{name}.{side}"] = bone if bone == "head" else f"{bone}.{side}"
    for name, position in marks.items():
        if name in updated:
            continue
        if name in carried:
            updated[name] = Vector(moved_by(transforms[carried[name]], np.array([position]))[0])
        else:
            updated[name] = position
    mesh.vertices.foreach_set("co", after.astype(np.float32).ravel())
    mesh.update()
    obj["humanoid_landmarks"] = {key: [round(c, 5) for c in value] for key, value in sorted(updated.items())}
    mirror = mirror_pairs(after, 1e-4 * size)
    error = float(np.abs(after - after[mirror] * flip).max()) if mirror is not None else None
    return {
        "name": obj.name,
        "moved": sorted(name for name, position in joints.items() if (position - marks[name]).length > 1e-6),
        "joints": {name: [round(c, 5) for c in value] for name, value in sorted(joints.items())},
        "affected": int(np.count_nonzero(distances > 1e-6)),
        "max_displacement": round(float(distances.max(initial=0.0)), 5),
        "max_edge_stretch": round(stretch, 3),
        "symmetry_error": None if error is None else round(error, 7),
        "warnings": warnings,
    }


try:
    __result__ = place(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
