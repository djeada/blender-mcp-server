"""The stdio server, connection lifecycle and versioned tool result handling."""

import json
import os
import shutil
from contextlib import asynccontextmanager
from importlib.metadata import version
from typing import Any, Literal

from mcp import types
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import ValidationError

from blender_mcp_server.capabilities import OUTPUT_TOOL, SUPPORT_TOOLS, TOOL_GROUPS, Exposure
from blender_mcp_server.connection import BlenderConnection
from blender_mcp_server.headless import HeadlessBlenderExecutor, HeadlessJobManager
from blender_mcp_server.journal import Recorder
from blender_mcp_server.pipeline.runner import MANAGER as PIPELINE_MANAGER
from blender_mcp_server.shared import protocol
from blender_mcp_server.wire import OutputStore, compact_result, compact_tool, lift_pictures

Transport = Literal["bridge", "headless"]


def reject_unknown_arguments(tool: str, schema: dict[str, Any], arguments: dict[str, Any]) -> None:
    """FastMCP drops extra arguments, so a misspelled name would silently run the tool with defaults."""
    valid = list(schema.get("properties", {}))
    unknown = sorted(set(arguments) - set(valid))
    if not unknown:
        return
    names = ", ".join(repr(name[:60]) for name in unknown[:5])
    message = f"{tool} has no parameter named {names}. Valid parameters: {', '.join(valid) or 'none'}. Nothing was run."
    if tool == "blender_recipe_run":
        message += " Put the recipe's own inputs inside 'arguments'."
    raise protocol.BridgeError(
        "invalid_arguments", message, command=tool, details={"unknown": unknown[:5], "valid": valid}
    )


class BlenderMCP(FastMCP):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.exposure = Exposure()
        self.outputs = OutputStore()

    async def list_tools(self) -> list[types.Tool]:
        tools = [tool for tool in await super().list_tools() if self.exposure.advertises(tool.name)]
        return [compact_tool(tool) for tool in tools] if self.exposure.compact_output else tools

    async def call_tool(self, name: str, arguments: dict[str, Any]):
        try:
            if name in TOOL_GROUPS or name in SUPPORT_TOOLS:
                self.exposure.require_advertised(name)
                self.exposure.require_arguments(name, arguments)
            if (tool := self._tool_manager.get_tool(name)) is not None:
                reject_unknown_arguments(name, tool.parameters, arguments)
            result = lift_pictures(await super().call_tool(name, arguments))
            if not self.exposure.compact_output:
                return result
            if name == OUTPUT_TOOL:  # its pages are already sized to the budget
                return compact_result(result, self.exposure.output)
            return compact_result(result, self.exposure.output, self.outputs, self.get_context().session)
        except (ToolError, protocol.BridgeError) as exc:
            cause: BaseException = exc
            while isinstance(cause, ToolError) and cause.__cause__ is not None:
                cause = cause.__cause__
            if isinstance(cause, ValidationError):
                error = protocol.BridgeError(
                    "invalid_arguments", "Tool arguments do not match the input schema", command=name
                )
            elif isinstance(cause, protocol.BridgeError):
                error = cause
            else:
                error = protocol.command_error(cause, None, None)
            data = error.as_dict()
            return types.CallToolResult(
                isError=True,
                structuredContent={"error": data},
                content=[types.TextContent(type="text", text=str(error))],
            )


class BlenderSession:
    """Resources that live for one MCP session, including across bridge reconnects."""

    def __init__(self, connection: BlenderConnection):
        self.connection = connection
        self.recorder = Recorder(connection)
        self.headless_jobs = HeadlessJobManager()

    async def close(self) -> None:
        try:
            await self.headless_jobs.close()
        finally:
            await self.connection.disconnect()


@asynccontextmanager
async def blender_lifespan(server: FastMCP):
    session = BlenderSession(BlenderConnection())
    try:
        yield session
    finally:
        await session.close()
        await PIPELINE_MANAGER.close()


mcp = BlenderMCP(
    "Blender MCP Server",
    instructions=(
        "For complex creation, start with blender_workflow and read the suggested blender_guide_get sections. "
        "Find these actions with blender_capability_search in the compact profile."
    ),
    lifespan=blender_lifespan,
    log_level="INFO",
)


def get_session(ctx: Context) -> BlenderSession:
    return ctx.request_context.lifespan_context  # type: ignore[no-any-return]


def get_connection(ctx: Context) -> BlenderConnection:
    return get_session(ctx).connection


async def bridge_result(ctx: Context, command: str, **params: Any) -> Any:
    payload = {key: value for key, value in params.items() if value is not None}
    return await get_connection(ctx).send_command(command, payload)


async def command_result(
    ctx: Context,
    command: str,
    params: dict,
    *,
    transport: Transport,
    blend_file: str | None,
    factory_startup: bool | None = None,
    legacy_result: bool = False,
) -> dict:
    """Run a typed command through the selected transport. Only the headless process takes startup options."""
    if transport == "headless":
        executor = await headless_executor(ctx, command)
        return await executor.execute_command(
            command, params, blend_file=blend_file, factory_startup=factory_startup, legacy_result=legacy_result
        )
    result: dict = await bridge_result(ctx, command, **params)
    return result


async def script_result(
    ctx: Context,
    *,
    transport: Transport,
    background: bool,
    code: str | None = None,
    script_path: str | None = None,
    args: dict | None = None,
    timeout_seconds: int | None = None,
    blend_file: str | None = None,
    factory_startup: bool | None = None,
    max_memory_mb: int | None = None,
    progress: bool = False,
) -> dict:
    """One dispatch path for scripts, including validated recipes and background jobs."""
    command = "python.execute_async" if background else "python.execute"
    params: dict[str, Any] = {
        "code": code,
        "script_path": script_path,
        "args": args,
        "timeout_seconds": timeout_seconds,
    }
    if transport == "bridge":
        if max_memory_mb is not None or progress:
            raise protocol.InvalidArgumentsError("max_memory_mb and progress require transport='headless'")
        result: dict = await bridge_result(ctx, command, **params)
        return result

    executor = await headless_executor(ctx, command)
    params.update(blend_file=blend_file, factory_startup=factory_startup, max_memory_mb=max_memory_mb)
    if background:
        job_id = await get_session(ctx).headless_jobs.create_job(executor, progress=progress, **params)
        return {"job_id": job_id}
    return await executor.execute(**params)


def page_limit(limit: int | None) -> int | None:
    """Compact output pages every listing; full output keeps returning everything unless asked."""
    if limit is None and mcp.exposure.compact_output:
        return mcp.exposure.output.page_size
    return limit


async def bridge(ctx: Context, command: str, **params: Any) -> str:
    return json.dumps(await bridge_result(ctx, command, **params), indent=2)


@mcp.tool(
    name="blender_status",
    description=(
        "Check live Blender queue health, versions and effective command policy. detail='full' lists every tool "
        "and command; 'auto' summarizes them in the compact profile."
    ),
)
async def blender_status(
    ctx: Context, reconnect: bool = False, detail: Literal["auto", "summary", "full"] = "auto"
) -> dict[str, Any]:
    conn = get_connection(ctx)
    live = None
    error = None
    if "bridge" in conn.policy.transports:
        try:
            live = await conn.send_command(protocol.BRIDGE_STATUS, reconnect=reconnect)
        except protocol.BridgeError as exc:
            error = exc.as_dict()
    headless_enabled = "headless" in conn.policy.transports
    binary_found = shutil.which(os.environ.get("BLENDER_BIN", "blender")) is not None
    headless_ready = (
        headless_enabled
        and binary_found
        and ("bridge" not in conn.policy.transports or (live is not None and not live["policy"]["local_restrictions"]))
    )
    status = {
        "server_version": version("blender-mcp-server"),
        "protocol_version": protocol.PROTOCOL_VERSION,
        "profile": mcp.exposure.profile,
        "mcp_tools": sorted(tool.name for tool in await mcp.list_tools()),
        "policy": conn.policy.summary(),
        "bridge": live,
        "bridge_error": error,
        "headless": {
            "enabled": headless_enabled,
            "ready": headless_ready,
            "blender_binary_found": binary_found,
            "commands": HeadlessBlenderExecutor.available_commands(conn.policy) if headless_ready else [],
        },
    }
    if detail == "full" or (detail == "auto" and mcp.exposure.profile != "compact"):
        return status
    return _summarize_status(status)


def _summarize_status(status: dict[str, Any]) -> dict[str, Any]:
    """Keep what a client needs to act on; replace name lists with counts."""
    live = status["bridge"]
    if live is not None:
        keep = ("blender_version", "bridge_version", "generation", "main_thread_progress", "queue_depth", "memory")
        optional = ("oldest_queue_age_seconds", "active_request")
        live = {
            **{key: live[key] for key in keep if key in live},
            **{key: live[key] for key in optional if live.get(key) is not None},
            "command_count": len(live.get("commands", ())),
            "local_restrictions": live.get("policy", {}).get("local_restrictions"),
        }
    policy = status["policy"]
    return {
        "detail": "summary",
        "server_version": status["server_version"],
        "protocol_version": status["protocol_version"],
        "capabilities": {
            "profile": status["profile"],
            "advertised_groups": sorted(mcp.exposure.advertised),
            "on_demand_groups": sorted(mcp.exposure.on_demand),
            "advertised_tool_count": len(status["mcp_tools"]),
        },
        "policy": {key: policy[key] for key in ("id", "transports", "allow_python", "allow_inline_code")},
        "bridge": live,
        "bridge_error": status["bridge_error"],
        "headless": {key: status["headless"][key] for key in ("enabled", "ready")},
    }


async def headless_executor(ctx: Context, command: str) -> HeadlessBlenderExecutor:
    conn = get_connection(ctx)
    conn.policy.require_transport("headless")
    conn.policy.require_command(command)
    if "bridge" in conn.policy.transports:
        try:
            status = await conn.send_command(protocol.BRIDGE_STATUS)
        except protocol.BridgeError as exc:
            raise protocol.BridgeError(
                "policy_mismatch", "Headless requires a responsive bridge with the same policy", command=command
            ) from exc
        if status["policy"]["local_restrictions"]:
            raise protocol.BridgeError(
                "policy_mismatch",
                "Move local Blender safety preferences to the shared policy before using headless",
                command=command,
            )
    return HeadlessBlenderExecutor(configured_policy=conn.policy)
