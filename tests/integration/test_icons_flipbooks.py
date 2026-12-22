"""Icons, portraits and effect flipbooks against a real Blender: framing, alpha, palettes, seams and repeatability."""

import json
from pathlib import Path

import numpy as np
import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _rejected, _run
from tests.integration.test_scene_query import _WIPE
from tests.integration.test_sprites import _SNAPSHOT, decode_png

_ITEMS = """
def cube(name, size, location, color):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.scale = size
    bpy.ops.object.transform_apply(scale=True)
    material = bpy.data.materials.new(name + 'Mat')
    material.use_nodes = True
    next(n for n in material.node_tree.nodes if n.type == 'BSDF_PRINCIPLED').inputs['Base Color'].default_value = (*color, 1)
    obj.data.materials.append(material)
    return obj
cube('Big', (2, 2, 2), (0, 0, 1), (0.8, 0.1, 0.1))
cube('Small', (1, 1, 1), (9, 0, 0.5), (0.1, 0.2, 0.8))
mover = cube('Mover', (0.5, 0.5, 0.5), (0, 20, 0), (0.1, 0.8, 0.1))
import math
for frame in range(1, 10):
    turn = math.tau * (frame - 1) / 8
    mover.location = (math.cos(turn), 20, math.sin(turn))
    mover.keyframe_insert('location', frame=frame)
bpy.context.scene.frame_start, bpy.context.scene.frame_end = 1, 9
bpy.context.scene.frame_set(1)
__result__ = True
"""


@pytest.fixture
def items(call):
    _python(call, _WIPE)
    _python(call, _ITEMS)


def _png(path):
    return decode_png(Path(path).read_bytes())


def _box(picture, threshold=16):
    rows, columns = np.nonzero(picture[..., 3] >= threshold)
    return columns.min(), rows.min(), columns.max() + 1, rows.max() + 1


FRONT = {"azimuth": 0, "elevation": 0, "samples": 2}


# --- icons


def test_fitted_icons_keep_the_margin_at_every_size_and_put_the_scene_back(call, items, tmp_path):
    before = _python(call, _SNAPSHOT)
    result = _run(
        call, "icon-render", objects=["Big", "Small"], output_dir=str(tmp_path), sizes=[40, 80], margin=0.1, **FRONT
    )
    assert _python(call, _SNAPSHOT) == before
    assert result["checks"] == {"ok": True, "empty": [], "clipped": []}
    assert [item["file"] for item in result["icons"]] == ["Big_40.png", "Big_80.png", "Small_40.png", "Small_80.png"]
    for item in result["icons"]:
        side = item["size"]  # a cube seen from the front is a square with a tenth free on every side
        assert _box(_png(tmp_path / item["file"])) == pytest.approx((side // 10,) * 2 + (side - side // 10,) * 2, abs=1)
    document = json.loads((tmp_path / "icons.json").read_text())
    assert document["format"] == "blender-mcp-icons/1" and document["icons"] == result["icons"]


def test_shared_framing_keeps_relative_size(call, items, tmp_path):
    result = _run(
        call, "icon-render", objects=["Big", "Small"], output_dir=str(tmp_path), sizes=[80], margin=0.1,
        framing="shared", **FRONT,
    )  # fmt: skip
    widths = [item["bbox"][2] - item["bbox"][0] for item in result["icons"]]
    assert widths == [pytest.approx(64, abs=2), pytest.approx(32, abs=2)]  # soft edge pixels count
    assert len({item["pixels_per_unit"] for item in result["icons"]}) == 1


def test_the_same_scene_gives_the_same_icon_and_a_change_changes_the_source_digest(call, items, tmp_path):
    options = {"objects": ["Big"], "sizes": [48], "samples": 2}
    first, second = (_run(call, "icon-render", output_dir=str(tmp_path / n), **options)["icons"][0] for n in "ab")
    assert first == second
    _python(
        call,
        "m = bpy.data.materials['BigMat']\n"
        "next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED').inputs['Roughness'].default_value = 0.13\n"
        "__result__ = 1",
    )
    third = _run(call, "icon-render", output_dir=str(tmp_path / "c"), **options)["icons"][0]
    assert third["source_digest"] != first["source_digest"]


def test_one_palette_covers_all_icons_with_background_and_frame(call, items, tmp_path):
    result = _run(
        call, "icon-render", objects=["Big", "Small"], output_dir=str(tmp_path), sizes=[48], samples=2,
        background="rarity", rarity="epic", frame=True, palette={"size": 12},
    )  # fmt: skip
    assert 2 <= len(result["palette"]) <= 12
    allowed = {tuple(int(color[i : i + 2], 16) for i in (1, 3, 5)) for color in result["palette"]}
    for item in result["icons"]:
        picture = _png(tmp_path / item["file"])
        assert {tuple(c) for c in picture[picture[..., 3] > 0][:, :3].tolist()} <= allowed
        assert picture[0, 0, 3] == 0 and picture[24, 24, 3] == 255  # rounded corner, solid middle
        r, g, b = picture[0, 24, :3].astype(int)
        assert b > g and r > g  # an epic border is purple


def test_a_portrait_frames_the_head_and_lets_the_shoulders_leave(call, tmp_path):
    _python(call, _WIPE)
    _run(call, "humanoid-base-mesh", name="Hero", detail="low")
    _run(call, "humanoid-rig", object="Hero")
    options = {"objects": ["Hero_Rig"], "kind": "portrait", "sizes": [96], "samples": 2, "azimuth": 0}
    result = _run(call, "icon-render", output_dir=str(tmp_path / "a"), **options)
    item = result["icons"][0]
    assert item["bone"] == "head" and result["checks"]["ok"] and result["notes"] == []
    left, top, right, bottom = item["bbox"]
    assert (left, right, bottom) == (0, 96, 96) and 4 <= top <= 24  # shoulders across, room above the crown
    solid = _png(tmp_path / "a" / item["file"])[..., 3] >= 128
    assert 24 <= solid[: 96 // 2].any(axis=0).sum() <= 70  # the head fills the upper half without filling the picture
    _rejected(call, "icon-render", "no bone named 'skull'", output_dir=str(tmp_path / "b"), bone="skull", **options)
    assert not (tmp_path / "b").exists()


def test_icons_are_not_overwritten_or_misnamed(call, items, tmp_path):
    options = {"objects": ["Big"], "output_dir": str(tmp_path), "sizes": [32], "samples": 1}
    _run(call, "icon-render", **options)
    data = (tmp_path / "Big_32.png").read_bytes()
    _rejected(call, "icon-render", "already exists", **{**options, "azimuth": 77})
    assert (tmp_path / "Big_32.png").read_bytes() == data
    _run(call, "icon-render", **{**options, "azimuth": 77}, on_exists="replace")
    assert (tmp_path / "Big_32.png").read_bytes() != data
    _rejected(call, "icon-render", "No collection or object", **{**options, "objects": ["Nope"]})
    _rejected(call, "icon-render", "needs 'rarity'", **options, background="rarity")
    _rejected(call, "icon-render", "transparent, rarity or #rrggbb", **options, background="blue")


# --- flipbooks


@pytest.mark.parametrize("picture", [("PNG", "RGB", "8"), ("PNG", "BW", "16"), ("JPEG2000", "RGB", "12")])
def test_the_output_format_and_what_was_hidden_are_put_back(call, items, tmp_path, picture):
    state = """
i = bpy.context.scene.render.image_settings
__result__ = [i.file_format, i.color_mode, i.color_depth, bpy.context.scene.render.resolution_x,
              sorted(o.name for o in bpy.data.objects if o.hide_render), bpy.context.scene.view_settings.look]
"""
    _python(
        call,
        "i = bpy.context.scene.render.image_settings\ni.file_format, i.color_mode, i.color_depth = args['picture']\n"
        "bpy.data.objects['Small'].hide_render = True\n__result__ = 1",
        picture=list(picture),
    )
    before = _python(call, state)
    assert before[:3] == list(picture) and before[4] == ["Small"]
    _run(call, "icon-render", objects=["Big"], output_dir=str(tmp_path / "icons"), sizes=[32], samples=1)
    assert _python(call, state) == before
    _run(call, "sprite-render", subject="Big", output_dir=str(tmp_path / "sprites"), size=[32, 32], samples=1)
    assert _python(call, state) == before


@pytest.mark.parametrize("preset", ["explosion", "fire", "magic", "smoke"])
def test_a_preset_is_repeatable_leaves_nothing_behind_and_closes_its_loop(call, items, tmp_path, preset):
    before = _python(call, _SNAPSHOT)
    options = {"preset": preset, "frames": 12, "size": [48, 48], "samples": 2, "seed": 3}
    first, second = (_run(call, "vfx-flipbook", output_dir=str(tmp_path / name), **options) for name in "ab")
    assert _python(call, _SNAPSHOT) == before
    assert first["checks"]["ok"] and first["checks"]["clipped"] == [] and first["loop"] is (preset in ("fire", "magic"))
    for suffix in (".png", ".json", "_preview.png"):
        assert (tmp_path / "a" / f"{preset}{suffix}").read_bytes() == (
            tmp_path / "b" / f"{preset}{suffix}"
        ).read_bytes()
    assert first["grid"] == [4, 3] and _png(first["image"]).shape == (144, 192, 4)
    if not first["loop"]:  # it grows from little, and is nearly gone at the end
        atlas = _png(first["image"]).astype(int)
        cover = [atlas[y : y + 48, x : x + 48, 3].sum() for y in range(0, 144, 48) for x in range(0, 192, 48)]
        assert cover[-1] < max(cover) / 4 and cover[0] < max(cover) / 2
    other = _run(call, "vfx-flipbook", output_dir=str(tmp_path / "c"), **{**options, "seed": 4})
    assert Path(other["image"]).read_bytes() != Path(first["image"]).read_bytes()


def test_objects_keep_one_camera_and_a_loop_drops_the_repeated_frame(call, items, tmp_path):
    options = {"objects": ["Mover"], "size": [64, 64], "samples": 2, "frames": 8, "margin": 0.1, "columns": 8}
    result = _run(call, "vfx-flipbook", output_dir=str(tmp_path), loop=True, name="orbit", **options)
    document = json.loads(Path(result["metadata"]).read_text())
    assert [item["scene_frame"] for item in document["frames"]] == list(range(1, 9))  # 9 shows the same as 1
    assert result["checks"]["ok"] and result["checks"]["seam"]["ratio"] == pytest.approx(1, abs=0.35)
    atlas, centers = _png(result["image"]), []
    for item in document["frames"]:
        x, y, w, h = item["rect"]
        left, top, right, bottom = _box(atlas[y : y + h, x : x + w])
        centers.append(((left + right) / 2, (top + bottom) / 2))
        assert right - left == pytest.approx(64 * 0.8 * 0.5 / 2.5, abs=2)  # never reframed: 0.5 of the 2.5 it covers
    assert centers[0][0] - centers[4][0] == pytest.approx(64 * 0.8 * 2 / 2.5, abs=2)  # right to left across the orbit
    assert centers[6][1] - centers[2][1] == pytest.approx(64 * 0.8 * 2 / 2.5, abs=2)


def test_a_loop_that_does_not_close_fails_its_check(call, items, tmp_path):
    result = _run(
        call, "vfx-flipbook", objects=["Mover"], output_dir=str(tmp_path), size=[48, 48], samples=1, frames=8,
        frame_start=1, frame_end=4, loop=True,
    )  # fmt: skip
    assert result["checks"]["seam"]["ratio"] > 2 and result["checks"]["ok"] is False
    assert any("does not lead into the first" in note for note in result["notes"])


def test_premultiplied_alpha_keeps_glow_without_cover(call, items, tmp_path):
    options = {"preset": "magic", "frames": 2, "size": [48, 48], "samples": 2}
    glow = _png(_run(call, "vfx-flipbook", output_dir=str(tmp_path / "p"), alpha="premultiplied", **options)["image"])
    straight = _png(_run(call, "vfx-flipbook", output_dir=str(tmp_path / "s"), **options)["image"])
    lit = glow[..., :3].max(axis=2) > 60
    assert lit.any() and (glow[lit][:, 3] < 40).all()  # an additive effect covers nothing
    assert (straight[lit][:, 3] > 0).all()  # straight alpha has to turn that light into opacity
    document = json.loads((tmp_path / "p" / "magic.json").read_text())
    assert document["alpha"] == "premultiplied" and document["blend"].startswith("One,")


def test_flipbook_requests_that_cannot_work_change_nothing(call, items, tmp_path):
    where = {"output_dir": str(tmp_path / "x")}
    _rejected(call, "vfx-flipbook", "either 'preset' or 'objects'", **where)
    _rejected(call, "vfx-flipbook", "either 'preset' or 'objects'", preset="fire", objects=["Mover"], **where)
    _rejected(call, "vfx-flipbook", "plays once", preset="smoke", loop=True, **where)
    _rejected(call, "vfx-flipbook", "over the limit", preset="smoke", frames=256, size=[1024, 1024], **where)
    _rejected(call, "vfx-flipbook", "must be after", objects=["Mover"], frame_start=5, frame_end=5, **where)
    assert not (tmp_path / "x").exists()
    (tmp_path / "smoke.json").write_text("mine")
    _rejected(call, "vfx-flipbook", "already exists", preset="smoke", output_dir=str(tmp_path))
    assert (tmp_path / "smoke.json").read_text() == "mine" and not (tmp_path / "smoke.png").exists()
