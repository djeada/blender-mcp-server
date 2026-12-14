"""Build city buildings with real window geometry: recesses, frames, sills, floor bands, shopfronts and roofs.

One call makes one building, or with row_length a whole row of differing buildings side by side.

Args:
    name (str): Object name, or collection name and prefix for a row. Default: Building
    location (list[float]): Middle of the front wall at ground level (of the whole row). Default: [0, 0, 0]
    rotation_z (float): Degrees. At 0 the front faces -Y; 90 faces +X, -90 faces -X. Default: 0
    row_length (float): Fill this length with buildings of varying width, floors and wall; omit for one.
    width (float): Width of a single building, 3 to 80 m. Default: 12
    depth (float): 2 to 60 m. Default: 10
    floors (int): Floors including the ground floor, 1 to 40; a row varies around this. Default: 5
    floor_height (float): 2.4 to 6 m. Default: 3.2
    ground_height (float): Ground floor height, 2.6 to 8 m. Default: 4
    bay_width (float): Spacing of windows, 1 to 8 m. Default: 2.4
    wall (str): brick, concrete, plaster, glass or mixed (a row picks per building). Default: mixed
    lit_fraction (float): Share of windows lit from inside, 0 to 1. Default: 0.25
    shopfront (bool): Glazed ground floor with a lit sign. Default: true
    seed (int): Fixes widths, heights, colors and which windows are lit. Default: 0

Result:
    name, buildings (name, width, floors, height, wall), collection, windows, lit_windows, faces and notes.

Walls, glass and lights are procedural and need no UVs. Materials named City_* are reused between calls. Each
building records its layout in the custom property mcp_building (size, floors, bays, shop door and lit windows), which
the facade-detail recipe reads to add balconies, doors, rooftop equipment and treated sides and backs.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math
import random

import bpy

WALLS = ("brick", "concrete", "plaster", "glass")
WALL_COLORS = {
    "brick": [(0.22, 0.07, 0.045), (0.14, 0.06, 0.05), (0.3, 0.16, 0.09)],
    "concrete": [(0.2, 0.2, 0.19), (0.12, 0.125, 0.13), (0.28, 0.27, 0.25)],
    "plaster": [(0.5, 0.42, 0.3), (0.22, 0.3, 0.32), (0.45, 0.42, 0.4)],
    "glass": [(0.04, 0.05, 0.06), (0.09, 0.1, 0.11), (0.03, 0.04, 0.045)],
}
SIGN_COLORS = [(1.0, 0.08, 0.12), (0.05, 0.55, 1.0), (1.0, 0.55, 0.05), (0.1, 1.0, 0.45), (0.8, 0.15, 1.0)]
MAX_BUILDINGS = 40
MAX_WINDOWS = 6000
RECESS = 0.18


def number(params, key, default, low, high):
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{key} must be a number from {low} to {high}")
    return float(value)


def triple(params, key, default, low, high):
    value = params.get(key, default)
    if len(value) != 3 or not all(math.isfinite(item) and low <= item <= high for item in value):
        raise ValueError(f"{key} must be three numbers from {low} to {high}")
    return [float(item) for item in value]


def principled(name, color, roughness, metallic=0.0, emission=None, strength=0.0):
    existing = bpy.data.materials.get(name)
    if existing is not None:
        return existing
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


def wall_material(kind, index):
    """Procedural wall with grime that gathers near the street; bricks run the right way on every side."""
    name = f"City_wall_{kind}_{index}"
    existing = bpy.data.materials.get(name)
    if existing is not None:
        return existing
    color = WALL_COLORS[kind][index]
    material = principled(name, color, {"brick": 0.82, "concrete": 0.7, "plaster": 0.75, "glass": 0.25}[kind])
    tree = material.node_tree
    shader = tree.nodes.get("Principled BSDF")

    def add(node_type, **settings):
        node = tree.nodes.new(node_type)
        for key, value in settings.items():
            setattr(node, key, value)
        return node

    position = add("ShaderNodeTexCoord").outputs["Object"]
    grime = add("ShaderNodeTexNoise")
    grime.inputs["Scale"].default_value = 0.45
    grime.inputs["Detail"].default_value = 8.0
    grime.inputs["Roughness"].default_value = 0.65
    stretch = add("ShaderNodeMapping")
    stretch.inputs["Scale"].default_value = (1.0, 1.0, 0.25)  # streaks run downwards
    tree.links.new(position, stretch.inputs["Vector"])
    tree.links.new(stretch.outputs["Vector"], grime.inputs["Vector"])
    shade = add("ShaderNodeMapRange")
    for key, value in (("From Min", 0.35), ("From Max", 0.7), ("To Min", 0.55), ("To Max", 1.1)):
        shade.inputs[key].default_value = value
    tree.links.new(grime.outputs["Fac"], shade.inputs["Value"])
    tint = add("ShaderNodeHueSaturation")
    tint.inputs["Color"].default_value = (*color, 1.0)
    tree.links.new(shade.outputs["Result"], tint.inputs["Value"])
    surface = tint.outputs["Color"]
    if kind == "brick":
        split = add("ShaderNodeSeparateXYZ")
        tree.links.new(position, split.inputs[0])
        along = add("ShaderNodeMath", operation="ADD")
        tree.links.new(split.outputs["X"], along.inputs[0])
        tree.links.new(split.outputs["Y"], along.inputs[1])
        flat = add("ShaderNodeCombineXYZ")
        tree.links.new(along.outputs[0], flat.inputs["X"])
        tree.links.new(split.outputs["Z"], flat.inputs["Y"])
        brick = add("ShaderNodeTexBrick", offset=0.5)
        brick.inputs["Scale"].default_value = 1.0
        brick.inputs["Brick Width"].default_value = 0.45
        brick.inputs["Row Height"].default_value = 0.15
        brick.inputs["Mortar Size"].default_value = 0.012
        brick.inputs["Color1"].default_value = (1.1, 1.1, 1.1, 1)
        brick.inputs["Color2"].default_value = (0.7, 0.7, 0.7, 1)
        brick.inputs["Mortar"].default_value = (1.8, 1.8, 1.8, 1)
        tree.links.new(flat.outputs[0], brick.inputs["Vector"])
        laid = add("ShaderNodeVectorMath", operation="MULTIPLY")
        tree.links.new(surface, laid.inputs[0])
        tree.links.new(brick.outputs["Color"], laid.inputs[1])
        surface = laid.outputs[0]
        bumps = brick.outputs["Fac"]
    else:
        fine = add("ShaderNodeTexNoise")
        fine.inputs["Scale"].default_value = 14.0
        tree.links.new(position, fine.inputs["Vector"])
        bumps = fine.outputs["Fac"]
    tree.links.new(surface, shader.inputs["Base Color"])
    if kind != "glass":
        bump = add("ShaderNodeBump", invert=kind == "brick")
        bump.inputs["Distance"].default_value = 0.012
        bump.inputs["Strength"].default_value = 0.5
        tree.links.new(bumps, bump.inputs["Height"])
        tree.links.new(bump.outputs["Normal"], shader.inputs["Normal"])
    return material


def room_light(name, color, strength):
    """Emission that varies over each window, so lit rooms do not look like flat cards."""
    existing = bpy.data.materials.get(name)
    if existing is not None:
        return existing
    material = principled(name, (0.02, 0.02, 0.02), 0.1, emission=color, strength=strength)
    tree = material.node_tree
    position = tree.nodes.new("ShaderNodeTexCoord")
    noise = tree.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 1.4
    noise.inputs["Detail"].default_value = 2.0
    tree.links.new(position.outputs["Object"], noise.inputs["Vector"])
    vary = tree.nodes.new("ShaderNodeMapRange")
    for key, value in (("From Min", 0.35), ("From Max", 0.65), ("To Min", strength * 0.2), ("To Max", strength * 1.4)):
        vary.inputs[key].default_value = value
    tree.links.new(noise.outputs["Fac"], vary.inputs["Value"])
    shader = tree.nodes.get("Principled BSDF")
    tree.links.new(vary.outputs["Result"], shader.inputs["Emission Strength"])
    return material


def shop_light(name, color, strength):
    """A lit shop seen through glass: rows of goods and dark gaps, brighter under the ceiling lamps."""
    existing = bpy.data.materials.get(name)
    if existing is not None:
        return existing
    material = principled(name, (0.012, 0.012, 0.014), 0.03, emission=color, strength=strength)
    tree = material.node_tree
    shader = tree.nodes.get("Principled BSDF")

    def add(node_type, **settings):
        node = tree.nodes.new(node_type)
        for key, value in settings.items():
            setattr(node, key, value)
        return node

    position = add("ShaderNodeTexCoord").outputs["Object"]
    split = add("ShaderNodeSeparateXYZ")
    tree.links.new(position, split.inputs[0])
    along = add("ShaderNodeMath", operation="ADD")
    tree.links.new(split.outputs["X"], along.inputs[0])
    tree.links.new(split.outputs["Y"], along.inputs[1])
    flat = add("ShaderNodeCombineXYZ")
    tree.links.new(along.outputs[0], flat.inputs["X"])
    tree.links.new(split.outputs["Z"], flat.inputs["Y"])
    goods = add("ShaderNodeTexBrick", offset=0.37)
    for key, value in (("Scale", 1.0), ("Brick Width", 0.75), ("Row Height", 0.52), ("Mortar Size", 0.03)):
        goods.inputs[key].default_value = value
    goods.inputs["Color1"].default_value = (0.42, 0.32, 0.22, 1)
    goods.inputs["Color2"].default_value = (0.14, 0.15, 0.18, 1)
    goods.inputs["Mortar"].default_value = (0.08, 0.06, 0.045, 1)
    tree.links.new(flat.outputs[0], goods.inputs["Vector"])
    # Below head height the goods show; above it the open room and its ceiling glow.
    height = add("ShaderNodeMapRange")
    for key, value in (("From Min", 1.5), ("From Max", 2.1), ("To Min", 0.0), ("To Max", 1.0)):
        height.inputs[key].default_value = value
    tree.links.new(split.outputs["Z"], height.inputs["Value"])
    glow = add("ShaderNodeMix", data_type="RGBA")
    tree.links.new(height.outputs["Result"], glow.inputs[0])
    tree.links.new(goods.outputs["Color"], glow.inputs[6])
    glow.inputs[7].default_value = (0.55, 0.5, 0.42, 1)
    tinted = add("ShaderNodeVectorMath", operation="MULTIPLY")
    tree.links.new(glow.outputs[2], tinted.inputs[0])
    tinted.inputs[1].default_value = color
    socket = shader.inputs.get("Emission Color") or shader.inputs.get("Emission")
    tree.links.new(tinted.outputs[0], socket)
    noise = add("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 0.8
    tree.links.new(position, noise.inputs["Vector"])
    vary = add("ShaderNodeMapRange")
    for key, value in (("From Min", 0.35), ("From Max", 0.65), ("To Min", strength * 0.35), ("To Max", strength * 1.3)):
        vary.inputs[key].default_value = value
    tree.links.new(noise.outputs["Fac"], vary.inputs["Value"])
    tree.links.new(vary.outputs["Result"], shader.inputs["Emission Strength"])
    return material


class Builder:
    """Faces in building space: the front wall is at y=0 facing -Y, the building extends to +Y."""

    def __init__(self):
        self.vertices, self.faces, self.groups, self.materials = [], [], [], []

    def slot(self, material):
        if material not in self.materials:
            self.materials.append(material)
        return self.materials.index(material)

    def quad(self, corners, material):
        start = len(self.vertices)
        self.vertices += corners
        self.faces.append([start, start + 1, start + 2, start + 3])
        self.groups.append(self.slot(material))

    def front(self, x0, x1, z0, z1, y, material):
        self.quad([(x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1)], material)

    def box(self, x0, x1, y0, y1, z0, z1, material):
        self.front(x0, x1, z0, z1, y0, material)
        self.quad([(x1, y1, z0), (x0, y1, z0), (x0, y1, z1), (x1, y1, z1)], material)
        self.quad([(x0, y1, z0), (x0, y0, z0), (x0, y0, z1), (x0, y1, z1)], material)
        self.quad([(x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)], material)
        self.quad([(x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)], material)
        self.quad([(x0, y1, z0), (x1, y1, z0), (x1, y0, z0), (x0, y0, z0)], material)

    def opening(self, cell, hole, depth, wall, back):
        """A wall cell with a recessed rectangle: the surround, the four reveals and what sits behind."""
        x0, x1, z0, z1 = cell
        a, b, c, d = hole
        self.front(x0, a, z0, z1, 0.0, wall)
        self.front(b, x1, z0, z1, 0.0, wall)
        self.front(a, b, z0, c, 0.0, wall)
        self.front(a, b, d, z1, 0.0, wall)
        self.quad([(a, 0, c), (a, depth, c), (a, depth, d), (a, 0, d)], wall)
        self.quad([(b, depth, c), (b, 0, c), (b, 0, d), (b, depth, d)], wall)
        self.quad([(a, 0, c), (b, 0, c), (b, depth, c), (a, depth, c)], wall)
        self.quad([(a, depth, d), (b, depth, d), (b, 0, d), (a, 0, d)], wall)
        self.front(a, b, c, d, depth, back)


def building_mesh(spec, rng, materials):
    builder = Builder()
    width, depth, floors = spec["width"], spec["depth"], spec["floors"]
    ground, storey, glassy = spec["ground_height"], spec["floor_height"], spec["wall"] == "glass"
    wall = wall_material(spec["wall"], spec["color"])
    left, right = -width / 2, width / 2
    height = ground + storey * (floors - 1)
    bays = max(1, round((width - 0.6) / spec["bay_width"]))
    margin = 0.3
    bay = (width - 2 * margin) / bays
    lit_total = windows = 0
    lit_flags, door = [], -1
    for x0, x1 in ((left, left + margin), (right - margin, right)):
        builder.front(x0, x1, 0, height, 0.0, wall)

    def window(cell, hole):
        nonlocal lit_total, windows
        windows += 1
        lit = rng.random() < spec["lit_fraction"]
        lit_flags.append(bool(lit))
        back = rng.choice(materials["rooms"]) if lit else materials["glass"]
        lit_total += lit
        builder.opening(cell, hole, RECESS, wall, back)
        a, b, c, d = hole
        frame, near = materials["frame"], RECESS - 0.05
        for u0, u1, v0, v1 in ((a, a + 0.05, c, d), (b - 0.05, b, c, d), (a, b, c, c + 0.05), (a, b, d - 0.05, d)):
            builder.box(u0, u1, near, RECESS, v0, v1, frame)
        builder.box((a + b) / 2 - 0.025, (a + b) / 2 + 0.025, near, RECESS, c, d, frame)
        if lit and rng.random() < 0.55:  # a half-drawn blind
            drop = (d - c) * rng.uniform(0.2, 0.6)
            builder.front(a + 0.05, b - 0.05, d - drop, d - 0.05, RECESS - 0.01, materials["blind"])
        if not glassy:
            builder.box(a - 0.08, b + 0.08, -0.09, 0.02, c - 0.08, c, materials["trim"])

    first = 0
    if spec["shopfront"]:
        first = 1
        shop = rng.choice(materials["shops"])
        sign = rng.choice(materials["signs"])
        door = rng.randrange(bays)
        for index in range(bays):
            x0 = left + margin + index * bay
            hole = (x0 + 0.12, x0 + bay - 0.12, 0.02 if index == door else 0.55, ground - 1.0)
            builder.opening((x0, x0 + bay, 0, ground), hole, 0.3, wall, shop)
            a, b, c, d = hole
            for u0, u1, v0, v1 in ((a, a + 0.07, c, d), (b - 0.07, b, c, d), (a, b, d - 0.07, d)):
                builder.box(u0, u1, 0.22, 0.3, v0, v1, materials["frame"])
            builder.box((a + b) / 2 - 0.035, (a + b) / 2 + 0.035, 0.22, 0.3, c, d, materials["frame"])
        builder.box(left + margin, right - margin, -0.12, 0.0, ground - 0.85, ground - 0.35, materials["frame"])
        span = (width - 2 * margin) * rng.uniform(0.35, 0.75)
        middle = rng.uniform(-0.1, 0.1) * width
        builder.front(middle - span / 2, middle + span / 2, ground - 0.76, ground - 0.44, -0.125, sign)
        if rng.random() < 0.5:  # awning
            builder.box(left + margin, right - margin, -0.9, -0.12, ground - 0.98, ground - 0.9, materials["awning"])

    for level in range(first, floors):
        z0 = 0.0 if level == 0 else ground + storey * (level - 1)
        z1 = ground if level == 0 else z0 + storey
        for index in range(bays):
            x0 = left + margin + index * bay
            x1 = x0 + bay
            if glassy:
                hole = (x0 + 0.06, x1 - 0.06, z0 + 0.35, z1 - 0.08)
            else:
                half = bay * 0.29
                hole = ((x0 + x1) / 2 - half, (x0 + x1) / 2 + half, z0 + (z1 - z0) * 0.26, z0 + (z1 - z0) * 0.82)
            window((x0, x1, z0, z1), hole)
    for level in range(1, floors):  # floor bands
        z = ground + storey * (level - 1)
        builder.box(left, right, -0.07, 0.0, z - 0.09, z + 0.07, materials["trim"])

    builder.quad([(right, depth, 0), (left, depth, 0), (left, depth, height), (right, depth, height)], wall)
    builder.quad([(left, depth, 0), (left, 0, 0), (left, 0, height), (left, depth, height)], wall)
    builder.quad([(right, 0, 0), (right, depth, 0), (right, depth, height), (right, 0, height)], wall)
    roof = materials["roof"]
    builder.quad([(left, 0, height), (right, 0, height), (right, depth, height), (left, depth, height)], roof)
    top = height + 0.6
    builder.box(left, right, -0.12, 0.25, height - 0.12, top, materials["trim"])
    builder.box(left, right, depth - 0.25, depth, height, top, wall)
    builder.box(left, left + 0.25, 0.25, depth - 0.25, height, top, wall)
    builder.box(right - 0.25, right, 0.25, depth - 0.25, height, top, wall)
    plant = []
    for _ in range(rng.randint(1, 4)):  # plant on the roof
        w, d = rng.uniform(0.7, min(2.5, width / 2)), rng.uniform(0.7, min(2.5, depth / 2))
        x = rng.uniform(left + 0.4, right - 0.4 - w)
        y = rng.uniform(0.4, max(0.5, depth - 0.4 - d))
        rise = rng.uniform(0.5, 1.6)  # drawn last, as before: it was the final argument of the call
        plant.append([x, y, w, d, rise])
        builder.box(x, x + w, y, y + d, height, height + rise, materials["trim"])

    mesh = bpy.data.meshes.new(spec["name"])
    mesh.from_pydata(builder.vertices, [], builder.faces)
    for material in builder.materials:
        mesh.materials.append(material)
    mesh.polygons.foreach_set("material_index", builder.groups)
    mesh.update()
    # What facade-detail needs to know about this building; the first window rows come after the shopfront.
    spec["layout"] = {
        "height": height,
        "bays": bays,
        "bay": bay,
        "margin": margin,
        "first": first,
        "door_bay": door,
        "lit": [int(index) for index, flag in enumerate(lit_flags) if flag],
        "windows": len(lit_flags),
        "plant": [value for box in plant for value in box],
    }
    return mesh, height, windows, lit_total


def shared_materials():
    return {
        "glass": principled("City_glass", (0.015, 0.02, 0.028), 0.04, 0.6),
        "frame": principled("City_frame", (0.018, 0.019, 0.02), 0.35, 0.7),
        "trim": principled("City_trim", (0.17, 0.16, 0.145), 0.65),
        "roof": principled("City_roof", (0.025, 0.025, 0.027), 0.9),
        "awning": principled("City_awning", (0.09, 0.015, 0.012), 0.6),
        "blind": principled("City_blind", (0.3, 0.22, 0.14), 0.9, emission=(1.0, 0.62, 0.3), strength=0.5),
        "rooms": [
            room_light("City_room_warm", (1.0, 0.58, 0.24), 2.4),
            room_light("City_room_amber", (1.0, 0.42, 0.12), 1.3),
            room_light("City_room_neutral", (1.0, 0.85, 0.65), 1.8),
            room_light("City_room_cool", (0.45, 0.65, 1.0), 1.1),
        ],
        "shops": [
            shop_light("City_shop_warm", (1.0, 0.72, 0.45), 2.2),
            shop_light("City_shop_white", (0.85, 0.92, 1.0), 1.7),
        ],
        "signs": [
            principled(f"City_sign_{i}", color, 0.3, emission=color, strength=6.0)
            for i, color in enumerate(SIGN_COLORS)
        ],
    }


def building(params):
    name = params.get("name") or "Building"
    origin = triple(params, "location", [0, 0, 0], -1e5, 1e5)
    turn = math.radians(number(params, "rotation_z", 0, -360, 360))
    row = params.get("row_length")
    if row is not None:
        row = number(params, "row_length", 0, 6, 600)
    width = number(params, "width", 12, 3, 80)
    depth = number(params, "depth", 10, 2, 60)
    floors = int(number(params, "floors", 5, 1, 40))
    floor_height = number(params, "floor_height", 3.2, 2.4, 6)
    ground_height = number(params, "ground_height", 4, 2.6, 8)
    bay_width = number(params, "bay_width", 2.4, 1, 8)
    lit = number(params, "lit_fraction", 0.25, 0, 1)
    wall = params.get("wall", "mixed")
    if wall != "mixed" and wall not in WALLS:
        raise ValueError(f"wall must be mixed or one of {', '.join(WALLS)}")
    shop = bool(params.get("shopfront", True))
    seed = int(number(params, "seed", 0, -1_000_000, 1_000_000))
    rng = random.Random(seed)

    def spec(index, own_width):
        varied = floors if row is None else max(1, min(40, floors + rng.randint(-2, 2)))
        return {
            "name": name if row is None else f"{name}_{index:02d}",
            "width": own_width,
            "depth": depth,
            "floors": varied,
            "floor_height": floor_height,
            "ground_height": ground_height,
            "bay_width": bay_width,
            "wall": rng.choice(WALLS) if wall == "mixed" else wall,
            "color": rng.randrange(3),
            "lit_fraction": lit,
            "shopfront": shop,
        }

    if row is None:
        specs, offsets = [spec(0, width)], [0.0]
    else:
        widths, used = [], 0.0
        while row - used > 0.01:
            own = rng.uniform(0.65, 1.35) * width
            if row - used - own < width * 0.55:  # the last one takes what is left
                own = row - used
            widths.append(own)
            used += own
        specs = [spec(index, own) for index, own in enumerate(widths)]
        offsets = [sum(widths[:index]) + own / 2 - row / 2 for index, own in enumerate(widths)]
    if len(specs) > MAX_BUILDINGS:
        raise ValueError(f"That is {len(specs)} buildings; the limit is {MAX_BUILDINGS}. Widen them or shorten the row")
    expected = sum(s["floors"] * max(1, round((s["width"] - 0.6) / bay_width)) for s in specs)
    if expected > MAX_WINDOWS:
        raise ValueError(f"About {expected} windows exceed the limit of {MAX_WINDOWS}; use fewer floors or wider bays")
    taken = [s["name"] for s in specs if bpy.data.objects.get(s["name"]) is not None]
    if taken:
        raise ValueError(f"An object named '{taken[0]}' already exists")
    collection = bpy.context.scene.collection
    if row is not None:
        if bpy.data.collections.get(name) is not None:
            raise ValueError(f"A collection named '{name}' already exists")
        collection = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(collection)

    materials = shared_materials()
    made, windows, lit_windows, faces = [], 0, 0, 0
    for item, offset in zip(specs, offsets, strict=True):
        mesh, height, count, lit_count = building_mesh(item, rng, materials)
        obj = bpy.data.objects.new(item["name"], mesh)
        obj.location = (origin[0] + offset * math.cos(turn), origin[1] + offset * math.sin(turn), origin[2])
        obj.rotation_euler = (0, 0, turn)
        collection.objects.link(obj)
        obj["mcp_building"] = {
            "version": 1,
            "width": item["width"],
            "depth": item["depth"],
            "floors": item["floors"],
            "floor_height": item["floor_height"],
            "ground_height": item["ground_height"],
            "wall": item["wall"],
            "shopfront": bool(item["shopfront"]),
            "recess": RECESS,
            **item["layout"],
        }
        windows += count
        lit_windows += lit_count
        faces += len(mesh.polygons)
        made.append(
            {
                "name": obj.name,
                "width": round(item["width"], 3),
                "floors": item["floors"],
                "height": round(height + 0.6, 3),
                "wall": item["wall"],
            }
        )
    return {
        "name": name,
        "collection": collection.name,
        "buildings": made,
        "windows": windows,
        "lit_windows": lit_windows,
        "faces": faces,
        "notes": [
            "Side and back walls are plain; place buildings so only fronts are seen close up",
            "Lit windows and signs glow but light little; add area lights where they should spill onto the street",
        ],
    }


try:
    __result__ = building(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
