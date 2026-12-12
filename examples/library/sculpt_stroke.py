"""Sculpt along a 3D path with a data-driven brush: no viewport, no brush operators, same result every run.

Args:
    object (str): Mesh object in Object Mode.
    path (list): 1 to 64 points [x, y, z] in object space, on or near the surface. One point is a dab.
        With surface distance each part of the path is first dropped onto the nearest surface.
    radius (float): Reach of the brush from the path.
    brush (str): draw (raise along the surface normal under the path), inflate (along each vertex
        normal), crease (a narrow ridge or fold pulled toward the path), grab (move by direction),
        flatten (toward the average plane) or smooth. Default: draw
    strength (float): draw, inflate and crease: height in object units, negative carves. grab: a
        multiplier of direction. flatten and smooth: 0 to 1. Default: 0.5 for flatten and smooth,
        1 for grab; required for the others.
    direction (list[float]): Offset at full weight, for grab.
    pinch (float): crease only: 0 to 1, how far vertices move toward the path. Default: 0.5
    falloff (str): smooth, linear, sharp or constant. Default: smooth
    pressure (list[float]): Values from 0 to 1 spread evenly along the path's length and
        interpolated; they multiply the effect. Default: full pressure
    taper (list[float]): Values from 0.05 to 1 spread the same way that multiply the radius, so a
        stroke can start or end narrow: [0.2, 1, 0.2] is a spindle, like a muscle. Default: full radius
    curve (bool): Bend the path into a smooth curve through its points instead of straight
        stretches with corners, so three or four points draw a brow or a lip. Default: false
    distance (str): surface measures reach along the mesh, so a nearby but unconnected surface
        (the other lip, the next finger, the far side of a shell) is not touched; straight measures
        through space. Default: surface
    symmetry (str): none, x, y or z repeats the stroke mirrored in that object-space plane.
    vertex_group (str): Optional group whose weights also multiply the effect.
    iterations (int): smooth only: 1 to 50 passes. Default: 8
    preserve_volume (bool): smooth only: follow each pass with an outward one (Taubin). Default: true
    mode (str): shape_key writes into the layer, apply moves the vertices (no shape keys). Default: shape_key
    layer (str): Shape key that receives the stroke; created when missing, added to when it
        exists. Default: Sculpt
    source (str): mix sculpts the shape you see; basis ignores the shape keys. Default: mix
    dry_run (bool): Report what would happen and change nothing. Default: false
    max_vertices (int): Refuse larger meshes, up to 500000. Default: 200000

Result:
    name, brush, mode, layer, dry_run, affected, max_displacement, mean_displacement, vertices,
    max_vertices, symmetry_error, quality (flipped_faces, collapsed_faces, max_edge_stretch,
    self_intersections), warnings and seconds. symmetry_error is measured across the symmetry plane,
    or X = 0 without symmetry.

The effect depends on the path's shape, not on how many points describe it: reach is measured to
the whole line and pressure along its length. Symmetry applies the mirrored stroke, and on a mesh
that is already symmetric keeps it exactly so. A layer keeps its edits reversible: see sculpt-layer.
Only positions change. Detail is limited to the existing vertices: see sculpt-refine.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import heapq
import math
import time
from itertools import chain

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

MAX_PATH = 64
MAX_SAMPLES = 512
MAX_INTERSECTION_FACES = 200000  # moved faces, not faces in the mesh
BRUSHES = ("draw", "inflate", "crease", "grab", "flatten", "smooth")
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
        raise ValueError(f"{label} must be a number from {low:g} to {high:g}")
    return float(value)


def point(value, label):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{label} must be three numbers")
    return Vector([number(v, label, -1e6, 1e6) for v in value])


def choice(params, key, default, options):
    value = params.get(key, default)
    if value not in options:
        raise ValueError(f"{key} must be one of {', '.join(options)}")
    return value


def editable_mesh(name, limit):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{name}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{name}' must be in Object Mode")
    if obj.library or obj.data.library:
        raise ValueError(f"'{name}' is linked from another file")
    if obj.data.users - int(obj.data.use_fake_user) > 1:
        raise ValueError(f"'{name}' shares its mesh data with other objects; make it single-user first")
    if not obj.data.polygons:
        raise ValueError(f"'{name}' has no faces to sculpt")
    if len(obj.data.vertices) > limit:
        raise ValueError(f"The mesh has {len(obj.data.vertices)} vertices, more than max_vertices={limit}")
    return obj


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


def check_layer(obj, layer):
    keys = obj.data.shape_keys
    key = keys.key_blocks.get(layer) if keys else None
    if layer == "Basis" and key is None:
        raise ValueError("'Basis' is the base shape; choose another layer name")
    if key is None:
        return
    if key == keys.reference_key:
        raise ValueError(f"'{layer}' is the Basis; choose another layer name")
    if key.mute or key.value <= 1e-4 or key.vertex_group or key.relative_key != keys.reference_key:
        raise ValueError(
            f"Layer '{layer}' is muted, at value 0, masked by a group or relative to another key; "
            "reset it with sculpt-layer or choose another layer"
        )


def write_layer(obj, layer, offsets):
    """Add offsets to what the mesh shows, through the named shape key."""
    if obj.data.shape_keys is None:
        obj.shape_key_add(name="Basis", from_mix=False)
    keys = obj.data.shape_keys
    key = keys.key_blocks.get(layer)
    if key is None:
        key = obj.shape_key_add(name=layer, from_mix=False)
        for item, base in zip(key.data, keys.reference_key.data, strict=True):
            item.co = base.co
        key.value = 1.0
    for index, offset in offsets.items():
        key.data[index].co = key.data[index].co + offset / key.value
    return key.name


def face_vectors(faces, positions):
    """Newell normals: direction of each face, with twice its area as length."""
    result = []
    for face in faces:
        total = Vector()
        for a, b in zip(face, face[1:] + face[:1], strict=True):
            total += positions[a].cross(positions[b])
        result.append(total)
    return result


def vertex_normals(faces, positions):
    normals = [Vector() for _ in positions]
    for face, normal in zip(faces, face_vectors(faces, positions), strict=True):
        for index in face:
            normals[index] += normal
    return [n.normalized() for n in normals]


def mirror_map(positions, tolerance):
    tree = KDTree(len(positions))
    for index, position in enumerate(positions):
        tree.insert(position, index)
    tree.balance()
    found = [tree.find(Vector((-p.x, p.y, p.z))) for p in positions]
    return found, all(distance <= tolerance for _co, _index, distance in found)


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


class Path:
    """A polyline measured by arc length, so results do not depend on how densely it was described."""

    def __init__(self, points):
        self.points = points
        self.starts = [0.0]
        for a, b in zip(points, points[1:], strict=False):
            self.starts.append(self.starts[-1] + (b - a).length)
        self.length = self.starts[-1]

    def closest(self, position):
        """Return (distance, nearest point on the path, fraction of the length)."""
        best = ((position - self.points[0]).length, self.points[0], 0.0)
        for start, a, b in zip(self.starts, self.points, self.points[1:], strict=False):
            edge = b - a
            if edge.length_squared == 0:
                continue
            t = max(0.0, min(1.0, (position - a).dot(edge) / edge.length_squared))
            on = a + edge * t
            distance = (position - on).length
            if distance < best[0]:
                best = (distance, on, (start + edge.length * t) / self.length)
        return best

    def samples(self, spacing):
        count = min(MAX_SAMPLES, int(self.length / spacing) + 1) if self.length else 1
        result = []
        for i in range(count + 1 if self.length else 1):
            target = self.length * i / count
            segment = next(
                (k for k in range(len(self.points) - 1) if self.starts[k + 1] >= target - 1e-12),
                max(0, len(self.points) - 2),
            )
            a, b = self.points[segment], self.points[min(segment + 1, len(self.points) - 1)]
            step = (b - a).length
            result.append(a.lerp(b, (target - self.starts[segment]) / step) if step else a.copy())
        return result


def rounded(points):
    """Points of a Catmull-Rom curve through the given ones, dense enough to read as a curve."""
    if len(points) < 3:
        return points
    steps = max(2, min(8, 96 // (len(points) - 1)))
    result = []
    for k in range(len(points) - 1):
        a, b, c, d = (points[max(0, min(len(points) - 1, k + o))] for o in (-1, 0, 1, 2))
        for step in range(steps):
            t = step / steps
            result.append(
                0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t**2 + (3 * b - a - 3 * c + d) * t**3)
            )
    return [*result, points[-1]]


def pressure_at(values, fraction):
    if len(values) == 1:
        return values[0]
    place = fraction * (len(values) - 1)
    low = min(int(place), len(values) - 2)
    return values[low] + (values[low + 1] - values[low]) * (place - low)


def brush_weights(path, positions, faces, tree, radius, falloff, pressure, taper, along_surface):
    """Return {vertex: (weight, nearest path point)}."""
    low = [min(p[k] for p in path.points) - 2 * radius for k in range(3)]
    high = [max(p[k] for p in path.points) + 2 * radius for k in range(3)]
    nearby = {}
    for index, position in enumerate(positions):
        if all(low[k] <= position[k] <= high[k] for k in range(3)):
            nearby[index] = path.closest(position)
    if along_surface:
        # Each sample is dropped onto the surface, so a path drawn slightly above or below it, such
        # as over an earlier stroke, reaches just as far.
        seeds = {}
        for sample in path.samples(radius / 8):
            hit = tree.find_nearest(sample, radius)
            if hit[2] is None:
                continue
            for index in faces[hit[2]]:
                reach = (positions[index] - hit[0]).length
                if reach < seeds.get(index, math.inf):
                    seeds[index] = reach
        distances = surface_distances(faces, positions, seeds, radius)
    else:
        distances = {index: found[0] for index, found in nearby.items()}
    weights = {}
    for index, distance in distances.items():
        if distance >= radius or index not in nearby:
            continue
        _distance, on, fraction = nearby[index]
        width = radius * pressure_at(taper, fraction)
        if distance >= width:
            continue
        weight = FALLOFFS[falloff](distance / width) * pressure_at(pressure, fraction)
        if weight > 1e-6:
            weights[index] = (weight, on)
    return weights


def stroke_offsets(brush, path, radius, positions, faces, normals, weights, values):
    """Offsets of one stroke measured from the starting shape."""
    strength, direction, pinch, iterations, preserve = values
    if brush == "inflate":
        return {i: normals[i] * (strength * w) for i, (w, _on) in weights.items()}
    if brush == "grab":
        return {i: direction * (strength * w) for i, (w, _on) in weights.items()}
    if brush in ("draw", "crease"):
        # One area normal per stretch of the path, blended along it, so the stroke raises a smooth
        # form instead of ballooning along every vertex normal.
        count = max(1, min(MAX_SAMPLES, int(path.length / radius)))
        areas = [Vector() for _ in range(count + 1)]
        places = {}
        for i, (w, on) in weights.items():
            place = path.closest(on)[2] * count
            low = min(int(place), count - 1)
            places[i] = (low, place - low)
            areas[low] += normals[i] * (w * (1 - place + low))
            areas[low + 1] += normals[i] * (w * (place - low))
        offsets = {}
        for i, (w, on) in weights.items():
            low, t = places[i]
            area = areas[low].lerp(areas[low + 1], t)
            area = area.normalized() if area.length > 1e-9 else normals[i]
            if brush == "draw":
                offsets[i] = area * (strength * w)
            else:
                toward = on - positions[i]
                toward -= area * toward.dot(area)
                offsets[i] = area * (strength * w * w) + toward * (pinch * w * 0.5)
        return offsets
    if brush == "flatten":
        total = sum(w for w, _on in weights.values())
        center = sum((positions[i] * w for i, (w, _on) in weights.items()), Vector()) / total
        plane = sum((normals[i] * w for i, (w, _on) in weights.items()), Vector()).normalized()
        return {i: plane * (-(positions[i] - center).dot(plane) * strength * w) for i, (w, _on) in weights.items()}
    neighbours = {i: set() for i in weights}
    for face in faces:
        for a, b in zip(face, face[1:] + face[:1], strict=True):
            if a in neighbours:
                neighbours[a].add(b)
            if b in neighbours:
                neighbours[b].add(a)
    factor = strength * 0.6 if preserve else strength
    steps = (factor, 1 / (0.1 - 1 / factor)) if preserve and factor else (factor,)
    current = list(positions)
    for step in steps * iterations:
        moved = {}
        for i, (w, _on) in weights.items():
            if neighbours[i]:
                average = sum((current[j] for j in neighbours[i]), Vector()) / len(neighbours[i])
                moved[i] = current[i] + (average - current[i]) * (step * w)
        for i, value in moved.items():
            current[i] = value
    return {i: current[i] - positions[i] for i in weights}


def corner_table(mesh):
    """Each face's vertex indices as one row, padded with -1."""
    count = len(mesh.polygons)
    starts, sides = np.empty(count, dtype=np.int32), np.empty(count, dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", starts)
    mesh.polygons.foreach_get("loop_total", sides)
    corners = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", corners)
    table = np.full((count, int(sides.max(initial=1))), -1, dtype=np.int32)
    column = np.arange(int(sides.sum())) - np.repeat(np.cumsum(sides) - sides, sides)
    table[np.repeat(np.arange(count), sides), column] = corners[np.repeat(starts, sides) + column]
    return table


def intersections(faces, table, positions, changed):
    """Pairs of faces that cross without sharing a vertex, at least one of them in changed."""
    moved = BVHTree.FromPolygons(positions, [faces[n] for n in changed])
    whole = BVHTree.FromPolygons(positions, faces)
    if moved is None or whole is None:
        return 0
    found = moved.overlap(whole)
    pairs = np.fromiter(chain.from_iterable(found), np.int64, 2 * len(found)).reshape(-1, 2)
    first, second = np.asarray(changed, dtype=np.int64)[pairs[:, 0]], pairs[:, 1]
    inside = np.zeros(len(faces), dtype=bool)
    inside[changed] = True
    # A pair of two changed faces is found from both sides; count it once.
    once = (first != second) & (~inside[second] | (first < second))
    ours, theirs = table[first[once]], table[second[once]]
    shared = np.zeros(len(ours), dtype=bool)
    for column in range(table.shape[1]):
        shared |= ((ours == theirs[:, column : column + 1]) & (ours >= 0)).any(axis=1)
    return int(np.count_nonzero(~shared))


def quality(faces, table, edges, before, after, touched):
    """What the edit did to the faces and edges it moved."""
    changed = [n for n, face in enumerate(faces) if any(i in touched for i in face)]
    old = face_vectors([faces[n] for n in changed], before)
    new = face_vectors([faces[n] for n in changed], after)
    flipped = sum(1 for a, b in zip(old, new, strict=True) if a.dot(b) < 0)
    collapsed = sum(1 for a, b in zip(old, new, strict=True) if b.length < 0.01 * a.length)
    stretch = 1.0
    for a, b in edges:
        if a in touched or b in touched:
            length = (before[a] - before[b]).length
            if length > 1e-9:
                stretch = max(stretch, (after[a] - after[b]).length / length)
    # Only a face that moved can start crossing another, so the check is limited by the edit, not the mesh.
    crossing = None
    if len(changed) <= MAX_INTERSECTION_FACES:
        crossing = max(0, intersections(faces, table, after, changed) - intersections(faces, table, before, changed))
    return {
        "flipped_faces": flipped,
        "collapsed_faces": collapsed,
        "max_edge_stretch": round(stretch, 3),
        "self_intersections": crossing,
    }


def stroke(params):
    started = time.monotonic()
    limit = int(number(params.get("max_vertices", 200000), "max_vertices", 1, 500000))
    obj = editable_mesh(params["object"], limit)
    mesh = obj.data
    brush = choice(params, "brush", "draw", BRUSHES)
    falloff = choice(params, "falloff", "smooth", tuple(FALLOFFS))
    reach = choice(params, "distance", "surface", ("surface", "straight"))
    symmetry = choice(params, "symmetry", "none", ("none", "x", "y", "z"))
    mode = choice(params, "mode", "shape_key", ("shape_key", "apply"))
    source = choice(params, "source", "mix", ("mix", "basis"))
    layer = params.get("layer") or "Sculpt"
    if mode == "apply" and mesh.shape_keys:
        raise ValueError("apply mode cannot change a mesh with shape keys; use shape_key mode")
    radius = number(params.get("radius"), "radius", 1e-6, 1e6)
    raw = params.get("path")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PATH:
        raise ValueError(f"path must have 1 to {MAX_PATH} points")
    curve = params.get("curve", False)
    if not isinstance(curve, bool):
        raise ValueError("curve must be true or false")
    points = [point(p, "path point") for p in raw]
    path = Path(rounded(points) if curve else points)
    pressure, taper = params.get("pressure") or [1.0], params.get("taper") or [1.0]
    for label, values in (("pressure", pressure), ("taper", taper)):
        if not isinstance(values, list) or len(values) > MAX_PATH:
            raise ValueError(f"{label} must be a list of at most {MAX_PATH} values")
    pressure = [number(p, "pressure", 0, 1) for p in pressure]
    taper = [number(t, "taper", 0.05, 1) for t in taper]

    direction = None
    strength = params.get("strength")
    if brush in ("draw", "inflate", "crease"):
        if strength is None:
            raise ValueError(f"{brush} needs strength, a height in object units; negative carves")
        strength = number(strength, "strength", -1e3, 1e3)
    elif brush == "grab":
        if params.get("direction") is None:
            raise ValueError("grab needs direction, the offset at full weight")
        direction = point(params["direction"], "direction")
        strength = number(1.0 if strength is None else strength, "strength", -100, 100)
    else:
        strength = number(0.5 if strength is None else strength, "strength", 0, 1)
    if not strength:
        raise ValueError("strength 0 would change nothing")
    pinch = number(params.get("pinch", 0.5), "pinch", 0, 1)
    iterations = int(number(params.get("iterations", 8), "iterations", 1, 50))
    preserve = params.get("preserve_volume", True)
    if not isinstance(preserve, bool):
        raise ValueError("preserve_volume must be true or false")
    group = None
    if params.get("vertex_group"):
        group = obj.vertex_groups.get(params["vertex_group"])
        if group is None:
            raise ValueError(f"'{obj.name}' has no vertex group '{params['vertex_group']}'")
    if mode == "shape_key":
        check_layer(obj, layer)

    positions = shape_positions(obj, source)
    faces = [list(p.vertices) for p in mesh.polygons]
    edges = [tuple(e.vertices) for e in mesh.edges]
    normals = vertex_normals(faces, positions)
    tree = BVHTree.FromPolygons(positions, faces)

    paths = [path]
    axis = None if symmetry == "none" else "xyz".index(symmetry)
    if axis is not None:
        mirrored = []
        for p in path.points:
            q = p.copy()
            q[axis] = -q[axis]
            mirrored.append(q)
        paths.append(Path(mirrored))

    total, summed, strongest = {}, {}, {}
    for number_, brush_path in enumerate(paths):
        weights = brush_weights(
            brush_path, positions, faces, tree, radius, falloff, pressure, taper, reach == "surface"
        )
        if group is not None:
            masked = {}
            for i, (w, on) in weights.items():
                mask = next((g.weight for g in mesh.vertices[i].groups if g.group == group.index), 0.0)
                if mask > 0:
                    masked[i] = (w * mask, on)
            weights = masked
        if not weights:
            continue
        pull = direction
        if pull is not None and number_:
            pull = pull.copy()
            pull[axis] = -pull[axis]
        offsets = stroke_offsets(
            brush, brush_path, radius, positions, faces, normals, weights, (strength, pull, pinch, iterations, preserve)
        )
        for i, offset in offsets.items():
            w = weights[i][0]
            summed[i] = summed.get(i, Vector()) + offset * w
            total[i] = total.get(i, 0.0) + w
            strongest[i] = max(strongest.get(i, 0.0), w)
    if not total:
        raise ValueError("The stroke reaches no vertex; check path and radius, which are in object space")
    # Where the stroke and its mirror image overlap they are averaged, not added.
    offsets = {i: summed[i] / total[i] for i in total}

    warnings = []
    if axis is not None:
        size = max(max(p[k] for p in positions) - min(p[k] for p in positions) for k in range(3))
        flip = [1.0, 1.0, 1.0]
        flip[axis] = -1.0
        swapped = [Vector((p[axis], p[(axis + 1) % 3], p[(axis + 2) % 3])) for p in positions]
        found, symmetric = mirror_map(swapped, 1e-4 * max(size, 1e-6))
        if symmetric:
            even = {}
            for i in set(offsets) | {found[i][1] for i in offsets}:
                other = offsets.get(found[i][1], Vector())
                even[i] = (offsets.get(i, Vector()) + Vector([other[k] * flip[k] for k in range(3)])) / 2
            offsets = even
        else:
            warnings.append("The mesh is not symmetric, so the mirrored stroke cannot keep it symmetric")

    offsets = {i: d for i, d in offsets.items() if d.length > 1e-9}
    if not offsets:
        raise ValueError("Nothing moved; the surface under the brush already has that shape")
    after = list(positions)
    for i, offset in offsets.items():
        after[i] = positions[i] + offset
    report = quality(faces, corner_table(mesh), edges, positions, after, set(offsets))

    if len(offsets) < 12:
        warnings.append(f"Only {len(offsets)} vertices are in reach; refine this area with sculpt-refine for detail")
    if report["flipped_faces"] or report["collapsed_faces"] or report["self_intersections"]:
        warnings.append("The stroke folded or crossed faces; lower strength or widen radius")
    if report["max_edge_stretch"] > 3:
        warnings.append("Edges stretched more than threefold; refine this area first or lower strength")
    shaping = [m.name for m in obj.modifiers if m.show_viewport]
    if shaping:
        warnings.append(
            f"The stroke moved base vertices; modifiers ({', '.join(shaping)}) change what is shown. "
            "sculpt-refine can make a dense working copy with them applied"
        )

    dry_run = bool(params.get("dry_run", False))
    written = None
    if not dry_run:
        if mode == "apply":
            for i in offsets:
                mesh.vertices[i].co = after[i]
        else:
            written = write_layer(obj, layer, offsets)
        mesh.update()
    size = max(max(p[k] for p in after) - min(p[k] for p in after) for k in range(3))
    measured = 0 if axis is None else axis
    turned = [Vector((p[measured], p[(measured + 1) % 3], p[(measured + 2) % 3])) for p in after]
    found, _symmetric = mirror_map(turned, 1e-4 * max(size, 1e-6))
    lengths = [d.length for d in offsets.values()]
    return {
        "name": obj.name,
        "brush": brush,
        "mode": mode,
        "layer": written,
        "dry_run": dry_run,
        "affected": len(offsets),
        "max_displacement": round(max(lengths), 6),
        "mean_displacement": round(sum(lengths) / len(lengths), 6),
        "vertices": len(positions),
        "max_vertices": limit,
        "symmetry_error": round(max(distance for _co, _index, distance in found), 7),
        "quality": report,
        "warnings": warnings,
        "seconds": round(time.monotonic() - started, 3),
    }


try:
    __result__ = stroke(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
