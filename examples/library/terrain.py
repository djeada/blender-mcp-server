"""Generate editable, seeded terrain: islands, coasts, hills and mountains as one mesh with masks for materials and scattering.

Args:
    name (str): Object name; it must not exist yet unless on_exists is replace. Default: Terrain
    on_exists (str): error, or replace: remove this recipe's earlier output under the same name and build again. An
        object it did not make, or that was edited since (its shape or modifiers), is never replaced. Default: error
    location (list[float]): Object origin; the grid is centred on it. Default: [0, 0, 0]
    size (list[float]): [x, y] extent in metres, 2 to 20000 each. Default: [200, 200]
    resolution (int): Grid cells along the longer side, 8 to 512; the other side matches the cell size. Default: 128
    preset (str): island (falls to the sea on every side, with an irregular outline), coast (falls to the sea along
        shore_edge), hills, mountains or plain. Presets choose feature size, ridges, erosion and the elevation range.
        Default: island
    elevation_range (list[float]): [lowest, highest] height in object space. The lowest and highest vertex reach
        these values, except that erosion can lower peaks a little. Default: preset fraction of the shorter side
    sea_level (float): Height of the water in object space, inside elevation_range. Default: 0 for island and coast,
        none for the other presets
    land_fraction (float): Share of the surface above the sea, 0.02 to 0.98. Needs sea_level. Default: 0.4 island,
        0.6 coast; otherwise the noise decides
    feature_size (float): Size in metres of the largest landform. Default: half the shorter side
    octaves (int): Layers of finer detail, 1 to 8. Default: preset
    ridged (float): 0 gives rounded hills, 1 sharp ridges. Default: preset
    shore (str): beach (gentle slope through the waterline), cliff (steep) or none. Default: beach
    shore_edge (str): none, -x, +x, -y or +y: the side where the land runs into the sea. Default: none, and -y for coast
    erosion (dict): iterations (0 to 60) and talus_degrees (10 to 60). Default: preset
    heightmap (str): Name of an image already in the file, loaded through an approved path; its red channel is used as
        the base shape (use Non-Color data).
    detail (float): With heightmap, how much seeded noise to add on top, 0 to 1. Default: 0.15
    seed (int): The same arguments and seed give the same terrain. Default: 0

Result:
    name, vertices, faces, size, cell_size, elevation_range (achieved), sea_level, land_fraction (achieved),
    bounds (world), attributes, height_hash (for comparing runs), seconds and notes.

The mesh has per-vertex float attributes for materials and placement:
    elevation: height in object space, in metres.
    slope: angle from the horizontal, in degrees.
    shore_distance: horizontal distance to the sea-level contour, positive on land and negative under water. It is
        measured to points on the contour, so it is accurate to about one cell. Without a shoreline it is the size.
The object's custom property mcp_terrain records size, cell size, sea level, preset and seed for later recipes.

Erosion is a thermal approximation: material slides down slopes steeper than talus_degrees. It does not simulate
water flow, rivers or sediment. Terrain is built from a regular grid, so it has no overhangs or caves. The attributes
describe the terrain as generated; edit them again with the same recipe rather than by hand.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import array
import hashlib
import json
import math
import random
import time
from types import SimpleNamespace

import bpy
import numpy as np
from mathutils.kdtree import KDTree

MAX_CELLS = 512
PRESETS = {
    # elevation: fractions of the shorter side; land: share of the surface above water.
    "island": {
        "elevation": (-0.08, 0.10),
        "land": 0.4,
        "octaves": 6,
        "ridged": 0.1,
        "erosion": 20,
        "talus": 32,
        "edge": "none",
        "island": True,
    },
    "coast": {
        "elevation": (-0.05, 0.10),
        "land": 0.6,
        "octaves": 6,
        "ridged": 0.15,
        "erosion": 20,
        "talus": 32,
        "edge": "-y",
        "island": False,
    },
    "hills": {
        "elevation": (0.0, 0.08),
        "land": None,
        "octaves": 5,
        "ridged": 0.05,
        "erosion": 12,
        "talus": 30,
        "edge": "none",
        "island": False,
    },
    "mountains": {
        "elevation": (0.0, 0.22),
        "land": None,
        "octaves": 7,
        "ridged": 0.7,
        "erosion": 25,
        "talus": 38,
        "edge": "none",
        "island": False,
    },
    "plain": {
        "elevation": (0.0, 0.02),
        "land": None,
        "octaves": 4,
        "ridged": 0.0,
        "erosion": 4,
        "talus": 25,
        "edge": "none",
        "island": False,
    },
}
SHORE_EXPONENTS = {"beach": (1.8, 1.7), "cliff": (0.5, 0.7), "none": (1.0, 1.0)}  # (above sea, below sea)
EDGES = ("none", "-x", "+x", "-y", "+y")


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


def pair(value, label, low, high):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{label} must be two numbers")
    return [number(item, label, low, high) for item in value]


def smoothstep(edge0, edge1, value):
    t = np.clip((value - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def normalized(values):
    low, high = float(values.min()), float(values.max())
    if high - low < 1e-12:
        raise ValueError("The terrain came out flat; use a smaller feature_size or a heightmap with some contrast")
    return (values - low) / (high - low)


class Noise:
    """Seeded 2D gradient noise on arrays, independent of Blender's noise so every version agrees."""

    def __init__(self, seed):
        rng = random.Random(f"terrain-{seed}")
        order = list(range(256))
        rng.shuffle(order)
        self.perm = np.array(order * 2, dtype=np.int64)
        angles = np.array([rng.uniform(0.0, math.tau) for _ in range(256)])
        self.gx, self.gy = np.cos(angles), np.sin(angles)
        self.offsets = [(rng.uniform(0, 256), rng.uniform(0, 256)) for _ in range(16)]

    def at(self, x, y):
        xi, yi = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
        xf, yf = x - xi, y - yi
        u = xf * xf * xf * (xf * (xf * 6 - 15) + 10)
        v = yf * yf * yf * (yf * (yf * 6 - 15) + 10)
        xi, yi = xi & 255, yi & 255

        def corner(ix, iy, dx, dy):
            index = self.perm[self.perm[ix] + iy]
            return self.gx[index] * dx + self.gy[index] * dy

        x1, y1 = (xi + 1) & 255, (yi + 1) & 255
        bottom = corner(xi, yi, xf, yf) * (1 - u) + corner(x1, yi, xf - 1, yf) * u
        top = corner(xi, y1, xf, yf - 1) * (1 - u) + corner(x1, y1, xf - 1, yf - 1) * u
        return (bottom * (1 - v) + top * v) * 1.414

    def fractal(self, x, y, octaves, ridged, persistence=0.5):
        """Rounded fractal noise blended with ridged multifractal noise, both from the same octaves."""
        smooth = np.zeros_like(x)
        ridge = np.zeros_like(x)
        weight = np.ones_like(x)
        amplitude, frequency, total = 1.0, 1.0, 0.0
        for octave in range(octaves):
            ox, oy = self.offsets[octave]
            value = self.at(x * frequency + ox, y * frequency + oy)
            smooth += amplitude * value
            sharp = (1.0 - np.abs(value)) ** 2
            ridge += amplitude * sharp * weight
            weight = np.clip(sharp * 1.6, 0.0, 1.0)
            total += amplitude
            amplitude *= persistence
            frequency *= 2.03
        return (1 - ridged) * (smooth / total) + ridged * (ridge / total * 2.0 - 1.0)


def sample_image(image, u, v):
    """Bilinear red-channel samples of an image at u and v in 0 to 1."""
    width, height = image.size
    if not width or not height or width * height > 4096 * 4096:
        raise ValueError(f"heightmap '{image.name}' must have between 1 and 16 million pixels")
    pixels = np.empty(width * height * image.channels, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    red = pixels.reshape(height, width, image.channels)[:, :, 0].astype(np.float64)
    x = np.clip(u, 0, 1) * (width - 1)
    y = np.clip(v, 0, 1) * (height - 1)
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    x1, y1 = np.minimum(x0 + 1, width - 1), np.minimum(y0 + 1, height - 1)
    fx, fy = x - x0, y - y0
    top = red[y0, x0] * (1 - fx) + red[y0, x1] * fx
    bottom = red[y1, x0] * (1 - fx) + red[y1, x1] * fx
    return top * (1 - fy) + bottom * fy


def thermal_erosion(heights, spacing, iterations, talus_degrees):
    """Move material down slopes steeper than the talus angle. Mass is kept; range can only shrink."""
    step_x, step_y = spacing
    slope = math.tan(math.radians(talus_degrees))
    pairs = (
        (np.s_[:, :-1], np.s_[:, 1:], step_x),
        (np.s_[:-1, :], np.s_[1:, :], step_y),
        (np.s_[:-1, :-1], np.s_[1:, 1:], math.hypot(step_x, step_y)),
        (np.s_[:-1, 1:], np.s_[1:, :-1], math.hypot(step_x, step_y)),
    )
    for _ in range(iterations):
        change = np.zeros_like(heights)
        for first, second, distance in pairs:
            drop = heights[second] - heights[first]
            flow = 0.1 * np.sign(drop) * np.maximum(np.abs(drop) - slope * distance, 0.0)
            change[first] += flow
            change[second] -= flow
        heights = heights + change
    return heights


def build_heights(params, size, counts, preset, elevation, sea_level, land_fraction, seed, feature):
    """The height field as a (rows, columns) array in metres, plus the achieved settings."""
    columns, rows = counts[0] + 1, counts[1] + 1
    xs = np.linspace(-size[0] / 2, size[0] / 2, columns)
    ys = np.linspace(-size[1] / 2, size[1] / 2, rows)
    x, y = np.meshgrid(xs, ys)
    shorter = min(size)
    octaves = int(number(params.get("octaves", preset["octaves"]), "octaves", 1, 8))
    ridged = number(params.get("ridged", preset["ridged"]), "ridged", 0, 1)
    noise = Noise(seed)

    heightmap = params.get("heightmap")
    if heightmap:
        image = bpy.data.images.get(heightmap)
        if image is None:
            raise ValueError(f"No image named '{heightmap}'; load it first through an approved path")
        base = normalized(sample_image(image, x / size[0] + 0.5, 1 - (y / size[1] + 0.5)))
        extra = number(params.get("detail", 0.15), "detail", 0, 1)
        if extra:
            fine = noise.fractal(x / (feature / 4), y / (feature / 4), max(octaves - 2, 1), ridged)
            base = normalized(base + extra * 0.5 * normalized(fine))
        shape = base
    else:
        warp = 0.18 * noise.fractal(x / feature + 31.7, y / feature + 17.3, 2, 0.0)
        shape = normalized(noise.fractal(x / feature + warp, y / feature + warp * 0.7, octaves, ridged))

    # Land drops away toward the sea at the edges, with an irregular outline rather than a circle.
    outline = noise.fractal(x / (shorter / 2) + 71.1, y / (shorter / 2) + 5.9, 3, 0.0)
    if preset["island"]:
        radius = np.hypot(x / (size[0] / 2), y / (size[1] / 2)) * (1.0 + 0.28 * outline)
        shape = shape * (0.12 + 0.88 * smoothstep(0.98, 0.3, radius))
    edge = params.get("shore_edge", preset["edge"])
    if edge != "none":
        axis, sign = (x, size[0]) if edge[1] == "x" else (y, size[1])
        inland = (axis * (-1 if edge[0] == "+" else 1) / sign) + 0.5  # 0 at the sea edge, 1 on the far side
        shape = shape * (0.12 + 0.88 * smoothstep(0.0, 0.6, inland + 0.12 * outline))
    shape = normalized(shape)

    low, high = elevation
    sea = None if sea_level is None else (sea_level - low) / (high - low)
    if land_fraction is not None:
        cut = float(np.quantile(shape, 1.0 - land_fraction))
        if not 1e-6 < cut < 1 - 1e-6:
            raise ValueError("land_fraction cannot be reached with this terrain; change the seed or feature_size")
        shape = np.where(
            shape < cut, shape / cut * sea, sea + (shape - cut) / (1 - cut) * (1 - sea)
        )  # the sea contour now encloses the requested share
    if sea is not None and 0 < sea < 1:
        above, below = SHORE_EXPONENTS[params.get("shore", "beach")]
        up = np.clip((shape - sea) / (1 - sea), 0, 1) ** above
        down = np.clip((sea - shape) / sea, 0, 1) ** below
        shape = np.where(shape >= sea, sea + up * (1 - sea), sea - down * sea)
    heights = low + shape * (high - low)

    erosion = params.get("erosion") or {}
    unknown = set(erosion) - {"iterations", "talus_degrees"}
    if unknown:
        raise ValueError(f"erosion has no setting {sorted(unknown)}; use iterations and talus_degrees")
    iterations = int(number(erosion.get("iterations", preset["erosion"]), "erosion.iterations", 0, 60))
    talus = number(erosion.get("talus_degrees", preset["talus"]), "erosion.talus_degrees", 10, 60)
    spacing = (size[0] / counts[0], size[1] / counts[1])
    if iterations:
        heights = thermal_erosion(heights, spacing, iterations, talus)
    return heights, (xs, ys), spacing


def shore_distances(heights, grid, sea_level, size):
    """Signed horizontal distance of every vertex to the sea-level contour (positive on land)."""
    xs, ys = grid
    relative = heights - sea_level
    points = []
    land = relative >= 0
    for first, second, axis in (
        (np.s_[:, :-1], np.s_[:, 1:], 0),
        (np.s_[:-1, :], np.s_[1:, :], 1),
    ):
        crossing = np.nonzero(land[first] != land[second])
        if not len(crossing[0]):
            continue
        a, b = relative[first][crossing], relative[second][crossing]
        fraction = a / (a - b)
        row, column = crossing
        if axis == 0:
            points.extend(zip(xs[column] + fraction * (xs[column + 1] - xs[column]), ys[row], strict=True))
        else:
            points.extend(zip(xs[column], ys[row] + fraction * (ys[row + 1] - ys[row]), strict=True))
    if not points:
        return np.where(land, 1.0, -1.0) * math.hypot(*size), 0
    tree = KDTree(len(points))
    for index, (px, py) in enumerate(points):
        tree.insert((px, py, 0.0), index)
    tree.balance()
    x, y = np.meshgrid(xs, ys)
    flat = np.column_stack((x.ravel(), y.ravel()))
    distance = np.array([tree.find((px, py, 0.0))[2] for px, py in flat]).reshape(heights.shape)
    return np.where(land, distance, -distance), len(points)


def build_mesh(name, heights, grid, size):
    xs, ys = grid
    rows, columns = heights.shape
    x, y = np.meshgrid(xs, ys)
    vertices = np.column_stack((x.ravel(), y.ravel(), heights.ravel()))
    index = np.arange(rows * columns).reshape(rows, columns)
    quads = np.column_stack(
        (index[:-1, :-1].ravel(), index[:-1, 1:].ravel(), index[1:, 1:].ravel(), index[1:, :-1].ravel())
    )
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices.tolist(), [], quads.tolist())
    mesh.polygons.foreach_set("use_smooth", np.ones(len(mesh.polygons), dtype=bool))
    uv = mesh.uv_layers.new(name="UVMap")
    loops = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", loops)
    coordinates = np.column_stack((x.ravel() / size[0] + 0.5, y.ravel() / size[1] + 0.5))[loops]
    uv.data.foreach_set("uv", coordinates.astype(np.float32).ravel())
    return mesh


def read_settings(params):
    """Check every argument. Nothing in the scene changes."""
    name = params.get("name") or "Terrain"
    mode = read_on_exists(params)
    taken = [("object", bpy.data.objects[name])] if name in bpy.data.objects else []
    if taken and mode == "error":
        raise ValueError(
            f"An object named '{name}' already exists; choose another name, delete it or pass on_exists replace"
        )
    earlier = earlier_output("terrain", taken)
    location = params.get("location", [0, 0, 0])
    if not isinstance(location, (list, tuple)) or len(location) != 3:
        raise ValueError("location must be three numbers")
    location = [number(item, "location", -1e6, 1e6) for item in location]
    size = pair(params.get("size", [200, 200]), "size", 2, 20000)
    resolution = int(number(params.get("resolution", 128), "resolution", 8, MAX_CELLS))
    preset_name = params.get("preset", "island")
    if preset_name not in PRESETS:
        raise ValueError(f"preset must be one of {', '.join(PRESETS)}")
    preset = PRESETS[preset_name]
    if params.get("shore", "beach") not in SHORE_EXPONENTS:
        raise ValueError("shore must be beach, cliff or none")
    if params.get("shore_edge", preset["edge"]) not in EDGES:
        raise ValueError(f"shore_edge must be one of {', '.join(EDGES)}")
    seed = int(number(params.get("seed", 0), "seed", -1_000_000, 1_000_000))

    shorter, longer = min(size), max(size)
    if "elevation_range" in params:
        elevation = pair(params["elevation_range"], "elevation_range", -1e5, 1e5)
    else:
        elevation = [fraction * shorter for fraction in preset["elevation"]]
    if elevation[1] <= elevation[0]:
        raise ValueError("elevation_range must run from lowest to highest")
    land_fraction = params.get("land_fraction", preset["land"] if "sea_level" not in params else None)
    sea_level = params.get("sea_level")
    if sea_level is None and (preset_name in ("island", "coast") or land_fraction is not None):
        sea_level = 0.0
    if sea_level is not None:
        sea_level = number(sea_level, "sea_level", -1e5, 1e5)
    if land_fraction is not None:
        land_fraction = number(land_fraction, "land_fraction", 0.02, 0.98)
        if sea_level is None or not elevation[0] < sea_level < elevation[1]:
            raise ValueError("land_fraction needs a sea_level inside elevation_range")

    cell = longer / resolution
    return SimpleNamespace(
        name=name,
        earlier=earlier,
        location=location,
        size=size,
        preset_name=preset_name,
        preset=preset,
        seed=seed,
        elevation=elevation,
        land_fraction=land_fraction,
        sea_level=sea_level,
        longer=longer,
        cell=cell,
        counts=(max(round(size[0] / cell), 1), max(round(size[1] / cell), 1)),
        feature=number(params.get("feature_size", shorter / 2), "feature_size", shorter / 200, longer * 10),
    )


def terrain(params):
    started = time.perf_counter()
    settings = read_settings(params)
    name, location, size, seed = settings.name, settings.location, settings.size, settings.seed
    sea_level, longer, cell, feature = settings.sea_level, settings.longer, settings.cell, settings.feature
    heights, grid, spacing = build_heights(
        params,
        size,
        settings.counts,
        settings.preset,
        settings.elevation,
        sea_level,
        settings.land_fraction,
        seed,
        feature,
    )
    if not np.isfinite(heights).all():
        raise ValueError("The terrain contains non-finite heights")

    notes = []
    if sea_level is None:
        distance, contour = np.full(heights.shape, longer), 0
        notes.append("No sea_level: shore_distance is constant and there is no shoreline")
    else:
        distance, contour = shore_distances(heights, grid, sea_level, size)
        if not contour:
            notes.append("The sea level does not cross the terrain, so there is no shoreline")
    land = float((heights >= sea_level).mean()) if sea_level is not None else 1.0
    gradient_y, gradient_x = np.gradient(heights, spacing[1], spacing[0])
    slope = np.degrees(np.arctan(np.hypot(gradient_x, gradient_y)))
    if cell > feature / 6:
        notes.append("The cell size is coarse for this feature size; raise resolution for finer detail")

    replaced = remove_earlier(settings.earlier)
    mesh = build_mesh(name, heights, grid, size)
    obj = bpy.data.objects.new(name, mesh)
    try:
        bpy.context.scene.collection.objects.link(obj)
        obj.location = location
        for attribute, values in (("elevation", heights), ("slope", slope), ("shore_distance", distance)):
            made = mesh.attributes.new(attribute, "FLOAT", "POINT")
            made.data.foreach_set("value", values.ravel().astype(np.float32))
        mesh.update()
        if mesh.validate():
            raise ValueError("The generated mesh was invalid")
        record = {
            "version": 1,
            "preset": settings.preset_name,
            "seed": seed,
            "size": size,
            "cell_size": [spacing[0], spacing[1]],
            "elevation_range": [float(heights.min()), float(heights.max())],
            "attributes": ["elevation", "slope", "shore_distance"],
        }
        if sea_level is not None:
            record["sea_level"] = sea_level
        obj["mcp_terrain"] = record
        mark_owned(obj, "terrain", params)
    except Exception:
        bpy.data.objects.remove(obj)
        bpy.data.meshes.remove(mesh)
        raise
    digest = hashlib.sha1(np.round(heights, 3).astype("<f4").tobytes()).hexdigest()[:12]
    return {
        "name": obj.name,
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "size": size,
        "cell_size": [round(spacing[0], 4), round(spacing[1], 4)],
        "elevation_range": [round(float(heights.min()), 4), round(float(heights.max()), 4)],
        "sea_level": sea_level,
        "land_fraction": round(land, 4),
        "bounds": {
            "min": [location[0] - size[0] / 2, location[1] - size[1] / 2, location[2] + float(heights.min())],
            "max": [location[0] + size[0] / 2, location[1] + size[1] / 2, location[2] + float(heights.max())],
        },
        "attributes": ["elevation", "slope", "shore_distance"],
        "height_hash": digest,
        "seconds": round(time.perf_counter() - started, 2),
        "notes": notes,
        **replaced_report(replaced),
    }


try:
    __result__ = terrain(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
