"""Name the meaningful parts of an asset (blade, roof, left hand) and inspect or edit one part at a time.

A region binds an ID to something in the file: a whole object, faces, a vertex group, a material, a bone or a named
landmark. The record is a custom property ("mcp_regions") on the object it belongs to, so it is saved with the .blend,
follows a rename and comes along when the object is appended. Faces are marked in a boolean face attribute
("region:<id>"), never kept as an index list. Face and vertex-group regions also keep a fingerprint of the mesh's
topology: once that differs, the region is stale and every use of it is refused until remap has checked it.

Args:
    operation (str): define, list, resolve, remove, export, import, assign_material, transform or remap. Default: list
    objects (list[str]): Only look at regions on these objects. Default: every object in the file
    regions (list[dict]): define: {id, label, aliases, parent, symmetry, attach_to, binding, select}. binding is {type:
        object|faces|vertex_group|material|bone|landmark, object, name}; name is the group, material, bone or landmark
        (object and faces take none). A faces region needs select, whose conditions must all hold: {indices: [...]},
        {box: [[x,y,z],[x,y,z]]} (face centres, object space), {normal: [x,y,z], angle: degrees}, {material: name},
        {vertex_group: name}
    on_exists (str): define, import: error or replace. Default: error
    names (list[str]): resolve, remove, remap: IDs, labels or aliases (remove and remap take IDs). remap default: all
    select (bool): resolve: also select the matched faces or vertices in the mesh. Default: false
    region (str): assign_material, transform: the region's ID
    material (str): assign_material: an existing material
    move (list[float]), scale (list[float]), inset (float), depth (float): transform, in object space. Scale is about
        the region's centre, 0.1 to 10. inset shrinks the faces and adds a rim; depth pushes them along their normals
    confirm (bool): remap: accept regions whose size or place changed. assign_material: also recolour faces that an
        unrelated region shares. Default: false
    document (dict): import: a blender-mcp-regions/1 document
    path (str): export: write the document to this .json. import: read it from there

Result: operation, regions (one report each) and count, plus:
    a report has id, label, type, object, name, status (ok, stale, invalid, missing), reason, parent, symmetry,
    attach_to, aliases, and for geometry faces, vertices, area, center, size (object space).
    resolve: matches ({query: [ids]}), unresolved, ambiguous ({query: ["object:id"]}), ok.
    export: document (or path, bytes, sha256). import, define: created, replaced. remove: removed.
    assign_material: material, faces. transform: moved_vertices, held_vertices, carried (nested regions that moved
    along), others_unchanged. remap: remapped, invalid, needs_confirmation (each with before, after).

Editing. Only vertices that belong to the region move. A border vertex shared with an unrelated region is held, so
that region keeps its shape; nested regions (by parent) move along. Every vertex outside is compared before and after,
and the edit is undone if one changed. A move is limited to the object's largest dimension.
Topology changes. A stale region is remapped when its attribute or group survived and its area (within 10%) and
centre (within 5% of the object's size) still match; if they do not, confirm is needed; if nothing survived it is
marked invalid and must be defined again. Import applies stored faces only to a mesh with the same fingerprint.
Material and landmark regions are looked up live; object names in a document must exist when it is imported.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import hashlib
import json
import math
import os
import re
import tempfile

import bmesh
import bpy
import numpy as np
from mathutils import Vector

FORMAT = "blender-mcp-regions/1"
PROPERTY = "mcp_regions"
PREFIX = "region:"
OPERATIONS = ("define", "list", "resolve", "remove", "export", "import", "assign_material", "transform", "remap")
KNOWN = {
    "operation",
    "objects",
    "regions",
    "on_exists",
    "names",
    "select",
    "region",
    "material",
    "move",
    "scale",
    "inset",
    "depth",
    "confirm",
    "document",
    "path",
}
TYPES = ("object", "faces", "vertex_group", "material", "bone", "landmark")
GEOMETRY = ("object", "faces", "vertex_group", "material")
PINNED = ("faces", "vertex_group")  # regions whose meaning depends on the mesh's topology
ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,39}\Z")
MAX_REGIONS = 200
MAX_FACES = 2_000_000
MAX_FILE_BYTES = 32_000_000
AREA_DRIFT, CENTER_DRIFT = 0.10, 0.05
LINKS = ("parent", "symmetry", "attach_to")


# --- arguments


def text(value, label, limit=63):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"'{label}' must be text of 1 to {limit} characters")
    return value


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"'{label}' must be a number")
    if not low <= value <= high:
        raise ValueError(f"'{label}' must be {low:g} to {high:g}")
    return float(value)


def vector(value, label, low=-1e6, high=1e6):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"'{label}' must be three numbers")
    return [number(item, label, low, high) for item in value]


def flag(args, key):
    value = args.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"'{key}' must be true or false")
    return value


def names_of(args):
    value = args.get("names")
    if value is None:
        return None
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_REGIONS:
        raise ValueError(f"'names' must list 1 to {MAX_REGIONS} regions")
    return [text(item, "names", 80) for item in value]


# --- the stored records


def stored(obj):
    raw = obj.get(PROPERTY)
    if raw is None:
        return []
    try:
        records = json.loads(raw)
    except (TypeError, ValueError):
        raise ValueError(f"The regions stored on '{obj.name}' are not readable") from None
    if not isinstance(records, list):
        raise ValueError(f"The regions stored on '{obj.name}' are not readable")
    return records


def store(obj, records):
    if records:
        obj[PROPERTY] = json.dumps(records, separators=(",", ":"))
    elif PROPERTY in obj:
        del obj[PROPERTY]


def scope(args):
    wanted = args.get("objects")
    if wanted is None:
        return sorted(bpy.data.objects, key=lambda item: item.name)
    if not isinstance(wanted, list) or not 1 <= len(wanted) <= 500:
        raise ValueError("'objects' must list 1 to 500 object names")
    found = []
    for name in wanted:
        obj = bpy.data.objects.get(name) if isinstance(name, str) else None
        if obj is None:
            raise ValueError(f"No object named '{name}'")
        found.append(obj)
    return found


def every(objects):
    """[(object, record)] for each region in scope. The carrying object is the binding's object, even when renamed."""
    return [(obj, record) for obj in objects for record in stored(obj)]


def one(entries, region_id):
    found = [entry for entry in entries if entry[1]["id"] == region_id]
    if not found:
        raise ValueError(f"No region with ID '{region_id}'")
    if len(found) > 1:
        places = ", ".join(obj.name for obj, _ in found[:5])
        raise ValueError(f"Region '{region_id}' is on several objects ({places}): narrow it with 'objects'")
    return found[0]


# --- geometry


def topology(mesh):
    """Which vertices each face joins, in order. Moving vertices keeps it; adding, removing or reordering does not."""
    loops = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", loops)
    starts = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", starts)
    digest = hashlib.sha256(f"{len(mesh.vertices)}/{len(mesh.edges)}/".encode())
    digest.update(starts.tobytes())
    digest.update(loops.tobytes())
    return digest.hexdigest()[:20]


def coordinates(mesh):
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    return points.reshape(-1, 3)


def attribute_mask(mesh, region_id):
    attribute = mesh.attributes.get(PREFIX + region_id)
    if attribute is None or attribute.domain != "FACE" or attribute.data_type != "BOOLEAN":
        return None
    mask = np.zeros(len(mesh.polygons), dtype=bool)
    attribute.data.foreach_get("value", mask)
    return mask


def write_mask(mesh, region_id, mask):
    old = mesh.attributes.get(PREFIX + region_id)
    if old is not None:
        mesh.attributes.remove(old)
    mesh.attributes.new(PREFIX + region_id, "BOOLEAN", "FACE").data.foreach_set("value", mask)


def group_vertices(obj, name):
    group = obj.vertex_groups.get(name)
    if group is None:
        return None
    index = group.index
    return np.fromiter(
        (any(g.group == index and g.weight >= 0.5 for g in v.groups) for v in obj.data.vertices),
        dtype=bool,
        count=len(obj.data.vertices),
    )


def faces_within(mesh, vertices):
    mask = np.zeros(len(mesh.polygons), dtype=bool)
    for polygon in mesh.polygons:
        mask[polygon.index] = all(vertices[i] for i in polygon.vertices)
    return mask


def material_faces(obj, name):
    slots = [i for i, slot in enumerate(obj.material_slots) if slot.material and slot.material.name == name]
    if not slots:
        return None
    indices = np.empty(len(obj.data.polygons), dtype=np.int32)
    obj.data.polygons.foreach_get("material_index", indices)
    return np.isin(indices, slots)


def parts(obj, record):
    """(faces, vertices) masks of a geometric region, or None when what it binds to is gone."""
    kind, mesh = record["type"], obj.data
    vertices = None
    if kind == "object":
        faces = np.ones(len(mesh.polygons), dtype=bool)
        vertices = np.ones(len(mesh.vertices), dtype=bool)
    elif kind == "faces":
        faces = attribute_mask(mesh, record["id"])
    elif kind == "vertex_group":
        vertices = group_vertices(obj, record["name"])
        faces = None if vertices is None else faces_within(mesh, vertices)
    else:
        faces = material_faces(obj, record["name"])
    if faces is None:
        return None
    if vertices is None:
        vertices = np.zeros(len(mesh.vertices), dtype=bool)
        for index in np.flatnonzero(faces):
            vertices[list(mesh.polygons[int(index)].vertices)] = True
    return faces, vertices


def measure(obj, record):
    found = parts(obj, record)
    if found is None:
        return None
    faces, vertices = found
    if not vertices.any():
        return None
    points = coordinates(obj.data)[vertices]
    low, high = points.min(axis=0), points.max(axis=0)
    area = sum(obj.data.polygons[int(i)].area for i in np.flatnonzero(faces))
    return {
        "faces": int(faces.sum()),
        "vertices": int(vertices.sum()),
        "area": round(float(area), 6),
        "center": [round(float(v), 5) for v in (low + high) / 2],
        "size": [round(float(v), 5) for v in high - low],
    }


def pin(obj, record):
    """Remember the topology and the measurements a later remap compares with."""
    if record["type"] in PINNED:
        record["topology"] = topology(obj.data)
        record["measured"] = measure(obj, record)
        record.pop("invalid", None)


def state(obj, record, fingerprints):
    """(status, reason) of one region; a changed topology is never treated as usable."""
    kind = record["type"]
    if record.get("invalid"):
        return "invalid", record["invalid"]
    if kind == "bone":
        ok = obj.type == "ARMATURE" and record["name"] in obj.data.bones
        return ("ok", None) if ok else ("missing", f"no bone '{record['name']}'")
    if kind == "landmark":
        ok = record["name"] in (obj.get("humanoid_landmarks") or {})
        return ("ok", None) if ok else ("missing", f"no landmark '{record['name']}'")
    if kind == "object":
        return "ok", None
    if obj.type != "MESH":
        return "missing", "the object is not a mesh any more"
    if kind in PINNED:
        if obj.data.name not in fingerprints:
            fingerprints[obj.data.name] = topology(obj.data)
        gone = (
            obj.data.attributes.get(PREFIX + record["id"]) is None
            if kind == "faces"
            else obj.vertex_groups.get(record["name"]) is None
        )
        if fingerprints[obj.data.name] != record.get("topology"):
            return "stale", "the topology changed; run remap" + (" (its marking is gone)" if gone else "")
        if gone:
            return "invalid", "its marking on the mesh is gone; define it again"
    elif material_faces(obj, record["name"]) is None:
        return "missing", f"no material slot holds '{record['name']}'"
    return "ok", None


def report(obj, record, fingerprints):
    status, reason = state(obj, record, fingerprints)
    result = {"id": record["id"], "label": record["label"], "type": record["type"], "object": obj.name}
    result["status"] = status
    if record.get("name"):
        result["name"] = record["name"]
    if reason:
        result["reason"] = reason
    for key in (*LINKS, "aliases"):
        if record.get(key):
            result[key] = record[key]
    if status != "ok":
        return result
    if record["type"] in GEOMETRY and obj.type == "MESH":
        result.update(measure(obj, record) or {"faces": 0, "vertices": 0})
    elif record["type"] == "bone":
        bone = obj.data.bones[record["name"]]
        result["center"] = [round(v, 5) for v in (bone.head_local + bone.tail_local) / 2]
    elif record["type"] == "landmark":
        result["center"] = [round(float(v), 5) for v in obj["humanoid_landmarks"][record["name"]]]
    return result


# --- define


def pick(obj, select, region_id):
    """The faces a selection describes. Conditions are combined with 'and'."""
    known = {"indices", "box", "normal", "angle", "material", "vertex_group"}
    if not isinstance(select, dict) or not set(select) - {"angle"} or set(select) - known:
        raise ValueError(f"Region '{region_id}' needs 'select' with indices, box, normal, material or vertex_group")
    mesh = obj.data
    count = len(mesh.polygons)
    mask = np.ones(count, dtype=bool)
    if "indices" in select:
        indices = select["indices"]
        if not isinstance(indices, list) or any(
            isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < count for i in indices
        ):
            raise ValueError(f"Region '{region_id}': indices must be faces of '{obj.name}', 0 to {count - 1}")
        chosen = np.zeros(count, dtype=bool)
        chosen[indices] = True
        mask &= chosen
    if "box" in select:
        box = select["box"]
        if not isinstance(box, list) or len(box) != 2:
            raise ValueError(f"Region '{region_id}': box is [[x, y, z], [x, y, z]]")
        ends = np.array([vector(corner, "box") for corner in box])
        centers = np.empty(count * 3, dtype=np.float32)
        mesh.polygons.foreach_get("center", centers)
        centers = centers.reshape(-1, 3)
        mask &= ((centers >= ends.min(axis=0) - 1e-5) & (centers <= ends.max(axis=0) + 1e-5)).all(axis=1)
    if "normal" in select:
        direction = Vector(vector(select["normal"], "normal"))
        if direction.length < 1e-6:
            raise ValueError(f"Region '{region_id}': normal must have a direction")
        limit = math.cos(math.radians(number(select.get("angle", 30), "angle", 0, 180)))
        normals = np.empty(count * 3, dtype=np.float32)
        mesh.polygons.foreach_get("normal", normals)
        mask &= normals.reshape(-1, 3) @ np.array(direction.normalized()) >= limit - 1e-6
    if "material" in select:
        found = material_faces(obj, text(select["material"], "material"))
        if found is None:
            raise ValueError(f"Region '{region_id}': '{obj.name}' has no material '{select['material']}'")
        mask &= found
    if "vertex_group" in select:
        inside = group_vertices(obj, text(select["vertex_group"], "vertex_group"))
        if inside is None:
            raise ValueError(f"Region '{region_id}': '{obj.name}' has no vertex group '{select['vertex_group']}'")
        mask &= faces_within(mesh, inside)
    if not mask.any():
        raise ValueError(f"Region '{region_id}' selects no faces")
    return mask


def read_region(item):
    allowed = {"id", "label", "aliases", *LINKS, "binding", "select"}
    if not isinstance(item, dict) or set(item) - allowed or "id" not in item or "binding" not in item:
        raise ValueError(f"Each region takes {', '.join(sorted(allowed))}; id and binding are required")
    region_id = item["id"]
    if not isinstance(region_id, str) or not ID.match(region_id):
        raise ValueError("A region 'id' is 1 to 40 lowercase letters, digits, '.', '_' or '-'")
    binding = item["binding"]
    if not isinstance(binding, dict) or set(binding) - {"type", "object", "name"} or binding.get("type") not in TYPES:
        raise ValueError(f"Region '{region_id}': binding is {{type, object, name}}, type one of {', '.join(TYPES)}")
    kind = binding["type"]
    obj = bpy.data.objects.get(binding["object"]) if isinstance(binding.get("object"), str) else None
    if obj is None:
        raise ValueError(f"Region '{region_id}': no object named '{binding.get('object')}'")
    if kind == "bone" and obj.type != "ARMATURE":
        raise ValueError(f"Region '{region_id}': a bone needs an armature object")
    if kind in ("faces", "vertex_group", "material"):
        if obj.type != "MESH":
            raise ValueError(f"Region '{region_id}': '{obj.name}' is not a mesh")
        if len(obj.data.polygons) > MAX_FACES:
            raise ValueError(f"'{obj.name}' has more than {MAX_FACES} faces")
        if obj.mode == "EDIT":
            raise ValueError(f"'{obj.name}' is in Edit Mode; leave it first")
    record = {"id": region_id, "label": text(item.get("label", region_id), "label", 80), "type": kind}
    if kind in ("object", "faces"):
        if binding.get("name") not in (None, ""):
            raise ValueError(f"Region '{region_id}': a binding of type {kind} takes no name")
    else:
        record["name"] = text(binding.get("name"), "binding.name")
    aliases = item.get("aliases") or []
    if not isinstance(aliases, list) or len(aliases) > 16:
        raise ValueError(f"Region '{region_id}': aliases is a list of at most 16 names")
    record["aliases"] = [text(alias, "aliases", 80) for alias in aliases]
    for key in LINKS:
        if item.get(key) is not None:
            record[key] = text(item[key], key, 40)
    return obj, record


def check_links(records):
    """Parents form a tree, symmetry goes both ways and every link names a region. Completes one-sided symmetry."""
    by_id = {}
    for record in records:
        by_id.setdefault(record["id"], record)
    for record in records:
        for key in LINKS:
            other = record.get(key)
            if other is None:
                continue
            if other == record["id"] or other not in by_id:
                raise ValueError(f"Region '{record['id']}': {key} names '{other}', which is not another region")
        seen, step = {record["id"]}, record
        while step.get("parent"):
            if step["parent"] in seen:
                raise ValueError(f"Region '{record['id']}' is inside itself through its parents")
            seen.add(step["parent"])
            step = by_id[step["parent"]]
    for record in records:
        if record.get("symmetry"):
            twin = by_id[record["symmetry"]]
            if twin.setdefault("symmetry", record["id"]) != record["id"]:
                raise ValueError(f"Region '{twin['id']}' is already the mirror of '{twin['symmetry']}'")


def commit(entries, masks, policy):
    """Check new (object, record) pairs with what is stored, then write them all."""
    if policy not in ("error", "replace"):
        raise ValueError("'on_exists' must be error or replace")
    fresh = [record["id"] for _, record in entries]
    if len(set(fresh)) != len(fresh):
        raise ValueError("Two regions have the same ID")
    present = every(sorted(bpy.data.objects, key=lambda item: item.name))
    replaced = sorted({record["id"] for _, record in present if record["id"] in fresh})
    if replaced and policy == "error":
        raise ValueError(f"Region '{replaced[0]}' exists: set on_exists to replace, or remove it")
    kept = [(obj, record) for obj, record in present if record["id"] not in fresh]
    if len(kept) + len(entries) > MAX_REGIONS:
        raise ValueError(f"A file holds at most {MAX_REGIONS} regions")
    check_links([record for _, record in [*kept, *entries]])
    fingerprints = {}
    for obj, record in entries:
        if record["type"] in ("vertex_group", "material", "bone", "landmark") and not record.get("invalid"):
            status, reason = state(
                obj, {**record, "topology": topology(obj.data)} if obj.type == "MESH" else record, {}
            )
            if status != "ok":
                raise ValueError(f"Region '{record['id']}': {reason} on '{obj.name}'")
    # everything is checked; from here on nothing can be refused
    for obj, record in present:
        if record["id"] in fresh and record["type"] == "faces" and obj.type == "MESH":
            old = obj.data.attributes.get(PREFIX + record["id"])
            if old is not None:
                obj.data.attributes.remove(old)
    for obj, record in entries:
        if record["type"] == "faces" and masks.get(record["id"]) is not None:
            write_mask(obj.data, record["id"], masks[record["id"]])
        if not record.get("invalid"):
            pin(obj, record)
    grouped = {}
    for obj, record in [*kept, *entries]:
        grouped.setdefault(obj.name, []).append(record)
    for obj in {o.name: o for o, _ in [*present, *entries]}.values():
        store(obj, grouped.get(obj.name, []))
    created = [region_id for region_id in fresh if region_id not in replaced]
    return {
        "regions": [report(obj, record, fingerprints) for obj, record in entries],
        "count": len(entries),
        "created": created,
        "replaced": replaced,
    }


def define(args):
    items = args.get("regions")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_REGIONS:
        raise ValueError(f"'regions' must list 1 to {MAX_REGIONS} regions")
    entries, masks = [], {}
    for item in items:
        obj, record = read_region(item)
        if record["type"] == "faces":
            masks[record["id"]] = pick(obj, item.get("select"), record["id"])
        elif item.get("select") is not None:
            raise ValueError(f"Region '{record['id']}': only a faces binding takes 'select'")
        entries.append((obj, record))
    return commit(entries, masks, args.get("on_exists", "error"))


# --- list, resolve, remove


def listing(args):
    fingerprints = {}
    found = [report(obj, record, fingerprints) for obj, record in every(scope(args))]
    return {"regions": found, "count": len(found)}


def resolve(args):
    queries = names_of(args)
    if not queries:
        raise ValueError("'names' is required to resolve")
    mark = flag(args, "select")
    entries, fingerprints = every(scope(args)), {}
    matches, unresolved, ambiguous, chosen = {}, [], {}, {}
    for query in queries:
        wanted = query.strip().casefold()
        # an ID wins over a label, and a label over an alias, so adding an alias never redirects an ID
        found = (
            [e for e in entries if e[1]["id"] == wanted]
            or [e for e in entries if e[1]["label"].casefold() == wanted]
            or [e for e in entries if wanted in (alias.casefold() for alias in e[1]["aliases"])]
        )
        if not found:
            unresolved.append(query)
            continue
        if len(found) > 1:
            ambiguous[query] = [f"{obj.name}:{record['id']}" for obj, record in found]
            continue
        matches[query] = [found[0][1]["id"]]
        chosen[(found[0][0].name, found[0][1]["id"])] = found[0]
    reports = [report(obj, record, fingerprints) for obj, record in chosen.values()]
    ok = not unresolved and not ambiguous and all(item["status"] == "ok" for item in reports)
    if mark:
        if not ok:
            raise ValueError("Nothing was selected: a name is unresolved, ambiguous or not usable; resolve it first")
        select(chosen.values())
    return {
        "regions": reports,
        "count": len(reports),
        "matches": matches,
        "unresolved": unresolved,
        "ambiguous": ambiguous,
        "ok": ok,
    }


def select(entries):
    masks = {}
    for obj, record in entries:
        if record["type"] in GEOMETRY and obj.type == "MESH" and obj.mode != "EDIT":
            faces, vertices = parts(obj, record)
            old = masks.get(obj.name)
            masks[obj.name] = (faces, vertices) if old is None else (old[0] | faces, old[1] | vertices)
    for name, (faces, vertices) in masks.items():
        mesh = bpy.data.objects[name].data
        mesh.vertices.foreach_set("select", vertices)
        ends = np.empty(len(mesh.edges) * 2, dtype=np.int32)
        mesh.edges.foreach_get("vertices", ends)
        mesh.edges.foreach_set("select", vertices[ends.reshape(-1, 2)].all(axis=1))
        mesh.polygons.foreach_set("select", faces)
        mesh.update()


def remove(args):
    wanted = names_of(args)
    if not wanted:
        raise ValueError("'names' is required to remove")
    objects = scope(args)
    entries = every(objects)
    going = {(obj.name, record["id"]) for name in wanted for obj, record in [one(entries, name)]}
    everywhere = every(bpy.data.objects)
    left = [(obj, record) for obj, record in everywhere if (obj.name, record["id"]) not in going]
    still = {record["id"] for _, record in left}
    for _, record in left:
        for key in ("parent", "attach_to"):
            if record.get(key) and record[key] not in still:
                raise ValueError(f"Region '{record['id']}' names '{record[key]}' as its {key}; change or remove it too")
    for _, record in left:
        if record.get("symmetry") and record["symmetry"] not in still:
            record.pop("symmetry")
    for obj in {o.name: o for o, _ in everywhere}.values():
        for name, region_id in going:
            if name == obj.name and obj.type == "MESH" and (old := obj.data.attributes.get(PREFIX + region_id)):
                obj.data.attributes.remove(old)
        store(obj, [record for other, record in left if other == obj])
    return {"regions": [], "count": 0, "removed": sorted(region_id for _, region_id in going)}


# --- export and import


def ranges(mask):
    """'0-5,9' for the faces a mask marks: compact, and only ever used with the fingerprint beside it."""
    found, indices = [], np.flatnonzero(mask)
    if not len(indices):
        return ""
    for run in np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1):
        found.append(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}")
    return ",".join(found)


def from_ranges(value, count, region_id):
    mask = np.zeros(count, dtype=bool)
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,9}(-\d{1,9})?(,\d{1,9}(-\d{1,9})?)*", value):
        raise ValueError(f"Region '{region_id}': its stored faces are malformed")
    for item in value.split(","):
        first, _, last = item.partition("-")
        low, high = int(first), int(last or first)
        if not low <= high < count:
            raise ValueError(f"Region '{region_id}': its stored faces are not in this mesh")
        mask[low : high + 1] = True
    return mask


def json_path(value):
    if not isinstance(value, str) or not os.path.isabs(value) or not value.lower().endswith(".json"):
        raise ValueError("'path' must be an absolute .json file path")
    return mcp_output_path(value, create_dirs=False) if "mcp_output_path" in globals() else os.path.normpath(value)


def export(args):
    path = json_path(args["path"]) if args.get("path") is not None else None
    items, reports, fingerprints = [], [], {}
    for obj, record in every(scope(args)):
        status = report(obj, record, fingerprints)
        reports.append(status)
        item = {key: record.get(key) for key in ("id", "label", "aliases", *LINKS)}
        item["binding"] = {"type": record["type"], "object": obj.name, "name": record.get("name")}
        item["status"] = status["status"]
        if record["type"] in PINNED:
            item["topology"] = record.get("topology")
            item["measured"] = record.get("measured")
        if record["type"] == "faces" and status["status"] == "ok":
            item["faces"] = ranges(attribute_mask(obj.data, record["id"]))
        items.append(item)
    document = {"format": FORMAT, "blender": bpy.app.version_string, "regions": items}
    result = {"regions": reports, "count": len(items)}
    if path is None:
        return {**result, "document": document}
    data = (json.dumps(document, indent=1) + "\n").encode("utf-8")
    if "mcp_output_path" in globals():
        path = mcp_output_path(path, (".json",))
    descriptor, temporary = tempfile.mkstemp(prefix=".regions-", suffix=".part", dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {**result, "path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def importing(args):
    if (args.get("path") is None) == (args.get("document") is None):
        raise ValueError("Import takes either 'path' or 'document'")
    document = args.get("document")
    if document is None:
        path = json_path(args["path"])
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_FILE_BYTES:
            raise ValueError("No such file, or it is over 32 MB")
        try:
            with open(path, encoding="utf-8") as handle:
                document = json.load(handle)
        except (OSError, ValueError):
            raise ValueError("The file is not readable JSON") from None
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise ValueError(f"Not a {FORMAT} document")
    items = document.get("regions")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_REGIONS:
        raise ValueError(f"The document must hold 1 to {MAX_REGIONS} regions")
    entries, masks = [], {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("The document's regions are malformed")
        extra = ("status", "topology", "measured", "faces")
        obj, record = read_region({key: value for key, value in item.items() if key not in extra})
        if record["type"] in PINNED and item.get("topology") != topology(obj.data):
            # The stored faces belong to another mesh. Keep the name, but never apply its indices here.
            record["topology"] = item.get("topology")
            record["measured"] = item.get("measured") if isinstance(item.get("measured"), dict) else None
            record["invalid"] = "the mesh is not the one this document was made from; define it again"
        elif record["type"] == "faces":
            if item.get("faces"):
                masks[record["id"]] = from_ranges(item["faces"], len(obj.data.polygons), record["id"])
            else:
                record["invalid"] = "the document has no usable faces for it; define it again"
        entries.append((obj, record))
    return commit(entries, masks, args.get("on_exists", "error"))


# --- edits


def family(records, region_id):
    """(ancestors, descendants) of a region by parent links."""
    parent = {record["id"]: record.get("parent") for record in records}

    def above(name):
        found = []
        while parent.get(name) and parent[name] not in found:
            name = parent[name]
            found.append(name)
        return found

    return set(above(region_id)), {name for name in parent if region_id in above(name)}


def editable(args):
    region_id = text(args.get("region"), "region", 40)
    entries = every(scope(args))
    obj, record = one(entries, region_id)
    if record["type"] not in GEOMETRY or obj.type != "MESH":
        raise ValueError(f"Region '{region_id}' is a {record['type']}; only mesh regions can be edited")
    if obj.mode == "EDIT":
        raise ValueError(f"'{obj.name}' is in Edit Mode; leave it first")
    if obj.data.users > 1:
        raise ValueError(f"'{obj.name}' shares its mesh with other objects; make it single-user first")
    records = stored(obj)
    record = next(item for item in records if item["id"] == region_id)
    status, reason = state(obj, record, {})
    if status != "ok":
        raise ValueError(f"Region '{region_id}' is {status}: {reason}")
    above, below = family([item for _, item in every(bpy.data.objects)], region_id)
    others = []
    for item in records:
        # A stale region can be neither protected nor carried along, so nothing is edited until it is settled.
        status, _ = state(obj, item, {})
        if status in ("stale", "invalid"):
            raise ValueError(f"Region '{item['id']}' on the same object is {status}; remap, define or remove it first")
        if item["id"] in {region_id} | above | below or item["type"] not in GEOMETRY or item["type"] == "object":
            continue
        if status == "ok":
            others.append(item)
    return obj, records, record, others, above, below


def assign_material(args):
    obj, records, record, others, _, _ = editable(args)
    material = bpy.data.materials.get(text(args.get("material"), "material"))
    if material is None:
        raise ValueError(f"No material named '{args['material']}'")
    faces = parts(obj, record)[0]
    slot_names = [slot.material.name if slot.material else None for slot in obj.material_slots]
    if record["type"] == "material":
        if material.name == record["name"]:
            return finish(obj, record, {"material": material.name, "faces": int(faces.sum())})
        if material.name in slot_names:
            raise ValueError(
                f"'{material.name}' is already on '{obj.name}', so the region would merge with other faces"
            )
        shared = []
    else:
        shared = [item["id"] for item in others if (parts(obj, item)[0] & faces).any()]
        # A material region would lose faces to the new material.
        if shared and not flag(args, "confirm"):
            raise ValueError(f"Faces of '{record['id']}' also belong to {', '.join(shared[:5])}; pass confirm to go on")
    if material.name in slot_names:
        slot = slot_names.index(material.name)
    else:
        obj.data.materials.append(material)
        slot = len(obj.material_slots) - 1
    indices = np.empty(len(obj.data.polygons), dtype=np.int32)
    obj.data.polygons.foreach_get("material_index", indices)
    indices[faces] = slot
    obj.data.polygons.foreach_set("material_index", indices)
    obj.data.update()
    if record["type"] == "material":
        record["name"] = material.name
        store(obj, records)
    result = {"material": material.name, "faces": int(faces.sum())}
    if shared:
        result["shared_with"] = shared
    return finish(obj, record, result)


def finish(obj, record, extra):
    return {"regions": [report(obj, record, {})], "count": 1, **extra}


def transform(args):
    obj, records, record, others, above, below = editable(args)
    mesh = obj.data
    move = vector(args.get("move", [0.0, 0.0, 0.0]), "move")
    scale = vector(args.get("scale", [1.0, 1.0, 1.0]), "scale", 0.1, 10)
    inset = number(args.get("inset", 0), "inset", 0, 1e6)
    depth = number(args.get("depth", 0), "depth", -1e6, 1e6)
    faces, vertices = parts(obj, record)
    if not vertices.any():
        raise ValueError(f"Region '{record['id']}' has no geometry")
    before = coordinates(mesh)
    extent = float((before.max(axis=0) - before.min(axis=0)).max())
    if math.sqrt(sum(v * v for v in move)) > extent or abs(depth) > extent:
        raise ValueError(f"A move or depth is limited to the object's largest dimension, {extent:g}")
    if not any(move) and scale == [1.0, 1.0, 1.0] and not inset and not depth:
        raise ValueError("Give move, scale, inset or depth")
    if depth and not inset:
        raise ValueError("'depth' needs an 'inset': the rim it adds joins the moved faces to the rest")
    if mesh.shape_keys:
        raise ValueError("The mesh has shape keys; edit its basis yourself")
    if inset and record["type"] != "faces":
        raise ValueError("Only a faces region can be inset")
    if inset:
        area = sum(mesh.polygons[int(i)].area for i in np.flatnonzero(faces))
        if not faces.any() or inset > math.sqrt(area) / 2:
            raise ValueError(f"'inset' must be under half the region's width, about {math.sqrt(area) / 2:.4g}")

    held = np.zeros(len(before), dtype=bool)
    for item in others:
        held |= parts(obj, item)[1]
    held &= vertices
    moving = vertices & ~held
    if (any(move) or scale != [1.0, 1.0, 1.0]) and not moving.any():
        raise ValueError(f"Every vertex of '{record['id']}' is shared with another region")
    inside = before[vertices]
    center = (inside.min(axis=0) + inside.max(axis=0)) / 2
    after = before.copy()
    after[moving] = (before[moving] - center) * np.array(scale, dtype=np.float32) + center + np.array(move, np.float32)
    backup = mesh.copy() if inset else None
    try:
        mesh.vertices.foreach_set("co", after.ravel())
        if inset:
            rim(mesh, record, above, inset, depth)
        mesh.update()
        now = coordinates(mesh)
        # Vertices an inset adds come last; the ones that were there keep their places.
        if not np.array_equal(now[: len(before)][~moving], before[~moving]):
            raise RuntimeError("a vertex outside the region moved")
    except Exception as error:
        if backup is not None:
            restore(mesh, backup)
        else:
            mesh.vertices.foreach_set("co", before.ravel())
            mesh.update()
        raise ValueError(f"The edit was undone: {error}") from None
    finally:
        if backup is not None:
            bpy.data.meshes.remove(backup)
    for item in records:
        # Known edits only: an inset adds faces inside this region, and the neighbours kept theirs.
        if item["type"] in PINNED and not item.get("invalid"):
            pin(obj, item)
    store(obj, records)
    return finish(
        obj,
        record,
        {
            "moved_vertices": int(moving.sum()),
            "held_vertices": int(held.sum()),
            "carried": sorted(name for name in below if name in {item["id"] for item in records}),
            "others_unchanged": True,
            "added_faces": len(mesh.polygons) - len(faces),
        },
    )


def restore(mesh, backup):
    bm = bmesh.new()
    try:
        bm.from_mesh(backup)
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()


def rim(mesh, record, above, inset, depth):
    """Inset the region's faces as one patch. The new rim belongs to the region and what contains it, nothing else."""
    marked = {item.name for item in mesh.attributes if item.name.startswith(PREFIX)}
    owners = {PREFIX + name for name in {record["id"]} | above} & marked
    chosen = attribute_mask(mesh, record["id"])
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.faces.ensure_lookup_table()
        patch = [bm.faces[int(i)] for i in np.flatnonzero(chosen)]
        made = bmesh.ops.inset_region(
            bm, faces=patch, thickness=inset, depth=depth, use_even_offset=True, use_boundary=True
        )["faces"]
        if not made:
            raise ValueError("Blender could not inset these faces")
        bm.faces.index_update()
        added = [face.index for face in made]
        bm.to_mesh(mesh)
    finally:
        bm.free()
    # Written on the mesh: Blender 3.6 does not offer boolean face layers in bmesh.
    for name in marked:
        values = mesh.attributes[name].data
        for index in added:
            values[index].value = name in owners


# --- remap


def remap(args):
    wanted = names_of(args)
    confirm = flag(args, "confirm")
    objects = scope(args)
    entries = every(objects)
    chosen = {(obj.name, record["id"]) for obj, record in entries}
    if wanted:
        chosen = {(obj.name, record["id"]) for name in wanted for obj, record in [one(entries, name)]}
    remapped, invalid, doubtful, reports, unchanged, fingerprints = [], [], [], [], [], {}
    for obj in {o.name: o for o, _ in entries}.values():
        records, touched = stored(obj), False
        extent = 0.0
        if obj.type == "MESH" and len(obj.data.vertices):
            points = coordinates(obj.data)
            extent = float((points.max(axis=0) - points.min(axis=0)).max())
        for record in records:
            if (obj.name, record["id"]) not in chosen:
                continue
            if record["type"] not in PINNED or obj.type != "MESH":
                continue
            if state(obj, record, {})[0] == "ok":
                unchanged.append(record["id"])
                continue
            if record.get("invalid"):
                invalid.append({"id": record["id"], "reason": record["invalid"]})
                continue
            now, was = measure(obj, record), record.get("measured")
            if now is None or not now["faces"]:
                record["invalid"] = "its marking did not survive the topology change; define it again"
                invalid.append({"id": record["id"], "reason": record["invalid"]})
                touched = True
                continue
            drift = was is None or (
                abs(now["area"] - was["area"]) > AREA_DRIFT * max(was["area"], 1e-9)
                or math.dist(now["center"], was["center"]) > CENTER_DRIFT * max(extent, 1e-9)
            )
            if drift and not confirm:
                doubtful.append({"id": record["id"], "before": was, "after": now})
                continue
            pin(obj, record)
            remapped.append({"id": record["id"], "before": was, "after": now})
            touched = True
        if touched:
            store(obj, records)
        reports += [report(obj, r, fingerprints) for r in records if (obj.name, r["id"]) in chosen]
    return {
        "regions": reports,
        "count": len(reports),
        "remapped": remapped,
        "unchanged": unchanged,
        "invalid": invalid,
        "needs_confirmation": doubtful,
        "ok": not invalid and not doubtful,
    }


def semantic_regions(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    operation = args.get("operation", "list")
    if operation not in OPERATIONS:
        raise ValueError(f"'operation' must be one of {', '.join(OPERATIONS)}")
    handlers = {
        "define": define,
        "list": listing,
        "resolve": resolve,
        "remove": remove,
        "export": export,
        "import": importing,
        "assign_material": assign_material,
        "transform": transform,
        "remap": remap,
    }
    return {"operation": operation, **handlers[operation](args)}


try:
    __result__ = semantic_regions(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
