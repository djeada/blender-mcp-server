"""blender_scene_query against a real Blender: heights, projection, clearance and bounds.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import math

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python

_WIPE = """
for kind in ('objects', 'collections', 'meshes', 'materials', 'lights', 'cameras', 'images', 'worlds'):
    data = getattr(bpy.data, kind)
    for item in list(data):
        data.remove(item)
"""

_SCENE = """
import math
from mathutils import Vector

def make(name, vertices, faces, location=(0, 0, 0)):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)
    return obj

def grid(name, half, cuts, height, location=(0, 0, 0)):
    # Counter-clockwise seen from above, so the faces point up.
    step = 2 * half / cuts
    vertices = [(-half + i * step, -half + j * step, height(-half + i * step, -half + j * step))
                for j in range(cuts + 1) for i in range(cuts + 1)]
    faces = [(j * (cuts + 1) + i, j * (cuts + 1) + i + 1, (j + 1) * (cuts + 1) + i + 1, (j + 1) * (cuts + 1) + i)
             for j in range(cuts) for i in range(cuts)]
    return make(name, vertices, faces, location)

def cube(name, location, size=2.0):
    h = size / 2
    vertices = [(x * h, y * h, z * h) for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)]
    faces = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    return make(name, vertices, faces, location)

def camera(name, location, rotation, lens=50):
    data = bpy.data.cameras.new(name)
    data.lens = lens
    obj = bpy.data.objects.new(name, data)
    obj.location = location
    obj.rotation_euler = [math.radians(a) for a in rotation]
    bpy.context.scene.collection.objects.link(obj)
    return obj
"""


@pytest.fixture
def empty(call):
    _python(call, _WIPE)


def _build(call, code):
    return _python(call, _SCENE + code + "\n__result__ = True")


def _state(call):
    return _python(
        call,
        """
view = bpy.context.view_layer
__result__ = {
    'active': view.objects.active.name if view.objects.active else None,
    'selected': sorted(o.name for o in bpy.data.objects if o.select_get()),
    'objects': sorted(o.name for o in bpy.data.objects),
    'meshes': len(bpy.data.meshes),
    'transforms': {o.name: [round(v, 6) for v in o.matrix_world.translation] for o in bpy.data.objects},
}
""",
    )


def _error(call, code, **arguments):
    with pytest.raises(protocol.BridgeError) as error:
        call("scene_query", **arguments)
    assert error.value.code == code, error.value
    return str(error.value)


def test_a_sloped_surface_gives_height_normal_slope_shore_and_attributes(call, empty):
    _build(
        call,
        """
ground = grid('Ground', 10, 20, lambda x, y: 0.5 * x)
attribute = ground.data.attributes.new('elevation', 'FLOAT', 'POINT')
for vertex in ground.data.vertices:
    attribute.data[vertex.index].value = vertex.co.z
""",
    )
    reply = call(
        "scene_query",
        operation="surface_sample",
        surfaces=["Ground"],
        points=[[2, 3], [2.3, 3.7], [-4, 1], [50, 0]],
        water_level=0,
        attributes=["elevation"],
    )
    assert reply["surfaces"] == ["Ground"] and reply["misses"] == 1 and reply["water"]["level"] == 0
    assert reply["water"]["shoreline_segments"] > 0
    first, second, third, off = reply["samples"]
    assert first["z"] == pytest.approx(1.0, abs=1e-3)
    assert first["normal"] == pytest.approx([-0.4472, 0.0, 0.8944], abs=1e-3)
    assert first["slope_degrees"] == pytest.approx(math.degrees(math.atan(0.5)), abs=0.01)
    assert first["distance_to_water"] == pytest.approx(2.0, abs=1e-3)  # the water meets the ground along x = 0
    assert third["z"] == pytest.approx(-2.0, abs=1e-3) and third["distance_to_water"] == pytest.approx(-4.0, abs=1e-3)
    assert second["attributes"]["elevation"] == pytest.approx(1.15, abs=1e-3)  # interpolated between vertices
    assert off == {"x": 50.0, "y": 0.0, "hit": False}

    # A level the object's own record names is used when none is given; an explicit one wins.
    _python(call, "bpy.data.objects['Ground']['mcp_terrain'] = {'sea_level': 1.0}\n__result__ = True")
    recorded = call("scene_query", operation="surface_sample", surfaces=["Ground"], points=[[3, 0]])
    assert recorded["water"]["level"] == 1.0 and "mcp_terrain" in recorded["water"]["source"]
    assert recorded["samples"][0]["distance_to_water"] == pytest.approx(1.0, abs=1e-3)  # the line is at x = 2
    explicit = call("scene_query", operation="surface_sample", surfaces=["Ground"], points=[[3, 0]], water_level=0)
    assert explicit["samples"][0]["distance_to_water"] == pytest.approx(3.0, abs=1e-3)
    dry = call("scene_query", operation="surface_sample", surfaces=["Ground"], points=[[3, 0]], water_level=100)
    assert dry["samples"][0]["distance_to_water"] is None  # the surface never reaches that level
    quiet = call("scene_query", operation="surface_sample", surfaces=["Ground"], points=[[3, 0]])
    assert quiet["water"]["level"] == 1.0  # still the recorded one
    _python(call, "del bpy.data.objects['Ground']['mcp_terrain']\n__result__ = True")
    assert "water" not in call("scene_query", operation="surface_sample", surfaces=["Ground"], points=[[3, 0]])


def test_modifiers_count_and_the_first_surface_hit_from_above_wins(call, empty):
    _build(
        call,
        """
flat = grid('Flat', 5, 4, lambda x, y: 0.0)
lift = flat.modifiers.new('Lift', 'DISPLACE')
lift.strength = 2.0
lift.mid_level = 0.0   # no texture: every vertex moves by strength along its normal, so the surface sits at z = 2
grid('Deck', 2, 2, lambda x, y: 5.0)
""",
    )
    raw = _python(call, "__result__ = max(v.co.z for v in bpy.data.objects['Flat'].data.vertices)")
    assert raw == 0.0
    lifted = call("scene_query", operation="surface_sample", surfaces=["Flat"], points=[[1, 1]])
    assert lifted["samples"][0]["z"] == pytest.approx(2.0, abs=1e-4)
    both = call("scene_query", operation="surface_sample", surfaces=["Flat", "Deck"], points=[[1, 1], [4, 4]])
    assert [(row["z"], row["surface"]) for row in both["samples"]] == [(5.0, "Deck"), (2.0, "Flat")]


def test_projection_places_things_in_the_frame_and_finds_what_hides_them(call, empty):
    _build(
        call,
        """
cam = camera('Cam', (0, -10, 1), (90, 0, 0))
bpy.context.scene.camera = cam
bpy.context.scene.render.resolution_x, bpy.context.scene.render.resolution_y = 1920, 1080
cube('Hidden', (0, 0, 1))
cube('Wall', (0, -4, 1), 2)
cube('Right', (3, 0, 1))
cube('Wide', (9, 0, 1))
cube('Behind', (0, -20, 1))
""",
    )
    reply = call("scene_query", operation="project", objects=["Hidden", "Wide", "Behind", "Right"], occlusion=True)
    assert reply["camera"] == "Cam" and reply["total"] == 4
    rows = {row["object"]: row for row in reply["items"]}
    assert list(rows) == ["Behind", "Hidden", "Right", "Wide"]  # sorted by name
    hidden = rows["Hidden"]
    assert (hidden["x"], hidden["y"], hidden["depth"]) == pytest.approx((0.5, 0.5, 10.0), abs=1e-3)
    assert hidden["inside"] and hidden["occluded"] is True and hidden["occluder"] == "Wall"
    # 50 mm on a 36 mm sensor, 16:9: the frame is 7.2 m wide and 4.05 m tall at 10 m.
    assert rows["Right"]["x"] == pytest.approx(0.5 + 3 / 7.2, abs=1e-3) and rows["Right"]["occluded"] is False
    assert rows["Right"]["bounds"][0] < rows["Right"]["x"] < rows["Right"]["bounds"][2] and rows["Right"]["overlaps"]
    assert rows["Wide"]["x"] == pytest.approx(0.5 + 9 / 7.2, abs=1e-3) and rows["Wide"]["inside"] is False
    assert rows["Behind"]["depth"] < 0 and rows["Behind"]["inside"] is False and rows["Behind"]["partly_behind"]
    assert rows["Behind"]["occluded"] is None

    points = call(
        "scene_query", operation="project", points=[[0, 0, 1], [0, 0, 1 + 4.05 / 4], [7.2, 0, 1]], camera="Cam"
    )
    first, quarter, edge = points["items"]
    assert first["point"] == [0.0, 0.0, 1.0] and first["y"] == pytest.approx(0.5, abs=1e-3)
    assert quarter["y"] == pytest.approx(0.25, abs=1e-3)  # y counts down from the top of the frame
    assert edge["x"] == pytest.approx(1.5, abs=1e-3) and edge["inside"] is False
    anchors = {
        anchor: call("scene_query", operation="project", objects=["Hidden"], anchor=anchor)["items"][0]["y"]
        for anchor in ("origin", "center", "base")
    }
    assert anchors["origin"] == pytest.approx(anchors["center"], abs=1e-6) and anchors["base"] > anchors["center"]


def test_projection_needs_a_camera_and_something_to_project(call, empty):
    _build(call, "cube('Box', (0, 0, 0))")
    assert "no active camera" in _error(call, "invalid_arguments", operation="project", objects=["Box"])
    _build(call, "cam = camera('Cam', (0, -10, 0), (90, 0, 0))")
    assert "Pass 'points' or 'objects'" in _error(call, "invalid_arguments", operation="project", camera="Cam")
    assert "not a camera" in _error(call, "invalid_arguments", operation="project", objects=["Box"], camera="Box")
    assert "'Nope' not found" in _error(call, "not_found", operation="project", objects=["Box"], camera="Nope")
    assert "neither an object nor a collection" in _error(
        call, "not_found", operation="project", objects=["Nope"], camera="Cam"
    )


def test_a_path_is_measured_against_boxes_surfaces_and_water(call, empty):
    _build(
        call,
        """
cube('Block', (0, 0, 1))
cube('Far', (0, 30, 1))
ground = grid('Ground', 12, 24, lambda x, y: 0.5 * x)
""",
    )
    through = call(
        "scene_query", operation="clearance", points=[[-20, 0, 1], [20, 0, 1]], objects=["Block", "Far"], margin=2
    )
    assert through["min_distance"] == 0.0 and through["at"]["object"] == "Block"
    # The first sample inside the box is where the path enters it, at x = -1 of -20 to 20.
    assert through["at"]["path_index"] == pytest.approx(0.475, abs=1e-3) and through["method"] == "bounding box"
    assert [row["object"] for row in through["closest"]] == ["Block", "Far"]
    assert through["closest"][1]["distance"] == pytest.approx(29.0, abs=1e-3)
    assert through["violations"]["count"] == 1 and through["violations"]["items"][0]["object"] == "Block"

    beside = call("scene_query", operation="clearance", points=[[-20, 3, 1], [20, 3, 1]], objects=["Block"])
    assert beside["min_distance"] == pytest.approx(2.0, abs=1e-3) and "violations" not in beside
    assert beside["at"]["point"][1] == 3.0 and beside["path"]["length"] == 40.0

    over = call(
        "scene_query",
        operation="clearance",
        points=[[-9, 0, 3], [9, 0, 3]],
        surfaces=["Ground"],
        water_level=1.0,
        margin=2.0,
        step=0.5,
    )
    ground = over["surfaces"][0]
    assert ground["min_height"] == pytest.approx(3 - 4.5, abs=1e-3) and ground["height_at"]["point"][
        0
    ] == pytest.approx(9)
    # The path crosses the ground where 0.5 x = 3, and a sample lands on it.
    assert ground["min_distance"] == pytest.approx(0.0, abs=1e-3) and over["water"]["min_height"] == pytest.approx(2.0)
    kinds = {item["kind"] for item in over["violations"]["items"]}
    assert kinds == {"surface"} and over["violations"]["count"] == 1  # the water is 2 m below, not under the margin
    assert over["path"]["step"] <= 0.5 and "closest" not in over


def test_meshes_are_measured_on_request_and_boxes_are_only_a_bound(call, empty):
    _build(
        call,
        """
import bmesh
mesh = bpy.data.meshes.new('Ball')
bm = bmesh.new()
bmesh.ops.create_icosphere(bm, subdivisions=4, radius=1.0)
bm.to_mesh(mesh); bm.free()
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Ball', mesh))
""",
    )
    arguments = {"operation": "clearance", "points": [[-5, 0.9, 0.9], [5, 0.9, 0.9]], "objects": ["Ball"]}
    boxed = call("scene_query", **arguments)
    exact = call("scene_query", **arguments, mesh=True)
    assert boxed["min_distance"] == 0.0  # inside the sphere's bounding box
    assert exact["method"] == "mesh" and exact["meshes_measured"] == 1
    assert exact["min_distance"] == pytest.approx(math.hypot(0.9, 0.9) - 1.0, abs=0.01)
    assert exact["at"]["path_index"] == pytest.approx(0.5, abs=0.03)  # nearest where the path is over the middle


def test_long_paths_are_sampled_within_bounds_and_report_the_step_used(call, empty):
    _build(call, "cube('Block', (0, 0, 1))")
    reply = call("scene_query", operation="clearance", points=[[0, 5, 1], [50000, 5, 1]], objects=["Block"])
    assert reply["path"]["samples"] <= 20_000 and reply["path"]["step"] > 0.25
    assert reply["min_distance"] == pytest.approx(4.0, abs=1e-3)


def test_bounds_of_objects_collections_and_instances(call, empty):
    _build(
        call,
        """
cube('A', (0, 0, 1))
cube('B', (10, 5, 1), 4)
group = bpy.data.collections.new('Group')
bpy.context.scene.collection.children.link(group)
for name in ('A', 'B'):
    obj = bpy.data.objects[name]
    for owner in list(obj.users_collection):
        owner.objects.unlink(obj)
    group.objects.link(obj)
holder = bpy.data.collections.new('Source')
bpy.context.scene.collection.children.link(holder)
stone = cube('Stone', (0, 0, 0), 2)
holder.objects.link(stone)
bpy.context.scene.collection.objects.unlink(stone)
copy = bpy.data.objects.new('Copy', None)
copy.instance_type = 'COLLECTION'
copy.instance_collection = holder
copy.location = (20, 0, 0)
bpy.context.scene.collection.objects.link(copy)
""",
    )
    reply = call("scene_query", operation="bounds", objects=["Group", "B", "Copy"])
    group, single, instance = reply["items"]
    assert group["kind"] == "collection" and group["objects"] == 2
    assert group["min"] == [-1.0, -1.0, -1.0] and group["max"] == [12.0, 7.0, 3.0] and group["size"] == [13.0, 8.0, 4.0]
    assert group["center"] == [5.5, 3.0, 1.0]
    assert single["kind"] == "object" and single["size"] == [4.0, 4.0, 4.0]
    assert instance["min"] == [19.0, -1.0, -1.0] and instance["max"] == [21.0, 1.0, 1.0]  # the instanced cube, moved
    assert reply["combined"]["min"] == [-1.0, -1.0, -1.0] and reply["combined"]["max"] == [21.0, 7.0, 3.0]
    paged = call("scene_query", operation="bounds", objects=["Group", "B", "Copy"], limit=1, offset=1)
    assert [item["name"] for item in paged["items"]] == ["B"] and paged["next_offset"] == 2 and paged["total"] == 3


def test_queries_never_change_the_scene_and_can_run_in_a_batch(call, empty):
    _build(
        call,
        """
grid('Ground', 10, 10, lambda x, y: 0.1 * x)
cube('Block', (0, 0, 1))
cam = camera('Cam', (0, -10, 1), (90, 0, 0))
bpy.context.scene.camera = cam
bpy.data.objects['Block'].select_set(True)
bpy.context.view_layer.objects.active = bpy.data.objects['Block']
bpy.data.objects['Ground'].modifiers.new('Lift', 'DISPLACE')
""",
    )
    before = _state(call)
    call("scene_query", operation="surface_sample", surfaces=["Ground"], points=[[1, 1]], water_level=0)
    call("scene_query", operation="project", objects=["Block"], occlusion=True)
    call(
        "scene_query",
        operation="clearance",
        points=[[-9, 0, 1], [9, 0, 1]],
        objects=["Block"],
        surfaces=["Ground"],
        mesh=True,
    )
    call("scene_query", operation="bounds", objects=["Block"])
    assert _state(call) == before  # selection, active object, objects and even temporary meshes are untouched
    assert before["active"] == "Block" and before["selected"] == ["Block"]

    batch = call(
        "scene_execute_batch",
        commands=[
            {"command": "scene.query", "params": {"operation": "bounds", "objects": ["Block"]}},
            {"command": "object.translate", "params": {"name": "Block", "offset": [0, 0, 5]}},
            {"command": "scene.query", "params": {"operation": "bounds", "objects": ["Block"]}},
        ],
    )
    steps = batch["steps"] if "steps" in batch else batch["result"]["steps"]
    assert [step["status"] for step in steps] == ["succeeded"] * 3
    assert steps[0]["result"]["combined"]["max"][2] == 2.0 and steps[2]["result"]["combined"]["max"][2] == 7.0


def test_bad_queries_name_the_reason(call, empty):
    _build(call, "cube('Box', (0, 0, 0))\nmake('Lonely', [(0, 0, 0)], [])\nbpy.data.objects.new('Marker', None)")
    assert "'Marker' is a EMPTY object, not a mesh" in _error(
        call, "invalid_arguments", operation="surface_sample", surfaces=["Marker"], points=[[0, 0]]
    )
    assert "'Nope' not found" in _error(
        call, "not_found", operation="surface_sample", surfaces=["Nope"], points=[[0, 0]]
    )
    assert "has no faces" in _error(
        call, "invalid_arguments", operation="surface_sample", surfaces=["Lonely"], points=[[0, 0]]
    )
    assert "no per-vertex attribute 'elevation'" in _error(
        call,
        "invalid_arguments",
        operation="surface_sample",
        surfaces=["Box"],
        points=[[0, 0]],
        attributes=["elevation"],
    )
    assert "Pass 'objects', 'surfaces' or a water level" in _error(
        call, "invalid_arguments", operation="clearance", points=[[0, 0, 0], [1, 0, 0]]
    )
    assert "'Nope' is neither an object nor a collection" in _error(
        call, "not_found", operation="bounds", objects=["Nope"]
    )


def test_a_point_on_the_ground_is_not_hidden_by_the_ground_it_lies_on(call, empty):
    _build(
        call,
        """
ground = grid('Ground', 20, 40, lambda x, y: 0.1 * y)
cam = camera('Cam', (0, -15, 6), (72, 0, 0), lens=24)
bpy.context.scene.camera = cam
cube('Rock', (0, 5, 0.5 + 0.5 + 0.5))
""",
    )
    spots = [[x, y, 0.1 * y] for x in (-3.0, 0.0, 4.0) for y in (-5.0, 2.0, 9.0)]
    reply = call("scene_query", operation="project", points=spots, occlusion=True)
    assert all(row["inside"] for row in reply["items"]), reply["items"]
    flags = {tuple(row["point"][:2]): row["occluded"] for row in reply["items"]}
    # Only the spot straight behind the rock is hidden; the ground does not hide the points that lie on it.
    assert [spot for spot, hidden in flags.items() if hidden] == [(0.0, 9.0)], flags
    assert {row["occluder"] for row in reply["items"] if row["occluded"]} == {"Rock"}
