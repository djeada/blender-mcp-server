"""Render a rigged character or prop into transparent sprite frames from 1, 4 or 8 directions.

Every frame uses one orthographic camera with a fixed scale (pixels per world unit), a fixed canvas and a fixed ground
anchor, so frames of different directions, clips and assets line up when they are drawn at the same point. Nothing is
framed per frame: the camera orbits the anchor by a set angle for each direction and never zooms. The subject is
isolated (everything else is hidden from the render), lit by a light fixed to the view so every direction is lit the
same way, and rendered with Cycles on the CPU (direct light only) with a fixed seed, so the same scene gives the same pixels.

Args:
    subject (str): Collection (its objects) or object (it and its children, and meshes its armature deforms). Required
    output_dir (str): Folder for the frames and sprites.json; created if missing. Required
    name (str): File name start. Default: the subject's name
    clip (str): Animation clip name used in file names and the manifest. Default: the action's name, else still
    action (str): Action to play on the subject's armature (restored afterwards). Default: the pose as it is
    frames (list[int]): Frames to render. Default: frame_start to frame_end every frame_step
    frame_start, frame_end, frame_step (int): The range. Default: the action's range, else the scene's current frame
    directions (int or list[str]): 1 (S), 4 (S W N E), 8 (S SW W NW N NE E SE), or names. Default: 8. The names are
        compass headings on a north-up map seen from the south: S faces the viewer, E faces the right of the picture
    forward (str): The subject's front in world axes: +X, -X, +Y or -Y. Default: -Y (what Blender's front view shows)
    elevation (float): Camera angle above the ground, 1 to 90 degrees. Default: 30
    pixels_per_unit (float): Pixels per world unit across the picture. Default: 32
    size (list[int]): [width, height] of every frame in pixels, 16 to 1024. Default: [128, 128]
    anchor_px (list[float]): Pixel (from the top left) where the ground anchor falls. Default: centre, 12 percent up
    anchor (list[float]): World point that falls on anchor_px. Default: the subject's origin on its lowest point
    follow_root (bool): Keep the anchor under the subject's origin each frame (renders root motion in place)
    lighting (str): key (one light fixed to the camera plus ambient), flat (ambient only) or scene (leave the scene's
        lights and world; they stay fixed in the world, so each direction is lit differently). Default: key
    shadows (bool): Let the key light cast shadows (the subject onto itself). Default: false
    samples (int): Cycles samples per pixel. Default: 64
    device (str): cpu or gpu. Default: cpu, which is the reproducible choice
    alpha_threshold (int): Alpha from this value (1 to 255) counts as part of the subject in the checks. Default: 16
    loop (bool): The clip repeats; written to the manifest for the atlas. Default: true with an action
    on_exists (str): error, replace or skip (keep whole frames that are already there so a rerun carries on)
    preview (dict): {path: .png file, inline: bool, columns: 2 to 24}; a contact sheet with a row per direction and the
        anchor marked. With no path it comes back as a picture. A sheet over 3 MB stays a file and says so.

Result:
    output_dir, manifest (path of sprites.json), clip, directions, frame_numbers, size, anchor_px, anchor_world,
    scale (pixels_per_unit, world_per_pixel), rendered and skipped (counts), stopped (null or cancelled), seconds,
    checks (ok, empty, clipped, bounds_outliers, ground), preview and notes. sprites.json holds one record per frame
    (file, clip, direction, frame, anchor, opaque bounding box, sha256) and where the frames came from.

Frames carry no metadata (no date or render time), so the same scene gives the same bytes. The scene is put back as it
was: render settings, camera, world, hidden objects, the armature's action and the frame.
Cancel is read from the file named by _cancel_file and progress is appended to _progress_file; a background job sets
both. Invalid input returns {"recipe_error": reason} and renders nothing.
"""

import base64
import contextlib
import hashlib
import json
import math
import os
import re
import struct
import tempfile
import time
import zlib

import bpy
import numpy as np
from mathutils import Matrix, Vector

OWNER = "sprite-render"
VERSION = 1
FORMAT = "blender-mcp-sprites/1"
MANIFEST = "sprites.json"
MAX_FRAMES = 2048  # frames in one call: directions times sampled frames
MAX_SIDE = 1024
MAX_PIXELS = 400_000_000  # all frames together, a guard against a request that would run for hours
MAX_LISTED = 25
INLINE_MAX_BYTES = 3_000_000
SHEET_MAX_WIDTH = 1600
BOUNDS_TOLERANCE = 0.6  # a frame whose box differs from the middle one by more than this share is listed
GROUND_TOLERANCE = 2  # pixels the lowest opaque row may wander across a clip before it is mentioned
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
COMPASS = {
    "S": (0, -1),
    "SW": (-1, -1),
    "W": (-1, 0),
    "NW": (-1, 1),
    "N": (0, 1),
    "NE": (1, 1),
    "E": (1, 0),
    "SE": (1, -1),
}
DIRECTION_SETS = {1: ["S"], 4: ["S", "W", "N", "E"], 8: ["S", "SW", "W", "NW", "N", "NE", "E", "SE"]}
FORWARDS = {"+X": (1, 0), "-X": (-1, 0), "+Y": (0, 1), "-Y": (0, -1)}
KNOWN = {
    "subject",
    "output_dir",
    "name",
    "clip",
    "action",
    "frames",
    "frame_start",
    "frame_end",
    "frame_step",
    "directions",
    "forward",
    "elevation",
    "pixels_per_unit",
    "size",
    "anchor_px",
    "anchor",
    "follow_root",
    "lighting",
    "shadows",
    "samples",
    "device",
    "alpha_threshold",
    "loop",
    "on_exists",
    "preview",
    "_progress_file",
    "_cancel_file",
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


def pair(value, name, low, high, integer=False):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"'{name}' must be two numbers")
    check = whole if integer else number
    return [check(item, f"{name}[{index}]", low, high) for index, item in enumerate(value)]


def label(value, name):
    if not isinstance(value, str) or not NAME.match(value):
        raise ValueError(f"'{name}' must be 1 to 64 letters, digits, '.', '_' or '-', starting with a letter or digit")
    return value


# --- png: begin


def png_bytes(rgba):
    """Encode an (h, w, 4) uint8 array as a PNG. The same array always gives the same bytes."""
    height, width = rgba.shape[:2]
    rows = np.concatenate([np.zeros((height, 1), dtype=np.uint8), rgba.reshape(height, width * 4)], axis=1)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    body = zlib.compress(rows.tobytes(), 9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def write_atomic(path, data):
    """Write the bytes under a temporary name and rename, so a file that exists is whole."""
    descriptor, temporary = tempfile.mkstemp(prefix=".part-", dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def read_rgba(path):
    """An 8-bit RGBA picture as an (h, w, 4) uint8 array, top row first, exactly as stored."""
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = int(image.size[0]), int(image.size[1])
        if width < 1 or height < 1 or image.channels != 4:
            raise ValueError(f"{os.path.basename(path)} is not an RGBA picture Blender can read")
        flat = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(flat)
        return np.rint(flat.reshape(height, width, 4)[::-1] * 255).astype(np.uint8)
    finally:
        bpy.data.images.remove(image)


# --- png: end


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class Scope:
    """Remembers what it changes so every setting can be put back, in reverse order, even after an error."""

    def __init__(self):
        self.saved = []

    def put(self, owner, attribute, value):
        self.saved.append((owner, attribute, getattr(owner, attribute)))
        setattr(owner, attribute, value)

    def put_if(self, owner, attribute, value):
        if hasattr(owner, attribute):
            self.put(owner, attribute, value)

    def undo(self):
        for owner, attribute, before in reversed(self.saved):
            with contextlib.suppress(Exception):
                setattr(owner, attribute, before)
        self.saved.clear()


def read_arguments(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    subject = args.get("subject")
    if not isinstance(subject, str) or not subject:
        raise ValueError("'subject' is required: a collection or object name")
    output = args.get("output_dir")
    if not isinstance(output, str) or not output or len(output) > 400 or not os.path.isabs(output):
        raise ValueError("'output_dir' must be an absolute folder path")
    if os.path.exists(output) and not os.path.isdir(output):
        raise ValueError(f"'output_dir' exists and is not a folder: {output}")
    wanted = {"subject": subject, "output_dir": os.path.abspath(output)}
    wanted["name"] = label(args["name"], "name") if args.get("name") is not None else None
    wanted["action"] = args.get("action")
    if wanted["action"] is not None and not isinstance(wanted["action"], str):
        raise ValueError("'action' must be an action name")
    wanted["clip"] = label(args["clip"], "clip") if args.get("clip") is not None else None
    if args.get("frames") is not None:
        frames = args["frames"]
        if not isinstance(frames, list) or not 1 <= len(frames) <= MAX_FRAMES:
            raise ValueError(f"'frames' must list 1 to {MAX_FRAMES} frame numbers")
        wanted["frames"] = [whole(frame, f"frames[{i}]", 0, 99999) for i, frame in enumerate(frames)]
        if len(set(wanted["frames"])) != len(wanted["frames"]):
            raise ValueError("'frames' lists a frame twice")
    else:
        wanted["frames"] = None
        for key in ("frame_start", "frame_end"):
            wanted[key] = whole(args[key], key, 0, 99999) if args.get(key) is not None else None
        wanted["frame_step"] = whole(args.get("frame_step", 1), "frame_step", 1, 1000)
    directions = args.get("directions", 8)
    if isinstance(directions, list):
        if not 1 <= len(directions) <= 8 or len(set(directions)) != len(directions):
            raise ValueError("'directions' must list 1 to 8 different names")
        for item in directions:
            if item not in COMPASS:
                raise ValueError(f"Unknown direction {item!r}: use {', '.join(COMPASS)}")
        wanted["directions"] = list(directions)
    elif isinstance(directions, int) and not isinstance(directions, bool) and directions in DIRECTION_SETS:
        wanted["directions"] = list(DIRECTION_SETS[directions])
    else:
        raise ValueError("'directions' must be 1, 4 or 8, or a list of compass names")
    forward = args.get("forward", "-Y")
    if forward not in FORWARDS:
        raise ValueError("'forward' must be +X, -X, +Y or -Y")
    wanted["forward"] = forward
    wanted["elevation"] = number(args.get("elevation", 30), "elevation", 1, 90)
    wanted["ppu"] = number(args.get("pixels_per_unit", 32), "pixels_per_unit", 1, 4096)
    wanted["size"] = pair(args.get("size", [128, 128]), "size", 16, MAX_SIDE, integer=True)
    width, height = wanted["size"]
    if args.get("anchor_px") is not None:
        wanted["anchor_px"] = pair(args["anchor_px"], "anchor_px", -MAX_SIDE, 2 * MAX_SIDE)
    else:
        wanted["anchor_px"] = [width / 2, height - max(2, round(height * 0.12))]
    if args.get("anchor") is not None:
        anchor = args["anchor"]
        if not isinstance(anchor, (list, tuple)) or len(anchor) != 3:
            raise ValueError("'anchor' must be three numbers")
        wanted["anchor"] = [number(item, f"anchor[{i}]", -1e6, 1e6) for i, item in enumerate(anchor)]
    else:
        wanted["anchor"] = None
    wanted["follow_root"] = bool(args.get("follow_root", False))
    lighting = args.get("lighting", "key")
    if lighting not in ("key", "flat", "scene"):
        raise ValueError("'lighting' must be key, flat or scene")
    wanted["lighting"] = lighting
    wanted["shadows"] = bool(args.get("shadows", False))
    wanted["samples"] = whole(args.get("samples", 64), "samples", 1, 4096)
    device = args.get("device", "cpu")
    if device not in ("cpu", "gpu"):
        raise ValueError("'device' must be cpu or gpu")
    wanted["device"] = device
    wanted["alpha_threshold"] = whole(args.get("alpha_threshold", 16), "alpha_threshold", 1, 255)
    wanted["loop"] = args.get("loop")
    if wanted["loop"] is not None and not isinstance(wanted["loop"], bool):
        raise ValueError("'loop' must be true or false")
    wanted["on_exists"] = args.get("on_exists", "error")
    if wanted["on_exists"] not in ("error", "replace", "skip"):
        raise ValueError("'on_exists' must be error, replace or skip")
    wanted["preview"] = read_preview(args["preview"]) if args.get("preview") is not None else None
    return wanted


def read_preview(spec):
    if not isinstance(spec, dict) or set(spec) - {"path", "inline", "columns"}:
        raise ValueError("'preview' takes path, inline and columns")
    path = spec.get("path")
    if path is not None and (not isinstance(path, str) or not path.lower().endswith(".png") or not os.path.isabs(path)):
        raise ValueError("'preview.path' must be an absolute .png path")
    inline = spec.get("inline", path is None)
    if not isinstance(inline, bool):
        raise ValueError("'preview.inline' must be true or false")
    if path is None and not inline:
        raise ValueError("'preview' needs a path, or inline true, to put the contact sheet somewhere")
    return {"path": path, "inline": inline, "columns": whole(spec.get("columns", 12), "preview.columns", 2, 24)}


# --- the subject


def find_subject(name):
    """The objects that make up the subject, the object it hangs from (its root) and a note when the name is shared."""
    collection = bpy.data.collections.get(name)
    obj = bpy.data.objects.get(name)
    if collection is None and obj is None:
        raise ValueError(f"No collection or object named {name!r}")
    note = None
    if collection is not None:
        members = list(collection.all_objects)
        if obj is not None:
            note = f"{name!r} is both a collection and an object; the collection was used"
    else:
        members = [obj, *obj.children_recursive]
    chosen = {item.name: item for item in members}
    rigs = [item for item in chosen.values() if item.type == "ARMATURE"]
    for candidate in bpy.context.scene.objects:  # a mesh an armature deforms belongs to it, wherever it is parented
        if candidate.name not in chosen and any(
            modifier.type == "ARMATURE" and modifier.object in rigs for modifier in candidate.modifiers
        ):
            chosen[candidate.name] = candidate
    objects = [chosen[key] for key in sorted(chosen)]
    drawn = {"MESH", "CURVE", "SURFACE", "FONT", "META", "CURVES", "POINTCLOUD", "VOLUME", "GREASEPENCIL", "GPENCIL"}
    if not any(item.type in drawn for item in objects):
        raise ValueError(f"{name!r} has nothing that renders: it needs a mesh, curve or similar object")
    in_layer = set(bpy.context.view_layer.objects.keys())
    missing = [item.name for item in objects if item.type in drawn and item.name not in in_layer]
    if missing:
        raise ValueError(f"These are in a collection excluded from the view layer: {', '.join(missing[:5])}")
    if collection is None:
        root = obj
    else:
        rigs.sort(key=lambda item: item.name)
        parentless = [item for item in objects if item.parent is None or item.parent.name not in chosen]
        root = rigs[0] if rigs else (parentless[0] if parentless else objects[0])
    return objects, rigs, root, note


def pick_action(wanted, objects, rigs, root):
    """The armature and action to play, or (None, None) for the pose as it is."""
    if wanted["action"] is None:
        return None, None
    action = bpy.data.actions.get(wanted["action"])
    if action is None:
        known = sorted(item.name for item in bpy.data.actions)
        raise ValueError(f"No action named {wanted['action']!r}. Actions: {', '.join(known[:10]) or 'none'}")
    holder = rigs[0] if rigs else root
    return holder, action


def sample_frames(wanted, action, scene):
    if wanted["frames"] is not None:
        return list(wanted["frames"])
    # an action plays over its own range; anything else is a still, from the frame the scene is on
    low, high = (int(round(value)) for value in action.frame_range) if action else (scene.frame_current,) * 2
    start = wanted["frame_start"] if wanted["frame_start"] is not None else low
    end = wanted["frame_end"] if wanted["frame_end"] is not None else (high if action else start)
    if end < start:
        raise ValueError(f"frame_end {end} is before frame_start {start}")
    return list(range(start, end + 1, wanted["frame_step"]))


def world_bounds(objects, depsgraph):
    """Lowest point and corners of the evaluated drawn objects, in world space."""
    low, corners = math.inf, []
    for item in objects:
        if item.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
            continue
        evaluated = item.evaluated_get(depsgraph)
        for corner in evaluated.bound_box:
            point = evaluated.matrix_world @ Vector(corner)
            corners.append(point)
            low = min(low, point.z)
    return low, corners


# --- the camera


def heading(vector):
    return math.atan2(vector[1], vector[0])


def camera_matrix(anchor, direction, wanted, distance):
    """World matrix of a camera that sees the subject face `direction`, looking at the anchor from the south by default."""
    turn = heading(COMPASS[direction]) - heading(FORWARDS[wanted["forward"]])
    around = Matrix.Rotation(-turn, 3, "Z")
    elevation = math.radians(wanted["elevation"])
    offset = around @ Vector((0.0, -math.cos(elevation), math.sin(elevation)))
    forward = (-offset).normalized()
    right = forward.cross(Vector((0.0, 0.0, 1.0)))
    if right.length < 1e-6:  # looking straight down: keep north at the top of the picture
        right = around @ Vector((1.0, 0.0, 0.0))
    right.normalize()
    up = right.cross(forward).normalized()
    rotation = Matrix((right, up, -forward)).transposed()
    placed = rotation.to_4x4()
    placed.translation = Vector(anchor) + offset * distance
    return placed, rotation


# --- lights and world


def build_lighting(scene, wanted, scope):
    """Lights and world for the preset. Returns what to remove and a function that points the key light."""
    created, aim = [], None
    if wanted["lighting"] == "scene":
        return created, aim
    world = bpy.data.worlds.new("SpriteWorld")
    world.use_nodes = True
    background = next((node for node in world.node_tree.nodes if node.type == "BACKGROUND"), None)
    if background is not None:
        level = 1.0 if wanted["lighting"] == "flat" else 0.45
        background.inputs[0].default_value = (level, level, level, 1.0)
        background.inputs[1].default_value = 1.0
    scope.put(scene, "world", world)
    created.append(("world", world))
    if wanted["lighting"] == "key":
        data = bpy.data.lights.new("SpriteKey", "SUN")
        data.energy = 2.2
        data.angle = 0.0  # a point-like sun: hard shadows if they are on, and no softening noise
        if hasattr(data, "use_shadow"):
            data.use_shadow = wanted["shadows"]
        lamp = bpy.data.objects.new("SpriteKey", data)
        scene.collection.objects.link(lamp)
        created.append(("light", data))
        created.append(("object", lamp))
        toward = Vector((0.45, -0.55, -0.70)).normalized()  # in camera space: from the upper left, in front

        def aim(rotation):
            lamp.matrix_world = (rotation @ toward).to_track_quat("-Z", "Y").to_matrix().to_4x4()

    return created, aim


def remove_created(created):
    for kind, item in reversed(created):
        with contextlib.suppress(Exception):
            if kind == "object":
                bpy.data.objects.remove(item, do_unlink=True)
            elif kind == "light":
                bpy.data.lights.remove(item)
            elif kind == "world":
                bpy.data.worlds.remove(item)
            elif kind == "camera":
                bpy.data.cameras.remove(item)


def configure_render(scene, wanted, scope):
    render = scene.render
    width, height = wanted["size"]
    scope.put(render, "engine", "CYCLES")
    scope.put(render, "resolution_x", width)
    scope.put(render, "resolution_y", height)
    scope.put(render, "resolution_percentage", 100)
    scope.put_if(render, "pixel_aspect_x", 1.0)
    scope.put_if(render, "pixel_aspect_y", 1.0)
    scope.put(render, "film_transparent", True)
    scope.put_if(render, "dither_intensity", 0.0)  # noise added to 8-bit pictures would break a palette
    scope.put_if(render, "use_motion_blur", False)
    scope.put_if(render, "use_border", False)
    scope.put_if(render, "use_stamp", False)
    scope.put_if(render, "use_compositing", False)
    scope.put_if(render, "use_sequencer", False)
    picture = render.image_settings
    scope.put(picture, "file_format", "PNG")
    scope.put(picture, "color_mode", "RGBA")
    scope.put(picture, "color_depth", "8")
    scope.put_if(picture, "compression", 15)
    settings = scene.view_settings
    scope.put(settings, "view_transform", "Standard")
    with contextlib.suppress(TypeError):
        scope.put(settings, "look", "None")
    scope.put(settings, "exposure", 0.0)
    scope.put(settings, "gamma", 1.0)
    cycles = scene.cycles
    scope.put(cycles, "samples", wanted["samples"])
    scope.put_if(cycles, "diffuse_bounces", 0)  # direct light only: no colour bleeding between parts, and less noise
    scope.put(cycles, "use_denoising", False)
    scope.put_if(cycles, "use_adaptive_sampling", False)
    scope.put_if(cycles, "seed", 0)
    scope.put_if(cycles, "use_animated_seed", False)
    scope.put_if(cycles, "film_exposure", 1.0)
    scope.put(cycles, "device", "GPU" if wanted["device"] == "gpu" else "CPU")


# --- measuring a frame


def measure(rgba, threshold):
    """The opaque bounding box [x0, y0, x1, y1) (x1 and y1 excluded), its pixel count and the edges it touches."""
    solid = rgba[..., 3] >= threshold
    count = int(solid.sum())
    if count == 0:
        return {"bbox": None, "opaque": 0, "edges": []}
    rows, columns = np.nonzero(solid)
    box = [int(columns.min()), int(rows.min()), int(columns.max()) + 1, int(rows.max()) + 1]
    edges = []
    if solid[:, 0].any():
        edges.append("left")
    if solid[:, -1].any():
        edges.append("right")
    if solid[0, :].any():
        edges.append("top")
    if solid[-1, :].any():
        edges.append("bottom")
    return {"bbox": box, "opaque": count, "edges": edges}


def judge(records, anchor_row):
    """Checks over the frames of one clip: empty, clipped, boxes that stand out, and the ground line."""
    empty = [item["file"] for item in records if item["opaque"] == 0]
    clipped = [{"file": item["file"], "edges": item["edges"]} for item in records if item["edges"]]
    outliers, ground = [], {}
    for direction in dict.fromkeys(item["direction"] for item in records):
        mine = [item for item in records if item["direction"] == direction and item["bbox"]]
        if not mine:
            continue
        widths = np.array([item["bbox"][2] - item["bbox"][0] for item in mine], dtype=float)
        heights = np.array([item["bbox"][3] - item["bbox"][1] for item in mine], dtype=float)
        middle_w, middle_h = float(np.median(widths)), float(np.median(heights))
        for item, width, height in zip(mine, widths, heights, strict=True):
            if abs(width - middle_w) > max(4.0, BOUNDS_TOLERANCE * middle_w) or abs(height - middle_h) > max(
                4.0, BOUNDS_TOLERANCE * middle_h
            ):
                outliers.append(
                    {"file": item["file"], "size": [int(width), int(height)], "typical": [middle_w, middle_h]}
                )
        gaps = [anchor_row - item["bbox"][3] for item in mine]
        ground[direction] = {"min_gap": round(min(gaps), 2), "max_gap": round(max(gaps), 2)}
    drift = max((value["max_gap"] - value["min_gap"] for value in ground.values()), default=0)
    return {
        "ok": not empty and not clipped,
        "empty": empty[:MAX_LISTED],
        "clipped": clipped[:MAX_LISTED],
        "bounds_outliers": outliers[:MAX_LISTED],
        "ground": {
            "anchor_row": anchor_row,
            "drift_px": round(float(drift), 2),
            "steady": drift <= GROUND_TOLERANCE,
            "by_direction": ground,
        },
        "counts": {"empty": len(empty), "clipped": len(clipped), "bounds_outliers": len(outliers)},
    }


def clip_advice(checks):
    """What to change when frames touch the canvas edge. The edges say which way the subject runs out of room."""
    edges = {edge for item in checks.get("clipped", []) for edge in item["edges"]}
    if not edges:
        return []
    moves = {
        "bottom": "move anchor_px up (a smaller y)",
        "top": "move anchor_px down (a larger y)",
        "left": "move anchor_px right",
        "right": "move anchor_px left",
    }
    count = checks.get("counts", {}).get("clipped", len(checks["clipped"]))
    return [
        f"{count} frame(s) touch the {', '.join(edge for edge in moves if edge in edges)} of the canvas: "
        + "; ".join(moves[edge] for edge in moves if edge in edges)
        + ", or raise size or lower pixels_per_unit. A subject's near corners fall below the anchor by "
        "depth * sin(elevation) * pixels_per_unit"
    ]


# --- contact sheet


def checker(height, width):
    cells = ((np.arange(height)[:, None] // 8 + np.arange(width)[None, :] // 8) % 2).astype(np.uint8)
    grey = np.where(cells == 0, 70, 96).astype(np.uint8)
    return np.repeat(grey[..., None], 3, axis=2)


def contact_sheet(files, directions, order, anchor, columns, size):
    """A picture with a row per direction and the frames across, on a checkerboard, the anchor marked in red."""
    picks = np.unique(np.round(np.linspace(0, len(order) - 1, min(columns, len(order)))).astype(int))
    width, height = size
    step = max(1, math.ceil(len(picks) * width / SHEET_MAX_WIDTH))
    cell_w, cell_h = math.ceil(width / step), math.ceil(height / step)
    sheet = np.zeros((len(directions) * cell_h, len(picks) * cell_w, 3), dtype=np.uint8)
    for row, direction in enumerate(directions):
        for column, pick in enumerate(picks):
            frame = read_rgba(files[(direction, order[pick])])[::step, ::step]
            h, w = frame.shape[:2]
            back = checker(cell_h, cell_w)
            alpha = (frame[..., 3:4].astype(np.float32)) / 255.0
            back[:h, :w] = np.rint(frame[..., :3] * alpha + back[:h, :w] * (1 - alpha)).astype(np.uint8)
            ax, ay = int(round(anchor[0] / step)), int(round(anchor[1] / step))
            for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
                if 0 <= ay + dy < cell_h and 0 <= ax + dx < cell_w:
                    back[ay + dy, ax + dx] = (255, 40, 40)
            sheet[row * cell_h : (row + 1) * cell_h, column * cell_w : (column + 1) * cell_w] = back
    return np.concatenate([sheet, np.full(sheet.shape[:2] + (1,), 255, dtype=np.uint8)], axis=2), [
        int(order[p]) for p in picks
    ]


def note(path, record):
    """Append one line to the progress file; progress is a courtesy and never stops a render."""
    if path:
        with contextlib.suppress(OSError), open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")


# --- the recipe


def sprite_render(args):
    wanted = read_arguments(args)
    scene = bpy.context.scene
    objects, rigs, root, shared = find_subject(wanted["subject"])
    holder, action = pick_action(wanted, objects, rigs, root)
    frames = sample_frames(wanted, action, scene)
    directions = wanted["directions"]
    total = len(frames) * len(directions)
    if total > MAX_FRAMES:
        raise ValueError(
            f"{total} frames is over the limit of {MAX_FRAMES}; render fewer directions or frames per call"
        )
    width, height = wanted["size"]
    if total * width * height > MAX_PIXELS:
        raise ValueError(
            f"{total} frames of {width}x{height} is over the budget of {MAX_PIXELS} pixels; use fewer or smaller"
        )
    name = wanted["name"] or re.sub(r"[^A-Za-z0-9_.-]+", "_", wanted["subject"]).strip("_.-")[:40] or "sprite"
    clip = wanted["clip"] or (label(action.name.replace(" ", "_"), "action") if action else "still")
    loop = wanted["loop"] if wanted["loop"] is not None else action is not None
    output = wanted["output_dir"]
    files = {
        (direction, frame): os.path.join(output, f"{name}_{clip}_{direction}_{frame:04d}.png")
        for direction in directions
        for frame in frames
    }
    existing = [os.path.basename(path) for path in files.values() if os.path.exists(path)]
    if existing and wanted["on_exists"] == "error":
        raise ValueError(
            f"{len(existing)} of the frames already exist ({', '.join(existing[:3])}...): set on_exists to "
            "replace or skip, or choose another output_dir, name or clip"
        )
    os.makedirs(output, exist_ok=True)
    if not os.access(output, os.W_OK):
        raise ValueError(f"'output_dir' cannot be written: {output}")

    progress, cancel = args.get("_progress_file"), args.get("_cancel_file")
    scope, created = Scope(), []
    made_animation_data = False
    frame_before = scene.frame_current
    began = time.monotonic()
    notes = [shared] if shared else []
    stopped = None
    rendered = skipped = 0
    results = {}
    try:
        if action is not None:
            made_animation_data = holder.animation_data is None
            data = holder.animation_data or holder.animation_data_create()
            scope.put(data, "action", action)
            slots = getattr(action, "slots", None)
            if slots and hasattr(data, "action_slot") and data.action_slot is None:
                with contextlib.suppress(Exception):
                    data.action_slot = slots[0]
        scene.frame_set(frames[0])
        depsgraph = bpy.context.evaluated_depsgraph_get()
        floor, corners = world_bounds(objects, depsgraph)
        if wanted["anchor"] is not None:
            anchor_world = Vector(wanted["anchor"])
        else:
            origin = root.matrix_world.translation
            anchor_world = Vector((origin.x, origin.y, floor if math.isfinite(floor) else origin.z))
        reach = max([(point - anchor_world).length for point in corners], default=1.0)
        distance = max(10.0, 4.0 * reach)
        keep = {item.name for item in objects}
        for item in scene.objects:
            if item.name not in keep and not item.hide_render:
                scope.put(item, "hide_render", True)
        if wanted["lighting"] != "scene":
            for item in objects:
                if item.type == "LIGHT" and not item.hide_render:
                    scope.put(item, "hide_render", True)
        configure_render(scene, wanted, scope)
        lights, aim = build_lighting(scene, wanted, scope)
        created.extend(lights)
        camera_data = bpy.data.cameras.new("SpriteCam")
        created.append(("camera", camera_data))
        camera_data.type = "ORTHO"
        camera_data.ortho_scale = max(width, height) / wanted["ppu"]
        camera_data.sensor_fit = "AUTO"
        camera_data.clip_start, camera_data.clip_end = 0.01, distance * 4 + reach * 2
        longest = max(width, height)
        camera_data.shift_x = -(wanted["anchor_px"][0] - width / 2) / longest
        camera_data.shift_y = (wanted["anchor_px"][1] - height / 2) / longest
        camera = bpy.data.objects.new("SpriteCam", camera_data)
        scene.collection.objects.link(camera)
        created.append(("object", camera))
        scope.put(scene, "camera", camera)
        if wanted["lighting"] == "scene":
            notes.append("lighting 'scene' keeps the lights fixed in the world, so each direction is lit differently")
        for direction in directions:
            placed, rotation = camera_matrix(anchor_world, direction, wanted, distance)
            camera.matrix_world = placed
            if aim:
                aim(rotation)
            for frame in frames:
                path = files[(direction, frame)]
                if cancel and os.path.exists(cancel):
                    stopped = "cancelled"
                    break
                if wanted["on_exists"] == "skip" and os.path.exists(path):
                    picture = read_rgba(path)
                    if picture.shape[:2] != (height, width):
                        raise ValueError(f"{os.path.basename(path)} exists with another size; use on_exists replace")
                    skipped += 1
                else:
                    shot = time.monotonic()
                    scene.frame_set(frame)
                    if wanted["follow_root"]:
                        here = root.matrix_world.translation
                        placed, rotation = camera_matrix(
                            Vector((here.x, here.y, anchor_world.z)), direction, wanted, distance
                        )
                        camera.matrix_world = placed
                        if aim:
                            aim(rotation)
                    bpy.ops.render.render(write_still=False)
                    temporary = path + ".render"
                    try:
                        bpy.data.images["Render Result"].save_render(temporary, scene=scene)
                        picture = read_rgba(temporary)
                    finally:
                        with contextlib.suppress(FileNotFoundError):
                            os.unlink(temporary)
                    # Blender's own file carries the date and render times, so the same picture would differ byte for
                    # byte; the frame is written again from its pixels, with nothing in it but the picture
                    write_atomic(path, png_bytes(picture))
                    rendered += 1
                    note(
                        progress, {"direction": direction, "frame": frame, "seconds": round(time.monotonic() - shot, 3)}
                    )
                results[(direction, frame)] = {**measure(picture, wanted["alpha_threshold"]), "size": [width, height]}
            if stopped:
                break
    finally:
        scene.frame_set(frame_before)
        scope.undo()
        remove_created(created)
        if made_animation_data:
            with contextlib.suppress(Exception):
                holder.animation_data_clear()
    run = {
        "name": name,
        "clip": clip,
        "loop": loop,
        "action": action,
        "holder": holder,
        "root": root,
        "objects": objects,
        "frames": frames,
        "directions": directions,
        "files": files,
        "results": results,
        "anchor_world": anchor_world,
        "rendered": rendered,
        "skipped": skipped,
        "stopped": stopped,
        "seconds": time.monotonic() - began,
        "notes": notes,
    }
    return finish(wanted, run)


def finish(wanted, run):
    """Write sprites.json, run the checks and make the preview."""
    width, height = wanted["size"]
    anchor_px = wanted["anchor_px"]
    done = [(d, f) for d in run["directions"] for f in run["frames"] if (d, f) in run["results"]]
    records = []
    for direction, frame in done:
        path = run["files"][(direction, frame)]
        measured = run["results"][(direction, frame)]
        records.append(
            {
                "file": os.path.basename(path),
                "clip": run["clip"],
                "direction": direction,
                "direction_index": run["directions"].index(direction),
                "frame": frame,
                "index": run["frames"].index(frame),
                "anchor": anchor_px,
                "bbox": measured["bbox"],
                "opaque": measured["opaque"],
                "edges": measured["edges"],
                "sha256": sha256_file(path),
            }
        )
    checks = judge(records, anchor_px[1]) if records else {"ok": False, "empty": [], "clipped": [], "counts": {}}
    complete = len(done) == len(run["files"])
    scene = bpy.context.scene
    manifest = {
        "format": FORMAT,
        "recipe": {"id": OWNER, "version": VERSION},
        "blender": bpy.app.version_string,
        "source": {
            "file": bpy.data.filepath or None,
            "subject": wanted["subject"],
            "objects": [item.name for item in run["objects"]][:200],
            "root": run["root"].name,
            "armature": run["holder"].name if run["action"] is not None else None,
            "action": run["action"].name if run["action"] is not None else None,
        },
        "clip": {"name": run["clip"], "loop": run["loop"], "frames": run["frames"], "fps": scene.render.fps},
        "view": {
            "projection": "orthographic",
            "elevation": wanted["elevation"],
            "pixels_per_unit": wanted["ppu"],
            "size": [width, height],
            "anchor": anchor_px,
            "anchor_world": [round(value, 5) for value in run["anchor_world"]],
            "directions": run["directions"],
            "forward": wanted["forward"],
            "follow_root": wanted["follow_root"],
            "lighting": wanted["lighting"],
            "shadows": wanted["shadows"],
        },
        "render": {"engine": "CYCLES", "device": wanted["device"], "samples": wanted["samples"], "seed": 0},
        "complete": complete,
        "frames": records,
        "checks": checks,
    }
    manifest_path = os.path.join(wanted["output_dir"], MANIFEST)
    write_atomic(manifest_path, (json.dumps(manifest, indent=1) + "\n").encode("utf-8"))
    result = {
        "output_dir": wanted["output_dir"],
        "manifest": manifest_path,
        "clip": run["clip"],
        "directions": run["directions"],
        "frame_numbers": run["frames"],
        "size": [width, height],
        "anchor_px": anchor_px,
        "anchor_world": manifest["view"]["anchor_world"],
        "scale": {"pixels_per_unit": wanted["ppu"], "world_per_pixel": round(1 / wanted["ppu"], 6)},
        "rendered": run["rendered"],
        "skipped": run["skipped"],
        "stopped": run["stopped"],
        "seconds": round(run["seconds"], 2),
        "checks": checks,
        "notes": [*run["notes"], *clip_advice(checks)],
    }
    if wanted["preview"] and complete:
        result["preview"] = sheet_preview(wanted, run)
    return result


def sheet_preview(wanted, run):
    spec = wanted["preview"]
    sheet, picked = contact_sheet(
        run["files"], run["directions"], run["frames"], wanted["anchor_px"], spec["columns"], wanted["size"]
    )
    data = png_bytes(sheet)
    shown = {
        "path": spec["path"],
        "frames": picked,
        "directions": run["directions"],
        "size": [sheet.shape[1], sheet.shape[0]],
    }
    if spec["path"]:
        os.makedirs(os.path.dirname(spec["path"]), exist_ok=True)
        write_atomic(spec["path"], data)
    if spec["inline"]:
        if len(data) <= INLINE_MAX_BYTES:
            shown["png_base64"] = base64.b64encode(data).decode("ascii")
        else:
            shown["inline_skipped"] = (
                f"the contact sheet is {len(data)} bytes, over {INLINE_MAX_BYTES}; use fewer columns"
            )
    return shown


try:
    __result__ = sprite_render(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
