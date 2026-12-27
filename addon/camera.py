"""Blender camera commands and their local helpers."""

import bpy

from .objects import get_object_of_type
from .placement import apply_placement


def create(params: dict) -> dict:
    name = params.get("name") or "Camera"
    cam_data = bpy.data.cameras.new(name)
    obj = bpy.data.objects.new(name, cam_data)
    bpy.context.scene.collection.objects.link(obj)
    try:
        apply_camera_settings(cam_data, obj, params)
    except Exception:
        bpy.data.objects.remove(obj)
        bpy.data.cameras.remove(cam_data)
        raise
    return _camera_result(cam_data, obj)


def update(params: dict) -> dict:
    obj = get_object_of_type(params["name"], "CAMERA")
    cam_data = obj.data
    if cam_data is None:
        raise ValueError(f"Object '{params['name']}' has no camera data")
    apply_camera_settings(cam_data, obj, params)
    return _camera_result(cam_data, obj)


def apply_camera_settings(cam_data, obj, params: dict) -> None:
    clip_start = params.get("clip_start")
    clip_end = params.get("clip_end")
    if clip_start is not None or clip_end is not None:
        start = cam_data.clip_start if clip_start is None else clip_start
        end = cam_data.clip_end if clip_end is None else clip_end
        if start >= end:
            raise ValueError("'clip_start' must be smaller than 'clip_end'")

    projection = params.get("projection")
    if projection is not None:
        proj = projection.strip().upper()
        if proj not in {"PERSP", "ORTHO"}:
            raise ValueError(f"Unsupported camera projection '{projection}': use 'PERSP' or 'ORTHO'")
        cam_data.type = proj
    lens = params.get("lens")
    if lens is not None:
        if cam_data.type != "PERSP":
            raise ValueError("'lens' applies to PERSP cameras; use 'ortho_scale' for ORTHO")
        cam_data.lens = lens
    ortho_scale = params.get("ortho_scale")
    if ortho_scale is not None:
        if cam_data.type != "ORTHO":
            raise ValueError("'ortho_scale' applies to ORTHO cameras; use 'lens' for PERSP")
        cam_data.ortho_scale = ortho_scale
    if clip_start is not None:
        cam_data.clip_start = clip_start
    if clip_end is not None:
        cam_data.clip_end = clip_end
    apply_depth_of_field(cam_data, obj, params)
    apply_placement(obj, params)
    if params.get("set_active"):
        bpy.context.scene.camera = obj


def apply_depth_of_field(cam_data, obj, params: dict) -> None:
    """Any focus or aperture setting turns depth of field on, unless depth_of_field=false."""
    enabled = params.get("depth_of_field")
    given = [key for key in ("f_stop", "focus_distance", "focus_object") if params.get(key) is not None]
    if enabled is False and given:
        raise ValueError(f"{', '.join(given)} needs depth of field; remove depth_of_field=false")
    if enabled is None and not given:
        return
    if params.get("focus_distance") is not None and params.get("focus_object") is not None:
        raise ValueError("Provide 'focus_distance' or 'focus_object', not both")
    dof = cam_data.dof
    if params.get("focus_object") is not None:
        target = bpy.data.objects.get(params["focus_object"])
        if target is None or target is obj:
            raise ValueError("'focus_object' must name another existing object")
        dof.focus_object = target
    elif params.get("focus_distance") is not None:
        dof.focus_object = None  # a focus object overrides the distance
        dof.focus_distance = params["focus_distance"]
    if params.get("f_stop") is not None:
        dof.aperture_fstop = params["f_stop"]
    dof.use_dof = enabled is not False


def _depth_of_field(cam_data) -> dict | None:
    dof = cam_data.dof
    if not dof.use_dof:
        return None
    info: dict = {"f_stop": round(dof.aperture_fstop, 4)}
    if dof.focus_object is not None:
        info["focus_object"] = dof.focus_object.name
    else:
        info["focus_distance"] = round(dof.focus_distance, 4)
    return info


def _camera_result(cam_data, obj) -> dict:
    return {
        "name": obj.name,
        "type": obj.type,
        "location": list(obj.location),
        "projection": cam_data.type,
        "lens": cam_data.lens,
        "ortho_scale": cam_data.ortho_scale,
        "clip_start": cam_data.clip_start,
        "clip_end": cam_data.clip_end,
        "depth_of_field": _depth_of_field(cam_data),
        "active": bpy.context.scene.camera is obj,
    }
