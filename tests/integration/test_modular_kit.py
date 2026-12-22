"""modular-kit: pieces on a grid that meet, share materials and survive a rebuild."""

import json

import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _rejected, _run
from tests.integration.test_scene_query import _WIPE

# Closed, consistent, and every separate solid facing outward: one stone turned inside out hides in a total volume.
_SOLIDS = """
import bmesh
bad = []
for obj in bpy.data.collections[args['kit']].objects:
    bm = bmesh.new(); bm.from_mesh(obj.data)
    if any(not e.is_contiguous for e in bm.edges):
        bad.append([obj.name, 'open'])
    seen = set()
    for face in bm.faces:
        if face in seen:
            continue
        todo, volume = [face], 0.0
        seen.add(face)
        while todo:
            f = todo.pop()
            points = [v.co for v in f.verts]
            volume += sum(points[0].dot(points[i].cross(points[i + 1])) for i in range(1, len(points) - 1))
            for e in f.edges:
                for g in e.link_faces:
                    if g not in seen:
                        seen.add(g); todo.append(g)
        if volume < -1e-9:
            bad.append([obj.name, 'inside out'])
    bm.free()
__result__ = bad
"""


@pytest.fixture(autouse=True)
def _empty(call):  # noqa: F811
    _python(call, _WIPE)


@pytest.mark.parametrize("style", ["dungeon", "village"])
def test_a_kit_is_closed_on_its_grid_and_its_seams_meet(call, style):  # noqa: F811
    for number, options in enumerate(({}, {"grid": 3, "wall_height": 3.6, "thickness": 0.5, "seed": 4})):
        kit = _run(call, "modular-kit", name=f"K{number}", style=style, **options)
        check = kit["validation"]
        assert check["ok"], check["problems"]
        assert check["seams"]["checked"] > 20 and check["dimensions"]["checked"] == len(kit["pieces"])
        assert _python(call, _SOLIDS, kit=f"K{number}") == []
        kinds = {piece["piece"] for piece in kit["pieces"]}
        assert {"floor", "wall", "corner", "door", "window", "stairs", "pillar"} <= kinds
        assert ("roof" in kinds) == (style == "village")
        assert max(piece["triangles"] for piece in kit["pieces"]) < 6000
        for piece in kit["pieces"]:
            if piece["piece"] in ("wall", "door", "window", "floor"):
                assert piece["size"][0] == pytest.approx(kit["grid"], abs=1e-3)
        used = _python(
            call,
            "__result__ = sorted({m.name for o in bpy.data.collections[args['kit']].objects for m in o.data.materials})",
            kit=f"K{number}",
        )
        assert set(used) <= set(kit["materials"].values())


def test_sockets_name_what_fits(call):  # noqa: F811
    _run(call, "modular-kit", name="Kit")
    sockets = _python(
        call, "__result__ = {o['mcp_piece']: o['mcp_sockets'] for o in bpy.data.collections['Kit'].objects}"
    )
    sockets = {piece: {s["id"]: s for s in json.loads(value)} for piece, value in sockets.items()}
    right, left = sockets["wall"]["right"], sockets["door"]["left"]
    assert (right["position"], left["position"]) == ([1, 0, 0], [-1, 0, 0]) and right["direction"] == [1, 0, 0]
    for one in (s for piece in sockets.values() for s in piece.values()):
        for two in (s for piece in sockets.values() for s in piece.values()):
            assert (two["label"] in one["accepts"]) == (one["label"] in two["accepts"]), (one, two)
    assert left["label"] in right["accepts"] and sockets["floor"]["west"]["label"] not in right["accepts"]


def test_a_seed_repeats_and_named_materials_are_used(call):  # noqa: F811
    _python(call, "bpy.data.materials.new('MyStone')")
    shape = (
        "__result__ = [[round(c, 5) for v in bpy.data.objects[n].data.vertices for c in v.co] for n in args['names']]"
    )
    kit = _run(call, "modular-kit", name="A", seed=2, pieces=["wall"], materials={"wall": "MyStone"})
    assert kit["materials"]["wall"] == "MyStone" and "MyStone" not in kit["created_materials"]
    for name, seed in (("B", 2), ("C", 3)):
        _run(call, "modular-kit", name=name, seed=seed, pieces=["wall"])
    a, b, c = _python(call, shape, names=["A_wall", "B_wall", "C_wall"])
    assert a == b != c


def test_a_rebuild_updates_placed_copies_and_spares_edits(call):  # noqa: F811
    _run(call, "modular-kit", name="Kit", pieces=["wall", "crate"], variants=1)
    _python(
        call,
        "copy = bpy.data.objects.new('Placed', bpy.data.objects['Kit_wall'].data)\n"
        "bpy.context.scene.collection.objects.link(copy)\ncopy.location = (9, 9, 0)",
    )
    _rejected(call, "modular-kit", "already exists", name="Kit", pieces=["wall"])
    _run(call, "modular-kit", name="Kit", pieces=["wall", "crate"], variants=1, wall_height=4, on_exists="replace")
    height, location, shared = _python(
        call,
        "p = bpy.data.objects['Placed']\n__result__ = [max(v.co.z for v in p.data.vertices), list(p.location), p.data == bpy.data.objects['Kit_wall'].data]",
    )
    assert height == pytest.approx(4, abs=1e-3) and location == [9, 9, 0] and shared
    _python(call, "bpy.data.objects['Kit_wall'].data.vertices[0].co.z += 0.2")
    _rejected(call, "modular-kit", "Kit_wall", name="Kit", pieces=["wall"], on_exists="replace")
    _run(call, "modular-kit", name="Kit", pieces=["wall"], on_exists="replace", discard_edits=True)
    _python(call, "bpy.context.scene.collection.children.link(bpy.data.collections.new('Mine'))")
    _rejected(call, "modular-kit", "Mine", name="Mine", on_exists="replace")


def test_bad_requests_change_nothing(call):  # noqa: F811
    for message, options in (
        ("has no piece", {"style": "dungeon", "pieces": ["roof"]}),
        ("thickness", {"grid": 1, "thickness": 0.9}),
        ("wall_height", {"wall_height": 0.5}),
    ):
        _rejected(call, "modular-kit", message, **options)
