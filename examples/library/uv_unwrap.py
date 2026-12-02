"""Unwrap and pack a mesh's UVs with Blender's UV operators, then restore the selection and mode.

Args:
    object (str): Mesh object to unwrap.
    method (str): smart_project (splits by angle; no seams needed), unwrap (angle-based from seams)
        or cube (box projection). Default: smart_project
    uv_map (str): UV map to write; created when missing and made active. Default: the active one,
        or "UVMap" when there is none
    angle_limit (float): smart_project split angle in degrees, 1 to 89. Default: 66
    seams (str): For unwrap: existing (use marked seams), sharp (mark edges sharper than
        seam_angle first, adding to existing seams) or none. Default: existing
    seam_angle (float): Degrees for seams=sharp, 1 to 180. Default: 60
    cube_size (float): For cube: projected size in object units. Default: 1
    margin (float): Space between packed islands as a fraction of the tile, 0 to 0.2. Default: 0.01
    pack (bool): Pack islands into the 0-1 tile afterwards. Default: true
    rotate (bool): Let packing rotate islands. Default: true

Result:
    name, uv_map, method, created, faces, islands, seams_marked, packed, and notes.

The whole mesh is unwrapped; each face's previous UVs in that map are replaced. Edit Mode is
entered and left with operators, so the call needs a context where they run (true in background
Blender and in the bridge). Object mode, the active object, the selection and the mesh's
element selection are restored, also on failure. Seams marked by seams=sharp stay, so later
unwraps reuse them. Shared mesh data and linked objects are refused. Up to 200000 faces.
Invalid input returns {"recipe_error": reason} and changes nothing, except that a failed
operator leaves the UVs of an existing map partly rewritten.
"""

import math

import bmesh
import bpy

MAX_FACES = 200000


def number(params, key, default, low, high):
    value = params.get(key, default)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{key} must be between {low} and {high}")
    return float(value)


def count_islands(mesh, name):
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        layer = bm.loops.layers.uv[name]
        parent = list(range(len(bm.faces)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for edge in bm.edges:
            if len(edge.link_faces) != 2 or edge.seam:
                continue
            pairs = []
            for face in edge.link_faces:
                for loop in face.loops:
                    if loop.edge == edge:
                        pairs.append(
                            {
                                loop.vert.index: loop[layer].uv.copy(),
                                loop.link_loop_next.vert.index: loop.link_loop_next[layer].uv.copy(),
                            }
                        )
            if all((pairs[0][k] - pairs[1][k]).length < 1e-6 for k in pairs[0]):
                a, b = find(edge.link_faces[0].index), find(edge.link_faces[1].index)
                parent[a] = b
        return len({find(face.index) for face in bm.faces})
    finally:
        bm.free()


def mark_sharp_seams(mesh, angle):
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        marked = 0
        for edge in bm.edges:
            if len(edge.link_faces) == 2 and not edge.seam and edge.calc_face_angle(0.0) >= angle:
                edge.seam = True
                marked += 1
        bm.to_mesh(mesh)
        return marked
    finally:
        bm.free()


def unwrap(params):
    obj = bpy.data.objects.get(params["object"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{obj.name}' must be in Object Mode")
    if obj.library or obj.data.library:
        raise ValueError(f"'{obj.name}' is linked from another file")
    if obj.data.users - int(obj.data.use_fake_user) > 1:
        raise ValueError(f"'{obj.name}' shares its mesh data with other objects; make it single-user first")
    mesh = obj.data
    if not mesh.polygons:
        raise ValueError(f"'{obj.name}' has no faces")
    if len(mesh.polygons) > MAX_FACES:
        raise ValueError(f"The mesh has more than {MAX_FACES} faces")
    view_layer = bpy.context.view_layer
    view_layer.update()
    if view_layer.objects.get(obj.name) != obj:
        raise ValueError(f"'{obj.name}' is not in the current view layer")
    method = params.get("method", "smart_project")
    if method not in ("smart_project", "unwrap", "cube"):
        raise ValueError("method must be smart_project, unwrap or cube")
    seams = params.get("seams", "existing")
    if seams not in ("existing", "sharp", "none"):
        raise ValueError("seams must be existing, sharp or none")
    angle_limit = number(params, "angle_limit", 66, 1, 89)
    seam_angle = number(params, "seam_angle", 60, 1, 180)
    cube_size = number(params, "cube_size", 1.0, 1e-4, 1e4)
    margin = number(params, "margin", 0.01, 0, 0.2)
    name = params.get("uv_map") or (mesh.uv_layers.active.name if mesh.uv_layers.active else "UVMap")
    if len(name) > 63:
        raise ValueError("uv_map must be at most 63 characters")
    created = mesh.uv_layers.get(name) is None
    if created and len(mesh.uv_layers) >= 8:
        raise ValueError("The mesh already has 8 UV maps, Blender's limit")

    notes = []
    marked = 0
    previous_active = view_layer.objects.active
    previous_selection = [o for o in view_layer.objects if o.select_get()]
    selection = {kind: [item.select for item in getattr(mesh, kind)] for kind in ("vertices", "edges", "polygons")}
    previous_uv = mesh.uv_layers.active.name if mesh.uv_layers.active else None
    layer = mesh.uv_layers.get(name) or mesh.uv_layers.new(name=name)
    if layer is None:
        raise ValueError("Blender could not add a UV map")
    mesh.uv_layers.active = layer
    entered = False
    packed = False
    try:
        if method == "unwrap" and seams == "sharp":
            marked = mark_sharp_seams(mesh, math.radians(seam_angle))
        for other in previous_selection:
            other.select_set(False)
        obj.select_set(True)
        view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        entered = True
        bpy.ops.mesh.select_mode(type="FACE")
        bpy.ops.mesh.select_all(action="SELECT")
        if method == "smart_project":
            bpy.ops.uv.smart_project(angle_limit=math.radians(angle_limit), island_margin=margin)
        elif method == "unwrap":
            if seams == "none":
                notes.append("Without seams, a closed mesh unwraps as one distorted island")
            bpy.ops.uv.unwrap(method="ANGLE_BASED", margin=margin)
        else:
            bpy.ops.uv.cube_project(cube_size=cube_size)
        if params.get("pack", True):
            packed = True
            bpy.ops.uv.select_all(action="SELECT")
            bpy.ops.uv.pack_islands(rotate=bool(params.get("rotate", True)), margin=margin)
    except RuntimeError as error:
        failed = f"Blender could not unwrap here: {str(error).strip()[:200]}"
    else:
        failed = None
    finally:
        if entered:
            bpy.ops.object.mode_set(mode="OBJECT")
        for kind, flags in selection.items():
            items = getattr(mesh, kind)
            if len(items) == len(flags):
                items.foreach_set("select", flags)
        obj.select_set(False)
        for other in previous_selection:
            if other.name in view_layer.objects:
                other.select_set(True)
        view_layer.objects.active = previous_active
    if failed:
        if created:
            mesh.uv_layers.remove(mesh.uv_layers[name])
        if previous_uv:
            mesh.uv_layers.active = mesh.uv_layers[previous_uv]
        raise ValueError(failed)
    mesh.update()
    return {
        "name": obj.name,
        "uv_map": name,
        "method": method,
        "created": created,
        "faces": len(mesh.polygons),
        "islands": count_islands(mesh, name),
        "seams_marked": marked,
        "packed": packed,
        "notes": notes,
    }


try:
    __result__ = unwrap(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
