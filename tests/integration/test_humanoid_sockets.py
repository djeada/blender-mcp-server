"""The humanoid-sockets recipe against a real Blender: where the sockets sit, and that equipment follows them.

Equipment is judged against the socket bone's own pose matrix, read independently of the recipe, over a real walk.
"""

import json
import struct
from pathlib import Path

import pytest

from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run

SOURCE = (Path(__file__).resolve().parents[2] / "examples" / "library" / "humanoid_sockets.py").read_text()

_CLEAN = """
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj)
for action in list(bpy.data.actions):
    bpy.data.actions.remove(action)
for armature in list(bpy.data.armatures):
    bpy.data.armatures.remove(armature)
for mesh in list(bpy.data.meshes):
    bpy.data.meshes.remove(mesh)
scene = bpy.context.scene
scene.render.fps, scene.render.fps_base = 24, 1.0
scene.frame_set(1)
__result__ = True
"""

_ITEM = """
import bmesh
mesh = bpy.data.meshes.new(args['name'])
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=args['size'])
bm.to_mesh(mesh)
bm.free()
item = bpy.data.objects.new(args['name'], mesh)
bpy.context.scene.collection.objects.link(item)
item.scale = args.get('scale', [1, 1, 1])
item.location = args.get('location', [0, 0, 0])
bpy.context.view_layer.update()
__result__ = True
"""

# how far the item is from where the socket, an offset and a rotation say it should be, in every frame asked
_FOLLOW = """
from mathutils import Euler, Matrix
rig = bpy.data.objects[args['rig']]
item = bpy.data.objects[args['item']]
scene = bpy.context.scene
local = Matrix.Translation(args['offset']) @ Euler([math.radians(a) for a in args['rotation']], 'XYZ').to_matrix().to_4x4()
scale = Matrix.Diagonal((*args['scale'], 1.0))
errors, places = {}, {}
for frame in args['frames']:
    scene.frame_set(frame)
    bpy.context.view_layer.update()
    want = rig.matrix_world @ rig.pose.bones[args['bone']].matrix @ local @ scale
    errors[str(frame)] = max(abs(a - b) for ra, rb in zip(item.matrix_world, want) for a, b in zip(ra, rb))
    places[str(frame)] = [round(v, 4) for v in item.matrix_world.translation]
__result__ = {'errors': errors, 'places': places}
"""

_STATE = """
rig = bpy.data.objects['Orc_Rig']
view_layer = bpy.context.view_layer
__result__ = {
    'bones': sorted(b.name for b in rig.data.bones),
    'active': view_layer.objects.active.name if view_layer.objects.active else None,
    'selected': sorted(o.name for o in view_layer.objects if o.select_get()),
    'mode': rig.mode,
    'parents': {o.name: [o.parent.name if o.parent else None, o.parent_type, o.parent_bone] for o in bpy.data.objects},
    'placed': {o.name: [round(v, 5) for row in o.matrix_world for v in row] for o in bpy.data.objects},
}
"""


def _flat(rows):
    return [v for row in rows for v in row]


def _sockets(call, **arguments):
    return _run(call, "humanoid-sockets", armature="Orc_Rig", **arguments)


def _item(call, name="Sword", size=0.1, **more):
    _python(call, _ITEM, name=name, size=size, **more)


def _follow(
    call, bone, offset=(0.0, 0.0, 0.0), rotation=(0.0, 0.0, 0.0), frames=(1, 7, 13), rig="Orc_Rig", item="Sword"
):
    scale = _python(call, f"__result__ = list(bpy.data.objects[{item!r}].matrix_world.to_scale())")
    return _python(
        call,
        "import math\n" + _FOLLOW,
        rig=rig,
        item=item,
        bone=bone,
        offset=list(offset),
        rotation=list(rotation),
        scale=scale,
        frames=list(frames),
    )


@pytest.fixture
def figure(call):
    """The example orc, rigged and keyed with a walk."""
    _python(call, _CLEAN)
    for name in ("humanoid-base-mesh", "humanoid-proportions", "humanoid-joints", "humanoid-rig"):
        _run(call, name, **get_recipe(name).examples[0])
    _run(call, "humanoid-motion", armature="Orc_Rig", motion="walk", cycles=2, gaze=False, replace=True)
    yield
    _python(call, _CLEAN)


# --- adding sockets


def test_add_makes_four_bones_that_deform_nothing_and_follow_the_right_parents(call, figure):
    result = _sockets(call, operation="add")
    assert [s["name"] for s in result["sockets"]] == ["socket_hand.L", "socket_hand.R", "socket_head", "socket_back"]
    assert result["created"] == [s["name"] for s in result["sockets"]] and result["replaced"] == []
    info = _python(
        call,
        """
rig = bpy.data.objects['Orc_Rig']
__result__ = {b.name: [b.parent.name if b.parent else None, b.use_deform, b.use_connect,
                       [[round(v, 5) for v in row] for row in b.matrix_local.to_3x3()],
                       round(b.length, 4)]
              for b in rig.data.bones if b.name.startswith('socket_')}
""",
    )
    assert {name: row[0] for name, row in info.items()} == {
        "socket_hand.L": "hand.L",
        "socket_hand.R": "hand.R",
        "socket_head": "head",
        "socket_back": "chest",
    }
    assert not any(row[1] or row[2] for row in info.values())  # they deform nothing and are not joined to their parent
    identity = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    for name, row in info.items():  # the axes of the rest pose, so an item modelled upright stands upright
        assert _flat(row[3]) == pytest.approx(_flat(identity), abs=1e-5), name
        assert 0.03 < row[4] < 0.06


def test_no_vertex_group_is_made_for_a_socket_and_the_mesh_keeps_its_weights(call, figure):
    before = _python(
        call,
        "m = bpy.data.objects['Orc']; __result__ = [sorted(g.name for g in m.vertex_groups), sum(len(v.groups) for v in m.data.vertices)]",
    )
    _sockets(call, operation="add")
    after = _python(
        call,
        "m = bpy.data.objects['Orc']; __result__ = [sorted(g.name for g in m.vertex_groups), sum(len(v.groups) for v in m.data.vertices)]",
    )
    assert after == before and not any(name.startswith("socket_") for name in after[0])


def test_the_sockets_sit_where_equipment_belongs(call, figure):
    _sockets(call, operation="add")
    got = _python(
        call,
        """
rig = bpy.data.objects['Orc_Rig']
mesh = bpy.data.objects['Orc']
bones = rig.data.bones
def spot(name):
    return list(bones[name].head_local)
hand = {s: [list(bones['hand.' + s].head_local), list(bones['hand.' + s].tail_local)] for s in 'LR'}
head = [list(bones['head'].head_local), list(bones['head'].tail_local)]
chest = [list(bones['chest'].head_local), list(bones['chest'].tail_local)]
back = bones['socket_back'].head_local
rig.data.pose_position = 'REST'
bpy.context.view_layer.update()
found, point, normal, index = mesh.closest_point_on_mesh(mesh.matrix_world.inverted() @ rig.matrix_world @ back)
distance = (mesh.matrix_world @ point - rig.matrix_world @ back).length
rig.data.pose_position = 'POSE'
__result__ = {
    'hand': hand, 'head': head, 'chest': chest,
    'sockets': {n: spot(n) for n in ('socket_hand.L', 'socket_hand.R', 'socket_head', 'socket_back')},
    'back_to_surface': distance,
    'height': max(b.tail_local.z for b in bones),
}
""",
    )
    for side in "LR":
        head, tail = got["hand"][side]
        expected = [h + 0.4 * (t - h) for h, t in zip(head, tail, strict=True)]
        assert got["sockets"][f"socket_hand.{side}"] == pytest.approx(expected, abs=1e-5)  # the palm
    middle = [(a + b) / 2 for a, b in zip(*got["head"], strict=True)]
    assert got["sockets"]["socket_head"] == pytest.approx(middle, abs=1e-5)
    chest_middle = [(a + b) / 2 for a, b in zip(*got["chest"], strict=True)]
    back = got["sockets"]["socket_back"]
    assert back[0] == pytest.approx(chest_middle[0], abs=1e-5) and back[2] == pytest.approx(chest_middle[2], abs=1e-5)
    assert back[1] > chest_middle[1] + 0.05  # behind the chest bone (the figure faces -Y)
    assert got["back_to_surface"] < 0.002  # and on the figure's back, not floating off it
    assert got["height"] > 1.5


def test_a_body_that_is_deeper_puts_the_back_socket_further_back(call, figure):
    first = _sockets(call, operation="add", sockets=["back"])["sockets"][0]["position"]
    _python(
        call,
        """
rig = bpy.data.objects['Orc_Rig']
mesh = bpy.data.objects['Orc']
chest = rig.data.bones['chest']
z = (chest.head_local.z + chest.tail_local.z) / 2
for v in mesh.data.vertices:
    if abs(v.co.z - z) < 0.12 and v.co.y > 0.0:
        v.co.y += 0.08
mesh.data.update()
__result__ = True
""",
    )
    again = _sockets(call, operation="add", sockets=["back"], on_exists="replace")["sockets"][0]["position"]
    assert again[1] == pytest.approx(first[1] + 0.08, abs=0.01) and again[0] == first[0] and again[2] == first[2]


def test_a_pack_already_bound_to_the_figure_is_where_the_back_socket_goes(call, figure):
    bare = _sockets(call, operation="add", sockets=["back"])["sockets"][0]["position"]
    _python(
        call,
        """
import bmesh
rig = bpy.data.objects['Orc_Rig']
mesh = bpy.data.meshes.new('Pack')
bm = bmesh.new()
bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=0.4)
bmesh.ops.rotate(bm, verts=bm.verts, cent=(0, 0, 0), matrix=__import__('mathutils').Matrix.Rotation(math.radians(90), 3, 'X'))
bmesh.ops.translate(bm, verts=bm.verts, vec=(0, args['y'], args['z']))
bm.to_mesh(mesh)
bm.free()
pack = bpy.data.objects.new('Pack', mesh)
bpy.context.scene.collection.objects.link(pack)
pack.modifiers.new('Armature', 'ARMATURE').object = rig
__result__ = True
""",
        y=bare[1] + 0.12,
        z=bare[2],
    )
    on_pack = _sockets(call, operation="add", sockets=["back"], on_exists="replace")["sockets"][0]["position"]
    assert on_pack[1] == pytest.approx(bare[1] + 0.12, abs=0.002)  # the outermost surface, not the body under it


def test_the_two_hands_mirror_and_the_centre_sockets_are_on_the_centre_line(call, figure):
    sockets = {s["name"]: s["position"] for s in _sockets(call, operation="add")["sockets"]}
    left, right = sockets["socket_hand.L"], sockets["socket_hand.R"]
    assert left[0] == pytest.approx(-right[0], abs=1e-5) and left[1:] == pytest.approx(right[1:], abs=1e-5)
    assert left[0] > 0.1  # .L is on the +X side, as in the rest of the rig
    assert abs(sockets["socket_head"][0]) < 0.01 and abs(sockets["socket_back"][0]) < 0.01


def test_without_a_mesh_the_back_socket_uses_a_body_depth_and_says_so(call, figure):
    _python(call, "bpy.data.objects['Orc'].modifiers.clear(); __result__ = True")
    result = _sockets(call, operation="add", sockets=["back"])
    assert any("no bound mesh" in note for note in result["notes"])
    height = _python(
        call, "rig = bpy.data.objects['Orc_Rig']; __result__ = max(b.tail_local.z for b in rig.data.bones)"
    )
    chest = _python(
        call, "b = bpy.data.objects['Orc_Rig'].data.bones['chest']; __result__ = (b.head_local.y + b.tail_local.y) / 2"
    )
    assert result["sockets"][0]["position"][1] == pytest.approx(chest + 0.05 * height, abs=0.01)


def test_only_the_asked_sockets_are_made_and_the_rest_can_follow_later(call, figure):
    first = _sockets(call, operation="add", sockets=["head"])
    assert [s["name"] for s in first["sockets"]] == ["socket_head"]
    second = _sockets(call, operation="add", sockets=["hand.R", "back"])
    assert second["created"] == ["socket_hand.R", "socket_back"]
    names = [s["name"] for s in _sockets(call, operation="list")["sockets"]]
    assert sorted(names) == ["socket_back", "socket_hand.R", "socket_head"]


def test_adding_leaves_the_selection_the_active_object_and_the_mode_as_they_were(call, figure):
    _python(
        call,
        """
view_layer = bpy.context.view_layer
for o in view_layer.objects:
    o.select_set(False)
bpy.data.objects['Orc'].select_set(True)
view_layer.objects.active = bpy.data.objects['Orc']
__result__ = True
""",
    )
    before = _python(call, _STATE)
    _sockets(call, operation="add")
    after = _python(call, _STATE)
    assert {k: after[k] for k in ("active", "selected", "mode", "parents", "placed")} == {
        k: before[k] for k in ("active", "selected", "mode", "parents", "placed")
    }
    assert after["bones"] != before["bones"] and after["mode"] == "OBJECT"


# --- listing


def test_list_shows_each_socket_with_its_world_position_and_what_it_holds(call, figure):
    _sockets(call, operation="add")
    assert _sockets(call, operation="list")["count"] == 4
    _item(call)
    _sockets(call, operation="equip", item="Sword", socket="hand.R")
    listed = {s["name"]: s for s in _sockets(call, operation="list")["sockets"]}
    assert listed["socket_hand.R"]["items"] == ["Sword"] and listed["socket_hand.L"]["items"] == []
    assert listed["socket_hand.R"]["parent"] == "hand.R"
    assert listed["socket_head"]["world_position"][2] > listed["socket_hand.R"]["world_position"][2]
    expected = _python(
        call,
        "rig = bpy.data.objects['Orc_Rig']; __result__ = [round(v, 5) for v in (rig.matrix_world @ rig.pose.bones['socket_hand.R'].matrix).translation]",
    )
    assert listed["socket_hand.R"]["world_position"] == pytest.approx(expected, abs=1e-5)


def test_listing_a_rig_with_no_sockets_is_empty_not_an_error(call, figure):
    assert _sockets(call, operation="list")["sockets"] == []


# --- equipment


def test_equipment_follows_its_socket_through_a_walk_with_an_offset_and_a_turn(call, figure):
    _sockets(call, operation="add")
    _item(call, scale=[1, 1, 4])
    result = _sockets(
        call, operation="equip", item="Sword", socket="hand.R", offset=[0.02, -0.03, 0.05], rotation=[0, 90, 25]
    )
    assert result["socket"] == "socket_hand.R" and result["offset"] == [0.02, -0.03, 0.05]
    seen = _follow(call, "socket_hand.R", (0.02, -0.03, 0.05), (0, 90, 25), frames=(1, 4, 7, 10, 13, 19, 25))
    assert max(seen["errors"].values()) < 1e-4, seen
    assert len({tuple(p) for p in seen["places"].values()}) == 7  # and the hand does move
    assert _python(call, "__result__ = list(bpy.data.objects['Sword'].matrix_world.to_scale())") == pytest.approx(
        [1, 1, 4], abs=1e-5
    )


def test_equipment_on_the_head_and_the_back_follows_too(call, figure):
    _sockets(call, operation="add")
    _item(call, name="Hat")
    _item(call, name="Pack", size=0.3)
    _sockets(call, operation="equip", item="Hat", socket="socket_head", offset=[0, 0, 0.12])
    _sockets(call, operation="equip", item="Pack", socket="back")
    assert max(_follow(call, "socket_head", (0, 0, 0.12), item="Hat")["errors"].values()) < 1e-4
    assert max(_follow(call, "socket_back", item="Pack")["errors"].values()) < 1e-4


def test_an_item_equipped_while_the_rig_is_posed_keeps_that_place_on_the_socket_in_every_other_pose(call, figure):
    _sockets(call, operation="add")
    _item(call)
    _python(call, "bpy.context.scene.frame_set(13); bpy.context.view_layer.update(); __result__ = True")
    placed = _sockets(call, operation="equip", item="Sword", socket="hand.L", offset=[0.0, 0.0, 0.1])["position"]
    expected = _python(
        call,
        "rig = bpy.data.objects['Orc_Rig']; sock = rig.matrix_world @ rig.pose.bones['socket_hand.L'].matrix; __result__ = [round(v, 5) for v in (sock @ __import__('mathutils').Vector((0, 0, 0.1))).to_3d()]",
    )
    assert placed == pytest.approx(expected, abs=1e-4)
    assert max(_follow(call, "socket_hand.L", (0, 0, 0.1), frames=(1, 13, 25, 7))["errors"].values()) < 1e-4


def test_an_item_that_is_already_somewhere_is_moved_only_when_asked(call, figure):
    _sockets(call, operation="add")
    _item(call)
    _item(call, name="Holder")
    _python(call, "bpy.data.objects['Sword'].parent = bpy.data.objects['Holder']; __result__ = True")
    state = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match="already parented to 'Holder'; pass replace"):
        _sockets(call, operation="equip", item="Sword", socket="hand.R")
    assert _python(call, _STATE) == state
    _sockets(call, operation="equip", item="Sword", socket="hand.R", replace=True)
    assert _python(
        call, "o = bpy.data.objects['Sword']; __result__ = [o.parent.name, o.parent_type, o.parent_bone]"
    ) == [
        "Orc_Rig",
        "BONE",
        "socket_hand.R",
    ]
    assert max(_follow(call, "socket_hand.R")["errors"].values()) < 1e-4


def test_equipping_a_second_item_on_the_same_socket_and_moving_an_item_between_sockets(call, figure):
    _sockets(call, operation="add")
    _item(call)
    _item(call, name="Shield", size=0.2)
    _sockets(call, operation="equip", item="Sword", socket="hand.R")
    _sockets(call, operation="equip", item="Shield", socket="hand.R", offset=[0.1, 0, 0])
    assert sorted(
        next(s for s in _sockets(call, operation="list")["sockets"] if s["name"] == "socket_hand.R")["items"]
    ) == [
        "Shield",
        "Sword",
    ]
    _sockets(call, operation="equip", item="Sword", socket="hand.L", replace=True)
    assert max(_follow(call, "socket_hand.L")["errors"].values()) < 1e-4
    assert max(_follow(call, "socket_hand.R", (0.1, 0, 0), item="Shield")["errors"].values()) < 1e-4


def test_release_leaves_the_item_where_it_stands_and_it_stops_following(call, figure):
    _sockets(call, operation="add")
    _item(call, scale=[1, 2, 3])
    _python(call, "bpy.context.scene.frame_set(7); bpy.context.view_layer.update(); __result__ = True")
    _sockets(call, operation="equip", item="Sword", socket="hand.R", offset=[0, 0, 0.05], rotation=[10, 20, 30])
    before = _python(
        call, "o = bpy.data.objects['Sword']; __result__ = [[round(v, 4) for v in row] for row in o.matrix_world]"
    )
    result = _sockets(call, operation="release", item="Sword")
    assert result["socket"] == "socket_hand.R"
    after = _python(
        call,
        "o = bpy.data.objects['Sword']; __result__ = [[[round(v, 4) for v in row] for row in o.matrix_world], o.parent, o.parent_type, o.parent_bone]",
    )
    assert _flat(after[0]) == pytest.approx(_flat(before), abs=1e-4) and after[1:] == [None, "OBJECT", ""]
    _python(call, "bpy.context.scene.frame_set(19); bpy.context.view_layer.update(); __result__ = True")
    moved = _python(
        call, "o = bpy.data.objects['Sword']; __result__ = [[round(v, 4) for v in row] for row in o.matrix_world]"
    )
    assert _flat(moved) == pytest.approx(_flat(before), abs=1e-4)


# --- refusals


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"operation": "equip", "item": "Ghost", "socket": "hand.R"}, "No object named 'Ghost'"),
        ({"operation": "equip", "item": "Sword", "socket": "knee"}, "has no socket 'knee'"),
        ({"operation": "equip", "item": "Orc_Rig", "socket": "hand.R"}, "cannot be attached to its own socket"),
        ({"operation": "release", "item": "Sword"}, "is not attached to a socket"),
        ({"operation": "add"}, "already has"),
        ({"operation": "list", "armature": "Orc"}, "No armature object named 'Orc'"),
        ({"operation": "list", "armature": "Nobody"}, "No armature object named 'Nobody'"),
    ],
)
def test_a_refused_request_changes_nothing(call, figure, arguments, message):
    _sockets(call, operation="add")
    _item(call)
    state = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match=message):
        _run(call, "humanoid-sockets", **{"armature": "Orc_Rig", **arguments})
    assert _python(call, _STATE) == state


def test_a_rig_that_carries_the_item_cannot_be_its_owner(call, figure):
    _sockets(call, operation="add")
    _item(call)
    _python(call, "bpy.data.objects['Orc_Rig'].parent = bpy.data.objects['Sword']; __result__ = True")
    with pytest.raises(protocol.BridgeError, match="carries it|or carries it"):
        _sockets(call, operation="equip", item="Sword", socket="hand.R")


def test_equip_without_sockets_says_how_to_add_them(call, figure):
    _item(call)
    with pytest.raises(
        protocol.BridgeError, match="has no socket 'hand.R' \\(it has: none\\). Add it with operation add"
    ):
        _sockets(call, operation="equip", item="Sword", socket="hand.R")


def test_rebuilding_sockets_keeps_equipment_safe_by_refusing_while_one_is_held(call, figure):
    _sockets(call, operation="add")
    _item(call)
    _sockets(call, operation="equip", item="Sword", socket="hand.R")
    state = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match="socket_hand.R holds Sword: release it first"):
        _sockets(call, operation="add", on_exists="replace")
    assert _python(call, _STATE) == state
    _sockets(call, operation="release", item="Sword")
    again = _sockets(call, operation="add", on_exists="replace")
    assert again["created"] == [] and len(again["replaced"]) == 4


def test_rebuilding_gives_the_same_sockets(call, figure):
    first = _sockets(call, operation="add")["sockets"]
    again = _sockets(call, operation="add", on_exists="replace")["sockets"]
    assert again == first


def test_a_rig_without_the_humanoid_bones_is_refused_in_words(call, figure):
    _python(
        call,
        """
data = bpy.data.armatures.new('Plain')
rig = bpy.data.objects.new('Plain', data)
bpy.context.scene.collection.objects.link(rig)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode='EDIT')
bone = data.edit_bones.new('only')
bone.head, bone.tail = (0, 0, 0), (0, 0, 1)
bpy.ops.object.mode_set(mode='OBJECT')
__result__ = True
""",
    )
    with pytest.raises(protocol.BridgeError, match="has no bone 'hand.L': sockets need humanoid-rig's bone names"):
        _run(call, "humanoid-sockets", armature="Plain", operation="add")


@pytest.mark.parametrize(
    "arguments",
    [
        {"sockets": ["hand.X"]},
        {"sockets": []},
        {"sockets": ["head", "head"]},
        {"operation": "equip", "item": "a", "socket": "head", "offset": [0, 0]},
        {"operation": "equip", "item": "a", "socket": "head", "rotation": [0, 0, "x"]},
        {"operation": "equip", "item": "a", "socket": "head", "offset": [0, 0, 99]},
        {"operation": "weld"},
        {"colour": "red"},
    ],
)
def test_arguments_the_schema_does_not_allow_are_rejected_before_anything_runs(call, figure, arguments):
    state = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError) as error:
        _sockets(call, **arguments)
    assert error.value.code == "invalid_arguments"
    assert _python(call, _STATE) == state


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"operation": "equip", "socket": "head"}, "'item' is required to equip"),
        ({"operation": "equip", "item": "Sword"}, "'socket' is required to equip"),
        ({"operation": "release"}, "'item' is required to release"),
        ({"offset": [0, 0, "far"]}, "'offset' must be three numbers"),
        ({"offset": [0, 0]}, "'offset' must be three numbers"),
        ({"rotation": [0, 0, True]}, "'rotation' must be three numbers"),
        ({"offset": [0, 0, 99]}, "'offset' must be three numbers, each at most 10 in size"),
        ({"sockets": ["hand.L", "hand.L"]}, "'sockets' must be a list of different places"),
    ],
)
def test_the_script_checks_its_own_arguments_too(call, figure, arguments, message):
    refused = _python(call, SOURCE, armature="Orc_Rig", **arguments)
    assert message in refused["recipe_error"]


# --- one skeleton, several bodies


def test_one_clip_and_one_set_of_sockets_serve_two_different_bodies(call, figure, tmp_path):
    _run(call, "humanoid-base-mesh", name="Elf", preset="slender", height=1.5, location=[3, 0, 0])
    _run(call, "humanoid-rig", object="Elf")
    clip = _python(call, "__result__ = bpy.data.objects['Orc_Rig'].animation_data.action.name")
    path = str(tmp_path / "walk.json")
    _run(call, "animation-clips", operation="export", clip=clip, armature="Orc_Rig", path=path)
    _run(call, "animation-clips", operation="import", path=path, clip="Elf_Walk", armature="Elf_Rig")
    for rig in ("Orc_Rig", "Elf_Rig"):
        _run(call, "humanoid-sockets", armature=rig, operation="add")
    heights = {
        rig: {
            s["name"]: s["position"][2]
            for s in _run(call, "humanoid-sockets", armature=rig, operation="list")["sockets"]
        }
        for rig in ("Orc_Rig", "Elf_Rig")
    }
    assert heights["Elf_Rig"]["socket_head"] < heights["Orc_Rig"]["socket_head"] - 0.2  # a shorter body: a lower head
    assert heights["Elf_Rig"]["socket_back"] < heights["Orc_Rig"]["socket_back"]
    _item(call, name="OrcSword")
    _item(call, name="ElfSword")
    _run(call, "humanoid-sockets", armature="Orc_Rig", operation="equip", item="OrcSword", socket="hand.R")
    _run(call, "humanoid-sockets", armature="Elf_Rig", operation="equip", item="ElfSword", socket="hand.R")
    orc = _follow(call, "socket_hand.R", item="OrcSword", rig="Orc_Rig", frames=(1, 7, 13, 25))
    elf = _follow(call, "socket_hand.R", item="ElfSword", rig="Elf_Rig", frames=(1, 7, 13, 25))
    assert max(orc["errors"].values()) < 1e-4 and max(elf["errors"].values()) < 1e-4
    # the same clip drives both: the same bone turns at the same frame, and each sword goes where its own hand goes
    turns = _python(
        call,
        """
scene = bpy.context.scene
out = {}
for frame in (1, 7, 13):
    scene.frame_set(frame)
    bpy.context.view_layer.update()
    out[str(frame)] = [
        [round(v, 5) for v in bpy.data.objects[rig].pose.bones['thigh.L'].rotation_quaternion] for rig in ('Orc_Rig', 'Elf_Rig')
    ]
__result__ = out
""",
    )
    for pair in turns.values():
        assert pair[0] == pytest.approx(pair[1], abs=1e-5)
    assert orc["places"]["7"] != elf["places"]["7"]
    # a clip does not scale for the body it lands on: the shorter figure takes shorter steps, so at the speed that plants
    # the tall one's feet the short one's slide, and animation-check says so
    tall = _run(call, "animation-check", armature="Orc_Rig", checks=["feet"])["feet"]
    short = _run(call, "animation-check", armature="Elf_Rig", checks=["feet"])["feet"]
    assert short["suggested_travel_speed"] < 0.95 * tall["suggested_travel_speed"]
    carried = _run(
        call,
        "animation-check",
        armature="Elf_Rig",
        checks=["feet"],
        travel_speed=tall["suggested_travel_speed"],
    )
    assert carried["ok"] is False and carried["feet"]["worst_slide"] > carried["feet"]["limit"]


# --- a game engine sees sockets as nodes of the skeleton


def _glb_nodes(path):
    data = Path(path).read_bytes()
    length, kind = struct.unpack_from("<II", data, 12)
    assert kind == 0x4E4F534A  # JSON
    return json.loads(data[20 : 20 + length])


def test_the_sockets_and_the_equipment_survive_a_gltf_export(call, figure, tmp_path):
    _sockets(call, operation="add")
    _item(call)
    _sockets(call, operation="equip", item="Sword", socket="hand.R")
    path = str(tmp_path / "hero.glb")
    done = _python(
        call,
        """
try:
    bpy.ops.export_scene.gltf(filepath=args['path'], export_format='GLB')
    __result__ = 'ok'
except Exception as error:
    __result__ = str(error)
""",
        path=path,
    )
    assert done == "ok"
    document = _glb_nodes(path)
    nodes = document["nodes"]
    names = [node.get("name") for node in nodes]
    for socket in ("socket_hand.L", "socket_hand.R", "socket_head", "socket_back"):
        assert socket in names, names
    hand = nodes[names.index("socket_hand.R")]
    carried = {names[child] for child in hand.get("children", [])}
    assert "Sword" in carried, (carried, hand)
