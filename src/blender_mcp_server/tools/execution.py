"""MCP tools for execution."""

import json
import logging
import time
from typing import Annotated, Any

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server import journal
from blender_mcp_server.app import (
    Transport,
    bridge,
    get_connection,
    get_session,
    mcp,
    page_limit,
    script_result,
)
from blender_mcp_server.shared import protocol

logger = logging.getLogger(__name__)


async def _python(
    ctx: Context,
    code: str | None,
    script_path: str | None,
    args: dict | None,
    timeout_seconds: int | None,
    transport: Transport,
    blend_file: str | None,
    factory_startup: bool | None,
    max_memory_mb: int | None,
    *,
    background: bool,
    progress: bool = False,
) -> dict[str, Any]:
    began = time.monotonic()
    outcome: dict | None = None
    try:
        outcome = await script_result(
            ctx,
            code=code,
            script_path=script_path,
            args=args,
            timeout_seconds=timeout_seconds,
            transport=transport,
            blend_file=blend_file,
            factory_startup=factory_startup,
            background=background,
            max_memory_mb=max_memory_mb,
            progress=progress,
        )
    except protocol.BridgeError as exc:
        if exc.code not in journal.NOTHING_RAN:
            outcome = {"error": str(exc)}
        raise
    finally:
        if transport == "bridge" and outcome is not None:
            entry = journal.script_entry(
                code=code,
                script_path=script_path,
                arguments=args,
                result=outcome.get("result"),
                seconds=time.monotonic() - began,
                status="failed" if outcome.get("error") else "started" if background else "ok",
                error=outcome.get("error"),
                job_id=outcome.get("job_id"),
            )
            await get_session(ctx).recorder.record(entry)
    return outcome


@mcp.tool(
    name="blender_python_exec",
    description=(
        "Run inline code or a .py script_path with bpy, mathutils and args. Set __result__ to return JSON. "
        "Includes stdout, stderr and duration. Use transport='headless' for a separate process with an optional "
        "max_memory_mb limit, or blender_python_exec_async for long jobs."
    ),
)
async def python_exec(
    ctx: Context,
    code: str | None = None,
    script_path: str | None = None,
    args: dict | None = None,
    timeout_seconds: int | None = None,
    transport: Transport = "bridge",
    blend_file: str | None = None,
    factory_startup: bool | None = None,
    max_memory_mb: int | None = None,
) -> dict[str, Any]:
    return await _python(
        ctx,
        code,
        script_path,
        args,
        timeout_seconds,
        transport,
        blend_file,
        factory_startup,
        max_memory_mb,
        background=False,
    )


@mcp.tool(
    name="blender_python_exec_async",
    description=(
        "Run Python and return a job_id for blender_job_status or blender_job_cancel. Live jobs occupy Blender's "
        "main thread. Headless jobs accept max_memory_mb and progress=true to supply args._progress_file "
        "(append JSON lines) and args._cancel_file (stop when present)."
    ),
)
async def python_exec_async(
    ctx: Context,
    code: str | None = None,
    script_path: str | None = None,
    args: dict | None = None,
    timeout_seconds: int | None = None,
    transport: Transport = "bridge",
    blend_file: str | None = None,
    factory_startup: bool | None = None,
    max_memory_mb: int | None = None,
    progress: bool = False,
) -> dict[str, Any]:
    return await _python(
        ctx,
        code,
        script_path,
        args,
        timeout_seconds,
        transport,
        blend_file,
        factory_startup,
        max_memory_mb,
        background=True,
        progress=progress,
    )


@mcp.tool(
    name="blender_job_status",
    description=(
        "Poll a job for status, timestamps, result, logs, errors and any progress. "
        "Terminal states are succeeded, failed and cancelled."
    ),
)
async def job_status(ctx: Context, job_id: str) -> str:
    if job_id.startswith("headless-job-"):
        config = get_connection(ctx).policy
        config.require_transport("headless")
        config.require_command("job.status")
        return json.dumps(get_session(ctx).headless_jobs.get_status(job_id), indent=2)
    return await bridge(ctx, "job.status", job_id=job_id)


@mcp.tool(
    name="blender_job_cancel",
    description=("Request cancellation of a queued or running job. Poll blender_job_status for the final outcome."),
)
async def job_cancel(ctx: Context, job_id: str) -> str:
    if job_id.startswith("headless-job-"):
        config = get_connection(ctx).policy
        config.require_transport("headless")
        config.require_command("job.cancel")
        return json.dumps(await get_session(ctx).headless_jobs.cancel(job_id), indent=2)
    return await bridge(ctx, "job.cancel", job_id=job_id)


@mcp.tool(
    name="blender_job_list",
    description="List known async Blender jobs with their IDs, statuses, and creation timestamps.",
)
async def job_list(
    ctx: Context,
    limit: Annotated[int | None, Field(ge=1)] = None,
    offset: Annotated[int | None, Field(ge=0)] = None,
) -> str:
    connection = get_connection(ctx)
    connection.policy.require_command("job.list")
    headless = "headless" in connection.policy.transports
    jobs = get_session(ctx).headless_jobs.list_jobs()["jobs"] if headless else []
    if "bridge" in connection.policy.transports:
        try:
            bridge_result = await connection.send_command("job.list")
            jobs = bridge_result.get("jobs", []) + jobs
        except Exception as exc:
            if not headless:
                raise
            logger.info("Bridge job list unavailable: %s", exc)
    limit = page_limit(limit)
    if limit is None and offset is None:
        return json.dumps({"jobs": jobs}, indent=2)
    # Newest first, so the first page holds the jobs a client is most likely polling.
    jobs = sorted(jobs, key=lambda job: (-(job.get("created_at") or 0), job["job_id"]))
    start = offset or 0
    page = jobs[start:] if limit is None else jobs[start : start + limit]
    end = start + len(page)
    return json.dumps(
        {"jobs": page, "total": len(jobs), "offset": start, "next_offset": end if end < len(jobs) else None},
        indent=2,
    )
