"""Make a bounded layer of clouds: a volume in a finite box, or a cheap alpha sheet.

Both modes use one density model: seeded noise cut at a threshold that sets how much of the layer is cloud, a vertical
profile with a flat base and a rounded top, and a fade toward the edge of the box so clouds never end in a straight
cut. The volume is confined to its box, so nothing outside the box is ever absorbed, unlike a world volume.

Args:
    name (str): Object and material name; neither may exist unless on_exists is replace. Default: Clouds
    on_exists (str): error, or replace: remove this recipe's earlier object and material under that name, unedited
        since, and build again. Default: error
    location (list[float]): Middle of the layer at its base: x, y and the altitude of the base. Default: [0, 0, 600]
    size (list[float]): [x, y] of the layer in metres, 100 to 20000 each. Default: [3000, 3000]
    thickness (float): Height of the volume box, 20 to 3000 m; the sheet ignores it. Default: 250
    mode (str): volume (Cycles, lit and shadowed physically) or sheet (one plane; fast, works in EEVEE). Default: volume
    style (str): layer (one noisy slab, the original) or cumulus (volume mode only): separate heaps with flat bases and
        domed, billowing tops, a bluish tint low down and clear sky between them. coverage is the share of heaps that
        exist, feature_size their spacing, thickness the tallest tower. Seen from sea level a layer reads as a slab;
        cumulus reads as clouds. Default: layer
    base_tint (list[float]): Linear RGB of the lower part of cumulus heaps; tops are white. Default: [0.62, 0.7, 0.82]
    camera (str): Camera to check. A small transparent render of the clouds alone (about 160 px wide, a few seconds)
        reports how much of the frame is cloud and whether it reads as heaps, one flat block, a thin band or an
        overcast sheet. Default: none
    coverage (float): Share of the layer that is cloud, 0.02 to 0.98. Default: 0.45
    density (float): Volume extinction in the core, per metre, 0.002 to 1; 0.05 is a dense cumulus. Default: 0.05
    opacity (float): Sheet opacity, 0.05 to 1. Default: 0.9
    feature_size (float): Width of one cloud puff in metres, 20 to 5000. Default: 400
    softness (float): 0 hard edges, 1 wispy. Default: 0.5
    seed (int): Fixes the cloud pattern. Default: 0
    volume_bounces (int): Cycles volume bounces for the scene, 0 to 12. A cloud needs several to light up: with none
        it renders almost black. The scene value is raised to this, never lowered; 0 leaves it alone. Default: 3

Result:
    name, mode, material, bounds (world min and max), size, thickness, coverage, optical_depth (through the core),
    seed, style, volume_bounces (the scene's value now, and whether it was raised), camera_check (with camera: coverage,
    mean_opacity, bounds_in_frame, clouds, rectangularity, reads_as, warnings, seconds), engine_notes and notes.

Volumes cost render time in proportion to their thickness and bounce count (3 bounces about doubles a render),
and get slow quickly for thick layers seen from below: start with a small render. EEVEE renders volumes in a limited way; use sheet mode there, or a
cloudy HDRI for the lightest option (blender_world_set mode environment). This is a stylised cloud, not weather.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import array
import contextlib
import hashlib
import json
import math
import os
import shutil
import tempfile
import time

import bpy

OWNER = "mcp_recipe"  # custom property on what a recipe makes: {recipe, run, sig}
UNSTABLE = {"location", "width", "height", "dimensions", "select", "hide", "show_options", "show_preview"}
UNSTABLE |= {"show_texture", "width_hidden", "show_expanded", "is_active", "is_override_data", "color_ramp"}


def run_hash(params):
    """Same arguments, same hash. on_exists says what to do with old output; it is not part of what is built."""
    spec = {key: value for key, value in params.items() if key != "on_exists"}
    return hashlib.sha1(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:12]


def read_on_exists(params, allowed=("error", "replace")):
    mode = params.get("on_exists", "error")
    if mode not in allowed:
        raise ValueError(f"on_exists must be one of {', '.join(allowed)}")
    return mode


def plain(value):
    if isinstance(value, float):
        return round(value, 5)
    if isinstance(value, (bool, int, str)):
        return value
    try:
        items = [plain(entry) for entry in value]
    except TypeError:
        return str(value)
    return sorted(items, key=str) if isinstance(value, set) else items


def settings_of(struct):
    """The plain settings of a modifier or node: numbers, flags, names and vectors, not links to other data."""
    return [
        (prop.identifier, plain(getattr(struct, prop.identifier)))
        for prop in struct.bl_rna.properties
        if prop.identifier != "rna_type"
        and prop.identifier not in UNSTABLE
        and prop.type not in ("POINTER", "COLLECTION")
    ]


def edit_signature(item):
    """A fingerprint of what a recipe made, so that a later edit is noticed: a mesh's shape and modifiers, or a
    material's nodes, settings and links. Where an object stands is not an edit."""
    digest = hashlib.sha1()
    if isinstance(item, bpy.types.Object) and item.type == "MESH":
        points = array.array("f", bytes(12 * len(item.data.vertices)))
        item.data.vertices.foreach_get("co", points)
        digest.update(points.tobytes())
        digest.update(str(len(item.data.polygons)).encode())
        for modifier in item.modifiers:
            digest.update(repr(settings_of(modifier)).encode())
    elif isinstance(item, bpy.types.Material) and item.node_tree is not None:
        tree = item.node_tree
        for node in sorted(tree.nodes, key=lambda entry: entry.name):
            digest.update(repr(settings_of(node)).encode())
            for socket in node.inputs:
                if hasattr(socket, "default_value") and not socket.is_linked:
                    digest.update(repr(plain(socket.default_value)).encode())
            ramp = getattr(node, "color_ramp", None)
            if ramp is not None:
                digest.update(repr([(plain(e.position), plain(e.color)) for e in ramp.elements]).encode())
        links = [
            (k.from_node.name, k.from_socket.identifier, k.to_node.name, k.to_socket.identifier) for k in tree.links
        ]
        digest.update(repr(sorted(links)).encode())
    return digest.hexdigest()[:12]


def mark_owned(item, recipe, params):
    item[OWNER] = {"recipe": recipe, "run": run_hash(params), "sig": edit_signature(item)}


def earlier_output(recipe, found):
    """Check that what holds the requested names is this recipe's own output and has not been edited since.

    `found` lists (kind, datablock) pairs, kind being object, material or collection. Raises, changing nothing,
    when one is someone else's or has been changed."""
    for kind, item in found:
        record = item.get(OWNER)
        if record is None or record.get("recipe") != recipe:
            raise ValueError(
                f"The {kind} '{item.name}' was not made by {recipe}, so on_exists replace leaves it alone; "
                "delete it yourself or choose another name"
            )
        if kind != "collection" and record.get("sig") != edit_signature(item):
            raise ValueError(
                f"The {kind} '{item.name}' was edited after {recipe} made it, so on_exists replace keeps it; "
                "delete it yourself or choose another name"
            )
    return found


def drop_object(obj):
    data = obj.data
    bpy.data.objects.remove(obj)
    if isinstance(data, bpy.types.Mesh) and data.users == 0:
        bpy.data.meshes.remove(data)


def remove_earlier(found):
    """Delete output that earlier_output approved. A collection loses only the objects its recipe placed (they carry
    mcp_run) and stays, to be built into again, when someone put something else in it.

    Returns what was removed, what was kept, and the collections to reuse by name."""
    removed, kept, reuse = [], [], {}
    for kind, item in found:
        if kind == "collection":
            made = [obj for obj in item.objects if obj.get("mcp_run") is not None or obj.get(OWNER) is not None]
            for obj in made:
                drop_object(obj)
            removed.append(f"{len(made)} objects of collection '{item.name}'")
            if item.objects or item.children:
                kept.append(f"collection '{item.name}': it also holds {len(item.objects)} item(s) added later")
                reuse[item.name] = item
            else:
                bpy.data.collections.remove(item)
            continue
        removed.append(f"{kind} '{item.name}'")
        if kind == "object":
            drop_object(item)
        else:
            bpy.data.materials.remove(item)
    return removed, kept, reuse


def replaced_report(outcome):
    removed, kept, _ = outcome
    return {"replaced": {"removed": removed, "kept": kept}} if removed or kept else {}


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def numbers(value, label, count, low, high):
    if not isinstance(value, (list, tuple)) or len(value) != count:
        raise ValueError(f"{label} must be {count} numbers")
    return [number(item, label, low, high) for item in value]


class Graph:
    def __init__(self, material):
        self.tree = material.node_tree
        self.tree.nodes.clear()
        self.nodes, self.links = self.tree.nodes, self.tree.links
        self.count = 0
        self.position = self.node("ShaderNodeTexCoord").outputs["Object"]

    def node(self, kind, **settings):
        made = self.nodes.new(kind)
        made.location = (-1400 + (self.count % 8) * 200, -(self.count // 8) * 260)
        self.count += 1
        for key, value in settings.items():
            setattr(made, key, value)
        return made

    def put(self, node, name, value):
        if isinstance(value, (int, float, tuple)):
            node.inputs[name].default_value = value
        else:
            self.links.new(value, node.inputs[name])

    def math(self, operation, a, b=None, c=None, clamp=False):
        made = self.node("ShaderNodeMath", operation=operation, use_clamp=clamp)
        for index, value in enumerate((a, b, c)):
            if value is None:
                continue
            if isinstance(value, (int, float)):
                made.inputs[index].default_value = value
            else:
                self.links.new(value, made.inputs[index])
        return made.outputs["Value"]

    def remap(self, value, low, high, to_low=0.0, to_high=1.0):
        made = self.node("ShaderNodeMapRange", clamp=True, interpolation_type="SMOOTHSTEP")
        for key, item in (("From Min", low), ("From Max", high), ("To Min", to_low), ("To Max", to_high)):
            made.inputs[key].default_value = item
        self.put(made, "Value", value)
        return made.outputs["Result"]

    def noise(self, feature, seed, detail=5.0, salt=0.0):
        mapping = self.node("ShaderNodeMapping")
        mapping.inputs["Location"].default_value = (seed * 37.17 + salt, seed * 61.39 + salt * 1.7, seed * 13.73)
        mapping.inputs["Scale"].default_value = [1.0 / feature] * 3
        self.links.new(self.position, mapping.inputs["Vector"])
        made = self.node("ShaderNodeTexNoise", noise_dimensions="3D")
        made.inputs["Detail"].default_value = detail
        made.inputs["Roughness"].default_value = 0.55
        self.links.new(mapping.outputs["Vector"], made.inputs["Vector"])
        return made.outputs["Fac"]

    def axis(self, name):
        split = self.node("ShaderNodeSeparateXYZ")
        self.links.new(self.position, split.inputs["Vector"])
        return split.outputs[name]


def cloud_mask(graph, size, thickness, coverage, softness, feature, seed, flat):
    """Density from 0 to 1: noise above a threshold, a flat base and round top, and a fade at the box edge."""
    threshold = 0.5 + 0.28 * (0.5 - coverage)
    width = 0.02 + 0.09 * softness
    body = graph.remap(graph.noise(feature, seed), threshold - width, threshold + width)
    erosion = graph.math("MULTIPLY_ADD", graph.noise(feature / 5.0, seed, 4.0, 11.0), 0.8, 0.6)
    mask = graph.math("MULTIPLY", body, erosion)
    if not flat:
        height = graph.math("DIVIDE", graph.axis("Z"), thickness)
        base = graph.remap(height, 0.0, 0.22)
        top = graph.remap(height, 0.5, 1.0, 1.0, 0.0)
        mask = graph.math("MULTIPLY", mask, graph.math("MULTIPLY", base, top))
    across = graph.math("DIVIDE", graph.math("ABSOLUTE", graph.axis("X")), size[0] / 2)
    along = graph.math("DIVIDE", graph.math("ABSOLUTE", graph.axis("Y")), size[1] / 2)
    edge = graph.remap(graph.math("MAXIMUM", across, along), 0.55, 1.0, 1.0, 0.0)
    return graph.math("MULTIPLY", mask, edge, clamp=True)


def volume_material(name, size, thickness, coverage, density, softness, feature, seed):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    graph = Graph(material)
    mask = cloud_mask(graph, size, thickness, coverage, softness, feature, seed, flat=False)
    scatter = graph.node("ShaderNodeVolumePrincipled")
    scatter.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    scatter.inputs["Anisotropy"].default_value = 0.3
    graph.put(scatter, "Density", graph.math("MULTIPLY", mask, density))
    output = graph.node("ShaderNodeOutputMaterial")
    graph.links.new(scatter.outputs["Volume"], output.inputs["Volume"])
    return material


def cumulus_material(name, size, thickness, coverage, density, softness, feature, seed, tint):
    """Heaps from a Voronoi pattern: each cell is one cloud, present if its random value is high enough, with a flat
    base at the bottom of the box, a dome of its own height and noise on the dome so the top billows."""
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    graph = Graph(material)
    mapping = graph.node("ShaderNodeMapping")
    mapping.inputs["Location"].default_value = (seed * 37.17, seed * 61.39, 0.0)
    mapping.inputs["Scale"].default_value = [1.0 / feature] * 3
    graph.links.new(graph.position, mapping.inputs["Vector"])
    # Two views of the same cells: a random value for each (does it exist, how tall), its distance from the centre (a
    # round dome) and its distance to the border (the dome fades out there, so heaps never end in a cliff).
    cells, borders = (
        graph.node("ShaderNodeTexVoronoi", voronoi_dimensions="2D", feature=kind) for kind in ("F1", "DISTANCE_TO_EDGE")
    )
    for node in (cells, borders):
        graph.links.new(mapping.outputs["Vector"], node.inputs["Vector"])
        node.inputs["Randomness"].default_value = 0.85
    split = graph.node("ShaderNodeSeparateColor")
    graph.links.new(cells.outputs["Color"], split.inputs["Color"])
    present = graph.remap(split.outputs["Red"], 0.97 - coverage - 0.03, 0.97 - coverage + 0.03)
    reach = graph.math("DIVIDE", cells.outputs["Distance"], 0.6)  # round about the cell's centre
    dome = graph.math(
        "POWER", graph.math("SUBTRACT", 1.0, graph.math("MULTIPLY", reach, reach), clamp=True), 0.35
    )  # plump
    rise = graph.math("MULTIPLY", dome, graph.remap(borders.outputs["Distance"], 0.0, 0.12))
    tower = graph.math("MULTIPLY_ADD", split.outputs["Green"], 0.45, 0.55)
    peak = graph.math("MULTIPLY", rise, graph.math("MULTIPLY", tower, thickness))
    billow = graph.math(
        "MULTIPLY",
        graph.math("SUBTRACT", graph.noise(feature / 2.5, seed, 4.0, 3.0), 0.5),
        graph.math("MULTIPLY", rise, thickness * (0.12 + 0.3 * softness)),
    )
    reach_up = graph.math("SUBTRACT", graph.math("ADD", peak, billow), graph.axis("Z"))
    edge_width = thickness * (0.03 + 0.1 * softness)
    inside = graph.remap(reach_up, -edge_width, edge_width)
    base = graph.remap(graph.axis("Z"), 0.0, thickness * 0.04)
    across = graph.math("DIVIDE", graph.math("ABSOLUTE", graph.axis("X")), size[0] / 2)
    along = graph.math("DIVIDE", graph.math("ABSOLUTE", graph.axis("Y")), size[1] / 2)
    fade = graph.remap(graph.math("MAXIMUM", across, along), 0.55, 1.0, 1.0, 0.0)
    mask = graph.math(
        "MULTIPLY", graph.math("MULTIPLY", inside, present), graph.math("MULTIPLY", base, fade), clamp=True
    )
    scatter = graph.node("ShaderNodeVolumePrincipled")
    scatter.inputs["Anisotropy"].default_value = 0.3
    height = graph.remap(graph.axis("Z"), 0.0, thickness * 0.55)
    colour = graph.node("ShaderNodeMix", data_type="RGBA", blend_type="MIX")
    colour.inputs[6].default_value = (*tint, 1.0)  # the base
    colour.inputs[7].default_value = (1.0, 1.0, 1.0, 1.0)  # the sunlit top
    graph.links.new(height, colour.inputs[0])
    graph.links.new(colour.outputs[2], scatter.inputs["Color"])
    graph.put(scatter, "Density", graph.math("MULTIPLY", mask, density))
    output = graph.node("ShaderNodeOutputMaterial")
    graph.links.new(scatter.outputs["Volume"], output.inputs["Volume"])
    return material


def sheet_material(name, size, coverage, opacity, softness, feature, seed):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    for setting in ("blend_method", "shadow_method"):
        with contextlib.suppress(AttributeError, TypeError):  # Blender 4.2 and later dither alpha without a setting
            setattr(material, setting, "HASHED")
    graph = Graph(material)
    mask = cloud_mask(graph, size, 1.0, coverage, softness, feature, seed, flat=True)
    shade = graph.remap(graph.noise(feature / 3.0, seed, 3.0, 5.0), 0.3, 0.7, 0.72, 1.0)
    light = graph.node("ShaderNodeBsdfDiffuse")
    through = graph.node("ShaderNodeBsdfTranslucent")  # lit from the far side too, as a thin cloud is from below
    tinted = graph.node("ShaderNodeMix", data_type="RGBA", blend_type="MULTIPLY")
    tinted.inputs[0].default_value = 1.0
    tinted.inputs[6].default_value = (1.0, 1.0, 1.0, 1.0)
    graph.links.new(shade, tinted.inputs[7])
    graph.links.new(tinted.outputs[2], light.inputs["Color"])
    graph.links.new(tinted.outputs[2], through.inputs["Color"])
    both = graph.node("ShaderNodeMixShader")
    both.inputs[0].default_value = 0.5
    graph.links.new(light.outputs["BSDF"], both.inputs[1])
    graph.links.new(through.outputs["BSDF"], both.inputs[2])
    transparent = graph.node("ShaderNodeBsdfTransparent")
    blend = graph.node("ShaderNodeMixShader")
    graph.links.new(graph.math("MULTIPLY", mask, opacity, clamp=True), blend.inputs[0])
    graph.links.new(transparent.outputs["BSDF"], blend.inputs[1])
    graph.links.new(both.outputs["Shader"], blend.inputs[2])
    output = graph.node("ShaderNodeOutputMaterial")
    graph.links.new(blend.outputs["Shader"], output.inputs["Surface"])
    return material


CHECK_WIDTH = 160  # pixels across the check render; the check needs shape, not detail
STRAIGHT_SKYLINE = (
    0.045  # a top edge this smooth, against the band it bounds, is a slab (layers 0.02-0.04, heaps 0.05-0.1)
)


def components(mask):
    """Sizes and bounding boxes of the connected clouds in a boolean grid (4-connected)."""
    height, width = len(mask), len(mask[0])
    seen = [[False] * width for _ in range(height)]
    found = []
    for y in range(height):
        for x in range(width):
            if not mask[y][x] or seen[y][x]:
                continue
            seen[y][x] = True
            stack, area = [(y, x)], 0
            low, high = [y, x], [y, x]
            while stack:
                cy, cx = stack.pop()
                area += 1
                low = [min(low[0], cy), min(low[1], cx)]
                high = [max(high[0], cy), max(high[1], cx)]
                for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                    if 0 <= ny < height and 0 <= nx < width and mask[ny][nx] and not seen[ny][nx]:
                        seen[ny][nx] = True
                        stack.append((ny, nx))
            found.append({"area": area, "box": (low[0], low[1], high[0], high[1])})
    return found


def read_alpha(path):
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = int(image.size[0]), int(image.size[1])
        values = array.array("f", bytes(16 * width * height))
        image.pixels.foreach_get(values)
        alpha = values[3::4]
        return [[alpha[(height - 1 - y) * width + x] for x in range(width)] for y in range(height)]  # top row first
    finally:
        bpy.data.images.remove(image)


def judge(alpha, farthest, clip_end):
    """Turn a grid of cloud opacity (top row first) into numbers and a plain reading of the shape."""
    height, width = len(alpha), len(alpha[0])
    total = width * height
    mean = sum(map(sum, alpha)) / total
    cloudy = [[value > 0.5 for value in row] for row in alpha]
    covered = sum(map(sum, cloudy)) / total
    big = [c for c in components([[value > 0.3 for value in row] for row in alpha]) if c["area"] >= 0.004 * total]
    report = {"coverage": round(covered, 3), "mean_opacity": round(mean, 3), "clouds": len(big)}
    warnings = []
    if clip_end < farthest:
        warnings.append(
            f"The camera's clip end ({clip_end:g} m) is shorter than the distance to the far side of the clouds "
            f"({farthest:.0f} m), so they are cut off; raise it"
        )
    if covered < 0.005:
        report.update(reads_as="none", bounds_in_frame=None, rectangularity=None)
        warnings.append("No cloud shows from this camera: the clouds are outside the view or beyond the clip end")
        return report, warnings
    rows = [y for y in range(height) if any(cloudy[y])]
    columns = [x for x in range(width) if any(cloudy[y][x] for y in range(height))]
    box = [columns[0] / width, rows[0] / height, (columns[-1] + 1) / width, (rows[-1] + 1) / height]
    report["bounds_in_frame"] = [round(value, 3) for value in box]
    largest = max(big, key=lambda c: c["area"]) if big else None
    boxed = (largest["box"][2] - largest["box"][0] + 1) * (largest["box"][3] - largest["box"][1] + 1) if largest else 1
    rectangularity = largest["area"] / boxed if largest else 0.0
    report["rectangularity"] = round(rectangularity, 3)
    span_x, span_y = box[2] - box[0], box[3] - box[1]
    # How ragged the top edge is, against the height of the cloud band: a slab has a straight one, heaps do not.
    tops = [next(y for y in range(height) if cloudy[y][x]) for x in columns]
    mean_top = sum(tops) / len(tops)
    deviation = (sum((top - mean_top) ** 2 for top in tops) / len(tops)) ** 0.5
    skyline = deviation / max(1.0, (rows[-1] - rows[0] + 1))
    report["skyline_roughness"] = round(skyline, 3)
    if covered > 0.85:
        report["reads_as"] = "overcast sheet"
        warnings.append("Cloud fills the frame like an overcast sheet; lower coverage, or aim the camera lower")
    elif rows[0] == 0 and span_y < 0.9:
        # The frame's own edge is a straight line, so the top edge says nothing about the clouds.
        report["reads_as"] = "cut off at the top"
        warnings.append(
            "The clouds run off the top of the frame, so their shape cannot be judged; tilt the camera up or move it "
            "back until the tops of the heaps show"
        )
    elif span_x > 0.8 and span_y < 0.08:
        report["reads_as"] = "thin band"
        warnings.append(
            "The clouds are a thin band across the frame, a layer seen edge-on from far away; bring the layer "
            "closer, raise it, or use style cumulus so heaps show their height"
        )
    elif len(big) <= 1 and rectangularity > 0.8 and skyline < STRAIGHT_SKYLINE and span_x * span_y > 0.1:
        report["reads_as"] = "flat block"
        warnings.append(
            "The cloud is one block with straight edges, which reads as a flat slab; use style cumulus, a larger "
            "feature_size relative to size, or a lower coverage so it breaks into heaps"
        )
    else:
        wide = span_x >= 0.4  # one compact cloud has a ragged top edge too; heaps are several, spread across the frame
        report["reads_as"] = "heaps" if len(big) >= 2 or (skyline >= STRAIGHT_SKYLINE and wide) else "one cloud"
    return report, warnings


def check_camera(camera, obj, horizon_scene):
    """Render the cloud object alone, transparent, from the camera, and describe what the frame holds."""
    temp = bpy.data.scenes.new("mcp_cloud_check")
    folder = tempfile.mkdtemp(prefix="mcp-clouds-")
    try:
        temp.render.engine = "CYCLES"
        temp.cycles.samples = 8
        temp.cycles.use_denoising = False
        temp.cycles.volume_bounces = 0  # opacity does not depend on scattering
        temp.cycles.device = "CPU"
        shape = horizon_scene.render.resolution_y / horizon_scene.render.resolution_x
        temp.render.resolution_x, temp.render.resolution_y = CHECK_WIDTH, max(8, round(CHECK_WIDTH * shape))
        temp.render.resolution_percentage = 100
        temp.render.film_transparent = True
        temp.render.image_settings.file_format = "PNG"
        temp.render.image_settings.color_mode = "RGBA"
        temp.render.image_settings.color_depth = "8"
        temp.world = None
        temp.collection.objects.link(obj)
        temp.collection.objects.link(camera)
        temp.camera = camera
        temp.frame_current = horizon_scene.frame_current
        temp.render.filepath = os.path.join(folder, "check.png")
        began = time.perf_counter()
        if "CANCELLED" in bpy.ops.render.render(write_still=True, scene=temp.name):
            raise RuntimeError("Blender cancelled the check render")
        seconds = time.perf_counter() - began
        corners = [obj.matrix_world @ mathutils_vector(corner) for corner in obj.bound_box]
        farthest = max((corner - camera.matrix_world.translation).length for corner in corners)
        report, warnings = judge(read_alpha(temp.render.filepath), farthest, camera.data.clip_end)
        return {
            "camera": camera.name,
            "resolution": [temp.render.resolution_x, temp.render.resolution_y],
            **report,
            "seconds": round(seconds, 2),
            "warnings": warnings,
        }
    finally:
        bpy.data.scenes.remove(temp)
        shutil.rmtree(folder, ignore_errors=True)


def mathutils_vector(values):
    import mathutils

    return mathutils.Vector(values)


def clouds(params):
    name = params.get("name") or "Clouds"
    mode_on_exists = read_on_exists(params)
    taken = [("object", bpy.data.objects[name])] if name in bpy.data.objects else []
    taken += [("material", bpy.data.materials[name])] if name in bpy.data.materials else []
    if taken and mode_on_exists == "error":
        raise ValueError(
            f"An object or material named '{name}' already exists; choose another name, delete it or pass "
            "on_exists replace"
        )
    earlier = earlier_output("cloud-layer", taken)
    mode = params.get("mode", "volume")
    if mode not in ("volume", "sheet"):
        raise ValueError("mode must be volume or sheet")
    style = params.get("style", "layer")
    if style not in ("layer", "cumulus"):
        raise ValueError("style must be layer or cumulus")
    if style == "cumulus" and mode != "volume":
        raise ValueError("style cumulus needs mode volume")
    tint = numbers(params.get("base_tint", [0.62, 0.7, 0.82]), "base_tint", 3, 0, 1)
    checked = None
    if params.get("camera") is not None:
        checked = bpy.data.objects.get(params["camera"])
        if checked is None or checked.type != "CAMERA":
            raise ValueError(f"No camera named '{params['camera']}'")
    location = numbers(params.get("location", [0, 0, 600]), "location", 3, -1e6, 1e6)
    size = numbers(params.get("size", [3000, 3000]), "size", 2, 100, 20000)
    thickness = number(params.get("thickness", 250), "thickness", 20, 3000)
    coverage = number(params.get("coverage", 0.45), "coverage", 0.02, 0.98)
    density = number(params.get("density", 0.05), "density", 0.002, 1)
    opacity = number(params.get("opacity", 0.9), "opacity", 0.05, 1)
    feature = number(params.get("feature_size", 400), "feature_size", 20, 5000)
    softness = number(params.get("softness", 0.5), "softness", 0, 1)
    seed = number(params.get("seed", 0), "seed", -1_000_000, 1_000_000)
    bounces = number(params.get("volume_bounces", 3), "volume_bounces", 0, 12)
    if seed != int(seed) or bounces != int(bounces):
        raise ValueError("seed and volume_bounces must be whole numbers")
    seed, bounces = int(seed), int(bounces)

    height = thickness if mode == "volume" else 0.0
    half = (size[0] / 2, size[1] / 2)
    replaced = remove_earlier(earlier)
    mesh = bpy.data.meshes.new(name)
    if mode == "volume":
        vertices = [(x, y, z) for x in (-half[0], half[0]) for y in (-half[1], half[1]) for z in (0.0, height)]
        faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        if style == "cumulus":
            material = cumulus_material(name, size, thickness, coverage, density, softness, feature, seed, tint)
        else:
            material = volume_material(name, size, thickness, coverage, density, softness, feature, seed)
    else:
        vertices = [
            (-half[0], -half[1], 0.0),
            (half[0], -half[1], 0.0),
            (half[0], half[1], 0.0),
            (-half[0], half[1], 0.0),
        ]
        faces = [(0, 1, 2, 3)]
        material = sheet_material(name, size, coverage, opacity, softness, feature, seed)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    try:
        bpy.context.scene.collection.objects.link(obj)
        obj.location = location
        if mode == "volume":
            obj.display_type = "BOUNDS"  # a box in the viewport; the volume still renders
        obj["mcp_clouds"] = {"mode": mode, "style": style, "coverage": coverage, "seed": seed}
        mark_owned(obj, "cloud-layer", params)
        mark_owned(material, "cloud-layer", params)
        bpy.context.view_layer.update()
        cycles = getattr(bpy.context.scene, "cycles", None)
        before = getattr(cycles, "volume_bounces", None)
        raised = mode == "volume" and before is not None and 0 < bounces > before
        if raised:
            cycles.volume_bounces = bounces
    except Exception:
        bpy.data.objects.remove(obj)
        bpy.data.meshes.remove(mesh)
        bpy.data.materials.remove(material)
        raise
    low = [location[0] - half[0], location[1] - half[1], location[2]]
    high = [location[0] + half[0], location[1] + half[1], location[2] + height]
    camera_check = None
    if checked is not None:
        try:
            camera_check = check_camera(checked, obj, bpy.context.scene)
        except RuntimeError as error:  # the clouds are made; only the check failed
            camera_check = {"camera": checked.name, "error": str(error)}
    return {
        "name": obj.name,
        "mode": mode,
        "material": material.name,
        "bounds": {"min": low, "max": high},
        "size": size,
        "thickness": height,
        "coverage": coverage,
        "optical_depth": round(density * thickness * 0.5, 3) if mode == "volume" else None,
        "seed": seed,
        "style": style,
        "volume_bounces": {"now": before if not raised else bounces, "raised": raised},
        **({"camera_check": camera_check} if camera_check is not None else {}),
        **replaced_report(replaced),
        "engine_notes": [
            "Volume mode needs Cycles; in EEVEE use sheet mode or a cloudy HDRI",
            "Cycles renders a volume slowly when it is thick and seen from below: test with a small render",
        ],
        "notes": [
            "The volume stops at its box, so it never absorbs light elsewhere in the scene",
            "Place the layer above the camera and the tallest object; set the camera's clip end to reach it",
        ],
    }


try:
    __result__ = clouds(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
