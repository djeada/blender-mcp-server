"""Headless execution, subprocess deadlines and shared-policy enforcement."""

import asyncio
import contextlib
import json
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from blender_mcp_server.app import get_connection, get_session
from blender_mcp_server.headless import HeadlessBlenderExecutor, HeadlessJobManager
from blender_mcp_server.server import job_status, python_exec, python_exec_async, render_still
from blender_mcp_server.shared import policy, protocol
from tests.tool_context import tool_context


def _context(config, send=None):
    ctx = tool_context()
    conn = get_connection(ctx)
    conn.policy = config
    conn.send_command = AsyncMock(return_value=send)
    return ctx


def _stream(data):
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


@pytest.mark.asyncio
async def test_executor_uses_json_result_file_and_disables_autoexec(headless_policy, tmp_path):
    source = tmp_path / "model.blend"
    source.touch()
    proc = MagicMock(returncode=0, stderr=_stream(b""), stdout=_stream(b"native output\n"))
    proc.wait = AsyncMock(return_value=0)

    async def spawn(*cmd, **kwargs):
        assert cmd[:4] == ("blender", "-b", "--disable-autoexec", "--factory-startup")
        assert cmd[4] == str(source)
        tmp = Path(cmd[-1]).parent
        request = json.loads((tmp / "request.json").read_text())
        assert request["command"] == "python.execute"
        result = {"result": {"ok": True}, "stdout": "script output", "stderr": "", "error": None}
        (tmp / "result.json").write_text(json.dumps({"success": True, "result": result}))
        return proc

    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    with patch("asyncio.create_subprocess_exec", side_effect=spawn):
        result = await executor.execute(code="pass", blend_file=str(source))
    assert result["result"] == {"ok": True}
    assert result["stdout"] == "native output\nscript output"


@pytest.mark.asyncio
async def test_headless_status_and_cancel_lifecycle(headless_policy):
    ctx = _context(headless_policy)
    with patch.object(HeadlessBlenderExecutor, "execute", new=AsyncMock(return_value={"result": "ok"})):
        job_id = json.loads(await python_exec_async(ctx, code="pass", transport="headless"))["job_id"]
        await get_session(ctx).headless_jobs.wait(job_id)
    assert json.loads(await job_status(ctx, job_id))["status"] == "succeeded"
    await get_session(ctx).headless_jobs.close()


@pytest.mark.asyncio
async def test_typed_render_uses_its_own_command(headless_policy):
    configured = replace(headless_policy, allow_python=False, allow_inline_code=False)
    with patch.object(HeadlessBlenderExecutor, "execute_command", new=AsyncMock(return_value={})) as execute:
        await render_still(_context(configured), output_path="/tmp/image", transport="headless")
    assert execute.await_args.args[0] == "render.still"


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed_commands", [None, ("render.still",)])
async def test_headless_does_not_bypass_live_preferences(headless_policy, allowed_commands):
    config = replace(
        headless_policy, transports=("bridge", "headless"), output_roots=(), allowed_commands=allowed_commands
    )
    ctx = _context(config, {"policy": {"local_restrictions": True}})
    with patch("asyncio.create_subprocess_exec") as spawn:
        if allowed_commands is None:
            with pytest.raises(protocol.BridgeError, match="local Blender") as error:
                await python_exec(ctx, code="pass", transport="headless")
            assert error.value.code == "policy_mismatch"
        else:
            with pytest.raises(PermissionError, match="allowlist"):
                await python_exec(ctx, code="pass", transport="headless")
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_managed_script_and_project_paths_are_checked_before_spawn(headless_policy, tmp_path):
    approved = tmp_path / "works"
    approved.mkdir()
    (tmp_path / "outside.py").write_text("pass")
    (tmp_path / "outside.blend").touch()
    config = replace(headless_policy, script_roots=(str(approved),), output_roots=(str(approved),))
    executor = HeadlessBlenderExecutor(configured_policy=config)
    with patch("asyncio.create_subprocess_exec") as spawn:
        with pytest.raises(PermissionError, match="approved script"):
            await executor.execute(script_path=str(approved / ".." / "outside.py"))
        with pytest.raises(PermissionError, match="output roots"):
            await executor.execute_command("project.get_info", {}, blend_file=str(tmp_path / "outside.blend"))
    spawn.assert_not_called()


def test_policy_file_is_explicit_and_rejects_unknown_settings(monkeypatch, tmp_path):
    monkeypatch.delenv("BLENDER_MCP_POLICY_FILE", raising=False)
    assert policy.Policy.load().transports == ("bridge",)
    config = tmp_path / "policy.json"
    monkeypatch.setenv("BLENDER_MCP_POLICY_FILE", str(config))
    config.write_text('{"transports": ["headless"], "allowed_commands": []}')
    value = policy.Policy.load()
    assert value.policy_id and not value.allow_python
    with pytest.raises(PermissionError):
        value.require_command("scene.get_info")
    config.write_text('{"allow_pythn": true}')
    with pytest.raises(ValueError, match="Unknown policy"):
        policy.Policy.load()


@pytest.mark.asyncio
async def test_missing_blender_marks_job_failed(headless_policy):
    executor = HeadlessBlenderExecutor("/nonexistent/blender", headless_policy)
    manager = HeadlessJobManager()
    job_id = await manager.create_job(executor, code="pass")
    await manager.wait(job_id)
    status = manager.get_status(job_id)
    assert status["status"] == "failed"
    assert status["error_details"]["code"] == "not_found"
    assert "BLENDER_BIN" in status["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_subprocess_is_killed_on_timeout_or_cancellation(headless_policy, monkeypatch, cancel):
    spawned = asyncio.Event()
    proc = MagicMock(returncode=None, stdout=asyncio.StreamReader(), stderr=asyncio.StreamReader())
    proc.wait = AsyncMock(return_value=-9)

    async def spawn(*args, **kwargs):
        spawned.set()
        return proc

    monkeypatch.setenv("BLENDER_MCP_HEADLESS_TIMEOUT", "1" if cancel else "0.02")
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    with patch("asyncio.create_subprocess_exec", side_effect=spawn):
        task = asyncio.create_task(executor.execute(code="pass"))
        await spawned.wait()
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert (await task)["timed_out"]
    proc.kill.assert_called_once()


@pytest.mark.asyncio
async def test_headless_job_queries_obey_command_policy(headless_policy):
    from blender_mcp_server.server import job_cancel, job_list

    ctx = _context(replace(headless_policy, allowed_commands=("python.execute_async",)))
    for tool in (job_status, job_cancel, job_list):
        params = {} if tool is job_list else {"job_id": "headless-job-private"}
        with pytest.raises(PermissionError, match="allowlist"):
            await tool(ctx, **params)


# --- progress, cancellation between steps, the memory cap and a killed process


class FakeScript:
    """Stands in for a Blender running a script that reports progress and watches for a cancel flag."""

    def __init__(self, steps, *, watches_flag=True, step_seconds=0.02):
        self.steps, self.watches_flag, self.step_seconds = steps, watches_flag, step_seconds
        self.args = None

    async def __call__(self, *_args, args=None, **_kwargs):
        self.args = args
        done = []
        for step in range(self.steps):
            if self.watches_flag and Path(args["_cancel_file"]).exists():
                return {"result": {"done": done, "stopped": "cancelled"}, "stdout": "", "stderr": "", "error": None}
            await asyncio.sleep(self.step_seconds)
            with Path(args["_progress_file"]).open("a") as handle:
                handle.write(json.dumps({"frame": step, "seconds": 0.5, "rss_mb": 1000 + step}) + "\n")
            done.append(step)
        return {"result": {"done": done, "stopped": None}, "stdout": "", "stderr": "", "error": None}


async def _wait_for(check, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out waiting"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_job_with_progress_reports_each_step_while_it_runs_and_after(headless_policy):
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    script = FakeScript(steps=6)
    with patch.object(HeadlessBlenderExecutor, "execute", new=script):
        job_id = await manager.create_job(executor, code="pass", args={"keep": 1}, progress=True)
        await _wait_for(lambda: (manager.get_status(job_id).get("progress") or {}).get("count", 0) >= 2)
        midway = manager.get_status(job_id)
        assert midway["status"] == "running" and midway["progress"]["recent"][0] == {
            "frame": 0,
            "seconds": 0.5,
            "rss_mb": 1000,
        }
        await manager.wait(job_id)
    finished = manager.get_status(job_id)
    assert finished["status"] == "succeeded" and finished["result"]["done"] == list(range(6))
    assert finished["progress"]["count"] == 6 and finished["progress"]["recent"][-1]["frame"] == 5
    # The script saw its own arguments plus the two files, and both are inside a folder the manager made.
    assert (
        script.args["keep"] == 1
        and Path(script.args["_progress_file"]).parent == Path(script.args["_cancel_file"]).parent
    )
    folder = Path(script.args["_progress_file"]).parent
    assert folder.name.startswith("blender-mcp-job-") and not folder.exists()
    await manager.close()
    assert not folder.exists()


@pytest.mark.asyncio
async def test_a_job_without_progress_gets_no_files_and_no_progress_field(headless_policy):
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    seen = {}

    async def plain(*_args, args=None, **_kwargs):
        seen["args"] = args
        return {"result": 1, "stdout": "", "stderr": "", "error": None}

    with patch.object(HeadlessBlenderExecutor, "execute", new=plain):
        job_id = await manager.create_job(executor, code="pass", args={"keep": 1})
        await manager.wait(job_id)
    assert seen["args"] == {"keep": 1} and "progress" not in manager.get_status(job_id)
    await manager.close()


@pytest.mark.asyncio
async def test_cancel_asks_a_watching_script_to_stop_and_keeps_what_it_finished(headless_policy):
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    with patch.object(HeadlessBlenderExecutor, "execute", new=FakeScript(steps=500)):
        job_id = await manager.create_job(executor, code="pass", progress=True)
        await _wait_for(lambda: (manager.get_status(job_id).get("progress") or {}).get("count", 0) >= 3)
        outcome = await manager.cancel(job_id)
    status = manager.get_status(job_id)
    assert outcome["status"] == "cancelled" and status["cancelled"] is True
    assert status["result"]["stopped"] == "cancelled" and 3 <= len(status["result"]["done"]) < 500  # it chose where
    assert status["progress"]["count"] == len(status["result"]["done"])
    await manager.close()


@pytest.mark.asyncio
async def test_cancel_kills_a_script_that_ignores_the_flag_once_the_grace_period_is_over(headless_policy, monkeypatch):
    monkeypatch.setattr("blender_mcp_server.headless.CANCEL_GRACE_SECONDS", 0.05)
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    with patch.object(HeadlessBlenderExecutor, "execute", new=FakeScript(steps=500, watches_flag=False)):
        job_id = await manager.create_job(executor, code="pass", progress=True)
        await _wait_for(lambda: (manager.get_status(job_id).get("progress") or {}).get("count", 0) >= 2)
        outcome = await manager.cancel(job_id)
    status = manager.get_status(job_id)
    assert outcome["status"] == "cancelled" and status["result"] is None and status["error"] == "Execution cancelled"
    assert status["progress"]["count"] >= 2  # what it reported before it was stopped is still readable
    await manager.close()


@pytest.mark.asyncio
async def test_progress_is_read_from_the_jobs_own_file_and_survives_garbage(headless_policy):
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)

    async def messy(*_args, args=None, **_kwargs):
        Path(args["_progress_file"]).write_text('{"frame": 1}\nnot json\n\n{"frame": 2}\n' + '{"frame": 3}\n' * 80)
        return {"result": None, "stdout": "", "stderr": "", "error": None}

    with patch.object(HeadlessBlenderExecutor, "execute", new=messy):
        job_id = await manager.create_job(executor, code="pass", progress=True)
        await manager.wait(job_id)
    progress = manager.get_status(job_id)["progress"]
    assert progress["count"] == 82 and len(progress["recent"]) == 50 and progress["recent"][-1] == {"frame": 3}
    await manager.close()


def test_the_memory_cap_is_opt_in_and_needs_linux_with_systemd(monkeypatch, caplog):
    from blender_mcp_server import headless

    monkeypatch.delenv(headless.MEMORY_CAP_ENV, raising=False)
    assert headless.memory_cap() == ([], None)
    monkeypatch.setattr(headless.sys, "platform", "linux")
    monkeypatch.setattr(headless.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setenv(headless.MEMORY_CAP_ENV, "6144")
    prefix, cap = headless.memory_cap()
    assert cap == 6144 and prefix[:4] == ["/usr/bin/systemd-run", "--user", "--scope", "--quiet"]
    assert "MemoryMax=6144M" in prefix and "MemorySwapMax=0" in prefix
    for bad in ("many", "12", "-1", "1.5"):
        monkeypatch.setenv(headless.MEMORY_CAP_ENV, bad)
        assert headless.memory_cap() == ([], None), bad
    assert "256 or more" in caplog.text
    monkeypatch.setenv(headless.MEMORY_CAP_ENV, "6144")
    monkeypatch.setattr(headless.shutil, "which", lambda name: None)
    assert headless.memory_cap() == ([], None) and "systemd-run" in caplog.text
    monkeypatch.setattr(headless.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(headless.sys, "platform", "darwin")
    assert headless.memory_cap() == ([], None)


def _systemd(monkeypatch, present=True):
    from blender_mcp_server import headless

    monkeypatch.setattr(headless.sys, "platform", "linux")
    monkeypatch.setattr(headless.shutil, "which", lambda name: "/usr/bin/systemd-run" if present else None)
    return headless


def test_a_call_can_ask_for_a_memory_limit_and_the_smaller_of_it_and_the_servers_wins(monkeypatch):
    headless = _systemd(monkeypatch)
    monkeypatch.delenv(headless.MEMORY_CAP_ENV, raising=False)
    prefix, cap = headless.memory_cap(2048)
    assert cap == 2048 and "MemoryMax=2048M" in prefix and "MemorySwapMax=0" in prefix
    monkeypatch.setenv(headless.MEMORY_CAP_ENV, "6144")
    assert headless.memory_cap(2048)[1] == 2048  # a call may lower the operator's limit
    assert headless.memory_cap(8192)[1] == 6144  # but never raise it
    assert headless.memory_cap(6144)[1] == 6144 and "MemoryMax=6144M" in headless.memory_cap(None)[0]


def test_a_limit_the_machine_cannot_apply_is_refused_when_a_call_asked_for_it_and_only_logged_when_the_server_did(
    monkeypatch, caplog
):
    headless = _systemd(monkeypatch, present=False)
    monkeypatch.delenv(headless.MEMORY_CAP_ENV, raising=False)
    with pytest.raises(protocol.UnsupportedError, match="max_memory_mb needs Linux with systemd-run"):
        headless.memory_cap(2048)
    monkeypatch.setenv(headless.MEMORY_CAP_ENV, "6144")
    assert headless.memory_cap() == ([], None) and "systemd-run" in caplog.text  # the old behaviour, unchanged
    with pytest.raises(protocol.UnsupportedError):  # but asking for one on top of it is still a request that fails
        headless.memory_cap(2048)
    monkeypatch.setattr(headless.sys, "platform", "darwin")
    with pytest.raises(protocol.UnsupportedError):
        headless.memory_cap(2048)


@pytest.mark.parametrize("bad", [0, 255, -1, 4_194_305, 1.5, "2048", True, [2048]])
def test_a_nonsense_memory_request_is_refused(bad):
    from blender_mcp_server import headless

    with pytest.raises(protocol.InvalidArgumentsError, match="whole number of MB from 256 to 4194304"):
        headless.check_memory_request(bad)
    assert headless.check_memory_request(None) is None and headless.check_memory_request(256) == 256


@pytest.mark.asyncio
async def test_the_executor_starts_blender_in_a_scope_with_the_limit_the_call_asked_for(headless_policy, monkeypatch):
    headless = _systemd(monkeypatch)
    monkeypatch.delenv(headless.MEMORY_CAP_ENV, raising=False)
    spawned = []

    async def spawn(*cmd, **kwargs):
        spawned.append(cmd)
        proc = MagicMock(returncode=0, stderr=_stream(b""), stdout=_stream(b""))
        proc.wait = AsyncMock(return_value=0)
        return proc

    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    with patch("asyncio.create_subprocess_exec", side_effect=spawn):
        for arguments in ({"max_memory_mb": 3000}, {}):
            with contextlib.suppress(
                protocol.BridgeError
            ):  # the fake Blender writes no result; only the command matters
                await executor.execute(code="pass", **arguments)
    assert spawned[0][0] == "/usr/bin/systemd-run" and "MemoryMax=3000M" in spawned[0]
    assert spawned[1][0] != "/usr/bin/systemd-run"  # asking once does not cap the next call
    with pytest.raises(protocol.InvalidArgumentsError):
        await executor.execute(code="pass", max_memory_mb=10)
    assert len(spawned) == 2  # refused before anything started


@pytest.mark.asyncio
async def test_the_python_tool_hands_its_memory_limit_to_the_headless_executor(headless_policy):
    with patch.object(HeadlessBlenderExecutor, "execute", new=AsyncMock(return_value={"result": 1})) as execute:
        await python_exec(_context(headless_policy), code="pass", transport="headless", max_memory_mb=2048)
        await python_exec(_context(headless_policy), code="pass", transport="headless")
    assert execute.await_args_list[0].kwargs["max_memory_mb"] == 2048
    assert execute.await_args_list[1].kwargs["max_memory_mb"] is None


@pytest.mark.asyncio
async def test_a_blender_stopped_for_the_calls_own_limit_says_so(headless_policy, monkeypatch):
    headless = _systemd(monkeypatch)
    monkeypatch.setenv(headless.MEMORY_CAP_ENV, "8192")
    proc = MagicMock(returncode=-9, stderr=_stream(b""), stdout=_stream(b""))
    proc.wait = AsyncMock(return_value=-9)

    async def spawn(*cmd, **kwargs):
        return proc

    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    with patch("asyncio.create_subprocess_exec", side_effect=spawn), pytest.raises(protocol.BridgeError) as error:
        await executor.execute(code="pass", max_memory_mb=1024)
    assert "The limit for this call, max_memory_mb, is 1024 MB" in str(error.value)
    assert "BLENDER_MCP_HEADLESS_MEMORY_MB" not in str(error.value)
    assert error.value.details == {"signal": 9, "memory_cap_mb": 1024}
    with patch("asyncio.create_subprocess_exec", side_effect=spawn), pytest.raises(protocol.BridgeError) as error:
        await executor.execute(code="pass", max_memory_mb=9000)  # the server's smaller limit applied, and it says so
    assert "BLENDER_MCP_HEADLESS_MEMORY_MB is 8192 MB" in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("returncode", [-9, 137])
async def test_a_blender_killed_by_the_system_is_explained_rather_than_just_gone(
    headless_policy, returncode, monkeypatch
):
    monkeypatch.setenv("BLENDER_MCP_HEADLESS_MEMORY_MB", "4096")
    monkeypatch.setattr("blender_mcp_server.headless.sys.platform", "linux")
    monkeypatch.setattr("blender_mcp_server.headless.shutil.which", lambda name: "/usr/bin/systemd-run")
    proc = MagicMock(returncode=returncode, stderr=_stream(b""), stdout=_stream(b""))
    proc.wait = AsyncMock(return_value=returncode)
    spawned = {}

    async def spawn(*cmd, **kwargs):
        spawned["cmd"] = cmd
        return proc

    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    with patch("asyncio.create_subprocess_exec", side_effect=spawn), pytest.raises(protocol.BridgeError) as error:
        await executor.execute(code="pass")
    assert spawned["cmd"][0] == "/usr/bin/systemd-run" and "MemoryMax=4096M" in spawned["cmd"]
    assert "killed (signal 9)" in str(error.value) and "too much memory" in str(error.value)
    assert "BLENDER_MCP_HEADLESS_MEMORY_MB is 4096 MB" in str(error.value)
    assert error.value.details == {"signal": 9, "memory_cap_mb": 4096}


@pytest.mark.asyncio
async def test_a_blender_that_simply_failed_keeps_the_plain_message(headless_policy, monkeypatch):
    monkeypatch.delenv("BLENDER_MCP_HEADLESS_MEMORY_MB", raising=False)
    proc = MagicMock(returncode=1, stderr=_stream(b""), stdout=_stream(b""))
    proc.wait = AsyncMock(return_value=1)
    refuse = pytest.raises(protocol.BridgeError, match="exited before returning a result")
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)), refuse as error:
        await HeadlessBlenderExecutor(configured_policy=headless_policy).execute(code="pass")
    assert "killed" not in str(error.value)


@pytest.mark.asyncio
async def test_cancelling_a_queued_progress_job_never_launches_blender(headless_policy):
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    with patch.object(executor, "execute", new=AsyncMock(return_value={"result": 4})) as execute:
        job_id = await manager.create_job(executor, code="pass", progress=True)
        assert (await manager.cancel(job_id))["status"] == "cancelled"
        execute.assert_not_awaited()
    status = manager.get_status(job_id)
    assert status["started_at"] is None and status["completed_at"]
    assert status["cancelled"] and status["cancellation_requested"]
    await manager.close()


@pytest.mark.asyncio
async def test_a_job_that_completes_during_cancel_grace_keeps_its_success(headless_policy):
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    started = asyncio.Event()

    async def finish_normally(*, args, **kwargs):
        started.set()
        await _wait_for(lambda: Path(args["_cancel_file"]).exists())
        return {"result": {"stopped": None, "frames": 2}}

    with patch.object(executor, "execute", new=finish_normally):
        job_id = await manager.create_job(executor, code="pass", progress=True)
        await started.wait()
        await manager.cancel(job_id)
    status = manager.get_status(job_id)
    assert status["status"] == "succeeded" and not status["cancelled"]
    assert status["cancellation_requested"] and status["result"]["frames"] == 2
    await manager.close()


@pytest.mark.asyncio
async def test_progress_ignores_invalid_and_unfinished_records_and_bounds_row_size(headless_policy):
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=headless_policy)
    midway, resume = asyncio.Event(), asyncio.Event()

    async def write_progress(*, args, **kwargs):
        path = Path(args["_progress_file"])
        path.write_text('{"frame":1}\nNaN\n{"x":1e999}\n"' + "x" * 100000 + '"\n{"frame":')
        midway.set()
        await resume.wait()
        with path.open("a") as handle:
            handle.write("2}\n")
        return {"result": 2}

    with patch.object(executor, "execute", new=write_progress):
        job_id = await manager.create_job(executor, code="pass", progress=True)
        await midway.wait()
        try:
            for _ in range(2):
                assert manager.get_status(job_id)["progress"] == {"count": 1, "recent": [{"frame": 1}]}
        finally:
            resume.set()
            await _wait_for(lambda: manager.get_status(job_id)["status"] != "running")
        assert manager.get_status(job_id)["progress"] == {"count": 2, "recent": [{"frame": 1}, {"frame": 2}]}
    await manager.close()


@pytest.mark.asyncio
async def test_two_sessions_cannot_see_or_cancel_each_others_jobs(headless_policy):
    from blender_mcp_server.server import job_cancel, job_list

    a, b = _context(headless_policy), _context(headless_policy)
    with patch.object(HeadlessBlenderExecutor, "execute", new=AsyncMock(return_value={"result": "private"})):
        job_id = json.loads(await python_exec_async(a, code="pass", transport="headless"))["job_id"]
        await get_session(a).headless_jobs.wait(job_id)
    assert json.loads(await job_status(a, job_id))["result"] == "private"
    assert json.loads(await job_list(b))["jobs"] == []
    for tool in (job_cancel, job_status):
        with pytest.raises(protocol.MissingResourceError):
            await tool(b, job_id)
    await get_session(a).headless_jobs.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [True, False])
async def test_per_call_memory_cap_reaches_headless_recipes(headless_policy, background):
    from blender_mcp_server.tools.recipes import recipe_run

    ctx = _context(headless_policy)
    execute = AsyncMock(return_value={"result": {"objects": []}})
    with (
        patch("blender_mcp_server.headless.memory_cap", return_value=([], 2048)),
        patch.object(HeadlessBlenderExecutor, "execute", new=execute),
    ):
        reply = await recipe_run(ctx, "create-tree", transport="headless", background=background, max_memory_mb=2048)
        if background:
            await get_session(ctx).headless_jobs.wait(reply["job_id"])
    assert execute.await_args.kwargs["max_memory_mb"] == 2048
    assert "max_memory_mb" not in execute.await_args.kwargs["args"]


@pytest.mark.asyncio
async def test_background_script_flags_are_validated_before_queueing(headless_policy):
    ctx = _context(headless_policy)
    for options in ({"max_memory_mb": 10}, {"progress": True, "args": {"_cancel_file": "/tmp/cancel"}}):
        with pytest.raises(protocol.InvalidArgumentsError):
            await python_exec_async(ctx, code="pass", transport="headless", **options)
    with (
        patch("blender_mcp_server.headless.shutil.which", return_value=None),
        pytest.raises(protocol.UnsupportedError),
    ):
        await python_exec_async(ctx, code="pass", transport="headless", max_memory_mb=2048)
    assert not get_session(ctx).headless_jobs.list_jobs()["jobs"]


@pytest.mark.asyncio
async def test_headless_options_fail_explicitly_on_the_live_bridge():
    from blender_mcp_server.tools.recipes import recipe_run

    ctx = _context(policy.Policy())
    for tool, kwargs in [
        (python_exec, {"code": "pass", "max_memory_mb": 2048}),
        (python_exec_async, {"code": "pass", "progress": True}),
        (recipe_run, {"recipe": "create-tree", "max_memory_mb": 2048}),
    ]:
        with pytest.raises(protocol.InvalidArgumentsError, match="headless"):
            await tool(ctx, **kwargs)
    get_connection(ctx).send_command.assert_not_awaited()


@pytest.mark.asyncio
async def test_headless_script_progress_and_memory_cap_are_forwarded(headless_policy):
    ctx = _context(headless_policy)
    script = FakeScript(steps=2)
    execute = AsyncMock(side_effect=script.__call__)
    with (
        patch("blender_mcp_server.headless.memory_cap", return_value=([], 1024)),
        patch.object(HeadlessBlenderExecutor, "execute", new=execute),
    ):
        reply = await python_exec_async(ctx, code="pass", transport="headless", progress=True, max_memory_mb=1024)
        job_id = json.loads(reply)["job_id"]
        await get_session(ctx).headless_jobs.wait(job_id)
    assert execute.await_args.kwargs["max_memory_mb"] == 1024
    assert json.loads(await job_status(ctx, job_id))["progress"]["count"] == 2


@pytest.mark.asyncio
async def test_completed_history_is_bounded_even_when_a_batch_finishes_together(headless_policy, monkeypatch):
    from blender_mcp_server.shared import job_state

    monkeypatch.setattr(job_state, "MAX_FINISHED_JOBS", 2)
    manager = HeadlessJobManager()
    executor = HeadlessBlenderExecutor(configured_policy=replace(headless_policy, max_jobs=3))
    with patch.object(executor, "execute", new=AsyncMock(return_value={"result": "ok"})):
        ids = [await manager.create_job(executor, code="pass") for _ in range(3)]
        with pytest.raises(protocol.BridgeError, match="capacity"):
            await manager.create_job(executor, code="pass")
        await manager.wait(ids[-1])
    assert [job["job_id"] for job in manager.list_jobs()["jobs"]] == ids[1:]
