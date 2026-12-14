"""Create an ocean with Blender's Ocean modifier, a depth-aware water shader and a shoreline taken from the terrain.

The water is one mesh at the sea level. Its grid is fine over `extent` and grows toward `horizon`, so the water can run
to the horizon without many vertices. Depth and distance to the shore are measured on the terrain's real surface,
never assumed to be a circle, and feed the shader's shallow-to-deep colour, transparency and foam.

Args:
    name (str): Object name; it must not exist unless on_exists is replace. Default: Ocean
    on_exists (str): error, or replace: remove this recipe's earlier object and its <name>_Water material, unedited
        since, and build again. Default: error
    terrain (str): Terrain mesh object that the water meets. Without it the sea is open and deep. Default: none
    sea_level (float): World Z of the water. Default: the terrain recipe's sea level, otherwise 0
    extent (float): Side in metres of the finely meshed square around the terrain (or origin). Default: 1.6 times the
        terrain's larger side, otherwise 400
    horizon (float): Metres from the centre to the farthest water; 0 stops at extent. Default: 3000 with camera,
        otherwise 0
    resolution (int): Cells across extent, 16 to 400. Default: 160
    camera (str): Camera to check; reports whether water covers the frame below the horizon. Default: none
    waves (dict): height (significant wave height in metres), wind_direction (degrees, 0 is +X), wind_speed (m/s),
        choppiness (0 to 2), seed (int). Defaults: 0.5, 0, 12, 1, 0
    water (dict): ior, roughness, shallow_color and deep_color ([r, g, b]), clarity (metres of depth over which the
        bed fades from view). Defaults: 1.333, 0.03, [0.05, 0.42, 0.42], [0.005, 0.06, 0.14], 7
    shore (dict): foam (0 to 1 amount), foam_width (metres of surf from the waterline), breaking (bool: also foam on
        crests near the shore), beach_width and wet_width (metres inland, for the terrain masks). Defaults: 0.6,
        2.5, false, 6, 3
    animate (bool): Drive the waves with the frame number. Default: false
    update_terrain (bool): Rewrite the terrain's shore_distance for this waterline and write beach and wetness masks
        on it. Default: true

Result:
    name, material, sea_level, vertices, wave_height (achieved), depth_range, shoreline (contour points and the
    terrain it came from), camera (coverage report), terrain_updated, attributes and engine_notes.

The water mesh has per-vertex float attributes: depth (metres of water over the terrain; the terrain recipe's
elevation convention) and shore_distance (metres to the waterline, positive over water, negative over land). Distances
are measured to points on the contour, so they are accurate to about one terrain cell. The terrain gets beach and
wetness masks (0 to 1), and shore_distance recomputed to this waterline.
Foam, absorption and the shallow-to-deep gradient are shading approximations, not a fluid simulation: there are no
caustics, spray or wave breaking in the geometry. Cycles shows refraction of the sea bed; in EEVEE enable screen-space
refraction and expect less accurate transparency. The waves are spectral (Phillips) and tile every `extent` metres.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import array
import hashlib
import json
import math
from types import SimpleNamespace

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

WAVE_KEYS = {"height", "wind_direction", "wind_speed", "choppiness", "seed"}
WATER_KEYS = {"ior", "roughness", "shallow_color", "deep_color", "clarity"}
SHORE_KEYS = {"foam", "foam_width", "breaking", "beach_width", "wet_width"}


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


def group(value, allowed, label):
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError(f"{label} accepts {', '.join(sorted(allowed))}")
    return value


def colour(value, label):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{label} must be [r, g, b]")
    return tuple(number(item, label, 0, 1) for item in value) + (1.0,)


class Terrain:
    """The terrain's evaluated mesh in world space: height queries and the contour at a water level."""

    def __init__(self, obj, depsgraph):
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            raw = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", raw)
            matrix = np.array(obj.matrix_world, dtype=np.float64)
            self.points = raw.reshape(-1, 3).astype(np.float64) @ matrix[:3, :3].T + matrix[:3, 3]
            triangles = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
            mesh.loop_triangles.foreach_get("vertices", triangles)
            edges = np.empty(len(mesh.edges) * 2, dtype=np.int32)
            mesh.edges.foreach_get("vertices", edges)
        finally:
            evaluated.to_mesh_clear()
        if not len(triangles):
            raise ValueError(f"'{obj.name}' has no faces")
        self.edges = edges.reshape(-1, 2)
        self.tree = BVHTree.FromPolygons(self.points.tolist(), triangles.reshape(-1, 3).tolist(), all_triangles=True)
        self.low, self.high = self.points.min(axis=0), self.points.max(axis=0)

    def height(self, x, y):
        hit = self.tree.ray_cast(Vector((x, y, self.high[2] + 1.0)), Vector((0.0, 0.0, -1.0)))
        return None if hit[0] is None else hit[0].z

    def contour(self, level):
        """Where the terrain crosses `level`, as XY points on its mesh edges."""
        a, b = self.points[self.edges[:, 0]], self.points[self.edges[:, 1]]
        above_a, above_b = a[:, 2] >= level, b[:, 2] >= level
        crossing = above_a != above_b
        a, b = a[crossing], b[crossing]
        fraction = ((a[:, 2] - level) / (a[:, 2] - b[:, 2]))[:, None]
        return (a + fraction * (b - a))[:, :2]


def distances_to(points, xy):
    """Horizontal distance from each (x, y) to the nearest contour point."""
    tree = KDTree(len(points))
    for index, (px, py) in enumerate(points):
        tree.insert((px, py, 0.0), index)
    tree.balance()
    return np.array([tree.find((x, y, 0.0))[2] for x, y in xy])


def graded_axis(extent, cells, horizon):
    """Even spacing over the extent, then cells that grow by a third each step out to the horizon."""
    half = extent / 2
    inner = np.linspace(-half, half, cells + 1)
    if horizon <= half:
        return inner, cells
    outer, step = [half], extent / cells
    while outer[-1] < horizon - 1e-6:
        step *= 1.35
        outer.append(min(outer[-1] + step, horizon))
    right = np.array(outer[1:])
    return np.concatenate((-right[::-1], inner, right)), len(right)


def build_mesh(name, xs, ys):
    x, y = np.meshgrid(xs, ys)
    columns = len(xs)
    index = np.arange(len(xs) * len(ys)).reshape(len(ys), columns)
    quads = np.column_stack(
        (index[:-1, :-1].ravel(), index[:-1, 1:].ravel(), index[1:, 1:].ravel(), index[1:, :-1].ravel())
    )
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(np.column_stack((x.ravel(), y.ravel(), np.zeros(x.size))).tolist(), [], quads.tolist())
    mesh.polygons.foreach_set("use_smooth", np.ones(len(mesh.polygons), dtype=bool))
    return mesh, x.ravel(), y.ravel()


class Graph:
    def __init__(self, material):
        self.nodes, self.links = material.node_tree.nodes, material.node_tree.links
        self.nodes.clear()
        self.count = 0

    def node(self, kind, **settings):
        made = self.nodes.new(kind)
        made.location = (-1200 + (self.count % 7) * 210, -(self.count // 7) * 280)
        self.count += 1
        for key, value in settings.items():
            setattr(made, key, value)
        return made

    def put(self, node, name, value):
        if isinstance(value, (int, float, tuple)):
            node.inputs[name].default_value = value
        else:
            self.links.new(value, node.inputs[name])

    def math(self, operation, a, b=None, clamp=False):
        made = self.node("ShaderNodeMath", operation=operation, use_clamp=clamp)
        for index, value in enumerate((a, b)):
            if value is not None:
                self.put(made, index, value)
        return made.outputs[0]

    def remap(self, value, low, high, to_low=0.0, to_high=1.0):
        made = self.node("ShaderNodeMapRange", clamp=True)
        for key, item in (("From Min", low), ("From Max", high), ("To Min", to_low), ("To Max", to_high)):
            made.inputs[key].default_value = item
        self.put(made, "Value", value)
        return made.outputs["Result"]

    def mix(self, kind, factor, a, b):
        made = self.node("ShaderNodeMix", data_type=kind, clamp_factor=True)
        first = {"FLOAT": 2, "RGBA": 6}[kind]
        self.put(made, 0, factor)
        self.put(made, first, a)
        self.put(made, first + 1, b)
        return made.outputs[{"FLOAT": 0, "RGBA": 2}[kind]]

    def attribute(self, name, output="Fac"):
        return self.node("ShaderNodeAttribute", attribute_type="GEOMETRY", attribute_name=name).outputs[output]

    def noise(self, position, feature, detail=4.0, offset=0.0):
        mapping = self.node("ShaderNodeMapping")
        mapping.inputs["Scale"].default_value = [1.0 / feature] * 3
        mapping.inputs["Location"].default_value = (offset, offset * 1.7, 0.0)
        self.links.new(position, mapping.inputs["Vector"])
        made = self.node("ShaderNodeTexNoise")
        made.inputs["Scale"].default_value = 1.0
        made.inputs["Detail"].default_value = detail
        self.links.new(mapping.outputs["Vector"], made.inputs["Vector"])
        return made.outputs["Fac"]


def water_material(name, water, shore, wave_height):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    for flag in ("use_screen_refraction", "use_raytrace_refraction"):
        if hasattr(material, flag):
            setattr(material, flag, True)
    g = Graph(material)
    position = g.node("ShaderNodeTexCoord").outputs["Object"]
    depth, distance = g.attribute("depth"), g.attribute("shore_distance")
    clarity = water["clarity"]

    deep = g.remap(depth, 0.0, clarity)
    colour_ = g.mix("RGBA", deep, water["shallow_color"], water["deep_color"])
    see_through = g.remap(depth, 0.0, clarity * 0.8, 1.0, 0.1)

    surface = g.node("ShaderNodeBsdfPrincipled")
    surface.inputs["Roughness"].default_value = water["roughness"]
    surface.inputs["IOR"].default_value = water["ior"]
    for socket in ("Transmission Weight", "Transmission"):
        if socket in surface.inputs:
            g.put(surface, socket, see_through)
            break
    g.links.new(colour_, surface.inputs["Base Color"])
    # Ripples at three scales, so the surface still reads at the horizon and up close.
    ripples = g.math(
        "ADD",
        g.math("ADD", g.noise(position, 0.7, 6.0, 5.0), g.math("MULTIPLY", g.noise(position, 4.0, 5.0, 17.0), 1.5)),
        g.math("MULTIPLY", g.noise(position, 25.0, 3.0, 29.0), 2.5),
    )
    bump = g.node("ShaderNodeBump")
    bump.inputs["Strength"].default_value = min(0.15 + wave_height * 0.4, 0.8)
    bump.inputs["Distance"].default_value = 0.1
    g.links.new(ripples, bump.inputs["Height"])
    g.links.new(bump.outputs["Normal"], surface.inputs["Normal"])

    amount = shore["foam"]
    width = shore["foam_width"]
    inside = g.math("MULTIPLY", g.remap(distance, 0.0, 0.05), g.remap(distance, 0.0, width, 1.0, 0.0))
    breakup = g.remap(g.noise(position, max(width * 0.5, 0.2), 5.0, 41.0), 0.55 - amount * 0.25, 0.75 - amount * 0.25)
    foam = g.math("MULTIPLY", inside, breakup)
    if shore["breaking"]:
        crest = g.remap(g.attribute("foam", "Color"), 0.2, 0.9)
        near = g.remap(distance, 0.0, width * 6, 1.0, 0.2)
        foam = g.math("MAXIMUM", foam, g.math("MULTIPLY", crest, near))
    foam = g.math("MULTIPLY", foam, amount, clamp=True) if amount < 1.0 else foam

    froth = g.node("ShaderNodeBsdfPrincipled")
    froth.inputs["Base Color"].default_value = (0.92, 0.94, 0.95, 1.0)
    froth.inputs["Roughness"].default_value = 0.8
    blend = g.node("ShaderNodeMixShader")
    g.links.new(foam, blend.inputs["Fac"])
    g.links.new(surface.outputs[0], blend.inputs[1])
    g.links.new(froth.outputs[0], blend.inputs[2])
    output = g.node("ShaderNodeOutputMaterial")
    g.links.new(blend.outputs[0], output.inputs["Surface"])
    material.diffuse_color = (*water["shallow_color"][:3], 1.0)
    return material


def coverage(camera, sea_level, centre, half, scene):
    """Whether water fills the camera frame below the horizon, from a grid of rays."""
    matrix = camera.matrix_world
    frame = [Vector(corner) for corner in camera.data.view_frame(scene=scene)]
    left, right, top, bottom = frame[2].x, frame[0].x, frame[0].y, frame[2].y
    depth = frame[0].z
    origin = matrix.translation
    total, uncovered = 0, 0
    for row in np.linspace(0.0, 1.0, 9):
        for column in np.linspace(0.0, 1.0, 9):
            direction = matrix.to_3x3() @ Vector((left + (right - left) * column, bottom + (top - bottom) * row, depth))
            if direction.z >= -1e-6:
                continue
            total += 1
            reach = (sea_level - origin.z) / direction.z
            x, y = origin.x + direction.x * reach, origin.y + direction.y * reach
            if abs(x - centre[0]) > half or abs(y - centre[1]) > half:
                uncovered += 1
    height = origin.z - sea_level
    return {
        "camera": camera.name,
        "rays_below_horizon": total,
        "uncovered": uncovered,
        "covered": uncovered == 0,
        "edge_dip_degrees": round(math.degrees(math.atan2(height, half)), 3) if height > 0 else None,
    }


def lookup(name, kind, label):
    """The named object of one type, or None when no name is given."""
    if not name:
        return None
    found = bpy.data.objects.get(name)
    if found is None or found.type != kind:
        raise ValueError(f"{label} '{name}' is not a {kind.lower()} object")
    return found


def read_settings(params):
    """Check every argument and measure the terrain. Nothing in the scene changes."""
    name = params.get("name") or "Ocean"
    mode = read_on_exists(params)
    if mode == "error" and (name in bpy.data.objects or name in bpy.data.materials):
        raise ValueError(
            f"An object or material named '{name}' already exists; choose another name, delete it or pass "
            "on_exists replace"
        )
    taken = [("object", bpy.data.objects[name])] if name in bpy.data.objects else []
    taken += [("material", bpy.data.materials[f"{name}_Water"])] if f"{name}_Water" in bpy.data.materials else []
    earlier = earlier_output("ocean-surface", taken)
    terrain_object = lookup(params.get("terrain"), "MESH", "terrain")
    camera = lookup(params.get("camera"), "CAMERA", "camera")
    record = terrain_object.get("mcp_terrain") if terrain_object is not None else None
    sea = params.get("sea_level")
    if sea is None:
        sea = (
            record["sea_level"] + terrain_object.matrix_world.translation.z if record and "sea_level" in record else 0.0
        )
    sea = number(sea, "sea_level", -1e6, 1e6)

    terrain = Terrain(terrain_object, bpy.context.evaluated_depsgraph_get()) if terrain_object is not None else None
    default_extent = 400.0
    centre = (0.0, 0.0)
    if terrain is not None:
        span = terrain.high[:2] - terrain.low[:2]
        default_extent = float(max(span)) * 1.6
        centre = tuple(float(value) for value in (terrain.high[:2] + terrain.low[:2]) / 2)

    waves = group(params.get("waves"), WAVE_KEYS, "waves")
    raw_water = group(params.get("water"), WATER_KEYS, "water")
    raw_shore = group(params.get("shore"), SHORE_KEYS, "shore")
    return SimpleNamespace(
        name=name,
        earlier=earlier,
        terrain_name=params.get("terrain") or "",
        terrain_object=terrain_object,
        terrain=terrain,
        camera=camera,
        record=record,
        sea=sea,
        centre=centre,
        extent=number(params.get("extent", default_extent), "extent", 10, 50000),
        horizon=number(params.get("horizon", 3000.0 if camera is not None else 0.0), "horizon", 0, 200000),
        cells=int(number(params.get("resolution", 160), "resolution", 16, 400)),
        height=number(waves.get("height", 0.5), "waves.height", 0, 20),
        direction=number(waves.get("wind_direction", 0.0), "waves.wind_direction", -360, 360),
        wind=number(waves.get("wind_speed", 12.0), "waves.wind_speed", 1, 60),
        choppy=number(waves.get("choppiness", 1.0), "waves.choppiness", 0, 2),
        seed=int(number(waves.get("seed", 0), "waves.seed", 0, 1_000_000)),
        water={
            "ior": number(raw_water.get("ior", 1.333), "water.ior", 1.0, 2.0),
            "roughness": number(raw_water.get("roughness", 0.03), "water.roughness", 0, 1),
            "shallow_color": colour(raw_water.get("shallow_color", [0.05, 0.42, 0.42]), "water.shallow_color"),
            "deep_color": colour(raw_water.get("deep_color", [0.005, 0.06, 0.14]), "water.deep_color"),
            "clarity": number(raw_water.get("clarity", 7.0), "water.clarity", 0.1, 1000),
        },
        shore={
            "foam": number(raw_shore.get("foam", 0.6), "shore.foam", 0, 1),
            "foam_width": number(raw_shore.get("foam_width", 2.5), "shore.foam_width", 0.05, 1000),
            "breaking": bool(raw_shore.get("breaking", False)),
        },
        beach_width=number(raw_shore.get("beach_width", 6.0), "shore.beach_width", 0.05, 10000),
        wet_width=number(raw_shore.get("wet_width", 3.0), "shore.wet_width", 0.05, 10000),
        animate=bool(params.get("animate", False)),
        update_terrain=bool(params.get("update_terrain", True)),
    )


def measure(settings, vx, vy):
    """Shoreline contour, depth below the surface and signed distance to the shoreline at every water vertex."""
    terrain, sea = settings.terrain, settings.sea
    contour = terrain.contour(sea) if terrain is not None else np.empty((0, 2))
    depths = np.full(len(vx), settings.water["clarity"] * 4)
    distance = np.full(len(vx), 1e4)
    if terrain is not None:
        for index, (x, y) in enumerate(zip(vx, vy, strict=True)):
            ground = terrain.height(float(x), float(y))
            if ground is not None:
                depths[index] = min(sea - ground, 1e3)
        if len(contour):
            distance = distances_to(contour, np.column_stack((vx, vy)))
            distance = np.where(depths >= 0, distance, -distance)
    return contour, depths, distance


def add_waves(obj, settings, inner):
    """Add the Ocean modifier and return the significant wave height it was calibrated to."""
    try:
        modifier = obj.modifiers.new("Ocean", "OCEAN")
    except (TypeError, RuntimeError) as error:
        raise ValueError("This Blender build has no Ocean modifier") from error
    modifier.geometry_mode = "DISPLACE"
    modifier.spatial_size = int(min(max(settings.extent, 50.0), 2000.0))
    modifier.wind_velocity = settings.wind
    modifier.wave_direction = math.radians(settings.direction)
    modifier.choppiness = settings.choppy
    modifier.random_seed = settings.seed
    modifier.wave_scale = 1.0
    modifier.use_foam = settings.shore["breaking"]
    modifier.foam_layer_name = "foam"
    modifier.use_normals = True
    if settings.height <= 0:
        modifier.wave_scale = 1e-6
        return 0.0
    # Waves scale linearly with wave_scale: measure once, then set the requested significant wave height.
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    sample = evaluated.to_mesh()
    try:
        coordinates = np.empty(len(sample.vertices) * 3, dtype=np.float32)
        sample.vertices.foreach_get("co", coordinates)
    finally:
        evaluated.to_mesh_clear()
    unit = float(coordinates.reshape(-1, 3)[inner, 2].std()) * 4
    if unit < 1e-9:
        raise ValueError("The ocean came out flat; raise wind_speed or extent")
    modifier.wave_scale = settings.height / unit
    return settings.height


def animate_waves(obj):
    scene = bpy.context.scene
    driver = obj.modifiers["Ocean"].driver_add("time").driver
    driver.type = "SCRIPTED"
    driver.expression = f"frame / {scene.render.fps / scene.render.fps_base:.4f}"


def ocean(params):
    bpy.context.view_layer.update()
    settings = read_settings(params)
    sea, extent, centre = settings.sea, settings.extent, settings.centre

    xs, _ = graded_axis(extent, settings.cells, settings.horizon)
    ys, _ = graded_axis(extent, settings.cells, settings.horizon)
    xs, ys = xs + centre[0], ys + centre[1]
    replaced = remove_earlier(settings.earlier)
    mesh, vx, vy = build_mesh(settings.name, xs, ys)
    obj = bpy.data.objects.new(settings.name, mesh)
    material = None
    terrain_updated = False
    try:
        bpy.context.scene.collection.objects.link(obj)
        obj.location = (0.0, 0.0, sea)
        contour, depths, distance = measure(settings, vx, vy)
        for attribute, values in (("depth", depths), ("shore_distance", distance)):
            made = mesh.attributes.new(attribute, "FLOAT", "POINT")
            made.data.foreach_set("value", np.asarray(values, dtype=np.float32))
        mesh.update()

        inner = (np.abs(vx - centre[0]) <= extent / 2) & (np.abs(vy - centre[1]) <= extent / 2)
        achieved = add_waves(obj, settings, inner)
        if settings.animate:
            animate_waves(obj)
        material = water_material(f"{settings.name}_Water", settings.water, settings.shore, settings.height)
        mesh.materials.append(material)

        if settings.terrain is not None and settings.update_terrain:
            terrain_updated = write_terrain_masks(
                settings.terrain_object,
                settings.terrain,
                contour,
                sea,
                settings.record,
                settings.beach_width,
                settings.wet_width,
            )
        report = (
            coverage(settings.camera, sea, centre, max(settings.horizon, extent / 2), bpy.context.scene)
            if settings.camera
            else None
        )
    except Exception:
        bpy.data.objects.remove(obj)
        bpy.data.meshes.remove(mesh)
        if material is not None:
            bpy.data.materials.remove(material)
        raise
    obj["mcp_ocean"] = {
        "sea_level": sea,
        "extent": extent,
        "horizon": settings.horizon,
        "terrain": settings.terrain_name,
    }
    mark_owned(obj, "ocean-surface", params)
    mark_owned(material, "ocean-surface", params)
    seen = depths[inner]
    return {
        "name": obj.name,
        "material": material.name,
        "sea_level": sea,
        "vertices": len(mesh.vertices),
        "grid": [len(xs), len(ys)],
        "wave_height": round(achieved, 3),
        "depth_range": [round(float(seen.min()), 3), round(float(seen.max()), 3)],
        "shoreline": {"points": int(len(contour)), "terrain": settings.terrain_name or None},
        "camera": report,
        "terrain_updated": terrain_updated,
        **replaced_report(replaced),
        "attributes": ["depth", "shore_distance"],
        "engine_notes": [
            "Cycles refracts the sea bed; in EEVEE enable screen-space refraction",
            "No caustics, spray or geometric wave breaking: foam and absorption are shading approximations",
        ],
    }


def write_terrain_masks(terrain_object, terrain, contour, sea, record, beach_width, wet_width):
    """Shore distance, beach and wetness masks on the terrain's own vertices, measured to this waterline."""
    mesh = terrain_object.data
    if not len(contour):
        return False
    inland = terrain.points[:, 2] >= sea
    distance = distances_to(contour, terrain.points[:, :2])
    signed = np.where(inland, distance, -distance)
    ramp = np.clip(1.0 - signed / beach_width, 0.0, 1.0)
    beach = ramp * ramp * (3.0 - 2.0 * ramp)
    soak = np.clip(1.0 - signed / wet_width, 0.0, 1.0)
    wetness = soak * soak * (3.0 - 2.0 * soak)
    for attribute, values in (("shore_distance", signed), ("beach", beach), ("wetness", wetness)):
        made = mesh.attributes.get(attribute)
        if made is None or made.domain != "POINT" or made.data_type != "FLOAT":
            if made is not None:
                mesh.attributes.remove(made)
            made = mesh.attributes.new(attribute, "FLOAT", "POINT")
        made.data.foreach_set("value", values.astype(np.float32))
    mesh.update()
    if record is not None:
        updated = record.to_dict()
        updated["sea_level"] = sea - terrain_object.matrix_world.translation.z
        terrain_object["mcp_terrain"] = updated
    return True


try:
    __result__ = ocean(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
