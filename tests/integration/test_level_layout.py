"""level-layout: a dungeon and a village planned, built and checked, with locked pieces kept and failures named."""

import json
from pathlib import Path

import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _rejected, _run
from tests.integration.test_scene_query import _WIPE

_HILLS = """
n, step = 101, 0.75
points = [((i - 50) * step, (j - 50) * step, args['height'] * math.sin(i * 0.08) * math.cos(j * 0.07)) for j in range(n) for i in range(n)]
mesh = bpy.data.meshes.new('Hills')
mesh.from_pydata(points, [], [(j * n + i, j * n + i + 1, (j + 1) * n + i + 1, (j + 1) * n + i) for j in range(n - 1) for i in range(n - 1)])
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Hills', mesh))
"""


@pytest.fixture(autouse=True)
def _empty(call):  # noqa: F811
    _python(call, _WIPE)
    _python(call, "for text in list(bpy.data.texts):\n    bpy.data.texts.remove(text)")


def _level(call, operation, **arguments):  # noqa: F811
    return _run(call, "level-layout", operation=operation, name="Crypt", **arguments)


def _layout(call):  # noqa: F811
    return json.loads(_python(call, "__result__ = bpy.data.texts['Crypt.layout'].as_string()"))


def test_a_dungeon_is_connected_built_and_walkable(call, tmp_path):  # noqa: F811
    _run(call, "modular-kit", name="Kit", variants=2)
    plan = _level(call, "generate", type="dungeon", seed=3, output_path=str(tmp_path / "crypt.json"))
    assert plan["ok"], plan["unsatisfied"]
    assert plan["summary"]["rooms"] == 8 and plan["summary"]["connections"] >= 7
    layout = _layout(call)
    assert layout == json.loads((tmp_path / "crypt.json").read_text()) and layout["format"] == "blender-mcp-layout/1"
    assert {room["role"] for room in layout["rooms"]} >= {"start", "exit", "treasure"}

    built = _level(call, "build")
    assert built["ok"] and built["sockets"]["mismatch_count"] == 0 and built["sockets"]["open_wall_ends"] == 0, built
    assert sum(built["placed"].values()) == plan["summary"]["placements"]
    assert _python(call, "__result__ = bpy.data.objects['Kit_wall'].data.users") > 20  # linked, not copied

    check = _level(call, "validate", preview={"path": str(tmp_path / "walk.png")})
    assert check["ok"], check["unsatisfied"]
    assert check["walkability"]["places_checked"] == 9 and check["collisions"]["count"] == 0
    assert "Not a runtime navmesh" in check["method"]
    assert (tmp_path / "walk.png").read_bytes().startswith(b"\x89PNG")

    # The checks can fail: a giant does not fit the doors, and a wall across a doorway cuts rooms off.
    giant = _level(call, "validate", agent={"radius": 0.8, "height": 2.6})
    assert not giant["ok"] and giant["walkability"]["unreached"] and giant["entrances"]["failed"]
    _python(
        call,
        "doors = [o for o in bpy.data.collections['Crypt'].objects if o.get('mcp_asset') == 'door']\n"
        "for o in doors:\n    o.data = bpy.data.objects['Kit_wall'].data",
    )
    shut = _level(call, "validate")
    assert len(shut["walkability"]["unreached"]) >= 7 and {item["rule"] for item in shut["unsatisfied"]} >= {
        "walkability",
        "entrance",
    }


def test_every_seed_gives_a_connected_dungeon_and_the_same_one_twice(call):  # noqa: F811
    seen = set()
    for seed in range(12):
        _level(call, "generate", seed=seed, dungeon={"rooms": 12, "loops": 0}, on_exists="replace")
        layout = _layout(call)
        reached, todo = {"room-1"}, ["room-1"]
        while todo:
            name = todo.pop()
            for link in layout["connections"]:
                for one, two in ((link["from"], link["to"]), (link["to"], link["from"])):
                    if one == name and two not in reached:
                        reached.add(two)
                        todo.append(two)
        assert reached == {room["id"] for room in layout["rooms"]}
        assert not [item for item in layout["unsatisfied"] if item["rule"] == "connection"]
        seen.add(json.dumps(layout["placements"]))
    assert len(seen) == 12
    _level(call, "generate", seed=11, dungeon={"rooms": 12, "loops": 0}, on_exists="replace")
    assert json.dumps(_layout(call)["placements"]) in seen
    crowded = _level(call, "generate", size=[12, 12], dungeon={"rooms": 20}, on_exists="replace")
    missing = next(item for item in crowded["unsatisfied"] if item["rule"] == "rooms")
    assert not crowded["ok"] and missing["wanted"] == 20 and missing["got"] == crowded["summary"]["rooms"]


def test_a_village_follows_its_terrain_and_says_what_did_not_fit(call):  # noqa: F811
    _python(call, _HILLS, height=1.5)
    _run(call, "modular-kit", name="Timber", style="village", variants=1)
    _run(call, "create-tree", name="Oak", height=4, seed=2)
    biomes = [
        {"asset": "Oak", "count": 30, "max_slope": 5, "min_height": 0, "clearance": 2, "id": "wood"},
        {"asset": "Fern", "count": 5},
    ]
    options = {"type": "village", "kit": "Timber", "terrain": "Hills", "seed": 3, "biomes": biomes}
    plan = _level(call, "generate", **options, village={"houses": 6})
    assert [item for item in plan["unsatisfied"] if item["rule"] == "biome"] == [
        {"rule": "biome", "reason": "nothing is called 'Fern'", "id": "biome-2"}
    ]
    layout = _layout(call)
    assert len(layout["groups"]) == plan["summary"]["houses"] >= 4
    assert [mark["id"] for mark in layout["landmarks"]] == ["landmark"]
    trees = [item for item in layout["placements"] if item.get("biome") == "wood"]
    ground = _python(
        call,
        """
terrain = bpy.data.objects['Hills']
result = []
for x, y in args['points']:
    hit, place, normal, _ = terrain.ray_cast((x, y, 50), (0, 0, -1))
    result.append([place.z, math.degrees(math.acos(normal.z))])
__result__ = result
""",
        points=[item["position"][:2] for item in trees],
    )
    assert len(trees) == 30
    for item, (height, slope) in zip(trees, ground, strict=True):
        assert item["position"][2] == pytest.approx(height - 0.03, abs=0.01) and slope <= 5.01 and height >= 0
        for road in layout["roads"]:
            nearest = min((item["position"][0] - x) ** 2 + (item["position"][1] - y) ** 2 for x, y in road["points"])
            assert nearest**0.5 > road["width"] / 2 + 1.5
    built = _level(call, "build")
    assert built["sockets"]["mismatch_count"] == 0 and built["placed"]["roof"] >= 16
    check = _level(call, "validate")
    assert check["ok"], check["unsatisfied"]
    assert check["entrances"]["checked"] == len(layout["groups"])

    _python(call, "bpy.data.objects.remove(bpy.data.objects['Hills'])")
    _python(call, _HILLS, height=9)
    steep = _level(call, "generate", **options, village={"houses": 12, "max_rise": 0.3}, on_exists="replace")
    short = next(item for item in steep["unsatisfied"] if item["rule"] == "houses")
    assert short["got"] < 12 and "slope" in short["reason"]


def test_locked_and_authored_pieces_survive_a_new_plan(call):  # noqa: F811
    _run(call, "modular-kit", name="Kit", variants=1)
    mine = [
        {"id": "gate", "asset": "door", "position": [0, -20, 0], "rotation_z": 90},
        {"id": "beside", "asset": "wall", "attach": {"to": "gate", "socket": "right", "with": "left"}},
        {"id": "wrong", "asset": "floor", "attach": {"to": "gate", "socket": "right", "with": "west"}},
    ]
    plan = _level(call, "generate", seed=1, placements=mine)
    assert [item for item in plan["unsatisfied"] if item.get("id") == "wrong"][0]["rule"] == "attach"
    placed = {item["id"]: item for item in _layout(call)["placements"]}
    assert placed["beside"]["position"] == pytest.approx([0, -18, 0]) and placed["beside"]["locked"]
    assert placed["beside"]["rotation_z"] % 360 == pytest.approx(90)
    _level(call, "build")

    barrel = next(name for name in placed if name.startswith("barrel"))
    move = "o = bpy.data.objects['Crypt_' + args['id']]\no.location.x += 0.4\n"
    _python(call, move, id=barrel)
    _rejected(call, "level-layout", "moved by hand", operation="build", name="Crypt", on_exists="replace")
    _python(call, "bpy.data.objects['Crypt_' + args['id']]['mcp_locked'] = 1", id=barrel)
    _python(
        call,
        "extra = bpy.data.objects.new('MyChest', None)\nbpy.data.collections['Crypt'].objects.link(extra)",
    )
    where = "__result__ = list(bpy.data.objects['Crypt_' + args['id']].location)"
    before = _python(call, where, id=barrel)
    _level(call, "generate", seed=2, on_exists="replace")  # another dungeon altogether
    planned = next(item for item in _layout(call)["placements"] if item["id"] == barrel)
    assert planned["position"] == pytest.approx(before, abs=1e-3) and planned["locked"]
    rebuilt = _level(call, "build", on_exists="replace")
    assert _python(call, where, id=barrel) == before and barrel in rebuilt["kept_locked"]
    assert {"gate", "beside", barrel} <= {item["id"] for item in _layout(call)["placements"] if item.get("locked")}
    assert _python(call, "__result__ = 'MyChest' in bpy.data.collections['Crypt'].objects")

    _python(call, move, id="gate")
    _python(
        call,
        "o = next(o for o in bpy.data.collections['Crypt'].objects if o.get('mcp_asset') == 'pillar')\no.location.x += 1\nargs",
    )
    _level(call, "build", on_exists="replace", discard_edits=True)
    assert _python(call, where, id="gate")[0] == pytest.approx(0.4)  # locked, so the edit stays


def test_collisions_and_bad_requests_are_named(call, tmp_path):  # noqa: F811
    _rejected(call, "level-layout", "run generate first", operation="build", name="Crypt")
    _run(call, "modular-kit", name="Kit", variants=1, grid=3)
    _level(call, "generate", seed=1, grid=2)
    _rejected(call, "level-layout", "grid is 2 but the kit's is 3", operation="build", name="Crypt")
    _rejected(call, "level-layout", "already|is stored", operation="generate", name="Crypt")
    _run(call, "modular-kit", name="Kit", variants=1, on_exists="replace")
    _level(call, "build")
    _rejected(call, "level-layout", "already exists", operation="build", name="Crypt")
    _python(
        call,
        "a, b = [o for o in bpy.data.collections['Crypt'].objects if o.get('mcp_asset') == 'pillar'][:2]\na.location = b.location",
    )
    hit = _level(call, "validate")
    assert hit["collisions"]["count"] >= 1 and "collision" in {item["rule"] for item in hit["unsatisfied"]}

    _python(call, "bpy.context.scene.collection.children.link(bpy.data.collections.new('Mine'))")
    layout = {**_layout(call), "name": "Mine"}
    _rejected(
        call, "level-layout", "was not made by", operation="build", name="Mine", layout=layout, on_exists="replace"
    )
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({**layout, "format": "blender-mcp-layout/9"}))
    _rejected(call, "level-layout", "Not a blender-mcp-layout/1", operation="build", name="New", path=str(broken))
    twice = {**layout, "placements": [layout["placements"][0]] * 2}
    _rejected(call, "level-layout", "Two placements", operation="build", name="New", layout=twice)
    assert Path(broken).exists()
