"""Read and set the render and light-path settings that decide a render's look and cost, and the Cycles compute device.

Each setting has a short name, a group, and the Blender property behind it. Where a property moved between releases
the table lists the places to look in order, so one name works from 3.6 to 5.x; a setting this Blender does not have is
reported as unavailable rather than guessed. Values are checked against Blender's own range for the property before
anything is changed, and a bad value is rejected with the range that is valid.
"""

from __future__ import annotations

import re
from typing import Any

import bpy

from .protocol import InvalidArgumentsError, UnsupportedError

GROUPS = ("sampling", "light_paths", "film", "motion_blur", "performance")
HUGE = 1e30  # a limit this large is no limit

# name: (group, ((owner, attribute), ...), what it is). The owner is scene.cycles, scene.render, scene.eevee or scene.
SETTINGS: dict[str, tuple[str, tuple[tuple[str, str], ...], str]] = {
    "samples": ("sampling", (), "Render samples per pixel (EEVEE's render samples while EEVEE is the engine)"),
    "adaptive_sampling": ("sampling", (("cycles", "use_adaptive_sampling"),), "Stop sampling pixels that are clean"),
    "adaptive_threshold": ("sampling", (("cycles", "adaptive_threshold"),), "Noise level at which a pixel is done"),
    "adaptive_min_samples": ("sampling", (("cycles", "adaptive_min_samples"),), "Fewest samples before it may stop"),
    "time_limit": ("sampling", (("cycles", "time_limit"),), "Seconds a render may take; 0 for no limit"),
    "denoise": ("sampling", (("cycles", "use_denoising"),), "Denoise the render"),
    "denoiser": ("sampling", (("cycles", "denoiser"),), "Denoiser to use"),
    "seed": ("sampling", (("cycles", "seed"),), "Noise pattern seed"),
    "light_tree": ("sampling", (("cycles", "use_light_tree"),), "Sample many lights efficiently"),
    "max_bounces": ("light_paths", (("cycles", "max_bounces"),), "Total bounces"),
    "diffuse_bounces": ("light_paths", (("cycles", "diffuse_bounces"),), "Diffuse bounces"),
    "glossy_bounces": ("light_paths", (("cycles", "glossy_bounces"),), "Glossy bounces"),
    "transmission_bounces": ("light_paths", (("cycles", "transmission_bounces"),), "Transmission bounces"),
    "volume_bounces": ("light_paths", (("cycles", "volume_bounces"),), "Volume bounces"),
    "transparent_bounces": ("light_paths", (("cycles", "transparent_max_bounces"),), "Transparency bounces"),
    "clamp_direct": ("light_paths", (("cycles", "sample_clamp_direct"),), "Clamp direct light; 0 for none"),
    "clamp_indirect": ("light_paths", (("cycles", "sample_clamp_indirect"),), "Clamp indirect light; 0 for none"),
    "caustics_reflective": ("light_paths", (("cycles", "caustics_reflective"),), "Caustics from reflection"),
    "caustics_refractive": ("light_paths", (("cycles", "caustics_refractive"),), "Caustics from refraction"),
    "filter_glossy": ("light_paths", (("cycles", "blur_glossy"),), "Blur glossy paths to reduce noise"),
    "film_transparent": ("film", (("render", "film_transparent"),), "Transparent background"),
    "exposure": ("film", (("cycles", "film_exposure"),), "Film exposure multiplier"),
    "filter_width": ("film", (("cycles", "filter_width"),), "Pixel filter width"),
    "pixel_filter": ("film", (("cycles", "pixel_filter_type"),), "Pixel filter"),
    "motion_blur": ("motion_blur", (("render", "use_motion_blur"),), "Motion blur on or off"),
    "shutter": ("motion_blur", (("render", "motion_blur_shutter"),), "Shutter time, in frames"),
    "motion_blur_position": (
        "motion_blur",
        (("render", "motion_blur_position"), ("cycles", "motion_blur_position")),
        "Where the shutter sits in the frame",
    ),
    "persistent_data": ("performance", (("render", "use_persistent_data"),), "Keep scene data between frames"),
    "threads": ("performance", (), "CPU threads; 0 for automatic (the -t option of Blender overrides it)"),
    "tile_size": ("performance", (("cycles", "tile_size"),), "Tile size in pixels"),
    "auto_tile": ("performance", (("cycles", "use_auto_tile"),), "Render in tiles"),
    "device": ("performance", (("cycles", "device"),), "CPU or GPU; GPU needs a compute device enabled"),
}


def _owner(scene, name: str):
    return scene if name == "scene" else getattr(scene, name, None)


def _locate(scene, key: str) -> tuple[Any, str] | None:
    """The (owner, attribute) behind a setting in this Blender, or None."""
    candidates: tuple[tuple[str, str], ...]
    if key == "samples":
        wanted = ("eevee", "taa_render_samples") if "EEVEE" in scene.render.engine else ("cycles", "samples")
        candidates = (wanted,)
    elif key == "threads":
        return scene.render, "threads"
    else:
        candidates = SETTINGS[key][1]
    for owner_name, attribute in candidates:
        owner = _owner(scene, owner_name)
        if owner is not None and hasattr(owner, attribute):
            return owner, attribute
    return None


def _enum_choices(owner, attribute: str) -> list[str]:
    prop = owner.bl_rna.properties[attribute]
    items = [item.identifier for item in prop.enum_items]
    if items:
        return items
    # A dynamic enum lists nothing without a context. Blender names the valid ones in the error it raises.
    saved = getattr(owner, attribute)
    try:
        setattr(owner, attribute, "\0")
    except TypeError as error:
        found = re.search(r"in \((.*)\)", str(error))
        if found:
            return re.findall(r"'([^']+)'", found.group(1))
    finally:
        setattr(owner, attribute, saved)
    return []


def _range(prop) -> str:
    low, high = prop.hard_min, prop.hard_max
    kind = "whole number" if prop.type == "INT" else "number"
    if high >= HUGE:
        return f"a {kind} of {low:g} or more"
    return f"a {kind} from {low:g} to {high:g}"


def _check(key: str, owner, attribute: str, value):
    """The value ready to assign, or a ValueError naming what is valid."""
    prop = owner.bl_rna.properties[attribute]
    if prop.type == "BOOLEAN":
        if not isinstance(value, bool):
            raise ValueError(f"'{key}' must be true or false")
        return value
    if prop.type in {"INT", "FLOAT"}:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or value != value
            or abs(value) == float("inf")
        ):
            raise ValueError(f"'{key}' must be {_range(prop)}")
        if prop.type == "INT" and float(value) != int(value):
            raise ValueError(f"'{key}' must be {_range(prop)}")
        if not prop.hard_min <= value <= prop.hard_max:
            raise ValueError(f"'{key}' must be {_range(prop)}")
        return int(value) if prop.type == "INT" else float(value)
    if prop.type == "ENUM":
        choices = _enum_choices(owner, attribute)
        text = str(value).strip().upper()
        if choices and text not in choices:
            raise ValueError(f"'{key}' must be one of {', '.join(choices)}")
        return text
    raise ValueError(f"'{key}' cannot be set")


def _read(scene, key: str):
    if key == "threads":
        return 0 if scene.render.threads_mode == "AUTO" else scene.render.threads
    place = _locate(scene, key)
    return None if place is None else getattr(*place)


def _write(scene, key: str, value) -> None:
    if key == "threads":
        scene.render.threads_mode = "AUTO" if value == 0 else "FIXED"
        if value:
            scene.render.threads = value
        return
    place = _locate(scene, key)
    if place is None:
        raise ValueError(f"'{key}' is not available in Blender {bpy.app.version_string}")
    setattr(place[0], place[1], value)


def _describe(scene, key: str) -> dict:
    """What a setting is: its type and what is valid."""
    group, _candidates, text = SETTINGS[key]
    if key == "threads":
        return {"group": group, "type": "int", "min": 0, "max": 1024, "description": text}
    place = _locate(scene, key)
    if place is None:
        return {"group": group, "available": False, "description": text}
    prop = place[0].bl_rna.properties[place[1]]
    info: dict = {"group": group, "type": prop.type.lower().replace("boolean", "bool"), "description": text}
    if prop.type in {"INT", "FLOAT"}:
        info["min"] = prop.hard_min
        if prop.hard_max < HUGE:
            info["max"] = prop.hard_max
    elif prop.type == "ENUM":
        info["values"] = _enum_choices(*place)
    return info


def get(params: dict) -> dict:
    scene = bpy.context.scene
    wanted = params.get("groups")
    if wanted is not None:
        unknown = [group for group in wanted if group not in GROUPS]
        if unknown:
            raise ValueError(f"Unknown group '{unknown[0]}'. Groups: {', '.join(GROUPS)}")
    result: dict = {"engine": scene.render.engine, "blender": bpy.app.version_string, "settings": {}}
    unavailable = []
    for key, (group, _candidates, _text) in SETTINGS.items():
        if wanted is not None and group not in wanted:
            continue
        value = _read(scene, key)
        if value is None:
            unavailable.append(key)
            continue
        entry = result["settings"].setdefault(group, {})
        entry[key] = _describe(scene, key) | {"value": value} if params.get("ranges") else value
    if unavailable:
        result["unavailable"] = unavailable
    if "CYCLES" not in scene.render.engine:
        result["note"] = "Light path, sampling and film settings of Cycles take effect when the engine is Cycles."
    return result


def update(params: dict) -> dict:
    scene = bpy.context.scene
    requested = params.get("settings")
    if not isinstance(requested, dict) or not requested:
        raise ValueError("'settings' must be an object of setting names and values")
    problems, prepared = [], {}
    uses_cycles = False
    for key, value in requested.items():
        if key not in SETTINGS:
            problems.append(f"Unknown setting '{key}'")
            continue
        if key == "threads":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 1024:
                problems.append("'threads' must be a whole number from 0 to 1024")
            else:
                prepared[key] = value
            continue
        place = _locate(scene, key)
        if place is None:
            problems.append(f"'{key}' is not available in Blender {bpy.app.version_string}")
            continue
        # Blender can return different Python wrappers for the same RNA data.
        if place[0] == _owner(scene, "cycles"):
            uses_cycles = True
        try:
            prepared[key] = _check(key, *place, value)
        except ValueError as error:
            problems.append(str(error))
    if problems:
        raise InvalidArgumentsError("; ".join(problems[:6]) + ". No setting was changed.")
    before = {key: _read(scene, key) for key in prepared}
    done: list[str] = []
    try:
        for key, value in prepared.items():
            _write(scene, key, value)
            done.append(key)
    except Exception:
        for key in done:  # put back what was changed before the failure
            _write(scene, key, before[key])
        raise
    now = {key: _read(scene, key) for key in prepared}
    result: dict = {
        "changed": {key: {"from": before[key], "to": now[key]} for key in prepared if before[key] != now[key]},
        "unchanged": [key for key in prepared if before[key] == now[key]],
        "now": now,
        "engine": scene.render.engine,
    }
    if uses_cycles and "CYCLES" not in scene.render.engine:
        result["note"] = "Some of these are Cycles settings and take effect when the engine is Cycles."
    return result


def devices(params: dict) -> dict:
    """List the Cycles compute devices and, if asked, choose which are used."""
    addon = bpy.context.preferences.addons.get("cycles")
    if addon is None:
        raise UnsupportedError("This Blender has no Cycles add-on, so there are no compute devices")
    prefs = addon.preferences
    for refresh in ("refresh_devices", "get_devices"):
        if hasattr(prefs, refresh):
            getattr(prefs, refresh)()
            break
    kinds = _enum_choices(prefs, "compute_device_type")
    wanted_type = params.get("device_type")
    if wanted_type is not None:
        wanted_type = str(wanted_type).strip().upper()
        if wanted_type not in kinds:
            raise ValueError(f"'device_type' must be one of {', '.join(kinds)}")
    chosen = params.get("enable")
    listing = list(prefs.devices)
    if wanted_type is not None or chosen is not None:
        if wanted_type is not None:
            prefs.compute_device_type = wanted_type
            for refresh in ("refresh_devices", "get_devices"):
                if hasattr(prefs, refresh):
                    getattr(prefs, refresh)()
                    break
            listing = list(prefs.devices)
        current = prefs.compute_device_type
        pool = [device for device in listing if device.type == current or current == "NONE"]
        if chosen is not None:
            names = [str(name) for name in chosen]
            missing = [name for name in names if name != "all" and not any(d.name == name for d in pool)]
            if missing:
                available = ", ".join(device.name for device in pool) or "none"
                raise ValueError(f"No {current} device named '{missing[0]}'. Devices: {available}")
            for device in pool:
                device.use = "all" in names or device.name in names
    active = prefs.compute_device_type
    saved = bool(bpy.context.preferences.use_preferences_save) and not bpy.app.background
    return {
        "compute_device_type": active,
        "available_types": kinds,
        "devices": [{"name": d.name, "type": d.type, "use": bool(d.use)} for d in prefs.devices],
        "scene_device": bpy.context.scene.cycles.device if hasattr(bpy.context.scene, "cycles") else None,
        "persists": saved,
        "note": (
            "The compute device is a Blender preference, not a scene setting. "
            + (
                "Preferences are saved when Blender quits, so this stays."
                if saved
                else "It is not saved: this Blender does not save preferences on exit, so it resets on restart. "
                "Set it again in each session, or save preferences from Blender."
            )
            + " The scene's 'device' setting must be GPU to use it."
        ),
    }
