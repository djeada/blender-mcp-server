"""Make rock variants for scattering: rounded boulders, fractured stone or layered outcrops with a shared material.

Each variant is its own mesh with the origin at the middle of its flat base (Z = 0 is the ground), so
scatter-on-surface can plant it directly. The same seed always builds the same rocks.

Args:
    name (str): Collection name and object prefix; neither may exist unless on_exists is replace. Default: Rock
    on_exists (str): error, or replace: remove the rocks this recipe made under that name and build again. Things
        added to the collection since stay. Default: error
    location (list[float]): Where the first rock stands. Default: [0, 0, 0]
    variants (int): Different rocks, 1 to 12, placed in a row along X. Default: 4
    style (str): boulder (rounded, weathered), angular (fractured planes) or layered (strata, as in sandstone and
        limestone). Default: boulder
    size (float): Longest dimension of a typical rock in metres, 0.05 to 50. Default: 1
    flatness (float): 0 gives tall, 1 flat rocks. Default: 0.4
    lod (str): hero (about 5000 triangles each), mid (1300) or distant (320). Default: mid
    max_triangles (int): Refuse a rock that would have more triangles than this. Default: per lod
    seed (int): Default: 0

Result:
    collection, variants (each name, triangles, dimensions, bounds), triangles, material, lod, style, pivot, seed and
    notes.

Rocks are carved from a subdivided sphere: a low-frequency noise gives the overall shape, planes or strata give the
geology, and two finer noise scales give surface detail. The longest side of each rock is 0.7 to 1.3 times `size`. The
material is procedural and needs no UVs; it uses object coordinates, so it scales with each copy. Real scanned rocks
are better for close foreground shots: import them with blender_import_file and scatter those instead.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import array
import hashlib
import json
import math
import random

import bmesh
import bpy
from mathutils import Matrix, Vector, noise

# bmesh counts the base icosahedron as subdivision 1, so a level has 20 * 4 ** (level - 1) triangles.
LODS = {"hero": (5, 8000), "mid": (4, 2000), "distant": (3, 500)}
STYLES = ("boulder", "angular", "layered")
MATERIAL = "Rock_Procedural"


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


def carve(rng, style, subdivisions, flatness):
    """A unit-ish rock as a bmesh, centred on the origin."""
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=subdivisions, radius=1.0)
    shift = Vector((rng.uniform(-50, 50), rng.uniform(-50, 50), rng.uniform(-50, 50)))
    stretch = Vector((rng.uniform(0.85, 1.25), rng.uniform(0.7, 1.0), 1.0 - 0.65 * flatness * rng.uniform(0.8, 1.0)))
    planes = []
    if style == "angular":
        for _ in range(rng.randint(7, 11)):
            direction = Vector((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1))).normalized()
            planes.append((direction, rng.uniform(0.5, 0.78)))
    layers = rng.uniform(3.0, 6.0)
    for vertex in bm.verts:
        p = vertex.co.copy()
        sphere = p.copy()
        p = p * (1.0 + 0.32 * noise.noise(sphere * 1.2 + shift))
        for direction, offset in planes:
            excess = p.dot(direction) - offset
            if excess > 0:
                p -= direction * excess
        p = Vector((p.x * stretch.x, p.y * stretch.y, p.z * stretch.z))
        if style == "layered":
            # Strata: resistant beds stand proud and soft ones recede, with a slightly wavy bedding plane.
            wave = noise.noise(Vector((p.x * 1.4, p.y * 1.4, 0.0)) + shift) * 0.12
            phase = (p.z + wave) * layers
            ledge = abs(phase - math.floor(phase) - 0.5) * 2.0
            push = 0.2 * (ledge**3 - 0.35)
            p.x *= 1.0 + push
            p.y *= 1.0 + push
        fine = noise.noise(sphere * 4.0 + shift) * 0.05 + noise.noise(sphere * 9.5 + shift) * 0.018
        vertex.co = p + sphere.normalized() * fine * (0.25 if style == "angular" else 1.0)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return bm


def rock_material():
    material = bpy.data.materials.get(MATERIAL)
    if material is not None:
        return material
    material = bpy.data.materials.new(MATERIAL)
    material.use_nodes = True
    nodes, links = material.node_tree.nodes, material.node_tree.links
    shader = nodes.get("Principled BSDF")
    position = nodes.new("ShaderNodeTexCoord").outputs["Object"]

    def noise_texture(scale, detail):
        made = nodes.new("ShaderNodeTexNoise")
        made.inputs["Scale"].default_value = scale
        made.inputs["Detail"].default_value = detail
        links.new(position, made.inputs["Vector"])
        return made.outputs["Fac"]

    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.35
    ramp.color_ramp.elements[0].color = (0.1, 0.095, 0.09, 1.0)
    ramp.color_ramp.elements[1].position = 0.65
    ramp.color_ramp.elements[1].color = (0.3, 0.28, 0.25, 1.0)
    links.new(noise_texture(2.2, 6.0), ramp.inputs[0])
    links.new(ramp.outputs["Color"], shader.inputs["Base Color"])
    shader.inputs["Roughness"].default_value = 0.82
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.6
    bump.inputs["Distance"].default_value = 0.04
    links.new(noise_texture(14.0, 8.0), bump.inputs["Height"])
    links.new(bump.outputs["Normal"], shader.inputs["Normal"])
    material.diffuse_color = (0.3, 0.28, 0.25, 1.0)
    return material


def triangle_count(mesh):
    return sum(len(polygon.vertices) - 2 for polygon in mesh.polygons)


def build(params):
    name = params.get("name") or "Rock"
    mode_on_exists = read_on_exists(params)
    taken = [("collection", bpy.data.collections[name])] if name in bpy.data.collections else []
    inside = set(taken[0][1].objects) if taken else set()
    taken += [("object", item) for item in bpy.data.objects if item.name.startswith(f"{name}_") and item not in inside]
    if taken and mode_on_exists == "error":
        raise ValueError(
            f"'{name}' is already used by a collection or by objects named {name}_*; choose another name, delete "
            "them or pass on_exists replace"
        )
    earlier = earlier_output("rock-variants", taken)
    location = params.get("location", [0, 0, 0])
    if not isinstance(location, (list, tuple)) or len(location) != 3:
        raise ValueError("location must be three numbers")
    location = [number(item, "location", -1e6, 1e6) for item in location]
    count = int(number(params.get("variants", 4), "variants", 1, 12))
    style = params.get("style", "boulder")
    if style not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    size = number(params.get("size", 1.0), "size", 0.05, 50)
    flatness = number(params.get("flatness", 0.4), "flatness", 0, 1)
    lod = params.get("lod", "mid")
    if lod not in LODS:
        raise ValueError(f"lod must be one of {', '.join(LODS)}")
    subdivisions, default_limit = LODS[lod]
    limit = int(number(params.get("max_triangles", default_limit), "max_triangles", 20, 100000))
    planned = 20 * 4 ** (subdivisions - 1)
    if planned > limit:
        raise ValueError(f"A {lod} rock has {planned} triangles, over max_triangles {limit}")
    seed = int(number(params.get("seed", 0), "seed", -1_000_000, 1_000_000))

    created_material = MATERIAL not in bpy.data.materials
    material = rock_material()
    replaced = remove_earlier(earlier)
    collection = replaced[2].get(name)  # kept because someone added to it: the rocks go back in
    if collection is None:
        collection = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(collection)
    made_objects = []
    variants, cursor, triangles = [], 0.0, 0
    try:
        for index in range(count):
            rng = random.Random(f"rock-{seed}-{index}")
            bm = carve(rng, style, subdivisions, flatness)
            lows = [min(vertex.co[i] for vertex in bm.verts) for i in range(3)]
            highs = [max(vertex.co[i] for vertex in bm.verts) for i in range(3)]
            scale = size * rng.uniform(0.7, 1.3) / max(highs[i] - lows[i] for i in range(3))
            bmesh.ops.scale(bm, vec=(scale, scale, scale), verts=bm.verts)
            lows = [value * scale for value in lows]
            highs = [value * scale for value in highs]
            floor = lows[2] + 0.1 * (highs[2] - lows[2])  # a flat footing, so the rock sits instead of balancing
            for vertex in bm.verts:
                vertex.co.z = max(vertex.co.z, floor)
            half = (highs[0] - lows[0]) / 2
            bmesh.ops.transform(
                bm,
                matrix=Matrix.Translation((-(lows[0] + highs[0]) / 2, -(lows[1] + highs[1]) / 2, -floor)),
                verts=bm.verts,
            )
            label = f"{name}_{index + 1:02d}"
            mesh = bpy.data.meshes.new(label)
            bm.to_mesh(mesh)
            bm.free()
            count_triangles = triangle_count(mesh)
            if count_triangles > limit:
                raise ValueError(f"A rock came out with {count_triangles} triangles, over max_triangles {limit}")
            for polygon in mesh.polygons:
                polygon.use_smooth = style != "angular"
            mesh.materials.append(material)
            obj = bpy.data.objects.new(label, mesh)
            collection.objects.link(obj)
            obj["mcp_run"] = run_hash(params)
            made_objects.append(obj)
            cursor += half
            obj.location = (location[0] + cursor, location[1], location[2])
            cursor += half + 0.25 * size
            obj["mcp_asset"] = {
                "kind": "rock",
                "lod": lod,
                "style": style,
                "pivot": "base-centre",
                "seed": seed,
                "variant": index + 1,
                "triangles": count_triangles,
            }
            triangles += count_triangles
            low_corner = [min(c[i] for c in obj.bound_box) for i in range(3)]
            high_corner = [max(c[i] for c in obj.bound_box) for i in range(3)]
            variants.append(
                {
                    "name": obj.name,
                    "triangles": count_triangles,
                    "dimensions": [round(high_corner[i] - low_corner[i], 4) for i in range(3)],
                    "bounds": {"min": [round(v, 4) for v in low_corner], "max": [round(v, 4) for v in high_corner]},
                }
            )
    except Exception:
        for item in made_objects:
            mesh = item.data
            bpy.data.objects.remove(item)
            bpy.data.meshes.remove(mesh)
        if not collection.objects and not collection.children:
            bpy.data.collections.remove(collection)
        if created_material:
            bpy.data.materials.remove(material)
        raise
    mark_owned(collection, "rock-variants", params)
    return {
        "collection": collection.name,
        "variants": variants,
        "triangles": triangles,
        **replaced_report(replaced),
        "material": material.name,
        "lod": lod,
        "style": style,
        "pivot": "base-centre",
        "seed": seed,
        "notes": [
            "Each rock stands on Z = 0 with its origin under its middle: plant it with scatter-on-surface",
            "The variants stay where they are made; hide them once they are used as scatter sources",
        ],
    }


try:
    __result__ = build(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
