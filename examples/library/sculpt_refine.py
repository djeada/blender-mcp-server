"""Add vertices where detail is needed, within a face budget, optionally on a working copy.

Args:
    object (str): Mesh object in Object Mode.
    copy_to (str): Name of a new working copy to make and refine instead. The copy has the
        modifiers and the shape-key mix applied, so it is what you see; the original is untouched.
    edge_length (float): Split edges longer than this, in object space, until none in the region
        is. Without it only the copy is made.
    center (list[float]), radius (float): Refine only edges with an end this close to center.
        Default: the whole mesh
    max_faces (int): Refuse when the result would have more faces, up to 500000. Default: 100000

Result:
    name, source, copied, vertices_before, faces_before, vertices, faces, passes, longest_edge,
    non_quads, kept (data carried onto the new topology), lost and warnings.

Subdivision interpolates UVs, vertex weights, color attributes, materials and shape keys onto the
new vertices without moving the surface. Where a refined region meets a coarse one it leaves
triangles and larger faces (non_quads). A working copy keeps UVs, weights and materials but not
shape keys or modifiers. Vertex indices change, so do this before relying on them.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy
from mathutils import Vector

MAX_FACES = 500000
MAX_PASSES = 7


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low:g} to {high:g}")
    return float(value)


def layers_of(mesh, obj):
    present = {
        "uv_layers": bool(mesh.uv_layers),
        "vertex_groups": bool(obj.vertex_groups),
        "color_attributes": bool(mesh.color_attributes),
        "materials": bool(mesh.materials),
        "shape_keys": bool(mesh.shape_keys),
    }
    return [name for name, found in present.items() if found]


def targets(bm, length, center, radius):
    def inside(edge):
        return center is None or any((v.co - center).length <= radius for v in edge.verts)

    return [e for e in bm.edges if e.calc_length() > length and inside(e)]


def refine(mesh, length, center, radius, budget):
    """Return a refined bmesh without touching the mesh."""
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        passes = 0
        edges = targets(bm, length, center, radius)
        while edges and passes < MAX_PASSES:
            # Each split face becomes at most about four.
            touched = len({face for edge in edges for face in edge.link_faces})
            if len(bm.faces) + 3 * touched > budget:
                raise ValueError(
                    f"Refining to {length:g} would pass max_faces {budget} (now {len(bm.faces)}); use a longer "
                    "edge_length or a smaller region"
                )
            bmesh.ops.subdivide_edges(bm, edges=edges, cuts=1, use_grid_fill=True)
            passes += 1
            edges = targets(bm, length, center, radius)
        if edges:
            raise ValueError(f"Edges are still longer than {length:g} after {MAX_PASSES} passes; use a longer value")
    except Exception:
        bm.free()
        raise
    return bm, passes


def sculpt_refine(params):
    obj = bpy.data.objects.get(params["object"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{obj.name}' must be in Object Mode")
    copy_to = params.get("copy_to")
    budget = int(number(params.get("max_faces", 100000), "max_faces", 1, MAX_FACES))
    length = params.get("edge_length")
    if length is not None:
        length = number(length, "edge_length", 1e-5, 1e6)
    elif not copy_to:
        raise ValueError("Give edge_length to refine, copy_to to make a working copy, or both")
    center = radius = None
    if params.get("center") is not None or params.get("radius") is not None:
        raw = params.get("center")
        if not isinstance(raw, list) or len(raw) != 3 or params.get("radius") is None:
            raise ValueError("A region needs both center, three numbers, and radius")
        center = Vector([number(v, "center", -1e6, 1e6) for v in raw])
        radius = number(params["radius"], "radius", 1e-6, 1e6)
    warnings = []
    if copy_to:
        if bpy.data.objects.get(copy_to):
            raise ValueError(f"An object named '{copy_to}' already exists")
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        # Blender returns the original for objects it skips, which would silently drop their modifiers.
        if obj.evaluated_get(depsgraph) == obj:
            raise ValueError(f"Blender does not evaluate '{obj.name}'; enable it and its collections in viewports")
        mesh = bpy.data.meshes.new_from_object(
            obj.evaluated_get(depsgraph), preserve_all_data_layers=True, depsgraph=depsgraph
        )
    else:
        if obj.library or obj.data.library:
            raise ValueError(f"'{obj.name}' is linked from another file")
        if obj.data.users - int(obj.data.use_fake_user) > 1:
            raise ValueError(f"'{obj.name}' shares its mesh data with other objects; make it single-user first")
        mesh = obj.data

    had = layers_of(obj.data, obj)
    before = (len(mesh.vertices), len(mesh.polygons))
    bm = None
    passes = 0
    try:
        if not mesh.polygons:
            raise ValueError("There are no faces to refine")
        if len(mesh.polygons) > budget:
            raise ValueError(f"The mesh already has {len(mesh.polygons)} faces, more than max_faces {budget}")
        if length is not None:
            bm, passes = refine(mesh, length, center, radius, budget)
            if not passes and not copy_to:
                raise ValueError(f"No edge in the region is longer than {length:g}")
            if len(bm.faces) > budget:
                raise ValueError(f"The result has {len(bm.faces)} faces, more than max_faces {budget}")
            bm.to_mesh(mesh)
            mesh.update()
    except Exception:
        if copy_to:
            bpy.data.meshes.remove(mesh)
        raise
    finally:
        if bm is not None:
            bm.free()

    if copy_to:
        target = obj.copy()
        target.data = mesh
        target.name = copy_to
        mesh.name = copy_to
        target.modifiers.clear()
        world = obj.matrix_world.copy()
        target.parent = None
        target.matrix_world = world
        for collection in obj.users_collection or [bpy.context.scene.collection]:
            collection.objects.link(target)
        warnings.append(f"The copy overlaps '{obj.name}'; hide or move the original when you look at it")
    else:
        target = obj
        if target.modifiers:
            warnings.append("Modifiers now act on the refined base mesh and may look different")

    longest = max(
        (
            (mesh.vertices[a].co - mesh.vertices[b].co).length
            for a, b in (e.vertices for e in mesh.edges)
            if center is None or min((mesh.vertices[i].co - center).length for i in (a, b)) <= radius
        ),
        default=0.0,
    )
    non_quads = sum(1 for p in mesh.polygons if len(p.vertices) != 4)
    kept = [name for name in layers_of(mesh, target) if name in had]
    return {
        "name": target.name,
        "source": obj.name,
        "copied": bool(copy_to),
        "vertices_before": before[0],
        "faces_before": before[1],
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "passes": passes,
        "longest_edge": round(longest, 6),
        "non_quads": non_quads,
        "kept": kept,
        "lost": [name for name in had if name not in kept],
        "warnings": warnings,
    }


try:
    __result__ = sculpt_refine(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
