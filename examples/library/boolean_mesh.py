"""Cut, join or intersect two meshes, with checks on the inputs and the result.

Args:
    target (str): Mesh object that receives the operation.
    cutter (str): Mesh object used as the tool. It keeps its geometry.
    operation (str): difference, union or intersect. Default: difference
    solver (str): exact, or fast for quicker but less robust results. Default: exact
    mode (str): modifier adds a Boolean modifier that follows the cutter; apply rewrites the
        target mesh. Default: modifier
    require_closed (bool): Require both inputs, and the result, to be closed. Default: true
    hide_cutter (bool): Hide the cutter from the viewport and renders. Default: true

Result:
    name, mode, modifier, vertices, faces, closed, volume_before, volume_after, and warnings.

Geometry counts, closed and volumes describe the evaluated result in the target's object
space. apply mode refuses shared mesh data, shape keys and targets that already have
modifiers, because applying would bake those in too. The cutter's own modifiers are used.
Booleans can leave long or thin faces; inspect the result with blender_mesh_inspect.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import bmesh
import bpy

MAX_FACES = 100000


def mesh_object(name, label):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"The {label} '{name}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"The {label} '{name}' must be in Object Mode")
    bpy.context.view_layer.update()  # objects created a moment ago are not listed until then
    if bpy.context.view_layer.objects.get(obj.name) != obj:
        raise ValueError(f"The {label} '{name}' is not in the current view layer")
    if len(obj.data.polygons) > MAX_FACES:
        raise ValueError(f"The {label} has more than {MAX_FACES} faces")
    return obj


def require_evaluated(obj):
    # Blender returns the original for objects it skips, such as ones disabled in viewports.
    # Applying that would "succeed" without changing anything.
    if obj.evaluated_get(bpy.context.evaluated_depsgraph_get()) == obj:
        raise ValueError(f"Blender does not evaluate '{obj.name}'; enable it and its collections in viewports")


def measure(mesh):
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        closed = bool(bm.faces) and all(len(edge.link_faces) == 2 for edge in bm.edges)
        return closed, abs(bm.calc_volume(signed=True))
    finally:
        bm.free()


def evaluated_copy(obj):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    return bpy.data.meshes.new_from_object(
        obj.evaluated_get(depsgraph), preserve_all_data_layers=True, depsgraph=depsgraph
    )


def boolean_mesh(params):
    target = mesh_object(params["target"], "target")
    cutter = mesh_object(params["cutter"], "cutter")
    if target == cutter:
        raise ValueError("target and cutter must be different objects")
    operation = params.get("operation", "difference")
    solver = params.get("solver", "exact")
    mode = params.get("mode", "modifier")
    if operation not in ("difference", "union", "intersect"):
        raise ValueError("operation must be difference, union or intersect")
    if solver not in ("exact", "fast") or mode not in ("modifier", "apply"):
        raise ValueError("solver must be exact or fast, and mode modifier or apply")
    if target.library:
        raise ValueError("The target is linked from another file")
    if mode == "apply":
        if target.data.library or target.data.users - int(target.data.use_fake_user) > 1:
            raise ValueError("apply mode needs a target with its own local mesh data")
        if target.data.shape_keys:
            raise ValueError("apply mode would destroy the target's shape keys; use modifier mode")
        if target.modifiers:
            raise ValueError("apply mode would also bake the target's modifiers; apply or remove them first")
    require_closed = bool(params.get("require_closed", True))
    require_evaluated(target)

    before = evaluated_copy(target)
    tool = evaluated_copy(cutter)
    try:
        closed_before, volume_before = measure(before)
        if require_closed:
            for label, closed in (("target", closed_before), ("cutter", measure(tool)[0])):
                if not closed:
                    raise ValueError(f"The {label} is not closed. Close it, or set require_closed to false")
    finally:
        bpy.data.meshes.remove(before)
        bpy.data.meshes.remove(tool)

    modifier = target.modifiers.new("McpBoolean", "BOOLEAN")
    result = None
    keep_modifier = False
    try:
        modifier.operation = operation.upper()
        modifier.object = cutter
        solvers = modifier.bl_rna.properties["solver"].enum_items.keys()
        # Blender 5 renamed the fast solver to FLOAT.
        modifier.solver = "EXACT" if solver == "exact" else ("FLOAT" if "FLOAT" in solvers else "FAST")
        result = evaluated_copy(target)
        if not result.polygons:
            raise ValueError(f"The {operation} result is empty; check how the two meshes overlap")
        closed, volume = measure(result)
        if require_closed and not closed:
            raise ValueError(
                "The result is not closed, often because faces of the two meshes coincide. Offset the cutter slightly"
            )
        counts = (len(result.vertices), len(result.polygons))
        if mode == "apply":
            target.modifiers.remove(modifier)
            modifier = None
            old = target.data
            target.data = result
            result = None
            if old.users == 0:
                name = old.name
                bpy.data.meshes.remove(old)
                target.data.name = name
        else:
            keep_modifier = True
    finally:
        if result is not None:
            bpy.data.meshes.remove(result)
        if modifier is not None and not keep_modifier:
            target.modifiers.remove(modifier)

    warnings = []
    if abs(volume - volume_before) <= max(volume_before, 1e-12) * 1e-6:
        warnings.append("The volume did not change; check that the meshes overlap")
    if params.get("hide_cutter", True):
        cutter.hide_render = True
        cutter.hide_set(True)
    return {
        "name": target.name,
        "mode": mode,
        "modifier": modifier.name if modifier is not None else None,
        "vertices": counts[0],
        "faces": counts[1],
        "closed": closed,
        "volume_before": volume_before,
        "volume_after": volume,
        "warnings": warnings,
    }


try:
    __result__ = boolean_mesh(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
