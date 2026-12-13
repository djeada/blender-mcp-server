"""Sky, weather and cloud recipes against a real Blender, checked with small Cycles renders.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import math

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _rejected, _run

# A flat ground, a tall pole and a camera straight above them, rendered small. The ground reads the sun's direction
# from the pole's shadow and its strength from its own brightness.
_STAGE = """
import os, tempfile
import bmesh
import numpy as np
from mathutils import Matrix

def stage(ground=True, camera='top', size=64, transparent=False, view=24.0):
    for kind in ('objects', 'meshes', 'lights', 'cameras', 'materials', 'worlds', 'images'):
        for item in list(getattr(bpy.data, kind)):
            getattr(bpy.data, kind).remove(item)
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 24
    scene.cycles.use_denoising = False
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = transparent
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    scene.render.image_settings.color_mode = 'RGBA'
    def add(name, build):
        mesh = bpy.data.meshes.new(name)
        bm = bmesh.new()
        build(bm)
        bm.to_mesh(mesh)
        bm.free()
        obj = bpy.data.objects.new(name, mesh)
        scene.collection.objects.link(obj)
    if ground:
        add('Ground', lambda bm: bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=view / 2))
        add('Pole', lambda bm: bmesh.ops.create_cone(bm, cap_ends=True, segments=12, radius1=0.4, radius2=0.4, depth=8,
                                                     matrix=Matrix.Translation((0, 0, 4))))
    cam = bpy.data.objects.new('Cam', bpy.data.cameras.new('Cam'))
    scene.collection.objects.link(cam)
    scene.camera = cam
    cam.data.type = 'ORTHO'
    cam.data.ortho_scale = view
    cam.data.clip_end = 100000
    cam.location = (0, 0, 40)
    if camera == 'up':
        cam.location = (0, 0, -10)
        cam.rotation_euler = (math.pi, 0, 0)
    elif camera == 'far':
        cam.location = (0, 0, 20000)

def shot():
    scene = bpy.context.scene
    path = os.path.join(tempfile.mkdtemp(), 'probe.exr')
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(path)
    size = scene.render.resolution_x
    pixels = np.array(image.pixels[:], dtype=np.float32).reshape(size, size, 4)
    bpy.data.images.remove(image)
    os.remove(path)
    return pixels   # row 0 is the bottom (-Y), column 0 is -X

def shadow(pixels, level=0.55):
    grey = pixels[:, :, :3].mean(axis=2)
    lit = float(np.median(grey))
    rgb = [float(np.median(pixels[:, :, i])) for i in range(3)]
    ys, xs = np.nonzero(grey < lit * level)
    size = grey.shape[0]
    if not len(xs):
        return {'lit': lit, 'rgb': rgb, 'dark': 0, 'azimuth': None}
    x, y = xs.mean() - (size - 1) / 2, ys.mean() - (size - 1) / 2
    return {'lit': lit, 'rgb': rgb, 'dark': int(len(xs)), 'azimuth': math.degrees(math.atan2(x, y)) % 360}
"""

_SNAPSHOT = """
scene = bpy.context.scene
cycles = getattr(scene, 'cycles', None)
__result__ = {
    'objects': sorted(o.name for o in bpy.data.objects),
    'lights': sorted(l.name for l in bpy.data.lights),
    'materials': sorted(m.name for m in bpy.data.materials),
    'worlds': {w.name: len(w.node_tree.nodes) if w.use_nodes else 0 for w in bpy.data.worlds},
    'world': scene.world.name if scene.world else None,
    'exposure': round(scene.view_settings.exposure, 6),
    'bounces': getattr(cycles, 'volume_bounces', None),
}
"""


def _stage(call, **arguments):
    return _python(call, _STAGE + f"stage(**{arguments!r})\n__result__ = True")


def _shot(call, code="__result__ = shadow(shot())"):
    return _python(call, _STAGE + code)


def _refused(call, recipe, message, **arguments):
    """A rejected request names the reason and leaves objects, lights, worlds, exposure and bounces as they were."""
    before = _python(call, _SNAPSHOT)
    with pytest.raises(protocol.BridgeError, match=message) as error:
        call("recipe_run", recipe=recipe, arguments=arguments)
    assert error.value.code == "invalid_arguments", error.value
    assert _python(call, _SNAPSHOT) == before, (recipe, arguments)


def _angle(a, b):
    return abs((a - b + 180) % 360 - 180)


@pytest.fixture
def empty(call):
    _stage(call, ground=False)


_SKY = """
world = bpy.context.scene.world
sky = [n for n in world.node_tree.nodes if n.type == 'TEX_SKY']
lamps = [o for o in bpy.data.objects if o.type == 'LIGHT' and o.data.type == 'SUN']
node = sky[0] if sky else None
__result__ = {
    'sky': len(sky),
    'type': node.sky_type if node else None,
    'disc': node.sun_disc if node else None,
    'elevation': round(math.degrees(node.sun_elevation), 4) if node else None,
    'rotation': round(math.degrees(node.sun_rotation), 4) if node else None,
    'lamps': [o.name for o in lamps],
    'toward_sun': [round(v, 5) for v in (lamps[0].matrix_world.to_quaternion() @ Vector((0, 0, 1)))] if lamps else None,
    'angle': round(math.degrees(lamps[0].data.angle), 4) if lamps else None,
    'energy': round(lamps[0].data.energy, 3) if lamps else None,
    'managed': sorted(n.get('mcp_world_role') for n in world.node_tree.nodes if n.get('mcp_world_role')),
    'engine': bpy.context.scene.render.engine,
    'exposure': round(bpy.context.scene.view_settings.exposure, 4),
    'values': {k: round(getattr(node, k), 4) for k in ('air_density', 'ozone_density', 'altitude',
                                                       'dust_density', 'aerosol_density') if node and hasattr(node, k)},
    'version': list(bpy.app.version),
}
"""
_SKY_CODE = "import math\nfrom mathutils import Vector\n" + _SKY


def test_each_preset_builds_a_physical_sky_a_matching_sun_and_reports_what_this_blender_supports(call, empty):
    expected_exposure = {"clear-tropical-midday": -6.0, "hazy-humid": -5.6, "golden-hour": -3.0}
    for preset, exposure in expected_exposure.items():
        result = _run(call, "sky-weather", preset=preset)
        state = _python(call, _SKY_CODE)
        modern = state["version"] >= [5, 0, 0]
        # Blender 5 renamed the sky models and the dust control; the recipe uses whichever this build has.
        assert result["sky_type"] == state["type"] == ("MULTIPLE_SCATTERING" if modern else "NISHITA"), result
        assert result["capabilities"]["physical_sky"] == state["type"]
        assert state["type"] in result["capabilities"]["sky_types"]
        assert result["capabilities"]["dust"] == ("aerosol_density" if modern else "dust_density")
        assert result["parameters"]["dust"] == result["capabilities"]["dust"] and result["unsupported"] == []
        assert set(result["parameters"]) == {"air", "dust", "ozone", "altitude"}
        assert set(state["values"]) == {
            "air_density",
            "ozone_density",
            "altitude",
            "aerosol_density" if modern else "dust_density",
        }

        # The orientation in the result is the one the sky and the lamp were given.
        direction = result["orientation"]["direction"]
        assert math.isclose(sum(v * v for v in direction), 1.0, abs_tol=1e-5)
        assert state["elevation"] == pytest.approx(result["orientation"]["elevation"], abs=1e-3)
        assert state["rotation"] == pytest.approx(result["orientation"]["azimuth"], abs=1e-3)
        assert state["toward_sun"] == pytest.approx(direction, abs=1e-4), "the lamp points away from the sun"
        assert result["sun"] == {
            "mode": "lamp",
            "lamp": "Sky_sun",
            "strength": result["sun"]["strength"],
            "color": result["sun"]["color"],
            "angle_degrees": 0.545,
            "sky_disc": False,
        }
        assert (
            state["lamps"] == ["Sky_sun"]
            and state["disc"] is False
            and state["angle"] == pytest.approx(0.545, abs=1e-3)
        )
        assert state["energy"] == pytest.approx(result["sun"]["strength"], abs=1e-2)
        assert state["exposure"] == pytest.approx(exposure, abs=1e-3) and result["exposure"] == exposure
        assert max(result["sun"]["color"]) == 1.0
        # The nodes carry the tags blender_world_set recognises, so that tool can still edit this world.
        assert state["managed"] == ["lighting", "sky"]
        assert result["fog"]["density"] == pytest.approx(3.912 / result["fog"]["visibility_m"], rel=1e-3)

    # The low sun is warmer and dimmer than the high one: compare the light each gives, not the lamp's largest channel.
    def luminance(sun):
        red, green, blue = (sun["strength"] * value for value in sun["color"])
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    low = _run(call, "sky-weather", preset="golden-hour")["sun"]
    high = _run(call, "sky-weather", preset="clear-tropical-midday")["sun"]
    assert luminance(low) < luminance(high) / 2 and low["color"][2] < high["color"][2] / 2 and low["color"][0] == 1.0

    # Overrides win over the preset and the lamp follows them.
    custom = _run(call, "sky-weather", elevation=20, azimuth=-90, sun_size=3, sun_intensity=0.5, dust=2.5, exposure=-4)
    state = _python(call, _SKY_CODE)
    assert custom["orientation"]["azimuth"] == 270 and state["angle"] == pytest.approx(3, abs=1e-3)
    assert state["exposure"] == pytest.approx(-4, abs=1e-3) and 2.5 in state["values"].values()
    assert custom["sun"]["strength"] < _run(call, "sky-weather", elevation=20, azimuth=-90)["sun"]["strength"]
    _run(call, "sky-weather", exposure=-4)
    kept = _run(call, "sky-weather", set_exposure=False, exposure=7)
    assert kept["exposure"] is None and _python(call, _SKY_CODE)["exposure"] == pytest.approx(-4, abs=1e-3)


def test_the_sun_is_counted_once(call, empty):
    _run(call, "sky-weather", preset="golden-hour", sun="lamp")
    assert _python(call, _SKY_CODE)["lamps"] == ["Sky_sun"]
    # Repeating a lamp request updates the one lamp.
    _run(call, "sky-weather", preset="golden-hour", sun="lamp", azimuth=10)
    state = _python(call, _SKY_CODE)
    assert state["lamps"] == ["Sky_sun"] and state["rotation"] == pytest.approx(10, abs=1e-3)
    assert _python(call, "__result__ = len(bpy.data.lights)") == 1
    # The sky's own disc replaces the lamp, which is removed with its light data.
    disc = _run(call, "sky-weather", sun="sky")
    state = _python(call, _SKY_CODE)
    assert disc["sun"]["lamp"] is None and disc["sun"]["sky_disc"] is True
    assert state["lamps"] == [] and state["disc"] is True
    assert _python(call, "__result__ = len(bpy.data.lights)") == 0
    # No sun at all still leaves the sky.
    none = _run(call, "sky-weather", sun="none")
    state = _python(call, _SKY_CODE)
    assert none["sun"]["strength"] is None and state["lamps"] == [] and state["disc"] is False and state["sky"] == 1
    # Back to a lamp, with a user's own sun light untouched throughout.
    _python(
        call,
        "bpy.data.objects.new('Mine', bpy.data.lights.new('Mine', 'SUN')); bpy.context.scene.collection.objects.link(bpy.data.objects['Mine'])",
    )
    _run(call, "sky-weather", sun="lamp")
    _run(call, "sky-weather", sun="none")
    assert _python(call, "__result__ = sorted(o.name for o in bpy.data.objects if o.type == 'LIGHT')") == ["Mine"]


def test_overcast_is_a_sunless_dome_that_is_brighter_overhead(call, empty):
    result = _run(call, "sky-weather", preset="overcast")
    state = _python(call, _SKY_CODE)
    assert result["sky_type"] == "overcast-dome" and result["sun"]["mode"] == "none"
    assert (
        state["sky"] == 0
        and state["lamps"] == []
        and state["managed"]
        == [
            "dome-coordinates",
            "dome-level",
            "dome-normalize",
            "dome-scaled",
            "dome-split",
            "dome-tint",
            "dome-up",
            "lighting",
        ]
    )
    assert any("cloud-layer" in note for note in result["notes"])
    _refused(call, "sky-weather", "has no sun", preset="overcast", sun="lamp")


def test_the_sun_lamp_and_the_sky_disc_cast_the_shadow_toward_the_compass_direction_asked_for(call, empty):
    for azimuth in (0, 90, 250):
        for sun in ("lamp", "sky"):
            _stage(call)
            _run(call, "sky-weather", azimuth=azimuth, elevation=35, sun=sun)
            seen = _shot(call)
            assert seen["dark"] > 30, (azimuth, sun, seen)
            # A shadow falls away from the sun: azimuth 90 is the sun at +X, so the shadow lies toward -X.
            assert _angle(seen["azimuth"], (azimuth + 180) % 360) < 12, (azimuth, sun, seen)


@pytest.mark.parametrize(
    ("arguments", "tolerance"),
    [
        ({"preset": "clear-tropical-midday"}, 0.03),
        ({"preset": "hazy-humid"}, 0.03),
        ({"preset": "golden-hour"}, 0.03),
        ({"elevation": 20, "azimuth": 120}, 0.03),
        ({"elevation": 35, "azimuth": 120, "sun_size": 3, "sun_intensity": 0.6}, 0.03),
        # Far from the calibration (very low sun, or air, dust and ozone all moved) the fit is looser.
        ({"elevation": 7, "azimuth": 120, "dust": 4, "air": 1.5, "ozone": 2}, 0.1),
        ({"elevation": 3, "azimuth": 120}, 0.1),
    ],
    ids=["midday", "hazy", "golden-hour", "elevation-20", "big-faint-sun", "dusty-low-sun", "elevation-3"],
)
def test_the_lamp_matches_the_sky_disc_it_replaces_in_strength_and_colour(call, empty, arguments, tolerance):
    """Lamp mode and sky mode differ only in what supplies the direct light, so each colour channel agrees."""
    rgb = {}
    for sun in ("lamp", "sky", "none"):
        _stage(call)
        _run(call, "sky-weather", sun=sun, **arguments)
        rgb[sun] = _shot(call)["rgb"]
    direct = {sun: [rgb[sun][i] - rgb["none"][i] for i in range(3)] for sun in ("lamp", "sky")}
    for channel in range(3):
        assert direct["sky"][channel] > 0, (arguments, rgb)
        ratio = direct["lamp"][channel] / direct["sky"][channel]
        assert abs(ratio - 1) < tolerance, (arguments, "RGB"[channel], ratio, rgb)


def test_a_preset_exposure_puts_the_ground_in_a_usable_range(call, empty):
    for preset, exposure in (
        ("clear-tropical-midday", -6.0),
        ("hazy-humid", -5.6),
        ("golden-hour", -3.0),
        ("overcast", -1.2),
    ):
        _stage(call)
        _run(call, "sky-weather", preset=preset)
        # A grey ground should land mid-range after the exposure, neither black nor clipped.
        assert 0.4 < _shot(call)["lit"] * 2**exposure / 0.45 < 2.5, preset


def test_overcast_light_is_soft_where_a_clear_sun_is_hard(call, empty):
    shadows = {}
    for preset in ("clear-tropical-midday", "overcast"):
        _stage(call)
        _run(call, "sky-weather", preset=preset, **({} if preset == "overcast" else {"elevation": 35, "azimuth": 120}))
        shadows[preset] = _shot(
            call,
            "pixels = shot(); __result__ = {'lit': float(np.median(pixels[:, :, :3])), 'darkest': float(pixels[:, :, :3].mean(axis=2).min())}",
        )
    clear, soft = shadows["clear-tropical-midday"], shadows["overcast"]
    assert clear["darkest"] / clear["lit"] < 0.3 < 0.6 < soft["darkest"] / soft["lit"], shadows


def test_the_recipe_edits_only_a_world_it_may_and_keeps_the_rest(call, empty):
    # A world with its own volume haze keeps the haze when the sky is rebuilt.
    _python(
        call,
        """
world = bpy.data.worlds.new('Hazy')
bpy.context.scene.world = world
world.use_nodes = True
tree = world.node_tree
output = [n for n in tree.nodes if n.type == 'OUTPUT_WORLD'][0]
haze = tree.nodes.new('ShaderNodeVolumeScatter')
tree.links.new(haze.outputs['Volume'], output.inputs['Volume'])
__result__ = True
""",
    )
    _run(call, "sky-weather", preset="hazy-humid")
    kept = _python(
        call,
        "t = bpy.context.scene.world.node_tree\n__result__ = [n.type for n in t.nodes if n.type in ('VOLUME_SCATTER', 'TEX_SKY')]",
    )
    assert sorted(kept) == ["TEX_SKY", "VOLUME_SCATTER"]

    # A world with its own node setup is refused, and new_world builds beside it.
    _python(
        call,
        """
world = bpy.data.worlds.new('Custom')
bpy.context.scene.world = world
world.use_nodes = True
tree = world.node_tree
tree.nodes.clear()
output = tree.nodes.new('ShaderNodeOutputWorld')
mix = tree.nodes.new('ShaderNodeMixShader')
for _ in range(2):
    tree.links.new(tree.nodes.new('ShaderNodeBackground').outputs['Background'], mix.inputs[1 + _])
tree.links.new(mix.outputs['Shader'], output.inputs['Surface'])
__result__ = True
""",
    )
    _refused(call, "sky-weather", "custom node setup.*new_world true", preset="golden-hour")
    made = _run(call, "sky-weather", preset="golden-hour", new_world=True)
    worlds = _python(call, "__result__ = {w.name: [w.use_fake_user, len(w.node_tree.nodes)] for w in bpy.data.worlds}")
    assert made["world"] == "Sky_world" and worlds["Custom"][0] is True and worlds["Custom"][1] == 4
    assert _python(call, "__result__ = bpy.context.scene.world.name") == "Sky_world"

    # A world another scene uses is refused too.
    _python(call, "other = bpy.data.scenes.new('Other'); other.world = bpy.context.scene.world; __result__ = True")
    _refused(call, "sky-weather", "shared with scene.*Other", preset="hazy-humid")
    _python(call, "bpy.data.scenes.remove(bpy.data.scenes['Other']); __result__ = True")

    # An object that is not this recipe's lamp is never overwritten.
    stand_in = _python(
        call,
        "bpy.data.objects.remove(bpy.data.objects['Sky_sun'])\n"
        "foreign = bpy.data.objects.new('Sky_sun', None)\n"
        "bpy.context.scene.collection.objects.link(foreign)\n"
        "__result__ = foreign.name",
    )
    assert stand_in == "Sky_sun"
    _refused(call, "sky-weather", "not made by this recipe", preset="hazy-humid")


def test_world_tools_still_read_and_edit_the_sky_the_recipe_made(call, empty):
    _run(call, "sky-weather", preset="golden-hour", sun="sky")
    world = call("world_get")
    assert world["settings"]["mode"] == "physical_sky" or "sky" in str(world["settings"]).lower(), world
    call("world_set", sun_elevation=33, sun_disc=True)
    state = _python(call, _SKY_CODE)
    assert state["elevation"] == pytest.approx(33, abs=1e-3) and state["sky"] == 1
    # Run again afterwards: the recipe takes the world back, so the lamp and the sky agree once more.
    result = _run(call, "sky-weather", preset="golden-hour", elevation=33)
    assert _python(call, _SKY_CODE)["lamps"] == ["Sky_sun"] and result["orientation"]["elevation"] == 33


def test_the_haze_a_preset_suggests_is_ready_for_fog_volume(call, empty):
    haze = _run(call, "sky-weather", preset="hazy-humid")["fog"]
    clear = _run(call, "sky-weather", preset="clear-tropical-midday")["fog"]
    assert haze["visibility_m"] < clear["visibility_m"] and haze["density"] > clear["density"]
    fog = _run(call, "fog-volume", name="Haze", density=haze["density"], size=[400, 400, 60], location=[0, 0, 0])
    assert fog["density"] == pytest.approx(haze["density"], rel=0.1)


def test_sky_weather_rejections_change_nothing(call, empty):
    _run(call, "sky-weather", preset="hazy-humid")
    for arguments, message in (
        ({"preset": "monsoon"}, "preset"),
        ({"elevation": 0}, "elevation"),
        ({"azimuth": 400}, "azimuth"),
        ({"sun_size": 50}, "sun_size|maximum"),
        ({"air": 11}, "air|maximum"),
        ({"altitude": 70000}, "altitude|maximum"),
        ({"sun": "disc"}, "sun|enum|one of"),
        ({"exposure": 30}, "exposure|maximum"),
        ({"name": ""}, "name|short|minLength"),
    ):
        _refused(call, "sky-weather", message, **arguments)


_CLOUD = """
obj = bpy.data.objects[args['name']]
corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
material = obj.active_material
__result__ = {
    'low': [round(min(c[i] for c in corners), 3) for i in range(3)],
    'high': [round(max(c[i] for c in corners), 3) for i in range(3)],
    'display': obj.display_type,
    'vertices': len(obj.data.vertices),
    'props': dict(obj.get('mcp_clouds', {})),
    'outputs': sorted(l.to_socket.name for l in material.node_tree.links if l.to_node.type == 'OUTPUT_MATERIAL'),
    'bounces': bpy.context.scene.cycles.volume_bounces,
}
"""
_CLOUD_CODE = "from mathutils import Vector\n" + _CLOUD


def test_cloud_volume_and_sheet_fill_exactly_their_bounds(call, empty):
    volume = _run(call, "cloud-layer", name="Cu", location=[100, -50, 700], size=[2000, 1000], thickness=300)
    state = _python(call, _CLOUD_CODE, name="Cu")
    assert state["low"] == [-900, -550, 700] and state["high"] == [1100, 450, 1000]
    assert volume["bounds"] == {"min": [-900, -550, 700], "max": [1100, 450, 1000]}
    assert volume["thickness"] == 300 and volume["optical_depth"] == pytest.approx(0.05 * 300 * 0.5, abs=1e-3)
    assert state["display"] == "BOUNDS" and state["vertices"] == 8 and state["outputs"] == ["Volume"]
    assert state["props"] == {"mode": "volume", "style": "layer", "coverage": 0.45, "seed": 0}

    sheet = _run(
        call, "cloud-layer", name="Sheet", mode="sheet", location=[0, 0, 900], size=[2000, 2000], thickness=3000
    )
    flat = _python(call, _CLOUD_CODE, name="Sheet")
    assert flat["low"][2] == flat["high"][2] == 900 and flat["vertices"] == 4 and flat["outputs"] == ["Surface"]
    assert sheet["thickness"] == 0 and sheet["optical_depth"] is None and sheet["bounds"]["max"][2] == 900


def test_cloud_volume_bounces_are_raised_never_lowered_and_reported(call, empty):
    _python(call, "bpy.context.scene.cycles.volume_bounces = 0; __result__ = True")
    first = _run(call, "cloud-layer", name="A")
    assert (
        first["volume_bounces"] == {"now": 3, "raised": True} and _python(call, _CLOUD_CODE, name="A")["bounces"] == 3
    )
    again = _run(call, "cloud-layer", name="B", volume_bounces=2)
    assert again["volume_bounces"] == {"now": 3, "raised": False}
    _python(call, "bpy.context.scene.cycles.volume_bounces = 8; __result__ = True")
    assert _run(call, "cloud-layer", name="C", volume_bounces=5)["volume_bounces"] == {"now": 8, "raised": False}
    _python(call, "bpy.context.scene.cycles.volume_bounces = 1; __result__ = True")
    assert _run(call, "cloud-layer", name="D", volume_bounces=0)["volume_bounces"] == {"now": 1, "raised": False}
    assert _run(call, "cloud-layer", name="E", mode="sheet", volume_bounces=9)["volume_bounces"]["raised"] is False
    assert _python(call, _CLOUD_CODE, name="E")["bounces"] == 1


_ALPHA = """
def alpha_at(pixels, inner=None, outer=None):
    size = pixels.shape[0]
    centre = (np.arange(size) - (size - 1) / 2) / (size / 2)   # -1..1 across the frame
    reach = np.maximum(np.abs(centre)[None, :], np.abs(centre)[:, None])
    keep = np.ones_like(reach, dtype=bool)
    if inner is not None:
        keep &= reach <= inner
    if outer is not None:
        keep &= reach >= outer
    return float(pixels[:, :, 3][keep].mean())
"""


def _cloud_alpha(call, margin, inner=None, outer=None, **arguments):
    _stage(call, ground=False, camera="up", size=64, transparent=True, view=2000.0 * margin)
    _run(call, "cloud-layer", name="Sky", location=[0, 0, 800], size=[2000, 2000], mode="sheet", **arguments)
    return _python(call, _STAGE + _ALPHA + f"__result__ = alpha_at(shot(), {inner!r}, {outer!r})")


def test_cloud_coverage_edge_fade_and_seed_are_measured_in_the_render(call, empty):
    # Alpha through the centre of a sheet follows the coverage asked for.
    alpha = {
        coverage: _cloud_alpha(call, 1.0, inner=0.4, coverage=coverage, opacity=1.0, seed=4)
        for coverage in (0.2, 0.5, 0.8)
    }
    assert alpha[0.2] < alpha[0.5] < alpha[0.8], alpha
    for coverage, measured in alpha.items():
        assert coverage * 0.5 < measured < min(1.0, coverage * 1.6 + 0.1), (coverage, alpha)
    # Opacity scales it.
    assert _cloud_alpha(call, 1.0, inner=0.4, coverage=0.5, opacity=0.4, seed=4) == pytest.approx(
        alpha[0.5] * 0.4, rel=0.2
    )
    # The layer fades toward its rim instead of ending in a cut.
    rim = _cloud_alpha(call, 1.0, outer=0.92, coverage=0.5, opacity=1.0, seed=4)
    assert rim < alpha[0.5] * 0.5, (rim, alpha)
    # The seed fixes the pattern.
    runs = []
    for seed in (4, 4, 5):
        _stage(call, ground=False, camera="up", size=48, transparent=True, view=2000.0)
        _run(call, "cloud-layer", name="Sky", location=[0, 0, 800], size=[2000, 2000], mode="sheet", seed=seed)
        runs.append(_python(call, _STAGE + "__result__ = shot()[:, :, 3].round(3).flatten().tolist()"))
    assert runs[0] == runs[1]
    assert sum(abs(a - b) for a, b in zip(runs[0], runs[2], strict=True)) / len(runs[0]) > 0.05


def test_a_cloud_volume_never_reaches_beyond_its_box(call, empty):
    _stage(call, ground=False, camera="far", size=64, transparent=True, view=3000.0)
    _run(
        call,
        "cloud-layer",
        name="Cu",
        location=[0, 0, 700],
        size=[2000, 2000],
        thickness=300,
        density=0.1,
        volume_bounces=0,
    )
    # Looking straight down on a 2000 m box in a 3000 m frame, so it fills the middle two thirds.
    inside, outside = _python(
        call,
        _STAGE + _ALPHA + "pixels = shot()\n__result__ = [alpha_at(pixels, inner=0.5), alpha_at(pixels, outer=0.75)]",
    )
    assert inside > 0.3, inside
    assert outside == 0.0, "nothing is absorbed outside the box"


def test_cloud_rejections_change_nothing(call, empty):
    _run(call, "cloud-layer", name="Existing")
    for arguments, message in (
        ({"name": "Existing"}, "already exists"),
        ({"size": [50, 3000]}, "size|minimum"),
        ({"size": [3000]}, "size|minItems"),
        ({"thickness": 5000}, "thickness|maximum"),
        ({"coverage": 0}, "coverage|minimum"),
        ({"density": 5}, "density|maximum"),
        ({"feature_size": 5}, "feature_size|minimum"),
        ({"mode": "fog"}, "mode|enum|one of"),
        ({"volume_bounces": 20}, "volume_bounces|maximum"),
        ({"seed": 1.5}, "seed|integer"),
    ):
        _refused(call, "cloud-layer", message, **{"name": "Other", **arguments})
    # A material of the same name blocks it too, without leaving anything behind.
    _python(call, "bpy.data.materials.new('Taken'); __result__ = True")
    _refused(call, "cloud-layer", "already exists", name="Taken")


_CLOUD_INVENTORY = """
__result__ = {
    'objects': sorted(o.name for o in bpy.data.objects),
    'meshes': sorted(m.name for m in bpy.data.meshes),
    'materials': sorted(m.name for m in bpy.data.materials),
}
"""


def test_a_cloud_layer_is_rebuilt_and_an_edited_one_is_kept(call, empty):
    first = _run(call, "cloud-layer", name="Cu", seed=3)
    inventory = _python(call, _CLOUD_INVENTORY)
    _rejected(call, "cloud-layer", "already exists.*on_exists replace", name="Cu", seed=3)

    again = _run(call, "cloud-layer", name="Cu", seed=3, on_exists="replace")
    assert again["replaced"] == {"removed": ["object 'Cu'", "material 'Cu'"], "kept": []}
    assert again["bounds"] == first["bounds"] and _python(call, _CLOUD_INVENTORY) == inventory

    # Switching to a sheet replaces the volume under the same name.
    sheet = _run(call, "cloud-layer", name="Cu", seed=3, mode="sheet", on_exists="replace")
    assert sheet["mode"] == "sheet" and _python(call, _CLOUD_INVENTORY) == inventory

    _python(call, "bpy.data.objects['Cu'].modifiers.new('Wiggle', 'SUBSURF')\n__result__ = True")
    _rejected(call, "cloud-layer", "edited after cloud-layer made it", name="Cu", on_exists="replace")
    assert _python(call, _CLOUD_INVENTORY) == inventory


_WORLD_NODES = """
tree = bpy.context.scene.world.node_tree
sky = next((n for n in tree.nodes if n.get('mcp_world_role') == 'sky'), None)
__result__ = {
    'nodes': sorted(n.name for n in tree.nodes),
    'links': sorted((l.from_node.name, l.from_socket.identifier, l.to_node.name, l.to_socket.identifier) for l in tree.links),
    'elevation': round(math.degrees(sky.sun_elevation), 3) if sky else None,
    'roles': sorted(n['mcp_world_role'] for n in tree.nodes if n.get('mcp_world_role')),
    'worlds': sorted(w.name for w in bpy.data.worlds),
}
"""
_WORLD_NODES_CODE = "import math\n" + _WORLD_NODES

_ADD_GRADE = """
tree = bpy.context.scene.world.node_tree
lighting = next(n for n in tree.nodes if n.get('mcp_world_role') == 'lighting')
output = next(n for n in tree.nodes if n.type == 'OUTPUT_WORLD')
grade = tree.nodes.new('ShaderNodeHueSaturation')
grade.name = 'Grade'
grade.inputs['Saturation'].default_value = 1.7
for link in list(output.inputs['Surface'].links):
    tree.links.remove(link)
mix = tree.nodes.new('ShaderNodeMixShader')
mix.name = 'Mine'
tree.links.new(lighting.outputs['Background'], mix.inputs[1])
tree.links.new(mix.outputs['Shader'], output.inputs['Surface'])
sky = next(n for n in tree.nodes if n.get('mcp_world_role') == 'sky')
for link in list(lighting.inputs['Color'].links):
    tree.links.remove(link)
tree.links.new(sky.outputs['Color'], grade.inputs['Color'])
tree.links.new(grade.outputs['Color'], lighting.inputs['Color'])
__result__ = True
"""


def test_sky_weather_update_changes_only_its_own_sky_and_replace_keeps_the_links_to_other_nodes(call, empty):
    _run(call, "sky-weather", preset="golden-hour", elevation=20)
    _python(call, _ADD_GRADE)
    mine = _python(call, _WORLD_NODES_CODE)
    assert {"Grade", "Mine"} <= set(mine["nodes"])

    # The default still refuses a world that someone has wired their own nodes into.
    _refused(call, "sky-weather", "custom node setup", preset="golden-hour", elevation=20)
    assert _python(call, _WORLD_NODES_CODE) == mine

    # Same arguments, update: nothing changes, not even a node name.
    result = _run(call, "sky-weather", preset="golden-hour", elevation=20, on_exists="update")
    assert result["world_nodes"] == "updated" and _python(call, _WORLD_NODES_CODE) == mine

    # A new sun position moves the sky node; the user's nodes and every link stay.
    _run(call, "sky-weather", preset="golden-hour", elevation=35, on_exists="update")
    moved = _python(call, _WORLD_NODES_CODE)
    assert moved["elevation"] == pytest.approx(35, abs=1e-3)
    assert moved["links"] == mine["links"] and moved["nodes"] == mine["nodes"] and moved["worlds"] == mine["worlds"]

    # Replace rebuilds this recipe's nodes and puts back the links around them.
    rebuilt = _run(call, "sky-weather", preset="golden-hour", elevation=35, on_exists="replace")
    assert rebuilt["world_nodes"] == "rebuilt"
    again = _python(call, _WORLD_NODES_CODE)
    assert (
        again["nodes"] == mine["nodes"]
        and again["links"] == moved["links"]
        and again["elevation"] == moved["elevation"]
    )

    # Switching to the overcast dome replaces the sky nodes and keeps the user's, which stay wired to the lighting node.
    dome = _run(call, "sky-weather", preset="overcast", on_exists="replace")
    state = _python(call, _WORLD_NODES_CODE)
    assert dome["world_nodes"] == "rebuilt" and "sky" not in state["roles"] and "dome-tint" in state["roles"]
    assert {"Grade", "Mine"} <= set(state["nodes"])
    links = state["links"]
    assert any(link[0] == "MCP lighting" and link[1] == "Background" and link[2] == "Mine" for link in links)
    # The dome feeds the lighting node itself: the Grade node it used to pass through has no input now and is skipped.
    assert [link for link in links if link[2] == "MCP lighting" and link[3] == "Color"] == [
        ["MCP dome-tint", "Result_Color", "MCP lighting", "Color"]
    ]
    # update cannot change a sky into a dome: it says so and changes nothing.
    before = _python(call, _WORLD_NODES_CODE)
    _refused(call, "sky-weather", "no physical sky made by this recipe", preset="golden-hour", on_exists="update")
    assert _python(call, _WORLD_NODES_CODE) == before


def test_sky_weather_update_needs_nothing_to_start_and_never_touches_a_world_it_did_not_build(call, empty):
    # On a world without nodes of its own, update and replace simply build the sky.
    built = _run(call, "sky-weather", preset="hazy-humid", on_exists="update")
    assert built["world_nodes"] == "built"
    assert _run(call, "sky-weather", preset="hazy-humid", on_exists="update")["world_nodes"] == "updated"

    # A hand-made world is refused for every mode: the nodes are not this recipe's to change.
    _python(
        call,
        "w = bpy.data.worlds.new('Hand')\nw.use_nodes = True\nt = w.node_tree\n"
        "t.links.new(t.nodes.new('ShaderNodeTexNoise').outputs['Color'], t.nodes['Background'].inputs['Color'])\n"
        "bpy.context.scene.world = w\n__result__ = True",
    )
    before = _python(call, _WORLD_NODES_CODE)
    for mode in ("error", "update", "replace"):
        _refused(call, "sky-weather", "custom node setup", preset="hazy-humid", on_exists=mode)
        assert _python(call, _WORLD_NODES_CODE) == before
