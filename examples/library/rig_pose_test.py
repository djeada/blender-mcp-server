"""Pose a humanoid rig through test poses and measure how the skinned mesh deforms.

Args:
    armature (str): Armature with humanoid bone names (as made by humanoid-rig).
    mesh (str): Mesh deformed by it.
    poses (list[str]): Any of shoulders_raise, arms_forward, elbows_bend, wrists_twist, hips_flex,
        knees_bend, squat, spine_twist, head_turn. Default: all
    amplitude (float): Multiplies every angle, 0.1 to 1.5. Default: 1
    keyframes (bool): Keep the poses as an action, one pose every `spacing` frames from
        `frame_start`, with the rest pose first and last. Default: false (the pose is restored)
    frame_start (int): Default: 1
    spacing (int): Frames between poses, 1 to 100. Default: 10

Result:
    armature, mesh, poses (each with name, frame, max_displacement, area_ratio_min, collapsed_faces,
    stretched_edges, folded_faces, volume_ratio and status), worst, action, and notes.

Angles are set by what they do in world space (an elbow bend moves the hand forward), so bone roll
does not matter. Each measure compares the posed mesh with the rest pose: collapsed faces lost
over 75% of their area, stretched edges grew over 60%, folded faces turned against their
neighbours, and volume_ratio is the closed volume after / before. Status is warning when any of
these crosses its threshold; it does not judge the look, so render the poses too.
Bone constraints (IK) are muted while measuring and restored after. Refused over 100000 vertices.
Without keyframes the bones' transforms are restored, also on failure.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bmesh
import bpy
from mathutils import Quaternion, Vector

MAX_VERTICES = 100000
FORWARD, BACK, UP = Vector((0, -1, 0)), Vector((0, 1, 0)), Vector((0, 0, 1))
# pose: [(bone without side, motion of the bone's tail, degrees)]; "twist" turns about the bone itself.
POSES = {
    "shoulders_raise": [("upper_arm", UP, 60)],
    "arms_forward": [("upper_arm", FORWARD, 70)],
    "elbows_bend": [("forearm", FORWARD, 100)],
    "wrists_twist": [("hand", "twist", 70)],
    "hips_flex": [("thigh", FORWARD, 75)],
    "knees_bend": [("shin", BACK, 95)],
    "squat": [("thigh", FORWARD, 90), ("shin", BACK, 110), ("foot", UP, 20), ("spine", FORWARD, 20)],
    "spine_twist": [("spine", "turn", 25), ("chest", "turn", 20)],
    "head_turn": [("head", "turn", 50)],
}


def bones_for(rig, part):
    names = [part] if rig.pose.bones.get(part) else [f"{part}.L", f"{part}.R"]
    found = [rig.pose.bones.get(name) for name in names]
    if not all(found):
        raise ValueError(f"The armature has no bone '{part}' or '{part}.L'/'{part}.R'")
    return found


def rotation(rig, pose_bone, motion, degrees):
    """Quaternion in the bone's local space that moves its tail toward motion, mirrored for .R."""
    bone = pose_bone.bone
    to_world = rig.matrix_world.to_3x3() @ bone.matrix_local.to_3x3()
    direction = (to_world @ Vector((0, 1, 0))).normalized()
    angle = math.radians(degrees)
    if motion == "twist":
        axis = direction
        if pose_bone.name.endswith(".R"):
            angle = -angle
    elif motion == "turn":
        axis = UP
    else:
        axis = direction.cross(motion)
        if axis.length < 1e-6:
            raise ValueError(f"'{pose_bone.name}' already points along the requested motion")
        axis.normalize()
    local = (to_world.inverted() @ axis).normalized()
    return Quaternion(local, angle)


def measure(mesh):
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.normal_update()
        closed = all(edge.is_manifold for edge in bm.edges)
        volume = bm.calc_volume(signed=True) if closed else None
        areas = [face.calc_area() for face in bm.faces]
        lengths = [edge.calc_length() for edge in bm.edges]
        folded = set()
        for face in bm.faces:
            near = {other for edge in face.edges for other in edge.link_faces if other is not face}
            if near:
                average = sum((other.normal for other in near), Vector())
                if average.length > 1e-9 and face.normal.dot(average) < 0:
                    folded.add(face.index)
        positions = [vertex.co.copy() for vertex in bm.verts]
        return {"areas": areas, "lengths": lengths, "folded": folded, "volume": volume, "positions": positions}
    finally:
        bm.free()


def evaluated(obj):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    depsgraph.update()
    owner = obj.evaluated_get(depsgraph)
    mesh = owner.to_mesh()
    try:
        return measure(mesh)
    finally:
        owner.to_mesh_clear()


def compare(rest, posed):
    ratios = [p / r for r, p in zip(rest["areas"], posed["areas"], strict=True) if r > 1e-12]
    stretched = sum(1 for r, p in zip(rest["lengths"], posed["lengths"], strict=True) if r > 1e-9 and p / r > 1.6)
    collapsed = sum(1 for ratio in ratios if ratio < 0.25)
    folded = len(posed["folded"] - rest["folded"])
    volume_ratio = None
    if rest["volume"] and posed["volume"] is not None:
        volume_ratio = round(posed["volume"] / rest["volume"], 4)
    displacement = max(
        ((p - r).length for r, p in zip(rest["positions"], posed["positions"], strict=True)), default=0.0
    )
    flagged = collapsed or stretched or folded or (volume_ratio is not None and not 0.85 <= volume_ratio <= 1.15)
    return {
        "max_displacement": round(displacement, 5),
        "area_ratio_min": round(min(ratios), 4) if ratios else None,
        "collapsed_faces": collapsed,
        "stretched_edges": stretched,
        "folded_faces": folded,
        "volume_ratio": volume_ratio,
        "status": "warning" if flagged else "ok",
    }


def pose_test(params):
    rig = bpy.data.objects.get(params["armature"])
    if rig is None or rig.type != "ARMATURE":
        raise ValueError(f"'{params['armature']}' is not an armature")
    obj = bpy.data.objects.get(params["mesh"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['mesh']}' is not a mesh object")
    if not any(m.type == "ARMATURE" and m.object == rig for m in obj.modifiers):
        raise ValueError(f"'{obj.name}' has no Armature modifier using '{rig.name}'")
    if len(obj.data.vertices) > MAX_VERTICES:
        raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
    if rig.mode != "OBJECT" or obj.mode != "OBJECT":
        raise ValueError("Both objects must be in Object Mode")
    names = params.get("poses") or list(POSES)
    unknown = [name for name in names if name not in POSES]
    if unknown:
        raise ValueError(f"Unknown poses: {', '.join(unknown)}. Choose from {', '.join(POSES)}")
    if len(set(names)) != len(names):
        raise ValueError("poses must not repeat")
    amplitude = params.get("amplitude", 1.0)
    if not isinstance(amplitude, (int, float)) or not 0.1 <= amplitude <= 1.5:
        raise ValueError("amplitude must be between 0.1 and 1.5")
    keyframes = bool(params.get("keyframes", False))
    start, spacing = params.get("frame_start", 1), params.get("spacing", 10)
    if not isinstance(start, int) or not isinstance(spacing, int) or not 1 <= spacing <= 100:
        raise ValueError("frame_start must be an integer and spacing 1 to 100")
    plans = {
        name: [
            (pb, rotation(rig, pb, motion, degrees * amplitude))
            for part, motion, degrees in POSES[name]
            for pb in bones_for(rig, part)
        ]
        for name in names
    }

    saved = {
        pb.name: (
            pb.rotation_mode,
            pb.rotation_quaternion.copy(),
            pb.rotation_euler.copy(),
            pb.location.copy(),
            pb.scale.copy(),
        )
        for pb in rig.pose.bones
    }
    constraints = [(c, c.mute) for pb in rig.pose.bones for c in pb.constraints]
    position = rig.data.pose_position
    had_animation = rig.animation_data is not None and rig.animation_data.action is not None
    if keyframes and had_animation:
        raise ValueError(f"'{rig.name}' already has an action; keyframes would change it")

    def rest_pose():
        for pb in rig.pose.bones:
            pb.rotation_mode = "QUATERNION"
            pb.rotation_quaternion = Quaternion()
            pb.location = Vector()
            pb.scale = Vector((1, 1, 1))

    results = []
    action = None
    try:
        rig.data.pose_position = "POSE"
        for constraint, _muted in constraints:
            constraint.mute = True  # IK would override the test rotations
        rest_pose()
        rest = evaluated(obj)
        if keyframes:
            for pb in rig.pose.bones:
                pb.keyframe_insert("rotation_quaternion", frame=start)
        for number, name in enumerate(names, 1):
            rest_pose()
            for pb, quaternion in plans[name]:
                pb.rotation_quaternion = quaternion
            entry = {"name": name, "frame": start + number * spacing if keyframes else None}
            entry.update(compare(rest, evaluated(obj)))
            results.append(entry)
            if keyframes:
                for pb in rig.pose.bones:
                    pb.keyframe_insert("rotation_quaternion", frame=start + number * spacing)
        if keyframes:
            rest_pose()
            for pb in rig.pose.bones:
                pb.keyframe_insert("rotation_quaternion", frame=start + (len(names) + 1) * spacing)
            action = rig.animation_data.action
            action.name = f"{rig.name}_PoseTest"
    except Exception:
        if keyframes and rig.animation_data and rig.animation_data.action and not had_animation:
            stale = rig.animation_data.action
            rig.animation_data.action = None
            bpy.data.actions.remove(stale)
        raise
    finally:
        rig.data.pose_position = position
        for constraint, muted in constraints:
            constraint.mute = muted
        if not keyframes or action is None:
            for pb in rig.pose.bones:
                mode, quaternion, euler, location, scale = saved[pb.name]
                pb.rotation_mode = mode
                pb.rotation_quaternion, pb.rotation_euler = quaternion, euler
                pb.location, pb.scale = location, scale
    return {
        "armature": rig.name,
        "mesh": obj.name,
        "poses": results,
        "worst": "warning" if any(r["status"] == "warning" for r in results) else "ok",
        "action": action.name if action else None,
        "notes": ["Thresholds flag likely problems; render the poses to judge them"]
        + (
            ["Bone constraints such as IK were muted while measuring and override the action on playback"]
            if constraints and keyframes
            else []
        ),
    }


try:
    __result__ = pose_test(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
