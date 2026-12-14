"""Imports, render settings, fog, city recipes and rigs against a real Blender.

BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import pytest

from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures

_WIPE = """
for kind in ('objects', 'collections', 'meshes', 'materials', 'lights', 'cameras', 'armatures', 'images', 'worlds'):
    data = getattr(bpy.data, kind)
    for item in list(data):
        data.remove(item)
"""
_COUNTS = "__result__ = [len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.materials), len(bpy.data.images)]"
_BOX = """
def box(name, size, at):
    x, y, z = (v / 2 for v in size)
    verts = [(sx * x, sy * y, sz * z) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
    faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = at
    bpy.context.scene.collection.objects.link(obj)
    return obj
"""


def _python(call, code, **args):
    result = call("python_exec", code=code, args=args)
    assert result["error"] is None, (result["error"], result["stderr"])
    return result["result"]


def _run(call, recipe, **arguments):
    from jsonschema import validate

    result = call("recipe_run", recipe=recipe, arguments=arguments)
    validate(result, get_recipe(recipe).output_schema)
    return result


@pytest.fixture
def empty(call):
    _python(call, _WIPE)


def test_every_format_imports_without_touching_the_world_or_timeline(call, bridge, empty):
    folder = bridge["tmp"]
    _python(
        call,
        _BOX
        + """
folder = args['folder']
crate = box('Crate', (1, 1, 1), (0, 0, 0.5))
crate.data.materials.append(bpy.data.materials.new('Paint'))
world = bpy.data.worlds.new('Keep')
bpy.context.scene.world = world
bpy.ops.export_scene.gltf(filepath=folder + '/crate.glb')
bpy.ops.export_scene.fbx(filepath=folder + '/crate.fbx')
bpy.ops.wm.obj_export(filepath=folder + '/crate.obj')
bpy.ops.wm.usd_export(filepath=folder + '/crate.usdc')
bpy.data.libraries.write(folder + '/lib.blend', {crate})
bpy.data.objects.remove(crate)
bpy.context.scene.frame_end = 77
""",
        folder=str(folder),
    )
    for name in ("crate.glb", "crate.fbx", "crate.obj", "crate.usdc"):
        added = call("import_file", filepath=str(folder / name), collection=f"in_{name[-3:]}", location=[3, 0, 0])
        assert added["types"]["MESH"] == 1, (name, added)
        assert added["bounds"]["size"] == pytest.approx([1, 1, 1], abs=0.01), name
        assert added["bounds"]["min"][0] == pytest.approx(2.5, abs=0.01), name
    assert _python(call, "__result__ = [bpy.context.scene.world.name, bpy.context.scene.frame_end]") == ["Keep", 77]

    library = str(folder / "lib.blend")
    with pytest.raises(protocol.BridgeError, match="needs 'names'.*Crate"):
        call("import_file", filepath=library)
    appended = call("import_file", filepath=library, names=["Crate"], scale=2.0)
    assert appended["bounds"]["size"] == pytest.approx([2, 2, 2], abs=0.01)

    before = _python(call, _COUNTS)
    (folder / "broken.glb").write_bytes(b"not a model")
    for path, names in ((library, ["Nothing"]), (str(folder / "broken.glb"), None), (str(folder / "no.obj"), None)):
        with pytest.raises(protocol.BridgeError):
            call("import_file", filepath=path, names=names)
    assert _python(call, _COUNTS) == before


def test_render_quality_and_depth_of_field(call, bridge, empty):
    camera = call("camera_create", name="Q", location=[0, -5, 1], look_at=[0, 0, 0], f_stop=2.0, focus_distance=5)
    assert camera["depth_of_field"] == {"f_stop": 2.0, "focus_distance": 5.0}
    assert call("camera_update", name="Q", depth_of_field=False)["depth_of_field"] is None
    with pytest.raises(protocol.BridgeError, match="depth of field"):
        call("camera_update", name="Q", depth_of_field=False, f_stop=1.4)
    with pytest.raises(protocol.BridgeError, match="focus_object"):
        call("camera_create", name="Half", focus_object="Nothing")
    assert _python(call, "__result__ = 'Half' in bpy.data.objects") is False
    call("camera_update", name="Q", set_active=True)
    path = str(bridge["tmp"] / "quality.png")
    done = call(
        "render_still",
        output_path=path,
        engine="CYCLES",
        resolution_x=32,
        resolution_y=18,
        samples=2,
        denoise=False,
        device="cpu",
    )
    assert (done["samples"], done["denoise"], done["device"]) == (2, False, "CPU")
    with pytest.raises(protocol.BridgeError, match="apply to Cycles"):
        call("render_still", output_path=path, engine="WORKBENCH", denoise=True)
    with pytest.raises(protocol.BridgeError, match="samples"):
        call("render_still", output_path=path, engine="WORKBENCH", samples=4)
    assert _python(call, "__result__ = bpy.context.scene.render.engine") == "CYCLES"  # refused before changing


def test_fog_is_reported_and_a_world_volume_survives_world_edits(call, empty):
    _run(call, "fog-volume", name="Mist", size=[10, 12, 4], density=0.02)
    call("world_set", mode="color", color=[0.1, 0.1, 0.1])
    call(
        "shader_graph_edit",
        world=True,
        operations=[
            {"op": "add_node", "id": "Haze", "type": "ShaderNodeVolumePrincipled", "inputs": {"Density": 0.01}},
            {"op": "connect", "from": "Haze", "from_socket": "Volume", "to": "World Output", "to_socket": "Volume"},
        ],
    )
    call("world_set", color=[0.2, 0.2, 0.2])  # not a conflict, and the volume stays
    report = call("lighting_inspect")
    assert report["atmosphere"]["world_volume"] == ["ShaderNodeVolumePrincipled"]
    volume = report["atmosphere"]["volumes"][0]
    assert (volume["object"], volume["density_is_linked"], volume["size"]) == ("Mist", True, [10, 12, 4])
    with pytest.raises(protocol.BridgeError, match="already exists"):
        _run(call, "fog-volume", name="Mist")


def test_city_recipes_line_a_street_with_buildings_facing_it(call, empty):
    street = _run(call, "street-block", length=30, crosswalk_at=0, seed=2)
    assert len(street["lamps"]) == 2
    for line in street["building_lines"]:
        row = _run(
            call,
            "building",
            name=f"Row_{line['side']}",
            row_length=30,
            location=[line["x"], 0, 0],
            rotation_z=line["rotation_z"],
            seed=5,
        )
        assert sum(item["width"] for item in row["buildings"]) == pytest.approx(30, abs=0.01)
        assert 0 < row["lit_windows"] < row["windows"]
    extent = _python(
        call,
        """
from mathutils import Vector
bpy.context.view_layer.update()
def xs(prefix):
    return [(o.matrix_world @ Vector(c)).x for o in bpy.data.objects if o.name.startswith(prefix) for c in o.bound_box]
__result__ = [max(xs('Row_left')), min(xs('Row_right')), sum(o.type == 'LIGHT' for o in bpy.data.objects)]
""",
    )
    # Only signs, awnings and sills reach out over the building line, never into the road.
    assert -7.5 < extent[0] < -6.0 and 6.0 < extent[1] < 7.5 and extent[2] == 2
    copies = _run(call, "place-instances", source="Street_lamp_00", points=[[0, 0, 0], [0, 20, 0]], spacing=5)
    assert copies["count"] == 5
    grid = _run(call, "place-instances", source="Row_left", mode="grid", columns=2, rows=2, name="Blocks")
    assert (grid["source_type"], grid["count"]) == ("collection", 4)
    with pytest.raises(protocol.BridgeError, match="already exists"):
        _run(call, "street-block")


def test_wheels_stay_put_then_roll_and_steer(call, empty):
    _python(
        call,
        _BOX
        + """
box('Body', (1.8, 4, 0.8), (0, 0, 0.8))
for name, x, y in (('FL', 0.95, -1.3), ('FR', -0.95, -1.3), ('RL', 0.95, 1.3), ('RR', -0.95, 1.3)):
    box(name, (0.25, 0.8, 0.8), (x, y, 0.4))
bpy.context.view_layer.update()
bpy.data.objects['RL'].parent = bpy.data.objects['Body']
bpy.data.objects['RL'].matrix_parent_inverse = bpy.data.objects['Body'].matrix_world.inverted()
""",
    )
    _run(call, "wheel-rig", body="Body", wheels=["FL", "FR", "RL", "RR"], steering=["FL", "FR"])
    places = """
bpy.context.view_layer.update()
__result__ = {n: list(bpy.data.objects[n].matrix_world.translation) for n in ('Body', 'FL', 'RL')}
"""
    at_rest = _python(call, places)
    assert at_rest["FL"] == pytest.approx([0.95, -1.3, 0.4], abs=1e-5)
    assert at_rest["RL"] == pytest.approx([0.95, 1.3, 0.4], abs=1e-5)
    driven = _python(
        call,
        """
import math
control = bpy.data.objects['Body_Drive']
control.location.y -= math.pi * 0.4
control['steer'] = 20.0
control.update_tag()
bpy.context.view_layer.update()
hub = bpy.data.objects['FL_hub'].evaluated_get(bpy.context.evaluated_depsgraph_get())
drivers = bpy.data.objects['FL_hub'].animation_data.drivers
__result__ = [list(hub.rotation_euler), all(d.driver.is_simple_expression for d in drivers)]
""",
    )
    assert driven[0] == pytest.approx([3.14159, 0, 0.34907], abs=1e-3) and driven[1]


def test_armature_rig_binds_any_mesh_and_rigid_parts_follow_one_bone(call, empty):
    _python(
        call,
        _BOX
        + """
import bmesh
arm = box('Arm', (0.2, 0.2, 1), (0, 0, 0.5))
bm = bmesh.new()
bm.from_mesh(arm.data)
top = arm.data.copy()
for vertex in top.vertices:
    vertex.co.z += 1.1
bm.from_mesh(top)
bm.to_mesh(arm.data)
bm.free()
""",
    )
    bones = [
        {"name": "lower", "head": [0, 0, 0], "tail": [0, 0, 1]},
        {"name": "upper", "head": [0, 0, 1], "tail": [0, 0, 2], "parent": "lower"},
    ]
    with pytest.raises(protocol.BridgeError, match="listed before"):
        _run(call, "armature-rig", object="Arm", bones=bones[::-1])
    rig = _run(call, "armature-rig", object="Arm", bones=bones, weights="rigid", ik=[{"bone": "upper", "length": 2}])
    assert (rig["weights"], rig["unweighted_vertices"], rig["control_bones"]) == ("rigid", 0, ["upper_ik"])
    weights = _python(
        call,
        """
obj = bpy.data.objects['Arm']
__result__ = sorted({(obj.vertex_groups[g.group].name, round(g.weight, 3), v.co.z > 0.52)
                     for v in obj.data.vertices for g in v.groups if g.weight > 0})
""",
    )
    assert weights == [["lower", 1.0, False], ["upper", 1.0, True]]
    with pytest.raises(protocol.BridgeError, match="already has a parent"):
        _run(call, "armature-rig", object="Arm", bones=bones)


def test_curling_one_finger_leaves_the_others_still(call, empty):
    _run(call, "humanoid-base-mesh", name="Hand", body="anatomical", detail="medium")
    rig = _run(call, "humanoid-rig", object="Hand", fingers=True, ik=True)
    assert {"index_01.L", "pinky_02.R"} <= set(rig["bones"])
    moved = _python(
        call,
        """
import math
rig, mesh = bpy.data.objects['Hand_Rig'], bpy.data.objects['Hand']
def coords():
    bpy.context.view_layer.update()
    evaluated = mesh.evaluated_get(bpy.context.evaluated_depsgraph_get())
    data = evaluated.to_mesh()
    points = [v.co.copy() for v in data.vertices]
    evaluated.to_mesh_clear()
    return points
rest = coords()
for name in ('index_01.L', 'index_02.L'):
    bone = rig.pose.bones[name]
    bone.rotation_mode = 'XYZ'
    bone.rotation_euler = (math.radians(60), 0, 0)
posed = coords()
names = {g.index: g.name for g in mesh.vertex_groups if g.name in rig.data.bones}
counts = {}
for index, vertex in enumerate(mesh.data.vertices):
    if (posed[index] - rest[index]).length > 0.004:
        top = names[max((g for g in vertex.groups if g.group in names), key=lambda g: g.weight).group]
        counts[top] = counts.get(top, 0) + 1
__result__ = counts
""",
    )
    assert moved["index_02.L"] > 20
    assert not [name for name in moved if name.startswith(("middle", "ring", "pinky")) or name.endswith(".R")]
    _run(call, "humanoid-base-mesh", name="Mitten")
    with pytest.raises(protocol.BridgeError, match="finger landmarks"):
        _run(call, "humanoid-rig", object="Mitten", fingers=True)


def test_joints_carry_the_fingers_and_failed_bone_heat_falls_back(call, empty):
    _run(call, "humanoid-base-mesh", name="Moved", body="anatomical")
    marks = "__result__ = {k: list(bpy.data.objects['Moved']['humanoid_landmarks'][k]) for k in args['keys']}"
    keys = ["elbow.L", "wrist.L", "index_tip.L"]
    before = _python(call, marks, keys=keys)
    elbow = [before["elbow.L"][0] + 0.05, before["elbow.L"][1], before["elbow.L"][2] + 0.05]
    _run(call, "humanoid-joints", object="Moved", joints={"elbow": elbow})
    after = _python(call, marks, keys=keys)
    assert after["index_tip.L"] != pytest.approx(before["index_tip.L"], abs=0.01)
    _run(call, "humanoid-rig", object="Moved", fingers=True)
    _run(call, "rig-inspect", object="Moved")
    # Bone heat finds no solution for a microscopic mesh; the recipe must still weight it and say how.
    _python(
        call,
        _BOX + "box('Speck', (0.00002, 0.00002, 0.00002), (0, 0, 1))\nbpy.context.view_layer.update()",
    )
    bones = [
        {"name": "low", "head": [0, 0, 0], "tail": [0, 0, 1]},
        {"name": "high", "head": [0, 0, 1], "tail": [0, 0, 2], "parent": "low"},
    ]
    rig = _run(call, "armature-rig", object="Speck", bones=bones)
    assert (rig["weights"], rig["unweighted_vertices"]) == ("distance", 0), rig
    assert "Bone heat" in rig["notes"][0]
