"""The asset pipeline over standard input and output, for the panel in Blender.

    python -m blender_mcp_server.pipeline.service

Each request is one JSON line {"id", "method", "project", "params"} and each answer one line with the same id and
either "result" or "error". The panel starts this process, so Blender never opens the project database itself: every
request passes the same policy, compiler and record as the MCP tools. Several of these and any number of MCP servers
may use one project at once; runs started here belong to this process and are interrupted, resumably, when it ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from typing import Any

from blender_mcp_server.headless import HeadlessBlenderExecutor
from blender_mcp_server.pipeline import api, library, resources
from blender_mcp_server.pipeline.runner import MANAGER
from blender_mcp_server.pipeline.store import KINDS
from blender_mcp_server.shared import policy, protocol

MAX_LINE = 4 * 1024 * 1024
VERSION = 1


def make_host(configured: policy.Policy) -> api.Host:
    async def executor(command: str) -> HeadlessBlenderExecutor:
        configured.require_transport("headless")
        configured.require_command(command)
        return HeadlessBlenderExecutor(configured_policy=configured)

    return api.Host(configured, executor, lambda plan: None)


def _overview(registry: Any) -> dict[str, Any]:
    """All the panel lists at once, small enough to refresh every few seconds."""
    MANAGER.reconcile(registry)
    result: dict[str, Any] = {**registry.info(), "definitions": {}}
    for kind in KINDS:
        result["definitions"][kind] = registry.search(kind, limit=100)["items"]
    result["recent_runs"] = MANAGER.list_runs(registry, None, 20, 0)["runs"]
    return result


def _template(registry: Any, name: str) -> dict[str, Any]:
    """What a person may fill in for a template, and what it fixes."""
    from blender_mcp_server.pipeline import compiler

    record = registry.get("template", name)
    chain = compiler.template_parameters(registry, name)
    merged = compiler.merged_template(registry, name)
    return {
        "id": name,
        "version": record["version"],
        "title": record["data"].get("title", name),
        "parameters": {
            key: {**spec, "default": merged["values"].get(key, spec.get("default"))} for key, spec in chain.items()
        },
        "locked": sorted(
            {path for path in merged["locked"]} | {f"parameters.{k}" for k, s in chain.items() if s.get("locked")}
        ),
        "resources": {slot: spec.get("resource") for slot, spec in merged["resources"].items()},
        "outputs": {
            key: {k: v for k, v in item.items() if k in ("file", "role")} for key, item in merged["outputs"].items()
        },
    }


async def handle(host: api.Host, request: dict[str, Any]) -> Any:
    method, project = request.get("method"), str(request.get("project", ""))
    params = request.get("params") or {}
    if not isinstance(params, dict):
        raise protocol.InvalidArgumentsError("'params' must be an object")
    if method == "hello":
        return {"version": VERSION, "policy": host.policy.summary()}
    reading = method in ("overview", "template", "get", "status", "stale", "plan")
    if method == "asset":
        action = str(params.get("action"))
        if action not in api.ACTIONS:
            raise protocol.InvalidArgumentsError(f"Unknown action '{action[:40]}'")
        registry, authorize = api.open_project(host, project, api.command_for(action))
        return await api.asset_action(
            host, registry, authorize, action, params.get("asset"), params.get("record"), params.get("data"), 50, 0
        )
    writing = method in ("init", "create")
    command = "pipeline.read" if reading else "pipeline.write" if writing else "pipeline.run"
    created = str(params.get("name", "")) if method == "init" else None
    registry, authorize = api.open_project(host, project, command, create=created)
    if method in ("init", "overview"):
        return _overview(registry)
    if method == "template":
        return _template(registry, str(params.get("id")))
    if method == "get":
        return registry.get(str(params.get("kind")), str(params.get("id")))
    if method == "create":  # assets only: templates and profiles are authored with care, through a client
        return library.create(registry, "asset", str(params.get("id")), params.get("data"), None, authorize)
    if method == "status":
        return MANAGER.status(registry, str(params.get("run")))
    if method == "stale":
        return await api.stale(host, registry, params.get("asset"), 100, 0)
    if method == "plan":
        return await api.dry_run(host, registry, str(params.get("asset")))
    if method == "sheet":
        ids = [str(params["id"])] if params.get("id") else registry.ids("resource")
        return await api.contact_sheet(host, registry, library.sheet_cells(registry, ids))
    executor = await host.executor("pipeline.run")
    if method == "start":
        return api.start(host, registry, [str(item) for item in params.get("assets", [])], executor)
    if method == "rebuild":
        return await api.rebuild(host, registry, params.get("assets") or api.own_assets(registry), executor)
    run_id = str(params.get("run"))
    if method == "cancel":
        await MANAGER.cancel(registry, run_id)
    elif method == "resume":
        MANAGER.resume(registry, run_id, executor)
    elif method == "approve":
        MANAGER.approve(registry, run_id, params.get("data"), executor, resources.authorizer(host.policy))
    else:
        raise protocol.UnsupportedError(f"Unknown method '{str(method)[:40]}'")
    return MANAGER.status(registry, run_id)


async def answer(host: api.Host, line: bytes) -> dict[str, Any]:
    """One response for one line, whatever is wrong with it."""
    request_id = None
    try:
        request = json.loads(line)
        if not isinstance(request, dict):
            raise ValueError("A request is a JSON object")
        request_id = request.get("id")
        return {"id": request_id, "result": await handle(host, request)}
    except Exception as exc:
        known = isinstance(exc, (protocol.BridgeError, PermissionError, ValueError, OSError))
        error = protocol.command_error(exc, None, None)
        return {"id": request_id, "error": {"code": error.code, "message": str(exc)[:800] if known else str(error)}}


async def serve(host: api.Host, reader: asyncio.StreamReader, write: Any) -> None:
    """Answer requests side by side, so a long one does not hold up a status poll."""
    pending: set[asyncio.Task[None]] = set()

    async def respond(line: bytes) -> None:
        write(json.dumps(await answer(host, line)) + "\n")

    try:
        while line := await reader.readline():
            if line.strip():
                task = asyncio.create_task(respond(line))
                pending.add(task)
                task.add_done_callback(pending.discard)
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        await MANAGER.close()


async def _main() -> None:
    reader = asyncio.StreamReader(limit=MAX_LINE)
    loop = asyncio.get_running_loop()
    if sys.platform == "win32":  # its event loop cannot wait on a console or anonymous pipe
        loop.run_in_executor(None, _pump, loop, reader)
    else:
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)

    def write(text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    await serve(make_host(policy.Policy.load()), reader, write)


def _pump(loop: asyncio.AbstractEventLoop, reader: asyncio.StreamReader) -> None:
    for line in sys.stdin.buffer:
        loop.call_soon_threadsafe(reader.feed_data, line)
    loop.call_soon_threadsafe(reader.feed_eof)


def main() -> None:
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main())


if __name__ == "__main__":
    main()
