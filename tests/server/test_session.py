"""What the server can say when Blender goes away, from the record its bridge keeps."""

import json
import os
import subprocess
import sys
import time
from unittest.mock import AsyncMock, patch

import pytest

from blender_mcp_server import session
from blender_mcp_server.connection import BlenderConnection


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("BLENDER_MCP_TOKEN_FILE", str(tmp_path / "state" / "token"))
    (tmp_path / "state").mkdir()
    return tmp_path


def _dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _record(state, **overrides):
    record = {
        "pid": _dead_pid(),
        "port": 9876,
        "updated": time.time() - 40,
        "file": str(state / "island.blend"),
        "saved": time.time() - 600,
        "temp_dir": str(state / "tmp"),
        "rss_mb": 9800.0,
        "renders": 12,
        **overrides,
    }
    (state / "state" / "session-9876.json").write_text(json.dumps(record))
    return record


def test_nothing_is_claimed_without_a_record_or_for_a_remote_blender(state):
    assert session.explain_lost_blender("127.0.0.1", 9876) is None
    _record(state)
    assert session.explain_lost_blender("10.0.0.5", 9876) is None  # another machine: its pid means nothing here
    (state / "state" / "session-9876.json").write_text("{not json")
    assert session.explain_lost_blender("127.0.0.1", 9876) is None
    (state / "state" / "session-9876.json").write_text(json.dumps({"pid": "12"}))
    assert session.explain_lost_blender("127.0.0.1", 9876) is None


def test_a_gone_process_with_large_memory_names_the_file_and_the_likely_cause(state):
    (state / "tmp").mkdir()
    record = _record(state)
    older = state / "tmp" / f"island_{record['pid']}_autosave.blend"
    newer = state / "tmp" / f"{record['pid']}_autosave.blend"
    for path, age in ((older, 900), (newer, 120)):
        path.write_bytes(b"BLEND")
        os.utime(path, (time.time() - age, time.time() - age))
    (state / "tmp" / "999999_autosave.blend").write_bytes(b"other")  # another Blender's, never ours

    text, facts = session.explain_lost_blender("127.0.0.1", 9876)
    assert f"process {record['pid']}) is gone and did not stop its bridge cleanly" in text
    assert "last heard from 40 s ago" in text and "9.6 GB resident" in text and "out of memory is likely" in text
    assert f"Last file: {state / 'island.blend'}, saved 10 min ago." in text
    assert f"Autosave: {newer} (2 min ago)." in text and "blender_project_open" in text
    assert "holds work the file does not" in text
    assert facts["process"] == "gone" and facts["autosave"] == str(newer) and facts["renders"] == 12


def test_a_gone_process_with_modest_memory_does_not_blame_memory_and_needs_no_autosave(state):
    _record(state, rss_mb=900.0, file=None, saved=None)
    text, facts = session.explain_lost_blender("127.0.0.1", 9876)
    assert "memory" not in text and "Last file" not in text and "Autosave" not in text
    assert text.endswith("open the file with blender_project_open.") and "autosave" not in facts


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_a_process_that_died_but_was_not_collected_is_gone_not_still_running():
    """A crashed Blender is a zombie while its launcher has not waited for it, and signal 0 still reaches a zombie."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.time() + 10
        while session._read_state(child.pid) != "Z" and time.time() < deadline:
            time.sleep(0.02)
        assert session._read_state(child.pid) == "Z"  # exited, and nobody has called wait()
        os.kill(child.pid, 0)  # the bare liveness probe is fooled
        assert session.process_alive(child.pid) is False
    finally:
        child.wait()
    assert session.process_alive(os.getpid()) is True


def test_a_process_that_still_runs_is_reported_as_busy_not_dead(state):
    _record(state, pid=os.getpid())
    text, facts = session.explain_lost_blender("127.0.0.1", 9876)
    assert "still running" in text and "reconnect=true" in text and "gone" not in text
    assert facts["process"] == "running"


@pytest.mark.asyncio
async def test_the_lost_connection_error_carries_the_reason(state):
    _record(state)
    conn = BlenderConnection(host="127.0.0.1", port=9876)
    conn._reader, conn._writer = AsyncMock(), AsyncMock()
    conn._reader.at_eof = lambda: False
    with (
        patch.object(conn, "_round_trip", AsyncMock(side_effect=ConnectionResetError("reset"))),
        pytest.raises(ConnectionError, match=r"Lost connection to Blender\. Blender \(process \d+\) is gone") as error,
    ):
        await conn._exchange("scene.get_info", {}, "token")
    assert error.value.details["outcome_uncertain"] is True and error.value.details["blender"]["process"] == "gone"


async def _unreachable(port, message):
    """Try to reach a Blender that refuses connections; return the error the client would see."""
    conn = BlenderConnection(host="127.0.0.1", port=port)
    refuse = patch("asyncio.open_connection", new=AsyncMock(side_effect=ConnectionRefusedError("refused")))
    with refuse, pytest.raises(ConnectionError, match=message) as error:
        await conn.send_command("scene.get_info")
    return error.value


@pytest.mark.asyncio
async def test_a_restarted_session_with_no_record_keeps_the_plain_messages(state):
    plain = await _unreachable(9876, r"^Cannot reach Blender at 127\.0\.0\.1:9876.*add-on")
    assert "blender" not in (plain.details or {})
    _record(state)
    known = await _unreachable(9876, r"is gone and did not stop.*Cannot reach Blender at")
    assert known.retryable is True and known.details["blender"]["last_rss_mb"] == 9800.0
