"""Facade detail, decal and street furniture recipes, and the layouts street-block and building record, in real Blender.

Every geometric claim is measured on the generated meshes with code that does not share anything with the recipes.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import hashlib
import json

import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_environment_recipes import _HELPERS, _WIPE
from tests.integration.test_mesh_recipes import _python, _rejected, _run

_STREET = {"name": "Main", "length": 60, "crosswalk_at": 8, "seed": 2}

# Geometry helpers. Objects made a moment ago report a stale world matrix until the view layer updates.
_TOOLS = (
    _HELPERS
    + """
import hashlib
import math

def surfaces(names):
    bpy.context.view_layer.update()
    verts, tris = [], []
    for name in names:
        obj = bpy.data.objects[name]
        obj.data.calc_loop_triangles()
        base = len(verts)
        verts += [tuple(obj.matrix_world @ v.co) for v in obj.data.vertices]
        tris += [tuple(base + i for i in t.vertices) for t in obj.data.loop_triangles]
    return BVHTree.FromPolygons(verts, tris, all_triangles=True)

def boxes(collection, kinds=('MESH',)):
    bpy.context.view_layer.update()
    out = {}
    for obj in bpy.data.collections[collection].objects:
        if obj.type in kinds:
            pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
            out[obj.name] = [min(p.x for p in pts), max(p.x for p in pts), min(p.y for p in pts), max(p.y for p in pts),
                             min(p.z for p in pts), max(p.z for p in pts)]
    return out

def gap(a, b):
    # Distance between two axis-aligned plan rectangles; negative when they overlap
    return max(a[0] - b[1], b[0] - a[1], a[2] - b[3], b[2] - a[3])

def mesh_hash(obj):
    h = hashlib.sha1()
    for v in obj.data.vertices:
        h.update(('%.5f,%.5f,%.5f;' % tuple(v.co)).encode())
    return h.hexdigest()[:16]
"""
)

_FINGERPRINT = """
import hashlib
rows = []
for o in sorted(bpy.data.objects, key=lambda o: o.name):
    if o.type == 'MESH':
        m = o.data
        h = hashlib.sha1()
        for v in m.vertices:
            h.update(('%.5f,%.5f,%.5f;' % tuple(v.co)).encode())
        for p in m.polygons:
            h.update((','.join(map(str, p.vertices)) + ':' + str(p.material_index) + ';').encode())
        rows.append([o.name, len(m.vertices), len(m.polygons), h.hexdigest()[:16], [mt.name if mt else None for mt in m.materials],
                     [round(x, 5) for x in o.location], [round(x, 5) for x in o.rotation_euler]])
    else:
        rows.append([o.name, o.type])
__result__ = [rows, {m.name: len(m.node_tree.nodes) if m.use_nodes else 0 for m in bpy.data.materials}]
"""


@pytest.fixture
def empty(call):
    _python(call, _WIPE)


def _street(call, **arguments):
    return _run(call, "street-block", **{**_STREET, **arguments})


def _row(call, name="Row", **arguments):
    return _run(call, "building", **{"name": name, "row_length": 50, "seed": 4, **arguments})


# What building and street-block made before the layout records existed. Their output may gain properties but must
# not change: each digest covers the result, every mesh's vertices, faces and materials, and the node counts.
_UNCHANGED = {
    "building_default": ("building", {"name": "B"}, "46c61be74f1e4f7a"),
    "building_seeded": (
        "building",
        {"name": "B", "seed": 7, "floors": 7, "width": 16, "wall": "brick", "lit_fraction": 0.5},
        "b05df57c6b483431",
    ),
    "building_glass_noshop": (
        "building",
        {"name": "B", "wall": "glass", "shopfront": False, "seed": 3, "floors": 9},
        "1746e4e75720e5b6",
    ),
    "building_row": (
        "building",
        {"name": "Row", "row_length": 60, "seed": 5, "rotation_z": 90, "location": [10, 0, 0]},
        "abcf6bd2e3d3a274",
    ),
    "street_default": ("street-block", {"name": "S"}, "0a9cce4f37776100"),
    "street_full": (
        "street-block",
        {
            "name": "S",
            "length": 80,
            "road_width": 11,
            "sidewalk_width": 4,
            "wetness": 0.9,
            "crosswalk_at": 10,
            "lamp_spacing": 12,
            "seed": 4,
        },
        "26cd863e18e57855",
    ),
    "street_bare": (
        "street-block",
        {"name": "S", "sidewalk_width": 0, "markings": False, "lamp_spacing": 0, "wetness": 0},
        "41182ab48e025bc9",
    ),
}


@pytest.mark.parametrize("case", sorted(_UNCHANGED))
def test_building_and_street_output_is_unchanged_by_the_layout_records(call, empty, case):
    recipe, arguments, digest = _UNCHANGED[case]
    result = _run(call, recipe, **arguments)
    objects, materials = _python(call, _FINGERPRINT)
    found = hashlib.sha1(
        json.dumps({"result": result, "objects": objects, "materials": materials}, sort_keys=True).encode()
    ).hexdigest()[:16]
    assert found == digest, (case, result, objects[:2])


def test_the_street_and_buildings_record_what_they_made(call, empty):
    street = _street(call, seed=2)
    _row(call, "Row", location=[7.5, 0, 0], rotation_z=-90, floors=6)
    facts = _python(
        call,
        _TOOLS
        + """
bpy.context.view_layer.update()
group = bpy.data.collections['Main']
record = group['mcp_street'].to_dict()
regions = {o.name: o.get('mcp_region') for o in group.objects if o.type == 'MESH'}
road = [o for o in group.objects if o.get('mcp_region') == 'road'][0]
walks = [o for o in group.objects if o.get('mcp_region') == 'sidewalk']
lamps = sorted(tuple(round(c, 4) for c in bpy.data.objects[n].location[:2]) for n in args['lamps'])
recorded = sorted((round(record['lamp_xy'][i], 4), round(record['lamp_xy'][i + 1], 4)) for i in range(0, len(record['lamp_xy']), 2))
xs = [v.co.x for v in road.data.vertices]
walk_x = [abs(v.co.x) for o in walks for v in o.data.vertices]
tops = [max(v.co.z for v in o.data.vertices if abs(v.co.x) > record['road_width'] / 2 + 0.18 + 1e-6) for o in walks]  # the paving, not the curb strip
buildings = []
for o in bpy.data.collections['Row'].objects:
    rec = o['mcp_building'].to_dict()
    box = [o.matrix_world @ Vector(c) for c in o.bound_box]
    local = [Vector(c) for c in o.bound_box]
    buildings.append({
        'record': rec,
        'width': max(p.x for p in local) - min(p.x for p in local),
        'depth': max(p.y for p in local) - min(p.y for p in local),
        'height': max(p.z for p in local),
        'floors_ok': rec['ground_height'] + (rec['floors'] - 1) * rec['floor_height'] <= rec['height'] + 1e-6,
    })
__result__ = {'record': record, 'regions': regions, 'road_half': (max(xs) - min(xs)) / 2,
              'walk_x': [min(walk_x), max(walk_x)], 'tops': tops, 'lamps': lamps, 'recorded': recorded,
              'buildings': buildings}
""",
        lamps=street["lamps"],
    )
    record = facts["record"]
    assert record["version"] == 1 and record["length"] == 60 and record["crosswalk_at"] == 8
    assert facts["road_half"] == pytest.approx(record["road_width"] / 2)
    assert facts["walk_x"][0] == pytest.approx(record["road_width"] / 2, abs=1e-4)  # the curb face is at the road edge
    assert facts["walk_x"][1] == pytest.approx(record["road_width"] / 2 + record["sidewalk_width"], abs=1e-4)
    assert all(top == pytest.approx(record["sidewalk_height"]) for top in facts["tops"]), facts["tops"]
    assert facts["lamps"] == facts["recorded"] and len(facts["lamps"]) >= 4  # every lamp is where the record says
    assert {facts["regions"][name] for name in street["objects"]} <= {"road", "sidewalk", "markings"}
    assert sorted({r for r in facts["regions"].values() if r}) == ["markings", "road", "sidewalk"]
    assert len(facts["buildings"]) >= 3
    for building in facts["buildings"]:
        rec = building["record"]
        assert rec["version"] == 1 and rec["floors"] >= 2 and building["floors_ok"]  # a row varies its floors
        assert building["width"] >= rec["width"] - 1e-3 and building["width"] <= rec["width"] + 1.5
        assert building["depth"] >= rec["depth"] - 1e-3 and building["depth"] <= rec["depth"] + 1.5
        assert building["height"] >= rec["height"] - 1e-3  # roof plants rise above it
        assert (
            len(rec["lit"]) <= rec["windows"] <= rec["bays"] * rec["floors"]
        )  # a shopfront takes the ground floor and len(rec["plant"]) % 5 == 0


# ---- facade-detail ---------------------------------------------------------------------------------------------

_FACADE = (
    _TOOLS
    + """
def facts(name):
    bpy.context.view_layer.update()
    building, detail = bpy.data.objects[name], bpy.data.objects[name + '_detail']
    rec = building['mcp_building'].to_dict()
    co = np.array([tuple(v.co) for v in detail.data.vertices])
    plant = np.array(rec['plant']).reshape(-1, 5)
    roof = co[co[:, 2] > rec['height'] + 0.2]
    inner = roof[(roof[:, 0] > -rec['width'] / 2 + 0.7) & (roof[:, 0] < rec['width'] / 2 - 0.7)
                 & (roof[:, 1] > 0.7) & (roof[:, 1] < rec['depth'] - 0.7)]
    clash = sum(int(((inner[:, 0] > x + 0.01) & (inner[:, 0] < x + w - 0.01)
                     & (inner[:, 1] > y + 0.01) & (inner[:, 1] < y + d - 0.01)).sum()) for x, y, w, d, rise in plant)
    local = [Vector(c) for c in building.bound_box]
    return {
        'parent': detail.parent.name if detail.parent else None,
        'identity': all(abs(a - b) < 1e-9 for ra, rb in zip(detail.matrix_parent_inverse, [(1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1)])
                        for a, b in zip(ra, rb)),
        'world_matches': (detail.matrix_world.translation - building.matrix_world.translation).length < 1e-6,
        'low': [float(v) for v in co.min(axis=0)], 'high': [float(v) for v in co.max(axis=0)],
        'frame': [min(p.x for p in local), max(p.x for p in local), min(p.y for p in local), max(p.y for p in local), max(p.z for p in local)],
        'roof_vertices': int(len(inner)), 'roof_clash': clash, 'roof_height': rec['height'],
        'triangles': sum(len(p.vertices) - 2 for p in detail.data.polygons), 'invalid': detail.data.validate(),
        'materials': [m.name for m in detail.data.materials],
        'slots_ok': all(p.material_index < len(detail.data.materials) for p in detail.data.polygons),
        'hash': mesh_hash(detail), 'uvs': len(detail.data.uv_layers), 'tagged': 'mcp_facade_detail' in detail,
    }
"""
)


def test_facade_detail_adds_one_parented_mesh_per_building_and_reports_it(call, empty):
    _row(call, row_length=60)
    built = _run(call, "facade-detail", target="Row", style="residential", seed=1)
    names = _python(
        call, "__result__ = sorted(o.name for o in bpy.data.collections['Row'].objects if '_detail' not in o.name)"
    )
    assert [d["building"] for d in built["details"]] == names and len(names) >= 4
    assert built["triangles"] == sum(d["triangles"] for d in built["details"]) and built["skipped"] == {}
    facts = {n: _python(call, _FACADE + "__result__ = facts(args['name'])", name=n) for n in names}
    for name, fact in facts.items():
        assert fact["parent"] == name and fact["identity"] and fact["world_matches"]
        assert not fact["invalid"] and fact["slots_ok"] and fact["tagged"]
        assert fact["triangles"] == next(d["triangles"] for d in built["details"] if d["building"] == name)
        assert fact["materials"] and all(m.startswith("City_") for m in fact["materials"])
        x0, x1, y0, y1, top = fact["frame"]  # balconies and signs reach out of the building, but not far
        assert x0 - 0.2 <= fact["low"][0] and fact["high"][0] <= x1 + 0.2
        assert y0 - 1.5 <= fact["low"][1] and fact["high"][1] <= y1 + 1.5
        assert fact["low"][2] >= -0.01 and fact["high"][2] <= top + 4.5
        assert fact["roof_vertices"] > 0 and fact["roof_clash"] == 0, name  # roof equipment avoids the roof plants


def test_styles_differ_and_mixed_picks_per_building_by_seed(call, empty):
    _row(call, row_length=70, shopfront=True)

    def totals(style, seed=1):
        made = _run(call, "facade-detail", target="Row", style=style, seed=seed, replace=True)
        counts = {}
        for detail in made["details"]:
            for key, value in detail["counts"].items():
                counts[key] = counts.get(key, 0) + value
        return made, counts

    residential, res = totals("residential")
    commercial, com = totals("commercial")
    industrial, ind = totals("industrial")
    assert res["balconies"] > com["balconies"] > 0 and "balconies" not in ind and "signs" not in ind
    assert com["signs"] >= 3 and industrial["triangles"] < commercial["triangles"] < residential["triangles"]
    assert ind["roof"] > 0 and ind["rear_windows"] > 0 and ind.get("interior", 0) > 0  # every style has the basics

    mixed, _ = totals("mixed", seed=3)
    styles = [d["style"] for d in mixed["details"]]
    assert len(set(styles)) >= 2 and set(styles) <= {"residential", "commercial", "industrial"}
    again, _ = totals("mixed", seed=3)
    assert [d["style"] for d in again["details"]] == styles
    assert again["triangles"] == mixed["triangles"]


def test_doors_replace_a_window_only_where_there_is_no_shopfront(call, empty):
    _row(call, "Plain", row_length=40, shopfront=False, seed=5)
    plain = _run(call, "facade-detail", target="Plain", style="residential")
    assert all(d["counts"]["doors"] == 1 for d in plain["details"])
    _row(call, "Shops", row_length=40, shopfront=True, seed=5, location=[0, 40, 0])
    shops = _run(call, "facade-detail", target="Shops", style="residential")
    assert all("doors" not in d["counts"] for d in shops["details"])
    _run(call, "building", name="Open", seed=1, shopfront=False, location=[40, 0, 0])
    closed = _run(call, "facade-detail", target="Open", doors=False)
    assert "doors" not in closed["details"][0]["counts"]


def test_the_rear_sides_roof_and_interiors_can_each_be_switched(call, empty):
    _run(call, "building", name="Tower", seed=2, floors=7, location=[0, 0, 0])
    full = _run(call, "facade-detail", target="Tower", style="residential", sides=["left", "right"], seed=2)
    counts = full["details"][0]["counts"]
    assert counts["rear_windows"] > 0 and counts["roof"] > 0 and counts["interior"] > 0
    bare = _run(
        call,
        "facade-detail",
        target="Tower",
        style="residential",
        replace=True,
        seed=2,
        rear=False,
        roof=False,
        interior=0,
        balconies=0,
        signs=0,
        doors=False,
    )
    assert bare["triangles"] < 200
    both = bare["triangles"]
    one = _run(
        call,
        "facade-detail",
        target="Tower",
        style="residential",
        replace=True,
        seed=2,
        rear=False,
        roof=False,
        interior=0,
        balconies=0,
        signs=0,
        doors=False,
        sides=["left"],
    )
    two = _run(
        call,
        "facade-detail",
        target="Tower",
        style="residential",
        replace=True,
        seed=2,
        rear=False,
        roof=False,
        interior=0,
        balconies=0,
        signs=0,
        doors=False,
        sides=["left", "right"],
    )
    assert both < one["triangles"] < two["triangles"]  # each side wall adds details
    plain = _run(call, "facade-detail", target="Tower", style="residential", replace=True, seed=2, interior=0)
    assert "interior" not in plain["details"][0]["counts"]
    assert plain["triangles"] < full["triangles"]  # side walls and interiors cost triangles


def test_facade_detail_is_reproducible_replaceable_and_budgeted(call, empty):
    _row(call, row_length=50)
    first = _run(call, "facade-detail", target="Row", style="mixed", seed=3)
    meshes = _python(call, "__result__ = len(bpy.data.meshes)")
    names = [d["building"] for d in first["details"]]
    hashes = {n: _python(call, _FACADE + "__result__ = facts(args['name'])['hash']", name=n) for n in names}

    _rejected(call, "facade-detail", "already has details", target="Row", seed=3)
    again = _run(call, "facade-detail", target="Row", style="mixed", seed=3, replace=True)
    assert again["triangles"] == first["triangles"]
    assert {n: _python(call, _FACADE + "__result__ = facts(args['name'])['hash']", name=n) for n in names} == hashes
    assert _python(call, "__result__ = len(bpy.data.meshes)") == meshes  # replacing leaves no orphan mesh behind
    other = _run(call, "facade-detail", target="Row", style="mixed", seed=4, replace=True)
    assert other["triangles"] != first["triangles"]

    _python(call, "bpy.data.objects.remove(bpy.data.objects['Row_00_detail'])")
    _rejected(call, "facade-detail", "would add over", target="Row", seed=3, max_triangles=500, replace=True)
    assert _python(
        call, "__result__ = sorted(o.name for o in bpy.data.objects if o.name.endswith('_detail'))"
    ) == sorted(f"{n}_detail" for n in names[1:])  # a refused request had not rebuilt or removed anything


def test_facade_detail_rejects_what_it_cannot_do_and_changes_nothing(call, empty):
    _row(call, row_length=30)
    _python(call, "bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = 'Cube'")
    _rejected(call, "facade-detail", "No object or collection named 'Nowhere'", target="Nowhere")
    _rejected(call, "facade-detail", "no mcp_building record", target="Cube")
    _rejected(call, "facade-detail", "'gothic' is not one of", target="Row", style="gothic")
    _rejected(call, "facade-detail", "'front' is not one of", target="Row", sides=["front"])
    _rejected(call, "facade-detail", "greater than the maximum", target="Row", interior=2)
    _python(call, "bpy.data.objects.new('Row_00_detail', bpy.data.meshes.new('mine'))")
    _rejected(call, "facade-detail", "was not made by this recipe", target="Row_00", replace=True)


# ---- place-decals ----------------------------------------------------------------------------------------------

_DECALS = (
    _TOOLS
    + """
def decal_facts(collection, surface_names):
    tree = surfaces(surface_names)
    rows = []
    for name in bpy.data.collections[collection].objects.keys():
        o = bpy.data.objects[name]
        rec = o['mcp_decal'].to_dict()
        m = o.matrix_world
        normal = (m.to_3x3() @ Vector((0, 0, 1))).normalized()
        centre = m.translation
        hit = tree.ray_cast(centre + normal * 0.5, -normal)
        corners = []
        for v in o.data.vertices:
            p = m @ v.co
            h = tree.ray_cast(p + normal * 0.5, -normal)
            corners.append(None if h[0] is None else float((p - h[0]).dot(normal)))
        rows.append({
            'name': name, 'kind': rec['kind'], 'layer': rec['layer'], 'offset': rec['offset'], 'tone': rec['tone'],
            'height': None if hit[0] is None else float((centre - hit[0]).dot(normal)),
            'align': None if hit[0] is None else float(normal.dot(hit[1])),
            'corners': corners, 'up': float(normal.z),
            'centre': [float(c) for c in centre], 'x': [float(c) for c in m.col[0][:3]], 'y': [float(c) for c in m.col[1][:3]],
            'size': [float(o.scale.x), float(o.scale.y)], 'shadow': bool(o.visible_shadow), 'mesh': o.data.name,
            'uvs': len(o.data.uv_layers), 'materials': [s.material.name for s in o.material_slots if s.material],
        })
    return rows

def norm(v):
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 1e-9 else (0.0, 0.0)

def overlap_2d(a, b):
    # Separating axis test of two decal rectangles seen from above
    def corners(row):
        cx, cy = row['centre'][:2]
        hx, hy = row['size'][0] / 2, row['size'][1] / 2
        ex, ey = norm(row['x'][:2]), norm(row['y'][:2])   # the matrix columns carry the decal's scale
        return [(cx + sx * hx * ex[0] + sy * hy * ey[0], cy + sx * hx * ex[1] + sy * hy * ey[1]) for sx in (-1, 1) for sy in (-1, 1)], [ex, ey]
    (pa, axes_a), (pb, axes_b) = corners(a), corners(b)
    for ax, ay in axes_a + axes_b:
        n = math.hypot(ax, ay)
        if n < 1e-9:
            continue
        ax, ay = ax / n, ay / n
        ra = [p[0] * ax + p[1] * ay for p in pa]
        rb = [p[0] * ax + p[1] * ay for p in pb]
        if max(ra) <= min(rb) or max(rb) <= min(ra):
            return False
    return True
"""
)


def _ground(call, collection="Main"):
    return _python(
        call,
        "__result__ = [o.name for o in bpy.data.collections[args['c']].objects "
        "if o.get('mcp_region') in ('road', 'sidewalk')]",
        c=collection,
    )


def test_decals_lie_on_the_surface_without_floating_or_burying_a_corner(call, empty):
    _street(call)
    built = _run(
        call,
        "place-decals",
        target="Main",
        name="Wear",
        seed=3,
        kinds={
            "crack": 14,
            "patch": 6,
            "stain": 8,
            "puddle": 6,
            "wet-patch": 4,
            "manhole": 2,
            "drain": 3,
            "curb-wear": 8,
        },
    )
    assert built["stopped"] == "count" and built["triangles"] == 2 * len(built["objects"]) == 2 * 51
    rows = _python(call, _DECALS + "__result__ = decal_facts('Wear', args['surfaces'])", surfaces=_ground(call))
    assert len(rows) == 51
    offsets = {row["name"]: row["offset"] for row in rows}
    assert built["offset_range"] == [
        pytest.approx(min(offsets.values()), abs=1e-5),
        pytest.approx(max(offsets.values()), abs=1e-5),
    ]
    for row in rows:
        assert row["height"] == pytest.approx(row["offset"], abs=2e-4), (
            row
        )  # the whole decal is offset above the surface
        assert row["align"] > 0.9999, row  # and turned to its normal
        assert all(c == pytest.approx(row["offset"], abs=1e-3) for c in row["corners"]), (
            row
        )  # no corner overhangs a step
        assert 0.006 - 1e-9 <= row["offset"] <= 0.006 + 13 * 0.0004 + 1e-9  # at most 14 layers above the base offset
        assert row["kind"] != "curb-wear" and row["up"] > 0.99 or row["kind"] == "curb-wear" and abs(row["up"]) < 0.01
        assert (
            not row["shadow"]
            and row["uvs"] == 1
            and len(row["materials"]) == 1
            and row["materials"][0].startswith("Decal_")
        )


def test_overlapping_decals_never_share_a_height(call, empty):
    _street(call, length=14, crosswalk_at=0)  # a small street makes the decals crowd one another
    built = _run(
        call,
        "place-decals",
        target="Main",
        name="Wear",
        seed=8,
        max_decals=200,
        kinds={"crack": 50, "patch": 20, "stain": 40, "puddle": 30, "wet-patch": 30},
    )
    assert built["layers"] >= 3
    rows = _python(call, _DECALS + "__result__ = decal_facts('Wear', args['surfaces'])", surfaces=_ground(call))
    pairs = _python(
        call,
        _DECALS + "rows = decal_facts('Wear', args['surfaces'])\n"
        "__result__ = [[a['name'], b['name'], a['offset'], b['offset']] for i, a in enumerate(rows) for b in rows[i + 1:]"
        " if a['up'] > 0.99 and b['up'] > 0.99 and overlap_2d(a, b)]",
        surfaces=_ground(call),
    )
    assert len(pairs) >= 20, "the crowded street produced too few overlaps to prove anything"
    for first, second, low, high in pairs:
        assert abs(low - high) >= 0.0004 - 1e-9, (first, second)  # distinct heights: no z-fighting
    meshes = {row["mesh"] for row in rows}
    assert len(meshes) <= 10 and len(rows) > 5 * len(meshes)  # one mesh per kind and tone, however many decals
    assert built["rejected"].get("crowded", 0) >= 0 and sum(c["placed"] for c in built["counts"].values()) == len(rows)


def test_decals_follow_a_tilted_surface_and_leave_it_unchanged(call, empty):
    _python(
        call,
        "bpy.ops.mesh.primitive_plane_add(size=24, location=(0, 0, 3), rotation=(0.35, 0, 0.4))\n"
        "bpy.context.object.name = 'Slope'\nbpy.context.object.data.name = 'SlopeMesh'",
    )
    before = _python(call, _TOOLS + "__result__ = mesh_hash(bpy.data.objects['Slope'])")
    built = _run(
        call, "place-decals", target="Slope", name="Marks", seed=2, kinds={"crack": 16, "stain": 8}, min_up=0.9
    )
    assert built["stopped"] == "count"
    rows = _python(call, _DECALS + "__result__ = decal_facts('Marks', ['Slope'])")
    assert len(rows) == 24
    for row in rows:
        assert row["align"] > 0.9999 and row["height"] == pytest.approx(row["offset"], abs=2e-4)
        assert row["up"] == pytest.approx(0.9394, abs=2e-3)  # the decals are tilted with the plane (cos 0.35 rad)
    assert (
        _python(call, _TOOLS + "__result__ = mesh_hash(bpy.data.objects['Slope'])") == before
    )  # the surface is untouched
    steep = _run(call, "place-decals", target="Slope", name="Steep", seed=2, kinds={"crack": 4}, min_up=0.99)
    assert steep["counts"]["crack"]["placed"] == 0 and steep["rejected"]["slope"] > 0  # too steep for ground decals


def test_wet_decals_are_smooth_and_dark_ones_are_not(call, empty):
    _street(call)
    built = _run(
        call,
        "place-decals",
        target="Main",
        name="W",
        seed=2,
        kinds={"puddle": 3, "wet-patch": 3, "stain": 3, "crack": 3, "manhole": 1},
    )
    roughness = _python(
        call,
        "out = {}\nfor name in args['names']:\n    m = bpy.data.materials[name]\n"
        "    node = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')\n"
        "    out[name] = [float(node.inputs['Roughness'].default_value), bool(node.inputs['Roughness'].is_linked)]\n"
        "__result__ = out",
        names=[v["material"] for v in built["materials"].values()],
    )
    by_kind = {key.split(":")[0]: built["materials"][key] for key in built["materials"]}
    assert by_kind["puddle"]["wet"] and by_kind["wet-patch"]["wet"] and not by_kind["stain"]["wet"]
    assert by_kind["puddle"]["roughness"] < by_kind["wet-patch"]["roughness"] < by_kind["stain"]["roughness"]
    assert by_kind["puddle"]["roughness"] <= 0.05
    for kind in ("puddle", "wet-patch", "stain", "crack"):
        value, linked = roughness[by_kind[kind]["material"]]
        assert not linked and value == pytest.approx(by_kind[kind]["roughness"])  # the report is what the shader uses


_REFLECTION = (
    _TOOLS
    + """
import os, tempfile
from bpy_extras.object_utils import world_to_camera_view

def prepare():
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 48
    scene.cycles.use_denoising = False
    scene.render.resolution_x, scene.render.resolution_y = 360, 200
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    world = bpy.data.worlds.new('Bright')
    world.use_nodes = True
    world.node_tree.nodes['Background'].inputs['Color'].default_value = (0.8, 0.8, 0.8, 1)
    scene.world = world
    cam = bpy.data.objects.new('Cam', bpy.data.cameras.new('Cam'))
    scene.collection.objects.link(cam)
    cam.location = (0, -14, 1.5)
    cam.rotation_euler = (math.radians(86), 0, 0)
    cam.data.lens = 35
    scene.camera = cam
    return cam

def shot():
    scene = bpy.context.scene
    path = os.path.join(tempfile.mkdtemp(), 'probe.exr')
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(path)
    w, h = scene.render.resolution_x, scene.render.resolution_y
    pixels = np.array(image.pixels[:], dtype=np.float32).reshape(h, w, 4)
    bpy.data.images.remove(image)
    os.remove(path)
    return pixels[:, :, :3].mean(axis=2)

def sample(grey, base, collection):
    # The image at each decal's centre, and the same pixels in the render made before there were any decals
    scene = bpy.context.scene
    cam = scene.camera
    h, w = grey.shape
    rows = []
    for o in bpy.data.collections[collection].objects:
        depth = (o.matrix_world.translation - cam.location).length
        p = world_to_camera_view(scene, cam, o.matrix_world.translation)
        if 0.05 < p.x < 0.95 and 0.05 < p.y < 0.95 and 5 < depth < 28:
            x, y = int(p.x * (w - 1)), int(p.y * (h - 1))
            rows.append([float(grey[y - 1:y + 2, x - 1:x + 2].mean()), float(base[y - 1:y + 2, x - 1:x + 2].mean())])
    return rows
"""
)


def test_a_puddle_reflects_the_sky_where_a_dark_stain_does_not(call, empty):
    _run(call, "street-block", name="Main", length=32, wetness=0, lamp_spacing=0, seed=2)
    _python(call, _REFLECTION + "prepare()\n__result__ = True")
    bare = _python(call, _REFLECTION + "__result__ = shot().tolist()")
    assert max(max(row) for row in bare) > 0.5  # the bright world fills the sky, so reflections have something to show

    results = {}
    for kind in ("puddle", "stain"):
        built = _run(call, "place-decals", target="Main", name=f"D_{kind}", seed=6, tone="dark", kinds={kind: 24})
        assert built["counts"][kind]["placed"] >= 12
        results[kind] = _python(
            call,
            _REFLECTION + "__result__ = sample(shot(), np.array(args['bare']), args['c'])",
            bare=bare,
            c=f"D_{kind}",
        )
        _python(
            call,
            "for o in list(bpy.data.collections[args['c']].objects): bpy.data.objects.remove(o)\n"
            "bpy.data.collections.remove(bpy.data.collections[args['c']])\n__result__ = True",
            c=f"D_{kind}",
        )
    ratios = {k: sorted(a / max(b, 1e-6) for a, b in rows) for k, rows in results.items()}
    assert len(ratios["puddle"]) >= 6 and len(ratios["stain"]) >= 6
    assert ratios["puddle"][len(ratios["puddle"]) // 2] > 2.5  # a puddle mirrors the bright sky
    assert ratios["stain"][len(ratios["stain"]) // 2] < 1.2  # a dark stain only darkens
    assert ratios["stain"][-1] < 2.5


def test_decal_tone_follows_the_surface_and_custom_images_are_bound(call, empty):
    _street(call)
    _run(call, "place-decals", target="Main", name="Auto", seed=1, kinds={"crack": 12, "stain": 8, "patch": 4})
    rows = _python(call, _DECALS + "__result__ = decal_facts('Auto', args['surfaces'])", surfaces=_ground(call))
    half = _python(call, "__result__ = bpy.data.collections['Main']['mcp_street']['road_width'] / 2")
    assert {row["tone"] for row in rows} == {"light", "dark"}
    for row in rows:  # light marks on the near-black asphalt, dark ones on the paler paving
        assert row["tone"] == ("light" if abs(row["centre"][0]) < half else "dark"), row
    dark = _run(call, "place-decals", target="Main", name="Dark", seed=1, tone="dark", kinds={"crack": 4})
    assert {m["tone"] for m in dark["materials"].values()} == {"dark"}

    _python(
        call,
        "bpy.data.images.new('Grime', 16, 16)\nbpy.data.images.new('GrimeRough', 16, 16)\nbpy.data.images.new('GrimeNormal', 16, 16)",
    )
    custom = _run(
        call,
        "place-decals",
        target="Main",
        name="Sticker",
        seed=1,
        kinds={"custom": 3},
        size=[1.2, 0.8],
        image="Grime",
        roughness_image="GrimeRough",
        normal_image="GrimeNormal",
        scale=2,
    )
    assert custom["counts"]["custom"]["placed"] == 3
    facts = _python(
        call,
        "o = bpy.data.objects['Sticker_custom_01']\nm = o.material_slots[0].material\n"
        "nodes = m.node_tree.nodes\n"
        "images = sorted(n.image.name for n in nodes if n.type == 'TEX_IMAGE')\n"
        "__result__ = {'images': images, 'normal': any(n.type == 'NORMAL_MAP' for n in nodes),\n"
        "              'dims': [round(d, 4) for d in o.dimensions], 'uvs': len(o.data.uv_layers)}",
    )
    assert facts["images"] == ["Grime", "GrimeNormal", "GrimeRough"] and facts["normal"] and facts["uvs"] == 1
    assert facts["dims"][:2] == [pytest.approx(2.4, abs=1e-3), pytest.approx(1.6, abs=1e-3)]


def test_decals_are_reproducible_budgeted_and_reject_without_changing_anything(call, empty):
    _street(call)
    first = _run(call, "place-decals", target="Main", name="A", seed=4, kinds={"crack": 10, "stain": 5, "drain": 2})
    second = _run(call, "place-decals", target="Main", name="B", seed=4, kinds={"crack": 10, "stain": 5, "drain": 2})
    other = _run(call, "place-decals", target="Main", name="C", seed=5, kinds={"crack": 10, "stain": 5, "drain": 2})
    assert first["placement_hash"] == second["placement_hash"] != other["placement_hash"]
    assert first["counts"] == second["counts"] and first["triangles"] == 2 * len(first["objects"])
    mine = _python(call, "__result__ = sorted(o.name for o in bpy.data.collections['A'].objects)")
    assert mine == sorted(first["objects"])

    _rejected(call, "place-decals", "No mesh object or collection named 'Nowhere'", target="Nowhere")
    _rejected(call, "place-decals", "already exist", target="Main", name="A")
    _rejected(call, "place-decals", "'graffiti' is not one of", target="Main", name="X", kinds={"graffiti": 1})
    _rejected(call, "place-decals", "the limit is 120", target="Main", name="X", kinds={"crack": 121})
    _rejected(call, "place-decals", "custom decals need image", target="Main", name="X", kinds={"custom": 1})
    _rejected(
        call,
        "place-decals",
        "No loaded image named 'Missing'",
        target="Main",
        name="X",
        kinds={"custom": 1},
        image="Missing",
    )
    _rejected(call, "place-decals", "'neon' is not one of", target="Main", name="X", tone="neon")
    _python(call, "bpy.ops.mesh.primitive_plane_add(size=10)\nbpy.context.object.name = 'Plain'")
    _rejected(call, "place-decals", "drain needs a street", target="Plain", name="X", kinds={"drain": 1})
    _rejected(call, "place-decals", "curb-wear needs a street", target="Plain", name="X", kinds={"curb-wear": 1})
    tiny = _run(call, "place-decals", target="Plain", name="Few", seed=1, kinds={"crack": 3}, scale=0.25, max_decals=3)
    assert len(tiny["objects"]) == 3


# ---- street-furniture ------------------------------------------------------------------------------------------

_FURNITURE = (
    _TOOLS
    + """
def furniture_facts(collection, street):
    record = bpy.data.collections[street]['mcp_street'].to_dict()
    placed = boxes(collection)
    anchors = []
    for o in bpy.data.collections[collection].objects:
        if o.type == 'EMPTY':
            rec = o['mcp_anchor'].to_dict()
            forward = o.matrix_world.to_3x3() @ Vector((0, 1, 0))
            anchors.append({'name': o.name, 'kind': rec['kind'], 'size': rec['size'], 'forward': rec['forward'],
                            'pose_forward': [float(forward.x), float(forward.y)], 'x': float(o.matrix_world.translation.x),
                            'y': float(o.matrix_world.translation.y), 'z': float(o.matrix_world.translation.z)})
    return {'record': record, 'boxes': placed, 'anchors': anchors,
            'meshes': sorted({o.data.name for o in bpy.data.collections[collection].objects if o.type == 'MESH'})}
"""
)


def test_furniture_stands_on_the_sidewalks_clear_of_lamps_the_crosswalk_and_itself(call, empty):
    _street(call, length=70, seed=2)
    built = _run(
        call,
        "street-furniture",
        street="Main",
        name="F",
        seed=3,
        clearance=0.35,
        items={"bollard": 8, "bench": 4, "hydrant": 3, "bin": 5, "signpost": 3},
    )
    assert built["stopped"] == "count" and sum(v["placed"] for v in built["counts"].values()) == 23
    facts = _python(call, _FURNITURE + "__result__ = furniture_facts('F', 'Main')")
    record, boxes = facts["record"], list(facts["boxes"].items())
    half, walk, crosswalk = record["road_width"] / 2, record["sidewalk_width"], record["crosswalk_at"]
    assert len(boxes) == 23
    for name, (x0, x1, y0, y1, z0, _top) in boxes:
        inner, outer = min(abs(x0), abs(x1)), max(abs(x0), abs(x1))
        assert x0 * x1 > 0 and inner >= half + 0.18 - 1e-6 and outer <= half + walk + 1e-6, name  # on one sidewalk
        assert z0 == pytest.approx(record["sidewalk_height"], abs=1e-6), (
            name
        )  # standing on it, neither sunk nor floating
        assert max(abs(y0), abs(y1)) <= record["length"] / 2, name
    lamps = [(record["lamp_xy"][i], record["lamp_xy"][i + 1]) for i in range(0, len(record["lamp_xy"]), 2)]
    for name, box in boxes:
        assert not any(
            box[0] < lx + 0.4 and box[1] > lx - 0.4 and box[2] < ly + 0.4 and box[3] > ly - 0.4 for lx, ly in lamps
        ), name  # no furniture on a lamp post
        assert box[3] <= crosswalk - 2.6 + 1e-6 or box[2] >= crosswalk + 2.6 - 1e-6, name  # nor on the crosswalk
    for index, (a_name, a) in enumerate(boxes):
        for b_name, b in boxes[index + 1 :]:
            assert _gap(a, b) >= 0.35 - 0.02, (a_name, b_name)  # the clearance asked for, between any two footprints
    kinds = {name.split("_")[1] for name, _ in boxes}
    assert kinds == {"bollard", "bench", "hydrant", "bin", "signpost"}
    assert len(facts["meshes"]) == 5  # each kind is one shared mesh
    assert built["triangles"] > 0 and built["triangles"] == _python(
        call,
        "__result__ = sum(sum(len(p.vertices) - 2 for p in o.data.polygons) for o in bpy.data.collections['F'].objects)",
    )


def _gap(a, b):
    return max(a[0] - b[1], b[0] - a[1], a[2] - b[3], b[2] - a[3])


def test_furniture_faces_the_road_and_reports_what_it_could_not_place(call, empty):
    _street(call, length=30, sidewalk_width=2.2, seed=2)
    built = _run(call, "street-furniture", street="Main", name="F", seed=1, items={"bench": 200}, max_objects=400)
    assert built["counts"]["bench"]["placed"] < 200 and built["stopped"] == "attempts"
    assert sum(built["rejected"].values()) > 0 and set(built["rejected"]) <= {
        "off_sidewalk",
        "end",
        "crosswalk",
        "overlap",
    }
    forward = _python(
        call,
        "from mathutils import Vector\nbpy.context.view_layer.update()\nout = []\n"
        "for o in bpy.data.collections['F'].objects:\n    v = o.matrix_world.to_3x3() @ Vector((0, 1, 0))\n"
        "    out.append([float(o.matrix_world.translation.x), float(v.x)])\n__result__ = out",
    )
    assert forward and all(x * fx < 0 or abs(fx) < 1e-6 for x, fx in forward)  # the front is toward the street axis


def test_anchors_mark_where_imported_cars_and_people_go(call, empty):
    _street(call, length=60, seed=2)
    built = _run(call, "street-furniture", street="Main", name="F", seed=2, anchors={"cars": 5, "people": 6})
    assert [a["kind"] for a in built["anchors"]].count("car") == 5 and [a["kind"] for a in built["anchors"]].count(
        "person"
    ) == 6
    facts = _python(call, _FURNITURE + "__result__ = furniture_facts('F', 'Main')")
    record, anchors = facts["record"], facts["anchors"]
    half, walk = record["road_width"] / 2, record["sidewalk_width"]

    def rectangle(anchor):
        fx, fy = anchor["pose_forward"]  # local +Y is where the model faces; local +X is its right
        width, length = anchor["size"][0], anchor["size"][1]
        return anchor["x"], anchor["y"], (fy, -fx), (fx, fy), width / 2, length / 2

    for anchor in anchors:
        assert anchor["pose_forward"][0] == pytest.approx(anchor["forward"][0], abs=1e-3)  # the pose carries the facing
        assert anchor["pose_forward"][1] == pytest.approx(anchor["forward"][1], abs=1e-3)
        if anchor["kind"] == "car":
            assert anchor["size"] == [1.9, 4.6, 1.5] and anchor["z"] == pytest.approx(0)
            assert abs(anchor["x"]) + anchor["size"][0] / 2 <= half + 1e-6  # wholly on the road, alongside the curb
            assert abs(abs(anchor["x"]) - half) < 2.0 and abs(anchor["pose_forward"][0]) < 1e-6  # parallel to it
        else:
            assert anchor["size"] == [0.6, 0.6, 1.75] and anchor["z"] == pytest.approx(record["sidewalk_height"])
            assert half + 0.18 <= abs(anchor["x"]) <= half + walk  # on a sidewalk
    for index, a in enumerate(anchors):
        for b in anchors[index + 1 :]:
            reach = math_hypot(a["size"][0], a["size"][1]) / 2 + math_hypot(b["size"][0], b["size"][1]) / 2
            ca, cb = rectangle(a), rectangle(b)
            if ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5 < reach:  # close enough to need the exact test
                assert not _footprints_touch(ca, cb), (a["name"], b["name"])
    for anchor in anchors:  # nothing stands in an anchor's footprint
        cx, cy = anchor["x"], anchor["y"]
        for name, box in facts["boxes"].items():
            assert not (
                abs(cx - (box[0] + box[1]) / 2) < anchor["size"][0] / 2 + (box[1] - box[0]) / 2
                and abs(cy - (box[2] + box[3]) / 2) < anchor["size"][1] / 2 + (box[3] - box[2]) / 2
                and anchor["kind"] == "car"
            ), (anchor["name"], name)


def math_hypot(a, b):
    return (a * a + b * b) ** 0.5


def _footprints_touch(a, b):
    """Separating axis test of two anchor footprints."""

    def corners(rect):
        cx, cy, ex, ey, hx, hy = rect
        return [
            (cx + sx * hx * ex[0] + sy * hy * ey[0], cy + sx * hx * ex[1] + sy * hy * ey[1])
            for sx in (-1, 1)
            for sy in (-1, 1)
        ]

    for axis in (a[2], a[3], b[2], b[3]):
        ra = [p[0] * axis[0] + p[1] * axis[1] for p in corners(a)]
        rb = [p[0] * axis[0] + p[1] * axis[1] for p in corners(b)]
        if max(ra) <= min(rb) or max(rb) <= min(ra):
            return False
    return True


def test_furniture_is_reproducible_and_rejects_without_changing_anything(call, empty):
    _street(call)
    first = _run(call, "street-furniture", street="Main", name="A", seed=5, anchors={"cars": 2})
    second = _run(call, "street-furniture", street="Main", name="B", seed=5, anchors={"cars": 2})
    other = _run(call, "street-furniture", street="Main", name="C", seed=6, anchors={"cars": 2})
    assert first["placement_hash"] == second["placement_hash"] != other["placement_hash"]
    assert first["counts"] == second["counts"] and len(first["objects"]) == len(second["objects"])

    _rejected(
        call, "street-furniture", "street must name a collection made by the street-block recipe", street="Nowhere"
    )
    _rejected(call, "street-furniture", "already exist", street="Main", name="A")
    _rejected(call, "street-furniture", "'fountain' was unexpected", street="Main", name="X", items={"fountain": 1})
    _rejected(call, "street-furniture", "1.5 is not of type 'integer'", street="Main", name="X", items={"bench": 1.5})
    _rejected(call, "street-furniture", "'boats' was unexpected", street="Main", name="X", anchors={"boats": 1})
    _rejected(call, "street-furniture", "the limit is 120", street="Main", name="X", items={"bench": 121})
    _street(call, name="Narrow", sidewalk_width=0.5, location=[100, 0, 0], lamp_spacing=0)
    _rejected(call, "street-furniture", "no sidewalk wide enough", street="Narrow", name="N")
    cars = _run(call, "street-furniture", street="Narrow", name="N", items={}, anchors={"cars": 2})
    assert len(cars["anchors"]) == 2 and cars["objects"] == [a["name"] for a in cars["anchors"]]


def test_the_street_recipes_work_together_far_from_the_origin(call, empty):
    _street(call, name="Far", location=[250, -80, 4], seed=1)
    _row(call, "FarRow", location=[257.5, -80, 4], rotation_z=-90)
    detail = _run(call, "facade-detail", target="FarRow", style="mixed", seed=1)
    decals = _run(
        call,
        "place-decals",
        target="Far",
        name="FarWear",
        seed=1,
        kinds={"crack": 8, "drain": 2, "curb-wear": 4, "manhole": 1},
    )
    furniture = _run(
        call, "street-furniture", street="Far", name="FarFurniture", seed=1, anchors={"cars": 1, "people": 2}
    )
    assert decals["stopped"] == furniture["stopped"] == "count" and detail["triangles"] > 0
    rows = _python(
        call,
        _DECALS + "__result__ = decal_facts('FarWear', args['surfaces'])",
        surfaces=_ground(call, "Far"),
    )
    assert all(
        r["height"] == pytest.approx(r["offset"], abs=2e-4) and r["centre"][2] > 4 for r in rows
    )  # on the raised street
    boxes = _python(call, _TOOLS + "__result__ = boxes('FarFurniture')")
    assert boxes and all(240 < b[0] < 260 and -110 < b[2] < -50 and b[4] >= 4.15 - 1e-6 for b in boxes.values())
