"""The render memory estimate against scenes whose geometry, textures and buffers can be counted by hand."""

import asyncio
import json
import time
from pathlib import Path

import pytest

from blender_mcp_server import server
from blender_mcp_server.app import get_session
from blender_mcp_server.connection import BlenderConnection
from blender_mcp_server.shared import policy, protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python
from tests.integration.test_scene_query import _SCENE, _WIPE
from tests.tool_context import tool_context

# Workbench and EEVEE need a GPU, which a background Blender on a CI runner does not have: render on the CPU.
_CPU = {"engine": "CYCLES", "samples": 1, "denoise": False, "device": "cpu"}

MB = 1024 * 1024


@pytest.fixture
def both_transports(bridge, monkeypatch):
    """Like call, but the server policy also allows a separate headless Blender."""
    monkeypatch.delenv("BLENDER_MCP_TOKEN", raising=False)
    monkeypatch.setenv("BLENDER_MCP_TOKEN_FILE", str(bridge["token_file"]))
    conn = BlenderConnection(port=bridge["port"], configured_policy=policy.Policy(transports=("bridge", "headless")))
    ctx = tool_context(conn)
    loop = asyncio.new_event_loop()

    def run(tool, **kwargs):
        result = loop.run_until_complete(getattr(server, tool)(ctx, **kwargs))
        return json.loads(result) if isinstance(result, str) else result.get("result", result)

    run.connection = conn
    run.pause = lambda seconds: loop.run_until_complete(asyncio.sleep(seconds))  # lets background jobs make progress
    yield run
    loop.run_until_complete(get_session(ctx).close())
    loop.close()


@pytest.fixture
def empty(call):
    _python(call, _WIPE)
    _python(call, "bpy.context.scene.render.resolution_percentage = 100\n__result__ = True")


def _estimate(call, **arguments):
    return call("scene_query", operation="render_memory", **arguments)


def _build(call, code):
    return _python(call, _SCENE + code + "\n__result__ = True")


def test_render_subdivision_levels_multiply_the_triangles_the_viewport_shows(call, empty):
    _build(
        call,
        """
box = cube('Box', (0, 0, 0))
mod = box.modifiers.new('Smooth', 'SUBSURF')
mod.levels = 1
mod.render_levels = 4
plain = cube('Plain', (5, 0, 0))
""",
    )
    found = _estimate(call)
    # A cube subdivided n times has 6 * 4**n quads: level 4 is 6144 quads, 12288 triangles. The viewport shows level 1.
    expected = 12 * 4**4
    assert found["largest"][0] == {"object": "Box", "triangles": expected, "render_factor": 4**3}
    assert found["triangles"] == expected + 12  # and the plain cube's 12
    assert found["largest"][1] == {"object": "Plain", "triangles": 12}  # no factor key when nothing is multiplied

    # A subdivision that is off in the viewport still counts at render level; one off in the render does not.
    _build(
        call,
        """
bpy.data.objects['Box'].modifiers['Smooth'].show_viewport = False
bpy.data.objects['Plain'].modifiers.new('Hidden', 'SUBSURF').show_render = False
bpy.data.objects['Plain'].modifiers['Hidden'].render_levels = 6
""",
    )
    again = _estimate(call)
    assert again["largest"][0] == {"object": "Box", "triangles": expected, "render_factor": 4**4}
    # Plain shows level 1 in the viewport (48 triangles) but nothing in the render, so the estimate is 48 / 4.
    assert again["largest"][1] == {"object": "Plain", "triangles": 12, "render_factor": 0.25}


def test_geometry_is_priced_by_triangle_and_instances_share_it(call, empty):
    _build(
        call,
        """
rock = cube('Rock', (0, 0, 0))
group = bpy.data.collections.new('Rocks')
group.objects.link(rock)
bpy.context.scene.collection.children.link(group)
rock.hide_render = False
for index in range(10):
    holder = bpy.data.objects.new(f'Holder{index}', None)
    holder.instance_type = 'COLLECTION'
    holder.instance_collection = group
    holder.location = (index * 3, 0, 0)
    bpy.context.scene.collection.objects.link(holder)
""",
    )
    found = _estimate(call)
    # One cube, seen once on its own and ten more times through the instances.
    assert found["triangles"] == 12 and found["instances"] == 10
    per_triangle, per_instance = (160, 2048) if found["engine"] == "CYCLES" else (100, 512)
    assert found["parts_mb"]["geometry"] == round((12 * per_triangle + 10 * per_instance) / MB)  # a few KB: 0 MB


def test_objects_hidden_from_the_render_are_not_counted(call, empty):
    _build(call, "cube('Shown', (0, 0, 0))\ncube('Hidden', (4, 0, 0)).hide_render = True\n")
    found = _estimate(call)
    assert found["triangles"] == 12 and [item["object"] for item in found["largest"]] == ["Shown"]


def test_textures_count_decoded_pixels_once_and_floats_four_times_as_much(call, empty):
    _build(
        call,
        """
box = cube('Box', (0, 0, 0))
material = bpy.data.materials.new('Painted')
material.use_nodes = True
tree = material.node_tree
for name, size, floating in (('Wall', 1024, False), ('Sky', 512, True)):
    image = bpy.data.images.new(name, size, size, float_buffer=floating)
    node = tree.nodes.new('ShaderNodeTexImage')
    node.image = image
other = tree.nodes.new('ShaderNodeTexImage')  # the same image twice is still one image in memory
other.image = bpy.data.images['Wall']
box.data.materials.append(material)
bpy.data.images.new('Unused', 4096, 4096)  # nothing uses it: it costs nothing
""",
    )
    found = _estimate(call)
    expected = (1024 * 1024 * 4 + 512 * 512 * 4 * 4) / MB
    assert found["images"] == 2 and found["parts_mb"]["textures"] == round(expected)


def test_different_material_trees_and_shared_volume_materials_are_counted(call, empty):
    _build(
        call,
        """
for index in range(2):
    material = bpy.data.materials.new(f'Fog{index}')
    material.use_nodes = True
    tree = material.node_tree
    image = tree.nodes.new('ShaderNodeTexImage')
    image.image = bpy.data.images.new(f'Mask{index}', 512, 512)
    volume = tree.nodes.new('ShaderNodeVolumePrincipled')
    tree.links.new(volume.outputs['Volume'], tree.nodes['Material Output'].inputs['Volume'])
    cube(f'Box{index}', (index * 5, 0, 0)).data.materials.append(material)
cube('Extra', (10, 0, 0)).data.materials.append(material)
""",
    )
    estimate = _estimate(call)
    assert estimate["images"] == 2
    assert estimate["volumes"] == 3


def test_volumes_are_counted_nominally_and_buffers_follow_the_resolution(call, empty):
    _build(
        call,
        """
fog = cube('Fog', (0, 0, 0))
material = bpy.data.materials.new('Mist')
material.use_nodes = True
tree = material.node_tree
volume = tree.nodes.new('ShaderNodeVolumePrincipled')
tree.links.new(volume.outputs['Volume'], tree.nodes['Material Output'].inputs['Volume'])
fog.data.materials.append(material)
cube('Solid', (5, 0, 0))
bpy.context.scene.render.engine = 'CYCLES'
bpy.context.scene.cycles.use_denoising = False
""",
    )
    small = _estimate(call, resolution=[1000, 1000])
    large = _estimate(call, resolution=[2000, 2000])
    assert small["volumes"] == 1 and small["parts_mb"]["volumes"] == 32
    assert small["parts_mb"]["buffers"] == round(1000 * 1000 * 64 / MB)  # no denoising: 64 bytes a pixel
    assert large["parts_mb"]["buffers"] == round(2000 * 2000 * 64 / MB) and large["resolution"] == [2000, 2000]
    _python(call, "bpy.context.scene.render.resolution_percentage = 50\n__result__ = True")
    assert _estimate(call, resolution=[2000, 2000])["parts_mb"]["buffers"] == round(1000 * 1000 * 64 / MB)
    _python(
        call,
        "bpy.context.scene.render.resolution_percentage = 100\nbpy.context.scene.cycles.use_denoising = True\n__result__ = True",
    )
    assert _estimate(call, resolution=[1000, 1000])["parts_mb"]["buffers"] == round(1000 * 1000 * (64 + 48) / MB)


def test_the_engine_can_be_asked_about_without_changing_the_scene(call, empty):
    _build(call, "cube('Box', (0, 0, 0))\nbpy.context.scene.render.engine = 'CYCLES'\n")
    cycles = _estimate(call, resolution=[1000, 1000])
    workbench = _estimate(call, resolution=[1000, 1000], engine="workbench")
    assert cycles["engine"] == "CYCLES" and workbench["engine"] == "WORKBENCH"
    assert workbench["parts_mb"]["buffers"] == round(1000 * 1000 * 48 / MB)
    assert _python(call, "__result__ = bpy.context.scene.render.engine") == "CYCLES"


def test_the_estimate_adds_what_the_process_already_holds_and_what_is_free(call, empty):
    _build(call, "cube('Box', (0, 0, 0))")
    found = _estimate(call)
    assert found["predicted_peak_mb"] == pytest.approx(
        found["needed_mb"] + (found["process_mb"] or 0), abs=1
    )  # each is rounded
    assert found["process_mb"] is None or found["process_mb"] > 50
    assert found["notes"] and "viewport" in found["notes"][1]


def test_a_bad_resolution_is_refused_without_touching_the_scene(call, empty):
    for resolution in ([0, 100], [100, 70000]):
        with pytest.raises(protocol.BridgeError, match="resolution"):
            _estimate(call, resolution=resolution)


_CAMERA = (
    "bpy.context.scene.camera = camera('Cam', (0, -8, 2), (80, 0, 0))\n"  # a render needs one; the wipe removes it
)

_HEAVY = """
box = cube('Box', (0, 0, 0))
mod = box.modifiers.new('Smooth', 'SUBSURF')
mod.levels = 1
mod.render_levels = 9
"""


def test_a_live_render_over_its_budget_is_refused_before_anything_changes_or_is_written(call, empty, tmp_path):
    _build(call, _HEAVY)
    target = tmp_path / "never.png"
    before = _python(
        call, "s = bpy.context.scene\n__result__ = [s.render.engine, s.render.resolution_x, s.frame_current]"
    )
    with pytest.raises(protocol.BridgeError) as error:
        call("render_still", output_path=str(target), **_CPU, memory_budget_mb=300)
    assert error.value.code == "resource_limit" and "against a limit of 300 MB" in str(error.value)
    assert "Box with 3,145,728 triangles, 65536x its viewport subdivision" in str(error.value)
    assert not target.exists() and not list(tmp_path.glob("never*"))
    assert (
        _python(call, "s = bpy.context.scene\n__result__ = [s.render.engine, s.render.resolution_x, s.frame_current]")
        == before
    )
    with pytest.raises(protocol.BridgeError, match="against a limit of 300 MB"):
        call("render_animation", output_path=str(tmp_path / "anim_"), frame_start=1, frame_end=2, memory_budget_mb=300)
    assert not list(tmp_path.glob("anim_*"))


def test_a_render_inside_its_budget_runs_and_says_what_was_estimated(call, empty, tmp_path):
    _build(call, "cube('Box', (0, 0, 0))\n" + _CAMERA)
    target = tmp_path / "small.png"
    result = call(
        "render_still",
        output_path=str(target),
        resolution_x=32,
        resolution_y=32,
        **_CPU,
        memory_budget_mb=100_000,
    )
    assert target.is_file() and result["preflight"]["checked_in"] == "bridge"
    assert result["preflight"]["limit_mb"] == 100_000 and 0 < result["preflight"]["predicted_peak_mb"] < 100_000
    assert result["output_path"].endswith("small.png")


def test_auto_renders_in_the_live_blender_when_the_free_memory_is_enough(call, empty, tmp_path):
    _build(call, "cube('Box', (0, 0, 0))\n" + _CAMERA)
    result = call(
        "render_still",
        output_path=str(tmp_path / "auto.png"),
        resolution_x=32,
        resolution_y=32,
        **_CPU,
        transport="auto",
    )
    assert (tmp_path / "auto.png").is_file() and "moved_to" not in result["preflight"]


def test_a_headless_render_is_estimated_in_its_own_process_from_the_saved_project(
    call, both_transports, empty, tmp_path
):
    _build(call, _HEAVY + _CAMERA)
    project = tmp_path / "heavy.blend"
    saved = call("python_exec", code=f"bpy.ops.wm.save_as_mainfile(filepath={str(project)!r}, copy=True)")
    assert saved["error"] is None
    with pytest.raises(protocol.BridgeError) as error:
        both_transports(
            "render_still",
            output_path=str(tmp_path / "headless.png"),
            **_CPU,
            transport="headless",
            blend_file=str(project),
            memory_budget_mb=300,
            factory_startup=True,
        )
    assert error.value.code == "resource_limit" and "already held by the headless process" in str(error.value)
    assert "Box with 3,145,728 triangles" in str(error.value) and "save the project" not in str(error.value)
    assert not (tmp_path / "headless.png").exists()


def test_auto_will_not_render_an_unsaved_project_in_a_fresh_process(call, both_transports, empty, tmp_path):
    _build(call, "cube('Box', (0, 0, 0))\n" + _CAMERA)
    assert _python(call, "__result__ = bpy.data.filepath") == ""  # nothing has been saved in this Blender yet
    with pytest.raises(protocol.BridgeError, match=r"Save the project \(it is unsaved\)") as error:
        both_transports(
            "render_still",
            output_path=str(tmp_path / "a.png"),
            resolution_x=32,
            resolution_y=32,
            **_CPU,
            transport="auto",
            memory_budget_mb=64,
        )
    assert error.value.code == "resource_limit" and not (tmp_path / "a.png").exists()


def test_auto_moves_a_saved_project_to_a_fresh_process_when_the_live_blender_is_too_full(
    call, both_transports, empty, tmp_path
):
    # This one saves the project, so it stays last: the unsaved-project test above relies on nothing having been saved.
    _build(call, "cube('Box', (0, 0, 0))\n" + _CAMERA)
    # About 700 MB of ballast makes a 900 MB budget out of reach for this process and easy for a fresh one.
    ballast = (
        "import builtins\nblock = bytearray(700 * 1024 * 1024)\nblock[::4096] = b'x' * len(block[::4096])\n"
        "builtins.mcp_test_ballast = block\n__result__ = True"
    )
    _python(call, ballast)
    project = tmp_path / "plain.blend"
    call("project_save", filepath=str(project))

    # A background Blender has no window to redraw, so it never clears its "changed" flag after a save, and the
    # project would always look edited. A desktop session reports a saved project as clean: say the same here.
    # Everything else, the estimates and the render, is real.
    real = both_transports.connection.send_command

    async def as_a_desktop_session_would(command, *args, **kwargs):
        result = await real(command, *args, **kwargs)
        return {**result, "dirty": False} if command == "project.get_info" else result

    both_transports.connection.send_command = as_a_desktop_session_would
    try:
        result = both_transports(
            "render_still",
            output_path=str(tmp_path / "b.png"),
            resolution_x=32,
            resolution_y=32,
            **_CPU,
            transport="auto",
            memory_budget_mb=900,
        )
    finally:
        both_transports.connection.send_command = real
        _python(call, "import builtins\ndel builtins.mcp_test_ballast\n__result__ = True")
    assert (tmp_path / "b.png").is_file()
    note = result["preflight"]
    assert note["moved_to"] == "headless" and note["headless_peak_mb"] < 900 < note["predicted_peak_mb"]
    assert "would reach" in note["reason"]


# --- the render-frames recipe

_SHOTS = (
    "scene = bpy.context.scene\nscene.render.engine = 'CYCLES'\nscene.cycles.samples = 1\n"
    "scene.cycles.device = 'CPU'\nscene.cycles.use_denoising = False\n"
)


def _frames_scene(call):
    _build(call, "cube('Box', (0, 0, 0))\n" + _CAMERA + _SHOTS)


def _frames(call, tmp_path, **arguments):
    return call(
        "recipe_run",
        recipe="render-frames",
        arguments={"output_dir": str(tmp_path / "shots"), "resolution": [32, 32], **arguments},
    )


def _files(tmp_path):
    return sorted(path.name for path in (tmp_path / "shots").iterdir()) if (tmp_path / "shots").is_dir() else []


def test_frames_are_rendered_whole_named_by_number_and_the_scene_is_put_back(call, empty, tmp_path):
    _frames_scene(call)
    before = _python(
        call, "s = bpy.context.scene\n__result__ = [s.render.engine, s.render.resolution_x, s.frame_current]"
    )
    result = _frames(call, tmp_path, frame_start=3, frame_end=7, frame_step=2, prefix="shot_")
    assert result["rendered"] == [3, 5, 7] and result["skipped"] == [] and result["stopped"] is None
    assert result["next_frame"] is None and result["frames"] == {"start": 3, "end": 7, "step": 2, "total": 3}
    assert _files(tmp_path) == ["shot_0003.png", "shot_0005.png", "shot_0007.png"]  # and no .part left behind
    assert all((tmp_path / "shots" / name).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" for name in _files(tmp_path))
    assert result["settings"]["resolution"] == [32, 32]
    # A 32 pixel frame can finish in under 5 ms, which two decimals report as 0.0.
    assert 0 <= result["seconds"]["min"] <= result["seconds"]["mean"] <= result["seconds"]["max"]
    assert result["memory_mb"]["peak"] >= result["memory_mb"]["end"] > 0
    assert result["estimate"]["triangles"] == 12
    after = _python(
        call, "s = bpy.context.scene\n__result__ = [s.render.engine, s.render.resolution_x, s.frame_current]"
    )
    assert after == before


def test_running_it_again_skips_what_exists_and_renders_only_what_is_missing(call, empty, tmp_path):
    _frames_scene(call)
    _frames(call, tmp_path, frame_start=1, frame_end=5)
    (tmp_path / "shots" / "frame_0003.png").unlink()
    (tmp_path / "shots" / "frame_0005.png").write_bytes(b"")  # an empty file is not a frame
    (tmp_path / "shots" / "frame_0002.png.part").write_bytes(b"half")  # what a killed run leaves behind
    again = _frames(call, tmp_path, frame_start=1, frame_end=5)
    assert again["skipped"] == [1, 2, 4] and again["rendered"] == [3, 5]
    assert _files(tmp_path) == [f"frame_000{n}.png" for n in range(1, 6)]
    third = _frames(call, tmp_path, frame_start=1, frame_end=5)
    assert third["rendered"] == [] and third["skipped"] == [1, 2, 3, 4, 5] and third["seconds"]["mean"] is None
    forced = _frames(call, tmp_path, frame_start=1, frame_end=2, skip_existing=False)
    assert forced["rendered"] == [1, 2]


def test_resuming_leaves_unrelated_partial_files_alone(call, empty, tmp_path):
    _frames_scene(call)
    folder = tmp_path / "shots"
    folder.mkdir()
    keep = ["frame_notes.part", "frame_0002.png.part", "frame_0001.jpg.part"]
    for name in keep:
        (folder / name).write_bytes(b"keep")
    _frames(call, tmp_path, frame_start=1, frame_end=1)
    assert all((folder / name).read_bytes() == b"keep" for name in keep)


def test_frame_estimate_applies_render_percentage_once_and_restores_image_settings(call, empty, tmp_path):
    _frames_scene(call)
    _python(
        call,
        """
s = bpy.context.scene
s.frame_set(2, subframe=0.25)
r = s.render
r.resolution_x = r.resolution_y = 2000
r.resolution_percentage = 50
r.image_settings.file_format = 'PNG'
r.image_settings.color_mode = 'RGBA'
r.image_settings.color_depth = '16'
""",
    )
    expected = _estimate(call, resolution=[2000, 2000])["needed_mb"]
    # The frames are already present, so the estimate can be checked without rendering a large image.
    folder = tmp_path / "shots"
    folder.mkdir()
    (folder / "frame_0001.jpg").write_bytes(b"existing")
    for override in ({}, {"resolution": [1000, 1000]}):
        result = call(
            "recipe_run",
            recipe="render-frames",
            arguments={"output_dir": str(folder), "frame_start": 1, "frame_end": 1, "file_format": "JPEG", **override},
        )
        assert result["estimate"]["needed_mb"] == expected
        assert _python(
            call,
            """
s = bpy.context.scene
i = s.render.image_settings
__result__ = [s.frame_current, s.frame_subframe, i.file_format, i.color_mode, i.color_depth, s.render.resolution_percentage]
""",
        ) == [2, 0.25, "PNG", "RGBA", "16", 50]


def test_frame_recipe_honors_a_managed_output_folder_and_render_limits(tmp_path):
    root = tmp_path / "allowed"
    ctx = tool_context(
        BlenderConnection(
            configured_policy=policy.Policy(
                transports=("headless",), output_roots=(str(root),), max_render_pixels=1024, max_render_frames=2
            )
        )
    )
    base = {"output_dir": str(root), "frame_end": 1, "resolution": [16, 16], "engine": "CYCLES", "samples": 1}
    for change, message in (
        ({"output_dir": str(tmp_path / "other")}, "output roots"),
        ({"resolution": [32, 33]}, "pixel limit"),
        ({"frame_end": 3}, "frame limit"),
    ):
        with pytest.raises(protocol.BridgeError, match=message):
            asyncio.run(server.recipe_run(ctx, "render-frames", {**base, **change}, transport="headless"))
        assert not root.exists() and not (tmp_path / "other").exists()


def test_it_stops_cleanly_when_memory_is_over_the_limit_and_says_where_to_carry_on(call, empty, tmp_path):
    _frames_scene(call)
    result = _frames(call, tmp_path, frame_start=1, frame_end=6, stop_above_mb=64)  # any Blender holds more than 64 MB
    assert result["stopped"] == "memory" and result["rendered"] == [1] and result["next_frame"] == 2
    assert _files(tmp_path) == ["frame_0001.png"]


def test_a_render_over_its_budget_is_refused_before_a_file_or_folder_is_made(call, empty, tmp_path):
    _build(call, _HEAVY + _CAMERA + _SHOTS)
    with pytest.raises(protocol.BridgeError) as error:
        _frames(call, tmp_path, memory_budget_mb=300)
    assert error.value.code == "resource_limit" and "against a limit of 300 MB" in str(error.value)
    assert error.value.details["estimate"]["triangles"] > 3_000_000
    assert not (tmp_path / "shots").exists()
    assert (
        _frames(call, tmp_path, memory_budget_mb=100_000, frame_start=1, frame_end=1, resolution=[16, 16]) is not None
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"frame_end": 5, "frame_start": 9}, "must not be before"),
        ({"frame_end": 100_000}, "over the limit"),
        ({"file_format": "BMP"}, "file_format"),
        ({"prefix": "a/b"}, "prefix"),
        ({"engine": "LUXCORE"}, "engine"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_bad_input_renders_nothing_and_says_what_is_wrong(call, empty, tmp_path, arguments, message):
    _frames_scene(call)
    with pytest.raises(protocol.BridgeError, match=message):
        _frames(call, tmp_path, **arguments)
    assert not (tmp_path / "shots").exists()


_LONG_RUN = {"frame_start": 1, "frame_end": 1000, "engine": "CYCLES", "samples": 16, "resolution": [128, 128]}


def _saved_scene(call, tmp_path):
    _frames_scene(call)
    project = tmp_path / "shots.blend"
    assert (
        call("python_exec", code=f"bpy.ops.wm.save_as_mainfile(filepath={str(project)!r}, copy=True)")["error"] is None
    )
    return str(project)


def _start_in_background(both_transports, project, tmp_path):
    started = both_transports(
        "recipe_run",
        recipe="render-frames",
        arguments={"output_dir": str(tmp_path / "shots"), **_LONG_RUN},
        transport="headless",
        blend_file=project,
        factory_startup=True,
        background=True,
    )
    return started["job_id"]


def _wait_for_frames(both_transports, job_id, count, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        status = both_transports("job_status", job_id=job_id)
        if status["status"] not in {"queued", "running"} or status["progress"]["count"] >= count:
            return status
        both_transports.pause(0.2)
    raise AssertionError(f"job did not reach {count} frames: {status}")


def test_a_background_job_reports_seconds_and_memory_for_every_frame_it_finishes(
    call, both_transports, empty, tmp_path
):
    project = _saved_scene(call, tmp_path)
    job_id = _start_in_background(both_transports, project, tmp_path)
    status = _wait_for_frames(both_transports, job_id, 4)
    assert status["status"] == "running"
    records = status["progress"]["recent"]
    assert [record["frame"] for record in records[:3]] == [1, 2, 3]
    assert all(
        record["seconds"] > 0 and record["rss_mb"] > 50 and record["peak_mb"] >= record["rss_mb"] for record in records
    )
    both_transports("job_cancel", job_id=job_id)


def test_cancelling_a_background_render_stops_between_frames_and_a_rerun_carries_on(
    call, both_transports, empty, tmp_path
):
    project = _saved_scene(call, tmp_path)
    job_id = _start_in_background(both_transports, project, tmp_path)
    _wait_for_frames(both_transports, job_id, 3)
    cancelled = both_transports("job_cancel", job_id=job_id)
    assert cancelled["status"] == "cancelled"
    status = both_transports("job_status", job_id=job_id)
    done = status["result"]["rendered"]
    assert status["status"] == "cancelled" and status["result"]["stopped"] == "cancelled"
    assert done == list(range(1, len(done) + 1)) and len(done) >= 3
    assert _files(tmp_path) == [f"frame_{n:04d}.png" for n in done]  # every file is a whole frame, none half-written

    resumed = both_transports(
        "recipe_run",
        recipe="render-frames",
        arguments={"output_dir": str(tmp_path / "shots"), **_LONG_RUN, "frame_end": len(done) + 3},
        transport="headless",
        blend_file=project,
        factory_startup=True,
    )
    assert resumed["skipped"] == done and resumed["rendered"] == [len(done) + 1, len(done) + 2, len(done) + 3]
    assert resumed["next_frame"] is None


def test_a_render_killed_mid_frame_resumes_at_the_first_frame_that_is_not_whole(
    call, both_transports, empty, tmp_path, monkeypatch
):
    monkeypatch.setattr("blender_mcp_server.headless.CANCEL_GRACE_SECONDS", 0)  # no polite stop: kill it
    project = _saved_scene(call, tmp_path)
    job_id = _start_in_background(both_transports, project, tmp_path)
    _wait_for_frames(both_transports, job_id, 3)
    both_transports("job_cancel", job_id=job_id)
    status = both_transports("job_status", job_id=job_id)
    assert status["status"] == "cancelled" and status["result"] is None  # it never got to say what it had done
    survivors = [name for name in _files(tmp_path) if name.endswith(".png")]
    assert len(survivors) >= 3 and survivors == [f"frame_{n:04d}.png" for n in range(1, len(survivors) + 1)]
    assert all((tmp_path / "shots" / name).stat().st_size > 0 for name in survivors)  # a final name means a whole frame

    last = len(survivors) + 2
    resumed = both_transports(
        "recipe_run",
        recipe="render-frames",
        arguments={"output_dir": str(tmp_path / "shots"), **_LONG_RUN, "frame_end": last},
        transport="headless",
        blend_file=project,
        factory_startup=True,
    )
    assert resumed["skipped"] == list(range(1, len(survivors) + 1)) and resumed["rendered"] == [last - 1, last]
    assert _files(tmp_path) == [f"frame_{n:04d}.png" for n in range(1, last + 1)]  # the half-written .part is gone


def test_managed_run_rejects_external_sprite_and_sky_outputs_before_rendering(tmp_path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    ctx = tool_context(
        BlenderConnection(configured_policy=policy.Policy(transports=("headless",), output_roots=(str(allowed),)))
    )
    for recipe, args in [
        ("sprite-render", {"subject": "Cube", "output_dir": str(allowed), "preview": {"path": str(outside / "a.png")}}),
        ("sky-bake", {"path": str(outside / "sky.exr"), "resolution": 256, "samples": 1}),
        ("animation-clips", {"operation": "import", "path": str(outside / "walk.json"), "armature": "Rig"}),
    ]:
        with pytest.raises(protocol.BridgeError, match="output roots"):
            asyncio.run(server.recipe_run(ctx, recipe, args, transport="headless"))
        assert not allowed.exists() and not outside.exists()


def test_custom_headless_job_progress_survives_temporary_file_cleanup(headless_policy):
    ctx = tool_context(BlenderConnection(configured_policy=headless_policy))
    code = """
import json
with open(args["_progress_file"], "a") as out:
    for stage in ("built", "done"):
        print(json.dumps({"stage": stage}), file=out)
__result__ = {"progress_path": args["_progress_file"], "input": args["value"]}
"""

    async def run():
        session = get_session(ctx)
        try:
            text = await server.python_exec_async(
                ctx, code=code, args={"value": 7}, transport="headless", progress=True
            )
            job_id = json.loads(text)["job_id"]
            await session.headless_jobs.wait(job_id)
            return json.loads(await server.job_status(ctx, job_id))
        finally:
            await session.close()

    status = asyncio.run(run())
    assert status["status"] == "succeeded", status
    assert status["progress"] == {"count": 2, "recent": [{"stage": "built"}, {"stage": "done"}]}
    assert status["result"]["input"] == 7
    assert not Path(status["result"]["progress_path"]).parent.exists()
