"""Make a modular armor piece with thickness, fitted to a humanoid's landmarks or standalone.

Args:
    piece (str): helmet, cuirass, pauldron, bracer, greave or belt.
    fit_to (str): Optional mesh with "humanoid_landmarks" and "humanoid_radii" (humanoid-base-mesh);
        the piece is sized and placed on it. Without it, the piece is sized for a 1.8 m figure
        and centred at the origin.
    side (str): For pauldron, bracer and greave: L, R or both (two objects). Default: L
    name (str): Object name; with side both, ".L"/".R" is appended. Default: Armor_<piece>
    clearance (float): Gap between body and armor as a fraction of the body radius, 0 to 1.
        Default: 0.15
    thickness (float): Shell thickness in meters, 0.001 to 0.2. Default: 0.012
    segments (int): Around the piece, 8 to 64. Default: 24
    span (list[float]): bracer and greave only: start and end as fractions of the limb from elbow or
        knee, 0 to 1.1. Default: [0.25, 0.92] bracer, [0.12, 0.85] greave
    trim (float): bracer and greave only: add a fur roll at the upper edge as a second object named
        <name>_Trim, this thick as a fraction of the limb radius, 0 to 1. Default: 0 (none)
    buckle (bool): belt only: add a front buckle as <name>_Buckle. Default: false
    level (float): belt only: where its middle sits, 0 at the pelvis landmark and 1 at the spine
        landmark, -0.5 to 1.5. Default: 0.5
    width (float): belt only: multiplies the band's height, 0.25 to 3. Default: 1
    attach (bool): Parent to the matching bone of the figure's armature (humanoid-rig), so it
        follows the pose rigidly. Default: true when fit_to is rigged. When fit_to is not rigged the
        piece is parented to the figure itself, so it follows moves but not poses; false leaves it free

Result:
    objects (names), piece, vertices, faces, closed, attached_to (bone names), parent (object name),
    centers (world position of each piece) and notes.

On an anatomical body (humanoid-base-mesh body="anatomical") cuirasses, belts, bracers and greaves wrap the
measured surface, so muscle does not poke through; elsewhere they follow the joint radii.

A cuirass is a breast and back plate in one, from the waist to the base of the neck, with a ridge down the front and
open shoulders. It follows the chest bone, so it stays rigid while the waist bends. To go over clothes, a cuirass or
belt needs a clearance of about 1.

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
from mathutils.bvhtree import BVHTree

PIECES = {
    # piece: (bone, landmarks, sided)
    "helmet": ("head", ("head", "crown_top", "jaw"), False),
    "pauldron": ("upper_arm", ("shoulder", "elbow"), True),
    "bracer": ("forearm", ("elbow", "wrist"), True),
    "greave": ("shin", ("knee", "ankle"), True),
    "belt": ("hips", ("pelvis", "spine"), False),
    "cuirass": ("chest", ("spine", "chest", "neck", "shoulder.L"), False),
}
SPANS = {"bracer": (0.25, 0.92), "greave": (0.12, 0.85)}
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
    "chest": ((0, 0, 1.32), 0.14),
    "neck": ((0, 0.01, 1.5), 0.06),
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


def surface(obj):
    """A BVH of the figure as its shape keys show it, in object space."""
    mesh = obj.data
    points = [v.co.copy() for v in mesh.vertices]
    keys = mesh.shape_keys
    if keys:
        basis = keys.reference_key.data
        points = [item.co.copy() for item in basis]
        for key in keys.key_blocks:
            if key != keys.reference_key and key.value and not key.mute:
                for i, item in enumerate(key.data):
                    points[i] += (item.co - key.relative_key.data[i].co) * key.value
    return BVHTree.FromPolygons(points, [tuple(p.vertices) for p in mesh.polygons])


def wrapped(tree, center, basis, nominal, segments, gap):
    """Radius per segment that clears the surface seen from the ring center, smoothed so cloth stays taut."""
    radii = []
    for i in range(segments):
        angle = math.tau * i / segments
        direction = basis @ Vector((math.cos(angle), math.sin(angle), 0))
        hit = tree.ray_cast(center, direction, nominal * 2.4)
        radii.append(hit[3] + gap if hit[0] is not None else nominal + gap)
    wide = [max(radii[(i + k) % segments] for k in (-1, 0, 1)) for i in range(segments)]
    return [max(radii[i], (wide[i - 1] + wide[i] + wide[(i + 1) % segments]) / 3) for i in range(segments)]


def shell(rings, segments, thickness, cap_top):
    """Closed shell over rings, each a list of points around it, or (center, axis frame, radius x, radius y), or
    (center, frame, [radius per segment])."""
    bm = bmesh.new()
    loops = []
    for ring in rings:
        if isinstance(ring, list):
            loops.append([bm.verts.new(point) for point in ring])
            continue
        center, basis, *radii = ring
        loop = []
        for i in range(segments):
            angle = math.tau * i / segments
            rx, ry = (radii[0][i], radii[0][i]) if len(radii) == 1 else radii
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


def tube(bm, points, radii, sides=10):
    """Append a closed tapered tube along points."""
    loops = []
    for i, (point, radius) in enumerate(zip(points, radii, strict=True)):
        along = points[min(i + 1, len(points) - 1)] - points[max(i - 1, 0)]
        basis = frame(along)
        loops.append(
            [
                bm.verts.new(
                    point
                    + basis
                    @ Vector((radius * math.cos(math.tau * k / sides), radius * math.sin(math.tau * k / sides), 0))
                )
                for k in range(sides)
            ]
        )
    for a, b in zip(loops, loops[1:], strict=False):
        for k in range(sides):
            bm.faces.new((a[k], a[(k + 1) % sides], b[(k + 1) % sides], b[k]))
    bm.faces.new(loops[0][::-1])
    bm.faces.new(loops[-1])


def solid(build):
    bm = bmesh.new()
    build(bm)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return bm


def fur_roll(center, basis, radii, minor):
    """A bumpy ring: a torus around the limb whose tube swells deterministically."""
    major, around = 96, 14

    def build(bm):
        loops = []
        for i in range(major):
            angle = math.tau * i / major
            at = i * len(radii) / major
            low = int(at)
            radius = radii[low] + (radii[(low + 1) % len(radii)] - radii[low]) * (at - low)
            out = basis @ Vector((math.cos(angle), math.sin(angle), 0))
            axis = basis.col[2]
            loop = []
            for j in range(around):
                turn = math.tau * j / around
                bump = 1 + 0.22 * math.sin(13 * angle + 2 * turn) * math.sin(3 * turn + 5 * angle)
                bump += 0.1 * math.sin(29 * angle - 3 * turn)
                loop.append(
                    bm.verts.new(
                        center
                        + out * (radius + minor * bump * math.cos(turn))
                        + axis * (minor * 1.2 * bump * math.sin(turn))
                    )
                )
            loops.append(loop)
        for i in range(major):
            a, b = loops[i], loops[(i + 1) % major]
            for j in range(around):
                bm.faces.new((a[j], a[(j + 1) % around], b[(j + 1) % around], b[j]))

    return solid(build)


def front_y(tree, x, z, fallback):
    hit = tree.ray_cast(Vector((x, -10.0, z)), Vector((0, 1, 0)))
    return hit[0].y if hit[0] is not None else fallback


def buckle(tree, center, size, thickness):
    y = front_y(tree, 0.0, center.z, center.y) if tree else center.y - size * 4
    y -= thickness * 2.2

    def build(bm):
        w, h = size * 1.25, size
        corners = [(-w, -h), (w, -h), (w, h), (-w, h)]
        radius = size * 0.2
        for (ax, az), (bx, bz) in zip(corners, corners[1:] + corners[:1], strict=True):
            a, b = Vector((ax, y, center.z + az)), Vector((bx, y, center.z + bz))
            tube(bm, [a, a.lerp(b, 0.5), b], [radius] * 3, 8)
        tube(bm, [Vector((-w, y - radius, center.z)), Vector((w * 0.45, y - radius, center.z))], [radius * 0.7] * 2, 8)

    return solid(build)


def build_piece(piece, marks, side, clearance, thickness, segments, options):
    """Return [(name suffix, bmesh)]."""
    tree, fitted = options["tree"], options["fitted"]
    grow = 1 + clearance
    if piece == "helmet":
        head, radius = marks["head"]
        top, _r = marks["crown_top"]
        jaw, _jr = marks["jaw"]
        up = (top - head).normalized()
        basis = frame(up)
        rings = []
        height = (top - head).length + radius * 0.4
        start = (jaw - head).dot(up) * 0.7  # down to the ears, and to the brow over the face
        eye = marks["eye.L"][0] if "eye.L" in marks else head
        brow = min((eye - head).dot(up) + radius * 0.34, height * 0.6)
        edges = []
        for i in range(segments):
            angle = math.tau * i / segments
            out = basis @ Vector((math.cos(angle), math.sin(angle), 0))
            open_ = min(1.0, max(0.0, (-out.y - 0.5) / 0.25))  # the figure faces -Y
            edges.append(start + (brow - start) * open_ * open_ * (3 - 2 * open_))
        for step in range(9):
            t = step / 8
            ring = []
            for i, edge in enumerate(edges):
                angle = math.tau * i / segments
                z = edge + (height - edge) * t
                fraction = max(0.0, 1 - (max(0.0, z) / height) ** 2)
                r = max(radius * grow * 1.08 * math.sqrt(fraction) if step < 8 else 0, radius * 0.05)
                ring.append(head + up * z + basis @ Vector((r * math.cos(angle), r * 1.15 * math.sin(angle), 0)))
            rings.append(ring)
        return [("", shell(rings, segments, thickness, cap_top=True))]
    if piece == "belt":
        pelvis, radius = marks["pelvis"]
        spine, _sr = marks["spine"]
        axis = (spine - pelvis).normalized()
        basis = frame(axis)
        middle = pelvis + (spine - pelvis) * options["level"]
        width = (spine - pelvis).length * 0.35
        r = radius * grow * 1.15
        if fitted:
            width *= 1.7
        width *= options["width"]
        centers = [middle + axis * (width * t - width / 2) for t in (0, 0.5, 1)]
        if fitted:
            gap = thickness * (1 + clearance)
            rings = [(c, basis, wrapped(tree, c, basis, radius, segments, gap)) for c in centers]
        else:
            rings = [(c, basis, r, r * 0.95) for c in centers]
        parts = [("", shell(rings, segments, thickness, cap_top=False))]
        if options["buckle"]:
            front = middle.copy()
            if not fitted:
                front.y -= r * 0.95
            parts.append(("_Buckle", buckle(tree if fitted else None, front, width * 0.45, thickness)))
        return parts
    if piece == "cuirass":
        waist, _ = marks["spine"]
        chest, radius = marks["chest"]
        neck, neck_radius = marks["neck"]
        shoulder, shoulder_radius = marks["shoulder.L"]
        basis = Matrix.Identity(3)
        low = waist.z - (chest.z - waist.z) * 0.35
        armpit = shoulder.z - shoulder_radius * 1.9
        rim = shoulder.z + (neck.z - shoulder.z) * 0.45
        gap = thickness * (1 + 1.6 * clearance) + radius * 0.02
        reach = abs(shoulder.x) - shoulder_radius * 0.35  # half the width the arms leave free
        rings, steps = [], 14
        for step in range(steps + 1):
            t = step / steps
            z = low + (rim - low) * t
            center = waist.lerp(chest, min(1.0, max(0.0, (z - waist.z) / (chest.z - waist.z))))
            center = Vector((0.0, center.y, z))
            if fitted:
                radii = wrapped(tree, center, basis, radius, segments, gap)
            else:
                radii = [radius * grow * (1.25 - 0.4 * abs(math.sin(math.tau * i / segments))) for i in range(segments)]
            above = min(1.0, max(0.0, (z - armpit) / (rim - armpit)))
            wide = reach * (1 - above) + max(neck_radius * 1.9, reach * 0.62) * above if above else reach * 1.06
            for i in range(segments):
                across, front = math.cos(math.tau * i / segments), -math.sin(math.tau * i / segments)
                if abs(across) * radii[i] > wide:
                    radii[i] = wide / abs(across)
                radii[i] += radius * 0.09 * max(0.0, front) ** 14 * math.sin(math.pi * min(1.0, t * 1.1))
                if t < 0.12:  # the lower edge flares over the hips
                    radii[i] += radius * 0.1 * (1 - t / 0.12)
            rings.append((center, basis, radii))
        return [("", shell(rings, segments, thickness, cap_top=False))]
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
        return [("", shell(rings, segments, thickness, cap_top=True))]
    span = options["span"] or SPANS[piece]
    rings = []
    steps = 8 if fitted else 4
    for step in range(steps + 1):
        t = span[0] + (span[1] - span[0]) * step / steps
        nominal = ra * (1 - t) + rb * t
        center = a + axis * t
        if fitted:
            gap = thickness + nominal * clearance * 0.5
            rings.append((center, basis, wrapped(tree, center, basis, nominal, segments, gap)))
        else:
            r = nominal * grow * 1.15
            rings.append((center, basis, r, r))
    parts = [("", shell(rings, segments, thickness, cap_top=False))]
    if options["trim"]:
        center, _basis, *radii = rings[0]
        outer = radii[0] if len(radii) == 1 else [radii[0]] * segments
        parts.append(("_Trim", fur_roll(center, basis, outer, ra * options["trim"])))
    return parts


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
    span, trim, with_buckle = params.get("span"), params.get("trim", 0), params.get("buckle", False)
    if (span is not None or trim) and piece not in SPANS:
        raise ValueError("span and trim apply to bracer and greave only")
    if with_buckle and piece != "belt":
        raise ValueError("buckle applies to belt only")
    level, width = params.get("level"), params.get("width")
    for label, value, low, high in (("level", level, -0.5, 1.5), ("width", width, 0.25, 3)):
        if value is None:
            continue
        if piece != "belt":
            raise ValueError("level and width apply to belt only")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError(f"{label} must be between {low} and {high}")
    if span is not None and not (len(span) == 2 and 0 <= span[0] < span[1] <= 1.1):
        raise ValueError("span must be [start, end] with 0 <= start < end <= 1.1")
    if isinstance(trim, bool) or not isinstance(trim, (int, float)) or not 0 <= trim <= 1:
        raise ValueError("trim must be between 0 and 1")
    fit_to = None
    if params.get("fit_to"):
        fit_to = bpy.data.objects.get(params["fit_to"])
        if fit_to is None or fit_to.type != "MESH":
            raise ValueError(f"'{params['fit_to']}' is not a mesh object")
    marks = landmarks(fit_to)
    shape = fit_to.get("humanoid_proportions") if fit_to is not None else None
    fitted = shape is not None and shape.to_dict().get("body") == "anatomical"
    options = {
        "tree": surface(fit_to) if fit_to is not None else None,
        "fitted": fitted,
        "span": span,
        "trim": trim,
        "buckle": with_buckle,
        "level": 0.5 if level is None else level,
        "width": 1.0 if width is None else width,
    }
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
    suffixes = [""]
    suffixes += ["_Trim"] if trim else []
    suffixes += ["_Buckle"] if with_buckle else []
    taken = [n + x for n in names for x in suffixes if bpy.data.objects.get(n + x)]
    if taken:
        raise ValueError(f"Objects already exist: {', '.join(taken)}")
    bone_names = [bone if s is None else f"{bone}.{s}" for s in sides]
    if attach and any(rig.data.bones.get(b) is None for b in bone_names):
        raise ValueError(f"The armature lacks a bone among {', '.join(bone_names)}")

    bpy.context.view_layer.update()  # a figure moved by this same script has a stale world matrix
    world = fit_to.matrix_world.copy() if fit_to is not None else Matrix.Identity(4)
    made, attached, total_v, total_f, closed = [], [], 0, 0, True
    centers, stray = [], []
    built = []
    for name, s, bone_name in zip(names, sides, bone_names, strict=True):
        for suffix, bm in build_piece(piece, marks, s, clearance, thickness, segments, options):
            built.append((name + suffix, bone_name, bm))
    for name, bone_name, bm in built:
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
