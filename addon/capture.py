"""Render labelled inspection views of an object or collection without touching the user's setup.

Views are rendered in a temporary scene with its own camera, lights, world and render
settings. The target objects are only linked into it, and everything created here is
removed again, also when a render fails.
"""

from __future__ import annotations

import base64
import contextlib
import math
import os
import shutil
import tempfile
from typing import TYPE_CHECKING

import bpy

from .policy import resolve_path
from .protocol import BridgeError, MissingResourceError, UnsupportedError
from .resources import WATCH

if TYPE_CHECKING:
    from .paths import PathPolicy

MAX_VIEWS = 6
MAX_MEMBERS = 5_000
MAX_LISTED_EXCLUSIONS = 20
MAX_PREVIEW_LIGHTS = 256
MAX_VARIANTS = 4
MAX_RENDERS = 8
VARIANT_KEYS = {"name", "exposure", "light_scale", "world_strength", "override"}
REFERENCE_KEYS = {"filepath", "opacity", "scale", "offset"}
MARGIN = 1.12
PERSPECTIVE_LENS = 70.0
SENSOR_WIDTH = 36.0
CYCLES_SAMPLES = 16

# View name -> (direction the camera looks, up hint). Blender's front view looks along +Y.
_Q = 1 / math.sqrt(1 + 1 + 0.7**2)
VIEWS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "front": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "back": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
    "right": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "left": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "top": ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
    "bottom": ((0.0, 0.0, 1.0), (0.0, -1.0, 0.0)),
    "three_quarter": ((-_Q, _Q, -0.7 * _Q), (0.0, 0.0, 1.0)),
}
PROJECTIONS = ("orthographic", "perspective")
MODES = ("solid", "material", "wireframe")
# 'rig' lights views identically; the others preview the project's own environment and lights.
LIGHTING = ("rig", "world", "scene")
RENDERABLE = frozenset(
    {"MESH", "CURVE", "SURFACE", "META", "FONT", "CURVES", "POINTCLOUD", "VOLUME", "GPENCIL", "GREASEPENCIL"}
)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _normalize(a):
    length = math.sqrt(_dot(a, a))
    return tuple(x / length for x in a)


def _combine(*terms):
    return tuple(sum(weight * vector[i] for weight, vector in terms) for i in range(3))


def camera_axes(view: str) -> tuple[tuple, tuple, tuple]:
    """Return the camera's (right, up, forward) unit vectors for a named view."""
    forward, up_hint = VIEWS[view]
    right = _normalize(_cross(forward, up_hint))
    return right, _cross(right, forward), forward


def frame_points(points: list, view: str, projection: str) -> dict:
    """Place a square camera so that every point is inside the picture with a margin."""
    low = [min(point[i] for point in points) for i in range(3)]
    high = [max(point[i] for point in points) for i in range(3)]
    center = tuple((low[i] + high[i]) / 2 for i in range(3))
    radius = max(math.dist(point, center) for point in points) or 1.0
    right, up, forward = camera_axes(view)
    offsets = [tuple(point[i] - center[i] for i in range(3)) for point in points]
    if projection == "orthographic":
        half = max(max(abs(_dot(o, right)), abs(_dot(o, up))) for o in offsets) or radius
        distance = radius * 3
        framing = {"ortho_scale": 2 * half * MARGIN}
    else:
        tangent = SENSOR_WIDTH / (2 * PERSPECTIVE_LENS)
        distance = max(
            max(abs(_dot(o, right)), abs(_dot(o, up))) * MARGIN / tangent - _dot(o, forward) for o in offsets
        )
        # Keep the camera outside the bounds, also for flat or tiny subjects.
        distance = max(distance, radius * 1.5)
        framing = {"lens": PERSPECTIVE_LENS}
    location = tuple(center[i] - forward[i] * distance for i in range(3))
    depths = [distance + _dot(o, forward) for o in offsets]
    return {
        "location": location,
        "clip_start": max(min(depths) * 0.5, radius * 1e-3),
        "clip_end": max(depths) + radius * 4,
        **framing,
    }


def frame_region(points: list, view: str, projection: str, center, radius: float) -> dict:
    """Frame a sphere in world space. Everything of the subject stays inside the clipping range."""
    _right, _up, forward = camera_axes(view)
    depths = [_dot(tuple(point[i] - center[i] for i in range(3)), forward) for point in points]
    reach = max(math.dist(point, center) for point in points)
    if projection == "orthographic":
        distance = max(0.0, -min(depths)) + radius * 3
        framing = {"ortho_scale": 2 * radius * MARGIN}
    else:
        distance = radius * MARGIN * 2 * PERSPECTIVE_LENS / SENSOR_WIDTH
        framing = {"lens": PERSPECTIVE_LENS}
    return {
        "location": tuple(center[i] - forward[i] * distance for i in range(3)),
        # In perspective, whatever is nearer than the camera is simply not seen.
        "clip_start": radius * 1e-2,
        "clip_end": distance + max(max(depths), 0.0) + reach + radius * 4,
        **framing,
    }


def _matrix(x, y, z, location=(0.0, 0.0, 0.0)):
    import mathutils

    return mathutils.Matrix(
        (
            (x[0], y[0], z[0], location[0]),
            (x[1], y[1], z[1], location[1]),
            (x[2], y[2], z[2], location[2]),
            (0, 0, 0, 1),
        )
    )


def _light_matrix(direction):
    """Orient a sun, which shines along its -Z axis, in the given direction."""
    z = _normalize(tuple(-value for value in direction))
    helper = (0.0, 0.0, 1.0) if abs(z[2]) < 0.9 else (1.0, 0.0, 0.0)
    x = _normalize(_cross(helper, z))
    return _matrix(x, _cross(z, x), z)


def _walk(obj, seen):
    if obj.name in seen:
        return
    seen[obj.name] = obj
    for child in sorted(obj.children, key=lambda item: item.name):
        _walk(child, seen)


def _targets(params: dict) -> tuple[dict, list, list]:
    """Resolve the target to objects worth rendering and explain the ones left out."""
    object_name, collection_name = params.get("object"), params.get("collection")
    if bool(object_name) == bool(collection_name):
        raise ValueError("Provide exactly one of 'object' or 'collection'")
    if object_name:
        obj = bpy.data.objects.get(object_name)
        if obj is None:
            raise MissingResourceError("Object not found")
        found: dict = {}
        if params["include_children"]:
            _walk(obj, found)
        else:
            found[obj.name] = obj
        candidates = list(found.values())
        target = {"object": obj.name, "include_children": params["include_children"]}
    else:
        collection = bpy.data.collections.get(collection_name)
        if collection is None:
            raise MissingResourceError("Collection not found")
        candidates = sorted(collection.all_objects, key=lambda item: item.name)
        target = {"collection": collection.name}
    if len(candidates) > MAX_MEMBERS:
        raise BridgeError("budget_exceeded", f"The target has more than {MAX_MEMBERS} objects")

    members, excluded = [], []
    for item in candidates:
        instancer = item.type == "EMPTY" and item.instance_type == "COLLECTION"
        if not (item.type in RENDERABLE or instancer):
            reason = f"{item.type} objects have no renderable surface"
        elif item.hide_render:
            reason = "hidden from render"
        elif item.hide_viewport:
            reason = "disabled in viewports, so Blender cannot report its current bounds"
        elif params["mode"] == "wireframe" and item.type != "MESH":
            reason = "wireframe views support mesh objects only"
        else:
            members.append(item)
            continue
        excluded.append({"object": item.name, "reason": reason})
    if not members:
        detail = f": {excluded[0]['object']} is {excluded[0]['reason']}" if len(excluded) == 1 else ""
        raise UnsupportedError(f"The target has nothing that can be rendered{detail}")
    return target, members, excluded


def _world_points(view_layer) -> list:
    """Bounding box corners of every evaluated instance, including instanced geometry."""
    points: list[tuple] = []
    for instance in view_layer.depsgraph.object_instances:
        obj = instance.object
        if obj.type not in RENDERABLE:
            continue
        corners = [tuple(corner) for corner in obj.bound_box]
        if len(set(corners)) < 2:
            continue  # empty geometry
        matrix = [[float(instance.matrix_world[row][column]) for column in range(4)] for row in range(3)]
        points.extend(tuple(sum(row[i] * c[i] for i in range(3)) + row[3] for row in matrix) for c in corners)
    return [point for point in points if all(math.isfinite(value) for value in point)]


def _differs_in_render(obj) -> bool:
    for modifier in getattr(obj, "modifiers", ()):
        if modifier.show_viewport != modifier.show_render:
            return True
        levels = getattr(modifier, "levels", None)
        if levels is not None and getattr(modifier, "render_levels", levels) != levels:
            return True
    return False


def _notes(members: list, cleanup_failures: list[str]) -> list[str]:
    notes = []
    if differing := [member.name for member in members if _differs_in_render(member)]:
        notes.append(
            "Images use render modifier settings, but framing and mesh_inspect use viewport settings. They differ "
            f"on {len(differing)} object(s), such as {', '.join(differing[:3])}; geometry added only at render "
            "time can fall outside the frame."
        )
    if cleanup_failures:
        notes.append(f"Temporary data could not be removed ({', '.join(cleanup_failures)})")
    return notes


class _Temporary:
    """Remember every datablock created for a capture and remove them in reverse order."""

    def __init__(self):
        self.created: list[tuple[str, object]] = []
        self.cache: dict[str, object] = {}
        self.base_exposure = 0.0

    def named(self, key: str, make):
        """One shared temporary block per key, made on first use."""
        if key not in self.cache:
            self.cache[key] = make()
        return self.cache[key]

    def add(self, kind: str, block):
        self.created.append((kind, block))
        return block

    def remove(self):
        failures = []
        for kind, block in reversed(self.created):
            try:
                getattr(bpy.data, kind).remove(block)
            except (ReferenceError, RuntimeError) as exc:
                failures.append(f"{kind}: {type(exc).__name__}")
        self.created.clear()
        return failures


def _black_world(temp: _Temporary):
    world = temp.add("worlds", bpy.data.worlds.new("mcp-capture-black"))
    _set_background(world, (0.0, 0.0, 0.0), 0.0)
    return world


def _material(temp: _Temporary, name: str, color: tuple, *, emission: bool = False):
    material = temp.add("materials", bpy.data.materials.new(name))
    material.diffuse_color = (*color, 1.0)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    shader = nodes.new("ShaderNodeEmission" if emission else "ShaderNodeBsdfDiffuse")
    shader.inputs["Color"].default_value = (*color, 1.0)
    material.node_tree.links.new(shader.outputs[0], output.inputs["Surface"])
    return material


def _add_wireframe_copies(temp: _Temporary, scene, members: list, thickness: float) -> None:
    """Show topology using private copies: a light surface with the evaluated edges drawn on top."""
    surface = _material(temp, "mcp-capture-surface", (0.55, 0.55, 0.55))
    wire = _material(temp, "mcp-capture-wire", (0.0, 0.0, 0.0), emission=True)
    for member in members:
        for suffix, material, color in (("surface", surface, 0.7), ("wire", wire, 0.0)):
            # The mesh is registered first so that it is removed after the object using it.
            data = temp.add("meshes", member.data.copy())
            copy = temp.add("objects", member.copy())
            copy.data = data
            copy.data.materials.clear()
            copy.data.materials.append(material)
            for polygon in copy.data.polygons:
                polygon.material_index = 0
            for slot in copy.material_slots:
                slot.link = "DATA"
            copy.color = (color, color, color, 1.0)
            if suffix == "wire":
                modifier = copy.modifiers.new("mcp-capture-wireframe", "WIREFRAME")
                largest = max(abs(value) for value in member.matrix_world.to_scale()) or 1.0
                modifier.thickness = thickness / largest
                modifier.use_replace = True
                modifier.use_even_offset = False
                modifier.use_boundary = True
            scene.collection.objects.link(copy)


def _engine(mode: str) -> str:
    """Background Blender may have no GPU, so it renders on the CPU with Cycles."""
    if bpy.app.background:
        return "CYCLES"
    return "EEVEE" if mode == "material" else "WORKBENCH"


def _set_background(world, color: tuple, strength: float) -> None:
    """Set a new world's light through its nodes.

    Blender 5 ignores `use_nodes = False`, so `world.color` alone would leave the default
    grey background lighting the scene.
    """
    world.use_nodes = True
    background = next(node for node in world.node_tree.nodes if node.type == "BACKGROUND")
    background.inputs["Color"].default_value = (*color, 1.0)
    background.inputs["Strength"].default_value = strength


def _configure(scene, view_layer, temp: _Temporary, engine: str, mode: str, resolution: int, rendering) -> None:
    rendering._set_render_engine(scene, engine)
    render = scene.render
    render.resolution_x = render.resolution_y = resolution
    render.resolution_percentage = 100
    render.image_settings.file_format = "PNG"
    render.image_settings.color_mode = "RGB"
    render.image_settings.color_depth = "8"
    render.image_settings.compression = 90
    render.film_transparent = False
    render.use_compositing = False
    render.use_sequencer = False
    render.use_file_extension = True
    with contextlib.suppress(TypeError):  # a custom color configuration without the Standard view
        scene.view_settings.view_transform = "Standard"
    world = temp.add("worlds", bpy.data.worlds.new("mcp-capture-world"))
    world.color = (0.18, 0.18, 0.18)  # Workbench's background
    _set_background(world, (0.18, 0.18, 0.18), 1.0)
    scene.world = world
    if engine == "WORKBENCH":
        shading = scene.display.shading
        shading.light = "STUDIO"
        shading.show_cavity = False  # cavity outlines flat faces, which reads as a wireframe
        shading.color_type = "OBJECT" if mode == "wireframe" else "SINGLE"
        shading.single_color = (0.6, 0.6, 0.6)
    elif engine == "CYCLES":
        scene.cycles.device = "CPU"
        scene.cycles.samples = CYCLES_SAMPLES
        scene.cycles.use_denoising = False
        scene.cycles.seed = 0
        if mode == "solid":
            view_layer.material_override = _material(temp, "mcp-capture-clay", (0.5, 0.5, 0.5))


def _use_project_lighting(
    temp: _Temporary, scene, source, lighting: str, members: list, copies: bool = False
) -> tuple[list[str], list]:
    """Light the temporary scene like the project: same world and color management, optionally the same lights.

    With copies, the world and lights are private copies that variants may change; otherwise they are shared
    and only read. Returns notes and (light copy, original energy) pairs.
    """
    notes: list[str] = []
    copied: list = []
    if source.world is not None and copies:
        scene.world = temp.add("worlds", source.world.copy())
    elif source.world is not None:
        scene.world = source.world  # shared, only read
    else:
        world = temp.add("worlds", bpy.data.worlds.new("mcp-capture-black"))
        _set_background(world, (0.0, 0.0, 0.0), 0.0)
        scene.world = world
        notes.append("The scene has no world, so there is no environment light")
    scene.display_settings.display_device = source.display_settings.display_device
    for name in ("view_transform", "look", "exposure", "gamma"):
        setattr(scene.view_settings, name, getattr(source.view_settings, name))
    if lighting == "scene":
        lamps = [obj for obj in source.objects if obj.type == "LIGHT" and not obj.hide_render and obj not in members]
        for lamp in lamps[:MAX_PREVIEW_LIGHTS]:
            if copies:
                data = temp.add("lights", lamp.data.copy())
                copy = temp.add("objects", lamp.copy())
                copy.data = data
                copy.animation_data_clear()
                copy.constraints.clear()
                copy.parent = None
                copy.matrix_world = lamp.matrix_world.copy()
                scene.collection.objects.link(copy)
                copied.append((copy, data.energy))
            else:
                scene.collection.objects.link(lamp)
        if len(lamps) > MAX_PREVIEW_LIGHTS:
            notes.append(f"Only the first {MAX_PREVIEW_LIGHTS} of {len(lamps)} scene lights are included")
    return notes, copied


def _add_lights(temp: _Temporary, scene) -> list:
    lights = []
    for name, energy in (("key", 2.5), ("fill", 1.0), ("rim", 1.5)):
        data = temp.add("lights", bpy.data.lights.new(f"mcp-capture-{name}", "SUN"))
        data.energy = energy
        light = temp.add("objects", bpy.data.objects.new(f"mcp-capture-{name}", data))
        scene.collection.objects.link(light)
        lights.append(light)
    return lights


def _aim_lights(lights: list, view: str) -> None:
    """Light each view the same way relative to its camera."""
    right, up, forward = camera_axes(view)
    directions = (
        _combine((1, forward), (-0.8, up), (0.6, right)),
        _combine((1, forward), (-0.1, up), (-0.9, right)),
        _combine((-0.6, forward), (-0.8, up), (0.2, right)),
    )
    for light, direction in zip(lights, directions, strict=True):
        light.matrix_world = _light_matrix(direction)


def _rounded(values) -> list:
    return [round(value, 6) for value in values]


def _validate(params: dict, policy: PathPolicy) -> list[str]:
    views: list = params["views"]
    if not 1 <= len(views) <= MAX_VIEWS or not all(isinstance(view, str) and view in VIEWS for view in views):
        raise ValueError(f"'views' must list 1-{MAX_VIEWS} of: {', '.join(VIEWS)}")
    if len(set(views)) != len(views):
        raise ValueError("'views' must not repeat")
    if params["projection"] not in PROJECTIONS:
        raise ValueError(f"'projection' must be one of: {', '.join(PROJECTIONS)}")
    if params["mode"] not in MODES:
        raise ValueError(f"'mode' must be one of: {', '.join(MODES)}")
    if params["lighting"] not in LIGHTING:
        raise ValueError(f"'lighting' must be one of: {', '.join(LIGHTING)}")
    if params["lighting"] != "rig" and params["mode"] != "material":
        raise ValueError("Scene and world lighting previews need mode='material'")
    variants = _variants(params)
    if (variants or params.get("statistics")) and params["mode"] != "material":
        raise ValueError("Statistics and variants need mode='material'")
    renders = len(views) * max(1, len(variants))
    if renders > MAX_RENDERS:
        raise ValueError(f"views times variants must be at most {MAX_RENDERS}")
    limits = policy.settings.policy
    if params["resolution"] ** 2 > limits.max_render_pixels or renders > limits.max_render_frames:
        raise ValueError("Capture exceeds the configured render limits")
    return views


def _number(value, label: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{label} must be a number from {low:g} to {high:g}")
    return float(value)


def _focus(params: dict) -> tuple[tuple, float] | None:
    given = params.get("focus")
    if given is None:
        return None
    if not isinstance(given, dict) or set(given) != {"center", "radius"}:
        raise ValueError("'focus' takes 'center' and 'radius'")
    center = given["center"]
    if not isinstance(center, (list, tuple)) or len(center) != 3:
        raise ValueError("focus.center must be three numbers")
    return (
        tuple(_number(value, "focus.center", -1e6, 1e6) for value in center),
        _number(given["radius"], "focus.radius", 1e-4, 1e6),
    )


def _reference(params: dict, policy: PathPolicy) -> dict | None:
    """A picture to blend over every view, read only from where textures may be read."""
    given = params.get("reference")
    if given is None:
        return None
    if not isinstance(given, dict) or "filepath" not in given or set(given) - REFERENCE_KEYS:
        raise ValueError(f"'reference' needs 'filepath' and takes only: {', '.join(sorted(REFERENCE_KEYS))}")
    if not isinstance(given["filepath"], str) or not given["filepath"]:
        raise ValueError("reference.filepath must be a path")
    offset = given.get("offset", [0, 0])
    if not isinstance(offset, (list, tuple)) or len(offset) != 2:
        raise ValueError("reference.offset must be two numbers")
    filepath = policy.validate_filepath(resolve_path(given["filepath"], str(bpy.data.filepath)))
    if not os.path.isfile(filepath):
        raise MissingResourceError("Reference image not found")
    return {
        "filepath": filepath,
        "opacity": _number(given.get("opacity", 0.5), "reference.opacity", 0, 1),
        "scale": _number(given.get("scale", 1), "reference.scale", 0.1, 4),
        "offset": [_number(value, "reference.offset", -1, 1) for value in offset],
    }


def _load_reference(reference: dict, resolution: int):
    """Return the picture as an HxWx4 array, fitted inside the square view and then scaled."""
    import numpy

    try:
        image = bpy.data.images.load(reference["filepath"], check_existing=False)
    except RuntimeError as exc:
        raise BridgeError("command_failed", "Cannot read the reference image") from exc
    try:
        width, height = image.size
        if not width or not height:
            raise BridgeError("command_failed", "Cannot read the reference image")
        fit = resolution * reference["scale"] / max(width, height)
        width, height = max(1, round(width * fit)), max(1, round(height * fit))
        image.scale(width, height)
        channels = image.channels  # float pictures can hold fewer than four
        values = numpy.empty(width * height * channels, dtype=numpy.float32)
        image.pixels.foreach_get(values)
        values = values.reshape(height, width, channels)
        rgba = numpy.ones((height, width, 4), dtype=numpy.float32)
        rgba[..., :3] = values[..., :3] if channels >= 3 else values[..., :1]
        if channels == 4:
            rgba[..., 3] = values[..., 3]
        return numpy.clip(rgba, 0, 1)
    finally:
        bpy.data.images.remove(image)


def blend_over(base, picture, opacity: float, offset) -> None:
    """Blend picture (HxWx4) over base (HxWx4), centred and moved by offset fractions of the view."""
    size_y, size_x = base.shape[:2]
    high, wide = picture.shape[:2]
    left = round((size_x - wide) / 2 + offset[0] * size_x)
    bottom = round((size_y - high) / 2 + offset[1] * size_y)  # image rows run bottom to top
    x0, y0 = max(left, 0), max(bottom, 0)
    x1, y1 = min(left + wide, size_x), min(bottom + high, size_y)
    if x1 <= x0 or y1 <= y0:
        return
    part = picture[y0 - bottom : y1 - bottom, x0 - left : x1 - left]
    alpha = part[..., 3:] * opacity
    region = base[y0:y1, x0:x1]
    region[..., :3] = region[..., :3] * (1 - alpha) + part[..., :3] * alpha


def _overlay(filepath: str, picture, reference: dict) -> None:
    """Rewrite the rendered PNG with the reference blended over it."""
    import numpy

    render = bpy.data.images.load(filepath, check_existing=False)
    try:
        width, height = render.size
        values = numpy.empty(width * height * 4, dtype=numpy.float32)
        render.pixels.foreach_get(values)
        base = values.reshape(height, width, 4)
        blend_over(base, picture, reference["opacity"], reference["offset"])
        output = bpy.data.images.new("mcp-capture-overlay", width, height, alpha=True)
        try:
            output.pixels.foreach_set(base.ravel())
            output.filepath_raw = filepath
            output.file_format = "PNG"
            output.save()
        finally:
            bpy.data.images.remove(output)
    finally:
        bpy.data.images.remove(render)


def _variants(params: dict) -> list[dict]:
    """A/B settings applied to temporary copies only: exposure, light energy, world strength, clay override."""
    given = params.get("variants") or []
    if not isinstance(given, list) or len(given) > MAX_VARIANTS:
        raise ValueError(f"'variants' must list at most {MAX_VARIANTS} settings")
    parsed, names = [], set()
    for number, entry in enumerate(given, 1):
        if not isinstance(entry, dict) or set(entry) - VARIANT_KEYS:
            raise ValueError(f"Variant {number} takes only: {', '.join(sorted(VARIANT_KEYS))}")
        name = entry.get("name", chr(64 + number))
        if not isinstance(name, str) or not 1 <= len(name) <= 32 or name in names:
            raise ValueError(f"Variant {number} needs a unique name of 1-32 characters")
        names.add(name)
        values = {"name": name, "override": entry.get("override", "none")}
        if values["override"] not in ("none", "clay"):
            raise ValueError(f"Variant {name}: override must be none or clay")
        for key, default, low, high in (
            ("exposure", 0.0, -10, 10),
            ("light_scale", 1.0, 0, 100),
            ("world_strength", 1.0, 0, 100),
        ):
            value = entry.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise ValueError(f"Variant {name}: {key} must be a number from {low} to {high}")
            values[key] = float(value)
        if values["light_scale"] != 1 and params["lighting"] != "scene":
            raise ValueError("light_scale needs lighting='scene'")
        if values["world_strength"] != 1 and params["lighting"] == "rig":
            raise ValueError("world_strength needs lighting='world' or 'scene'")
        parsed.append(values)
    return parsed


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name)


def _render(scene, filepath: str) -> None:
    scene.render.filepath = filepath
    WATCH.note_render()
    if "CANCELLED" in bpy.ops.render.render(write_still=True, scene=scene.name):
        raise BridgeError("command_failed", "Blender cancelled the capture render")
    if not os.path.isfile(filepath):
        raise BridgeError("command_failed", "Blender did not write the capture image")


def _world_strengths(scene) -> list:
    """Background nodes of the temporary world copy, with their strengths."""
    world = scene.world
    if world is None or not world.use_nodes or world.node_tree is None:
        return []
    return [
        (node, node.inputs["Strength"].default_value) for node in world.node_tree.nodes if node.type == "BACKGROUND"
    ]


def _apply_variant(temp: _Temporary, scene, view_layer, variant: dict, light_copies: list, world_nodes: list) -> None:
    """Set one variant on the temporary scene and the private light and world copies."""
    scene.view_settings.exposure = temp.base_exposure + variant["exposure"]
    for light, energy in light_copies:
        light.data.energy = energy * variant["light_scale"]
    for node, strength in world_nodes:
        node.inputs["Strength"].default_value = strength * variant["world_strength"]
    view_layer.material_override = (
        temp.named("mcp-capture-clay", lambda: _material(temp, "mcp-capture-clay", (0.5, 0.5, 0.5)))
        if variant["override"] == "clay"
        else None
    )


def _pixels(path: str):
    """Load an image file as a float HxWx3 array, then drop it from the file."""
    import numpy

    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        values = numpy.empty(width * height * 4, dtype=numpy.float32)
        image.pixels.foreach_get(values)
        return values.reshape(height, width, 4)[..., :3]
    finally:
        bpy.data.images.remove(image)


def _subject_mask(temp: _Temporary, scene, view_layer, directory: str, view: str):
    """Render the target as flat white on black to find which pixels show it."""
    settings = scene.view_settings
    saved = (scene.world, view_layer.material_override, settings.view_transform, settings.look, settings.exposure)
    samples = scene.cycles.samples if scene.render.engine == "CYCLES" else None
    try:
        scene.world = temp.named("mcp-capture-mask-world", lambda: _black_world(temp))
        view_layer.material_override = temp.named(
            "mcp-capture-mask", lambda: _material(temp, "mcp-capture-mask", (1.0, 1.0, 1.0), emission=True)
        )
        with contextlib.suppress(TypeError):
            settings.view_transform = "Standard"
        settings.look = "None"
        settings.exposure = 0.0
        if samples is not None:
            scene.cycles.samples = 1
        path = os.path.join(directory, f"mask_{view}.png")
        _render(scene, path)
        pixels = _pixels(path)
    finally:
        scene.world, view_layer.material_override = saved[0], saved[1]
        with contextlib.suppress(TypeError):
            settings.view_transform = saved[2]
        settings.look, settings.exposure = saved[3], saved[4]
        if samples is not None:
            scene.cycles.samples = samples
    return pixels.max(axis=-1) > 0.5


def _statistics(scene, png_path: str, directory: str, label: str, mask) -> dict:
    """Display statistics from the PNG and scene-linear ones from an EXR of the same render."""
    from . import image_stats

    settings = scene.render.image_settings
    exr_path = os.path.join(directory, f"{label}.exr")
    result = bpy.data.images.get("Render Result")
    if result is None:
        raise BridgeError("command_failed", "Blender kept no render result to measure")
    saved = (settings.file_format, settings.color_depth, settings.color_mode)
    try:
        settings.file_format = "OPEN_EXR"
        settings.color_depth = "32"
        settings.color_mode = "RGB"
        result.save_render(exr_path, scene=scene)
    finally:
        settings.file_format = saved[0]
        settings.color_depth, settings.color_mode = saved[1], saved[2]
    import numpy

    display, linear = _pixels(png_path), _pixels(exr_path)
    if display.shape != linear.shape or display.shape[:2] != mask.shape:
        raise BridgeError("command_failed", "Render sizes differ; statistics are unavailable")
    # Image rows run bottom to top in both, so the mask lines up as rendered.
    return image_stats.analyze(numpy, display, linear, mask, scene.view_settings.view_transform)


def capture(params: dict, *, policy: PathPolicy) -> dict:
    from . import rendering

    views = _validate(params, policy)
    focus, reference = _focus(params), _reference(params, policy)
    target, members, excluded = _targets(params)
    variants = _variants(params)
    choices: list[dict | None] = [*variants] or [None]
    saved_paths: dict[tuple[str, str | None], str] = {}
    if directory := params.get("save_directory"):
        # Fixed file names: nothing from the scene reaches the filesystem path.
        saved_paths = {
            (view, variant["name"] if variant else None): policy.prepare_output_path(
                os.path.join(directory, f"capture_{view}{'_' + _safe(variant['name']) if variant else ''}.png")
            )
            for view in views
            for variant in choices
        }
    include_images = params["include_images"]
    statistics = bool(params.get("statistics"))
    renders = include_images or bool(saved_paths) or statistics
    resolution, mode, projection = params["resolution"], params["mode"], params["projection"]
    source = bpy.context.scene
    engine = _engine(mode)
    picture = _load_reference(reference, resolution) if reference and renders else None

    lighting_choice = params["lighting"]
    preview_notes: list[str] = []
    temp = _Temporary()
    results: list[dict] = []
    try:
        scene = temp.add("scenes", bpy.data.scenes.new("mcp-capture"))
        scene.frame_current = source.frame_current
        for member in members:
            scene.collection.objects.link(member)
        view_layer = scene.view_layers[0]
        view_layer.update()
        points = _world_points(view_layer)
        if not points:
            raise UnsupportedError("The target has no geometry to frame")
        low = [min(point[i] for point in points) for i in range(3)]
        high = [max(point[i] for point in points) for i in range(3)]

        if renders:
            if mode == "wireframe":
                thickness = (math.dist(low, high) or 1.0) * 0.0018
                _add_wireframe_copies(temp, scene, members, thickness)
                for member in members:
                    scene.collection.objects.unlink(member)
            _configure(scene, view_layer, temp, engine, mode, resolution, rendering)
            light_copies: list = []
            world_nodes: list = []
            if lighting_choice == "rig":
                lights = _add_lights(temp, scene) if engine != "WORKBENCH" else []
            else:
                lights = []
                preview_notes, light_copies = _use_project_lighting(
                    temp, scene, source, lighting_choice, members, copies=bool(variants)
                )
                if variants:
                    world_nodes = _world_strengths(scene)
            camera_data = temp.add("cameras", bpy.data.cameras.new("mcp-capture-camera"))
            camera = temp.add("objects", bpy.data.objects.new("mcp-capture-camera", camera_data))
            scene.collection.objects.link(camera)
            scene.camera = camera
            temp.base_exposure = scene.view_settings.exposure

        directory_path = tempfile.mkdtemp(prefix="blender-mcp-capture-")
        try:
            total = 0
            for view in views:
                if focus:
                    framing = frame_region(points, view, projection, *focus)
                else:
                    framing = frame_points(points, view, projection)
                right, up, forward = camera_axes(view)
                base_entry = {
                    "view": view,
                    "direction": _rounded(forward),
                    "up": _rounded(up),
                    "camera_location": _rounded(framing["location"]),
                    **{key: round(framing[key], 6) for key in ("ortho_scale", "lens") if key in framing},
                }
                if not renders:
                    results.append(base_entry)
                    continue
                camera_data.type = "ORTHO" if projection == "orthographic" else "PERSP"
                camera_data.sensor_width = SENSOR_WIDTH
                for key in ("ortho_scale", "lens", "clip_start", "clip_end"):
                    if key in framing:
                        setattr(camera_data, key, framing[key])
                camera.matrix_world = _matrix(right, up, tuple(-v for v in forward), framing["location"])
                if lights:
                    _aim_lights(lights, view)
                mask = _subject_mask(temp, scene, view_layer, directory_path, view) if statistics else None
                for variant in choices:
                    entry = dict(base_entry)
                    label = view
                    if variant is not None:
                        entry["variant"] = variant["name"]
                        entry["settings"] = {k: v for k, v in variant.items() if k != "name"}
                        label = f"{view}_{_safe(variant['name'])}"
                        _apply_variant(temp, scene, view_layer, variant, light_copies, world_nodes)
                    filepath = os.path.join(directory_path, f"{label}.png")
                    _render(scene, filepath)
                    if mask is not None:
                        entry["statistics"] = _statistics(scene, filepath, directory_path, label, mask)
                    if picture is not None and reference is not None:
                        _overlay(filepath, picture, reference)
                    size = os.path.getsize(filepath)
                    entry["bytes"] = size
                    if include_images:
                        total += size
                        if total > params["max_bytes"]:
                            raise BridgeError(
                                "budget_exceeded",
                                f"Images exceed max_bytes={params['max_bytes']}; lower the resolution or "
                                "request fewer views",
                                details={"bytes_so_far": total, "views_rendered": len(results) + 1},
                            )
                        with open(filepath, "rb") as handle:
                            entry["png_base64"] = base64.b64encode(handle.read()).decode("ascii")
                    saved_key = (view, variant["name"] if variant else None)
                    if saved_key in saved_paths:
                        shutil.copyfile(filepath, saved_paths[saved_key])
                        entry["path"] = saved_paths[saved_key]
                    results.append(entry)
        finally:
            shutil.rmtree(directory_path, ignore_errors=True)
    finally:
        cleanup_failures = temp.remove()

    return {
        "target": target,
        "mode": mode,
        "lighting": lighting_choice,
        "projection": projection,
        "engine": engine if renders else None,
        "resolution": [resolution, resolution],
        "frame": source.frame_current,
        "bounds_world": {
            "min": _rounded(low),
            "max": _rounded(high),
            "size": _rounded(high[i] - low[i] for i in range(3)),
        },
        "objects_shown": len(members),
        "excluded": {
            "count": len(excluded),
            "items": excluded[:MAX_LISTED_EXCLUSIONS],
            "truncated": len(excluded) > MAX_LISTED_EXCLUSIONS,
        },
        "views": results,
        **({"focus": {"center": _rounded(focus[0]), "radius": focus[1]}} if focus else {}),
        **({"reference": {k: v for k, v in reference.items() if k != "filepath"}} if reference else {}),
        "notes": preview_notes + _notes(members, cleanup_failures),
    }
