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
import time

import bpy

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
    frames = range(start, end + 1, step)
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
        "output_dir": os.path.expanduser(output_dir),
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


@contextlib.contextmanager
def temporary_settings(scene, wanted, args, engine):
    """Register each restore before making the change, including changes made implicitly by a file format."""
    render = scene.render
    changed = {}
    with contextlib.ExitStack() as restore:
        restore.callback(scene.frame_set, scene.frame_current, subframe=scene.frame_subframe)

        def set_value(owner, key, value):
            restore.callback(setattr, owner, key, getattr(owner, key))
            setattr(owner, key, value)

        if engine != render.engine:
            set_value(render, "engine", engine)
            changed["engine"] = engine
        if wanted["resolution"]:
            width, height = wanted["resolution"]
            set_value(render, "resolution_x", width)
            set_value(render, "resolution_y", height)
            set_value(render, "resolution_percentage", 100)
            changed["resolution"] = wanted["resolution"]
        image = render.image_settings
        if image.file_format != wanted["file_format"]:
            # Switching to JPEG, for example, forces RGB and 8 bits. Restore the format before these two.
            restore.callback(setattr, image, "color_mode", image.color_mode)
            restore.callback(setattr, image, "color_depth", image.color_depth)
            set_value(image, "file_format", wanted["file_format"])
            changed["file_format"] = wanted["file_format"]
        if wanted["samples"] is not None:
            if engine == "CYCLES":
                set_value(scene.cycles, "samples", wanted["samples"])
            elif "EEVEE" in engine:
                set_value(scene.eevee, "taa_render_samples", wanted["samples"])
            else:
                raise ValueError("'samples' applies to Cycles and EEVEE")
            changed["samples"] = wanted["samples"]
        if args.get("motion_blur") is not None:
            holder = scene.eevee if "EEVEE" in engine and not hasattr(render, "use_motion_blur") else render
            if hasattr(holder, "use_motion_blur"):
                set_value(holder, "use_motion_blur", args["motion_blur"])
                changed["motion_blur"] = args["motion_blur"]
        if engine == "CYCLES" and hasattr(render, "use_persistent_data"):
            persistent = args.get("persistent_data", False)
            if render.use_persistent_data != persistent:
                set_value(render, "use_persistent_data", persistent)
                changed["persistent_data"] = persistent
        yield changed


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
    before = mcp_process_memory()
    frames = wanted["frames"]
    width, height = wanted["resolution"] or (scene.render.resolution_x, scene.render.resolution_y)
    percentage = 100 if wanted["resolution"] else scene.render.resolution_percentage
    estimate = mcp_render_preflight(width, height, percentage, engine, len(frames), before["rss_mb"])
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

    try:
        folder = os.path.normpath(mcp_output_path(os.path.join(wanted["output_dir"], "")))
    except (PermissionError, OSError) as exc:
        raise ValueError(f"output_dir is not allowed: {exc}") from None

    rendered, skipped, seconds = [], [], []
    stopped, error, peak = None, None, before["peak_mb"]
    limit = args.get("stop_above_mb")
    begun = time.monotonic()
    with temporary_settings(scene, wanted, args, engine) as changed:
        for frame in frames:
            target = os.path.join(folder, f"{wanted['prefix']}{frame:04d}.{extension}")
            if cancel and os.path.exists(cancel):
                stopped = "cancelled"
                break
            # A previous interrupted run can only have left this exact frame's staging file.
            part = target + ".part"
            with contextlib.suppress(FileNotFoundError):
                os.unlink(part)
            if not os.path.islink(target) and skip_existing and os.path.isfile(target) and os.path.getsize(target) > 0:
                skipped.append(frame)
                note(progress, {"frame": frame, "skipped": True})
                continue
            started = time.monotonic()
            try:
                scene.frame_set(frame)
                mcp_render_image()
                bpy.data.images["Render Result"].save_render(part, scene=scene)
                os.replace(part, target)
            except Exception as exc:
                error = f"Frame {frame}: {str(exc)[:300]}"
                stopped = "error"
                break
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(part)
            took = time.monotonic() - started
            used = mcp_process_memory()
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
    done = len(rendered) + len(skipped)
    after = mcp_process_memory()
    return {
        "output_dir": folder,
        "frames": {
            "start": frames[0],
            "end": frames[-1],
            "step": args.get("frame_step", 1),
            "total": len(frames),
        },
        "rendered": rendered,
        "skipped": skipped,
        "stopped": stopped,
        "next_frame": frames[done] if done < len(frames) else None,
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
