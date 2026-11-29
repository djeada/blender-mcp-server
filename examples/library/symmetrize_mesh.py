"""Replace one side of a mesh with a mirror image of the other and weld the seam.

Args:
    object (str): Mesh object to change.
    axis (str): x, y or z, the object-space axis that the mirror plane is perpendicular to. Default: x
    keep (str): positive or negative, the side that is kept and copied. Default: positive
    merge_distance (float): Vertices this close to the plane are welded onto it. Default: 0.0001

Result:
    name, vertices, faces, vertices_before, faces_before, boundary_edges, closed, and warnings.

This rewrites the mesh, cutting faces that cross the plane. For a non-destructive version use
a Mirror modifier. Data on the kept side is copied to the new side, so mirrored UVs overlap
their source and vertex groups are not renamed from left to right. Shared mesh data and shape
keys are refused. Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy

MAX_VERTICES = 100000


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


def symmetrize_mesh(params):
    obj = editable_mesh(params["object"])
    mesh = obj.data
    if len(mesh.vertices) > MAX_VERTICES:
        raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
    if mesh.shape_keys:
        raise ValueError("A mesh with shape keys cannot be symmetrized")
    axis = params.get("axis", "x")
    keep = params.get("keep", "positive")
    if axis not in ("x", "y", "z") or keep not in ("positive", "negative"):
        raise ValueError("axis must be x, y or z, and keep positive or negative")
    distance = float(params.get("merge_distance", 0.0001))
    if not (math.isfinite(distance) and 0 <= distance <= 1e6):
        raise ValueError("merge_distance must be zero or positive")
    index = "xyz".index(axis)
    sign = 1 if keep == "positive" else -1
    if not any(vertex.co[index] * sign > distance for vertex in mesh.vertices):
        raise ValueError(f"Nothing lies on the {keep} side of the {axis} plane, so there is nothing to mirror")
    before = (len(mesh.vertices), len(mesh.polygons))

    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        # Blender names the direction by the side it keeps: 'X' copies +X onto -X.
        direction = axis.upper() if keep == "positive" else f"-{axis.upper()}"
        bmesh.ops.symmetrize(bm, input=bm.verts[:] + bm.edges[:] + bm.faces[:], direction=direction, dist=distance)
        if before[1] and not bm.faces:
            raise ValueError("Mirroring would remove every face")
        boundary = sum(len(edge.link_faces) == 1 for edge in bm.edges)
        closed = bool(bm.faces) and all(len(edge.link_faces) == 2 for edge in bm.edges)
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()
    warnings = []
    if mesh.uv_layers:
        warnings.append("UVs on the new side overlap their source")
    if obj.vertex_groups:
        warnings.append("Vertex groups were copied without swapping left and right names")
    return {
        "name": obj.name,
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "vertices_before": before[0],
        "faces_before": before[1],
        "boundary_edges": boundary,
        "closed": closed,
        "warnings": warnings,
    }


try:
    __result__ = symmetrize_mesh(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
