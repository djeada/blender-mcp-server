"""A baked sky backdrop against a live Blender: the picture's size, that camera rays see it and nothing else does."""

import math

import numpy as np
import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python
from tests.integration.test_reference import write_png
from tests.integration.test_scene_query import _SCENE, _WIPE


@pytest.fixture
def sky(call):
    """A camera at eye height under a physical sky with the sun low in the north-east, rendered with fast Cycles."""
    _python(call, _WIPE)
    _python(
        call,
        _SCENE
        + """
for world in list(bpy.data.worlds):
    bpy.data.worlds.remove(world)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.samples = 8
scene.cycles.use_denoising = False
scene.cycles.device = 'CPU'
scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = 64, 36, 100
scene.view_settings.view_transform = 'Standard'
scene.render.image_settings.file_format = 'PNG'
scene.render.image_settings.color_mode = 'RGB'
scene.render.film_transparent = False
scene.camera = camera('Cam', (0, 0, 1.5), (80, 0, 0), lens=20)
__result__ = True
""",
    )
    call("world_set", mode="sky", sun_elevation=25, sun_rotation=40, on_conflict="replace")


_SHOOT = """
import numpy as np
scene = bpy.context.scene
camera = bpy.data.objects[{camera!r}]
out = []
for yaw in {yaws!r}:
    camera.rotation_euler[2] = math.radians(yaw)
    scene.render.filepath = {folder!r} + '/shot.png'
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load({folder!r} + '/shot.png')
    pixels = np.array(image.pixels[:], dtype=float).reshape(image.size[1], image.size[0], 4)[..., :3]
    bpy.data.images.remove(image)
    out.append(pixels.ravel().tolist())
__result__ = out
"""


def shoot(call, folder, yaws=(0, 90, 180, 270), camera="Cam"):
    """One small render per yaw, as flat lists of values."""
    code = "import math\n" + _SHOOT.format(camera=camera, yaws=list(yaws), folder=str(folder))
    return [np.array(values) for values in _python(call, code)]


def bake(call, path, **arguments):
    result = call("recipe_run", recipe="sky-bake", arguments={"path": str(path), **arguments})
    assert "recipe_error" not in result, result
    return result


def refused(call, **arguments):
    """The message of a refused bake. The scene must be untouched whenever this is used."""
    with pytest.raises(protocol.BridgeError) as error:
        call("recipe_run", recipe="sky-bake", arguments=arguments)
    return str(error.value)


def mix_nodes(call):
    return _python(
        call,
        """
tree = bpy.context.scene.world.node_tree
__result__ = {
    'light_paths': sum(1 for n in tree.nodes if n.type == 'LIGHT_PATH'),
    'mixes': sum(1 for n in tree.nodes if n.type == 'MIX_SHADER'),
    'environments': sum(1 for n in tree.nodes if n.type == 'TEX_ENVIRONMENT'),
    'skies': sum(1 for n in tree.nodes if n.type == 'TEX_SKY'),
    'roles': sorted(n.get('mcp_world_role') for n in tree.nodes if n.get('mcp_world_role')),
}
""",
    )


def leftovers(call):
    return _python(
        call,
        """
__result__ = {
    'scenes': len(bpy.data.scenes),
    'worlds': sorted(w.name for w in bpy.data.worlds),
    'cameras': sorted(c.name for c in bpy.data.cameras),
    'objects': sorted(o.name for o in bpy.data.objects),
}
""",
    )


# --- the world's camera background as a picture


def test_the_camera_can_be_shown_a_picture_while_the_sky_still_lights_the_scene(call, sky, tmp_path):
    picture = write_png(tmp_path / "magenta.png", np.full((32, 64, 3), (0.9, 0.1, 0.8)))
    result = call("world_set", camera_background_image=picture, camera_background_rotation=30)
    settings = result["settings"]
    assert settings["camera_background_image"]["size"] == [64, 32] and settings["camera_background_rotation"] == 30
    assert settings["mode"] == "sky" and "camera_background" not in settings
    assert mix_nodes(call)["environments"] == 1 and mix_nodes(call)["light_paths"] == 1
    seen = shoot(call, tmp_path, yaws=(0,))[0].reshape(-1, 3).mean(axis=0)
    assert seen[0] > 0.6 and seen[1] < 0.3 and seen[2] > 0.5  # the camera sees the magenta, not the blue sky


def test_a_plain_color_and_a_picture_replace_each_other_and_clear_removes_both(call, sky, tmp_path):
    picture = write_png(tmp_path / "grey.png", np.full((8, 16, 3), 0.5))
    call("world_set", camera_background=[0.2, 0.3, 0.4])
    assert call("world_get")["settings"]["camera_background"] == [0.2, 0.3, 0.4]
    result = call("world_set", camera_background_image=picture)["settings"]
    assert "camera_background" not in result and result["camera_background_image"]["name"] == "grey.png"
    assert call("world_set", camera_background=[0.7, 0.7, 0.1])["settings"]["camera_background"] == [0.7, 0.7, 0.1]
    assert "camera_background_image" not in call("world_get")["settings"]
    call("world_set", camera_background_image=picture, camera_background_rotation=45)
    cleared = call("world_set", clear_camera_background=True)["settings"]
    assert (
        "camera_background" not in cleared
        and "camera_background_image" not in cleared
        and "camera_background_rotation" not in cleared
    )
    nodes = mix_nodes(call)
    assert (nodes["light_paths"], nodes["mixes"], nodes["environments"]) == (0, 0, 0) and nodes["skies"] == 1


def test_other_world_changes_keep_the_picture_and_its_rotation(call, sky, tmp_path):
    picture = write_png(tmp_path / "grey.png", np.full((8, 16, 3), 0.5))
    call("world_set", camera_background_image=picture, camera_background_rotation=75)
    changed = call("world_set", strength=2.0, sun_elevation=40)["settings"]
    assert changed["strength"] == 2.0 and changed["sun_elevation"] == 40
    assert changed["camera_background_image"]["name"] == "grey.png" and changed["camera_background_rotation"] == 75
    turned = call("world_set", camera_background_rotation=-20)["settings"]
    assert turned["camera_background_rotation"] == -20 and turned["strength"] == 2.0
    nodes = mix_nodes(call)
    assert (nodes["light_paths"], nodes["mixes"], nodes["environments"]) == (1, 1, 1)


def test_changing_the_kind_of_light_keeps_the_picture_the_camera_sees(call, sky, tmp_path):
    picture = write_png(tmp_path / "grey.png", np.full((8, 16, 3), 0.5))
    call("world_set", camera_background_image=picture, camera_background_rotation=120)
    flat = call("world_set", mode="color", color=[0.4, 0.4, 0.4])["settings"]
    assert flat["mode"] == "color" and flat["camera_background_image"]["name"] == "grey.png"
    assert flat["camera_background_rotation"] == 120
    back = call("world_set", mode="sky", sun_elevation=50)["settings"]
    assert back["mode"] == "sky" and back["camera_background_image"]["name"] == "grey.png"
    nodes = mix_nodes(call)
    assert (nodes["light_paths"], nodes["mixes"], nodes["environments"], nodes["skies"]) == (1, 1, 1, 1)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"camera_background_image": "nowhere.png"}, "not found"),
        ({"camera_background_image": "{png}", "camera_background": [1, 1, 1]}, "only one of"),
        ({"camera_background_image": "{png}", "clear_camera_background": True}, "only one of"),
        ({"camera_background_rotation": 30}, "needs 'camera_background_image'"),
        ({"camera_background_image": "{txt}"}, "Unsupported"),
    ],
)
def test_bad_picture_requests_change_nothing(call, sky, tmp_path, arguments, message):
    (tmp_path / "notes.txt").write_text("no")
    png = write_png(tmp_path / "ok.png", np.full((8, 16, 3), 0.5))
    arguments = {
        k: v.format(png=png, txt=tmp_path / "notes.txt") if isinstance(v, str) else v for k, v in arguments.items()
    }
    before = call("world_get")["settings"]
    with pytest.raises(protocol.BridgeError, match=message):
        call("world_set", **arguments)
    assert call("world_get")["settings"] == before and mix_nodes(call)["environments"] == 0


# --- baking the sky


def test_the_bake_has_the_size_asked_for_and_reports_time_and_file_size(call, sky, tmp_path):
    target = tmp_path / "bakes" / "sky.exr"
    result = bake(call, target, resolution=512, samples=4, denoise=False)
    assert result["resolution"] == [512, 256] and result["samples"] == 4 and result["objects"] == []
    assert result["seconds"] > 0 and result["bytes"] == target.stat().st_size > 1000
    assert result["estimate_mb"] == pytest.approx(512 * 256 * 64 / 1024 / 1024, abs=0.1)
    size = _python(
        call, f"image = bpy.data.images.load({str(target)!r})\n__result__ = list(image.size) + [image.is_float]"
    )
    assert size == [512, 256, True]
    assert result["position"] == [0.0, 0.0, 1.5]  # where the scene camera is
    applied = result["applied"]
    assert applied["world"] == "MCP World" or applied["world"] and applied["replaced"] is False
    shown = call("world_get")["settings"]
    assert shown["camera_background_image"]["size"] == [512, 256] and shown["camera_background_rotation"] == 0
    assert shown["mode"] == "sky" and any("Reflections" in note for note in result["notes"])


@pytest.mark.parametrize("resolution", [256, 1000, 2048])
def test_the_height_is_half_the_width(call, sky, tmp_path, resolution):
    result = bake(call, tmp_path / "sky.exr", resolution=resolution, samples=1, denoise=False, apply=False)
    assert result["resolution"] == [resolution, resolution // 2] and result["applied"] is None
    assert mix_nodes(call)["environments"] == 0


def test_the_backdrop_matches_a_direct_render_of_the_sky_at_the_camera(call, sky, tmp_path):
    direct = shoot(call, tmp_path)
    bake(call, tmp_path / "sky.exr", resolution=1024, samples=24)
    backdrop = shoot(call, tmp_path)
    for yaw, (a, b) in zip((0, 90, 180, 270), zip(direct, backdrop, strict=True), strict=True):
        assert np.abs(a - b).mean() < 0.012, f"yaw {yaw}"
    assert np.abs(direct[0] - direct[2]).mean() > 0.01  # opposite views are not alike, so a match means something


def test_a_wrong_turn_of_the_picture_would_not_match(call, sky, tmp_path):
    direct = shoot(call, tmp_path)
    bake(call, tmp_path / "sky.exr", resolution=1024, samples=24, rotation=90)
    turned = shoot(call, tmp_path)
    assert max(np.abs(a - b).mean() for a, b in zip(direct, turned, strict=True)) > 0.04
    assert call("world_get")["settings"]["camera_background_rotation"] == 90


_DIFFUSE = """
floor = make('Floor', [(-30, -30, 0), (30, -30, 0), (30, 30, 0), (-30, 30, 0)], [(0, 1, 2, 3)])
material = bpy.data.materials.new('Grey'); material.use_nodes = True
material.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value = (0.5, 0.5, 0.5, 1)
material.node_tree.nodes['Principled BSDF'].inputs['Roughness'].default_value = 1.0
floor.data.materials.append(material)
top = camera('Top', (0, 0, 4), (0, 0, 0), lens=24)
bpy.context.scene.camera = top
bpy.context.scene.cycles.samples = 48
__result__ = True
"""


def test_lighting_is_unchanged_by_the_backdrop(call, sky, tmp_path):
    _python(call, _SCENE + _DIFFUSE)
    before = shoot(call, tmp_path, yaws=(0,), camera="Top")[0]
    bake(call, tmp_path / "sky.exr", resolution=512, samples=8, position=[0, 0, 4], rotation=180)
    _python(call, "bpy.context.scene.camera = bpy.data.objects['Top']\n__result__ = True")
    after = shoot(call, tmp_path, yaws=(0,), camera="Top")[0]
    assert before.mean() > 0.1  # the floor is lit, so the comparison means something
    assert abs(before.mean() - after.mean()) < 0.01 * before.mean()


def test_reflections_keep_the_live_sky_so_baked_clouds_do_not_show_in_water(call, sky, tmp_path):
    _python(
        call,
        _SCENE
        + """
mirror = make('Mirror', [(-30, -30, 0), (30, -30, 0), (30, 30, 0), (-30, 30, 0)], [(0, 1, 2, 3)])
material = bpy.data.materials.new('Mirror'); material.use_nodes = True
shader = material.node_tree.nodes['Principled BSDF']
shader.inputs['Base Color'].default_value = (1, 1, 1, 1)
shader.inputs['Metallic'].default_value = 1.0
shader.inputs['Roughness'].default_value = 0.0
mirror.data.materials.append(material)
bpy.data.objects['Cam'].rotation_euler = (math.radians(100), 0, 0)
__result__ = True
""",
    )
    magenta = write_png(tmp_path / "magenta.png", np.full((32, 64, 3), (0.9, 0.1, 0.8)))
    call("world_set", camera_background_image=magenta)
    seen = shoot(call, tmp_path, yaws=(0,))[0].reshape(36, 64, 3)[::-1]  # Blender stores the bottom row first
    top, bottom = seen[:12].reshape(-1, 3).mean(axis=0), seen[24:].reshape(-1, 3).mean(axis=0)
    assert top[0] > 0.6 and top[1] < 0.3  # looking up at the horizon the camera sees the picture
    assert not (bottom[0] > 0.6 and bottom[1] < 0.3)  # the mirror shows the live sky, not the picture


@pytest.mark.parametrize(
    ("where", "size"),
    [
        pytest.param((0, 12, 6), 3, id="12-m"),
        # Clouds are kilometres away; the bake camera's clip end must reach them (Blender's default is 100 m).
        pytest.param((0, 4000, 600), 1200, id="4-km"),
    ],
)
def test_only_the_named_objects_are_in_the_bake(call, sky, tmp_path, where, size):
    _python(
        call,
        _SCENE
        + f"""
lamp = cube('Marker', {where!r}, size={size})
material = bpy.data.materials.new('Glow'); material.use_nodes = True
tree = material.node_tree
for node in list(tree.nodes):
    tree.nodes.remove(node)
emission = tree.nodes.new('ShaderNodeEmission')
emission.inputs['Color'].default_value = (1, 0.1, 0.1, 1)
emission.inputs['Strength'].default_value = 30
output = tree.nodes.new('ShaderNodeOutputMaterial')
tree.links.new(emission.outputs[0], output.inputs[0])
lamp.data.materials.append(material)
__result__ = True
""",
    )
    plain = bake(call, tmp_path / "plain.exr", resolution=512, samples=8, apply=False)
    bake(call, tmp_path / "unlisted.exr", resolution=512, samples=8, apply=False)
    listed = bake(call, tmp_path / "listed.exr", resolution=512, samples=8, apply=False, objects=["Marker"])
    assert plain["objects"] == [] and listed["objects"] == ["Marker"]

    def red_share(name):
        return _python(
            call,
            f"""
import numpy as np
image = bpy.data.images.load({str(tmp_path / name)!r})
values = np.array(image.pixels[:], dtype=float).reshape(image.size[1], image.size[0], 4)[..., :3]
bpy.data.images.remove(image)
__result__ = float(((values[..., 0] > 2 * values[..., 2] + 1) & (values[..., 0] > 5)).mean())
""",
        )

    # The sky itself can hold a few red pixels (Blender 3.6's sun disc does), so compare with the bake that has the marker.
    plain_share, unlisted_share, listed_share = (red_share(f"{name}.exr") for name in ("plain", "unlisted", "listed"))
    assert plain_share == unlisted_share
    assert listed_share > plain_share + 0.001, (plain_share, listed_share)
    assert (
        "Marker" in leftovers(call)["objects"] and leftovers(call)["scenes"] == 1
    )  # still in the project, in no extra scene


def test_nothing_of_the_bake_is_left_in_the_project(call, sky, tmp_path):
    before = leftovers(call)
    bake(call, tmp_path / "sky.exr", resolution=256, samples=1, denoise=False)
    after = leftovers(call)
    assert after["scenes"] == 1 and after["cameras"] == before["cameras"] and after["objects"] == before["objects"]
    assert after["worlds"] == before["worlds"]
    assert _python(call, "__result__ = [bpy.context.scene.camera.name, bpy.context.scene.render.resolution_x]") == [
        "Cam",
        64,
    ]


# --- again, and what is refused


def test_baking_again_needs_replace_and_swaps_the_backdrop_instead_of_stacking_it(call, sky, tmp_path):
    target = tmp_path / "sky.exr"
    bake(call, target, resolution=256, samples=1, denoise=False)
    first = (target.stat().st_mtime_ns, mix_nodes(call))
    assert "pass on_exists replace" in refused(call, path=str(target), resolution=256, samples=1)
    assert (target.stat().st_mtime_ns, mix_nodes(call)) == first
    again = bake(call, target, resolution=512, samples=1, denoise=False, on_exists="replace", rotation=30)
    assert again["applied"]["replaced"] is True and again["resolution"] == [512, 256]
    nodes = mix_nodes(call)
    assert (nodes["light_paths"], nodes["mixes"], nodes["environments"]) == (1, 1, 1) and nodes["skies"] == 1
    shown = call("world_get")["settings"]
    assert shown["camera_background_image"]["size"] == [512, 256] and shown["camera_background_rotation"] == 30


def test_a_file_this_recipe_did_not_make_is_never_overwritten(call, sky, tmp_path):
    foreign = tmp_path / "precious.exr"
    foreign.write_bytes(b"not mine")
    for mode in ("error", "replace"):
        assert "did not make" in refused(call, path=str(foreign), on_exists=mode, resolution=256)
    assert foreign.read_bytes() == b"not mine" and leftovers(call)["scenes"] == 1


def test_a_camera_background_somebody_set_is_replaced_only_when_asked(call, sky, tmp_path):
    call("world_set", camera_background=[0.3, 0.3, 0.9])
    assert "already shows the camera something else" in refused(
        call, path=str(tmp_path / "a.exr"), resolution=256, samples=1
    )
    assert call("world_get")["settings"]["camera_background"] == [0.3, 0.3, 0.9]
    done = bake(call, tmp_path / "b.exr", resolution=256, samples=1, denoise=False, on_exists="replace")
    assert done["applied"]["replaced"] is True
    shown = call("world_get")["settings"]
    assert "camera_background" not in shown and shown["camera_background_image"]["size"] == [256, 128]
    nodes = mix_nodes(call)
    assert (nodes["light_paths"], nodes["mixes"], nodes["environments"]) == (1, 1, 1)


def test_the_bake_sees_the_live_sky_and_not_an_earlier_backdrop(call, sky, tmp_path):
    picture = write_png(tmp_path / "magenta.png", np.full((32, 64, 3), (0.9, 0.1, 0.8)))
    call("world_set", camera_background_image=picture)
    bake(call, tmp_path / "sky.exr", resolution=256, samples=2, denoise=False, on_exists="replace")
    mean = _python(
        call,
        f"""
import numpy as np
image = bpy.data.images.load({str(tmp_path / "sky.exr")!r})
values = np.array(image.pixels[:], dtype=float).reshape(image.size[1], image.size[0], 4)[..., :3]
bpy.data.images.remove(image)
__result__ = values.reshape(-1, 3).mean(axis=0).tolist()
""",
    )
    assert mean[2] > mean[0] > 0 and not (mean[0] > mean[1] * 3)  # a sky, not magenta


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({}, "'path' is a required property"),
        ({"path": "{dir}/sky.png"}, "must end in .exr or .hdr"),
        ({"path": "{dir}/sky.exr", "resolution": 100}, "less than the minimum of 256"),
        ({"path": "{dir}/sky.exr", "resolution": 300.5}, "not of type 'integer'"),
        ({"path": "{dir}/sky.exr", "samples": 0}, "less than the minimum of 1"),
        ({"path": "{dir}/sky.exr", "position": [1, 2]}, "too short"),
        ({"path": "{dir}/sky.exr", "objects": ["Ghost"]}, "No object named 'Ghost'"),
        ({"path": "{dir}/sky.exr", "objects": ["Cam"]}, "cannot include a camera"),
        ({"path": "{dir}/sky.exr", "rotation": 400}, "greater than the maximum of 360"),
        ({"path": "{dir}/sky.exr", "on_exists": "merge"}, "is not one of"),
        ({"path": "//sky.exr"}, "needs a saved project"),
    ],
)
def test_bad_requests_change_nothing(call, sky, tmp_path, arguments, message):
    before, nodes = leftovers(call), mix_nodes(call)
    arguments = {k: v.format(dir=tmp_path) if isinstance(v, str) else v for k, v in arguments.items()}
    assert message in refused(call, **arguments)
    assert leftovers(call) == before and mix_nodes(call) == nodes and not list(tmp_path.glob("*.exr"))


def test_the_memory_budget_refuses_before_anything_is_rendered(call, sky, tmp_path):
    before = leftovers(call)
    with pytest.raises(protocol.BridgeError, match="resource_limit|needs about") as error:
        call(
            "recipe_run",
            recipe="sky-bake",
            arguments={"path": str(tmp_path / "big.exr"), "resolution": 8192, "memory_budget_mb": 512},
        )
    assert error.value.code == "resource_limit" and error.value.details["estimate"]["resolution"] == [8192, 4096]
    assert not (tmp_path / "big.exr").exists() and leftovers(call) == before


def test_a_world_that_is_missing_or_unlit_is_reported(call, sky, tmp_path):
    _python(call, "bpy.context.scene.world = None\n__result__ = True")
    assert "has no world to bake" in refused(call, path=str(tmp_path / "sky.exr"))
    assert not list(tmp_path.glob("*.exr"))


def test_the_world_records_what_was_baked(call, sky, tmp_path):
    bake(call, tmp_path / "sky.exr", resolution=256, samples=1, denoise=False, position=[3, 4, 5])
    record = _python(call, "__result__ = bpy.context.scene.world['mcp_sky_bake'].to_dict()")
    assert record["path"] == str(tmp_path / "sky.exr") and record["position"] == [3.0, 4.0, 5.0]
    assert record["resolution"] == [256, 128] and math.isclose(record["position"][2], 5.0)
