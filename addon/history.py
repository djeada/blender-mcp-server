"""Undo and redo that report which data they changed, so a rollback is never silent."""

from __future__ import annotations

from array import array

import bpy

from .protocol import BridgeError

MAX_NAMES = 25


def _mesh_state(mesh) -> tuple:
    coordinates = array("f", bytes(4 * 3 * len(mesh.vertices)))
    mesh.vertices.foreach_get("co", coordinates)
    return len(mesh.vertices), len(mesh.polygons), hash(coordinates.tobytes())


def _object_state(obj) -> tuple:
    mesh = _mesh_state(obj.data) if obj.type == "MESH" else None
    return (
        obj.type,
        tuple(tuple(row) for row in obj.matrix_basis),
        obj.parent.name if obj.parent else None,
        tuple(slot.material.name if slot.material else None for slot in obj.material_slots),
        tuple(modifier.name for modifier in obj.modifiers),
        mesh,
    )


def snapshot() -> dict[str, dict]:
    """Plain values only: undo invalidates every reference to Blender data."""
    return {
        "objects": {obj.name: _object_state(obj) for obj in bpy.data.objects},
        "materials": {material.name: None for material in bpy.data.materials},
        "collections": {
            collection.name: tuple(sorted(obj.name for obj in collection.objects))
            for collection in bpy.data.collections
        },
    }


def difference(before: dict[str, dict], after: dict[str, dict]) -> dict:
    report = {}
    for kind, old in before.items():
        new = after[kind]
        changes = {
            "removed": sorted(set(old) - set(new)),
            "added": sorted(set(new) - set(old)),
            "changed": sorted(name for name in set(old) & set(new) if old[name] != new[name]),
        }
        entry: dict = {key: names[:MAX_NAMES] for key, names in changes.items() if names}
        omitted = sum(max(0, len(names) - MAX_NAMES) for names in changes.values())
        if omitted:
            entry["omitted"] = omitted
        if entry:
            report[kind] = entry
    return report


def _step(action: str) -> dict:
    before = snapshot()
    operator = bpy.ops.ed.undo if action == "undo" else bpy.ops.ed.redo
    if "CANCELLED" in (operator() or ()):
        raise BridgeError("conflict", f"Blender has nothing to {action}")
    changes = difference(before, snapshot())
    result: dict = {"action": action, "changes": changes}
    if not changes:
        result["note"] = (
            "No object, mesh, material list or collection changed. The step may have edited settings or nodes, "
            "or come from a script that only read the scene."
        )
    return result


def undo(params: dict) -> dict:
    return _step("undo")


def redo(params: dict) -> dict:
    return _step("redo")
