"""Every example that capability discovery hands out must work against a real Blender.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import asyncio
import contextlib
import json

from mcp.shared.memory import create_connected_server_and_client_session

from blender_mcp_server.app import mcp
from blender_mcp_server.capabilities import TOOL_GROUPS, Exposure, action_examples
from tests.integration.test_blender_bridge import _tiny_png, bridge, call, pytestmark  # noqa: F401 - fixtures

# The state an example needs that no earlier example creates.
_SCENE = """
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj)
for material in list(bpy.data.materials):
    bpy.data.materials.remove(material)
import bmesh
mesh = bpy.data.meshes.new('Cube')
bm = bmesh.new()
bm.loops.layers.uv.new('UVMap')
bmesh.ops.create_cube(bm, size=2.0, calc_uvs=True)
bm.to_mesh(mesh)
bm.free()
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Cube', mesh))
bpy.context.scene.render.engine = 'CYCLES'
bpy.context.scene.cycles.samples = 1
bpy.ops.ed.undo_push(message='examples')
"""

# Run order: each example may use what earlier ones made.
_ORDER = """
status scene_get_info object_create object_delete scene_list_objects object_get_transform object_translate
object_rotate object_scale history_undo history_redo object_get_hierarchy object_duplicate object_rename
object_parent object_unparent collection_create collection_list collection_add_object collection_remove_object
collection_rename scene_execute_batch mesh_inspect object_add_modifier object_list_modifiers object_update_modifier
object_remove_modifier material_create material_list material_assign material_set_color material_set_texture
material_diagnose material_preview material_set_texture_set shader_graph_inspect shader_graph_edit material_slots
material_slot_append material_assign_faces material_slot_replace material_slot_remove light_create light_update
lighting_rig_apply lighting_rig_remove world_get world_set lighting_inspect color_management_set camera_create
camera_update camera_frame view_capture timeline_get timeline_set keyframe_add keyframe_list keyframe_remove
render_still render_animation export_gltf import_file export_obj export_fbx workflow guide_search guide_get recipe_search
recipe_get recipe_run python_exec python_exec_async job_status job_cancel job_list project_save project_get_info
project_open project_revert pipeline_project pipeline_library pipeline_run
""".split()  # noqa: SIM905 - a list literal would be one name per line


def _failed(name, is_error, reply):
    """Scripts and batches report failures inside a successful reply."""
    if is_error:
        return True
    if name == "scene_execute_batch":
        return {step["status"] for step in json.loads(reply)["result"]["steps"]} != {"succeeded"}
    if name in ("python_exec", "recipe_run"):
        return json.loads(reply).get("error") is not None
    return False


def test_the_run_order_covers_every_action():
    assert sorted(f"blender_{name}" for name in _ORDER) == sorted(TOOL_GROUPS) == sorted(action_examples())


def test_every_action_example_runs(call, bridge, monkeypatch):
    tmp = bridge["tmp"]
    for name in ("steel_color", "skin_color", "skin_roughness"):
        _tiny_png(tmp / f"{name}.png")
    monkeypatch.setenv("BLENDER_MCP_PORT", str(bridge["port"]))
    setup = call("python_exec", code=_SCENE)
    assert setup["error"] is None, setup

    async def replay():
        failures, job = [], None
        async with create_connected_server_and_client_session(mcp) as client:
            for name in _ORDER:
                action = f"blender_{name}"
                text = json.dumps(action_examples()[action]).replace("/path/to/", f"{tmp}/")
                arguments = json.loads(text)
                if name in ("job_status", "job_cancel"):
                    arguments["job_id"] = job
                if name == "material_create":
                    # Two examples use a second material.
                    await client.call_tool(action, {"name": "Skin"})
                result = await client.call_tool(action, arguments)
                reply = "\n".join(block.text for block in result.content if block.type == "text")
                if _failed(name, result.isError, reply):
                    failures.append(f"{name}: {reply[:300]}")
                elif name == "python_exec_async":
                    job = json.loads(reply)["job_id"]
        return failures

    previous = mcp.exposure
    mcp.exposure = Exposure.create("full")
    try:
        with contextlib.closing(asyncio.new_event_loop()) as loop:
            failures = loop.run_until_complete(replay())
    finally:
        mcp.exposure = previous
    assert not failures, "\n".join(failures)
