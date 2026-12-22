"""Character, UV, material and readiness recipes against a real Blender: detection, rejection and limits.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import math

import pytest

from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _rejected, _run, _volume

_UV_FIXTURES = """
import bmesh
def quads(name, layouts):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    uv = bm.loops.layers.uv.new('UVMap') if layouts is not None else None
    for index, layout in enumerate(layouts or [None]):
        x = index * 2.0
        verts = [bm.verts.new((x + a, b, 0)) for a, b in ((0, 0), (1, 0), (1, 1), (0, 1))]
        face = bm.faces.new(verts)
        if uv is not None:
            for loop, coordinate in zip(face.loops, layout, strict=True):
                loop[uv].uv = coordinate
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = (0, 60, 0)

square = lambda low, high: [(low, low), (high, low), (high, high), (low, high)]
quads('UVNone', None)
quads('UVStacked', [square(0.1, 0.4), square(0.1, 0.4)])
quads('UVOverlap', [square(0.1, 0.5), square(0.3, 0.7)])
quads('UVDegenerate', [[(0.5, 0.5)] * 4, square(0.6, 0.9)])
quads('UVClean', [square(0.05, 0.45), square(0.55, 0.95)])
__result__ = True
"""


def _checks(report):
    return {finding["check"]: finding["severity"] for finding in report["findings"]}


def test_uv_inspection_tells_stacking_from_overlap_and_finds_broken_faces(call):
    _python(call, _UV_FIXTURES)
    assert _checks(_run(call, "uv-inspect", object="UVNone")) == {"uv_map": "error"}
    stacked = _run(call, "uv-inspect", object="UVStacked")
    assert _checks(stacked).get("stacked") == "info" and "overlap" not in _checks(stacked)
    assert stacked["stats"]["stacked_islands"] == 1
    strict = _run(call, "uv-inspect", object="UVStacked", overlap_policy="error")
    assert _checks(strict)["overlap"] == "error" and strict["status"] == "error"
    overlap = _run(call, "uv-inspect", object="UVOverlap")
    assert _checks(overlap)["overlap"] == "warning" and "stacked" not in _checks(overlap)
    ignored = _run(call, "uv-inspect", object="UVOverlap", overlap_policy="ignore")
    assert "overlap" not in _checks(ignored) and ignored["stats"]["not_checked"]
    assert _checks(_run(call, "uv-inspect", object="UVDegenerate"))["zero_area"] == "error"
    clean = _run(call, "uv-inspect", object="UVClean")
    assert clean["status"] == "ok" and {f["severity"] for f in clean["findings"]} <= {"info"}
    _rejected(call, "uv-inspect", "not a mesh", object="Nothing")


def test_humanoid_variants_stay_closed_and_symmetric_and_extremes_are_refused(call):
    cases = [
        ("HVHero", {"preset": "heroic", "proportions": {"leg_length": 1.4, "arm_length": 0.7}}),
        ("HVTiny", {"preset": "stylized", "height": 0.5, "proportions": {"ear_size": 0}}),
        ("HVTall", {"preset": "slender", "height": 2.4, "pose": "t_pose", "detail": "high"}),
        ("HVWide", {"preset": "brute", "proportions": {"belly": 1.4, "jaw_width": 1.2}}),
    ]
    for index, (name, arguments) in enumerate(cases):
        built = _run(call, "humanoid-base-mesh", name=name, location=[index * 3.0, 70, 0], **arguments)
        assert built["closed"] and built["symmetric"] and built["symmetry_error"] < 1e-4, name
        assert {"head", "wrist.L", "ankle.R", "brow"} <= set(built["landmarks"])
        assert {"region.head", "region.thigh.L"} <= set(built["regions"])
    _rejected(call, "humanoid-base-mesh", "head_size", name="HVBad", proportions={"head_size": 2.5})
    _rejected(
        call, "humanoid-base-mesh", "for the product", name="HVBad", preset="stylized", proportions={"head_size": 1.9}
    )
    _rejected(call, "humanoid-base-mesh", "Unknown proportions", name="HVBad", proportions={"tail": 1.0})
    with pytest.raises(protocol.BridgeError) as error:
        call("recipe_run", recipe="humanoid-base-mesh", arguments={"name": "HVBad", "height": 9})
    assert error.value.code == "invalid_arguments"
    edited = _run(
        call,
        "humanoid-proportions",
        object="HVHero",
        mode="apply",
        edits=[{"region": "jaw", "scale": 1.3}, {"region": "forearm", "inflate": 0.01}],
    )
    assert edited["symmetry_error"] < 1e-4
    _rejected(call, "humanoid-proportions", "region", object="HVHero", edits=[{"region": "tail", "scale": 2}])


_BREAK_WEIGHTS = """
mesh = bpy.data.objects[args['mesh']]
for vertex in list(mesh.data.vertices)[:args['strip']]:
    for group in list(vertex.groups):
        mesh.vertex_groups[group.group].remove([vertex.index])
ghost = mesh.vertex_groups.new(name='ghost_bone')
ghost.add([mesh.data.vertices[-1].index], 0.5, 'REPLACE')
__result__ = True
"""


def test_rig_inspection_finds_unweighted_vertices_and_dangling_groups(call):
    _run(call, "humanoid-base-mesh", name="RIBody", detail="low", location=[0, 80, 0])
    rig = _run(call, "humanoid-rig", object="RIBody")
    assert rig["unweighted_vertices"] == 0 and rig["max_influences"] == 4
    healthy = _run(call, "rig-inspect", object="RIBody")
    assert not [f for f in healthy["findings"] if f["severity"] == "error"], healthy["findings"]
    posed = _run(call, "rig-pose-test", armature="RIBody_Rig", mesh="RIBody", poses=["elbows_bend", "knees_bend"])
    assert len(posed["poses"]) == 2
    _python(call, _BREAK_WEIGHTS, mesh="RIBody", strip=12)
    broken = _run(call, "rig-inspect", object="RIBody")
    found = {f["check"]: f for f in broken["findings"]}
    assert found["unweighted"]["severity"] == "error" and broken["status"] == "error"
    assert "ghost_bone" in found["group_references"]["sample"]
    _rejected(call, "rig-inspect", "not a mesh", object="Nothing")


_READINESS_FIXTURES = """
import bmesh
def ball(name, level, x):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=level, radius=0.5, calc_uvs=True)
    bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, 0.5))
    bm.to_mesh(mesh); bm.free()
    obj = bpy.data.objects.new(name, mesh); bpy.context.scene.collection.objects.link(obj)
    obj.location = (x, 90, 0)
    material = bpy.data.materials.new(name + 'Mat'); mesh.materials.append(material)
ball('GRDense', 5, 0)  # 5,120 triangles: over the mobile budget, within the PC one
ball('GRLight.001', 2, 2)
__result__ = True
"""


def test_game_readiness_reports_budget_failures_and_declared_exceptions(call):
    _python(call, _READINESS_FIXTURES)
    mobile = _run(call, "game-readiness", objects=["GRDense", "GRLight.001"], profile="mobile_prop")
    checks = {obj["name"]: {c["id"]: c["status"] for c in obj["checks"]} for obj in mobile["objects"]}
    assert checks["GRDense"]["triangles"] == "fail" and checks["GRLight.001"]["triangles"] == "pass"
    assert checks["GRLight.001"]["naming"] in ("warn", "fail") and checks["GRDense"]["naming"] == "pass"
    assert checks["GRDense"]["export"] == "not_checked" and mobile["status"] == "fail"
    pc = _run(call, "game-readiness", objects=["GRDense"], profile="pc_prop")
    assert {c["id"]: c["status"] for c in pc["objects"][0]["checks"]}["triangles"] == "pass"
    excused = _run(
        call,
        "game-readiness",
        objects=["GRLight.001"],
        profile="mobile_prop",
        exceptions=[{"check": "naming", "reason": "renamed on import"}],
    )
    naming = next(c for c in excused["objects"][0]["checks"] if c["id"] == "naming")
    assert naming["status"] == "exception" and naming["reason"] == "renamed on import"
    custom = _run(call, "game-readiness", objects=["GRDense"], profile="custom", overrides={"max_triangles": 100})
    assert {c["id"]: c["status"] for c in custom["objects"][0]["checks"]}["triangles"] == "fail"
    _rejected(call, "game-readiness", "reason", objects=["GRDense"], exceptions=[{"check": "naming", "reason": " "}])
    _rejected(call, "game-readiness", "regular expression", objects=["GRDense"], overrides={"name_pattern": "("})


def test_material_and_mask_recipes_reject_bad_masks_sizes_and_paths(call, bridge):
    _python(call, _READINESS_FIXTURES.replace("GRDense", "MKBall").replace("GRLight.001", "MKSmall"))
    _rejected(
        call,
        "layered-material",
        "type must be one of",
        name="MKBad",
        layers=[{"name": "x", "color": [1, 0, 0], "mask": {"type": "laser"}}],
    )
    _rejected(
        call,
        "layered-material",
        "unknown keys",
        name="MKBad",
        layers=[{"name": "x", "color": [1, 0, 0], "mask": {"type": "noise", "colour": 1}}],
    )
    _rejected(
        call,
        "layered-material",
        "must name an image",
        name="MKBad",
        layers=[{"name": "x", "color": [1, 0, 0], "mask": {"type": "image", "image": "Missing"}}],
    )
    _rejected(
        call, "paint-mask", "radius", target="attribute", object="MKBall", name="m", strokes=[{"points": [[0, 0, 0]]}]
    )
    with pytest.raises(protocol.BridgeError) as error:
        call(
            "recipe_run",
            recipe="paint-mask",
            arguments={
                "target": "image",
                "object": "MKBall",
                "name": "big",
                "resolution": 8192,
                "strokes": [{"points": [[0.5, 0.5]], "radius": 0.1}],
            },
        )
    assert error.value.code == "invalid_arguments"
    painted = _run(
        call,
        "paint-mask",
        target="image",
        object="MKBall",
        name="MKDecal",
        resolution=64,
        strokes=[{"points": [[0.2, 0.2], [0.8, 0.8]], "radius": 0.05}],
        save_path=str(bridge["tmp"] / "masks" / "decal.png"),
    )
    assert (
        (bridge["tmp"] / "masks" / "decal.png").is_file()
        and painted["painted"] > 0
        and painted["color_space"] == "Non-Color"
    )
    first = _run(call, "layered-material", name="MKSeedA", preset="wood", seed=7)
    again = _run(call, "layered-material", name="MKSeedB", preset="wood", seed=7)
    names = {"name", "material"}
    assert {k: v for k, v in first.items() if k not in names} == {k: v for k, v in again.items() if k not in names}


def test_every_listed_region_works_and_centre_edits_stay_symmetric(call):
    for index, preset in enumerate(("stylized", "stocky", "brute")):
        name = f"RG{preset}"
        built = _run(call, "humanoid-base-mesh", name=name, preset=preset, detail="low", location=[index * 3.0, 100, 0])
        edits = [{"region": r, "scale": 1.1, "translate": [0, -0.01, 0]} for r in ("neck", "region.belly", "hips")]
        edited = _run(call, "humanoid-proportions", object=built["name"], edits=edits)
        assert edited["symmetry_error"] < 1e-4 and edited["warnings"] == [], edited
    sideways = _run(
        call, "humanoid-proportions", object="RGbrute", edits=[{"region": "belly", "translate": [0.02, 0, 0]}]
    )
    assert sideways["symmetry_error"] > 1e-4 and "along X" in sideways["warnings"][0]
    _rejected(
        call,
        "humanoid-base-mesh",
        "With preset brute give 0.0 to 1.66",
        name="RGBad",
        preset="brute",
        proportions={"brow_depth": 2.2},
    )


def test_volume_preserving_smoothing_shrinks_less_and_large_moves_warn(call):
    spread = {}
    for name, preserve in (("SMPlain", False), ("SMKeep", True)):
        _run(call, "humanoid-base-mesh", name=name, location=[0, 110 + preserve * 3.0, 0], uv=False)
        smooth = {"iterations": 20, "factor": 0.5, "preserve_volume": preserve}
        result = _run(call, "surface-displace", object=name, smooth=smooth, mode="apply")
        spread[name] = (_volume(call, name), result["warnings"], result["max_displacement"])
    assert spread["SMKeep"][0] > spread["SMPlain"][0] and spread["SMKeep"][2] < spread["SMPlain"][2], spread
    assert spread["SMPlain"][1], spread
    _rejected(call, "surface-displace", "at most 0.6", object="SMKeep", smooth={"factor": 0.9, "preserve_volume": True})


def test_armor_on_an_unrigged_figure_follows_it(call):
    _run(call, "humanoid-base-mesh", name="ABBody", detail="low", location=[4, 120, 0])
    belt = _run(call, "armor-piece", piece="belt", fit_to="ABBody", name="ABBelt")
    assert belt["parent"] == "ABBody" and belt["attached_to"] == []
    x, y, z = belt["centers"][0]
    assert abs(x - 4) < 0.01 and abs(y - 120) < 0.05 and 0.8 < z < 1.3, belt
    assert not any("outside" in note for note in belt["notes"])
    free = _run(call, "armor-piece", piece="belt", fit_to="ABBody", name="ABFree", attach=False)
    assert free["parent"] is None
    moved = _python(
        call,
        "bpy.data.objects['ABBody'].location.x += 1; bpy.context.view_layer.update()\n"
        "__result__ = [bpy.data.objects[n].matrix_world.translation.x for n in ('ABBelt', 'ABFree')]",
    )
    assert moved == pytest.approx([5, 4])


_LOOPS = """
mesh = bpy.data.objects[args['name']].data
__result__ = (2 - (len(mesh.vertices) - len(mesh.edges) + len(mesh.polygons))) // 2
"""


@pytest.mark.parametrize(("preset", "pose"), [("neutral", "relaxed"), ("brute", "a_pose"), ("stocky", "t_pose")])
def test_anatomical_bodies_are_closed_symmetric_and_do_not_weld(call, preset, pose):
    name = f"AN{preset}"
    built = _run(call, "humanoid-base-mesh", name=name, preset=preset, pose=pose, body="anatomical", uv=False)
    assert built["body"] == "anatomical" and built["closed"] and built["symmetric"]
    assert built["faces"] > 20000 and not built["notes"], built["notes"]
    assert _python(call, _LOOPS, name=name) == 0
    assert {"ear.L", "eye.L", "wrist.R"} <= set(built["landmarks"])


def test_a_sculpted_anatomical_body_can_be_rigged_dressed_and_given_eyes(call):
    _run(call, "humanoid-base-mesh", name="ADBody", body="anatomical", detail="low", location=[0, 130, 0], uv=False)
    edits = [{"region": "upper_arm", "inflate": 0.005}]
    _run(call, "humanoid-proportions", object="ADBody", edits=edits, mode="apply")
    rig = _run(call, "humanoid-rig", object="ADBody")
    assert rig["unweighted_vertices"] == 0
    face = _run(call, "face-parts", fit_to="ADBody", parts=["eyes", "lids", "brows"], iris_color=[0.1, 0.2, 0.4])
    assert face["attached_to"] == "head"
    assert face["objects"] == ["ADBody_Eye.L", "ADBody_Eye.R", "ADBody_Lid.L", "ADBody_Lid.R", "ADBody_Brows"]
    _rejected(call, "face-parts", "already exist", fit_to="ADBody")
    belt = _run(call, "armor-piece", piece="belt", fit_to="ADBody", name="ADBelt", buckle=True)
    assert belt["objects"] == ["ADBelt", "ADBelt_Buckle"] and belt["closed"]
    cuff = _run(call, "armor-piece", piece="bracer", fit_to="ADBody", name="ADCuff", trim=0.3, span=[0.4, 0.9])
    assert cuff["objects"] == ["ADCuff", "ADCuff_Trim"] and cuff["closed"]
    _rejected(call, "armor-piece", "span and trim", piece="helmet", fit_to="ADBody", name="ADHat", trim=0.2)
    _rejected(call, "armor-piece", "buckle", piece="helmet", fit_to="ADBody", name="ADHat", buckle=True)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("IKBlockout", {"preset": "neutral"}),
        ("IKTPose", {"preset": "brute", "pose": "t_pose"}),
        ("IKRelaxed", {"preset": "slender", "pose": "relaxed"}),
        ("IKAnatomical", {"preset": "neutral", "body": "anatomical", "detail": "low"}),
    ],
)
def test_ik_controls_leave_the_rest_pose_unchanged(call, name, arguments):
    _run(call, "humanoid-base-mesh", name=name, location=[0, 90, 0], **arguments)
    _run(call, "humanoid-rig", object=name, ik=True)
    moved = _python(
        call,
        f"""
mesh = bpy.data.objects[{name!r}]
posed = mesh.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
__result__ = max((a.co - b.co).length for a, b in zip(posed.vertices, mesh.data.vertices, strict=True))
""",
    )
    # A leg twisted by a wrong pole angle moves vertices by tens of centimeters.
    assert moved < 0.005, f"{name}: IK moves the rest pose by {moved:.3f} m"


def test_save_reports_clean_and_failed_scripts_say_why(call, bridge):
    _python(call, "bpy.data.objects.new('DirtyMarker', None)\nbpy.ops.ed.undo_push(message='edit')")
    saved = call("project_save", filepath=str(bridge["tmp"] / "clean-after-save.blend"), overwrite=True)
    assert saved["dirty"] is False, saved
    failed = call("python_exec", code="x = 1\nraise RuntimeError('private detail')")
    assert failed["error"] == "RuntimeError: private detail (script line 2)"


def test_ik_keeps_the_rest_pose_when_elbows_and_knees_bend_off_axis(call):
    _run(call, "humanoid-base-mesh", name="IKOffAxis", location=[0, 95, 0])
    # Move the elbow and knee landmarks sideways, as on a figure whose joints were re-placed by hand.
    _python(
        call,
        """
mesh = bpy.data.objects['IKOffAxis']
marks = mesh['humanoid_landmarks'].to_dict()
for side, sign in (('L', 1), ('R', -1)):
    marks[f'elbow.{side}'][0] += 0.08 * sign
    marks[f'knee.{side}'][0] += 0.05 * sign
mesh['humanoid_landmarks'] = marks
__result__ = True
""",
    )
    _run(call, "humanoid-rig", object="IKOffAxis", ik=True)
    moved = _python(
        call,
        """
rig = bpy.data.objects['IKOffAxis_Rig']
bpy.context.view_layer.update()
__result__ = {bone.name: bone.matrix.to_quaternion().rotation_difference(
    bone.bone.matrix_local.to_quaternion()).angle for bone in rig.pose.bones}
""",
    )
    worst = max(moved, key=lambda name: min(moved[name], 6.2831853 - moved[name]))
    assert min(moved[worst], 6.2831853 - moved[worst]) < 0.02, f"{worst} turns {moved[worst]:.3f} rad with IK on"


_WEIGHT_STRAYS = """
from mathutils import Vector
mesh = bpy.data.objects[args['name']]
marks = {key: Vector(value) for key, value in mesh['humanoid_landmarks'].to_dict().items()}
names = {group.index: group.name for group in mesh.vertex_groups if not group.name.startswith('region.')}
verts = mesh.data.vertices
near = [[] for _ in verts]
for edge in mesh.data.edges:
    a, b = edge.vertices
    near[a].append(b)
    near[b].append(a)
def weight(i, wanted):
    return sum(g.weight for g in verts[i].groups if names.get(g.group) in wanted)
out = {}
for side in 'LR':
    wrist, tip = marks['wrist.' + side], marks['fingers_tip.' + side]
    along = (tip - wrist).normalized()
    length = (tip - wrist).length
    # The hand is whatever the surface connects to the fingertips beyond the wrist, however close the thigh is.
    seen = {min(range(len(verts)), key=lambda i: (verts[i].co - tip).length)}
    stack = list(seen)
    while stack:
        for j in near[stack.pop()]:
            offset = verts[j].co - wrist
            if j not in seen and offset.dot(along) > 0.2 * length and offset.length < 1.6 * length:
                seen.add(j)
                stack.append(j)
    body = {f'{bone}.{s}' for bone in ('thigh', 'shin') for s in 'LR'} | {'hips', 'spine'}
    out['hand.' + side] = [len(seen), max(weight(i, body) for i in seen)]
chin, brow = marks['chin'], marks['brow']
height = brow.z - chin.z
face = [v.index for v in verts
        if chin.z + 0.1 * height < v.co.z < brow.z and abs(v.co.x) < 0.3 * height and v.co.y < brow.y + 0.3 * height]
out['face'] = [len(face), min(weight(i, {'head'}) for i in face)]
skull = [v.index for v in verts if v.co.z > brow.z]
out['skull'] = [len(skull), min(weight(i, {'head'}) for i in skull)]
__result__ = out
"""


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("WSRelaxed", {"pose": "relaxed", "body": "anatomical"}),
        ("WSBrute", {"preset": "brute", "pose": "relaxed", "body": "anatomical"}),
        ("WSBlockout", {"pose": "relaxed"}),
    ],
)
def test_distance_weights_follow_the_surface_at_the_hands_and_face(call, name, arguments):
    _run(call, "humanoid-base-mesh", name=name, location=[0, 140, 0], uv=False, **arguments)
    # Thick thighs next to the hands, as on a re-proportioned figure: by distance alone the fingers belong to the legs.
    _python(
        call,
        """
mesh = bpy.data.objects[args['name']]
radii = mesh['humanoid_radii'].to_dict()
for key in radii:
    if key.split('.')[0] in ('hip', 'knee'):
        radii[key] *= 2.6
mesh['humanoid_radii'] = radii
__result__ = True
""",
        name=name,
    )
    _run(call, "humanoid-rig", object=name)
    found = _python(call, _WEIGHT_STRAYS, name=name)
    assert found["skull"][0] > 0 and found["skull"][1] > 0.85, found
    for hand in ("hand.L", "hand.R"):
        count, on_body = found[hand]
        assert count > 20 and on_body < 0.01, found
    count, on_head = found["face"]
    assert count > 0 and on_head > 0.85, found


def test_pose_test_measures_a_dense_mesh(call):
    built = _run(
        call,
        "humanoid-base-mesh",
        name="PTDense",
        body="anatomical",
        detail="high",
        uv=False,
        preset="brute",
        location=[0, 150, 0],
    )
    assert built["vertices"] > 100000
    _run(call, "humanoid-rig", object="PTDense")
    posed = _run(call, "rig-pose-test", armature="PTDense_Rig", mesh="PTDense", poses=["elbows_bend", "knees_bend"])
    assert [pose["name"] for pose in posed["poses"]] == ["elbows_bend", "knees_bend"]
    assert all(pose["max_displacement"] > 0.1 for pose in posed["poses"]), posed["poses"]


def test_belt_level_and_width_move_and_resize_the_band(call):
    _run(call, "humanoid-base-mesh", name="BLBody", body="anatomical", detail="low", uv=False, location=[0, 160, 0])
    made = {}
    for name, arguments in (("BLPlain", {}), ("BLHigh", {"level": 1.0}), ("BLWide", {"width": 2.0})):
        made[name] = _run(call, "armor-piece", piece="belt", fit_to="BLBody", name=name, **arguments)
    heights = _python(
        call,
        "__result__ = {n: max(v.co.z for v in bpy.data.objects[n].data.vertices) - "
        "min(v.co.z for v in bpy.data.objects[n].data.vertices) for n in ('BLPlain', 'BLWide')}",
    )
    assert made["BLHigh"]["centers"][0][2] > made["BLPlain"]["centers"][0][2] + 0.03, made
    assert heights["BLWide"] == pytest.approx(2 * heights["BLPlain"], rel=0.1), heights
    _rejected(call, "armor-piece", "belt only", piece="helmet", fit_to="BLBody", name="BLHat", level=0.7)
    _rejected(call, "armor-piece", "belt only", piece="greave", fit_to="BLBody", name="BLShin", width=2)


_JOINT_REACH = """
from mathutils import Vector
mesh = bpy.data.objects[args['name']]
marks = {key: Vector(value) for key, value in mesh['humanoid_landmarks'].to_dict().items()}
def around(point):
    near = sorted(mesh.data.vertices, key=lambda v: (v.co - point).length)[:60]
    return (sum((v.co for v in near), Vector()) / len(near) - point).length
__result__ = {'marks': {k: list(v) for k, v in marks.items()},
              'offcentre': {k: around(marks[k]) for k in ('elbow.L', 'elbow.R', 'knee.L', 'wrist.L')}}
"""


@pytest.mark.parametrize(
    ("name", "arguments"),
    [("JPAnatomical", {"body": "anatomical", "detail": "low"}), ("JPBlockout", {})],
)
def test_joints_land_where_they_are_placed_and_the_mesh_follows(call, name, arguments):
    _run(call, "humanoid-base-mesh", name=name, location=[0, 170, 0], uv=False, **arguments)
    before = _python(call, _JOINT_REACH, name=name)
    target = {"elbow": [0.5, 0.0, 1.38], "wrist": [0.56, -0.2, 1.16], "knee": [0.16, -0.06, 0.52]}
    placed = _run(call, "humanoid-joints", object=name, joints=target)
    after = _python(call, _JOINT_REACH, name=name)
    for joint, position in target.items():
        assert after["marks"][f"{joint}.L"] == pytest.approx(position, abs=1e-4)
        assert after["marks"][f"{joint}.R"] == pytest.approx([-position[0], *position[1:]], abs=1e-4)
    # The surface still surrounds each moved joint, and the hand went along with the wrist.
    assert all(value < 0.045 for value in after["offcentre"].values()), after["offcentre"]
    wrist, tip = (after["marks"][key] for key in ("wrist.L", "fingers_tip.L"))
    old_wrist, old_tip = (before["marks"][key] for key in ("wrist.L", "fingers_tip.L"))
    assert math.dist(wrist, tip) == pytest.approx(math.dist(old_wrist, old_tip), rel=1e-3)
    assert after["marks"]["brow"] == pytest.approx(before["marks"]["brow"], abs=1e-5)
    assert placed["symmetry_error"] < 1e-5 and placed["max_displacement"] > 0.05
    assert {"elbow.L", "wrist.R", "knee.L", "fingers_tip.L"} <= set(placed["moved"])
    rigged = _run(call, "humanoid-rig", object=name)
    assert rigged["unweighted_vertices"] == 0
    _rejected(call, "humanoid-joints", "already rigged", object=name, joints=target)


def test_joint_placement_is_checked_before_anything_changes(call):
    _run(call, "humanoid-base-mesh", name="JPCheck", location=[0, 180, 0], uv=False)
    before = _python(call, _JOINT_REACH, name="JPCheck")
    for message, joints in (
        ("Unknown joint", {"tail": [0, 0, 1]}),
        ("cannot be negative", {"elbow": [-0.4, 0, 1.2]}),
        ("three finite numbers", {"pelvis": [0, 1]}),
        ("no length", {"elbow.L": before["marks"]["shoulder.L"]}),
    ):
        _rejected(call, "humanoid-joints", message, object="JPCheck", joints=joints)
    assert _python(call, _JOINT_REACH, name="JPCheck") == before
    one_side = _run(call, "humanoid-joints", object="JPCheck", joints={"elbow.R": [-0.5, 0.0, 1.4]})
    assert one_side["symmetry_error"] is None and any("symmetric" in note for note in one_side["warnings"])


_WALK_CHECK = """
import numpy as np
scene = bpy.context.scene
rig, body = bpy.data.objects[args['rig']], bpy.data.objects[args['body']]
start, end, span = args['frames']
mask = body.modifiers.get('Clothing')  # the bare feet are measured, which the shoes hide
if mask:
    mask.show_viewport = False

def soles(frame):
    scene.frame_set(frame)
    mesh = body.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get('co', co)
    return co.reshape(-1, 3)

def pose():
    return [value for bone in rig.pose.bones for value in bone.matrix.to_quaternion()]

rest = np.array([v.co for v in body.data.vertices])
balls = []
for side in 'LR':
    spot = np.array(body['humanoid_landmarks']['ball.' + side])
    balls.append(int(np.argmin(np.linalg.norm(rest - [spot[0], spot[1], 0.0], axis=1))))
lowest, slides = [], []
before = None
for frame in range(start, end + 1):
    co = soles(frame)
    lowest.append(float(co[:, 2].min()))
    now = co[balls]
    if before is not None:
        # A ball of a foot that is on the ground in two frames running has not moved between them.
        slides += [float(abs(now[k, 1] - before[k, 1])) for k in range(2) if now[k, 2] < 0.006 and before[k, 2] < 0.006]
    before = now
scene.frame_set(start)
first = pose()
scene.frame_set(start + span)
again = pose()
eye = bpy.data.objects[args['body'] + '_Eye.L']
lid = bpy.data.objects[args['body'] + '_Lid.L']
turned, closed = 0.0, 0.0
for frame in range(start, end + 1):
    scene.frame_set(frame)
    turned = max(turned, abs(eye.rotation_euler.z))
    closed = max(closed, lid.rotation_euler.x)
scene.frame_set(start)
if mask:
    mask.show_viewport = True
__result__ = {'lowest': lowest, 'slides': slides, 'loop_error': max(abs(a - b) for a, b in zip(first, again)),
              'eye_turn': turned, 'lid_closed': closed}
"""


_HAIR_CHECK = """
import numpy as np
obj, figure = bpy.data.objects[args['name']], bpy.data.objects[args['figure']]
if obj.type == 'CURVES':
    points = np.empty(len(obj.data.points) * 3, dtype=np.float32)
    obj.data.attributes['position'].data.foreach_get('vector', points)
    strands = points.reshape(len(obj.data.curves), -1, 3)
else:  # Blender before 4: a curve of thin tubes
    strands = np.array([[point.co[:3] for point in spline.points] for spline in obj.data.splines])
head, h = np.array(figure['humanoid_landmarks']['head']), figure['humanoid_radii']['head']
roots = (strands[:, 0] - head) / h
__result__ = {
    'strands': len(strands),
    'parent_bone': obj.parent_bone,
    'on_face': int(((roots[:, 1] < -0.55) & (roots[:, 2] < 0.55)).sum()),  # temples are further back
    'far': int((np.linalg.norm(roots, axis=1) > 1.9).sum()),
    'longest': float(np.linalg.norm(strands[:, -1] - strands[:, 0], axis=1).max()),
}
"""


_SOLDIER = """
import bmesh
from mathutils import Vector
from mathutils.bvhtree import BVHTree
figure, shirt, helmet = (bpy.data.objects[args[k]] for k in ('figure', 'shirt', 'helmet'))
bm = bmesh.new(); bm.from_mesh(shirt.data)
left, holes = {e for e in bm.edges if e.is_boundary}, 0
while left:
    stack = [left.pop()]
    holes += 1
    while stack:
        near = {e for v in stack.pop().verts for e in v.link_edges} & left
        left -= near
        stack += near
bm.free()
graph = bpy.context.evaluated_depsgraph_get()
tree = BVHTree.FromObject(helmet, graph)
into = helmet.matrix_world.inverted()
eye = into @ (figure.matrix_world @ Vector(figure['humanoid_landmarks']['eye.L']))
crown = into @ (figure.matrix_world @ Vector(figure['humanoid_landmarks']['head']))
__result__ = {'openings': holes, 'eye_covered': tree.ray_cast(eye, into.to_3x3() @ Vector((0, -1, 0)))[0] is not None,
              'head_covered': tree.ray_cast(crown, into.to_3x3() @ Vector((0, 0, 1)))[0] is not None}
"""

_REACH = """
rig = bpy.data.objects[args['rig']]
bpy.context.scene.frame_set(1); bpy.context.view_layer.update()
tips = [b for b in rig.pose.bones if b.name.endswith('.R') and b.name.startswith('middle')]
tip = max(tips, key=lambda b: len(b.parent_recursive))
__result__ = (tip.tail - rig.pose.bones['hand.R'].head).length
"""


@pytest.mark.parametrize("build", ["heroic", "brute"])
def test_a_soldier_sees_out_of_the_helmet_and_wears_a_whole_shirt(call, build):
    name = f"SO{build}"
    _run(call, "humanoid-base-mesh", name=name, preset=build, body="anatomical", detail="low", uv=False)
    _run(call, "humanoid-rig", object=name, fingers=True)
    shirt = _run(call, "humanoid-clothing", fit_to=name, garment="long_sleeve")
    helmet = _run(call, "armor-piece", piece="helmet", fit_to=name, name=f"{name}Helmet", clearance=0.36)
    cuirass = _run(call, "armor-piece", piece="cuirass", fit_to=name, name=f"{name}Cuirass", clearance=1)
    assert helmet["closed"] and cuirass["closed"] and cuirass["attached_to"] == ["chest"]
    seen = _python(call, _SOLDIER, figure=name, shirt=shirt["object"], helmet=helmet["objects"][0])
    # the neck, two sleeves and the lower hem, with no hole at the throat or over the shoulders
    assert seen == {"openings": 4, "eye_covered": False, "head_covered": True}
    if build == "heroic":
        rig = f"{name}_Rig"
        _run(call, "humanoid-motion", armature=rig, motion="idle")
        open_hand = _python(call, _REACH, rig=rig)
        _run(call, "humanoid-motion", armature=rig, motion="idle", grip=["R"], replace=True)
        assert _python(call, _REACH, rig=rig) < 0.75 * open_hand


def test_a_dressed_humanoid_walks_with_planted_feet_and_blinks(call):
    _run(call, "humanoid-base-mesh", name="WK", body="anatomical", detail="low", location=[0, 160, 0], uv=False)
    _rejected(call, "humanoid-clothing", "is not rigged", fit_to="WK", garment="tshirt")
    _run(call, "humanoid-rig", object="WK", fingers=True)
    face = _run(call, "face-parts", fit_to="WK", parts=["eyes", "lids", "lashes"])
    assert face["notes"] == ["'WK' has no material: the lids got their own, WK_lid"]
    made = {}
    for garment in ("trousers", "tshirt", "shoes"):
        made[garment] = _run(call, "humanoid-clothing", fit_to="WK", garment=garment)
        assert made[garment]["faces"] > 200 and made[garment]["hidden_vertices"] > 0, garment
    assert _python(
        call,
        "__result__ = all(bpy.data.objects[name].modifiers['Armature'].use_deform_preserve_volume "
        "for name in args['names'])",
        names=["WK", *(item["object"] for item in made.values())],
    )
    _rejected(call, "humanoid-clothing", "already exists", fit_to="WK", garment="shoes")
    hair = _run(call, "humanoid-hair", fit_to="WK", strands=4000)
    assert (hair["strands"], hair["points"], hair["attached_to"]) == (4000, 24000, "WK_Rig:head")
    _rejected(call, "humanoid-hair", "already exists", fit_to="WK")
    roots = _python(call, _HAIR_CHECK, name="WK_Hair", figure="WK")
    # Every strand starts on the scalp: above the brow in front, clear of the face, and none on the ears.
    assert roots["strands"] == 4000 and roots["parent_bone"] == "head"
    assert roots["on_face"] == 0 and roots["far"] == 0 and roots["longest"] < 0.06
    hems = _python(
        call,
        "z = [v.co.z for v in bpy.data.objects['WK_Tshirt'].data.vertices]\n"
        "low = min(z)\n__result__ = [low, sum(abs(value - low) < 1e-4 for value in z)]",
    )
    assert hems[1] > 20  # the shirt's lower hem is one straight line of vertices

    walk = _run(call, "humanoid-motion", armature="WK_Rig", motion="walk", cycles=2, travel=True)
    assert walk["frame_end"] == 1 + 2 * walk["cycle_frames"] and not walk["loops"]
    assert 2.0 < walk["distance"] < 3.2 and set(walk["animated"]) >= {"WK_Rig", "WK_Eye.L", "WK_Lid.R"}
    _rejected(call, "humanoid-motion", "Already animated", armature="WK_Rig")
    seen = _python(call, _WALK_CHECK, rig="WK_Rig", body="WK", frames=[1, walk["frame_end"], walk["cycle_frames"]])
    assert all(-0.012 < low < 0.012 for low in seen["lowest"]), seen["lowest"]
    assert len(seen["slides"]) > 10 and max(seen["slides"]) < 0.012, seen["slides"]  # feet do not slide
    assert seen["eye_turn"] > 0.1 and seen["lid_closed"] > 0.9

    loop = _run(call, "humanoid-motion", armature="WK_Rig", motion="walk", cycles=1, gaze=False, replace=True)
    assert loop["loops"] and loop["animated"] == ["WK_Rig"] and "In place" in loop["notes"][0]
    seen = _python(call, _WALK_CHECK, rig="WK_Rig", body="WK", frames=[1, loop["frame_end"], loop["cycle_frames"]])
    assert seen["loop_error"] < 1e-4 and all(-0.012 < low < 0.012 for low in seen["lowest"])

    jump = _run(call, "humanoid-motion", armature="WK_Rig", motion="jump", cycles=1, distance=0.5, replace=True)
    seen = _python(call, _WALK_CHECK, rig="WK_Rig", body="WK", frames=[1, jump["frame_end"], jump["cycle_frames"]])
    assert max(seen["lowest"]) > 0.15 and min(seen["lowest"]) > -0.012  # it leaves the ground and lands on it
    for motion in ("run", "idle"):
        other = _run(call, "humanoid-motion", armature="WK_Rig", motion=motion, cycles=1, replace=True)
        assert other["action"] == f"WK_Rig_{motion.title()}"
    _rejected(call, "humanoid-motion", "travel is for walk and run", armature="WK_Rig", motion="jump", travel=True)
