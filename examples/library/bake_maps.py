"""Bake normal, AO, base color and roughness maps onto a low-poly mesh's UVs with Cycles.

Args:
    low (str): Target mesh with a UV map; receives the maps.
    high (list[str]): Source meshes whose detail is baked, 1 to 16. Empty bakes the low mesh onto
        itself (useful for AO).
    maps (list[str]): Any of normal, ao, base_color and roughness. Default: ["normal", "ao"]
    output_dir (str): Folder for the images; must be inside the configured output roots.
    resolution (int): Square image size, 64 to 4096. Default: 1024
    margin (int): Pixels of padding past island edges, 0 to 64. Default: 16
    cage_extrusion (float): How far rays start outside the low mesh, in object units. Default: 0.02
    max_ray_distance (float): Longest ray from the cage; 0 means unlimited. Default: 0
    normal_space (str): tangent (for game engines) or object. Default: tangent
    samples (int): Cycles samples for AO, 1 to 1024. Default: 32
    bit_depth (int): 8 or 16 bits per channel PNG. Default: 16
    uv_map (str): UV map to bake into. Default: the active one

Result:
    low, high, maps (each with type, path, color_space, resolution, seconds), settings and notes.

base_color and roughness come from the materials of the high meshes (or of the low mesh when
high is empty), which turns procedural and layered materials into textures; metallic has no
bake pass, so set it in the engine or bake it by routing it to emission yourself.

Files are named "<low>_<map>.png" with the low object's name made filesystem-safe; existing files
are overwritten. base_color is sRGB color; the other maps are data: load them as Non-Color, and use the tangent-space
normal map with the same UV map and tangents the engine will compute (MikkTSpace in Blender,
Unity, Unreal and Godot). Normals are in OpenGL convention (Y+); Unreal and DirectX tools want the
green channel flipped. Baking needs Cycles; GPU is not chosen here, so it runs on the CPU.

The render engine and samples, the bake settings, the selection and active object, and the low
mesh's materials are restored afterwards, also on failure: a temporary material or image node is
added only while baking. Run large bakes with blender_recipe_run(background=true) and poll
blender_job_status. Images are removed from the file after saving.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math
import os
import re
import time

import bpy

MAP_TYPES = {"normal": "NORMAL", "ao": "AO", "base_color": "DIFFUSE", "roughness": "ROUGHNESS"}
COLOR_MAPS = {"base_color"}  # stored as sRGB color; the others are data


def mesh_object(name, label):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"{label} '{name}' is not a mesh object")
    if obj.mode != "OBJECT":
        raise ValueError(f"{label} '{name}' must be in Object Mode")
    if bpy.context.view_layer.objects.get(obj.name) != obj:
        raise ValueError(f"{label} '{name}' is not in the current view layer")
    if obj.hide_get() or obj.hide_render:
        raise ValueError(f"{label} '{name}' is hidden; baking skips hidden objects")
    return obj


def integer(params, key, default, low, high):
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} must be an integer from {low} to {high}")
    return value


def number(params, key, default, low, high):
    value = params.get(key, default)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{key} must be between {low} and {high}")
    return float(value)


def save_data(scene, image, path, bit_depth, color):
    """Write data pixels as they are, and color with only the sRGB transfer: no look or exposure."""
    output = scene.render.image_settings
    view = scene.view_settings
    saved = (
        output.file_format,
        output.color_depth,
        output.color_mode,
        view.view_transform,
        view.look,
        view.exposure,
        view.gamma,
    )
    try:
        output.file_format = "PNG"
        output.color_depth = str(bit_depth)
        output.color_mode = "RGB"
        view.view_transform = "Standard" if color else "Raw"
        view.look = "None"
        view.exposure, view.gamma = 0.0, 1.0
        image.save_render(path, scene=scene)
    finally:
        output.file_format, output.color_depth, output.color_mode = saved[:3]
        view.view_transform, view.look, view.exposure, view.gamma = saved[3:]


def bake(params):
    resolve = globals().get("mcp_output_path")
    if resolve is None:
        raise ValueError("This Blender add-on is too old to check output paths; update it to bake")
    low = mesh_object(params["low"], "low")
    high_names = params.get("high") or []
    if len(high_names) > 16 or len(set(high_names)) != len(high_names):
        raise ValueError("high must list up to 16 different objects")
    high = [mesh_object(name, "high") for name in high_names]
    if low in high:
        raise ValueError("low must not also be in high")
    maps = params.get("maps") or ["normal", "ao"]
    if not maps or len(set(maps)) != len(maps) or any(m not in MAP_TYPES for m in maps):
        raise ValueError(f"maps must list each of {', '.join(MAP_TYPES)} at most once")
    resolution = integer(params, "resolution", 1024, 64, 4096)
    margin = integer(params, "margin", 16, 0, 64)
    samples = integer(params, "samples", 32, 1, 1024)
    bit_depth = integer(params, "bit_depth", 16, 8, 16)
    if bit_depth not in (8, 16):
        raise ValueError("bit_depth must be 8 or 16")
    cage = number(params, "cage_extrusion", 0.02, 0, 100)
    distance = number(params, "max_ray_distance", 0.0, 0, 1000)
    space = params.get("normal_space", "tangent")
    if space not in ("tangent", "object"):
        raise ValueError("normal_space must be tangent or object")
    uv_map = params.get("uv_map") or (low.data.uv_layers.active.name if low.data.uv_layers.active else None)
    if uv_map is None or low.data.uv_layers.get(uv_map) is None:
        raise ValueError(f"low '{low.name}' has no UV map{f' {uv_map!r}' if uv_map else ''}; unwrap it first")
    if not isinstance(params.get("output_dir"), str) or not params["output_dir"]:
        raise ValueError("output_dir is required")
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", low.name).strip("._") or "baked"
    try:
        paths = {kind: resolve(os.path.join(params["output_dir"], f"{stem}_{kind}.png")) for kind in maps}
    except (PermissionError, OSError, ValueError) as error:
        raise ValueError(f"output_dir is not allowed: {error}") from None

    scene = bpy.context.scene
    view_layer = bpy.context.view_layer
    settings = scene.render.bake
    saved_scene = {"engine": scene.render.engine}
    saved_cycles = {key: getattr(scene.cycles, key) for key in ("samples", "device", "use_denoising")}
    bake_keys = (
        "use_selected_to_active",
        "cage_extrusion",
        "max_ray_distance",
        "normal_space",
        "margin",
        "use_clear",
        "target",
    )
    saved_bake = {key: getattr(settings, key) for key in bake_keys if hasattr(settings, key)}
    saved_active = view_layer.objects.active
    saved_selection = [o for o in view_layer.objects if o.select_get()]
    saved_uv = low.data.uv_layers.active.name
    temporary_material = None
    added_nodes = []
    images = []
    results = []
    cancel = globals().get("__cancel_event__")
    try:
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = samples
        scene.cycles.use_denoising = False
        settings.use_selected_to_active = bool(high)
        settings.cage_extrusion = cage
        settings.max_ray_distance = distance
        settings.normal_space = space.upper()
        settings.margin = margin
        settings.use_clear = True
        if hasattr(settings, "target"):
            settings.target = "IMAGE_TEXTURES"
        low.data.uv_layers.active = low.data.uv_layers[uv_map]

        if not any(slot.material for slot in low.material_slots):
            temporary_material = bpy.data.materials.new("mcp-bake-target")
            temporary_material.use_nodes = True
            low.data.materials.append(temporary_material)
        materials = {slot.material for slot in low.material_slots if slot.material}
        for material in materials:
            if material.library:
                raise ValueError(f"Material '{material.name}' is linked and cannot hold the bake target node")
            if not material.use_nodes:
                raise ValueError(f"Material '{material.name}' does not use nodes; enable them to bake")

        for other in saved_selection:
            other.select_set(False)
        for obj in high:
            obj.select_set(True)
        low.select_set(True)
        view_layer.objects.active = low

        for kind in maps:
            if cancel is not None and cancel.is_set():
                raise ValueError("Cancelled before baking " + kind)
            image = bpy.data.images.new(
                f"mcp-bake-{kind}", resolution, resolution, alpha=False, float_buffer=bit_depth == 16
            )
            images.append(image)
            image.colorspace_settings.name = "sRGB" if kind in COLOR_MAPS else "Non-Color"
            image.generated_color = (0.5, 0.5, 1.0, 1.0) if kind == "normal" else (1.0, 1.0, 1.0, 1.0)
            for material in materials:
                tree = material.node_tree
                node = tree.nodes.new("ShaderNodeTexImage")
                node.image = image
                node.name = node.label = "mcp-bake-target"
                tree.nodes.active = node
                added_nodes.append((tree, node))
            started = time.monotonic()
            try:
                bpy.ops.object.bake(
                    type=MAP_TYPES[kind],
                    use_selected_to_active=bool(high),
                    cage_extrusion=cage,
                    max_ray_distance=distance,
                    normal_space=space.upper(),
                    margin=margin,
                    use_clear=True,
                    **({"pass_filter": {"COLOR"}} if kind == "base_color" else {}),
                )
            except RuntimeError as error:
                raise ValueError(f"Blender could not bake {kind}: {str(error).strip()[:200]}") from None
            save_data(scene, image, paths[kind], bit_depth, kind in COLOR_MAPS)
            results.append(
                {
                    "type": kind,
                    "path": paths[kind],
                    "color_space": "sRGB" if kind in COLOR_MAPS else "Non-Color",
                    "resolution": [resolution, resolution],
                    "seconds": round(time.monotonic() - started, 2),
                }
            )
            for tree, node in added_nodes:
                tree.nodes.remove(node)
            added_nodes.clear()
    finally:
        for tree, node in added_nodes:
            tree.nodes.remove(node)
        for image in images:
            bpy.data.images.remove(image)
        if temporary_material is not None:
            index = low.data.materials.find(temporary_material.name)
            if index >= 0:
                low.data.materials.pop(index=index)
            bpy.data.materials.remove(temporary_material)
        low.data.uv_layers.active = low.data.uv_layers[saved_uv]
        scene.render.engine = saved_scene["engine"]
        for key, value in saved_cycles.items():
            setattr(scene.cycles, key, value)
        for key, value in saved_bake.items():
            setattr(settings, key, value)
        for obj in view_layer.objects:
            obj.select_set(obj in saved_selection)
        view_layer.objects.active = saved_active

    notes = []
    if not high:
        notes.append("No high-poly source: the normal map holds only the low mesh's own shading")
    if "normal" in maps:
        notes.append("Normal map is OpenGL (Y+); flip green for DirectX/Unreal")
    return {
        "low": low.name,
        "high": [obj.name for obj in high],
        "maps": results,
        "settings": {
            "uv_map": uv_map,
            "cage_extrusion": cage,
            "max_ray_distance": distance,
            "normal_space": space,
            "margin": margin,
            "samples": samples,
            "bit_depth": bit_depth,
            "engine": "CYCLES",
            "device": "CPU",
        },
        "notes": notes,
    }


try:
    __result__ = bake(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
