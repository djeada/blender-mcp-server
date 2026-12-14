"""Light linking: which objects a light shines on, and which objects block its light.

Blender (4.0 and later) gives each light one receiver collection and one blocker collection. A light with no receiver
collection lights everything; with one, only what is inside it. With a blocker collection, only what is inside it casts
shadows from that light. This module takes plain lists of objects and collections, keeps them in a collection of its
own that it marks, and replaces that collection when asked again. A collection somebody else made is never changed or
deleted: it is refused unless replace is set, and then only unlinked.
"""

from __future__ import annotations

import bpy

from .paging import paginate
from .protocol import MissingResourceError, UnsupportedError

OWNER = "light-link"
SIDES = {"receivers": "receiver_collection", "blockers": "blocker_collection"}
LISTED = 50  # names listed per side


def _lights(name: str | None) -> list:
    if name is not None:
        light = bpy.data.objects.get(name)
        if light is None or light.type != "LIGHT":
            raise MissingResourceError(f"No light named '{name}'")
        return [light]
    return sorted((obj for obj in bpy.data.objects if obj.type == "LIGHT"), key=lambda obj: obj.name)


def _linking(light):
    linking = getattr(light, "light_linking", None)
    if linking is None:
        raise UnsupportedError(f"Light linking needs Blender 4.0 or later; this is {bpy.app.version_string}")
    return linking


def _ours(collection) -> bool:
    return collection is not None and collection.get("mcp_recipe") == OWNER


def _side(linking, side: str) -> dict | None:
    collection = getattr(linking, SIDES[side])
    if collection is None:
        return None
    names = sorted(obj.name for obj in collection.all_objects)
    return {
        "collection": collection.name,
        "made_by_recipe": _ours(collection),
        "count": len(names),
        "objects": names[:LISTED],
    }


def _state(light) -> dict:
    linking = _linking(light)
    return {"light": light.name, "receivers": _side(linking, "receivers"), "blockers": _side(linking, "blockers")}


def get(params: dict) -> dict:
    lights = _lights(params.get("light"))
    _linking(lights[0]) if lights else None
    page, metadata = paginate(lights, params)
    return {
        "lights": [_state(light) for light in page],
        "engine": bpy.context.scene.render.engine,
        "note": "No receivers means the light reaches everything; no blockers means everything casts its shadows.",
        **metadata,
    }


def _resolve(names) -> tuple[list, list]:
    objects, collections, missing = [], [], []
    for name in names:
        if not isinstance(name, str):
            raise ValueError("Receivers and blockers are lists of object or collection names")
        if name in bpy.data.objects:
            objects.append(bpy.data.objects[name])
        elif name in bpy.data.collections:
            collections.append(bpy.data.collections[name])
        else:
            missing.append(name)
    if missing:
        raise MissingResourceError(f"Not an object or collection: {', '.join(missing[:5])}")
    return objects, collections


def _fill(light, side: str, names: list):
    """Point one side of the light at a collection of its own holding the named objects and collections."""
    linking = _linking(light)
    current = getattr(linking, SIDES[side])
    objects, collections = _resolve(names)
    if _ours(current):
        for member in list(current.objects):
            current.objects.unlink(member)
        for child in list(current.children):
            current.children.unlink(child)
        helper = current
    else:
        helper = bpy.data.collections.new(f"LL_{light.name}_{side}")
        helper["mcp_recipe"] = OWNER
    for obj in objects:
        helper.objects.link(obj)
    for collection in collections:
        if collection is helper:
            continue
        helper.children.link(collection)
    setattr(linking, SIDES[side], helper)


def _unlink(light, side: str) -> bool:
    linking = _linking(light)
    current = getattr(linking, SIDES[side])
    if current is None:
        return False
    setattr(linking, SIDES[side], None)
    if _ours(current):
        bpy.data.collections.remove(current)
    return True


def update(params: dict) -> dict:
    operation = params["operation"]
    light = _lights(params["light"])[0]
    _linking(light)
    if operation == "clear":
        cleared = [side for side in SIDES if _unlink(light, side)]
        return {**_state(light), "cleared": cleared}
    if operation != "set":
        raise ValueError("'operation' must be set or clear")
    lists = {side: params.get(side) for side in SIDES}
    if all(value is None for value in lists.values()):
        raise ValueError("Give receivers, blockers or both (an empty list removes that side)")
    for side, names in lists.items():
        if names is not None and not isinstance(names, list):
            raise ValueError(f"'{side}' must be a list of object or collection names")
    for side, names in lists.items():  # find every problem before changing anything
        if names:
            _resolve(names)
            current = getattr(_linking(light), SIDES[side])
            if current is not None and not _ours(current) and not params.get("replace"):
                raise ValueError(
                    f"{light.name} already has a {side[:-1]} collection '{current.name}' that this tool did not "
                    "make; pass replace to unlink it (the collection itself is kept)"
                )
    for side, names in lists.items():
        if names is None:
            continue
        if names:
            _fill(light, side, names)
        else:
            _unlink(light, side)
    return _state(light)
