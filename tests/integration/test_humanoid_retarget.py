"""The humanoid-retarget recipe against a real Blender, on real walks from humanoid-motion.

A retarget is judged by the pose the target ends up in: its bones' orientations in armature space, frame by frame,
compared with the source's, not by the numbers the recipe reports.
"""

import re
from pathlib import Path

import pytest

from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run

SOURCE = (Path(__file__).resolve().parents[2] / "examples" / "library" / "humanoid_retarget.py").read_text()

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
scene.frame_set(1)
__result__ = True
"""

# how two rigs stand in each frame asked, bone by bone: the angle between the bones' own axes in armature space, the
# angle between their whole orientations, and how far the bone's head has moved from its rest place
_POSES = """
import math
from mathutils import Vector
first, second = bpy.data.objects[args['a']], bpy.data.objects[args['b']]
mapping = args.get('map', {})
scene = bpy.context.scene
out = {}
for frame in args['frames']:
    scene.frame_set(frame)
    bpy.context.view_layer.update()
    row = {}
    for bone in first.pose.bones:
        other = second.pose.bones.get(mapping.get(bone.name, bone.name))
        if other is None:
            continue
        ya = (bone.matrix.to_3x3() @ Vector((0, 1, 0))).normalized()
        yb = (other.matrix.to_3x3() @ Vector((0, 1, 0))).normalized()
        qa = bone.matrix.to_3x3().normalized().to_quaternion()
        qb = other.matrix.to_3x3().normalized().to_quaternion()
        row[bone.name] = [
            math.degrees(ya.angle(yb)),
            math.degrees(qa.rotation_difference(qb).angle),
            (bone.head - first.data.bones[bone.name].head_local).length,
            (other.head - second.data.bones[other.name].head_local).length,
        ]
    out[str(frame)] = row
__result__ = out
"""

_STATE = """
scene = bpy.context.scene
def animation(rig):
    anim = rig.animation_data
    return [anim.action.name if anim and anim.action else None, anim is not None]
__result__ = {
    'frame': scene.frame_current,
    'actions': sorted(a.name for a in bpy.data.actions),
    'animation': {o.name: animation(o) for o in bpy.data.objects if o.type == 'ARMATURE'},
    'bones': {o.name: [[round(v, 6) for v in list(b.location) + list(b.rotation_quaternion)] for b in o.pose.bones]
              for o in bpy.data.objects if o.type == 'ARMATURE'},
}
"""

_COPY = """
rig = bpy.data.objects[args['rig']]
copy = rig.copy()
copy.data = rig.data.copy()
copy.name = args['name']
copy.location = (args.get('x', 3.0), 0, 0)
copy.animation_data_clear()
bpy.context.scene.collection.objects.link(copy)
if args.get('suffix'):
    for bone in copy.data.bones:
        bone.name = bone.name + args['suffix']
__result__ = [b.name for b in copy.data.bones]
"""


def _retarget(call, **arguments):
    return _run(
        call, "humanoid-retarget", **{"operation": "retarget", "source": "Orc_Rig", "target": "Twin_Rig", **arguments}
    )


def _poses(call, frames, a="Orc_Rig", b="Twin_Rig", **more):
    return _python(call, _POSES, a=a, b=b, frames=list(frames), **more)


def _character(call, name, **options):
    _run(call, "humanoid-base-mesh", name=name, **options)
    _run(call, "humanoid-rig", object=name)


@pytest.fixture
def orc(call):
    """The example orc, rigged with IK and walking in place; no other figure yet."""
    _python(call, _CLEAN)
    for name in ("humanoid-base-mesh", "humanoid-proportions", "humanoid-joints"):
        _run(call, name, **get_recipe(name).examples[0])
    _run(call, "humanoid-rig", object="Orc", ik=True)
    yield _run(call, "humanoid-motion", armature="Orc_Rig", motion="walk", cycles=2, gaze=False, replace=True)
    _python(call, _CLEAN)


@pytest.fixture
def twin(call, orc):
    """The same skeleton again, bone for bone, standing beside the orc."""
    _python(call, _COPY, rig="Orc_Rig", name="Twin_Rig")
    return orc


# --- the same skeleton


def test_a_clip_carried_to_a_copy_of_the_skeleton_gives_the_very_same_pose_in_every_frame(call, twin):
    made = _retarget(call)
    assert made["action"] == "Twin_Rig_Walk" and made["clip"] == "Orc_Rig_Walk" and made["mapped"] == 32
    assert made["rest_correction_degrees"] == 0 and made["scale"] == 1.0 and made["frames"] == twin["frame_end"]
    seen = _poses(call, range(1, twin["frame_end"] + 1, 3))
    for frame, row in seen.items():
        for bone, (axis, whole, moved_a, moved_b) in row.items():
            assert axis < 0.001 and whole < 0.001, (frame, bone, axis, whole)
            assert moved_b == pytest.approx(moved_a, abs=1e-5), (frame, bone)
    local = _python(
        call,
        """
rigs = [bpy.data.objects[n] for n in ('Orc_Rig', 'Twin_Rig')]
sc = bpy.context.scene
out = []
for frame in (1, 9, 20, 33):
    sc.frame_set(frame)
    out.append([[[round(v, 5) for v in list(b.location) + list(b.rotation_quaternion)] for b in rig.pose.bones] for rig in rigs])
__result__ = out
""",
    )
    for source, copy in local:
        for a, b in zip(source, copy, strict=True):
            sign = 1 if sum(x * y for x, y in zip(a[3:], b[3:], strict=True)) >= 0 else -1
            assert [*a[:3], *a[3:]] == pytest.approx([*b[:3], *[sign * v for v in b[3:]]], abs=1e-4)


def test_compare_on_a_copy_finds_nothing_to_report(call, twin):
    report = _retarget(call, operation="compare")
    assert report["mapped"] == 32 and report["unmapped_source"] == [] and report["unmapped_target"] == []
    assert report["canonical"] == {"source_missing": [], "target_missing": []}
    assert report["hierarchy_ok"] is True and report["ok"] is True and report["warnings"] == []
    assert report["height_ratio"] == 1.0 and report["scale"] == 1.0 and report["rest_difference_degrees"] == 0
    assert all(
        row["direction_degrees"] == 0 and row["length_ratio"] == 1.0 and row["parent_ok"] for row in report["bones"]
    )


def test_the_new_action_comes_with_the_clip_data_the_source_had(call, twin):
    source = _run(call, "animation-clips", operation="list", armature="Orc_Rig")["clips"][0]
    _retarget(call)
    clips = {c["name"]: c for c in _run(call, "animation-clips", operation="list", armature="Twin_Rig")["clips"]}
    new = clips["Twin_Rig_Walk"]
    assert new["loop"] is source["loop"] is True and new["fps"] == source["fps"] == 24
    assert new["license"] == source["license"] == "MIT"
    assert (
        new["source"].startswith("retargeted from Orc_Rig 'Orc_Rig_Walk'") and "humanoid-motion walk" in new["source"]
    )
    assert [e["frame"] for e in new["events"]] == [e["frame"] for e in source["events"]] and new["events"]
    assert new["frame_range"] == source["frame_range"]


def test_a_travelling_clip_keeps_naming_the_root_and_the_target_walks_the_same_way(call, orc):
    _run(call, "humanoid-motion", armature="Orc_Rig", motion="walk", cycles=2, gaze=False, replace=True, travel=True)
    _python(call, _COPY, rig="Orc_Rig", name="Twin_Rig")
    made = _retarget(call)
    assert "root" in made["location_bones"] and "hips" in made["location_bones"]
    new = next(
        c
        for c in _run(call, "animation-clips", operation="list", armature="Twin_Rig")["clips"]
        if c["name"] == made["action"]
    )
    assert new["root_motion"] == "root" and new["loop"] is False
    seen = _poses(call, [1, 14, 27, 51])
    for row in seen.values():
        assert row["root"][3] == pytest.approx(row["root"][2], abs=1e-5)  # the root has gone as far
    far = _python(
        call,
        "sc = bpy.context.scene; sc.frame_set(51); __result__ = bpy.data.objects['Twin_Rig'].pose.bones['root'].location[1]",
    )
    assert abs(far) > 1.0


def test_the_source_and_the_scene_are_left_as_they_were(call, twin):
    _python(call, "bpy.context.scene.frame_set(9); __result__ = True")
    before = _python(call, _STATE)
    _retarget(call)
    after = _python(call, _STATE)
    assert after["frame"] == before["frame"] == 9
    assert after["animation"]["Orc_Rig"] == before["animation"]["Orc_Rig"]
    assert after["bones"]["Orc_Rig"] == before["bones"]["Orc_Rig"]
    assert after["actions"] == [*before["actions"], "Twin_Rig_Walk"] or sorted(after["actions"]) == sorted(
        [*before["actions"], "Twin_Rig_Walk"]
    )
    assert after["animation"]["Twin_Rig"][0] == "Twin_Rig_Walk"


def test_the_targets_ik_is_muted_and_named_and_the_clip_is_named_by_the_caller_when_asked(call, twin):
    _python(
        call,
        "[setattr(c, 'mute', False) for b in bpy.data.objects['Twin_Rig'].pose.bones for c in b.constraints]; __result__ = True",
    )
    made = _retarget(call, name="Twin_March")
    assert made["action"] == "Twin_March" and made["muted_ik"] == 4
    assert (
        _python(
            call,
            "__result__ = [c.mute for b in bpy.data.objects['Twin_Rig'].pose.bones for c in b.constraints if c.type == 'IK']",
        )
        == [True] * 4
    )
    for frame, row in _poses(call, [1, 13, 25]).items():  # and with them muted the target is in the pose the clip says
        assert all(axis < 0.001 for axis, *_rest in row.values()), frame
    assert any("Muted 4 IK constraints on 'Twin_Rig'" in note for note in made["notes"])


def test_the_source_goes_on_playing_what_it_played_when_another_clip_is_carried(call, twin):
    _python(
        call,
        """
spare = bpy.data.actions['Orc_Rig_Walk'].copy()
spare.name = 'Orc_Rig_Spare'
bpy.context.scene.frame_set(5)
__result__ = True
""",
    )
    before = _python(call, _STATE)
    assert before["animation"]["Orc_Rig"][0] == "Orc_Rig_Walk"
    made = _retarget(call, clip="Orc_Rig_Spare")
    assert made["clip"] == "Orc_Rig_Spare" and made["action"] == "Twin_Rig_Spare"
    after = _python(call, _STATE)
    assert after["animation"]["Orc_Rig"] == before["animation"]["Orc_Rig"] and after["frame"] == 5
    assert after["bones"]["Orc_Rig"] == before["bones"]["Orc_Rig"]


# --- bodies that differ


def test_a_smaller_body_of_the_same_shape_walks_with_its_hips_scaled_and_its_feet_planted(call, orc):
    _python(call, _CLEAN)
    _character(call, "Big", preset="brute", height=1.8)
    _character(call, "Mini", preset="brute", height=1.35, location=[3, 0, 0])
    _run(call, "humanoid-motion", armature="Big_Rig", motion="walk", cycles=2, gaze=False, replace=True)
    made = _run(call, "humanoid-retarget", operation="retarget", source="Big_Rig", target="Mini_Rig")
    assert made["scale"] == pytest.approx(0.75, abs=0.02) and made["rest_correction_degrees"] < 1.0
    seen = _poses(call, [1, 7, 13, 20, 33], a="Big_Rig", b="Mini_Rig")
    for frame, row in seen.items():
        for bone, (axis, *_rest) in row.items():
            assert axis < 1.0, (frame, bone, axis)  # the same pose
        assert row["hips"][3] == pytest.approx(row["hips"][2] * made["scale"], abs=0.003), frame  # a smaller bob
    big = _run(call, "animation-check", armature="Big_Rig", checks=["feet"])["feet"]
    mini = _run(call, "animation-check", armature="Mini_Rig", checks=["feet"])["feet"]
    assert big["status"] == "ok" and mini["status"] == "ok"
    assert mini["suggested_travel_speed"] == pytest.approx(0.75 * big["suggested_travel_speed"], rel=0.06)
    # at the big figure's speed the small one's feet slide: the clip is for the body it is moved with
    carried = _run(
        call, "animation-check", armature="Mini_Rig", checks=["feet"], travel_speed=big["suggested_travel_speed"]
    )
    assert carried["feet"]["status"] == "warning"


def test_travel_is_scaled_and_an_explicit_scale_overrides_it(call, orc):
    _python(call, _CLEAN)
    _character(call, "Big", preset="brute", height=1.8)
    _character(call, "Mini", preset="brute", height=1.35, location=[3, 0, 0])
    _run(call, "humanoid-motion", armature="Big_Rig", motion="walk", cycles=2, gaze=False, replace=True, travel=True)
    auto = _run(call, "humanoid-retarget", operation="retarget", source="Big_Rig", target="Mini_Rig")
    run = "sc = bpy.context.scene; sc.frame_set(51); __result__ = bpy.data.objects['{}'].pose.bones['root'].location[1]"
    far_big = _python(call, run.format("Big_Rig"))
    far_auto = _python(call, run.format("Mini_Rig"))
    assert far_auto == pytest.approx(far_big * auto["scale"], rel=0.01) and abs(far_big) > 1.0
    _run(
        call,
        "humanoid-retarget",
        operation="retarget",
        source="Big_Rig",
        target="Mini_Rig",
        scale=1.0,
        replace=True,
        name="Mini_Rig_Same",
    )
    assert _python(call, run.format("Mini_Rig")) == pytest.approx(far_big, rel=0.01)
    _run(
        call,
        "humanoid-retarget",
        operation="retarget",
        source="Big_Rig",
        target="Mini_Rig",
        scale=0.5,
        replace=True,
        name="Mini_Rig_Half",
    )
    assert _python(call, run.format("Mini_Rig")) == pytest.approx(far_big * 0.5, rel=0.01)


def test_a_slender_body_with_other_proportions_is_compared_and_gets_the_same_motion(call, twin):
    _character(call, "Elf", preset="slender", height=1.5, location=[6, 0, 0])
    report = _run(call, "humanoid-retarget", source="Orc_Rig", target="Elf_Rig")
    assert report["mapped"] == 24 and report["height_ratio"] == pytest.approx(1.5 / 1.8, abs=0.03)
    controls = report["unmapped_source"]
    assert len(controls) == 8 and all("_ik." in n or "_pole." in n for n in controls)  # the IK controls the elf lacks
    assert report["canonical"] == {"source_missing": [], "target_missing": []} and report["ok"] is True
    assert max(row["length_ratio"] for row in report["bones"]) > min(
        row["length_ratio"] for row in report["bones"]
    )  # not a scaled copy
    made = _run(call, "humanoid-retarget", operation="retarget", source="Orc_Rig", target="Elf_Rig")
    assert made["rest"] == "match"
    seen = _poses(call, [1, 7, 13, 20], b="Elf_Rig")
    for frame, row in seen.items():
        for bone, (axis, *_rest) in row.items():
            assert axis < 0.01, (frame, bone, axis)  # with rest match every bone points where the source's does


def test_a_target_with_its_arms_down_is_driven_by_a_source_with_its_arms_out_and_ends_in_the_same_pose(call, twin):
    _python(call, _APOSE, rig="Twin_Rig", degrees=40)
    report = _run(call, "humanoid-retarget", source="Orc_Rig", target="Twin_Rig")
    arms = {row["target"]: row for row in report["bones"]}
    assert arms["upper_arm.L"]["direction_degrees"] == pytest.approx(40, abs=1.0)
    assert arms["upper_arm.R"]["direction_degrees"] == pytest.approx(40, abs=1.0)
    assert arms["thigh.L"]["direction_degrees"] < 1.0
    assert report["rest_difference_degrees"] == pytest.approx(40, abs=1.0)
    assert report["worst_bone"] in {"upper_arm.L", "upper_arm.R", "forearm.L", "forearm.R", "hand.L", "hand.R"}
    assert any("rest more than 10 degrees apart" in warning for warning in report["warnings"])
    made = _retarget(call)
    assert made["rest_correction_degrees"] == pytest.approx(40, abs=1.0)
    for frame, row in _poses(call, [1, 7, 13, 25]).items():
        for bone in ("upper_arm.L", "upper_arm.R", "forearm.L", "hand.R", "thigh.L", "shin.R", "head"):
            assert row[bone][0] < 0.05, (frame, bone, row[bone])  # the arms swing where the source's arms swing


def test_keeping_the_targets_rest_adds_the_clips_turns_to_it_and_so_misses_the_pose_by_the_rest_difference(call, twin):
    _python(call, _APOSE, rig="Twin_Rig", degrees=40)
    made = _retarget(call, rest="keep")
    assert made["rest"] == "keep" and made["rest_correction_degrees"] == 0
    seen = _poses(call, [1, 7, 13, 25])
    misses = [row["upper_arm.L"][0] for row in seen.values()]
    assert any(25 < miss < 55 for miss in misses), misses  # off by about the 40 degrees of rest difference
    assert all(
        row["thigh.L"][0] < 0.05 and row["spine"][0] < 0.05 for row in seen.values()
    )  # where rests agree it makes no difference


_APOSE = """
import math
from mathutils import Matrix, Vector
rig = bpy.data.objects[args['rig']]
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode='EDIT')
try:
    for side, sign in (('L', 1), ('R', -1)):
        pivot = rig.data.edit_bones['upper_arm.' + side].head.copy()
        turn = Matrix.Translation(pivot) @ Matrix.Rotation(sign * math.radians(args['degrees']), 4, 'Y') @ Matrix.Translation(-pivot)
        chain = [n for n in ('upper_arm.' + side, 'forearm.' + side, 'hand.' + side, 'thumb.' + side) if n in rig.data.edit_bones]
        for name in chain:
            rig.data.edit_bones[name].use_connect = False
        for name in chain:
            rig.data.edit_bones[name].transform(turn, scale=False, roll=True)
finally:
    bpy.ops.object.mode_set(mode='OBJECT')
bpy.context.view_layer.update()
__result__ = True
"""


# --- bone maps


def test_a_skeleton_with_other_names_is_driven_through_a_bone_map(call, orc):
    names = _python(call, _COPY, rig="Orc_Rig", name="Foreign_Rig", suffix="_t")
    mapping = {name[: -len("_t")]: name for name in names}
    plain = _run(call, "humanoid-retarget", source="Orc_Rig", target="Foreign_Rig")
    assert plain["mapped"] == 0 and plain["ok"] is False
    assert any("No bone has a partner" in warning for warning in plain["warnings"])
    with pytest.raises(protocol.BridgeError, match="No bone has a partner"):
        _run(call, "humanoid-retarget", operation="retarget", source="Orc_Rig", target="Foreign_Rig")
    report = _run(call, "humanoid-retarget", source="Orc_Rig", target="Foreign_Rig", bone_map=mapping)
    assert report["mapped"] == 32 and report["ok"] is True and report["unmapped_target"] == []
    made = _run(
        call, "humanoid-retarget", operation="retarget", source="Orc_Rig", target="Foreign_Rig", bone_map=mapping
    )
    assert made["mapped"] == 32 and made["action"] == "Foreign_Rig_Walk"
    seen = _poses(call, [1, 9, 20], b="Foreign_Rig", map=mapping)
    assert all(axis < 0.001 for row in seen.values() for axis, *_rest in row.values())
    _run(call, "humanoid-motion", armature="Orc_Rig", motion="walk", cycles=2, gaze=False, replace=True, travel=True)
    _run(
        call,
        "humanoid-retarget",
        operation="retarget",
        source="Orc_Rig",
        target="Foreign_Rig",
        bone_map=mapping,
        replace=True,
    )
    clips = _run(call, "animation-clips", operation="list", armature="Foreign_Rig")["clips"]
    assert [c["root_motion"] for c in clips] == [
        "root_t"
    ]  # the root carries the figure on the target too, under its name there


def test_a_bone_the_target_lacks_is_left_out_and_said_so_and_a_map_can_rename_one(call, twin):
    _python(call, "bpy.data.objects['Twin_Rig'].data.bones['toe.L'].name = 'toe_left'; __result__ = True")
    report = _run(call, "humanoid-retarget", source="Orc_Rig", target="Twin_Rig")
    assert report["unmapped_source"] == ["toe.L"] and report["unmapped_target"] == ["toe_left"]
    assert report["canonical"]["target_missing"] == ["toe.L"] and report["ok"] is False
    made = _retarget(call)
    assert any("toe.L" in note and "left out" in note for note in made["notes"])
    _run(
        call,
        "humanoid-retarget",
        operation="retarget",
        source="Orc_Rig",
        target="Twin_Rig",
        bone_map={"toe.L": "toe_left"},
        replace=True,
        name="Twin_Again",
    )
    fixed = _run(call, "humanoid-retarget", source="Orc_Rig", target="Twin_Rig", bone_map={"toe.L": "toe_left"})
    assert fixed["ok"] is True and fixed["mapped"] == 32


def test_compare_notices_parents_that_do_not_correspond(call, twin):
    _python(
        call,
        """
rig = bpy.data.objects['Twin_Rig']
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode='EDIT')
rig.data.edit_bones['hand.L'].parent = rig.data.edit_bones['upper_arm.L']
bpy.ops.object.mode_set(mode='OBJECT')
__result__ = True
""",
    )
    report = _run(call, "humanoid-retarget", source="Orc_Rig", target="Twin_Rig")
    assert report["hierarchy_ok"] is False and report["ok"] is False
    assert any("parents of hand.L" in warning for warning in report["warnings"])
    assert [row["target"] for row in report["bones"] if not row["parent_ok"]] == ["hand.L"]


# --- refusals and what they leave alone


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"operation": "retarget", "target": "Orc_Rig"}, "must be different armatures"),
        ({"operation": "retarget", "target": "Ghost"}, "No armature object named 'Ghost' for the target"),
        ({"operation": "retarget", "source": "Orc"}, "No armature object named 'Orc' for the source"),
        ({"operation": "retarget", "clip": "ghost"}, "No action named 'ghost'"),
        ({"operation": "retarget"}, "already plays 'Twin_Rig_Old'; pass replace to replace it"),
        (
            {"operation": "retarget", "replace": True, "name": "Orc_Rig_Walk"},
            "Another action is already named 'Orc_Rig_Walk'",
        ),
        (
            {"operation": "retarget", "bone_map": {"ghost": "hips"}},
            "names a source bone that 'Orc_Rig' does not have: 'ghost'",
        ),
        (
            {"operation": "retarget", "bone_map": {"hips": "ghost"}},
            "names a target bone that 'Twin_Rig' does not have: 'ghost'",
        ),
        (
            {"operation": "retarget", "bone_map": {"hips": "hips", "spine": "hips"}},
            "sends two source bones to one target bone",
        ),
        ({"operation": "compare", "bone_map": {"hips": "ghost"}}, "names a target bone"),
    ],
)
def test_a_refused_retarget_changes_nothing(call, twin, arguments, message):
    _python(
        call,
        """
rig = bpy.data.objects['Twin_Rig']
rig.pose.bones['hips'].location = (0, 0, 0.01)
rig.pose.bones['hips'].keyframe_insert('location', frame=1)
rig.animation_data.action.name = 'Twin_Rig_Old'
__result__ = True
""",
    )
    before = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match=re.escape(message) if "(" in message else message):
        _retarget(call, **arguments)
    assert _python(call, _STATE) == before


def test_a_clip_that_keys_nothing_the_target_has_is_refused(call, twin):
    _python(
        call,
        """
import bpy
rig = bpy.data.objects['Orc_Rig']
action = bpy.data.actions.new('Elsewhere')
rig.animation_data_create().action = action
rig.pose.bones['hips'].location = (0, 0, 0.1)
rig.pose.bones['hips'].keyframe_insert('location', frame=1)
rig.animation_data.action = bpy.data.actions['Orc_Rig_Walk']
__result__ = list(action.fcurves) if hasattr(action, 'fcurves') else True
""",
    )
    _python(
        call,
        "d = bpy.data.objects['Twin_Rig'].data.bones; [setattr(b, 'name', b.name + '_x') for b in list(d) if b.name == 'hips']; __result__ = True",
    )
    with pytest.raises(protocol.BridgeError, match="keys none of the bones that have a partner"):
        _retarget(call, clip="Elsewhere")


def test_replace_swaps_the_targets_own_clip_for_the_new_one(call, twin):
    _retarget(call)
    with pytest.raises(protocol.BridgeError, match="already plays 'Twin_Rig_Walk'"):
        _retarget(call)
    made = _retarget(call, replace=True)
    assert made["action"] == "Twin_Rig_Walk"
    state = _python(call, _STATE)
    assert state["actions"].count("Twin_Rig_Walk") == 1 and state["animation"]["Twin_Rig"][0] == "Twin_Rig_Walk"
    assert [name for name in state["actions"] if name.startswith("Twin_Rig_Walk.")] == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"rest": "both"},
        {"scale": 0},
        {"scale": 101},
        {"scale": "big"},
        {"replace": "yes"},
        {"operation": "bake"},
        {"bone_map": {"a": 3}},
    ],
)
def test_arguments_the_schema_does_not_allow_are_rejected_before_anything_runs(call, twin, arguments):
    before = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError) as error:
        _retarget(call, **arguments)
    assert error.value.code == "invalid_arguments"
    assert _python(call, _STATE) == before


# --- a retargeted clip is a clip like any other


def test_a_retargeted_clip_exports_imports_and_renders_as_sprites(call, orc, tmp_path):
    _python(call, _CLEAN)
    _character(call, "Big", preset="brute", height=1.8)
    _character(call, "Mini", preset="brute", height=1.35, location=[3, 0, 0])
    _run(call, "humanoid-motion", armature="Big_Rig", motion="attack", cycles=1, replace=True)
    made = _run(call, "humanoid-retarget", operation="retarget", source="Big_Rig", target="Mini_Rig")
    assert made["action"] == "Mini_Rig_Attack"
    path = str(tmp_path / "attack.json")
    exported = _run(call, "animation-clips", operation="export", clip=made["action"], armature="Mini_Rig", path=path)
    assert exported["channels"] > 20
    result = _run(
        call,
        "sprite-render",
        subject="Mini_Rig",
        output_dir=str(tmp_path / "sprites"),
        action=made["action"],
        clip="attack",
        directions=1,
        frame_step=6,
        size=[160, 180],
        anchor_px=[80, 170],
        pixels_per_unit=100,
        elevation=10,
        samples=4,
        lighting="flat",
    )
    assert result["checks"]["ok"] is True, result["checks"]
    assert result["clip"] == "attack" and result["rendered"] == len(
        range(made["frame_range"][0], made["frame_range"][1] + 1, 6)
    )
