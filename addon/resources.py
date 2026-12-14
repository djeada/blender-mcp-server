"""Process memory, a warning for memory that keeps growing, and the session file the server reads after a crash.

Everything here is best effort: a platform that cannot report a figure reports None for it.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import shutil
import subprocess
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
LOW_GPU_FREE_MB = 1024
GPU_REUSE = 5.0  # seconds a GPU reading is reused, so polling the status does not start a process each time
GPU_RETRY = 60.0  # seconds before looking again after a tool was missing or failed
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


_gpu: dict = {"at": -1e9, "found": []}


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None  # nvidia-smi prints [N/A] or [Not Supported] when a driver does not say


def _smi(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=3, check=False)  # noqa: S603


def _nvidia_memory() -> list[dict]:
    """Memory of each NVIDIA GPU and what this process holds on it, from nvidia-smi."""
    tool = shutil.which("nvidia-smi")
    if tool is None:
        return []
    base = [tool, "--format=csv,noheader,nounits"]
    cards = _smi([*base, "--query-gpu=pci.bus_id,name,memory.used,memory.total"])
    if cards.returncode != 0:
        return []
    mine: dict[str, float] = {}
    apps = _smi([*base, "--query-compute-apps=gpu_bus_id,pid,used_memory"])
    if apps.returncode == 0:
        for line in apps.stdout.splitlines():
            bus, _, rest = line.partition(",")
            pid, _, used = (part.strip() for part in rest.partition(","))
            if pid == str(os.getpid()) and (value := _number(used)) is not None:
                mine[bus.strip()] = mine.get(bus.strip(), 0.0) + value
    found = []
    for line in cards.stdout.splitlines():
        fields = [part.strip() for part in line.split(",")]
        if len(fields) < 4:
            continue
        bus, name, used_mb, total_mb = fields[0], fields[1], _number(fields[2]), _number(fields[3])
        if bus and used_mb is not None and total_mb:
            found.append({"name": name, "used_mb": used_mb, "total_mb": total_mb, "blender_mb": mine.get(bus)})
    return found


def _amd_memory() -> list[dict]:
    """Video memory of each amdgpu device, which Linux lists under /sys without any tool."""
    found = []
    for device in sorted(glob.glob("/sys/class/drm/card[0-9]*/device")):
        with contextlib.suppress(OSError, ValueError):
            counts = []
            for name in ("mem_info_vram_used", "mem_info_vram_total"):
                with open(os.path.join(device, name), encoding="ascii") as handle:
                    counts.append(int(handle.read()) / MB)
            if counts[1] > 0:
                found.append(
                    {
                        "name": os.path.basename(os.path.dirname(device)),
                        "used_mb": round(counts[0], 1),
                        "total_mb": round(counts[1], 1),
                        "blender_mb": None,
                    }
                )
    return found


def gpu_memory() -> list[dict]:
    """Used and total video memory per GPU, for NVIDIA through nvidia-smi and AMD through sysfs on Linux.

    Blender's Python API does not report it. Anything else, a missing tool or a slow one gives an empty list, and a
    reading is reused for a few seconds."""
    now = time.monotonic()
    found: list[dict] = _gpu["found"]
    if now - _gpu["at"] < (GPU_REUSE if found else GPU_RETRY):
        return found
    found = []
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        found = _nvidia_memory()
    if not found and sys.platform.startswith("linux"):
        found = _amd_memory()
    for card in found:
        card["used_mb"], card["total_mb"] = round(card["used_mb"]), round(card["total_mb"])
        if card["blender_mb"] is not None:
            card["blender_mb"] = round(card["blender_mb"])
    _gpu.update(at=now, found=found)
    return found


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
        gpus = gpu_memory()
        if gpus:
            report["gpu"] = gpus
        warnings = []
        rss = memory["rss_mb"]
        if rss is not None and baseline is not None and renders >= GROWTH_RENDERS and rss - baseline >= GROWTH_MB:
            warnings.append(
                f"Blender holds {rss / 1024:.1f} GB, {(rss - baseline) / 1024:.1f} GB more than when the bridge "
                f"started, after {renders} renders. Save, restart Blender and render with transport='headless'."
            )
        if free is not None and free < LOW_FREE_MB:
            warnings.append(f"Only {free / 1024:.1f} GB of memory is free on this machine.")
        for card in gpus:
            if card["total_mb"] - card["used_mb"] < LOW_GPU_FREE_MB:
                warnings.append(
                    f"{card['name']} has {(card['total_mb'] - card['used_mb']) / 1024:.1f} GB of "
                    f"{card['total_mb'] / 1024:.1f} GB video memory free: a GPU render may fail. Use device='cpu', "
                    "or lower the resolution and texture sizes."
                )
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
