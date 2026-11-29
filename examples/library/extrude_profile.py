"""Extrude a 2D outline into a solid, with optional taper and an inset or recessed top.

Args:
    name (str): Object name. Default: Extrusion
    location (list[float]): Object position. Default: [0, 0, 0]
    profile (list[[x, y]]): 3 to 256 corners of a simple outline in the XY plane, in either direction.
    depth (float): Height along +Z, starting at Z 0. Default: 1.0
    taper (float): Scale of the top outline about the outline's area centroid. Default: 1.0
    segments (int): Subdivisions along the sides, 1 to 64. Default: 1
    cap_bottom (bool): Close the bottom. Default: true
    cap_top (bool): Close the top. Default: true
    inset (float): Width of a flat rim on the top cap. Default: 0 (no rim)
    inset_depth (float): Move the face inside the rim along Z; negative cuts a pocket. Default: 0
    smooth (bool): Smooth shading. Default: false

Result:
    name, vertices, faces, dimensions, boundary_edges, and closed.

Topology: with N corners and S segments, sides are N*S quads. Each cap is one N-gon, which
may be concave. A rim adds N quads and a non-zero inset_depth adds N more wall quads. Faces
point outward. An inset that would fold or cross the outline is rejected. No UVs are created.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy

MAX_CORNERS = 256


def numbers(value, size, label):
    if len(value) != size or not all(math.isfinite(item) and abs(item) <= 1e6 for item in value):
        raise ValueError(f"{label} must be {size} finite numbers no larger than 1e6")
    return tuple(float(item) for item in value)


def cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def signed_area(loop):
    return sum(cross((0, 0), a, b) for a, b in zip(loop, loop[1:] + loop[:1], strict=True)) / 2


def segment_distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def segments_touch(a, b, c, d, tolerance):
    d1, d2 = cross(a, b, c), cross(a, b, d)
    d3, d4 = cross(c, d, a), cross(c, d, b)
    if d1 * d2 < 0 and d3 * d4 < 0:
        return True
    return any(segment_distance(p, q, r) <= tolerance for p, q, r in ((c, a, b), (d, a, b), (a, c, d), (b, c, d)))


def require_simple(loop, tolerance, label):
    count = len(loop)
    edges = [(loop[i], loop[(i + 1) % count]) for i in range(count)]
    for i, (a, b) in enumerate(edges):
        if math.dist(a, b) <= tolerance:
            raise ValueError(f"{label} corners {i} and {(i + 1) % count} coincide")
    for i, (a, b) in enumerate(edges):
        # An outline that folds straight back on itself overlaps its own neighbor.
        if segment_distance(edges[(i + 1) % count][1], a, b) <= tolerance:
            raise ValueError(f"{label} folds back on itself at corner {(i + 1) % count}")
        for j in range(i + 2, count):
            if (j + 1) % count != i and segments_touch(a, b, *edges[j], tolerance):
                raise ValueError(f"{label} crosses or touches itself between edges {i} and {j}")


def contains(loop, p):
    inside = False
    for a, b in zip(loop, loop[1:] + loop[:1], strict=True):
        if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < a[0] + (p[1] - a[1]) / (b[1] - a[1]) * (b[0] - a[0]):
            inside = not inside
    return inside


def clearance(inner, outer):
    """The smallest distance between two outlines, or -1 if the inner one leaves the outer one."""
    count = len(outer)
    smallest = math.inf
    for i in range(len(inner)):
        a, b = inner[i], inner[(i + 1) % len(inner)]
        if not contains(outer, a):
            return -1.0
        for j in range(count):
            c, d = outer[j], outer[(j + 1) % count]
            if segments_touch(a, b, c, d, 0.0):
                return -1.0
            smallest = min(smallest, segment_distance(a, c, d), segment_distance(c, a, b))
    return smallest


def offset_inward(loop, distance, tolerance):
    """Miter offset of a counter-clockwise outline. Rejects any result that is not `distance` inside it."""
    count = len(loop)
    normals = []
    for i in range(count):
        a, b = loop[i], loop[(i + 1) % count]
        length = math.dist(a, b)
        normals.append((-(b[1] - a[1]) / length, (b[0] - a[0]) / length))
    result = []
    for i, corner in enumerate(loop):
        before, after = normals[i - 1], normals[i]
        scale = 1 + before[0] * after[0] + before[1] * after[1]
        if scale < 1e-6:
            raise ValueError(f"inset cannot follow the sharp spike at corner {i}")
        result.append(tuple(corner[k] + distance * (before[k] + after[k]) / scale for k in range(2)))
    too_wide = ValueError(f"inset {distance} is too wide for this outline; the rim would fold over itself")
    for i in range(count):
        a, b, c, d = loop[i], loop[(i + 1) % count], result[i], result[(i + 1) % count]
        if (b[0] - a[0]) * (d[0] - c[0]) + (b[1] - a[1]) * (d[1] - c[1]) <= 0:
            raise too_wide
    try:
        require_simple(result, tolerance, "The inset outline")
    except ValueError:
        raise too_wide from None
    if signed_area(result) <= 0 or clearance(result, loop) < distance - tolerance:
        raise too_wide
    return result


def centroid(loop, total):
    pairs = list(zip(loop, loop[1:] + loop[:1], strict=True))
    return tuple(sum((a[k] + b[k]) * cross((0, 0), a, b) for a, b in pairs) / (6 * total) for k in range(2))


def extrude_profile(params):
    profile = params["profile"]
    if not 3 <= len(profile) <= MAX_CORNERS:
        raise ValueError(f"profile needs 3 to {MAX_CORNERS} corners")
    loop = [numbers(value, 2, f"Profile corner {i}") for i, value in enumerate(profile)]
    size = max(max(p[k] for p in loop) - min(p[k] for p in loop) for k in range(2))
    tolerance = size * 1e-6
    require_simple(loop, tolerance, "profile")
    total = signed_area(loop)
    if abs(total) <= size * size * 1e-9:
        raise ValueError("profile encloses no area")
    if total < 0:
        loop.reverse()
        total = -total

    depth = float(params.get("depth", 1.0))
    taper = float(params.get("taper", 1.0))
    segments = int(params.get("segments", 1))
    inset = float(params.get("inset", 0.0))
    inset_depth = float(params.get("inset_depth", 0.0))
    cap_bottom = bool(params.get("cap_bottom", True))
    cap_top = bool(params.get("cap_top", True))
    if not (math.isfinite(depth) and tolerance < depth <= 1e6):
        raise ValueError("depth must be positive and not negligible next to the profile")
    if not (math.isfinite(taper) and 0.001 <= taper <= 1000):
        raise ValueError("taper must be between 0.001 and 1000")
    if not 1 <= segments <= 64:
        raise ValueError("segments must be between 1 and 64")
    if not (math.isfinite(inset) and inset >= 0 and math.isfinite(inset_depth)):
        raise ValueError("inset must be zero or positive, and inset_depth finite")
    if inset and not cap_top:
        raise ValueError("inset needs cap_top")
    if inset_depth and not inset:
        raise ValueError("inset_depth needs a positive inset")
    if inset and inset <= tolerance:
        raise ValueError("inset is too small next to the profile")

    center = centroid(loop, total)

    def scaled(factor):
        return [tuple(center[k] + (p[k] - center[k]) * factor for k in range(2)) for p in loop]

    count = len(loop)
    vertices = []

    def add_ring(outline, z):
        start = len(vertices)
        vertices.extend((p[0], p[1], z) for p in outline)
        return [start + i for i in range(count)]

    rings = [add_ring(scaled(1 + (taper - 1) * k / segments), depth * k / segments) for k in range(segments + 1)]

    def band(lower, upper):
        return [[lower[i], lower[(i + 1) % count], upper[(i + 1) % count], upper[i]] for i in range(count)]

    faces = [face for lower, upper in zip(rings, rings[1:], strict=False) for face in band(lower, upper)]
    if cap_bottom:
        faces.append(rings[0][::-1])
    last = rings[-1]
    if inset:
        inner = offset_inward(scaled(taper), inset, tolerance)
        if inset_depth:
            floor = depth + inset_depth
            if floor <= tolerance:
                raise ValueError("inset_depth cuts through the bottom")
            if floor < depth and clearance(inner, scaled(1 + (taper - 1) * floor / depth)) <= tolerance:
                raise ValueError("The pocket would break through the tapered sides; widen inset or reduce taper")
        rim = add_ring(inner, depth)
        faces += band(last, rim)
        last = rim
        if abs(inset_depth) > tolerance:
            moved = add_ring(inner, depth + inset_depth)
            faces += band(last, moved)
            last = moved
        elif inset_depth:
            raise ValueError("inset_depth is too small next to the profile")
    if cap_top:
        faces.append(last)

    location = numbers(params.get("location", [0, 0, 0]), 3, "location")
    name = params.get("name") or "Extrusion"
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata(vertices, [], faces)
    mesh.polygons.foreach_set("use_smooth", [bool(params.get("smooth", False))] * len(mesh.polygons))
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = location
    boundary = (0 if cap_bottom else count) + (0 if cap_top else count)
    return {
        "name": obj.name,
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "dimensions": [max(v[k] for v in vertices) - min(v[k] for v in vertices) for k in range(3)],
        "boundary_edges": boundary,
        "closed": boundary == 0,
    }


try:
    __result__ = extrude_profile(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
