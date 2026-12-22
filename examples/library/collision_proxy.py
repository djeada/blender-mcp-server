"""Make simple collision meshes for game engines from mesh objects, named the way the engine expects, and measure them.

A proxy is a plain mesh a game engine turns into a collider on import. It is not a Blender rigid body: no physics is
added to the scene (use rigid-body for simulation).

Args:
    objects (list[str]): Mesh objects to make proxies for, 1 to 32.
    shape (str): box, sphere, capsule, convex (hull) or simplified (decimated, may be concave). Default: convex
    engine (str): naming preset: godot, unreal, unity or plain. Default: godot
    max_triangles (int): Limit for one convex or simplified proxy, 4 to 5000. Default: 128 convex, 500 simplified.
        A hull over the limit is reduced, then grown until it holds every source vertex again
    per_part (bool): One proxy per loose part of the mesh (at most 32), for an arch or a table. Default: false
    tolerance (float): Source vertices this far outside still count as covered, as a fraction of the object's largest
        dimension, 0 to 0.5. Default: 0.02
    max_overshoot (float): Warn when a proxy reaches further than this from the source surface, as the same kind of
        fraction. Default: 0.25
    collection (str): Put the proxies in this collection (created if missing). Default: the source's collections
    on_exists (str): error, or replace: remove this recipe's earlier proxies of the same objects, unedited. Default: error

Result:
    engine, shape, proxies (each name, source, shape, triangles, closed, convex, coverage, uncovered_distance,
    overshoot, volume_ratio, status, problems), status (pass, warn or fail), replaced and notes.

Names: godot <name>-convcolonly (box, sphere, capsule, convex) or <name>-colonly (simplified); unreal UBX_, USP_, UCP_
or UCX_<name>_01; unity and plain <name>_COL (Unity assigns no collider from a name: an import script or a person does).
Several parts are numbered. Unreal has no name for a concave proxy, so simplified is refused there.

Distances are in world units. coverage is the share of source vertices inside the proxy or within the tolerance;
uncovered_distance is how far the worst one sticks out; overshoot is the largest distance from the proxy's vertices,
edge and face centres to the source surface; volume_ratio is proxy over source volume, when the source is closed.
An engine rebuilds a true sphere or capsule from such a mesh, which can differ slightly from it. Each proxy has the source's position and rotation, applied scale,
no material, wire display, no render visibility, and a "mcp_collision" property naming its source, shape and engine.
The source is not changed. Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import hashlib
import json
import math

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

TAG = "mcp_collision"
SHAPES = ("box", "sphere", "capsule", "convex", "simplified")
ENGINES = ("godot", "unreal", "unity", "plain")
UNREAL = {"box": "UBX", "sphere": "USP", "capsule": "UCP", "convex": "UCX"}
MAX_PARTS = 32
MAX_VERTICES = 300000


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"'{name}' must be a number")
    if not low <= value <= high:
        raise ValueError(f"'{name}' must be from {low} to {high}")
    return float(value)


def proxy_name(source, shape, engine, index, count):
    part = f"_{index + 1:02d}" if count > 1 else ""
    if engine == "godot":
        return f"{source}{part}-{'colonly' if shape == 'simplified' else 'convcolonly'}"
    if engine == "unreal":
        return f"{UNREAL[shape]}_{source}_{index + 1:02d}"
    return f"{source}_COL{part}"


# --- shapes, all in the source's frame (its position and rotation, scale applied)


def box(points, size):
    low, high = points.min(axis=0), points.max(axis=0)
    thin = np.maximum(1e-3 * size - (high - low), 0) / 2  # a plane still needs a box with some depth
    low, high = low - thin, high + thin
    corners = [
        [(low, high)[i][0], (low, high)[j][1], (low, high)[k][2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)
    ]
    return np.array(corners)


def sphere_points():
    bm = bmesh.new()
    try:
        bmesh.ops.create_icosphere(bm, subdivisions=2, radius=1.0)
        return np.array([v.co[:] for v in bm.verts])
    finally:
        bm.free()


def capsule_points(radius, half, segments=12, rings=3):
    points = []
    for side in (-1, 1):
        points.append((0, 0, side * (half + radius)))
        for ring in range(rings):
            angle = ring * math.pi / 2 / rings
            for step in range(segments):
                turn = 2 * math.pi * step / segments
                across = radius * math.cos(angle)
                points.append(
                    (across * math.cos(turn), across * math.sin(turn), side * (half + radius * math.sin(angle)))
                )
    return np.array(points)


def bounding_sphere(points):
    """Ritter's sphere: within a few percent of the smallest one, and the same for the same points."""
    first = points[np.argmax(((points - points[0]) ** 2).sum(axis=1))]
    second = points[np.argmax(((points - first) ** 2).sum(axis=1))]
    centre, radius = (first + second) / 2, float(np.linalg.norm(second - first)) / 2
    for _ in range(200):
        distances = np.linalg.norm(points - centre, axis=1)
        worst = int(np.argmax(distances))
        if distances[worst] <= radius * (1 + 1e-9):
            break
        radius, previous = (radius + float(distances[worst])) / 2, radius
        centre = centre + (points[worst] - centre) * ((radius - previous) / float(distances[worst]))
    return centre, max(radius, float(np.linalg.norm(points - centre, axis=1).max()))


def capsule_fit(points):
    low, high = points.min(axis=0), points.max(axis=0)
    axis = int(np.argmax(high - low))
    order = [(axis + 1) % 3, (axis + 2) % 3, axis]
    centre = (low + high) / 2
    local = (points - centre)[:, order]
    across = np.linalg.norm(local[:, :2], axis=1)
    radius = max(float(across.max()), 1e-6)
    half = max(0.0, float((np.abs(local[:, 2]) - np.sqrt(np.maximum(radius**2 - across**2, 0))).max()))
    return centre, order, radius, half


def planes_of(bm):
    """Outward unit normals and offsets of a closed convex mesh."""
    normals = np.array([f.normal[:] for f in bm.faces])
    offsets = np.array([f.normal.dot(f.verts[0].co) for f in bm.faces])
    return normals, offsets


def outside(points, normals, offsets):
    """How far each point is beyond the worst plane of a convex mesh; negative inside."""
    worst = np.full(len(points), -np.inf)
    for start in range(0, len(normals), 256):
        distance = points @ normals[start : start + 256].T - offsets[start : start + 256]
        worst = np.maximum(worst, distance.max(axis=1))
    return worst


def hull(points):
    """A triangulated convex hull as a bmesh the caller frees, or None for flat or too few points."""
    bm = bmesh.new()
    for point in points:
        bm.verts.new(point)
    made = bmesh.ops.convex_hull(bm, input=list(bm.verts))
    unused = {item for key in ("geom_interior", "geom_unused") for item in made[key]}
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if v in unused or not v.link_faces], context="VERTS")
    bmesh.ops.triangulate(bm, faces=list(bm.faces))
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    bm.normal_update()
    bm.verts.index_update()
    if len(bm.faces) < 4 or abs(bm.calc_volume()) < 1e-15:
        bm.free()
        return None
    if bm.calc_volume(signed=True) < 0:
        bmesh.ops.reverse_faces(bm, faces=list(bm.faces))
        bm.normal_update()
    return bm


def grown_hull(points, source_points):
    """The hull of `points`, scaled about its centre until every source point is inside."""
    bm = hull(points)
    if bm is None:
        return None
    centre = np.array([v.co[:] for v in bm.verts]).mean(axis=0)
    normals, offsets = planes_of(bm)
    reach = offsets - normals @ centre
    factor = 1.0
    for start in range(0, len(source_points), 65536):
        beyond = (source_points[start : start + 65536] - centre) @ normals.T
        factor = max(factor, float((beyond / np.maximum(reach, 1e-12)).max()))
    if factor > 1 + 1e-6:
        for vertex in bm.verts:
            vertex.co = Vector(centre + (np.array(vertex.co[:]) - centre) * factor)
        bm.normal_update()
    return bm


def decimated(vertices, faces, limit):
    """Collapse decimation to at most `limit` triangles, through a throwaway object."""
    mesh = bpy.data.meshes.new("mcp-collision-work")
    holder = bpy.data.objects.new("mcp-collision-work", mesh)
    try:
        mesh.from_pydata([tuple(map(float, v)) for v in vertices], [], faces)
        mesh.update()
        bpy.context.scene.collection.objects.link(holder)
        modifier = holder.modifiers.new("Decimate", "DECIMATE")
        modifier.use_collapse_triangulate = True
        total = sum(len(f) - 2 for f in faces)
        ratio = min(1.0, limit / total)
        for _ in range(12):
            modifier.ratio = ratio
            bpy.context.view_layer.update()
            graph = bpy.context.evaluated_depsgraph_get()
            evaluated = holder.evaluated_get(graph)
            result = evaluated.to_mesh()
            points = np.array([v.co[:] for v in result.vertices])
            polygons = [tuple(p.vertices) for p in result.polygons]
            evaluated.to_mesh_clear()
            count = sum(len(p) - 2 for p in polygons)
            if count <= limit:
                return points, polygons
            ratio *= 0.95 * limit / count
        raise ValueError(f"The mesh cannot be reduced to {limit} triangles; raise max_triangles")
    finally:
        bpy.data.objects.remove(holder)
        bpy.data.meshes.remove(mesh)


def build(shape, points, faces, size, limit):
    """The proxy as a bmesh in the source's frame, or None when the points are flat."""
    if shape == "box":
        return hull(box(points, size))
    if shape == "sphere":
        centre, radius = bounding_sphere(points)
        return grown_hull(centre + sphere_points() * max(radius, 1e-6), points)
    if shape == "capsule":
        centre, order, radius, half = capsule_fit(points)
        local = capsule_points(radius, half)
        placed = np.empty_like(local)
        placed[:, order] = local
        return grown_hull(centre + placed, points)
    if shape == "convex":
        bm = hull(points)
        if bm is None or len(bm.faces) <= limit:
            return bm
        vertices = np.array([v.co[:] for v in bm.verts])
        polygons = [tuple(v.index for v in f.verts) for f in bm.faces]
        bm.free()
        target = limit
        for _ in range(8):  # a hull of the reduced points can have a few more faces than the reduced mesh
            reduced, _faces = decimated(vertices, polygons, max(4, target))
            bm = grown_hull(reduced, points)
            if bm is None or len(bm.faces) <= limit:
                return bm
            target -= len(bm.faces) - limit
            bm.free()
        raise ValueError(f"The hull cannot be reduced to {limit} triangles; raise max_triangles")
    vertices, polygons = decimated(points, faces, limit)
    bm = bmesh.new()
    made = [bm.verts.new(v) for v in vertices]
    for polygon in polygons:
        if len(set(polygon)) == len(polygon) and bm.faces.get([made[i] for i in polygon]) is None:
            bm.faces.new([made[i] for i in polygon])
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context="VERTS")
    bmesh.ops.triangulate(bm, faces=list(bm.faces))
    bm.normal_update()
    bm.verts.index_update()
    return bm


# --- measuring


def closed(bm):
    return all(edge.is_manifold and edge.is_contiguous for edge in bm.edges) and bool(bm.faces)


def measure(bm, points, tree, source_volume, size, tolerance):
    """Facts about a proxy against its source, none of them assumed from how it was built."""
    is_closed = closed(bm)
    normals, offsets = planes_of(bm)
    corners = np.array([v.co[:] for v in bm.verts])
    is_convex = is_closed and float(outside(corners, normals, offsets).max()) <= 1e-4 * size
    own = BVHTree.FromBMesh(bm)
    if is_convex:
        beyond = outside(points, normals, offsets)
        suspects = np.nonzero(beyond > 1e-6 * size)[0]
    else:
        suspects = np.arange(len(points))
    sticks_out = 0.0
    uncovered = 0
    for index in suspects:
        point = Vector(points[index])
        place, normal, _face, distance = own.find_nearest(point)
        if not is_convex and is_closed and (point - place).dot(normal) <= 0:
            continue  # inside a concave proxy, judged by its nearest face
        sticks_out = max(sticks_out, distance)
        uncovered += distance > tolerance * size
    samples = [v.co for v in bm.verts] + [f.calc_center_median() for f in bm.faces]
    samples += [(e.verts[0].co + e.verts[1].co) / 2 for e in bm.edges]
    overshoot = max(tree.find_nearest(place)[3] for place in samples)
    volume = abs(bm.calc_volume()) if is_closed else None
    return {
        "triangles": sum(len(f.verts) - 2 for f in bm.faces),
        "closed": is_closed,
        "convex": is_convex,
        "coverage": round(1 - uncovered / len(points), 4),
        "uncovered_distance": round(sticks_out, 6),
        "overshoot": round(overshoot, 6),
        "volume_ratio": round(volume / source_volume, 4) if volume is not None and source_volume else None,
    }


def judge(facts, shape, limit, size, max_overshoot):
    problems, status = [], "pass"
    if shape != "simplified" and not (facts["closed"] and facts["convex"]):
        status = "fail"
        problems.append("not a closed convex mesh")
    if limit is not None and facts["triangles"] > limit:
        status = "fail"
        problems.append(f"{facts['triangles']} triangles, over {limit}")
    if facts["coverage"] < 1:
        status = "fail" if shape != "simplified" else "warn" if status == "pass" else status
        problems.append(f"{(1 - facts['coverage']) * 100:.2g}% of the source's vertices are outside the tolerance")
    if shape == "simplified" and not facts["closed"]:
        status = "warn" if status == "pass" else status
        problems.append("open surface: use it only for static collision")
    if facts["overshoot"] > max_overshoot * size:
        status = "warn" if status == "pass" else status
        problems.append(f"reaches {facts['overshoot'] / size:.0%} of the object's size past its surface")
    return status, problems


# --- sources and existing proxies


def loose_parts(count, faces):
    parent = list(range(count))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for face in faces:
        for other in face[1:]:
            parent[find(other)] = find(face[0])
    groups = {}
    for face in faces:
        groups.setdefault(find(face[0]), []).append(face)
    parts = []
    for part in groups.values():
        used = sorted({i for face in part for i in face})
        place = {old: new for new, old in enumerate(used)}
        parts.append((used, [tuple(place[i] for i in face) for face in part]))
    return parts


def mesh_digest(mesh):
    data = [[round(c, 5) for c in v.co] for v in mesh.vertices], [list(p.vertices) for p in mesh.polygons]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()[:24]


def tag_of(obj):
    raw = obj.get(TAG)
    return raw.to_dict() if hasattr(raw, "to_dict") else {}


def read_source(name, depsgraph):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{name}' is not a mesh object")
    if obj.mode != "OBJECT":
        raise ValueError(f"'{name}' must be in Object Mode")
    if tag_of(obj):
        raise ValueError(f"'{name}' is itself a collision proxy")
    if bpy.context.view_layer.objects.get(name) != obj:
        raise ValueError(f"'{name}' is not in the current view layer")
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        if not mesh.polygons:
            raise ValueError(f"'{name}' has no faces")
        if len(mesh.vertices) > MAX_VERTICES:
            raise ValueError(f"'{name}' has more than {MAX_VERTICES} vertices")
        location, rotation, _scale = obj.matrix_world.decompose()
        frame = Matrix.Translation(location) @ rotation.to_matrix().to_4x4()
        to_frame = np.array(frame.inverted() @ obj.matrix_world)
        flat = np.empty(len(mesh.vertices) * 3)
        mesh.vertices.foreach_get("co", flat)
        points = flat.reshape(-1, 3) @ to_frame[:3, :3].T + to_frame[:3, 3]
        faces = [tuple(p.vertices) for p in mesh.polygons]
    finally:
        evaluated.to_mesh_clear()
    if float((points.max(axis=0) - points.min(axis=0)).max()) <= 1e-9:
        raise ValueError(f"'{name}' has no size")
    return obj, frame, points, faces


def closed_volume(points, faces):
    bm = bmesh.new()
    try:
        made = [bm.verts.new(p) for p in points]
        for face in faces:
            if len(set(face)) == len(face) and bm.faces.get([made[i] for i in face]) is None:
                bm.faces.new([made[i] for i in face])
        return abs(bm.calc_volume()) if closed(bm) else None
    finally:
        bm.free()


def proxies(params):
    names = params.get("objects")
    if not isinstance(names, list) or not 1 <= len(names) <= 32 or len(set(names)) != len(names):
        raise ValueError("objects must list 1 to 32 different mesh objects")
    shape, engine = params.get("shape", "convex"), params.get("engine", "godot")
    if shape not in SHAPES:
        raise ValueError(f"shape must be one of {', '.join(SHAPES)}")
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {', '.join(ENGINES)}")
    if engine == "unreal" and shape == "simplified":
        raise ValueError("Unreal imports only box, sphere, capsule and convex proxies by name")
    limit = params.get("max_triangles")
    if limit is None:
        limit = 500 if shape == "simplified" else 128
    if isinstance(limit, bool) or not isinstance(limit, int) or not 4 <= limit <= 5000:
        raise ValueError("max_triangles must be a whole number from 4 to 5000")
    per_part = params.get("per_part", False)
    if not isinstance(per_part, bool):
        raise ValueError("per_part must be true or false")
    tolerance = number(params.get("tolerance", 0.02), "tolerance", 0, 0.5)
    max_overshoot = number(params.get("max_overshoot", 0.25), "max_overshoot", 0, 10)
    policy = params.get("on_exists", "error")
    if policy not in ("error", "replace"):
        raise ValueError("on_exists must be error or replace")
    collection_name = params.get("collection")
    if collection_name is not None and (not isinstance(collection_name, str) or not 0 < len(collection_name) <= 63):
        raise ValueError("collection must be a name of 1 to 63 characters")

    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    previous = {}
    for obj in bpy.data.objects:
        if (tag := tag_of(obj)).get("source") in names:
            previous.setdefault(tag["source"], []).append(obj)
    if previous and policy == "error":
        found = ", ".join(sorted(o.name for group in previous.values() for o in group)[:5])
        raise ValueError(f"Proxies already exist ({found}); pass on_exists replace to rebuild them")
    for obj in [o for group in previous.values() for o in group]:
        if obj.type != "MESH" or tag_of(obj).get("mesh") != mesh_digest(obj.data) or obj.data.users > 1:
            raise ValueError(f"'{obj.name}' was edited after it was made; rename its source or delete it first")
    replaced = {o.name for group in previous.values() for o in group}

    planned = []  # every proxy is built and measured before the scene changes
    try:
        taken = set()
        for name in names:
            obj, frame, points, faces = read_source(name, depsgraph)
            parts = loose_parts(len(points), faces) if per_part else [(sorted({i for f in faces for i in f}), None)]
            if len(parts) > MAX_PARTS:
                raise ValueError(f"'{name}' has {len(parts)} loose parts, more than {MAX_PARTS}; leave out per_part")
            if not per_part:
                place = {old: new for new, old in enumerate(parts[0][0])}
                parts = [(parts[0][0], [tuple(place[i] for i in f) for f in faces])]
            for index, (used, part_faces) in enumerate(parts):
                target = proxy_name(name, shape, engine, index, len(parts))
                if len(target.encode()) > 63:
                    raise ValueError(f"The name '{target}' is longer than Blender's 63 bytes; rename '{name}'")
                if target in taken or (bpy.data.objects.get(target) and target not in replaced):
                    raise ValueError(f"An object named '{target}' already exists")
                taken.add(target)
                part = points[used]
                size = float((part.max(axis=0) - part.min(axis=0)).max())
                if size <= 1e-9:
                    raise ValueError(f"'{name}' has a part with no size")
                bm = build(shape, part, part_faces, size, limit)
                if bm is None:
                    raise ValueError(f"'{name}' is flat, so it has no {shape} proxy; use shape box")
                tree = BVHTree.FromPolygons([tuple(p) for p in part], part_faces)
                facts = measure(bm, part, tree, closed_volume(part, part_faces), size, tolerance)
                status, problems = judge(
                    facts, shape, limit if shape in ("convex", "simplified") else None, size, max_overshoot
                )
                record = {"name": target, "source": name, "shape": shape, **facts}
                planned.append((obj, frame, bm, {**record, "status": status, "problems": problems}))

        for group in previous.values():
            for old in group:
                mesh = old.data
                bpy.data.objects.remove(old)
                bpy.data.meshes.remove(mesh)
        collection = None
        if collection_name:
            collection = bpy.data.collections.get(collection_name)
            if collection is None:
                collection = bpy.data.collections.new(collection_name)
                bpy.context.scene.collection.children.link(collection)
        for obj, frame, bm, record in planned:
            mesh = bpy.data.meshes.new(record["name"])
            bm.to_mesh(mesh)
            mesh.update()
            made = bpy.data.objects.new(record["name"], mesh)
            made.matrix_world = frame
            for target in [collection] if collection else obj.users_collection:
                target.objects.link(made)
            made.display_type = "WIRE"
            made.hide_render = True
            made[TAG] = {
                "source": obj.name,
                "shape": shape,
                "engine": engine,
                "mesh": mesh_digest(mesh),
                "status": record["status"],
            }
    finally:
        for _obj, _frame, bm, _record in planned:
            bm.free()
    bpy.context.view_layer.update()
    reports = [record for *_rest, record in planned]
    states = {record["status"] for record in reports}
    notes = []
    if shape == "simplified":
        notes.append("Concave collision is for static objects; engines need convex shapes for moving bodies")
    if engine == "unity":
        notes.append("Unity assigns no collider from a name; add a MeshCollider in an import script")
    return {
        "engine": engine,
        "shape": shape,
        "proxies": reports,
        "status": "fail" if "fail" in states else "warn" if "warn" in states else "pass",
        "replaced": sorted(replaced),
        "notes": notes,
    }


try:
    __result__ = proxies(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
