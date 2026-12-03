"""Make a modular armor piece with thickness, fitted to a humanoid's landmarks or standalone.

Args:
    piece (str): helmet, pauldron, bracer, greave or belt.
    fit_to (str): Optional mesh with "humanoid_landmarks" and "humanoid_radii" (humanoid-base-mesh);
        the piece is sized and placed on it. Without it, the piece is sized for a 1.8 m figure
        and centred at the origin.
    side (str): For pauldron, bracer and greave: L, R or both (two objects). Default: L
    name (str): Object name; with side both, ".L"/".R" is appended. Default: Armor_<piece>
    clearance (float): Gap between body and armor as a fraction of the body radius, 0 to 1.
        Default: 0.15
    thickness (float): Shell thickness in meters, 0.001 to 0.2. Default: 0.012
    segments (int): Around the piece, 8 to 64. Default: 24
    attach (bool): Parent to the matching bone of the figure's armature (humanoid-rig), so it
        follows the pose rigidly. Default: true when fit_to is rigged. When fit_to is not rigged the
        piece is parented to the figure itself, so it follows moves but not poses; false leaves it free

Result:
    objects (names), piece, vertices, faces, closed, attached_to (bone names), parent (object name),
    centers (world position of each piece) and notes.

Pieces are closed shells (outer and inner surface joined at the rim), with smooth shading and
no UVs. They are separate objects, not merged into the body: intentional components that
keep the base mesh clean. Rigid parenting suits plates; flexible parts such as a skirt need
weights instead. Fitting uses the stored landmarks, so apply proportion edits first. The object
origin is the figure's origin, as modular game parts expect; the geometry sits around the body.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy
from mathutils import Matrix, Vector

PIECES = {
    # piece: (bone, landmarks, sided)
    "helmet": ("head", ("head", "crown_top", "jaw"), False),
    "pauldron": ("upper_arm", ("shoulder", "elbow"), True),
    "bracer": ("forearm", ("elbow", "wrist"), True),
    "greave": ("shin", ("knee", "ankle"), True),
    "belt": ("hips", ("pelvis", "spine"), False),
}
STANDALONE = {
    "head": ((0, 0, 1.69), 0.085),
    "crown_top": ((0, 0.01, 1.8), 0.03),
    "jaw": ((0, -0.01, 1.62), 0.06),
    "shoulder.L": ((0.19, 0.01, 1.43), 0.058),
    "elbow.L": ((0.39, 0.01, 1.22), 0.04),
    "wrist.L": ((0.57, 0.01, 1.04), 0.03),
    "knee.L": ((0.1, -0.005, 0.5), 0.052),
    "ankle.L": ((0.105, 0.01, 0.085), 0.037),
    "pelvis": ((0, 0, 0.96), 0.13),
    "spine": ((0, 0, 1.12), 0.12),
}


def landmarks(fit_to):
    if fit_to is None:
        marks = {}
        for key, (position, radius) in STANDALONE.items():
            marks[key] = (Vector(position), radius)
            if key.endswith(".L"):
                marks[key[:-2] + ".R"] = (Vector((-position[0], position[1], position[2])), radius)
        return marks
    points, radii = fit_to.get("humanoid_landmarks"), fit_to.get("humanoid_radii")
    if points is None or radii is None:
        raise ValueError(f"'{fit_to.name}' has no humanoid landmarks; build it with humanoid-base-mesh")
    points, radii = points.to_dict(), radii.to_dict()
    return {key: (Vector(points[key]), radii[key]) for key in points if key in radii}


def frame(axis):
    """Matrix whose Z points along axis."""
    z = axis.normalized()
    helper = Vector((0, 1, 0)) if abs(z.y) < 0.9 else Vector((1, 0, 0))
    x = helper.cross(z).normalized()
    y = z.cross(x)
    return Matrix((x, y, z)).transposed()


def shell(rings, segments, thickness, cap_top):
    """Rings of (center, axis frame, radius x, radius y) → closed shell by solidify."""
    bm = bmesh.new()
    loops = []
    for center, basis, rx, ry in rings:
        loop = []
        for i in range(segments):
            angle = math.tau * i / segments
            loop.append(bm.verts.new(center + basis @ Vector((rx * math.cos(angle), ry * math.sin(angle), 0))))
        loops.append(loop)
    for a, b in zip(loops, loops[1:], strict=False):
        for i in range(segments):
            bm.faces.new((a[i], a[(i + 1) % segments], b[(i + 1) % segments], b[i]))
    if cap_top:
        top = loops[-1]
        center = sum((v.co for v in top), Vector()) / len(top)
        apex = bm.verts.new(center)
        for i in range(segments):
            bm.faces.new((top[i], top[(i + 1) % segments], apex))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    # Outward normals point away from the axis; solidify then grows the shell inward.
    centroid = sum((v.co for v in bm.verts), Vector()) / len(bm.verts)
    outward = sum(f.normal.dot(f.calc_center_median() - centroid) for f in bm.faces)
    if outward < 0:
        bmesh.ops.reverse_faces(bm, faces=bm.faces)
    bmesh.ops.solidify(bm, geom=bm.faces[:], thickness=thickness)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return bm


def build_piece(piece, marks, side, clearance, thickness, segments):
    grow = 1 + clearance
    if piece == "helmet":
        head, radius = marks["head"]
        top, _r = marks["crown_top"]
        jaw, _jr = marks["jaw"]
        up = (top - head).normalized()
        basis = frame(up)
        rings = []
        height = (top - head).length + radius * 0.4
        start = (jaw - head).dot(up) * 0.7  # down to the ears; the face stays open only by the clearance
        for step in range(9):
            t = step / 8
            z = start + (height - start) * t
            fraction = max(0.0, 1 - (max(0.0, z) / height) ** 2)
            r = radius * grow * 1.08 * math.sqrt(fraction) if step < 8 else radius * 0.05
            rings.append((head + up * z, basis, max(r, radius * 0.05), max(r, radius * 0.05) * 1.15))
        return shell(rings, segments, thickness, cap_top=True)
    if piece == "belt":
        pelvis, radius = marks["pelvis"]
        spine, _sr = marks["spine"]
        axis = (spine - pelvis).normalized()
        basis = frame(axis)
        middle = pelvis + (spine - pelvis) * 0.5
        width = (spine - pelvis).length * 0.35
        r = radius * grow * 1.15
        rings = [(middle + axis * (width * t - width / 2), basis, r, r * 0.95) for t in (0, 0.5, 1)]
        return shell(rings, segments, thickness, cap_top=False)
    first, last = {"pauldron": ("shoulder", "elbow"), "bracer": ("elbow", "wrist"), "greave": ("knee", "ankle")}[piece]
    a, ra = marks[f"{first}.{side}"]
    b, rb = marks[f"{last}.{side}"]
    axis = b - a
    basis = frame(axis)
    if piece == "pauldron":
        # A cap over the shoulder, opening down the upper arm.
        cap = Vector((math.copysign(1, a.x) * 0.3, 0, 1)).normalized()
        cap_basis = frame(cap)
        radius = ra * grow * 1.9
        rings = []
        for step in range(7):
            t = step / 6
            angle = math.radians(80) * (1 - t)
            r = radius * math.sin(angle) if step < 6 else radius * 0.05
            rings.append(
                (
                    a + cap * (radius * 0.55 * math.cos(angle)),
                    cap_basis,
                    max(r, radius * 0.05),
                    max(r, radius * 0.05) * 0.95,
                )
            )
        return shell(rings, segments, thickness, cap_top=True)
    span = (0.25, 0.92) if piece == "bracer" else (0.12, 0.85)
    rings = []
    for step in range(5):
        t = span[0] + (span[1] - span[0]) * step / 4
        r = (ra * (1 - t) + rb * t) * grow * 1.15
        rings.append((a + axis * t, basis, r, r))
    return shell(rings, segments, thickness, cap_top=False)


def outside(point, obj):
    """Whether a point in object space is well clear of the object's bounding box."""
    corners = [Vector(corner) for corner in obj.bound_box]
    low = [min(c[k] for c in corners) for k in range(3)]
    high = [max(c[k] for c in corners) for k in range(3)]
    margin = 0.1 * max(h - lo for lo, h in zip(low, high, strict=True))
    return any(not low[k] - margin <= point[k] <= high[k] + margin for k in range(3))


def armor(params):
    piece = params.get("piece")
    if piece not in PIECES:
        raise ValueError(f"piece must be one of {', '.join(PIECES)}")
    bone, _needed, sided = PIECES[piece]
    side = params.get("side", "L")
    if side not in ("L", "R", "both"):
        raise ValueError("side must be L, R or both")
    sides = (["L", "R"] if side == "both" else [side]) if sided else [None]
    clearance = params.get("clearance", 0.15)
    thickness = params.get("thickness", 0.012)
    segments = params.get("segments", 24)
    for label, value, low, high in (("clearance", clearance, 0, 1), ("thickness", thickness, 0.001, 0.2)):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not low <= value <= high
        ):
            raise ValueError(f"{label} must be between {low} and {high}")
    if isinstance(segments, bool) or not isinstance(segments, int) or not 8 <= segments <= 64:
        raise ValueError("segments must be an integer from 8 to 64")
    fit_to = None
    if params.get("fit_to"):
        fit_to = bpy.data.objects.get(params["fit_to"])
        if fit_to is None or fit_to.type != "MESH":
            raise ValueError(f"'{params['fit_to']}' is not a mesh object")
    marks = landmarks(fit_to)
    for key in PIECES[piece][1]:
        for s in sides:
            name = key if s is None else f"{key}.{s}"
            if name not in marks:
                raise ValueError(f"The figure lacks the landmark '{name}'")
    rig = None
    if fit_to is not None:
        modifier = next((m for m in fit_to.modifiers if m.type == "ARMATURE" and m.object), None)
        rig = modifier.object if modifier else None
    attach = params.get("attach", rig is not None)
    follow = fit_to is not None and rig is None and params.get("attach") is None
    if attach and rig is None:
        raise ValueError("attach needs fit_to to be bound to an armature; rig it with humanoid-rig first")
    base_name = params.get("name") or f"Armor_{piece}"
    if not isinstance(base_name, str) or len(base_name) > 60:
        raise ValueError("name must be at most 60 characters")
    names = [base_name if s is None or side != "both" else f"{base_name}.{s}" for s in sides]
    taken = [n for n in names if bpy.data.objects.get(n)]
    if taken:
        raise ValueError(f"Objects already exist: {', '.join(taken)}")
    bone_names = [bone if s is None else f"{bone}.{s}" for s in sides]
    if attach and any(rig.data.bones.get(b) is None for b in bone_names):
        raise ValueError(f"The armature lacks a bone among {', '.join(bone_names)}")

    bpy.context.view_layer.update()  # a figure moved by this same script has a stale world matrix
    world = fit_to.matrix_world.copy() if fit_to is not None else Matrix.Identity(4)
    made, attached, total_v, total_f, closed = [], [], 0, 0, True
    centers, stray = [], []
    for name, s, bone_name in zip(names, sides, bone_names, strict=True):
        bm = build_piece(piece, marks, s, clearance, thickness, segments)
        try:
            closed = closed and all(e.is_manifold for e in bm.edges)
            mesh = bpy.data.meshes.new(name)
            bm.to_mesh(mesh)
        finally:
            bm.free()
        for polygon in mesh.polygons:
            polygon.use_smooth = True
        obj = bpy.data.objects.new(name, mesh)
        collections = fit_to.users_collection if fit_to is not None else [bpy.context.scene.collection]
        for collection in collections:
            collection.objects.link(obj)
        obj.matrix_world = world.copy()
        if attach:
            bpy.context.view_layer.update()
            saved = obj.matrix_world.copy()
            obj.parent = rig
            obj.parent_type = "BONE"
            obj.parent_bone = bone_name
            bpy.context.view_layer.update()
            obj.matrix_world = saved
            attached.append(bone_name)
        elif follow:
            obj.parent = fit_to
            obj.matrix_parent_inverse = Matrix.Identity(4)
            obj.matrix_basis = Matrix.Identity(4)
        center = sum((v.co for v in mesh.vertices), Vector()) / len(mesh.vertices)
        centers.append([round(c, 5) for c in world @ center])
        if fit_to is not None and outside(center, fit_to):
            stray.append(obj.name)
        made.append(obj.name)
        total_v += len(mesh.vertices)
        total_f += len(mesh.polygons)
    notes = [] if fit_to is not None else ["Standalone sizes assume a 1.8 m neutral figure"]
    if follow:
        notes.append(
            f"'{fit_to.name}' is not rigged: parented to it, so the piece follows moves but not poses. Rig the figure "
            "before making armor to attach it to bones"
        )
    if stray:
        notes.append(
            f"{', '.join(stray)} landed outside the figure: its stored landmarks no longer match the mesh, "
            "for example after applying transforms or editing vertices"
        )
    return {
        "objects": made,
        "piece": piece,
        "vertices": total_v,
        "faces": total_f,
        "closed": closed,
        "attached_to": attached,
        "parent": rig.name if attach else fit_to.name if follow else None,
        "centers": centers,
        "notes": notes,
    }


try:
    __result__ = armor(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
