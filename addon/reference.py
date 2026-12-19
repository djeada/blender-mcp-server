"""Reference pictures: attach one to a camera, keep named regions with the project, and measure a render against it.

Nothing here judges how close a render is. It reports numbers (mean colour, luminance, ratios and a histogram
distance per named region and for the whole picture) and can draw the comparison, so a person or a model can decide.
The pictures are read as the files store them: 8-bit PNG and JPEG as display values, float pictures (16-bit PNG,
EXR, HDR) converted to display values with the sRGB curve.
"""

from __future__ import annotations

import base64
import contextlib
import json
import math
import os
import shutil
import tempfile
from typing import TYPE_CHECKING, Any

import bpy
import numpy as np

from . import images, render_settings
from . import reference_math as rm
from .protocol import BridgeError, MissingResourceError
from .resources import WATCH

if TYPE_CHECKING:
    from .paths import PathPolicy

TAG = "mcp_reference"  # on the image datablocks this module attaches
SET_KEY = "mcp_reference_regions"  # on the scene, so the sets are saved with the .blend
MAX_SETS = 20
MAX_CAMERAS = 50
ANALYSIS_SIDE = 1024  # larger pictures are shrunk to this before measuring; it keeps memory small
OPERATIONS = ("attach", "remove", "save_regions", "remove_regions")
IMAGES = ("side_by_side", "overlay", "edges")
FITS = ("stretch", "crop")
DISPLAYS = {"FRONT": "FRONT", "BACK": "BACK"}
FRAMES = ("FIT", "CROP", "STRETCH")


# --- region sets, kept on the scene


def _sets(scene) -> dict:
    try:
        stored = json.loads(scene.get(SET_KEY, "{}"))
    except (TypeError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _store_sets(scene, sets: dict) -> None:
    scene[SET_KEY] = json.dumps(sets, separators=(",", ":"), sort_keys=True)


def _set_summary(sets: dict, full: bool = True) -> dict:
    return {
        name: {"count": len(regions), **({"regions": regions} if full else {})}
        for name, regions in sorted(sets.items())
    }


# --- cameras and the pictures attached to them


def _camera(name: str | None):
    scene = bpy.context.scene
    camera = bpy.data.objects.get(name) if name else scene.camera
    if camera is None:
        raise MissingResourceError(f"No camera named '{name}'" if name else "The scene has no camera; give 'camera'")
    if camera.type != "CAMERA":
        raise MissingResourceError(f"'{camera.name}' is a {camera.type.lower()}, not a camera")
    return camera


def _ours(background) -> bool:
    return background.image is not None and bool(background.image.get(TAG))


def _size(image) -> list[int]:
    return [int(image.size[0]), int(image.size[1])]


def _describe(index: int, background) -> dict:
    image = background.image
    return {
        "index": index,
        "image": image.name if image else None,
        "filepath": bpy.path.abspath(image.filepath) if image and image.filepath else None,
        "size": _size(image) if image else None,
        "opacity": round(background.alpha, 4),
        "scale": round(background.scale, 4),
        "offset": [round(value, 4) for value in background.offset],
        "display": background.display_depth,
        "frame": background.frame_method,
        "visible": bool(getattr(background, "show_background_image", True)),
        "made_by_tool": _ours(background),
    }


def list_references(params: dict) -> dict:
    scene = bpy.context.scene
    if params.get("camera"):
        cameras = [_camera(params["camera"])]
    else:
        cameras = [obj for obj in bpy.data.objects if obj.type == "CAMERA" and obj.data.background_images]
        if scene.camera is not None and scene.camera not in cameras:
            cameras.insert(0, scene.camera)
    shown = [
        {
            "camera": camera.name,
            "is_scene_camera": camera == scene.camera,
            "shown_in_viewport": bool(camera.data.show_background_images),
            "references": [_describe(i, bg) for i, bg in enumerate(camera.data.background_images)],
        }
        for camera in cameras[:MAX_CAMERAS]
    ]
    return {
        "cameras": shown,
        "truncated": len(cameras) > MAX_CAMERAS,
        "region_sets": _set_summary(_sets(scene)),
        "note": "A camera's background pictures show in the viewport's camera view, not in renders; "
        "blender_reference_compare draws the overlay for a render.",
    }


def _check_frame_choices(params: dict) -> tuple[str, str]:
    display = str(params.get("display", "FRONT")).upper()
    frame = str(params.get("frame", "FIT")).upper()
    if display not in DISPLAYS:
        raise ValueError("'display' must be FRONT (over the 3D view) or BACK (behind it)")
    if frame not in FRAMES:
        raise ValueError(f"'frame' must be one of {', '.join(FRAMES)}")
    return display, frame


def _attach(params: dict, policy: PathPolicy) -> dict:
    if not params.get("filepath"):
        raise ValueError("attach needs 'filepath', the reference picture")
    camera = _camera(params.get("camera"))
    display, frame = _check_frame_choices(params)
    offset = params.get("offset") or [0.0, 0.0]
    if len(offset) != 2 or not all(-1 <= value <= 1 for value in offset):
        raise ValueError("'offset' must be two numbers from -1 to 1")
    path = images.validate_path(params["filepath"], policy, "Reference image")
    known = {image.name for image in bpy.data.images}
    try:
        image = bpy.data.images.load(path, check_existing=True)
    except RuntimeError as error:
        raise ValueError("Blender cannot read this reference image") from error
    created = image.name not in known
    problem = images.decode_problem(image, "Reference image")
    if problem:
        if created:
            bpy.data.images.remove(image)
        raise ValueError(problem)
    data = camera.data
    existing = next((bg for bg in data.background_images if _ours(bg)), None)
    updated = existing is not None
    background = existing or data.background_images.new()
    previous = background.image
    background.image = image
    background.alpha = params.get("opacity", 0.5)
    background.scale = params.get("scale", 1.0)
    background.offset = offset
    background.display_depth = display
    background.frame_method = frame
    if hasattr(background, "show_background_image"):
        background.show_background_image = True
    data.show_background_images = True
    image[TAG] = camera.name
    if previous is not None and previous != image and previous.get(TAG) and previous.users == 0:
        bpy.data.images.remove(previous)
    scene = bpy.context.scene
    aspect = scene.render.resolution_x / scene.render.resolution_y
    shape = image.size[0] / image.size[1]
    notes = []
    if abs(aspect - shape) / max(aspect, shape) > 0.02:
        notes.append(
            f"The picture's shape ({shape:.3f}) differs from the render's ({aspect:.3f}); "
            "in blender_reference_compare use fit='crop' to compare the part they share"
        )
    return {
        "camera": camera.name,
        "updated": updated,
        "reference": _describe(list(data.background_images).index(background), background),
        "notes": notes,
    }


def _remove(params: dict) -> dict:
    camera = _camera(params.get("camera"))
    data = camera.data
    ours = [bg for bg in data.background_images if _ours(bg)]
    if not ours:
        raise MissingResourceError(f"'{camera.name}' has no reference picture that this tool attached")
    freed = []
    for background in ours:
        image = background.image
        background.image = None  # removing the slot alone leaves the picture's user count behind
        data.background_images.remove(background)
        if image.users == 0:
            freed.append(image.name)
            bpy.data.images.remove(image)
    return {"camera": camera.name, "removed": len(ours), "freed_images": freed}


def _save_regions(params: dict) -> dict:
    name = params.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > rm.MAX_NAME:
        raise ValueError(f"save_regions needs a 'name' of 1-{rm.MAX_NAME} characters")
    regions = [{"name": r["name"], "box": r["box"]} for r in rm.parse_regions(params.get("regions"))]
    scene = bpy.context.scene
    sets = _sets(scene)
    existed = name in sets
    if existed and not params.get("replace"):
        raise ValueError(f"A region set '{name}' already exists; pass replace=true to change it")
    if not existed and len(sets) >= MAX_SETS:
        raise ValueError(f"At most {MAX_SETS} region sets; remove one first")
    sets[name] = regions
    _store_sets(scene, sets)
    return {"saved": name, "replaced": existed, "count": len(regions), "regions": regions}


def _remove_regions(params: dict) -> dict:
    name = params.get("name")
    scene = bpy.context.scene
    sets = _sets(scene)
    if name not in sets:
        raise MissingResourceError(f"No region set named '{name}'")
    del sets[name]
    _store_sets(scene, sets)
    return {"removed": name, "region_sets": _set_summary(sets, full=False)}


def update(params: dict, *, policy: PathPolicy) -> dict:
    operation = params.get("operation")
    if operation not in OPERATIONS:
        raise ValueError(f"'operation' must be one of {', '.join(OPERATIONS)}")
    if operation == "attach":
        return _attach(params, policy)
    if operation == "remove":
        return _remove(params)
    if operation == "save_regions":
        return _save_regions(params)
    return _remove_regions(params)


# --- reading a picture as numbers


def _read(path: str, label: str) -> tuple:
    """The picture as top-row-first display values (h, w, 3), plus facts about it."""
    try:
        image = bpy.data.images.load(path, check_existing=False)
    except RuntimeError as error:
        raise ValueError(f"Blender cannot read the {label} picture") from error
    try:
        problem = images.decode_problem(image, f"The {label} picture")
        if problem:
            raise ValueError(problem)
        width, height = int(image.size[0]), int(image.size[1])
        longest = max(width, height)
        if longest > ANALYSIS_SIDE:
            image.scale(max(1, round(width * ANALYSIS_SIDE / longest)), max(1, round(height * ANALYSIS_SIDE / longest)))
        columns, rows, channels = int(image.size[0]), int(image.size[1]), int(image.channels)
        flat = np.empty(columns * rows * channels, dtype=np.float32)
        image.pixels.foreach_get(flat)
        values = flat.reshape(rows, columns, channels)
        rgb = values[..., :3] if channels >= 3 else np.repeat(values[..., :1], 3, axis=-1)
        transparent = channels == 4 and float(np.min(values[..., 3])) < 0.99
        if image.is_float:
            rgb = rm.srgb_encode(rgb)
        array = np.ascontiguousarray(np.clip(rgb[::-1], 0.0, 1.0), dtype=np.float32)
        return array, {
            "size": [width, height],
            "analysed_at": [columns, rows],
            "float": bool(image.is_float),
            "transparent": transparent,
        }
    finally:
        bpy.data.images.remove(image)


@contextlib.contextmanager
def _rendered(camera, longest: int, samples: int | None, policy: PathPolicy):
    """Render the camera into a temporary folder; the scene's settings come back afterwards."""
    from . import rendering

    scene = bpy.context.scene
    render = scene.render
    scale = longest / max(render.resolution_x, render.resolution_y)
    width, height = max(1, round(render.resolution_x * scale)), max(1, round(render.resolution_y * scale))
    rendering.check_render_budget(width, height, 100, policy)
    previous_samples = None
    if samples is not None:
        previous_samples = render_settings._read(scene, "samples")
        if previous_samples is None:
            raise ValueError(f"The {render.engine} engine has no 'samples'; leave them out")
    image_settings = render.image_settings
    saved = {
        "camera": scene.camera,
        "x": render.resolution_x,
        "y": render.resolution_y,
        "percentage": render.resolution_percentage,
        "filepath": render.filepath,
        "format": image_settings.file_format,
        "mode": image_settings.color_mode,
        "depth": image_settings.color_depth,
        "extension": render.use_file_extension,
        "stamp": render.use_stamp,
        "border": render.use_border,
        "compositing": render.use_compositing,
    }
    directory = tempfile.mkdtemp(prefix="mcp-reference-")
    path = os.path.join(directory, "render.png")
    try:
        scene.camera = camera
        render.resolution_x, render.resolution_y, render.resolution_percentage = width, height, 100
        render.use_file_extension, render.use_stamp, render.use_border = True, False, False
        image_settings.file_format, image_settings.color_mode, image_settings.color_depth = "PNG", "RGB", "8"
        if policy.restricts_outputs:
            render.use_compositing = False  # File Output nodes could write outside the allowed folders
        if samples is not None:
            render_settings._write(scene, "samples", samples)
        render.filepath = path
        WATCH.note_render()
        if "CANCELLED" in bpy.ops.render.render(write_still=True, scene=scene.name):
            raise BridgeError("command_failed", "Blender cancelled the render")
        if not os.path.isfile(path):
            raise BridgeError("command_failed", "Blender did not write the render")
        yield path, [width, height]
    finally:
        try:
            if previous_samples is not None:
                render_settings._write(scene, "samples", previous_samples)
        finally:
            scene.camera = saved["camera"]
            render.resolution_x, render.resolution_y, render.resolution_percentage = (
                saved["x"],
                saved["y"],
                saved["percentage"],
            )
            render.filepath = saved["filepath"]
            image_settings.file_format, image_settings.color_mode, image_settings.color_depth = (
                saved["format"],
                saved["mode"],
                saved["depth"],
            )
            render.use_file_extension, render.use_stamp, render.use_border = (
                saved["extension"],
                saved["stamp"],
                saved["border"],
            )
            render.use_compositing = saved["compositing"]
            shutil.rmtree(directory, ignore_errors=True)


def _write_png(array, path: str) -> int:
    """Save a top-row-first (h, w, 3) picture as an 8-bit PNG and return its size in bytes."""
    height, width = array.shape[:2]
    rgba = np.ones((height, width, 4), dtype=np.float32)
    rgba[..., :3] = np.clip(array[::-1], 0.0, 1.0)
    image = bpy.data.images.new("mcp-reference-output", width, height, alpha=True)
    try:
        image.pixels.foreach_set(rgba.ravel())
        image.filepath_raw = path
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)
    return os.path.getsize(path)


def _regions_to_use(params: dict, scene) -> tuple[list[dict], str | None]:
    if params.get("regions") and params.get("region_set"):
        raise ValueError("Give 'regions' or 'region_set', not both")
    if params.get("region_set"):
        sets = _sets(scene)
        if params["region_set"] not in sets:
            known = ", ".join(sorted(sets)) or "none saved"
            raise MissingResourceError(f"No region set named '{params['region_set']}' ({known})")
        return rm.parse_regions(sets[params["region_set"]]), params["region_set"]
    if params.get("regions"):
        return rm.parse_regions(params["regions"]), None
    return [], None


def _reference_path(params: dict, policy: PathPolicy, scene) -> str:
    if params.get("reference"):
        return images.validate_path(params["reference"], policy, "Reference image")
    camera = _camera(params.get("camera"))
    attached = next((bg for bg in camera.data.background_images if _ours(bg)), None)
    if attached is None:
        raise ValueError(f"Give 'reference' (a picture), or attach one to '{camera.name}' with blender_reference_set")
    return images.validate_path(bpy.path.abspath(attached.image.filepath), policy, "Reference image")


def _pictures(names, render, reference, regions, opacity, size, draw):
    """The requested comparison pictures, each as a top-row-first array."""
    shape = rm.fit_inside(render, size).shape[:2]
    left = rm.resize(render, shape[1], shape[0])
    right = rm.resize(reference, shape[1], shape[0])
    shown = regions if draw else []
    built = {}
    for name in names:
        if name == "side_by_side":
            built[name] = rm.side_by_side(left, right, shown)
        elif name == "overlay":
            built[name] = rm.draw_boxes(rm.overlay(left, right, opacity), shown)
        else:
            built[name] = rm.draw_boxes(rm.edges(left, right), shown)
    return built


def compare(params: dict, *, policy: PathPolicy) -> dict:
    scene = bpy.context.scene
    names = list(dict.fromkeys(params.get("images") or []))
    if any(name not in IMAGES for name in names):
        raise ValueError(f"'images' may list: {', '.join(IMAGES)}")
    fit = params.get("fit", "stretch")
    if fit not in FITS:
        raise ValueError(f"'fit' must be one of {', '.join(FITS)}")
    regions, region_set = _regions_to_use(params, scene)
    reference_path = _reference_path(params, policy, scene)
    directory = None
    if params.get("save_directory"):
        # Fixed file names: nothing from the scene reaches the filesystem path.
        directory = os.path.dirname(
            policy.prepare_output_path(os.path.join(params["save_directory"], "reference_compare.png"))
        )

    notes: list[str] = []
    if params.get("render"):
        render_path = images.validate_path(params["render"], policy, "Render")
        render, render_info = _read(render_path, "render")
        source = {"source": "file", "path": render_path, **render_info}
    else:
        camera = _camera(params.get("camera"))
        with _rendered(camera, params["resolution"], params.get("samples"), policy) as (path, size):
            render, render_info = _read(path, "render")
        source = {
            "source": "camera",
            "camera": camera.name,
            "engine": scene.render.engine,
            "rendered_at": size,
            **render_info,
        }
    reference, reference_info = _read(reference_path, "reference")
    for label, info in (("render", render_info), ("reference", reference_info)):
        if info["transparent"]:
            notes.append(f"The {label} has transparent pixels; they are measured as stored (usually black)")

    render, reference, aspect = rm.match_aspect(render, reference, fit)
    if not aspect["matched"]:
        notes.append(
            "The two pictures have different shapes, so the same box covers different parts of each; "
            "use fit='crop' to compare the part they share"
        )
    rows = [rm.compare_region(render, reference, region) for region in regions]
    with_ratio = [row for row in rows if row["luminance_ratio"]]
    furthest = sorted(with_ratio, key=lambda row: abs(math.log(row["luminance_ratio"])), reverse=True)[:3]
    report: dict[str, Any] = {
        "render": source,
        "reference": {"path": reference_path, **reference_info},
        "fit": aspect,
        "region_set": region_set,
        "regions": rows,
        "furthest_from_reference": [
            {"name": row["name"], "luminance_ratio": row["luminance_ratio"]} for row in furthest
        ],
        "whole_image": rm.whole_image(render, reference),
        "meaning": "Ratios are render divided by reference, on display values: 1 is identical, below 1 darker.",
        "images": [],
        "notes": notes,
    }

    if names:
        built = _pictures(
            names,
            render,
            reference,
            regions,
            params.get("opacity", 0.5),
            params["image_size"],
            params.get("draw_regions", True),
        )
        scratch = tempfile.mkdtemp(prefix="mcp-reference-")
        try:
            total = 0
            for name, array in built.items():
                path = os.path.join(scratch, f"{name}.png")
                size = _write_png(array, path)
                entry = {"name": name, "width": int(array.shape[1]), "height": int(array.shape[0]), "bytes": size}
                if directory:
                    entry["path"] = os.path.join(directory, f"reference_{name}.png")
                    shutil.copyfile(path, entry["path"])
                if params["include_images"]:
                    if total + size > params["max_bytes"]:
                        entry["omitted"] = (
                            f"over max_bytes={params['max_bytes']}; lower image_size or ask for fewer images"
                        )
                        notes.append(
                            f"Image '{name}' was left out: it is {size} bytes and max_bytes is {params['max_bytes']}"
                        )
                    else:
                        total += size
                        with open(path, "rb") as handle:
                            entry["png_base64"] = base64.b64encode(handle.read()).decode("ascii")
                report["images"].append(entry)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    return report
