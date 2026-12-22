"""Create and change definitions, checking each one against the others before it is stored."""

from __future__ import annotations

import json
import shutil
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.pipeline import compiler, resources, schemas
from blender_mcp_server.pipeline.store import require_id
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from collections.abc import Callable

    from blender_mcp_server.pipeline.store import Registry

EXAMPLES = Path(__file__).with_name("examples")
MAX_TAGS = 16


def _tags(tags: list[str] | None) -> list[str] | None:
    if tags is not None and (len(tags) > MAX_TAGS or not all(0 < len(tag) <= 40 for tag in tags)):
        raise protocol.InvalidArgumentsError(f"Give at most {MAX_TAGS} tags of 1-40 characters")
    return tags


def _definition(
    registry: Registry, kind: str, entity_id: str, data: Any, authorize: Callable[[str], str]
) -> tuple[dict, list[str]]:
    """Validate a definition and return what to store, with the resource slots still open."""
    if kind == "resource":
        return resources.prepare(registry, entity_id, data, authorize), []
    schemas.validate(kind, data)
    if kind == "profile":
        compiler.compile_profile(registry, entity_id, data)
        return data, []
    if kind == "generator":
        compiler.compile_generator(registry, entity_id, data)
        return data, []
    if kind == "template":
        plan = compiler.compile_plan(registry, template=(entity_id, data))
        used = set().union(*map(compiler.used_slots, plan["steps"]))
        return data, sorted(used - set(plan["resources"]))
    compiler.compile_plan(registry, asset=(entity_id, data))
    return data, []


def create(
    registry: Registry, kind: str, entity_id: str, data: Any, tags: list[str] | None, authorize: Callable[[str], str]
) -> dict:
    require_id(entity_id)
    if entity_id in registry.ids(kind):
        raise protocol.BridgeError("conflict", f"A {kind} named '{entity_id}' already exists; use 'update'")
    stored, open_slots = _definition(registry, kind, entity_id, data, authorize)
    result = registry.create_entity(kind, entity_id, stored, _tags(tags))
    if open_slots:
        result["open_resource_slots"] = open_slots
    return result


def update(
    registry: Registry,
    kind: str,
    entity_id: str,
    data: Any,
    tags: list[str] | None,
    expected_version: int | None,
    authorize: Callable[[str], str],
) -> dict:
    current = registry.get(kind, entity_id)  # fail before copying files for something that is not there
    if data is None:
        data, stored = None, current["data"]
        if tags is None:
            raise protocol.InvalidArgumentsError("Give 'data' with the complete new definition, or new 'tags'")
    else:
        data, kept = _as_read(registry, kind, data, current["data"])
        stored, _ = _definition(registry, kind, entity_id, data, authorize)
        if kept is not None:
            stored["files"] = kept
    return registry.add_version(kind, entity_id, stored, expected_version=expected_version, tags=_tags(tags))


def _as_read(registry: Registry, kind: str, data: Any, current: dict) -> tuple[Any, list[dict] | None]:
    """A resource is read with a list of its stored files. The same list in an update keeps them."""
    if kind != "resource" or not isinstance(data, dict) or not isinstance(data.get("files"), list):
        return data, None
    if data["files"] != current.get("files", []):
        raise protocol.InvalidArgumentsError(
            "'files' is a list only when it is unchanged from 'get'; to replace files give {role: absolute path}"
        )
    rest = {key: value for key, value in data.items() if key != "files"}
    if data["files"]:
        rest["files"] = {entry["role"]: str(registry.path(entry["path"])) for entry in data["files"]}
    return rest, data["files"]


def fork(registry: Registry, kind: str, entity_id: str, data: Any, version: int | None) -> dict:
    """Copy one version under a new ID, to change without affecting its users."""
    if kind == "resource":
        raise protocol.InvalidArgumentsError("Resources are not forked; create a new one from its file")
    new_id = data.get("id") if isinstance(data, dict) else None
    source = registry.get(kind, entity_id, version)
    result = registry.create_entity(kind, require_id(new_id, "data.id"), source["data"], source["tags"])
    return {**result, "forked_from": f"{entity_id}@{source['version']}"}


def delete(registry: Registry, kind: str, entity_id: str) -> dict:
    result = registry.delete(kind, entity_id)
    if kind == "resource":
        # Nothing names it and no run used it, so its managed copies have no remaining reader.
        shutil.rmtree(registry.path(f"resources/{require_id(entity_id)}"), ignore_errors=True)
    return result


@cache
def example_names() -> tuple[str, ...]:
    return tuple(sorted(path.stem for path in EXAMPLES.glob("*.json")))


def example(name: str | None, kind: str | None) -> dict:
    """A runnable set of definitions, in the order to create them; or the schema of one kind."""
    if name is None:
        result: dict[str, Any] = {
            "examples": {
                item: json.loads((EXAMPLES / f"{item}.json").read_text(encoding="utf-8"))["description"]
                for item in example_names()
            }
        }
        if kind:
            result["schema"] = schemas.SCHEMAS[kind]
        else:
            result["hint"] = "Pass 'id' for an example's definitions, or 'kind' for its JSON schema"
        return result
    if name not in example_names():
        raise protocol.MissingResourceError(f"No such example. Choose from: {', '.join(example_names())}")
    loaded: dict[str, Any] = json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
    return loaded


def sheet_cells(registry: Registry, ids: list[str]) -> list[dict]:
    """What a contact sheet shows for each resource: its images, or a preview of its material."""
    cells: list[dict] = []
    for resource_id in ids:
        record = registry.get("resource", resource_id)
        data, label = record["data"], f"{resource_id}@{record['version']}"
        if problems := resources.check_files(registry, data):
            raise protocol.InvalidArgumentsError(f"Resource {label} has {problems[0]['problem']} files; run 'verify'")
        files = {entry["role"]: str(registry.root / entry["path"]) for entry in data["files"]}
        if data["kind"] == "material":
            spec: dict[str, Any] = {"tag": label, "name": resource_id}
            if files.get("file", "").lower().endswith(".blend"):
                spec.update(blend=files["file"], datablock=data["datablock"])
            else:
                spec.update(maps=files, options=data.get("data", {}).get("maps", {}))
                if "color" in data:
                    spec["color"] = data["color"]
                spec["surface"] = {k: v for k, v in data.get("data", {}).items() if k in resources.SURFACE}
            cells.append({"label": label, "material": spec})
            continue
        for role, path in files.items():
            if path.lower().endswith(resources.IMAGES):
                cells.append({"label": f"{label} {role}", "image": path})
    return cells
