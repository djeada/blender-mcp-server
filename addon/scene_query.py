"""Read-only scene queries: ground height and slope, where things land in a camera's frame, and path clearance.

Nothing here changes the scene, the selection or the active object. Surfaces and obstacles are read from the
evaluated objects, so modifiers and displacement count, and every result is deterministic and bounded.
"""

import math

import bpy
import numpy as np

from . import query_math as qm
from . import render_estimate
from .paging import paginate
from .protocol import MissingResourceError

OPERATIONS = ("surface_sample", "project", "clearance", "bounds", "render_memory")
MAX_POINTS = 2000
MAX_OBJECTS = 20000
MAX_SAMPLES = 20000
MAX_WORK = 60_000_000  # path samples times obstacles
MAX_REFINED = 300  # obstacles whose mesh is measured when `mesh` is on
CLOSEST_ROWS = 10
DEFAULT_STEP = 0.25
ANCHORS = ("origin", "center", "base")
PLACES = 4


def rounded(value, places=PLACES):
    return round(float(value), places)


def vector(values):
    return [rounded(item) for item in values]


def query(params: dict) -> dict:
    operation = params["operation"]
    if operation not in OPERATIONS:
        raise ValueError(f"Unknown operation '{operation}'. Choose from: {', '.join(OPERATIONS)}")
    handlers = {
        "surface_sample": surface_sample,
        "project": project,
        "clearance": clearance,
        "bounds": bounds,
        "render_memory": render_estimate.query,
    }
    return handlers[operation](params)


# Reading arguments ----------------------------------------------------------------------------------------------


def read_points(value, size, label, minimum=1):
    if not isinstance(value, list) or not minimum <= len(value) <= MAX_POINTS:
        raise ValueError(f"'points' must list {minimum} to {MAX_POINTS} {label}")
    rows = []
    for number, item in enumerate(value, 1):
        if (
            not isinstance(item, (list, tuple))
            or len(item) != size
            or not all(
                isinstance(part, (int, float)) and not isinstance(part, bool) and math.isfinite(part) for part in item
            )
        ):
            raise ValueError(f"points[{number}] must be {size} finite numbers")
        rows.append([float(part) for part in item])
    return np.array(rows, dtype=np.float64)


def read_names(params, key, required=False):
    names = params.get(key)
    if names is None:
        if required:
            raise ValueError(f"'{key}' is required for this operation")
        return []
    if not isinstance(names, list) or not names or len(names) > 500 or not all(isinstance(n, str) for n in names):
        raise ValueError(f"'{key}' must list 1 to 500 names")
    return list(dict.fromkeys(names))


def get_object(name):
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise MissingResourceError(f"Object '{name}' not found")
    return obj


def members(name):
    """An object, or every object in a collection and its children, sorted by name. Missing names are an error."""
    obj = bpy.data.objects.get(name)
    if obj is not None:
        return [obj]
    group = bpy.data.collections.get(name)
    if group is None:
        raise MissingResourceError(f"'{name}' is neither an object nor a collection")
    return sorted(group.all_objects, key=lambda item: item.name)


def expand(names, exclude=()):
    seen, objects = set(), []
    for name in names:
        for obj in members(name):
            if obj.name not in seen and obj.name not in exclude:
                seen.add(obj.name)
                objects.append(obj)
    if len(objects) > MAX_OBJECTS:
        raise ValueError(f"The objects expand to {len(objects)}; at most {MAX_OBJECTS} can be queried at once")
    return sorted(objects, key=lambda item: item.name)


def depsgraph():
    return bpy.context.evaluated_depsgraph_get()


# Bounds ----------------------------------------------------------------------------------------------------------


def world_corners(obj, graph):
    """Eight world-space corners of an object's evaluated bounds, or the instanced collection's, or its origin."""
    matrix = np.array(obj.matrix_world, dtype=np.float64)
    group = getattr(obj, "instance_collection", None) if obj.type == "EMPTY" else None
    if group is not None:
        inner = [
            world_corners(member, graph)
            for member in group.all_objects
            if member.type != "EMPTY" or member.instance_collection is not None
        ]
        if inner:
            stacked = np.concatenate(inner)
            low, high = (
                stacked.min(axis=0) - np.array(group.instance_offset),
                stacked.max(axis=0) - np.array(group.instance_offset),
            )
            return qm.box_corners(low, high) @ matrix[:3, :3].T + matrix[:3, 3]
    if obj.type in {"EMPTY", "LIGHT", "CAMERA", "ARMATURE", "SPEAKER", "LIGHT_PROBE"}:
        return np.repeat(matrix[:3, 3][None, :], 8, axis=0)
    evaluated = obj.evaluated_get(graph)
    local = np.array([tuple(corner) for corner in evaluated.bound_box], dtype=np.float64)
    return local @ matrix[:3, :3].T + matrix[:3, 3]


def world_box(obj, graph):
    corners = world_corners(obj, graph)
    return corners.min(axis=0), corners.max(axis=0)


def box_row(name, kind, count, low, high):
    return {
        "name": name,
        "kind": kind,
        "objects": count,
        "min": vector(low),
        "max": vector(high),
        "size": vector(high - low),
        "center": vector((low + high) / 2),
    }


def bounds(params: dict) -> dict:
    names = read_names(params, "objects", required=True)
    graph = depsgraph()
    rows, lows, highs = [], [], []
    for name in names:
        found = members(name)
        boxes = [world_box(obj, graph) for obj in found]
        if not boxes:
            rows.append({"name": name, "kind": "collection", "objects": 0})
            continue
        low = np.min([box[0] for box in boxes], axis=0)
        high = np.max([box[1] for box in boxes], axis=0)
        lows.append(low)
        highs.append(high)
        is_object = bpy.data.objects.get(name) is not None
        rows.append(box_row(name, "object" if is_object else "collection", len(found), low, high))
    page, meta = paginate(rows, params)
    result = {"operation": "bounds", "items": page, **meta}
    if lows:
        result["combined"] = box_row(
            "combined", "all", sum(row["objects"] for row in rows), np.min(lows, axis=0), np.max(highs, axis=0)
        )
    return result


# Surfaces --------------------------------------------------------------------------------------------------------


class SurfaceIndex:
    """A world-space BVH of an object's evaluated mesh, with its per-vertex attributes."""

    def __init__(self, obj, graph, attributes=()):
        from mathutils.bvhtree import BVHTree

        if obj.type != "MESH":
            raise ValueError(f"'{obj.name}' is a {obj.type} object, not a mesh")
        self.name = obj.name
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            raw = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", raw)
            matrix = np.array(obj.matrix_world, dtype=np.float64)
            self.points = raw.reshape(-1, 3).astype(np.float64) @ matrix[:3, :3].T + matrix[:3, 3]
            tri = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
            mesh.loop_triangles.foreach_get("vertices", tri)
            self.triangles = tri.reshape(-1, 3)
            if not len(self.triangles):
                raise ValueError(f"'{obj.name}' has no faces")
            self.tree = BVHTree.FromPolygons(self.points.tolist(), self.triangles.tolist(), all_triangles=True)
            self.values = {key: self.read(mesh, *key) for key in attributes}
        finally:
            evaluated.to_mesh_clear()
        self.top = float(self.points[:, 2].max())
        self.record = obj.get("mcp_terrain")
        self.base_z = float(matrix[2, 3])

    @staticmethod
    def read(mesh, name, channel):
        attribute = mesh.attributes.get(name)
        if attribute is None or attribute.domain != "POINT":
            raise ValueError(f"The surface has no per-vertex attribute '{name}'")
        count = len(mesh.vertices)
        if attribute.data_type in ("FLOAT", "INT"):
            values = np.empty(count, dtype=np.float32 if attribute.data_type == "FLOAT" else np.int32)
            attribute.data.foreach_get("value", values)
        elif attribute.data_type in ("FLOAT_COLOR", "BYTE_COLOR"):
            colors = np.empty(count * 4, dtype=np.float32)
            attribute.data.foreach_get("color", colors)
            values = colors.reshape(-1, 4)[:, "rgba".index(channel or "r")]
        else:
            raise ValueError(f"Attribute '{name}' must be a number or color attribute")
        return values.astype(np.float64)

    def down(self, x, y):
        """First hit of a ray straight down from above the surface: (point, upward normal, triangle) or None."""
        from mathutils import Vector

        hit = self.tree.ray_cast(Vector((x, y, self.top + 1.0)), Vector((0.0, 0.0, -1.0)))
        if hit[0] is None:
            return None
        normal = hit[1] if hit[1].z >= 0 else -hit[1]
        return np.array(hit[0]), np.array(normal), hit[2]

    def nearest(self, point):
        from mathutils import Vector

        hit = self.tree.find_nearest(Vector(point))
        return None if hit[0] is None else (np.array(hit[0]), float(hit[3]))

    def value(self, key, point, triangle):
        corners = self.triangles[triangle]
        a, b, c = (self.points[index] for index in corners)
        return float(self.values[key][corners] @ qm.barycentric(point, a, b, c))


def surface_objects(params, key="surfaces"):
    names = read_names(params, key, required=True)
    objects = []
    for name in names:
        obj = get_object(name)
        if obj.type != "MESH":
            raise ValueError(f"'{name}' is a {obj.type} object, not a mesh")
        objects.append(obj)
    return objects


def read_attributes(params):
    attributes = params.get("attributes")
    if attributes is None:
        return []
    if not isinstance(attributes, list) or len(attributes) > 8 or not all(isinstance(a, str) for a in attributes):
        raise ValueError("'attributes' must list up to 8 attribute names, such as 'elevation' or 'color.g'")
    keys = []
    for item in attributes:
        name, dot, channel = item.rpartition(".")
        if not dot or channel not in ("r", "g", "b", "a"):
            name, channel = item, ""
        keys.append((item, name, channel))
    return keys


def water_level(params, objects, graph):
    """(level, where it came from) for the water, or (None, None) when no level is known."""
    if params.get("water_level") is not None:
        return float(params["water_level"]), "water_level"
    if params.get("water") is not None:
        low, high = world_box(get_object(params["water"]), graph)
        return float((low[2] + high[2]) / 2), f"object {params['water']}"
    for obj in objects:
        record = obj.get("mcp_terrain")
        if record is not None and "sea_level" in record:
            return float(record["sea_level"]) + float(obj.matrix_world.translation.z), f"{obj.name} mcp_terrain"
    return None, None


def surface_sample(params: dict) -> dict:
    points = read_points(params.get("points"), 2, "[x, y] pairs")
    objects = surface_objects(params)
    graph = depsgraph()
    keys = read_attributes(params)
    attributes = [(name, channel) for _, name, channel in keys]
    surfaces = [SurfaceIndex(obj, graph, attributes) for obj in objects]
    level, source = water_level(params, objects, graph)
    waterline = None
    if level is not None:
        chords = [qm.waterline_segments(surface.points, surface.triangles, level) for surface in surfaces]
        waterline = np.concatenate(chords) if chords else np.empty((0, 2, 2))
    shore = qm.distances_to_segments(points, waterline) if waterline is not None else None
    rows, misses = [], 0
    for number, (x, y) in enumerate(points):
        best = None
        for surface in surfaces:
            hit = surface.down(x, y)
            if hit is not None and (best is None or hit[0][2] > best[1][0][2]):
                best = (surface, hit)
        row: dict = {"x": rounded(x), "y": rounded(y)}
        if best is None:
            row["hit"] = False
            misses += 1
        else:
            surface, (point, normal, triangle) = best
            row.update(z=rounded(point[2]), normal=vector(normal), slope_degrees=rounded(qm.slope_degrees(normal), 2))
            if len(surfaces) > 1:
                row["surface"] = surface.name
            if shore is not None:
                row["distance_to_water"] = (
                    None if math.isinf(shore[number]) else rounded(math.copysign(shore[number], point[2] - level))
                )
            if keys:
                row["attributes"] = {
                    label: rounded(surface.value((name, channel), point, triangle), 5) for label, name, channel in keys
                }
        rows.append(row)
    page, meta = paginate(rows, params)
    result = {"operation": "surface_sample", "surfaces": [obj.name for obj in objects], "misses": misses}
    if level is not None:
        result["water"] = {
            "level": rounded(level),
            "source": source,
            "shoreline_segments": 0 if waterline is None else len(waterline),
        }
    result.update(samples=page, **meta)
    return result


# Projection ------------------------------------------------------------------------------------------------------


def anchor_point(obj, graph, anchor):
    if anchor == "origin":
        return np.array(obj.matrix_world.translation, dtype=np.float64)
    low, high = world_box(obj, graph)
    if anchor == "center":
        return (low + high) / 2
    return np.array([(low[0] + high[0]) / 2, (low[1] + high[1]) / 2, low[2]])


def project(params: dict) -> dict:
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    scene = bpy.context.scene
    camera = get_object(params["camera"]) if params.get("camera") else scene.camera
    if camera is None:
        raise ValueError("The scene has no active camera; pass 'camera'")
    if camera.type != "CAMERA":
        raise ValueError(f"'{camera.name}' is a {camera.type} object, not a camera")
    anchor = params.get("anchor") or "origin"
    if anchor not in ANCHORS:
        raise ValueError(f"'anchor' must be one of: {', '.join(ANCHORS)}")
    graph = depsgraph()
    targets = []  # (label key, label, world point, object or None)
    if params.get("points") is not None:
        for point in read_points(params["points"], 3, "[x, y, z] points"):
            targets.append(("point", vector(point), point, None))
    for obj in expand(read_names(params, "objects")):
        targets.append(("object", obj.name, anchor_point(obj, graph, anchor), obj))
    if not targets:
        raise ValueError("Pass 'points' or 'objects' to project")
    total = len(targets)
    page, meta = paginate(targets, params)
    origin = Vector(camera.matrix_world.translation)
    forward = (camera.matrix_world.to_quaternion() @ Vector((0.0, 0.0, -1.0))).normalized()
    orthographic = camera.data.type == "ORTHO"
    rows = []
    for key, label, point, obj in page:
        x, y, depth = world_to_camera_view(scene, camera, Vector(point))
        row: dict = {key: label, "x": rounded(x), "y": rounded(1.0 - y), "depth": rounded(depth)}
        row["inside"] = bool(depth > 0 and 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0)
        if obj is not None:
            row.update(frame_bounds(scene, camera, obj, graph))
        if params.get("occlusion"):
            row.update(occlusion(scene, graph, origin, forward, orthographic, Vector(point), depth, obj))
        rows.append(row)
    result = {"operation": "project", "camera": camera.name, "anchor": anchor, "image": "x right, y down, 0 to 1"}
    result.update(items=rows, **(meta or {"total": total}))
    return result


def frame_bounds(scene, camera, obj, graph):
    """The projected bounding box [x0, y0, x1, y1] and whether any of it is in the frame."""
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    corners = [world_to_camera_view(scene, camera, Vector(corner)) for corner in world_corners(obj, graph)]
    if any(corner.z <= 0 for corner in corners):
        return {"partly_behind": True}
    xs = [corner.x for corner in corners]
    ys = [1.0 - corner.y for corner in corners]
    box = [min(xs), min(ys), max(xs), max(ys)]
    return {
        "bounds": [rounded(value) for value in box],
        "overlaps": bool(box[0] <= 1.0 and box[2] >= 0.0 and box[1] <= 1.0 and box[3] >= 0.0),
    }


def occlusion(scene, graph, origin, forward, orthographic, point, depth, obj):
    """Whether another object is hit before the point, looking from the camera."""
    if depth <= 0:
        return {"occluded": None}
    if orthographic:
        start, direction, distance = point - forward * depth, forward, depth
    else:
        direction = point - origin
        distance = direction.length
        start, direction = origin, direction.normalized()
    tolerance = max(0.02, distance * 1e-3)
    hit, _, _, _, other, _ = scene.ray_cast(graph, start, direction, distance=max(distance - tolerance, 0.0))
    if not hit:
        return {"occluded": False}
    own = obj.name if obj is not None else None
    original = other.original if hasattr(other, "original") else other
    parent = getattr(original, "parent", None)
    if own is not None and (original.name == own or (parent is not None and parent.name == own)):
        return {"occluded": False}
    return {"occluded": True, "occluder": original.name}


# Clearance -------------------------------------------------------------------------------------------------------


def path_samples(path, boxes, step):
    """Samples along the path, with the step actually used, widened when the work would be too large."""
    length = qm.polyline_length(path)
    step = step or DEFAULT_STEP
    allowed = max(len(path), min(MAX_SAMPLES, MAX_WORK // max(1, boxes)))
    if length / step + len(path) > allowed:
        step = length / max(1, allowed - len(path))
    samples, index = qm.densify(path, step)
    return samples, index, step


def at(samples, index, position):
    return {"path_index": rounded(index[position], 3), "point": vector(samples[position])}


def clearance(params: dict) -> dict:
    path = read_points(params.get("points"), 3, "[x, y, z] path vertices", minimum=2)
    graph = depsgraph()
    surfaces = [obj for obj in surface_objects(params)] if params.get("surfaces") else []
    obstacles = expand(read_names(params, "objects"), exclude={obj.name for obj in surfaces})
    if not obstacles and not surfaces and params.get("water_level") is None and not params.get("water"):
        raise ValueError("Pass 'objects', 'surfaces' or a water level to measure clearance against")
    margin = float(params.get("margin") or 0.0)
    samples, index, step = path_samples(path, len(obstacles), params.get("step"))
    exact_mesh = bool(params.get("mesh"))
    result: dict = {
        "operation": "clearance",
        "path": {
            "vertices": len(path),
            "length": rounded(qm.polyline_length(path), 3),
            "samples": len(samples),
            "step": rounded(step, 4),
        },
        "method": "mesh" if exact_mesh else "bounding box",
        "margin": margin,
    }
    violations = []
    if obstacles:
        ranked, measured = obstacle_distances(obstacles, samples, graph, exact_mesh, margin, params)

        def row(entry):
            i, distance, position = entry
            return {"object": obstacles[i].name, "distance": rounded(distance, 3), **at(samples, index, position)}

        nearest = row(ranked[0])
        result["min_distance"] = nearest["distance"]
        result["at"] = {key: nearest[key] for key in ("object", "path_index", "point")}
        result["obstacles"] = len(obstacles)
        if exact_mesh:
            result["meshes_measured"] = measured
            if measured >= MAX_REFINED and len(ranked) < len(obstacles):
                result["truncated"] = f"Only the {MAX_REFINED} nearest meshes were measured; narrow 'objects'"
        offset, limit = params.get("offset") or 0, params.get("limit") or CLOSEST_ROWS
        result["closest"] = [row(entry) for entry in ranked[offset : offset + limit]]
        result["total"] = len(ranked)
        result["next_offset"] = offset + limit if offset + limit < len(ranked) else None
        inside = [entry for entry in ranked if entry[1] < margin]
        violations += [{"kind": "object", **row(entry)} for entry in inside[: CLOSEST_ROWS * 2]]
        violation_count = len(inside)
    else:
        violation_count = 0
    if surfaces:
        result["surfaces"] = []
        for obj in surfaces:
            report = surface_clearance(SurfaceIndex(obj, graph), samples, index)
            result["surfaces"].append(report)
            if margin and report["min_distance"] is not None and report["min_distance"] < margin:
                violations.append(
                    {"kind": "surface", "object": obj.name, "distance": report["min_distance"], **report["at"]}
                )
                violation_count += 1
    level, source = water_level(params, surfaces, graph)
    if level is not None:
        heights = samples[:, 2] - level
        position = int(heights.argmin())
        result["water"] = {"level": rounded(level), "source": source, "min_height": rounded(heights[position], 3)}
        result["water"].update(at(samples, index, position))
        if margin and heights[position] < margin:
            violations.append(
                {"kind": "water", "distance": rounded(heights[position], 3), **at(samples, index, position)}
            )
            violation_count += 1
    if margin:
        violations.sort(key=lambda item: (item["distance"], item.get("object", ""), item["path_index"]))
        result["violations"] = {"count": violation_count, "items": violations[: CLOSEST_ROWS * 2]}
    return result


def obstacle_distances(obstacles, samples, graph, exact_mesh, margin, params):
    """[(obstacle index, distance, nearest sample)] ascending, and how many meshes were measured."""
    corners = [world_box(obj, graph) for obj in obstacles]
    low = np.array([box[0] for box in corners])
    high = np.array([box[1] for box in corners])
    bound, where = qm.nearest_boxes(samples, low, high)
    wanted = max(CLOSEST_ROWS, (params.get("offset") or 0) + (params.get("limit") or CLOSEST_ROWS))
    order = sorted(range(len(obstacles)), key=lambda i: (bound[i], obstacles[i].name))
    if not exact_mesh:
        return [(i, float(bound[i]), int(where[i])) for i in order], 0
    measured: dict[int, tuple[float, int]] = {}
    for i in order:
        if len(measured) >= wanted:
            cutoff = sorted(distance for distance, _ in measured.values())[wanted - 1]
            if bound[i] >= max(cutoff, margin):
                break
        if len(measured) >= MAX_REFINED:
            break
        measured[i] = mesh_distance(obstacles[i], samples, graph, float(bound[i]), int(where[i]))
    ranked = sorted(measured, key=lambda i: (measured[i][0], obstacles[i].name))
    return [(i, measured[i][0], measured[i][1]) for i in ranked], len(measured)


def mesh_distance(obj, samples, graph, fallback, fallback_sample):
    """Least distance from the samples to an object's surface, and the sample it happens at."""
    if obj.type != "MESH":
        return fallback, fallback_sample
    try:
        surface = SurfaceIndex(obj, graph)
    except ValueError:  # a mesh without faces has no surface to measure
        return fallback, fallback_sample
    best, where = math.inf, fallback_sample
    for position, sample in enumerate(samples):
        hit = surface.nearest(sample)
        if hit is not None and hit[1] < best:
            best, where = hit[1], position
    return (best if math.isfinite(best) else fallback), where


def surface_clearance(surface, samples, index):
    """Height above the ground under the path and the 3D distance to the surface, with where each is least."""
    heights = []
    for position, (x, y, z) in enumerate(samples):
        hit = surface.down(x, y)
        if hit is not None:
            heights.append((z - hit[0][2], position))
    distances = []
    for position, sample in enumerate(samples):
        hit = surface.nearest(sample)
        if hit is not None:
            distances.append((hit[1], position))
    report: dict = {"surface": surface.name, "min_height": None, "min_distance": None, "at": {}}
    if heights:
        height, position = min(heights)
        report["min_height"] = rounded(height, 3)
        report["height_at"] = at(samples, index, position)
    if distances:
        distance, position = min(distances)
        report["min_distance"] = rounded(distance, 3)
        report["at"] = at(samples, index, position)
    return report
