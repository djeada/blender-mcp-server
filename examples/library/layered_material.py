"""Build a layered procedural material: a base with variation and grain, plus masked layers.

Args:
    name (str): New material name.
    preset (str): none, skin, leather, weathered_metal, painted_metal, wood, stone or fabric fills in
        the base and layers; anything given here overrides it. A base color given without a
        color_variation recolors the preset's variation with it. Default: none
    style (str): realistic, or stylized (flat color bands, softer bump). Default: realistic
    mapping (str): object (object space; sizes in object units), uv or generated. Default: object
    seed (int): Shifts every pattern; the same seed gives the same material. Default: 0
    base (dict): color, color_variation (second color), variation_size, roughness,
        roughness_variation, metallic, bump_strength, bump_size, and grain {axis x|y|z, stretch 1-60,
        strength 0-1} for directional fibres, brushing or wood.
    layers (list[dict]): Up to 8, applied in order. Each has mask, opacity (0-1), and any of color,
        roughness, metallic, height (-1 to 1, raises or sinks the bump where the mask is).
        mask: {type, invert, breakup {amount 0-1, size}} with type
            noise {size, threshold, softness}; edges or cavity {attribute (default "curvature", from
            mesh-curvature-mask), threshold, softness}; ao {distance, threshold, softness};
            facing {axis [x,y,z] in world space, threshold, softness}; gradient {axis x|y|z, start, end};
            sphere {center, radius, softness} in object space; attribute {name, channel r|g|b|a|fac};
            image {image (an image already in the file), uv_map}.
    assign_to (str): Optional mesh object; the material replaces its first slot or is added.

Result:
    material, nodes, layers (each name and mask type), attributes (mesh attributes the masks read),
    engine_notes and assigned.

Sizes are feature sizes in mapping units: meters for unscaled objects in object mapping. All
patterns are procedural and seeded; nothing random is evaluated at build time. Game engines do
not run Blender nodes: bake base color, roughness and normal with bake-maps before export.
Pointiness is not used, so edge and cavity masks work in EEVEE and Cycles alike, but need the
attribute from mesh-curvature-mask on each mesh. ao masks render only in Cycles and EEVEE.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy

MAX_LAYERS = 8
PRESETS = {
    "none": {"base": {}, "layers": []},
    "skin": {
        "base": {
            "color": [0.8, 0.56, 0.46],
            "color_variation": [0.72, 0.42, 0.36],
            "variation_size": 0.08,
            "roughness": 0.58,
            "roughness_variation": 0.1,
            "bump_strength": 0.06,
            "bump_size": 0.0015,
            "subsurface": 0.2,
        },
        "layers": [
            {
                "name": "blush",
                "color": [0.78, 0.38, 0.33],
                "opacity": 0.35,
                "mask": {"type": "noise", "size": 0.12, "threshold": 0.55, "softness": 0.3},
            },
            {
                "name": "creases",
                "roughness": 0.65,
                "height": -0.3,
                "opacity": 0.8,
                "mask": {"type": "cavity", "threshold": 0.3, "softness": 0.4},
            },
            {  # humanoid-base-mesh marks the lips of an anatomical body; other meshes have none
                "name": "lips",
                "color": [0.42, 0.12, 0.11],
                "roughness": 0.4,
                "opacity": 0.9,
                "mask": {"type": "attribute", "name": "lips", "channel": "fac"},
            },
        ],
    },
    "leather": {
        "base": {
            "color": [0.3, 0.17, 0.09],
            "color_variation": [0.22, 0.12, 0.06],
            "variation_size": 0.06,
            "roughness": 0.55,
            "roughness_variation": 0.15,
            "bump_strength": 0.35,
            "bump_size": 0.006,
        },
        "layers": [
            {
                "name": "worn edges",
                "color": [0.45, 0.3, 0.18],
                "roughness": 0.4,
                "opacity": 0.9,
                "mask": {"type": "edges", "threshold": 0.35, "softness": 0.3, "breakup": {"amount": 0.5, "size": 0.03}},
            },
            {
                "name": "grime",
                "color": [0.08, 0.06, 0.04],
                "roughness": 0.8,
                "opacity": 0.7,
                "mask": {"type": "cavity", "threshold": 0.3, "softness": 0.4},
            },
        ],
    },
    "weathered_metal": {
        "base": {
            "color": [0.62, 0.62, 0.64],
            "color_variation": [0.5, 0.5, 0.52],
            "variation_size": 0.2,
            "metallic": 1.0,
            "roughness": 0.32,
            "roughness_variation": 0.2,
            "bump_strength": 0.1,
            "bump_size": 0.01,
            "grain": {"axis": "x", "stretch": 40, "strength": 0.5},
        },
        "layers": [
            {
                "name": "rust",
                "color": [0.34, 0.13, 0.05],
                "metallic": 0.0,
                "roughness": 0.9,
                "height": 0.2,
                "opacity": 1.0,
                "mask": {
                    "type": "noise",
                    "size": 0.15,
                    "threshold": 0.62,
                    "softness": 0.12,
                    "breakup": {"amount": 0.6, "size": 0.02},
                },
            },
            {
                "name": "dirt",
                "color": [0.12, 0.1, 0.08],
                "metallic": 0.0,
                "roughness": 0.85,
                "opacity": 0.8,
                "mask": {"type": "cavity", "threshold": 0.3, "softness": 0.4},
            },
        ],
    },
    "painted_metal": {
        "base": {
            "color": [0.12, 0.28, 0.5],
            "color_variation": [0.1, 0.24, 0.44],
            "variation_size": 0.3,
            "roughness": 0.45,
            "roughness_variation": 0.1,
            "bump_strength": 0.05,
            "bump_size": 0.02,
        },
        "layers": [
            {
                "name": "chipped edges",
                "color": [0.6, 0.6, 0.62],
                "metallic": 1.0,
                "roughness": 0.3,
                "height": -0.4,
                "opacity": 1.0,
                "mask": {
                    "type": "edges",
                    "threshold": 0.4,
                    "softness": 0.15,
                    "breakup": {"amount": 0.7, "size": 0.015},
                },
            },
            {
                "name": "dust",
                "color": [0.4, 0.36, 0.3],
                "roughness": 0.9,
                "opacity": 0.5,
                "mask": {"type": "facing", "axis": [0, 0, 1], "threshold": 0.6, "softness": 0.3},
            },
        ],
    },
    "wood": {
        "base": {
            "color": [0.45, 0.28, 0.15],
            "color_variation": [0.3, 0.17, 0.08],
            "variation_size": 0.05,
            "roughness": 0.6,
            "roughness_variation": 0.1,
            "bump_strength": 0.15,
            "bump_size": 0.01,
            "grain": {"axis": "z", "stretch": 25, "strength": 0.9},
        },
        "layers": [
            {
                "name": "worn edges",
                "color": [0.55, 0.38, 0.22],
                "roughness": 0.45,
                "opacity": 0.7,
                "mask": {"type": "edges", "threshold": 0.4, "softness": 0.3},
            },
        ],
    },
    "stone": {
        "base": {
            "color": [0.45, 0.44, 0.41],
            "color_variation": [0.33, 0.32, 0.3],
            "variation_size": 0.25,
            "roughness": 0.8,
            "roughness_variation": 0.1,
            "bump_strength": 0.4,
            "bump_size": 0.05,
        },
        "layers": [
            {
                "name": "moss",
                "color": [0.18, 0.26, 0.08],
                "roughness": 0.95,
                "height": 0.2,
                "opacity": 0.9,
                "mask": {
                    "type": "facing",
                    "axis": [0, 0, 1],
                    "threshold": 0.7,
                    "softness": 0.2,
                    "breakup": {"amount": 0.7, "size": 0.1},
                },
            },
            {
                "name": "grime",
                "color": [0.15, 0.14, 0.12],
                "opacity": 0.6,
                "mask": {"type": "cavity", "threshold": 0.3, "softness": 0.4},
            },
        ],
    },
    "fabric": {
        "base": {
            "color": [0.35, 0.12, 0.1],
            "color_variation": [0.3, 0.1, 0.08],
            "variation_size": 0.1,
            "roughness": 0.9,
            "roughness_variation": 0.05,
            "bump_strength": 0.2,
            "bump_size": 0.002,
            "grain": {"axis": "y", "stretch": 8, "strength": 0.4},
        },
        "layers": [],
    },
}
BASE_DEFAULTS = {
    "color": [0.6, 0.6, 0.6],
    "color_variation": None,
    "variation_size": 0.2,
    "roughness": 0.5,
    "roughness_variation": 0.0,
    "metallic": 0.0,
    "bump_strength": 0.0,
    "bump_size": 0.05,
    "grain": None,
    "subsurface": 0.0,
}
MASK_TYPES = ("noise", "edges", "cavity", "ao", "facing", "gradient", "sphere", "attribute", "image")


def finite(value, label, low=-1e6, high=1e6):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def color(value, label):
    if not isinstance(value, (list, tuple)) or len(value) not in (3, 4):
        raise ValueError(f"{label} must be 3 or 4 numbers from 0 to 1")
    values = [finite(v, label, 0, 1) for v in value]
    return (*values[:3], values[3] if len(values) == 4 else 1.0)


def size(value, label):
    return finite(value, label, 1e-5, 1e5)


class Builder:
    def __init__(self, material, mapping, seed, stylized):
        self.tree = material.node_tree
        self.tree.nodes.clear()
        self.nodes, self.links = self.tree.nodes, self.tree.links
        self.stylized = stylized
        self.column = 0
        self.attributes = set()
        coords = self.node("ShaderNodeTexCoord", -1400, 0)
        source = {"object": "Object", "uv": "UV", "generated": "Generated"}[mapping]
        self.coordinates = coords.outputs[source]
        self.object_coordinates = coords.outputs["Object"]
        offset = self.node("ShaderNodeMapping", -1200, 0)
        # The seed moves every pattern by a large, fixed offset: same seed, same material.
        offset.inputs["Location"].default_value = ((seed * 37.17) % 997, (seed * 61.39) % 991, (seed * 13.73) % 983)
        self.links.new(self.coordinates, offset.inputs["Vector"])
        self.vector = offset.outputs["Vector"]

    def node(self, kind, x=None, y=None):
        made = self.nodes.new(kind)
        if x is None:
            self.column += 1
            x, y = -900 + (self.column % 6) * 180, -300 * (self.column // 6)
        made.location = (x, y)
        return made

    def link(self, socket, target):
        self.links.new(socket, target)

    def math(self, operation, a, b=None, clamp=False):
        made = self.node("ShaderNodeMath")
        made.operation = operation
        made.use_clamp = clamp
        for index, value in enumerate((a, b)):
            if value is None:
                continue
            if isinstance(value, (int, float)):
                made.inputs[index].default_value = value
            else:
                self.link(value, made.inputs[index])
        return made.outputs[0]

    def remap(self, value, low, high, flip=False):
        made = self.node("ShaderNodeMapRange")
        made.clamp = True
        made.inputs["From Min"].default_value = low
        made.inputs["From Max"].default_value = max(high, low + 1e-4)
        made.inputs["To Min"].default_value = 1.0 if flip else 0.0
        made.inputs["To Max"].default_value = 0.0 if flip else 1.0
        if self.stylized:
            made.interpolation_type = "STEPPED"
            made.inputs["Steps"].default_value = 3
        self.link(value, made.inputs["Value"])
        return made.outputs["Result"]

    def scaled(self, feature, stretch=None):
        """Coordinates scaled so one pattern cell is `feature` long, optionally stretched along an axis."""
        made = self.node("ShaderNodeMapping")
        scale = [1.0 / feature] * 3
        if stretch is not None:
            axis, factor = stretch
            scale["xyz".index(axis)] /= factor
        made.inputs["Scale"].default_value = scale
        self.link(self.vector, made.inputs["Vector"])
        return made.outputs["Vector"]

    def noise(self, feature, detail=4.0, stretch=None):
        made = self.node("ShaderNodeTexNoise")
        made.inputs["Scale"].default_value = 1.0
        made.inputs["Detail"].default_value = 1.0 if self.stylized else detail
        self.link(self.scaled(feature, stretch), made.inputs["Vector"])
        return made.outputs["Fac"]

    def mix(self, data_type, factor, a, b):
        """Mix two values or colors; a and b are sockets or constants."""
        made = self.node("ShaderNodeMix")
        made.data_type = data_type
        made.clamp_factor = True
        offset = {"FLOAT": 2, "RGBA": 6}[data_type]
        if isinstance(factor, (int, float)):
            made.inputs[0].default_value = factor
        else:
            self.link(factor, made.inputs[0])
        for index, value in ((offset, a), (offset + 1, b)):
            if isinstance(value, (int, float, tuple)):
                made.inputs[index].default_value = value
            else:
                self.link(value, made.inputs[index])
        return made.outputs[{"FLOAT": 0, "RGBA": 2}[data_type]]

    def channel(self, socket, index):
        made = self.node("ShaderNodeSeparateXYZ")
        self.link(socket, made.inputs[0])
        return made.outputs[index]

    def mask(self, spec, label):
        if not isinstance(spec, dict) or spec.get("type") not in MASK_TYPES:
            raise ValueError(f"{label}.type must be one of {', '.join(MASK_TYPES)}")
        kind = spec["type"]
        allowed = {
            "noise": {"size", "threshold", "softness"},
            "edges": {"attribute", "threshold", "softness"},
            "cavity": {"attribute", "threshold", "softness"},
            "ao": {"distance", "threshold", "softness"},
            "facing": {"axis", "threshold", "softness"},
            "gradient": {"axis", "start", "end"},
            "sphere": {"center", "radius", "softness"},
            "attribute": {"name", "channel"},
            "image": {"image", "uv_map"},
        }[kind] | {"type", "invert", "breakup"}
        unknown = sorted(set(spec) - allowed)
        if unknown:
            raise ValueError(f"{label} ({kind}) has unknown keys: {', '.join(unknown)}")
        threshold = finite(spec.get("threshold", 0.5), f"{label}.threshold", 0, 1)
        softness = finite(spec.get("softness", 0.2), f"{label}.softness", 0, 1)
        low, high = threshold - softness / 2, threshold + softness / 2
        if kind == "noise":
            value = self.remap(self.noise(size(spec.get("size", 0.2), f"{label}.size")), low, high)
        elif kind in ("edges", "cavity"):
            name = spec.get("attribute", "curvature")
            if not isinstance(name, str) or not name:
                raise ValueError(f"{label}.attribute must be a name")
            self.attributes.add(name)
            attribute = self.node("ShaderNodeAttribute")
            attribute.attribute_name = name
            value = self.remap(self.channel(attribute.outputs["Color"], 0 if kind == "edges" else 1), low, high)
        elif kind == "ao":
            occlusion = self.node("ShaderNodeAmbientOcclusion")
            occlusion.inputs["Distance"].default_value = size(spec.get("distance", 0.2), f"{label}.distance")
            value = self.remap(self.math("SUBTRACT", 1.0, occlusion.outputs["AO"]), low, high)
        elif kind == "facing":
            axis = spec.get("axis", [0, 0, 1])
            if not isinstance(axis, list) or len(axis) != 3:
                raise ValueError(f"{label}.axis must be three numbers")
            geometry = self.node("ShaderNodeNewGeometry")
            dot = self.node("ShaderNodeVectorMath")
            dot.operation = "DOT_PRODUCT"
            length = math.sqrt(sum(finite(v, f"{label}.axis") ** 2 for v in axis)) or 1.0
            dot.inputs[1].default_value = [v / length for v in axis]
            self.link(geometry.outputs["Normal"], dot.inputs[0])
            value = self.remap(dot.outputs["Value"], low, high)
        elif kind == "gradient":
            axis = spec.get("axis", "z")
            if axis not in ("x", "y", "z"):
                raise ValueError(f"{label}.axis must be x, y or z")
            start = finite(spec.get("start", 0.0), f"{label}.start")
            end = finite(spec.get("end", 1.0), f"{label}.end")
            if start == end:
                raise ValueError(f"{label}.start and end must differ")
            ramp = self.node("ShaderNodeMapRange")
            ramp.clamp = True
            ramp.inputs["From Min"].default_value, ramp.inputs["From Max"].default_value = start, end
            self.link(self.channel(self.object_coordinates, "xyz".index(axis)), ramp.inputs["Value"])
            value = ramp.outputs["Result"]
        elif kind == "sphere":
            center = spec.get("center")
            if not isinstance(center, list) or len(center) != 3:
                raise ValueError(f"{label}.center must be three numbers in object space")
            radius = size(spec.get("radius", 0.1), f"{label}.radius")
            distance = self.node("ShaderNodeVectorMath")
            distance.operation = "DISTANCE"
            distance.inputs[1].default_value = [finite(v, f"{label}.center") for v in center]
            self.link(self.object_coordinates, distance.inputs[0])
            soft = max(1e-4, softness) * radius
            value = self.remap(distance.outputs["Value"], radius - soft, radius, flip=True)
        elif kind == "attribute":
            name = spec.get("name")
            if not isinstance(name, str) or not name:
                raise ValueError(f"{label}.name must be an attribute name")
            self.attributes.add(name)
            attribute = self.node("ShaderNodeAttribute")
            attribute.attribute_name = name
            channel = spec.get("channel", "r")
            if channel not in ("r", "g", "b", "a", "fac"):
                raise ValueError(f"{label}.channel must be r, g, b, a or fac")
            if channel == "fac":
                value = attribute.outputs["Fac"]
            elif channel == "a":
                value = attribute.outputs["Alpha"]
            else:
                value = self.channel(attribute.outputs["Color"], "rgb".index(channel))
        else:
            image = bpy.data.images.get(spec.get("image") or "")
            if image is None:
                raise ValueError(f"{label}.image must name an image already in the file, such as one from paint-mask")
            texture = self.node("ShaderNodeTexImage")
            texture.image = image
            texture.interpolation = "Linear"
            if spec.get("uv_map"):
                uv = self.node("ShaderNodeUVMap")
                uv.uv_map = spec["uv_map"]
                self.link(uv.outputs["UV"], texture.inputs["Vector"])
            value = self.channel(texture.outputs["Color"], 0)
        breakup = spec.get("breakup")
        if breakup is not None:
            if not isinstance(breakup, dict) or set(breakup) - {"amount", "size"}:
                raise ValueError(f"{label}.breakup takes amount and size")
            amount = finite(breakup.get("amount", 0.5), f"{label}.breakup.amount", 0, 1)
            pattern = self.remap(self.noise(size(breakup.get("size", 0.05), f"{label}.breakup.size")), 0.45, 0.55)
            value = self.math("MULTIPLY", value, self.mix("FLOAT", amount, 1.0, pattern))
        if spec.get("invert"):
            value = self.math("SUBTRACT", 1.0, value)
        return value


def merged(preset_name, params):
    if preset_name not in PRESETS:
        raise ValueError(f"preset must be one of {', '.join(PRESETS)}")
    preset = PRESETS[preset_name]
    base = dict(BASE_DEFAULTS, **preset["base"])
    supplied = params.get("base") or {}
    unknown = sorted(set(supplied) - set(BASE_DEFAULTS))
    if unknown:
        raise ValueError(f"base has unknown keys: {', '.join(unknown)}")
    base.update(supplied)
    tint, shade, given = preset["base"].get("color"), preset["base"].get("color_variation"), supplied.get("color")
    if tint and shade and "color_variation" not in supplied and isinstance(given, (list, tuple)) and len(given) == 3:
        # A new colour keeps the preset's pattern: its second colour stays as much darker or lighter.
        base["color_variation"] = [
            min(1.0, new * dark / max(old, 1e-3)) if isinstance(new, (int, float)) else new
            for new, old, dark in zip(given, tint, shade, strict=True)
        ]
    layers = params["layers"] if "layers" in params and params["layers"] is not None else preset["layers"]
    return base, layers


def build(params):
    name = params.get("name")
    if not isinstance(name, str) or not 1 <= len(name) <= 63:
        raise ValueError("name must be 1 to 63 characters")
    if bpy.data.materials.get(name):
        raise ValueError(f"A material named '{name}' already exists")
    style = params.get("style", "realistic")
    if style not in ("realistic", "stylized"):
        raise ValueError("style must be realistic or stylized")
    mapping = params.get("mapping", "object")
    if mapping not in ("object", "uv", "generated"):
        raise ValueError("mapping must be object, uv or generated")
    seed = params.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int) or abs(seed) > 10**6:
        raise ValueError("seed must be an integer up to one million")
    base, layers = merged(params.get("preset", "none"), params)
    if not isinstance(layers, list) or len(layers) > MAX_LAYERS:
        raise ValueError(f"layers must be a list of up to {MAX_LAYERS}")
    target = None
    if params.get("assign_to"):
        target = bpy.data.objects.get(params["assign_to"])
        if target is None or target.type != "MESH":
            raise ValueError(f"'{params['assign_to']}' is not a mesh object")
        if target.data.library:
            raise ValueError(f"'{target.name}' is linked from another file")

    material = bpy.data.materials.new(name)
    material.use_nodes = True
    try:
        return assemble(material, base, layers, style, mapping, seed, target)
    except Exception:
        bpy.data.materials.remove(material)
        raise


def assemble(material, base, layers, style, mapping, seed, target):
    stylized = style == "stylized"
    b = Builder(material, mapping, seed, stylized)
    output = b.node("ShaderNodeOutputMaterial", 600, 0)
    shader = b.node("ShaderNodeBsdfPrincipled", 300, 0)
    b.link(shader.outputs[0], output.inputs["Surface"])

    first = color(base["color"], "base.color")
    variation_size = size(base["variation_size"], "base.variation_size")
    pattern = b.noise(variation_size, detail=6.0)
    grain = base.get("grain")
    if grain is not None:
        if (
            not isinstance(grain, dict)
            or grain.get("axis") not in ("x", "y", "z")
            or set(grain) - {"axis", "stretch", "strength"}
        ):
            raise ValueError("base.grain needs axis x, y or z, and optional stretch and strength")
        stretch = finite(grain.get("stretch", 20), "base.grain.stretch", 1, 60)
        strength = finite(grain.get("strength", 0.5), "base.grain.strength", 0, 1)
        fibres = b.noise(variation_size / 4, detail=3.0, stretch=(grain["axis"], stretch))
        pattern = b.mix("FLOAT", strength, pattern, fibres)
    if stylized:
        pattern = b.remap(pattern, 0.35, 0.65)
    surface = first
    if base.get("color_variation") is not None:
        surface = b.mix("RGBA", pattern, first, color(base["color_variation"], "base.color_variation"))
    roughness_value = finite(base["roughness"], "base.roughness", 0, 1)
    spread = finite(base["roughness_variation"], "base.roughness_variation", 0, 1)
    roughness = roughness_value
    if spread:
        roughness = b.math("ADD", roughness_value - spread / 2, b.math("MULTIPLY", pattern, spread), clamp=True)
    metallic = finite(base["metallic"], "base.metallic", 0, 1)
    bump_strength = finite(base["bump_strength"], "base.bump_strength", 0, 1) * (0.5 if stylized else 1.0)
    height = b.noise(size(base["bump_size"], "base.bump_size"), detail=8.0) if bump_strength else None
    if height is not None and grain is not None:
        height = b.mix("FLOAT", strength, height, fibres)

    summary = []
    for number, layer in enumerate(layers, 1):
        label = f"layers[{number}]"
        if not isinstance(layer, dict):
            raise ValueError(f"{label} must be an object")
        unknown = sorted(set(layer) - {"name", "mask", "opacity", "color", "roughness", "metallic", "height"})
        if unknown:
            raise ValueError(f"{label} has unknown keys: {', '.join(unknown)}")
        if not any(key in layer for key in ("color", "roughness", "metallic", "height")):
            raise ValueError(f"{label} changes nothing; give color, roughness, metallic or height")
        opacity = finite(layer.get("opacity", 1.0), f"{label}.opacity", 0, 1)
        factor = b.math("MULTIPLY", b.mask(layer.get("mask"), f"{label}.mask"), opacity)
        if "color" in layer:
            surface = b.mix("RGBA", factor, surface, color(layer["color"], f"{label}.color"))
        if "roughness" in layer:
            roughness = b.mix("FLOAT", factor, roughness, finite(layer["roughness"], f"{label}.roughness", 0, 1))
        if "metallic" in layer:
            metallic = b.mix("FLOAT", factor, metallic, finite(layer["metallic"], f"{label}.metallic", 0, 1))
        if "height" in layer:
            lift = b.math("MULTIPLY", factor, finite(layer["height"], f"{label}.height", -1, 1))
            height = lift if height is None else b.math("ADD", height, lift)
            bump_strength = bump_strength or 0.3
        summary.append({"name": str(layer.get("name") or f"layer {number}")[:63], "mask": layer["mask"]["type"]})

    for socket_name, value in (("Base Color", surface), ("Roughness", roughness), ("Metallic", metallic)):
        if isinstance(value, (int, float, tuple)):
            shader.inputs[socket_name].default_value = value
        else:
            b.link(value, shader.inputs[socket_name])
    subsurface = finite(base.get("subsurface") or 0.0, "base.subsurface", 0, 1)
    if subsurface:
        socket = shader.inputs.get("Subsurface Weight") or shader.inputs.get("Subsurface")
        if socket is not None:
            socket.default_value = subsurface
    if height is not None:
        bump = b.node("ShaderNodeBump", 100, -400)
        bump.inputs["Strength"].default_value = bump_strength
        bump.inputs["Distance"].default_value = 0.02 if stylized else 0.01
        b.link(height, bump.inputs["Height"])
        b.link(bump.outputs["Normal"], shader.inputs["Normal"])

    assigned = None
    if target is not None:
        if target.material_slots:
            target.material_slots[0].material = material
        else:
            target.data.materials.append(material)
        assigned = target.name
    notes = ["Bake base color, roughness and normal (bake-maps) before exporting to a game engine"]
    if b.attributes:
        notes.append(f"Masks read mesh attributes {', '.join(sorted(b.attributes))}; missing ones read as 0")
    return {
        "material": material.name,
        "nodes": len(material.node_tree.nodes),
        "layers": summary,
        "attributes": sorted(b.attributes),
        "engine_notes": notes,
        "assigned": assigned,
    }


try:
    __result__ = build(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
