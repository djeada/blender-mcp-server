"""Memory reporting and the record a bridge leaves behind, against a real Blender."""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from blender_mcp_server import app
from blender_mcp_server.connection import BlenderConnection
from tests.integration.test_blender_bridge import BLENDER, _free_port, bridge, call, pytestmark  # noqa: F401


def test_the_bridge_status_reports_memory_and_names_the_process(bridge, call):
    conn = BlenderConnection(port=bridge["port"])
    loop = asyncio.new_event_loop()
    try:
        status = loop.run_until_complete(conn.send_command("bridge.status"))
    finally:
        loop.run_until_complete(conn.disconnect())
        loop.close()
    memory = status["memory"]
    if sys.platform.startswith("linux"):
        assert memory["rss_mb"] > 50 and memory["peak_mb"] >= memory["rss_mb"] - 1
        assert memory["available_mb"] > 0
    assert memory["renders"] == 0  # nothing has rendered in this Blender yet
    if shutil.which("nvidia-smi") and subprocess.run(["nvidia-smi", "-L"], capture_output=True).returncode == 0:
        card = memory["gpu"][0]  # video memory is not in Blender's API: it comes from the driver's own tool
        assert card["name"] and 0 < card["used_mb"] < card["total_mb"]
        assert card["blender_mb"] is None or card["blender_mb"] >= 0
    record = json.loads((bridge["tmp"] / f"session-{bridge['port']}.json").read_text())
    assert (
        record["port"] == bridge["port"]
        and record["pid"] > 0
        and record["blender_version"] == status["blender_version"]
    )
    assert os.stat(bridge["tmp"] / f"session-{bridge['port']}.json").st_mode & 0o077 == 0
    assert record["rss_mb"] is None or record["rss_mb"] > 50


_CPU = {"engine": "CYCLES", "samples": 1, "denoise": False, "device": "cpu"}  # no GPU in a background Blender


def test_a_render_is_counted_and_the_summary_status_keeps_the_memory_block(bridge, call, tmp_path):
    call("render_still", output_path=str(tmp_path / "count.png"), resolution_x=32, resolution_y=32, **_CPU)
    conn = BlenderConnection(port=bridge["port"])
    loop = asyncio.new_event_loop()
    try:
        before = loop.run_until_complete(conn.send_command("bridge.status"))["memory"]["renders"]
        call("render_still", output_path=str(tmp_path / "count2.png"), resolution_x=32, resolution_y=32, **_CPU)
        after = loop.run_until_complete(conn.send_command("bridge.status"))["memory"]["renders"]
    finally:
        loop.run_until_complete(conn.disconnect())
        loop.close()
    assert after == before + 1 and before >= 1
    summary = app._summarize_status(
        {
            "bridge": {"memory": {"rss_mb": 1.0}, "commands": [], "policy": {}},
            "policy": {"id": "x", "transports": [], "allow_python": True, "allow_inline_code": True},
            "headless": {"enabled": False, "ready": False},
            "server_version": "0",
            "protocol_version": 2,
            "profile": "compact",
            "mcp_tools": [],
            "bridge_error": None,
        }
    )
    assert summary["bridge"]["memory"] == {"rss_mb": 1.0}


def test_when_blender_is_killed_the_client_is_told_who_died_and_what_it_left(tmp_path, monkeypatch):
    """A SIGKILL leaves the record behind; the next failure reads it."""
    if sys.platform == "win32":
        pytest.skip("needs POSIX signals")
    port = _free_port()
    token = tmp_path / "token"
    env = {**os.environ, "BLENDER_MCP_PORT": str(port), "BLENDER_MCP_TOKEN_FILE": str(token), "TMPDIR": str(tmp_path)}
    env.pop("BLENDER_MCP_TOKEN", None)
    harness = Path(__file__).with_name("blender_bridge_harness.py")
    log = tmp_path / "blender.log"
    with log.open("w") as output:
        proc = subprocess.Popen(
            [BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(harness)],
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 45
        while "BRIDGE_READY" not in log.read_text(errors="replace"):
            assert proc.poll() is None and time.monotonic() < deadline, log.read_text(errors="replace")
            time.sleep(0.05)
        monkeypatch.delenv("BLENDER_MCP_TOKEN", raising=False)
        monkeypatch.setenv("BLENDER_MCP_TOKEN_FILE", str(token))
        conn = BlenderConnection(port=port)
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(conn.send_command("scene.get_info"))
            record = json.loads((tmp_path / f"session-{port}.json").read_text())
            assert record["pid"] == proc.pid
            proc.send_signal(signal.SIGKILL)
            proc.wait(timeout=10)
            with pytest.raises(
                ConnectionError, match=rf"process {proc.pid}\) is gone and did not stop its bridge cleanly"
            ) as error:
                loop.run_until_complete(conn.send_command("scene.get_info"))
            assert (
                error.value.details["blender"]["pid"] == proc.pid
                and error.value.details["blender"]["process"] == "gone"
            )
            assert "blender_project_open" in str(error.value)
        finally:
            loop.run_until_complete(conn.disconnect())
            loop.close()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def test_a_clean_stop_removes_the_record(tmp_path):
    port = _free_port()
    token = tmp_path / "token"
    env = {**os.environ, "BLENDER_MCP_PORT": str(port), "BLENDER_MCP_TOKEN_FILE": str(token), "TMPDIR": str(tmp_path)}
    env.pop("BLENDER_MCP_TOKEN", None)
    code = (
        "import sys, os, importlib.util\n"
        f"d = {str(Path(__file__).resolve().parents[2] / 'addon')!r}\n"
        "spec = importlib.util.spec_from_file_location('blender_mcp_bridge', os.path.join(d, '__init__.py'), submodule_search_locations=[d])\n"
        "addon = importlib.util.module_from_spec(spec); sys.modules['blender_mcp_bridge'] = addon; spec.loader.exec_module(addon)\n"
        "addon.register()\n"
        f"path = os.path.join({str(tmp_path)!r}, 'session-{port}.json')\n"
        "assert os.path.isfile(path), 'record written on start'\n"
        "sys.modules['blender_mcp_bridge.runtime'].runtime.server.stop()\n"
        "assert not os.path.exists(path), 'record removed on a clean stop'\n"
        "print('CLEAN_STOP_OK')\n"
    )
    out = subprocess.run(
        [BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "--python-expr", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert "CLEAN_STOP_OK" in out.stdout, out.stdout[-2000:] + out.stderr[-2000:]
