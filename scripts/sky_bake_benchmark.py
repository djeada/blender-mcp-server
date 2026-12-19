"""Frame time of an animated scene with live cloud volumes against the same scene with a baked sky.

Run it inside Blender, from the repository root (the recipes are the scripts in examples/library):

    blender -b --factory-startup --python scripts/sky_bake_benchmark.py -- --out /tmp/sky-bench.json

It builds a small island (terrain, ocean, one palm, a Nishita or multiple-scattering sky and a cumulus layer),
renders `--frames` frames with the clouds as live Cycles volumes, bakes the sky once with the `sky-bake` recipe,
and renders the same frames again. Cameras, lights, samples and denoising do not change between the two runs.
Frame times are wall-clock seconds on whatever machine runs it, so compare the two columns, not the absolute
numbers against another computer.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import sys
import tempfile
import time

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIBRARY = os.path.join(ROOT, "examples", "library")
sys.path.insert(0, ROOT)
from addon.script_source import read_script


def arguments():
    rest = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="sky-bake-benchmark.json")
    parser.add_argument("--width", type=int, default=960)
    parser.add_argument("--samples", type=int, default=32)
    parser.add_argument("--frames", type=int, default=3, help="frames timed in each run (each is a different frame)")
    parser.add_argument("--bake-resolution", type=int, default=2048)
    parser.add_argument("--bake-samples", type=int, default=32)
    return parser.parse_args(rest)


def run(recipe, **params):
    """Run a library recipe the way the add-on does: exec the script with `args` set, read `__result__`."""
    namespace = {"args": params, "__name__": "recipe"}
    source = read_script(os.path.join(LIBRARY, recipe))
    exec(compile(source, recipe, "exec"), namespace)  # noqa: S102
    result = namespace.get("__result__")
    if isinstance(result, dict) and "recipe_error" in result:
        raise SystemExit(f"{recipe} refused: {result['recipe_error']}")
    return result


def build(options):
    scene = bpy.context.scene
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = options.samples
    scene.cycles.use_denoising = True
    scene.render.resolution_x = options.width
    scene.render.resolution_y = round(options.width * 9 / 16)
    scene.render.resolution_percentage = 100
    run("sky_weather.py", new_world=True)
    run("terrain.py", name="Isle", size=[300, 300], seed=3)
    run("terrain_material.py", object="Isle")
    run("ocean_surface.py", terrain="Isle", animate=True)
    run("vegetation.py", kind="palm", name="Palm", location=[10, -20, 3], lod="mid", variants=1, seed=2)
    camera_data = bpy.data.cameras.new("Cam")
    camera_data.lens = 28
    camera_data.clip_end = 100000
    camera = bpy.data.objects.new("Cam", camera_data)
    camera.location = (0, -260, 9)
    camera.rotation_euler = (math.radians(86), 0, 0)
    scene.collection.objects.link(camera)
    scene.camera = camera
    scene.frame_start, scene.frame_end = 1, 48
    clouds = run(
        "cloud_layer.py",
        name="Cumulus",
        style="cumulus",
        location=[0, 9000, 900],
        size=[20000, 7000],
        thickness=500,
        feature_size=900,
        coverage=0.5,
        density=0.04,
        camera="Cam",
    )
    return clouds


def frames(options, label):
    scene = bpy.context.scene
    path = os.path.join(tempfile.mkdtemp(prefix="sky-bench-"), "frame.png")
    scene.render.filepath = path
    scene.render.image_settings.file_format = "PNG"
    seconds = []
    for index in range(options.frames):
        scene.frame_set(1 + index * 8)
        began = time.perf_counter()
        bpy.ops.render.render(write_still=True)
        seconds.append(round(time.perf_counter() - began, 2))
    print(f"{label}: {seconds}", flush=True)
    return {"seconds": seconds, "mean": round(statistics.mean(seconds), 2), "last_frame": path}


def main():
    options = arguments()
    clouds = build(options)
    live = frames(options, "live volumes")
    baked = run(
        "sky_bake.py",
        path=os.path.join(tempfile.mkdtemp(prefix="sky-bake-"), "sky.exr"),
        resolution=options.bake_resolution,
        samples=options.bake_samples,
        objects=["Cumulus", "Sky_sun"],  # the sun lamp too, or the clouds are lit by the sky alone
        apply=True,
    )
    cloud = bpy.data.objects["Cumulus"]
    cloud.hide_render = True  # the picture now carries the clouds
    picture = frames(options, "baked sky")
    result = {
        "machine": {
            "blender": bpy.app.version_string,
            "python": platform.python_version(),
            "system": platform.platform(),
        },
        "scene": {"width": options.width, "samples": options.samples, "frames": options.frames, "denoise": True},
        "cloud_check": clouds.get("camera_check"),
        "live": live,
        "bake": {k: baked[k] for k in ("resolution", "samples", "seconds", "bytes", "estimate_mb")},
        "baked": picture,
        "speedup": round(live["mean"] / picture["mean"], 2),
        "bake_pays_for_itself_after_frames": math.ceil(baked["seconds"] / max(live["mean"] - picture["mean"], 1e-9)),
    }
    with open(options.out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2)
        handle.write("\n")
    print(json.dumps(result, indent=2))


main()
