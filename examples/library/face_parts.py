"""Add separate eyes and eyebrows to a humanoid, placed from its landmarks.

Args:
    fit_to (str): Mesh with "humanoid_landmarks" and "humanoid_radii" (humanoid-base-mesh).
    parts (list[str]): Any of eyes, brows. Default: [eyes]
    iris_color (list[float]): Linear RGB of the irises, 0 to 1. Default: dark brown
    brow_color (list[float]): Linear RGB of the brows, 0 to 1. Default: near black
    prefix (str): Object name prefix. Default: <fit_to>

Result:
    objects (names), materials (names), attached_to (the head bone or null) and notes.

Each part is its own mesh (<prefix>_Eyes, _Irises, _Brows) with a plain material,
so it can be recolored or removed without touching the body. Parts are parented to the head bone
when the figure is rigged, otherwise to the figure. They are placed on the surface the figure shows
now, so shape and sculpt it first. Made for body="anatomical", which has eye sockets.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

PARTS = ("eyes", "brows")
COLORS = {  # linear RGB
    "eye": (0.8, 0.76, 0.68),
    "iris": (0.035, 0.012, 0.004),
    "brow": (0.022, 0.016, 0.01),
}


def material(name, color):
    """A new plain material; an existing one is never recoloured, so figures keep their own."""
    made = bpy.data.materials.new(name)
    made.use_nodes = True
    made.diffuse_color = (*color, 1)
    shader = made.node_tree.nodes.get("Principled BSDF")
    if shader:
        shader.inputs["Base Color"].default_value = (*color, 1)
        shader.inputs["Roughness"].default_value = 0.8 if "brow" in name else 0.35
    return made


def surface(obj):
    mesh = obj.data
    points = [v.co.copy() for v in mesh.vertices]
    keys = mesh.shape_keys
    if keys:
        points = [item.co.copy() for item in keys.reference_key.data]
        for key in keys.key_blocks:
            if key != keys.reference_key and key.value and not key.mute:
                for i, item in enumerate(key.data):
                    points[i] += (item.co - key.relative_key.data[i].co) * key.value
    return BVHTree.FromPolygons(points, [tuple(p.vertices) for p in mesh.polygons])


def front(tree, x, z, fallback):
    hit = tree.ray_cast(Vector((x, -10.0, z)), Vector((0, 1, 0)))
    return hit[0].y if hit[0] is not None else fallback


def tube(bm, points, radii, sides=10):
    loops = []
    for i, (point, radius) in enumerate(zip(points, radii, strict=True)):
        along = (points[min(i + 1, len(points) - 1)] - points[max(i - 1, 0)]).normalized()
        helper = Vector((0, 1, 0)) if abs(along.y) < 0.9 else Vector((1, 0, 0))
        x = helper.cross(along).normalized()
        y = along.cross(x)
        loops.append(
            [
                bm.verts.new(point + (x * math.cos(math.tau * k / sides) + y * math.sin(math.tau * k / sides)) * radius)
                for k in range(sides)
            ]
        )
    for a, b in zip(loops, loops[1:], strict=False):
        for k in range(sides):
            bm.faces.new((a[k], a[(k + 1) % sides], b[(k + 1) % sides], b[k]))
    bm.faces.new(loops[0][::-1])
    bm.faces.new(loops[-1])


def ball(bm, center, radii):
    matrix = Matrix.Translation(center) @ Matrix.Diagonal((*radii, 1))
    bmesh.ops.create_icosphere(bm, subdivisions=3, radius=1.0, matrix=matrix)


def shapes(part, tree, head, h, eye):
    """Return [(object suffix, colour key, builder)] for one part. h is the head radius."""

    def on(x, z, lift):
        return Vector((x, front(tree, x, z, head.y - h) - lift, z))

    if part == "eyes":
        centers = []
        for sign in (1, -1):
            surface_y = front(tree, sign * eye.x, eye.z, eye.y)
            centers.append(Vector((sign * eye.x, surface_y + 0.04 * h, eye.z)))

        def whites(bm):
            for center in centers:
                ball(bm, center, (0.19 * h, 0.1 * h, 0.11 * h))

        def irises(bm):
            for center in centers:
                ball(
                    bm,
                    center + Vector((-0.015 * h * math.copysign(1, center.x), -0.085 * h, 0)),
                    (0.072 * h, 0.035 * h, 0.072 * h),
                )

        return [("Eyes", "eye", whites), ("Irises", "iris", irises)]

    def brows(bm):
        for sign in (1, -1):
            spots = ((0.1, 0.17), (0.26, 0.24), (0.45, 0.31), (0.66, 0.31))
            points = [on(sign * x * h, head.z + z * h, 0.01 * h) for x, z in spots]
            tube(bm, points, [0.055 * h, 0.075 * h, 0.065 * h, 0.018 * h])

    return [("Brows", "brow", brows)]


def color(value, label):
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 for v in value)
    ):
        raise ValueError(f"{label} must be three numbers from 0 to 1")
    return tuple(float(v) for v in value)


def face_parts(params):
    figure = bpy.data.objects.get(params.get("fit_to") or "")
    if figure is None or figure.type != "MESH":
        raise ValueError(f"'{params.get('fit_to')}' is not a mesh object")
    marks, radii = figure.get("humanoid_landmarks"), figure.get("humanoid_radii")
    if marks is None or radii is None or "head" not in radii.to_dict():
        raise ValueError(f"'{figure.name}' has no humanoid landmarks; build it with humanoid-base-mesh")
    parts = params.get("parts") or ["eyes"]
    if any(part not in PARTS for part in parts) or len(set(parts)) != len(parts):
        raise ValueError(f"parts must be distinct names from {', '.join(PARTS)}")
    colors = dict(COLORS)
    for key, value in (("iris", params.get("iris_color")), ("brow", params.get("brow_color"))):
        if value is not None:
            colors[key] = color(value, f"{key}_color")
    prefix = params.get("prefix") or figure.name
    if len(prefix) > 55:
        raise ValueError("prefix must be at most 55 characters")
    head, h = Vector(marks["head"]), radii["head"]
    eye = Vector(marks["eye.L"])
    tree = surface(figure)
    planned = [item for part in parts for item in shapes(part, tree, head, h, eye)]
    taken = [f"{prefix}_{suffix}" for suffix, _m, _b in planned if bpy.data.objects.get(f"{prefix}_{suffix}")]
    if taken:
        raise ValueError(f"Objects already exist: {', '.join(taken)}")
    modifier = next((m for m in figure.modifiers if m.type == "ARMATURE" and m.object), None)
    rig = modifier.object if modifier and modifier.object.data.bones.get("head") else None
    bpy.context.view_layer.update()
    made, used = [], []
    for suffix, key, build in planned:
        bm = bmesh.new()
        try:
            build(bm)
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            mesh = bpy.data.meshes.new(f"{prefix}_{suffix}")
            bm.to_mesh(mesh)
        finally:
            bm.free()
        for polygon in mesh.polygons:
            polygon.use_smooth = True
        paint = material(f"{prefix}_{key}", colors[key])
        mesh.materials.append(paint)
        obj = bpy.data.objects.new(f"{prefix}_{suffix}", mesh)
        for collection in figure.users_collection:
            collection.objects.link(obj)
        obj.matrix_world = figure.matrix_world.copy()
        bpy.context.view_layer.update()
        saved = obj.matrix_world.copy()
        if rig:
            obj.parent, obj.parent_type, obj.parent_bone = rig, "BONE", "head"
        else:
            obj.parent = figure
        bpy.context.view_layer.update()
        obj.matrix_world = saved
        made.append(obj.name)
        used.append(paint.name)
    return {
        "objects": made,
        "materials": sorted(set(used)),
        "attached_to": "head" if rig else None,
        "notes": [] if rig else [f"'{figure.name}' is not rigged: parts are parented to it"],
    }


try:
    __result__ = face_parts(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
