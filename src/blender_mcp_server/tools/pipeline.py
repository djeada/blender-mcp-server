"""Persistent asset projects: definitions, resources and durable build runs."""

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server import acquire
from blender_mcp_server.app import get_connection, headless_executor, mcp
from blender_mcp_server.headless import PIPELINE_STEP
from blender_mcp_server.pipeline import compiler, library, resources
from blender_mcp_server.pipeline.runner import MANAGER, MAX_BATCH, reproducibility
from blender_mcp_server.pipeline.store import KINDS, Registry
from blender_mcp_server.shared import protocol

Kind = Literal["profile", "resource", "template", "asset"]
MAX_PAGE = 100
MAX_IMPORT_BYTES = 16 * 1024 * 1024
Limit = Annotated[int, Field(ge=1, le=MAX_PAGE)]
Offset = Annotated[int, Field(ge=0)]
Authorize = Callable[[str], str]


def _open(ctx: Context, project: str, command: str, *, create: str | None = None) -> tuple[Registry, Authorize]:
    """Check permission and the project path, then open its registry."""
    configured = get_connection(ctx).policy
    configured.require_command(command)
    if not Path(project).is_absolute():
        raise protocol.InvalidArgumentsError("'project' must be the absolute path of the project directory")
    authorize = resources.authorizer(configured)
    root = authorize(project)
    registry = Registry.create(root, create or None) if create is not None else Registry(root)
    return registry, authorize


def _require(value: Any, name: str, action: str) -> Any:
    if value is None:
        raise protocol.InvalidArgumentsError(f"Action '{action}' needs '{name}'")
    return value


def _project_file(registry: Registry, authorize: Authorize, raw: str) -> Path:
    """A relative path stays inside the project; an absolute one must be allowed by policy."""
    return Path(authorize(raw)) if Path(raw).is_absolute() else registry.path(raw)


@mcp.tool(
    name="blender_pipeline_project",
    description=(
        "Asset projects: a directory with a persistent registry of resources, templates, assets and build runs, "
        "reusable in later sessions. Create one with 'init', then see blender_pipeline_library. 'export' and "
        "'import' move definitions as JSON."
    ),
)
async def pipeline_project(
    ctx: Context,
    project: str,
    action: Literal["info", "init", "backup", "export", "import"] = "info",
    name: str | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    if action == "init":
        registry, _ = _open(ctx, project, "pipeline.write", create=name or "")
        return registry.info()
    registry, authorize = _open(ctx, project, "pipeline.read" if action == "info" else "pipeline.write")
    if action == "info":
        MANAGER.reconcile(registry)
        return registry.info()
    if action == "backup":
        return registry.backup()
    if action == "export":
        target = _project_file(
            registry, authorize, path or f"exports/definitions-{time.strftime('%Y%m%d-%H%M%S')}.json"
        )
        if target.suffix != ".json" or target.exists():
            raise protocol.InvalidArgumentsError("'path' must name a new .json file")
        target.parent.mkdir(parents=True, exist_ok=True)
        document = registry.export()
        target.write_text(json.dumps(document, indent=2), encoding="utf-8")
        return {"path": str(target), "entities": len(document["entities"])}
    source = _project_file(registry, authorize, _require(path, "path", action))
    if not source.is_file() or source.stat().st_size > MAX_IMPORT_BYTES:
        raise protocol.MissingResourceError("No export file there, or it is too large")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except ValueError:
        raise protocol.InvalidArgumentsError("The file is not valid JSON") from None
    result = registry.import_definitions(document)
    broken = [item["id"] for item in resources.verify(registry)["resources"] if item["status"] == "broken"]
    if broken:
        result["resources_without_files"] = broken[:20]
    return result


@mcp.tool(
    name="blender_pipeline_library",
    description=(
        "Versioned definitions of an asset project: resources (textures, materials, meshes), art-direction "
        "profiles, templates and assets. 'examples' shows runnable definitions and, with 'kind', the JSON schema. "
        "'data' is the whole definition; 'version' reads one, or guards 'update'. 'find' searches licensed HDRI, PBR "
        "and model providers; 'acquire' downloads one into a resource when policy allows the network."
    ),
)
async def pipeline_library(
    ctx: Context,
    project: str,
    action: Literal[
        "list",
        "get",
        "create",
        "update",
        "fork",
        "archive",
        "restore",
        "delete",
        "verify",
        "impact",
        "contact_sheet",
        "examples",
        "find",
        "acquire",
    ] = "list",
    kind: Kind | None = None,
    id: str | None = None,
    data: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    version: Annotated[int | None, Field(ge=1)] = None,
    query: str | None = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> dict[str, Any]:
    if action == "examples":
        get_connection(ctx).policy.require_command("pipeline.read")
        return library.example(id, kind)
    reading = action in ("list", "get", "verify", "impact", "find")
    registry, authorize = _open(ctx, project, "pipeline.read" if reading else "pipeline.write")
    if action in ("find", "acquire"):
        return await _acquire(ctx, registry, authorize, action, id, data, query, limit)
    if action == "verify":
        return resources.verify(registry, [id] if id else None)
    if action == "impact":
        return resources.impact(registry, _require(id, "id", action))
    if action == "contact_sheet":
        return await _contact_sheet(ctx, registry, id, tags)
    if kind not in KINDS:
        raise protocol.InvalidArgumentsError(f"Action '{action}' needs 'kind': {', '.join(KINDS)}")
    if action == "list":
        return registry.search(kind, query=query, tag=tags[0] if tags else None, limit=limit, offset=offset)
    entity_id = _require(id, "id", action)
    if action == "get":
        return registry.get(kind, entity_id, version)
    if action == "create":
        return library.create(registry, kind, entity_id, _require(data, "data", action), tags, authorize)
    if action == "update":
        return library.update(registry, kind, entity_id, data, tags, version, authorize)
    if action == "fork":
        return library.fork(registry, kind, entity_id, data, version)
    if action == "delete":
        return library.delete(registry, kind, entity_id)
    return registry.archive(kind, entity_id, archived=action == "archive")


_FIND_KEYS = ("provider", "asset_type", "manifest")
_ACQUIRE_KEYS = ("provider", "asset", "resolution", "format", "accept_license", "manifest")


async def _acquire(
    ctx: Context,
    registry: Registry,
    authorize: Authorize,
    action: str,
    resource_id: str | None,
    data: dict[str, Any] | None,
    query: str | None,
    limit: int,
) -> dict[str, Any]:
    """Search provider catalogs, or download one asset into the project as a resource."""
    options = data or {}
    allowed = _FIND_KEYS if action == "find" else _ACQUIRE_KEYS
    if unknown := sorted(set(options) - set(allowed)):
        raise protocol.InvalidArgumentsError(
            f"Action '{action}' takes {', '.join(allowed)} in 'data', not '{unknown[0]}'"
        )
    configured = get_connection(ctx).policy
    provider = options.get("provider", "polyhaven")
    if action == "find":
        return await asyncio.to_thread(
            acquire.find,
            configured,
            authorize,
            provider=provider,
            query=query,
            asset_type=options.get("asset_type"),
            manifest=options.get("manifest"),
            limit=limit,
        )
    return await asyncio.to_thread(
        acquire.acquire,
        registry,
        authorize,
        configured,
        resource_id=_require(resource_id, "id", action),
        provider=provider,
        asset=_require(options.get("asset"), "data.asset", action),
        resolution=options.get("resolution", "1k"),
        fmt=options.get("format"),
        accept_license=options.get("accept_license"),
        manifest=options.get("manifest"),
    )


async def _contact_sheet(
    ctx: Context, registry: Registry, resource_id: str | None, tags: list[str] | None
) -> dict[str, Any]:
    executor = await headless_executor(ctx, "pipeline.run")
    if resource_id:
        ids = [resource_id]
    else:
        ids = registry.tagged("resource", tags) if tags else registry.ids("resource")
    cells = library.sheet_cells(registry, ids)
    if not cells:
        raise protocol.InvalidArgumentsError("No resource there has an image or a material to show")
    output = registry.path(f"reviews/sheet-{time.strftime('%Y%m%d-%H%M%S')}.png")
    output.parent.mkdir(exist_ok=True)
    outcome = await executor.execute_command(
        PIPELINE_STEP,
        {"operations": [{"contact_sheet": {"cells": cells, "output": str(output)}}], "start_empty": True},
        factory_startup=True,
    )
    sheet: dict[str, Any] = outcome["results"][0]
    if len(cells) > len(sheet["legend"]):
        sheet["omitted"] = len(cells) - len(sheet["legend"])
    return sheet


def _plan_summary(plan: dict) -> dict[str, Any]:
    return {
        "plan_hash": plan["hash"],
        "template": plan["template"],
        "profile": plan["profile"],
        "parameters": plan["parameters"],
        "resources": {slot: f"{item['id']}@{item['version']}" for slot, item in plan["resources"].items()},
        "overrides": plan["overrides"],
        "steps": [
            {
                "id": step["id"],
                "type": step["type"],
                **{key: step[key] for key in ("recipe", "command", "slot", "file", "prompt") if key in step},
            }
            for step in plan["steps"]
        ],
        "outputs": {name: item["file"] for name, item in plan["outputs"].items()},
        "reproducibility": reproducibility(plan),
    }


@mcp.tool(
    name="blender_pipeline_run",
    description=(
        "Build assets from their templates in headless Blender. 'plan' is a dry run; 'start' takes 'asset' or "
        "'assets' and returns at once, so poll 'status'. 'approve' answers a waiting checkpoint with 'data' "
        "{approved, reviewer, kind, notes}. 'stale' and 'rebuild' follow changed inputs."
    ),
)
async def pipeline_run(
    ctx: Context,
    project: str,
    action: Literal[
        "plan", "start", "status", "list", "approve", "resume", "cancel", "events", "stale", "rebuild"
    ] = "list",
    asset: str | None = None,
    assets: Annotated[list[str] | None, Field(max_length=MAX_BATCH)] = None,
    run: str | None = None,
    step: str | None = None,
    data: dict[str, Any] | None = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> dict[str, Any]:
    reading = action in ("plan", "status", "list", "events", "stale")
    registry, authorize = _open(ctx, project, "pipeline.read" if reading else "pipeline.run")
    if action == "plan":
        plan, version = compiler.compile_asset(registry, _require(asset, "asset", action))
        summary = {"asset": asset, "asset_version": version, **_plan_summary(plan)}
        try:
            MANAGER.authorize_plan(registry, plan, await headless_executor(ctx, "pipeline.run"))
            summary["allowed"] = True
        except (PermissionError, protocol.BridgeError) as exc:
            summary.update(allowed=False, reason=str(exc))
        return summary
    if action == "status":
        return MANAGER.status(registry, _require(run, "run", action), step)
    if action == "list":
        return MANAGER.list_runs(registry, asset, limit, offset)
    if action == "events":
        return registry.events(run_id=run, limit=limit, offset=offset)
    if action == "cancel":
        run_id = _require(run, "run", action)
        await MANAGER.cancel(registry, run_id)
        return MANAGER.status(registry, run_id)
    if action == "stale":
        return await _stale(ctx, registry, asset, limit, offset)

    executor = await headless_executor(ctx, "pipeline.run")
    if action in ("approve", "resume"):
        run_id = _require(run, "run", action)
        _require_groups(MANAGER.plan(registry, run_id))
        if action == "approve":
            MANAGER.approve(registry, run_id, data, executor, authorize)
        else:
            MANAGER.resume(registry, run_id, executor)
        return MANAGER.status(registry, run_id)
    if action == "rebuild":
        wanted = assets or ([asset] if asset else registry.ids("asset"))
        blender = await MANAGER.blender_version(executor)
        reports = [MANAGER.staleness(registry, item, blender) for item in wanted]
        building = [item["asset"] for item in reports if MANAGER.open_run(registry, item["asset"])]
        outdated = [
            item["asset"] for item in reports if item["state"] in ("stale", "damaged") and item["asset"] not in building
        ]
        blocked = [item for item in reports if item["state"] == "blocked"]
        result = _start(registry, outdated[:MAX_BATCH], executor) if outdated else {"runs": []}
        if len(outdated) > MAX_BATCH:
            result["remaining"] = len(outdated) - MAX_BATCH
        if building:
            result["already_building"] = building[:10]
        if blocked:
            result["blocked"] = blocked[:10]
        return result
    wanted = assets or [_require(asset, "asset", action)]
    return _start(registry, wanted, executor)


def _require_groups(plan: dict) -> None:
    """A build reaches other groups' actions, so the allowed groups apply to each step, as in batches."""
    for step in plan["steps"]:
        if step["type"] == "recipe":
            mcp.exposure.require_allowed_group("recipes", f"Pipeline step {step['id']}")
        elif step["type"] == "command":
            mcp.exposure.require_command_group(step["command"], f"Pipeline step {step['id']}")


def _start(registry: Registry, wanted: list[str], executor) -> dict[str, Any]:
    # Every asset must compile and be permitted before any run exists.
    plans = []
    for asset_id in dict.fromkeys(wanted):
        plan, version = compiler.compile_asset(registry, asset_id)
        _require_groups(plan)
        MANAGER.authorize_plan(registry, plan, executor)
        plans.append((asset_id, plan, version))
    started = []
    for asset_id, plan, version in plans:
        run_id = MANAGER.create(registry, asset_id, plan, version)
        MANAGER.launch(registry, run_id, executor)
        started.append({"asset": asset_id, "run": run_id, "steps": len(plan["steps"])})
    return {"runs": started}


async def _stale(ctx: Context, registry: Registry, asset: str | None, limit: int, offset: int) -> dict[str, Any]:
    try:
        blender = await MANAGER.blender_version(await headless_executor(ctx, "pipeline.run"))
    except (PermissionError, protocol.BridgeError):
        blender = None  # definitions and files can still be compared
    ids = [asset] if asset else registry.ids("asset")
    page = ids[offset : offset + limit]
    return {
        "assets": [MANAGER.staleness(registry, item, blender) for item in page],
        "blender_version_compared": blender is not None,
        "total": len(ids),
        "next_offset": offset + len(page) if offset + len(page) < len(ids) else None,
    }
