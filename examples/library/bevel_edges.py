"""Bevel the sharp edges of a mesh, as a removable modifier or applied to the geometry.

Args:
    object (str): Mesh object to bevel.
    width (float): Bevel offset in object space.
    segments (int): Rounding steps, 1 to 16. Default: 2
    angle (float): Bevel edges whose faces meet more sharply than this many degrees. Default: 30
    profile (float): 0 to 1; 0.5 is round. Default: 0.5
    clamp_overlap (bool): Stop bevels from running through each other. Default: true
    mode (str): modifier adds a Bevel modifier and keeps the mesh; apply rewrites the mesh. Default: modifier

Result:
    name, mode, modifier, edges, vertices, faces, shortest_edge, closed, and warnings.

edges counts the sharp edges of the base mesh. Boundary edges are never beveled. In modifier
mode, vertices, faces and closed describe the base mesh, which is unchanged, and the modifier
goes to the end of the stack. apply mode refuses shared mesh data and shape keys; existing
modifiers stay and then act on the beveled mesh. A non-uniform object scale makes the width
uneven. With clamp_overlap Blender may silently use a smaller width.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy

MAX_EDGES = 100000


def mesh_object(name, destructive):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{name}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{name}' must be in Object Mode")
    if obj.library or (destructive and obj.data.library):
        raise ValueError(f"'{name}' is linked from another file")
    if destructive and obj.data.users - int(obj.data.use_fake_user) > 1:
        raise ValueError(f"'{name}' shares its mesh data with other objects; make it single-user first")
    if destructive and obj.data.shape_keys:
        raise ValueError(f"'{name}' has shape keys, which applying would destroy; use modifier mode")
    return obj


def bevel_edges(params):
    mode = params.get("mode", "modifier")
    if mode not in ("modifier", "apply"):
        raise ValueError("mode must be modifier or apply")
    obj = mesh_object(params["object"], destructive=mode == "apply")
    mesh = obj.data
    if len(mesh.edges) > MAX_EDGES:
        raise ValueError(f"The mesh has more than {MAX_EDGES} edges")
    width = float(params["width"])
    segments = int(params.get("segments", 2))
    angle = float(params.get("angle", 30.0))
    profile = float(params.get("profile", 0.5))
    clamp = bool(params.get("clamp_overlap", True))
    if not (math.isfinite(width) and 0 < width <= 1e6):
        raise ValueError("width must be positive")
    if not 1 <= segments <= 16:
        raise ValueError("segments must be between 1 and 16")
    if not (math.isfinite(angle) and 0 < angle < 180):
        raise ValueError("angle must be between 0 and 180 degrees")
    if not (math.isfinite(profile) and 0 <= profile <= 1):
        raise ValueError("profile must be between 0 and 1")

    warnings = []
    scale = [abs(value) for value in obj.scale]
    if max(scale) - min(scale) > 1e-4 * max(scale):
        warnings.append("The object scale is not uniform, so the width differs by direction; apply the scale first")

    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.normal_update()
        threshold = math.radians(angle) - 1e-5
        sharp = [e for e in bm.edges if len(e.link_faces) == 2 and e.calc_face_angle(0.0) >= threshold]
        if not sharp:
            raise ValueError(f"No edge is sharper than {angle} degrees")
        count = len(sharp)
        shortest = min(edge.calc_length() for edge in sharp)
        if width > shortest / 2:
            outcome = "Blender will use less" if clamp else "faces may cross"
            warnings.append(f"width is more than half the shortest sharp edge, so {outcome}")
        modifier = None
        if mode == "apply":
            bmesh.ops.bevel(
                bm,
                geom=sharp,
                offset=width,
                offset_type="OFFSET",
                segments=segments,
                profile=profile,
                affect="EDGES",
                clamp_overlap=clamp,
            )
        closed = bool(bm.faces) and all(len(edge.link_faces) == 2 for edge in bm.edges)
        if mode == "apply":
            bm.to_mesh(mesh)
            mesh.update()
        else:
            added = obj.modifiers.new("McpBevel", "BEVEL")
            added.width = width
            added.segments = segments
            added.limit_method = "ANGLE"
            added.angle_limit = math.radians(angle)
            added.profile = profile
            added.use_clamp_overlap = clamp
            modifier = added.name
    finally:
        bm.free()
    return {
        "name": obj.name,
        "mode": mode,
        "modifier": modifier,
        "edges": count,
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "shortest_edge": shortest,
        "closed": closed,
        "warnings": warnings,
    }


try:
    __result__ = bevel_edges(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
