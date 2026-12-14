"""Process memory, the render-growth warning and the session file a crashed bridge leaves behind."""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def resources(addon_module, mock_bpy, monkeypatch, tmp_path):
    import importlib

    module = importlib.import_module("addon.resources")
    monkeypatch.setenv("BLENDER_MCP_TOKEN_FILE", str(tmp_path / "state" / "token"))
    mock_bpy.app.version_string = "5.0.0"
    mock_bpy.app.tempdir = str(tmp_path / "blender-temp")
    mock_bpy.data.filepath = str(tmp_path / "scene.blend")
    (tmp_path / "scene.blend").write_bytes(b"BLEND")
    module._written["at"] = 0.0
    module._gpu.update(at=-1e9, found=[])  # no reading carried over from another test
    monkeypatch.setattr(module.glob, "glob", lambda pattern: [])  # and no real amdgpu card
    return module


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_this_process_reports_resident_and_peak_memory(resources):
    memory = resources.process_memory()
    assert memory["rss_mb"] > 5 and memory["peak_mb"] >= memory["rss_mb"] - 1
    block = bytearray(200 * 1024 * 1024)
    block[::4096] = b"x" * len(block[::4096])  # touch every page so the memory is really resident
    assert resources.process_memory()["rss_mb"] >= memory["rss_mb"] + 150
    del block


def test_a_platform_that_cannot_read_memory_reports_none(resources, monkeypatch):
    monkeypatch.setattr(sys, "platform", "plan9")
    monkeypatch.setitem(sys.modules, "resource", None)  # import fails
    assert resources.process_memory() == {"rss_mb": None, "peak_mb": None}
    assert resources.available_memory_mb() is None


def _fake(resources, monkeypatch, rss, free=64000.0):
    monkeypatch.setattr(resources, "process_memory", lambda: {"rss_mb": rss[0], "peak_mb": rss[0] + 50})
    monkeypatch.setattr(resources, "available_memory_mb", lambda: free)


def test_growth_after_several_renders_warns_and_a_quiet_session_does_not(resources, monkeypatch):
    rss = [3000.0]
    _fake(resources, monkeypatch, rss)
    watch = resources.Watch()
    first = watch.snapshot()
    assert first["baseline_mb"] == 3000.0 and first["renders"] == 0 and "warnings" not in first

    rss[0] = 9000.0  # big, but nothing was rendered: the scene may simply have grown
    assert "warnings" not in watch.snapshot()
    for _ in range(2):
        watch.note_render()
    assert "warnings" not in watch.snapshot()  # two renders are not a pattern yet
    watch.note_render()
    warned = watch.snapshot()
    assert warned["renders"] == 3 and len(warned["warnings"]) == 1
    assert "8.8 GB" in warned["warnings"][0] and "5.9 GB more" in warned["warnings"][0]
    assert "transport='headless'" in warned["warnings"][0]

    rss[0] = 3000.0 + resources.GROWTH_MB - 1  # just under the line
    assert "warnings" not in watch.snapshot()
    rss[0] = 3000.0 + resources.GROWTH_MB
    assert "warnings" in watch.snapshot()


def test_low_free_memory_warns_whatever_blender_holds(resources, monkeypatch):
    _fake(resources, monkeypatch, [500.0], free=900.0)
    report = resources.Watch().snapshot()
    assert report["warnings"] == ["Only 0.9 GB of memory is free on this machine."]
    _fake(resources, monkeypatch, [500.0], free=None)  # unknown on this platform: no claim either way
    assert "warnings" not in resources.Watch().snapshot()


def test_the_session_file_names_the_process_and_the_saved_file(resources, tmp_path):
    resources.write_session(9876, force=True)
    path = tmp_path / "state" / "session-9876.json"
    assert resources.session_path(9876) == str(path) and (path.stat().st_mode & 0o077) == 0
    record = json.loads(path.read_text())
    assert record["pid"] == os.getpid() and record["port"] == 9876 and record["blender_version"] == "5.0.0"
    assert record["file"] == str(tmp_path / "scene.blend") and record["saved"] == pytest.approx(
        (tmp_path / "scene.blend").stat().st_mtime
    )
    assert record["temp_dir"] == str(tmp_path / "blender-temp") and record["renders"] == 0
    assert "rss_mb" in record and "updated" in record


def test_requests_do_not_rewrite_the_session_file_more_than_every_few_seconds(resources, tmp_path):
    path = tmp_path / "state" / "session-9876.json"
    resources.write_session(9876, force=True)
    first = json.loads(path.read_text())["updated"]
    resources.write_session(9876)  # too soon
    assert json.loads(path.read_text())["updated"] == first
    resources._written["at"] -= resources.SESSION_INTERVAL + 1
    resources.write_session(9876)
    assert json.loads(path.read_text())["updated"] > first


def test_a_clean_stop_removes_the_record_and_another_blenders_record_stays(resources, tmp_path):
    path = tmp_path / "state" / "session-9876.json"
    resources.write_session(9876, force=True)
    resources.clear_session(9876)
    assert not path.exists()
    resources.clear_session(9876)  # nothing there: not an error

    path.write_text(json.dumps({"pid": os.getpid() + 1}))  # a different Blender serves this port now
    resources.clear_session(9876)
    assert path.exists()


def test_an_unwritable_state_directory_never_breaks_a_request(resources, monkeypatch, tmp_path):
    monkeypatch.setenv("BLENDER_MCP_TOKEN_FILE", str(tmp_path / "scene.blend" / "token"))  # a file, not a folder
    resources.write_session(9876, force=True)  # no exception


CARDS = "00000000:01:00.0, NVIDIA GeForce RTX 5060, 383, 8151\n00000000:02:00.0, NVIDIA RTX A2000, 5200.5, 6138\n"


def _nvidia(resources, monkeypatch, cards=CARDS, apps="", calls=None):
    monkeypatch.setattr(resources.shutil, "which", lambda name: "/usr/bin/nvidia-smi")

    def run(command, **kwargs):
        if calls is not None:
            calls.append(command)
        text = cards if any("--query-gpu" in part for part in command) else apps
        return SimpleNamespace(returncode=0, stdout=text)

    monkeypatch.setattr(resources.subprocess, "run", run)


def test_gpu_memory_lists_each_nvidia_card_and_what_this_process_holds_on_it(resources, monkeypatch):
    apps = f"00000000:02:00.0, {os.getpid()}, 1800\n00000000:02:00.0, {os.getpid()}, 200\n00000000:01:00.0, 1, 90\n"
    _nvidia(resources, monkeypatch, apps=apps)
    assert resources.gpu_memory() == [
        {"name": "NVIDIA GeForce RTX 5060", "used_mb": 383, "total_mb": 8151, "blender_mb": None},
        {
            "name": "NVIDIA RTX A2000",
            "used_mb": 5200,
            "total_mb": 6138,
            "blender_mb": 2000,
        },  # another process's 90 MB is not ours
    ]


def test_a_driver_that_does_not_say_what_a_process_holds_still_reports_the_card(resources, monkeypatch):
    _nvidia(resources, monkeypatch, apps=f"00000000:01:00.0, {os.getpid()}, [N/A]\n")
    card = resources.gpu_memory()[0]
    assert card["used_mb"] == 383 and card["blender_mb"] is None


def test_the_status_carries_the_gpu_and_warns_when_little_video_memory_is_left(resources, monkeypatch):
    _fake(resources, monkeypatch, [1000.0])
    _nvidia(resources, monkeypatch)
    report = resources.Watch().snapshot()
    assert [card["name"] for card in report["gpu"]] == ["NVIDIA GeForce RTX 5060", "NVIDIA RTX A2000"]
    assert len(report["warnings"]) == 1  # the A2000 has 0.9 GB left; the 5060 has 7.6
    assert "NVIDIA RTX A2000 has 0.9 GB of 6.0 GB video memory free" in report["warnings"][0]
    assert "device='cpu'" in report["warnings"][0]


def test_a_gpu_reading_is_reused_for_a_few_seconds_and_then_read_again(resources, monkeypatch):
    calls: list = []
    _nvidia(resources, monkeypatch, calls=calls)
    resources.gpu_memory()
    first = len(calls)
    resources.gpu_memory()
    assert len(calls) == first  # polling the status does not start nvidia-smi each time
    resources._gpu["at"] -= resources.GPU_REUSE + 1
    resources.gpu_memory()
    assert len(calls) == 2 * first


def test_without_a_tool_or_a_card_nothing_is_reported_and_looking_again_waits(resources, monkeypatch):
    seen: list = []
    monkeypatch.setattr(resources.shutil, "which", lambda name: seen.append(name))
    assert resources.gpu_memory() == [] and "gpu" not in resources.Watch().snapshot()
    resources.gpu_memory()
    assert len(seen) == 1  # an absent tool is not searched for on every status call


@pytest.mark.parametrize(
    "failure", [subprocess.TimeoutExpired("nvidia-smi", 3), OSError("gone"), subprocess.CalledProcessError(9, "x")]
)
def test_a_failing_nvidia_smi_never_breaks_the_status(resources, monkeypatch, failure):
    monkeypatch.setattr(resources.shutil, "which", lambda name: "/usr/bin/nvidia-smi")

    def run(command, **kwargs):
        raise failure

    monkeypatch.setattr(resources.subprocess, "run", run)
    assert resources.gpu_memory() == []


def test_a_nonzero_exit_or_garbled_lines_give_no_cards(resources, monkeypatch):
    _nvidia(resources, monkeypatch, cards="not,csv\n,,,\n")
    assert resources.gpu_memory() == []
    monkeypatch.setattr(resources.subprocess, "run", lambda command, **kwargs: SimpleNamespace(returncode=9, stdout=""))
    resources._gpu["at"] = -1e9
    assert resources.gpu_memory() == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="amdgpu reports through /sys on Linux")
def test_an_amd_card_is_read_from_sysfs_when_there_is_no_nvidia_tool(resources, monkeypatch, tmp_path):
    device = tmp_path / "card1" / "device"
    device.mkdir(parents=True)
    (device / "mem_info_vram_used").write_text(str(3 * 1024**3))
    (device / "mem_info_vram_total").write_text(str(16 * 1024**3))
    other = tmp_path / "card0" / "device"  # an integrated card that reports nothing
    other.mkdir(parents=True)
    monkeypatch.setattr(resources.shutil, "which", lambda name: None)
    monkeypatch.setattr(resources.glob, "glob", lambda pattern: [str(other), str(device)])
    assert resources.gpu_memory() == [{"name": "card1", "used_mb": 3072, "total_mb": 16384, "blender_mb": None}]
