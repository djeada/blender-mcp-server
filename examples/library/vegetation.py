"""Make seeded vegetation variants for scattering: palms, bushes, ferns and grass tufts, at three levels of detail.

Each variant is its own mesh with its origin at the centre of its base (Z = 0 is the ground), so scatter-on-surface
can plant it directly, and every copy shares that mesh. Foliage materials are shared per kind and level of detail.

Args:
    kind (str): palm, bush, fern or grass. Default: palm
    name (str): Collection name and object prefix; neither may exist unless on_exists is replace. Default: the kind,
        capitalised
    on_exists (str): error, or replace: remove the plants this recipe made under that name and build again. Things
        added to the collection since stay. Default: error
    location (list[float]): Where the first variant stands. Default: [0, 0, 0]
    variants (int): Different plants, 1 to 12, in a row along X. Default: 3
    lod (str): hero (every leaflet is geometry), mid (one alpha-cut card per frond) or distant (a few cards).
        Default: mid
    height (float): Overall height in metres (for a fern, the frond length; for grass, the blade length). Default: 8,
        1.2, 0.9 and 0.4 for palm, bush, fern and grass
    spread (float): Crown or clump radius in metres. Default: 0.35 of the height for palms, otherwise about 0.7 of it
    density (float): Share of the usual number of fronds, leaves or blades, 0.2 to 1.5. Default: 1
    lean (float): 0 to 1: how far a palm trunk curves, or how far blades and fronds arch. Default: 0.35
    max_triangles (int): Refuse a variant with more triangles than this. Default: 12000 hero, 3500 mid, 700 distant
    seed (int): The same arguments and seed build the same plants. Default: 0

Result:
    collection, variants (each name, triangles, dimensions, bounds), triangles, materials, lod, kind, pivot, seed
    and notes.

Foliage uses alpha-cut cards with a translucent mix for backlit light, and a per-copy random tint, so scattered
copies do not look identical. Cards need alpha blending: EEVEE uses hashed or dithered transparency, Cycles needs
nothing. Materials are procedural and need no image files; each object also has a custom property mcp_asset with its
kind, level of detail, pivot and triangle count. For close, hero-quality shots of a recognizable species, import a
licensed scanned model with blender_import_file instead; this recipe aims at believable mid-distance plants.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import array
import contextlib
import hashlib
import json
import math
import random

import bmesh
import bpy
from mathutils import Vector

KINDS = {
    "palm": {"height": 8.0, "spread": None, "colors": ((0.045, 0.16, 0.03), (0.17, 0.34, 0.06))},
    "bush": {"height": 1.2, "spread": None, "colors": ((0.04, 0.14, 0.03), (0.14, 0.28, 0.05))},
    "fern": {"height": 0.9, "spread": None, "colors": ((0.05, 0.2, 0.04), (0.19, 0.4, 0.08))},
    "grass": {"height": 0.4, "spread": None, "colors": ((0.09, 0.19, 0.035), (0.3, 0.38, 0.1))},
}
LODS = {"hero": (1.0, 12000), "mid": (0.6, 3500), "distant": (0.3, 700)}
BARK, STEM, LEAF = 0, 1, 2  # material slots on every variant
UP = Vector((0.0, 0.0, 1.0))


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


class Mesh:
    """A bmesh with UVs, where sheets are grids of points: rows run base to tip, columns across."""

    def __init__(self):
        self.bm = bmesh.new()
        self.uv = self.bm.loops.layers.uv.verify()

    def sheet(self, rows, material, smooth=True):
        columns = len(rows[0])
        verts = [[self.bm.verts.new(point) for point in row] for row in rows]
        for r in range(len(rows) - 1):
            for c in range(columns - 1):
                corners = (verts[r][c], verts[r][c + 1], verts[r + 1][c + 1], verts[r + 1][c])
                if len({id(v) for v in corners}) < 4:
                    continue
                try:
                    face = self.bm.faces.new(corners)
                except ValueError:
                    continue
                face.material_index = material
                face.smooth = smooth
                coordinates = (
                    (c / (columns - 1), r / (len(rows) - 1)),
                    ((c + 1) / (columns - 1), r / (len(rows) - 1)),
                    ((c + 1) / (columns - 1), (r + 1) / (len(rows) - 1)),
                    (c / (columns - 1), (r + 1) / (len(rows) - 1)),
                )
                for loop, uv in zip(face.loops, coordinates, strict=True):
                    loop[self.uv].uv = uv

    def tube(self, centres, radii, sides, material, cap=True, bulge=None):
        """A tapered tube through points. bulge(i) scales ring i's radius."""
        rings = []
        for index, (centre, radius) in enumerate(zip(centres, radii, strict=True)):
            along = (centres[min(index + 1, len(centres) - 1)] - centres[max(index - 1, 0)]).normalized()
            side = along.cross(Vector((0.0, 1.0, 0.0)) if abs(along.y) < 0.9 else Vector((1.0, 0.0, 0.0))).normalized()
            other = along.cross(side)
            scale = radius * (bulge(index) if bulge else 1.0)
            rings.append(
                [
                    self.bm.verts.new(
                        centre
                        + (side * math.cos(math.tau * k / sides) + other * math.sin(math.tau * k / sides)) * scale
                    )
                    for k in range(sides)
                ]
            )
        for r in range(len(rings) - 1):
            for k in range(sides):
                n = (k + 1) % sides
                face = self.bm.faces.new((rings[r][k], rings[r][n], rings[r + 1][n], rings[r + 1][k]))
                face.material_index = material
                face.smooth = True
                for loop, (u, v) in zip(
                    face.loops,
                    (
                        (k / sides, r / (len(rings) - 1)),
                        ((k + 1) / sides, r / (len(rings) - 1)),
                        ((k + 1) / sides, (r + 1) / (len(rings) - 1)),
                        (k / sides, (r + 1) / (len(rings) - 1)),
                    ),
                    strict=True,
                ):
                    loop[self.uv].uv = (u, v)
        if cap:
            top = self.bm.verts.new(centres[-1] + (centres[-1] - centres[-2]).normalized() * radii[-1] * 0.4)
            for k in range(sides):
                face = self.bm.faces.new((rings[-1][k], rings[-1][(k + 1) % sides], top))
                face.material_index = material


def frond(mesh, base, azimuth, length, pitch, droop, lod, leaflets, width):
    """An arching frond: its midrib, with leaflets as geometry (hero) or as one alpha-cut card (mid, distant)."""
    heading = Vector((math.cos(azimuth), math.sin(azimuth), 0.0))
    across = Vector((-math.sin(azimuth), math.cos(azimuth), 0.0))
    steps = {"hero": 9, "mid": 6, "distant": 3}[lod]

    def at(s):
        reach = length * s
        point = base + heading * (reach * math.cos(pitch)) + UP * (length * (s * math.sin(pitch) - droop * s * s))
        point.z = max(point.z, 0.01 * length)  # fronds rest on the ground rather than pass through it
        return point

    spine = [at(index / steps) for index in range(steps + 1)]
    if lod == "hero":
        mesh.sheet([[point - across * 0.004 * length, point + across * 0.004 * length] for point in spine], STEM)
        for k in range(leaflets):
            s = 0.1 + 0.9 * (k + 0.5) / leaflets
            point = at(s)
            tangent = (at(min(s + 0.02, 1.0)) - at(max(s - 0.02, 0.0))).normalized()
            size = length * 0.3 * (math.sin(math.pi * min(s + 0.12, 1.0)) ** 0.7 + 0.08)
            for side in (-1, 1):
                direction = (tangent * 0.55 + across * side * 0.85 - UP * 0.55).normalized()
                tip = point + direction * size
                wing = direction.cross(tangent).normalized() * size * width
                mesh.sheet([[point - wing * 0.35, point + wing * 0.35], [tip - wing * 0.15, tip + wing * 0.15]], LEAF)
        return
    # Card: a shallow V of two wings hanging from the midrib, cut into leaflets by the material's comb mask.
    rows = []
    for index, point in enumerate(spine):
        s = index / steps
        half = length * 0.3 * (0.35 + 0.65 * math.sin(math.pi * min(s * 0.9 + 0.1, 1.0)) ** 0.7)
        rows.append([point - across * half - UP * half * 0.45, point, point + across * half - UP * half * 0.45])
    mesh.sheet(rows, LEAF)


def palm(mesh, rng, lod, height, spread, density, lean):
    detail = LODS[lod][0]
    sides = {"hero": 12, "mid": 8, "distant": 6}[lod]
    spacing = {"hero": 0.25, "mid": 0.6, "distant": 1.6}[lod]
    trunk = height * 0.87  # the crown rises about an eighth above the trunk, so the whole palm is about `height`
    rings = max(int(trunk / spacing), 3)
    base_radius = height * 0.026
    phi = rng.uniform(0, math.tau)
    reach = lean * trunk * 0.22 * rng.uniform(0.7, 1.2)
    wobble = rng.uniform(-1, 1) * trunk * 0.015
    lean_axis = Vector((math.cos(phi), math.sin(phi), 0.0))
    crossing = Vector((-math.sin(phi), math.cos(phi), 0.0))
    centres, radii = [], []
    for index in range(rings + 1):
        t = index / rings
        centres.append(lean_axis * reach * t * t + crossing * wobble * math.sin(math.pi * t) + UP * (trunk * t))
        radii.append(base_radius * (1.0 - 0.42 * t) * (1.0 + 0.7 * math.exp(-t * 16)))
    ringed = (lambda i: 1.0 + 0.035 * (1 if i % 2 == 0 else -1)) if lod == "hero" else None  # leaf-scar ridges
    mesh.tube(centres, radii, sides, BARK, bulge=ringed)
    crown = centres[-1] + UP * base_radius * 0.3
    count = max(int(round(14 * density * (0.5 + 0.5 * detail))), 5)
    length = spread * 1.2
    leaflets = max(int(round(26 * density)), 8)
    for index in range(count):
        share = index / max(count - 1, 1)
        pitch = math.radians(54 - 80 * share + rng.uniform(-7, 7))
        droop = 0.3 + 0.5 * share + 0.2 * lean * rng.random()
        frond(
            mesh,
            crown,
            index * 2.39996 + rng.uniform(-0.2, 0.2),
            length * rng.uniform(0.85, 1.15) * (0.6 + 0.4 * min(share * 2.5, 1.0)),  # young fronds are short
            pitch,
            droop,
            lod,
            leaflets,
            0.13,
        )


def fern(mesh, rng, lod, height, spread, density, lean):
    count = max(int(round(11 * density * (0.5 + 0.5 * LODS[lod][0]))), 4)
    mesh.tube([Vector((0, 0, 0)), Vector((0, 0, height * 0.08))], [height * 0.02, height * 0.016], 5, STEM)
    for index in range(count):
        pitch = math.radians(rng.uniform(25, 65) - 20 * lean)
        frond(
            mesh,
            Vector((0, 0, height * 0.07)),
            index * 2.39996 + rng.uniform(-0.25, 0.25),
            height * rng.uniform(0.8, 1.15) * (spread / (height * 0.7)),
            pitch,
            min(0.5 + 0.6 * lean, 0.85 * math.sin(pitch)),
            lod,
            max(int(round(16 * density)), 6),
            0.16,
        )


def bush(mesh, rng, lod, height, spread, density, lean):
    count = max(int(round(80 * density * LODS[lod][0])), 10)
    segments = 2 if lod == "hero" else 1
    for index in range(max(int(5 * (0.4 + LODS[lod][0])), 3)):
        angle = index * 2.39996
        top = Vector(
            (math.cos(angle) * spread * 0.45, math.sin(angle) * spread * 0.45, height * rng.uniform(0.55, 0.85))
        )
        mesh.tube(
            [Vector((0, 0, 0)), top * 0.5 + Vector((0, 0, height * 0.1)), top],
            [height * 0.03, height * 0.022, 0.01],
            5,
            STEM,
        )
    size = height * 0.22 * (1.0 if lod == "hero" else 1.5 if lod == "mid" else 2.4)
    for _ in range(count):
        # Points inside a flattened ball, leaves pointing away from the middle and a little up.
        while True:
            point = Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)))
            if point.length <= 1:
                break
        centre = Vector((point.x * spread, point.y * spread, height * (0.55 + 0.42 * point.z)))
        outward = Vector((point.x, point.y, 0.3 + 0.4 * point.z)).normalized()
        side = outward.cross(UP).normalized() if abs(outward.z) < 0.99 else Vector((1, 0, 0))
        rows = []
        for step in range(segments + 1):
            t = step / segments
            middle = centre + outward * size * t - UP * size * 0.12 * t * t
            middle.z = max(middle.z, 0.02 * height)
            rows.append([middle - side * size * 0.28 * (1 - 0.4 * t), middle + side * size * 0.28 * (1 - 0.4 * t)])
        mesh.sheet(rows, LEAF)


def grass(mesh, rng, lod, height, spread, density, lean):
    count = max(int(round(34 * density * (0.4 + 0.6 * LODS[lod][0]))), 6)
    segments = {"hero": 4, "mid": 2, "distant": 1}[lod]
    for _ in range(count):
        angle = rng.uniform(0, math.tau)
        root = Vector((rng.gauss(0, spread * 0.45), rng.gauss(0, spread * 0.45), 0.0))
        heading = Vector((math.cos(angle), math.sin(angle), 0.0))
        side = Vector((-math.sin(angle), math.cos(angle), 0.0))
        length = height * rng.uniform(0.55, 1.15)
        tilt = rng.uniform(0.1, 0.45) + 0.5 * lean * rng.random()
        width = height * 0.04 * (1.0 if lod == "hero" else 1.6 if lod == "mid" else 2.6)
        rows = []
        for step in range(segments + 1):
            t = step / segments
            middle = root + heading * (length * tilt * t * t * 1.2) + UP * (length * t * (1.0 - 0.25 * tilt * t))
            rows.append([middle - side * width * 0.5, middle + side * width * 0.5])
        mesh.sheet(rows, LEAF)


BUILDERS = {"palm": palm, "bush": bush, "fern": fern, "grass": grass}


def principled(nodes):
    return nodes.get("Principled BSDF") or nodes.new("ShaderNodeBsdfPrincipled")


def bark_material():
    material = bpy.data.materials.get("Palm_Bark")
    if material is not None:
        return material
    material = bpy.data.materials.new("Palm_Bark")
    material.use_nodes = True
    nodes, links = material.node_tree.nodes, material.node_tree.links
    shader = principled(nodes)
    position = nodes.new("ShaderNodeTexCoord").outputs["Object"]
    mapping = nodes.new("ShaderNodeMapping")
    mapping.inputs["Scale"].default_value = (6.0, 6.0, 1.2)  # stretched along the trunk: fibrous bark
    links.new(position, mapping.inputs["Vector"])
    texture = nodes.new("ShaderNodeTexNoise")
    texture.inputs["Detail"].default_value = 8.0
    links.new(mapping.outputs["Vector"], texture.inputs["Vector"])
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (0.07, 0.05, 0.035, 1.0)
    ramp.color_ramp.elements[1].color = (0.26, 0.19, 0.12, 1.0)
    links.new(texture.outputs["Fac"], ramp.inputs[0])
    links.new(ramp.outputs["Color"], shader.inputs["Base Color"])
    shader.inputs["Roughness"].default_value = 0.88
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.9
    bump.inputs["Distance"].default_value = 0.03
    links.new(texture.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], shader.inputs["Normal"])
    material.diffuse_color = (0.15, 0.11, 0.07, 1.0)
    return material


def stem_material():
    material = bpy.data.materials.get("Plant_Stem")
    if material is None:
        material = bpy.data.materials.new("Plant_Stem")
        material.use_nodes = True
        shader = principled(material.node_tree.nodes)
        shader.inputs["Base Color"].default_value = (0.12, 0.16, 0.05, 1.0)
        shader.inputs["Roughness"].default_value = 0.7
        material.diffuse_color = (0.12, 0.16, 0.05, 1.0)
    return material


def foliage_material(kind, lod):
    """Alpha-cut leaves with a translucent mix for backlight and a random tint per copy."""
    name = f"{kind.capitalize()}_Foliage_{lod}"
    material = bpy.data.materials.get(name)
    if material is not None:
        return material
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    for attribute in ("blend_method", "shadow_method"):  # Blender 4.1 and older; later versions dither by default
        with contextlib.suppress(TypeError, AttributeError):
            setattr(material, attribute, "HASHED")
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()

    def node(kind_, **settings):
        made = nodes.new(kind_)
        for key, value in settings.items():
            setattr(made, key, value)
        return made

    def math_(operation, a, b=None, clamp=False):
        made = node("ShaderNodeMath", operation=operation, use_clamp=clamp)
        for index, value in enumerate((a, b)):
            if value is None:
                continue
            if isinstance(value, (int, float)):
                made.inputs[index].default_value = value
            else:
                links.new(value, made.inputs[index])
        return made.outputs[0]

    coordinates = node("ShaderNodeTexCoord")
    split = node("ShaderNodeSeparateXYZ")
    links.new(coordinates.outputs["UV"], split.inputs[0])
    u, v = split.outputs["X"], split.outputs["Y"]
    edge = math_("ABSOLUTE", math_("SUBTRACT", math_("MULTIPLY", u, 2.0), 1.0))
    if lod == "hero" or kind in ("bush", "grass"):
        # One blade or leaf: tapers to a point (grass, leaflets) or swells in the middle (broad leaves).
        broad = math_("POWER", math_("SINE", math_("MULTIPLY", v, math.pi)), 0.7)
        reach = broad if kind == "bush" else math_("SUBTRACT", 1.0, math_("POWER", v, 1.4))
        alpha = math_("MULTIPLY", math_("SUBTRACT", reach, edge), 25.0, clamp=True)
    else:
        # A frond card: a midrib and leaflets whose teeth point outward, narrowing toward the tip.
        teeth = math_("ADD", math_("MULTIPLY", math_("COSINE", math_("MULTIPLY", v, 2 * math.pi * 24)), 0.5), 0.5)
        cut = math_("SUBTRACT", teeth, math_("ADD", 0.28, math_("MULTIPLY", edge, 0.45)))
        leaflets = math_(
            "MULTIPLY", math_("SUBTRACT", math_("SUBTRACT", 1.0, math_("POWER", v, 2.0)), edge), 25.0, True
        )
        blade = math_("MULTIPLY", cut, 12.0, True)
        rib = math_("SUBTRACT", 0.09, edge)
        alpha = math_("MAXIMUM", math_("MULTIPLY", rib, 40.0, True), math_("MULTIPLY", blade, leaflets))
    base, tip = KINDS[kind]["colors"]
    ramp = node("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (*base, 1.0)
    ramp.color_ramp.elements[1].color = (*tip, 1.0)
    links.new(math_("MULTIPLY", v, 1.1, clamp=True), ramp.inputs[0])
    info = node("ShaderNodeObjectInfo")
    tint = math_("ADD", 0.78, math_("MULTIPLY", info.outputs["Random"], 0.44))
    mix = node("ShaderNodeMix", data_type="RGBA", blend_type="MULTIPLY")
    mix.inputs[0].default_value = 1.0
    links.new(ramp.outputs["Color"], mix.inputs[6])
    links.new(tint, mix.inputs[7])
    surface = node("ShaderNodeBsdfPrincipled")
    surface.inputs["Roughness"].default_value = 0.5
    links.new(mix.outputs[2], surface.inputs["Base Color"])
    translucent = node("ShaderNodeBsdfTranslucent")
    links.new(mix.outputs[2], translucent.inputs["Color"])
    lit = node("ShaderNodeMixShader")
    lit.inputs["Fac"].default_value = 0.3
    links.new(surface.outputs[0], lit.inputs[1])
    links.new(translucent.outputs[0], lit.inputs[2])
    cutout = node("ShaderNodeMixShader")
    links.new(alpha, cutout.inputs["Fac"])
    links.new(node("ShaderNodeBsdfTransparent").outputs[0], cutout.inputs[1])
    links.new(lit.outputs[0], cutout.inputs[2])
    output = node("ShaderNodeOutputMaterial")
    links.new(cutout.outputs[0], output.inputs["Surface"])
    material.diffuse_color = (*tip, 1.0)
    return material


def triangle_count(mesh):
    return sum(len(polygon.vertices) - 2 for polygon in mesh.polygons)


def build(params):
    kind = params.get("kind", "palm")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    name = params.get("name") or kind.capitalize()
    mode_on_exists = read_on_exists(params)
    taken = [("collection", bpy.data.collections[name])] if name in bpy.data.collections else []
    inside = set(taken[0][1].objects) if taken else set()
    taken += [("object", item) for item in bpy.data.objects if item.name.startswith(f"{name}_") and item not in inside]
    if taken and mode_on_exists == "error":
        raise ValueError(
            f"'{name}' is already used by a collection or by objects named {name}_*; choose another name, delete "
            "them or pass on_exists replace"
        )
    earlier = earlier_output("vegetation", taken)
    location = params.get("location", [0, 0, 0])
    if not isinstance(location, (list, tuple)) or len(location) != 3:
        raise ValueError("location must be three numbers")
    location = [number(item, "location", -1e6, 1e6) for item in location]
    count = int(number(params.get("variants", 3), "variants", 1, 12))
    lod = params.get("lod", "mid")
    if lod not in LODS:
        raise ValueError(f"lod must be one of {', '.join(LODS)}")
    height = number(params.get("height", KINDS[kind]["height"]), "height", 0.02, 100)
    spread = number(params.get("spread", height * (0.35 if kind == "palm" else 0.7)), "spread", 0.01, 100)
    density = number(params.get("density", 1.0), "density", 0.2, 1.5)
    lean = number(params.get("lean", 0.35), "lean", 0, 1)
    limit = int(number(params.get("max_triangles", LODS[lod][1]), "max_triangles", 4, 200000))
    seed = int(number(params.get("seed", 0), "seed", -1_000_000, 1_000_000))

    # Build every variant in memory first, so a rejected request leaves nothing behind.
    built = []
    for index in range(count):
        rng = random.Random(f"{kind}-{seed}-{index}")
        mesh = Mesh()
        BUILDERS[kind](mesh, rng, lod, height, spread, density, lean)
        data = bpy.data.meshes.new(f"{name}_{index + 1:02d}")
        mesh.bm.to_mesh(data)
        mesh.bm.free()
        built.append(data)
        if triangle_count(data) > limit:
            made = triangle_count(data)
            for item in built:
                bpy.data.meshes.remove(item)
            raise ValueError(f"A {lod} {kind} came out with {made} triangles, over max_triangles {limit}")

    existed = {
        name_: name_ in bpy.data.materials
        for name_ in ("Palm_Bark", "Plant_Stem", f"{kind.capitalize()}_Foliage_{lod}")
    }
    replaced = remove_earlier(earlier)
    for index, data in enumerate(built):
        data.name = f"{name}_{index + 1:02d}"  # the names the old plants held are free now
    materials = (bark_material(), stem_material(), foliage_material(kind, lod))
    collection = replaced[2].get(name)  # kept because someone added to it: the plants go back in
    if collection is None:
        collection = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(collection)
    made_objects = []
    variants, cursor, triangles = [], 0.0, 0
    try:
        for index, data in enumerate(built):
            for material in materials:
                data.materials.append(material)
            obj = bpy.data.objects.new(f"{name}_{index + 1:02d}", data)
            collection.objects.link(obj)
            obj["mcp_run"] = run_hash(params)
            made_objects.append(obj)
            low = [min(c[i] for c in obj.bound_box) for i in range(3)]
            high = [max(c[i] for c in obj.bound_box) for i in range(3)]
            half = max(abs(low[0]), abs(high[0]), spread * 0.5)
            cursor += half
            obj.location = (location[0] + cursor, location[1], location[2])
            cursor += half + 0.15 * max(height, spread)
            made = triangle_count(data)
            obj["mcp_asset"] = {
                "kind": kind,
                "lod": lod,
                "pivot": "base-centre",
                "seed": seed,
                "variant": index + 1,
                "triangles": made,
            }
            triangles += made
            variants.append(
                {
                    "name": obj.name,
                    "triangles": made,
                    "dimensions": [round(high[i] - low[i], 4) for i in range(3)],
                    "bounds": {"min": [round(v, 4) for v in low], "max": [round(v, 4) for v in high]},
                }
            )
    except Exception:
        for item in made_objects:
            bpy.data.objects.remove(item)
        for data in built:
            if data.users == 0:
                bpy.data.meshes.remove(data)
        if not collection.objects and not collection.children:
            bpy.data.collections.remove(collection)
        for material in materials:
            if not existed.get(material.name, True):
                bpy.data.materials.remove(material)
        raise
    mark_owned(collection, "vegetation", params)
    return {
        "collection": collection.name,
        "variants": variants,
        "triangles": triangles,
        **replaced_report(replaced),
        "materials": [material.name for material in materials],
        "lod": lod,
        "kind": kind,
        "pivot": "base-centre",
        "seed": seed,
        "notes": [
            "Each plant stands on Z = 0 with its origin at the middle of its base: plant it with scatter-on-surface",
            "Cards need alpha blending: hashed or dithered in EEVEE; Cycles needs nothing",
            "The variants stay where they are made; hide them once they are used as scatter sources",
        ],
    }


try:
    __result__ = build(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
