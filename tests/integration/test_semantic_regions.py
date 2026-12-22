"""Semantic regions against a real Blender: a prop, a modular building and a humanoid, and what edits may touch."""

import copy
import json

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run
from tests.integration.test_scene_query import _WIPE

# A sword as one mesh: a blade, a guard and a handle, stacked and sharing no vertices, and two flat grips that do.
_SWORD = """
import bmesh
bm = bmesh.new()
for low, high, width in ((0.0, 0.2, 0.04), (0.2, 0.25, 0.2), (0.25, 1.0, 0.06)):
    made = bmesh.ops.create_cube(bm, size=1)
    for v in made['verts']:
        v.co = (v.co.x * width, v.co.y * 0.03, low + (v.co.z + 0.5) * (high - low))
mesh = bpy.data.meshes.new('Sword')
bm.to_mesh(mesh)
bm.free()
sword = bpy.data.objects.new('Sword', mesh)
bpy.context.scene.collection.objects.link(sword)
for name in ('Steel', 'Gold', 'Leather'):
    bpy.data.materials.new(name)
mesh.materials.append(bpy.data.materials['Steel'])
__result__ = True
"""

_GRID = """
bpy.ops.mesh.primitive_grid_add(x_subdivisions=8, y_subdivisions=8, size=2)
bpy.context.object.name = 'Grid'
bpy.data.materials.new('Paint')
__result__ = True
"""

_POINTS = "o = bpy.data.objects[args['name']]\n__result__ = [[round(c, 6) for c in v.co] for v in o.data.vertices]"
_SUBDIVIDE = """
import bmesh
mesh = bpy.data.objects[args['name']].data
bm = bmesh.new()
bm.from_mesh(mesh)
bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=1, use_grid_fill=True)
bm.to_mesh(mesh)
bm.free()
__result__ = len(mesh.polygons)
"""


def _regions(call, operation, **arguments):
    return _run(call, "semantic-regions", operation=operation, **arguments)


def _faces(region, obj, select, **links):
    return {"id": region, "binding": {"type": "faces", "object": obj}, "select": select, **links}


@pytest.fixture
def sword(call):
    _python(call, _WIPE)
    _python(call, _SWORD)
    slab = [[-1, -1], [1, 1]]

    def between(low, high):
        return {"box": [[*slab[0], low], [*slab[1], high]]}

    return _regions(
        call,
        "define",
        regions=[
            {"id": "sword", "binding": {"type": "object", "object": "Sword"}},
            _faces("blade", "Sword", between(0.2501, 1.0), parent="sword", aliases=["edge", "klinge"], label="Blade"),
            _faces("guard", "Sword", {"box": [[-1, -1, 0.2], [1, 1, 0.25]]}, parent="sword"),
            _faces("handle", "Sword", {"box": [[-1, -1, 0], [1, 1, 0.1999]]}, parent="sword", aliases=["edge"]),
        ],
    )


@pytest.fixture
def grid(call):
    """Two halves that share the middle row of vertices, and a patch inside the left one."""
    _python(call, _WIPE)
    _python(call, _GRID)
    return _regions(
        call,
        "define",
        regions=[
            _faces("left", "Grid", {"box": [[-1, -1, 0], [0, 1, 0]]}, symmetry="right"),
            _faces("right", "Grid", {"box": [[0, -1, 0], [1, 1, 0]]}),
            _faces("patch", "Grid", {"box": [[-0.8, -0.3, 0], [-0.2, 0.3, 0]]}, parent="left"),
        ],
    )


# --- a prop


def test_a_prop_is_addressed_by_part_and_ambiguity_is_reported(call, sword):
    assert sword["created"] == ["sword", "blade", "guard", "handle"] and sword["replaced"] == []
    found = _regions(call, "resolve", names=["Blade", "klinge", "edge", "pommel"])
    assert found["matches"] == {"Blade": ["blade"], "klinge": ["blade"]}
    assert found["unresolved"] == ["pommel"] and found["ok"] is False
    assert found["ambiguous"] == {"edge": ["Sword:blade", "Sword:handle"]}
    assert found["count"] == 1 and found["regions"][0]["center"][2] == pytest.approx(0.625, abs=0.01)
    guard = _regions(call, "resolve", names=["guard"], select=True)
    assert guard["ok"] is True
    chosen = _python(call, "__result__ = sum(p.select for p in bpy.data.objects['Sword'].data.polygons)")
    assert chosen == guard["regions"][0]["faces"]


def test_a_material_goes_on_one_part_only(call, sword):
    result = _regions(call, "assign_material", region="blade", material="Gold")
    counts = _python(
        call,
        "m = bpy.data.objects['Sword'].data\nn = [x.name for x in m.materials]\n"
        "__result__ = {k: sum(n[p.material_index] == k for p in m.polygons) for k in n}",
    )
    assert counts["Gold"] == result["faces"] and counts["Steel"] == 18 - result["faces"] > 0


def test_a_duplicated_object_makes_ids_ambiguous_until_scoped(call, sword):
    _python(
        call,
        "o = bpy.data.objects['Sword']\nc = o.copy()\nc.data = o.data.copy()\nc.name = 'Spare'\n"
        "bpy.context.scene.collection.objects.link(c)\n__result__ = True",
    )
    assert _regions(call, "resolve", names=["blade"])["ambiguous"] == {"blade": ["Spare:blade", "Sword:blade"]}
    with pytest.raises(protocol.BridgeError, match="several objects"):
        _regions(call, "transform", region="blade", move=[0, 0, 0.1])
    before = _python(call, _POINTS, name="Sword")
    _regions(call, "transform", region="blade", move=[0, 0, 0.1], objects=["Spare"])
    assert _python(call, _POINTS, name="Sword") == before


# --- edits stay inside


def test_a_move_holds_shared_vertices_and_leaves_every_other_vertex_alone(call, grid):
    before = _python(call, _POINTS, name="Grid")
    result = _regions(call, "transform", region="left", move=[0, 0, 0.5])
    after = _python(call, _POINTS, name="Grid")
    assert result["held_vertices"] == 9 and result["moved_vertices"] == 36
    assert result["carried"] == ["patch"] and result["others_unchanged"] is True
    for old, new in zip(before, after, strict=True):
        assert (new == old) if old[0] >= -1e-6 else new == [old[0], old[1], 0.5]


def test_a_scale_is_about_the_regions_own_centre(call, grid):
    _regions(call, "transform", region="patch", scale=[0.5, 0.5, 1])
    patch = _regions(call, "resolve", names=["patch"])["regions"][0]
    assert patch["size"][0] == pytest.approx(0.25, abs=0.01) and patch["center"][0] == pytest.approx(-0.5, abs=0.01)


def test_an_inset_adds_a_rim_to_the_region_and_its_parents_only(call, grid):
    right = _regions(call, "resolve", names=["right"])["regions"][0]
    result = _regions(call, "transform", region="patch", inset=0.05, depth=0.2)
    assert result["added_faces"] > 0
    after = {item["id"]: item for item in _regions(call, "list")["regions"]}
    assert after["right"] == right
    assert {item["status"] for item in after.values()} == {"ok"}
    assert after["patch"]["faces"] == 4 + result["added_faces"] and after["left"]["faces"] == 32 + result["added_faces"]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"region": "patch"}, "Give move"),
        ({"region": "patch", "move": [0, 0, 50]}, "limited"),
        ({"region": "patch", "inset": 3}, "under half"),
        ({"region": "patch", "depth": 0.1}, "needs an 'inset'"),
        ({"region": "nose", "move": [0, 0, 1]}, "No region"),
    ],
)
def test_an_edit_that_is_not_bounded_changes_nothing(call, grid, arguments, message):
    before = _python(call, _POINTS, name="Grid")
    with pytest.raises(protocol.BridgeError, match=message):
        _regions(call, "transform", **arguments)
    assert _python(call, _POINTS, name="Grid") == before


def test_faces_two_unrelated_regions_share_need_confirmation_to_recolour(call, grid):
    _regions(call, "define", regions=[_faces("stripe", "Grid", {"box": [[-1, -0.3, 0], [1, 0.3, 0]]})])
    with pytest.raises(protocol.BridgeError, match="also belong to"):
        _regions(call, "assign_material", region="stripe", material="Paint")
    assert _regions(call, "assign_material", region="stripe", material="Paint", confirm=True)["faces"] == 16


# --- topology changes


def test_a_changed_mesh_is_never_used_until_remap_accepts_it(call, grid):
    _python(call, _SUBDIVIDE, name="Grid")
    assert {item["status"] for item in _regions(call, "list")["regions"]} == {"stale"}
    for operation, arguments in (
        ("transform", {"region": "patch", "move": [0, 0, 0.1]}),
        ("assign_material", {"region": "patch", "material": "Paint"}),
    ):
        with pytest.raises(protocol.BridgeError, match="stale"):
            _regions(call, operation, **arguments)
    result = _regions(call, "remap")
    assert result["ok"] is True and {item["id"] for item in result["remapped"]} == {"left", "right", "patch"}
    patch = next(item for item in result["regions"] if item["id"] == "patch")
    assert patch["status"] == "ok" and patch["faces"] == 16  # four faces, each now four


def test_editing_is_refused_while_any_region_of_the_object_is_unsettled(call, grid):
    _python(call, _SUBDIVIDE, name="Grid")
    _regions(call, "remap", names=["patch"])
    with pytest.raises(protocol.BridgeError, match="'left' on the same object is stale"):
        _regions(call, "transform", region="patch", move=[0, 0, 0.1])


def test_a_region_that_lost_faces_needs_confirmation(call, grid):
    _python(
        call,
        "import bmesh\nm = bpy.data.objects['Grid'].data\nbm = bmesh.new()\nbm.from_mesh(m)\n"
        "bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.calc_center_median().x > 0.5], context='FACES')\n"
        "bm.to_mesh(m)\nbm.free()\n__result__ = True",
    )
    result = _regions(call, "remap")
    assert [item["id"] for item in result["needs_confirmation"]] == ["right"] and result["ok"] is False
    assert result["needs_confirmation"][0]["after"]["area"] == pytest.approx(1.0, abs=0.01)
    assert next(r for r in result["regions"] if r["id"] == "right")["status"] == "stale"
    assert _regions(call, "remap", names=["right"], confirm=True)["ok"] is True


def test_a_replaced_mesh_marks_the_region_invalid_even_with_confirm(call, grid):
    _python(
        call,
        "o = bpy.data.objects['Grid']\nm = bpy.data.meshes.new('New')\n"
        "m.from_pydata([(0,0,0),(1,0,0),(1,1,0),(0,1,0)], [], [(0,1,2,3)])\no.data = m\n__result__ = True",
    )
    result = _regions(call, "remap", confirm=True)
    assert {item["id"] for item in result["invalid"]} == {"left", "right", "patch"} and result["remapped"] == []
    assert {item["status"] for item in _regions(call, "list")["regions"]} == {"invalid"}


# --- persistence


def test_regions_survive_a_rename_a_save_and_a_reload(call, grid, tmp_path):
    before = _regions(call, "list")["regions"]
    path = str(tmp_path / "grid.blend")
    _python(
        call,
        "bpy.data.objects['Grid'].name = 'Floor'\nbpy.ops.wm.save_as_mainfile(filepath=args['path'], copy=True)\n"
        "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
        "with bpy.data.libraries.load(args['path']) as (a, b): b.objects = ['Floor']\n"
        "bpy.context.scene.collection.objects.link(b.objects[0])\n__result__ = True",
        path=path,
    )
    after = _regions(call, "list")["regions"]
    assert after == [{**item, "object": "Floor"} for item in before]


def test_a_document_restores_regions_only_on_the_mesh_it_describes(call, grid, tmp_path):
    path = str(tmp_path / "regions.json")
    before = _regions(call, "list")["regions"]
    written = _regions(call, "export", path=path)
    document = json.loads((tmp_path / "regions.json").read_text())
    assert written["path"] == path and document["format"] == "blender-mcp-regions/1"
    _regions(call, "remove", names=["patch", "left", "right"])
    assert _regions(call, "list")["count"] == 0
    assert not _python(
        call, "__result__ = [a.name for a in bpy.data.objects['Grid'].data.attributes if 'region' in a.name]"
    )
    assert _regions(call, "import", path=path)["created"] == ["left", "right", "patch"]
    assert _regions(call, "list")["regions"] == before
    _python(call, _SUBDIVIDE, name="Grid")
    result = _regions(call, "import", document=document, on_exists="replace")
    assert {item["status"] for item in result["regions"]} == {"invalid"}


def test_links_must_name_regions_and_not_form_a_circle(call, grid):
    patch = _faces("patch", "Grid", {"indices": [0]}, parent="patch-b")
    other = _faces("patch-b", "Grid", {"indices": [1]}, parent="patch")
    for regions, message in (([patch], "not another region"), ([patch, other], "inside itself")):
        with pytest.raises(protocol.BridgeError, match=message):
            _regions(call, "define", regions=copy.deepcopy(regions), on_exists="replace")
    with pytest.raises(protocol.BridgeError, match="names 'left' as its parent"):
        _regions(call, "remove", names=["left"])
    assert {r["id"]: r.get("symmetry") for r in _regions(call, "list")["regions"]} == {
        "left": "right",
        "right": "left",
        "patch": None,
    }


# --- a building and a figure


def test_a_modular_building_is_edited_by_material_and_object(call):
    _python(call, _WIPE)
    slots = {}
    for slot in ("walls", "roof", "trim", "glass"):
        slots[slot] = f"House {slot}"
        _python(call, "bpy.data.materials.new(args['n'])\n__result__ = True", n=slots[slot])
    _python(call, "bpy.data.materials.new('Slate')\n__result__ = True")
    house = _run(call, "node-generator", operation="house", name="Cottage", materials=slots)["objects"][0]
    regions = [{"id": "house", "binding": {"type": "object", "object": house}}]
    for part in ("walls", "roof", "glass"):
        binding = {"type": "material", "object": house, "name": slots[part]}
        regions.append({"id": part, "parent": "house", "binding": binding})
    made = _regions(call, "define", regions=regions)
    assert made["regions"][1]["center"][2] < made["regions"][2]["center"][2]  # the roof is above the walls
    changed = _regions(call, "assign_material", region="roof", material="Slate")
    assert changed["regions"][0]["name"] == "Slate" and changed["regions"][0]["faces"] == made["regions"][2]["faces"]
    assert _regions(call, "resolve", names=["walls"])["regions"][0]["faces"] == made["regions"][1]["faces"]


def test_a_humanoid_has_head_hands_bones_and_landmarks(call):
    _python(call, _WIPE)
    _run(call, "humanoid-base-mesh", name="Hero", detail="low")
    _run(call, "humanoid-rig", object="Hero")
    groups = _python(call, "__result__ = [g.name for g in bpy.data.objects['Hero'].vertex_groups]")
    head = next(name for name in groups if name.lower() == "head")
    result = _regions(
        call,
        "define",
        regions=[
            {"id": "head", "binding": {"type": "vertex_group", "object": "Hero", "name": head}},
            {
                "id": "hand.l",
                "symmetry": "hand.r",
                "binding": {"type": "bone", "object": "Hero_Rig", "name": "hand.L"},
            },
            {"id": "hand.r", "binding": {"type": "bone", "object": "Hero_Rig", "name": "hand.R"}},
            {"id": "hips", "binding": {"type": "landmark", "object": "Hero", "name": "pelvis"}},
        ],
    )
    by_id = {item["id"]: item for item in result["regions"]}
    assert {item["status"] for item in by_id.values()} == {"ok"}
    assert by_id["head"]["center"][2] > 1.4 > by_id["hips"]["center"][2]
    assert by_id["hand.l"]["center"][0] == pytest.approx(-by_id["hand.r"]["center"][0], abs=1e-3)
    with pytest.raises(protocol.BridgeError, match="only mesh regions"):
        _regions(call, "transform", region="hand.l", move=[0, 0, 0.1])
    _python(call, "bpy.data.objects['Hero_Rig'].data.bones['hand.L'].name = 'paw.L'\n__result__ = True")
    assert _regions(call, "resolve", names=["hand.l"])["regions"][0]["status"] == "missing"


def test_a_mesh_that_another_object_shows_is_not_edited(call, sword):
    _python(call, "bpy.context.scene.collection.objects.link(bpy.data.objects['Sword'].copy())\n__result__ = 1")
    with pytest.raises(protocol.BridgeError, match="shares its mesh"):
        _regions(call, "transform", region="blade", objects=["Sword"], move=[0, 0, 0.1])
