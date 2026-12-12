"""Add close-up detail to buildings made by the building recipe: balconies, doors, blade signs, rooftop equipment,
back and side walls, and silhouettes inside lit windows.

The building recipe keeps its fast mid-distance look and is unchanged. This recipe reads the layout it recorded in the
custom property mcp_building and adds one mesh per building, parented to it so both move together. It never edits the
building's own mesh. Style and seed change which details appear and where, and the same inputs give the same result.

Args:
    target (str): A building object, or the collection of a building row. Required.
    style (str): residential, commercial, industrial or mixed (each building picks by seed). Default: mixed
    balconies (float): Share of upper bays with a balcony, 0 to 1. Default: by style
    doors (bool): A street door in place of one ground-floor window, on buildings without a shopfront. Default: true
    signs (float): Share of buildings with a blade sign at the corner, 0 to 1. Default: by style
    roof (bool): Coping, tanks, vents, air conditioners, a stair bulkhead and an antenna. Default: true
    rear (bool): Pipes, vents, air conditioners, small windows and a fire escape on the back wall. Default: true
    sides (list[str]): Also treat the left and or right wall; a wall that touches a neighbour needs none. Default: []
    interior (float): Share of lit windows given curtains, plants, lamps or shelves, 0 to 1. Default: 0.8
    replace (bool): Rebuild details a previous call added. Default: false
    max_triangles (int): Refuse a request that would add more than this. Default: 60000
    seed (int): Varies the details. Default: 0

Result:
    details (per building: name, object, style, counts, triangles), triangles, materials, skipped (what did not fit and
    why), seed and notes.

Details are boxes, planks and prisms with flat colours that reuse the City_* materials, so they need no UVs. They are
modelled for a camera a few metres from the wall and are not photographic: balconies are slabs with rails, and the
interior is silhouettes in front of the lit window, not a furnished room. Invalid input returns
{"recipe_error": reason} and changes nothing.
"""

import math
import random

import bpy

STYLES = ("residential", "commercial", "industrial")
DEFAULTS = {
    "residential": {"balconies": 0.55, "signs": 0.1, "escape": 0.6},
    "commercial": {"balconies": 0.1, "signs": 0.8, "escape": 0.2},
    "industrial": {"balconies": 0.0, "signs": 0.2, "escape": 0.9},
}
SIDES = ("left", "right")
MAX_TARGETS = 40


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def principled(name, color, roughness, metallic=0.0, emission=None, strength=0.0):
    material = bpy.data.materials.get(name)
    if material is not None:
        return material
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    material.diffuse_color = (*color, 1.0)
    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (*color, 1.0)
    shader.inputs["Roughness"].default_value = roughness
    shader.inputs["Metallic"].default_value = metallic
    if emission is not None:
        socket = shader.inputs.get("Emission Color") or shader.inputs.get("Emission")
        socket.default_value = (*emission, 1.0)
        shader.inputs["Emission Strength"].default_value = strength
    return material


def make_materials():
    return {
        "trim": principled("City_trim", (0.17, 0.16, 0.145), 0.65),
        "frame": principled("City_frame", (0.018, 0.019, 0.02), 0.35, 0.7),
        "glass": principled("City_glass", (0.015, 0.02, 0.028), 0.04, 0.6),
        "balcony": principled("City_balcony", (0.17, 0.165, 0.155), 0.75),
        "door": [
            principled("City_door_green", (0.03, 0.08, 0.05), 0.5),
            principled("City_door_blue", (0.03, 0.05, 0.12), 0.5),
            principled("City_door_red", (0.14, 0.03, 0.025), 0.5),
            principled("City_door_wood", (0.12, 0.065, 0.03), 0.6),
        ],
        "metal": principled("City_equipment", (0.28, 0.29, 0.3), 0.45, 0.7),
        "pipe": principled("City_pipe", (0.06, 0.06, 0.065), 0.5, 0.6),
        "unit": principled("City_ac_unit", (0.5, 0.5, 0.48), 0.6),
        "interior": principled("City_interior", (0.01, 0.01, 0.011), 0.9),
        "curtain": [
            principled("City_curtain_a", (0.2, 0.05, 0.04), 0.95),
            principled("City_curtain_b", (0.05, 0.09, 0.16), 0.95),
            principled("City_curtain_c", (0.15, 0.14, 0.09), 0.95),
        ],
        "signs": [
            principled(f"City_sign_{i}", color, 0.3, emission=color, strength=6.0)
            for i, color in enumerate(
                [(1.0, 0.08, 0.12), (0.05, 0.55, 1.0), (1.0, 0.55, 0.05), (0.1, 1.0, 0.45), (0.8, 0.15, 1.0)]
            )
        ],
    }


class Builder:
    """Faces in building space: the front wall is at y=0 facing -Y and the building extends to +Y."""

    def __init__(self):
        self.vertices, self.faces, self.groups, self.materials = [], [], [], []
        self.counts = {}

    def slot(self, material):
        if material not in self.materials:
            self.materials.append(material)
        return self.materials.index(material)

    def face(self, points, material):
        start = len(self.vertices)
        self.vertices += points
        self.faces.append(list(range(start, start + len(points))))
        self.groups.append(self.slot(material))

    def box(self, x0, x1, y0, y1, z0, z1, material):
        self.face([(x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)], material)
        self.face([(x1, y1, z0), (x0, y1, z0), (x0, y1, z1), (x1, y1, z1)], material)
        self.face([(x0, y1, z0), (x0, y0, z0), (x0, y0, z1), (x0, y1, z1)], material)
        self.face([(x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)], material)
        self.face([(x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)], material)
        self.face([(x0, y1, z0), (x1, y1, z0), (x1, y0, z0), (x0, y0, z0)], material)

    def prism(self, cx, cy, radius, z0, z1, material, sides=8):
        ring = [
            (cx + radius * math.cos(math.tau * i / sides), cy + radius * math.sin(math.tau * i / sides))
            for i in range(sides)
        ]
        for i in range(sides):
            (xa, ya), (xb, yb) = ring[i], ring[(i + 1) % sides]
            self.face([(xa, ya, z0), (xb, yb, z0), (xb, yb, z1), (xa, ya, z1)], material)
        self.face([(x, y, z1) for x, y in ring], material)

    def triangles(self):
        return sum(len(face) - 2 for face in self.faces)

    def count(self, kind, amount=1):
        self.counts[kind] = self.counts.get(kind, 0) + amount


class Plan:
    """The recorded layout of one building, and where its windows are."""

    def __init__(self, record):
        self.width, self.depth = float(record["width"]), float(record["depth"])
        self.floors, self.storey, self.ground = (
            int(record["floors"]),
            float(record["floor_height"]),
            float(record["ground_height"]),
        )
        self.height, self.bays, self.bay = float(record["height"]), int(record["bays"]), float(record["bay"])
        self.margin, self.first, self.door_bay = float(record["margin"]), int(record["first"]), int(record["door_bay"])
        self.recess, self.wall, self.shop = float(record["recess"]), record["wall"], bool(record["shopfront"])
        self.lit = [int(value) for value in record["lit"]]
        flat = [float(value) for value in record["plant"]]
        self.plant = [flat[i : i + 5] for i in range(0, len(flat), 5)]
        self.left, self.right = -self.width / 2, self.width / 2
        self.top = self.height + 0.6

    def level_range(self, level):
        if level == 0:
            return 0.0, self.ground
        low = self.ground + self.storey * (level - 1)
        return low, low + self.storey

    def cell(self, index):
        x0 = self.left + self.margin + index * self.bay
        return x0, x0 + self.bay

    def hole(self, level, index):
        x0, x1 = self.cell(index)
        z0, z1 = self.level_range(level)
        if self.wall == "glass":
            return x0 + 0.06, x1 - 0.06, z0 + 0.35, z1 - 0.08
        half, mid = self.bay * 0.29, (x0 + x1) / 2
        return mid - half, mid + half, z0 + (z1 - z0) * 0.26, z0 + (z1 - z0) * 0.82


def balconies(b, plan, rng, share, materials):
    """Slabs under the sills with railings, on a seeded choice of bays and floors."""
    if share <= 0 or plan.bay < 1.6 or plan.floors < 2:
        return {"balconies": "bays under 1.6 m or one floor"} if share > 0 else {}
    columns = [index for index in range(plan.bays) if rng.random() < share] or [rng.randrange(plan.bays)]
    step = rng.choice((1, 1, 2)) if share < 0.8 else 1  # every floor, or every other when they are few
    for level in range(1, plan.floors, step):
        for index in columns:
            a, c_, c, d = plan.hole(level, index)
            width = min(plan.bay - 0.12, (c_ - a) + 0.5)
            mid = (a + c_) / 2
            x0, x1, depth = mid - width / 2, mid + width / 2, rng.uniform(0.7, 1.05)
            slab_top = c - 0.02
            b.box(x0, x1, -depth, 0.0, slab_top - 0.13, slab_top, materials["balcony"])
            rail = slab_top + rng.uniform(0.95, 1.1)
            for px in (x0 + 0.02, x1 - 0.06, mid - 0.03):
                b.box(px, px + 0.04, -depth + 0.02, -depth + 0.06, slab_top, rail, materials["frame"])
            for py in (-depth * 0.5,):
                for px in (x0 + 0.02, x1 - 0.06):
                    b.box(px, px + 0.04, py, py + 0.04, slab_top, rail, materials["frame"])
            b.box(x0, x1, -depth, -depth + 0.05, rail - 0.05, rail, materials["frame"])
            b.box(x0, x0 + 0.05, -depth, 0.0, rail - 0.05, rail, materials["frame"])
            b.box(x1 - 0.05, x1, -depth, 0.0, rail - 0.05, rail, materials["frame"])
            b.box(x0, x1, -depth, -depth + 0.03, slab_top + 0.45, slab_top + 0.5, materials["frame"])
            b.count("balconies")
    return {}


def door(b, plan, rng, materials):
    """A door unit that replaces one ground-floor window: leaf, transom, frame, step and canopy."""
    if plan.shop:
        return
    index = rng.randrange(plan.bays)
    a, c_, _, top = plan.hole(0, index)
    mid, wide = (a + c_) / 2, max(1.1, (c_ - a) + 0.12)
    wide = min(wide, plan.bay - 0.1)
    x0, x1 = mid - wide / 2, mid + wide / 2
    leaf = min(2.2, plan.ground - 0.5)
    paint = rng.choice(materials["door"])
    b.box(x0, x1, -0.1, -0.03, 0.06, leaf, paint)
    b.box(x0, x1, -0.1, -0.03, leaf, top + 0.06, materials["glass"])
    for px0, px1 in ((x0, x0 + 0.07), (x1 - 0.07, x1)):
        b.box(px0, px1, -0.115, -0.03, 0.06, top + 0.06, materials["frame"])
    b.box(x0, x1, -0.115, -0.03, leaf - 0.04, leaf + 0.04, materials["frame"])
    b.box(x0, x1, -0.115, -0.03, top, top + 0.1, materials["frame"])
    b.box(x0 + 0.12, x0 + 0.17, -0.14, -0.1, 0.95, 1.1, materials["metal"])  # handle
    b.box(x0 - 0.2, x1 + 0.2, -0.55, -0.03, 0.0, 0.12, materials["balcony"])  # step
    b.box(x0 - 0.25, x1 + 0.25, -0.75, -0.03, top + 0.12, top + 0.2, materials["balcony"])  # canopy
    b.count("doors")


def blade_sign(b, plan, rng, materials):
    side = rng.choice((-1, 1))
    x = side * (plan.width / 2 - plan.margin / 2)
    z = plan.ground + rng.uniform(0.12, 0.3)
    colour = rng.choice(materials["signs"])
    b.box(x - 0.02, x + 0.02, -0.55, 0.0, z + 0.36, z + 0.4, materials["frame"])
    b.box(x - 0.018, x + 0.018, -0.78, -0.12, z - 0.1, z + 0.3, colour)
    b.count("signs")


def roof(b, plan, rng, materials):
    """Coping on the parapet, then equipment that avoids the building's own roof boxes and the parapet."""
    left, right, top, d = plan.left, plan.right, plan.top, plan.depth
    for x0, x1, y0, y1 in (
        (left - 0.04, right + 0.04, -0.16, 0.29),
        (left - 0.04, right + 0.04, d - 0.29, d + 0.04),
        (left - 0.04, left + 0.29, 0.29, d - 0.29),
        (right - 0.29, right + 0.04, 0.29, d - 0.29),
    ):
        b.box(x0, x1, y0, y1, top, top + 0.06, materials["balcony"])
    taken = [(x - 0.3, y - 0.3, x + w + 0.3, y + dd + 0.3) for x, y, w, dd, _ in plan.plant]
    area = (left + 0.6, 0.6, right - 0.6, d - 0.6)
    placed = 0

    def free(x0, y0, x1, y1):
        if x0 < area[0] or y0 < area[1] or x1 > area[2] or y1 > area[3]:
            return False
        if any(x0 < tx1 and x1 > tx0 and y0 < ty1 and y1 > ty0 for tx0, ty0, tx1, ty1 in taken):
            return False
        taken.append((x0 - 0.2, y0 - 0.2, x1 + 0.2, y1 + 0.2))
        return True

    def spot(w, dd):
        if area[2] - area[0] < w or area[3] - area[1] < dd:
            return None
        for _ in range(24):
            x = rng.uniform(area[0], area[2] - w)
            y = rng.uniform(area[1], area[3] - dd)
            if free(x, y, x + w, y + dd):
                return x, y
        return None

    wants = (
        ["stair", "tank", "vent", "unit", "unit", "antenna"]
        if plan.width > 6 and plan.depth > 4
        else ["unit", "antenna"]
    )
    skipped = 0
    for kind in wants:
        if kind == "stair":
            w, dd = min(2.4, plan.width / 3), min(2.2, plan.depth / 3)
            place = spot(w, dd)
            if place:
                x, y = place
                b.box(x, x + w, y, y + dd, plan.height, plan.height + 2.5, materials["trim"])
                b.box(
                    x - 0.05,
                    x + w + 0.05,
                    y - 0.05,
                    y + dd + 0.05,
                    plan.height + 2.5,
                    plan.height + 2.58,
                    materials["balcony"],
                )
                b.box(
                    x + w * 0.3, x + w * 0.7, y - 0.04, y, plan.height, plan.height + 2.0, rng.choice(materials["door"])
                )
                placed += 1
                continue
        elif kind == "tank":
            radius = rng.uniform(0.7, 1.0)
            place = spot(radius * 2, radius * 2)
            if place:
                cx, cy = place[0] + radius, place[1] + radius
                for lx, ly in ((-0.6, -0.6), (0.6, -0.6), (-0.6, 0.6), (0.6, 0.6)):
                    b.box(
                        cx + lx * radius - 0.04,
                        cx + lx * radius + 0.04,
                        cy + ly * radius - 0.04,
                        cy + ly * radius + 0.04,
                        plan.height,
                        plan.height + 1.3,
                        materials["pipe"],
                    )
                b.prism(cx, cy, radius, plan.height + 1.3, plan.height + 3.0, materials["metal"])
                b.prism(cx, cy, radius * 0.25, plan.height + 3.0, plan.height + 3.18, materials["pipe"], 6)
                placed += 1
                continue
        elif kind == "vent":
            place = spot(0.5, 0.5)
            if place:
                x, y = place
                b.box(x + 0.15, x + 0.35, y + 0.15, y + 0.35, plan.height, plan.height + 1.2, materials["pipe"])
                b.box(x, x + 0.5, y, y + 0.5, plan.height + 1.2, plan.height + 1.3, materials["pipe"])
                placed += 1
                continue
        elif kind == "unit":
            place = spot(0.9, 0.7)
            if place:
                x, y = place
                b.box(x, x + 0.9, y, y + 0.7, plan.height, plan.height + 0.7, materials["unit"])
                b.box(x + 0.1, x + 0.8, y - 0.02, y, plan.height + 0.15, plan.height + 0.55, materials["interior"])
                placed += 1
                continue
        elif kind == "antenna":
            place = spot(0.4, 0.4)
            if place:
                x, y = place
                b.box(x + 0.17, x + 0.23, y + 0.17, y + 0.23, plan.height, plan.height + 3.2, materials["pipe"])
                for level in (2.4, 2.8):
                    b.box(
                        x,
                        x + 0.4,
                        y + 0.19,
                        y + 0.21,
                        plan.height + level,
                        plan.height + level + 0.03,
                        materials["pipe"],
                    )
                placed += 1
                continue
        skipped += 1
    b.count("roof", placed)
    return {"roof": f"{skipped} items found no free spot"} if skipped else {}


def wall_detail(b, plan, rng, style, escape_share, wall, materials):
    """Pipes, vents, air conditioners and small windows on the back wall (wall 'back') or a side wall."""
    if wall == "back":
        length, face, origin = plan.width, 1, plan.left
    else:
        length, face, origin = plan.depth, -1 if wall == "left" else 1, 0.0

    def place(t, depth, z0, z1, w, material):
        """A box standing proud of the wall at position t along it."""
        if wall == "back":
            b.box(origin + t - w / 2, origin + t + w / 2, plan.depth, plan.depth + depth, z0, z1, material)
        else:
            x = plan.right if face > 0 else plan.left
            lo, hi = (x, x + depth) if face > 0 else (x - depth, x)
            b.box(lo, hi, origin + t - w / 2, origin + t + w / 2, z0, z1, material)

    margin = 0.5
    usable = max(0.0, length - 2 * margin)
    if usable < 1.0:
        return
    # Small windows in a coarse grid, as dark panes with frames.
    columns = max(1, int(usable // 2.6))
    pitch = usable / columns
    for level in range(1, plan.floors):
        z0, z1 = plan.level_range(level)
        for column in range(columns):
            if rng.random() < 0.7:
                t = margin + pitch * (column + 0.5)
                place(t, 0.05, z0 + 0.9, z1 - 0.5, 0.9, materials["frame"])
                place(t, 0.07, z0 + 0.95, z1 - 0.55, 0.8, materials["glass"])
                b.count("rear_windows")
    for _ in range(rng.randint(1, 2)):  # downpipes
        t = rng.uniform(margin, length - margin)
        place(t, 0.12, 0.0, plan.height, 0.1, materials["pipe"])
        b.count("pipes")
    for _ in range(rng.randint(1, max(1, plan.floors // 2))):  # air conditioners and vents
        t = rng.uniform(margin + 0.4, length - margin - 0.4)
        level = rng.randrange(1, plan.floors) if plan.floors > 1 else 0
        z0, _z1 = plan.level_range(level)
        if rng.random() < 0.6:
            place(t, 0.45, z0 + 0.3, z0 + 0.8, 0.8, materials["unit"])
        else:
            place(t, 0.08, z0 + 1.6, z0 + 2.0, 0.4, materials["pipe"])
        b.count("units")
    if wall == "back" and plan.floors > 2 and rng.random() < escape_share:
        t = rng.uniform(1.4, max(1.5, length - 1.4))
        for level in range(1, plan.floors):
            z0, _ = plan.level_range(level)
            b.box(
                origin + t - 0.8,
                origin + t + 0.8,
                plan.depth,
                plan.depth + 0.9,
                z0 + 0.02,
                z0 + 0.08,
                materials["pipe"],
            )
            for sx in (-0.8, 0.78):
                b.box(
                    origin + t + sx,
                    origin + t + sx + 0.02,
                    plan.depth + 0.88,
                    plan.depth + 0.9,
                    z0 + 0.08,
                    z0 + 1.0,
                    materials["pipe"],
                )
            b.box(
                origin + t - 0.8,
                origin + t + 0.8,
                plan.depth + 0.88,
                plan.depth + 0.9,
                z0 + 0.96,
                z0 + 1.0,
                materials["pipe"],
            )
        for rail in (origin + t - 0.05, origin + t + 0.05):
            b.box(
                rail - 0.01,
                rail + 0.01,
                plan.depth + 0.4,
                plan.depth + 0.44,
                0.0,
                plan.level_range(plan.floors - 1)[0],
                materials["pipe"],
            )
        b.count("fire_escapes")


def interior(b, plan, rng, share, materials):
    """Curtains, a plant, a lamp or a shelf in front of the back of each chosen lit window."""
    near = plan.recess - 0.045
    placed = 0
    for number_ in plan.lit:
        if rng.random() >= share:
            continue
        level, index = plan.first + number_ // plan.bays, number_ % plan.bays
        if level >= plan.floors:
            continue
        a, c_, c, d = plan.hole(level, index)
        w, h = c_ - a, d - c
        for _ in range(rng.randint(1, 3)):
            kind = rng.choice(("curtain", "curtain", "plant", "lamp", "shelf"))
            if kind == "curtain":
                width = rng.uniform(0.12, 0.3) * w
                side = rng.choice((0, 1))
                x0 = a + 0.06 if side == 0 else c_ - 0.06 - width
                b.box(
                    x0,
                    x0 + width,
                    near,
                    near + 0.03,
                    c + h * rng.uniform(0.15, 0.6),
                    d - 0.06,
                    rng.choice(materials["curtain"]),
                )
            elif kind == "plant":
                x = rng.uniform(a + 0.12, c_ - 0.2)
                b.box(x, x + 0.14, near, near + 0.05, c + 0.04, c + h * rng.uniform(0.25, 0.4), materials["interior"])
            elif kind == "lamp":
                x = rng.uniform(a + 0.2, c_ - 0.3)
                b.box(x + 0.045, x + 0.055, near, near + 0.01, c + 0.04, c + h * 0.3, materials["interior"])
                b.box(x, x + 0.1, near, near + 0.04, c + h * 0.3, c + h * 0.4, materials["interior"])
            else:
                b.box(
                    a + 0.05,
                    c_ - 0.05,
                    near,
                    near + 0.04,
                    c + h * rng.uniform(0.4, 0.6),
                    c + h * 0.45 + 0.04,
                    materials["interior"],
                )
            placed += 1
    b.count("interior", placed)


def building_details(obj, record, style, options, index, seed, materials):
    plan = Plan(record)
    rng = random.Random(seed * 1_000_003 + index)
    chosen = style if style != "mixed" else rng.choice(STYLES)
    table = DEFAULTS[chosen]
    b = Builder()
    skipped = {}
    share = options["balconies"] if options["balconies"] is not None else table["balconies"]
    skipped.update(balconies(b, plan, rng, share, materials))
    if options["doors"]:
        door(b, plan, rng, materials)
    if rng.random() < (options["signs"] if options["signs"] is not None else table["signs"]):
        blade_sign(b, plan, rng, materials)
    if options["roof"]:
        skipped.update(roof(b, plan, rng, materials))
    if options["rear"]:
        wall_detail(b, plan, rng, chosen, table["escape"], "back", materials)
    for wall in options["sides"]:
        wall_detail(b, plan, rng, chosen, 0.0, wall, materials)
    if options["interior"] > 0:
        interior(b, plan, rng, options["interior"], materials)
    return chosen, b, skipped


def gather(target):
    found = bpy.data.objects.get(target)
    if found is not None:
        return [found]
    collection = bpy.data.collections.get(target)
    if collection is None:
        raise ValueError(f"No object or collection named '{target}'")
    objects = sorted((o for o in collection.all_objects if "mcp_building" in o), key=lambda o: o.name)
    if not objects:
        raise ValueError(f"Collection '{target}' has no buildings made by the building recipe")
    return objects


def facade_detail(params):
    target = params.get("target")
    if not isinstance(target, str) or not target:
        raise ValueError("target must be the name of a building or of a row's collection")
    style = params.get("style", "mixed")
    if style != "mixed" and style not in STYLES:
        raise ValueError(f"style must be mixed or one of {', '.join(STYLES)}")
    options = {
        "balconies": None if params.get("balconies") is None else number(params["balconies"], "balconies", 0, 1),
        "signs": None if params.get("signs") is None else number(params["signs"], "signs", 0, 1),
        "doors": bool(params.get("doors", True)),
        "roof": bool(params.get("roof", True)),
        "rear": bool(params.get("rear", True)),
        "interior": number(params.get("interior", 0.8), "interior", 0, 1),
        "sides": params.get("sides", []),
    }
    if not isinstance(options["sides"], (list, tuple)) or any(side not in SIDES for side in options["sides"]):
        raise ValueError("sides must be a list of left and right")
    options["sides"] = sorted(set(options["sides"]))
    replace = bool(params.get("replace", False))
    limit = int(number(params.get("max_triangles", 60000), "max_triangles", 100, 5_000_000))
    seed = int(number(params.get("seed", 0), "seed", -1_000_000, 1_000_000))

    buildings = gather(target)
    if len(buildings) > MAX_TARGETS:
        raise ValueError(f"That is {len(buildings)} buildings; the limit is {MAX_TARGETS}")
    for obj in buildings:
        if "mcp_building" not in obj:
            raise ValueError(f"'{obj.name}' has no mcp_building record; make it with the building recipe")
        old = bpy.data.objects.get(f"{obj.name}_detail")
        if old is not None and not replace:
            raise ValueError(f"'{obj.name}' already has details; pass replace true to rebuild them")
        if old is not None and "mcp_facade_detail" not in old:
            raise ValueError(f"An object named '{obj.name}_detail' exists and was not made by this recipe")

    materials = make_materials()
    built, skipped_all, total = [], {}, 0
    for index, obj in enumerate(buildings):
        chosen, b, skipped = building_details(obj, dict(obj["mcp_building"]), style, options, index, seed, materials)
        total += b.triangles()
        if total > limit:
            raise ValueError(
                f"The details would add over {limit} triangles by '{obj.name}'; lower interior or balconies"
            )
        built.append((obj, chosen, b))
        for key, reason in skipped.items():
            skipped_all.setdefault(key, []).append(f"{obj.name}: {reason}")

    details, names = [], set()
    for obj, chosen, b in built:
        old = bpy.data.objects.get(f"{obj.name}_detail")
        if old is not None:
            data = old.data
            bpy.data.objects.remove(old)
            if data.users == 0:
                bpy.data.meshes.remove(data)
        mesh = bpy.data.meshes.new(f"{obj.name}_detail")
        mesh.from_pydata(b.vertices, [], b.faces)
        for material in b.materials:
            mesh.materials.append(material)
        mesh.polygons.foreach_set("material_index", b.groups)
        mesh.update()
        detail = bpy.data.objects.new(f"{obj.name}_detail", mesh)
        for collection in obj.users_collection:
            collection.objects.link(detail)
        detail.parent = obj  # identity parent inverse: detail coordinates are the building's own
        detail["mcp_facade_detail"] = {"style": chosen, "seed": seed, **b.counts}
        names.update(material.name for material in b.materials)
        details.append(
            {
                "building": obj.name,
                "object": detail.name,
                "style": chosen,
                "counts": dict(b.counts),
                "triangles": b.triangles(),
            }
        )
    return {
        "details": details,
        "triangles": total,
        "materials": sorted(names),
        "skipped": skipped_all,
        "seed": seed,
        "notes": [
            "Each detail mesh is parented to its building and uses the building's own coordinates",
            "Interior detail is silhouettes in front of the lit window, not a furnished room",
        ],
    }


try:
    __result__ = facade_detail(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
