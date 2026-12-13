"""The numbers behind blender_reference_compare, checked on synthetic pictures. Needs numpy, not Blender."""

import numpy as np
import pytest

from addon import reference_math as rm


def flat(value, width=40, height=30):
    colour = np.broadcast_to(np.asarray(value, dtype=np.float32), (3,))
    return np.tile(colour, (height, width, 1)).astype(np.float32)


def sky_and_sea(width=40, height=30):
    """Bright top half, dark bottom half, a red square in the bottom right."""
    image = np.zeros((height, width, 3), dtype=np.float32)
    image[: height // 2] = (0.6, 0.7, 0.9)
    image[height // 2 :] = (0.1, 0.2, 0.3)
    image[height // 2 :, width // 2 :] = (0.8, 0.1, 0.1)
    return image


REGIONS = [
    {"name": "sky", "box": [0.0, 0.0, 1.0, 0.5]},
    {"name": "sea", "box": [0.0, 0.5, 0.5, 1.0]},
    {"name": "boat", "box": [0.5, 0.5, 1.0, 1.0]},
]


def table(render, reference, regions=REGIONS):
    return {row["name"]: row for row in (rm.compare_region(render, reference, r) for r in rm.parse_regions(regions))}


# --- identical and known-different pictures


def test_identical_pictures_have_every_ratio_equal_to_one_and_no_histogram_distance():
    picture = sky_and_sea()
    for row in table(picture, picture.copy()).values():
        assert (
            row["luminance_ratio"] == 1.0 and row["rgb_ratio"] == [1.0, 1.0, 1.0] and row["luminance_difference"] == 0.0
        )
    whole = rm.whole_image(picture, picture.copy())
    assert whole["luminance_ratio"] == 1.0 and whole["histogram"] == {"distance": 0.0, "overlap": 1.0, "bins": 64}


@pytest.mark.parametrize("factor", [0.25, 0.5, 0.8, 1.5])
def test_a_known_brightness_change_gives_exactly_that_ratio_in_every_region_and_channel(factor):
    reference = sky_and_sea() * 0.5
    render = reference * factor
    for row in table(render, reference).values():
        assert row["luminance_ratio"] == pytest.approx(factor, abs=2e-4)
        assert row["rgb_ratio"] == pytest.approx([factor] * 3, abs=2e-4)
    assert rm.whole_image(render, reference)["luminance_ratio"] == pytest.approx(factor, abs=2e-4)


def test_a_change_in_one_region_shows_in_that_region_only():
    reference = sky_and_sea()
    render = reference.copy()
    render[15:, :20] *= 0.5  # the sea is half as bright
    rows = table(render, reference)
    assert rows["sea"]["luminance_ratio"] == pytest.approx(0.5, abs=1e-3)
    assert rows["sky"]["luminance_ratio"] == 1.0 and rows["boat"]["luminance_ratio"] == 1.0
    assert rows["sea"]["luminance_difference"] < 0 and rows["sea"]["render"]["rgb"] == pytest.approx([0.05, 0.1, 0.15])


def test_colour_shifts_show_in_the_channel_ratios_while_luminance_can_stay_put():
    reference, render = flat((0.4, 0.4, 0.4)), flat((0.5, 0.4, 0.3))
    row = table(render, reference, [{"name": "all", "box": [0, 0, 1, 1]}])["all"]
    assert row["rgb_ratio"] == pytest.approx([1.25, 1.0, 0.75]) and row["luminance_ratio"] == pytest.approx(
        (0.5 * 0.2126 + 0.4 * 0.7152 + 0.3 * 0.0722) / 0.4, abs=1e-3
    )


def test_a_region_is_measured_where_the_box_says_with_the_top_row_first():
    picture = sky_and_sea()
    rows = table(picture, picture)
    assert rows["sky"]["render"]["rgb"] == pytest.approx([0.6, 0.7, 0.9])
    assert rows["sea"]["render"]["rgb"] == pytest.approx([0.1, 0.2, 0.3])
    assert (
        rows["boat"]["render"]["rgb"] == pytest.approx([0.8, 0.1, 0.1]) and rows["boat"]["render"]["pixels"] == 20 * 15
    )


def test_pictures_of_different_sizes_are_compared_in_the_same_fractions_of_the_frame():
    small, large = sky_and_sea(40, 30), sky_and_sea(160, 120)
    rows = table(small, large)
    assert all(row["luminance_ratio"] == 1.0 for row in rows.values())
    assert rows["boat"]["render"]["pixels"] == 20 * 15 and rows["boat"]["reference"]["pixels"] == 80 * 60


def test_a_black_reference_gives_no_ratio_and_a_dark_one_is_flagged():
    row = table(flat(0.2), flat(0.0), [{"name": "all", "box": [0, 0, 1, 1]}])["all"]
    assert row["luminance_ratio"] is None and row["rgb_ratio"] == [None] * 3 and row["low_signal"] is True
    dim = table(flat(0.02), flat(0.01), [{"name": "all", "box": [0, 0, 1, 1]}])["all"]
    assert dim["luminance_ratio"] == pytest.approx(2.0) and dim["low_signal"] is True
    assert "low_signal" not in table(flat(0.2), flat(0.2), [{"name": "all", "box": [0, 0, 1, 1]}])["all"]


# --- boxes


@pytest.mark.parametrize(
    ("box", "expected", "clamped"),
    [
        ([0.1, 0.2, 0.3, 0.4], [0.1, 0.2, 0.3, 0.4], False),
        ([0, 0, 1, 1], [0, 0, 1, 1], False),
        ([-0.5, -1, 0.5, 2], [0, 0, 0.5, 1], True),
        ([0.2, 0.2, 7, 7], [0.2, 0.2, 1, 1], True),
        ((0.25, 0.25, 0.75, 0.75), [0.25, 0.25, 0.75, 0.75], False),
    ],
)
def test_boxes_are_clamped_to_the_picture_and_say_so(box, expected, clamped):
    result, changed = rm.parse_box(box, "box")
    assert result == expected and changed is clamped


@pytest.mark.parametrize(
    ("box", "message"),
    [
        ([0.5, 0.5, 0.5, 0.9], "x1 greater than x0"),
        ([0.5, 0.5, 0.9, 0.2], "y1 greater than y0"),
        ([0.9, 0.1, 0.1, 0.5], "x1 greater than x0"),
        ([1.5, 0, 2, 1], "lies outside the image"),
        ([-3, -3, -1, -1], "lies outside the image"),
        ([0, 0, 1], "must be \\[x0, y0, x1, y1\\]"),
        ("0 0 1 1", "must be \\[x0, y0, x1, y1\\]"),
        ([0, 0, 1, float("nan")], "four finite numbers"),
        ([0, 0, float("inf"), 1], "four finite numbers"),
        ([0, 0, "1", 1], "four finite numbers"),
        ([0, 0, True, 1], "four finite numbers"),
        (None, "must be \\[x0, y0, x1, y1\\]"),
    ],
)
def test_boxes_that_cannot_describe_an_area_are_refused(box, message):
    with pytest.raises(ValueError, match=message):
        rm.parse_box(box, "box")


def test_regions_are_validated_as_a_set():
    parsed = rm.parse_regions([{"name": "a", "box": [-1, 0, 0.5, 1]}, {"box": [0.5, 0, 1, 1]}])
    assert parsed == [
        {"name": "a", "box": [0.0, 0.0, 0.5, 1.0], "clamped": True},
        {"name": "region2", "box": [0.5, 0.0, 1.0, 1.0], "clamped": False},
    ]
    for bad, message in (
        ([], "from 1 to 40"),
        ("sky", "from 1 to 40"),
        ([{"name": "a", "box": [0, 0, 1, 1]}] * 2, "used twice"),
        ([{"name": "", "box": [0, 0, 1, 1]}], "1-40 characters"),
        ([{"name": "x" * 41, "box": [0, 0, 1, 1]}], "1-40 characters"),
        ([{"name": "a"}], "must be \\{name, box\\}"),
        ([{"name": "a", "box": [0, 0, 1, 1], "extra": 1}], "must be \\{name, box\\}"),
        (["a"], "must be \\{name, box\\}"),
        ([{"name": "a", "box": [0, 0, 1, 1]}] * 41, "from 1 to 40"),
        ([{"name": "a", "box": [0, 0, 0, 1]}], "regions\\[0\\] 'a' box needs x1"),
    ):
        with pytest.raises(ValueError, match=message):
            rm.parse_regions(bad)


def test_a_sliver_of_a_box_still_covers_a_pixel_and_the_edge_is_never_passed():
    assert rm.pixel_box([0.0, 0.0, 0.001, 0.001], 40, 30) == (0, 0, 1, 1)
    assert rm.pixel_box([0.999, 0.999, 1.0, 1.0], 40, 30) == (39, 29, 40, 30)
    assert rm.pixel_box([0.0, 0.0, 1.0, 1.0], 40, 30) == (0, 0, 40, 30)
    assert rm.pixel_box([0.26, 0.26, 0.74, 0.74], 40, 30) == (10, 7, 30, 23)
    stats = rm.region_stats(sky_and_sea(), [0.999, 0.999, 1.0, 1.0])
    assert stats["pixels"] == 1 and stats["rgb"] == pytest.approx([0.8, 0.1, 0.1])


# --- histograms


def test_the_histogram_distance_is_the_average_shift_in_brightness():
    shifted = rm.histogram_distance(flat(0.25), flat(0.75))
    assert shifted["distance"] == pytest.approx(0.5, abs=0.02) and shifted["overlap"] == 0.0
    near = rm.histogram_distance(flat(0.50), flat(0.55))
    assert near["distance"] == pytest.approx(0.05, abs=0.02)
    assert (
        rm.histogram_distance(flat(0.2), flat(0.9))["distance"]
        > rm.histogram_distance(flat(0.2), flat(0.4))["distance"]
    )
    half = np.concatenate([flat(0.2, 20), flat(0.8, 20)], axis=1)
    assert rm.histogram_distance(half, flat(0.2, 40))["overlap"] == pytest.approx(0.5, abs=0.01)
    assert rm.histogram_distance(half, flat(0.2, 40)) == rm.histogram_distance(flat(0.2, 40), half) | {
        "distance": rm.histogram_distance(half, flat(0.2, 40))["distance"]
    }


# --- fitting two shapes together


def test_pictures_of_different_shape_are_flagged_and_can_be_cropped_to_match():
    wide, boxy = sky_and_sea(64, 27), sky_and_sea(40, 30)
    same = rm.match_aspect(boxy, boxy, "stretch")
    assert same[2]["matched"] is True and same[0] is boxy
    a, b, info = rm.match_aspect(wide, boxy, "stretch")
    assert (
        info["matched"] is False and a.shape == wide.shape and info["render_aspect"] == pytest.approx(2.3704, abs=1e-3)
    )
    a, b, info = rm.match_aspect(wide, boxy, "crop")
    assert (
        info["matched"] is True and info["cropped"] == "render" and a.shape[0] == 27 and a.shape[1] == 36 and b is boxy
    )
    a, b, info = rm.match_aspect(boxy, wide, "crop")
    assert info["cropped"] == "reference" and b.shape[1] / b.shape[0] == pytest.approx(40 / 30, abs=0.04)
    tall = flat(0.5, 20, 40)
    a, b, info = rm.match_aspect(boxy, tall, "crop")
    assert info["cropped"] == "render" and a.shape[1] / a.shape[0] == pytest.approx(0.5, abs=0.05)


def test_cropping_keeps_the_centre_of_the_wider_picture():
    wide = np.zeros((10, 40, 3), dtype=np.float32)
    wide[:, 15:25] = 1.0  # the middle fifth
    cropped, _, _ = rm.match_aspect(wide, flat(0.5, 10, 10), "crop")
    assert cropped.shape[:2] == (10, 10) and cropped.min() == 1.0


# --- pictures


def test_resizing_averages_by_area_and_keeps_the_mean():
    checker = np.zeros((8, 8, 3), dtype=np.float32)
    checker[::2, ::2] = checker[1::2, 1::2] = 1.0
    half = rm.resize(checker, 4, 4)
    assert half.shape == (4, 4, 3) and np.allclose(half, 0.5)
    for width, height in ((3, 5), (13, 7), (8, 8), (1, 1), (16, 16)):
        out = rm.resize(sky_and_sea(), width, height)
        assert out.shape == (height, width, 3) and out.mean() == pytest.approx(sky_and_sea().mean(), abs=0.02)
    assert rm.resize(checker, 8, 8) is checker


def test_fit_inside_shrinks_the_long_side_and_never_enlarges():
    big = flat(0.3, 200, 100)
    assert rm.fit_inside(big, 50).shape[:2] == (25, 50)
    assert rm.fit_inside(big, 500) is big or rm.fit_inside(big, 500).shape == big.shape
    assert rm.fit_inside(flat(0.3, 100, 400), 100).shape[:2] == (100, 25)


def test_the_side_by_side_puts_the_render_left_and_outlines_each_region_in_its_own_colour():
    render, reference = flat(0.2, 40, 30), flat(0.8, 40, 30)
    image = rm.side_by_side(render, reference, REGIONS, gap=4)
    assert image.shape == (30, 84, 3)
    assert image[10, 20, 0] == pytest.approx(0.2) and image[10, 64, 0] == pytest.approx(0.8)
    assert np.allclose(image[:, 40:44], 0.5)
    assert tuple(image[0, 5]) == pytest.approx(rm.OUTLINES[0]) and tuple(image[0, 49]) == pytest.approx(rm.OUTLINES[0])
    assert tuple(image[29, 5]) == pytest.approx(rm.OUTLINES[1])  # the sea box ends on the bottom row
    assert np.allclose(rm.side_by_side(render, reference, [], gap=4)[:, :40], render)


def test_the_overlay_blends_the_reference_over_the_render():
    render, reference = flat(0.2), flat(0.8)
    assert np.allclose(rm.overlay(render, reference, 0.5), 0.5)
    assert np.allclose(rm.overlay(render, reference, 0.0), render) and np.allclose(
        rm.overlay(render, reference, 1.0), reference
    )


def test_edges_are_red_for_the_render_cyan_for_the_reference_and_white_where_they_agree():
    left = np.zeros((20, 40, 3), dtype=np.float32)
    left[:, :20] = 1.0  # a vertical edge at x=20
    shifted = np.zeros_like(left)
    shifted[:, :30] = 1.0  # at x=30
    agree = rm.edges(left, left)
    assert agree[10, 20].min() > 0.9 and agree[10, 5].max() == 0.0
    apart = rm.edges(left, shifted)
    assert apart[10, 20, 0] > 0.9 and apart[10, 20, 1] == 0.0  # only the render has an edge here
    assert apart[10, 30, 1] > 0.9 and apart[10, 30, 0] == 0.0  # only the reference has one here
    assert rm.edges(flat(0.5), flat(0.5)).max() == 0.0


def test_float_pictures_are_brought_to_display_values_before_they_are_compared():
    linear = np.array([[[0.0, 0.0031308, 0.18], [1.0, 2.0, -1.0], [0.5, 0.5, 0.5]]], dtype=np.float32)
    encoded = rm.srgb_encode(linear)
    assert (
        encoded[0, 0, 0] == 0.0
        and encoded[0, 0, 1] == pytest.approx(0.0404, abs=1e-3)
        and encoded[0, 0, 2] == pytest.approx(0.4614, abs=1e-3)
    )
    assert encoded[0, 1].tolist() == pytest.approx([1.0, 1.0, 0.0]) and encoded[0, 2, 0] == pytest.approx(
        0.7354, abs=1e-3
    )
