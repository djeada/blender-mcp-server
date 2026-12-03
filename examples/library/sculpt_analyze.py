"""Measure a surface before sculpting it: where it bulges, where it is thin, what is connected. Read-only.

Args:
    object (str): Mesh object. The visible shape-key mix is measured, without modifiers.
    points (list): Up to 32 [x, y, z] object-space points to probe. Each is moved onto the surface
        and described, to plan sculpt-stroke paths.
    samples (int): Vertices sampled for thickness, 1 to 2000. Default: 400
    max_vertices (int): Refuse larger meshes, up to 500000. Default: 200000

Result:
    name, vertices, faces, bounds, edge_length (min, median, max), closed, components (largest
    first), symmetry_error (across X = 0), convex and concave (the strongest bumps and hollows,
    with point and normal), thickness (min, median, sampled), regions (vertex groups with center
    and radius), landmarks, layers, modifiers, probes (point, normal, curvature, thickness,
    edge_length, component, off_surface for each requested point) and warnings.

Positions and distances are in object space. curvature is positive on bumps and negative in
hollows, relative to the local edge length. thickness is the distance through the surface
opposite the normal; it is null where nothing is hit, as on an open sheet. A brush radius should
span several edge lengths. Invalid input returns {"recipe_error": reason}.
"""

import math

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

MAX_COMPONENTS = 16
MAX_REGIONS = 48
EXTREMES = 5


def number(params, key, default, low, high):
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} must be an integer from {low} to {high}")
    return value


def rounded(vector):
    return [round(c, 5) for c in vector]


def shape_positions(obj):
    keys = obj.data.shape_keys
    if keys is None:
        return [v.co.copy() for v in obj.data.vertices]
    if not keys.use_relative or obj.show_only_shape_key:
        raise ValueError("Analysis needs relative shape keys with 'show only active' off")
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


def components(count, edges, positions):
    parent = list(range(count))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in edges:
        parent[root(a)] = root(b)
    members = {}
    for i in range(count):
        members.setdefault(root(i), []).append(i)
    ordered = sorted(members.values(), key=len, reverse=True)
    owner = [0] * count
    report = []
    for number_, group in enumerate(ordered):
        for i in group:
            owner[i] = number_
        if number_ < MAX_COMPONENTS:
            report.append(
                {
                    "vertices": len(group),
                    "min": rounded([min(positions[i][k] for i in group) for k in range(3)]),
                    "max": rounded([max(positions[i][k] for i in group) for k in range(3)]),
                }
            )
    return len(ordered), report, owner


def thickness(tree, position, normal, reach):
    if normal.length == 0:
        return None
    hit = tree.ray_cast(position - normal * reach * 1e-5, -normal, reach)
    return None if hit[0] is None else round(hit[3] + reach * 1e-5, 6)


def extremes(values, positions, normals, sign, spacing):
    """The strongest values of one sign, kept apart so that they describe different places."""
    chosen = []
    for index in sorted(range(len(values)), key=lambda i: -sign * values[i]):
        if sign * values[index] <= 0.02 or len(chosen) == EXTREMES:
            break
        if all((positions[index] - positions[other]).length > spacing for other in chosen):
            chosen.append(index)
    return [
        {"point": rounded(positions[i]), "normal": rounded(normals[i]), "curvature": round(values[i], 4)}
        for i in chosen
    ]


def regions(obj, positions):
    totals = {}
    for vertex in obj.data.vertices:
        for item in vertex.groups:
            if item.weight > 0.5:
                totals.setdefault(item.group, []).append(vertex.index)
    result = []
    for group in obj.vertex_groups:
        members = totals.get(group.index)
        if members and len(result) < MAX_REGIONS:
            center = sum((positions[i] for i in members), Vector()) / len(members)
            result.append(
                {
                    "name": group.name,
                    "center": rounded(center),
                    "radius": round(max((positions[i] - center).length for i in members), 5),
                    "vertices": len(members),
                }
            )
    return result


def analyze(params):
    obj = bpy.data.objects.get(params["object"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{obj.name}' must be in Object Mode")
    if obj.library or obj.data.library:
        raise ValueError(f"'{obj.name}' is linked from another file")
    mesh = obj.data
    limit = number(params, "max_vertices", 200000, 1, 500000)
    samples = number(params, "samples", 400, 1, 2000)
    if not mesh.polygons:
        raise ValueError(f"'{obj.name}' has no faces")
    if len(mesh.vertices) > limit:
        raise ValueError(f"The mesh has {len(mesh.vertices)} vertices, more than max_vertices={limit}")
    probes = params.get("points") or []
    if len(probes) > 32 or not all(
        isinstance(p, list) and len(p) == 3 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in p)
        for p in probes
    ):
        raise ValueError("points must be at most 32 lists of three numbers")

    positions = shape_positions(obj)
    faces = [list(p.vertices) for p in mesh.polygons]
    edges = [tuple(e.vertices) for e in mesh.edges]
    normals = vertex_normals(faces, positions)
    low = [min(p[k] for p in positions) for k in range(3)]
    high = [max(p[k] for p in positions) for k in range(3)]
    diagonal = Vector([h - lo for lo, h in zip(low, high, strict=True)]).length
    lengths = sorted((positions[a] - positions[b]).length for a, b in edges)
    sums = [Vector() for _ in positions]
    spans = [0.0] * len(positions)
    degree = [0] * len(positions)
    for a, b in edges:
        length = (positions[a] - positions[b]).length
        sums[a] += positions[b]
        sums[b] += positions[a]
        for i in (a, b):
            spans[i] += length
            degree[i] += 1
    curvature, local = [], []
    for i, position in enumerate(positions):
        span = spans[i] / degree[i] if degree[i] else 0.0
        local.append(span)
        curvature.append((position - sums[i] / degree[i]).dot(normals[i]) / span if span > 1e-12 else 0.0)

    uses = {}
    for face in faces:
        for a, b in zip(face, face[1:] + face[:1], strict=True):
            uses[frozenset((a, b))] = uses.get(frozenset((a, b)), 0) + 1
    closed = len(uses) == len(edges) and all(count == 2 for count in uses.values())

    count, parts, owner = components(len(positions), edges, positions)
    tree = BVHTree.FromPolygons(positions, faces)
    step = max(1, len(positions) // samples)
    depths = [thickness(tree, positions[i], normals[i], diagonal) for i in range(0, len(positions), step)]
    depths = sorted(d for d in depths if d is not None)
    points = KDTree(len(positions))
    for index, position in enumerate(positions):
        points.insert(position, index)
    points.balance()
    mirror_error = max(points.find(Vector((-p.x, p.y, p.z)))[2] for p in positions)

    answers = []
    for raw in probes:
        hit, _normal, face, distance = tree.find_nearest(Vector(raw))
        nearest = min(faces[face], key=lambda i: (positions[i] - hit).length)
        answers.append(
            {
                "point": rounded(hit),
                "normal": rounded(normals[nearest]),
                "curvature": round(curvature[nearest], 4),
                "thickness": thickness(tree, positions[nearest], normals[nearest], diagonal),
                "edge_length": round(local[nearest], 5),
                "component": owner[nearest],
                "off_surface": round(distance, 5),
            }
        )

    warnings = []
    shaping = [{"name": m.name, "type": m.type} for m in obj.modifiers]
    if shaping:
        warnings.append("Modifiers are not measured; sculpt-refine can make a working copy with them applied")
    if count > 1:
        warnings.append(f"{count} unconnected parts: surface-distance brushes stay on the part they start on")
    if max(abs(s - 1) for s in obj.scale) > 1e-4:
        warnings.append("The object is scaled; sizes here are in unscaled object space")
    marks = obj.get("humanoid_landmarks")
    keys = mesh.shape_keys
    return {
        "name": obj.name,
        "vertices": len(positions),
        "faces": len(faces),
        "bounds": {"min": rounded(low), "max": rounded(high)},
        "edge_length": {
            "min": round(lengths[0], 6),
            "median": round(lengths[len(lengths) // 2], 6),
            "max": round(lengths[-1], 6),
        },
        "closed": closed,
        "components": {"count": count, "largest": parts},
        "symmetry_error": round(mirror_error, 7),
        "convex": extremes(curvature, positions, normals, 1, diagonal / 15),
        "concave": extremes(curvature, positions, normals, -1, diagonal / 15),
        "thickness": {
            "min": depths[0] if depths else None,
            "median": depths[len(depths) // 2] if depths else None,
            "sampled": len(depths),
        },
        "regions": regions(obj, positions),
        "landmarks": {k: rounded(v) for k, v in marks.to_dict().items()} if marks is not None else {},
        "layers": [
            {"name": k.name, "value": round(k.value, 5), "mute": k.mute}
            for k in (keys.key_blocks if keys else ())
            if k != keys.reference_key
        ],
        "modifiers": shaping,
        "probes": answers,
        "warnings": warnings,
    }


try:
    __result__ = analyze(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
