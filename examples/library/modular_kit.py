"""Build a family of modular level pieces that snap together on one grid: a stone dungeon or a timber village.

Every piece is one mesh whose origin sits on the grid (a floor on the centre of its cell, a wall on the middle of a
cell edge, a corner on a grid point), so placing pieces at multiples of the grid lines them up. Pieces carry sockets
(where they join, which way they face and what may join there) and share one set of materials.

Args:
    name (str): Kit name: the collection, and the start of every piece's name. Default: Kit
    style (str): dungeon (stone blocks, flagstones, arches) or village (plaster, timber, planks, shingles).
        Default: dungeon
    grid (float): Cell size in metres, 1 to 8. Default: 2
    wall_height (float): 1.5 to 8. Default: 3 (dungeon), 2.6 (village)
    thickness (float): Wall thickness, 0.1 to a quarter of the grid. Default: 0.4 (dungeon), 0.24 (village)
    stair_rise (float): Height one stairs piece climbs in one cell. Default: half the grid
    roof_pitch (float): Village: rise over run of the roof, 0.4 to 1.6. Default: 1
    pieces (list[str]): Only these pieces. Default: all of the style
    variants (int): Differently cut versions of floor and wall, 1 to 4, that all fit each other. Default: 3
    materials (dict): Role to material name (wall, trim, floor, wood, roof, metal, glow, glass). A name that exists is
        used as it is; a missing one is created. Default: <name>_<role>
    location (list[float]): Where the row of master pieces stands. Default: [0, 0, 0]
    seed (int): Cuts, tints and small irregularities. Default: 0
    on_exists (str): error, or replace: rebuild the kit's meshes in place, so placed copies follow. Default: error
    discard_edits (bool): Let replace overwrite pieces whose mesh was edited by hand. Default: false

Result:
    kit, collection, style, grid, pieces (name, piece, triangles, size, pivot, sockets), materials (role to name),
    created_materials, triangles (total), validation (ok, dimensions, seams, materials, problems) and notes.

Pieces of the dungeon: floor, wall, corner, door, window, stairs, pillar, torch, barrel, crate. Of the village: floor,
wall, corner, door, window, stairs, pillar, roof, gable, foundation, well, lamp, barrel, crate. Sockets are JSON in each
object's mcp_sockets property: id, position, direction, label and accepts (the labels that may join).
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import hashlib
import json
import math
import random
import re

import bpy
from mathutils import Matrix, Vector

OWNER = "modular-kit"
STYLES = {
    "dungeon": ["floor", "wall", "corner", "door", "window", "stairs", "pillar", "torch", "barrel", "crate"],
    "village": [
        "floor",
        "wall",
        "corner",
        "door",
        "window",
        "stairs",
        "pillar",
        "roof",
        "gable",
        "foundation",
        "well",
        "lamp",
        "barrel",
        "crate",
    ],
}
ROLES = ("wall", "trim", "floor", "wood", "roof", "metal", "glow", "glass")
VARIED = ("floor", "wall")
MAX_PIECE_TRIANGLES = 6000
EPS = 1e-4
KNOWN = {
    "name",
    "style",
    "grid",
    "wall_height",
    "thickness",
    "stair_rise",
    "roof_pitch",
    "pieces",
    "variants",
    "materials",
    "location",
    "seed",
    "on_exists",
    "discard_edits",
}
# What may join what. Two sockets fit when each accepts the other's label.
ACCEPTS = {
    "wall-end": ["wall-end", "wall-post"],
    "wall-post": ["wall-end"],
    "wall-base": ["floor-edge", "stair-low", "stair-high"],
    "floor-edge": ["floor-edge", "wall-base", "stair-low", "stair-high"],
    "stair-low": ["floor-edge", "wall-base"],
    "stair-high": ["floor-edge", "wall-base"],
    "wall-top": ["wall-bottom", "roof-eave"],
    "wall-bottom": ["wall-top", "foundation-top"],
    "foundation-top": ["wall-bottom"],
    "roof-eave": ["wall-top"],
    "roof-ridge": ["roof-ridge"],
    "roof-side": ["roof-side"],
}


def number(params, key, default, low, high):
    value = params.get(key)
    value = default if value is None else value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{key} must be a number from {low:g} to {high:g}")
    return float(value)


class Piece:
    """Collects closed boxes, prisms and lathes with a material role and a tint, then makes one mesh of them."""

    def __init__(self, rng):
        self.rng = rng
        self.vertices, self.faces, self.roles, self.tones = [], [], [], []

    def add(self, points, faces, role, tone=1.0):
        start = len(self.vertices)
        points = [Vector(p) for p in points]
        volume = sum(
            points[face[0]].dot(points[b].cross(points[c]))
            for face in faces
            for b, c in zip(face[1:], face[2:], strict=False)
        )
        self.vertices.extend(tuple(p) for p in points)
        for face in faces:  # every solid is closed: one that measures inside out is turned
            self.faces.append([start + index for index in (face if volume >= 0 else face[::-1])])
            self.roles.append(role)
            self.tones.append(tone)

    def tint(self, spread=0.22):
        return 1.0 + self.rng.uniform(-spread, spread)

    def box(self, low, high, role, bevel=0.0, rough=0.0, tone=None, matrix=None):
        """A box with every edge chamfered; `rough` moves the chamfered corners a little, inwards only."""
        tone = self.tint() if tone is None else tone
        size = [high[i] - low[i] for i in range(3)]
        if min(size) <= 1e-5:
            return
        bevel = min(bevel, min(size) * 0.45)
        if bevel <= 0:
            points = [
                Vector((x, y, z)) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])
            ]
            faces = [[0, 1, 3, 2], [4, 6, 7, 5], [0, 4, 5, 1], [2, 3, 7, 6], [0, 2, 6, 4], [1, 5, 7, 3]]
        else:
            # each corner becomes three points, one on each of the faces that meet there
            points, index = [], {}
            for corner in range(8):
                side = [(corner >> axis) & 1 for axis in range(3)]
                for axis in range(3):
                    point = []
                    for k in range(3):
                        inset = 0.0 if k == axis else bevel + self.rng.uniform(0, rough)
                        point.append(high[k] - inset if side[k] else low[k] + inset)
                    index[(corner, axis)] = len(points)
                    points.append(Vector(point))
            faces = []
            for axis in range(3):
                u, v = (axis + 1) % 3, (axis + 2) % 3
                for value in (0, 1):
                    ring = [(value << axis) | (a << u) | (b << v) for a, b in ((0, 0), (1, 0), (1, 1), (0, 1))]
                    loop = [index[(corner, axis)] for corner in ring]
                    faces.append(loop)
                for a in (0, 1):
                    for b in (0, 1):
                        one = (a << u) | (b << v)
                        two = one | (1 << axis)
                        loop = [index[(one, u)], index[(two, u)], index[(two, v)], index[(one, v)]]
                        faces.append(loop)
            for corner in range(8):
                loop = [index[(corner, axis)] for axis in range(3)]
                faces.append(loop)
            centre = sum(points, Vector()) / len(points)
            for face in faces:  # a chamfered box is convex, so every face must look away from its centre
                a, b, c = (points[index] for index in face[:3])
                if (b - a).cross(c - a).dot(a - centre) < 0:
                    face.reverse()
        if matrix is not None:
            points = [matrix @ p for p in points]
        self.add(points, faces, role, tone)

    def prism(self, outline, y0, y1, role, tone=1.0, matrix=None):
        """An outline in the XZ plane, counter-clockwise seen from -Y, extruded from y0 to y1."""
        count = len(outline)
        points = [Vector((x, y0, z)) for x, z in outline] + [Vector((x, y1, z)) for x, z in outline]
        faces = [list(range(count)), [count + i for i in reversed(range(count))]]
        faces += [[(i + 1) % count, i, count + i, count + (i + 1) % count] for i in range(count)]
        if matrix is not None:
            points = [matrix @ p for p in points]
        self.add(points, faces, role, tone)

    def lathe(self, profile, sides, role, tone=1.0, centre=(0, 0), tones=None, turn=0.0):
        """A closed solid from (radius, z) pairs, bottom to top."""
        points, faces = [], []
        for radius, z in profile:
            for k in range(sides):
                angle = 2 * math.pi * k / sides + turn
                points.append((centre[0] + radius * math.cos(angle), centre[1] + radius * math.sin(angle), z))
        for ring in range(len(profile) - 1):
            for k in range(sides):
                a, b = ring * sides + k, ring * sides + (k + 1) % sides
                faces.append([a, b, b + sides, a + sides])
        start = len(self.faces)
        faces.append(list(reversed(range(sides))))
        faces.append([(len(profile) - 1) * sides + k for k in range(sides)])
        self.add(points, faces, role, tone)
        if tones:
            for ring in range(len(profile) - 1):
                for k in range(sides):
                    self.tones[start + ring * sides + k] = tones[k]

    def mesh(self, name, slots):
        """The mesh, with metre-scaled UVs from each face's main axis and the tint as a colour attribute."""
        used = [role for role in ROLES if role in self.roles]
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(self.vertices, [], self.faces)
        for role in used:
            mesh.materials.append(slots[role])
        mesh.polygons.foreach_set("material_index", [used.index(role) for role in self.roles])
        mesh.update()
        uv = mesh.uv_layers.new(name="UVMap")
        coordinates, colors = [], []
        for polygon, tone in zip(mesh.polygons, self.tones, strict=True):
            normal = polygon.normal
            axis = max(range(3), key=lambda i: abs(normal[i]))
            for vertex in polygon.vertices:
                x, y, z = mesh.vertices[vertex].co
                coordinates += [(y, z), (x, z), (x, y)][axis]
                shade = min(1.0, max(0.0, tone * 0.5))
                colors += [shade, shade, shade, 1.0]
        uv.data.foreach_set("uv", coordinates)
        layer = mesh.color_attributes.new("KitTone", "BYTE_COLOR", "CORNER")
        layer.data.foreach_set("color", colors)
        mesh.validate()
        return mesh


# --- shared shapes


def spans(rng, low, high, target, offset, jitter=0.12):
    """Cut low..high into lengths near `target`; alternate courses start with half a block."""
    count = max(1, round((high - low) / target))
    step = (high - low) / count
    cuts = [low]
    if offset and count > 1:
        cuts += [low + step * (k + 0.5) + rng.uniform(-jitter, jitter) * step for k in range(count)]
    else:
        cuts += [low + step * k + rng.uniform(-jitter, jitter) * step for k in range(1, count)]
    return [*cuts, high]


def arch(width, spring, rise, steps=10):
    """Points of the underside of an arch from the left springing to the right one."""
    return [
        (-width / 2 * math.cos(math.pi * i / steps), spring + rise * math.sin(math.pi * i / steps))
        for i in range(steps + 1)
    ]


def block_wall(piece, spec, opening=None, courses_from=0.0):
    """Coursed stone over a mortar core. `opening` is (half width, bottom, spring, rise) of an arch."""
    g, h, t, rng = spec["grid"], spec["height"], spec["thickness"], piece.rng
    half, core, cap = g / 2, t / 2 - spec["relief"], spec["cap"]
    outline = [(-half, courses_from), (half, courses_from), (half, h - cap), (-half, h - cap)]
    if opening is None:
        piece.prism(outline, -core, core, "trim", 0.55)
    else:
        w, bottom, spring, rise = opening
        w, rise = w + 0.02, rise + 0.02  # behind the dressed stones, never flush with them
        curve = arch(2 * w, spring, rise)
        if bottom > courses_from:
            piece.prism([(-w, 0), (w, 0), (w, bottom), (-w, bottom)], -core, core, "trim", 0.55)
        ring = [(-half, 0), (-w, 0), *curve, (w, 0), (half, 0), (half, h - cap), (-half, h - cap)]
        piece.prism(ring, -core, core, "trim", 0.55)
    rows = max(3, round((h - cap - courses_from) / spec["course"]))
    step = (h - cap - courses_from) / rows
    joint = spec["joint"] / 2
    band = spec["voussoir"]
    for row in range(rows):
        z0, z1 = courses_from + row * step, courses_from + (row + 1) * step
        parts = [(-half, half)]
        if opening is not None and z1 > opening[1] + EPS:
            w, bottom, spring, rise = opening
            wide = w
            if z0 > spring:  # where the course clears the ring of arch stones
                outer = rise + band
                up = (z0 + (z1 - z0) * 0.6 - spring) / outer
                wide = (w + band) * math.sqrt(1 - up**2) if up < 1 else 0
            if wide > 0.02:
                parts = [(-half, -wide), (wide, half)]
        for low, high in parts:
            target = min(spec["block"], g / 2)
            edges = spans(rng, low, high, target, row % 2 == 1 and high - low > target * 1.4)
            for a, b in zip(edges, edges[1:], strict=False):
                out = t / 2 - rng.uniform(0, spec["relief"] * 0.55)
                back = t / 2 - rng.uniform(0, spec["relief"] * 0.55)
                piece.box((a + joint, -out, z0 + joint), (b - joint, back, z1 - joint), "wall", spec["bevel"], 0.012)
    count = max(2, round(g / spec["block"] / 0.8))
    for k in range(count):  # the coping course along the top
        a, b = -half + g * k / count, -half + g * (k + 1) / count
        piece.box((a + joint, -t / 2, h - cap + joint / 2), (b - joint, t / 2, h), "trim", spec["bevel"], 0.008)
    piece.prism(
        [(-half, h - cap), (half, h - cap), (half, h - cap * 0.3), (-half, h - cap * 0.3)], -core, core, "trim", 0.5
    )
    if opening is not None:
        w, bottom, spring, rise = opening
        stones = 9
        for k in range(stones):  # voussoirs, with a larger keystone
            a0, a1 = math.pi * k / stones + 0.018, math.pi * (k + 1) / stones - 0.018
            deep = band * (1.35 if k == stones // 2 else 1.0)
            out = t / 2 + (0.035 if k == stones // 2 else 0.012)
            ring = [
                (-(w * scale + extra) * math.cos(angle), spring + (rise * scale + extra) * math.sin(angle))
                for scale, extra, angle in ((1, 0, a0), (1, 0, a1), (1, deep, a1), (1, deep, a0))
            ]
            piece.prism(ring, -out, out, "trim", piece.tint(0.14))
        rows = max(2, round((spring - bottom) / (spec["course"] * 1.1)))
        for side in (-1, 1):  # jamb stones
            for k in range(rows):
                a, b = bottom + (spring - bottom) * k / rows, bottom + (spring - bottom) * (k + 1) / rows
                wide = band * (1.0 if k % 2 else 0.68)
                x = sorted((side * w, side * (w + wide)))
                piece.box(
                    (x[0], -t / 2 - 0.012, a + joint / 2), (x[1], t / 2 + 0.012, b - joint / 2), "trim", spec["bevel"]
                )


def beam(piece, a, b, width, y0, y1, tone=None):
    """A timber in the XZ plane from a to b."""
    direction = Vector((b[0] - a[0], 0, b[1] - a[1]))
    length = direction.length
    turn = Matrix.Translation((a[0], 0, a[1])) @ Matrix.Rotation(-math.atan2(direction.z, direction.x), 4, "Y")
    tone = piece.tint(0.2) if tone is None else tone
    piece.box((0, y0, -width / 2), (length, y1, width / 2), "wood", 0.012, 0.004, tone, turn)


def timber_wall(piece, spec, opening=None, variant=0):
    """Plaster between timbers on a stone plinth. `opening` is (half width, bottom, top)."""
    g, h, t, rng = spec["grid"], spec["height"], spec["thickness"], piece.rng
    half, plaster, post = g / 2, t / 2 - 0.045, spec["post"]
    base = spec["plinth"]
    door = opening is not None and opening[1] <= 0
    end, over = half - 0.012, h - 0.012  # the posts and the beam make the outer faces
    if opening is None:
        piece.prism([(-end, 0), (end, 0), (end, over), (-end, over)], -plaster, plaster, "wall", piece.tint(0.05))
    else:
        w, bottom, top = opening
        w, top = w + 0.012, top + 0.012
        if not door:
            piece.prism([(-w, 0), (w, 0), (w, bottom), (-w, bottom)], -plaster, plaster, "wall", 1.0)
        ring = [(-end, 0), (-w, 0), (-w, top), (w, top), (w, 0), (end, 0), (end, over), (-end, over)]
        piece.prism(ring, -plaster, plaster, "wall", 1.0)
    for low, high in [(-half, -opening[0]), (opening[0], half)] if door else [(-half, half)]:
        edges = spans(rng, low, high, 0.42, False)
        for a, b in zip(edges, edges[1:], strict=False):
            piece.box((a + 0.008, -t / 2 - 0.02, 0), (b - 0.008, t / 2 + 0.02, base - 0.01), "trim", 0.022, 0.012)
    y0, y1 = -t / 2, t / 2
    for x0, x1 in ((-half, -half + post / 2), (half - post / 2, half)):  # half posts: two walls make a whole one
        piece.box((x0, y0, base), (x1, y1, h), "wood", 0.0, 0.0, 0.95)
    inner = half - post / 2
    piece.box((-inner, y0, h - post), (inner, y1, h), "wood", 0.012, 0.003)
    if door:
        for low, high in ((-inner, -opening[0] - post * 0.8), (opening[0] + post * 0.8, inner)):
            piece.box((low, y0, base), (high, y1, base + post * 0.8), "wood", 0.012, 0.003)
    else:
        piece.box((-inner, y0, base), (inner, y1, base + post * 0.8), "wood", 0.012, 0.003)
    low, high = base + post * 0.8, h - post
    front = (y0 + 0.012, -plaster + 0.02)
    rear = (plaster - 0.02, y1 - 0.012)
    for near, far in (front, rear):
        if opening is not None:
            w, bottom, top = opening
            for side in (-1, 1):
                x = sorted((side * w, side * (w + post * 0.8)))
                piece.box((x[0], near - 0.014, 0 if door else low), (x[1], far, high), "wood", 0.012, 0.003)
            piece.box(
                (-w - post * 0.8, near - 0.02, top), (w + post * 0.8, far, top + post * 0.8), "wood", 0.012, 0.003
            )
            if not door:
                piece.box((-w - post, near - 0.05, bottom - post * 0.7), (w + post, far, bottom), "wood", 0.012, 0.003)
        elif variant % 3 == 0:  # one crossing brace
            beam(piece, (-inner + 0.02, low + 0.04), (inner - 0.02, high - 0.04), post * 0.72, near, far)
        elif variant % 3 == 1:  # a middle post and a rail
            piece.box((-post * 0.4, near, low), (post * 0.4, far, high), "wood", 0.012, 0.003)
            middle = (low + high) / 2
            for a, b in ((-inner, -post * 0.4), (post * 0.4, inner)):
                piece.box((a, near, middle - post * 0.35), (b, far, middle + post * 0.35), "wood", 0.012, 0.003)
        else:  # two braces that lean outwards
            middle = low + (high - low) * 0.62
            piece.box((-post * 0.4, near, low), (post * 0.4, far, high), "wood", 0.012, 0.003)
            for side in (-1, 1):
                beam(piece, (side * post * 0.4, low + 0.03), (side * (inner - 0.03), middle), post * 0.66, near, far)


# --- the pieces: each returns the (min, max) size it promises


def make_floor(piece, spec, variant):
    g, rng, half, deep = spec["grid"], piece.rng, spec["grid"] / 2, spec["slab"]
    if spec["style"] == "village":
        piece.box((-half, -half, -deep), (half, half, -0.035), "wood", 0, 0, 0.35)
        boards = max(4, round(g / 0.24))
        for k in range(boards):
            a, b = -half + g * k / boards, -half + g * (k + 1) / boards
            cuts = [-half, rng.uniform(-half * 0.6, half * 0.6), half]
            for y0, y1 in zip(cuts, cuts[1:], strict=False):
                drop = rng.uniform(0, 0.006)
                piece.box((a + 0.006, y0 + 0.004, -0.045), (b - 0.006, y1 - 0.004, -drop), "floor", 0.008, 0.002)
    else:
        piece.box((-half, -half, -deep), (half, half, -0.045), "trim", 0, 0, 0.45)
        cells = max(2, round(g / 0.62))
        step, taken = g / cells, set()
        for row in range(cells):
            for column in range(cells):
                if (row, column) in taken:
                    continue
                wide = 2 if column + 1 < cells and (row, column + 1) not in taken and rng.random() < 0.4 else 1
                tall = 2 if wide == 1 and row + 1 < cells and rng.random() < 0.35 else 1
                taken |= {(row + r, column + c) for r in range(tall) for c in range(wide)}
                x, y = -half + column * step, -half + row * step
                drop = rng.uniform(0, 0.022)
                piece.box(
                    (x + 0.012, y + 0.012, -0.11),
                    (x + wide * step - 0.012, y + tall * step - 0.012, -drop),
                    "floor",
                    0.022,
                    0.018,
                )
    return (-half, -half, -deep), (half, half, 0)


def wall_box(spec, extra=0.05):
    half, t = spec["grid"] / 2, spec["thickness"] / 2 + extra
    return (-half, -t, 0), (half, t, spec["height"])


def make_wall(piece, spec, variant):
    if spec["style"] == "village":
        timber_wall(piece, spec, None, variant)
    else:
        block_wall(piece, spec)
    return wall_box(spec)


def make_door(piece, spec, variant):
    w, top = spec["door"]
    t = spec["thickness"]
    if spec["style"] == "village":
        timber_wall(piece, spec, (w, 0, top))
        boards = 5  # a closed leaf with iron straps, set back in its frame
        for k in range(boards):
            a, b = -w + 2 * w * k / boards, -w + 2 * w * (k + 1) / boards
            piece.box(
                (a + 0.004, -0.03, 0.015), (b - 0.004, 0.03, top - 0.01), "wood", 0.008, 0.002, piece.tint(0.15) * 1.2
            )
        for z in (top * 0.2, top * 0.78):
            piece.box((-w + 0.03, -0.045, z - 0.035), (w - 0.12, 0.045, z + 0.035), "metal", 0.008)
        piece.box((w - 0.14, -0.085, top * 0.46), (w - 0.09, 0.085, top * 0.46 + 0.16), "metal", 0.012)
        piece.box((-w - 0.06, -t / 2 - 0.05, -0.02), (w + 0.06, t / 2 + 0.05, 0.03), "trim", 0.012)
        low, high = wall_box(spec, 0.07)
        return (low[0], low[1], -0.02), high
    spring, rise = spec["arch"]
    block_wall(piece, spec, (w, 0.0, spring, rise))
    return wall_box(spec)


def make_window(piece, spec, variant):
    t = spec["thickness"]
    if spec["style"] == "village":
        w, bottom, top = spec["window"]
        timber_wall(piece, spec, (w, bottom, top))
        piece.box((-w, -0.012, bottom), (w, 0.012, top), "glass", 0, 0, 1.0)
        for x in (-w / 2, 0, w / 2) if w > 0.4 else (0,):
            piece.box((x - 0.016, -0.03, bottom), (x + 0.016, 0.03, top), "wood", 0.004, 0, 1.0)
        for k in (1, 2):
            z = bottom + (top - bottom) * k / 3
            piece.box((-w, -0.03, z - 0.016), (w, 0.03, z + 0.016), "wood", 0.004, 0, 1.0)
        wide = min(w * 0.95, spec["grid"] / 2 - w - spec["post"] * 0.9)
        for side in (-1, 1):  # open shutters against the wall
            a = side * (w + spec["post"] * 0.75)
            x = sorted((a, a + side * wide))
            piece.box((x[0], -t / 2 - 0.05, bottom + 0.02), (x[1], -t / 2 - 0.01, top), "roof", 0.01, 0, 1.15)
            for z in (bottom + 0.2, top - 0.18):
                piece.box(
                    (x[0] + 0.02, -t / 2 - 0.07, z - 0.04),
                    (x[1] - 0.02, -t / 2 - 0.03, z + 0.04),
                    "roof",
                    0.008,
                    0,
                    0.85,
                )
        return wall_box(spec, 0.09)
    w, bottom, spring, rise = spec["slit"]
    block_wall(piece, spec, (w, bottom, spring, rise))
    top = spring + rise
    bars = 3
    for k in range(bars):
        x = -w + 2 * w * (k + 1) / (bars + 1)
        height = spring + rise * math.sqrt(max(0, 1 - (x / w) ** 2)) + 0.02
        piece.lathe([(0.016, bottom - 0.02), (0.016, height)], 6, "metal", 1.0, (x, 0))
    piece.box((-w, -0.012, (bottom + top) / 2 - 0.015), (w, 0.012, (bottom + top) / 2 + 0.015), "metal", 0)
    return wall_box(spec)


def make_corner(piece, spec, variant):
    h, t = spec["height"], spec["thickness"]
    if spec["style"] == "village":
        s = t / 2 + 0.035
        piece.box((-s - 0.05, -s - 0.05, 0), (s + 0.05, s + 0.05, spec["plinth"] + 0.02), "trim", 0.03, 0.01)
        piece.box((-s, -s, spec["plinth"] + 0.01), (s, s, h), "wood", 0.02, 0.004)
        return (-s - 0.05, -s - 0.05, 0), (s + 0.05, s + 0.05, h)
    s = t / 2 + 0.07
    piece.box((-s + 0.04, -s + 0.04, 0), (s - 0.04, s - 0.04, h), "trim", 0, 0, 0.5)
    rows = max(3, round(h / (spec["course"] * 1.25)))
    for k in range(rows):
        inset = 0.0 if k % 2 else 0.018
        a, b = h * k / rows, h * (k + 1) / rows
        piece.box(
            (-s + inset, -s + inset, a + 0.006), (s - inset, s - inset, b - 0.006), "trim", spec["bevel"] * 1.4, 0.01
        )
    top = h + 0.12
    piece.box((-s - 0.05, -s - 0.05, h), (s + 0.05, s + 0.05, top), "trim", 0.03, 0.006)
    return (-s - 0.05, -s - 0.05, 0), (s + 0.05, s + 0.05, top)


def make_stairs(piece, spec, variant):
    g, rise = spec["grid"], spec["rise"]
    steps = max(2, math.ceil(rise / 0.2 - 1e-6))
    half, wide = g / 2, g / 2
    role = "wood" if spec["style"] == "village" else "floor"
    side = 0.14
    for k in range(steps):
        y0, y1 = -half + g * k / steps, -half + g * (k + 1) / steps
        top = rise * (k + 1) / steps
        piece.box((-wide + side, y0, 0), (wide - side, half, top - 0.05), "trim", 0, 0, 0.6)
        cuts = spans(piece.rng, -wide + side, wide - side, 0.6 * spec["coarse"] if role == "floor" else 3, k % 2 == 1)
        for a, b in zip(cuts, cuts[1:], strict=False):
            nose = 0 if k == 0 else 0.02
            piece.box((a + 0.004, y0 - nose, top - 0.075), (b - 0.004, y1, top), role, 0.016, 0.005)
    for s in (-1, 1):  # stringers that follow the slope
        x = sorted((s * wide, s * (wide - side)))
        lift = rise / steps + 0.06
        outline = [(-half, 0), (half, 0), (half, rise + 0.06), (half - g / steps * 0.5, rise + 0.06), (-half, lift)]
        turn = Matrix(((0, 1, 0, 0), (1, 0, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1)))  # XZ outline to YZ
        piece.prism(outline[::-1], x[0], x[1], "trim", 0.95, turn)
    return (-wide, -half, 0), (wide, half, rise + 0.06)


def make_pillar(piece, spec, variant):
    h = spec["height"]
    if spec["style"] == "village":
        s = 0.1
        piece.box((-0.2, -0.2, 0), (0.2, 0.2, 0.22), "trim", 0.03, 0.01)
        piece.box((-s, -s, 0.2), (s, s, h), "wood", 0.02, 0.004)
        for turn in range(4):
            matrix = Matrix.Rotation(turn * math.pi / 2, 4, "Z")
            angled = matrix @ Matrix.Translation((s * 0.6, 0, h - 0.62)) @ Matrix.Rotation(math.radians(-45), 4, "Y")
            piece.box((0, -0.045, -0.045), (0.72, 0.045, 0.045), "wood", 0.01, 0.002, None, angled)
        return (-0.62, -0.62, 0), (0.62, 0.62, h)
    r = min(0.32, spec["grid"] * 0.16)
    piece.box((-r * 1.6, -r * 1.6, 0), (r * 1.6, r * 1.6, 0.16), "trim", 0.03, 0.008)
    piece.lathe([(r * 1.45, 0.15), (r * 1.45, 0.24), (r * 1.12, 0.36)], 12, "trim", 0.9)
    drums = max(3, round((h - 0.86) / 0.55))
    for k in range(drums):
        a, b = 0.35 + (h - 0.86) * k / drums, 0.35 + (h - 0.86) * (k + 1) / drums
        turn = piece.rng.uniform(0, 0.3)
        profile = [(r * 0.94, a), (r, a + 0.03), (r, b - 0.03), (r * 0.94, b)]
        piece.lathe(profile, 12, "wall", piece.tint(0.16), turn=turn)
    piece.lathe([(r * 1.05, h - 0.52), (r * 1.15, h - 0.42), (r * 1.55, h - 0.18)], 12, "trim", 0.95)
    piece.box((-r * 1.7, -r * 1.7, h - 0.19), (r * 1.7, r * 1.7, h), "trim", 0.03, 0.008)
    return (-r * 1.7, -r * 1.7, 0), (r * 1.7, r * 1.7, h)


def roof_plane(spec):
    """The slope as a matrix: X along the eave, Y up the slope, Z out of it; and the slope's length per cell."""
    g, pitch = spec["grid"], spec["pitch"]
    angle = math.atan(pitch)
    lift = spec["thickness"] / 2 * pitch + 0.01  # clears the outer top edge of the wall under it
    return Matrix.Translation((0, -g / 2, lift)) @ Matrix.Rotation(angle, 4, "X"), g / math.cos(angle)


def shingles(piece, spec, x0, x1, matrix, length, eave):
    rng = piece.rng
    rows = max(4, round((length + eave) / (0.3 * spec["coarse"])))
    step = (length + eave) / rows
    for row in range(rows):
        v = -eave + row * step
        edges = spans(rng, x0, x1, 0.27 * spec["coarse"], row % 2 == 1, 0.1)
        for a, b in zip(edges, edges[1:], strict=False):
            thick = 0.05 + rng.uniform(0, 0.014)
            slip = rng.uniform(0, 0.03) if row else 0
            tilt = matrix @ Matrix.Translation((0, v - slip, 0.05)) @ Matrix.Rotation(-0.1 / spec["coarse"], 4, "X")
            end = min(step * 1.3, length - v + slip)
            piece.box((a + 0.004, 0, 0), (b - 0.004, end, thick), "roof", 0.012, 0.004, None, tilt)


def make_roof(piece, spec, variant):
    g, half = spec["grid"], spec["grid"] / 2
    matrix, length = roof_plane(spec)
    eave = spec["eave"]
    piece.box((-half, -eave, 0), (half, length, 0.05), "wood", 0, 0, 0.6, matrix)
    shingles(piece, spec, -half, half, matrix, length, eave)
    for k in range(max(2, round(g / 0.7))):  # rafter feet under the eave
        x = -half + g * (k + 0.5) / max(2, round(g / 0.7))
        piece.box((x - 0.045, -eave + 0.03, -0.11), (x + 0.045, -spec["thickness"], 0.0), "wood", 0.01, 0, None, matrix)
    top = matrix @ Vector((0, length, 0))
    count = max(3, round(g / 0.36))
    for k in range(count):  # half of the ridge caps; the facing slope brings the other half
        a, b = -half + g * k / count, -half + g * (k + 1) / count
        cap = [
            (top.y - 0.17, top.z - 0.17 * spec["pitch"] + 0.1),
            (top.y, top.z + 0.06),
            (top.y, top.z + 0.17),
            (top.y - 0.19, top.z - 0.19 * spec["pitch"] + 0.18),
        ]
        turn = Matrix(((0, 1, 0, 0), (1, 0, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1)))
        piece.prism(cap, a + 0.003 * (k > 0), b - 0.003 * (k + 1 < count), "roof", piece.tint(0.12) * 0.9, turn)
    low = matrix @ Vector((0, -eave, -0.11))
    return (-half, low.y - 0.15, low.z - 0.15), (half, half, top.z + 0.18)


def make_gable(piece, spec, variant):
    """A triangle over two cells, with the outside on -Y, that closes the end of a two-cell-deep roof."""
    g, pitch, t = spec["grid"], spec["pitch"], spec["thickness"]
    lift = t / 2 * pitch + 0.01
    peak = g * pitch + lift
    plaster = t / 2 - 0.045
    outer = g + t / 2
    piece.prism([(-outer, 0), (outer, 0), (0, peak)], -plaster, plaster, "wall", 1.0)
    post = spec["post"]
    for near, far in ((-t / 2 + 0.012, -plaster + 0.02), (plaster - 0.02, t / 2 - 0.012)):
        piece.box((-g, near, 0), (g, far, post), "wood", 0.012, 0.003)
        piece.box((-post / 2, near - 0.004, post), (post / 2, far, peak - post), "wood", 0.012, 0.003)
        for side in (-1, 1):
            rail = post + (peak - post) * 0.36
            reach = (peak - rail) / pitch - post * 0.6
            x = sorted((side * post / 2, side * reach))
            piece.box((x[0], near, rail - post * 0.35), (x[1], far, rail + post * 0.35), "wood", 0.012, 0.003)
            beam(piece, (side * g * 0.62, post), (side * post * 0.5, rail - post * 0.4), post * 0.62, near + 0.002, far)
    over = 0.3
    for side in (-1, 1):  # the verge: a strip of roof past the wall, with a barge board
        face = Matrix.Scale(-1, 4, (1, 0, 0)) if side > 0 else Matrix.Identity(4)
        angle = math.atan(pitch)
        slope = face @ Matrix.Translation((-g, 0, lift)) @ Matrix.Rotation(-angle, 4, "Y")
        length = g / math.cos(angle)
        piece.box((-spec["eave"], -t / 2 - over, 0), (length, 0, 0.05), "wood", 0, 0, 0.6, slope)
        piece.box(
            (-spec["eave"] - 0.02, -t / 2 - over - 0.045, -0.13), (length, -t / 2 - over, 0.1), "wood", 0, 0, 1.0, slope
        )
        rows = max(4, round((length + spec["eave"]) / (0.3 * spec["coarse"])))
        step = (length + spec["eave"]) / rows
        for row in range(rows):
            u = -spec["eave"] + row * step
            tilt = slope @ Matrix.Translation((u, 0, 0.05)) @ Matrix.Rotation(0.1 / spec["coarse"], 4, "Y")
            end = min(step * 1.3, length - u)
            piece.box((0, -t / 2 - over - 0.02, 0), (end, -0.004, 0.055), "roof", 0.012, 0.004, None, tilt)
    piece.box((-0.1, -t / 2 - over - 0.075, peak - 0.42), (0.1, -t / 2 - over + 0.02, peak + 0.3), "wood", 0.02)
    reach = g + (spec["eave"] + 0.1) * math.cos(math.atan(pitch)) + 0.12
    return (-reach, -t / 2 - over - 0.09, -spec["eave"] * 1.2 - 0.2), (reach, t / 2, peak + 0.32)


def make_foundation(piece, spec, variant):
    half, deep, t = spec["grid"] / 2, 1.6, 0.05
    piece.box((-half, -half, -deep), (half, half, -0.06), "trim", 0, 0, 0.8)
    rows = 4
    for side in range(4):  # one course ring per row so slopes show stone, not a slab
        turn = Matrix.Rotation(side * math.pi / 2, 4, "Z")
        for row in range(rows):
            a, b = -deep + (deep - 0.05) * row / rows, -deep + (deep - 0.05) * (row + 1) / rows
            edges = spans(piece.rng, -half, half, 0.6 * spec["coarse"], row % 2 == 1)
            for x0, x1 in zip(edges, edges[1:], strict=False):
                piece.box(
                    (x0 + 0.01, -half - spec["thickness"] / 2 - t, a + 0.01),
                    (x1 - 0.01, -half + 0.02, b - 0.01),
                    "trim",
                    0.03,
                    0.015,
                    None,
                    turn,
                )
    reach = half + spec["thickness"] / 2 + t
    return (-reach, -reach, -deep), (reach, reach, -0.05)


def make_well(piece, spec, variant):
    ring, stones = 0.85, 11
    for row in range(3):
        for k in range(stones):
            angle = 2 * math.pi * (k + 0.5 * (row % 2)) / stones
            turn = Matrix.Rotation(angle, 4, "Z")
            wide = math.pi * ring / stones - 0.012
            z = row * 0.26
            piece.box((ring - 0.17, -wide, z + 0.006), (ring + 0.1, wide, z + 0.254), "trim", 0.03, 0.012, None, turn)
    for k in range(stones):
        turn = Matrix.Rotation(2 * math.pi * k / stones, 4, "Z")
        wide = math.pi * (ring + 0.06) / stones - 0.006
        piece.box((ring - 0.22, -wide, 0.785), (ring + 0.16, wide, 0.885), "trim", 0.025, 0.006, None, turn)
    piece.lathe([(ring - 0.15, 0.0), (ring - 0.15, 0.42)], 14, "metal", 0.4)  # dark water
    for side in (-1, 1):
        piece.box((side * 0.92 - 0.07, -0.07, 0.6), (side * 0.92 + 0.07, 0.07, 2.25), "wood", 0.015, 0.003)
    along = Matrix.Rotation(math.pi / 2, 4, "Y")
    start = len(piece.vertices)
    piece.lathe([(0.075, -0.95), (0.075, 0.95)], 8, "wood", 1.1)
    for index in range(start, len(piece.vertices)):
        piece.vertices[index] = tuple(Matrix.Translation((0, 0, 1.55)) @ along @ Vector(piece.vertices[index]))
    piece.lathe([(0.012, 1.02), (0.012, 1.5)], 5, "wood", 1.4)
    piece.lathe([(0.12, 0.92), (0.16, 1.18), (0.13, 1.18), (0.1, 0.96)], 10, "wood", 1.0)
    piece.lathe([(0.165, 1.12), (0.168, 1.15)], 10, "metal", 1.0)
    for side in (-1, 1):
        slope = (
            Matrix.Translation((0, 0, 2.72))
            @ Matrix.Rotation(math.pi * (side > 0), 4, "Z")
            @ Matrix.Rotation(math.radians(-38), 4, "X")
        )
        # each side falls from the ridge: rows of shingles, highest last
        rows = 3
        for row in range(rows):
            v = 0.95 - 0.95 * (row + 1) / rows
            edges = spans(piece.rng, -1.2, 1.2, 0.27, row % 2 == 1, 0.1)
            for a, b in zip(edges, edges[1:], strict=False):
                tilt = slope @ Matrix.Translation((0, v, 0.012 * row))
                piece.box((a + 0.004, 0, 0), (b - 0.004, 0.4, 0.045), "roof", 0.01, 0.003, None, tilt)
    piece.box((-1.22, -0.06, 2.68), (1.22, 0.06, 2.79), "wood", 0.02)
    return (-1.25, -1.05, 0), (1.25, 1.05, 2.82)


def lantern(piece, x, z, size=0.13):
    piece.box((x - size, -size, z), (x + size, size, z + 0.04), "metal", 0.008)
    piece.box((x - size * 0.72, -size * 0.72, z + 0.04), (x + size * 0.72, size * 0.72, z + 0.32), "glow", 0, 0, 1.0)
    for a in (-1, 1):
        for b in (-1, 1):
            c = (x + a * size * 0.8, b * size * 0.8)
            piece.box((c[0] - 0.012, c[1] - 0.012, z + 0.03), (c[0] + 0.012, c[1] + 0.012, z + 0.33), "metal", 0)
    piece.lathe(
        [(size * 1.5, z + 0.32), (size * 1.35, z + 0.35), (0.03, z + 0.47)], 4, "metal", 1.0, (x, 0), turn=math.pi / 4
    )


def make_lamp(piece, spec, variant):
    piece.box((-0.16, -0.16, 0), (0.16, 0.16, 0.3), "trim", 0.03, 0.01)
    piece.box((-0.065, -0.065, 0.28), (0.065, 0.065, 2.7), "wood", 0.014, 0.003)
    piece.box((-0.1, -0.045, 2.48), (0.72, 0.045, 2.57), "wood", 0.012, 0.003)
    beam(piece, (0.04, 2.08), (0.42, 2.5), 0.07, -0.035, 0.035)
    piece.lathe([(0.01, 2.36), (0.01, 2.5)], 5, "metal", 1.0, (0.6, 0))
    lantern(piece, 0.6, 1.9)
    return (-0.2, -0.2, 0), (0.82, 0.2, 2.72)


def make_torch(piece, spec, variant):
    """Hangs on a wall's face: the origin is on the floor at the wall line, the torch stands out along +Y."""
    out = spec["thickness"] / 2
    z = 1.62
    piece.box((-0.055, out - 0.03, z - 0.24), (0.055, out + 0.05, z + 0.12), "metal", 0.012)
    tilt = Matrix.Translation((0, out + 0.07, z - 0.2)) @ Matrix.Rotation(math.radians(-22), 4, "X")

    def tilted(profile, sides, role, tone):
        start = len(piece.vertices)
        piece.lathe(profile, sides, role, tone)
        for index in range(start, len(piece.vertices)):
            piece.vertices[index] = tuple(tilt @ Vector(piece.vertices[index]))

    tilted([(0.022, -0.12), (0.034, 0.36)], 8, "wood", 1.0)
    tilted([(0.04, 0.32), (0.085, 0.42), (0.085, 0.46), (0.05, 0.46)], 8, "metal", 1.0)
    tilted([(0.05, 0.44), (0.085, 0.53), (0.062, 0.66), (0.026, 0.8), (0.004, 0.9)], 8, "glow", 1.0)
    piece.box((-0.018, out, z - 0.02), (0.018, out + 0.16, z + 0.02), "metal", 0.005)
    return (-0.12, out - 0.04, 1.1), (0.12, out + 0.55, 2.35)


def make_barrel(piece, spec, variant):
    staves = 14
    tones = [piece.tint(0.2) for _ in range(staves)]
    profile = [(0.25, 0), (0.285, 0.12), (0.315, 0.3), (0.325, 0.43), (0.315, 0.56), (0.285, 0.74), (0.25, 0.86)]
    piece.lathe([*profile, (0.225, 0.86), (0.225, 0.82)], staves, "wood", 1.0, tones=tones)
    for z, r in ((0.09, 0.283), (0.26, 0.315), (0.56, 0.322), (0.73, 0.295)):
        piece.lathe([(r, z), (r + 0.008, z + 0.005), (r + 0.004, z + 0.055)], staves, "metal", 1.0)
    return (-0.34, -0.34, 0), (0.34, 0.34, 0.87)


def make_crate(piece, spec, variant):
    s = 0.36
    piece.box((-s + 0.03, -s + 0.03, 0.03), (s - 0.03, s - 0.03, 2 * s - 0.03), "wood", 0, 0, 0.55)
    for turn, flat in [(Matrix.Rotation(k * math.pi / 2, 4, "Z"), False) for k in range(4)] + [
        (Matrix.Identity(4), True)
    ]:
        matrix = (
            turn
            if not flat
            else Matrix.Translation((0, 0, s)) @ Matrix.Rotation(-math.pi / 2, 4, "X") @ Matrix.Translation((0, 0, -s))
        )
        for k in range(4):
            a, b = -s + 0.02 + (2 * s - 0.04) * k / 4, -s + 0.02 + (2 * s - 0.04) * (k + 1) / 4
            piece.box(
                (-s + 0.03, -s + 0.012, a + s + 0.004),
                (s - 0.03, -s + 0.05, b + s - 0.004),
                "wood",
                0.008,
                0.002,
                None,
                matrix,
            )
        for x in (-s, s - 0.09):
            piece.box((x, -s, 0.0), (x + 0.09, -s + 0.04, 2 * s), "wood", 0.008, 0.002, 1.2, matrix)
        for z in (0.0, 2 * s - 0.09):
            piece.box((-s + 0.09, -s, z), (s - 0.09, -s + 0.04, z + 0.09), "wood", 0.008, 0.002, 1.15, matrix)
        if not flat:
            brace = matrix @ Matrix.Translation((0, -s + 0.004, s)) @ Matrix.Rotation(math.radians(45), 4, "Y")
            piece.box((-s * 1.18, 0, -0.04), (s * 1.18, 0.036, 0.04), "wood", 0.008, 0.002, 1.1, brace)
    return (-s, -s, 0), (s, s, 2 * s)


MAKERS = {
    "floor": make_floor,
    "wall": make_wall,
    "corner": make_corner,
    "door": make_door,
    "window": make_window,
    "stairs": make_stairs,
    "pillar": make_pillar,
    "roof": make_roof,
    "gable": make_gable,
    "foundation": make_foundation,
    "well": make_well,
    "lamp": make_lamp,
    "torch": make_torch,
    "barrel": make_barrel,
    "crate": make_crate,
}
PIVOTS = {
    "floor": "cell centre, on the walking surface",
    "stairs": "cell centre, at the lower floor; climbs towards +Y",
    "roof": "cell centre, at wall top height; the ridge is on +Y",
    "foundation": "cell centre, at floor height",
    "wall": "middle of a cell edge, at floor height; the outside is -Y",
    "door": "middle of a cell edge, at floor height; the outside is -Y",
    "window": "middle of a cell edge, at floor height; the outside is -Y",
    "gable": "grid point between two cells, at wall top height; the outside is -Y",
    "corner": "grid point, at floor height",
    "torch": "the wall's own position; stands out towards +Y",
}


def sockets_of(kind, spec):
    half, h = spec["grid"] / 2, spec["height"]
    found = []

    def add(name, position, direction, label):
        found.append(
            {
                "id": name,
                "position": [round(v, 6) for v in position],
                "direction": list(direction),
                "label": label,
                "accepts": ACCEPTS[label],
            }
        )

    if kind in ("wall", "door", "window"):
        add("left", (-half, 0, 0), (-1, 0, 0), "wall-end")
        add("right", (half, 0, 0), (1, 0, 0), "wall-end")
        add("front", (0, 0, 0), (0, -1, 0), "wall-base")
        add("back", (0, 0, 0), (0, 1, 0), "wall-base")
        add("top", (0, 0, h), (0, 0, 1), "wall-top")
        add("bottom", (0, 0, 0), (0, 0, -1), "wall-bottom")
    elif kind == "corner":
        for name, direction in (("west", (-1, 0, 0)), ("east", (1, 0, 0)), ("south", (0, -1, 0)), ("north", (0, 1, 0))):
            add(name, (0, 0, 0), direction, "wall-post")
    elif kind in ("floor", "foundation"):
        label = "floor-edge" if kind == "floor" else "foundation-top"
        for name, x, y in (("west", -1, 0), ("east", 1, 0), ("south", 0, -1), ("north", 0, 1)):
            add(name, (x * half, y * half, 0), (x, y, 0) if kind == "floor" else (0, 0, 1), label)
    elif kind == "stairs":
        add("low", (0, -half, 0), (0, -1, 0), "stair-low")
        add("high", (0, half, spec["rise"]), (0, 1, 0), "stair-high")
    elif kind == "roof":
        add("eave", (0, -half, 0), (0, 0, -1), "roof-eave")
        add("ridge", (0, half, round(spec["grid"] * spec["pitch"], 6)), (0, 1, 0), "roof-ridge")
        add("left", (-half, 0, 0), (-1, 0, 0), "roof-side")
        add("right", (half, 0, 0), (1, 0, 0), "roof-side")
    elif kind == "gable":
        for name, x in (("left", -half), ("right", half)):
            add(name, (x, 0, 0), (0, 0, -1), "roof-eave")
    return found


# --- materials

LOOKS = {
    # role: colours light and dark, roughness, metallic, noise scale, bump
    "dungeon": {
        "wall": ((0.23, 0.215, 0.195), (0.105, 0.1, 0.095), 0.88, 0, 9.0, 0.35),
        "trim": ((0.3, 0.275, 0.24), (0.15, 0.14, 0.125), 0.84, 0, 10.0, 0.3),
        "floor": ((0.2, 0.185, 0.17), (0.085, 0.082, 0.08), 0.7, 0, 8.0, 0.3),
    },
    "village": {
        "wall": ((0.72, 0.63, 0.48), (0.55, 0.46, 0.33), 0.92, 0, 3.0, 0.2),
        "trim": ((0.36, 0.34, 0.31), (0.19, 0.18, 0.165), 0.88, 0, 6.0, 0.35),
        "floor": ((0.33, 0.2, 0.105), (0.17, 0.095, 0.045), 0.7, 0, 5.0, 0.2),
        "roof": ((0.34, 0.105, 0.05), (0.17, 0.05, 0.028), 0.82, 0, 6.0, 0.25),
    },
}
SHARED_LOOKS = {
    "wood": ((0.17, 0.092, 0.045), (0.07, 0.036, 0.018), 0.74, 0, 7.0, 0.25),
    "roof": ((0.24, 0.1, 0.06), (0.12, 0.05, 0.03), 0.82, 0, 6.0, 0.25),
    "metal": ((0.1, 0.098, 0.1), (0.045, 0.043, 0.042), 0.48, 0.85, 9.0, 0.1),
}


def make_material(name, role, style):
    """A plain Principled material with noise and the pieces' tint, so blocks differ without textures."""
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    shader = next(node for node in tree.nodes if node.type == "BSDF_PRINCIPLED")

    def set_input(names, value):
        for item in names:
            if item in shader.inputs:
                shader.inputs[item].default_value = value
                return

    if role in ("glow", "glass"):
        color = (1.0, 0.36, 0.08, 1) if role == "glow" else (1.0, 0.56, 0.2, 1)
        set_input(["Base Color"], color)
        set_input(["Emission Color", "Emission"], color)
        set_input(["Emission Strength"], 14.0 if role == "glow" else 1.6)
        set_input(["Roughness"], 0.35)
        material.diffuse_color = color
        return material
    light, dark, rough, metallic, scale, bump = LOOKS[style].get(role) or SHARED_LOOKS[role]
    set_input(["Roughness"], rough)
    set_input(["Metallic"], metallic)
    set_input(["Base Color"], (*light, 1))
    material.diffuse_color = (*light, 1)
    nodes, links = tree.nodes, tree.links
    place = nodes.new("ShaderNodeTexCoord")
    noise = nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = scale
    noise.inputs["Detail"].default_value = 6.0
    if role in ("wood", "floor") and (role == "wood" or style == "village"):  # stretch the noise into grain
        stretch = nodes.new("ShaderNodeMapping")
        stretch.inputs["Scale"].default_value = (3.0, 0.5, 0.5) if role == "floor" else (2.0, 2.0, 0.35)
        links.new(place.outputs["Object"], stretch.inputs["Vector"])
        links.new(stretch.outputs["Vector"], noise.inputs["Vector"])
    else:
        links.new(place.outputs["Object"], noise.inputs["Vector"])
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[1].position = 0.32, 0.7
    ramp.color_ramp.elements[0].color, ramp.color_ramp.elements[1].color = (*dark, 1), (*light, 1)
    links.new(noise.outputs[0], ramp.inputs["Fac"])
    tone = nodes.new("ShaderNodeVertexColor")
    tone.layer_name = "KitTone"
    double = nodes.new("ShaderNodeVectorMath")
    double.operation = "SCALE"
    double.inputs["Scale"].default_value = 2.0
    multiply = nodes.new("ShaderNodeVectorMath")
    multiply.operation = "MULTIPLY"
    links.new(tone.outputs["Color"], double.inputs[0])
    links.new(ramp.outputs["Color"], multiply.inputs[0])
    links.new(double.outputs["Vector"], multiply.inputs[1])
    links.new(multiply.outputs["Vector"], shader.inputs["Base Color"])
    relief = nodes.new("ShaderNodeBump")
    relief.inputs["Strength"].default_value = bump
    relief.inputs["Distance"].default_value = 0.03
    links.new(noise.outputs[0], relief.inputs["Height"])
    links.new(relief.outputs["Normal"], shader.inputs["Normal"])
    return material


# --- checks


def fingerprint(mesh):
    values = [0.0] * (len(mesh.vertices) * 3)
    mesh.vertices.foreach_get("co", values)
    text = ",".join(f"{value:.4f}" for value in values) + f"|{len(mesh.polygons)}"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def triangles(mesh):
    return sum(len(polygon.vertices) - 2 for polygon in mesh.polygons)


def profile(mesh, axis, value):
    """The outline of a piece where it meets the plane axis = value, in the plane's own coordinates."""
    others = [i for i in range(3) if i != axis]
    return sorted({tuple(round(v.co[i], 4) for i in others) for v in mesh.vertices if abs(v.co[axis] - value) < EPS})


def seam_error(one, two):
    """The largest distance between the outlines of two pieces where they touch; None when one does not reach."""
    if not one or not two:
        return None

    def far(a, b):
        return max(min(math.dist(p, q) for q in b) for p in a)

    return max(far(one, two), far(two, one))


def check_kit(built, spec, slots):
    """Measure what was built against what the grid promises."""
    problems, dimensions = [], []
    half = spec["grid"] / 2
    for item in built:
        mesh, (low, high) = item["mesh"], item["bounds"]
        real_low = [min(v.co[i] for v in mesh.vertices) for i in range(3)]
        real_high = [max(v.co[i] for v in mesh.vertices) for i in range(3)]
        item["size"] = [round(real_high[i] - real_low[i], 4) for i in range(3)]
        kind = item["piece"]
        over = max(max(low[i] - real_low[i], real_high[i] - high[i]) for i in range(3))
        exact = {"floor": (0, 1), "wall": (0,), "door": (0,), "window": (0,), "stairs": (0, 1), "roof": (0,)}
        off = max(
            (max(abs(real_low[i] + half), abs(real_high[i] - half)) for i in exact.get(kind, ())),
            default=0.0,
        )
        fits = over <= 0.002 and off <= EPS * 5
        dimensions.append(
            {"piece": item["name"], "ok": fits, "off_grid": round(off, 5), "over": round(max(0, over), 5)}
        )
        if not fits:
            problems.append(f"{item['name']} is off its grid cell by {max(off, over):.4f} m")
        count = triangles(mesh)
        if count > MAX_PIECE_TRIANGLES:
            problems.append(f"{item['name']} has {count} triangles, over {MAX_PIECE_TRIANGLES}")
        if any(material not in slots.values() for material in mesh.materials):
            problems.append(f"{item['name']} uses a material outside the kit's shared set")
    seams = []
    # Straight joins along the grid: the right side of one piece against the left side of every compatible one.
    families = (("wall", "door", "window"), ("floor",), ("roof",))
    for family in families:
        members = [item for item in built if item["piece"] in family]
        axes = (0, 1) if family == ("floor",) else (0,)
        for axis in axes:
            for one in members:
                for two in members:
                    error = seam_error(profile(one["mesh"], axis, half), profile(two["mesh"], axis, -half))
                    ok = error is not None and error <= 0.002
                    seams.append(ok)
                    if not ok:
                        found = "do not reach each other" if error is None else f"differ by {error:.4f} m"
                        problems.append(f"{one['name']} and {two['name']} {found} at their seam")
    if ridge := next((item for item in built if item["piece"] == "roof"), None):
        # The facing slope is the same piece turned half round, so its outline at the ridge is mirrored in X.
        edge = profile(ridge["mesh"], 1, half)
        error = seam_error(edge, sorted((round(-x, 4), z) for x, z in edge))
        seams.append(error is not None and error <= 0.03)
        if not seams[-1]:
            problems.append(f"{ridge['name']} does not meet its mirror at the ridge")
    return {
        "ok": not problems,
        "dimensions": {"checked": len(dimensions), "failed": [item for item in dimensions if not item["ok"]]},
        "seams": {"checked": len(seams), "failed": sum(not ok for ok in seams), "tolerance": 0.002},
        "materials": {"shared": len({m.name for item in built for m in item["mesh"].materials})},
        "problems": problems[:20],
    }


def owned(collection):
    return [obj for obj in collection.objects if obj.get("mcp_kit") == collection.name and obj.type == "MESH"]


def read_spec(params):
    unknown = sorted(set(params) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    name = params.get("name", "Kit")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", name):
        raise ValueError("name must be 1 to 40 letters, digits, _ or -, starting with a letter")
    style = params.get("style", "dungeon")
    if style not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    dungeon = style == "dungeon"
    grid = number(params, "grid", 2, 1, 8)
    height = number(params, "wall_height", 3 if dungeon else 2.6, 1.5, 8)
    thickness = number(params, "thickness", min(0.4 if dungeon else 0.24, grid / 4), 0.1, grid / 4)
    rise = number(params, "stair_rise", grid / 2, 0.2, grid)
    pitch = number(params, "roof_pitch", 1, 0.4, 1.6)
    variants = int(number(params, "variants", 3, 1, 4))
    seed = params.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be a whole number")
    pieces = params.get("pieces") or STYLES[style]
    if bad := [item for item in pieces if item not in STYLES[style]]:
        raise ValueError(f"{style} has no piece '{bad[0]}'. It has: {', '.join(STYLES[style])}")
    location = params.get("location", [0, 0, 0])
    if len(location) != 3 or not all(isinstance(v, (int, float)) and abs(v) <= 1e5 for v in location):
        raise ValueError("location must be 3 finite numbers")
    materials = params.get("materials") or {}
    if bad := sorted(set(materials) - set(ROLES)):
        raise ValueError(f"materials takes the roles {', '.join(ROLES)}, not '{bad[0]}'")
    if any(not isinstance(value, str) or not 0 < len(value) <= 63 for value in materials.values()):
        raise ValueError("materials maps a role to a material name of 1 to 63 characters")
    on_exists = params.get("on_exists", "error")
    if on_exists not in ("error", "replace"):
        raise ValueError("on_exists must be error or replace")
    door = min(grid * 0.3, 0.62 if dungeon else 0.5)
    door_top = min(height * 0.8, 2.3 if dungeon else 2.0)
    slit = min(grid * 0.16, 0.34)
    coarse = max(1.0, grid / 2, height / 5)  # stones and shingles grow with the piece, so its triangle count does not
    band = min(0.24 * coarse, (grid / 2 - door) * 0.9, (height - max(door_top, height * 0.68 + slit * 1.25)) / 1.4)
    spec = {
        "name": name,
        "style": style,
        "grid": grid,
        "height": height,
        "thickness": thickness,
        "rise": rise,
        "pitch": pitch,
        "variants": variants,
        "seed": seed,
        "pieces": [item for item in STYLES[style] if item in pieces],
        "location": Vector(location),
        "materials": materials,
        "on_exists": on_exists,
        "discard_edits": bool(params.get("discard_edits", False)),
        # construction details that follow from the size
        "slab": 0.2,
        "relief": min(0.05, thickness * 0.16),
        "cap": 0.16,
        "course": 0.36 * coarse,
        "coarse": coarse,
        "block": 0.72 * coarse,
        "joint": 0.022,
        "bevel": 0.022,
        "voussoir": band,
        "post": 0.16,
        "plinth": 0.34,
        "eave": 0.42,
        "door": (door, door_top),
        "arch": (door_top - door, door),
        "slit": (slit, height * 0.42, height * 0.68, slit * 1.25),
        "window": (min(grid * 0.2, 0.42), height * 0.4, height * 0.77),
    }
    return spec


def modular_kit(params):
    spec = read_spec(params)
    name = spec["name"]
    collection = bpy.data.collections.get(name)
    existing = {}
    if collection is not None:
        existing = {obj.name: obj for obj in owned(collection)}
        if spec["on_exists"] == "error":
            raise ValueError(f"Collection '{name}' already exists; set on_exists to replace or choose another name")
        if collection.get("mcp_owner") != OWNER:
            raise ValueError(f"Collection '{name}' was not made by {OWNER}, so it is left alone")
        edited = [n for n, obj in existing.items() if obj.get("mcp_fingerprint") != fingerprint(obj.data)]
        if edited and not spec["discard_edits"]:
            raise ValueError(
                f"{len(edited)} pieces were edited by hand ({', '.join(edited[:4])}): rename them or set discard_edits"
            )
    plan = []
    for kind in spec["pieces"]:
        for variant in range(spec["variants"] if kind in VARIED else 1):
            suffix = f"_{chr(ord('a') + variant)}" if variant else ""
            plan.append((kind, variant, f"{name}_{kind}{suffix}"))
    if taken := [n for _k, _v, n in plan if n in bpy.data.objects and n not in existing]:
        raise ValueError(f"An object named '{taken[0]}' already exists; rename it or the kit")

    slots, created = {}, []
    for role in ROLES:
        wanted = spec["materials"].get(role, f"{name}_{role}")
        slots[role] = bpy.data.materials.get(wanted)
        if slots[role] is None:
            slots[role] = make_material(wanted, role, spec["style"])
            created.append(slots[role])
    if collection is None:
        collection = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(collection)
        collection["mcp_owner"] = OWNER
    built, x = [], 0.0
    for kind, variant, label in plan:
        # each piece has its own stream, so leaving one out does not change the others
        piece = Piece(random.Random(f"{spec['seed']}:{kind}:{variant}"))
        bounds = MAKERS[kind](piece, spec, variant)
        mesh = piece.mesh(label, slots)
        obj = existing.pop(label, None)
        if obj is not None:
            old = obj.data
            old.user_remap(mesh)  # placed copies share the mesh and follow
            bpy.data.meshes.remove(old)
            mesh.name = label
        else:
            obj = bpy.data.objects.new(label, mesh)
            collection.objects.link(obj)
        width = max(bounds[1][0], -bounds[0][0]) * 2
        obj.location = spec["location"] + Vector((x + width / 2, 0, 0))
        x += width + spec["grid"] * 0.5
        obj["mcp_kit"] = name
        obj["mcp_piece"] = kind
        obj["mcp_variant"] = variant
        obj["mcp_fingerprint"] = fingerprint(mesh)
        obj["mcp_sockets"] = json.dumps(sockets_of(kind, spec))
        built.append({"name": label, "piece": kind, "mesh": mesh, "bounds": bounds, "object": obj})
    for obj in existing.values():  # pieces the new request no longer includes, unless something still uses them
        if obj.data.users > 1:
            continue
        mesh = obj.data
        bpy.data.objects.remove(obj)
        bpy.data.meshes.remove(mesh)
    unused = [material for material in created if not material.users]
    used_roles = {role: material.name for role, material in slots.items() if material not in unused}
    created_names = [material.name for material in created if material not in unused]
    for material in unused:
        bpy.data.materials.remove(material)
    slots = {role: slots[role] for role in used_roles}
    settings = {key: spec[key] for key in ("style", "grid", "thickness", "seed", "variants")}
    settings.update(wall_height=spec["height"], stair_rise=spec["rise"], roof_pitch=spec["pitch"], door=spec["door"])
    collection["mcp_kit_spec"] = json.dumps(settings)
    validation = check_kit(built, spec, slots)
    notes = [
        "Materials are procedural: bake them before a glTF or FBX export"
        if created_names
        else "Your materials are used",
        "Copy a piece with linked mesh data, or use level-layout, and place it at multiples of the grid",
    ]
    return {
        "kit": name,
        "collection": collection.name,
        "style": spec["style"],
        "grid": spec["grid"],
        "pieces": [
            {
                "name": item["name"],
                "piece": item["piece"],
                "triangles": triangles(item["mesh"]),
                "size": item["size"],
                "pivot": PIVOTS.get(item["piece"], "centre, at floor height"),
                "sockets": [socket["id"] for socket in sockets_of(item["piece"], spec)],
            }
            for item in built
        ],
        "materials": used_roles,
        "created_materials": created_names,
        "triangles": sum(triangles(item["mesh"]) for item in built),
        "validation": validation,
        "notes": notes,
    }


try:
    __result__ = modular_kit(globals().get("args", {}))
except (ValueError, TypeError) as error:
    __result__ = {"recipe_error": str(error)}
