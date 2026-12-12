"""Animate a humanoid rig: a walk, run, jump or idle with moving legs, arms, trunk, head, eyes and lids.

Args:
    armature (str): Armature with humanoid bone names (as made by humanoid-rig).
    motion (str): walk, run, jump or idle. Default: walk
    cycles (int): Strides (walk, run), jumps or idle periods, 1 to 50. Default: 2
    cycle_frames (int): Frames in one cycle, 8 to 400. Default: by motion, for the scene's frame rate
        (a walking stride takes 1.05 s, a running stride 0.7 s, a jump 1.7 s, an idle period 4 s)
    frame_start (int): Default: 1
    travel (bool): walk and run: move the root bone forward by what the planted feet cover. false keeps
        the figure in place, as a loop to move along a path yourself. Default: false
    distance (float): jump only: meters to cover in the air, 0 to 3. Default: 0
    energy (float): Multiplies the swing of legs, arms and trunk, 0.5 to 1.5. Default: 1
    gaze (bool): Glance around with the eyes, the head following, and blink. Needs the eyes and lids of
        face-parts on the rig; without them only the head turns. Default: true
    seed (int): Varies when and where the figure glances. Default: 0
    replace (bool): Replace the animation the rig and its eyes already have. Default: false (refused)

Result:
    armature, motion, action, frame_start, frame_end, cycle_frames, distance (meters covered, or that one
    stride would cover in place), animated (objects that got keys), loops and notes.

Joint angles follow measured gait: the heel strikes with a nearly straight knee, the foot lies flat while
the body passes over it, then the heel and the toes lift. Arms swing against the legs, the chest turns
against the hips and the head stays level. The hips are placed so that the lower foot always touches the
ground, which gives the rise and fall of a step; with travel the root also advances by exactly what the
planted foot covers, so feet do not slide. A jump crouches, swings the arms, leaves the ground for as long
as gravity allows for its height and lands through the toes.

Every frame is keyed on the bones (rotation, and location for hips and root), and on the eye and lid
objects when gaze is on. The last frame repeats the first pose, so frames frame_start to frame_end - 1 loop
(with gaze, the glances end before the last half second). Arms are first lowered from the rest pose to
hang at the sides. IK constraints would override the keys, so they are muted and named in the notes.
Fingers, when the rig has them, are slightly curled.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math
import random

import bpy
from mathutils import Quaternion, Vector

MOTIONS = {"walk": 1.05, "run": 0.7, "jump": 1.7, "idle": 4.0}  # seconds per cycle
X, Y, Z = Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1))
GRAVITY = 9.81
LID_CLOSES = 60  # degrees, as face-parts builds its lids
LEG = ("thigh", "shin", "foot", "toe")
ARM = ("upper_arm", "forearm", "hand")
FINGERS = tuple(f"{finger}_0{joint}" for finger in ("index", "middle", "ring", "pinky") for joint in (1, 2))
REQUIRED = ("hips", "spine", "chest", "neck", "head") + tuple(f"{bone}.{side}" for bone in LEG + ARM for side in "LR")

# (phase, degrees) through one stride of one leg, from its heel strike. pitch is the foot against the ground
# (positive lifts the toes); the ankle follows from it, so a planted foot is flat whatever hip and knee do.
WALK = {
    "hip": [(0.0, 28), (0.12, 22), (0.3, 2), (0.5, -11), (0.6, -4), (0.72, 16), (0.86, 30), (0.95, 30)],
    "knee": [(0.0, 5), (0.13, 17), (0.38, 5), (0.5, 10), (0.6, 38), (0.72, 62), (0.84, 34), (0.95, 4)],
    "pitch": [(0.0, 20), (0.09, 0), (0.4, 0), (0.5, -18), (0.62, -58), (0.74, -36), (0.88, 8), (0.96, 20)],
}
RUN = {
    "hip": [(0.0, 34), (0.2, 10), (0.4, -13), (0.55, 4), (0.75, 50), (0.9, 46)],
    "knee": [(0.0, 20), (0.15, 42), (0.38, 18), (0.5, 60), (0.65, 105), (0.8, 70), (0.93, 24)],
    "pitch": [(0.0, 6), (0.07, 0), (0.24, 0), (0.33, -30), (0.42, -70), (0.6, -60), (0.8, -12), (0.94, 6)],
}
# (time, degrees) through one jump; both legs do the same.
JUMP = {
    "hip": [
        (0, 0),
        (0.12, 15),
        (0.3, 80),
        (0.4, 12),
        (0.46, -4),
        (0.57, 38),
        (0.68, 22),
        (0.74, 28),
        (0.83, 72),
        (1, 0),
    ],
    "knee": [
        (0, 0),
        (0.12, 20),
        (0.3, 104),
        (0.4, 10),
        (0.46, 3),
        (0.57, 70),
        (0.68, 26),
        (0.74, 30),
        (0.83, 94),
        (1, 0),
    ],
    "pitch": [(0, 0), (0.3, 0), (0.38, -24), (0.45, -56), (0.57, -44), (0.69, -32), (0.74, -6), (0.78, 0), (1, 0)],
    "lean": [(0, 0), (0.3, 40), (0.43, -6), (0.57, 8), (0.72, 12), (0.83, 34), (1, 0)],
    "arm": [(0, 0), (0.14, 22), (0.3, -58), (0.45, 150), (0.57, 128), (0.7, 44), (0.83, 26), (1, 0)],
    "elbow": [(0, 8), (0.3, 28), (0.45, 16), (0.57, 36), (0.83, 44), (1, 8)],
}
FLIGHT = (0.45, 0.73)  # the part of a jump spent in the air


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def whole(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{label} must be an integer from {low} to {high}")
    return value


def curve(points, periodic):
    """A smooth curve through (position, value) points: it repeats after 1, or ends level at 0 and 1."""
    if periodic:
        points = [(points[-1][0] - 1, points[-1][1]), *points, (points[0][0] + 1, points[0][1])]
        points += [(points[2][0] + 1, points[2][1])]

    def slope(k):
        if not 0 < k < len(points) - 1:
            return 0.0
        return (points[k + 1][1] - points[k - 1][1]) / (points[k + 1][0] - points[k - 1][0])

    def at(position):
        if periodic:
            position %= 1.0
        k = max(i for i, (start, _value) in enumerate(points[:-1]) if start <= position or i == 0)
        (x0, y0), (x1, y1) = points[k], points[k + 1]
        width = x1 - x0
        t = min(max((position - x0) / width, 0.0), 1.0)
        return (
            (2 * t**3 - 3 * t**2 + 1) * y0
            + (t**3 - 2 * t**2 + t) * width * slope(k)
            + (-2 * t**3 + 3 * t**2) * y1
            + (t**3 - t**2) * width * slope(k + 1)
        )

    return at


def turn(axis, degrees):
    return Quaternion(axis, math.radians(degrees))


class Skeleton:
    """Rest positions and the order of the bones, to find where the feet are for a set of joint turns."""

    def __init__(self, rig):
        self.bones = rig.data.bones
        self.rest = {bone.name: bone.matrix_local.to_quaternion() for bone in self.bones}
        self.head = {bone.name: bone.head_local.copy() for bone in self.bones}
        self.contacts = []
        for side in "LR":
            foot, toe = self.bones[f"foot.{side}"], self.bones[f"toe.{side}"]
            heel = foot.head_local + (foot.head_local - foot.tail_local) * 0.3
            for bone, point in ((foot, heel), (foot, foot.tail_local), (toe, toe.tail_local)):
                self.contacts.append((bone.name, Vector((point.x, point.y, 0.0))))
        arm = self.bones["upper_arm.L"]
        along = (arm.tail_local - arm.head_local).normalized()
        down = Vector((math.sin(math.radians(7)), 0, -math.cos(math.radians(7))))
        self.hang = {"L": along.rotation_difference(down)}
        self.hang["R"] = Quaternion((self.hang["L"].w, self.hang["L"].x, -self.hang["L"].y, -self.hang["L"].z))
        self.curl = {}
        for side in "LR":
            if all(self.bones.get(f"{name}.{side}") for name in FINGERS):
                hand = self.bones[f"hand.{side}"]
                across = self.head[f"index_01.{side}"] - self.head[f"pinky_01.{side}"]
                lengthwise = (hand.tail_local - hand.head_local).normalized()
                palm = lengthwise.cross(across).normalized()
                if palm.x * hand.head_local.x > 0:
                    palm.negate()  # the palm faces the body
                self.curl[side] = lengthwise.cross(palm).normalized()

    def contact_points(self, turns):
        """Where heel, ball and toe tip of both feet are, with the hips at their rest place."""
        total, place = {}, {}
        for bone in self.bones:  # parents come first
            parent = bone.parent.name if bone.parent else None
            carried = total.get(parent, Quaternion())
            total[bone.name] = carried @ turns.get(bone.name, Quaternion())
            origin = place.get(parent, Vector())
            place[bone.name] = origin + carried @ (self.head[bone.name] - self.head.get(parent, Vector()))
        return [place[name] + total[name] @ (point - self.head[name]) for name, point in self.contacts]


def limbs(skeleton, turns, side, hip, knee, pitch, swing, elbow, pelvis, lifted):
    """One leg and one arm. Legs move in the plane of travel whatever the pelvis does."""
    turns[f"thigh.{side}"] = pelvis.inverted() @ turn(X, -hip)
    turns[f"shin.{side}"] = turn(X, knee)
    turns[f"foot.{side}"] = turn(X, -(knee - hip + pitch))
    # While the ball of the foot is down, the toes stay flat as the heel rises.
    turns[f"toe.{side}"] = turn(X, -(0.0 if lifted else min(max(-pitch, 0.0), 60.0)))
    hang = skeleton.hang[side]
    turns[f"upper_arm.{side}"] = turn(X, -swing) @ hang
    turns[f"forearm.{side}"] = hang.inverted() @ turn(X, -elbow) @ hang
    if side in skeleton.curl:
        for name in FINGERS:
            turns[f"{name}.{side}"] = Quaternion(skeleton.curl[side], math.radians(28 if name.endswith("1") else 34))


def gait(skeleton, table, phase, energy, running):
    """Joint turns in the armature's axes at one moment of a stride that starts at the right heel strike."""
    hip, knee, pitch = (curve(table[key], True) for key in ("hip", "knee", "pitch"))
    mean = sum(value for _at, value in table["hip"]) / len(table["hip"])
    wave = math.cos(math.tau * phase)
    yaw, roll = (8 if running else 5) * energy * wave, (3 if running else 4) * math.sin(math.tau * (phase - 0.02))
    pelvis = turn(Z, yaw) @ turn(Y, roll)
    lean = 9 if running else 2.5
    turns = {
        "hips": pelvis,
        "spine": turn(X, lean * 0.6) @ turn(Z, -yaw * 0.7) @ turn(Y, -roll * 0.8),
        "chest": turn(X, lean * 0.4) @ turn(Z, -yaw * (1.1 if running else 0.9)),
        "neck": turn(Z, yaw * 0.3) @ turn(X, -lean * 0.4),
        "head": turn(Z, yaw * 0.3) @ turn(X, -lean * 0.6),
    }
    for side, offset in (("R", 0.0), ("L", 0.5)):
        at = (phase + offset) % 1.0
        reach = math.cos(math.tau * at)
        if running:
            swing, elbow = (4 - 40 * reach) * energy, 82 - 14 * reach
        else:
            swing, elbow = (3 - 21 * reach) * energy, 17 - 12 * math.cos(math.tau * at - 0.5)
        lifted = at > (0.44 if running else 0.66)
        limbs(
            skeleton, turns, side, mean + (hip(at) - mean) * energy, knee(at), pitch(at), swing, elbow, pelvis, lifted
        )
    return turns


def jump(skeleton, time, energy):
    hip, knee, pitch, lean, arm, elbow = (
        curve(JUMP[key], False)(time) for key in ("hip", "knee", "pitch", "lean", "arm", "elbow")
    )
    lean *= energy
    turns = {
        "hips": Quaternion(),
        "spine": turn(X, lean * 0.6),
        "chest": turn(X, lean * 0.4),
        "neck": turn(X, -lean * 0.3),
        "head": turn(X, -lean * 0.35),
    }
    for side in "LR":
        limbs(skeleton, turns, side, hip, knee, pitch, arm * energy, elbow, Quaternion(), FLIGHT[0] < time < FLIGHT[1])
    return turns


def idle(skeleton, time, energy):
    breath, shift = math.sin(math.tau * time * 2), math.sin(math.tau * time) * energy
    pelvis = turn(Y, 2.2 * shift) @ turn(Z, 1.5 * shift)
    turns = {
        "hips": pelvis,
        "spine": turn(Y, -1.6 * shift) @ turn(X, 0.6 * breath),
        "chest": turn(Y, -0.8 * shift) @ turn(X, -1.2 * breath) @ turn(Z, -1.5 * shift),
        "neck": Quaternion(),
        "head": turn(X, 0.5 * breath),
    }
    for side, sign in (("R", 1), ("L", -1)):
        limbs(
            skeleton,
            turns,
            side,
            1.5 * shift * sign,
            3 + 2 * shift * sign,
            0,
            2 + 1.5 * breath,
            12 + breath,
            pelvis,
            False,
        )
    return turns


def glances(frames, rate, seed, calm):
    """Per frame: where the eyes point and the head turns to (yaw to the left, pitch down), and how far the lids close."""
    rng = random.Random(seed)
    targets, frame = [(0, 0.0, 0.0)], int(rate * rng.uniform(0.5, 0.9))
    while frame < frames - rate * 1.1:
        targets.append((frame, rng.uniform(-26, 26) * (0.5 if calm else 1), rng.uniform(-7, 9)))
        frame += int(rate * rng.uniform(1.1, 2.3))
    targets.append((max(targets[-1][0] + 2, int(frames - rate * 0.55)), 0.0, 0.0))
    blinks = {start for start, _yaw, _pitch in targets[1:]}
    frame = int(rate * rng.uniform(1.5, 2.5))
    while frame < frames - 4:
        blinks.add(frame)
        frame += int(rate * rng.uniform(2.2, 4.0))
    track, eyes, head = [], [0.0, 0.0], [0.0, 0.0]
    for index in range(frames + 1):
        aim = max((target for target in targets if target[0] <= index), key=lambda target: target[0])[1:]
        for k in range(2):
            eyes[k] += (aim[k] - eyes[k]) * 0.7  # the eyes jump there in two or three frames
            head[k] += (aim[k] * 0.55 - head[k]) * min(1.0, 5.0 / rate)  # the head follows with part of it
        closed = max((1.0, 0.85, 0.3)[index - start] if 0 <= index - start < 3 else 0.0 for start in blinks or {-9})
        track.append(((eyes[0] - head[0], eyes[1] - head[1]), tuple(head), closed))
    track[-1] = ((0.0, 0.0), (0.0, 0.0), 0.0)
    return track


def face_objects(rig):
    found = {}
    for child in rig.children:
        if child.parent_type == "BONE" and child.parent_bone == "head":
            for kind in ("Eye", "Lid"):
                for side in "LR":
                    if child.name.endswith(f"_{kind}.{side}"):
                        found[f"{kind}.{side}"] = child
    return found


def humanoid_motion(params):
    rig = bpy.data.objects.get(params.get("armature") or "")
    if rig is None or rig.type != "ARMATURE":
        raise ValueError(f"'{params.get('armature')}' is not an armature object")
    missing = [name for name in REQUIRED if rig.data.bones.get(name) is None]
    if missing:
        raise ValueError(f"'{rig.name}' lacks the bones {', '.join(missing[:6])}; build it with humanoid-rig")
    if rig.mode != "OBJECT":
        raise ValueError(f"'{rig.name}' must be in Object Mode")
    motion = params.get("motion", "walk")
    if motion not in MOTIONS:
        raise ValueError(f"motion must be one of {', '.join(MOTIONS)}")
    scene = bpy.context.scene
    rate = scene.render.fps / scene.render.fps_base
    cycles = whole(params.get("cycles", 2), "cycles", 1, 50)
    span = whole(params.get("cycle_frames", max(8, round(MOTIONS[motion] * rate))), "cycle_frames", 8, 400)
    start = whole(params.get("frame_start", 1), "frame_start", -100000, 100000)
    energy = number(params.get("energy", 1.0), "energy", 0.5, 1.5)
    distance = number(params.get("distance", 0.0), "distance", 0, 3)
    flags = {key: params.get(key, default) for key, default in (("travel", False), ("gaze", True), ("replace", False))}
    if not all(isinstance(value, bool) for value in flags.values()):
        raise ValueError("travel, gaze and replace must be true or false")
    if flags["travel"] and motion not in ("walk", "run"):
        raise ValueError("travel is for walk and run; a jump takes distance")
    if distance and motion != "jump":
        raise ValueError("distance is for jump; walk and run take travel")
    seed = whole(params.get("seed", 0), "seed", 0, 1000000)
    face = face_objects(rig) if flags["gaze"] else {}
    animated = [rig, *face.values()]
    busy = [item.name for item in animated if item.animation_data and item.animation_data.action]
    if busy and not flags["replace"]:
        raise ValueError(f"Already animated: {', '.join(busy)}; pass replace=true to replace it")

    for item in animated:
        if item.animation_data and item.animation_data.action:
            stale = item.animation_data.action
            item.animation_data.action = None
            if stale.users == 0:
                bpy.data.actions.remove(stale)
    solvers = [c for bone in rig.pose.bones for c in bone.constraints if c.type == "IK" and not c.mute]
    for constraint in solvers:
        constraint.mute = True
    skeleton = Skeleton(rig)
    names = sorted({*REQUIRED, *(f"{name}.{side}" for side in skeleton.curl for name in FINGERS)})
    for bone in rig.pose.bones:
        bone.rotation_mode = "QUATERNION"
        bone.rotation_quaternion, bone.location = Quaternion(), Vector()
    hips, root = rig.pose.bones["hips"], rig.pose.bones.get("root")
    to_hips = rig.data.bones["hips"].matrix_local.to_3x3().inverted()
    frames = cycles * span
    track = glances(frames, rate, seed, motion == "jump") if flags["gaze"] else None
    seconds = span / rate
    in_air = (FLIGHT[1] - FLIGHT[0]) * seconds

    def standing(turns):
        """The lowest of the feet's points and how far it is behind the place where it stands at rest."""
        points = skeleton.contact_points(turns)
        lowest = min(range(len(points)), key=lambda k: points[k].z)
        return points, lowest, points[lowest].y - skeleton.contacts[lowest][1].y

    # A jump keeps its feet where they stand: the hips move back over them as the knees bend.
    takeoff, landing = (standing(jump(skeleton, time, energy))[2] for time in FLIGHT)
    previous, before, covered, last = None, None, 0.0, {}
    for index in range(frames + 1):
        time = (index % span) / span
        if motion == "jump":
            turns = jump(skeleton, time, energy)
        elif motion == "idle":
            turns = idle(skeleton, time, energy)
        else:
            turns = gait(skeleton, RUN if motion == "run" else WALK, time, energy, motion == "run")
        if track:
            (_eyes, (yaw, pitch), _closed) = track[index]
            turns["neck"] = turn(Z, yaw * 0.4) @ turn(X, pitch * 0.4) @ turns["neck"]
            turns["head"] = turn(Z, yaw * 0.6) @ turn(X, pitch * 0.6) @ turns["head"]
        points, lowest, back = standing(turns)
        offset = Vector((0.0, 0.0, -points[lowest].z))
        if motion == "jump":
            part = min(max((time - FLIGHT[0]) / (FLIGHT[1] - FLIGHT[0]), 0.0), 1.0)
            if 0 < part < 1:
                back = takeoff + (landing - takeoff) * part
                offset.z += GRAVITY * in_air**2 / 2 * part * (1 - part)
            covered = (index // span + part) * distance
            offset.y = -back - covered
        elif motion != "idle":
            if previous is not None:
                # The body advances by what the planted point moved back under it.
                covered += points[previous].y - before[previous].y
            previous, before = lowest, points
            if motion == "walk":
                offset.x = -0.018 * math.sin(math.tau * time)  # over the standing leg
        frame = start + index
        hips.location = to_hips @ offset
        hips.keyframe_insert("location", frame=frame)
        if root and flags["travel"]:
            root.location = rig.data.bones["root"].matrix_local.to_3x3().inverted() @ Vector((0, -covered, 0))
            root.keyframe_insert("location", frame=frame)
        for name in names:
            bone = rig.pose.bones[name]
            rest = skeleton.rest[name]
            value = rest.inverted() @ turns.get(name, Quaternion()) @ rest
            if name in last and value.dot(last[name]) < 0:
                value.negate()  # the same turn, on the side of the previous key
            last[name] = value
            bone.rotation_quaternion = value
            bone.keyframe_insert("rotation_quaternion", frame=frame)
        if track:
            (yaw, pitch), _head, closed = track[index]
            for key, item in face.items():
                if key.startswith("Eye"):
                    item.rotation_euler = (math.radians(pitch), 0.0, math.radians(yaw))
                else:  # a lid also follows the eye down
                    item.rotation_euler = (math.radians(LID_CLOSES * closed + max(pitch, 0.0) * 0.6), 0.0, 0.0)
                item.keyframe_insert("rotation_euler", frame=frame)
    action = rig.animation_data.action
    action.name = f"{rig.name}_{motion.title()}"
    for item in face.values():
        item.animation_data.action.name = f"{item.name}_{motion.title()}"
    scene.frame_set(scene.frame_current)
    notes = [f"Muted {len(solvers)} IK constraints, which would override the keys"] if solvers else []
    if flags["gaze"] and not face:
        notes.append("No eyes or lids from face-parts on the head bone: only the head glances")
    if motion in ("walk", "run") and not flags["travel"]:
        notes.append(f"In place: one stride would cover {covered / cycles:.2f} m; pass travel=true to move the root")
    return {
        "armature": rig.name,
        "motion": motion,
        "action": action.name,
        "frame_start": start,
        "frame_end": start + frames,
        "cycle_frames": span,
        "distance": round(covered, 3),
        "animated": [item.name for item in animated],
        "loops": not (motion in ("walk", "run") and flags["travel"]) and not distance,
        "notes": notes,
    }


try:
    __result__ = humanoid_motion(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
