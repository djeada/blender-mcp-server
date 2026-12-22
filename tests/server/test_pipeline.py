"""Asset projects without Blender: registry, resources, compiler, runs and tools.

A stand-in executor keeps the real policy checks and writes the files a step would write.
The same flows run against Blender in tests/integration/test_pipeline.py.
"""

import asyncio
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from blender_mcp_server.app import get_connection, mcp
from blender_mcp_server.capabilities import Exposure
from blender_mcp_server.headless import HeadlessBlenderExecutor
from blender_mcp_server.pipeline import compiler, library, resources, store
from blender_mcp_server.pipeline.runner import MANAGER, RunManager, check_expectations
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.server import main  # noqa: F401  (importing registers every tool)
from blender_mcp_server.shared import policy, protocol

ANY_PATH = resources.authorizer(policy.Policy())


class FakeBlender(HeadlessBlenderExecutor):
    """Record each step and produce its files instead of starting Blender."""

    def __init__(self, configured=None):
        super().__init__("fake-blender", configured or policy.Policy(transports=("headless",)))
        self.calls: list[dict] = []
        self.fail: dict[str, str] = {}  # command or recipe ID -> error
        self.results: dict[str, dict] = {}
        self.block: asyncio.Event | None = None

    async def execute_command(self, command, params, *, blend_file=None, factory_startup=None, **kwargs):
        self.prepare(command, dict(params), blend_file)
        self.calls.append({**params, "blend_file": blend_file})
        if self.block is not None:
            await self.block.wait()
        results = []
        for operation in params["operations"]:
            name = operation.get("command") or operation.get("recipe", {}).get("id") or next(iter(operation))
            if name in self.fail:
                raise protocol.BridgeError("command_failed", self.fail[name])
            if path := operation.get("params", {}).get("filepath") or operation.get("params", {}).get("output_path"):
                Path(path).write_text(f"{name} {len(self.calls)}")
            results.append(self.results.get(name, {"name": "Hero", "status": "pass", "unweighted_vertices": 0}))
        if target := params.get("save_to"):
            Path(target).write_text(json.dumps(params["operations"], sort_keys=True))
        return {"results": results, "blender_version": "5.0.0"}


@pytest.fixture(autouse=True)
def fixed_blender_version(monkeypatch):
    async def version(executor):
        return "5.0.0"

    monkeypatch.setattr(RunManager, "blender_version", staticmethod(version))


@pytest.fixture
def registry(tmp_path):
    return Registry.create(tmp_path / "project", "Village")


def load_example(registry, name):
    for item in library.example(name, None)["definitions"]:
        library.create(registry, item["kind"], item["id"], item["data"], item.get("tags"), ANY_PATH)


@pytest.fixture
def village(registry):
    load_example(registry, "prop")
    return registry


async def build(registry, asset, executor, manager=None):
    manager = manager or RunManager()
    plan, version = compiler.compile_asset(registry, asset)
    run_id = manager.create(registry, asset, plan, version)
    manager.launch(registry, run_id, executor)
    await manager.wait(registry, run_id)
    return manager, run_id


def event_steps(registry, run_id, kind):
    events = registry.events(run_id=run_id, limit=100)["events"]
    return [event["data"]["step"] for event in events if event["type"] == kind]


def simple_template(**changes):
    template = {
        "steps": [
            {"id": "box", "command": "object.create_mesh", "params": {"type": "cube", "name": "Box"}},
            {"id": "model", "export": "glb", "file": "model.glb"},
        ]
    }
    return {**template, **changes}


# -- registry ----------------------------------------------------------------------------


def test_definitions_survive_reopening_and_versions_are_immutable(registry):
    first = registry.create_entity("profile", "style", {"settings": {"a": 1}}, ["dark"])
    assert registry.add_version("profile", "style", {"settings": {"a": 1}})["changed"] is False
    second = registry.add_version("profile", "style", {"settings": {"a": 2}}, expected_version=1)
    assert (first["version"], second["version"]) == (1, 2)

    reopened = Registry(registry.root)
    assert reopened.get("profile", "style", 1)["data"] == {"settings": {"a": 1}}
    latest = reopened.get("profile", "style")
    assert latest["data"] == {"settings": {"a": 2}} and latest["tags"] == ["dark"]
    assert reopened.info()["name"] == "Village" and reopened.info()["schema_version"] == store.SCHEMA_VERSION
    with pytest.raises(protocol.BridgeError) as stale:
        reopened.add_version("profile", "style", {"settings": {}}, expected_version=1)
    assert stale.value.code == "conflict" and stale.value.details["current_version"] == 2


def test_listing_is_paged_filtered_and_hides_archived(registry):
    for index in range(5):
        registry.create_entity("profile", f"p{index}", {"title": f"Profile {index}"}, ["odd"] if index % 2 else [])
    registry.create_entity("profile", "p_x", {"title": "underscore"})
    page = registry.search("profile", limit=2)
    assert [item["id"] for item in page["items"]] == ["p0", "p1"]
    assert (page["total"], page["next_offset"]) == (6, 2)
    assert [item["id"] for item in registry.search("profile", tag="odd")["items"]] == ["p1", "p3"]
    assert [item["id"] for item in registry.search("profile", query="_x")["items"]] == ["p_x"]  # '_' is literal
    registry.archive("profile", "p0")
    assert registry.search("profile")["total"] == 5
    assert registry.search("profile", archived=True)["items"][0]["id"] == "p0"


def test_deletion_needs_an_archived_definition_that_nothing_uses(village):
    with pytest.raises(protocol.BridgeError, match="Archive it first"):
        village.delete("resource", "oak-wood")
    village.archive("resource", "oak-wood")
    with pytest.raises(protocol.BridgeError, match="profile:medieval"):
        village.delete("resource", "oak-wood")
    village.create_entity("profile", "unused", {})
    village.archive("profile", "unused")
    assert village.delete("profile", "unused")["deleted"]
    with pytest.raises(protocol.MissingResourceError):
        village.get("profile", "unused")


@pytest.mark.asyncio
async def test_runs_keep_their_definitions_from_being_deleted(village):
    await build(village, "fence-post", FakeBlender())
    village.archive("asset", "fence-post")
    with pytest.raises(protocol.BridgeError, match="can only stay archived"):
        village.delete("asset", "fence-post")


def test_export_import_is_portable_and_refuses_different_content(village, tmp_path):
    document = village.export()
    target = Registry.create(tmp_path / "copy")
    assert len(target.import_definitions(document)["added"]) == len(document["entities"])
    assert target.export() == document
    assert target.import_definitions(document)["added"] == []
    target.add_version("asset", "crate-small", {"template": "medieval-crate"})
    with pytest.raises(protocol.BridgeError, match="different content"):
        target.import_definitions(document)

    broken = json.loads(json.dumps(document))
    broken["entities"].append({"kind": "profile", "id": "extra", "versions": []})
    empty = Registry.create(tmp_path / "other")
    with pytest.raises(protocol.InvalidArgumentsError):
        empty.import_definitions(broken)
    assert empty.info()["entities"]["resource"] == 0  # all or nothing


def test_backup_is_a_readable_copy(village):
    backup = village.root / village.backup()["backup"]
    count = sqlite3.connect(backup).execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    assert count == len(village.export()["entities"])


def test_newer_schema_and_missing_project_are_refused(registry, tmp_path):
    db = sqlite3.connect(registry.database)
    db.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION + 1}")
    db.close()
    with pytest.raises(protocol.BridgeError, match="newer"):
        Registry(registry.root)
    with pytest.raises(protocol.MissingResourceError):
        Registry(tmp_path / "nowhere")
    with pytest.raises(protocol.BridgeError, match="already holds"):
        Registry.create(registry.root)


def test_foreign_keys_are_enforced(registry):
    with pytest.raises(sqlite3.IntegrityError), registry.write() as db:
        db.execute("INSERT INTO tags VALUES ('profile', 'ghost', 'x')")


def test_concurrent_writers_get_distinct_versions(registry):
    registry.create_entity("profile", "shared", {"settings": {"n": -1}})
    versions, errors = [], []

    def write(number):
        try:
            versions.append(Registry(registry.root).add_version("profile", "shared", {"settings": {"n": number}}))
        except Exception as exc:  # surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(number,)) for number in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert sorted(item["version"] for item in versions) == list(range(2, 14))


def test_stored_paths_cannot_leave_the_project(registry):
    with pytest.raises(PermissionError):
        registry.path("../outside")


# -- resources ---------------------------------------------------------------------------


def test_a_resource_can_be_updated_with_the_data_it_was_read_with(registry, tmp_path):
    source = tmp_path / "wood.png"
    source.write_bytes(b"first")
    library.create(registry, "resource", "paint", {"kind": "material", "color": [1, 0, 0]}, None, ANY_PATH)
    library.create(registry, "resource", "wood", {"kind": "texture", "file": str(source)}, None, ANY_PATH)
    source.unlink()  # the project has its own copy
    for resource_id, change in (("paint", {"color": [0, 0, 1]}), ("wood", {"license": "CC0-1.0"})):
        read = registry.get("resource", resource_id)["data"]
        library.update(registry, "resource", resource_id, {**read, **change}, None, 1, ANY_PATH)
        now = registry.get("resource", resource_id)["data"]
        assert now == {**read, **change}
    other = {**read, "files": [{**read["files"][0], "path": "resources/paint/elsewhere.png"}]}
    with pytest.raises(protocol.InvalidArgumentsError, match="unchanged from 'get'"):
        library.update(registry, "resource", "wood", other, None, None, ANY_PATH)


def test_resources_are_copied_by_content_and_changes_are_reported(registry, tmp_path):
    source = tmp_path / "wood.png"
    source.write_bytes(b"first")
    created = library.create(registry, "resource", "wood", {"kind": "texture", "file": str(source)}, None, ANY_PATH)
    assert created["version"] == 1
    stored = registry.get("resource", "wood")["data"]["files"][0]
    assert (registry.root / stored["path"]).read_bytes() == b"first" and stored["origin"] == str(source)
    assert resources.verify(registry)["ok"]

    source.write_bytes(b"second")
    report = resources.verify(registry)["resources"][0]
    assert report["status"] == "source_changed" and "update" in report["action"]
    updated = library.update(registry, "resource", "wood", {"kind": "texture", "file": str(source)}, None, 1, ANY_PATH)
    assert updated["version"] == 2
    assert (registry.root / stored["path"]).read_bytes() == b"first"  # version 1 still means the same bytes

    latest = registry.get("resource", "wood")["data"]["files"][0]
    (registry.root / latest["path"]).write_bytes(b"tampered")
    assert resources.verify(registry)["resources"][0]["status"] == "broken"
    broken = simple_template(resources={"skin": {"resource": "wood"}})
    with pytest.raises(protocol.InvalidArgumentsError, match="not intact"):
        library.create(registry, "template", "t", broken, None, ANY_PATH)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"kind": "texture"}, "needs 'file'"),
        ({"kind": "texture", "files": {"shine": "/a.png"}}, "after maps"),
        ({"kind": "material"}, "needs a .blend"),
        ({"kind": "material", "file": "/a.blend"}, "datablock"),
        ({"kind": "mesh", "file": "/a.gltf"}, "model 'file'"),
        ({"kind": "mesh", "file": "/a.blend"}, "'names'"),
        ({"kind": "texture", "file": "relative.png"}, "absolute"),
        ({"kind": "texture", "file": "https://example.com/a.png"}, "local"),
        ({"kind": "texture", "file": "/nowhere/a.png"}, "not found"),
        ({"kind": "sound", "file": "/a.wav"}, "Invalid resource"),
    ],
)
def test_resource_registration_rejects_what_it_cannot_pin(registry, data, message):
    with pytest.raises((protocol.BridgeError, protocol.MissingResourceError), match=message):
        library.create(registry, "resource", "r", data, None, ANY_PATH)


def _clip_file(tmp_path, name="walk.json", **changes):
    document = {"format": "blender-mcp-clip/1", "name": "Walk", "channels": [{"path": 'pose.bones["hips"].location'}]}
    path = tmp_path / name
    path.write_text(json.dumps({**document, **changes}), encoding="utf-8")
    return path


def test_a_clip_is_pinned_like_any_resource_and_a_template_can_use_it(registry, tmp_path):
    clip = _clip_file(tmp_path)
    created = library.create(
        registry, "resource", "walk", {"kind": "clip", "file": str(clip), "license": "MIT"}, None, ANY_PATH
    )
    stored = registry.get("resource", "walk")["data"]["files"][0]
    assert created["version"] == 1 and stored["role"] == "file" and stored["path"].endswith("/walk.json")
    assert json.loads((registry.root / stored["path"]).read_text())["name"] == "Walk"
    template = simple_template(
        resources={"motion": {"kind": "clip", "resource": "walk"}},
        steps=[
            {
                "id": "play",
                "recipe": "animation-clips",
                "arguments": {"operation": "import", "path": {"$resource": "motion"}},
            }
        ],
    )
    library.create(registry, "template", "mover", template, None, ANY_PATH)
    library.create(registry, "asset", "mover-1", {"template": "mover"}, None, ANY_PATH)
    plan, _ = compiler.compile_asset(registry, "mover-1")
    assert plan["resources"]["motion"]["files"]["file"] == stored["path"]
    clip.write_text("changed")  # the project keeps the bytes it pinned
    assert (registry.root / stored["path"]).read_text().startswith("{")
    assert resources.verify(registry)["resources"][0]["status"] == "source_changed"


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        ("not json", "not a JSON file"),
        ("[1, 2]", "is not a blender-mcp-clip/1 clip"),
        ('{"format": "other/1", "channels": [1]}', "is not a blender-mcp-clip/1 clip"),
        ('{"format": "blender-mcp-clip/1", "channels": []}', "no animated channels"),
        ('{"format": "blender-mcp-clip/1"}', "no animated channels"),
    ],
)
def test_a_clip_resource_must_be_a_clip_export(registry, tmp_path, contents, message):
    path = tmp_path / "bad.json"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(protocol.InvalidArgumentsError, match=message):
        library.create(registry, "resource", "bad", {"kind": "clip", "file": str(path)}, None, ANY_PATH)
    assert registry.ids("resource") == []


def test_a_clip_resource_too_large_to_be_a_clip_is_refused_unread(registry, tmp_path):
    path = _clip_file(tmp_path, "huge.json")
    with path.open("r+b") as handle:
        handle.truncate(resources.MAX_CLIP_BYTES + 1)  # a sparse file: nothing is written to disk
    with pytest.raises(protocol.InvalidArgumentsError, match="too large for a clip"):
        library.create(registry, "resource", "huge", {"kind": "clip", "file": str(path)}, None, ANY_PATH)
    assert registry.ids("resource") == []


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"kind": "clip"}, "takes one 'file'"),
        ({"kind": "clip", "file": "/a.glb"}, "takes one 'file'"),
        ({"kind": "clip", "files": {"file": "/a.json", "extra": "/b.json"}}, "takes one 'file'"),
    ],
)
def test_a_clip_resource_is_one_json_file(registry, data, message):
    with pytest.raises(protocol.InvalidArgumentsError, match=message):
        library.create(registry, "resource", "r", data, None, ANY_PATH)


def test_paths_follow_the_policy_roots(tmp_path):
    root = tmp_path / "allowed"
    root.mkdir()
    authorize = resources.authorizer(policy.Policy(output_roots=(str(root),)))
    assert authorize(str(root / "a")) == str(root / "a")
    with pytest.raises(PermissionError):
        authorize(str(tmp_path / "other"))
    with pytest.raises(PermissionError, match="output_roots"):
        resources.authorizer(policy.Policy(output_roots=()))(str(root))


# -- compiler ----------------------------------------------------------------------------


def test_profile_template_and_asset_merge_with_fixed_precedence(registry):
    def add(kind, entity_id, data):
        library.create(registry, kind, entity_id, data, None, ANY_PATH)

    add("resource", "red", {"kind": "material", "color": [1, 0, 0]})
    add("resource", "blue", {"kind": "material", "color": [0, 0, 1]})
    add("profile", "base", {"settings": {"palette": {"primary": "red", "trim": "gold"}, "scale": 1}})
    add("profile", "dark", {"extends": "base", "settings": {"palette": {"primary": "black"}}})
    add(
        "template",
        "parent",
        {
            "profile": "dark",
            "settings": {"scale": 2},
            "parameters": {"size": {"type": "number", "default": 1}, "tag": {"type": "string", "default": "p"}},
            "resources": {"paint": {"resource": "red", "overridable": True}},
            "steps": [{"id": "box", "command": "object.create_mesh", "params": {"name": "${asset}-${tag}"}}],
        },
    )
    add(
        "template",
        "child",
        {
            "extends": "parent",
            "values": {"size": 3},
            "steps": [
                {"id": "grow", "command": "object.scale", "params": {"name": "x", "scale": [{"$param": "size"}] * 3}}
            ],
        },
    )
    add(
        "asset",
        "hero",
        {
            "template": "child",
            "parameters": {"tag": "q"},
            "resources": {"paint": "blue"},
            "settings": {"palette": {"trim": "silver"}},
            "override_reason": "faction colours",
        },
    )
    plan, _ = compiler.compile_asset(registry, "hero")
    assert plan["settings"] == {"palette": {"primary": "black", "trim": "silver"}, "scale": 2}
    assert plan["parameters"] == {"size": 3, "tag": "q"}
    assert plan["resources"]["paint"]["id"] == "blue"
    assert [step["id"] for step in plan["steps"]] == ["box", "grow"]
    assert plan["steps"][0]["params"]["name"] == "hero-q" and plan["steps"][1]["params"]["scale"] == [3, 3, 3]
    assert {item["path"] for item in plan["overrides"]} == {"settings.palette.trim", "resources.paint"}
    assert plan["hash"] == compiler.compile_asset(registry, "hero")[0]["hash"]


@pytest.mark.parametrize(
    ("asset", "message"),
    [
        ({"resources": {"wood": "dark-iron"}}, "mandatory|locks"),
        ({"settings": {"budgets": {"prop_triangles": 9}}}, "override_reason"),
        ({"parameters": {"size": 99}}, "size"),
        ({"parameters": {"colour": 1}}, "no parameter"),
        ({"resources": {"cloth": "oak-wood"}}, "no resource slot"),
    ],
)
def test_assets_cannot_silently_override(village, asset, message):
    with pytest.raises(protocol.InvalidArgumentsError, match=message):
        library.create(village, "asset", "bad", {"template": "medieval-crate", **asset}, None, ANY_PATH)


def test_locked_settings_hold_against_later_layers(registry):
    load_example(registry, "humanoid")
    with pytest.raises(protocol.InvalidArgumentsError, match="locks"):
        library.create(
            registry,
            "asset",
            "giant",
            {"template": "fantasy-humanoid", "settings": {"dimensions": {"adult_height": 3}}, "override_reason": "x"},
            None,
            ANY_PATH,
        )
    with pytest.raises(protocol.InvalidArgumentsError, match="mandatory"):
        library.create(
            registry, "asset", "other", {"template": "fantasy-humanoid", "resources": {"leather": "x"}}, None, ANY_PATH
        )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"steps": [{"id": "a", "command": "project.open"}]}, "unknown action"),
        ({"steps": [{"id": "a", "recipe": "nope"}]}, "unknown recipe"),
        ({"steps": [{"id": "a"}]}, "exactly one"),
        ({"steps": [{"id": "a", "save": True, "file": "x.blend", "params": {}}]}, "does not take"),
        ({"steps": [{"id": "a", "command": "object.delete", "params": {"nam": "x"}}]}, "Unknown parameters"),
        ({"steps": [{"id": "a", "recipe": "create-mesh", "arguments": {"size": -1}}]}, "size"),
        ({"steps": [{"id": "a", "command": "import.file", "params": {"filepath": "/etc/x.glb"}}]}, "literal path"),
        ({"steps": [{"id": "a", "command": "import.file", "params": {"filepath": {"$resource": "m"}}}]}, "undeclared"),
        ({"steps": [{"id": "a", "export": "glb", "file": "x.obj"}]}, "end in .glb"),
        ({"steps": [{"id": "a", "save": True, "file": "scene.blend"}]}, "uses itself"),
        (
            {
                "steps": [
                    {"id": "a", "command": "object.delete", "params": {"name": "x"}, "needs": ["b"]},
                    {"id": "b", "command": "object.delete", "params": {"name": "y"}, "needs": ["a"]},
                ]
            },
            "cycle",
        ),
        (
            {"steps": [{"id": "a", "command": "object.delete", "params": {"name": {"$step": "b", "path": "name"}}}]},
            "does not run before",
        ),
        (
            {
                "steps": [
                    {"id": "m", "recipe": "create-mesh"},
                    {"id": "a", "command": "object.delete", "params": {"name": {"$step": "m", "path": "volume"}}},
                ]
            },
            "returns",
        ),
        ({"prompts": {"look": {"text": "ok?"}}, "steps": []}, "no checkpoint"),
        ({"steps": [{"id": "a", "checkpoint": "look"}]}, "undeclared prompt"),
        ({"outputs": {"model": {"file": "m.glb"}}, "steps": []}, "no step writes"),
        ({"parameters": {"p": {"$ref": "https://example.com/s.json"}}}, "not supported"),
        ({"parameters": {"p": {"type": "colour"}}}, "invalid schema"),
        ({"steps": [{"id": "a", "command": "object.delete", "params": {"name": "${missing}"}}]}, "Unknown reference"),
        ({"surprise": 1}, "Invalid template"),
    ],
)
def test_invalid_templates_are_rejected_before_they_are_stored(registry, changes, message):
    with pytest.raises(protocol.InvalidArgumentsError, match=message):
        library.create(registry, "template", "t", {"steps": [], **changes}, None, ANY_PATH)
    assert registry.ids("template") == []


def test_explicit_dependencies_reorder_steps_and_inheritance_cycles_are_refused(registry):
    steps = [
        {"id": "second", "command": "object.delete", "params": {"name": "x"}, "needs": ["first"]},
        {"id": "first", "command": "object.create_mesh", "needs": []},
    ]
    library.create(registry, "template", "t", {"steps": steps}, None, ANY_PATH)
    library.create(registry, "asset", "a", {"template": "t"}, None, ANY_PATH)
    assert [step["id"] for step in compiler.compile_asset(registry, "a")[0]["steps"]] == ["first", "second"]
    library.create(registry, "template", "u", {"extends": "t"}, None, ANY_PATH)
    with pytest.raises(protocol.InvalidArgumentsError, match="extends itself"):
        library.update(registry, "template", "t", {"extends": "u"}, None, None, ANY_PATH)


def test_missing_required_resources_and_tag_selectors(registry):
    template = {
        "resources": {"skin": {"kind": "material"}},
        "steps": [{"id": "s", "material": "skin", "objects": ["x"]}],
    }
    created = library.create(registry, "template", "t", template, None, ANY_PATH)
    assert created["open_resource_slots"] == ["skin"]
    with pytest.raises(protocol.InvalidArgumentsError, match="'skin' is not filled"):
        library.create(registry, "asset", "a", {"template": "t"}, None, ANY_PATH)
    asset = {"template": "t", "resources": {"skin": {"tags": ["hide"]}}}
    with pytest.raises(protocol.InvalidArgumentsError, match="no resource"):
        library.create(registry, "asset", "a", asset, None, ANY_PATH)
    library.create(registry, "resource", "hide-a", {"kind": "material", "color": [0, 0, 0]}, ["hide"], ANY_PATH)
    library.create(registry, "asset", "a", asset, None, ANY_PATH)
    library.create(registry, "resource", "hide-b", {"kind": "material", "color": [1, 1, 1]}, ["hide"], ANY_PATH)
    with pytest.raises(protocol.InvalidArgumentsError, match="match 2 resources"):
        compiler.compile_asset(registry, "a")


def test_fork_copies_a_version_under_a_new_id(village):
    forked = library.fork(village, "template", "medieval-crate", {"id": "elven-crate"}, None)
    assert forked["forked_from"] == "medieval-crate@1"
    assert village.get("template", "elven-crate")["data"] == village.get("template", "medieval-crate")["data"]


@pytest.mark.parametrize("name", library.example_names())
def test_every_example_creates_and_compiles(registry, name):
    load_example(registry, name)
    for asset in registry.ids("asset"):
        plan, _ = compiler.compile_asset(registry, asset)
        RunManager.authorize_plan(registry, plan, FakeBlender())


# -- runs --------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_publishes_outputs_with_provenance(village):
    blender = FakeBlender()
    manager, run_id = await build(village, "crate-small", blender)
    status = manager.status(village, run_id)
    assert status["status"] == "succeeded" and status["progress"] == "7/7"
    [artifact] = status["artifacts"]
    assert artifact["published"] and artifact["path"] == f"artifacts/crate-small/{run_id}/model.glb"
    manifest = json.loads((village.root / "artifacts" / "crate-small" / run_id / "manifest.json").read_text())
    assert manifest["resources"]["wood"]["id"] == "oak-wood" and manifest["blender_version"] == "5.0.0"
    assert manifest["artifacts"]["model.glb"]["sha256"] == store.file_digest(village.root / artifact["path"])

    # The first step starts empty; each later one reads the previous checkpoint and writes its own.
    assert blender.calls[0]["start_empty"] and blender.calls[0]["blend_file"] is None
    assert blender.calls[1]["blend_file"] == blender.calls[0]["save_to"] != blender.calls[1]["save_to"]
    # Delivery checks the mandatory materials before exporting.
    checked = blender.calls[-1]["operations"][0]["check_bindings"]
    assert [item["tag"] for item in checked] == ["oak-wood@1", "dark-iron@1"]
    assert manager.staleness(village, "crate-small", "5.0.0")["state"] == "current"


@pytest.mark.asyncio
async def test_overrides_are_recorded_in_the_run_history(village):
    library.create(
        village,
        "asset",
        "heavy",
        {"template": "medieval-crate", "settings": {"budgets": {"prop_triangles": 5000}}, "override_reason": "hero"},
        None,
        ANY_PATH,
    )
    _, run_id = await build(village, "heavy", FakeBlender())
    [event] = [e for e in village.events(run_id=run_id, limit=100)["events"] if e["type"] == "overrides"]
    assert event["data"]["reason"] == "hero" and event["data"]["overrides"][0]["to"] == 5000


@pytest.mark.asyncio
async def test_a_failed_step_is_diagnosable_and_resume_keeps_earlier_work(village):
    blender = FakeBlender()
    blender.fail["object.scale"] = "boom"
    manager, run_id = await build(village, "crate-small", blender)
    status = manager.status(village, run_id)
    assert (status["status"], status["failed_step"], status["error"]) == ("failed", "flatten", "boom")
    assert not (village.root / "artifacts").exists()

    blender.fail.clear()
    manager.resume(village, run_id, blender)
    await manager.wait(village, run_id)
    assert manager.status(village, run_id)["status"] == "succeeded"
    assert event_steps(village, run_id, "step_succeeded").count("body") == 1
    assert manager.status(village, run_id, "flatten")["attempts"] == 2
    with pytest.raises(protocol.BridgeError, match="only"):
        manager.resume(village, run_id, blender)


@pytest.mark.asyncio
async def test_resume_redoes_work_whose_checkpoint_was_damaged(village):
    blender = FakeBlender()
    blender.fail["export.gltf"] = "disk full"
    manager, run_id = await build(village, "crate-small", blender)
    first = next((village.root / "runs" / run_id).glob("00-body/scene.blend"))
    first.write_text("damaged")
    blender.fail.clear()
    manager.resume(village, run_id, blender)
    await manager.wait(village, run_id)
    assert manager.status(village, run_id)["status"] == "succeeded"
    assert manager.status(village, run_id, "body")["attempts"] == 2


@pytest.mark.asyncio
async def test_a_failed_quality_gate_stops_delivery(village):
    blender = FakeBlender()
    blender.results["game-readiness"] = {"status": "fail"}
    manager, run_id = await build(village, "crate-small", blender)
    status = manager.status(village, run_id)
    assert status["status"] == "failed" and "Quality gate" in status["error"]
    assert not (village.root / "artifacts").exists()


@pytest.mark.asyncio
async def test_a_run_needing_a_newer_blender_starts_no_step(village, monkeypatch):
    async def old(executor):
        return "2.93.0"

    monkeypatch.setattr(RunManager, "blender_version", staticmethod(old))
    blender = FakeBlender()
    manager, run_id = await build(village, "crate-small", blender)
    assert "needs Blender" in manager.status(village, run_id)["error"] and not blender.calls


def test_expectations():
    result = {"status": "pass", "count": 3, "items": [{"n": 1}]}
    check_expectations({"status": "pass", "count": {"min": 1, "max": 3}, "items.0.n": {"in": [1]}}, result)
    for rule in ({"count": {"max": 2}}, {"status": "fail"}, {"missing": 1}, {"status": {"min": 1}}):
        with pytest.raises(protocol.BridgeError, match="Quality gate"):
            check_expectations(rule, result)


@pytest.mark.asyncio
async def test_checkpoints_wait_for_an_explicit_review(registry, tmp_path):
    load_example(registry, "humanoid")
    blender = FakeBlender()
    manager, run_id = await build(registry, "village-guard", blender)
    status = manager.status(registry, run_id)
    assert status["status"] == "waiting" and "guard" in status["checkpoint"]["instructions"]
    assert status["checkpoint"]["references"]["leather"]["resource"] == "tanned-leather@1"
    calls = len(blender.calls)

    for bad in ({}, {"approved": "yes", "kind": "human"}, {"approved": True, "kind": "human", "reviewer": "a"}):
        with pytest.raises(protocol.InvalidArgumentsError):
            manager.approve(registry, run_id, bad, blender, ANY_PATH)
    assert len(blender.calls) == calls

    review = {"approved": False, "reviewer": "Sam", "kind": "human", "notes": "silhouette unclear"}
    manager.approve(registry, run_id, review, blender, ANY_PATH)
    assert manager.status(registry, run_id)["status"] == "failed"

    manager.resume(registry, run_id, blender)
    await manager.wait(registry, run_id)
    assert manager.status(registry, run_id)["status"] == "waiting"  # rejection is not remembered as approval
    picture = tmp_path / "evidence.png"
    picture.write_bytes(b"png")
    manager.approve(registry, run_id, {**review, "approved": True, "files": [str(picture)]}, blender, ANY_PATH)
    await manager.wait(registry, run_id)
    assert manager.status(registry, run_id)["status"] == "succeeded"
    evidence = manager.status(registry, run_id, "review")["result"]
    assert evidence["reviewer"] == "Sam" and evidence["files"][0]["sha256"] == store.file_digest(picture)
    with pytest.raises(protocol.BridgeError, match="not waiting"):
        manager.approve(registry, run_id, {**review, "approved": True}, blender, ANY_PATH)


@pytest.mark.asyncio
async def test_a_checkpoint_can_demand_a_person(registry):
    template = {"prompts": {"p": {"text": "ok?", "reviewer": "human"}}, "steps": [{"id": "c", "checkpoint": "p"}]}
    library.create(registry, "template", "t", template, None, ANY_PATH)
    library.create(registry, "asset", "a", {"template": "t"}, None, ANY_PATH)
    manager, run_id = await build(registry, "a", FakeBlender())
    with pytest.raises(protocol.BridgeError, match="'human'"):
        manager.approve(
            registry, run_id, {"approved": True, "reviewer": "bot", "kind": "agent", "notes": "n"}, None, ANY_PATH
        )


@pytest.mark.asyncio
async def test_a_second_build_reuses_unchanged_steps_and_rebuilds_the_rest(village):
    manager, first = await build(village, "crate-small", FakeBlender())
    blender = FakeBlender()
    _, second = await build(village, "crate-small", blender, manager)
    assert not blender.calls and len(event_steps(village, second, "step_reused")) == 7

    library.update(village, "resource", "oak-wood", {"kind": "material", "color": [1, 1, 1]}, None, 1, ANY_PATH)
    report = manager.staleness(village, "crate-small", "5.0.0")
    assert report["state"] == "stale" and report["reasons"] == ["resource oak-wood: version 1 -> 2"]
    assert resources.impact(village, "oak-wood")["built_assets"][0]["outdated"]
    _, third = await build(village, "crate-small", blender, manager)
    assert event_steps(village, third, "step_reused") == ["body", "band", "flatten"]
    assert len(blender.calls) == 4
    assert manager.staleness(village, "crate-small", "5.0.0")["state"] == "current"
    assert (village.root / "artifacts" / "crate-small" / first / "model.glb").is_file()  # never overwritten

    assert manager.staleness(village, "crate-small", "5.1.0")["reasons"] == ["Blender 5.0.0 -> 5.1.0"]
    (village.root / "artifacts" / "crate-small" / third / "model.glb").write_text("edited")
    assert manager.staleness(village, "crate-small", "5.0.0")["state"] == "damaged"
    assert manager.staleness(village, "crate-large", "5.0.0")["state"] == "never_built"
    village.archive("resource", "oak-wood")
    assert manager.staleness(village, "crate-small", "5.0.0")["state"] == "blocked"


@pytest.mark.asyncio
async def test_a_run_uses_the_plan_it_was_created_with(village):
    blender = FakeBlender()
    blender.fail["export.gltf"] = "later"
    manager, run_id = await build(village, "crate-small", blender)
    library.update(village, "resource", "oak-wood", {"kind": "material", "color": [1, 1, 1]}, None, 1, ANY_PATH)
    blender.fail.clear()
    manager.resume(village, run_id, blender)
    await manager.wait(village, run_id)
    assert manager.plan(village, run_id)["resources"]["wood"]["version"] == 1
    assert manager.status(village, run_id)["status"] == "succeeded"


@pytest.mark.asyncio
async def test_a_modified_resource_file_stops_the_run(registry, tmp_path):
    source = tmp_path / "bark.png"
    source.write_bytes(b"bark")
    library.create(registry, "resource", "bark", {"kind": "texture", "file": str(source)}, None, ANY_PATH)
    template = {
        "resources": {"skin": {"resource": "bark"}},
        "steps": [{"id": "skin", "material": "skin", "objects": ["x"]}],
    }
    library.create(registry, "template", "t", template, None, ANY_PATH)
    library.create(registry, "asset", "a", {"template": "t"}, None, ANY_PATH)
    plan, version = compiler.compile_asset(registry, "a")
    manager = RunManager()
    run_id = manager.create(registry, "a", plan, version)
    (registry.root / plan["resources"]["skin"]["files"]["file"]).write_bytes(b"changed")
    blender = FakeBlender()
    manager.launch(registry, run_id, blender)
    await manager.wait(registry, run_id)
    assert "modified" in manager.status(registry, run_id)["error"] and not blender.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("started", [False, True])
async def test_cancel_stops_a_run_which_can_then_resume(village, started):
    blender = FakeBlender()
    blender.block = asyncio.Event()
    manager = RunManager()
    plan, version = compiler.compile_asset(village, "crate-small")
    run_id = manager.create(village, "crate-small", plan, version)
    manager.launch(village, run_id, blender)
    if started:
        while not blender.calls:
            await asyncio.sleep(0.01)
    assert manager.open_run(village, "crate-small") == run_id
    with pytest.raises(protocol.BridgeError, match="needs one of"):
        manager.launch(village, run_id, blender)
    await manager.cancel(village, run_id)
    assert manager.status(village, run_id)["status"] == "cancelled"
    blender.block = None
    manager.resume(village, run_id, blender)
    await manager.wait(village, run_id)
    assert manager.status(village, run_id)["status"] == "succeeded"


@pytest.mark.asyncio
async def test_closing_the_server_leaves_runs_interrupted_and_resumable(village):
    blender = FakeBlender()
    blender.block = asyncio.Event()
    manager = RunManager()
    plan, version = compiler.compile_asset(village, "crate-small")
    run_id = manager.create(village, "crate-small", plan, version)
    manager.launch(village, run_id, blender)
    while not blender.calls:
        await asyncio.sleep(0.01)
    await manager.close()

    restarted = RunManager()
    status = restarted.status(village, run_id)
    assert status["status"] == "interrupted" and "body:interrupted" in status["steps"]
    blender.block = None
    restarted.resume(village, run_id, blender)
    await restarted.wait(village, run_id)
    assert restarted.status(village, run_id)["status"] == "succeeded"


@pytest.mark.parametrize(
    ("pid", "age", "expected"),
    [(2**22 + 12345, 0, "interrupted"), (None, 3600, "interrupted"), ("self", 0, "running")],
)
def test_runs_of_a_dead_process_are_recognised(village, pid, age, expected):
    import os

    plan, version = compiler.compile_asset(village, "crate-small")
    run_id = RunManager().create(village, "crate-small", plan, version)
    with village.write() as db:
        db.execute(
            "UPDATE runs SET status = 'running', owner = 'other', pid = ?, heartbeat = ? WHERE id = ?",
            (os.getpid() if pid == "self" else pid, time.time() - age, run_id),
        )
    manager = RunManager()
    assert manager.status(village, run_id)["status"] == expected


@pytest.mark.asyncio
async def test_a_cancel_request_reaches_the_owning_process(village, monkeypatch):
    monkeypatch.setattr("blender_mcp_server.pipeline.runner.HEARTBEAT_SECONDS", 0.02)
    blender = FakeBlender()
    blender.block = asyncio.Event()
    owner, other = RunManager(), RunManager()
    plan, version = compiler.compile_asset(village, "crate-small")
    run_id = owner.create(village, "crate-small", plan, version)
    owner.launch(village, run_id, blender)
    while not blender.calls:
        await asyncio.sleep(0.01)
    await other.cancel(village, run_id)
    await owner.wait(village, run_id)
    assert other.status(village, run_id)["status"] == "cancelled"


def test_policy_is_checked_before_any_run_exists(village):
    plan, _ = compiler.compile_asset(village, "crate-small")
    for restricted in (
        policy.Policy(transports=("bridge",)),
        policy.Policy(transports=("headless",), allow_python=False),
        policy.Policy(transports=("headless",), allowed_commands=("object.create_mesh",)),
        policy.Policy(transports=("headless",), allow_inline_code=False),
    ):
        with pytest.raises(PermissionError):
            RunManager.authorize_plan(village, plan, FakeBlender(restricted))
    recipes = str(Path(__file__).resolve().parents[2] / "examples" / "library")
    RunManager.authorize_plan(
        village,
        plan,
        FakeBlender(policy.Policy(transports=("headless",), allow_inline_code=False, script_roots=(recipes,))),
    )


# -- tools -------------------------------------------------------------------------------


@pytest.fixture
def client(monkeypatch, tmp_path):
    """A real MCP session whose policy enables headless builds with the stand-in executor."""
    import contextlib

    from blender_mcp_server.tools import pipeline as tools

    blender = FakeBlender()

    async def executor(ctx, command):
        get_connection(ctx).policy.require_command(command)
        return blender

    monkeypatch.setattr(tools, "headless_executor", executor)

    @contextlib.asynccontextmanager
    async def connect(profile="full", configured=None, **options):
        if configured is not None:
            file = tmp_path / "policy.json"
            file.write_text(json.dumps(configured))
            monkeypatch.setenv(policy.POLICY_ENV, str(file))
        monkeypatch.setattr(mcp, "exposure", Exposure.create(profile, **options))
        mcp._mcp_server._tool_cache.clear()
        async with create_connected_server_and_client_session(mcp) as session:

            async def call(tool, **arguments):
                arguments.setdefault("project", str(tmp_path / "game"))
                result = await session.call_tool(f"blender_pipeline_{tool}", arguments)
                if result.isError:
                    return {"error": result.structuredContent["error"]}
                return json.loads(result.content[0].text)

            yield call

    return connect


@pytest.mark.asyncio
async def test_a_project_is_built_through_the_tools_and_reopened(client, tmp_path):
    async with client() as call:
        assert (await call("project", action="init", name="Game"))["name"] == "Game"
        for item in (await call("library", action="examples", id="prop"))["definitions"]:
            created = await call(
                "library", action="create", kind=item["kind"], id=item["id"], data=item["data"], tags=item.get("tags")
            )
            assert "error" not in created, created
        plan = await call("run", action="plan", asset="crate-small")
        assert plan["allowed"] and plan["resources"] == {"wood": "oak-wood@1", "metal": "dark-iron@1"}
        started = await call("run", action="start", assets=["crate-small", "fence-post"])
        runs = {item["asset"]: item["run"] for item in started["runs"]}
        for run_id in runs.values():
            await MANAGER.wait(Registry(tmp_path / "game"), run_id)

    async with client() as call:  # a new chat
        assert (await call("project"))["runs"] == {"succeeded": 2}
        assert (await call("run", action="status", run=runs["crate-small"]))["status"] == "succeeded"
        assert (await call("run", action="list"))["total"] == 2
        assert (await call("library", action="list", kind="asset"))["total"] == 3
        assert (await call("library", action="get", kind="resource", id="oak-wood"))["version"] == 1
        stale = await call("run", action="stale")
        assert {item["asset"]: item["state"] for item in stale["assets"]} == {
            "crate-large": "never_built",
            "crate-small": "current",
            "fence-post": "current",
        }
        await call(
            "library", action="update", kind="resource", id="oak-wood", data={"kind": "material", "color": [1] * 3}
        )
        rebuilt = await call("run", action="rebuild")
        assert sorted(item["asset"] for item in rebuilt["runs"]) == ["crate-small", "fence-post"]
        for item in rebuilt["runs"]:
            await MANAGER.wait(Registry(tmp_path / "game"), item["run"])
        exported = await call("project", action="export", path="exports/all.json")
        assert exported["entities"] > 5
        assert (await call("project", action="import", path="exports/all.json"))["added"] == []
        assert (await call("project", action="backup"))["size"] > 0
        assert (await call("run", action="events", run=runs["fence-post"]))["total"] > 3


@pytest.mark.asyncio
async def test_tools_refuse_bad_requests(client, tmp_path):
    async with client() as call:
        assert (await call("project"))["error"]["code"] == "not_found"
        assert (await call("project", project="relative"))["error"]["code"] == "invalid_arguments"
        await call("project", action="init")
        for arguments in ({"action": "create"}, {"action": "get", "kind": "asset"}):
            assert (await call("library", **arguments))["error"]["code"] == "invalid_arguments"
        assert (await call("run", action="status"))["error"]["code"] == "invalid_arguments"
        assert (await call("run", action="status", run="run-none"))["error"]["code"] == "not_found"
        assert "schema" in await call("library", action="examples", kind="template")


@pytest.mark.asyncio
async def test_tools_obey_the_policy_and_allowed_groups(client, tmp_path):
    allowed = {"allowed_commands": ["pipeline.read"], "output_roots": [str(tmp_path)]}
    Registry.create(tmp_path / "game")
    async with client(configured=allowed) as call:
        assert (await call("project"))["schema_version"] == store.SCHEMA_VERSION
        for tool, arguments in (("project", {"action": "backup"}), ("run", {"action": "start", "asset": "a"})):
            assert (await call(tool, **arguments))["error"]["code"] == "permission_denied"
        assert (await call("project", project="/etc/game"))["error"]["code"] == "permission_denied"


@pytest.mark.asyncio
async def test_pipeline_steps_cannot_leave_the_allowed_groups(client, tmp_path):
    registry = Registry.create(tmp_path / "game")
    load_example(registry, "prop")
    async with client(allow=["pipeline", "scene"]) as call:
        denied = await call("run", action="start", asset="crate-small")
        assert denied["error"]["code"] == "permission_denied" and "group" in denied["error"]["message"]
        assert (await call("run", action="list"))["total"] == 0
