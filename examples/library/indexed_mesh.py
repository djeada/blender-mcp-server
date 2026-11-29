"""Create a mesh from explicit vertices and faces, after checking its topology.

Args:
    name (str): Object name. Default: IndexedMesh
    location (list[float]): Object position. Default: [0, 0, 0]
    vertices (list[[x, y, z]]): 3 to 20000 positions in object space, Z up, in Blender units.
    faces (list[list[int]]): 1 to 20000 faces of 3 to 64 vertex indices, counter-clockwise seen from outside.
    smooth (bool): Smooth shading. Default: false
    recalculate_normals (bool): Let Blender make winding consistent instead of rejecting it. Default: false

Result:
    name, vertices, faces, dimensions, boundary_edges, closed, and outward (null for open surfaces).

Every vertex must be used, an edge may join at most two faces, and faces must have area.
Faces are not tested for intersecting each other. No UVs are created.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy

MAX_VERTICES = 20000
MAX_FACES = 20000
MAX_CORNERS = 64


def point(value, label):
    if len(value) != 3 or not all(math.isfinite(item) and abs(item) <= 1e6 for item in value):
        raise ValueError(f"{label} must be three finite numbers no larger than 1e6")
    return tuple(float(item) for item in value)


def area(corners):
    """Newell's method: the area of a planar polygon, and a usable one for a slightly bent face."""
    total = [0.0, 0.0, 0.0]
    origin = corners[0]
    for a, b in zip(corners, corners[1:] + corners[:1], strict=True):
        ax, ay, az = (a[i] - origin[i] for i in range(3))
        bx, by, bz = (b[i] - origin[i] for i in range(3))
        total[0] += ay * bz - az * by
        total[1] += az * bx - ax * bz
        total[2] += ax * by - ay * bx
    return math.hypot(*total) / 2


def check_faces(vertices, faces, require_winding):
    extent = max(max(co[i] for co in vertices) - min(co[i] for co in vertices) for i in range(3))
    smallest = (extent * 1e-6) ** 2
    seen, directed, uses, used = set(), set(), {}, set()
    for number, face in enumerate(faces):
        if not 3 <= len(face) <= MAX_CORNERS:
            raise ValueError(f"Face {number} needs 3 to {MAX_CORNERS} indices")
        if any(not isinstance(i, int) or not 0 <= i < len(vertices) for i in face):
            raise ValueError(f"Face {number} has an index outside 0 to {len(vertices) - 1}")
        if len(set(face)) != len(face):
            raise ValueError(f"Face {number} repeats a vertex")
        if frozenset(face) in seen:
            raise ValueError(f"Face {number} repeats an earlier face")
        seen.add(frozenset(face))
        used.update(face)
        if area([vertices[i] for i in face]) <= smallest:
            raise ValueError(f"Face {number} has no area; its vertices coincide or lie on a line")
        for a, b in zip(face, face[1:] + face[:1], strict=True):
            edge = (min(a, b), max(a, b))
            uses[edge] = uses.get(edge, 0) + 1
            if uses[edge] > 2:
                raise ValueError(f"Edge {edge} belongs to more than two faces")
            if require_winding and (a, b) in directed:
                raise ValueError(
                    f"Face {number} runs along edge {edge} in the same direction as its neighbor. "
                    "Reverse one face or set recalculate_normals"
                )
            directed.add((a, b))
    if len(used) != len(vertices):
        loose = sorted(set(range(len(vertices))) - used)[:8]
        raise ValueError(f"Vertices {loose} are not used by any face")


def indexed_mesh(params):
    if not 3 <= len(params["vertices"]) <= MAX_VERTICES:
        raise ValueError(f"vertices needs 3 to {MAX_VERTICES} positions")
    if not 1 <= len(params["faces"]) <= MAX_FACES:
        raise ValueError(f"faces needs 1 to {MAX_FACES} faces")
    vertices = [point(value, f"Vertex {i}") for i, value in enumerate(params["vertices"])]
    faces = [list(face) for face in params["faces"]]
    recalculate = bool(params.get("recalculate_normals", False))
    check_faces(vertices, faces, require_winding=not recalculate)
    location = point(params.get("location", [0, 0, 0]), "location")
    name = params.get("name") or "IndexedMesh"

    bm = bmesh.new()
    try:
        corners = [bm.verts.new(co) for co in vertices]
        for face in faces:
            bm.faces.new([corners[i] for i in face])
        if recalculate:
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        # A twisted band cannot be made consistent, so check after recalculating too.
        if any(len(edge.link_loops) == 2 and edge.link_loops[0].vert == edge.link_loops[1].vert for edge in bm.edges):
            raise ValueError("The surface cannot be wound consistently")
        boundary = sum(len(edge.link_faces) == 1 for edge in bm.edges)
        outward = None if boundary else bm.calc_volume(signed=True) > 0
        for face in bm.faces:
            face.smooth = bool(params.get("smooth", False))
        mesh = bpy.data.meshes.new(f"{name}Mesh")
        bm.to_mesh(mesh)
    finally:
        bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = location
    return {
        "name": obj.name,
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "dimensions": [max(co[i] for co in vertices) - min(co[i] for co in vertices) for i in range(3)],
        "boundary_edges": boundary,
        "closed": boundary == 0,
        "outward": outward,
    }


try:
    __result__ = indexed_mesh(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
