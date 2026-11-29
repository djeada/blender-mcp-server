"""Resample a series of 3D loops and bridge them with quads: limbs, torsos, bottles and transitions.

Args:
    name (str): Object name. Default: Loft
    location (list[float]): Object position. Default: [0, 0, 0]
    loops (list[list[[x, y, z]]]): 2 to 64 loops in bridging order, each of 2 to 512 points
        (at least 3 when closed), in object space, Z up.
    closed (bool): Each loop is a ring (true) or an open curve that makes a sheet (false). Default: true
    resample (bool): Space the same number of points evenly along every loop. If false, all loops
        must already have the same count and are used as given. Default: true
    points (int): Points per loop after resampling, up to 128. Default: the largest loop's count, at most 128
    align (bool): Rotate and reverse each loop to match the previous one with the least twist. Default: true
    cap_start (bool): Close the first loop. Closed loops only. Default: true
    cap_end (bool): Close the last loop. Closed loops only. Default: true
    smooth (bool): Smooth shading of the sides. Default: true

Result:
    name, vertices, faces, dimensions, boundary_edges, closed, points, loops, and warnings.

Topology: L loops of N points give (L-1)*N quads when closed, or (L-1)*(N-1) when open, plus
one N-gon per cap. Closed lofts face outward. An open sheet faces by the right-hand rule of the
loop direction and then the loft direction, so reverse the loop order to flip it. Resampling
keeps each loop's first point but can cut other corners. No UVs are created.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
from mathutils import Vector

MAX_LOOPS = 64
MAX_INPUT_POINTS = 512
MAX_POINTS = 128


def vector(value, label):
    if len(value) != 3 or not all(math.isfinite(item) and abs(item) <= 1e6 for item in value):
        raise ValueError(f"{label} must be three finite numbers no larger than 1e6")
    return Vector(value)


def resample(loop, count, closed):
    path = loop + loop[:1] if closed else loop
    lengths = [0.0]
    for a, b in zip(path, path[1:], strict=False):
        lengths.append(lengths[-1] + (b - a).length)
    spacing = lengths[-1] / (count if closed else count - 1)
    result, segment = [], 0
    for i in range(count):
        target = min(i * spacing, lengths[-1])
        while segment < len(path) - 2 and lengths[segment + 1] < target:
            segment += 1
        part = lengths[segment + 1] - lengths[segment]
        result.append(path[segment].lerp(path[segment + 1], (target - lengths[segment]) / part))
    return result


def middle(loop):
    return sum(loop, Vector()) / len(loop)


def align(previous, loop, closed):
    """The ordering of `loop` whose points lie closest to `previous`, ignoring the offset between them."""
    count = len(loop)
    if not closed:
        orders = [loop, loop[::-1]]
    else:
        orders = [
            [loop[(shift + direction * i) % count] for i in range(count)]
            for direction in (1, -1)
            for shift in range(count)
        ]
    here, there = middle(previous), middle(loop)
    anchors = [p - here for p in previous]

    def cost(order):
        return sum((a - (p - there)).length_squared for a, p in zip(anchors, order, strict=True))

    return min(orders, key=cost)


def volume_sign(vertices, faces):
    """Six times the signed volume, fanning each face. Positive means the faces point outward."""
    origin = vertices[0]
    total = 0.0
    for face in faces:
        a = vertices[face[0]] - origin
        for i, j in zip(face[1:], face[2:], strict=False):
            total += a.dot((vertices[i] - origin).cross(vertices[j] - origin))
    return total


def loft_loops(params):
    closed = bool(params.get("closed", True))
    raw = params["loops"]
    minimum = 3 if closed else 2
    if not 2 <= len(raw) <= MAX_LOOPS:
        raise ValueError(f"loops needs 2 to {MAX_LOOPS} loops")
    loops = []
    for number, entry in enumerate(raw):
        if not minimum <= len(entry) <= MAX_INPUT_POINTS:
            raise ValueError(f"Loop {number} needs {minimum} to {MAX_INPUT_POINTS} points")
        loops.append([vector(value, f"Loop {number} point {i}") for i, value in enumerate(entry)])
    everything = [p for loop in loops for p in loop]
    extent = max(max(p[k] for p in everything) - min(p[k] for p in everything) for k in range(3))
    tolerance = max(extent * 1e-6, 1e-9)
    for number, loop in enumerate(loops):
        pairs = list(zip(loop, loop[1:] + (loop[:1] if closed else []), strict=False))
        if any((b - a).length <= tolerance for a, b in pairs):
            raise ValueError(f"Loop {number} has coinciding neighbor points; do not repeat the first point")

    if params.get("resample", True):
        count = int(params.get("points") or min(max(len(loop) for loop in loops), MAX_POINTS))
        if not minimum <= count <= MAX_POINTS:
            raise ValueError(f"points must be between {minimum} and {MAX_POINTS}")
        loops = [resample(loop, count, closed) for loop in loops]
    else:
        count = len(loops[0])
        if any(len(loop) != count for loop in loops) or params.get("points") not in (None, count):
            raise ValueError("without resample every loop must have the same number of points")
        if count > MAX_POINTS:
            raise ValueError(f"loops may have at most {MAX_POINTS} points")
    if params.get("align", True):
        for i in range(1, len(loops)):
            loops[i] = align(loops[i - 1], loops[i], closed)

    caps = [params.get("cap_start"), params.get("cap_end")]
    if not closed and any(caps):
        raise ValueError("caps need closed loops")
    caps = [closed and cap is not False for cap in caps]

    vertices = [p for loop in loops for p in loop]
    faces = []
    for k in range(len(loops) - 1):
        for i in range(count if closed else count - 1):
            j = (i + 1) % count
            a, b = k * count, (k + 1) * count
            faces.append([a + i, a + j, b + j, b + i])
    side_faces = len(faces)
    for number, face in enumerate(faces):
        a, b, c, d = (vertices[i] for i in face)
        if (c - a).cross(d - b).length / 2 <= tolerance * tolerance:
            raise ValueError(f"Face {number} has no area; neighboring loops coincide or collapse")

    flipped = False
    if closed:
        start = list(range(count))[::-1]
        end = [(len(loops) - 1) * count + i for i in range(count)]
        enclosed = volume_sign(vertices, faces + [start, end])
        if abs(enclosed) <= extent**3 * 1e-9:
            if any(caps):
                raise ValueError("the loops enclose no volume, so caps would overlap the sides; disable the caps")
        elif enclosed < 0:
            flipped = True
        faces += [cap for cap, wanted in zip((start, end), caps, strict=True) if wanted]
    if flipped:
        faces = [face[::-1] for face in faces]

    warnings = []
    for label, loop, capped in (("first", loops[0], caps[0]), ("last", loops[-1], caps[1])):
        if capped:
            center = middle(loop)
            # Newell's normal of the loop.
            normal = Vector()
            for a, b in zip(loop, loop[1:] + loop[:1], strict=True):
                normal += (a - center).cross(b - center)
            if normal.length > 0 and max(abs((p - center).dot(normal.normalized())) for p in loop) > extent * 1e-3:
                warnings.append(f"The {label} loop is not flat, so its cap is a bent N-gon")

    location = vector(params.get("location", [0, 0, 0]), "location")
    name = params.get("name") or "Loft"
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata(vertices, [], faces)
    smooth = bool(params.get("smooth", True))
    mesh.polygons.foreach_set("use_smooth", [smooth and i < side_faces for i in range(len(mesh.polygons))])
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = location
    if closed:
        boundary = count * sum(not cap for cap in caps)
    else:
        boundary = 2 * (count - 1) + 2 * (len(loops) - 1)
    return {
        "name": obj.name,
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "dimensions": [max(v[k] for v in vertices) - min(v[k] for v in vertices) for k in range(3)],
        "boundary_edges": boundary,
        "closed": boundary == 0,
        "points": count,
        "loops": len(loops),
        "warnings": warnings,
    }


try:
    __result__ = loft_loops(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
