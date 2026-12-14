"""The camera-flight recipe against paths whose speeds, headings and clearances can be worked out by hand."""

import base64
import math
import pathlib
import struct
import tempfile

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python
from tests.integration.test_scene_query import _SCENE, _WIPE

FPS = 24


@pytest.fixture
def empty(call):
    _python(call, _WIPE)
    _python(call, "s = bpy.context.scene\ns.render.fps = 24\ns.frame_start = 1\ns.frame_end = 250\n__result__ = True")


def _fly(call, **arguments):
    return call("recipe_run", recipe="camera-flight", arguments=arguments)


def _line(*points, step=1.0):
    return [{"t": i * step, "xyz": list(point)} for i, point in enumerate(points)]


def _poses(call, camera, frames):
    """Location, view direction (world) and quaternion at each frame, by evaluating the animation."""
    return _python(
        call,
        f"""
cam = bpy.data.objects[{camera!r}]
rows = []
for frame in {list(frames)!r}:
    bpy.context.scene.frame_set(frame)
    m = cam.matrix_world
    rows.append([list(m.translation), list(m.to_3x3() @ __import__('mathutils').Vector((0, 0, -1))),
                 list(cam.rotation_quaternion), list(m.to_3x3() @ __import__('mathutils').Vector((0, 1, 0)))])
__result__ = rows
""",
    )


def _keys(call, camera):
    return _python(
        call,
        f"""
cam = bpy.data.objects[{camera!r}]
action = cam.animation_data.action
points = {{}}
for frame in range(bpy.context.scene.frame_start, bpy.context.scene.frame_end + 1):
    bpy.context.scene.frame_set(frame)
    points[frame] = [list(cam.location), list(cam.rotation_quaternion)]
__result__ = {{'name': action.name, 'mark': action.get('mcp_recipe'), 'actions': len(bpy.data.actions), 'keys': points}}
""",
    )


def test_a_straight_path_has_constant_speed_and_looks_down_the_line(call, empty):
    result = _fly(
        call, camera="Straight", position=[{"t": 0, "xyz": [0, 0, 5]}, {"t": 10, "xyz": [100, 0, 5]}], smoothing=0
    )
    assert result["frames"] == {"start": 1, "end": 241, "count": 241} and result["fps"] == FPS
    assert result["speed"] == {"min": 10.0, "mean": 10.0, "max": 10.0}
    assert result["turn_rate_max"] == 0 and result["pitch"] == {"min": 0, "max": 0} and result["roll_max"] == 0
    assert result["created"] is True and result["replaced"] is False
    assert result["scene"] == {"frame_start": 1, "frame_end": 241, "fps": FPS}
    first, middle, last = _poses(call, "Straight", [1, 121, 241])
    assert first[0] == pytest.approx([0, 0, 5], abs=1e-4) and last[0] == pytest.approx([100, 0, 5], abs=1e-4)
    assert middle[0] == pytest.approx([50, 0, 5], abs=1e-4)
    for pose in (first, middle, last):
        assert pose[1] == pytest.approx([1, 0, 0], abs=1e-5) and pose[3] == pytest.approx([0, 0, 1], abs=1e-5)
    assert _python(call, "__result__ = [bpy.context.scene.camera.name, bpy.data.cameras['Straight'].lens]") == [
        "Straight",
        35,
    ]


def test_smoothing_rounds_a_corner_but_the_ends_stay_on_their_waypoints(call, empty):
    corner = [{"t": 0, "xyz": [0, 0, 5]}, {"t": 5, "xyz": [50, 0, 5]}, {"t": 10, "xyz": [50, 50, 5]}]
    sharp = _fly(call, camera="Sharp", position=corner, smoothing=0)
    soft = _fly(call, camera="Soft", position=corner, smoothing=1.0)
    assert sharp["turn_rate_max"] > soft["turn_rate_max"] and sharp["speed"]["max"] == pytest.approx(10, abs=0.01)
    start, end = _poses(call, "Soft", [1, 241])
    assert start[0] == pytest.approx([0, 0, 5], abs=1e-3) and end[0] == pytest.approx([50, 50, 5], abs=1e-3)
    midway = _poses(call, "Soft", [121])[0][0]
    assert midway[0] < 50 and midway[1] > 0  # it cuts the corner: already turning north before x reaches 50


def _heading_changes(poses):
    yaws = [math.atan2(p[1][1], p[1][0]) for p in poses]
    steps = [math.degrees((b - a + math.pi) % (2 * math.pi) - math.pi) for a, b in zip(yaws, yaws[1:], strict=False)]
    return steps


@pytest.mark.parametrize("side", [1, -1], ids=["left", "right"])
def test_a_u_turn_keeps_turning_the_same_way_with_no_flip(call, empty, side):
    # A right turn goes through the heading where Blender's quaternion changes sign (w passes 0): that is the
    # case a naive conversion gets wrong, so both directions are flown.
    path = _line([0, 0, 5], [60, 0, 5], [60, 12 * side, 5], [0, 12 * side, 5], step=3)
    result = _fly(call, camera="UTurn", position=path, smoothing=0.6, look_ahead=0.5)
    poses = _poses(call, "UTurn", range(result["frames"]["start"], result["frames"]["end"] + 1))
    steps = [step * side for step in _heading_changes(poses)]
    assert 150 < sum(steps) < 200  # a half turn
    assert all(step > -0.5 for step in steps), "the heading never goes back"
    assert max(steps) < 8 and result["turn_rate_max"] < 8 * FPS  # smooth: no jump between frames
    quats = [pose[2] for pose in poses]
    assert all(sum(a * b for a, b in zip(p, q, strict=True)) > 0.9 for p, q in zip(quats, quats[1:], strict=False))
    assert all(pose[3][2] > 0.99 for pose in poses)  # still upright throughout


def test_a_steep_dive_to_nearly_vertical_stays_continuous(call, empty):
    result = _fly(
        call,
        camera="Dive",
        position=[{"t": 0, "xyz": [0, 0, 80]}, {"t": 4, "xyz": [0, 0, 6]}],
        target=[{"t": 0, "xyz": [30, 0, 2]}, {"t": 4, "xyz": [0.3, 0, 0]}],
        smoothing=0,
    )
    assert result["pitch"]["min"] < -85
    poses = _poses(call, "Dive", range(1, 98))
    quats = [pose[2] for pose in poses]
    for p, q in zip(quats, quats[1:], strict=False):
        assert sum(a * b for a, b in zip(p, q, strict=True)) > 0.98  # no sudden swing between frames
    assert all(abs(math.sqrt(sum(c * c for c in q)) - 1) < 1e-4 for q in quats)


def test_a_path_through_a_box_names_the_frames_that_come_within_the_margin(call, empty):
    _python(
        call, _SCENE + "cube('Pylon', (45, 0, 5), size=10)\ncube('Faraway', (45, 300, 5), size=10)\n__result__ = True"
    )
    result = _fly(
        call,
        camera="Through",
        position=[{"t": 0, "xyz": [0, 0, 5]}, {"t": 10, "xyz": [100, 0, 5]}],
        smoothing=0,
        clearance={"objects": ["Pylon", "Faraway"], "margin": 2},
    )
    expected = [i + 1 for i in range(241) if 38 < i * 10 / 24 < 52]  # frames whose x is within 2 m of the box (40..50)
    clearance = result["clearance"]
    assert [item["name"] for item in clearance["violations"]] == ["Pylon"]
    hit = clearance["violations"][0]
    assert hit["kind"] == "object" and hit["count"] == len(expected) == 33
    assert hit["frames"] == expected[:20] and hit["at_frame"] in range(49, 109) or hit["min_distance"] == 0
    assert hit["min_distance"] == 0 and 40 * 24 / 10 + 1 <= hit["at_frame"] <= 50 * 24 / 10 + 1
    assert clearance["nearest"]["name"] == "Pylon" and clearance["nearest"]["distance"] == 0
    assert hit["seconds"] == pytest.approx((expected[0] - 1) / FPS, abs=1e-3)
    # With a margin that the path keeps, nothing is reported; a camera never counts against itself.
    clear = _fly(
        call,
        camera="Through",
        position=[{"t": 0, "xyz": [0, 20, 5]}, {"t": 10, "xyz": [100, 20, 5]}],
        clearance={"objects": ["Pylon", "Through"], "margin": 2},
    )
    assert clear["clearance"]["violations"] == [] and clear["clearance"]["nearest"]["distance"] == pytest.approx(
        15, abs=0.1
    )


def test_a_surface_and_the_water_are_checked_on_every_frame(call, empty):
    _python(
        call,
        _SCENE
        + "grid('Ground', 100, 20, lambda x, y: 0.0)\ngrid('Hill', 100, 20, lambda x, y: 10.0 if abs(x) < 15 else 0.0, (0, 60, 0))\n__result__ = True",
    )
    result = _fly(
        call,
        camera="Low",
        position=[{"t": 0, "xyz": [-40, 0, 12]}, {"t": 4, "xyz": [40, 0, 3]}],
        smoothing=0,
        clearance={"surfaces": ["Ground"], "water_level": -3, "margin": 5},
    )
    clearance = result["clearance"]
    names = {(item["kind"], item["name"]) for item in clearance["violations"]}
    assert names == {("surface", "Ground")}  # the water stays 6 m below, the margin is 5: only the ground is too close
    ground = clearance["violations"][0]
    assert ground["min_distance"] == pytest.approx(3.0, abs=0.01) and ground["at_frame"] == result["frames"]["end"]
    assert clearance["lowest_above_surface"] == {"height": 3.0, "name": "Ground", "frame": result["frames"]["end"]}
    assert clearance["lowest_above_water"] == 6.0
    water = _fly(
        call,
        camera="Low",
        position=[{"t": 0, "xyz": [0, 0, 8]}, {"t": 2, "xyz": [0, 0, 1]}],
        smoothing=0,
        clearance={"water_level": 0, "margin": 2},
    )
    hit = water["clearance"]["violations"][0]
    assert hit["kind"] == "water" and hit["min_distance"] == pytest.approx(1.0, abs=0.01)
    assert hit["frames"][0] == next(i + 1 for i in range(49) if 8 - i * 7 / 48 < 2)


def test_a_flight_that_breaks_a_limit_or_a_required_clearance_changes_nothing(call, empty):
    _python(call, _SCENE + "cube('Pylon', (45, 0, 5), size=10)\n__result__ = True")
    before = _python(call, "s = bpy.context.scene\n__result__ = [s.frame_start, s.frame_end, s.render.fps, s.camera]")
    fast = [{"t": 0, "xyz": [0, 0, 5]}, {"t": 5, "xyz": [100, 0, 5]}]  # 20 m/s
    with pytest.raises(protocol.BridgeError, match=r"max_speed 15 m/s is exceeded: 20\.00 at frame \d+") as error:
        _fly(call, camera="Refused", position=fast, smoothing=0, limits={"max_speed": 15, "max_turn_rate": 1000})
    assert "no keys were made" in str(error.value)
    with pytest.raises(protocol.BridgeError, match="within 3 m of 1 object"):
        _fly(
            call,
            camera="Refused",
            position=fast,
            smoothing=0,
            clearance={"objects": ["Pylon"], "margin": 3, "fail": True},
        )
    assert _python(call, "__result__ = 'Refused' in bpy.data.objects or 'Refused' in bpy.data.cameras") is False
    after = _python(call, "s = bpy.context.scene\n__result__ = [s.frame_start, s.frame_end, s.render.fps, s.camera]")
    assert after == before
    ok = _fly(call, camera="Refused", position=fast, smoothing=0, limits={"max_speed": 25, "max_pitch": 5})
    assert ok["speed"]["max"] == pytest.approx(20, abs=0.01)


def test_running_it_again_replaces_its_own_keys_and_gives_the_same_ones(call, empty):
    arguments = {
        "camera": "Again",
        "position": _line([0, 0, 5], [30, 10, 8], [60, -10, 6], step=2),
        "target": _line([20, 0, 0], [40, 0, 0], step=4),
        "smoothing": 0.5,
    }
    first = _fly(call, **arguments)
    keys = _keys(call, "Again")
    assert keys["name"] == "AgainFlight" and keys["mark"] == "camera-flight"
    again = _fly(call, **arguments)
    assert again["created"] is False and again["replaced"] is True and again["key_hash"] == first["key_hash"]
    assert _keys(call, "Again") == keys  # same inputs, same keys, and no second action left behind
    changed = _fly(call, **{**arguments, "position": _line([0, 0, 5], [30, 10, 8], [60, -10, 9], step=2)})
    assert changed["key_hash"] != first["key_hash"] and _keys(call, "Again")["actions"] == keys["actions"]


def test_animation_it_did_not_make_is_not_replaced_unless_asked(call, empty):
    _python(
        call,
        _SCENE
        + "cam = camera('Mine', (0, 0, 0), (90, 0, 0))\ncam.keyframe_insert('location', frame=1)\ncam.location.x = 4\ncam.keyframe_insert('location', frame=10)\n__result__ = True",
    )
    path = [{"t": 0, "xyz": [0, 0, 5]}, {"t": 2, "xyz": [10, 0, 5]}]
    with pytest.raises(protocol.BridgeError, match="animation this recipe did not make"):
        _fly(call, camera="Mine", position=path)
    assert _python(call, "__result__ = list(bpy.data.objects['Mine'].animation_data.action.frame_range)") == [1, 10]
    replaced = _fly(call, camera="Mine", position=path, replace_other_keys=True)
    assert replaced["replaced"] is True and replaced["created"] is False
    assert _keys(call, "Mine")["mark"] == "camera-flight"


def test_roll_banks_the_camera_about_the_view_axis(call, empty):
    result = _fly(
        call,
        camera="Bank",
        position=[{"t": 0, "xyz": [0, 0, 5]}, {"t": 4, "xyz": [40, 0, 5]}],
        roll=[{"t": 0, "degrees": 0}, {"t": 2, "degrees": 30}, {"t": 4, "degrees": 30}],
        smoothing=0,
    )
    assert result["roll_max"] == pytest.approx(30, abs=0.01)
    level, banked = _poses(call, "Bank", [1, 97])
    assert level[3][2] == pytest.approx(1, abs=1e-4)
    assert banked[3][2] == pytest.approx(math.cos(math.radians(30)), abs=1e-3)  # the camera's up tilts by 30 degrees
    assert banked[1] == pytest.approx([1, 0, 0], abs=1e-4)  # without changing where it looks


def test_a_target_path_and_look_ahead_aim_differently(call, empty):
    position = [{"t": 0, "xyz": [0, 0, 5]}, {"t": 4, "xyz": [40, 0, 5]}]
    fixed = _fly(call, camera="Aimed", position=position, target=[{"t": 0, "xyz": [20, 30, 5]}], smoothing=0)
    assert fixed["turn_rate_max"] > 0
    poses = _poses(call, "Aimed", [1, 49, 97])
    assert poses[0][1] == pytest.approx([20 / math.hypot(20, 30), 30 / math.hypot(20, 30), 0], abs=1e-4)
    assert poses[1][1] == pytest.approx([0, 1, 0], abs=1e-4)  # abeam of the point it watches
    ahead = _fly(call, camera="Ahead", position=position, smoothing=0)
    assert ahead["turn_rate_max"] == 0


def test_the_preview_is_one_png_of_evenly_spaced_frames_and_leaves_the_scene_as_it_was(call, empty, tmp_path):
    _python(call, _SCENE + "cube('Pylon', (20, 0, 3), size=4)\n__result__ = True")
    before = _python(
        call, "s = bpy.context.scene\n__result__ = [s.render.engine, s.render.resolution_x, s.render.resolution_y]"
    )
    target = tmp_path / "sheets" / "flight.png"
    result = _fly(
        call,
        camera="Seen",
        position=[{"t": 0, "xyz": [0, -20, 4]}, {"t": 3, "xyz": [40, -20, 6]}],
        smoothing=0,
        preview={"path": str(target), "frames": 6, "width": 80},
    )
    sheet = result["preview"]
    assert sheet["path"] == str(target) and sheet["columns"] == 4 and sheet["size"] == [320, 90]
    assert sheet["frames"] == [1, 15, 30, 44, 59, 73]  # first and last included, the rest evenly between
    data = target.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", data[16:24]) == (320, 90)
    assert (
        _python(
            call, "s = bpy.context.scene\n__result__ = [s.render.engine, s.render.resolution_x, s.render.resolution_y]"
        )
        == before
    )
    assert (
        _python(call, "__result__ = [i.name for i in bpy.data.images if i.name != 'Render Result']") == []
    )  # no temporary images


def test_a_preview_with_no_path_comes_back_as_a_picture_and_leaves_no_file(call, empty, tmp_path):
    _python(call, _SCENE + "cube('Pylon', (20, 0, 3), size=4)\n__result__ = True")
    result = _fly(
        call,
        camera="Seen",
        position=[{"t": 0, "xyz": [0, -20, 4]}, {"t": 3, "xyz": [40, -20, 6]}],
        smoothing=0,
        preview={"frames": 6, "width": 80},
    )
    sheet = result["preview"]
    assert sheet["path"] is None and sheet["size"] == [320, 90] and "inline_skipped" not in sheet
    data = base64.b64decode(sheet["png_base64"])
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", data[16:24]) == (320, 90)
    assert (
        _python(call, "__result__ = [i.name for i in bpy.data.images if i.name != 'Render Result']") == []
    )  # no temporary images
    assert not list(pathlib.Path(tempfile.gettempdir()).glob("flight-preview-*"))  # nor a leftover folder


def test_a_preview_with_a_path_is_a_file_and_inline_adds_the_same_picture(call, empty, tmp_path):
    _python(call, _SCENE + "cube('Pylon', (20, 0, 3), size=4)\n__result__ = True")
    target = tmp_path / "flight.png"
    position = [{"t": 0, "xyz": [0, -20, 4]}, {"t": 2, "xyz": [30, -20, 6]}]
    plain = _fly(call, camera="Seen", position=position, preview={"path": str(target), "frames": 4, "width": 64})
    assert "png_base64" not in plain["preview"]  # a file is a file unless a picture is asked for
    both = _fly(
        call, camera="Seen", position=position, preview={"path": str(target), "inline": True, "frames": 4, "width": 64}
    )
    assert base64.b64decode(both["preview"]["png_base64"]) == target.read_bytes()
    assert both["preview"]["path"] == str(target)


def test_a_preview_that_goes_nowhere_is_refused(call, empty):
    position = [{"t": 0, "xyz": [0, -20, 4]}, {"t": 2, "xyz": [30, -20, 6]}]
    with pytest.raises(protocol.BridgeError, match="needs a path, or inline true"):
        _fly(call, camera="Seen", position=position, preview={"inline": False})


def test_blender_render_animation_accepts_the_range_the_flight_sets(call, empty, tmp_path):
    _python(
        call,
        _SCENE
        + "cube('Pylon', (10, 0, 3), size=4)\nbpy.context.scene.render.resolution_x = 64\nbpy.context.scene.render.resolution_y = 36\n__result__ = True",
    )
    _fly(call, camera="Reel", position=[{"t": 0, "xyz": [0, -20, 4]}, {"t": 0.5, "xyz": [20, -20, 4]}], smoothing=0)
    assert _python(call, "s = bpy.context.scene\n__result__ = [s.frame_start, s.frame_end]") == [1, 13]
    rendered = call("render_animation", output_path=str(tmp_path / "reel_"), engine="CYCLES", samples=1, denoise=False)
    assert rendered["frame_range"] == [1, 13]
    assert len(list(tmp_path.glob("reel_*.png"))) == 13


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"position": [{"t": 0, "xyz": [0, 0, 0]}]}, "too short"),
        ({"position": [{"t": 0, "xyz": [0, 0, 0]}, {"t": 0, "xyz": [1, 0, 0]}]}, "times must rise"),
        ({"position": [{"t": 0, "xyz": [0, 0, 0]}, {"t": 0.01, "xyz": [1, 0, 0]}]}, "under one frame"),
        ({"position": [{"t": 0, "xyz": [0, 0, 0]}, {"t": 500, "xyz": [1, 0, 0]}]}, "over the limit of 5000"),
        ({"position": [{"t": 0, "xyz": [0, 0]}, {"t": 1, "xyz": [1, 0, 0]}]}, "xyz"),
        (
            {"position": [{"t": 0, "xyz": [0, 0, 0]}, {"t": 1, "xyz": [1, 0, 0]}], "clearance": {"objects": ["Nope"]}},
            "Not an object or collection: Nope",
        ),
        (
            {"position": [{"t": 0, "xyz": [0, 0, 0]}, {"t": 1, "xyz": [1, 0, 0]}], "preview": {"path": "/tmp/x.jpg"}},
            "must be a .png",
        ),
        ({"position": [{"t": 0, "xyz": [0, 0, 0]}, {"t": 1, "xyz": [1, 0, 0]}], "camera": "Cube"}, "is not a camera"),
    ],
)
def test_bad_input_is_refused_and_changes_nothing(call, empty, arguments, message):
    _python(call, _SCENE + "cube('Cube', (0, 0, 0))\n__result__ = True")
    before = _python(call, "__result__ = [len(bpy.data.objects), len(bpy.data.actions), bpy.context.scene.frame_end]")
    with pytest.raises(protocol.BridgeError, match=message):
        _fly(call, **arguments)
    assert (
        _python(call, "__result__ = [len(bpy.data.objects), len(bpy.data.actions), bpy.context.scene.frame_end]")
        == before
    )
