"""Build an original, procedural humanoid base mesh with named landmarks and region groups.

Args:
    name (str): Object name. Default: Humanoid
    preset (str): neutral, stylized, heroic, stocky, slender or brute. Default: neutral
    height (float): Height from sole to crown in meters, 0.3 to 5. Default: 1.8
    proportions (dict): Factors from 0.5 to 2 that multiply the preset's: head_size, neck_length,
        shoulder_width, chest, belly, hip_width, torso_length, arm_length, leg_length, limb_thickness,
        hand_size, foot_size and jaw_width; brow_depth and ear_size take 0 to 3, where 0 removes the
        feature. These ranges apply to the value you give. The product with the preset's factor must
        also stay within 0.35 to 2.5 (0 to 3 for features): brute has brow_depth 1.8, so it accepts at
        most 1.66.
    pose (str): a_pose (arms 45 degrees down) or t_pose. Default: a_pose
    detail (str): low, medium or high; more edge loops and subdivision. Default: medium
    location (list[float]): Where the point between the feet goes. Default: [0, 0, 0]
    uv (bool): Add a UV map by Smart UV Project; needs the operator to run here. Default: true

Result:
    name, preset, height, vertices, faces, closed, symmetric, symmetry_error, uv, landmarks (names),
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
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy
from mathutils import Vector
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
    shoulder = Vector((max(0.17 * f["shoulder_width"], clavicle_x + clavicle_radius), 0.01, shoulder_z - 0.02))
    node("clavicle.L", (clavicle_x, 0.01, shoulder_z - 0.015), clavicle_radius)
    node("shoulder.L", shoulder, 0.058 * limb)
    angle = math.radians(45 if pose == "a_pose" else 0)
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
    node("hip.L", (hip_x, 0.0, hip_z), 0.085 * limb)
    node("knee.L", (hip_x * 1.05, -0.005, knee_z), 0.052 * limb)
    node("ankle.L", (hip_x * 1.1, 0.01, ankle_z), 0.037 * limb)
    foot = f["foot_size"]
    node("heel.L", (hip_x * 1.1, 0.03 * foot, 0.035), 0.033 * foot)
    node("ball.L", (hip_x * 1.12, -0.12 * foot, 0.035), 0.036 * foot)
    node("toe.L", (hip_x * 1.12, -0.19 * foot, 0.03), 0.028 * foot)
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


def segment_distance(point, a, b):
    ab = b - a
    t = 0.0 if ab.length_squared == 0 else max(0.0, min(1.0, (point - a).dot(ab) / ab.length_squared))
    return (point - (a + ab * t)).length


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
            (sign * head_radius * 0.38, -head_radius * 0.88, head_radius * 0.05)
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


def add_regions(obj, nodes, f, smoothing):
    mesh = obj.data
    parts = region_parts(nodes, f)
    owners = []
    for vertex in mesh.vertices:
        best, best_score = None, math.inf
        for region, segments in parts.items():
            for a, b in segments:
                if a not in nodes or b not in nodes:
                    continue
                radius = (nodes[a][1] + nodes[b][1]) / 2
                score = segment_distance(vertex.co, nodes[a][0], nodes[b][0]) / max(radius, 1e-6)
                if score < best_score:
                    best, best_score = region, score
        owners.append(best)
    groups = []
    for region in parts:
        owned = [1.0 if owner == region else 0.0 for owner in owners]
        if not any(owned):  # neighbours can outbid a short or buried part; every listed region must work
            owned = nearest_to(mesh, nodes, parts[region])
        weights = smooth_weights(mesh, owned, smoothing)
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
        weights = []
        for vertex in mesh.vertices:
            t = min(1.0, (vertex.co - center).length / radius)
            weights.append(1 - t * t * (3 - 2 * t))
        add_group(obj, f"region.{region}", weights)
        groups.append(f"region.{region}")
    return groups


def nearest_to(mesh, nodes, segments):
    """Weight the twentieth of the surface closest to a part. Mirrored vertices score alike."""
    scores = []
    for vertex in mesh.vertices:
        scores.append(
            min(
                segment_distance(vertex.co, nodes[a][0], nodes[b][0]) / max((nodes[a][1] + nodes[b][1]) / 2, 1e-6)
                for a, b in segments
            )
        )
    limit = sorted(scores)[len(scores) // 20] * (1 + 1e-5)
    return [1.0 if score <= limit else 0.0 for score in scores]


def add_group(obj, name, weights):
    group = obj.vertex_groups.new(name=name)
    for index, weight in enumerate(weights):
        if weight > 1e-3:
            group.add([index], min(1.0, weight), "REPLACE")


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
    if pose not in ("a_pose", "t_pose"):
        raise ValueError("pose must be a_pose or t_pose")
    detail = params.get("detail", "medium")
    if detail not in DETAIL:
        raise ValueError(f"detail must be one of {', '.join(DETAIL)}")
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
    mesh = skin_mesh(nodes, edges, aspect, between, levels)
    try:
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

    regions = add_regions(obj, scaled_nodes, factors, min(MAX_REGION_SMOOTHING, between + levels))
    marks = landmarks_from(scaled_nodes, factors)
    marks.update(features)
    obj["humanoid_landmarks"] = {key: [round(c, 5) for c in value] for key, value in sorted(marks.items())}
    obj["humanoid_radii"] = {key: round(radius, 5) for key, (_p, radius) in sorted(scaled_nodes.items())}
    obj["humanoid_proportions"] = dict(factors, height=height, preset=preset, pose=pose)

    notes = []
    uv = False
    if params.get("uv", True):
        uv = smart_uv(obj)
        if not uv:
            notes.append("Smart UV Project could not run here; use the uv-unwrap recipe")
    error = symmetry_error(mesh)
    return {
        "name": obj.name,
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
