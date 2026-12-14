"""MCP tools for rendering."""

import json
import time
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server import journal
from blender_mcp_server.app import bridge, bridge_result, get_connection, headless_executor, mcp
from blender_mcp_server.shared import protocol

RenderTransport = Literal["bridge", "headless", "auto"]
FREE_SHARE = 0.8  # with no budget given, transport='auto' leaves a fifth of the free memory alone


async def _estimate(
    ctx: Context, transport: str, blend_file: str | None, factory_startup: bool | None, arguments: dict[str, Any]
) -> dict[str, Any]:
    """The scene's render memory estimate, from the live Blender or from a fresh headless process."""
    query = {"operation": "render_memory", **arguments}
    if transport == "headless":
        executor = await headless_executor(ctx, "scene.query")
        return await executor.execute_command(
            "scene.query", query, blend_file=blend_file, factory_startup=factory_startup
        )
    estimate: dict[str, Any] = await bridge_result(ctx, "scene.query", **query)
    return estimate


def _limit(found: dict[str, Any], budget: int | None) -> float | None:
    """The most this process may reach: the budget, or what the process holds plus most of what the system has free."""
    if budget is not None:
        return float(budget)
    free = found.get("available_mb")
    return None if free is None else (found.get("process_mb") or 0) + FREE_SHARE * free


def _refusal(found: dict[str, Any], limit: float, where: str, hint: str) -> protocol.BridgeError:
    parts = found["parts_mb"]
    held = found.get("process_mb")
    text = (
        f"This render would need about {found['needed_mb']} MB more "
        f"(geometry {parts['geometry']}, textures {parts['textures']}, volumes {parts['volumes']}, "
        f"buffers {parts['buffers']}) on top of {held} MB already held by {where}, "
        f"which is {found['predicted_peak_mb']} MB against a limit of {limit:g} MB."
    )
    if found["largest"]:
        top = found["largest"][0]
        factor = f", {top['render_factor']:g}x its viewport subdivision" if "render_factor" in top else ""
        text += f" The largest object is {top['object']} with {top['triangles']:,} triangles{factor}."
    return protocol.BridgeError(
        "resource_limit", f"{text} {hint}", details={"estimate": found, "limit_mb": limit, "where": where}
    )


async def _preflight(
    ctx: Context,
    transport: RenderTransport,
    blend_file: str | None,
    factory_startup: bool | None,
    budget: int | None,
    arguments: dict[str, Any],
) -> tuple[RenderTransport, str | None, dict[str, Any]]:
    """Check the render against a memory budget before it starts.

    Nothing is checked, and nothing changes, unless a budget is given or transport is 'auto'. Returns the transport
    and project file to render with, and a summary to put in the result."""
    if budget is None and transport != "auto":
        return transport, blend_file, {}
    first: RenderTransport = "headless" if transport == "headless" else "bridge"
    found = await _estimate(ctx, first, blend_file, factory_startup, arguments)
    limit = _limit(found, budget)
    summary = {"predicted_peak_mb": found["predicted_peak_mb"], "limit_mb": limit, "checked_in": first}
    if limit is None or found["predicted_peak_mb"] <= limit:
        return first, blend_file, {"preflight": summary}
    where = "the headless process" if first == "headless" else "the live Blender"
    if transport != "auto":
        hint = (
            "Lower the subdivision render levels or the resolution, or raise memory_budget_mb."
            if first == "headless"
            else "Lower the subdivision render levels or the resolution, raise memory_budget_mb, or save the project "
            "and render it with transport='headless' (or 'auto')."
        )
        raise _refusal(found, limit, where, hint)
    # auto: the live session is too full for this render. A fresh process may not be.
    project = await bridge_result(ctx, "project.get_info")
    if not project.get("saved") or project.get("dirty") is not False:
        raise _refusal(
            found,
            limit,
            where,
            "Save the project (it is "
            + ("unsaved" if not project.get("saved") else "changed since it was saved")
            + "), then ask again: transport='auto' renders a saved file in a separate process.",
        )
    fresh = await _estimate(ctx, "headless", project["filepath"], factory_startup, arguments)
    fresh_limit = _limit(fresh, budget)
    if fresh_limit is not None and fresh["predicted_peak_mb"] > fresh_limit:
        raise _refusal(
            fresh,
            fresh_limit,
            "a fresh headless process",
            f"The live Blender would need {found['predicted_peak_mb']} MB. Lower the subdivision render levels or "
            "the resolution, or raise memory_budget_mb.",
        )
    summary |= {
        "moved_to": "headless",
        "headless_peak_mb": fresh["predicted_peak_mb"],
        "reason": f"the live Blender would reach {found['predicted_peak_mb']} MB, over {limit:g}",
    }
    return "headless", project["filepath"], {"preflight": summary}


async def _journal_render(
    ctx: Context, tool: str, result: dict[str, Any], settings: dict[str, Any], transport: str, began: float
) -> None:
    """Write down a render: where it went and the settings it was asked for. Pictures are never copied in."""
    entry = journal.render_entry(tool, result.get("output_path"), settings, transport, time.monotonic() - began)
    await journal.record(get_connection(ctx), entry)


def _resolution(width: int | None, height: int | None) -> dict[str, Any]:
    return {"resolution": [width, height]} if width and height else {}


@mcp.tool(
    name="blender_render_still",
    description=(
        "Render the current scene as a still image and return the absolute path of the written file. "
        "Optionally set output path, resolution, render engine (EEVEE, CYCLES, or WORKBENCH), samples, and for "
        "Cycles denoise and device ('cpu' or 'gpu'). "
        "A path starting with '//' is relative to the .blend file, or to a temp folder while the file is unsaved. "
        "Use transport='bridge' for the live Blender add-on session, or "
        "transport='headless' with blend_file='/path/to/file.blend' to render in a separate background Blender process. "
        "memory_budget_mb refuses a render whose estimated memory is over it; transport='auto' renders a saved "
        "project headless when the live Blender cannot fit it."
    ),
)
async def render_still(
    ctx: Context,
    output_path: str = "//render.png",
    resolution_x: int | None = None,
    resolution_y: int | None = None,
    engine: str | None = None,
    samples: int | None = None,
    denoise: bool | None = None,
    device: Literal["cpu", "gpu"] | None = None,
    transport: RenderTransport = "bridge",
    blend_file: str | None = None,
    factory_startup: bool | None = None,
    memory_budget_mb: Annotated[int | None, Field(ge=64)] = None,
) -> str:
    began = time.monotonic()
    transport, blend_file, note = await _preflight(
        ctx,
        transport,
        blend_file,
        factory_startup,
        memory_budget_mb,
        {**_resolution(resolution_x, resolution_y), **({"engine": engine} if engine else {})},
    )
    asked = {
        "resolution_x": resolution_x,
        "resolution_y": resolution_y,
        "engine": engine,
        "samples": samples,
        "denoise": denoise,
        "device": device,
    }
    if transport == "headless":
        result = await (await headless_executor(ctx, "render.still")).execute_command(
            "render.still",
            {
                "output_path": output_path,
                "resolution_x": resolution_x,
                "resolution_y": resolution_y,
                "engine": engine,
                "samples": samples,
                "denoise": denoise,
                "device": device,
            },
            blend_file=blend_file,
            factory_startup=factory_startup,
            legacy_result=True,
        )
        await _journal_render(ctx, "render_still", result, asked, "headless", began)
        return json.dumps({**result, **note}, indent=2)
    result = await bridge_result(
        ctx,
        "render.still",
        output_path=output_path,
        resolution_x=resolution_x,
        resolution_y=resolution_y,
        engine=engine or None,
        samples=samples,
        denoise=denoise,
        device=device,
    )
    await _journal_render(ctx, "render_still", result, asked, "bridge", began)
    return json.dumps({**result, **note}, indent=2)


@mcp.tool(
    name="blender_render_animation",
    description=(
        "Render an animation and return the absolute output path prefix. Optionally set output path, frame range, "
        "render engine (EEVEE, CYCLES, or WORKBENCH), samples, and for Cycles denoise and device. "
        "Use transport='bridge' for the live Blender add-on session, or transport='headless' with a blend_file "
        "to render in a separate background Blender process. memory_budget_mb and transport='auto' check an "
        "estimate first, as in blender_render_still."
    ),
)
async def render_animation(
    ctx: Context,
    output_path: str = "//render_",
    frame_start: int | None = None,
    frame_end: int | None = None,
    engine: str | None = None,
    samples: int | None = None,
    denoise: bool | None = None,
    device: Literal["cpu", "gpu"] | None = None,
    transport: RenderTransport = "bridge",
    blend_file: str | None = None,
    factory_startup: bool | None = None,
    memory_budget_mb: Annotated[int | None, Field(ge=64)] = None,
) -> str:
    began = time.monotonic()
    transport, blend_file, note = await _preflight(
        ctx, transport, blend_file, factory_startup, memory_budget_mb, {"engine": engine} if engine else {}
    )
    asked = {
        "frame_start": frame_start,
        "frame_end": frame_end,
        "engine": engine,
        "samples": samples,
        "denoise": denoise,
        "device": device,
    }
    if transport == "headless":
        result = await (await headless_executor(ctx, "render.animation")).execute_command(
            "render.animation",
            {
                "output_path": output_path,
                "frame_start": frame_start,
                "frame_end": frame_end,
                "engine": engine,
                "samples": samples,
                "denoise": denoise,
                "device": device,
            },
            blend_file=blend_file,
            factory_startup=factory_startup,
            legacy_result=True,
        )
        await _journal_render(ctx, "render_animation", result, asked, "headless", began)
        return json.dumps({**result, **note}, indent=2)
    result = await bridge_result(
        ctx,
        "render.animation",
        output_path=output_path,
        frame_start=frame_start,
        frame_end=frame_end,
        engine=engine or None,
        samples=samples,
        denoise=denoise,
        device=device,
    )
    await _journal_render(ctx, "render_animation", result, asked, "bridge", began)
    return json.dumps({**result, **note}, indent=2)


@mcp.tool(
    name="blender_render_settings",
    description=(
        "Read or set render and light-path settings. operation get (groups: sampling, light_paths, film, "
        "motion_blur, performance; ranges adds each one's type and valid range), set ('settings' {name: value}, e.g. "
        "samples, denoise, max_bounces, clamp_indirect, caustics_reflective, film_transparent, motion_blur, shutter, "
        "persistent_data, threads, tile_size, device; all checked against Blender's range first, none applied if any "
        "is wrong, returns the values now in effect) or devices (Cycles compute devices; device_type and enable "
        "choose them, a preference that resets on restart unless Blender saves preferences). Names not in this "
        "Blender are reported as unavailable."
    ),
)
async def render_settings(
    ctx: Context,
    operation: Literal["get", "set", "devices"] = "get",
    settings: dict[str, Any] | None = None,
    groups: list[str] | None = None,
    ranges: bool = False,
    device_type: str | None = None,
    enable: list[str] | None = None,
) -> str:
    if operation == "set":
        return await bridge(ctx, "render.settings_set", settings=settings)
    if operation == "devices":
        return await bridge(ctx, "render.devices", device_type=device_type, enable=enable)
    return await bridge(ctx, "render.settings_get", groups=groups, ranges=ranges)
