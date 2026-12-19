"""List, inspect and run reviewed recipes by ID."""

import time
from functools import partial
from typing import Annotated, Any

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server import journal
from blender_mcp_server.app import (
    Transport,
    get_connection,
    get_session,
    mcp,
    script_result,
)
from blender_mcp_server.recipes import RECIPE_PATH, Recipe, catalog, get_recipe
from blender_mcp_server.search import rank
from blender_mcp_server.shared import protocol

MAX_RECIPE_RESULTS = 20


def _version(text: str) -> tuple[int, int]:
    major, minor = text.split(".")[:2]
    return int(major), int(minor)


def search_recipes(query: str, category: str | None = None) -> list[str]:
    documents = {
        recipe.id: [
            (5, f"{recipe.id.replace('-', ' ')} {recipe.title}"),
            (4, " ".join(recipe.tags)),
            (2, recipe.description),
        ]
        for recipe in catalog().values()
        if category in (None, recipe.category)
    }
    return [recipe_id for recipe_id, _ in rank(query, documents)]


@mcp.tool(
    name="blender_recipe_search",
    description=(
        "List reviewed ready-made scripts (recipes), optionally by task words, category or Blender version. Category "
        "'asset' lists starting assets. Returns IDs with one-line descriptions; use blender_recipe_get for "
        "arguments."
    ),
)
async def recipe_search(
    query: str | None = None,
    category: str | None = None,
    blender_version: Annotated[str | None, Field(pattern=r"^\d+\.\d+(\.\d+)?$")] = None,
    limit: Annotated[int, Field(ge=1, le=MAX_RECIPE_RESULTS)] = 8,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> dict[str, Any]:
    categories = sorted({recipe.category for recipe in catalog().values()})
    if category is not None and category not in categories:
        raise protocol.InvalidArgumentsError(f"Unknown category. Choose from: {', '.join(categories)}")
    if query is None:
        matches = [recipe.id for recipe in catalog().values() if category in (None, recipe.category)]
    else:
        matches = search_recipes(query, category)
    if blender_version is not None:
        matches = [key for key in matches if _version(get_recipe(key).blender_min) <= _version(blender_version)]
    page = matches[offset : offset + limit]
    return {
        "recipes": [
            {"id": recipe_id, "category": get_recipe(recipe_id).category, "summary": get_recipe(recipe_id).description}
            for recipe_id in page
        ],
        "categories": categories,
        "total": len(matches),
        "next_offset": offset + len(page) if offset + len(page) < len(matches) else None,
    }


@mcp.tool(
    name="blender_recipe_get",
    description="Describe one recipe: argument schema with defaults, result fields, side effects and an example.",
)
async def recipe_get(ctx: Context, recipe: str) -> dict[str, Any]:
    found = get_recipe(recipe)
    policy = get_connection(ctx).policy
    card: dict[str, Any] = {
        "id": found.id,
        "version": found.version,
        "title": found.title,
        "category": found.category,
        "description": found.description,
        "input_schema": found.input_schema,
        "result_fields": list(found.output_schema["required"]),
        "blender_min": found.blender_min,
        "side_effects": list(found.side_effects),
        "prerequisites": list(found.prerequisites),
        "example": found.examples[0],
    }
    if found.reports_progress:
        card["reports_progress"] = True
    if found.asset:
        card["asset"] = found.asset
    try:
        policy.require_command("python.execute")
        card["allowed_by_server_policy"] = True
    except PermissionError as exc:
        card.update(allowed_by_server_policy=False, reason=str(exc))
    if not policy.allow_inline_code:
        card["script_root_to_approve"] = str(RECIPE_PATH)
    return card


@mcp.tool(
    name="blender_recipe_run",
    description=(
        "Run a reviewed recipe with validated arguments and Python permissions. See blender_recipe_get first. "
        "background=true returns a job_id for blender_job_status. Headless runs accept max_memory_mb."
    ),
)
async def recipe_run(
    ctx: Context,
    recipe: str,
    arguments: dict[str, Any] | None = None,
    timeout_seconds: Annotated[int | None, Field(ge=1)] = None,
    transport: Transport = "bridge",
    blend_file: str | None = None,
    factory_startup: bool | None = None,
    background: bool = False,
    max_memory_mb: int | None = None,
) -> dict[str, Any]:
    found = get_recipe(recipe)
    values = found.arguments(arguments or {})
    began = time.monotonic()
    run = partial(
        script_result,
        ctx,
        transport=transport,
        background=background,
        args=values,
        timeout_seconds=timeout_seconds,
        blend_file=blend_file,
        factory_startup=factory_startup,
        max_memory_mb=max_memory_mb,
        progress=transport == "headless" and background and found.reports_progress,
    )
    try:
        if get_connection(ctx).policy.allow_inline_code:
            try:
                raw = await run(code=found.source())
            except protocol.BridgeError as exc:
                # A stricter live add-on can refuse inline code. Only a permission refusal is safe to retry.
                if transport != "bridge" or exc.code != "permission_denied":
                    raise
                raw = await run(script_path=str(found.path))
        else:
            raw = await run(script_path=str(found.path))
        outcome = _recipe_result(found, raw, background)
    except protocol.BridgeError as exc:
        if transport == "bridge":
            # Nothing ran for these; for any other failure the script may have changed the scene before it stopped.
            status = "rejected" if exc.code in journal.NOTHING_RAN else "failed"
            entry = journal.recipe_entry(found, values, seconds=time.monotonic() - began, status=status, error=str(exc))
            await get_session(ctx).recorder.record(entry)
        raise
    if transport == "bridge":
        started = "job_id" in outcome
        entry = journal.recipe_entry(
            found,
            values,
            result=outcome.get("result"),
            seconds=time.monotonic() - began,
            status="started" if started else "ok",
            job_id=outcome.get("job_id"),
        )
        await get_session(ctx).recorder.record(entry)
    return outcome


def _recipe_result(found: Recipe, outcome: dict, background: bool) -> dict[str, Any]:
    identity = {"recipe": found.id, "version": found.version}
    if background:
        return {**identity, "job_id": outcome["job_id"]}
    if outcome.get("error"):
        raise protocol.BridgeError(
            "execution_timeout" if outcome.get("timed_out") else "command_failed",
            f"Recipe {found.id} failed: {outcome['error']}. Check its prerequisites, and inspect the scene because "
            "earlier steps of the script may have taken effect.",
            command="python.execute",
        )
    value = outcome.get("result")
    # Reviewed recipes report rejected input as a result, apart from failures, which arrive as script errors.
    if isinstance(value, dict) and "resource_limit" in value:
        raise protocol.BridgeError(
            "resource_limit",
            f"Recipe {found.id} did not start: {str(value['recipe_error'])[:600]}",
            command="python.execute",
            details={"estimate": value["resource_limit"]},
        )
    if isinstance(value, dict) and "recipe_error" in value:
        raise protocol.InvalidArgumentsError(
            f"Recipe {found.id} rejected the request and changed nothing: {str(value['recipe_error'])[:500]}"
        )
    result = {**identity, "result": value}
    for stream in ("stdout", "stderr"):
        if outcome.get(stream):
            result[stream] = outcome[stream]
    return result
