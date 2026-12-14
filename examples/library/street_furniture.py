"""Furnish a street from the street-block recipe: bollards, benches, hydrants, bins and sign posts, and anchors where
imported cars and people should stand.

Furniture stands on the sidewalks, facing the road, clear of the lamps, the crosswalk, the curb, the building line and
each other. Each kind shares one mesh, so copies cost almost nothing. Cars and people are not generated: anchors are empties
that record a footprint, a size and a facing, and an imported or instanced model is placed on them with its origin at
the anchor (see place-instances and blender_import_file). The anchor's pose is its world matrix.

Args:
    street (str): The street collection made by street-block. Required.
    name (str): Collection name and object prefix; neither may exist. Default: Furniture
    items (dict): Count per kind: bollard (placed in short rows), bench, hydrant, bin, signpost.
        Default: {"bollard": 6, "bench": 3, "bin": 4, "hydrant": 2, "signpost": 2}
    anchors (dict): {"cars": n, "people": n} anchor empties: cars parked along the curb, people on the sidewalk.
    clearance (float): Smallest gap between any two footprints in metres, 0 to 3. Default: 0.3
    max_objects (int): Refuse a request for more than this many objects, 1 to 400. Default: 120
    seed (int): Fixes where things go. Default: 0

Result:
    collection, objects, counts (per kind: requested, placed), anchors (name, kind, size, forward),
    rejected (per reason), triangles, placement_hash, stopped and notes.

Furniture is flat-coloured boxes and prisms that reuse City_* materials and need no UVs. It is a stand-in for
close-range hero assets and suits mid-range shots. Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import hashlib
import math
import random

import bpy

DEFAULT_ITEMS = {"bollard": 6, "bench": 3, "bin": 4, "hydrant": 2, "signpost": 2}
CAR = (1.9, 4.6, 1.5)  # width, length, height of a parked car's anchor
PERSON = (0.6, 0.6, 1.75)
# Footprint (width across, depth along the facing) and where on the sidewalk the kind stands.
SIZES = {
    "bollard": (0.22, 0.22),
    "bench": (1.8, 0.55),
    "hydrant": (0.32, 0.32),
    "bin": (0.5, 0.5),
    "signpost": (0.12, 0.12),
}
TRY = 60


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def principled(name, color, roughness, metallic=0.0):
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
    return material


class Builder:
    def __init__(self):
        self.vertices, self.faces, self.groups, self.materials = [], [], [], []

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

    def prism(self, cx, cy, radius, z0, z1, material, sides=10):
        ring = [
            (cx + radius * math.cos(math.tau * i / sides), cy + radius * math.sin(math.tau * i / sides))
            for i in range(sides)
        ]
        for i in range(sides):
            (xa, ya), (xb, yb) = ring[i], ring[(i + 1) % sides]
            self.face([(xa, ya, z0), (xb, yb, z0), (xb, yb, z1), (xa, ya, z1)], material)
        self.face([(x, y, z1) for x, y in ring], material)

    def mesh(self, name):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(self.vertices, [], self.faces)
        for material in self.materials:
            mesh.materials.append(material)
        mesh.polygons.foreach_set("material_index", self.groups)
        mesh.update()
        return mesh

    def triangles(self):
        return sum(len(face) - 2 for face in self.faces)


def build_kind(kind):
    """One piece of furniture, standing on z=0 and centred on x=y=0, facing +Y."""
    steel = principled("City_furniture_steel", (0.05, 0.055, 0.06), 0.4, 0.8)
    b = Builder()
    w, d = SIZES[kind]
    if kind == "bollard":
        wood = principled("City_bollard", (0.04, 0.04, 0.045), 0.5, 0.6)
        b.prism(0, 0, 0.09, 0.0, 0.85, wood)
        b.prism(0, 0, 0.1, 0.85, 0.9, steel)
    elif kind == "bench":
        slats = principled("City_bench_wood", (0.12, 0.07, 0.035), 0.7)
        for y0 in (-0.2, -0.07, 0.06):  # seat slats
            b.box(-w / 2, w / 2, y0, y0 + 0.11, 0.43, 0.47, slats)
        for z0 in (0.58, 0.72, 0.86):  # back slats, leaning against the +Y side
            b.box(-w / 2, w / 2, -d / 2, -d / 2 + 0.04, z0, z0 + 0.1, slats)
        for x in (-w / 2 + 0.08, w / 2 - 0.12):
            b.box(x, x + 0.05, -d / 2, d / 2, 0.0, 0.43, steel)
            b.box(x, x + 0.05, -d / 2, -d / 2 + 0.05, 0.43, 0.9, steel)
    elif kind == "hydrant":
        red = principled("City_hydrant", (0.3, 0.02, 0.015), 0.45, 0.3)
        b.prism(0, 0, 0.11, 0.0, 0.6, red, 12)
        b.prism(0, 0, 0.13, 0.6, 0.66, red, 12)
        b.prism(0, 0, 0.07, 0.66, 0.74, red, 8)
        for x in (-1, 1):
            b.box(x * 0.11 - 0.05, x * 0.11 + 0.05, -0.05, 0.05, 0.35, 0.45, red)
    elif kind == "bin":
        green = principled("City_bin", (0.02, 0.07, 0.045), 0.55, 0.4)
        b.prism(0, 0, 0.23, 0.0, 0.85, green, 10)
        b.prism(0, 0, 0.25, 0.85, 0.92, steel, 10)
        b.box(-0.06, 0.06, d / 2 - 0.1, d / 2 - 0.02, 0.6, 0.78, steel)
    else:  # signpost
        plate = principled("City_signpost_plate", (0.08, 0.14, 0.5), 0.4, 0.2)
        b.prism(0, 0, 0.04, 0.0, 2.8, steel, 8)
        b.box(-0.3, 0.3, 0.05, 0.07, 2.2, 2.8, plate)
        b.box(-0.27, 0.27, 0.07, 0.075, 2.25, 2.75, principled("City_signpost_face", (0.7, 0.7, 0.72), 0.4))
    return b


def rectangle(cx, cy, width, depth, turn):
    """The plan footprint of an item turned a quarter around: x extent, y extent."""
    if abs(math.sin(turn)) > 0.5:
        return cx - depth / 2, cx + depth / 2, cy - width / 2, cy + width / 2
    return cx - width / 2, cx + width / 2, cy - depth / 2, cy + depth / 2


def overlaps(a, b, gap):
    return a[0] < b[1] + gap and a[1] > b[0] - gap and a[2] < b[3] + gap and a[3] > b[2] - gap


def furnish(params):
    street = params.get("street")
    collection = bpy.data.collections.get(street) if isinstance(street, str) else None
    record = collection.get("mcp_street") if collection is not None else None
    if record is None:
        raise ValueError("street must name a collection made by the street-block recipe")
    info = dict(record)
    name = params.get("name") or "Furniture"
    if bpy.data.collections.get(name) is not None or any(o.name.startswith(f"{name}_") for o in bpy.data.objects):
        raise ValueError(f"A collection or objects named '{name}' already exist; choose another name")
    items = params.get("items")
    if items is None:
        items = dict(DEFAULT_ITEMS)
    if not isinstance(items, dict):
        raise ValueError('items must be an object of counts such as {"bench": 2}')
    for kind, count in items.items():
        if kind not in SIZES:
            raise ValueError(f"Unknown kind '{kind}'; use {', '.join(SIZES)}")
        if number(count, f"items.{kind}", 0, 400) != int(count):
            raise ValueError(f"items.{kind} must be a whole number")
    items = {kind: int(count) for kind, count in items.items() if count}
    wanted = params.get("anchors", {})
    if not isinstance(wanted, dict) or any(key not in ("cars", "people") for key in wanted):
        raise ValueError("anchors must be an object with cars and or people")
    anchors = {key: int(number(value, f"anchors.{key}", 0, 400)) for key, value in wanted.items()}
    gap = number(params.get("clearance", 0.3), "clearance", 0, 3)
    limit = int(number(params.get("max_objects", 120), "max_objects", 1, 400))
    total = sum(items.values()) + sum(anchors.values())
    if total > limit:
        raise ValueError(f"That is {total} objects; the limit is {limit}. Lower the counts or raise max_objects")
    seed = int(number(params.get("seed", 0), "seed", -1_000_000, 1_000_000))
    walk = float(info["sidewalk_width"])
    if items and walk < 0.9:
        raise ValueError("The street has no sidewalk wide enough for furniture; use anchors only or a wider sidewalk")

    origin, length, half = info["location"], float(info["length"]), float(info["road_width"]) / 2
    curb_top = float(info["sidewalk_height"])
    crosswalk = float(info["crosswalk_at"])
    lamps = [
        (info["lamp_xy"][i] - origin[0], info["lamp_xy"][i + 1] - origin[1]) for i in range(0, len(info["lamp_xy"]), 2)
    ]
    rng = random.Random(seed)
    taken, placed, anchor_list, rejected = [], [], [], {}
    for lx, ly in lamps:  # a lamp post and its foot
        taken.append((lx - 0.4, lx + 0.4, ly - 0.4, ly + 0.4))

    def reject(reason):
        rejected[reason] = rejected.get(reason, 0) + 1

    def try_place(kind, side, y, offset_from_curb, from_building=False):
        width, depth = SIZES[kind]
        turn = math.pi / 2 if side > 0 else -math.pi / 2  # the front faces the road
        inner = half + 0.18
        x = side * (inner + offset_from_curb if not from_building else half + walk - offset_from_curb)
        box = rectangle(x, y, width, depth, turn)
        low, high = sorted((side * (inner + 0.02), side * (half + walk - 0.02)))
        if box[0] < low or box[1] > high:
            reject("off_sidewalk")
            return None
        if abs(y) > length / 2 - 0.5:
            reject("end")
            return None
        if crosswalk > -1e8 and abs(y - crosswalk) < 2.6:
            reject("crosswalk")
            return None
        if any(overlaps(box, other, gap) for other in taken):
            reject("overlap")
            return None
        taken.append(box)
        return {"kind": kind, "x": x, "y": y, "turn": turn, "box": box}

    for kind in sorted(items):
        want, done = items[kind], 0
        offset = {"bollard": 0.3, "hydrant": 0.5, "signpost": 0.45, "bench": 0.45, "bin": 0.4}[kind]
        near_building = kind in ("bench", "bin")
        guard = 0
        while done < want and guard < TRY * want:
            guard += 1
            side = rng.choice((-1, 1))
            y = rng.uniform(-length / 2 + 1, length / 2 - 1)
            if kind == "bollard":  # a short row along the curb
                row = min(want - done, rng.randint(2, 5))
                made = []
                for index in range(row):
                    piece = try_place(kind, side, y + index * 1.5, offset)
                    if piece is None:
                        break
                    made.append(piece)
                placed += made
                done += len(made)
                continue
            piece = try_place(kind, side, y, offset, from_building=near_building)
            if piece is not None:
                placed.append(piece)
                done += 1
    summary = {
        kind: {"requested": items[kind], "placed": sum(1 for p in placed if p["kind"] == kind)} for kind in items
    }

    # Anchors: cars along the road edge, people on the sidewalk.
    for _ in range(anchors.get("cars", 0)):
        for _try in range(TRY):
            side = rng.choice((-1, 1))
            y = rng.uniform(-length / 2 + CAR[1] / 2 + 0.5, length / 2 - CAR[1] / 2 - 0.5)
            x = side * (half - CAR[0] / 2 - 0.45)
            box = (x - CAR[0] / 2, x + CAR[0] / 2, y - CAR[1] / 2, y + CAR[1] / 2)
            if crosswalk > -1e8 and abs(y - crosswalk) < 2.6 + CAR[1] / 2:
                reject("crosswalk")
            elif any(overlaps(box, other, 0.6) for other in taken):
                reject("overlap")
            else:
                taken.append(box)
                anchor_list.append({"kind": "car", "x": x, "y": y, "forward": (0.0, -side, 0.0), "size": CAR, "z": 0.0})
                break
    for _ in range(anchors.get("people", 0)):
        for _try in range(TRY):
            side = rng.choice((-1, 1))
            x = side * (half + 0.18 + rng.uniform(0.4, max(0.45, walk - 0.4)))
            y = rng.uniform(-length / 2 + 1, length / 2 - 1)
            box = (x - PERSON[0] / 2, x + PERSON[0] / 2, y - PERSON[1] / 2, y + PERSON[1] / 2)
            if any(overlaps(box, other, gap) for other in taken):
                reject("overlap")
            else:
                taken.append(box)
                angle = rng.uniform(0, math.tau)
                anchor_list.append(
                    {
                        "kind": "person",
                        "x": x,
                        "y": y,
                        "forward": (math.cos(angle), math.sin(angle), 0.0),
                        "size": PERSON,
                        "z": curb_top,
                    }
                )
                break
    stopped = (
        "count"
        if all(v["requested"] == v["placed"] for v in summary.values())
        and len([a for a in anchor_list if a["kind"] == "car"]) == anchors.get("cars", 0)
        and len([a for a in anchor_list if a["kind"] == "person"]) == anchors.get("people", 0)
        else "attempts"
    )

    group = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(group)
    meshes, made, names, triangles, digest = {}, [], [], 0, hashlib.sha1()
    try:
        counters = {}
        for piece in placed:
            kind = piece["kind"]
            if kind not in meshes:
                builder = build_kind(kind)
                meshes[kind] = builder.mesh(f"{name}_{kind}_mesh")
                meshes[kind]["triangles"] = builder.triangles()
            counters[kind] = counters.get(kind, 0) + 1
            obj = bpy.data.objects.new(f"{name}_{kind}_{counters[kind]:02d}", meshes[kind])
            obj.location = (origin[0] + piece["x"], origin[1] + piece["y"], origin[2] + curb_top)
            obj.rotation_euler = (0, 0, piece["turn"])
            obj["mcp_furniture"] = {"kind": kind, "footprint": list(SIZES[kind])}
            group.objects.link(obj)
            names.append(obj.name)
            triangles += meshes[kind]["triangles"]
            digest.update(f"{kind}:{round(piece['x'], 3)}:{round(piece['y'], 3)};".encode())
        for index, anchor in enumerate(anchor_list):
            obj = bpy.data.objects.new(f"{name}_anchor_{anchor['kind']}_{index:02d}", None)
            obj.empty_display_type = "ARROWS"
            obj.empty_display_size = 0.6
            obj.location = (origin[0] + anchor["x"], origin[1] + anchor["y"], origin[2] + anchor["z"])
            obj.rotation_euler = (0, 0, math.atan2(anchor["forward"][1], anchor["forward"][0]) - math.pi / 2)
            obj["mcp_anchor"] = {
                "kind": anchor["kind"],
                "size": list(anchor["size"]),
                "forward": list(anchor["forward"]),
            }
            group.objects.link(obj)
            made.append(obj.name)
            digest.update(f"{anchor['kind']}:{round(anchor['x'], 3)}:{round(anchor['y'], 3)};".encode())
    except Exception:
        for obj in list(group.objects):
            bpy.data.objects.remove(obj)
        bpy.data.collections.remove(group)
        for mesh in meshes.values():
            bpy.data.meshes.remove(mesh)
        raise
    return {
        "collection": group.name,
        "objects": names + made,
        "counts": summary,
        "anchors": [
            {"name": n, "kind": a["kind"], "size": list(a["size"]), "forward": [round(v, 4) for v in a["forward"]]}
            for n, a in zip(made, anchor_list, strict=True)
        ],
        "rejected": rejected,
        "triangles": triangles,
        "placement_hash": digest.hexdigest()[:16],
        "stopped": stopped,
        "notes": [
            "Place an imported car or person with its origin at an anchor: model.matrix_world = anchor.matrix_world",
            "An anchor's local +Y is the model's forward direction; its size is the footprint to keep clear",
        ],
    }


try:
    __result__ = furnish(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
