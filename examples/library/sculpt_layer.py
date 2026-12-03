"""List, preview, combine, commit or discard sculpt layers, which are relative shape keys.

Args:
    object (str): Mesh object in Object Mode.
    action (str): list changes nothing. set changes value or mute, to preview a layer's effect.
        merge replaces the layers with one that gives the same shape. commit bakes them into the
        Basis and removes them. discard removes them without a trace. Default: list
    layers (list[str]): Layer names for set, merge, commit and discard.
    value (float): set: strength of the layers, 0 to 1.
    mute (bool): set: hide or show the layers.
    name (str): merge: name of the combined layer. Default: Merged

Result:
    name, action, layers (name, value, mute, affected, max_displacement for each remaining layer),
    changed (the names acted on) and shape_keys (how many keys remain, the Basis included).

commit keeps the visible shape and moves the other layers with the new Basis, so their effect is
unchanged. merge and commit refuse layers that are muted, at value 0, masked by a vertex group or
relative to another layer. When only the Basis is left it is removed too.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy

MAX_VERTICES = 500000


def editable_mesh(name):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{name}' is not a mesh object")
    if obj.mode != "OBJECT" or obj.data.is_editmode:
        raise ValueError(f"'{name}' must be in Object Mode")
    if obj.library or obj.data.library:
        raise ValueError(f"'{name}' is linked from another file")
    if obj.data.users - int(obj.data.use_fake_user) > 1:
        raise ValueError(f"'{name}' shares its mesh data with other objects; make it single-user first")
    if len(obj.data.vertices) > MAX_VERTICES:
        raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
    return obj


def describe(obj):
    keys = obj.data.shape_keys
    if keys is None:
        return []
    result = []
    for key in keys.key_blocks:
        if key == keys.reference_key:
            continue
        moves = [(a.co - b.co).length for a, b in zip(key.data, key.relative_key.data, strict=True)]
        result.append(
            {
                "name": key.name,
                "value": round(key.value, 5),
                "mute": key.mute,
                "affected": sum(1 for m in moves if m > 1e-9),
                "max_displacement": round(max(moves, default=0.0), 6),
            }
        )
    return result


def contribution(obj, chosen):
    """What the chosen layers add to the Basis at their current values."""
    basis = obj.data.shape_keys.reference_key
    total = [item.co * 0 for item in basis.data]
    for key in chosen:
        if key.vertex_group or key.relative_key != basis:
            raise ValueError(f"Layer '{key.name}' is masked by a vertex group or relative to another layer")
        if key.mute or key.value == 0:
            raise ValueError(f"Layer '{key.name}' is muted or at value 0, so it would be lost; show it or discard it")
        for index, (item, base) in enumerate(zip(key.data, basis.data, strict=True)):
            total[index] += (item.co - base.co) * key.value
    return total


def drop_basis_if_alone(obj):
    keys = obj.data.shape_keys
    if keys is not None and len(keys.key_blocks) == 1:
        positions = [item.co.copy() for item in keys.reference_key.data]
        obj.shape_key_remove(keys.reference_key)
        for vertex, position in zip(obj.data.vertices, positions, strict=True):
            vertex.co = position


def sculpt_layer(params):
    obj = editable_mesh(params["object"])
    action = params.get("action", "list")
    if action not in ("list", "set", "merge", "commit", "discard"):
        raise ValueError("action must be list, set, merge, commit or discard")
    keys = obj.data.shape_keys
    names = params.get("layers") or []
    chosen = []
    if action != "list":
        if keys is None:
            raise ValueError(f"'{obj.name}' has no layers")
        if not keys.use_relative:
            raise ValueError("Layers need relative shape keys")
        if not names:
            raise ValueError(f"{action} needs layers, the names to act on")
        available = [k.name for k in keys.key_blocks if k != keys.reference_key]
        missing = [n for n in names if n not in available]
        if missing:
            raise ValueError(f"No layer {', '.join(missing)}; layers here: {', '.join(available) or 'none'}")
        chosen = [keys.key_blocks[n] for n in dict.fromkeys(names)]
        if action != "set":
            for key in keys.key_blocks:
                if key not in chosen and key.relative_key in chosen:
                    raise ValueError(f"Layer '{key.name}' is relative to '{key.relative_key.name}'")
    if action == "set":
        value, mute = params.get("value"), params.get("mute")
        if value is None and mute is None:
            raise ValueError("set needs value or mute")
        if value is not None and not (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= 1
        ):
            raise ValueError("value must be from 0 to 1")
        if mute is not None and not isinstance(mute, bool):
            raise ValueError("mute must be true or false")
        for key in chosen:
            if value is not None:
                key.value = value
            if mute is not None:
                key.mute = mute
    elif action == "merge":
        total = contribution(obj, chosen)
        name = params.get("name") or "Merged"
        if name in keys.key_blocks and keys.key_blocks[name] not in chosen:
            raise ValueError(f"A layer named '{name}' already exists")
        for key in chosen:
            obj.shape_key_remove(key)
        merged = obj.shape_key_add(name=name, from_mix=False)
        basis = obj.data.shape_keys.reference_key
        for item, base, offset in zip(merged.data, basis.data, total, strict=True):
            item.co = base.co + offset
        merged.value = 1.0
    elif action == "commit":
        total = contribution(obj, chosen)
        for key in chosen:
            obj.shape_key_remove(key)
        # Every remaining key stores positions, so all of them move together to keep their effect.
        for key in obj.data.shape_keys.key_blocks:
            for item, offset in zip(key.data, total, strict=True):
                item.co = item.co + offset
        for vertex, item in zip(obj.data.vertices, obj.data.shape_keys.reference_key.data, strict=True):
            vertex.co = item.co
        drop_basis_if_alone(obj)
    elif action == "discard":
        for key in chosen:
            obj.shape_key_remove(key)
        drop_basis_if_alone(obj)
    if action != "list":
        obj.data.update()
    return {
        "name": obj.name,
        "action": action,
        "layers": describe(obj),
        "changed": names if action != "list" else [],
        "shape_keys": len(obj.data.shape_keys.key_blocks) if obj.data.shape_keys else 0,
    }


try:
    __result__ = sculpt_layer(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
