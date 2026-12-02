"""Check objects against a game-asset profile: budgets, topology, UVs, transforms, naming, LODs, rig. Read-only.

Args:
    objects (list[str]): Mesh objects to check, 1 to 32.
    profile (str): mobile_prop, pc_prop, character, environment_modular or custom (only what
        overrides set). Default: pc_prop
    overrides (dict): Replace profile limits: max_triangles, warn_fraction, max_materials,
        max_texture_size, require_uv, require_applied_transforms, require_origin_at_base,
        allow_ngons, require_manifold, require_lods (count), require_rig, max_influences,
        name_pattern (regex), dimensions ({"min": [x, y, z], "max": [x, y, z]} in meters).
    exceptions (list[dict]): Intentional deviations: {"check": id, "object": name (optional),
        "reason": text}. A matching failure or warning is reported as exception with the reason.

Result:
    profile, limits, status (pass, warn or fail), counts (by status), objects (each name, status
    and checks: id, status pass|warn|fail|not_checked|exception, detail, and reason for exceptions).

Checks: triangles (evaluated, with modifiers), materials (count and empty slots), textures
(size, power of two, missing files), uv (map present, zero-area UV faces), transforms (applied
rotation and scale, negative scale), origin (at the bottom centre), naming, topology (loose
parts, degenerate faces, non-manifold edges, n-gons), modifiers (unapplied), dimensions, lods
(<name>_LOD1... objects), rig (Armature modifier, unweighted vertices, influences) and export
(always not_checked: export with blender_export_gltf or _fbx and import it in the engine).
UV overlap and deformation are not checked here; use uv-inspect and rig-pose-test. A pass
means these measurable checks pass, not that any engine certifies the asset.
Invalid input returns {"recipe_error": reason}.
"""

import math
import os
import re

import bmesh
import bpy

PROFILES = {
    "mobile_prop": {
        "max_triangles": 3000,
        "max_materials": 1,
        "max_texture_size": 1024,
        "require_uv": True,
        "require_applied_transforms": True,
        "require_origin_at_base": True,
        "allow_ngons": False,
        "require_manifold": False,
        "require_lods": 0,
        "require_rig": False,
    },
    "pc_prop": {
        "max_triangles": 20000,
        "max_materials": 3,
        "max_texture_size": 4096,
        "require_uv": True,
        "require_applied_transforms": True,
        "require_origin_at_base": True,
        "allow_ngons": True,
        "require_manifold": False,
        "require_lods": 0,
        "require_rig": False,
    },
    "character": {
        "max_triangles": 40000,
        "max_materials": 4,
        "max_texture_size": 4096,
        "require_uv": True,
        "require_applied_transforms": True,
        "require_origin_at_base": True,
        "allow_ngons": False,
        "require_manifold": True,
        "require_lods": 0,
        "require_rig": True,
        "max_influences": 4,
        "dimensions": {"min": [0.2, 0.05, 0.4], "max": [6, 6, 6]},
    },
    "environment_modular": {
        "max_triangles": 8000,
        "max_materials": 2,
        "max_texture_size": 2048,
        "require_uv": True,
        "require_applied_transforms": True,
        "require_origin_at_base": False,
        "allow_ngons": True,
        "require_manifold": False,
        "require_lods": 2,
        "require_rig": False,
    },
    "custom": {},
}
DEFAULTS = {
    "warn_fraction": 0.9,
    "max_influences": 4,
    "name_pattern": r"^[A-Za-z][A-Za-z0-9_\-]*$",
}
KNOWN = {
    "max_triangles",
    "warn_fraction",
    "max_materials",
    "max_texture_size",
    "require_uv",
    "require_applied_transforms",
    "require_origin_at_base",
    "allow_ngons",
    "require_manifold",
    "require_lods",
    "require_rig",
    "max_influences",
    "name_pattern",
    "dimensions",
}
MAX_VERTICES = 500000


def topology(mesh):
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        loose = sum(1 for v in bm.verts if not v.link_faces) + sum(1 for e in bm.edges if not e.link_faces)
        degenerate = sum(1 for f in bm.faces if f.calc_area() < 1e-12)
        open_edges = sum(1 for e in bm.edges if e.link_faces and not e.is_manifold)
        ngons = sum(1 for f in bm.faces if len(f.verts) > 4)
        return loose, degenerate, open_edges, ngons
    finally:
        bm.free()


def zero_uv_faces(mesh):
    layer = mesh.uv_layers.active
    count = 0
    for polygon in mesh.polygons:
        points = [layer.data[i].uv for i in polygon.loop_indices]
        area = 0.5 * abs(
            sum(points[i][0] * points[i - 1][1] - points[i - 1][0] * points[i][1] for i in range(len(points)))
        )
        count += area < 1e-12
    return count


def textures_of(obj):
    images = set()
    for slot in obj.material_slots:
        material = slot.material
        if material and material.use_nodes:
            for node in material.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.image:
                    images.add(node.image)
    return images


def check_object(obj, limits, depsgraph):
    checks = []

    def add(check, status, detail):
        checks.append({"id": check, "status": status, "detail": detail})

    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        triangles = sum(len(p.vertices) - 2 for p in mesh.polygons)
        budget = limits.get("max_triangles")
        if budget is None:
            add("triangles", "pass", f"{triangles} triangles; no budget set")
        elif triangles > budget:
            add("triangles", "fail", f"{triangles} triangles, over the budget of {budget}")
        elif triangles > budget * limits["warn_fraction"]:
            add("triangles", "warn", f"{triangles} of {budget} triangles")
        else:
            add("triangles", "pass", f"{triangles} of {budget} triangles")
        loose, degenerate, open_edges, ngons = topology(mesh)
        problems = []
        status = "pass"
        if loose or degenerate:
            status = "fail"
            problems.append(f"{loose} loose vertices or edges, {degenerate} zero-area faces")
        if open_edges:
            status = "fail" if limits.get("require_manifold") else ("warn" if status == "pass" else status)
            problems.append(f"{open_edges} open or non-manifold edges")
        if ngons and not limits.get("allow_ngons", True):
            status = "warn" if status == "pass" else status
            problems.append(f"{ngons} n-gons; engines triangulate them unpredictably")
        add("topology", status, "; ".join(problems) or "closed where required, no loose or degenerate parts")
        if limits.get("require_uv") is not None:
            if not mesh.uv_layers:
                add("uv", "fail" if limits["require_uv"] else "warn", "No UV map")
            else:
                zero = zero_uv_faces(mesh)
                add(
                    "uv",
                    "fail" if zero else "pass",
                    f"{zero} faces with no UV area"
                    if zero
                    else f"UV map {mesh.uv_layers.active.name}; overlap not checked here",
                )
    finally:
        evaluated.to_mesh_clear()

    slots = obj.material_slots
    empty = sum(1 for slot in slots if slot.material is None)
    most = limits.get("max_materials")
    if empty:
        add("materials", "fail", f"{empty} empty material slots")
    elif not slots:
        add("materials", "warn", "No material")
    elif most is not None and len(slots) > most:
        add("materials", "fail", f"{len(slots)} materials, more than {most}; each is a draw call")
    else:
        add("materials", "pass", f"{len(slots)} material slots")

    images = textures_of(obj)
    largest = limits.get("max_texture_size")
    if not images:
        add("textures", "not_checked", "No image textures; procedural materials must be baked for engines")
    else:
        issues, status = [], "pass"
        for image in sorted(images, key=lambda i: i.name):
            width, height = image.size
            if (
                image.source == "FILE"
                and not image.packed_file
                and not os.path.isfile(bpy.path.abspath(image.filepath))
            ):
                status = "fail"
                issues.append(f"{image.name}: file missing")
            elif largest is not None and max(width, height) > largest:
                status = "fail"
                issues.append(f"{image.name}: {width}x{height} over {largest}")
            elif width and height and (width & (width - 1) or height & (height - 1)):
                status = "warn" if status == "pass" else status
                issues.append(f"{image.name}: {width}x{height} is not a power of two")
        add("textures", status, "; ".join(issues) or f"{len(images)} images within limits")

    if limits.get("require_applied_transforms"):
        rotation = (
            any(abs(v) > 1e-4 for v in obj.rotation_euler)
            if obj.rotation_mode not in ("QUATERNION", "AXIS_ANGLE")
            else False
        )
        negative = any(v < 0 for v in obj.scale)
        scaled = any(abs(v - 1) > 1e-4 for v in obj.scale)
        if negative:
            add("transforms", "fail", "Negative scale flips normals in most engines; apply it")
        elif rotation or scaled:
            add("transforms", "warn", "Rotation or scale is not applied")
        else:
            add("transforms", "pass", "Rotation and scale applied")
    if limits.get("require_origin_at_base"):
        corners = [c for c in obj.bound_box]
        low_z = min(c[2] for c in corners)
        centre_x = (min(c[0] for c in corners) + max(c[0] for c in corners)) / 2
        centre_y = (min(c[1] for c in corners) + max(c[1] for c in corners)) / 2
        size = max(obj.dimensions) or 1.0
        off = max(abs(low_z), abs(centre_x), abs(centre_y))
        add("origin", "pass" if off <= 0.02 * size else "warn", f"origin is {off:.3g} from the bottom centre")
    pattern = limits.get("name_pattern")
    if pattern:
        add("naming", "pass" if re.fullmatch(pattern, obj.name) else "warn", f"'{obj.name}' against {pattern}")
    stack = [m.type for m in obj.modifiers if m.type != "ARMATURE"]
    add(
        "modifiers",
        "warn" if stack else "pass",
        f"Unapplied: {', '.join(stack)}" if stack else "No unapplied modifiers",
    )
    bounds = limits.get("dimensions")
    if bounds:
        size = list(obj.dimensions)
        inside = all(
            lo <= v <= hi for v, lo, hi in zip(sorted(size), sorted(bounds["min"]), sorted(bounds["max"]), strict=True)
        )
        add(
            "dimensions",
            "pass" if inside else "warn",
            f"{[round(v, 3) for v in size]} m; expected {bounds['min']} to {bounds['max']}",
        )
    wanted = limits.get("require_lods") or 0
    if wanted:
        found = [n for n in range(1, wanted + 1) if bpy.data.objects.get(f"{obj.name}_LOD{n}")]
        add(
            "lods",
            "pass" if len(found) == wanted else "fail",
            f"{len(found)} of {wanted} LODs named {obj.name}_LOD1...",
        )
    if limits.get("require_rig"):
        modifier = next(
            (m for m in obj.modifiers if m.type == "ARMATURE" and m.object and m.object.type == "ARMATURE"), None
        )
        if modifier is None:
            add("rig", "fail", "No Armature modifier with an armature")
        else:
            bones = {b.name for b in modifier.object.data.bones if b.use_deform}
            names = {g.index: g.name for g in obj.vertex_groups}
            unweighted = over = 0
            for vertex in obj.data.vertices:
                used = [g for g in vertex.groups if g.weight > 0 and names.get(g.group) in bones]
                unweighted += not used
                over += len(used) > limits["max_influences"]
            if unweighted:
                add("rig", "fail", f"{unweighted} vertices have no bone weight")
            elif over:
                add("rig", "warn", f"{over} vertices use more than {limits['max_influences']} bones")
            else:
                add("rig", "pass", f"Bound to '{modifier.object.name}', every vertex weighted")
    add("export", "not_checked", "Export and import in the target engine to confirm")
    return checks


def readiness(params):
    names = params.get("objects")
    if not isinstance(names, list) or not 1 <= len(names) <= 32:
        raise ValueError("objects must list 1 to 32 mesh objects")
    objects = []
    for name in names:
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != "MESH":
            raise ValueError(f"'{name}' is not a mesh object")
        if len(obj.data.vertices) > MAX_VERTICES:
            raise ValueError(f"'{name}' has more than {MAX_VERTICES} vertices")
        objects.append(obj)
    profile = params.get("profile", "pc_prop")
    if profile not in PROFILES:
        raise ValueError(f"profile must be one of {', '.join(PROFILES)}")
    overrides = params.get("overrides") or {}
    unknown = sorted(set(overrides) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown overrides: {', '.join(unknown)}")
    limits = {**DEFAULTS, **PROFILES[profile], **overrides}
    for key in ("max_triangles", "max_materials", "max_texture_size", "require_lods", "max_influences"):
        value = limits.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ValueError(f"{key} must be a non-negative integer")
    if not isinstance(limits["warn_fraction"], (int, float)) or not 0 < limits["warn_fraction"] <= 1:
        raise ValueError("warn_fraction must be above 0 and at most 1")
    try:
        re.compile(limits.get("name_pattern") or "")
    except re.error:
        raise ValueError("name_pattern is not a valid regular expression") from None
    bounds = limits.get("dimensions")
    if bounds is not None and (
        not isinstance(bounds, dict)
        or any(
            not isinstance(bounds.get(k), list)
            or len(bounds[k]) != 3
            or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in bounds[k])
            for k in ("min", "max")
        )
    ):
        raise ValueError("dimensions must be {min: [x, y, z], max: [x, y, z]}")
    exceptions = params.get("exceptions") or []
    if not isinstance(exceptions, list) or len(exceptions) > 64:
        raise ValueError("exceptions must be a list of up to 64 entries")
    for entry in exceptions:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("check"), str)
            or not isinstance(entry.get("reason"), str)
            or not entry["reason"].strip()
        ):
            raise ValueError("Each exception needs a check id and a reason")

    depsgraph = bpy.context.evaluated_depsgraph_get()
    reports = []
    counts = {"pass": 0, "warn": 0, "fail": 0, "not_checked": 0, "exception": 0}
    for obj in objects:
        checks = check_object(obj, limits, depsgraph)
        for check in checks:
            if check["status"] in ("warn", "fail"):
                match = next(
                    (e for e in exceptions if e["check"] == check["id"] and e.get("object") in (None, obj.name)), None
                )
                if match:
                    check["status"] = "exception"
                    check["reason"] = match["reason"][:200]
            counts[check["status"]] += 1
        worst = (
            "fail"
            if any(c["status"] == "fail" for c in checks)
            else "warn"
            if any(c["status"] == "warn" for c in checks)
            else "pass"
        )
        reports.append({"name": obj.name, "status": worst, "checks": checks})
    status = "fail" if counts["fail"] else "warn" if counts["warn"] else "pass"
    return {"profile": profile, "limits": limits, "status": status, "counts": counts, "objects": reports}


try:
    __result__ = readiness(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
