"""Reference pictures against a live Blender: attach to a camera, saved regions, and measuring a render against a reference."""

import asyncio
import base64
import json
import struct
import zlib
from unittest.mock import MagicMock

import numpy as np
import pytest

from blender_mcp_server import server
from blender_mcp_server.connection import BlenderConnection
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python
from tests.integration.test_scene_query import _SCENE, _WIPE

# --- pictures written here, independent of Blender


def _chunk(tag: bytes, data: bytes) -> bytes:
    body = tag + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def write_png(path, picture, depth: int = 8):
    """A (height, width, 3) float picture, top row first, as a PNG with the exact stored values."""
    picture = np.clip(np.asarray(picture, dtype=float), 0, 1)
    height, width = picture.shape[:2]
    if depth == 16:
        samples = (picture * 65535 + 0.5).astype(">u2")
    else:
        samples = (picture * 255 + 0.5).astype(np.uint8)
    raw = b"".join(b"\x00" + samples[row].tobytes() for row in range(height))
    header = struct.pack(">IIBBBBB", width, height, depth, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    )
    return str(path)


def sky_and_ground(width=64, height=48):
    picture = np.zeros((height, width, 3))
    picture[: height // 2] = (0.55, 0.7, 0.9)
    picture[height // 2 :] = (0.2, 0.45, 0.15)
    picture[height // 2 :, width // 2 :] = (0.8, 0.7, 0.4)  # sand, bottom right
    return picture


REGIONS = [
    {"name": "sky", "box": [0, 0, 1, 0.5]},
    {"name": "grass", "box": [0, 0.5, 0.5, 1]},
    {"name": "sand", "box": [0.5, 0.5, 1, 1]},
]


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


@pytest.fixture
def empty(call):
    _python(call, _WIPE)
    _python(
        call,
        _SCENE
        + """
scene = bpy.context.scene
scene.pop('mcp_reference_regions', None)
render = scene.render
render.engine = 'CYCLES'  # Workbench needs a GPU, which a background Blender on a CI runner does not have
scene.cycles.samples, scene.cycles.device, scene.cycles.use_denoising = 1, 'CPU', False
render.resolution_x, render.resolution_y, render.resolution_percentage = 160, 90, 100
render.use_stamp = render.use_border = False
render.use_compositing = True
render.filepath = '//'
render.image_settings.file_format = 'PNG'
render.image_settings.color_mode = 'RGBA'
render.image_settings.color_depth = '8'
scene.camera = camera('Cam', (0, -10, 2), (90, 0, 0))
__result__ = True
""",
    )


@pytest.fixture
def files(tmp_path):
    return tmp_path


@pytest.fixture
def compare(bridge, monkeypatch):
    monkeypatch.delenv("BLENDER_MCP_TOKEN", raising=False)
    monkeypatch.setenv("BLENDER_MCP_TOKEN_FILE", str(bridge["token_file"]))
    connection = BlenderConnection(port=bridge["port"])
    context = MagicMock()
    context.request_context.lifespan_context = connection
    loop = asyncio.new_event_loop()

    def run(**arguments):
        blocks = loop.run_until_complete(server.reference_compare(context, **arguments))
        pictures = [(blocks[i].text, base64.b64decode(blocks[i + 1].data)) for i in range(1, len(blocks) - 1, 2)]
        return json.loads(blocks[0].text), pictures

    yield run
    loop.run_until_complete(connection.disconnect())
    loop.close()


def backgrounds(call, camera="Cam"):
    return _python(
        call,
        f"""
data = bpy.data.objects[{camera!r}].data
__result__ = {{
    'shown': data.show_background_images,
    'items': [
        {{
            'image': bg.image.name if bg.image else None,
            'alpha': round(bg.alpha, 4),
            'scale': round(bg.scale, 4),
            'offset': [round(v, 4) for v in bg.offset],
            'display': bg.display_depth,
            'frame': bg.frame_method,
            'tagged': bool(bg.image and bg.image.get('mcp_reference')),
        }}
        for bg in data.background_images
    ],
}}
""",
    )


# --- attaching a picture to a camera


def test_a_reference_is_put_in_the_cameras_view_with_its_settings(call, empty, files):
    path = write_png(files / "ref.png", sky_and_ground(160, 90))
    result = call(
        "reference_set",
        operation="attach",
        filepath=path,
        opacity=0.3,
        scale=1.5,
        offset=[0.1, -0.2],
        display="BACK",
        frame="CROP",
    )
    assert result["camera"] == "Cam" and result["updated"] is False and result["notes"] == []
    shown = result["reference"]
    assert shown["size"] == [160, 90] and shown["opacity"] == 0.3 and shown["made_by_tool"] is True
    assert backgrounds(call) == {
        "shown": True,
        "items": [
            {
                "image": "ref.png",
                "alpha": 0.3,
                "scale": 1.5,
                "offset": [0.1, -0.2],
                "display": "BACK",
                "frame": "CROP",
                "tagged": True,
            }
        ],
    }
    listing = call("reference_set")
    assert [c["camera"] for c in listing["cameras"]] == ["Cam"]
    camera = listing["cameras"][0]
    assert camera["is_scene_camera"] is True and camera["shown_in_viewport"] is True
    assert camera["references"][0]["filepath"] == path and camera["references"][0]["display"] == "BACK"
    assert "not in renders" in listing["note"]


def test_attaching_again_updates_the_same_slot_and_frees_the_old_picture(call, empty, files):
    first = write_png(files / "first.png", sky_and_ground())
    second = write_png(files / "second.png", sky_and_ground() * 0.5)
    call("reference_set", operation="attach", filepath=first)
    again = call("reference_set", operation="attach", filepath=first, opacity=0.8, offset=[0, 0.25])
    assert again["updated"] is True
    items = backgrounds(call)["items"]
    assert len(items) == 1 and items[0]["alpha"] == 0.8 and items[0]["offset"] == [0, 0.25]
    swapped = call("reference_set", operation="attach", filepath=second)
    assert swapped["updated"] is True and swapped["reference"]["image"] == "second.png"
    assert [item["image"] for item in backgrounds(call)["items"]] == ["second.png"]
    assert _python(call, "__result__ = sorted(i.name for i in bpy.data.images)") == ["second.png"]


def test_pictures_somebody_else_attached_are_listed_but_never_removed(call, empty, files):
    _python(
        call,
        """
image = bpy.data.images.new('theirs', 8, 8)
background = bpy.data.objects['Cam'].data.background_images.new()
background.image = image
__result__ = True
""",
    )
    call("reference_set", operation="attach", filepath=write_png(files / "mine.png", sky_and_ground()))
    mine = call("reference_set")["cameras"][0]["references"]
    assert [(r["image"], r["made_by_tool"]) for r in mine] == [("theirs", False), ("mine.png", True)]
    removed = call("reference_set", operation="remove")
    assert removed["removed"] == 1 and removed["freed_images"] == ["mine.png"]
    assert [item["image"] for item in backgrounds(call)["items"]] == ["theirs"]
    with pytest.raises(protocol.BridgeError, match="no reference picture that this tool attached"):
        call("reference_set", operation="remove")
    assert [item["image"] for item in backgrounds(call)["items"]] == ["theirs"]


def test_a_picture_in_use_by_another_camera_survives_removal(call, empty, files):
    path = write_png(files / "shared.png", sky_and_ground())
    _python(call, _SCENE + "camera('Other', (0, 5, 2), (90, 0, 180))\n__result__ = True")
    call("reference_set", operation="attach", filepath=path)
    call("reference_set", operation="attach", filepath=path, camera="Other")
    assert _python(call, "__result__ = [i.name for i in bpy.data.images]") == ["shared.png"]
    assert call("reference_set", operation="remove")["freed_images"] == []
    assert _python(call, "__result__ = [i.name for i in bpy.data.images]") == ["shared.png"]
    assert call("reference_set", operation="remove", camera="Other")["freed_images"] == ["shared.png"]
    assert _python(call, "__result__ = len(bpy.data.images)") == 0


def test_a_different_shape_is_called_out_when_attaching(call, empty, files):
    result = call("reference_set", operation="attach", filepath=write_png(files / "tall.png", sky_and_ground(30, 60)))
    assert len(result["notes"]) == 1 and "fit='crop'" in result["notes"][0]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"operation": "attach"}, "needs 'filepath'"),
        ({"operation": "attach", "filepath": "nowhere.png"}, "not found"),
        ({"operation": "attach", "filepath": "{txt}"}, "Unsupported"),
        ({"operation": "attach", "filepath": "{png}", "camera": "Ghost"}, "No camera named 'Ghost'"),
        ({"operation": "attach", "filepath": "{png}", "camera": "Floor"}, "not a camera"),
        ({"operation": "attach", "filepath": "{png}", "offset": [2, 0]}, "'offset' must be two numbers from -1 to 1"),
        ({"operation": "attach", "filepath": "{png}", "display": "MIDDLE"}, "'display' must be FRONT"),
        ({"operation": "attach", "filepath": "{png}", "frame": "TILE"}, "'frame' must be one of"),
        ({"operation": "attach", "filepath": "{png}", "opacity": 3}, "opacity"),
        ({"operation": "attach", "filepath": "{png}", "scale": 0}, "scale"),
        ({"operation": "paint"}, "'operation' must be one of"),
        ({"operation": "remove", "camera": "Ghost"}, "No camera named 'Ghost'"),
    ],
)
def test_bad_attach_requests_change_nothing(call, empty, files, arguments, message):
    _python(call, _SCENE + "cube('Floor', (0, 0, 0))\n__result__ = True")
    (files / "notes.txt").write_text("not a picture")
    png = write_png(files / "ok.png", sky_and_ground())
    arguments = {
        key: value.format(txt=files / "notes.txt", png=png) if isinstance(value, str) else value
        for key, value in arguments.items()
    }
    before = backgrounds(call)
    with pytest.raises(protocol.BridgeError, match=message):
        call("reference_set", **arguments)
    assert backgrounds(call) == before and _python(call, "__result__ = len(bpy.data.images)") == 0


def test_a_file_that_is_not_an_image_is_refused_and_leaves_no_picture_behind(call, empty, files):
    broken = files / "broken.png"
    broken.write_bytes(b"\x89PNG\r\n\x1a\nnot really")
    with pytest.raises(protocol.BridgeError):
        call("reference_set", operation="attach", filepath=str(broken))
    assert backgrounds(call)["items"] == [] and _python(call, "__result__ = len(bpy.data.images)") == 0


# --- saved region sets


def test_region_sets_are_saved_with_the_project_listed_replaced_and_removed(call, empty, files):
    saved = call("reference_set", operation="save_regions", name="shore", regions=REGIONS)
    assert saved["saved"] == "shore" and saved["count"] == 3 and saved["replaced"] is False
    stored = json.loads(_python(call, "__result__ = bpy.context.scene['mcp_reference_regions']"))
    assert stored["shore"][1] == {"name": "grass", "box": [0.0, 0.5, 0.5, 1.0]}
    listing = call("reference_set")
    assert (
        listing["region_sets"]["shore"]["count"] == 3 and listing["region_sets"]["shore"]["regions"][0]["name"] == "sky"
    )
    with pytest.raises(protocol.BridgeError, match="already exists; pass replace=true"):
        call("reference_set", operation="save_regions", name="shore", regions=REGIONS[:1])
    assert call("reference_set")["region_sets"]["shore"]["count"] == 3
    changed = call("reference_set", operation="save_regions", name="shore", regions=REGIONS[:2], replace=True)
    assert changed["replaced"] is True and changed["count"] == 2
    call("reference_set", operation="save_regions", name="far", regions=[{"name": "x", "box": [0, 0, 0.1, 0.1]}])
    assert sorted(call("reference_set")["region_sets"]) == ["far", "shore"]
    gone = call("reference_set", operation="remove_regions", name="far")
    assert gone["removed"] == "far" and sorted(gone["region_sets"]) == ["shore"]
    with pytest.raises(protocol.BridgeError, match="No region set named 'far'"):
        call("reference_set", operation="remove_regions", name="far")


def test_saved_regions_survive_saving_and_reopening_the_project(call, empty, files):
    call("reference_set", operation="save_regions", name="shore", regions=REGIONS)
    project = files / "regions.blend"
    call("project_save", filepath=str(project))
    _python(call, "del bpy.context.scene['mcp_reference_regions']\n__result__ = True")
    assert call("reference_set")["region_sets"] == {}
    call("project_open", filepath=str(project), discard_changes=True)
    reopened = call("reference_set")["region_sets"]
    assert reopened["shore"]["count"] == 3 and reopened["shore"]["regions"][2] == {
        "name": "sand",
        "box": [0.5, 0.5, 1.0, 1.0],
    }


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"name": "x"}, "from 1 to 40"),
        ({"name": "x", "regions": []}, "from 1 to 40"),
        ({"regions": REGIONS}, "needs a 'name'"),
        ({"name": "", "regions": REGIONS}, "needs a 'name'"),
        ({"name": "x", "regions": [{"name": "a", "box": [0.5, 0, 0.2, 1]}]}, "x1 greater than x0"),
        ({"name": "x", "regions": [{"name": "a", "box": [2, 2, 3, 3]}]}, "lies outside the image"),
        (
            {"name": "x", "regions": [{"name": "a", "box": [0, 0, 1, 1]}, {"name": "a", "box": [0, 0, 1, 1]}]},
            "used twice",
        ),
    ],
)
def test_bad_region_sets_are_refused_and_nothing_is_saved(call, empty, arguments, message):
    with pytest.raises(protocol.BridgeError, match=message):
        call("reference_set", operation="save_regions", **arguments)
    assert call("reference_set")["region_sets"] == {}


def test_boxes_are_clamped_when_saved_and_the_number_of_sets_is_limited(call, empty):
    saved = call(
        "reference_set", operation="save_regions", name="edge", regions=[{"name": "a", "box": [-1, -1, 0.5, 2]}]
    )
    assert saved["regions"] == [{"name": "a", "box": [0.0, 0.0, 0.5, 1.0]}]
    for number in range(19):
        call("reference_set", operation="save_regions", name=f"set{number}", regions=REGIONS[:1])
    with pytest.raises(protocol.BridgeError, match="At most 20 region sets"):
        call("reference_set", operation="save_regions", name="one-too-many", regions=REGIONS[:1])
    call(
        "reference_set", operation="save_regions", name="edge", regions=REGIONS[:1], replace=True
    )  # replacing still works


# --- comparing pictures


def test_identical_pictures_have_every_ratio_equal_to_one(compare, empty, files):
    path = write_png(files / "same.png", sky_and_ground())
    report, pictures = compare(render=path, reference=path, regions=REGIONS)
    assert pictures == [] and [row["name"] for row in report["regions"]] == ["sky", "grass", "sand"]
    for row in report["regions"]:
        assert (
            row["luminance_ratio"] == 1.0 and row["rgb_ratio"] == [1.0, 1.0, 1.0] and row["luminance_difference"] == 0.0
        )
    whole = report["whole_image"]
    assert (
        whole["luminance_ratio"] == 1.0
        and whole["histogram"]["distance"] == 0.0
        and whole["histogram"]["overlap"] == 1.0
    )
    assert report["render"]["source"] == "file" and report["fit"]["matched"] is True and report["notes"] == []


@pytest.mark.parametrize("factor", [0.4, 0.5, 0.8, 1.25])
def test_a_known_brightness_change_gives_that_ratio_everywhere(compare, empty, files, factor):
    reference = 0.25 + sky_and_ground() * 0.5  # bright enough that 8-bit steps are small next to the ratio
    report, _ = compare(
        render=write_png(files / "render.png", reference * factor),
        reference=write_png(files / "reference.png", reference),
        regions=REGIONS,
    )
    for row in report["regions"]:
        assert row["luminance_ratio"] == pytest.approx(factor, rel=0.04)
        assert row["rgb_ratio"] == pytest.approx([factor] * 3, rel=0.04)
    assert report["whole_image"]["luminance_ratio"] == pytest.approx(factor, rel=0.04)
    assert report["whole_image"]["histogram"]["distance"] > 0.0


def test_regions_are_measured_where_the_boxes_say_with_the_top_of_the_picture_first(compare, empty, files):
    path = write_png(files / "layout.png", sky_and_ground())
    report, _ = compare(render=path, reference=path, regions=REGIONS)
    rows = {row["name"]: row for row in report["regions"]}
    assert rows["sky"]["render"]["rgb"] == pytest.approx([0.55, 0.7, 0.9], abs=0.005)
    assert rows["grass"]["render"]["rgb"] == pytest.approx([0.2, 0.45, 0.15], abs=0.005)
    assert rows["sand"]["render"]["rgb"] == pytest.approx([0.8, 0.7, 0.4], abs=0.005)
    assert rows["sand"]["render"]["pixels"] == 32 * 24


def test_only_the_region_that_changed_moves_away_from_one(compare, empty, files):
    reference = sky_and_ground()
    render = reference.copy()
    render[24:, :32] *= 0.5  # the grass
    report, _ = compare(
        render=write_png(files / "r.png", render), reference=write_png(files / "x.png", reference), regions=REGIONS
    )
    rows = {row["name"]: row for row in report["regions"]}
    assert rows["grass"]["luminance_ratio"] == pytest.approx(0.5, abs=0.02)
    assert rows["sky"]["luminance_ratio"] == 1.0 and rows["sand"]["luminance_ratio"] == 1.0
    assert report["furthest_from_reference"][0] == {
        "name": "grass",
        "luminance_ratio": rows["grass"]["luminance_ratio"],
    }


def test_boxes_are_clamped_and_reported_and_bad_ones_are_refused(compare, empty, files):
    path = write_png(files / "same.png", sky_and_ground())
    report, _ = compare(render=path, reference=path, regions=[{"name": "wide", "box": [-0.5, -0.5, 1.5, 0.5]}])
    row = report["regions"][0]
    assert row["clamped"] is True and row["box"] == [0.0, 0.0, 1.0, 0.5] and row["render"]["pixels"] == 64 * 24
    for box, message in (
        ([0.5, 0.5, 0.5, 1], "x1 greater than x0"),
        ([3, 3, 4, 4], "lies outside the image"),
    ):
        with pytest.raises(protocol.BridgeError, match=message):
            compare(render=path, reference=path, regions=[{"name": "bad", "box": box}])


def test_a_saved_region_set_gives_the_same_table_as_the_boxes_it_holds(call, compare, empty, files):
    path = write_png(files / "same.png", sky_and_ground() * 0.7)
    other = write_png(files / "other.png", sky_and_ground())
    call("reference_set", operation="save_regions", name="shore", regions=REGIONS)
    direct, _ = compare(render=path, reference=other, regions=REGIONS)
    saved, _ = compare(render=path, reference=other, region_set="shore")
    assert saved["region_set"] == "shore" and direct["region_set"] is None
    assert saved["regions"] == direct["regions"]
    with pytest.raises(protocol.BridgeError, match="No region set named 'nope' \\(shore\\)"):
        compare(render=path, reference=other, region_set="nope")
    with pytest.raises(protocol.BridgeError, match="'regions' or 'region_set', not both"):
        compare(render=path, reference=other, region_set="shore", regions=REGIONS)
    whole_only, _ = compare(render=path, reference=other)
    assert whole_only["regions"] == [] and whole_only["whole_image"]["luminance_ratio"] == pytest.approx(0.7, abs=0.02)


def test_pictures_of_different_sizes_compare_in_the_same_fractions(compare, empty, files):
    small = write_png(files / "small.png", sky_and_ground(64, 48))
    large = write_png(files / "large.png", sky_and_ground(256, 192))
    report, _ = compare(render=small, reference=large, regions=REGIONS)
    assert all(row["luminance_ratio"] == 1.0 for row in report["regions"])
    assert report["render"]["size"] == [64, 48] and report["reference"]["size"] == [256, 192]
    assert (
        report["regions"][2]["render"]["pixels"] == 32 * 24 and report["regions"][2]["reference"]["pixels"] == 128 * 96
    )


def test_differently_shaped_pictures_are_flagged_and_can_be_cropped_to_what_they_share(compare, empty, files):
    wide = np.zeros((30, 90, 3))
    wide[:, 30:60] = (0.9, 0.9, 0.9)  # the middle third is bright
    boxy = np.zeros((30, 30, 3))
    boxy[...] = (0.9, 0.9, 0.9)
    render, reference = write_png(files / "wide.png", wide), write_png(files / "boxy.png", boxy)
    stretched, _ = compare(render=render, reference=reference, regions=[{"name": "all", "box": [0, 0, 1, 1]}])
    assert stretched["fit"]["matched"] is False and "different shapes" in stretched["notes"][0]
    assert stretched["regions"][0]["luminance_ratio"] == pytest.approx(1 / 3, abs=0.02)
    cropped, _ = compare(render=render, reference=reference, regions=[{"name": "all", "box": [0, 0, 1, 1]}], fit="crop")
    assert cropped["fit"]["cropped"] == "render" and cropped["notes"] == []
    assert cropped["regions"][0]["luminance_ratio"] == pytest.approx(1.0, abs=0.02)


def test_a_16_bit_reference_is_read_as_the_same_picture_as_its_8_bit_twin(compare, empty, files):
    picture = sky_and_ground()
    eight, sixteen = write_png(files / "eight.png", picture, 8), write_png(files / "sixteen.png", picture, 16)
    report, _ = compare(render=eight, reference=sixteen, regions=REGIONS)
    for row in report["regions"]:
        assert row["luminance_ratio"] == pytest.approx(1.0, abs=0.01) and row["rgb_ratio"] == pytest.approx(
            [1, 1, 1], abs=0.01
        )
    assert report["reference"]["float"] is True and report["render"]["float"] is False


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"render": "nowhere.png", "reference": "{png}"}, "Render file not found"),
        ({"render": "{png}", "reference": "nowhere.png"}, "Reference image file not found"),
        ({"render": "{png}", "reference": "{png}", "fit": "zoom"}, "'fit' must be one of"),
        ({"render": "{png}", "reference": "{png}", "images": ["poster"]}, "'images' may list"),
        ({"render": "{png}"}, "Give 'reference'"),
        ({"render": "{png}", "camera": "Ghost"}, "No camera named 'Ghost'"),
    ],
)
def test_bad_compare_requests_are_refused(compare, empty, files, arguments, message):
    png = write_png(files / "ok.png", sky_and_ground())
    arguments = {
        key: value.format(png=png) if key in ("render", "reference") else value for key, value in arguments.items()
    }
    with pytest.raises(protocol.BridgeError, match=message):
        compare(**arguments)


# --- comparison pictures


def test_the_comparison_pictures_come_back_as_bounded_images(compare, empty, files):
    render = write_png(files / "render.png", sky_and_ground(200, 100) * 0.8)
    reference = write_png(files / "reference.png", sky_and_ground(200, 100))
    report, pictures = compare(
        render=render, reference=reference, regions=REGIONS, images=["side_by_side", "overlay", "edges"], image_size=128
    )
    assert [label for label, _ in pictures] == ["comparison: side_by_side", "comparison: overlay", "comparison: edges"]
    sizes = [png_size(data) for _, data in pictures]
    assert sizes == [(2 * 128 + 4, 64), (128, 64), (128, 64)]
    assert [entry["name"] for entry in report["images"]] == ["side_by_side", "overlay", "edges"]
    assert all("png_base64" not in entry and entry["bytes"] > 0 for entry in report["images"])
    assert sum(entry["bytes"] for entry in report["images"]) <= 4_000_000


def test_the_side_by_side_shows_the_render_left_the_reference_right_and_the_boxes_outlined(compare, call, empty, files):
    render = write_png(files / "dark.png", np.full((60, 80, 3), 0.2))
    reference = write_png(files / "bright.png", np.full((60, 80, 3), 0.8))
    report, pictures = compare(
        render=render,
        reference=reference,
        regions=[{"name": "middle", "box": [0.25, 0.25, 0.75, 0.75]}],
        images=["side_by_side"],
        image_size=128,
    )
    ((_, data),) = pictures
    saved = files / "side.png"
    saved.write_bytes(data)
    pixels = _python(
        call,
        f"""
import numpy as np
image = bpy.data.images.load({str(saved)!r})
values = np.array(image.pixels[:], dtype=float).reshape(image.size[1], image.size[0], 4)[..., :3]
bpy.data.images.remove(image)
top = values[::-1]
__result__ = {{'size': [values.shape[1], values.shape[0]],
               'left': top[5, 5].tolist(), 'right': top[5, 5 + 84].tolist(), 'divider': top[30, 81].tolist(),
               'outline': top[15, 30].tolist()}}
""",
    )
    assert pixels["size"] == [164, 60]
    assert pixels["left"] == pytest.approx([0.2] * 3, abs=0.01) and pixels["right"] == pytest.approx(
        [0.8] * 3, abs=0.01
    )
    assert pixels["divider"] == pytest.approx([0.5] * 3, abs=0.01)
    assert pixels["outline"] == pytest.approx(
        [1.0, 0.2, 0.2], abs=0.02
    )  # the first region's colour, on the box's top edge


def test_pictures_can_be_saved_to_a_folder_instead_of_returned(compare, empty, files):
    path = write_png(files / "same.png", sky_and_ground())
    target = files / "out"
    report, pictures = compare(
        render=path,
        reference=path,
        regions=REGIONS,
        images=["overlay", "edges"],
        include_images=False,
        save_directory=str(target),
    )
    assert pictures == [] and sorted(p.name for p in target.iterdir()) == [
        "reference_edges.png",
        "reference_overlay.png",
    ]
    assert [entry["path"] for entry in report["images"]] == [
        str(target / "reference_overlay.png"),
        str(target / "reference_edges.png"),
    ]
    assert all(
        png_size((target / name).read_bytes()) == (64, 48) for name in ("reference_overlay.png", "reference_edges.png")
    )


def test_a_picture_over_max_bytes_is_left_out_with_a_note_and_the_numbers_stay(compare, empty, files):
    rng = np.random.default_rng(3)
    noisy = rng.random((300, 300, 3))
    path = write_png(files / "noisy.png", noisy)
    report, pictures = compare(
        render=path, reference=path, regions=REGIONS[:1], images=["overlay"], image_size=300, max_bytes=10_000
    )
    assert pictures == [] and report["images"][0]["omitted"].startswith("over max_bytes=10000")
    assert report["images"][0]["bytes"] > 10_000 and "left out" in report["notes"][0]
    assert report["regions"][0]["luminance_ratio"] == 1.0


# --- rendering the camera


# Flat colours without a GPU: the sky is a world colour and the ground an emission, so each pixel is the colour itself.
_FLAT_SCENE = """
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.samples, scene.cycles.device, scene.cycles.use_denoising = 1, 'CPU', False
scene.view_settings.view_transform = 'Standard'
scene.render.film_transparent = False
world = bpy.data.worlds.new('Sky')
world.use_nodes = True
world.node_tree.nodes['Background'].inputs['Color'].default_value = (0.5, 0.7, 0.9, 1.0)
world.node_tree.nodes['Background'].inputs['Strength'].default_value = 1.0
scene.world = world
ground = make('Ground', [(-50, 0, 0), (50, 0, 0), (50, 80, 0), (-50, 80, 0)], [(0, 1, 2, 3)])
flat = bpy.data.materials.new('Flat')
flat.use_nodes = True
for node in list(flat.node_tree.nodes):
    flat.node_tree.nodes.remove(node)
emission = flat.node_tree.nodes.new('ShaderNodeEmission')
emission.inputs['Color'].default_value = (0.2, 0.45, 0.15, 1.0)
output = flat.node_tree.nodes.new('ShaderNodeOutputMaterial')
flat.node_tree.links.new(emission.outputs[0], output.inputs[0])
ground.data.materials.append(flat)
__result__ = True
"""


def _srgb(value):
    return 12.92 * value if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055


def _scene_state(call):
    return _python(
        call,
        """
s = bpy.context.scene
r = s.render
__result__ = {
    'camera': s.camera.name, 'x': r.resolution_x, 'y': r.resolution_y, 'percent': r.resolution_percentage,
    'filepath': r.filepath, 'format': r.image_settings.file_format, 'mode': r.image_settings.color_mode,
    'depth': r.image_settings.color_depth, 'stamp': r.use_stamp, 'border': r.use_border,
    'compositing': r.use_compositing, 'engine': r.engine, 'samples': s.cycles.samples,
}
""",
    )


def test_a_camera_is_rendered_and_measured_and_the_scene_is_left_as_it_was(call, compare, empty, files):
    _python(call, _SCENE + _FLAT_SCENE)
    _python(
        call,
        _SCENE
        + """
r = bpy.context.scene.render
r.use_stamp = True
r.use_border = True
r.filepath = '//keep.png'
r.image_settings.file_format = 'JPEG'
camera('Other', (0, 30, 40), (0, 180, 0))  # the scene's own camera is not the one measured
bpy.context.scene.camera = bpy.data.objects['Other']
bpy.context.scene.render.resolution_percentage = 50
__result__ = True
""",
    )
    before = _scene_state(call)
    sky, ground = [_srgb(v) for v in (0.5, 0.7, 0.9)], [_srgb(v) for v in (0.2, 0.45, 0.15)]
    reference = np.zeros((72, 128, 3))
    reference[:40] = sky
    reference[40:] = ground
    path = write_png(files / "reference.png", reference)
    report, pictures = compare(
        camera="Cam",
        reference=path,
        resolution=128,
        regions=[{"name": "sky", "box": [0, 0, 1, 0.3]}, {"name": "ground", "box": [0, 0.7, 1, 0.95]}],
    )
    assert report["render"]["source"] == "camera" and report["render"]["camera"] == "Cam"
    assert report["render"]["rendered_at"] == [128, 72] and report["render"]["engine"] == "CYCLES"
    rows = {row["name"]: row for row in report["regions"]}
    assert rows["sky"]["render"]["rgb"] == pytest.approx(sky, abs=0.03) and rows["ground"]["render"][
        "rgb"
    ] == pytest.approx(ground, abs=0.03)
    assert rows["sky"]["luminance_ratio"] == pytest.approx(1.0, abs=0.05) and rows["ground"][
        "luminance_ratio"
    ] == pytest.approx(1.0, abs=0.05)
    assert _scene_state(call) == before


def test_the_camera_a_reference_is_attached_to_supplies_the_reference(call, compare, empty, files):
    _python(call, _SCENE + _FLAT_SCENE)
    sky, ground = [_srgb(v) for v in (0.5, 0.7, 0.9)], [_srgb(v) for v in (0.2, 0.45, 0.15)]
    reference = np.zeros((90, 160, 3))
    reference[:50] = sky
    reference[50:] = ground
    reference[50:, 80:] *= 0.5  # the right half of the ground is half as bright in the reference
    call("reference_set", operation="attach", filepath=write_png(files / "attached.png", reference))
    report, _ = compare(
        camera="Cam",
        resolution=160,
        regions=[{"name": "left", "box": [0.05, 0.8, 0.45, 0.95]}, {"name": "right", "box": [0.55, 0.8, 0.95, 0.95]}],
    )
    rows = {row["name"]: row for row in report["regions"]}
    assert report["reference"]["path"].endswith("attached.png")
    assert rows["left"]["luminance_ratio"] == pytest.approx(1.0, abs=0.05)
    assert rows["right"]["luminance_ratio"] == pytest.approx(
        2.0, abs=0.15
    )  # the render is twice as bright as that half


def test_a_render_file_can_be_compared_against_the_reference_attached_to_a_camera(call, compare, empty, files):
    reference = write_png(files / "attached.png", sky_and_ground() * 0.5)
    call("reference_set", operation="attach", filepath=reference)
    render = write_png(files / "render.png", sky_and_ground() * 0.25)
    report, _ = compare(render=render, regions=REGIONS)
    assert report["render"]["source"] == "file" and report["whole_image"]["luminance_ratio"] == pytest.approx(
        0.5, abs=0.02
    )


def test_samples_apply_to_the_render_only_and_come_back(call, compare, empty, files):
    _python(
        call,
        _SCENE
        + _FLAT_SCENE
        + "\nbpy.context.scene.render.engine = 'CYCLES'\nbpy.context.scene.cycles.samples = 77\n__result__ = True",
    )
    before = _scene_state(call)
    path = write_png(files / "reference.png", sky_and_ground())
    report, _ = compare(reference=path, resolution=64, samples=2, regions=REGIONS[:1])
    assert report["render"]["engine"] == "CYCLES" and report["render"]["rendered_at"] == [64, 36]
    assert _scene_state(call) == before and before["samples"] == 77


def test_a_failed_render_still_restores_the_scene(call, compare, empty, files):
    _python(call, _SCENE + _FLAT_SCENE + "\n__result__ = True")
    before = _scene_state(call)
    path = write_png(files / "reference.png", sky_and_ground())
    with pytest.raises(protocol.BridgeError):
        compare(camera="Cam", reference=path, resolution=64, samples=2**40)
    assert _scene_state(call) == before
