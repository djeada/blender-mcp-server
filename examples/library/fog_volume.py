"""Add bounded fog or haze: a box with a volume shader that thins with height and can be patchy.

A box is used instead of a world volume, which is unbounded and in Cycles blocks all sun and sky light.

Args:
    name (str): Object and material name. Default: Fog
    location (list[float]): Centre of the box's floor. Default: [0, 0, 0]
    size (list[float]): Width, depth and height in metres. Default: [60, 80, 14]
    density (float): Density at the floor, per metre. Haze 0.005, fog 0.02, thick fog 0.08. Default: 0.015
    color (list[float]): Scattering color. Default: [0.8, 0.84, 0.9]
    anisotropy (float): -0.9 to 0.9; positive makes halos around lamps seen against the view. Default: 0.35
    height_falloff (float): 0 keeps an even density, 1 fades to nothing at the top. Default: 0.7
    patchiness (float): 0 is uniform, 1 has clear gaps. Default: 0.3
    patch_size (float): Size of the patches in metres. Default: 8
    seed (int): Moves the patches. Default: 0

Result:
    name, material, size, density, nodes (shader node names to tune with blender_shader_graph_edit) and notes.

Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy


def number(params, key, default, low, high):
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{key} must be a number from {low} to {high}")
    return float(value)


def triple(params, key, default, low, high):
    value = params.get(key, default)
    if len(value) != 3 or not all(math.isfinite(item) and low <= item <= high for item in value):
        raise ValueError(f"{key} must be three numbers from {low} to {high}")
    return [float(item) for item in value]


def fog_material(name, color, density, anisotropy, falloff, patchiness, patch_size, height, seed):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()

    def add(kind, label, x, y=0):
        node = tree.nodes.new(kind)
        node.name = node.label = label
        node.location = (x, y)
        return node

    def math_node(label, operation, x, y, first=None, second=None):
        node = add("ShaderNodeMath", label, x, y)
        node.operation = operation
        for socket, value in zip(node.inputs, (first, second), strict=False):
            if isinstance(value, (int, float)):
                socket.default_value = value
            elif value is not None:
                tree.links.new(value, socket)
        return node.outputs[0]

    coordinates = add("ShaderNodeTexCoord", "Coordinates", -1200)
    split = add("ShaderNodeSeparateXYZ", "Height", -1000, 200)
    tree.links.new(coordinates.outputs["Object"], split.inputs[0])
    # Object coordinates are metres above the floor, because the mesh is built at its real size.
    relative = math_node("Relative height", "DIVIDE", -800, 200, split.outputs["Z"], height)
    fade = math_node("Height fade", "MULTIPLY", -600, 200, relative, falloff)
    profile = math_node("Height profile", "SUBTRACT", -400, 200, 1.0, fade)
    profile = math_node("Soft profile", "MULTIPLY", -200, 200, profile, profile)

    mapping = add("ShaderNodeMapping", "Patch offset", -1000, -200)
    mapping.inputs["Location"].default_value = (seed * 17.3 % 100, seed * 31.7 % 100, 0)
    tree.links.new(coordinates.outputs["Object"], mapping.inputs["Vector"])
    noise = add("ShaderNodeTexNoise", "Patches", -800, -200)
    noise.inputs["Scale"].default_value = 1.0 / patch_size
    noise.inputs["Detail"].default_value = 3.0
    tree.links.new(mapping.outputs["Vector"], noise.inputs["Vector"])
    # Noise clusters around 0.5; stretch that range so patchiness has a visible effect.
    stretched = add("ShaderNodeMapRange", "Patch contrast", -600, -200)
    stretched.inputs["From Min"].default_value = 0.35
    stretched.inputs["From Max"].default_value = 0.65
    stretched.inputs["To Min"].default_value = 1.0 - patchiness
    stretched.inputs["To Max"].default_value = 1.0 + patchiness
    tree.links.new(noise.outputs["Fac"], stretched.inputs["Value"])

    shaped = math_node("Shaped", "MULTIPLY", -200, 0, profile, stretched.outputs["Result"])
    amount = math_node("Density", "MULTIPLY", 0, 0, shaped, density)
    volume = add("ShaderNodeVolumePrincipled", "Fog", 200)
    volume.inputs["Color"].default_value = (*color, 1.0)
    volume.inputs["Anisotropy"].default_value = anisotropy
    tree.links.new(amount, volume.inputs["Density"])
    output = add("ShaderNodeOutputMaterial", "Output", 500)
    tree.links.new(volume.outputs[0], output.inputs["Volume"])
    return material


def fog_volume(params):
    name = params.get("name") or "Fog"
    if bpy.data.objects.get(name) is not None:
        raise ValueError(f"An object named '{name}' already exists")
    location = triple(params, "location", [0, 0, 0], -1e5, 1e5)
    size = triple(params, "size", [60, 80, 14], 0.1, 5000)
    color = triple(params, "color", [0.8, 0.84, 0.9], 0, 1)
    density = number(params, "density", 0.015, 0.00001, 5)
    anisotropy = number(params, "anisotropy", 0.35, -0.9, 0.9)
    falloff = number(params, "height_falloff", 0.7, 0, 1)
    patchiness = number(params, "patchiness", 0.3, 0, 1)
    patch_size = number(params, "patch_size", 8, 0.1, 1000)
    seed = int(number(params, "seed", 0, -1_000_000, 1_000_000))

    x, y, z = size[0] / 2, size[1] / 2, size[2]
    vertices = [(sx * x, sy * y, sz) for sx in (-1, 1) for sy in (-1, 1) for sz in (0, z)]
    faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    material = fog_material(name, color, density, anisotropy, falloff, patchiness, patch_size, z, seed)
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = location
    obj.display_type = "WIRE"  # so it does not hide the scene in the viewport

    scene = bpy.context.scene
    notes = [
        "Lamps and sun show shafts and halos inside the box; keep the camera inside it or looking through it",
        "In Cycles, noise in fog needs more samples and denoising",
    ]
    eevee = scene.eevee
    far = math.hypot(size[0], size[1])
    if hasattr(eevee, "volumetric_end") and eevee.volumetric_end < far:
        eevee.volumetric_end = round(far, 1)
        notes.append(f"Raised EEVEE's volumetric end distance to {round(far, 1)} m")
    return {
        "name": obj.name,
        "material": material.name,
        "size": size,
        "density": density,
        "nodes": ["Fog", "Density", "Patches", "Height fade"],
        "notes": notes,
    }


try:
    __result__ = fog_volume(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
