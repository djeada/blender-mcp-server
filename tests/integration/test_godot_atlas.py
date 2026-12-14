"""The GDScript in docs/sprites.md, run in a real Godot against an atlas this server made.

The test takes the code out of the documentation, so the docs cannot say one thing and the test another. It needs a
Godot 4 binary (GODOT_BIN, or `godot` on PATH) and is skipped without one.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _run
from tests.integration.test_sprites import _picture, _sprites, rig  # noqa: F401 - the little rig the sprites use

DOCS = Path(__file__).resolve().parents[2] / "docs" / "sprites.md"
GODOT = os.environ.get("GODOT_BIN") or shutil.which("godot")
needs_godot = pytest.mark.skipif(GODOT is None, reason="needs a Godot 4 binary (GODOT_BIN or godot on PATH)")

# What the documentation tells a reader to paste in; the harness only adds what a script needs to run on its own.
_HARNESS = """extends SceneTree

func _init() -> void:
    var arguments := OS.get_cmdline_user_args()
    var json_path: String = arguments[0]
    var atlas_path: String = arguments[1]
    var folder: String = arguments[2]
    var atlas := ImageTexture.create_from_image(Image.load_from_file(atlas_path))
    var data: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(json_path))
    var frames := load_frames(json_path, atlas)
    var report := {"animations": {}, "pivot": [], "offset": []}
    for animation in frames.get_animation_names():
        var entry := {
            "count": frames.get_frame_count(animation),
            "speed": frames.get_animation_speed(animation),
            "loop": frames.get_animation_loop(animation),
            "sizes": [],
        }
        for index in range(frames.get_frame_count(animation)):
            var texture := frames.get_frame_texture(animation, index)
            var size := texture.get_size()
            entry["sizes"].append([size.x, size.y])
            var canvas := Image.create(int(size.x), int(size.y), false, Image.FORMAT_RGBA8)
            var piece: Image = (texture as AtlasTexture).atlas.get_image().get_region((texture as AtlasTexture).region)
            var margin := (texture as AtlasTexture).margin
            canvas.blit_rect(piece, Rect2i(Vector2i.ZERO, piece.get_size()), Vector2i(margin.position))
            canvas.save_png("%s/%s_%d.png" % [folder, animation, index])
        report["animations"][animation] = entry
    var sprite := AnimatedSprite2D.new()
    sprite.sprite_frames = frames
    sprite.animation = frames.get_animation_names()[0]
    sprite.centered = false
    sprite.offset = -pivot_of(data)
    root.add_child(sprite)
    report["pivot"] = [pivot_of(data).x, pivot_of(data).y]
    report["offset"] = [sprite.offset.x, sprite.offset.y]
    var out := FileAccess.open(folder + "/report.json", FileAccess.WRITE)
    out.store_string(JSON.stringify(report))
    out.close()
    quit()

"""


def _docs_script():
    blocks = re.findall(r"```gdscript\n(.*?)```", DOCS.read_text(), re.S)
    assert len(blocks) == 1, "docs/sprites.md should hold exactly one GDScript block"
    return blocks[0]


def _run_godot(project, json_path, atlas_path, folder):
    project.mkdir(exist_ok=True)
    (project / "project.godot").write_text('config_version=5\n\n[application]\nconfig/name="atlas-check"\n')
    (project / "check.gd").write_text(_HARNESS + _docs_script())
    done = subprocess.run(
        [
            GODOT,
            "--headless",
            "--path",
            str(project),
            "--script",
            "res://check.gd",
            "--",
            json_path,
            atlas_path,
            folder,
        ],
        capture_output=True,
        text=True,
        timeout=90,  # a script error leaves Godot idle rather than exiting
        check=False,
    )
    log = done.stdout + done.stderr  # (a timeout raises: Godot prints nothing useful when it is killed)
    assert "SCRIPT ERROR" not in log and "Parse Error" not in log, log[-1500:]
    return json.loads((Path(folder) / "report.json").read_text()), log


@needs_godot
def test_the_documented_loader_rebuilds_every_frame_and_the_anchor_in_godot(call, rig, tmp_path):
    anchor = [48, 80]
    for folder, clip, more in (
        ("walk", "walk", {"action": "swing", "frame_end": 9, "frame_step": 4}),
        ("idle", "idle", {"frames": [1]}),
    ):
        rendered = _sprites(
            call,
            subject="Rig",
            output_dir=str(tmp_path / folder),
            clip=clip,
            directions=4,
            size=[96, 96],
            anchor_px=anchor,
            **more,
        )
        assert rendered["checks"]["ok"] is True, rendered["checks"]
    # trimmed, padded and extruded, nothing else: the frames come back exactly as they were drawn
    made = _run(
        call,
        "sprite-atlas",
        manifests=[str(tmp_path / "walk" / "sprites.json"), str(tmp_path / "idle" / "sprites.json")],
        output_dir=str(tmp_path / "atlas"),
        name="hero",
        trim=True,
        alpha_threshold=0,  # keep partial alpha, or the atlas hardens it and the frames no longer match
        padding=2,
        extrude=1,
        expect_frames={"walk": 3, "idle": 1},
    )
    assert made["checks"]["ok"] is True, made["checks"]
    document = json.loads((tmp_path / "atlas" / "hero.json").read_text())
    out = tmp_path / "godot"
    out.mkdir()
    report, _log = _run_godot(
        tmp_path / "project", str(tmp_path / "atlas" / "hero.json"), str(tmp_path / "atlas" / "hero.png"), str(out)
    )

    names = {f"{clip['name']}_{direction['name']}" for clip in document["clips"] for direction in clip["directions"]}
    assert set(report["animations"]) == names and len(names) == 8  # walk and idle, four directions each
    checked = 0
    for clip in document["clips"]:
        for direction in clip["directions"]:
            animation = report["animations"][f"{clip['name']}_{direction['name']}"]
            assert animation["count"] == len(direction["frames"]) and animation["speed"] == clip["fps"]
            assert animation["loop"] is clip["loop"]
            for index, entry in enumerate(direction["frames"]):
                assert (
                    animation["sizes"][index] == entry["source_size"] == [96, 96]
                )  # margin brings back the full frame
                source_folder = tmp_path / ("walk" if clip["name"] == "walk" else "idle")
                original = _picture(source_folder, entry["file"])
                rebuilt = _picture(out, f"{clip['name']}_{direction['name']}_{index}.png")
                assert rebuilt.shape == original.shape
                assert (rebuilt[..., 3] == original[..., 3]).all(), entry["id"]
                visible = original[..., 3] > 0
                assert np.array_equal(rebuilt[visible], original[visible]), entry["id"]
                checked += 1
    assert checked == 16
    # pivot_of gives the anchor pixel of the full frame, and an uncentred sprite is drawn with its top left at `offset`,
    # so the node's origin sits on that pixel
    assert report["pivot"] == pytest.approx(anchor) and report["offset"] == pytest.approx([-anchor[0], -anchor[1]])
