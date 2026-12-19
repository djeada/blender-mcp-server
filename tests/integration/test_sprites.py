"""The sprite recipes against a real Blender: framing, directions, scale, isolation, checks and the atlas.

The subject is a small rig (a body whose feet are on the ground, a nose on its -Y front, an arm that swings with a
bone), so what the camera sees follows from sizes written here, not from the output.
"""

import base64
import json
import math
import re
import struct
from pathlib import Path

import numpy as np
import pytest

from blender_mcp_server.recipes import get_recipe
from blender_mcp_server.shared import protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python, _run
from tests.integration.test_scene_query import _WIPE

ATLAS_SOURCE = get_recipe("sprite-atlas").source()
RENDER_SOURCE = get_recipe("sprite-render").source()
SIDE = 96


def _decoder():
    space = {"args": {}}
    exec(ATLAS_SOURCE, space)
    return space["decode_png"]


decode_png = _decoder()

_RIG = """
import math
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj)
for action in list(bpy.data.actions):
    bpy.data.actions.remove(action)

def cube(name, size, location, color):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.scale = size
    bpy.ops.object.transform_apply(scale=True)
    material = bpy.data.materials.new(name + 'Mat')
    material.use_nodes = True
    material.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value = (*color, 1)
    obj.data.materials.append(material)
    return obj

bpy.ops.object.armature_add(location=(0, 0, 0))
rig = bpy.context.object
rig.name = 'Rig'
bpy.ops.object.mode_set(mode='EDIT')
bone = rig.data.edit_bones[0]
bone.name = 'arm'
bone.head, bone.tail = (0.6, 0, 1.6), (0.6, 0, 0.8)
bpy.ops.object.mode_set(mode='OBJECT')
body = cube('Body', (0.8, 0.5, 1.6), (0, 0, 0.8), (0.8, 0.2, 0.2))
nose = cube('Nose', (0.2, 0.3, 0.2), (0, -0.4, 1.3), (0.1, 0.9, 0.1))
arm = cube('Arm', (0.2, 0.2, 0.8), (0.6, 0, 1.2), (0.2, 0.2, 0.9))
for part in (body, nose, arm):
    part.parent = rig
    part.matrix_parent_inverse = rig.matrix_world.inverted()
    modifier = part.modifiers.new('Armature', 'ARMATURE')
    modifier.object = rig
    group = part.vertex_groups.new(name='arm' if part is arm else 'root')
    group.add([v.index for v in part.data.vertices], 1.0, 'REPLACE')
bpy.context.view_layer.objects.active = rig
pose = rig.pose.bones['arm']
pose.rotation_mode = 'XYZ'
for frame, angle in ((1, -30), (5, 30), (9, -30)):
    pose.rotation_euler = (math.radians(angle), 0, 0)
    pose.keyframe_insert('rotation_euler', frame=frame)
rig.animation_data.action.name = 'swing'
rig.animation_data.action = None  # the recipe plays it; nothing plays it until then
bpy.context.scene.frame_set(1)
__result__ = True
"""

_SNAPSHOT = """
s = bpy.context.scene
r = s.render
c = s.cycles
rig = bpy.data.objects.get('Rig')
__result__ = {
    'render': [r.engine, r.resolution_x, r.resolution_y, r.resolution_percentage, r.film_transparent,
               r.dither_intensity, r.image_settings.file_format, r.image_settings.color_mode, r.use_compositing],
    'view': [s.view_settings.view_transform, s.view_settings.look, s.view_settings.exposure, s.view_settings.gamma],
    'cycles': [c.samples, c.device, c.use_denoising, c.diffuse_bounces, c.use_adaptive_sampling, c.seed],
    'camera': s.camera.name if s.camera else None,
    'world': s.world.name if s.world else None,
    'frame': s.frame_current,
    'hidden': {o.name: o.hide_render for o in bpy.data.objects},
    'counts': [len(bpy.data.objects), len(bpy.data.cameras), len(bpy.data.lights), len(bpy.data.worlds),
               len(bpy.data.actions), len(bpy.data.materials), len(bpy.data.meshes)],
    'action': rig.animation_data.action.name if rig and rig.animation_data and rig.animation_data.action else None,
    'animation_data': bool(rig and rig.animation_data),
}
"""


@pytest.fixture
def rig(call):
    _python(call, _WIPE)
    _python(call, _RIG)


def _sprites(call, **arguments):
    return _run(call, "sprite-render", **arguments)


def _picture(folder, file):
    return decode_png(Path(folder, file).read_bytes())


def _size(path):
    data = Path(path).read_bytes()
    return struct.unpack(">II", data[16:24])


def _manifest(folder):
    return json.loads(Path(folder, "sprites.json").read_text())


def _centroid(mask):
    rows, columns = np.nonzero(mask)
    return float((columns + 0.5).mean()), float((rows + 0.5).mean()), len(rows)


def _green(picture):
    r, g, b, a = (picture[..., i].astype(int) for i in range(4))
    return (a > 200) & (g > r + 40) & (g > b + 40)


# --- framing


def test_a_clip_is_rendered_from_eight_directions_on_one_fixed_canvas_with_a_manifest(call, rig, tmp_path):
    result = _sprites(
        call,
        subject="Rig",
        output_dir=str(tmp_path),
        action="swing",
        frame_end=9,
        frame_step=4,
        size=[SIDE, SIDE],
    )
    assert result["directions"] == ["S", "SW", "W", "NW", "N", "NE", "E", "SE"]
    assert result["frame_numbers"] == [1, 5, 9] and result["rendered"] == 24 and result["skipped"] == 0
    assert result["clip"] == "swing" and result["checks"]["ok"] is True and result["stopped"] is None
    assert result["anchor_px"] == [48, 84] and result["scale"] == {"pixels_per_unit": 32, "world_per_pixel": 0.03125}
    files = sorted(path.name for path in tmp_path.glob("*.png"))
    assert len(files) == 24 and files[0] == "Rig_swing_E_0001.png"
    for name in files:
        assert _size(tmp_path / name) == (SIDE, SIDE)  # the canvas never changes
    manifest = _manifest(tmp_path)
    assert manifest["format"] == "blender-mcp-sprites/1" and manifest["complete"] is True
    assert manifest["clip"] == {"name": "swing", "loop": True, "frames": [1, 5, 9], "fps": 24}
    assert manifest["source"]["action"] == "swing" and manifest["source"]["armature"] == "Rig"
    assert manifest["view"]["anchor"] == [48, 84] and manifest["view"]["projection"] == "orthographic"
    assert manifest["render"]["engine"] == "CYCLES" and manifest["blender"]
    records = manifest["frames"]
    assert [(r["direction_index"], r["index"]) for r in records] == [(d, f) for d in range(8) for f in range(3)]
    for record in records:
        picture = _picture(tmp_path, record["file"])
        assert picture[0, 0, 3] == 0 and picture[-1, -1, 3] == 0  # a transparent background
        x0, y0, x1, y1 = record["bbox"]
        assert 0 < x0 < x1 < SIDE and 0 < y0 < y1 < SIDE and record["anchor"] == [48, 84]
        assert len(record["sha256"]) == 64


def test_the_ground_anchor_stays_on_the_same_pixel_in_every_frame_and_direction(call, rig, tmp_path):
    """The feet stay where the anchor is, so a clip does not wobble as the arm swings."""
    result = _sprites(call, subject="Rig", output_dir=str(tmp_path), action="swing", frame_end=9, size=[SIDE, SIDE])
    ground = result["checks"]["ground"]
    assert ground["drift_px"] == 0 and ground["steady"] is True
    lowest = {}
    for record in _manifest(tmp_path)["frames"]:
        picture = _picture(tmp_path, record["file"])
        body = (picture[..., 3] > 200) & (picture[..., 0] > picture[..., 2] + 60)  # the red body; the arm is blue
        lowest.setdefault(record["direction"], set()).add(int(np.nonzero(body)[0].max()))
    for direction, rows in lowest.items():
        assert len(rows) == 1, (direction, rows)  # the feet stay on one pixel row, whatever the arm does


@pytest.mark.parametrize(
    ("size", "anchor_px", "elevation"),
    [([96, 80], [30, 70], 30), ([100, 100], [20, 20], 60), ([64, 128], [50, 10], 90)],
)
def test_a_point_at_the_world_anchor_lands_on_anchor_px_from_every_direction(
    call, rig, tmp_path, size, anchor_px, elevation
):
    _python(
        call,
        """
bpy.ops.mesh.primitive_cube_add(size=0.06, location=(2.0, 3.0, 0.5))
marker = bpy.context.object
marker.name = 'Marker'
material = bpy.data.materials.new('Glow')
material.use_nodes = True
node = material.node_tree.nodes['Principled BSDF']
node.inputs['Emission Color' if 'Emission Color' in node.inputs else 'Emission'].default_value = (1, 1, 1, 1)
node.inputs['Emission Strength'].default_value = 5
marker.data.materials.append(material)
__result__ = True
""",
    )
    result = _sprites(
        call,
        subject="Marker",
        output_dir=str(tmp_path),
        size=size,
        anchor_px=anchor_px,
        anchor=[2.0, 3.0, 0.5],
        elevation=elevation,
        lighting="flat",
        pixels_per_unit=40,
    )
    assert result["rendered"] == 8
    for record in _manifest(tmp_path)["frames"]:
        alpha = _picture(tmp_path, record["file"])[..., 3] / 255.0
        rows, columns = np.nonzero(alpha > 0.02)
        weight = alpha[rows, columns]
        x = float(((columns + 0.5) * weight).sum() / weight.sum())
        y = float(((rows + 0.5) * weight).sum() / weight.sum())
        assert abs(x - anchor_px[0]) < 0.4 and abs(y - anchor_px[1]) < 0.4, (record["direction"], x, y)


def test_the_default_anchor_is_under_the_origin_on_the_lowest_point_not_at_the_origin_height(call, rig, tmp_path):
    """A cube whose origin is in its middle still stands on the anchor row: the ground is its lowest point."""
    _python(
        call,
        "bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 1))\nbpy.context.object.name = 'Crate'\n__result__ = True",
    )
    result = _sprites(call, subject="Crate", output_dir=str(tmp_path), directions=1, frames=[1], size=[128, 128])
    manifest = _manifest(tmp_path)
    assert manifest["view"]["anchor_world"] == [0.0, 0.0, 0.0]
    anchor_y = result["anchor_px"][1]
    bottom = manifest["frames"][0]["bbox"][3]
    # the near bottom edge is one unit in front of the anchor, which at 30 degrees is half a unit lower on the screen
    assert abs(bottom - (anchor_y + 1 * math.sin(math.radians(30)) * 32)) <= 2.5, (bottom, anchor_y)


def test_pixels_per_unit_sets_the_size_in_pixels_and_the_elevation_foreshortens_the_ground(call, rig, tmp_path):
    _python(
        call,
        _RIG.replace("nose = cube", "nose = cube").replace(
            "body = cube('Body', (0.8, 0.5, 1.6), (0, 0, 0.8)", "body = cube('Body', (1.0, 1.0, 2.0), (0, 0, 1.0)"
        ),
    )
    wide = {}
    for ppu in (32, 16):
        folder = tmp_path / str(ppu)
        _sprites(
            call, subject="Body", output_dir=str(folder), directions=1, pixels_per_unit=ppu, size=[128, 128], frames=[1]
        )
        x0, y0, x1, y1 = _manifest(folder)["frames"][0]["bbox"]
        wide[ppu] = (x1 - x0, y1 - y0)
    # a 1 x 1 x 2 box seen from the south at 30 degrees is 1 wide and 2*cos(30) + 1*sin(30) tall; the pixels at its
    # edges are only partly covered, so the box measures up to two pixels more than the geometry
    tall = 2 * math.cos(math.radians(30)) + math.sin(math.radians(30))
    for ppu, (across, up) in wide.items():
        assert ppu - 1 <= across <= ppu + 2.5 and tall * ppu - 1 <= up <= tall * ppu + 2.5, (ppu, across, up)
    assert abs(wide[16][1] - wide[32][1] / 2) <= 2


# --- directions


@pytest.mark.parametrize(("direction", "side"), [("E", 1), ("W", -1), ("NE", 1), ("SE", 1), ("SW", -1), ("NW", -1)])
def test_the_nose_is_on_the_side_of_the_picture_the_direction_names(call, rig, tmp_path, direction, side):
    _sprites(call, subject="Rig", output_dir=str(tmp_path), frames=[1], size=[SIDE, SIDE])
    picture = _picture(tmp_path, f"Rig_still_{direction}_0001.png")
    x, _, pixels = _centroid(_green(picture))
    assert pixels >= 3 and side * (x - SIDE / 2) > 3, (direction, x, pixels)


def test_the_nose_faces_the_viewer_from_the_south_and_is_hidden_from_the_north(call, rig, tmp_path):
    _sprites(call, subject="Rig", output_dir=str(tmp_path), frames=[1], size=[SIDE, SIDE])
    south, north = (_green(_picture(tmp_path, f"Rig_still_{d}_0001.png")) for d in ("S", "N"))
    assert south.sum() > 20 and abs(_centroid(south)[0] - SIDE / 2) < 1.5
    assert north.sum() < 3


def test_forward_says_which_world_axis_the_subject_faces(call, rig, tmp_path):
    _sprites(call, subject="Rig", output_dir=str(tmp_path), frames=[1], size=[SIDE, SIDE], forward="+Y", directions=4)
    south, north = (_green(_picture(tmp_path, f"Rig_still_{d}_0001.png")).sum() for d in ("S", "N"))
    assert south < 3 and north > 20  # the nose is on the +Y side now, so it is the north view that sees it


def test_four_views_and_named_views_pick_the_right_directions_in_order(call, rig, tmp_path):
    assert _sprites(call, subject="Rig", output_dir=str(tmp_path / "a"), frames=[1], directions=4)["directions"] == [
        "S",
        "W",
        "N",
        "E",
    ]
    named = _sprites(call, subject="Rig", output_dir=str(tmp_path / "b"), frames=[1], directions=["NE", "S"])
    assert named["directions"] == ["NE", "S"]
    assert [r["direction_index"] for r in _manifest(tmp_path / "b")["frames"]] == [0, 1]
    assert _sprites(call, subject="Rig", output_dir=str(tmp_path / "c"), frames=[1], directions=1)["directions"] == [
        "S"
    ]


def test_every_direction_is_lit_the_same_way_so_a_symmetric_box_looks_identical_from_four_sides(call, rig, tmp_path):
    _python(
        call,
        _RIG.replace(
            "body = cube('Body', (0.8, 0.5, 1.6), (0, 0, 0.8)", "body = cube('Body', (1.0, 1.0, 2.0), (0, 0, 1.0)"
        ),
    )
    _sprites(call, subject="Body", output_dir=str(tmp_path), directions=4, frames=[1], size=[64, 64])
    shots = [_picture(tmp_path, f"Body_still_{d}_0001.png").astype(int) for d in ("S", "W", "N", "E")]
    for other in shots[1:]:
        # the light turns with the camera, so the faces match; only pixels on the edges differ (a few dozen of 4096), by sampling noise
        # (a light fixed in the world would shade each side by tens of levels)
        difference = np.abs(other - shots[0])
        assert difference.max() <= 16 and (difference.max(axis=2) > 2).sum() <= 100


def test_the_lighting_presets_differ_and_the_flat_one_has_no_shading(call, rig, tmp_path):
    _python(
        call,
        _RIG.replace(
            "body = cube('Body', (0.8, 0.5, 1.6), (0, 0, 0.8)", "body = cube('Body', (1.0, 1.0, 2.0), (0, 0, 1.0)"
        ),
    )
    spread = {}
    for lighting in ("key", "flat"):
        folder = tmp_path / lighting
        _sprites(
            call, subject="Body", output_dir=str(folder), directions=1, frames=[1], size=[64, 64], lighting=lighting
        )
        picture = _picture(folder, "Body_still_S_0001.png")
        solid = picture[..., 3] == 255
        spread[lighting] = np.ptp(picture[solid][:, 0].astype(int))
    assert (
        spread["key"] > 25 > spread["flat"] or spread["key"] > spread["flat"] + 15
    )  # the key light shades faces differently


# --- isolation, repeatability and the scene afterwards


def test_everything_but_the_subject_is_left_out_and_the_scene_is_put_back(call, rig, tmp_path):
    _python(
        call,
        """
bpy.ops.mesh.primitive_plane_add(size=40, location=(0, 0, 0))
bpy.context.object.name = 'Ground'
bpy.ops.mesh.primitive_cube_add(size=2, location=(0.5, -0.5, 1))
bpy.context.object.name = 'Decoy'
bpy.ops.object.light_add(type='POINT', location=(2, -2, 4))
bpy.context.object.name = 'Lamp'
bpy.data.cameras.new('SceneCam')
cam = bpy.data.objects.new('SceneCam', bpy.data.cameras['SceneCam'])
bpy.context.scene.collection.objects.link(cam)
bpy.context.scene.camera = cam
world = bpy.data.worlds.new('MyWorld')
world.use_nodes = True
bpy.context.scene.world = world
bpy.context.scene.frame_set(3)
__result__ = True
""",
    )
    before = _python(call, _SNAPSHOT)
    result = _sprites(
        call,
        subject="Rig",
        output_dir=str(tmp_path / "busy"),
        action="swing",
        frame_end=5,
        frame_step=4,
        size=[SIDE, SIDE],
    )
    assert result["checks"]["ok"] is True
    assert _python(call, _SNAPSHOT) == before  # settings, camera, world, hidden flags, action, frame: all as they were
    _python(
        call,
        "for name in ('Ground', 'Decoy', 'Lamp'):\n    bpy.data.objects.remove(bpy.data.objects[name])\n__result__ = True",
    )
    _sprites(
        call,
        subject="Rig",
        output_dir=str(tmp_path / "clean"),
        action="swing",
        frame_end=5,
        frame_step=4,
        size=[SIDE, SIDE],
    )
    busy, clean = _manifest(tmp_path / "busy")["frames"], _manifest(tmp_path / "clean")["frames"]
    assert [r["sha256"] for r in busy] == [r["sha256"] for r in clean]  # byte for byte: nothing else was in the picture


def test_the_same_scene_and_arguments_give_the_same_bytes_every_time(call, rig, tmp_path):
    first = _sprites(
        call,
        subject="Rig",
        output_dir=str(tmp_path),
        action="swing",
        frame_end=5,
        frame_step=4,
        directions=4,
        size=[64, 64],
    )
    shas = [r["sha256"] for r in _manifest(tmp_path)["frames"]]
    again = _sprites(
        call,
        subject="Rig",
        output_dir=str(tmp_path),
        action="swing",
        frame_end=5,
        frame_step=4,
        directions=4,
        size=[64, 64],
        on_exists="replace",
    )
    assert again["rendered"] == first["rendered"] and [r["sha256"] for r in _manifest(tmp_path)["frames"]] == shas


def test_the_armature_has_its_own_action_back_and_a_pose_is_rendered_where_it_is(call, rig, tmp_path):
    _python(call, "bpy.data.objects['Rig'].animation_data.action = bpy.data.actions['swing']\n__result__ = True")
    _sprites(
        call,
        subject="Rig",
        output_dir=str(tmp_path),
        action="swing",
        frame_end=5,
        frame_step=4,
        directions=1,
        size=[64, 64],
    )
    assert _python(call, "__result__ = bpy.data.objects['Rig'].animation_data.action.name") == "swing"
    shas = {r["frame"]: r["sha256"] for r in _manifest(tmp_path)["frames"]}
    assert shas[1] != shas[5]  # the arm moved between them


def test_a_subject_without_an_action_is_rendered_as_it_stands_and_leaves_no_animation_data_behind(call, rig, tmp_path):
    _python(
        call, "bpy.data.objects['Body'].parent = None\nbpy.data.objects['Body'].modifiers.clear()\n__result__ = True"
    )
    before = _python(call, _SNAPSHOT)
    result = _sprites(call, subject="Body", output_dir=str(tmp_path), directions=1, frames=[1], size=[64, 64])
    assert result["clip"] == "still" and _manifest(tmp_path)["clip"]["loop"] is False
    assert _python(call, _SNAPSHOT) == before


def test_root_motion_is_followed_when_asked_and_shows_as_travel_when_not(call, rig, tmp_path):
    _python(
        call,
        """
rig = bpy.data.objects['Rig']
rig.location = (0, 0, 0)
rig.keyframe_insert('location', frame=1)
rig.location = (2, 0, 0)
rig.keyframe_insert('location', frame=9)
rig.animation_data.action.name = 'walk'
bpy.context.scene.frame_set(1)
rig.animation_data.action = None
__result__ = True
""",
    )
    boxes = {}
    for follow in (False, True):
        folder = tmp_path / str(follow)
        _sprites(
            call,
            subject="Rig",
            output_dir=str(folder),
            action="walk",
            frames=[1, 9],
            directions=1,
            pixels_per_unit=16,
            size=[128, 128],
            follow_root=follow,
            clip="walk",
        )
        boxes[follow] = [r["bbox"] for r in _manifest(folder)["frames"]]
    travelled = boxes[False][1][0] - boxes[False][0][0]
    assert abs(travelled - 2 * 16) <= 1  # two world units at 16 pixels each
    assert boxes[True][1][0] == boxes[True][0][0] and boxes[True][1][2] == boxes[True][0][2]  # in place


def test_frames_can_be_listed_and_a_clip_named_and_set_not_to_loop(call, rig, tmp_path):
    result = _sprites(
        call,
        subject="Rig",
        output_dir=str(tmp_path),
        frames=[5, 1],
        directions=1,
        clip="hit",
        loop=False,
        name="orc",
        size=[64, 64],
    )
    assert result["frame_numbers"] == [5, 1] and result["clip"] == "hit"
    manifest = _manifest(tmp_path)
    assert [r["frame"] for r in manifest["frames"]] == [5, 1] and [r["index"] for r in manifest["frames"]] == [0, 1]
    assert manifest["clip"]["loop"] is False and sorted(p.name for p in tmp_path.glob("*.png")) == [
        "orc_hit_S_0001.png",
        "orc_hit_S_0005.png",
    ]


def test_a_collection_is_a_subject_too(call, rig, tmp_path):
    _python(
        call,
        """
group = bpy.data.collections.new('Hero')
bpy.context.scene.collection.children.link(group)
for name in ('Body', 'Nose'):
    obj = bpy.data.objects[name]
    for owner in list(obj.users_collection):
        owner.objects.unlink(obj)
    group.objects.link(obj)
__result__ = True
""",
    )
    result = _sprites(call, subject="Hero", output_dir=str(tmp_path), directions=1, frames=[1], size=[64, 64])
    assert result["rendered"] == 1 and result["checks"]["ok"] is True
    assert set(_manifest(tmp_path)["source"]["objects"]) >= {"Body", "Nose"}


# --- the checks


def test_a_canvas_too_small_for_the_subject_is_reported_as_clipped(call, rig, tmp_path):
    result = _sprites(call, subject="Rig", output_dir=str(tmp_path), directions=1, frames=[1], size=[32, 32])
    assert result["checks"]["ok"] is False and result["checks"]["counts"]["clipped"] == 1
    assert result["checks"]["clipped"][0]["file"] == "Rig_still_S_0001.png" and result["checks"]["clipped"][0]["edges"]


def test_a_frame_with_nothing_in_it_is_reported_as_empty(call, rig, tmp_path):
    result = _sprites(call, subject="Rig", output_dir=str(tmp_path), directions=1, frames=[1], anchor=[500, 500, 0])
    assert result["checks"]["ok"] is False and result["checks"]["empty"] == ["Rig_still_S_0001.png"]


# --- files that exist, cancelling and progress


def test_existing_frames_are_refused_replaced_or_kept(call, rig, tmp_path):
    arguments = {
        "subject": "Rig",
        "output_dir": str(tmp_path),
        "directions": ["S", "W"],
        "frames": [1, 5],
        "size": [64, 64],
    }
    _sprites(call, **arguments)
    with pytest.raises(protocol.BridgeError, match="4 of the frames already exist"):
        _sprites(call, **arguments)
    kept = {p.name: p.stat().st_mtime_ns for p in tmp_path.glob("*.png")}
    skipped = _sprites(call, **arguments, on_exists="skip")
    assert skipped["rendered"] == 0 and skipped["skipped"] == 4
    assert {p.name: p.stat().st_mtime_ns for p in tmp_path.glob("*.png")} == kept  # nothing was written again
    (tmp_path / "Rig_still_W_0005.png").unlink()
    resumed = _sprites(call, **arguments, on_exists="skip")
    assert resumed["rendered"] == 1 and resumed["skipped"] == 3 and resumed["checks"]["ok"] is True
    assert _sprites(call, **arguments, on_exists="replace")["rendered"] == 4


def test_a_cancel_stops_between_frames_and_a_rerun_carries_on(call, rig, tmp_path):
    cancel, progress = tmp_path / "cancel", tmp_path / "progress.jsonl"
    arguments = {
        "subject": "Rig",
        "output_dir": str(tmp_path / "out"),
        "directions": ["S", "W"],
        "frames": [1, 5],
        "size": [64, 64],
        "on_exists": "skip",
    }
    ran = _python(call, RENDER_SOURCE, **arguments, _progress_file=str(progress))
    lines = [json.loads(line) for line in progress.read_text().splitlines()]
    assert ran["rendered"] == 4 and [(line["direction"], line["frame"]) for line in lines] == [
        ("S", 1),
        ("S", 5),
        ("W", 1),
        ("W", 5),
    ]
    assert all(line["seconds"] >= 0 for line in lines)
    for path in (tmp_path / "out").glob("*.png"):
        path.unlink()
    cancel.write_text("stop")
    stopped = _python(call, RENDER_SOURCE, **arguments, _cancel_file=str(cancel))
    assert stopped["stopped"] == "cancelled" and stopped["rendered"] == 0
    assert _manifest(tmp_path / "out")["complete"] is False and "preview" not in stopped
    cancel.unlink()
    carried = _python(call, RENDER_SOURCE, **arguments)
    assert carried["rendered"] == 4 and carried["stopped"] is None and _manifest(tmp_path / "out")["complete"] is True


# --- the preview


def test_the_preview_is_a_sheet_with_a_row_per_direction_and_the_anchor_marked(call, rig, tmp_path):
    sheet = tmp_path / "views" / "sheet.png"
    result = _sprites(
        call,
        subject="Rig",
        output_dir=str(tmp_path / "out"),
        action="swing",
        frame_end=9,
        frame_step=4,
        directions=4,
        size=[SIDE, SIDE],
        preview={"path": str(sheet), "columns": 3},
    )
    shown = result["preview"]
    assert shown["frames"] == [1, 5, 9] and shown["directions"] == ["S", "W", "N", "E"] and "png_base64" not in shown
    assert _size(sheet) == (3 * SIDE, 4 * SIDE) == tuple(shown["size"])
    picture = decode_png(sheet.read_bytes())
    assert picture[84, 48, :3].tolist() == [255, 40, 40]  # the red anchor mark in the first cell
    assert picture[4 * 0 + 84 + SIDE, 48 + SIDE, :3].tolist() == [255, 40, 40]  # and in the next row and column


def test_a_preview_with_no_path_comes_back_as_a_picture(call, rig, tmp_path):
    result = _sprites(
        call, subject="Rig", output_dir=str(tmp_path), frames=[1], directions=["S", "W"], size=[64, 64], preview={}
    )
    data = base64.b64decode(result["preview"]["png_base64"])
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and result["preview"]["path"] is None
    assert struct.unpack(">II", data[16:24]) == (64, 128)


# --- bad input


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"subject": "Nothing"}, "No collection or object named 'Nothing'"),
        ({"subject": "Rig", "action": "ghost"}, "No action named 'ghost'"),
        ({"subject": "Rig", "frames": [1, 1]}, "lists a frame twice"),
        ({"subject": "Rig", "frame_start": 9, "frame_end": 2}, "before frame_start"),
        ({"subject": "Rig", "size": [8, 64]}, "size"),
        ({"subject": "Rig", "frame_end": 1000}, "over the limit of 2048"),
        ({"subject": "Rig", "size": [1024, 1024], "frames": list(range(100))}, "over the budget"),
        ({"subject": "Rig", "name": "../escape"}, "'name'"),
        ({"subject": "Rig", "preview": {"inline": False}}, "needs a path"),
        ({"subject": "Rig", "preview": {"path": "relative.png"}}, "absolute .png"),
        ({"subject": "Armature"}, "No collection or object named"),
    ],
)
def test_bad_input_is_refused_and_changes_and_writes_nothing(call, rig, tmp_path, arguments, message):
    before = _python(call, _SNAPSHOT)
    folder = tmp_path / "never"
    with pytest.raises(protocol.BridgeError, match=message):
        _sprites(call, output_dir=str(folder), **arguments)
    assert not folder.exists() and _python(call, _SNAPSHOT) == before


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"directions": ["S", "UP"]}, "Unknown direction 'UP'"),
        ({"directions": 3}, "1, 4 or 8"),
        ({"forward": "up"}, "+X, -X, +Y or -Y"),
    ],
)
def test_the_catalog_schema_and_the_script_both_refuse_a_wrong_direction_or_front(
    call, rig, tmp_path, arguments, message
):
    """The manifest schema stops it before Blender; run as a plain script, the recipe says the same in words."""
    folder = tmp_path / "never"
    with pytest.raises(protocol.InvalidArgumentsError, match=next(iter(arguments))):
        _sprites(call, subject="Rig", output_dir=str(folder), **arguments)
    refused = _python(call, RENDER_SOURCE, subject="Rig", output_dir=str(folder), **arguments)
    assert re.search(re.escape(message), refused["recipe_error"]) and not folder.exists()


def test_a_relative_output_folder_and_a_subject_with_nothing_to_render_are_refused(call, rig, tmp_path):
    with pytest.raises(protocol.BridgeError, match="absolute folder path"):
        _sprites(call, subject="Rig", output_dir="sprites")
    _python(call, "bpy.ops.object.empty_add()\nbpy.context.object.name = 'Hollow'\n__result__ = True")
    with pytest.raises(protocol.BridgeError, match="nothing that renders"):
        _sprites(call, subject="Hollow", output_dir=str(tmp_path / "x"))


# --- the atlas, made inside Blender, from frames this Blender rendered


def test_an_atlas_is_built_from_two_clips_and_matches_the_one_built_outside_blender(call, rig, tmp_path):
    for folder, clip, more in (
        ("walk", "walk", {"action": "swing", "frame_end": 9, "frame_step": 4}),
        ("idle", "idle", {"frames": [1]}),
    ):
        rendered = _sprites(
            call, subject="Rig", output_dir=str(tmp_path / folder), clip=clip, directions=4, size=[96, 96], **more
        )
        assert rendered["checks"]["ok"] is True, rendered["checks"]
    manifests = [str(tmp_path / "walk" / "sprites.json"), str(tmp_path / "idle" / "sprites.json")]
    arguments = {
        "manifests": manifests,
        "downscale": 2,
        "palette": {"size": 12},
        "dither": "bayer4",
        "outline": {"color": "#101018"},
        "trim": True,
        "padding": 1,
        "expect_frames": {"walk": 3, "idle": 1},
    }
    inside = _run(
        call,
        "sprite-atlas",
        output_dir=str(tmp_path / "in"),
        preview={"animation": str(tmp_path / "in-walk.png"), "clip": "walk"},
        **arguments,
    )
    assert inside["checks"]["ok"] is True, inside["checks"]
    assert (
        inside["frames"] == 16
        and [c["name"] for c in inside["clips"]] == ["walk", "idle"]
        and len(inside["palette"]) <= 12
    )
    namespace = {
        "args": {
            **arguments,
            "output_dir": str(tmp_path / "out"),
            "preview": {"animation": str(tmp_path / "out-walk.png"), "clip": "walk"},
        }
    }
    exec(
        compile(ATLAS_SOURCE, "sprite_atlas.py", "exec"), namespace
    )  # no Blender here: its own PNG decoder reads the frames
    outside = namespace["__result__"]
    assert outside["sha256"] == inside["sha256"]  # the same atlas, whoever read the pictures
    movie = inside["preview"]["animation"]
    assert movie["clip"] == "walk" and movie["frames"] == 3 and movie["directions"] == ["S", "W", "N", "E"]
    assert (tmp_path / "in-walk.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" and b"acTL" in (
        tmp_path / "in-walk.png"
    ).read_bytes()[:64]
    # four directions side by side, each 96 / 2 pixels plus the outline's one pixel on every side, enlarged twice
    assert movie["size"] == [4 * 50 * 2, 50 * 2]
    assert (tmp_path / "in-walk.png").read_bytes() == (tmp_path / "out-walk.png").read_bytes()  # and the same movie
    document = json.loads((tmp_path / "in" / "atlas.json").read_text())
    assert document["clips"][0]["directions"][0]["frames"][0]["id"] == "walk/S/000" and document["pixel_art"]["palette"]
    atlas = decode_png((tmp_path / "in" / "atlas.png").read_bytes())
    for clip in document["clips"]:
        for direction in clip["directions"]:
            for entry in direction["frames"]:
                x, y, w, h = entry["rect"]
                assert (atlas[y : y + h, x : x + w, 3] > 0).any() and w <= inside["cell"][0] and h <= inside["cell"][1]


def test_preview_cannot_overwrite_a_frame_and_subframes_are_restored(call, rig, tmp_path):
    frame = tmp_path / "Hero_still_S_0001.png"
    arguments = {
        "subject": "Rig",
        "name": "Hero",
        "clip": "still",
        "output_dir": str(tmp_path),
        "directions": 1,
        "frames": [1],
        "size": [64, 64],
        "samples": 1,
    }
    with pytest.raises(protocol.BridgeError, match="distinct"):
        call("recipe_run", recipe="sprite-render", arguments={**arguments, "preview": {"path": str(frame)}})
    assert not list(tmp_path.iterdir())
    _python(call, "bpy.context.scene.frame_set(2, subframe=0.25)")
    _run(call, "sprite-render", **arguments)
    assert frame.is_file()
    assert _python(call, "__result__ = bpy.context.scene.frame_current_final") == pytest.approx(2.25)
