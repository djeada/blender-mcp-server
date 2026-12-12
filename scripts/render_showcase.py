#!/usr/bin/env python3
"""Render the README showcase through the MCP server, exactly as an assistant would call it.

Start Blender with the bridge (`./scripts/start.sh none`), then:

    python scripts/render_showcase.py                 # every scene into docs/showcase/
    python scripts/render_showcase.py still_life car  # some scenes
    python scripts/render_showcase.py --preview       # small and fast, to try changes

It clears the open scene, so it stops if a saved or changed file is open (--force overrides). Lighting uses the CC0 HDRIs that ship with Blender; everything else is
generated. GIFs and JPEGs need ffmpeg. Cycles renders on the GPU, or pass --cpu.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "showcase"

CLEAR = """
for kind in ('objects', 'collections', 'meshes', 'curves', 'materials', 'lights', 'cameras', 'armatures',
             'actions', 'images', 'worlds'):
    data = getattr(bpy.data, kind)
    for item in list(data):
        data.remove(item)
scene = bpy.context.scene
scene.frame_set(1)
scene.view_settings.exposure = 0.0
scene.render.film_transparent = False
"""

# Principled materials with settings the typed material tools do not cover (glass, coating, anisotropy).
MATERIAL = """
def material(name, color, roughness, metallic=0.0, **inputs):
    found = bpy.data.materials.new(name)
    found.use_nodes = True
    shader = found.node_tree.nodes.get('Principled BSDF')
    values = {'Base Color': (*color, 1.0), 'Roughness': roughness, 'Metallic': metallic}
    values.update({key.replace('_', ' '): value for key, value in inputs.items()})
    for key, value in values.items():
        socket = shader.inputs.get(key)
        if socket is not None:
            socket.default_value = (*value, 1.0) if isinstance(value, tuple) and len(value) == 3 else value
    return found

def give(name, found, smooth=True):
    obj = bpy.data.objects[name]
    obj.data.materials.clear()
    obj.data.materials.append(found)
    for polygon in obj.data.polygons:
        polygon.use_smooth = smooth
    return obj
"""


class Studio:
    """The few MCP calls every scene needs."""

    def __init__(self, session: ClientSession, options: argparse.Namespace, work: Path):
        self.session, self.options, self.work = session, options, work
        self.hdri = Path()

    async def call(self, tool: str, **arguments):
        result = await self.session.call_tool(f"blender_{tool}", arguments)
        text = "".join(getattr(item, "text", "") for item in result.content)
        if result.isError:
            raise RuntimeError(f"{tool}: {text}")
        try:
            return json.loads(text)
        except ValueError:
            return text

    async def python(self, code: str, **arguments):
        reply = await self.call("python_exec", code=code, args=arguments, timeout_seconds=120)
        if reply.get("error"):
            raise RuntimeError(f"{reply['error']}\n{reply.get('stderr')}")
        return reply.get("result")

    async def recipe(self, recipe_id: str, /, **arguments):
        result = (await self.call("recipe_run", recipe=recipe_id, arguments=arguments))["result"]
        if isinstance(result, dict) and "recipe_error" in result:
            raise RuntimeError(f"{recipe_id}: {result['recipe_error']}")
        return result

    async def start(self) -> None:
        await self.python(CLEAR)
        folder = await self.python("__result__ = bpy.utils.system_resource('DATAFILES')")
        self.hdri = Path(folder) / "studiolights" / "world"

    async def environment(self, name: str, strength: float, rotation: float = 0.0) -> None:
        await self.call(
            "world_set",
            mode="environment",
            filepath=str(self.hdri / f"{name}.exr"),
            strength=strength,
            rotation=rotation,
            on_conflict="replace",
        )

    async def render(self, path: Path, width: int, height: int, samples: int) -> None:
        if self.options.preview:
            width, height, samples = width // 2, height // 2, max(8, samples // 6)
        await self.call(
            "render_still",
            output_path=str(path),
            engine="CYCLES",
            resolution_x=width,
            resolution_y=height,
            samples=samples,
            denoise=True,
            device="cpu" if self.options.cpu else "gpu",
        )

    async def picture(self, name: str, width: int, height: int, samples: int) -> None:
        png = self.work / f"{name}.png"
        await self.render(png, width, height, samples)
        ffmpeg("-i", png, "-q:v", "3", OUTPUT / f"{name}.jpg")
        print(f"wrote {OUTPUT / name}.jpg")

    async def animation(
        self, name: str, frames: int, width: int, height: int, samples: int, fps: int = 15, every: int = 1
    ) -> None:
        folder = self.work / name
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        step = (4 if self.options.preview else 1) * every
        for index, frame in enumerate(range(1, frames + 1, step)):
            await self.call("timeline_set", frame_current=frame)
            await self.render(folder / f"{index:03d}.png", width, height, samples)
        palette = "split[a][b];[a]palettegen=max_colors=192:stats_mode=diff[p];[b][p]paletteuse=dither=bayer"
        ffmpeg(
            "-framerate", fps / step, "-i", folder / "%03d.png", "-vf", palette, "-loop", "0", OUTPUT / f"{name}.gif"
        )
        print(f"wrote {OUTPUT / name}.gif")


def ffmpeg(*arguments) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, arguments)], check=True)


def smooth(values: list[float], count: int = 64) -> list[float]:
    """Catmull-Rom through evenly spaced radii, so a few numbers give a curved silhouette."""
    result = []
    for index in range(count):
        position = index / (count - 1) * (len(values) - 1)
        k = min(len(values) - 2, int(position))
        t = position - k
        a, b, c, d = (values[max(0, min(len(values) - 1, k + o))] for o in (-1, 0, 1, 2))
        result.append(
            round(0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t**2 + (3 * b - a - 3 * c + d) * t**3), 5)
        )
    return result


# --- scenes ------------------------------------------------------------------------------


async def still_life(studio: Studio) -> None:
    """Glass, copper, ceramic and iron on a wooden table, lit by a real room."""
    await studio.start()

    async def turned(name, x, y, height, profile, wall=0.0):
        """A lathed shape from a few radii; with a wall it is open and hollow."""
        await studio.recipe(
            "sweep-profile",
            name=name,
            location=[x, y, 0],
            path=[[0, 0, 0], [0, 0, height]],
            interpolation="linear",
            samples_per_segment=64,
            radii=smooth(profile),
            sides=128,
            cap_end=not wall,
        )
        if wall:
            await studio.call("object_add_modifier", name=name, modifier_type="SOLIDIFY")
            await studio.call(
                "object_update_modifier", name=name, modifier_name="Solidify", properties={"thickness": wall}
            )

    await turned("Bottle", -0.16, 0.12, 0.42, [0.062, 0.07, 0.07, 0.07, 0.069, 0.06, 0.028, 0.022, 0.022, 0.027])
    await turned("Vase", 0.17, 0.16, 0.3, [0.05, 0.085, 0.108, 0.11, 0.095, 0.066, 0.043, 0.04, 0.052], wall=0.006)
    await turned("Cup", 0.04, -0.09, 0.115, [0.043, 0.047, 0.049, 0.05, 0.052], wall=0.004)
    await turned("Bowl", -0.27, -0.07, 0.075, [0.045, 0.078, 0.096, 0.106, 0.11], wall=0.007)
    await studio.call("object_create", mesh_type="sphere", name="Brass", location=[0.21, -0.07, 0.056], size=0.11)
    await studio.call("object_add_modifier", name="Brass", modifier_type="SUBSURF")
    await studio.call("object_create", mesh_type="cube", name="Table", location=[0, 0, -0.04], size=1.0)
    await studio.call("object_scale", name="Table", scale=[1.5, 0.9, 0.08])
    await studio.recipe("apply-transforms", objects=["Table"], location=False)
    await studio.recipe("bevel-edges", object="Table", width=0.008, segments=3, mode="apply")
    await studio.recipe(
        "layered-material",
        name="Walnut",
        preset="wood",
        assign_to="Table",
        seed=5,
        base={
            "color": [0.2, 0.09, 0.035],
            "color_variation": [0.045, 0.018, 0.007],
            "variation_size": 0.035,
            "roughness": 0.32,
            "bump_strength": 0.1,
            "bump_size": 0.004,
            "grain": {"axis": "x", "stretch": 25, "strength": 0.9},
        },
    )
    await studio.recipe("layered-material", name="Iron", preset="weathered_metal", assign_to="Bowl", seed=2)
    await studio.python(
        MATERIAL
        + """
give('Bottle', material('Glass', (0.32, 0.62, 0.38), 0.02, Transmission_Weight=1.0, Transmission=1.0, IOR=1.5))
give('Vase', material('Glaze', (0.015, 0.06, 0.16), 0.12, Coat_Weight=1.0, Coat_Roughness=0.03))
give('Cup', material('Copper', (0.93, 0.45, 0.27), 0.22, 1.0, Anisotropic=0.5))
give('Brass', material('Brass', (0.89, 0.67, 0.28), 0.09, 1.0))
bpy.ops.object.select_all(action='DESELECT')
"""
    )
    await studio.environment("interior", 1.0, rotation=100)
    await studio.call(
        "light_create",
        light_type="AREA",
        name="Window",
        location=[-1.1, -0.5, 0.9],
        look_at=[0, 0, 0.1],
        energy=14,
        size=0.5,
        color=[1.0, 0.86, 0.68],
    )
    await studio.call(
        "camera_create",
        name="Cam",
        location=[0.12, -1.08, 0.46],
        look_at=[-0.02, 0.03, 0.13],
        lens=70,
        f_stop=2.2,
        focus_distance=1.07,
        set_active=True,
    )
    await studio.picture("still_life", 1600, 1000, 384)


CAR = (
    MATERIAL
    + """
import math
from mathutils import Matrix, Vector

paint = material('Paint', args['color'], 0.28, 0.65, Coat_Weight=1.0, Coat_Roughness=0.04)
glass = material('CarGlass', (0.01, 0.014, 0.02), 0.03, 0.5)
rubber = material('Rubber', (0.008, 0.008, 0.008), 0.75)
chrome = material('Rim', (0.55, 0.57, 0.6), 0.18, 1.0)
head = material('Headlamp', (1.0, 0.92, 0.8), 0.2, Emission_Color=(1.0, 0.92, 0.8), Emission_Strength=18.0)
tail = material('Taillamp', (0.5, 0.01, 0.01), 0.2, Emission_Color=(1.0, 0.02, 0.01), Emission_Strength=7.0)
prefix = args['name']
made = []

def add(name, verts, faces, mat, bevel=0.0, smooth=True):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.materials.append(mat)
    for polygon in mesh.polygons:
        polygon.use_smooth = smooth
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    if bevel:
        modifier = obj.modifiers.new('Bevel', 'BEVEL')
        modifier.width, modifier.segments, modifier.limit_method = bevel, 4, 'ANGLE'
        obj.modifiers.new('Normals', 'WEIGHTED_NORMAL')
    made.append(obj)
    return obj

def slab(name, outline, half_width, mat, bevel, tuck=0.0):
    # A side outline in (y, z), extruded across the car; the upper part tucks in toward the roof.
    low, high = min(z for _, z in outline), max(z for _, z in outline)
    verts = []
    for side in (-1, 1):
        verts += [(side * half_width * (1.0 - tuck * (z - low) / (high - low)), y, z) for y, z in outline]
    n = len(outline)
    faces = [tuple(range(n - 1, -1, -1)), tuple(range(n, 2 * n))]
    faces += [(i, (i + 1) % n, (i + 1) % n + n, i + n) for i in range(n)]
    return add(name, verts, faces, mat, bevel)

def arch(center, radius, count=9):
    return [(center + radius * math.cos(math.pi - math.pi * i / (count - 1)), 0.33 + radius * math.sin(math.pi * i / (count - 1)))
            for i in range(count)]

# Facing -Y: nose at negative y.
body = [(-2.2, 0.36), (-2.24, 0.62), (-2.12, 0.8), (-1.2, 0.94), (-0.75, 1.0), (1.45, 1.03), (2.1, 0.96),
        (2.23, 0.7), (2.18, 0.38), (1.84, 0.28)] + arch(1.35, 0.46)[::-1] + [(0.82, 0.24), (-0.82, 0.24)] + arch(-1.35, 0.46)[::-1] + [(-1.88, 0.28)]
slab(prefix + '_Body', body, 0.93, paint, 0.07, tuck=0.06)
cabin = [(-0.86, 0.98), (-0.2, 1.43), (0.35, 1.5), (0.95, 1.44), (1.68, 1.0)]
slab(prefix + '_Glass', cabin, 0.8, glass, 0.05, tuck=0.22)
roof = [(-0.24, 1.43), (0.35, 1.515), (0.95, 1.455), (0.93, 1.4), (0.35, 1.455), (-0.2, 1.39)]
slab(prefix + '_Roof', roof, 0.68, paint, 0.015)
for side in (-1, 1):
    pillar = [(0.34, 0.99), (0.44, 0.99), (0.4, 1.46), (0.32, 1.46)]
    x = side * 0.73
    add(prefix + f'_Pillar{side}', [(x + side * dx * (1.46 - z) * 0.2 / 0.47 + side * e, y, z) for e, dx in ((0, 1), (0.015, 1)) for y, z in pillar],
        [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)], paint)
    for label, y, z, mat, size in (('Head', -2.215, 0.7, head, (0.32, 0.05, 0.085)), ('Tail', 2.215, 0.84, tail, (0.4, 0.05, 0.075))):
        w, d, h = (v / 2 for v in size)
        cx = side * 0.6
        verts = [(cx + sx * w, y + sy * d, z + sz * h) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
        add(prefix + f'_{label}{side}', verts, [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)], mat, 0.02)

def ring(profile, segments, name, mat):
    # Revolve (radius, x) pairs about the X axis: tyres and rims.
    verts, faces = [], []
    for i in range(segments):
        a = 2 * math.pi * i / segments
        verts += [(x, r * math.cos(a), r * math.sin(a)) for r, x in profile]
    n = len(profile)
    for i in range(segments):
        j = (i + 1) % segments
        faces += [(i * n + k, i * n + (k + 1) % n, j * n + (k + 1) % n, j * n + k) for k in range(n)]
    return add(name, verts, faces, mat)

wheels = []
for label, side, y in (('FL', 1, -1.35), ('FR', -1, -1.35), ('RL', 1, 1.35), ('RR', -1, 1.35)):
    name = f'{prefix}_{label}'
    tyre = ring([(0.24, -0.12), (0.31, -0.125), (0.34, -0.09), (0.345, 0.0), (0.34, 0.09), (0.31, 0.125), (0.24, 0.12)], 48, name, rubber)
    rim = ring([(0.015, side * 0.1), (0.07, side * 0.115), (0.09, side * 0.08), (0.2, side * 0.075), (0.245, side * 0.125), (0.245, -side * 0.1), (0.015, -side * 0.08)], 48, name + '_rim', chrome)
    pieces = [rim]
    for k in range(7):
        a = 2 * math.pi * k / 7
        turn = Matrix.Rotation(a, 4, 'X')
        verts = [(side * (0.092 + sx * 0.012), sy * 0.022, 0.14 + sz * 0.085) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
        spoke = add(f'{name}_spoke{k}', [tuple(turn @ Vector(v)) for v in verts],
                    [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)], chrome, 0.006)
        pieces.append(spoke)
    tyre.location = (side * 0.84, y, 0.345)
    for piece in pieces:
        piece.parent = tyre
    wheels.append(name)

root = bpy.data.objects[prefix + '_Body']
bpy.context.view_layer.update()
for obj in made:
    if obj is not root and obj.parent is None and obj.name not in wheels:
        obj.parent = root
        obj.matrix_parent_inverse = root.matrix_world.inverted()
__result__ = {'body': root.name, 'wheels': wheels}
"""
)


async def night_street(studio: Studio, wetness: float = 0.7) -> None:
    await studio.start()
    await studio.recipe("street-block", length=70, wetness=wetness, crosswalk_at=-17, seed=3)
    for name, x, turn, floors, seed in (("Right", 7.5, -90, 6, 4), ("Left", -7.5, 90, 5, 11)):
        await studio.recipe(
            "building", name=name, row_length=70, location=[x, 0, 0], rotation_z=turn, floors=floors, seed=seed
        )
    await studio.recipe("building", name="End", row_length=30, location=[0, 44, 0], floors=8, seed=7, lit_fraction=0.35)
    await studio.environment("night", 0.5)
    await studio.call(
        "light_create", light_type="SUN", name="Moon", energy=0.12, color=[0.5, 0.65, 1.0], rotation=[50, 20, 30]
    )
    await studio.recipe("fog-volume", size=[26, 90, 16], location=[0, 5, 0], density=0.014, patchiness=0.55)


async def city(studio: Studio) -> None:
    """A foggy, wet street at night with a parked car."""
    await night_street(studio)
    car = await studio.python(CAR, name="Parked", color=[0.28, 0.012, 0.016])
    await studio.call("object_translate", name=car["body"], offset=[2.9, -18.5, 0])
    for wheel in car["wheels"]:
        await studio.call("object_translate", name=wheel, offset=[2.9, -18.5, 0])
    await studio.call(
        "camera_create",
        name="Cam",
        location=[-1.4, -28.5, 1.55],
        look_at=[0.9, -4, 3.1],
        lens=35,
        f_stop=2.4,
        focus_distance=10.5,
        set_active=True,
    )
    await studio.call("color_management_set", exposure=0.25)
    await studio.picture("city_night", 1920, 1080, 256)


async def street_detail(studio: Studio) -> None:
    """The wet night street with facade detail, weathering decals, furniture and a car standing on an anchor."""
    await night_street(studio, wetness=0.85)
    for row in ("Right", "Left"):
        await studio.recipe("facade-detail", target=row, style="mixed", seed=6)
    await studio.recipe(
        "place-decals",
        target="Street",
        name="Wear",
        preset="wet-night",
        seed=5,
        kinds={
            "crack": 26,
            "patch": 6,
            "stain": 7,
            "puddle": 12,
            "wet-patch": 8,
            "manhole": 3,
            "drain": 6,
            "curb-wear": 24,
        },
    )
    placed = await studio.recipe(
        "street-furniture",
        street="Street",
        name="Furniture",
        seed=4,
        items={"bollard": 8, "bench": 3, "bin": 4, "hydrant": 2, "signpost": 2},
        anchors={"cars": 1},
    )
    anchor = placed["anchors"][0]["name"]
    car = await studio.python(CAR, name="Parked", color=[0.28, 0.012, 0.016])
    # The car's origin goes where the anchor is: the anchor is the recipe's contract for an imported model.
    spot = await studio.python(
        "__result__ = list(bpy.data.objects[args['name']].matrix_world.translation)", name=anchor
    )
    for name in (car["body"], *car["wheels"]):
        await studio.call("object_translate", name=name, offset=spot)
    await studio.call(
        "camera_create",
        name="Cam",
        location=[-2.0, -24, 1.45],
        look_at=[0.6, -2, 2.4],
        lens=32,
        f_stop=2.4,
        focus_distance=9.0,
        set_active=True,
    )
    await studio.call("color_management_set", exposure=0.25)
    await studio.picture("city_detail", 1920, 1080, 256)


async def island(studio: Studio) -> None:
    """A palm island in open water: terrain, a slope-aware surface, an ocean that meets the shore, scattered plants."""
    await studio.start()
    sky = {"mode": "sky", "sun_elevation": 32, "sun_rotation": -35, "sun_intensity": 1.0, "on_conflict": "replace"}
    try:
        await studio.call("world_set", sky_type="MULTIPLE_SCATTERING", **sky)
    except RuntimeError:  # Blender before 5 calls the physical sky NISHITA
        await studio.call("world_set", sky_type="NISHITA", **sky)
    await studio.recipe("terrain", name="Isle", size=[420, 420], resolution=256, seed=3)
    await studio.recipe("terrain-material", object="Isle")
    await studio.call(
        "camera_create",
        name="Cam",
        location=[-45, -185, 6],
        look_at=[0, -30, 10],
        lens=30,
        set_active=True,
    )
    await studio.recipe("ocean-surface", terrain="Isle", camera="Cam", waves={"height": 0.45, "seed": 4})
    palms = await studio.recipe("vegetation", kind="palm", name="Palm", variants=4, height=9, lod="mid", seed=5)
    bushes = await studio.recipe("vegetation", kind="bush", name="Bush", variants=3, height=1.6, lod="mid", seed=6)
    rocks = await studio.recipe("rock-variants", name="Rock", style="angular", variants=4, size=1.8, lod="mid", seed=2)
    inland = [{"attribute": "shore_distance", "min": 5}]
    await studio.recipe(
        "scatter-on-surface",
        surface="Isle",
        name="Palms",
        count=420,
        seed=7,
        max_slope=26,
        masks=inland,
        min_spacing=2.0,
        clusters={"count": 14, "radius": 45, "share": 0.8},
        species=[
            {"source": f"Palm_{i:02d}", "scale": [0.8, 1.25], "radius": 2.0, "pivot": "base"} for i in range(1, 5)
        ],
    )
    await studio.recipe(
        "scatter-on-surface",
        surface="Isle",
        name="Undergrowth",
        count=900,
        seed=8,
        max_slope=30,
        masks=inland,
        species=[{"source": f"Bush_{i:02d}", "scale": [0.7, 1.3], "radius": 0.8, "pivot": "base"} for i in range(1, 4)],
    )
    await studio.recipe(
        "scatter-on-surface",
        surface="Isle",
        name="Boulders",
        count=160,
        seed=9,
        max_slope=60,
        masks=[{"attribute": "shore_distance", "max": 40}],
        species=[{"source": f"Rock_{i:02d}", "scale": [0.5, 2.2], "align": 0.8, "offset": -0.15} for i in range(1, 5)],
    )
    await studio.python(
        "for name in args['sources']:\n"
        "    for obj in bpy.data.collections[name].objects:\n"
        "        obj.hide_render = obj.hide_viewport = True\n",
        sources=[palms["collection"], bushes["collection"], rocks["collection"]],
    )
    await studio.call("color_management_set", exposure=-1.2)
    await studio.picture("island", 1920, 1080, 128)


async def car(studio: Studio) -> None:
    """The wheel rig: the car drives in, its wheels roll with the distance and the front wheels steer."""
    await night_street(studio, wetness=0.8)
    made = await studio.python(CAR, name="Taxi", color=[0.75, 0.38, 0.01])
    for name in (made["body"], *made["wheels"]):
        await studio.call("object_translate", name=name, offset=[1.9, -12, 0])
    rig = await studio.recipe("wheel-rig", body=made["body"], wheels=made["wheels"], steering=made["wheels"][:2])
    frames = 40
    await studio.call("timeline_set", frame_start=1, frame_end=frames)
    await studio.call("keyframe_add", name=rig["control"], property="location", frame=1, interpolation="LINEAR")
    await studio.call("object_translate", name=rig["control"], offset=[0, -4.3, 0])
    await studio.call("keyframe_add", name=rig["control"], property="location", frame=frames, interpolation="LINEAR")
    await studio.call(
        "camera_create",
        name="Cam",
        location=[-5.6, -20.4, 1.35],
        look_at=[1.9, -14.9, 0.7],
        lens=36,
        set_active=True,
    )
    await studio.call("color_management_set", exposure=0.3)
    await studio.animation("car", frames, 720, 405, 48)


# A floor that curves up into a wall, so studio shots have no horizon line.
BACKDROP = """
import math
profile = [(-12.0, 0.0), (1.8, 0.0)]
profile += [(1.8 + 2.5 * math.sin(a), 2.5 - 2.5 * math.cos(a)) for a in (math.radians(d) for d in range(6, 91, 6))]
profile += [(4.3, 9.0)]
verts = [(x, y, z) for x in (-12.0, 12.0) for y, z in profile]
n = len(profile)
mesh = bpy.data.meshes.new('Backdrop')
mesh.from_pydata(verts, [], [(i, i + n, i + n + 1, i + 1) for i in range(n - 1)])
for polygon in mesh.polygons:
    polygon.use_smooth = True
paper = bpy.data.materials.new('Paper')
paper.use_nodes = True
shader = paper.node_tree.nodes.get('Principled BSDF')
shader.inputs['Base Color'].default_value = (*args['color'], 1.0)
shader.inputs['Roughness'].default_value = args['roughness']
mesh.materials.append(paper)
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Backdrop', mesh))
"""

BRONZE = (
    MATERIAL
    + """
bronze = material('Bronze', (0.42, 0.2, 0.09), 0.34, 1.0)
tree = bronze.node_tree
shader = tree.nodes.get('Principled BSDF')
noise = tree.nodes.new('ShaderNodeTexNoise')
noise.inputs['Scale'].default_value = 7.0
noise.inputs['Detail'].default_value = 8.0
coords = tree.nodes.new('ShaderNodeTexCoord')
tree.links.new(coords.outputs['Object'], noise.inputs['Vector'])
ramp = tree.nodes.new('ShaderNodeValToRGB')
ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[0].color = 0.42, (0.46, 0.22, 0.095, 1)
ramp.color_ramp.elements[1].position, ramp.color_ramp.elements[1].color = 0.68, (0.1, 0.075, 0.045, 1)
tree.links.new(noise.outputs['Fac'], ramp.inputs[0])
tree.links.new(ramp.outputs['Color'], shader.inputs['Base Color'])
give(args['object'], bronze)
"""
)

# Angles are given in the armature's space, so they do not depend on each bone's roll.
POSE = """
import math
from mathutils import Quaternion, Vector

rig = bpy.data.objects[args['rig']]
for frame, pose in args['keys']:
    for name, turns in pose.items():
        bone = rig.pose.bones[name]
        rest = bone.bone.matrix_local.to_quaternion()
        total = Quaternion()
        for axis, degrees in turns:
            total = Quaternion(Vector(axis), math.radians(degrees)) @ total
        bone.rotation_mode = 'QUATERNION'
        bone.rotation_quaternion = rest.inverted() @ total @ rest
        bone.keyframe_insert('rotation_quaternion', frame=frame)
"""

# Curl the fingers toward the palm: each finger turns about the axis across the hand.
CURL = """
import math
from mathutils import Quaternion

rig = bpy.data.objects[args['rig']]
side = args['side']
hand = rig.data.bones['hand' + side]
along = (hand.tail_local - hand.head_local).normalized()
across = (rig.data.bones['index_01' + side].head_local - rig.data.bones['pinky_01' + side].head_local).normalized()
palm = along.cross(across).normalized()
if palm.x * hand.head_local.x > 0:
    palm.negate()  # the palm faces the body
axis = along.cross(palm).normalized()
for index, finger in enumerate(('index', 'middle', 'ring', 'pinky')):
    for frame, amount in args['keys']:
        for joint, degrees in (('01', 70), ('02', 85)):
            bone = rig.pose.bones[f'{finger}_{joint}{side}']
            rest = bone.bone.matrix_local.to_quaternion()
            bone.rotation_mode = 'QUATERNION'
            bone.rotation_quaternion = rest.inverted() @ Quaternion(axis, math.radians(degrees * amount)) @ rest
            bone.keyframe_insert('rotation_quaternion', frame=frame + index * args['stagger'])
"""


async def person(studio: Studio, name: str = "Ada", detail: str = "high") -> str:
    """A dressed, rigged human with eyes that can look and blink; returns the armature's name."""
    await studio.recipe("humanoid-base-mesh", name=name, body="anatomical", detail=detail, muscle=0.3)
    rig = await studio.recipe("humanoid-rig", object=name, fingers=True)
    await studio.recipe(
        "layered-material",
        name="Skin",
        preset="skin",
        assign_to=name,
        base={"color": [0.62, 0.36, 0.26], "color_variation": [0.5, 0.26, 0.2]},
    )
    await studio.recipe(
        "face-parts", fit_to=name, parts=["eyes", "lids", "lashes", "brows"], iris_color=[0.1, 0.16, 0.12]
    )
    for garment, color in (
        ("trousers", [0.02, 0.03, 0.06]),
        ("long_sleeve", [0.42, 0.05, 0.04]),
        ("shoes", [0.02, 0.02, 0.022]),
    ):
        made = await studio.recipe("humanoid-clothing", fit_to=name, garment=garment, color=color)
        if garment in ("trousers", "long_sleeve"):
            await studio.recipe(
                "layered-material",
                name=f"{garment}_cloth",
                preset="fabric",
                assign_to=made["object"],
                base={"color": color},
            )
    await studio.recipe("humanoid-hair", fit_to=name)
    return rig["armature"]


async def studio_lights(studio: Studio, target: list[float], key: float, rim: float, fill: float = 0) -> None:
    """A warm key from the front left, a cool rim from behind and, for faces, a fill beside the camera."""
    for name, location, energy, color in (
        ("Key", [-2.2, -2.4, 2.8], key, [1.0, 0.92, 0.82]),
        ("Rim", [2.0, 1.8, 2.4], rim, [0.55, 0.7, 1.0]),
        ("Fill", [1.4, -2.6, 1.9], fill, [0.9, 0.94, 1.0]),
    ):
        if not energy:
            continue
        await studio.call(
            "light_create",
            light_type="AREA",
            name=name,
            location=location,
            look_at=target,
            energy=energy,
            size=1.2,
            color=color,
        )


async def walk(studio: Studio) -> None:
    """A person walks down the wet night street toward the camera, glancing around; the camera backs away."""
    await night_street(studio, wetness=0.85)
    for row in ("Right", "Left"):
        await studio.recipe("facade-detail", target=row, style="mixed", seed=6)
    rig = await person(studio)
    moved = await studio.recipe("humanoid-motion", armature=rig, motion="walk", cycles=3, travel=True, seed=4)
    frames = moved["frame_end"] - moved["frame_start"]
    # On the right sidewalk, a curb above the road, beside the lit shopfronts.
    await studio.call("object_translate", name=rig, offset=[5.6, -6.6, 0.15])
    await studio.call("timeline_set", frame_start=1, frame_end=frames)
    await studio.call(
        "camera_create",
        name="Cam",
        # On the sidewalk, looking up the street past the figure; this stretch has no lamp post beside the camera.
        location=[6.1, -11.0, 1.35],
        look_at=[3.6, -3.6, 1.05],
        lens=32,
        f_stop=2.0,
        focus_distance=4.4,
        set_active=True,
    )
    # The camera backs away as fast as the figure comes, so the walk is seen whole.
    await studio.call("keyframe_add", name="Cam", property="location", frame=1, interpolation="LINEAR")
    await studio.call("object_translate", name="Cam", offset=[0, -moved["distance"], 0])
    await studio.call("keyframe_add", name="Cam", property="location", frame=frames + 1, interpolation="LINEAR")
    await studio.call(
        "light_create",
        light_type="AREA",
        name="Shopfront",
        location=[7.2, -9.1, 2.6],
        look_at=[5.6, -6.6, 1.4],
        energy=120,
        size=3.0,
        color=[1.0, 0.8, 0.6],
    )
    await studio.call("object_parent", name="Shopfront", parent="Cam", keep_transform=True)
    await studio.call("color_management_set", exposure=0.6)
    await studio.animation("walk", frames, 640, 360, 64, fps=24, every=2)


async def portrait(studio: Studio) -> None:
    """Head and shoulders: the eyes glance, the head follows and the lids blink."""
    await studio.start()
    rig = await person(studio)
    moved = await studio.recipe("humanoid-motion", armature=rig, motion="idle", cycles=1, seed=11)
    frames = moved["frame_end"] - moved["frame_start"]
    await studio.call("timeline_set", frame_start=1, frame_end=frames)
    await studio.python(BACKDROP, color=[0.03, 0.035, 0.045], roughness=0.7)
    await studio.environment("studio", 0.35, rotation=40)
    await studio_lights(studio, [0, 0, 1.66], 90, 160, fill=45)
    await studio.call(
        "camera_create",
        name="Cam",
        location=[0.25, -1.66, 1.69],
        look_at=[0, -0.02, 1.655],
        lens=85,
        f_stop=4.0,
        focus_distance=1.58,
        set_active=True,
    )
    await studio.animation("portrait", frames, 480, 288, 96, fps=24, every=2)


async def jump(studio: Studio) -> None:
    """A standing jump: crouch, arm swing, flight for as long as gravity allows, and a landing through the toes."""
    await studio.start()
    rig = await person(studio, detail="medium")
    moved = await studio.recipe("humanoid-motion", armature=rig, motion="jump", cycles=1, distance=0.9)
    frames = moved["frame_end"] - moved["frame_start"]
    await studio.call("object_rotate", name=rig, rotation=[0, 0, 55])
    await studio.call("timeline_set", frame_start=1, frame_end=frames)
    await studio.python(BACKDROP, color=[0.03, 0.035, 0.045], roughness=0.7)
    await studio.environment("studio", 0.4, rotation=40)
    await studio_lights(studio, [0.3, -0.2, 1.1], 260, 340)
    await studio.call(
        "camera_create", name="Cam", location=[0.6, -6.4, 1.3], look_at=[0.35, -0.25, 0.95], lens=45, set_active=True
    )
    await studio.animation("jump", frames, 480, 288, 64, fps=24, every=2)


async def figure(studio: Studio) -> None:
    """A bronze figure with finger bones, for the close-up of the hand."""
    await studio.start()
    await studio.recipe(
        "humanoid-base-mesh", name="Hero", body="anatomical", detail="high", muscle=1.2, preset="heroic"
    )
    await studio.recipe("humanoid-rig", object="Hero", fingers=True)
    await studio.python(BRONZE, object="Hero")
    await studio.python(BACKDROP, color=[0.018, 0.022, 0.032], roughness=0.65)
    await studio.environment("studio", 0.5, rotation=40)
    await studio_lights(studio, [0, 0, 1.1], 130, 220)


async def hand(studio: Studio) -> None:
    """Finger bones close up: each finger curls and opens in turn."""
    await figure(studio)
    wrist, tip = await studio.python(
        "m = bpy.data.objects['Hero']['humanoid_landmarks']\n__result__ = [list(m['wrist.L']), list(m['middle_tip.L'])]"
    )
    centre = [(a + b) / 2 for a, b in zip(wrist, tip, strict=True)]
    await studio.python(CURL, rig="Hero_Rig", side=".L", stagger=3, keys=[[1, 0], [12, 0.82], [22, 0.82], [32, 0]])
    await studio.call("timeline_set", frame_start=1, frame_end=42)
    eye = [centre[0] + 0.28, centre[1] - 0.56, centre[2] + 0.12]
    await studio.call(
        "camera_create",
        name="Cam",
        location=eye,
        look_at=centre,
        lens=75,
        f_stop=2.8,
        focus_distance=math.dist(eye, centre),
        set_active=True,
    )
    await studio.animation("hand", 42, 540, 540, 48)


async def tentacle(studio: Studio) -> None:
    """armature-rig on a mesh that is no humanoid: a chain of bones with distance weights."""
    await studio.start()
    count, length = 12, 2.4
    await studio.recipe(
        "sweep-profile",
        name="Tentacle",
        path=[[0, 0, 0], [0, 0, length]],
        interpolation="linear",
        samples_per_segment=64,
        radii=[0.24, 0.2, 0.16, 0.12, 0.085, 0.055, 0.03, 0.008],
        sides=64,
    )
    await studio.python(
        MATERIAL
        + """
import math
skin = material('Skin', (0.23, 0.028, 0.07), 0.22, Coat_Weight=0.6, Subsurface_Weight=0.2, Subsurface_Scale=0.05)
tree = skin.node_tree
shader = tree.nodes.get('Principled BSDF')
coords = tree.nodes.new('ShaderNodeTexCoord')
cells = tree.nodes.new('ShaderNodeTexVoronoi')
cells.inputs['Scale'].default_value = 26.0
bump = tree.nodes.new('ShaderNodeBump')
bump.inputs['Distance'].default_value = 0.02
tree.links.new(coords.outputs['Object'], cells.inputs['Vector'])
tree.links.new(cells.outputs['Distance'], bump.inputs['Height'])
tree.links.new(bump.outputs['Normal'], shader.inputs['Normal'])
give('Tentacle', skin)
sucker = material('Sucker', (0.75, 0.42, 0.36), 0.3, Coat_Weight=0.5)
body = bpy.data.objects['Tentacle']
parts = []
radii = [0.24, 0.2, 0.16, 0.12, 0.085, 0.055, 0.03, 0.008]
for i in range(38):
    t = 0.035 + i * 0.0245
    k = min(len(radii) - 2, int(t * (len(radii) - 1)))
    f = t * (len(radii) - 1) - k
    r = radii[k] * (1 - f) + radii[k + 1] * f
    bpy.ops.mesh.primitive_torus_add(major_radius=r * 0.23, minor_radius=r * 0.11, location=((i % 2 - 0.5) * r * 0.55, -r * 0.96, t * args['length']), rotation=(math.pi / 2, 0, 0))
    ring = bpy.context.object
    ring.data.materials.append(sucker)
    bpy.ops.object.shade_smooth()
    parts.append(ring)
bpy.ops.object.select_all(action='DESELECT')
for part in parts:
    part.select_set(True)
body.select_set(True)
bpy.context.view_layer.objects.active = body
bpy.ops.object.join()
bpy.ops.object.select_all(action='DESELECT')
""",
        length=length,
    )
    bones = [
        {
            "name": f"b{i:02d}",
            "head": [0, 0, length * i / count],
            "tail": [0, 0, length * (i + 1) / count],
            **({"parent": f"b{i - 1:02d}"} if i else {}),
        }
        for i in range(count)
    ]
    await studio.recipe("armature-rig", object="Tentacle", bones=bones, weights="distance", name="Rig")
    frames = 40
    keys = []
    for frame in range(1, frames + 2, 5):
        phase = 2 * math.pi * (frame - 1) / frames
        pose = {
            f"b{i:02d}": [
                ((0, 1, 0), (5 + i * 1.6) * math.sin(phase - i * 0.55)),
                ((1, 0, 0), (2 + i * 0.8) * math.cos(phase - i * 0.45)),
            ]
            for i in range(1, count)
        }
        keys.append((frame, pose))
    await studio.python(POSE, rig="Rig", keys=keys)
    await studio.call("timeline_set", frame_start=1, frame_end=frames)
    await studio.python(BACKDROP, color=[0.006, 0.016, 0.022], roughness=0.38)
    await studio.environment("sunset", 0.3, rotation=200)
    for name, location, energy, color in (
        ("Key", [-2.2, -2.0, 3.0], 110, [1.0, 0.82, 0.66]),
        ("Rim", [2.2, 1.2, 2.2], 160, [0.25, 0.75, 1.0]),
    ):
        await studio.call(
            "light_create",
            light_type="AREA",
            name=name,
            location=location,
            look_at=[0, 0, 1.1],
            energy=energy,
            size=1.0,
            color=color,
        )
    await studio.call(
        "camera_create", name="Cam", location=[0.3, -4.9, 1.75], look_at=[0, 0, 1.15], lens=60, set_active=True
    )
    await studio.animation("tentacle", frames, 540, 540, 48)


SCENES = {
    scene.__name__: scene
    for scene in (city, street_detail, island, still_life, car, walk, portrait, jump, hand, tentacle)
}


async def main(options: argparse.Namespace) -> str | None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    command = shutil.which("blender-mcp-server", path=str(Path(sys.executable).parent)) or "blender-mcp-server"
    server = StdioServerParameters(command=command, env=dict(os.environ))
    with tempfile.TemporaryDirectory() as work, open(Path(work) / "server.log", "w") as log:
        async with stdio_client(server, errlog=log) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            studio = Studio(session, options, Path(work))
            in_use = await studio.python("__result__ = bool(bpy.data.filepath) or bpy.data.is_dirty")
            if in_use and not options.force:
                return "Blender has a project open that this would clear. Use a new file or --force."
            for name in options.scenes or SCENES:
                await SCENES[name](studio)
    return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenes", nargs="*", help=f"any of: {', '.join(SCENES)}; default: all")
    parser.add_argument("--preview", action="store_true", help="half size, few samples, every fourth frame")
    parser.add_argument("--cpu", action="store_true", help="render without a GPU")
    parser.add_argument("--force", action="store_true", help="clear the open project even if it is saved or changed")
    parser.add_argument("--output", type=Path, help="folder for the results")
    arguments = parser.parse_args()
    if unknown := set(arguments.scenes) - set(SCENES):
        parser.error(f"unknown scene: {', '.join(sorted(unknown))}")
    if arguments.output:
        OUTPUT = arguments.output.resolve()
    sys.exit(asyncio.run(main(arguments)))
