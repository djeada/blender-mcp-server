"""Scene-level benchmark parts: sequences, measurements and the objective rubric for outdoor environments.

scripts/asset_benchmark.py owns the commands and the result files; this module holds what is specific to whole
scenes (a detailed daytime street, a wet night street, a tropical island):

- `sequence` gives the staged MCP calls of a scripted run: `baseline` uses primitives and typed tools, as an
  agent without the recipe catalog would; `enhanced` uses the street, landscape and sky recipes. Both start from
  the brief's fixed camera and are fully determined by the brief (no clock, no unseeded randomness).
- `MEASURE` runs inside Blender and reports what can be counted on the finished scene: budgets, contact between
  placed objects and the ground, water and shore alignment, material bindings, UVs, camera coverage, scale, and
  exposure and clipping of the final render.
- `score` turns those measurements into the objective score. It is pure, so CI recomputes committed results
  without Blender. It says nothing about photographic realism: that is the separate visual review.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

CAMERA = "Cam"
STAGES = ("blockout", "materials", "lighting")
WEIGHTS = {
    "budget": 15,
    "contact": 15,
    "shore": 10,
    "scale": 10,
    "materials": 15,
    "uv": 5,
    "camera": 10,
    "exposure": 7,
    "contrast": 3,
    "clipping": 10,
    "reproducible": 10,
}
REVIEW_SCALES = (
    "composition",
    "depth",
    "scale",
    "materials",
    "vegetation",
    "lighting",
    "atmosphere",
    "repetition",
    "artifacts",
)

Call = tuple[str, dict]
Stage = tuple[str, list[Call]]


def _recipe(recipe: str, **arguments) -> Call:
    return "blender_recipe_run", {"recipe": recipe, "arguments": arguments}


# --- scripted sequences ----------------------------------------------------------------------------


def _box(name: str, center: list[float], half: list[float], material: str, collection: str | None = None) -> list[Call]:
    calls: list[Call] = [
        ("blender_object_create", {"mesh_type": "cube", "name": name, "location": center}),
        ("blender_object_scale", {"name": name, "scale": half}),
        ("blender_material_assign", {"object": name, "material": material}),
    ]
    if collection:
        calls.append(("blender_collection_add_object", {"collection": collection, "object": name}))
    return calls


def _street_baseline(night: bool) -> list[Stage]:
    """A street from boxes: a road, two sidewalks, eight buildings, six lamp posts. Dimensions are real-world."""
    blockout: list[Call] = [("blender_collection_create", {"name": "Furniture"})]
    for name, center, half in (
        ("Street_road", [0, 0, -0.05], [4.5, 35, 0.05]),
        ("Street_sidewalk_R", [6.0, 0, 0.075], [1.5, 35, 0.075]),
        ("Street_sidewalk_L", [-6.0, 0, 0.075], [1.5, 35, 0.075]),
    ):
        blockout += [
            ("blender_object_create", {"mesh_type": "cube", "name": name, "location": center}),
            ("blender_object_scale", {"name": name, "scale": half}),
        ]
    heights = [14, 19, 16, 21]
    for side, sign in (("Right", 1), ("Left", -1)):
        for index, y in enumerate((-26.25, -8.75, 8.75, 26.25)):
            height = heights[index] + (2 if side == "Left" else 0)
            blockout += [
                (
                    "blender_object_create",
                    {"mesh_type": "cube", "name": f"{side}_{index + 1:02d}", "location": [sign * 13.5, y, height / 2]},
                ),
                ("blender_object_scale", {"name": f"{side}_{index + 1:02d}", "scale": [6, 8.5, height / 2]}),
            ]
    for index, (x, y) in enumerate(((5.2, -20), (-5.2, -20), (5.2, 0), (-5.2, 0), (5.2, 20), (-5.2, 20))):
        name = f"Post_{index + 1:02d}"
        blockout += [
            ("blender_object_create", {"mesh_type": "cylinder", "name": name, "location": [x, y, 2.65]}),
            ("blender_object_scale", {"name": name, "scale": [0.06, 0.06, 2.5]}),
            ("blender_collection_add_object", {"collection": "Furniture", "object": name}),
        ]
    asphalt = (0.03, 0.03, 0.035) if night else (0.06, 0.06, 0.065)
    materials: list[Call] = [
        ("blender_material_create", {"name": "Asphalt", "color": list(asphalt)}),
        ("blender_material_create", {"name": "Concrete", "color": [0.35, 0.35, 0.33]}),
        ("blender_material_create", {"name": "Brick", "color": [0.45, 0.2, 0.14]}),
        ("blender_material_create", {"name": "Iron", "color": [0.1, 0.1, 0.11]}),
        ("blender_material_assign", {"object": "Street_road", "material": "Asphalt"}),
        ("blender_material_assign", {"object": "Street_sidewalk_R", "material": "Concrete"}),
        ("blender_material_assign", {"object": "Street_sidewalk_L", "material": "Concrete"}),
    ]
    materials += [
        ("blender_material_assign", {"object": f"{s}_{i:02d}", "material": "Brick"})
        for s in ("Right", "Left")
        for i in range(1, 5)
    ]
    materials += [("blender_material_assign", {"object": f"Post_{i:02d}", "material": "Iron"}) for i in range(1, 7)]
    if night:
        lighting: list[Call] = [
            (
                "blender_world_set",
                {"mode": "color", "color": [0.012, 0.018, 0.04], "strength": 1.0, "on_conflict": "replace"},
            ),
            (
                "blender_light_create",
                {
                    "light_type": "SUN",
                    "name": "Moon",
                    "energy": 0.12,
                    "color": [0.5, 0.65, 1.0],
                    "rotation": [50, 20, 30],
                },
            ),
        ]
        lighting += [
            (
                "blender_light_create",
                {
                    "light_type": "POINT",
                    "name": f"Lamp_{i}",
                    "location": [x, y, 5.3],
                    "energy": 600,
                    "color": [1.0, 0.75, 0.45],
                },
            )
            for i, (x, y) in enumerate(((5.2, -20), (-5.2, 0), (5.2, 20)), 1)
        ]
    else:
        lighting = [
            (
                "blender_world_set",
                {"mode": "color", "color": [0.5, 0.6, 0.8], "strength": 0.6, "on_conflict": "replace"},
            ),
            ("blender_light_create", {"light_type": "SUN", "name": "Sun", "energy": 3.0, "rotation": [50, 0, 30]}),
        ]
    return [("blockout", blockout), ("materials", materials), ("lighting", lighting)]


def _street_enhanced(night: bool) -> list[Stage]:
    wetness = 0.85 if night else 0.05
    blockout = [
        _recipe("street-block", length=70, wetness=wetness, crosswalk_at=-17, seed=3),
        _recipe("building", name="Right", row_length=70, location=[7.5, 0, 0], rotation_z=-90, floors=6, seed=4),
        _recipe("building", name="Left", row_length=70, location=[-7.5, 0, 0], rotation_z=90, floors=5, seed=11),
        _recipe("building", name="End", row_length=30, location=[0, 44, 0], floors=8, seed=7),
    ]
    kinds = {"crack": 20, "patch": 6, "stain": 6, "manhole": 3, "drain": 6, "curb-wear": 20}
    if night:
        kinds |= {"puddle": 12, "wet-patch": 8}
    materials = [
        _recipe("facade-detail", target="Right", style="mixed", seed=6),
        _recipe("facade-detail", target="Left", style="mixed", seed=6),
        _recipe(
            "place-decals",
            target="Street",
            name="Wear",
            preset="wet-night" if night else "daytime",
            seed=5,
            kinds=kinds,
        ),
        _recipe(
            "street-furniture",
            street="Street",
            name="Furniture",
            seed=4,
            items={"bollard": 8, "bench": 3, "bin": 4, "hydrant": 2, "signpost": 2},
        ),
    ]
    if night:
        lighting: list[Call] = [
            (
                "blender_world_set",
                {"mode": "color", "color": [0.012, 0.018, 0.04], "strength": 1.0, "on_conflict": "replace"},
            ),
            (
                "blender_light_create",
                {
                    "light_type": "SUN",
                    "name": "Moon",
                    "energy": 0.12,
                    "color": [0.5, 0.65, 1.0],
                    "rotation": [50, 20, 30],
                },
            ),
            _recipe("fog-volume", size=[26, 90, 16], location=[0, 5, 0], density=0.014, patchiness=0.55),
            ("blender_color_management_set", {"exposure": 0.25}),
        ]
    else:
        # The preset is exposed for open ground in full sun (-6 EV); this street lies in the shade of its buildings.
        lighting = [
            _recipe("sky-weather", preset="clear-tropical-midday", azimuth=200),
            ("blender_color_management_set", {"exposure": -3.5}),
        ]
    return [("blockout", blockout), ("materials", materials), ("lighting", lighting)]


def _island_baseline() -> list[Stage]:
    """An ellipsoid island in a plane of water with cones for palms placed by formula, as without the recipes."""
    rng = random.Random(7)
    a, b, c = 150.0, 130.0, 12.0
    blockout: list[Call] = [
        ("blender_object_create", {"mesh_type": "sphere", "name": "Isle", "location": [0, 0, 0]}),
        ("blender_object_scale", {"name": "Isle", "scale": [a, b, c]}),
        ("blender_object_create", {"mesh_type": "plane", "name": "Ocean", "location": [0, 0, 0]}),
        ("blender_object_scale", {"name": "Ocean", "scale": [420, 420, 1]}),
        ("blender_collection_create", {"name": "Palms"}),
    ]
    placed = 0
    while placed < 40:
        x, y = rng.uniform(-a, a) * 0.8, rng.uniform(-b, b) * 0.8
        inside = 1 - (x / a) ** 2 - (y / b) ** 2
        if inside <= 0.25:
            continue
        placed += 1
        name = f"Palm_{placed:02d}"
        blockout += [
            (
                "blender_object_create",
                {
                    "mesh_type": "cone",
                    "name": name,
                    "location": [round(x, 3), round(y, 3), round(c * math.sqrt(inside) + 3, 3)],
                },
            ),
            ("blender_object_scale", {"name": name, "scale": [0.8, 0.8, 3.0]}),
            ("blender_collection_add_object", {"collection": "Palms", "object": name}),
        ]
    materials: list[Call] = [
        ("blender_material_create", {"name": "Sand", "color": [0.55, 0.45, 0.3]}),
        ("blender_material_create", {"name": "Sea", "color": [0.02, 0.2, 0.3]}),
        ("blender_material_create", {"name": "Leaf", "color": [0.08, 0.3, 0.06]}),
        ("blender_material_assign", {"object": "Isle", "material": "Sand"}),
        ("blender_material_assign", {"object": "Ocean", "material": "Sea"}),
    ]
    materials += [("blender_material_assign", {"object": f"Palm_{i:02d}", "material": "Leaf"}) for i in range(1, 41)]
    lighting: list[Call] = [
        ("blender_world_set", {"mode": "color", "color": [0.45, 0.6, 0.85], "strength": 0.8, "on_conflict": "replace"}),
        ("blender_light_create", {"light_type": "SUN", "name": "Sun", "energy": 4.0, "rotation": [55, 0, -35]}),
    ]
    return [("blockout", blockout), ("materials", materials), ("lighting", lighting)]


def _island_enhanced() -> list[Stage]:
    inland = [{"attribute": "shore_distance", "min": 5}]
    blockout = [
        _recipe("terrain", name="Isle", size=[420, 420], resolution=192, seed=3),
        _recipe("ocean-surface", terrain="Isle", camera=CAMERA, waves={"height": 0.45, "seed": 4}),
    ]
    materials = [
        _recipe("terrain-material", object="Isle"),
        _recipe("vegetation", kind="palm", name="Palm", variants=4, height=9, lod="mid", seed=5),
        _recipe("vegetation", kind="bush", name="Bush", variants=3, height=1.6, lod="mid", seed=6),
        _recipe("rock-variants", name="Rock", style="angular", variants=4, size=1.8, lod="mid", seed=2),
        _recipe(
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
        ),
        _recipe(
            "scatter-on-surface",
            surface="Isle",
            name="Undergrowth",
            count=900,
            seed=8,
            max_slope=30,
            masks=inland,
            species=[
                {"source": f"Bush_{i:02d}", "scale": [0.7, 1.3], "radius": 0.8, "pivot": "base"} for i in range(1, 4)
            ],
        ),
        _recipe(
            "scatter-on-surface",
            surface="Isle",
            name="Boulders",
            count=160,
            seed=9,
            max_slope=60,
            masks=[{"attribute": "shore_distance", "max": 40}],
            species=[
                {"source": f"Rock_{i:02d}", "scale": [0.5, 2.2], "align": 0.8, "offset": -0.15} for i in range(1, 5)
            ],
        ),
    ]
    lighting = [_recipe("sky-weather", preset="clear-tropical-midday", azimuth=215)]
    return [("blockout", blockout), ("materials", materials), ("lighting", lighting)]


SEQUENCES = {
    ("street-day", "baseline"): lambda: _street_baseline(night=False),
    ("street-day", "enhanced"): lambda: _street_enhanced(night=False),
    ("street-night-wet", "baseline"): lambda: _street_baseline(night=True),
    ("street-night-wet", "enhanced"): lambda: _street_enhanced(night=True),
    ("tropical-island", "baseline"): _island_baseline,
    ("tropical-island", "enhanced"): _island_enhanced,
}


# Starts every run from an empty scene, world and node-group library, so a rebuild meets nothing left by the first run.
RESET = """
import bpy
for block in list(bpy.data.objects):
    bpy.data.objects.remove(block)
for kind in ('meshes', 'materials', 'lights', 'cameras', 'curves', 'armatures', 'actions', 'images',
             'node_groups', 'textures', 'particles'):
    for block in list(getattr(bpy.data, kind)):
        getattr(bpy.data, kind).remove(block)
for collection in list(bpy.data.collections):
    bpy.data.collections.remove(collection)
for world in list(bpy.data.worlds):
    bpy.data.worlds.remove(world)
world = bpy.data.worlds.new('World')
world.use_nodes = True
bpy.context.scene.world = world
bpy.context.scene.camera = None
bpy.context.scene.view_settings.exposure = 0.0
__result__ = True
"""


def camera_call(brief: dict) -> Call:
    """The fixed camera is part of the brief, so every variant and every model starts with the same one."""
    return "blender_camera_create", {"name": CAMERA, "set_active": True, **brief["camera"]}


def sequence(brief: dict, variant: str) -> list[Stage]:
    try:
        stages = SEQUENCES[brief["id"], variant]()
    except KeyError:
        raise SystemExit(f"No scripted {variant} sequence for {brief['id']}") from None
    assert tuple(name for name, _ in stages) == STAGES
    return stages


def manifest(brief: dict, variant: str) -> dict:
    """What a run did, in enough detail to repeat it: every call with its arguments and seeds, no binaries."""
    stages = [
        {"stage": name, "calls": [{"tool": tool, "arguments": arguments} for tool, arguments in calls]}
        for name, calls in sequence(brief, variant)
    ]
    tool, arguments = camera_call(brief)
    seeds = sorted(
        {
            f"{call['arguments'].get('recipe', call['tool'])}:{call['arguments']['arguments']['seed']}"
            for stage in stages
            for call in stage["calls"]
            if isinstance(call["arguments"].get("arguments"), dict) and "seed" in call["arguments"]["arguments"]
        }
    )
    return {
        "brief_revision": brief["revision"],
        "camera": {"tool": tool, "arguments": arguments},
        "stages": stages,
        "seeds": seeds,
        "resources": [],  # nothing is downloaded: every material here is procedural (see docs/acquisition.md)
    }


# --- measurement inside Blender ----------------------------------------------------------------------

MEASURE = r"""
import bpy, hashlib, json, math, re
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from bpy_extras.object_utils import world_to_camera_view

SPEC = json.loads(__SPEC__)
scene = bpy.context.scene
bpy.context.view_layer.update()
depsgraph = bpy.context.evaluated_depsgraph_get()
shown = [o for o in scene.objects if o.type == 'MESH' and not o.hide_render and not o.name.startswith('mcp-')]

def corners(obj):
    return [obj.matrix_world @ Vector(c) for c in obj.bound_box]

cache = {}
def triangles(obj):
    key = obj.data.name if not obj.modifiers else None
    if key in cache:
        return cache[key]
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        count = sum(len(p.vertices) - 2 for p in mesh.polygons)
    finally:
        evaluated.to_mesh_clear()
    if key:
        cache[key] = count
    return count

report = {'objects': len(shown), 'triangles': sum(triangles(o) for o in shown)}
used = [[s.material for s in o.material_slots if s.material] for o in shown]
report['materials'] = len({m.name for group in used for m in group})
report['material_fraction'] = round(sum(bool(g) for g in used) / max(1, len(shown)), 4)
textures = [n.image for m in bpy.data.materials if m.node_tree for n in m.node_tree.nodes if n.type == 'TEX_IMAGE']
loaded = [i for i in textures if i and i.size[0] > 0]
report['image_fraction'] = round(len(loaded) / len(textures), 4) if textures else 1.0
report['image_megapixels'] = round(sum(i.size[0] * i.size[1] for i in bpy.data.images if i.size[0] > 0) / 1e6, 2)
# UVs matter where a material samples an image or a UV map; procedural materials need none.
def samples_uv(obj):
    return any(n.type in ('TEX_IMAGE', 'UVMAP') for s in obj.material_slots if s.material and s.material.node_tree
               for n in s.material.node_tree.nodes)
needs_uv = [o for o in shown if samples_uv(o)]
report['uv_required'] = len(needs_uv)
report['uv_fraction'] = round(sum(bool(o.data.uv_layers) for o in needs_uv) / len(needs_uv), 4) if needs_uv else 1.0

# Contact: does each placed object touch the ground under it, neither floating nor buried?
contact = SPEC.get('contact')
if contact:
    # A BVH tree is built in the object's own space, so rays and hits are carried through its matrix.
    trees = [(bpy.data.objects[n].matrix_world, bpy.data.objects[n].matrix_world.inverted(),
              BVHTree.FromObject(bpy.data.objects[n], depsgraph)) for n in contact['surface'] if n in bpy.data.objects]
    groups, local = {}, {}
    for label in contact['groups']:
        collection = bpy.data.collections.get(label)
        members = [o for o in (collection.all_objects if collection else []) if o.type == 'MESH' and not o.hide_render]
        gaps = []
        for obj in members:
            # The lowest vertex is what rests on the ground: the trunk base of a palm, the legs of a bench.
            source = obj.evaluated_get(depsgraph).data if obj.modifiers else obj.data
            key = source.name if not obj.modifiers else None
            if key not in local:
                flat = np.empty(len(source.vertices) * 3, dtype=np.float64)
                source.vertices.foreach_get('co', flat)
                local[key] = flat.reshape(-1, 3)
            points = local[key] if key else np.array([v.co[:] for v in source.vertices])
            matrix = np.array(obj.matrix_world)
            heights = points @ matrix[2, :3] + matrix[2, 3]
            low = matrix @ np.append(points[int(heights.argmin())], 1.0)
            best = None
            for world, inverse, tree in trees:
                origin = inverse @ Vector((low[0], low[1], low[2] + 1000.0))
                direction = (inverse.to_3x3() @ Vector((0, 0, -1))).normalized()
                hit = tree.ray_cast(origin, direction)
                if hit[0] is not None:
                    gap = low[2] - (world @ hit[0]).z
                    best = gap if best is None or abs(gap) < abs(best) else best
            gaps.append(best)
        found = sorted(abs(g) for g in gaps if g is not None)
        touching = sum(1 for g in gaps if g is not None and abs(g) <= contact['tolerance'])
        groups[label] = {'objects': len(members), 'touching': touching,
                         'median_gap': round(found[len(found) // 2], 4) if found else None}
    report['contact'] = {'tolerance': contact['tolerance'], 'groups': groups}

# Water and shore: the terrain must cross the water level, and the water must reach past the terrain.
shore = SPEC.get('shore')
if shore:
    land, water = bpy.data.objects.get(shore['terrain']), bpy.data.objects.get(shore['water'])
    if land and water:
        lz = [c.z for c in corners(land)]
        wz = water.matrix_world.translation.z
        mesh = land.evaluated_get(depsgraph).to_mesh()
        heights = np.array([(land.matrix_world @ v.co).z for v in mesh.vertices])
        land.evaluated_get(depsgraph).to_mesh_clear()
        lx = [c.x for c in corners(land)]; ly = [c.y for c in corners(land)]
        wx = [c.x for c in corners(water)]; wy = [c.y for c in corners(water)]
        report['shore'] = {'water': True, 'spans': bool(heights.min() < wz < heights.max()),
                           'covers': bool(min(wx) <= min(lx) and max(wx) >= max(lx) and min(wy) <= min(ly) and max(wy) >= max(ly)),
                           'land_fraction': round(float((heights > wz).mean()), 4)}
    else:
        report['shore'] = {'water': False, 'spans': False, 'covers': False, 'land_fraction': 0.0}

# Camera coverage: how much of each required group is inside the frame.
camera = scene.camera
visible = {}
for label, rule in SPEC['visible'].items():
    pattern = re.compile(rule['match'])
    members = [o for o in shown if pattern.search(o.name) or any(pattern.search(c.name) for c in o.users_collection)]
    inside = 0
    for obj in members:
        for p in corners(obj):
            view = world_to_camera_view(scene, camera, p) if camera else None
            if view is not None and view.z > 0 and 0 <= view.x <= 1 and 0 <= view.y <= 1:
                inside += 1
                break
    visible[label] = {'objects': len(members), 'visible': inside}
report['camera'] = {'present': camera is not None, 'groups': visible}

# Scale: the extent of named things against what the real world allows.
scale = []
for rule in SPEC.get('scale', []):
    pattern = re.compile(rule['match'])
    members = [o for o in shown if pattern.search(o.name) or any(pattern.search(c.name) for c in o.users_collection)]
    axis = 'xyz'.index(rule['axis'])
    if rule.get('per') == 'object':
        sizes = sorted(max(p[axis] for p in corners(o)) - min(p[axis] for p in corners(o)) for o in members)
        extent = round(sizes[len(sizes) // 2], 3) if sizes else None
    else:
        points = [p for o in members for p in corners(o)]
        extent = round(max(p[axis] for p in points) - min(p[axis] for p in points), 3) if points else None
    scale.append({'match': rule['match'], 'axis': rule['axis'], 'extent': extent})
report['scale'] = scale

# Reproducibility digest: names, rounded transforms and geometry of everything in the scene.
digest = hashlib.sha256()
seen = set()
for obj in sorted(scene.objects, key=lambda o: o.name):
    digest.update(f"{obj.name}|{obj.type}|{[round(v, 3) for v in obj.matrix_world.translation]}|{[round(v, 3) for v in obj.matrix_world.to_scale()]}".encode())
    if obj.type == 'MESH' and obj.data.name not in seen:
        seen.add(obj.data.name)
        flat = np.empty(len(obj.data.vertices) * 3, dtype=np.float32)
        obj.data.vertices.foreach_get('co', flat)
        digest.update(np.round(flat, 3).tobytes())
        digest.update(str(len(obj.data.polygons)).encode())
report['digest'] = digest.hexdigest()[:16]
__result__ = report
"""

EXPOSURE = r"""
import bpy, numpy as np
image = bpy.data.images.load(__PATH__, check_existing=False)
image.colorspace_settings.name = 'Non-Color'
width, height = image.size
pixels = np.empty(width * height * 4, dtype=np.float32)
image.pixels.foreach_get(pixels)
rgb = pixels.reshape(-1, 4)[:, :3]
luma = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
low, high = np.percentile(luma, [1, 99])
report = {
    'display_mean': round(float(luma.mean()), 4),
    'stops': round(float(np.log2(max(high, 1e-3) / max(low, 4e-3))), 3),
    'clipped': round(float((rgb.max(axis=1) >= 0.995).mean()), 4),
    'crushed': round(float((luma <= 0.02).mean()), 4),
    'width': int(width), 'height': int(height),
}
bpy.data.images.remove(image)
__result__ = report
"""


def measure_code(brief: dict) -> str:
    """The measurement script for a brief, with its checks passed as data."""
    spec = {key: brief["criteria"].get(key) for key in ("contact", "shore", "visible", "scale")}
    return MEASURE.replace("__SPEC__", repr(json.dumps(spec)))


def exposure_code(path: str) -> str:
    return EXPOSURE.replace("__PATH__", repr(path))


# --- the objective rubric ----------------------------------------------------------------------------


def _within(value: float | None, low: float, high: float, slack: float) -> float:
    if value is None:
        return 0.0
    distance = max(low - value, value - high, 0.0)
    return max(0.0, 1.0 - distance / slack)


def _range_part(value: float, low: float, high: float) -> float:
    return 1.0 if low <= value <= high else (value / low if value < low else high / value)


def score(brief: dict, metrics: dict) -> dict:
    """Parts in [0, 1] and their weighted total. Parts a brief does not ask for are left out, not given for free."""
    criteria, budgets = brief["criteria"], brief["criteria"]["budgets"]
    parts: dict[str, float] = {}
    triangles = _range_part(metrics["triangles"], *budgets["triangles"]) if metrics["triangles"] else 0.0
    objects = _range_part(metrics["objects"], *budgets["objects"]) if metrics["objects"] else 0.0
    images = (
        1.0
        if metrics["image_megapixels"] <= budgets["max_image_megapixels"]
        else budgets["max_image_megapixels"] / metrics["image_megapixels"]
    )
    parts["budget"] = triangles * objects * images

    groups = metrics.get("contact", {}).get("groups", {})
    placed = sum(group["objects"] for group in groups.values())
    parts["contact"] = sum(group["touching"] for group in groups.values()) / placed if placed else 0.0

    if "shore" in criteria:
        shore = metrics.get("shore") or {}
        low, high = criteria["shore"]["land_fraction"]
        checks = (
            shore.get("water"),
            shore.get("spans"),
            shore.get("covers"),
            low <= shore.get("land_fraction", -1) <= high,
        )
        parts["shore"] = sum(bool(check) for check in checks) / len(checks)

    rules = criteria.get("scale", [])
    if rules:
        found = {(item["match"], item["axis"]): item["extent"] for item in metrics["scale"]}
        parts["scale"] = sum(
            found.get((rule["match"], rule["axis"])) is not None
            and rule["range"][0] <= found[rule["match"], rule["axis"]] <= rule["range"][1]
            for rule in rules
        ) / len(rules)

    parts["materials"] = (
        0.5 * metrics["material_fraction"]
        + 0.25 * min(1.0, metrics["materials"] / budgets["min_materials"])
        + 0.25 * metrics["image_fraction"]
    )
    if metrics["uv_required"]:  # not scored where no material samples an image or a UV map
        parts["uv"] = metrics["uv_fraction"]

    camera = metrics["camera"]
    wanted = criteria["visible"]
    covered = [
        camera["groups"].get(label, {}).get("objects", 0) > 0
        and camera["groups"][label]["visible"] / camera["groups"][label]["objects"] >= rule["min_fraction"]
        for label, rule in wanted.items()
    ]
    parts["camera"] = (sum(covered) / len(covered)) if camera["present"] and covered else 0.0

    exposure = metrics["exposure"]
    limits = criteria["exposure"]
    parts["exposure"] = _within(exposure["display_mean"], *limits["display_mean"], 0.25)
    parts["contrast"] = _within(exposure["stops"], *limits["stops"], 3.0)
    parts["clipping"] = min(
        _within(exposure["clipped"], 0.0, limits["max_clipped"], 0.1),
        _within(exposure["crushed"], 0.0, limits["max_crushed"], 0.2),
    )
    if metrics["reproducible"] is not None:  # a model's run cannot be replayed from a script
        parts["reproducible"] = 1.0 if metrics["reproducible"] else 0.0

    parts = {name: round(max(0.0, min(1.0, value)), 4) for name, value in parts.items()}
    total = sum(WEIGHTS[name] * value for name, value in parts.items()) / sum(WEIGHTS[name] for name in parts) * 100
    return {"total": round(total, 1), "parts": parts}


def check_brief(brief: dict) -> list[str]:
    """Problems in a scene brief that would make a run meaningless."""
    name, problems = brief["id"], []
    criteria = brief.get("criteria", {})
    for key in ("budgets", "visible", "exposure"):
        if key not in criteria:
            problems.append(f"{name}: criteria lack '{key}'")
    for key in ("camera", "render"):
        if key not in brief:
            problems.append(f"{name}: no '{key}'")
    if problems:
        return problems
    if not isinstance(brief.get("revision"), int) or brief["revision"] < 1:
        problems.append(f"{name}: revision must be a positive integer")
    if not {"location", "look_at", "lens"} <= set(brief["camera"]):
        problems.append(f"{name}: the camera needs location, look_at and lens")
    for label, (low, high) in (
        ("triangles", criteria["budgets"]["triangles"]),
        ("objects", criteria["budgets"]["objects"]),
    ):
        if low >= high:
            problems.append(f"{name}: {label} range is empty")
    for rule in criteria.get("scale", []):
        if (
            rule["range"][0] >= rule["range"][1]
            or rule["axis"] not in ("x", "y", "z")
            or rule.get("per") not in ("group", "object")
        ):
            problems.append(f"{name}: scale rule {rule['match']!r} is malformed")
    patterns = [rule["match"] for rule in [*criteria["visible"].values(), *criteria.get("scale", [])]]
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error:
            problems.append(f"{name}: {pattern!r} is not a regular expression")
    if brief["scripted"]:
        for variant in ("baseline", "enhanced"):
            try:
                sequence(brief, variant)
            except (SystemExit, AssertionError):
                problems.append(f"{name}: no valid {variant} sequence")
    return problems


def check_result(brief: dict, result: dict, bench: Path) -> list[str]:
    """Problems in a committed scene result beyond what the schema and the score recomputation catch."""
    problems = []
    if result["variant"] != "model":
        expected = json.loads(json.dumps(manifest(brief, result["variant"])))
        if result.get("manifest") != expected:
            problems.append(
                "its manifest is not what the brief's sequence produces (the sequence or the brief changed)"
            )
    elif result.get("manifest") is not None:
        problems.append("a model run has no scripted manifest")
    wanted = {*result["renders"], *(item["path"] for item in result.get("previews", []))}
    hashes = result.get("render_sha256", {})
    if set(hashes) != wanted:
        problems.append("render_sha256 does not list exactly the renders and previews")
    for path, expected_hash in hashes.items():
        file = bench / path
        if file.is_file() and hashlib.sha256(file.read_bytes()).hexdigest() != expected_hash:
            problems.append(f"{path} is not the render that was measured")
    review = result["visual_review"]
    if review["status"] == "reviewed":
        needed = set(REVIEW_SCALES) - (set() if "shore" in brief["criteria"] else {"vegetation"})
        if set(review.get("scores", {})) != needed:
            problems.append(f"the visual review must score exactly {sorted(needed)}")
        if not review.get("reviewer"):
            problems.append("a reviewed result names its reviewer")
        final = next(
            (path for path in result["renders"] if path.endswith("-final.jpg") or path.endswith("-final.png")), None
        )
        if final is None or review.get("final_sha256") != hashes.get(final):
            problems.append("the visual review is of a different render than the one committed")
    expected_mode = "autonomous" if result["variant"] == "model" else "scripted"
    if result["autonomy"]["mode"] != expected_mode:
        problems.append(f"autonomy.mode must be {expected_mode!r} for a {result['variant']} run")
    return problems


def unreviewed() -> dict:
    """The visual review of a result nobody has looked at. It is never scored with the objective checks."""
    return {"status": "unreviewed"}
