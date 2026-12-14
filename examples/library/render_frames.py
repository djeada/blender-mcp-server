"""Render a range of frames one at a time, safely: skip what exists, write atomically, report time and memory.

A long render can run out of memory, be killed, or be cancelled. This recipe makes any of those cheap: each frame is
written to a temporary name and renamed when complete, so a file that exists is a whole frame; frames that already
exist are skipped, so running the same arguments again carries on at the first missing one; and it stops cleanly
between frames when asked to (a cancel from blender_job_cancel, or memory over a limit you set). Run it in a separate
Blender with blender_recipe_run (transport headless, background true) so the open session is never at risk, and read
blender_job_status for the seconds and memory of every frame so far.

Args:
    output_dir (str): Folder for the frames; created if missing.
    prefix (str): File name start; the frame number (four digits) and extension follow. Default: frame_
    frame_start (int): First frame. Default: the scene's first frame
    frame_end (int): Last frame, included. Default: the scene's last frame
    frame_step (int): Render every n-th frame. Default: 1
    file_format (str): PNG, JPEG or OPEN_EXR (a single-layer file). Default: PNG
    skip_existing (bool): Leave a frame alone if its file exists. Default: true
    engine (str): CYCLES, EEVEE or WORKBENCH; the scene's own if omitted.
    samples (int): Samples per pixel for Cycles or EEVEE; the scene's own if omitted.
    resolution (list[int]): [width, height] at 100 percent; the scene's own if omitted.
    motion_blur (bool): Turn motion blur on or off; the scene's own if omitted.
    persistent_data (bool): Cycles keeps scene data between frames: faster, and holds more memory. Default: false
    memory_budget_mb (int): Refuse to start if the estimated peak is over this (see blender_scene_query render_memory).
    stop_above_mb (int): After a frame, stop cleanly if the process holds more than this; run it again in a new process.

Result:
    output_dir, frames (start, end, step, total), rendered and skipped (frame numbers), stopped (null, or cancelled,
    memory or error), next_frame (the first frame not done, or null), error, seconds (total and per rendered frame:
    min, mean, max), memory_mb (resident at the start and the end, and the most the process reached), estimate (the
    memory estimate made before starting) and settings (what the recipe changed for the run; the scene is put back).

The scene's engine, samples, resolution, motion blur, persistent-data setting and current frame are restored when it
finishes. Cancel is read from the file named by the _cancel_file argument and progress is appended to _progress_file;
both are set by the job runner and absent otherwise. Invalid input returns {"recipe_error": reason} and renders nothing.
"""

import contextlib
import json
import os
import sys
import time
from typing import Any

import bpy

# --- estimate: begin
MB = 1024 * 1024
BYTES_PER_TRIANGLE = {"CYCLES": 160, "EEVEE": 100, "WORKBENCH": 80}
BYTES_PER_INSTANCE = {"CYCLES": 2048, "EEVEE": 512, "WORKBENCH": 256}
BYTES_PER_PIXEL = {"CYCLES": 64, "EEVEE": 128, "WORKBENCH": 48}
DENOISE_PER_PIXEL = 48
PASS_PER_PIXEL = 16
STRAND_BYTES = 1500
VOLUME_OBJECT_MB = 256
SHADER_VOLUME_MB = 32
MESH_TYPES = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
FREE_PASSES = {"use_pass_combined", "use_pass_z", "use_pass_cryptomatte_accurate"}  # on by default, or not a pass
LEVELLED = {"SUBSURF": ("levels", "render_levels"), "MULTIRES": ("levels", "render_levels")}


def engine_family(engine):
    if engine == "CYCLES":
        return "CYCLES"
    return "WORKBENCH" if "WORKBENCH" in engine else "EEVEE"


def render_factor(original):
    """How many times more triangles the render makes than the viewport shows, from subdivision levels."""
    factor = 1.0
    for modifier in original.modifiers:
        names = LEVELLED.get(modifier.type)
        if names is None:
            continue
        view = 4 ** getattr(modifier, names[0], 0) if modifier.show_viewport else 1
        render = 4 ** getattr(modifier, names[1], 0) if modifier.show_render else 1
        factor *= render / view
    return factor


def evaluated_triangles(obj):
    try:
        mesh = obj.to_mesh()
    except RuntimeError:  # an object with nothing to convert
        return 0
    try:
        mesh.calc_loop_triangles()
        return len(mesh.loop_triangles)
    finally:
        obj.to_mesh_clear()


def image_nodes(tree, seen):
    """Every image in a node tree, groups included, and whether its output reaches a volume socket."""
    images: list[Any] = []
    volume = False
    if tree is None or tree.name_full in seen:
        return images, volume
    seen.add(tree.name_full)
    for node in tree.nodes:
        if node.type in {"TEX_IMAGE", "TEX_ENVIRONMENT"} and node.image is not None:
            images.append(node.image)
        elif node.type == "GROUP":
            found, inner = image_nodes(node.node_tree, seen)
            images += found
            volume = volume or inner
        elif node.type == "OUTPUT_MATERIAL":
            socket = node.inputs.get("Volume")
            volume = volume or (socket is not None and socket.is_linked)
    return images, volume


def image_bytes(image):
    width, height = image.size[0], image.size[1]
    tiles = len(image.tiles) if image.source == "TILED" else 1
    return width * height * 4 * (4 if image.is_float else 1) * max(tiles, 1)


def estimate_render(scene, depsgraph, width, height, engine, baseline_mb):
    """What rendering needs on top of the memory the process already holds."""
    family = engine_family(engine)
    seen, unique, copies = set(), {}, 0
    strands, shader_volumes, volume_objects = 0, 0, 0
    material_seen: set[Any] = set()
    images, originals = {}, {}
    for instance in depsgraph.object_instances:
        obj = instance.object
        original = obj.original
        owner = instance.parent.original if instance.is_instance and instance.parent else original
        if owner.hide_render or (obj.type not in MESH_TYPES and obj.type != "VOLUME"):
            continue
        originals[original.name_full] = original
        if obj.type == "VOLUME":
            volume_objects += 1 if original.name_full not in seen else 0
            seen.add(original.name_full)
            continue
        data = original.data.name_full if original.data is not None else original.name_full
        key = original.name_full if any(item.show_render for item in original.modifiers) else data
        if key in unique:
            copies += 1
            continue
        factor = render_factor(original)
        unique[key] = (original.name_full, evaluated_triangles(obj) * factor, factor)
    for original in originals.values():
        for system in getattr(original, "particle_systems", ()):
            settings = system.settings
            if settings.type == "HAIR":
                children = settings.rendered_child_count if settings.child_type != "NONE" else 0
                strands += settings.count * (1 + children)
        has_volume = False
        for slot in original.material_slots:
            material = slot.material
            if material is None or not material.use_nodes:
                continue
            found, volume = image_nodes(material.node_tree, material_seen)
            has_volume = has_volume or volume
            images.update({image.name_full: image for image in found})
        shader_volumes += 1 if has_volume else 0
    world = scene.world
    if world is not None and world.use_nodes:
        found, _ = image_nodes(world.node_tree, material_seen)
        images.update({image.name_full: image for image in found})

    triangles = sum(item[1] for item in unique.values())
    geometry = (
        triangles * BYTES_PER_TRIANGLE[family] + copies * BYTES_PER_INSTANCE[family] + strands * STRAND_BYTES
    ) / MB
    textures = sum(image_bytes(image) for image in images.values()) / MB
    volumes = volume_objects * VOLUME_OBJECT_MB + shader_volumes * SHADER_VOLUME_MB
    scale = scene.render.resolution_percentage / 100
    pixels = max(1, int(width * scale)) * max(1, int(height * scale))
    layer = scene.view_layers[0]
    extra = sum(
        1
        for name in dir(layer)
        if name.startswith("use_pass_") and name not in FREE_PASSES and getattr(layer, name, False)
    )
    per_pixel = BYTES_PER_PIXEL[family] + PASS_PER_PIXEL * extra
    if family == "CYCLES" and scene.cycles.use_denoising:
        per_pixel += DENOISE_PER_PIXEL
    buffers = pixels * per_pixel / MB
    needed = geometry + textures + volumes + buffers
    largest = sorted(unique.values(), key=lambda item: -item[1])[:3]
    return {
        "engine": engine,
        "resolution": [width, height],
        "triangles": int(triangles),
        "instances": copies,
        "strands": int(strands),
        "images": len(images),
        "volumes": volume_objects + shader_volumes,
        "largest": [
            {"object": name, "triangles": int(count), **({"render_factor": factor} if factor != 1 else {})}
            for name, count, factor in largest
        ],
        "parts_mb": {
            "geometry": round(geometry),
            "textures": round(textures),
            "volumes": round(volumes),
            "buffers": round(buffers),
        },
        "needed_mb": round(needed),
        "process_mb": None if baseline_mb is None else round(baseline_mb),
        "predicted_peak_mb": round(needed + (baseline_mb or 0)),
    }


# --- estimate: end

# --- memory: begin


def process_memory() -> dict:
    """Resident and peak memory of this process in MB. Linux and Windows report both; elsewhere only the peak."""
    rss = peak = None
    if sys.platform.startswith("linux"):
        with (
            contextlib.suppress(OSError, ValueError, IndexError),
            open("/proc/self/status", encoding="ascii") as handle,
        ):
            for line in handle:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) / 1024
                elif line.startswith("VmHWM:"):
                    peak = int(line.split()[1]) / 1024
    elif sys.platform == "win32":
        with contextlib.suppress(Exception):
            rss, peak = _windows_memory()
    if peak is None:
        with contextlib.suppress(Exception):
            import resource

            usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            peak = usage / MB if sys.platform == "darwin" else usage / 1024  # bytes on macOS, kilobytes elsewhere
    return {"rss_mb": None if rss is None else round(rss, 1), "peak_mb": None if peak is None else round(peak, 1)}


def _windows_memory() -> tuple[float, float]:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]  # only called on Windows
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(  # type: ignore[attr-defined]
        kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    )
    if not ok:
        raise OSError("GetProcessMemoryInfo failed")
    return counters.WorkingSetSize / MB, counters.PeakWorkingSetSize / MB


# --- memory: end

FORMATS = {"PNG": "png", "JPEG": "jpg", "OPEN_EXR": "exr"}
MAX_FRAMES = 2500  # the cap the add-on puts on one render request
MAX_SAMPLES = 65536
ENGINE_IDS = {
    "CYCLES": ("CYCLES",),
    "EEVEE": ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"),
    "WORKBENCH": ("BLENDER_WORKBENCH",),
}


def whole(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"'{name}' must be a whole number from {low} to {high}")
    return value


def engine_name(requested, scene):
    """The engine identifier to render with, from CYCLES, EEVEE or WORKBENCH, or the scene's own."""
    if requested is None:
        return scene.render.engine
    wanted = str(requested).strip().upper()
    if wanted not in ENGINE_IDS:
        raise ValueError("'engine' must be CYCLES, EEVEE or WORKBENCH")
    current = scene.render.engine
    try:
        for identifier in ENGINE_IDS[wanted]:
            try:
                scene.render.engine = identifier  # the list of engines is dynamic: the only test is to set one
            except TypeError:
                continue
            return identifier
    finally:
        scene.render.engine = current
    raise ValueError(f"This Blender has no {wanted} engine")


def read_arguments(scene, args):
    unknown = sorted(set(args) - set(SCHEMA))
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    start = whole(args.get("frame_start", scene.frame_start), "frame_start", -1048574, 1048574)
    end = whole(args.get("frame_end", scene.frame_end), "frame_end", -1048574, 1048574)
    step = whole(args.get("frame_step", 1), "frame_step", 1, 1000)
    if end < start:
        raise ValueError("'frame_end' must not be before 'frame_start'")
    frames = list(range(start, end + 1, step))
    if len(frames) > MAX_FRAMES:
        raise ValueError(f"{len(frames)} frames is over the limit of {MAX_FRAMES}; render the range in parts")
    output_dir = args.get("output_dir")
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise ValueError("'output_dir' is required: a folder for the frames")
    prefix = args.get("prefix", "frame_")
    if not isinstance(prefix, str) or not prefix or len(prefix) > 63 or any(c in prefix for c in '/\\:*?"<>|'):
        raise ValueError("'prefix' must be 1 to 63 characters and no path separators")
    file_format = str(args.get("file_format", "PNG")).strip().upper()
    if file_format not in FORMATS:
        raise ValueError("'file_format' must be PNG, JPEG or OPEN_EXR")
    resolution = args.get("resolution")
    if resolution is not None:
        if not isinstance(resolution, list) or len(resolution) != 2:
            raise ValueError("'resolution' must be [width, height]")
        resolution = [whole(item, "resolution", 1, 16384) for item in resolution]
    samples = args.get("samples")
    if samples is not None:
        samples = whole(samples, "samples", 1, MAX_SAMPLES)
    for name in ("skip_existing", "persistent_data", "motion_blur"):
        if args.get(name) is not None and not isinstance(args[name], bool):
            raise ValueError(f"'{name}' must be true or false")
    for name in ("memory_budget_mb", "stop_above_mb"):
        if args.get(name) is not None:
            whole(args[name], name, 64, 4194304)
    return {
        "frames": frames,
        "output_dir": os.path.abspath(os.path.expanduser(output_dir)),
        "prefix": prefix,
        "file_format": file_format,
        "resolution": resolution,
        "samples": samples,
    }


SCHEMA = {
    "output_dir",
    "prefix",
    "frame_start",
    "frame_end",
    "frame_step",
    "file_format",
    "skip_existing",
    "engine",
    "samples",
    "resolution",
    "motion_blur",
    "persistent_data",
    "memory_budget_mb",
    "stop_above_mb",
    "_progress_file",
    "_cancel_file",
}


def apply_settings(scene, wanted, args, engine):
    """Set what the run asked for; return what to put back and what was set."""
    render = scene.render
    saved = {
        "engine": render.engine,
        "resolution": (render.resolution_x, render.resolution_y, render.resolution_percentage),
        "file_format": render.image_settings.file_format,
        "frame": scene.frame_current,
    }
    changed = {}
    if engine != render.engine:
        render.engine = engine
        changed["engine"] = engine
    if wanted["resolution"]:
        render.resolution_x, render.resolution_y = wanted["resolution"]
        render.resolution_percentage = 100
        changed["resolution"] = wanted["resolution"]
    if render.image_settings.file_format != wanted["file_format"]:
        render.image_settings.file_format = wanted["file_format"]
        changed["file_format"] = wanted["file_format"]
    if wanted["samples"] is not None:
        if engine == "CYCLES":
            saved["cycles_samples"] = scene.cycles.samples
            scene.cycles.samples = wanted["samples"]
            changed["samples"] = wanted["samples"]
        elif "EEVEE" in engine:
            saved["eevee_samples"] = scene.eevee.taa_render_samples
            scene.eevee.taa_render_samples = wanted["samples"]
            changed["samples"] = wanted["samples"]
    if args.get("motion_blur") is not None:
        holder = scene.eevee if "EEVEE" in engine and not hasattr(render, "use_motion_blur") else render
        if hasattr(holder, "use_motion_blur"):
            saved["motion_blur"] = (holder, holder.use_motion_blur)
            holder.use_motion_blur = args["motion_blur"]
            changed["motion_blur"] = args["motion_blur"]
    if engine == "CYCLES" and hasattr(render, "use_persistent_data"):
        saved["persistent_data"] = render.use_persistent_data
        if render.use_persistent_data != bool(args.get("persistent_data", False)):
            render.use_persistent_data = bool(args.get("persistent_data", False))
            changed["persistent_data"] = render.use_persistent_data
    return saved, changed


def restore_settings(scene, saved):
    render = scene.render
    render.engine = saved["engine"]
    render.resolution_x, render.resolution_y, render.resolution_percentage = saved["resolution"]
    render.image_settings.file_format = saved["file_format"]
    if "cycles_samples" in saved:
        scene.cycles.samples = saved["cycles_samples"]
    if "eevee_samples" in saved:
        scene.eevee.taa_render_samples = saved["eevee_samples"]
    if "motion_blur" in saved:
        holder, value = saved["motion_blur"]
        holder.use_motion_blur = value
    if "persistent_data" in saved:
        render.use_persistent_data = saved["persistent_data"]
    scene.frame_set(saved["frame"])


def note(path, record):
    """Append one line to the progress file; progress is a courtesy and never stops a render."""
    if path:
        with contextlib.suppress(OSError), open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")


def render_frames(args):
    scene = bpy.context.scene
    wanted = read_arguments(scene, args)
    engine = engine_name(args.get("engine"), scene)
    progress, cancel = args.get("_progress_file"), args.get("_cancel_file")
    skip_existing = args.get("skip_existing", True)
    extension = FORMATS[wanted["file_format"]]
    if wanted["resolution"]:
        width, height = wanted["resolution"]
    else:
        scale = scene.render.resolution_percentage / 100
        width, height = round(scene.render.resolution_x * scale), round(scene.render.resolution_y * scale)

    before = process_memory()
    estimate = estimate_render(scene, bpy.context.evaluated_depsgraph_get(), width, height, engine, before["rss_mb"])
    budget = args.get("memory_budget_mb")
    if budget is not None and estimate["predicted_peak_mb"] > budget:
        parts = estimate["parts_mb"]
        raise MemoryError(
            f"This render would need about {estimate['needed_mb']} MB more (geometry {parts['geometry']}, textures "
            f"{parts['textures']}, volumes {parts['volumes']}, buffers {parts['buffers']}) on top of "
            f"{estimate['process_mb']} MB already held, which is {estimate['predicted_peak_mb']} MB against a "
            f"limit of {budget} MB. Lower the subdivision render levels or the resolution, or raise memory_budget_mb.",
            estimate,
        )

    folder = wanted["output_dir"]
    os.makedirs(folder, exist_ok=True)
    for leftover in os.listdir(folder):  # a frame that was being written when an earlier run stopped
        if leftover.startswith(wanted["prefix"]) and leftover.endswith(".part"):
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder, leftover))

    saved, changed = apply_settings(scene, wanted, args, engine)
    rendered, skipped, seconds = [], [], []
    stopped, error, peak = None, None, before["peak_mb"]
    limit = args.get("stop_above_mb")
    begun = time.monotonic()
    try:
        for frame in wanted["frames"]:
            target = os.path.join(folder, f"{wanted['prefix']}{frame:04d}.{extension}")
            if cancel and os.path.exists(cancel):
                stopped = "cancelled"
                break
            if skip_existing and os.path.isfile(target) and os.path.getsize(target) > 0:
                skipped.append(frame)
                note(progress, {"frame": frame, "skipped": True})
                continue
            started = time.monotonic()
            try:
                scene.frame_set(frame)
                bpy.ops.render.render(write_still=False)
                part = target + ".part"
                bpy.data.images["Render Result"].save_render(part, scene=scene)
                os.replace(part, target)
            except Exception as exc:
                error = f"Frame {frame}: {str(exc)[:300]}"
                stopped = "error"
                with contextlib.suppress(OSError):
                    os.remove(target + ".part")
                break
            took = time.monotonic() - started
            used = process_memory()
            peak = used["peak_mb"] if used["peak_mb"] is not None else peak
            rendered.append(frame)
            seconds.append(took)
            note(
                progress,
                {"frame": frame, "seconds": round(took, 2), "rss_mb": used["rss_mb"], "peak_mb": used["peak_mb"]},
            )
            if limit is not None and used["rss_mb"] is not None and used["rss_mb"] > limit:
                stopped = "memory"
                break
    finally:
        restore_settings(scene, saved)
    done = set(rendered) | set(skipped)
    after = process_memory()
    pending = [frame for frame in wanted["frames"] if frame not in done]
    return {
        "output_dir": folder,
        "frames": {
            "start": wanted["frames"][0],
            "end": wanted["frames"][-1],
            "step": args.get("frame_step", 1),
            "total": len(wanted["frames"]),
        },
        "rendered": rendered,
        "skipped": skipped,
        "stopped": stopped,
        "next_frame": pending[0] if pending else None,
        "error": error,
        "seconds": {
            "total": round(time.monotonic() - begun, 2),
            "min": round(min(seconds), 2) if seconds else None,
            "mean": round(sum(seconds) / len(seconds), 2) if seconds else None,
            "max": round(max(seconds), 2) if seconds else None,
        },
        "memory_mb": {"start": before["rss_mb"], "end": after["rss_mb"], "peak": peak},
        "estimate": {
            "predicted_peak_mb": estimate["predicted_peak_mb"],
            "needed_mb": estimate["needed_mb"],
            "triangles": estimate["triangles"],
        },
        "settings": changed,
    }


try:
    __result__ = render_frames(globals().get("args", {}))
except MemoryError as error:
    __result__ = {"recipe_error": str(error.args[0]), "resource_limit": error.args[1]}
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
