"""Check a skinned mesh: armature binding, bone and group references, and vertex weights. Read-only.

Args:
    object (str): Mesh object to check.
    max_influences (int): Most bones a vertex may use, as the target engine allows. Default: 4
    tolerance (float): How far a vertex's weight sum may be from 1. Default: 0.01
    sample_limit (int): Most vertex indices listed per finding, up to 50. Default: 10

Result:
    object, armature, status (ok, warning or error), findings (each with check, severity, message,
    count and sample), and stats (vertices, deform_bones, deform_groups, max_influences_found,
    unweighted, over_influenced, unnormalized).

Checks: Armature modifier present, pointing at an armature, first in the stack and using vertex
groups; mesh parent; deforming bones with no group or an empty group; weighted groups that no bone
uses (groups named "region.*" or "mask.*" hold data for other recipes and are skipped); vertices with no deforming weight; vertices over max_influences; weight sums away
from 1; zero-length bones; and armature object scale that is not 1.
Read-only: nothing in the scene changes. Over 200000 vertices is refused.
Invalid input returns {"recipe_error": reason}.
"""

import math

import bpy

MAX_VERTICES = 200000
MASKS = ("region.", "mask.")  # groups that hold data for recipes, not bone weights


def inspect(params):
    obj = bpy.data.objects.get(params["object"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    mesh = obj.data
    if len(mesh.vertices) > MAX_VERTICES:
        raise ValueError(f"The mesh has more than {MAX_VERTICES} vertices")
    limit = params.get("max_influences", 4)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 16:
        raise ValueError("max_influences must be an integer from 1 to 16")
    tolerance = params.get("tolerance", 0.01)
    if not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or not 0 < tolerance < 1:
        raise ValueError("tolerance must be between 0 and 1")
    sample_limit = params.get("sample_limit", 10)
    if isinstance(sample_limit, bool) or not isinstance(sample_limit, int) or not 0 <= sample_limit <= 50:
        raise ValueError("sample_limit must be an integer from 0 to 50")

    findings = []

    def add(check, severity, message, items=()):
        items = list(items)
        findings.append(
            {
                "check": check,
                "severity": severity,
                "message": message,
                "count": len(items) or 1,
                "sample": items[:sample_limit],
            }
        )

    modifiers = [m for m in obj.modifiers if m.type == "ARMATURE"]
    rig = None
    if not modifiers:
        add("armature_modifier", "error", "The mesh has no Armature modifier, so no bone moves it")
    else:
        modifier = modifiers[0]
        if len(modifiers) > 1:
            add("armature_modifier", "warning", f"{len(modifiers)} Armature modifiers deform the mesh in turn")
        if modifier.object is None:
            add("armature_modifier", "error", f"Modifier '{modifier.name}' has no armature object")
        elif modifier.object.type != "ARMATURE":
            add("armature_modifier", "error", f"Modifier '{modifier.name}' points at a non-armature object")
        else:
            rig = modifier.object
        if not modifier.use_vertex_groups:
            add("armature_modifier", "warning", "The modifier ignores vertex groups and uses envelopes")
        if obj.modifiers[0] != modifier:
            add(
                "modifier_order", "warning", "The Armature modifier is not first; earlier modifiers change what deforms"
            )
    if rig is not None and obj.parent != rig:
        add("parent", "info", "The mesh is not parented to its armature; moving the rig object leaves the mesh behind")

    deform = []
    if rig is not None:
        deform = [bone.name for bone in rig.data.bones if bone.use_deform]
        zero = [bone.name for bone in rig.data.bones if bone.length < 1e-6]
        if zero:
            add("bone_length", "error", "Bones with zero length cannot be posed", zero)
        if any(abs(s - 1) > 1e-4 for s in rig.scale):
            add("armature_scale", "warning", "The armature object is scaled; apply scale before exporting")
        if not deform:
            add("deform_bones", "error", "The armature has no deforming bone")

    group_names = {group.index: group.name for group in obj.vertex_groups}
    deform_set = set(deform)
    used = {}
    unweighted, over, unnormalized = [], [], []
    most = 0
    for vertex in mesh.vertices:
        weights = [(group_names.get(g.group), g.weight) for g in vertex.groups if g.weight > 0]
        for name, _weight in weights:
            used[name] = used.get(name, 0) + 1
        bone_weights = [w for name, w in weights if name in deform_set]
        most = max(most, len(bone_weights))
        if rig is None:
            continue
        if not bone_weights:
            unweighted.append(vertex.index)
            continue
        if len(bone_weights) > limit:
            over.append(vertex.index)
        if abs(sum(bone_weights) - 1) > tolerance:
            unnormalized.append(vertex.index)

    if rig is not None:
        empty = [bone for bone in deform if not used.get(bone)]
        missing_group = [bone for bone in deform if obj.vertex_groups.get(bone) is None]
        if missing_group:
            add("bone_groups", "warning", "Deforming bones without a vertex group move nothing", missing_group)
        empty = [bone for bone in empty if bone not in missing_group]
        if empty:
            add("bone_groups", "info", "Deforming bones whose group has no weights move nothing", empty)
        bone_names = {bone.name for bone in rig.data.bones}
        orphans = [name for name in sorted(used) if name and name not in bone_names and not name.startswith(MASKS)]
        if orphans:
            add("group_references", "warning", "Weighted groups that no bone uses, such as a renamed bone's", orphans)
        non_deform = [bone.name for bone in rig.data.bones if not bone.use_deform and used.get(bone.name)]
        if non_deform:
            add("group_references", "warning", "Weights on bones that do not deform are ignored", non_deform)
        if unweighted:
            add("unweighted", "error", "Vertices with no deforming weight stay behind when posed", unweighted)
        if over:
            add("influences", "warning", f"Vertices use more than {limit} bones; engines drop the smallest", over)
        if unnormalized:
            add("normalization", "warning", f"Weight sums differ from 1 by more than {tolerance}", unnormalized)

    worst = "ok"
    if any(f["severity"] == "error" for f in findings):
        worst = "error"
    elif any(f["severity"] == "warning" for f in findings):
        worst = "warning"
    return {
        "object": obj.name,
        "armature": rig.name if rig else None,
        "status": worst,
        "findings": findings,
        "stats": {
            "vertices": len(mesh.vertices),
            "deform_bones": len(deform),
            "deform_groups": sum(1 for bone in deform if obj.vertex_groups.get(bone)),
            "max_influences_found": most,
            "unweighted": len(unweighted),
            "over_influenced": len(over),
            "unnormalized": len(unnormalized),
        },
    }


try:
    __result__ = inspect(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
