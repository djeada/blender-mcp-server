"""Asset and lighting quality benchmarks.

Briefs live in benchmarks/assets/briefs.json and results in benchmarks/assets/results/. A result holds
measurements taken from the scene after a run (geometry, UVs, materials, rig and game-readiness counts
for assets; subject luminance statistics for lighting) and a score computed from them by the rubric in
docs/benchmarks.md. The score is deterministic: `validate` recomputes it, so CI checks committed results
without Blender or paid model calls.

    python scripts/asset_benchmark.py validate
    python scripts/asset_benchmark.py score benchmarks/assets/results/barrel-enhanced.json
    python scripts/asset_benchmark.py run --briefs barrel,material-chart --live
    python scripts/asset_benchmark.py model --briefs barrel --model qwen3:4b --allow-python --live
    python scripts/asset_benchmark.py run --briefs street-day,street-night-wet,tropical-island --live

`run` replays scripted workflows through the MCP server: `baseline` uses only primitives and basic
tools, as before the recipe catalog; `enhanced` uses recipes, lighting rigs and checks. `model` lets a
local model build the brief and measures what it made. Both need a running Blender with the add-on
(BLENDER_MCP_PORT and BLENDER_MCP_TOKEN_FILE select it) and replace its scene.

The numbers measure what can be measured. They do not judge how an asset looks: the saved renders and
the optional human `review` in each result are for that.

Scene briefs (kind "scene": streets and an island) add staged sequences with previews, a fixed camera, a rebuild to
prove reproducibility and scene-level checks; see scripts/scene_benchmark.py. Their `visual_review` is kept apart
from the objective score and stays `unreviewed` until someone looks.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "benchmarks" / "assets"
BRIEFS = BENCH / "briefs.json"
SCHEMA = BENCH / "result.schema.json"
RESULTS = BENCH / "results"
RENDERS = BENCH / "renders"

ASSET_WEIGHTS = {"budget": 20, "topology": 20, "uv": 15, "materials": 15, "readiness": 20, "rig": 10}
LIGHTING_WEIGHTS = {"exposure": 30, "contrast": 25, "clipping": 25, "separation": 20}


def briefs() -> dict[str, dict]:
    return {brief["id"]: brief for brief in json.loads(BRIEFS.read_text())["briefs"]}


def _scenes():
    """The scene-level parts, imported when needed so asset and lighting runs do not depend on them."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import scene_benchmark

    return scene_benchmark


# --- scoring -------------------------------------------------------------------------------------


def _within(value: float | None, low: float, high: float, slack: float) -> float:
    """1 inside [low, high], falling linearly to 0 at `slack` outside it."""
    if value is None:
        return 0.0
    distance = max(low - value, value - high, 0.0)
    return max(0.0, 1.0 - distance / slack)


def score(brief: dict, metrics: dict) -> dict:
    if brief["kind"] == "scene":
        return _scenes().score(brief, metrics)
    criteria = brief["criteria"]
    if brief["kind"] == "asset":
        low, high = criteria["triangles"]
        triangles = metrics["triangles"]
        budget = 1.0 if low <= triangles <= high else (triangles / low if triangles < low else high / triangles)
        if metrics["objects"] < criteria["min_objects"]:
            budget *= metrics["objects"] / criteria["min_objects"]
        counts = metrics["readiness"]
        judged = counts["pass"] + counts["warn"] + counts["fail"] + counts["exception"]
        readiness = (counts["pass"] + 0.5 * (counts["warn"] + counts["exception"])) / judged if judged else 0.0
        parts = {
            "budget": budget,
            "topology": metrics["closed_fraction"],
            "uv": metrics["uv_fraction"],
            "materials": metrics["material_fraction"] * min(1.0, metrics["materials"] / criteria["min_materials"]),
            "readiness": readiness,
        }
        weights = dict(ASSET_WEIGHTS)
        if criteria["rig"]:
            parts["rig"] = 1.0 if metrics["rigged"] else 0.0
        else:
            weights.pop("rig")
    else:
        ratio = metrics["separation"]
        parts = {
            "exposure": _within(metrics["display_mean"], *criteria["display_mean"], 0.25),
            "contrast": _within(metrics["stops"], *criteria["stops"], 3.0),
            "clipping": _within(metrics["clipped"], 0.0, criteria["max_clipped"], 0.1),
            "separation": 1.0 if ratio is None or not 0.85 <= ratio <= 1.18 else 0.0,
        }
        weights = dict(LIGHTING_WEIGHTS)
    parts = {name: round(max(0.0, min(1.0, value)), 4) for name, value in parts.items()}
    total = sum(weights[name] * parts[name] for name in parts) / sum(weights.values()) * 100
    return {"total": round(total, 1), "parts": parts}


def validate(paths: list[Path] | None = None) -> list[str]:
    """Problems in the briefs and results; an empty list means all is consistent."""
    from jsonschema import Draft202012Validator

    problems = []
    known = briefs()
    if len(known) != len(json.loads(BRIEFS.read_text())["briefs"]):
        problems.append("brief ids are not unique")
    for brief in known.values():
        if brief["kind"] == "asset" and brief["criteria"]["triangles"][0] >= brief["criteria"]["triangles"][1]:
            problems.append(f"{brief['id']}: triangle range is empty")
        if brief["kind"] == "scene":
            problems += _scenes().check_brief(brief)
    validator = Draft202012Validator(json.loads(SCHEMA.read_text()))
    for path in paths if paths is not None else sorted(RESULTS.glob("*.json")):
        result = json.loads(path.read_text())
        shape = [f"{path.name}: {error.message}" for error in validator.iter_errors(result)]
        problems += shape
        brief = known.get(result.get("brief"))
        if brief is None:
            problems.append(f"{path.name}: unknown brief {result.get('brief')!r}")
            continue
        if result.get("kind") != brief["kind"]:
            problems.append(f"{path.name}: kind does not match the brief")
            continue
        try:
            expected = score(brief, result["metrics"])
        except (KeyError, TypeError) as error:
            problems.append(f"{path.name}: metrics do not fit the brief ({error})")
            continue
        if expected != result.get("score"):
            problems.append(f"{path.name}: score {result.get('score')} differs from the rubric's {expected}")
        for render in result.get("renders", []) + [p["path"] for p in result.get("previews", [])]:
            if not (BENCH / render).is_file():
                problems.append(f"{path.name}: missing {render}")
        if brief["kind"] == "scene" and not shape:  # the scene checks read fields the schema guarantees
            problems += [f"{path.name}: {problem}" for problem in _scenes().check_result(brief, result, BENCH)]
    return problems


# --- scripted workflows --------------------------------------------------------------------------


def _ring(radius: float, z: float, points: int = 24) -> list[list[float]]:
    return [
        [
            round(radius * math.cos(2 * math.pi * i / points), 5),
            round(radius * math.sin(2 * math.pi * i / points), 5),
            z,
        ]
        for i in range(points)
    ]


def _barrel_radius(z: float) -> float:
    return 0.36 + 0.07 * math.sin(math.pi * z / 1.1)


def workflow(brief_id: str, variant: str) -> tuple[list[tuple[str, dict]], dict]:
    """Tool calls for a scripted run, and extra arguments for the measurement (readiness exceptions)."""
    brief = briefs().get(brief_id, {})
    if brief.get("kind") == "scene":
        stages = _scenes().sequence(brief, variant)
        return [call for _, calls in stages for call in calls], {
            "stages": [(name, len(calls)) for name, calls in stages]
        }
    if brief_id == "barrel" and variant == "baseline":
        return [
            ("blender_object_create", {"mesh_type": "cylinder", "name": "Barrel", "location": [0, 0, 0.55]}),
            ("blender_object_scale", {"name": "Barrel", "scale": [0.4, 0.4, 0.55]}),
            ("blender_material_create", {"name": "Wood", "color": [0.4, 0.22, 0.1]}),
            ("blender_material_assign", {"object": "Barrel", "material": "Wood"}),
        ], {}
    if brief_id == "barrel":
        heights = [i * 1.1 / 8 for i in range(9)]
        hoop = {"radii": [0.018], "sides": 8, "interpolation": "linear", "samples_per_segment": 1, "closed": True}
        steps = [
            (
                "blender_recipe_run",
                {
                    "recipe": "loft-loops",
                    "arguments": {
                        "name": "Barrel",
                        "loops": [_ring(_barrel_radius(z), round(z, 4)) for z in heights],
                        "points": 24,
                        "smooth": True,
                    },
                },
            ),
        ]
        for name, z in (("Barrel_HoopLow", 0.2), ("Barrel_HoopHigh", 0.9)):
            steps.append(
                (
                    "blender_recipe_run",
                    {
                        "recipe": "sweep-profile",
                        "arguments": {"name": name, "path": _ring(_barrel_radius(z) + 0.012, z, 32), **hoop},
                    },
                )
            )
        for name in ("Barrel", "Barrel_HoopLow", "Barrel_HoopHigh"):
            steps.append(("blender_recipe_run", {"recipe": "uv-unwrap", "arguments": {"object": name}}))
            steps.append(("blender_recipe_run", {"recipe": "mesh-curvature-mask", "arguments": {"object": name}}))
        steps += [
            (
                "blender_recipe_run",
                {
                    "recipe": "layered-material",
                    "arguments": {"name": "BarrelWood", "preset": "wood", "assign_to": "Barrel", "seed": 3},
                },
            ),
            (
                "blender_recipe_run",
                {
                    "recipe": "layered-material",
                    "arguments": {
                        "name": "BarrelIron",
                        "preset": "weathered_metal",
                        "assign_to": "Barrel_HoopLow",
                        "seed": 5,
                    },
                },
            ),
            ("blender_material_assign", {"object": "Barrel_HoopHigh", "material": "BarrelIron"}),
        ]
        reason = "hoops share the barrel's origin so they stay aligned"
        exceptions = [
            {"check": "origin", "object": name, "reason": reason} for name in ("Barrel_HoopLow", "Barrel_HoopHigh")
        ]
        return steps, {"exceptions": exceptions}
    if brief_id == "rigged-humanoid" and variant == "baseline":
        parts = [
            ("Body", "cylinder", [0, 0, 1.15], [0.18, 0.12, 0.3]),
            ("Head", "sphere", [0, 0, 1.62], [0.11, 0.12, 0.13]),
            ("ArmL", "cylinder", [0.3, 0, 1.15], [0.05, 0.05, 0.3]),
            ("ArmR", "cylinder", [-0.3, 0, 1.15], [0.05, 0.05, 0.3]),
            ("LegL", "cylinder", [0.1, 0, 0.42], [0.07, 0.07, 0.42]),
            ("LegR", "cylinder", [-0.1, 0, 0.42], [0.07, 0.07, 0.42]),
        ]
        steps = [("blender_material_create", {"name": "Skin", "color": [0.8, 0.6, 0.5]})]
        for name, mesh, location, scale in parts:
            steps += [
                ("blender_object_create", {"mesh_type": mesh, "name": name, "location": location, "size": 2.0}),
                ("blender_object_scale", {"name": name, "scale": scale}),
                ("blender_material_assign", {"object": name, "material": "Skin"}),
            ]
        return steps, {}
    if brief_id == "rigged-humanoid":
        return [
            (
                "blender_recipe_run",
                {"recipe": "humanoid-base-mesh", "arguments": {"name": "Hero", "preset": "neutral"}},
            ),
            ("blender_recipe_run", {"recipe": "humanoid-rig", "arguments": {"object": "Hero"}}),
            ("blender_recipe_run", {"recipe": "rig-inspect", "arguments": {"object": "Hero"}}),
            (
                "blender_recipe_run",
                {
                    "recipe": "layered-material",
                    "arguments": {"name": "HeroSkin", "preset": "skin", "assign_to": "Hero", "seed": 1},
                },
            ),
        ], {}
    if brief_id in ("material-chart", "reflective-product") and variant == "baseline":
        return [("blender_light_create", {"light_type": "POINT", "name": "Light", "location": [4, -1, 6]})], {}
    if brief_id == "material-chart":
        return [
            ("blender_lighting_rig_apply", {"rig": "studio_softbox", "collection": "Chart"}),
        ], {}
    if brief_id == "reflective-product":
        return [
            (
                "blender_world_set",
                {"mode": "color", "color": [0.02, 0.02, 0.025], "strength": 1.0, "on_conflict": "replace"},
            ),
            ("blender_lighting_rig_apply", {"rig": "studio_softbox", "object": "Bottle"}),
        ], {}
    raise SystemExit(f"No scripted workflow for {brief_id}")


RESET = """
import bpy
for block in list(bpy.data.objects):
    bpy.data.objects.remove(block)
for kind in ('meshes', 'materials', 'lights', 'cameras', 'curves', 'armatures', 'actions', 'images'):
    for block in list(getattr(bpy.data, kind)):
        getattr(bpy.data, kind).remove(block)
for collection in list(bpy.data.collections):
    bpy.data.collections.remove(collection)
world = bpy.context.scene.world or bpy.data.worlds.new('World')
bpy.context.scene.world = world
world.use_nodes = True
background = next(n for n in world.node_tree.nodes if n.type == 'BACKGROUND')
background.inputs['Color'].default_value = (0.05, 0.05, 0.05, 1)
background.inputs['Strength'].default_value = 1.0
bpy.context.scene.view_settings.exposure = 0.0
__result__ = True
"""

# Fixtures for lighting briefs: the subject exists before the run, as a user's scene would.
FIXTURES = {
    "material-chart": """
import bpy, bmesh
chart = bpy.data.collections.new('Chart')
bpy.context.scene.collection.children.link(chart)
specs = [('White', (0.8, 0.8, 0.8), 0.0, 0.9), ('Black', (0.03, 0.03, 0.03), 0.0, 0.6),
         ('RedPlastic', (0.6, 0.05, 0.04), 0.0, 0.3), ('Gold', (1.0, 0.77, 0.34), 1.0, 0.25),
         ('Chrome', (0.9, 0.9, 0.9), 1.0, 0.05)]
for index, (name, color, metallic, roughness) in enumerate(specs):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=32, v_segments=16, radius=0.4)
    bm.to_mesh(mesh)
    bm.free()
    for polygon in mesh.polygons:
        polygon.use_smooth = True
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    bsdf = material.node_tree.nodes['Principled BSDF']
    bsdf.inputs['Base Color'].default_value = (*color, 1)
    bsdf.inputs['Metallic'].default_value = metallic
    bsdf.inputs['Roughness'].default_value = roughness
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = ((index - 2) * 1.0, 0, 0.4)
    chart.objects.link(obj)
__result__ = True
""",
    "reflective-product": """
import bpy, bmesh
mesh = bpy.data.meshes.new('Bottle')
bm = bmesh.new()
bmesh.ops.create_cone(bm, cap_ends=True, segments=48, radius1=0.3, radius2=0.3, depth=0.9,
                      matrix=__import__('mathutils').Matrix.Translation((0, 0, 0.45)))
bmesh.ops.create_cone(bm, cap_ends=True, segments=48, radius1=0.3, radius2=0.1, depth=0.25,
                      matrix=__import__('mathutils').Matrix.Translation((0, 0, 1.025)))
bmesh.ops.create_cone(bm, cap_ends=True, segments=48, radius1=0.1, radius2=0.1, depth=0.25,
                      matrix=__import__('mathutils').Matrix.Translation((0, 0, 1.275)))
bm.to_mesh(mesh)
bm.free()
for polygon in mesh.polygons:
    polygon.use_smooth = True
material = bpy.data.materials.new('BrushedSteel')
material.use_nodes = True
bsdf = material.node_tree.nodes['Principled BSDF']
bsdf.inputs['Base Color'].default_value = (0.85, 0.86, 0.9, 1)
bsdf.inputs['Metallic'].default_value = 1.0
bsdf.inputs['Roughness'].default_value = 0.15
mesh.materials.append(material)
bottle = bpy.data.objects.new('Bottle', mesh)
bpy.context.scene.collection.objects.link(bottle)
__result__ = True
""",
}

MEASURE = """
import bpy
depsgraph = bpy.context.evaluated_depsgraph_get()
meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH' and not o.name.startswith('mcp-')]
report = {'names': [o.name for o in meshes], 'triangles': 0, 'closed': 0, 'uv': 0, 'with_material': 0,
          'materials': set(), 'rigged': False}
for obj in meshes:
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        report['triangles'] += sum(len(p.vertices) - 2 for p in mesh.polygons)
        counts = {}
        for polygon in mesh.polygons:
            for key in polygon.edge_keys:
                counts[key] = counts.get(key, 0) + 1
        report['closed'] += bool(counts) and all(c == 2 for c in counts.values())
    finally:
        evaluated.to_mesh_clear()
    report['uv'] += bool(obj.data.uv_layers)
    used = [slot.material for slot in obj.material_slots if slot.material]
    report['with_material'] += bool(used)
    report['materials'].update(m.name for m in used)
    report['rigged'] |= any(m.type == 'ARMATURE' and m.object for m in obj.modifiers)
report['materials'] = len(report['materials'])
capture = bpy.data.collections.get('BenchmarkCapture') or bpy.data.collections.new('BenchmarkCapture')
if capture.name not in bpy.context.scene.collection.children:
    bpy.context.scene.collection.children.link(capture)
for obj in meshes:
    if obj.name not in capture.objects:
        capture.objects.link(obj)
report['blender'] = bpy.app.version_string
__result__ = report
"""


async def _tool(session, name: str, arguments: dict) -> dict:
    """Call a tool on an unmeasured session and return its result payload."""
    ok, text = await session.call(name, arguments)
    if not ok:
        raise RuntimeError(f"{name} failed: {text[:400]}")
    data = json.loads(text) if text.strip().startswith("{") else {}
    return data.get("result", data)


async def measure(brief: dict, extra: dict, label: str) -> tuple[dict, list[str], str]:
    import context_benchmark as cb

    renders = []
    scratch = Path(tempfile.mkdtemp(prefix="asset-benchmark-"))
    try:
        async with cb.open_session("full", cb.Metrics("measure", "full")) as session:
            if brief["kind"] == "asset":
                scene = await cb.blender_python(MEASURE)
                total = max(1, len(scene["names"]))
                readiness = {"pass": 0, "warn": 0, "fail": 0, "not_checked": 0, "exception": 0}
                if scene["names"]:
                    outcome = await _tool(
                        session,
                        "blender_recipe_run",
                        {
                            "recipe": "game-readiness",
                            "arguments": {
                                "objects": scene["names"][:32],
                                "profile": brief["criteria"]["profile"],
                                "exceptions": extra.get("exceptions", []),
                            },
                        },
                    )
                    readiness = outcome["counts"]
                metrics = {
                    "objects": len(scene["names"]),
                    "triangles": scene["triangles"],
                    "closed_fraction": round(scene["closed"] / total, 4),
                    "uv_fraction": round(scene["uv"] / total, 4),
                    "material_fraction": round(scene["with_material"] / total, 4),
                    "materials": scene["materials"],
                    "rigged": scene["rigged"],
                    "readiness": readiness,
                }
                capture = {"collection": "BenchmarkCapture", "views": ["front", "three_quarter"], "lighting": "rig"}
                blender = scene["blender"]
            else:
                target = {"material-chart": {"collection": "Chart", "views": ["front"]}}.get(
                    brief["id"], {"object": "Bottle", "views": ["three_quarter"]}
                )
                capture = {**target, "lighting": "scene", "statistics": True}
                blender = await cb.blender_python("__result__ = bpy.app.version_string")
                metrics = {}
            report = await _tool(
                session,
                "blender_view_capture",
                {
                    **capture,
                    "mode": "material",
                    "projection": "perspective",
                    "resolution": 320,
                    "include_images": False,
                    "save_directory": str(scratch),
                },
            )
            for view in report["views"]:
                name = f"{label}-{view['view']}.png"
                RENDERS.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(view["path"], RENDERS / name)
                renders.append(f"renders/{name}")
            if brief["kind"] == "lighting":
                stats = report["views"][0]["statistics"]
                subject, background = stats["subject"], stats["background"]
                ratio = None
                if background.get("display_mean") and subject.get("display_mean") is not None:
                    ratio = round(subject["display_mean"] / background["display_mean"], 4)
                metrics = {
                    "display_mean": subject.get("display_mean"),
                    "stops": subject.get("dynamic_range_stops"),
                    "clipped": subject.get("clipped_fraction"),
                    "separation": ratio,
                    "coverage": stats["subject_coverage"],
                    "hints": stats["hints"],
                }
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return metrics, renders, blender


def _publish(png: Path, name: str) -> str:
    """Copy a render into the repository as a small JPEG (or the PNG when ffmpeg is missing); returns its path."""
    RENDERS.mkdir(parents=True, exist_ok=True)
    if shutil.which("ffmpeg"):
        target = RENDERS / f"{name}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(png), "-q:v", "4", str(target)], check=True)
    else:
        target = RENDERS / f"{name}.png"
        shutil.copyfile(png, target)
    return f"renders/{target.name}"


async def _render(session, brief: dict, path: Path, *, preview: bool, stage: str | None = None) -> None:
    """One still of the fixed camera. The blockout is unlit, so its preview is a flat Workbench render of the form."""
    settings = brief["render"]
    width, height = settings["preview_resolution" if preview else "resolution"]
    arguments = {"output_path": str(path), "resolution_x": width, "resolution_y": height}
    if stage == "blockout":
        arguments["engine"] = "WORKBENCH"
    else:
        arguments |= {
            "engine": settings["engine"],
            "samples": settings["preview_samples" if preview else "samples"],
            "denoise": settings["denoise"],
            "device": settings["device"],
        }
    await _tool(session, "blender_render_still", arguments)


async def _build_scene(cb, brief: dict, variant: str, metrics, scratch: Path, label: str, previews: list | None):
    """Reset, place the fixed camera and run the staged sequence. Previews are taken between stages, unmeasured."""
    scenes = _scenes()
    steps: list[str] = []
    seconds = 0.0
    await cb.blender_python(scenes.RESET)
    async with cb.open_session("full", cb.Metrics("fixture", "full")) as helper:
        await _tool(helper, *scenes.camera_call(brief))
        async with cb.open_session("full", metrics) as session:
            for stage, calls in scenes.sequence(brief, variant):
                started = time.monotonic()
                for name, arguments in calls:
                    ok, text = await session.call(name, arguments)
                    steps.append(name if name != "blender_recipe_run" else f"recipe:{arguments['recipe']}")
                    if not ok:
                        raise RuntimeError(f"{label} {stage}: {name} failed: {text[:400]}")
                seconds += time.monotonic() - started
                if previews is not None:
                    png = scratch / f"{label}-{stage}.png"
                    await _render(helper, brief, png, preview=True, stage=stage)
                    previews.append({"stage": stage, "path": _publish(png, f"{label}-{stage}")})
    return steps, round(seconds, 2)


async def run_scene(brief: dict, variant: str, options) -> dict:
    """A scene brief: build (scripted or by a model), preview each stage, render the fixed camera, measure, rebuild."""
    from importlib.metadata import version

    import context_benchmark as cb

    scenes = _scenes()
    label = f"{brief['id']}-{variant}"
    scratch = Path(tempfile.mkdtemp(prefix="scene-benchmark-"))
    previews: list[dict] = []
    try:
        metrics = cb.Metrics(brief["id"], "full")
        runner, retries, python = "scripted", 0, "recipe-only"
        if variant == "model":
            await cb.blender_python(scenes.RESET)
            where = brief["camera"]
            prompt = (
                f"{brief['prompt']} The render camera will be placed for you after you finish, at "
                f"{where['location']} looking at {where['look_at']}; build for that view."
            )
            task = cb.Task(brief["id"], prompt, (), "__result__ = {'finished': True}")
            started = time.monotonic()
            outcome = await cb.run_model(task, options.profile, options.budget, options)
            seconds = round(time.monotonic() - started, 2)
            metrics.calls, metrics.errors = outcome["calls"], outcome["errors"]
            context_bytes = outcome["context_bytes"]
            retries = outcome.get("repeated_failures", 0)
            steps = [entry.get("tool", "") for entry in outcome["transcript"] if isinstance(entry, dict)][:200]
            runner = f"{options.model} ({outcome['outcome']})"
            python = "python-enabled" if options.allow_python else "recipe-only"
            async with cb.open_session("full", cb.Metrics("fixture", "full")) as helper:
                await _tool(helper, *scenes.camera_call(brief))
            manifest = None
        else:
            steps, seconds = await _build_scene(cb, brief, variant, metrics, scratch, label, previews)
            context_bytes = metrics.context_bytes
            retries = metrics.repeated_failures
            manifest = json.loads(json.dumps(scenes.manifest(brief, variant)))
        geometry = await cb.blender_python(scenes.measure_code(brief))
        final = scratch / f"{label}-final.png"
        started = time.monotonic()
        async with cb.open_session("full", cb.Metrics("render", "full")) as helper:
            await _render(helper, brief, final, preview=False)
        render_seconds = round(time.monotonic() - started, 2)
        exposure = await cb.blender_python(scenes.exposure_code(str(final)))
        blender = await cb.blender_python("__result__ = bpy.app.version_string")
        reproducible = None
        if variant != "model":
            await _build_scene(cb, brief, variant, cb.Metrics(brief["id"], "full"), scratch, label, None)
            again = await cb.blender_python(scenes.measure_code(brief))
            reproducible = again["digest"] == geometry["digest"]
        renders = [_publish(final, f"{label}-final")]
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    measured = {
        **{k: geometry[k] for k in ("objects", "triangles", "materials", "material_fraction", "image_fraction")},
        "image_megapixels": geometry["image_megapixels"],
        "uv_required": geometry["uv_required"],
        "uv_fraction": geometry["uv_fraction"],
        "contact": geometry.get("contact", {"tolerance": 0.0, "groups": {}}),
        "shore": geometry.get("shore"),
        "camera": geometry["camera"],
        "scale": geometry["scale"],
        "exposure": {k: exposure[k] for k in ("display_mean", "stops", "clipped", "crushed")},
        "reproducible": reproducible,
        "digest": geometry["digest"],
    }
    settings = brief["render"]
    result = {
        "brief": brief["id"],
        "variant": variant,
        "kind": "scene",
        "blender": blender,
        "server": version("blender-mcp-server"),
        "runner": runner,
        "autonomy": {"mode": "autonomous" if variant == "model" else "scripted", "python": python},
        "calls": metrics.calls,
        "errors": metrics.errors,
        "retries": retries,
        "context_bytes": context_bytes,
        "runtime_seconds": seconds,
        "steps": steps,
        "manifest": manifest,
        "render_settings": {
            **{k: settings[k] for k in ("engine", "device", "samples", "denoise")},
            "resolution": settings["resolution"],
            "render_seconds": render_seconds,
        },
        "metrics": measured,
        "score": score(brief, measured),
        "renders": renders,
        "previews": previews,
        "render_sha256": {
            path: hashlib.sha256((BENCH / path).read_bytes()).hexdigest()
            for path in [*renders, *(item["path"] for item in previews)]
        },
        "visual_review": scenes.unreviewed(),
    }
    previous = RESULTS / f"{brief['id']}-{variant}.json"
    if previous.is_file():
        old = json.loads(previous.read_text()).get("visual_review", {})
        if old.get("status") == "reviewed" and old.get("final_sha256") == result["render_sha256"][renders[0]]:
            result["visual_review"] = old  # the same picture that was reviewed
    return result


async def run_brief(brief: dict, variant: str, options) -> dict:
    from importlib.metadata import version

    import context_benchmark as cb

    if brief["kind"] == "scene":
        return await run_scene(brief, variant, options)
    await cb.blender_python(RESET)
    if brief["id"] in FIXTURES:
        await cb.blender_python(FIXTURES[brief["id"]])
    metrics = cb.Metrics(brief["id"], "full")
    started = time.monotonic()
    extra: dict = {}
    steps: list[str] = []
    runner = "scripted"
    if variant == "model":
        task = cb.Task(brief["id"], brief["prompt"], (), "__result__ = {'finished': True}")
        outcome = await cb.run_model(task, options.profile, options.budget, options)
        metrics.calls, metrics.errors = outcome["calls"], outcome["errors"]
        context_bytes = outcome["context_bytes"]
        steps = [entry.get("tool", "") for entry in outcome["transcript"] if isinstance(entry, dict)][:200]
        runner = f"{options.model} ({outcome['outcome']})"
    else:
        calls, extra = workflow(brief["id"], variant)
        async with cb.open_session("full", metrics) as session:
            for name, arguments in calls:
                ok, text = await session.call(name, arguments)
                steps.append(name if name != "blender_recipe_run" else f"recipe:{arguments['recipe']}")
                if not ok:
                    raise RuntimeError(f"{brief['id']} {variant}: {name} failed: {text[:400]}")
        context_bytes = metrics.context_bytes
    runtime = round(time.monotonic() - started, 2)
    measured, renders, blender = await measure(brief, extra, f"{brief['id']}-{variant}")
    result = {
        "brief": brief["id"],
        "variant": variant,
        "kind": brief["kind"],
        "blender": blender,
        "server": version("blender-mcp-server"),
        "runner": runner,
        "calls": metrics.calls,
        "errors": metrics.errors,
        "context_bytes": context_bytes,
        "runtime_seconds": runtime,
        "steps": steps,
        "metrics": measured,
        "score": score(brief, measured),
        "renders": renders,
    }
    previous = RESULTS / f"{brief['id']}-{variant}.json"
    if previous.is_file() and "review" in (old := json.loads(previous.read_text())):
        result["review"] = old["review"]  # a human review stays until someone rewrites it
    return result


async def _run(options) -> list[dict]:
    known = briefs()
    chosen = options.briefs.split(",") if options.briefs else [b for b, v in known.items() if v["scripted"]]
    variants = ["model"] if options.mode == "model" else options.variants.split(",")
    results = []
    for brief_id in chosen:
        if brief_id not in known:
            raise SystemExit(f"Unknown brief {brief_id}; choose from {', '.join(known)}")
        for variant in variants:
            result = await run_brief(known[brief_id], variant, options)
            RESULTS.mkdir(parents=True, exist_ok=True)
            (RESULTS / f"{brief_id}-{variant}.json").write_text(json.dumps(result, indent=2) + "\n")
            results.append(result)
            print(
                f"{brief_id:22} {variant:9} score {result['score']['total']:5.1f}  calls {result['calls']:3}  "
                f"context {result['context_bytes']:7} B  {result['score']['parts']}"
            )
    return results


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["validate", "score", "run", "model"])
    parser.add_argument("paths", nargs="*", help="validate or score: result files")
    parser.add_argument("--briefs", help="Comma-separated brief IDs (default: the scripted ones)")
    parser.add_argument("--variants", default="baseline,enhanced")
    parser.add_argument("--live", action="store_true", help="run and model: use the running Blender")
    parser.add_argument("--model", help="model: model name on the local server")
    parser.add_argument("--api", choices=["ollama", "openai"], default="ollama")
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--profile", default="full")
    parser.add_argument("--budget", type=int, default=32768)
    parser.add_argument("--max-turns", type=int, default=40)
    parser.add_argument("--allow-python", action="store_true")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=600)
    options = parser.parse_args(argv)
    if options.mode in ("run", "model") and not options.live:
        parser.error(f"{options.mode} changes the scene of a running Blender; pass --live to confirm")
    if options.mode == "model" and not options.model:
        parser.error("model mode needs --model")
    return options


def main(argv: list[str] | None = None) -> None:
    options = parse_arguments(argv)
    if options.mode == "validate":
        problems = validate([Path(p) for p in options.paths] if options.paths else None)
        for problem in problems:
            print(problem)
        print("ok" if not problems else f"{len(problems)} problem(s)")
        raise SystemExit(1 if problems else 0)
    if options.mode == "score":
        known = briefs()
        for path in options.paths or sorted(RESULTS.glob("*.json")):
            result = json.loads(Path(path).read_text())
            print(f"{Path(path).name:40} {score(known[result['brief']], result['metrics'])}")
        return
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    os.environ.setdefault("BLENDER_MCP_LOG_LEVEL", "WARNING")
    asyncio.run(_run(options))


if __name__ == "__main__":
    main()
