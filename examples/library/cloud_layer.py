"""Make a bounded layer of clouds: a volume in a finite box, or a cheap alpha sheet.

Both modes use one density model: seeded noise cut at a threshold that sets how much of the layer is cloud, a vertical
profile with a flat base and a rounded top, and a fade toward the edge of the box so clouds never end in a straight
cut. The volume is confined to its box, so nothing outside the box is ever absorbed, unlike a world volume.

Args:
    name (str): Object and material name; neither may exist. Default: Clouds
    location (list[float]): Middle of the layer at its base: x, y and the altitude of the base. Default: [0, 0, 600]
    size (list[float]): [x, y] of the layer in metres, 100 to 20000 each. Default: [3000, 3000]
    thickness (float): Height of the volume box, 20 to 3000 m; the sheet ignores it. Default: 250
    mode (str): volume (Cycles, lit and shadowed physically) or sheet (one plane; fast, works in EEVEE). Default: volume
    coverage (float): Share of the layer that is cloud, 0.02 to 0.98. Default: 0.45
    density (float): Volume extinction in the core, per metre, 0.002 to 1; 0.05 is a dense cumulus. Default: 0.05
    opacity (float): Sheet opacity, 0.05 to 1. Default: 0.9
    feature_size (float): Width of one cloud puff in metres, 20 to 5000. Default: 400
    softness (float): 0 hard edges, 1 wispy. Default: 0.5
    seed (int): Fixes the cloud pattern. Default: 0
    volume_bounces (int): Cycles volume bounces for the scene, 0 to 12. A cloud needs several to light up: with none
        it renders almost black. The scene value is raised to this, never lowered; 0 leaves it alone. Default: 3

Result:
    name, mode, material, bounds (world min and max), size, thickness, coverage, optical_depth (through the core),
    seed, volume_bounces (the scene's value now, and whether it was raised), engine_notes and notes.

Volumes cost render time in proportion to their thickness and bounce count (3 bounces about doubles a render),
and get slow quickly for thick layers seen from below: start with a small render. EEVEE renders volumes in a limited way; use sheet mode there, or a
cloudy HDRI for the lightest option (blender_world_set mode environment). This is a stylised cloud, not weather.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import contextlib
import math

import bpy


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def numbers(value, label, count, low, high):
    if not isinstance(value, (list, tuple)) or len(value) != count:
        raise ValueError(f"{label} must be {count} numbers")
    return [number(item, label, low, high) for item in value]


class Graph:
    def __init__(self, material):
        self.tree = material.node_tree
        self.tree.nodes.clear()
        self.nodes, self.links = self.tree.nodes, self.tree.links
        self.count = 0
        self.position = self.node("ShaderNodeTexCoord").outputs["Object"]

    def node(self, kind, **settings):
        made = self.nodes.new(kind)
        made.location = (-1400 + (self.count % 8) * 200, -(self.count // 8) * 260)
        self.count += 1
        for key, value in settings.items():
            setattr(made, key, value)
        return made

    def put(self, node, name, value):
        if isinstance(value, (int, float, tuple)):
            node.inputs[name].default_value = value
        else:
            self.links.new(value, node.inputs[name])

    def math(self, operation, a, b=None, c=None, clamp=False):
        made = self.node("ShaderNodeMath", operation=operation, use_clamp=clamp)
        for index, value in enumerate((a, b, c)):
            if value is None:
                continue
            if isinstance(value, (int, float)):
                made.inputs[index].default_value = value
            else:
                self.links.new(value, made.inputs[index])
        return made.outputs["Value"]

    def remap(self, value, low, high, to_low=0.0, to_high=1.0):
        made = self.node("ShaderNodeMapRange", clamp=True, interpolation_type="SMOOTHSTEP")
        for key, item in (("From Min", low), ("From Max", high), ("To Min", to_low), ("To Max", to_high)):
            made.inputs[key].default_value = item
        self.put(made, "Value", value)
        return made.outputs["Result"]

    def noise(self, feature, seed, detail=5.0, salt=0.0):
        mapping = self.node("ShaderNodeMapping")
        mapping.inputs["Location"].default_value = (seed * 37.17 + salt, seed * 61.39 + salt * 1.7, seed * 13.73)
        mapping.inputs["Scale"].default_value = [1.0 / feature] * 3
        self.links.new(self.position, mapping.inputs["Vector"])
        made = self.node("ShaderNodeTexNoise", noise_dimensions="3D")
        made.inputs["Detail"].default_value = detail
        made.inputs["Roughness"].default_value = 0.55
        self.links.new(mapping.outputs["Vector"], made.inputs["Vector"])
        return made.outputs["Fac"]

    def axis(self, name):
        split = self.node("ShaderNodeSeparateXYZ")
        self.links.new(self.position, split.inputs["Vector"])
        return split.outputs[name]


def cloud_mask(graph, size, thickness, coverage, softness, feature, seed, flat):
    """Density from 0 to 1: noise above a threshold, a flat base and round top, and a fade at the box edge."""
    threshold = 0.5 + 0.28 * (0.5 - coverage)
    width = 0.02 + 0.09 * softness
    body = graph.remap(graph.noise(feature, seed), threshold - width, threshold + width)
    erosion = graph.math("MULTIPLY_ADD", graph.noise(feature / 5.0, seed, 4.0, 11.0), 0.8, 0.6)
    mask = graph.math("MULTIPLY", body, erosion)
    if not flat:
        height = graph.math("DIVIDE", graph.axis("Z"), thickness)
        base = graph.remap(height, 0.0, 0.22)
        top = graph.remap(height, 0.5, 1.0, 1.0, 0.0)
        mask = graph.math("MULTIPLY", mask, graph.math("MULTIPLY", base, top))
    across = graph.math("DIVIDE", graph.math("ABSOLUTE", graph.axis("X")), size[0] / 2)
    along = graph.math("DIVIDE", graph.math("ABSOLUTE", graph.axis("Y")), size[1] / 2)
    edge = graph.remap(graph.math("MAXIMUM", across, along), 0.55, 1.0, 1.0, 0.0)
    return graph.math("MULTIPLY", mask, edge, clamp=True)


def volume_material(name, size, thickness, coverage, density, softness, feature, seed):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    graph = Graph(material)
    mask = cloud_mask(graph, size, thickness, coverage, softness, feature, seed, flat=False)
    scatter = graph.node("ShaderNodeVolumePrincipled")
    scatter.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    scatter.inputs["Anisotropy"].default_value = 0.3
    graph.put(scatter, "Density", graph.math("MULTIPLY", mask, density))
    output = graph.node("ShaderNodeOutputMaterial")
    graph.links.new(scatter.outputs["Volume"], output.inputs["Volume"])
    return material


def sheet_material(name, size, coverage, opacity, softness, feature, seed):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    for setting in ("blend_method", "shadow_method"):
        with contextlib.suppress(AttributeError, TypeError):  # Blender 4.2 and later dither alpha without a setting
            setattr(material, setting, "HASHED")
    graph = Graph(material)
    mask = cloud_mask(graph, size, 1.0, coverage, softness, feature, seed, flat=True)
    shade = graph.remap(graph.noise(feature / 3.0, seed, 3.0, 5.0), 0.3, 0.7, 0.72, 1.0)
    light = graph.node("ShaderNodeBsdfDiffuse")
    through = graph.node("ShaderNodeBsdfTranslucent")  # lit from the far side too, as a thin cloud is from below
    tinted = graph.node("ShaderNodeMix", data_type="RGBA", blend_type="MULTIPLY")
    tinted.inputs[0].default_value = 1.0
    tinted.inputs[6].default_value = (1.0, 1.0, 1.0, 1.0)
    graph.links.new(shade, tinted.inputs[7])
    graph.links.new(tinted.outputs[2], light.inputs["Color"])
    graph.links.new(tinted.outputs[2], through.inputs["Color"])
    both = graph.node("ShaderNodeMixShader")
    both.inputs[0].default_value = 0.5
    graph.links.new(light.outputs["BSDF"], both.inputs[1])
    graph.links.new(through.outputs["BSDF"], both.inputs[2])
    transparent = graph.node("ShaderNodeBsdfTransparent")
    blend = graph.node("ShaderNodeMixShader")
    graph.links.new(graph.math("MULTIPLY", mask, opacity, clamp=True), blend.inputs[0])
    graph.links.new(transparent.outputs["BSDF"], blend.inputs[1])
    graph.links.new(both.outputs["Shader"], blend.inputs[2])
    output = graph.node("ShaderNodeOutputMaterial")
    graph.links.new(blend.outputs["Shader"], output.inputs["Surface"])
    return material


def clouds(params):
    name = params.get("name") or "Clouds"
    if name in bpy.data.objects or name in bpy.data.materials:
        raise ValueError(f"An object or material named '{name}' already exists; choose another name")
    mode = params.get("mode", "volume")
    if mode not in ("volume", "sheet"):
        raise ValueError("mode must be volume or sheet")
    location = numbers(params.get("location", [0, 0, 600]), "location", 3, -1e6, 1e6)
    size = numbers(params.get("size", [3000, 3000]), "size", 2, 100, 20000)
    thickness = number(params.get("thickness", 250), "thickness", 20, 3000)
    coverage = number(params.get("coverage", 0.45), "coverage", 0.02, 0.98)
    density = number(params.get("density", 0.05), "density", 0.002, 1)
    opacity = number(params.get("opacity", 0.9), "opacity", 0.05, 1)
    feature = number(params.get("feature_size", 400), "feature_size", 20, 5000)
    softness = number(params.get("softness", 0.5), "softness", 0, 1)
    seed = number(params.get("seed", 0), "seed", -1_000_000, 1_000_000)
    bounces = number(params.get("volume_bounces", 3), "volume_bounces", 0, 12)
    if seed != int(seed) or bounces != int(bounces):
        raise ValueError("seed and volume_bounces must be whole numbers")
    seed, bounces = int(seed), int(bounces)

    height = thickness if mode == "volume" else 0.0
    half = (size[0] / 2, size[1] / 2)
    mesh = bpy.data.meshes.new(name)
    if mode == "volume":
        vertices = [(x, y, z) for x in (-half[0], half[0]) for y in (-half[1], half[1]) for z in (0.0, height)]
        faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        material = volume_material(name, size, thickness, coverage, density, softness, feature, seed)
    else:
        vertices = [
            (-half[0], -half[1], 0.0),
            (half[0], -half[1], 0.0),
            (half[0], half[1], 0.0),
            (-half[0], half[1], 0.0),
        ]
        faces = [(0, 1, 2, 3)]
        material = sheet_material(name, size, coverage, opacity, softness, feature, seed)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    try:
        bpy.context.scene.collection.objects.link(obj)
        obj.location = location
        if mode == "volume":
            obj.display_type = "BOUNDS"  # a box in the viewport; the volume still renders
        obj["mcp_clouds"] = {"mode": mode, "coverage": coverage, "seed": seed}
        bpy.context.view_layer.update()
        cycles = getattr(bpy.context.scene, "cycles", None)
        before = getattr(cycles, "volume_bounces", None)
        raised = mode == "volume" and before is not None and 0 < bounces > before
        if raised:
            cycles.volume_bounces = bounces
    except Exception:
        bpy.data.objects.remove(obj)
        bpy.data.meshes.remove(mesh)
        bpy.data.materials.remove(material)
        raise
    low = [location[0] - half[0], location[1] - half[1], location[2]]
    high = [location[0] + half[0], location[1] + half[1], location[2] + height]
    return {
        "name": obj.name,
        "mode": mode,
        "material": material.name,
        "bounds": {"min": low, "max": high},
        "size": size,
        "thickness": height,
        "coverage": coverage,
        "optical_depth": round(density * thickness * 0.5, 3) if mode == "volume" else None,
        "seed": seed,
        "volume_bounces": {"now": before if not raised else bounces, "raised": raised},
        "engine_notes": [
            "Volume mode needs Cycles; in EEVEE use sheet mode or a cloudy HDRI",
            "Cycles renders a volume slowly when it is thick and seen from below: test with a small render",
        ],
        "notes": [
            "The volume stops at its box, so it never absorbs light elsewhere in the scene",
            "Place the layer above the camera and the tallest object; set the camera's clip end to reach it",
        ],
    }


try:
    __result__ = clouds(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
