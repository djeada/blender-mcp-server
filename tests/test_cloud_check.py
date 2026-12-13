"""The reading of a cloud check: shapes of cloud opacity (top row first) in, numbers and a plain description out.

The recipe is a script that needs Blender, so these load only its two pure functions."""

import ast
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "examples" / "library" / "cloud_layer.py"


@pytest.fixture(scope="module")
def judge():
    tree = ast.parse(SOURCE.read_text())
    wanted = [
        node
        for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in ("components", "judge"))
        or (isinstance(node, ast.Assign) and node.targets[0].id in ("STRAIGHT_SKYLINE", "CHECK_WIDTH"))
    ]
    namespace: dict = {}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(SOURCE), "exec"), namespace)  # noqa: S102
    return namespace["judge"]


def grid(rows, columns, fill):
    """A frame of opacity: fill(y, x) gives 0 to 1."""
    return [[fill(y, x) for x in range(columns)] for y in range(rows)]


W, H = 160, 90


def slab(top=40, bottom=55):
    return grid(H, W, lambda y, x: 1.0 if top <= y < bottom else 0.0)


def heaps(base=60, spacing=20, wide=14):
    def fill(y, x):
        centre = (x // spacing) * spacing + spacing // 2
        height = 12 + 14 * (((x // spacing) * 7) % 3)
        inside = abs(x - centre) < wide // 2 * (1 - (base - y) / (height * 1.6)) if y < base else False
        return 1.0 if (base - height <= y < base and inside) or y == base else 0.0

    return grid(H, W, fill)


def test_a_slab_with_straight_edges_reads_as_a_flat_block_and_says_what_to_do(judge):
    report, warnings = judge(slab(), 5000, 100000)
    assert report["reads_as"] == "flat block" and report["rectangularity"] > 0.95
    assert report["skyline_roughness"] < 0.01 and report["bounds_in_frame"][0] == 0.0
    assert len(warnings) == 1 and "style cumulus" in warnings[0]


def test_separate_heaps_read_as_heaps_without_a_warning(judge):
    report, warnings = judge(heaps(), 5000, 100000)
    # Their flat bases join them into one connected shape, as in a render; the ragged top edge is what tells them apart.
    assert report["reads_as"] == "heaps" and warnings == [] and report["skyline_roughness"] > 0.045
    assert report["bounds_in_frame"][2] - report["bounds_in_frame"][0] > 0.8


def test_a_thin_strip_across_the_frame_is_a_band(judge):
    report, warnings = judge(slab(44, 48), 5000, 100000)
    assert report["reads_as"] == "thin band" and "edge-on" in warnings[0]


def test_a_frame_full_of_cloud_is_an_overcast_sheet(judge):
    report, warnings = judge(grid(H, W, lambda y, x: 1.0), 500, 100000)
    assert report["reads_as"] == "overcast sheet" and report["coverage"] == 1.0 and "overcast" in warnings[0]


def test_an_empty_frame_says_no_cloud_shows(judge):
    report, warnings = judge(grid(H, W, lambda y, x: 0.0), 500, 100000)
    assert report["reads_as"] == "none" and report["bounds_in_frame"] is None and report["coverage"] == 0.0
    assert "No cloud shows" in warnings[0]


def test_a_clip_end_short_of_the_far_side_is_called_out_first(judge):
    _, warnings = judge(slab(), 9000, 100)
    assert "clip end (100 m)" in warnings[0] and "9000 m" in warnings[0]
    _, none = judge(slab(), 90, 100)
    assert not any("clip end" in text for text in none)


def test_one_round_cloud_is_one_cloud_not_a_slab(judge):
    def blob(y, x):
        return 1.0 if (x - 80) ** 2 + (y - 50) ** 2 < 15**2 else 0.0

    report, warnings = judge(grid(H, W, blob), 5000, 100000)
    assert report["reads_as"] == "one cloud" and report["clouds"] == 1 and warnings == []
    assert 0.7 < report["rectangularity"] < 0.85


def test_faint_haze_below_half_opacity_is_not_counted_as_cloud(judge):
    report, _ = judge(grid(H, W, lambda y, x: 0.3 if 40 <= y < 55 else 0.0), 5000, 100000)
    assert report["coverage"] == 0.0 and report["mean_opacity"] == pytest.approx(0.3 * 15 / 90, abs=0.001)


def test_clouds_cut_by_the_top_of_the_frame_are_not_called_a_slab(judge):
    # The frame edge is a perfectly straight line; a ragged cumulus field behind it must not read as a flat block.
    cut = slab(0, 25)
    report, warnings = judge(cut, 5000, 100000)
    assert report["reads_as"] == "cut off at the top" and report["bounds_in_frame"][1] == 0.0
    assert len(warnings) == 1 and "tilt the camera up" in warnings[0] and "flat" not in warnings[0]


def test_a_slab_that_starts_below_the_top_is_still_a_flat_block(judge):
    report, _ = judge(slab(1, 26), 5000, 100000)
    assert report["reads_as"] == "flat block"


def test_a_nearly_rectangular_block_with_a_ragged_top_edge_is_heaps_not_a_slab(judge):
    # Rectangularity alone cannot tell them apart; the top edge does. Every other column is six rows taller.
    ragged = grid(H, W, lambda y, x: 1.0 if (34 if (x // 4) % 2 else 40) <= y < 55 else 0.0)
    report, warnings = judge(ragged, 5000, 100000)
    assert report["rectangularity"] > 0.8 and report["skyline_roughness"] > 0.045
    assert report["reads_as"] == "heaps" and warnings == []
    smooth, _ = judge(slab(37, 55), 5000, 100000)
    assert smooth["reads_as"] == "flat block"
