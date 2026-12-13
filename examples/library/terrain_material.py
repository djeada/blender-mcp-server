"""Blend sand, soil, grass and rock across terrain by slope, elevation and distance to the shore, in one material.

Args:
    object (str): Terrain mesh with the point attributes slope (degrees), elevation and shore_distance, as made by the
        terrain recipe.
    name (str): New material name; it must not exist unless on_exists is replace. Default: <object>_Terrain
    on_exists (str): error, or replace: remove this recipe's earlier material under that name, unedited since, and
        build again; objects that wore it wear the new one. Default: error
    texture_scale (float): Metres one image tile and one patch of surface detail cover. Default: 4
    grass_max_slope (float): Grass thins out above this slope in degrees. Default: 28
    rock_min_slope (float): Bare rock above this slope in degrees. Default: 40
    rock_line (float): Share of the elevation range above which rock takes over, 0 to 1; 1 turns it off. Default: 0.85
    beach_width (float): Metres inland from the waterline that stay sand. Default: 2.5% of the larger side
    wet_width (float): Metres inland that are dark and glossy from the sea. Default: half the beach width
    breakup (float): 0 gives clean contour lines between layers, 1 ragged, noisy ones. Default: 0.6
    layers (dict): Optional settings for rock, soil, grass and sand. Each takes color [r, g, b], color_variation,
        roughness (0 to 1), bump (0 to 1.5, how strongly the detail shows) and textures: {color, roughness, height},
        names of images already in the file, used with box projection so cliffs do not stretch.
    assign (bool): Put the material on the terrain, replacing its first slot. Default: true
    seed (int): Shifts the noise; the same arguments and seed give the same material. Default: 0

Result:
    material, layers (each with whether images are used), attributes, thresholds, nodes, assigned and engine_notes.

The material is procedural: image textures are optional. Slope, elevation and shore_distance are read from the mesh,
so regenerate or update them if the terrain changes shape. Height images and procedural detail drive the bump only, so
the silhouette is unchanged; there is no true displacement. Tangent-space normal maps are not used because they need
per-layer UVs; give a height image instead. Game engines do not run Blender nodes: bake with bake-maps before export.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import array
import hashlib
import json
import math

import bpy
import numpy as np

LAYERS = {
    "rock": {"color": [0.34, 0.31, 0.28], "color_variation": [0.2, 0.19, 0.18], "roughness": 0.85, "bump": 0.9},
    "soil": {"color": [0.2, 0.13, 0.08], "color_variation": [0.14, 0.09, 0.06], "roughness": 0.9, "bump": 0.35},
    "grass": {"color": [0.12, 0.26, 0.06], "color_variation": [0.2, 0.3, 0.07], "roughness": 0.8, "bump": 0.4},
    "sand": {"color": [0.66, 0.56, 0.38], "color_variation": [0.58, 0.49, 0.34], "roughness": 0.9, "bump": 0.15},
}
LAYER_KEYS = {"color", "color_variation", "roughness", "bump", "textures"}
TEXTURE_KEYS = {"color", "roughness", "height"}
REQUIRED = ("slope", "elevation", "shore_distance")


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


def rgb(value, label):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{label} must be [r, g, b]")
    return tuple(number(item, label, 0, 1) for item in value)


def layer_settings(overrides):
    if not isinstance(overrides, dict):
        raise ValueError("layers must be an object")
    unknown = sorted(set(overrides) - set(LAYERS))
    if unknown:
        raise ValueError(f"layers has unknown names {unknown}; use rock, soil, grass and sand")
    settings = {}
    for name, defaults in LAYERS.items():
        given = overrides.get(name) or {}
        if not isinstance(given, dict) or set(given) - LAYER_KEYS:
            raise ValueError(f"layers.{name} accepts {', '.join(sorted(LAYER_KEYS))}")
        label = f"layers.{name}"
        textures = given.get("textures") or {}
        if not isinstance(textures, dict) or set(textures) - TEXTURE_KEYS:
            raise ValueError(f"{label}.textures accepts {', '.join(sorted(TEXTURE_KEYS))}")
        images = {}
        for kind, image_name in textures.items():
            image = bpy.data.images.get(image_name) if isinstance(image_name, str) else None
            if image is None:
                raise ValueError(f"{label}.textures.{kind} must name an image already in the file")
            images[kind] = image
        settings[name] = {
            "color": rgb(given.get("color", defaults["color"]), f"{label}.color"),
            "color_variation": rgb(given.get("color_variation", defaults["color_variation"]), f"{label}.variation"),
            "roughness": number(given.get("roughness", defaults["roughness"]), f"{label}.roughness", 0, 1),
            "bump": number(given.get("bump", defaults["bump"]), f"{label}.bump", 0, 1.5),
            "images": images,
        }
    return settings


class Graph:
    def __init__(self, material, seed):
        self.tree = material.node_tree
        self.tree.nodes.clear()
        self.nodes, self.links = self.tree.nodes, self.tree.links
        self.count = 0
        coordinates = self.node("ShaderNodeTexCoord")
        self.shift = (seed * 37.17 % 997, seed * 61.39 % 991, seed * 13.73 % 983)
        self.position = coordinates.outputs["Object"]

    def node(self, kind, **settings):
        made = self.nodes.new(kind)
        made.location = (-1400 + (self.count % 8) * 200, -(self.count // 8) * 260)
        self.count += 1
        for key, value in settings.items():
            setattr(made, key, value)
        return made

    def link(self, socket, target):
        self.links.new(socket, target)

    def put(self, node, name, value):
        """Set an input to a constant, or connect a socket to it."""
        if isinstance(value, (int, float, tuple)):
            node.inputs[name].default_value = value
        else:
            self.link(value, node.inputs[name])

    def math(self, operation, a, b=None, clamp=False):
        made = self.node("ShaderNodeMath", operation=operation, use_clamp=clamp)
        for index, value in enumerate((a, b)):
            if value is not None:
                self.put(made, index, value)
        return made.outputs[0]

    def remap(self, value, low, high, flip=False):
        made = self.node("ShaderNodeMapRange", clamp=True)
        for key, item in (("From Min", low), ("From Max", max(high, low + 1e-4))):
            made.inputs[key].default_value = item
        made.inputs["To Min"].default_value = 1.0 if flip else 0.0
        made.inputs["To Max"].default_value = 0.0 if flip else 1.0
        self.put(made, "Value", value)
        return made.outputs["Result"]

    def mix(self, kind, factor, a, b, blend="MIX"):
        made = self.node("ShaderNodeMix", data_type=kind, blend_type=blend, clamp_factor=True)
        first = {"FLOAT": 2, "RGBA": 6}[kind]
        self.put(made, 0, factor)
        self.put(made, first, a)
        self.put(made, first + 1, b)
        return made.outputs[{"FLOAT": 0, "RGBA": 2}[kind]]

    def attribute(self, name):
        return self.node("ShaderNodeAttribute", attribute_type="GEOMETRY", attribute_name=name).outputs["Fac"]

    def scaled(self, feature, extra=0.0):
        """Object-space position with one pattern cell `feature` metres long, shifted by the seed."""
        made = self.node("ShaderNodeMapping")
        made.inputs["Scale"].default_value = [1.0 / feature] * 3
        made.inputs["Location"].default_value = tuple(value + extra for value in self.shift)
        self.link(self.position, made.inputs["Vector"])
        return made.outputs["Vector"]

    def noise(self, feature, detail=5.0, extra=0.0):
        made = self.node("ShaderNodeTexNoise")
        made.inputs["Scale"].default_value = 1.0
        made.inputs["Detail"].default_value = detail
        self.link(self.scaled(feature, extra), made.inputs["Vector"])
        return made.outputs["Fac"]

    def separate(self, color):
        made = self.node("ShaderNodeSeparateColor")
        self.link(color, made.inputs["Color"])
        return made.outputs["Red"]

    def image(self, image, feature, colorspace):
        made = self.node("ShaderNodeTexImage", image=image, projection="BOX", interpolation="Smart")
        made.projection_blend = 0.25
        made.image.colorspace_settings.name = colorspace
        self.link(self.scaled(feature), made.inputs["Vector"])
        return made.outputs["Color"]


def surface(graph, settings, name, scale, offset):
    """Color, roughness and height for one layer, procedural or from its images."""
    layer = settings[name]
    images = layer["images"]
    detail = graph.noise(scale * 0.7, 6.0, offset)
    if "color" in images:
        color = graph.image(images["color"], scale, "sRGB")
    else:
        color = graph.mix("RGBA", detail, layer["color"] + (1.0,), layer["color_variation"] + (1.0,))
    if "roughness" in images:
        roughness = graph.separate(graph.image(images["roughness"], scale, "Non-Color"))
    else:
        roughness = graph.math("ADD", layer["roughness"] - 0.08, graph.math("MULTIPLY", detail, 0.16), clamp=True)
    if "height" in images:
        height = graph.separate(graph.image(images["height"], scale, "Non-Color"))
    else:
        height = graph.noise(scale * 0.18, 8.0, offset + 3.0)
    return color, roughness, graph.math("MULTIPLY", height, layer["bump"])


def terrain_extent(obj):
    """Elevation range and horizontal extent, from the recipe's record or measured from the mesh."""
    mesh = obj.data
    record = obj.get("mcp_terrain")
    heights = np.empty(len(mesh.vertices), dtype=np.float32)
    mesh.attributes["elevation"].data.foreach_get("value", heights)
    low, high = float(heights.min()), float(heights.max())
    if record and "size" in record:
        return low, high, max(record["size"])
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    spans = np.ptp(points.reshape(-1, 3), axis=0)
    return low, high, float(max(spans[0], spans[1]))


def build(params):
    obj = bpy.data.objects.get(params.get("object") or "")
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params.get('object')}' is not a mesh object")
    for attribute in REQUIRED:
        found = obj.data.attributes.get(attribute)
        if found is None or found.domain != "POINT" or found.data_type != "FLOAT":
            raise ValueError(f"'{obj.name}' needs the per-vertex float attribute '{attribute}'; make it with terrain")
    name = params.get("name") or f"{obj.name}_Terrain"
    mode = read_on_exists(params)
    taken = [("material", bpy.data.materials[name])] if name in bpy.data.materials else []
    if taken and mode == "error":
        raise ValueError(
            f"A material named '{name}' already exists; choose another name, delete it or pass on_exists replace"
        )
    earlier = earlier_output("terrain-material", taken)
    scale = number(params.get("texture_scale", 4.0), "texture_scale", 0.05, 1000)
    grass_slope = number(params.get("grass_max_slope", 28.0), "grass_max_slope", 1, 85)
    rock_slope = number(params.get("rock_min_slope", 40.0), "rock_min_slope", 1, 89)
    if rock_slope <= grass_slope:
        raise ValueError("rock_min_slope must be steeper than grass_max_slope")
    rock_line = number(params.get("rock_line", 0.85), "rock_line", 0, 1)
    breakup = number(params.get("breakup", 0.6), "breakup", 0, 1)
    seed = int(number(params.get("seed", 0), "seed", -1_000_000, 1_000_000))
    settings = layer_settings(params.get("layers") or {})
    low, high, extent = terrain_extent(obj)
    beach = number(params.get("beach_width", extent * 0.025), "beach_width", 0.01, 1e5)
    wet = number(params.get("wet_width", beach / 2), "wet_width", 0.0, 1e5)
    assign = params.get("assign", True)
    if not isinstance(assign, bool):
        raise ValueError("assign must be true or false")

    # Whatever else wears the old material keeps wearing the new one.
    users = [
        (item, index)
        for item in bpy.data.objects
        for index, slot in enumerate(item.material_slots)
        if any(slot.material == old for _, old in earlier)
    ]
    replaced = remove_earlier(earlier)
    material = bpy.data.materials.new(name)
    try:
        material.use_nodes = True
        g = Graph(material, seed)
        slope, elevation, shore = (g.attribute(attribute) for attribute in REQUIRED)
        broad = g.noise(scale * 10, 5.0, 11.0)
        medium = g.noise(scale * 3, 4.0, 23.0)
        fine = g.noise(scale * 8, 3.0, 41.0)
        rise = high - low
        # Noise moves each boundary by a few degrees, metres or percent so contours read as nature, not as lines.
        slope = g.math("ADD", slope, g.math("MULTIPLY", g.math("SUBTRACT", broad, 0.5), 18.0 * breakup))
        elevation = g.math("ADD", elevation, g.math("MULTIPLY", g.math("SUBTRACT", medium, 0.5), 0.25 * rise * breakup))
        shore = g.math("ADD", shore, g.math("MULTIPLY", g.math("SUBTRACT", medium, 0.5), 2.0 * beach * breakup))

        steep = g.remap(slope, rock_slope - 5, rock_slope + 5)
        high_ground = g.remap(elevation, low + (rock_line - 0.06) * rise, low + rock_line * rise + 0.06 * rise)
        rock = steep if rock_line >= 1 else g.math("MAXIMUM", steep, high_ground)
        gentle = g.remap(slope, grass_slope - 5, grass_slope + 5, flip=True)
        patches = g.mix("FLOAT", breakup, 1.0, g.remap(fine, 0.33, 0.5))
        inland = g.remap(shore, beach, beach * 1.8)
        grass = g.math("MULTIPLY", g.math("MULTIPLY", gentle, inland), patches)
        beach_mask = g.remap(shore, beach * 0.6, beach, flip=True)
        sand = g.math("MULTIPLY", beach_mask, g.math("SUBTRACT", 1.0, steep))
        soak = g.remap(shore, 0.0, max(wet, 1e-3), flip=True) if wet else None

        parts = {key: surface(g, settings, key, scale, index * 17.0) for index, key in enumerate(LAYERS)}
        color, roughness, height = parts["soil"]
        for key, factor in (("grass", grass), ("rock", rock), ("sand", sand)):
            layer_color, layer_roughness, layer_height = parts[key]
            color = g.mix("RGBA", factor, color, layer_color)
            roughness = g.mix("FLOAT", factor, roughness, layer_roughness)
            height = g.mix("FLOAT", factor, height, layer_height)
        if soak is not None:
            color = g.mix("RGBA", g.math("MULTIPLY", soak, 0.85), color, (0.45, 0.45, 0.45, 1.0), blend="MULTIPLY")
            roughness = g.mix("FLOAT", g.math("MULTIPLY", soak, 0.9), roughness, 0.06)

        output = g.node("ShaderNodeOutputMaterial")
        shader = g.node("ShaderNodeBsdfPrincipled")
        g.link(shader.outputs[0], output.inputs["Surface"])
        g.link(color, shader.inputs["Base Color"])
        g.link(roughness, shader.inputs["Roughness"])
        bump = g.node("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 1.0
        bump.inputs["Distance"].default_value = min(scale * 0.05, 0.5)
        g.link(height, bump.inputs["Height"])
        g.link(bump.outputs["Normal"], shader.inputs["Normal"])
        material.diffuse_color = (*settings["grass"]["color"], 1.0)
        mark_owned(material, "terrain-material", params)
        for item, index in users:
            item.material_slots[index].material = material
        assigned = None
        if assign:
            if obj.material_slots:
                obj.material_slots[0].material = material
            else:
                obj.data.materials.append(material)
            assigned = obj.name
    except Exception:
        bpy.data.materials.remove(material)
        raise
    return {
        "material": material.name,
        "layers": [{"name": key, "images": sorted(settings[key]["images"])} for key in LAYERS],
        "attributes": list(REQUIRED),
        "thresholds": {
            "grass_max_slope": grass_slope,
            "rock_min_slope": rock_slope,
            "rock_line_elevation": round(low + rock_line * rise, 3) if rock_line < 1 else None,
            "beach_width": round(beach, 3),
            "wet_width": round(wet, 3),
        },
        "nodes": len(material.node_tree.nodes),
        "assigned": assigned,
        **replaced_report(replaced),
        "engine_notes": [
            "Same look in Cycles and EEVEE; detail is bump only",
            "Bake base color, roughness and normal (bake-maps) before exporting to a game engine",
        ],
    }


try:
    __result__ = build(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
