"""What surrounds a build, without Blender: representations, revisions, storage, reviews, variants and search."""

import json
import sqlite3
import sys
import time

import pytest

from blender_mcp_server.pipeline import (
    api,
    compiler,
    explore,
    library,
    representations,
    revisions,
    search,
    storage,
    store,
)
from blender_mcp_server.pipeline.runner import MANAGER, RunManager
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import policy, protocol

from .test_pipeline import ANY_PATH, FakeBlender, build, load_example, simple_template


@pytest.fixture(autouse=True)
def fixed_blender_version(monkeypatch):
    async def version(executor):
        return "5.0.0"

    monkeypatch.setattr(RunManager, "blender_version", staticmethod(version))


@pytest.fixture
def registry(tmp_path):
    return Registry.create(tmp_path / "project", "Village")


def host(executor):
    async def provide(command):
        executor.policy.require_command(command)
        return executor

    return api.Host(executor.policy, provide, lambda plan: None)


ROLES = {
    "parameters": {
        "size": {"type": "number", "minimum": 0.1, "maximum": 4, "default": 1},
        "angle": {"type": "number", "minimum": 0, "maximum": 360, "default": 30},
        "style": {"type": "string", "enum": ["round", "kite", "tower"], "default": "round"},
    },
    "steps": [
        {"id": "box", "command": "object.create_mesh", "params": {"type": "cube", "size": {"$param": "size"}}},
        {"id": "model", "export": "glb", "file": "model.glb", "needs": ["box"]},
        {
            "id": "turn",
            "command": "object.rotate",
            "params": {"name": "Cube", "rotation": [0, 0, {"$param": "angle"}]},
            "needs": ["box"],
        },
        {"id": "icon", "render": "still", "file": "icon.png", "needs": ["turn"]},
    ],
    "outputs": {
        "model": {"file": "model.glb", "role": "game_mesh"},
        "icon": {"file": "icon.png", "role": "icon"},
    },
}


@pytest.fixture
def shield(registry):
    library.create(registry, "template", "shield", ROLES, None, ANY_PATH)
    library.create(registry, "asset", "buckler", {"template": "shield", "parameters": {"size": 1}}, None, ANY_PATH)
    return registry


def states(registry, asset="buckler"):
    return {i["representation"]: i["state"] for i in representations.status(registry, asset)["representations"]}


# -- schema ------------------------------------------------------------------------------


def test_a_version_1_project_is_upgraded_with_its_history(tmp_path, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(store, "MIGRATIONS", store.MIGRATIONS[:1])
        patch.setattr(store, "SCHEMA_VERSION", 1)
        old = Registry.create(tmp_path / "old", "Old")
        with sqlite3.connect(tmp_path / "old" / "pipeline.db") as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        load_example(old, "prop")
        old.archive("asset", "crate-large")
        before = old.export()
    upgraded = Registry(tmp_path / "old")
    assert upgraded.info()["schema_version"] == store.SCHEMA_VERSION > 1
    assert upgraded.export() == before
    assert upgraded.search("asset")["total"] == 2  # still archived
    assert representations.latest(upgraded, "crate-small") == {}
    upgraded.create_entity("generator", "crate", {"source": {"recipe": "modular-kit"}})
    with sqlite3.connect(tmp_path / "old" / "pipeline.db") as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_two_clients_cannot_overwrite_each_others_record(registry):
    record_id = registry.add_record("review", "asset:a", {"n": 0})
    first, second = registry.record(record_id), registry.record(record_id)
    registry.update_record({**first, "data": {"n": 1}})
    with pytest.raises(protocol.BridgeError) as lost:
        registry.update_record({**second, "data": {"n": 2}})
    assert lost.value.code == "conflict" and registry.record(record_id)["data"] == {"n": 1}


# -- representations ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_only_the_representation_whose_inputs_changed_goes_stale_and_is_rebuilt(shield):
    executor = FakeBlender()
    assert states(shield) == {"game_mesh:default": "missing", "icon:default": "missing"}
    _, first = await build(shield, "buckler", executor)
    assert states(shield) == {"game_mesh:default": "available", "icon:default": "available"}

    # Only the icon's step uses the angle.
    shield.add_version("asset", "buckler", {"template": "shield", "parameters": {"size": 1, "angle": 90}})
    assert states(shield) == {"game_mesh:default": "available", "icon:default": "stale"}
    result = await api.rebuild(host(executor), shield, ["buckler"], executor)
    assert result["kept_representations"] == {"buckler": ["game_mesh:default"]}
    [started] = result["runs"]
    assert started["representations"] == ["icon:default"]
    await MANAGER.wait(shield, started["run"])
    found = representations.latest(shield, "buckler")
    assert found["game_mesh:default"]["run_id"] == first and found["game_mesh:default"]["version"] == 1
    assert found["icon:default"]["run_id"] == started["run"] and found["icon:default"]["version"] == 2
    assert MANAGER.staleness(shield, "buckler", "5.0.0")["state"] == "current"
    assert (await api.rebuild(host(executor), shield, ["buckler"], executor))["runs"] == []

    # A size change reaches both.
    shield.add_version("asset", "buckler", {"template": "shield", "parameters": {"size": 2, "angle": 90}})
    assert set(states(shield).values()) == {"stale"}


@pytest.mark.asyncio
async def test_a_modified_file_is_damaged_and_one_no_longer_built_is_undeclared(shield):
    await build(shield, "buckler", FakeBlender())
    shield.path(representations.latest(shield, "buckler")["icon:default"]["path"]).write_text("painted over")
    assert states(shield)["icon:default"] == "damaged"
    without = {**ROLES, "outputs": {"model": ROLES["outputs"]["model"]}}
    shield.add_version("template", "shield", without)
    assert states(shield)["icon:default"] == "damaged"
    assert representations.status(shield, "buckler")["counts"] == {"available": 1, "damaged": 1}


def test_authored_files_are_kept_beside_built_ones_and_follow_what_they_were_made_from(shield, tmp_path):
    source, broken = tmp_path / "shield.blend", tmp_path / "broken.glb"
    source.write_text("v1")
    broken.write_text("cracked")

    def register(**data):
        return representations.register(shield, "buckler", data, ANY_PATH)

    assert register(role="source", file=str(source))["version"] == 1
    register(role="game_mesh", variant="damaged", origin="variant", file=str(broken), depends_on=["source"])
    assert states(shield)["game_mesh:damaged"] == "available"
    source.write_text("v2")
    assert register(role="source", file=str(source))["version"] == 2
    assert states(shield)["game_mesh:damaged"] == "stale" and states(shield)["source:default"] == "available"
    for bad, message in (
        ({"role": "banana", "file": str(source)}, "is not a role"),
        ({"role": "source", "file": "shield.blend"}, "absolute"),
        ({"role": "source", "file": str(source), "origin": "derived"}, "come from builds"),
        ({"role": "icon", "file": str(source), "depends_on": ["portrait"]}, "not another representation"),
    ):
        with pytest.raises(protocol.InvalidArgumentsError, match=message):
            register(**bad)
    limited = policy.Policy(output_roots=(str(shield.root),))
    with pytest.raises(PermissionError):
        representations.register(
            shield, "buckler", {"role": "source", "file": str(source)}, api.resources.authorizer(limited)
        )


def test_an_unknown_representation_names_the_ones_the_template_builds(shield):
    plan, _ = compiler.compile_asset(shield, "buckler")
    with pytest.raises(protocol.InvalidArgumentsError, match="It builds: icon:default, game_mesh:default"):
        representations.steps_for(plan, ["portrait"])


# -- revisions ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revisions_compare_branch_and_restore_without_losing_the_present(shield):
    executor = FakeBlender()
    await build(shield, "buckler", executor)
    first = revisions.snapshot(shield, "buckler", {"note": "first"}, summary={"objects": {"Shield": {"triangles": 10}}})
    assert first["changed"] and not revisions.snapshot(shield, "buckler")["changed"]
    shield.add_version("asset", "buckler", {"template": "shield", "parameters": {"size": 2}})
    assert "definition" in revisions.history(shield, "buckler", None, 10, 0)["unsaved"]
    await build(shield, "buckler", executor)
    second = revisions.snapshot(
        shield, "buckler", {"note": "bigger"}, summary={"objects": {"Shield": {"triangles": 40}, "Boss": {}}}
    )
    assert second["parents"] == [first["revision"]]

    report = revisions.diff(shield, "buckler", None)
    assert report["definition"] == [{"path": "parameters.size", "from": 1, "to": 2}]
    assert report["contents"]["objects"]["added"] == ["Boss"]
    assert report["contents"]["objects"]["changed"] == {"Shield": [{"path": "triangles", "from": 10, "to": 40}]}
    assert "artifacts/model.glb" in report["files"]["changed"]

    restored = revisions.restore(shield, "buckler", {"revision": first["revision"]})
    assert restored["branch"] == f"restore-{first['revision'][4:12]}"
    assert shield.get("asset", "buckler")["data"]["parameters"] == {"size": 2}  # the current asset is untouched
    folder = shield.path(f"working/buckler/{first['revision']}")
    assert (folder / "artifacts/model.glb").is_file() and (folder / "scene.blend").is_file()

    with pytest.raises(protocol.BridgeError, match="expected_version"):
        revisions.restore(shield, "buckler", {"revision": first["revision"], "into": "current"})
    done = revisions.restore(
        shield, "buckler", {"revision": first["revision"], "into": "current", "expected_version": 2}
    )
    assert done["version"] == 3 and shield.get("asset", "buckler")["data"]["parameters"] == {"size": 1}
    assert done["directory"] != str(folder)
    log = revisions.history(shield, "buckler", "main", 10, 0)
    assert [item["revision"] for item in log["revisions"]][1:] == [second["revision"], first["revision"]]
    assert log["revisions"][0]["parents"] == [second["revision"], first["revision"]]


@pytest.mark.asyncio
async def test_restoring_refuses_unsaved_work_and_damaged_storage(shield):
    await build(shield, "buckler", FakeBlender())
    saved = revisions.snapshot(shield, "buckler")
    shield.add_version("asset", "buckler", {"template": "shield", "parameters": {"size": 3}})
    request = {"revision": saved["revision"], "into": "current", "expected_version": 2}
    with pytest.raises(protocol.BridgeError, match="unsaved changes"):
        revisions.restore(shield, "buckler", request)
    revisions.snapshot(shield, "buckler")
    sha = revisions.resolve(shield, "buckler", saved["revision"])["files"]["scene.blend"]["sha256"]
    storage.blob(shield, sha).write_text("rot")
    with pytest.raises(protocol.BridgeError, match="missing or was modified"):
        revisions.restore(shield, "buckler", request)
    # Refused before anything changed: no new version, branch or half-written folder.
    assert shield.get("asset", "buckler")["version"] == 2
    assert list(revisions.branches(shield, "buckler")) == ["main"]
    assert not list(shield.path("working/buckler").glob("*"))


def test_an_asset_saved_only_on_a_branch_is_not_restored_over_main(shield):
    saved = revisions.snapshot(shield, "buckler", {"branch": "trial"})
    with pytest.raises(protocol.BridgeError, match="never saved on 'main'"):
        revisions.restore(shield, "buckler", {"revision": saved["revision"], "into": "current", "expected_version": 1})


def test_edited_files_need_policy_permission_and_become_part_of_the_revision(shield, tmp_path):
    edited = tmp_path / "touched-up.blend"
    edited.write_text("hand edits")
    allowed = revisions.snapshot(shield, "buckler", {"files": {"touch-up": str(edited)}}, authorize=ANY_PATH)
    assert "edited/touch-up.blend" in revisions.resolve(shield, "buckler", allowed["revision"])["files"]
    limited = api.resources.authorizer(policy.Policy(output_roots=(str(shield.root),)))
    with pytest.raises(PermissionError):
        revisions.snapshot(shield, "buckler", {"files": {"touch-up": str(edited)}}, authorize=limited)


# -- storage -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pruning_reports_first_and_never_touches_what_is_still_needed(shield):
    executor = FakeBlender()
    runs = []
    for size in (1, 2, 3):
        shield.add_version("asset", "buckler", {"template": "shield", "parameters": {"size": size}})
        runs.append((await build(shield, "buckler", executor))[1])
        if size == 1:
            saved = revisions.snapshot(shield, "buckler")
    orphan = shield.path("objects/aa/" + "a" * 64)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_text("left over")
    old = time.time() - 3600
    import os

    os.utime(orphan, (old, old))
    planned = storage.prune(shield, {"keep_runs": 1})
    assert set(planned["run_folders"]) == set(runs[:2]) and planned["would_free_bytes"] > 0
    assert shield.path(f"runs/{runs[0]}").is_dir() and orphan.exists()

    done = storage.prune(shield, {"keep_runs": 1, "apply": True})
    assert done["freed_bytes"] == planned["would_free_bytes"]
    assert not shield.path(f"runs/{runs[0]}").exists() and not orphan.exists()
    assert shield.path(f"runs/{runs[2]}").is_dir()
    # The saved revision has its own copy, and published files stay.
    revisions.restore(shield, "buckler", {"revision": saved["revision"]})
    assert shield.path(f"artifacts/buckler/{runs[0]}/model.glb").is_file()
    with pytest.raises(protocol.BridgeError, match="is referred to"):
        storage.prune(shield, {"delete_runs": [runs[2]], "apply": True})
    with pytest.raises(protocol.BridgeError, match="is referred to"):  # by the revision
        storage.prune(shield, {"delete_runs": [runs[0]], "apply": True})
    storage.prune(shield, {"delete_runs": [runs[1]], "apply": True})
    assert MANAGER.list_runs(shield, "buckler", 10, 0)["total"] == 2


def test_a_project_over_its_limit_starts_no_build(shield):
    storage.set_budget(shield, 0.001)
    shield.path("artifacts").mkdir(exist_ok=True)
    shield.path("artifacts/big.bin").write_bytes(b"x" * 5000)
    executor = FakeBlender()
    with pytest.raises(protocol.BridgeError, match="over its limit"):
        api.start(host(executor), shield, ["buckler"], executor)
    assert MANAGER.list_runs(shield, None, 10, 0)["total"] == 0
    storage.set_budget(shield, None)
    storage.require_space(shield)
    for wrong in (0, -1, True, "big"):
        with pytest.raises(protocol.InvalidArgumentsError):
            storage.set_budget(shield, wrong)


# -- reviews -----------------------------------------------------------------------------


def reviewer(findings):
    """A stand-in Blender whose checks report `findings`, which a test may change between builds."""
    executor = FakeBlender()
    executor.results = {
        "asset-summary": {
            "objects": {"Shield": {"type": "MESH", "dimensions": [1, 0.1, 1]}},
            "totals": {"triangles": 40},
        },
        "review-sheet": {"sheets": [{"mode": "shaded", "path": "/x/shaded.png"}], "findings": findings},
        "game-readiness": {"objects": []},
    }
    return executor


@pytest.mark.asyncio
async def test_a_review_is_bounded_saves_before_each_change_and_never_approves_open_errors(shield):
    findings = [{"check": "topology", "severity": "error", "object": "Shield", "evidence": "3 open edges"}]
    executor = reviewer(findings)
    caller = host(executor)
    await build(shield, "buckler", executor)

    async def act(action, **data):
        return await api.asset_action(caller, shield, ANY_PATH, action, "buckler", None, data, 20, 0)

    opened = await act("review_start", max_attempts=2)
    assert opened["open_findings"] == {"error": 1} and opened["attempts"] == "0/2"
    with pytest.raises(protocol.BridgeError, match="already has an open review"):
        await act("review_start")
    added = await act("review_update", add=[{"check": "silhouette", "evidence": "reads as a plate", "region": "rim"}])
    assert [item["objective"] for item in added["findings"]] == [True, False]
    decision = {"decision": "approved", "reviewer": "Ada", "kind": "human", "notes": "Looked at the sheet"}
    with pytest.raises(protocol.BridgeError, match="Open errors remain"):
        await act("review_update", **decision)

    definition = {"template": "shield", "parameters": {"size": 1.5}}
    corrected = await act("review_correct", definition=definition, findings=["f1"], reason="Close the rim")
    before = corrected["iterations"][0]["before"]
    assert revisions.resolve(shield, "buckler", before["revision"])["data"]["definition"]["parameters"] == {"size": 1}
    with pytest.raises(protocol.BridgeError, match="not checked yet"):
        await act("review_correct", definition=definition, reason="Again")
    await MANAGER.wait(shield, corrected["iterations"][0]["run"])
    findings[:] = [{"check": "uv", "severity": "warn", "object": "Shield", "evidence": "2 islands overlap"}]
    checked = await act("review_check")
    assert (checked["iterations"][0]["fixed"], checked["iterations"][0]["new"]) == (["f1"], ["f3"])
    assert next(item for item in checked["findings"] if item["id"] == "f2")["state"] == "open"  # opinions stay

    again = await act("review_correct", definition={**definition, "parameters": {"size": 1.6}}, reason="Fix the UVs")
    await MANAGER.wait(shield, again["iterations"][1]["run"])
    await act("review_check")
    with pytest.raises(protocol.BridgeError, match="All 2 attempts are used"):
        await act("review_correct", definition=definition, reason="One more")
    assert (await act("review_update", **decision))["status"] == "approved"
    with pytest.raises(protocol.MissingResourceError, match="no open review"):
        await act("review_update", **decision)


# -- variants ----------------------------------------------------------------------------


AXES = {"style": ["round", "kite", "tower"], "angle": {"min": 0, "max": 90}}


def test_sampling_repeats_and_spreads_over_each_axis():
    axes = {"angle": explore._axis("angle", {"min": 0, "max": 100}, {"type": "number"}), "n": {"choices": [1, 2, 3]}}
    first = explore.sample(axes, 10, 7)
    assert first == explore.sample(axes, 10, 7) != explore.sample(axes, 10, 8)
    assert sorted(int(item["angle"] // 10) for item in first) == list(range(10))  # one in every tenth
    small = {"a": {"choices": [1, 2]}, "b": {"choices": ["x", "y"]}}
    assert len(explore.sample(small, 12, 0)) == 4


@pytest.mark.asyncio
async def test_variants_are_locked_built_judged_and_promoted(shield):
    executor = FakeBlender()
    caller = host(executor)

    async def act(action, **data):
        return await api.asset_action(caller, shield, ANY_PATH, action, "buckler", None, data, 20, 0)

    with pytest.raises(protocol.InvalidArgumentsError, match="is locked"):
        await act("explore", axes=AXES, locked=["angle"])
    with pytest.raises(protocol.InvalidArgumentsError, match="does not fit the template"):
        await act("explore", axes={"size": [1, 99]})
    assert shield.ids("asset") == ["buckler"]  # nothing was left behind

    made = await act("explore", axes=AXES, count=12, seed=4, note="shapes")
    assert len(made["variants"]) == 12 and made["locked"] == ["size"]
    for item in made["variants"]:
        await MANAGER.wait(shield, item["run"])
    done = await act("variants")
    assert done["counts"] == {"succeeded": 12} and len({json.dumps(i["values"]) for i in done["variants"]}) == 12
    assert api.own_assets(shield) == ["buckler"]
    assert [item["id"] for item in (await search.search(shield, None, {"kinds": ["asset"]}, 50, 0))["items"]] == [
        "buckler"
    ]

    await act("judge", verdicts={"3": "approved", "4": "rejected", "5": 1})
    with pytest.raises(protocol.BridgeError, match="was rejected"):
        await act("promote", number=4)
    copied = await act("promote", number=3, **{"as": "hero-shield"})
    assert shield.get("asset", "hero-shield")["data"]["parameters"] == {"size": 1, **done["variants"][2]["values"]}
    assert copied["asset"] == "hero-shield"
    promoted = await act("promote", number=5)
    assert promoted["version"] == 2 and promoted["revision"] != promoted["previous_revision"]
    with pytest.raises(protocol.BridgeError, match="changed since the exploration"):
        await act("promote", number=6)


# -- search ------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("fts", [True, False])
async def test_search_filters_decide_and_reasons_explain(registry, monkeypatch, fts):
    if not fts:
        monkeypatch.setattr(search, "_sync", lambda db: False)
    load_example(registry, "prop")

    async def ids(query=None, **filters):
        found = await search.search(registry, query, filters, 20, 0)
        return [item["id"] for item in found["items"]]

    assert (await ids("oak"))[0] == "oak-wood"
    assert set(await ids("crate", kinds=["asset"])) == {"crate-small", "crate-large"}
    assert await ids("zeppelin") == []
    assert set(await ids(uses="oak-wood", kinds=["asset"])) == {"crate-small", "crate-large", "fence-post"}
    assert await ids(tags=["wood"]) == ["oak-wood"]
    found = await search.search(registry, "oak", {"license": "CC0-1.0"}, 5, 0)
    assert found["items"][0]["why"] == ["'oak' in id", "license is CC0-1.0"]
    registry.add_version("resource", "oak-wood", {"kind": "material", "color": [1, 1, 1], "title": "Bleached plank"})
    assert "oak-wood" in await ids("bleached")  # the index follows changes
    with pytest.raises(protocol.InvalidArgumentsError, match="Unknown filter 'colour'"):
        await ids(colour="red")


@pytest.mark.asyncio
async def test_sizes_match_only_measured_geometry(shield):
    executor = reviewer([])
    await build(shield, "buckler", executor)

    async def ids(**filters):
        return [i["id"] for i in (await search.search(shield, None, {"kinds": ["asset"], **filters}, 9, 0))["items"]]

    assert await ids(max_triangles=100) == []  # unknown is not a match
    await api.measure(host(executor), shield, "asset", "buckler")
    assert await ids(max_triangles=100) == ["buckler"] and await ids(max_triangles=39) == []
    assert await ids(max_size=[2, 2, 2]) == ["buckler"] and await ids(min_size=[2, 0, 0]) == []
    assert await ids(status="available") == ["buckler"] and await ids(status="stale") == []


@pytest.mark.asyncio
async def test_a_clip_is_matched_to_the_skeletons_that_have_its_bones(registry, tmp_path):
    from .test_pipeline import _clip_file

    walk = _clip_file(tmp_path, channels=[{"bone": "hips"}, {"bone": "thigh.L"}, {"path": "location"}])
    library.create(registry, "resource", "walk", {"kind": "clip", "file": str(walk)}, None, ANY_PATH)
    bones = search.clip_bones(registry, "walk")
    assert bones == {"hips", "thigh.L"}
    for name, has in (("hero", bones | {"tail"}), ("snake", {"spine-99"})):
        registry.create_entity("resource", name, {"kind": "skeleton", "files": [], "data": {"bones": sorted(has)}})
    found = await search.search(registry, None, {"accepts_clip": "walk"}, 9, 0)
    assert [item["id"] for item in found["items"]] == ["hero"]
    assert found["incompatible"][0]["id"] == "snake" and found["incompatible"][0]["missing"]


@pytest.mark.asyncio
async def test_semantic_ranking_uses_only_a_configured_program(shield, tmp_path, monkeypatch):
    monkeypatch.delenv(search.EMBED_ENV, raising=False)
    with pytest.raises(protocol.UnsupportedError, match="none is configured"):
        await search.search(shield, None, {"semantic": "a guard"}, 5, 0)
    program = tmp_path / "embed.py"
    program.write_text(
        "import json,sys\nt=json.load(sys.stdin)['texts']\n"
        "print(json.dumps({'vectors':[[1,0] if i==0 or 'buckler' in x else [0,1] for i,x in enumerate(t)]}))"
    )
    monkeypatch.setenv(search.EMBED_ENV, f"{sys.executable} {program}")
    found = await search.search(shield, None, {"semantic": "a guard"}, 5, 0)
    assert found["items"][0]["id"] == "buckler" and found["items"][0]["semantic"] == 1


# -- generators --------------------------------------------------------------------------


def test_a_generator_is_pinned_and_its_limits_hold(registry):
    maker = {
        "source": {"type": "recipe", "recipe": "create-tree", "arguments": {"name": "Oak"}},
        "parameters": {"height": {"type": "number", "minimum": 2, "maximum": 9, "default": 4}},
    }
    library.create(registry, "generator", "oak-maker", maker, None, ANY_PATH)
    template = simple_template()
    template["steps"].insert(1, {"id": "tree", "generate": "oak-maker", "values": {"height": 6}})
    library.create(registry, "template", "with-tree", template, None, ANY_PATH)
    library.create(registry, "asset", "grove", {"template": "with-tree"}, None, ANY_PATH)
    plan, _ = compiler.compile_asset(registry, "grove")
    [step] = [item for item in plan["steps"] if item["id"] == "tree"]
    assert step["recipe"] == "create-tree" and step["arguments"] == {"name": "Oak", "height": 6}
    assert (step["generator"]["id"], step["generator"]["version"]) == ("oak-maker", 1)
    assert "template:with-tree" in registry.dependents("generator", "oak-maker")
    template["steps"][1]["values"] = {"height": 30}
    with pytest.raises(protocol.InvalidArgumentsError, match="height"):
        library.create(registry, "template", "broken", template, None, ANY_PATH)
    for change, message in (
        ({"source": {"type": "recipe", "recipe": "no-such"}}, "unknown recipe"),
        ({"parameters": {"colour": {"type": "number", "default": 1}}}, "no argument 'colour'"),
        ({"seed": "dice"}, "unknown parameter 'dice'"),
    ):
        with pytest.raises(protocol.InvalidArgumentsError, match=message):
            library.create(registry, "generator", "bad", {**maker, **change}, None, ANY_PATH)
