# mcp:include _shared/sprite_io.py
"""Describe a scene as compact, comparable data: what is there, and a hash of each part. Read-only, writes no files.

Compare two summaries to see what changed between saved versions. The hashes are the same after saving and loading and
in another Blender process.

Args:
    objects (list[str]): Objects (with children) or collections to describe. Default: every object of the scene
    max_objects (int): Refuse more objects than this, 1 to 2000. Default: 500

Result:
    format ("blender-mcp-summary/1")
    objects: {name: {type, data, parent, collections, transform {location, rotation, scale}, dimensions, vertices,
        triangles, geometry_hash, uv_hash, materials, vertex_groups, weights_hash, modifiers [{name, type, hash}],
        regions}}
    materials: {name: {hash, color, images}}; images: {name: {size, hash}}
    armatures: {object name: {bones, hash}}; actions: {name: {range, channels, keys, hash}}
    totals: {objects, meshes, vertices, triangles, materials, images, image_pixels, actions}

transform is relative to the parent, in object space (rotation as a quaternion). vertices and triangles count the
evaluated mesh at the current frame; geometry_hash covers the mesh and shape keys before modifiers, so posing a rig
does not change it. An object without a mesh has null there. regions is the digest of its semantic annotations, or
null. An image whose file is missing has a null hash. Invalid input returns {"recipe_error": reason}.
"""

import bpy
import numpy as np

FORMAT = "blender-mcp-summary/1"


def region_data(obj):
    """Custom properties that carry semantic regions, on the object or its data."""
    found = {}
    for owner, label in ((obj, "object"), (obj.data, "data")):
        for key in owner.keys() if owner is not None else ():
            if "region" in key.lower() and key.startswith("mcp"):
                value = owner[key]
                found[f"{label}.{key}"] = rounded(value.to_dict() if hasattr(value, "to_dict") else value)
    return digest_of(found) if found else None


def action_curves(action):
    """Every F-curve with the name of the slot it animates, for the old and the layered action data."""
    curves = []
    for layer in getattr(action, "layers", ()):
        for strip in layer.strips:
            for bag in getattr(strip, "channelbags", ()):
                slot = getattr(bag, "slot", None)
                curves += [(slot.identifier if slot else "", curve) for curve in bag.fcurves]
    if not curves:
        curves = [("", curve) for curve in getattr(action, "fcurves", ())]
    return curves


def describe_action(action):
    channels, keys = [], 0
    for slot, curve in action_curves(action):
        points = [
            [
                rounded(list(point.co)),
                point.interpolation,
                rounded([*point.handle_left, *point.handle_right]) if point.interpolation == "BEZIER" else None,
            ]
            for point in curve.keyframe_points
        ]
        keys += len(points)
        channels.append([slot, curve.data_path, curve.array_index, points])
    channels.sort(key=lambda item: item[:3])
    return {
        "range": rounded(list(action.frame_range), 3),
        "channels": len(channels),
        "keys": keys,
        "hash": digest_of(channels),
    }


def describe_armature(obj):
    bones = [
        [bone.name, bone.parent.name if bone.parent else None, rounded(list(bone.head_local)),
         rounded(list(bone.tail_local)), rounded([list(row) for row in bone.matrix_local], 4), bool(bone.use_deform)]
        for bone in sorted(obj.data.bones, key=lambda item: item.name)
    ]  # fmt: skip
    return {"bones": len(bones), "hash": digest_of(bones)}


def material_color(material):
    """The base colour as display hex, or None when a texture or other nodes make it."""
    if material.node_tree is None:
        value = material.diffuse_color
    else:
        node = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        node = node or next((n for n in material.node_tree.nodes if n.type in {"EMISSION", "BSDF_DIFFUSE"}), None)
        socket = node.inputs[0] if node else None
        if socket is None or socket.is_linked:
            return None
        value = socket.default_value
    return to_hex(np.rint(srgb_encode(np.array(value[:3], dtype=float)) * 255))


def weights_digest(obj):
    if obj.type != "MESH" or not obj.vertex_groups:
        return None
    names = [group.name for group in obj.vertex_groups]
    rows = [
        sorted([names[g.group], rounded(g.weight, 4)] for g in vertex.groups if g.weight > 0 and g.group < len(names))
        for vertex in obj.data.vertices
    ]
    return digest_of(rows)


def describe_object(obj, depsgraph):
    location, rotation, scale = obj.matrix_basis.decompose()
    if rotation.w < 0:  # q and -q are the same turn
        rotation = -rotation
    evaluated = obj.evaluated_get(depsgraph)
    vertices = triangles = geometry = uv = None
    if obj.type in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
        mesh = evaluated.to_mesh()
        if mesh is not None:
            vertices = len(mesh.vertices)
            totals = read_array(mesh.polygons, "loop_total", np.int32)
            triangles = int((totals - 2).sum())
            if obj.type != "MESH":
                geometry, uv = mesh_hashes(mesh)
            evaluated.to_mesh_clear()
    if obj.type == "MESH":
        geometry, uv = mesh_hashes(obj.data)
    return {
        "type": obj.type,
        **({"collision": True} if obj.get("mcp_collision") else {}),  # made by collision-proxy, not for looking at
        "data": obj.data.name if obj.data else None,
        "parent": f"{obj.parent.name}/{obj.parent_bone}"
        if obj.parent and obj.parent_bone
        else obj.parent.name
        if obj.parent
        else None,
        "collections": sorted(collection.name for collection in obj.users_collection),
        "transform": {
            "location": rounded(list(location), 4),
            "rotation": rounded(list(rotation), 4),
            "scale": rounded(list(scale), 4),
        },
        "dimensions": rounded(list(obj.dimensions), 4),
        "vertices": vertices,
        "triangles": triangles,
        "geometry_hash": geometry,
        "uv_hash": uv,
        "materials": [slot.material.name if slot.material else None for slot in obj.material_slots],
        "vertex_groups": sorted(group.name for group in obj.vertex_groups) if obj.type == "MESH" else [],
        "weights_hash": weights_digest(obj),
        "modifiers": [
            {"name": m.name, "type": m.type, "hash": digest_of(settings_of(m, ("is_active", "execution_time")))}
            for m in obj.modifiers
        ],
        "regions": region_data(obj),
    }


def asset_summary(args):
    if unknown := sorted(set(args) - {"objects", "max_objects"}):
        raise ValueError(f"Unknown argument: {unknown[0]}")
    names, most = args.get("objects"), whole(args.get("max_objects", 500), "max_objects", 1, 2000)
    if names is None:
        chosen = {obj.name: obj for obj in bpy.context.scene.objects}
    else:
        if not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names):
            raise ValueError("'objects' must list object or collection names")
        chosen = {}
        for name in names:
            if name in bpy.data.objects:
                obj = bpy.data.objects[name]
                members = [obj, *obj.children_recursive]
            elif name in bpy.data.collections:
                members = bpy.data.collections[name].all_objects
            else:
                raise ValueError(f"No collection or object named {name!r}")
            chosen.update({obj.name: obj for obj in members})
    if len(chosen) > most:
        raise ValueError(f"{len(chosen)} objects is over max_objects {most}; describe fewer or raise it")
    depsgraph = bpy.context.evaluated_depsgraph_get()
    objects, materials, images, actions, armatures = {}, {}, {}, {}, {}
    used = {}
    for name in sorted(chosen):
        obj = chosen[name]
        objects[name] = describe_object(obj, depsgraph)
        for slot in obj.material_slots:
            if slot.material:
                used[slot.material.name] = slot.material
        if obj.type == "ARMATURE":
            armatures[name] = describe_armature(obj)
        owners = [obj, obj.data, getattr(obj.data, "shape_keys", None)]
        for data in (getattr(owner, "animation_data", None) for owner in owners if owner is not None):
            if data is None:
                continue
            strips = [strip.action for track in data.nla_tracks for strip in track.strips]
            for action in [data.action, *strips]:
                if action:
                    actions[action.name] = action
    if armatures or names is None:  # clips kept in the file for a rig are part of the asset, assigned or not
        actions.update({action.name: action for action in bpy.data.actions})
    for name in sorted(used):
        seen = {}
        materials[name] = {
            "hash": material_hash(used[name], seen),
            "color": material_color(used[name]),
            "images": sorted(seen),
        }
        images.update(seen)
    pictures = {
        name: {"size": [int(value) for value in images[name].size], "hash": image_hash(images[name])}
        for name in sorted(images)
    }
    meshes = [record for record in objects.values() if record["triangles"] is not None]
    return {
        "format": FORMAT,
        "objects": objects,
        "materials": materials,
        "images": pictures,
        "armatures": armatures,
        "actions": {name: describe_action(actions[name]) for name in sorted(actions)},
        "totals": {
            "objects": len(objects),
            "meshes": len(meshes),
            "vertices": sum(record["vertices"] for record in meshes),
            "triangles": sum(record["triangles"] for record in meshes),
            "materials": len(materials),
            "images": len(images),
            "image_pixels": sum(item["size"][0] * item["size"][1] for item in pictures.values()),
            "actions": len(actions),
        },
    }


try:
    __result__ = asset_summary(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
