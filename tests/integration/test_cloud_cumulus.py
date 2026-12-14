"""cloud-layer's cumulus style and its camera check, against a real Blender with small transparent Cycles renders.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run
from tests.integration.test_sky_recipes import _refused, empty  # noqa: F401 - the stage fixture

_LAYER = {
    "name": "Cu",
    "location": [0, 9000, 900],
    "size": [20000, 7000],
    "thickness": 500,
    "feature_size": 900,
    "coverage": 0.5,
    "density": 0.04,
    "seed": 3,
}

_CAMERA = """
import math
data = bpy.data.cameras.new({name!r})
data.lens = 28
data.clip_end = {clip}
camera = bpy.data.objects.new({name!r}, data)
camera.location = {location!r}
camera.rotation_euler = tuple(math.radians(v) for v in {rotation!r})
bpy.context.scene.collection.objects.link(camera)
bpy.context.scene.camera = camera
bpy.context.scene.render.resolution_x, bpy.context.scene.render.resolution_y = 1600, 900
__result__ = True
"""


def camera(call, name="Sea", location=(0, -260, 9), rotation=(86, 0, 0), clip=100000):
    """A camera at sea level looking four degrees above the horizon, unless told otherwise."""
    _python(call, _CAMERA.format(name=name, location=tuple(location), rotation=tuple(rotation), clip=clip))


def check(call, **arguments):
    result = _run(call, "cloud-layer", camera="Sea", **{**_LAYER, **arguments})
    return result["camera_check"]


def test_cumulus_from_sea_level_reads_as_heaps_and_the_plain_layer_as_a_flat_block(call, empty):
    camera(call)
    heaps = check(call, style="cumulus")
    slab = check(call, style="layer", on_exists="replace")
    assert heaps["reads_as"] == "heaps" and heaps["warnings"] == [], heaps
    assert slab["reads_as"] == "flat block" and "style cumulus" in slab["warnings"][0], slab
    # The top edge is what tells them apart, and it must be clearly on each side of the threshold.
    assert heaps["skyline_roughness"] > 0.055 and slab["skyline_roughness"] < 0.04
    assert heaps["rectangularity"] < slab["rectangularity"]
    for report in (heaps, slab):
        assert report["camera"] == "Sea" and report["resolution"] == [160, 90]
        assert 0.05 < report["coverage"] < 0.6 and report["seconds"] < 30


def test_from_above_cumulus_is_separate_heaps_with_sky_between_and_a_layer_is_a_sheet(call, empty):
    camera(call, location=(0, 9000, 4000), rotation=(0, 0, 0))
    heaps = check(call, style="cumulus", size=[6000, 6000], location=[0, 9000, 900])
    sheet = check(call, style="layer", size=[6000, 6000], location=[0, 9000, 900], on_exists="replace")
    assert heaps["clouds"] >= 3 and 0.15 < heaps["coverage"] < 0.85, heaps
    assert heaps["reads_as"] in ("heaps", "one cloud")
    assert sheet["coverage"] > heaps["coverage"] and sheet["mean_opacity"] > heaps["mean_opacity"], (heaps, sheet)


def test_more_coverage_means_more_cloud_when_seen_from_above(call, empty):
    camera(call, location=(0, 9000, 4000), rotation=(0, 0, 0))
    area = {"size": [6000, 6000], "location": [0, 9000, 900]}
    sparse = check(call, style="cumulus", coverage=0.25, **area)
    dense = check(call, style="cumulus", coverage=0.8, on_exists="replace", **area)
    assert dense["coverage"] > sparse["coverage"] * 1.5 and dense["mean_opacity"] > sparse["mean_opacity"] * 1.5
    assert sparse["coverage"] < 0.4, sparse


def test_at_a_low_angle_heaps_in_front_hide_those_behind_so_coverage_changes_the_picture_far_less_than_in_proportion(
    call, empty
):
    # Documented in landscapes.md: the line of sight crosses many rows of heaps, so a deep layer fills its band whatever
    # the coverage. Coverage rises 3.2 times here; the picture rose 1.1 times on Blender 5.x and 1.9 times on 3.6 and 4.5.
    camera(call)
    sparse = check(call, style="cumulus", coverage=0.25)
    dense = check(call, style="cumulus", coverage=0.8, on_exists="replace")
    assert dense["mean_opacity"] < sparse["mean_opacity"] * 2.5, (sparse, dense)


def test_a_camera_that_sees_no_cloud_says_so(call, empty):
    camera(call, rotation=(86, 0, 180))  # looking away
    report = check(call, style="cumulus")
    assert report["reads_as"] == "none" and report["coverage"] == 0.0 and report["bounds_in_frame"] is None
    assert any("No cloud shows" in text for text in report["warnings"])


def test_a_clip_end_short_of_the_clouds_is_the_first_warning(call, empty):
    camera(call, clip=100)
    report = check(call, style="cumulus")
    assert "clip end (100 m)" in report["warnings"][0] and report["reads_as"] == "none", report
    assert any("No cloud shows" in text for text in report["warnings"])


def test_clouds_cut_by_the_top_of_the_frame_are_not_called_a_slab(call, empty):
    camera(call, rotation=(100, 0, 0))  # tilted up so the layer runs off the top
    report = check(call, style="layer", location=[0, 3000, 900])
    assert report["reads_as"] != "flat block", report
    if report["reads_as"] == "cut off at the top":
        assert "tilt the camera up" in " ".join(report["warnings"])


_INVENTORY = """
scene = bpy.context.scene
__result__ = {
    'objects': sorted(o.name for o in bpy.data.objects),
    'meshes': sorted(m.name for m in bpy.data.meshes),
    'materials': sorted(m.name for m in bpy.data.materials),
    'cameras': sorted(c.name for c in bpy.data.cameras),
    'images': sorted(i.name for i in bpy.data.images if i.name != 'Render Result'),  # Blender's own, made by any render
    'worlds': sorted(w.name for w in bpy.data.worlds),
    'scenes': sorted(s.name for s in bpy.data.scenes),
    'camera': scene.camera.name,
    'engine': scene.render.engine,
    'samples': scene.cycles.samples,
    'size': [scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage],
    'transparent': scene.render.film_transparent,
    'filepath': scene.render.filepath,
    'format': scene.render.image_settings.file_format,
    'frame': scene.frame_current,
    'bounces': scene.cycles.volume_bounces,
    'cloud_scenes': [s.name for s in bpy.data.objects['Cu'].users_scene],
    'world_name': scene.world.name if scene.world else None,
}
"""


def test_the_check_leaves_the_project_exactly_as_the_recipe_without_it_would(call, empty):
    camera(call)
    _python(call, "bpy.context.scene.frame_set(7); __result__ = True")
    _run(call, "cloud-layer", **_LAYER, style="cumulus")
    without = _python(call, _INVENTORY)
    checked = _run(call, "cloud-layer", camera="Sea", **_LAYER, style="cumulus", on_exists="replace")
    assert "camera_check" in checked
    assert _python(call, _INVENTORY) == without
    assert without["cloud_scenes"] == [without["scenes"][0]] and len(without["scenes"]) == 1


def test_the_check_is_off_unless_a_camera_is_named(call, empty):
    camera(call)
    plain = _run(call, "cloud-layer", **_LAYER, style="cumulus")
    assert "camera_check" not in plain and plain["style"] == "cumulus"


def test_the_check_is_repeatable(call, empty):
    camera(call)
    first = check(call, style="cumulus")
    second = check(call, style="cumulus", on_exists="replace")
    for key in ("coverage", "mean_opacity", "skyline_roughness"):
        assert first[key] == pytest.approx(second[key], abs=0.02), key
    assert first["reads_as"] == second["reads_as"]


def test_a_missing_camera_or_an_object_that_is_not_one_is_refused_before_anything_is_made(call, empty):
    camera(call)
    _python(call, "bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = 'Box'; __result__ = True")
    _refused(call, "cloud-layer", "No camera named 'Nope'", **{**_LAYER, "camera": "Nope"})
    _refused(call, "cloud-layer", "No camera named 'Box'", **{**_LAYER, "camera": "Box"})
    _refused(call, "cloud-layer", "camera|minLength|short", **{**_LAYER, "camera": ""})


def test_cumulus_style_needs_a_volume_and_bad_styles_and_tints_are_refused(call, empty):
    for arguments, message in (
        ({"style": "cumulus", "mode": "sheet"}, "style cumulus needs mode volume"),
        ({"style": "stratus"}, "style|enum|one of"),
        ({"base_tint": [0.5, 0.5]}, "base_tint|short|minItems"),
        ({"base_tint": [0.5, 0.5, 0.5, 0.5]}, "base_tint|long|maxItems"),
        ({"base_tint": [2, 0.5, 0.5]}, "base_tint|maximum"),
    ):
        _refused(call, "cloud-layer", message, **{**_LAYER, "name": "Other", **arguments})


def test_a_layer_is_replaced_by_cumulus_and_the_style_is_recorded(call, empty):
    layer = _run(call, "cloud-layer", **_LAYER)
    assert layer["style"] == "layer"
    cumulus = _run(call, "cloud-layer", **_LAYER, style="cumulus", on_exists="replace")
    assert cumulus["style"] == "cumulus" and cumulus["replaced"]["removed"] == ["object 'Cu'", "material 'Cu'"]
    props = _python(call, "__result__ = dict(bpy.data.objects['Cu']['mcp_clouds'])")
    assert props["style"] == "cumulus" and props["mode"] == "volume"
    assert cumulus["bounds"] == layer["bounds"]  # same box, different clouds inside it


def test_cumulus_stays_inside_its_box_and_its_material_has_a_volume_output_only(call, empty):
    camera(call, location=(0, 9000, 4000), rotation=(0, 0, 0))
    # The box covers the middle of a wider view; the check sees clouds only where the box is.
    report = check(call, style="cumulus", size=[2000, 2000], location=[0, 9000, 900], thickness=400, feature_size=300)
    left, top, right, bottom = report["bounds_in_frame"]
    assert right - left < 0.8 and bottom - top < 0.9, report
    outputs = _python(
        call,
        "m = bpy.data.objects['Cu'].active_material\n"
        "__result__ = sorted(l.to_socket.name for l in m.node_tree.links if l.to_node.type == 'OUTPUT_MATERIAL')",
    )
    assert outputs == ["Volume"]
