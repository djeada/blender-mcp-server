"""Measure an animation clip for gameplay, author its typed events, and test it against requirements.

Args:
    operation (str): measure, events or validate. Default: measure
    armature (str): Armature object. Required
    clip (str): Action. Default: the one the armature plays
    rate (float): Samples per second, 1 to 480. Default: the clip's frame rate. The last frame is always sampled
    frame_start, frame_end (int): Frames to look at. Default: the clip's range
    root_motion (str): Bone that carries the figure. Default: the clip's setting, else the armature object
    feet (list[str]): Foot bones. Default: foot.L and foot.R, else bones named foot or ankle; none is allowed
    forward (str): The figure's front in the rig's axes: +X, -X, +Y or -Y. Default: -Y
    travel_speed (float): Speed at which the game moves an in-place clip. Default: the speed that plants the feet best
    ground (float): World height of the floor. Default: the armature object's origin
    contact_height (float): A foot within this of its lowest point may be planted, as a fraction of height. Default: 0.03
    points (list[str]): Points whose reach is measured: a bone (its tip), a socket place (hand.R) or a mesh object (its
        farthest vertex, for a blade)
    equipment (list[str]): Mesh objects tested against the body
    ignore_bones (list[str]): Bones not tested against the equipment, besides the one that holds it and its neighbours
    depth_limit (float): Equipment deeper in the body than this is reported, as a fraction of height. Default: 0.01
    events (list[dict]): events: {type: hit|footstep|projectile_release|recovery|custom, frame or time (seconds from
        the clip's start), end_frame or end_time, name (default: the type), socket, volume: {shape: sphere|capsule|box,
        radius, size [x, y, z], offset [x, y, z]}}
    mode (str): events: add (an event of that name and frame is updated) or replace (all). Default: add
    requirements (dict): validate: any of duration {min, max}, speed {min, max}, loop (bool), slide {max},
        penetration {max}, intersection {max}, turn {max} (degrees), reach {point: {min, max}}, and events [{type,
        name, window [from, to], count {min, max}, reach {point, min}}]
    path (str): measure, validate: absolute path of a .png strip of the clip
    preview_frames (int): Pictures in the strip, 2 to 12. Default: 6

Result: operation, armature, clip, fps, frame_range, events, notes, and for measure and validate:
    rate, samples, duration, height, seam, root, feet, ground, reach, intersections, preview; validate adds ok, checks
    (requirement, ok, expected, actual, evidence [{frame, time, value}], at most 12) and failed (their names).

Conventions. Lengths are world units, times are seconds from frame_start, frames may be fractional. Forward, left and up
are the figure's own axes on the first sample; z is up in the world. The figure's position is its root-motion bone, or
the armature object. Reach is how far a point is in front of that position (forward) or from it on the floor
(distance), so travelling does not count as reach. Speed is net forward travel over the duration. Turn is the signed
rotation about z, left positive.
Approximations. Slides compare a planted foot (low, not rising, not swinging forward) with the ground at travel_speed.
Ground penetration is the lowest vertex of the meshes the rig deforms, or of the bones when there are none or they
are too heavy. The body for intersections is one capsule per deforming bone with the median radius of the vertices it
leads; equipment is points along its edges, moved rigidly. These are warnings from a sampled approximation, not what
a game's collision will report: thin or fast contacts between samples are missed, and clothes are not tested.
Events are the action's markers plus details in its mcp_clip property, which animation-clips exports and imports.
measure and validate change nothing. Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import contextlib
import json
import math
import os
import struct
import tempfile
import zlib

import bpy
import numpy as np
from mathutils import Vector

OPERATIONS = ("measure", "events", "validate")
KNOWN = {
    "operation",
    "armature",
    "clip",
    "rate",
    "frame_start",
    "frame_end",
    "root_motion",
    "feet",
    "forward",
    "travel_speed",
    "ground",
    "contact_height",
    "points",
    "equipment",
    "ignore_bones",
    "depth_limit",
    "events",
    "mode",
    "requirements",
    "path",
    "preview_frames",
}
TYPES = ("hit", "footstep", "projectile_release", "recovery", "custom")
SHAPES = ("sphere", "capsule", "box")
FORWARDS = {"+X": (1.0, 0.0, 0.0), "-X": (-1.0, 0.0, 0.0), "+Y": (0.0, 1.0, 0.0), "-Y": (0.0, -1.0, 0.0)}
REQUIREMENTS = {
    "duration": {"min", "max"},
    "speed": {"min", "max"},
    "slide": {"max"},
    "penetration": {"max"},
    "intersection": {"max"},
    "turn": {"max"},
}
MAX_SAMPLES = 3000
MAX_WORK = 60_000_000  # evaluated vertices over all samples before the ground check falls back to bones
MAX_EVENTS = 200
MAX_EVIDENCE = 12
MAX_ITEM_POINTS = 2000
STILL = 0.1  # a planted foot moves on the figure by less than this fraction of its height a second
MIN_STANCE = 0.15
SEAM_DEGREES, SEAM_DISTANCE = 5.0, 0.02


# --- arguments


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


def text(value, label, limit=63):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"'{label}' must be text of 1 to {limit} characters")
    return value


def names_of(args, key, limit):
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"'{key}' must be a list of at most {limit} names")
    return list(dict.fromkeys(text(item, key) for item in value))


def limits_of(value, label, allowed):
    if not isinstance(value, dict) or not value or set(value) - allowed:
        raise ValueError(f"'{label}' takes {' and '.join(sorted(allowed))}")
    return {key: number(item, f"{label}.{key}", -1e6, 1e6) for key, item in value.items()}


def picture_path(value):
    if not isinstance(value, str) or not os.path.isabs(value) or not value.lower().endswith(".png"):
        raise ValueError("'path' must be an absolute .png file path")
    return mcp_output_path(value, create_dirs=False) if "mcp_output_path" in globals() else os.path.normpath(value)


def read_requirements(args, points):
    wanted = args.get("requirements")
    if not isinstance(wanted, dict) or not wanted:
        raise ValueError("'requirements' is required to validate")
    if unknown := sorted(set(wanted) - set(REQUIREMENTS) - {"loop", "reach", "events"}):
        raise ValueError(f"Unknown requirement: {unknown[0]}")
    checked = {key: limits_of(wanted[key], key, keys) for key, keys in REQUIREMENTS.items() if key in wanted}
    if "loop" in wanted:
        if not isinstance(wanted["loop"], bool):
            raise ValueError("'loop' must be true or false")
        checked["loop"] = wanted["loop"]

    def known(point):
        if point not in points:
            raise ValueError(f"A reach requirement names '{point}', which is not in 'points'")
        return point

    if "reach" in wanted:
        if not isinstance(wanted["reach"], dict) or not wanted["reach"]:
            raise ValueError("'reach' is {point: {min, max}}")
        checked["reach"] = {known(p): limits_of(v, f"reach.{p}", {"min", "max"}) for p, v in wanted["reach"].items()}
    if "events" in wanted:
        if not isinstance(wanted["events"], list) or not 1 <= len(wanted["events"]) <= 50:
            raise ValueError("'requirements.events' must list 1 to 50 rules")
        checked["events"] = []
        for rule in wanted["events"]:
            if not isinstance(rule, dict) or set(rule) - {"type", "name", "window", "count", "reach"}:
                raise ValueError("An event rule takes type, name, window, count and reach")
            if rule.get("type") not in (None, *TYPES) or not ({"type", "name"} & set(rule)):
                raise ValueError(f"An event rule needs a name, or a type from {', '.join(TYPES)}")
            item = {key: rule[key] for key in ("type", "name") if rule.get(key) is not None}
            if rule.get("window") is not None:
                window = rule["window"]
                if not isinstance(window, list) or len(window) != 2:
                    raise ValueError("An event 'window' is [from, to] in seconds")
                item["window"] = [number(v, "window", 0, 1e6) for v in window]
                if item["window"][1] < item["window"][0]:
                    raise ValueError("An event 'window' ends before it starts")
            item["count"] = limits_of(rule.get("count", {"min": 1}), "count", {"min", "max"})
            if rule.get("reach") is not None:
                reach = rule["reach"]
                if not isinstance(reach, dict) or set(reach) != {"point", "min"}:
                    raise ValueError("An event rule's 'reach' is {point, min}")
                item["reach"] = {"point": known(reach["point"]), "min": number(reach["min"], "reach.min", -1e6, 1e6)}
            checked["events"].append(item)
    return checked


def read_events(args, rig, start, end, fps):
    """Typed events with whole frames. A time is rounded to the nearest frame, and the result says by how much."""
    items = args.get("events")
    if not isinstance(items, list) or len(items) > MAX_EVENTS:
        raise ValueError(f"'events' must be a list of at most {MAX_EVENTS} events")
    found = []
    known = {"type", "frame", "time", "end_frame", "end_time", "name", "socket", "volume"}
    for item in items:
        if not isinstance(item, dict) or set(item) - known or item.get("type") not in TYPES:
            raise ValueError(f"An event takes {', '.join(sorted(known))}, with a type from {', '.join(TYPES)}")

        def moment(frame_key, time_key, item=item):
            if (item.get(frame_key) is None) == (item.get(time_key) is None):
                return None
            if item.get(frame_key) is not None:
                frame = whole(item[frame_key], frame_key, -100000, 1000000)
            else:
                frame = math.floor(start + number(item[time_key], time_key, 0, 1e6) * fps + 0.5)
            if not start <= frame <= end:
                raise ValueError(f"An event at frame {frame} is outside the clip, {start} to {end}")
            return frame

        frame = moment("frame", "time")
        if frame is None:
            raise ValueError("An event needs either 'frame' or 'time'")
        event = {"frame": frame, "name": text(item.get("name", item["type"]), "name"), "type": item["type"]}
        if item.get("end_frame") is not None or item.get("end_time") is not None:
            last = moment("end_frame", "end_time")
            if last is None or last < frame:
                raise ValueError("An event ends once, at or after its start")
            event["end_frame"] = last
        if item.get("socket") is not None:
            event["socket"] = bone_of(rig, text(item["socket"], "socket"))
        if item.get("volume") is not None:
            event["volume"] = read_volume(item["volume"])
        found.append(event)
    if len({(event["frame"], event["name"]) for event in found}) != len(found):
        raise ValueError("Two events have the same name and frame")
    return found


def read_volume(volume):
    if not isinstance(volume, dict) or volume.get("shape") not in SHAPES:
        raise ValueError(f"A volume needs a shape: {', '.join(SHAPES)}")
    needed = {"sphere": {"radius"}, "capsule": {"radius", "size"}, "box": {"size"}}[volume["shape"]]
    if set(volume) - {"shape", "offset"} != needed:
        raise ValueError(f"A {volume['shape']} volume takes {' and '.join(sorted(needed))}, and optionally offset")
    result = {"shape": volume["shape"]}
    if "radius" in needed:
        result["radius"] = number(volume["radius"], "volume.radius", 0.001, 1000)
    for key, low in (("size", 0.001), ("offset", -1000)):
        if key in volume:
            if not isinstance(volume[key], list) or len(volume[key]) != 3:
                raise ValueError(f"'volume.{key}' must be three numbers")
            result[key] = [number(v, f"volume.{key}", low, 1000) for v in volume[key]]
    return result


# --- the rig and the clip


def bone_of(rig, name):
    """A bone by name, or a socket by its place: hand.R means socket_hand.R when the rig has it."""
    for candidate in (f"socket_{name}", name):
        if candidate in rig.data.bones:
            return candidate
    raise ValueError(f"'{rig.name}' has no bone or socket '{name}'")


def mesh_of(name, label):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{label}' names '{name}', which is not a mesh object")
    return obj


def bound_meshes(rig):
    return [
        obj
        for obj in bpy.data.objects
        if obj.type == "MESH" and any(m.type == "ARMATURE" and m.object == rig for m in obj.modifiers)
    ]


def rig_height(rig):
    ends = [rig.matrix_world @ end for bone in rig.data.bones for end in (bone.head_local, bone.tail_local)]
    return max(max(p.z for p in ends) - min(p.z for p in ends), 1e-6)


def find_feet(rig, wanted):
    if wanted is not None:
        return [bone_of(rig, name) for name in wanted]
    both = [name for name in ("foot.L", "foot.R") if name in rig.data.bones]
    return both or [b.name for b in rig.data.bones if b.name.lower().split(".")[0] in ("foot", "ankle")][:8]


def contact_points(rig, feet):
    """[(label, bone, point in the bone's rest space)]: heel, ball and toe tip, dropped onto the sole plane."""
    sole = min((end.z for bone in rig.data.bones for end in (bone.head_local, bone.tail_local)), default=0.0)
    found = []
    for name in feet:
        bone = rig.data.bones[name]
        points = [("heel", bone.head_local + (bone.head_local - bone.tail_local) * 0.3), ("ball", bone.tail_local)]
        if bone.children:
            toe = max(bone.children, key=lambda child: (child.tail_local - bone.head_local).length)
            points.append(("toe", toe.tail_local))
        inverse = bone.matrix_local.inverted()
        found += [(f"{name}:{label}", name, inverse @ Vector((p.x, p.y, sole))) for label, p in points]
    return found


def meta_of(action):
    raw = action.get("mcp_clip")
    return raw.to_dict() if raw is not None else {}


def details_of(action):
    """{(frame, name): details}. A detail without its marker is ignored: the markers are what animators move."""
    try:
        stored = json.loads(meta_of(action).get("event_details", "[]"))
        return {(item["frame"], item["name"]): item for item in stored}
    except (KeyError, TypeError, ValueError):
        return {}


def events_of(action, start, fps):
    details, found = details_of(action), []
    for marker in sorted(action.pose_markers, key=lambda item: (item.frame, item.name)):
        extra = details.get((marker.frame, marker.name))
        event = {"frame": marker.frame, "time": round((marker.frame - start) / fps, 5), "name": marker.name}
        guessed = next((t for t in TYPES if marker.name.lower().replace(" ", "_").startswith(t)), "custom")
        event["type"] = extra["type"] if extra else guessed
        for key in ("end_frame", "socket", "volume"):
            if extra and key in extra:
                event[key] = extra[key]
        if "end_frame" in event:
            event["end_time"] = round((event["end_frame"] - start) / fps, 5)
        found.append(event)
    return found


def play_action(rig, action):
    anim = rig.animation_data or rig.animation_data_create()
    anim.action = action
    slots = list(getattr(action, "slots", None) or [])
    if slots and hasattr(anim, "action_slot"):
        match = [slot for slot in slots if slot.identifier == "OB" + rig.name]
        anim.action_slot = match[0] if match else slots[0]


@contextlib.contextmanager
def playing(rig, action):
    """Play the action and put back what the rig played and the frame the scene was on."""
    scene = bpy.context.scene
    anim = rig.animation_data
    before = (anim.action, getattr(anim, "action_slot", None)) if anim else None
    frame, subframe = scene.frame_current, scene.frame_subframe
    pose = [(bone, bone.matrix_basis.copy()) for bone in rig.pose.bones]
    place = rig.matrix_basis.copy()
    try:
        play_action(rig, action)
        yield scene
    finally:
        if before is None:
            rig.animation_data_clear()
        else:
            rig.animation_data.action = before[0]
            if before[0] is not None and before[1] is not None:
                rig.animation_data.action_slot = before[1]
        for bone, matrix in pose:
            bone.matrix_basis = matrix
        rig.matrix_basis = place
        scene.frame_set(frame, subframe=subframe)


# --- equipment against the body


def edge_points(obj, spacing):
    """Points along the edges, no farther apart than `spacing`: a long blade has vertices only at its ends."""
    mesh = obj.data
    scale = max(abs(v) for v in obj.matrix_world.to_scale()) or 1.0
    points = [v.co.copy() for v in mesh.vertices]
    for edge in mesh.edges:
        a, b = (mesh.vertices[i].co for i in edge.vertices)
        cuts = min(200, int((b - a).length * scale / spacing))
        points += [a.lerp(b, i / (cuts + 1)) for i in range(1, cuts + 1)]
    step = max(1, math.ceil(len(points) / MAX_ITEM_POINTS))
    return np.array([p[:] for p in points[::step]])


def capsules(rig, meshes):
    """{bone: radius}: the median distance from a bone of the rest-pose vertices it has the largest weight on."""
    distances = {}
    for obj in meshes:
        to_rig = rig.matrix_world.inverted() @ obj.matrix_world
        bones = {g.index: rig.data.bones[g.name] for g in obj.vertex_groups if g.name in rig.data.bones}
        for vertex in obj.data.vertices:
            best = max((g for g in vertex.groups if g.group in bones), key=lambda g: g.weight, default=None)
            if best is None or best.weight <= 0:
                continue
            bone, point = bones[best.group], to_rig @ vertex.co
            axis = bone.tail_local - bone.head_local
            along = min(1.0, max(0.0, (point - bone.head_local).dot(axis) / max(axis.length_squared, 1e-12)))
            distances.setdefault(bone.name, []).append((point - bone.head_local - axis * along).length)
    return {name: float(np.median(found)) for name, found in distances.items() if len(found) >= 3}


def holder_of(rig, obj):
    """The bone that carries an item, through any objects between."""
    while obj is not None and obj.parent is not None:
        if obj.parent == rig and obj.parent_type == "BONE":
            return obj.parent_bone
        obj = obj.parent
    return None


def held_by(rig, obj):
    """The bone an item is held by and that bone's neighbours: they touch it on purpose."""
    name = holder_of(rig, obj)
    if name not in rig.data.bones:
        return set()
    bone = rig.data.bones[name]
    if name.startswith("socket_") and bone.parent is not None:
        bone = bone.parent
    near = {name, bone.name, *(child.name for child in bone.children_recursive)}
    if bone.parent is not None:
        near.add(bone.parent.name)
    return near


def depth_in(points, head, tail, radius):
    """How far the deepest of the points is inside a capsule; negative when they are all outside."""
    axis = tail - head
    along = np.clip((points - head) @ axis / max(float(axis @ axis), 1e-12), 0.0, 1.0)
    return radius - float(np.linalg.norm(points - head - along[:, None] * axis, axis=1).min())


# --- measuring


def sample_frames(start, end, fps, rate):
    count = math.floor((end - start) / fps * rate + 1e-6)
    frames = [start + i * fps / rate for i in range(count + 1)]
    if end - frames[-1] > 1e-3:
        frames.append(float(end))
    return frames


def collect(rig, action, setup):
    """Everything read from Blender, one pass over the samples."""
    frames = setup["frames"]
    count = len(frames)
    names = [bone.name for bone in rig.pose.bones]
    data = {
        "names": names,
        "rotation": np.zeros((count, len(names), 4)),
        "location": np.zeros((count, len(names), 3)),
        "heads": np.zeros((count, len(names), 3)),
        "tails": np.zeros((count, len(names), 3)),
        "body": np.zeros((count, 3)),
        "yaw": np.zeros(count),
        "feet": np.zeros((count, len(setup["contacts"]), 3)),
        "points": {name: np.zeros((count, 3)) for name in setup["points"]},
        "lowest": np.zeros(count),
        "depths": {obj.name: [] for obj in setup["equipment"]},
    }
    meshes = setup["meshes"]
    work = sum(len(obj.data.vertices) for obj in meshes) * count
    data["ground_from"] = "mesh" if meshes and work <= MAX_WORK else "bones"
    previous = None
    with playing(rig, action) as scene:
        for row, frame in enumerate(frames):
            scene.frame_set(math.floor(frame), subframe=min(frame - math.floor(frame), 0.99999))
            graph = bpy.context.evaluated_depsgraph_get()
            posed = rig.evaluated_get(graph)
            world = posed.matrix_world.copy()
            for column, bone in enumerate(posed.pose.bones):
                data["rotation"][row, column] = bone.matrix_basis.to_quaternion()[:]
                data["location"][row, column] = bone.matrix_basis.to_translation()[:]
                data["heads"][row, column] = (world @ bone.head)[:]
                data["tails"][row, column] = (world @ bone.tail)[:]
            root = setup["root"]
            frame_of = world @ posed.pose.bones[root].matrix if root else world
            data["body"][row] = frame_of.to_translation()[:]
            # The turn about z since the previous sample, summed, so a spin past 180 degrees is not lost.
            turned = frame_of.to_quaternion()
            if previous is not None:
                step = turned @ previous.inverted()
                angle = 2 * math.atan2(step.z, step.w)
                data["yaw"][row] = data["yaw"][row - 1] + math.degrees(math.remainder(angle, 2 * math.pi))
            previous = turned
            for column, (_, bone, point) in enumerate(setup["contacts"]):
                data["feet"][row, column] = (world @ (posed.pose.bones[bone].matrix @ point))[:]
            for name, (kind, target) in setup["points"].items():
                if kind == "bone":
                    data["points"][name][row] = (world @ posed.pose.bones[target].tail)[:]
                else:
                    corners = world_points(target.evaluated_get(graph), target.data)
                    away = np.linalg.norm((corners - data["body"][row])[:, :2], axis=1)
                    data["points"][name][row] = corners[int(np.argmax(away))]
            if data["ground_from"] == "mesh":
                low = []
                for obj in meshes:
                    evaluated = obj.evaluated_get(graph)
                    low.append(world_points(evaluated, evaluated.data)[:, 2].min())
                data["lowest"][row] = min(low)
            else:
                data["lowest"][row] = min(data["heads"][row, :, 2].min(), data["tails"][row, :, 2].min())
            for obj in setup["equipment"]:
                matrix = np.array(obj.evaluated_get(graph).matrix_world)
                points = setup["item_points"][obj.name] @ matrix[:3, :3].T + matrix[:3, 3]
                deepest = max(
                    (
                        (depth_in(points, data["heads"][row, i], data["tails"][row, i], radius), name)
                        for i, name, radius in setup["capsules"][obj.name]
                    ),
                    default=(-math.inf, None),
                )
                data["depths"][obj.name].append(deepest)
    return data


def world_points(obj, mesh):
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    matrix = np.array(obj.matrix_world)
    return points.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]


def degrees_between(first, second):
    return np.degrees(2 * np.arccos(np.clip(np.abs((first * second).sum(axis=-1)), 0, 1)))


def judge_seam(data, root, height):
    keep = np.array([name != root for name in data["names"]])
    turn = degrees_between(data["rotation"][-1], data["rotation"][0])
    shift = np.linalg.norm(data["location"][-1] - data["location"][0], axis=1) * keep
    worst = int(np.argmax(turn / SEAM_DEGREES + shift / (SEAM_DISTANCE * height)))
    closed = bool((turn <= SEAM_DEGREES).all() and (shift <= SEAM_DISTANCE * height).all())
    return {
        "closed": closed,
        "worst_bone": data["names"][worst],
        "degrees": round(float(turn[worst]), 3),
        "distance": round(float(shift[worst]), 5),
    }


def judge_feet(data, contacts, times, forward, contact, height, speed):
    """Slides of planted feet over ground that moves back at the travel speed."""
    positions, body = data["feet"], data["body"] - data["body"][0]
    floor = float(positions[:, :, 2].min())
    ahead = (positions[:, :, :2] - body[:, None, :2]) @ forward[:2]
    onward = np.gradient(ahead, times, axis=0)
    rising = np.gradient(positions[:, :, 2], times, axis=0)
    still = STILL * height
    planted = (positions[:, :, 2] <= floor + contact) & (onward <= still) & (np.abs(rising) <= still)
    carried = float(np.linalg.norm(body[-1, :2])) > 0.05 * height
    stances, speeds = [], []
    for column, (label, _, _) in enumerate(contacts):
        row = 0
        while row < len(times):
            last = row
            while last + 1 < len(times) and planted[row, column] and planted[last + 1, column]:
                last += 1
            if last > row and times[last] - times[row] >= MIN_STANCE:
                # The foot rolls at either end of a stance, so long ones are judged inside them.
                a, b = (row + 1, last - 1) if last - row >= 6 else (row, last)
                stances.append((label, a, b, column))
                speeds += onward[a : b + 1, column].tolist()
            row = last + 1
    suggested = -float(np.median(speeds)) if speeds else None
    used = speed if speed is not None else 0.0 if carried else (suggested or 0.0)
    segments = []
    for label, a, b, column in stances:
        moved = positions[b, column, :2] - positions[a, column, :2]
        slide = float(np.linalg.norm(moved + used * (times[b] - times[a]) * forward[:2]))
        segments.append({"point": label, "samples": [a, b], "slide": round(slide, 5)})
    return {
        "stances": len(segments),
        "worst_slide": max((s["slide"] for s in segments), default=0.0),
        "segments": sorted(segments, key=lambda s: -s["slide"])[:12],
        "speed_used": round(used, 5),
        "suggested_travel_speed": None if suggested is None else round(suggested, 5),
        "in_place": not carried,
    }


def measurements(rig, action, setup):
    data = collect(rig, action, setup)
    times, height, forward = np.array(setup["times"]), setup["height"], setup["forward"]
    left = np.array([-forward[1], forward[0], 0.0])
    duration = float(times[-1])
    net = data["body"][-1] - data["body"][0]
    speeds = np.linalg.norm(np.gradient(data["body"], times, axis=0)[:, :2], axis=1)

    def moment(row):
        return {"frame": round(setup["frames"][row], 3), "time": round(float(times[row]), 5)}

    result = {
        "rate": setup["rate"],
        "samples": len(times),
        "duration": round(duration, 5),
        "height": round(height, 4),
        "seam": judge_seam(data, setup["root"], height),
        "root": {
            "from": setup["root"] or "object",
            "forward": round(float(net @ forward), 5),
            "left": round(float(net @ left), 5),
            "up": round(float(net[2]), 5),
            "turn": round(float(data["yaw"][-1]), 3),
            "speed": round(float(net @ forward) / duration, 5),
            "peak_speed": round(float(speeds.max()), 5),
        },
    }
    if setup["contacts"]:
        result["feet"] = judge_feet(
            data, setup["contacts"], times, forward, setup["contact"], height, setup["travel_speed"]
        )
        for segment in result["feet"]["segments"]:
            segment["frames"] = [moment(row)["frame"] for row in segment["samples"]]
            del segment["samples"]
    deep = setup["ground"] - data["lowest"]
    result["ground"] = {
        "level": round(setup["ground"], 5),
        "penetration": round(max(0.0, float(deep.max())), 5),
        **moment(int(np.argmax(deep))),
        "measured_on": data["ground_from"],
    }
    series = {"penetration": deep, "reach": {}, "depth": {}}
    result["reach"] = {}
    for name, positions in data["points"].items():
        away = positions - data["body"]
        ahead, distance = away @ forward, np.linalg.norm(away[:, :2], axis=1)
        row = int(np.argmax(ahead))
        result["reach"][name] = {
            "forward": round(float(ahead[row]), 5),
            **moment(row),
            "height": round(float(positions[row, 2] - setup["ground"]), 5),
            "distance": round(float(distance.max()), 5),
        }
        series["reach"][name] = ahead
    result["intersections"] = []
    limit = setup["depth_limit"] * height
    for name, found in data["depths"].items():
        depths = np.array([depth for depth, _ in found])
        row = int(np.argmax(depths))
        over = np.flatnonzero(depths > limit)
        series["depth"][name] = depths
        result["intersections"].append(
            {
                "item": name,
                "warning": bool(len(over)),
                "depth": round(max(0.0, float(depths[row])), 5) if math.isfinite(depths[row]) else 0.0,
                "bone": found[row][1] if depths[row] > 0 else None,
                **moment(row),
                "samples_over": len(over),
                "limit": round(limit, 5),
            }
        )
    return result, series, data


# --- requirements


def judge(requirements, measured, series, events, setup):
    """One check per requirement, each with the samples that broke it."""
    times, frames = np.array(setup["times"]), setup["frames"]
    checks = []

    def evidence(rows, values):
        rows = list(rows)
        chosen = (
            rows if len(rows) <= MAX_EVIDENCE else [rows[i * len(rows) // MAX_EVIDENCE] for i in range(MAX_EVIDENCE)]
        )
        return [
            {"frame": round(frames[r], 3), "time": round(float(times[r]), 5), "value": round(float(values[r]), 5)}
            for r in chosen
        ]

    def add(name, limits, actual, proof=()):
        ok = actual is not None and limits.get("min", -math.inf) - 1e-6 <= actual <= limits.get("max", math.inf) + 1e-6
        checks.append(
            {
                "requirement": name,
                "ok": ok,
                "expected": limits,
                "actual": actual,
                "evidence": [] if ok else list(proof),
            }
        )

    def above(values, limits):
        return evidence(np.flatnonzero(values > limits.get("max", math.inf)), values)

    if "duration" in requirements:
        add("duration", requirements["duration"], measured["duration"])
    if "speed" in requirements:
        feet = measured.get("feet")
        in_place = feet is None or feet["in_place"]
        speed = feet["speed_used"] if in_place and feet else measured["root"]["speed"]
        add("speed", requirements["speed"], speed)
    if "loop" in requirements:
        seam = measured["seam"]
        proof = [
            {"frame": frames[-1], "time": measured["duration"], "value": seam["degrees"], "bone": seam["worst_bone"]}
        ]
        checks.append(
            {
                "requirement": "loop",
                "ok": seam["closed"] == requirements["loop"],
                "expected": requirements["loop"],
                "actual": seam["closed"],
                "evidence": proof if seam["closed"] != requirements["loop"] else [],
            }
        )
    if "slide" in requirements:
        limits, feet = requirements["slide"], measured["feet"]
        proof = [
            {"frame": s["frames"][0], "end_frame": s["frames"][1], "value": s["slide"], "point": s["point"]}
            for s in feet["segments"]
            if s["slide"] > limits["max"]
        ]
        add("slide", limits, feet["worst_slide"] if feet["stances"] else None, proof)
    if "penetration" in requirements:
        limits = requirements["penetration"]
        add("penetration", limits, measured["ground"]["penetration"], above(series["penetration"], limits))
    if "intersection" in requirements:
        limits = requirements["intersection"]
        for item in measured["intersections"]:
            add(f"intersection:{item['item']}", limits, item["depth"], above(series["depth"][item["item"]], limits))
    if "turn" in requirements:
        add("turn", requirements["turn"], abs(measured["root"]["turn"]))
    for point, limits in requirements.get("reach", {}).items():
        values = series["reach"][point]
        if "max" in limits and values.max() > limits["max"]:
            proof = above(values, limits)
        else:
            proof = evidence([int(np.argmax(values))], values)
        add(f"reach:{point}", limits, measured["reach"][point]["forward"], proof)
    for rule in requirements.get("events", []):
        label = rule.get("name") or rule["type"]
        mine = [e for e in events if rule.get("type") in (None, e["type"]) and rule.get("name") in (None, e["name"])]
        low, high = rule.get("window", [-math.inf, math.inf])
        inside = [e for e in mine if low - 1e-6 <= e["time"] <= high + 1e-6]
        proof = [{"frame": e["frame"], "time": e["time"], "value": e["name"]} for e in mine if e not in inside]
        expected = {**rule["count"], **({"window": rule["window"]} if "window" in rule else {})}
        count = len(inside)
        # Events outside the window fail the rule too: a second hit after the active frames is a bug in the clip.
        ok = rule["count"].get("min", 0) <= count <= rule["count"].get("max", math.inf) and not proof
        checks.append(
            {
                "requirement": f"event:{label}",
                "ok": ok,
                "expected": expected,
                "actual": count,
                "evidence": [] if ok else proof[:MAX_EVIDENCE],
            }
        )
        if "reach" in rule:
            values = series["reach"][rule["reach"]["point"]]
            rows = [int(np.argmin(np.abs(times - e["time"]))) for e in inside]
            best = round(max((float(values[r]) for r in rows), default=-math.inf), 5) if rows else None
            add(f"event:{label}:reach", {"min": rule["reach"]["min"]}, best, evidence(rows, values))
    return checks


# --- the picture


def png_bytes(rgb):
    height, width = rgb.shape[:2]
    rows = np.concatenate([np.zeros((height, 1), np.uint8), rgb.reshape(height, width * 3)], axis=1)

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    body = zlib.compress(rows.tobytes(), 9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def strip(rig, action, setup, data, path, shots, marked):
    """Render the clip in a scene of its own, so the user's scene, camera and lights are not touched.

    A red bar marks a picture near a failed sample, a yellow one a picture near an event."""
    size = 200
    if "mcp_check_render" in globals():
        mcp_check_render(size, size, 100, frames=shots)
    if "mcp_output_path" in globals():
        path = mcp_output_path(path, (".png",))
    ends = np.concatenate([data["heads"], data["tails"], *(p[:, None] for p in data["points"].values())], axis=1)
    forward = Vector(setup["forward"])
    side = Vector((-forward.y, forward.x, 0.0))
    view = (forward * 0.75 + side * 0.65 + Vector((0, 0, 0.3))).normalized()
    # Every bone and measured point over the whole clip fits the picture, seen along the view.
    turn = view.to_track_quat("Z", "Y")
    seen = ends.reshape(-1, 3) @ np.array(turn.to_matrix())
    low, high = seen.min(axis=0), seen.max(axis=0)
    middle = turn @ Vector((low + high) / 2)
    reach = float((high - low).max()) + 0.3 * setup["height"]
    stage = bpy.data.scenes.new("mcp-motion-strip")
    made = []
    picks = [round(i * (len(setup["frames"]) - 1) / (shots - 1)) for i in range(shots)]
    sheet = np.zeros((size, size * shots, 3), np.uint8)
    actors = [
        rig,
        *setup["meshes"],
        *setup["equipment"],
        *(t for kind, t in setup["points"].values() if kind == "mesh"),
    ]
    actors += [obj for obj in bpy.data.objects if holder_of(rig, obj) and obj.type == "MESH"]
    try:
        for obj in dict.fromkeys(actors):
            stage.collection.objects.link(obj)
        camera = bpy.data.cameras.new("mcp-motion-strip")
        camera.type, camera.ortho_scale, camera.clip_end = "ORTHO", reach, reach * 20
        light = bpy.data.lights.new("mcp-motion-strip", "SUN")
        light.energy, light.angle = 3.0, 0.3
        world = bpy.data.worlds.new("mcp-motion-strip")
        made += [(bpy.data.cameras, camera), (bpy.data.lights, light), (bpy.data.worlds, world)]
        world.use_nodes = True
        for node in world.node_tree.nodes:
            if node.type == "BACKGROUND":
                node.inputs[0].default_value = (0.45, 0.5, 0.58, 1)
        eye = bpy.data.objects.new("mcp-motion-strip-eye", camera)
        lamp = bpy.data.objects.new("mcp-motion-strip-lamp", light)
        made += [(bpy.data.objects, eye), (bpy.data.objects, lamp)]
        for obj in (eye, lamp):
            stage.collection.objects.link(obj)
        eye.location = middle + view * reach * 3
        eye.rotation_euler = turn.to_euler()
        lamp.rotation_euler = (0.7, 0.2, eye.rotation_euler.z + 0.6)
        stage.camera, stage.world = eye, world
        render = stage.render
        render.engine, render.use_compositing, render.use_sequencer = "CYCLES", False, False
        render.resolution_x = render.resolution_y = size
        render.resolution_percentage = 100
        render.image_settings.file_format = "PNG"
        render.image_settings.color_mode = "RGB"
        stage.cycles.device, stage.cycles.samples, stage.cycles.seed = "CPU", 12, 0
        stage.cycles.use_denoising = False
        stage.view_settings.view_transform = "Standard"
        with playing(rig, action) as active, tempfile.TemporaryDirectory(prefix="mcp-motion-") as folder:
            for slot, pick in enumerate(picks):
                frame = setup["frames"][pick]
                # Blender 5.1 renders another scene at the active scene's frame, so both are moved.
                for scene in (active, stage):
                    scene.frame_set(math.floor(frame), subframe=min(frame - math.floor(frame), 0.99999))
                render.filepath = os.path.join(folder, f"{slot}.png")
                bpy.ops.render.render(write_still=True, scene=stage.name)
                image = bpy.data.images.load(render.filepath)
                try:
                    pixels = np.empty(size * size * image.channels, np.float32)
                    image.pixels.foreach_get(pixels)
                    shot = pixels.reshape(size, size, image.channels)[::-1, :, :3]
                finally:
                    bpy.data.images.remove(image)
                sheet[:, slot * size : (slot + 1) * size] = np.rint(np.clip(shot, 0, 1) * 255)
                sheet[:, slot * size] = 30
                near = (setup["frames"][-1] - setup["frames"][0]) / (shots - 1) / 2
                for row, (color, frames) in enumerate((((210, 50, 40), marked[0]), ((235, 190, 40), marked[1]))):
                    if any(abs(f - frame) <= near for f in frames):
                        sheet[row * 6 : row * 6 + 6, slot * size + 1 : (slot + 1) * size] = color
        descriptor, temporary = tempfile.mkstemp(prefix=".strip-", dir=os.path.dirname(path))
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(png_bytes(sheet))
        os.replace(temporary, path)
    finally:
        bpy.data.scenes.remove(stage)
        for source, item in reversed(made):
            source.remove(item)
    return {"path": path, "size": [size * shots, size], "frames": [round(setup["frames"][p], 3) for p in picks]}


# --- operations


def prepare(args, rig, action, start, end, fps):
    """Check everything the measuring needs before the clip is played."""
    meta = meta_of(action)
    rate = number(args.get("rate", fps), "rate", 1, 480)
    frames = sample_frames(start, end, fps, rate)
    if not 3 <= len(frames) <= MAX_SAMPLES:
        raise ValueError(f"The range and rate give {len(frames)} samples; 3 to {MAX_SAMPLES} are possible")
    root = args.get("root_motion", meta.get("root_motion") or None)
    if root is not None and root not in rig.data.bones:
        raise ValueError(f"No bone named '{root}' in '{rig.name}'")
    axis = args.get("forward", "-Y")
    if axis not in FORWARDS:
        raise ValueError("'forward' must be +X, -X, +Y or -Y")
    points = {}
    for name in names_of(args, "points", 16) or []:
        obj = bpy.data.objects.get(name)
        if name not in rig.data.bones and f"socket_{name}" not in rig.data.bones and obj and obj.type == "MESH":
            if not len(obj.data.vertices):
                raise ValueError(f"'{name}' has no vertices")
            points[name] = ("mesh", obj)
        else:
            points[name] = ("bone", bone_of(rig, name))
    equipment = [mesh_of(name, "equipment") for name in names_of(args, "equipment", 8) or []]
    height = rig_height(rig)
    meshes = [obj for obj in bound_meshes(rig) if obj not in equipment]
    chosen = {}
    item_points = {}
    if equipment:
        radii = capsules(rig, meshes)
        if not radii:
            raise ValueError("No mesh is bound to the rig, so there is no body to test equipment against")
        ignored = {bone_of(rig, name) for name in names_of(args, "ignore_bones", 200) or []}
        order = {bone.name: i for i, bone in enumerate(rig.pose.bones)}
        for obj in equipment:
            if not len(obj.data.vertices):
                raise ValueError(f"'{obj.name}' has no vertices")
            skip = ignored | held_by(rig, obj)
            chosen[obj.name] = [(order[name], name, radius) for name, radius in radii.items() if name not in skip]
            item_points[obj.name] = edge_points(obj, 0.02 * height)
    forward = rig.matrix_world.to_3x3() @ Vector(FORWARDS[axis])
    forward.z = 0
    if forward.length < 1e-6:
        raise ValueError("The figure's front points straight up or down in the world")
    ground = args.get("ground")
    speed = args.get("travel_speed")
    return {
        "frames": frames,
        "times": [(frame - start) / fps for frame in frames],
        "rate": round(rate, 5),
        "root": root,
        "forward": np.array(forward.normalized()),
        "points": points,
        "equipment": equipment,
        "meshes": meshes,
        "capsules": chosen,
        "item_points": item_points,
        "height": height,
        "contacts": contact_points(rig, find_feet(rig, names_of(args, "feet", 8))),
        "contact": number(args.get("contact_height", 0.03), "contact_height", 0.001, 0.2) * height,
        "depth_limit": number(args.get("depth_limit", 0.01), "depth_limit", 0, 1),
        "ground": rig.matrix_world.translation.z if ground is None else number(ground, "ground", -1e6, 1e6),
        "travel_speed": None if speed is None else number(speed, "travel_speed", 0, 1000),
    }


def write_events(args, rig, action, start, end, fps):
    fresh = read_events(args, rig, start, end, fps)
    mode = args.get("mode", "add")
    if mode not in ("add", "replace"):
        raise ValueError("'mode' must be add or replace")
    kept = {} if mode == "replace" else {(m.frame, m.name): None for m in action.pose_markers}
    details = {} if mode == "replace" else details_of(action)
    details = {key: item for key, item in details.items() if key in kept}
    for event in fresh:
        key = (event["frame"], event["name"])
        kept[key] = None
        details[key] = event
    if len(kept) > MAX_EVENTS:
        raise ValueError(f"A clip holds at most {MAX_EVENTS} events")
    for marker in list(action.pose_markers):
        action.pose_markers.remove(marker)
    for frame, name in sorted(kept):
        action.pose_markers.new(name).frame = frame
    meta = meta_of(action)
    meta["event_details"] = json.dumps([details[key] for key in sorted(details)], separators=(",", ":"))
    action["mcp_clip"] = meta


def gameplay_motion(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    operation = args.get("operation", "measure")
    if operation not in OPERATIONS:
        raise ValueError(f"'operation' must be one of {', '.join(OPERATIONS)}")
    rig = bpy.data.objects.get(text(args.get("armature"), "armature"))
    if rig is None or rig.type != "ARMATURE":
        raise ValueError(f"No armature object named '{args['armature']}'")
    if args.get("clip") is not None:
        action = bpy.data.actions.get(text(args["clip"], "clip"))
        if action is None:
            raise ValueError(f"No action named '{args['clip']}'")
    else:
        action = rig.animation_data.action if rig.animation_data else None
        if action is None:
            raise ValueError(f"'{rig.name}' plays no action: name a 'clip'")
    scene = bpy.context.scene
    fps = float(meta_of(action).get("fps", scene.render.fps / scene.render.fps_base))
    low, high = action.frame_range
    start = whole(args.get("frame_start", int(round(low))), "frame_start", -100000, 1000000)
    end = whole(args.get("frame_end", int(round(high))), "frame_end", -100000, 1000000)
    if end <= start:
        raise ValueError("The clip needs at least two frames")
    result = {"operation": operation, "armature": rig.name, "clip": action.name}
    result.update(fps=round(fps, 4), frame_range=[start, end], notes=[])
    if operation == "events":
        write_events(args, rig, action, start, end, fps)
        return {**result, "events": events_of(action, start, fps)}

    setup = prepare(args, rig, action, start, end, fps)
    needed = read_requirements(args, setup["points"]) if operation == "validate" else {}
    if "slide" in needed and not setup["contacts"]:
        raise ValueError("The slide requirement needs foot bones: name them in 'feet'")
    if "intersection" in needed and not setup["equipment"]:
        raise ValueError("The intersection requirement needs 'equipment'")
    path = picture_path(args["path"]) if args.get("path") is not None else None
    shots = whole(args.get("preview_frames", 6), "preview_frames", 2, 12)
    events = [e for e in events_of(action, start, fps) if start <= e["frame"] <= end]
    measured, series, data = measurements(rig, action, setup)
    result.update(measured, events=events)
    if any(item["warning"] for item in measured["intersections"]):
        result["notes"].append("Intersections are a sampled capsule approximation: check them in the engine")
    if not setup["contacts"]:
        result["notes"].append("No foot bones were found, so sliding was not measured")
    checks = []
    if operation == "validate":
        checks = judge(needed, measured, series, events, setup)
        failed = [check["requirement"] for check in checks if not check["ok"]]
        result.update(ok=not failed, checks=checks, failed=failed)
    if path is not None:
        wrong = [item["frame"] for check in checks for item in check["evidence"]]
        marked = (wrong, [event["frame"] for event in events])
        result["preview"] = strip(rig, action, setup, data, path, shots, marked)
    return result


try:
    __result__ = gameplay_motion(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
