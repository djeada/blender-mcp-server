"""Export exactly the named objects as one game model with engine settings, checks and a JSON manifest.

Args:
    objects (list[str]): What to export, 1 to 64 objects. Or:
    collection (str): Export every mesh, armature and empty in this collection and its children. Scene Collection
        exports the whole scene.
    output_dir (str): Folder for the model and its manifest; must be inside the configured output roots.
    name (str): File name without extension. Default: the first object's or the collection's name
    engine (str): godot, unity, unreal or generic. Default: godot
    format (str): glb, gltf or fbx. Default: glb, or fbx for unity and unreal
    clips (list[str]): Actions to export, at most 64. Default: none, and the notes list the ones that would fit
    armature (bool): Include the armatures the meshes are bound to. Default: true
    lods (bool): Include <name>_LOD1, <name>_LOD2... of the objects. Default: true
    collisions (bool): Include the collision-proxy objects made from them. Default: true
    apply_modifiers (bool): Export meshes with their modifiers applied (Armature stays a skin). Default: true
    textures (str): embed, separate (files beside the model) or none. Default: embed (glb, fbx), separate (gltf)
    center_on (str): An exported object without a parent whose position becomes the file's origin. Default: positions
        as in the scene
    axes (dict): fbx only: {"forward", "up"}, each X, Y, Z, -X, -Y or -Z. Default: -Z forward, Y up
    scale (float): fbx only: extra scale, 0.0001 to 10000. Default: 1
    limits (dict): max_triangles (sum of the base objects), max_materials (per object), max_influences (default 4),
        max_texture_size, max_collision_triangles (default 255)
    exceptions (list[dict]): Accepted failures: {"check", "reason", "object" (optional)}
    dry_run (bool): Only check; write nothing and report failures instead of refusing. Default: false
    on_exists (str): error, or replace: overwrite the files an earlier export of this name listed. Default: error

Result:
    status (pass, warn, fail), exported, left_out (count, names, related), files, manifest, path, clips, checks
    (the ones not passed), counts, verified and notes.

Nothing outside the selection is written: the result names what was left out, and after a glb or gltf export the file
is read back and its nodes and animations compared with the list. An fbx is searched for its model names.
A check that fails (missing texture, unbound vertices, negative scale, a procedural material no engine can read, an
invalid collider, a limit) stops the export unless exceptions gives a reason. Files are written to a temporary folder
and moved into place together. Selection, visibility, names, actions, NLA, frame rate and transforms are put back.

The manifest <name>.export.json (format blender-mcp-export/1) holds objects, dimensions, clips with rate, range, loop
and events, collisions, lods, materials, checks, exceptions, settings and every file's sha256.
Units are meters. glTF is always Y up with the front on +Z (Blender's -Y). For godot, looping clips get the "-loop"
name ending its importer reads. The unity and unreal presets follow those engines' documentation; this project has not
run either engine on the result. Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import struct
import tempfile

import bmesh
import bpy
from mathutils import Matrix

FORMAT = "blender-mcp-export/1"
COLLISION = "mcp_collision"
ENGINES = {
    "godot": {"format": "glb", "tested": True},
    "unity": {"format": "fbx", "tested": False, "fbx": {"apply_scale_options": "FBX_SCALE_ALL"}},
    "unreal": {"format": "fbx", "tested": False, "fbx": {"apply_scale_options": "FBX_SCALE_NONE"}},
    "generic": {"format": "glb", "tested": True},
}
AXES = ("X", "Y", "Z", "-X", "-Y", "-Z")
LIMITS = {
    "max_triangles": None,
    "max_materials": None,
    "max_influences": 4,
    "max_texture_size": None,
    "max_collision_triangles": 255,
}
PROCEDURAL = {
    "TEX_NOISE",
    "TEX_VORONOI",
    "TEX_WAVE",
    "TEX_MAGIC",
    "TEX_MUSGRAVE",
    "TEX_CHECKER",
    "TEX_BRICK",
    "TEX_GRADIENT",
    "TEX_WHITE_NOISE",
    "TEX_SKY",
    "TEX_ENVIRONMENT",
    "TEX_GABOR",
    "TEX_COORD_GENERATED",
    "LAYER_WEIGHT",
    "FRESNEL",
    "AMBIENT_OCCLUSION",
    "NEW_GEOMETRY",
    "OBJECT_INFO",
    "WIREFRAME",
    "VALTORGB",
    "BEVEL",
}
MAX_LISTED = 50
BONE = re.compile(r'^pose\.bones\["([^"\\]+)"\]\.')


# --- arguments


def flag(params, key, default):
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    return value


def read_limits(given):
    if not isinstance(given, dict) or set(given) - set(LIMITS):
        raise ValueError(f"limits takes {', '.join(LIMITS)}")
    for key, value in given.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"limits.{key} must be a whole number above 0")
    return {**LIMITS, **given}


def read_exceptions(given):
    if not isinstance(given, list) or len(given) > 64:
        raise ValueError("exceptions must be a list of up to 64 entries")
    for entry in given:
        if (
            not isinstance(entry, dict)
            or set(entry) - {"check", "object", "reason"}
            or not isinstance(entry.get("check"), str)
            or not isinstance(entry.get("reason"), str)
            or not entry["reason"].strip()
        ):
            raise ValueError("Each exception is {check, reason, object (optional)} with a reason in words")
    return given


def settings_of(params):
    engine = params.get("engine", "godot")
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {', '.join(ENGINES)}")
    kind = params.get("format") or ENGINES[engine]["format"]
    if kind not in ("glb", "gltf", "fbx"):
        raise ValueError("format must be glb, gltf or fbx")
    textures = params.get("textures") or ("separate" if kind == "gltf" else "embed")
    if textures not in ("embed", "separate", "none"):
        raise ValueError("textures must be embed, separate or none")
    if kind == "glb" and textures == "separate":
        raise ValueError("A glb holds its textures; use format gltf or fbx for separate files")
    if kind == "gltf" and textures == "embed":
        raise ValueError("Use format glb to embed textures; gltf keeps them beside the model")
    axes, scale = params.get("axes"), params.get("scale")
    if kind != "fbx" and (axes is not None or scale is not None):
        raise ValueError("glTF fixes meters and Y up, so axes and scale apply only to format fbx")
    axes = axes or {"forward": "-Z", "up": "Y"}
    if not isinstance(axes, dict) or set(axes) != {"forward", "up"} or any(v not in AXES for v in axes.values()):
        raise ValueError(f"axes is {{forward, up}}, each one of {', '.join(AXES)}")
    if axes["forward"][-1] == axes["up"][-1]:
        raise ValueError("axes.forward and axes.up must be different axes")
    scale = 1.0 if scale is None else scale
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0.0001 <= scale <= 10000:
        raise ValueError("scale must be from 0.0001 to 10000")
    return {
        "engine": engine,
        "format": kind,
        "textures": textures,
        "axes": axes if kind == "fbx" else {"front": "+Z", "up": "Y"},
        "scale": float(scale),
        "units": "meters",
        "apply_modifiers": flag(params, "apply_modifiers", True),
        "center_on": params.get("center_on"),
    }


# --- scope


def tag_of(obj):
    raw = obj.get(COLLISION)
    return raw.to_dict() if hasattr(raw, "to_dict") else {}


def rig_of(obj):
    for modifier in obj.modifiers:
        if modifier.type == "ARMATURE" and modifier.object is not None:
            return modifier.object
    return None


def scope(params):
    """The objects to export by role. Only the request and what it names pulls anything in."""
    names, collection = params.get("objects"), params.get("collection")
    if (names is None) == (collection is None):
        raise ValueError("Give objects or collection, not both")
    if names is not None:
        if not isinstance(names, list) or not 1 <= len(names) <= 64 or len(set(names)) != len(names):
            raise ValueError("objects must list 1 to 64 different objects")
        asked = []
        for name in names:
            obj = bpy.data.objects.get(name) if isinstance(name, str) else None
            if obj is None:
                raise ValueError(f"No object named '{name}'")
            if obj.type not in ("MESH", "ARMATURE", "EMPTY"):
                raise ValueError(f"'{name}' is a {obj.type.lower()}; only meshes, armatures and empties are exported")
            asked.append(obj)
        default_name = names[0]
    else:
        whole = bpy.context.scene.collection
        found = whole if collection == whole.name else bpy.data.collections.get(collection)
        if found is None:
            raise ValueError(f"No collection named '{collection}'")
        asked = sorted((o for o in found.all_objects if o.type in ("MESH", "ARMATURE", "EMPTY")), key=lambda o: o.name)
        if not 1 <= len(asked) <= 256:
            raise ValueError(
                f"'{collection}' holds {len(asked)} meshes, armatures and empties; 1 to 256 can be exported"
            )
        default_name = collection
    lods = flag(params, "lods", True)
    collisions = flag(params, "collisions", True)
    armature = flag(params, "armature", True)
    lod_names = {
        o.name: o.name[: o.name.rindex("_LOD")]
        for o in bpy.data.objects
        if o.type == "MESH" and re.search(r"_LOD[1-9]\d?$", o.name)
    }
    roles = {}
    for obj in asked:
        if tag_of(obj):
            roles[obj] = "collision"
        elif obj.type == "MESH":
            roles[obj] = "lod" if bpy.data.objects.get(lod_names.get(obj.name, "")) in asked else "mesh"
        else:
            roles[obj] = obj.type.lower()
    if not lods:
        roles = {o: r for o, r in roles.items() if r != "lod"}
    if not collisions:
        roles = {o: r for o, r in roles.items() if r != "collision"}
    base = {o.name for o, r in roles.items() if r in ("mesh", "empty")}
    related = {}
    for obj in sorted(bpy.data.objects, key=lambda o: o.name):
        if obj in roles:
            continue
        if lod_names.get(obj.name) in base:
            if lods:
                roles[obj] = "lod"
            else:
                related[obj.name] = "lod"
        elif tag_of(obj).get("source") in base:
            if collisions:
                roles[obj] = "collision"
            else:
                related[obj.name] = "collision"
    for obj in [o for o in roles if o.type == "MESH"]:
        rig = rig_of(obj)
        if rig is not None and rig not in roles:
            if armature:
                roles[rig] = "armature"
            else:
                related[rig.name] = "armature"
    for obj in bpy.data.objects:
        if obj not in roles and obj.name not in related and obj.parent in roles:
            related[obj.name] = f"child of {obj.parent.name}"
    if not any(role == "mesh" for role in roles.values()):
        raise ValueError("Nothing to export: the selection holds no mesh object")
    for obj in roles:
        if obj.mode != "OBJECT":
            raise ValueError(f"'{obj.name}' must be in Object Mode")
        if bpy.context.view_layer.objects.get(obj.name) != obj:
            raise ValueError(f"'{obj.name}' is not in the current view layer")
    return roles, related, default_name


# --- clips


def curves_of(action, holder):
    layers = getattr(action, "layers", None)
    if layers is not None and len(layers):
        slot = slot_for(action, holder)
        return [
            curve
            for layer in layers
            for strip in layer.strips
            if slot is not None and (bag := strip.channelbag(slot)) is not None
            for curve in bag.fcurves
        ]
    legacy = getattr(action, "fcurves", None)
    return list(legacy) if legacy is not None else []


def slot_for(action, holder):
    slots = list(getattr(action, "slots", None) or [])
    if not slots:
        return None
    for slot in slots:
        if slot.identifier == "OB" + holder.name:
            return slot
    return next((slot for slot in slots if slot.target_id_type in ("OBJECT", "UNSPECIFIED")), slots[0])


def holder_of(action, roles):
    """The exported object that plays a clip: the armature with its bones, else the object that has it now."""
    for obj in roles:
        if obj.type == "ARMATURE":
            keyed = {found.group(1) for curve in curves_of(action, obj) if (found := BONE.match(curve.data_path))}
            if keyed and keyed <= {bone.name for bone in obj.data.bones}:
                return obj
    for obj in roles:
        anim = obj.animation_data
        if anim is not None and (
            anim.action == action or any(s.action == action for t in anim.nla_tracks for s in t.strips)
        ):
            return obj
    return None


def read_clips(params, roles, engine):
    names = params.get("clips") or []
    if not isinstance(names, list) or len(names) > 64 or len(set(names)) != len(names):
        raise ValueError("clips must list up to 64 different actions")
    clips = []
    scene_rate = bpy.context.scene.render.fps / bpy.context.scene.render.fps_base
    for name in names:
        action = bpy.data.actions.get(name)
        if action is None:
            raise ValueError(f"No action named '{name}'")
        holder = holder_of(action, roles)
        if holder is None:
            raise ValueError(f"No exported object can play clip '{name}': its bones are not in an exported armature")
        raw = action.get("mcp_clip")
        meta = raw.to_dict() if hasattr(raw, "to_dict") else {}
        rate = float(meta.get("fps", scene_rate))
        start, end = action.frame_range
        exported = name
        if engine == "godot" and action.use_cyclic and not re.search(r"(^loop|^cycle|loop$|cycle$)", name):
            exported = f"{name}-loop"
            if len(exported.encode()) > 63 or bpy.data.actions.get(exported) is not None:
                raise ValueError(f"Clip '{name}' cannot be exported as '{exported}'; rename one of them")
        clips.append(
            {
                "action": action,
                "holder": holder,
                "record": {
                    "name": name,
                    "exported_name": exported,
                    "object": holder.name,
                    "frame_range": [round(start, 3), round(end, 3)],
                    "fps": round(rate, 4),
                    "seconds": round((end - start) / rate, 4),
                    "loop": bool(action.use_cyclic),
                    "root_motion": meta.get("root_motion") or None,
                    "events": [
                        {"name": m.name, "frame": int(m.frame), "seconds": round((m.frame - start) / rate, 4)}
                        for m in sorted(action.pose_markers, key=lambda m: m.frame)
                    ],
                    "source": meta.get("source"),
                    "license": meta.get("license"),
                },
            }
        )
    fitting = [a.name for a in sorted(bpy.data.actions, key=lambda a: a.name) if holder_of(a, roles) is not None]
    return clips, [name for name in fitting if name not in names]


# --- checks


def output_shader(material):
    tree = material.node_tree
    outputs = [n for n in tree.nodes if n.type == "OUTPUT_MATERIAL"]
    output = next((n for n in outputs if n.is_active_output), outputs[0] if outputs else None)
    links = output.inputs["Surface"].links if output else ()
    return links[0].from_node if links else None


def upstream(socket, seen):
    for link in socket.links:
        node = link.from_node
        if node.name in seen:
            continue
        seen.add(node.name)
        yield node
        for entry in node.inputs:
            yield from upstream(entry, seen)


def material_facts(material):
    """What an engine will not get from this material: procedural inputs, unsupported shaders, missing images."""
    failures, warnings, images = [], [], []
    if material.use_nodes and material.node_tree:
        shader = output_shader(material)
        if shader is None or shader.type not in ("BSDF_PRINCIPLED", "EMISSION", "BACKGROUND"):
            failures.append(f"'{material.name}' does not end in a Principled BSDF")
        else:
            for socket in shader.inputs:
                nodes = list(upstream(socket, set()))
                made = sorted({n.type for n in nodes if n.type in PROCEDURAL})
                if made and socket.name in ("Normal", "Tangent", "Coat Normal", "Clearcoat Normal"):
                    warnings.append(f"'{material.name}' {socket.name} is procedural and is dropped: bake it")
                elif made:
                    failures.append(f"'{material.name}' {socket.name} is procedural ({made[0]}): bake it first")
        images = [n.image for n in material.node_tree.nodes if n.type == "TEX_IMAGE" and n.image]
    return failures, warnings, images


def mesh_facts(obj, graph, limits, rigs):
    """(check, status, detail) for one mesh, and its measured size."""
    found = []
    evaluated = obj.evaluated_get(graph)
    mesh = evaluated.to_mesh()
    try:
        triangles = sum(len(p.vertices) - 2 for p in mesh.polygons)
        degenerate = sum(1 for p in mesh.polygons if p.area < 1e-12)
        has_uv = bool(mesh.uv_layers)
        vertices = len(mesh.vertices)
    finally:
        evaluated.to_mesh_clear()
    found.append(("geometry", "pass" if triangles else "fail", f"{triangles} triangles"))
    if degenerate:
        found.append(("degenerate", "warn", f"{degenerate} faces without area"))
    if any(v < 0 for v in obj.matrix_world.to_scale()) or obj.matrix_world.determinant() < 0:
        found.append(("scale", "fail", "Negative scale turns faces inside out in most engines; apply it"))
    elif any(abs(v - 1) > 1e-4 for v in obj.scale):
        found.append(("scale", "warn", "Scale is not applied; the engine node keeps it"))
    slots = obj.material_slots
    if any(slot.material is None for slot in slots):
        found.append(("materials", "fail", "An empty material slot"))
    used = {slot.material for slot in slots if slot.material}
    if limits["max_materials"] is not None and len(slots) > limits["max_materials"]:
        found.append(("materials", "fail", f"{len(slots)} material slots, over {limits['max_materials']}"))
    if not has_uv and any(material_facts(m)[2] for m in used):
        found.append(("uv", "fail", "Its materials use textures but it has no UV map"))
    elif not has_uv:
        found.append(("uv", "warn", "No UV map"))
    rig = rig_of(obj)
    if rig is not None:
        if rig not in rigs:
            found.append(("rig", "fail", f"Bound to '{rig.name}', which is left out"))
        bones = {bone.name for bone in rig.data.bones if bone.use_deform}
        groups = {group.index: group.name for group in obj.vertex_groups}
        unbound = over = 0
        for vertex in obj.data.vertices:
            weights = [g for g in vertex.groups if g.weight > 0 and groups.get(g.group) in bones]
            unbound += not weights
            over += len(weights) > limits["max_influences"]
        if unbound:
            found.append(("weights", "fail", f"{unbound} vertices follow no bone"))
        if over:
            found.append(("weights", "warn", f"{over} vertices use more than {limits['max_influences']} bones"))
    return found, {"triangles": triangles, "vertices": vertices, "uv": has_uv}


def collider_facts(obj, limits):
    bm = bmesh.new()
    try:
        bm.from_mesh(obj.data)
        size = max(obj.dimensions) or 1.0
        whole = bool(bm.faces) and all(edge.is_manifold for edge in bm.edges)
        flat = (
            max(((v.co - f.verts[0].co).dot(f.normal) for f in bm.faces for v in bm.verts), default=0.0) <= 1e-3 * size
            if len(bm.faces) * len(bm.verts) <= 4_000_000
            else False
        )
        count = sum(len(f.verts) - 2 for f in bm.faces)
    finally:
        bm.free()
    shape = tag_of(obj).get("shape", "unknown")
    if shape == "simplified":
        return [] if count else [("collision", "fail", "The collider has no faces")], count
    if not whole or not flat:
        return [("collision", "fail", f"The {shape} collider is not a closed convex mesh")], count
    if count > limits["max_collision_triangles"]:
        return [("collision", "fail", f"{count} triangles, over {limits['max_collision_triangles']}")], count
    return [], count


def inspect(roles, clips, limits, exceptions):
    graph = bpy.context.evaluated_depsgraph_get()
    checks, objects = [], []
    rigs = {o for o, role in roles.items() if role == "armature"}

    def add(check, status, detail, name=None):
        checks.append({"check": check, "status": status, "detail": detail, **({"object": name} if name else {})})

    total = 0
    counts = {}
    for obj, role in roles.items():
        record = {
            "name": obj.name,
            "role": role,
            "location": [round(v, 5) for v in obj.matrix_world.translation],
            "dimensions": [round(v, 5) for v in obj.dimensions],
        }
        if role == "collision":
            found, record["triangles"] = collider_facts(obj, limits)
            record.update(source=tag_of(obj).get("source"), shape=tag_of(obj).get("shape"))
        elif obj.type == "MESH":
            found, sizes = mesh_facts(obj, graph, limits, rigs)
            record.update(
                sizes, materials=[slot.material.name if slot.material else None for slot in obj.material_slots]
            )
            counts[obj.name] = sizes["triangles"]
            total += sizes["triangles"] if role == "mesh" else 0
        else:
            found = []
            if obj.type == "ARMATURE":
                record["bones"] = len(obj.data.bones)
        for check, status, detail in found:
            add(check, status, detail, obj.name)
        objects.append(record)
    if limits["max_triangles"] is not None:
        add(
            "triangles",
            "fail" if total > limits["max_triangles"] else "pass",
            f"{total} triangles of {limits['max_triangles']}",
        )
    lods = {}
    for obj, role in roles.items():
        if role == "lod":
            source, _, level = obj.name.rpartition("_LOD")
            lods.setdefault(source, []).append((int(level), obj.name))
    for source, levels in lods.items():
        levels.sort()
        chain = [counts.get(source, math.inf)] + [counts[name] for _level, name in levels]
        if any(b >= a for a, b in zip(chain, chain[1:], strict=False)):
            add("lods", "fail", "An LOD is not smaller than the one before it", source)
        elif [level for level, _name in levels] != list(range(1, len(levels) + 1)):
            add("lods", "warn", "LOD numbers have a gap", source)
        else:
            add("lods", "pass", f"{len(levels)} LODs", source)
    materials = []
    for material in sorted(
        {s.material for o, r in roles.items() if r != "collision" for s in o.material_slots if s.material},
        key=lambda m: m.name,
    ):
        failures, warnings, images = material_facts(material)
        for text in failures:
            add("material", "fail", text, material.name)
        for text in warnings:
            add("material", "warn", text, material.name)
        textures = []
        for image in dict.fromkeys(images):
            textures.append(
                {"name": image.name, "size": list(image.size), "color_space": image.colorspace_settings.name}
            )
            missing = (
                image.source == "FILE"
                and not image.packed_file
                and not os.path.isfile(bpy.path.abspath(image.filepath))
            )
            if missing:
                add("texture", "fail", f"The file of image '{image.name}' is missing", material.name)
            elif limits["max_texture_size"] is not None and max(image.size) > limits["max_texture_size"]:
                add("texture", "fail", f"'{image.name}' is {image.size[0]}x{image.size[1]}", material.name)
        entry = {"name": material.name, "textures": textures}
        if material.get("mcp_resource"):
            entry["resource"] = material["mcp_resource"]
        materials.append(entry)
    if len({clip["record"]["fps"] for clip in clips}) > 1:
        add("clips", "fail", "The clips have different frame rates; one file is sampled at one rate")
    for clip in clips:
        if clip["record"]["seconds"] <= 0:
            add("clips", "fail", f"Clip '{clip['record']['name']}' has one frame", clip["record"]["name"])
    used = set()
    for check in checks:
        if check["status"] == "fail":
            for index, entry in enumerate(exceptions):
                if entry["check"] == check["check"] and entry.get("object") in (None, check.get("object")):
                    check.update(status="exception", reason=entry["reason"][:300])
                    used.add(index)
                    break
    unused = [entry for index, entry in enumerate(exceptions) if index not in used]
    return checks, objects, materials, {k: [n for _l, n in v] for k, v in lods.items()}, unused


# --- exporting


@contextlib.contextmanager
def prepared(roles, clips, center):
    """Select exactly the scope and stage the clips, and put everything back whatever happens."""
    scene, layer = bpy.context.scene, bpy.context.view_layer
    active = layer.objects.active
    selected = [o for o in layer.objects if o.select_get()]
    hidden = {o: (o.hide_get(), o.hide_viewport, o.hide_select) for o in roles}
    transforms = {o: o.matrix_basis.copy() for o in roles}
    poses = {o: {bone.name: bone.matrix_basis.copy() for bone in o.pose.bones} for o in roles if o.type == "ARMATURE"}
    timing = (scene.frame_current, scene.render.fps, scene.render.fps_base)
    animated = [o for o in roles if o.animation_data is not None or any(c["holder"] == o for c in clips)]
    saved, muted, added, renamed, cleared = {}, [], [], [], []
    try:
        for obj in animated:
            if obj.animation_data is None:
                obj.animation_data_create()
                cleared.append(obj)
            data = obj.animation_data
            saved[obj] = (data.action, getattr(data, "action_slot", None), data.use_nla)
            for track in data.nla_tracks:
                for strip in track.strips:
                    muted.append((strip, strip.mute))
                    strip.mute = True
            if data.action is not None:
                data.action = None
        for clip in clips:
            action, holder, record = clip["action"], clip["holder"], clip["record"]
            if record["exported_name"] != record["name"]:
                renamed.append((action, record["name"]))
                action.name = record["exported_name"]
            data = holder.animation_data
            data.use_nla = True
            track = data.nla_tracks.new()
            added.append((data, track))
            track.name = record["exported_name"]
            strip = track.strips.new(action.name, int(round(action.frame_range[0])), action)
            strip.name = record["exported_name"]
            if hasattr(strip, "action_slot") and strip.action_slot is None:
                strip.action_slot = slot_for(action, holder)
        if clips:
            rate = clips[0]["record"]["fps"]
            scene.render.fps = max(1, int(round(rate)))
            scene.render.fps_base = scene.render.fps / rate
        if center is not None:
            offset = Matrix.Translation(-center.matrix_world.translation)
            for obj in [o for o in roles if o.parent is None]:
                obj.matrix_world = offset @ obj.matrix_world
        for obj in selected:
            obj.select_set(False)
        for obj in roles:
            obj.hide_viewport = obj.hide_select = False
            obj.hide_set(False)
            obj.select_set(True)
        layer.objects.active = next(iter(roles))
        layer.update()
        missed = [o.name for o in roles if not o.select_get()]
        extra = [o.name for o in layer.objects if o.select_get() and o not in roles]
        if missed or extra:
            raise ValueError(
                f"Cannot select exactly the export: {', '.join((missed or extra)[:5])}. Unhide its collection"
            )
        yield
    finally:
        for data, track in added:
            data.nla_tracks.remove(track)
        for action, name in renamed:
            action.name = name
        for strip, state in muted:
            strip.mute = state
        for obj, (action, slot, use_nla) in saved.items():
            data = obj.animation_data
            data.action = action
            if action is not None and slot is not None:
                data.action_slot = slot
            data.use_nla = use_nla
        for obj in cleared:
            obj.animation_data_clear()
        scene.render.fps, scene.render.fps_base = timing[1], timing[2]
        scene.frame_set(timing[0])
        for obj, matrix in transforms.items():
            obj.matrix_basis = matrix
        for obj, bones in poses.items():
            for name, matrix in bones.items():
                obj.pose.bones[name].matrix_basis = matrix
        for obj in layer.objects:
            obj.select_set(obj in selected)
        for obj, (hide, viewport, select) in hidden.items():
            obj.hide_set(hide)
            obj.hide_viewport, obj.hide_select = viewport, select
        layer.objects.active = active
        layer.update()


@contextlib.contextmanager
def applied_once(roles):
    """Swap in meshes with their modifiers applied, except the armature.

    Blender evaluates every modifier again on each sampled animation frame, which takes minutes for a dressed
    character. The exporter writes the same meshes either way.
    """
    graph = bpy.context.evaluated_depsgraph_get()
    states, meshes = [], []
    try:
        chosen = [
            obj
            for obj in roles
            if obj.type == "MESH"
            and not obj.data.shape_keys
            and any(m.show_viewport and m.type != "ARMATURE" for m in obj.modifiers)
        ]
        for obj in chosen:
            for modifier in obj.modifiers:
                if modifier.type == "ARMATURE":
                    states.append((modifier, modifier.show_viewport))
                    modifier.show_viewport = False
        graph.update()
        made = [
            bpy.data.meshes.new_from_object(obj.evaluated_get(graph), preserve_all_data_layers=True, depsgraph=graph)
            for obj in chosen
        ]
        for obj, mesh in zip(chosen, made, strict=True):
            old, name = obj.data, obj.data.name
            meshes.append((obj, old, name, mesh))
            old.name, mesh.name = f"{name[:50]}~source", name
            obj.data = mesh
            for modifier in obj.modifiers:
                if modifier.type != "ARMATURE":
                    states.append((modifier, modifier.show_viewport))
                    modifier.show_viewport = False
        for modifier, state in states:
            if modifier.type == "ARMATURE":
                modifier.show_viewport = state
        yield
    finally:
        for obj, old, name, mesh in reversed(meshes):
            obj.data = old
            bpy.data.meshes.remove(mesh)
            old.name = name
        for modifier, state in states:
            modifier.show_viewport = state
        bpy.context.view_layer.update()


def call_exporter(operator, options):
    """Options an exporter of this Blender version does not have are left out; the ones that matter must exist."""
    known = operator.get_rna_type().properties.keys()
    result = operator(**{key: value for key, value in options.items() if key in known})
    if result != {"FINISHED"}:
        raise ValueError("Blender's exporter did not finish")


def write_model(path, settings, animated):
    kind = settings["format"]
    if kind == "fbx":
        call_exporter(
            bpy.ops.export_scene.fbx,
            {
                "filepath": path,
                "use_selection": True,
                "object_types": {"MESH", "ARMATURE", "EMPTY"},
                "axis_forward": settings["axes"]["forward"],
                "axis_up": settings["axes"]["up"],
                "global_scale": settings["scale"],
                "apply_unit_scale": True,
                "apply_scale_options": ENGINES[settings["engine"]]
                .get("fbx", {})
                .get("apply_scale_options", "FBX_SCALE_NONE"),
                "use_mesh_modifiers": settings["apply_modifiers"],
                "mesh_smooth_type": "FACE",
                "add_leaf_bones": False,
                "bake_anim": animated,
                "bake_anim_use_nla_strips": True,
                "bake_anim_use_all_actions": False,
                "bake_anim_simplify_factor": 0.0,
                "path_mode": {"none": "STRIP"}.get(settings["textures"], "COPY"),
                "embed_textures": settings["textures"] == "embed",
            },
        )
        return
    call_exporter(
        bpy.ops.export_scene.gltf,
        {
            "filepath": path,
            "export_format": "GLB" if kind == "glb" else "GLTF_SEPARATE",
            "use_selection": True,
            "export_yup": True,
            "export_apply": settings["apply_modifiers"],
            "export_materials": "EXPORT",
            "export_image_format": "NONE" if settings["textures"] == "none" else "AUTO",
            "export_animations": animated,
            "export_animation_mode": "ACTIONS",
            "export_anim_single_armature": False,  # its default adds every action that fits the rig
            "export_anim_slide_to_zero": True,
            "export_optimize_animation_size": False,
            "export_skins": True,
            "export_morph": True,
            "export_cameras": False,
            "export_lights": False,
            "export_extras": False,
        },
    )


def gltf_document(path):
    if path.endswith(".gltf"):
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    with open(path, "rb") as handle:
        magic, _version, _length, size, kind = struct.unpack("<4sIII4s", handle.read(20))
        if magic != b"glTF" or kind != b"JSON":
            raise ValueError("Blender did not write a valid glb")
        return json.loads(handle.read(size))


def verify(path, roles, clips):
    """Read the written file and compare what is in it with what was asked for."""
    wanted = sorted(o.name for o in roles)
    clip_names = sorted(clip["record"]["exported_name"] for clip in clips)
    if path.endswith(".fbx"):
        with open(path, "rb") as handle:
            data = handle.read()
        models = {
            found.decode("utf-8", "replace")
            for found in re.findall(rb"S[\x00-\xff]{2}\x00\x00([^\x00-\x1f]{1,64})\x00\x01Model", data)
        }
        objects = models - {bone.name for o in roles if o.type == "ARMATURE" for bone in o.data.bones}
        return {"objects": sorted(objects) == wanted, "clips": None, "method": "model names in the fbx"}, objects
    document = gltf_document(path)
    nodes = document.get("nodes", [])
    joints = {joint for skin in document.get("skins", []) for joint in skin["joints"]}
    bones = {bone.name for o in roles if o.type == "ARMATURE" for bone in o.data.bones}
    objects = {
        n.get("name") for i, n in enumerate(nodes) if i not in joints and n.get("name") not in bones - set(wanted)
    }
    animations = sorted(a.get("name", "") for a in document.get("animations", []))
    return {
        "objects": sorted(objects, key=str) == wanted,
        "clips": animations == clip_names,
        "method": "nodes and animations read back from the file",
    }, objects


def sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def export(params):
    resolve = globals().get("mcp_output_path")
    if resolve is None:
        raise ValueError("This Blender add-on is too old to check output paths; update it to export")
    settings = settings_of(params)
    limits = read_limits(params.get("limits") or {})
    exceptions = read_exceptions(params.get("exceptions") or [])
    dry_run = flag(params, "dry_run", False)
    policy = params.get("on_exists", "error")
    if policy not in ("error", "replace"):
        raise ValueError("on_exists must be error or replace")
    bpy.context.view_layer.update()
    roles, related, default_name = scope(params)
    name = params.get("name") or re.sub(r"[^A-Za-z0-9_.-]+", "_", default_name).strip("._") or "model"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", name):
        raise ValueError("name may hold letters, digits, '_', '-' and '.', starting with a letter or digit")
    center = None
    if settings["center_on"] is not None:
        center = next((o for o in roles if o.name == settings["center_on"]), None)
        if center is None or center.parent is not None:
            raise ValueError("center_on must name an exported object without a parent")
    clips, unused_clips = read_clips(params, roles, settings["engine"])
    if not isinstance(params.get("output_dir"), str) or not params["output_dir"]:
        raise ValueError("output_dir is required")
    model, sheet = f"{name}.{settings['format']}", f"{name}.export.json"
    try:
        path, manifest_path = (
            resolve(os.path.join(params["output_dir"], file), create_dirs=False) for file in (model, sheet)
        )
    except (PermissionError, OSError, ValueError) as error:
        raise ValueError(f"output_dir is not allowed: {error}") from None
    folder = os.path.dirname(path)
    earlier = {}  # file -> sha256, as the earlier export of this name left them
    if os.path.isfile(manifest_path):
        with contextlib.suppress(OSError, ValueError), open(manifest_path, encoding="utf-8") as handle:
            document = json.load(handle)
            if document.get("format") == FORMAT:
                earlier = {entry["file"]: entry["sha256"] for entry in document["files"]} | {sheet: None}
    if policy == "error" and not dry_run:
        for file in (model, sheet):
            if os.path.exists(os.path.join(folder, file)):
                raise ValueError(f"{file} already exists; pass on_exists replace to write it again")

    if os.path.exists(manifest_path) and sheet not in earlier and not dry_run:
        raise ValueError(f"{sheet} already exists and no earlier export of this name wrote it")

    checks, objects, materials, lods, unused = inspect(roles, clips, limits, exceptions)
    failed = [check for check in checks if check["status"] == "fail"]
    if failed and not dry_run:
        listed = "; ".join(
            f"{c['check']}{' (' + c['object'] + ')' if 'object' in c else ''}: {c['detail']}" for c in failed[:6]
        )
        more = f" and {len(failed) - 6} more" if len(failed) > 6 else ""
        raise ValueError(f"Not exported, {len(failed)} checks failed: {listed}{more}. Fix them or give exceptions")
    states = [check["status"] for check in checks]
    left = sorted(o.name for o in bpy.data.objects if o not in roles)
    notes = []
    if unused_clips:
        notes.append(f"Clips not exported: {', '.join(unused_clips[:8])}")
    if unused:
        notes.append(f"Exceptions that matched no failure: {', '.join(e['check'] for e in unused[:8])}")
    if not ENGINES[settings["engine"]]["tested"]:
        notes.append(f"The {settings['engine']} preset has not been verified in {settings['engine'].capitalize()}")
    if any(o.parent is not None and o.parent not in roles for o in roles):
        notes.append("Some objects have a parent that is left out; they are exported at their place in the world")
    result = {
        "status": "fail" if failed else "warn" if "warn" in states or "exception" in states else "pass",
        "exported": [record["name"] for record in objects],
        "left_out": {"count": len(left), "names": left[:MAX_LISTED], "related": related},
        "files": [],
        "manifest": None,
        "path": None,
        "clips": [clip["record"] for clip in clips],
        "checks": [check for check in checks if check["status"] != "pass"],
        "counts": {state: states.count(state) for state in ("pass", "warn", "fail", "exception")},
        "verified": None,
        "notes": notes,
    }
    if dry_run:
        return result

    os.makedirs(folder, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".export-", dir=folder)
    try:
        once = applied_once(roles) if clips and settings["apply_modifiers"] else contextlib.nullcontext()
        with prepared(roles, clips, center), once:
            write_model(os.path.join(staging, model), settings, bool(clips))
            try:
                verified, found = verify(os.path.join(staging, model), roles, clips)
            except OSError:
                raise ValueError("Blender's exporter wrote no model") from None
        if not verified["objects"] or verified["clips"] is False:
            unexpected = sorted(map(str, found ^ {o.name for o in roles}))
            raise ValueError(
                f"The written file does not match the request ({', '.join(unexpected[:5]) or verified['method']})"
            )
        written = sorted(
            os.path.relpath(os.path.join(base, file), staging).replace(os.sep, "/")
            for base, _folders, files in os.walk(staging)
            for file in files
        )
        for file in written:
            if os.path.exists(os.path.join(folder, file)) and file not in earlier:
                raise ValueError(f"{file} already exists and no earlier export of this name wrote it")
        files = [
            {
                "file": file,
                "sha256": sha256(os.path.join(staging, file)),
                "bytes": os.path.getsize(os.path.join(staging, file)),
            }
            for file in written
        ]
        manifest = {
            "format": FORMAT,
            "name": name,
            "model": model,
            "blender_version": bpy.app.version_string,
            "settings": {**settings, "limits": limits},
            "objects": objects,
            "triangles": sum(o["triangles"] for o in objects if o["role"] == "mesh"),
            "collisions": [
                {key: o.get(key) for key in ("name", "source", "shape", "triangles")}
                for o in objects
                if o["role"] == "collision"
            ],
            "lods": lods,
            "materials": materials,
            "clips": result["clips"],
            "checks": checks,
            "exceptions": exceptions,
            "left_out": result["left_out"],
            "engine_verified": "none: import the model in the engine to confirm it",
            "verified": verified,
            "files": files,
        }
        for file in written:
            target = resolve(os.path.join(folder, file))
            os.replace(os.path.join(staging, file), target)
        for file in sorted(set(earlier) - set(written) - {sheet}):  # only the earlier export needed these
            stale = os.path.realpath(os.path.join(folder, file))
            if (
                stale.startswith(os.path.realpath(folder) + os.sep)
                and os.path.isfile(stale)
                and sha256(stale) == earlier[file]
            ):
                os.unlink(resolve(stale))
        draft = os.path.join(staging, sheet)
        with open(draft, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=1)
        os.replace(draft, resolve(manifest_path))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    result.update(files=files, manifest=manifest_path, path=path, verified=verified)
    return result


try:
    __result__ = export(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
