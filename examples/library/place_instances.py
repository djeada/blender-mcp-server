"""Repeat an object or a whole collection along a path or on a grid, with seeded variation.

Cars along a kerb, trees along a path, rows of chairs or windows of props. Copies share the source's
mesh data, and a collection source becomes lightweight collection instances.

Args:
    source (str): Object or collection name.
    mode (str): path or grid. Default: path
    points (list[[x, y, z]]): Path mode: 2 to 64 corners of the path.
    spacing (float): Path mode: distance between copies. Default: 5
    side_offset (float): Path mode: shift to the right of the walking direction (negative: left). Default: 0
    align (bool): Path mode: turn copies with the path; the source's +Y follows it. Default: true
    columns (int), rows (int): Grid mode: counts along X and Y. Default: 3, 3
    grid_spacing (list[float]): Grid mode: [x, y] distances. Default: [5, 5]
    location (list[float]): Grid mode: centre of the grid. Default: [0, 0, 0]
    rotation_z (float): Degrees added to every copy. Default: 0
    rotation_jitter (float): Random turn of up to this many degrees either way. Default: 0
    position_jitter (float): Random shift of up to this many metres in X and Y. Default: 0
    scale_jitter (float): Random scale of up to this fraction either way, 0 to 0.9. Default: 0
    skip (float): Chance of leaving a gap, 0 to 0.9. Default: 0
    name (str): Collection for the copies. Default: <source>_instances
    seed (int): Default: 0

Result:
    source, source_type, collection, count, names (first 50) and notes.

Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math
import random

import bpy
from mathutils import Matrix, Vector

MAX_COPIES = 2000


def number(params, key, default, low, high):
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{key} must be a number from {low} to {high}")
    return float(value)


def vector(value, key, size=3):
    if len(value) != size or not all(math.isfinite(item) and abs(item) <= 1e5 for item in value):
        raise ValueError(f"{key} must be {size} finite numbers")
    return Vector(value)


def along_path(points, spacing, side):
    """Positions every `spacing` metres, centred on the path, with the heading of their segment."""
    segments = [(a, b, (b - a).length) for a, b in zip(points, points[1:], strict=False) if (b - a).length > 1e-6]
    total = sum(length for _a, _b, length in segments)
    if not total:
        raise ValueError("points describe a path of no length")
    count = int(total // spacing) + 1
    if count > MAX_COPIES:
        raise ValueError(f"That is {count} copies; the limit is {MAX_COPIES}")
    start = (total - spacing * (count - 1)) / 2
    places = []
    for index in range(count):
        remaining = start + index * spacing
        for a, b, length in segments:
            if remaining <= length or (a, b, length) == segments[-1]:
                direction = (b - a) / length
                right = Vector((direction.y, -direction.x, 0))
                if right.length > 1e-6:
                    right.normalize()
                position = a + direction * min(remaining, length) + right * side
                places.append((position, math.atan2(-direction.x, direction.y)))
                break
            remaining -= length
    return places


def place_instances(params):
    source_name = params.get("source")
    source = bpy.data.objects.get(source_name or "")
    group = None if source else bpy.data.collections.get(source_name or "")
    if source is None and group is None:
        raise ValueError(f"No object or collection named '{source_name}'")
    mode = params.get("mode", "path")
    if mode == "path":
        raw = params.get("points")
        if not raw or not 2 <= len(raw) <= 64:
            raise ValueError("path mode needs 2 to 64 points")
        points = [vector(point, "points") for point in raw]
        spacing = number(params, "spacing", 5, 0.05, 1000)
        places = along_path(points, spacing, number(params, "side_offset", 0, -1000, 1000))
        if not params.get("align", True):
            places = [(position, 0.0) for position, _heading in places]
    elif mode == "grid":
        columns = int(number(params, "columns", 3, 1, MAX_COPIES))
        rows = int(number(params, "rows", 3, 1, MAX_COPIES))
        if columns * rows > MAX_COPIES:
            raise ValueError(f"That is {columns * rows} copies; the limit is {MAX_COPIES}")
        step = vector(params.get("grid_spacing", [5, 5]), "grid_spacing", 2)
        centre = vector(params.get("location", [0, 0, 0]), "location")
        places = [
            (centre + Vector(((c - (columns - 1) / 2) * step.x, (r - (rows - 1) / 2) * step.y, 0)), 0.0)
            for r in range(rows)
            for c in range(columns)
        ]
    else:
        raise ValueError("mode must be path or grid")
    base_turn = math.radians(number(params, "rotation_z", 0, -360, 360))
    turn_jitter = math.radians(number(params, "rotation_jitter", 0, 0, 180))
    shift = number(params, "position_jitter", 0, 0, 1000)
    grow = number(params, "scale_jitter", 0, 0, 0.9)
    skip = number(params, "skip", 0, 0, 0.9)
    rng = random.Random(int(number(params, "seed", 0, -1_000_000, 1_000_000)))
    name = params.get("name") or f"{source_name}_instances"
    if bpy.data.collections.get(name) is not None:
        raise ValueError(f"A collection named '{name}' already exists")

    collection = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(collection)
    bpy.context.view_layer.update()
    names = []
    for index, (position, heading) in enumerate(places):
        gap = rng.random() < skip
        angle = heading + base_turn + rng.uniform(-turn_jitter, turn_jitter)
        offset = Vector((rng.uniform(-shift, shift), rng.uniform(-shift, shift), 0))
        scale = 1.0 + rng.uniform(-grow, grow)
        if gap:
            continue
        move = Matrix.Translation(position + offset) @ Matrix.Rotation(angle, 4, "Z") @ Matrix.Scale(scale, 4)
        if group is not None:
            copy = bpy.data.objects.new(f"{name}_{index:03d}", None)
            copy.instance_type = "COLLECTION"
            copy.instance_collection = group
            collection.objects.link(copy)
            copy.matrix_world = move
        else:
            copy = source.copy()
            copy.name = f"{name}_{index:03d}"
            copy.parent = None
            collection.objects.link(copy)
            # Keep the source's own rotation and scale, but not where it stands.
            rotation_scale = source.matrix_world.to_3x3().to_4x4()
            copy.matrix_world = move @ rotation_scale
        names.append(copy.name)
    notes = []
    if source is not None and source.children:
        notes.append("Only the object was copied; put it and its children in a collection to repeat them together")
    if group is not None:
        notes.append("Instances are placed relative to the collection's offset; keep the original near the origin")
    return {
        "source": source_name,
        "source_type": "collection" if group is not None else "object",
        "collection": collection.name,
        "count": len(names),
        "names": names[:50],
        "notes": notes,
    }


try:
    __result__ = place_instances(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
