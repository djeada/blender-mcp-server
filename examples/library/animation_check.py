"""Check an animation clip for what a game notices: a jump where it loops, feet that slide, and root motion that drifts.

The clip is played frame by frame on the armature and measured; nothing is changed (the rig's action and the scene
frame are put back). Rotation and location are compared bone by bone from each bone's own transform, so the result
does not depend on how the rig is posed in the world.

Args:
    armature (str): Armature object. Required
    clip (str): Action to check. Default: the one the armature plays
    checks (list[str]): Any of seam, feet, root. Default: seam and feet. root needs a root-motion bone
    frame_start, frame_end (int): Frames to check. Default: the clip's range
    root_motion (str): The bone whose movement carries the figure. Default: the clip's setting from animation-clips,
        else none
    feet (list[str]): Foot bones: each is judged by its heel, its ball (the far end) and the tip of its first child
        (the toes). Default: foot.L and foot.R, else bones named foot or ankle
    forward (str): The figure's front in the rig's own axes: +X, -X, +Y or -Y. Default: -Y
    fps (float): Frames per second. Default: the clip's setting, else the scene's
    seam_degrees (float): The largest rotation jump a loop may have, 0.1 to 90. Default: 5
    seam_distance (float): The largest location jump, as a fraction of the figure's height, 0.001 to 1. Default: 0.02
    contact_height (float): A foot is planted within this height of the lowest point it reaches, as a fraction of the
        figure's height, 0.001 to 0.2. Default: 0.03
    slide_limit (float): The largest slide of a planted foot, as a fraction of the figure's height, 0.001 to 0.5.
        Default: 0.02
    travel_speed (float): The speed in the rig's units per second at which the game moves the figure along its front
        while the clip plays; only for a clip without root motion. Default: the speed that plants the feet best

Result:
    armature, clip, frame_range, frames, fps, height, ok, checks (the names run), seam, feet, root and notes.
    seam: status, convention (repeat: the last pose is the first; wrap: the last step leads back to the first;
        open: neither), worst_bone, rotation_degrees, distance, limits.
    feet: status, floor, planted (frames per contact point, such as foot.L:heel), segments (point, frames, slide,
        backward_speed), worst_slide,
        speed_used, suggested_travel_speed, in_place (no root motion), limit.
    root: status, bone, distance, forward, lateral, vertical, speed, limits.

How it decides. Seam: the last frame's pose is compared with the first; if they match the clip repeats its first
pose, and if not, the step from the last pose back to the first must be no bigger than three of the clip's average
steps (a bone that jumps once and stays there is a seam, not a step). Feet: a foot is planted while it is within
contact_height of the lowest point any foot reaches and is not swinging forward on the figure (a foot skimming the
floor on its way forward is not standing); the slide of a planted foot is how far it moves over the ground between its first and last planted frame, with the figure
moving at travel_speed along its front (or by the clip's own root motion). Root: a figure that walks straight should
not drift sideways or rise by more than a few percent of its travel or height.
A status is ok, or warning when a limit is crossed. A clip without a bone it needs is refused.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import contextlib
import math

import bpy
import numpy as np
from mathutils import Vector

KNOWN = {
    "armature",
    "clip",
    "checks",
    "frame_start",
    "frame_end",
    "root_motion",
    "feet",
    "forward",
    "fps",
    "seam_degrees",
    "seam_distance",
    "contact_height",
    "slide_limit",
    "travel_speed",
    "_progress_file",
    "_cancel_file",
}
CHECKS = ("seam", "feet", "root")
MAX_FRAMES = 3000
MAX_FEET = 8
FORWARDS = {"+X": (1.0, 0.0, 0.0), "-X": (-1.0, 0.0, 0.0), "+Y": (0.0, 1.0, 0.0), "-Y": (0.0, -1.0, 0.0)}
WRAP_STEPS = 3.0  # a loop that does not repeat its first pose may close with up to this many average steps
MIN_STANCE = 0.15  # seconds a foot must stay planted to count as a stance
EDGE_TRIM = 6  # stances this many frames long or more are judged without their first and last frame
STILL = 0.1  # a planted foot may creep forward on the figure by this fraction of its height a second
ROOT_DRIFT = 0.05  # sideways or vertical travel allowed, as a fraction of the way travelled or of the height


# --- analysis: begin
def rotation_degrees(first, second):
    """The angle between quaternions, in degrees; works on arrays of them."""
    dot = np.clip(np.abs(np.sum(np.asarray(first, float) * np.asarray(second, float), axis=-1)), 0.0, 1.0)
    return np.degrees(2.0 * np.arccos(dot))


def judge_seam(names, rotation, location, root, limit_degrees, limit_distance):
    """rotation (frames, bones, 4) and location (frames, bones, 3) are each bone's own transform on each frame. The
    root-motion bone's location is left out, because it is supposed to differ between the first and last frame."""
    rotation, location = np.asarray(rotation, float), np.asarray(location, float)
    if len(rotation) < 2:
        raise ValueError("A loop needs at least two frames")
    keep = np.ones(len(names), dtype=bool)
    if root in names:
        keep[names.index(root)] = False
    closing_rotation = rotation_degrees(rotation[-1], rotation[0])
    closing_distance = np.linalg.norm(location[-1] - location[0], axis=-1) * keep
    step_rotation = rotation_degrees(rotation[1:], rotation[:-1])
    step_distance = np.linalg.norm(location[1:] - location[:-1], axis=-1) * keep
    usual_rotation = step_rotation.mean(axis=0)
    usual_distance = step_distance.mean(axis=0)
    repeats = bool((closing_rotation <= limit_degrees).all() and (closing_distance <= limit_distance).all())
    wraps = bool(
        (closing_rotation <= np.maximum(limit_degrees, WRAP_STEPS * usual_rotation)).all()
        and (closing_distance <= np.maximum(limit_distance, WRAP_STEPS * usual_distance)).all()
    )
    convention = "repeat" if repeats else "wrap" if wraps else "open"
    worst = int(np.argmax(closing_rotation / max(limit_degrees, 1e-9) + closing_distance / max(limit_distance, 1e-9)))
    return {
        "status": "ok" if convention != "open" else "warning",
        "convention": convention,
        "worst_bone": names[worst],
        "rotation_degrees": round(float(closing_rotation[worst]), 3),
        "distance": round(float(closing_distance[worst]), 5),
        "limits": {"degrees": limit_degrees, "distance": round(limit_distance, 5)},
    }


def runs(flags):
    """[(first, last)] frame indices of each stretch of True, at least two frames long."""
    found, start = [], None
    for index, flag in enumerate(list(flags) + [False]):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            if index - 1 > start:
                found.append((start, index - 1))
            start = None
    return found


def judge_feet(names, positions, fps, forward, contact, limit, speed, body=None, still=0.0):
    """positions (frames, feet, 3) are world positions of each foot; z is up. forward is a horizontal unit vector.
    speed is how fast the game moves the figure along forward, or None to find the speed that plants the feet best.
    body (frames, 2) is how far the clip itself has moved the figure since the first frame (zeros for an in-place clip).
    A point is planted while it is low, is not moving up or down faster than `still`, and is not moving forward,
    relative to the figure, faster than `still`: a foot that skims the floor on its way forward is swinging, and a
    point that sweeps through the contact height while the foot pivots is not standing."""
    positions = np.asarray(positions, float)
    forward = np.asarray(forward, float)
    body = np.zeros((len(positions), 2)) if body is None else np.asarray(body, float)
    floor = float(positions[:, :, 2].min())
    ahead = (positions[:, :, :2] - body[:, None, :]) @ forward[:2]  # where each foot is along the front, on the figure
    forward_speed = np.gradient(ahead, axis=0) * fps
    rise_speed = np.gradient(positions[:, :, 2], axis=0) * fps
    planted = (positions[:, :, 2] <= floor + contact) & (forward_speed <= still) & (np.abs(rise_speed) <= still)
    segments, samples = [], []
    for column, name in enumerate(names):
        for first, last in runs(planted[:, column]):
            if (last - first) / fps < MIN_STANCE:
                continue  # a foot that only brushes the floor is not a stance
            # the ball of the foot rolls and lifts at either end of a stance, so the long ones are judged inside them
            inner_first, inner_last = (first + 1, last - 1) if last - first >= EDGE_TRIM else (first, last)
            moved = positions[inner_last, column, :2] - positions[inner_first, column, :2]
            samples.extend(forward_speed[inner_first : inner_last + 1, column].tolist())
            segments.append(
                {
                    "point": name,
                    "first": first,
                    "last": last,
                    "seconds": (inner_last - inner_first) / fps,
                    "moved": moved,
                }
            )
    along = forward[:2]
    suggested = -float(np.median(samples)) if samples else None
    used = speed if speed is not None else (suggested if suggested is not None else 0.0)
    listed, worst = [], 0.0
    for item in segments:
        residual = item["moved"] + used * item["seconds"] * along
        slide = float(np.linalg.norm(residual))
        worst = max(worst, slide)
        listed.append(
            {
                "point": item["point"],
                "frames": [item["first"], item["last"]],
                "slide": round(slide, 5),
                "backward_speed": round(-float(item["moved"] @ along) / item["seconds"], 4),
            }
        )
    return {
        "status": "ok" if segments and worst <= limit else "warning",
        "floor": round(floor, 5),
        "planted": {name: int(planted[:, column].sum()) for column, name in enumerate(names)},
        "segments": listed,
        "worst_slide": round(worst, 5),
        "speed_used": round(float(used), 5),
        "suggested_travel_speed": None if suggested is None else round(float(suggested), 5),
        "limit": round(limit, 5),
    }


def judge_root(positions, fps, forward, height):
    """positions (frames, 3): where the root-motion bone is on each frame, in the rig's own axes."""
    positions = np.asarray(positions, float)
    net = positions[-1] - positions[0]
    ahead = float(net[:2] @ np.asarray(forward, float)[:2])
    side = float(np.hypot(*(net[:2] - ahead * np.asarray(forward, float)[:2])))
    rise = float(net[2])
    path = max(abs(ahead), 1e-9)
    ok = side <= ROOT_DRIFT * max(path, height) and abs(rise) <= ROOT_DRIFT * height
    return {
        "status": "ok" if ok else "warning",
        "distance": round(float(np.linalg.norm(net)), 5),
        "forward": round(ahead, 5),
        "lateral": round(side, 5),
        "vertical": round(rise, 5),
        "speed": round(ahead / ((len(positions) - 1) / fps), 5),
        "limits": {"lateral": round(ROOT_DRIFT * max(path, height), 5), "vertical": round(ROOT_DRIFT * height, 5)},
    }


# --- analysis: end


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"'{label}' must be a number")
    if not low <= value <= high:
        raise ValueError(f"'{label}' must be {low:g} to {high:g}")
    return float(value)


def whole(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"'{label}' must be a whole number")
    if not low <= value <= high:
        raise ValueError(f"'{label}' must be {low} to {high}")
    return value


def names_of(value, label, limit):
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise ValueError(f"'{label}' must be a list of 1 to {limit} bone names")
    for item in value:
        if not isinstance(item, str) or not item or len(item) > 63:
            raise ValueError(f"'{label}' must name bones")
    return value


def read_arguments(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    if not isinstance(args.get("armature"), str) or not args["armature"]:
        raise ValueError("'armature' is required")
    wanted = {"armature": args["armature"]}
    if args.get("clip") is not None:
        if not isinstance(args["clip"], str) or not args["clip"]:
            raise ValueError("'clip' must be an action name")
        wanted["clip"] = args["clip"]
    checks = args.get("checks", ["seam", "feet"])
    if not isinstance(checks, list) or not checks or any(item not in CHECKS for item in checks):
        raise ValueError(f"'checks' must be a list of {', '.join(CHECKS)}")
    wanted["checks"] = [item for item in CHECKS if item in checks]
    for key in ("frame_start", "frame_end"):
        if args.get(key) is not None:
            wanted[key] = whole(args[key], key, -100000, 1000000)
    if args.get("root_motion") is not None:
        if not isinstance(args["root_motion"], str) or len(args["root_motion"]) > 63:
            raise ValueError("'root_motion' must be a bone name")
        wanted["root_motion"] = args["root_motion"]
    if args.get("feet") is not None:
        wanted["feet"] = names_of(args["feet"], "feet", MAX_FEET)
    forward = args.get("forward", "-Y")
    if forward not in FORWARDS:
        raise ValueError("'forward' must be +X, -X, +Y or -Y")
    wanted["forward"] = forward
    if args.get("fps") is not None:
        wanted["fps"] = number(args["fps"], "fps", 1, 240)
    wanted["seam_degrees"] = number(args.get("seam_degrees", 5), "seam_degrees", 0.1, 90)
    wanted["seam_distance"] = number(args.get("seam_distance", 0.02), "seam_distance", 0.001, 1)
    wanted["contact_height"] = number(args.get("contact_height", 0.03), "contact_height", 0.001, 0.2)
    wanted["slide_limit"] = number(args.get("slide_limit", 0.02), "slide_limit", 0.001, 0.5)
    if args.get("travel_speed") is not None:
        wanted["travel_speed"] = number(args["travel_speed"], "travel_speed", 0, 1000)
    if "frame_start" in wanted and "frame_end" in wanted and wanted["frame_end"] <= wanted["frame_start"]:
        raise ValueError("'frame_end' must be after 'frame_start'")
    return wanted


# --- reading the clip


def curves_of(action, holder):
    layers = getattr(action, "layers", None)
    if layers is not None and len(layers):
        slots = list(getattr(action, "slots", None) or [])
        slot = None
        anim = holder.animation_data
        if anim is not None and getattr(anim, "action_slot", None) in slots:
            slot = anim.action_slot
        elif slots:
            slot = slots[0]
        found = []
        for layer in layers:
            for strip in layer.strips:
                bag = strip.channelbag(slot) if slot is not None else None
                if bag is not None:
                    found.extend(bag.fcurves)
        return found
    legacy = getattr(action, "fcurves", None)
    return list(legacy) if legacy is not None else []


def find_feet(rig, wanted):
    bones = rig.pose.bones
    if "feet" in wanted:
        missing = [name for name in wanted["feet"] if name not in bones]
        if missing:
            raise ValueError(f"No bone named '{missing[0]}' in '{rig.name}'")
        return wanted["feet"]
    both = [name for name in ("foot.L", "foot.R") if name in bones]
    if both:
        return both
    guess = [bone.name for bone in bones if bone.name.lower().split(".")[0] in ("foot", "ankle")][:MAX_FEET]
    if not guess:
        raise ValueError("No foot bones found: name them in 'feet'")
    return guess


def contact_points(rig, feet):
    """[(label, bone, point)] for the heel, ball and toe tip of each foot, on the sole plane and in the bone's own
    rest space. The sole plane is the lowest end of any bone in the rest pose: a rig stands on the floor, and its bones
    (the root, usually) reach it, while the ball and toe joints sit a little above it."""
    if not feet:
        return []
    found = []
    for name in feet:
        bone = rig.data.bones[name]
        points = [
            ("heel", bone.head_local + (bone.head_local - bone.tail_local) * 0.3),
            ("ball", bone.tail_local.copy()),
        ]
        if bone.children:
            toe = max(bone.children, key=lambda child: (child.tail_local - bone.head_local).length)
            points.append(("toe", toe.tail_local.copy()))
        found.append((name, bone, points))
    sole = min(end.z for bone in rig.data.bones for end in (bone.head_local, bone.tail_local))
    return [
        (f"{name}:{label}", name, bone.matrix_local.inverted() @ Vector((point.x, point.y, sole)))
        for name, bone, points in found
        for label, point in points
    ]


def rig_height(rig):
    points = [rig.matrix_world @ bone.head_local for bone in rig.data.bones] + [
        rig.matrix_world @ bone.tail_local for bone in rig.data.bones
    ]
    top, bottom = max(point.z for point in points), min(point.z for point in points)
    return max(top - bottom, 1e-6)


def play_action(rig, action):
    anim = rig.animation_data or rig.animation_data_create()
    anim.action = action
    slots = list(getattr(action, "slots", None) or [])
    if slots and hasattr(anim, "action_slot"):
        match = [slot for slot in slots if slot.identifier == "OB" + rig.name]
        anim.action_slot = match[0] if match else slots[0]


def animation_check(args):
    wanted = read_arguments(args)
    rig = bpy.data.objects.get(wanted["armature"])
    if rig is None or rig.type != "ARMATURE":
        raise ValueError(f"No armature object named '{wanted['armature']}'")
    anim = rig.animation_data
    if "clip" in wanted:
        action = bpy.data.actions.get(wanted["clip"])
        if action is None:
            raise ValueError(f"No action named '{wanted['clip']}'")
    else:
        action = anim.action if anim else None
        if action is None:
            raise ValueError(f"'{rig.name}' plays no action: name a 'clip'")
    meta = action.get("mcp_clip")
    meta = meta.to_dict() if meta is not None else {}
    scene = bpy.context.scene
    low, high = action.frame_range
    start = wanted.get("frame_start", int(round(low)))
    end = wanted.get("frame_end", int(round(high)))
    if end <= start:
        raise ValueError("The clip needs at least two frames to check")
    if end - start + 1 > MAX_FRAMES:
        raise ValueError(f"The range has more than {MAX_FRAMES} frames")
    fps = wanted.get("fps") or float(meta.get("fps", scene.render.fps / scene.render.fps_base))
    root = wanted.get("root_motion", meta.get("root_motion") or None)
    if root is not None and root not in rig.pose.bones:
        raise ValueError(f"No bone named '{root}' in '{rig.name}'")
    feet = find_feet(rig, wanted) if "feet" in wanted["checks"] else []
    points = contact_points(rig, feet)
    if "root" in wanted["checks"] and root is None:
        raise ValueError("The root check needs a root-motion bone: name 'root_motion' or set it on the clip")
    height = rig_height(rig)
    forward_world = np.array((rig.matrix_world.to_3x3() @ Vector(FORWARDS[wanted["forward"]])).normalized()[:])
    forward_world[2] = 0.0
    forward_world /= max(np.linalg.norm(forward_world), 1e-9)

    before_action = anim.action if anim else None
    before_slot = getattr(anim, "action_slot", None) if anim else None
    before_frame = scene.frame_current
    made_animation_data = anim is None
    bone_names = [bone.name for bone in rig.pose.bones]
    frames = list(range(start, end + 1))
    rotations = np.zeros((len(frames), len(bone_names), 4))
    locations = np.zeros((len(frames), len(bone_names), 3))
    foot_positions = np.zeros((len(frames), len(points), 3))
    root_positions = np.zeros((len(frames), 3))
    try:
        play_action(rig, action)
        for row, frame in enumerate(frames):
            scene.frame_set(frame)
            evaluated = rig.evaluated_get(bpy.context.evaluated_depsgraph_get())
            for column, name in enumerate(bone_names):
                local = rig.pose.bones[name].matrix_basis
                rotations[row, column] = local.to_quaternion()[:]
                locations[row, column] = local.to_translation()[:]
            for column, (_, bone, point) in enumerate(points):
                foot_positions[row, column] = (rig.matrix_world @ (evaluated.pose.bones[bone].matrix @ point))[:]
            if root is not None:
                root_positions[row] = (rig.matrix_world @ evaluated.pose.bones[root].head)[:]
    finally:
        scene.frame_set(before_frame)
        if made_animation_data:
            with contextlib.suppress(Exception):
                rig.animation_data_clear()
        else:
            anim = rig.animation_data
            anim.action = before_action
            if before_slot is not None and hasattr(anim, "action_slot") and before_action is not None:
                with contextlib.suppress(Exception):
                    anim.action_slot = before_slot
    result = {
        "armature": rig.name,
        "clip": action.name,
        "frame_range": [start, end],
        "frames": len(frames),
        "fps": fps,
        "height": round(height, 4),
        "checks": wanted["checks"],
    }
    notes = []
    if "seam" in wanted["checks"]:
        result["seam"] = judge_seam(
            bone_names, rotations, locations, root, wanted["seam_degrees"], wanted["seam_distance"] * height
        )
    if "feet" in wanted["checks"]:
        carried = root is not None and float(np.linalg.norm(root_positions[-1] - root_positions[0])) > 0.05 * height
        speed = wanted.get("travel_speed")
        if carried and speed is not None:
            notes.append("travel_speed was added to a clip that already carries the figure with root motion")
        result["feet"] = judge_feet(
            [label for label, _, _ in points],
            foot_positions,
            fps,
            forward_world,
            wanted["contact_height"] * height,
            wanted["slide_limit"] * height,
            0.0 if carried and speed is None else speed,
            root_positions[:, :2] - root_positions[0, :2] if root is not None else None,
            STILL * height,
        )
        result["feet"]["in_place"] = not carried
        if carried:
            notes.append("the clip moves the figure itself, so the feet are judged against that motion")
    if "root" in wanted["checks"]:
        result["root"] = {"bone": root, **judge_root(root_positions, fps, forward_world, height)}
    result["ok"] = all(result[name]["status"] == "ok" for name in wanted["checks"])
    result["notes"] = notes
    return result


try:
    __result__ = animation_check(args)
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
