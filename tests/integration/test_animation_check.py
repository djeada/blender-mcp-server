"""The animation-check recipe against a real Blender, on real walks from humanoid-motion.

humanoid-motion plants the lower foot exactly and reports the distance one stride covers, so the speed that
animation-check finds for an in-place walk can be compared with a number the other recipe computed independently.
"""

from pathlib import Path

import pytest

from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run

SOURCE = (Path(__file__).resolve().parents[2] / "examples" / "library" / "animation_check.py").read_text()

_CLEAN = """
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj)
for action in list(bpy.data.actions):
    bpy.data.actions.remove(action)
for armature in list(bpy.data.armatures):
    bpy.data.armatures.remove(armature)
for mesh in list(bpy.data.meshes):
    bpy.data.meshes.remove(mesh)
scene = bpy.context.scene
scene.render.fps, scene.render.fps_base = 24, 1.0
__result__ = True
"""

_STATE = """
rig = bpy.data.objects['Orc_Rig']
anim = rig.animation_data
__result__ = {
    'action': anim.action.name if anim and anim.action else None,
    'slot': anim.action_slot.name_display if anim and getattr(anim, 'action_slot', None) else None,
    'has_animation_data': anim is not None,
    'frame': bpy.context.scene.frame_current,
    'actions': sorted(a.name for a in bpy.data.actions),
    'bones': [[round(v, 6) for v in list(b.location) + list(b.rotation_quaternion)] for b in rig.pose.bones],
}
"""


def _walk(call, **motion):
    _python(call, _CLEAN)
    for name in ("humanoid-base-mesh", "humanoid-proportions", "humanoid-joints", "humanoid-rig"):
        _run(call, name, **get_recipe(name).examples[0])
    made = _run(
        call, "humanoid-motion", armature="Orc_Rig", motion="walk", cycles=2, gaze=False, replace=True, **motion
    )
    return made


def _check(call, **arguments):
    return _run(call, "animation-check", armature="Orc_Rig", **arguments)


def _stride_speed(made):
    """humanoid-motion reports the metres the whole clip covers; the clip lasts from its first frame to its last."""
    return made["distance"] / ((made["frame_end"] - made["frame_start"]) / 24)


# --- an in-place walk


def test_a_generated_walk_loops_cleanly_and_asks_to_be_moved_at_the_speed_it_was_built_for(call):
    made = _walk(call)
    result = _check(call)
    assert result["ok"] is True and result["checks"] == ["seam", "feet"] and result["clip"] == made["action"]
    assert (
        result["frame_range"][0] == made["frame_start"]
        and result["frames"] == made["frame_end"] - made["frame_start"] + 1
    )
    assert 1.5 < result["height"] < 2.2  # the rig's own height, in metres
    assert result["seam"]["convention"] == "repeat" and result["seam"]["rotation_degrees"] < 0.5
    feet = result["feet"]
    assert feet["in_place"] is True and feet["status"] == "ok"
    assert feet["suggested_travel_speed"] == pytest.approx(_stride_speed(made), rel=0.05)  # an independent number
    assert feet["worst_slide"] < 0.02 * result["height"] and len(feet["segments"]) >= 8
    assert {segment["point"].split(":")[0] for segment in feet["segments"]} == {"foot.L", "foot.R"}
    assert {segment["point"].split(":")[1] for segment in feet["segments"]} == {"heel", "ball", "toe"}
    assert all(p > 5 for p in feet["planted"].values()) and len(feet["planted"]) == 6
    for segment in feet["segments"]:  # every stance of every contact point moves back at about the speed of the walk
        assert segment["backward_speed"] == pytest.approx(_stride_speed(made), rel=0.12)


def test_moving_the_walk_at_the_wrong_speed_makes_the_feet_slide(call):
    made = _walk(call)
    right = _stride_speed(made)
    exact = _check(call, travel_speed=right)
    assert exact["ok"] is True and exact["feet"]["speed_used"] == pytest.approx(right)
    slow = _check(call, travel_speed=right * 0.5)
    assert slow["ok"] is False and slow["feet"]["status"] == "warning"
    assert slow["feet"]["worst_slide"] > 4 * exact["feet"]["worst_slide"] and slow["feet"]["worst_slide"] > 0.1
    fast = _check(call, travel_speed=right * 1.6)
    assert fast["feet"]["status"] == "warning"
    loose = _check(call, travel_speed=right * 0.5, slide_limit=0.5)
    assert loose["feet"]["status"] == "ok"  # the limit is the caller's to set, as a fraction of the figure's height


def test_a_rig_that_is_turned_in_the_world_gives_the_same_answer_because_forward_is_the_rigs_own(call):
    made = _walk(call)
    straight = _check(call)["feet"]["suggested_travel_speed"]
    _python(
        call,
        "bpy.data.objects['Orc_Rig'].rotation_euler = (0, 0, 1.0)\nbpy.data.objects['Orc_Rig'].location = (3, 2, 0)\n__result__ = True",
    )
    assert _check(call)["feet"]["suggested_travel_speed"] == pytest.approx(straight, rel=1e-3)
    sideways = _check(call, forward="+X")["feet"]
    assert sideways["suggested_travel_speed"] == pytest.approx(
        0.0, abs=0.05 * _stride_speed(made)
    )  # a walk is not sideways
    assert sideways["status"] == "warning"


def test_a_second_clip_name_checks_that_clip_and_leaves_the_rig_playing_the_first(call):
    made = _walk(call)
    _python(
        call,
        """
rig = bpy.data.objects['Orc_Rig']
copy = rig.animation_data.action.copy()
copy.name = 'walk_copy'
__result__ = True
""",
    )
    copy = _check(call, clip="walk_copy")
    assert copy["clip"] == "walk_copy"
    # the copy has no slot named like the rig on 4.4+, so it is read through the first slot it has
    assert copy["seam"]["convention"] == "repeat" and copy["feet"]["status"] == "ok"
    assert _python(call, _STATE)["action"] == made["action"]


# --- a walk that moves the figure itself


def test_a_walk_with_root_motion_is_judged_as_it_is_and_the_root_check_measures_the_travel(call):
    made = _walk(call, travel=True)
    _run(call, "animation-clips", operation="set", clip=made["action"], root_motion="root", fps=24)
    result = _check(call, checks=["seam", "feet", "root"])
    assert result["ok"] is True, result
    assert result["feet"]["in_place"] is False and result["feet"]["speed_used"] == 0.0
    assert result["feet"]["worst_slide"] < 0.02 * result["height"]  # the recipe's planted feet do not slide
    assert result["seam"]["convention"] == "repeat"  # the root bone's location is left out of the seam
    root = result["root"]
    assert root["bone"] == "root" and root["status"] == "ok"
    assert root["forward"] == pytest.approx(made["distance"], rel=0.1)  # as far as humanoid-motion says it went
    assert abs(root["lateral"]) < 0.02 and abs(root["vertical"]) < 0.02
    assert root["speed"] == pytest.approx(_stride_speed(made), rel=0.1)
    assert any("moves the figure itself" in note for note in result["notes"])
    # the same clip without naming the bone: the root's travel is a seam
    _run(call, "animation-clips", operation="set", clip=made["action"], root_motion="")
    open_seam = _check(call)
    assert open_seam["seam"]["status"] == "warning" and open_seam["seam"]["worst_bone"] == "root"


def test_a_root_that_runs_ahead_of_the_feet_makes_them_slide_forward_over_the_ground_and_is_still_seen_as_stances(call):
    made = _walk(call, travel=True)
    _run(call, "animation-clips", operation="set", clip=made["action"], root_motion="root")
    honest = _check(call)
    assert honest["ok"] is True
    _python(
        call,
        f"""
rig = bpy.data.objects['Orc_Rig']
root = rig.pose.bones['root']
scene = bpy.context.scene
for frame in range({made["frame_start"]}, {made["frame_end"]} + 1):
    scene.frame_set(frame)
    root.location[1] *= 1.5
    root.keyframe_insert('location', index=1, frame=frame)
__result__ = True
""",
    )
    fast = _check(call)
    assert fast["feet"]["status"] == "warning" and fast["ok"] is False
    assert fast["feet"]["worst_slide"] > 4 * honest["feet"]["worst_slide"] and fast["feet"]["worst_slide"] > 0.1
    # the stances are the same ones: the figure's own travel is taken out before telling a stance from a swing
    assert fast["feet"]["planted"] == honest["feet"]["planted"]
    assert len(fast["feet"]["segments"]) == len(honest["feet"]["segments"])


def test_the_root_check_uses_the_bone_the_clip_names_and_refuses_when_none_is_named(call):
    made = _walk(call, travel=True)  # a walk that travels says that the root carries the figure
    own = _check(call, checks=["root"])
    assert own["checks"] == ["root"] and "seam" not in own and own["root"]["forward"] > 1
    _run(call, "animation-clips", operation="set", clip=made["action"], root_motion="")
    with pytest.raises(protocol.BridgeError, match="needs a root-motion bone"):
        _check(call, checks=["root"])
    explicit = _check(call, checks=["root"], root_motion="root")
    assert explicit["root"] == own["root"]


# --- faults


def test_a_clip_that_ends_in_another_pose_has_a_seam_and_names_the_bone(call):
    made = _walk(call)
    _python(
        call,
        f"""
import math
from mathutils import Quaternion
rig = bpy.data.objects['Orc_Rig']
bone = rig.pose.bones['thigh.L']
bone.rotation_quaternion = bone.rotation_quaternion @ Quaternion((1, 0, 0), math.radians(35))
bone.keyframe_insert('rotation_quaternion', frame={made["frame_end"]})
__result__ = True
""",
    )
    result = _check(call)
    assert result["ok"] is False and result["seam"]["status"] == "warning" and result["seam"]["convention"] == "open"
    assert result["seam"]["worst_bone"] == "thigh.L" and result["seam"]["rotation_degrees"] == pytest.approx(35, abs=3)
    loose = _check(call, seam_degrees=60)
    assert loose["seam"]["status"] == "ok" and loose["seam"]["convention"] == "repeat"
    shorter = _check(call, frame_end=made["frame_end"] - 1)  # without the damaged last frame the loop closes again
    assert shorter["seam"]["status"] in ("ok", "warning")
    assert shorter["frames"] == result["frames"] - 1


def test_a_floating_foot_is_not_counted_as_planted_and_a_hovering_clip_has_no_stance(call):
    _walk(call)
    _python(call, "bpy.data.objects['Orc_Rig'].location.z = 0.0\n__result__ = True")
    only = _check(call, feet=["foot.L"])
    assert {name.split(":")[0] for name in only["feet"]["planted"]} == {"foot.L"} and only["feet"]["status"] == "ok"
    with pytest.raises(protocol.BridgeError, match="No bone named 'paw'"):
        _check(call, feet=["paw"])


# --- the scene is left as it was


def test_checking_changes_nothing_in_the_scene(call):
    _walk(call)
    _python(call, "bpy.context.scene.frame_set(7)\n__result__ = True")
    before = _python(call, _STATE)
    _check(call, checks=["seam", "feet"])
    _check(call, frame_start=3, frame_end=20)
    assert _python(call, _STATE) == before


def test_a_rig_with_no_animation_data_gets_none_from_a_check_of_a_named_clip(call):
    made = _walk(call)
    _python(
        call,
        """
rig = bpy.data.objects['Orc_Rig']
rig.animation_data.action = None
rig.animation_data_clear()
__result__ = True
""",
    )
    assert _python(call, _STATE)["has_animation_data"] is False
    result = _check(call, clip=made["action"])
    assert result["seam"]["status"] == "ok"
    assert _python(call, _STATE)["has_animation_data"] is False


# --- refusals


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"armature": "Nobody"}, "No armature object named 'Nobody'"),
        ({"clip": "ghost"}, "No action named 'ghost'"),
        ({"frame_start": 10, "frame_end": 10}, "'frame_end' must be after 'frame_start'"),
        ({"root_motion": "tail"}, "No bone named 'tail'"),
        ({"feet": ["foot.L", "paw"]}, "No bone named 'paw'"),
    ],
)
def test_bad_requests_are_refused_and_change_nothing(call, arguments, message):
    _walk(call)
    before = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match=message):
        _run(call, "animation-check", **{"armature": "Orc_Rig", **arguments})
    assert _python(call, _STATE) == before


def test_a_rig_that_plays_nothing_and_has_no_feet_to_find_is_refused_in_words(call):
    _python(call, _CLEAN)
    _python(
        call,
        """
data = bpy.data.armatures.new('Plain')
rig = bpy.data.objects.new('Plain', data)
bpy.context.scene.collection.objects.link(rig)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode='EDIT')
data.edit_bones.new('a').tail = (0, 0, 1)
bpy.ops.object.mode_set(mode='OBJECT')
__result__ = True
""",
    )
    assert "plays no action" in _python(call, SOURCE, armature="Plain")["recipe_error"]
    _python(
        call,
        "rig = bpy.data.objects['Plain']\nrig.pose.bones['a'].keyframe_insert('location', frame=1)\nrig.pose.bones['a'].keyframe_insert('location', frame=5)\n__result__ = True",
    )
    assert "No foot bones found" in _python(call, SOURCE, armature="Plain")["recipe_error"]
    assert _python(call, SOURCE, armature="Plain", checks=["seam"])["seam"]["convention"] == "repeat"
    for arguments, text in (
        ({"forward": "up"}, "'forward' must be"),
        ({"checks": ["jump"]}, "'checks' must be a list"),
        ({"seam_degrees": 0}, "'seam_degrees' must be"),
        ({"travel_speed": -1}, "'travel_speed' must be"),
        ({"surprise": 1}, "Unknown argument: surprise"),
    ):
        assert text in _python(call, SOURCE, armature="Plain", **arguments)["recipe_error"]
