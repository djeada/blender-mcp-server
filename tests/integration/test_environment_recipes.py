"""Terrain, surface scattering, ocean, vegetation and rock recipes against a real Blender.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _clean, _python, _rejected, _run

_WIPE = """
for kind in ('objects', 'collections', 'meshes', 'materials', 'lights', 'cameras', 'images', 'worlds'):
    data = getattr(bpy.data, kind)
    for item in list(data):
        data.remove(item)
"""

# Reads a point attribute of an object into plain lists, and samples the surface straight down.
_HELPERS = """
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

def attribute(name, obj):
    values = np.empty(len(obj.data.vertices), dtype=np.float32)
    obj.data.attributes[name].data.foreach_get('value', values)
    return values

def points(obj):
    raw = np.empty(len(obj.data.vertices) * 3, dtype=np.float32)
    obj.data.vertices.foreach_get('co', raw)
    return raw.reshape(-1, 3)

def surface(obj):
    # A triangle BVH in world space. BVHTree.FromObject reports quad normals before Blender 4, so build it by hand.
    bpy.context.view_layer.update()
    verts = [tuple(obj.matrix_world @ Vector(p)) for p in points(obj)]
    obj.data.calc_loop_triangles()
    tris = [tuple(t.vertices) for t in obj.data.loop_triangles]
    return BVHTree.FromPolygons(verts, tris, all_triangles=True)

def ground(obj):
    tree = surface(obj)
    def height(x, y):
        hit = tree.ray_cast(Vector((x, y, 200)), Vector((0, 0, -1)))
        return None if hit[0] is None else hit[0].z
    return height
"""

_SOURCES = """
import bmesh
from mathutils import Matrix
def make(name, build):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    build(bm)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj
make('Tree', lambda bm: bmesh.ops.create_cone(bm, cap_ends=True, segments=8, radius1=0.5, radius2=0.0, depth=6,
                                              matrix=Matrix.Translation((0, 0, 3))))
make('Stone', lambda bm: bmesh.ops.create_icosphere(bm, subdivisions=1, radius=0.6))
make('Road', lambda bm: bmesh.ops.create_grid(bm, x_segments=2, y_segments=2, size=1,
                                              matrix=Matrix.Translation((0, 0, 40)) @ Matrix.Diagonal((100, 6, 1, 1))))
__result__ = True
"""


@pytest.fixture
def empty(call):
    _python(call, _WIPE)


def _terrain(call, name="Isle", **arguments):
    return _run(call, "terrain", name=name, **arguments)


def _island(call, name="Isle", **arguments):
    settings = {"size": [300, 300], "resolution": 128, "seed": 3, **arguments}
    return _terrain(call, name, **settings)


def test_island_terrain_is_seeded_bounded_and_measured(call, empty):
    built = _island(call, location=[0, 0, 2])
    assert built["vertices"] == 129 * 129 and built["faces"] == 128 * 128
    assert built["elevation_range"][0] == pytest.approx(-24, abs=1e-3)
    assert 20 < built["elevation_range"][1] <= 30 + 1e-3  # erosion may shave the peak, never raise it
    assert built["land_fraction"] == pytest.approx(0.4, abs=0.05)
    assert built["bounds"]["min"][2] == pytest.approx(2 - 24, abs=1e-3)
    _clean(call, "Isle", closed=False)

    again = _island(call, "Again", location=[500, 0, 0])
    assert again["height_hash"] == built["height_hash"]  # a location changes nothing about the shape
    assert _island(call, "Other", seed=4)["height_hash"] != built["height_hash"]

    facts = _python(
        call,
        _HELPERS
        + """
obj = bpy.data.objects['Isle']
elevation, slope, shore = (attribute(n, obj) for n in ('elevation', 'slope', 'shore_distance'))
z = points(obj)[:, 2]
record = obj['mcp_terrain'].to_dict()
grid, distance = elevation.reshape(129, 129), shore.reshape(129, 129)
cell = 300 / 128
across = np.concatenate([(np.sign(grid[:, :-1]) != np.sign(grid[:, 1:])).ravel(), (np.sign(grid[:-1]) != np.sign(grid[1:])).ravel()])
ends = np.concatenate([np.maximum(np.abs(distance[:, :-1]), np.abs(distance[:, 1:])).ravel(),
                       np.maximum(np.abs(distance[:-1]), np.abs(distance[1:])).ravel()])
# Brute force: distance from sampled vertices to every point where a grid edge crosses the sea level.
crossings = []
for a, b, ya, yb in ((grid[:, :-1], grid[:, 1:], 0, 0), (grid[:-1], grid[1:], 1, 1)):
    rows, cols = np.nonzero(np.sign(a) != np.sign(b))
    t = a[rows, cols] / (a[rows, cols] - b[rows, cols])
    x = (cols + (t if ya == 0 else 0)) * cell - 150
    y = (rows + (t if ya == 1 else 0)) * cell - 150
    crossings.append(np.column_stack((x, y)))
crossings = np.concatenate(crossings)
rng = np.random.default_rng(0)
errors = []
for index in rng.integers(0, 129 * 129, 60):
    px, py = (index % 129) * cell - 150, (index // 129) * cell - 150
    errors.append(abs(abs(shore[index]) - float(np.hypot(crossings[:, 0] - px, crossings[:, 1] - py).min())))
__result__ = {
    'matches_mesh': bool(np.allclose(elevation, z, atol=1e-4)),
    'slope': [float(slope.min()), float(slope.max())],
    'signs_agree': bool(np.all((shore[elevation > 0.5] > 0)) and np.all(shore[elevation < -0.5] < 0)),
    'edge_ends': float(ends[across].max()), 'cell': cell, 'brute_force_error': float(max(errors)),
    'uvs': len(obj.data.uv_layers),
    'record': {k: record[k] for k in ('sea_level', 'seed', 'preset', 'size')},
    'invalid': obj.data.validate(),
}
""",
    )
    assert facts["matches_mesh"] and facts["signs_agree"] and not facts["invalid"]
    assert facts["slope"][0] >= 0 and facts["slope"][1] < 70
    assert facts["edge_ends"] <= facts["cell"] + 1e-3  # both ends of an edge over the waterline are within a cell of it
    assert facts["brute_force_error"] < 1e-3  # the distance field is the distance to the contour, not an estimate
    assert facts["uvs"] == 1
    assert facts["record"] == {"sea_level": 0.0, "seed": 3, "preset": "island", "size": [300.0, 300.0]}


def test_the_island_outline_is_irregular_and_surrounded_by_water(call, empty):
    _island(call)
    outline = _python(
        call,
        _HELPERS
        + """
obj = bpy.data.objects['Isle']
xy, elevation = points(obj)[:, :2], attribute('elevation', obj)
land = xy[elevation > 0]
radius = np.hypot(land[:, 0], land[:, 1])
edge = (np.abs(xy).max(axis=1) > 148)
__result__ = {'spread': float(radius.max() - radius.min()), 'edge_dry': int((elevation[edge] > 0).sum())}
""",
    )
    assert outline["edge_dry"] == 0  # open water on every side
    assert outline["spread"] > 40  # not a disc: the land reaches very different distances


def test_other_landforms_and_their_sea_edges(call, empty):
    hills = _terrain(call, "Hills", preset="hills", size=[300, 200], seed=1, resolution=64)
    assert hills["sea_level"] is None and hills["land_fraction"] == 1.0
    assert any("no shoreline" in note for note in hills["notes"])
    assert hills["elevation_range"][1] == pytest.approx(0.08 * 200, abs=0.01)
    peaks = _terrain(call, "Alps", preset="mountains", size=[400, 400], seed=1, resolution=64)
    assert peaks["elevation_range"][1] > 0.15 * 400

    coast = _terrain(call, "Coast", preset="coast", seed=2, resolution=64)
    sides = _python(
        call,
        _HELPERS
        + """
obj = bpy.data.objects['Coast']
xy, elevation = points(obj)[:, :2], attribute('elevation', obj)
south, north = xy[:, 1] < -90, xy[:, 1] > 90
__result__ = [float((elevation[south] > 0).mean()), float((elevation[north] > 0).mean())]
""",
    )
    assert sides[0] == 0 and sides[1] > 0.8  # sea along -y, land at the far side
    assert coast["land_fraction"] == pytest.approx(0.6, abs=0.06)

    flooded = _terrain(call, "Flooded", preset="hills", seed=1, resolution=48, sea_level=4)
    assert 0 < flooded["land_fraction"] < 1  # an explicit sea level floods the valleys of any preset


def test_the_shore_profile_changes_how_steeply_land_meets_the_water(call, empty):
    _island(call, "Gentle", shore="beach", resolution=96)
    _island(call, "Steep", shore="cliff", resolution=96)
    slopes = _python(
        call,
        _HELPERS
        + """
out = {}
for name in ('Gentle', 'Steep'):
    obj = bpy.data.objects[name]
    near = np.abs(attribute('shore_distance', obj)) < 6
    out[name] = float(attribute('slope', obj)[near].mean())
__result__ = out
""",
    )
    assert slopes["Steep"] > slopes["Gentle"] * 2.5


def test_a_heightmap_is_the_base_shape_and_rejections_change_nothing(call, empty):
    _python(
        call,
        """
image = bpy.data.images.new('Ramp', 16, 16, float_buffer=True, is_data=True)
pixels = []
for row in range(16):
    for column in range(16):
        pixels += [column / 15, 0, 0, 1]
image.pixels = pixels
__result__ = True
""",
    )
    ramp = _terrain(
        call,
        "Ramp",
        preset="hills",
        size=[100, 100],
        resolution=32,
        heightmap="Ramp",
        detail=0,
        erosion={"iterations": 0},
    )
    sides = _python(
        call,
        _HELPERS
        + """
obj = bpy.data.objects['Ramp']
xy, elevation = points(obj)[:, :2], attribute('elevation', obj)
__result__ = [float(elevation[xy[:, 0] < -40].mean()), float(elevation[xy[:, 0] > 40].mean())]
""",
    )
    assert sides[1] - sides[0] > 0.6 * (ramp["elevation_range"][1] - ramp["elevation_range"][0])
    _rejected(call, "terrain", "No image named", name="Nope", heightmap="Missing")
    _rejected(call, "terrain", "already exists", name="Ramp")
    _rejected(call, "terrain", "land_fraction needs", name="X", preset="hills", land_fraction=0.5)
    _rejected(call, "terrain", "lowest to highest", name="X", elevation_range=[5, 5])
    _rejected(call, "terrain", "sea_level", name="X", land_fraction=0.5, sea_level=500)
    _rejected(call, "terrain", "Additional properties are not allowed", name="X", erosion={"depth": 3})
    with pytest.raises(protocol.BridgeError) as error:
        call("recipe_run", recipe="terrain", arguments={"name": "X", "resolution": 9999})
    assert error.value.code == "invalid_arguments"


def test_the_largest_terrain_builds_within_its_budget(call, empty):
    big = _terrain(call, "Big", size=[2000, 2000], resolution=512, seed=5)
    assert big["vertices"] == 513 * 513
    assert big["seconds"] < 60
    assert big["bounds"]["max"][0] == 1000


def test_terrain_material_blends_by_slope_elevation_and_shore(call, bridge, empty):
    _island(call, resolution=64)
    _python(
        call,
        """
image = bpy.data.images.new('RockColor', 4, 4)
image.pixels = [0.4, 0.3, 0.2, 1.0] * 16
bpy.ops.mesh.primitive_cube_add()
bpy.context.object.name = 'Plain'
__result__ = True
""",
    )
    made = _run(call, "terrain-material", object="Isle", layers={"rock": {"textures": {"color": "RockColor"}}})
    assert made["assigned"] == "Isle" and {"slope", "elevation", "shore_distance"} == set(made["attributes"])
    assert made["thresholds"]["beach_width"] == pytest.approx(7.5)
    assert [layer["images"] for layer in made["layers"]] == [["color"], [], [], []]
    graph = _python(
        call,
        """
tree = bpy.data.materials['Isle_Terrain'].node_tree
images = [n for n in tree.nodes if n.type == 'TEX_IMAGE']
attrs = sorted(n.attribute_name for n in tree.nodes if n.type == 'ATTRIBUTE')
__result__ = {
    'attrs': attrs, 'projection': [n.projection for n in images], 'bump': any(n.type == 'BUMP' for n in tree.nodes),
    'slot': bpy.data.objects['Isle'].material_slots[0].material.name, 'colorspace': images[0].image.colorspace_settings.name,
    'linked_output': any(l.to_node.type == 'OUTPUT_MATERIAL' for l in tree.links),
}
""",
    )
    assert graph["attrs"].count("slope") >= 1 and {"elevation", "shore_distance"} <= set(graph["attrs"])
    assert graph["projection"] == ["BOX"] and graph["bump"] and graph["slot"] == "Isle_Terrain"
    assert graph["linked_output"] and graph["colorspace"] == "sRGB"

    # The material has to compile and light up in a real render, and the layers have to show up as different colours.
    call("camera_create", name="Top", location=[0, 0, 400], rotation=[0, 0, 0], set_active=True)
    call("light_create", light_type="SUN", energy=4, rotation=[30, 0, 20])
    path = str(bridge["tmp"] / "terrain.png")
    call(
        "render_still",
        output_path=path,
        engine="CYCLES",
        resolution_x=48,
        resolution_y=48,
        samples=2,
        denoise=False,
        device="cpu",
    )
    colours = _python(
        call,
        """
image = bpy.data.images.load(args['path'])
data = list(image.pixels)
pixels = [tuple(data[i:i + 3]) for i in range(0, len(data), 4)]
greens = sum(1 for r, g, b in pixels if g > r * 1.15 and g > b)
__result__ = {'greens': greens, 'spread': max(max(p) for p in pixels) - min(min(p) for p in pixels), 'n': len(pixels)}
""",
        path=path,
    )
    assert colours["spread"] > 0.05 and colours["greens"] > 0

    _rejected(call, "terrain-material", "needs the per-vertex float attribute", object="Plain")
    _rejected(call, "terrain-material", "already exists", object="Isle")
    _rejected(call, "terrain-material", "unknown names", object="Isle", name="M2", layers={"lava": {}})
    _rejected(call, "terrain-material", "accepts", object="Isle", name="M2", layers={"rock": {"shine": 1}})
    _rejected(call, "terrain-material", "steeper", object="Isle", name="M2", grass_max_slope=50, rock_min_slope=40)
    _rejected(
        call,
        "terrain-material",
        "already in the file",
        object="Isle",
        name="M2",
        layers={"sand": {"textures": {"color": "Gone"}}},
    )
    plain = _run(call, "terrain-material", object="Isle", name="Unassigned", assign=False)
    assert plain["assigned"] is None


def test_scatter_places_on_the_ground_off_the_water_and_away_from_exclusions(call, empty):
    _island(call, location=[0, 0, 2])  # off the origin, so stale transforms would be caught
    _python(call, _SOURCES)
    options = {
        "surface": "Isle",
        "count": 300,
        "seed": 4,
        "species": [
            {"source": "Tree", "weight": 3, "radius": 1.0, "scale": [0.8, 1.4], "max_slope": 28},
            {"source": "Stone", "weight": 1, "radius": 0.5, "scale": [1, 2.5], "pivot": "base"},
        ],
        "exclude": [{"box": [-20, -20, 20, 20]}, {"object": "Road", "margin": 2}, {"circle": [60, 0, 15]}],
        "min_spacing": 0.5,
    }
    placed = _run(call, "scatter-on-surface", name="Forest", **options)
    assert placed["placed"] == 300 and placed["stopped"] is None
    assert {item["name"] for item in placed["species"]} == {"Tree", "Stone"}
    assert placed["rejected"]["water"] > 0 and placed["rejected"]["slope"] > 0 and placed["rejected"]["excluded"] > 0
    assert placed["triangles"] == sum(item["placed"] * item["triangles_each"] for item in placed["species"])

    facts = _python(
        call,
        _HELPERS
        + """
terrain = bpy.data.objects['Isle']
height = ground(terrain)
trees, stones = [], []
for obj in bpy.data.collections['Forest'].objects:
    (stones if obj.data.name == 'Stone' else trees).append(obj)
bpy.context.view_layer.update()
errors, boxed, road, circle, lowest_gap = [], 0, 0, 0, []
for obj in trees:
    p = obj.matrix_world.translation
    errors.append(abs(p.z - height(p.x, p.y)))
for obj in trees + stones:
    p = obj.matrix_world.translation
    boxed += abs(p.x) < 20 and abs(p.y) < 20
    road += abs(p.x) < 52 and abs(p.y) < 8
    circle += math.hypot(p.x - 60, p.y) < 15
for obj in stones:
    p = obj.matrix_world.translation
    low = min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box)
    lowest_gap.append(low - height(p.x, p.y))
spacing = min(
    (a.matrix_world.translation - b.matrix_world.translation).xy.length - (a.scale.x * (1.0 if a in trees else 0.5)
        + b.scale.x * (1.0 if b in trees else 0.5))
    for i, a in enumerate(trees + stones) for b in (trees + stones)[i + 1:]
)
zs = [o.matrix_world.translation.z for o in trees + stones]
__result__ = {
    'tree_ground_error': max(errors), 'boxed': boxed, 'road': road, 'circle': circle, 'lowest_z': min(zs),
    'stone_gap': [min(lowest_gap), max(lowest_gap)], 'spacing_slack': spacing,
    'shared': sorted({o.data.name for o in bpy.data.collections['Forest'].objects}),
    'users': bpy.data.meshes['Tree'].users,
}
""",
    )
    assert facts["tree_ground_error"] < 1e-3 and facts["boxed"] == facts["road"] == facts["circle"] == 0
    assert facts["lowest_z"] >= 2 + 0.25 - 1e-6  # above the sea at world Z 2, plus the margin
    assert facts["spacing_slack"] >= -1e-6  # clearance radii never overlap
    assert facts["stone_gap"] == pytest.approx([0, 0], abs=1e-3)  # pivot "base": the lowest point sits on the ground
    assert facts["shared"] == ["Stone", "Tree"]
    assert facts["users"] == 1 + placed["species"][0]["placed"]  # the source and every copy share one mesh

    assert _python(call, "__result__ = bpy.data.collections['Forest'].objects[0].name") == "Forest_0000"
    again = _run(call, "scatter-on-surface", name="Forest2", **options)
    assert again["placement_hash"] == placed["placement_hash"] and again["rejected"] == placed["rejected"]
    other = _run(call, "scatter-on-surface", name="Forest3", **{**options, "seed": 5})
    assert other["placement_hash"] != placed["placement_hash"]


def test_scatter_follows_the_shore_masks_clusters_and_alignment(call, empty):
    _island(call, resolution=96)
    _python(call, _SOURCES)
    dry = _run(
        call,
        "scatter-on-surface",
        surface="Isle",
        name="Inland",
        count=200,
        seed=1,
        species=[{"source": "Tree"}],
        masks=[{"attribute": "shore_distance", "min": 8}],
    )
    assert dry["placed"] == 200 and dry["rejected"]["mask"] > 0
    shore = _python(
        call,
        _HELPERS
        + """
terrain = bpy.data.objects['Isle']
distance, xy = attribute('shore_distance', terrain), points(terrain)[:, :2]
worst = 1e9
for obj in bpy.data.collections['Inland'].objects:
    p = obj.matrix_world.translation
    nearest = int(np.argmin(np.hypot(xy[:, 0] - p.x, xy[:, 1] - p.y)))
    worst = min(worst, float(distance[nearest]))
__result__ = worst
""",
    )
    assert shore > 8 - 2.5  # inland by the mask, to within one terrain cell

    clumped = _run(
        call,
        "scatter-on-surface",
        surface="Isle",
        name="Clumps",
        count=150,
        seed=2,
        species=[{"source": "Tree"}],
        clusters={"count": 3, "radius": 12, "share": 1.0},
    )
    spread = _python(
        call,
        _HELPERS
        + """
pts = np.array([list(o.matrix_world.translation.xy) for o in bpy.data.collections['Clumps'].objects])
_, counts = np.unique(np.round(pts / 25), axis=0, return_counts=True)
__result__ = {'cells': int(len(counts)), 'biggest': int(counts.max()), 'n': int(len(pts))}
""",
    )
    assert clumped["placed"] == 150 and spread["biggest"] > 0.25 * spread["n"]  # a few dense groups, not an even spread

    tilted = _run(
        call,
        "scatter-on-surface",
        surface="Isle",
        name="Tilted",
        count=60,
        seed=3,
        max_slope=50,
        species=[{"source": "Stone", "align": 1}, {"source": "Tree", "align": 0}],
    )
    tips = _python(
        call,
        _HELPERS
        + """
terrain = bpy.data.objects['Isle']
tree = surface(terrain)
worst = {'Stone': 0.0, 'Tree': 0.0}
for obj in bpy.data.collections['Tilted'].objects:
    p = obj.matrix_world.translation
    hit = tree.ray_cast(Vector((p.x, p.y, 200)), Vector((0, 0, -1)))
    up = obj.matrix_world.to_3x3() @ Vector((0, 0, 1))
    key = 'Stone' if obj.data.name == 'Stone' else 'Tree'
    worst[key] = max(worst[key], math.degrees(up.angle(hit[1])) if key == 'Stone' else math.degrees(up.angle(Vector((0, 0, 1)))))
__result__ = worst
""",
    )
    assert tilted["placed"] == 60 and tips["Tree"] < 0.1 and tips["Stone"] < 1.0  # upright vs following the face


def test_scatter_reports_misses_limits_and_instances_collections(call, empty):
    _python(call, _SOURCES)
    _python(
        call,
        """
import bmesh
from mathutils import Matrix
mesh = bpy.data.meshes.new('Ring')
bm = bmesh.new()
bmesh.ops.create_grid(bm, x_segments=10, y_segments=10, size=10)
bmesh.ops.delete(bm, geom=[f for f in bm.faces if abs(f.calc_center_median().x) < 4 and abs(f.calc_center_median().y) < 4], context='FACES')
bm.to_mesh(mesh); bm.free()
obj = bpy.data.objects.new('Ring', mesh); bpy.context.scene.collection.objects.link(obj)
group = bpy.data.collections.new('Grove'); bpy.context.scene.collection.children.link(group)
for index, x in enumerate((0, 2)):
    twig = bpy.data.objects.new(f'Twig{index}', bpy.data.objects['Stone'].data)
    twig.location = (x, 0, 0)
    group.objects.link(twig)
__result__ = True
""",
    )
    holey = _run(
        call,
        "scatter-on-surface",
        surface="Ring",
        name="Around",
        count=80,
        seed=1,
        species=[{"source": "Tree"}],
        area={"box": [-9, -9, 9, 9]},
    )
    assert holey["rejected"]["no_hit"] > 0 and holey["placed"] == 80
    inside_hole = _python(
        call,
        "__result__ = sum(abs(o.matrix_world.translation.x) < 4 and abs(o.matrix_world.translation.y) < 4"
        " for o in bpy.data.collections['Around'].objects)",
    )
    assert inside_hole == 0

    crowded = _run(
        call,
        "scatter-on-surface",
        surface="Ring",
        name="Crowd",
        count=2000,
        seed=1,
        species=[{"source": "Tree", "radius": 5}],
    )
    assert crowded["stopped"] == "attempts" and crowded["placed"] < 20 and crowded["rejected"]["spacing"] > 0
    capped = _run(
        call,
        "scatter-on-surface",
        surface="Ring",
        name="Capped",
        count=100,
        seed=1,
        species=[{"source": "Tree"}],
        max_triangles=14 * 7,
    )
    assert capped["stopped"] == "max_triangles" and capped["placed"] == 7 and capped["triangles"] == 98

    grove = _run(
        call, "scatter-on-surface", surface="Ring", name="Groves", count=6, seed=2, species=[{"source": "Grove"}]
    )
    kinds = _python(
        call,
        "__result__ = sorted({(o.type, o.instance_type, o.instance_collection.name) for o in bpy.data.collections['Groves'].objects})",
    )
    assert grove["placed"] == 6 and kinds == [["EMPTY", "COLLECTION", "Grove"]]

    _rejected(
        call, "scatter-on-surface", "unknown keys", surface="Ring", name="X", species=[{"source": "Tree", "wieght": 1}]
    )
    _rejected(
        call,
        "scatter-on-surface",
        "neither an object nor a collection",
        surface="Ring",
        name="X",
        species=[{"source": "Ghost"}],
    )
    _rejected(call, "scatter-on-surface", "already exists", surface="Ring", name="Around", species=[{"source": "Tree"}])
    _rejected(
        call,
        "scatter-on-surface",
        "does not overlap",
        surface="Ring",
        name="X",
        species=[{"source": "Tree"}],
        area={"box": [50, 50, 60, 60]},
    )
    _rejected(call, "scatter-on-surface", "not a mesh", surface="Grove", name="X", species=[{"source": "Tree"}])
    _rejected(
        call,
        "scatter-on-surface",
        "per-vertex attribute",
        surface="Ring",
        name="X",
        species=[{"source": "Tree"}],
        masks=[{"attribute": "nothing"}],
    )
    _rejected(
        call,
        "scatter-on-surface",
        "needs exactly one",
        surface="Ring",
        name="X",
        species=[{"source": "Tree"}],
        exclude=[{"margin": 3}],
    )


def _sea(call, terrain="Isle", **arguments):
    return _run(call, "ocean-surface", terrain=terrain, **arguments)


def test_ocean_meets_the_terrain_at_the_real_waterline(call, empty):
    _island(call, resolution=96)
    call("camera_create", name="Shot", location=[0, -320, 30], look_at=[0, 0, 5], set_active=True)
    sea = _sea(call, camera="Shot", waves={"height": 0.6, "seed": 2})
    assert sea["sea_level"] == 0 and sea["terrain_updated"] and sea["shoreline"]["points"] > 100
    assert sea["camera"]["covered"] is True and sea["camera"]["uncovered"] == 0
    assert sea["vertices"] < 120_000  # bounded, although the water runs to a 3 km horizon

    facts = _python(
        call,
        _HELPERS
        + """
water, land = bpy.data.objects['Ocean'], bpy.data.objects['Isle']
depth, shore = attribute('depth', water), attribute('shore_distance', water)
xy = points(water)[:, :2]
height = ground(land)
checked, worst = 0, 0.0
for index in range(0, len(xy), 97):
    ground_z = height(float(xy[index][0]), float(xy[index][1]))
    if ground_z is not None:
        worst = max(worst, float(abs(depth[index] - min(0 - ground_z, 1000))))
        checked += 1
over_land = depth < -0.5
over_water = depth > 0.5
near = (np.abs(shore) < 0.4) & (np.abs(xy).max(axis=1) < 200)
evaluated = water.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
raw = np.empty(len(evaluated.vertices) * 3, dtype=np.float32)
evaluated.vertices.foreach_get('co', raw)
inner = (np.abs(xy) <= 240).all(axis=1)
mod = water.modifiers['Ocean']
__result__ = {
    'depth_error': worst, 'checked': checked, 'signs': bool(np.all(shore[over_land] < 0) and np.all(shore[over_water] > 0)),
    'depth_at_waterline': float(np.abs(depth[near]).max()) if near.any() else None,
    'level': water.location.z, 'far': float(np.abs(xy).max()),
    'height': float(raw.reshape(-1, 3)[inner, 2].std() * 4), 'mode': mod.geometry_mode, 'cell': 480 / 96,
    'material': water.data.materials[0].name, 'modifiers': [m.type for m in water.modifiers],
}
""",
    )
    assert facts["checked"] > 50 and facts["depth_error"] < 1e-3  # depth is measured on the real terrain
    assert facts["signs"] and facts["depth_at_waterline"] < 1.2  # shoreline and depth agree
    assert facts["level"] == 0 and facts["far"] == pytest.approx(3000, abs=1) and facts["modifiers"] == ["OCEAN"]
    assert facts["height"] == pytest.approx(0.6, rel=0.15) and facts["mode"] == "DISPLACE"
    assert sea["wave_height"] == 0.6 and sea["material"] == "Ocean_Water"

    bindings = _python(
        call,
        """
tree = bpy.data.materials['Ocean_Water'].node_tree
principled = [n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED']
water = next(n for n in principled if n.inputs['Roughness'].default_value < 0.1)
linked = {s.name for s in water.inputs if s.is_linked}
__result__ = {
    'attrs': sorted(n.attribute_name for n in tree.nodes if n.type == 'ATTRIBUTE'),
    'ior': round(water.inputs['IOR'].default_value, 3),
    'transmission_linked': bool({'Transmission Weight', 'Transmission'} & linked),
    'bump_linked': 'Normal' in linked, 'mix_shader': any(n.type == 'MIX_SHADER' for n in tree.nodes),
}
""",
    )
    assert bindings["attrs"] == ["depth", "shore_distance"] and bindings["ior"] == 1.333
    assert bindings["transmission_linked"] and bindings["bump_linked"] and bindings["mix_shader"]


def test_ocean_is_repeatable_and_its_terrain_masks_follow_the_waterline(call, empty):
    _island(call, resolution=64)
    checksum = """
water = bpy.data.objects['Ocean'].evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
raw = np.empty(len(water.vertices) * 3, dtype=np.float32)
water.vertices.foreach_get('co', raw)
__result__ = round(float(np.abs(raw).sum()), 3)
"""
    first = _sea(call, waves={"seed": 7})
    sum_a = _python(call, "import numpy as np\n" + checksum)
    _python(
        call,
        "bpy.data.objects.remove(bpy.data.objects['Ocean'])\nbpy.data.materials.remove(bpy.data.materials['Ocean_Water'])",
    )
    again = _sea(call, waves={"seed": 7})
    assert _python(call, "import numpy as np\n" + checksum) == sum_a and again["depth_range"] == first["depth_range"]
    _python(
        call,
        "bpy.data.objects.remove(bpy.data.objects['Ocean'])\nbpy.data.materials.remove(bpy.data.materials['Ocean_Water'])",
    )
    _sea(call, waves={"seed": 8})
    assert _python(call, "import numpy as np\n" + checksum) != sum_a

    masks = _python(
        call,
        _HELPERS
        + """
land = bpy.data.objects['Isle']
shore, beach, wet = (attribute(n, land) for n in ('shore_distance', 'beach', 'wetness'))
__result__ = {
    'beach_at_shore': float(beach[np.abs(shore) < 0.5].min()), 'beach_inland': float(beach[shore > 12].max()),
    'wet_at_shore': float(wet[np.abs(shore) < 0.5].min()), 'wet_inland': float(wet[shore > 8].max()),
    'monotonic': bool(np.all(np.diff(beach[np.argsort(shore)]) <= 1e-5)),
}
""",
    )
    assert masks["beach_at_shore"] > 0.9 and masks["beach_inland"] == 0 and masks["wet_inland"] == 0
    assert masks["wet_at_shore"] > 0.85 and masks["monotonic"]

    # A higher sea re-measures the terrain: land between the old and the new waterline is now under water.
    _python(
        call,
        "bpy.data.objects.remove(bpy.data.objects['Ocean'])\nbpy.data.materials.remove(bpy.data.materials['Ocean_Water'])",
    )
    rising = _sea(call, name="Flood", sea_level=3)
    assert rising["sea_level"] == 3
    moved = _python(
        call,
        _HELPERS
        + """
land = bpy.data.objects['Isle']
elevation, shore = attribute('elevation', land), attribute('shore_distance', land)
__result__ = {'record': land['mcp_terrain'].to_dict()['sea_level'],
              'consistent': bool(np.all((elevation > 3.6) <= (shore > 0)) and np.all(shore[elevation < 2.4] < 0))}
""",
    )
    assert moved == {"record": 3.0, "consistent": True}


def test_ocean_over_flat_and_steep_shores_open_sea_and_animation(call, empty):
    _terrain(call, "Beach", preset="coast", shore="beach", size=[200, 200], resolution=64, seed=1)
    _terrain(
        call, "Cliffs", preset="coast", shore="cliff", size=[200, 200], resolution=64, seed=1, location=[600, 0, 0]
    )
    gentle = _sea(call, "Beach", name="SeaA", waves={"height": 0.2}, shore={"foam_width": 3})
    steep = _sea(call, "Cliffs", name="SeaB", waves={"height": 0.2}, shore={"foam_width": 3})
    relation = _python(
        call,
        _HELPERS
        + """
out = {}
for name in ('SeaA', 'SeaB'):
    water = bpy.data.objects[name]
    depth, shore = attribute('depth', water), attribute('shore_distance', water)
    band = (shore > 0.5) & (shore < 6)
    out[name] = float(depth[band].mean())
__result__ = out
""",
    )
    assert relation["SeaB"] > relation["SeaA"] * 1.2  # the same distance from shore is deeper off a cliff
    assert gentle["depth_range"][1] > 0 and steep["depth_range"][1] > 0

    open_sea = _run(call, "ocean-surface", name="Open", extent=100, resolution=32, animate=True, sea_level=-5)
    assert open_sea["shoreline"]["points"] == 0 and open_sea["terrain_updated"] is False
    animated = _python(
        call,
        """
water = bpy.data.objects['Open']
drivers = water.animation_data.drivers
bpy.context.scene.frame_set(1); a = water.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh().vertices[40].co.z
bpy.context.scene.frame_set(25); b = water.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh().vertices[40].co.z
__result__ = {'drivers': [d.data_path for d in drivers], 'moved': abs(a - b) > 1e-4, 'level': water.location.z}
""",
    )
    assert animated == {"drivers": ['modifiers["Ocean"].time'], "moved": True, "level": -5}

    call("camera_create", name="Low", location=[0, -45, 2], look_at=[0, 0, 0], set_active=False)
    short = _run(call, "ocean-surface", name="Tiny", extent=60, resolution=16, camera="Low", sea_level=-5, horizon=0)
    assert short["camera"]["covered"] is False and short["camera"]["uncovered"] > 0
    untouched = _python(call, "__result__ = 'beach' in bpy.data.objects['Beach'].data.attributes")
    assert untouched is True  # written by the first two oceans
    _python(call, "bpy.data.objects.remove(bpy.data.objects['SeaA'])")
    off = _run(call, "ocean-surface", terrain="Cliffs", name="NoMasks", update_terrain=False, resolution=16)
    assert off["terrain_updated"] is False

    _rejected(call, "ocean-surface", "not a mesh", name="X", terrain="Nothing")
    _rejected(call, "ocean-surface", "not a camera", name="X", terrain="Beach", camera="Beach")
    _rejected(call, "ocean-surface", "already exists", name="Open")
    _rejected(call, "ocean-surface", "waves accepts", name="X", waves={"foam": 1})
    _rejected(call, "ocean-surface", "must be a number from", name="X", waves={"height": 99})
    _rejected(call, "ocean-surface", r"\[r, g, b\]", name="X", water={"deep_color": [1, 2]})


def test_vegetation_levels_of_detail_pivots_and_determinism(call, empty):
    counts = {}
    for lod in ("hero", "mid", "distant"):
        built = _run(call, "vegetation", kind="palm", name=f"Palm_{lod}", lod=lod, variants=3, seed=2, height=8)
        counts[lod] = built["variants"][0]["triangles"]
        assert built["pivot"] == "base-centre" and len(built["variants"]) == 3
        for variant in built["variants"]:
            assert variant["bounds"]["min"][2] == pytest.approx(0, abs=0.02)  # stands on the ground
            assert variant["dimensions"][2] == pytest.approx(8, rel=0.1)
            assert variant["triangles"] <= {"hero": 12000, "mid": 3500, "distant": 700}[lod]
    assert counts["hero"] > 3 * counts["mid"] > 3 * counts["distant"] > 0
    names = [f"Palm_hero_0{i}" for i in (1, 2, 3)]
    shapes = _python(
        call,
        _HELPERS
        + """
def fingerprint(obj):
    return round(float(np.abs(points(obj)).sum()), 3)
out = [fingerprint(bpy.data.objects[n]) for n in args['names']]
base = [points(bpy.data.objects[n]) for n in args['names']]
bottom = [float(np.hypot(*p[p[:, 2] < 0.05][:, :2].mean(axis=0))) for p in base]
__result__ = {'prints': out, 'bottom': bottom}
""",
        names=names,
    )
    assert len(set(shapes["prints"])) == 3  # each variant is its own shape
    assert max(shapes["bottom"]) < 0.1  # the trunk base is centred on the origin

    _python(
        call,
        "for n in list(bpy.data.collections): bpy.data.collections.remove(n)\nfor o in list(bpy.data.objects): bpy.data.objects.remove(o)",
    )
    _run(call, "vegetation", kind="palm", name="Palm_hero", lod="hero", variants=3, seed=2, height=8)
    assert (
        _python(
            call,
            "import numpy as np\nfrom mathutils import Vector\n"
            + _HELPERS
            + "__result__ = [round(float(np.abs(points(bpy.data.objects[n])).sum()), 3) for n in args['names']]",
            names=names,
        )
        == shapes["prints"]
    )
    _run(call, "vegetation", kind="palm", name="Palm_other", lod="hero", variants=1, seed=3, height=8)
    assert (
        _python(
            call, _HELPERS + "__result__ = round(float(np.abs(points(bpy.data.objects['Palm_other_01'])).sum()), 3)"
        )
        != shapes["prints"][0]
    )


def test_every_plant_kind_has_clean_topology_shared_materials_and_instance_pivots(call, empty):
    for kind in ("palm", "bush", "fern", "grass"):
        built = _run(call, "vegetation", kind=kind, name=kind.capitalize(), lod="hero", variants=2, seed=1)
        assert built["materials"] == ["Palm_Bark", "Plant_Stem", f"{kind.capitalize()}_Foliage_hero"]
        for variant in built["variants"]:
            assert variant["bounds"]["min"][2] >= -0.02, (kind, variant)
    facts = _python(
        call,
        _HELPERS
        + """
import bmesh
out = {}
for obj in [o for o in bpy.data.objects if 'mcp_asset' in o]:
    mesh = obj.data
    bm = bmesh.new(); bm.from_mesh(mesh)
    uv = bm.loops.layers.uv.active
    coords = [l[uv].uv for f in bm.faces for l in f.loops]
    out[obj.name] = {
        'areas': min(f.calc_area() for f in bm.faces) > 0, 'loose': sum(1 for v in bm.verts if not v.link_faces),
        'uv_ok': all(-1e-6 <= c[0] <= 1 + 1e-6 and -1e-6 <= c[1] <= 1 + 1e-6 for c in coords),
        'slots': [m.name for m in mesh.materials], 'indices': max(p.material_index for p in mesh.polygons),
        'invalid': mesh.validate(), 'asset': obj['mcp_asset'].to_dict()['kind'],
    }
    bm.free()
foliage = bpy.data.materials['Palm_Foliage_hero'].node_tree
out['material'] = {
    'kinds': sorted({n.type for n in foliage.nodes} & {'BSDF_TRANSPARENT', 'BSDF_TRANSLUCENT', 'OBJECT_INFO', 'MIX_SHADER'}),
    'shared': len({id(bpy.data.objects[n].data.materials[0]) for n in ('Palm_01', 'Palm_02')}),
    'count': len(bpy.data.materials),
}
__result__ = out
""",
    )
    material = facts.pop("material")
    assert material == {
        "kinds": ["BSDF_TRANSLUCENT", "BSDF_TRANSPARENT", "MIX_SHADER", "OBJECT_INFO"],
        "shared": 1,
        "count": 6,
    }
    assert len(facts) == 8
    for name, report in facts.items():
        assert report["areas"] and report["loose"] == 0 and report["uv_ok"] and not report["invalid"], name
        assert report["indices"] <= 2 and len(report["slots"]) == 3, name

    # Variants are valid scatter sources: copies share their mesh and keep the base on the ground.
    _terrain(call, "Hills", preset="hills", size=[120, 120], resolution=48, seed=2)
    planted = _run(
        call,
        "scatter-on-surface",
        surface="Hills",
        name="Planted",
        count=40,
        seed=3,
        max_slope=25,
        species=[
            {"source": "Palm_01", "radius": 1.5},
            {"source": "Bush_02", "weight": 2, "radius": 0.5},
            {"source": "Grass_01", "weight": 3},
        ],
    )
    assert planted["placed"] == 40
    shared = _python(call, "__result__ = sorted({o.data.name for o in bpy.data.collections['Planted'].objects})")
    assert shared == ["Bush_02", "Grass_01", "Palm_01"]

    _rejected(call, "vegetation", "over max_triangles", kind="palm", name="Heavy", lod="hero", max_triangles=500)
    _rejected(call, "vegetation", "already used", kind="palm", name="Palm")
    _rejected(call, "vegetation", "is not one of", kind="cactus", name="X")
    with pytest.raises(protocol.BridgeError) as error:
        call("recipe_run", recipe="vegetation", arguments={"variants": 13})
    assert error.value.code == "invalid_arguments"


def test_rocks_keep_their_levels_of_detail_flat_bases_and_variety(call, empty):
    for lod, triangles in (("hero", 5120), ("mid", 1280), ("distant", 320)):
        built = _run(call, "rock-variants", name=f"Rock_{lod}", lod=lod, variants=3, seed=1, size=2)
        assert [v["triangles"] for v in built["variants"]] == [triangles] * 3
    built = _run(call, "rock-variants", name="Boulders", variants=4, seed=1, size=2)
    for variant in built["variants"]:
        assert variant["bounds"]["min"][2] == pytest.approx(0, abs=1e-4)
        assert (
            0.7 * 2 - 0.05 <= max(variant["dimensions"]) <= 1.3 * 2 + 0.05
        )  # the longest side is 0.7 to 1.3 times size
    for index in range(1, 5):
        _clean(call, f"Boulders_0{index}", closed=True)
    assert len({tuple(v["dimensions"]) for v in built["variants"]}) == 4
    assert (
        _python(call, "__result__ = [len(bpy.data.objects[f'Boulders_0{i}'].data.materials) for i in range(1, 5)]")
        == [1] * 4
    )
    assert (
        _python(call, "__result__ = len([m for m in bpy.data.materials if m.name.startswith('Rock')])") == 1
    )  # shared

    profiles = {}
    for style in ("boulder", "angular", "layered"):
        _run(call, "rock-variants", name=style, style=style, variants=1, seed=2, lod="hero", flatness=0.1)
        profiles[style] = _python(
            call,
            _HELPERS
            + """
obj = bpy.data.objects[args['name'] + '_01']
p = points(obj)
mesh = obj.data
flat = sum(1 for poly in mesh.polygons if not poly.use_smooth)
normals = np.array([poly.normal for poly in mesh.polygons])
__result__ = {'flat': flat, 'spread': float(np.std(normals, axis=0).sum()), 'height': float(p[:, 2].max())}
""",
            name=style,
        )
    assert profiles["angular"]["flat"] > 0 and profiles["boulder"]["flat"] == profiles["layered"]["flat"] == 0
    first = _python(
        call, _HELPERS + "__result__ = round(float(np.abs(points(bpy.data.objects['layered_01'])).sum()), 3)"
    )
    _python(
        call,
        "bpy.data.objects.remove(bpy.data.objects['layered_01'])\nbpy.data.collections.remove(bpy.data.collections['layered'])",
    )
    _run(call, "rock-variants", name="layered", style="layered", variants=1, seed=2, lod="hero", flatness=0.1)
    assert (
        _python(call, _HELPERS + "__result__ = round(float(np.abs(points(bpy.data.objects['layered_01'])).sum()), 3)")
        == first
    )

    _rejected(call, "rock-variants", "over max_triangles", name="Big", lod="hero", max_triangles=1000)
    _rejected(call, "rock-variants", "already used", name="Boulders")
    _rejected(call, "rock-variants", "is not one of", name="X", style="lava")


_VERTEX_SUM = """
obj = bpy.data.objects[args['name']]
raw = np.empty(len(obj.data.vertices) * 3, dtype=np.float32)
obj.data.vertices.foreach_get('co', raw)
__result__ = float(np.abs(raw).sum())
"""

_INVENTORY = """
__result__ = {
    'objects': sorted(o.name for o in bpy.data.objects),
    'meshes': sorted(m.name for m in bpy.data.meshes),
    'materials': sorted(m.name for m in bpy.data.materials),
    'collections': sorted(c.name for c in bpy.data.collections),
}
"""


def _sum(call, name):
    return _python(call, "import numpy as np\n" + _VERTEX_SUM, name=name)


def test_terrain_is_rebuilt_in_place_only_when_it_is_the_recipes_own_unedited_output(call, empty):
    first = _island(call, "Isle")
    assert "replaced" not in first
    inventory = _python(call, _INVENTORY)
    # The default is unchanged, so nothing is replaced by accident, and the message says how to opt in.
    _rejected(
        call, "terrain", "already exists.*on_exists replace", name="Isle", size=[300, 300], resolution=128, seed=3
    )

    again = _island(call, "Isle", on_exists="replace")
    assert again["height_hash"] == first["height_hash"]
    assert again["replaced"] == {"removed": ["object 'Isle'"], "kept": []}
    assert _python(call, _INVENTORY) == inventory  # one object, one mesh, no Isle.001 and no orphaned data

    changed = _island(call, "Isle", on_exists="replace", seed=9)
    assert changed["height_hash"] != first["height_hash"] and _python(call, _INVENTORY) == inventory

    # Standing somewhere else is not an edit, but a changed shape or a modifier is.
    _python(call, "bpy.data.objects['Isle'].location = (5, 5, 5)\n__result__ = True")
    assert _island(call, "Isle", on_exists="replace", seed=9)["replaced"]["removed"] == ["object 'Isle'"]
    for edit in (
        "bpy.data.objects['Isle'].data.vertices[10].co.z += 1.0",
        "bpy.data.objects['Isle'].data.attributes['slope'].data[10].value += 0.1",
        "bpy.data.objects['Isle'].data.uv_layers.new(name='Paint')",
        "bpy.data.objects['Isle'].modifiers.new('Smooth', 'SUBSURF')",
    ):
        _python(call, edit + "\n__result__ = True")
        before = _sum(call, "Isle")
        _rejected(
            call, "terrain", "edited after terrain made it", name="Isle", size=[300, 300], seed=9, on_exists="replace"
        )
        assert _sum(call, "Isle") == before and _python(call, _INVENTORY) == inventory
        _python(
            call,
            "mesh = bpy.data.objects['Isle'].data\nbpy.data.objects.remove(bpy.data.objects['Isle'])\n"
            "bpy.data.meshes.remove(mesh)\n__result__ = True",
        )
        _island(call, "Isle", seed=9)


def test_ocean_masks_allow_rebuild_without_claiming_an_earlier_terrain_edit(call, empty):
    _island(call)
    assert _sea(call, resolution=16)["terrain_updated"]
    _island(call, on_exists="replace")
    _python(call, "bpy.data.objects['Isle'].data.attributes['slope'].data[10].value += 0.5\n__result__ = True")
    assert _sea(call, resolution=16, on_exists="replace")["terrain_updated"]
    _rejected(call, "terrain", "edited after terrain made it", name="Isle", on_exists="replace")


def test_terrain_leaves_unowned_meshes_untouched_and_rejects_bad_modes(call, empty):
    _python(
        call,
        "mesh = bpy.data.meshes.new('Mine')\nbpy.context.scene.collection.objects.link(bpy.data.objects.new('Mine', mesh))\n__result__ = True",
    )
    before = _python(call, _INVENTORY)
    _rejected(call, "terrain", "'Mine' was not made by terrain", name="Mine", on_exists="replace")
    assert _python(call, _INVENTORY) == before
    _rejected(call, "terrain", "on_exists: 'merge' is not one of", name="Other", on_exists="merge")


_SCATTER_SOURCES = """
import bmesh
for name in ('Stone', 'Tuft'):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=1, radius=0.5)
    bm.to_mesh(mesh)
    bm.free()
    bpy.context.scene.collection.objects.link(bpy.data.objects.new(name, mesh))
__result__ = True
"""


def _scatter_names(call, collection):
    return _python(call, f"__result__ = sorted(o.name for o in bpy.data.collections['{collection}'].objects)")


def test_scatter_replaces_only_the_copies_it_placed_and_keeps_what_was_added(call, empty):
    _island(call, "Isle")
    _python(call, _SCATTER_SOURCES)
    arguments = {
        "surface": "Isle",
        "species": [{"source": "Stone", "pivot": "base"}],
        "count": 40,
        "seed": 5,
        "name": "Stones",
    }
    first = _run(call, "scatter-on-surface", **arguments)
    names = _scatter_names(call, "Stones")
    assert first["placed"] == 40 and "replaced" not in first
    _rejected(call, "scatter-on-surface", "already exists.*on_exists replace", **arguments)

    again = _run(call, "scatter-on-surface", on_exists="replace", **arguments)
    assert again["placement_hash"] == first["placement_hash"] and _scatter_names(call, "Stones") == names
    assert again["replaced"] == {"removed": ["40 objects of collection 'Stones'"], "kept": []}
    inventory = _python(call, _INVENTORY)
    assert inventory["objects"].count("Stone") == 1 and len(inventory["objects"]) == 40 + 2 + 1

    # Something the client put in the collection survives, and the new copies join it.
    _python(
        call,
        "mine = bpy.data.objects.new('Marker', None)\nbpy.data.collections['Stones'].objects.link(mine)\n__result__ = True",
    )
    changed = _run(call, "scatter-on-surface", on_exists="replace", **{**arguments, "seed": 6})
    assert changed["placement_hash"] != first["placement_hash"]
    assert changed["replaced"]["kept"] == ["collection 'Stones': it also holds 1 item(s) added later"]
    assert "Marker" in _scatter_names(call, "Stones") and len(_scatter_names(call, "Stones")) == 41
    assert sum(1 for name in _python(call, _INVENTORY)["collections"] if name.startswith("Stones")) == 1

    # Copies of an object that carries a mark of its own are still only removed as copies of this run.
    _python(call, "bpy.data.objects['Tuft']['mcp_run'] = 'old'\n__result__ = True")
    mixed = {**arguments, "species": [{"source": "Tuft"}], "name": "Tufts", "count": 5}
    _run(call, "scatter-on-surface", **mixed)
    assert _python(call, "__result__ = sorted({o['mcp_run'] for o in bpy.data.collections['Tufts'].objects})") != [
        "old"
    ]

    # A collection someone else made is left alone.
    _python(call, "bpy.context.scene.collection.children.link(bpy.data.collections.new('Theirs'))\n__result__ = True")
    _rejected(
        call,
        "scatter-on-surface",
        "'Theirs' was not made by scatter-on-surface",
        **{**arguments, "name": "Theirs"},
        on_exists="replace",
    )


def test_ocean_is_rebuilt_with_its_material_and_an_edited_shader_or_modifier_is_kept(call, empty):
    _island(call, resolution=64)
    first = _sea(call, waves={"height": 0.6, "seed": 2})
    inventory = _python(call, _INVENTORY)
    _rejected(call, "ocean-surface", "already exists.*on_exists replace", terrain="Isle")

    again = _sea(call, waves={"height": 0.6, "seed": 2}, on_exists="replace")
    assert again["replaced"] == {"removed": ["object 'Ocean'", "material 'Ocean_Water'"], "kept": []}
    assert again["vertices"] == first["vertices"] and again["wave_height"] == first["wave_height"]
    assert _python(call, _INVENTORY) == inventory  # no Ocean.001, no orphaned mesh or material

    different = _sea(call, waves={"height": 1.2, "seed": 2}, on_exists="replace")
    assert different["wave_height"] != first["wave_height"] and _python(call, _INVENTORY) == inventory

    # A hand-tuned water shader, or a changed wave setting, is an edit: nothing is removed.
    for edit in (
        "m = bpy.data.materials['Ocean_Water']\n"
        "socket = next(s for n in m.node_tree.nodes for s in n.inputs\n"
        "              if hasattr(s, 'default_value') and not s.is_linked and isinstance(s.default_value, float))\n"
        "socket.default_value += 0.3",
        "bpy.data.objects['Ocean'].modifiers['Ocean'].wave_scale = 7.0",
    ):
        _python(call, edit + "\n__result__ = True")
        _rejected(call, "ocean-surface", "edited after ocean-surface made it", terrain="Isle", on_exists="replace")
        assert _python(call, _INVENTORY) == inventory
        _python(
            call,
            "bpy.data.objects.remove(bpy.data.objects['Ocean'])\nbpy.data.meshes.remove(bpy.data.meshes['Ocean'])\n"
            "bpy.data.materials.remove(bpy.data.materials['Ocean_Water'])\n__result__ = True",
        )
        _sea(call, waves={"height": 1.2, "seed": 2})


@pytest.mark.parametrize(
    ("recipe", "arguments", "count"),
    [("vegetation", {"kind": "fern", "variants": 3, "seed": 4}, 3), ("rock-variants", {"variants": 4, "seed": 2}, 4)],
)
def test_plants_and_rocks_replace_their_own_variants_and_leave_additions(call, empty, recipe, arguments, count):
    name = "Fern" if recipe == "vegetation" else "Rock"
    first = _run(call, recipe, **arguments)
    inventory = _python(call, _INVENTORY)
    assert len(inventory["objects"]) == count and "replaced" not in first
    _rejected(call, recipe, "already used.*on_exists replace", **arguments)

    again = _run(call, recipe, on_exists="replace", **arguments)
    assert again["replaced"] == {"removed": [f"{count} objects of collection '{name}'"], "kept": []}
    assert [v["name"] for v in again["variants"]] == [v["name"] for v in first["variants"]]
    assert [v["triangles"] for v in again["variants"]] == [v["triangles"] for v in first["variants"]]
    assert _python(call, _INVENTORY) == inventory  # the same names, no .001 meshes or collections

    _python(call, f"bpy.data.collections['{name}'].objects.link(bpy.data.objects.new('Mine', None))\n__result__ = True")
    changed = _run(call, recipe, on_exists="replace", **{**arguments, "seed": 9})
    assert changed["replaced"]["kept"] == [f"collection '{name}': it also holds 1 item(s) added later"]
    objects = _python(call, f"__result__ = sorted(o.name for o in bpy.data.collections['{name}'].objects)")
    assert "Mine" in objects and len(objects) == count + 1
    assert _python(call, _INVENTORY)["collections"] == [name]
    assert not [m for m in _python(call, _INVENTORY)["meshes"] if m.endswith(".001")]

    _python(call, "bpy.context.scene.collection.children.link(bpy.data.collections.new('Other'))\n__result__ = True")
    _rejected(call, recipe, f"'Other' was not made by {recipe}", **{**arguments, "name": "Other"}, on_exists="replace")


def test_replacing_a_collection_preserves_other_runs_and_manual_duplicates(call, empty):
    _island(call, resolution=16)
    _run(call, "rock-variants", name="Cliff", variants=1)
    _run(call, "rock-variants", name="Shore", variants=1)
    _python(
        call,
        """
cliff = bpy.data.collections['Cliff']
cliff.objects.link(bpy.data.objects['Shore_01'])
cliff.objects.link(bpy.data.objects['Isle'])
duplicate = bpy.data.objects['Cliff_01'].copy()
duplicate.name = 'HandPlaced'
cliff.objects.link(duplicate)
__result__ = True
""",
    )
    for seed in (2, 3):
        result = _run(call, "rock-variants", name="Cliff", variants=1, seed=seed, on_exists="replace")
        assert result["replaced"]["removed"] == ["1 objects of collection 'Cliff'"]
        assert _scatter_names(call, "Cliff") == ["Cliff_01", "HandPlaced", "Isle", "Shore_01"]
        assert _scatter_names(call, "Shore") == ["Shore_01"]


@pytest.mark.parametrize("recipe", ["vegetation", "rock-variants"])
def test_replacing_a_collection_checks_every_variant_before_removal(call, empty, recipe):
    _run(call, recipe, name="Set", variants=2)
    _python(call, "bpy.data.objects['Set_02'].data.vertices[0].co.z += 1\n__result__ = True")
    _rejected(call, recipe, "'Set_02' was edited", name="Set", variants=1, on_exists="replace")


def test_ocean_checks_the_actual_water_material_name_before_replacing(call, empty):
    _island(call, resolution=16)
    _sea(call, resolution=16)
    _python(call, "bpy.data.objects.remove(bpy.data.objects['Ocean'])\n__result__ = True")
    _rejected(call, "ocean-surface", "already exists", terrain="Isle", resolution=16)
    _python(call, "bpy.data.materials.new('Ocean')\n__result__ = True")
    again = _sea(call, resolution=16, on_exists="replace")
    assert again["replaced"]["removed"] == ["material 'Ocean_Water'"]
    assert "Ocean" in _python(call, "__result__ = list(bpy.data.materials.keys())")


def test_replacement_does_not_remove_a_scatter_source_or_the_surface(call, empty):
    _island(call, resolution=16)
    _python(call, _SCATTER_SOURCES)
    arguments = {"surface": "Isle", "name": "Group", "species": [{"source": "Stone"}], "count": 2}
    first = _run(call, "scatter-on-surface", **arguments)
    for changed in (
        {"species": [{"source": first["names"][0]}]},
        {"surface": first["names"][0]},
        {"species": [{"source": "Group"}]},
    ):
        _rejected(call, "scatter-on-surface", "being replaced", on_exists="replace", **{**arguments, **changed})


# A 60 m square that is flat below x = 0, rises at 45 degrees to a plateau 10 m high at x = 10, then stays level.
_RAMP = """
import bmesh
mesh = bpy.data.meshes.new('Ramp')
bm = bmesh.new()
bmesh.ops.create_grid(bm, x_segments=60, y_segments=30, size=30)
for v in bm.verts:
    v.co.y *= 0.5
    v.co.z = min(max(v.co.x, 0.0), 10.0)
bm.to_mesh(mesh)
bm.free()
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Ramp', mesh))
__result__ = True
"""

# A cone whose origin is at its middle, 4 m tall, and the same cone inside a collection.
_CONES = """
import bmesh
bm = bmesh.new()
bmesh.ops.create_cone(bm, cap_ends=True, segments=12, radius1=0.6, radius2=0.0, depth=4)
mesh = bpy.data.meshes.new('Cone')
bm.to_mesh(mesh)
bm.free()
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Cone', mesh))
grove = bpy.data.collections.new('Grove')
inner = bpy.data.objects.new('GroveCone', mesh)
grove.objects.link(inner)
bpy.context.scene.collection.children.link(grove)
__result__ = True
"""

_PLACED = """
objects = bpy.data.collections[args['collection']].objects
__result__ = {o.name: {
    'type': o.type,
    'data': o.data.name if o.data else None,
    'instance': o.instance_collection.name if o.instance_collection else None,
    'up': [round(v, 4) + 0.0 for v in (o.matrix_world.to_3x3() @ Vector((0, 0, 1))).normalized()],
    'scale': round(o.matrix_world.to_scale().x, 4),
    'location': [round(v, 4) for v in o.matrix_world.translation],
} for o in objects}
"""


def _place(call, **arguments):
    """Each call replaces the last one's collection, which frees the object names the placements asked for."""
    return _run(call, "scatter-on-surface", surface="Ramp", name="Spots", on_exists="replace", **arguments)


def test_listed_placements_rest_on_the_ground_that_renders_and_name_what_they_reject(call, empty):
    _python(call, _RAMP)
    _python(call, _CONES)
    placements = [
        {"source": "Cone", "xy": [-10, 0], "pivot": "base", "name": "Flat"},
        {"source": "Cone", "xy": [-5, 3], "pivot": "base", "scale": 2.0, "yaw": 30},
        {"source": "Cone", "xy": [5, 0], "pivot": "base", "name": "OnTheRamp"},  # 45 degrees
        {"source": "Cone", "xy": [15, -2], "pivot": "base"},
        {"source": "Cone", "xy": [15, -2.5], "pivot": "base", "radius": 1.0, "name": "TooClose"},
        {"source": "Cone", "xy": [-10, 0.5], "pivot": "origin", "name": "Sunk"},
        {"source": "Cone", "xy": [500, 0], "pivot": "base", "name": "Nowhere"},
    ]
    result = _place(call, placements=placements, max_slope=35)
    assert result["requested"] == 7 and result["placed"] == 4
    assert result["rejected"] == {
        "no_hit": 1,
        "slope": 1,
        "height": 0,
        "water": 0,
        "mask": 0,
        "excluded": 0,
        "spacing": 1,
        "triangles": 0,
    }
    skipped = {item["name"]: item for item in result["rejected_items"]}
    assert set(skipped) == {"OnTheRamp", "TooClose", "Nowhere"} and skipped["Nowhere"]["reason"] == "no_hit"
    assert skipped["TooClose"]["reason"] == "spacing" and "overlaps 'Spots_0003'" in skipped["TooClose"]["detail"]
    assert skipped["OnTheRamp"]["reason"] == "slope" and "45.0 degrees" in skipped["OnTheRamp"]["detail"]
    assert skipped["OnTheRamp"]["xy"] == [5, 0] and skipped["OnTheRamp"]["index"] == 2
    placed = {item["name"]: item for item in result["placed_items"]}

    # Names follow the list position, not the order of success, so a rejection never renames the others.
    assert list(placed) == ["Flat", "Spots_0001", "Spots_0003", "Sunk"]
    flat, scaled, plateau = placed["Flat"], placed["Spots_0001"], placed["Spots_0003"]
    # pivot base: the lowest point of the cone's bounds is on the ground, at any scale and height.
    assert flat["ground"] == pytest.approx(0, abs=1e-3) and flat["gap"] == pytest.approx(0, abs=1e-3)
    assert scaled["gap"] == pytest.approx(0, abs=1e-3) and scaled["position"][2] == pytest.approx(4.0, abs=1e-3)
    assert plateau["ground"] == pytest.approx(10, abs=1e-3) and plateau["gap"] == pytest.approx(0, abs=1e-3)
    assert plateau["position"][2] == pytest.approx(12, abs=1e-3)  # origin half a cone above the plateau
    # pivot origin leaves the cone half sunk: the base is 2 m below the ground.
    assert "Sunk" in placed and placed["Sunk"]["gap"] == pytest.approx(-2, abs=1e-3)

    # The cone's own copy and the scene agree: the copies are real objects at the reported place.
    state = _python(call, "from mathutils import Vector\n" + _PLACED, collection="Spots")
    assert state["Flat"]["location"] == flat["position"] and state["Spots_0001"]["scale"] == pytest.approx(2.0)
    assert {value["data"] for value in state.values()} == {"Cone"}  # every copy shares the source's mesh
    assert all(value["up"] == [0.0, 0.0, 1.0] for value in state.values())


def test_a_listed_placement_that_fails_a_rule_says_why_and_is_not_moved(call, empty):
    _python(call, _RAMP)
    _python(call, _CONES)
    spots = [
        {"source": "Cone", "xy": [-10, 0], "pivot": "base", "name": "Low"},
        {"source": "Cone", "xy": [15, 0], "pivot": "base", "name": "High"},
        {"source": "Cone", "xy": [15, 8], "pivot": "base", "name": "Boxed"},
        {"source": "Cone", "xy": [15, -8], "pivot": "base", "height_range": [0, 5], "name": "Limit"},
    ]
    water = _place(call, placements=spots, water_level=2.0, water_margin=0.5)
    reasons = {item["name"]: item for item in water["rejected_items"]}
    assert reasons["Low"]["reason"] == "water" and "water_margin is 0.5" in reasons["Low"]["detail"]
    assert "-2.00 m" in reasons["Low"]["detail"]  # the ground is 2 m below the water
    assert reasons["Limit"]["reason"] == "height"
    assert {item["name"] for item in water["placed_items"]} == {"High", "Boxed"}

    boxed = _place(call, placements=spots, exclude=[{"box": [10, 5, 20, 12]}])
    skipped = {item["name"]: item["reason"] for item in boxed["rejected_items"]}
    assert skipped == {"Boxed": "excluded", "Limit": "height"} and boxed["placed"] == 2

    # radius: a later placement whose clearance overlaps an earlier one loses, and the message names the earlier.
    crowded = [
        {"source": "Cone", "xy": [15, 0], "radius": 1.0, "name": "First"},
        {"source": "Cone", "xy": [16.5, 0], "radius": 1.0, "name": "Second"},
        {"source": "Cone", "xy": [18.5, 0], "radius": 1.0, "name": "Third"},
    ]
    near = _place(call, placements=crowded)
    assert [item["name"] for item in near["placed_items"]] == ["First", "Third"]
    assert near["rejected_items"][0]["reason"] == "spacing" and "'First'" in near["rejected_items"][0]["detail"]

    # Nothing is moved: the rejected spot has no copy anywhere near it.
    names = _python(call, "__result__ = sorted(o.name for o in bpy.data.objects)")
    assert "Second" not in names and {"First", "Third"} <= set(names)
    assert not [name for name in names if name in ("Low", "High", "Boxed", "Limit")]  # the earlier runs were replaced


def test_listed_placements_follow_the_evaluated_surface_and_tilt_with_it(call, empty):
    # A displaced plane: the ground that renders is not the ground in the mesh data.
    _python(
        call,
        """
import bmesh
mesh = bpy.data.meshes.new('Ramp')
bm = bmesh.new()
bmesh.ops.create_grid(bm, x_segments=60, y_segments=60, size=20)
bm.to_mesh(mesh)
bm.free()
obj = bpy.data.objects.new('Ramp', mesh)
bpy.context.scene.collection.objects.link(obj)
texture = bpy.data.textures.new('Hills', 'CLOUDS')
texture.noise_scale = 6.0
mod = obj.modifiers.new('Hills', 'DISPLACE')
mod.texture = texture
mod.strength = 5.0
mod.mid_level = 0.0
__result__ = True
""",
    )
    _python(call, _CONES)
    spots = [
        {"source": "Cone", "xy": [x, y], "pivot": "base", "tilt_to_normal": 1.0, "name": f"P{index}"}
        for index, (x, y) in enumerate([(-8, -8), (-3, 4), (0, 0), (4, -6), (7, 7)])
    ]
    result = _place(call, placements=spots, max_slope=90)
    assert result["placed"] == 5 and result["rejected"]["slope"] == 0
    # The ground the recipe reports is the ground the scene query finds on the evaluated mesh.
    sample = call(
        "scene_query",
        operation="surface_sample",
        surfaces=["Ramp"],
        points=[spot["xy"] for spot in spots],
    )["samples"]
    for item, found in zip(result["placed_items"], sample, strict=True):
        assert item["ground"] == pytest.approx(found["z"], abs=2e-3), item
    raw = _python(
        call, "mesh = bpy.data.objects['Ramp'].data\n__result__ = [round(v.co.z, 3) for v in mesh.vertices][:5]"
    )
    assert raw == [0.0] * 5  # the mesh data is flat; only the modifier makes the hills

    # tilt 1 turns each cone's axis to the surface normal; the sample's normal says where that is.
    state = _python(call, "from mathutils import Vector\n" + _PLACED, collection="Spots")
    for item, found in zip(result["placed_items"], sample, strict=True):
        up, normal = state[item["name"]]["up"], found["normal"]
        assert sum(a * b for a, b in zip(up, normal, strict=True)) > 0.999, (item["name"], up, normal)
    assert any(abs(state[name]["up"][2] - 1.0) > 0.01 for name in state)  # at least one cone is leaning


def test_listed_collection_sources_become_instances_that_share_their_data(call, empty):
    _python(call, _RAMP)
    _python(call, _CONES)
    spots = [
        {"source": "Grove", "xy": [-22 + 4 * index, 0], "pivot": "base", "yaw": 45 * index, "name": f"Tree{index}"}
        for index in range(4)
    ]
    result = _place(call, placements=spots)
    assert result["placed"] == 4 and result["species"] == [{"name": "Grove", "placed": 4, "triangles_each": 22}]
    state = _python(call, "from mathutils import Vector\n" + _PLACED, collection="Spots")
    assert {value["type"] for value in state.values()} == {"EMPTY"}
    assert {value["instance"] for value in state.values()} == {"Grove"}  # four instances of one collection
    # The collection's cone is 4 m tall with its origin in the middle; pivot base still puts its foot on the ground.
    assert all(item["gap"] == pytest.approx(0, abs=1e-3) for item in result["placed_items"])
    on_ground = [item for item in result["placed_items"] if item["ground"] == pytest.approx(0, abs=1e-3)]
    assert all(item["position"][2] == pytest.approx(2.0, abs=1e-3) for item in on_ground)
    assert _python(call, "__result__ = len(bpy.data.collections['Grove'].objects)") == 1  # nothing was copied


def test_listed_placements_are_repeatable_keep_their_names_and_follow_on_exists(call, empty):
    _python(call, _RAMP)
    _python(call, _CONES)
    spots = [
        {"source": "Cone", "xy": [-22 + 3 * index, 1], "pivot": "base", "yaw": 17 * index, "scale": 1 + 0.1 * index}
        for index in range(6)
    ]
    first = _run(call, "scatter-on-surface", surface="Ramp", name="Row", placements=spots)
    names = _python(call, "__result__ = sorted(o.name for o in bpy.data.collections['Row'].objects)")
    assert names == [f"Row_{index:04d}" for index in range(6)]
    _rejected(
        call, "scatter-on-surface", "already exists.*on_exists replace", surface="Ramp", name="Row", placements=spots
    )

    again = _run(call, "scatter-on-surface", surface="Ramp", name="Row", placements=spots, on_exists="replace")
    assert again["placement_hash"] == first["placement_hash"] and again["placed_items"] == first["placed_items"]
    assert again["replaced"] == {"removed": ["6 objects of collection 'Row'"], "kept": []}
    inventory = _python(call, _INVENTORY)
    assert [name for name in inventory["objects"] if name.startswith("Row")] == names and len(inventory["objects"]) == 9

    # Changing a yaw, a scale or one coordinate changes the hash; the same list in a new order does not keep it.
    for edit in ({"yaw": 90}, {"scale": 3.0}, {"xy": [-22, 2]}):
        changed = [{**spots[0], **edit}, *spots[1:]]
        other = _run(call, "scatter-on-surface", surface="Ramp", name="Row", placements=changed, on_exists="replace")
        assert other["placement_hash"] != first["placement_hash"], edit
    # A rejection in the middle leaves every other name where it was.
    blocked = [*spots[:2], {**spots[2], "xy": [900, 900]}, *spots[3:]]
    partial = _run(call, "scatter-on-surface", surface="Ramp", name="Row", placements=blocked, on_exists="replace")
    kept = _python(call, "__result__ = sorted(o.name for o in bpy.data.collections['Row'].objects)")
    assert partial["placed"] == 5 and kept == [name for name in names if name != "Row_0002"]
    assert partial["rejected_items"][0]["name"] == "Row_0002" and partial["rejected_items"][0]["reason"] == "no_hit"

    # Something the client added to the collection survives a replace, as with random placement.
    _python(call, "bpy.data.collections['Row'].objects.link(bpy.data.objects.new('Flag', None))\n__result__ = True")
    final = _run(call, "scatter-on-surface", surface="Ramp", name="Row", placements=spots, on_exists="replace")
    assert final["replaced"]["kept"] == ["collection 'Row': it also holds 1 item(s) added later"]
    assert "Flag" in _python(call, "__result__ = [o.name for o in bpy.data.collections['Row'].objects]")


def test_listed_placements_reject_bad_requests_and_changes_nothing(call, empty):
    _python(call, _RAMP)
    _python(call, _CONES)
    good = {"source": "Cone", "xy": [-5, 0]}
    _python(call, "bpy.context.scene.collection.objects.link(bpy.data.objects.new('Taken', None))\n__result__ = True")
    for arguments, message in (
        ({}, "Pass species to scatter at random, or placements"),
        ({"placements": [good], "species": [{"source": "Cone"}]}, "remove species"),
        ({"placements": [good], "clusters": {"count": 2, "radius": 3}}, "remove clusters"),
        ({"placements": [good], "min_spacing": 2}, "remove min_spacing"),
        ({"placements": [good], "area": {"box": [0, 0, 5, 5]}}, "remove area"),
        ({"placements": [{"source": "Nothing", "xy": [0, 0]}]}, r"placements\[1\].source 'Nothing' is neither"),
        ({"placements": [{"source": "Cone"}]}, r"placements\[1\].xy must be 2 numbers"),
        ({"placements": [{"source": "Cone", "xy": [0, 0], "pivot": "top"}]}, r"pivot must be origin or base"),
        ({"placements": [{"source": "Cone", "xy": [0, 0], "tilt": 1}]}, r"unknown keys \['tilt'\]"),
        ({"placements": [{"source": "Cone", "xy": [0, 0], "tilt_to_normal": 2}]}, r"tilt_to_normal must be a number"),
        ({"placements": [{"source": "Cone", "xy": [0, 0], "scale": 0}]}, r"scale must be a number"),
        ({"placements": [{**good, "name": "A"}, {**good, "name": "A"}]}, r"name 'A' is used twice"),
        ({"placements": [{**good, "name": "Taken"}]}, r"would be named 'Taken', which another object already has"),
        ({"placements": [{"source": "Cone", "xy": [900, 0], "name": "Taken"}]}, r"named 'Taken', which another"),
        ({"placements": [good] * 501}, "Invalid arguments for recipe scatter-on-surface. placements"),
        ({"placements": []}, "placements: \\[\\] should be non-empty"),
    ):
        _rejected(call, "scatter-on-surface", message, surface="Ramp", **arguments)
    assert _python(call, _INVENTORY)["collections"] == ["Grove"]  # no half-made collection anywhere


def test_five_hundred_listed_placements_fit_in_one_call(call, empty):
    _python(call, _RAMP)
    _python(call, _CONES)
    spots = [
        {"source": "Cone", "xy": [-25 + (index % 25) * 2.0, -13 + (index // 25) * 1.3], "pivot": "base"}
        for index in range(500)
    ]
    result = _place(call, placements=spots)
    assert result["requested"] == 500 and result["placed"] + sum(result["rejected"].values()) == 500
    rejected = sum(result["rejected"].values())
    assert len(result["placed_items"]) == min(result["placed"], 50) and len(result["rejected_items"]) == min(
        rejected, 50
    )
    assert result["placed"] > 50 and rejected > 50  # the grid crosses the ramp, so both lists are cut at 50
    assert result["placed_items"] and all(item["gap"] == pytest.approx(0, abs=1e-3) for item in result["placed_items"])
    assert any("Listing the first 50" in note for note in result["notes"])
    assert _python(call, "__result__ = len(bpy.data.collections['Spots'].objects)") == result["placed"]


def test_a_manual_copy_keeps_its_own_name_and_mesh(call, empty):
    _island(call, "Original")
    _python(
        call,
        """copy = bpy.data.objects["Original"].copy()
copy.data = copy.data.copy()
copy.name = "MyCopy"
bpy.context.scene.collection.objects.link(copy)
__result__ = True
""",
    )
    before = _python(call, _INVENTORY)
    _rejected(call, "terrain", "not made by terrain", name="MyCopy", on_exists="replace")
    assert _python(call, _INVENTORY) == before


def test_saving_an_ocean_can_relativize_its_cache_path_without_editing_it(call, empty, bridge):
    _run(call, "ocean-surface", resolution=16)
    project = str(bridge["tmp"] / "ocean.blend")
    call("project_save", filepath=project)
    call("project_open", filepath=project, discard_changes=True)
    rebuilt = _run(call, "ocean-surface", resolution=16, on_exists="replace")
    assert "object 'Ocean'" in rebuilt["replaced"]["removed"]

    _python(call, "bpy.data.objects['Ocean'].modifiers['Ocean'].filepath = '//another-cache'\n__result__ = True")
    _rejected(call, "ocean-surface", "edited after ocean-surface made it", resolution=16, on_exists="replace")
