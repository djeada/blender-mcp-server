"""Run the Blender part of one asset pipeline step in a dedicated background process.

A step is a short list of operations on one working scene: typed commands and reviewed recipes,
pinned materials, and the check that those materials are still intact before delivery. The scene
is saved to a new file, so earlier checkpoints are never overwritten.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from typing import TYPE_CHECKING, Any

import bpy

from . import material_preview, project
from .protocol import BridgeError, MissingResourceError, command_error

if TYPE_CHECKING:
    from .commands import CommandHandler

# Custom properties that mark a material as a pinned resource.
RESOURCE_TAG = "mcp_resource"
FINGERPRINT_TAG = "mcp_resource_fingerprint"
# Map options a resource may leave out.
MAP_DEFAULTS: dict[str, dict[str, str]] = {
    "normal": {"convention": "opengl"},
    "ao": {"mode": "gltf"},
    "opacity": {"mode": "blend"},
    "height": {"mode": "bump"},
}
MAX_CELLS = 64


def _plain(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 5)
    if isinstance(value, (bool, int, str)) or value is None:
        return value
    try:
        return [_plain(item) for item in value]
    except TypeError:
        return None  # pointers differ between sessions


def _settings(node) -> list:
    """The node type's own options, such as a math operation or ramp stops; not its place in the editor."""
    layout = set(bpy.types.Node.bl_rna.properties.keys())
    settings = [
        [prop.identifier, _plain(getattr(node, prop.identifier))]
        for prop in node.bl_rna.properties
        if prop.identifier not in layout
        and not prop.is_readonly
        and prop.type in {"BOOLEAN", "INT", "FLOAT", "STRING", "ENUM"}
    ]
    if ramp := getattr(node, "color_ramp", None):
        settings.append(["ramp", [[_plain(stop.position), _plain(stop.color)] for stop in ramp.elements]])
    return settings


def fingerprint(material) -> str:
    """A digest of what a material renders: node types, unlinked input values, images and links."""
    tree = material.node_tree
    if tree is None:
        return hashlib.sha256(json.dumps(_plain(material.diffuse_color)).encode()).hexdigest()
    nodes = []
    for node in sorted(tree.nodes, key=lambda item: item.name):
        inputs = [
            [socket.identifier, _plain(socket.default_value)]
            for socket in node.inputs
            if not socket.is_linked and hasattr(socket, "default_value")
        ]
        image = getattr(node, "image", None)
        nodes.append(
            [node.name, node.bl_idname, inputs, os.path.basename(image.filepath) if image else None, _settings(node)]
        )
    links = sorted(
        [link.from_node.name, link.from_socket.identifier, link.to_node.name, link.to_socket.identifier]
        for link in tree.links
    )
    return hashlib.sha256(json.dumps([nodes, links]).encode()).hexdigest()


def _images(tree, seen: set) -> list:
    found = []
    for node in tree.nodes if tree else ():
        if image := getattr(node, "image", None):
            found.append(image)
        group = getattr(node, "node_tree", None)
        if group is not None and group.name not in seen:
            seen.add(group.name)
            found += _images(group, seen)
    return found


def _append_material(handler: CommandHandler, path: str, datablock: str):
    handler._authorize("import.file")
    path = handler.policy.validate_filepath(os.path.realpath(path))
    with bpy.data.libraries.load(path, link=False) as (source, _target):
        available = list(source.materials)
    if datablock not in available:
        raise MissingResourceError(
            f"The resource file has no material '{datablock}'. It has: {', '.join(available[:20]) or 'none'}"
        )
    with bpy.data.libraries.load(path, link=False) as (source, target):
        target.materials = [datablock]
    material = target.materials[0]
    # A texture outside the .blend is not pinned by its hash and would silently change the material.
    external = [
        image.name for image in _images(material.node_tree, set()) if image.source == "FILE" and not image.packed_file
    ]
    if external:
        bpy.data.materials.remove(material)
        raise ValueError(
            f"Material '{datablock}' reads external textures ({', '.join(external[:5])}). Pack them into the "
            ".blend and register the resource again"
        )
    return material


def _find_pinned(tag: str, name: str):
    return next(
        (item for item in bpy.data.materials if item.get(RESOURCE_TAG) == tag and item.name == name),
        None,
    )


def apply_material(handler: CommandHandler, spec: dict) -> dict:
    """Give objects exactly the pinned resource's material, building it once per name."""
    tag, name = spec["tag"], spec["name"]
    missing = [item for item in spec["objects"] if bpy.data.objects.get(item) is None]
    if missing:
        raise MissingResourceError(f"No object named '{missing[0][:60]}' to receive resource {tag}")
    material = _find_pinned(tag, name)
    if material is None:
        if spec.get("blend"):
            material = _append_material(handler, spec["blend"], spec["datablock"])
            material.name = name
        else:
            params = {"name": name, **({"color": spec["color"]} if spec.get("color") else {})}
            created = handler.handle("material.create", params, sync_settings=False)
            material = bpy.data.materials[created["name"]]
            shader = next((node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED"), None)
            for key, value in spec.get("surface", {}).items():
                if shader is not None:
                    shader.inputs[key.capitalize()].default_value = value
                setattr(material, key, value)  # how the viewport shows it
            if spec.get("maps"):
                maps = {
                    role: {**MAP_DEFAULTS.get(role, {}), **spec.get("options", {}).get(role, {}), "path": path}
                    for role, path in spec["maps"].items()
                }
                handler.handle("material.set_texture_set", {"name": material.name, "maps": maps}, sync_settings=False)
        material[RESOURCE_TAG] = tag
        material[FINGERPRINT_TAG] = fingerprint(material)
    for item in spec["objects"]:
        handler.handle("material.assign", {"object": item, "material": material.name}, sync_settings=False)
    return {"material": material.name, "resource": tag, "objects": spec["objects"]}


def _segment_distances(points, heads, tails):
    """Distance of every point to every bone, as (points, bones)."""
    import numpy

    axis = tails - heads
    length = numpy.maximum((axis**2).sum(axis=1), 1e-12)
    offset = points[:, None, :] - heads[None, :, :]
    along = numpy.clip((offset * axis[None]).sum(axis=2) / length[None], 0.0, 1.0)
    return numpy.linalg.norm(offset - along[..., None] * axis[None], axis=2)


def _bind(obj, rig, weights: str) -> dict:
    """Deform a mesh with an armature, keeping its weights or computing deterministic ones by distance."""
    import numpy

    bones = [bone for bone in rig.data.bones if bone.use_deform]
    if not bones:
        raise ValueError(f"Skeleton '{rig.name}' has no deforming bones")
    names = {bone.name for bone in bones}
    if weights == "keep":
        if not names.intersection(group.name for group in obj.vertex_groups):
            raise ValueError(f"'{obj.name}' has no vertex groups named after bones of '{rig.name}'; use weights 'auto'")
    else:
        vertices = numpy.empty(len(obj.data.vertices) * 3)
        obj.data.vertices.foreach_get("co", vertices)
        world = numpy.array(obj.matrix_world)
        points = vertices.reshape(-1, 3) @ world[:3, :3].T + world[:3, 3]
        heads = numpy.array([rig.matrix_world @ bone.head_local for bone in bones])
        tails = numpy.array([rig.matrix_world @ bone.tail_local for bone in bones])
        distance = _segment_distances(points, heads, tails)
        nearest = numpy.argsort(distance, axis=1, kind="stable")[:, :4]
        chosen = numpy.take_along_axis(distance, nearest, axis=1)
        scale = max(float(numpy.ptp(points, axis=0).max()) * 0.03, 1e-6)
        share = numpy.exp(-(chosen - chosen[:, :1]) / scale)
        share[share < 0.02] = 0.0
        share /= share.sum(axis=1, keepdims=True)
        for name in names:
            if group := obj.vertex_groups.get(name):
                obj.vertex_groups.remove(group)
        groups = [obj.vertex_groups.new(name=bone.name) for bone in bones]
        for index, (owners, values) in enumerate(zip(nearest.tolist(), share.tolist(), strict=True)):
            for bone, value in zip(owners, values, strict=True):
                if value > 0:
                    groups[bone].add([index], value, "REPLACE")
    used = {group.index for group in obj.vertex_groups if group.name in names}
    unweighted = sum(1 for v in obj.data.vertices if not any(g.group in used and g.weight > 0 for g in v.groups))
    placed = obj.matrix_world.copy()
    obj.parent = rig
    obj.matrix_world = placed
    modifier = obj.modifiers.new("Armature", "ARMATURE")
    modifier.object = rig
    return {"object": obj.name, "unweighted_vertices": unweighted}


def append_resource(handler: CommandHandler, spec: dict) -> dict:
    """Bring a pinned mesh or skeleton into the scene, and bind meshes to the skeleton if asked."""
    bind = [bpy.data.objects.get(name) for name in spec["bind"]]
    for name, obj in zip(spec["bind"], bind, strict=True):
        if obj is None or obj.type != "MESH":
            raise MissingResourceError(f"No mesh named '{name[:60]}' to bind to resource {spec['tag']}")
        if any(modifier.type == "ARMATURE" for modifier in obj.modifiers):
            raise ValueError(f"'{obj.name}' is already bound to an armature")
    params = {"filepath": spec["path"], **({"names": spec["names"]} if spec["names"] else {})}
    if not spec["path"].lower().endswith(".blend"):
        params.pop("names", None)
    known = set(bpy.data.objects)
    handler.handle("import.file", params, sync_settings=False)
    added = [obj for obj in bpy.data.objects if obj not in known]
    for obj in added:
        obj[RESOURCE_TAG] = spec["tag"]
    rig = next((obj for obj in added if obj.type == "ARMATURE"), None)
    if bind and rig is None:
        raise ValueError(f"Resource {spec['tag']} holds no armature to bind to")
    bpy.context.view_layer.update()
    return {
        "resource": spec["tag"],
        "objects": sorted(obj.name for obj in added),
        "armature": rig.name if rig else None,
        "bound": [_bind(obj, rig, spec["weights"]) for obj in bind],
    }


def check_bindings(bindings: list[dict]) -> dict:
    """Refuse delivery if a pinned material was replaced or edited after it was applied."""
    for binding in bindings:
        tag = binding["tag"]
        used = {slot.material for obj in bpy.data.objects for slot in obj.material_slots if slot.material}
        carriers = [item for item in used if item.get(RESOURCE_TAG) == tag]
        if not carriers and binding.get("optional"):
            continue
        if not carriers:
            raise BridgeError("conflict", f"No object uses the mandatory resource {tag} any more")
        for material in carriers:
            if fingerprint(material) != material.get(FINGERPRINT_TAG):
                raise BridgeError(
                    "conflict", f"Material '{material.name}' of resource {tag} was edited after it was applied"
                )
        for item in binding["objects"]:
            obj = bpy.data.objects.get(item)
            if obj is None:
                continue  # renamed or consumed by a later step; the carrier check above still holds
            if not any(slot.material and slot.material.get(RESOURCE_TAG) == tag for slot in obj.material_slots):
                raise BridgeError("conflict", f"Object '{obj.name}' no longer has the mandatory resource {tag}")
    return {"checked": [binding["tag"] for binding in bindings]}


def _run_recipe(handler: CommandHandler, recipe: dict) -> Any:
    _, values = handler.prepare(
        "python.execute",
        {key: recipe[key] for key in ("code", "script_path", "args") if recipe.get(key) is not None},
        sync_settings=False,
    )
    code, _ = handler.executor.prepare_source(values)
    outcome = handler.executor.run_code(code, handler.executor.make_namespace(values.get("args", {})), 0)
    if outcome.get("error"):
        raise BridgeError("command_failed", f"Recipe {recipe['id']} failed: {outcome['error']}"[:600])
    result = outcome.get("result")
    if isinstance(result, dict) and "recipe_error" in result:
        raise BridgeError("invalid_arguments", f"Recipe {recipe['id']}: {result['recipe_error']}"[:600])
    return result


# 3x5 digits, one bit pattern per row, for numbering the cells of a sheet.
_GLYPHS = {
    "0": (7, 5, 5, 5, 7),
    "1": (2, 6, 2, 2, 7),
    "2": (7, 1, 7, 4, 7),
    "3": (7, 1, 7, 1, 7),
    "4": (5, 5, 7, 1, 1),
    "5": (7, 4, 7, 1, 7),
    "6": (7, 4, 7, 5, 7),
    "7": (7, 1, 1, 1, 1),
    "8": (7, 5, 7, 5, 7),
    "9": (7, 5, 7, 1, 7),
}


def _draw_number(sheet, number: int, left: int, top: int, scale: int) -> None:
    """Write a white number on a dark box, its upper left corner at (left, top) counted from the sheet's bottom."""
    text = str(number)
    width, height = (len(text) * 4 + 1) * scale, 7 * scale
    sheet[top - height : top, left : left + width] = (0.02, 0.02, 0.02, 1.0)
    for place, character in enumerate(text):
        for row, bits in enumerate(_GLYPHS[character]):
            for column in range(3):
                if bits >> (2 - column) & 1:
                    x = left + (1 + place * 4 + column) * scale
                    y = top - (2 + row) * scale
                    sheet[y : y + scale, x : x + scale] = 1.0


def _cell_pixels(path: str, size: int):
    import numpy

    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if width <= 0 or height <= 0:
            raise ValueError(f"Blender cannot decode {os.path.basename(path)}")
        factor = size / max(width, height)
        image.scale(max(1, int(width * factor)), max(1, int(height * factor)))
        width, height = image.size
        pixels = numpy.empty(width * height * image.channels, dtype=numpy.float32)
        image.pixels.foreach_get(pixels)
        pixels = pixels.reshape(height, width, image.channels)
        rgba = numpy.ones((height, width, 4), dtype=numpy.float32)
        rgba[..., :3] = pixels[..., :3] if image.channels >= 3 else pixels[..., :1]
        return rgba
    finally:
        bpy.data.images.remove(image)


def contact_sheet(handler: CommandHandler, spec: dict) -> dict:
    """Tile resource images and material previews into one picture for a person to review."""
    import base64

    import numpy

    cells, size = spec["cells"][:MAX_CELLS], spec.get("cell", 256)
    columns = min(len(cells), max(1, math.ceil(math.sqrt(len(cells)))))
    rows = math.ceil(len(cells) / columns)
    sheet = numpy.zeros((rows * size, columns * size, 4), dtype=numpy.float32)
    sheet[...] = (0.18, 0.18, 0.18, 1.0)
    legend = []
    with tempfile.TemporaryDirectory(prefix="blender-mcp-sheet-") as directory:
        for index, cell in enumerate(cells):
            if "image" in cell:
                path = handler.policy.validate_filepath(os.path.realpath(cell["image"]))
            else:
                material = apply_preview_material(handler, cell["material"])
                # Rendered into the sheet's own folder, so path restrictions on previews are not widened.
                handler._authorize("material.preview")
                report = material_preview.preview(
                    {
                        "material": material,
                        "resolution": max(64, min(size, 1024)),
                        "include_images": True,
                        "max_bytes": 5_000_000,
                    },
                    policy=handler.policy,
                )
                path = os.path.join(directory, f"{index}.png")
                with open(path, "wb") as handle:
                    handle.write(base64.b64decode(report["views"][0]["png_base64"]))
            picture = _cell_pixels(path, size)
            row, column = index // columns, index % columns
            height, width = picture.shape[:2]
            top = (rows - 1 - row) * size + (size - height) // 2  # image rows run bottom-up
            left = column * size + (size - width) // 2
            sheet[top : top + height, left : left + width] = picture
            entry = {"row": row + 1, "column": column + 1, "label": cell["label"]}
            if "number" in cell:
                entry["number"] = cell["number"]
                _draw_number(sheet, cell["number"], column * size, (rows - row) * size, max(2, size // 64))
            legend.append(entry)
    output = handler.policy.prepare_output_path(spec["output"], (".png",))
    image = bpy.data.images.new("mcp-contact-sheet", columns * size, rows * size, alpha=True)
    try:
        image.pixels.foreach_set(sheet.ravel())
        image.filepath_raw = output
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)
    return {"output": output, "size": [columns * size, rows * size], "legend": legend}


def apply_preview_material(handler: CommandHandler, spec: dict) -> str:
    """Build a resource's material on a throwaway object, so a preview can render it."""
    mesh = bpy.data.meshes.new("mcp-sheet-holder")
    holder = bpy.data.objects.new("mcp-sheet-holder", mesh)
    bpy.context.scene.collection.objects.link(holder)
    try:
        applied = apply_material(handler, {**spec, "objects": [holder.name]})
        return str(applied["material"])
    finally:
        bpy.data.objects.remove(holder)
        bpy.data.meshes.remove(mesh)


def _perform(handler: CommandHandler, operation: dict) -> Any:
    if "command" in operation:
        return handler.handle(operation["command"], operation.get("params", {}), sync_settings=False)
    if "recipe" in operation:
        return _run_recipe(handler, operation["recipe"])
    if "apply_material" in operation:
        return apply_material(handler, operation["apply_material"])
    if "append_resource" in operation:
        return append_resource(handler, operation["append_resource"])
    if "check_bindings" in operation:
        return check_bindings(operation["check_bindings"])
    if "contact_sheet" in operation:
        return contact_sheet(handler, operation["contact_sheet"])
    raise ValueError("Unknown pipeline operation")


def _keep_unused() -> None:
    """Saving drops datablocks nothing uses yet, such as a material a later step will assign."""
    for kind in ("materials", "node_groups", "images", "actions", "worlds"):
        for item in getattr(bpy.data, kind):
            if not item.users and getattr(item, "type", None) not in {"RENDER_RESULT", "COMPOSITING"}:
                item.use_fake_user = True


def _differences(result: Any, expect: dict | None) -> str | None:
    """What an operation returned that is not what the caller expected, or None. Only named result fields count."""
    if not expect:
        return None
    if not isinstance(result, dict):
        return "the operation returned no fields to compare"
    wrong = [
        f"{key}: expected {value}, got {result.get(key)}" for key, value in expect.items() if result.get(key) != value
    ]
    return "; ".join(wrong)[:600] or None


def _digest(result: Any) -> dict:
    """The part of an operation's result a replay keeps: its hash fields and the names of the rest."""
    if not isinstance(result, dict):
        return {"type": type(result).__name__}
    return {
        "hashes": {k: v for k, v in result.items() if k.endswith("_hash") and isinstance(v, str) and len(v) <= 80},
        "keys": sorted(result)[:30],
    }


def _run_reporting(handler: CommandHandler, request: dict) -> dict:
    """Like `run`, but the step ends with a report instead of an exception when an operation fails or returns other
    values than its `expect` says, so a caller replaying a long list learns which operation stopped it and what the
    earlier ones returned. Nothing is saved after a stop."""
    results: list[dict] = []
    failed: dict | None = None
    for index, operation in enumerate(request["operations"]):
        try:
            result = _perform(handler, operation)
        except Exception as exc:  # reported with its place in the list, the same code the caller would have seen
            error = command_error(exc, "pipeline.step", None)
            failed = {"operation": index, "code": error.code, "error": str(error)[:600]}
            break
        results.append(_digest(result))
        if (difference := _differences(result, operation.get("expect"))) is not None:
            failed = {"operation": index, "code": "diverged", "error": difference}
            break
    if failed is None and (target := request.get("save_to")):
        _keep_unused()
        project.save({"filepath": target}, policy=handler.policy, protect_source=True)
    return {"results": results, "failed": failed, "blender_version": str(bpy.app.version_string)}


def run(handler: CommandHandler, request: dict) -> dict:
    """Perform the operations in order, stopping at the first failure, then save the scene if asked."""
    if request.get("start_empty"):
        bpy.ops.wm.read_factory_settings(use_empty=True)
    if request.get("report_failure"):
        return _run_reporting(handler, request)
    results = [_perform(handler, operation) for operation in request["operations"]]
    if target := request.get("save_to"):
        _keep_unused()
        project.save({"filepath": target}, policy=handler.policy, protect_source=True)
    return {"results": results, "blender_version": str(bpy.app.version_string)}
