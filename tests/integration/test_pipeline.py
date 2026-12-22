"""Asset pipelines against a real headless Blender.

BLENDER_MCP_INTEGRATION=1 pytest tests/integration/test_pipeline.py --no-cov
"""

import asyncio
import json
import os
import signal
import struct
import subprocess
import sys
import time

import pytest

from blender_mcp_server.headless import PIPELINE_STEP, HeadlessBlenderExecutor
from blender_mcp_server.pipeline import compiler, library, resources
from blender_mcp_server.pipeline.runner import RunManager
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.recipes import RECIPE_PATH
from blender_mcp_server.shared import policy
from tests.integration.test_blender_bridge import BLENDER, _tiny_png, pytestmark  # noqa: F401 - shared gate


def _executor(root, **settings):
    configured = policy.Policy(transports=("headless",), output_roots=(str(root),), **settings)
    return HeadlessBlenderExecutor(BLENDER, configured)


def _authorize(root):
    return resources.authorizer(policy.Policy(output_roots=(str(root),)))


def _add(registry, kind, entity_id, data, tags=None):
    return library.create(registry, kind, entity_id, data, tags, _authorize(registry.root.parent))


def _example(registry, name):
    for item in library.example(name, None)["definitions"]:
        _add(registry, item["kind"], item["id"], item["data"], item.get("tags"))


async def _build(registry, asset, executor, manager=None):
    manager = manager or RunManager()
    plan, version = compiler.compile_asset(registry, asset)
    manager.authorize_plan(registry, plan, executor)
    run_id = manager.create(registry, asset, plan, version)
    manager.launch(registry, run_id, executor)
    await manager.wait(registry, run_id)
    return manager, run_id, manager.status(registry, run_id)


def _run(coroutine):
    return asyncio.run(coroutine)


def _gltf(path):
    data = path.read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20 : 20 + length])


def _artifact(registry, status, name):
    return registry.root / next(item["path"] for item in status["artifacts"] if item["name"] == name)


def _script(executor, code, **args):
    result = _run(executor.execute(code=code, args=args))
    assert result["error"] is None, result
    return result["result"]


@pytest.fixture
def registry(tmp_path):
    return Registry.create(tmp_path / "project")


def test_props_share_one_material_and_rebuild_when_it_changes(registry, tmp_path):
    _example(registry, "prop")
    executor = _executor(tmp_path)

    async def scenario():
        manager = RunManager()
        built = {}
        for asset in ("crate-small", "crate-large", "fence-post"):
            _, _, status = await _build(registry, asset, executor, manager)
            assert status["status"] == "succeeded", status
            built[asset] = status
        colours = set()
        for status in built.values():
            document = _gltf(_artifact(registry, status, "model.glb"))
            wood = next(item for item in document["materials"] if item["name"] == "oak-wood")
            colours.add(tuple(round(v, 3) for v in wood["pbrMetallicRoughness"]["baseColorFactor"][:3]))
        assert colours == {(0.35, 0.2, 0.09)}

        authorize = _authorize(tmp_path)
        changed = {"kind": "material", "color": [0.5, 0.3, 0.1]}
        library.update(registry, "resource", "oak-wood", changed, None, 1, authorize)
        version = await manager.blender_version(executor)
        assert manager.staleness(registry, "fence-post", version)["state"] == "stale"
        _, run_id, status = await _build(registry, "fence-post", executor, manager)
        assert status["status"] == "succeeded", status
        reused = [
            e["data"]["step"] for e in registry.events(run_id=run_id, limit=100)["events"] if e["type"] == "step_reused"
        ]
        assert reused == ["post", "stretch", "cap"]
        assert manager.staleness(registry, "fence-post", version)["state"] == "current"

    _run(scenario())


def test_humanoid_waits_for_review_then_rigs_and_exports(registry, tmp_path):
    _example(registry, "humanoid")
    executor = _executor(tmp_path)

    async def scenario():
        manager, run_id, status = await _build(registry, "village-guard", executor)
        assert status["status"] == "waiting", status
        review = {"approved": True, "reviewer": "ci", "kind": "agent", "notes": "checked"}
        manager.approve(registry, run_id, review, executor, _authorize(tmp_path))
        await manager.wait(registry, run_id)
        status = manager.status(registry, run_id)
        assert status["status"] == "succeeded", status
        document = _gltf(_artifact(registry, status, "model.glb"))
        assert len(document["skins"]) == 1
        assert [item["name"] for item in document["materials"]] == ["tanned-leather"]

    _run(scenario())


def test_tile_renders_without_inline_code(registry, tmp_path):
    _example(registry, "tile")
    # Reviewed recipes can also run from an approved script root, with inline code disabled.
    executor = _executor(tmp_path, allow_inline_code=False, script_roots=(str(RECIPE_PATH),))
    _add(
        registry,
        "template",
        "stone-with-recipe",
        {
            "steps": [
                {"id": "mesh", "recipe": "create-mesh", "arguments": {"name": "Stone", "mesh_type": "sphere"}},
                {"id": "source", "save": True, "file": "stone.blend"},
            ]
        },
    )
    _add(registry, "asset", "stone", {"template": "stone-with-recipe"})

    async def scenario():
        _, _, status = await _build(registry, "moss-floor", executor)
        assert status["status"] == "succeeded", status
        png = _artifact(registry, status, "tile.png").read_bytes()
        assert struct.unpack_from(">II", png, 16) == (128, 128)
        _, _, status = await _build(registry, "stone", executor)
        assert status["status"] == "succeeded", status

    _run(scenario())


def test_a_template_renders_a_sprite_sheet_and_gates_on_its_checks(registry, tmp_path):
    _example(registry, "sprite")
    executor = _executor(tmp_path, allow_inline_code=False, script_roots=(str(RECIPE_PATH),))

    async def scenario():
        _, _, status = await _build(registry, "crate-sheet", executor)
        assert status["status"] == "succeeded", {key: status.get(key) for key in ("error", "steps")}
        atlas = _artifact(registry, status, "atlas/crate.png").read_bytes()
        document = json.loads(_artifact(registry, status, "atlas/crate.json").read_text())
        assert document["format"] == "blender-mcp-sprite-atlas/1"
        assert struct.unpack_from(">II", atlas, 16) == tuple(document["size"])
        directions = document["clips"][0]["directions"]
        assert [item["name"] for item in directions] == ["S", "W", "N", "E"]
        assert len(document["pixel_art"]["palette"]) <= 16 and document["checks"]["ok"] is True
        sheet = _artifact(registry, status, "frames.png").read_bytes()
        assert struct.unpack_from(">II", sheet, 16) == (96, 4 * 96)  # a row for each of the four directions
        # a canvas too small for the crate fails the render step's gate, so no atlas is made from clipped frames
        template = library.example("sprite", None)["definitions"][1]["data"]
        steps = [dict(step) for step in template["steps"]]
        steps[2] = {**steps[2], "arguments": {**steps[2]["arguments"], "size": [40, 40]}}
        _add(registry, "template", "tiny-crate-sprites", {**template, "steps": steps})
        _add(registry, "asset", "tiny-crate", {"template": "tiny-crate-sprites"})
        _, _, status = await _build(registry, "tiny-crate", executor)
        assert status["status"] == "failed" and "checks.ok" in status["error"]
        assert [step.split(":")[1] for step in status["steps"]][-2:] == ["failed", "pending"]

    _run(scenario())


def test_the_animated_sprite_example_builds_a_walking_character_sheet_with_a_playable_preview(registry, tmp_path):
    _example(registry, "animated-sprite")
    executor = _executor(tmp_path, allow_inline_code=False, script_roots=(str(RECIPE_PATH),))

    async def scenario():
        _, _, status = await _build(registry, "hero-walk-sheet", executor)
        assert status["status"] == "succeeded", {key: status.get(key) for key in ("error", "steps")}
        document = json.loads(_artifact(registry, status, "atlas/hero.json").read_text())
        walk = document["clips"][0]
        assert walk["name"] == "walk" and walk["loop"] is True
        assert [item["name"] for item in walk["directions"]] == ["S", "W", "N", "E"]
        counts = {len(item["frames"]) for item in walk["directions"]}
        assert len(counts) == 1 and counts.pop() >= 6 and document["checks"]["ok"] is True
        movie = _artifact(registry, status, "walk-preview.png").read_bytes()
        assert movie[:8] == b"\x89PNG\r\n\x1a\n" and b"acTL" in movie[:64] and b"fdAT" in movie  # an animated PNG
        assert struct.unpack_from(">I", movie, 41)[0] == len(
            walk["directions"][0]["frames"]
        )  # acTL: one frame per pose
        # the same asset with another build and fewer directions is a different run of the same template
        _add(
            registry,
            "asset",
            "imp-walk-sheet",
            {"template": "walking-character-sprites", "parameters": {"build": "stocky", "directions": 1}},
        )
        _, _, other = await _build(registry, "imp-walk-sheet", executor)
        assert other["status"] == "succeeded", {key: other.get(key) for key in ("error", "steps")}
        assert [
            d["name"]
            for d in json.loads(_artifact(registry, other, "atlas/hero.json").read_text())["clips"][0]["directions"]
        ] == ["S"]

    _run(scenario())


def test_a_clip_made_in_one_build_is_pinned_and_played_by_another_on_a_new_character(registry, tmp_path):
    executor = _executor(tmp_path, allow_inline_code=False, script_roots=(str(RECIPE_PATH),))
    figure = [
        {
            "id": "body",
            "recipe": "humanoid-base-mesh",
            "arguments": {"name": "Hero", "preset": "heroic", "detail": "low"},
        },
        {"id": "rig", "recipe": "humanoid-rig", "arguments": {"object": "Hero"}},
    ]
    authoring = {
        "steps": [
            *figure,
            {
                "id": "motion",
                "recipe": "humanoid-motion",
                "arguments": {"armature": "Hero_Rig", "motion": "walk", "cycles": 2},
                "expect": {"loops": True},
            },
            {
                "id": "clip",
                "recipe": "animation-clips",
                "arguments": {
                    "operation": "export",
                    "clip": "Hero_Rig_Walk",
                    "armature": "Hero_Rig",
                    "path": {"$workdir": "walk.json"},
                },
            },
        ]
    }
    _add(registry, "template", "walk-authoring", authoring)
    _add(registry, "asset", "hero-walk", {"template": "walk-authoring"})

    playing = {
        "resources": {"walk": {"kind": "clip", "resource": "hero-walk-clip"}},
        "steps": [
            {
                "id": "body",
                "recipe": "humanoid-base-mesh",
                "arguments": {"name": "Imp", "preset": "stocky", "detail": "low"},
            },
            {"id": "rig", "recipe": "humanoid-rig", "arguments": {"object": "Imp"}},
            {
                "id": "play",
                "recipe": "animation-clips",
                "arguments": {
                    "operation": "import",
                    "path": {"$resource": "walk"},
                    "armature": "Imp_Rig",
                    "clip": "imp-walk",
                },
                "expect": {"missing_bones": []},
            },
            {
                "id": "frames",
                "recipe": "sprite-render",
                "arguments": {
                    "subject": "Imp_Rig",
                    "output_dir": {"$workdir": "frames"},
                    "name": "imp",
                    "action": "imp-walk",
                    "clip": "walk",
                    "frame_step": 8,
                    "directions": 4,
                    "size": [96, 96],
                    "pixels_per_unit": 32,
                },
                "expect": {"checks.ok": True},
            },
            {
                "id": "atlas",
                "recipe": "sprite-atlas",
                "arguments": {
                    "manifests": [{"$step": "frames", "path": "manifest"}],
                    "output_dir": {"$workdir": "atlas"},
                    "name": "imp",
                    "palette": {"size": 16},
                },
                "expect": {"checks.ok": True},
            },
        ],
    }

    async def scenario():
        _, _, status = await _build(registry, "hero-walk", executor)
        assert status["status"] == "succeeded", {key: status.get(key) for key in ("error", "steps")}
        exported = _artifact(registry, status, "walk.json")
        document = json.loads(exported.read_text())
        assert document["format"] == "blender-mcp-clip/1" and document["license"] == "MIT" and document["loop"] is True
        _add(
            registry,
            "resource",
            "hero-walk-clip",
            {"kind": "clip", "file": str(exported), "license": "MIT", "source": "hero-walk build"},
        )
        before = registry.get("resource", "hero-walk-clip")["data"]["files"][0]
        assert (registry.root / before["path"]).read_bytes() == exported.read_bytes()
        _add(registry, "template", "walking-sprites", playing)  # a template can only name a resource that exists
        _add(registry, "asset", "imp-sheet", {"template": "walking-sprites"})

        manager, _, status = await _build(registry, "imp-sheet", executor)
        assert status["status"] == "succeeded", {key: status.get(key) for key in ("error", "steps")}
        atlas = json.loads(_artifact(registry, status, "atlas/imp.json").read_text())
        walk = atlas["clips"][0]
        assert walk["name"] == "walk" and [item["name"] for item in walk["directions"]] == ["S", "W", "N", "E"]
        assert (
            len({len(item["frames"]) for item in walk["directions"]}) == 1 and len(walk["directions"][0]["frames"]) >= 6
        )
        # the figure really walks: the frames of one direction are not the same picture
        south = [
            _artifact(registry, status, f"frames/{frame['file']}").read_bytes()
            for frame in walk["directions"][0]["frames"]
        ]
        assert len(set(south)) >= len(south) - 1 and len(south) >= 6
        used = resources.impact(registry, "hero-walk-clip")
        assert [(item["asset"], item["version"], item["outdated"]) for item in used["built_assets"]] == [
            ("imp-sheet", 1, False)
        ]
        assert used["named_by"] and used["latest_version"] == 1
        # a new version of the clip makes what was built from the old one stale
        version = await manager.blender_version(executor)
        assert manager.staleness(registry, "imp-sheet", version)["state"] == "current"
        slower = tmp_path / "walk-2.json"
        slower.write_text(json.dumps({**document, "name": "Walk 2"}), encoding="utf-8")
        library.update(
            registry, "resource", "hero-walk-clip", {"kind": "clip", "file": str(slower)}, None, 1, _authorize(tmp_path)
        )
        assert manager.staleness(registry, "imp-sheet", version)["state"] == "stale"

    _run(scenario())


def test_texture_blend_material_and_mesh_resources(registry, tmp_path):
    executor = _executor(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    _tiny_png(source / "red.png")
    plain = HeadlessBlenderExecutor(BLENDER, policy.Policy(transports=("headless",)))
    _script(
        plain,
        """
mesh = bpy.data.meshes.new('Rock')
mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)], [], [(0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2)])
rock = bpy.data.objects.new('Rock', mesh)
material = bpy.data.materials.new('Granite')
material.use_nodes = True
bpy.data.libraries.write(args['folder'] + '/library.blend', {rock, material}, fake_user=True)
image = bpy.data.images.load(args['folder'] + '/red.png')
loose = bpy.data.materials.new('Loose')
loose.use_nodes = True
loose.node_tree.nodes.new('ShaderNodeTexImage').image = image
bpy.data.libraries.write(args['folder'] + '/external.blend', {loose}, path_remap='ABSOLUTE', fake_user=True)
""",
        folder=str(source),
    )
    _add(registry, "resource", "red", {"kind": "texture", "file": str(source / "red.png")})
    _add(
        registry,
        "resource",
        "granite",
        {"kind": "material", "file": str(source / "library.blend"), "datablock": "Granite"},
    )
    _add(
        registry,
        "resource",
        "loose",
        {"kind": "material", "file": str(source / "external.blend"), "datablock": "Loose"},
    )
    _add(registry, "resource", "rock", {"kind": "mesh", "file": str(source / "library.blend"), "names": ["Rock"]})
    template = {
        "resources": {"shape": {"kind": "mesh"}, "surface": {}},
        "steps": [
            {"id": "rock", "command": "import.file", "params": {"filepath": {"$resource": "shape"}, "names": ["Rock"]}},
            {"id": "surface", "material": "surface", "objects": [{"$step": "rock", "path": "roots"}]},
            {"id": "model", "export": "glb", "file": "model.glb"},
        ],
    }
    _add(registry, "template", "boulder", template)
    for asset, surface in (("painted", "red"), ("solid", "granite"), ("broken", "loose")):
        _add(registry, "asset", asset, {"template": "boulder", "resources": {"shape": "rock", "surface": surface}})

    async def scenario():
        _, _, status = await _build(registry, "painted", executor)
        assert status["status"] == "succeeded", status
        document = _gltf(_artifact(registry, status, "model.glb"))
        assert document["materials"][0]["name"] == "red" and len(document["images"]) == 1
        _, _, status = await _build(registry, "solid", executor)
        assert status["status"] == "succeeded", status
        assert _gltf(_artifact(registry, status, "model.glb"))["materials"][0]["name"] == "granite"
        _, _, status = await _build(registry, "broken", executor)
        assert status["status"] == "failed" and "external textures" in status["error"], status
        assert status["failed_step"] == "surface"

        cells = library.sheet_cells(registry, ["red", "granite"])
        output = registry.path("reviews/sheet.png")
        output.parent.mkdir()
        operations = [{"contact_sheet": {"cells": cells, "output": str(output), "cell": 128}}]
        outcome = await executor.execute_command(PIPELINE_STEP, {"operations": operations, "start_empty": True})
        assert outcome["results"][0]["size"] == [256, 128]
        assert struct.unpack_from(">II", output.read_bytes(), 16) == (256, 128)

    _run(scenario())


@pytest.mark.parametrize(
    "tamper",
    [
        {"id": "edit", "command": "material.set_color", "params": {"name": "iron", "color": [1, 0, 0]}},
        {
            "id": "edit",
            "command": "shader.edit_graph",
            "params": {
                "material": "iron",
                "operations": [{"op": "add_node", "id": "extra", "type": "ShaderNodeValue"}],
            },
        },
        {"id": "edit", "command": "material.assign", "params": {"object": "Box", "material": "Other"}},
    ],
    ids=["recoloured", "graph-edited", "replaced"],
)
def test_delivery_refuses_a_tampered_mandatory_material(registry, tmp_path, tamper):
    _add(registry, "resource", "iron", {"kind": "material", "color": [0.1, 0.1, 0.1]})
    template = {
        "resources": {"metal": {"resource": "iron"}},
        "steps": [
            {"id": "box", "command": "object.create_mesh", "params": {"name": "Box"}},
            {"id": "other", "command": "material.create", "params": {"name": "Other"}},
            {"id": "metal", "material": "metal", "objects": ["Box"]},
            tamper,
            {"id": "model", "export": "glb", "file": "model.glb"},
        ],
    }
    _add(registry, "template", "t", template)
    _add(registry, "asset", "a", {"template": "t"})
    _, _, status = _run(_build(registry, "a", _executor(tmp_path)))
    assert status["status"] == "failed" and status["failed_step"] == "model", status
    assert "mandatory resource" in status["error"] or "edited" in status["error"], status
    assert not (registry.root / "artifacts").exists()


def test_blender_errors_and_policy_limits_are_reported(registry, tmp_path):
    _add(
        registry,
        "template",
        "t",
        {"steps": [{"id": "gone", "command": "object.delete", "params": {"name": "Nothing"}}]},
    )
    _add(registry, "asset", "a", {"template": "t"})
    _, _, status = _run(_build(registry, "a", _executor(tmp_path)))
    assert status["status"] == "failed" and "not found" in status["error"].lower(), status


_WORKER = """
import asyncio, sys
from blender_mcp_server.headless import HeadlessBlenderExecutor
from blender_mcp_server.pipeline import compiler
from blender_mcp_server.pipeline.runner import RunManager
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import policy

async def main(project, root, binary):
    registry = Registry(project)
    executor = HeadlessBlenderExecutor(binary, policy.Policy(transports=("headless",), output_roots=(root,)))
    manager = RunManager()
    plan, version = compiler.compile_asset(registry, "crate-small")
    run_id = manager.create(registry, "crate-small", plan, version)
    manager.launch(registry, run_id, executor)
    print(run_id, flush=True)
    await manager.wait(registry, run_id)

asyncio.run(main(*sys.argv[1:]))
"""


@pytest.mark.skipif(os.name != "posix", reason="kills the process group")
def test_a_killed_server_leaves_a_run_that_another_process_resumes(registry, tmp_path):
    _example(registry, "prop")
    worker = subprocess.Popen(
        [sys.executable, "-c", _WORKER, str(registry.root), str(tmp_path), BLENDER],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        run_id = worker.stdout.readline().strip()
        manager = RunManager()
        deadline = time.time() + 60
        while manager.status(registry, run_id)["progress"].startswith("0/"):
            assert time.time() < deadline
            time.sleep(0.05)
    finally:
        os.killpg(worker.pid, signal.SIGKILL)
        worker.wait()
    status = manager.status(registry, run_id)
    assert status["status"] == "interrupted", status
    done = int(status["progress"].split("/")[0])
    assert 0 < done < 7

    async def resume():
        manager.resume(registry, run_id, _executor(tmp_path))
        await manager.wait(registry, run_id)
        return manager.status(registry, run_id)

    status = _run(resume())
    assert status["status"] == "succeeded", status
    assert manager.status(registry, run_id, "body")["attempts"] == 1  # finished work was kept


@pytest.mark.parametrize("required", [False, True], ids=["optional", "required"])
def test_a_generators_unused_material_only_matters_when_it_is_required(registry, tmp_path, required):
    pack = {(item["kind"], item["id"]): item["data"] for item in library.example("rpg-pack", None)["definitions"]}
    maker = pack["generator", "guild-weapon"]
    maker["materials"]["gem"]["required"] = required  # a sword has no gem
    steel = {"kind": "material", "color": [0.5, 0.5, 0.55], "data": {"metallic": 0.9, "roughness": 0.3}}
    _add(registry, "resource", "steel", steel)
    _add(registry, "generator", "weapon", maker)
    slots = dict.fromkeys(maker["materials"], "metal")
    slots["gem"] = "gem"
    _add(registry, "resource", "gem", {"kind": "material", "color": [0, 0.8, 0.6]})
    template = {
        "resources": {"metal": {"resource": "steel"}, "gem": {"resource": "gem"}},
        "steps": [
            {"id": "blade", "generate": "weapon", "values": {"kind": "sword"}, "materials": slots},
            {"id": "model", "export": "glb", "file": "model.glb"},
        ],
    }
    _add(registry, "template", "t", template)
    _add(registry, "asset", "a", {"template": "t"})
    _, _, status = _run(_build(registry, "a", _executor(tmp_path)))
    if required:
        assert status["status"] == "failed" and status["failed_step"] == "model", status
        assert "gem@1" in status["error"]
    else:
        assert status["status"] == "succeeded", status
        surface = _gltf(_artifact(registry, status, "model.glb"))["materials"][0]["pbrMetallicRoughness"]
        assert (surface["metallicFactor"], surface["roughnessFactor"]) == pytest.approx((0.9, 0.3), abs=1e-3)
