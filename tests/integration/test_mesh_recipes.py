"""The mesh modeling recipes against a real Blender: topology, dimensions, winding and safety.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import json
import math
import re
from pathlib import Path

import pytest

from blender_mcp_server.recipes import catalog, get_recipe
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures


def _python(call, code, **args):
    result = call("python_exec", code=code, args=args)
    assert result["error"] is None, (result["error"], result["stderr"])
    return result["result"]


def _run(call, recipe, **arguments):
    from jsonschema import validate

    result = call("recipe_run", recipe=recipe, arguments=arguments)
    validate(result, get_recipe(recipe).output_schema)
    return result


_STATE = """
__result__ = {
    'objects': sorted(o.name for o in bpy.data.objects),
    'meshes': sorted(m.name for m in bpy.data.meshes),
    'detail': {o.name: [len(o.data.vertices), len(o.data.polygons), [m.type for m in o.modifiers],
                        len(o.data.shape_keys.key_blocks) if o.data.shape_keys else 0, o.hide_render,
                        round(sum(abs(c) for v in o.data.vertices for c in v.co), 4)]
               for o in bpy.data.objects if o.type == 'MESH'},
}
"""


def _rejected(call, recipe, message, **arguments):
    """A rejected request names the reason and leaves every object, mesh and modifier as it was."""
    before = _python(call, _STATE)
    with pytest.raises(protocol.BridgeError, match=message) as error:
        call("recipe_run", recipe=recipe, arguments=arguments)
    assert error.value.code == "invalid_arguments", error.value
    assert _python(call, _STATE) == before, (recipe, arguments)


def _volume(call, name):
    """Signed volume of the evaluated mesh: positive when a closed surface faces outward."""
    return _python(
        call,
        """
import bmesh
obj = bpy.data.objects[args['name']]
mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
bm = bmesh.new(); bm.from_mesh(mesh)
__result__ = bm.calc_volume(signed=True)
bm.free()
""",
        name=name,
    )


def _clean(call, name, *, closed=True, source="raw"):
    report = call("mesh_inspect", name=name, source=source, check_duplicates=True)
    assert report["summary"]["status"] == "ok", (name, report["findings"])
    assert report["summary"]["closed_edge_manifold"] is closed, (name, report["findings"])
    if closed:
        assert _volume(call, name) > 0, f"{name} faces inward"
    return report


def _square(half=1.0):
    return [[-half, -half], [half, -half], [half, half], [-half, half]]


def _ring(z, radius, count=12, phase=0.0, clockwise=False):
    angles = [math.tau * i / count + phase for i in range(count)]
    if clockwise:
        angles = angles[::-1]
    return [[radius * math.cos(a), radius * math.sin(a), z] for a in angles]


_CUBE_VERTICES = [[x, y, z] for z in (0, 1) for y in (0, 1) for x in (0, 1)]
_CUBE_FACES = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]]


def test_indexed_mesh_builds_what_was_described_and_rejects_broken_topology(call):
    cube = _run(call, "indexed-mesh", name="MRCube", vertices=_CUBE_VERTICES, faces=_CUBE_FACES)
    assert (cube["vertices"], cube["faces"], cube["closed"], cube["outward"]) == (8, 6, True, True)
    assert cube["dimensions"] == [1, 1, 1]
    _clean(call, cube["name"])

    sheet = _run(call, "indexed-mesh", name="MRSheet", vertices=_CUBE_VERTICES[:4], faces=[[0, 1, 3, 2]])
    assert (sheet["closed"], sheet["boundary_edges"], sheet["outward"]) == (False, 4, None)
    _clean(call, sheet["name"], closed=False)

    inside_out = _run(call, "indexed-mesh", vertices=_CUBE_VERTICES, faces=[face[::-1] for face in _CUBE_FACES])
    assert inside_out["outward"] is False
    mixed = [_CUBE_FACES[0][::-1], *_CUBE_FACES[1:]]
    _rejected(call, "indexed-mesh", "same direction", vertices=_CUBE_VERTICES, faces=mixed)
    repaired = _run(call, "indexed-mesh", vertices=_CUBE_VERTICES, faces=mixed, recalculate_normals=True)
    assert repaired["outward"] is True
    _clean(call, repaired["name"])

    base = _CUBE_VERTICES
    _rejected(call, "indexed-mesh", "outside 0 to 7", vertices=base, faces=[[0, 1, 8]])
    _rejected(call, "indexed-mesh", "repeats a vertex", vertices=base, faces=[[0, 1, 1]])
    _rejected(call, "indexed-mesh", "repeats an earlier face", vertices=base[:3], faces=[[0, 1, 2], [2, 1, 0]])
    _rejected(call, "indexed-mesh", "not used", vertices=base, faces=[[0, 1, 3]])
    _rejected(call, "indexed-mesh", "no area", vertices=[[0, 0, 0], [1, 0, 0], [2, 0, 0]], faces=[[0, 1, 2]])
    fin = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1]]
    _rejected(call, "indexed-mesh", "more than two faces", vertices=fin, faces=[[0, 1, 2], [1, 0, 3], [0, 1, 4]])


def test_extrude_profile_has_predictable_topology_and_dimensions(call):
    prism = _run(call, "extrude-profile", name="MRPrism", profile=_square(), depth=2, segments=3)
    assert (prism["vertices"], prism["faces"], prism["closed"]) == (16, 14, True)
    assert prism["dimensions"] == pytest.approx([2, 2, 2])
    _clean(call, prism["name"])
    assert _volume(call, prism["name"]) == pytest.approx(8)

    # Clockwise input must still face outward, and a concave outline must still make valid caps.
    ell = [[0, 0], [0, 2], [1, 2], [1, 1], [2, 1], [2, 0]]
    concave = _run(call, "extrude-profile", name="MREll", profile=ell, depth=1)
    _clean(call, concave["name"])
    assert _volume(call, concave["name"]) == pytest.approx(3)

    pocket = _run(call, "extrude-profile", name="MRPocket", profile=_square(), depth=1, inset=0.25, inset_depth=-0.5)
    assert (pocket["vertices"], pocket["faces"]) == (16, 14)
    _clean(call, pocket["name"])
    assert _volume(call, pocket["name"]) == pytest.approx(4 - 1.5 * 1.5 * 0.5)

    raised = _run(call, "extrude-profile", name="MRRaised", profile=_square(), depth=1, inset=0.25, inset_depth=0.5)
    assert raised["dimensions"][2] == pytest.approx(1.5)
    _clean(call, raised["name"])
    flat = _run(call, "extrude-profile", name="MRRim", profile=_square(), depth=1, inset=0.25, taper=0.5)
    assert (flat["vertices"], flat["faces"]) == (12, 10)
    _clean(call, flat["name"])

    tube = _run(call, "extrude-profile", name="MRWalls", profile=_square(), cap_top=False, cap_bottom=False)
    assert (tube["faces"], tube["boundary_edges"], tube["closed"]) == (4, 8, False)
    _clean(call, tube["name"], closed=False)

    bow_tie = [[0, 0], [1, 1], [1, 0], [0, 1]]
    _rejected(call, "extrude-profile", "crosses or touches", profile=bow_tie)
    _rejected(call, "extrude-profile", "coincide", profile=[[0, 0], [1, 0], [1, 0], [0, 1]])
    _rejected(call, "extrude-profile", "folds back|no area|crosses", profile=[[0, 0], [1, 0], [2, 0]])
    _rejected(call, "extrude-profile", "too wide", profile=_square(), inset=1.5)
    # Insetting a U past half the width of its arms would cross the outline.
    u_shape = [[0, 0], [3, 0], [3, 3], [2, 3], [2, 1], [1, 1], [1, 3], [0, 3]]
    _rejected(call, "extrude-profile", "too wide", profile=u_shape, inset=0.6)
    _rejected(call, "extrude-profile", "through the bottom", profile=_square(), inset=0.2, inset_depth=-1.0)
    _rejected(call, "extrude-profile", "break through", profile=_square(), taper=2, inset=0.2, inset_depth=-0.9)
    _rejected(call, "extrude-profile", "needs a positive inset", profile=_square(), inset_depth=-0.2)


def test_sweep_profile_makes_horns_pipes_and_rings(call):
    horn = _run(
        call,
        "sweep-profile",
        name="MRHorn",
        **{k: v for k, v in get_recipe("sweep-profile").examples[0].items() if k != "name"},
    )
    # Three path segments of 8 samples give 25 rings; the last is a single tip vertex.
    assert (horn["rings"], horn["sides"], horn["vertices"]) == (25, 20, 24 * 20 + 1)
    assert horn["faces"] == 23 * 20 + 20 + 1 and horn["closed"] and not horn["warnings"]
    _clean(call, horn["name"])

    pipe = _run(
        call,
        "sweep-profile",
        name="MRPipe",
        path=[[0, 0, 0], [0, 0, 2], [2, 0, 2]],
        interpolation="linear",
        samples_per_segment=1,
        radii=[0.25],
        sides=32,
    )
    _clean(call, pipe["name"])
    # Mitered corners keep the full cross-section, so volume is the section area times the path length.
    section = 0.5 * 32 * 0.25**2 * math.sin(math.tau / 32)
    assert _volume(call, pipe["name"]) == pytest.approx(section * 4, rel=1e-3)

    loop = [[math.cos(math.tau * i / 8) * 2, math.sin(math.tau * i / 8) * 2, 0.3 * (i % 2)] for i in range(8)]
    torus = _run(
        call,
        "sweep-profile",
        name="MRRingSweep",
        path=loop,
        closed=True,
        radii=[0.2],
        profile=[[-1, -0.5], [1, -0.5], [1, 0.5], [-1, 0.5]],
        twist=360,
    )
    assert (torus["vertices"], torus["faces"], torus["closed"]) == (64 * 4, 64 * 4, True)
    _clean(call, torus["name"])
    # The leftover frame rotation is spread out, so the closing quads are no more twisted than the rest.
    seam = _python(
        call,
        """
v = bpy.data.objects[args['name']].data.vertices
rings = len(v) // 4
lengths = [max((v[i * 4 + k].co - v[(i + 1) % rings * 4 + k].co).length for k in range(4)) for i in range(rings)]
__result__ = [lengths[-1], max(lengths[:-1])]
""",
        name=torus["name"],
    )
    assert seam[0] <= seam[1] * 1.1

    spindle = _run(call, "sweep-profile", name="MRSpindle", path=[[0, 0, 0], [0, 0, 1]], radii=[0, 0.2, 0])
    _clean(call, spindle["name"])
    open_ends = _run(
        call, "sweep-profile", name="MRSleeve", path=[[0, 0, 0], [1, 0, 0]], cap_start=False, cap_end=False
    )
    assert open_ends["boundary_edges"] == 32 and not open_ends["closed"]
    _clean(call, open_ends["name"], closed=False)
    tight = _run(call, "sweep-profile", path=[[0, 0, 0], [0.2, 0, 0.2], [0.4, 0, 0]], radii=[1.0])
    assert tight["warnings"]

    straight = [[0, 0, 0], [0, 0, 1]]
    _rejected(call, "sweep-profile", "coinciding", path=[[0, 0, 0], [0, 0, 0]])
    _rejected(call, "sweep-profile", "doubles back", path=[[0, 0, 0], [0, 0, 1], [0, 0, 0]], interpolation="linear")
    _rejected(call, "sweep-profile", "only the first or last", path=straight, radii=[0.2, 0, 0.2])
    _rejected(call, "sweep-profile", "parallel", path=straight, up=[0, 0, 1])
    _rejected(call, "sweep-profile", "multiple of 360", path=loop, closed=True, twist=90)
    _rejected(call, "sweep-profile", "exceed", path=[[i, 0, 0] for i in range(64)], sides=128, samples_per_segment=64)


def test_loft_loops_bridges_rings_of_any_count_and_direction(call):
    straight = _run(call, "loft-loops", name="MRLoft", loops=[_ring(0, 1), _ring(1, 1), _ring(2, 1)])
    assert (straight["vertices"], straight["faces"], straight["points"]) == (36, 26, 12)
    _clean(call, straight["name"])

    # Different counts, start points and directions must not twist or turn the surface inside out.
    mixed = _run(
        call,
        "loft-loops",
        name="MRLimb",
        points=16,
        loops=[_ring(0, 1, 12), _ring(1, 0.8, 24, phase=2.0, clockwise=True), _ring(2, 0.5, 9, phase=4.0)],
    )
    assert (mixed["vertices"], mixed["faces"]) == (48, 34)
    _clean(call, mixed["name"])
    straightness = _python(
        call,
        """
v = bpy.data.objects[args['name']].data.vertices
__result__ = max(v[i].co.xy.angle(v[16 + i].co.xy) for i in range(16))
""",
        name=mixed["name"],
    )
    assert straightness < math.radians(20)
    # Loops given top to bottom must face outward too.
    reverse = _run(call, "loft-loops", loops=[_ring(2, 1), _ring(0, 1)])
    _clean(call, reverse["name"])

    sheet = _run(
        call,
        "loft-loops",
        name="MRRibbon",
        closed=False,
        loops=[[[0, 0, 0], [1, 0, 0]], [[0, 1, 0], [0.5, 1.2, 0], [1, 1, 0]]],
    )
    assert (sheet["faces"], sheet["boundary_edges"], sheet["closed"]) == (2, 6, False)
    _clean(call, sheet["name"], closed=False)

    kept = _run(call, "loft-loops", loops=[_ring(0, 1, 5), _ring(1, 1, 5)], resample=False, cap_end=False)
    assert kept["boundary_edges"] == 5
    _clean(call, kept["name"], closed=False)

    _rejected(call, "loft-loops", "same number", loops=[_ring(0, 1, 5), _ring(1, 1, 6)], resample=False)
    _rejected(call, "loft-loops", "no area", loops=[_ring(0, 1), _ring(0, 1)])
    _rejected(call, "loft-loops", "coinciding", loops=[[*_ring(0, 1), _ring(0, 1)[-1]], _ring(1, 1)])
    _rejected(call, "loft-loops", "no volume", loops=[_ring(0, 1), _ring(0, 2)])
    _rejected(call, "loft-loops", "caps need closed", closed=False, cap_end=True, loops=[_ring(0, 1), _ring(1, 1)])


def test_deform_region_is_non_destructive_by_default_and_stays_symmetric(call):
    _python(
        call,
        """
import bmesh
for name in ('MRBall', 'MRBallApplied', 'MRBallShared'):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=4, radius=1.0, calc_uvs=True)
    bm.to_mesh(mesh); bm.free()
    obj = bpy.data.objects.new(name, mesh); bpy.context.scene.collection.objects.link(obj)
    group = obj.vertex_groups.new(name='upper')
    group.add([v.index for v in mesh.vertices if v.co.z > 0], 1.0, 'REPLACE')
shared = bpy.data.objects['MRBallShared']
bpy.context.scene.collection.objects.link(bpy.data.objects.new('MRBallInstance', shared.data))
""",
    )
    facts = """
obj = bpy.data.objects[args['name']]
mesh = obj.data
source = mesh.shape_keys.key_blocks[args['key']].data if args.get('key') else mesh.vertices
points = [p.co.copy() for p in source]
asymmetry = max(min((p - q.reflect((0, 1, 0))).length for q in points) for p in points[::7])
__result__ = {'top': max(p.z for p in points), 'bottom': min(p.z for p in points), 'asymmetry': asymmetry,
              'base_top': max(v.co.z for v in mesh.vertices), 'uvs': [l.name for l in mesh.uv_layers],
              'weights': sum(len(v.groups) for v in mesh.vertices), 'faces': len(mesh.polygons)}
"""
    start = _python(call, facts, name="MRBall")
    keyed = _run(
        call,
        "deform-region",
        object="MRBall",
        center=[0, 0.6, 0.8],
        radius=0.9,
        translate=[0, 0.1, 0.5],
        symmetry="y",
        key_name="Brow",
    )
    assert keyed["shape_key"] == "Brow" and keyed["affected"] > 20 and keyed["max_displacement"] > 0.2
    after = _python(call, facts, name="MRBall", key="Brow")
    assert after["top"] > start["top"] + 0.2 and after["base_top"] == start["base_top"]
    assert after["asymmetry"] < 1e-5 and after["bottom"] == start["bottom"]
    assert (after["uvs"], after["weights"], after["faces"]) == (start["uvs"], start["weights"], start["faces"])
    again = _run(call, "deform-region", object="MRBall", center=[0, 0, 1], radius=0.5, inflate=0.1)
    assert again["shape_key"] == "Deform"
    _rejected(
        call, "deform-region", "shape keys", object="MRBall", center=[0, 0, 1], radius=1, inflate=0.1, mode="apply"
    )

    applied = _run(
        call,
        "deform-region",
        object="MRBallApplied",
        center=[0, 0, 0],
        radius=2,
        scale=[1, 1, 1.5],
        vertex_group="upper",
        falloff="constant",
        mode="apply",
    )
    assert applied["shape_key"] is None
    masked = _python(call, facts, name="MRBallApplied")
    assert masked["base_top"] == pytest.approx(1.5, abs=0.01) and masked["bottom"] == start["bottom"]
    _clean(call, "MRBallApplied")

    _rejected(call, "deform-region", "No vertex is affected", object="MRBall", center=[9, 9, 9], radius=0.1, inflate=1)
    _rejected(call, "deform-region", "at least one of", object="MRBall", center=[0, 0, 1], radius=1)
    _rejected(
        call,
        "deform-region",
        "no vertex group",
        object="MRBall",
        center=[0, 0, 1],
        radius=1,
        inflate=0.1,
        vertex_group="missing",
    )
    _rejected(call, "deform-region", "not a mesh", object="Nothing", center=[0, 0, 0], radius=1, inflate=0.1)
    _rejected(call, "deform-region", "shares its mesh", object="MRBallShared", center=[0, 0, 1], radius=1, inflate=0.1)


def test_symmetrize_keeps_the_requested_side(call):
    for name, keep in (("MRSymPositive", "positive"), ("MRSymNegative", "negative")):
        _run(call, "extrude-profile", name=name, profile=[[-1, -1], [3, -1], [3, 1], [-1, 1]], depth=1)
        result = _run(call, "symmetrize-mesh", object=name, axis="x", keep=keep)
        assert result["closed"] and result["faces_before"] == 6
        xs = _python(call, "__result__ = [v.co.x for v in bpy.data.objects[args['n']].data.vertices]", n=name)
        extent = 3 if keep == "positive" else 1
        assert (min(xs), max(xs)) == pytest.approx((-extent, extent))
        _clean(call, name)
    _run(call, "extrude-profile", name="MRSymOneSide", profile=[[1, 0], [2, 0], [2, 1]])
    _rejected(call, "symmetrize-mesh", "Nothing lies", object="MRSymOneSide", keep="negative")


def test_hard_surface_prop_from_extrude_boolean_and_bevel(call):
    """The documented prop: a recessed plate with a drilled hole, then beveled edges."""
    plate = _run(call, "extrude-profile", **{**get_recipe("extrude-profile").examples[0], "name": "MRPlate"})
    _run(
        call,
        "sweep-profile",
        name="MRDrill",
        path=[[0, 0, -0.5], [0, 0, 1]],
        interpolation="linear",
        samples_per_segment=1,
        radii=[0.2],
        sides=24,
    )
    base_faces = plate["faces"]
    live = _run(call, "boolean-mesh", target="MRPlate", cutter="MRDrill", hide_cutter=False)
    assert live["modifier"] == "McpBoolean" and live["closed"]
    assert live["volume_after"] < live["volume_before"]
    raw = _python(
        call,
        "o = bpy.data.objects['MRPlate']\n__result__ = [len(o.data.polygons), [m.type for m in o.modifiers]]",
    )
    assert raw == [base_faces, ["BOOLEAN"]], "modifier mode must keep the base mesh"
    _rejected(call, "boolean-mesh", "modifiers", target="MRPlate", cutter="MRDrill", mode="apply")
    _python(call, "o = bpy.data.objects['MRPlate']\no.modifiers.clear()")

    cut = _run(call, "boolean-mesh", target="MRPlate", cutter="MRDrill", mode="apply")
    assert cut["modifier"] is None and cut["faces"] > base_faces
    assert cut["volume_after"] == pytest.approx(live["volume_after"])
    _clean(call, "MRPlate")
    state = _python(
        call,
        """
o, drill = bpy.data.objects['MRPlate'], bpy.data.objects['MRDrill']
__result__ = [len(o.modifiers), o.data.name, o.data.users, drill.hide_render, len(drill.data.polygons)]
""",
    )
    assert state == [0, "MRPlateMesh", 1, True, 26]

    soft = _run(call, "bevel-edges", object="MRPlate", width=0.02)
    assert soft["modifier"] == "McpBevel" and soft["faces"] == cut["faces"] and soft["edges"] > 12
    evaluated = call("mesh_inspect", name="MRPlate", source="evaluated")
    assert evaluated["counts"]["evaluated"]["faces"] > cut["faces"]
    _clean(call, "MRPlate", source="evaluated")
    _python(call, "bpy.data.objects['MRPlate'].modifiers.clear()")
    hard = _run(call, "bevel-edges", object="MRPlate", width=0.02, mode="apply")
    assert hard["modifier"] is None and hard["faces"] > cut["faces"] and hard["closed"]
    _clean(call, "MRPlate")

    _rejected(call, "bevel-edges", "No edge is sharper", object="MRPlate", width=0.01, angle=179)
    _rejected(call, "boolean-mesh", "different objects", target="MRPlate", cutter="MRPlate")
    _run(call, "extrude-profile", name="MRFar", profile=_square(0.1), location=[50, 0, 0])
    _rejected(call, "boolean-mesh", "empty", target="MRPlate", cutter="MRFar", operation="intersect")
    _run(call, "extrude-profile", name="MROpen", profile=_square(0.1), cap_top=False)
    _rejected(call, "boolean-mesh", "cutter is not closed", target="MRPlate", cutter="MROpen")
    missed = _run(call, "boolean-mesh", target="MRPlate", cutter="MRFar", solver="fast", hide_cutter=False)
    assert any("did not change" in warning for warning in missed["warnings"])
    _python(call, "bpy.data.objects['MRPlate'].modifiers.clear()")


def test_voxel_remesh_is_budgeted_and_reports_what_it_loses(call):
    _python(
        call,
        """
import bmesh
mesh = bpy.data.meshes.new('MRBlob')
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=2.0, calc_uvs=True)
bmesh.ops.create_cube(bm, size=1.5, calc_uvs=True)
for v in list(bm.verts)[8:]:
    v.co.x += 1.2
bm.loops.layers.uv.verify()
bm.to_mesh(mesh); bm.free()
if not mesh.uv_layers:
    mesh.uv_layers.new()
mesh.materials.append(bpy.data.materials.new('MRBlobMaterial'))
obj = bpy.data.objects.new('MRBlob', mesh); bpy.context.scene.collection.objects.link(obj)
""",
    )
    live = _run(call, "voxel-remesh", object="MRBlob", voxel_size=0.2)
    assert live["modifier"] == "McpRemesh" and live["closed"] and "uv_layers" in live["lost"]
    assert _python(call, "__result__ = len(bpy.data.objects['MRBlob'].data.polygons)") == 12
    _python(call, "bpy.data.objects['MRBlob'].modifiers.clear()")
    applied = _run(call, "voxel-remesh", object="MRBlob", voxel_size=0.2, mode="apply")
    assert applied["faces"] == live["faces"]
    assert 0.3 < applied["faces"] / applied["estimated_faces"] < 3
    report = _clean(call, "MRBlob")
    assert report["components"]["count"] == 1, "overlapping shells should merge"
    assert _python(call, "__result__ = [m.name for m in bpy.data.objects['MRBlob'].data.materials]") == [
        "MRBlobMaterial"
    ]
    _rejected(call, "voxel-remesh", "use a voxel_size of at least", object="MRBlob", voxel_size=0.001)
    _run(call, "extrude-profile", name="MROpenBlob", profile=_square(), cap_top=False)
    _rejected(call, "voxel-remesh", "needs a closed mesh", object="MROpenBlob", voxel_size=0.2)


def test_recipes_refuse_objects_blender_does_not_evaluate(call):
    """Blender hands back the original mesh for these, so applying would silently do nothing."""
    _run(call, "extrude-profile", name="MRDisabled", profile=_square())
    _run(call, "extrude-profile", name="MRTool", profile=_square(0.5), location=[1, 1, 0.5])
    _python(call, "bpy.data.objects['MRDisabled'].hide_viewport = True")
    for mode in ("apply", "modifier"):
        _rejected(call, "boolean-mesh", "does not evaluate", target="MRDisabled", cutter="MRTool", mode=mode)
        _rejected(call, "voxel-remesh", "does not evaluate", object="MRDisabled", voxel_size=0.2, mode=mode)
    # Hidden with the eye icon is different: Blender still evaluates it.
    _python(call, "o = bpy.data.objects['MRDisabled']\no.hide_viewport = False\no.hide_set(True)")
    cut = _run(call, "boolean-mesh", target="MRDisabled", cutter="MRTool", mode="apply")
    assert cut["volume_after"] < cut["volume_before"]
    _python(call, "mesh = bpy.data.objects['MRDisabled'].data\nmesh.polygons[0].material_index = 1")
    remeshed = _run(call, "voxel-remesh", object="MRDisabled", voxel_size=0.2)
    assert "material_assignments" in remeshed["lost"]


def _documented_calls():
    """Each JSON block in the documentation, with the recipe named in the text before it."""
    text = (Path(__file__).resolve().parents[2] / "docs" / "mesh-recipes.md").read_text(encoding="utf-8")
    pieces = re.split(r"^```json\n(.*?)^```$", text, flags=re.DOTALL | re.MULTILINE)
    calls = []
    for before, block in zip(pieces[0::2], pieces[1::2], strict=False):
        calls.append((re.findall(r'recipe="([a-z-]+)"', before)[-1], json.loads(block)))
    return calls


def test_documented_examples_build_clean_meshes(call):
    calls = _documented_calls()
    assert len(calls) == 8
    _python(call, "for obj in list(bpy.data.objects):\n    bpy.data.objects.remove(obj)")
    for recipe, arguments in calls:
        result = _run(call, recipe, **arguments)
        assert not result.get("warnings") or recipe == "bevel-edges", (recipe, result["warnings"])
        _clean(call, result["name"], source="evaluated")


_WEAPONS = {
    "sword": ["straight", "leaf", "flame"],
    "sabre": ["curved"],
    "dagger": ["straight", "leaf", "flame"],
    "axe": ["single", "double", "bearded"],
    "mace": ["flanged", "spiked"],
    "spear": ["leaf", "straight"],
    "staff": ["crystal", "crescent"],
    "shield": ["round", "heater", "kite", "tower"],
}


def test_every_weapon_style_is_a_closed_mesh_held_at_its_origin(call):
    for kind, styles in _WEAPONS.items():
        for style in styles:
            made = _run(call, "game-weapon", kind=kind, style=style, name=f"Arm_{kind}_{style}")
            _clean(call, made["name"])
            low = _run(
                call, "game-weapon", kind=kind, style=style, name=made["name"], detail="low", on_exists="replace"
            )
            assert low["name"] == made["name"] and low["triangles"] <= made["triangles"], (kind, style)
            if kind != "shield":
                assert 0 < made["tip"][2] <= made["reach"] + 1e-3, (kind, style, made["tip"])


def test_weapons_share_named_materials_and_refusals_change_nothing(call):
    _python(call, "bpy.data.materials.new('Guild Steel')")
    for name in ("SharedA", "SharedB"):
        made = _run(call, "game-weapon", kind="sword", name=name, materials={"blade": "Guild Steel"})
        assert made["materials"]["blade"] == "Guild Steel"
    _python(call, "bpy.data.objects['SharedA'].data.vertices[0].co.x += 0.1")
    before = _python(call, _STATE)
    for arguments in (
        {"kind": "axe", "style": "kite"},
        {"kind": "sword", "materials": {"blade": "No Such Steel"}},
        {"kind": "sword", "name": "SharedB"},
        {"kind": "sword", "name": "SharedA", "on_exists": "replace"},
    ):
        with pytest.raises(protocol.BridgeError):
            _run(call, "game-weapon", **arguments)
        assert _python(call, _STATE) == before, arguments


_ICO = """
import bmesh
for name, radius, level in args['spheres']:
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=level, radius=radius, calc_uvs=True)
    bm.to_mesh(mesh); bm.free()
    obj = bpy.data.objects.new(name, mesh); bpy.context.scene.collection.objects.link(obj)
    obj.location = args['location']
    group = obj.vertex_groups.new(name='top')
    group.add([v.index for v in mesh.vertices if v.co.z > 0.5 * radius], 1.0, 'REPLACE')
__result__ = True
"""

_SURFACE = """
obj = bpy.data.objects[args['name']]
key = obj.data.shape_keys.key_blocks[args['key']] if args.get('key') else None
points = [p.co.copy() for p in (key.data if key else obj.data.vertices)]
base = [v.co.copy() for v in obj.data.vertices]
__result__ = {'moved_low': max((p - b).length for p, b, v in zip(points, base, obj.data.vertices) if v.co.z < 0.3),
              'radius': [min(p.length for p in points), max(p.length for p in points)],
              'faces': len(obj.data.polygons), 'uvs': len(obj.data.uv_layers)}
"""


def test_surface_displace_is_seeded_masked_and_non_destructive(call):
    _python(call, _ICO, spheres=[["SDRock", 1.0, 4], ["SDRockTwin", 1.0, 4]], location=[0, 30, 0])
    first = _run(
        call,
        "surface-displace",
        object="SDRock",
        displace={"amount": 0.08, "size": 0.3, "seed": 2},
        mask={"type": "vertex_group", "name": "top"},
        key_name="Erosion",
    )
    assert first["shape_key"] == "Erosion" and first["affected"] > 50 and first["max_displacement"] > 0.01
    shaped = _python(call, _SURFACE, name="SDRock", key="Erosion")
    assert shaped["moved_low"] == 0  # outside the mask nothing moves
    again = _run(
        call,
        "surface-displace",
        object="SDRockTwin",
        displace={"amount": 0.08, "size": 0.3, "seed": 2},
        mask={"type": "vertex_group", "name": "top"},
        key_name="Erosion",
    )
    assert again["max_displacement"] == first["max_displacement"]  # same seed, same surface
    other = _run(
        call,
        "surface-displace",
        object="SDRockTwin",
        displace={"amount": 0.08, "size": 0.3, "seed": 3},
        mask={"type": "vertex_group", "name": "top"},
        key_name="Other",
    )
    assert other["max_displacement"] != first["max_displacement"]
    _rejected(call, "surface-displace", "shape keys", object="SDRock", smooth={"iterations": 2}, mode="apply")
    _rejected(
        call,
        "surface-displace",
        "no vertex group",
        object="SDRock",
        smooth={"iterations": 2},
        mask={"type": "vertex_group", "name": "missing"},
    )
    _rejected(call, "surface-displace", "Give displace, smooth or both", object="SDRock")
    _rejected(call, "surface-displace", "not a mesh", object="Nothing", smooth={"iterations": 1})


def test_shrinkwrap_fit_keeps_the_template_and_reports_deviation(call):
    _python(call, _ICO, spheres=[["SWTarget", 1.3, 5], ["SWTemplate", 1.0, 2]], location=[0, 34, 0])
    before = _python(call, _SURFACE, name="SWTemplate")
    fitted = _run(call, "shrinkwrap-fit", object="SWTemplate", target="SWTarget", relax=2, mode="apply")
    after = _python(call, _SURFACE, name="SWTemplate")
    assert fitted["moved"] == 42 and fitted["shape_key"] is None  # every vertex of the 42-vertex icosphere
    assert after["radius"] == pytest.approx([1.3, 1.3], abs=0.03)
    assert (after["faces"], after["uvs"]) == (before["faces"], before["uvs"])
    assert fitted["deviation"]["max"] < 0.03
    _clean(call, "SWTemplate")
    _rejected(call, "shrinkwrap-fit", "must differ", object="SWTarget", target="SWTarget")
    _rejected(call, "shrinkwrap-fit", "not a mesh", object="SWTemplate", target="Nothing")


def test_every_modeling_recipe_has_a_test():
    # The bridge test runs every recipe once, which is not a test of what it builds.
    files = [p for p in Path(__file__).parent.glob("test_*.py") if p.name != "test_blender_bridge.py"]
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    for recipe in catalog().values():
        if recipe.category == "modeling":
            assert f'"{recipe.id}"' in text, recipe.id
