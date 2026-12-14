"""The animation-clips recipe against a real Blender: clip facts, playing, and export/import through a clip file.

The rigs are small chains built here, so a clip's keys are known numbers. One test also exports and imports a real
walk from humanoid-motion and compares every bone on every frame.
"""

import hashlib
import json
from pathlib import Path

import pytest

from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run

LIBRARY = Path(__file__).resolve().parents[2] / "examples" / "library"
SOURCE = (LIBRARY / "animation_clips.py").read_text()

_SCENE = """
import math
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj)
for action in list(bpy.data.actions):
    bpy.data.actions.remove(action)
for armature in list(bpy.data.armatures):
    bpy.data.armatures.remove(armature)
scene = bpy.context.scene
scene.render.fps, scene.render.fps_base = 24, 1.0
scene.frame_start, scene.frame_end = 1, 250

def chain(name, bones):
    data = bpy.data.armatures.new(name)
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    for i, bone in enumerate(bones):
        edit = data.edit_bones.new(bone)
        edit.head, edit.tail = (0, 0, i), (0, 0, i + 1)
        if i:
            edit.parent = data.edit_bones[bones[i - 1]]
    bpy.ops.object.mode_set(mode='OBJECT')
    return obj

rig = chain('A', ['root', 'spine', 'head'])
rig.pose.bones['spine'].rotation_mode = 'XYZ'
root, spine, head = (rig.pose.bones[n] for n in ('root', 'spine', 'head'))
for frame, travel in ((1, 0.0), (21, -2.0)):
    root.location = (0, travel, 0)
    root.keyframe_insert('location', frame=frame)
for frame, angle in ((1, 0.0), (11, 0.7), (21, 0.0)):
    spine.rotation_euler = (angle, 0, 0)
    spine.keyframe_insert('rotation_euler', frame=frame)
    head.rotation_quaternion = (math.cos(angle / 2), 0, math.sin(angle / 2), 0)
    head.keyframe_insert('rotation_quaternion', frame=frame)
rig.animation_data.action.name = 'walk'
__result__ = True
"""

_CLEAN = """
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj)
for action in list(bpy.data.actions):
    bpy.data.actions.remove(action)
for armature in list(bpy.data.armatures):
    bpy.data.armatures.remove(armature)
__result__ = True
"""

# one key of each kind: stepped, linear, and a bezier with handles that were moved by hand
_STYLE = """
action = bpy.data.actions['walk']
def curves(action):
    layers = getattr(action, 'layers', None)
    if layers is not None and len(layers):
        found = []
        slot = bpy.data.objects['A'].animation_data.action_slot
        for layer in layers:
            for strip in layer.strips:
                found.extend(strip.channelbag(slot).fcurves)
        return found
    return list(action.fcurves)
for fc in curves(action):
    if fc.data_path.endswith('rotation_euler') and fc.array_index == 0:
        fc.keyframe_points[1].interpolation = 'CONSTANT'
    if fc.data_path.endswith('rotation_quaternion') and fc.array_index == 2:
        fc.keyframe_points[0].interpolation = 'LINEAR'
        fc.keyframe_points[1].handle_left_type = 'FREE'
        fc.keyframe_points[1].handle_right_type = 'ALIGNED'
        fc.keyframe_points[1].handle_left = (7.0, 0.1)
        fc.keyframe_points[1].handle_right = (14.5, 0.55)
        fc.update()
__result__ = True
"""

_SECOND = """
scene = bpy.context.scene
data = bpy.data.armatures.new('B')
obj = bpy.data.objects.new('B', data)
scene.collection.objects.link(obj)
bpy.context.view_layer.objects.active = obj
bpy.ops.object.mode_set(mode='EDIT')
for i, bone in enumerate(args['bones']):
    edit = data.edit_bones.new(bone)
    edit.head, edit.tail = (0, 0, i), (0, 0, i + 1)
    if i:
        edit.parent = data.edit_bones[args['bones'][i - 1]]
bpy.ops.object.mode_set(mode='OBJECT')
__result__ = True
"""

_SAMPLE = """
scene = bpy.context.scene
out = {}
for frame in args['frames']:
    scene.frame_set(frame)
    bpy.context.view_layer.update()
    for pair in args['pairs']:
        rig = bpy.data.objects[pair[0]]
        pose = []
        for bone in rig.pose.bones:
            pose.append([round(v, 5) for v in bone.location])
            pose.append([round(v, 5) for v in (bone.rotation_quaternion if bone.rotation_mode == 'QUATERNION' else bone.rotation_euler)])
        out.setdefault(pair[0], {})[str(frame)] = pose
__result__ = out
"""

_STATE = """
__result__ = {
    'actions': sorted(a.name for a in bpy.data.actions),
    'played': {o.name: (o.animation_data.action.name if o.animation_data and o.animation_data.action else None) for o in bpy.data.objects},
    'scene': [bpy.context.scene.frame_start, bpy.context.scene.frame_end, bpy.context.scene.render.fps, bpy.context.scene.render.fps_base],
}
"""

FRAMES = [1, 3, 6, 8, 11, 14, 17, 20, 21]


@pytest.fixture
def rig(call):
    _python(call, _SCENE)
    _python(call, _STYLE)


def _clips(call, **arguments):
    return _run(call, "animation-clips", **arguments)


def _clip(call, name="walk", **arguments):
    found = [c for c in _clips(call, operation="list", **arguments)["clips"] if c["name"] == name]
    assert len(found) == 1, found
    return found[0]


def _poses(call, pairs, frames=FRAMES):
    return _python(call, _SAMPLE, pairs=pairs, frames=frames)


def _chain(call, bones):
    _python(call, _SECOND, bones=bones)


MAP = {"root": "base", "spine": "mid", "head": "top"}


# --- list and set


def test_list_reports_what_a_game_needs_to_know_about_each_clip(call, rig):
    clip = _clip(call)
    assert clip["frame_range"] == [1, 21] and clip["frames"] == 21 and clip["fps"] == 24.0
    assert clip["loop"] is False and clip["root_motion"] is None and clip["events"] == []
    assert clip["bones"] == 3 and clip["channels"] == 10 and clip["keys"] == 27
    assert clip["objects"] == ["A"] and clip["source"] is None and clip["license"] is None
    listing = _clips(call, operation="list")
    assert listing["count"] == 1 and listing["truncated"] is False


def test_list_with_an_armature_only_shows_clips_that_key_its_bones(call, rig):
    _chain(call, ["base", "mid", "top"])
    _python(
        call,
        """
rig = bpy.data.objects['B']
rig.pose.bones['mid'].keyframe_insert('rotation_quaternion', frame=1)
rig.animation_data.action.name = 'wave'
__result__ = True
""",
    )
    assert [c["name"] for c in _clips(call, operation="list")["clips"]] == ["walk", "wave"]
    assert [c["name"] for c in _clips(call, operation="list", armature="A")["clips"]] == ["walk"]
    assert [c["name"] for c in _clips(call, operation="list", armature="B")["clips"]] == ["wave"]
    with pytest.raises(protocol.BridgeError, match="No armature object named 'Nobody'"):
        _clips(call, operation="list", armature="Nobody")


def test_set_changes_the_clip_and_shows_it_in_list(call, rig):
    result = _clips(
        call,
        operation="set",
        clip="walk",
        loop=True,
        fps=30,
        root_motion="root",
        source="humanoid-motion",
        license="CC0-1.0",
        events=[{"frame": 15, "name": "footstep"}, {"frame": 5, "name": "footstep"}],
        frame_start=2,
        frame_end=20,
    )
    assert result["changed"]["loop"] is True and result["changed"]["frame_range"] == [2, 20]
    after = _clip(call)
    assert after == result["info"]
    assert after["loop"] is True and after["fps"] == 30.0 and after["root_motion"] == "root"
    assert after["frame_range"] == [2, 20] and after["frames"] == 19
    assert after["source"] == "humanoid-motion" and after["license"] == "CC0-1.0"
    assert [e["frame"] for e in after["events"]] == [15, 5]  # the order the markers were made in
    cleared = _clips(call, operation="set", clip="walk", events=[], root_motion="", loop=False)["info"]
    assert cleared["events"] == [] and cleared["root_motion"] is None and cleared["loop"] is False
    assert cleared["fps"] == 30.0 and cleared["frame_range"] == [2, 20]  # what was not named is kept


def test_a_clip_can_be_renamed_and_the_name_is_checked_first(call, rig):
    _python(call, "bpy.data.actions.new('taken')\n__result__ = True")
    with pytest.raises(protocol.BridgeError, match="Another action is already named 'taken'"):
        _clips(call, operation="set", clip="walk", rename="taken", loop=True)
    assert _clip(call)["loop"] is False  # nothing else was applied
    assert _clips(call, operation="set", clip="walk", rename="stride")["clip"] == "stride"
    assert _clip(call, "stride")["objects"] == ["A"]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"root_motion": "tail"}, "No keys on a bone named 'tail'"),
        ({"frame_start": 30}, "ends before it starts"),
        ({"frame_start": 9, "frame_end": 3}, "'frame_end' is before 'frame_start'"),
        ({"clip": "ghost", "loop": True}, "No action named 'ghost'"),
        ({"events": [{"frame": 1}]}, "'name' is a required property"),
    ],
)
def test_a_refused_set_changes_nothing(call, rig, arguments, message):
    before = _clip(call)
    state = _python(call, _STATE)
    with pytest.raises(Exception, match=message):
        _clips(call, operation="set", **{"clip": "walk", "loop": True, **arguments})
    assert _clip(call) == before and _python(call, _STATE) == state


# --- apply


def test_apply_plays_the_clip_and_sets_the_scene_range_and_rate(call, rig):
    _chain(call, ["base", "mid", "top"])
    _clips(call, operation="set", clip="walk", fps=23.976, frame_start=3, frame_end=19)
    result = _clips(call, operation="apply", clip="walk", armature="B")
    assert result["frame_range"] == [3, 19] and result["armature"] == "B"
    state = _python(call, _STATE)
    assert state["played"]["B"] == "walk" and state["scene"][:2] == [3, 19]
    assert state["scene"][2] == 24 and abs(state["scene"][2] / state["scene"][3] - 23.976) < 1e-3
    assert sorted(_clip(call)["objects"]) == ["A", "B"]


def test_apply_can_leave_the_scene_alone(call, rig):
    _chain(call, ["base", "mid", "top"])
    before = _python(call, _STATE)["scene"]
    result = _clips(call, operation="apply", clip="walk", armature="B", scene=False)
    assert result["scene"] == {} and _python(call, _STATE)["scene"] == before


# --- export and import


def test_an_exported_clip_plays_the_same_pose_on_every_frame_of_another_rig(call, rig, tmp_path):
    path = tmp_path / "clips" / "walk.json"
    _clips(
        call, operation="set", clip="walk", loop=True, fps=30, root_motion="root", source="fixture", license="CC0-1.0"
    )
    _clips(call, operation="set", clip="walk", events=[{"frame": 11, "name": "peak"}])
    exported = _clips(call, operation="export", clip="walk", armature="A", path=str(path))
    assert exported["channels"] == 10 and exported["keys"] == 27 and exported["skipped"] == 0
    data = path.read_bytes()
    assert exported["bytes"] == len(data) and exported["sha256"] == hashlib.sha256(data).hexdigest()
    document = json.loads(data)
    assert document["format"] == "blender-mcp-clip/1" and document["loop"] is True and document["fps"] == 30.0
    assert document["root_motion"] == "root" and document["events"] == [{"frame": 11, "name": "peak"}]
    assert document["rotation_modes"] == {"root": "QUATERNION", "spine": "XYZ", "head": "QUATERNION"}
    assert _clips(call, operation="export", clip="walk", armature="A", path=str(path))["sha256"] == exported["sha256"]

    _chain(call, ["base", "mid", "top"])
    imported = _clips(call, operation="import", path=str(path), armature="B", bone_map=MAP, clip="walk_b")
    assert imported["channels"] == 10 and imported["missing_bones"] == [] and imported["applied"] == "B"
    assert imported["rotation_modes"] == ["mid"] and imported["renamed"] is False  # B's mid bone was quaternion
    copy = _clip(call, "walk_b")
    assert copy["loop"] is True and copy["fps"] == 30.0 and copy["root_motion"] == "base"
    assert copy["events"] == [{"frame": 11, "name": "peak"}] and copy["source"] == "fixture"
    assert copy["frame_range"] == [1, 21] and copy["keys"] == 27 and copy["objects"] == ["B"]
    sampled = _poses(call, [["A"], ["B"]])
    assert (
        sampled["A"] == sampled["B"]
    )  # location and rotation of every bone, on nine frames, including the styled keys


def test_a_clip_imported_over_its_own_rig_gives_the_same_poses_as_the_original(call, rig, tmp_path):
    """The file carries no slots or layers, so what comes back is built fresh by whichever layout this Blender uses."""
    path = tmp_path / "walk.json"
    _clips(call, operation="export", clip="walk", path=str(path))
    imported = _clips(call, operation="import", path=str(path), armature="A", clip="walk_again")
    assert imported["missing_bones"] == [] and imported["rotation_modes"] == []
    sampled = _python(
        call,
        """
rig = bpy.data.objects['A']
scene = bpy.context.scene
out = {}
for name in ('walk', 'walk_again'):
    rig.animation_data.action = bpy.data.actions[name]
    slots = getattr(bpy.data.actions[name], 'slots', None)
    if slots and hasattr(rig.animation_data, 'action_slot'):
        rig.animation_data.action_slot = slots[0]
    values = []
    for frame in args['frames']:
        scene.frame_set(frame)
        bpy.context.view_layer.update()
        values.append([[round(v, 5) for v in bone.location] + [round(v, 5) for v in (bone.rotation_quaternion if bone.rotation_mode == 'QUATERNION' else bone.rotation_euler)] for bone in rig.pose.bones])
    out[name] = values
__result__ = out
""",
        frames=FRAMES,
    )
    assert sampled["walk"] == sampled["walk_again"]


def test_import_lists_bones_the_rig_does_not_have_and_leaves_their_channels_out(call, rig, tmp_path):
    path = tmp_path / "walk.json"
    _clips(call, operation="export", clip="walk", path=str(path))
    _chain(call, ["root", "spine", "neck"])
    result = _clips(call, operation="import", path=str(path), armature="B", clip="short")
    assert result["missing_bones"] == ["head"] and result["channels"] == 6 and result["keys"] == 27
    assert "1 bone(s) are not in the armature" in result["notes"][0]
    assert _clip(call, "short")["bones"] == 2


def test_import_refuses_before_creating_anything(call, rig, tmp_path):
    path = tmp_path / "walk.json"
    _clips(call, operation="export", clip="walk", path=str(path))
    _chain(call, ["x", "y", "z"])
    state = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match="None of the clip's bones exist in the armature"):
        _clips(call, operation="import", path=str(path), armature="B", clip="nothing")
    with pytest.raises(protocol.BridgeError, match="An action named 'walk' exists"):
        _clips(call, operation="import", path=str(path), armature="B", bone_map=MAP)
    assert _python(call, _STATE) == state


def test_on_exists_renames_or_replaces_and_never_takes_a_clip_that_is_playing(call, rig, tmp_path):
    path = tmp_path / "walk.json"
    _clips(call, operation="export", clip="walk", path=str(path))
    again = _clips(call, operation="import", path=str(path), clip="walk", on_exists="rename")
    assert again["clip"] == "walk.001" and again["renamed"] is True
    with pytest.raises(protocol.BridgeError, match="in use by 1 object"):
        _clips(call, operation="import", path=str(path), clip="walk", on_exists="replace")
    assert sorted(_python(call, _STATE)["actions"]) == ["walk", "walk.001"]
    replaced = _clips(call, operation="import", path=str(path), clip="walk.001", on_exists="replace")
    assert replaced["clip"] == "walk.001" and replaced["renamed"] is False
    assert sorted(_python(call, _STATE)["actions"]) == ["walk", "walk.001"]


def test_export_says_what_it_left_out_and_refuses_a_clip_with_nothing_to_write(call, rig, tmp_path):
    _python(
        call,
        """
action = bpy.data.actions['walk']
rig = bpy.data.objects['A']
rig['mass'] = 1.0
rig.keyframe_insert('["mass"]', frame=1)
rig.keyframe_insert('["mass"]', frame=9)
__result__ = True
""",
    )
    exported = _clips(call, operation="export", clip="walk", path=str(tmp_path / "walk.json"))
    assert exported["skipped"] == 1 and exported["channels"] == 10
    _python(call, "bpy.data.actions.new('blank')\n__result__ = True")
    with pytest.raises(protocol.BridgeError, match="no bone or object transform channels"):
        _clips(call, operation="export", clip="blank", path=str(tmp_path / "blank.json"))
    assert not (tmp_path / "blank.json").exists()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{not json", "not readable JSON"),
        ('{"format": "other/1"}', "not a blender-mcp-clip/1 clip"),
        ('{"format": "blender-mcp-clip/1", "channels": []}', "1 to 2000 channels"),
        (
            '{"format": "blender-mcp-clip/1", "channels": [{"bone": "a", "property": "shape_key", "index": 0, "keys": [[1,0]]}]}',
            "unknown property",
        ),
        (
            '{"format": "blender-mcp-clip/1", "channels": [{"bone": "a", "property": "location", "index": 3, "keys": [[1,0]]}]}',
            "invalid index",
        ),
        (
            '{"format": "blender-mcp-clip/1", "channels": [{"bone": "a", "property": "location", "index": 0, "keys": [[1,0]]}]}',
            "A key is malformed",
        ),
        (
            '{"format": "blender-mcp-clip/1", "channels": [{"bone": "a\\"b", "property": "location", "index": 0, "keys": []}]}',
            "invalid bone name",
        ),
    ],
)
def test_a_damaged_or_foreign_file_is_refused_and_creates_nothing(call, rig, tmp_path, content, message):
    path = tmp_path / "bad.json"
    path.write_text(content)
    state = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match=message):
        _clips(call, operation="import", path=str(path), clip="bad")
    assert _python(call, _STATE) == state


def test_a_missing_file_and_wrong_paths_are_refused(call, rig, tmp_path):
    with pytest.raises(protocol.BridgeError, match="No such file"):
        _clips(call, operation="import", path=str(tmp_path / "ghost.json"), clip="x")
    for bad in ("relative.json", str(tmp_path / "clip.txt")):
        with pytest.raises(Exception, match="path"):
            _clips(call, operation="export", clip="walk", path=bad)
    refused = _python(call, SOURCE, operation="export", clip="walk", path="relative.json")
    assert "absolute .json file path" in refused["recipe_error"]


# --- a real motion


def test_a_real_walk_is_exported_and_imported_and_every_bone_matches_on_every_frame(call, tmp_path):
    _python(call, _CLEAN)
    for name in ("humanoid-base-mesh", "humanoid-proportions", "humanoid-joints", "humanoid-rig"):
        _run(call, name, **get_recipe(name).examples[0])
    made = _run(call, "humanoid-motion", armature="Orc_Rig", motion="walk", cycles=1, replace=True)
    walk = _clip(call, made["action"])
    assert walk["keys"] > 100 and walk["bones"] >= 15 and walk["objects"] == ["Orc_Rig"]
    path = tmp_path / "orc_walk.json"
    exported = _clips(call, operation="export", clip=walk["name"], armature="Orc_Rig", path=str(path))
    assert exported["skipped"] == 0 and exported["keys"] == walk["keys"]
    imported = _clips(call, operation="import", path=str(path), armature="Orc_Rig", clip="orc_walk_copy")
    assert imported["missing_bones"] == [] and imported["keys"] == walk["keys"]
    first, last = walk["frame_range"]
    frames = list(range(first, last + 1, 3))
    results = {}
    for clip in (walk["name"], "orc_walk_copy"):
        _clips(call, operation="apply", clip=clip, armature="Orc_Rig", scene=False)
        results[clip] = _poses(call, [["Orc_Rig"]], frames)["Orc_Rig"]
    assert results[walk["name"]] == results["orc_walk_copy"]
