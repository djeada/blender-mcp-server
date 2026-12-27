"""Tests for the helpers behind scripts/setup.sh, start.sh and record_demos.sh."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parent.parent / "scripts" / "lib"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, LIB / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


client_config = _load("client_config")
demo_record = _load("demo_record")
integration_part = _load("../integration_part")


@pytest.mark.parametrize("count", [1, 4, 100])
def test_integration_parts_hold_every_file_once(count, capsys):
    printed = []
    for index in range(1, count + 1):
        assert integration_part.main([f"{index}/{count}"]) == 0
        printed += capsys.readouterr().out.split()
    files = sorted(p.relative_to(integration_part.ROOT).as_posix() for p in integration_part.TESTS.glob("test_*.py"))
    assert sorted(printed) == files


def test_integration_part_times_name_real_files():
    assert set(integration_part.SECONDS) <= {path.stem for path in integration_part.TESTS.glob("test_*.py")}


@pytest.mark.parametrize("args", [[], ["0/4"], ["5/4"], ["2"], ["a/b"], ["1/4", "2/4"]])
def test_integration_part_rejects_bad_shares(args, capsys):
    assert integration_part.main(args) == 2
    assert "Usage:" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="bash helpers")
@pytest.mark.parametrize("mode", ["--gui", "--background", "--bridge"])
def test_run_demo_requires_demo_after_mode(mode):
    script = LIB.parent / "run_demo.sh"
    result = subprocess.run(["bash", str(script), mode], capture_output=True, text=True)
    assert result.returncode != 0
    assert "Usage:" in result.stderr
    assert "DEMO" in result.stderr
    assert "unbound variable" not in result.stderr
    assert not result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="bash helpers")
@pytest.mark.parametrize("args", [[], ["--help"]])
def test_run_demo_help(args):
    script = LIB.parent / "run_demo.sh"
    result = subprocess.run(["bash", str(script), *args], capture_output=True, text=True, check=True)
    assert "Usage:" in result.stdout
    assert not result.stderr


class TestClientConfig:
    @pytest.mark.parametrize(
        "args",
        [
            ["server-json"],
            ["claude-json"],
            ["claude-desktop"],
            ["claude-json", "new.json"],
            ["claude-desktop", "new.json"],
            ["claude-json", "existing.json"],
            ["claude-desktop", "existing.json"],
        ],
    )
    def test_missing_operands(self, args, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        config = tmp_path / "existing.json"
        config.write_text('{"theme": "dark"}')
        assert client_config.main(args) == 2
        output = capsys.readouterr()
        assert not output.out
        assert f"client_config.py {args[0]} " in output.err
        assert "Traceback" not in output.err
        assert list(tmp_path.iterdir()) == [config]
        assert config.read_text() == '{"theme": "dark"}'

    def test_codex_env_without_pairs(self, capsys):
        assert client_config.main(["codex-env"]) == 0
        assert capsys.readouterr().out.strip() == "{}"

    def test_claude_mcp_config(self, tmp_path):
        out = tmp_path / "mcp.json"
        client_config.main(["claude-json", str(out), "/venv/bin/server", "BLENDER_MCP_PORT=9877", "A=b=c"])
        server = json.loads(out.read_text())["mcpServers"]["blender"]
        assert server["command"] == "/venv/bin/server"
        assert server["env"] == {"BLENDER_MCP_PORT": "9877", "A": "b=c"}

    def test_codex_env_is_inline_toml(self, capsys):
        client_config.main(["codex-env", "BLENDER_MCP_PORT=9877", 'P=/a "b"'])
        assert capsys.readouterr().out.strip() == '{BLENDER_MCP_PORT = "9877", P = "/a \\"b\\""}'

    def test_claude_desktop_merge_keeps_other_servers_and_backs_up(self, tmp_path):
        config = tmp_path / "claude_desktop_config.json"
        config.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}))
        client_config.main(["claude-desktop", str(config), "/venv/bin/server", "K=V"])
        data = json.loads(config.read_text())
        assert data["theme"] == "dark"
        assert data["mcpServers"]["other"] == {"command": "x"}
        assert data["mcpServers"]["blender"] == {"command": "/venv/bin/server", "env": {"K": "V"}}
        assert (tmp_path / "claude_desktop_config.json.bak").exists()


DEMO = """# Demo

<!-- prompt:start -->
```text
Build a cube
and render it.
```
<!-- prompt:end -->

<!-- record:start -->
old
<!-- record:end -->
"""


class TestDemoRecord:
    def test_prompt_is_extracted_as_one_line(self, tmp_path):
        demo = tmp_path / "demo.md"
        demo.write_text(DEMO)
        assert demo_record.read_prompt(demo) == "Build a cube and render it."

    def test_claude_transcript_keeps_only_blender_calls(self, tmp_path):
        events = [
            {"type": "system", "subtype": "init", "model": "m1"},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "id": "1", "name": "Read", "input": {}},
                        {
                            "type": "tool_use",
                            "id": "2",
                            "name": "mcp__blender__blender_python_exec",
                            "input": {"code": "a\nb"},
                        },
                    ]
                },
            },
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "is_error": True}]}},
            {"type": "result", "result": "Done, see [render](</tmp/x.png>).", "duration_ms": 4000},
        ]
        transcript = tmp_path / "t.jsonl"
        transcript.write_text("\n".join(json.dumps(e) for e in events))
        demo = tmp_path / "demo.md"
        demo.write_text(DEMO)
        demo_record.update(demo, transcript, "claude", "1.0")
        text = demo.read_text()
        assert "1 Blender tool calls" in text
        assert "returned an error" not in text  # the failing call was Read, not Blender
        assert "`blender_python_exec` — Python, 2 lines" in text
        assert "Done, see render." in text
        assert "old" not in text

    def test_codex_transcript(self):
        events = [
            {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "blender",
                    "tool": "blender_render_still",
                    "arguments": '{"output_path": "/tmp/a.png"}',
                },
            },
            {
                "type": "item.completed",
                "item": {"type": "mcp_tool_call", "server": "other", "tool": "x", "arguments": {}},
            },
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Rendered."}},
        ]
        parsed = demo_record.parse_codex(events)
        assert parsed["calls"] == [("blender_render_still", {"output_path": "/tmp/a.png"})]
        assert parsed["answer"] == "Rendered."

    def test_update_refuses_transcript_without_blender_calls(self, tmp_path):
        transcript = tmp_path / "t.jsonl"
        transcript.write_text("")
        demo = tmp_path / "demo.md"
        demo.write_text(DEMO)
        with pytest.raises(SystemExit):
            demo_record.update(demo, transcript, "claude", "1.0")
        assert demo.read_text() == DEMO


@pytest.mark.skipif(sys.platform == "win32", reason="bash helpers")
@pytest.mark.parametrize(("port", "suffix"), [(None, ""), ("9876", ""), ("9877", "-9877")])
def test_each_bridge_port_keeps_its_own_pid_and_log(tmp_path, port, suffix):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "BLENDER_MCP_STATE_DIR": str(tmp_path)}
    if port:
        env["BLENDER_MCP_PORT"] = port
    script = f'source "{LIB / "common.sh"}"; echo "$BLENDER_PID_FILE"; echo "$BLENDER_LOG"'
    out = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True).stdout
    assert out.split() == [str(tmp_path / f"blender{suffix}.pid"), str(tmp_path / f"blender{suffix}.log")]


@pytest.mark.skipif(sys.platform == "win32", reason="bash helpers")
@pytest.mark.parametrize("configured", [False, True])
def test_mcp_client_env_preserves_tool_selection(tmp_path, configured):
    settings = {
        "BLENDER_MCP_PROFILE": "compact",
        "BLENDER_MCP_ENABLE_GROUPS": "modeling,render",
        "BLENDER_MCP_ALLOWED_GROUPS": "scene,modeling",
    }
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "BLENDER_MCP_STATE_DIR": str(tmp_path)}
    if configured:
        env.update(settings)
    script = f'source "{LIB / "common.sh"}"; mcp_server_env'
    out = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True).stdout
    tool_settings = dict(line.split("=", 1) for line in out.splitlines() if line.partition("=")[0] in settings)
    assert tool_settings == (settings if configured else {})


@pytest.mark.skipif(sys.platform == "win32", reason="bash helpers")
@pytest.mark.parametrize("args", [["-h"], ["--help"], ["--unknown"], ["--help", "extra"], []])
def test_stop_only_terminates_the_recorded_process_without_arguments(tmp_path, args):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "BLENDER_MCP_STATE_DIR": str(tmp_path)}
    pid_file = tmp_path / "blender.pid"
    with subprocess.Popen(["sleep", "30"]) as process:
        try:
            pid_file.write_text(str(process.pid))
            result = subprocess.run(
                ["bash", str(LIB.parent / "stop.sh"), *args], env=env, capture_output=True, text=True, timeout=12
            )
            if not args:
                assert result.returncode == 0
                assert process.wait(timeout=2) != 0
                assert not pid_file.exists()
                return
            assert process.poll() is None
            assert pid_file.read_text() == str(process.pid)
            if args in (["-h"], ["--help"]):
                assert result.returncode == 0
                assert "Usage:" in result.stdout
                assert not result.stderr
            else:
                assert result.returncode != 0
                assert "Usage:" in result.stderr
        finally:
            if process.poll() is None:
                process.terminate()
