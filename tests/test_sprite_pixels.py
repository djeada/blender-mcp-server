"""The pixel work of the sprite recipes, which needs numpy but not Blender.

`sprite-atlas` runs end to end here: its pictures are read by a small PNG decoder when there is no Blender. The
numbers in these tests are worked out by hand from the fixtures, not copied from the output.
"""

import json
import math
import re
import struct
import zlib
from pathlib import Path

import numpy as np
import pytest

from blender_mcp_server.recipes import get_recipe

ATLAS = get_recipe("sprite-atlas").source()
RENDER = get_recipe("sprite-render").source()


def _module(source):
    """Every function of a recipe, by running it with arguments that stop at once."""
    namespace = {"args": {}}
    exec(compile(source, "recipe.py", "exec"), namespace)
    return namespace


PIXELS = _module(ATLAS)


@pytest.fixture(scope="module")
def px():
    """The atlas recipe's pixel section as a namespace."""
    return type("Pixels", (), PIXELS)


def _run(source, args):
    namespace = {"args": args}
    exec(compile(source, "recipe.py", "exec"), namespace)
    return namespace["__result__"]


def _solid(width, height, color, alpha=255):
    frame = np.zeros((height, width, 4), dtype=np.uint8)
    frame[..., :3] = color
    frame[..., 3] = alpha
    return frame


# --- png


def _filtered_png(rgba, kind, depth=8):
    """Encode with one PNG row filter for every row, to exercise the decoder's unfiltering."""
    height, width = rgba.shape[:2]
    rows = rgba.reshape(height, width * 4).astype(np.int32)
    step = 4
    out = []
    for y in range(height):
        row, up = rows[y], rows[y - 1] if y else np.zeros_like(rows[y])
        line = np.zeros(len(row), dtype=np.int32)
        for i in range(len(row)):
            left = row[i - step] if i >= step else 0
            corner = up[i - step] if i >= step else 0
            if kind == 0:
                guess = 0
            elif kind == 1:
                guess = left
            elif kind == 2:
                guess = up[i]
            elif kind == 3:
                guess = (left + up[i]) >> 1
            else:
                estimate = left + up[i] - corner
                near = (abs(estimate - left), abs(estimate - up[i]), abs(estimate - corner))
                guess = (left, up[i], corner)[near.index(min(near))]
            line[i] = (row[i] - guess) & 255
        out.append(bytes([kind]) + line.astype(np.uint8).tobytes())

    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, depth, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"".join(out)))
        + chunk(b"IEND", b"")
    )


def test_a_png_round_trips_exactly_including_the_colour_under_clear_pixels(px):
    rng = np.random.default_rng(3)
    picture = rng.integers(0, 256, (9, 13, 4), dtype=np.uint8)
    picture[0, :, 3] = 0  # a clear pixel keeps whatever colour it had
    assert np.array_equal(px.decode_png(px.png_bytes(picture)), picture)
    assert px.png_bytes(picture) == px.png_bytes(picture.copy())  # the same array, the same bytes


@pytest.mark.parametrize("kind", [0, 1, 2, 3, 4])
def test_every_png_row_filter_is_undone(px, kind):
    rng = np.random.default_rng(kind)
    picture = rng.integers(0, 256, (7, 11, 4), dtype=np.uint8)
    assert np.array_equal(px.decode_png(_filtered_png(picture, kind)), picture)


def test_greyscale_palette_and_sixteen_bit_pngs_decode_to_rgba(px):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data) & 0xFFFFFFFF)

    def png(width, height, depth, color, rows, extra=b""):
        header = struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, 0)
        body = zlib.compress(b"".join(b"\x00" + row for row in rows))
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + extra + chunk(b"IDAT", body) + chunk(b"IEND", b"")

    grey = px.decode_png(png(2, 1, 8, 0, [bytes([10, 200])]))
    assert grey.tolist() == [[[10, 10, 10, 255], [200, 200, 200, 255]]]
    grey_alpha = px.decode_png(png(1, 1, 8, 4, [bytes([50, 7])]))
    assert grey_alpha.tolist() == [[[50, 50, 50, 7]]]
    colors = chunk(b"PLTE", bytes([255, 0, 0, 0, 255, 0])) + chunk(b"tRNS", bytes([255, 0]))
    indexed = px.decode_png(png(2, 1, 8, 3, [bytes([0, 1])], colors))
    assert indexed.tolist() == [[[255, 0, 0, 255], [0, 255, 0, 0]]]
    deep = px.decode_png(png(1, 1, 16, 6, [struct.pack(">4H", 0xFF00, 0x8000, 0x0100, 0xFFFF)]))
    assert deep.tolist() == [[[255, 128, 1, 255]]]  # the high byte of each sample


def test_a_png_it_cannot_read_is_refused_with_a_reason(px):
    with pytest.raises(ValueError, match="not a PNG"):
        px.decode_png(b"GIF89a")
    interlaced = bytearray(px.png_bytes(_solid(2, 2, (1, 2, 3))))
    interlaced[28] = 1  # the interlace byte of IHDR
    interlaced[29:33] = struct.pack(">I", zlib.crc32(bytes(interlaced[12:29])) & 0xFFFFFFFF)
    with pytest.raises(ValueError, match="interlaced"):
        px.decode_png(bytes(interlaced))


# --- reducing frames


def test_nearest_keeps_the_centre_pixel_of_each_block_and_box_averages_by_alpha(px):
    frame = np.zeros((4, 4, 4), dtype=np.uint8)
    for y in range(4):
        for x in range(4):
            frame[y, x] = (x * 10 + y, 0, 0, 255)
    nearest = px.downscale_frame(frame, 2, "nearest")
    assert nearest.shape == (2, 2, 4) and nearest[0, 0, 0] == frame[1, 1, 0] and nearest[1, 1, 0] == frame[3, 3, 0]
    box = px.downscale_frame(frame, 2, "box")
    assert box[0, 0, 0] == 6  # (0 + 1 + 10 + 11) / 4 = 5.5, which rounds half to even


def test_a_clear_pixel_does_not_darken_the_colour_of_its_block(px):
    frame = np.zeros((2, 2, 4), dtype=np.uint8)
    frame[0, 0] = (200, 100, 50, 255)  # one opaque pixel in a block of three clear ones
    out = px.downscale_frame(frame, 2, "box")
    assert out[0, 0].tolist() == [200, 100, 50, 64]  # the colour stays; the alpha is a quarter


def test_a_frame_that_does_not_divide_by_the_factor_is_refused(px):
    with pytest.raises(ValueError, match="does not divide by 3"):
        px.downscale_frame(_solid(8, 8, (1, 2, 3)), 3, "box")
    assert px.downscale_frame(_solid(8, 8, (1, 2, 3)), 1, "box").shape == (8, 8, 4)


@pytest.mark.parametrize(
    ("alpha", "threshold", "expected"), [(127, 128, 0), (128, 128, 255), (255, 128, 255), (1, 1, 255)]
)
def test_alpha_is_hardened_at_the_threshold_and_clear_pixels_lose_their_colour(px, alpha, threshold, expected):
    out = px.harden_alpha(_solid(1, 1, (9, 8, 7), alpha), threshold)
    assert out[0, 0, 3] == expected
    assert out[0, 0, :3].tolist() == ([9, 8, 7] if expected else [0, 0, 0])


def test_threshold_zero_keeps_partial_alpha(px):
    assert px.harden_alpha(_solid(1, 1, (9, 8, 7), 77), 0)[0, 0].tolist() == [9, 8, 7, 77]


# --- palettes


def test_median_cut_returns_every_colour_when_there_are_few_and_never_more_than_asked(px):
    colors = np.array([[0, 0, 0], [255, 0, 0], [0, 255, 0]])
    assert sorted(px.median_cut(colors, np.array([5, 1, 1]), 8).tolist()) == sorted(colors.tolist())
    rng = np.random.default_rng(1)
    many = np.unique(rng.integers(0, 256, (500, 3)), axis=0)
    cut = px.median_cut(many, np.ones(len(many), dtype=int), 16)
    assert 1 <= len(cut) <= 16 and cut.min() >= 0 and cut.max() <= 255


def test_median_cut_separates_groups_of_colours_that_are_far_apart(px):
    near_red = [[250, 0, 0], [255, 5, 0], [245, 0, 5]]
    near_blue = [[0, 0, 250], [5, 0, 255], [0, 5, 245]]
    cut = px.median_cut(np.array(near_red + near_blue), np.ones(6, dtype=int), 2)
    assert len(cut) == 2
    assert sorted(cut.tolist(), key=lambda c: c[0]) == [[2, 2, 250], [250, 2, 2]]  # the mean of each group, rounded


def test_median_cut_is_weighted_so_a_common_colour_gets_its_own_entry(px):
    colors = np.array([[10, 10, 10], [200, 200, 200], [210, 210, 210], [220, 220, 220]])
    cut = px.median_cut(colors, np.array([1000, 1, 1, 1]), 2)
    assert [10, 10, 10] in cut.tolist()


def test_the_split_follows_the_weight_not_the_number_of_distinct_colours(px):
    colors = np.array([[0, 0, 0], [100, 0, 0], [200, 0, 0], [210, 0, 0]])
    cut = px.median_cut(colors, np.array([1, 1, 1, 1000]), 2)
    assert cut.tolist() == [
        [100, 0, 0],
        [210, 0, 0],
    ]  # the heavy colour alone on one side; by count alone it would be [50, 210]


def test_the_same_colours_in_any_order_give_the_same_palette(px):
    rng = np.random.default_rng(5)
    colors = np.unique(rng.integers(0, 256, (200, 3)), axis=0)
    counts = rng.integers(1, 9, len(colors))
    first = px.median_cut(colors, counts, 12)
    order = rng.permutation(len(colors))
    assert np.array_equal(first, px.median_cut(colors[order], counts[order], 12))


def test_palettes_are_ordered_dark_to_light(px):
    ordered = px.sort_palette([[255, 255, 255], [0, 0, 0], [255, 0, 0], [0, 0, 255]])
    assert ordered.tolist() == [
        [0, 0, 0],
        [0, 0, 255],
        [255, 0, 0],
        [255, 255, 255],
    ]  # by luma: black, blue, red, white


def test_nearest_palette_takes_the_closest_and_the_lowest_index_on_a_tie(px):
    palette = np.array([[0, 0, 0], [100, 0, 0], [200, 0, 0]])
    got = px.nearest_palette(np.array([[10, 0, 0], [60, 0, 0], [150, 0, 0], [250, 0, 0]]), palette)
    assert got.tolist() == [0, 1, 1, 2]  # 150 is 50 from both 100 and 200: the lower index
    big = np.zeros((5000, 3), dtype=np.int32)
    big[2500:] = (200, 0, 0)
    assert px.nearest_palette(big, palette).tolist() == [0] * 2500 + [2] * 2500  # more than one chunk


def test_the_bayer_matrices_use_every_threshold_once_and_average_to_zero(px):
    for size in (2, 4, 8):
        matrix = px.bayer(size)
        assert matrix.shape == (size, size) and len(np.unique(matrix)) == size * size
        assert abs(matrix.mean()) < 1e-9 and matrix.min() > -0.5 and matrix.max() < 0.5


def test_quantizing_without_dither_maps_to_the_nearest_colour_and_keeps_clear_pixels_clear(px):
    palette = np.array([[0, 0, 0], [255, 255, 255]])
    frame = np.zeros((1, 3, 4), dtype=np.uint8)
    frame[0, 0] = (90, 90, 90, 255)
    frame[0, 1] = (170, 170, 170, 255)
    out = px.quantize(frame, palette, "none")
    assert out[0, 0].tolist() == [0, 0, 0, 255] and out[0, 1].tolist() == [255, 255, 255, 255]
    assert out[0, 2].tolist() == [0, 0, 0, 0]


def test_ordered_dither_mixes_two_colours_in_a_fixed_pattern_and_does_not_flicker(px):
    palette = np.array([[0, 0, 0], [255, 255, 255]])
    middle = _solid(8, 8, (128, 128, 128))
    out = px.quantize(middle, palette, "bayer4")
    white = (out[..., 0] == 255).mean()
    assert 0.3 < white < 0.7  # a mid grey becomes a mix of both
    assert np.array_equal(out, px.quantize(middle.copy(), palette, "bayer4"))
    again = px.quantize(_solid(8, 8, (128, 128, 128)), palette, "bayer4")
    assert np.array_equal(out, again)  # the pattern depends on the coordinates only
    assert set(np.unique(out[..., :3])) <= {0, 255}


# --- outline, box and edges


def test_an_outline_is_one_pixel_and_eight_connectivity_adds_the_corners(px):
    canvas = np.zeros((5, 5, 4), dtype=np.uint8)
    canvas[2, 2] = (9, 9, 9, 255)
    four = px.add_outline(canvas, (1, 2, 3), 4)
    eight = px.add_outline(canvas, (1, 2, 3), 8)
    assert int((four[..., 3] > 0).sum()) == 5 and int((eight[..., 3] > 0).sum()) == 9
    assert four[2, 1].tolist() == [1, 2, 3, 255] and four[1, 1, 3] == 0 and eight[1, 1].tolist() == [1, 2, 3, 255]
    assert four[2, 2].tolist() == [9, 9, 9, 255]  # the subject is untouched


def test_the_opaque_box_and_the_edges_it_touches(px):
    frame = np.zeros((6, 8, 4), dtype=np.uint8)
    assert px.opaque_box(frame) is None and px.touched_edges(frame) == []
    frame[1:4, 3:6] = (5, 5, 5, 255)
    assert px.opaque_box(frame) == [3, 1, 6, 4]
    assert px.touched_edges(frame) == []
    frame[0, 7] = (1, 1, 1, 1)  # any alpha counts as part of the picture here
    assert px.touched_edges(frame) == ["right", "top"]


# --- packing


def test_rows_layout_puts_a_clip_direction_on_each_row_with_padding_all_round(px):
    width, height, where = px.layout_cells(
        [3, 2], "rows", None, (10, 12), padding=1, extrude=0, max_size=256, power_of_two=False
    )
    assert (width, height) == (1 + 3 * 11, 1 + 2 * 13)
    assert where == [(1, 1), (12, 1), (23, 1), (1, 14), (12, 14)]


def test_extrusion_widens_every_cell_on_each_side(px):
    width, height, where = px.layout_cells(
        [2], "rows", None, (10, 10), padding=2, extrude=1, max_size=256, power_of_two=False
    )
    assert (width, height) == (2 + 2 * (12 + 2), 2 + 12 + 2) and where == [(3, 3), (17, 3)]


def test_grid_layout_fills_left_to_right_and_defaults_to_a_near_square(px):
    _, _, where = px.layout_cells([7], "grid", 3, (4, 4), padding=0, extrude=0, max_size=64, power_of_two=False)
    assert where[:4] == [(0, 0), (4, 0), (8, 0), (0, 4)] and where[6] == (0, 8)
    width, height, _ = px.layout_cells([9], "grid", None, (4, 4), padding=0, extrude=0, max_size=64, power_of_two=False)
    assert (width, height) == (12, 12)


def test_power_of_two_rounds_each_side_up(px):
    width, height, _ = px.layout_cells(
        [3], "rows", None, (10, 12), padding=1, extrude=0, max_size=256, power_of_two=True
    )
    assert (width, height) == (64, 16)


def test_an_atlas_over_the_limit_is_refused_with_the_size_it_would_have(px):
    with pytest.raises(ValueError, match=r"would be 1001x\d+, over max_size 512"):
        px.layout_cells([100], "rows", None, (9, 9), padding=1, extrude=0, max_size=512, power_of_two=False)


def test_paste_repeats_the_edge_pixels_into_the_extrusion_ring(px):
    atlas = np.zeros((7, 7, 4), dtype=np.uint8)
    frame = np.zeros((2, 2, 4), dtype=np.uint8)
    frame[0, 0], frame[0, 1], frame[1, 0], frame[1, 1] = (1, 0, 0, 255), (2, 0, 0, 255), (3, 0, 0, 255), (4, 0, 0, 255)
    px.paste(atlas, frame, 2, 2, 1)
    assert atlas[1, 1, 0] == 1 and atlas[1, 4, 0] == 2 and atlas[4, 1, 0] == 3 and atlas[4, 4, 0] == 4  # the corners
    assert atlas[1, 2, 0] == 1 and atlas[2, 1, 0] == 1 and atlas[0, 0, 3] == 0  # the ring is one pixel wide


# --- the preview picture


def test_the_preview_enlarges_by_whole_pixels_and_draws_clear_pixels_as_a_checkerboard(px):
    atlas = np.zeros((4, 4, 4), dtype=np.uint8)
    atlas[0, 0] = (255, 0, 0, 255)
    picture, scale = px.preview_picture(atlas, 3)
    assert scale == 3 and picture.shape == (12, 12, 4)
    assert (picture[:3, :3, :3] == [255, 0, 0]).all()
    assert len(np.unique(picture[3:, 3:, 0])) <= 2 and picture[..., 3].min() == 255  # checker greys, fully opaque
    assert px.preview_picture(np.zeros((2000, 10, 4), np.uint8), 4)[1] == 1  # no enlarging past the size limit


# --- the whole recipe, from sprites.json to the atlas


def _write_clip(
    folder, clip="walk", directions=("S", "E"), count=3, size=(16, 16), anchor=(8, 14), colors=None, **extra
):
    """sprites.json and frames for a clip: a square of a known colour at a known place in every frame."""
    folder.mkdir(parents=True, exist_ok=True)
    records = []
    for d_index, direction in enumerate(directions):
        for index in range(count):
            frame = np.zeros((size[1], size[0], 4), dtype=np.uint8)
            color = (colors or {}).get((direction, index)) or (40 * (d_index + 1), 60 * (index + 1), 30)
            x0, y0 = 4 + index, 3 + d_index
            frame[y0 : y0 + 6, x0 : x0 + 5] = (*color, 255)
            name = f"{clip}_{direction}_{index + 1:04d}.png"
            (folder / name).write_bytes(PIXELS["png_bytes"](frame))
            records.append(
                {
                    "file": name,
                    "clip": clip,
                    "direction": direction,
                    "direction_index": d_index,
                    "frame": index + 1,
                    "index": index,
                    "anchor": list(anchor),
                    "sha256": __import__("hashlib").sha256((folder / name).read_bytes()).hexdigest(),
                }
            )
    manifest = {
        "format": "blender-mcp-sprites/1",
        "clip": {"name": clip, "loop": True, "fps": 24, "frames": list(range(1, count + 1))},
        "view": {"size": list(size)},
        "frames": records,
        **extra,
    }
    path = folder / "sprites.json"
    path.write_text(json.dumps(manifest))
    return str(path)


def test_an_atlas_is_built_with_rects_that_hold_exactly_the_frames_they_name(tmp_path):
    manifest = _write_clip(tmp_path / "walk")
    result = _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "out"), "padding": 2})
    assert "recipe_error" not in result, result
    assert result["frames"] == 6 and result["checks"]["ok"] is True
    document = json.loads((tmp_path / "out" / "atlas.json").read_text())
    atlas = PIXELS["decode_png"]((tmp_path / "out" / "atlas.png").read_bytes())
    assert list(atlas.shape[:2][::-1]) == document["size"] == result["size"]
    clip = document["clips"][0]
    assert clip["name"] == "walk" and clip["loop"] is True and clip["fps"] == 12
    assert [d["name"] for d in clip["directions"]] == ["S", "E"]
    for d_index, direction in enumerate(clip["directions"]):
        assert len(direction["frames"]) == 3
        for index, entry in enumerate(direction["frames"]):
            x, y, w, h = entry["rect"]
            assert (w, h) == (16, 16) and entry["duration_ms"] == 83.333
            expected = (40 * (d_index + 1), 60 * (index + 1), 30)
            assert atlas[y + 3 + d_index, x + 4 + index].tolist() == [*expected, 255]  # the square, where it was drawn
            assert atlas[y, x, 3] == 0 and entry["pivot"] == [8, 14] and entry["offset"] == [0, 0]
    assert document["sources"][0]["sha256"] and document["pixel_art"]["palette"] is None
    gap = atlas[:, : document["clips"][0]["directions"][0]["frames"][0]["rect"][0]]
    assert (gap[..., 3] == 0).all()  # the padding is clear


def test_the_same_frames_and_arguments_give_the_same_bytes(tmp_path):
    manifest = _write_clip(tmp_path / "walk")
    arguments = {"manifests": [manifest], "palette": {"size": 3}, "dither": "bayer4", "trim": True, "padding": 1}
    first = _run(ATLAS, {**arguments, "output_dir": str(tmp_path / "a")})
    second = _run(ATLAS, {**arguments, "output_dir": str(tmp_path / "b")})
    assert first["sha256"] == second["sha256"]
    assert (tmp_path / "a" / "atlas.png").read_bytes() == (tmp_path / "b" / "atlas.png").read_bytes()
    assert json.loads((tmp_path / "a" / "atlas.json").read_text()) == json.loads(
        (tmp_path / "b" / "atlas.json").read_text()
    )


def test_trimming_cuts_to_the_opaque_box_and_records_where_it_was(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S",), count=2)
    result = _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "out"), "trim": True, "padding": 0})
    assert result["cell"] == [5, 6]  # every square is 5 wide and 6 tall
    first, second = json.loads((tmp_path / "out" / "atlas.json").read_text())["clips"][0]["directions"][0]["frames"]
    assert first["offset"] == [4, 3] and second["offset"] == [5, 3]  # where the square started in the 16x16 frame
    assert first["source_size"] == [16, 16] and first["rect"][2:] == [5, 6]
    assert first["pivot"] == [8 - 4, 14 - 3]  # the anchor, from the rect's own top left
    assert second["pivot"] == [8 - 5, 14 - 3]


def test_a_shared_palette_keeps_one_set_of_colours_across_every_frame(tmp_path):
    colors = {("S", 0): (250, 10, 10), ("S", 1): (240, 20, 15), ("E", 0): (10, 10, 250), ("E", 1): (15, 5, 240)}
    manifest = _write_clip(tmp_path / "walk", count=2, colors=colors)
    result = _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "out"), "palette": {"size": 2}})
    assert result["checks"]["palette_violations"] == 0 and len(result["palette"]) == 2
    document = json.loads((tmp_path / "out" / "atlas.json").read_text())
    atlas = PIXELS["decode_png"]((tmp_path / "out" / "atlas.png").read_bytes())
    seen = {tuple(c) for c in np.unique(atlas[atlas[..., 3] > 0][:, :3], axis=0).tolist()}
    assert seen == {tuple(int(v, 16) for v in (h[1:3], h[3:5], h[5:7])) for h in document["pixel_art"]["palette"]}
    assert len(seen) == 2  # four near-red and near-blue shades became two colours, the same in every frame


def test_a_fixed_palette_is_used_as_given_and_the_outline_colour_joins_it(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S",), count=1, colors={("S", 0): (200, 10, 10)})
    result = _run(
        ATLAS,
        {
            "manifests": [manifest],
            "output_dir": str(tmp_path / "out"),
            "palette": {"colors": ["#ff0000", "#0000ff"]},
            "outline": {"color": "#112233", "connectivity": 4},
            "padding": 0,
        },
    )
    assert sorted(result["palette"]) == ["#0000ff", "#112233", "#ff0000"]
    assert result["checks"]["palette_violations"] == 0 and result["cell"] == [18, 18]  # one pixel of outline each side
    document = json.loads((tmp_path / "out" / "atlas.json").read_text())
    assert document["pixel_art"]["outline"] == {"color": "#112233", "connectivity": 4}
    assert document["clips"][0]["directions"][0]["frames"][0]["pivot"] == [9, 15]  # the anchor moved by the padding


def test_downscale_and_upscale_move_the_anchor_with_the_picture(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S",), count=1, size=(32, 32), anchor=(16, 28))
    result = _run(
        ATLAS,
        {"manifests": [manifest], "output_dir": str(tmp_path / "out"), "downscale": 4, "upscale": 2, "padding": 0},
    )
    assert result["cell"] == [16, 16]  # 32 / 4 * 2
    pivot = json.loads((tmp_path / "out" / "atlas.json").read_text())["clips"][0]["directions"][0]["frames"][0]["pivot"]
    assert pivot == [8, 14]  # (16 / 4) * 2 and (28 / 4) * 2


def test_extrusion_repeats_the_edge_of_every_frame_in_the_atlas(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S",), count=1)
    result = _run(
        ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "out"), "padding": 2, "extrude": 1, "trim": True}
    )
    document = json.loads((tmp_path / "out" / "atlas.json").read_text())
    x, y, w, h = document["clips"][0]["directions"][0]["frames"][0]["rect"]
    atlas = PIXELS["decode_png"]((tmp_path / "out" / "atlas.png").read_bytes())
    assert atlas[y - 1, x].tolist() == atlas[y, x].tolist() and atlas[y, x - 1].tolist() == atlas[y, x].tolist()
    assert result["checks"]["bounds"]["overlapping_pixels"] == 0


def test_two_clips_share_one_atlas_in_the_order_given(tmp_path):
    walk = _write_clip(tmp_path / "walk", clip="walk", directions=("S",), count=3)
    idle = _write_clip(tmp_path / "idle", clip="idle", directions=("S",), count=1)
    result = _run(ATLAS, {"manifests": [idle, walk], "output_dir": str(tmp_path / "out"), "layout": "rows"})
    assert [c["name"] for c in result["clips"]] == ["idle", "walk"] and result["frames"] == 4
    clips = json.loads((tmp_path / "out" / "atlas.json").read_text())["clips"]
    assert (
        clips[0]["directions"][0]["frames"][0]["rect"][1] < clips[1]["directions"][0]["frames"][0]["rect"][1]
    )  # idle's row is first


def test_the_checks_name_empty_and_clipped_frames_and_anything_that_drifts(tmp_path):
    folder = tmp_path / "walk"
    manifest = _write_clip(folder, directions=("S",), count=3)
    png = PIXELS["png_bytes"]
    (folder / "walk_S_0001.png").write_bytes(png(np.zeros((16, 16, 4), dtype=np.uint8)))  # nothing drawn
    edge = np.zeros((16, 16, 4), dtype=np.uint8)
    edge[5:9, 0:4] = (9, 9, 9, 255)  # touches the left edge
    (folder / "walk_S_0002.png").write_bytes(png(edge))
    data = json.loads((folder / "sprites.json").read_text())
    for record in data["frames"]:
        record.pop("sha256")  # the frames were replaced on purpose
    data["frames"][2]["anchor"] = [9, 14]  # the anchor moved in the third frame
    (folder / "sprites.json").write_text(json.dumps(data))
    checks = _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "out")})["checks"]
    assert checks["ok"] is False
    assert checks["empty"] == ["walk/S/000"] and checks["clipped"] == [{"id": "walk/S/001", "edges": ["left"]}]
    assert checks["anchor_drift"][0]["anchors"] == [[8, 14], [9, 14]]


def test_frame_counts_are_compared_across_directions_and_against_what_was_expected(tmp_path):
    folder = tmp_path / "walk"
    manifest = _write_clip(folder, directions=("S", "E"), count=3)
    data = json.loads((folder / "sprites.json").read_text())
    data["frames"] = [r for r in data["frames"] if not (r["direction"] == "E" and r["index"] == 2)]
    (folder / "sprites.json").write_text(json.dumps(data))
    checks = _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "out")})["checks"]
    assert checks["ok"] is False
    assert checks["frame_counts"]["mismatched"][0]["counts"] == {"S": 3, "E": 2}
    clean = _write_clip(tmp_path / "idle", clip="idle", directions=("S", "E"), count=3)
    assert _run(ATLAS, {"manifests": [clean], "output_dir": str(tmp_path / "o2"), "expect_frames": {"idle": 3}})[
        "checks"
    ]["ok"]
    wrong = _run(
        ATLAS, {"manifests": [clean], "output_dir": str(tmp_path / "o3"), "expect_frames": {"idle": 4, "ghost": 1}}
    )
    assert [m["clip"] for m in wrong["checks"]["frame_counts"]["mismatched"]] == ["idle", "ghost"]


def test_bad_input_writes_nothing_and_says_what_is_wrong(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S",), count=1)
    out = tmp_path / "out"
    cases = [
        ({"manifests": []}, "1 to 16"),
        ({"manifests": ["relative.json"]}, "absolute"),
        ({"manifests": [manifest], "downscale": 0}, "downscale"),
        ({"manifests": [manifest], "downscale": 3}, "does not divide by 3"),
        ({"manifests": [manifest], "dither": "bayer4"}, "needs a 'palette'"),
        ({"manifests": [manifest], "palette": {"size": 1}}, "palette.size"),
        ({"manifests": [manifest], "palette": {"colors": ["red", "blue"]}}, "#rrggbb"),
        ({"manifests": [manifest], "palette": {"size": 4, "colors": ["#000000", "#ffffff"]}}, "either size or colors"),
        ({"manifests": [manifest], "outline": {"connectivity": 6}}, "4 or 8"),
        ({"manifests": [manifest], "layout": "pile"}, "rows or grid"),
        (
            {"manifests": [manifest], "max_size": 64, "padding": 16, "extrude": 8, "upscale": 2},
            "over max_size 64",
        ),
        ({"manifests": [manifest], "frobnicate": 1}, "Unknown argument"),
        ({"manifests": [manifest], "preview": {"inline": False}}, "needs a path"),
        ({"manifests": [str(tmp_path / "missing.json")]}, "Cannot read"),
    ]
    for arguments, message in cases:
        result = _run(ATLAS, {"output_dir": str(out), **arguments})
        assert re.search(message, result.get("recipe_error", "")), (arguments, result)
    assert not out.exists()


def test_a_frame_changed_after_it_was_rendered_is_refused(tmp_path):
    folder = tmp_path / "walk"
    manifest = _write_clip(folder, directions=("S",), count=1)
    with open(folder / "walk_S_0001.png", "ab") as handle:
        handle.write(b"x")
    result = _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "out")})
    assert "changed after it was rendered" in result["recipe_error"]


def test_a_manifest_from_something_else_and_two_clips_with_one_name_are_refused(tmp_path):
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"format": "something/1"}))
    assert (
        "not a sprites.json"
        in _run(ATLAS, {"manifests": [str(other)], "output_dir": str(tmp_path / "o")})["recipe_error"]
    )
    a = _write_clip(tmp_path / "a", clip="walk", directions=("S",), count=1)
    b = _write_clip(tmp_path / "b", clip="walk", directions=("S",), count=1)
    assert (
        "both the clip 'walk'" in _run(ATLAS, {"manifests": [a, b], "output_dir": str(tmp_path / "o")})["recipe_error"]
    )


def test_the_preview_comes_back_as_a_picture_or_a_file(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S",), count=2)
    inline = _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "o"), "preview": {"scale": 3}})
    picture = __import__("base64").b64decode(inline["preview"]["png_base64"])
    assert picture[:8] == b"\x89PNG\r\n\x1a\n" and inline["preview"]["path"] is None
    sheet = tmp_path / "views" / "sheet.png"
    filed = _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / "p"), "preview": {"path": str(sheet)}})
    assert sheet.is_file() and "png_base64" not in filed["preview"]


def _apng(data):
    """Read an animated PNG the plain way, by its chunks: (frames, delays in ms, plays, sequence numbers, crc ok)."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    position, chunks = 8, []
    while position < len(data):
        (length,) = struct.unpack(">I", data[position : position + 4])
        kind, body = data[position + 4 : position + 8], data[position + 8 : position + 8 + length]
        (crc,) = struct.unpack(">I", data[position + 8 + length : position + 12 + length])
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF, kind
        chunks.append((kind, body))
        position += 12 + length
    width, height = struct.unpack(">II", chunks[0][1][:8])
    kinds = [kind for kind, _ in chunks]
    assert kinds[:2] == [b"IHDR", b"acTL"] and kinds[-1] == b"IEND"
    count, plays = struct.unpack(">II", chunks[1][1])
    frames, delays, sequence, pending = [], [], [], None
    for kind, body in chunks[2:]:
        if kind == b"fcTL":
            number, w, h, x, y, num, den, dispose, blend = struct.unpack(">IIIIIHHBB", body)
            assert (w, h, x, y, dispose, blend) == (width, height, 0, 0, 0, 0)
            sequence.append(number)
            delays.append(1000.0 * num / den)
            pending = []
        elif kind in (b"IDAT", b"fdAT"):
            if kind == b"fdAT":
                sequence.append(struct.unpack(">I", body[:4])[0])
                body = body[4:]
            pending.append(body)
        if pending is not None and kind in (b"IDAT", b"fdAT") and len(frames) < len(delays):
            frames.append(pending)
    pictures = []
    for parts in frames:
        raw = np.frombuffer(zlib.decompress(b"".join(parts)), dtype=np.uint8).reshape(height, 1 + width * 4)
        assert (raw[:, 0] == 0).all()  # every row unfiltered
        pictures.append(raw[:, 1:].reshape(height, width, 4))
    assert len(pictures) == count == len(delays)
    return pictures, delays, plays, sequence


def test_an_animated_preview_plays_the_clip_with_its_directions_side_by_side(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S", "E"), count=3)
    sheet, movie = tmp_path / "views" / "sheet.png", tmp_path / "views" / "walk.png"
    result = _run(
        ATLAS,
        {
            "manifests": [manifest],
            "output_dir": str(tmp_path / "o"),
            "trim": True,
            "padding": 1,
            "fps": 8,
            "preview": {"path": str(sheet), "animation": str(movie), "scale": 3},
        },
    )
    assert "recipe_error" not in result, result
    shown = result["preview"]["animation"]
    assert (
        shown["clip"] == "walk" and shown["frames"] == 3 and shown["directions"] == ["S", "E"] and shown["loop"] is True
    )
    assert shown["scale"] == 3 and shown["size"] == [2 * 16 * 3, 16 * 3] and shown["bytes"] == movie.stat().st_size
    assert sheet.is_file()  # the sheet is still made when both are asked for
    pictures, delays, plays, sequence = _apng(movie.read_bytes())
    assert len(pictures) == 3 and delays == [125.0] * 3 and plays == 0  # 8 fps, repeating forever
    assert sequence == [0, 1, 2, 3, 4]  # fcTL 0, IDAT, fcTL 1, fdAT 2, fcTL 3, fdAT 4: numbered in order
    for index, picture in enumerate(pictures):
        assert picture.shape == (48, 96, 4) and (picture[..., 3] == 255).all()
        for column, direction in enumerate(("S", "E")):
            color = (40 * (column + 1), 60 * (index + 1), 30)
            x0, y0 = 4 + index, 3 + column  # where _write_clip drew the square, in the 16 x 16 frame
            inside = picture[(y0 + 1) * 3, (column * 16 + x0 + 1) * 3]
            assert inside.tolist() == [*color, 255], (index, direction)
            assert picture[(y0 + 2) * 3 + 2, (column * 16 + x0 + 4) * 3 + 2].tolist() == [*color, 255]  # whole block
            outside = picture[47, column * 48 + 47]  # a corner of the frame: nothing drawn, the checkerboard shows
            assert outside[0] == outside[1] == outside[2] and outside[0] in (70, 96)
    assert not np.array_equal(pictures[0], pictures[1])  # the frames differ: it moves


def test_an_animated_preview_names_the_clip_stops_when_it_does_not_loop_and_needs_only_its_own_path(tmp_path):
    a = _write_clip(tmp_path / "a", clip="walk", directions=("S",), count=2)
    b = _write_clip(tmp_path / "b", clip="idle", directions=("S",), count=1, colors={("S", 0): (200, 100, 50)})
    document = json.loads(Path(b).read_text())
    document["clip"]["loop"] = False
    Path(b).write_text(json.dumps(document))
    movie = tmp_path / "idle.png"
    result = _run(
        ATLAS,
        {"manifests": [a, b], "output_dir": str(tmp_path / "o"), "preview": {"animation": str(movie), "clip": "idle"}},
    )
    assert "recipe_error" not in result, result
    assert set(result["preview"]) == {"animation"}  # no sheet, no inline picture: nothing else was asked for
    assert result["preview"]["animation"]["clip"] == "idle" and result["preview"]["animation"]["loop"] is False
    pictures, delays, plays, _sequence = _apng(movie.read_bytes())
    assert len(pictures) == 1 and plays == 1 and delays == [83.0]  # played once; 12 fps is 83 ms
    assert pictures[0][4 * 2 + 1, 4 * 2 + 1].tolist()[:3] == [200, 100, 50]
    first = tmp_path / "first.png"  # with no clip named it is the first one
    _run(ATLAS, {"manifests": [a, b], "output_dir": str(tmp_path / "o2"), "preview": {"animation": str(first)}})
    assert len(_apng(first.read_bytes())[0]) == 2


def test_the_same_atlas_gives_the_same_animated_preview_bytes(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S", "E"), count=3)
    outputs = []
    for name in ("one", "two"):
        movie = tmp_path / f"{name}.png"
        _run(ATLAS, {"manifests": [manifest], "output_dir": str(tmp_path / name), "preview": {"animation": str(movie)}})
        outputs.append(movie.read_bytes())
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize(
    ("preview", "message"),
    [
        ({"animation": "relative.png"}, "'preview.animation' must be an absolute .png path"),
        ({"animation": "/tmp/movie.gif"}, "'preview.animation' must be an absolute .png path"),
        ({"clip": "walk"}, "needs 'preview.animation'"),
        ({"animation": "/tmp/movie.png", "clip": ""}, "needs 'preview.animation'"),
        ({"animation": "/tmp/movie.png", "clip": "ghost"}, "names no clip in this atlas; it has: walk"),
        ({"animation": "/tmp/movie.png", "speed": 2}, "takes path, inline, scale, animation and clip"),
    ],
)
def test_a_bad_animated_preview_is_refused_and_writes_nothing(tmp_path, preview, message):
    manifest = _write_clip(tmp_path / "walk", directions=("S",), count=1)
    out = tmp_path / "out"
    result = _run(ATLAS, {"manifests": [manifest], "output_dir": str(out), "preview": preview})
    assert re.search(message, result.get("recipe_error", "")), result
    assert not out.exists()  # not even the atlas: the whole call was refused


def test_an_animated_preview_too_large_to_open_is_refused_before_anything_is_written(tmp_path):
    manifest = _write_clip(tmp_path / "walk", directions=("S",), count=2)
    namespace = _module(ATLAS)
    namespace["ANIMATION_MAX_BYTES"] = 100  # the real limit is 16 MB; a tiny one shows the check without a huge picture
    arguments = {
        "manifests": [manifest],
        "output_dir": str(tmp_path / "out"),
        "preview": {"animation": str(tmp_path / "movie.png")},
    }
    with pytest.raises(ValueError, match="over 100; lower the scale"):
        namespace["sprite_atlas"](arguments)
    assert not (tmp_path / "out").exists() and not (tmp_path / "movie.png").exists()


def test_the_atlas_is_checked_against_the_palette_after_it_is_built():
    module = _module(ATLAS)
    wanted = {"extrude": 0, "max_size": 64, "expect_frames": None}
    atlas = np.zeros((4, 4, 4), dtype=np.uint8)
    atlas[0, 0] = (10, 20, 30, 255)
    atlas[0, 1] = (11, 20, 30, 255)  # one shade off the palette
    atlas[0, 2] = (0, 0, 0, 0)  # clear pixels are not colours
    palette = np.array([[10, 20, 30], [200, 0, 0]])
    checks = module["verify"](wanted, [], atlas, palette, [], [])
    assert checks["palette_violations"] == 1 and checks["ok"] is False
    assert (
        module["verify"](wanted, [], atlas, None, [], [])["palette_violations"] == 0
    )  # no palette, nothing to violate


def test_overlapping_cells_and_frames_outside_the_atlas_are_found():
    module = _module(ATLAS)
    wanted = {"extrude": 0, "max_size": 64, "expect_frames": None}
    atlas = np.zeros((10, 10, 4), dtype=np.uint8)

    def frame(x, y, w, h, index):
        return {"clip": "c", "direction": "S", "index": index, "rect": [x, y, w, h], "source_anchor": [0, 0]}

    apart = module["verify"](wanted, [frame(0, 0, 4, 4, 0), frame(5, 0, 4, 4, 1)], atlas, None, [], [])
    assert apart["ok"] is True and apart["bounds"]["overlapping_pixels"] == 0
    touching = module["verify"](wanted, [frame(0, 0, 4, 4, 0), frame(3, 0, 4, 4, 1)], atlas, None, [], [])
    assert touching["ok"] is False and touching["bounds"]["overlapping_pixels"] == 4 * 1
    out = module["verify"](wanted, [frame(8, 0, 4, 4, 0)], atlas, None, [], [])
    assert out["ok"] is False and out["bounds"]["outside"] == ["c/S/000"]


# --- the render recipe's own checks, which look at pictures and need no Blender


@pytest.fixture(scope="module")
def render_checks():
    """measure() and judge() from sprite-render, pulled out of a script that imports bpy."""
    space = {"np": np, "math": math, "MAX_LISTED": 25, "BOUNDS_TOLERANCE": 0.6, "GROUND_TOLERANCE": 2}
    source = RENDER[RENDER.index("def measure(") : RENDER.index("# --- contact sheet")]
    exec(source, space)
    return type("Checks", (), space)


def test_measure_reports_the_box_the_pixel_count_and_the_edges_it_touches(render_checks):
    frame = np.zeros((10, 12, 4), dtype=np.uint8)
    frame[2:6, 3:9, 3] = 255
    frame[7, 3, 3] = 15  # under the threshold of 16: not part of the subject
    found = render_checks.measure(frame, 16)
    assert found == {"bbox": [3, 2, 9, 6], "opaque": 24, "edges": []}
    assert render_checks.measure(np.zeros((4, 4, 4), np.uint8), 16) == {"bbox": None, "opaque": 0, "edges": []}
    frame[9, 0, 3] = 255
    assert render_checks.measure(frame, 16)["edges"] == ["left", "bottom"]


def _record(file, direction, bbox, edges=()):
    return {
        "file": file,
        "direction": direction,
        "bbox": bbox,
        "opaque": 0 if bbox is None else 9,
        "edges": list(edges),
    }


def test_a_frame_wider_or_taller_than_the_rest_is_listed_for_either_reason(render_checks):
    steady = [_record(f"s{i}.png", "S", [10, 5, 30, 45]) for i in range(5)]  # 20 wide, 40 tall
    wide = render_checks.judge([*steady, _record("wide.png", "S", [10, 5, 50, 45])], 45)  # 40 wide, same height
    tall = render_checks.judge([*steady, _record("tall.png", "S", [10, -40, 30, 45])], 45)  # 85 tall
    assert [o["file"] for o in wide["bounds_outliers"]] == ["wide.png"]
    assert [o["file"] for o in tall["bounds_outliers"]] == ["tall.png"]
    small = render_checks.judge(
        [*steady, _record("near.png", "S", [10, 5, 32, 45])], 45
    )  # 2 px wider is not an outlier
    assert small["bounds_outliers"] == []


def test_a_clipped_frame_alone_fails_the_clip(render_checks):
    verdict = render_checks.judge(
        [_record("a.png", "S", [0, 5, 20, 40], ["left"]), _record("b.png", "S", [0, 5, 20, 40], ["left"])], 40
    )
    assert verdict["ok"] is False and verdict["empty"] == []


def test_a_clipped_clip_says_which_way_to_move_the_anchor_and_a_clean_one_says_nothing(render_checks):
    clipped = render_checks.judge(
        [_record("a.png", "S", [0, 5, 20, 64], ["bottom"]), _record("b.png", "W", [3, 0, 20, 40], ["top"])], 64
    )
    (advice,) = render_checks.clip_advice(clipped)
    assert advice.startswith("2 frame(s) touch the bottom, top of the canvas")
    assert "move anchor_px up (a smaller y); move anchor_px down (a larger y)" in advice
    assert "raise size or lower pixels_per_unit" in advice
    side = render_checks.judge([_record("c.png", "E", [0, 5, 64, 40], ["left", "right"])], 40)
    assert "move anchor_px right; move anchor_px left" in render_checks.clip_advice(side)[0]
    assert render_checks.clip_advice(render_checks.judge([_record("d.png", "S", [10, 5, 20, 40])], 40)) == []


def test_alpha_counts_from_the_threshold_itself(render_checks):
    frame = np.zeros((3, 3, 4), dtype=np.uint8)
    frame[1, 1, 3] = 16
    assert render_checks.measure(frame, 16)["opaque"] == 1 and render_checks.measure(frame, 17)["opaque"] == 0


def test_judge_fails_empty_and_clipped_frames_and_only_warns_about_bounds_and_the_ground(render_checks):
    steady = [_record(f"s{i}.png", "S", [10, 5, 20, 40]) for i in range(5)]
    assert render_checks.judge(steady, 40)["ok"] is True
    assert render_checks.judge(steady, 40)["ground"]["steady"] is True
    bad = [*steady, _record("empty.png", "S", None), _record("edge.png", "S", [0, 5, 20, 40], ["left"])]
    verdict = render_checks.judge(bad, 40)
    assert verdict["ok"] is False and verdict["empty"] == ["empty.png"]
    assert verdict["clipped"] == [{"file": "edge.png", "edges": ["left"]}]
    stray = render_checks.judge([*steady, _record("big.png", "S", [0, 0, 60, 60])], 40)
    assert stray["ok"] is True and [o["file"] for o in stray["bounds_outliers"]] == ["big.png"]
    bounce = render_checks.judge([_record("a.png", "S", [10, 5, 20, 40]), _record("b.png", "S", [10, 1, 20, 34])], 40)
    assert bounce["ground"]["drift_px"] == 6 and bounce["ground"]["steady"] is False and bounce["ok"] is True


def test_atlas_preview_cannot_overwrite_the_atlas_or_a_source_frame(tmp_path):
    folder = tmp_path / "input"
    manifest = _write_clip(folder)
    source = folder / "walk_S_0001.png"
    original = source.read_bytes()
    target = tmp_path / "out"
    for path in [source, target / "atlas.png"]:
        result = _run(ATLAS, {"manifests": [manifest], "output_dir": str(target), "preview": {"path": str(path)}})
        assert "distinct" in result["recipe_error"]
        assert not target.exists() and source.read_bytes() == original


def test_rejected_atlas_preview_leaves_no_files(tmp_path):
    manifest = _write_clip(tmp_path / "input")
    out = tmp_path / "output"
    preview = tmp_path / "outside" / "preview.png"

    def check(path, *, create_dirs):
        assert not create_dirs
        if path == str(preview):
            raise PermissionError("outside configured output roots")
        return path

    space = {
        "args": {"manifests": [manifest], "output_dir": str(out), "preview": {"animation": str(preview)}},
        "mcp_output_path": check,
    }
    exec(ATLAS, space)
    assert "output roots" in space["__result__"]["recipe_error"]
    assert not out.exists() and not preview.parent.exists()


def test_a_manifest_cannot_reach_out_of_its_directory(tmp_path):
    folder = tmp_path / "input"
    manifest = Path(_write_clip(folder))
    data = json.loads(manifest.read_text())
    data["frames"][0]["file"] = "../images/other.png"
    manifest.write_text(json.dumps(data))
    result = _run(ATLAS, {"manifests": [str(manifest)], "output_dir": str(tmp_path / "out")})
    assert "manifest folder" in result["recipe_error"]
