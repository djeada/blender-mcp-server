"""blender_pipeline_asset through a real MCP session and a real headless Blender, on the RPG example's shield.

BLENDER_MCP_INTEGRATION=1 pytest tests/integration/test_pipeline_asset_tool.py --no-cov
"""

import asyncio
import hashlib
import json
import shutil
import struct
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from blender_mcp_server.app import mcp
from blender_mcp_server.capabilities import Exposure
from blender_mcp_server.pipeline import library
from blender_mcp_server.recipes import RECIPE_PATH
from tests.integration.test_blender_bridge import BLENDER, pytestmark  # noqa: F401 - shared gate

SHIELD = "guard-shield"


@pytest.fixture
def project(tmp_path, monkeypatch):
    godot = shutil.which("godot")
    policy = {
        "transports": ["headless"],
        "allow_python": True,
        "allow_inline_code": False,
        "script_roots": [str(RECIPE_PATH)],
        "output_roots": [str(tmp_path)],
        "engine_binaries": [str(Path(godot).resolve())] if godot else [],
    }
    (tmp_path / "policy.json").write_text(json.dumps(policy))
    monkeypatch.setenv("BLENDER_MCP_POLICY_FILE", str(tmp_path / "policy.json"))
    monkeypatch.setenv("BLENDER_BIN", BLENDER)
    previous, mcp.exposure = mcp.exposure, Exposure.create("full")
    yield tmp_path / "project"
    mcp.exposure = previous


@asynccontextmanager
async def session(project):
    async with create_connected_server_and_client_session(mcp) as client:

        async def call(tool, action, *, fails=None, **arguments):
            arguments = {"project": str(project), "action": action, **arguments}
            result = await client.call_tool(f"blender_pipeline_{tool}", arguments)
            text = "".join(getattr(item, "text", "") for item in result.content)
            assert result.isError is (fails is not None), text
            if fails is not None:
                assert fails in text
                return text
            return json.loads(text)

        yield call


async def _prepared(call):
    await call("project", "init", name="Test")
    for item in library.example("rpg-pack", None)["definitions"]:
        if item["kind"] != "asset" or item["id"] in (SHIELD, "iron-sword"):
            await call("library", "create", kind=item["kind"], id=item["id"], data=item["data"])


async def _wait(call, runs):
    for run in runs:
        for _ in range(600):
            status = await call("run", "status", run=run)
            if status["status"] not in ("queued", "running", "pending"):
                break
            await asyncio.sleep(0.1)
        assert status["status"] == "succeeded", status


async def _build(call, *assets):
    await _wait(call, [item["run"] for item in (await call("run", "start", assets=list(assets)))["runs"]])


async def _files(call, project, asset):
    listed = (await call("asset", "representations", asset=asset))["representations"]
    assert {item["state"] for item in listed} == {"available"}, listed
    return {
        item["representation"]: hashlib.sha256((project / item["path"]).read_bytes()).hexdigest() for item in listed
    }


def _materials(path):
    data = path.read_bytes()
    document = json.loads(data[20 : 20 + struct.unpack_from("<I", data, 12)[0]])
    return {item["name"]: item["pbrMetallicRoughness"] for item in document["materials"]}


def test_a_saved_revision_can_be_compared_pictured_and_brought_back(project):
    async def scenario():
        async with session(project) as call:
            await _prepared(call)
            await _build(call, SHIELD, "iron-sword")
            sword = await _files(call, project, "iron-sword")
            first = await call("asset", "snapshot", asset=SHIELD, data={"note": "Blue"})
            paint = (await call("library", "get", kind="resource", id="guild-paint"))["data"]
            changed = {**paint, "color": [0.4, 0.02, 0.02]}
            await call("library", "update", kind="resource", id="guild-paint", data=changed)
            state = {item["asset"]: item["state"] for item in (await call("run", "stale"))["assets"]}
            assert state == {SHIELD: "stale", "iron-sword": "current"}
            rebuilt = await call("run", "rebuild")
            assert [item["asset"] for item in rebuilt["runs"]] == [SHIELD]
            await _wait(call, [rebuilt["runs"][0]["run"]])
            assert await _files(call, project, "iron-sword") == sword
            second = await call("asset", "snapshot", asset=SHIELD, data={"note": "Red"})

            report = await call(
                "asset",
                "diff",
                asset=SHIELD,
                data={"from": first["revision"], "to": second["revision"], "render": True},
            )
            assert "guild-paint" in json.dumps(report["contents"]["materials"]), report["contents"]
            assert {"kind": "resource", "id": "guild-paint", "from": 1, "to": 2} in report["dependencies"]
            assert Path(report["pictures"]["output"]).stat().st_size > 5000

            restored = await call("asset", "restore", asset=SHIELD, data={"revision": first["revision"]})
            folder = Path(restored["directory"])
            assert (folder / "scene.blend").is_file()
            # The published files are still the red ones: restoring to a branch replaces nothing.
            models = list((project / "artifacts" / SHIELD).glob("*/model/item.glb"))
            colours = {tuple(round(v, 2) for v in _materials(m)["guild-paint"]["baseColorFactor"][:3]) for m in models}
            assert (0.4, 0.02, 0.02) in colours

    asyncio.run(scenario())


def test_twelve_shields_share_exact_materials_and_the_chosen_one_is_promoted(project):
    async def scenario():
        async with session(project) as call:
            await _prepared(call)
            await _build(call, SHIELD)
            before = await _files(call, project, SHIELD)
            await call(
                "asset", "explore", asset=SHIELD, data={"axes": {"nonsense": [1, 2]}}, fails="no parameter 'nonsense'"
            )
            axes = {"style": ["round", "heater", "kite", "tower"], "emblem": ["cross", "chevron", "star"]}
            made = await call("asset", "explore", asset=SHIELD, data={"axes": axes, "count": 12, "seed": 1})
            values = [(item["values"]["style"], item["values"]["emblem"]) for item in made["variants"]]
            assert len(set(values)) == 12
            await _wait(call, [item["run"] for item in made["variants"]])
            assert await _files(call, project, SHIELD) == before  # the source did not move
            paints = {
                json.dumps(_materials(path)["guild-paint"], sort_keys=True)
                for item in made["variants"]
                for path in (project / "artifacts" / item["asset"]).glob("*/model/item.glb")
            }
            assert len(paints) == 1
            sheet = await call("asset", "variant_sheet", asset=SHIELD, data={"file": "icon/item_Item_128.png"})
            assert Path(sheet["output"]).stat().st_size > 20000
            await call("asset", "judge", asset=SHIELD, data={"verdicts": {"1": "rejected", "2": "approved"}})
            await call("asset", "promote", asset=SHIELD, data={"number": 1}, fails="rejected")
            chosen = await call("asset", "promote", asset=SHIELD, data={"number": 2})
            now = (await call("library", "get", kind="asset", id=SHIELD))["data"]["parameters"]
            assert {key: now[key] for key in axes} == chosen["values"] == made["variants"][1]["values"]

    asyncio.run(scenario())


def test_a_review_measures_the_build_and_stops_after_its_attempts(project):
    async def scenario():
        async with session(project) as call:
            await _prepared(call)
            await _build(call, SHIELD)
            opened = await call(
                "asset", "review_start", asset=SHIELD, data={"max_attempts": 1, "modes": ["silhouette"]}
            )
            assert all(Path(item["path"]).is_file() for item in opened["evidence"]["sheets"])
            definition = (await call("library", "get", kind="asset", id=SHIELD))["data"]
            wider = {**definition, "parameters": {**definition["parameters"], "style": "tower"}}
            fix = {"definition": wider, "reason": "The silhouette is hard to tell from the kite shield"}
            corrected = await call("asset", "review_correct", asset=SHIELD, data=fix)
            await _wait(call, [corrected["iterations"][0]["run"]])
            checked = await call("asset", "review_check", asset=SHIELD)
            assert checked["iterations"][0]["before"]["revision"] and checked["status"] != "correcting"
            await call("asset", "review_correct", asset=SHIELD, data=fix, fails="attempt")

    asyncio.run(scenario())


def test_measures_and_style_describe_the_built_assets(project):
    async def scenario():
        async with session(project) as call:
            await _prepared(call)
            await _build(call, SHIELD, "iron-sword")
            measured = await call("asset", "measure", asset="iron-sword")
            assert 0.9 < max(measured["dimensions"]) < 1.2, measured
            found = await call("library", "search", data={"uses": "guild-paint", "kinds": ["asset"]})
            assert [item["id"] for item in found["items"]] == [SHIELD]
            proposal = await call("asset", "style", data={"assets": [SHIELD, "iron-sword"], "title": "Guild"})
            assert proposal["stored"] is False and proposal["candidate"]["profile"]["settings"]
            kinds = await call("library", "list", kind="profile")
            assert [item["id"] for item in kinds["items"]] == ["hollowmoor"]

    asyncio.run(scenario())


@pytest.mark.skipif(shutil.which("godot") is None, reason="needs Godot")
def test_godot_reports_what_it_imported_and_the_evidence_is_kept(project):
    async def scenario():
        async with session(project) as call:
            await _prepared(call)
            await _build(call, SHIELD)
            report = await call("asset", "engine_check", asset=SHIELD, data={"representations": ["game_mesh"]})
            assert report["ok"], report["findings"]
            (name,) = report["files"]
            current = await _files(call, project, SHIELD)
            assert report["sources"][name] == {
                "representation": "game_mesh:default",
                "sha256": current["game_mesh:default"],
            }
            wrong = {"representations": ["game_mesh"], "expect": {"size": [5, 5, 5]}}
            bad = await call("asset", "engine_check", asset=SHIELD, data=wrong)
            assert not bad["ok"]
            kept = await call("asset", "evidence", asset=SHIELD)
            assert [item["status"] for item in kept["evidence"]] == ["problems", "ok"]

    asyncio.run(scenario())


def test_a_barrels_new_wood_rebuilds_its_model_and_keeps_its_collider(project):
    barrel = {
        "resources": {"wood": {"resource": "guild-oak"}},
        "steps": [
            {"id": "body", "command": "object.create_mesh", "params": {"type": "cylinder", "name": "Barrel"}},
            {"id": "shell", "export": "glb", "file": "collider.glb", "needs": ["body"]},
            {"id": "paint", "material": "wood", "objects": ["Barrel"], "needs": ["body"]},
            {"id": "model", "export": "glb", "file": "model.glb", "needs": ["paint"]},
        ],
        "outputs": {
            "collider": {"file": "collider.glb", "role": "collider"},
            "model": {"file": "model.glb", "role": "game_mesh"},
        },
    }

    async def scenario():
        async with session(project) as call:
            await _prepared(call)
            await call("library", "create", kind="template", id="barrel", data=barrel)
            await call("library", "create", kind="asset", id="ale-barrel", data={"template": "barrel"})
            await _build(call, "ale-barrel")
            before = await _files(call, project, "ale-barrel")
            oak = (await call("library", "get", kind="resource", id="guild-oak"))["data"]
            await call("library", "update", kind="resource", id="guild-oak", data={**oak, "color": [0.1, 0.4, 0.1]})
            listed = (await call("asset", "representations", asset="ale-barrel"))["representations"]
            states = {item["representation"]: item["state"] for item in listed}
            assert states == {"collider:default": "available", "game_mesh:default": "stale"}
            rebuilt = await call("run", "rebuild", assets=["ale-barrel"])
            assert rebuilt["kept_representations"] == {"ale-barrel": ["collider:default"]}
            await _wait(call, [rebuilt["runs"][0]["run"]])
            after = await _files(call, project, "ale-barrel")
            assert after["collider:default"] == before["collider:default"]
            assert after["game_mesh:default"] != before["game_mesh:default"]

    asyncio.run(scenario())
