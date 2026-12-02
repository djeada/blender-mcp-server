"""Make lower-detail copies of a mesh (LODs) by collapse decimation, and measure what each loses.

Args:
    object (str): Source mesh; it becomes LOD0 and is not changed.
    ratios (list[float]): Triangle fraction per LOD, decreasing, each 0.01 to 0.99, at most 5.
        Default: [0.5, 0.25, 0.1]
    triangles (list[int]): Target triangle counts instead of ratios, decreasing.
    symmetry (str): none, x, y or z keeps decimation symmetric. Default: none
    suffix (str): Name pattern; {n} is the LOD number. Default: _LOD{n}
    collection (str): Put the LODs in this collection (created if missing). Default: the source's

Result:
    source, source_triangles, lods (each name, triangles, ratio, max_deviation, mean_deviation),
    and notes.

Each LOD is a new object with its own mesh from the evaluated source (its modifiers applied),
sharing the source's materials and placed on top of it with the same transform. Decimation keeps UVs and weights where it can, but seams, thin parts and silhouettes
suffer first; deviation is the distance from LOD vertices to the source surface in world units,
a rough quality signal, not a visual check. Names follow the engine convention <name>_LOD1,
<name>_LOD2... (Unity LOD groups and Unreal import read them). Up to 1000000 source triangles.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import bpy
from mathutils.bvhtree import BVHTree

MAX_TRIANGLES = 1000000


def triangle_count(mesh):
    return sum(len(polygon.vertices) - 2 for polygon in mesh.polygons)


def lods(params):
    source = bpy.data.objects.get(params["object"])
    if source is None or source.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if source.mode != "OBJECT":
        raise ValueError(f"'{source.name}' must be in Object Mode")
    view_layer = bpy.context.view_layer
    view_layer.update()
    if view_layer.objects.get(source.name) != source:
        raise ValueError(f"'{source.name}' is not in the current view layer")
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = source.evaluated_get(depsgraph)
    base = bpy.data.meshes.new_from_object(evaluated, depsgraph=depsgraph)
    try:
        total = triangle_count(base)
        if total < 8:
            raise ValueError(f"'{source.name}' has too few triangles to reduce")
        if total > MAX_TRIANGLES:
            raise ValueError(f"'{source.name}' has more than {MAX_TRIANGLES} triangles")
        if params.get("triangles") is not None:
            counts = params["triangles"]
            if (
                not isinstance(counts, list)
                or not 1 <= len(counts) <= 5
                or any(isinstance(c, bool) or not isinstance(c, int) or not 4 <= c < total for c in counts)
            ):
                raise ValueError(f"triangles must list 1 to 5 counts from 4 to {total - 1}")
            ratios = [count / total for count in counts]
        else:
            ratios = params.get("ratios") or [0.5, 0.25, 0.1]
            if not isinstance(ratios, list) or not 1 <= len(ratios) <= 5:
                raise ValueError("ratios must list 1 to 5 values")
            if any(isinstance(r, bool) or not isinstance(r, (int, float)) or not 0.01 <= r <= 0.99 for r in ratios):
                raise ValueError("Each ratio must be from 0.01 to 0.99")
        if any(b >= a for a, b in zip(ratios, ratios[1:], strict=False)):
            raise ValueError("LOD sizes must decrease")
        symmetry = params.get("symmetry", "none")
        if symmetry not in ("none", "x", "y", "z"):
            raise ValueError("symmetry must be none, x, y or z")
        suffix = params.get("suffix", "_LOD{n}")
        if not isinstance(suffix, str) or "{n}" not in suffix or len(suffix) > 20:
            raise ValueError("suffix must contain {n} and be at most 20 characters")
        names = [f"{source.name}{suffix.replace('{n}', str(n))}" for n in range(1, len(ratios) + 1)]
        taken = [name for name in names if bpy.data.objects.get(name)]
        if taken:
            raise ValueError(f"Objects already exist: {', '.join(taken)}")
        collection = None
        if params.get("collection"):
            if not isinstance(params["collection"], str) or len(params["collection"]) > 63:
                raise ValueError("collection must be a name of up to 63 characters")
            collection = bpy.data.collections.get(params["collection"])

        world = source.matrix_world
        tree = BVHTree.FromPolygons([world @ v.co for v in base.vertices], [tuple(p.vertices) for p in base.polygons])
        if collection is None and params.get("collection"):
            collection = bpy.data.collections.new(params["collection"])
            bpy.context.scene.collection.children.link(collection)
        targets = [collection] if collection else list(source.users_collection)
        results = []
        for name, ratio in zip(names, ratios, strict=True):
            holder = bpy.data.objects.new(f"mcp-lod-{name}", base)
            bpy.context.scene.collection.objects.link(holder)
            try:
                modifier = holder.modifiers.new("Decimate", "DECIMATE")
                modifier.decimate_type = "COLLAPSE"
                modifier.ratio = ratio
                modifier.use_collapse_triangulate = True
                if symmetry != "none":
                    modifier.use_symmetry = True
                    modifier.symmetry_axis = symmetry.upper()
                view_layer.update()
                graph = bpy.context.evaluated_depsgraph_get()
                reduced = bpy.data.meshes.new_from_object(holder.evaluated_get(graph), depsgraph=graph)
            finally:
                bpy.data.objects.remove(holder)
            reduced.name = name
            lod = bpy.data.objects.new(name, reduced)
            lod.matrix_world = world.copy()
            for target in targets:
                target.objects.link(lod)
            distances = [tree.find_nearest(world @ v.co)[3] for v in reduced.vertices]
            results.append(
                {
                    "name": lod.name,
                    "triangles": triangle_count(reduced),
                    "ratio": round(triangle_count(reduced) / total, 4),
                    "max_deviation": round(max(distances), 6) if distances else None,
                    "mean_deviation": round(sum(distances) / len(distances), 6) if distances else None,
                }
            )
    finally:
        bpy.data.meshes.remove(base)
    size = max(source.dimensions) or 1.0
    notes = ["Deviation measures distance, not looks: view each LOD at its switch distance"]
    if any(item["max_deviation"] and item["max_deviation"] > 0.05 * size for item in results):
        notes.append("Some LODs move vertices more than 5% of the object's size; use them only far away")
    return {"source": source.name, "source_triangles": total, "lods": results, "notes": notes}


try:
    __result__ = lods(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
