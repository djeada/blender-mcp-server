"""A per-call memory limit on a headless Blender, enforced by the kernel through a systemd user scope.

Needs Linux with a working `systemd-run --user`; skipped elsewhere.
"""

import asyncio
import shutil
import subprocess
import sys
import time

import pytest

from blender_mcp_server.headless import HeadlessBlenderExecutor
from blender_mcp_server.shared import policy, protocol
from tests.integration.test_blender_bridge import BLENDER, pytestmark  # noqa: F401 - shared gate


def _scopes_work():
    if not sys.platform.startswith("linux") or shutil.which("systemd-run") is None:
        return False
    try:
        done = subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=512M", "true"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


needs_scopes = pytest.mark.skipif(not _scopes_work(), reason="needs Linux with `systemd-run --user --scope`")

_LIMIT = """
import re
with open('/proc/self/cgroup') as handle:
    path = re.search(r'^0::(.*)$', handle.read(), re.M).group(1)
with open('/sys/fs/cgroup' + path + '/memory.max') as handle:
    __result__ = handle.read().strip()
"""

_GREEDY = """
block = bytearray(args['megabytes'] * 1024 * 1024)
for offset in range(0, len(block), 4096):
    block[offset] = 1  # touch every page: only memory that is really used counts against the limit
__result__ = len(block)
"""


def _executor():
    return HeadlessBlenderExecutor(BLENDER, policy.Policy(transports=("headless",)))


def _run(code, **more):
    return asyncio.run(_executor().execute(code=code, timeout_seconds=120, **more))


@needs_scopes
def test_the_kernel_limit_of_the_scope_is_the_one_the_call_asked_for():
    limited = _run(_LIMIT, max_memory_mb=1500)
    assert limited["error"] is None and limited["result"] == str(1500 * 1024 * 1024)
    free = _run(_LIMIT)
    assert free["result"] != str(1500 * 1024 * 1024)  # asking once does not cap what comes after


@needs_scopes
def test_a_script_that_uses_more_than_the_limit_is_stopped_and_the_message_names_the_limit():
    began = time.monotonic()
    with pytest.raises(protocol.BridgeError) as error:
        _run(_GREEDY, args={"megabytes": 3000}, max_memory_mb=700)
    assert "killed (signal 9)" in str(error.value) and "max_memory_mb, is 700 MB" in str(error.value)
    assert error.value.details == {"signal": 9, "memory_cap_mb": 700}
    assert time.monotonic() - began < 90
    # the same script is fine when it fits the limit, so it was the limit that stopped it
    fitted = _run(_GREEDY, args={"megabytes": 100}, max_memory_mb=1500)
    assert fitted["error"] is None and fitted["result"] == 100 * 1024 * 1024


@needs_scopes
def test_a_call_cannot_lift_the_limit_the_server_was_started_with(monkeypatch):
    monkeypatch.setenv("BLENDER_MCP_HEADLESS_MEMORY_MB", "900")
    assert _run(_LIMIT, max_memory_mb=4000)["result"] == str(900 * 1024 * 1024)
    assert _run(_LIMIT, max_memory_mb=600)["result"] == str(600 * 1024 * 1024)
    assert _run(_LIMIT)["result"] == str(900 * 1024 * 1024)  # the server's own limit applies to every call
