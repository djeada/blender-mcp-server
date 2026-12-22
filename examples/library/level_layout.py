"""Plan a dungeon or a village as data, build it from kit pieces, and check that a player can walk through it.

The plan is a JSON layout (format blender-mcp-layout/1): rooms, connections, roads, landmarks, biomes and placements,
made from a seed and kept in a text datablock, so it can be read, edited and built again. What a rule could not
satisfy is listed, never dropped in silence. Placements you add or lock survive later runs.

Args:
    operation (str): generate (make or remake the plan), build (put its pieces in the scene) or validate. Required
    name (str): The level: its collection, and <name>.layout for the text. Default: Level
    type (str): generate: dungeon or village. Default: dungeon
    seed (int): generate: the same seed and inputs give the same plan. Default: 0
    size (list[int]): generate: [columns, rows] of grid cells. Default: [24, 20] dungeon, [32, 26] village
    grid (float): generate: cell size. Default: the kit's, else 2
    origin (list[float]): generate: a dungeon's lower left corner, a village's centre. Default: [0, 0, 0]
    kit (str): Collection made by modular-kit. Default: Kit
    dungeon (dict): rooms (2 to 40), room_size ([min, max] cells, from 3), loops (0 to 1: extra connections), props
        (0 to 1). Default: 8, [3, 6], 0.3, 0.5
    village (dict): houses (1 to 60), road_width, storeys (1 or 2 at most), max_rise (ground under one house), lamps
        (bool), props (0 to 1). Default: 10, 3.5, 2, 0.8, true, 0.5
    terrain (str): Mesh object a village stands on. Default: flat ground, made by build
    biomes (list[dict]): Scatter rules: asset (name or list), count, max_slope (degrees), min_height, max_height,
        clearance (metres to everything else), scale ([min, max]), id
    assets (dict): Extra names a plan may use, mapped to objects or collections: {"treasure": "Chest"}
    placements (list[dict]): generate: your own pieces: asset, position ([x, y] or [x, y, z]), rotation_z, scale, id; or
        attach {to, socket, with} to join another placement by its sockets. They are locked
    layout (dict): build and validate: a layout to use instead of the stored one
    path (str): build and validate: read the layout from this .json file
    output_path (str): Also write the layout to this .json file
    materials (dict): build: material names for ground and road. Default: created
    lights (bool): build: put a warm light at each torch and lamp, 40 at most. Default: true
    hide_kit (bool): build: hide the kit's master pieces. Default: true
    on_exists (str): error or replace. Default: error
    discard_edits (bool): Let a rebuild undo objects moved by hand; otherwise it stops and names them. Default: false
    agent (dict): Who has to fit: radius, height, step, max_slope. Default: 0.35, 1.8, 0.3, 40
    resolution (float): validate: spacing of the walkability samples. Default: 0.7 of the radius
    preview (dict): validate: {path: .png file, inline: bool}: a plan of where the agent can walk
    include_layout (bool): Return the whole layout. Default: false

Result:
    operation, name, type, unsatisfied (rules that could not be met, with reasons), ok and notes; generate: layout_text,
    summary; build: collection, placed, objects, sockets, kept_locked; validate: walkability, entrances, collisions,
    method. Validation is a Blender approximation on sampled rays, not a game's navmesh: test in the engine too.

Lock a piece placed by hand by giving its object the custom property mcp_locked = 1: a rebuild keeps it where it is.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import base64
import contextlib
import heapq
import json
import math
import os
import random
import re
import struct
import tempfile
import zlib

import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

OWNER = "level-layout"
FORMAT = "blender-mcp-layout/1"
MAX_PLACEMENTS = 8000
MAX_LIGHTS = 40
MAX_COLUMNS = 160_000
MAX_FACES = 2_000_000
STRUCTURE = {"floor", "wall", "corner", "door", "window", "stairs", "roof", "gable", "foundation"}
MOUNTED = {"torch"}  # hangs on a wall, takes no floor
SIDES = ((1, 0), (0, 1), (-1, 0), (0, -1))
AGENT = {"radius": 0.35, "height": 1.8, "step": 0.3, "max_slope": 40.0}
KNOWN = {
    "operation",
    "name",
    "type",
    "seed",
    "size",
    "grid",
    "origin",
    "kit",
    "dungeon",
    "village",
    "terrain",
    "biomes",
    "assets",
    "placements",
    "layout",
    "path",
    "output_path",
    "materials",
    "lights",
    "hide_kit",
    "on_exists",
    "discard_edits",
    "agent",
    "resolution",
    "preview",
    "include_layout",
}
LAYOUT_KEYS = {
    "format",
    "name",
    "type",
    "seed",
    "grid",
    "size",
    "origin",
    "kit",
    "terrain",
    "assets",
    "zones",
    "rooms",
    "connections",
    "roads",
    "landmarks",
    "biomes",
    "entrances",
    "groups",
    "placements",
    "unsatisfied",
}


def number(value, key, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{key} must be a number from {low:g} to {high:g}")
    return float(value)


def whole(value, key, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} must be a whole number from {low} to {high}")
    return value


def options(value, key, allowed):
    value = value or {}
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise ValueError(f"{key} takes {', '.join(allowed)}")
    return value


def tidy(value):
    return round(float(value), 4) + 0.0


# --- ground


class Ground:
    """Height and slope under a point: a terrain object, or flat."""

    def __init__(self, name, level=0.0):
        self.level, self.tree, self.object = level, None, None
        if name is None:
            return
        self.object = bpy.data.objects.get(name)
        if self.object is None or self.object.type != "MESH":
            raise ValueError(f"No mesh object named {name!r} to use as terrain")
        evaluated = self.object.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = evaluated.to_mesh()
        try:
            matrix = self.object.matrix_world
            points = [matrix @ v.co for v in mesh.vertices]
            mesh.calc_loop_triangles()
            self.tree = BVHTree.FromPolygons(points, [tuple(t.vertices) for t in mesh.loop_triangles])
            self.top = max(p.z for p in points) + 10
            self.low = [min(p[i] for p in points) for i in range(2)]
            self.high = [max(p[i] for p in points) for i in range(2)]
        finally:
            evaluated.to_mesh_clear()

    def at(self, x, y):
        """(height, slope in degrees), or None beside the terrain."""
        if self.tree is None:
            return self.level, 0.0
        hit, normal, _index, _distance = self.tree.ray_cast(Vector((x, y, self.top)), Vector((0, 0, -1)))
        if hit is None:
            return None
        return hit.z, math.degrees(math.acos(min(1.0, abs(normal.z))))


# --- footprints: (centre x, centre y, half x, half y, angle)


def corners(box):
    x, y, hx, hy, angle = box
    c, s = math.cos(angle), math.sin(angle)
    return [(x + a * hx * c - b * hy * s, y + a * hx * s + b * hy * c) for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def penetration(one, two):
    """How deep two boxes overlap (separating axes); negative is the gap along the best axis."""
    a, b = corners(one), corners(two)
    depth = math.inf
    for angle in (one[4], one[4] + math.pi / 2, two[4], two[4] + math.pi / 2):
        ax, ay = math.cos(angle), math.sin(angle)
        pa, pb = [x * ax + y * ay for x, y in a], [x * ax + y * ay for x, y in b]
        depth = min(depth, min(max(pa), max(pb)) - max(min(pa), min(pb)))
    return depth


def to_segments(x, y, points):
    best = math.inf
    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        dx, dy = x1 - x0, y1 - y0
        t = min(1.0, max(0.0, ((x - x0) * dx + (y - y0) * dy) / max(dx * dx + dy * dy, 1e-12)))
        best = min(best, math.hypot(x - x0 - t * dx, y - y0 - t * dy))
    return best


def box_to_road(box, road):
    """Distance from a box to a road's middle line, 0 when it crosses."""
    x, y, hx, hy, angle = box
    c, s = math.cos(-angle), math.sin(-angle)
    best = math.inf
    for px, py in road["dense"]:
        lx, ly = (px - x) * c - (py - y) * s, (px - x) * s + (py - y) * c
        best = min(best, math.hypot(max(0, abs(lx) - hx), max(0, abs(ly) - hy)))
    return best


# --- what a name stands for


def kit_pieces(name):
    """Kit pieces by kind, and the kit's settings; empty when there is no such kit."""
    collection = bpy.data.collections.get(name)
    if collection is None:
        return {}, None
    if "mcp_kit_spec" not in collection:
        raise ValueError(f"Collection {name!r} was not made by modular-kit")
    pieces = {}
    for obj in sorted(collection.objects, key=lambda item: item.name):
        if "mcp_piece" in obj:
            pieces.setdefault(obj["mcp_piece"], []).append(obj)
    return pieces, json.loads(collection["mcp_kit_spec"])


def resolve(asset, assets, pieces, pick=0):
    """('piece' or 'object' or 'collection', datablock), or None."""
    wanted = assets.get(asset, asset)
    if wanted in pieces:
        return "piece", pieces[wanted][pick % len(pieces[wanted])]
    if wanted in bpy.data.objects:
        return "object", bpy.data.objects[wanted]
    if wanted in bpy.data.collections:
        return "collection", bpy.data.collections[wanted]
    return None


def extent(found):
    """Half sizes of an asset's footprint and its middle, about its own origin."""
    kind, item = found
    if kind == "collection":
        offset = item.instance_offset
        points = [
            o.matrix_world @ Vector(c) - offset for o in item.all_objects if o.type == "MESH" for c in o.bound_box
        ]
    else:
        points = [Vector(c) if kind == "piece" else item.matrix_basis.to_3x3() @ Vector(c) for c in item.bound_box]
    if not points:
        return 0.25, 0.25, 0.0, 0.0
    low, high = [min(p[i] for p in points) for i in (0, 1)], [max(p[i] for p in points) for i in (0, 1)]
    return (high[0] - low[0]) / 2, (high[1] - low[1]) / 2, (high[0] + low[0]) / 2, (high[1] + low[1]) / 2


class Plan:
    """The layout being made, with what already takes up floor."""

    def __init__(self, layout, pieces, ground):
        self.layout, self.pieces, self.ground = layout, pieces, ground
        self.boxes = []  # (box, clearance, id)
        self.ids = set()

    def fail(self, rule, reason, **more):
        self.layout["unsatisfied"].append({"rule": rule, "reason": reason, **more})

    def box(self, asset, x, y, angle, scale=1.0):
        found = resolve(asset, self.layout["assets"], self.pieces)
        hx, hy, mx, my = extent(found) if found else (0.4, 0.4, 0.0, 0.0)
        c, s = math.cos(angle), math.sin(angle)
        mx, my = mx * scale, my * scale
        return (x + mx * c - my * s, y + mx * s + my * c, hx * scale, hy * scale, angle)

    def free(self, box, clearance=0.0):
        """The first thing closer than the clearance, or None."""
        reach = math.hypot(box[2], box[3])
        for other, gap, label in self.boxes:
            need = max(gap, clearance)
            if math.hypot(box[0] - other[0], box[1] - other[1]) > reach + math.hypot(other[2], other[3]) + need:
                continue
            if penetration(box, other) > -need:
                return label
        return None

    def put(self, label, asset, position, turn=0.0, **more):
        base, count = label, 2
        while label in self.ids:
            label, count = f"{base}-{count}", count + 1
        self.ids.add(label)
        item = {
            "id": label,
            "asset": asset,
            "position": [tidy(v) for v in position],
            "rotation_z": tidy(turn % 360),
            **more,
        }
        self.layout["placements"].append(item)
        return item

    def occupy(self, box, label, clearance=0.0):
        self.boxes.append((box, clearance, label))


# --- your own placements


def add_authored(plan, wanted, carried):
    """Locked placements go in first, exactly where they were asked for; generated ones make room for them."""
    grid = plan.layout["grid"]
    for index, item in enumerate([*carried, *wanted]):
        if not isinstance(item, dict) or not isinstance(item.get("asset"), str):
            raise ValueError("Each placement needs an asset")
        allowed = {
            "asset",
            "position",
            "rotation_z",
            "scale",
            "id",
            "attach",
            "locked",
            "variant",
            "group",
            "footprint",
        }
        if set(item) - allowed:
            raise ValueError(f"A placement does not take '{sorted(set(item) - allowed)[0]}'")
        label = str(item.get("id") or f"authored-{item['asset']}-{index + 1}")[:60]
        scale = number(item.get("scale", 1), "placements.scale", 0.01, 100)
        turn = number(item.get("rotation_z", 0), "placements.rotation_z", -3600, 3600)
        if resolve(item["asset"], plan.layout["assets"], plan.pieces) is None:
            plan.fail("placement", f"nothing is called {item['asset']!r}", id=label)
        if "attach" in item:
            solved = attach(plan, item, label)
            if solved is None:
                continue
            position, turn = solved
        else:
            position = item.get("position")
            if not isinstance(position, (list, tuple)) or len(position) not in (2, 3):
                raise ValueError(f"Placement '{label}' needs a position of 2 or 3 numbers, or attach")
            position = [number(v, "placements.position", -1e5, 1e5) for v in position]
            if len(position) == 2:
                here = plan.ground.at(*position)
                if here is None:
                    plan.fail("placement", "it is beside the terrain", id=label)
                    continue
                position.append(here[0])
        box = plan.box(item["asset"], position[0], position[1], math.radians(turn), scale)
        if blocker := plan.free(box):
            plan.fail("overlap", f"it overlaps '{blocker}'; both were asked for, so both stay", id=label)
        more = {"scale": scale} if scale != 1 else {}
        made = plan.put(label, item["asset"], position, turn, locked=True, **more)
        if item["asset"] not in MOUNTED:
            plan.occupy(box, made["id"], 0.1 * grid)


def piece_sockets(item, pieces, assets):
    found = resolve(item["asset"], assets, pieces, item.get("variant", 0))
    return json.loads(found[1].get("mcp_sockets", "[]")) if found and found[0] != "collection" else []


def attach(plan, item, label):
    """Turn and move a piece so that its socket meets another placement's. None, and a reason, when they do not fit."""
    spec = options(item["attach"], "attach", ("to", "socket", "with"))
    target = next((p for p in plan.layout["placements"] if p["id"] == spec.get("to")), None)
    if target is None:
        plan.fail("attach", f"no earlier placement is called {spec.get('to')!r}", id=label)
        return None
    assets = plan.layout["assets"]
    there = next((s for s in piece_sockets(target, plan.pieces, assets) if s["id"] == spec.get("socket")), None)
    here = next((s for s in piece_sockets(item, plan.pieces, assets) if s["id"] == spec.get("with")), None)
    if there is None or here is None:
        plan.fail("attach", f"no socket {spec.get('socket') if there is None else spec.get('with')!r}", id=label)
        return None
    if here["label"] not in there["accepts"] or there["label"] not in here["accepts"]:
        plan.fail("attach", f"a {here['label']} socket does not fit a {there['label']} one", id=label)
        return None
    base = Matrix.Translation(target["position"]) @ Matrix.Rotation(math.radians(target["rotation_z"]), 4, "Z")
    out = base.to_3x3() @ Vector(there["direction"])
    mine = Vector(here["direction"])
    if abs(out.z) > 0.5:
        if out.z * mine.z > -0.5:
            plan.fail("attach", "the sockets do not face each other", id=label)
            return None
        turn = math.radians(target["rotation_z"] + item.get("rotation_z", 0))
    else:
        turn = math.atan2(-out.y, -out.x) - math.atan2(mine.y, mine.x)
    position = base @ Vector(there["position"]) - Matrix.Rotation(turn, 3, "Z") @ Vector(here["position"])
    return list(position), math.degrees(turn)


# --- dungeon


def route(start, goal, rooms, corridors, doors, width, height):
    """The cheapest way between two rooms through free cells: it likes corridors that exist and dislikes turns."""
    first = rooms[start]["centre"]
    queue = [(0.0, first, None, None)]
    came, best = {}, {}
    while queue:
        cost, cell, heading, previous = heapq.heappop(queue)
        if (cell, heading) in came:
            continue
        came[(cell, heading)] = previous
        if cell == rooms[goal]["centre"]:
            path, state = [], (cell, heading)
            while state is not None:
                path.append(state[0])
                state = came[state]
            return path[::-1]
        for index, (dx, dy) in enumerate(SIDES):
            after = (cell[0] + dx, cell[1] + dy)
            if not (0 < after[0] < width - 1 and 0 < after[1] < height - 1):
                continue
            here, there = owner(cell, rooms), owner(after, rooms)
            if there is not None and there not in (start, goal):
                continue
            step = 0.2 if there is not None else 0.45 if after in corridors else 1.0
            if here != there:
                step += 0.0 if frozenset((cell, after)) in doors else 4.0
            if heading is not None and heading != index:
                step += 0.8
            total = cost + step
            if total < best.get((after, index), math.inf) - 1e-9:
                best[(after, index)] = total
                heapq.heappush(queue, (total, after, index, (cell, heading)))
    return None


def owner(cell, rooms):
    for index, room in enumerate(rooms):
        x, y, w, d = room["rect"]
        if x <= cell[0] < x + w and y <= cell[1] < y + d:
            return index
    return None


def plan_dungeon(plan, rng, spec):
    layout, grid = plan.layout, plan.layout["grid"]
    width, height = layout["size"]
    ox, oy, oz = layout["origin"]
    count = whole(spec.get("rooms", 8), "dungeon.rooms", 2, 40)
    limits = spec.get("room_size", [3, 6])
    if not isinstance(limits, (list, tuple)) or len(limits) != 2:
        raise ValueError("dungeon.room_size must be [min, max]")
    small, large = (whole(v, "dungeon.room_size", 3, 20) for v in limits)
    if large < small:
        raise ValueError("dungeon.room_size must be [min, max]")
    loops, props = (
        number(spec.get("loops", 0.3), "dungeon.loops", 0, 1),
        number(spec.get("props", 0.5), "dungeon.props", 0, 1),
    )
    if small + 2 > min(width, height):
        raise ValueError(f"size {width} x {height} has no space for a room of {small} cells and its margin")

    rooms = []
    for _ in range(600):
        if len(rooms) == count:
            break
        w, d = min(rng.randint(small, large), width - 2), min(rng.randint(small, large), height - 2)
        x, y = rng.randint(1, width - 1 - w), rng.randint(1, height - 1 - d)
        if all(
            x >= a + aw + 1 or a >= x + w + 1 or y >= b + ad + 1 or b >= y + d + 1
            for a, b, aw, ad in (r["rect"] for r in rooms)
        ):
            rooms.append({"rect": [x, y, w, d], "centre": (x + w // 2, y + d // 2)})
    if len(rooms) < 2:
        raise ValueError("Fewer than two rooms fit; make size larger or room_size smaller")
    if len(rooms) < count:
        plan.fail("rooms", "no free space for more with a gap of one cell between them", wanted=count, got=len(rooms))
    rooms.sort(key=lambda room: (room["rect"][0] + room["rect"][1], room["rect"]))

    def apart(a, b):
        return sum(abs(p - q) for p, q in zip(rooms[a]["centre"], rooms[b]["centre"], strict=True))

    links, joined = [], {0}
    while len(joined) < len(rooms):
        a, b = min(
            ((a, b) for a in sorted(joined) for b in range(len(rooms)) if b not in joined), key=lambda p: (apart(*p), p)
        )
        links.append((a, b))
        joined.add(b)
    spare = sorted(
        (
            (a, b)
            for a in range(len(rooms))
            for b in range(a + 1, len(rooms))
            if (a, b) not in links and (b, a) not in links
        ),
        key=lambda p: (apart(*p), p),
    )
    links += [(*pair,) for pair in spare[: round(loops * len(rooms))]]
    corridors, doors, connections = set(), {}, []
    for a, b in links:
        path = route(a, b, rooms, corridors, doors, width, height)
        if path is None:  # cannot happen while rooms keep their gap; said, not assumed
            plan.fail("connection", "no way through", between=[f"room-{a + 1}", f"room-{b + 1}"])
            continue
        crossed = []
        for one, two in zip(path, path[1:], strict=False):
            inside, outside = owner(one, rooms), owner(two, rooms)
            if inside != outside:
                doors[frozenset((one, two))] = inside if inside is not None else outside
                crossed.append([list(one), list(two)])
        cells = [cell for cell in path if owner(cell, rooms) is None]
        corridors |= set(cells)
        connections.append(
            {
                "from": f"room-{a + 1}",
                "to": f"room-{b + 1}",
                "kind": "corridor",
                "cells": [list(c) for c in cells],
                "doors": crossed,
            }
        )

    region = {cell: "corridor" for cell in corridors}
    for index, room in enumerate(rooms):
        x, y, w, d = room["rect"]
        region.update({(i, j): f"room-{index + 1}" for i in range(x, x + w) for j in range(y, y + d)})

    # How far each room is from the first, along the connections: the exit goes to the far end.
    steps = {"room-1": 0}
    todo = ["room-1"]
    for name in todo:
        for link in connections:
            for one, two in ((link["from"], link["to"]), (link["to"], link["from"])):
                if one == name and two not in steps:
                    steps[two] = steps[name] + len(link["cells"]) + 1
                    todo.append(two)
    ranked = sorted(steps, key=lambda name: (-steps[name], name))
    last = ranked[0]
    treasure = next((name for name in ranked[1:] if name != "room-1"), None)

    def middle(cell):
        return ox + (cell[0] + 0.5) * grid, oy + (cell[1] + 0.5) * grid

    openings, stairs = set(), {}
    for role, name in (("entrance", "room-1"), ("exit", last)):
        choices = []
        for cell, holder in sorted(region.items()):
            if holder != name:
                continue
            for dx, dy in SIDES:
                out, far = (cell[0] + dx, cell[1] + dy), (cell[0] + 2 * dx, cell[1] + 2 * dy)
                around = [(out[0] + dy, out[1] + dx), (out[0] - dy, out[1] - dx)]
                if out not in region and far not in region and all(c not in region for c in around):
                    choices.append((cell, out, far, (dx, dy)))
        if not choices:
            plan.fail(role, f"{name} has no outer wall with two free cells behind it", room=name)
            continue
        cell, out, far, (dx, dy) = rng.choice(choices)
        region[out] = f"stairs-{role}"
        doors[frozenset((cell, out))] = role
        openings.add(frozenset((out, far)))
        stairs[out] = math.degrees(math.atan2(dy, dx)) - 90
        x, y = middle(cell)
        layout["entrances"].append(
            {
                "id": role,
                "position": [tidy(x), tidy(y), tidy(oz)],
                "direction": [dx, dy],
                "room": name,
                "leads": "up the stairs",
            }
        )

    layout["zones"] = [{"id": "dungeon", "kind": "dungeon", "rect": [0, 0, width, height]}]
    layout["rooms"] = [
        {
            "id": f"room-{i + 1}",
            "rect": room["rect"],
            "role": "start"
            if i == 0
            else "exit"
            if f"room-{i + 1}" == last
            else "treasure"
            if f"room-{i + 1}" == treasure
            else "room",
        }
        for i, room in enumerate(rooms)
    ]
    layout["connections"] = connections

    # Structure: a floor in every open cell, one wall on every border between regions, a corner where walls turn.
    walls, posts = {}, {}
    for cell in sorted(region):
        x, y = middle(cell)
        if cell in stairs:
            plan.put(f"stairs-{cell[0]}-{cell[1]}", "stairs", (x, y, oz), stairs[cell])
        else:
            plan.put(
                f"floor-{cell[0]}-{cell[1]}",
                "floor",
                (x, y, oz),
                rng.choice((0, 90, 180, 270)),
                variant=rng.randrange(4),
            )
        for dx, dy in SIDES:
            other = (cell[0] + dx, cell[1] + dy)
            edge = frozenset((cell, other))
            if region.get(other) == region[cell] or edge in walls or edge in openings:
                continue
            kind = "door" if edge in doors else "wall"
            pair = {region[cell], region.get(other)}
            if kind == "wall" and "corridor" in pair and None not in pair and rng.random() < 0.14:
                kind = "window"
            walls[edge] = kind
            along = 0 if dx == 0 else 90
            wx, wy = x + dx * grid / 2, y + dy * grid / 2
            plan.put(
                f"{kind}-{min(edge)[0]}-{min(edge)[1]}-{'y' if dx == 0 else 'x'}",
                kind,
                (wx, wy, oz),
                along,
                variant=rng.randrange(4),
            )
            ends = [(0.5, 0), (-0.5, 0)] if dx == 0 else [(0, 0.5), (0, -0.5)]
            for ex, ey in ends:
                point = (round(cell[0] + 0.5 + dx / 2 + ex), round(cell[1] + 0.5 + dy / 2 + ey))
                posts.setdefault(point, []).append("x" if dx == 0 else "y")
    for point, meets in sorted(posts.items()):
        if len(meets) != 2 or meets[0] != meets[1]:
            plan.put(f"corner-{point[0]}-{point[1]}", "corner", (ox + point[0] * grid, oy + point[1] * grid, oz))

    if treasure:
        room = rooms[int(treasure.split("-")[1]) - 1]
        x, y, w, d = room["rect"]
        centre = (ox + (x + w / 2) * grid, oy + (y + d / 2) * grid, oz)
        asset = "treasure" if "treasure" in layout["assets"] else "crate"
        box = plan.box(asset, centre[0], centre[1], math.radians(20))
        if blocker := plan.free(box):
            plan.fail("landmark", f"'{blocker}' is where the treasure would stand", id="treasure")
        else:
            made = plan.put("treasure", asset, centre, 20)
            plan.occupy(box, made["id"], 0.6)
            layout["landmarks"].append(
                {"id": "treasure", "asset": asset, "position": made["position"], "room": treasure}
            )

    def lined(edge):
        return walls.get(edge) == "wall"

    half = grid / 2
    for index, room in enumerate(rooms):
        x, y, w, d = room["rect"]
        name = f"room-{index + 1}"
        if min(w, d) >= 4:  # two rows of pillars, one cell in from the walls
            across = w <= d
            rows = (x + 1, x + w - 1) if across else (y + 1, y + d - 1)
            along = range(y + 1, y + d) if across else range(x + 1, x + w)
            for a in rows:
                for b in list(along)[:: 2 if len(along) % 2 else 3]:
                    px, py = (a, b) if across else (b, a)
                    position = (ox + px * grid, oy + py * grid, oz)
                    box = plan.box("pillar", position[0], position[1], 0)
                    if not plan.free(box, 0.5):
                        plan.occupy(box, plan.put(f"pillar-{px}-{py}", "pillar", position)["id"], 0.2)
        inner = [(i, j) for i in range(x, x + w) for j in range(y, y + d)]
        lit = 0
        for dx, dy in SIDES:  # torches in the middle of each side, more on a long one
            row = [c for c in inner if owner((c[0] + dx, c[1] + dy), rooms) != index]
            usable = [c for c in row if lined(frozenset((c, (c[0] + dx, c[1] + dy))))]
            places = usable[len(usable) // 2 : len(usable) // 2 + 1] if len(row) < 5 else usable[1::3]
            for cell in places:
                hang_torch(plan, cell, (dx, dy), middle(cell), oz, half)
                lit += 1
        if not lit:
            plan.fail("light", "no plain wall is free for a torch", room=name)
        for cx, cy, sx, sy in (
            (x, y, -1, -1),
            (x + w - 1, y, 1, -1),
            (x, y + d - 1, -1, 1),
            (x + w - 1, y + d - 1, 1, 1),
        ):
            if rng.random() > props:
                continue
            if any(frozenset(((cx, cy), (cx + a, cy + b))) in doors for a, b in SIDES):
                continue  # keep the way through a door open
            mx, my = middle((cx, cy))
            for _ in range(rng.randint(1, 3)):
                asset, turn = rng.choice(("barrel", "barrel", "crate")), rng.uniform(-25, 25)
                reach = half - 0.72
                px, py = mx + sx * reach - sx * rng.uniform(0, 0.75), my + sy * reach - sy * rng.uniform(0, 0.75)
                box = plan.box(asset, px, py, math.radians(turn))
                if not plan.free(box, 0.03):
                    plan.occupy(box, plan.put(f"{asset}-{cx}-{cy}", asset, (px, py, oz), turn)["id"], 0.0)
    for cell in sorted(corridors)[2::5]:
        for dx, dy in SIDES:
            if lined(frozenset((cell, (cell[0] + dx, cell[1] + dy)))):
                hang_torch(plan, cell, (dx, dy), middle(cell), oz, half)
                break


def hang_torch(plan, cell, side, centre, level, half):
    dx, dy = side
    turn = math.degrees(math.atan2(dx, -dy))  # the torch's +Y looks back into the cell
    position = (centre[0] + dx * half, centre[1] + dy * half, level)
    plan.put(f"torch-{cell[0]}-{cell[1]}", "torch", position, turn)


# --- village


def smooth_line(points, spacing=1.0):
    """A Catmull-Rom curve through the points, about one point per `spacing`."""
    ends = [points[0], *points, points[-1]]
    line = []
    for p0, p1, p2, p3 in zip(ends, ends[1:], ends[2:], ends[3:], strict=False):
        steps = max(2, int(math.dist(p1, p2) / spacing))
        for k in range(steps):
            t = k / steps
            line.append(
                tuple(
                    0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t + (3 * b - a - 3 * c + d) * t**3)
                    for a, b, c, d in zip(p0, p1, p2, p3, strict=True)
                )
            )
    return [*line, tuple(points[-1])]


def plan_village(plan, rng, spec, kit):
    layout, grid, ground = plan.layout, plan.layout["grid"], plan.ground
    ox, oy, _oz = layout["origin"]
    half = [layout["size"][0] * grid / 2, layout["size"][1] * grid / 2]
    count = whole(spec.get("houses", 10), "village.houses", 1, 60)
    road_width = number(spec.get("road_width", 3.5), "village.road_width", 1, 12)
    storeys = whole(spec.get("storeys", 2), "village.storeys", 1, 2)
    max_rise = number(spec.get("max_rise", 0.8), "village.max_rise", 0, 1.4)
    lamps, props = spec.get("lamps", True), number(spec.get("props", 0.5), "village.props", 0, 1)
    if min(half) < 10:
        raise ValueError("A village needs at least 20 m on each side; make size larger")
    wall_height = kit["wall_height"] if kit else 2.6

    def steepest(line):
        return max((here[1] for here in (ground.at(*p) for p in line) if here), default=0)

    # Roads: of a few candidates, the one over the gentlest ground.
    def candidates(ends, wander):
        for _ in range(8):
            (x0, y0), (x1, y1) = ends()
            length = math.dist((x0, y0), (x1, y1))
            nx, ny = -(y1 - y0) / length, (x1 - x0) / length
            middle = [
                (x0 + (x1 - x0) * t + nx * o, y0 + (y1 - y0) * t + ny * o)
                for t, o in ((0.33, rng.uniform(-wander, wander)), (0.66, rng.uniform(-wander, wander)))
            ]
            yield smooth_line([(x0, y0), *middle, (x1, y1)])

    main = min(
        candidates(
            lambda: (
                (ox - half[0], oy + rng.uniform(-0.25, 0.25) * half[1]),
                (ox + half[0], oy + rng.uniform(-0.25, 0.25) * half[1]),
            ),
            half[1] * 0.25,
        ),
        key=steepest,
    )
    plaza = main[len(main) // 2]
    way = rng.choice((-1, 1))
    side = min(
        candidates(lambda: (plaza, (plaza[0] + rng.uniform(-0.3, 0.3) * half[0], oy + way * half[1])), half[0] * 0.12),
        key=steepest,
    )
    roads = []
    for label, line in (("main-road", main), ("side-road", side)):
        missing = sum(ground.at(*p) is None for p in line)
        if missing:
            plan.fail("road", f"{missing} of {len(line)} points are beside the terrain", id=label)
        steep = steepest(line)
        if steep > 25:
            plan.fail("road", f"it climbs {steep:.0f} degrees at its steepest", id=label)
        roads.append({"id": label, "width": road_width, "points": [[tidy(v) for v in p] for p in line], "dense": line})
    layout["zones"] = [
        {"id": "village", "kind": "village", "centre": [tidy(ox), tidy(oy)], "half": half},
        {"id": "plaza", "kind": "plaza", "centre": [tidy(v) for v in plaza], "radius": 6},
    ]
    layout["connections"] = [
        {"from": "main-road", "to": "side-road", "kind": "junction", "position": [tidy(v) for v in plaza]}
    ]

    def on_road(box, gap):
        return any(box_to_road(box, road) < road["width"] / 2 + gap for road in roads)

    def seat(box, reach=1.0):
        """Lowest and highest ground under a box, or None beside the terrain."""
        x, y, hx, hy, angle = box
        c, s = math.cos(angle), math.sin(angle)
        found = []
        for a in (-1, -0.5, 0, 0.5, 1):
            for b in (-1, -0.5, 0, 0.5, 1):
                here = ground.at(
                    x + a * hx * reach * c - b * hy * reach * s, y + a * hx * reach * s + b * hy * reach * c
                )
                if here is None:
                    return None
                found.append(here[0])
        return min(found), max(found)

    # The landmark stands on the plaza, across from the side road.
    asset = "landmark" if "landmark" in layout["assets"] else "well"
    placed = False
    for distance in (2.0, 2.6, 3.4, 4.4):
        for turn in (0, 25, -25, 50, -50):
            angle = math.radians(90 * -way + turn)
            x = plaza[0] + math.cos(angle) * (road_width / 2 + distance)
            y = plaza[1] + math.sin(angle) * (road_width / 2 + distance)
            box, here = plan.box(asset, x, y, 0), ground.at(x, y)
            if here and here[1] <= 20 and not on_road(box, 0.2) and not plan.free(box, 0.5):
                made = plan.put("landmark", asset, (x, y, here[0]), 0)
                plan.occupy(box, made["id"], 1.6)
                layout["landmarks"].append(
                    {"id": "landmark", "asset": asset, "position": made["position"], "zone": "plaza"}
                )
                placed = True
                break
        if placed:
            break
    if not placed:
        plan.fail("landmark", "no level, free spot beside the plaza", asset=asset)

    spots = [(road, k, sign) for road in roads for k in range(3, len(road["dense"]) - 3) for sign in (-1, 1)]
    rng.shuffle(spots)
    refused = {"space": 0, "slope": 0, "terrain": 0}
    built = 0
    for road, k, sign in spots:
        if built == count:
            break
        length = rng.choice((2, 3, 3, 4))
        endways = length <= 3 and rng.random() < 0.35  # the gable faces the road
        front, deep = (2, length) if endways else (length, 2)
        (x0, y0), (x1, y1) = road["dense"][k - 1], road["dense"][k + 1]
        dx, dy = (x1 - x0) / math.dist((x0, y0), (x1, y1)), (y1 - y0) / math.dist((x0, y0), (x1, y1))
        away = (-dy * sign, dx * sign)
        offset = road["width"] / 2 + rng.uniform(1.3, 2.6) + deep * grid / 2
        x, y = road["dense"][k][0] + away[0] * offset, road["dense"][k][1] + away[1] * offset
        angle = math.atan2(-away[0], away[1])  # local +Y looks away from the road
        box = (x, y, front * grid / 2 + 0.35, deep * grid / 2 + 0.35, angle)
        if (
            any(abs(c[i] - layout["origin"][i]) > half[i] for c in corners(box) for i in (0, 1))
            or on_road(box, 0.5)
            or plan.free(box, 1.2)
        ):
            refused["space"] += 1
            continue
        level = seat(box)
        if level is None:
            refused["terrain"] += 1
            continue
        fx, fy = x - away[0] * (deep * grid / 2 + 0.6), y - away[1] * (deep * grid / 2 + 0.6)
        doorstep = ground.at(fx, fy)
        base = level[1] + 0.04
        if level[1] - level[0] > max_rise or doorstep is None or base - doorstep[0] > max(layout["agent_step"], 0.05):
            refused["slope"] += 1
            continue
        built += 1
        label = f"house-{built}"
        tall = rng.randint(1, storeys)
        plan.occupy(box, label, 1.0)
        entrance = make_house(plan, rng, label, (x, y, base), angle, length, endways, tall, grid, wall_height)
        layout["groups"].append(
            {
                "id": label,
                "kind": "house",
                "position": [tidy(x), tidy(y), tidy(base)],
                "rotation_z": tidy(math.degrees(angle)),
                "half": [tidy(front * grid / 2), tidy(deep * grid / 2)],
                "storeys": tall,
            }
        )
        layout["entrances"].append(entrance)
        if rng.random() < props:  # something by the front wall, beside the door
            for _ in range(rng.randint(1, 2)):
                thing, turn = rng.choice(("barrel", "crate")), rng.uniform(-20, 20)
                along = rng.choice((-1, 1)) * (front * grid / 2 - 0.45 - rng.uniform(0, 0.3))
                bx = x - away[0] * (deep * grid / 2 + 0.62) + away[1] * along
                by = y - away[1] * (deep * grid / 2 + 0.62) - away[0] * along
                thing_box, here = plan.box(thing, bx, by, angle), ground.at(bx, by)
                near = math.dist((bx, by), entrance["position"][:2])
                others = [item for item in plan.boxes if item[2] != label]
                if (
                    here
                    and near > 1.0
                    and all(penetration(thing_box, item[0]) < 0 for item in others)
                    and not on_road(thing_box, 0)
                ):
                    made = plan.put(f"{thing}-{label}", thing, (bx, by, here[0]), math.degrees(angle) + turn)
                    plan.occupy(thing_box, made["id"], 0.0)
    if built < count:
        why = ", ".join(f"{n} for {k}" for k, n in refused.items() if n) or "no spots left"
        plan.fail("houses", f"spots along the roads were refused: {why}", wanted=count, got=built)

    if lamps:
        for road in roads:
            for k in range(6, len(road["dense"]) - 4, 11):
                sign = 1 if (k // 11) % 2 else -1
                (x0, y0), (x1, y1) = road["dense"][k - 1], road["dense"][k + 1]
                span = math.dist((x0, y0), (x1, y1))
                away = (-(y1 - y0) / span * sign, (x1 - x0) / span * sign)
                reach = road["width"] / 2 + 0.45
                x, y = road["dense"][k][0] + away[0] * reach, road["dense"][k][1] + away[1] * reach
                turn, here = math.atan2(-away[1], -away[0]), ground.at(x, y)  # the arm reaches over the road
                post = (x, y, 0.2, 0.2, turn)
                if (
                    here
                    and not plan.free(post, 0.3)
                    and all(to_segments(x, y, r["dense"]) > r["width"] / 2 + 0.2 for r in roads)
                ):
                    made = plan.put(
                        f"lamp-{road['id']}-{k}", "lamp", (x, y, here[0]), math.degrees(turn), footprint=[0.2, 0.2]
                    )
                    plan.occupy(post, made["id"], 0.3)

    for index, rule in enumerate(layout["biomes"]):
        scatter(plan, rng, rule, index, roads, half)
    for road in roads:
        del road["dense"]
    layout["roads"] = roads


def make_house(plan, rng, label, base, angle, length, endways, storeys, grid, wall_height):
    """Two cells deep under one roof. Local X runs along the ridge; endways turns that to face the road with a gable."""
    turn = angle + (math.pi / 2 if endways else 0)
    c, s = math.cos(turn), math.sin(turn)

    def put(kind, x, y, z, rotation, suffix):
        position = (base[0] + x * c - y * s, base[1] + x * s + y * c, base[2] + z)
        return plan.put(
            f"{label}-{kind}-{suffix}",
            kind,
            position,
            math.degrees(turn) + rotation,
            variant=rng.randrange(4),
            group=label,
        )

    reach = length * grid / 2
    columns = [(a + 0.5) * grid - reach for a in range(length)]
    door = ("end", rng.choice((-1, 1))) if endways else ("front", rng.randrange(length))
    entrance = None
    for a, x in enumerate(columns):
        for b, y in enumerate((-grid / 2, grid / 2)):
            put("floor", x, y, 0, 0, f"{a}-{b}")
            if plan.ground.tree is not None:
                put("foundation", x, y, 0, 0, f"{a}-{b}")
    # Outside is each wall's -Y: 0 on the front, 180 on the back, -90 and 90 on the ends.
    for level in range(storeys):
        z = level * wall_height
        sides = [("front", a, x, -grid, 0) for a, x in enumerate(columns)]
        sides += [("back", a, x, grid, 180) for a, x in enumerate(columns)]
        # with a quarter turn, local -X faces the road
        sides += [("end", b, -reach, y, -90) for b, y in ((-1, -grid / 2), (1, grid / 2))]
        sides += [("far", b, reach, y, 90) for b, y in ((-1, -grid / 2), (1, grid / 2))]
        for side, index, x, y, rotation in sides:
            kind = "window" if rng.random() < (0.55 if side in ("front", "end") else 0.35) else "wall"
            if level == 0 and (side, index) == door:
                kind = "door"
                out = {"front": (0, -1), "end": (-1, 0)}[side]
                front = (x + out[0] * 0.6, y + out[1] * 0.6)
                spot = (base[0] + front[0] * c - front[1] * s, base[1] + front[0] * s + front[1] * c)
                here = plan.ground.at(*spot)
                entrance = {
                    "id": f"{label}-door",
                    "position": [tidy(spot[0]), tidy(spot[1]), tidy(here[0] if here else base[2])],
                    "direction": [tidy(-(out[0] * c - out[1] * s)), tidy(-(out[0] * s + out[1] * c))],
                    "group": label,
                    "closed": True,
                }
            put(kind, x, y, z, rotation, f"{level}-{side}-{index}")
        for x in (-reach, reach):
            for y in (-grid, grid):
                put("corner", x, y, z, 0, f"{level}-{'a' if x < 0 else 'b'}{'a' if y < 0 else 'b'}")
    top = storeys * wall_height
    for a, x in enumerate(columns):
        put("roof", x, -grid / 2, top, 0, f"{a}-0")
        put("roof", x, grid / 2, top, 180, f"{a}-1")
    put("gable", -reach, 0, top, -90, "a")
    put("gable", reach, 0, top, 90, "b")
    return entrance


def scatter(plan, rng, rule, index, roads, half):
    """Plants and rocks by rule: darts thrown until the count is met or the tries run out, then what is missing is said."""
    ox, oy, _oz = plan.layout["origin"]
    names = rule["asset"] if isinstance(rule["asset"], list) else [rule["asset"]]
    label = rule.get("id") or f"biome-{index + 1}"
    known = [name for name in names if resolve(name, plan.layout["assets"], plan.pieces)]
    for name in sorted(set(names) - set(known)):
        plan.fail("biome", f"nothing is called {name!r}", id=label)
    if not known:
        return
    refused = {"slope or height": 0, "clearance": 0, "terrain": 0}
    got = 0
    for _ in range(rule["count"] * 30):
        if got == rule["count"]:
            break
        x, y = ox + rng.uniform(-1, 1) * half[0], oy + rng.uniform(-1, 1) * half[1]
        here = plan.ground.at(x, y)
        if here is None:
            refused["terrain"] += 1
            continue
        if here[1] > rule["max_slope"] or not rule["min_height"] <= here[0] <= rule["max_height"]:
            refused["slope or height"] += 1
            continue
        gap = rule["clearance"]
        spot = (x, y, 0.15, 0.15, 0.0)
        if any(to_segments(x, y, road["dense"]) < road["width"] / 2 + gap for road in roads) or plan.free(spot, gap):
            refused["clearance"] += 1
            continue
        got += 1
        size = rng.uniform(*rule["scale"])
        made = plan.put(
            f"{label}-{got}",
            rng.choice(known),
            (x, y, here[0] - 0.03),
            rng.uniform(0, 360),
            scale=tidy(size),
            biome=label,
            footprint=[0.15, 0.15],
        )
        plan.occupy(spot, made["id"], gap)
    if got < rule["count"]:
        why = ", ".join(f"{n} for {k}" for k, n in refused.items() if n)
        plan.fail("biome", f"{rule['count'] * 30} tries were refused: {why}", id=label, wanted=rule["count"], got=got)


def read_biomes(raw):
    rules = []
    if not isinstance(raw, list) or len(raw) > 16:
        raise ValueError("biomes must list up to 16 rules")
    for rule in raw:
        allowed = ("asset", "count", "max_slope", "min_height", "max_height", "clearance", "scale", "id")
        rule = options(rule, "A biome rule", allowed)
        names = rule.get("asset")
        if not names or not all(isinstance(n, str) for n in (names if isinstance(names, list) else [names])):
            raise ValueError("A biome rule needs an asset: a name or a list of names")
        scale = rule.get("scale", [0.8, 1.2])
        if not isinstance(scale, (list, tuple)) or len(scale) != 2:
            raise ValueError("biomes.scale must be [min, max]")
        rules.append(
            {
                "asset": names,
                "count": whole(rule.get("count", 20), "biomes.count", 1, 2000),
                "max_slope": number(rule.get("max_slope", 30), "biomes.max_slope", 0, 90),
                "min_height": number(rule.get("min_height", -1e5), "biomes.min_height", -1e5, 1e5),
                "max_height": number(rule.get("max_height", 1e5), "biomes.max_height", -1e5, 1e5),
                "clearance": number(rule.get("clearance", 1.5), "biomes.clearance", 0, 50),
                "scale": [number(v, "biomes.scale", 0.01, 100) for v in scale],
                **({"id": str(rule["id"])[:40]} if rule.get("id") else {}),
            }
        )
    return rules


# --- storing layouts


def text_name(name):
    return f"{name}.layout"


def stored(name):
    text = bpy.data.texts.get(text_name(name))
    if text is None:
        return None
    try:
        return check_layout(json.loads(text.as_string()))
    except json.JSONDecodeError as error:
        raise ValueError(f"The text {text.name!r} is not valid JSON (line {error.lineno})") from None


def check_layout(layout):
    if not isinstance(layout, dict) or layout.get("format") != FORMAT:
        raise ValueError(f"Not a {FORMAT} layout")
    if unknown := sorted(set(layout) - LAYOUT_KEYS):
        raise ValueError(f"The layout has the unknown key '{unknown[0]}'")
    if layout.get("type") not in ("dungeon", "village"):
        raise ValueError("The layout's type must be dungeon or village")
    number(layout.get("grid"), "layout.grid", 0.5, 20)
    if len(layout.get("placements", [])) > MAX_PLACEMENTS:
        raise ValueError(f"The layout has more than {MAX_PLACEMENTS} placements")
    seen = set()
    for item in layout.get("placements", []):
        position = item.get("position") if isinstance(item, dict) else None
        if (
            not position
            or len(position) != 3
            or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in position)
            or not isinstance(item.get("asset"), str)
            or not isinstance(item.get("id"), str)
        ):
            raise ValueError("Every placement in a layout needs id, asset and a position of 3 numbers")
        if item["id"] in seen:
            raise ValueError(f"Two placements are called '{item['id']}'")
        seen.add(item["id"])
        number(item.get("rotation_z", 0), "layout.rotation_z", -1e4, 1e4)
        number(item.get("scale", 1), "layout.scale", 0.001, 1000)
    return {
        **{
            key: []
            for key in (
                "zones",
                "rooms",
                "connections",
                "roads",
                "landmarks",
                "biomes",
                "entrances",
                "groups",
                "unsatisfied",
            )
        },
        "assets": {},
        "terrain": None,
        **layout,
    }


def dump(layout):
    """Readable JSON: one line for each placement and other record."""
    lines = []
    for key, value in layout.items():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            body = ",\n  ".join(json.dumps(item) for item in value)
            lines.append(f' "{key}": [\n  {body}\n ]')
        else:
            lines.append(f' "{key}": {json.dumps(value)}')
    return "{\n" + ",\n".join(lines) + "\n}\n"


def output_file(path, suffix):
    if not isinstance(path, str) or not os.path.isabs(path) or not path.endswith(suffix):
        raise ValueError(f"The output path must be absolute and end in {suffix}")
    return mcp_output_path(path, (suffix,), create_dirs=False)


def write_file(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".part-", dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def load(args, name):
    if args.get("layout") is not None and args.get("path") is not None:
        raise ValueError("Give layout or path, not both")
    if args.get("layout") is not None:
        return check_layout(args["layout"])
    if args.get("path") is not None:
        path = mcp_output_path(args["path"], (".json",), create_dirs=False)
        if not os.path.isfile(path) or os.path.getsize(path) > 32 * 1024 * 1024:
            raise ValueError("path must be a layout .json file of at most 32 MB")
        with open(path, encoding="utf-8") as handle:
            try:
                return check_layout(json.load(handle))
            except json.JSONDecodeError:
                raise ValueError("path is not a valid JSON file") from None
    layout = stored(name)
    if layout is None:
        raise ValueError(f"No layout is stored for {name!r}: run generate first, or give layout or path")
    return layout


def level_objects(name):
    collection = bpy.data.collections.get(name)
    if collection is None:
        return None, []
    return collection, [obj for obj in collection.objects if obj.get("mcp_level") == name]


def moved(obj):
    home = obj.get("mcp_home")
    if home is None:
        return False
    return any(abs(a - b) > 1e-3 for a, b in zip((v for row in obj.matrix_basis for v in row), home, strict=True))


def scene_locks(name):
    """Placements for objects locked in the scene, where they stand now."""
    found = {}
    for obj in level_objects(name)[1]:
        if obj.get("mcp_locked") and obj.get("mcp_placement"):
            position, rotation, scale = obj.matrix_basis.decompose()
            source = obj.get("mcp_source_scale", 1.0)
            item = {
                "id": obj["mcp_placement"],
                "asset": obj["mcp_asset"],
                "position": [tidy(v) for v in position],
                "rotation_z": tidy(math.degrees(rotation.to_euler().z - obj.get("mcp_source_turn", 0.0)) % 360),
                "locked": True,
            }
            if abs(scale.x / source - 1) > 1e-3:
                item["scale"] = tidy(scale.x / source)
            found[item["id"]] = item
    return found


# --- operations


def generate(args, name):
    kind = args.get("type", "dungeon")
    if kind not in ("dungeon", "village"):
        raise ValueError("type must be dungeon or village")
    seed = args.get("seed", 0)
    whole(seed, "seed", -(2**31), 2**31)
    pieces, kit = kit_pieces(args.get("kit", "Kit"))
    grid = number(args.get("grid") or (kit["grid"] if kit else 2), "grid", 1, 8)
    size = args.get("size") or ([24, 20] if kind == "dungeon" else [32, 26])
    if not isinstance(size, (list, tuple)) or len(size) != 2:
        raise ValueError("size must be [columns, rows]")
    size = [whole(v, "size", 5, 100) for v in size]
    origin = args.get("origin") or [0, 0, 0]
    if len(origin) != 3:
        raise ValueError("origin must be 3 numbers")
    origin = [number(v, "origin", -1e5, 1e5) for v in origin]
    if kind == "dungeon" and args.get("terrain"):
        raise ValueError("A dungeon has its own floors: terrain is for a village")
    assets = args.get("assets") or {}
    if not isinstance(assets, dict) or not all(isinstance(v, str) for v in assets.values()):
        raise ValueError("assets maps a name to an object or collection name")
    agent = read_agent(args)
    before = stored(name)
    if before is not None and args.get("on_exists", "error") != "replace":
        raise ValueError(f"A layout is stored for {name!r}; set on_exists to replace, or use another name")
    carried = {}
    if before is not None:
        carried = {
            p["id"]: {k: v for k, v in p.items() if k not in ("biome",)}
            for p in before["placements"]
            if p.get("locked")
        }
        carried.update(scene_locks(name))
    authored = args.get("placements") or []
    if not isinstance(authored, list) or len(authored) > 500:
        raise ValueError("placements must list up to 500 pieces")
    given = {item.get("id") for item in authored if isinstance(item, dict)}
    target = output_file(args["output_path"], ".json") if args.get("output_path") else None
    layout = {
        "format": FORMAT,
        "name": name,
        "type": kind,
        "seed": seed,
        "grid": grid,
        "size": size,
        "origin": origin,
        "kit": args.get("kit", "Kit"),
        "terrain": args.get("terrain"),
        "assets": assets,
        "zones": [],
        "rooms": [],
        "connections": [],
        "roads": [],
        "landmarks": [],
        "biomes": read_biomes(args.get("biomes") or []),
        "entrances": [],
        "groups": [],
        "placements": [],
        "unsatisfied": [],
    }
    plan = Plan(layout, pieces, Ground(args.get("terrain"), origin[2]))
    add_authored(plan, authored, [item for key, item in carried.items() if key not in given])
    rng = random.Random(f"{seed}:{kind}")
    if kind == "dungeon":
        if layout["biomes"]:
            plan.fail("biome", "biome rules only apply to a village")
        plan_dungeon(plan, rng, options(args.get("dungeon"), "dungeon", ("rooms", "room_size", "loops", "props")))
    else:
        spec = options(
            args.get("village"), "village", ("houses", "road_width", "storeys", "max_rise", "lamps", "props")
        )
        layout["agent_step"] = agent["step"]
        try:
            plan_village(plan, rng, spec, kit)
        finally:
            del layout["agent_step"]
    if len(layout["placements"]) > MAX_PLACEMENTS:
        raise ValueError(f"That is {len(layout['placements'])} pieces, over {MAX_PLACEMENTS}; make the level smaller")
    text = bpy.data.texts.get(text_name(name)) or bpy.data.texts.new(text_name(name))
    text.clear()
    body = dump(layout)
    text.write(body)
    if target:
        write_file(target, body.encode("utf-8"))
    counts = {}
    for item in layout["placements"]:
        counts[item["asset"]] = counts.get(item["asset"], 0) + 1
    notes = [f"Change the text {text.name!r} or lock placements in it, then build"]
    if kit is None:
        notes.append(f"No kit {layout['kit']!r} yet: make it with modular-kit on a grid of {grid:g} before building")
    return {
        "layout_text": text.name,
        "output_path": target,
        "summary": {
            "placements": len(layout["placements"]),
            "by_asset": counts,
            "rooms": len(layout["rooms"]),
            "connections": len(layout["connections"]),
            "houses": len(layout["groups"]),
            "locked": sum(bool(p.get("locked")) for p in layout["placements"]),
            "bounds": bounds_of(layout),
            "landmarks": layout["landmarks"],
        },
        "unsatisfied": layout["unsatisfied"],
        "ok": not layout["unsatisfied"],
        "notes": notes,
        **({"layout": layout} if args.get("include_layout") else {}),
        "type": kind,
    }


def bounds_of(layout):
    points = [item["position"] for item in layout["placements"]]
    if not points:
        return None
    return [[tidy(min(p[i] for p in points)) for i in range(3)], [tidy(max(p[i] for p in points)) for i in range(3)]]


def simple_material(name, light, dark, scale):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    shader = next(node for node in tree.nodes if node.type == "BSDF_PRINCIPLED")
    shader.inputs["Roughness"].default_value = 0.95
    place, noise = tree.nodes.new("ShaderNodeTexCoord"), tree.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value, noise.inputs["Detail"].default_value = scale, 8.0
    ramp = tree.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[1].position = 0.35, 0.68
    ramp.color_ramp.elements[0].color, ramp.color_ramp.elements[1].color = (*dark, 1), (*light, 1)
    bump = tree.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value, bump.inputs["Distance"].default_value = 0.4, 0.05
    tree.links.new(place.outputs["Object"], noise.inputs["Vector"])
    tree.links.new(noise.outputs[0], ramp.inputs["Fac"])
    tree.links.new(noise.outputs[0], bump.inputs["Height"])
    tree.links.new(ramp.outputs["Color"], shader.inputs["Base Color"])
    tree.links.new(bump.outputs["Normal"], shader.inputs["Normal"])
    material.diffuse_color = (*light, 1)
    return material


def road_mesh(name, road, ground, lift):
    """A strip laid on the ground, a few points wide so it follows a slope both ways."""
    points, across = road["points"], 7
    vertices, faces = [], []
    for k, (x, y) in enumerate(points):
        (x0, y0), (x1, y1) = points[max(0, k - 1)], points[min(len(points) - 1, k + 1)]
        span = max(math.dist((x0, y0), (x1, y1)), 1e-9)
        nx, ny = -(y1 - y0) / span, (x1 - x0) / span
        ragged = 1 + 0.07 * math.sin(k * 1.7) + 0.05 * math.sin(k * 0.73 + 1)
        for j in range(across):
            o = (j / (across - 1) - 0.5) * road["width"] * ragged
            here = ground.at(x + nx * o, y + ny * o)
            edge = j in (0, across - 1)
            z = here[0] if here else (vertices[-1][2] if vertices else 0.0)
            vertices.append((x + nx * o, y + ny * o, z + (0.004 if edge else lift)))
    for k in range(len(points) - 1):
        for j in range(across - 1):
            a = k * across + j
            faces.append((a, a + across, a + across + 1, a + 1)[::-1])
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    if mesh.polygons and mesh.polygons[0].normal.z < 0:
        mesh.flip_normals()
    return mesh


def join_sockets(level, pieces, assets):
    """Find sockets that meet and check that their labels may."""
    spots = {}
    ends = 0
    for item, matrix in level:
        turn = matrix.to_3x3()
        for socket in piece_sockets(item, pieces, assets):
            p, d = matrix @ Vector(socket["position"]), turn @ Vector(socket["direction"])
            spots.setdefault(tuple(round(v * 50) for v in p), []).append((item["id"], socket, d))
            ends += socket["label"] == "wall-end"
    joined, wrong, held = 0, [], 0
    for found in spots.values():
        for k, (one, a, da) in enumerate(found):
            fits = False
            for m, (two, b, db) in enumerate(found):
                if two == one or da.dot(db) > -0.99:
                    continue
                if b["label"] in a["accepts"] and a["label"] in b["accepts"]:
                    fits = True
                    joined += m > k
                elif m > k:
                    wrong.append({"between": [one, two], "labels": [a["label"], b["label"]]})
            held += fits and a["label"] == "wall-end"
    return {"joined": joined, "mismatched": wrong[:20], "mismatch_count": len(wrong), "open_wall_ends": ends - held}


def build(args, name):
    layout = load(args, name)
    kit_name = args.get("kit") or layout.get("kit") or "Kit"
    pieces, kit = kit_pieces(kit_name)
    grid, assets = layout["grid"], {**layout["assets"], **(args.get("assets") or {})}
    needs_kit = any(p["asset"] in STRUCTURE for p in layout["placements"])
    if needs_kit and kit is None:
        raise ValueError(f"No kit named {kit_name!r}: make it with modular-kit (grid {grid:g}) first")
    if kit is not None and needs_kit and abs(kit["grid"] - grid) > 1e-6:
        raise ValueError(f"The layout's grid is {grid:g} but the kit's is {kit['grid']:g}: pieces would not meet")
    absent = {p["asset"] for p in layout["placements"] if resolve(p["asset"], assets, pieces) is None}
    if lacking := sorted(absent & STRUCTURE):
        raise ValueError(f"The kit has no piece for: {', '.join(lacking)}")
    collection, present = level_objects(name)
    if collection is not None and args.get("on_exists", "error") != "replace":
        raise ValueError(f"Collection {name!r} already exists; set on_exists to replace, or use another name")
    if collection is not None and collection.get("mcp_owner") != OWNER:
        raise ValueError(f"Collection {name!r} was not made by {OWNER}, so it is left alone")
    shifted = [obj.name for obj in present if moved(obj) and not obj.get("mcp_locked")]
    if shifted and not args.get("discard_edits"):
        raise ValueError(
            f"{len(shifted)} objects were moved by hand ({', '.join(shifted[:4])}): set their custom property mcp_locked "
            "to 1 to keep them, or set discard_edits"
        )
    materials = options(args.get("materials"), "materials", ("ground", "road"))
    for wanted in materials.values():
        if wanted not in bpy.data.materials:
            raise ValueError(f"No material named {wanted!r}")
    ground = Ground(layout["terrain"], layout.get("origin", [0, 0, 0])[2])
    target = output_file(args["output_path"], ".json") if args.get("output_path") else None

    # Everything is checked; from here on the scene changes.
    locks = scene_locks(name)
    kept = {}
    for obj in present:
        if obj.get("mcp_locked") and obj.get("mcp_placement"):
            kept[obj["mcp_placement"]] = obj
            continue
        data = obj.data
        bpy.data.objects.remove(obj)
        if data is not None and not data.users and data.get("mcp_level") == name:
            {"Mesh": bpy.data.meshes}.get(type(data).__name__, bpy.data.lights).remove(data)
    if collection is None:
        collection = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(collection)
        collection["mcp_owner"] = OWNER
    for key, item in locks.items():  # the plan follows what was locked by hand
        at = next((k for k, p in enumerate(layout["placements"]) if p["id"] == key), None)
        if at is None:
            layout["placements"].append(item)
        else:
            layout["placements"][at] = {**layout["placements"][at], **item}

    unsatisfied = [
        {
            "rule": "asset",
            "reason": f"nothing is called {asset!r}, so {sum(p['asset'] == asset for p in layout['placements'])} placements were left out",
        }
        for asset in sorted(absent)
    ]
    level, counts, lamps = [], {}, []
    for item in layout["placements"]:
        found = resolve(item["asset"], assets, pieces, item.get("variant", 0))
        if found is None:
            continue
        matrix = Matrix.Translation(item["position"]) @ Matrix.Rotation(math.radians(item.get("rotation_z", 0)), 4, "Z")
        matrix = matrix @ Matrix.Scale(item.get("scale", 1), 4)
        level.append((item, matrix))
        counts[item["asset"]] = counts.get(item["asset"], 0) + 1
        if item["asset"] in ("torch", "lamp"):
            lamps.append(matrix)
        if item["id"] in kept:
            continue
        kind, source = found
        label = f"{name}_{item['id']}"
        if kind == "collection":
            obj = bpy.data.objects.new(label, None)
            obj.instance_type, obj.instance_collection = "COLLECTION", source
        elif kind == "piece":
            obj = bpy.data.objects.new(label, source.data)
        else:
            obj = source.copy()  # shares the mesh and keeps the modifiers
            obj.name = label
            obj.parent = None
            obj.hide_viewport = obj.hide_render = False
            own = source.matrix_basis.to_3x3()
            obj["mcp_source_scale"] = own.to_scale().x
            obj["mcp_source_turn"] = own.to_euler().z
            matrix = matrix @ own.to_4x4()
        collection.objects.link(obj)
        obj.matrix_basis = matrix
        obj["mcp_level"], obj["mcp_placement"], obj["mcp_asset"] = name, item["id"], item["asset"]
        obj["mcp_home"] = [v for row in obj.matrix_basis for v in row]
        if item.get("locked"):
            obj["mcp_locked"] = 1

    def extra(label, data):
        obj = bpy.data.objects.new(f"{name}_{label}", data)
        data["mcp_level"] = name
        obj["mcp_level"] = name
        collection.objects.link(obj)
        return obj

    if layout["type"] == "village":
        looks = {
            "ground": ((0.115, 0.2, 0.045), (0.05, 0.1, 0.022), 0.9),
            "road": ((0.25, 0.17, 0.095), (0.135, 0.09, 0.05), 1.6),
        }
        for role, look in looks.items():
            if role not in materials:
                own = f"{name}_{role}"
                materials[role] = own
                if own not in bpy.data.materials:
                    simple_material(own, *look)
        if layout["terrain"] is None:
            ox, oy, oz = layout["origin"]
            reach = [v * grid / 2 * 1.5 for v in layout["size"]]
            mesh = bpy.data.meshes.new(f"{name}_ground")
            mesh.from_pydata(
                [(ox + a * reach[0], oy + b * reach[1], oz) for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))],
                [],
                [(0, 1, 2, 3)],
            )
            mesh.materials.append(bpy.data.materials[materials["ground"]])
            extra("ground", mesh)
        for index, road in enumerate(layout["roads"]):
            mesh = road_mesh(f"{name}_{road['id']}", road, ground, 0.03 + 0.012 * index)
            mesh.materials.append(bpy.data.materials[materials["road"]])
            extra(road["id"], mesh)
    if args.get("lights", True):
        spots = lamps[:: max(1, math.ceil(len(lamps) / MAX_LIGHTS))]
        for k, matrix in enumerate(spots):
            torch = layout["type"] == "dungeon"
            data = bpy.data.lights.new(f"{name}_light_{k + 1}", "POINT")
            data.energy, data.color, data.shadow_soft_size = (90 if torch else 60), (1.0, 0.5, 0.17), 0.1
            thick = kit["thickness"] / 2 if kit else 0.2
            obj = extra(f"light_{k + 1}", data)
            obj.location = matrix @ Vector((0, thick + 0.42, 2.12) if torch else (0.6, 0, 1.78))
    if args.get("hide_kit", True) and kit is not None:
        source = bpy.data.collections[kit_name]
        source.hide_viewport = source.hide_render = True

    sockets = join_sockets(level, pieces, assets)
    text = bpy.data.texts.get(text_name(name)) or bpy.data.texts.new(text_name(name))
    text.clear()
    body = dump(layout)
    text.write(body)
    if target:
        write_file(target, body.encode("utf-8"))
    bpy.context.view_layer.update()
    notes = ["Pieces share the kit's meshes: rebuild the kit with on_exists replace and the level follows"]
    if args.get("hide_kit", True) and kit is not None:
        notes.append(f"The kit's master pieces in {kit_name!r} are hidden")
    if args.get("lights", True) and len(lamps) > MAX_LIGHTS:
        notes.append(f"There are {len(lamps)} torches or lamps: only {len(spots)} have a light, {MAX_LIGHTS} at most")
    return {
        "collection": name,
        "placed": counts,
        "objects": len([o for o in collection.objects if o.get("mcp_level") == name]),
        "kept_locked": sorted(kept)[:50],
        "sockets": sockets,
        "output_path": target,
        "unsatisfied": unsatisfied + layout["unsatisfied"],
        "ok": not unsatisfied and not layout["unsatisfied"] and not sockets["mismatch_count"],
        "notes": notes,
        **({"layout": layout} if args.get("include_layout") else {}),
        "type": layout["type"],
    }


def read_agent(args):
    given = options(args.get("agent"), "agent", tuple(AGENT))
    agent = {**AGENT, **given}
    limits = {"radius": (0.05, 5), "height": (0.2, 20), "step": (0.01, 3), "max_slope": (1, 80)}
    return {key: number(agent[key], f"agent.{key}", *limits[key]) for key in AGENT}


class Walk:
    """Where an upright capsule can stand, sampled with rays, and how far it gets on foot."""

    def __init__(self, agent, low, high, spacing, floor, ceiling):
        self.agent, self.low, self.spacing = agent, low, spacing
        self.columns = [max(1, int((high[i] - low[i]) / spacing) + 1) for i in (0, 1)]
        self.scene, self.graph = bpy.context.scene, bpy.context.evaluated_depsgraph_get()
        self.ceiling, self.floor = ceiling, floor
        self.tree = self.solid(high)
        self.flat = math.cos(math.radians(agent["max_slope"]))
        self.layers = {}
        for i in range(self.columns[0]):
            for j in range(self.columns[1]):
                if found := self.column(*self.point(i, j)):
                    self.layers[(i, j)] = found
        self.open = self.widen()
        self.reached = set()

    def point(self, i, j):  # a little off the grid, so rays do not run along the pieces' edges
        return self.low[0] + (i + 0.513) * self.spacing, self.low[1] + (j + 0.487) * self.spacing

    def solid(self, high):
        """All visible meshes as one tree: far quicker to cast at than a scene of many objects. None if too large."""
        points, faces = [], []
        for instance in self.graph.object_instances:
            obj = instance.object
            if obj.type != "MESH":
                continue
            matrix = instance.matrix_world.copy()
            box = [matrix @ Vector(corner) for corner in obj.bound_box]
            if any(max(p[k] for p in box) < self.low[k] or min(p[k] for p in box) > high[k] for k in (0, 1)):
                continue
            mesh = obj.data
            if len(faces) + len(mesh.polygons) > MAX_FACES:
                return None
            first = len(points)
            points += [matrix @ v.co for v in mesh.vertices]
            turned = matrix.determinant() < 0  # a mirrored copy: keep its faces outward
            for polygon in mesh.polygons:
                corner = [first + k for k in polygon.vertices]
                faces.append(corner[::-1] if turned else corner)
        return BVHTree.FromPolygons(points, faces) if faces else None

    def cast(self, origin, direction, distance):
        if self.tree is not None:
            place, normal, _index, _distance = self.tree.ray_cast(origin, direction, distance)
            return (place, normal) if place else None
        hit, place, normal, _i, _o, _m = self.scene.ray_cast(self.graph, origin, direction, distance=distance)
        return (place, normal) if hit else None

    def column(self, x, y):
        """Heights to stand on. A sample that falls on the edge of a stone is moved a little: a foot spans such joints."""
        found, narrow = self.stand(x, y)
        for dx, dy in ((0.05, 0.03), (-0.03, 0.05), (-0.05, -0.03), (0.03, -0.05)) if narrow else ():
            more, _narrow = self.stand(x + dx, y + dy)
            found += [z for z in more if all(abs(z - other) > 0.1 for other in found)]
        return sorted(found, reverse=True)

    def stand(self, x, y):
        """Heights in this column with a floor level enough and room for the agent above it."""
        down, up = Vector((0, 0, -1)), Vector((0, 0, 1))
        found, narrow, z = [], False, self.ceiling
        for _ in range(40):
            hit = self.cast(Vector((x, y, z)), down, z - self.floor + 1)
            if hit is None:
                break
            place, normal = hit
            z = place.z - 0.004
            if 0 < normal.z < self.flat:
                narrow = True
            if normal.z < self.flat or (found and found[-1] - place.z < 0.02):
                continue
            above = self.cast(Vector((x, y, place.z + 0.03)), up, 60)
            # A face seen from behind means the point is inside something solid.
            if above is None or (above[1].z < 0 and above[0].z - place.z >= self.agent["height"]):
                found.append(place.z)
        return found, narrow

    def widen(self):
        """Keep the places where the ground around, out to the agent's radius, can be stood on too."""
        reach = self.agent["radius"] / self.spacing
        span = math.ceil(reach)
        around = [
            (a, b) for a in range(-span, span + 1) for b in range(-span, span + 1) if 0 < math.hypot(a, b) <= reach
        ]
        tilt = math.tan(math.radians(self.agent["max_slope"]))
        result = {}
        for (i, j), heights in self.layers.items():
            for height in heights:
                if all(
                    any(
                        abs(other - height) <= self.agent["step"] + math.hypot(a, b) * self.spacing * tilt
                        for other in self.layers.get((i + a, j + b), ())
                    )
                    for a, b in around
                ):
                    result.setdefault((i, j), []).append(height)
        return result

    def nearest(self, x, y, z, within, reached=False):
        best = None
        i, j = int((x - self.low[0]) / self.spacing), int((y - self.low[1]) / self.spacing)
        span = math.ceil(within / self.spacing) + 1
        for a in range(i - span, i + span + 1):
            for b in range(j - span, j + span + 1):
                px, py = self.point(a, b)
                gap = math.hypot(px - x, py - y)
                for height in self.open.get((a, b), ()) if gap <= within else ():
                    if abs(height - z) <= 1.2 and (not reached or (a, b, height) in self.reached):
                        rank = gap + abs(height - z)
                        if best is None or rank < best[0]:
                            best = (rank, (a, b, height))
        return best[1] if best else None

    def flood(self, start):
        self.reached, todo = {start}, [start]
        while todo:
            i, j, z = todo.pop()
            for a, b in SIDES:
                for height in self.open.get((i + a, j + b), ()):
                    node = (i + a, j + b, height)
                    if node not in self.reached and abs(height - z) <= self.agent["step"]:
                        self.reached.add(node)
                        todo.append(node)

    def clear_width(self, position, direction):
        """Free space to the left and right of a point, at waist height."""
        origin = Vector((position[0], position[1], position[2] + min(1.0, self.agent["height"] * 0.55)))
        left = Vector((-direction[1], direction[0], 0))
        gaps = []
        for way in (left, -left):
            hit = self.cast(origin, way, 3.0)
            gaps.append((hit[0] - origin).length if hit else 3.0)
        return 2 * min(gaps)

    def picture(self):
        width, height = self.columns
        rows = []
        for j in reversed(range(height)):
            row = bytearray()
            for i in range(width):
                if any((i, j, z) in self.reached for z in self.open.get((i, j), ())):
                    color = (94, 190, 110)
                elif (i, j) in self.open:
                    color = (226, 144, 62)
                elif (i, j) in self.layers:
                    color = (92, 98, 112)
                else:
                    color = (34, 36, 44)
                row += bytes(color)
            rows.append(bytes(row))
        zoom = max(1, 640 // max(width, height))
        body = b"".join(
            (b"\x00" + b"".join(row[k : k + 3] * zoom for k in range(0, len(row), 3))) * zoom for row in rows
        )

        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        header = struct.pack(">IIBBBBB", width * zoom, height * zoom, 8, 2, 0, 0, 0)
        return (
            b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(body, 9)) + chunk(b"IEND", b"")
        )


def scene_boxes(name, layout):
    """Footprints from the objects as they stand now, with houses as one box each."""
    grouped = {item["id"]: item.get("group") for item in layout["placements"]}
    small = {item["id"]: item["footprint"] for item in layout["placements"] if item.get("footprint")}
    solids, walls = [], []
    for obj in level_objects(name)[1]:
        label = obj.get("mcp_placement")
        if label is None or obj["mcp_asset"] in MOUNTED or grouped.get(label):
            continue
        matrix = obj.matrix_world
        if obj.type != "MESH":
            points = [Vector((a * 0.3, b * 0.3, 0)) for a in (-1, 1) for b in (-1, 1)]
        else:
            points = [Vector(c) for c in obj.bound_box]
        low, high = [min(p[i] for p in points) for i in (0, 1)], [max(p[i] for p in points) for i in (0, 1)]
        middle = matrix @ Vector(((low[0] + high[0]) / 2, (low[1] + high[1]) / 2, 0))
        scale, angle = matrix.to_scale(), matrix.to_euler().z
        box = [middle.x, middle.y, (high[0] - low[0]) / 2 * abs(scale.x), (high[1] - low[1]) / 2 * abs(scale.y), angle]
        if label in small:
            box = [matrix.translation.x, matrix.translation.y, *small[label], angle]
        if obj["mcp_asset"] in ("wall", "window", "door", "corner", "stairs"):
            walls.append((label, box))
        elif obj["mcp_asset"] not in STRUCTURE:
            solids.append((label, box))
    for group in layout["groups"]:
        x, y, _z = group["position"]
        solids.append((group["id"], [x, y, *group["half"], math.radians(group["rotation_z"])]))
    return solids, walls


def validate(args, name):
    collection, objects = level_objects(name)
    if collection is None or not objects:
        raise ValueError(f"No built level named {name!r}: run build first")
    layout = load(args, name)
    agent = read_agent(args)
    spec = options(args.get("preview"), "preview", ("path", "inline"))
    preview = output_file(spec["path"], ".png") if spec.get("path") else None
    points = [obj.matrix_world.translation for obj in objects]
    low = [min(p[i] for p in points) - 1.5 for i in range(3)]
    high = [max(p[i] for p in points) + 1.5 for i in range(3)]
    if layout["type"] == "village":
        half = [v * layout["grid"] / 2 for v in layout["size"]]
        low[:2] = [layout["origin"][i] - half[i] for i in (0, 1)]
        high[:2] = [layout["origin"][i] + half[i] for i in (0, 1)]
    wanted = number(args.get("resolution") or agent["radius"] * 0.7, "resolution", 0.02, 5)
    area = (high[0] - low[0]) * (high[1] - low[1])
    spacing = max(wanted, math.sqrt(area / MAX_COLUMNS))
    notes, unsatisfied = [], []
    if spacing > wanted * 1.001:
        notes.append(f"The level is large, so samples are {spacing:.2f} m apart, not {wanted:.2f}")
    if spacing > agent["radius"]:
        raise ValueError(
            f"Samples {spacing:.2f} m apart cannot see an agent of radius {agent['radius']:g}; validate a smaller level"
        )
    walk = Walk(agent, low, high, spacing, low[2] - 3, high[2] + 25)

    if layout["type"] == "dungeon":
        starts = [e for e in layout["entrances"] if e["id"] == "entrance"] or layout["entrances"]
        begin = starts[0]["position"] if starts else None
    else:
        roads = layout["roads"]
        begin = None
        if roads:
            x, y = roads[0]["points"][len(roads[0]["points"]) // 2]
            here = Ground(layout["terrain"], layout["origin"][2]).at(x, y)
            begin = [x, y, here[0] if here else 0]
    if begin is None and layout["placements"]:
        begin = layout["placements"][0]["position"]
    start = walk.nearest(*begin, max(1.5, agent["radius"] * 2))
    if start is None:
        unsatisfied.append({"rule": "walkability", "reason": "the agent cannot stand at the start", "position": begin})
    else:
        walk.flood(start)

    checked, missed = 0, []
    grid = layout["grid"]
    for room in layout["rooms"]:
        x, y, w, d = room["rect"]
        ox, oy, oz = layout["origin"]
        centre = (ox + (x + w / 2) * grid, oy + (y + d / 2) * grid, oz)
        checked += 1
        if walk.nearest(*centre, min(w, d) * grid / 2, True) is None:
            missed.append(room["id"])
    for mark in layout["landmarks"]:
        checked += 1
        found = resolve(mark["asset"], layout["assets"], kit_pieces(layout["kit"])[0])
        reach = max(extent(found)[:2]) if found else 0.5
        if walk.nearest(*mark["position"], reach + agent["radius"] + 0.9, True) is None:
            missed.append(mark["id"])
    if missed:
        unsatisfied.append(
            {"rule": "walkability", "reason": "the agent cannot walk there from the start", "places": missed}
        )

    doors = [{**e, "kind": "entrance"} for e in layout["entrances"]]
    seen = set()
    for link in layout["connections"]:
        for one, two in link.get("doors", []):
            key = (min(one, two)[0], min(one, two)[1], max(one, two)[0], max(one, two)[1])
            if key in seen:
                continue
            seen.add(key)
            ox, oy, oz = layout["origin"]
            position = [ox + (one[0] + two[0] + 1) / 2 * grid, oy + (one[1] + two[1] + 1) / 2 * grid, oz]
            doors.append(
                {
                    "id": f"door-{key[0]}-{key[1]}-{key[2]}-{key[3]}",
                    "position": position,
                    "direction": [two[0] - one[0], two[1] - one[1]],
                    "kind": "door",
                }
            )
    entrances = []
    for door in doors:
        gap = walk.clear_width(door["position"], door["direction"])
        reached = walk.nearest(*door["position"], max(0.8, 2 * spacing), True) is not None
        good = reached and gap >= 2 * agent["radius"]
        entrances.append({"id": door["id"], "ok": good, "reached": reached, "clear_width": round(gap, 2)})
        if not good:
            reason = "the agent cannot reach it" if not reached else f"only {gap:.2f} m is clear"
            unsatisfied.append({"rule": "entrance", "reason": reason, "id": door["id"]})

    solids, walls = scene_boxes(name, layout)
    hits = []
    for k, (label, box) in enumerate(solids):
        reach = math.hypot(box[2], box[3])
        for other, two in [*solids[k + 1 :], *walls]:
            if math.hypot(box[0] - two[0], box[1] - two[1]) > reach + math.hypot(two[2], two[3]):
                continue
            depth = penetration(box, two)
            if depth > 0.03:
                hits.append({"between": [label, other], "depth": round(depth, 3)})
    if hits:
        unsatisfied.append({"rule": "collision", "reason": f"{len(hits)} pairs of footprints overlap"})
    standing, reached = sum(map(len, walk.open.values())), len(walk.reached)
    result = {
        "agent": agent,
        "walkability": {
            "ok": start is not None and not missed,
            "places_checked": checked,
            "unreached": missed,
            "standable_area": round(standing * spacing**2, 1),
            "reachable_area": round(reached * spacing**2, 1),
            "spacing": round(spacing, 3),
        },
        "entrances": {
            "checked": len(entrances),
            "failed": [e for e in entrances if not e["ok"]][:20],
            "narrowest": min((e["clear_width"] for e in entrances), default=None),
        },
        "collisions": {"count": len(hits), "pairs": hits[:20], "checked": len(solids)},
        "unsatisfied": unsatisfied,
        "ok": not unsatisfied,
        "method": "Blender approximation: rays on a grid, footprint boxes, a stepping flood fill. Not a runtime navmesh",
        "notes": notes,
        "type": layout["type"],
    }
    if spec:
        data = walk.picture()
        shown = {
            "path": preview,
            "legend": {
                "green": "reachable",
                "orange": "standable, not reached",
                "grey": "too tight",
                "dark": "blocked or empty",
            },
        }
        if preview:
            write_file(preview, data)
        if spec.get("inline", preview is None):
            shown["png_base64"] = base64.b64encode(data).decode("ascii")
        result["preview"] = shown
    return result


def level_layout(args):
    if unknown := sorted(set(args) - KNOWN):
        raise ValueError(f"Unknown argument: {unknown[0]}")
    operations = {"generate": generate, "build": build, "validate": validate}
    operation = args.get("operation")
    if operation not in operations:
        raise ValueError("operation must be generate, build or validate")
    name = args.get("name", "Level")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", name):
        raise ValueError("name must be 1 to 32 letters, digits, _ or -, starting with a letter")
    if args.get("on_exists", "error") not in ("error", "replace"):
        raise ValueError("on_exists must be error or replace")
    return {"operation": operation, "name": name, **operations[operation](args, name)}


try:
    __result__ = level_layout(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
