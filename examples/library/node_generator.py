"""Build assets from parameters: run a Geometry Nodes group with checked values, or the built-in modular house.

Args:
    operation (str): inspect, instantiate or house. Default: inspect
    group (str): inspect, instantiate: a Geometry Nodes group. inspect without it lists the groups
    path (str): inspect, instantiate: absolute path of a .blend to append the group from. Default: this file
    name (str): instantiate, house: the new object and its own collection. Default: the group's name, or House
    values (dict): instantiate: {parameter ID or unique name: value}. Others keep the group's defaults
    seed (int): 0 to 2147483647. instantiate: goes to the integer parameter named Seed. house: varies tile lift,
        door place and chimney. Default: the group's own, or 0
    materials (dict): instantiate: {material parameter ID or name: existing material}. house: {walls, roof, trim,
        glass: existing material}, all four required, and door (default: the trim)
    location (list[float]): instantiate, house: where the object stands. Default: [0, 0, 0]
    apply (bool): instantiate: keep the resulting mesh instead of the live modifier. Default: false
    on_exists (str): error, or replace (only what this recipe made under that name). Default: error
    floors (int): house: 1 to 6. Default: 2
    width, depth (float): house: metres along X (3 to 30) and Y (3 to 20). Default: 8 and 6
    floor_height (float): house: metres, 2.2 to 5. Default: 2.8
    roof (str): house: gable, hip or flat. Default: gable
    pitch (float): house: roof slope in degrees, 15 to 60. Default: 42
    windows (int): house: per floor on the front, 0 to 12; other sides follow. Default: one per 2 m
    timber (bool): house: posts, rails and braces on the walls above the ground floor. Default: true

Result: operation, plus:
    inspect: groups, or group, parameters (id, name, type, default, min, max, supported), outputs, unsupported,
        nondeterministic (what can make two builds differ), blocked (why it cannot be run) and seed_parameter.
    instantiate, house: objects (names), collection, digest (of the resulting geometry), deterministic, vertices,
        faces, instances, size, values (all of them), materials, open_materials, seed, nondeterministic, notes, and for
        instantiate group and source_sha256 (of the .blend).

Parameter IDs are the socket identifiers Blender keeps when a parameter is renamed or moved. Supported types: float, int,
bool, vector, color, string, material, object and collection; the rest are listed in unsupported and keep their
defaults. Values outside a parameter's range are refused, never clamped.
Nothing runs scripts: a group with drivers, nodes or images that read external files, or linked libraries, is refused.
Every build is evaluated twice and compared; scene time, simulation, the active camera, the viewport flag and other
objects in the file are reported as nondeterministic, because two evaluations in one session cannot reveal them.
The house stands on z = 0 with its front along -Y, one mesh with one material slot per part. It is a shell: there is no
interior, and trim, tiles and frames are separate closed pieces that touch the walls.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import hashlib
import math
import os
import random

import bpy
import numpy as np
from mathutils import Vector

OPERATIONS = ("inspect", "instantiate", "house")
SHARED = {"operation", "name", "seed", "materials", "location", "on_exists"}
KNOWN = {
    "inspect": {"operation", "group", "path"},
    "instantiate": SHARED | {"group", "path", "values", "apply"},
    "house": SHARED | {"floors", "width", "depth", "floor_height", "roof", "pitch", "windows", "timber"},
}
TAG = "mcp_node_generator"
MAX_FACES = 2_000_000
MAX_TILES = 6000
SLOTS = ("walls", "roof", "trim", "glass", "door")
TYPES = {
    "VALUE": "float",
    "INT": "int",
    "BOOLEAN": "bool",
    "VECTOR": "vector",
    "RGBA": "color",
    "STRING": "string",
    "MATERIAL": "material",
    "OBJECT": "object",
    "COLLECTION": "collection",
}
VOLATILE = {
    "GeometryNodeInputSceneTime": "reads the scene time",
    "GeometryNodeSimulationInput": "holds a simulation, which depends on the frames played before",
    "GeometryNodeInputActiveCamera": "reads the active camera",
    "GeometryNodeIsViewport": "differs between the viewport and a render",
    "GeometryNodeSelfObject": "reads the object it is on",
    "GeometryNodeObjectInfo": "reads another object",
    "GeometryNodeCollectionInfo": "reads a collection",
}


# --- arguments


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"'{label}' must be a number")
    if not low <= value <= high:
        raise ValueError(f"'{label}' must be {low:g} to {high:g}")
    return float(value)


def whole(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"'{label}' must be a whole number")
    if not low <= value <= high:
        raise ValueError(f"'{label}' must be {low} to {high}")
    return value


def text(value, label, limit=63):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"'{label}' must be text of 1 to {limit} characters")
    return value


def numbers(value, label, count, low=-1e9, high=1e9):
    if not isinstance(value, list) or len(value) != count:
        raise ValueError(f"'{label}' must be {count} numbers")
    return [number(item, label, low, high) for item in value]


def truth(value, label):
    if not isinstance(value, bool):
        raise ValueError(f"'{label}' must be true or false")
    return value


def material_of(name, label):
    found = bpy.data.materials.get(name) if isinstance(name, str) else None
    if found is None:
        raise ValueError(f"No material named '{name}' for '{label}'")
    return found


# --- node groups


def sockets(group, direction):
    """Input or output sockets in order, from the 4.0 interface or the older inputs and outputs lists."""
    interface = getattr(group, "interface", None)
    if interface is not None:
        return [s for s in interface.items_tree if s.item_type == "SOCKET" and s.in_out == direction]
    return list(group.inputs if direction == "INPUT" else group.outputs)


def socket_type(socket):
    """'VALUE', 'INT' and so on, the same for every version. Interface sockets have no 'type' before Blender 5."""
    name = getattr(socket, "socket_type", None) or getattr(socket, "bl_socket_idname", "")
    name = name.removeprefix("NodeSocket")
    for start, kind in (
        ("Float", "VALUE"),
        ("Int", "INT"),
        ("Bool", "BOOLEAN"),
        ("Vector", "VECTOR"),
        ("Color", "RGBA"),
        ("String", "STRING"),
    ):
        if name.startswith(start):
            return kind
    return name.upper()


def plain(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, bpy.types.ID):
        return value.name
    return [round(float(v), 6) for v in value]


def parameters(group):
    found = []
    for socket in sockets(group, "INPUT"):
        kind = socket_type(socket)
        if kind == "GEOMETRY":
            continue
        item = {
            "id": socket.identifier,
            "name": socket.name,
            "type": TYPES.get(kind, kind.lower()),
            "supported": kind in TYPES,
        }
        if kind in TYPES:
            item["default"] = plain(getattr(socket, "default_value", None))
        for key, limit in (("min", "min_value"), ("max", "max_value")):
            value = getattr(socket, limit, None)
            if kind in ("VALUE", "INT", "VECTOR") and value is not None and abs(value) < 2147483647:
                item[key] = plain(value)
        found.append(item)
    return found


def nested(group, seen=None):
    seen = {} if seen is None else seen
    if group.name not in seen:
        seen[group.name] = group
        for node in group.nodes:
            inner = getattr(node, "node_tree", None)
            if inner is not None:
                nested(inner, seen)
    return list(seen.values())


def external(image):
    return image is not None and image.source not in ("GENERATED", "VIEWER") and not image.packed_file


def audit(group, extra=()):
    """(blocked reasons, nondeterministic reasons) of a group and everything inside it."""
    blocked, volatile = [], []
    for tree in nested(group):
        if tree.library is not None:
            blocked.append(f"'{tree.name}' is linked from another file")
        for node in tree.nodes:
            if node.mute:
                continue
            if node.bl_idname.startswith("GeometryNodeImport"):
                blocked.append(f"'{node.name}' reads an external file")
            if node.bl_idname in VOLATILE:
                volatile.append(f"'{node.name}' {VOLATILE[node.bl_idname]}")
            images = [getattr(node, "image", None)]
            images += [getattr(s, "default_value", None) for s in node.inputs if s.type == "IMAGE"]
            blocked += [f"image '{image.name}' is an external file" for image in images if external(image)]
    for item in [*nested(group), *extra]:
        if isinstance(item, bpy.types.Image) and external(item):
            blocked.append(f"image '{item.name}' is an external file")
        for holder in (item, getattr(item, "node_tree", None)):
            animation = getattr(holder, "animation_data", None)
            if animation is not None and len(animation.drivers):
                blocked.append(f"'{item.name}' has drivers")
    return sorted(set(blocked)), sorted(set(volatile))


def every_id():
    found = {}
    for prop in bpy.data.bl_rna.properties:
        if prop.type == "COLLECTION":
            for item in getattr(bpy.data, prop.identifier):
                if isinstance(item, bpy.types.ID):
                    found[item.as_pointer()] = item
    return found


def blend_path(value):
    if not isinstance(value, str) or not os.path.isabs(value) or not value.lower().endswith(".blend"):
        raise ValueError("'path' must be an absolute .blend file path")
    if "mcp_output_path" in globals():
        value = mcp_output_path(value, create_dirs=False)
    if not os.path.isfile(value):
        raise ValueError(f"No such file: {value}")
    return value


def file_sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def fetch(args):
    """(group, IDs that came with it, sha of the file). The caller removes the IDs if it does not keep the group."""
    name = text(args.get("group"), "group")
    if args.get("path") is None:
        group = bpy.data.node_groups.get(name)
        if group is None or group.bl_idname != "GeometryNodeTree":
            raise ValueError(f"No Geometry Nodes group named '{name}'")
        return group, [], None
    path = blend_path(args["path"])
    sha = file_sha(path)
    for group in bpy.data.node_groups:
        if group.get(TAG) == f"{sha}:{name}":
            return group, [], sha
    before = every_id()
    try:
        with bpy.data.libraries.load(path, link=False) as (source, target):
            available = list(source.node_groups)
            target.node_groups = [name] if name in available else []
    except (OSError, RuntimeError):
        raise ValueError("Blender cannot read that .blend file") from None
    brought = [item for pointer, item in every_id().items() if pointer not in before]
    group = target.node_groups[0] if target.node_groups else None
    if group is None or group.bl_idname != "GeometryNodeTree":
        discard(brought)
        listed = ", ".join(available[:20]) or "none"
        raise ValueError(f"The file has no Geometry Nodes group '{name}'. Its node groups: {listed}")
    return group, brought, sha


def discard(items):
    if items:
        bpy.data.batch_remove(items)


def seed_parameter(items):
    found = [p["id"] for p in items if p["type"] == "int" and p["name"].strip().lower() == "seed"]
    return found[0] if len(found) == 1 else None


def inspect(args):
    if args.get("group") is None:
        if args.get("path") is not None:
            with bpy.data.libraries.load(blend_path(args["path"]), link=False) as (source, _):
                return {"groups": sorted(source.node_groups)[:200]}
        names = [group.name for group in bpy.data.node_groups if group.bl_idname == "GeometryNodeTree"]
        return {"groups": sorted(names)[:200]}
    group, brought, sha = fetch(args)
    try:
        items = parameters(group)
        blocked, volatile = audit(group, brought)
        outputs = [{"name": s.name, "type": socket_type(s).lower()} for s in sockets(group, "OUTPUT")]
        if not any(item["type"] == "geometry" for item in outputs):
            blocked.append("the group outputs no geometry")
        return {
            "group": args["group"],
            "parameters": items,
            "outputs": outputs,
            "unsupported": [{key: p[key] for key in ("id", "name", "type")} for p in items if not p["supported"]],
            "nondeterministic": volatile,
            "blocked": blocked,
            "seed_parameter": seed_parameter(items),
            "source_sha256": sha,
        }
    finally:
        discard(brought)


def typed(item, value):
    """A value checked against its parameter, in the exact Python type the modifier stores."""
    label, kind = f"{item['name']} ({item['id']})", item["type"]
    low, high = item.get("min", -2147483648), item.get("max", 2147483647)
    if not item["supported"]:
        raise ValueError(f"Parameter '{label}' has the unsupported type {kind}")
    if kind == "float":
        return number(value, label, low, high)
    if kind == "int":
        return whole(value, label, low, high)
    if kind == "bool":
        return truth(value, label)
    if kind == "vector":
        return numbers(value, label, 3, low, high)
    if kind == "color":
        value = [*value, 1.0] if isinstance(value, list) and len(value) == 3 else value
        return numbers(value, label, 4, 0, 1e6)
    if kind == "string":
        if not isinstance(value, str) or len(value) > 1000:
            raise ValueError(f"'{label}' must be text of at most 1000 characters")
        return value
    source = {"material": bpy.data.materials, "object": bpy.data.objects, "collection": bpy.data.collections}[kind]
    found = source.get(value) if isinstance(value, str) else None
    if found is None:
        raise ValueError(f"'{label}': no {kind} named '{value}'")
    return found


def lookup(items, key):
    found = [p for p in items if p["id"] == key] or [p for p in items if p["name"] == key]
    if len(found) != 1:
        listed = ", ".join(f"{p['name']} ({p['id']})" for p in items[:20]) or "none"
        reason = "names several parameters; use an ID" if found else "is not a parameter"
        raise ValueError(f"'{key}' {reason}. The group has: {listed}")
    return found[0]


def outcome(obj):
    """(digest, vertices, faces, instances) of what the object evaluates to, instances included."""
    obj.update_tag()
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    digest, vertices, faces, instances = hashlib.sha256(), 0, 0, 0

    def add(evaluated):
        mesh = evaluated.to_mesh()
        if mesh is None:
            return 0, 0
        try:
            points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", points)
            loops = np.empty(len(mesh.loops), dtype=np.int32)
            mesh.loops.foreach_get("vertex_index", loops)
            starts, slots = (np.empty(len(mesh.polygons), dtype=np.int32) for _ in range(2))
            mesh.polygons.foreach_get("loop_start", starts)
            mesh.polygons.foreach_get("material_index", slots)
            digest.update((np.round(points, 5) + 0.0).astype(np.float32).tobytes())  # + 0.0 turns -0 into 0
            for part in (loops, starts, slots):
                digest.update(part.tobytes())
            digest.update(repr([m.name if m else None for m in mesh.materials]).encode())
            return len(mesh.vertices), len(mesh.polygons)
        finally:
            evaluated.to_mesh_clear()

    evaluated = obj.evaluated_get(graph)
    if evaluated.type == "MESH":
        vertices, faces = add(evaluated)
    seen = {}
    for item in graph.object_instances:
        if not item.is_instance or item.parent is None or item.parent.original != obj:
            continue
        instances += 1
        matrix = obj.matrix_world.inverted() @ item.matrix_world
        digest.update(repr([round(v, 5) + 0.0 for row in matrix for v in row]).encode())
        source = item.object
        if source.type == "MESH":
            data = source.data
            if data.as_pointer() not in seen:
                seen[data.as_pointer()] = add(source)
            vertices += seen[data.as_pointer()][0]
            faces += seen[data.as_pointer()][1]
    return digest.hexdigest()[:32], vertices, faces, instances


def claim(args, default):
    """The object's name, and what a replace takes away."""
    name = text(args.get("name", default), "name")
    policy = args.get("on_exists", "error")
    if policy not in ("error", "replace"):
        raise ValueError("'on_exists' must be error or replace")
    old_object, old_home = bpy.data.objects.get(name), bpy.data.collections.get(name)
    if old_object is None and old_home is None:
        return name, None, None
    if policy == "error":
        raise ValueError(f"'{name}' exists: choose another name, or set on_exists to replace")
    for item in (old_object, old_home):
        if item is not None and not item.get(TAG):
            raise ValueError(f"'{name}' was not made by this recipe, so it is not replaced")
    if old_home is not None and any(obj != old_object for obj in old_home.all_objects):
        raise ValueError(f"The collection '{name}' holds other objects; move them out first")
    return name, old_object, old_home


def settle(name, old_object, old_home, made, home):
    """Take the old build away only once the new one is complete, then give the new one its name."""
    if old_object is not None:
        data = old_object.data
        bpy.data.objects.remove(old_object)
        if data is not None and not data.users:
            bpy.data.meshes.remove(data)
    if old_home is not None:
        bpy.data.collections.remove(old_home)
    made.name = made.data.name = home.name = name


def host(name, mesh, location):
    home = bpy.data.collections.new(name)
    home[TAG] = True
    obj = bpy.data.objects.new(name, mesh)
    obj[TAG] = True
    obj.location = location
    home.objects.link(obj)
    bpy.context.scene.collection.children.link(home)
    return obj, home


def instantiate(args):
    if args.get("group") is None:
        raise ValueError("'group' is required to instantiate")
    name, old_object, old_home = claim(args, args["group"])
    location = numbers(args.get("location", [0.0, 0.0, 0.0]), "location", 3, -1e5, 1e5)
    keep_mesh = truth(args.get("apply", False), "apply")
    values, bindings = args.get("values") or {}, args.get("materials") or {}
    if not isinstance(values, dict) or not isinstance(bindings, dict) or len(values) + len(bindings) > 200:
        raise ValueError("'values' and 'materials' are objects with at most 200 entries")
    group, brought, sha = fetch(args)
    mesh = obj = home = None
    try:
        items = parameters(group)
        blocked, volatile = audit(group, brought)
        if not any(socket_type(s) == "GEOMETRY" for s in sockets(group, "OUTPUT")):
            blocked.append("the group outputs no geometry")
        if blocked:
            raise ValueError(f"The group cannot be run: {'; '.join(blocked[:5])}")
        chosen = {}
        for source, only in ((values, None), (bindings, "material")):
            for key, value in source.items():
                item = lookup(items, key)
                if only and item["type"] != only:
                    raise ValueError(f"'{key}' takes a {item['type']}, not a material")
                if item["id"] in chosen:
                    raise ValueError(f"'{item['name']}' is given twice")
                chosen[item["id"]] = typed(item, value)
        seed_id = seed_parameter(items)
        if args.get("seed") is not None:
            seed = whole(args["seed"], "seed", 0, 2147483647)
            if seed_id is None:
                raise ValueError("The group has no single integer parameter named Seed to take the seed")
            if seed_id in chosen:
                raise ValueError("The seed is given twice: in 'seed' and in 'values'")
            chosen[seed_id] = typed(next(p for p in items if p["id"] == seed_id), seed)

        mesh = bpy.data.meshes.new(name)
        obj, home = host(name, mesh, location)
        modifier = obj.modifiers.new("Generator", "NODES")
        modifier.node_group = group
        for key, value in chosen.items():
            modifier[key] = value
        first, vertices, faces, instances = outcome(obj)
        second = outcome(obj)[0]
        if not vertices and not instances:
            raise ValueError("The group made no geometry with these values")
        if faces > MAX_FACES:
            raise ValueError(f"The result has {faces} faces, over the limit of {MAX_FACES}")
        if keep_mesh and instances:
            raise ValueError("The group outputs instances, which cannot be applied: add a Realize Instances node to it")
        notes = [f"{w.type.lower()}: {w.message}"[:200] for w in getattr(modifier, "node_warnings", [])]
        used = {}
        for item in items:
            if item["supported"]:
                used[item["id"]] = plain(chosen.get(item["id"], item["default"]))
        size = list(obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).dimensions)
        if keep_mesh:
            graph = bpy.context.evaluated_depsgraph_get()
            made = bpy.data.meshes.new_from_object(obj.evaluated_get(graph), depsgraph=graph)
            obj.modifiers.clear()
            obj.data = made
            bpy.data.meshes.remove(mesh)
            mesh = made
        elif sha is not None:
            group[TAG] = f"{sha}:{args['group']}"
    except Exception:
        for item, source in ((obj, bpy.data.objects), (home, bpy.data.collections), (mesh, bpy.data.meshes)):
            if item is not None:
                source.remove(item)
        discard(brought)
        raise
    if keep_mesh and brought:
        # The mesh stands alone; only materials it uses stay from the file.
        bound = {m.as_pointer() for m in mesh.materials if m}
        if not any(isinstance(i, bpy.types.Material) and i.as_pointer() in bound for i in brought):
            discard(brought)
    settle(name, old_object, old_home, obj, home)
    materials = {p["id"]: used[p["id"]] for p in items if p["type"] == "material"}
    return {
        "objects": [obj.name],
        "collection": home.name,
        "group": args["group"],
        "source_sha256": sha,
        "digest": first,
        "deterministic": first == second and not volatile,
        "vertices": vertices,
        "faces": faces,
        "instances": instances,
        "size": [round(v, 4) for v in size],
        "values": used,
        "materials": {key: value for key, value in materials.items() if value},
        "open_materials": [key for key, value in materials.items() if not value],
        "seed": used.get(seed_id) if seed_id else None,
        "nondeterministic": volatile + ([] if first == second else ["two evaluations gave different geometry"]),
        "notes": notes,
    }


# --- the house


class Shell:
    """Vertices, faces and their part, welded within one named piece."""

    def __init__(self):
        self.points, self.faces, self.parts, self.known = [], [], [], {}

    def point(self, co, piece):
        key = (piece, round(co[0], 4), round(co[1], 4), round(co[2], 4))
        if key not in self.known:
            self.known[key] = len(self.points)
            self.points.append(tuple(co))
        return self.known[key]

    def face(self, corners, part, piece=None):
        piece = len(self.faces) if piece is None else piece
        indices = list(dict.fromkeys(self.point(co, piece) for co in corners))
        if len(indices) >= 3:
            self.faces.append(indices)
            self.parts.append(part)

    def hull(self, low, high, part, closed=True):
        """A box from two quads with matching corners, each counter-clockwise seen from `high`."""
        piece = ("hull", len(self.faces))
        self.face(high, part, piece)
        if closed:
            self.face(low[::-1], part, piece)
        for i in range(4):
            j = (i + 1) % 4
            self.face([low[i], low[j], high[j], high[i]], part, piece)

    def beam(self, start, end, width, height, part, up=(0, 0, 1)):
        """A bar between two points; `up` is the direction its height points to."""
        start, end = Vector(start), Vector(end)
        along = (end - start).normalized()
        side = along.cross(Vector(up)).normalized() * (width / 2)
        rise = side.cross(along).normalized() * (height / 2)
        low = [start - side - rise, end - side - rise, end + side - rise, start + side - rise]
        self.hull(low[::-1], [co + 2 * rise for co in low[::-1]], part)

    def box(self, low, high, part):
        (x0, y0, z0), (x1, y1, z1) = low, high
        flat = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        self.hull([Vector((x, y, z0)) for x, y in flat], [Vector((x, y, z1)) for x, y in flat], part)


class Side:
    """One wall seen from outside: u runs to the right, z up, out toward the viewer."""

    def __init__(self, shell, origin, along, out, length, name):
        self.shell, self.origin = shell, Vector(origin)
        self.along, self.out, self.length, self.name = Vector(along), Vector(out), length, name

    def at(self, u, z, out=0.0):
        return self.origin + self.along * u + self.out * out + Vector((0, 0, z))

    def block(self, u0, u1, z0, z1, out0, out1, part):
        """A box standing on the wall from out0 to out1."""

        def ring(out):
            return [self.at(u0, z0, out), self.at(u1, z0, out), self.at(u1, z1, out), self.at(u0, z1, out)]

        self.shell.hull(ring(out0), ring(out1), part)

    def band(self, z0, z1, out0, out1, part, reach=None):
        """A band along the wall, mitred at the corners: neighbours meet there without sharing any surface.

        With `reach`, only that much of it at either corner."""
        ends = [(-1, self.length, 1)] if reach is None else [(-1, reach, 0), (self.length - reach, self.length, 1)]
        for index, (first, last, closes) in enumerate(ends):

            def ring(out, first=first, last=last, index=index, closes=closes):
                a, b = (-out if index == 0 else first), (last + out if closes else last)
                return [self.at(a, z0, out), self.at(b, z0, out), self.at(b, z1, out), self.at(a, z1, out)]

            self.shell.hull(ring(out0), ring(out1), part)

    def bar(self, a, b, width, thick, part):
        """A straight timber on the wall between two (u, z) points."""
        middle = 0.0
        self.shell.beam(self.at(*a, middle), self.at(*b, middle), width, thick, part, up=self.out)

    def wall(self, z0, z1, openings):
        """The wall with real holes: the grid of cuts at every opening's edges, minus the openings."""
        us = sorted({0.0, self.length, *(o[k] for o in openings for k in ("u0", "u1"))})
        zs = sorted({z0, z1, *(o[k] for o in openings for k in ("z0", "z1"))})
        for a, b in zip(us, us[1:], strict=False):
            for low, high in zip(zs, zs[1:], strict=False):
                u, z = (a + b) / 2, (low + high) / 2
                if any(o["u0"] < u < o["u1"] and o["z0"] < z < o["z1"] for o in openings):
                    continue
                self.shell.face([self.at(a, low), self.at(b, low), self.at(b, high), self.at(a, high)], "walls", "wall")
        for o in openings:
            self.opening(**o)

    def opening(self, u0, u1, z0, z1, kind, shutters=False):
        deep = -0.14
        corners = [(u0, z0), (u1, z0), (u1, z1), (u0, z1)]
        for i in range(4):  # the reveal, from the wall's face back to the pane
            a, b = corners[i], corners[(i + 1) % 4]
            self.shell.face([self.at(*a), self.at(*b), self.at(*b, deep), self.at(*a, deep)], "walls", "wall")
        rim = 0.09
        if kind == "door":
            self.block(u0, u1, z0, z1, deep - 0.04, deep + 0.03, "door")
            middle = (u0 + u1) / 2
            for a, b in ((u0 + 0.12, middle - 0.05), (middle + 0.05, u1 - 0.12)):
                for low, high in ((z0 + 0.15, z0 + 0.85), (z0 + 1.0, z1 - 0.15)):
                    self.block(a, b, low, high, deep + 0.03, deep + 0.05, "door")
            self.block(u1 - 0.17, u1 - 0.11, z0 + 0.95, z0 + 1.01, deep + 0.03, deep + 0.11, "trim")
        else:
            self.shell.face([self.at(*c, deep) for c in corners], "glass")
            middle = (u0 + u1) / 2
            left, right, low_bar = u0 + 0.05, u1 - 0.05, z0 + (z1 - z0) * 0.62
            for a, b, low, high, proud in (  # bars that cross stand out by different amounts
                (u0, left, z0, z1, 0.05),
                (right, u1, z0, z1, 0.05),
                (left, right, z0, z0 + 0.05, 0.05),
                (left, right, z1 - 0.05, z1, 0.05),
                (middle - 0.025, middle + 0.025, z0 + 0.05, z1 - 0.05, 0.045),
                (left, right, low_bar - 0.02, low_bar + 0.02, 0.04),
            ):
                self.block(a, b, low, high, deep, deep + proud, "trim")
            self.block(u0 - rim - 0.05, u1 + rim + 0.05, z0 - 0.08, z0, 0, 0.12, "trim")  # sill
            if shutters:
                wide = (u1 - u0) / 2
                for a in (u0 - rim - wide, u1 + rim):
                    self.block(a, a + wide, z0, z1, 0.02, 0.05, "door")
                    slats = 7
                    for i in range(slats):
                        low = z0 + 0.06 + i * (z1 - z0 - 0.12) / slats
                        self.block(a + 0.05, a + wide - 0.05, low, low + 0.1, 0.05, 0.075, "door")
        for a, b in ((u0 - rim, u0), (u1, u1 + rim)):
            self.block(a, b, z0, z1, 0, 0.04, "trim")
        self.block(u0 - rim, u1 + rim, z1, z1 + 0.13, 0, 0.07, "trim")


def slope(shell, origin, along, inward, base, run, rise, hipped, rng, size):
    """One roof plane of overlapping tiles. Its width shrinks by the run on both ends when the roof is hipped."""
    origin, along, inward = Vector(origin), Vector(along), Vector(inward)
    normal = along.cross((inward + Vector((0, 0, rise / run))).normalized()).normalized()
    length = math.hypot(run, rise)

    def at(u, s, lift):  # s: 0 at the eaves, 1 at the ridge
        return origin + along * u + inward * (run * s) + Vector((0, 0, rise * s)) + normal * lift

    def ends(s):
        cut = run * s if hipped else 0.0
        return cut, base - cut

    # The deck under the tiles, thick enough to show at the eaves.
    (a0, b0), (a1, b1) = ends(0), ends(1)
    deck = [(a0, 0), (b0, 0), (b1, 1), (a1, 1)]
    shell.hull([at(u, s, -0.1) for u, s in deck], [at(u, s, 0) for u, s in deck], "trim")
    rows = max(3, round(length / size[1]))
    for row in range(rows):
        s0, s1 = row / rows, min(1.0, (row + 1.25) / rows)
        low, high = ends(s0), ends(s1)
        columns = math.ceil(base / size[0]) + 1
        for column in range(columns):
            u = (column - (0.5 if row % 2 else 0.0)) * size[0]
            gap = 0.008
            a, b = u + gap, u + size[0] - gap
            bottom = [min(max(v, low[0]), low[1]) for v in (a, b)]
            top = [min(max(v, high[0]), high[1]) for v in (a, b)]
            if bottom[1] - bottom[0] < 0.01:
                continue
            lift = 0.055 + rng.uniform(-0.008, 0.012)
            under = [(bottom[0], s0), (bottom[1], s0), (top[1], s1), (top[0], s1)]
            lower = [at(u, s, 0.0) for u, s in under]
            upper = [at(*under[0], lift), at(*under[1], lift), at(*under[2], 0.02), at(*under[3], 0.02)]
            shell.hull(lower, upper, "roof", closed=False)


def bays(length, count, wide):
    """Centres of evenly spaced windows on a wall."""
    count = min(count, int(length / (wide * 1.35)))
    return [length * (i + 0.5) / count for i in range(count)] if count else []


def build_house(spec, rng):
    shell = Shell()
    width, depth, tall = spec["width"], spec["depth"], spec["floor_height"]
    half_w, half_d = width / 2, depth / 2
    base, top = 0.35, 0.35 + spec["floors"] * tall
    sides = [
        Side(shell, (-half_w, -half_d, 0), (1, 0, 0), (0, -1, 0), width, "front"),
        Side(shell, (half_w, -half_d, 0), (0, 1, 0), (1, 0, 0), depth, "right"),
        Side(shell, (half_w, half_d, 0), (-1, 0, 0), (0, 1, 0), width, "back"),
        Side(shell, (-half_w, half_d, 0), (0, -1, 0), (-1, 0, 0), depth, "left"),
    ]
    count = spec["windows"]
    wide, high = min(1.0, width / max(count, 1) * 0.5), min(1.35, tall * 0.48)
    spacing = width / max(count, 1)
    door_u = None
    for side in sides:
        wanted = count if side.name in ("front", "back") else (round(depth / spacing) if count else 0)
        centers = bays(side.length, wanted, wide)
        door_bay = None
        if side.name == "front":
            middle = len(centers) // 2
            door_bay = rng.choice([middle, max(0, middle - 1)]) if centers else None
            door_u = centers[door_bay] if centers else side.length / 2
        for floor in range(spec["floors"]):
            z0, z1 = base + floor * tall, base + (floor + 1) * tall
            sill = z0 + tall * 0.33
            openings = []
            for index, u in enumerate(centers):
                if floor == 0 and index == door_bay:
                    continue
                openings.append(
                    {"u0": u - wide / 2, "u1": u + wide / 2, "z0": sill, "z1": sill + high, "kind": "window"}
                )
                room = side.length / len(centers) - 2 * wide - 0.25
                openings[-1]["shutters"] = floor == 0 and room > 0
            if side.name == "front" and floor == 0:
                openings.append({"u0": door_u - 0.5, "u1": door_u + 0.5, "z0": z0, "z1": z0 + 2.05, "kind": "door"})
            side.wall(z0, z1, openings)
            if floor:
                side.band(z0 - 0.1, z0 + 0.1, 0, 0.09, "trim")  # the storey beam
            if spec["timber"] and (floor or spec["floors"] == 1):
                timber(side, z0 + 0.1, z1 - 0.1, centers if floor else [], sill, high, wide)
        # Plinth and corner quoins.
        side.band(0, base, -0.05, 0.08, "walls")
        side.band(base - 0.05, base + 0.03, 0, 0.11, "trim")
        side.band(base + 0.03, top - 0.02, 0, 0.055, "trim", reach=0.11)
    front = sides[0]
    for step in range(2):  # the steps up to the door
        reach = 0.75 - step * 0.35
        inset, low = step * 0.1, step * 0.17
        front.block(door_u - 0.85 + inset, door_u + 0.85 - inset, low, low + 0.17, 0.08, reach, "walls")
    canopy(shell, front, door_u, base + 2.32, rng)
    roof(shell, spec, sides, top, rng)
    return shell


def timber(side, z0, z1, centers, sill, high, wide):
    """Half-timbering: rails at sill height, posts between the windows and a brace in the end panels."""
    length = side.length
    edges = [0.0, *[(a + b) / 2 for a, b in zip(centers, centers[1:], strict=False)], length]
    for post in edges[1:-1]:
        side.bar((post, z0), (post, z1), 0.13, 0.07, "trim")
    head = min(z1 - 0.07, sill + high + 0.2)
    spans = [(a, b) for a, b in zip(edges, edges[1:], strict=False)]
    for index, (a, b) in enumerate(spans):
        if centers:
            gap = (b - a - wide) / 2 - 0.12
            if index in (0, len(spans) - 1) and gap > 0.25:
                near, far = (a + 0.11, a + 0.11 + gap) if index == 0 else (b - 0.11, b - 0.11 - gap)
                side.bar((near, head), (far, z0), 0.12, 0.05, "trim")
            if gap > 0.1:
                for u, v in ((a, a + gap + 0.03), (b - gap - 0.03, b)):
                    side.bar((u, head), (v, head), 0.1, 0.06, "trim")


def canopy(shell, front, u, z, rng):
    """A small tiled roof over the door on two brackets."""
    start = front.at(u - 0.85, z, 0.75)
    slope(shell, start, front.along, -front.out, 1.7, 0.75, 0.42, False, rng, (0.17, 0.2))
    for v in (u - 0.7, u + 0.7):
        shell.beam(front.at(v, z - 0.55, 0.03), front.at(v, z - 0.02, 0.6), 0.08, 0.08, "trim", up=front.along)
        shell.beam(front.at(v, z - 0.06, 0.0), front.at(v, z - 0.06, 0.68), 0.09, 0.08, "trim")


def roof(shell, spec, sides, top, rng):
    half_w, half_d = spec["width"] / 2, spec["depth"] / 2
    if spec["roof"] == "flat":
        for side in sides:
            side.wall(top, top + 0.55, [])
            side.band(top - 0.12, top + 0.04, 0, 0.14, "trim")
            side.band(top + 0.55, top + 0.65, -0.24, 0.1, "trim")
            inner = [(0.2, top), (side.length - 0.2, top), (side.length - 0.2, top + 0.56), (0.2, top + 0.56)]
            shell.face([side.at(u, z, -0.2) for u, z in inner[::-1]], "walls")
        corners = [(-half_w, -half_d), (half_w, -half_d), (half_w, half_d), (-half_w, half_d)]
        shell.face([Vector((x, y, top + 0.05)) for x, y in corners], "roof")
        x, y = half_w * 0.45 * rng.choice((-1, 1)), half_d * 0.35
        shell.box((x - 0.6, y - 0.5, top), (x + 0.6, y + 0.5, top + 1.1), "walls")
        shell.box((x - 0.7, y - 0.6, top + 1.1), (x + 0.7, y + 0.6, top + 1.2), "trim")
        return
    slant = math.tan(math.radians(spec["pitch"]))
    over, hipped = 0.5, spec["roof"] == "hip"
    span_x, span_y = half_w + over, half_d + over
    run = min(span_x, span_y) if hipped else span_y
    # The deck meets the wall's top edge, so its eaves hang below it.
    eaves = top - over * slant + 0.1 / math.cos(math.atan(slant))
    rise = run * slant
    ridge = eaves + rise
    area = 4 * span_x * span_y / math.cos(math.atan(slant))
    scale = max(1.0, math.sqrt(area / (0.26 * 0.3) / MAX_TILES))
    size = (0.26 * scale, 0.3 * scale)
    planes = [((-span_x, -span_y), (1, 0), (0, 1), 2 * span_x), ((span_x, span_y), (-1, 0), (0, -1), 2 * span_x)]
    if hipped:
        planes += [((span_x, -span_y), (0, 1), (-1, 0), 2 * span_y), ((-span_x, span_y), (0, -1), (1, 0), 2 * span_y)]
    for origin, along, inward, base in planes:
        slope(shell, (*origin, eaves), (*along, 0), (*inward, 0), base, run, rise, hipped, rng, size)
    lift = 0.07
    if hipped:
        in_x, in_y = span_x - run, span_y - run
        for sx in (-1, 1):
            for sy in (-1, 1):
                corner = (sx * span_x, sy * span_y, eaves + lift)
                caps(shell, corner, (sx * in_x, sy * in_y, ridge + lift))
        if max(in_x, in_y) > 0.05:
            caps(shell, (-in_x, -in_y, ridge + lift), (in_x, in_y, ridge + lift))
    else:
        caps(shell, (-span_x, 0, ridge + lift), (span_x, 0, ridge + lift))
        for sign in (-1, 1):
            gable(shell, sides[1] if sign > 0 else sides[3], top, half_d * slant, spec)
            for y in (-1, 1):  # barge boards
                x = sign * (span_x + 0.02)
                start = Vector((x, y * span_y, eaves - 0.06))
                shell.beam(start, (x, 0, ridge - 0.06), 0.06, 0.3, "trim")
    chimney(shell, spec, eaves, slant, span_y, ridge, rng, hipped)


def caps(shell, start, end):
    """Overlapping ridge tiles along a line."""
    start, end = Vector(start), Vector(end)
    count = max(1, round((end - start).length / 0.42))
    for i in range(count):
        a, b = start.lerp(end, i / count), start.lerp(end, min(1.0, (i + 1.08) / count))
        shell.beam(a + Vector((0, 0, 0.02)), b, 0.24 + 0.012 * (i % 2), 0.09, "roof")  # overlaps show no shared side


def gable(shell, side, top, rise, spec):
    """The triangle under the ridge, with an attic window and its timbers."""
    middle = side.length / 2
    shell.face([side.at(0, top), side.at(side.length, top), side.at(middle, top + rise)], "walls", "wall")
    side.block(0, side.length, top - 0.09, top + 0.09, 0, 0.08, "trim")
    size = min(0.42, rise * 0.17)
    center = top + rise * 0.36
    if size > 0.15:
        ring = (middle - size, middle + size, center - size, center + size)
        side.block(*ring, 0, 0.05, "trim")
        u0, u1, z0, z1 = ring
        for a, b in ((u0 + 0.06, middle - 0.02), (middle + 0.02, u1 - 0.06)):
            shell.face(
                [side.at(a, z0 + 0.06, 0.055), side.at(b, z0 + 0.06, 0.055)]
                + [side.at(b, z1 - 0.06, 0.055), side.at(a, z1 - 0.06, 0.055)],
                "glass",
            )
    if spec["timber"]:
        side.bar((middle, center + size), (middle, top + rise * 0.9), 0.13, 0.07, "trim")
        for sign in (-1, 1):
            foot = middle + sign * side.length * 0.3
            side.bar((foot, top + 0.09), (middle + sign * (size + 0.05), center + size), 0.12, 0.06, "trim")


def chimney(shell, spec, eaves, slant, span_y, ridge, rng, hipped):
    x = rng.choice((-1, 1)) * spec["width"] * (0.12 if hipped else 0.28)
    y = rng.choice((-1, 1)) * min(0.9, spec["depth"] * 0.14)
    foot, high = ridge - (abs(y) + 0.6) * slant - 0.2, ridge + 0.75
    shell.box((x - 0.38, y - 0.3, max(foot, eaves)), (x + 0.38, y + 0.3, high), "walls")
    shell.box((x - 0.46, y - 0.38, high), (x + 0.46, y + 0.38, high + 0.12), "trim")
    for offset in (-0.18, 0.18):
        shell.box((x + offset - 0.1, y - 0.1, high + 0.12), (x + offset + 0.1, y + 0.1, high + 0.42), "roof")


def house(args):
    spec = {
        "floors": whole(args.get("floors", 2), "floors", 1, 6),
        "width": number(args.get("width", 8), "width", 3, 30),
        "depth": number(args.get("depth", 6), "depth", 3, 20),
        "floor_height": number(args.get("floor_height", 2.8), "floor_height", 2.2, 5),
        "pitch": number(args.get("pitch", 42), "pitch", 15, 60),
        "roof": args.get("roof", "gable"),
        "timber": truth(args.get("timber", True), "timber"),
    }
    if spec["roof"] not in ("gable", "hip", "flat"):
        raise ValueError("'roof' must be gable, hip or flat")
    spec["windows"] = whole(args.get("windows", max(1, int(spec["width"] / 2))), "windows", 0, 12)
    if spec["windows"] > spec["width"] / 0.9:
        raise ValueError(f"At most {int(spec['width'] / 0.9)} windows fit on a front {spec['width']:g} m wide")
    seed = whole(args.get("seed", 0), "seed", 0, 2147483647)
    location = numbers(args.get("location", [0.0, 0.0, 0.0]), "location", 3, -1e5, 1e5)
    bindings = args.get("materials")
    if not isinstance(bindings, dict) or set(bindings) - set(SLOTS) or set(SLOTS[:4]) - set(bindings):
        raise ValueError(
            "'materials' must name an existing material for walls, roof, trim and glass (door is optional)"
        )
    slots = {slot: material_of(bindings.get(slot, bindings["trim"]), slot) for slot in SLOTS}
    name, old_object, old_home = claim(args, "House")
    shell = build_house(spec, random.Random(seed))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(co) for co in shell.points], [], shell.faces)
    order = list(dict.fromkeys(slots[slot].name for slot in SLOTS))
    for material in order:
        mesh.materials.append(bpy.data.materials[material])
    mesh.polygons.foreach_set("material_index", [order.index(slots[part].name) for part in shell.parts])
    box_uv(mesh)
    mesh.update()
    obj, home = host(name, mesh, location)
    digest, vertices, faces, _ = outcome(obj)
    settle(name, old_object, old_home, obj, home)
    return {
        "objects": [obj.name],
        "collection": home.name,
        "digest": digest,
        "deterministic": True,
        "vertices": vertices,
        "faces": faces,
        "instances": 0,
        "size": [round(v, 4) for v in obj.dimensions],
        "values": spec,
        "materials": {slot: material.name for slot, material in slots.items()},
        "open_materials": [],
        "seed": seed,
        "nondeterministic": [],
        "notes": [],
    }


def box_uv(mesh):
    """Metres as UV units, projected along each face's main axis, so tiling textures keep one scale."""
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    points = points.reshape(-1, 3)
    layer = mesh.uv_layers.new(name="UVMap")
    values = np.empty((len(mesh.loops), 2), dtype=np.float32)
    for polygon in mesh.polygons:
        axis = max(range(3), key=lambda i: abs(polygon.normal[i]))
        pair = [(1, 2), (0, 2), (0, 1)][axis]
        loops = list(polygon.loop_indices)
        values[loops] = points[list(polygon.vertices)][:, pair]
    layer.data.foreach_set("uv", values.ravel())


def node_generator(args):
    operation = args.get("operation", "inspect")
    if operation not in OPERATIONS:
        raise ValueError(f"'operation' must be one of {', '.join(OPERATIONS)}")
    unknown = sorted(set(args) - KNOWN[operation])
    if unknown:
        raise ValueError(f"{operation} does not take '{unknown[0]}'")
    return {"operation": operation, **{"inspect": inspect, "instantiate": instantiate, "house": house}[operation](args)}


try:
    __result__ = node_generator(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
