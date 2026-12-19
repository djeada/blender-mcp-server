"""Validate and replace the Blender data produced by one recipe call.

Included by landscape recipes. Validation and planning are read-only until the recipe publishes its work.
"""

import array
import hashlib
import json
import math
import os
from typing import Any

import bpy

OWNER = "mcp_recipe"  # custom property on what a recipe makes: {recipe, run, sig}
UNSTABLE = {"location", "width", "height", "dimensions", "select", "hide", "show_options", "show_preview"}
UNSTABLE |= {"show_texture", "width_hidden", "show_expanded", "is_active", "is_override_data", "color_ramp"}


def run_hash(params):
    """Same arguments, same hash. on_exists says what to do with old output; it is not part of what is built."""
    spec = {key: value for key, value in params.items() if key != "on_exists"}
    return hashlib.sha1(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:12]


def plain(value):
    if isinstance(value, float):
        return round(value, 5)
    if isinstance(value, (bool, int, str)):
        return value
    try:
        items = [plain(entry) for entry in value]
    except TypeError:
        return str(value)
    return sorted(items, key=str) if isinstance(value, set) else items


def settings_of(struct):
    """Collect stable modifier and node settings in Blender's property order."""
    settings = []
    for prop in struct.bl_rna.properties:
        key = prop.identifier
        if key == "rna_type" or key in UNSTABLE or prop.type in ("POINTER", "COLLECTION"):
            continue
        value = getattr(struct, key)
        if key == "filepath" and value:
            # Saving a blend can rewrite the Ocean cache path to //... without changing its location.
            value = os.path.normpath(bpy.path.abspath(value))
        settings.append((key, plain(value)))
    return settings


def mesh_digest(mesh, legacy):
    """Keep the original byte order for projects created before topology and artist attributes were checked."""
    digest = hashlib.sha1()
    points = array.array("f", [0]) * (3 * len(mesh.vertices))
    mesh.vertices.foreach_get("co", points)
    digest.update(points)
    digest.update(str(len(mesh.polygons)).encode())
    if legacy:
        return digest
    for entries, field in ((mesh.loops, "vertex_index"), (mesh.polygons, "loop_start")):
        indices = array.array("i", [0]) * len(entries)
        entries.foreach_get(field, indices)
        digest.update(indices)
    fields = {
        "FLOAT": ("value", 1),
        "FLOAT2": ("vector", 2),
        "FLOAT_VECTOR": ("vector", 3),
        "FLOAT_COLOR": ("color", 4),
        "BYTE_COLOR": ("color", 4),
    }
    for attr in sorted(mesh.attributes, key=lambda a: a.name):
        if attr.name.startswith(".") or attr.name == "position" or attr.data_type not in fields:
            continue
        field, width = fields[attr.data_type]
        digest.update(repr((attr.name, attr.domain, attr.data_type)).encode())
        values = array.array("f", [0]) * (width * len(attr.data))
        attr.data.foreach_get(field, values)
        digest.update(values)
    return digest


def edit_signature(item, *, legacy=False, meshes=None):
    """Fingerprint geometry, modifiers or shader settings. Transforms are deliberately independent."""
    digest = hashlib.sha1()
    if isinstance(item, bpy.types.Object) and item.type == "MESH":
        # A scatter may have thousands of linked copies. The modifiers still belong to each object.
        if meshes is not None and item.data in meshes:
            digest = meshes[item.data].copy()
        else:
            digest = mesh_digest(item.data, legacy)
            if meshes is not None:
                meshes[item.data] = digest.copy()
        for modifier in item.modifiers:
            digest.update(repr(settings_of(modifier)).encode())
    elif isinstance(item, bpy.types.Material) and item.node_tree is not None:
        tree = item.node_tree
        for node in sorted(tree.nodes, key=lambda entry: entry.name):
            digest.update(repr(settings_of(node)).encode())
            for socket in node.inputs:
                if hasattr(socket, "default_value") and not socket.is_linked:
                    digest.update(repr(plain(socket.default_value)).encode())
            ramp = getattr(node, "color_ramp", None)
            if ramp is not None:
                digest.update(repr([(plain(e.position), plain(e.color)) for e in ramp.elements]).encode())
        links = [
            (k.from_node.name, k.from_socket.identifier, k.to_node.name, k.to_socket.identifier) for k in tree.links
        ]
        digest.update(repr(sorted(links)).encode())
    return digest.hexdigest()[:12]


def drop_object(obj):
    data = obj.data
    bpy.data.objects.remove(obj)
    if isinstance(data, bpy.types.Mesh) and data.users == 0:
        bpy.data.meshes.remove(data)


class RecipeOutput:
    """Check all requested names before touching the scene, including the members of a prior collection."""

    def __init__(
        self,
        recipe: str,
        params: dict,
        *,
        object_name: str | None = None,
        material_name: str | None = None,
        collection_name: str | None = None,
        variants: bool = False,
    ):
        mode = params.get("on_exists", "error")
        if mode not in ("error", "replace"):
            raise ValueError("on_exists must be one of error, replace")
        self.recipe = recipe
        self.run = run_hash(params)
        self.previous: dict[str, Any] = {}
        self.members: dict[str, Any] = {}
        for kind, name, data in (
            ("object", object_name, bpy.data.objects),
            ("material", material_name, bpy.data.materials),
            ("collection", collection_name, bpy.data.collections),
        ):
            if not name or (item := data.get(name)) is None:
                continue
            if mode == "error":
                message = (
                    f"'{name}' is already used by a collection" if variants else f"The {kind} '{name}' already exists"
                )
                raise ValueError(f"{message}; choose another name, delete it or pass on_exists replace")
            record = item.get(OWNER)
            if (
                not hasattr(record, "get")
                or record.get("recipe") != recipe
                or not record.get("run")
                or record.get("name", name) != name
            ):
                raise ValueError(f"The {kind} '{name}' was not made by {recipe}, so on_exists replace leaves it alone")
            if kind == "collection":
                self._check_members(item, record)
            else:
                self._check_signature(kind, item, record.get("sig"), legacy="version" not in record)
            self.previous[kind] = item

        if variants:
            # Other objects in the scene can still hold a name needed by a variant.
            inside = set(self.previous["collection"].objects) if "collection" in self.previous else set()
            for obj in bpy.data.objects:
                if obj.name.startswith(f"{collection_name}_") and obj not in inside:
                    raise ValueError(f"'{collection_name}' is already used by object '{obj.name}'; choose another name")

    def _check_signature(self, kind, item, expected, *, legacy=False, meshes=None):
        if getattr(item, "mode", "OBJECT") == "EDIT" or expected != edit_signature(item, legacy=legacy, meshes=meshes):
            raise ValueError(
                f"The {kind} '{item.name}' was edited after {self.recipe} made it, so on_exists replace keeps it; "
                "delete it yourself or choose another name"
            )

    def _check_members(self, collection, record):
        meshes = {}
        for obj in collection.objects:
            if obj.get("mcp_run") != record["run"]:
                continue
            # Blender duplicates custom properties along with the object. Only the original name belongs to us.
            if "version" in record:
                if obj.get("mcp_member") != obj.name:
                    continue
                self._check_signature("object", obj, obj.get("mcp_sig"), meshes=meshes)
            self.members[obj.name] = obj

    def mark(self, item, name=None):
        item[OWNER] = {
            "recipe": self.recipe,
            "run": self.run,
            "sig": edit_signature(item),
            "version": 2,
            "name": name or item.name,
        }

    def mark_member(self, obj, *, meshes=None):
        obj.pop(OWNER, None)  # A linked copy is not the output of the recipe that created its source.
        obj["mcp_run"] = self.run
        obj["mcp_member"] = obj.name
        obj["mcp_sig"] = edit_signature(obj, meshes=meshes)

    def publish(self, *, obj=None, material=None) -> dict:
        """Only retire the previous object and material after the new ones have been built successfully."""
        removed = []
        outputs = (("object", obj), ("material", material))
        for kind, item in outputs:
            if item is not None:
                self.mark(item, self.previous.get(kind, item).name)
        for kind, new in outputs:
            old = self.previous.get(kind)
            if old is None:
                continue
            name = old.name
            removed.append(f"{kind} '{name}'")
            if kind == "object":
                drop_object(old)
                new.data.name = name
            else:
                old.user_remap(new)
                bpy.data.materials.remove(old)
            new.name = name
        return {"replaced": {"removed": removed, "kept": []}} if removed else {}

    def prepare_collection(self, name: str) -> tuple[Any, dict]:
        """Reuse the collection so links to it and items added later survive a rebuild."""
        group = self.previous.get("collection")
        if group is None:
            group = bpy.data.collections.new(name)
            bpy.context.scene.collection.children.link(group)
            return group, {}
        for obj in self.members.values():
            drop_object(obj)
        added = len(group.objects) + len(group.children)
        kept = [f"collection '{name}': it also holds {added} item(s) added later"] if added else []
        removed = [f"{len(self.members)} objects of collection '{name}'"]
        return group, {"replaced": {"removed": removed, "kept": kept}}


def triangle_count(mesh):
    return sum(len(polygon.vertices) - 2 for polygon in mesh.polygons)


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)
