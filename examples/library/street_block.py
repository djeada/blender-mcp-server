"""Lay out a straight city street along Y: wet asphalt, curbs, paved sidewalks, road paint and street lamps.

Args:
    name (str): Collection name and object prefix. Default: Street
    location (list[float]): Middle of the road surface. Default: [0, 0, 0]
    length (float): Street length along Y, 6 to 500 m. Default: 60
    road_width (float): Carriageway width, 3 to 40 m. Default: 9
    sidewalk_width (float): Width of each sidewalk, 0 to 15 m. Default: 3
    wetness (float): 0 is dry, 1 is covered in puddles. Default: 0.5
    markings (bool): Centre dashes and edge lines. Default: true
    crosswalk_at (float): Y offset of a zebra crossing from the middle; omit for none.
    lamp_spacing (float): Distance between lamps, alternating sides; 0 for none. Default: 14
    lamp_height (float): 2 to 15 m. Default: 5.5
    lamp_color (list[float]): Linear RGB. Default: [1.0, 0.6, 0.28] (sodium-warm)
    lamp_power (float): Watts per lamp. Default: 700
    seed (int): Varies puddles. Default: 0

Result:
    collection, objects, lamps, building_lines (x and rotation_z for the building recipe on each side),
    materials and notes.

Materials are procedural and need no UVs. Materials named City_* are shared with other city recipes. The collection
records the street's dimensions and lamp positions in the custom property mcp_street, and its objects carry mcp_region
(road, sidewalk or markings); the place-decals and street-furniture recipes read both.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy

CURB = 0.15
MAX_LAMPS = 60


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


def new_material(name, color, roughness, metallic=0.0, emission=None, strength=0.0):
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
    return material, shader


def shared(name, build):
    return bpy.data.materials.get(name) or build(name)


class Graph:
    def __init__(self, material):
        self.tree = material.node_tree
        coordinates = self.add("ShaderNodeTexCoord")
        self.position = coordinates.outputs["Object"]

    def add(self, kind, **settings):
        node = self.tree.nodes.new(kind)
        for key, value in settings.items():
            setattr(node, key, value)
        return node

    def noise(self, scale, detail=4.0, offset=0.0):
        mapping = self.add("ShaderNodeMapping")
        mapping.inputs["Location"].default_value = (offset, offset * 1.7, 0)
        self.tree.links.new(self.position, mapping.inputs["Vector"])
        node = self.add("ShaderNodeTexNoise")
        node.inputs["Scale"].default_value = scale
        node.inputs["Detail"].default_value = detail
        self.tree.links.new(mapping.outputs["Vector"], node.inputs["Vector"])
        return node.outputs["Fac"]

    def remap(self, source, low, high, to_low, to_high):
        node = self.add("ShaderNodeMapRange")
        for key, value in (("From Min", low), ("From Max", high), ("To Min", to_low), ("To Max", to_high)):
            node.inputs[key].default_value = value
        self.tree.links.new(source, node.inputs["Value"])
        return node.outputs["Result"]

    def ramp(self, source, first, second):
        node = self.add("ShaderNodeValToRGB")
        node.color_ramp.elements[0].position = 0.35
        node.color_ramp.elements[0].color = (*first, 1.0)
        node.color_ramp.elements[1].position = 0.65
        node.color_ramp.elements[1].color = (*second, 1.0)
        self.tree.links.new(source, node.inputs[0])
        return node.outputs["Color"]

    def link(self, source, target):
        self.tree.links.new(source, target)


def ground_material(name, dark, light, dry_roughness, wetness, seed, grain, slabs=0.0):
    """Mottled mineral surface whose puddles are darker, mirror-smooth and flat."""
    material, shader = new_material(name, dark, dry_roughness)
    graph = Graph(material)
    mottle = graph.ramp(graph.noise(0.6, 6.0), dark, light)
    # Puddles cover more of the ground as wetness rises.
    edge = 0.72 - 0.34 * wetness
    puddle = graph.remap(graph.noise(0.22, 3.0, seed * 7.13 + 3.0), edge - 0.04, edge + 0.04, 0.0, 1.0)
    damp = dry_roughness - (dry_roughness - 0.32) * wetness
    roughness = graph.add("ShaderNodeMapRange")
    roughness.inputs["To Min"].default_value = damp
    roughness.inputs["To Max"].default_value = 0.04 if wetness > 0 else damp
    graph.link(puddle, roughness.inputs["Value"])
    graph.link(roughness.outputs["Result"], shader.inputs["Roughness"])
    shade = graph.add("ShaderNodeHueSaturation")
    graph.link(graph.remap(puddle, 0.0, 1.0, 1.0, 1.0 - 0.55 * min(1.0, wetness * 2)), shade.inputs["Value"])
    graph.link(mottle, shade.inputs["Color"])
    color = shade.outputs["Color"]
    height = graph.noise(grain, 2.0)
    if slabs:
        brick = graph.add("ShaderNodeTexBrick", offset=0.5)
        brick.inputs["Scale"].default_value = 1.0
        brick.inputs["Brick Width"].default_value = slabs
        brick.inputs["Row Height"].default_value = slabs
        brick.inputs["Mortar Size"].default_value = 0.012
        brick.inputs["Color1"].default_value = (1, 1, 1, 1)
        brick.inputs["Color2"].default_value = (0.82, 0.82, 0.82, 1)
        brick.inputs["Mortar"].default_value = (0.35, 0.35, 0.35, 1)
        graph.link(graph.position, brick.inputs["Vector"])
        joined = graph.add("ShaderNodeVectorMath", operation="MULTIPLY")
        graph.link(color, joined.inputs[0])
        graph.link(brick.outputs["Color"], joined.inputs[1])
        color = joined.outputs[0]
    graph.link(color, shader.inputs["Base Color"])
    bump = graph.add("ShaderNodeBump")
    bump.inputs["Distance"].default_value = 0.01
    graph.link(graph.remap(puddle, 0.0, 1.0, 0.6, 0.02), bump.inputs["Strength"])
    graph.link(height, bump.inputs["Height"])
    graph.link(bump.outputs["Normal"], shader.inputs["Normal"])
    return material


def add_box(vertices, faces, groups, low, high, material):
    x0, y0, z0 = low
    x1, y1, z1 = high
    start = len(vertices)
    vertices += [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    for face in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)):
        faces.append([start + i for i in face])
        groups.append(material)


def mesh_object(name, vertices, faces, groups, materials, collection, location):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    for material in materials:
        mesh.materials.append(material)
    mesh.polygons.foreach_set("material_index", groups)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    collection.objects.link(obj)
    return obj


def lamp_mesh(name, height, materials):
    """Pole, arm toward +X and a head whose underside glows. The foot is at the origin."""
    vertices, faces, groups = [], [], []
    add_box(vertices, faces, groups, (-0.14, -0.14, 0), (0.14, 0.14, 0.5), 0)
    add_box(vertices, faces, groups, (-0.07, -0.07, 0.5), (0.07, 0.07, height), 0)
    add_box(vertices, faces, groups, (0, -0.04, height - 0.08), (1.1, 0.04, height), 0)
    add_box(vertices, faces, groups, (0.8, -0.18, height - 0.16), (1.35, 0.18, height - 0.04), 0)
    add_box(vertices, faces, groups, (0.85, -0.14, height - 0.19), (1.3, 0.14, height - 0.16), 1)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    for material in materials:
        mesh.materials.append(material)
    mesh.polygons.foreach_set("material_index", groups)
    mesh.update()
    return mesh


def street_block(params):
    name = params.get("name") or "Street"
    if bpy.data.collections.get(name) is not None:
        raise ValueError(f"A collection named '{name}' already exists")
    origin = triple(params, "location", [0, 0, 0], -1e5, 1e5)
    length = number(params, "length", 60, 6, 500)
    road = number(params, "road_width", 9, 3, 40)
    walk = number(params, "sidewalk_width", 3, 0, 15)
    wetness = number(params, "wetness", 0.5, 0, 1)
    spacing = number(params, "lamp_spacing", 14, 0, 200)
    lamp_height = number(params, "lamp_height", 5.5, 2, 15)
    color = triple(params, "lamp_color", [1.0, 0.6, 0.28], 0, 1)
    power = number(params, "lamp_power", 700, 0, 100000)
    seed = int(number(params, "seed", 0, -1_000_000, 1_000_000))
    crosswalk = params.get("crosswalk_at")
    if crosswalk is not None:
        crosswalk = number(params, "crosswalk_at", 0, -length / 2 + 2, length / 2 - 2)
    markings = bool(params.get("markings", True))
    count = int(length // spacing) if spacing else 0
    if count > MAX_LAMPS:
        raise ValueError(f"That is {count} lamps; the limit is {MAX_LAMPS}. Increase lamp_spacing")

    collection = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(collection)
    asphalt = ground_material(f"{name}_asphalt", (0.012, 0.012, 0.014), (0.035, 0.034, 0.033), 0.75, wetness, seed, 45)
    paving = ground_material(
        f"{name}_paving", (0.09, 0.085, 0.08), (0.17, 0.16, 0.15), 0.8, wetness * 0.7, seed + 1, 25, slabs=0.6
    )
    curb = shared("City_curb", lambda n: new_material(n, (0.2, 0.19, 0.18), 0.6)[0])
    paint = shared("City_road_paint", lambda n: new_material(n, (0.55, 0.55, 0.52), 0.35)[0])
    metal = shared("City_lamp_metal", lambda n: new_material(n, (0.03, 0.035, 0.04), 0.4, 0.8)[0])

    half, end = road / 2, length / 2
    created = []

    def box_object(suffix, boxes, materials):
        vertices, faces, groups = [], [], []
        for low, high, index in boxes:
            add_box(vertices, faces, groups, low, high, index)
        obj = mesh_object(f"{name}_{suffix}", vertices, faces, groups, materials, collection, origin)
        obj["mcp_region"] = suffix.split("_")[0]
        created.append(obj.name)

    box_object("road", [((-half, -end, -0.3), (half, end, 0.0), 0)], [asphalt])
    if walk:
        for side, sign in (("L", -1), ("R", 1)):
            inner, outer = sign * (half + 0.18), sign * (half + walk)
            edge = sign * half
            box_object(
                f"sidewalk_{side}",
                [
                    ((min(edge, inner), -end, -0.3), (max(edge, inner), end, CURB + 0.005), 1),
                    ((min(inner, outer), -end, -0.3), (max(inner, outer), end, CURB), 0),
                ],
                [paving, curb],
            )
    if markings or crosswalk is not None:
        stripes = []

        def stripe(x0, x1, y0, y1):
            stripes.append(((x0, y0, 0.0), (x1, y1, 0.004), 0))

        def clear(y0, y1):
            return crosswalk is None or y1 < crosswalk - 2.2 or y0 > crosswalk + 2.2

        if markings:
            y = -end + 1.0
            while y + 3.0 <= end:
                if clear(y, y + 3.0):
                    stripe(-0.07, 0.07, y, y + 3.0)
                y += 6.0
            for sign in (-1, 1):
                x = sign * (half - 0.3)
                for y0, y1 in (
                    ((-end, end),) if crosswalk is None else ((-end, crosswalk - 2.2), (crosswalk + 2.2, end))
                ):
                    stripe(x - 0.06, x + 0.06, y0, y1)
        if crosswalk is not None:
            x = -half + 0.5
            while x + 0.5 <= half - 0.4:
                stripe(x, x + 0.5, crosswalk - 1.5, crosswalk + 1.5)
                x += 1.0
        if stripes:
            box_object("markings", stripes, [paint])

    lamps = []
    if count:
        glow = new_material(f"{name}_lamp_glow", color, 0.4, emission=color, strength=25.0)[0]
        mesh = lamp_mesh(f"{name}_lamp_mesh", lamp_height, [metal, glow])
        light = bpy.data.lights.new(f"{name}_lamp_light", "SPOT")
        light.color = color
        light.energy = power
        light.spot_size = math.radians(150)
        light.spot_blend = 0.6
        light.shadow_soft_size = 0.15
        first = -end + (length - spacing * (count - 1)) / 2
        for index in range(count):
            sign = 1 if index % 2 else -1
            x = sign * (half + min(0.45, walk))
            y = first + index * spacing
            turn = math.pi if sign > 0 else 0.0  # the arm reaches over the road
            post = bpy.data.objects.new(f"{name}_lamp_{index:02d}", mesh)
            post.location = (origin[0] + x, origin[1] + y, origin[2] + (CURB if walk else 0))
            post.rotation_euler = (0, 0, turn)
            collection.objects.link(post)
            lamp = bpy.data.objects.new(f"{name}_light_{index:02d}", light)
            lamp.parent = post
            lamp.location = (1.08, 0, lamp_height - 0.24)
            collection.objects.link(lamp)
            lamps.append(post.name)

    line = half + walk
    collection["mcp_street"] = {
        "version": 1,
        "location": origin,
        "length": length,
        "road_width": road,
        "sidewalk_width": walk,
        "curb_height": CURB,
        "sidewalk_height": CURB if walk else 0.0,
        "wetness": wetness,
        "seed": seed,
        "crosswalk_at": crosswalk if crosswalk is not None else -1e9,
        "lamp_xy": [value for post in lamps for value in tuple(bpy.data.objects[post].location)[:2]],
        "lamp_height": lamp_height,
    }
    return {
        "collection": collection.name,
        "objects": created,
        "lamps": lamps,
        "building_lines": [
            {"side": "left", "x": round(origin[0] - line, 4), "rotation_z": 90},
            {"side": "right", "x": round(origin[0] + line, 4), "rotation_z": -90},
        ],
        "sidewalk_height": CURB if walk else 0,
        "materials": [asphalt.name, paving.name],
        "notes": [
            "Put rows of buildings on building_lines with the building recipe (row_length, location x, rotation_z)",
            "Puddles need something to reflect: lit windows, lamps and a sky",
        ],
    }


try:
    __result__ = street_block(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
