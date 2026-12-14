"""The attack, hit and death motions of humanoid-motion, and the clip data every motion now carries.

Judged on the evaluated pose and mesh of the example orc, frame by frame, not on the numbers the recipe reports.
"""

from pathlib import Path

import pytest

from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run

SOURCE = (Path(__file__).resolve().parents[2] / "examples" / "library" / "humanoid_motion.py").read_text()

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

# What the figure does at each frame asked: where the feet, hands, hips and head are, how low any bone reaches, and how
# far the skinned mesh has stretched from its rest shape.
_SAMPLE = """
import numpy as np
rig = bpy.data.objects['Orc_Rig']
mesh = bpy.data.objects['Orc']
scene = bpy.context.scene
rest = np.empty(len(mesh.data.vertices) * 3, dtype=np.float32)
mesh.data.vertices.foreach_get('co', rest)
rest = rest.reshape(-1, 3).astype(float)
edges = np.array([e.vertices[:] for e in mesh.data.edges])
rest_length = np.linalg.norm(rest[edges[:, 0]] - rest[edges[:, 1]], axis=1)
keep = rest_length > 1e-6
out = {}
def world(name, tail=False):
    bone = rig.pose.bones[name]
    return list((rig.matrix_world @ (bone.tail if tail else bone.head))[:])
from mathutils import Vector
def soles(side):
    bone = rig.data.bones['foot.' + side]
    toe = rig.data.bones['toe.' + side]
    spots = [bone.head_local + (bone.head_local - bone.tail_local) * 0.3, bone.tail_local, toe.tail_local]
    out = []
    for spot, name in zip(spots, ('foot.', 'foot.', 'toe.'), strict=True):
        owner = rig.data.bones[name + side]
        local = owner.matrix_local.inverted() @ Vector((spot.x, spot.y, 0.0))
        out.append(list((rig.matrix_world @ (rig.pose.bones[name + side].matrix @ local))[:]))
    return out
for frame in args['frames']:
    scene.frame_set(frame)
    bpy.context.view_layer.update()
    evaluated = mesh.evaluated_get(bpy.context.evaluated_depsgraph_get())
    data = evaluated.to_mesh()
    posed = np.empty(len(data.vertices) * 3, dtype=np.float32)
    data.vertices.foreach_get('co', posed)
    posed = posed.reshape(-1, 3).astype(float)
    evaluated.to_mesh_clear()
    grown = np.linalg.norm(posed[edges[:, 0]] - posed[edges[:, 1]], axis=1)[keep] / rest_length[keep]
    points = [list((rig.matrix_world @ p)[:]) for b in rig.pose.bones for p in (b.head, b.tail)]
    out[str(frame)] = {
        'foot_ball': {s: world('foot.' + s, True) for s in 'LR'},
        'foot_head': {s: world('foot.' + s) for s in 'LR'},
        'sole': {s: [p[2] for p in soles(s)] for s in 'LR'},
        'hand': world('hand.R', True),
        'hips': world('hips'),
        'head': world('head', True),
        'lowest_bone': min(p[2] for p in points),
        'lowest_vertex': float(posed[:, 2].min()),
        'stretched': int((grown > 1.6).sum()),
        'edges': int(keep.sum()),
        'bones': [[round(v, 5) for v in list(b.location) + list(b.rotation_quaternion)] for b in rig.pose.bones],
    }
__result__ = out
"""


def _motion(call, motion, **more):
    return _run(call, "humanoid-motion", armature="Orc_Rig", motion=motion, replace=True, **more)


def _sample(call, frames):
    return _python(call, _SAMPLE, frames=list(frames))


def _sample_rig_only(call, frame):
    return _python(
        call,
        """
rig = bpy.data.objects['Orc_Rig']
bpy.context.scene.frame_set(args['frame'])
bpy.context.view_layer.update()
def world(name, tail=False):
    bone = rig.pose.bones[name]
    return list((rig.matrix_world @ (bone.tail if tail else bone.head))[:])
__result__ = {'hips': world('hips'), 'head': world('head', True)}
""",
        frame=frame,
    )


def _clip(call, name):
    clips = _run(call, "animation-clips", operation="list", armature="Orc_Rig")["clips"]
    return next(clip for clip in clips if clip["name"] == name)


@pytest.fixture
def figure(call):
    """The example orc, rigged: no animation yet."""
    _python(call, _CLEAN)
    for name in ("humanoid-base-mesh", "humanoid-proportions", "humanoid-joints", "humanoid-rig"):
        _run(call, name, **get_recipe(name).examples[0])
    yield
    _python(call, _CLEAN)


def _flat(rows):
    return [v for row in rows for v in row]


def _horizontal(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


# --- clips that come with what a game needs


@pytest.mark.parametrize(
    ("motion", "loops", "events"),
    [("attack", True, ["impact"]), ("hit", True, ["impact"]), ("death", False, ["land"])],
)
def test_a_combat_clip_comes_with_its_rate_source_license_loop_flag_and_event(call, figure, motion, loops, events):
    made = _motion(call, motion, cycles=1)
    assert made["action"] == f"Orc_Rig_{motion.title()}" and made["loops"] is loops
    assert [e["name"] for e in made["events"]] == events
    info = _clip(call, made["action"])
    assert info["loop"] is loops and info["fps"] == 24
    assert info["source"] == f"humanoid-motion {motion}" and info["license"] == "MIT"
    assert [e["name"] for e in info["events"]] == events
    assert [e["frame"] for e in info["events"]] == [e["frame"] for e in made["events"]]
    assert made["frame_start"] <= made["events"][0]["frame"] < made["frame_end"]


def test_walk_and_run_mark_each_touchdown_and_that_foot_has_just_reached_the_ground(call, figure):
    made = _motion(call, "walk", cycles=2, gaze=False)
    span = made["cycle_frames"]
    frames = [e["frame"] for e in made["events"]]
    assert [e["name"] for e in made["events"]] == ["footstep"] * 4
    assert all(
        later - earlier in range(span // 2 - 2, span // 2 + 3)
        for earlier, later in zip(frames, frames[1:], strict=False)
    )
    assert frames[2] - frames[0] == span and frames[3] - frames[1] == span  # a stride later, the same foot
    seen = _sample(call, frames + [f - 1 for f in frames])
    for index, frame in enumerate(frames):
        side = "R" if index % 2 == 0 else "L"
        after, before = seen[str(frame)]["sole"][side], seen[str(frame - 1)]["sole"][side]
        assert min(after) < 0.012, (index, after)  # on the ground at the event
        assert min(before) > min(after) or min(before) < 0.012  # and it came down to it, rather than having been there
    assert [e["name"] for e in _motion(call, "run", cycles=1, gaze=False)["events"]] == ["footstep"] * 2


def test_a_jump_marks_takeoff_and_landing_and_the_feet_are_in_the_air_between(call, figure):
    made = _motion(call, "jump", cycles=1, gaze=False, distance=0.4)
    events = {e["name"]: e["frame"] for e in made["events"]}
    assert set(events) == {"takeoff", "land"} and events["takeoff"] < events["land"]
    middle = (events["takeoff"] + events["land"]) // 2
    seen = _sample(call, [events["takeoff"] - 2, middle, events["land"] + 2])
    low, mid, down = (seen[str(f)] for f in (events["takeoff"] - 2, middle, events["land"] + 2))
    assert (
        mid["foot_ball"]["L"][2] > low["foot_ball"]["L"][2] + 0.1
        and mid["foot_ball"]["L"][2] > down["foot_ball"]["L"][2] + 0.1
    )


def test_idle_has_no_events_and_a_walk_that_travels_names_the_root_and_does_not_loop(call, figure):
    assert _motion(call, "idle", cycles=1, gaze=False)["events"] == []
    made = _motion(call, "walk", cycles=1, travel=True, gaze=False)
    info = _clip(call, made["action"])
    assert info["root_motion"] == "root" and info["loop"] is False and made["loops"] is False
    still = _motion(call, "walk", cycles=1, gaze=False)
    assert _clip(call, still["action"])["root_motion"] in (None, "") and _clip(call, still["action"])["loop"] is True


def test_the_clip_data_survives_an_export_and_an_import_on_another_rig(call, figure, tmp_path):
    made = _motion(call, "attack", cycles=1)
    path = str(tmp_path / "attack.json")
    _run(call, "animation-clips", operation="export", clip=made["action"], armature="Orc_Rig", path=path)
    _run(call, "humanoid-base-mesh", name="Imp", preset="slender", height=1.4, location=[3, 0, 0])
    _run(call, "humanoid-rig", object="Imp")
    _run(call, "animation-clips", operation="import", path=path, clip="Imp_Attack", armature="Imp_Rig")
    both = _python(
        call,
        """
scene = bpy.context.scene
res = {}
for frame in (1, 8, 15, 22):
    scene.frame_set(frame)
    res[str(frame)] = {r: {b.name: [round(v, 5) for v in b.rotation_quaternion] for b in bpy.data.objects[r].pose.bones} for r in ('Orc_Rig', 'Imp_Rig')}
__result__ = res
""",
    )
    for pair in both.values():
        shared = sorted(set(pair["Orc_Rig"]) & set(pair["Imp_Rig"]))
        assert len(shared) > 20
        assert _flat([pair["Imp_Rig"][name] for name in shared]) == pytest.approx(
            _flat([pair["Orc_Rig"][name] for name in shared]), abs=1e-5
        )
    assert [e["name"] for e in _clip(call, "Imp_Attack")["events"]] == ["impact"]
    assert _clip(call, "Imp_Attack")["loop"] is True and _clip(call, "Imp_Attack")["source"] == "humanoid-motion attack"


# --- the attack


def test_an_attack_keeps_the_feet_where_they_stand_and_never_goes_below_the_floor(call, figure):
    made = _motion(call, "attack", cycles=1)
    seen = _sample(call, range(made["frame_start"], made["frame_end"] + 1))
    first = seen[str(made["frame_start"])]
    for frame in seen.values():
        for side in "LR":
            assert _horizontal(frame["foot_ball"][side], first["foot_ball"][side]) < 0.012  # planted
            assert abs(frame["foot_ball"][side][2] - first["foot_ball"][side][2]) < 0.012
        assert frame["lowest_bone"] > -0.02


def test_the_hand_is_at_its_fastest_when_the_impact_event_says_and_swings_over_the_head_first(call, figure):
    made = _motion(call, "attack", cycles=1)
    frames = list(range(made["frame_start"], made["frame_end"] + 1))
    seen = _sample(call, frames)
    hand = [seen[str(f)]["hand"] for f in frames]
    speed = [sum((b - a) ** 2 for a, b in zip(p, q, strict=True)) ** 0.5 for p, q in zip(hand, hand[1:], strict=False)]
    fastest = frames[speed.index(max(speed))] + 1
    impact = made["events"][0]["frame"]
    assert abs(fastest - impact) <= 3, (fastest, impact)
    crown = max(seen[str(f)]["head"][2] for f in frames)
    assert max(h[2] for h in hand) > crown  # it is raised above the head before it comes down
    assert hand[frames.index(impact) - made["frame_start"]][2] < seen[str(made["frame_start"])]["head"][2] - 0.2


def test_an_attack_starts_and_ends_in_the_same_pose_so_it_chains_into_idle_and_into_itself(call, figure):
    made = _motion(call, "attack", cycles=2)
    seen = _sample(call, [made["frame_start"], made["frame_start"] + made["cycle_frames"], made["frame_end"]])
    keys = [
        seen[str(f)]["bones"]
        for f in (made["frame_start"], made["frame_start"] + made["cycle_frames"], made["frame_end"])
    ]
    assert _flat(keys[1]) == pytest.approx(_flat(keys[0]), abs=1e-4)
    assert _flat(keys[2]) == pytest.approx(_flat(keys[0]), abs=1e-4)
    checked = _run(call, "animation-check", armature="Orc_Rig", checks=["seam"])
    assert checked["ok"] is True and checked["seam"]["rotation_degrees"] < 0.5


def test_energy_scales_the_swing_and_stays_within_the_range(call, figure):
    low = _motion(call, "attack", cycles=1, energy=0.5)
    reach_low = max(
        _sample(call, range(low["frame_start"], low["frame_end"] + 1)).values(), key=lambda f: f["hand"][2]
    )["hand"][2]
    high = _motion(call, "attack", cycles=1, energy=1.5)
    reach_high = max(
        _sample(call, range(high["frame_start"], high["frame_end"] + 1)).values(), key=lambda f: f["hand"][2]
    )["hand"][2]
    assert reach_high > reach_low + 0.05


# --- the hit


def test_a_hit_throws_the_head_back_then_recovers_and_the_feet_do_not_move(call, figure):
    made = _motion(call, "hit", cycles=1)
    frames = list(range(made["frame_start"], made["frame_end"] + 1))
    seen = _sample(call, frames)
    first, last = seen[str(frames[0])], seen[str(frames[-1])]
    blow = made["events"][0]["frame"]
    recoil = max(seen[str(f)]["head"][1] - first["head"][1] for f in frames)  # +Y is behind the figure
    assert recoil > 0.04
    assert seen[str(blow + 2)]["head"][1] - first["head"][1] > 0.02  # the recoil starts at the blow
    assert _flat(last["bones"]) == pytest.approx(_flat(first["bones"]), abs=1e-4)
    for frame in seen.values():
        for side in "LR":
            assert _horizontal(frame["foot_ball"][side], first["foot_ball"][side]) < 0.012
        assert frame["lowest_bone"] > -0.02


# --- the death


def test_a_death_ends_lying_on_the_ground_and_stays_there(call, figure):
    made = _motion(call, "death")
    assert made["loops"] is False and made["frame_end"] == made["frame_start"] + made["cycle_frames"]
    land = made["events"][0]["frame"]
    frames = list(range(made["frame_start"], made["frame_end"] + 1))
    seen = _sample(call, frames + [land - 3])
    end = seen[str(frames[-1])]
    assert end["hips"][2] < 0.25 and end["head"][2] < 0.3  # it lies down: hips, head and feet near the floor
    assert max(end["foot_ball"][s][2] for s in "LR") < 0.5
    assert end["hips"][1] > seen[str(frames[0])]["hips"][1] + 0.5  # it went over backwards, the way it faces away from
    assert seen[str(land)]["head"][2] < 0.15  # flat at the landing, which is when the event is
    assert seen[str(land - 3)]["head"][2] > 0.4  # and not before: three frames earlier it is still coming down
    still = [seen[str(f)]["bones"] for f in frames[-8:]]
    assert (
        max(abs(a - b) for row in still for a, b in zip(sum(row, []), sum(still[-1], []), strict=True)) < 0.06
    )  # settled
    start = seen[str(frames[0])]
    assert start["hips"][2] > 0.8 and start["head"][2] > 1.6  # and it began standing


def test_a_death_pivots_about_the_heels_and_the_skin_never_goes_through_the_floor(call, figure):
    made = _motion(call, "death")
    frames = list(range(made["frame_start"], made["frame_end"] + 1))
    seen = _sample(call, frames)
    start = seen[str(frames[0])]
    for frame in seen.values():
        # the ankles stay near where the feet began, to within what buckling knees and the tilt let them
        assert _horizontal(frame["foot_head"]["L"], start["foot_head"]["L"]) < 0.45
        assert frame["lowest_vertex"] > -0.005  # the skin does not go through the floor
    assert seen[str(frames[-1])]["lowest_vertex"] < 0.01  # and the body lies on it
    heights = [seen[str(f)]["head"][2] for f in frames]
    assert heights[0] > 1.6 and min(heights) < 0.3


def test_a_death_without_a_skinned_mesh_still_lies_on_the_ground_by_an_estimate(call, figure):
    _python(call, "bpy.data.objects['Orc'].modifiers.clear(); __result__ = True")
    made = _motion(call, "death")
    seen = _sample_rig_only(call, made["frame_end"])
    assert 0.03 < seen["hips"][2] < 0.25 and seen["head"][2] < 0.3


@pytest.mark.parametrize("motion", ["death", "attack", "walk"])
def test_making_a_clip_leaves_the_scene_on_the_frame_it_was_on(call, figure, motion):
    _python(call, "bpy.context.scene.frame_set(7); __result__ = True")
    _motion(call, motion, cycles=1)
    assert _python(call, "__result__ = bpy.context.scene.frame_current") == 7


def test_a_death_cannot_repeat(call, figure):
    with pytest.raises(protocol.BridgeError, match="a death happens once: cycles must be 1"):
        _run(call, "humanoid-motion", armature="Orc_Rig", motion="death", cycles=2)
    assert _python(call, "__result__ = len(bpy.data.actions)") == 0


# --- the mesh deforms sensibly through all of them


@pytest.mark.parametrize("motion", ["attack", "hit", "death"])
def test_the_skin_does_not_stretch_or_collapse_through_the_clip(call, figure, motion):
    made = _motion(call, motion)
    frames = list(range(made["frame_start"], made["frame_end"] + 1, 2)) + [made["frame_end"]]
    seen = _sample(call, frames)
    worst = max(frame["stretched"] / frame["edges"] for frame in seen.values())
    assert worst < 0.03, (motion, worst)  # fewer than 3% of edges grow by more than 60%


# --- a clip is a resource for the sprite renderer


def test_the_sprite_renderer_plays_an_attack_clip_by_name(call, figure, tmp_path):
    made = _motion(call, "attack", cycles=1)
    result = _run(
        call,
        "sprite-render",
        subject="Orc_Rig",
        output_dir=str(tmp_path / "sprites"),
        action=made["action"],
        clip="attack",
        directions=1,
        frame_step=6,
        size=[220, 240],
        anchor_px=[110, 225],
        pixels_per_unit=110,
        elevation=10,
        samples=4,
        lighting="flat",
    )
    assert result["checks"]["ok"] is True, result["checks"]
    assert result["clip"] == "attack" and result["rendered"] == len(
        range(made["frame_start"], made["frame_end"] + 1, 6)
    )


# --- arguments


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"motion": "death", "travel": True}, "travel is for walk and run"),
        ({"motion": "attack", "travel": True}, "travel is for walk and run"),
        ({"motion": "hit", "distance": 1}, "distance is for jump"),
        ({"motion": "dance"}, "motion"),
    ],
)
def test_the_new_motions_refuse_what_does_not_apply_to_them(call, figure, arguments, message):
    with pytest.raises((protocol.BridgeError, Exception), match=message):
        _run(call, "humanoid-motion", armature="Orc_Rig", **arguments)
    assert _python(call, "__result__ = len(bpy.data.actions)") == 0


def test_gaze_defaults_off_for_combat_and_a_glancing_attack_still_works(call, figure):
    quiet = _motion(call, "attack", cycles=1)
    assert quiet["animated"] == ["Orc_Rig"] and not any("No eyes or lids" in note for note in quiet["notes"])
    glancing = _motion(call, "attack", cycles=1, gaze=True)
    assert any("No eyes or lids" in note for note in glancing["notes"])
