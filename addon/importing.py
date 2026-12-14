"""Bring local model files into the scene: glTF, FBX, OBJ, USD and .blend append.

Nothing is downloaded. A failed or refused import removes everything it added. Appended .blend
data can carry drivers; Blender's own "Auto Run Python Scripts" preference decides whether they run.
"""

from __future__ import annotations

import json
import os
import struct
from typing import TYPE_CHECKING
from urllib.parse import unquote

import bpy
from mathutils import Vector

from .policy import resolve_path
from .protocol import BridgeError, MissingResourceError, UnsupportedError

if TYPE_CHECKING:
    from .paths import PathPolicy

MAX_IMPORT_BYTES = 512 * 1024 * 1024
MAX_NAMES = 200
LISTED = 40
OPERATORS = {
    ".glb": ("import_scene", "gltf"),
    ".gltf": ("import_scene", "gltf"),
    ".fbx": ("import_scene", "fbx"),
    ".obj": ("wm", "obj_import"),
    ".usd": ("wm", "usd_import"),
    ".usda": ("wm", "usd_import"),
    ".usdc": ("wm", "usd_import"),
    ".usdz": ("wm", "usd_import"),
}
EXTENSIONS = (*OPERATORS, ".blend")
# Importer options that would change the scene itself, turned off where a Blender version has them.
KEEP_SCENE = {"usd_import": {"create_world_material": False, "set_frame_range": False}}
# Datablock collections an importer may add to; used to undo a failed import completely.
DATA = (
    "objects",
    "collections",
    "meshes",
    "curves",
    "armatures",
    "cameras",
    "lights",
    "materials",
    "textures",
    "images",
    "node_groups",
    "actions",
    "libraries",
)


def _resolve(filepath: str, policy: PathPolicy) -> str:
    if "://" in filepath:
        raise ValueError("Import needs a local file; nothing is downloaded")
    resolved = policy.validate_filepath(resolve_path(filepath, str(bpy.data.filepath)))
    if not resolved.lower().endswith(EXTENSIONS):
        raise ValueError(f"Unsupported import format; use one of: {', '.join(EXTENSIONS)}")
    if not os.path.isfile(resolved):
        raise MissingResourceError(f"File not found: {os.path.basename(resolved)}")
    if os.path.getsize(resolved) > MAX_IMPORT_BYTES:
        raise ValueError(f"File exceeds {MAX_IMPORT_BYTES // (1024 * 1024)} MB")
    return resolved


def _gltf_uris(path: str) -> list[str]:
    """Files a glTF asks the importer to read, from its JSON text or the JSON chunk of a GLB."""
    with open(path, "rb") as file:
        if path.lower().endswith(".glb"):
            header = file.read(20)
            if len(header) < 20 or header[:4] != b"glTF":
                raise ValueError("Not a valid GLB file")
            data = file.read(struct.unpack_from("<I", header, 12)[0])
        else:
            data = file.read()
    try:
        document = json.loads(data)
        entries = [*document.get("buffers", []), *document.get("images", [])]
        return [entry["uri"] for entry in entries if "uri" in entry and not entry["uri"].startswith("data:")]
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("Not a valid glTF file") from exc


def _check_references(path: str, policy: PathPolicy) -> None:
    """With restricted file access, refuse a glTF that points outside the approved folders."""
    if policy.restricts_outputs and path.lower().endswith((".gltf", ".glb")):
        for uri in _gltf_uris(path):
            policy.validate_filepath(os.path.realpath(os.path.join(os.path.dirname(path), unquote(uri))))


def _snapshot() -> dict[str, set]:
    return {kind: set(getattr(bpy.data, kind)) for kind in DATA}


def _added(before: dict[str, set], kind: str) -> list:
    return [item for item in getattr(bpy.data, kind) if item not in before[kind]]


def _remove_added(before: dict[str, set]) -> None:
    for kind in DATA:
        collection = getattr(bpy.data, kind)
        for item in _added(before, kind):
            collection.remove(item)


def _check_loaded_files(before: dict[str, set], policy: PathPolicy) -> None:
    """Images and libraries the new data points at must be readable under the same rules."""
    if not policy.restricts_outputs:
        return
    for image in _added(before, "images"):
        if image.source in {"FILE", "SEQUENCE", "MOVIE", "TILED"} and image.filepath and not image.packed_file:
            policy.validate_filepath(os.path.realpath(str(bpy.path.abspath(image.filepath))))
    for library in _added(before, "libraries"):
        policy.validate_filepath(os.path.realpath(str(bpy.path.abspath(library.filepath))))


def _append(path: str, names: list[str] | None) -> tuple[list, list]:
    with bpy.data.libraries.load(path, link=False) as (source, _target):
        objects, collections = list(source.objects), list(source.collections)
    if not names:
        raise ValueError(
            "A .blend file needs 'names': objects or collections to append. It holds collections "
            f"[{', '.join(collections[:20]) or 'none'}] and objects [{', '.join(objects[:30]) or 'none'}]"
        )
    wanted_collections = [name for name in names if name in collections]
    wanted_objects = [name for name in names if name in objects and name not in collections]
    if missing := [name for name in names if name not in objects and name not in collections]:
        raise MissingResourceError(f"The file has no object or collection named '{missing[0][:60]}'")
    with bpy.data.libraries.load(path, link=False) as (source, target):
        target.objects = wanted_objects
        target.collections = wanted_collections
    return [item for item in target.objects if item], [item for item in target.collections if item]


def _run_operator(path: str) -> None:
    extension = os.path.splitext(path)[1].lower()
    module, name = OPERATORS[extension]
    operator = getattr(getattr(bpy.ops, module), name)
    try:
        operator.get_rna_type()
    except (AttributeError, KeyError) as exc:
        raise UnsupportedError(f"This Blender has no {extension} importer") from exc
    available = operator.get_rna_type().properties.keys()
    options = {key: value for key, value in KEEP_SCENE.get(name, {}).items() if key in available}
    try:
        result = operator(filepath=path, **options)
    except RuntimeError as exc:
        raise BridgeError("command_failed", f"Blender could not import this file: {str(exc)[:200]}") from exc
    if "CANCELLED" in result:
        raise BridgeError("command_failed", "Blender cancelled the import")


def _bounds(objects: list) -> dict | None:
    points = [obj.matrix_world @ Vector(corner) for obj in objects if obj.type == "MESH" for corner in obj.bound_box]
    if not points:
        return None
    low = [min(point[axis] for point in points) for axis in range(3)]
    high = [max(point[axis] for point in points) for axis in range(3)]
    return {
        "min": [round(value, 4) for value in low],
        "max": [round(value, 4) for value in high],
        "size": [round(high[axis] - low[axis], 4) for axis in range(3)],
    }


def _destination(name: str | None):
    scene = bpy.context.scene
    if not name:
        return scene.collection
    collection = bpy.data.collections.get(name)
    if collection is None:
        collection = bpy.data.collections.new(name)
    if collection is not scene.collection and collection not in scene.collection.children_recursive:
        scene.collection.children.link(collection)
    return collection


def import_file(params: dict, *, policy: PathPolicy) -> dict:
    path = _resolve(params["filepath"], policy)
    names = params.get("names")
    if names is not None:
        if not path.lower().endswith(".blend"):
            raise ValueError("'names' applies to .blend files only")
        if len(names) > MAX_NAMES or not all(isinstance(name, str) and name for name in names):
            raise ValueError(f"'names' lists up to {MAX_NAMES} object or collection names")
    if bpy.context.mode != "OBJECT":
        raise BridgeError("conflict", "Leave edit, sculpt or pose mode before importing")
    _check_references(path, policy)

    before = _snapshot()
    appended_collections: list = []
    try:
        if path.lower().endswith(".blend"):
            appended, appended_collections = _append(path, names)
        else:
            _run_operator(path)
            appended = []
        _check_loaded_files(before, policy)
        added = _added(before, "objects")
        if not added:
            raise ValueError("The import added no objects")
        destination = _destination(params.get("collection"))
        # Appended data is not in the scene yet; importers drop objects in the active collection.
        for collection in appended_collections:
            if collection not in destination.children_recursive:
                destination.children.link(collection)
        inside = {obj for collection in appended_collections for obj in collection.all_objects}
        for obj in added:
            if obj in inside:
                continue
            if obj in appended or not obj.users_collection:
                destination.objects.link(obj)
            elif params.get("collection"):
                for holder in list(obj.users_collection):
                    holder.objects.unlink(obj)
                destination.objects.link(obj)
    except Exception:
        _remove_added(before)
        raise

    roots = [obj for obj in added if obj.parent not in added]
    factor = params.get("scale")
    offset = Vector(params.get("location") or (0.0, 0.0, 0.0))
    for obj in roots:
        if factor is not None:
            obj.location = obj.location * factor
            obj.scale = obj.scale * factor
        obj.location = obj.location + offset
    bpy.context.view_layer.update()

    types: dict[str, int] = {}
    for obj in added:
        types[obj.type] = types.get(obj.type, 0) + 1
    missing = [
        image.name
        for image in _added(before, "images")
        if image.source == "FILE"
        and not image.packed_file
        and not os.path.isfile(str(bpy.path.abspath(image.filepath)))
    ]
    result = {
        "filepath": path,
        "object_count": len(added),
        "types": types,
        "roots": sorted(obj.name for obj in roots)[:LISTED],
        "objects": sorted(obj.name for obj in added)[:LISTED],
        "materials": sorted(item.name for item in _added(before, "materials"))[:LISTED],
        "image_count": len(_added(before, "images")),
        "bounds": _bounds(added),
    }
    if params.get("collection"):
        result["collection"] = params["collection"]
    if missing:
        result["missing_images"] = missing[:LISTED]
    return result
