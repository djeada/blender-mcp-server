"""Build an original, procedural humanoid base mesh with named landmarks and region groups.

Args:
    name (str): Object name. Default: Humanoid
    preset (str): neutral, stylized, heroic, stocky, slender or brute. Default: neutral
    height (float): Height from sole to crown in meters, 0.3 to 5. Default: 1.8
    proportions (dict): Factors from 0.5 to 2 that multiply the preset's: head_size, neck_length,
        shoulder_width, chest, belly, hip_width, torso_length, arm_length, leg_length, limb_thickness,
        hand_size, foot_size, jaw_width and stance (how far apart knees and feet stand); brow_depth and ear_size take 0 to 3, where 0 removes the
        feature. These ranges apply to the value you give. The product with the preset's factor must
        also stay within 0.35 to 2.5 (0 to 3 for features): brute has brow_depth 1.8, so it accepts at
        most 1.66.
    pose (str): a_pose (arms 45 degrees down), t_pose or relaxed (arms near the sides: up to 68 degrees
        down, less when the hands would touch the hips or thighs). Default: a_pose
    detail (str): low, medium or high; more edge loops and subdivision. Default: medium
    body (str): blockout (default) is the light quad mesh described below. anatomical is a dense
        surface for sculpting and rendering with muscle masses, collarbones, kneecaps, five fingers and
        toes, a face with brow, open eyelids, nose and lips, and ears that become pointed when ear_size
        is above 1.
    muscle (float): anatomical only: muscle bulk and definition, 0 (smooth) to 2. Default: 1
    location (list[float]): Where the point between the feet goes. Default: [0, 0, 0]
    uv (bool): Add a UV map by Smart UV Project; needs the operator to run here. Default: true

Result:
    name, body, preset, height, vertices, faces, closed, symmetric, symmetry_error, uv, landmarks (names),
    regions (vertex group names), proportions (the factors used) and notes.

Conventions: meters, Z up, the figure faces -Y, +X is the figure's left, the soles rest on the
object origin's XY plane and the mesh is mirror-symmetric across X = 0 by construction.
Landmark positions are stored in object space on the object as the custom property
"humanoid_landmarks", joint radii as "humanoid_radii" and the proportions as "humanoid_proportions";
the humanoid-proportions and humanoid-rig recipes read them. Region vertex groups are
named "region.<part>" with smooth weights; ".L"/".R" mark the figure's left and right.

The surface is a Skin modifier over a joint graph, smoothed by subdivision and applied: one
closed quad mesh with edge loops around each limb and joint. It is a blockout base for
deformation, not production topology: hands are mittens with a thumb, ears are bumps pushed
out of the head, and there is no mouth, eye socket or separate finger. Skinning separate fingers
or ears as branches makes self-intersecting junctions, so add them as separate components. Everything is generated here; no external asset is used.
The anatomical body shares the joint graph, so presets, proportions, landmarks and region groups
work alike and the humanoid-proportions, humanoid-rig and sculpt recipes apply to it. It is rounded
volumes around the joints, joined by a voxel remesh, smoothed, mirrored and given grooves: closed
and symmetric, with roughly 27k (low), 60k (medium) or 115k (high) faces and no edge loops, so
retopologize it before animating seriously. The head is remeshed on a finer grid than the body, so the
face holds its features at every detail. Between the lids the surface of an eyeball shows; the "eye"
landmarks are the eyeball centres, where face-parts puts eyes that turn. A "lips" float attribute marks
the lips for materials. It has no teeth or nails.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.kdtree import KDTree

FACTORS = (
    "head_size",
    "neck_length",
    "shoulder_width",
    "chest",
    "belly",
    "hip_width",
    "torso_length",
    "arm_length",
    "leg_length",
    "limb_thickness",
    "hand_size",
    "foot_size",
    "jaw_width",
    "stance",
    "brow_depth",
    "ear_size",
)
PRESETS = {
    "neutral": {},
    "stylized": {"head_size": 1.45, "leg_length": 0.85, "hand_size": 1.2, "foot_size": 1.15, "limb_thickness": 0.9},
    "heroic": {"shoulder_width": 1.25, "chest": 1.2, "leg_length": 1.1, "head_size": 0.9, "limb_thickness": 1.15},
    "stocky": {
        "leg_length": 0.7,
        "arm_length": 0.85,
        "shoulder_width": 1.3,
        "chest": 1.3,
        "belly": 1.3,
        "limb_thickness": 1.3,
        "hand_size": 1.25,
        "neck_length": 0.6,
        "head_size": 1.1,
    },
    "slender": {
        "leg_length": 1.12,
        "arm_length": 1.05,
        "limb_thickness": 0.78,
        "chest": 0.85,
        "belly": 0.8,
        "shoulder_width": 0.92,
        "neck_length": 1.25,
        "jaw_width": 0.85,
        "ear_size": 2.2,
    },
    "brute": {
        "shoulder_width": 1.5,
        "chest": 1.45,
        "belly": 1.25,
        "arm_length": 1.18,
        "limb_thickness": 1.45,
        "hand_size": 1.35,
        "neck_length": 0.55,
        "head_size": 0.9,
        "jaw_width": 1.5,
        "brow_depth": 1.8,
    },
}
FEATURES = ("brow_depth", "ear_size")  # 0 removes the feature
DETAIL = {"low": (1, 0), "medium": (2, 1), "high": (3, 2)}  # graph nodes between joints, subdivision levels
MAX_REGION_SMOOTHING = 4
BODIES = ("blockout", "anatomical")
RETRIES = (1.0, 0.93, 1.07, 0.87)  # voxel factors tried until no parts weld together
ARM_ANGLES = {"a_pose": 45, "t_pose": 0, "relaxed": 68}  # degrees below horizontal; relaxed is at most this
VOXEL = {"low": 0.0105, "medium": 0.007, "high": 0.005}  # anatomical remesh size for a 1.8 m figure
SOFTEN = {"low": 3, "medium": 5, "high": 8}  # surface smoothing passes after the remesh
REGION_BLEND = 0.045  # width of the blend between region groups on the anatomical body, meters
HEAD_DETAIL = 1.7  # the anatomical head is remeshed on a grid this many times finer than the body's
EYE_RADIUS = 0.185  # eyeball radius in head radii; the "eye" landmarks are the eyeball centres
EYE_OPENING = 1.04  # half the width of the opening between the lids, in eyeball radii


def relaxed_angle(f, shoulder, hip_z, knee_z):
    """The steepest arm angle, up to relaxed's, at which hands and elbows stay clear of hips and thighs."""
    limb, hand = f["limb_thickness"], 0.19 * f["hand_size"]
    hip_x = 0.095 * f["hip_width"]
    hip, knee = Vector((hip_x, 0, hip_z)), Vector((hip_x * (1.05 + (f["stance"] - 1) * 0.63), -0.005, knee_z))
    thigh = 0.085 * limb * 1.15
    trunk = max(0.13 * f["hip_width"] ** 0.5 * f["belly"] ** 0.3, 0.12 * f["belly"]) * 1.06
    for degrees in range(ARM_ANGLES["relaxed"], ARM_ANGLES["a_pose"], -2):
        arm = Vector((math.cos(math.radians(degrees)), 0.0, -math.sin(math.radians(degrees))))
        elbow = shoulder + arm * 0.29 * f["arm_length"]
        wrist = elbow + arm * 0.26 * f["arm_length"]
        points = [wrist + arm * (reach * hand) for reach in (0.2, 0.5, 0.75, 0.95)]
        hands = all(segment_distance(p, hip, knee) > thigh + hand * 0.32 and p.x > trunk + hand * 0.32 for p in points)
        if hands and elbow.x > 0.12 * f["belly"] + 0.04 * limb * 1.6:
            return degrees
    return ARM_ANGLES["a_pose"]


def build_graph(f, pose):
    """Return nodes {name: (position, radius)}, edges, and depth-to-width ratios of the left side and centre."""
    nodes, edges, aspect = {}, [], {}

    def node(name, position, radius, depth=1.0):
        nodes[name] = (Vector(position), radius)
        aspect[name] = depth

    limb = f["limb_thickness"]
    ankle_z = 0.085
    knee_z = ankle_z + 0.43 * f["leg_length"]
    hip_z = knee_z + 0.43 * f["leg_length"]
    pelvis_z = hip_z + 0.04
    waist_z = pelvis_z + 0.16 * f["torso_length"]
    chest_z = waist_z + 0.18 * f["torso_length"]
    shoulder_z = chest_z + 0.12 * f["torso_length"]
    neck_z = shoulder_z + 0.035
    neck_top_z = neck_z + 0.045 * f["neck_length"]
    head = f["head_size"]
    jaw_z = neck_top_z + 0.04 * head
    head_z = jaw_z + 0.075 * head
    crown_z = head_z + 0.07 * head

    node("pelvis", (0, 0, pelvis_z), 0.13 * f["hip_width"] ** 0.5 * f["belly"] ** 0.3)
    node("spine", (0, 0, waist_z), 0.12 * f["belly"])
    node("chest", (0, 0.005, chest_z), 0.145 * f["chest"])
    upper = 0.085 * f["chest"] ** 0.5
    node("upper_chest", (0, 0.01, shoulder_z - 0.02), upper)
    node("neck", (0, 0.012, neck_z), 0.055 * limb**0.5)
    node("neck_top", (0, 0.01, neck_top_z), 0.05 * limb**0.5)
    node("jaw", (0, -0.012 * head, jaw_z), 0.06 * head * f["jaw_width"], 1.3)
    node("head", (0, 0.0, head_z), 0.08 * head, 1.25)
    node("crown", (0, 0.008 * head, crown_z), 0.066 * head, 1.2)
    node("crown_top", (0, 0.012 * head, crown_z + 0.03 * head), 0.03 * head)
    edges += [("pelvis", "spine"), ("spine", "chest"), ("chest", "upper_chest"), ("upper_chest", "neck")]
    edges.append(("neck", "neck_top"))
    edges += [("neck_top", "jaw"), ("jaw", "head"), ("head", "crown"), ("crown", "crown_top")]

    clavicle_radius = 0.06 * limb
    clavicle_x = max(0.08 * f["shoulder_width"], (upper + clavicle_radius) * 0.75)
    shoulder = Vector((max(0.185 * f["shoulder_width"], clavicle_x + clavicle_radius), 0.01, shoulder_z - 0.02))
    node("clavicle.L", (clavicle_x, 0.01, shoulder_z - 0.015), clavicle_radius)
    node("shoulder.L", shoulder, 0.058 * limb)
    degrees = ARM_ANGLES[pose]
    if pose == "relaxed":
        degrees = relaxed_angle(f, shoulder, hip_z, knee_z)
    angle = math.radians(degrees)
    arm = Vector((math.cos(angle), 0.0, -math.sin(angle)))
    elbow = shoulder + arm * 0.29 * f["arm_length"]
    wrist = elbow + arm * 0.26 * f["arm_length"]
    node("elbow.L", elbow, 0.04 * limb)
    node("wrist.L", wrist, 0.03 * limb)
    edges += [
        ("upper_chest", "clavicle.L"),
        ("clavicle.L", "shoulder.L"),
        ("shoulder.L", "elbow.L"),
        ("elbow.L", "wrist.L"),
    ]

    hand = 0.19 * f["hand_size"]
    palm = wrist + arm * 0.4 * hand
    node("palm.L", palm, 0.04 * f["hand_size"])
    edges.append(("wrist.L", "palm.L"))
    forward = Vector((0, -1, 0))
    thumb_base = palm - arm * 0.12 * hand + forward * 0.045 * f["hand_size"]
    thumb_tip = thumb_base + (arm * 0.5 + forward).normalized() * 0.3 * hand
    node("thumb.L", thumb_base, 0.019 * f["hand_size"])
    node("thumb_tip.L", thumb_tip, 0.015 * f["hand_size"])
    edges += [("palm.L", "thumb.L"), ("thumb.L", "thumb_tip.L")]
    node("fingers_tip.L", palm + arm * 0.55 * hand, 0.033 * f["hand_size"])
    edges.append(("palm.L", "fingers_tip.L"))

    hip_x = 0.095 * f["hip_width"]
    knee_x = hip_x * 1.05 * (1 + (f["stance"] - 1) * 0.6)
    ankle_x, toe_x = (hip_x * x * f["stance"] for x in (1.1, 1.12))
    node("hip.L", (hip_x, 0.0, hip_z), 0.085 * limb)
    node("knee.L", (knee_x, -0.005, knee_z), 0.052 * limb)
    node("ankle.L", (ankle_x, 0.01, ankle_z), 0.037 * limb)
    foot = f["foot_size"]
    node("heel.L", (ankle_x, 0.03 * foot, 0.035), 0.033 * foot)
    node("ball.L", (toe_x, -0.12 * foot, 0.035), 0.036 * foot)
    node("toe.L", (toe_x, -0.19 * foot, 0.03), 0.028 * foot)
    edges += [("pelvis", "hip.L"), ("hip.L", "knee.L"), ("knee.L", "ankle.L")]
    edges += [("ankle.L", "heel.L"), ("ankle.L", "ball.L"), ("ball.L", "toe.L")]
    return nodes, edges, aspect


def skin_mesh(nodes, edges, aspect, between, levels):
    """Mirror the half graph, skin it, subdivide, and return the evaluated mesh as new data."""
    names = list(nodes)
    points, radii, pairs = [], [], []
    for name in names:
        points.append(nodes[name][0])
        radii.append((nodes[name][1], nodes[name][1] * aspect[name]))
    index = {name: i for i, name in enumerate(names)}
    for a, b in edges:
        previous = index[a]
        # Intermediate nodes give edge loops between joints, so limbs can bend.
        long = (nodes[a][0] - nodes[b][0]).length > 1.5 * (nodes[a][1] + nodes[b][1])
        steps = between + 1 if long else 1
        for step in range(1, steps):
            t = step / steps
            points.append(nodes[a][0].lerp(nodes[b][0], t))
            radii.append(tuple(x * (1 - t) + y * t for x, y in zip(radii[index[a]], radii[index[b]], strict=True)))
            pairs.append((previous, len(points) - 1))
            previous = len(points) - 1
        pairs.append((previous, index[b]))

    graph = bpy.data.meshes.new("mcp-humanoid-graph")
    graph.from_pydata([tuple(p) for p in points], pairs, [])
    holder = bpy.data.objects.new("mcp-humanoid-graph", graph)
    scene = bpy.context.scene
    scene.collection.objects.link(holder)
    try:
        mirror = holder.modifiers.new("Mirror", "MIRROR")
        mirror.use_clip = True
        mirror.use_mirror_merge = True
        skin = holder.modifiers.new("Skin", "SKIN")  # also adds the skin radius layer
        skin.branch_smoothing = 0.3
        skin.use_smooth_shade = True
        for i, item in enumerate(graph.skin_vertices[0].data):
            item.radius = radii[i]
            item.use_root = i == index["pelvis"]
        if levels:
            subsurf = holder.modifiers.new("Subdivision", "SUBSURF")
            subsurf.levels = subsurf.render_levels = levels
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        return bpy.data.meshes.new_from_object(holder.evaluated_get(depsgraph), depsgraph=depsgraph)
    finally:
        bpy.data.objects.remove(holder)
        bpy.data.meshes.remove(graph)


def symmetrize(mesh):
    """Make the surface exactly mirror-symmetric: keep the +X half and mirror it."""
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bmesh.ops.symmetrize(bm, input=bm.verts[:] + bm.edges[:] + bm.faces[:], direction="X", dist=1e-5)
        loose = [edge for edge in bm.edges if not edge.link_faces]
        bmesh.ops.delete(bm, geom=loose, context="EDGES")
        bmesh.ops.delete(bm, geom=[vert for vert in bm.verts if not vert.link_faces], context="VERTS")
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()


def symmetry_error(mesh):
    tree = KDTree(len(mesh.vertices))
    for vertex in mesh.vertices:
        tree.insert(vertex.co, vertex.index)
    tree.balance()
    return max((tree.find(Vector((-v.co.x, v.co.y, v.co.z)))[2] for v in mesh.vertices), default=0.0)


def closed_outward(mesh):
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        closed = all(edge.is_manifold for edge in bm.edges) and all(v.link_faces for v in bm.verts)
        return closed, closed and bm.calc_volume(signed=True) > 0
    finally:
        bm.free()


def unit_sphere():
    bm = bmesh.new()
    try:
        bmesh.ops.create_icosphere(bm, subdivisions=3, radius=1.0)
        return [v.co.copy() for v in bm.verts]
    finally:
        bm.free()


class Volumes:
    """Collect closed convex solids; their union becomes the body."""

    def __init__(self):
        self.sphere = unit_sphere()
        self.vertices, self.faces = [], []

    def points(self, center, radii, axis=None):
        """Ellipsoid surface points; radii is one number or (x, y, z), with local z turned to axis."""
        if isinstance(radii, (int, float)):
            radii = (radii, radii, radii)
        turn = Matrix.Identity(3)
        if axis is not None:
            # An ellipsoid is the same either way up. Turning toward the upward end keeps the turn small,
            # so local x and y stay near the world's; a turn of half a circle would mix them.
            turn = Vector((0, 0, 1)).rotation_difference(axis if axis.z >= 0 else -axis).to_matrix()
        center = Vector(center)
        return [center + turn @ Vector((p.x * radii[0], p.y * radii[1], p.z * radii[2])) for p in self.sphere]

    def hull(self, points):
        bm = bmesh.new()
        try:
            for point in points:
                bm.verts.new(point)
            result = bmesh.ops.convex_hull(bm, input=bm.verts[:])
            inside = {v for v in result["geom_interior"] + result["geom_unused"] if isinstance(v, bmesh.types.BMVert)}
            bmesh.ops.delete(bm, geom=[v for v in inside if v.is_valid and not v.link_faces], context="VERTS")
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            bm.verts.index_update()
            start = len(self.vertices)
            self.vertices += [v.co.copy() for v in bm.verts]
            self.faces += [[start + v.index for v in f.verts] for f in bm.faces]
        finally:
            bm.free()

    def ball(self, center, radii, axis=None):
        self.hull(self.points(center, radii, axis))

    def limb(self, a, ra, b, rb):
        """A tapered solid: the hull of an ellipsoid at each end."""
        self.hull(self.points(a, ra) + self.points(b, rb))


def torso_volumes(v, n, f, m, voxel):
    chest, upper, spine, pelvis = (n[key][0] for key in ("chest", "upper_chest", "spine", "pelvis"))
    wide, waist, hips = n["chest"][1], n["spine"][1], n["pelvis"][1]
    bulk = 0.7 + 0.3 * m
    # The trunk in profile: rib cage leaning back, waist forward of it, pelvis under the waist.
    back, fore = Vector((0, wide * 0.05, 0)), Vector((0, -waist * 0.04, 0))
    # The sides gain a fixed thickness, not a share of the radius, so heavy builds keep their arms clear.
    ribs, flank = wide * 1.04 + 0.012, waist * 0.94 + 0.019
    v.ball(chest + back + Vector((0, 0, 0.02)), (ribs, wide * 0.76, wide * 0.9))
    v.limb(upper + back, (ribs * 0.9, wide * 0.52, wide * 0.4), chest + back, (ribs * 0.96, wide * 0.7, wide * 0.5))
    v.limb(chest, (ribs * 0.85, wide * 0.64, wide * 0.4), spine + fore, (flank, waist * 0.84, waist * 0.8))
    v.limb(spine + fore, (flank * 0.96, waist * 0.82, waist * 0.7), pelvis, (hips * 1.1, hips * 0.8, hips * 0.6))
    v.ball(pelvis + Vector((0, hips * 0.08, 0.03)), (hips * 1.14, hips * 0.84, hips * 0.62))
    # The trunk ends well below the hip joints, so the legs do not look as long as the thigh bones are.
    hip_joint = n["hip.L"][0]
    v.ball((0, -hips * 0.08, hip_joint.z - 0.045), (hip_joint.x * 0.95, hips * 0.52, 0.075))
    if f["belly"] > 1:
        size = min(f["belly"] - 1, 1.0)
        v.ball(spine + Vector((0, -waist * 0.34 * size, 0)), (waist * 0.8, waist * (0.6 + 0.15 * size), waist * 0.8))

    pec_z = chest.z + (upper.z - chest.z) * 0.45
    v.limb(
        (wide * 0.27, -wide * 0.56, pec_z - wide * 0.01),
        (wide * 0.31, wide * 0.19 * bulk, wide * 0.29),
        (wide * 0.76, -wide * 0.27, pec_z + wide * 0.16),
        (wide * 0.2, wide * 0.15 * bulk, wide * 0.2),
    )
    # Back: lats make the V shape, shoulder blades and spine muscles give it depth.
    v.limb(
        (ribs - wide * 0.28, wide * 0.2, chest.z + 0.06),
        wide * 0.3 * bulk,
        (flank - waist * 0.3, waist * 0.2, spine.z),
        waist * 0.3,
    )
    v.ball((wide * 0.4, wide * 0.44, chest.z + 0.06), (wide * 0.5, wide * 0.24 * bulk, wide * 0.6))
    v.limb((waist * 0.22, waist * 0.5, chest.z), waist * 0.26, (hips * 0.22, hips * 0.56, pelvis.z), hips * 0.2)

    hip, thigh = n["hip.L"]
    # Buttocks reach behind the pelvis and end in a fold above the thigh.
    v.ball((hip.x * 0.7, hips * 0.36, hip.z + 0.03), (thigh * 0.92, thigh * (0.6 + 0.1 * bulk), thigh * 1.25))

    neck, neck_top = n["neck"][0], n["neck_top"][0]
    column = n["neck"][1]
    base, thick = neck + Vector((0, 0.008, -0.02)), column * (0.9 + 0.12 * m)
    v.limb(
        base, thick, neck_top + Vector((0, 0.018, 0.03)), column * 0.98
    )  # the neck meets the skull behind its middle
    # A flared base, so the neck grows out of the shoulders instead of standing on them.
    v.limb(neck + Vector((0, 0.01, -0.055)), (thick * 1.6, thick * 1.3, thick * 0.4), base, (thick, thick, thick * 0.6))
    shoulder, shoulder_radius = n["shoulder.L"]
    # Trapezius slopes from the middle of the neck to the shoulder.
    v.limb(
        (column * 0.42, 0.022, neck.z + (neck_top.z - neck.z) * 0.45),
        column * 0.46 * bulk,
        (shoulder.x * 0.76, 0.018, shoulder.z + shoulder_radius * 0.18),
        shoulder_radius * 0.58 * bulk,
    )
    v.limb((0, 0.012, upper.z), n["upper_chest"][1] * 0.72, shoulder, shoulder_radius * 0.8)
    # Collarbone: a ridge from the notch above the breastbone to the top of the shoulder.
    bone = max(0.011 * wide / 0.145, voxel)
    v.limb(
        (wide * 0.12, upper.y + wide * 0.05 - wide * 0.47, upper.z + 0.014),
        bone,
        (shoulder.x * 0.86, shoulder.y - shoulder_radius * 0.3, shoulder.z + shoulder_radius * 0.62),
        bone,
    )
    # The muscle from behind the ear to the collarbone gives the neck its V from the front.
    head, h = n["head"]
    v.limb(
        head + Vector((h * 0.45, h * 0.3, -h * 0.3)),
        column * 0.26,
        (column * 0.5, neck.y - column * 0.62, neck.z),
        column * (0.2 + 0.08 * m),
    )


def arm_volumes(v, n, m):
    (shoulder, sr), (elbow, er), (wrist, wr) = (n[f"{key}.L"] for key in ("shoulder", "elbow", "wrist"))
    upper, fore = elbow - shoulder, wrist - elbow
    along, onward = upper.normalized(), fore.normalized()
    bulk = 0.75 + 0.25 * m
    v.ball(shoulder + along * sr * 0.5, (sr * 1.08 * bulk, sr * 1.1 * bulk, sr * 1.7), along)
    v.limb(shoulder + along * sr * 0.3, sr * 0.98, elbow, er * 1.12)
    # Biceps in front, triceps behind and higher.
    v.ball(
        shoulder + upper * 0.53 + Vector((0, -er * 0.3, 0)),
        (er * 1.26 * bulk, er * 1.22 * bulk, upper.length * 0.42),
        along,
    )
    v.ball(
        shoulder + upper * 0.45 + Vector((0, er * 0.32, 0)),
        (er * 1.24 * bulk, er * 1.18 * bulk, upper.length * 0.44),
        along,
    )
    # The forearm is thickest a third of the way down and flattens toward the wrist.
    v.limb(elbow, er * 1.1, wrist, (wr * 1.1, wr * 0.9, wr))
    v.ball(elbow + fore * 0.3, (er * 1.26 * bulk, er * 1.14 * bulk, fore.length * 0.42), onward)


FINGERS = ("index", "middle", "ring", "pinky")  # from the thumb side


def hand_volumes(v, n, f, voxel):
    wrist, wr = n["wrist.L"]
    length = 0.19 * f["hand_size"]
    along = (n["palm.L"][0] - wrist).normalized()
    front = Vector((0, -1, 0))
    inward = along.cross(front).normalized()  # the palm faces the body
    if inward.x > 0:
        inward.negate()

    def at(down, ahead, curl=0.0):
        return wrist + along * (down * length) + front * (ahead * length) + inward * (curl * length)

    def thick(radius):
        return max(radius * length, voxel * 1.05)

    for ahead in (-0.13, 0.0, 0.13):  # a flat palm from three overlapping solids
        v.limb(wrist, wr * 0.82, at(0.46, ahead * 1.25), thick(0.085))
    # The remesh welds surfaces closer than about 1.6 voxels, so spread the fingers when they are small.
    spread = max(1.0, (2 * thick(0.064) + 1.8 * voxel) / (0.155 * 1.27 * length))
    joints = {}
    for finger, ahead, reach in zip(FINGERS, (0.232, 0.078, -0.078, -0.232), (0.88, 0.95, 0.91, 0.79), strict=True):
        base = at(0.46, ahead)
        middle = at(0.46 + (reach - 0.46) * 0.6, ahead * 1.27 * spread, 0.05)
        tip = at(reach - 0.015, ahead * 1.48 * spread, 0.18)
        v.limb(base, thick(0.07), middle, thick(0.064))
        v.limb(middle, thick(0.064), tip, thick(0.054))
        for part, point in (("base", base), ("mid", middle), ("tip", tip)):
            joints[f"{finger}_{part}.L"] = point.copy()
            joints[f"{finger}_{part}.R"] = Vector((-point.x, point.y, point.z))
    knuckle, end = at(0.27, 0.31, 0.03), at(0.49, 0.5 * spread, 0.07)
    v.limb(at(0.08, 0.08), thick(0.12), knuckle, thick(0.088))
    v.limb(knuckle, thick(0.088), end, thick(0.06))
    return joints


def leg_volumes(v, n, m, voxel):
    (hip, hr), (knee, kr), (ankle, ar) = (n[f"{key}.L"] for key in ("hip", "knee", "ankle"))
    thigh, shin = knee - hip, ankle - knee
    down, below = thigh.normalized(), shin.normalized()
    bulk = 0.75 + 0.25 * m
    first = len(v.vertices)
    v.limb(hip, hr * 0.88, knee, kr * 1.02)
    # Quadriceps in front, the outer sweep, hamstrings behind and the teardrop above the knee.
    front = hip + thigh * 0.5 + Vector((0, -hr * 0.26, 0))
    v.ball(front, (hr * 0.8 * bulk, hr * 0.76 * bulk, thigh.length * 0.46), down)
    v.ball(hip + thigh * 0.5 + Vector((kr * 0.3, 0, 0)), (kr * 1.14 * bulk, kr * 1.18, thigh.length * 0.42), down)
    v.ball(hip + thigh * 0.45 + Vector((0, hr * 0.3, 0)), (hr * 0.7, hr * 0.66 * bulk, thigh.length * 0.4), down)
    v.ball(
        hip + thigh * 0.84 + Vector((-kr * 0.34, -kr * 0.26, 0)),
        (kr * 0.68 * bulk, kr * 0.7, thigh.length * 0.15),
        down,
    )
    v.ball(
        hip + thigh * 0.22 + Vector((-hr * 0.25, 0, 0)), (hr * 0.72, hr * 0.8, thigh.length * 0.3), down
    )  # inner thigh
    v.ball(knee + Vector((0, -kr * 0.62, kr * 0.15)), (kr * 0.56, kr * 0.44, kr * 0.66))  # kneecap
    v.limb(knee, kr * 0.98, ankle, ar * 1.06)
    # Calf: two heads high on the back of the shin, the inner one lower and fuller.
    for sideways, back, drop, size in ((0.3, 0.42, 0.27, 0.84), (-0.26, 0.46, 0.31, 0.92)):
        center = knee + shin * drop + Vector((kr * sideways, kr * back, 0))
        v.ball(center, (kr * size * bulk, kr * size * bulk, shin.length * 0.32), below)
    v.ball(knee + shin * 0.4 + Vector((kr * 0.24, -kr * 0.2, 0)), (kr * 0.6, kr * 0.62, shin.length * 0.34), below)
    for side in (1, -1):  # ankle bones
        v.ball(ankle + Vector((ar * 0.82 * side, ar * 0.1, ar * 0.25)), ar * 0.5)
    # Only this leg exists until the body is mirrored. A thick thigh that crossed the middle would fuse
    # with its mirror image wherever it happened to reach, so it is flattened just short of it instead.
    for vertex in v.vertices[first:]:
        vertex.x = max(vertex.x, voxel)


def foot_volumes(v, n, f, voxel):
    ankle, ar = n["ankle.L"]
    heel, ball = n["heel.L"][0], n["ball.L"][0]
    size = f["foot_size"]

    def thick(radius):
        return max(radius * size, voxel * 1.05)

    flat = Vector((0, 0, 1))
    v.limb(ankle, ar * 0.95, heel, thick(0.036))
    wide = (thick(0.05), thick(0.045), thick(0.031))
    v.limb(heel, thick(0.036), ball + flat * 0.0, wide)
    v.limb(ankle, ar * 0.9, ball + Vector((0, 0.02 * size, 0.006)), thick(0.032))
    # Big toe on the inner side; each next toe is smaller and shorter.
    toes = (
        (-0.028, -0.205, 0.0205),
        (0.001, -0.197, 0.0135),
        (0.022, -0.188, 0.0128),
        (0.041, -0.177, 0.012),
        (0.058, -0.164, 0.0112),
    )
    for offset, reach, radius in toes:
        base = Vector((ball.x + offset * size * 0.75, ball.y, ball.z - 0.012 * size))
        tip = Vector((ball.x + offset * size * 1.12, reach * size, radius * size + 0.001))
        v.limb(base, thick(radius), tip, thick(radius * 0.92))


def head_volumes(v, n, f, marks, voxel):
    head, h = n["head"]
    jaw, jr = n["jaw"]
    brow, chin = marks["brow"], marks["chin"]

    def at(x, y, z):
        return head + Vector((x * h, y * h, z * h))

    def both(center, radii):
        """The points of an ellipsoid and of its mirror image."""
        points = v.points(center, radii)
        return points + [Vector((-q.x, q.y, q.z)) for q in points]

    # The head is one egg: the hull of skull, brow, cheekbones, jaw corners, teeth and chin. A hull has no
    # hollows, so the cheeks run in clean planes from cheekbone to jaw and the brow grows out of the forehead;
    # the sockets and folds are cut into it afterwards.
    chin_center = chin + Vector((0, jr * 0.18, jr * 0.24))
    # The skull is deeper than wide, reaches down to the nape and puts the eyes at half the head's height.
    egg = v.points(at(0, 0.2, 0.27), (h * 0.95, h * 1.2, h * 1.2))
    egg += both(at(0.5, -0.5, -0.2), h * 0.33)  # cheekbone
    egg += both(at(0.55, -0.25, -0.35), h * 0.25)  # the side of the face turns the corner in a curve
    egg += both(at(0.58, -0.1, -0.58), h * 0.17)
    egg += both((jr * 0.75, head.y + 0.05 * h, head.z - 0.8 * h), h * 0.14)  # corner of the jaw, under the ear
    egg += v.points(chin_center, (jr * 0.45, jr * 0.3, jr * 0.3))
    egg += v.points(at(0, -0.62, -0.72), (h * 0.46, h * 0.36, h * 0.3))  # the teeth push the mouth forward
    ridge = math.sqrt(max(f["brow_depth"], 0.0))
    if ridge:  # an arch over each eye, lower between them
        egg += both(brow + Vector((0.42 * h, (0.1 - 0.06 * ridge) * h, -0.02 * h)), h * 0.09 * min(ridge, 1.4))
        egg += v.points(brow + Vector((0, (0.08 - 0.06 * ridge) * h, -0.08 * h)), h * 0.08)
    v.hull(egg)
    # Nose: bridge to tip, wings, and the base running back to the lip.
    v.limb(at(0, -0.9, 0.12), h * 0.085, at(0, -1.16, -0.33), h * 0.115)
    v.limb(at(0, -1.06, -0.38), h * 0.1, at(0.15, -0.95, -0.4), (h * 0.1, h * 0.12, h * 0.09))  # sunk in: no tunnel
    v.limb(at(0, -1.13, -0.38), h * 0.09, at(0, -0.93, -0.47), h * 0.08)
    v.ball(at(0, -0.98, -0.3), (h * 0.1, h * 0.12, h * 0.14))  # fills the pocket behind the tip
    # The lips are two rolls whose seam is the mouth line.
    thin = max(h * 0.045, voxel * 0.65)
    v.limb(at(0, -0.97, -0.67), max(h * 0.09, thin), at(0.32, -0.74, -0.72), thin)
    v.limb(at(0, -0.955, -0.825), max(h * 0.1, thin), at(0.29, -0.74, -0.78), thin)

    size = f["ear_size"]
    if size <= 0:
        return {}
    base = at(0.87, 0.12, -0.1)
    root = (max(h * 0.11, voxel), h * 0.17 * min(size, 1.4) ** 0.5, h * 0.25 * min(size, 1.4))
    if size <= 1.0:
        tip = base + Vector((h * 0.12, 0, 0))
        # Close to the head and behind its widest point, as an ear lies.
        shell = (max(h * 0.09, voxel * 1.2), h * 0.2 * size**0.5, h * 0.36 * size)
        v.ball(base + Vector((h * 0.05, h * 0.05, 0)), shell)
    else:
        extra = size - 1.0
        tip = base + Vector((h * (0.2 + 0.36 * extra), h * 0.12 * extra, h * (0.12 + 0.3 * extra)))
        middle = base.lerp(tip, 0.55) + Vector((0, 0, -h * 0.04))
        thin = max(h * 0.06, voxel * 1.1)
        v.limb(base, root, middle, (thin * 1.3, thin * 1.2, h * 0.17))
        v.limb(middle, (thin * 1.3, thin * 1.2, h * 0.17), tip, thin)
    return {"ear.L": tip, "ear.R": Vector((-tip.x, tip.y, tip.z))}


def magnified(points, low, high):
    """Enlarge everything above the neck (z from low to high) about the body's axis.

    The remesh grid is uniform, so a larger head gets more of it. The scale and the stretch along Z
    grow smoothly through the neck, which keeps the map one-to-one; reduced() is its inverse.
    """
    span = high - low
    t = np.clip((points[:, 2] - low) / span, 0.0, 1.0)
    grown = (HEAD_DETAIL - 1) * (span * (t**3 - t**4 / 2) + np.maximum(points[:, 2] - high, 0.0))
    scale = 1 + (HEAD_DETAIL - 1) * t * t * (3 - 2 * t)
    return np.column_stack((points[:, 0] * scale, points[:, 1] * scale, points[:, 2] + grown))


def reduced(points, low, high):
    span = high - low
    z = points[:, 2]
    top = high + (HEAD_DETAIL - 1) * span / 2  # where the neck's top lands
    lower, upper = np.zeros(len(z)), np.ones(len(z))
    for _ in range(40):  # the height through the neck has no closed-form inverse: bisect
        t = (lower + upper) / 2
        above = low + span * (t + (HEAD_DETAIL - 1) * (t**3 - t**4 / 2)) < z
        lower, upper = np.where(above, t, lower), np.where(above, upper, t)
    t = (lower + upper) / 2
    height = np.where(z >= top, high + (z - top) / HEAD_DETAIL, low + span * t)
    height = np.where(z <= low, z, height)
    scale = 1 + (HEAD_DETAIL - 1) * t * t * (3 - 2 * t)
    return np.column_stack((points[:, 0] / scale, points[:, 1] / scale, height))


def split_through(vertices, faces, low, high):
    """Cut the solids' long edges between low and high, so that magnifying bends them as it should."""
    bm = bmesh.new()
    try:
        made = [bm.verts.new(v) for v in vertices]
        for face in faces:
            bm.faces.new([made[i] for i in face])
        for _ in range(6):
            crossing = [
                e
                for e in bm.edges
                if e.calc_length() > (high - low) / 2
                and min(v.co.z for v in e.verts) < high
                and max(v.co.z for v in e.verts) > low
            ]
            if not crossing:
                break
            bmesh.ops.subdivide_edges(bm, edges=crossing, cuts=1)
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bm.verts.index_update()
        return np.array([v.co[:] for v in bm.verts]), [[v.index for v in f.verts] for f in bm.faces]
    finally:
        bm.free()


def remeshed(vertices, faces, voxel, low, high):
    """Union overlapping solids by voxel remesh, finer above the neck, and return new mesh data."""
    points, faces = split_through(vertices, faces, low, high)
    source = bpy.data.meshes.new("mcp-humanoid-volumes")
    source.from_pydata(magnified(points, low, high).tolist(), [], faces)
    holder = bpy.data.objects.new("mcp-humanoid-volumes", source)
    bpy.context.scene.collection.objects.link(holder)
    try:
        remesh = holder.modifiers.new("Remesh", "REMESH")
        remesh.mode = "VOXEL"
        remesh.voxel_size = voxel
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        return bpy.data.meshes.new_from_object(holder.evaluated_get(depsgraph), depsgraph=depsgraph)
    finally:
        bpy.data.objects.remove(holder)
        bpy.data.meshes.remove(source)


def positions(mesh):
    co = np.empty(len(mesh.vertices) * 3)
    mesh.vertices.foreach_get("co", co)
    return co.reshape(-1, 3)


def largest_part(mesh):
    """Drop slivers the remesh can leave."""
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        seen, parts = set(), []
        for start in bm.verts:
            if start in seen:
                continue
            seen.add(start)
            stack, part = [start], []
            while stack:
                vert = stack.pop()
                part.append(vert)
                for edge in vert.link_edges:
                    other = edge.other_vert(vert)
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)
            parts.append(part)
        if len(parts) > 1:
            parts.sort(key=len, reverse=True)
            bmesh.ops.delete(bm, geom=[vert for part in parts[1:] for vert in part], context="VERTS")
            bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()


def soften(mesh, passes):
    """Relax the remesh's facets and round the creases where solids meet."""
    co = positions(mesh)
    relax(mesh, co, 0.5, passes)
    mesh.vertices.foreach_set("co", co.ravel())
    mesh.update()


def line_distance(px, pz, points):
    """Distance in a plane from every vertex to a polyline."""
    best = np.full(px.shape, np.inf)
    for (ax, az), (bx, bz) in zip(points, points[1:], strict=False):
        dx, dz = bx - ax, bz - az
        t = np.clip(((px - ax) * dx + (pz - az) * dz) / max(dx * dx + dz * dz, 1e-12), 0.0, 1.0)
        best = np.minimum(best, np.hypot(px - ax - t * dx, pz - az - t * dz))
    return best


def edge_ends(mesh):
    """The two vertex indices of every edge, and how many edges meet at each vertex (at least 1)."""
    edges = np.empty(len(mesh.edges) * 2, dtype=np.int32)
    mesh.edges.foreach_get("vertices", edges)
    a, b = edges.reshape(-1, 2).T
    count = len(mesh.vertices)
    return a, b, np.maximum(np.bincount(a, minlength=count) + np.bincount(b, minlength=count), 1)


def averaged(mesh, values, iterations):
    """Blend a value per vertex with its neighbours' mean, iterations times."""
    a, b, degree = edge_ends(mesh)
    values = np.array(values, dtype=float)
    for _ in range(iterations):
        total = np.bincount(a, values[b], len(values)) + np.bincount(b, values[a], len(values))
        values = (values + total / degree) / 2
    return values


def relax(mesh, co, weight, passes):
    """Move vertices toward their neighbours' average, as far as each one's weight says."""
    a, b, degree = edge_ends(mesh)
    for _ in range(passes):
        for axis in range(3):
            total = np.bincount(a, co[b, axis], len(co)) + np.bincount(b, co[a, axis], len(co))
            co[:, axis] += weight * (total / degree - co[:, axis])


def ramp(values):
    t = np.clip(values, 0.0, 1.0)
    return t * t * (3 - 2 * t)


def dome(across, up):
    """A smooth bump: 1 at the centre, 0 from distance 1 outward."""
    return np.clip(1.0 - across * across - up * up, 0.0, 1.0) ** 2


def muscle_grooves(x, z, normals, n, muscle):
    """Depth of the lines between chest, abdomen and back muscles, per vertex."""
    depth = np.zeros(len(x))
    chest, upper, spine, pelvis = (n[key][0] for key in ("chest", "upper_chest", "spine", "pelvis"))
    wide, waist = n["chest"][1], n["spine"][1]
    unit = wide / 0.145
    cut = unit * muscle

    def groove(points, width, amount, weight):
        t = np.clip(line_distance(x, z, points) / (width * unit), 0.0, 1.0)
        np.maximum(depth, weight * amount * cut * (1 - t * t * (3 - 2 * t)), out=depth)

    front = ramp((-normals[:, 1] - 0.2) / 0.5) * ramp((wide * 1.0 - x) / (wide * 0.2))
    back = ramp((normals[:, 1] - 0.2) / 0.5) * ramp((wide * 1.0 - x) / (wide * 0.2))
    pec_z = chest.z + (upper.z - chest.z) * 0.45
    lower = pec_z - wide * 0.3
    # Lower and outer edge of the pectorals and the line between them.
    groove(
        [
            (0.0, lower + 0.012),
            (wide * 0.24, lower - 0.008),
            (wide * 0.56, lower - 0.01),
            (wide * 0.78, lower + 0.018),
            (wide * 0.86, pec_z - wide * 0.08),
        ],
        0.036,
        0.0042,
        front,
    )
    groove([(0.0, upper.z - 0.015), (0.0, lower)], 0.024, 0.0036, front)
    # Abdomen: centre line, three cross lines and the outer edge.
    top, bottom = lower - 0.014, max(pelvis.z + 0.01, spine.z - (chest.z - spine.z) * 0.5)
    half = waist * 0.6
    groove([(0.0, top), (0.0, bottom)], 0.024, 0.0042, front)
    rows = [top - (top - bottom) * k for k in (0.2, 0.43, 0.66)]
    for row in rows:
        groove([(0.0, row), (half * 0.55, row + 0.006), (half, row - 0.006)], 0.024, 0.0034, front)
    groove(
        [(half * 0.8, top), (half * 1.08, rows[1]), (half * 0.95, rows[2]), (half * 0.62, bottom - 0.01)],
        0.028,
        0.003,
        front,
    )
    groove([(0.0, upper.z + 0.04), (0.0, pelvis.z)], 0.036, 0.0046, back)
    navel = (rows[2] + rows[1]) / 2 - (rows[1] - rows[2]) * 0.55
    groove([(0.0, navel), (0.0, navel - 0.006)], 0.016, 0.007, front)
    return depth


def face_relief(x, y, z, normals, n, marks):
    """How far each vertex of the face sinks into the head (+Y), in head radii, and which vertices are face.

    Sockets, the mouth line and the folds around it. Everything is a sum of
    smooth bumps and grooves in the frontal plane, so the result is as smooth as the mesh allows.
    """
    head, h = n["head"]
    u, w = x / h, (z - head.z) / h
    face = ramp((-normals[:, 1] - 0.1) / 0.4) * ((u < 0.9) & (y < head.y - h * 0.3)) * ramp((0.5 - w) / 0.12)

    def groove(points, width, amount):
        return amount * (1 - ramp(line_distance(u, w, points) / width))

    eye_u, eye_w = marks["eye.L"].x / h, (marks["eye.L"].z - head.z) / h
    depth = 0.1 * dome((u - eye_u - 0.02) / 0.34, (w - eye_w - 0.03) / 0.24)
    mouth = -0.745
    depth += groove([(0.0, mouth + 0.006), (0.18, mouth), (0.34, mouth - 0.025)], 0.07, 0.05) * ramp((0.38 - u) / 0.12)
    depth += groove([(0.2, -0.4), (0.36, -0.62), (0.42, -0.82)], 0.1, 0.016)
    depth += groove([(0.0, -0.95), (0.16, -0.94)], 0.1, 0.028)
    depth += groove([(0.0, -0.5), (0.0, -0.62)], 0.05, 0.014)
    return depth, face


def open_eyes(co, n, marks, voxel):
    """Shape the lids around each eyeball and open them: an almond in which the eyeball's surface shows.

    Skin inside the almond lies just behind a sphere of the eyeball's radius, the rim just before it and all
    other skin clear of it, so that sphere (face-parts) shows through the opening only. The corners of the
    opening reach past the eyeball, as on a real eye, and end in shallow pockets.
    """
    centre, radius = marks["eye.L"], EYE_RADIUS * n["head"][1]
    across, up = (np.abs(co[:, 0]) - centre.x) / radius, (co[:, 2] - centre.z) / radius
    near = (np.abs(across) < 1.6) & (np.abs(up) < 1.4) & (co[:, 1] < centre.y)
    # The outer corner sits a little higher than the inner one.
    span = np.clip(1.0 - (across / EYE_OPENING) ** 2, 0.0, 1.0) ** 0.75
    # The upper lid covers the top of the iris and the lower one meets its bottom, as in a relaxed eye.
    top, bottom = 0.07 * across + 0.34 * span, 0.07 * across - 0.38 * span
    inside = np.minimum(top - up, up - bottom)
    # Vertices beside the rim slide onto it, so the opening has a clean edge on any grid.
    band = 0.5 * voxel / HEAD_DETAIL / radius
    rim = near & (np.abs(inside) < band) & (np.abs(across) < EYE_OPENING)
    up = np.where(rim, np.where(top - up < up - bottom, top, bottom), up)

    def sphere(scale, floor):
        return centre.y - radius * scale * np.sqrt(np.maximum(1.0 - (across**2 + up**2) / scale**2, floor**2))

    ball = sphere(1.0, 0.45)
    depth = np.where(rim, ball - 0.03 * radius, np.where(inside > 0, ball + 0.08 * radius, co[:, 1]))
    # Lids stay clear of the eyeball, with room for a lid shell between them.
    co[:, 1] = np.where(near, np.where(rim | (inside > 0), depth, np.minimum(depth, sphere(1.14, 0.0))), co[:, 1])
    co[:, 2] = np.where(rim, centre.z + up * radius, co[:, 2])


def carve_definition(mesh, n, marks, f, muscle, voxel):
    """Cut muscle, face and ear relief into the remeshed surface; mirrored because it uses |x|."""
    co = positions(mesh)
    normals = np.array([v.normal[:] for v in mesh.vertices])
    x, y, z = np.abs(co[:, 0]), co[:, 1], co[:, 2]
    depth = np.zeros(len(co))
    if muscle > 0:
        # Blurring turns the cut lines into the soft valleys between muscles.
        depth = averaged(mesh, muscle_grooves(x, z, normals, n, muscle), 3)

    head, h = n["head"]
    if 0 < f["ear_size"] <= 1:
        # The hollow of a round ear, seen from the side.
        bowl = np.hypot((y - head.y - 0.16 * h) / (0.12 * h), (z - head.z + 0.09 * h) / (0.24 * h))
        outer = ramp((normals[:, 0] * np.sign(co[:, 0]) - 0.4) / 0.4) * (x > h * 0.93)
        np.maximum(depth, outer * 0.09 * h * ramp((1.0 - bowl) * 1.5), out=depth)
    if f["ear_size"] > 1:
        ear = marks["ear.L"]
        root = Vector((head.x + 1.03 * h, head.z - 0.04 * h))
        side = ramp((-normals[:, 1] - 0.3) / 0.4) * ramp((x - h * 1.1) / (h * 0.1))
        along = [(root.x, root.y), (root.x + (abs(ear.x) - root.x) * 0.55, root.y + (ear.z - root.y) * 0.55)]
        t = np.clip(line_distance(x, z, along) / (0.14 * h), 0.0, 1.0)
        np.maximum(depth, side * 0.07 * h * (1 - t * t * (3 - 2 * t)), out=depth)
    co -= normals * depth[:, None]

    relief, face = face_relief(x, y, z, normals, n, marks)
    co[:, 1] += face * relief * h
    # Nostrils: dents in the underside of the nose.
    under = ramp((-normals[:, 2] - 0.35) / 0.4) * (np.abs(z - head.z + 0.47 * h) < 0.12 * h)
    co[:, 2] += under * 0.05 * h * dome((x - 0.085 * h) / (0.075 * h), (y - head.y + 1.04 * h) / (0.1 * h))
    # The lips are close to the grid size, so their seam comes out ragged: relax more around it.
    lips = ramp(2.0 - 2.0 * np.hypot(x / (0.5 * h), (z - head.z + 0.745 * h) / (0.16 * h)))
    # So is the crease where the neck meets the shoulders, which the coarser body grid leaves stepped.
    neck, column = n["neck"]
    collar = ramp(1.0 - np.abs(z - neck.z + 0.04) / 0.04) * ramp((column * 2.4 - x) / column)
    relax(mesh, co, np.maximum(face * (0.3 + 0.4 * lips), collar * 0.6), 3)
    open_eyes(co, n, marks, voxel)
    # Where the lips are, for a material to colour them: the upper lip is thinner and both taper to the corners.
    u, w = x / h, (z - head.z) / h + 0.745
    reach = np.clip(1.0 - (u / 0.34) ** 2, 0.0, 1.0)
    red = face * ramp(reach * 3) * ramp((0.068 * reach + 0.012 - w) / 0.02) * ramp((w + 0.09 * reach + 0.012) / 0.02)
    mesh.attributes.new("lips", "FLOAT", "POINT").data.foreach_set("value", red)
    mesh.vertices.foreach_set("co", co.ravel())
    mesh.update()


def loops_in(mesh):
    """Handles in a closed single-part surface: parts that welded to each other leave one each."""
    return (2 - (len(mesh.vertices) - len(mesh.edges) + len(mesh.polygons))) // 2


def anatomical_mesh(nodes, f, detail, muscle):
    """Build the dense body in the joint graph's own units; return it with the ear landmarks.

    Whether two nearly touching surfaces weld depends on where the voxel grid falls, so a welded
    result is rebuilt on slightly different grids and the one with the fewest loops is kept.
    """
    best = None
    for factor in RETRIES:
        mesh, ears = build_volumes(nodes, f, detail, muscle, VOXEL[detail] * factor)
        if best is None or loops_in(mesh) < loops_in(best[0]):
            if best is not None:
                bpy.data.meshes.remove(best[0])
            best = mesh, ears
        else:
            bpy.data.meshes.remove(mesh)
        if not loops_in(best[0]):
            break
    return best


def build_volumes(nodes, f, detail, muscle, voxel):
    whole = mirrored(nodes)
    marks = landmarks_from(whole, f)
    v = Volumes()
    torso_volumes(v, whole, f, muscle, voxel)
    arm_volumes(v, whole, muscle)
    fingers = hand_volumes(v, whole, f, voxel)
    leg_volumes(v, whole, muscle, voxel)
    foot_volumes(v, whole, f, voxel)
    ears = head_volumes(v, whole, f, marks, voxel)
    marks.update(ears)
    # Centre solids cross X = 0 and side solids lie on +X; symmetrize keeps that half and mirrors it.
    low, high = whole["neck"][0].z, whole["neck_top"][0].z
    mesh = remeshed(v.vertices, v.faces, voxel, low, high)
    try:
        largest_part(mesh)
        soften(mesh, SOFTEN[detail])
        mesh.vertices.foreach_set("co", reduced(positions(mesh), low, high).ravel())
        symmetrize(mesh)
        carve_definition(mesh, whole, marks, f, muscle, voxel)
    except Exception:
        bpy.data.meshes.remove(mesh)
        raise
    return mesh, {**ears, **fingers}  # landmarks that only the dense body has


def segment_distance(point, a, b):
    ab = b - a
    t = 0.0 if ab.length_squared == 0 else max(0.0, min(1.0, (point - a).dot(ab) / ab.length_squared))
    return (point - (a + ab * t)).length


def segment_distances(points, a, b):
    """Distance from every row of points to the segment from a to b."""
    a, b = np.array(a, dtype=float), np.array(b, dtype=float)
    ab = b - a
    length = float(ab @ ab)
    t = np.clip((points - a) @ ab / length, 0.0, 1.0) if length else np.zeros(len(points))
    return np.linalg.norm(points - a - t[:, None] * ab, axis=1)


def mirrored(nodes):
    """Add the right-side copy of every left-side node."""
    result = dict(nodes)
    for name, (position, radius) in nodes.items():
        if name.endswith(".L"):
            result[name[:-2] + ".R"] = (Vector((-position.x, position.y, position.z)), radius)
    return result


def region_parts(nodes, f):
    """Each region is a list of segments (or one point) whose nearest vertices it owns."""
    parts = {
        "head": [("jaw", "head"), ("head", "crown"), ("crown", "crown_top")],
        "neck": [("neck", "neck_top")],
        "chest": [("spine", "chest"), ("chest", "upper_chest"), ("upper_chest", "neck")],
        "belly": [("pelvis", "spine")],
        "hips": [("pelvis", "pelvis")],
    }
    for side in ("L", "R"):
        parts.update(
            {
                f"shoulder.{side}": [(f"clavicle.{side}", f"shoulder.{side}"), ("upper_chest", f"clavicle.{side}")],
                f"upper_arm.{side}": [(f"shoulder.{side}", f"elbow.{side}")],
                f"forearm.{side}": [(f"elbow.{side}", f"wrist.{side}")],
                f"hand.{side}": [
                    (a, b)
                    for a, b in (
                        (f"wrist.{side}", f"palm.{side}"),
                        (f"palm.{side}", f"thumb.{side}"),
                        (f"thumb.{side}", f"thumb_tip.{side}"),
                        (f"palm.{side}", f"fingers_tip.{side}"),
                    )
                ],
                f"thigh.{side}": [(f"hip.{side}", f"knee.{side}"), ("pelvis", f"hip.{side}")],
                f"shin.{side}": [(f"knee.{side}", f"ankle.{side}")],
                f"foot.{side}": [
                    (f"ankle.{side}", f"heel.{side}"),
                    (f"ankle.{side}", f"ball.{side}"),
                    (f"ball.{side}", f"toe.{side}"),
                ],
            }
        )
    return parts


def landmarks_from(nodes, f):
    marks = {name: position.copy() for name, (position, _radius) in nodes.items()}
    head_position, head_radius = nodes["head"]
    jaw_position, jaw_radius = nodes["jaw"]
    marks["brow"] = head_position + Vector((0, -head_radius * 0.95, head_radius * 0.3))
    marks["chin"] = jaw_position + Vector((0, -jaw_radius * 0.95, -jaw_radius * 0.45))
    for side, sign in (("L", 1), ("R", -1)):
        marks[f"eye.{side}"] = head_position + Vector(
            (sign * head_radius * 0.39, -head_radius * 0.64, head_radius * 0.05)
        )
    marks["sole"] = Vector((0, 0, 0))
    return marks


def push(mesh, center, radius, offset):
    """Move vertices near center by offset with a smooth falloff."""
    for vertex in mesh.vertices:
        distance = (vertex.co - center).length
        if distance < radius:
            t = distance / radius
            vertex.co += offset * (1 - t * t * (3 - 2 * t))


def shape_features(mesh, nodes, f):
    """Push the brow ridge forward and the ears out of the head; return their landmarks."""
    head, radius = nodes["head"]
    marks = {}
    if f["brow_depth"] > 0:
        brow = head + Vector((0, -radius * 0.92, radius * 0.32))
        push(mesh, brow, radius * 0.5, Vector((0, -0.07 * radius * f["brow_depth"], 0)))
    if f["ear_size"] > 0:
        size = f["ear_size"]
        point = max(0.0, size - 1.0)  # larger ears also sweep up and back
        for side, sign in (("L", 1), ("R", -1)):
            center = head + Vector((sign * radius * 0.97, radius * 0.08, -radius * 0.05))
            offset = Vector((sign * 0.2 * radius * size, 0.12 * radius * point, 0.22 * radius * point))
            push(mesh, center, radius * (0.3 + 0.05 * min(size, 2.0)), offset)
            marks[f"ear.{side}"] = center + offset
    return marks


def smooth_weights(mesh, weights, iterations):
    neighbours = [[] for _ in mesh.vertices]
    for edge in mesh.edges:
        a, b = edge.vertices
        neighbours[a].append(b)
        neighbours[b].append(a)
    for _ in range(iterations):
        weights = [
            (weights[i] + sum(weights[j] for j in near) / len(near)) / 2 if near else weights[i]
            for i, near in enumerate(neighbours)
        ]
    return weights


def add_regions(obj, nodes, f, smoothing, smoother=None):
    """Weight the region groups. Whole arrays at a time: scripts run traced, which makes Python loops slow."""
    mesh = obj.data
    co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3).astype(float)
    parts = region_parts(nodes, f)
    scores = np.stack([part_scores(co, nodes, segments) for segments in parts.values()])
    owners = np.argmin(scores, axis=0)  # the first listed region wins a tie
    groups = []
    for index, region in enumerate(parts):
        owned = (owners == index).astype(float)
        if not owned.any():  # neighbours can outbid a short or buried part; every listed region must work
            owned = nearest_to(scores[index])
        weights = (smoother or smooth_weights)(mesh, owned.tolist(), smoothing)
        add_group(obj, f"region.{region}", weights)
        groups.append(f"region.{region}")

    # Point regions with a smooth radial falloff, for features that no segment owns.
    head_position, head_radius = nodes["head"]
    jaw_position, jaw_radius = nodes["jaw"]
    spots = {
        "jaw": (jaw_position + Vector((0, -jaw_radius * 0.55, -jaw_radius * 0.25)), jaw_radius * 1.15),
        "brow": (head_position + Vector((0, -head_radius * 0.8, head_radius * 0.3)), head_radius * 0.55),
    }
    for joint in ("shoulder", "elbow", "wrist", "hip", "knee", "ankle"):
        for side in ("L", "R"):
            position, radius = nodes[f"{joint}.{side}"]
            spots[f"{joint}_joint.{side}"] = (position, radius * 1.9)
    for region, (center, radius) in spots.items():
        t = np.minimum(1.0, np.linalg.norm(co - np.array(center, dtype=float), axis=1) / radius)
        add_group(obj, f"region.{region}", (1 - t * t * (3 - 2 * t)).tolist())
        groups.append(f"region.{region}")
    return groups


def part_scores(points, nodes, segments):
    """Distance from each point to a part, in units of the part's radius."""
    best = np.full(len(points), np.inf)
    for a, b in segments:
        if a in nodes and b in nodes:
            radius = (nodes[a][1] + nodes[b][1]) / 2
            np.minimum(best, segment_distances(points, nodes[a][0], nodes[b][0]) / max(radius, 1e-6), out=best)
    return best


def nearest_to(scores):
    """Weight the twentieth of the surface closest to a part. Mirrored vertices score alike."""
    limit = np.sort(scores)[len(scores) // 20] * (1 + 1e-5)
    return (scores <= limit).astype(float)


def add_group(obj, name, weights):
    group = obj.vertex_groups.new(name=name)
    values = np.array(weights)
    chosen = np.flatnonzero(values > 1e-3)
    for index, weight in zip(chosen.tolist(), np.minimum(values[chosen], 1.0).tolist(), strict=True):
        group.add([index], weight, "REPLACE")


def smart_uv(obj):
    """Return True when Smart UV Project ran; False when the operator cannot run in this context."""
    view_layer = bpy.context.view_layer
    previous_active = view_layer.objects.active
    previous_selection = [o for o in view_layer.objects if o.select_get()]
    try:
        for other in previous_selection:
            other.select_set(False)
        obj.select_set(True)
        view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.01)
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")
        return True
    except RuntimeError:
        return False
    finally:
        obj.select_set(False)
        for other in previous_selection:
            if other.name in view_layer.objects:
                other.select_set(True)
        view_layer.objects.active = previous_active


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    if not low <= value <= high:
        raise ValueError(f"{label} must be between {low} and {high}")
    return float(value)


def humanoid(params):
    name = params.get("name") or "Humanoid"
    preset = params.get("preset", "neutral")
    if preset not in PRESETS:
        raise ValueError(f"preset must be one of {', '.join(PRESETS)}")
    height = number(params.get("height", 1.8), "height", 0.3, 5.0)
    pose = params.get("pose", "a_pose")
    if pose not in ARM_ANGLES:
        raise ValueError(f"pose must be one of {', '.join(ARM_ANGLES)}")
    detail = params.get("detail", "medium")
    if detail not in DETAIL:
        raise ValueError(f"detail must be one of {', '.join(DETAIL)}")
    body = params.get("body", "blockout")
    if body not in BODIES:
        raise ValueError(f"body must be one of {', '.join(BODIES)}")
    muscle = number(params.get("muscle", 1.0), "muscle", 0.0, 2.0)
    location = params.get("location", [0, 0, 0])
    if len(location) != 3 or not all(math.isfinite(v) and abs(v) <= 1e6 for v in location):
        raise ValueError("location must be three finite numbers")
    supplied = params.get("proportions") or {}
    unknown = sorted(set(supplied) - set(FACTORS))
    if unknown:
        raise ValueError(f"Unknown proportions: {', '.join(unknown)}. Choose from {', '.join(FACTORS)}")
    factors = {key: 1.0 for key in FACTORS}
    factors.update(PRESETS[preset])
    for key, value in supplied.items():
        feature = key in FEATURES
        given = (0.0, 3.0) if feature else (0.5, 2.0)
        base = factors[key]
        factors[key] = round(base * number(value, f"proportions.{key}", *given), 4)
        low, high = (0.0, 3.0) if feature else (0.35, 2.5)
        if not low <= factors[key] <= high:
            least = max(given[0], math.ceil(low / base * 100) / 100)
            most = min(given[1], math.floor(high / base * 100) / 100)
            raise ValueError(
                f"proportions.{key} {value} times the {preset} preset's {base} is {factors[key]}, outside {low} to "
                f"{high} for the product. With preset {preset} give {least} to {most}"
            )

    between, levels = DETAIL[detail]
    nodes, edges, aspect = build_graph(factors, pose)
    dense = body == "anatomical"
    ears = {}
    if dense:
        mesh, ears = anatomical_mesh(nodes, factors, detail, muscle)
    else:
        mesh = skin_mesh(nodes, edges, aspect, between, levels)
    try:
        if not dense:
            symmetrize(mesh)
        low = min(v.co.z for v in mesh.vertices)
        top = max(v.co.z for v in mesh.vertices)
        scale = height / (top - low)
        for vertex in mesh.vertices:
            vertex.co = Vector((vertex.co.x * scale, vertex.co.y * scale, (vertex.co.z - low) * scale))
        scaled_nodes = {
            key: ((position - Vector((0, 0, low))) * scale, radius * scale)
            for key, (position, radius) in mirrored(nodes).items()
        }
        if dense:  # ears and brow are solids of the anatomical body, not pushed out of it
            features = {key: (value - Vector((0, 0, low))) * scale for key, value in ears.items()}
        else:
            features = shape_features(mesh, scaled_nodes, factors)
        mesh.update()
        closed, outward = closed_outward(mesh)
        if not closed or not outward:
            raise ValueError("These proportions make a surface that is not closed; use values nearer 1")
    except Exception:
        bpy.data.meshes.remove(mesh)
        raise
    mesh.name = name
    for polygon in mesh.polygons:
        polygon.use_smooth = True
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)

    if dense:
        passes = max(4, round((REGION_BLEND / (VOXEL[detail] * scale)) ** 2 * (scale * scale)))
        regions = add_regions(obj, scaled_nodes, factors, min(passes, 120), averaged)
    else:
        regions = add_regions(obj, scaled_nodes, factors, min(MAX_REGION_SMOOTHING, between + levels))
    marks = landmarks_from(scaled_nodes, factors)
    marks.update(features)
    obj["humanoid_landmarks"] = {key: [round(c, 5) for c in value] for key, value in sorted(marks.items())}
    obj["humanoid_radii"] = {key: round(radius, 5) for key, (_p, radius) in sorted(scaled_nodes.items())}
    obj["humanoid_proportions"] = dict(factors, height=height, preset=preset, pose=pose, body=body)

    notes = []
    if dense:
        loops = loops_in(mesh)
        if loops:
            notes.append(
                f"Parts of the body touch and fused, leaving {loops} loops in the surface: use a_pose or t_pose, "
                "a wider stance or proportions nearer 1"
            )
    uv = False
    if params.get("uv", True):
        uv = smart_uv(obj)
        if not uv:
            notes.append("Smart UV Project could not run here; use the uv-unwrap recipe")
    error = symmetry_error(mesh)
    return {
        "name": obj.name,
        "body": body,
        "preset": preset,
        "height": round(max(v.co.z for v in mesh.vertices), 5),
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "closed": closed,
        "symmetric": error < 1e-4 * height,
        "symmetry_error": round(error, 7),
        "uv": mesh.uv_layers.active.name if uv and mesh.uv_layers.active else None,
        "landmarks": sorted(marks),
        "regions": regions,
        "proportions": factors,
        "notes": notes,
    }


try:
    __result__ = humanoid(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
