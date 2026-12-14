"""Add eyes that can look around, lids that can blink, lashes and eyebrows to a humanoid, placed from its landmarks.

Args:
    fit_to (str): Mesh with "humanoid_landmarks" and "humanoid_radii" (humanoid-base-mesh).
    parts (list[str]): Any of eyes, lids, lashes, brows. Default: [eyes]
    iris_color (list[float]): Linear RGB of the irises, 0 to 1. Default: dark brown
    brow_color (list[float]): Linear RGB of the brows, 0 to 1. Default: near black
    prefix (str): Object name prefix. Default: <fit_to>

Result:
    objects (names), materials (names), attached_to (the head bone or null) and notes.

Eyes are two spheres (<prefix>_Eye.L and .R) at the "eye" landmarks, which body="anatomical" keeps as the
eyeball centres behind its lid openings; their material draws pupil, iris and white, so an eye looks where
it is turned. Lids (<prefix>_Lid.L and .R) are shells hidden under the upper lids. Lashes (<prefix>_Lashes)
are a dark line and short hairs along the upper lids of body="anatomical"; they frame the eye and do not move.
Brows (<prefix>_Brows) are fine flat strands laid on the brow ridge. Eyes and lids rest with no rotation and turn about their own
centre in the figure's axes: X looks down (a lid closes at 60 degrees), Z looks to the figure's left.

Parts are parented to the head bone when the figure is rigged, otherwise to the figure, and can be recolored
or removed without touching the body. Lids take the figure's first material, so assign the skin first. A
body without lid openings (body="blockout") gets eyes that sit on its surface. Shape and sculpt the figure
before adding parts: they are placed on the surface it shows now.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math
import random

import bmesh
import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

PARTS = ("eyes", "lids", "lashes", "brows")
EYE_RADIUS = 0.185  # eyeball radius in head radii, as humanoid-base-mesh carves the lids
EYE_OPENING = 1.04  # half the width of its lid opening, in eyeball radii
LID_CLOSES = 60  # degrees a lid turns about X to close
WHITE = (0.74, 0.7, 0.66)
COLORS = {"iris": (0.11, 0.045, 0.015), "brow": (0.045, 0.03, 0.02)}  # linear RGB
STRANDS = 700  # per brow
LASHES = 44  # per eye


def set_inputs(shader, **values):
    """Set Principled inputs that this Blender has (their names changed between versions)."""
    for key, value in values.items():
        socket = shader.inputs.get(key.replace("_", " "))
        if socket is not None:
            socket.default_value = value


def plain_material(name, color, roughness):
    made = bpy.data.materials.new(name)
    made.use_nodes = True
    made.diffuse_color = (*color, 1)
    set_inputs(made.node_tree.nodes["Principled BSDF"], Base_Color=(*color, 1), Roughness=roughness)
    return made


def eye_material(name, iris, radius):
    """Pupil, iris with a dark edge and white, by the distance from the axis the eye looks along."""
    made = bpy.data.materials.new(name)
    made.use_nodes = True
    made.diffuse_color = (*WHITE, 1)
    tree = made.node_tree
    shader = tree.nodes["Principled BSDF"]
    coords = tree.nodes.new("ShaderNodeTexCoord")
    flat = tree.nodes.new("ShaderNodeVectorMath")
    flat.operation = "MULTIPLY"
    flat.inputs[1].default_value = (1 / radius, 0, 1 / radius)
    tree.links.new(coords.outputs["Object"], flat.inputs[0])
    away = tree.nodes.new("ShaderNodeVectorMath")
    away.operation = "LENGTH"
    tree.links.new(flat.outputs["Vector"], away.inputs[0])
    rings = tree.nodes.new("ShaderNodeValToRGB")
    light = tuple(min(1.0, channel * 2.2 + 0.02) for channel in iris)
    dark = tuple(channel * 0.25 for channel in iris)
    stops = [
        (0.0, (0.002, 0.002, 0.002)),
        (0.14, (0.002, 0.002, 0.002)),
        (0.17, light),
        (0.36, iris),
        (0.42, dark),
        (0.455, tuple(channel * 0.8 for channel in WHITE)),
        (0.56, WHITE),
    ]
    elements = rings.color_ramp.elements
    while len(elements) < len(stops):
        elements.new(1.0)
    for element, (position, shade) in zip(elements, stops, strict=True):
        element.position, element.color = position, (*shade, 1)
    tree.links.new(away.outputs["Value"], rings.inputs["Fac"])
    # Fibres: noise that changes with the direction from the axis only.
    around = tree.nodes.new("ShaderNodeVectorMath")
    around.operation = "NORMALIZE"
    tree.links.new(flat.outputs["Vector"], around.inputs[0])
    fibres = tree.nodes.new("ShaderNodeTexNoise")
    fibres.inputs["Scale"].default_value = 9.0
    fibres.inputs["Detail"].default_value = 3.0
    tree.links.new(around.outputs["Vector"], fibres.inputs["Vector"])
    in_iris = tree.nodes.new("ShaderNodeMapRange")
    in_iris.inputs["From Min"].default_value, in_iris.inputs["From Max"].default_value = 0.45, 0.41
    tree.links.new(away.outputs["Value"], in_iris.inputs["Value"])
    amount = tree.nodes.new("ShaderNodeMath")
    amount.operation = "MULTIPLY"
    amount.inputs[1].default_value = 0.75
    tree.links.new(in_iris.outputs["Result"], amount.inputs[0])
    streaked = tree.nodes.new("ShaderNodeMixRGB")
    streaked.blend_type = "MULTIPLY"
    tree.links.new(amount.outputs["Value"], streaked.inputs["Fac"])
    tree.links.new(rings.outputs["Color"], streaked.inputs["Color1"])
    tree.links.new(fibres.outputs["Fac"], streaked.inputs["Color2"])
    tree.links.new(streaked.outputs["Color"], shader.inputs["Base Color"])
    # The wet surface: a sharp highlight over a soft one.
    set_inputs(shader, Roughness=0.35, Coat_Weight=1.0, Coat_Roughness=0.03, Clearcoat=1.0, Clearcoat_Roughness=0.03)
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


def eye_centre(tree, eye, radius, carved):
    """The eyeball's centre on the +X side: the landmark, or just under the surface of a body without lids."""
    if carved:
        return eye.copy()
    return Vector((eye.x, front(tree, eye.x, eye.z, eye.y - radius) + radius * 0.6, eye.z))


def eyeball(bm, radius):
    """A sphere about the origin whose poles lie on Y, so its rings run around the iris."""
    turn = Matrix.Rotation(math.pi / 2, 4, "X")
    bmesh.ops.create_uvsphere(bm, u_segments=40, v_segments=28, radius=radius, matrix=turn)


def lid(bm, radius):
    """The part of a slightly larger sphere that covers the opening once turned down by LID_CLOSES."""
    columns, rows = 16, 10
    grid = []
    for row in range(rows + 1):
        height = math.radians(LID_CLOSES - 24 + 62 * row / rows)
        line = []
        for column in range(columns + 1):
            side = math.radians(-88 + 176 * column / columns)
            line.append(
                bm.verts.new(
                    Vector((math.sin(side) * math.cos(height), -math.cos(side) * math.cos(height), math.sin(height)))
                    * radius
                    * 1.06
                )
            )
        grid.append(line)
    for low, high in zip(grid, grid[1:], strict=False):
        for column in range(columns):
            bm.faces.new((low[column], low[column + 1], high[column + 1], high[column]))


def brows(bm, tree, centre, radius):
    """Short flat strands on the surface along the brow ridge, combed up at the nose and out to the temple."""
    rng = random.Random(7)
    line = [(-1.25, 1.14), (-0.5, 1.4), (0.55, 1.5), (1.7, 1.1)]  # eyeball radii from the eye's centre

    def along(t):
        k = min(len(line) - 2, int(t * (len(line) - 1)))
        f = t * (len(line) - 1) - k
        return tuple(a + (b - a) * f for a, b in zip(line[k], line[k + 1], strict=True))

    def on(x, z, lift):
        return Vector((x, front(tree, x, z, centre.y - radius) - lift * radius, z))

    for sign in (1, -1):
        for _ in range(STRANDS):
            t = rng.random() ** 1.25
            across, up = along(t)
            up += rng.uniform(-1, 1) * (0.2 - 0.13 * t)
            angle = math.radians(72 - 150 * t**0.6 + rng.uniform(-14, 14))
            length = rng.uniform(0.3, 0.5) * (1.0 - 0.3 * t)
            step = Vector((math.cos(angle), 0, math.sin(angle)))
            wide = Vector((-step.z, 0, step.x))
            strip = []
            for k, (lift, width) in enumerate(((0.01, 0.012), (0.05, 0.009), (0.035, 0.003))):
                spot = Vector((across, 0, up)) + step * (length * k / 2)
                for edge in (-1, 1):
                    point = (spot + wide * (edge * width)) * radius
                    strip.append(bm.verts.new(on(sign * (centre.x + point.x), centre.z + point.z, lift)))
            for k in (0, 2):
                bm.faces.new((strip[k], strip[k + 1], strip[k + 3], strip[k + 2]))


def lashes(bm, centre, radius):
    """A dark line along each upper lid and short hairs curving up from it."""
    rng = random.Random(3)

    def rim(across):
        """A point just before the edge of the upper lid, as humanoid-base-mesh shapes it, in eyeball radii."""
        span = max(1.0 - (across / EYE_OPENING) ** 2, 0.0) ** 0.75
        up = 0.07 * across + 0.34 * span
        return Vector((across, -math.sqrt(max(1.0 - across * across - up * up, 0.45**2)) - 0.05, up))

    for sign in (1, -1):

        def place(point, sign=sign):
            return bm.verts.new(
                Vector((sign * (centre.x + point.x * radius), centre.y + point.y * radius, centre.z + point.z * radius))
            )

        steps = 24
        line = []
        for step in range(steps + 1):
            across = EYE_OPENING * (-0.97 + 1.94 * step / steps)
            thick = 0.012 + 0.05 * max(1.0 - (across / EYE_OPENING) ** 2, 0.0) ** 0.5
            edge = rim(across)
            line.append((place(edge - Vector((0, 0, 0.012))), place(edge + Vector((0, -0.01, thick)))))
        for (a, b), (c, d) in zip(line, line[1:], strict=False):
            bm.faces.new((a, c, d, b))
        for _ in range(LASHES):
            across = EYE_OPENING * (-0.8 + 1.75 * rng.random() ** 0.8)
            root = rim(across) + Vector((0, -0.01, 0.03))
            reach = rng.uniform(0.16, 0.26) * (0.75 + 0.25 * across / EYE_OPENING)
            out = Vector((0.45 * across / EYE_OPENING + rng.uniform(-0.12, 0.12), -0.75, 0.4)).normalized()
            wide = Vector((0.012, 0, 0))
            middle = root + out * (reach * 0.55)
            tip = root + out * reach + Vector((0, 0, 0.3 * reach))
            strip = [place(root - wide), place(root + wide), place(middle - wide * 0.7), place(middle + wide * 0.7)]
            strip.append(place(tip))
            bm.faces.new((strip[0], strip[1], strip[3], strip[2]))
            bm.faces.new((strip[2], strip[3], strip[4]))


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
    names = [
        f"{prefix}_{name}"
        for part, found in (
            ("eyes", ("Eye.L", "Eye.R")),
            ("lids", ("Lid.L", "Lid.R")),
            ("lashes", ("Lashes",)),
            ("brows", ("Brows",)),
        )
        if part in parts
        for name in found
    ]
    taken = [name for name in names if bpy.data.objects.get(name)]
    if taken:
        raise ValueError(f"Objects already exist: {', '.join(taken)}")
    radius = EYE_RADIUS * radii["head"]
    carved = (figure.get("humanoid_proportions") or {}).get("body") == "anatomical"
    if "lashes" in parts and not carved:
        raise ValueError("lashes follow the lid openings of body='anatomical'; this figure has none")
    tree = surface(figure)
    centre = eye_centre(tree, Vector(marks["eye.L"]), radius, carved)
    modifier = next((m for m in figure.modifiers if m.type == "ARMATURE" and m.object), None)
    rig = modifier.object if modifier and modifier.object.data.bones.get("head") else None
    bpy.context.view_layer.update()
    notes = [] if rig else [f"'{figure.name}' is not rigged: parts are parented to it"]
    used = {}

    def add(name, build, paint, at):
        bm = bmesh.new()
        try:
            build(bm)
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            mesh = bpy.data.meshes.new(name)
            bm.to_mesh(mesh)
        finally:
            bm.free()
        for polygon in mesh.polygons:
            polygon.use_smooth = True
        mesh.materials.append(paint)
        used[paint.name] = True
        obj = bpy.data.objects.new(name, mesh)
        for collection in figure.users_collection:
            collection.objects.link(obj)
        # The parent's inverse holds the placement, so the object itself rests with no transform.
        placed = figure.matrix_world @ Matrix.Translation(at)
        if rig:
            bone = rig.pose.bones["head"]
            obj.parent, obj.parent_type, obj.parent_bone = rig, "BONE", "head"
            parent = rig.matrix_world @ bone.matrix @ Matrix.Translation((0, bone.bone.length, 0))
        else:
            obj.parent = figure
            parent = figure.matrix_world
        obj.matrix_parent_inverse = parent.inverted() @ placed

    if "eyes" in parts:
        paint = eye_material(f"{prefix}_eye", colors["iris"], radius)
        for side, sign in ((".L", 1), (".R", -1)):
            add(
                f"{prefix}_Eye{side}",
                lambda bm: eyeball(bm, radius),
                paint,
                Vector((sign * centre.x, centre.y, centre.z)),
            )
    if "lids" in parts:
        paint = figure.data.materials[0] if figure.data.materials and figure.data.materials[0] else None
        if paint is None:
            paint = plain_material(f"{prefix}_lid", (0.6, 0.38, 0.28), 0.5)
            notes.append(f"'{figure.name}' has no material: the lids got their own, {paint.name}")
        for side, sign in ((".L", 1), (".R", -1)):
            add(f"{prefix}_Lid{side}", lambda bm: lid(bm, radius), paint, Vector((sign * centre.x, centre.y, centre.z)))
    if "lashes" in parts:
        paint = plain_material(f"{prefix}_lash", (0.012, 0.009, 0.007), 0.6)
        add(f"{prefix}_Lashes", lambda bm: lashes(bm, centre, radius), paint, Vector())
    if "brows" in parts:
        paint = plain_material(f"{prefix}_brow", colors["brow"], 0.75)
        add(f"{prefix}_Brows", lambda bm: brows(bm, tree, centre, radius), paint, Vector())
    bpy.context.view_layer.update()
    return {"objects": names, "materials": sorted(used), "attached_to": "head" if rig else None, "notes": notes}


try:
    __result__ = face_parts(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
