# mcp:include _shared/sprite_io.py
"""Measure the style of existing assets: size, density, bevels, materials, palette, texel density, names and rigs.

Read-only. It reports what can be measured and lists what cannot; it does not judge style.

Args:
    objects (list[str]): Each entry (object with its children, or collection) is one asset, 1 to 64. Required
    path (str): Also write a contact sheet of the assets as seen from the front right, a .png. Default: none
    size (int): Side of one picture on the sheet, 64 to 512. Default: 192
    samples (int): Cycles samples of the sheet, 1 to 512. Default: 16
    on_exists (str): For the sheet: error or replace. Default: error

Result:
    format ("blender-mcp-style/1") and assets, each with
    name, objects (count), dimensions [x, y, z] in world units, proportions (each side over the longest),
    triangles, surface_area, triangles_per_m2,
    bevel {bevelled_length, sharp_length, bevelled_share, median_width, relative_width}: narrow strips that round a
        corner of 45 degrees or more, against corners left sharp. Shares are null when there is no such corner
    materials [{name, color, roughness, metallic, share}]: share of the surface; a value set by nodes is null
    palette [{hex, share}]: base colours, joined when close. A textured material counts with its picture's mean colour
    texel_density (texture pixels per world unit, area-weighted) or null, texture_sizes
    naming {name, convention, prefix, suffix}, rig {bones, deform_bones, max_influences} or null
    missing [names of what could not be measured, with the reason]
    sheet {path, size, sha256, cells [{name, rect}]} when path is given.
Invalid input returns {"recipe_error": reason}.
"""

import math
import os
import re

import bmesh
import bpy
import numpy as np

FORMAT = "blender-mcp-style/1"
MAX_VERTICES = 400_000
CORNER = math.radians(45)  # a turn of this much is a corner
GENTLE = math.radians(4)
CLOSE_COLORS = 24.0  # display levels between base colours counted as one
CONVENTIONS = (
    ("snake_case", r"[a-z0-9]+(_[a-z0-9]+)+"),
    ("kebab-case", r"[a-z0-9]+(-[a-z0-9]+)+"),
    ("UPPER_SNAKE", r"[A-Z0-9]+(_[A-Z0-9]+)+"),
    ("Prefix_Name", r"[A-Z][A-Za-z0-9]*(_[A-Za-z0-9]+)+"),
    ("lower", r"[a-z][a-z0-9]*"),
    ("camelCase", r"[a-z]+([A-Z][a-z0-9]*)+"),
    ("PascalCase", r"[A-Z][a-z0-9]*([A-Z][a-z0-9]*)*"),
)


def naming(name):
    stem = re.sub(r"\.\d{3}$", "", name)
    kind = next((label for label, pattern in CONVENTIONS if re.fullmatch(pattern, stem)), "other")
    parts = re.split(r"[_-]", stem)
    return {
        "name": name,
        "convention": kind,
        "prefix": parts[0] if len(parts) > 1 else None,
        "suffix": parts[-1] if len(parts) > 2 or (len(parts) == 2 and len(parts[-1]) <= 4) else None,
    }


# --- bevels


def across(face, edge):
    """The edge of a four-sided face opposite to `edge`."""
    loop = next(loop for loop in face.loops if loop.edge is edge)
    return loop.link_loop_next.link_loop_next.edge


def width_of(face, edge):
    length = (edge.calc_length() + across(face, edge).calc_length()) / 2
    return face.calc_area() / length if length > 1e-9 else math.inf


def turn(edge):
    return edge.calc_face_angle(0.0) if len(edge.link_faces) == 2 else 0.0


def strip_from(face, edge):
    """Follow narrow faces away from `edge` until a wide face. Returns (faces, width, turning, wide face) or None."""
    first = width_of(face, edge)
    faces, total, angle = [face], first, turn(edge)
    current, leave = face, across(face, edge)
    for _ in range(16):
        if len(leave.link_faces) != 2:
            return None
        angle += turn(leave)
        following = next(item for item in leave.link_faces if item is not current)
        if following in faces:
            return None
        wide = following.calc_area() / max(leave.calc_length(), 1e-9)
        if wide > first * 2.5:
            return faces, total, angle, following
        if len(following.verts) != 4 or turn(leave) < GENTLE:
            return None
        faces.append(following)
        total += width_of(following, leave)
        current, leave = following, across(following, leave)
    return None


def bevels(bm):
    """Lengths of corners rounded by a narrow strip and of corners left sharp, and the strips' widths."""
    strips, taken = {}, set()
    for edge in bm.edges:
        if len(edge.link_faces) != 2 or turn(edge) < GENTLE:
            continue
        for face in edge.link_faces:
            other = next(item for item in edge.link_faces if item is not face)
            if len(face.verts) != 4 or face in taken:
                continue
            width = width_of(face, edge)
            if other.calc_area() / max(edge.calc_length(), 1e-9) <= width * 2.5 or edge.calc_length() < width * 1.2:
                continue
            found = strip_from(face, edge)
            if found is None or found[2] < CORNER:
                continue
            taken.update(found[0])
            strips[face.index] = (edge.calc_length(), found[1])
    rounded_length = sum(length for length, _ in strips.values())
    widths = sorted((width, length) for length, width in strips.values())
    middle, running = None, 0.0
    for width, length in widths:
        running += length
        if running >= rounded_length / 2:
            middle = width
            break
    # Where strips meet, a bevel leaves small patches with steep edges of their own: they belong to the rounding.
    touched = {vertex for face in taken for vertex in face.verts}
    sharp = sum(
        edge.calc_length()
        for edge in bm.edges
        if len(edge.link_faces) == 2
        and turn(edge) >= CORNER
        and not any(face in taken for face in edge.link_faces)
        and not (middle and edge.calc_length() < middle * 1.5 and any(vertex in touched for vertex in edge.verts))
    )
    return rounded_length, sharp, middle


# --- materials


def socket_value(node, names):
    socket = next((node.inputs[name] for name in names if name in node.inputs), None)
    return None if socket is None or socket.is_linked else socket.default_value


def image_behind(node, name):
    """The picture directly behind an input, also through one mixing or adjusting node."""
    socket = node.inputs.get(name)
    waiting = [link.from_node for link in socket.links] if socket is not None else []
    for _ in range(4):
        for item in waiting:
            if item.type == "TEX_IMAGE" and item.image:
                return item.image
        waiting = [link.from_node for item in waiting for port in item.inputs for link in port.links]
    return None


def mean_color(image):
    """The picture's mean colour in display values, over what is not transparent."""
    if not image.size[0] or not image.size[1]:
        return None
    pixels = read_array_pixels(image).reshape(-1, image.channels)
    if not len(pixels):
        return None
    pixels = pixels[:: max(1, len(pixels) // 200_000)]
    color = pixels[:, :3] if image.channels >= 3 else np.repeat(pixels[:, :1], 3, axis=1)
    if image.channels == 4 and (pixels[:, 3] > 0.5).any():
        color = color[pixels[:, 3] > 0.5]
    mean = color.mean(axis=0)
    return srgb_encode(mean) if image.is_float else np.clip(mean, 0, 1)


def describe_material(material):
    """(record, display colour or None, base colour image or None)."""
    record = {"name": material.name, "color": None, "roughness": None, "metallic": None}
    image = None
    if material.node_tree is None:
        color = srgb_encode(np.array(material.diffuse_color[:3], dtype=float))
        record.update(roughness=round(material.roughness, 3), metallic=round(material.metallic, 3))
    else:
        color = None
        node = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if node is not None:
            base = socket_value(node, ["Base Color"])
            if base is not None:
                color = srgb_encode(np.array(base[:3], dtype=float))
            else:
                image = image_behind(node, "Base Color")
                color = mean_color(image) if image else None
            for key, name in (("roughness", "Roughness"), ("metallic", "Metallic")):
                value = socket_value(node, [name])
                record[key] = None if value is None else round(float(value), 3)
    if color is not None:
        record["color"] = to_hex(np.rint(color * 255))
    return record, color, image


def join_palette(colors):
    """Base colours with their share of the surface, close ones joined under the larger."""
    kept = []
    for color, area in sorted(colors, key=lambda item: (-item[1], tuple(item[0]))):
        near = next((entry for entry in kept if np.linalg.norm((entry[0] - color) * 255) < CLOSE_COLORS), None)
        if near:
            near[1] += area
        else:
            kept.append([color, area])
    total = sum(area for _, area in kept) or 1.0
    return [{"hex": to_hex(np.rint(color * 255)), "share": round(area / total, 4)} for color, area in kept[:16]]


# --- assets


def measure(name, objects):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    points = subject_points(objects)
    if not len(points):
        raise ValueError(f"{name!r} has no visible geometry")
    dimensions = points.max(axis=0) - points.min(axis=0)
    longest = float(max(dimensions.max(), 1e-9))
    triangles, area, missing = 0, 0.0, []
    lengths, widths = [0.0, 0.0], []
    areas, texels, sizes = {}, [], set()
    described, colors, no_uv = {}, [], False
    for obj in objects:
        if obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"} or obj.hide_render:
            continue
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        if mesh is None or not mesh.polygons:
            continue
        bm = bmesh.new()
        try:
            if len(mesh.vertices) > MAX_VERTICES:
                missing.append(f"bevel: {obj.name} has more than {MAX_VERTICES} vertices")
            bm.from_mesh(mesh)
            bm.transform(evaluated.matrix_world)
            bm.normal_update()
            bm.faces.ensure_lookup_table()
            triangles += sum(len(face.verts) - 2 for face in bm.faces)
            if len(mesh.vertices) <= MAX_VERTICES:
                rounded_length, sharp, middle = bevels(bm)
                lengths[0] += rounded_length
                lengths[1] += sharp
                if middle is not None:
                    widths.append((middle, rounded_length))
            layer = bm.loops.layers.uv.active
            by_slot = {}
            for face in bm.faces:
                entry = by_slot.setdefault(face.material_index, [0.0, 0.0])
                entry[0] += face.calc_area()
                if layer:
                    corners = [loop[layer].uv for loop in face.loops]
                    entry[1] += (
                        abs(
                            sum(
                                a[0] * b[1] - b[0] * a[1]
                                for a, b in zip(corners, corners[1:] + corners[:1], strict=True)
                            )
                        )
                        / 2
                    )
        finally:
            bm.free()
            evaluated.to_mesh_clear()
        for index, (surface, uv_area) in by_slot.items():
            area += surface
            material = obj.material_slots[index].material if index < len(obj.material_slots) else None
            if material is None:
                continue
            if material.name not in described:
                described[material.name] = describe_material(material)
            areas[material.name] = areas.get(material.name, 0.0) + surface
            image = described[material.name][2]
            if image and image.size[0] and surface > 0:
                sizes.add(tuple(image.size))
                if layer and uv_area > 0:
                    texels.append((math.sqrt(uv_area * image.size[0] * image.size[1] / surface), surface))
                else:
                    no_uv = True
    materials = []
    for key in sorted(areas, key=lambda item: (-areas[item], item)):
        record, color, _ = described[key]
        materials.append({**record, "share": round(areas[key] / area, 4) if area else 0.0})
        if color is not None:
            colors.append((color, areas[key]))
        else:
            missing.append(f"palette: the base colour of {key} comes from nodes")
        missing += [f"{part}: set by nodes in {key}" for part in ("roughness", "metallic") if record[part] is None]
    if not materials:
        missing.append("materials: none assigned")
    if not texels:
        missing.append(f"texel_density: {'a textured surface has no UV map' if no_uv else 'no image textures'}")
    corners = sum(lengths)
    if not corners:
        missing.append("bevel: no corners of 45 degrees or more")
    width = sorted(widths)[len(widths) // 2][0] if widths else None
    rigs = [obj for obj in objects if obj.type == "ARMATURE"]
    named = bpy.data.objects.get(name) or objects[0]
    return {
        "name": name,
        "objects": len(objects),
        "dimensions": [round(float(value), 5) for value in dimensions],
        "proportions": [round(float(value) / longest, 4) for value in dimensions],
        "triangles": triangles,
        "surface_area": round(area, 5),
        "triangles_per_m2": round(triangles / area, 3) if area > 0 else None,
        "bevel": {
            "bevelled_length": round(lengths[0], 4),
            "sharp_length": round(lengths[1], 4),
            "bevelled_share": round(lengths[0] / corners, 4) if corners else None,
            "median_width": round(width, 5) if width is not None else None,
            "relative_width": round(width / longest, 5) if width is not None else None,
        },
        "materials": materials,
        "palette": join_palette(colors),
        "texel_density": round(sum(d * a for d, a in texels) / sum(a for _, a in texels), 3) if texels else None,
        "texture_sizes": sorted([int(w), int(h)] for w, h in sizes),
        "naming": naming(name if name in bpy.data.collections else named.name),
        "rig": describe_rig(rigs[0], objects) if rigs else None,
        "missing": missing,
    }


def describe_rig(rig, objects):
    deform = {bone.name for bone in rig.data.bones if bone.use_deform}
    most = 0
    for obj in objects:
        if obj.type == "MESH" and any(m.type == "ARMATURE" and m.object == rig for m in obj.modifiers):
            groups = {group.index for group in obj.vertex_groups if group.name in deform}
            for vertex in obj.data.vertices:
                most = max(most, sum(g.weight > 0 and g.group in groups for g in vertex.groups))
    return {"bones": len(rig.data.bones), "deform_bones": len(deform), "max_influences": most}


def contact_sheet(entries, size, samples):
    axes, columns = view_axes(35, 22), math.ceil(math.sqrt(len(entries)))
    rows = math.ceil(len(entries) / columns)
    sheet, cells = np.full((rows * size, columns * size, 3), 60, dtype=np.uint8), []
    for index, (name, objects) in enumerate(entries):
        points = subject_points(objects)
        center = (points.min(axis=0) + points.max(axis=0)) / 2
        radius = max(float(np.linalg.norm(points - center, axis=1).max()), 1e-5)
        studio = Studio(objects, samples, "studio")
        try:
            studio.aim(center, axes, radius * 2 / 0.92, radius, (size, size))
            picture = straight_rgba(studio.shoot())
        finally:
            studio.close()
        x, y = index % columns * size, index // columns * size
        sheet[y : y + size, x : x + size] = over(picture, np.full((size, size, 3), (205, 208, 213), dtype=np.uint8))
        cells.append({"name": name, "rect": [x, y, size, size]})
    return opaque(sheet), cells


def style_measure(args):
    if unknown := sorted(set(args) - {"objects", "path", "size", "samples", "on_exists"}):
        raise ValueError(f"Unknown argument: {unknown[0]}")
    names, path = args.get("objects"), args.get("path")
    if not isinstance(names, list) or not 1 <= len(names) <= 64 or not all(isinstance(name, str) for name in names):
        raise ValueError("'objects' must list 1 to 64 object or collection names")
    if len(set(names)) != len(names):
        raise ValueError("'objects' lists a name twice")
    size, samples = whole(args.get("size", 192), "size", 64, 512), whole(args.get("samples", 16), "samples", 1, 512)
    if args.get("on_exists", "error") not in ("error", "replace"):
        raise ValueError("'on_exists' must be error or replace")
    if path is not None:
        if not isinstance(path, str) or not os.path.isabs(path) or not path.lower().endswith(".png"):
            raise ValueError("'path' must be an absolute .png path")
        path = checked_path(path)
        check_outputs([path])
        if os.path.exists(path) and args.get("on_exists", "error") != "replace":
            raise ValueError(f"{os.path.basename(path)} already exists: set on_exists to replace")
        mcp_check_render(size, size, 100, frames=len(names))
    entries = [(name, subject_objects(name)) for name in names]
    result = {"format": FORMAT, "assets": [measure(name, objects) for name, objects in entries]}
    if path is not None:
        sheet, cells = contact_sheet(entries, size, samples)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_atomic(path, png_bytes(sheet))
        result["sheet"] = {
            "path": path,
            "size": [int(sheet.shape[1]), int(sheet.shape[0])],
            "sha256": sha256_file(path),
            "cells": cells,
        }
    return result


try:
    __result__ = style_measure(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
