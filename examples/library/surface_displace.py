"""Sculpt-like surface edits through data: masked noise displacement and smoothing, with a budget.

Args:
    object (str): Mesh object to edit.
    mask (dict): Where to work; weights multiply the effect. One of:
        {"type": "all"}; {"type": "vertex_group", "name"}; {"type": "attribute", "name", "channel"
        r|g|b|a (default r)}; {"type": "sphere", "center" [x, y, z], "radius", "falloff" smooth|linear|
        sharp|constant}; {"type": "geodesic", "center", "radius", "falloff"}, which measures along
        the surface, so unconnected or opposite surfaces stay out. center and radius are in object
        space. Default: {"type": "all"}
    displace (dict): Optional noise along vertex normals: amount (object units, negative carves),
        size (feature size), detail (1 to 8 octaves), seed, and ridged (true gives sharp creases).
    smooth (dict): Optional relaxation after displacing: iterations (1 to 50), factor (0 to 1) and
        preserve_volume (default false), which follows each step with an outward one (Taubin) so
        that limbs and torsos keep their thickness; it takes factors up to 0.6.
    mode (str): shape_key adds a shape key; apply moves the vertices. Default: shape_key
    key_name (str): Default: Surface
    source (str): mix edits the shape you see, so the new shape key adds only this edit; basis
        ignores existing shape keys. Default: mix
    max_vertices (int): Refuse larger meshes, up to 500000. Default: 200000

Result:
    name, mode, affected, max_displacement, mean_displacement, shape_key, seconds and warnings, which
    report smoothing that moved a vertex more than 2% of the object's diagonal.

This replaces brush strokes with reproducible data: the same arguments give the same surface.
Only positions change, so topology, UVs and weights are kept, but detail is limited to the
existing vertices: subdivide or voxel-remesh first for fine detail, and bake it to a normal map
for a low-poly game mesh. Smoothing pulls each vertex toward its neighbours' average, so without
preserve_volume it also shrinks thin and curved parts. apply mode is refused with shape keys; shared mesh data is refused.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import heapq
import math
import time

import bpy
from mathutils import Vector, noise
from mathutils.bvhtree import BVHTree

FALLOFFS = {
    "smooth": lambda t: 1 - t * t * (3 - 2 * t),
    "linear": lambda t: 1 - t,
    "sharp": lambda t: (1 - t) ** 2,
    "constant": lambda t: 1.0,
}


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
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


def vertex_normals(faces, positions):
    normals = [Vector() for _ in positions]
    for face in faces:
        total = Vector()
        for a, b in zip(face, face[1:] + face[:1], strict=True):
            total += positions[a].cross(positions[b])
        for index in face:
            normals[index] += total
    return [n.normalized() for n in normals]


def surface_distances(faces, positions, seeds, limit):
    """Distance along edges and face diagonals from the seed vertices, up to limit."""
    near = {}
    for face in faces:
        for a in face:
            near.setdefault(a, set()).update(face)
    best = dict(seeds)
    queue = [(distance, index) for index, distance in seeds.items()]
    heapq.heapify(queue)
    while queue:
        distance, index = heapq.heappop(queue)
        if distance > best.get(index, math.inf) or distance >= limit:
            continue
        for other in near.get(index, ()):
            step = distance + (positions[index] - positions[other]).length
            if step < best.get(other, math.inf) and step < limit:
                best[other] = step
                heapq.heappush(queue, (step, other))
    return best


def weights_for(obj, spec, positions):
    mesh = obj.data
    if not isinstance(spec, dict):
        raise ValueError("mask must be an object with a type")
    kind = spec.get("type", "all")
    if kind == "all":
        return [1.0] * len(mesh.vertices)
    if kind == "vertex_group":
        group = obj.vertex_groups.get(spec.get("name") or "")
        if group is None:
            raise ValueError(f"'{obj.name}' has no vertex group '{spec.get('name')}'")
        result = [0.0] * len(mesh.vertices)
        for vertex in mesh.vertices:
            for item in vertex.groups:
                if item.group == group.index:
                    result[vertex.index] = item.weight
        return result
    if kind == "attribute":
        attribute = mesh.attributes.get(spec.get("name") or "")
        if attribute is None or attribute.domain != "POINT":
            raise ValueError(f"'{obj.name}' has no per-vertex attribute '{spec.get('name')}'")
        channel = spec.get("channel", "r")
        if channel not in ("r", "g", "b", "a"):
            raise ValueError("mask.channel must be r, g, b or a")
        if attribute.data_type in ("FLOAT_COLOR", "BYTE_COLOR"):
            return [item.color["rgba".index(channel)] for item in attribute.data]
        if attribute.data_type == "FLOAT":
            return [item.value for item in attribute.data]
        raise ValueError("mask attributes must be float or color attributes")
    if kind in ("sphere", "geodesic"):
        center = spec.get("center")
        if not isinstance(center, list) or len(center) != 3:
            raise ValueError("mask.center must be three numbers")
        center = Vector([number(v, "mask.center", -1e6, 1e6) for v in center])
        radius = number(spec.get("radius", 0), "mask.radius", 1e-6, 1e6)
        falloff = spec.get("falloff", "smooth")
        if falloff not in FALLOFFS:
            raise ValueError(f"mask.falloff must be one of {', '.join(FALLOFFS)}")
        if kind == "sphere":
            distances = {i: (p - center).length for i, p in enumerate(positions)}
        else:
            faces = [list(p.vertices) for p in mesh.polygons]
            hit = BVHTree.FromPolygons(positions, faces).find_nearest(center, radius) if faces else (None,) * 4
            seeds = {i: (positions[i] - center).length for i in faces[hit[2]]} if hit[2] is not None else {}
            distances = surface_distances(faces, positions, seeds, radius)
        return [
            FALLOFFS[falloff](distances[i] / radius) if distances.get(i, radius) < radius else 0.0
            for i in range(len(positions))
        ]
    raise ValueError("mask.type must be all, vertex_group, attribute, sphere or geodesic")


def surface_displace(params):
    started = time.monotonic()
    obj = bpy.data.objects.get(params["object"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{obj.name}' must be in Object Mode")
    if obj.library or obj.data.library:
        raise ValueError(f"'{obj.name}' is linked from another file")
    if obj.data.users - int(obj.data.use_fake_user) > 1:
        raise ValueError(f"'{obj.name}' shares its mesh data with other objects; make it single-user first")
    limit = params.get("max_vertices", 200000)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500000:
        raise ValueError("max_vertices must be an integer up to 500000")
    mesh = obj.data
    if len(mesh.vertices) > limit:
        raise ValueError(f"The mesh has {len(mesh.vertices)} vertices, more than max_vertices={limit}")
    mode = params.get("mode", "shape_key")
    if mode not in ("shape_key", "apply"):
        raise ValueError("mode must be shape_key or apply")
    keys = mesh.shape_keys
    if mode == "apply" and keys:
        raise ValueError("apply mode cannot change a mesh with shape keys; use shape_key mode")
    displace, smooth = params.get("displace"), params.get("smooth")
    if displace is None and smooth is None:
        raise ValueError("Give displace, smooth or both")
    source = params.get("source", "mix")
    if source not in ("mix", "basis"):
        raise ValueError("source must be mix or basis")
    start = shape_positions(obj, source)
    weights = weights_for(obj, params.get("mask") or {"type": "all"}, start)
    if not any(w > 0 for w in weights):
        raise ValueError("The mask selects no vertex")
    normals = (
        vertex_normals([list(p.vertices) for p in mesh.polygons], start)
        if keys
        else [v.normal.copy() for v in mesh.vertices]
    )

    positions = [p.copy() for p in start]
    if displace is not None:
        if not isinstance(displace, dict) or set(displace) - {"amount", "size", "detail", "seed", "ridged"}:
            raise ValueError("displace takes amount, size, detail, seed and ridged")
        amount = number(displace.get("amount", 0.01), "displace.amount", -1e3, 1e3)
        feature = number(displace.get("size", 0.1), "displace.size", 1e-5, 1e5)
        detail = int(number(displace.get("detail", 3), "displace.detail", 1, 8))
        seed = displace.get("seed", 0)
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("displace.seed must be an integer")
        offset = Vector(((seed * 37.17) % 997, (seed * 61.39) % 991, (seed * 13.73) % 983))
        ridged = bool(displace.get("ridged", False))
        for index, normal in enumerate(normals):
            weight = weights[index]
            if weight <= 0:
                continue
            point = start[index] / feature + offset
            if ridged:
                value = 1 - 2 * abs(noise.fractal(point, 0.5, 2.0, detail, noise_basis="PERLIN_ORIGINAL"))
            else:
                value = noise.fractal(point, 0.5, 2.0, detail, noise_basis="PERLIN_ORIGINAL")
            positions[index] = positions[index] + normal * (amount * value * weight)
    warnings = []
    if smooth is not None:
        if not isinstance(smooth, dict) or set(smooth) - {"iterations", "factor", "preserve_volume"}:
            raise ValueError("smooth takes iterations, factor and preserve_volume")
        iterations = int(number(smooth.get("iterations", 5), "smooth.iterations", 1, 50))
        factor = number(smooth.get("factor", 0.5), "smooth.factor", 0, 1)
        preserve = smooth.get("preserve_volume", False)
        if not isinstance(preserve, bool):
            raise ValueError("smooth.preserve_volume must be true or false")
        if preserve and factor > 0.6:
            raise ValueError("smooth.factor must be at most 0.6 with preserve_volume, or the surface grows spikes")
        # Taubin: a slightly stronger outward step after each inward one cancels the shrinkage.
        steps = (factor, 1 / (0.1 - 1 / factor)) if preserve and factor else (factor,)
        neighbours = [[] for _ in mesh.vertices]
        for edge in mesh.edges:
            a, b = edge.vertices
            neighbours[a].append(b)
            neighbours[b].append(a)
        unsmoothed = positions
        for step in steps * iterations:
            positions = [
                p + (sum((positions[j] for j in near), Vector()) / len(near) - p) * (step * weights[i])
                if near and weights[i] > 0
                else p
                for i, (p, near) in enumerate(zip(positions, neighbours, strict=True))
            ]
        moved = max((p - s).length for p, s in zip(positions, unsmoothed, strict=True))
        diagonal = Vector([max(p[k] for p in start) - min(p[k] for p in start) for k in range(3)]).length
        if moved > 0.02 * diagonal:
            advice = "use fewer iterations or a lower factor" + ("" if preserve else ", or preserve_volume")
            warnings.append(
                f"Smoothing moved vertices up to {moved:.4g}, {moved / diagonal:.0%} of the object's diagonal, and "
                f"may have changed its shape; check it, and {advice}"
            )
    moves = [(p - s).length for p, s in zip(positions, start, strict=True)]
    affected = sum(1 for m in moves if m > 1e-9)
    if not affected:
        raise ValueError("Nothing moved; raise the amount or check the mask")
    shape_key = None
    if mode == "apply":
        mesh.vertices.foreach_set("co", [c for p in positions for c in p])
    else:
        if keys is None:
            obj.shape_key_add(name="Basis", from_mix=False)
        key = obj.shape_key_add(name=params.get("key_name") or "Surface", from_mix=False)
        # The key holds the Basis plus this edit alone, so other keys are not counted twice.
        basis = mesh.shape_keys.reference_key.data
        key.data.foreach_set(
            "co", [c for item, p, s in zip(basis, positions, start, strict=True) for c in item.co + (p - s)]
        )
        key.value = 1.0
        shape_key = key.name
    mesh.update()
    return {
        "name": obj.name,
        "mode": mode,
        "affected": affected,
        "max_displacement": round(max(moves), 6),
        "mean_displacement": round(sum(moves) / len(moves), 6),
        "shape_key": shape_key,
        "seconds": round(time.monotonic() - started, 3),
        "warnings": warnings,
    }


try:
    __result__ = surface_displace(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
