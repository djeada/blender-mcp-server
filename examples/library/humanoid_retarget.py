"""Compare two humanoid skeletons, and carry a clip from one armature onto the other.

The two rigs need not share proportions, bone roll or even a rest pose, but their bones must correspond. Each rig's
bones are recognised by the naming scheme they follow (this project's humanoid-rig, Mixamo, the Unreal mannequin or
Rigify's human metarig; see SCHEMES) and the same part of the body is paired with the same part, whatever it is
called; other bones with the same name correspond too, and bone_map adds or overrides pairs. "compare" reports what
differs before anything is baked; "retarget" plays the clip on the source, works out the target's pose in every frame
and keys it on the target.

Args:
    operation (str): compare or retarget. Default: compare
    source (str): Armature that plays the clip. Required
    target (str): Armature that receives it. Required
    clip (str): retarget: the action to carry over. Default: the source's current action
    name (str): retarget: name for the new action. Default: the target's name and the clip's
    naming (str): auto or exact. auto recognises each rig's naming scheme and pairs the same body parts; exact pairs only
        bones with identical names. Default: auto
    bone_map (dict): {source bone: target bone}, for bones the schemes do not pair. It always wins
    rest (str): match or keep. match: each target bone is first turned to point where the source's does at rest,
        so a T-posed source drives an A-posed target correctly. keep: the clip's turns from rest are added to
        the target's own rest pose. Default: match
    scale (float): retarget: how far the target moves where the clip moves bones, as a multiple (hips and root travel).
        Default: the target's hips height over the source's
    replace (bool): retarget: replace the animation the target already has. Default: false (refused)

Result (every operation gives operation, source, target):
    compare: naming (the scheme found on each rig), mapped, unmapped_source, unmapped_target, canonical (the humanoid
        parts, named as humanoid-rig names them, that the source lacks and that have no partner on the target), bones
        (source, target, direction_degrees, twist_degrees, length_ratio, parent_ok), hierarchy_ok, height_ratio,
        scale, rest_difference_degrees, worst_bone, ok and warnings.
    retarget: naming, clip, action, frame_range, frames, mapped, unmapped_source, unmapped_target, location_bones,
        scale, rest, rest_correction_degrees, worst_bone, muted_ik and notes.

A bone's pose is judged in the armature's own space, so a pose means the same on both rigs. The clip's turn of each
bone from its rest orientation, in that space, is applied to the target bone's rest orientation (turned to the
source's first, with rest match): the arm that swings 40 degrees forward on the source swings 40 degrees forward on
the target, whatever either bone's roll. Only bones the clip moves in location (the hips and the root, usually) are
placed: where each is at the target's rest, plus how far the source's moved from its own, times scale. Bones with no
partner keep their rest pose and follow their parents. Scale, shear and constraints on the target are not
transferred (IK constraints on the target are muted and named in the notes, as humanoid-motion does).
The new action carries the clip's loop flag, rate, license and events, and says where it came from.
The source's action, slot and the scene's frame are put back.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import contextlib
import math
import re

import bpy
from mathutils import Matrix, Quaternion, Vector

OPERATIONS = ("compare", "retarget")
KNOWN = {"operation", "source", "target", "clip", "name", "bone_map", "naming", "rest", "scale", "replace"}
NAMINGS = ("auto", "exact")
CANONICAL = ("hips", "spine", "chest", "neck", "head") + tuple(
    f"{bone}.{side}" for bone in ("upper_arm", "forearm", "hand", "thigh", "shin", "foot", "toe") for side in "LR"
)
MIN_RECOGNISED = 6  # parts a rig must show before it counts as following a scheme


def _scheme(prefix, fold, trunk, sides, limbs, root=()):
    """One naming scheme: the names (several where versions differ; the first that exists wins) of every part."""
    parts = {"root": root, **trunk}
    for side, word in sides.items():
        for part, pattern in limbs.items():
            parts[f"{part}.{side}"] = (pattern.format(side=word),)
    return {"prefix": re.compile(prefix) if prefix else None, "fold": fold, "parts": parts}


# Parts are named as humanoid-rig names them. "chest" is the bone the shoulders hang from, and the bones between it and
# the hips that a scheme has more of than humanoid-rig does are left unpaired.
SCHEMES = {
    "humanoid-rig": _scheme(
        None,
        False,
        {part: (part,) for part in ("hips", "spine", "chest", "neck", "head")},
        {"L": "L", "R": "R"},
        {
            part: part + ".{side}"
            for part in ("shoulder", "upper_arm", "forearm", "hand", "thumb", "thigh", "shin", "foot", "toe")
        },
        root=("root",),
    ),
    # The bone list Mixamo documents for its auto-rigged characters, with or without the "mixamorig:" prefix.
    "mixamo": _scheme(
        r"^mixamorig\d*[:_]?",
        True,
        {"hips": ("Hips",), "spine": ("Spine",), "chest": ("Spine2",), "neck": ("Neck",), "head": ("Head",)},
        {"L": "Left", "R": "Right"},
        {
            "shoulder": "{side}Shoulder",
            "upper_arm": "{side}Arm",
            "forearm": "{side}ForeArm",
            "hand": "{side}Hand",
            "thumb": "{side}HandThumb1",
            "thigh": "{side}UpLeg",
            "shin": "{side}Leg",
            "foot": "{side}Foot",
            "toe": "{side}ToeBase",
        },
    ),
    # Unreal's mannequin skeleton: three spine bones in UE4, five in UE5 (the highest carries the shoulders).
    "unreal": _scheme(
        None,
        True,
        {
            "hips": ("pelvis",),
            "spine": ("spine_01",),
            "chest": ("spine_05", "spine_04", "spine_03"),
            "neck": ("neck_01",),
            "head": ("head",),
        },
        {"L": "l", "R": "r"},
        {
            "shoulder": "clavicle_{side}",
            "upper_arm": "upperarm_{side}",
            "forearm": "lowerarm_{side}",
            "hand": "hand_{side}",
            "thumb": "thumb_01_{side}",
            "thigh": "thigh_{side}",
            "shin": "calf_{side}",
            "foot": "foot_{side}",
            "toe": "ball_{side}",
        },
        root=("root",),
    ),
    # Rigify's human metarig, which calls the pelvis "spine"; its spine.003 carries the shoulders.
    "rigify": _scheme(
        None,
        False,
        {
            "hips": ("spine",),
            "spine": ("spine.001",),
            "chest": ("spine.003",),
            "neck": ("spine.004",),
            "head": ("spine.006",),
        },
        {"L": "L", "R": "R"},
        {
            "shoulder": "shoulder.{side}",
            "upper_arm": "upper_arm.{side}",
            "forearm": "forearm.{side}",
            "hand": "hand.{side}",
            "thumb": "thumb.01.{side}",
            "thigh": "thigh.{side}",
            "shin": "shin.{side}",
            "foot": "foot.{side}",
            "toe": "toe.{side}",
        },
    ),
}
MAX_BONES = 500
MAX_FRAMES = 5000
MAX_REPORT = 200
WARN_DEGREES = 10.0
LOCATION = re.compile(r'^pose\.bones\["([^"\\]{1,63})"\]\.location$')


# --- arguments


def read_arguments(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    operation = args.get("operation", "compare")
    if operation not in OPERATIONS:
        raise ValueError(f"'operation' must be one of {', '.join(OPERATIONS)}")
    wanted = {"operation": operation}
    for key in ("source", "target"):
        if not isinstance(args.get(key), str) or not 1 <= len(args[key]) <= 63:
            raise ValueError(f"'{key}' must be the name of an armature object")
        wanted[key] = args[key]
    if wanted["source"] == wanted["target"]:
        raise ValueError("'source' and 'target' must be different armatures")
    for key in ("clip", "name"):
        if args.get(key) is not None:
            if not isinstance(args[key], str) or not 1 <= len(args[key]) <= 63:
                raise ValueError(f"'{key}' must be text of 1 to 63 characters")
            wanted[key] = args[key]
    naming = args.get("naming", "auto")
    if naming not in NAMINGS:
        raise ValueError(f"'naming' must be one of {', '.join(NAMINGS)}")
    wanted["naming"] = naming
    mapping = args.get("bone_map", {})
    if not isinstance(mapping, dict) or len(mapping) > MAX_BONES:
        raise ValueError("'bone_map' must be {source bone: target bone}")
    for key, value in mapping.items():
        if not isinstance(key, str) or not isinstance(value, str) or not key or not value:
            raise ValueError("'bone_map' must be {source bone: target bone}, both names")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("'bone_map' sends two source bones to one target bone")
    wanted["bone_map"] = dict(mapping)
    rest = args.get("rest", "match")
    if rest not in ("match", "keep"):
        raise ValueError("'rest' must be match or keep")
    wanted["rest"] = rest
    if args.get("scale") is not None:
        value = args["scale"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError("'scale' must be a number")
        if not 0.01 <= value <= 100:
            raise ValueError("'scale' must be 0.01 to 100")
        wanted["scale"] = float(value)
    if not isinstance(args.get("replace", False), bool):
        raise ValueError("'replace' must be true or false")
    wanted["replace"] = args.get("replace", False)
    return wanted


# --- the two skeletons


def armature_of(name, label):
    rig = bpy.data.objects.get(name)
    if rig is None or rig.type != "ARMATURE":
        raise ValueError(f"No armature object named '{name}' for the {label}")
    if len(rig.data.bones) > MAX_BONES:
        raise ValueError(f"'{name}' has more than {MAX_BONES} bones")
    return rig


def depth(bone):
    count = 0
    while bone.parent is not None:
        bone, count = bone.parent, count + 1
    return count


def ordered(rig):
    """The rig's bones, parents before children."""
    return sorted(rig.data.bones, key=lambda bone: (depth(bone), bone.name))


def identify(rig, naming):
    """(scheme, {part: bone name}): the naming scheme that accounts for the most of the rig's bones."""
    best = ("unknown", {})
    for name, scheme in SCHEMES.items():
        if naming == "exact" and name != "humanoid-rig":
            continue
        index = {}
        for bone in sorted(rig.data.bones, key=lambda item: item.name):
            key = scheme["prefix"].sub("", bone.name) if scheme["prefix"] else bone.name
            index.setdefault(key.casefold() if scheme["fold"] else key, bone.name)
        found = {}
        for part, candidates in scheme["parts"].items():
            for candidate in candidates:
                hit = index.get(candidate.casefold() if scheme["fold"] else candidate)
                if hit is not None:
                    found[part] = hit
                    break
        if len(found) > len(best[1]) and len(found) >= MIN_RECOGNISED:
            best = (name, found)
    return best


def pairs_of(source, target, explicit, naming="auto"):
    """{target bone: source bone} for every pair: the map first, then the same body part, then the same name."""
    for key, value in explicit.items():
        if key not in source.data.bones:
            raise ValueError(f"'bone_map' names a source bone that '{source.name}' does not have: '{key}'")
        if value not in target.data.bones:
            raise ValueError(f"'bone_map' names a target bone that '{target.name}' does not have: '{value}'")
    found = {value: key for key, value in explicit.items()}
    used = set(explicit)
    clash = set()
    if naming == "auto":
        parts_s, parts_t = identify(source, naming)[1], identify(target, naming)[1]
        for part, t_name in parts_t.items():
            s_name = parts_s.get(part)
            if s_name is not None and t_name not in found and s_name not in used:
                found[t_name] = s_name
                used.add(s_name)
        # a name that means one part in one rig and another in the other (Rigify's "spine" is the hips) is no partner
        part_s, part_t = {n: p for p, n in parts_s.items()}, {n: p for p, n in parts_t.items()}
        clash = {name for name in part_s if name in part_t and part_s[name] != part_t[name]}
    for bone in ordered(target):
        if bone.name not in found and bone.name in source.data.bones and bone.name not in used | clash:
            found[bone.name] = bone.name
            used.add(bone.name)
    return found


def schemes(source, target, naming):
    return {"source": identify(source, naming)[0], "target": identify(target, naming)[0]}


def direction(bone):
    return (bone.tail_local - bone.head_local).normalized()


def rest_rotation(bone):
    return bone.matrix_local.to_3x3().normalized().to_quaternion()


def aligned(s_bone, t_bone, rest):
    """The orientation the target bone starts from: its own at rest, or turned to point where the source's does."""
    own = rest_rotation(t_bone)
    return direction(t_bone).rotation_difference(direction(s_bone)) @ own if rest == "match" else own


def degrees(quaternion):
    return math.degrees(quaternion.angle)


def height(rig):
    return max(max(b.head_local.z, b.tail_local.z) for b in rig.data.bones)


def hips_ratio(source, target, pairs):
    """How tall the target's hips are against the source's: the natural scale for the clip's travel."""
    hips = identify(source, "auto")[1].get("hips")
    for t_name, s_name in pairs.items():
        if s_name == hips:
            low, high = source.data.bones[s_name].head_local.z, target.data.bones[t_name].head_local.z
            if low > 1e-6:
                return high / low
    return height(target) / max(height(source), 1e-6)


def nearest_paired(bone, paired):
    """The name of the nearest ancestor of the bone that has a partner, or None."""
    parent = bone.parent
    while parent is not None and parent.name not in paired:
        parent = parent.parent
    return parent.name if parent is not None else None


def survey(source, target, pairs):
    """Per pair: how the target's rest differs from the source's, and whether the parents correspond."""
    reverse = {s: t for t, s in pairs.items()}
    rows = []
    for t_name, s_name in pairs.items():
        s_bone, t_bone = source.data.bones[s_name], target.data.bones[t_name]
        # the nearest ancestors that have partners must be partners (a bone one rig has and the other lacks may lie between)
        s_above, t_above = nearest_paired(s_bone, reverse), nearest_paired(t_bone, pairs)
        parent_ok = s_above is None or t_above is None or reverse[s_above] == t_above
        aim = aligned(s_bone, t_bone, "match")
        rows.append(
            {
                "source": s_name,
                "target": t_name,
                "direction_degrees": round(math.degrees(direction(s_bone).angle(direction(t_bone), 0.0)), 3),
                "twist_degrees": round(degrees(rest_rotation(s_bone).rotation_difference(aim)), 3),
                "length_ratio": round(t_bone.length / max(s_bone.length, 1e-9), 4),
                "parent_ok": parent_ok,
            }
        )
    return rows


# --- compare


def comparing(wanted):
    source, target = armature_of(wanted["source"], "source"), armature_of(wanted["target"], "target")
    pairs = pairs_of(source, target, wanted["bone_map"], wanted["naming"])
    rows = survey(source, target, pairs)
    mapped_sources = set(pairs.values())
    reverse = {s: t for t, s in pairs.items()}
    # The humanoid parts (named as humanoid-rig names them): ones the source lacks, and ones with no partner on the target.
    parts = identify(source, wanted["naming"])[1]
    canonical = {
        "source_missing": [name for name in CANONICAL if name not in parts],
        "target_missing": [name for name in CANONICAL if name in parts and parts[name] not in reverse],
    }
    worst = max(rows, key=lambda row: row["direction_degrees"], default=None)
    wrong_parents = [row["target"] for row in rows if not row["parent_ok"]]
    far = [row for row in rows if row["direction_degrees"] > WARN_DEGREES]
    warnings = []
    if not rows:
        warnings.append("No bone has a partner: name them in bone_map")
    if wrong_parents:
        warnings.append(f"The parents of {', '.join(wrong_parents[:6])} do not correspond between the rigs")
    if canonical["source_missing"] or canonical["target_missing"]:
        missing = sorted(set(canonical["source_missing"]) | set(canonical["target_missing"]))
        warnings.append(f"Humanoid bones with no partner: {', '.join(missing[:8])}")
    if far:
        warnings.append(
            f"{len(far)} bones rest more than {WARN_DEGREES:g} degrees apart (up to {worst['direction_degrees']:g} at "
            f"{worst['target']}): rest match turns each target bone to the source's before the clip's turns are added"
        )
    return {
        "operation": "compare",
        "source": source.name,
        "target": target.name,
        "naming": schemes(source, target, wanted["naming"]),
        "mapped": len(rows),
        "unmapped_source": sorted(b.name for b in source.data.bones if b.name not in mapped_sources),
        "unmapped_target": sorted(b.name for b in target.data.bones if b.name not in pairs),
        "canonical": canonical,
        "bones": rows[:MAX_REPORT],
        "hierarchy_ok": not wrong_parents,
        "height_ratio": round(height(target) / max(height(source), 1e-9), 4),
        "scale": round(hips_ratio(source, target, pairs), 4),
        "rest_difference_degrees": worst["direction_degrees"] if worst else 0.0,
        "worst_bone": worst["target"] if worst else None,
        "ok": bool(rows) and not wrong_parents and not canonical["source_missing"] and not canonical["target_missing"],
        "warnings": warnings,
    }


# --- actions across Blender versions


def slot_for(action, holder):
    slots = list(getattr(action, "slots", None) or [])
    if not slots:
        return None
    anim = holder.animation_data
    if anim is not None and anim.action == action and getattr(anim, "action_slot", None) in slots:
        return anim.action_slot
    for slot in slots:
        if slot.identifier == "OB" + holder.name:
            return slot
    for slot in slots:
        if slot.target_id_type in ("OBJECT", "UNSPECIFIED"):
            return slot
    return slots[0]


def curves_of(action, holder):
    layers = getattr(action, "layers", None)
    if layers is not None and len(layers):
        slot = slot_for(action, holder)
        found = []
        for layer in layers:
            for strip in layer.strips:
                bag = strip.channelbag(slot) if slot is not None and hasattr(strip, "channelbag") else None
                if bag is not None:
                    found.extend(bag.fcurves)
        return found
    legacy = getattr(action, "fcurves", None)
    return list(legacy) if legacy is not None else []


def play(rig, action):
    anim = rig.animation_data or rig.animation_data_create()
    anim.action = action
    if hasattr(anim, "action_slot") and getattr(action, "slots", None):
        chosen = slot_for(action, rig)
        if anim.action_slot != chosen:
            anim.action_slot = chosen


def located_bones(action, holder):
    """Bones whose location the clip keys."""
    return {m.group(1) for fc in curves_of(action, holder) if (m := LOCATION.match(fc.data_path))}


def clip_range(action):
    low, high = action.frame_range
    return int(round(low)), int(round(high))


# --- retarget


def retargeting(wanted):
    source, target = armature_of(wanted["source"], "source"), armature_of(wanted["target"], "target")
    scene = bpy.context.scene
    anim = source.animation_data
    if "clip" in wanted:
        action = bpy.data.actions.get(wanted["clip"])
        if action is None:
            raise ValueError(f"No action named '{wanted['clip']}'")
    elif anim is not None and anim.action is not None:
        action = anim.action
    else:
        raise ValueError(f"'{source.name}' plays no action: name the clip")
    pairs = pairs_of(source, target, wanted["bone_map"], wanted["naming"])
    if not pairs:
        raise ValueError("No bone has a partner: the rigs share no bone names or naming scheme; give bone_map")
    if target.mode != "OBJECT" or source.mode != "OBJECT":
        raise ValueError("Both armatures must be in Object Mode")
    animated = {
        m.group(1) for fc in curves_of(action, source) if (m := re.match(r'^pose\.bones\["([^"\\]+)"\]', fc.data_path))
    }
    if not animated & set(pairs.values()):
        raise ValueError(f"'{action.name}' keys none of the bones that have a partner on '{target.name}'")
    start, end = clip_range(action)
    if end - start + 1 > MAX_FRAMES:
        raise ValueError(f"The clip runs {end - start + 1} frames; the limit is {MAX_FRAMES}")
    own_target = target.animation_data
    if own_target is not None and own_target.action is not None and not wanted["replace"]:
        raise ValueError(f"'{target.name}' already plays '{own_target.action.name}'; pass replace to replace it")
    stem = action.name[len(source.name) + 1 :] if action.name.startswith(source.name + "_") else action.name
    new_name = wanted.get("name", f"{target.name}_{stem}")
    if len(new_name) > 63:
        raise ValueError(f"The new action's name '{new_name}' is longer than 63 characters: give name")
    if new_name in bpy.data.actions and not (
        own_target is not None and own_target.action == bpy.data.actions[new_name]
    ):
        raise ValueError(f"Another action is already named '{new_name}'")
    ratio = wanted.get("scale", hips_ratio(source, target, pairs))
    moves = located_bones(action, source)
    reverse = {s: t for t, s in pairs.items()}
    order = ordered(target)
    s_rest = {s: rest_rotation(source.data.bones[s]) for s in pairs.values()}
    virtual = {t: aligned(source.data.bones[s], target.data.bones[t], wanted["rest"]) for t, s in pairs.items()}
    worst_turn, worst_bone = 0.0, None
    for t_name in pairs:
        turn = degrees(rest_rotation(target.data.bones[t_name]).rotation_difference(virtual[t_name]))
        if turn > worst_turn:
            worst_turn, worst_bone = turn, t_name

    # everything is checked; from here on the state is put back whatever happens
    before_action = anim.action if anim else None
    before_slot = getattr(anim, "action_slot", None) if anim else None
    made_animation_data = anim is None
    before_frame = scene.frame_current
    old_action = own_target.action if own_target is not None else None
    solvers = [c for bone in target.pose.bones for c in bone.constraints if c.type == "IK" and not c.mute]
    made = None
    old_name = old_action.name if old_action is not None else None
    try:
        for constraint in solvers:
            constraint.mute = True
        if own_target is not None and old_action is not None:
            own_target.action = None
            if old_name == new_name:
                old_action.name = f"{old_name[:50]}.replaced"  # so that the new action can have the name
        for t_name in pairs:
            bone = target.pose.bones[t_name]
            bone.rotation_mode = "QUATERNION"
            bone.rotation_quaternion, bone.location = Quaternion(), Vector()
        play(source, action)
        last = {}
        for frame in range(start, end + 1):
            scene.frame_set(frame)
            evaluated = source.evaluated_get(bpy.context.evaluated_depsgraph_get())
            posed = {s: evaluated.pose.bones[s].matrix.copy() for s in pairs.values()}
            world = {}
            for bone in order:
                parent = bone.parent
                rest_offset = parent.matrix_local.inverted() @ bone.matrix_local if parent else bone.matrix_local.copy()
                base = (world[parent.name] if parent else Matrix.Identity(4)) @ rest_offset
                q, place = Quaternion(), Vector()
                if bone.name in pairs:
                    s_name = pairs[bone.name]
                    turn = posed[s_name].to_3x3().normalized().to_quaternion() @ s_rest[s_name].inverted()
                    q = base.to_3x3().normalized().to_quaternion().inverted() @ (turn @ virtual[bone.name])
                    if bone.name in last and q.dot(last[bone.name]) < 0:
                        q.negate()
                    last[bone.name] = q
                    if s_name in moves:
                        s_bone = source.data.bones[s_name]
                        goal = bone.head_local + ratio * (posed[s_name].translation - s_bone.head_local)
                        place = base.inverted() @ goal
                    pose_bone = target.pose.bones[bone.name]
                    pose_bone.rotation_quaternion = q
                    pose_bone.keyframe_insert("rotation_quaternion", frame=frame)
                    if s_name in moves:
                        pose_bone.location = place
                        pose_bone.keyframe_insert("location", frame=frame)
                world[bone.name] = base @ Matrix.Translation(place) @ q.to_matrix().to_4x4()
        made = target.animation_data.action
        made.name = new_name
        made.use_cyclic = action.use_cyclic
        meta = dict(action["mcp_clip"].to_dict()) if "mcp_clip" in action else {}
        meta["source"] = f"retargeted from {source.name} '{action.name}'" + (
            f" ({meta['source']})" if meta.get("source") else ""
        )
        meta["source"] = meta["source"][:200]
        if meta.get("root_motion") in reverse:
            meta["root_motion"] = reverse[meta["root_motion"]]
        else:
            meta.pop("root_motion", None)
        made["mcp_clip"] = meta
        if action.use_frame_range:
            made.use_frame_range = True
            made.frame_start, made.frame_end = action.frame_start, action.frame_end
        for marker in action.pose_markers:
            made.pose_markers.new(marker.name).frame = marker.frame
    except BaseException:
        if made is None and target.animation_data is not None:
            with contextlib.suppress(Exception):
                bad = target.animation_data.action
                target.animation_data.action = old_action
                if old_action is not None:
                    old_action.name = old_name
                if bad is not None and bad != old_action and bad.users == 0:
                    bpy.data.actions.remove(bad)
        for constraint in solvers:
            constraint.mute = False
        raise
    finally:
        with contextlib.suppress(Exception):
            if made_animation_data:
                source.animation_data_clear()
            else:
                source.animation_data.action = before_action
                if (
                    before_slot is not None
                    and hasattr(source.animation_data, "action_slot")
                    and before_action is not None
                ):
                    source.animation_data.action_slot = before_slot
        scene.frame_set(before_frame)
    if old_action is not None and old_action != made and old_action.users == 0:
        bpy.data.actions.remove(old_action)
    notes = (
        [f"Muted {len(solvers)} IK constraints on '{target.name}', which would override the keys"] if solvers else []
    )
    kinds = schemes(source, target, wanted["naming"])
    if kinds["source"] != kinds["target"]:
        notes.append(
            f"Bones were paired by body part: '{source.name}' follows {kinds['source']}, '{target.name}' {kinds['target']}"
        )
    unmapped = sorted(b.name for b in source.data.bones if b.name not in set(pairs.values()) and b.name in animated)
    if unmapped:
        notes.append(
            f"The clip keys {', '.join(unmapped[:6])}, which have no partner on '{target.name}' and were left out"
        )
    return {
        "operation": "retarget",
        "source": source.name,
        "target": target.name,
        "naming": kinds,
        "clip": action.name,
        "action": made.name,
        "frame_range": [start, end],
        "frames": end - start + 1,
        "mapped": len(pairs),
        "unmapped_source": sorted(b.name for b in source.data.bones if b.name not in set(pairs.values())),
        "unmapped_target": sorted(b.name for b in target.data.bones if b.name not in pairs),
        "location_bones": sorted(pairs_t for pairs_t, s in pairs.items() if s in moves),
        "scale": round(ratio, 5),
        "rest": wanted["rest"],
        "rest_correction_degrees": round(worst_turn, 3),
        "worst_bone": worst_bone,
        "muted_ik": len(solvers),
        "notes": notes,
    }


def humanoid_retarget(args):
    wanted = read_arguments(args)
    return {"compare": comparing, "retarget": retargeting}[wanted["operation"]](wanted)


try:
    __result__ = humanoid_retarget(args)
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
