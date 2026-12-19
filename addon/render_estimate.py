"""An estimate of the memory a render will need, made before it starts.

The figures are rough by design: they are meant to tell a 2 GB render from a 40 GB one, not to predict a number.
Geometry is counted from the evaluated scene with each subdivision modifier raised from its viewport level to its
render level, because the render level is what overruns. Textures are counted as decoded pixels, volumes with a
nominal figure, and the frame buffers from the resolution and the passes in use. The scene query and render-frames
recipe both use this estimate.
"""

from __future__ import annotations

from typing import Any

import bpy

from .resources import available_memory_mb, process_memory

MB = 1024 * 1024
BYTES_PER_TRIANGLE = {"CYCLES": 160, "EEVEE": 100, "WORKBENCH": 80}
BYTES_PER_INSTANCE = {"CYCLES": 2048, "EEVEE": 512, "WORKBENCH": 256}
BYTES_PER_PIXEL = {"CYCLES": 64, "EEVEE": 128, "WORKBENCH": 48}
DENOISE_PER_PIXEL = 48
PASS_PER_PIXEL = 16
STRAND_BYTES = 1500
VOLUME_OBJECT_MB = 256
SHADER_VOLUME_MB = 32
MESH_TYPES = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
FREE_PASSES = {"use_pass_combined", "use_pass_z", "use_pass_cryptomatte_accurate"}  # on by default, or not a pass
LEVELLED = {"SUBSURF": ("levels", "render_levels"), "MULTIRES": ("levels", "render_levels")}


def engine_family(engine):
    if engine == "CYCLES":
        return "CYCLES"
    return "WORKBENCH" if "WORKBENCH" in engine else "EEVEE"


def render_factor(original):
    """How many times more triangles the render makes than the viewport shows, from subdivision levels."""
    factor = 1.0
    for modifier in original.modifiers:
        names = LEVELLED.get(modifier.type)
        if names is None:
            continue
        view = 4 ** getattr(modifier, names[0], 0) if modifier.show_viewport else 1
        render = 4 ** getattr(modifier, names[1], 0) if modifier.show_render else 1
        factor *= render / view
    return factor


def evaluated_triangles(obj):
    try:
        mesh = obj.to_mesh()
    except RuntimeError:  # an object with nothing to convert
        return 0
    try:
        mesh.calc_loop_triangles()
        return len(mesh.loop_triangles)
    finally:
        obj.to_mesh_clear()


def inspect_tree(tree, images, volumes):
    """Count each image once and remember whether each material supplies a volume."""
    if tree is None:
        return False
    # Embedded node trees on different materials often have exactly the same name.
    if tree in volumes:
        return volumes[tree]
    volumes[tree] = False
    for node in tree.nodes:
        if node.type in {"TEX_IMAGE", "TEX_ENVIRONMENT"} and node.image is not None:
            images.add(node.image)
        elif node.type == "GROUP":
            inspect_tree(node.node_tree, images, volumes)
        elif node.type == "OUTPUT_MATERIAL":
            socket = node.inputs.get("Volume")
            if socket is not None and socket.is_linked:
                volumes[tree] = True
    return volumes[tree]


def image_bytes(image):
    width, height = image.size[0], image.size[1]
    tiles = len(image.tiles) if image.source == "TILED" else 1
    return width * height * 4 * (4 if image.is_float else 1) * max(tiles, 1)


def pixel_count(width: int, height: int, percentage: int) -> int:
    return max(1, width * percentage // 100) * max(1, height * percentage // 100)


def estimate_render(scene, depsgraph, width, height, engine, baseline_mb, *, percentage=None, denoise=None) -> dict:
    """What rendering needs on top of the memory the process already holds."""
    family = engine_family(engine)
    unique, copies = {}, 0
    strands, shader_volumes = 0, 0
    volumes_by_tree: dict[Any, bool] = {}
    images: set[Any] = set()
    originals: set[Any] = set()
    volume_objects: set[Any] = set()
    for instance in depsgraph.object_instances:
        obj = instance.object
        original = obj.original
        owner = instance.parent.original if instance.is_instance and instance.parent else original
        if owner.hide_render or (obj.type not in MESH_TYPES and obj.type != "VOLUME"):
            continue
        originals.add(original)
        if obj.type == "VOLUME":
            volume_objects.add(original)
            continue
        # A modified object owns its evaluated geometry. Plain linked objects share their data.
        key = original if any(item.show_render for item in original.modifiers) else original.data
        if key in unique:
            copies += 1
            continue
        factor = render_factor(original)
        unique[key] = (original.name_full, evaluated_triangles(obj) * factor, factor)
    for original in originals:
        for system in getattr(original, "particle_systems", ()):
            settings = system.settings
            if settings.type == "HAIR":
                children = settings.rendered_child_count if settings.child_type != "NONE" else 0
                strands += settings.count * (1 + children)
        has_volume = False
        for slot in original.material_slots:
            material = slot.material
            if material is None or not material.use_nodes:
                continue
            if inspect_tree(material.node_tree, images, volumes_by_tree):
                has_volume = True
        shader_volumes += 1 if has_volume else 0
    world = scene.world
    if world is not None and world.use_nodes:
        inspect_tree(world.node_tree, images, volumes_by_tree)

    triangles = sum(item[1] for item in unique.values())
    geometry = (
        triangles * BYTES_PER_TRIANGLE[family] + copies * BYTES_PER_INSTANCE[family] + strands * STRAND_BYTES
    ) / MB
    textures = sum(image_bytes(image) for image in images) / MB
    volumes = len(volume_objects) * VOLUME_OBJECT_MB + shader_volumes * SHADER_VOLUME_MB
    pixels = pixel_count(width, height, scene.render.resolution_percentage if percentage is None else percentage)
    layer = scene.view_layers[0]
    extra = sum(
        1
        for name in dir(layer)
        if name.startswith("use_pass_") and name not in FREE_PASSES and getattr(layer, name, False)
    )
    per_pixel = BYTES_PER_PIXEL[family] + PASS_PER_PIXEL * extra
    if family == "CYCLES" and (scene.cycles.use_denoising if denoise is None else denoise):
        per_pixel += DENOISE_PER_PIXEL
    buffers = pixels * per_pixel / MB
    needed = geometry + textures + volumes + buffers
    largest = sorted(unique.values(), key=lambda item: -item[1])[:3]
    return {
        "engine": engine,
        "resolution": [width, height],
        "triangles": int(triangles),
        "instances": copies,
        "strands": int(strands),
        "images": len(images),
        "volumes": len(volume_objects) + shader_volumes,
        "largest": [
            {"object": name, "triangles": int(count), **({"render_factor": factor} if factor != 1 else {})}
            for name, count, factor in largest
        ],
        "parts_mb": {
            "geometry": round(geometry),
            "textures": round(textures),
            "volumes": round(volumes),
            "buffers": round(buffers),
        },
        "needed_mb": round(needed),
        "process_mb": None if baseline_mb is None else round(baseline_mb),
        "predicted_peak_mb": round(needed + (baseline_mb or 0)),
    }


def query(params: dict) -> dict:
    """The estimate for the current scene, with the process's own memory and what the system has free."""
    scene = bpy.context.scene
    width = params.get("resolution_x", scene.render.resolution_x)
    height = params.get("resolution_y", scene.render.resolution_y)
    if params.get("resolution") is not None:
        size = params["resolution"]
        if (
            not isinstance(size, list)
            or len(size) != 2
            or not all(isinstance(item, int) and not isinstance(item, bool) and 1 <= item <= 65536 for item in size)
        ):
            raise ValueError("'resolution' must be [width, height] in whole pixels, 1 to 65536")
        width, height = size
    engine = (params.get("engine") or scene.render.engine).strip().upper().replace(" ", "_")
    report: dict[str, Any] = estimate_render(
        scene,
        bpy.context.evaluated_depsgraph_get(),
        width,
        height,
        engine,
        process_memory()["rss_mb"],
        denoise=params.get("denoise"),
    )
    report["available_mb"] = available_memory_mb()
    report["notes"] = [
        "A rough figure: geometry at the render subdivision level, textures as decoded pixels, volumes nominal.",
        "Objects hidden in the viewport are not counted.",
    ]
    return report
