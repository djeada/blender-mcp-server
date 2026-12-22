"""gameplay-motion against a real Blender, on a stick figure whose every movement is written here.

The figure is 1.8 m tall and faces -Y. Keys are linear at 20 fps over frames 0 to 20, so one second long, and each
expected number follows from the offsets keyed below.
"""

import json

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run
from tests.integration.test_scene_query import _WIPE

_FIGURE = """
import math
from mathutils import Vector
scene = bpy.context.scene
scene.render.fps, scene.render.fps_base = 20, 1.0
for action in list(bpy.data.actions):
    bpy.data.actions.remove(action)
bpy.ops.object.armature_add(location=(0, 0, 0))
rig = bpy.context.object
rig.name = 'Fig'
bpy.ops.object.mode_set(mode='EDIT')
bones = rig.data.edit_bones
root = bones[0]
root.name, root.head, root.tail = 'root', (0, 0, 0), (0, 0, 0.3)
for name, head, tail in (('spine', (0, 0, 1), (0, 0, 1.8)), ('arm', (0.5, 0, 1.4), (0.5, -0.5, 1.4)),
                         ('foot.L', (0.1, 0.05, 0.1), (0.1, -0.15, 0.02))):
    bone = bones.new(name)
    bone.head, bone.tail, bone.parent = head, tail, root
bpy.ops.object.mode_set(mode='OBJECT')

def box(name, low, high):
    x0, y0, z0 = low
    x1, y1, z1 = high
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(x, y, z) for z in (z0, z1) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))], [],
                     [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)])
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    return obj

for name, bone, low, high in (('Legs', 'root', (-0.2, -0.2, 0), (0.2, 0.2, 1)),
                              ('Chest', 'spine', (-0.2, -0.2, 1), (0.2, 0.2, 1.8))):
    part = box(name, low, high)
    part.vertex_groups.new(name=bone).add(list(range(8)), 1.0, 'REPLACE')
    part.modifiers.new('Armature', 'ARMATURE').object = rig
blade = box('Blade', (0.49, -1.2, 1.39), (0.51, -0.4, 1.41))
blade.parent, blade.parent_type, blade.parent_bone = rig, 'BONE', 'arm'
bpy.context.view_layer.update()
blade.matrix_world.identity()

rig.animation_data_create()

def clip(name, keys, turn=None):
    action = bpy.data.actions.new(name)
    action.use_fake_user = True
    rig.animation_data.action = action
    for bone, frames in keys.items():
        pose = rig.pose.bones[bone]
        turn_back = pose.bone.matrix_local.to_3x3().inverted()
        for frame, offset in frames.items():
            pose.location = turn_back @ Vector(offset)
            pose.keyframe_insert('location', frame=frame)
    if turn:
        pose = rig.pose.bones['root']
        pose.rotation_mode = 'XYZ'
        for frame, angle in turn.items():
            pose.rotation_euler = (0, math.radians(angle), 0)
            pose.keyframe_insert('rotation_euler', frame=frame)
    slotted = getattr(action, 'layers', None)
    curves = slotted[0].strips[0].channelbag(action.slots[0]).fcurves if slotted else action.fcurves
    for curve in curves:
        for point in curve.keyframe_points:
            point.interpolation = 'LINEAR'
    for pose in rig.pose.bones:
        pose.location = (0, 0, 0)
        pose.rotation_euler = (0, 0, 0)

clip('thrust', {'arm': {0: (0, 0, 0), 10: (0, -0.6, 0), 20: (0, 0, 0)}})
clip('dash', {'root': {0: (0, 0, 0), 20: (0, -2, 0)}})
clip('spin', {'root': {0: (0, 0, 0), 20: (0, 0, 0)}}, turn={0: 0, 20: 270})
clip('sink', {'root': {0: (0, 0, 0), 10: (0, 0, -0.1), 20: (0, 0, 0)}})
clip('selfcut', {'arm': {0: (0, 0, 0), 10: (-0.5, 0.6, 0), 20: (0, 0, 0)}})
clip('jump', {'arm': {0: (0, 0, 0), 20: (0, -0.4, 0)}})
rig.animation_data.action = None
scene.frame_set(7)
__result__ = True
"""

_STATE = """
rig = bpy.data.objects['Fig']
scene = bpy.context.scene
anim = rig.animation_data
__result__ = [scene.frame_current, anim.action.name if anim and anim.action else None, scene.name, len(bpy.data.scenes),
              [round(v, 6) for b in rig.pose.bones for row in b.matrix_basis for v in row],
              len(bpy.data.objects), len(bpy.data.cameras), len(bpy.data.lights), len(bpy.data.worlds),
              sorted((a.name, len(a.pose_markers), str(a.get('mcp_clip'))) for a in bpy.data.actions)]
"""


def _motion(call, operation="measure", **arguments):
    return _run(call, "gameplay-motion", operation=operation, armature="Fig", **arguments)


@pytest.fixture
def figure(call):
    _python(call, _WIPE)
    _python(call, _FIGURE)


# --- measuring


def test_reach_is_measured_from_the_body_at_the_frame_it_peaks(call, figure):
    before = _python(call, _STATE)
    result = _motion(call, clip="thrust", points=["arm", "Blade"])
    assert result["duration"] == 1.0 and result["samples"] == 21 and result["fps"] == 20
    arm, blade = result["reach"]["arm"], result["reach"]["Blade"]
    assert (arm["forward"], arm["frame"], arm["time"]) == (pytest.approx(1.1, abs=1e-4), 10, 0.5)
    assert arm["height"] == pytest.approx(1.4, abs=1e-4)
    assert blade["forward"] == pytest.approx(1.8, abs=1e-4)  # the blade's far end, 1.2 m ahead, carried 0.6 m
    assert result["seam"]["closed"] is True and result["ground"]["penetration"] == 0
    assert _python(call, _STATE) == before


def test_travel_counts_as_speed_and_not_as_reach(call, figure):
    result = _motion(call, clip="dash", root_motion="root", points=["arm"])
    assert result["root"]["forward"] == pytest.approx(2, abs=1e-4) and result["root"]["left"] == pytest.approx(
        0, abs=1e-4
    )
    assert result["root"]["speed"] == result["root"]["peak_speed"] == pytest.approx(2, abs=1e-3)
    assert result["reach"]["arm"]["forward"] == pytest.approx(0.5, abs=1e-4)
    # The foot rides along with the body, so it slides over the ground the whole way.
    assert result["feet"]["in_place"] is False and result["feet"]["worst_slide"] == pytest.approx(1.8, abs=0.01)


def test_a_turn_past_half_a_circle_is_not_folded(call, figure):
    result = _motion(call, clip="spin", root_motion="root")
    assert result["root"]["turn"] == pytest.approx(270, abs=0.1)


def test_a_seam_and_ground_penetration_name_the_bone_and_the_frame(call, figure):
    seam = _motion(call, clip="jump")["seam"]
    assert seam["closed"] is False and seam["worst_bone"] == "arm" and seam["distance"] == pytest.approx(0.4, abs=1e-4)
    ground = _motion(call, clip="sink")["ground"]
    assert ground["penetration"] == pytest.approx(0.1, abs=1e-4) and ground["frame"] == 10
    assert ground["measured_on"] == "mesh"
    assert _motion(call, clip="sink", ground=-0.2)["ground"]["penetration"] == 0


@pytest.mark.parametrize(("rate", "samples"), [(5, 6), (20, 21), (60, 61), (2.5, 4)])
def test_the_rate_is_the_callers_and_the_last_frame_is_always_sampled(call, figure, rate, samples):
    result = _motion(call, clip="sink", rate=rate)
    assert result["samples"] == samples and result["duration"] == 1.0


def test_a_blade_through_the_body_is_a_warning_with_its_bone(call, figure):
    clear = _motion(call, clip="thrust", equipment=["Blade"])["intersections"][0]
    assert clear["warning"] is False and clear["depth"] == 0
    result = _motion(call, clip="selfcut", equipment=["Blade"])
    cut = result["intersections"][0]
    # The chest capsule has the radius of its corners, 0.2 * sqrt(2); at frame 10 the blade's edge is on its axis.
    assert cut["warning"] is True and cut["bone"] == "spine" and cut["frame"] == 10
    assert cut["depth"] == pytest.approx(0.2828 - 0.01, abs=0.02)
    assert any("approximation" in note for note in result["notes"])
    ignored = _motion(call, clip="selfcut", equipment=["Blade"], ignore_bones=["spine"])["intersections"][0]
    assert ignored["warning"] is False


# --- events


_HIT = {
    "type": "hit",
    "time": 0.45,
    "end_time": 0.55,
    "socket": "arm",
    "volume": {"shape": "capsule", "radius": 0.2, "size": [0.1, 0.8, 0.1], "offset": [0, 0.4, 0]},
}


def test_typed_events_travel_with_an_exported_clip(call, figure, tmp_path):
    events = _motion(call, "events", clip="thrust", events=[_HIT, {"type": "recovery", "frame": 15}])["events"]
    assert [(e["type"], e["frame"], e["time"]) for e in events] == [("hit", 9, 0.45), ("recovery", 15, 0.75)]
    assert events[0]["end_frame"] == 11 and events[0]["end_time"] == 0.55 and events[0]["volume"] == _HIT["volume"]
    path = str(tmp_path / "thrust.json")
    _run(call, "animation-clips", operation="export", clip="thrust", armature="Fig", path=path)
    stored = json.loads((tmp_path / "thrust.json").read_text())["events"]
    assert stored[0]["type"] == "hit" and stored[0]["socket"] == "arm"
    _run(call, "animation-clips", operation="import", clip="copy", armature="Fig", path=path)
    assert _motion(call, clip="copy")["events"] == events


def test_adding_keeps_the_other_events_and_a_moved_marker_loses_only_its_details(call, figure):
    _motion(call, "events", clip="thrust", events=[_HIT])
    added = _motion(call, "events", clip="thrust", events=[{"type": "custom", "name": "whoosh", "frame": 4}])["events"]
    assert [e["name"] for e in added] == ["whoosh", "hit"] and added[1]["socket"] == "arm"
    _python(call, "bpy.data.actions['thrust'].pose_markers['hit'].frame = 12\n__result__ = True")
    moved = _motion(call, clip="thrust")["events"][1]
    assert moved["frame"] == 12 and moved["type"] == "hit" and "socket" not in moved
    assert _motion(call, "events", clip="thrust", events=[], mode="replace")["events"] == []


@pytest.mark.parametrize(
    ("event", "message"),
    [
        ({"type": "boom", "frame": 1}, "type from"),
        ({"type": "hit"}, "either 'frame' or 'time'"),
        ({"type": "hit", "frame": 1, "time": 0.1}, "either 'frame' or 'time'"),
        ({"type": "hit", "frame": 40}, "outside the clip"),
        ({"type": "hit", "frame": 5, "end_frame": 2}, "at or after"),
        ({"type": "hit", "frame": 5, "socket": "tail"}, "no bone or socket"),
        ({"type": "hit", "frame": 5, "volume": {"shape": "sphere"}}, "radius"),
    ],
)
def test_a_bad_event_leaves_the_clip_alone(call, figure, event, message):
    before = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match=message):
        _motion(call, "events", clip="thrust", events=[{"type": "footstep", "frame": 2}, event], mode="replace")
    assert _python(call, _STATE) == before


# --- requirements


def test_a_good_attack_passes_and_each_limit_can_fail_with_evidence(call, figure):
    _motion(call, "events", clip="thrust", events=[_HIT])
    good = {
        "duration": {"min": 0.8, "max": 1.2},
        "loop": True,
        "reach": {"Blade": {"min": 1.7}},
        "penetration": {"max": 0.01},
        "intersection": {"max": 0.02},
        "events": [
            {
                "type": "hit",
                "window": [0.4, 0.6],
                "count": {"min": 1, "max": 1},
                "reach": {"point": "Blade", "min": 1.6},
            }
        ],
    }
    asked = {"clip": "thrust", "points": ["Blade"], "equipment": ["Blade"]}
    result = _motion(call, "validate", requirements=good, **asked)
    assert result["ok"] is True and result["failed"] == [] and len(result["checks"]) == 7
    bad = {
        "duration": {"max": 0.9},
        "loop": False,
        "reach": {"Blade": {"min": 1.9}},
        "events": [
            {"type": "hit", "window": [0.0, 0.2], "reach": {"point": "Blade", "min": 1.0}},
            {"type": "projectile_release"},
        ],
    }
    failed = _motion(call, "validate", requirements=bad, **asked)
    assert failed["failed"] == [
        "duration",
        "loop",
        "reach:Blade",
        "event:hit",
        "event:hit:reach",
        "event:projectile_release",
    ]
    by_name = {check["requirement"]: check for check in failed["checks"]}
    assert by_name["reach:Blade"]["evidence"] == [{"frame": 10, "time": 0.5, "value": pytest.approx(1.8, abs=1e-3)}]
    assert by_name["event:hit"]["evidence"] == [{"frame": 9, "time": 0.45, "value": "hit"}]


def test_a_second_hit_outside_the_window_fails_the_rule(call, figure):
    _motion(call, "events", clip="thrust", events=[_HIT, {"type": "hit", "frame": 18}])
    rule = {"events": [{"type": "hit", "window": [0.4, 0.6]}]}
    check = _motion(call, "validate", clip="thrust", requirements=rule)["checks"][0]
    assert check["ok"] is False and check["actual"] == 1 and [e["frame"] for e in check["evidence"]] == [18]


def test_a_failure_lists_the_frames_that_broke_the_limit(call, figure):
    checks = _motion(call, "validate", clip="sink", requirements={"penetration": {"max": 0.075}})["checks"]
    assert [item["frame"] for item in checks[0]["evidence"]] == [8, 9, 10, 11, 12]
    slide = {"slide": {"max": 0.05}, "speed": {"min": 3}, "turn": {"max": 10}}
    result = _motion(call, "validate", clip="dash", root_motion="root", requirements=slide)
    assert result["failed"] == ["speed", "slide"] and result["checks"][1]["evidence"][0]["point"].startswith("foot.L")


@pytest.mark.parametrize(
    ("requirements", "message"),
    [
        ({"power": {"min": 1}}, "Unknown requirement"),
        ({"reach": {"arm": {"min": 1}}}, "not in 'points'"),
        ({"intersection": {"max": 0}}, "needs 'equipment'"),
        ({"duration": {}}, "takes max and min"),
    ],
)
def test_a_requirement_that_cannot_be_checked_is_refused(call, figure, requirements, message):
    with pytest.raises(protocol.BridgeError, match=message):
        _motion(call, "validate", clip="thrust", requirements=requirements)


def test_the_strip_is_drawn_in_a_scene_of_its_own(call, figure, tmp_path):
    before = _python(call, _STATE)
    path = tmp_path / "strip.png"
    result = _motion(
        call, "validate", clip="sink", requirements={"penetration": {"max": 0.05}}, path=str(path), preview_frames=5
    )
    assert result["preview"]["size"] == [1000, 200] and result["preview"]["frames"] == [0, 5, 10, 15, 20]
    assert path.read_bytes().startswith(b"\x89PNG") and [p.name for p in tmp_path.iterdir()] == ["strip.png"]
    assert _python(call, _STATE) == before
    # The figure is 0.1 m lower in the middle picture, and back where it began in the last. Row 199 is the top.
    first, middle, last = _python(
        call,
        "import numpy as np\ni = bpy.data.images.load(args['p'])\n"
        "p = np.array(i.pixels[:]).reshape(200, 1000, 4)[:185, :, 0]\nbpy.data.images.remove(i)\n"
        "shots = [p[:, n * 200 + 1:(n + 1) * 200] for n in (0, 2, 4)]\n"
        "__result__ = [int(np.flatnonzero((abs(s - s[-1, -1]) > 0.1).any(axis=1)).max()) for s in shots]",
        p=str(path),
    )
    assert abs(first - last) <= 1 and first - middle >= 3


def test_a_generated_attack_reaches_forward_and_agrees_with_animation_check(call):
    _python(call, _WIPE)
    _python(call, "bpy.context.scene.render.fps = 24\n__result__ = True")
    _run(call, "humanoid-base-mesh", name="Hero", detail="low")
    _run(call, "humanoid-rig", object="Hero")
    made = _run(call, "humanoid-motion", armature="Hero_Rig", motion="walk", cycles=2, gaze=False)
    walk = _run(call, "gameplay-motion", armature="Hero_Rig")
    check = _run(call, "animation-check", armature="Hero_Rig")
    assert walk["clip"] == made["action"] and walk["seam"]["closed"] is True
    expected = check["feet"]["suggested_travel_speed"]
    assert walk["feet"]["suggested_travel_speed"] == pytest.approx(expected, rel=0.02)
    assert walk["feet"]["worst_slide"] == pytest.approx(check["feet"]["worst_slide"], abs=0.01)
    _run(call, "humanoid-motion", armature="Hero_Rig", motion="attack", replace=True)
    attack = _run(call, "gameplay-motion", armature="Hero_Rig", points=["hand.R"])
    assert attack["reach"]["hand.R"]["forward"] > 0.3 and [e["name"] for e in attack["events"]].count("impact") >= 1
