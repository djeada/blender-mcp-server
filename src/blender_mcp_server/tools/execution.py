"""MCP tools for execution."""

import json
import logging
import time
from typing import Annotated

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server import journal
from blender_mcp_server.app import (
    HEADLESS_JOB_MANAGER,
    Transport,
    bridge,
    get_connection,
    headless_executor,
    mcp,
    page_limit,
)
from blender_mcp_server.headless import validate_source
from blender_mcp_server.shared import protocol

logger = logging.getLogger(__name__)


async def _journal_script(
    ctx: Context,
    code: str | None,
    script_path: str | None,
    args: dict | None,
    began: float,
    text: str | None,
    error: str | None,
) -> None:
    """Write down a script run in the live session. Starting a job is `started`; a script that stopped on an error
    may have changed the scene."""
    outcome: dict = {}
    if text is not None:
        try:
            parsed = json.loads(text)
            outcome = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            outcome = {}
    status = "failed" if error or outcome.get("error") else "started" if "job_id" in outcome else "ok"
    entry = journal.script_entry(
        code=code,
        script_path=script_path,
        arguments=args,
        result=outcome.get("result"),
        seconds=time.monotonic() - began,
        status=status,
        error=error or outcome.get("error"),
        job_id=outcome.get("job_id"),
    )
    await journal.record(get_connection(ctx), entry)


@mcp.tool(
    name="blender_python_exec",
    description=(
        "Execute a Python script in Blender's context synchronously. "
        "Provide either 'code' (inline Python string) or 'script_path' (path to a .py file), not both. "
        "The script has access to 'bpy', 'mathutils', and an 'args' dict with your supplied arguments. "
        "Set '__result__' in the script to return a JSON-serializable value. "
        "Returns the result, captured stdout/stderr, and execution duration. "
        "Use transport='bridge' for the live Blender add-on session, or transport='headless' to run the script "
        "in a separate `blender -b` process (max_memory_mb caps its memory). For long-running tasks like baking, use blender_python_exec_async."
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
) -> str:
    if transport == "headless":
        result = await (await headless_executor(ctx, "python.execute")).execute(
            code=code,
            script_path=script_path,
            args=args,
            timeout_seconds=timeout_seconds,
            blend_file=blend_file,
            factory_startup=factory_startup,
            max_memory_mb=max_memory_mb,
        )
        return json.dumps(result, indent=2)
    began = time.monotonic()
    try:
        text = await bridge(
            ctx,
            "python.execute",
            code=code,
            script_path=script_path,
            args=args,
            timeout_seconds=timeout_seconds,
        )
    except protocol.BridgeError as exc:
        if exc.code not in {"invalid_arguments", "permission_denied", "not_found", "queue_timeout", "busy"}:
            await _journal_script(ctx, code, script_path, args, began, None, str(exc))
        raise
    await _journal_script(ctx, code, script_path, args, began, text, None)
    return text


@mcp.tool(
    name="blender_python_exec_async",
    description=(
        "Start a long-running Python script in Blender asynchronously. "
        "Same parameters as blender_python_exec. Returns a job_id immediately. "
        "Use blender_job_status to poll for completion, and blender_job_cancel to abort. "
        "The script can check '__cancel_event__.is_set()' to detect cancellation. "
        "Ideal for fluid baking, rigid body simulation, or heavy scene generation. "
        "Note: bridge jobs run on Blender's main thread, so the Blender UI is busy while they run. "
        "Use transport='headless' to run the job in a separate background Blender process instead."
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
) -> str:
    if transport == "headless":
        validate_source(code, script_path)
        job_id = await HEADLESS_JOB_MANAGER.create_job(
            await headless_executor(ctx, "python.execute_async"),
            code=code,
            script_path=script_path,
            args=args,
            timeout_seconds=timeout_seconds,
            blend_file=blend_file,
            factory_startup=factory_startup,
        )
        return json.dumps({"job_id": job_id}, indent=2)
    began = time.monotonic()
    text = await bridge(
        ctx,
        "python.execute_async",
        code=code,
        script_path=script_path,
        args=args,
        timeout_seconds=timeout_seconds,
    )
    await _journal_script(ctx, code, script_path, args, began, text, None)
    return text


@mcp.tool(
    name="blender_job_status",
    description=(
        "Get the status of an async Blender job. Returns job_id, status "
        "(queued/running/succeeded/failed/cancelled), timestamps, result, stdout, stderr, and error. "
        "Poll this after starting a job with blender_python_exec_async."
    ),
)
async def job_status(ctx: Context, job_id: str) -> str:
    if job_id.startswith("headless-job-"):
        config = get_connection(ctx).policy
        config.require_transport("headless")
        config.require_command("job.status")
        return json.dumps(HEADLESS_JOB_MANAGER.get_status(job_id), indent=2)
    return await bridge(ctx, "job.status", job_id=job_id)


@mcp.tool(
    name="blender_job_cancel",
    description=(
        "Cancel a running or queued async Blender job. "
        "The job's __cancel_event__ is set; scripts that check it will stop gracefully."
    ),
)
async def job_cancel(ctx: Context, job_id: str) -> str:
    if job_id.startswith("headless-job-"):
        config = get_connection(ctx).policy
        config.require_transport("headless")
        config.require_command("job.cancel")
        return json.dumps(await HEADLESS_JOB_MANAGER.cancel(job_id), indent=2)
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
    jobs = HEADLESS_JOB_MANAGER.list_jobs()["jobs"] if headless else []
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
