"""List, edit, apply, export and import named animation clips (actions) on armatures.

A clip is an action plus what a game needs to know about it: frame range, rate, whether it loops, which bone carries
the root motion, and named events. The extra facts live on the action itself (a "mcp_clip" property, the loop flag,
and the action's own markers for events), so they travel with the .blend file. Export writes the whole clip to a JSON
file (format blender-mcp-clip/1) that import can turn back into an action on any armature that has the bones.

Args:
    operation (str): list, set, apply, export or import. Default: list
    clip (str): The action. Required for set, apply and export. For import it names the new action (default: the
        file's name for the clip)
    armature (str): Armature object. apply: the rig that plays the clip. list: only clips that key its bones.
        export: which of the action's slots to read (Blender 4.4 and later). import: also play it on this rig
    rename (str): set: a new name; refused if another action has it
        (any set also keeps the clip in the .blend while nothing plays it, so a rig can hold several)
    frame_start, frame_end (int): set: a manual range for the clip. Keys outside it are not played
    loop (bool): set: the clip repeats (the action's cyclic flag)
    fps (float): set: the frame rate the clip was made for, 1 to 240
    root_motion (str): set: the bone whose movement carries the figure; "" for none
    events (list[dict]): set: [{frame, name}] that replace the clip's markers
    source, license (str): set: where the clip came from and under what terms
    scene (bool): apply: set the scene's frame range and rate to the clip's. Default: true
    path (str): export, import: absolute path of a .json file
    bone_map (dict): import: {bone in the file: bone in the armature}
    on_exists (str): import: error, replace (only a clip nothing uses) or rename. Default: error

Result (by operation):
    list: clips (name, frame_range, frames, fps, loop, root_motion, events, bones, channels, keys, users,
        objects, source, license), count and truncated.
    set: clip, changed (what was set) and info (the clip as list shows it).
    apply: clip, armature, frame_range, fps, slot, scene (what changed).
    export: clip, path, channels, keys, skipped (channels that are not bone or object transforms), bytes, sha256.
    import: clip, path, channels, keys, missing_bones, rotation_modes (bones switched to the clip's mode),
        applied (the armature), renamed and notes.

Only bone transforms (pose.bones["name"].location, rotation_quaternion, rotation_euler, rotation_axis_angle, scale)
and the armature object's own transform are exported. Custom properties, shape keys and constraints are counted in
skipped. Every key keeps its value (to the last bit Blender stores), interpolation and handles, so an exported and imported
clip plays identically.
Slotted actions (Blender 4.4 and later) and the older layout are both handled; a file made on one imports on the other.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import contextlib
import hashlib
import json
import math
import os
import re
import tempfile

import bpy

FORMAT = "blender-mcp-clip/1"
OWNER, VERSION = "animation-clips", 2
OPERATIONS = ("list", "set", "apply", "export", "import")
KNOWN = {
    "operation",
    "clip",
    "armature",
    "rename",
    "frame_start",
    "frame_end",
    "loop",
    "fps",
    "root_motion",
    "events",
    "source",
    "license",
    "scene",
    "path",
    "bone_map",
    "on_exists",
    "_progress_file",
    "_cancel_file",
}
MAX_CLIPS = 200
MAX_CHANNELS = 2000
MAX_KEYS = 300000
MAX_EVENTS = 200
MAX_FILE_BYTES = 64_000_000
BONE_PATH = re.compile(
    r'^pose\.bones\["([^"\\]{1,63})"\]\.(location|rotation_quaternion|rotation_euler|rotation_axis_angle|scale)$'
)
OBJECT_PATHS = ("location", "rotation_quaternion", "rotation_euler", "rotation_axis_angle", "scale")
ROTATION_OF = {"rotation_quaternion": "QUATERNION", "rotation_axis_angle": "AXIS_ANGLE"}
EULER = {"XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX"}
EVENT_DETAILS = ("type", "end_frame", "socket", "volume")  # what gameplay-motion adds to an event
SIZES = {"location": 3, "rotation_quaternion": 4, "rotation_euler": 3, "rotation_axis_angle": 4, "scale": 3}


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


def text(value, label, limit=64):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"'{label}' must be text of 1 to {limit} characters")
    return value


def absolute_json(value, label):
    if not isinstance(value, str) or not os.path.isabs(value) or not value.lower().endswith(".json"):
        raise ValueError(f"'{label}' must be an absolute .json file path")
    return mcp_output_path(value, create_dirs=False) if "mcp_output_path" in globals() else os.path.normpath(value)


def read_arguments(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    operation = args.get("operation", "list")
    if operation not in OPERATIONS:
        raise ValueError(f"'operation' must be one of {', '.join(OPERATIONS)}")
    wanted = {"operation": operation}
    for key in ("clip", "armature", "rename", "source", "license"):
        if args.get(key) is not None:
            wanted[key] = text(args[key], key, 200 if key in ("source", "license") else 63)
    if operation in ("set", "apply", "export") and "clip" not in wanted:
        raise ValueError(f"'clip' is required to {operation}")
    if operation == "apply" and "armature" not in wanted:
        raise ValueError("'armature' is required to apply a clip")
    if operation in ("export", "import"):
        if args.get("path") is None:
            raise ValueError(f"'path' is required to {operation}")
        wanted["path"] = absolute_json(args["path"], "path")
    for key in ("frame_start", "frame_end"):
        if args.get(key) is not None:
            wanted[key] = whole(args[key], key, -100000, 1000000)
    if "frame_start" in wanted and "frame_end" in wanted and wanted["frame_end"] < wanted["frame_start"]:
        raise ValueError("'frame_end' is before 'frame_start'")
    if args.get("loop") is not None:
        if not isinstance(args["loop"], bool):
            raise ValueError("'loop' must be true or false")
        wanted["loop"] = args["loop"]
    if args.get("fps") is not None:
        wanted["fps"] = number(args["fps"], "fps", 1, 240)
    if args.get("root_motion") is not None:
        if not isinstance(args["root_motion"], str) or len(args["root_motion"]) > 63:
            raise ValueError("'root_motion' must be a bone name, or \"\" for none")
        wanted["root_motion"] = args["root_motion"]
    if args.get("events") is not None:
        events = args["events"]
        if not isinstance(events, list) or len(events) > MAX_EVENTS:
            raise ValueError(f"'events' must be a list of at most {MAX_EVENTS} {{frame, name}}")
        checked = []
        for item in events:
            if not isinstance(item, dict) or set(item) - {"frame", "name"} or "frame" not in item or "name" not in item:
                raise ValueError("Each event is {frame, name}")
            checked.append(
                {
                    "frame": whole(item["frame"], "event frame", -100000, 1000000),
                    "name": text(item["name"], "event name"),
                }
            )
        wanted["events"] = checked
    scene = args.get("scene", True)
    if not isinstance(scene, bool):
        raise ValueError("'scene' must be true or false")
    wanted["scene"] = scene
    mapping = args.get("bone_map")
    if mapping is not None:
        if not isinstance(mapping, dict) or len(mapping) > 500:
            raise ValueError("'bone_map' must be {bone in the file: bone in the armature}")
        wanted["bone_map"] = {text(k, "bone_map key"): text(v, "bone_map value") for k, v in mapping.items()}
    policy = args.get("on_exists", "error")
    if policy not in ("error", "replace", "rename"):
        raise ValueError("'on_exists' must be error, replace or rename")
    wanted["on_exists"] = policy
    return wanted


# --- actions across Blender versions


def armature_of(name):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "ARMATURE":
        raise ValueError(f"No armature object named '{name}'")
    return obj


def action_of(name):
    action = bpy.data.actions.get(name)
    if action is None:
        raise ValueError(f"No action named '{name}'")
    return action


def slot_for(action, holder):
    """The slot of a slotted action (Blender 4.4+) that the holder plays, else the one named like it, else the first."""
    slots = list(getattr(action, "slots", None) or [])
    if not slots:
        return None
    anim = holder.animation_data if holder is not None else None
    if anim is not None and anim.action == action and getattr(anim, "action_slot", None) in slots:
        return anim.action_slot
    if holder is not None:
        for slot in slots:
            if slot.identifier == "OB" + holder.name:
                return slot
    for slot in slots:
        if slot.target_id_type in ("OBJECT", "UNSPECIFIED"):
            return slot
    return slots[0]


def curves_of(action, holder=None):
    """The F-curves of an action: the first layer's strips for a slotted action, else the action's own list."""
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


def parse_path(path):
    """('bone', property) or (None, property) for the object itself, or None for anything else."""
    found = BONE_PATH.match(path)
    if found:
        return found.group(1), found.group(2)
    if path in OBJECT_PATHS:
        return None, path
    return None


def meta_of(action):
    raw = action.get("mcp_clip")
    return raw.to_dict() if raw is not None else {}


def events_of(action):
    """The markers, each with the type, socket and hit volume gameplay-motion recorded for it."""
    try:
        details = {(d["frame"], d["name"]): d for d in json.loads(meta_of(action).get("event_details", "[]"))}
    except (KeyError, TypeError, ValueError):
        details = {}
    found = []
    for marker in action.pose_markers:
        extra = details.get((marker.frame, marker.name), {})
        event = {"frame": int(marker.frame), "name": marker.name}
        found.append({**event, **{key: extra[key] for key in EVENT_DETAILS if key in extra}})
    return found


def clip_info(action, holder=None):
    meta = meta_of(action)
    curves = curves_of(action, holder)
    bones = {parsed[0] for fc in curves if (parsed := parse_path(fc.data_path)) and parsed[0]}
    low, high = action.frame_range
    scene = bpy.context.scene
    return {
        "name": action.name,
        "frame_range": [int(round(low)), int(round(high))],
        "frames": int(round(high - low)) + 1,
        "fps": round(float(meta.get("fps", scene.render.fps / scene.render.fps_base)), 4),
        "loop": bool(action.use_cyclic),
        "root_motion": meta.get("root_motion") or None,
        "events": events_of(action),
        "bones": len(bones),
        "channels": len(curves),
        "keys": sum(len(fc.keyframe_points) for fc in curves),
        "users": action.users,
        "objects": sorted(
            obj.name for obj in bpy.data.objects if obj.animation_data and obj.animation_data.action == action
        ),
        "source": meta.get("source"),
        "license": meta.get("license"),
    }


def keyed_bones(action, holder):
    return {parsed[0] for fc in curves_of(action, holder) if (parsed := parse_path(fc.data_path)) and parsed[0]}


# --- operations


def listing(wanted):
    rig = armature_of(wanted["armature"]) if "armature" in wanted else None
    clips = []
    for action in sorted(bpy.data.actions, key=lambda item: item.name):
        if rig is not None and not (keyed_bones(action, rig) & {bone.name for bone in rig.data.bones}):
            continue
        clips.append(clip_info(action, rig))
    return {"operation": "list", "clips": clips[:MAX_CLIPS], "count": len(clips), "truncated": len(clips) > MAX_CLIPS}


def setting(wanted):
    action = action_of(wanted["clip"])
    rig = armature_of(wanted["armature"]) if "armature" in wanted else None
    changed = {}
    if "rename" in wanted and wanted["rename"] != action.name and wanted["rename"] in bpy.data.actions:
        raise ValueError(f"Another action is already named '{wanted['rename']}'")
    if "root_motion" in wanted and wanted["root_motion"] and wanted["root_motion"] not in keyed_bones(action, rig):
        raise ValueError(f"No keys on a bone named '{wanted['root_motion']}' in this clip")
    low, high = action.frame_range
    start, end = wanted.get("frame_start", int(round(low))), wanted.get("frame_end", int(round(high)))
    if end < start:
        raise ValueError(f"The range {start} to {end} ends before it starts")
    # everything is checked above; from here on nothing can be refused
    if "rename" in wanted and wanted["rename"] != action.name:
        action.name = wanted["rename"]
        changed["name"] = action.name
    if "frame_start" in wanted or "frame_end" in wanted:
        action.use_frame_range = True
        action.frame_start, action.frame_end = float(start), float(end)
        changed["frame_range"] = [start, end]
    if "loop" in wanted:
        action.use_cyclic = wanted["loop"]
        changed["loop"] = wanted["loop"]
    meta = meta_of(action)
    for key in ("fps", "root_motion", "source", "license"):
        if key in wanted:
            if wanted[key] in ("", None):
                meta.pop(key, None)
            else:
                meta[key] = wanted[key]
            changed[key] = wanted[key]
    if meta or "mcp_clip" in action:
        action["mcp_clip"] = meta
    if "events" in wanted:
        for marker in list(action.pose_markers):
            action.pose_markers.remove(marker)
        for event in wanted["events"]:
            action.pose_markers.new(event["name"]).frame = event["frame"]
        changed["events"] = wanted["events"]
    # A clip somebody named or described is kept in the file even while the armature plays another one.
    action.use_fake_user = True
    return {"operation": "set", "clip": action.name, "changed": changed, "info": clip_info(action, rig)}


def set_rate(scene, fps):
    if abs(fps - round(fps)) < 1e-6:
        scene.render.fps, scene.render.fps_base = int(round(fps)), 1.0
    else:
        top = math.ceil(fps)
        scene.render.fps, scene.render.fps_base = top, top / fps


def play(rig, action):
    """Make the rig play the action, choosing its slot where actions have slots. Returns the slot's name or None."""
    anim = rig.animation_data or rig.animation_data_create()
    anim.action = action
    if hasattr(anim, "action_slot") and getattr(action, "slots", None):
        chosen = slot_for(action, rig)
        if anim.action_slot != chosen:
            anim.action_slot = chosen
        return anim.action_slot.name_display if anim.action_slot is not None else None
    return None


def applying(wanted):
    action, rig = action_of(wanted["clip"]), armature_of(wanted["armature"])
    slot = play(rig, action)
    info = clip_info(action, rig)
    scene = bpy.context.scene
    changed = {}
    if wanted["scene"]:
        scene.frame_start, scene.frame_end = info["frame_range"]
        scene.frame_current = info["frame_range"][0]
        if "fps" in meta_of(action):
            set_rate(scene, info["fps"])
        changed = {"frame_range": info["frame_range"], "fps": scene.render.fps / scene.render.fps_base}
    return {
        "operation": "apply",
        "clip": action.name,
        "armature": rig.name,
        "frame_range": info["frame_range"],
        "fps": info["fps"],
        "slot": slot,
        "scene": changed,
    }


def number_out(value):
    """Nine significant digits give back the same 32-bit float Blender stores, so a clip survives a round trip exactly."""
    return float(f"{value:.9g}")


def exporting(wanted):
    action = action_of(wanted["clip"])
    rig = armature_of(wanted["armature"]) if "armature" in wanted else None
    curves = curves_of(action, rig)
    channels, skipped, total = [], 0, 0
    modes = {}
    for fc in curves:
        parsed = parse_path(fc.data_path)
        if parsed is None or fc.array_index >= SIZES[parsed[1]]:
            skipped += 1
            continue
        bone, prop = parsed
        keys = []
        for point in fc.keyframe_points:
            keys.append(
                [
                    number_out(point.co[0]),
                    number_out(point.co[1]),
                    point.interpolation,
                    number_out(point.handle_left[0]),
                    number_out(point.handle_left[1]),
                    number_out(point.handle_right[0]),
                    number_out(point.handle_right[1]),
                    point.handle_left_type,
                    point.handle_right_type,
                    point.easing,
                ]
            )
        total += len(keys)
        if len(channels) >= MAX_CHANNELS or total > MAX_KEYS:
            raise ValueError(f"The clip is over the limit of {MAX_CHANNELS} channels or {MAX_KEYS} keys")
        channels.append({"bone": bone, "property": prop, "index": fc.array_index, "keys": keys})
        if bone and rig is not None and bone in rig.pose.bones:
            modes[bone] = rig.pose.bones[bone].rotation_mode
    if not channels:
        raise ValueError("The clip has no bone or object transform channels to export")
    info = clip_info(action, rig)
    document = {
        "format": FORMAT,
        "recipe": {"id": OWNER, "version": VERSION},
        "blender": bpy.app.version_string,
        "name": action.name,
        "frame_range": info["frame_range"],
        "fps": info["fps"],
        "loop": info["loop"],
        "root_motion": info["root_motion"],
        "events": info["events"],
        "source": info["source"],
        "license": info["license"],
        "rotation_modes": modes,
        "channels": channels,
    }
    data = (json.dumps(document, separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("The exported clip would be over 64 MB")
    write_atomic(wanted["path"], data)
    return {
        "operation": "export",
        "clip": action.name,
        "path": wanted["path"],
        "channels": len(channels),
        "keys": total,
        "skipped": skipped,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def write_atomic(path, data):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".clip-", suffix=".part", dir=folder)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def load_clip(path):
    if not os.path.isfile(path):
        raise ValueError(f"No such file: {path}")
    if os.path.getsize(path) > MAX_FILE_BYTES:
        raise ValueError("The file is over 64 MB")
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError) as error:
        raise ValueError(f"The file is not readable JSON: {error}") from error
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise ValueError(f"The file is not a {FORMAT} clip")
    channels = document.get("channels")
    if not isinstance(channels, list) or not channels or len(channels) > MAX_CHANNELS:
        raise ValueError(f"The clip must have 1 to {MAX_CHANNELS} channels")
    total = 0
    for item in channels:
        if not isinstance(item, dict) or item.get("property") not in SIZES:
            raise ValueError("A channel names an unknown property")
        bone = item.get("bone")
        if bone is not None and (not isinstance(bone, str) or not re.fullmatch(r'[^"\\]{1,63}', bone)):
            raise ValueError("A channel has an invalid bone name")
        index = item.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < SIZES[item["property"]]:
            raise ValueError(f"A channel has an invalid index for {item['property']}")
        keys = item.get("keys")
        if not isinstance(keys, list) or not keys:
            raise ValueError("A channel has no keys")
        total += len(keys)
        if total > MAX_KEYS:
            raise ValueError(f"The clip has over {MAX_KEYS} keys")
        for key in keys:
            if (
                not isinstance(key, list)
                or len(key) != 10
                or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in key[:2] + key[3:7])
            ):
                raise ValueError("A key is malformed")
    return document, total


def new_curves(action, rig, name):
    """Return a function that makes an F-curve in the action, for the layout this Blender uses."""
    if hasattr(action, "layers"):
        slot = action.slots.new("OBJECT", rig.name if rig is not None else name)
        layer = action.layers.new("Layer")
        strip = layer.strips.new(type="KEYFRAME")
        bag = strip.channelbag(slot, ensure=True)

        def make(path, index, group):
            try:
                return bag.fcurves.new(path, index=index, group_name=group)
            except TypeError:  # Blender 4.4 and 4.5 take no group
                return bag.fcurves.new(path, index=index)

        return make

    def make_legacy(path, index, group):
        return action.fcurves.new(path, index=index, action_group=group)

    return make_legacy


def importing(wanted):
    document, total = load_clip(wanted["path"])
    rig = armature_of(wanted["armature"]) if "armature" in wanted else None
    mapping = wanted.get("bone_map", {})
    name = wanted.get("clip") or text(document.get("name", "Clip"), "the clip's name", 63)
    existing = bpy.data.actions.get(name)
    renamed = False
    if existing is not None:
        if wanted["on_exists"] == "error":
            raise ValueError(
                f"An action named '{name}' exists: set on_exists to replace or rename, or choose another 'clip'"
            )
        if wanted["on_exists"] == "replace":
            used = existing.users - (1 if existing.use_fake_user else 0)
            if used > 0:
                raise ValueError(
                    f"The action '{name}' is in use by {used} object(s); import under another name or unassign it"
                )
        else:
            renamed = True
    # decide every bone first: nothing is created if anything is refused
    missing, usable = [], []
    for item in document["channels"]:
        bone = item.get("bone")
        target = mapping.get(bone, bone) if bone else None
        if bone and rig is not None and target not in rig.pose.bones:
            if target not in missing:
                missing.append(target)
            continue
        usable.append((item, target))
    if not usable:
        raise ValueError("None of the clip's bones exist in the armature: give a bone_map")
    action = bpy.data.actions.new(name)  # built beside the old one, which goes only once this one is complete
    try:
        make = new_curves(action, rig, name)
        for item, target in usable:
            prop = item["property"]
            path = f'pose.bones["{target}"].{prop}' if target else prop
            fc = make(path, item["index"], target or "Object Transforms")
            keys = item["keys"]
            fc.keyframe_points.add(len(keys))
            for point, key in zip(fc.keyframe_points, keys, strict=True):
                point.co = (key[0], key[1])
                point.interpolation = key[2]
                point.handle_left_type, point.handle_right_type = key[7], key[8]
                point.easing = key[9]
                point.handle_left, point.handle_right = (key[3], key[4]), (key[5], key[6])
            fc.update()
        low, high = document.get("frame_range", [None, None])
        if isinstance(low, int) and isinstance(high, int) and low <= high:
            action.use_frame_range = True
            action.frame_start, action.frame_end = float(low), float(high)
        action.use_cyclic = bool(document.get("loop", False))
        meta = {"fps": number(document.get("fps", 24), "the clip's fps", 1, 240)}
        root = document.get("root_motion")
        if root:
            meta["root_motion"] = mapping.get(root, root)
        for key in ("source", "license"):
            if isinstance(document.get(key), str):
                meta[key] = document[key][:200]
        details = []
        for event in document.get("events", [])[:MAX_EVENTS]:
            if isinstance(event, dict) and isinstance(event.get("type"), str):
                extra = {key: event[key] for key in ("frame", "name", *EVENT_DETAILS) if key in event}
                if isinstance(extra.get("socket"), str):
                    extra["socket"] = mapping.get(extra["socket"], extra["socket"])
                details.append(extra)
        if details:
            meta["event_details"] = json.dumps(details, separators=(",", ":"))
        action["mcp_clip"] = meta
        for event in document.get("events", [])[:MAX_EVENTS]:
            if isinstance(event, dict) and isinstance(event.get("name"), str) and isinstance(event.get("frame"), int):
                action.pose_markers.new(event["name"][:63]).frame = event["frame"]
        switched = []
        if rig is not None:
            modes = document.get("rotation_modes", {})
            needed = {}
            for item, target in usable:
                if target and item["property"] in ROTATION_OF:
                    needed[target] = ROTATION_OF[item["property"]]
                elif target and item["property"] == "rotation_euler":
                    mode = modes.get(item["bone"])
                    needed[target] = mode if mode in EULER else "XYZ"
            for target, mode in needed.items():
                if rig.pose.bones[target].rotation_mode != mode:
                    rig.pose.bones[target].rotation_mode = mode
                    switched.append(target)
            play(rig, action)
    except BaseException:
        bpy.data.actions.remove(action)
        raise
    if existing is not None and not renamed:
        bpy.data.actions.remove(existing)
        action.name = name
    notes = []
    if missing:
        notes.append(f"{len(missing)} bone(s) are not in the armature, so their channels were left out")
    return {
        "operation": "import",
        "clip": action.name,
        "path": wanted["path"],
        "channels": len(usable),
        "keys": total,
        "missing_bones": missing,
        "rotation_modes": switched if rig is not None else [],
        "applied": rig.name if rig is not None else None,
        "renamed": action.name != name,
        "notes": notes,
    }


def animation_clips(args):
    wanted = read_arguments(args)
    handler = {
        "list": listing,
        "set": setting,
        "apply": applying,
        "export": exporting,
        "import": importing,
    }[wanted["operation"]]
    return handler(wanted)


try:
    __result__ = animation_clips(args)
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
