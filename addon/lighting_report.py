"""A bounded, read-only report of everything that lights the active scene."""

import bpy

from . import color_management, lighting, world


def _camera(scene) -> dict | None:
    camera = scene.camera
    if camera is None:
        return None
    matrix = camera.matrix_world
    info = {
        "name": camera.name,
        "world_location": [round(float(matrix[row][3]), 6) for row in range(3)],
        "world_direction": [round(-float(matrix[row][2]), 6) for row in range(3)],
    }
    if camera.type == "CAMERA":
        info["projection"] = camera.data.type
        key = "ortho_scale" if camera.data.type == "ORTHO" else "lens"
        info[key] = round(getattr(camera.data, key), 4)
    return info


def _render(scene) -> dict:
    render = scene.render
    info = {
        "engine": render.engine,
        "resolution": [render.resolution_x, render.resolution_y],
        "resolution_percentage": render.resolution_percentage,
        "film_transparent": bool(render.film_transparent),
    }
    if render.engine == "CYCLES":
        info["samples"] = scene.cycles.samples
    elif "EEVEE" in render.engine:
        info["samples"] = getattr(scene.eevee, "taa_render_samples", None)
    return info


MAX_FOG_OBJECTS = 16


def _volume_shader(material) -> dict | None:
    """The node feeding a material's Volume output, with its density when that is a plain value."""
    if material is None or not material.use_nodes or material.node_tree is None:
        return None
    for node in material.node_tree.nodes:
        if node.type != "OUTPUT_MATERIAL" or not node.is_active_output:
            continue
        socket = node.inputs.get("Volume")
        if socket is None or not socket.links:
            return None
        shader = socket.links[0].from_node
        info: dict = {"material": material.name, "shader": shader.bl_idname}
        density = shader.inputs.get("Density")
        if density is not None:
            if density.links:
                info["density_is_linked"] = True
            else:
                info["density"] = round(float(density.default_value), 6)
        return info
    return None


def _atmosphere(scene, world_info: dict | None) -> dict:
    volumes = []
    for obj in scene.objects:
        if obj.type == "VOLUME":
            volumes.append({"object": obj.name, "shader": "volume_object", "hidden": bool(obj.hide_render)})
            continue
        for slot in getattr(obj, "material_slots", ()):
            if found := _volume_shader(slot.material):
                size = [round(float(value), 3) for value in obj.dimensions]
                volumes.append({"object": obj.name, **found, "size": size, "hidden": bool(obj.hide_render)})
                break
    result: dict = {"volumes": volumes[:MAX_FOG_OBJECTS], "total": len(volumes)}
    if world_info and "volume" in world_info:
        result["world_volume"] = world_info["volume"]
        result["note"] = "A world volume is unbounded: in Cycles it also blocks sun and sky light"
    return result


def inspect(params: dict) -> dict:
    scene = bpy.context.scene
    lights, metadata = lighting.scene_lights(params)
    world_info = world.summary(scene.world)
    report = {
        "scene": scene.name,
        "lights": lights,
        **metadata,
        "camera": _camera(scene),
        "world": world_info,
        "atmosphere": _atmosphere(scene, world_info),
        "render": _render(scene),
        "color_management": color_management.current(scene),
    }
    if params.get("include_options"):
        report["color_management_options"] = color_management.options(scene)
    return report
