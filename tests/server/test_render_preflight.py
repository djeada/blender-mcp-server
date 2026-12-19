"""The render memory preflight: opt-in, refuses with numbers, and moves a saved project to headless when asked."""

import json
from unittest.mock import AsyncMock, patch

import pytest

from blender_mcp_server.app import get_connection
from blender_mcp_server.headless import HeadlessBlenderExecutor
from blender_mcp_server.server import render_animation, render_still
from blender_mcp_server.shared import protocol
from tests.tool_context import tool_context


def _estimate(peak, *, process=3000, free=16000, largest=None, **extra):
    needed = peak - process
    return {
        "engine": "CYCLES",
        "resolution": [1920, 1080],
        "triangles": 5_000_000,
        "instances": 0,
        "images": 2,
        "volumes": 0,
        "largest": largest
        if largest is not None
        else [{"object": "Terrain", "triangles": 4_800_000, "render_factor": 16}],
        "parts_mb": {"geometry": needed - 200, "textures": 100, "volumes": 0, "buffers": 100},
        "needed_mb": needed,
        "process_mb": process,
        "predicted_peak_mb": peak,
        "available_mb": free,
        **extra,
    }


class Live:
    """A fake live Blender that answers the commands a preflight uses and records what it was asked."""

    def __init__(self, estimate, project=None):
        self.estimate = estimate
        self.project = project or {"filepath": "/work/island.blend", "saved": True, "dirty": False}
        self.sent = []

    async def send(self, command, params=None, **_):
        self.sent.append((command, params))
        if command == "scene.query":
            return self.estimate
        if command == "project.get_info":
            return self.project
        return {"output_path": "/tmp/render.png", "engine": "CYCLES"}


def _ctx(live, headless_policy):
    ctx = tool_context()
    conn = get_connection(ctx)
    conn.policy = headless_policy
    conn.send_command = AsyncMock(side_effect=live.send)
    return ctx


def _commands(live):
    return [command for command, _ in live.sent]


@pytest.mark.asyncio
async def test_without_a_budget_nothing_is_estimated_and_the_result_is_unchanged(headless_policy):
    live = Live(_estimate(99_000))
    result = json.loads(await render_still(_ctx(live, headless_policy), output_path="/tmp/r.png"))
    assert _commands(live) == ["render.still"] and result == {"output_path": "/tmp/render.png", "engine": "CYCLES"}
    animated = json.loads(await render_animation(_ctx(live, headless_policy), output_path="/tmp/a_"))
    assert _commands(live) == ["render.still", "render.animation"] and "preflight" not in animated


@pytest.mark.asyncio
async def test_a_render_inside_its_budget_goes_ahead_and_reports_the_estimate(headless_policy):
    live = Live(_estimate(6_000))
    ctx = _ctx(live, headless_policy)
    result = json.loads(
        await render_still(ctx, resolution_x=640, resolution_y=360, engine="CYCLES", memory_budget_mb=8000)
    )
    assert _commands(live) == ["scene.query", "render.still"]
    assert live.sent[0][1] == {"operation": "render_memory", "resolution": [640, 360], "engine": "CYCLES"}
    assert result["preflight"] == {"predicted_peak_mb": 6000, "limit_mb": 8000.0, "checked_in": "bridge"}
    assert result["output_path"] == "/tmp/render.png"


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [{"resolution_x": 4096}, {"resolution_y": 4096}])
async def test_preflight_honors_one_dimension_and_denoising(headless_policy, size):
    live = Live(_estimate(5000))
    await render_still(_ctx(live, headless_policy), engine="CYCLES", denoise=False, memory_budget_mb=6000, **size)
    assert live.sent[0] == ("scene.query", {"operation": "render_memory", "engine": "CYCLES", "denoise": False, **size})


@pytest.mark.asyncio
async def test_a_render_over_its_budget_is_refused_with_the_numbers_and_never_starts(headless_policy):
    live = Live(_estimate(40_000, process=3000))
    ctx = _ctx(live, headless_policy)
    with pytest.raises(protocol.BridgeError) as error:
        await render_still(ctx, memory_budget_mb=8000)
    assert error.value.code == "resource_limit" and _commands(live) == ["scene.query"]
    text = str(error.value)
    assert "37000 MB more" in text and "3000 MB already held by the live Blender" in text
    assert "40000 MB against a limit of 8000 MB" in text
    assert "Terrain with 4,800,000 triangles, 16x its viewport subdivision" in text
    assert "transport='headless'" in text
    assert error.value.details["limit_mb"] == 8000.0 and error.value.details["estimate"]["needed_mb"] == 37000

    with pytest.raises(protocol.BridgeError, match="resource_limit|against a limit"):
        await render_animation(ctx, memory_budget_mb=8000)
    assert "render.animation" not in _commands(live)


@pytest.mark.asyncio
async def test_an_estimate_without_resolution_or_engine_sends_only_the_operation(headless_policy):
    live = Live(_estimate(1000))
    await render_animation(_ctx(live, headless_policy), memory_budget_mb=4000)
    assert live.sent[0] == ("scene.query", {"operation": "render_memory"})


@pytest.mark.asyncio
async def test_auto_stays_in_the_live_blender_when_the_render_fits_the_free_memory(headless_policy):
    live = Live(_estimate(9000, process=3000, free=16000))  # needs 6000 of the 12800 it may use
    result = json.loads(await render_still(_ctx(live, headless_policy), transport="auto"))
    assert _commands(live) == ["scene.query", "render.still"] and "moved_to" not in result["preflight"]
    assert result["preflight"]["limit_mb"] == pytest.approx(3000 + 0.8 * 16000)


@pytest.mark.asyncio
async def test_auto_without_a_free_memory_reading_makes_no_claim_and_renders_live(headless_policy):
    live = Live(_estimate(90_000, free=None))
    result = json.loads(await render_still(_ctx(live, headless_policy), transport="auto"))
    assert _commands(live) == ["scene.query", "render.still"] and result["preflight"]["limit_mb"] is None


@pytest.mark.asyncio
async def test_auto_moves_a_saved_project_to_a_fresh_process_when_the_live_one_is_too_full(headless_policy):
    # 10 GB is held and 2 GB is free: the limit is 10000 + 80% of 2000, and the render needs 4000 more.
    live = Live(_estimate(14_000, process=10_000, free=2000))
    fresh = _estimate(4_900, process=900, free=20_000)
    headless = AsyncMock(side_effect=[fresh, {"result": {"output_path": "/work/out.png"}, "stdout": "", "stderr": ""}])
    with patch.object(HeadlessBlenderExecutor, "execute_command", new=headless):
        result = json.loads(
            await render_still(_ctx(live, headless_policy), transport="auto", output_path="/work/out.png")
        )
    assert _commands(live) == ["scene.query", "project.get_info"]
    estimate_call, render_call = headless.await_args_list
    assert estimate_call.args[0] == "scene.query" and estimate_call.kwargs["blend_file"] == "/work/island.blend"
    assert render_call.args[0] == "render.still" and render_call.kwargs["blend_file"] == "/work/island.blend"
    assert result["preflight"]["moved_to"] == "headless" and result["preflight"]["headless_peak_mb"] == 4900
    assert "would reach 14000 MB" in result["preflight"]["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("project", "phrase"),
    [
        ({"filepath": None, "saved": False, "dirty": None}, "it is unsaved"),
        ({"filepath": "/work/island.blend", "saved": True, "dirty": True}, "changed since it was saved"),
        ({"filepath": "/work/island.blend", "saved": True, "dirty": None}, "changed since it was saved"),
    ],
)
async def test_auto_will_not_render_a_stale_copy_of_an_unsaved_or_changed_project(headless_policy, project, phrase):
    live = Live(_estimate(30_000, process=10_000, free=2000), project)
    refuse = pytest.raises(protocol.BridgeError, match=phrase)
    with patch.object(HeadlessBlenderExecutor, "execute_command", new=AsyncMock()) as headless, refuse as error:
        await render_still(_ctx(live, headless_policy), transport="auto")
    assert error.value.code == "resource_limit" and not headless.await_count
    assert "render.still" not in _commands(live)


@pytest.mark.asyncio
async def test_auto_refuses_when_even_a_fresh_process_would_not_fit(headless_policy):
    live = Live(_estimate(30_000, process=10_000, free=2000))
    fresh = _estimate(24_000, process=900, free=2000)
    refuse = pytest.raises(protocol.BridgeError, match=r"a fresh headless process.*live Blender would need 30000 MB")
    with (
        patch.object(HeadlessBlenderExecutor, "execute_command", new=AsyncMock(return_value=fresh)) as headless,
        refuse as error,
    ):
        await render_animation(_ctx(live, headless_policy), transport="auto", memory_budget_mb=8000)
    assert headless.await_count == 1 and "render.animation" not in _commands(live)
    assert error.value.details["where"] == "a fresh headless process"


@pytest.mark.asyncio
async def test_an_explicit_headless_render_is_estimated_in_a_headless_process_only(headless_policy):
    live = Live(_estimate(1))
    headless = AsyncMock(side_effect=[_estimate(5000, process=700), {"result": {"output_path": "/x.png"}}])
    with patch.object(HeadlessBlenderExecutor, "execute_command", new=headless):
        result = json.loads(
            await render_still(
                _ctx(live, headless_policy), transport="headless", blend_file="/work/a.blend", memory_budget_mb=6000
            )
        )
    assert live.sent == [] and result["preflight"]["checked_in"] == "headless"
    assert headless.await_args_list[0].args[:2] == ("scene.query", {"operation": "render_memory"})
    with (
        patch.object(
            HeadlessBlenderExecutor, "execute_command", new=AsyncMock(return_value=_estimate(9000, process=700))
        ),
        pytest.raises(protocol.BridgeError, match=r"already held by the headless process") as error,
    ):
        await render_still(
            _ctx(live, headless_policy), transport="headless", blend_file="/work/a.blend", memory_budget_mb=6000
        )
    assert "save the project" not in str(error.value)  # it is already headless: only lowering the scene helps


def test_a_budget_below_the_minimum_is_rejected_by_the_tool_schema():
    from pydantic import ValidationError

    from blender_mcp_server.app import mcp

    model = mcp._tool_manager._tools["blender_render_still"].fn_metadata.arg_model
    with pytest.raises(ValidationError):
        model.model_validate({"memory_budget_mb": 10})
    assert model.model_validate({"memory_budget_mb": 64}).memory_budget_mb == 64
