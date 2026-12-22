"""Review sheets, summaries and style measurements against a real Blender, on fixtures with known faults."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from blender_mcp_server.pipeline import style
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_icons_flipbooks import _png
from tests.integration.test_mesh_recipes import _python, _rejected, _run
from tests.integration.test_scene_query import _WIPE
from tests.integration.test_sprites import _SNAPSHOT

_CRATE = """
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 0.5))
crate = bpy.context.object
crate.name = 'Crate'
material = bpy.data.materials.new('Wood')
material.use_nodes = True
bsdf = next(n for n in material.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
bsdf.inputs['Base Color'].default_value = (0.5, 0.2, 0.05, 1)
bsdf.inputs['Roughness'].default_value = 0.8
crate.data.materials.append(material)
__result__ = True
"""

_FLAWED = """
def mesh(name, vertices, faces):
    data = bpy.data.meshes.new(name)
    data.from_pydata(vertices, [], faces)
    obj = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(obj)
    return obj
box = [(x, y, z) for z in (0, 1) for y in (0, 1) for x in (0, 1)]
out = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (1, 3, 7, 5), (3, 2, 6, 7), (2, 0, 4, 6)]
mesh('Inside', box, [f[::-1] for f in out])
mesh('OneFlipped', box, [out[0][::-1], *out[1:]])
mesh('Loose', [*box, (5, 5, 5)], out)
mesh('Flat', [*box, (2, 0, 0), (3, 0, 0), (4, 0, 0)], [*out, (8, 9, 10)])
mesh('Fin', [*box, (0.5, 0.5, 2)], [*out, (0, 1, 8)])
textured = mesh('Textured', box, out)
material = bpy.data.materials.new('Lost')
material.use_nodes = True
node = material.node_tree.nodes.new('ShaderNodeTexImage')
node.image = bpy.data.images.new('gone', 8, 8)
node.image.source = 'FILE'
node.image.filepath = '/nowhere/gone.png'
bsdf = next(n for n in material.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
material.node_tree.links.new(node.outputs[0], bsdf.inputs['Base Color'])
textured.data.materials.append(material)
bpy.ops.object.armature_add()
rig = bpy.context.object
rig.name = 'Rig'
bound = mesh('Bound', box, out)
bound.scale = (1, 1, -1)
modifier = bound.modifiers.new('Armature', 'ARMATURE')
modifier.object = rig
bound.vertex_groups.new(name=rig.data.bones[0].name).add([0, 1, 2], 1, 'REPLACE')
__result__ = True
"""


def _problems(result):
    return {(item["object"], item["check"]) for item in result["findings"] if item["severity"] == "error"}


@pytest.fixture
def crate(call):
    _python(call, _WIPE)
    _python(call, _CRATE)


# --- review sheets


def test_a_sheet_shows_fixed_views_and_restores_the_scene(call, crate, tmp_path):
    before = _python(call, _SNAPSHOT)
    options = {"objects": ["Crate"], "size": 64, "samples": 2}
    first, second = (_run(call, "review-sheet", output_dir=str(tmp_path / name), **options) for name in "ab")
    assert _python(call, _SNAPSHOT) == before
    assert [sheet["mode"] for sheet in first["sheets"]] == ["shaded", "material", "silhouette", "wireframe"]
    assert [sheet["sha256"] for sheet in first["sheets"]] == [sheet["sha256"] for sheet in second["sheets"]]
    assert first["checks"]["ok"] and first["status"] == "pass" and first["counts"]["error"] == 0
    document = json.loads(Path(first["metadata"]).read_text())
    assert document["format"] == "blender-mcp-review/1" and document["source_digest"] == first["source_digest"]
    sheets = {sheet["mode"]: _png(sheet["path"])[..., :3].astype(int) for sheet in first["sheets"]}
    cells = {cell["view"]: cell["rect"] for cell in first["sheets"][0]["cells"]}
    assert list(cells) == ["front", "side", "top", "perspective"]

    def cell(mode, view):
        x, y, w, h = cells[view]
        return sheets[mode][y : y + h, x : x + w]

    silhouette = cell("silhouette", "front")
    dark = (silhouette.sum(axis=2) < 60).sum()
    assert dark == pytest.approx((64 * 0.92 / 3**0.5) ** 2, rel=0.08)  # a unit cube inside its bounding sphere
    assert set(map(tuple, silhouette[[0, -1], 0].tolist())) == {(255, 255, 255)}
    red, _, blue = cell("material", "front")[32, 32]
    grey = cell("shaded", "front")[32, 32]
    assert red > blue + 60 and max(grey) - min(grey) < 25  # brown wood, neutral clay
    lines = np.abs(cell("wireframe", "front") - cell("shaded", "front")).sum(axis=2)
    assert lines.max() > 150


def test_findings_name_each_planted_fault_and_nothing_on_a_sound_crate(call, crate, tmp_path):
    _python(call, _FLAWED)
    faulty = ["Inside", "OneFlipped", "Loose", "Flat", "Fin", "Textured", "Bound"]
    result = _run(
        call, "review-sheet", objects=[*faulty, "Crate"], output_dir=str(tmp_path), size=64, samples=1,
        modes=["silhouette"], views=["front"],
    )  # fmt: skip
    assert _problems(result) == {
        ("Inside", "inverted-normals"),
        ("OneFlipped", "inconsistent-normals"),
        ("Flat", "zero-area-faces"),
        ("Fin", "non-manifold"),
        ("Textured", "missing-image"),
        ("Textured", "no-uv"),
        ("Bound", "negative-scale"),
        ("Bound", "unweighted-vertices"),
    }
    assert ("Loose", "loose-vertices") in {(item["object"], item["check"]) for item in result["findings"]}
    unweighted = next(item for item in result["findings"] if item["check"] == "unweighted-vertices")
    assert unweighted["evidence"].startswith("5 vertices") and unweighted["objective"] is True
    assert result["status"] == "fail" and not any(item["object"] == "Crate" for item in result["findings"])


def test_an_earlier_camera_makes_versions_comparable_and_a_reference_is_shown(call, crate, tmp_path):
    options = {"objects": ["Crate"], "size": 64, "samples": 2, "views": ["front"], "modes": ["silhouette", "material"]}
    first = _run(call, "review-sheet", output_dir=str(tmp_path / "a"), **options)
    _python(call, "bpy.data.objects['Crate'].scale = (0.5, 0.5, 0.5)\nbpy.context.view_layer.update()\n__result__ = 1")
    reference = first["sheets"][1]["path"]
    second = _run(
        call, "review-sheet", output_dir=str(tmp_path / "b"), camera=first["camera"], path=reference, **options
    )

    def dark(result):
        return (_png(result["sheets"][0]["path"])[..., :3].astype(int).sum(axis=2) < 60).sum()

    assert dark(second) == pytest.approx(dark(first) / 4, rel=0.15)  # refitted, it would have the same size
    assert second["source_digest"] != first["source_digest"] and second["camera"]["radius"] == first["camera"]["radius"]
    assert [cell["view"] for cell in second["sheets"][1]["cells"]] == ["front", "reference"]
    assert len(second["sheets"][0]["cells"]) == 1
    x, y, w, h = second["sheets"][1]["cells"][1]["rect"]
    shown = _png(second["sheets"][1]["path"])[y : y + h, x : x + w].astype(int)
    assert np.abs(shown - _png(reference).astype(int)).max() <= 2


def test_review_requests_that_cannot_work_write_nothing(call, crate, tmp_path):
    options = {"objects": ["Crate"], "output_dir": str(tmp_path), "size": 64, "samples": 1}
    (tmp_path / "review.json").write_text("mine")
    _rejected(call, "review-sheet", "already exists", **options)
    assert [item.name for item in tmp_path.iterdir()] == ["review.json"]
    assert (tmp_path / "review.json").read_text() == "mine"
    _rejected(call, "review-sheet", "No picture at 'path'", **options, name="x", path=str(tmp_path / "no.png"))
    broken = tmp_path / "broken.png"
    broken.write_text("not a picture")
    _rejected(call, "review-sheet", "not a picture", **options, name="x", path=str(broken))
    _rejected(call, "review-sheet", "distinct", **{**options, "on_exists": "replace"}, name="broken_x",
              path=str(_copy(tmp_path / "broken_x_shaded.png")))  # fmt: skip


def _copy(path):
    path.write_bytes(b"x")
    return path


def test_a_material_override_of_the_user_survives(call, crate, tmp_path):
    _python(call, "bpy.context.view_layer.material_override = bpy.data.materials['Wood']\n__result__ = 1")
    try:
        _run(call, "review-sheet", objects=["Crate"], output_dir=str(tmp_path), size=64, samples=1, views=["front"])
        left = _python(call, "o = bpy.context.view_layer.material_override\n__result__ = o and o.name")
    finally:
        _python(call, "bpy.context.view_layer.material_override = None\n__result__ = 1")
    assert left == "Wood"


# --- summaries


_SUMMARY_IN_ANOTHER_BLENDER = """
import bpy, json, sys
source, target = sys.argv[sys.argv.index('--') + 1:]
space = {'args': {}}
exec(compile(open(source).read(), 'recipe', 'exec'), space)
json.dump(space['__result__'], open(target, 'w'))
"""


def test_a_summary_is_the_same_after_saving_in_another_process(call, crate, bridge, tmp_path):
    from blender_mcp_server.recipes import get_recipe

    _run(call, "humanoid-base-mesh", name="Hero", detail="low", location=[3, 0, 0])
    _run(call, "humanoid-rig", object="Hero")
    _run(call, "humanoid-motion", armature="Hero_Rig", motion="walk", cycles=1)
    _python(
        call,
        "bpy.ops.object.select_all(action='DESELECT')\n"
        "bevel = bpy.data.objects['Crate'].modifiers.new('Bevel', 'BEVEL'); bevel.width = 0.0371\n"
        "bpy.data.objects['Crate'].rotation_euler = (0.1, 0.2, 0.3)\n"
        "bpy.context.view_layer.update(); __result__ = 1",
    )
    here = _run(call, "asset-summary")
    assert here["format"] == "blender-mcp-summary/1" and set(here["armatures"]) == {"Hero_Rig"}
    assert here["objects"]["Crate"]["triangles"] == 44 and here["objects"]["Hero"]["parent"] == "Hero_Rig"
    saved = tmp_path / "scene.blend"
    _python(call, "bpy.ops.wm.save_as_mainfile(filepath=args['path'], copy=True)\n__result__ = 1", path=str(saved))
    (tmp_path / "recipe.py").write_text(get_recipe("asset-summary").source())
    (tmp_path / "run.py").write_text(_SUMMARY_IN_ANOTHER_BLENDER)
    import os

    subprocess.run(
        [os.environ.get("BLENDER_BIN", "blender"), "-b", "--factory-startup", str(saved), "--python-exit-code", "3",
         "--python", str(tmp_path / "run.py"), "--", str(tmp_path / "recipe.py"), str(tmp_path / "out.json")],
        check=True, capture_output=True, timeout=120,
    )  # fmt: skip
    there = json.loads((tmp_path / "out.json").read_text())
    assert there == json.loads(json.dumps(here))


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("bpy.data.objects['Crate'].location.x += 1", {"transform"}),
        ("bpy.data.objects['Crate'].data.vertices[0].co.z -= 0.01", {"geometry_hash", "dimensions"}),
        ("bpy.data.objects['Crate'].data.uv_layers[0].data[0].uv = (0.9, 0.9)", {"uv_hash"}),
        ("bpy.data.objects['Crate'].modifiers.new('Bevel', 'BEVEL')", {"modifiers", "vertices", "triangles"}),
        ("bpy.data.objects['Crate'].vertex_groups.new(name='lid').add([0], 0.5, 'ADD')", {"vertex_groups", "weights_hash"}),
        ("bpy.data.objects['Crate']['mcp_regions'] = '{\"lid\": 1}'", {"regions"}),
        ("bsdf = next(n for n in bpy.data.materials['Wood'].node_tree.nodes if n.type == 'BSDF_PRINCIPLED')\n"
         "bsdf.inputs['Roughness'].default_value = 0.3", {"materials.Wood"}),
        ("bpy.data.materials['Wood'].node_tree.nodes[0].location.x += 300", set()),
    ],
)  # fmt: skip
def test_only_what_changed_differs(call, crate, change, expected):
    before = _run(call, "asset-summary", objects=["Crate"])
    _python(call, change + "\nbpy.context.view_layer.update()\n__result__ = 1")
    after = _run(call, "asset-summary", objects=["Crate"])
    first, second = before["objects"]["Crate"], after["objects"]["Crate"]
    changed = {key for key in first if first[key] != second[key]}
    if before["materials"] != after["materials"]:
        changed.add("materials.Wood")
    assert changed == expected


def test_a_pose_changes_the_action_not_the_geometry(call, tmp_path):
    _python(call, _WIPE)
    _python(call, "for a in list(bpy.data.actions):\n    bpy.data.actions.remove(a)\n__result__ = 1")
    _run(call, "humanoid-base-mesh", name="Hero", detail="low")
    _run(call, "humanoid-rig", object="Hero")
    before = _run(call, "asset-summary")
    _run(call, "humanoid-motion", armature="Hero_Rig", motion="run", cycles=1)
    after = _run(call, "asset-summary")
    assert before["objects"]["Hero"]["geometry_hash"] == after["objects"]["Hero"]["geometry_hash"]
    assert before["armatures"] == after["armatures"] and before["actions"] == {}
    clip = next(iter(after["actions"].values()))
    assert clip["channels"] > 20 and clip["keys"] > clip["channels"]
    _rejected(call, "asset-summary", "over max_objects", max_objects=1)


# --- style


_PROPS = """
def prop(name, scale, bevel, color, roughness=0.7):
    bpy.ops.mesh.primitive_cube_add(size=1, location=(len(bpy.data.objects) * 3, 0, 0))
    obj = bpy.context.object
    obj.name = name
    obj.data.transform(__import__('mathutils').Matrix.Diagonal((*scale, 1)))
    if bevel:
        modifier = obj.modifiers.new('Bevel', 'BEVEL')
        modifier.width, modifier.segments = bevel
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    bsdf = next(n for n in material.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    bsdf.inputs['Base Color'].default_value = (*color, 1)
    bsdf.inputs['Roughness'].default_value = roughness
    obj.data.materials.append(material)
prop('Prop_A', (1, 1, 1), (0.04, 2), (0.2, 0.09, 0.03))
prop('Prop_B', (1.2, 0.8, 0.9), (0.04, 2), (0.21, 0.09, 0.03))
prop('Prop_C', (0.9, 1.1, 1), (0.045, 2), (0.2, 0.1, 0.03))
prop('Prop_D', (1.1, 1, 1.1), (0.04, 2), (0.2, 0.09, 0.035))
prop('Prop_E', (1, 0.9, 0.95), (0.038, 2), (0.2, 0.09, 0.03))
prop('neon', (6, 1, 1), None, (0, 1, 0.6), 0.05)
bpy.ops.mesh.primitive_cylinder_add(vertices=32, location=(0, 9, 0))
bpy.context.object.name = 'Drum'
__result__ = True
"""


@pytest.fixture
def props(call):
    _python(call, _WIPE)
    _python(call, _PROPS)


def test_measurements_match_what_was_built(call, props):
    found = {a["name"]: a for a in _run(call, "style-measure", objects=["Prop_A", "neon", "Drum"])["assets"]}
    box, sharp, drum = found["Prop_A"], found["neon"], found["Drum"]
    assert box["dimensions"] == [1, 1, 1] and sharp["proportions"] == pytest.approx([1, 0.1667, 0.1667], abs=1e-3)
    assert box["bevel"]["bevelled_share"] == 1 and box["bevel"]["sharp_length"] == 0
    # Two flat segments across a quarter turn of radius 0.04, along twelve edges that lose 0.04 at each end.
    assert box["bevel"]["median_width"] == pytest.approx(2 * 2 * 0.04 * np.sin(np.pi / 8), rel=0.03)
    assert box["bevel"]["bevelled_length"] == pytest.approx(12 * 0.92, rel=0.01)
    assert sharp["bevel"] == {
        "bevelled_length": 0, "sharp_length": 32, "bevelled_share": 0, "median_width": None, "relative_width": None,
    }  # fmt: skip
    assert sharp["triangles"] == 12 and sharp["triangles_per_m2"] == pytest.approx(12 / 26, rel=1e-3)
    assert drum["bevel"]["bevelled_length"] == 0  # the sides of a cylinder are not bevels
    assert drum["bevel"]["sharp_length"] == pytest.approx(2 * 2 * np.pi, rel=0.01)
    assert sharp["materials"][0]["roughness"] == 0.05 and sharp["palette"] == [{"hex": "#00ffcb", "share": 1}]
    assert box["naming"]["convention"] == "Prefix_Name" and sharp["naming"]["convention"] == "lower"
    assert "materials: none assigned" in drum["missing"] and drum["texel_density"] is None


def test_texel_density_and_colour_come_from_the_texture(call, crate):
    _python(
        call,
        """
image = bpy.data.images.new('Paint', 256, 256)
image.pixels[:] = [1.0, 0.0, 0.0, 1.0] * (256 * 256)
tree = bpy.data.materials['Wood'].node_tree
node = tree.nodes.new('ShaderNodeTexImage'); node.image = image
tree.links.new(node.outputs[0], next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED').inputs['Base Color'])
layer = bpy.data.objects['Crate'].data.uv_layers[0].data
for index in range(24):
    layer[index].uv = [(0, 0), (0.5, 0), (0.5, 0.5), (0, 0.5)][index % 4]
bpy.data.objects['Crate'].scale = (2, 2, 2)
bpy.context.view_layer.update()
__result__ = 1
""",
    )
    found = _run(call, "style-measure", objects=["Crate"])["assets"][0]
    assert found["texel_density"] == pytest.approx(128 / 2, rel=1e-3)  # half of 256 pixels across a 2 unit side
    assert found["palette"] == [{"hex": "#ff0000", "share": 1}] and found["texture_sizes"] == [[256, 256]]


def test_measured_props_give_a_profile_that_a_stranger_does_not_fit(call, props, tmp_path):
    before = _python(call, _SNAPSHOT)
    family = ["Prop_A", "Prop_B", "Prop_C", "Prop_D"]
    sheet = tmp_path / "sheet.png"
    measured = _run(call, "style-measure", objects=family, path=str(sheet), size=64, samples=1)
    assert _python(call, _SNAPSHOT) == before
    assert _png(sheet).shape == (128, 128, 4) and [c["name"] for c in measured["sheet"]["cells"]] == family
    proposal = style.propose(measured, "Crates")
    settings = proposal["profile"]["settings"]
    held_out, stranger = (_run(call, "style-measure", objects=[name]) for name in ("Prop_E", "neon"))
    assert style.compare(settings, held_out)["matches"]
    found = {item["feature"] for item in style.compare(settings, stranger)["deviations"]}
    assert {"triangles", "largest_dimension", "bevelled_share", "roughness", "palette", "naming"} <= found
    mixed = style.propose(_run(call, "style-measure", objects=["Prop_A", "neon", "Drum"]), "Mixed")
    assert mixed["confidence"]["overall"] < proposal["confidence"]["overall"]
    _rejected(call, "style-measure", "already exists", objects=["Prop_A"], path=str(sheet))
