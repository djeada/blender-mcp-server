"""Change a humanoid's proportions through its named region groups, symmetrically.

Args:
    object (str): Mesh with "region.<part>" vertex groups, such as one made by humanoid-base-mesh.
    edits (list[dict]): Up to 32 edits, each with region and at least one of scale, translate, inflate:
        region (str): A name from humanoid-base-mesh's regions, with or without the "region." prefix.
            "upper_arm" changes upper_arm.L and upper_arm.R together, mirrored across X;
            "upper_arm.L" changes one side only.
        scale (float or list[float]): Positive factor or factors about the region's weighted center.
        translate (list[float]): Offset in object space at full weight; mirrored for the right side.
        inflate (float): Distance along vertex normals at full weight; negative thins.
    mode (str): shape_key adds a shape key; apply moves the vertices and the stored landmarks.
        Default: shape_key
    key_name (str): Name of the new shape key. Default: Proportions

Result:
    name, mode, affected, max_displacement, symmetry_error, symmetry_error_before, shape_key,
    landmarks_updated, regions (the groups changed) and warnings.

Each edit is measured from the starting shape and the results add up. Only positions change, so
topology, UVs, vertex weights and region groups are kept. On a symmetric mesh, paired and centre
edits keep it exactly symmetric; a one-sided edit or an X translation of a centre region does not,
and warnings says so, as it does when the mesh was already asymmetric. Landmarks move with
the nearest vertices in apply mode only; rig after applying. apply mode is refused when the mesh
has shape keys, and shared mesh data is refused.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
from mathutils import Vector
from mathutils.kdtree import KDTree

MAX_VERTICES = 200000
MAX_EDITS = 32


def vector(value, label):
    if len(value) != 3 or not all(isinstance(v, (int, float)) and math.isfinite(v) and abs(v) <= 1e3 for v in value):
        raise ValueError(f"{label} must be three finite numbers no larger than 1000")
    return Vector(value)


def editable_mesh(name):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{name}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{name}' must be in Object Mode")
    if obj.library or obj.data.library:
        raise ValueError(f"'{name}' is linked from another file")
    if obj.data.users - int(obj.data.use_fake_user) > 1:
        raise ValueError(f"'{name}' shares its mesh data with other objects; make it single-user first")
    if len(obj.data.vertices) > MAX_VERTICES:
        raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
    return obj


def weights_of(obj, group_name):
    group = obj.vertex_groups.get(group_name)
    if group is None:
        return None
    index = group.index
    weights = {}
    for vertex in obj.data.vertices:
        for item in vertex.groups:
            if item.group == index and item.weight > 0:
                weights[vertex.index] = item.weight
    return weights


def sides_of(obj, region):
    """Return [(group name, mirror flag)] for one region name."""
    if region.endswith((".L", ".R")):
        return [(f"region.{region}", region.endswith(".R"))]
    if obj.vertex_groups.get(f"region.{region}.L") and obj.vertex_groups.get(f"region.{region}.R"):
        return [(f"region.{region}.L", False), (f"region.{region}.R", True)]
    return [(f"region.{region}", False)]


def mirror_map(positions, tolerance):
    """Return each vertex's mirror across X = 0, or None when the mesh is not symmetric."""
    tree = KDTree(len(positions))
    for index, position in enumerate(positions):
        tree.insert(position, index)
    tree.balance()
    found = [tree.find(Vector((-p.x, p.y, p.z))) for p in positions]
    if any(distance > tolerance for _co, _index, distance in found):
        return None
    return [index for _co, index, _distance in found]


def parse(edit, number):
    if not isinstance(edit, dict) or not isinstance(edit.get("region"), str):
        raise ValueError(f"edit {number} needs a region name")
    unknown = sorted(set(edit) - {"region", "scale", "translate", "inflate"})
    if unknown:
        raise ValueError(f"edit {number} has unknown keys: {', '.join(unknown)}")
    scale = edit.get("scale")
    if scale is not None:
        scale = vector([scale] * 3 if isinstance(scale, (int, float)) else scale, f"edit {number} scale")
        if min(scale) <= 0 or max(scale) > 10:
            raise ValueError(f"edit {number} scale factors must be above 0 and at most 10")
    translate = vector(edit["translate"], f"edit {number} translate") if edit.get("translate") is not None else None
    inflate = edit.get("inflate") or 0.0
    if isinstance(inflate, bool) or not isinstance(inflate, (int, float)) or not math.isfinite(inflate):
        raise ValueError(f"edit {number} inflate must be a finite number")
    if scale is None and translate is None and not inflate:
        raise ValueError(f"edit {number} needs scale, translate or inflate")
    return scale, translate, float(inflate)


def symmetry_error(positions):
    tree = KDTree(len(positions))
    for index, position in enumerate(positions):
        tree.insert(position, index)
    tree.balance()
    return max((tree.find(Vector((-p.x, p.y, p.z)))[2] for p in positions), default=0.0)


def proportions(params):
    obj = editable_mesh(params["object"])
    mesh = obj.data
    edits = params.get("edits") or []
    if not 1 <= len(edits) <= MAX_EDITS:
        raise ValueError(f"Give 1 to {MAX_EDITS} edits")
    mode = params.get("mode", "shape_key")
    if mode not in ("shape_key", "apply"):
        raise ValueError("mode must be shape_key or apply")
    keys = mesh.shape_keys
    if mode == "apply" and keys:
        raise ValueError("apply mode cannot change a mesh with shape keys; use shape_key mode")

    base = keys.reference_key.data if keys else mesh.vertices
    positions = [item.co.copy() for item in base]
    normals = [vertex.normal.copy() for vertex in mesh.vertices]
    deltas = [Vector() for _ in positions]
    changed = []
    plans = []
    warnings = []
    size = max((max(p[k] for p in positions) - min(p[k] for p in positions) for k in range(3)), default=0.0)
    tolerance = 1e-4 * max(size, 1e-6)
    mirrors = mirror_map(positions, tolerance)
    before = symmetry_error(positions)
    if mirrors is None:
        warnings.append(f"The mesh was already asymmetric by {before:.4g} before these edits; they keep that")
    for number, edit in enumerate(edits, 1):
        scale, translate, inflate = parse(edit, number)
        region = edit["region"].removeprefix("region.")
        sides = sides_of(obj, region)
        sideways = len(sides) == 1 and translate is not None and abs(translate.x) > tolerance
        one_sided = region.endswith((".L", ".R"))
        if one_sided or sideways:
            reason = "changes one side only" if one_sided else "moves a centre region along X"
            warnings.append(f"edit {number} {reason}, so the result is not mirror-symmetric")
        symmetric = mirrors is not None and not (one_sided or sideways)
        parts = []
        for group_name, mirror in sides:
            weights = weights_of(obj, group_name)
            if weights is None:
                groups = sorted(g.name[7:] for g in obj.vertex_groups if g.name.startswith("region."))
                hint = f"; regions here: {', '.join(groups)}" if groups else "; the mesh has no region groups"
                raise ValueError(f"edit {number}: no vertex group '{group_name}'{hint}")
            if not weights:
                raise ValueError(f"edit {number}: '{group_name}' has no weighted vertices")
            parts.append((group_name, mirror, weights))
        plans.append((parts, symmetric, len(sides) == 1, scale, translate, inflate))
    for parts, symmetric, centred, scale, translate, inflate in plans:
        edit_deltas = [Vector() for _ in positions]
        for group_name, mirror, weights in parts:
            total = sum(weights.values())
            center = sum((positions[i] * w for i, w in weights.items()), Vector()) / total
            if symmetric and centred:
                center.x = 0.0
            offset = None
            if translate is not None:
                offset = translate.copy()
                if mirror:
                    offset.x = -offset.x
            for index, weight in weights.items():
                delta = Vector()
                if scale is not None:
                    delta += Vector((positions[index][k] - center[k]) * (scale[k] - 1) for k in range(3))
                if inflate:
                    delta += normals[index] * inflate
                if offset is not None:
                    delta += offset
                edit_deltas[index] += delta * weight
            changed.append(group_name)
        if symmetric:
            # Group weights and normals can differ slightly between mirrored vertices; the edit must not.
            edit_deltas = [
                (d + Vector((-edit_deltas[j].x, edit_deltas[j].y, edit_deltas[j].z))) / 2
                for d, j in zip(edit_deltas, mirrors, strict=True)
            ]
        for index, delta in enumerate(edit_deltas):
            deltas[index] += delta

    moved = {i: d for i, d in enumerate(deltas) if d.length > 1e-9}
    if not moved:
        raise ValueError("The edits move no vertex")
    result_positions = [p + deltas[i] for i, p in enumerate(positions)]
    shape_key = None
    landmarks_updated = False
    if mode == "apply":
        for index in moved:
            mesh.vertices[index].co = result_positions[index]
        marks = obj.get("humanoid_landmarks")
        if marks is not None:
            tree = KDTree(len(positions))
            for index, position in enumerate(positions):
                tree.insert(position, index)
            tree.balance()
            updated = {}
            for key, value in marks.to_dict().items():
                near = tree.find_n(Vector(value), 8)
                shift = sum((deltas[i] for _co, i, _d in near), Vector()) / max(1, len(near))
                updated[key] = [round(c, 5) for c in Vector(value) + shift]
            obj["humanoid_landmarks"] = updated
            landmarks_updated = True
    else:
        if keys is None:
            obj.shape_key_add(name="Basis", from_mix=False)
        key = obj.shape_key_add(name=params.get("key_name") or "Proportions", from_mix=False)
        for index, position in enumerate(result_positions):
            key.data[index].co = position
        key.value = 1.0
        shape_key = key.name
    mesh.update()
    return {
        "name": obj.name,
        "mode": mode,
        "affected": len(moved),
        "max_displacement": round(max(d.length for d in moved.values()), 6),
        "symmetry_error": round(symmetry_error(result_positions), 7),
        "symmetry_error_before": round(before, 7),
        "shape_key": shape_key,
        "landmarks_updated": landmarks_updated,
        "regions": changed,
        "warnings": warnings,
    }


try:
    __result__ = proportions(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
