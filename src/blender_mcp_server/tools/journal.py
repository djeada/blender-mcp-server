"""MCP tools that read a project's journal of recipe runs and scripts, and replay it in headless Blender."""

import json
import os
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server import journal
from blender_mcp_server.app import get_connection, get_session, headless_executor, mcp
from blender_mcp_server.headless import PIPELINE_STEP
from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import policy, protocol

PAGE_BYTES = 60_000
NOT_RECORDED = [
    "edits made with typed tools (objects, materials, lights, cameras)",
    "imported assets and where they came from",
    "work done in Blender's own interface or through scripts outside this server",
]


async def _journal_file(ctx: Context, path: str | None) -> tuple[Path | None, str | None]:
    """The journal to use: the file the caller named, or the live project's."""
    connection = get_connection(ctx)
    if path is not None:
        named = journal.tidy(path)
        if connection.policy.output_roots is not None:
            policy.require_within(
                str(named), connection.policy.output_roots, "Journal is outside the policy's output_roots"
            )
        return named, None
    info = await connection.send_command("project.get_info", {})
    return journal.location(info, connection.policy, connection.port)


def _page(path: Path, offset: int, limit: int, kind: str | None) -> dict[str, Any]:
    """Entries from `offset`, stopping early when the page would pass PAGE_BYTES (the first one always fits)."""
    page = journal.read(path, offset, limit, kind)
    used = 0
    kept: list[Any] = []
    for entry in page["entries"]:
        used += len(json.dumps(entry))
        if kept and used > PAGE_BYTES:
            break
        kept.append(entry)
    if len(kept) < len(page["entries"]):
        page["entries"] = kept
        page["next_offset"] = offset + len(kept)
    return page


@mcp.tool(
    name="blender_journal_get",
    description=(
        "Read the journal of this project: recipe runs (recipe, version, arguments, seed, result hashes), scripts run "
        "by path (SHA-256, arguments), renders and saves, in order. It is JSON Lines next to the saved .blend and "
        "nothing is written while the project is unsaved. format 'manifest' gives the reproducible subset without "
        "timings. Paged; kind filters; path reads another journal file."
    ),
)
async def journal_get(
    ctx: Context,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=200)] = 50,
    kind: Literal["recipe_run", "script", "render", "save", "open"] | None = None,
    format: Literal["entries", "manifest"] = "entries",  # noqa: A002 - the name the tool exposes
    path: str | None = None,
) -> dict[str, Any]:
    get_connection(ctx).policy.require_command("journal.read")
    where, reason = await _journal_file(ctx, path)
    answer: dict[str, Any] = {"journal": str(where) if where else None, "recorder": get_session(ctx).recorder.status()}
    if where is None:
        return {**answer, "reason": reason, "total": 0, "entries": []}
    page = _page(where, offset, limit, kind)
    if format == "manifest":
        page["entries"] = [journal.manifest_row(entry) for entry in page["entries"]]
        answer.update(schema=journal.MANIFEST_SCHEMA, not_recorded=NOT_RECORDED)
    return {**answer, **page}


def _unapproved_script(made: journal.Plan, config: policy.Policy, base: str | None) -> dict[str, Any] | None:
    """The first script the replay would run from a folder nobody approved. The add-on enforces the same rule, so this
    only names the entry before Blender is started."""
    roots = config.script_roots or ((os.path.dirname(os.path.realpath(base)),) if base else ())
    for row in made.rows:
        path = row.get("path")
        if row["kind"] != "script" or not path:
            continue
        name = os.path.basename(path)
        if not roots:
            reason = (
                f"{name} needs an approved folder, and replaying onto an empty file has none: set script_roots in "
                "the policy, or replay from a base .blend saved in the script's folder"
            )
        else:
            try:
                policy.require_within(path, roots, "")
            except PermissionError:
                reason = f"{name} is outside the approved script folders"
            else:
                continue
        return {"entry": row["n"], "code": "refused", "reason": f"{reason}. Nothing was run"}
    return None


def _name(row: dict) -> str:
    """What an entry ran: a recipe, the file name of a script, or inline code."""
    return row.get("recipe") or os.path.basename(row.get("path") or "") or "inline code"


def _stopped(entry: dict | None, code: str, reason: str) -> dict[str, Any]:
    stop: dict[str, Any] = {"code": code, "reason": reason}
    if entry is not None:
        stop["entry"] = entry["n"]
    return stop


@mcp.tool(
    name="blender_journal_replay",
    description=(
        "Rebuild a scene from the journal in a separate headless Blender: re-runs its recipe runs and scripts in "
        "order, from an empty file or from a base .blend, up to entry 'until'. Runs only what the journal names, "
        "with the same recipe version and script hash, and stops at the first entry that fails or returns other "
        "result hashes than the original. Renders and saves are not repeated. An inline script has only a hash in the "
        "journal and blocks the replay at its entry: name entries that changed nothing in skip. dry_run lists what "
        "would run. save_to writes the rebuilt scene. A real run needs the headless transport; a dry run does not."
    ),
)
async def journal_replay(
    ctx: Context,
    until: Annotated[int | None, Field(ge=1)] = None,
    skip: Annotated[list[int] | None, Field(max_length=200)] = None,
    base: str | None = None,
    save_to: str | None = None,
    dry_run: bool = False,
    path: str | None = None,
    timeout_seconds: Annotated[int | None, Field(ge=1)] = None,
) -> dict[str, Any]:
    connection = get_connection(ctx)
    connection.policy.require_command("journal.replay")
    where, reason = await _journal_file(ctx, path)
    if where is None:
        raise protocol.InvalidArgumentsError(f"There is no journal to replay: {reason}")
    stream, state = journal.entries(where)
    items = list(stream)
    if not items:
        raise protocol.InvalidArgumentsError(f"The journal {where.name} has no entries")
    # A dry run only plans, so it does not need the headless transport; it says whether a real run could start.
    executor = None if dry_run else await headless_executor(ctx, "journal.replay")
    config = connection.policy if executor is None else executor.policy
    made = journal.plan(
        items, until, find_recipe=get_recipe, inline_allowed=config.allow_inline_code, skip=tuple(skip or ())
    )
    answer: dict[str, Any] = {
        "journal": str(where),
        "entries": len(items),
        "until": until,
        "base": base,
        "dry_run": dry_run,
        "operations": len(made.operations),
        "skipped": made.skipped,
    }
    if state["invalid"]:
        answer["invalid_lines"] = state["invalid"]
    if made.refused is not None:
        stop = {
            "entry": made.refused["entry"],
            "code": "refused",
            "reason": f"{made.refused['reason']}. Nothing was run",
        }
        return {**answer, "ran": [], "stopped": stop, "complete": False}
    if (unapproved := _unapproved_script(made, config, base)) is not None:
        return {**answer, "ran": [], "stopped": unapproved, "complete": False}
    if dry_run:
        rows = [{"entry": row["n"], "kind": row["kind"], "recipe": _name(row)} for row in made.rows]
        return {
            **answer,
            "would_run": rows,
            "can_run": "headless" in config.transports,
            "stopped": None,
            "complete": True,
        }
    if not made.operations:
        return {**answer, "ran": [], "stopped": None, "complete": True}
    params: dict[str, Any] = {"operations": made.operations, "start_empty": base is None, "report_failure": True}
    if save_to:
        params["save_to"] = save_to
    assert executor is not None  # only a dry run goes without one, and it returned above
    outcome = await executor.execute_command(
        PIPELINE_STEP, params, blend_file=base, factory_startup=True, timeout_seconds=timeout_seconds
    )
    ran = []
    for row, digest in zip(made.rows, outcome["results"], strict=False):
        item: dict[str, Any] = {
            "entry": row["n"],
            "kind": row["kind"],
            "name": _name(row),
        }
        if row.get("hashes"):
            item["hashes"] = digest.get("hashes", {})
            item["match"] = digest.get("hashes", {}) == row["hashes"]
        ran.append(item)
    stopped = None
    if failure := outcome.get("failed"):
        row = made.rows[failure["operation"]]
        stopped = _stopped(row, failure["code"], failure["error"])
    return {
        **answer,
        "ran": ran,
        "stopped": stopped,
        "complete": stopped is None,
        "saved": save_to if stopped is None and save_to else None,
        "blender": outcome.get("blender_version"),
    }
