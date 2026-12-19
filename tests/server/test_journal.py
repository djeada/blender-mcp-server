"""The journal of recipe runs and scripts: what is written, what is never written, where, and what a replay refuses."""

import asyncio
import json
import os
import stat
from dataclasses import replace
from types import SimpleNamespace

import pytest

from blender_mcp_server import journal
from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import policy
from tests.tool_context import tool_context


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("BLENDER_MCP_JOURNAL", "BLENDER_MCP_JOURNAL_DIR", "BLENDER_MCP_JOURNAL_CODE"):
        monkeypatch.delenv(name, raising=False)


# --- what goes into an entry


def test_secrets_are_replaced_at_any_depth_and_the_entry_says_something_was_lost():
    clean_value, flags = journal.sanitize(
        {"name": "x", "api_token": "abc", "nested": {"Password": "p", "ok": 1}, "list": [{"client_secret": "s"}]}
    )
    assert clean_value["api_token"] == journal.REDACTED
    assert clean_value["nested"] == {"Password": journal.REDACTED, "ok": 1}
    assert clean_value["list"] == [{"client_secret": journal.REDACTED}]
    assert flags == {"redacted"} and "abc" not in json.dumps(clean_value)


def test_long_strings_big_lists_and_deep_nesting_are_cut_and_marked():
    value, flags = journal.sanitize({"text": "a" * 5000, "many": list(range(500))})
    assert len(value["text"]) < 200 and "5000 characters" in value["text"] and len(value["many"]) == journal.MAX_ITEMS
    assert flags == {"truncated"}
    deep: dict = {}
    cursor = deep
    for _ in range(12):
        cursor["a"] = {}
        cursor = cursor["a"]
    assert "truncated" in journal.sanitize(deep)[1]


def test_values_json_cannot_carry_become_text_and_plain_values_stay():
    value, flags = journal.sanitize({"n": float("nan"), "i": float("inf"), "obj": object(), "ok": [1, 2.5, True, None]})
    assert (
        value["n"] == "nan"
        and value["i"] == "inf"
        and value["obj"].startswith("<object")
        and value["ok"] == [1, 2.5, True, None]
    )
    assert not flags
    json.dumps(value, allow_nan=False)


def test_the_hash_fields_of_a_result_are_found_and_timings_do_not_change_the_whole_result_hash():
    result = {
        "height_hash": "abc",
        "placement_hash": "def",
        "name": "x",
        "seconds": 1.2,
        "n_hash": 5,
        "long_hash": "x" * 90,
    }
    assert journal.hashes_of(result) == {"height_hash": "abc", "placement_hash": "def"}
    assert journal.hashes_of([1]) == {} and journal.hashes_of(None) == {}
    slow = {**result, "seconds": 99.0, "stdout": "noise", "inner": {"elapsed": 3, "bake_seconds": 4, "keep": 1}}
    fast = {**result, "seconds": 0.1, "stdout": "", "inner": {"elapsed": 1, "bake_seconds": 1, "keep": 1}}
    assert journal.result_sha256(slow) == journal.result_sha256(fast)
    assert journal.result_sha256({**fast, "name": "y"}) != journal.result_sha256(fast)


def test_a_recipe_entry_records_version_source_hash_arguments_seed_and_the_result_hashes():
    recipe = get_recipe("terrain")
    values = recipe.arguments({"seed": 4})
    entry = journal.recipe_entry(recipe, values, result={"height_hash": "h1", "name": "T"}, seconds=1.234)
    assert entry["kind"] == "recipe_run" and entry["status"] == "ok" and entry["recipe"] == "terrain"
    assert entry["version"] == recipe.version and entry["recipe_sha256"] == journal.sha256(recipe.source())
    assert entry["arguments"] == values and entry["seed"] == 4 and entry["seconds"] == 1.23
    assert entry["hashes"] == {"height_hash": "h1"} and len(entry["result_sha256"]) == 64
    assert "arguments_incomplete" not in entry


def test_a_failed_recipe_entry_keeps_the_message_but_no_hashes():
    recipe = get_recipe("terrain")
    entry = journal.recipe_entry(
        recipe, recipe.arguments({}), result={"height_hash": "x"}, status="failed", error="boom " * 200
    )
    assert entry["status"] == "failed" and len(entry["error"]) == 300 and "hashes" not in entry
    assert "seed" in entry and entry["seed"] == 0


def test_a_script_run_by_path_keeps_its_hash_and_never_its_contents(tmp_path):
    script = tmp_path / "build.py"
    script.write_text("SECRET_MARKER = 'do not copy me'\n")
    entry = journal.script_entry(code=None, script_path=str(script), arguments={"count": 3, "api_key": "k"}, seconds=2)
    assert entry["path"] == str(script) and entry["sha256"] == journal.sha256(script.read_bytes())
    assert entry["arguments"] == {"count": 3, "api_key": journal.REDACTED} and entry["arguments_incomplete"] == [
        "redacted"
    ]
    assert "SECRET_MARKER" not in json.dumps(entry) and "code" not in entry


def test_a_relative_script_path_is_resolved_against_the_project_folder(tmp_path):
    (tmp_path / "s.py").write_text("x = 1\n")
    entry = journal.script_entry(code=None, script_path="s.py", arguments=None, project_directory=str(tmp_path))
    assert entry["path"] == str(tmp_path / "s.py") and entry["sha256"] is not None
    missing = journal.script_entry(code=None, script_path="gone.py", arguments=None, project_directory=str(tmp_path))
    assert missing["sha256"] is None


def test_inline_code_is_a_hash_and_a_length_unless_the_user_opts_in(monkeypatch):
    code = "import bpy\nprint('hello')\n"
    entry = journal.script_entry(code=code, script_path=None, arguments={})
    assert entry["code_sha256"] == journal.sha256(code) and entry["code_bytes"] == len(code) and "code" not in entry
    assert "hello" not in json.dumps(entry)
    monkeypatch.setenv("BLENDER_MCP_JOURNAL_CODE", "1")
    assert journal.script_entry(code=code, script_path=None, arguments={})["code"] == code
    assert "code" not in journal.script_entry(code="x = '" + "a" * 5000 + "'", script_path=None, arguments={})


# --- the file


def read_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_entries_are_numbered_in_order_and_the_file_is_append_only(tmp_path):
    path = tmp_path / "scene.mcp-journal.jsonl"
    first = journal.append(path, {"kind": "save", "status": "ok", "path": "a.blend"})
    second = journal.append(path, {"kind": "open", "status": "ok", "path": "a.blend"})
    assert (first["n"], second["n"]) == (1, 2)
    before = path.read_bytes()
    journal.append(path, {"kind": "save", "status": "ok", "path": "b.blend"})
    assert path.read_bytes().startswith(before) and [e["n"] for e in read_lines(path)] == [1, 2, 3]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_file_is_private_to_the_user(tmp_path):
    path = tmp_path / "j.mcp-journal.jsonl"
    journal.append(path, {"kind": "save", "status": "ok", "path": None})
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_planted_link_is_never_written_through(tmp_path):
    target = tmp_path / "victim.txt"
    target.write_text("keep")
    link = tmp_path / "j.mcp-journal.jsonl"
    link.symlink_to(target)
    with pytest.raises(OSError):
        journal.append(link, {"kind": "save", "status": "ok", "path": None})
    assert target.read_text() == "keep"
    stream, _ = journal.entries(link)
    assert list(stream) == []  # and a link is not read as a journal either


def test_a_torn_last_line_is_skipped_and_the_next_entry_starts_on_its_own_line(tmp_path):
    path = tmp_path / "j.mcp-journal.jsonl"
    journal.append(path, {"kind": "save", "status": "ok", "path": "a"})
    with open(path, "ab") as handle:
        handle.write(b'{"n":2,"kind":"sa')  # the process stopped mid-write
    stream, state = journal.entries(path)
    assert [e["n"] for e in stream] == [1] and state["invalid"] == 1
    added = journal.append(path, {"kind": "save", "status": "ok", "path": "b"})
    assert added["n"] == 2
    assert [e["n"] for e in journal.read(path)["entries"]] == [1, 2] and journal.read(path)["invalid_lines"] == 1


def test_lines_that_are_not_entries_are_ignored(tmp_path):
    path = tmp_path / "j.jsonl"
    path.write_text(
        '{"n":1,"kind":"save","status":"ok"}\n'
        "not json\n"
        '{"n":"2","kind":"save"}\n'
        '{"n":3,"kind":"unknown"}\n'
        "[1,2]\n"
        '{"n":4,"kind":"open","status":"ok"}\n' + '{"n":5,"kind":"save","pad":"' + "x" * 20000 + '"}\n'
        '{"n":6,"kind":"save","status":"ok"}\n'
    )
    page = journal.read(path)
    assert [e["n"] for e in page["entries"]] == [1, 4, 6] and page["invalid_lines"] == 5


def test_arguments_too_big_for_a_line_are_replaced_by_their_hash_and_the_entry_says_so(tmp_path):
    path = tmp_path / "j.jsonl"
    big = {"items": [{"name": f"object-{i}", "value": "v" * 80} for i in range(200)]}
    arguments, _ = journal.sanitize(big)
    written = journal.append(path, {"kind": "script", "status": "ok", "path": "/s.py", "arguments": arguments})
    assert written["arguments"].keys() == {"sha256", "bytes"} and "too_large" in written["arguments_incomplete"]
    assert len(path.read_bytes()) <= journal.MAX_LINE_BYTES + 2


def test_a_journal_stops_growing_at_its_limits(tmp_path, monkeypatch):
    path = tmp_path / "j.jsonl"
    monkeypatch.setattr(journal, "MAX_ENTRIES", 3)
    for _ in range(3):
        journal.append(path, {"kind": "save", "status": "ok", "path": None})
    with pytest.raises(journal.JournalFullError):
        journal.append(path, {"kind": "save", "status": "ok", "path": None})
    monkeypatch.setattr(journal, "MAX_ENTRIES", 100)
    monkeypatch.setattr(journal, "MAX_FILE_BYTES", 50)
    with pytest.raises(journal.JournalFullError):
        journal.append(path, {"kind": "save", "status": "ok", "path": None})
    assert journal.read(path)["entries"] == []  # too big to trust as a journal on read, as on write


def test_reading_pages_filters_and_says_where_the_next_page_starts(tmp_path):
    path = tmp_path / "j.jsonl"
    for index in range(7):
        journal.append(path, {"kind": "save" if index % 2 else "open", "status": "ok", "path": str(index)})
    page = journal.read(path, offset=0, limit=3)
    assert [e["path"] for e in page["entries"]] == ["0", "1", "2"] and page["total"] == 7 and page["next_offset"] == 3
    last = journal.read(path, offset=6, limit=3)
    assert [e["path"] for e in last["entries"]] == ["6"] and last["next_offset"] is None
    saves = journal.read(path, kind="save")
    assert saves["total"] == 3 and [e["path"] for e in saves["entries"]] == ["1", "3", "5"]
    assert journal.read(tmp_path / "missing.jsonl") == {
        "total": 0,
        "offset": 0,
        "next_offset": None,
        "entries": [],
        "invalid_lines": 0,
    }


# --- where it lives


def test_a_saved_project_gets_a_journal_next_to_it(tmp_path):
    where, why = journal.location({"filepath": str(tmp_path / "island.blend")}, policy.Policy(), 9876)
    assert where == tmp_path / "island.mcp-journal.jsonl" and why is None


def test_an_unsaved_project_gets_nothing(tmp_path):
    assert journal.location({"filepath": None, "saved": False}, policy.Policy(), 9876) == (
        None,
        "the project is not saved",
    )
    assert journal.location(None, policy.Policy(), 9876)[0] is None


def test_an_approved_folder_takes_unsaved_sessions_but_only_when_absolute(tmp_path, monkeypatch):
    monkeypatch.setenv("BLENDER_MCP_JOURNAL_DIR", str(tmp_path))
    where, _ = journal.location({"filepath": None}, policy.Policy(), 9876)
    assert where == tmp_path / "unsaved-9876.mcp-journal.jsonl"
    saved, _ = journal.location({"filepath": str(tmp_path / "a.blend")}, policy.Policy(), 9876)
    assert saved == tmp_path / "a.mcp-journal.jsonl"  # a saved project still keeps its own
    monkeypatch.setenv("BLENDER_MCP_JOURNAL_DIR", "relative/dir")
    assert journal.location({"filepath": None}, policy.Policy(), 9876)[0] is None


def test_the_journal_can_be_switched_off(tmp_path, monkeypatch):
    monkeypatch.setenv("BLENDER_MCP_JOURNAL", "0")
    assert journal.location({"filepath": str(tmp_path / "a.blend")}, policy.Policy(), 1) == (
        None,
        "turned off by BLENDER_MCP_JOURNAL",
    )


def test_output_roots_decide_whether_the_journal_may_be_written(tmp_path):
    inside, outside = tmp_path / "work", tmp_path / "elsewhere"
    allowed = replace(policy.Policy(), output_roots=(str(inside),))
    assert journal.location({"filepath": str(inside / "a.blend")}, allowed, 1)[0] == inside / "a.mcp-journal.jsonl"
    where, why = journal.location({"filepath": str(outside / "a.blend")}, allowed, 1)
    assert where is None and "output_roots" in why
    none_allowed = replace(policy.Policy(), output_roots=())
    assert journal.location({"filepath": str(inside / "a.blend")}, none_allowed, 1)[0] is None


# --- recording across a session


class Connection(SimpleNamespace):
    """The part of BlenderConnection the journal uses, with the project's path changeable between calls."""

    def __init__(self, filepath=None, host="127.0.0.1", config=None, fail=False):
        super().__init__(host=host, port=4242, policy=config or policy.Policy(), filepath=filepath, fail=fail)
        self.recorder = journal.Recorder(self)

    async def send_command(self, command, params=None):
        assert command == "project.get_info"
        if self.fail:
            raise ConnectionError("gone")
        return {"filepath": self.filepath, "saved": bool(self.filepath)}


def run(coroutine):
    return asyncio.run(coroutine)


def test_nothing_is_written_while_unsaved_and_the_first_save_brings_the_waiting_entries_along(tmp_path):
    connection = Connection()
    for index in range(3):
        run(connection.recorder.record({"kind": "save", "status": "ok", "path": f"early-{index}"}))
    assert list(tmp_path.iterdir()) == [] and connection.recorder.status()["waiting_for_a_save"] == 3
    assert connection.recorder.reason == "the project is not saved"

    connection.filepath = str(tmp_path / "scene.blend")
    run(connection.recorder.record(journal.project_entry("save", connection.filepath)))
    path = tmp_path / "scene.mcp-journal.jsonl"
    entries = read_lines(path)
    assert [e["n"] for e in entries] == [1, 2, 3, 4]
    assert [e["path"] for e in entries] == ["early-0", "early-1", "early-2", connection.filepath]
    assert all("time" in e for e in entries) and connection.recorder.status()["waiting_for_a_save"] == 0
    assert connection.recorder.path == path and connection.recorder.written == 4 and connection.recorder.reason is None


def test_opening_another_project_forgets_what_was_waiting_for_the_old_one(tmp_path):
    connection = Connection()
    run(connection.recorder.record({"kind": "save", "status": "ok", "path": "old"}))
    connection.filepath = str(tmp_path / "other.blend")
    run(connection.recorder.record(journal.project_entry("open", connection.filepath), forget_unsaved=True))
    assert [e["kind"] for e in read_lines(tmp_path / "other.mcp-journal.jsonl")] == ["open"]


def test_the_waiting_entries_are_bounded(monkeypatch):
    monkeypatch.setattr(journal, "MAX_BUFFER", 5)
    connection = Connection()
    for index in range(8):
        run(connection.recorder.record({"kind": "save", "status": "ok", "path": str(index)}))
    assert [e["path"] for e in connection.recorder.buffer] == [
        "3",
        "4",
        "5",
        "6",
        "7",
    ] and connection.recorder.dropped == 3


def test_a_blender_on_another_machine_is_never_journaled_here(tmp_path):
    connection = Connection(filepath=str(tmp_path / "a.blend"), host="10.1.2.3")
    run(connection.recorder.record({"kind": "save", "status": "ok", "path": None}))
    assert list(tmp_path.iterdir()) == [] and connection.recorder.reason == "Blender is on another machine"


def test_a_journal_that_cannot_be_written_never_breaks_the_call(tmp_path):
    connection = Connection(filepath=str(tmp_path / "missing-folder" / "a.blend"))
    run(connection.recorder.record({"kind": "save", "status": "ok", "path": None}))  # must not raise
    assert connection.recorder.reason.startswith("could not write")
    broken = Connection(fail=True)
    run(broken.recorder.record({"kind": "save", "status": "ok", "path": None}))
    assert broken.recorder.reason == "project information unavailable" and not broken.recorder.buffer


def test_the_command_allowlist_can_keep_the_journal_from_asking_for_the_project(tmp_path):
    only_status = replace(policy.Policy(), allowed_commands=("render.still",))
    connection = Connection(filepath=str(tmp_path / "a.blend"), config=only_status)
    run(connection.recorder.record({"kind": "save", "status": "ok", "path": None}))
    assert list(tmp_path.iterdir()) == []


# --- what a replay will run


def fake_recipe(recipe_id="terrain", version=1, source="print(1)"):
    return SimpleNamespace(
        id=recipe_id,
        version=version,
        path=f"/lib/{recipe_id}.py",
        source=lambda: source,
        arguments=lambda values: {"seed": 0, **values},
    )


def entry(n, **fields):
    base = {"n": n, "kind": "recipe_run", "status": "ok", "recipe": "terrain", "version": 1, "arguments": {"seed": 2}}
    base["recipe_sha256"] = journal.sha256("print(1)")
    return {**base, **fields}


def make_plan(items, until=None, recipe=None, inline=True, hashes=None):
    recipe = recipe or fake_recipe()
    return journal.plan(
        items,
        until,
        find_recipe=lambda name: recipe if name == recipe.id else (_ for _ in ()).throw(KeyError(name)),
        inline_allowed=inline,
        file_hash=(hashes or {}).get,
    )


def test_a_plan_runs_recipes_and_scripts_in_order_and_expects_their_hashes(tmp_path):
    script = tmp_path / "s.py"
    items = [
        entry(1, hashes={"height_hash": "h"}),
        {"n": 2, "kind": "render", "status": "ok", "tool": "render_still"},
        {"n": 3, "kind": "script", "status": "ok", "path": str(script), "sha256": "aa", "arguments": {"k": 1}},
        {"n": 4, "kind": "save", "status": "ok", "path": "x.blend"},
        entry(5, recipe="terrain", status="rejected"),
    ]
    made = make_plan(items, hashes={str(script): "aa"})
    assert made.refused is None and made.skipped == {"render": 1, "save": 1, "rejected": 1}
    assert [row["n"] for row in made.rows] == [1, 3]
    first, second = made.operations
    assert first == {
        "recipe": {"id": "terrain", "code": "print(1)", "script_path": None, "args": {"seed": 2}},
        "expect": {"height_hash": "h"},
    }
    assert second == {"recipe": {"id": "s.py", "code": None, "script_path": str(script), "args": {"k": 1}}}


def test_without_inline_code_a_recipe_is_run_from_its_file():
    made = make_plan([entry(1)], inline=False)
    assert (
        made.operations[0]["recipe"]["code"] is None
        and made.operations[0]["recipe"]["script_path"] == "/lib/terrain.py"
    )


def test_until_stops_the_plan_after_that_entry():
    made = make_plan([entry(1), entry(2), entry(3)], until=2)
    assert [row["n"] for row in made.rows] == [1, 2]


@pytest.mark.parametrize(
    ("change", "text"),
    [
        ({"status": "failed"}, "failed when it was recorded"),
        ({"arguments_incomplete": ["redacted"]}, "arguments are incomplete (redacted)"),
        ({"arguments": None}, "no arguments"),
        ({"recipe": "nothing-like-it"}, "does not exist"),
        ({"version": 7}, "version 1 now; the journal has 7"),
        ({"recipe_sha256": "0" * 64}, "has changed since it was recorded"),
    ],
)
def test_a_recipe_entry_that_cannot_be_repeated_refuses_the_plan_and_names_itself(change, text):
    made = make_plan([entry(1), entry(2, **change), entry(3)])
    assert made.refused["entry"] == 2 and text in made.refused["reason"]
    assert [row["n"] for row in made.rows] == [1]  # the caller must not run a partial plan: it checks `refused`


def test_arguments_that_no_longer_fit_the_recipe_refuse_the_plan():
    recipe = fake_recipe()

    def strict(values):
        raise ValueError("size is too big")

    recipe.arguments = strict
    made = make_plan([entry(1)], recipe=recipe)
    assert made.refused["entry"] == 1 and "no longer fit recipe terrain: size is too big" in made.refused["reason"]


def script(n, **fields):
    return {"n": n, "kind": "script", "status": "ok", "arguments": {}, **fields}


def test_scripts_must_be_where_they_were_and_unchanged():
    path = "/work/build.py"
    assert make_plan([script(1, path=path, sha256="aa")], hashes={path: "aa"}).refused is None
    changed = make_plan([script(1, path=path, sha256="aa")], hashes={path: "bb"})
    assert "build.py has changed since it was recorded" in changed.refused["reason"]
    gone = make_plan([script(1, path=path, sha256="aa")], hashes={})
    assert "build.py is missing" in gone.refused["reason"]


def test_inline_code_is_replayed_only_when_its_text_was_kept_and_the_policy_allows_it():
    code = "x = 1"
    kept = script(1, code=code, code_sha256=journal.sha256(code))
    assert make_plan([kept]).operations[0]["recipe"] == {
        "id": "inline code",
        "code": code,
        "script_path": None,
        "args": {},
    }
    assert "does not allow inline code" in make_plan([kept], inline=False).refused["reason"]
    hash_only = script(1, code_sha256=journal.sha256(code), code_bytes=5)
    assert "recorded as a hash only" in make_plan([hash_only]).refused["reason"]
    tampered = script(1, code="x = 2", code_sha256=journal.sha256(code))
    assert "recorded as a hash only" in make_plan([tampered]).refused["reason"]


def test_a_started_background_job_is_replayed_without_a_hash_to_check():
    made = make_plan([entry(1, status="started", job_id="job-3")])
    assert made.refused is None and "expect" not in made.operations[0]


# --- the manifest


def test_the_manifest_row_keeps_what_rebuilds_a_scene_and_drops_timings_and_noise():
    row = journal.manifest_row(
        entry(
            3,
            seed=2,
            hashes={"height_hash": "h"},
            seconds=1.5,
            time="2026-01-01T00:00:00Z",
            job_id="j",
            error="x",
            result_sha256="r",
        )
    )
    assert row == {
        "n": 3,
        "kind": "recipe_run",
        "status": "ok",
        "recipe": "terrain",
        "version": 1,
        "recipe_sha256": journal.sha256("print(1)"),
        "seed": 2,
        "arguments": {"seed": 2},
        "hashes": {"height_hash": "h"},
    }


def test_entries_the_caller_names_are_skipped_so_a_read_only_inline_script_does_not_block_a_replay():
    inline = script(2, code_sha256=journal.sha256("print(bpy.data.objects)"), code_bytes=23)
    blocked = make_plan([entry(1), inline, entry(3)])
    assert blocked.refused["entry"] == 2
    allowed = journal.plan(
        [entry(1), inline, entry(3)],
        None,
        find_recipe=lambda name: fake_recipe(),
        inline_allowed=True,
        skip=(2,),
    )
    assert allowed.refused is None and [row["n"] for row in allowed.rows] == [1, 3] and allowed.skipped == {"chosen": 1}


# --- the tools, with a stand-in for Blender


def test_journal_get_reads_the_journal_next_to_the_saved_project_in_pages(tmp_path):
    from blender_mcp_server.tools.journal import journal_get

    blend = tmp_path / "island.blend"
    path = tmp_path / "island.mcp-journal.jsonl"
    for index in range(5):
        journal.append(path, {"kind": "save", "status": "ok", "path": str(index), "seconds": 1.5, "time": "t"})
    ctx = tool_context(Connection(filepath=str(blend)))
    page = run(journal_get(ctx, offset=1, limit=2, kind=None, format="entries", path=None))
    assert page["journal"] == str(path) and page["total"] == 5 and [e["path"] for e in page["entries"]] == ["1", "2"]
    assert page["next_offset"] == 3 and page["recorder"]["written"] == 0
    manifest = run(journal_get(ctx, offset=0, limit=1, kind=None, format="manifest", path=None))
    assert manifest["schema"] == journal.MANIFEST_SCHEMA and "seconds" not in manifest["entries"][0]


def test_journal_get_says_why_there_is_no_journal_instead_of_failing(tmp_path):
    from blender_mcp_server.tools.journal import journal_get

    unsaved = run(journal_get(tool_context(Connection()), offset=0, limit=10, kind=None, format="entries", path=None))
    assert unsaved["journal"] is None and unsaved["reason"] == "the project is not saved" and unsaved["entries"] == []
    restricted = replace(policy.Policy(), output_roots=(str(tmp_path / "work"),))
    outside = Connection(filepath=str(tmp_path / "elsewhere" / "a.blend"), config=restricted)
    blocked = run(journal_get(tool_context(outside), offset=0, limit=10, kind=None, format="entries", path=None))
    assert blocked["journal"] is None and "output_roots" in blocked["reason"] and blocked["total"] == 0


def test_a_journal_the_caller_names_must_be_absolute_a_jsonl_file_and_inside_the_output_roots(tmp_path):
    from blender_mcp_server.tools.journal import journal_get

    ctx = tool_context(Connection(filepath=str(tmp_path / "a.blend")))
    for bad, message in (("rel/j.jsonl", "absolute"), (str(tmp_path / "j.txt"), ".jsonl")):
        with pytest.raises(ValueError, match=message):
            run(journal_get(ctx, offset=0, limit=10, kind=None, format="entries", path=bad))
    named = tmp_path / "other.jsonl"
    journal.append(named, {"kind": "open", "status": "ok", "path": "x"})
    assert run(journal_get(ctx, offset=0, limit=10, kind=None, format="entries", path=str(named)))["total"] == 1
    restricted = Connection(
        filepath=str(tmp_path / "a.blend"), config=replace(policy.Policy(), output_roots=(str(tmp_path / "w"),))
    )
    with pytest.raises(PermissionError, match="output_roots"):
        run(journal_get(tool_context(restricted), offset=0, limit=10, kind=None, format="entries", path=str(named)))


def test_the_command_allowlist_governs_reading_and_replaying(tmp_path):
    from blender_mcp_server.tools.journal import journal_get, journal_replay

    only_render = replace(policy.Policy(), allowed_commands=("render.still",))
    ctx = tool_context(Connection(filepath=str(tmp_path / "a.blend"), config=only_render))
    with pytest.raises(PermissionError, match="journal.read"):
        run(journal_get(ctx, offset=0, limit=10, kind=None, format="entries", path=None))
    with pytest.raises(PermissionError, match="journal.replay"):
        run(
            journal_replay(
                ctx, until=None, skip=None, base=None, save_to=None, dry_run=False, path=None, timeout_seconds=None
            )
        )


def test_a_dry_run_plans_without_the_headless_transport_but_a_real_run_needs_it(tmp_path):
    from blender_mcp_server.tools.journal import journal_replay

    path = tmp_path / "a.mcp-journal.jsonl"
    journal.append(path, {"kind": "save", "status": "ok", "path": "a.blend"})

    def replay(config, dry_run):
        ctx = tool_context(Connection(filepath=str(tmp_path / "a.blend"), config=config))
        return run(
            journal_replay(
                ctx, until=None, skip=None, base=None, save_to=None, dry_run=dry_run, path=None, timeout_seconds=None
            )
        )

    bridge_only = policy.Policy()
    plan = replay(bridge_only, dry_run=True)
    assert plan["complete"] is True and plan["would_run"] == [] and plan["can_run"] is False
    with pytest.raises(PermissionError, match="eadless"):
        replay(bridge_only, dry_run=False)
    assert replay(replace(bridge_only, transports=("bridge", "headless")), dry_run=True)["can_run"] is True


def test_a_page_stops_early_rather_than_return_more_than_a_page_of_text(tmp_path, monkeypatch):
    from blender_mcp_server.tools import journal as tools

    monkeypatch.setattr(tools, "PAGE_BYTES", 400)
    path = tmp_path / "j.jsonl"
    for index in range(6):
        journal.append(path, {"kind": "save", "status": "ok", "path": "p" * 150 + str(index)})
    page = tools._page(path, 0, 50, None)
    assert 1 <= len(page["entries"]) < 6 and page["next_offset"] == len(page["entries"]) and page["total"] == 6
    rest = tools._page(path, page["next_offset"], 50, None)
    assert rest["entries"][0]["n"] == page["entries"][-1]["n"] + 1


def test_script_fingerprint_covers_its_shared_helper(tmp_path):
    entry = tmp_path / "main.py"
    helper = tmp_path / "_shared" / "util.py"
    helper.parent.mkdir()
    entry.write_text("# mcp:include _shared/util.py\n__result__ = answer\n")
    helper.write_text("answer = 42\n")
    initial = journal.script_entry(code=None, script_path=str(entry), arguments={})
    helper.write_text("answer = 43\n")
    assert journal.script_entry(code=None, script_path=str(entry), arguments={})["sha256"] != initial["sha256"]


def test_separate_recorders_do_not_mix_unsaved_projects(tmp_path):
    a, b = Connection(), Connection()
    run(a.recorder.record(journal.project_entry("save", "a pending")))
    run(b.recorder.record(journal.project_entry("save", "b pending")))
    for name, conn in [("b", b), ("a", a)]:
        conn.filepath = str(tmp_path / f"{name}.blend")
        run(conn.recorder.record(journal.project_entry("save", conn.filepath)))
        rows = read_lines(tmp_path / f"{name}.mcp-journal.jsonl")
        assert [row["path"] for row in rows] == [f"{name} pending", conn.filepath]
        assert conn.recorder.written == 2


def test_a_partial_flush_never_replays_a_successful_row(tmp_path, monkeypatch):
    conn = Connection()
    for label in ("one", "two", "three"):
        run(conn.recorder.record(journal.project_entry("save", label)))
    conn.filepath = str(tmp_path / "model.blend")
    real_write = os.write

    def stop_after_one(fd, data):
        if conn.recorder.written == 1:
            raise OSError("disk full")
        return real_write(fd, data)

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", stop_after_one)
        run(conn.recorder.record(journal.project_entry("save", conn.filepath)))
    assert conn.recorder.written == 1 and len(conn.recorder.buffer) == 2
    run(conn.recorder.record(journal.project_entry("save", "retry")))
    rows = read_lines(tmp_path / "model.mcp-journal.jsonl")
    assert [row["path"] for row in rows] == ["one", "two", "three", "retry"]
    assert conn.recorder.written == 4 and not conn.recorder.buffer


def test_journal_retries_short_writes(tmp_path, monkeypatch):
    path = tmp_path / "model.mcp-journal.jsonl"
    real_write = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: real_write(fd, data[:7]))
    row = journal.append(path, {"kind": "save", "path": "model.blend"})
    assert read_lines(path) == [row]


def test_headless_render_never_flushes_a_live_unsaved_project(tmp_path):
    live = Connection()
    run(live.recorder.record(journal.project_entry("save", "pending")))
    source = tmp_path / "other.blend"
    source.touch()
    entry = journal.render_entry("render_still", "/tmp/render.png", {}, "headless", 0.1)
    journal.record_headless(entry, str(source), live.policy)
    assert [row["kind"] for row in read_lines(tmp_path / "other.mcp-journal.jsonl")] == ["render"]
    assert live.recorder.status()["waiting_for_a_save"] == 1
