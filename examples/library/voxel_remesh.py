"""Rebuild a closed mesh as even quads with voxel remeshing, within a size budget.

Args:
    object (str): Mesh object to remesh.
    voxel_size (float): Edge length of a voxel in object space. Smaller keeps more detail.
    adaptivity (float): 0 to 1; above 0, flat areas use fewer faces and may get triangles. Default: 0
    mode (str): modifier adds a Remesh modifier and keeps the mesh; apply rewrites the mesh. Default: modifier
    max_faces (int): Refuse when the estimated or the actual face count is above this, up to 500000.
        Default: 100000

Result:
    name, mode, modifier, vertices, faces, closed, estimated_faces, lost, and warnings.

This merges overlapping shells into one surface. It is not animation-friendly retopology: edge
flow is lost, as are UVs, vertex weights and per-face material choices (listed in lost). Parts thinner than a voxel can
disappear. The estimate is surface area divided by voxel area; real results are often larger, so
the remeshed result is counted too and rejected before it is kept. apply mode refuses shared mesh
data, shape keys and existing modifiers. Open meshes are refused.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy

MAX_FACES = 500000
MAX_CELLS_PER_AXIS = 2000


def mesh_object(name, destructive):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{name}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{name}' must be in Object Mode")
    bpy.context.view_layer.update()  # objects created a moment ago are not listed until then
    if bpy.context.view_layer.objects.get(obj.name) != obj:
        raise ValueError(f"'{name}' is not in the current view layer")
    if obj.library or (destructive and obj.data.library):
        raise ValueError(f"'{name}' is linked from another file")
    if destructive:
        if obj.data.users - int(obj.data.use_fake_user) > 1:
            raise ValueError(f"'{name}' shares its mesh data with other objects; make it single-user first")
        if obj.data.shape_keys:
            raise ValueError(f"'{name}' has shape keys, which applying would destroy; use modifier mode")
        if obj.modifiers:
            raise ValueError(f"apply mode would also bake the modifiers of '{name}'; apply or remove them first")
    return obj


def evaluated_copy(obj):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    return bpy.data.meshes.new_from_object(
        obj.evaluated_get(depsgraph), preserve_all_data_layers=True, depsgraph=depsgraph
    )


def measure(mesh):
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        closed = bool(bm.faces) and all(len(edge.link_faces) == 2 for edge in bm.edges)
        return closed, sum(face.calc_area() for face in bm.faces)
    finally:
        bm.free()


def voxel_remesh(params):
    mode = params.get("mode", "modifier")
    if mode not in ("modifier", "apply"):
        raise ValueError("mode must be modifier or apply")
    obj = mesh_object(params["object"], destructive=mode == "apply")
    size = float(params["voxel_size"])
    adaptivity = float(params.get("adaptivity", 0.0))
    budget = int(params.get("max_faces", 100000))
    if not (math.isfinite(size) and size > 0):
        raise ValueError("voxel_size must be positive")
    if not (math.isfinite(adaptivity) and 0 <= adaptivity <= 1):
        raise ValueError("adaptivity must be between 0 and 1")
    if not 1 <= budget <= MAX_FACES:
        raise ValueError(f"max_faces must be between 1 and {MAX_FACES}")
    if len(obj.data.polygons) > MAX_FACES:
        raise ValueError(f"The mesh has more than {MAX_FACES} faces")

    # Blender returns the original for objects it skips, so a remesh would "succeed" and change nothing.
    if obj.evaluated_get(bpy.context.evaluated_depsgraph_get()) == obj:
        raise ValueError(f"Blender does not evaluate '{obj.name}'; enable it and its collections in viewports")
    source = evaluated_copy(obj)
    try:
        closed, area = measure(source)
        if not closed:
            raise ValueError("Voxel remeshing needs a closed mesh; close its holes first")
        extents = [max(v.co[k] for v in source.vertices) - min(v.co[k] for v in source.vertices) for k in range(3)]
        old_layers = {
            "uv_layers": bool(source.uv_layers),
            "vertex_weights": any(len(vertex.groups) for vertex in source.vertices),
            "color_attributes": bool(source.color_attributes),
            "material_assignments": len({face.material_index for face in source.polygons}) > 1,
        }
    finally:
        bpy.data.meshes.remove(source)
    estimated = math.ceil(area / (size * size))
    if estimated > budget:
        suggestion = math.sqrt(area / budget)
        raise ValueError(
            f"About {estimated} faces would exceed max_faces {budget}; use a voxel_size of at least {suggestion:.4g}"
        )
    if max(extents) / size > MAX_CELLS_PER_AXIS:
        raise ValueError(f"The mesh spans more than {MAX_CELLS_PER_AXIS} voxels; use a larger voxel_size")
    warnings = []
    if size > min(extents):
        warnings.append("voxel_size is larger than the thinnest dimension, so shape will be lost")

    modifier = obj.modifiers.new("McpRemesh", "REMESH")
    result = None
    keep_modifier = False
    try:
        modifier.mode = "VOXEL"
        modifier.voxel_size = size
        modifier.adaptivity = adaptivity
        result = evaluated_copy(obj)
        if not result.polygons:
            raise ValueError("Nothing survived remeshing; use a smaller voxel_size")
        if len(result.polygons) > budget:
            suggestion = size * math.sqrt(len(result.polygons) / budget) * 1.05
            raise ValueError(
                f"Remeshing made {len(result.polygons)} faces, over max_faces {budget}; use a voxel_size of at "
                f"least {suggestion:.4g}"
            )
        closed = measure(result)[0]
        counts = (len(result.vertices), len(result.polygons))
        if mode == "apply":
            obj.modifiers.remove(modifier)
            modifier = None
            old = obj.data
            materials = list(old.materials)
            result.materials.clear()
            for material in materials:
                result.materials.append(material)
            obj.data = result
            result = None
            if old.users == 0:
                name = old.name
                bpy.data.meshes.remove(old)
                obj.data.name = name
        else:
            keep_modifier = True
    finally:
        if result is not None:
            bpy.data.meshes.remove(result)
        if modifier is not None and not keep_modifier:
            obj.modifiers.remove(modifier)
    return {
        "name": obj.name,
        "mode": mode,
        "modifier": modifier.name if modifier is not None else None,
        "vertices": counts[0],
        "faces": counts[1],
        "closed": closed,
        "estimated_faces": estimated,
        "lost": [layer for layer, present in old_layers.items() if present],
        "warnings": warnings,
    }


try:
    __result__ = voxel_remesh(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
