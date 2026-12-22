"""node-generator against a real Blender: group interfaces, checked values, refusals and the built-in house."""

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run
from tests.integration.test_scene_query import _WIPE

# A box whose size, material and jitter come from parameters, plus one socket type the recipe cannot set.
_GROUP = """
for group in list(bpy.data.node_groups):
    bpy.data.node_groups.remove(group)
for material in list(bpy.data.materials):
    bpy.data.materials.remove(material)
group = bpy.data.node_groups.new('Post', 'GeometryNodeTree')

def add(name, kind, direction='INPUT', **values):
    if hasattr(group, 'interface'):
        socket = group.interface.new_socket(name, in_out=direction, socket_type=kind)
    else:
        socket = (group.inputs if direction == 'INPUT' else group.outputs).new(kind, name)
    for key, value in values.items():
        setattr(socket, key, value)
    return socket.identifier

add('Geometry', 'NodeSocketGeometry', 'OUTPUT')
ids = {
    'Height': add('Height', 'NodeSocketFloat', default_value=2.0, min_value=0.5, max_value=4.0),
    'Cuts': add('Cuts', 'NodeSocketInt', default_value=2, min_value=2, max_value=10),
    'Surface': add('Surface', 'NodeSocketMaterial'),
    'Seed': add('Seed', 'NodeSocketInt', default_value=0),
    'Picture': add('Picture', 'NodeSocketImage'),
}
nodes, links = group.nodes, group.links
start, end = nodes.new('NodeGroupInput'), nodes.new('NodeGroupOutput')
size, box = nodes.new('ShaderNodeCombineXYZ'), nodes.new('GeometryNodeMeshCube')
size.inputs[0].default_value = size.inputs[1].default_value = 0.5
links.new(start.outputs['Height'], size.inputs[2])
links.new(size.outputs[0], box.inputs['Size'])
links.new(start.outputs['Cuts'], box.inputs['Vertices X'])
noise, move = nodes.new('FunctionNodeRandomValue'), nodes.new('GeometryNodeSetPosition')
noise.data_type = 'FLOAT_VECTOR'
noise.inputs[0].default_value, noise.inputs[1].default_value = (-0.05, -0.05, 0), (0.05, 0.05, 0)
links.new(start.outputs['Seed'], next(s for s in noise.inputs if s.name == 'Seed'))
links.new(box.outputs['Mesh'], move.inputs['Geometry'])
links.new(noise.outputs[0], move.inputs['Offset'])
paint = nodes.new('GeometryNodeSetMaterial')
links.new(move.outputs[0], paint.inputs['Geometry'])
links.new(start.outputs['Surface'], paint.inputs['Material'])
links.new(paint.outputs[0], end.inputs[0])
bpy.data.materials.new('Oak')
__result__ = ids
"""

_NAMES = """
__result__ = {k: sorted(x.name for x in getattr(bpy.data, k))
              for k in ('objects', 'meshes', 'collections', 'node_groups', 'materials', 'images')}
"""

_SLOTS = {"walls": "Plaster", "roof": "Clay", "trim": "Oak", "glass": "Pane"}


def _gen(call, operation, **arguments):
    return _run(call, "node-generator", operation=operation, **arguments)


@pytest.fixture
def ids(call):
    _python(call, _WIPE)
    return _python(call, _GROUP)


@pytest.fixture
def materials(call):
    _python(call, _WIPE)
    _python(
        call,
        "for n in args['names']:\n    n in bpy.data.materials or bpy.data.materials.new(n)\n__result__ = 1",
        names=[*_SLOTS.values(), "Green"],
    )


# --- groups


def test_an_interface_is_listed_with_stable_ids_ranges_and_what_cannot_be_set(call, ids):
    result = _gen(call, "inspect", group="Post")
    by_name = {item["name"]: item for item in result["parameters"]}
    assert {name: item["id"] for name, item in by_name.items()} == ids
    assert by_name["Height"] == {
        "id": ids["Height"],
        "name": "Height",
        "type": "float",
        "supported": True,
        "default": 2.0,
        "min": 0.5,
        "max": 4.0,
    }
    assert [item["name"] for item in result["unsupported"]] == ["Picture"] and result["blocked"] == []
    assert result["seed_parameter"] == ids["Seed"]
    assert "Post" in _gen(call, "inspect")["groups"]


def test_an_instance_uses_the_values_seed_and_material_and_repeats_exactly(call, ids):
    made = [
        _gen(
            call,
            "instantiate",
            group="Post",
            name=name,
            values={ids["Height"]: 3, "Cuts": 4},
            seed=seed,
            materials={"Surface": "Oak"},
        )
        for name, seed in (("A", 5), ("B", 5), ("C", 6))
    ]
    first = made[0]
    assert first["objects"] == ["A"] and first["collection"] == "A" and first["deterministic"] is True
    assert first["digest"] == made[1]["digest"] != made[2]["digest"]
    assert first["size"][2] == pytest.approx(3, abs=1e-3) and first["vertices"] == 16
    assert first["values"][ids["Height"]] == 3 and first["seed"] == 5
    assert first["materials"] == {ids["Surface"]: "Oak"} and first["open_materials"] == []


def test_applying_keeps_the_geometry_without_a_modifier(call, ids):
    live = _gen(call, "instantiate", group="Post", name="Live", seed=1)
    kept = _gen(call, "instantiate", group="Post", name="Kept", seed=1, apply=True)
    state = _python(call, "o = bpy.data.objects['Kept']\n__result__ = [len(o.modifiers), len(o.data.vertices)]")
    assert state == [0, live["vertices"]] and kept["digest"] == live["digest"]
    assert live["open_materials"] == [ids["Surface"]]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"values": {"Height": 9}}, "must be 0.5 to 4"),
        ({"values": {"Height": "tall"}}, "must be a number"),
        ({"values": {"Cuts": 2.5}}, "whole number"),
        ({"values": {"Width": 1}}, "is not a parameter"),
        ({"values": {"Picture": "x"}}, "unsupported type"),
        ({"materials": {"Surface": "Nope"}}, "no material named"),
        ({"materials": {"Height": "Oak"}}, "not a material"),
        ({"values": {"Seed": 1}, "seed": 2}, "given twice"),
        ({"group": "Missing"}, "No Geometry Nodes group"),
    ],
)
def test_a_refused_value_leaves_nothing_behind(call, ids, arguments, message):
    before = _python(call, _NAMES)
    with pytest.raises(protocol.BridgeError, match=message):
        _gen(call, "instantiate", **{"group": "Post", "name": "Bad", **arguments})
    assert _python(call, _NAMES) == before


def test_a_group_with_a_driver_or_an_external_image_is_not_run(call, ids, tmp_path):
    _python(
        call,
        "g = bpy.data.node_groups['Post']\nn = next(n for n in g.nodes if n.type == 'COMBXYZ')\n"
        "n.inputs[0].driver_add('default_value').driver.expression = '1 + 1'\n__result__ = 1",
    )
    assert any("drivers" in reason for reason in _gen(call, "inspect", group="Post")["blocked"])
    with pytest.raises(protocol.BridgeError, match="drivers"):
        _gen(call, "instantiate", group="Post", name="Bad")
    _python(call, _GROUP)
    _python(
        call,
        "i = bpy.data.images.new('Px', 4, 4)\ni.filepath_raw = args['p']\ni.file_format = 'PNG'\ni.save()\n"
        "bpy.data.images.remove(i)\nn = bpy.data.node_groups['Post'].nodes.new('GeometryNodeImageTexture')\n"
        "n.inputs['Image'].default_value = bpy.data.images.load(args['p'])\n__result__ = 1",
        p=str(tmp_path / "px.png"),
    )
    with pytest.raises(protocol.BridgeError, match="external file"):
        _gen(call, "instantiate", group="Post", name="Bad")


def test_what_can_change_between_builds_is_reported(call, ids):
    _python(call, "bpy.data.node_groups['Post'].nodes.new('GeometryNodeInputSceneTime')\n__result__ = 1")
    result = _gen(call, "instantiate", group="Post", name="Timed")
    assert result["deterministic"] is False and "scene time" in result["nondeterministic"][0]


def test_a_group_is_appended_from_a_file_once_and_inspecting_leaves_no_trace(call, ids, tmp_path):
    path = str(tmp_path / "post.blend")
    _python(
        call,
        "bpy.data.libraries.write(args['p'], {bpy.data.node_groups['Post']})\n"
        "bpy.data.node_groups.remove(bpy.data.node_groups['Post'])\n__result__ = 1",
        p=path,
    )
    before = _python(call, _NAMES)
    assert _gen(call, "inspect", path=path)["groups"] == ["Post"]
    inspected = _gen(call, "inspect", path=path, group="Post")
    assert len(inspected["parameters"]) == 5 and _python(call, _NAMES) == before
    with pytest.raises(protocol.BridgeError, match="Its node groups: Post"):
        _gen(call, "instantiate", path=path, group="Fence", name="Bad")
    with pytest.raises(protocol.BridgeError, match="must be 0.5 to 4"):
        _gen(call, "instantiate", path=path, group="Post", name="Bad", values={"Height": 0})
    assert _python(call, _NAMES) == before
    made = [_gen(call, "instantiate", path=path, group="Post", name=name, seed=2) for name in ("A", "B")]
    assert made[0]["digest"] == made[1]["digest"] and made[0]["source_sha256"] == inspected["source_sha256"]
    assert _python(call, _NAMES)["node_groups"] == ["Post"]


# --- the house


def _bad_pieces(call, name):
    """Closed pieces that are inside out, faces without area, and visible surfaces that coincide."""
    return _python(
        call,
        """
import bmesh
obj = bpy.data.objects[args['name']]
bm = bmesh.new()
bm.from_mesh(obj.data)
seen, inside_out, closed = set(), 0, 0
for face in bm.faces:
    if face in seen:
        continue
    group, stack = [], [face]
    seen.add(face)
    while stack:
        item = stack.pop()
        group.append(item)
        for edge in item.edges:
            for other in edge.link_faces:
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
    if all(len(e.link_faces) == 2 for f in group for e in f.edges):
        closed += 1
        c = group[0].verts[0].co
        volume = sum((f.verts[0].co - c).dot((f.verts[i].co - c).cross(f.verts[i + 1].co - c))
                     for f in group for i in range(1, len(f.verts) - 1))
        inside_out += volume <= 0
flat = sum(f.calc_area() < 1e-9 for f in bm.faces)
# Two surfaces in one place, facing the same way, flicker or render black. Rays that meet both find them.
from mathutils.bvhtree import BVHTree
tree, doubled = BVHTree.FromBMesh(bm), 0
bm.faces.ensure_lookup_table()
for face in bm.faces:
    points = [face.calc_center_median().lerp(v.co, 0.9) for v in face.verts]
    for point in points:
        hits = tree.find_nearest_range(point, 2e-5)
        if any(i != face.index and bm.faces[i].normal.dot(face.normal) > 0.999 for _, _, i, _ in hits):
            # Only what can be seen matters: the way out from the surface must be free.
            if tree.ray_cast(point + face.normal * 1e-3, face.normal)[0] is None:
                doubled += 1
                break
# From anywhere outside and above the ground, a ray must meet the front of a face first: engines cull the backs.
import random
from mathutils import Vector
rng, backs, met = random.Random(1), 0, 0
half = obj.dimensions / 2
for _ in range(20000):
    target = Vector((rng.uniform(-half.x, half.x), rng.uniform(-half.y, half.y), rng.uniform(0.02, 2 * half.z)))
    away = Vector((rng.gauss(0, 1), rng.gauss(0, 1), abs(rng.gauss(0, 0.7)))).normalized()
    _, _, index, _ = tree.ray_cast(target + away * 60, -away)
    if index is not None:
        met += 1
        backs += bm.faces[index].normal.dot(away) < -1e-4
bm.free()
__result__ = [closed, inside_out, flat, len(obj.data.uv_layers), doubled, backs, met > 10000]
""",
        name=name,
    )


@pytest.mark.parametrize("roof", ["gable", "hip", "flat"])
def test_each_house_is_well_formed_and_stands_on_the_ground(call, materials, roof):
    result = _gen(call, "house", name=roof, roof=roof, materials=_SLOTS, width=9, depth=7, floors=2, seed=3)
    closed, inside_out, flat, layers, doubled, backs, enough = _bad_pieces(call, roof)
    assert closed > 100 and inside_out == 0 and flat == 0 and layers == 1 and doubled == 0
    assert backs == 0 and enough
    assert result["materials"] == {**_SLOTS, "door": "Oak"} and result["faces"] < 20000
    low, used = _python(
        call,
        "o = bpy.data.objects[args['n']]\nm = o.data\n"
        "__result__ = [min(v.co.z for v in m.vertices), sorted({m.materials[p.material_index].name for p in m.polygons})]",
        n=roof,
    )
    assert low == pytest.approx(0, abs=1e-5) and used == sorted(_SLOTS.values())


def test_houses_repeat_by_seed_and_grow_by_floor(call, materials):
    def house(name, **arguments):
        return _gen(call, "house", name=name, materials=_SLOTS, **arguments)

    one, same, other = house("One", seed=4), house("Same", seed=4), house("Other", seed=5)
    assert one["digest"] == same["digest"] != other["digest"]
    assert house("Tall", seed=4, floors=4)["size"][2] - one["size"][2] == pytest.approx(5.6, abs=0.01)
    assert house("Blind", windows=0)["faces"] < one["faces"]


def test_the_largest_house_stays_in_budget(call, materials):
    result = _gen(call, "house", name="Hall", materials=_SLOTS, width=30, depth=20, floors=6, pitch=60, windows=12)
    assert result["faces"] < 120000


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"materials": {"walls": "Plaster"}}, "walls, roof, trim and glass"),
        ({"materials": {**_SLOTS, "roof": "Nope"}}, "No material named 'Nope'"),
        ({"materials": _SLOTS, "width": 3, "windows": 12}, "windows fit"),
        ({"materials": _SLOTS, "values": {}}, "does not take 'values'"),
    ],
)
def test_a_refused_house_builds_nothing(call, materials, arguments, message):
    before = _python(call, _NAMES)
    with pytest.raises(protocol.BridgeError, match=message):
        _gen(call, "house", name="Bad", **arguments)
    assert _python(call, _NAMES) == before


def test_replace_takes_only_what_the_recipe_made(call, materials):
    _gen(call, "house", name="Home", materials=_SLOTS)
    with pytest.raises(protocol.BridgeError, match="exists"):
        _gen(call, "house", name="Home", materials=_SLOTS)
    result = _gen(call, "house", name="Home", materials=_SLOTS, floors=1, on_exists="replace")
    assert result["objects"] == ["Home"] and result["collection"] == "Home"
    _python(call, "bpy.data.collections['Home'].objects.link(bpy.data.objects.new('Tree', None))\n__result__ = 1")
    with pytest.raises(protocol.BridgeError, match="holds other objects"):
        _gen(call, "house", name="Home", materials=_SLOTS, on_exists="replace")
    _python(call, "bpy.context.scene.collection.objects.link(bpy.data.objects.new('Mine', None))\n__result__ = 1")
    with pytest.raises(protocol.BridgeError, match="not made by this recipe"):
        _gen(call, "house", name="Mine", materials=_SLOTS, on_exists="replace")
