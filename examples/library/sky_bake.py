"""Render the sky, and cloud objects you name, once to an equirectangular picture and show that to the camera.

In an animation, volume clouds are re-rendered in every frame. Baking renders them once from one point, saves the
picture, and sets it as what camera rays see, while lighting keeps using the live sky: light, shadows and the sun do
not change. The picture is the world as seen from `position`, so it is right for a camera that stays near that point
(moving a few metres is invisible against clouds hundreds of metres away; flying a kilometre is not).

Args:
    path (str): Where to save the picture: .exr (full light range, recommended) or .hdr. A // path is relative to the
        saved project. Required. A picture already there is replaced only if this recipe made it and on_exists is replace
    resolution (int): Width in pixels, 256 to 8192; the height is half. Default: 4096
    samples (int): Cycles samples per pixel, 1 to 4096. Default: 32
    position (list[float]): The point to render from. Default: where the scene camera is
    objects (list[str]): Objects to include, such as cloud boxes (and a light, if they need one): only these and the
        world are in the picture. Default: none, the world alone
    rotation (float): Degrees to turn the picture about Z when it is used, -360 to 360. Default: 0
    apply (bool): Use the picture as the camera background of the scene's world. Default: true
    denoise (bool): Denoise the bake. Default: true
    memory_budget_mb (int): Refuse to start if the estimated memory for the bake is over this. Default: no limit
    on_exists (str): error, or replace: overwrite this recipe's earlier picture and replace its backdrop. Default: error

Result:
    path, resolution, samples, position, objects, seconds (render time), bytes (file size), estimate_mb, applied
    (world, image, rotation, replaced) or null, and notes. Light and shadows are unchanged, because only camera rays
    see the picture. Reflections in glossy surfaces such as water keep seeing the live sky, without baked clouds.
    Run it again after changing the sky or the clouds. Invalid input returns {"recipe_error": reason} and changes
    nothing; a refused memory budget also returns resource_limit with the estimate.
"""

import contextlib
import math
import os
import time

import bpy
import mathutils

MB = 1024 * 1024
BYTES_PER_PIXEL = 64 + 48  # Cycles buffers, then the denoiser's copies
SHARED = (
    "max_bounces",
    "diffuse_bounces",
    "glossy_bounces",
    "transmission_bounces",
    "volume_bounces",
    "transparent_max_bounces",
    "volume_step_rate",
    "volume_max_steps",
    "sample_clamp_direct",
    "sample_clamp_indirect",
    "device",
)
ROLES = ("camera", "camera-coordinates", "camera-mapping", "camera-environment", "light-path", "mix")
TAG = "mcp_world_role"  # the property blender_world_set uses, so it can edit or remove this backdrop
RECORD = "mcp_sky_bake"  # on the world: what this recipe made


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def whole(value, label, low, high):
    value = number(value, label, low, high)
    if value != int(value):
        raise ValueError(f"{label} must be a whole number")
    return int(value)


def read_arguments(scene, args):
    path = args.get("path")
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path is required: where to save the picture, ending in .exr or .hdr")
    absolute = os.path.normpath(bpy.path.abspath(path))
    if not absolute.lower().endswith((".exr", ".hdr")):
        raise ValueError("path must end in .exr or .hdr")
    if path.startswith("//") and not bpy.data.filepath:
        raise ValueError("A // path needs a saved project; save it first or give a full path")
    if "mcp_output_path" in globals():
        absolute = mcp_output_path(absolute, create_dirs=False)
    on_exists = args.get("on_exists", "error")
    if on_exists not in ("error", "replace"):
        raise ValueError("on_exists must be one of error, replace")
    position = args.get("position")
    if position is None:
        if scene.camera is None:
            raise ValueError("The scene has no camera; give 'position'")
        position = list(scene.camera.matrix_world.translation)
    elif not isinstance(position, (list, tuple)) or len(position) != 3:
        raise ValueError("position must be 3 numbers")
    position = [number(value, "position", -1e6, 1e6) for value in position]
    names = args.get("objects", [])
    if not isinstance(names, (list, tuple)) or len(names) > 50 or not all(isinstance(n, str) for n in names):
        raise ValueError("objects must list at most 50 object names")
    missing = [name for name in names if name not in bpy.data.objects]
    if missing:
        raise ValueError(f"No object named {', '.join(repr(name) for name in missing[:5])}")
    chosen = [bpy.data.objects[name] for name in dict.fromkeys(names)]
    if any(obj.type == "CAMERA" for obj in chosen):
        raise ValueError("objects cannot include a camera")
    return {
        "path": absolute,
        "given_path": path,
        "on_exists": on_exists,
        "width": whole(args.get("resolution", 4096), "resolution", 256, 8192),
        "samples": whole(args.get("samples", 32), "samples", 1, 4096),
        "position": position,
        "objects": chosen,
        "rotation": number(args.get("rotation", 0.0), "rotation", -360, 360),
        "apply": bool(args.get("apply", True)),
        "denoise": bool(args.get("denoise", True)),
        "budget": args.get("memory_budget_mb"),
    }


def estimate_mb(width, height, denoise):
    return round(width * height * (BYTES_PER_PIXEL if denoise else 64) / MB, 1)


def check_file(wanted, world):
    """An existing picture is replaced only when this recipe made it, and only when asked."""
    if not os.path.exists(wanted["path"]):
        return
    ours = world is not None and (world.get(RECORD) or {}).get("path") == wanted["path"]
    if not ours:
        raise ValueError(
            f"A file already exists at {wanted['given_path']} that this recipe did not make; choose another path"
        )
    if wanted["on_exists"] != "replace":
        raise ValueError(f"{wanted['given_path']} is an earlier sky-bake; pass on_exists replace to bake again")


def neutralise_camera_rays(tree):
    """In a copy of the world, make 'Is Camera Ray' false, so the bake sees the live sky and not an earlier backdrop."""
    for node in list(tree.nodes):
        if node.type != "LIGHT_PATH":
            continue
        for link in list(node.outputs["Is Camera Ray"].links):
            target = link.to_socket
            tree.links.remove(link)
            zero = tree.nodes.new("ShaderNodeValue")
            zero.outputs[0].default_value = 0.0
            tree.links.new(zero.outputs[0], target)


def reach_of(position, objects):
    """How far from the point the farthest corner of the baked objects is, in metres."""
    point = mathutils.Vector(position)
    return (
        max(
            ((obj.matrix_world @ mathutils.Vector(corner)) - point).length
            for obj in objects
            for corner in obj.bound_box
        )
        if objects
        else 0.0
    )


def panoramic_camera(position, reach):
    data = bpy.data.cameras.new("mcp_sky_bake")
    data.type = "PANO"
    # Clouds are kilometres away and Blender's default clip end is 100 m, which would cut them out of the picture.
    data.clip_start = 0.01
    data.clip_end = min(1_000_000.0, max(1000.0, reach * 1.1 + 10.0))
    target = data if hasattr(data, "panorama_type") else data.cycles  # moved to the camera in Blender 4
    target.panorama_type = "EQUIRECTANGULAR"
    for attribute, value in (
        ("latitude_min", -math.pi / 2),
        ("latitude_max", math.pi / 2),
        ("longitude_min", -math.pi),
        ("longitude_max", math.pi),
    ):
        setattr(data if hasattr(data, attribute) else data.cycles, attribute, value)
    camera = bpy.data.objects.new("mcp_sky_bake", data)
    camera.location = position
    # This turn makes the picture line up with how an Environment Texture maps directions.
    camera.rotation_euler = (math.radians(90), 0.0, math.radians(270))
    return camera


def bake(scene, wanted, width, height):
    """Render the world and chosen objects from the point into the file. Returns the seconds it took."""
    temp = bpy.data.scenes.new("mcp_sky_bake")
    world = scene.world.copy()
    camera = None
    try:
        if world.node_tree is not None:
            neutralise_camera_rays(world.node_tree)
        temp.world = world
        temp.render.engine = "CYCLES"
        for name in SHARED:
            if hasattr(scene.cycles, name) and hasattr(temp.cycles, name):
                setattr(temp.cycles, name, getattr(scene.cycles, name))
        temp.cycles.samples = wanted["samples"]
        temp.cycles.use_denoising = wanted["denoise"]
        render = temp.render
        render.resolution_x, render.resolution_y, render.resolution_percentage = width, height, 100
        render.film_transparent = False
        render.use_file_extension = True
        settings = render.image_settings
        if wanted["path"].lower().endswith(".exr"):
            settings.file_format, settings.color_depth, settings.color_mode = "OPEN_EXR", "16", "RGB"
            with contextlib.suppress(TypeError):
                settings.exr_codec = "ZIP"
        else:
            settings.file_format, settings.color_mode = "HDR", "RGB"
        render.filepath = wanted["path"]
        temp.frame_current = scene.frame_current
        for obj in wanted["objects"]:
            temp.collection.objects.link(obj)
        camera = panoramic_camera(wanted["position"], reach_of(wanted["position"], wanted["objects"]))
        temp.collection.objects.link(camera)
        temp.camera = camera
        os.makedirs(os.path.dirname(wanted["path"]), exist_ok=True)
        started = time.perf_counter()
        if "CANCELLED" in bpy.ops.render.render(write_still=True, scene=temp.name):
            raise RuntimeError("Blender cancelled the bake")
        seconds = time.perf_counter() - started
        if not os.path.isfile(wanted["path"]):
            raise RuntimeError("Blender did not write the picture")
        return seconds
    finally:
        bpy.data.scenes.remove(temp)
        bpy.data.worlds.remove(world)
        if camera is not None:
            data = camera.data
            bpy.data.objects.remove(camera)
            bpy.data.cameras.remove(data)


def upstream(sockets):
    seen, queue = [], [link.from_node for socket in sockets for link in socket.links]
    while queue:
        node = queue.pop()
        if node not in seen:
            seen.append(node)
            queue.extend(link.from_node for socket in node.inputs for link in socket.links)
    return seen


def camera_ray_mix(output):
    """The Mix Shader that shows the camera something else (a plain color or an earlier picture), if the world has one."""
    links = output.inputs["Surface"].links
    node = links[0].from_node if links else None
    if node is None or node.type != "MIX_SHADER" or not node.inputs[0].links:
        return None
    source = node.inputs[0].links[0]
    return node if source.from_node.type == "LIGHT_PATH" and source.from_socket.name == "Is Camera Ray" else None


def show_to_camera(world, path, rotation, replace):
    """Put the picture behind the world's own surface for camera rays. Uses the roles blender_world_set uses."""
    world.use_nodes = True
    tree = world.node_tree
    outputs = [node for node in tree.nodes if node.type == "OUTPUT_WORLD"]
    output = next((node for node in outputs if node.is_active_output), outputs[0] if outputs else None)
    if output is None or not output.inputs["Surface"].links:
        raise ValueError("The world has no surface to put the picture behind; set the sky first")
    earlier = camera_ray_mix(output)
    replaced = False
    if earlier is not None:
        if not replace:
            raise ValueError(
                "The world already shows the camera something else (a camera_background); pass on_exists replace to change it"
            )
        live = earlier.inputs[1].links[0].from_socket
        drop = set(upstream([earlier.inputs[2], earlier.inputs[0]])) - set(upstream([earlier.inputs[1]]))
        drop.discard(live.node)
        for node in drop | {earlier}:
            tree.nodes.remove(node)
        replaced = True
    else:
        live = output.inputs["Surface"].links[0].from_socket

    def add(kind, role, x, y=0.0):
        node = tree.nodes.new(kind)
        node[TAG] = role
        node.name = f"MCP {role}"
        node.location = (output.location[0] + x, output.location[1] + y)
        return node

    picture = bpy.data.images.load(path, check_existing=True)
    picture.reload()  # a bake to the same path must show the new pixels
    if bpy.data.filepath:
        with contextlib.suppress(ValueError):  # another drive on Windows cannot be relative
            picture.filepath = bpy.path.relpath(path)
    camera = add("ShaderNodeBackground", "camera", -400, -300)
    camera.inputs["Strength"].default_value = 1.0
    look = add("ShaderNodeTexCoord", "camera-coordinates", -1200, -300)
    turn = add("ShaderNodeMapping", "camera-mapping", -1000, -300)
    turn.vector_type = "TEXTURE"
    turn.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(rotation))
    texture = add("ShaderNodeTexEnvironment", "camera-environment", -700, -300)
    texture.image = picture
    tree.links.new(look.outputs["Generated"], turn.inputs["Vector"])
    tree.links.new(turn.outputs["Vector"], texture.inputs["Vector"])
    tree.links.new(texture.outputs["Color"], camera.inputs["Color"])
    path_node = add("ShaderNodeLightPath", "light-path", -400, 300)
    mix = add("ShaderNodeMixShader", "mix", -200)
    tree.links.new(path_node.outputs["Is Camera Ray"], mix.inputs[0])
    tree.links.new(live, mix.inputs[1])
    tree.links.new(camera.outputs["Background"], mix.inputs[2])
    tree.links.new(mix.outputs[0], output.inputs["Surface"])
    return {"world": world.name, "image": picture.name, "rotation": rotation, "replaced": replaced}


def left_out_suns(scene, objects):
    """Sun lamps that will not light the baked objects because they were not listed."""
    listed = {obj.name for obj in objects}
    if not objects or all(obj.type == "LIGHT" for obj in objects):
        return []
    return sorted(
        obj.name
        for obj in scene.objects
        if obj.type == "LIGHT" and obj.data.type == "SUN" and not obj.hide_render and obj.name not in listed
    )


def sky_bake(args):
    scene = bpy.context.scene
    wanted = read_arguments(scene, args)
    if scene.world is None:
        raise ValueError("The scene has no world to bake; set the sky first (blender_world_set or sky-weather)")
    if scene.world.library is not None and wanted["apply"]:
        raise ValueError("The world is linked from another file, so a backdrop cannot be set; pass apply false")
    check_file(wanted, scene.world)
    if not hasattr(scene, "cycles"):
        raise ValueError("Baking needs Cycles, which this Blender does not have")
    width = wanted["width"]
    height = width // 2
    if "mcp_check_render" in globals():
        mcp_check_render(width, height, 100)
    needed = estimate_mb(width, height, wanted["denoise"])
    budget = wanted["budget"]
    if budget is not None and needed > number(budget, "memory_budget_mb", 64, 10_000_000):
        raise MemoryError(
            f"A {width}x{height} bake needs about {needed} MB of buffers, over the limit of {budget} MB. "
            "Lower resolution, turn denoise off, or raise memory_budget_mb.",
            {"needed_mb": needed, "resolution": [width, height], "denoise": wanted["denoise"]},
        )
    suns = left_out_suns(scene, wanted["objects"])
    seconds = bake(scene, wanted, width, height)
    applied = None
    if wanted["apply"]:
        applied = show_to_camera(scene.world, wanted["path"], wanted["rotation"], wanted["on_exists"] == "replace")
    scene.world[RECORD] = {
        "path": wanted["path"],
        "resolution": [width, height],
        "position": [round(value, 4) for value in wanted["position"]],
        "objects": [obj.name for obj in wanted["objects"]],
    }
    return {
        "path": wanted["path"],
        "resolution": [width, height],
        "samples": wanted["samples"],
        "position": [round(value, 4) for value in wanted["position"]],
        "objects": [obj.name for obj in wanted["objects"]],
        "seconds": round(seconds, 2),
        "bytes": os.path.getsize(wanted["path"]),
        "estimate_mb": needed,
        "applied": applied,
        "notes": [
            *(
                [
                    f"The sun lamp {', '.join(repr(name) for name in suns)} is not in the bake, so the baked objects are "
                    "lit by the sky alone; if they came out dark, list the lamp in objects and bake again"
                ]
                if suns
                else []
            ),
            "Only camera rays see the picture; light and shadows still come from the live sky",
            "Reflections in glossy surfaces, such as water, keep seeing the live sky without the baked clouds",
            "Bake again after changing the sky or the clouds, or when the camera moves far from the point",
        ],
    }


try:
    __result__ = sky_bake(globals().get("args", {}))
except MemoryError as error:
    __result__ = {"recipe_error": str(error.args[0]), "resource_limit": error.args[1]}
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
