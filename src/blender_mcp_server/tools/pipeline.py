"""Persistent asset projects: definitions, resources, durable build runs and the assets they make.

The work itself is in `blender_mcp_server.pipeline.api`, which the Blender panel's service shares.
"""

import asyncio
import json
import time
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server import acquire
from blender_mcp_server.app import get_connection, headless_executor, mcp
from blender_mcp_server.pipeline import api, library, resources, search
from blender_mcp_server.pipeline.api import require as _require
from blender_mcp_server.pipeline.runner import MANAGER, MAX_BATCH
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import protocol

Kind = Literal["profile", "resource", "template", "asset", "generator"]
MAX_PAGE = 100
MAX_IMPORT_BYTES = 16 * 1024 * 1024
Limit = Annotated[int, Field(ge=1, le=MAX_PAGE)]
Offset = Annotated[int, Field(ge=0)]


def _host(ctx: Context) -> api.Host:
    return api.Host(get_connection(ctx).policy, lambda command: headless_executor(ctx, command), _require_groups)


def _open(ctx: Context, project: str, command: str, *, create: str | None = None) -> tuple[Registry, "api.Authorize"]:
    return api.open_project(_host(ctx), project, command, create=create)


def _project_file(registry: Registry, authorize: "api.Authorize", raw: str) -> Path:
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
        "profiles, generators, templates and assets. 'examples' shows runnable definitions and, with 'kind', the JSON "
        "schema. 'data' is the whole definition; 'version' reads one, or guards 'update'. 'search' finds what exists "
        "by 'query' and filters in 'data' (material, uses, accepts_clip, status, max_triangles...). 'find' searches "
        "licensed HDRI, PBR and model providers; 'acquire' downloads one into a resource when policy allows the "
        "network."
    ),
)
async def pipeline_library(
    ctx: Context,
    project: str,
    action: Literal[
        "list",
        "search",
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
    reading = action in ("list", "search", "get", "verify", "impact", "find")
    registry, authorize = _open(ctx, project, "pipeline.read" if reading else "pipeline.write")
    if action in ("find", "acquire"):
        return await _acquire(ctx, registry, authorize, action, id, data, query, limit)
    if action == "search":
        filters = {**(data or {}), **({"kinds": [kind]} if kind else {}), **({"tags": tags} if tags else {})}
        return await search.search(registry, query, filters, limit, offset)
    if action == "verify":
        return resources.verify(registry, [id] if id else None)
    if action == "impact":
        return resources.impact(registry, _require(id, "id", action))
    if action == "contact_sheet":
        ids = [id] if id else registry.tagged("resource", tags) if tags else registry.ids("resource")
        return await api.contact_sheet(_host(ctx), registry, library.sheet_cells(registry, ids))
    return api.define(registry, authorize, action, kind, id, data, tags, version, query, limit, offset)


_FIND_KEYS = ("provider", "asset_type", "manifest")
_ACQUIRE_KEYS = ("provider", "asset", "resolution", "format", "accept_license", "manifest")


async def _acquire(
    ctx: Context,
    registry: Registry,
    authorize: "api.Authorize",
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


@mcp.tool(
    name="blender_pipeline_run",
    description=(
        "Build assets from their templates in headless Blender. 'plan' is a dry run; 'start' takes 'asset' or "
        "'assets' and returns at once, so poll 'status'. 'approve' answers a waiting checkpoint with 'data' "
        "{approved, reviewer, kind, notes}. 'stale' and 'rebuild' follow changed inputs; 'data' {representations} "
        "starts only those."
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
    host = _host(ctx)
    if action == "plan":
        return await api.dry_run(host, registry, _require(asset, "asset", action))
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
        return await api.stale(host, registry, asset, limit, offset)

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
        return await api.rebuild(host, registry, assets or ([asset] if asset else api.own_assets(registry)), executor)
    wanted = assets or [_require(asset, "asset", action)]
    keys = (data or {}).get("representations")
    return api.start(host, registry, wanted, executor, dict.fromkeys(wanted, keys) if keys else None)


@mcp.tool(
    name="blender_pipeline_asset",
    description=(
        "What a built asset is and was. Files by role ('representations', 'represent'); saved revisions ('snapshot', "
        "'history', 'diff', 'branch', 'restore'); named parts ('regions'); reviews with findings and bounded fixes "
        "('review_start', 'review_update', 'review_correct', 'review_check'); variants ('explore', 'variant_sheet', "
        "'judge', 'promote'); a profile inferred from assets ('style'); 'measure'; a game engine import "
        "('engine_check'); disk use ('usage', 'prune'). A wrong 'data' key is answered with the valid ones."
    ),
)
async def pipeline_asset(
    ctx: Context,
    project: str,
    action: Literal[
        "representations",
        "represent",
        "snapshot",
        "history",
        "diff",
        "branch",
        "restore",
        "regions",
        "measure",
        "style",
        "review_start",
        "review",
        "review_update",
        "review_correct",
        "review_check",
        "explore",
        "variants",
        "variant_sheet",
        "judge",
        "promote",
        "engine_check",
        "evidence",
        "usage",
        "prune",
    ] = "representations",
    asset: str | None = None,
    record: str | None = None,
    data: dict[str, Any] | None = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> dict[str, Any]:
    registry, authorize = _open(ctx, project, api.command_for(action))
    return await api.asset_action(_host(ctx), registry, authorize, action, asset, record, data, limit, offset)


def _require_groups(plan: dict) -> None:
    """A build reaches other groups' actions, so the allowed groups apply to each step, as in batches."""
    for step in plan["steps"]:
        if step["type"] == "recipe":
            mcp.exposure.require_allowed_group("recipes", f"Pipeline step {step['id']}")
        elif step["type"] == "command":
            mcp.exposure.require_command_group(step["command"], f"Pipeline step {step['id']}")
