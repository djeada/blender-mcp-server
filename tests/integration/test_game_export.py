"""Collision proxies and scoped game exports against a real Blender.

Sizes, names and clip lengths are written here and compared with what the exported file holds, which is parsed from
its bytes, not taken from the recipe's own report.
"""

import hashlib
import json
import math
import struct
from pathlib import Path

import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run
from tests.integration.test_mesh_recipes import _rejected as _refused
from tests.integration.test_scene_query import _WIPE

_SCENE = """
import math
for action in list(bpy.data.actions):
    bpy.data.actions.remove(action)
for armature in list(bpy.data.armatures):
    bpy.data.armatures.remove(armature)

def material(name, color):
    made = bpy.data.materials.new(name)
    made.use_nodes = True
    made.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value = (*color, 1)
    return made

def box(name, size, location, paint):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.object
    obj.name = obj.data.name = name
    obj.scale = size
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.data.materials.append(paint)
    return obj

wood = material('Wood', (0.4, 0.2, 0.05))
wood['mcp_resource'] = 'oak-wood@3'
crate = box('Crate', (1, 2, 3), (5, 0, 1.5), wood)
stranger = box('Stranger', (1, 1, 1), (-5, 0, 0), wood)
child = box('Sticker', (0.1, 0.1, 0.1), (5, 0, 3), wood)
child.parent = crate
child.matrix_parent_inverse = crate.matrix_world.inverted()

bpy.ops.object.armature_add(location=(0, 0, 0))
rig = bpy.context.object
rig.name = 'Rig'
bpy.ops.object.mode_set(mode='EDIT')
root = rig.data.edit_bones[0]
root.name, root.head, root.tail = 'root', (0, 0, 0), (0, 0, 1)
arm = rig.data.edit_bones.new('arm')
arm.head, arm.tail, arm.parent = (0, 0, 1), (0, 0, 2), root
bpy.ops.object.mode_set(mode='OBJECT')
body = box('Body', (0.4, 0.4, 2), (0, 0, 1), wood)
for name, test in (('root', lambda z: z < 0), ('arm', lambda z: z >= 0)):
    body.vertex_groups.new(name=name).add([v.index for v in body.data.vertices if test(v.co.z)], 1.0, 'REPLACE')
body.modifiers.new('Armature', 'ARMATURE').object = rig
pose = rig.pose.bones['arm']
pose.rotation_mode = 'XYZ'
for clip, last, angle in (('wave', 13, 60), ('nod', 7, 30), ('secret', 5, 10)):
    rig.animation_data_clear()
    for frame, value in ((1, 0), ((last + 1) // 2, angle), (last, 0)):
        pose.rotation_euler = (math.radians(value), 0, 0)
        pose.keyframe_insert('rotation_euler', frame=frame)
    action = rig.animation_data.action
    action.name = clip
    action.use_fake_user = True
    action.use_cyclic = clip == 'wave'
    action.pose_markers.new('hit').frame = (last + 1) // 2
rig.animation_data.action = bpy.data.actions['secret']
bpy.context.scene.render.fps = 24
bpy.context.scene.frame_set(3)
for obj in bpy.context.view_layer.objects:
    obj.select_set(obj.name == 'Stranger')
bpy.context.view_layer.objects.active = bpy.data.objects['Stranger']
__result__ = True
"""

_EVERYTHING = """
view, scene = bpy.context.view_layer, bpy.context.scene
def matrix(m):
    return [round(v, 5) for row in m for v in row]
__result__ = {
    'objects': {o.name: [matrix(o.matrix_world), o.hide_viewport, o.hide_get(), o.hide_select, o.select_get()]
                for o in view.objects},
    'active': view.objects.active.name if view.objects.active else None,
    'actions': sorted(a.name for a in bpy.data.actions),
    'played': {o.name: [o.animation_data.action.name if o.animation_data.action else None, o.animation_data.use_nla,
                        [[t.name, t.mute, [[s.name, s.mute] for s in t.strips]] for t in o.animation_data.nla_tracks]]
               for o in bpy.data.objects if o.animation_data},
    'pose': {o.name: {b.name: matrix(b.matrix_basis) for b in o.pose.bones}
             for o in bpy.data.objects if o.type == 'ARMATURE'},
    'time': [scene.frame_current, scene.render.fps, scene.render.fps_base],
    'data': [len(bpy.data.meshes), len(bpy.data.materials), len(bpy.data.images)],
}
"""


@pytest.fixture
def scene(call):
    _python(call, _WIPE)
    _python(call, _SCENE)


def _export(call, folder, **arguments):
    return _run(call, "game-export", output_dir=str(folder), **arguments)


def _glb(path):
    data = Path(path).read_bytes()
    size = struct.unpack("<I", data[12:16])[0]
    return json.loads(data[20 : 20 + size])


def _nodes(document):
    joints = {joint for skin in document.get("skins", []) for joint in skin["joints"]}
    return {node["name"]: node for index, node in enumerate(document["nodes"]) if index not in joints}


# --- scope


def test_only_the_named_object_is_written_and_the_scene_is_left_as_it_was(call, scene, tmp_path):
    before = _python(call, _EVERYTHING)
    made = _export(call, tmp_path, objects=["Crate"])
    assert _python(call, _EVERYTHING) == before
    document = _glb(tmp_path / "Crate.glb")
    assert set(_nodes(document)) == {"Crate"} == set(made["exported"])
    assert "animations" not in document and made["verified"]["objects"] is True
    assert set(made["left_out"]["names"]) == {"Stranger", "Sticker", "Rig", "Body"}
    assert made["left_out"]["related"] == {"Sticker": "child of Crate"}
    # Blender's (5, 0, 1.5) is (5, 1.5, 0) with Y up; the 1 x 2 x 3 box becomes 1 x 3 x 2
    assert _nodes(document)["Crate"]["translation"] == pytest.approx([5, 1.5, 0])
    position = document["accessors"][document["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    assert [b - a for a, b in zip(position["min"], position["max"], strict=True)] == pytest.approx([1, 3, 2])


def test_the_manifest_records_files_materials_and_settings(call, scene, tmp_path):
    made = _export(call, tmp_path, objects=["Crate"], name="crate", center_on="Crate", limits={"max_triangles": 12})
    manifest = json.loads(Path(made["manifest"]).read_text())
    assert manifest["format"] == "blender-mcp-export/1" and manifest["triangles"] == 12
    assert manifest["materials"] == [{"name": "Wood", "textures": [], "resource": "oak-wood@3"}]
    assert manifest["objects"][0]["dimensions"] == [1, 2, 3]
    assert [f["file"] for f in manifest["files"]] == ["crate.glb"]
    assert manifest["files"][0]["sha256"] == hashlib.sha256((tmp_path / "crate.glb").read_bytes()).hexdigest()
    assert manifest["settings"]["engine"] == "godot" and manifest["settings"]["axes"]["up"] == "Y"
    assert "translation" not in _nodes(_glb(tmp_path / "crate.glb"))["Crate"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["crate.export.json", "crate.glb"]


def test_a_collection_exports_its_members_only(call, scene, tmp_path):
    _python(
        call,
        "c = bpy.data.collections.new('Pack')\nbpy.context.scene.collection.children.link(c)\n"
        "c.objects.link(bpy.data.objects['Crate'])\nc.objects.link(bpy.data.objects['Sticker'])\n__result__ = 1",
    )
    made = _export(call, tmp_path, collection="Pack")
    assert set(made["exported"]) == {"Crate", "Sticker"}
    document = _glb(tmp_path / "Pack.glb")
    crate = _nodes(document)["Crate"]
    assert [document["nodes"][i]["name"] for i in crate["children"]] == ["Sticker"]


# --- clips


def test_selected_clips_with_rate_loop_and_events_and_no_others(call, scene, tmp_path):
    before = _python(call, _EVERYTHING)
    made = _export(call, tmp_path, objects=["Body"], clips=["wave", "nod"])
    assert _python(call, _EVERYTHING) == before
    document = _glb(tmp_path / "Body.glb")
    assert set(_nodes(document)) == {"Body", "Rig"}
    lengths = {}
    for animation in document["animations"]:
        times = [document["accessors"][s["input"]] for s in animation["samplers"]]
        assert min(t["min"][0] for t in times) == pytest.approx(0)
        lengths[animation["name"]] = max(t["max"][0] for t in times)
    # the looping clip carries the name ending Godot's importer reads; 12 and 6 frames at 24 per second
    assert lengths == pytest.approx({"wave-loop": 0.5, "nod": 0.25})
    wave = next(c for c in made["clips"] if c["name"] == "wave")
    assert wave["loop"] is True and wave["fps"] == 24 and wave["seconds"] == 0.5
    assert wave["events"] == [{"name": "hit", "frame": 7, "seconds": 0.25}]
    assert any("secret" in note for note in made["notes"])


def test_existing_nla_is_neither_exported_nor_changed(call, scene, tmp_path):
    _python(
        call,
        "rig = bpy.data.objects['Rig']\ntrack = rig.animation_data.nla_tracks.new()\ntrack.name = 'Kept'\n"
        "track.strips.new('secret', 1, bpy.data.actions['secret'])\n__result__ = 1",
    )
    before = _python(call, _EVERYTHING)
    _export(call, tmp_path, objects=["Body"], clips=["nod"])
    assert _python(call, _EVERYTHING) == before
    assert [a["name"] for a in _glb(tmp_path / "Body.glb")["animations"]] == ["nod"]


def test_centering_and_a_clips_own_rate_leave_the_scene_alone(call, scene, tmp_path):
    _python(
        call,
        "bpy.data.actions['nod']['mcp_clip'] = {'fps': 12.0}\nbpy.data.objects['Rig'].location = (2, 0, 0)\n"
        "bpy.context.view_layer.update()\n__result__ = 1",
    )
    before = _python(call, _EVERYTHING)
    made = _export(call, tmp_path, objects=["Body"], clips=["nod"], center_on="Rig")
    assert _python(call, _EVERYTHING) == before
    document = _glb(tmp_path / "Body.glb")
    assert _nodes(document)["Rig"].get("translation", [0, 0, 0]) == pytest.approx([0, 0, 0])
    ends = [document["accessors"][s["input"]]["max"][0] for s in document["animations"][0]["samplers"]]
    assert max(ends) == pytest.approx(0.5) and made["clips"][0]["seconds"] == 0.5  # 6 frames at 12, not at 24


def test_an_object_blender_cannot_select_is_refused_with_nothing_written(call, scene, tmp_path):
    _python(
        call,
        "c = bpy.data.collections.new('Off')\nbpy.context.scene.collection.children.link(c)\no = bpy.data.objects['Crate']\n"
        "[k.objects.unlink(o) for k in list(o.users_collection)]\nc.objects.link(o)\nc.hide_viewport = True\n"
        "bpy.context.view_layer.update()\n__result__ = 1",
    )
    before = _python(call, _EVERYTHING)
    _refused(call, "game-export", "Crate", objects=["Crate"], output_dir=str(tmp_path))
    _refused(call, "game-export", "Cannot select exactly", objects=["Crate", "Stranger"], output_dir=str(tmp_path))
    assert _python(call, _EVERYTHING) == before and not list(tmp_path.iterdir())


def test_a_clip_for_another_rig_is_refused(call, scene, tmp_path):
    _refused(
        call, "game-export", "No exported object can play", objects=["Crate"], clips=["wave"], output_dir=str(tmp_path)
    )


# --- checks


@pytest.mark.parametrize(
    ("damage", "check", "message"),
    [
        ("bpy.data.objects['Crate'].scale.x = -1", "scale", "Negative scale"),
        ("bpy.data.objects['Crate'].data.materials.append(None)", "materials", "empty material slot"),
        (
            "m = bpy.data.materials['Wood'].node_tree\nn = m.nodes.new('ShaderNodeTexNoise')\n"
            "m.links.new(n.outputs[0], m.nodes['Principled BSDF'].inputs['Roughness'])",
            "material",
            "procedural",
        ),
        (
            "i = bpy.data.images.new('Gone', 8, 8)\ni.source = 'FILE'\ni.filepath = '/nowhere/gone.png'\n"
            "m = bpy.data.materials['Wood'].node_tree\nn = m.nodes.new('ShaderNodeTexImage')\nn.image = i\n"
            "m.links.new(n.outputs[0], m.nodes['Principled BSDF'].inputs['Base Color'])",
            "texture",
            "missing",
        ),
    ],
)
def test_a_failed_check_stops_the_export_until_an_exception_explains_it(call, scene, tmp_path, damage, check, message):
    _python(call, damage + "\n__result__ = 1")
    _refused(call, "game-export", f"(?i)not exported.*{check}.*{message}", objects=["Crate"], output_dir=str(tmp_path))
    assert not list(tmp_path.iterdir())
    looked = _export(call, tmp_path, objects=["Crate"], dry_run=True)
    assert looked["status"] == "fail" and looked["path"] is None and not list(tmp_path.iterdir())
    made = _export(call, tmp_path, objects=["Crate"], exceptions=[{"check": check, "reason": "known, see art notes"}])
    accepted = [c for c in made["checks"] if c["status"] == "exception"]
    assert accepted and all(c["reason"] == "known, see art notes" for c in accepted)
    assert (tmp_path / "Crate.glb").is_file()


def test_budgets_weights_and_left_out_rigs_fail(call, scene, tmp_path):
    folder = str(tmp_path)
    _refused(
        call, "game-export", "12 triangles of 11", objects=["Crate"], output_dir=folder, limits={"max_triangles": 11}
    )
    _refused(call, "game-export", "which is left out", objects=["Body"], output_dir=folder, armature=False)
    _python(call, "bpy.data.objects['Body'].vertex_groups.clear()\n__result__ = 1")
    _refused(call, "game-export", "follow no bone", objects=["Body"], output_dir=folder)
    # an exception for something else does not open the gate
    _refused(
        call, "game-export", "follow no bone", objects=["Body"], output_dir=folder,
        exceptions=[{"check": "scale", "reason": "irrelevant"}],
    )  # fmt: skip


def test_files_of_others_are_not_overwritten(call, scene, tmp_path):
    (tmp_path / "Crate.glb").write_text("mine")
    _refused(call, "game-export", "already exists", objects=["Crate"], output_dir=str(tmp_path))
    # replace covers only what an earlier export of this name listed
    _refused(call, "game-export", "no earlier export", objects=["Crate"], output_dir=str(tmp_path), on_exists="replace")
    assert (tmp_path / "Crate.glb").read_text() == "mine"
    assert [p.name for p in tmp_path.iterdir()] == ["Crate.glb"]
    _export(call, tmp_path / "own", objects=["Crate"])
    again = _export(call, tmp_path / "own", objects=["Crate"], on_exists="replace")
    assert again["status"] in ("pass", "warn")


def test_replace_never_deletes_outside_the_folder(call, scene, tmp_path):
    outside = tmp_path / "keep.txt"
    outside.write_text("keep")
    made = _export(call, tmp_path / "out", objects=["Crate"])
    manifest = json.loads(Path(made["manifest"]).read_text())
    digest = hashlib.sha256(b"keep").hexdigest()
    for name in ("old.png", "changed.png"):
        (tmp_path / "out" / name).write_text("keep")
    manifest["files"] += [{"file": f, "sha256": digest} for f in ("../keep.txt", "old.png")]
    manifest["files"].append({"file": "changed.png", "sha256": "0" * 64})
    Path(made["manifest"]).write_text(json.dumps(manifest))
    _export(call, tmp_path / "out", objects=["Crate"], on_exists="replace")
    assert outside.read_text() == "keep"
    # a file only the earlier export used goes, unless someone has changed it since
    assert not (tmp_path / "out/old.png").exists() and (tmp_path / "out/changed.png").exists()
    (tmp_path / "Crate.export.json").write_text("{}")
    _refused(call, "game-export", "no earlier export", objects=["Crate"], output_dir=str(tmp_path), on_exists="replace")
    assert (tmp_path / "Crate.export.json").read_text() == "{}"


# --- lods, collision, formats


def test_lods_and_colliders_come_along_and_can_be_left_out(call, scene, tmp_path):
    _python(
        call,
        "bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12, location=(0, 9, 0))\n"
        "o = bpy.context.object\no.name = 'Ball'\no.data.materials.append(bpy.data.materials['Wood'])\n__result__ = 1",
    )
    _run(call, "generate-lods", object="Ball", ratios=[0.5, 0.2])
    _run(call, "collision-proxy", objects=["Ball"], shape="convex", max_triangles=64)
    made = _export(call, tmp_path, objects=["Ball"])
    assert set(_nodes(_glb(tmp_path / "Ball.glb"))) == {"Ball", "Ball_LOD1", "Ball_LOD2", "Ball-convcolonly"}
    manifest = json.loads(Path(made["manifest"]).read_text())
    assert manifest["lods"] == {"Ball": ["Ball_LOD1", "Ball_LOD2"]}
    assert manifest["collisions"][0]["source"] == "Ball" and manifest["collisions"][0]["triangles"] <= 64
    lean = _export(call, tmp_path, objects=["Ball"], name="lean", lods=False, collisions=False)
    assert lean["exported"] == ["Ball"]
    assert set(lean["left_out"]["related"]) == {"Ball_LOD1", "Ball_LOD2", "Ball-convcolonly"}
    # a collider edited into something hollow is caught
    _python(
        call,
        "import bmesh\nm = bpy.data.objects['Ball-convcolonly'].data\nb = bmesh.new()\nb.from_mesh(m)\n"
        "b.faces.ensure_lookup_table()\nbmesh.ops.delete(b, geom=[b.faces[0]], context='FACES')\nb.to_mesh(m)\n__result__ = 1",
    )
    _refused(call, "game-export", "not a closed convex", objects=["Ball"], name="bad", output_dir=str(tmp_path))


def test_modifiers_are_applied_in_the_file_only(call, scene, tmp_path):
    _python(call, "bpy.data.objects['Crate'].modifiers.new('Array', 'ARRAY').count = 3\n__result__ = 1")
    made = _export(call, tmp_path, objects=["Crate"])
    assert json.loads(Path(made["manifest"]).read_text())["triangles"] == 36
    document = _glb(tmp_path / "Crate.glb")
    assert document["accessors"][document["meshes"][0]["primitives"][0]["indices"]]["count"] == 108
    assert _python(call, "o = bpy.data.objects['Crate']\n__result__ = [len(o.data.polygons), len(o.modifiers)]") == [
        6,
        1,
    ]


_MODIFIED = """
body = bpy.data.objects['Body']
body.modifiers.new('Hidden', 'BEVEL').show_viewport = False
body.modifiers.new('Subdivision', 'SUBSURF').levels = 1
__result__ = 1
"""

_BODY = """
body = bpy.data.objects['Body']
__result__ = [body.data.name, len(body.data.vertices), sorted(m.name for m in bpy.data.meshes),
              [[m.name, m.show_viewport, m.show_render] for m in body.modifiers]]
"""


def test_an_animated_mesh_keeps_its_skin_with_modifiers_applied_and_the_source_untouched(call, scene, tmp_path):
    _python(call, _MODIFIED)
    before, everything = _python(call, _BODY), _python(call, _EVERYTHING)
    _export(call, tmp_path, objects=["Body"], name="still")
    _export(call, tmp_path, objects=["Body"], name="moving", clips=["wave"])
    assert _python(call, _BODY) == before and _python(call, _EVERYTHING) == everything
    still, moving = _glb(tmp_path / "still.glb"), _glb(tmp_path / "moving.glb")
    assert [m["name"] for m in moving["meshes"]] == ["Body"]

    def shape(document):
        primitive = document["meshes"][0]["primitives"][0]
        point = document["accessors"][primitive["attributes"]["POSITION"]]
        return sorted(primitive["attributes"]), point["count"], point["min"], point["max"]

    assert shape(moving) == shape(still) and "WEIGHTS_0" in shape(moving)[0]
    assert len(moving["skins"]) == 1 and len(moving["animations"]) == 1


def test_the_scene_collection_exports_everything(call, scene, tmp_path):
    made = _export(call, tmp_path, collection="Scene Collection", name="all")
    assert set(made["exported"]) == {"Crate", "Stranger", "Sticker", "Rig", "Body"}


@pytest.mark.parametrize("engine", ["unity", "unreal"])
def test_fbx_presets_reimport_at_the_same_size_with_only_the_chosen_clip(call, scene, tmp_path, engine):
    made = _export(call, tmp_path, objects=["Body"], engine=engine, clips=["nod"])
    assert made["path"].endswith("Body.fbx") and made["verified"]["objects"] is True
    assert any("not been verified" in note for note in made["notes"])
    data = (tmp_path / "Body.fbx").read_bytes()
    assert b"nod" in data and b"wave" not in data and b"Stranger" not in data
    size = _python(
        call,
        """
known = set(bpy.data.objects)
bpy.ops.import_scene.fbx(filepath=args['path'])
new = [o for o in bpy.data.objects if o not in known]
body = next(o for o in new if o.type == 'MESH')
bpy.context.view_layer.update()
corners = [body.matrix_world @ v.co for v in body.data.vertices]
__result__ = [round(max(c[i] for c in corners) - min(c[i] for c in corners), 3) for i in range(3)]
""",
        path=made["path"],
    )
    assert size == pytest.approx([0.4, 0.4, 2], abs=0.01)


def test_gltf_keeps_textures_beside_the_model(call, scene, tmp_path):
    _python(
        call,
        "i = bpy.data.images.new('Paint', 16, 16)\ni.pack()\nm = bpy.data.materials['Wood'].node_tree\n"
        "n = m.nodes.new('ShaderNodeTexImage')\nn.image = i\n"
        "m.links.new(n.outputs[0], m.nodes['Principled BSDF'].inputs['Base Color'])\n__result__ = 1",
    )
    made = _export(call, tmp_path, objects=["Crate"], format="gltf")
    names = {f["file"] for f in made["files"]}
    assert names == {"Crate.gltf", "Crate.bin", "Paint.png"} and all((tmp_path / n).is_file() for n in names)
    _refused(call, "game-export", "already exists", objects=["Crate"], format="gltf", output_dir=str(tmp_path))


# --- collision proxies


def _proxy(call, **arguments):
    return _run(call, "collision-proxy", **arguments)


def test_box_and_names_for_each_engine(call, scene):
    expected = {
        "godot": "Crate-convcolonly",
        "unreal": "UBX_Crate_01",
        "unity": "Crate_COL",
        "plain": "Crate_COL",
    }
    for engine, name in expected.items():
        made = _proxy(call, objects=["Crate"], shape="box", engine=engine, on_exists="replace")
        proxy = made["proxies"][0]
        assert proxy["name"] == name and proxy["triangles"] == 12 and proxy["coverage"] == 1
        assert proxy["volume_ratio"] == pytest.approx(1, abs=1e-3) and proxy["overshoot"] < 1e-4
    state = _python(
        call,
        """
p, c = bpy.data.objects['Crate_COL'], bpy.data.objects['Crate']
__result__ = [list(p.location), [round(v, 4) for v in p.dimensions], p.rigid_body is None, len(p.data.materials),
              p.hide_render, p['mcp_collision']['source'], c.rigid_body is None,
              sum('mcp_collision' in o for o in bpy.data.objects)]
""",
    )
    assert state == [[5, 0, 1.5], [1, 2, 3], True, 0, True, "Crate", True, 1]


def test_rotated_scaled_sources_get_a_fitting_proxy_with_applied_scale(call, scene):
    _python(
        call,
        "o = bpy.data.objects['Crate']\no.scale = (2, 1, 0.5)\no.rotation_euler = (0.3, 0.5, 0.7)\n__result__ = 1",
    )
    proxy = _proxy(call, objects=["Crate"], shape="convex")["proxies"][0]
    assert proxy["coverage"] == 1 and proxy["overshoot"] < 1e-4 and proxy["triangles"] == 12
    fit = _python(
        call,
        """
p, c = bpy.data.objects['Crate-convcolonly'], bpy.data.objects['Crate']
bpy.context.view_layer.update()
a = sorted(tuple(round(x, 3) + 0.0 for x in p.matrix_world @ v.co) for v in p.data.vertices)
b = sorted(tuple(round(x, 3) + 0.0 for x in c.matrix_world @ v.co) for v in c.data.vertices)
__result__ = [max(abs(x - y) for i, j in zip(a, b) for x, y in zip(i, j)), [round(s, 5) for s in p.scale]]
""",
    )
    assert fit[0] <= 0.002 and fit[1] == [1, 1, 1]


@pytest.mark.parametrize("shape", ["sphere", "capsule", "convex"])
def test_convex_shapes_hold_every_vertex_of_a_dense_mesh(call, scene, shape):
    _python(
        call,
        "bpy.ops.mesh.primitive_monkey_add(location=(0, 6, 0))\no = bpy.context.object\no.name = 'Head'\n"
        "o.scale = (1, 1, 2)\n__result__ = 1",
    )
    made = _proxy(call, objects=["Head"], shape=shape, max_triangles=40, max_overshoot=1)
    proxy = made["proxies"][0]
    assert proxy["closed"] and proxy["convex"] and proxy["coverage"] == 1, proxy
    assert proxy["uncovered_distance"] < 1e-4 and proxy["status"] == "pass"
    if shape == "convex":
        assert proxy["triangles"] <= 40
    # independently: no source vertex lies beyond any face plane of the proxy
    beyond = _python(
        call,
        """
p, c = bpy.data.objects['Head-convcolonly'], bpy.data.objects['Head']
bpy.context.view_layer.update()
points = [p.matrix_world.inverted() @ c.matrix_world @ v.co for v in c.data.vertices]
__result__ = max((q - p.data.vertices[f.vertices[0]].co).dot(f.normal) for f in p.data.polygons for q in points)
""",
    )
    assert beyond < 1e-3


def test_parts_and_simplified_meshes(call, scene):
    _python(
        call,
        "for x in (0, 3):\n    bpy.ops.mesh.primitive_uv_sphere_add(location=(x, 12, 0))\n    bpy.context.object.name = f'P{x}'\n"
        "bpy.data.objects['P0'].select_set(True)\nbpy.ops.object.join()\nbpy.context.object.name = 'Pair'\n__result__ = 1",
    )
    whole = _proxy(call, objects=["Pair"], shape="convex")["proxies"][0]
    parts = _proxy(call, objects=["Pair"], shape="convex", per_part=True, on_exists="replace")["proxies"]
    assert [p["name"] for p in parts] == ["Pair_01-convcolonly", "Pair_02-convcolonly"]
    # one hull bridges the gap between the balls, two hulls do not
    assert whole["overshoot"] > 0.4 and all(p["overshoot"] < 0.2 for p in parts)
    simple = _proxy(call, objects=["Pair"], shape="simplified", max_triangles=200, on_exists="replace")
    assert simple["proxies"][0]["name"] == "Pair-colonly" and simple["proxies"][0]["triangles"] <= 200
    assert any("static" in note for note in simple["notes"])


def test_proxy_refusals_change_nothing(call, scene):
    _refused(call, "collision-proxy", "not a mesh", objects=["Rig"])
    _refused(call, "collision-proxy", "Unreal imports only", objects=["Crate"], engine="unreal", shape="simplified")
    _python(
        call, "bpy.ops.mesh.primitive_plane_add(location=(0, 20, 0))\nbpy.context.object.name = 'Flat'\n__result__ = 1"
    )
    _refused(call, "collision-proxy", "flat", objects=["Flat"])
    assert _proxy(call, objects=["Flat"], shape="box")["proxies"][0]["closed"]
    _proxy(call, objects=["Crate"])
    _refused(call, "collision-proxy", "already exist", objects=["Crate"])
    _python(call, "bpy.data.objects['Crate-convcolonly'].data.vertices[0].co.x += 1\n__result__ = 1")
    _refused(call, "collision-proxy", "edited", objects=["Crate"], on_exists="replace")
    _refused(call, "collision-proxy", "itself a collision proxy", objects=["Crate-convcolonly"])


def test_a_proxy_that_overshoots_is_reported(call, scene):
    proxy = _proxy(call, objects=["Body"], shape="sphere")["proxies"][0]
    # a ball round a 0.4 x 0.4 x 2 post reaches about 0.8 m past its sides
    assert proxy["overshoot"] == pytest.approx(math.hypot(1, 0.2, 0.2) - 0.2, abs=0.12)
    assert proxy["status"] == "warn" and "past its surface" in proxy["problems"][0]
