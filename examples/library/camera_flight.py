"""Fly a camera along timed waypoints, aimed at timed targets or where it is going, and check the flight before rendering.

Waypoints are (time, position) pairs. Both the position path and the aim path are joined with straight segments, then
smoothed with a Gaussian of the width you give, so corners round off without the path leaving its waypoints at either
end. The camera is keyed on every frame as a quaternion (location and rotation_quaternion), which never flips or winds
near a vertical view the way Euler keys do. Running it again replaces its own keys; keys it did not make are refused.

Args:
    camera (str): Camera object to fly; made if missing. Default: FlightCam
    position (list[dict]): Waypoints {t: seconds, xyz: [x, y, z]}, 2 to 200, with t rising. Required
    target (list[dict]): Aim waypoints {t, xyz}, same rules; the camera looks at this path. Default: look ahead
    look_ahead (float): Without a target, aim at where the camera will be this many seconds later, 0.05 to 10. Default: 1
    roll (list[dict]): Bank waypoints {t, degrees} about the view axis. Default: none
    fps (int): Frames per second of the flight; the scene is set to it. Default: the scene's
    start_frame (int): Frame of the first key. Default: the scene's first frame
    smoothing (float): Gaussian width in seconds, 0 to 5; 0 keeps the corners. Default: 0.35
    lens (float): Focal length in mm, 8 to 300. Default: 35
    limits (dict): {max_speed: m/s, max_turn_rate: degrees/s, max_pitch: degrees}; a path over any of them is refused
        with the worst value and its frame, and nothing is changed.
    clearance (dict): {objects: [names or collections], surfaces: [mesh names], water_level: z, margin: m (default 1),
        fail: bool}; every frame is checked against the evaluated bounding boxes, the surfaces (straight down and
        nearest point) and the water. With fail a violation refuses the flight and changes nothing.
    preview (dict): {path: .png file, inline: bool, frames: 2 to 24 (default 8), width: pixels per frame, 64 to 640
        (default 240)}; a contact sheet of evenly spaced frames (Workbench; on the CPU with Cycles when Blender runs
        in the background, which has no GPU), to review the path before an expensive render. With no path the sheet
        comes back as a picture (inline defaults to true); with a path it is a file, and inline adds the picture too.
        A sheet over 3 MB stays a file and says so.
    replace_other_keys (bool): Allow replacing animation on the camera that this recipe did not make. Default: false

Result:
    camera, replaced (earlier keys removed), frames (start, end, count), fps, duration, speed (min, mean, max m/s),
    turn_rate_max, pitch (min, max), roll_max, window_seconds and per_window (speed, pitch and turn rate for each
    window), clearance (min distances and the violations with objects, frames and distances), preview, scene (the range
    and fps now set, ready for blender_render_animation), key_hash (same inputs, same hash), notes.

The flight camera becomes the scene camera. Distances to objects use bounding boxes, which are a lower bound.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import base64
import contextlib
import hashlib
import math
import os
import tempfile

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector
from mathutils.bvhtree import BVHTree

OWNER = "camera-flight"
MAX_WAYPOINTS = 200
MAX_FRAMES = 5000
MAX_ROWS = 120
MAX_LISTED = 25
MAX_FRAME_LIST = 20
PREVIEW_SAMPLES = 4  # Cycles samples per preview frame when Blender runs in the background
INLINE_MAX_BYTES = 3_000_000  # a larger contact sheet is left as a file
MESH_TYPES = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
KNOWN = {
    "camera",
    "position",
    "target",
    "look_ahead",
    "roll",
    "fps",
    "start_frame",
    "smoothing",
    "lens",
    "limits",
    "clearance",
    "preview",
    "replace_other_keys",
}


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"'{name}' must be a number")
    if not low <= value <= high:
        raise ValueError(f"'{name}' must be from {low} to {high}")
    return float(value)


def whole(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"'{name}' must be a whole number from {low} to {high}")
    return value


def track(items, name, key, size):
    """Times and values of a waypoint list: {t, key} items with t strictly rising."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_WAYPOINTS:
        raise ValueError(f"'{name}' must list 1 to {MAX_WAYPOINTS} waypoints")
    times, values = [], []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or set(item) - {"t", key}:
            raise ValueError(f"'{name}'[{index}] must be {{t, {key}}}")
        times.append(number(item.get("t"), f"{name}[{index}].t", -1e6, 1e6))
        raw = item.get(key)
        if size == 1:
            values.append([number(raw, f"{name}[{index}].{key}", -1e6, 1e6)])
        else:
            if not isinstance(raw, list) or len(raw) != size:
                raise ValueError(f"'{name}'[{index}].{key} must be {size} numbers")
            values.append([number(v, f"{name}[{index}].{key}", -1e7, 1e7) for v in raw])
        if index and times[-1] <= times[-2]:
            raise ValueError(f"'{name}' times must rise: waypoint {index} is not after waypoint {index - 1}")
    return np.array(times), np.array(values)


def raw(times, values, t):
    """Piecewise-linear value at t; past either end the path continues by point reflection, so ends stay put."""
    t = np.asarray(t, dtype=float)
    low, high = times[0], times[-1]
    flat = t.reshape(-1)

    def at(x):
        return np.stack([np.interp(x, times, values[:, k]) for k in range(values.shape[1])], axis=-1)

    inside = at(flat)
    before = 2 * values[0] - at(np.clip(2 * low - flat, low, high))
    after = 2 * values[-1] - at(np.clip(2 * high - flat, low, high))
    out = np.where((flat < low)[:, None], before, np.where((flat > high)[:, None], after, inside))
    return out.reshape(t.shape + (values.shape[1],))


def smooth(times, values, at, sigma):
    """The path smoothed with a Gaussian of width sigma seconds, evaluated at the times in `at`."""
    if sigma <= 0:
        return raw(times, values, at)
    step = sigma / 8
    offsets = np.arange(-24, 25) * step
    weights = np.exp(-0.5 * (offsets / sigma) ** 2)
    weights /= weights.sum()
    return np.einsum("nmd,m->nd", raw(times, values, at[:, None] + offsets[None, :]), weights)


def orientations(position, target, roll):
    """A camera quaternion per frame: looking at the target, world up kept up, rolled; continuous from frame to frame."""
    count = len(position)
    quats, forwards = [], []
    previous_right, previous_forward, last = Vector((1, 0, 0)), Vector((0, 1, 0)), None
    for index in range(count):
        forward = Vector(target[index] - position[index])
        if forward.length < 1e-9:
            forward = previous_forward.copy()
        forward.normalize()
        right = forward.cross(Vector((0, 0, 1)))
        if right.length < 1e-6:  # looking straight up or down: keep the camera's last sideways direction
            right = previous_right - forward * previous_right.dot(forward)
            if right.length < 1e-6:
                right = forward.orthogonal()
        right.normalize()
        up = right.cross(forward)
        basis = Matrix(((right.x, up.x, -forward.x), (right.y, up.y, -forward.y), (right.z, up.z, -forward.z)))
        quat = basis.to_quaternion()
        if roll[index]:
            quat = quat @ Quaternion((0, 0, 1), math.radians(roll[index]))
        if last is not None and quat.dot(last) < 0:
            quat.negate()  # the same rotation, on the near side: the short way round
        quats.append(quat)
        forwards.append(forward)
        previous_right, previous_forward, last = right, forward, quat
    return quats, np.array([tuple(f) for f in forwards])


def motion(position, forwards, roll, fps):
    """Speed, pitch and turn rate for every frame."""
    speed = np.linalg.norm(np.gradient(position, 1 / fps, axis=0), axis=1)
    pitch = np.degrees(np.arcsin(np.clip(forwards[:, 2], -1, 1)))
    dots = np.clip(np.einsum("ij,ij->i", forwards[:-1], forwards[1:]), -1, 1)
    turn = np.degrees(np.arccos(dots)) * fps
    turn = np.append(turn, turn[-1]) if len(turn) else np.zeros(len(forwards))
    return speed, pitch, turn, np.abs(roll)


def windows(times, speed, pitch, turn, roll):
    span = times[-1] - times[0]
    size = max(1, math.ceil(span / MAX_ROWS))
    index = ((times - times[0]) // size).astype(int)
    rows = []
    for slot in sorted(set(index)):
        pick = index == slot
        rows.append(
            {
                "from": round(float(times[0] + slot * size), 3),
                "speed_mean": round(float(speed[pick].mean()), 3),
                "speed_max": round(float(speed[pick].max()), 3),
                "pitch_min": round(float(pitch[pick].min()), 2),
                "pitch_max": round(float(pitch[pick].max()), 2),
                "turn_rate_max": round(float(turn[pick].max()), 2),
                "roll_max": round(float(roll[pick].max()), 2),
            }
        )
    return size, rows


def check_limits(limits, frames, times, speed, pitch, turn):
    problems = []
    for key, series, unit, absolute in (
        ("max_speed", speed, "m/s", False),
        ("max_turn_rate", turn, "degrees/s", False),
        ("max_pitch", pitch, "degrees", True),
    ):
        if limits.get(key) is None:
            continue
        values = np.abs(series) if absolute else series
        worst = int(np.argmax(values))
        if values[worst] > limits[key]:
            over = int((values > limits[key]).sum())
            problems.append(
                f"{key} {limits[key]:g} {unit} is exceeded: {values[worst]:.2f} at frame {frames[worst]} "
                f"({times[worst]:.2f} s), on {over} frame{'s' if over != 1 else ''}"
            )
    if problems:
        raise ValueError("The flight is outside its limits, so no keys were made. " + "; ".join(problems))


def members(names, camera):
    """Mesh-like objects named, or inside the named collections, without the flight camera."""
    found, missing = {}, []

    def add(obj):
        if obj.type in MESH_TYPES and obj != camera:
            found[obj.name] = obj

    for name in names:
        if name in bpy.data.objects:
            add(bpy.data.objects[name])
        elif name in bpy.data.collections:
            for obj in bpy.data.collections[name].all_objects:
                add(obj)
        else:
            missing.append(name)
    if missing:
        raise ValueError(f"Not an object or collection: {', '.join(missing[:5])}")
    return [found[key] for key in sorted(found)]


def world_box(obj, depsgraph):
    evaluated = obj.evaluated_get(depsgraph)
    corners = np.array([tuple(evaluated.matrix_world @ Vector(corner)) for corner in evaluated.bound_box])
    return corners.min(axis=0), corners.max(axis=0)


def clearance_report(spec, camera, position, frames, times):
    margin = number(spec.get("margin", 1.0), "clearance.margin", 0, 1000)
    unknown = set(spec) - {"objects", "surfaces", "water_level", "margin", "fail"}
    if unknown:
        raise ValueError(f"Unknown clearance setting: {sorted(unknown)[0]}")
    depsgraph = bpy.context.evaluated_depsgraph_get()
    groups = {}

    def record(kind, name, index, distance):
        entry = groups.setdefault((kind, name), {"kind": kind, "name": name, "frames": [], "min_distance": 1e18})
        entry["frames"].append(int(frames[index]))
        if distance < entry["min_distance"]:
            entry["min_distance"], entry["at_frame"] = float(distance), int(frames[index])

    nearest = {"distance": None}

    def note_nearest(kind, name, index, distance):
        if nearest["distance"] is None or distance < nearest["distance"]:
            nearest.update(distance=float(distance), kind=kind, name=name, frame=int(frames[index]))

    objects = members(spec.get("objects", []), camera) if spec.get("objects") else []
    if objects:
        boxes = [world_box(obj, depsgraph) for obj in objects]
        low, high = np.array([b[0] for b in boxes]), np.array([b[1] for b in boxes])
        for start in range(0, len(position), 200):
            block = position[start : start + 200][:, None, :]
            gap = np.maximum(np.maximum(low[None] - block, block - high[None]), 0)
            distance = np.linalg.norm(gap, axis=2)
            for row, column in zip(*np.nonzero(distance < margin), strict=True):
                record("object", objects[column].name, start + row, distance[row, column])
            closest = np.unravel_index(np.argmin(distance), distance.shape)
            note_nearest("object", objects[closest[1]].name, start + closest[0], distance[closest])
    surface_names = spec.get("surfaces") or []
    lowest = None
    for obj in members(surface_names, camera):
        if obj.type != "MESH":
            raise ValueError(f"Surface '{obj.name}' must be a mesh")
        tree = BVHTree.FromObject(obj, depsgraph)
        for index, point in enumerate(position):
            here = Vector(point)
            found = tree.find_nearest(here)
            if found[0] is not None:
                if found[3] < margin:
                    record("surface", obj.name, index, found[3])
                note_nearest("surface", obj.name, index, found[3])
            hit = tree.ray_cast(Vector((here.x, here.y, here.z + 1e5)), Vector((0, 0, -1)))
            if hit[0] is not None:
                height = here.z - hit[0].z
                if height < margin:
                    record("surface", obj.name, index, height)
                if lowest is None or height < lowest["height"]:
                    lowest = {"height": float(height), "name": obj.name, "frame": int(frames[index])}
    water = spec.get("water_level")
    if water is not None:
        level = number(water, "clearance.water_level", -1e6, 1e6)
        heights = position[:, 2] - level
        for index in np.nonzero(heights < margin)[0]:
            record("water", "water", int(index), heights[index])
        low_index = int(np.argmin(heights))
        note_nearest("water", "water", low_index, heights[low_index])
    listed = sorted(groups.values(), key=lambda g: (g["frames"][0], g["name"]))
    for entry in listed:
        entry["count"] = len(entry["frames"])
        entry["frames"] = entry["frames"][:MAX_FRAME_LIST]
        entry["min_distance"] = round(entry["min_distance"], 3)
        entry["seconds"] = round(float(times[entry["frames"][0] - int(frames[0])] - times[0]), 3)
    report = {"margin": margin, "violations": listed[:MAX_LISTED], "violating_names": len(listed)}
    if nearest["distance"] is not None:
        report["nearest"] = {**nearest, "distance": round(nearest["distance"], 3)}
    if lowest is not None:
        report["lowest_above_surface"] = {**lowest, "height": round(lowest["height"], 3)}
    if water is not None:
        report["lowest_above_water"] = round(float(heights.min()), 3)
    return report, bool(spec.get("fail")) and bool(listed)


def own_action(obj):
    data = obj.animation_data
    action = data.action if data else None
    return action, bool(action is not None and action.get("mcp_recipe") == OWNER)


def read_preview(spec):
    if not isinstance(spec, dict) or set(spec) - {"path", "inline", "frames", "width"}:
        raise ValueError("'preview' takes path, inline, frames and width")
    path = spec.get("path")
    if path is not None:
        if not isinstance(path, str) or not path.lower().endswith(".png"):
            raise ValueError("'preview.path' must be a .png file")
        if "mcp_output_path" in globals():
            path = mcp_output_path(os.path.abspath(path), create_dirs=False)
        folder = os.path.dirname(os.path.abspath(path))
        while not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        if not os.access(folder, os.W_OK):
            raise ValueError(f"'preview.path' is in a folder that cannot be written: {folder}")
        path = os.path.abspath(path)
    inline = spec.get("inline", path is None)
    if not isinstance(inline, bool):
        raise ValueError("'preview.inline' must be true or false")
    if path is None and not inline:
        raise ValueError("'preview' needs a path, or inline true, to put the contact sheet somewhere")
    return (
        path,
        inline,
        whole(spec.get("frames", 8), "preview.frames", 2, 24),
        whole(spec.get("width", 240), "preview.width", 64, 640),
    )


def contact_sheet(scene, camera, preview, frames, count):
    path, inline, shots, width = preview
    aspect = scene.render.resolution_y / scene.render.resolution_x
    height = max(1, round(width * aspect))
    picks = sorted({round(i * (count - 1) / (shots - 1)) for i in range(shots)})
    columns = min(4, len(picks))
    rows = math.ceil(len(picks) / columns)
    sheet = np.zeros((rows * height, columns * width, 4), dtype=np.float32)
    sheet[..., 3] = 1
    render = scene.render
    saved = (render.engine, render.resolution_x, render.resolution_y, render.resolution_percentage, scene.camera)
    cpu = bpy.app.background  # Workbench needs a GPU, which a background Blender may not have
    cycles = scene.cycles if cpu else None
    saved_cycles = (cycles.samples, cycles.device, cycles.use_denoising) if cycles else None
    folder = tempfile.mkdtemp(prefix="flight-preview-")
    frame_before, subframe = scene.frame_current, scene.frame_subframe
    picture = skipped = None
    try:
        if cycles:
            render.engine = "CYCLES"
            cycles.samples, cycles.device, cycles.use_denoising = PREVIEW_SAMPLES, "CPU", False
        else:
            render.engine = "BLENDER_WORKBENCH"
        render.resolution_x, render.resolution_y, render.resolution_percentage = width, height, 100
        scene.camera = camera
        for slot, pick in enumerate(picks):
            scene.frame_set(int(frames[pick]))
            mcp_render_image()
            shot = os.path.join(folder, f"{slot}.png")
            bpy.data.images["Render Result"].save_render(shot, scene=scene)
            image = bpy.data.images.load(shot)
            try:
                pixels = np.empty(width * height * 4, dtype=np.float32)
                image.pixels.foreach_get(pixels)
            finally:
                bpy.data.images.remove(image)
            row, column = divmod(slot, columns)
            top = (rows - 1 - row) * height  # image rows run from the bottom
            sheet[top : top + height, column * width : (column + 1) * width] = pixels.reshape(height, width, 4)
        written = path or os.path.join(folder, "sheet.png")
        os.makedirs(os.path.dirname(written), exist_ok=True)
        target = bpy.data.images.new("FlightPreview", columns * width, rows * height)
        try:
            target.pixels.foreach_set(sheet.reshape(-1))
            target.filepath_raw = written
            target.file_format = "PNG"
            target.save()
        finally:
            bpy.data.images.remove(target)
        if inline:
            with open(written, "rb") as handle:
                data = handle.read()
            if len(data) <= INLINE_MAX_BYTES:
                picture = base64.b64encode(data).decode("ascii")
            else:
                skipped = f"the contact sheet is {len(data)} bytes, over {INLINE_MAX_BYTES}; lower frames or width"
    finally:
        render.engine, render.resolution_x, render.resolution_y, render.resolution_percentage, scene.camera = saved
        if cycles and saved_cycles:
            cycles.samples, cycles.device, cycles.use_denoising = saved_cycles
        scene.frame_set(frame_before, subframe=subframe)
        for leftover in os.listdir(folder):
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder, leftover))
        with contextlib.suppress(OSError):
            os.rmdir(folder)
    shown = {
        "path": path,
        "frames": [int(frames[pick]) for pick in picks],
        "columns": columns,
        "size": [columns * width, rows * height],
    }
    if picture is not None:
        shown["png_base64"] = picture
    if skipped is not None:
        shown["inline_skipped"] = skipped
    return shown


def fly(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    scene = bpy.context.scene
    name = args.get("camera", "FlightCam")
    if not isinstance(name, str) or not 1 <= len(name) <= 63:
        raise ValueError("'camera' must be a name of 1 to 63 characters")
    if "position" not in args:
        raise ValueError("'position' is required: waypoints {t, xyz}")
    fps = whole(args["fps"], "fps", 1, 240) if args.get("fps") is not None else scene.render.fps
    start = (
        whole(args["start_frame"], "start_frame", -1048574, 1048574)
        if args.get("start_frame") is not None
        else scene.frame_start
    )
    sigma = number(args.get("smoothing", 0.35), "smoothing", 0, 5)
    lens = number(args.get("lens", 35), "lens", 8, 300)
    path_t, path_v = track(args["position"], "position", "xyz", 3)
    if len(path_t) < 2:
        raise ValueError("'position' needs at least 2 waypoints")
    duration = float(path_t[-1] - path_t[0])
    count = int(math.floor(duration * fps + 1e-9)) + 1
    if count < 2:
        raise ValueError(f"The flight lasts {duration:g} s: under one frame at {fps} fps")
    if count > MAX_FRAMES:
        raise ValueError(f"{count} frames is over the limit of {MAX_FRAMES}; fly it in parts")
    frames = np.arange(start, start + count)
    times = path_t[0] + np.arange(count) / fps
    position = smooth(path_t, path_v, times, sigma)
    if args.get("target") is not None:
        target_t, target_v = track(args["target"], "target", "xyz", 3)
        aim = smooth(target_t, target_v, times, sigma)
    else:
        ahead = number(args.get("look_ahead", 1.0), "look_ahead", 0.05, 10)
        aim = smooth(path_t, path_v, times + ahead, sigma)
    if args.get("roll") is not None:
        roll_t, roll_v = track(args["roll"], "roll", "degrees", 1)
        roll = smooth(roll_t, roll_v, times, sigma)[:, 0]
    else:
        roll = np.zeros(count)
    limits = args.get("limits") or {}
    if not isinstance(limits, dict) or set(limits) - {"max_speed", "max_turn_rate", "max_pitch"}:
        raise ValueError("'limits' takes max_speed, max_turn_rate and max_pitch")
    for key, value in limits.items():
        number(value, f"limits.{key}", 0, 1e6)

    quats, forwards = orientations(position, aim, roll)
    speed, pitch, turn, roll_abs = motion(position, forwards, roll, fps)
    check_limits(limits, frames, times, speed, pitch, turn)

    camera = bpy.data.objects.get(name)
    if camera is not None and camera.type != "CAMERA":
        raise ValueError(f"'{name}' exists and is not a camera")
    replaced = False
    if camera is not None:
        if camera.parent is not None:
            raise ValueError(f"Camera '{name}' has a parent, so its keys would not be world positions")
        action, mine = own_action(camera)
        if action is not None and not mine and not args.get("replace_other_keys", False):
            raise ValueError(
                f"Camera '{name}' has animation this recipe did not make; pass replace_other_keys to replace it"
            )
    clearance = None
    if args.get("clearance") is not None:
        spec = args["clearance"]
        if not isinstance(spec, dict):
            raise ValueError("'clearance' must be an object")
        clearance, refuse = clearance_report(spec, camera, position, frames, times)
        if refuse:
            worst = clearance["violations"][0]
            raise ValueError(
                f"The flight is within {clearance['margin']:g} m of {clearance['violating_names']} "
                f"object(s) or surfaces, so no keys were made. First: {worst['name']} ({worst['kind']}) at frames "
                f"{worst['frames'][0]} to {worst['frames'][-1]}, {worst['min_distance']} m at frame {worst['at_frame']}"
            )
    preview = read_preview(args["preview"]) if args.get("preview") is not None else None
    if preview and "mcp_check_render" in globals():
        _, _, shots, width = preview
        height = max(1, round(width * scene.render.resolution_y / scene.render.resolution_x))
        mcp_check_render(width, height, 100, frames=min(shots, count))

    created = camera is None
    if created:
        data = bpy.data.cameras.new(name)
        data.clip_end = 5000.0
        camera = bpy.data.objects.new(name, data)
        scene.collection.objects.link(camera)
    camera.data.lens = lens
    if camera.animation_data is not None and camera.animation_data.action is not None:
        old = camera.animation_data.action
        camera.animation_data_clear()
        if not old.users:
            bpy.data.actions.remove(old)
        replaced = True
    camera.rotation_mode = "QUATERNION"
    scene.render.fps, scene.render.fps_base = fps, 1.0
    prefs = bpy.context.preferences.edit
    saved_interpolation = prefs.keyframe_new_interpolation_type
    prefs.keyframe_new_interpolation_type = "LINEAR"
    try:
        for index in range(count):
            camera.location = tuple(position[index])
            camera.rotation_quaternion = quats[index]
            camera.keyframe_insert("location", frame=int(frames[index]))
            camera.keyframe_insert("rotation_quaternion", frame=int(frames[index]))
    finally:
        prefs.keyframe_new_interpolation_type = saved_interpolation
    action = camera.animation_data.action
    action.name = f"{name}Flight"
    action["mcp_recipe"] = OWNER
    scene.camera = camera
    scene.frame_start, scene.frame_end = int(frames[0]), int(frames[-1])
    scene.frame_set(int(frames[0]))

    digest = hashlib.sha256()
    digest.update(np.round(position, 5).tobytes() + np.round(np.array([tuple(q) for q in quats]), 6).tobytes())
    size, rows = windows(times, speed, pitch, turn, roll_abs)
    result = {
        "camera": name,
        "created": created,
        "replaced": replaced,
        "frames": {"start": int(frames[0]), "end": int(frames[-1]), "count": count},
        "fps": fps,
        "duration": round(duration, 4),
        "speed": {
            "min": round(float(speed.min()), 3),
            "mean": round(float(speed.mean()), 3),
            "max": round(float(speed.max()), 3),
        },
        "turn_rate_max": round(float(turn.max()), 2),
        "pitch": {"min": round(float(pitch.min()), 2), "max": round(float(pitch.max()), 2)},
        "roll_max": round(float(roll_abs.max()), 2),
        "window_seconds": size,
        "per_window": rows,
        "scene": {"frame_start": scene.frame_start, "frame_end": scene.frame_end, "fps": scene.render.fps},
        "key_hash": digest.hexdigest()[:16],
        "notes": [
            "The flight camera is now the scene camera and the scene range and fps are set to the flight.",
            "Object distances use bounding boxes, a lower bound.",
        ],
    }
    if clearance is not None:
        result["clearance"] = clearance
    if preview is not None:
        result["preview"] = contact_sheet(scene, camera, preview, frames, count)
    return result


try:
    __result__ = fly(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
