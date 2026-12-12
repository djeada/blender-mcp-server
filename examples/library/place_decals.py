"""Place weathering decals on roads, sidewalks, curbs and other surfaces: cracks, patches, stains, puddles, damp
patches, manholes, drains and curb wear.

Each decal is a flat quad with UVs that follows the surface where it lands. A ray finds the surface, the decal is turned
to its normal, and four more rays check that the whole footprint lies on one flat piece of surface, so decals never hang
over an edge. Overlapping decals are given different heights above the surface (a few tenths of a millimetre apart), so
they never fight for the same depth (0.4 mm per layer). Materials use a procedural alpha mask in UV space and are shared by kind.

Wetness is not darkening. A puddle is dark and mirror-smooth (roughness 0.02, so it reflects the sky and the lamps), a
damp patch is darker and half-smooth, and a stain is only darker: it keeps the surface's roughness. Check the
roughness values in the result.

Args:
    target (str | list[str]): A street collection (made by street-block), any collection or object names. Required.
    name (str): Collection name and object prefix; neither may exist. Default: Decals
    preset (str): daytime (cracks, patches, stains, curb wear) or wet-night (puddles, damp patches). Default: daytime
    kinds (dict): Count per kind, replacing the preset: crack, patch, stain, puddle, wet-patch, manhole, drain,
        curb-wear and custom. A street is needed for drain and curb-wear.
    scale (float): Multiplier of every decal's size, 0.25 to 4. Default: 1
    offset (float): Height of the lowest decal above the surface in metres, 0.0005 to 0.05. Default: 0.006
    min_up (float): Smallest upward tilt of the normal for ground decals, 0 to 1; 0.7 allows slopes up to 45 degrees.
        Default: 0.85
    image (str): For custom decals, the name of a loaded image used as colour and alpha.
    roughness_image (str): For custom decals, an image used as roughness (non-colour data).
    normal_image (str): For custom decals, an image used as a tangent-space normal map (non-colour data).
    size (list[float]): Width and height of a custom decal in metres. Default: [1, 1]
    tone (str): dark, light or auto. Cracks, patches and stains are darker than the surface or lighter than it; auto
        picks light ones (dust-filled cracks, pale patches) on dark surfaces such as asphalt and dark ones on pale
        paving, from the surface's viewport colour. Default: auto
    seed (int): Fixes where and how the decals land. Default: 0
    max_decals (int): Refuse a request for more than this many, 1 to 600. Default: 120

Result:
    collection, objects, counts (per kind: requested, placed), rejected (per reason), layers, offset_range, triangles,
    materials (per kind: roughness, tone and whether it is wet), placement_hash, stopped and notes.

Images are referenced by name and must already be loaded in the file; paths are never read. Invalid input returns
{"recipe_error": reason} and changes nothing.
"""

import contextlib
import hashlib
import math
import random

import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

PRESETS = {
    "daytime": {"patch": 4, "crack": 14, "stain": 5, "manhole": 2, "drain": 4, "curb-wear": 12},
    "wet-night": {"wet-patch": 6, "puddle": 10, "stain": 4, "crack": 8, "manhole": 2, "drain": 4, "curb-wear": 6},
}
ORDER = ("patch", "wet-patch", "crack", "stain", "puddle", "custom", "drain", "manhole", "curb-wear")
NEEDS_STREET = ("drain", "curb-wear")
MAX_TRIES = 40
LAYER_STEP = 0.0004  # extra height per overlapping layer, in metres
LAYERS = 14
# Size range (long side), aspect (short side over long), regions that accept it, and the surface roughness it leaves.
KINDS = {
    "crack": {"size": (0.9, 2.8), "aspect": (0.3, 0.5), "regions": ("road", "sidewalk"), "roughness": 0.8},
    "patch": {"size": (1.2, 3.0), "aspect": (0.55, 1.0), "regions": ("road",), "roughness": 0.7},
    "stain": {"size": (0.5, 1.6), "aspect": (0.6, 1.0), "regions": ("road", "sidewalk"), "roughness": 0.55},
    "puddle": {"size": (0.9, 3.2), "aspect": (0.5, 1.0), "regions": ("road", "sidewalk"), "roughness": 0.02},
    "wet-patch": {"size": (1.0, 3.0), "aspect": (0.5, 1.0), "regions": ("road", "sidewalk"), "roughness": 0.22},
    "manhole": {"size": (0.85, 0.95), "aspect": (1.0, 1.0), "regions": ("road",), "roughness": 0.5},
    "drain": {"size": (0.5, 0.65), "aspect": (0.6, 0.75), "regions": ("road",), "roughness": 0.45},
    "curb-wear": {"size": (0.5, 1.8), "aspect": (0.0, 0.0), "regions": ("sidewalk",), "roughness": 0.8},
    "custom": {"size": (1.0, 1.0), "aspect": (1.0, 1.0), "regions": ("road", "sidewalk"), "roughness": 0.6},
}
WET = ("puddle", "wet-patch")
# Kinds that come in a dark and a light tone, with the base colour of each.
TONES = {
    "crack": {"dark": (0.003, 0.003, 0.004), "light": (0.07, 0.07, 0.065)},
    "patch": {"dark": (0.007, 0.007, 0.008), "light": (0.045, 0.045, 0.047)},
    "stain": {"dark": (0.004, 0.004, 0.005), "light": (0.055, 0.048, 0.04)},
    "manhole": {"dark": (0.03, 0.03, 0.033), "light": (0.1, 0.1, 0.105)},
    "drain": {"dark": (0.02, 0.02, 0.022), "light": (0.09, 0.09, 0.095)},
}
DARK_SURFACE = 0.06


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


class Graph:
    """Shader nodes with the pattern maths kept small."""

    def __init__(self, material):
        self.tree = material.node_tree
        self.tree.nodes.clear()
        self.count = 0
        coordinates = self.node("ShaderNodeTexCoord")
        self.info = self.node("ShaderNodeObjectInfo")
        shift = self.node("ShaderNodeVectorMath", operation="SCALE")
        shift.inputs["Scale"].default_value = 97.0  # every decal sees a different part of the pattern
        self.tree.links.new(self.info.outputs["Random"], shift.inputs[0])
        mapping = self.node("ShaderNodeMapping")
        self.tree.links.new(coordinates.outputs["UV"], mapping.inputs["Vector"])
        self.tree.links.new(shift.outputs[0], mapping.inputs["Location"])
        self.uv = coordinates.outputs["UV"]
        self.varied = mapping.outputs["Vector"]

    def node(self, kind, **settings):
        made = self.tree.nodes.new(kind)
        made.location = (-1300 + (self.count % 9) * 190, -(self.count // 9) * 250)
        self.count += 1
        for key, value in settings.items():
            setattr(made, key, value)
        return made

    def link(self, source, target):
        self.tree.links.new(source, target)

    def math(self, operation, a, b=None, c=None, clamp=False):
        made = self.node("ShaderNodeMath", operation=operation, use_clamp=clamp)
        for index, value in enumerate((a, b, c)):
            if value is None:
                continue
            if isinstance(value, (int, float)):
                made.inputs[index].default_value = value
            else:
                self.link(value, made.inputs[index])
        return made.outputs["Value"]

    def remap(self, value, low, high, to_low=0.0, to_high=1.0):
        made = self.node("ShaderNodeMapRange", clamp=True, interpolation_type="SMOOTHSTEP")
        for key, item in (("From Min", low), ("From Max", high), ("To Min", to_low), ("To Max", to_high)):
            made.inputs[key].default_value = item
        self.link(value, made.inputs["Value"])
        return made.outputs["Result"]

    def noise(self, scale, detail=4.0):
        made = self.node("ShaderNodeTexNoise", noise_dimensions="3D")
        made.inputs["Scale"].default_value = scale
        made.inputs["Detail"].default_value = detail
        self.link(self.varied, made.inputs["Vector"])
        return made.outputs["Fac"]

    def axis(self, name, source=None):
        split = self.node("ShaderNodeSeparateXYZ")
        self.link(source or self.varied, split.inputs["Vector"])
        return split.outputs[name]

    def blob(self, radius, softness, warp, stretch=1.0):
        """1 inside a wobbly disc around the middle of the quad, 0 outside."""
        u = self.math("SUBTRACT", self.axis("X", self.uv), 0.5)
        v = self.math("SUBTRACT", self.axis("Y", self.uv), 0.5)
        wobble = self.math("MULTIPLY", self.math("SUBTRACT", self.noise(3.5, 3.0), 0.5), warp)
        length = self.math(
            "SQRT",
            self.math("ADD", self.math("POWER", u, 2.0), self.math("POWER", self.math("MULTIPLY", v, stretch), 2.0)),
        )
        return self.remap(self.math("ADD", length, wobble), radius - softness, radius, 1.0, 0.0)

    def box(self, half, softness, warp):
        """1 inside a rectangle with a rough edge."""
        u = self.math("ABSOLUTE", self.math("SUBTRACT", self.axis("X", self.uv), 0.5))
        v = self.math("ABSOLUTE", self.math("SUBTRACT", self.axis("Y", self.uv), 0.5))
        wobble = self.math("MULTIPLY", self.math("SUBTRACT", self.noise(6.0, 3.0), 0.5), warp)
        far = self.math("ADD", self.math("MAXIMUM", u, v), wobble)
        return self.remap(far, half - softness, half, 1.0, 0.0)


def shader_input(shader, names, value):
    for name in names:
        socket = shader.inputs.get(name)
        if socket is not None:
            socket.default_value = value
            return


def new_decal_material(kind, tone="dark", images=None):
    suffix = "_light" if kind in TONES and tone == "light" else ""  # kinds without a tone are always the same
    name = f"Decal_{kind}{suffix}" if images is None else f"Decal_custom_{images['image']}"
    material = bpy.data.materials.get(name)
    if material is not None:
        return material
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    for setting, value in (("blend_method", "HASHED"), ("shadow_method", "NONE")):
        with contextlib.suppress(AttributeError, TypeError):  # Blender 4.2 and later dither alpha: no such setting
            setattr(material, setting, value)
    graph = Graph(material)
    shader = graph.node("ShaderNodeBsdfPrincipled")
    output = graph.node("ShaderNodeOutputMaterial")
    graph.link(shader.outputs["BSDF"], output.inputs["Surface"])
    color, roughness, mask, metallic, bump = (0.01, 0.01, 0.011), KINDS[kind]["roughness"], None, 0.0, None
    if kind == "crack":
        u, v = graph.axis("X", graph.uv), graph.axis("Y", graph.uv)
        # One meandering crack along the quad, thinning to a point at both ends...
        sway = graph.math("MULTIPLY", graph.math("SUBTRACT", graph.noise(2.2, 3.0), 0.5), 0.5)
        across = graph.math("ABSOLUTE", graph.math("ADD", graph.math("SUBTRACT", v, 0.5), sway))
        ends = graph.math("ABSOLUTE", graph.math("SUBTRACT", graph.math("MULTIPLY", u, 2.0), 1.0))
        reach = graph.math("ADD", graph.math("MULTIPLY", graph.remap(ends, 1.0, 0.5, 0.0, 1.0), 0.03), 0.004)
        main = graph.node("ShaderNodeMath", operation="LESS_THAN")
        graph.link(across, main.inputs[0])
        graph.link(reach, main.inputs[1])
        # ...with a few branches where cell edges run through a narrow band around it.
        cells = graph.node("ShaderNodeTexVoronoi", feature="DISTANCE_TO_EDGE", voronoi_dimensions="3D")
        cells.inputs["Scale"].default_value = 7.0
        graph.link(graph.varied, cells.inputs["Vector"])
        branches = graph.math(
            "MULTIPLY",
            graph.remap(cells.outputs["Distance"], 0.01, 0.028, 1.0, 0.0),
            graph.remap(across, 0.04, 0.22, 1.0, 0.0),
        )
        mask = graph.math("MAXIMUM", main.outputs["Value"], graph.math("MULTIPLY", branches, 0.8), clamp=True)
        color = TONES["crack"][tone]
    elif kind == "patch":
        mask = graph.box(0.44, 0.012, 0.04)
        color = TONES["patch"][tone]
    elif kind == "stain":
        mask = graph.math("MULTIPLY", graph.blob(0.46, 0.28, 0.5), 0.85)
        color = TONES["stain"][tone]
    elif kind == "puddle":
        mask = graph.blob(0.44, 0.05, 0.4)
        color = (0.012, 0.014, 0.017)
    elif kind == "wet-patch":
        mask = graph.math("MULTIPLY", graph.blob(0.46, 0.2, 0.3), 0.8)
        color = (0.006, 0.006, 0.007)
    elif kind == "manhole":
        u = graph.math("SUBTRACT", graph.axis("X", graph.uv), 0.5)
        v = graph.math("SUBTRACT", graph.axis("Y", graph.uv), 0.5)
        radius = graph.math("SQRT", graph.math("ADD", graph.math("POWER", u, 2.0), graph.math("POWER", v, 2.0)))
        rings = graph.math("SINE", graph.math("MULTIPLY", radius, 50.0))  # smooth grooves: no aliasing
        bump = graph.math("MULTIPLY_ADD", rings, 0.5, 0.5)
        mask = graph.blob(0.47, 0.012, 0.0)
        color, metallic = TONES["manhole"][tone], 0.8
    elif kind == "drain":
        slats = graph.node("ShaderNodeTexWave", wave_type="BANDS")
        slats.inputs["Scale"].default_value = 9.0
        slats.inputs["Distortion"].default_value = 0.0
        graph.link(graph.uv, slats.inputs["Vector"])
        bump = slats.outputs["Fac"]
        mask = graph.box(0.47, 0.01, 0.0)
        color, metallic = TONES["drain"][tone], 0.7
    elif kind == "curb-wear":
        chips = graph.remap(graph.noise(9.0, 5.0), 0.52, 0.62, 0.0, 1.0)
        top = graph.remap(graph.axis("Y", graph.uv), 0.2, 0.9, 0.0, 1.0)
        mask = graph.math("MULTIPLY", chips, top)
        color = (0.22, 0.21, 0.195)
    if images is not None:
        picture = graph.node("ShaderNodeTexImage")
        picture.image = bpy.data.images[images["image"]]
        graph.link(graph.uv, picture.inputs["Vector"])
        graph.link(picture.outputs["Color"], shader.inputs["Base Color"])
        graph.link(picture.outputs["Alpha"], shader.inputs["Alpha"])
        if images.get("roughness_image"):
            rough = graph.node("ShaderNodeTexImage")
            rough.image = bpy.data.images[images["roughness_image"]]
            rough.image.colorspace_settings.name = "Non-Color"
            graph.link(graph.uv, rough.inputs["Vector"])
            graph.link(rough.outputs["Color"], shader.inputs["Roughness"])
        else:
            shader.inputs["Roughness"].default_value = roughness
        if images.get("normal_image"):
            normal = graph.node("ShaderNodeTexImage")
            normal.image = bpy.data.images[images["normal_image"]]
            normal.image.colorspace_settings.name = "Non-Color"
            graph.link(graph.uv, normal.inputs["Vector"])
            lift = graph.node("ShaderNodeNormalMap")
            graph.link(normal.outputs["Color"], lift.inputs["Color"])
            graph.link(lift.outputs["Normal"], shader.inputs["Normal"])
        return material
    shader.inputs["Base Color"].default_value = (*color, 1.0)
    shader.inputs["Roughness"].default_value = roughness
    shader.inputs["Metallic"].default_value = metallic
    if kind == "puddle":
        shader_input(shader, ("IOR",), 1.33)
        shader_input(shader, ("Specular IOR Level", "Specular"), 0.8)
    if mask is not None:
        graph.link(mask, shader.inputs["Alpha"])
    if bump is not None:
        lift = graph.node("ShaderNodeBump")
        lift.inputs["Distance"].default_value = 0.01
        lift.inputs["Strength"].default_value = 0.8
        graph.link(bump, lift.inputs["Height"])
        graph.link(lift.outputs["Normal"], shader.inputs["Normal"])
    return material


def unit_quad(kind):
    name = f"Decal_{kind}_quad"
    mesh = bpy.data.meshes.get(name)
    if mesh is not None:
        return mesh
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(-0.5, -0.5, 0), (0.5, -0.5, 0), (0.5, 0.5, 0), (-0.5, 0.5, 0)], [], [(0, 1, 2, 3)])
    layer = mesh.uv_layers.new(name="UVMap")
    for loop, uv in zip(layer.data, ((0, 0), (1, 0), (1, 1), (0, 1)), strict=True):
        loop.uv = uv
    mesh.update()
    return mesh


def street_of(collection):
    record = collection.get("mcp_street") if collection is not None else None
    return dict(record) if record is not None else None


def gather(target):
    """The surface objects, and the street record when a street collection is the target."""
    names = [target] if isinstance(target, str) else list(target)
    if not names or not all(isinstance(item, str) and item for item in names):
        raise ValueError("target must be a name or a list of names")
    objects, street = [], None
    for item in names:
        collection = bpy.data.collections.get(item)
        if collection is not None:
            street = street or street_of(collection)
            found = [o for o in collection.all_objects if o.type == "MESH" and o.get("mcp_region") != "markings"]
        elif bpy.data.objects.get(item) is not None and bpy.data.objects[item].type == "MESH":
            found = [bpy.data.objects[item]]
        else:
            raise ValueError(f"No mesh object or collection named '{item}'")
        objects += [o for o in found if o not in objects]
    if not objects:
        raise ValueError("The target has no mesh surfaces")
    return objects, street


def build_trees(objects):
    bpy.context.view_layer.update()  # objects made a moment ago report a stale world matrix until this runs
    trees = []
    for obj in objects:
        mesh = obj.data
        mesh.calc_loop_triangles()
        vertices = [obj.matrix_world @ vertex.co for vertex in mesh.vertices]
        triangles = [tuple(t.vertices) for t in mesh.loop_triangles]
        if triangles:
            trees.append((obj, BVHTree.FromPolygons(vertices, triangles, all_triangles=True)))
    return trees


def cast(trees, origin, direction):
    best = None
    for obj, tree in trees:
        hit = tree.ray_cast(origin, direction)
        if hit[0] is not None and (best is None or hit[3] < best[3]):
            best = (hit[0], hit[1], obj, hit[3])
    return best


def region_of(obj):
    return obj.get("mcp_region", "any")


def surface_tone(obj, tone):
    """dark or light decals for this surface: a dark surface needs light decals to show at all."""
    if tone != "auto":
        return tone
    material = obj.active_material
    if material is None:
        return "dark"
    r, g, b = material.diffuse_color[:3]
    return "light" if 0.2126 * r + 0.7152 * g + 0.0722 * b < DARK_SURFACE else "dark"


def frame(normal, prefer, spin):
    """A rotation that turns the quad's +Z onto the normal, its +X along the preferred direction, then spins it."""
    x = prefer - normal * prefer.dot(normal)
    if x.length < 1e-4:
        x = Vector((1, 0, 0)) - normal * normal.x
    x.normalize()
    y = normal.cross(x)
    basis = Matrix(((x.x, y.x, normal.x), (x.y, y.y, normal.y), (x.z, y.z, normal.z)))
    return basis @ Matrix.Rotation(spin, 3, "Z")


def place(params):
    target = params.get("target")
    if target is None:
        raise ValueError("target is required: a street collection, a collection or object names")
    name = params.get("name") or "Decals"
    if bpy.data.collections.get(name) is not None or any(o.name.startswith(f"{name}_") for o in bpy.data.objects):
        raise ValueError(f"A collection or objects named '{name}' already exist; choose another name")
    preset = params.get("preset", "daytime")
    if preset not in PRESETS:
        raise ValueError(f"preset must be one of {', '.join(PRESETS)}")
    kinds = params.get("kinds")
    if kinds is None:
        kinds = dict(PRESETS[preset])
    if not isinstance(kinds, dict) or not kinds:
        raise ValueError('kinds must be an object of counts such as {"crack": 10}')
    for kind, count in kinds.items():
        if kind not in KINDS:
            raise ValueError(f"Unknown kind '{kind}'; use {', '.join(KINDS)}")
        if number(count, f"kinds.{kind}", 0, 600) != int(count):
            raise ValueError(f"kinds.{kind} must be a whole number")
    kinds = {kind: int(count) for kind, count in kinds.items() if count}
    limit = int(number(params.get("max_decals", 120), "max_decals", 1, 600))
    if sum(kinds.values()) > limit:
        raise ValueError(
            f"That is {sum(kinds.values())} decals; the limit is {limit}. Lower the counts or raise max_decals"
        )
    scale = number(params.get("scale", 1.0), "scale", 0.25, 4)
    base = number(params.get("offset", 0.006), "offset", 0.0005, 0.05)
    step = LAYER_STEP
    min_up = number(params.get("min_up", 0.85), "min_up", 0, 1)
    tone = params.get("tone", "auto")
    if tone not in ("auto", "dark", "light"):
        raise ValueError("tone must be auto, dark or light")
    seed = int(number(params.get("seed", 0), "seed", -1_000_000, 1_000_000))
    size = params.get("size", [1, 1])
    if not isinstance(size, (list, tuple)) or len(size) != 2:
        raise ValueError("size must be two numbers")
    custom = [number(size[0], "size", 0.05, 50), number(size[1], "size", 0.05, 50)]
    images = None
    if "custom" in kinds:
        names = {key: params.get(key) for key in ("image", "roughness_image", "normal_image")}
        if not names["image"]:
            raise ValueError("custom decals need image: the name of a loaded image")
        for key, value in names.items():
            if value and value not in bpy.data.images:
                raise ValueError(f"No loaded image named '{value}' for {key}; load it first")
        images = names

    objects, street = gather(target)
    for kind in NEEDS_STREET:
        if kind in kinds and street is None:
            raise ValueError(f"{kind} needs a street collection made by street-block as the target")
    trees = build_trees(objects)
    if not trees:
        raise ValueError("The target surfaces have no faces")
    world = [obj.matrix_world @ Vector(corner) for obj, _ in trees for corner in obj.bound_box]
    low = Vector((min(p.x for p in world), min(p.y for p in world), min(p.z for p in world)))
    high = Vector((max(p.x for p in world), max(p.y for p in world), max(p.z for p in world)))

    rng = random.Random(seed)
    down = Vector((0, 0, -1))
    placed, rejected, summary = [], {}, {}
    attempts_left = 60 * sum(kinds.values()) + 200

    def reject(reason):
        rejected[reason] = rejected.get(reason, 0) + 1

    def flat_enough(center, normal, x_axis, y_axis, width, height):
        """All four corners lie on the surface plane within a small tolerance, on an allowed object."""
        tolerance = max(0.008, 0.025 * max(width, height))
        for sx in (-0.5, 0.5):
            for sy in (-0.5, 0.5):
                point = center + x_axis * (sx * width) + y_axis * (sy * height)
                hit = cast(trees, point + normal * 0.5, -normal)
                if hit is None or abs(hit[3] - 0.5) > tolerance or hit[1].dot(normal) < 0.96:
                    return False
        return True

    def candidate(kind, spec):
        """A surface point, its normal and the in-plane direction this kind prefers, or a reason it failed."""
        allowed = spec["regions"]
        if kind == "curb-wear":
            side = rng.choice((-1, 1))
            ground = street["location"][2]
            origin = Vector(
                (
                    street["location"][0] + side * (street["road_width"] / 2 - 1.0),
                    street["location"][1] + rng.uniform(-street["length"] / 2 + 1, street["length"] / 2 - 1),
                    ground + street["curb_height"] * 0.5,
                )
            )
            hit = cast(trees, origin, Vector((side, 0, 0)))
            if hit is None:
                return "miss"
            if abs(hit[1].z) > 0.2:
                return "slope"
            return hit[0], hit[1], Vector((0, 1, 0)), hit[2]
        if kind == "drain":
            side = rng.choice((-1, 1))
            x = street["location"][0] + side * (street["road_width"] / 2 - 0.4)
            y = street["location"][1] + rng.uniform(-street["length"] / 2 + 1, street["length"] / 2 - 1)
        else:
            x, y = rng.uniform(low.x, high.x), rng.uniform(low.y, high.y)
        hit = cast(trees, Vector((x, y, high.z + 5)), down)
        if hit is None:
            return "miss"
        if hit[1].z < min_up:
            return "slope"
        if region_of(hit[2]) not in ("any", *allowed):
            return "region"
        return hit[0], hit[1], Vector((0, 1, 0)), hit[2]

    for kind in sorted(kinds, key=ORDER.index):
        spec = KINDS[kind]
        summary[kind] = {"requested": kinds[kind], "placed": 0}
        while summary[kind]["placed"] < kinds[kind] and attempts_left > 0:
            attempts_left -= 1
            found = candidate(kind, spec)
            if isinstance(found, str):
                reject(found)
                continue
            point, normal, prefer, obj = found
            length = rng.uniform(*spec["size"]) * scale
            aspect = rng.uniform(*spec["aspect"]) if spec["aspect"][1] else 0.0
            width, height = (length, length * aspect) if kind != "curb-wear" else (length, 0.12)
            if kind == "custom":
                width, height = custom[0] * scale, custom[1] * scale
            spin = 0.0 if kind in ("drain", "curb-wear") else rng.uniform(0, math.tau)
            if kind == "patch" and rng.random() < 0.7:
                spin = rng.choice((0.0, math.pi / 2))  # patches are cut square to the road
            rotation = frame(normal.normalized(), prefer, spin)
            if kind == "curb-wear" and rotation.col[1].z < 0:
                rotation = frame(normal.normalized(), prefer, spin + math.pi)  # keep the chipped edge at the top
            x_axis, y_axis = rotation.col[0].to_3d(), rotation.col[1].to_3d()
            if not flat_enough(point, normal, x_axis, y_axis, width, height):
                reject("edge")
                continue
            reach = 0.5 * math.hypot(width, height)
            near = [item for item in placed if (item["point"] - point).length < reach + item["reach"]]
            if kind in ("manhole", "drain") and any(item["kind"] == kind for item in near):
                reject("overlap")
                continue
            used = {item["layer"] for item in near}
            layer = next((k for k in range(LAYERS) if k not in used), None)
            if layer is None:
                reject("crowded")
                continue
            placed.append(
                {
                    "kind": kind,
                    "point": point,
                    "normal": normal.normalized(),
                    "rotation": rotation,
                    "size": (width, height),
                    "reach": reach,
                    "layer": layer,
                    "tone": surface_tone(obj, tone),
                }
            )
            summary[kind]["placed"] += 1
    stopped = "count" if all(v["placed"] == v["requested"] for v in summary.values()) else "attempts"

    collection = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(collection)
    made, materials = [], {}
    try:
        counters = {}
        digest = hashlib.sha1()
        for item in placed:
            kind = item["kind"]
            material = new_decal_material(kind, item["tone"], images if kind == "custom" else None)
            mesh = unit_quad(
                f"{kind}{'_light' if material.name.endswith('_light') else ''}"
                if kind != "custom"
                else f"custom_{images['image']}"
            )
            if not mesh.materials:
                mesh.materials.append(material)
            counters[kind] = counters.get(kind, 0) + 1
            obj = bpy.data.objects.new(f"{name}_{kind}_{counters[kind]:02d}", mesh)
            lift = base + item["layer"] * step
            obj.matrix_world = Matrix.Translation(item["point"] + item["normal"] * lift) @ item["rotation"].to_4x4()
            obj.scale = (item["size"][0], max(item["size"][1], 0.01), 1.0)
            obj.visible_shadow = False
            obj["mcp_decal"] = {"kind": kind, "layer": item["layer"], "offset": lift, "tone": item["tone"]}
            collection.objects.link(obj)
            made.append(obj.name)
            item["offset"] = lift
            materials[f"{kind}:{item['tone']}" if kind in TONES else kind] = {
                "material": material.name,
                "roughness": KINDS[kind]["roughness"],
                "wet": kind in WET,
                **({"tone": item["tone"]} if kind in TONES else {}),
            }
            digest.update(
                f"{kind}:{[round(v, 3) for v in obj.location]}:{[round(v, 3) for v in obj.rotation_euler]};".encode()
            )
    except Exception:
        for object_name in made:
            data = bpy.data.objects[object_name].data
            bpy.data.objects.remove(bpy.data.objects[object_name])
            del data
        bpy.data.collections.remove(collection)
        raise
    offsets = [item["offset"] for item in placed] or [base]
    return {
        "collection": collection.name,
        "objects": made,
        "counts": summary,
        "rejected": rejected,
        "layers": len({item["layer"] for item in placed}),
        "offset_range": [round(min(offsets), 5), round(max(offsets), 5)],
        "triangles": 2 * len(placed),
        "materials": materials,
        "placement_hash": digest.hexdigest()[:16],
        "stopped": stopped,
        "notes": [
            "Decals sit a few millimetres above the surface; in EEVEE at long range raise offset to avoid flicker",
            "Wet kinds are smooth and reflect their surroundings: give puddles a sky, lamps or lit windows to show",
        ],
    }


try:
    __result__ = place(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
