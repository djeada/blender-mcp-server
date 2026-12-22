# mcp:include _shared/sprite_io.py
"""Contact sheets of an asset from fixed views, with measured findings, for a person or a vision model to review.

Every sheet shows the same views side by side: front, side, top, perspective. The camera and lights depend only on the
size of the subject, or on `camera` from an earlier sheet, so pictures of two versions can be compared.

Args:
    objects (list[str]): Objects (with children) or collections to show. Required
    output_dir (str): Folder for <name>_<mode>.png and <name>.json. Required
    name (str): File name start. Default: review
    views (list[str]): front, back, left, right, side (same as right), top, perspective. Default: front, side, top,
        perspective
    modes (list[str]): shaded (grey clay), material (as textured), silhouette, wireframe. Default: all
    size (int): Side of one picture in pixels, 64 to 1024. Default: 320
    camera (dict): {center: [x, y, z], radius}: reuse the camera of an earlier sheet to compare. Default: fit
    path (str): A reference picture, added as the last cell of the shaded and material sheets
    samples (int): Cycles samples, 1 to 512. Default: 24
    on_exists (str): error or replace. Default: error

Result:
    format ("blender-mcp-review/1"), metadata (path of the JSON), source_digest, camera {center, radius, projection,
    size}, sheets [{mode, path, size, sha256, cells [{view, rect}]}], findings, counts {error, warn, info}, status
    (pass, warn or fail) and checks {ok, empty, clipped}. The JSON holds the same.
    Each finding: {check, severity: info|warn|error, object, evidence, objective: true}. They are measurements of mesh,
    UV, rig, material and transform problems. How the asset looks is not judged here.

The scene is put back as it was. Invalid input returns {"recipe_error": reason} and writes nothing.
"""

import json
import os
import re

import bmesh
import bpy
import numpy as np

FORMAT = "blender-mcp-review/1"
VIEWS = {
    "front": (0, 0),
    "back": (180, 0),
    "left": (-90, 0),
    "right": (90, 0),
    "side": (90, 0),
    "top": (0, 90),
    "perspective": (35, 25),
}
MODES = ("shaded", "material", "silhouette", "wireframe")
BACKDROP = (205, 208, 213)
MAX_VERTICES = 500_000
MAX_WEIGHTS = 4
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
KNOWN = {"objects", "output_dir", "name", "views", "modes", "size", "camera", "path", "samples", "on_exists"}


def names_from(args, key, options, default):
    value = args.get(key, default)
    if not isinstance(value, list) or not value or len(set(map(str, value))) != len(value):
        raise ValueError(f"'{key}' must list different names")
    for item in value:
        if item not in options:
            raise ValueError(f"'{key}' takes {', '.join(options)}")
    return value


def read_arguments(args):
    if unknown := sorted(set(args) - KNOWN):
        raise ValueError(f"Unknown argument: {unknown[0]}")
    names, output, name = args.get("objects"), args.get("output_dir"), args.get("name", "review")
    if not isinstance(names, list) or not 1 <= len(names) <= 64 or not all(isinstance(n, str) for n in names):
        raise ValueError("'objects' must list 1 to 64 object or collection names")
    if not isinstance(output, str) or not os.path.isabs(output):
        raise ValueError("'output_dir' must be an absolute folder path")
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError("'name' must be 1 to 48 letters, digits, '_' or '-'")
    camera = args.get("camera")
    if camera is not None:
        if not isinstance(camera, dict) or not {"center", "radius"} <= set(camera):
            raise ValueError("'camera' needs center and radius")
        if not isinstance(camera["center"], list) or len(camera["center"]) != 3:
            raise ValueError("'camera.center' must be three numbers")
        camera = (
            np.array([number(value, "camera.center", -1e6, 1e6) for value in camera["center"]]),
            number(camera["radius"], "camera.radius", 1e-5, 1e6),
        )
    reference = args.get("path")
    if reference is not None:
        if not isinstance(reference, str) or not os.path.isabs(reference):
            raise ValueError("'path' must be the absolute path of a picture")
        reference = checked_path(reference)
        if not os.path.isfile(reference):
            raise ValueError(f"No picture at 'path': {os.path.basename(reference)}")
    if args.get("on_exists", "error") not in ("error", "replace"):
        raise ValueError("'on_exists' must be error or replace")
    return {
        "names": names,
        "output": checked_path(output),
        "name": name,
        "views": names_from(args, "views", VIEWS, ["front", "side", "top", "perspective"]),
        "modes": names_from(args, "modes", MODES, list(MODES)),
        "size": whole(args.get("size", 320), "size", 64, 1024),
        "camera": camera,
        "reference": reference,
        "samples": whole(args.get("samples", 24), "samples", 1, 512),
        "replace": args.get("on_exists", "error") == "replace",
    }


# --- findings


def mesh_findings(obj, mesh, add):
    if len(mesh.vertices) > MAX_VERTICES:
        add("mesh-size", "info", f"{len(mesh.vertices)} vertices: too many to inspect the topology")
        return
    if not mesh.polygons:
        add("no-faces", "error", "The evaluated mesh has no faces")
        return
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        loose = sum(not v.link_faces for v in bm.verts)
        flat = sum(face.calc_area() < 1e-12 for face in bm.faces)
        crowded = sum(len(edge.link_faces) > 2 for edge in bm.edges)
        open_edges = sum(len(edge.link_faces) == 1 for edge in bm.edges)
        flipped = sum(len(edge.link_faces) == 2 and not edge.is_contiguous for edge in bm.edges)
        ngons = sum(len(face.verts) > 4 for face in bm.faces)
        volume = bm.calc_volume(signed=True) if not open_edges and not crowded and not flipped else None
        doubles = len(bmesh.ops.find_doubles(bm, verts=bm.verts, dist=1e-6)["targetmap"])
    finally:
        bm.free()
    if loose:
        add("loose-vertices", "warn", f"{loose} vertices belong to no face")
    if flat:
        add("zero-area-faces", "error", f"{flat} faces have no area")
    if crowded:
        add("non-manifold", "error", f"{crowded} edges join more than two faces")
    if flipped:
        add("inconsistent-normals", "error", f"{flipped} edges join faces that point opposite ways")
    if volume is not None and volume < 0:
        add("inverted-normals", "error", f"The closed surface faces inward (signed volume {volume:.4g})")
    if open_edges:
        add("open-edges", "info", f"{open_edges} boundary edges: the surface is not closed")
    if doubles:
        add("duplicate-vertices", "warn", f"{doubles} vertices lie on another one")
    if ngons:
        add("ngons", "info", f"{ngons} faces have more than four corners")


def uv_findings(mesh, textured, add):
    layer = mesh.uv_layers.active
    if layer is None:
        add(
            "no-uv", "error" if textured else "info", "No UV map" + (", but a material uses images" if textured else "")
        )
        return
    if not mesh.polygons:
        return
    uv = read_array(layer.data, "uv", np.float32, 2).reshape(-1, 2).astype(np.float64)
    if not np.isfinite(uv).all():
        add("invalid-uv", "error", "The UV map holds values that are not numbers")
        return
    starts = read_array(mesh.polygons, "loop_start", np.int32)
    totals = read_array(mesh.polygons, "loop_total", np.int32)
    owner = np.repeat(np.arange(len(totals)), totals)
    following = np.arange(len(uv)) + 1
    following[starts + totals - 1] = starts
    cross = uv[:, 0] * uv[following, 1] - uv[following, 0] * uv[:, 1]
    area = np.abs(np.bincount(owner, weights=cross, minlength=len(totals))) / 2
    empty = int((area < 1e-12).sum())
    if empty:
        add("zero-area-uv", "error" if textured else "warn", f"{empty} faces of {len(area)} have no UV area")
    outside = int(((uv < -1e-4) | (uv > 1 + 1e-4)).any(axis=1).sum())
    if outside:
        add("uv-outside", "info", f"{outside} UV corners lie outside 0 to 1: fine for tiling, not for a bake")


def rig_findings(obj, add):
    for modifier in obj.modifiers:
        if modifier.type != "ARMATURE":
            continue
        if modifier.object is None:
            add("no-armature", "error", f"Modifier '{modifier.name}' has no armature")
            continue
        bones = {bone.name for bone in modifier.object.data.bones if bone.use_deform}
        groups = {group.index: group.name for group in obj.vertex_groups}
        if not modifier.use_vertex_groups:
            continue
        unweighted = crowded = 0
        for vertex in obj.data.vertices:
            used = sum(group.weight > 0 and groups.get(group.group) in bones for group in vertex.groups)
            unweighted += used == 0
            crowded += used > MAX_WEIGHTS
        if unweighted:
            add("unweighted-vertices", "error", f"{unweighted} vertices follow no bone of '{modifier.object.name}'")
        if crowded:
            add("many-influences", "warn", f"{crowded} vertices follow more than {MAX_WEIGHTS} bones")


def material_findings(obj, used_slots, add):
    """Material problems; returns whether a material samples an image."""
    textured = False
    slots = obj.material_slots
    if not any(slot.material for slot in slots):
        add("no-material", "warn", "No material")
    else:
        empty = [index for index in used_slots if index >= len(slots) or slots[index].material is None]
        if empty:
            add("empty-material-slot", "error", f"Faces use empty material slot {empty[0]}")
    for slot in slots:
        if slot.material is None or slot.material.node_tree is None:
            continue
        images = {}
        tree_data(slot.material.node_tree, images)
        textured = textured or bool(images)
        for name, image in images.items():
            if image_hash(image) is None:
                add("missing-image", "error", f"Image '{name}' of material '{slot.material.name}' cannot be read")
    return textured


def find_problems(objects):
    findings = []
    depsgraph = bpy.context.evaluated_depsgraph_get()
    for obj in objects:
        if obj.type != "MESH":
            continue

        def add(check, severity, evidence, name=obj.name):
            findings.append(
                {"check": check, "severity": severity, "object": name, "evidence": evidence, "objective": True}
            )

        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            slots = np.unique(read_array(mesh.polygons, "material_index", np.int32)).tolist()
            mesh_findings(obj, mesh, add)
            textured = material_findings(obj, slots, add)
            uv_findings(mesh, textured, add)
        finally:
            evaluated.to_mesh_clear()
        rig_findings(obj, add)
        if any(value < 0 for value in obj.scale):
            add("negative-scale", "error", f"Scale {[round(v, 3) for v in obj.scale]} turns the surface inside out")
        elif max(obj.scale) - min(obj.scale) > 1e-3:
            add("uneven-scale", "warn", f"Scale {[round(v, 3) for v in obj.scale]} is not applied")
    rank = {"error": 0, "warn": 1, "info": 2}
    return sorted(findings, key=lambda item: (rank[item["severity"]], item["object"], item["check"]))


# --- pictures


def override_material(mode):
    if mode == "material":
        return None
    material = bpy.data.materials.new(f"Review_{mode}")
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()
    output = tree.nodes.new("ShaderNodeOutputMaterial")
    if mode == "silhouette":
        shader = tree.nodes.new("ShaderNodeEmission")
        shader.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    else:
        shader = tree.nodes.new("ShaderNodeBsdfDiffuse")
        shader.inputs["Color"].default_value = (0.42, 0.42, 0.43, 1.0)
    result = shader.outputs[0]
    if mode == "wireframe":
        shader.inputs["Color"].default_value = (0.62, 0.64, 0.67, 1.0)
        wire, line, mix = (
            tree.nodes.new(kind) for kind in ("ShaderNodeWireframe", "ShaderNodeEmission", "ShaderNodeMixShader")
        )
        wire.use_pixel_size = True
        wire.inputs[0].default_value = 1.0
        line.inputs["Color"].default_value = (0.01, 0.03, 0.09, 1.0)
        tree.links.new(wire.outputs[0], mix.inputs[0])
        tree.links.new(result, mix.inputs[1])
        tree.links.new(line.outputs[0], mix.inputs[2])
        result = mix.outputs[0]
    tree.links.new(result, output.inputs["Surface"])
    return material


def fitted_reference(path, size):
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if not width or not height:
            raise ValueError(f"'path' is not a picture Blender can read: {os.path.basename(path)}")
        factor = size / max(width, height)
        image.scale(max(1, round(width * factor)), max(1, round(height * factor)))
        width, height = image.size
        flat = read_array_pixels(image).reshape(height, width, image.channels)[::-1]
        if image.is_float:
            flat = np.concatenate([srgb_encode(flat[..., :3]), flat[..., 3:]], axis=2)
        color = flat[..., :3] if image.channels >= 3 else np.repeat(flat[..., :1], 3, axis=2)
        cell = np.full((size, size, 3), 40, dtype=np.uint8)
        top, left = (size - height) // 2, (size - width) // 2
        cell[top : top + height, left : left + width] = np.rint(np.clip(color, 0, 1) * 255)
        return cell
    finally:
        bpy.data.images.remove(image)


def render_sheets(wanted, objects, center, radius):
    """{mode: [(view, picture)]}, and which pictures are empty or touch their edge."""
    layer, size = bpy.context.view_layer, wanted["size"]
    sheets, empty, clipped = {}, [], []
    before = layer.material_override
    studio, material = Studio(objects, wanted["samples"], "studio"), None
    try:
        for mode in wanted["modes"]:
            material = override_material(mode)
            layer.material_override = material
            sheets[mode] = []
            for view in wanted["views"]:
                axes = view_axes(*VIEWS[view])
                studio.aim(center, axes, radius * 2 / 0.92, radius, (size, size))
                shot = straight_rgba(studio.shoot())
                label = f"{mode}/{view}"
                if not (shot[..., 3] >= 16).any():
                    empty.append(label)
                if edges_touched(shot):
                    clipped.append(label)
                back = np.full((size, size, 3), 255 if mode == "silhouette" else BACKDROP, dtype=np.uint8)
                sheets[mode].append((view, over(shot, back)))
            layer.material_override = before
            if material:
                bpy.data.materials.remove(material)
                material = None
    finally:
        layer.material_override = before
        if material:
            bpy.data.materials.remove(material)
        studio.close()
    return sheets, empty, clipped


def review_sheet(args):
    wanted = read_arguments(args)
    objects = []
    for name in wanted["names"]:
        objects += [item for item in subject_objects(name) if item not in objects]
    points = subject_points(objects)
    if not len(points):
        raise ValueError("The objects have no visible geometry")
    size = wanted["size"]
    paths = {mode: os.path.join(wanted["output"], f"{wanted['name']}_{mode}.png") for mode in wanted["modes"]}
    metadata = os.path.join(wanted["output"], f"{wanted['name']}.json")
    check_outputs([*paths.values(), metadata], sources=[wanted["reference"]] if wanted["reference"] else [])
    existing = [os.path.basename(path) for path in [*paths.values(), metadata] if os.path.exists(path)]
    if existing and not wanted["replace"]:
        raise ValueError(f"{existing[0]} already exists: set on_exists to replace, or choose another name")
    mcp_check_render(size, size, 100, frames=len(wanted["modes"]) * len(wanted["views"]))
    reference = fitted_reference(wanted["reference"], size) if wanted["reference"] else None

    if wanted["camera"]:
        center, radius = wanted["camera"]
    else:
        center = (points.min(axis=0) + points.max(axis=0)) / 2
        radius = max(float(np.linalg.norm(points - center, axis=1).max()), 1e-5)
    findings = find_problems(objects)
    digest = source_digest(objects)
    sheets, empty, clipped = render_sheets(wanted, objects, center, radius)

    os.makedirs(wanted["output"], exist_ok=True)
    records, gap = [], 4
    for mode, pictures in sheets.items():
        if reference is not None and mode in ("shaded", "material"):
            pictures = [*pictures, ("reference", reference)]
        sheet = np.full((size, len(pictures) * (size + gap) - gap, 3), 90, dtype=np.uint8)
        cells = []
        for index, (view, picture) in enumerate(pictures):
            left = index * (size + gap)
            sheet[:, left : left + size] = picture
            cells.append({"view": view, "rect": [left, 0, size, size]})
        write_atomic(paths[mode], png_bytes(opaque(sheet)))
        records.append(
            {
                "mode": mode,
                "path": paths[mode],
                "size": [int(sheet.shape[1]), int(sheet.shape[0])],
                "sha256": sha256_file(paths[mode]),
                "cells": cells,
            }
        )
    counts = {level: sum(item["severity"] == level for item in findings) for level in ("error", "warn", "info")}
    result = {
        "format": FORMAT,
        "metadata": metadata,
        "source_digest": digest,
        "camera": {
            "center": [round(float(value), 6) for value in center],
            "radius": round(radius, 6),
            "projection": "orthographic",
            "size": size,
        },
        "sheets": records,
        "findings": findings[:200],
        "counts": counts,
        "status": "fail" if counts["error"] else "warn" if counts["warn"] else "pass",
        "checks": {"ok": not empty and not clipped, "empty": empty, "clipped": clipped},
    }
    document = {
        **{key: value for key, value in result.items() if key != "metadata"},
        "sheets": [{**record, "path": os.path.basename(record["path"])} for record in records],
        "objects": [item.name for item in objects],
        "blender": bpy.app.version_string,
        "source": {"file": bpy.data.filepath or None, "reference": wanted["reference"]},
        "samples": wanted["samples"],
    }
    write_atomic(metadata, (json.dumps(document, indent=1) + "\n").encode())
    return result


try:
    __result__ = review_sheet(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
