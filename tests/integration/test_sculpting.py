"""Sculpting recipes against a real Blender: sequential edits, isolation, symmetry, layers, budgets and quality.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from blender_mcp_server.headless import HeadlessBlenderExecutor
from blender_mcp_server.recipes import get_recipe
from tests.integration.test_blender_bridge import BLENDER, bridge, call, pytestmark  # noqa: F401
from tests.integration.test_mesh_recipes import _python, _rejected, _run, _volume

_GRID = """
import bmesh
def grid(name, heights, x, cells=40):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    uv = bm.loops.layers.uv.new('UVMap')
    for z in heights:
        made = bmesh.ops.create_grid(bm, x_segments=cells, y_segments=cells, size=1.0)['verts']
        bmesh.ops.translate(bm, verts=made, vec=(0, 0, z))
    for face in bm.faces:
        for loop in face.loops:
            loop[uv].uv = (loop.vert.co.x / 2 + 0.5, loop.vert.co.y / 2 + 0.5)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = (x, 140, 0)
    obj.vertex_groups.new(name='left').add([v.index for v in mesh.vertices if v.co.x < 0], 1.0, 'REPLACE')
    return obj.name

__result__ = grid(args['name'], args.get('heights', [0.0]), args['x'])
"""

_COORDS = """
obj = bpy.data.objects[args['name']]
keys = obj.data.shape_keys
if keys:
    mixed = obj.shape_key_add(name='probe', from_mix=True)
    positions = [list(item.co) for item in mixed.data]
    obj.shape_key_remove(mixed)
else:
    positions = [list(v.co) for v in obj.data.vertices]
basis = [list(item.co) for item in keys.reference_key.data] if keys else positions
__result__ = {'mix': positions, 'basis': basis, 'keys': [k.name for k in keys.key_blocks] if keys else []}
"""


def _grid(call, name, x, heights=(0.0,)):
    return _python(call, _GRID, name=name, x=x, heights=list(heights))


def _coords(call, name):
    return _python(call, _COORDS, name=name)


def _top(positions):
    return max(p[2] for p in positions)


def _distance(p, q):
    return max(abs(x - y) for x, y in zip(p, q, strict=True))


def _same(a, b, tolerance=1e-5):
    return len(a) == len(b) and all(_distance(p, q) <= tolerance for p, q in zip(a, b, strict=True))


_DAB = {"path": [[0, 0, 0]], "radius": 0.4, "strength": 0.1}


def test_sequential_strokes_build_on_the_visible_shape_without_counting_it_twice(call):
    _grid(call, "SQ", 0)
    first = _run(call, "sculpt-stroke", object="SQ", **_DAB)
    assert first["layer"] == "Sculpt" and abs(first["max_displacement"] - 0.1) < 1e-3
    _run(call, "sculpt-stroke", object="SQ", **_DAB)
    assert abs(_top(_coords(call, "SQ")["mix"]) - 0.2) < 2e-3  # the same layer accumulates
    before = _coords(call, "SQ")
    # A second layer and a smoothing key start from what is visible, and add only their own change.
    _run(call, "sculpt-stroke", object="SQ", layer="Second", path=[[0.5, 0, 0]], radius=0.2, strength=0.05)
    _run(call, "surface-displace", object="SQ", smooth={"iterations": 4}, key_name="Smooth")
    after = _coords(call, "SQ")
    assert 0.1 < _top(after["mix"]) < _top(before["mix"]), "smoothing lowers the bump instead of stacking on it"
    assert _same(after["basis"], before["basis"]) and after["keys"] == ["Basis", "Sculpt", "Second", "Smooth"]
    _run(call, "deform-region", object="SQ", center=[0, 0, 0.1], radius=0.5, translate=[0, 0, 0.1])
    raised = _coords(call, "SQ")["mix"]
    assert abs(_top(raised) - _top(after["mix"])) < 0.11
    preview = _run(call, "sculpt-stroke", object="SQ", dry_run=True, **_DAB)
    assert preview["layer"] is None and preview["affected"] > 0 and _same(_coords(call, "SQ")["mix"], raised)


def test_layers_preview_merge_commit_and_discard_keep_the_shape(call):
    _grid(call, "BAS", 2)
    _rejected(call, "sculpt-stroke", "base shape", object="BAS", layer="Basis", **_DAB)
    _grid(call, "LY", 3)
    _run(call, "sculpt-stroke", object="LY", layer="A", **_DAB)
    _run(call, "sculpt-stroke", object="LY", layer="B", path=[[0.6, 0, 0]], radius=0.3, strength=0.05)
    _run(call, "sculpt-stroke", object="LY", layer="C", path=[[-0.6, 0, 0]], radius=0.3, strength=0.07)
    full = _coords(call, "LY")["mix"]
    _rejected(call, "sculpt-stroke", "is the Basis", object="LY", layer="Basis", **_DAB)
    listed = _run(call, "sculpt-layer", object="LY")
    assert [entry["name"] for entry in listed["layers"]] == ["A", "B", "C"]
    _run(call, "sculpt-layer", object="LY", action="set", layers=["A"], value=0.5)
    assert abs(_top(_coords(call, "LY")["mix"]) - 0.07) < 2e-3
    _run(call, "sculpt-layer", object="LY", action="set", layers=["A"], mute=True)
    _rejected(call, "sculpt-layer", "would be lost", object="LY", action="commit", layers=["A"])
    _run(call, "sculpt-layer", object="LY", action="set", layers=["A"], value=1.0, mute=False)
    _run(call, "sculpt-layer", object="LY", action="merge", layers=["A", "B"], name="AB")
    assert _same(_coords(call, "LY")["mix"], full)
    committed = _run(call, "sculpt-layer", object="LY", action="commit", layers=["AB"])
    state = _coords(call, "LY")
    assert _same(state["mix"], full) and state["keys"] == ["Basis", "C"] and committed["shape_keys"] == 2
    assert abs(_top(state["basis"]) - 0.1) < 2e-3
    discarded = _run(call, "sculpt-layer", object="LY", action="discard", layers=["C"])
    assert discarded["shape_keys"] == 0 and abs(min(p[2] for p in _coords(call, "LY")["mix"])) < 1e-6
    _rejected(call, "sculpt-layer", "no layers", object="LY", action="commit", layers=["C"])


def test_surface_distance_keeps_brushes_off_nearby_unconnected_surfaces(call):
    # Two sheets 0.05 apart, like lips: a brush on the lower one must not move the upper one.
    _grid(call, "ISO", 6, heights=(0.0, 0.05))
    start = _coords(call, "ISO")["mix"]
    upper = [i for i, p in enumerate(start) if p[2] > 0.025]

    def moved_upper(recipe, **arguments):
        _run(call, recipe, object="ISO", **arguments)
        now = _coords(call, "ISO")["mix"]
        count = sum(1 for i in upper if _distance(now[i], start[i]) > 1e-6)
        _python(call, "bpy.data.objects['ISO'].shape_key_clear()")
        return count

    dab = {"path": [[0, 0, 0]], "radius": 0.3, "strength": -0.02, "brush": "draw"}
    assert moved_upper("sculpt-stroke", **dab) == 0
    assert moved_upper("sculpt-stroke", distance="straight", **dab) > 0
    pull = {"center": [0, 0, 0], "radius": 0.3, "translate": [0, 0, -0.02]}
    assert moved_upper("deform-region", distance="surface", **pull) == 0
    assert moved_upper("deform-region", **pull) > 0
    noise = {"displace": {"amount": 0.02}}
    mask = {"center": [0, 0, 0], "radius": 0.3}
    assert moved_upper("surface-displace", mask={"type": "geodesic", **mask}, **noise) == 0
    assert moved_upper("surface-displace", mask={"type": "sphere", **mask}, **noise) > 0


def test_strokes_are_independent_of_point_density_and_keep_symmetry(call):
    for name, x, path in (
        ("PDA", 9, [[-0.5, 0.2, 0], [0.5, 0.2, 0]]),
        ("PDB", 12, [[-0.5, 0.2, 0], [-0.45, 0.2, 0], [0.0, 0.2, 0], [0.1, 0.2, 0], [0.5, 0.2, 0]]),
    ):
        _grid(call, name, x)
        _run(call, "sculpt-stroke", object=name, path=path, radius=0.25, strength=0.08, pressure=[0.2, 1.0])
    assert _same(_coords(call, "PDA")["mix"], _coords(call, "PDB")["mix"])
    _grid(call, "SYM", 15)
    for brush, extra in (
        ("draw", {"strength": 0.08}),
        ("crease", {"strength": -0.04}),
        ("inflate", {"strength": 0.02}),
        ("grab", {"direction": [0.05, 0, 0.05]}),
        ("flatten", {"strength": 0.5}),
        ("smooth", {}),
    ):
        result = _run(
            call,
            "sculpt-stroke",
            object="SYM",
            brush=brush,
            path=[[0.4, -0.3, 0.02], [0.1, 0.3, 0.02]],
            radius=0.3,
            symmetry="x",
            **extra,
        )
        assert result["symmetry_error"] < 1e-4, (brush, result)
        assert result["quality"]["flipped_faces"] == 0, (brush, result)
    _rejected(call, "sculpt-stroke", "needs strength", object="SYM", path=[[0, 0, 0]], radius=0.2)
    _rejected(call, "sculpt-stroke", "reaches no vertex", object="SYM", path=[[9, 9, 9]], radius=0.2, strength=0.1)
    _rejected(call, "sculpt-stroke", "max_vertices", object="SYM", max_vertices=10, **_DAB)


def test_a_tapered_stroke_narrows_and_a_curved_one_rounds_its_corner(call):
    def raised(name, **arguments):
        """Vertices the stroke lifted, as (x, y) pairs."""
        _run(call, "sculpt-stroke", object=name, radius=0.2, strength=0.05, mode="apply", **arguments)
        return [(p[0], p[1]) for p in _coords(call, name)["mix"] if p[2] > 1e-4]

    line = [[-0.6, 0, 0], [0.6, 0, 0]]
    _grid(call, "TPA", 18)
    _grid(call, "TPB", 21)
    full, spindle = raised("TPA", path=line), raised("TPB", path=line, taper=[0.2, 1.0, 0.2])

    def width(points, at):
        return max(abs(y) for x, y in points if abs(x - at) < 0.03)

    assert width(spindle, 0.0) == pytest.approx(width(full, 0.0), abs=0.03)  # full radius in the middle
    assert width(spindle, -0.55) < 0.5 * width(full, -0.55) and len(spindle) < len(full)

    corner = [[-0.5, -0.5, 0], [0.5, -0.5, 0], [0.5, 0.5, 0]]
    _grid(call, "TPC", 24)
    _grid(call, "TPD", 27)
    angular, curved = (
        raised("TPC", path=corner, falloff="sharp"),
        raised("TPD", path=corner, curve=True, falloff="sharp"),
    )
    # Both pass through the given points; between them the curve swings wide of the straight stretch.
    for points in (angular, curved):
        assert {(-0.5, -0.5), (0.5, -0.5), (0.5, 0.5)} <= {(round(x, 3), round(y, 3)) for x, y in points}

    def lowest(points):
        return min(y for x, y in points if abs(x - 0.25) < 0.03)

    assert lowest(curved) < lowest(angular) - 0.04


def test_preserving_smooth_strokes_lose_less_volume(call):
    volumes = {}
    for name, preserve, x in (("SVKeep", True, 18), ("SVPlain", False, 21)):
        call("object_create", mesh_type="sphere", name=name, location=[x, 140, 0])
        _run(call, "sculpt-refine", object=name, edge_length=0.15)
        start = _volume(call, name)
        _run(
            call,
            "sculpt-stroke",
            object=name,
            brush="smooth",
            path=[[0, 0, 1]],
            radius=2.5,
            strength=1.0,
            iterations=20,
            preserve_volume=preserve,
            mode="apply",
        )
        volumes[name] = _volume(call, name) / start
    assert volumes["SVKeep"] > volumes["SVPlain"] and volumes["SVKeep"] > 0.97, volumes


def test_refinement_is_local_bounded_and_keeps_data(call):
    _grid(call, "RF", 24)
    _run(call, "sculpt-stroke", object="RF", layer="Bump", **_DAB)
    before = _coords(call, "RF")
    _rejected(call, "sculpt-refine", "max_faces", object="RF", edge_length=0.001, max_faces=3000)
    _rejected(call, "sculpt-refine", "edge_length", object="RF")
    refined = _run(call, "sculpt-refine", object="RF", edge_length=0.03, center=[0, 0, 0], radius=0.2)
    assert refined["faces_before"] < refined["faces"] < 4000 and refined["longest_edge"] <= 0.03 + 1e-6
    assert {"uv_layers", "vertex_groups", "shape_keys"} <= set(refined["kept"]) and refined["lost"] == []
    after = _coords(call, "RF")
    count = len(before["mix"])
    assert _same(after["mix"][:count], before["mix"]) and abs(_top(after["mix"]) - _top(before["mix"])) < 1e-5
    assert after["keys"] == ["Basis", "Bump"] and max(abs(p[2]) for p in after["basis"]) < 1e-6
    call("object_add_modifier", name="RF", modifier_type="SUBSURF")
    warned = _run(call, "sculpt-stroke", object="RF", dry_run=True, **_DAB)
    assert any("modifiers" in warning for warning in warned["warnings"])
    copied = _run(call, "sculpt-refine", object="RF", copy_to="RFDense")
    assert copied["copied"] and copied["faces"] > refined["faces"] and "shape_keys" in copied["lost"]
    state = _python(
        call,
        "o, c = bpy.data.objects['RF'], bpy.data.objects['RFDense']\n"
        "__result__ = [len(o.data.polygons), len(o.modifiers), len(c.modifiers), c.vertex_groups.keys()]",
    )
    assert state == [refined["faces"], 1, 0, ["left"]]
    _rejected(call, "sculpt-refine", "already exists", object="RF", copy_to="RFDense")
    _python(call, "bpy.data.objects['RF'].hide_viewport = True")
    _rejected(call, "sculpt-refine", "does not evaluate", object="RF", copy_to="RFHidden")


def test_remesh_over_budget_after_estimate_leaves_nothing_behind(call):
    call("object_create", mesh_type="sphere", name="VRB", location=[27, 140, 0])
    probe = _run(call, "voxel-remesh", object="VRB", voxel_size=0.1)
    assert probe["faces"] > probe["estimated_faces"], "the estimate must pass for this test to mean anything"
    _python(call, "o = bpy.data.objects['VRB']; o.modifiers.remove(o.modifiers['McpRemesh'])")
    for mode in ("modifier", "apply"):
        _rejected(
            call,
            "voxel-remesh",
            "Remeshing made",
            object="VRB",
            voxel_size=0.1,
            mode=mode,
            max_faces=probe["estimated_faces"],
        )


def test_analysis_describes_parts_curvature_thickness_and_probes(call):
    _grid(call, "AN", 30, heights=(0.0, 0.2))
    report = _run(call, "sculpt-analyze", object="AN", points=[[0.01, 0.013, 0.25]])
    assert report["components"]["count"] == 2 and not report["closed"] and report["symmetry_error"] < 1e-5
    probe = report["probes"][0]
    assert abs(probe["point"][2] - 0.2) < 1e-5 and abs(probe["off_surface"] - 0.05) < 1e-5
    assert probe["component"] in (0, 1) and abs(probe["thickness"] - 0.2) < 1e-3
    assert any(region["name"] == "left" for region in report["regions"])
    _run(call, "sculpt-stroke", object="AN", **_DAB)
    bumped = _run(call, "sculpt-analyze", object="AN")
    assert bumped["convex"] and bumped["convex"][0]["point"][2] > 0.05 and bumped["layers"][0]["name"] == "Sculpt"
    assert _coords(call, "AN")["keys"] == ["Basis", "Sculpt"], "analysis leaves no temporary key"


def test_shrinkwrap_reports_and_can_refuse_a_bad_fit(call):
    call("object_create", mesh_type="sphere", name="SQTarget", location=[33, 140, 0])
    call("object_create", mesh_type="sphere", name="SQGood", location=[33, 140, 0], size=2.2)
    good = _run(call, "shrinkwrap-fit", object="SQGood", target="SQTarget", relax=2)
    assert good["quality"]["status"] == "ok", good
    # A wide flat sheet snapped onto a small ball folds over it.
    _grid(call, "SQBad", 33, heights=(1.1,))
    _python(call, "o = bpy.data.objects['SQBad']; o.scale = (3, 3, 1); bpy.context.view_layer.update()")
    bad = _run(call, "shrinkwrap-fit", object="SQBad", target="SQTarget", relax=0)
    assert bad["quality"]["status"] == "failed", bad
    _python(call, "bpy.data.objects['SQBad'].shape_key_clear()")
    _rejected(call, "shrinkwrap-fit", "quality check", object="SQBad", target="SQTarget", relax=0, on_failure="reject")


def test_the_organic_benchmark_passes_headlessly(tmp_path):
    script = Path(__file__).resolve().parents[2] / "scripts" / "sculpt_benchmark.py"
    output = tmp_path / "results.json"
    finished = subprocess.run(
        [BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(script), "--"]
        + ["--output", str(output)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert finished.returncode == 0, finished.stdout[-3000:] + finished.stderr[-2000:]
    report = json.loads(output.read_text())
    assert report["passed"], report


def test_sculpting_works_headlessly(headless_policy):
    code = "\n".join(
        [
            "import bmesh",
            "mesh = bpy.data.meshes.new('H'); bm = bmesh.new()",
            "bmesh.ops.create_icosphere(bm, subdivisions=4, radius=1.0); bm.to_mesh(mesh); bm.free()",
            "bpy.context.scene.collection.objects.link(bpy.data.objects.new('H', mesh))",
            get_recipe("sculpt-stroke").source(),
        ]
    )
    result = asyncio.run(
        HeadlessBlenderExecutor(BLENDER, headless_policy).execute(
            code=code,
            args={"object": "H", "path": [[0, 0, 1]], "radius": 0.5, "strength": 0.1},
            timeout_seconds=120,
        )
    )
    assert result["error"] is None and result["result"]["affected"] > 10, result


def test_new_self_intersections_are_counted_on_dense_meshes(call):
    _grid(call, "SXDense", 100, heights=(0.0, 0.2))
    _python(
        call,
        "import bmesh\nmesh = bpy.data.objects['SXDense'].data\nbm = bmesh.new(); bm.from_mesh(mesh)\n"
        "bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=4, use_grid_fill=True)\nbm.to_mesh(mesh); bm.free()\n",
    )
    pull = {"object": "SXDense", "brush": "grab", "radius": 0.5, "distance": "straight", "dry_run": True}
    through = _run(call, "sculpt-stroke", path=[[0, 0, 0]], direction=[0, 0, 0.6], **pull)
    assert through["vertices"] > 50000  # the whole mesh used to be too large to check
    # The lower sheet is within reach too, so it moves along: only what ends up crossing counts.
    away = _run(call, "sculpt-stroke", path=[[0, 0, 0.2]], direction=[0, 0, 0.1], **{**pull, "radius": 0.15})
    assert away["quality"]["self_intersections"] == 0, away["quality"]
    crossing = _run(call, "sculpt-stroke", path=[[0, 0, 0]], direction=[0, 0, 0.6], **{**pull, "radius": 0.19})
    assert crossing["quality"]["self_intersections"] > 0, crossing["quality"]
