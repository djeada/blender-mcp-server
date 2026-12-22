"""tileset-render: autotile sets, their seams and masks, and the documented Godot loader run in a real Godot."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _rejected, _run
from tests.integration.test_scene_query import _WIPE

DOCS = Path(__file__).resolve().parents[2] / "docs" / "levels.md"
GODOT = os.environ.get("GODOT_BIN") or shutil.which("godot")
needs_godot = pytest.mark.skipif(GODOT is None, reason="needs a Godot 4 binary (GODOT_BIN or godot on PATH)")
STEPS = {
    "N": (0, -1),
    "NE": (1, -1),
    "E": (1, 0),
    "SE": (1, 1),
    "S": (0, 1),
    "SW": (-1, 1),
    "W": (-1, 0),
    "NW": (-1, -1),
}
MAP = [
    "............",
    "..####...#..",
    "..#####..##.",
    ".##..###....",
    ".##..####.#.",
    "..########..",
    "...###......",
    "............",
]

_MATERIALS = """
for name, light, dark in (('Dirt', (.23, .14, .07, 1), (.12, .065, .03, 1)), ('Grass', (.13, .27, .05, 1), (.04, .13, .02, 1))):
    material = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()
    output, shader = tree.nodes.new('ShaderNodeOutputMaterial'), tree.nodes.new('ShaderNodeBsdfDiffuse')
    noise, ramp = tree.nodes.new('ShaderNodeTexNoise'), tree.nodes.new('ShaderNodeValToRGB')
    place = tree.nodes.new('ShaderNodeTexCoord')
    noise.inputs['Scale'].default_value = 4
    ramp.color_ramp.elements[0].color, ramp.color_ramp.elements[1].color = dark, light
    tree.links.new(place.outputs['Object'], noise.inputs['Vector'])
    tree.links.new(noise.outputs[0], ramp.inputs[0])
    tree.links.new(ramp.outputs[0], shader.inputs['Color'])
    tree.links.new(shader.outputs[0], output.inputs['Surface'])
"""


@pytest.fixture
def ground(call):  # noqa: F811
    _python(call, _WIPE)
    _python(call, _MATERIALS)
    return {"base": {"material": "Dirt"}, "over": {"material": "Grass"}, "samples": 4}


def _reduce(have, corners):
    sides = {side for side in have if len(side) == 1}
    if not corners:
        return sides
    return sides | {side for side in have if len(side) == 2 and set(side) <= sides}


def _expected(rows, bits, corners):
    solid = {(x, y) for y, row in enumerate(rows) for x, mark in enumerate(row) if mark == "#"}
    return {
        (x, y): sum(
            bits[side] for side in _reduce({s for s, (dx, dy) in STEPS.items() if (x + dx, y + dy) in solid}, corners)
        )
        for x, y in solid
    }


def test_blob_and_edge_sets_hold_every_mask_once_and_their_seams_meet(call, tmp_path, ground):  # noqa: F811
    for kind, count in (("blob47", 47), ("edges16", 16)):
        result = _run(call, "tileset-render", output_dir=str(tmp_path / kind), set=kind, tile_px=32, **ground)
        assert result["checks"]["ok"] and result["checks"]["seams"]["failed"] == 0, result["checks"]
        assert result["checks"]["seams"]["pairs"] > count
        data = json.loads(Path(result["data"]).read_text())
        assert data["format"] == "blender-mcp-tileset/1"
        over = [tile for tile in data["tiles"] if tile["terrain"] == "grass" and not tile["variant"]]
        assert len(over) == count == len({tile["mask"] for tile in over})
        assert all(tile["mask"] == sum(data["mask_bits"][side] for side in tile["neighbours"]) for tile in over)
        # The regions lie on the grid the layout describes, inside the picture and apart from each other.
        step = [data["tile"][i] + data["layout"]["separation"] for i in (0, 1)]
        for tile in data["tiles"]:
            assert tile["region"][:2] == [data["layout"]["margin"] + tile["cell"][i] * step[i] for i in (0, 1)]
            assert all(tile["region"][i] + tile["region"][i + 2] <= data["size"][i] for i in (0, 1))
        assert len({tuple(tile["cell"]) for tile in data["tiles"]}) == len(data["tiles"])


def test_the_same_scene_gives_the_same_bytes_and_stays_as_it_was(call, tmp_path, ground):  # noqa: F811
    state = """
scene, data = bpy.context.scene, bpy.data
kinds = ('scenes', 'objects', 'meshes', 'materials', 'cameras', 'lights', 'worlds', 'collections')
images = [image.name for image in data.images if image.type != 'RENDER_RESULT']
__result__ = [scene.name, scene.render.engine, scene.render.resolution_x, images, *(len(getattr(data, k)) for k in kinds)]
"""
    before = _python(call, state)
    options = {**ground, "projection": "isometric", "tile_px": 32, "colors": 16, "preview": {"map": MAP}}
    one = _run(call, "tileset-render", output_dir=str(tmp_path / "a"), **options)
    two = _run(call, "tileset-render", output_dir=str(tmp_path / "b"), **options)
    for key in ("image", "data"):
        assert Path(one[key]).read_bytes() == Path(two[key]).read_bytes()
    assert one["preview"]["png_base64"] == two["preview"]["png_base64"]
    assert one["tile"] == [32, 16] and one["checks"]["coverage"]["overlapping_pixels"] == 0
    assert _python(call, state) == before


def test_kit_pieces_become_floors_and_standing_tiles(call, tmp_path, ground):  # noqa: F811
    _run(call, "modular-kit", name="TileKit", pieces=["floor", "wall", "crate"])
    result = _run(
        call,
        "tileset-render",
        output_dir=str(tmp_path / "kit"),
        base={"material": "Dirt"},
        over={"object": "TileKit_floor"},
        projection="isometric",
        pieces=["TileKit_wall", "TileKit_crate"],
        piece_turns=2,
        tile_px=32,
        samples=2,
    )
    assert result["pieces"] == 4
    data = json.loads(Path(result["data"]).read_text())
    wall = next(piece for piece in data["pieces"] if piece["object"] == "TileKit_wall")
    # Isometric at 32 px over 2 units: 3 units of wall stand 3 * density * cos 30 high, over its own half diamond.
    tall = 3 * result["pixels_per_unit"] / 2**0.5 * 2**0.5 * 0.866
    assert tall <= wall["region"][3] <= tall + 16, (wall, result["pixels_per_unit"])
    assert 0 < wall["anchor"][1] < wall["region"][3]
    _rejected(
        call,
        "tileset-render",
        "not one tile",
        output_dir=str(tmp_path / "no"),
        base={"material": "Dirt"},
        over={"object": "TileKit_floor"},
        tile_size=3,
    )


def test_bad_requests_write_nothing(call, tmp_path, ground):  # noqa: F811
    good = {**ground, "output_dir": str(tmp_path / "x"), "tile_px": 16}
    for message, change in (
        ("No material named", {"base": {"material": "Nope"}}),
        ("multiple of 4", {"tile_px": 18}),
        ("different ids", {"over": {"material": "Dirt"}}),
        ("too small for that wobble", {"edge": {"inset": 0.05, "wobble": 0.08}}),
    ):
        _rejected(call, "tileset-render", message, **{**good, **change})
    assert not (tmp_path / "x").exists()
    first = _run(call, "tileset-render", **good)
    kept = Path(first["image"]).read_bytes()
    _rejected(call, "tileset-render", "already exists", **{**good, "seed": 9})
    assert Path(first["image"]).read_bytes() == kept
    _run(call, "tileset-render", **{**good, "on_exists": "replace"})


_HARNESS = """extends SceneTree

func _init() -> void:
    var arguments := OS.get_cmdline_user_args()
    var atlas := ImageTexture.create_from_image(Image.load_from_file(arguments[1]))
    var tiles := load_tileset(arguments[0], atlas)
    var rows: Array = JSON.parse_string(arguments[3])
    var layer := TileMapLayer.new()
    layer.tile_set = tiles
    root.add_child(layer)
    var ground: Array[Vector2i] = []
    var grass: Array[Vector2i] = []
    for y in rows.size():
        for x in rows[y].length():
            ground.append(Vector2i(x, y))
            if rows[y][x] == "#":
                grass.append(Vector2i(x, y))
    layer.set_cells_terrain_connect(ground, 0, 0, false)
    layer.set_cells_terrain_connect(grass, 0, 1, false)
    var cells := {}
    for cell in ground:
        var at := layer.get_cell_atlas_coords(cell)
        cells["%d,%d" % [cell.x, cell.y]] = [at.x, at.y]
    var east := layer.map_to_local(Vector2i(1, 0)) - layer.map_to_local(Vector2i.ZERO)
    var south := layer.map_to_local(Vector2i(0, 1)) - layer.map_to_local(Vector2i.ZERO)
    var region := (tiles.get_source(0) as TileSetAtlasSource).get_tile_texture_region(Vector2i(3, 1))
    var report := {"cells": cells, "east": [east.x, east.y], "south": [south.x, south.y],
        "region": [region.position.x, region.position.y, region.size.x, region.size.y],
        "tiles": (tiles.get_source(0) as TileSetAtlasSource).get_tiles_count()}
    var out := FileAccess.open(arguments[2], FileAccess.WRITE)
    out.store_string(JSON.stringify(report))
    out.close()
    quit()

"""


@needs_godot
@pytest.mark.parametrize(
    ("projection", "kind"), [("topdown", "blob47"), ("isometric", "blob47"), ("topdown", "edges16")]
)
def test_the_documented_loader_lets_godot_pick_the_right_tiles(call, tmp_path, ground, projection, kind):  # noqa: F811
    result = _run(
        call, "tileset-render", output_dir=str(tmp_path / "set"), projection=projection, set=kind, tile_px=32, **ground
    )
    blocks = re.findall(r"```gdscript\n(.*?)```", DOCS.read_text(), re.S)
    assert len(blocks) == 1
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.godot").write_text('config_version=5\n\n[application]\nconfig/name="tiles"\n')
    (project / "check.gd").write_text(_HARNESS + blocks[0])
    report_path = tmp_path / "report.json"
    done = subprocess.run(
        [
            GODOT,
            "--headless",
            "--path",
            str(project),
            "--script",
            "res://check.gd",
            "--",
            result["data"],
            result["image"],
            str(report_path),
            json.dumps(MAP),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert report_path.exists(), done.stdout + done.stderr
    report = json.loads(report_path.read_text())
    data = json.loads(Path(result["data"]).read_text())
    assert report["tiles"] == len(data["tiles"])
    by_cell = {tuple(tile["cell"]): tile for tile in data["tiles"]}
    assert report["region"] == by_cell[(3, 1)]["region"]
    width, height = data["tile"]
    if projection == "isometric":
        assert (report["east"], report["south"]) == ([width / 2, height / 2], [-width / 2, height / 2])
    else:
        assert (report["east"], report["south"]) == ([width, 0], [0, height])
    expected = _expected(MAP, data["mask_bits"], kind == "blob47")
    for key, cell in report["cells"].items():
        tile, place = by_cell[tuple(cell)], tuple(int(v) for v in key.split(","))
        assert tile["terrain"] == ("grass" if place in expected else "dirt"), place
        if place in expected:
            full = tile["mask"] if tile["mask"] is not None else sum(data["mask_bits"].values())
            assert full == expected[place], (place, tile["id"])
