# mcp:include _shared/sprite_io.py
"""Give several meshes one shared texture atlas: equal texel density, padded islands, baked maps, one material.

Args:
    objects (list[str]): Mesh objects that will share the atlas, 1 to 64.
    output_dir (str): Folder for the maps and the JSON; must be inside the configured output roots.
    name (str): Atlas, material, collection and file name. Default: Atlas
    resolution (int): Square size in pixels: 64, 128, ... 4096. Default: 1024
    padding (int): Pixels kept free between islands, 0 to 64, filled with the island's edge color. Default: 8
    texel_density (float): Pixels per meter. Default: the highest that fits
    maps (list[str]): Any of base_color, normal, ao, roughness, metallic. Default: base_color, normal, roughness
    packing (str): none, or orm: one picture with AO in red, roughness in green, metallic in blue. Default: none
    unwrap (str): existing (UV maps are kept island by island; objects without one are smart-projected) or smart
        (a new unwrap for all). Default: existing
    samples (int): Cycles samples for ao, 1 to 1024. Default: 32
    mip_levels (int): Warn when islands mix before this many mip levels, 0 to 8. Default: 2
    budget_mb (float): Refuse a set of maps that needs more texture memory than this, uncompressed with mips
    suffix (str): Name ending of the copies. Default: _Atlas
    on_exists (str): error, or replace: rebuild this recipe's earlier copies and files of that name. Default: error

Result:
    material, collection, copies, texel_density, coverage, layout_hash, files, manifest, checks (overlap, mips,
    budget), before and after (materials, draws), memory_mb, status and notes.

The originals keep their materials, UVs and transforms. Copies named <object><suffix> with the modifiers applied (an
Armature stays) stand at the same place in a new collection, so hide one of the two sets. Every UV island is scaled
to the same pixels per meter and placed by a fixed rule, so the same meshes give the same layout and layout_hash.
Stacked, mirrored and folded parts get their own space; an island that still overlaps itself is refused.

base_color, roughness and metallic are read from the shader inputs, so metals keep their color and lighting does not
matter; Principled, Diffuse, Glossy and Emission shaders and mixes of them are understood, others are refused. AO is
each object's own, not its neighbours'. Normals are tangent space, OpenGL (Y+). Transparency and emission are not
baked. The JSON (format blender-mcp-texture-atlas/1) records every island's rectangle and its place in the source UV
map, each source material with its face count and pinned resource, and the files' sha256. Copies carry the source
material number per face in the attribute "mcp_source_material".
Baking runs in Cycles on the CPU; large ones belong in a background job. Invalid input returns
{"recipe_error": reason} and changes nothing.
"""

import json
import re

import bpy

FORMAT = "blender-mcp-texture-atlas/1"
TAG = "mcp_texture_atlas"
MAPS = ("base_color", "normal", "ao", "roughness", "metallic")
ORM = ("ao", "roughness", "metallic")
BACKGROUND = {"normal": (0.5, 0.5, 1.0), "ao": (1.0, 1.0, 1.0)}
UV_NAME = "Atlas"
MAX_FACES = 100000
MAX_ISLANDS = 4000
# shader node type -> what each channel reads: an input's name or a constant
CHANNELS = {
    "BSDF_PRINCIPLED": {"base_color": "Base Color", "roughness": "Roughness", "metallic": "Metallic"},
    "BSDF_DIFFUSE": {"base_color": "Color", "roughness": 1.0, "metallic": 0.0},
    "BSDF_GLOSSY": {"base_color": "Color", "roughness": "Roughness", "metallic": 1.0},
    "BSDF_ANISOTROPIC": {"base_color": "Color", "roughness": "Roughness", "metallic": 1.0},
    "EMISSION": {"base_color": "Color", "roughness": 1.0, "metallic": 0.0},
}


# --- arguments


def read_arguments(params):
    names = params.get("objects")
    if not isinstance(names, list) or not 1 <= len(names) <= 64 or len(set(names)) != len(names):
        raise ValueError("objects must list 1 to 64 different mesh objects")
    name = params.get("name", "Atlas")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", name):
        raise ValueError("name may hold up to 40 letters, digits, '_' and '-'")
    resolution = whole(params.get("resolution", 1024), "resolution", 64, 4096)
    if resolution & (resolution - 1):
        raise ValueError("resolution must be a power of two")
    maps = params.get("maps") or ["base_color", "normal", "roughness"]
    if not isinstance(maps, list) or len(set(maps)) != len(maps) or any(m not in MAPS for m in maps):
        raise ValueError(f"maps must list each of {', '.join(MAPS)} at most once")
    packing = params.get("packing", "none")
    if packing not in ("none", "orm"):
        raise ValueError("packing must be none or orm")
    if packing == "orm" and set(ORM) - set(maps):
        raise ValueError(f"packing orm needs the maps {', '.join(ORM)}")
    unwrap = params.get("unwrap", "existing")
    if unwrap not in ("existing", "smart"):
        raise ValueError("unwrap must be existing or smart")
    suffix = params.get("suffix", "_Atlas")
    if not isinstance(suffix, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", suffix):
        raise ValueError("suffix must be 1 to 20 letters, digits, '_' or '-'")
    policy = params.get("on_exists", "error")
    if policy not in ("error", "replace"):
        raise ValueError("on_exists must be error or replace")
    if not isinstance(params.get("output_dir"), str) or not params["output_dir"]:
        raise ValueError("output_dir is required")
    density = params.get("texel_density")
    budget = params.get("budget_mb")
    wanted = {
        "objects": names,
        "name": name,
        "resolution": resolution,
        "padding": whole(params.get("padding", 8), "padding", 0, 64),
        "texel_density": None if density is None else number(density, "texel_density", 0.01, 100000),
        "maps": [m for m in MAPS if m in maps],
        "packing": packing,
        "unwrap": unwrap,
        "samples": whole(params.get("samples", 32), "samples", 1, 1024),
        "mip_levels": whole(params.get("mip_levels", 2), "mip_levels", 0, 8),
        "budget_mb": None if budget is None else number(budget, "budget_mb", 0.01, 100000),
        "suffix": suffix,
        "on_exists": policy,
    }
    pictures = [m for m in wanted["maps"] if packing == "none" or m not in ORM] + (["orm"] if packing == "orm" else [])
    wanted["pictures"] = pictures
    wanted["memory_mb"] = round(resolution * resolution * 4 * 4 / 3 * len(pictures) / 2**20, 2)
    if wanted["budget_mb"] is not None and wanted["memory_mb"] > wanted["budget_mb"]:
        raise ValueError(
            f"{len(pictures)} maps of {resolution} px need {wanted['memory_mb']} MB, over the budget of "
            f"{wanted['budget_mb']:g} MB"
        )
    files = {picture: f"{name}_{picture}.png" for picture in pictures}
    files["json"] = f"{name}.atlas.json"
    try:
        wanted["paths"] = {key: checked_path(os.path.join(params["output_dir"], file)) for key, file in files.items()}
    except (PermissionError, OSError) as error:
        raise ValueError(f"output_dir is not allowed: {error}") from None
    if policy == "error":
        for path in wanted["paths"].values():
            if os.path.exists(path):
                raise ValueError(f"{os.path.basename(path)} already exists; pass on_exists replace to write it again")
    check_outputs(wanted["paths"].values())
    return wanted


def find_sources(wanted):
    sources = []
    for name in wanted["objects"]:
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != "MESH":
            raise ValueError(f"'{name}' is not a mesh object")
        if obj.mode != "OBJECT":
            raise ValueError(f"'{name}' must be in Object Mode")
        if bpy.context.view_layer.objects.get(name) != obj:
            raise ValueError(f"'{name}' is not in the current view layer")
        if obj.get(TAG):
            raise ValueError(f"'{name}' is itself an atlas copy")
        if not obj.data.polygons:
            raise ValueError(f"'{name}' has no faces")
        if len((name + wanted["suffix"]).encode()) > 63:
            raise ValueError(f"The copy's name for '{name}' is longer than Blender's 63 bytes")
        for slot in obj.material_slots:
            if slot.material is not None:
                check_material(slot.material)
        sources.append(obj)
    earlier = [o for o in bpy.data.objects if o.get(TAG) == wanted["name"]]
    collection = bpy.data.collections.get(wanted["name"])
    material = bpy.data.materials.get(wanted["name"])
    if collection is not None and collection.get(TAG) != wanted["name"]:
        raise ValueError(f"A collection named '{wanted['name']}' exists; choose another name")
    if material is not None and material.get(TAG) != wanted["name"]:
        raise ValueError(f"A material named '{wanted['name']}' exists; choose another name")
    if (earlier or collection or material) and wanted["on_exists"] == "error":
        raise ValueError(f"The atlas '{wanted['name']}' exists; pass on_exists replace to rebuild it")
    if material is not None:
        users = [
            o.name
            for o in bpy.data.objects
            if o not in earlier and any(s.material == material for s in o.material_slots)
        ]
        if users:
            raise ValueError(f"'{users[0]}' uses the atlas material too; replacing it would change that object")
    for obj in sources:
        target = bpy.data.objects.get(obj.name + wanted["suffix"])
        if target is not None and target not in earlier:
            raise ValueError(f"An object named '{target.name}' already exists")
    return sources, earlier


def check_material(material):
    if not material.use_nodes or material.node_tree is None:
        return
    if not any(n.type == "OUTPUT_MATERIAL" for n in material.node_tree.nodes):
        raise ValueError(f"Material '{material.name}' has no output node")
    for node in shaders_of(material.node_tree):
        if node.type not in CHANNELS:
            raise ValueError(
                f"Material '{material.name}' uses the shader {node.bl_label}, which has no color, roughness and "
                "metallic to bake; use a Principled BSDF"
            )


def shaders_of(tree):
    """Shader nodes that reach the surface output; mixes are passed through, because they mix baked values too."""
    outputs = [n for n in tree.nodes if n.type == "OUTPUT_MATERIAL"]
    output = next((n for n in outputs if n.is_active_output), outputs[0] if outputs else None)
    found, stack, seen = [], [output.inputs["Surface"]] if output else [], set()
    while stack:
        for link in stack.pop().links:
            node = link.from_node
            if node.name in seen:
                continue
            seen.add(node.name)
            if node.type in ("MIX_SHADER", "REROUTE"):
                stack += [socket for socket in node.inputs if socket.type == "SHADER" or node.type == "REROUTE"]
            else:
                found.append(node)
    return found


# --- layout


def islands_of(mesh, layer_name, world_scale):
    """UV islands: faces joined by edges whose UVs agree and that lie on opposite sides of that edge.

    Two faces on the same side are folded or mirrored onto each other. They become separate islands, so each gets
    its own texels."""
    layer = mesh.uv_layers[layer_name]
    uvs = np.empty(len(mesh.loops) * 2)
    layer.data.foreach_get("uv", uvs)
    uvs = uvs.reshape(-1, 2)
    if not np.isfinite(uvs).all():
        raise ValueError("a UV coordinate is not a number")
    parent = list(range(len(mesh.polygons)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    loop_vertices = [loop.vertex_index for loop in mesh.loops]
    edges = {}
    for polygon in mesh.polygons:
        loops = list(polygon.loop_indices)
        middle = uvs[loops].mean(axis=0)
        for a, b in zip(loops, loops[1:] + loops[:1], strict=True):
            ends = {loop_vertices[a]: uvs[a], loop_vertices[b]: uvs[b]}
            key = tuple(sorted(ends))
            along, across = ends[key[-1]] - ends[key[0]], middle - ends[key[0]]
            side = along[0] * across[1] - along[1] * across[0]
            for other, other_ends, other_side in edges.get(key, ()):
                if side * other_side < 0 and all(np.abs(ends[v] - other_ends[v]).max() < 1e-6 for v in key):
                    parent[find(polygon.index)] = find(other)
            edges.setdefault(key, []).append((polygon.index, ends, side))
    mesh.calc_loop_triangles()
    points = np.empty(len(mesh.vertices) * 3)
    mesh.vertices.foreach_get("co", points)
    points = points.reshape(-1, 3) @ np.array(world_scale).T
    groups = {}
    for triangle in mesh.loop_triangles:
        groups.setdefault(find(triangle.polygon_index), []).append(tuple(triangle.loops))
    islands = []
    for root in sorted(groups):
        triangles = np.array(groups[root])
        corners = uvs[triangles]
        a, b = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
        uv_area = float(np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]).sum()) / 2
        solid = points[np.array(loop_vertices)[triangles]]
        area = float(np.linalg.norm(np.cross(solid[:, 1] - solid[:, 0], solid[:, 2] - solid[:, 0]), axis=1).sum()) / 2
        if uv_area < 1e-12 or area < 1e-14:
            raise ValueError("an island has no area in the UV map or in space")
        low, high = corners.reshape(-1, 2).min(axis=0), corners.reshape(-1, 2).max(axis=0)
        islands.append(
            {
                "triangles": triangles,
                "loops": np.unique(triangles),
                "low": low,
                "size": (high - low)
                * math.sqrt(area / uv_area),  # meters across when a pixel means the same everywhere
                "meters_per_uv": math.sqrt(area / uv_area),
                "area": area,
            }
        )
    return uvs, islands


def skyline(boxes, side):
    """Bottom-left packing of (width, height) boxes in the order given. Positions, or None when they do not fit."""
    line = [(0, 0, side)]  # x, y, width
    places = []
    for width, height in boxes:
        best = None
        for index, (x, _y, _w) in enumerate(line):
            if x + width > side:
                break
            y, left, at = 0, width, index
            while left > 0:
                y = max(y, line[at][1])
                left -= line[at][2]
                at += 1
            if y + height <= side and (best is None or (y + height, x) < best[:2]):
                best = (y + height, x, index, y)
        if best is None:
            return None
        top, x, index, y = best
        places.append((x, y))
        end = x + width
        rest = []
        for sx, sy, sw in line[index:]:
            if sx + sw > end:
                start = max(sx, end)
                rest.append((start, sy, sx + sw - start))
        line = line[:index] + [(x, top, width)] + rest
        merged = [line[0]]
        for segment in line[1:]:
            if segment[1] == merged[-1][1]:
                merged[-1] = (merged[-1][0], segment[1], merged[-1][2] + segment[2])
            else:
                merged.append(segment)
        line = merged
    return places


def layout(islands, resolution, padding, density):
    """Place every island at one density. The order and rule are fixed, so equal input gives an equal result."""

    def attempt(scale):
        sizes = []
        for island in islands:
            width, height = (max(1, math.ceil(round(v * scale, 6))) for v in island["size"])
            turned = height > width  # lay islands down: rows of similar height waste less
            sizes.append((height, width, True) if turned else (width, height, False))
        order = sorted(range(len(islands)), key=lambda i: (-sizes[i][1], -sizes[i][0], i))
        places = skyline([(sizes[i][0] + padding, sizes[i][1] + padding) for i in order], resolution)
        if places is None:
            return None
        placed = [None] * len(islands)
        for index, (x, y) in zip(order, places, strict=True):
            placed[index] = (x + padding // 2, y + padding // 2, *sizes[index])
        return placed

    high = resolution / math.sqrt(sum(island["area"] for island in islands))
    # UV boxes can be emptier than the surface in them, never fuller, so this density is an upper bound
    if density is not None:
        placed = attempt(density)
        if placed is not None:
            return density, placed
    low, best = 0.0, None
    top = high
    for _ in range(22):
        middle = (low + top) / 2
        placed = attempt(middle)
        if placed is None:
            top = middle
        else:
            low, best = middle, (middle, placed)
    if best is None:
        raise ValueError(f"{len(islands)} islands with {padding} px padding do not fit in {resolution} px")
    if density is not None:
        raise ValueError(
            f"texel_density {density:g} does not fit in {resolution} px; the most that fits is {best[0]:.4g}"
        )
    return best


def island_uvs(uvs, island, place, density, resolution):
    x, y, _width, _height, turned = place
    local = (uvs[island["loops"]] - island["low"]) * island["meters_per_uv"] * density
    if turned:  # a quarter turn, not a mirror, so normals and text keep their handedness
        local = np.stack([island["size"][1] * density - local[:, 1], local[:, 0]], axis=1)
    return (local + (x, y)) / resolution


def rasterize(triangle_sets, resolution):
    """Which island covers each texel centre, and how many texels two faces of the atlas both cover."""
    owner = np.full((resolution, resolution), -1, dtype=np.int32)
    double = 0
    for number_, corners in enumerate(triangle_sets):
        for a, b, c in corners * resolution:
            low = np.maximum(np.floor(np.minimum(np.minimum(a, b), c) - 0.5).astype(int), 0)
            high = np.minimum(np.ceil(np.maximum(np.maximum(a, b), c) + 0.5).astype(int), resolution)
            if (high <= low).any():
                continue
            area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            if abs(area) < 1e-9:
                continue
            xs = np.arange(low[0], high[0])[None, :] + 0.5
            ys = np.arange(low[1], high[1])[:, None] + 0.5
            u = ((b[0] - xs) * (c[1] - ys) - (b[1] - ys) * (c[0] - xs)) / area
            v = ((c[0] - xs) * (a[1] - ys) - (c[1] - ys) * (a[0] - xs)) / area
            inside = (u > 1e-5) & (v > 1e-5) & (1 - u - v > 1e-5)
            patch = owner[low[1] : high[1], low[0] : high[0]]
            double += int((inside & (patch >= 0)).sum())
            patch[inside] = number_
    return owner, double


def safe_mips(owner, levels):
    """How many times the picture can be halved before one texel averages two islands."""
    big = np.iinfo(np.int32).max
    low, high = np.where(owner < 0, big, owner), owner
    safe = 0
    for _ in range(levels):
        if low.shape[0] < 2:
            break
        low = np.minimum(np.minimum(low[::2, ::2], low[1::2, ::2]), np.minimum(low[::2, 1::2], low[1::2, 1::2]))
        high = np.maximum(np.maximum(high[::2, ::2], high[1::2, ::2]), np.maximum(high[::2, 1::2], high[1::2, 1::2]))
        if ((high >= 0) & (low != high)).any():
            break
        safe += 1
    return safe


# --- copies and baking


def make_copy(source, wanted, collection):
    """A copy with its modifiers applied, apart from Armature, and its own mesh."""
    copy = source.copy()
    copy.name = source.name + wanted["suffix"]
    if copy.animation_data:
        copy.animation_data_clear()
    copy.data = source.data.copy()  # keeps every edit below off the source's mesh
    collection.objects.link(copy)
    copy.hide_viewport = copy.hide_render = copy.hide_select = False
    copy.hide_set(False)
    armatures = [(m, m.show_viewport) for m in copy.modifiers if m.type == "ARMATURE"]
    if len(copy.modifiers) > len(armatures):
        for modifier, _shown in armatures:
            modifier.show_viewport = False
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        mesh = bpy.data.meshes.new_from_object(
            copy.evaluated_get(graph), preserve_all_data_layers=True, depsgraph=graph
        )
        old, copy.data = copy.data, mesh
        bpy.data.meshes.remove(old)
        for modifier in [m for m in copy.modifiers if m.type != "ARMATURE"]:
            copy.modifiers.remove(modifier)
        for modifier, shown in armatures:
            modifier.show_viewport = shown
    copy.data.name = copy.name
    copy[TAG] = wanted["name"]
    return copy


def smart_project(copy):
    layer = bpy.context.view_layer
    for obj in list(layer.objects):
        if obj.select_get():
            obj.select_set(False)
    copy.select_set(True)
    layer.objects.active = copy
    if not copy.data.uv_layers:
        copy.data.uv_layers.new(name="UVMap")
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        bpy.ops.mesh.reveal(select=False)
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.01)
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")


def channel_material(source, channel, image):
    """A throwaway material whose light output is one input of the source's shaders, with the bake target active."""
    if source is None or not source.use_nodes or source.node_tree is None:
        material = bpy.data.materials.new("mcp-atlas-bake")
        material.use_nodes = True
        if source is not None:
            shader = next(n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
            shader.inputs["Base Color"].default_value = source.diffuse_color
            shader.inputs["Roughness"].default_value = source.roughness
            shader.inputs["Metallic"].default_value = source.metallic
    else:
        material = source.copy()
    tree = material.node_tree
    if channel in ("base_color", "roughness", "metallic"):
        for node in shaders_of(tree):
            origin = CHANNELS[node.type][channel]
            glow = tree.nodes.new("ShaderNodeEmission")
            glow.inputs["Strength"].default_value = 1.0
            if isinstance(origin, float):
                glow.inputs["Color"].default_value = (origin, origin, origin, 1)
            else:
                socket = node.inputs[origin]
                if socket.links:
                    tree.links.new(socket.links[0].from_socket, glow.inputs["Color"])
                else:
                    value = socket.default_value
                    color = (value, value, value) if isinstance(value, float) else tuple(value)[:3]
                    glow.inputs["Color"].default_value = (*color, 1)
            shader_output = next(s for s in node.outputs if s.type == "SHADER")
            for target in [link.to_socket for link in shader_output.links]:
                tree.links.new(glow.outputs["Emission"], target)
    target = tree.nodes.new("ShaderNodeTexImage")
    target.image = image
    for node in tree.nodes:
        node.select = False
    target.select = True
    tree.nodes.active = target
    return material


def bake_maps(copies, wanted):
    """Bake every map for every copy into one float picture each. Arrays are (row, column, RGBA), bottom row first."""
    scene, layer = bpy.context.scene, bpy.context.view_layer
    resolution = wanted["resolution"]
    settings = scene.render.bake
    pictures = {}
    cancel = globals().get("__cancel_event__")
    others = [(o, o.hide_render) for o in bpy.data.objects]
    saved = {
        "engine": scene.render.engine,
        "cycles": {k: getattr(scene.cycles, k) for k in ("samples", "device", "use_denoising")},
        "bake": {
            k: getattr(settings, k)
            for k in ("use_selected_to_active", "margin", "use_clear", "target", "normal_space")
            if hasattr(settings, k)
        },
        "uv": {o: (o.data.uv_layers.active.name) for o in copies},
    }
    try:
        for obj, _state in others:
            obj.hide_render = True  # nothing else shadows an object's own AO
        scene.render.engine = "CYCLES"
        scene.cycles.device, scene.cycles.use_denoising = "CPU", False
        if hasattr(settings, "target"):
            settings.target = "IMAGE_TEXTURES"
        for channel in wanted["maps"]:
            if cancel is not None and cancel.is_set():
                raise ValueError(f"Cancelled before baking {channel}")
            image = bpy.data.images.new(f"mcp-atlas-{channel}", resolution, resolution, alpha=True, float_buffer=True)
            made = []
            slots = {o: [s.material for s in o.material_slots] for o in copies}
            try:
                image.colorspace_settings.name = "Non-Color"  # values are encoded when the file is written
                image.generated_color = (0, 0, 0, 0)
                scene.cycles.samples = wanted["samples"] if channel == "ao" else 1
                replacements = {}
                for obj in copies:
                    if not obj.data.materials:
                        obj.data.materials.append(None)
                    for slot in obj.material_slots:
                        source = slot.material
                        if source not in replacements:
                            replacements[source] = channel_material(source, channel, image)
                            made.append(replacements[source])
                        slot.material = replacements[source]
                for obj in copies:
                    for other in layer.objects:
                        other.select_set(other == obj)
                    layer.objects.active = obj
                    obj.hide_render = False
                    try:
                        bpy.ops.object.bake(
                            type={"normal": "NORMAL", "ao": "AO"}.get(channel, "EMIT"),
                            use_selected_to_active=False,
                            normal_space="TANGENT",
                            margin=0,
                            use_clear=False,
                        )
                    except RuntimeError as error:
                        raise ValueError(f"Blender could not bake {channel}: {str(error).strip()[:200]}") from None
                    finally:
                        obj.hide_render = True
                flat = np.empty(resolution * resolution * 4, dtype=np.float32)
                image.pixels.foreach_get(flat)
                pictures[channel] = flat.reshape(resolution, resolution, 4)
            finally:
                for obj, materials in slots.items():
                    if not materials and obj.data.materials:
                        obj.data.materials.pop(index=0)
                    for slot, material in zip(obj.material_slots, materials, strict=False):
                        slot.material = material
                for material in made:
                    bpy.data.materials.remove(material)
                bpy.data.images.remove(image)
    finally:
        scene.render.engine = saved["engine"]
        for key, value in saved["cycles"].items():
            setattr(scene.cycles, key, value)
        for key, value in saved["bake"].items():
            setattr(settings, key, value)
        for obj, state in others:
            obj.hide_render = state
    return pictures


def spread(rgb, filled, steps, background):
    """Grow island edges into the padding, then fill the rest, so filtering never meets an unbaked texel."""
    rgb, filled = rgb.copy(), filled.copy()
    for _ in range(steps):
        total = np.zeros_like(rgb)
        count = np.zeros(filled.shape, dtype=np.float32)
        for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            to = tuple(slice(max(d, 0), min(d, 0) or None) for d in (dy, dx))
            origin = tuple(slice(max(-d, 0), min(-d, 0) or None) for d in (dy, dx))
            total[to] += rgb[origin] * filled[origin][..., None]
            count[to] += filled[origin]
        edge = ~filled & (count > 0)
        if not edge.any():
            break
        rgb[edge] = total[edge] / count[edge][:, None]
        filled |= edge
    rgb[~filled] = background if background is not None else rgb[filled].mean(axis=0)
    return rgb


def eight_bit(rgb, color):
    values = np.clip(rgb, 0, 1)
    if color:
        values = np.where(values <= 0.0031308, values * 12.92, 1.055 * np.power(values, 1 / 2.4) - 0.055)
    picture = np.full((*values.shape[:2], 4), 255, dtype=np.uint8)
    picture[..., :3] = np.rint(values * 255).astype(np.uint8)
    return picture[::-1]  # files start at the top row


def occlusion_group():
    """The group Blender's glTF exporter reads occlusion from; its interface API changed in Blender 4.0."""
    group = bpy.data.node_groups.get("glTF Material Output")
    if group is None:
        group = bpy.data.node_groups.new("glTF Material Output", "ShaderNodeTree")
        if hasattr(group, "interface"):
            group.interface.new_socket("Occlusion", in_out="INPUT", socket_type="NodeSocketFloat")
        else:
            group.inputs.new("NodeSocketFloat", "Occlusion")
    return group


def atlas_material(wanted):
    material = bpy.data.materials.new(wanted["name"])
    material.use_nodes = True
    material[TAG] = wanted["name"]
    tree = material.node_tree
    shader = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
    shader.inputs["Metallic"].default_value = 0.0

    def picture(key, row):
        image = bpy.data.images.load(wanted["paths"][key], check_existing=False)
        image.name = os.path.basename(wanted["paths"][key])
        image.colorspace_settings.name = "sRGB" if key == "base_color" else "Non-Color"
        image[TAG] = wanted["name"]
        node = tree.nodes.new("ShaderNodeTexImage")
        node.image, node.location = image, (-700, 300 - 300 * row)
        return node

    def occlusion(socket):
        node = tree.nodes.new("ShaderNodeGroup")
        node.node_tree, node.location = occlusion_group(), (0, -400)
        tree.links.new(socket, node.inputs["Occlusion"])

    for row, key in enumerate(wanted["pictures"]):
        node = picture(key, row)
        if key == "normal":
            convert = tree.nodes.new("ShaderNodeNormalMap")
            convert.location = (-300, 300 - 300 * row)
            tree.links.new(node.outputs["Color"], convert.inputs["Color"])
            tree.links.new(convert.outputs["Normal"], shader.inputs["Normal"])
        elif key == "orm":
            split = tree.nodes.new("ShaderNodeSeparateColor")
            split.location = (-300, 300 - 300 * row)
            tree.links.new(node.outputs["Color"], split.inputs["Color"])
            tree.links.new(split.outputs["Green"], shader.inputs["Roughness"])
            tree.links.new(split.outputs["Blue"], shader.inputs["Metallic"])
            occlusion(split.outputs["Red"])
        elif key == "ao":
            occlusion(node.outputs["Color"])
        else:
            label = {"base_color": "Base Color", "roughness": "Roughness", "metallic": "Metallic"}[key]
            tree.links.new(node.outputs["Color"], shader.inputs[label])
    return material


def remove_atlas(name):
    """Everything an earlier run of this name made, found by its tag."""
    for obj in [o for o in bpy.data.objects if o.get(TAG) == name]:
        mesh = obj.data
        bpy.data.objects.remove(obj)
        if not mesh.users:
            bpy.data.meshes.remove(mesh)
    for kind in ("materials", "images", "collections"):
        for item in [i for i in getattr(bpy.data, kind) if i.get(TAG) == name]:
            getattr(bpy.data, kind).remove(item)


def used_slots(mesh):
    counts = {}
    for polygon in mesh.polygons:
        counts[polygon.material_index] = counts.get(polygon.material_index, 0) + 1
    return counts


def atlas(params):
    if "mcp_output_path" not in globals():
        raise ValueError("This Blender add-on is too old to check output paths; update it to bake")
    wanted = read_arguments(params)
    bpy.context.view_layer.update()
    sources, earlier = find_sources(wanted)
    layer = bpy.context.view_layer
    outside = [o for o in layer.objects if o not in earlier]  # an earlier atlas may be removed below
    kept = [o for o in outside if o.select_get()]
    active = layer.objects.active if layer.objects.active in outside else None
    resolution = wanted["resolution"]
    draws = sum(max(1, len(used_slots(o.data))) for o in sources)
    distinct = {s.material for o in sources for s in o.material_slots if s.material}

    # The new set is built under temporary names, so an earlier one is only removed once this one is complete.
    final_name = wanted["name"]
    working = {**wanted, "name": f"mcp-new-{final_name}"[:63], "suffix": "~new"}
    collection = bpy.data.collections.new(working["name"])
    collection[TAG] = working["name"]
    bpy.context.scene.collection.children.link(collection)
    done = False
    try:
        copies, all_uvs, islands, spans = [], [], [], []
        projected = []
        for source in sources:
            copy = make_copy(source, working, collection)
            copies.append(copy)
            mesh = copy.data
            if len(mesh.polygons) > MAX_FACES:
                raise ValueError(f"'{source.name}' has more than {MAX_FACES} faces")
            if wanted["unwrap"] == "smart" or not mesh.uv_layers:
                projected.append(source.name)
                if mesh.uv_layers:  # materials may still read the old map
                    fresh = mesh.uv_layers.new(name="mcp-smart")
                    if fresh is None:
                        raise ValueError(f"'{source.name}' already has 8 UV maps, Blender's limit")
                    mesh.uv_layers.active = fresh
                smart_project(copy)
            name = mesh.uv_layers.active.name
            try:
                uvs, found = islands_of(mesh, name, copy.matrix_world.to_3x3())
            except ValueError as error:
                raise ValueError(f"'{source.name}': {error}; use unwrap smart") from None
            spans.append((len(islands), len(islands) + len(found)))
            islands += found
            all_uvs.append(uvs)
            if len(islands) > MAX_ISLANDS:
                raise ValueError(f"More than {MAX_ISLANDS} UV islands; unwrap the objects with fewer seams")
        density, places = layout(islands, resolution, wanted["padding"], wanted["texel_density"])

        corners = []
        for copy, uvs, (first, last) in zip(copies, all_uvs, spans, strict=True):
            fresh = np.zeros_like(uvs)
            for index in range(first, last):
                fresh[islands[index]["loops"]] = island_uvs(uvs, islands[index], places[index], density, resolution)
            corners += [fresh[islands[index]["triangles"]] for index in range(first, last)]
            target = copy.data.uv_layers.new(name=UV_NAME, do_init=False)
            if target is None:
                raise ValueError(f"'{copy.name}' already has 8 UV maps, Blender's limit")
            render = next((item.name for item in copy.data.uv_layers if item.active_render), None)
            target.data.foreach_set("uv", fresh.ravel())
            copy.data.uv_layers.active = copy.data.uv_layers[target.name]
            if render is not None:  # materials read the old map while baking
                copy.data.uv_layers[render].active_render = True
        grid = min(resolution, 2048)
        owner, double = rasterize(corners, grid)
        covered = int((owner >= 0).sum())
        if not covered:
            raise ValueError("The islands are smaller than a pixel; raise resolution")
        if double > max(2, 0.002 * covered):
            bad = next(
                (
                    source.name
                    for source, (first, last) in zip(sources, spans, strict=True)
                    if rasterize(corners[first:last], grid)[1] > 2
                ),
                sources[0].name,
            )
            again = wanted["unwrap"] == "smart" or bad in projected
            hint = "mark seams and unwrap it by hand" if again else "use unwrap smart"
            raise ValueError(f"Faces of '{bad}' overlap inside a UV island ({double} pixels); {hint}")
        mips = safe_mips(owner, max(wanted["mip_levels"], 1))

        pictures = bake_maps(copies, wanted)
        filled = {channel: picture[..., 3] > 0.5 for channel, picture in pictures.items()}
        for channel, mask in filled.items():
            if not mask.any():
                raise ValueError(f"Baking {channel} wrote no pixels")
        finished = {
            channel: spread(picture[..., :3], filled[channel], wanted["padding"], BACKGROUND.get(channel))
            for channel, picture in pictures.items()
        }
        encoded = {}
        for key in wanted["pictures"]:
            values = np.stack([finished[c][..., 0] for c in ORM], axis=2) if key == "orm" else finished[key]
            encoded[key] = png_bytes(eight_bit(values, key == "base_color"))

        table = sorted({m.name for m in distinct})
        records, layout_data = [], []
        for source, copy, (first, last) in zip(sources, copies, spans, strict=True):
            faces = used_slots(copy.data)
            listed = []
            slot_ids = {}
            for index in sorted(faces):
                material = copy.material_slots[index].material if index < len(copy.material_slots) else None
                slot_ids[index] = table.index(material.name) if material else -1
                entry = {
                    "id": slot_ids[index],
                    "name": material.name if material else None,
                    "slot": index,
                    "faces": faces[index],
                }
                if material is not None and material.get("mcp_resource"):
                    entry["resource"] = material["mcp_resource"]
                listed.append(entry)
            attribute = copy.data.attributes.new("mcp_source_material", "INT", "FACE")
            attribute.data.foreach_set("value", [slot_ids[p.material_index] for p in copy.data.polygons])
            rects = []
            for island, place in zip(islands[first:last], places[first:last], strict=True):
                x, y, width, height, turned = place
                scale = island["meters_per_uv"] * density / resolution
                rects.append(
                    {
                        "rect": [x, y, width, height],
                        "turned": turned,
                        "source_uv_min": [round(float(v), 6) for v in island["low"]],
                        "uv_scale": round(scale, 8),
                    }
                )
            layout_data.append([source.name, rects])
            records.append(
                {
                    "object": source.name,
                    "copy": source.name + wanted["suffix"],
                    "materials": listed,
                    "unwrapped": source.name in projected,
                    "islands": rects,
                }
            )
        layout_hash = hashlib.sha256(json.dumps([resolution, layout_data], sort_keys=True).encode()).hexdigest()[:32]
        checks = {
            "overlap": {"status": "pass", "texels": double},
            "mips": {
                "status": "pass" if mips >= wanted["mip_levels"] else "warn",
                "safe_levels": mips,
                "wanted": wanted["mip_levels"],
            },
            "budget": {
                "status": "pass" if wanted["budget_mb"] is not None else "not_checked",
                "memory_mb": wanted["memory_mb"],
                "budget_mb": wanted["budget_mb"],
            },
        }
        document = {
            "format": FORMAT,
            "name": final_name,
            "blender_version": bpy.app.version_string,
            "resolution": resolution,
            "padding": wanted["padding"],
            "origin": "rectangles are [left, bottom, width, height] in pixels from the bottom left, as UVs count",
            "texel_density": round(density, 4),
            "layout_hash": layout_hash,
            "maps": wanted["maps"],
            "packing": wanted["packing"],
            "material_ids": table,
            "objects": records,
            "checks": checks,
            "files": [],
        }
        for path in wanted["paths"].values():
            mcp_output_path(path)
        for key, data in encoded.items():
            write_atomic(wanted["paths"][key], data)
            document["files"].append(
                {
                    "map": key,
                    "file": os.path.basename(wanted["paths"][key]),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "color_space": "sRGB" if key == "base_color" else "Non-Color",
                }
            )
        write_atomic(wanted["paths"]["json"], json.dumps(document, indent=1).encode())

        if earlier or bpy.data.collections.get(final_name) or bpy.data.materials.get(final_name):
            remove_atlas(final_name)
        material = atlas_material(wanted)
        for source, copy in zip(sources, copies, strict=True):
            mesh = copy.data
            mesh.materials.clear()
            mesh.materials.append(material)
            mesh.polygons.foreach_set("material_index", [0] * len(mesh.polygons))
            for name in [item.name for item in mesh.uv_layers if item.name != UV_NAME]:
                mesh.uv_layers.remove(mesh.uv_layers[name])
            mesh.uv_layers[UV_NAME].active_render = True
            mesh.update()
            copy.name = mesh.name = source.name + wanted["suffix"]
            copy[TAG] = final_name
        collection.name = final_name
        collection[TAG] = final_name
        done = True
    finally:
        if not done:
            remove_atlas(working["name"])
        layer.update()  # the layer still lists removed objects until then
        for obj in list(layer.objects):
            obj.select_set(any(obj == other for other in kept))
        layer.objects.active = active
        layer.update()

    notes = ["The copies stand on the originals: hide one set"]
    if projected:
        notes.append(f"Unwrapped by angle: {', '.join(projected[:8])}")
    if checks["mips"]["status"] == "warn":
        notes.append("Islands mix at a smaller mip level than asked: raise padding")
    return {
        "status": "warn" if checks["mips"]["status"] == "warn" else "pass",
        "material": material.name,
        "collection": collection.name,
        "copies": [copy.name for copy in copies],
        "texel_density": round(density, 4),
        "coverage": round(covered / grid**2, 4),
        "layout_hash": layout_hash,
        "files": [{**entry, "path": wanted["paths"][entry["map"]]} for entry in document["files"]],
        "manifest": wanted["paths"]["json"],
        "checks": checks,
        "before": {"materials": len(distinct), "draws": draws},
        "after": {"materials": 1, "draws": len(copies)},
        "memory_mb": wanted["memory_mb"],
        "notes": notes,
    }


try:
    __result__ = atlas(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
