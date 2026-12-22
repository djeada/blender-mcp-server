"""A game-export model imported by a real Godot: scale, orientation, materials, animation and collision.

Needs a Godot 4 binary (GODOT_BIN, or `godot` on PATH) and is skipped without one. Godot runs headless with a
timeout, because a script error leaves it idle rather than exiting.
"""

import json
import os
import shutil
import subprocess

import pytest

from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_game_export import _SCENE
from tests.integration.test_mesh_recipes import _python, _run
from tests.integration.test_scene_query import _WIPE

GODOT = os.environ.get("GODOT_BIN") or shutil.which("godot")
needs_godot = pytest.mark.skipif(GODOT is None, reason="needs a Godot 4 binary (GODOT_BIN or godot on PATH)")

_CHECK = """extends SceneTree

func v(value: Vector3) -> Array:
    return [value.x, value.y, value.z]

func walk(node: Node, report: Dictionary) -> void:
    if node is MeshInstance3D:
        var mesh: Mesh = node.mesh
        var box: AABB = node.global_transform * node.get_aabb()
        var entry := {"min": v(box.position), "max": v(box.end), "skin": node.skin != null, "materials": []}
        for index in range(mesh.get_surface_count()):
            var material: BaseMaterial3D = mesh.surface_get_material(index)
            var color := material.albedo_color
            var picture := []
            if material.albedo_texture != null:
                var pixel := material.albedo_texture.get_image()
                if pixel.is_compressed():
                    pixel.decompress()
                var c := pixel.get_pixel(1, 1)
                picture = [pixel.get_width(), c.r, c.g, c.b]
            entry["materials"].append({"name": material.resource_name, "color": [color.r, color.g, color.b],
                "metallic": material.metallic, "roughness": material.roughness, "texture": picture})
        report["meshes"][str(node.name)] = entry
    if node is CollisionShape3D:
        var points: PackedVector3Array = (node.shape as ConvexPolygonShape3D).points
        var low := Vector3.INF
        var high := -Vector3.INF
        for point in points:
            var place: Vector3 = node.global_transform * point
            low = low.min(place)
            high = high.max(place)
        report["colliders"].append({"body": node.get_parent().get_class(), "shape": node.shape.get_class(),
            "min": v(low), "max": v(high)})
    if node is Skeleton3D:
        report["bones"] = []
        for index in range(node.get_bone_count()):
            report["bones"].append(node.get_bone_name(index))
    if node is AnimationPlayer:
        for clip in node.get_animation_list():
            var animation: Animation = node.get_animation(clip)
            report["animations"][clip] = {"length": animation.length, "loop": animation.loop_mode != Animation.LOOP_NONE,
                "tracks": animation.get_track_count()}
    for child in node.get_children():
        walk(child, report)

func tip(scene: Node, seconds: float) -> Array:
    var player: AnimationPlayer = scene.find_children("*", "AnimationPlayer", true, false)[0]
    var skeleton: Skeleton3D = scene.find_children("*", "Skeleton3D", true, false)[0]
    var clip: String = player.get_animation_list()[0]
    player.play(clip)
    player.seek(seconds, true)
    player.advance(0)
    var pose := skeleton.get_bone_global_pose(skeleton.find_bone("arm"))
    return v(skeleton.global_transform * pose * Vector3(0, 1, 0))

func _initialize() -> void:
    var scene: Node = (load("res://model.glb") as PackedScene).instantiate()
    root.add_child(scene)
    await process_frame
    var report := {"meshes": {}, "colliders": [], "animations": {}, "bones": []}
    walk(scene, report)
    report["tip_start"] = tip(scene, 0.0)
    report["tip_middle"] = tip(scene, 0.25)
    var out := FileAccess.open("res://report.json", FileAccess.WRITE)
    out.store_string(JSON.stringify(report))
    out.close()
    quit()
"""


def godot(project, *arguments):
    done = subprocess.run(
        [GODOT, "--headless", "--path", str(project), *arguments],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    log = done.stdout + done.stderr
    assert "SCRIPT ERROR" not in log and "Parse Error" not in log, log[-2000:]
    return log


@needs_godot
def test_godot_sees_the_size_facing_materials_clip_and_collider(call, tmp_path):
    _python(call, _WIPE)
    _python(call, _SCENE)
    _python(
        call,
        """
wood = bpy.data.materials['Wood'].node_tree
wood.nodes['Principled BSDF'].inputs['Roughness'].default_value = 0.3
wood.nodes['Principled BSDF'].inputs['Metallic'].default_value = 1.0
image = bpy.data.images.new('Paint', 16, 16)
image.pixels = [1.0, 0.0, 0.0, 1.0] * 256
image.pack()
painted = bpy.data.materials.new('Painted')
painted.use_nodes = True
node = painted.node_tree.nodes.new('ShaderNodeTexImage')
node.image = image
painted.node_tree.links.new(node.outputs[0], painted.node_tree.nodes['Principled BSDF'].inputs['Base Color'])
bpy.ops.mesh.primitive_cube_add(size=0.2, location=(0, -0.3, 1.5))   # a nose on the figure's front, Blender's -Y
nose = bpy.context.object
nose.name = 'Nose'
nose.data.materials.append(painted)
__result__ = 1
""",
    )
    _run(call, "collision-proxy", objects=["Crate"], shape="box", engine="godot")
    project = tmp_path / "game"
    _run(call, "game-export", objects=["Body", "Crate", "Nose"], clips=["wave"], name="model", output_dir=str(project))
    (project / "project.godot").write_text('config_version=5\n\n[application]\nconfig/name="import-check"\n')
    (project / "check.gd").write_text(_CHECK)
    godot(project, "--import")
    godot(project, "--script", "res://check.gd")
    report = json.loads((project / "report.json").read_text())

    assert set(report["meshes"]) == {"Body", "Crate", "Nose"}  # the collider is no longer a visible mesh
    crate = report["meshes"]["Crate"]
    # Blender (x, y, z) is Godot (x, z, -y): the 1 x 2 x 3 m crate at x 5 stands on the ground
    assert crate["min"] == pytest.approx([4.5, 0, -1], abs=1e-3) and crate["max"] == pytest.approx(
        [5.5, 3, 1], abs=1e-3
    )
    nose = report["meshes"]["Nose"]
    assert nose["min"][2] == pytest.approx(0.2, abs=1e-3) and nose["max"][2] == pytest.approx(0.4, abs=1e-3)

    metal = crate["materials"][0]
    assert (
        metal["name"] == "Wood" and metal["metallic"] == pytest.approx(1) and metal["roughness"] == pytest.approx(0.3)
    )
    # linear (0.4, 0.2, 0.05) as Godot keeps it, in sRGB
    assert metal["color"] == pytest.approx([0.665, 0.485, 0.248], abs=0.01)
    assert nose["materials"][0]["texture"] == pytest.approx([16, 1, 0, 0], abs=0.03)

    assert len(report["colliders"]) == 1
    collider = report["colliders"][0]
    assert collider["body"] == "StaticBody3D" and collider["shape"] == "ConvexPolygonShape3D"
    assert collider["min"] == pytest.approx(crate["min"], abs=2e-3)
    assert collider["max"] == pytest.approx(crate["max"], abs=2e-3)

    assert set(report["bones"]) == {"root", "arm"} and report["meshes"]["Body"]["skin"] is True
    (name, clip), *others = report["animations"].items()
    assert not others and name.startswith("wave") and clip["loop"] is True
    assert clip["length"] == pytest.approx(0.5, abs=0.02) and clip["tracks"] >= 1
    # Godot resamples the clip at 30 frames a second, so the peak between two samples is a little lower.
    # At the start the arm points up; half way it has turned 60 degrees about X, from (0, 1, 1) by one metre
    assert report["tip_start"] == pytest.approx([0, 2, 0], abs=0.01)
    turned = report["tip_middle"]
    assert turned[0] == pytest.approx(0, abs=0.01) and turned[1] == pytest.approx(1.5, abs=0.04)
    assert abs(turned[2]) == pytest.approx(0.866, abs=0.04)
