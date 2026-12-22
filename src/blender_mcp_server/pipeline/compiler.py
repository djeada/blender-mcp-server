"""Resolve profiles, templates and an asset into one pinned, fully checked build plan.

Precedence, lowest first: the profile and what it extends (base first), then the template and
what it extends (base first), then the asset. A path a layer lists in `locked` cannot be changed
by a later layer. Nothing here runs Blender, calls a model or writes to the project.

A plan holds no absolute paths: files and working folders stay as references until a step runs.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from importlib.metadata import version as package_version
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator, SchemaError

from blender_mcp_server.pipeline import resources, schemas
from blender_mcp_server.pipeline.store import digest, require_id
from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import models, protocol

if TYPE_CHECKING:
    from blender_mcp_server.pipeline.store import Registry

# Typed actions a pipeline step may use, with the add-on validator for each. Project switching, history,
# jobs and Python are left out: a step may only change its own working scene.
COMMANDS: dict[str, type[models.BridgeParams]] = {
    "object.create_mesh": models.ObjectCreateMeshParams,
    "object.delete": models.ObjectDeleteParams,
    "object.translate": models.ObjectTranslateParams,
    "object.rotate": models.ObjectRotateParams,
    "object.scale": models.ObjectScaleParams,
    "object.duplicate": models.ObjectDuplicateParams,
    "object.rename": models.ObjectRenameParams,
    "object.parent": models.ObjectParentParams,
    "object.unparent": models.ObjectUnparentParams,
    "object.add_modifier": models.ModifierAddParams,
    "object.update_modifier": models.ModifierUpdateParams,
    "object.remove_modifier": models.ModifierRemoveParams,
    "object.get_transform": models.ObjectGetTransformParams,
    "material.create": models.MaterialCreateParams,
    "material.assign": models.MaterialAssignParams,
    "material.set_color": models.MaterialSetColorParams,
    "material.set_texture_set": models.MaterialTextureSetParams,
    "material.slot_append": models.MaterialSlotAppendParams,
    "material.slot_replace": models.MaterialSlotReplaceParams,
    "material.assign_faces": models.MaterialAssignFacesParams,
    "material.diagnose": models.MaterialDiagnoseParams,
    "shader.edit_graph": models.ShaderGraphEditParams,
    "mesh.inspect": models.MeshInspectParams,
    "import.file": models.ImportFileParams,
    "collection.create": models.CollectionCreateParams,
    "collection.add_object": models.CollectionObjectParams,
    "camera.create": models.CameraCreateParams,
    "camera.update": models.CameraUpdateParams,
    "camera.frame": models.CameraFrameParams,
    "light.create": models.LightCreateParams,
    "light.update": models.LightUpdateParams,
    "lighting.rig_apply": models.LightingRigApplyParams,
    "world.set": models.WorldSetParams,
    "render.set_color_management": models.ColorManagementParams,
    "timeline.set": models.TimelineSetParams,
    "keyframe.insert": models.KeyframeInsertParams,
}
RENDER_PARAMS = ("resolution_x", "resolution_y", "engine", "samples", "denoise", "device")
# Parameters that name files. A literal there would be an unpinned input or an unmanaged output.
PATH_KEYS = frozenset(
    {"filepath", "path", "output_path", "output_dir", "save_path", "save_directory", "orm", "script_path"}
)
# These recipes can write files beside the scene, which a reused result would not reproduce.
UNCACHEABLE_RECIPES = frozenset({"bake-maps", "paint-mask", "texture-atlas"})
# Runs a registered Geometry Nodes group.
NODES_RECIPE = "node-generator"
RESERVED_FILES = ("manifest.json", "scene.blend")
STEP_TYPES = ("recipe", "command", "material", "generate", "append", "export", "render", "save", "checkpoint")
_STEP_KEYS = {
    "recipe": {"arguments", "expect"},
    "command": {"params", "expect"},
    "material": {"objects", "name", "expect"},
    "generate": {"values", "materials", "expect"},
    "append": {"objects", "weights", "expect"},
    "export": {"file"},
    "render": {"file", "params"},
    "save": {"file"},
    "checkpoint": set(),
}
_INTERPOLATION = re.compile(r"\$\{([A-Za-z0-9_.]+)\}")
_UNKNOWN = "__unresolved__"
MAX_CHAIN = 8


def _invalid(message: str) -> protocol.InvalidArgumentsError:
    return protocol.InvalidArgumentsError(message)


def split_ref(ref: str) -> tuple[str, int | None]:
    name, _, version = ref.partition("@")
    return name, int(version) if version else None


def _load(registry: Registry, kind: str, ref: str) -> dict:
    entity_id, version = split_ref(ref)
    record = registry.get(kind, entity_id, version)
    if record["archived"]:
        raise _invalid(f"The {kind} '{entity_id}' is archived; restore it or name another")
    return record


def _chain(registry: Registry, kind: str, ref: str | None, own: tuple[str, dict] | None = None) -> list[dict]:
    """The records a definition extends, base first. `own` is a definition not stored yet."""
    records: list[dict] = []
    seen: set[str] = set()
    if own is not None:
        seen.add(own[0])
        records.append({"kind": kind, "id": own[0], "version": None, "data": own[1]})
        ref = own[1].get("extends")
    while ref is not None:
        entity_id = split_ref(ref)[0]
        if entity_id in seen:
            raise _invalid(f"The {kind} '{entity_id}' extends itself through its parents")
        if len(seen) >= MAX_CHAIN:
            raise _invalid(f"A {kind} may extend at most {MAX_CHAIN} levels")
        seen.add(entity_id)
        record = _load(registry, kind, ref)
        records.append(record)
        ref = record["data"].get("extends")
    return records[::-1]


def _leaves(value: Any, prefix: str) -> list[tuple[str, Any]]:
    if isinstance(value, dict) and value:
        return [leaf for key, item in value.items() for leaf in _leaves(item, f"{prefix}.{key}")]
    return [(prefix, value)]


def _lookup(tree: dict, path: str) -> tuple[bool, Any]:
    node: Any = tree
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, node


def _locked_by(locks: dict[str, str], path: str) -> str | None:
    for lock, owner in locks.items():
        if path == lock or path.startswith(f"{lock}.") or lock.startswith(f"{path}."):
            return owner
    return None


@dataclass
class _Merge:
    settings: dict = field(default_factory=dict)
    resources: dict[str, Any] = field(default_factory=dict)
    locks: dict[str, str] = field(default_factory=dict)
    # Slots whose resource a template mandates.
    mandated: set[str] = field(default_factory=set)
    overrides: list[dict] = field(default_factory=list)

    def set_settings(self, layer: str, settings: dict, audit: bool = False) -> None:
        for path, value in _leaves(settings, "settings") if settings else []:
            found, current = _lookup(self.settings, path.removeprefix("settings."))
            if found and current == value:
                continue
            if owner := _locked_by(self.locks, path):
                raise _invalid(f"{layer} cannot change '{path}', which {owner} locks")
            if audit:
                self.overrides.append({"path": path, "from": current, "to": value})
            node = self.settings
            *parents, last = path.removeprefix("settings.").split(".")
            for part in parents:
                if not isinstance(node.get(part), dict):
                    node[part] = {}
                node = node[part]
            node[last] = value

    def set_resource(self, layer: str, slot: str, selector: Any) -> bool:
        current = self.resources.get(slot)
        if current == selector:
            return False
        if owner := _locked_by(self.locks, f"resources.{slot}"):
            raise _invalid(f"{layer} cannot change resource slot '{slot}', which {owner} locks")
        self.resources[slot] = selector
        return True

    def lock(self, layer: str, paths: list[str]) -> None:
        for path in paths:
            self.locks.setdefault(path, layer)


def _merge_templates(chain: list[dict]) -> dict:
    """Combine a template with what it extends: later definitions win per name; steps merge by ID."""
    merged: dict[str, Any] = {"parameters": {}, "values": {}, "resources": {}, "prompts": {}, "outputs": {}}
    steps: list[dict] = []
    for record in chain:
        data = record["data"]
        for name, schema in data.get("parameters", {}).items():
            if merged["parameters"].get(name, {}).get("locked") and merged["parameters"][name] != schema:
                raise _invalid(f"Template '{record['id']}' cannot redefine the locked parameter '{name}'")
            merged["parameters"][name] = schema
        for name, value in data.get("values", {}).items():
            if name not in merged["parameters"]:
                raise _invalid(f"Template '{record['id']}' sets a value for the unknown parameter '{name}'")
            if merged["parameters"][name].get("locked") and value != merged["values"].get(
                name, merged["parameters"][name].get("default")
            ):
                raise _invalid(f"Template '{record['id']}' cannot change the locked parameter '{name}'")
            merged["values"][name] = value
        for key in ("prompts", "outputs"):
            merged[key].update(data.get(key, {}))
        for step in data.get("steps", []):
            position = next((index for index, item in enumerate(steps) if item["id"] == step["id"]), None)
            if position is None:
                steps.append(step)
            else:
                steps[position] = step
        if len({step["id"] for step in data.get("steps", [])}) != len(data.get("steps", [])):
            raise _invalid(f"Template '{record['id']}' repeats a step ID")
    merged["steps"] = steps
    return merged


def _order(steps: list[dict]) -> list[dict]:
    """Topological order of the dependency graph. A step without `needs` follows the one before it."""
    ids = [step["id"] for step in steps]
    needs = {
        step["id"]: set(step["needs"] if "needs" in step else ids[max(0, index - 1) : index])
        for index, step in enumerate(steps)
    }
    for step_id, wanted in needs.items():
        if unknown := sorted(wanted - set(ids)):
            raise _invalid(f"Step '{step_id}' needs the unknown step '{unknown[0]}'")
    ordered: list[dict] = []
    done: set[str] = set()
    while len(ordered) < len(steps):
        ready = next((step for step in steps if step["id"] not in done and needs[step["id"]] <= done), None)
        if ready is None:
            cycle = sorted(set(ids) - done)
            raise _invalid(f"Step dependencies form a cycle among: {', '.join(cycle[:8])}")
        ordered.append({**ready, "needs": sorted(needs[ready["id"]])})
        done.add(ready["id"])
    return ordered


@dataclass
class _Context:
    parameters: dict[str, Any]
    settings: dict
    slots: dict[str, dict]  # slot -> declared spec
    resolved: dict[str, dict]  # slot -> pinned resource
    asset: str
    partial: bool  # validating a template: values may be missing


def _value(context: _Context, name: str) -> Any:
    if name == "asset":
        return context.asset
    if name.startswith("settings."):
        found, value = _lookup(context.settings, name.removeprefix("settings."))
    else:
        found, value = name in context.parameters, context.parameters.get(name)
    if found:
        return value
    if context.partial and (name.startswith("settings.") or name in context.slots.get("__parameters__", {})):
        return _UNKNOWN
    raise _invalid(f"Unknown reference '{name}': no such parameter or setting")


def _resolve(context: _Context, value: Any, earlier: dict[str, dict], step_id: str) -> Any:
    """Substitute parameter and setting references; check the ones that can only be filled while running."""
    if isinstance(value, str):
        whole = _INTERPOLATION.fullmatch(value)
        if whole:
            return _value(context, whole[1])
        return _INTERPOLATION.sub(lambda match: str(_value(context, match[1])), value)
    if isinstance(value, list):
        return [_resolve(context, item, earlier, step_id) for item in value]
    if not isinstance(value, dict):
        return value
    references = [key for key in value if key.startswith("$")]
    if not references:
        result = {}
        for key, item in value.items():
            if key in PATH_KEYS and isinstance(item, str):
                raise _invalid(
                    f"Step '{step_id}': '{key}' must be {{\"$resource\": slot}} or {{\"$workdir\": name}}, "
                    "not a literal path"
                )
            result[key] = _resolve(context, item, earlier, step_id)
        return result
    kind = references[0]
    target = value[kind]
    allowed = {
        "$param": set(),
        "$setting": set(),
        "$resource": {"role"},
        "$workdir": set(),
        "$step": {"path"},
    }.get(kind)
    if len(references) != 1 or allowed is None or set(value) - {kind} - allowed or not isinstance(target, str):
        raise _invalid(f"Step '{step_id}': unknown or malformed reference {sorted(value)}")
    if kind == "$param":
        return _value(context, target)
    if kind == "$setting":
        return _value(context, f"settings.{target}")
    if kind == "$resource":
        if target not in context.slots or target == "__parameters__":
            raise _invalid(f"Step '{step_id}' uses the undeclared resource slot '{target}'")
        if not context.partial:
            pinned = context.resolved.get(target)
            if pinned is None:
                raise _invalid(f"Step '{step_id}' needs resource slot '{target}', which nothing fills")
            role = value.get("role", "file")
            if role not in pinned["files"]:
                raise _invalid(
                    f"Step '{step_id}': resource '{pinned['id']}' has no file '{role}'; "
                    f"it has: {', '.join(pinned['files']) or 'none'}"
                )
    elif kind == "$workdir":
        if not re.fullmatch(schemas.FILE_NAME, target) or target in RESERVED_FILES:
            raise _invalid(f"Step '{step_id}': '$workdir' takes a plain folder or file name")
    else:
        if target not in earlier:
            raise _invalid(f"Step '{step_id}' reads the result of '{target}', which does not run before it")
        path = value.get("path")
        if not isinstance(path, str) or not path:
            raise _invalid(f"Step '{step_id}': a '$step' reference needs a 'path' into the result")
        source = earlier[target]
        if "recipe" in source:
            fields = get_recipe(source["recipe"]).output_schema.get("required", [])
            if fields and path.split(".")[0] not in fields:
                raise _invalid(f"Step '{step_id}': '{target}' returns {', '.join(fields)}, not '{path}'")
    return value


def _has(value: Any, markers: tuple[str, ...]) -> bool:
    if isinstance(value, dict):
        return any(key in markers for key in value) or any(_has(item, markers) for item in value.values())
    if isinstance(value, list):
        return any(_has(item, markers) for item in value)
    return bool(value == _UNKNOWN)


def _placeholders(value: Any) -> Any:
    """Stand-in strings for references that become paths, so schemas can be checked before running."""
    if isinstance(value, dict):
        if "$resource" in value or "$workdir" in value:
            return "/project/pinned.file"
        return {key: _placeholders(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_placeholders(item) for item in value]
    return value


def _check_expect(step_id: str, expect: dict) -> None:
    for path, rule in expect.items():
        if isinstance(rule, dict) and (not rule or set(rule) - {"equals", "min", "max", "in"}):
            raise _invalid(f"Step '{step_id}': expect '{path}' takes a value or equals, min, max, in")


def _set_path(target: dict, path: str, value: Any) -> None:
    *parents, last = path.split(".")
    for part in parents:
        target = target.setdefault(part, {})
    target[last] = value


def _generator_parts(data: dict) -> tuple[dict[str, dict], dict[str, str]]:
    """Parameter schemas without the pipeline's own key, and the argument each parameter sets."""
    schemas_by_name = {
        name: {key: value for key, value in spec.items() if key != "argument"}
        for name, spec in data.get("parameters", {}).items()
    }
    targets = {name: str(spec.get("argument", name)) for name, spec in data.get("parameters", {}).items()}
    return schemas_by_name, targets


def _expand_generator(registry: Registry, context: _Context, step: dict, earlier: dict[str, dict]) -> dict:
    """Turn a generator step into the reviewed recipe step it stands for, with its revision pinned."""
    step_id = step["id"]
    record = _load(registry, "generator", step["generate"])
    data, source = record["data"], record["data"]["source"]
    parameters, targets = _generator_parts(data)
    supplied = _resolve(context, step.get("values", {}), earlier, step_id)
    if _has(supplied, ("$step", "$resource", "$workdir")):
        if not context.partial:
            raise _invalid(f"Step '{step_id}': generator values must be known before the build starts")
        supplied = {}
    try:
        values = _parameter_values({"parameters": parameters, "values": {}}, supplied, context.partial)
    except protocol.InvalidArgumentsError as exc:
        raise _invalid(f"Step '{step_id}', generator '{record['id']}': {exc}") from None

    bound = step.get("materials", {})
    declared = data.get("materials", {})
    if unknown := sorted(set(bound) - set(declared)):
        raise _invalid(f"Step '{step_id}': generator '{record['id']}' has no material slot '{unknown[0]}'")
    if missing := sorted(name for name, spec in declared.items() if spec.get("required") and name not in bound):
        raise _invalid(f"Step '{step_id}': generator '{record['id']}' needs a resource slot for '{missing[0]}'")
    names = {}
    for name, slot in bound.items():
        if slot not in context.slots or slot == "__parameters__":
            raise _invalid(f"Step '{step_id}' uses the undeclared resource slot '{slot}'")
        pinned = context.resolved.get(slot)
        if pinned is None and not context.partial:
            raise _invalid(f"Step '{step_id}' needs resource slot '{slot}', which nothing fills")
        if pinned is not None and pinned["kind"] not in ("material", "texture"):
            raise _invalid(f"Step '{step_id}': a {pinned['kind']} resource cannot be used as a material")
        names[name] = pinned["id"] if pinned else slot

    arguments: dict[str, Any]
    if source["type"] == "recipe":
        recipe_id = source["recipe"]
        arguments = _copy(source.get("arguments", {}))
        for name, value in values.items():
            _set_path(arguments, targets[name], value)
    else:
        recipe_id = NODES_RECIPE
        slot = f"generator_{step_id}"[:48]
        context.slots[slot] = {"kind": "nodes"}
        context.resolved[slot] = _pin(registry, slot, source["resource"], {"kind": "nodes"})
        arguments = {
            "operation": "instantiate",
            "path": {"$resource": slot},
            "group": source["group"],
            "name": source.get("name", source["group"]),
            "values": {targets[name]: value for name, value in values.items() if name != data.get("seed")},
        }
        if data.get("seed") in values:
            arguments["seed"] = values[data["seed"]]
    if names:
        arguments["materials"] = names
    expanded = {"id": step_id, "needs": step["needs"], "recipe": recipe_id, "arguments": arguments}
    if "expect" in step:
        expanded["expect"] = step["expect"]
    expanded["__generator__"] = {
        "generator": {"id": record["id"], "version": record["version"], "sha256": record["sha256"], "values": values},
        **({"materials": dict(bound)} if bound else {}),
        # Those it must put on something; the others may go unused, as a sword has no crystal.
        "mandatory": sorted({slot for name, slot in bound.items() if declared[name].get("required")}),
    }
    return expanded


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    return [_copy(item) for item in value] if isinstance(value, list) else value


def compile_generator(registry: Registry, generator_id: str, data: dict) -> None:
    """Check a generator before it is stored: its source exists and takes every parameter it offers."""
    source = data["source"]
    parameters, targets = _generator_parts(data)
    values = _parameter_values({"parameters": parameters, "values": {}}, {}, True)
    if missing := sorted(set(parameters) - set(values)):
        raise _invalid(f"Generator parameter '{missing[0]}' needs a 'default'")
    if data.get("seed") and data["seed"] not in parameters:
        raise _invalid(f"'seed' names the unknown parameter '{data['seed']}'")
    if source["type"] == "nodes":
        pinned = _pin(registry, "source", source["resource"], {"kind": "nodes"})
        if source["group"] not in pinned.get("names", []):
            raise _invalid(f"Resource '{pinned['id']}' does not list the node group '{source['group']}'")
        return
    try:
        recipe = get_recipe(source["recipe"])
    except protocol.BridgeError:
        raise _invalid(f"Generator '{generator_id}' names the unknown recipe '{source['recipe'][:60]}'") from None
    properties = recipe.input_schema.get("properties", {})
    offered = {*(target.split(".")[0] for target in targets.values()), *source.get("arguments", {})}
    if data.get("materials"):
        offered.add("materials")
    if unknown := sorted(offered - set(properties)):
        raise _invalid(f"Recipe {recipe.id} has no argument '{unknown[0]}'")
    arguments = _copy(source.get("arguments", {}))
    if _has(arguments, ("$param", "$setting", "$resource", "$workdir", "$step")):
        raise _invalid("Generator arguments are plain values; bind resources in the template instead")
    for name, value in values.items():
        _set_path(arguments, targets[name], value)
    if data.get("materials"):
        arguments["materials"] = dict.fromkeys(data["materials"], "Material")
    try:
        recipe.arguments(arguments)
    except protocol.BridgeError as exc:
        raise _invalid(f"Generator '{generator_id}' does not run with its defaults: {exc}") from None


def _workdirs(value: Any) -> set[str]:
    """The folders and files a step writes for itself."""
    if isinstance(value, dict):
        if isinstance(value.get("$workdir"), str):
            return {value["$workdir"]}
        value = list(value.values())
    return set().union(*map(_workdirs, value)) if isinstance(value, list) else set()


def ancestors(plan: dict, step_ids: list[str]) -> set[str]:
    """The steps those depend on through `needs`, themselves included."""
    needs = {step["id"]: step["needs"] for step in plan["steps"]}
    found: set[str] = set()
    queue = list(step_ids)
    while queue:
        if (step_id := queue.pop()) not in found:
            found.add(step_id)
            queue += needs[step_id]
    return found


def used_slots(step: dict) -> set[str]:
    """The resource slots one compiled step reads."""
    found: set[str] = {step["slot"]} if "slot" in step else set()
    found |= set(step.get("materials", {}).values())

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if "$resource" in value:
                found.add(value["$resource"])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(step)
    return found


def fingerprint(plan: dict, step_id: str) -> str:
    """Everything one step's files depend on: its declared ancestors, their pinned inputs and the versions used.

    A step outside this closure can change without making these files stale.
    """
    wanted = ancestors(plan, [step_id])
    parts = []
    for step in plan["steps"]:
        if step["id"] not in wanted:
            continue
        slots = {
            slot: {key: plan["resources"][slot].get(key) for key in ("id", "hashes", "datablock", "color", "data")}
            for slot in sorted(used_slots(step))
            if slot in plan["resources"]
        }
        parts.append([step, slots, plan["recipes"].get(step.get("recipe", ""))])
    return digest([parts, plan["server_version"]])


def restrict(plan: dict, step_ids: list[str]) -> dict:
    """The part of a plan that builds only the given steps' files, as a plan of its own."""
    wanted = ancestors(plan, step_ids)
    steps = [step for step in plan["steps"] if step["id"] in wanted]
    used = {step.get("recipe") for step in steps}
    slots = set().union(*map(used_slots, steps))
    prompts = {step.get("prompt") for step in steps}
    slots |= {slot for name in prompts if name for slot in plan["prompts"][name]["references"]}
    part = {
        **plan,
        "steps": steps,
        "outputs": {name: item for name, item in plan["outputs"].items() if item["step"] in wanted},
        "recipes": {name: item for name, item in plan["recipes"].items() if name in used},
        "resources": {slot: item for slot, item in plan["resources"].items() if slot in slots},
        "prompts": {name: item for name, item in plan["prompts"].items() if name in prompts},
        "partial_of": plan["hash"],
    }
    part["hash"] = _plan_hash(part)
    return part


def _plan_hash(plan: dict) -> str:
    return digest(
        {
            key: value
            for key, value in plan.items()
            if key not in ("dependencies", "override_reason", "overrides", "hash")
        }
    )


def _compile_step(context: _Context, step: dict, earlier: dict[str, dict], prompts: dict, recipes: dict) -> dict:
    step_id = step["id"]
    present = [key for key in STEP_TYPES if key in step]
    if len(present) != 1:
        raise _invalid(f"Step '{step_id}' must be exactly one of: {', '.join(STEP_TYPES)}")
    kind = present[0]
    if extra := sorted(set(step) - {"id", "needs", kind, "__generator__"} - _STEP_KEYS[kind]):
        raise _invalid(f"Step '{step_id}': a {kind} step does not take '{extra[0]}'")
    result: dict[str, Any] = {"id": step_id, "type": kind, "needs": step["needs"]}
    if "expect" in step:
        result["expect"] = _resolve(context, step["expect"], earlier, step_id)
        _check_expect(step_id, result["expect"])

    if kind == "recipe":
        try:
            recipe = get_recipe(step["recipe"])
        except protocol.BridgeError:
            raise _invalid(f"Step '{step_id}' names the unknown recipe '{step['recipe'][:60]}'") from None
        arguments = _resolve(context, step.get("arguments", {}), earlier, step_id)
        properties = recipe.input_schema.get("properties", {})
        if unknown := sorted(set(arguments) - set(properties)):
            raise _invalid(f"Step '{step_id}': recipe {recipe.id} has no argument '{unknown[0]}'")
        if not _has(arguments, ("$step",)):
            try:
                recipe.arguments(_placeholders(arguments))
            except protocol.BridgeError as exc:
                raise _invalid(f"Step '{step_id}': {exc}") from None
        elif missing := sorted(set(recipe.input_schema.get("required", [])) - set(arguments)):
            raise _invalid(f"Step '{step_id}': recipe {recipe.id} requires '{missing[0]}'")
        recipes[recipe.id] = {
            "version": recipe.version,
            "sha256": hashlib.sha256(recipe.source().encode()).hexdigest(),
        }
        result.update(recipe=recipe.id, arguments=arguments, cacheable=recipe.id not in UNCACHEABLE_RECIPES)
        result.update(step.get("__generator__", {}))
    elif kind == "command":
        command = step["command"]
        if command not in COMMANDS:
            raise _invalid(
                f"Step '{step_id}' uses the unknown action '{command[:60]}'. Allowed: {', '.join(sorted(COMMANDS))}"
            )
        params = _resolve(context, step.get("params", {}), earlier, step_id)
        validator = COMMANDS[command]
        try:
            models.reject_unknown(params, validator.fields)
            if not _has(params, ("$step",)):
                validator.model_validate(_placeholders(params))
        except ValueError as exc:
            raise _invalid(f"Step '{step_id}' ({command}): {exc}") from None
        result.update(command=command, params=params, cacheable=True)
    elif kind == "material":
        slot = step["material"]
        spec = context.slots.get(slot)
        if spec is None or slot == "__parameters__":
            raise _invalid(f"Step '{step_id}' applies the undeclared resource slot '{slot}'")
        pinned = context.resolved.get(slot)
        if not context.partial and pinned is None:
            raise _invalid(f"Step '{step_id}' needs resource slot '{slot}', which nothing fills")
        if pinned is not None and pinned["kind"] not in ("material", "texture"):
            raise _invalid(f"Step '{step_id}': a {pinned['kind']} resource cannot be applied as a material")
        if "objects" not in step:
            raise _invalid(f"Step '{step_id}' needs the 'objects' that receive the material")
        result.update(
            slot=slot,
            objects=_resolve(context, step["objects"], earlier, step_id),
            name=_resolve(context, step.get("name"), earlier, step_id),
            cacheable=True,
        )
    elif kind == "append":
        slot = step["append"]
        if slot not in context.slots or slot == "__parameters__":
            raise _invalid(f"Step '{step_id}' appends the undeclared resource slot '{slot}'")
        pinned = context.resolved.get(slot)
        if not context.partial and pinned is None:
            raise _invalid(f"Step '{step_id}' needs resource slot '{slot}', which nothing fills")
        if pinned is not None and pinned["kind"] not in ("mesh", "skeleton"):
            raise _invalid(f"Step '{step_id}': only mesh and skeleton resources are appended, not a {pinned['kind']}")
        if pinned is not None and pinned["kind"] != "skeleton" and "objects" in step:
            raise _invalid(f"Step '{step_id}': 'objects' are bound to a skeleton; '{pinned['id']}' is a mesh")
        result.update(
            slot=slot,
            objects=_resolve(context, step.get("objects", []), earlier, step_id),
            weights=step.get("weights", "auto"),
            cacheable=True,
        )
    elif kind in ("export", "render", "save"):
        if "file" not in step:
            raise _invalid(f"Step '{step_id}' needs the output 'file' name")
        if step["file"] in RESERVED_FILES:
            raise _invalid(f"Step '{step_id}': '{step['file']}' is a name the pipeline uses itself")
        suffix = {"export": f".{step.get('export')}", "render": ".png", "save": ".blend"}[kind]
        if not step["file"].endswith(suffix):
            raise _invalid(f"Step '{step_id}': 'file' must end in {suffix}")
        result.update(file=step["file"], cacheable=True)
        if kind == "export":
            result["format"] = step["export"]
        elif kind == "render":
            params = _resolve(context, step.get("params", {}), earlier, step_id)
            try:
                models.reject_unknown(params, RENDER_PARAMS)
                if not _has(params, ("$step",)):
                    models.RenderStillParams.model_validate(params)
            except ValueError as exc:
                raise _invalid(f"Step '{step_id}' (render): {exc}") from None
            result["params"] = params
        elif step["save"] is not True:
            raise _invalid(f"Step '{step_id}': write 'save': true")
    else:
        prompt = step["checkpoint"]
        if prompt not in prompts:
            raise _invalid(f"Step '{step_id}' waits on the undeclared prompt '{prompt}'")
        result.update(prompt=prompt, cacheable=False)
    return result


def _parameter_values(template: dict, supplied: dict, partial: bool) -> dict:
    parameters = template["parameters"]
    if unknown := sorted(set(supplied) - set(parameters)):
        raise _invalid(f"The template has no parameter '{unknown[0]}'. It has: {', '.join(parameters) or 'none'}")
    values: dict[str, Any] = {}
    for name, definition in parameters.items():
        schema = {key: value for key, value in definition.items() if key != "locked"}
        if _has(schema, ("$ref", "$dynamicRef")):
            raise _invalid(f"Parameter '{name}': schema references are not supported")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise _invalid(f"Parameter '{name}' has an invalid schema: {exc.message[:120]}") from None
        base = template["values"].get(name, schema.get("default"))
        has_base = name in template["values"] or "default" in schema
        if name in supplied:
            if definition.get("locked") and supplied[name] != base:
                raise _invalid(f"Parameter '{name}' is locked by the template")
            value = supplied[name]
        elif has_base:
            value = base
        elif partial:
            continue
        else:
            raise _invalid(f"Parameter '{name}' is required and has no default")
        if errors := list(Draft202012Validator(schema).iter_errors(value)):
            raise _invalid(f"Parameter '{name}': {errors[0].message[:160]}")
        values[name] = value
    return values


def _pin(registry: Registry, slot: str, selector: Any, spec: dict) -> dict:
    """Choose a resource version and record its hashes, refusing one whose files are not intact."""
    if isinstance(selector, dict):
        matches = registry.tagged("resource", selector["tags"])
        if len(matches) != 1:
            found = f"{len(matches)} resources ({', '.join(matches[:5])})" if matches else "no resource"
            raise _invalid(f"Slot '{slot}': tags {selector['tags']} match {found}; exactly one is needed")
        selector = matches[0]
    try:
        record = _load(registry, "resource", selector)
    except protocol.MissingResourceError as exc:
        raise _invalid(f"Slot '{slot}' requires resource '{selector}': {exc}. Register it first") from None
    data = record["data"]
    if spec.get("kind") and data["kind"] != spec["kind"]:
        raise _invalid(f"Slot '{slot}' takes a {spec['kind']}, but '{record['id']}' is a {data['kind']}")
    if problems := resources.check_files(registry, data):
        listed = ", ".join(f"{item['role']} {item['problem']}" for item in problems)
        raise _invalid(
            f"Slot '{slot}': files of '{record['id']}' version {record['version']} are not intact ({listed}). "
            "Restore them or register a new version"
        )
    files = {entry["role"]: entry["path"] for entry in data["files"]}
    if missing := sorted(set(spec.get("maps", [])) - set(files)):
        raise _invalid(f"Slot '{slot}' needs the maps {', '.join(missing)}, which '{record['id']}' lacks")
    pinned = {
        "id": record["id"],
        "version": record["version"],
        "sha256": record["sha256"],
        "kind": data["kind"],
        "files": files,
        "hashes": {entry["role"]: entry["sha256"] for entry in data["files"]},
    }
    for key in ("datablock", "names", "color", "data"):
        if key in data:
            pinned[key] = data[key]
    return pinned


def _resolved_profile(chain: list[dict], merge: _Merge) -> None:
    for record in chain:
        layer = f"profile '{record['id']}'"
        data = record["data"]
        merge.set_settings(layer, data.get("settings", {}))
        for slot, selector in data.get("resources", {}).items():
            merge.set_resource(layer, slot, selector)
        merge.lock(layer, data.get("locked", []))


def _apply_template_layers(chain: list[dict], merge: _Merge) -> dict[str, dict]:
    slots: dict[str, dict] = {}
    for record in chain:
        layer = f"template '{record['id']}'"
        data = record["data"]
        merge.set_settings(layer, data.get("settings", {}))
        for slot, spec in data.get("resources", {}).items():
            previous = slots.get(slot, {})
            slots[slot] = {**previous, **spec}
            if "resource" not in spec:
                continue
            if slot in merge.mandated and spec["resource"] != merge.resources[slot] and not previous.get("overridable"):
                raise _invalid(f"{layer} cannot replace the mandatory resource in slot '{slot}'")
            merge.set_resource(layer, slot, spec["resource"])
            merge.mandated.add(slot)
        merge.lock(layer, data.get("locked", []))
    return slots


def template_parameters(registry: Registry, ref: str) -> dict[str, dict]:
    """The parameter schemas of a template, with everything it extends."""
    parameters: dict[str, dict] = _merge_templates(_chain(registry, "template", ref))["parameters"]
    return parameters


def merged_template(registry: Registry, ref: str) -> dict[str, Any]:
    """A template with everything it extends: values, resource slots, outputs and locks, for showing to a person."""
    chain = _chain(registry, "template", ref)
    merged = _merge_templates(chain)
    for record in chain:
        for slot, spec in record["data"].get("resources", {}).items():
            merged["resources"][slot] = {**merged["resources"].get(slot, {}), **spec}
    merged["locked"] = [path for record in chain for path in record["data"].get("locked", [])]
    return merged


def compile_profile(registry: Registry, profile_id: str, data: dict) -> None:
    """Check that a profile merges with what it extends and names existing resources."""
    merge = _Merge()
    _resolved_profile(_chain(registry, "profile", None, (profile_id, data)), merge)
    for slot, selector in data.get("resources", {}).items():
        _pin(registry, slot, selector, {})


def _output(name: str, output: dict, files: dict[str, str], folders: dict[str, str]) -> dict:
    """Which step writes an output: a delivery step's file, or a file in a recipe step's working folder."""
    file = output["file"]
    step = files.get(file) or folders.get(file) or folders.get(file.split("/")[0])
    if step is None:
        raise _invalid(f"Output '{name}' expects '{file}', which no step writes")
    if "variant" in output and "role" not in output:
        raise _invalid(f"Output '{name}' has a 'variant' but no 'role'")
    return {
        "file": file,
        "step": step,
        "required": output.get("required", True),
        **({"role": output["role"], "variant": output.get("variant", "default")} if "role" in output else {}),
    }


def compile_plan(
    registry: Registry,
    *,
    asset: tuple[str, dict] | None = None,
    template: tuple[str, dict] | None = None,
) -> dict:
    """Compile an asset into a build plan, or check a template on its own.

    `asset` is (id, definition) and yields a complete plan. `template` is (id, definition) of a
    template that may not be stored yet; parameters and resources it leaves open stay open.
    """
    partial = asset is None
    asset_id, spec = asset if asset is not None else ("asset", {})
    if partial:
        assert template is not None
        templates = _chain(registry, "template", None, template)
    else:
        templates = _chain(registry, "template", spec["template"])
    merged = _merge_templates(templates)
    profile_ref = spec.get("profile") or next(
        (record["data"]["profile"] for record in reversed(templates) if "profile" in record["data"]), None
    )
    profiles = _chain(registry, "profile", profile_ref)

    merge = _Merge()
    _resolved_profile(profiles, merge)
    slots = _apply_template_layers(templates, merge)

    # The asset layer: overrides are explicit, checked against locks and recorded.
    layer = f"asset '{asset_id}'"
    merge.set_settings(layer, spec.get("settings", {}), audit=True)
    for slot, selector in spec.get("resources", {}).items():
        if slot not in slots:
            raise _invalid(f"The template has no resource slot '{slot}'. It has: {', '.join(slots) or 'none'}")
        previous = merge.resources.get(slot)
        overridable = slots[slot].get("overridable", slot not in merge.mandated)
        if previous is not None and previous != selector and not overridable:
            raise _invalid(f"Resource slot '{slot}' is mandatory and cannot be overridden by the asset")
        if merge.set_resource(layer, slot, selector) and previous is not None:
            merge.overrides.append({"path": f"resources.{slot}", "from": previous, "to": selector})
    for name in spec.get("parameters", {}):
        if _locked_by(merge.locks, f"parameters.{name}"):
            raise _invalid(f"Parameter '{name}' is locked")
    if merge.overrides and not spec.get("override_reason"):
        paths = ", ".join(item["path"] for item in merge.overrides[:5])
        raise _invalid(f"The asset overrides inherited values ({paths}); say why in 'override_reason'")

    parameters = _parameter_values(merged, spec.get("parameters", {}), partial)
    pinned: dict[str, dict] = {}
    for slot, declared in slots.items():
        selector = merge.resources.get(slot)
        if selector is None:
            if declared.get("required", True) and not partial:
                raise _invalid(
                    f"Required resource slot '{slot}' is not filled. Set it in the profile, template or asset"
                )
            continue
        pinned[slot] = _pin(registry, slot, selector, declared)

    context = _Context(
        parameters=parameters,
        settings=merge.settings,
        slots={**slots, "__parameters__": merged["parameters"]},
        resolved=pinned,
        asset=asset_id,
        partial=partial,
    )
    prompts = {}
    for name, prompt in merged["prompts"].items():
        if undeclared := sorted(set(prompt.get("references", [])) - set(slots)):
            raise _invalid(f"Prompt '{name}' references the undeclared slot '{undeclared[0]}'")
        prompts[name] = {
            "text": str(_resolve(context, prompt["text"], {}, name)),
            "reviewer": prompt.get("reviewer", "any"),
            "references": prompt.get("references", []),
        }

    steps: list[dict] = []
    earlier: dict[str, dict] = {}
    recipes: dict[str, dict] = {}
    files: dict[str, str] = {}
    folders: dict[str, str] = {}
    generators: dict[tuple[str, int], dict] = {}
    for step in _order(merged["steps"]):
        if "generate" in step:
            if extra := sorted(set(step) - {"id", "needs", "generate"} - _STEP_KEYS["generate"]):
                raise _invalid(f"Step '{step['id']}': a generate step does not take '{extra[0]}'")
            step = _expand_generator(registry, context, step, earlier)
            made = step["__generator__"]["generator"]
            generators[made["id"], made["version"]] = made
        compiled = _compile_step(context, step, earlier, prompts, recipes)
        for folder in _workdirs(compiled.get("arguments", {})):
            folders.setdefault(folder, step["id"])
        if "file" in compiled:
            if compiled["file"] in files:
                raise _invalid(f"Steps '{files[compiled['file']]}' and '{step['id']}' write the same file")
            files[compiled["file"]] = step["id"]
        steps.append(compiled)
        earlier[step["id"]] = step
    if unused := sorted(set(prompts) - {step.get("prompt") for step in steps}):
        raise _invalid(f"Prompt '{unused[0]}' has no checkpoint step, so it would never be reviewed")
    outputs = {}
    for name, output in merged["outputs"].items():
        outputs[name] = _output(name, output, files, folders)
    roles = [(item["role"], item["variant"]) for item in outputs.values() if "role" in item]
    if len(set(roles)) != len(roles):
        raise _invalid("Two outputs have the same role; give each its own 'variant'")

    dependencies = [
        {"kind": record["kind"], "id": record["id"], "version": record["version"]}
        for record in [*profiles, *templates]
        if record["version"] is not None
    ]
    dependencies += [
        {"kind": "resource", "id": item["id"], "version": item["version"]}
        for item in {item["id"]: item for item in pinned.values()}.values()
    ]
    dependencies += [{"kind": "generator", "id": name, "version": version} for name, version in generators]
    plan: dict[str, Any] = {
        "template": split_ref(spec["template"])[0] if not partial else templates[-1]["id"],
        "profile": split_ref(profile_ref)[0] if profile_ref else None,
        "parameters": parameters,
        "settings": merge.settings,
        "resources": pinned,
        "overrides": merge.overrides,
        "override_reason": spec.get("override_reason") if merge.overrides else None,
        "prompts": prompts,
        "steps": steps,
        "outputs": outputs,
        "recipes": recipes,
        "server_version": package_version("blender-mcp-server"),
        "dependencies": dependencies,
    }
    plan["hash"] = _plan_hash(plan)
    return plan


def compile_asset(registry: Registry, asset_id: str, version: int | None = None) -> tuple[dict, int]:
    require_id(asset_id, "asset")
    record = registry.get("asset", asset_id, version)
    if record["archived"]:
        raise _invalid(f"The asset '{asset_id}' is archived")
    plan = compile_plan(registry, asset=(asset_id, record["data"]))
    plan["dependencies"].append({"kind": "asset", "id": asset_id, "version": record["version"]})
    return plan, record["version"]
