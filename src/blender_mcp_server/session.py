"""What happened to Blender, read from the record its bridge keeps while it runs.

The add-on rewrites ``session-<port>.json`` next to the auth token every few seconds and removes it on a clean stop.
A record whose process no longer exists therefore means Blender went away without stopping the bridge. This module
only reads that file, and only for a Blender on this machine. Every figure is the last one the bridge wrote.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
MAX_RECORD_BYTES = 64 * 1024


def session_file(port: int) -> Path:
    token = os.environ.get("BLENDER_MCP_TOKEN_FILE")
    directory = Path(token).expanduser().parent if token else Path.home() / ".blender-mcp"
    return directory / f"session-{port}.json"


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists and belongs to someone else
    return not _exited_but_not_collected(pid)


def _read_state(pid: int) -> str | None:
    """The scheduler state letter from /proc (R, S, Z for a zombie, ...), or None where /proc has no such process."""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0]  # after the command name, which may hold ')' itself
    except (OSError, IndexError):
        return None


def _exited_but_not_collected(pid: int) -> bool:
    """A process that has died but whose parent has not waited for it still answers signal 0 on Linux. That is how a
    Blender that crashed under a test harness or a launcher would be reported as 'still running'."""
    return _read_state(pid) in {"Z", "X"}


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds} s ago"
    if seconds < 5400:
        return f"{seconds // 60} min ago"
    return f"{seconds // 3600} h ago"


def _autosave(record: dict[str, Any]) -> tuple[str, float] | None:
    """Blender's own autosave of the dead process, which holds the unsaved work, if it left one."""
    pid, folder = record.get("pid"), record.get("temp_dir")
    if not isinstance(pid, int) or not isinstance(folder, str) or not os.path.isdir(folder):
        return None
    found = []
    for pattern in (f"{pid}_autosave.blend", f"*_{pid}_autosave.blend"):
        for path in glob.glob(os.path.join(glob.escape(folder), pattern)):
            with contextlib.suppress(OSError):
                found.append((os.path.getmtime(path), path))
    return (max(found)[1], max(found)[0]) if found else None


def read_record(port: int) -> dict[str, Any] | None:
    try:
        path = session_file(port)
        if path.stat().st_size > MAX_RECORD_BYTES:
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and isinstance(record.get("pid"), int) else None


def explain_lost_blender(host: str, port: int, *, now: float | None = None) -> tuple[str, dict[str, Any]] | None:
    """A sentence for the client and the facts behind it, or None when nothing is known about this Blender."""
    if host not in LOCAL_HOSTS:
        return None
    record = read_record(port)
    if record is None:
        return None
    now = time.time() if now is None else now
    pid = record["pid"]
    rss = record.get("rss_mb")
    seen = record.get("updated") if isinstance(record.get("updated"), (int, float)) else None
    held = f" holding {rss / 1024:.1f} GB" if isinstance(rss, (int, float)) else ""
    when = f", last heard from {_age(now - seen)}" if seen is not None else ""
    facts: dict[str, Any] = {"pid": pid, "last_rss_mb": rss, "last_seen": seen, "renders": record.get("renders")}
    if process_alive(pid):
        facts["process"] = "running"
        return (
            f"Blender (process {pid}) is still running{held}{when}, so it may be busy or its bridge was stopped. "
            "Retry in a moment, or call blender_status with reconnect=true.",
            facts,
        )
    facts["process"] = "gone"
    parts = [f"Blender (process {pid}) is gone and did not stop its bridge cleanly{when}."]
    if isinstance(rss, (int, float)) and rss >= 4096:
        parts.append(f"It last reported{held.replace(' holding', '')} resident, so running out of memory is likely.")
    saved, saved_at = record.get("file"), record.get("saved")
    if isinstance(saved, str):
        facts["file"] = saved
        age = f", saved {_age(now - saved_at)}" if isinstance(saved_at, (int, float)) else ""
        parts.append(f"Last file: {saved}{age}.")
    autosave = _autosave(record)
    if autosave is not None:
        facts["autosave"] = autosave[0]
        parts.append(f"Autosave: {autosave[0]} ({_age(now - autosave[1])}).")
    parts.append(
        "Start Blender, enable the bridge, then open the file with blender_project_open"
        + (" (the autosave holds work the file does not)." if autosave is not None else ".")
    )
    return " ".join(parts), facts
