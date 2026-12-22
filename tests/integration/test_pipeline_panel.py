"""The Asset Pipeline panel in a real Blender window, against a project an MCP session made.

Needs a display or xvfb-run. BLENDER_MCP_INTEGRATION=1 pytest tests/integration/test_pipeline_panel.py --no-cov
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.test_blender_bridge import BLENDER, pytestmark  # noqa: F401 - shared gate
from tests.integration.test_pipeline_asset_tool import _prepared, project, session  # noqa: F401 - fixture

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "blender_mcp_bridge"

# Runs inside Blender. A timer does one step at a time, so the panels draw in between.
_CLICKS = r"""
import importlib, json, sys, time, traceback
import bpy
from pathlib import Path

drawn = {}

def counted(name, draw):
    def wrapper(self, context):
        draw(self, context)
        drawn[name] = drawn.get(name, 0) + 1
    return wrapper

project, python, policy, out = sys.argv[sys.argv.index('--') + 1:]
bpy.ops.preferences.addon_enable(module='blender_mcp_bridge')
panel = importlib.import_module('blender_mcp_bridge.pipeline_panel')
sections = [item for item in panel.classes if issubclass(item, bpy.types.Panel)]
for item in reversed(sections):
    bpy.utils.unregister_class(item)
for item in sections:
    item.bl_category = 'Item'  # the tab a new window shows; Blender 3.6 cannot change it from a script
    item.bl_options = set()  # every section open, so each one is drawn
    item.draw = counted(item.__name__, item.draw)
    bpy.utils.register_class(item)
preferences = bpy.context.preferences.addons['blender_mcp_bridge'].preferences
preferences.server_python, preferences.pipeline_policy = python, policy
settings = bpy.context.window_manager.mcp_pipeline
seen, began = {}, time.time()
bpy.context.preferences.use_preferences_save = False

def shown():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.spaces.active.show_region_ui = True
                area.tag_redraw()

def script():
    assert not bpy.ops.mcp.pipeline_build.poll()
    settings.project = project
    assert bpy.ops.mcp.pipeline_connect() == {'FINISHED'}
    yield lambda: panel.state.overview
    seen['assets'] = sorted(item['id'] for item in panel._items('asset'))
    settings.template = 'guild-weapon-item'
    yield lambda: panel.state.template and len(settings.values)
    seen['parameters'] = sorted(item.name for item in settings.values)
    settings.values['kind'].text = 'axe'
    settings.values['length'].text = '99'
    settings.new_asset = 'panel-axe'
    bpy.ops.mcp.pipeline_create()
    yield lambda: panel.state.failed
    seen['refused'] = panel.state.message
    settings.values['length'].text = '0.8'
    bpy.ops.mcp.pipeline_create()
    yield lambda: settings.asset == 'panel-axe' and not panel.client.busy
    bpy.ops.mcp.pipeline_build()
    yield lambda: panel.state.run and panel.state.run['status'] in ('succeeded', 'failed')
    seen['build'] = panel.state.run['status'], panel.state.run.get('error')
    bpy.ops.mcp.pipeline_refresh()
    yield lambda: panel.state.asset and not panel.client.busy
    seen['states'] = sorted({item['state'] for item in panel.state.asset['representations']})
    seen['run'] = panel.state.run['run']
    shown()
    wait = time.time() + 1
    yield lambda: time.time() > wait
    window = bpy.context.window_manager.windows[0]
    with bpy.context.temp_override(window=window, screen=window.screen):
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=2)
    seen['drawn'] = sorted(drawn)
    bpy.ops.mcp.pipeline_close()
    yield lambda: not panel.client.running
    bpy.ops.preferences.addon_disable(module='blender_mcp_bridge')
    seen['unregistered'] = not hasattr(bpy.types.WindowManager, 'mcp_pipeline')

steps, waiting = script(), [None]

def step():
    try:
        if time.time() - began > 80:
            raise TimeoutError(f'stuck: {panel.state.message}')
        if waiting[0] is None or waiting[0]():
            waiting[0] = next(steps)
        return 0.1
    except StopIteration:
        pass
    except BaseException:
        seen['error'] = traceback.format_exc()
    Path(out, 'seen.json').write_text(json.dumps(seen))
    bpy.ops.wm.quit_blender()

shown()
bpy.app.timers.register(step, first_interval=0.5)
"""


@pytest.mark.skipif(shutil.which("xvfb-run") is None, reason="needs xvfb-run")
def test_the_panel_creates_and_builds_an_asset_an_mcp_session_then_sees(project, tmp_path):  # noqa: F811
    async def prepare():
        async with session(project) as call:
            await _prepared(call)

    asyncio.run(prepare())
    addons = tmp_path / "scripts" / "addons"
    shutil.copytree(ROOT / "addon", addons / PACKAGE, ignore=shutil.ignore_patterns("__pycache__"))
    clicks = tmp_path / "clicks.py"
    clicks.write_text(_CLICKS)
    environment = {
        **os.environ,
        "BLENDER_USER_SCRIPTS": str(tmp_path / "scripts"),
        "BLENDER_USER_CONFIG": str(tmp_path / "config"),
        "BLENDER_USER_RESOURCES": str(tmp_path / "resources"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "BLENDER_MCP_PORT": "0",
        "BLENDER_MCP_TOKEN_FILE": str(tmp_path / "token"),
        "BLENDER_BIN": BLENDER,
    }
    command = ["xvfb-run", "-a", "-s", "-screen 0 1400x1000x24", BLENDER, "--factory-startup", "-p", "0", "0", "1400"]
    command += ["1000", "--python", str(clicks), "--", str(project), sys.executable, str(tmp_path / "policy.json")]
    done = subprocess.run([*command, str(tmp_path)], capture_output=True, text=True, timeout=110, env=environment)
    output = done.stdout + done.stderr
    assert (tmp_path / "seen.json").is_file(), output[-3000:]
    seen = json.loads((tmp_path / "seen.json").read_text())
    assert "error" not in seen, seen["error"]
    assert "Traceback" not in output, output[-3000:]  # a panel that fails to draw prints one
    sections = ["", "Assets", "Builds", "Resources", "Templates"]
    assert seen["drawn"] == [f"MCP_PT_Pipeline{name}" for name in sections]
    assert seen["assets"] == ["guard-shield", "iron-sword"]
    assert seen["parameters"] == ["glow", "kind", "length", "rarity"]
    assert "length" in seen["refused"], seen["refused"]
    assert seen["build"] == ["succeeded", None] and seen["states"] == ["available"] and seen["unregistered"]

    async def look():
        async with session(project) as call:
            made = await call("library", "get", kind="asset", id="panel-axe")
            assert made["data"]["parameters"]["kind"] == "axe"
            assert (await call("run", "status", run=seen["run"]))["status"] == "succeeded"

    asyncio.run(look())
