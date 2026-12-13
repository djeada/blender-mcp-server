"""The journal of a live session and its replay in headless Blender.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration/test_journal.py --no-cov

The first test needs a Blender that has not saved its project yet, so run the whole module, not one later test.
"""

import asyncio
import dataclasses
import json
from unittest.mock import MagicMock

import pytest

from blender_mcp_server import journal, server
from blender_mcp_server.connection import BlenderConnection
from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import policy
from tests.integration.test_blender_bridge import BLENDER, bridge, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_scene_query import _SCENE, _WIPE

TERRAIN = {"name": "Isle", "size": [120, 120], "resolution": 48, "seed": 3}
ROCKS = {"name": "Rock", "variants": 2, "seed": 1}
SCATTER = {"surface": "Isle", "count": 25, "species": [{"source": "Rock_01"}], "seed": 4}

# Builds a marker, and returns a hash of every object name in the scene, so it only matches when everything before it
# was rebuilt the same way.
MARK = """
import hashlib, json
bpy.ops.mesh.primitive_cube_add(size=1, location=(args.get('x', 0), 0, 0))
marker = bpy.context.object
marker.name = args.get('name', 'Marker')
names = sorted(o.name for o in bpy.data.objects)
digest = hashlib.sha256(json.dumps([names, round(marker.location.x, 4)]).encode()).hexdigest()[:16]
__result__ = {'scene_hash': digest, 'objects': len(names)}
"""


class Session:
    """Server tools called the way a client calls them, plus a quiet path that the journal does not see."""

    def __init__(self, bridge, tmp_path, loop, connection):
        self.bridge, self.tmp, self.loop, self.connection = bridge, tmp_path, loop, connection

    def run(self, tool, **kwargs):
        result = self.loop.run_until_complete(getattr(server, tool)(self.ctx, **kwargs))
        return json.loads(result) if isinstance(result, str) else result.get("result", result)

    @property
    def ctx(self):
        ctx = MagicMock()
        ctx.request_context.lifespan_context = self.connection
        return ctx

    def quiet(self, code, **args):
        outcome = self.loop.run_until_complete(
            self.connection.send_command("python.execute", {"code": code, "args": args})
        )
        assert not outcome.get("error"), outcome
        return outcome.get("result")

    def policy(self, **changes):
        self.connection.policy = dataclasses.replace(self.connection.policy, **changes)

    def start(self, name="scene"):
        """An empty scene, saved as a new project, so there is a journal next to it."""
        self.quiet(_WIPE)
        target = self.tmp / f"{name}.blend"
        self.run("project_save", filepath=str(target), overwrite=True)
        return target

    @property
    def journal_path(self):
        return self.tmp / "scene.mcp-journal.jsonl"

    def entries(self, **kwargs):
        return self.run("journal_get", limit=200, **kwargs)["entries"]


@pytest.fixture
def session(bridge, tmp_path, monkeypatch):  # noqa: F811 - the module-scoped bridge fixture
    monkeypatch.delenv("BLENDER_MCP_TOKEN", raising=False)
    for name in ("BLENDER_MCP_JOURNAL", "BLENDER_MCP_JOURNAL_DIR", "BLENDER_MCP_JOURNAL_CODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BLENDER_MCP_TOKEN_FILE", str(bridge["token_file"]))
    monkeypatch.setenv("BLENDER_BIN", BLENDER)
    journal.RECORDER.forget_unsaved()
    journal.RECORDER.path, journal.RECORDER.reason, journal.RECORDER.written = None, None, 0
    connection = BlenderConnection(
        port=bridge["port"], configured_policy=policy.Policy(transports=("bridge", "headless"))
    )
    loop = asyncio.new_event_loop()
    yield Session(bridge, tmp_path, loop, connection)
    loop.run_until_complete(connection.disconnect())
    loop.close()


def test_nothing_is_written_while_the_project_is_unsaved_and_the_first_save_brings_the_run_along(session):
    session.quiet(_WIPE)
    if session.run("project_get_info")["saved"]:
        pytest.skip("this Blender already saved its project; run the whole module")
    ran = session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    assert journal.RECORDER.status()["waiting_for_a_save"] == 1 and journal.RECORDER.written == 0
    assert not list(session.bridge["tmp"].rglob("*.mcp-journal.jsonl")) and not list(session.tmp.rglob("*.jsonl"))

    session.run("project_save", filepath=str(session.tmp / "scene.blend"), overwrite=True)
    page = session.run("journal_get")
    assert [entry["kind"] for entry in page["entries"]] == ["recipe_run", "save"]
    assert page["entries"][0]["hashes"] == {"height_hash": ran["height_hash"]}
    assert page["journal"] == str(session.journal_path) and page["recorder"]["waiting_for_a_save"] == 0


def test_recipe_runs_and_scripts_are_recorded_with_what_is_needed_to_repeat_them(session):
    session.start()
    script = session.tmp / "mark.py"
    script.write_text(MARK)
    terrain = session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    marked = session.run("python_exec", script_path=str(script), args={"name": "Pin", "x": 2})["result"]

    save, recipe, run = session.entries()
    assert [e["n"] for e in (save, recipe, run)] == [1, 2, 3] and save["kind"] == "save"
    assert recipe["recipe"] == "terrain" and recipe["status"] == "ok" and recipe["seed"] == 3
    assert recipe["version"] == get_recipe("terrain").version
    assert recipe["hashes"] == {"height_hash": terrain["height_hash"]} and len(recipe["recipe_sha256"]) == 64
    assert recipe["arguments"]["size"] == [120, 120] and recipe["arguments"]["name"] == "Isle"
    assert recipe["arguments"]["preset"] == "island" and recipe["seconds"] >= 0  # defaults are filled in
    assert run["kind"] == "script" and run["path"] == str(script) and run["arguments"] == {"name": "Pin", "x": 2}
    assert run["sha256"] == journal.sha256(script.read_bytes()) and run["hashes"] == {
        "scene_hash": marked["scene_hash"]
    }
    assert "primitive_cube_add" not in json.dumps(run)  # the script's text is never copied in


def test_inline_code_secrets_and_the_pictures_a_render_made_never_enter_the_journal(session):
    session.start()
    session.quiet(_SCENE + "bpy.context.scene.camera = camera('Cam', (0, -6, 2), (80, 0, 0))")
    session.run("python_exec", code="__result__ = 'FINDME-' + 'inline'", args={"api_token": "hunter2", "n": 1})
    session.run(
        "render_still",
        output_path=str(session.tmp / "shot.png"),
        resolution_x=32,
        resolution_y=32,
        samples=1,
        engine="CYCLES",
    )

    text = session.journal_path.read_text()
    assert "hunter2" not in text and "FINDME" not in text and "api_token" in text
    inline, render = session.entries()[1:]
    assert inline["code_sha256"] == journal.sha256("__result__ = 'FINDME-' + 'inline'") and "code" not in inline
    assert inline["arguments"] == {"api_token": journal.REDACTED, "n": 1} and inline["arguments_incomplete"] == [
        "redacted"
    ]
    assert render["kind"] == "render" and render["output"].endswith("shot.png")
    assert render["settings"] == {"resolution_x": 32, "resolution_y": 32, "samples": 1, "engine": "CYCLES"}
    assert len(text) < 3000 and render["transport"] == "bridge"  # no picture, no file contents


def test_a_recipe_that_refused_changed_nothing_and_says_so_and_a_failed_script_is_marked_failed(session):
    session.start()
    with pytest.raises(Exception, match="NoSuchSurface"):
        session.run("recipe_run", recipe="scatter-on-surface", arguments={**SCATTER, "surface": "NoSuchSurface"})
    boom = session.tmp / "boom.py"
    boom.write_text("raise RuntimeError('on purpose')\n")
    session.run("python_exec", script_path=str(boom))
    refused, failed = session.entries()[1:]
    assert refused["status"] == "rejected" and "NoSuchSurface" in refused["error"]
    assert failed["status"] == "failed" and failed["error"] and failed["kind"] == "script"


def test_the_manifest_is_the_part_of_the_journal_that_rebuilds_the_scene(session):
    session.start()
    session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    page = session.run("journal_get", format="manifest")
    assert (
        page["schema"] == journal.MANIFEST_SCHEMA and "imported assets and where they came from" in page["not_recorded"]
    )
    row = page["entries"][1]
    assert set(row) >= {"n", "kind", "recipe", "version", "recipe_sha256", "seed", "arguments", "hashes"}
    assert not ({"seconds", "time", "result_sha256", "job_id", "error"} & set(row))
    only = session.run("journal_get", kind="recipe_run")
    assert only["total"] == 1 and only["entries"][0]["recipe"] == "terrain"


def test_replaying_three_recipe_runs_and_a_script_on_an_empty_file_gives_the_same_hashes(session):
    session.start()
    session.policy(script_roots=(str(session.tmp),))
    script = session.tmp / "mark.py"
    script.write_text(MARK)
    terrain = session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    session.run("recipe_run", recipe="rock-variants", arguments=ROCKS)
    scatter = session.run("recipe_run", recipe="scatter-on-surface", arguments=SCATTER)
    marked = session.run("python_exec", script_path=str(script), args={"name": "Pin", "x": 2})["result"]
    assert scatter["placed"] > 0

    rebuilt = session.tmp / "rebuilt.blend"
    replay = session.run("journal_replay", save_to=str(rebuilt))
    assert replay["complete"] is True and replay["stopped"] is None and replay["operations"] == 4
    assert replay["skipped"] == {"save": 1} and replay["saved"] == str(rebuilt) and rebuilt.is_file()
    assert [item["entry"] for item in replay["ran"]] == [2, 3, 4, 5]
    by_name = {item["name"]: item for item in replay["ran"]}
    # What the replay computed itself, set against what the live session returned at the time.
    assert (
        by_name["terrain"]["hashes"] == {"height_hash": terrain["height_hash"]} and by_name["terrain"]["match"] is True
    )
    assert by_name["scatter-on-surface"]["hashes"] == {"placement_hash": scatter["placement_hash"]}
    assert by_name["mark.py"]["hashes"] == {"scene_hash": marked["scene_hash"]} and by_name["mark.py"]["match"] is True
    assert by_name["rock-variants"].get("hashes") is None  # nothing to compare for a recipe that reports no hash
    assert all(item.get("match", True) for item in replay["ran"])
    assert replay["blender"]


def test_a_replay_can_start_from_a_base_file_and_stop_at_an_entry(session):
    session.start("base")
    session.policy(script_roots=(str(session.tmp),))
    base = session.tmp / "base.blend"
    session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    session.run("recipe_run", recipe="rock-variants", arguments=ROCKS)
    script = session.tmp / "mark.py"
    script.write_text(MARK)
    session.run("python_exec", script_path=str(script))
    journal_file = session.tmp / "base.mcp-journal.jsonl"

    # Entries 1 (save), 2 (terrain), 3 (rocks), 4 (script): replay only the first two onto the saved base.
    first = session.run("journal_replay", path=str(journal_file), base=str(base), until=3)
    assert first["complete"] is True and [i["entry"] for i in first["ran"]] == [2, 3] and first["until"] == 3
    listed = session.run("journal_replay", path=str(journal_file), dry_run=True)
    assert listed["dry_run"] is True and [r["entry"] for r in listed["would_run"]] == [2, 3, 4]
    assert listed["complete"] is True and "ran" not in listed


def test_a_replay_stops_at_the_first_entry_that_returns_other_hashes_and_runs_nothing_after_it(session):
    session.start()
    session.policy(script_roots=(str(session.tmp),))
    session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    script = session.tmp / "mark.py"
    script.write_text(MARK)
    session.run("python_exec", script_path=str(script))
    lines = session.journal_path.read_text().splitlines()
    forged = json.loads(lines[1])
    forged["hashes"] = {"height_hash": "0000000000000000"}
    session.journal_path.write_text("\n".join([lines[0], json.dumps(forged), lines[2]]) + "\n")

    replay = session.run("journal_replay", save_to=str(session.tmp / "never.blend"))
    assert replay["complete"] is False and replay["stopped"]["entry"] == 2 and replay["stopped"]["code"] == "diverged"
    assert "height_hash" in replay["stopped"]["reason"] and "0000000000000000" in replay["stopped"]["reason"]
    assert [item["entry"] for item in replay["ran"]] == [2] and replay["ran"][0]["match"] is False
    assert replay["saved"] is None and not (session.tmp / "never.blend").exists()


def test_a_script_that_fails_during_the_replay_stops_it_with_its_entry_number(session):
    session.start()
    session.policy(script_roots=(str(session.tmp),))
    marker = session.tmp / "ran-once"
    script = session.tmp / "once.py"
    script.write_text(
        "import os\n"
        "if os.path.exists(args['marker']):\n"
        "    raise RuntimeError('this script only works the first time')\n"
        "open(args['marker'], 'w').close()\n"
        "__result__ = {'ok': True}\n"
    )
    mark = session.tmp / "mark.py"
    mark.write_text(MARK)
    session.run("python_exec", script_path=str(mark))
    session.run("python_exec", script_path=str(script), args={"marker": str(marker)})
    session.run("python_exec", script_path=str(mark), args={"name": "After"})

    replay = session.run("journal_replay")
    assert replay["complete"] is False and replay["stopped"]["entry"] == 3
    assert replay["stopped"]["code"] == "command_failed" and "once.py" in replay["stopped"]["reason"]
    assert [item["entry"] for item in replay["ran"]] == [2]  # the entry before it ran; the one after did not


@pytest.mark.parametrize("what", ["changed", "missing"])
def test_a_script_that_is_not_what_was_run_refuses_the_replay_before_anything_runs(session, what):
    session.start()
    session.policy(script_roots=(str(session.tmp),))
    session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    script = session.tmp / "mark.py"
    script.write_text(MARK)
    session.run("python_exec", script_path=str(script))
    if what == "changed":
        script.write_text(MARK + "\n# edited after it was recorded\n")
    else:
        script.unlink()
    replay = session.run("journal_replay")
    assert replay["complete"] is False and replay["ran"] == [] and replay["stopped"]["entry"] == 3
    assert ("has changed" if what == "changed" else "is missing") in replay["stopped"]["reason"]
    assert "Nothing was run" in replay["stopped"]["reason"]


def test_a_replay_runs_only_what_the_journal_names_from_approved_folders(session):
    session.start()
    elsewhere = session.tmp / "elsewhere"
    elsewhere.mkdir()
    script = elsewhere / "mark.py"
    script.write_text(MARK)
    session.run("python_exec", script_path=str(script))

    session.policy(script_roots=())  # an empty file has no project folder to approve a script from
    refused = session.run("journal_replay")
    assert (
        refused["stopped"]["entry"] == 2 and "approved folder" in refused["stopped"]["reason"] and refused["ran"] == []
    )

    approved = session.tmp / "approved"
    approved.mkdir()
    session.policy(script_roots=(str(approved),))
    outside = session.run("journal_replay")
    assert "outside the approved script folders" in outside["stopped"]["reason"] and outside["ran"] == []

    session.policy(script_roots=(str(elsewhere),))
    assert session.run("journal_replay")["complete"] is True


def test_inline_scripts_block_a_replay_until_the_caller_says_they_changed_nothing(session):
    session.start()
    session.policy(script_roots=(str(session.tmp),))
    session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    session.run("python_exec", code="__result__ = len(bpy.data.objects)")
    blocked = session.run("journal_replay")
    assert blocked["complete"] is False and blocked["stopped"]["entry"] == 3 and blocked["ran"] == []
    assert "hash only" in blocked["stopped"]["reason"]
    skipped = session.run("journal_replay", skip=[3])
    assert (
        skipped["complete"] is True
        and skipped["skipped"]["chosen"] == 1
        and [i["entry"] for i in skipped["ran"]] == [2]
    )


def test_arguments_that_lost_a_secret_are_never_replayed(session):
    session.start()
    session.policy(script_roots=(str(session.tmp),))
    script = session.tmp / "mark.py"
    script.write_text(MARK)
    session.run("python_exec", script_path=str(script), args={"api_token": "hunter2"})
    replay = session.run("journal_replay")
    assert replay["stopped"]["entry"] == 2 and "incomplete (redacted)" in replay["stopped"]["reason"]


def test_a_recipe_that_changed_since_it_was_recorded_refuses_the_replay(session):
    session.start()
    session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    lines = session.journal_path.read_text().splitlines()
    entry = json.loads(lines[1])
    entry["recipe_sha256"] = "0" * 64
    session.journal_path.write_text("\n".join([lines[0], json.dumps(entry)]) + "\n")
    replay = session.run("journal_replay")
    assert replay["stopped"]["entry"] == 2 and "has changed since it was recorded" in replay["stopped"]["reason"]
    assert replay["ran"] == []


def test_the_journal_can_be_turned_off(session, monkeypatch):
    session.start()
    monkeypatch.setenv("BLENDER_MCP_JOURNAL", "0")
    session.run("recipe_run", recipe="terrain", arguments=TERRAIN)
    monkeypatch.delenv("BLENDER_MCP_JOURNAL")
    assert [entry["kind"] for entry in session.entries()] == ["save"]
