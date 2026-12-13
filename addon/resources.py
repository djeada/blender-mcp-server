"""Process memory, a warning for memory that keeps growing, and the session file the server reads after a crash.

Everything here is best effort: a platform that cannot report a figure reports None for it.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
import time

import bpy

from .auth import token_file_path

MB = 1024 * 1024
GROWTH_MB = 1500  # resident memory this far over its starting point, after several renders, is worth a warning
GROWTH_RENDERS = 3
LOW_FREE_MB = 2048
SESSION_INTERVAL = 5.0  # seconds between writes of the session file while requests keep arriving


# --- memory: begin


def process_memory() -> dict:
    """Resident and peak memory of this process in MB. Linux and Windows report both; elsewhere only the peak."""
    rss = peak = None
    if sys.platform.startswith("linux"):
        with (
            contextlib.suppress(OSError, ValueError, IndexError),
            open("/proc/self/status", encoding="ascii") as handle,
        ):
            for line in handle:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) / 1024
                elif line.startswith("VmHWM:"):
                    peak = int(line.split()[1]) / 1024
    elif sys.platform == "win32":
        with contextlib.suppress(Exception):
            rss, peak = _windows_memory()
    if peak is None:
        with contextlib.suppress(Exception):
            import resource

            usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            peak = usage / MB if sys.platform == "darwin" else usage / 1024  # bytes on macOS, kilobytes elsewhere
    return {"rss_mb": None if rss is None else round(rss, 1), "peak_mb": None if peak is None else round(peak, 1)}


def _windows_memory() -> tuple[float, float]:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]  # only called on Windows
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(  # type: ignore[attr-defined]
        kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    )
    if not ok:
        raise OSError("GetProcessMemoryInfo failed")
    return counters.WorkingSetSize / MB, counters.PeakWorkingSetSize / MB


# --- memory: end


def available_memory_mb() -> float | None:
    """Memory the system could give a new allocation, or None where this cannot be read."""
    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError, ValueError, IndexError), open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return round(int(line.split()[1]) / 1024, 1)
    return None


class Watch:
    """Counts renders and compares resident memory with where it started."""

    def __init__(self):
        self.started = time.time()
        self.baseline_mb: float | None = None
        self.renders = 0
        self._lock = threading.Lock()

    def note_render(self) -> None:
        with self._lock:
            self.renders += 1

    def snapshot(self) -> dict:
        memory = process_memory()
        with self._lock:
            if self.baseline_mb is None and memory["rss_mb"] is not None:
                self.baseline_mb = memory["rss_mb"]
            renders, baseline = self.renders, self.baseline_mb
        free = available_memory_mb()
        report = {**memory, "baseline_mb": baseline, "renders": renders, "available_mb": free}
        warnings = []
        rss = memory["rss_mb"]
        if rss is not None and baseline is not None and renders >= GROWTH_RENDERS and rss - baseline >= GROWTH_MB:
            warnings.append(
                f"Blender holds {rss / 1024:.1f} GB, {(rss - baseline) / 1024:.1f} GB more than when the bridge "
                f"started, after {renders} renders. Save, restart Blender and render with transport='headless'."
            )
        if free is not None and free < LOW_FREE_MB:
            warnings.append(f"Only {free / 1024:.1f} GB of memory is free on this machine.")
        if warnings:
            report["warnings"] = warnings
        return report


WATCH = Watch()


def session_path(port: int) -> str:
    return os.path.join(os.path.dirname(token_file_path()), f"session-{port}.json")


_written = {"at": 0.0}


def write_session(port: int, *, force: bool = False) -> None:
    """Record who is serving this port, so a client that loses the connection can say what happened to Blender.

    Best effort: whatever goes wrong here must never fail the request that triggered it."""
    now = time.time()
    if not force and now - _written["at"] < SESSION_INTERVAL:
        return
    _written["at"] = now
    with contextlib.suppress(Exception):
        path = session_path(port)
        saved = bpy.data.filepath
        record = {
            "pid": os.getpid(),
            "port": port,
            "blender_version": str(bpy.app.version_string),
            "started": WATCH.started,
            "updated": now,
            "file": saved or None,
            "saved": os.path.getmtime(saved) if saved and os.path.isfile(saved) else None,
            "temp_dir": bpy.app.tempdir or tempfile.gettempdir(),
            "renders": WATCH.renders,
            **process_memory(),
        }
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".session-", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(record, handle)
            os.replace(temporary, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)


def clear_session(port: int) -> None:
    """A clean stop leaves no record, so a record whose process is gone means Blender did not shut down cleanly."""
    with contextlib.suppress(Exception):
        path = session_path(port)
        with open(path, encoding="utf-8") as handle:
            if json.load(handle).get("pid") != os.getpid():
                return  # another Blender took over this port
        os.unlink(path)
