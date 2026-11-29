"""Sweep a circle or 2D outline along a path, with taper and twist: horns, tusks, tails, limbs and pipes.

Args:
    name (str): Object name. Default: Sweep
    location (list[float]): Object position. Default: [0, 0, 0]
    path (list[[x, y, z]]): 2 to 64 control points in object space, Z up, in Blender units.
    interpolation (str): catmull_rom (smooth curve through the points) or linear. Default: catmull_rom
    samples_per_segment (int): Rings per path segment, 1 to 64. Default: 8
    radii (list[float]): 1 to 64 scales of the cross-section, spread evenly over the path length.
        The first or last may be 0 for a pointed tip. Default: [0.1]
    sides (int): Corners of the circular cross-section, 3 to 128. Ignored with profile. Default: 16
    profile (list[[x, y]]): Optional cross-section of 3 to 128 corners, multiplied by the radii.
    twist (float): Degrees of rotation spread over the path length. Default: 0
    up (list[float]): Direction the cross-section's +Y faces at the start. Default: Z, or X for a vertical start.
    closed (bool): Join the end to the start, as in a ring. Default: false
    cap_start (bool): Close the first end. Default: true
    cap_end (bool): Close the last end. Default: true
    smooth (bool): Smooth shading of the sides. Default: true

Result:
    name, vertices, faces, dimensions, boundary_edges, closed, rings, sides, length, and warnings.

Frames use rotation-minimizing transport (double reflection), so the section does not flip on
bends. A closed path spreads the leftover rotation along its length to hide the seam. Corners
are mitered. Faces point outward. Overlaps from bends tighter than the section are reported in
warnings, not repaired. No UVs are created.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
from mathutils import Vector

MAX_VERTICES = 100000
MAX_BEND = math.radians(150)


def vector(value, label):
    if len(value) != 3 or not all(math.isfinite(item) and abs(item) <= 1e6 for item in value):
        raise ValueError(f"{label} must be three finite numbers no larger than 1e6")
    return Vector(value)


def catmull_rom(p0, p1, p2, p3, u):
    """Centripetal Catmull-Rom between p1 and p2, which avoids cusps and loops within a segment."""
    t0 = 0.0
    t1 = t0 + math.sqrt((p1 - p0).length)
    t2 = t1 + math.sqrt((p2 - p1).length)
    t3 = t2 + math.sqrt((p3 - p2).length)
    t = t1 + (t2 - t1) * u

    def mix(a, b, start, end):
        return a * ((end - t) / (end - start)) + b * ((t - start) / (end - start))

    a1, a2, a3 = mix(p0, p1, t0, t1), mix(p1, p2, t1, t2), mix(p2, p3, t2, t3)
    return mix(mix(a1, a2, t0, t2), mix(a2, a3, t1, t3), t1, t2)


def sample_path(points, interpolation, samples, closed):
    count = len(points)
    result = []
    for i in range(count if closed else count - 1):
        p1, p2 = points[i], points[(i + 1) % count]
        if closed:
            p0, p3 = points[i - 1], points[(i + 2) % count]
        else:
            p0 = points[i - 1] if i else p1 * 2 - p2
            p3 = points[i + 2] if i + 2 < count else p2 * 2 - p1
        for step in range(samples):
            u = step / samples
            result.append(p1.lerp(p2, u) if interpolation == "linear" else catmull_rom(p0, p1, p2, p3, u))
    if not closed:
        result.append(points[-1].copy())
    return result


def transport(r, t, next_t, step):
    """One double-reflection step (Wang et al. 2008)."""
    c1 = step.length_squared
    reflected_r = r - step * (2 * step.dot(r) / c1)
    reflected_t = t - step * (2 * step.dot(t) / c1)
    second = next_t - reflected_t
    c2 = second.length_squared
    if c2 > 1e-20:
        reflected_r = reflected_r - second * (2 * second.dot(reflected_r) / c2)
    return (reflected_r - next_t * reflected_r.dot(next_t)).normalized()


def interpolate(values, fraction):
    if len(values) == 1:
        return values[0]
    position = min(max(fraction, 0.0), 1.0) * (len(values) - 1)
    index = min(int(position), len(values) - 2)
    return values[index] + (values[index + 1] - values[index]) * (position - index)


def cross_section(params):
    profile = params.get("profile")
    if profile is None:
        sides = int(params.get("sides", 16))
        if not 3 <= sides <= 128:
            raise ValueError("sides must be between 3 and 128")
        return [(math.cos(math.tau * i / sides), math.sin(math.tau * i / sides)) for i in range(sides)]
    if not 3 <= len(profile) <= 128:
        raise ValueError("profile needs 3 to 128 corners")
    if any(len(p) != 2 or not all(math.isfinite(v) and abs(v) <= 1e6 for v in p) for p in profile):
        raise ValueError("profile corners must be pairs of finite numbers")
    section = [(float(p[0]), float(p[1])) for p in profile]
    pairs = list(zip(section, section[1:] + section[:1], strict=True))
    if any(math.dist(a, b) <= 1e-9 for a, b in pairs):
        raise ValueError("profile has coinciding neighbor corners")
    doubled_area = sum(a[0] * b[1] - a[1] * b[0] for a, b in pairs)
    if abs(doubled_area) <= 1e-12:
        raise ValueError("profile encloses no area")
    return section if doubled_area > 0 else section[::-1]


def sweep_profile(params):
    closed = bool(params.get("closed", False))
    raw = params["path"]
    if not (3 if closed else 2) <= len(raw) <= 64:
        raise ValueError("path needs 2 to 64 points, and a closed path at least 3")
    points = [vector(value, f"Path point {i}") for i, value in enumerate(raw)]
    pairs = list(zip(points, points[1:], strict=False)) + ([(points[-1], points[0])] if closed else [])
    chord = sum((b - a).length for a, b in pairs)
    if any((b - a).length <= max(chord * 1e-6, 1e-9) for a, b in pairs):
        raise ValueError("path has coinciding neighbor points; do not repeat the first point on a closed path")
    interpolation = params.get("interpolation", "catmull_rom")
    if interpolation not in ("catmull_rom", "linear"):
        raise ValueError("interpolation must be catmull_rom or linear")
    samples = int(params.get("samples_per_segment", 8))
    if not 1 <= samples <= 64:
        raise ValueError("samples_per_segment must be between 1 and 64")
    section = cross_section(params)
    sides = len(section)
    radii = [float(value) for value in params.get("radii", [0.1])]
    if not 1 <= len(radii) <= 64 or not all(math.isfinite(r) and 0 <= r <= 1e6 for r in radii):
        raise ValueError("radii needs 1 to 64 numbers that are zero or positive")
    if any(r == 0 for r in radii[1:-1]) or not any(radii) or (len(radii) == 1 and not radii[0]):
        raise ValueError("only the first or last radius may be zero")
    pointed_start, pointed_end = radii[0] == 0, radii[-1] == 0
    if closed and (pointed_start or pointed_end or not math.isclose(radii[0], radii[-1])):
        raise ValueError("a closed path needs equal, non-zero first and last radii")
    twist = float(params.get("twist", 0.0))
    if not math.isfinite(twist) or abs(twist) > 36000:
        raise ValueError("twist must be between -36000 and 36000 degrees")
    if closed and abs(math.remainder(twist, 360)) > 1e-6:
        raise ValueError("twist on a closed path must be a multiple of 360 degrees so that the seam matches")

    centers = sample_path(points, interpolation, samples, closed)
    rings = len(centers)
    if rings * sides > MAX_VERTICES:
        raise ValueError(f"{rings} rings of {sides} corners exceed {MAX_VERTICES} vertices")
    if pointed_start and pointed_end and rings < 3:
        raise ValueError("two pointed tips need at least 3 rings; raise samples_per_segment")
    steps = [centers[(i + 1) % rings] - centers[i] for i in range(rings if closed else rings - 1)]
    if any(step.length <= max(chord * 1e-9, 1e-9) for step in steps):
        raise ValueError("the sampled path has coinciding points")
    directions = [step.normalized() for step in steps]

    tangents, bends, miters = [], [], []
    for i in range(rings):
        incoming = directions[i - 1] if i or closed else directions[0]
        outgoing = directions[i] if i < len(directions) else directions[-1]
        bend = incoming.angle(outgoing, 0.0)
        if bend > MAX_BEND:
            raise ValueError(f"path doubles back near ring {i}; bends must stay under 150 degrees")
        tangent = (incoming + outgoing).normalized()
        tangents.append(tangent)
        bends.append(bend)
        # The ring at a corner lies in the bisecting plane; stretch it so the tube keeps its width.
        axis = outgoing - incoming
        miters.append((axis.normalized(), 1 / incoming.dot(tangent) - 1) if bend > 1e-6 else None)

    if params.get("up") is not None:
        up = vector(params["up"], "up")
        if up.length < 1e-9 or up.normalized().cross(tangents[0]).length < 1e-3:
            raise ValueError("up must not be zero or parallel to the start of the path")
    else:
        up = Vector((0, 0, 1)) if abs(tangents[0].z) < 0.99 else Vector((1, 0, 0))
    start = (up - tangents[0] * up.dot(tangents[0])).normalized()
    normals = [start.cross(tangents[0]).normalized()]
    for i in range(1, rings):
        normals.append(transport(normals[-1], tangents[i - 1], tangents[i], steps[i - 1]))

    lengths = [0.0]
    for step in steps:
        lengths.append(lengths[-1] + step.length)
    total = lengths[-1]
    correction = 0.0
    if closed:
        back = transport(normals[-1], tangents[-1], tangents[0], steps[-1])
        correction = -math.atan2(normals[0].cross(back).dot(tangents[0]), normals[0].dot(back))

    extent = max(math.hypot(*p) for p in section)
    vertices, outlines, reach = [], [], []
    for i in range(rings):
        fraction = lengths[i] / total
        radius = interpolate(radii, fraction)
        if (i == 0 and pointed_start) or (i == rings - 1 and pointed_end):
            outlines.append([len(vertices)])
            vertices.append(centers[i])
            reach.append(0.0)
            continue
        angle = math.radians(twist) * fraction + correction * fraction
        r = normals[i]
        b = tangents[i].cross(r)
        r, b = r * math.cos(angle) + b * math.sin(angle), b * math.cos(angle) - r * math.sin(angle)
        outline = []
        for x, y in section:
            offset = (r * x + b * y) * radius
            if miters[i] is not None:
                axis, stretch = miters[i]
                offset += axis * (offset.dot(axis) * stretch)
            outline.append(len(vertices))
            vertices.append(centers[i] + offset)
        outlines.append(outline)
        reach.append(radius * extent)

    faces = []
    for i in range(len(steps)):
        lower, upper = outlines[i], outlines[(i + 1) % rings]
        for k in range(sides):
            n = (k + 1) % sides
            if len(lower) == 1:
                faces.append([lower[0], upper[n], upper[k]])
            elif len(upper) == 1:
                faces.append([lower[k], lower[n], upper[0]])
            else:
                faces.append([lower[k], lower[n], upper[n], upper[k]])
    side_faces = len(faces)
    boundary = 0
    if not closed:
        for wanted, pointed, outline in (
            (bool(params.get("cap_start", True)), pointed_start, outlines[0][::-1]),
            (bool(params.get("cap_end", True)), pointed_end, outlines[-1]),
        ):
            if pointed:
                continue
            if wanted:
                faces.append(outline)
            else:
                boundary += sides

    warnings = []
    overlapping = sum(
        reach[i] * math.tan(bends[i] / 2) + reach[(i + 1) % rings] * math.tan(bends[(i + 1) % rings] / 2)
        > steps[i].length
        for i in range(len(steps))
    )
    if overlapping:
        warnings.append(
            f"{overlapping} segments bend more tightly than the cross-section allows, so faces may overlap; "
            "reduce radii, soften the bend or lower samples_per_segment"
        )

    location = vector(params.get("location", [0, 0, 0]), "location")
    name = params.get("name") or "Sweep"
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    mesh.from_pydata(vertices, [], faces)
    smooth = bool(params.get("smooth", True))
    mesh.polygons.foreach_set("use_smooth", [smooth and i < side_faces for i in range(len(mesh.polygons))])
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = location
    return {
        "name": obj.name,
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "dimensions": [max(v[k] for v in vertices) - min(v[k] for v in vertices) for k in range(3)],
        "boundary_edges": boundary,
        "closed": boundary == 0,
        "rings": rings,
        "sides": sides,
        "length": total,
        "warnings": warnings,
    }


try:
    __result__ = sweep_profile(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
