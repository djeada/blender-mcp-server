"""Paint a grayscale mask with strokes, into a mesh attribute (object space) or an image (UV space).

Args:
    target (str): attribute or image.
    object (str): For attribute: the mesh to paint.
    name (str): Attribute or image name. Default: mask_paint
    strokes (list[dict]): 1 to 64 strokes, each with points (1 to 256 positions: [x, y, z] in object
        space for attribute, [u, v] for image), radius, and optional strength (0-1, default 1),
        hardness (0-1, default 0.5; 1 is a hard edge) and mode (add, subtract or max; default max).
    facing (list[float]): For attribute: paint only vertices whose normal points within 90 degrees
        of this object-space direction, an approximation of projecting from that side.
    fill (float): Starting value 0 to 1 for a new mask. Default: 0
    resolution (int): For image: square size, 16 to 4096. Default: 1024
    save_path (str): For image: optional PNG path inside the output roots.

Result:
    target, name, painted (vertices or pixels above 0), mean, color_space, path, and notes.

Values are distance falloff from each stroke's polyline (a capsule chain), so a stroke is a line
of paint with the given radius. Attribute masks are per vertex (FLOAT_COLOR, POINT domain, value in
R, G and B, alpha 1): resolution follows the mesh, and with no facing every vertex within the
radius is painted, through the mesh and across UV seams. Image masks are drawn in UV space: they
stop at UV seams and ignore the 3D surface, and land where the UVs put them. Images are
Non-Color data with straight alpha 1, kept in the file packed and named as given; an existing
image or attribute of that name is repainted from fill.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math
import os

import bpy
from mathutils import Vector

MAX_STROKES = 64
MAX_POINTS = 256
MAX_VERTICES = 500000


def finite(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def parse_strokes(strokes, dimensions):
    if not isinstance(strokes, list) or not 1 <= len(strokes) <= MAX_STROKES:
        raise ValueError(f"strokes must list 1 to {MAX_STROKES} strokes")
    parsed = []
    for number, stroke in enumerate(strokes, 1):
        label = f"strokes[{number}]"
        if not isinstance(stroke, dict) or set(stroke) - {"points", "radius", "strength", "hardness", "mode"}:
            raise ValueError(f"{label} takes points, radius, strength, hardness and mode")
        points = stroke.get("points")
        if not isinstance(points, list) or not 1 <= len(points) <= MAX_POINTS:
            raise ValueError(f"{label}.points must list 1 to {MAX_POINTS} positions")
        vectors = []
        for point in points:
            if not isinstance(point, list) or len(point) != dimensions:
                raise ValueError(f"{label}.points must each have {dimensions} numbers")
            vectors.append([finite(v, f"{label}.points", -1e6, 1e6) for v in point])
        mode = stroke.get("mode", "max")
        if mode not in ("add", "subtract", "max"):
            raise ValueError(f"{label}.mode must be add, subtract or max")
        parsed.append(
            {
                "points": vectors,
                "radius": finite(stroke.get("radius"), f"{label}.radius", 1e-6, 1e6)
                if stroke.get("radius") is not None
                else None,
                "strength": finite(stroke.get("strength", 1.0), f"{label}.strength", 0, 1),
                "hardness": finite(stroke.get("hardness", 0.5), f"{label}.hardness", 0, 1),
                "mode": mode,
            }
        )
        if parsed[-1]["radius"] is None:
            raise ValueError(f"{label}.radius is required")
    return parsed


def falloff(distance, radius, hardness):
    if distance >= radius:
        return 0.0
    inner = radius * hardness
    if distance <= inner:
        return 1.0
    t = (distance - inner) / (radius - inner)
    return 1 - t * t * (3 - 2 * t)


def combine(old, value, stroke):
    value *= stroke["strength"]
    if stroke["mode"] == "add":
        return min(1.0, old + value)
    if stroke["mode"] == "subtract":
        return max(0.0, old - value)
    return max(old, value)


def segment_distance(point, a, b):
    ab = b - a
    t = 0.0 if ab.length_squared == 0 else max(0.0, min(1.0, (point - a).dot(ab) / ab.length_squared))
    return (point - (a + ab * t)).length


def paint_attribute(params, strokes, fill):
    obj = bpy.data.objects.get(params.get("object") or "")
    if obj is None or obj.type != "MESH":
        raise ValueError("object must name a mesh for target attribute")
    if obj.mode != "OBJECT" or obj.data.library:
        raise ValueError(f"'{obj.name}' must be in Object Mode and local to this file")
    mesh = obj.data
    if not 0 < len(mesh.vertices) <= MAX_VERTICES:
        raise ValueError(f"The mesh must have 1 to {MAX_VERTICES} vertices")
    name = params.get("name") or "mask_paint"
    if not isinstance(name, str) or len(name) > 63 or name.startswith(".") or name in ("position", "normal"):
        raise ValueError("name must be up to 63 characters and not a reserved attribute")
    facing = params.get("facing")
    if facing is not None:
        if not isinstance(facing, list) or len(facing) != 3:
            raise ValueError("facing must be three numbers")
        facing = Vector([finite(v, "facing", -1e6, 1e6) for v in facing])
        if facing.length == 0:
            raise ValueError("facing must not be zero")
    values = [fill] * len(mesh.vertices)
    for stroke in strokes:
        points = [Vector(p) for p in stroke["points"]]
        segments = list(zip(points, points[1:], strict=False)) or [(points[0], points[0])]
        radius = stroke["radius"]
        for vertex in mesh.vertices:
            if facing is not None and vertex.normal.dot(facing) <= 0:
                continue
            distance = min(segment_distance(vertex.co, a, b) for a, b in segments)
            if distance < radius:
                values[vertex.index] = combine(
                    values[vertex.index], falloff(distance, radius, stroke["hardness"]), stroke
                )
    existing = mesh.attributes.get(name)
    if existing is not None:
        mesh.attributes.remove(existing)
    attribute = mesh.attributes.new(name, "FLOAT_COLOR", "POINT")
    flat = []
    for value in values:
        flat += [value, value, value, 1.0]
    attribute.data.foreach_set("color", flat)
    mesh.update()
    return {
        "target": "attribute",
        "name": name,
        "object": obj.name,
        "painted": sum(1 for v in values if v > 0),
        "mean": round(sum(values) / len(values), 4),
        "color_space": "data (linear)",
        "path": None,
        "notes": [] if facing is not None else ["Without facing, strokes paint through the mesh within their radius"],
    }


def paint_image(params, strokes, fill):
    import numpy

    resolution = params.get("resolution", 1024)
    if isinstance(resolution, bool) or not isinstance(resolution, int) or not 16 <= resolution <= 4096:
        raise ValueError("resolution must be an integer from 16 to 4096")
    name = params.get("name") or "mask_paint"
    if not isinstance(name, str) or not 1 <= len(name) <= 63:
        raise ValueError("name must be 1 to 63 characters")
    path = None
    if params.get("save_path"):
        resolve = globals().get("mcp_output_path")
        if resolve is None:
            raise ValueError("This Blender add-on is too old to check output paths; update it to save images")
        try:
            path = resolve(params["save_path"], (".png",))
        except (PermissionError, OSError, ValueError) as error:
            raise ValueError(f"save_path is not allowed: {error}") from None
    existing = bpy.data.images.get(name)
    if existing is not None and (
        existing.library or tuple(existing.size) != (resolution, resolution) or existing.source != "GENERATED"
    ):
        raise ValueError(f"An image named '{name}' exists with another size or source; choose another name")

    grid = numpy.full((resolution, resolution), fill, dtype=numpy.float32)
    centres = (numpy.arange(resolution, dtype=numpy.float32) + 0.5) / resolution
    for stroke in strokes:
        points = [numpy.array(p, dtype=numpy.float32) for p in stroke["points"]]
        segments = list(zip(points, points[1:], strict=False)) or [(points[0], points[0])]
        radius = stroke["radius"]
        for a, b in segments:
            low = numpy.minimum(a, b) - radius
            high = numpy.maximum(a, b) + radius
            x0, x1 = (numpy.clip(numpy.array([low[0], high[0]]) * resolution, 0, resolution)).astype(int)
            y0, y1 = (numpy.clip(numpy.array([low[1], high[1]]) * resolution, 0, resolution)).astype(int)
            if x1 <= x0 or y1 <= y0:
                continue
            xs, ys = numpy.meshgrid(centres[x0 : x1 + 1], centres[y0 : y1 + 1])
            ab = b - a
            length = float(ab.dot(ab))
            t = (
                numpy.zeros_like(xs)
                if length == 0
                else numpy.clip(((xs - a[0]) * ab[0] + (ys - a[1]) * ab[1]) / length, 0, 1)
            )
            distance = numpy.hypot(xs - (a[0] + ab[0] * t), ys - (a[1] + ab[1] * t))
            inner = radius * stroke["hardness"]
            span = max(radius - inner, 1e-9)
            s = numpy.clip((distance - inner) / span, 0, 1)
            value = (1 - s * s * (3 - 2 * s)) * (distance < radius) * stroke["strength"]
            region = grid[y0 : y1 + 1, x0 : x1 + 1]
            if stroke["mode"] == "add":
                region[:] = numpy.minimum(1.0, region + value)
            elif stroke["mode"] == "subtract":
                region[:] = numpy.maximum(0.0, region - value)
            else:
                region[:] = numpy.maximum(region, value)
    image = existing or bpy.data.images.new(name, resolution, resolution, alpha=False, float_buffer=False)
    image.colorspace_settings.name = "Non-Color"
    rgba = numpy.ones((resolution, resolution, 4), dtype=numpy.float32)
    rgba[..., 0] = rgba[..., 1] = rgba[..., 2] = grid
    image.pixels.foreach_set(rgba.ravel())
    image.update()
    if path is not None:
        image.filepath_raw = path
        image.file_format = "PNG"
        image.save()
    image.pack()
    return {
        "target": "image",
        "name": image.name,
        "object": None,
        "painted": int((grid > 0).sum()),
        "mean": round(float(grid.mean()), 4),
        "color_space": "Non-Color",
        "path": path if path is None else os.path.abspath(path),
        "notes": ["UV-space strokes stop at seams and land where the UVs put them"],
    }


def paint(params):
    target = params.get("target")
    if target not in ("attribute", "image"):
        raise ValueError("target must be attribute or image")
    fill = finite(params.get("fill", 0.0), "fill", 0, 1)
    strokes = parse_strokes(params.get("strokes"), 3 if target == "attribute" else 2)
    if target == "attribute":
        return paint_attribute(params, strokes, fill)
    return paint_image(params, strokes, fill)


try:
    __result__ = paint(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
