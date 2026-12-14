"""Scatter linked copies over a surface, such as terrain: on the ground, off the water, away from roads and buildings.

Rays are cast straight down onto the surface's evaluated mesh, so modifiers and displacement count. Each placement is
checked in order, and the result reports how many candidates each rule rejected.

Args:
    surface (str): Mesh object to place on.
    species (list[dict]): For random placement, 1 to 12 things to scatter, chosen by weight. Each has source (object or collection name),
        weight (default 1), scale ([min, max], default [0.8, 1.2]), align (0 keeps it upright, 1 follows the surface
        normal; default 0), offset (metres along its up axis; negative sinks the base), pivot (origin, or base to
        put the lowest point of its bounds on the ground; default origin), radius (clearance in metres at scale 1, kept
        free of other copies; default 0), max_slope (degrees) and height_range ([low, high], world Z).
    placements (list[dict]): Instead of species, up to 500 exact spots, each {source (object or collection name),
        xy ([x, y] in world metres), yaw (degrees about Z, default 0), scale (default 1), tilt_to_normal (0 upright,
        1 along the surface normal; default 0), pivot (origin, or base to rest the lowest point of its bounds on the
        ground; default origin), name (the copy's object name; default <name>_<position in the list>), offset, radius
        (clearance at scale 1 kept free of earlier placements), max_slope, height_range}. Each is dropped onto the
        surface with the same ray as a random placement, then checked against the rules below (max_slope, water_level
        and water_margin, masks, exclude, radius). A placement that fails is reported with the reason and is never
        moved. count, area, clusters and min_spacing do not apply.
    count (int): Copies to place, 1 to 5000. Ignored with placements. Default: 100
    area (dict): Optional {"center": [x, y], "radius": r} or {"box": [x0, y0, x1, y1]} in world metres. Default: the
        surface's extent
    max_slope (float): Steepest ground in degrees, for species without their own. Default: 35
    water_level (float): World Z of the water; copies stay above it plus water_margin. Default: the terrain recipe's
        sea level, otherwise none
    water_margin (float): Metres above the water kept clear. Default: 0.25
    masks (list[dict]): Up to 4 per-vertex attribute rules {attribute, channel r|g|b|a (for colors), min, max, soft}.
        Values between min and max are kept; with soft, they set the chance of keeping a copy from 0 at min to 1 at
        max, as in a painted density map. Default: none
    exclude (list[dict]): Places to keep clear: {"object": name of an object or collection, "margin": metres} uses the
        footprint seen from above, such as roads and buildings; {"circle": [x, y, r]}; {"box": [x0, y0, x1, y1]}
    min_spacing (float): Least distance between any two copies. Default: 0
    clusters (dict): {"count": n, "radius": metres, "share": 0 to 1}: draw that share of copies, default 0.85, around n
        random centres instead of evenly. Default: evenly
    max_triangles (int): Stop when the copies would exceed this many triangles. Default: 5000000
    name (str): Collection for the copies; it must not exist unless on_exists is replace. Default: Scatter
    on_exists (str): error, or replace: remove the copies this recipe placed under that name and place again. Things
        added to the collection since stay, and the new copies join them. Default: error
    seed (int): The same arguments and seed give the same placements. Default: 0

Result:
    collection, requested, placed, species (name, placed, triangles each), rejected (counts by rule), attempts, bounds,
    triangles, estimated_memory_mb, placement_hash, stopped (why fewer were placed, or null), names (first 30), notes.
    With placements also placed_items (name, source, position, ground Z, gap: how far the lowest point of the copy's
    bounds is above the ground, so 0 means it rests on it) and rejected_items (index, name, source, xy, reason, detail),
    each listing the first 50.

Copies share the source's mesh data; collection sources become collection instances. Only the first surface under
each point counts, so overhangs and caves are not planted. Slope is measured on the face that is hit. Sources stay
where they are: hide or move them away yourself. Triangle and memory figures are estimates.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import array
import hashlib
import json
import math
import random

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

MAX_COPIES = 5000
MAX_SPECIES = 12
MAX_MASKS = 4
MAX_ATTEMPT_FACTOR = 40
MAX_PLACEMENTS = 500
LISTED = 50  # per-placement lines in the result; the rest are counted
RULES = ("outside_area", "excluded", "no_hit", "slope", "height", "water", "mask", "spacing")


OWNER = "mcp_recipe"  # custom property on what a recipe makes: {recipe, run, sig}
UNSTABLE = {"location", "width", "height", "dimensions", "select", "hide", "show_options", "show_preview"}
UNSTABLE |= {"show_texture", "width_hidden", "show_expanded", "is_active", "is_override_data", "color_ramp"}


def run_hash(params):
    """Same arguments, same hash. on_exists says what to do with old output; it is not part of what is built."""
    spec = {key: value for key, value in params.items() if key != "on_exists"}
    return hashlib.sha1(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:12]


def read_on_exists(params, allowed=("error", "replace")):
    mode = params.get("on_exists", "error")
    if mode not in allowed:
        raise ValueError(f"on_exists must be one of {', '.join(allowed)}")
    return mode


def plain(value):
    if isinstance(value, float):
        return round(value, 5)
    if isinstance(value, (bool, int, str)):
        return value
    try:
        items = [plain(entry) for entry in value]
    except TypeError:
        return str(value)
    return sorted(items, key=str) if isinstance(value, set) else items


def settings_of(struct):
    """The plain settings of a modifier or node: numbers, flags, names and vectors, not links to other data."""
    return [
        (prop.identifier, plain(getattr(struct, prop.identifier)))
        for prop in struct.bl_rna.properties
        if prop.identifier != "rna_type"
        and prop.identifier not in UNSTABLE
        and prop.type not in ("POINTER", "COLLECTION")
    ]


def edit_signature(item):
    """A fingerprint of what a recipe made, so that a later edit is noticed: a mesh's shape and modifiers, or a
    material's nodes, settings and links. Where an object stands is not an edit."""
    digest = hashlib.sha1()
    if isinstance(item, bpy.types.Object) and item.type == "MESH":
        points = array.array("f", bytes(12 * len(item.data.vertices)))
        item.data.vertices.foreach_get("co", points)
        digest.update(points.tobytes())
        digest.update(str(len(item.data.polygons)).encode())
        for modifier in item.modifiers:
            digest.update(repr(settings_of(modifier)).encode())
    elif isinstance(item, bpy.types.Material) and item.node_tree is not None:
        tree = item.node_tree
        for node in sorted(tree.nodes, key=lambda entry: entry.name):
            digest.update(repr(settings_of(node)).encode())
            for socket in node.inputs:
                if hasattr(socket, "default_value") and not socket.is_linked:
                    digest.update(repr(plain(socket.default_value)).encode())
            ramp = getattr(node, "color_ramp", None)
            if ramp is not None:
                digest.update(repr([(plain(e.position), plain(e.color)) for e in ramp.elements]).encode())
        links = [
            (k.from_node.name, k.from_socket.identifier, k.to_node.name, k.to_socket.identifier) for k in tree.links
        ]
        digest.update(repr(sorted(links)).encode())
    return digest.hexdigest()[:12]


def mark_owned(item, recipe, params):
    item[OWNER] = {"recipe": recipe, "run": run_hash(params), "sig": edit_signature(item)}


def earlier_output(recipe, found):
    """Check that what holds the requested names is this recipe's own output and has not been edited since.

    `found` lists (kind, datablock) pairs, kind being object, material or collection. Raises, changing nothing,
    when one is someone else's or has been changed."""
    for kind, item in found:
        record = item.get(OWNER)
        if record is None or record.get("recipe") != recipe:
            raise ValueError(
                f"The {kind} '{item.name}' was not made by {recipe}, so on_exists replace leaves it alone; "
                "delete it yourself or choose another name"
            )
        if kind != "collection" and record.get("sig") != edit_signature(item):
            raise ValueError(
                f"The {kind} '{item.name}' was edited after {recipe} made it, so on_exists replace keeps it; "
                "delete it yourself or choose another name"
            )
    return found


def drop_object(obj):
    data = obj.data
    bpy.data.objects.remove(obj)
    if isinstance(data, bpy.types.Mesh) and data.users == 0:
        bpy.data.meshes.remove(data)


def remove_earlier(found):
    """Delete output that earlier_output approved. A collection loses only the objects its recipe placed (they carry
    mcp_run) and stays, to be built into again, when someone put something else in it.

    Returns what was removed, what was kept, and the collections to reuse by name."""
    removed, kept, reuse = [], [], {}
    for kind, item in found:
        if kind == "collection":
            made = [obj for obj in item.objects if obj.get("mcp_run") is not None or obj.get(OWNER) is not None]
            for obj in made:
                drop_object(obj)
            removed.append(f"{len(made)} objects of collection '{item.name}'")
            if item.objects or item.children:
                kept.append(f"collection '{item.name}': it also holds {len(item.objects)} item(s) added later")
                reuse[item.name] = item
            else:
                bpy.data.collections.remove(item)
            continue
        removed.append(f"{kind} '{item.name}'")
        if kind == "object":
            drop_object(item)
        else:
            bpy.data.materials.remove(item)
    return removed, kept, reuse


def replaced_report(outcome):
    removed, kept, _ = outcome
    return {"replaced": {"removed": removed, "kept": kept}} if removed or kept else {}


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def numbers(value, label, size, low=-1e6, high=1e6):
    if not isinstance(value, (list, tuple)) or len(value) != size:
        raise ValueError(f"{label} must be {size} numbers")
    return [number(item, label, low, high) for item in value]


def known(spec, allowed, label):
    if not isinstance(spec, dict):
        raise ValueError(f"{label} must be an object")
    unknown = sorted(set(spec) - set(allowed))
    if unknown:
        raise ValueError(f"{label} has unknown keys {unknown}; use {', '.join(sorted(allowed))}")


class Surface:
    """A world-space BVH of an object's evaluated mesh, with per-vertex attributes for masks."""

    def __init__(self, obj, depsgraph, attributes=()):
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", points)
            matrix = np.array(obj.matrix_world, dtype=np.float64)
            self.points = points.reshape(-1, 3).astype(np.float64) @ matrix[:3, :3].T + matrix[:3, 3]
            triangles = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
            mesh.loop_triangles.foreach_get("vertices", triangles)
            self.triangles = triangles.reshape(-1, 3)
            if not len(self.triangles):
                raise ValueError(f"'{obj.name}' has no faces")
            self.tree = BVHTree.FromPolygons(self.points.tolist(), self.triangles.tolist(), all_triangles=True)
            self.values = {}
            for name, channel in attributes:
                self.values[(name, channel)] = self.read(mesh, name, channel)
            self.triangle_count = len(self.triangles)
        finally:
            evaluated.to_mesh_clear()
        self.low, self.high = self.points.min(axis=0), self.points.max(axis=0)

    @staticmethod
    def read(mesh, name, channel):
        attribute = mesh.attributes.get(name)
        if attribute is None or attribute.domain != "POINT":
            raise ValueError(f"The surface has no per-vertex attribute '{name}'")
        count = len(mesh.vertices)
        if attribute.data_type == "FLOAT":
            values = np.empty(count, dtype=np.float32)
            attribute.data.foreach_get("value", values)
        elif attribute.data_type in ("FLOAT_COLOR", "BYTE_COLOR"):
            colors = np.empty(count * 4, dtype=np.float32)
            attribute.data.foreach_get("color", colors)
            values = colors.reshape(-1, 4)[:, "rgba".index(channel)]
        else:
            raise ValueError(f"Attribute '{name}' must be a float or color attribute")
        return values.astype(np.float64)

    def cast(self, x, y):
        """First hit of a ray straight down: point, upward normal and the triangle, or None."""
        hit = self.tree.ray_cast(Vector((x, y, self.high[2] + 1.0)), Vector((0.0, 0.0, -1.0)))
        if hit[0] is None:
            return None
        normal = hit[1] if hit[1].z >= 0 else -hit[1]
        return hit[0], normal, hit[2]

    def covers(self, x, y):
        return self.cast(x, y) is not None

    def sample(self, key, point, triangle):
        """The attribute interpolated across the triangle that was hit."""
        a, b, c = (self.points[index] for index in self.triangles[triangle])
        p = np.array(point)
        v0, v1, v2 = b - a, c - a, p - a
        d00, d01, d11 = v0 @ v0, v0 @ v1, v1 @ v1
        d20, d21 = v2 @ v0, v2 @ v1
        denominator = d00 * d11 - d01 * d01
        if abs(denominator) < 1e-18:
            return float(self.values[key][self.triangles[triangle][0]])
        v = (d11 * d20 - d01 * d21) / denominator
        w = (d00 * d21 - d01 * d20) / denominator
        weights = np.clip([1 - v - w, v, w], 0, 1)
        weights = weights / weights.sum()
        return float(self.values[key][self.triangles[triangle]] @ weights)


def mesh_objects(name):
    """The mesh objects of an object or collection, or an empty list."""
    obj = bpy.data.objects.get(name)
    if obj is not None:
        return [obj] if obj.type == "MESH" else []
    group = bpy.data.collections.get(name)
    return [item for item in group.all_objects if item.type == "MESH"] if group is not None else []


def triangles_of(objects, depsgraph):
    total = 0
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            total += sum(len(polygon.vertices) - 2 for polygon in mesh.polygons)
        finally:
            evaluated.to_mesh_clear()
    return total


def lowest_point(objects, origin_z):
    """Lowest world Z of the objects' bounding boxes, relative to where a copy's origin will sit."""
    if not objects:
        return 0.0
    return min(min((item.matrix_world @ Vector(corner)).z for corner in item.bound_box) for item in objects) - origin_z


def read_species(raw, depsgraph, default_slope):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SPECIES:
        raise ValueError(f"species must list 1 to {MAX_SPECIES} entries")
    allowed = {"source", "weight", "scale", "align", "offset", "pivot", "radius", "max_slope", "height_range"}
    species = []
    for number_, spec in enumerate(raw, 1):
        label = f"species[{number_}]"
        known(spec, allowed, label)
        name = spec.get("source")
        obj, group = bpy.data.objects.get(name or ""), bpy.data.collections.get(name or "")
        if obj is None and group is None:
            raise ValueError(f"{label}.source '{name}' is neither an object nor a collection")
        scale = numbers(spec.get("scale", [0.8, 1.2]), f"{label}.scale", 2, 1e-4, 1e4)
        if scale[1] < scale[0]:
            raise ValueError(f"{label}.scale must run from smallest to largest")
        pivot = spec.get("pivot", "origin")
        if pivot not in ("origin", "base"):
            raise ValueError(f"{label}.pivot must be origin or base")
        members = mesh_objects(name)
        origin_z = obj.matrix_world.translation.z if obj is not None else group.instance_offset.z
        species.append(
            {
                "name": name,
                "object": obj,
                "group": None if obj is not None else group,
                "weight": number(spec.get("weight", 1.0), f"{label}.weight", 0, 1e6),
                "scale": scale,
                "align": number(spec.get("align", 0.0), f"{label}.align", 0, 1),
                "offset": number(spec.get("offset", 0.0), f"{label}.offset", -1e4, 1e4),
                "radius": number(spec.get("radius", 0.0), f"{label}.radius", 0, 1e4),
                "max_slope": number(spec.get("max_slope", default_slope), f"{label}.max_slope", 0, 90),
                "height_range": numbers(spec.get("height_range", [-1e6, 1e6]), f"{label}.height_range", 2),
                "base": -lowest_point(members, origin_z) if pivot == "base" else 0.0,
                "triangles": triangles_of(members, depsgraph),
                "members": members,
            }
        )
    if not sum(item["weight"] for item in species):
        raise ValueError("At least one species needs a weight above 0")
    return species


def read_regions(area, exclude, surface, depsgraph):
    """The scatter area as (low x, low y, high x, high y, circle?) and exclusions as testable shapes."""
    low = [float(surface.low[0]), float(surface.low[1])]
    high = [float(surface.high[0]), float(surface.high[1])]
    circle = None
    if area is not None:
        known(area, {"center", "radius", "box"}, "area")
        if ("box" in area) == ("center" in area):
            raise ValueError("area needs either box, or center and radius")
        if "box" in area:
            box = numbers(area["box"], "area.box", 4)
            low, high = [max(low[0], box[0]), max(low[1], box[1])], [min(high[0], box[2]), min(high[1], box[3])]
        else:
            centre = numbers(area["center"], "area.center", 2)
            radius = number(area.get("radius"), "area.radius", 1e-3, 1e6)
            circle = (centre[0], centre[1], radius)
            low = [max(low[0], centre[0] - radius), max(low[1], centre[1] - radius)]
            high = [min(high[0], centre[0] + radius), min(high[1], centre[1] + radius)]
        if high[0] <= low[0] or high[1] <= low[1]:
            raise ValueError("area does not overlap the surface")
    shapes = []
    if exclude is not None and (not isinstance(exclude, list) or len(exclude) > 32):
        raise ValueError("exclude must list up to 32 places")
    for number_, spec in enumerate(exclude or [], 1):
        label = f"exclude[{number_}]"
        known(spec, {"object", "margin", "circle", "box"}, label)
        kinds = [key for key in ("object", "circle", "box") if key in spec]
        if len(kinds) != 1:
            raise ValueError(f"{label} needs exactly one of object, circle or box")
        if kinds[0] == "circle":
            shapes.append(("circle", numbers(spec["circle"], f"{label}.circle", 3)))
        elif kinds[0] == "box":
            shapes.append(("box", numbers(spec["box"], f"{label}.box", 4)))
        else:
            objects = mesh_objects(spec["object"])
            if not objects:
                raise ValueError(f"{label}.object '{spec['object']}' is not a mesh object or a collection with meshes")
            margin = number(spec.get("margin", 0.0), f"{label}.margin", 0, 1e4)
            shapes.append(("mesh", ([Surface(item, depsgraph) for item in objects], margin)))
    return low, high, circle, shapes


def blocked(shapes, x, y):
    for kind, data in shapes:
        if kind == "circle":
            if math.hypot(x - data[0], y - data[1]) <= data[2]:
                return True
        elif kind == "box":
            if data[0] <= x <= data[2] and data[1] <= y <= data[3]:
                return True
        else:
            footprints, margin = data
            probes = [(x, y)]
            if margin > 0:
                probes += [
                    (x + math.cos(angle) * margin, y + math.sin(angle) * margin)
                    for angle in np.linspace(0, math.tau, 8, endpoint=False)
                ]
            if any(item.covers(px, py) for item in footprints for px, py in probes):
                return True
    return False


def pick(species, rng):
    total = sum(item["weight"] for item in species)
    mark = rng.uniform(0, total)
    for item in species:
        mark -= item["weight"]
        if mark <= 0 and item["weight"] > 0:
            return item
    return next(item for item in reversed(species) if item["weight"] > 0)


def orientation(normal, align, yaw):
    up = Vector((0.0, 0.0, 1.0))
    axis = up.lerp(normal, align)
    axis.normalize()
    return up.rotation_difference(axis).to_matrix().to_4x4() @ Matrix.Rotation(yaw, 4, "Z"), axis


def read_masks(masks):
    """Per-vertex attribute rules as (attribute, channel, low, high, soft) tuples."""
    masks = masks or []
    if not isinstance(masks, list) or len(masks) > MAX_MASKS:
        raise ValueError(f"masks must list up to {MAX_MASKS} rules")
    rules = []
    for number_, spec in enumerate(masks, 1):
        label = f"masks[{number_}]"
        known(spec, {"attribute", "channel", "min", "max", "soft"}, label)
        channel = spec.get("channel", "r")
        if channel not in ("r", "g", "b", "a"):
            raise ValueError(f"{label}.channel must be r, g, b or a")
        low = number(spec.get("min", -1e30), f"{label}.min", -1e30, 1e30)
        high = number(spec.get("max", 1e30), f"{label}.max", -1e30, 1e30)
        if high <= low:
            raise ValueError(f"{label}.max must exceed min")
        rules.append((str(spec.get("attribute") or ""), channel, low, high, bool(spec.get("soft", False))))
    return rules


def read_clusters(clusters):
    """(count, radius, share) of the clump settings, or None when placement is even."""
    if clusters is None:
        return None
    known(clusters, {"count", "radius", "share"}, "clusters")
    return (
        int(number(clusters.get("count"), "clusters.count", 1, 500)),
        number(clusters.get("radius"), "clusters.radius", 0.01, 1e5),
        number(clusters.get("share", 0.85), "clusters.share", 0, 1),
    )


def scatter(params):
    bpy.context.view_layer.update()  # objects made by earlier calls have no up-to-date transforms until now
    surface_object = bpy.data.objects.get(params.get("surface") or "")
    if surface_object is None or surface_object.type != "MESH":
        raise ValueError(f"'{params.get('surface')}' is not a mesh object")
    name = params.get("name") or "Scatter"
    mode = read_on_exists(params)
    taken = [("collection", bpy.data.collections[name])] if name in bpy.data.collections else []
    if taken and mode == "error":
        raise ValueError(
            f"A collection named '{name}' already exists; choose another name, delete it or pass on_exists replace"
        )
    earlier = earlier_output("scatter-on-surface", taken)
    count = int(number(params.get("count", 100), "count", 1, MAX_COPIES))
    default_slope = number(params.get("max_slope", 35.0), "max_slope", 0, 90)
    spacing = number(params.get("min_spacing", 0.0), "min_spacing", 0, 1e4)
    seed = int(number(params.get("seed", 0), "seed", -1_000_000, 1_000_000))
    triangle_limit = int(number(params.get("max_triangles", 5_000_000), "max_triangles", 1, 1e9))
    margin_above = number(params.get("water_margin", 0.25), "water_margin", -1e3, 1e3)

    listed = params.get("placements")
    if listed is None and params.get("species") is None:
        raise ValueError("Pass species to scatter at random, or placements to put things at exact spots")
    if listed is not None:
        extra = [key for key in ("species", "area", "clusters") if params.get(key) is not None]
        extra += ["min_spacing"] if params.get("min_spacing") else []
        if extra:
            raise ValueError(f"placements puts things exactly where you list them; remove {', '.join(extra)}")

    record = surface_object.get("mcp_terrain")
    water = params.get("water_level")
    if water is None and record is not None and "sea_level" in record:
        water = record["sea_level"] + surface_object.matrix_world.translation.z
    water = None if water is None else number(water, "water_level", -1e6, 1e6)

    rules = read_masks(params.get("masks"))
    clusters = read_clusters(params.get("clusters"))

    depsgraph = bpy.context.evaluated_depsgraph_get()
    if listed is not None:
        items, species = read_placements(listed, default_slope, depsgraph)
    else:
        species = read_species(params.get("species"), depsgraph, default_slope)
    surface = Surface(surface_object, depsgraph, [(rule[0], rule[1]) for rule in rules])
    low, high, circle, shapes = read_regions(params.get("area"), params.get("exclude"), surface, depsgraph)
    if listed is not None:
        freed = {  # names the objects that on_exists replace removes will give back
            obj.name
            for kind, item in earlier
            if kind == "collection"
            for obj in item.objects
            if obj.get("mcp_run") is not None or obj.get(OWNER) is not None
        }
        rules_in_force = (rules, shapes, water, margin_above, triangle_limit, seed)
        planned = plan_listed(items, name, surface, rules_in_force, freed)
        return create((name, params, earlier), planned[0], surface_object, species, planned[1])

    rng = random.Random(f"scatter-{seed}")
    cluster_radius, cluster_share = (clusters[1], clusters[2]) if clusters is not None else (0.0, 0.0)
    centres = []
    if clusters is not None:
        for _ in range(clusters[0]):
            centres.append((rng.uniform(low[0], high[0]), rng.uniform(low[1], high[1])))
    reach = max(item["radius"] * item["scale"][1] for item in species)
    cell = max(2 * reach + spacing, 1e-3)
    grid = {}
    rejected = dict.fromkeys(RULES, 0)
    placements = []
    triangles = 0
    stopped = None
    attempts = 0
    limit = count * MAX_ATTEMPT_FACTOR

    while len(placements) < count and attempts < limit:
        attempts += 1
        chosen = pick(species, rng)
        if centres and rng.random() < cluster_share:
            cx, cy = rng.choice(centres)
            x, y = rng.gauss(cx, cluster_radius / 2), rng.gauss(cy, cluster_radius / 2)
        else:
            x, y = rng.uniform(low[0], high[0]), rng.uniform(low[1], high[1])
        scale = rng.uniform(*chosen["scale"])
        yaw = rng.uniform(0.0, math.tau)
        keep = rng.random()  # drawn every time so a rejection never shifts later draws
        if not (low[0] <= x <= high[0] and low[1] <= y <= high[1]) or (
            circle is not None and math.hypot(x - circle[0], y - circle[1]) > circle[2]
        ):
            rejected["outside_area"] += 1
            continue
        hit = surface.cast(x, y)
        if hit is None:
            rejected["no_hit"] += 1
            continue
        point, normal, triangle = hit
        if math.degrees(math.acos(min(normal.z, 1.0))) > chosen["max_slope"]:
            rejected["slope"] += 1
        elif not chosen["height_range"][0] <= point.z <= chosen["height_range"][1]:
            rejected["height"] += 1
        elif water is not None and point.z < water + margin_above:
            rejected["water"] += 1
        elif not passes_masks(surface, rules, point, triangle, keep):
            rejected["mask"] += 1
        elif shapes and blocked(shapes, x, y):
            rejected["excluded"] += 1
        elif crowded(grid, cell, x, y, chosen["radius"] * scale, spacing):
            rejected["spacing"] += 1
        else:
            if triangles + chosen["triangles"] > triangle_limit:
                stopped = "max_triangles"
                break
            triangles += chosen["triangles"]
            grid.setdefault((int(x // cell), int(y // cell)), []).append((x, y, chosen["radius"] * scale))
            placements.append((chosen, point, normal, scale, yaw, {}))
    if stopped is None and len(placements) < count:
        stopped = "attempts"

    return create(
        (name, params, earlier),
        placements,
        surface_object,
        species,
        (rejected, attempts, triangles, count, stopped, seed),
    )


def read_placements(raw, default_slope, depsgraph):
    """The listed placements, checked, and the species (one per source and pivot) they draw on."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PLACEMENTS:
        raise ValueError(f"placements must list 1 to {MAX_PLACEMENTS} entries")
    allowed = {"source", "xy", "yaw", "scale", "tilt_to_normal", "pivot", "name", "offset", "radius"}
    allowed |= {"max_slope", "height_range"}
    species, items, names = {}, [], set()
    for number_, spec in enumerate(raw, 1):
        label = f"placements[{number_}]"
        known(spec, allowed, label)
        source = spec.get("source")
        if not isinstance(source, str) or not (source in bpy.data.objects or source in bpy.data.collections):
            raise ValueError(f"{label}.source '{source}' is neither an object nor a collection")
        pivot = spec.get("pivot", "origin")
        if pivot not in ("origin", "base"):
            raise ValueError(f"{label}.pivot must be origin or base")
        given = spec.get("name")
        if given is not None:
            if not isinstance(given, str) or not 1 <= len(given) <= 63:
                raise ValueError(f"{label}.name must be 1 to 63 characters")
            if given in names:
                raise ValueError(f"{label}.name '{given}' is used twice")
            names.add(given)
        if (source, pivot) not in species:
            species[(source, pivot)] = read_species([{"source": source, "pivot": pivot}], depsgraph, default_slope)[0]
        items.append(
            {
                "label": given,
                "source": source,
                "species": species[(source, pivot)],
                "xy": numbers(spec.get("xy"), f"{label}.xy", 2),
                "yaw": math.radians(number(spec.get("yaw", 0.0), f"{label}.yaw", -3600, 3600)),
                "scale": number(spec.get("scale", 1.0), f"{label}.scale", 1e-4, 1e4),
                "align": number(spec.get("tilt_to_normal", 0.0), f"{label}.tilt_to_normal", 0, 1),
                "offset": number(spec.get("offset", 0.0), f"{label}.offset", -1e4, 1e4),
                "radius": number(spec.get("radius", 0.0), f"{label}.radius", 0, 1e4),
                "max_slope": number(spec.get("max_slope", default_slope), f"{label}.max_slope", 0, 90),
                "height_range": numbers(spec.get("height_range", [-1e6, 1e6]), f"{label}.height_range", 2),
            }
        )
    return items, list(species.values())


def plan_listed(items, name, surface, settings, freed):
    """Test each listed placement against the same rules as a random one, in order, and never move one.

    Returns the placements that pass and the tally create() reports, with one line for each that does not."""
    rules, shapes, water, margin_above, triangle_limit, seed = settings
    taken = {obj.name for obj in bpy.data.objects} - freed
    rejected = dict.fromkeys(("no_hit", "slope", "height", "water", "mask", "excluded", "spacing", "triangles"), 0)
    placements, skipped, clear, triangles, stopped = [], [], [], 0, None
    for index, item in enumerate(items):
        chosen, (x, y) = item["species"], item["xy"]
        label = item["label"] or f"{name}_{index:04d}"  # from the list's position, so it stays put when others change
        if item["label"] in taken:  # a name you chose is a mistake whether or not the spot passes its rules
            raise ValueError(f"placements[{index + 1}] would be named '{label}', which another object already has")
        reason, detail = None, ""
        hit = surface.cast(x, y)
        if hit is None:
            reason, detail = "no_hit", "there is no surface under this point"
        else:
            point, normal, triangle = hit
            slope = math.degrees(math.acos(min(normal.z, 1.0)))
            keep = random.Random(f"scatter-{seed}-{index}").random()
            reach = item["radius"] * item["scale"]
            other = next((entry for entry in clear if math.hypot(x - entry[1], y - entry[2]) < reach + entry[3]), None)
            if slope > item["max_slope"]:
                reason, detail = (
                    "slope",
                    f"the ground slopes {slope:.1f} degrees and max_slope is {item['max_slope']:g}",
                )
            elif not item["height_range"][0] <= point.z <= item["height_range"][1]:
                reason, detail = "height", f"the ground is at z {point.z:.2f}, outside height_range"
            elif water is not None and point.z < water + margin_above:
                reason = "water"
                detail = f"the ground is {point.z - water:.2f} m above the water and water_margin is {margin_above:g}"
            elif not passes_masks(surface, rules, point, triangle, keep):
                reason, detail = "mask", "a mask rule rejects this spot"
            elif shapes and blocked(shapes, x, y):
                reason, detail = "excluded", "this spot is inside an excluded place"
            elif other is not None:
                reason, detail = "spacing", f"its clearance overlaps '{other[0]}', which is earlier in the list"
            elif triangles + chosen["triangles"] > triangle_limit:
                reason, detail, stopped = "triangles", "max_triangles would be exceeded", "max_triangles"
        if reason is not None:
            rejected[reason] += 1
            skipped.append(
                {
                    "index": index,
                    "name": label,
                    "source": item["source"],
                    "xy": [x, y],
                    "reason": reason,
                    "detail": detail,
                }
            )
            continue
        if label in taken:
            raise ValueError(f"placements[{index + 1}] would be named '{label}', which another object already has")
        taken.add(label)
        triangles += chosen["triangles"]
        clear.append((label, x, y, item["radius"] * item["scale"]))
        extra = {"label": label, "align": item["align"], "offset": item["offset"]}
        placements.append((chosen, point, normal, item["scale"], item["yaw"], extra))
    return placements, (rejected, len(items), triangles, len(items), stopped, seed, skipped)


def lowest_world(copy, chosen):
    """Lowest world Z of a placed copy's bounding boxes."""
    if chosen["object"] is not None:
        parts = [(copy.matrix_world, chosen["object"].bound_box)]
    else:
        shift = Matrix.Translation(-chosen["group"].instance_offset)
        parts = [(copy.matrix_world @ shift @ member.matrix_world, member.bound_box) for member in chosen["members"]]
    if not parts:
        return float(copy.matrix_world.translation.z)
    return min((matrix @ Vector(corner)).z for matrix, box in parts for corner in box)


def passes_masks(surface, rules, point, triangle, keep):
    for attribute, channel, low, high, soft in rules:
        value = surface.sample((attribute, channel), point, triangle)
        if soft:
            if keep >= min(max((value - low) / (high - low), 0.0), 1.0):
                return False
        elif not low <= value <= high:
            return False
    return True


def crowded(grid, cell, x, y, radius, spacing):
    gx, gy = int(x // cell), int(y // cell)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for ox, oy, other in grid.get((gx + dx, gy + dy), ()):
                if math.hypot(x - ox, y - oy) < max(radius + other, spacing):
                    return True
    return False


def create(output, placements, surface_object, species, tally):
    name, params, earlier = output
    rejected, attempts, triangles, count, stopped, seed = tally[:6]
    skipped = tally[6] if len(tally) > 6 else None  # set when placements were listed one by one
    replaced = remove_earlier(earlier)
    collection = replaced[2].get(name)  # kept because someone added to it: the copies go back in
    if collection is None:
        collection = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(collection)
    made = []
    run = run_hash(params)
    names = []
    counts = {id(item): 0 for item in species}
    positions = []
    report = []
    try:
        for index, (chosen, point, normal, scale, yaw, extra) in enumerate(placements):
            turn, axis = orientation(normal, extra.get("align", chosen["align"]), yaw)
            lift = axis * (extra.get("offset", chosen["offset"]) + chosen["base"] * scale)
            move = Matrix.Translation(point + lift) @ turn @ Matrix.Scale(scale, 4)
            label = extra.get("label") or f"{name}_{index:04d}"
            if chosen["object"] is not None:
                source = chosen["object"]
                copy = source.copy()
                copy.name = label
                copy.parent = None
                collection.objects.link(copy)
                copy.matrix_world = move @ source.matrix_world.to_3x3().to_4x4()
            else:
                copy = bpy.data.objects.new(label, None)
                copy.instance_type = "COLLECTION"
                copy.instance_collection = chosen["group"]
                collection.objects.link(copy)
                copy.matrix_world = move
            copy["mcp_run"] = run  # also replaces a mark the source carried, so only copies made here carry it
            copy.pop(OWNER, None)
            if skipped is not None:
                report.append(
                    {
                        "name": copy.name,
                        "source": chosen["name"],
                        "position": [round(float(v), 3) for v in copy.matrix_world.translation],
                        "ground": round(float(point.z), 3),
                        "gap": round(float(lowest_world(copy, chosen) - point.z), 4),
                    }
                )
            made.append(copy)
            counts[id(chosen)] += 1
            names.append(copy.name)
            positions.append(point)
    except Exception:
        for obj in made:
            bpy.data.objects.remove(obj)
        if not collection.objects and not collection.children:
            bpy.data.collections.remove(collection)
        raise
    shared = {}
    for chosen in species:
        for member in chosen["members"]:
            shared[member.data.name] = len(member.data.vertices) * 12 + len(member.data.polygons) * 40
    memory = (sum(shared.values()) + len(names) * 1200) / 1e6
    digest = hashlib.sha1(
        np.round(np.array([tuple(point) for point in positions]).reshape(-1, 3), 3).astype("<f4").tobytes()
    )
    if skipped is not None:  # listed placements are the same only if their names, turns and sizes are too
        digest.update(json.dumps([[item["name"], item["position"]] for item in report]).encode())
        turns = [[tuple(row) for row in copy.matrix_world.to_3x3()] for copy in made]
        digest.update(np.round(np.array(turns, dtype=np.float64), 4).astype("<f4").tobytes())
    digest = digest.hexdigest()[:12]
    mark_owned(collection, "scatter-on-surface", params)
    collection["mcp_scatter"] = {
        "surface": surface_object.name,
        "seed": seed,
        "placed": len(names),
        "species": [item["name"] for item in species],
    }
    notes = []
    if skipped is not None and len(names) < count:
        notes.append(f"Placed {len(names)} of {count}: rejected_items says why each of the others was not placed")
    elif len(names) < count:
        notes.append(
            f"Placed {len(names)} of {count}: relax the rules with the most entries in 'rejected', or lower count"
        )
    if any(item["object"] is not None and item["object"].children for item in species):
        notes.append(
            "Only the object was copied, not its children; put the parts in a collection to scatter them together"
        )
    if any(item["triangles"] == 0 for item in species):
        notes.append("A species has no mesh geometry, so it adds nothing to the triangle estimate")
    bounds = None
    if positions:
        array = np.array([tuple(point) for point in positions])
        bounds = {
            "min": [round(float(v), 3) for v in array.min(axis=0)],
            "max": [round(float(v), 3) for v in array.max(axis=0)],
        }
    extras = {}
    if skipped is not None:
        extras = {"placed_items": report[:LISTED], "rejected_items": skipped[:LISTED]}
        if len(report) > LISTED or len(skipped) > LISTED:
            notes.append(f"Listing the first {LISTED} placed and the first {LISTED} rejected items")
    return {
        "collection": collection.name,
        "requested": count,
        "placed": len(names),
        "species": [
            {"name": item["name"], "placed": counts[id(item)], "triangles_each": item["triangles"]} for item in species
        ],
        "rejected": rejected,
        "attempts": attempts,
        "bounds": bounds,
        "triangles": triangles,
        "estimated_memory_mb": round(memory, 2),
        "placement_hash": digest,
        "stopped": stopped,
        "names": names[:30],
        "notes": notes,
        **extras,
        **replaced_report(replaced),
    }


try:
    __result__ = scatter(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
