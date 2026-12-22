"""The shared texture atlas against a real Blender: layout, density, baked values, preserved originals."""

import json
from pathlib import Path

import numpy as np
import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run
from tests.integration.test_mesh_recipes import _rejected as _refused
from tests.integration.test_scene_query import _WIPE
from tests.integration.test_sprites import decode_png

SIDE = 256

_PROPS = """
def paint(name, color, roughness, metallic, resource=None):
    made = bpy.data.materials.new(name)
    made.use_nodes = True
    shader = made.node_tree.nodes['Principled BSDF']
    shader.inputs['Base Color'].default_value = (*color, 1)
    shader.inputs['Roughness'].default_value = roughness
    shader.inputs['Metallic'].default_value = metallic
    if resource:
        made['mcp_resource'] = resource
    return made
red = paint('Red', (0.5, 0.0, 0.0), 0.25, 0.0, 'red-paint@2')
steel = paint('Steel', (0.0, 0.0, 0.5), 0.75, 1.0)
def cube(name, size, x, materials):
    bpy.ops.mesh.primitive_cube_add(size=size, location=(x, 0, 0))
    obj = bpy.context.object
    obj.name = name
    for item in materials:
        obj.data.materials.append(item)
    return obj
cube('Crate', 1.0, 0, [red])
chest = cube('Chest', 0.5, 3, [red, steel])
chest.data.polygons[0].material_index = 1
cube('Block', 1.0, 6, [steel])
for obj in bpy.context.view_layer.objects:
    obj.select_set(obj.name == 'Block')
bpy.context.view_layer.objects.active = bpy.data.objects['Block']
__result__ = True
"""

_ORIGINALS = """
s = bpy.context.scene
view = bpy.context.view_layer
__result__ = {
    'objects': {n: [[m.name for m in bpy.data.objects[n].data.materials], [u.name for u in bpy.data.objects[n].data.uv_layers],
                    [round(c, 5) for l in bpy.data.objects[n].data.uv_layers.active.data for c in l.uv]
                    if bpy.data.objects[n].data.uv_layers else [],
                    list(bpy.data.objects[n].location), bpy.data.objects[n].hide_render, bpy.data.objects[n].select_get()]
                for n in args['names']},
    'materials': {m.name: len(m.node_tree.nodes) for m in bpy.data.materials if 'mcp_texture_atlas' not in m},
    'render': [s.render.engine, s.cycles.samples, s.cycles.device, s.render.bake.margin],
    'active': view.objects.active.name if view.objects.active else None,
}
"""
NAMES = ["Crate", "Chest", "Block"]


@pytest.fixture
def props(call):
    _python(call, _WIPE)
    _python(call, _PROPS)


def _atlas(call, folder, **arguments):
    wanted = {"objects": NAMES, "resolution": SIDE, "samples": 2, "output_dir": str(folder), **arguments}
    return _run(call, "texture-atlas", **wanted)


def _picture(folder, name):
    return decode_png(Path(folder, name).read_bytes())[::-1].astype(int)  # bottom row first, as UVs count


def _under(made, folder, name):
    """Texels in the middle of each object's islands, by source material name."""
    document = json.loads(Path(made["manifest"]).read_text())
    picture = _picture(folder, name)
    return {
        record["object"]: [
            picture[y + h // 2, x + w // 2, :3].tolist() for x, y, w, h in (i["rect"] for i in record["islands"])
        ]
        for record in document["objects"]
    }


def test_props_share_one_material_and_keep_their_originals(call, props, tmp_path):
    before = _python(call, _ORIGINALS, names=NAMES)
    made = _atlas(call, tmp_path, maps=["base_color", "ao", "roughness", "metallic", "normal"], packing="orm")
    assert _python(call, _ORIGINALS, names=NAMES) == before
    assert made["before"] == {"materials": 2, "draws": 4} and made["after"] == {"materials": 1, "draws": 3}
    state = _python(
        call,
        """
__result__ = {n: [[m.name for m in bpy.data.objects[n].data.materials], [u.name for u in bpy.data.objects[n].data.uv_layers]]
              for n in args['names']}""",
        names=made["copies"],
    )
    assert state == {f"{n}_Atlas": [["Atlas"], ["Atlas"]] for n in NAMES}
    assert {f["map"] for f in made["files"]} == {"base_color", "normal", "orm"}
    # linear 0.5 is 188 in sRGB; steel keeps its blue although a metal has no diffuse light
    colors = _under(made, tmp_path, "Atlas_base_color.png")
    assert all(np.allclose(c, [188, 0, 0], atol=2) for c in colors["Crate"])
    assert all(np.allclose(c, [0, 0, 188], atol=2) for c in colors["Block"])
    record = next(r for r in json.loads(Path(made["manifest"]).read_text())["objects"] if r["object"] == "Chest")
    x, y, w, h = record["islands"][0]["rect"]
    region = _picture(tmp_path, "Atlas_base_color.png")[y : y + h, x : x + w, :3].reshape(-1, 3)
    reds, blues = (int((np.abs(region - c).max(axis=1) <= 2).sum()) for c in ([188, 0, 0], [0, 0, 188]))
    assert 4.5 < reds / blues < 6.5  # five red faces and one blue one (red also fills the island's edges)
    packed = _under(made, tmp_path, "Atlas_orm.png")
    assert all(c[0] > 250 and abs(c[1] - 64) <= 1 and c[2] == 0 for c in packed["Crate"])
    assert all(c[0] > 250 and abs(c[1] - 191) <= 1 and c[2] == 255 for c in packed["Block"])
    assert all(np.allclose(c, [128, 128, 255], atol=2) for c in _under(made, tmp_path, "Atlas_normal.png")["Crate"])


def test_material_ids_resources_and_faces_are_recorded(call, props, tmp_path):
    made = _atlas(call, tmp_path, maps=["base_color"])
    document = json.loads(Path(made["manifest"]).read_text())
    assert document["format"] == "blender-mcp-texture-atlas/1" and document["material_ids"] == ["Red", "Steel"]
    chest = next(r for r in document["objects"] if r["object"] == "Chest")
    assert chest["materials"] == [
        {"id": 0, "name": "Red", "slot": 0, "faces": 5, "resource": "red-paint@2"},
        {"id": 1, "name": "Steel", "slot": 1, "faces": 1},
    ]
    ids = _python(
        call,
        "a = bpy.data.objects['Chest_Atlas'].data.attributes['mcp_source_material']\n__result__ = [d.value for d in a.data]",
    )
    assert ids == [1, 0, 0, 0, 0, 0]


def test_density_is_equal_islands_are_apart_and_the_layout_repeats(call, props, tmp_path):
    first = _atlas(call, tmp_path / "a", maps=["base_color"], padding=6)
    density = _python(
        call,
        """
import math
result = []
for name in args['names']:
    obj = bpy.data.objects[name]
    uv = obj.data.uv_layers['Atlas'].data
    for p in obj.data.polygons:
        q = [uv[i].uv for i in p.loop_indices]
        area = abs(sum(q[i].x * q[i - 1].y - q[i - 1].x * q[i].y for i in range(len(q)))) / 2
        result.append(math.sqrt(area / p.area) * args['side'])
__result__ = [min(result), max(result)]""",
        names=first["copies"],
        side=SIDE,
    )
    assert density == pytest.approx([first["texel_density"]] * 2, rel=1e-3)
    rects = [i["rect"] for r in json.loads(Path(first["manifest"]).read_text())["objects"] for i in r["islands"]]
    for index, (x, y, w, h) in enumerate(rects):
        assert x >= 3 and y >= 3 and x + w <= SIDE - 3 and y + h <= SIDE - 3
        for ox, oy, ow, oh in rects[index + 1 :]:
            assert x + w + 6 <= ox or ox + ow + 6 <= x or y + h + 6 <= oy or oy + oh + 6 <= y
    again = _atlas(call, tmp_path / "b", maps=["base_color"], padding=6, name="Second", suffix="_Two")
    assert again["layout_hash"] == first["layout_hash"]
    assert (tmp_path / "a/Atlas_base_color.png").read_bytes() == (tmp_path / "b/Second_base_color.png").read_bytes()
    moved = _atlas(call, tmp_path / "c", maps=["base_color"], padding=8, name="Third", suffix="_Three")
    assert moved["layout_hash"] != first["layout_hash"]


def test_padding_is_filled_and_mips_are_measured(call, props, tmp_path):
    _python(
        call,
        "for n, x, m in (('Crate', 0, 'Red'), ('Block', 6, 'Steel')):\n"
        "    bpy.data.objects.remove(bpy.data.objects[n])\n"
        "    bpy.ops.mesh.primitive_plane_add(size=1, location=(x, 0, 0))\n"
        "    bpy.context.object.name = n\n    bpy.context.object.data.materials.append(bpy.data.materials[m])\n__result__ = 1",
    )
    wide = _atlas(call, tmp_path / "wide", maps=["base_color"], padding=16, mip_levels=3)
    assert wide["checks"]["mips"]["status"] == "pass" and wide["checks"]["mips"]["safe_levels"] >= 3
    picture = _picture(tmp_path / "wide", "Atlas_base_color.png")
    record = json.loads(Path(wide["manifest"]).read_text())["objects"][0]
    x, y, w, h = record["islands"][0]["rect"]
    assert np.allclose(picture[y - 6 : y + h + 6, x - 6 : x + w + 6, :3], [188, 0, 0], atol=2)
    tight = _atlas(call, tmp_path / "tight", maps=["base_color"], padding=0, mip_levels=4, name="Tight", suffix="_T")
    assert tight["status"] == "warn" and tight["checks"]["mips"]["safe_levels"] < 4


def test_procedural_and_mixed_materials_modifiers_and_scale(call, props, tmp_path):
    _python(
        call,
        """
m = bpy.data.materials['Red']
t = m.node_tree
mix, glossy = t.nodes.new('ShaderNodeMixShader'), t.nodes.new('ShaderNodeBsdfDiffuse')
glossy.inputs['Color'].default_value = (0, 0.5, 0, 1)
mix.inputs[0].default_value = 0.5
out = next(n for n in t.nodes if n.type == 'OUTPUT_MATERIAL')
t.links.new(t.nodes['Principled BSDF'].outputs[0], mix.inputs[1])
t.links.new(glossy.outputs[0], mix.inputs[2])
t.links.new(mix.outputs[0], out.inputs['Surface'])
crate = bpy.data.objects['Crate']
crate.modifiers.new('Array', 'ARRAY').count = 2
crate.scale = (2, 2, 2)
__result__ = 1""",
    )
    made = _atlas(call, tmp_path, objects=["Crate"], maps=["base_color", "roughness"])
    color = _under(made, tmp_path, "Atlas_base_color.png")["Crate"][0]
    assert np.allclose(color, [137, 137, 0], atol=3)  # half of 0.5 red and half of 0.5 green, linear 0.25
    assert np.allclose(_under(made, tmp_path, "Atlas_roughness.png")["Crate"][0], 159, atol=2)  # (0.25 + 1) / 2
    state = _python(
        call,
        "c, o = bpy.data.objects['Crate_Atlas'], bpy.data.objects['Crate']\n"
        "__result__ = [len(c.data.polygons), len(c.modifiers), len(o.data.polygons), len(o.modifiers), list(c.scale)]",
    )
    assert state == [12, 0, 6, 1, [2, 2, 2]]


def test_objects_without_uvs_are_unwrapped_on_the_copy(call, props, tmp_path):
    _python(call, "d = bpy.data.objects['Crate'].data\nd.uv_layers.remove(d.uv_layers[0])\n__result__ = 1")
    made = _atlas(call, tmp_path, maps=["base_color"])
    assert any("Crate" in note for note in made["notes"])
    assert _python(call, "__result__ = len(bpy.data.objects['Crate'].data.uv_layers)") == 0


def test_refusals_change_nothing_and_write_nothing(call, props, tmp_path):
    base = {"objects": NAMES, "output_dir": str(tmp_path / "out"), "resolution": SIDE}
    _refused(call, "texture-atlas", "over the budget", **base, budget_mb=0.5)
    _refused(call, "texture-atlas", "does not fit", **base, texel_density=5000)
    _refused(call, "texture-atlas", "packing orm needs", **base, packing="orm")
    _refused(call, "texture-atlas", "power of two", **{**base, "resolution": 300})
    _python(
        call,
        "l = bpy.data.objects['Crate'].data.uv_layers.active.data\n"
        "for i, d in enumerate(l): d.uv = ((0, 0), (1, 0), (1, 1), (0, 1))[i % 4]\n__result__ = 1",
    )
    # every face on the same square: folded onto each other, so each gets its own texels
    outcome = _atlas(call, tmp_path / "stacked", maps=["base_color"], name="Stacked", suffix="_S")
    assert outcome["checks"]["overlap"]["texels"] <= 2
    document = json.loads(Path(outcome["manifest"]).read_text())
    assert len(next(r for r in document["objects"] if r["object"] == "Crate")["islands"]) == 6
    _python(
        call,
        """
import math
# a ramp that winds round twice: seen from above it covers itself, though no two neighbours are folded
points, faces = [], []
for i in range(33):
    a = i * math.pi / 8
    points += [(math.cos(a), math.sin(a), i * 0.1), (2 * math.cos(a), 2 * math.sin(a), i * 0.1)]
for i in range(32):
    faces.append((2 * i, 2 * i + 1, 2 * i + 3, 2 * i + 2))
mesh = bpy.data.meshes.new('Ramp')
mesh.from_pydata(points, [], faces)
layer = mesh.uv_layers.new()
for loop, item in zip(mesh.loops, layer.data):
    co = mesh.vertices[loop.vertex_index].co
    item.uv = (co.x, co.y)
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Ramp', mesh))
__result__ = 1""",
    )
    _refused(call, "texture-atlas", "'Ramp' overlap inside", **{**base, "objects": ["Crate", "Ramp"]})
    # Blender's smart projection flattens this ramp onto itself too, so the advice changes
    _refused(call, "texture-atlas", "mark seams", **{**base, "objects": ["Ramp"]}, unwrap="smart")
    _python(
        call,
        "m = bpy.data.materials['Red'].node_tree\ng = m.nodes.new('ShaderNodeBsdfGlass')\n"
        "m.links.new(g.outputs[0], next(n for n in m.nodes if n.type == 'OUTPUT_MATERIAL').inputs['Surface'])\n__result__ = 1",
    )
    _refused(call, "texture-atlas", "uses the shader Glass", **{**base, "objects": ["Crate"]})
    assert not (tmp_path / "out").exists()


def test_faces_folded_onto_each_other_get_their_own_texels(call, props, tmp_path):
    _python(
        call,
        """
mesh = bpy.data.meshes.new('Wings')
mesh.from_pydata([(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0), (-1, 1, 0), (-1, 0, 0)], [], [(0, 3, 2, 1), (0, 1, 4, 5)])
layer = mesh.uv_layers.new()
for loop, item in zip(mesh.loops, layer.data):
    co = mesh.vertices[loop.vertex_index].co
    item.uv = (abs(co.x), co.y)   # the left wing mirrored onto the right one
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Wings', mesh))
mesh.materials.append(bpy.data.materials['Red'])
__result__ = 1""",
    )
    made = _atlas(call, tmp_path, objects=["Wings"], maps=["base_color"])
    record = json.loads(Path(made["manifest"]).read_text())["objects"][0]
    assert len(record["islands"]) == 2 and made["checks"]["overlap"]["texels"] == 0


def test_replace_rebuilds_its_own_and_respects_others(call, props, tmp_path):
    _atlas(call, tmp_path, maps=["base_color"])
    base = {"objects": NAMES, "output_dir": str(tmp_path), "resolution": SIDE, "maps": ["base_color"]}
    _refused(call, "texture-atlas", "already exists", **base)
    made = _atlas(call, tmp_path, maps=["base_color"], on_exists="replace")
    assert made["copies"] == [f"{n}_Atlas" for n in NAMES] and made["material"] == made["collection"] == "Atlas"
    left = _python(
        call,
        "__result__ = [sum('mcp_texture_atlas' in o for o in getattr(bpy.data, k)) for k in ('objects', 'materials', 'collections', 'images')]",
    )
    assert left == [3, 1, 1, 1]
    _python(call, "bpy.data.objects['Crate'].data.materials[0] = bpy.data.materials['Atlas']\n__result__ = 1")
    _refused(call, "texture-atlas", "uses the atlas material", **base, on_exists="replace")
    _python(call, "bpy.data.materials.new('Taken')\n__result__ = 1")
    _refused(call, "texture-atlas", "exists; choose another", **base, name="Taken")
