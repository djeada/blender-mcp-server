"""Render a fight between two of the RPG pack's characters in its dungeon. Runs inside Blender:

blender -b --python scripts/lib/rpg_scene.py -- ARTIFACTS OUTPUT FRAMES
"""

import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector


def newest(artifacts, asset, name):
    return str(max(Path(artifacts, asset).glob(f"*/{name}"), key=lambda path: path.stat().st_mtime))


def bring(artifacts, asset, at, degrees, clips):
    """Append a character with its clips on NLA tracks: (clip, first frame, repeats)."""
    with bpy.data.libraries.load(newest(artifacts, asset, "hero.blend")) as (found, wanted):
        wanted.objects, wanted.actions = found.objects, found.actions
    actions = {action.name.split(".")[0]: action for action in wanted.actions}
    for obj in wanted.objects:
        bpy.context.scene.collection.objects.link(obj)
    rig = next(obj for obj in wanted.objects if obj.type == "ARMATURE")
    rig.location, rig.rotation_mode, rig.rotation_euler = at, "XYZ", (0, 0, math.radians(degrees))
    data = rig.animation_data or rig.animation_data_create()
    data.action = None
    for track in list(data.nla_tracks):
        data.nla_tracks.remove(track)
    for index, (clip, start, repeats) in enumerate(clips):
        strip = data.nla_tracks.new().strips.new(clip, start, actions[clip])
        if hasattr(strip, "action_slot") and strip.action_slot is None:
            strip.action_slot = actions[clip].slots[0]
        strip.repeat = repeats
        strip.extrapolation = "HOLD" if index == 0 or clip == "death" else "NOTHING"
        if index:
            strip.blend_in, strip.blend_out = 4, 0 if clip == "death" else 4


def lamp(name, at, target, energy, size, color):
    light = bpy.data.lights.new(name, "AREA")
    light.energy, light.size, light.color = energy, size, color
    obj = bpy.data.objects.new(name, light)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = at
    obj.rotation_euler = (Vector(target) - Vector(at)).to_track_quat("-Z", "Y").to_euler()


def studio(size, samples):
    scene = bpy.context.scene
    for obj in bpy.data.objects:
        if obj.type == "LIGHT":  # the torches of the level
            obj.data.energy, obj.data.color, obj.data.shadow_soft_size = 70, (1, 0.5, 0.18), 0.12
    world = scene.world or bpy.data.worlds.new("Night")
    scene.world, world.use_nodes = world, True
    sky = world.node_tree.nodes["Background"].inputs
    sky[0].default_value, sky[1].default_value = (0.02, 0.03, 0.06, 1), 0.6
    camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.data.dof.use_dof, camera.data.dof.aperture_fstop = True, 2.4
    scene.render.engine = "CYCLES"
    scene.cycles.samples, scene.cycles.use_denoising = samples, True
    preferences = bpy.context.preferences.addons["cycles"].preferences
    for kind in ("OPTIX", "CUDA", "METAL", "HIP"):
        try:
            preferences.compute_device_type = kind
        except TypeError:
            continue
        preferences.get_devices()
        if any(device.type == kind for device in preferences.devices):
            for device in preferences.devices:
                device.use = device.type == kind
            scene.cycles.device = "GPU"
            break
    scene.render.resolution_x, scene.render.resolution_y = size
    scene.render.resolution_percentage, scene.render.use_persistent_data = 100, True
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.exposure = 0.5
    return scene, camera


def look(camera, at, target):
    camera.location = at
    camera.rotation_euler = (target - at).to_track_quat("-Z", "Y").to_euler()
    camera.data.dof.focus_distance = (target - at).length


def ease(value):
    value = min(1.0, max(0.0, value))
    return value * value * (3 - 2 * value)


def duel(artifacts):
    """The knight swings, the raider swings back, the knight wins. The room's south wall stands at y = 4."""
    bring(artifacts, "guild-knight", (28.35, 9.6, 0), 72, [("idle", 1, 3), ("attack", 8, 1), ("attack", 44, 1)])
    bring(artifacts, "moor-raider", (29.85, 9.6, 0), -72, [("idle", 1, 3), ("attack", 26, 1), ("death", 60, 1)])
    scene, camera = studio((800, 450), 48)
    lamp("Key", (27.0, 6.4, 2.8), (29.1, 9.6, 1), 150, 1.2, (1, 0.76, 0.52))
    lamp("Rim", (31.2, 12.8, 3.2), (29.1, 9.6, 1.1), 200, 1.0, (0.45, 0.65, 1))
    camera.data.lens = 35

    def frame(number):
        scene.frame_set(number)
        turn = math.radians(-106 + number * 0.2)
        fall = ease((number - 62) / 26)
        target = Vector((29.1 + 0.55 * fall, 9.6, 0.98 - 0.12 * fall))
        reach = 4.2 + 0.5 * fall
        look(camera, target + Vector((reach * math.cos(turn), reach * math.sin(turn), 0.3)), target)

    return scene, frame


def main():
    artifacts, output, frames = sys.argv[sys.argv.index("--") + 1 :]
    bpy.ops.wm.open_mainfile(filepath=newest(artifacts, "moor-dungeon", "dungeon.blend"))
    scene, frame = duel(artifacts)
    for number in map(int, frames.split(",")):
        frame(number)
        scene.render.filepath = str(Path(output, f"duel-{number:04d}.png"))
        bpy.ops.render.render(write_still=True)


main()
