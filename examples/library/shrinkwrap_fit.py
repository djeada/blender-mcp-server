"""Fit a template mesh onto a target surface, then relax it, keeping the template's edge flow.

Args:
    object (str): Template mesh to move: a low-poly base, cage or retopology start.
    target (str): Mesh to fit onto, such as a sculpt or a voxel remesh. Its modifiers count.
    method (str): nearest (closest surface point) or project (along each vertex normal, both
        ways, falling back to nearest when no hit is within max_distance). Default: nearest
    offset (float): Distance kept above the target surface along its normal. Default: 0
    max_distance (float): Vertices farther than this from the target stay put; 0 means no limit.
        Default: 0
    relax (int): Passes of smoothing along the surface after fitting, 0 to 50; each pass is
        projected back. Default: 3
    vertex_group (str): Optional group whose weights limit the fit.
    mode (str): shape_key or apply. Default: shape_key
    source (str): mix fits the shape you see; basis ignores existing shape keys. Default: mix
    on_failure (str): report returns a failed quality check with the fit; reject refuses it and
        changes nothing. Default: report

Result:
    name, target, mode, moved, skipped (too far), deviation (mean and max distance to the target
    surface after fitting), shape_key, and quality: status (ok or failed), collapsed_faces,
    flipped_faces (facing away from the target surface), stretched_edges (more than three times
    longer or shorter than the typical change), max_stretch and self_intersections (new ones;
    null above 50000 faces). quality is about the mesh, deviation about the distance.

Both meshes are compared in world space. The template keeps its vertices, faces, UVs and
weights, so its edge loops survive: this is template fitting, not automatic retopology. Expect
folds where the template is much coarser than the target's features, or where the shapes differ
a lot: block the template into place first. Up to 200000 vertices on each mesh.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

MAX_VERTICES = 200000
MAX_INTERSECTION_FACES = 50000


def number(params, key, default, low, high):
    value = params.get(key, default)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{key} must be between {low} and {high}")
    return float(value)


def shape_positions(obj, source):
    """The visible mix of shape keys, or the Basis. Blender computes the mix on a temporary key."""
    keys = obj.data.shape_keys
    if keys is None:
        return [v.co.copy() for v in obj.data.vertices]
    if not keys.use_relative or obj.show_only_shape_key:
        raise ValueError("Sculpting needs relative shape keys with 'show only active' off")
    if source == "basis":
        return [item.co.copy() for item in keys.reference_key.data]
    active = obj.active_shape_key_index
    mixed = obj.shape_key_add(name="mcp-mix", from_mix=True)
    try:
        return [item.co.copy() for item in mixed.data]
    finally:
        obj.shape_key_remove(mixed)
        obj.active_shape_key_index = active


def face_vectors(faces, positions):
    """Newell normals: direction of each face, with twice its area as length."""
    result = []
    for face in faces:
        total = Vector()
        for a, b in zip(face, face[1:] + face[:1], strict=True):
            total += positions[a].cross(positions[b])
        result.append(total)
    return result


def intersections(faces, positions):
    """Pairs of faces that cross without sharing a vertex."""
    tree = BVHTree.FromPolygons(positions, faces)
    if tree is None:
        return 0
    return sum(1 for a, b in tree.overlap(tree) if a < b and not set(faces[a]) & set(faces[b]))


def check_quality(faces, edges, before, after, tree):
    """Faults the fit introduced, judged separately from how close it came."""
    old = face_vectors(faces, before)
    new = face_vectors(faces, after)
    collapsed = sum(1 for a, b in zip(old, new, strict=True) if b.length < 0.01 * a.length)
    flipped = 0
    for face, normal in zip(faces, new, strict=True):
        center = sum((after[i] for i in face), Vector()) / len(face)
        nearest = tree.find_nearest(center)
        if nearest[1] is not None and normal.length > 0 and normal.normalized().dot(nearest[1]) < 0:
            flipped += 1
    ratios = []
    for a, b in edges:
        length = (before[a] - before[b]).length
        if length > 1e-9:
            ratios.append((after[a] - after[b]).length / length)
    stretched, worst = 0, 1.0
    if ratios:
        typical = max(sorted(ratios)[len(ratios) // 2], 1e-9)  # a uniform change of size is not distortion
        relative = [max(r / typical, typical / max(r, 1e-9)) for r in ratios]
        stretched = sum(1 for r in relative if r > 3)
        worst = max(relative)
    crossing = None
    if len(faces) <= MAX_INTERSECTION_FACES:
        crossing = max(0, intersections(faces, after) - intersections(faces, before))
    return {
        "status": "failed" if collapsed or flipped or stretched or crossing else "ok",
        "collapsed_faces": collapsed,
        "flipped_faces": flipped,
        "stretched_edges": stretched,
        "max_stretch": round(min(worst, 1e6), 3),
        "self_intersections": crossing,
    }


def fit(params):
    obj = bpy.data.objects.get(params["object"])
    target = bpy.data.objects.get(params["target"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if target is None or target.type != "MESH":
        raise ValueError(f"'{params['target']}' is not a mesh object")
    if obj == target:
        raise ValueError("object and target must differ")
    if obj.mode != "OBJECT" or obj.data.library or obj.library:
        raise ValueError(f"'{obj.name}' must be a local mesh in Object Mode")
    if obj.data.users - int(obj.data.use_fake_user) > 1:
        raise ValueError(f"'{obj.name}' shares its mesh data with other objects; make it single-user first")
    mesh = obj.data
    if len(mesh.vertices) > MAX_VERTICES:
        raise ValueError(f"'{obj.name}' has more than {MAX_VERTICES} vertices")
    method = params.get("method", "nearest")
    if method not in ("nearest", "project"):
        raise ValueError("method must be nearest or project")
    mode = params.get("mode", "shape_key")
    if mode not in ("shape_key", "apply"):
        raise ValueError("mode must be shape_key or apply")
    if mode == "apply" and mesh.shape_keys:
        raise ValueError("apply mode cannot change a mesh with shape keys; use shape_key mode")
    source = params.get("source", "mix")
    if source not in ("mix", "basis"):
        raise ValueError("source must be mix or basis")
    on_failure = params.get("on_failure", "report")
    if on_failure not in ("report", "reject"):
        raise ValueError("on_failure must be report or reject")
    offset = number(params, "offset", 0.0, -1e3, 1e3)
    reach = number(params, "max_distance", 0.0, 0, 1e6) or math.inf
    passes = int(number(params, "relax", 3, 0, 50))
    weights = [1.0] * len(mesh.vertices)
    if params.get("vertex_group"):
        group = obj.vertex_groups.get(params["vertex_group"])
        if group is None:
            raise ValueError(f"'{obj.name}' has no vertex group '{params['vertex_group']}'")
        weights = [next((g.weight for g in v.groups if g.group == group.index), 0.0) for v in mesh.vertices]

    depsgraph = bpy.context.evaluated_depsgraph_get()
    owner = target.evaluated_get(depsgraph)
    surface = owner.to_mesh()
    try:
        if not surface.polygons:
            raise ValueError(f"'{target.name}' has no faces")
        if len(surface.vertices) > MAX_VERTICES * 5:
            raise ValueError(f"'{target.name}' is too dense to fit against")
        to_world = target.matrix_world
        tree = BVHTree.FromPolygons(
            [to_world @ v.co for v in surface.vertices], [tuple(p.vertices) for p in surface.polygons]
        )
    finally:
        owner.to_mesh_clear()

    world = obj.matrix_world
    back = world.inverted()
    normal_matrix = world.to_3x3().inverted().transposed()
    local_start = shape_positions(obj, source)
    start = [world @ p for p in local_start]
    faces = [list(p.vertices) for p in mesh.polygons]
    local_normals = [Vector() for _ in local_start]
    for face, normal in zip(faces, face_vectors(faces, local_start), strict=True):
        for index in face:
            local_normals[index] += normal
    normals = [(normal_matrix @ n).normalized() for n in local_normals]

    def snap(point, normal):
        hit = None
        if method == "project":
            hits = [
                tree.ray_cast(point, direction, reach if reach != math.inf else 1e6) for direction in (normal, -normal)
            ]
            hits = [h for h in hits if h[0] is not None]
            if hits:
                hit = min(hits, key=lambda h: h[3])
        if hit is None:
            hit = tree.find_nearest(point, reach if reach != math.inf else 1e9)
        if hit[0] is None:
            return None
        location, face_normal = hit[0], hit[1]
        return location + face_normal * offset

    positions, skipped = [], 0
    for index, point in enumerate(start):
        snapped = snap(point, normals[index]) if weights[index] > 0 else None
        if snapped is None:
            skipped += weights[index] > 0
            positions.append(point)
        else:
            positions.append(point.lerp(snapped, weights[index]))
    if passes:
        neighbours = [[] for _ in mesh.vertices]
        for edge in mesh.edges:
            a, b = edge.vertices
            neighbours[a].append(b)
            neighbours[b].append(a)
        for _ in range(passes):
            relaxed = []
            for index, near in enumerate(neighbours):
                point = positions[index]
                if near and weights[index] > 0:
                    point = point.lerp(sum((positions[j] for j in near), Vector()) / len(near), 0.5 * weights[index])
                    snapped = snap(point, normals[index])
                    if snapped is not None:
                        point = point.lerp(snapped, weights[index])
                relaxed.append(point)
            positions = relaxed
    deviations = []
    for point in positions:
        nearest = tree.find_nearest(point)
        if nearest[0] is not None:
            deviations.append(max(0.0, nearest[3] - abs(offset)))
    moved = sum(1 for a, b in zip(start, positions, strict=True) if (a - b).length > 1e-9)
    if not moved:
        raise ValueError("No vertex moved; check max_distance, the vertex group and that the meshes overlap")
    quality = check_quality(faces, [tuple(e.vertices) for e in mesh.edges], start, positions, tree)
    if quality["status"] == "failed" and on_failure == "reject":
        found = ", ".join(f"{k} {v}" for k, v in quality.items() if k != "status" and v and k != "max_stretch")
        raise ValueError(f"The fit failed its quality check ({found}); block the template closer or relax more")
    final = [back @ p for p in positions]
    shape_key = None
    if mode == "apply":
        mesh.vertices.foreach_set("co", [c for p in final for c in p])
    else:
        if mesh.shape_keys is None:
            obj.shape_key_add(name="Basis", from_mix=False)
        key = obj.shape_key_add(name="Fit", from_mix=False)
        # The key holds the Basis plus the fit alone, so other keys are not counted twice.
        basis = mesh.shape_keys.reference_key.data
        key.data.foreach_set(
            "co", [c for item, p, s in zip(basis, final, local_start, strict=True) for c in item.co + (p - s)]
        )
        key.value = 1.0
        shape_key = key.name
    mesh.update()
    return {
        "name": obj.name,
        "target": target.name,
        "mode": mode,
        "moved": moved,
        "skipped": skipped,
        "deviation": {
            "mean": round(sum(deviations) / len(deviations), 6) if deviations else None,
            "max": round(max(deviations), 6) if deviations else None,
        },
        "shape_key": shape_key,
        "quality": quality,
    }


try:
    __result__ = fit(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
