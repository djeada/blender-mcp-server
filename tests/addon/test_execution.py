"""Tests for Blender execution behavior."""

import os
import sys
import tempfile

import pytest


class TestPythonExecute:
    """Tests for the python.execute command handler."""

    def test_execution_namespace_exposes_safe_mesh_helper(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = callable(mcp_create_mesh) and math.pi > 3",
            },
        )
        assert result["result"] is True

    def test_inline_code_returns_result(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = {'answer': 42}",
            },
        )
        assert result["result"] == {"answer": 42}
        assert result["error"] is None
        assert "duration_seconds" in result

    def test_inline_code_captures_stdout(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "print('hello world')",
            },
        )
        assert "hello world" in result["stdout"]
        assert result["error"] is None

    def test_inline_code_captures_stderr(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "import sys; sys.stderr.write('warn\\n')",
            },
        )
        assert "warn" in result["stderr"]

    def test_inline_code_exception_returns_error(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "raise ValueError('boom')",
            },
        )
        assert result["error"] is not None
        assert result["error"] == "ValueError: boom (script line 1)"
        assert "error_summary" not in result

    def test_status_summary_leaves_out_the_exception_message(self, handler):
        handler.handle("python.execute", {"code": "raise ValueError('private detail')"})
        summary = handler.executor.last_execution["error_summary"]
        assert summary == "ValueError: Blender script failed (script line 1)"

    def test_error_message_is_one_bounded_line(self, handler):
        result = handler.handle("python.execute", {"code": "raise RuntimeError('a\\nb' + 'x' * 2000)"})
        assert result["error"].startswith("RuntimeError: a bxxx") and "\n" not in result["error"]
        assert len(result["error"]) < 600

    @pytest.mark.parametrize(
        ("code", "kind", "line"),
        [
            ("x = 1\nraise ValueError('boom')", "ValueError: boom", 2),
            ("def f():\n    raise KeyError('boom')\n\nf()", "KeyError: 'boom'", 2),
            ("x = 1\ny = 2\nboom boom", "SyntaxError: invalid syntax", 3),
            ("raise ValueError", "ValueError: Blender script failed", 1),
        ],
    )
    def test_error_names_the_failing_script_line(self, handler, code, kind, line):
        result = handler.handle("python.execute", {"code": code})
        assert result["error"] == f"{kind} (script line {line})"
        assert result["result"] is None

    def test_args_passed_to_namespace(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = args['x'] + args['y']",
                "args": {"x": 10, "y": 20},
            },
        )
        assert result["result"] == 30

    def test_bpy_available_in_namespace(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = bpy.context.scene.name",
            },
        )
        assert result["result"] == "Scene"

    def test_no_result_set_returns_null(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "x = 1 + 1",
            },
        )
        assert result["result"] is None
        assert result["error"] is None

    def test_non_json_result_falls_back_to_repr(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = {1, 2, 3}",
            },
        )
        # Sets aren't JSON-serializable, should get repr
        assert result["result"] is not None
        assert result["error"] is None

    def test_missing_code_and_script_raises(self, handler):
        with pytest.raises(ValueError, match="Either"):
            handler.handle("python.execute", {})

    def test_both_code_and_script_raises(self, handler):
        with pytest.raises(ValueError, match="not both"):
            handler.handle(
                "python.execute",
                {
                    "code": "pass",
                    "script_path": "/some/file.py",
                },
            )

    def test_script_path_execution(self, handler, runtime):
        with tempfile.TemporaryDirectory() as tmpdir:
            script = os.path.join(tmpdir, "test_script.py")
            with open(script, "w") as f:
                f.write("__result__ = args['name'] + ' executed'\n")

            # Set the approved roots to include tmpdir
            runtime.settings.approved_script_roots = [tmpdir]
            try:
                result = handler.handle(
                    "python.execute",
                    {
                        "script_path": script,
                        "args": {"name": "test"},
                    },
                )
                assert result["result"] == "test executed"
                assert result["error"] is None
            finally:
                runtime.settings.approved_script_roots = []

    def test_script_path_not_found_raises(self, handler, runtime):
        runtime.settings.approved_script_roots = ["/tmp"]
        try:
            with pytest.raises(FileNotFoundError, match="not found"):
                handler.handle(
                    "python.execute",
                    {
                        "script_path": "/tmp/nonexistent_script_abc123.py",
                    },
                )
        finally:
            runtime.settings.approved_script_roots = []

    def test_blocked_module_import(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "import subprocess",
            },
        )
        assert result["error"] is not None
        assert "blocked" in result["error"].lower() or "ImportError" in result["error"]

    def test_shutil_import_is_allowed(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "import shutil\n__result__ = hasattr(shutil, 'rmtree')",
            },
        )
        assert result["error"] is None
        assert result["result"] is True

    def test_blocked_import_hook_does_not_mutate_global_builtins(self, handler):
        import builtins as pybuiltins

        original_import = pybuiltins.__import__
        handler.handle("python.execute", {"code": "import subprocess"})
        assert pybuiltins.__import__ is original_import

    def test_allowed_module_import(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "import json; __result__ = json.dumps({'ok': True})",
            },
        )
        assert result["error"] is None
        assert result["result"] == '{"ok": true}'


class TestResultSerialization:
    """Additional tests for JSON-safe result handling."""

    def test_nested_dict_result(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = {'a': {'b': [1, 2, 3]}}",
            },
        )
        assert result["result"] == {"a": {"b": [1, 2, 3]}}

    def test_list_result(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = [1, 'two', 3.0, None, True]",
            },
        )
        assert result["result"] == [1, "two", 3.0, None, True]

    def test_string_result(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = 'hello'",
            },
        )
        assert result["result"] == "hello"

    def test_numeric_result(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = 3.14159",
            },
        )
        assert result["result"] == 3.14159

    def test_bool_result(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "__result__ = False",
            },
        )
        assert result["result"] is False

    def test_object_result_uses_repr(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "class Foo: pass\n__result__ = Foo()",
            },
        )
        # Custom objects can't be JSON serialized, should get repr
        assert result["result"] is not None
        assert isinstance(result["result"], str)


class TestOutputBounding:
    """Tests for MCP-106 output size limits and diagnostics."""

    def test_stdout_is_capped(self, handler, addon_module):
        limit = addon_module.execution.MAX_OUTPUT_SIZE
        result = handler.handle(
            "python.execute",
            {
                "code": f"print('x' * {limit + 1000})",
            },
        )
        assert len(result["stdout"]) <= limit + 200  # Allow for truncation message
        assert "truncated" in result["stdout"]

    def test_stderr_is_capped(self, handler, addon_module):
        limit = addon_module.execution.MAX_OUTPUT_SIZE
        result = handler.handle(
            "python.execute",
            {
                "code": f"import sys; sys.stderr.write('e' * {limit + 500})",
            },
        )
        assert len(result["stderr"]) <= limit + 200
        assert "truncated" in result["stderr"]

    def test_short_output_not_capped(self, handler):
        result = handler.handle(
            "python.execute",
            {
                "code": "print('short')",
            },
        )
        assert "truncated" not in result["stdout"]
        assert "short" in result["stdout"]

    def test_last_execution_updated_on_success(self, handler, runtime):
        handler.handle("python.execute", {"code": "__result__ = 1"})
        last = runtime.handler.executor.last_execution
        assert last["status"] == "ok"
        assert last["request_id"] is not None
        assert last["request_id"].startswith("exec-")
        assert last["error_summary"] is None

    def test_last_execution_updated_on_error(self, handler, runtime):
        handler.handle("python.execute", {"code": "raise RuntimeError('oops')"})
        last = runtime.handler.executor.last_execution
        assert last["status"] == "error"
        assert "RuntimeError" in last["error_summary"]

    def test_last_execution_updated_by_job(self, handler, runtime):
        result = handler.handle(
            "python.execute_async",
            {
                "code": "__result__ = 'job_done'",
            },
        )
        runtime.handler.jobs._execute_job(result["job_id"])
        last = runtime.handler.executor.last_execution
        assert last["status"] == "succeeded"
        assert last["request_id"] == result["job_id"]

    def test_truncate_helper(self, addon_module):
        assert addon_module.execution.truncate("short", 100) == "short"
        assert addon_module.execution.truncate("a" * 200, 10) == "a" * 10 + "…"

    def test_request_id_in_execution_result(self, handler, runtime):
        """Every execution should track a request_id."""
        handler.handle("python.execute", {"code": "pass"})
        last = runtime.handler.executor.last_execution
        assert last["request_id"] is not None
        assert last["duration_seconds"] is not None


def test_script_helpers_use_the_same_policy_as_the_entry_point(handler, runtime, tmp_path):
    root = tmp_path / "approved"
    helpers = root / "_shared"
    helpers.mkdir(parents=True)
    entry, helper = root / "main.py", helpers / "common.py"
    source = "# mcp:include _shared/common.py\n__result__ = answer()"
    entry.write_text(source)
    helper.write_text("def answer(): return 42")
    runtime.settings.approved_script_roots = [str(root)]

    def run():
        return handler.handle("python.execute", {"script_path": str(entry)})

    assert run()["result"] == 42
    # Reading an inline string must never expand a path on the Blender host.
    assert "NameError" in handler.handle("python.execute", {"code": source})["error"]
    helper.unlink()
    outside = tmp_path / "unapproved.py"
    outside.write_text("def answer(): return 0")
    helper.symlink_to(outside)
    with pytest.raises(PermissionError, match="outside approved"):
        run()
    entry.write_text("# mcp:include ../unapproved.py\n")
    with pytest.raises(ValueError, match="mcp:include"):
        run()


def test_source_limit_includes_the_shared_file(tmp_path, monkeypatch):
    from addon import script_source

    entry = tmp_path / "test.py"
    entry.write_text("# mcp:include _shared/util.py\n")
    (tmp_path / "_shared").mkdir()
    (tmp_path / "_shared/util.py").write_text("a" * 24)
    monkeypatch.setattr(script_source, "MAX_SOURCE_SIZE", 42)
    with pytest.raises(ValueError, match="source size limit"):
        script_source.read_script(entry)


@pytest.mark.parametrize(
    "code",
    [
        "__result__ = [float('nan'), float('inf')]",
        "class Bad:\n    def __repr__(self): raise ValueError('failure')\n__result__ = Bad()",
        "__result__ = []\n__result__.append(__result__)",
    ],
)
def test_unserializable_results_have_a_wire_safe_fallback(handler, code):
    import json

    outcome = handler.handle("python.execute", {"code": code})
    assert outcome["error"] is None
    assert isinstance(outcome["result"], str)
    json.dumps(outcome, allow_nan=False)


@pytest.mark.parametrize(
    "code",
    [
        "import time\ntime.sleep(0.03)",
        "import time\nclass Slow:\n    def __repr__(self):\n        time.sleep(0.03)\n        return 'late'\n"
        "__result__ = Slow()",
    ],
)
def test_timeout_at_end_of_blocking_call_restores_streams_and_trace(handler, code):
    streams = sys.stdout, sys.stderr
    trace = sys.gettrace()
    try:
        outcome = handler.handle("python.execute", {"code": code, "timeout_seconds": 0.01})
        assert outcome["timed_out"] and outcome["result"] is None
        assert (sys.stdout, sys.stderr) == streams
        assert sys.gettrace() is trace
    finally:
        sys.stdout, sys.stderr = streams
        sys.settrace(trace)
