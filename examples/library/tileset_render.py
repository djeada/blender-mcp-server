# mcp:include _shared/sprite_io.py
"""Render two materials (or floor pieces) into a pixel tileset with autotile transitions, for top-down or isometric maps.

Both surfaces are rendered straight down at one fixed density, made to repeat without a seam, and combined into every
tile an autotiler needs: 47 blob tiles (edges and corners) or 16 edge tiles, plus plain base tiles and variants. Pieces
such as walls and pillars are rendered at the same scale with their origin recorded. Everything lands in one atlas PNG
with a JSON file, and the seams between tiles that may touch are measured.

Args:
    output_dir (str): Folder for <name>.png and <name>.json; created if missing. Required
    base (dict): The ground around: {material: name} or {object: a floor piece one tile wide}, and id. Required
    over (dict): The terrain drawn on it, the same way. Required
    name (str): File name. Default: tiles
    projection (str): topdown (square tiles) or isometric (2:1 diamonds). Default: topdown
    tile_px (int): Tile width in pixels, 16 to 256, a multiple of 4; an isometric tile is half as high. Default: 32
    tile_size (float): World width of one tile. Default: 2
    set (str): blob47 (edges and corners) or edges16 (edges only: no inner corners). Default: blob47
    edge (dict): Where over meets base: inset (0.05 to 0.35 of a tile), wobble (0 to 0.08), rim and shadow (pixels),
        rim_color ([r, g, b] 0 to 1). Default: 0.2, 0.03, 2, 2, a darker over
    variants (int): Extra full tiles of each terrain with another interior, 0 to 4. Default: 2
    colors (int): Reduce the tiles to one palette of 2 to 64 colours. Default: keep all colours
    pieces (list[str]): Up to 24 objects to render as standing pieces
    piece_turns (int): 1, 2 or 4 quarter turns of every piece. Default: 1
    padding (int): Pixels between tiles, filled by repeating the tile's border, 0 to 8. Default: 2
    samples (int): Cycles samples per pixel, 1 to 1024. Default: 16
    supersample (int): Render this many times larger, then average, 1 to 4. Default: 2
    seed (int): Edge wobble and variants. Default: 0
    preview (dict): {path: .png file, inline: bool, map: rows of '#' (over) and '.' (base)}: a map put together
    on_exists (str): error or replace. Default: error

Result:
    image, data (paths), tile (width, height), projection, set, tiles and pieces (counts), columns, pixels_per_unit,
    checks (ok, seams, wrap, coverage), preview and notes. <name>.json (format blender-mcp-tileset/1) holds each
    tile's region, neighbour mask and terrain, and each piece's region and anchor.

Rendered with Cycles on the CPU with a fixed seed: the same scene gives the same bytes. The scene is put back as it was.
Invalid input returns {"recipe_error": reason} and writes nothing.
"""

import base64
import contextlib
import json
import math
import os
import re
import tempfile

import bpy
import numpy as np
from mathutils import Matrix, Vector

FORMAT = "blender-mcp-tileset/1"
SIDES = ("N", "E", "S", "W")
AROUND = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")  # bit k of a blob mask
STEP = {
    "N": (0, -1),
    "NE": (1, -1),
    "E": (1, 0),
    "SE": (1, 1),
    "S": (0, 1),
    "SW": (-1, 1),
    "W": (-1, 0),
    "NW": (-1, -1),
}
CORNERS = {"NE": ("N", "E"), "SE": ("S", "E"), "SW": ("S", "W"), "NW": ("N", "W")}
MARGIN = 0.25  # how much further than the tile a material is rendered, to blend its ends together
COLUMNS = 8
INLINE_MAX_BYTES = 3_000_000
MAP = (
    "..............",
    "..####...##...",
    ".######.####..",
    ".######..###..",
    ".##..######...",
    ".##..####.....",
    ".########..#..",
    "...###........",
    "..............",
)
KNOWN = {
    "output_dir",
    "base",
    "over",
    "name",
    "projection",
    "tile_px",
    "tile_size",
    "set",
    "edge",
    "variants",
    "colors",
    "pieces",
    "piece_turns",
    "padding",
    "samples",
    "supersample",
    "seed",
    "preview",
    "on_exists",
}


def surface(value, key):
    if not isinstance(value, dict) or set(value) - {"material", "object", "id"}:
        raise ValueError(f"'{key}' takes a material or an object, and id")
    if ("material" in value) == ("object" in value):
        raise ValueError(f"'{key}' needs a material or an object, not both")
    kind = "material" if "material" in value else "object"
    item = (bpy.data.materials if kind == "material" else bpy.data.objects).get(str(value[kind]))
    if item is None:
        raise ValueError(f"No {kind} named {value[kind]!r}")
    if kind == "object" and item.type != "MESH":
        raise ValueError(f"{item.name!r} is not a mesh")
    label = value.get("id") or re.sub(r"[^a-z0-9]+", "_", item.name.lower()).strip("_") or key
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", str(label)):
        raise ValueError(f"'{key}.id' must be 1 to 40 letters, digits, _ or -")
    return {"kind": kind, "item": item, "id": label}


def read_arguments(args):
    if unknown := sorted(set(args) - KNOWN):
        raise ValueError(f"Unknown argument: {unknown[0]}")
    output = args.get("output_dir")
    if not isinstance(output, str) or not os.path.isabs(output):
        raise ValueError("'output_dir' must be an absolute folder path")
    if os.path.exists(output) and not os.path.isdir(output):
        raise ValueError(f"'output_dir' exists and is not a folder: {output}")
    name = args.get("name", "tiles")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise ValueError("'name' must be 1 to 64 letters, digits, _ or -")
    for key in ("base", "over"):
        if key not in args:
            raise ValueError(f"'{key}' is required: {{material: name}} or {{object: name}}")
    wanted = {"output_dir": checked_path(output), "name": name}
    wanted["base"], wanted["over"] = surface(args["base"], "base"), surface(args["over"], "over")
    if wanted["base"]["id"] == wanted["over"]["id"]:
        raise ValueError("'base' and 'over' need different ids")
    for key, default, options in (
        ("projection", "topdown", ("topdown", "isometric")),
        ("set", "blob47", ("blob47", "edges16")),
        ("on_exists", "error", ("error", "replace")),
    ):
        wanted[key] = args.get(key, default)
        if wanted[key] not in options:
            raise ValueError(f"'{key}' must be {' or '.join(options)}")
    wanted["px"] = whole(args.get("tile_px", 32), "tile_px", 16, 256)
    if wanted["px"] % 4:
        raise ValueError("'tile_px' must be a multiple of 4, so tiles meet on whole pixels")
    wanted["size"] = number(args.get("tile_size", 2), "tile_size", 0.05, 1000)
    for spec in (wanted["base"], wanted["over"]):
        if spec["kind"] == "object":
            wide = [spec["item"].bound_box[6][i] - spec["item"].bound_box[0][i] for i in range(2)]
            if any(abs(value / wanted["size"] - 1) > 0.05 for value in wide):
                raise ValueError(
                    f"{spec['item'].name!r} is {wide[0]:.2f} x {wide[1]:.2f}, not one tile of {wanted['size']:g}: "
                    "its copies would not meet. Set tile_size to its size"
                )
    edge = args.get("edge") or {}
    if not isinstance(edge, dict) or set(edge) - {"inset", "wobble", "rim", "shadow", "rim_color"}:
        raise ValueError("'edge' takes inset, wobble, rim, shadow and rim_color")
    wanted["inset"] = number(edge.get("inset", 0.2), "edge.inset", 0.05, 0.35)
    wanted["wobble"] = number(edge.get("wobble", 0.03), "edge.wobble", 0, 0.08)
    wanted["rim"] = number(edge.get("rim", 2), "edge.rim", 0, 16)
    wanted["shadow"] = number(edge.get("shadow", 2), "edge.shadow", 0, 16)
    if wanted["wobble"] * 1.5 > wanted["inset"] or wanted["shadow"] / wanted["px"] > wanted["inset"] * 0.8:
        raise ValueError("'edge.inset' is too small for that wobble or shadow: the edge would cross into the next tile")
    color = edge.get("rim_color")
    if color is not None and (not isinstance(color, (list, tuple)) or len(color) != 3):
        raise ValueError("'edge.rim_color' must be three numbers from 0 to 1")
    wanted["rim_color"] = [number(c, "edge.rim_color", 0, 1) for c in color] if color is not None else None
    wanted["variants"] = whole(args.get("variants", 2), "variants", 0, 4)
    wanted["colors"] = whole(args["colors"], "colors", 2, 64) if args.get("colors") is not None else None
    pieces = args.get("pieces") or []
    if not isinstance(pieces, list) or len(pieces) > 24 or len(set(pieces)) != len(pieces):
        raise ValueError("'pieces' must list up to 24 different objects")
    for piece in pieces:
        found = bpy.data.objects.get(str(piece))
        if found is None or found.type != "MESH":
            raise ValueError(f"No mesh object named {piece!r} to render as a piece")
    wanted["pieces"] = pieces
    wanted["turns"] = whole(args.get("piece_turns", 1), "piece_turns", 1, 4)
    if wanted["turns"] == 3:
        raise ValueError("'piece_turns' must be 1, 2 or 4")
    wanted["padding"] = whole(args.get("padding", 2), "padding", 0, 8)
    wanted["samples"] = whole(args.get("samples", 16), "samples", 1, 1024)
    wanted["super"] = whole(args.get("supersample", 2), "supersample", 1, 4)
    wanted["seed"] = whole(args.get("seed", 0), "seed", 0, 2**31 - 1)
    preview = args.get("preview")
    if preview is not None:
        if not isinstance(preview, dict) or set(preview) - {"path", "inline", "map"}:
            raise ValueError("'preview' takes path, inline and map")
        path = preview.get("path")
        if path is not None and (not isinstance(path, str) or not os.path.isabs(path) or not path.endswith(".png")):
            raise ValueError("'preview.path' must be an absolute .png path")
        rows = preview.get("map") or MAP
        if (
            not 1 <= len(rows) <= 40
            or not 1 <= len(rows[0]) <= 60
            or any(not isinstance(row, str) or len(row) != len(rows[0]) or set(row) - {"#", "."} for row in rows)
        ):
            raise ValueError("'preview.map' must be up to 40 equally long rows (up to 60) of '#' and '.'")
        wanted["preview"] = {"path": path, "inline": bool(preview.get("inline", path is None)), "map": list(rows)}
    else:
        wanted["preview"] = None
    return wanted


# --- which tiles there are


def blob_masks():
    """The 47 neighbour sets that look different: a corner only counts when both sides beside it are there."""
    found = set()
    for value in range(256):
        have = {name for bit, name in enumerate(AROUND) if value >> bit & 1}
        have -= {corner for corner, sides in CORNERS.items() if not set(sides) <= have}
        found.add(sum(1 << AROUND.index(name) for name in have))
    return sorted(found)


def names_of(mask, kind):
    order = AROUND if kind == "blob47" else SIDES
    return [name for bit, name in enumerate(order) if mask >> bit & 1]


def reduce_neighbours(have, kind):
    """The mask of the tile to draw for a set of neighbours that hold the same terrain."""
    if kind == "edges16":
        return sum(1 << bit for bit, name in enumerate(SIDES) if name in have)
    return sum(
        1 << bit
        for bit, name in enumerate(AROUND)
        if name in have and (name not in CORNERS or set(CORNERS[name]) <= set(have))
    )


# --- drawing one tile (rows run from north to south)


def smooth_min(a, b, k):
    h = np.clip(0.5 + 0.5 * (b - a) / k, 0, 1)
    return b + (a - b) * h - k * h * (1 - h)


def coverage(neighbours, side, wanted):
    """Signed distance to the edge of the over terrain, in tiles: positive inside it. It agrees along shared borders."""
    centre = (np.arange(side) + 0.5) / side
    x, y = np.meshgrid(centre, centre)
    inset, wobble = wanted["inset"], wanted["wobble"]
    rng = np.random.RandomState(wanted["seed"])
    waves = rng.uniform(0, 2 * math.pi, (4, 3))

    def wave(t, which):  # nothing at either end, so an edge leaves the tile where the next one picks it up
        window = np.clip(np.minimum(t, 1 - t) * 5, 0, 1)
        window = window * window * (3 - 2 * window)
        total = sum(np.sin(2 * math.pi * (k + 2) * t + waves[which][k]) / (k + 1) for k in range(3))
        return wobble * window * total / 1.6

    distances = {"N": y - inset - wave(x, 0), "S": 1 - y - inset - wave(x, 2)}
    distances.update(W=x - inset - wave(y, 3), E=1 - x - inset - wave(y, 1))
    field = np.full((side, side), 1.0)
    round_out = min(inset * 0.9, 0.16)
    for name in SIDES:
        if name not in neighbours:
            field = smooth_min(field, distances[name], round_out)
    for corner, (a, b) in CORNERS.items():
        if a in neighbours and b in neighbours and corner not in neighbours:
            near_a = (y if a == "N" else 1 - y) - inset
            near_b = (x if b == "W" else 1 - x) - inset
            notch = -smooth_min(-near_a, -near_b, round_out * 0.6)
            field = np.minimum(field, notch)
    return field


def draw_tile(base, over, field, wanted):
    """Blend the two repeating pictures by the field, with a rim lit from the top left and a shadow on the base."""
    side = base.shape[0]
    distance = field * wanted["px"]  # in pixels of the finished tile
    inside = distance >= 0
    result = np.where(inside[..., None], over, base).astype(np.float64)
    if wanted["rim"] > 0:
        gy, gx = np.gradient(field)
        length = np.maximum(np.hypot(gx, gy), 1e-9)
        light = (gx + gy) / length / math.sqrt(2)  # 1 on edges facing the top left
        rim = np.array(wanted["rim_color"]) * 255 if wanted["rim_color"] else over.reshape(-1, 3).mean(0) * 0.42
        near = inside & (distance < wanted["rim"])
        shade = (rim[None, None, :] * (1 + 0.55 * light[..., None])).clip(0, 255)
        fade = 0.85 * (1 - distance / wanted["rim"])
        weight = np.where(near, np.maximum(fade, 0.35), 0)[..., None]
        result = result * (1 - weight) + shade * weight
    if wanted["shadow"] > 0:
        near = ~inside & (distance > -wanted["shadow"])
        result = np.where(near[..., None], result * 0.62, result)
    return np.rint(result.clip(0, 255)).astype(np.uint8).reshape(side, side, 3)


def to_diamond(tile, width):
    """A square picture onto a 2:1 diamond. Integer tests on pixel centres, so neighbours share no pixel and miss none."""
    height = width // 2
    side = tile.shape[0]
    x, y = np.meshgrid(np.arange(width) * 2 + 1, np.arange(height) * 2 + 1)
    # u runs down to the right and v down to the left, in units of 1 / (4 * height)
    u, v = x + 2 * y - 2 * height, 2 * y - x + 2 * height
    scale = 4 * height
    inside = (u >= 0) & (u < scale) & (v >= 0) & (v < scale)
    out = np.zeros((height, width, 4), dtype=np.uint8)
    column, row = np.clip(u * side // scale, 0, side - 1), np.clip(v * side // scale, 0, side - 1)
    out[inside, :3] = tile[row[inside], column[inside]]
    out[inside, 3] = 255
    return out


def repeating(patch, side):
    """Cut a tile out of a larger picture and blend its start into what lies past its end, so it wraps exactly."""
    margin = round(side * MARGIN)
    result = patch.astype(np.float64)
    for axis in (0, 1):
        result = np.moveaxis(result, axis, 0)
        tile = result[:side].copy()
        weight = (np.arange(margin) + 0.5) / margin
        weight = (weight * weight * (3 - 2 * weight)).reshape(-1, *([1] * (tile.ndim - 1)))
        tile[:margin] = tile[:margin] * weight + result[side : side + margin] * (1 - weight)
        result = np.moveaxis(tile, 0, axis)
    return np.rint(result.clip(0, 255)).astype(np.uint8)


def vary(tile, patch, side):
    """The same border with another interior, so it can stand anywhere the plain tile can."""
    centre = (np.arange(side) + 0.5) / side
    ramp = np.clip((np.minimum(centre, 1 - centre) - 0.06) * 5, 0, 1)
    weight = np.minimum.outer(ramp, ramp)[..., None]
    return np.rint(tile * (1 - weight) + patch * weight).astype(np.uint8)


def make_palette(pixels, count):
    """Median cut on the distinct colours, weighted by how often they occur. No randomness."""
    colors, times = np.unique(pixels.reshape(-1, 3), axis=0, return_counts=True)
    boxes = [np.arange(len(colors))]
    while len(boxes) < count:
        spreads = [np.ptp(colors[box], axis=0).max() * math.sqrt(times[box].sum()) for box in boxes]
        pick = int(np.argmax(spreads))
        if spreads[pick] == 0:
            break
        box = boxes.pop(pick)
        axis = int(np.argmax(np.ptp(colors[box], axis=0)))
        box = box[np.argsort(colors[box][:, axis], kind="stable")]
        half = int(np.searchsorted(np.cumsum(times[box]), times[box].sum() / 2)) + 1
        half = min(max(half, 1), len(box) - 1)
        boxes += [box[:half], box[half:]]
    return np.array([np.rint(np.average(colors[box], axis=0, weights=times[box])) for box in boxes], dtype=np.uint8)


def nearest(picture, palette):
    flat = picture.reshape(-1, 3)
    colors, back = np.unique(flat, axis=0, return_inverse=True)
    gaps = ((colors[:, None, :].astype(np.int32) - palette[None].astype(np.int32)) ** 2).sum(2)
    return palette[np.argmin(gaps, axis=1)][back.reshape(-1)].reshape(picture.shape)


# --- rendering


class Stage:
    """A scene of its own for the pictures, removed afterwards, so the user's scene is never touched."""

    def __init__(self, wanted):
        self.scene = scene = bpy.data.scenes.new("TilesetStage")
        self.samples = wanted["samples"]
        render = scene.render
        render.engine = "CYCLES"
        render.film_transparent = True
        render.resolution_percentage = 100
        render.dither_intensity = 0.0
        render.image_settings.file_format = "PNG"
        render.image_settings.color_mode = "RGBA"
        render.image_settings.color_depth = "8"
        scene.view_settings.view_transform = "Standard"
        cycles = scene.cycles
        cycles.device, cycles.samples, cycles.use_denoising = "CPU", self.samples, False
        cycles.use_adaptive_sampling, cycles.seed = False, 0
        self.world = bpy.data.worlds.new("TilesetWorld")
        self.world.use_nodes = True
        background = next(node for node in self.world.node_tree.nodes if node.type == "BACKGROUND")
        background.inputs[0].default_value = (0.86, 0.93, 1.0, 1)
        background.inputs[1].default_value = 0.75
        scene.world = self.world
        self.lamp_data = bpy.data.lights.new("TilesetKey", "SUN")
        self.lamp_data.energy, self.lamp_data.angle = 2.6, 0.05
        self.lamp = bpy.data.objects.new("TilesetKey", self.lamp_data)
        self.lamp.rotation_euler = Vector((0.5, -0.5, -0.75)).to_track_quat("-Z", "Y").to_euler()
        self.camera_data = bpy.data.cameras.new("TilesetCam")
        self.camera_data.type = "ORTHO"
        self.camera = bpy.data.objects.new("TilesetCam", self.camera_data)
        for item in (self.lamp, self.camera):
            scene.collection.objects.link(item)
        scene.camera = self.camera
        self.made = []

    def close(self):
        for item, mesh in self.made:
            bpy.data.objects.remove(item)
            if mesh is not None:
                bpy.data.meshes.remove(mesh)
        bpy.data.scenes.remove(self.scene)
        bpy.data.objects.remove(self.lamp)
        bpy.data.lights.remove(self.lamp_data)
        bpy.data.objects.remove(self.camera)
        bpy.data.cameras.remove(self.camera_data)
        bpy.data.worlds.remove(self.world)

    def show(self, data, matrix=None, own=None):
        item = bpy.data.objects.new("TilesetItem", data)
        if matrix is not None:
            item.matrix_world = matrix
        self.scene.collection.objects.link(item)
        self.made.append((item, own))
        return item

    def clear(self):
        for item, mesh in self.made:
            bpy.data.objects.remove(item)
            if mesh is not None:
                bpy.data.meshes.remove(mesh)
        self.made.clear()

    def shoot(self, width, height, folder, factor):
        """Render, then average blocks of factor x factor pixels, weighting colour by alpha."""
        render = self.scene.render
        render.resolution_x, render.resolution_y = width * factor, height * factor
        self.camera_data.ortho_scale = max(width, height) / self.density
        descriptor, path = tempfile.mkstemp(prefix=".tile-", suffix=".png", dir=folder)
        os.close(descriptor)
        try:
            with bpy.context.temp_override(scene=self.scene, view_layer=self.scene.view_layers[0]):
                mcp_render_image()
            bpy.data.images["Render Result"].save_render(path, scene=self.scene)
            picture = blender_rgba(bpy, path).astype(np.float64)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
        blocks = picture.reshape(height, factor, width, factor, 4)
        alpha = blocks[..., 3:].sum((1, 3))
        color = (blocks[..., :3] * blocks[..., 3:]).sum((1, 3)) / np.maximum(alpha, 1)
        return np.rint(np.concatenate([color, alpha / factor**2], axis=2)).astype(np.uint8)


def render_surface(stage, spec, wanted, side, folder):
    """The repeating picture of one terrain and the wider picture its variants are cut from."""
    size = wanted["size"]
    stage.clear()
    stage.density = side / size
    wide = side + round(side * MARGIN) if spec["kind"] == "material" else side
    if spec["kind"] == "material":
        reach = size * 3
        mesh = bpy.data.meshes.new("TilesetPatch")
        mesh.from_pydata(
            [(-reach, -reach, 0), (reach, -reach, 0), (reach, reach, 0), (-reach, reach, 0)], [], [(0, 1, 2, 3)]
        )
        layer = mesh.uv_layers.new(name="UVMap")
        for loop, corner in zip(layer.data, ((-3, -3), (3, -3), (3, 3), (-3, 3)), strict=True):
            loop.uv = corner
        mesh.materials.append(spec["item"])
        stage.show(mesh, None, mesh)
    else:
        for x in (-1, 0, 1):  # its neighbours are there too, so light at the border is the light of a laid floor
            for y in (-1, 0, 1):
                stage.show(spec["item"].data, Matrix.Translation((x * size, y * size, 0)))
    offset = (wide - side) / 2 / stage.density
    views, moves = [], [(0, 0)]
    if spec["kind"] == "material":
        moves += [(1.31 * size, 0.87 * size * (k + 1) / 2) for k in range(wanted["variants"])]
    for dx, dy in moves:
        stage.camera.location = (offset + dx, -offset + dy, 50)
        stage.camera.rotation_euler = (0, 0, 0)
        views.append(stage.shoot(wide, wide, folder, wanted["super"])[..., :3])
    if spec["kind"] == "object":
        turned = [np.rot90(views[0], k) for k in (1, 2, 3)]
        return views[0], [vary(views[0], turned[k % 3], side) for k in range(wanted["variants"])]
    tile = repeating(views[0], side)
    return tile, [vary(tile, view[:side, :side], side) for view in views[1:]]


def render_pieces(stage, wanted, folder):
    """Standing pieces at the tiles' scale. Isometric ones are seen from 30 degrees up, as a 2:1 diamond needs."""
    iso = wanted["projection"] == "isometric"
    density = wanted["px"] / (wanted["size"] * (math.sqrt(2) if iso else 1))
    if iso:  # from the south-east: a step east on the map goes down-right, a step south down-left
        away = Vector((math.cos(math.radians(30)) / math.sqrt(2), -math.cos(math.radians(30)) / math.sqrt(2), 0.5))
    else:  # seen from the front at 45 degrees, so a wall shows its face and its top
        away = Vector((0, -math.sqrt(0.5), math.sqrt(0.5)))
    turn = (-away).to_track_quat("-Z", "Y").to_matrix()
    right, up = turn.col[0], turn.col[1]
    result = []
    for name in wanted["pieces"]:
        source = bpy.data.objects[name]
        for k in range(wanted["turns"]):
            stage.clear()
            stage.density = density
            spin = Matrix.Rotation(k * math.pi / 2, 4, "Z")
            stage.show(source.data, spin)
            points = [spin @ Vector(corner) for corner in source.bound_box]
            across, height = [p.dot(right) * density for p in points], [p.dot(up) * density for p in points]
            left, top = math.floor(min(across)) - 2, math.ceil(max(height)) + 2
            width, tall = math.ceil(max(across)) + 2 - left, top - (math.floor(min(height)) - 2)
            width, tall = width + width % 2, tall + tall % 2
            if max(width, tall) > 1024:
                raise ValueError(f"{name!r} would be {width} x {tall} pixels; lower tile_px or raise tile_size")
            middle = right * ((left + width / 2) / density) + up * ((top - tall / 2) / density)
            stage.camera.location = middle + away * 200
            stage.camera.rotation_euler = turn.to_euler()
            stage.camera_data.clip_end = 1000
            picture = stage.shoot(width, tall, folder, wanted["super"])
            picture[..., 3] = np.where(picture[..., 3] >= 128, 255, 0)
            picture[picture[..., 3] == 0] = 0
            if not picture[..., 3].any():
                raise ValueError(f"{name!r} rendered as nothing")
            result.append({"name": name, "turn": k * 90, "picture": picture, "anchor": [-left, top]})
    return result


# --- checks


def step(a, b):
    return float(np.abs(a.astype(np.float64) - b.astype(np.float64)).mean())


def check_seams(tiles, kind):
    """Every pair of tiles that may touch, compared along the shared border.

    `mismatch` is the share of border pixels where one side is over and the other base. `ratio` is the colour step
    across the border over the largest step between neighbouring lines inside the same two tiles; about 1 is invisible."""
    by_mask = {item["mask"]: item for item in tiles if item["terrain"] == "over" and not item["variant"]}
    worst = {"mismatch": 0.0, "ratio": 0.0, "pair": None}
    pairs = failed = 0
    for mask_one, mask_two, axis in touching_pairs(kind):
        one, two = by_mask[mask_one], by_mask[mask_two]
        pairs += 1
        first, second = np.moveaxis(one["square"], axis, 0), np.moveaxis(two["square"], axis, 0)
        side_a = np.moveaxis(one["field"], axis, 0)[-1] >= 0
        side_b = np.moveaxis(two["field"], axis, 0)[0] >= 0
        mismatch = float((side_a != side_b).mean())
        inside = [step(first[-k - 1], first[-k]) for k in range(1, 7)]
        inside += [step(second[k], second[k + 1]) for k in range(6)]
        ratio = step(first[-1], second[0]) / max(max(inside), 1.0)
        failed += mismatch > 0.05 or ratio > 1.6
        if ratio > worst["ratio"] or mismatch > worst["mismatch"]:
            worst = {
                "mismatch": round(max(worst["mismatch"], mismatch), 4),
                "ratio": round(max(worst["ratio"], ratio), 3),
                "pair": [one["id"], two["id"], "horizontal" if axis else "vertical"],
            }
    return {"pairs": pairs, "failed": failed, "worst": worst, "limits": {"mismatch": 0.05, "ratio": 1.6}}


def full_neighbours(have, kind):
    have = set(have)
    if kind == "edges16":  # an edge set cannot say what the corners are: it draws them as filled
        have |= {corner for corner, sides in CORNERS.items() if set(sides) <= have}
    return have


def touching_pairs(kind):
    """Every (mask, mask, axis) that can stand side by side, from all fillings of the ten cells around two tiles."""
    cells = [(x, y) for y in (-1, 0, 1) for x in (-1, 0, 1, 2) if (x, y) not in ((0, 0), (1, 0))]
    found = set()
    for axis in (0, 1):  # axis 1: the second tile is east; axis 0: it is south, with x and y swapped
        for value in range(1 << len(cells)):
            solid = {(0, 0), (1, 0)} | {cell for bit, cell in enumerate(cells) if value >> bit & 1}
            around = []
            for start in (0, 1):
                have = set()
                for name, (dx, dy) in STEP.items():
                    if ((start + dx, dy) if axis else (start + dy, dx)) in solid:
                        have.add(name)
                around.append(have)
            if kind == "edges16" and any(full_neighbours(have, kind) != have for have in around):
                continue  # it draws every inner corner as filled, so only maps without them are drawn right
            found.add((*(reduce_neighbours(have, kind) for have in around), axis))
    return sorted(found)


def wrap_ratio(tile):
    """The colour step from a terrain's last line back to its first, over the largest step inside it."""
    worst = 0.0
    for axis in (0, 1):
        lines = np.moveaxis(tile, axis, 0)
        inside = max(step(lines[k], lines[k + 1]) for k in range(len(lines) - 1))
        worst = max(worst, step(lines[-1], lines[0]) / max(inside, 1.0))
    return round(worst, 3)


# --- putting it together


def assemble(rows, tiles, wanted, tile_w, tile_h):
    """Draw a map of '#' and '.' the way an engine would, and count pixels no tile, or more than one, filled."""
    kind, seed = wanted["set"], np.random.RandomState(wanted["seed"])
    by_mask = {item["mask"]: item for item in tiles if item["terrain"] == "over" and not item["variant"]}
    plain = {t: [item for item in tiles if item["terrain"] == t and item["full"]] for t in ("base", "over")}
    height, width = len(rows), len(rows[0])
    iso = wanted["projection"] == "isometric"
    if iso:
        canvas = np.zeros(((height + width) * tile_h // 2, (height + width) * tile_w // 2, 4), dtype=np.uint8)
    else:
        canvas = np.zeros((height * tile_h, width * tile_w, 4), dtype=np.uint8)
    drawn = np.zeros(canvas.shape[:2], dtype=np.int32)
    for row in range(height):
        for column in range(width):
            if rows[row][column] == "#":
                have = {
                    name
                    for name, (dx, dy) in STEP.items()
                    if 0 <= row + dy < height and 0 <= column + dx < width and rows[row + dy][column + dx] == "#"
                }
                item = by_mask[reduce_neighbours(have, kind)]
                if item["full"]:
                    item = plain["over"][seed.randint(len(plain["over"]))]
            else:
                item = plain["base"][seed.randint(len(plain["base"]))]
            if iso:
                x, y = (column - row + height - 1) * tile_w // 2, (column + row) * tile_h // 2
            else:
                x, y = column * tile_w, row * tile_h
            solid = item["picture"][..., 3] > 0
            canvas[y : y + tile_h, x : x + tile_w][solid] = item["picture"][solid]
            drawn[y : y + tile_h, x : x + tile_w] += solid
    twice = int((drawn > 1).sum())
    return canvas, {
        "overlapping_pixels": twice,
        "filled_pixels": int((drawn == 1).sum()),
        "expected_pixels": height * width * int((tiles[0]["picture"][..., 3] > 0).sum()),
    }


def pack(tiles, pieces, tile_w, tile_h, padding):
    """Tiles on a grid an engine can cut by numbers, then the pieces in rows below."""
    rows = math.ceil(len(tiles) / COLUMNS)
    cell_w, cell_h = tile_w + padding * 2, tile_h + padding * 2
    width = COLUMNS * cell_w
    for item in pieces:
        width = max(width, item["picture"].shape[1] + 2)
    x, y, line = 1, rows * cell_h + 1, 0
    for item in pieces:
        h, w = item["picture"].shape[:2]
        if x + w + 1 > width:
            x, y, line = 1, y + line + 1, 0
        item["region"] = [x, y, w, h]
        x, line = x + w + 1, max(line, h)
    height = y + line + (1 if pieces else -1)
    atlas = np.zeros((height, width, 4), dtype=np.uint8)
    for index, item in enumerate(tiles):
        row, column = divmod(index, COLUMNS)
        x, y = column * cell_w + padding, row * cell_h + padding
        item["region"], item["cell"] = [x, y, tile_w, tile_h], [column, row]
        picture = item["picture"]
        if padding and picture[..., 3].min() == 255:  # the border again, so filtering never picks up a neighbour
            picture = np.pad(picture, ((padding, padding), (padding, padding), (0, 0)), mode="edge")
            atlas[y - padding : y + tile_h + padding, x - padding : x + tile_w + padding] = picture
        else:
            atlas[y : y + tile_h, x : x + tile_w] = picture
    for item in pieces:
        x, y, w, h = item["region"]
        atlas[y : y + h, x : x + w] = item["picture"]
    return atlas


def tileset_render(args):
    wanted = read_arguments(args)
    iso = wanted["projection"] == "isometric"
    tile_w, tile_h = wanted["px"], wanted["px"] // (2 if iso else 1)
    side = wanted["px"]  # terrains are drawn square at the tile's width, then laid on the diamond
    folder, name = wanted["output_dir"], wanted["name"]
    image_path, data_path = os.path.join(folder, f"{name}.png"), os.path.join(folder, f"{name}.json")
    preview = wanted["preview"] or {}
    targets = [path for path in (image_path, data_path, preview.get("path")) if path]
    check_outputs(targets)
    if wanted["on_exists"] == "error" and (there := [path for path in targets if os.path.exists(path)]):
        raise ValueError(f"{os.path.basename(there[0])} already exists: set on_exists to replace, or change the name")
    largest = round(side * (1 + MARGIN)) * wanted["super"]
    mcp_check_render(largest, largest, 100, frames=2 * (1 + wanted["variants"]))
    os.makedirs(folder, exist_ok=True)

    stage = Stage(wanted)
    try:
        base, base_more = render_surface(stage, wanted["base"], wanted, side, folder)
        over, over_more = render_surface(stage, wanted["over"], wanted, side, folder)
        pieces = render_pieces(stage, wanted, folder)
    finally:
        stage.clear()
        stage.close()

    kind = wanted["set"]
    tiles = []
    full = np.full((side, side), 1.0)

    def add(label, terrain, square, field, neighbours, mask, variant=0, whole_tile=False):
        tiles.append(
            {
                "id": label,
                "terrain": terrain,
                "square": square,
                "field": field,
                "neighbours": neighbours,
                "mask": mask,
                "variant": variant,
                "full": whole_tile,
            }
        )

    everyone = names_of(255 if kind == "blob47" else 15, kind)
    add("base", "base", base, -full, [], None, 0, True)
    for k, picture in enumerate(base_more):
        add(f"base_{k + 1}", "base", picture, -full, [], None, k + 1, True)
    for mask in blob_masks() if kind == "blob47" else range(16):
        have = names_of(mask, kind)
        field = coverage(full_neighbours(have, kind), side, wanted)
        add(
            f"over_{mask}",
            "over",
            draw_tile(base, over, field, wanted),
            field,
            have,
            mask,
            0,
            len(have) == len(everyone),
        )
    for k, picture in enumerate(over_more):
        add(f"over_full_{k + 1}", "over", picture, full, everyone, 255 if kind == "blob47" else 15, k + 1, True)

    if wanted["colors"]:
        opaque = [item["picture"][item["picture"][..., 3] > 0][:, :3] for item in pieces]
        palette = make_palette(
            np.concatenate([*(t["square"].reshape(-1, 3) for t in tiles), *opaque]), wanted["colors"]
        )
        for item in tiles:
            item["square"] = nearest(item["square"], palette)
        for item in pieces:
            solid = item["picture"][..., 3] > 0
            item["picture"][solid, :3] = nearest(item["picture"][solid, :3], palette)
    for item in tiles:
        square = item["square"]
        if iso:
            item["picture"] = to_diamond(square, tile_w)
        else:
            item["picture"] = np.concatenate([square, np.full((side, side, 1), 255, dtype=np.uint8)], axis=2)

    atlas = pack(tiles, pieces, tile_w, tile_h, wanted["padding"])
    rows = preview.get("map") or list(MAP)
    board, cover = assemble(rows, tiles, wanted, tile_w, tile_h)
    cover["ok"] = cover["overlapping_pixels"] == 0 and cover["filled_pixels"] == cover["expected_pixels"]
    seams = check_seams(tiles, kind)
    wrap = {"base": wrap_ratio(base), "over": wrap_ratio(over)}
    checks = {
        "ok": seams["failed"] == 0 and cover["ok"] and max(wrap.values()) <= 1.6,
        "seams": seams,
        "wrap": wrap,
        "coverage": cover,
    }
    density = wanted["px"] / (wanted["size"] * (math.sqrt(2) if iso else 1))
    document = {
        "format": FORMAT,
        "image": os.path.basename(image_path),
        "size": [atlas.shape[1], atlas.shape[0]],
        "tile": [tile_w, tile_h],
        "projection": wanted["projection"],
        "pixels_per_unit": round(density, 6),
        "world_tile": wanted["size"],
        "layout": {"columns": COLUMNS, "margin": wanted["padding"], "separation": wanted["padding"] * 2},
        "set": kind,
        "mask_bits": {name: 1 << bit for bit, name in enumerate(AROUND if kind == "blob47" else SIDES)},
        "terrains": [
            {"id": wanted[key]["id"], "role": key, "source": {wanted[key]["kind"]: wanted[key]["item"].name}}
            for key in ("base", "over")
        ],
        "tiles": [
            {
                "id": item["id"],
                "cell": item["cell"],
                "region": item["region"],
                "terrain": wanted[item["terrain"]]["id"],
                "mask": item["mask"],
                "neighbours": item["neighbours"],
                "variant": item["variant"],
            }
            for item in tiles
        ],
        "pieces": [
            {"object": p["name"], "turn": p["turn"], "region": p["region"], "anchor": p["anchor"]} for p in pieces
        ],
        "checks": checks,
        "blender": bpy.app.version_string,
    }
    write_atomic(image_path, png_bytes(atlas))
    write_atomic(data_path, (json.dumps(document, indent=1) + "\n").encode("utf-8"))
    notes = []
    if kind == "edges16":
        notes.append("edges16 has no inner corners: use blob47 where an L or T of terrain must look right")
    result = {
        "image": image_path,
        "data": data_path,
        "tile": [tile_w, tile_h],
        "projection": wanted["projection"],
        "set": kind,
        "tiles": len(tiles),
        "pieces": len(pieces),
        "columns": COLUMNS,
        "pixels_per_unit": document["pixels_per_unit"],
        "checks": checks,
        "notes": notes,
    }
    if wanted["preview"]:
        data = png_bytes(board)
        shown = {"path": preview["path"], "size": [board.shape[1], board.shape[0]], "map": [len(rows[0]), len(rows)]}
        if preview["path"]:
            os.makedirs(os.path.dirname(preview["path"]), exist_ok=True)
            write_atomic(preview["path"], data)
        if preview["inline"] and len(data) <= INLINE_MAX_BYTES:
            shown["png_base64"] = base64.b64encode(data).decode("ascii")
        result["preview"] = shown
    return result


try:
    __result__ = tileset_render(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
