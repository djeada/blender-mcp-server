"""Render settings, light linking and drivers against a live Blender: values round-trip, and the effects are measured."""

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python
from tests.integration.test_scene_query import _SCENE, _WIPE


@pytest.fixture
def empty(call):
    _python(call, _WIPE)
    _python(call, "bpy.context.scene.render.engine = 'CYCLES'\n__result__ = True")


def _version(call):
    return tuple(_python(call, "__result__ = list(bpy.app.version)"))


def _settings(call, **settings):
    return call("render_settings", operation="set", settings=settings)


def _now(call, *keys):
    values = call("render_settings", operation="get")["settings"]
    flat = {key: value for group in values.values() for key, value in group.items()}
    return {key: flat[key] for key in keys}


# --- render settings


def test_settings_are_grouped_and_say_their_type_and_range_when_asked(call, empty):
    plain = call("render_settings")
    assert plain["engine"] == "CYCLES" and set(plain["settings"]) == {
        "sampling",
        "light_paths",
        "film",
        "motion_blur",
        "performance",
    }
    assert (
        plain["settings"]["light_paths"]["max_bounces"] == 12 and plain["settings"]["film"]["film_transparent"] is False
    )
    only = call("render_settings", operation="get", groups=["light_paths"], ranges=True)
    assert set(only["settings"]) == {"light_paths"}
    bounces = only["settings"]["light_paths"]["max_bounces"]
    assert bounces["type"] == "int" and bounces["min"] == 0 and bounces["max"] == 1024 and bounces["value"] == 12
    clamp = only["settings"]["light_paths"]["clamp_indirect"]
    assert clamp["type"] == "float" and clamp["min"] == 0 and "max" in clamp
    with pytest.raises(protocol.BridgeError, match="Unknown group 'sheen'"):
        call("render_settings", groups=["sheen"])


def test_values_round_trip_and_report_what_changed(call, empty):
    result = _settings(
        call,
        clamp_indirect=40,
        max_bounces=6,
        adaptive_threshold=0.02,
        motion_blur=True,
        shutter=0.25,
        persistent_data=True,
        film_transparent=True,
        caustics_reflective=False,
        pixel_filter="gaussian",
    )
    assert result["changed"]["clamp_indirect"]["to"] == 40 and result["changed"]["max_bounces"] == {"from": 12, "to": 6}
    assert result["now"]["pixel_filter"] == "GAUSSIAN" and result["unchanged"] == []
    keys = ["clamp_indirect", "max_bounces", "adaptive_threshold", "motion_blur", "shutter", "persistent_data"]
    assert _now(call, *keys) == {key: result["now"][key] for key in keys}
    state = _python(
        call,
        "s = bpy.context.scene\n__result__ = [s.cycles.sample_clamp_indirect, s.cycles.max_bounces, s.render.use_motion_blur,"
        " s.render.motion_blur_shutter, s.render.use_persistent_data, s.render.film_transparent, s.cycles.pixel_filter_type]",
    )
    assert state == [40, 6, True, 0.25, True, True, "GAUSSIAN"]
    again = _settings(call, clamp_indirect=40, max_bounces=7)
    assert again["unchanged"] == ["clamp_indirect"] and list(again["changed"]) == ["max_bounces"]


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"max_bounces": 5000}, r"'max_bounces' must be a whole number from 0 to 1024"),
        ({"max_bounces": 2.5}, r"'max_bounces' must be a whole number from 0 to 1024"),
        ({"adaptive_threshold": 3}, r"'adaptive_threshold' must be a number from 0 to 1"),
        ({"clamp_indirect": -1}, r"'clamp_indirect' must be a number from 0 to 1e\+08"),
        ({"time_limit": -5}, r"'time_limit' must be a number of 0 or more"),
        ({"denoise": "yes"}, r"'denoise' must be true or false"),
        ({"pixel_filter": "TRIANGLE"}, r"'pixel_filter' must be one of BOX, GAUSSIAN, BLACKMAN_HARRIS"),
        ({"threads": 5000}, r"'threads' must be a whole number from 0 to 1024"),
        ({"nonsense": 1}, r"Unknown setting 'nonsense'"),
    ],
)
def test_a_bad_value_is_rejected_with_the_valid_range_and_nothing_else_changes(call, empty, settings, message):
    before = _now(call, "max_bounces", "samples", "denoise")
    with pytest.raises(protocol.BridgeError, match=message) as error:
        _settings(call, samples=77, **settings)  # the valid one beside it must not be applied either
    assert error.value.code == "invalid_arguments" and "No setting was changed" in str(error.value)
    assert _now(call, "max_bounces", "samples", "denoise") == before


def test_samples_follow_the_engine_and_threads_zero_means_automatic(call, empty):
    _settings(call, samples=33)
    assert _python(call, "__result__ = bpy.context.scene.cycles.samples") == 33
    _python(call, "bpy.context.scene.render.engine = " + repr(_eevee(call)) + "\n__result__ = True")
    note = _settings(call, samples=21)
    assert _python(call, "__result__ = bpy.context.scene.eevee.taa_render_samples") == 21
    assert _python(call, "__result__ = bpy.context.scene.cycles.samples") == 33  # Cycles' own value is left alone
    assert "note" not in note or "Cycles" in note["note"]
    _settings(call, threads=3)  # the test Blender runs with -t, which overrides the number: the mode is what shows
    assert _python(call, "__result__ = bpy.context.scene.render.threads_mode") == "FIXED"
    _python(call, "bpy.context.scene.render.threads_mode = 'AUTO'\n__result__ = True")
    if _python(call, "__result__ = bpy.context.scene.render.threads_mode") == "AUTO":  # not pinned by -t
        _settings(call, threads=2)
        assert _settings(call, threads=0)["now"]["threads"] == 0
        assert _python(call, "__result__ = bpy.context.scene.render.threads_mode") == "AUTO"


def _eevee(call):
    return "BLENDER_EEVEE_NEXT" if (4, 2, 0) <= _version(call) < (5, 0, 0) else "BLENDER_EEVEE"


def test_cycles_only_settings_say_when_they_wait_for_cycles(call, empty):
    _python(call, "bpy.context.scene.render.engine = " + repr(_eevee(call)) + "\n__result__ = True")
    result = _settings(call, max_bounces=4)
    assert "Cycles" in result["note"] and result["now"]["max_bounces"] == 4


def test_compute_devices_are_listed_with_whether_the_choice_survives_a_restart(call, empty):
    listing = call("render_settings", operation="devices")
    assert {"compute_device_type", "available_types", "devices", "persists", "note", "scene_device"} <= set(listing)
    assert "NONE" in listing["available_types"] and listing["persists"] is False  # a background Blender never saves
    assert "resets on restart" in listing["note"] and listing["scene_device"] in {"CPU", "GPU"}
    with pytest.raises(protocol.BridgeError, match="'device_type' must be one of NONE"):
        call("render_settings", operation="devices", device_type="QUANTUM")
    chosen = call("render_settings", operation="devices", device_type="NONE")
    assert chosen["compute_device_type"] == "NONE"
    with pytest.raises(protocol.BridgeError, match="No NONE device named 'Imaginary'"):
        call("render_settings", operation="devices", device_type="NONE", enable=["Imaginary"])
    assert _settings(call, device="GPU")["now"]["device"] == "GPU"
    _settings(call, device="CPU")


# --- light linking


@pytest.fixture
def linkable(call, empty):
    if _version(call) < (4, 0, 0):
        pytest.skip("light linking needs Blender 4.0")


_LINK_SCENE = """
light = bpy.data.objects.new('Fill', bpy.data.lights.new('Fill', 'SUN'))
light.location = (0, 0, 10)
bpy.context.scene.collection.objects.link(light)
near = cube('Near', (-3, 0, 0))
far = cube('Far', (3, 0, 0))
plants = bpy.data.collections.new('Plants')
bpy.context.scene.collection.children.link(plants)
plants.objects.link(near)
"""


def _link_scene(call):
    _python(call, _SCENE + _LINK_SCENE + "\n__result__ = True")


def _helpers(call):
    return _python(call, "__result__ = sorted(c.name for c in bpy.data.collections if c.name.startswith('LL_'))")


def test_a_light_can_be_limited_to_some_objects_and_unlimited_again(call, linkable):
    _link_scene(call)
    nothing = call("light_link")
    assert (
        nothing["lights"] == [{"light": "Fill", "receivers": None, "blockers": None}]
        and "reaches everything" in nothing["note"]
    )
    result = call("light_link", operation="set", light="Fill", receivers=["Plants"], blockers=["Far"])
    assert result["receivers"] == {
        "collection": "LL_Fill_receivers",
        "made_by_recipe": True,
        "count": 1,
        "objects": ["Near"],
    }
    assert result["blockers"]["objects"] == ["Far"] and _helpers(call) == ["LL_Fill_blockers", "LL_Fill_receivers"]
    again = call("light_link", operation="set", light="Fill", receivers=["Near", "Far"])
    assert again["receivers"]["objects"] == ["Far", "Near"] and again["blockers"]["objects"] == ["Far"]  # blockers kept
    assert _helpers(call) == ["LL_Fill_blockers", "LL_Fill_receivers"]  # replaced in place, not stacked
    kept = call("light_link", operation="set", light="Fill", blockers=[])
    assert kept["blockers"] is None and kept["receivers"]["count"] == 2 and _helpers(call) == ["LL_Fill_receivers"]
    cleared = call("light_link", operation="clear", light="Fill")
    assert cleared["cleared"] == ["receivers"] and cleared["receivers"] is None and _helpers(call) == []
    assert _python(
        call,
        "__result__ = ['Near', 'Far', 'Plants'] and all(n in bpy.data.objects or n in bpy.data.collections for n in ['Near', 'Far', 'Plants'])",
    )


def test_a_collection_made_by_hand_is_refused_unless_replace_is_set_and_is_never_deleted(call, linkable):
    _link_scene(call)
    _python(
        call,
        "bpy.data.objects['Fill'].light_linking.receiver_collection = bpy.data.collections['Plants']\n__result__ = True",
    )
    with pytest.raises(
        protocol.BridgeError, match="already has a receiver collection 'Plants' that this tool did not make"
    ):
        call("light_link", operation="set", light="Fill", receivers=["Far"])
    assert call("light_link", light="Fill")["lights"][0]["receivers"]["collection"] == "Plants"
    replaced = call("light_link", operation="set", light="Fill", receivers=["Far"], replace=True)
    assert replaced["receivers"]["objects"] == ["Far"] and "Plants" in _python(
        call, "__result__ = [c.name for c in bpy.data.collections]"
    )
    assert _python(call, "__result__ = list(bpy.data.collections['Plants'].objects.keys())") == ["Near"]  # untouched
    # Clearing a light that points at a collection made by hand unlinks it and keeps the collection and its objects.
    _python(
        call,
        "bpy.data.objects['Fill'].light_linking.blocker_collection = bpy.data.collections['Plants']\n__result__ = True",
    )
    cleared = call("light_link", operation="clear", light="Fill")
    assert cleared["cleared"] == ["receivers", "blockers"] and cleared["blockers"] is None
    assert _python(call, "__result__ = list(bpy.data.collections['Plants'].objects.keys())") == ["Near"]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"light": "Nope", "receivers": ["Near"]}, "No light named 'Nope'"),
        ({"light": "Near", "receivers": ["Far"]}, "No light named 'Near'"),
        ({"light": "Fill", "receivers": ["Near", "Ghost"]}, "Not an object or collection: Ghost"),
        ({"light": "Fill"}, "Give receivers, blockers or both"),
    ],
)
def test_bad_light_link_requests_change_nothing(call, linkable, arguments, message):
    _link_scene(call)
    with pytest.raises(protocol.BridgeError, match=message):
        call("light_link", operation="set", **arguments)
    assert _helpers(call) == []


def _brightness(call, tmp_path, name):
    target = tmp_path / f"{name}.png"
    call(
        "render_still",
        output_path=str(target),
        resolution_x=64,
        resolution_y=32,
        engine="CYCLES",
        samples=8,
        denoise=False,
    )
    return _python(
        call,
        f"""
import numpy as np
image = bpy.data.images.load({str(target)!r})
pixels = np.array(image.pixels[:], dtype=float).reshape(image.size[1], image.size[0], 4)[..., :3].mean(axis=2)
bpy.data.images.remove(image)
rows = slice(8, 24)
__result__ = [float(pixels[rows, 6:20].mean()), float(pixels[rows, 44:58].mean())]
""",
    )


_LOOK_DOWN = """
world = bpy.data.worlds.new('Dark')
world.use_nodes = True
world.node_tree.nodes['Background'].inputs[1].default_value = 0.0
bpy.context.scene.world = world
camera('Eye', (0, 0, 10), (0, 0, 0)).data.type = 'ORTHO'
bpy.data.objects['Eye'].data.ortho_scale = 10
bpy.context.scene.camera = bpy.data.objects['Eye']
bpy.data.objects['Fill'].data.energy = 5
for name in ('Near', 'Far'):
    obj = bpy.data.objects[name]
    obj.scale = (1, 1, 0.01)
"""


def test_receivers_change_which_objects_a_light_actually_lights(call, linkable, tmp_path):
    _link_scene(call)
    _python(call, _SCENE + _LOOK_DOWN + "\n__result__ = True")
    left, right = _brightness(call, tmp_path, "open")
    assert left > 0.05 and right > 0.05 and left == pytest.approx(right, rel=0.2)  # a plain sun lights both
    call("light_link", operation="set", light="Fill", receivers=["Near"])
    left, right = _brightness(call, tmp_path, "linked")
    assert left > 0.05 and right < left * 0.05  # only Near (on the left) is lit now
    call("light_link", operation="clear", light="Fill")
    left, right = _brightness(call, tmp_path, "cleared")
    assert left > 0.05 and right > 0.05


def test_blockers_change_which_objects_cast_the_lights_shadow(call, linkable, tmp_path):
    _link_scene(call)
    _python(
        call,
        _SCENE
        + _LOOK_DOWN
        + """
for name, x in (('ShadeL', -3), ('ShadeR', 3)):
    shade = cube(name, (x, 0, 3), size=4)
    shade.visible_camera = False  # it casts its shadow without being seen
""",
    )
    left, right = _brightness(call, tmp_path, "shaded")
    assert left < 0.02 and right < 0.02  # both planes sit under a slab: dark
    call("light_link", operation="set", light="Fill", blockers=["ShadeL"])
    left, right = _brightness(call, tmp_path, "one-blocker")
    assert left < 0.02 and right > 0.05  # only ShadeL still casts the shadow, so the right side is lit


# --- drivers


def test_a_driver_follows_the_frame_and_can_be_listed_and_removed(call, empty):
    _python(call, _SCENE + "cube('Box', (0, 0, 0))\n__result__ = True")
    added = call(
        "driver", operation="add", id_type="OBJECT", name="Box", path="location", index=0, expression="frame / 24"
    )
    assert added["added"]["simple"] is True and added["added"]["valid"] is True and added["replaced"] is False
    positions = _python(
        call,
        "s = bpy.context.scene\nout = []\nfor f in (1, 25, 49):\n    s.frame_set(f)\n    out.append(bpy.data.objects['Box'].location[0])\n__result__ = out",
    )
    assert positions == pytest.approx([1 / 24, 25 / 24, 49 / 24], abs=1e-5)
    listing = call("driver")
    assert [(d["id"], d["path"], d["index"], d["expression"]) for d in listing["drivers"]] == [
        ("Box", "location", 0, "frame / 24")
    ]
    assert call("driver", name="Other")["drivers"] == [] and call("driver", id_type="MATERIAL")["drivers"] == []
    removed = call("driver", operation="remove", id_type="OBJECT", name="Box", path="location", index=0)
    assert removed["removed"] == 1 and call("driver")["drivers"] == []
    with pytest.raises(protocol.BridgeError, match="No driver on object 'Box'"):
        call("driver", operation="remove", id_type="OBJECT", name="Box", path="location", index=0)


def test_variables_read_other_properties_and_a_driver_can_be_replaced(call, empty):
    _python(call, _SCENE + "cube('Leader', (0, 0, 0))\ncube('Follower', (5, 0, 0))\n__result__ = True")
    call(
        "driver",
        operation="add",
        id_type="OBJECT",
        name="Leader",
        path="location",
        index=1,
        expression="sin(frame / 12) * 2",
    )
    call(
        "driver",
        operation="add",
        id_type="OBJECT",
        name="Follower",
        path="scale",
        index=2,
        expression="1 + lead / 2",
        variables=[{"name": "lead", "id": "Leader", "path": "location[1]"}],
    )
    import math

    heights = _python(
        call,
        "s = bpy.context.scene\nout = []\nfor f in (1, 19):\n    s.frame_set(f)\n    out.append(bpy.data.objects['Follower'].scale[2])\n__result__ = out",
    )
    assert heights == pytest.approx([1 + math.sin(1 / 12), 1 + math.sin(19 / 12)], abs=1e-4)
    follower = [d for d in call("driver")["drivers"] if d["id"] == "Follower"][0]
    assert follower["variables"] == [
        {"name": "lead", "id_type": "OBJECT", "id": "Leader", "path": "location[1]", "valid": True}
    ]
    with pytest.raises(protocol.BridgeError, match="already has a driver; pass replace"):
        call("driver", operation="add", id_type="OBJECT", name="Follower", path="scale", index=2, expression="2")
    swapped = call(
        "driver",
        operation="add",
        id_type="OBJECT",
        name="Follower",
        path="scale",
        index=2,
        expression="3",
        replace=True,
    )
    assert swapped["replaced"] is True and swapped["added"]["variables"] == []
    assert _python(
        call, "bpy.context.scene.frame_set(7)\n__result__ = bpy.data.objects['Follower'].scale[2]"
    ) == pytest.approx(3)
    assert len(call("driver")["drivers"]) == 2


def test_the_water_shader_and_the_ocean_time_can_be_driven_by_the_frame(call, empty):
    _python(
        call,
        _SCENE
        + """
sea = cube('Sea', (0, 0, 0))
sea.modifiers.new('Ocean', 'OCEAN')
material = bpy.data.materials.new('Water')
material.use_nodes = True
material.node_tree.nodes.new('ShaderNodeMapping').name = 'Mapping'
sea.data.materials.append(material)  # a material is only evaluated while something uses it
__result__ = True
""",
    )
    call(
        "driver", operation="add", id_type="OBJECT", name="Sea", path='modifiers["Ocean"].time', expression="frame / 24"
    )
    call(
        "driver",
        operation="add",
        id_type="MATERIAL",
        name="Water",
        path='node_tree.nodes["Mapping"].inputs[1].default_value',
        index=2,
        expression="frame * 0.5",
    )
    values = _python(
        call,
        "s = bpy.context.scene\nout = []\nfor f in (1, 49):\n    s.frame_set(f)\n    out.append([bpy.data.objects['Sea'].modifiers['Ocean'].time,"
        " bpy.data.materials['Water'].node_tree.nodes['Mapping'].inputs[1].default_value[2]])\n__result__ = out",
    )
    assert [v for pair in values for v in pair] == pytest.approx([1 / 24, 0.5, 49 / 24, 24.5], abs=1e-4)
    drivers = {(d["id_type"], d["id"]): d["path"] for d in call("driver")["drivers"]}
    assert drivers == {
        ("OBJECT", "Sea"): 'modifiers["Ocean"].time',
        ("MATERIAL", "Water"): 'node_tree.nodes["Mapping"].inputs[1].default_value',
    }


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"expression": "__import__('os').system('x')"}, "may only call"),
        ({"expression": "frame.real"}, "not Attribute"),
        ({"expression": "[1, 2][0]"}, "not Subscript"),
        ({"expression": "(lambda: 1)()"}, "may only call"),
        ({"expression": "'text'"}, "may only contain numbers"),
        ({"expression": "eval('1')"}, "may only call"),
        ({"expression": "unknown + 1"}, "'unknown' is not frame or a variable"),
        ({"expression": "frame +"}, "is not valid"),
        ({"expression": "x" * 400}, "over 300 characters"),
        ({"expression": "  "}, "must be text"),
        ({"expression": "1", "path": "location; import os"}, "must be a data path"),
        ({"expression": "1", "path": "name"}, "is not a number"),
        ({"expression": "1", "path": "location", "index": None}, "has several values; give 'index'"),
        ({"expression": "1", "path": "hide_viewport", "index": 1}, "is a single value, so it takes no 'index'"),
        ({"expression": "1", "path": "nonexistent"}, "is not a property"),
        (
            {"expression": "1", "index": 0, "variables": [{"name": "frame", "id": "Box", "path": "location[0]"}]},
            "not frame or a function",
        ),
        (
            {"expression": "1", "index": 0, "variables": [{"name": "v", "id": "Ghost", "path": "location[0]"}]},
            "No object named 'Ghost'",
        ),
        (
            {"expression": "1", "index": 0, "variables": [{"name": "v", "id": "Box", "path": "location[0]"}] * 2},
            "defined twice",
        ),
    ],
)
def test_expressions_that_could_run_code_or_make_no_sense_are_refused_and_leave_no_driver(
    call, empty, arguments, message
):
    _python(call, _SCENE + "cube('Box', (0, 0, 0))\n__result__ = True")
    request = {"operation": "add", "id_type": "OBJECT", "name": "Box", "path": "location", "index": 0, **arguments}
    with pytest.raises(protocol.BridgeError, match=message):
        call("driver", **request)
    assert call("driver")["drivers"] == []
    assert _python(
        call,
        "__result__ = 'os' in dir(__import__('builtins')) or len(bpy.data.objects['Box'].animation_data.drivers) if bpy.data.objects['Box'].animation_data else 0",
    ) in (0, False)
