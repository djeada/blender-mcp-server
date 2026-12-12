"""Grow strand hair on a humanoid's scalp: hair curves that render as hair, strand by strand.

Args:
    fit_to (str): Figure from humanoid-base-mesh, in its rest pose.
    style (str): crop (short sides, textured top), buzz (a few millimetres all over) or swept (longer,
        combed back from the forehead). Default: crop
    length (float): Multiplies the style's lengths, 0.3 to 3. Default: 1
    color (list[float]): Hair colour, three numbers from 0 to 1. Default: dark brown
    strands (int): 2000 to 150000. Default: 40000
    seed (int): Which strands and tufts. Default: 0
    name (str): Object name. Default: <figure>_Hair

Result:
    object, style, strands, points, material, attached_to and notes.

Roots are spread evenly over the scalp inside a hairline that dips at the middle of the forehead, recedes at
the temples, runs down in front of the ear as a sideburn, over the ear and down to the nape. Strands leave
the scalp at an angle, turn into the direction the hair lies in and gather in tufts; they thin out and
shorten toward the hairline, so it has no edge. The object is a Curves object with one material: Cycles
shades it as hair, other engines as a matte surface. On a rigged figure it is parented to the head bone, so
it follows every pose; otherwise to the figure. The figure is not changed. Blender before 4 cannot fill a
Curves object from a script: there the hair is a curve object of thin tubes, which renders the same way.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
import numpy as np
from mathutils import Matrix
from mathutils.kdtree import KDTree

STYLES = {  # length on top and at the sides, meters; how steeply strands leave the scalp; tuft size, meters
    "crop": (0.034, 0.011, 0.38, 0.011),
    "buzz": (0.006, 0.005, 0.85, 0.0),
    "swept": (0.075, 0.028, 0.34, 0.014),
}
# Height of the hairline above the head's centre, in head radii, by angle from straight ahead in degrees.
HAIRLINE = (
    (0, 1.0),
    (30, 1.06),
    (55, 0.78),
    (70, 0.38),
    (80, -0.12),
    (90, 0.33),
    (112, 0.3),
    (124, -0.05),
    (140, -0.5),
    (180, -0.72),
)
POINTS = 6  # per strand
ROOT, TIP = 0.00011, 0.00003  # strand radius, meters, for the default number of strands


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def ramp(values):
    t = np.clip(values, 0.0, 1.0)
    return t * t * (3 - 2 * t)


def unit(vectors):
    return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)


def above_hairline(points, head, h):
    """How far each point lies above the hairline, in head radii; ears and everything off the head are below."""
    q = (points - head) / h
    side, height = np.abs(q[:, 0]), q[:, 2]
    angles = np.arange(181.0)
    line = np.interp(angles, *zip(*HAIRLINE, strict=True))
    window = np.hanning(13)
    line = np.convolve(np.pad(line, 6, mode="edge"), window / window.sum(), mode="valid")  # no corners
    above = height - np.interp(np.degrees(np.arctan2(side, -q[:, 1])), angles, line)
    ear = (side > 0.8) & (np.abs(q[:, 1] - 0.17) < 0.26) & (height < 0.3)
    return np.where(ear | (np.linalg.norm(q, axis=1) > 1.9), -1.0, above)


def scalp_roots(mesh, head, h, count, rng):
    """Random points on the scalp with their surface normals, denser where the hair is."""
    total = len(mesh.vertices)
    co = np.empty(total * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    normals = np.empty(total * 3, dtype=np.float32)
    mesh.vertices.foreach_get("normal", normals)
    co, normals = co.reshape(-1, 3).astype(float), normals.reshape(-1, 3).astype(float)
    mesh.calc_loop_triangles()
    corners = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", corners)
    corners = corners.reshape(-1, 3)
    a, b, c = (co[corners[:, k]] for k in range(3))
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2
    weight = area * ramp(above_hairline((a + b + c) / 3, head, h) / 0.14)
    if weight.sum() <= 0:
        raise ValueError("No scalp found above the hairline; is the figure a humanoid in its rest pose?")
    picked = rng.choice(len(corners), size=count, p=weight / weight.sum())
    s, t = np.sqrt(rng.random(count)), rng.random(count)
    mix = np.stack([1 - s, s * (1 - t), s * t], axis=1)[:, :, None]
    roots = (co[corners[picked]] * mix).sum(axis=1)
    return roots, unit((normals[corners[picked]] * mix).sum(axis=1))


def lay(style, roots, normals, top, head, h):
    """The direction each strand lies in: along the scalp, away from the whorl and down the sides."""
    whorl = head + h * np.array((0.12, 0.75, 1.25))
    away, down = unit(roots - whorl), np.array((0.0, 0.0, -1.0))
    if style == "swept":
        flow = top[:, None] * np.array((0.0, 1.5, 0.0)) + (1 - top)[:, None] * (down * 1.2 + (0, 0.5, 0)) + away * 0.2
    else:
        flow = away + (1 - top)[:, None] * down * 1.2 + top[:, None] * np.array((0.45, -0.3, 0.0))
    flow = unit(flow - normals * (flow * normals).sum(axis=1, keepdims=True))
    # Around the whorl the hair turns in a spiral and so covers it.
    spin = 1.1 * (1 - ramp(np.linalg.norm(roots - whorl, axis=1) / (0.8 * h)))[:, None]
    return flow * np.cos(spin) + np.cross(normals, flow) * np.sin(spin)


def tufts(roots, size, h, rng):
    """Gather strands around randomly chosen roots; return each strand's tuft and the tufts' middles."""
    count = max(1, min(len(roots), round(10.0 * h * h / (size * size))))  # the scalp is about ten square head radii
    middle = roots[rng.choice(len(roots), size=count, replace=False)]
    tree = KDTree(count)
    for index, point in enumerate(middle):
        tree.insert(point, index)
    tree.balance()
    return np.array([tree.find(point)[1] for point in roots]), middle, count


def hair_material(name, shade):
    paint = bpy.data.materials.new(name)
    paint.use_nodes = True
    paint.diffuse_color = (*shade, 1)
    nodes, links = paint.node_tree.nodes, paint.node_tree.links
    matte = nodes["Principled BSDF"]
    matte.inputs["Base Color"].default_value = (*shade, 1)
    matte.inputs["Roughness"].default_value = 0.5
    output = next(node for node in nodes if node.type == "OUTPUT_MATERIAL")
    output.target = "EEVEE"
    strand = nodes.new("ShaderNodeBsdfHairPrincipled")
    strand.parametrization = "COLOR"
    strand.inputs["Color"].default_value = (*shade, 1)
    strand.inputs["Roughness"].default_value = 0.35
    strand.inputs["Radial Roughness"].default_value = 0.5
    cycles = nodes.new("ShaderNodeOutputMaterial")
    cycles.target = "CYCLES"
    strand.location, cycles.location = (matte.location.x, matte.location.y - 700), (output.location.x, -400)
    links.new(strand.outputs["BSDF"], cycles.inputs["Surface"])
    return paint


def strands_data(name, points, radius):
    """Hair curves through the points, or a curve of thin tubes where a script cannot fill hair curves."""
    curves = bpy.data.hair_curves.new(name)
    if hasattr(curves, "add_curves"):
        curves.add_curves([POINTS] * len(points))
        curves.attributes["position"].data.foreach_set("vector", points.ravel())
        width = curves.attributes.get("radius") or curves.attributes.new("radius", "FLOAT", "POINT")
        width.data.foreach_set("value", radius.ravel())
        return curves, []
    bpy.data.hair_curves.remove(curves)
    tubes = bpy.data.curves.new(name, "CURVE")
    tubes.dimensions = "3D"
    tubes.bevel_depth, tubes.bevel_resolution = float(radius[0, 0]), 0
    corners = np.concatenate([points, np.ones((*points.shape[:2], 1))], axis=2)
    for strand, widths in zip(corners, radius / radius[0, 0], strict=True):
        spline = tubes.splines.new("POLY")
        spline.points.add(POINTS - 1)
        spline.points.foreach_set("co", strand.ravel())
        spline.points.foreach_set("radius", widths)
    return tubes, ["This Blender cannot fill hair curves from a script: the hair is a curve object of thin tubes"]


def hair(params):
    figure = bpy.data.objects.get(params.get("fit_to") or "")
    if figure is None or figure.type != "MESH":
        raise ValueError(f"'{params.get('fit_to')}' is not a mesh object")
    marks, radii = figure.get("humanoid_landmarks"), figure.get("humanoid_radii")
    if marks is None or radii is None:
        raise ValueError(f"'{figure.name}' has no humanoid landmarks; build it with humanoid-base-mesh")
    style = params.get("style", "crop")
    if style not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    scale = number(params.get("length", 1.0), "length", 0.3, 3)
    shade = params.get("color", (0.03, 0.018, 0.01))
    if not isinstance(shade, (list, tuple)) or len(shade) != 3:
        raise ValueError("color must be three numbers from 0 to 1")
    shade = tuple(number(channel, "color", 0, 1) for channel in shade)
    count = int(number(params.get("strands", 40000), "strands", 2000, 150000))
    seed = int(number(params.get("seed", 0), "seed", 0, 2**31 - 1))
    name = params.get("name") or f"{figure.name}_Hair"
    if not isinstance(name, str) or not 0 < len(name) <= 63:
        raise ValueError("name must be 1 to 63 characters")
    if bpy.data.objects.get(name) is not None:
        raise ValueError(f"An object named '{name}' already exists")

    rng = np.random.default_rng(seed)
    head, h = np.array(marks["head"], dtype=float), float(radii["head"])
    roots, normals = scalp_roots(figure.data, head, h, count, rng)
    on_top, at_sides, lift, tuft = STYLES[style]
    top = ramp(((roots[:, 2] - head[2]) / h - 0.55) / 0.5)
    edge = ramp(above_hairline(roots, head, h) / 0.3)  # 0 at the hairline
    length = (at_sides + (on_top - at_sides) * top) * scale * (0.35 + 0.65 * edge) * rng.uniform(0.75, 1.25, count)
    flow = lay(style, roots, normals, top, head, h)
    turn = rng.normal(0.0, 0.3, count)
    rise = np.full(count, lift) * rng.uniform(0.8, 1.2, count)
    middle = None
    if tuft:
        group, middle, groups = tufts(roots, tuft * scale**0.5, h, rng)
        turn += rng.normal(0.0, 0.35, groups)[group]
        rise *= rng.uniform(0.7, 1.4, groups)[group]
        length *= rng.uniform(0.85, 1.15, groups)[group]
    across = np.cross(normals, flow)
    flow = flow * np.cos(turn)[:, None] + across * np.sin(turn)[:, None]

    points = np.empty((count, POINTS, 3))
    radius = np.empty((count, POINTS))
    thickness = min(max(math.sqrt(40000 / count), 0.7), 2.5)
    droop = 0.1 if style == "swept" else 0.04
    for k in range(POINTS):
        s = k / (POINTS - 1)
        out = normals * (rise * s * (1 - 0.6 * s))[:, None] + flow * (s * (1 - 0.4 * rise))[:, None]
        out[:, 2] -= droop * s * s * (1 - top)
        points[:, k] = roots + out * length[:, None]
        if middle is not None:  # tips of a tuft draw together
            points[:, k] += (middle[group] - roots) * ((0.25 + 0.45 * top) * s**1.5)[:, None]
        radius[:, k] = (ROOT + (TIP - ROOT) * s) * thickness

    curves, notes = strands_data(name, points, radius)
    paint = hair_material(name, shade)
    curves.materials.append(paint)

    made = bpy.data.objects.new(name, curves)
    for collection in figure.users_collection:
        collection.objects.link(made)
    modifier = next((m for m in figure.modifiers if m.type == "ARMATURE" and m.object), None)
    rig = modifier.object if modifier and modifier.object.pose.bones.get("head") else None
    if rig:
        bone = rig.pose.bones["head"]
        made.parent, made.parent_type, made.parent_bone = rig, "BONE", "head"
        parent = rig.matrix_world @ bone.matrix @ Matrix.Translation((0, bone.bone.length, 0))
    else:
        made.parent = figure
        parent = figure.matrix_world
        notes.append("The figure has no rig, so the hair is parented to the figure and will not follow poses")
    made.matrix_parent_inverse = parent.inverted() @ figure.matrix_world
    return {
        "object": made.name,
        "style": style,
        "strands": count,
        "points": count * POINTS,
        "material": paint.name,
        "attached_to": f"{rig.name}:head" if rig else figure.name,
        "notes": notes,
    }


try:
    __result__ = hair(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
