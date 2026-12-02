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

Result:
    name, target, mode, moved, skipped (too far), deviation (mean and max distance to the target
    surface after fitting), shape_key.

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
    base = mesh.shape_keys.reference_key.data if mesh.shape_keys else mesh.vertices
    start = [world @ item.co for item in base]
    normals = [(normal_matrix @ v.normal).normalized() for v in mesh.vertices]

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
    local = [c for p in positions for c in (back @ p)]
    shape_key = None
    if mode == "apply":
        mesh.vertices.foreach_set("co", local)
    else:
        if mesh.shape_keys is None:
            obj.shape_key_add(name="Basis", from_mix=False)
        key = obj.shape_key_add(name="Fit", from_mix=False)
        key.data.foreach_set("co", local)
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
    }


try:
    __result__ = fit(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
