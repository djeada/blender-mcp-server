"""The measuring half of animation-check, which is plain numpy: seams, planted feet and root drift on made-up data."""

import math
import re
from pathlib import Path

import numpy as np
import pytest

SOURCE = (Path(__file__).resolve().parents[1] / "examples" / "library" / "animation_check.py").read_text()


@pytest.fixture(scope="module")
def check():
    space = {"np": np, "math": math}
    for name in ("WRAP_STEPS", "ROOT_DRIFT", "MIN_STANCE", "EDGE_TRIM", "STILL"):  # the script's own limits
        exec(re.search(rf"^{name} = [0-9.]+", SOURCE, re.M).group(0), space)
    start = SOURCE.index("# --- analysis: begin")
    exec(SOURCE[start : SOURCE.index("# --- analysis: end")], space)
    return type("Check", (), space)


def quaternion(degrees, axis=2):
    half = math.radians(degrees) / 2
    q = [math.cos(half), 0.0, 0.0, 0.0]
    q[1 + axis] = math.sin(half)
    return q


def spin(frames, per_frame, bones=2):
    """Every bone turns about z by per_frame degrees each frame; locations stay put."""
    rotation = np.array([[quaternion(per_frame * frame)] * bones for frame in range(frames)])
    return rotation, np.zeros((frames, bones, 3))


# --- rotation_degrees


def test_the_angle_between_quaternions_is_in_degrees_and_ignores_the_sign(check):
    assert check.rotation_degrees(quaternion(0), quaternion(90)) == pytest.approx(90.0)
    assert check.rotation_degrees(quaternion(10), quaternion(-30)) == pytest.approx(40.0)
    assert check.rotation_degrees(quaternion(0), [-1, 0, 0, 0]) == pytest.approx(0.0, abs=1e-6)  # -q is the same turn
    both = check.rotation_degrees(np.array([quaternion(0), quaternion(45)]), np.array([quaternion(90)] * 2))
    assert both == pytest.approx([90.0, 45.0])


# --- the loop seam


def test_a_clip_whose_last_pose_is_its_first_repeats_and_is_ok(check):
    rotation, location = spin(1, 0, 3)
    rotation = np.concatenate([rotation] * 6)
    rotation[2:5, 1] = quaternion(30)  # something moves in the middle, then returns
    location = np.zeros((6, 3, 3))
    seam = check.judge_seam(["a", "b", "c"], rotation, location, None, 5, 0.05)
    assert seam["convention"] == "repeat" and seam["status"] == "ok"
    assert seam["rotation_degrees"] == 0 and seam["distance"] == 0


def test_a_clip_that_closes_with_one_more_ordinary_step_wraps_and_is_ok(check):
    rotation, location = spin(12, 30)  # 30 degrees a frame: 330 degrees at the end, one 30 degree step short of a turn
    seam = check.judge_seam(["a", "b"], rotation, location, None, 5, 0.05)
    assert seam["convention"] == "wrap" and seam["status"] == "ok"
    assert seam["rotation_degrees"] == pytest.approx(30.0, abs=0.01)  # the last pose is 30 degrees from the first


def test_a_clip_that_stops_a_turn_short_of_closing_is_open_even_when_it_spins(check):
    rotation, location = spin(12, 20)  # 220 degrees at the end: 140 degrees from the start, seven steps away
    seam = check.judge_seam(["a", "b"], rotation, location, None, 5, 0.05)
    assert seam["convention"] == "open" and seam["status"] == "warning"
    assert seam["rotation_degrees"] == pytest.approx(140.0, abs=0.01)


def test_the_step_back_to_the_first_pose_is_compared_with_the_clips_own_average_step(check):
    rotation = np.array([[quaternion(20.0 * frame)] * 2 for frame in range(18)])  # 340 degrees at the end, 20 short
    seam = check.judge_seam(["a", "b"], rotation, np.zeros((18, 2, 3)), None, 5, 0.05)
    assert seam["convention"] == "wrap" and seam["rotation_degrees"] == pytest.approx(20.0, abs=0.01)
    stalled = rotation.copy()
    stalled[9:] = stalled[
        9
    ]  # it stops turning half way: the step back is now one 170 degree jump, not a 20 degree step
    assert check.judge_seam(["a", "b"], stalled, np.zeros((18, 2, 3)), None, 5, 0.05)["status"] == "warning"


def test_a_clip_that_ends_somewhere_else_is_open_and_names_the_worst_bone(check):
    rotation = np.array([[quaternion(0)] * 3 for _ in range(10)])
    for frame in range(10):
        rotation[frame, 1] = quaternion(2 * frame)  # a slow turn: 2 degrees a frame, 18 degrees at the end
        rotation[frame, 2] = quaternion(frame)  # the third turns 9 degrees: less bad
    seam = check.judge_seam(["a", "b", "c"], rotation, np.zeros((10, 3, 3)), None, 5, 0.05)
    assert seam["convention"] == "open" and seam["status"] == "warning"
    assert seam["worst_bone"] == "b" and seam["rotation_degrees"] == pytest.approx(18.0, abs=0.01)


def test_a_location_jump_is_a_seam_too_but_not_the_root_motion_bones(check):
    rotation = np.array([[quaternion(0)] * 2 for _ in range(8)])
    location = np.zeros((8, 2, 3))
    location[4:, 1, 0] = 0.5  # a bone slides half a unit and stays there: the last pose is not the first
    seam = check.judge_seam(["root", "arm"], rotation, location, None, 5, 0.05)
    assert seam["status"] == "warning" and seam["worst_bone"] == "arm" and seam["distance"] == pytest.approx(0.5)
    moving = np.zeros((8, 2, 3))
    moving[:, 0, 1] = np.arange(8) * -0.25  # the root bone travels: that is its job
    seam = check.judge_seam(["root", "arm"], rotation, moving, "root", 5, 0.05)
    assert seam["status"] == "ok" and seam["convention"] == "repeat"
    seam = check.judge_seam(["root", "arm"], rotation, moving, None, 5, 0.05)
    assert seam["worst_bone"] == "root" and seam["distance"] == pytest.approx(1.75)


def test_the_limits_move_where_a_seam_stops_being_ok(check):
    rotation = np.array([[quaternion(0)] * 2 for _ in range(5)] + [[quaternion(4)] * 2])
    assert check.judge_seam(["a", "b"], rotation, np.zeros((6, 2, 3)), None, 5, 0.05)["status"] == "ok"
    assert check.judge_seam(["a", "b"], rotation, np.zeros((6, 2, 3)), None, 3, 0.05)["status"] == "warning"
    flat = np.array([[quaternion(0)] * 2 for _ in range(5)] + [[quaternion(40)] * 2])
    jump = check.judge_seam(["a", "b"], flat, np.zeros((6, 2, 3)), None, 5, 0.05)
    assert jump["status"] == "warning" and jump["limits"] == {"degrees": 5, "distance": 0.05}
    with pytest.raises(ValueError, match="at least two frames"):
        check.judge_seam(["a"], rotation[:1], np.zeros((1, 2, 3)), None, 5, 0.05)


# --- runs


@pytest.mark.parametrize(
    ("flags", "found"),
    [
        ([0, 1, 1, 1, 0, 1, 1], [(1, 3), (5, 6)]),
        ([1, 0, 1, 0], []),  # single frames are not a stance
        ([1, 1], [(0, 1)]),
        ([], []),
        ([0, 0, 0], []),
    ],
)
def test_a_stance_is_two_or_more_frames_in_a_row(check, flags, found):
    assert check.runs([bool(flag) for flag in flags]) == found


# --- planted feet


def stride(fps=24, seconds=1.0, speed=1.2, lift=0.2, plant=0.5):
    """One foot, going round: planted for `plant` of the second while the ground moves under it at `speed` (so it
    moves backwards, along +y when the figure faces -y), then swung forward through the air."""
    frames = int(fps * seconds) + 1
    points = np.zeros((frames, 1, 3))
    for frame in range(frames):
        t = frame / fps
        if t <= plant:
            points[frame, 0] = (0.1, speed * t, 0.0)
        else:
            along = (t - plant) / (seconds - plant)
            points[frame, 0] = (0.1, speed * plant * (1 - along), lift * math.sin(math.pi * along))
    return points


FORWARD = [0.0, -1.0, 0.0]
INSIDE = 10 / 24  # seconds judged in a stance of frames 0 to 12 (a foot that stays on the floor): ends left out
LIFTED = 9 / 24  # the same, where the swing foot starts to rise on frame 12, so the stance is frames 0 to 11


def test_the_speed_that_plants_a_foot_is_the_speed_it_slides_back_at(check):
    result = check.judge_feet(["foot.L"], stride(), 24, FORWARD, 0.05, 0.035, None)
    assert result["suggested_travel_speed"] == pytest.approx(1.2, abs=0.01)
    assert (
        result["worst_slide"] < 0.005
        and result["status"] == "ok"
        and result["speed_used"] == pytest.approx(1.2, abs=0.01)
    )
    assert result["segments"][0]["backward_speed"] == pytest.approx(1.2, abs=0.01)
    assert result["planted"]["foot.L"] >= 12


def test_moving_the_figure_at_the_wrong_speed_makes_the_planted_foot_slide(check):
    slow = check.judge_feet(["foot.L"], stride(), 24, FORWARD, 0.05, 0.035, 0.6)
    assert slow["status"] == "warning" and slow["speed_used"] == 0.6
    # the foot goes back at 1.2 m/s and the figure forward at 0.6: 0.6 m/s of slide over the part of the stance judged
    assert slow["worst_slide"] == pytest.approx(0.6 * LIFTED, abs=0.01)
    fast = check.judge_feet(["foot.L"], stride(), 24, FORWARD, 0.05, 0.035, 1.8)
    assert fast["worst_slide"] == pytest.approx(0.6 * LIFTED, abs=0.01)  # too fast slides forward by as much
    exact = check.judge_feet(["foot.L"], stride(), 24, FORWARD, 0.05, 0.035, 1.2)
    assert exact["status"] == "ok"


def test_the_ground_is_the_lowest_any_foot_reaches_and_a_hovering_foot_is_not_planted(check):
    both = np.concatenate([stride(), stride() + [0.0, 0.0, 0.0]], axis=1)
    both[:, 1, 2] += 0.5  # the second foot never comes within reach of the floor
    result = check.judge_feet(["foot.L", "foot.R"], both, 24, FORWARD, 0.05, 0.035, None)
    assert result["planted"]["foot.R"] == 0 and result["planted"]["foot.L"] > 5
    assert {segment["point"] for segment in result["segments"]} == {"foot.L"}


def test_a_clip_that_never_plants_a_foot_is_a_warning_with_no_speed_to_suggest(check):
    air = stride()
    air[:, 0, 2] = np.arange(len(air)) * 0.2  # rising the whole time: only the first frame is on the floor
    result = check.judge_feet(["foot.L"], air, 24, FORWARD, 0.05, 0.035, None)
    assert result["status"] == "warning" and result["segments"] == [] and result["suggested_travel_speed"] is None
    assert result["speed_used"] == 0.0


def test_a_foot_that_slides_sideways_is_caught_whatever_the_speed(check):
    points = stride()
    for frame in range(len(points)):
        if frame / 24 <= 0.5:
            points[frame, 0, 0] += frame * 0.02  # drifts along x while planted
    result = check.judge_feet(["foot.L"], points, 24, FORWARD, 0.05, 0.035, None)
    assert result["status"] == "warning" and result["worst_slide"] > 0.1


def test_forward_can_be_any_horizontal_direction(check):
    points = stride()[:, :, [1, 0, 2]]  # the same stride, but along x
    result = check.judge_feet(["foot.L"], points, 24, [-1.0, 0.0, 0.0], 0.05, 0.035, None)
    assert result["suggested_travel_speed"] == pytest.approx(1.2, abs=0.01) and result["status"] == "ok"
    wrong = check.judge_feet(["foot.L"], points, 24, FORWARD, 0.05, 0.035, None)
    assert wrong["suggested_travel_speed"] == pytest.approx(0.0, abs=1e-6)  # nothing along y: it looks like standing
    assert wrong["worst_slide"] == pytest.approx(1.2 * LIFTED, abs=0.01)


# --- the root


def test_a_figure_that_walks_straight_has_no_drift(check):
    positions = np.array([[0.0, -0.1 * frame, 0.0] for frame in range(25)])
    root = check.judge_root(positions, 24, FORWARD, 1.8)
    assert (
        root["status"] == "ok"
        and root["forward"] == pytest.approx(2.4)
        and root["lateral"] == pytest.approx(0, abs=1e-9)
    )
    assert root["speed"] == pytest.approx(2.4)  # 2.4 units in a second
    assert root["distance"] == pytest.approx(2.4)


def test_sideways_and_vertical_drift_are_each_a_warning(check):
    side = np.array([[0.4 * frame / 24, -0.1 * frame, 0.0] for frame in range(25)])  # 0.4 across in 2.4 along: over 5%
    assert check.judge_root(side, 24, FORWARD, 1.8)["status"] == "warning"
    assert check.judge_root(side, 24, FORWARD, 1.8)["lateral"] == pytest.approx(0.4)
    drift = np.array(
        [[0.0, -0.1 * frame, 0.2 * frame / 24] for frame in range(25)]
    )  # rises 0.2 on a 1.8 figure: over 5%
    assert check.judge_root(drift, 24, FORWARD, 1.8)["status"] == "warning"
    small = np.array([[0.0, -0.1 * frame, 0.05 * frame / 24] for frame in range(25)])  # 0.05: under 0.09
    assert check.judge_root(small, 24, FORWARD, 1.8)["status"] == "ok"
    assert check.judge_root(side, 24, FORWARD, 1.8)["limits"]["vertical"] == pytest.approx(0.09)
    backwards = np.array([[0.0, 0.1 * frame, 0.0] for frame in range(25)])
    assert check.judge_root(backwards, 24, FORWARD, 1.8)["forward"] == pytest.approx(-2.4)


def test_sinking_counts_as_vertical_drift_like_rising(check):
    sink = np.array([[0.0, -0.1 * frame, -0.2 * frame / 24] for frame in range(25)])
    result = check.judge_root(sink, 24, FORWARD, 1.8)
    assert result["status"] == "warning" and result["vertical"] == pytest.approx(-0.2)


def test_sideways_drift_is_judged_against_the_way_travelled_when_that_is_longer_than_the_figure_is_tall(check):
    far = np.array([[0.4 * frame / 24, -0.4 * frame, 0.0] for frame in range(25)])  # 9.6 along, 0.4 across: 4%
    result = check.judge_root(far, 24, FORWARD, 1.8)
    assert result["status"] == "ok" and result["limits"]["lateral"] == pytest.approx(0.48)
    wandering = np.array([[1.0 * frame / 24, -0.4 * frame, 0.0] for frame in range(25)])  # 1.0 across: over 5% of 9.6
    assert check.judge_root(wandering, 24, FORWARD, 1.8)["status"] == "warning"


def test_a_foot_skimming_the_floor_on_its_way_forward_is_swinging_not_standing(check):
    points = stride(lift=0.0)  # the swing stays on the floor, so height alone cannot tell it from the stance
    result = check.judge_feet(["foot.L"], points, 24, FORWARD, 0.05, 0.035, None, still=0.18)
    assert result["planted"]["foot.L"] == 13  # frames 0 to 12, the half second it is carried backwards
    assert len(result["segments"]) == 1 and result["segments"][0]["frames"] == [0, 12]
    assert result["suggested_travel_speed"] == pytest.approx(1.2, abs=0.01)


def test_a_foot_that_creeps_forward_a_little_on_the_figure_is_still_standing(check):
    points = stride(lift=0.0)
    slow = points.copy()
    slow[:13, 0, 1] = 0.6 - np.arange(13) * 0.01  # 0.24 m/s forward on the figure all through the stance
    strict = check.judge_feet(["foot.L"], slow, 24, FORWARD, 0.05, 0.035, None, still=0.1)
    lenient = check.judge_feet(["foot.L"], slow, 24, FORWARD, 0.05, 0.035, None, still=0.3)
    assert strict["planted"]["foot.L"] < 5 and lenient["planted"]["foot.L"] >= 13


def carried(speed):
    """The stride of a figure that the clip moves along -y at `speed`: the planted foot stays put in the world at
    exactly 1.2 m/s, and slides forward over the ground when the figure goes faster."""
    points = stride(lift=0.0)
    travel = -speed * np.arange(len(points)) / 24
    world = points.copy()
    world[:, 0, 1] += travel
    return world, np.stack([np.zeros_like(travel), travel], axis=1)


def test_a_figure_carried_by_the_clip_is_judged_in_the_world_but_its_stance_is_found_on_the_figure(check):
    world, body = carried(1.2)
    result = check.judge_feet(["foot.L"], world, 24, FORWARD, 0.05, 0.035, 0.0, body, 0.18)
    assert result["planted"]["foot.L"] == 13 and result["worst_slide"] < 0.005 and result["status"] == "ok"
    fast_world, fast_body = carried(1.8)  # the figure runs ahead of its feet by 0.6 m/s
    fast = check.judge_feet(["foot.L"], fast_world, 24, FORWARD, 0.05, 0.035, 0.0, fast_body, 0.18)
    assert fast["planted"]["foot.L"] == 13  # still the same stance, so the slide is not hidden
    assert fast["worst_slide"] == pytest.approx(0.6 * INSIDE, abs=0.01) and fast["status"] == "warning"
    blind = check.judge_feet(["foot.L"], fast_world, 24, FORWARD, 0.05, 0.035, 0.0, None, 0.18)
    assert blind["planted"]["foot.L"] < 13  # without the figure's own travel the sliding foot looks like a swing


def test_a_foot_that_only_brushes_the_floor_for_a_moment_is_not_a_stance(check):
    points = stride(lift=0.0)
    points[3:, 0, 2] = 0.4  # on the floor for frames 0 and 1 only: 0.04 s, under the 0.15 s a stance needs
    result = check.judge_feet(["foot.L"], points, 24, FORWARD, 0.05, 0.035, None)
    assert result["planted"]["foot.L"] == 2 and result["segments"] == []  # frame 2 is already leaving the floor
    assert result["status"] == "warning" and result["suggested_travel_speed"] is None


def test_the_first_and_last_frame_of_a_long_stance_are_left_out_because_the_foot_rolls_there(check):
    points = stride(lift=0.0)
    points[0, 0, 1] -= 0.03  # the ball is still settling on the first frame, a little ahead of where it ends up
    points[12, 0, 1] += 0.03  # and has begun to roll back off on the last
    result = check.judge_feet(["foot.L"], points, 24, FORWARD, 0.05, 0.035, None)
    assert result["suggested_travel_speed"] == pytest.approx(1.2, abs=0.01)  # the median of the frames inside
    assert result["worst_slide"] < 0.005 and result["status"] == "ok"
    assert result["segments"][0]["frames"] == [0, 12]  # the stance is still reported whole
    short = stride(lift=0.0, plant=0.2)  # a stance of frames 0 to 4: long enough to count, too short to trim
    short[4, 0, 1] += 0.03  # the same roll on its last frame
    result = check.judge_feet(["foot.L"], short, 24, FORWARD, 0.05, 0.035, None)
    assert result["segments"][0]["frames"] == [0, 4]
    assert result["worst_slide"] == pytest.approx(0.03, abs=0.005)  # so the roll counts as slide


def test_a_point_sweeping_down_through_the_contact_height_is_not_yet_standing(check):
    points = stride(lift=0.0)
    points[0:6, 0, 2] = [0.04, 0.03, 0.02, 0.01, 0.0, 0.0]  # settling onto the floor: low enough, but still falling
    result = check.judge_feet(["foot.L"], points, 24, FORWARD, 0.05, 0.035, None, still=0.18)
    assert result["segments"][0]["frames"][0] >= 4  # 0.01 per frame is 0.24 m/s: faster than a foot may move while down
    assert result["planted"]["foot.L"] <= 9
    flat = check.judge_feet(["foot.L"], stride(lift=0.0), 24, FORWARD, 0.05, 0.035, None, still=0.18)
    assert flat["segments"][0]["frames"][0] == 0
