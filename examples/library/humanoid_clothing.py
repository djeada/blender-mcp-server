"""Dress a rigged humanoid: a garment made from the body's own surface, so it bends exactly as the body does.

Args:
    fit_to (str): Rigged mesh with "humanoid_landmarks" (humanoid-base-mesh, then humanoid-rig).
    garment (str): tshirt, long_sleeve, trousers, shorts or shoes.
    name (str): Object name. Default: <fit_to>_<Garment>
    color (list[float]): Linear RGB, 0 to 1. Default: by garment
    offset (float): Gap between skin and cloth in meters, 0.001 to 0.05. Default: by garment
    loose (float): tshirt and long_sleeve: 0 follows the body, 1 hangs straight down from the chest.
        Default: 0.7
    hide_body (bool): Hide the skin under the garment with a Mask modifier on the figure, so it cannot poke
        through in any pose. Default: true

Result:
    object, garment, material, vertices, faces, hidden_vertices (of the body) and notes.

The garment is the part of the body's surface that it covers, moved outward, smoothed and given a
thickness. It keeps the body's bone weights and gets the same armature, so no pose separates them. Hems are
straight: the vertices along a hem are moved onto it. With hide_body the cloth spans the hollows between
muscles instead of following them. The body's mesh is not edited; hide_body only adds
the "clothed" vertex group and one Mask modifier named Clothing, and removing them shows the skin again.

Wear order is the order of the calls: make trousers before a shirt that hangs over them. Made for
body="anatomical"; dress the figure in its rest pose, after proportion edits and before posing.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import bpy
import numpy as np
from mathutils import Vector

TORSO = ("hips", "spine", "chest", "neck", "shoulder.L", "shoulder.R")
GARMENTS = {  # default colour, gap, smoothing passes
    "tshirt": ((0.5, 0.52, 0.55), 0.007, 14),
    "long_sleeve": ((0.12, 0.2, 0.32), 0.007, 14),
    "trousers": ((0.035, 0.05, 0.085), 0.006, 4),
    "shorts": ((0.1, 0.1, 0.11), 0.007, 4),
    "shoes": ((0.03, 0.03, 0.035), 0.015, 24),
}
MASK = "clothed"


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def ramp(values):
    t = np.clip(values, 0.0, 1.0)
    return t * t * (3 - 2 * t)


def body_arrays(mesh, bones):
    """Positions, normals, the bone that moves each vertex most, and all bone weights as a table."""
    count = len(mesh.vertices)
    co = np.empty(count * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    normals = np.empty(count * 3, dtype=np.float32)
    mesh.vertices.foreach_get("normal", normals)
    weights = np.zeros((count, len(bones)), dtype=np.float32)
    column = {group: position for position, group in enumerate(bones)}  # vertex group index to column
    for vertex in mesh.vertices:
        for element in vertex.groups:
            if element.group in column:
                weights[vertex.index, column[element.group]] = element.weight
    return co.reshape(-1, 3).astype(float), normals.reshape(-1, 3).astype(float), weights


def along(co, marks, start, end):
    """How far each vertex lies along the line between two landmarks: 0 at the first, 1 at the second."""
    a, b = np.array(marks[start]), np.array(marks[end])
    return (co - a) @ (b - a) / float((b - a) @ (b - a)), (b - a)


def cuts_for(garment, co, marks, owner, names, neck_radius):
    """Return (covered vertices, [(signed distance to a hem in meters, direction to slide along)])."""
    index = {name: i for i, name in enumerate(names)}

    def owned(*bones):
        return np.isin(owner, [index[bone] for bone in bones if bone in index])

    def limb(bone, start, end, low=None, high=None):
        hems = []
        for side in ("L", "R"):
            t, axis = along(co, marks, f"{start}.{side}", f"{end}.{side}")
            length = float(np.linalg.norm(axis))
            mine = owned(f"{bone}.{side}")
            if high is not None:
                hems.append((np.where(mine, (high - t) * length, np.inf), axis / length))
            if low is not None:
                hems.append((np.where(mine, (t - low) * length, np.inf), -axis / length))
        return hems

    def level(height, above, among):
        sign = 1.0 if above else -1.0
        return (np.where(among, sign * (co[:, 2] - height), np.inf), Vector((0, 0, -sign)))

    z = {key: marks[key][2] for key in ("pelvis", "spine", "chest", "neck", "neck_top", "hip.L", "knee.L")}
    torso, thighs = owned(*TORSO), owned("thigh.L", "thigh.R")
    arms, forearms = owned("upper_arm.L", "upper_arm.R"), owned("forearm.L", "forearm.R")
    shins, feet = owned("shin.L", "shin.R"), owned("foot.L", "foot.R", "toe.L", "toe.R")
    if garment in ("tshirt", "long_sleeve"):
        # The collar rises away from the neck, over whatever muscle the shoulders have. The throat follows the
        # head more than the neck, but the collar goes round it too.
        away = np.hypot(co[:, 0] - marks["neck"][0], co[:, 1] - marks["neck"][1]) / neck_radius
        base = z["neck"] + 0.2 * (z["neck_top"] - z["neck"])
        torso |= owned("head") & (away < 3.0) & (co[:, 2] < base)
        covered = torso | thighs | arms
        collar = base + 0.7 * neck_radius * np.maximum(away - 1.5, 0.0)
        hems = [
            level(z["hip.L"] - 0.035 * (z["hip.L"] - z["knee.L"]), True, torso | thighs),
            level(collar, False, torso),
        ]
        if garment == "tshirt":
            hems += limb("upper_arm", "shoulder", "elbow", high=0.5)
        else:
            covered |= forearms
            hems += limb("forearm", "elbow", "wrist", high=0.96)
    elif garment in ("trousers", "shorts"):
        covered = owned("hips", "spine") | thighs
        hems = [level(z["pelvis"] + 0.55 * (z["spine"] - z["pelvis"]), False, covered)]
        if garment == "shorts":
            hems += limb("thigh", "hip", "knee", high=0.62)
        else:
            covered |= shins
            hems += limb("shin", "knee", "ankle", high=0.97)
    else:
        covered = feet | shins
        hems = limb("shin", "knee", "ankle", low=0.9)
    for distance, _slide in hems:
        covered &= distance >= 0
    return covered, hems


def laplacian(co, a, b, weight, passes, held):
    count = len(co)
    degree = np.maximum(np.bincount(a, minlength=count) + np.bincount(b, minlength=count), 1)[:, None]
    free = np.where(held, 0.0, weight)[:, None]
    for _ in range(passes):
        total = np.zeros_like(co)
        np.add.at(total, a, co[b])
        np.add.at(total, b, co[a])
        co = co + free * (total / degree - co)
    return co


def hang(co, owner_torso, marks, loose):
    """Let a shirt fall from the chest: below it, each direction around the body keeps the chest's reach."""
    chest = marks["chest"][2]
    centre = np.array([0.0, marks["chest"][1]])
    flat = co[:, :2] - centre
    reach = np.linalg.norm(flat, axis=1)
    bins = 48
    turn = (np.arctan2(flat[:, 1], flat[:, 0]) / (2 * np.pi) + 0.5) * bins
    sector = turn.astype(int) % bins
    band = owner_torso & (np.abs(co[:, 2] - chest - 0.01) < 0.05)
    widest = np.zeros(bins)
    np.maximum.at(widest, sector[band], reach[band])
    for _ in range(3):  # no ridges between neighbouring directions
        widest = (np.roll(widest, 1) + 2 * widest + np.roll(widest, -1)) / 4
    below = owner_torso & (co[:, 2] < chest)
    part = turn - np.floor(turn) - 0.5  # between the middles of two sectors
    beside = (sector + np.where(part < 0, -1, 1)) % bins
    target = np.maximum(reach, (widest[sector] * (1 - np.abs(part)) + widest[beside] * np.abs(part)) * 0.97)
    amount = loose * ramp((chest - co[:, 2]) / 0.08) * below
    scale = 1.0 + amount * (target / np.maximum(reach, 1e-6) - 1.0)
    co[:, :2] = centre + flat * scale[:, None]


def clothing(params):
    figure = bpy.data.objects.get(params.get("fit_to") or "")
    if figure is None or figure.type != "MESH":
        raise ValueError(f"'{params.get('fit_to')}' is not a mesh object")
    marks = figure.get("humanoid_landmarks")
    if marks is None:
        raise ValueError(f"'{figure.name}' has no humanoid landmarks; build it with humanoid-base-mesh")
    marks = marks.to_dict()
    modifier = next((m for m in figure.modifiers if m.type == "ARMATURE" and m.object), None)
    if modifier is None or figure.vertex_groups.get("hips") is None:
        raise ValueError(f"'{figure.name}' is not rigged; run humanoid-rig first")
    rig = modifier.object
    garment = params.get("garment")
    if garment not in GARMENTS:
        raise ValueError(f"garment must be one of {', '.join(GARMENTS)}")
    shade, gap, passes = GARMENTS[garment]
    if params.get("color") is not None:
        shade = params["color"]
        if not isinstance(shade, (list, tuple)) or len(shade) != 3:
            raise ValueError("color must be three numbers from 0 to 1")
        shade = tuple(number(channel, "color", 0, 1) for channel in shade)
    gap = number(params.get("offset", gap), "offset", 0.001, 0.05)
    loose = number(params.get("loose", 0.7), "loose", 0, 1)
    hide_body = params.get("hide_body", True)
    if not isinstance(hide_body, bool):
        raise ValueError("hide_body must be true or false")
    name = params.get("name") or f"{figure.name}_{garment.title().replace('_', '')}"
    if not isinstance(name, str) or not 0 < len(name) <= 63:
        raise ValueError("name must be 1 to 63 characters")
    if bpy.data.objects.get(name) is not None:
        raise ValueError(f"An object named '{name}' already exists")

    mesh = figure.data
    bones = {group.index: group.name for group in figure.vertex_groups if rig.data.bones.get(group.name)}
    names = list(bones.values())
    co, normals, weights = body_arrays(mesh, bones)
    owner = np.argmax(weights, axis=1)
    radii = figure.get("humanoid_radii")
    neck_radius = float(radii["neck"]) if radii is not None and "neck" in radii else 0.06
    covered, hems = cuts_for(garment, co, marks, owner, names, neck_radius)
    corners = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", corners)
    starts = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", starts)
    sizes = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("loop_total", sizes)
    whole = np.logical_and.reduceat(covered[corners], starts)
    if not whole.any():
        raise ValueError(f"No part of '{figure.name}' is where a {garment} goes; is it a humanoid in its rest pose?")
    used = np.zeros(len(co), dtype=bool)
    face_corner = np.repeat(whole, sizes)
    used[corners[face_corner]] = True
    remap = np.cumsum(used) - 1
    faces = [
        tuple(remap[corners[start : start + size]].tolist())
        for start, size in zip(starts[whole].tolist(), sizes[whole].tolist(), strict=True)
    ]
    kept = np.flatnonzero(used)
    points, out = co[kept].copy(), normals[kept]

    cloth = bpy.data.meshes.new(name)
    cloth.from_pydata(points.tolist(), [], faces)
    cloth.update()
    ends = np.empty(len(cloth.edges) * 2, dtype=np.int32)
    cloth.edges.foreach_get("vertices", ends)
    a, b = ends.reshape(-1, 2).T
    # An edge with one face is on a hem: its vertices slide onto the hem's line.
    edge_faces = np.zeros(len(cloth.edges), dtype=int)
    edge_of = np.empty(len(cloth.loops), dtype=np.int32)
    cloth.loops.foreach_get("edge_index", edge_of)
    np.add.at(edge_faces, edge_of, 1)
    on_hem = np.zeros(len(points), dtype=bool)
    on_hem[a[edge_faces == 1]] = on_hem[b[edge_faces == 1]] = True
    nearest = np.full(len(points), np.inf)
    across = np.zeros_like(points)  # the direction across each hem vertex's hem
    for distance, slide in hems:
        mine = on_hem & (distance[kept] < nearest) & (distance[kept] < 0.03)
        nearest = np.where(mine, distance[kept], nearest)
        points[mine] += np.array(slide) * distance[kept][mine, None]
        across[mine] = slide
    if garment in ("tshirt", "long_sleeve"):  # an even collar where it crosses the shoulders at a low angle
        rim = edge_faces == 1
        points = laplacian(points, a[rim], b[rim], 0.5, 6, ~on_hem)
    skin = points.copy()
    lift = out * gap
    lift -= across * np.einsum("ij,ij->i", lift, across)[:, None]  # a hem vertex moves out along its hem only
    points = laplacian(points + lift, a, b, 0.5, passes, on_hem)  # a hem stays on its line
    if garment == "shoes":
        points[:, 2] = np.where(points[:, 2] < 0.014, 0.0, points[:, 2])  # a flat sole on the ground
    elif not hide_body:
        # Smoothing pulls cloth into hollows and through ridges. Over skin that stays visible the gap is
        # kept; over hidden skin the cloth may span the hollows between muscles, as cloth does.
        depth = np.einsum("ij,ij->i", points - skin, out)
        points += out * np.where(on_hem, 0.0, np.maximum(gap - depth, 0.0))[:, None]
    if garment in ("tshirt", "long_sleeve") and loose > 0:
        hang(points, np.isin(owner[kept], [names.index(bone) for bone in TORSO if bone in names]), marks, loose)
    cloth.vertices.foreach_set("co", points.ravel())
    cloth.update()
    for polygon in cloth.polygons:
        polygon.use_smooth = True

    paint = bpy.data.materials.new(name)
    paint.use_nodes = True
    paint.diffuse_color = (*shade, 1)
    shader = paint.node_tree.nodes["Principled BSDF"]
    shader.inputs["Base Color"].default_value = (*shade, 1)
    shader.inputs["Roughness"].default_value = 0.55 if garment == "shoes" else 0.85
    cloth.materials.append(paint)

    made = bpy.data.objects.new(name, cloth)
    for collection in figure.users_collection:
        collection.objects.link(made)
    made.parent = figure.parent
    made.matrix_parent_inverse = figure.matrix_parent_inverse.copy()
    made.matrix_basis = figure.matrix_basis.copy()
    for column, bone in enumerate(names):
        group = made.vertex_groups.new(name=bone)
        values = weights[kept, column]
        for value in np.unique(values[values > 0]).tolist():
            group.add(np.flatnonzero(values == value).tolist(), value, "REPLACE")
    armature = made.modifiers.new("Armature", "ARMATURE")
    armature.object = rig
    armature.use_deform_preserve_volume = modifier.use_deform_preserve_volume
    thick = made.modifiers.new("Thickness", "SOLIDIFY")
    thick.thickness, thick.offset = 0.006 if garment == "shoes" else 0.0025, 1.0

    hidden = 0
    if hide_body:
        # Two rings in from the hems stay visible, so no gap opens between skin and cloth.
        deep = ~on_hem
        for _ in range(2):
            shallow = np.zeros(len(points), dtype=bool)
            shallow[a[~deep[b]]] = shallow[b[~deep[a]]] = True
            deep &= ~shallow
        group = figure.vertex_groups.get(MASK) or figure.vertex_groups.new(name=MASK)
        group.add(kept[deep].tolist(), 1.0, "REPLACE")
        hidden = int(deep.sum())
        if figure.modifiers.get("Clothing") is None:
            mask = figure.modifiers.new("Clothing", "MASK")
            mask.vertex_group, mask.invert_vertex_group = MASK, True
    return {
        "object": made.name,
        "garment": garment,
        "material": paint.name,
        "vertices": len(cloth.vertices),
        "faces": len(cloth.polygons),
        "hidden_vertices": hidden,
        "notes": [] if hide_body else ["The skin under the garment is still there and can show in strong poses"],
    }


try:
    __result__ = clothing(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
