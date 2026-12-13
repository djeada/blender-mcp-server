"""The geometry behind blender_scene_query, which needs numpy but not Blender."""

import math

import numpy as np
import pytest

from addon import query_math as qm


def test_densify_keeps_every_vertex_and_never_steps_further_than_asked():
    path = np.array([[0, 0, 0], [10, 0, 0], [10, 3, 0]], dtype=float)
    points, index = qm.densify(path, 1.0)
    assert len(points) == 1 + 10 + 3 and np.all(np.diff(index) > 0)
    assert np.linalg.norm(np.diff(points, axis=0), axis=1).max() <= 1.0 + 1e-9
    for vertex, position in ((0, 0.0), (1, 1.0), (2, 2.0)):
        assert path[vertex] in points and position in index
    assert points[np.argmin(abs(index - (1 + 2 / 3)))] == pytest.approx([10, 2, 0])  # two thirds along the last leg
    assert qm.polyline_length(path) == pytest.approx(13.0)


def test_a_single_long_segment_is_still_sampled_densely():
    points, index = qm.densify(np.array([[0, 0, 0], [100, 0, 0]], dtype=float), 0.25)
    assert len(points) == 401 and index[-1] == 1.0


def test_points_inside_a_box_are_at_zero_and_outside_are_measured_to_the_nearest_face_edge_or_corner():
    low, high = np.array([[0.0, 0.0, 0.0]]), np.array([[2.0, 2.0, 2.0]])
    probes = np.array([[1, 1, 1], [5, 1, 1], [-1, -1, 1], [3, 4, 2 + 12]], dtype=float)
    distances = qm.point_box_distances(probes, low, high)[:, 0]
    assert distances == pytest.approx([0.0, 3.0, math.sqrt(2), math.sqrt(1 + 4 + 144)])


def test_the_nearest_sample_to_each_box_is_found_in_blocks_of_any_size():
    rng = np.random.default_rng(1)
    samples = rng.uniform(-50, 50, (300, 3))
    centres = rng.uniform(-50, 50, (40, 3))
    low, high = centres - 1.0, centres + 1.0
    full = qm.point_box_distances(samples, low, high)
    for block in (10, 400, 10_000_000):
        best, where = qm.nearest_boxes(samples, low, high, block=block)
        assert best == pytest.approx(full.min(axis=0))
        assert np.array_equal(where, full.argmin(axis=0))


def _slope():
    """Two triangles of a plane that rises 0.5 per metre along x, from x = -2 to 2."""
    points = np.array([[-2, -2, -1], [2, -2, 1], [2, 2, 1], [-2, 2, -1]], dtype=float)
    return points, np.array([[0, 1, 2], [0, 2, 3]])


def test_the_waterline_is_where_the_surface_crosses_the_level_and_distance_is_measured_to_it():
    points, triangles = _slope()
    chords = qm.waterline_segments(points, triangles, 0.0)
    assert len(chords) == 2 and chords[:, :, 0] == pytest.approx(0.0)  # x = 0 along the whole width
    assert sorted(chords[:, :, 1].ravel()) == pytest.approx([-2, 0, 0, 2], abs=1e-9)  # the chords join end to end
    xy = np.array([[2.0, 0.0], [-1.5, 1.0], [0.0, 0.0]])
    assert qm.distances_to_segments(xy, chords) == pytest.approx([2.0, 1.5, 0.0])
    # The plane only reaches z = 1, so a level of 1.5 is never crossed.
    assert len(qm.waterline_segments(points, triangles, 1.5)) == 0
    assert math.isinf(qm.distances_to_segments(xy, np.empty((0, 2, 2)))[0])
    assert len(qm.waterline_segments(points, np.empty((0, 3), dtype=int), 0.0)) == 0


def test_the_waterline_of_a_cone_is_a_ring_at_the_right_radius():
    count = 32
    angles = np.linspace(0, math.tau, count, endpoint=False)
    ring = np.column_stack([10 * np.cos(angles), 10 * np.sin(angles), np.zeros(count)])
    points = np.vstack([[0, 0, 5.0], ring])  # a peak 5 m high that meets z = 0 at radius 10
    triangles = np.array([[0, 1 + i, 1 + (i + 1) % count] for i in range(count)])
    chords = qm.waterline_segments(points, triangles, 2.5)  # halfway up: radius 5
    assert len(chords) == count
    radii = np.linalg.norm(chords.reshape(-1, 2), axis=1)
    assert radii == pytest.approx(5.0)  # every crossing is the midpoint of an edge from the peak to the rim
    distance = qm.distances_to_segments(np.array([[0.0, 0.0], [7.0, 0.0]]), chords)
    assert distance[0] == pytest.approx(5.0 * math.cos(math.pi / count)) and distance[1] == pytest.approx(2.0)


def test_barycentric_weights_interpolate_inside_and_clamp_outside():
    a, b, c = np.array([0.0, 0, 0]), np.array([4.0, 0, 0]), np.array([0.0, 4, 0])
    weights = qm.barycentric(np.array([1.0, 1.0, 0.0]), a, b, c)
    assert weights == pytest.approx([0.5, 0.25, 0.25]) and weights.sum() == pytest.approx(1)
    assert qm.barycentric(np.array([-5.0, -5.0, 0.0]), a, b, c).sum() == pytest.approx(1)
    assert qm.barycentric(a, a, a, a) == pytest.approx([1, 0, 0])  # a degenerate triangle must not divide by zero


@pytest.mark.parametrize(
    ("normal", "degrees"),
    [((0, 0, 1), 0.0), ((0, 0, 2), 0.0), ((1, 0, 1), 45.0), ((1, 0, 0), 90.0), ((0, 0, -1), 180.0)],
)
def test_slope_is_the_angle_from_straight_up(normal, degrees):
    assert qm.slope_degrees(normal) == pytest.approx(degrees)


def test_box_corners_are_the_eight_extremes():
    corners = qm.box_corners([0, 0, 0], [1, 2, 3])
    assert (
        corners.shape == (8, 3)
        and corners.min(axis=0).tolist() == [0, 0, 0]
        and corners.max(axis=0).tolist() == [1, 2, 3]
    )
