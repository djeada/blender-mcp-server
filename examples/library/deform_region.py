"""Move, scale or inflate part of a mesh with a soft falloff, optionally mirrored.

Args:
    object (str): Mesh object to deform.
    center (list[float]): Middle of the region in the mesh's object space.
    radius (float): Vertices closer than this to the center are affected.
    falloff (str): smooth, linear, sharp or constant. Default: smooth
    translate (list[float]): Offset at full weight.
    scale (float or list[float]): Positive factor or factors about the center at full weight.
    inflate (float): Distance along vertex normals at full weight; negative shrinks.
    vertex_group (str): Optional vertex group whose weights also multiply the effect.
    symmetry (str): none, x, y or z mirrors the brush across that object-space plane. Default: none
    mode (str): shape_key adds a new shape key and leaves the base shape alone; apply moves the
        mesh vertices. Default: shape_key
    key_name (str): Name of the new shape key. Default: Deform
    source (str): mix measures from the shape you see, so the new shape key adds only this edit;
        basis ignores existing shape keys. Default: mix
    distance (str): straight measures reach through space; surface measures it along the mesh, so
        unconnected or opposite surfaces are not touched. Default: straight

Result:
    name, mode, affected, max_displacement, vertices, and shape_key.

Operations run in the order scale, inflate, translate, each measured from the starting shape.
Only positions change, so topology, UVs and vertex weights are preserved. With symmetry,
overlapping brushes are averaged, so a symmetric mesh stays symmetric and vertices on the
plane stay on it. The mesh itself is not checked for symmetry. Shared mesh data is refused.
apply mode is refused when the mesh has shape keys.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import heapq
import math

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

MAX_VERTICES = 200000
FALLOFFS = {
    "smooth": lambda t: 1 - t * t * (3 - 2 * t),
    "linear": lambda t: 1 - t,
    "sharp": lambda t: (1 - t) ** 2,
    "constant": lambda t: 1.0,
}


def vector(value, label):
    if len(value) != 3 or not all(math.isfinite(item) and abs(item) <= 1e6 for item in value):
        raise ValueError(f"{label} must be three finite numbers no larger than 1e6")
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
    return obj


def shape_positions(obj, source):
    """The visible mix of shape keys, or the Basis. Blender computes the mix on a temporary key."""
    keys = obj.data.shape_keys
    if keys is None:
        return [v.co.copy() for v in obj.data.vertices]
    if not keys.use_relative or obj.show_only_shape_key:
        raise ValueError("Sculpting needs relative shape keys with 'show only active' off")
    if source == "basis":
        return [item.co.copy() for item in keys.reference_key.data]
    active = obj.active_shape_key_index
    mixed = obj.shape_key_add(name="mcp-mix", from_mix=True)
    try:
        return [item.co.copy() for item in mixed.data]
    finally:
        obj.shape_key_remove(mixed)
        obj.active_shape_key_index = active


def vertex_normals(faces, positions):
    normals = [Vector() for _ in positions]
    for face in faces:
        total = Vector()
        for a, b in zip(face, face[1:] + face[:1], strict=True):
            total += positions[a].cross(positions[b])
        for index in face:
            normals[index] += total
    return [n.normalized() for n in normals]


def surface_distances(faces, positions, seeds, limit):
    """Distance along edges and face diagonals from the seed vertices, up to limit."""
    near = {}
    for face in faces:
        for a in face:
            near.setdefault(a, set()).update(face)
    best = dict(seeds)
    queue = [(distance, index) for index, distance in seeds.items()]
    heapq.heapify(queue)
    while queue:
        distance, index = heapq.heappop(queue)
        if distance > best.get(index, math.inf) or distance >= limit:
            continue
        for other in near.get(index, ()):
            step = distance + (positions[index] - positions[other]).length
            if step < best.get(other, math.inf) and step < limit:
                best[other] = step
                heapq.heappush(queue, (step, other))
    return best


def distances_from(faces, positions, tree, center, radius):
    """Distance along the mesh from the surface point nearest to center."""
    hit = tree.find_nearest(center, radius)
    if hit[2] is None:
        return {}
    seeds = {i: (positions[i] - center).length for i in faces[hit[2]]}
    return surface_distances(faces, positions, seeds, radius)


def deform_region(params):
    obj = editable_mesh(params["object"])
    mesh = obj.data
    if len(mesh.vertices) > MAX_VERTICES:
        raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
    center = vector(params["center"], "center")
    radius = float(params["radius"])
    if not (math.isfinite(radius) and radius > 0):
        raise ValueError("radius must be positive")
    falloff = params.get("falloff", "smooth")
    if falloff not in FALLOFFS:
        raise ValueError(f"falloff must be one of {', '.join(FALLOFFS)}")
    symmetry = params.get("symmetry", "none")
    if symmetry not in ("none", "x", "y", "z"):
        raise ValueError("symmetry must be none, x, y or z")
    mode = params.get("mode", "shape_key")
    if mode not in ("shape_key", "apply"):
        raise ValueError("mode must be shape_key or apply")
    keys = mesh.shape_keys
    if mode == "apply" and keys:
        raise ValueError("apply mode cannot change a mesh with shape keys; use shape_key mode")

    translate = vector(params["translate"], "translate") if params.get("translate") is not None else None
    scale = params.get("scale")
    if scale is not None:
        scale = vector([scale] * 3 if isinstance(scale, (int, float)) else scale, "scale")
        if min(scale) <= 0:
            raise ValueError("scale factors must be positive")
    inflate = float(params.get("inflate") or 0.0)
    if not math.isfinite(inflate):
        raise ValueError("inflate must be finite")
    if translate is None and scale is None and not inflate:
        raise ValueError("Give at least one of translate, scale or inflate")

    group = None
    if params.get("vertex_group") is not None:
        group = obj.vertex_groups.get(params["vertex_group"])
        if group is None:
            raise ValueError(f"'{obj.name}' has no vertex group '{params['vertex_group']}'")

    source = params.get("source", "mix")
    if source not in ("mix", "basis"):
        raise ValueError("source must be mix or basis")
    reach = params.get("distance", "straight")
    if reach not in ("straight", "surface"):
        raise ValueError("distance must be straight or surface")
    positions = shape_positions(obj, source)
    faces = [list(p.vertices) for p in mesh.polygons]
    normals = vertex_normals(faces, positions) if keys else [vertex.normal.copy() for vertex in mesh.vertices]
    brushes = [(center, translate)]
    axis = None if symmetry == "none" else "xyz".index(symmetry)
    if axis is not None:
        mirrored_center = center.copy()
        mirrored_center[axis] = -mirrored_center[axis]
        mirrored_translate = None
        if translate is not None:
            mirrored_translate = translate.copy()
            mirrored_translate[axis] = -mirrored_translate[axis]
        brushes.append((mirrored_center, mirrored_translate))

    along = None
    if reach == "surface":
        if not faces:
            raise ValueError("Surface distance needs faces")
        tree = BVHTree.FromPolygons(positions, faces)
        along = [distances_from(faces, positions, tree, brush_center, radius) for brush_center, _ in brushes]
    moved = {}
    for index, position in enumerate(positions):
        mask = 1.0
        if group is not None:
            mask = next((g.weight for g in mesh.vertices[index].groups if g.group == group.index), 0.0)
        if mask <= 0:
            continue
        weighted, total, strongest = Vector(), 0.0, 0.0
        for brush, (brush_center, brush_translate) in enumerate(brushes):
            distance = (position - brush_center).length if along is None else along[brush].get(index, radius)
            if distance >= radius:
                continue
            weight = FALLOFFS[falloff](distance / radius)
            delta = Vector()
            if scale is not None:
                delta += Vector((position[k] - brush_center[k]) * (scale[k] - 1) for k in range(3))
            if inflate:
                delta += normals[index] * inflate
            if brush_translate is not None:
                delta += brush_translate
            weighted += delta * weight
            total += weight
            strongest = max(strongest, weight)
        if total > 0:
            offset = weighted * (strongest * mask / total)
            if offset.length > 1e-9:
                moved[index] = offset
    if not moved:
        raise ValueError("No vertex is affected; check center and radius, which are in the mesh's object space")

    shape_key = None
    if mode == "apply":
        for index, offset in moved.items():
            mesh.vertices[index].co = positions[index] + offset
    else:
        if keys is None:
            obj.shape_key_add(name="Basis", from_mix=False)
        key = obj.shape_key_add(name=params.get("key_name") or "Deform", from_mix=False)
        # The key holds the Basis plus this edit alone, so other keys are not counted twice.
        for item, base in zip(key.data, mesh.shape_keys.reference_key.data, strict=True):
            item.co = base.co
        for index, offset in moved.items():
            key.data[index].co = key.data[index].co + offset
        key.value = 1.0
        shape_key = key.name
    mesh.update()
    return {
        "name": obj.name,
        "mode": mode,
        "affected": len(moved),
        "max_displacement": max(offset.length for offset in moved.values()),
        "vertices": len(mesh.vertices),
        "shape_key": shape_key,
    }


try:
    __result__ = deform_region(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
