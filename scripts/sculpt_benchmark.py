"""Reproducible organic sculpting benchmark: geometry metrics and multi-view renders from the sculpting recipes.

Runs inside Blender, without the bridge:

    blender -b --factory-startup --python scripts/sculpt_benchmark.py -- \
        [--output results.json] [--render sheet.png]

The metrics measure geometric correctness: the requested forms exist, the surface did not fold or tear, symmetry
and isolation hold, and budgets are respected. They do not judge artistic quality; look at the renders for that.
Exits non-zero when a check fails.
"""

import argparse
import json
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
TILE = 360
VIEWS = ((0.0, "front"), (40.0, "three-quarter"), (90.0, "side"))


def run(recipe_file, **arguments):
    namespace = {"bpy": bpy, "args": arguments, "__result__": None}
    exec(compile((LIBRARY / recipe_file).read_text(encoding="utf-8"), recipe_file, "exec"), namespace)
    result = namespace["__result__"]
    if "recipe_error" in result:
        raise RuntimeError(f"{recipe_file}: {result['recipe_error']}")
    return result


def add(name, mesh, location=(0, 0, 0)):
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)
    for polygon in mesh.polygons:
        polygon.use_smooth = True
    return obj


def ball(name, subdivisions):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=subdivisions, radius=1.0)
    bm.to_mesh(mesh)
    bm.free()
    return add(name, mesh)


def quad_sphere(name, cuts, scale):
    """A subdivided cube blown into an egg: unlike an icosphere, mirror-symmetric across X = 0."""
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=2.0)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=cuts, use_grid_fill=True)
    for vert in bm.verts:
        unit = vert.co.normalized()
        vert.co = Vector((unit.x * scale[0], unit.y * scale[1], unit.z * scale[2]))
    bm.to_mesh(mesh)
    bm.free()
    return add(name, mesh)


def shape(obj):
    """Vertex positions with every sculpt layer applied."""
    if obj.data.shape_keys is None:
        return [v.co.copy() for v in obj.data.vertices]
    mixed = obj.shape_key_add(name="probe", from_mix=True)
    positions = [item.co.copy() for item in mixed.data]
    obj.shape_key_remove(mixed)
    return positions


def volume(obj):
    mesh = obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    for vert, position in zip(bm.verts, shape(obj), strict=True):
        vert.co = position
    result = bm.calc_volume()
    bm.free()
    return result


def head():
    """Refine an egg into brow, eye sockets, nose, lips and jaw using strokes only."""
    obj = quad_sphere("Head", 23, (0.85, 0.9, 1.1))
    refined = run("sculpt_refine.py", object=obj.name, edge_length=0.07, center=[0, -0.85, -0.05], radius=0.95)
    before = shape(obj)
    probe = run(
        "sculpt_analyze.py",
        object=obj.name,
        points=[[0, -0.9, 0.3], [0.3, -0.85, 0.12], [0, -0.9, -0.05], [0, -0.85, -0.4], [0, 0.9, 0]],
    )["probes"]
    brow, eye, nose, mouth, back = (Vector(item["point"]) for item in probe)

    def at(x, z):
        # A point on the front of the egg, so paths can be written in front view.
        depth = max(0.0, 1 - (x / 0.85) ** 2 - (z / 1.1) ** 2)
        return [x, -0.9 * math.sqrt(depth), z]

    strokes = [
        {"layer": "Brow", "path": [at(0.08, 0.3), at(0.3, 0.34), at(0.52, 0.27)], "radius": 0.17, "strength": 0.09},
        {"layer": "Eyes", "path": [at(0.22, 0.14), at(0.36, 0.14)], "radius": 0.17, "strength": -0.09},
        {"layer": "Nose", "path": [at(0, 0.2), at(0, -0.12)], "radius": 0.15, "strength": 0.17, "pressure": [0.2, 1]},
        {
            "layer": "Mouth",
            "brush": "crease",
            "path": [at(0, -0.4), at(0.2, -0.39), at(0.34, -0.43)],
            "radius": 0.1,
            "strength": -0.07,
        },
        {"layer": "Jaw", "path": [at(0.65, -0.35), at(0.4, -0.7), at(0, -0.82)], "radius": 0.22, "strength": 0.06},
    ]
    reports = [run("sculpt_stroke.py", object=obj.name, symmetry="x", **entry) for entry in strokes]
    after = shape(obj)

    def moved(point):
        index = min(range(len(before)), key=lambda i: (before[i] - point).length)
        return round((after[index] - before[index]).dot(before[index].normalized()), 4)

    metrics = {
        "vertices": refined["vertices"],
        "layers": [entry["layer"] for entry in strokes],
        "brow_outward": moved(Vector(at(0.3, 0.34))),
        "eye_outward": moved(eye),
        "nose_outward": moved(nose),
        "mouth_outward": moved(mouth),
        "back_of_head_moved": round(moved(back), 6),
        "symmetry_error": max(report["symmetry_error"] for report in reports),
        "flipped_faces": sum(report["quality"]["flipped_faces"] for report in reports),
        "self_intersections": sum(report["quality"]["self_intersections"] for report in reports),
        "max_edge_stretch": max(report["quality"]["max_edge_stretch"] for report in reports),
    }
    checks = {
        "brow_raised": metrics["brow_outward"] > 0.04,
        "eye_socket_carved": metrics["eye_outward"] < -0.04,
        "nose_raised": metrics["nose_outward"] > 0.08,
        "mouth_creased": metrics["mouth_outward"] < -0.02,
        "back_untouched": abs(metrics["back_of_head_moved"]) < 1e-6,
        "symmetric": metrics["symmetry_error"] < 1e-3,
        "no_folds": metrics["flipped_faces"] == 0 and metrics["self_intersections"] == 0,
        "brow_is_not_noise": brow.z > 0,
    }
    return obj, before, metrics, checks


def horn():
    """Pull a horn out of a ball in steps, refining as it grows."""
    obj = ball("Horn", 4)
    tip = Vector((0, 0, 1.0))
    direction = Vector((0.0, -0.12, 0.2))
    worst = 1.0
    folds = 0
    for step, radius in enumerate((0.55, 0.45, 0.36, 0.28)):
        run("sculpt_refine.py", object=obj.name, edge_length=radius / 5, center=list(tip), radius=radius * 1.2)
        report = run(
            "sculpt_stroke.py",
            object=obj.name,
            brush="grab",
            path=[list(tip)],
            radius=radius,
            direction=list(direction),
            mode="apply",
        )
        tip += direction
        worst = max(worst, report["quality"]["max_edge_stretch"])
        folds += report["quality"]["flipped_faces"] + (report["quality"]["self_intersections"] or 0)
        direction = Vector((0.0, direction.y - 0.03 * (step + 1) / 2, direction.z))
    height = max(v.co.z for v in obj.data.vertices) - 1.0
    metrics = {
        "vertices": len(obj.data.vertices),
        "height_gained": round(height, 4),
        "max_edge_stretch": worst,
        "folds": folds,
    }
    return metrics, {"horn_grown": height > 0.6, "no_folds": folds == 0, "edges_bounded": worst < 3}


def lips():
    """Crease one of two surfaces 0.04 apart: surface distance must leave the other alone."""
    results = {}
    for distance in ("surface", "straight"):
        mesh = bpy.data.meshes.new(distance)
        bm = bmesh.new()
        for height in (0.0, 0.04):
            verts = bmesh.ops.create_grid(bm, x_segments=60, y_segments=60, size=1.0)["verts"]
            bmesh.ops.translate(bm, verts=verts, vec=(0, 0, height))
        bm.to_mesh(mesh)
        bm.free()
        obj = add(f"Lips-{distance}", mesh, location=(10, 0, 0))
        upper = [v.index for v in mesh.vertices if v.co.z > 0.02]
        run(
            "sculpt_stroke.py",
            object=obj.name,
            brush="crease",
            path=[[-0.5, 0, 0], [0.5, 0, 0]],
            radius=0.2,
            strength=-0.01,
            distance=distance,
        )
        after = shape(obj)
        results[f"{distance}_moved_other_vertices"] = sum(1 for i in upper if abs(after[i].z - 0.04) > 1e-6)
    return results, {
        "surface_isolates": results["surface_moved_other_vertices"] == 0,
        "fixture_would_catch_leaks": results["straight_moved_other_vertices"] > 0,
    }


def smoothing():
    """Volume kept by 20 passes of Taubin and of Laplacian smoothing over a whole ball."""
    kept = {}
    for preserve in (False, True):
        obj = ball(f"Smooth-{preserve}", 3)
        obj.location = (20, 0, 0)
        start = volume(obj)
        run(
            "sculpt_stroke.py",
            object=obj.name,
            brush="smooth",
            path=[[0, 0, 1]],
            radius=4.0,
            strength=1.0,
            iterations=20,
            preserve_volume=preserve,
        )
        kept["taubin_volume_kept" if preserve else "laplacian_volume_kept"] = round(volume(obj) / start, 4)
    return kept, {
        "taubin_changes_volume_less": abs(1 - kept["taubin_volume_kept"]) < abs(1 - kept["laplacian_volume_kept"]) / 3
    }


def render_views(obj):
    """Render the object from each view and return the tiles as lists of pixel rows."""
    import numpy

    scene = bpy.context.scene
    for other in scene.objects:
        other.hide_render = other != obj and other.type == "MESH"
    camera = scene.camera
    if camera is None or camera.name != "BenchCamera":
        data = bpy.data.cameras.new("BenchCamera")
        data.type = "ORTHO"
        data.ortho_scale = 2.6
        camera = bpy.data.objects.new("BenchCamera", data)
        scene.collection.objects.link(camera)
        scene.camera = camera
        for existing in [o for o in scene.objects if o.type == "LIGHT"]:
            bpy.data.objects.remove(existing)
        sun = bpy.data.objects.new("BenchSun", bpy.data.lights.new("BenchSun", "SUN"))
        sun.data.energy = 3.0
        sun.rotation_euler = (math.radians(55), 0, math.radians(-30))
        sun.data.angle = math.radians(25)  # soft shadows, so cast shadows are not mistaken for creases
        scene.collection.objects.link(sun)
        world = bpy.data.worlds.new("BenchWorld")
        world.use_nodes = True
        world.node_tree.nodes["Background"].inputs[0].default_value = (0.12, 0.12, 0.12, 1)
        scene.world = world
        clay = bpy.data.materials.new("BenchClay")
        clay.use_nodes = True
        shader = clay.node_tree.nodes["Principled BSDF"]
        shader.inputs["Base Color"].default_value = (0.55, 0.4, 0.33, 1)
        shader.inputs["Roughness"].default_value = 0.65
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = 24
        scene.cycles.seed = 0
        scene.render.resolution_x = scene.render.resolution_y = TILE
        scene.view_settings.view_transform = "Standard"
    obj.data.materials.clear()
    obj.data.materials.append(bpy.data.materials["BenchClay"])
    tiles = []
    target = Path(bpy.app.tempdir) / "tile.png"
    for angle, _label in VIEWS:
        turn = math.radians(angle)
        camera.location = (obj.location.x + 6 * math.sin(turn), obj.location.y - 6 * math.cos(turn), obj.location.z)
        camera.rotation_euler = (math.radians(90), 0, turn)
        scene.render.filepath = str(target)
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(str(target))
        pixels = numpy.empty(TILE * TILE * 4, dtype=numpy.float32)
        image.pixels.foreach_get(pixels)
        bpy.data.images.remove(image)
        tiles.append(pixels.reshape(TILE, TILE, 4))
    return tiles


def save_sheet(rows, path):
    """Rows of tiles, first row on top."""
    import numpy

    sheet = numpy.concatenate([numpy.concatenate(row, axis=1) for row in reversed(rows)], axis=0)
    image = bpy.data.images.new("sheet", width=sheet.shape[1], height=sheet.shape[0], alpha=True)
    image.pixels.foreach_set(sheet.ravel())
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write the metrics as JSON")
    parser.add_argument("--render", type=Path, help="Write a before and after sheet of the head from three views")
    options = parser.parse_args(argv)

    head_object, before, head_metrics, head_checks = head()
    cases = {"head": {"metrics": head_metrics, "checks": head_checks}}
    for name, case in (("horn", horn), ("adjacent_surfaces", lips), ("smoothing", smoothing)):
        metrics, checks = case()
        cases[name] = {"metrics": metrics, "checks": checks}
    report = {
        "blender": bpy.app.version_string,
        "passed": all(all(case["checks"].values()) for case in cases.values()),
        "cases": cases,
    }
    if options.render:
        start = bpy.data.meshes.new("before")
        faces = [list(p.vertices) for p in head_object.data.polygons]
        start.from_pydata([tuple(p) for p in before], [], faces)
        original = add("HeadBefore", start)
        save_sheet([render_views(original), render_views(head_object)], options.render.resolve())
    if options.output:
        options.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("SCULPT_BENCHMARK " + json.dumps(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []))
