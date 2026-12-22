"""Engine adapters without an engine: permission, limits, and what counts as a finding."""

import stat
import sys

import pytest

from blender_mcp_server.pipeline import api, engines, library
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import policy, protocol

from .test_pipeline import ANY_PATH, FakeBlender, build
from .test_pipeline_assets import ROLES, fixed_blender_version, host  # noqa: F401

SEEN = {
    "size": [1.0, 2.0, 0.5],
    "without_material": [],
    "materials": ["Oak"],
    "clips": {"walk": {"seconds": 1, "loops": True, "moves": True}},
    "colliders": [{"name": "Crate", "shape": "BoxShape3D"}],
    "skeletons": [],
    "triangles": 12,
}


def program(path, body):
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class MockEngine:
    formats = (".glb", ".png")

    def __init__(self, seen):
        self.seen, self.files = seen, {}

    async def version(self, binary):
        return "1.2"

    async def check(self, binary, files, folder):
        self.files = {name: path.read_bytes() for name, path in files.items()}
        assert folder.is_dir()
        report = {name: self.seen if name.endswith(".glb") else {"pixels": [8, 8]} for name in files}
        return {"files": report, "errors": [], "import_seconds": 0.1}


@pytest.mark.parametrize(
    "change, expect, check",
    [
        ({}, {"size": [1, 0.5, 2], "materials": ["Oak"], "clips": ["walk"], "colliders": 1}, None),
        ({}, {"size": [1, 0.5, 3]}, "engine-scale"),
        ({"size": [1, 0.5, 2]}, {"size": [1, 0.5, 2]}, "engine-orientation"),
        ({"without_material": ["Lid"]}, {}, "engine-materials"),
        ({}, {"materials": ["Iron"]}, "engine-materials"),
        ({}, {"clips": ["run"]}, "engine-animation"),
        ({"clips": {"walk": {"moves": False}}}, {}, "engine-animation"),
        ({}, {"colliders": 2}, "engine-collision"),
        ({}, {"skeleton": True}, "engine-skeleton"),
        ({}, {"max_triangles": 11}, "engine-triangles"),
        ({"error": "Godot could not import it as a scene"}, {}, "engine-import"),
    ],
)
def test_each_difference_is_a_finding(change, expect, check):
    found = [item["check"] for item in engines.judge("crate.glb", {**SEEN, **change}, expect)]
    assert found == ([check] if check else [])


def test_engines_are_off_until_a_person_names_the_program(tmp_path, monkeypatch):
    with pytest.raises(PermissionError, match="engine_binaries"):
        engines.find(policy.Policy(), "godot")
    with pytest.raises(protocol.UnsupportedError, match="No adapter"):
        engines.find(policy.Policy(), "doom")
    with pytest.raises(protocol.MissingResourceError):
        engines.find(policy.Policy(engine_binaries=(str(tmp_path / "godot"),)), "godot")
    binary = program(tmp_path / "Godot_v4", "")
    assert engines.find(policy.Policy(engine_binaries=(binary,)), "godot")[1] == binary
    monkeypatch.delenv(policy.POLICY_ENV, raising=False)
    monkeypatch.setenv(policy.ENGINES_ENV, f"relative/godot:{binary}")
    assert policy.Policy.load().engine_binaries == (binary,)
    config = tmp_path / "policy.json"
    config.write_text('{"engine_binaries": ["godot"]}')
    monkeypatch.setenv(policy.POLICY_ENV, str(config))
    with pytest.raises(ValueError, match="absolute"):
        policy.Policy.load()


@pytest.mark.asyncio
async def test_a_hung_engine_is_stopped_and_a_silent_one_reported(tmp_path, monkeypatch):
    slow = program(tmp_path / "godot-slow", "import time; time.sleep(60)")
    with pytest.raises(protocol.RequestTimeoutError, match="did not finish in 0.5s"):
        await engines._run([slow], 0.5, tmp_path)
    old = program(tmp_path / "godot-old", "print('3.5.stable')")
    with pytest.raises(protocol.UnsupportedError, match="needs Godot 4"):
        await engines.Godot().version(old)
    mute = program(tmp_path / "godot-mute", "print('ERROR: no display')")
    with pytest.raises(protocol.BridgeError, match="ERROR: no display"):
        await engines.Godot().check(mute, {}, tmp_path)


@pytest.mark.asyncio
async def test_evidence_names_the_run_and_the_exact_files_it_is_about(tmp_path, monkeypatch):
    registry = Registry.create(tmp_path / "project")
    library.create(registry, "template", "shield", ROLES, None, ANY_PATH)
    library.create(registry, "asset", "buckler", {"template": "shield"}, None, ANY_PATH)
    executor = FakeBlender(policy.Policy(transports=("headless",), engine_binaries=(program(tmp_path / "mock", ""),)))
    engine = MockEngine(SEEN)
    monkeypatch.setitem(engines.ADAPTERS, "mock", engine)

    async def act(action, **data):
        return await api.asset_action(host(executor), registry, ANY_PATH, action, "buckler", None, data, 20, 0)

    with pytest.raises(protocol.BridgeError, match="no successful build"):
        await act("engine_check", engine="mock")
    _, run = await build(registry, "buckler", executor)
    before = {path: path.read_bytes() for path in registry.path("artifacts").rglob("*") if path.is_file()}
    report = await act("engine_check", engine="mock", expect={"max_triangles": 5})
    assert not report["ok"] and report["run"] == run
    source = report["sources"]["game_mesh-default.glb"]
    current = {item["representation"]: item for item in (await act("representations"))["representations"]}
    assert source["representation"] == "game_mesh:default" and current["game_mesh:default"]["state"] == "available"
    assert engine.files["game_mesh-default.glb"] == registry.path(current["game_mesh:default"]["path"]).read_bytes()
    [kept] = (await act("evidence"))["evidence"]
    assert kept["status"] == "problems" and kept["findings"][0]["check"] == "engine-triangles"
    assert before == {path: path.read_bytes() for path in before}
    with pytest.raises(protocol.InvalidArgumentsError, match="'expect' takes"):
        await act("engine_check", engine="mock", expect={"fps": 60})
