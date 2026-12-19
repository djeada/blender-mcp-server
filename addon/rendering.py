"""Blender rendering and export commands shared by both transports."""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import bpy

from .protocol import BridgeError, UnsupportedError
from .render_estimate import estimate_render, pixel_count
from .resources import WATCH

if TYPE_CHECKING:
    from .paths import PathPolicy

RENDER_ENGINE_ALIASES: dict[str, tuple[str, ...]] = {
    "EEVEE": ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"),
    "EEVEE_NEXT": ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"),
    "BLENDER_EEVEE": ("BLENDER_EEVEE_NEXT",),
    "BLENDER_EEVEE_NEXT": ("BLENDER_EEVEE",),
    "WORKBENCH": ("BLENDER_WORKBENCH",),
}


def _set_render_engine(scene, engine: str) -> None:
    requested = engine.strip().upper().replace(" ", "_")
    for candidate in (requested, *RENDER_ENGINE_ALIASES.get(requested, ())):
        try:
            scene.render.engine = candidate
            return
        except TypeError:
            continue
    raise UnsupportedError("Unknown render engine on this Blender version")


@contextmanager
def _checked_outputs(filepath: str, policy: PathPolicy):
    """Stage generated files so companion files and frame suffixes get checked too."""
    if not policy.restricts_outputs:
        yield filepath
        return
    folder = Path(os.path.dirname(filepath))
    with tempfile.TemporaryDirectory(prefix=".mcp-output-", dir=folder) as directory:
        staging = Path(directory)
        path = str(staging / os.path.basename(filepath))
        yield path + os.sep if filepath.endswith(os.sep) else path
        outputs = []
        for source in staging.rglob("*"):
            if source.is_symlink():
                raise PermissionError("Blender produced an unexpected symlink")
            if source.is_file():
                target = folder / source.relative_to(staging)
                policy.validate_filepath(str(target))
                outputs.append((source, target))
        for source, target in outputs:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)


MAX_SAMPLES = 100_000
# Fastest first; a backend this build or machine lacks is skipped.
GPU_BACKENDS = ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI")


def _apply_quality(scene, params: dict) -> None:
    """Persist the requested samples and denoising on the scene, for its current engine."""
    samples, denoise = params.get("samples"), params.get("denoise")
    cycles = scene.render.engine == "CYCLES"
    if samples is not None:
        if cycles:
            scene.cycles.samples = samples
        else:
            scene.eevee.taa_render_samples = samples
    if denoise is not None:
        scene.cycles.use_denoising = denoise


def _check_quality(scene, params: dict) -> None:
    """Reject what the engine cannot do before anything changes."""
    engine = params.get("engine")
    name = (engine or scene.render.engine).strip().upper()
    device = params.get("device")
    if device is not None and device.lower() not in {"cpu", "gpu"}:
        raise ValueError("'device' must be 'cpu' or 'gpu'")
    if name != "CYCLES" and (params.get("denoise") is not None or device is not None):
        raise ValueError("'denoise' and 'device' apply to Cycles; pass engine='CYCLES'")
    samples = params.get("samples")
    if samples is not None and "WORKBENCH" in name:
        raise ValueError("'samples' applies to Cycles and EEVEE")
    if samples is not None and not 1 <= samples <= MAX_SAMPLES:
        raise ValueError(f"'samples' must be from 1 to {MAX_SAMPLES}")


@contextmanager
def _compute_device(scene, device: str | None):
    """Render this once on the CPU or GPU; the scene and Blender's preferences are restored afterwards."""
    if device is None:
        yield None
        return
    previous_device = scene.cycles.device
    if device.lower() == "cpu":
        scene.cycles.device = "CPU"
        try:
            yield {"device": "CPU"}
        finally:
            scene.cycles.device = previous_device
        return
    addon = bpy.context.preferences.addons.get("cycles")
    if addon is None:
        raise UnsupportedError("Cycles preferences are unavailable, so no GPU can be selected")
    preferences = addon.preferences
    was_dirty = bpy.context.preferences.is_dirty
    previous_type = preferences.compute_device_type
    previous_use = {item.id: item.use for item in preferences.devices}
    try:
        chosen: list = []
        backends = (previous_type,) if previous_type != "NONE" else GPU_BACKENDS
        for backend in (*backends, *GPU_BACKENDS):
            try:
                preferences.compute_device_type = backend
            except TypeError:
                continue
            preferences.get_devices()
            chosen = [item for item in preferences.devices if item.type == backend]
            if chosen:
                break
        if not chosen:
            raise UnsupportedError("No GPU that Cycles can use was found; use device='cpu'")
        for item in preferences.devices:
            item.use = item in chosen
        scene.cycles.device = "GPU"
        yield {"device": "GPU", "backend": preferences.compute_device_type, "gpus": [item.name for item in chosen][:4]}
    finally:
        scene.cycles.device = previous_device
        preferences.compute_device_type = previous_type
        for item in preferences.devices:
            if item.id in previous_use:
                item.use = previous_use[item.id]
        bpy.context.preferences.is_dirty = was_dirty


def _quality_result(scene) -> dict:
    if scene.render.engine == "CYCLES":
        return {"samples": scene.cycles.samples, "denoise": bool(scene.cycles.use_denoising)}
    if "EEVEE" in scene.render.engine:
        return {"samples": getattr(scene.eevee, "taa_render_samples", None)}
    return {}


def check_render_budget(width: int, height: int, percentage: int, policy: PathPolicy, frames: int = 1) -> None:
    if frames < 1 or frames > policy.settings.policy.max_render_frames:
        raise ValueError("Animation frame range is invalid or exceeds the configured frame limit")
    if pixel_count(width, height, percentage) > policy.settings.policy.max_render_pixels:
        raise ValueError("Render exceeds the configured pixel limit")


def render_preflight(width, height, percentage, engine, frames, baseline_mb, *, policy: PathPolicy) -> dict:
    """Check the render limits and estimate the memory needed for the given settings."""
    check_render_budget(width, height, percentage, policy, frames)
    return estimate_render(
        bpy.context.scene,
        bpy.context.evaluated_depsgraph_get(),
        width,
        height,
        engine,
        baseline_mb,
        percentage=percentage,
    )


def render_image(*, policy: PathPolicy, animation: bool = False, write_still: bool = False) -> None:
    """Render the current scene, including the render counter and the managed File Output guard."""
    render = bpy.context.scene.render
    use_compositing = render.use_compositing
    WATCH.note_render()
    try:
        if policy.restricts_outputs:
            # File Output nodes can write outside the requested directory.
            render.use_compositing = False
        result = bpy.ops.render.render(animation=True) if animation else bpy.ops.render.render(write_still=write_still)
        if "CANCELLED" in result:
            raise BridgeError("command_failed", "Blender cancelled the render")
    finally:
        if policy.restricts_outputs:
            render.use_compositing = use_compositing


def _render(scene, filepath: str, policy: PathPolicy, *, animation=False) -> str:
    with _checked_outputs(filepath, policy) as destination:
        scene.render.filepath = destination
        try:
            render_image(policy=policy, animation=animation, write_still=not animation)
            actual = scene.render.frame_path() if scene.render.use_file_extension and not animation else destination
        finally:
            scene.render.filepath = filepath
    if isinstance(actual, str) and actual != destination and os.path.isfile(actual):
        return actual
    if policy.restricts_outputs and isinstance(actual, str) and actual != destination:
        candidate = os.path.join(os.path.dirname(filepath), os.path.basename(actual))
        if os.path.isfile(candidate):
            return candidate
    if not animation and not os.path.isfile(filepath):
        candidate = filepath + str(scene.render.file_extension)
        if os.path.isfile(candidate):
            return candidate
    return filepath


def render_still(params: dict, *, policy: PathPolicy) -> dict:
    scene = bpy.context.scene
    width = params.get("resolution_x", scene.render.resolution_x)
    height = params.get("resolution_y", scene.render.resolution_y)
    check_render_budget(width, height, scene.render.resolution_percentage, policy)
    _check_quality(scene, params)
    filepath = policy.prepare_output_path(params.get("output_path", "//render.png"))
    if params.get("engine"):
        _set_render_engine(scene, params["engine"])
    _apply_quality(scene, params)
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    with _compute_device(scene, params.get("device")) as device:
        output = _render(scene, filepath, policy)
    return {
        "output_path": output,
        "engine": scene.render.engine,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        **_quality_result(scene),
        **(device or {}),
    }


def render_animation(params: dict, *, policy: PathPolicy) -> dict:
    scene = bpy.context.scene
    start = params.get("frame_start", scene.frame_start)
    end = params.get("frame_end", scene.frame_end)
    render = scene.render
    check_render_budget(render.resolution_x, render.resolution_y, render.resolution_percentage, policy, end - start + 1)
    _check_quality(scene, params)
    filepath = policy.prepare_output_path(params.get("output_path", "//render_"))
    if params.get("engine"):
        _set_render_engine(scene, params["engine"])
    _apply_quality(scene, params)
    scene.frame_start = start
    scene.frame_end = end
    with _compute_device(scene, params.get("device")) as device:
        output = _render(scene, filepath, policy, animation=True)
    return {
        "output_path": output,
        "frame_range": [scene.frame_start, scene.frame_end],
        "engine": scene.render.engine,
        **_quality_result(scene),
        **(device or {}),
    }


def _export(params: dict, policy: PathPolicy, extensions: tuple[str, ...], operator, name: str, **options) -> dict:
    filepath = policy.prepare_output_path(params["filepath"], extensions)
    # Blender can expose an operator proxy even when the exporter is unavailable.
    try:
        operator.get_rna_type()
    except (AttributeError, KeyError) as exc:
        raise UnsupportedError(f"{name} exporter is unavailable in this Blender installation") from exc
    with _checked_outputs(filepath, policy) as destination:
        if "CANCELLED" in operator(filepath=destination, **options):
            raise BridgeError("command_failed", f"Blender cancelled the {name} export")
    return {"filepath": filepath, "format": name}


def export_gltf(params: dict, *, policy: PathPolicy) -> dict:
    operator = bpy.ops.export_scene.gltf
    separate = params["filepath"].lower().endswith(".gltf")
    return _export(
        params, policy, (".glb", ".gltf"), operator, "glTF", export_format="GLTF_SEPARATE" if separate else "GLB"
    )


def export_obj(params: dict, *, policy: PathPolicy) -> dict:
    return _export(params, policy, (".obj",), bpy.ops.wm.obj_export, "OBJ")


def export_fbx(params: dict, *, policy: PathPolicy) -> dict:
    return _export(params, policy, (".fbx",), bpy.ops.export_scene.fbx, "FBX")
