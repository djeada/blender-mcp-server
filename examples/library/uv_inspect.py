"""Check a mesh's UV layout: missing maps, coverage, islands, overlaps, flips and distortion. Read-only.

Args:
    object (str): Mesh object to check.
    uv_map (str): UV map to check. Default: the active one
    texture_size (int): Texture width in pixels for texel density, 16 to 16384. Default: 1024
    overlap_policy (str): report (stacked islands are listed as intentional, other overlaps warn),
        error (any overlap is an error) or ignore. Default: report
    resolution (int): Grid used to measure coverage and overlap, 32 to 1024. Default: 256
    max_faces (int): Above this many faces the coverage and overlap checks are skipped and reported
        as not_checked, up to 200000. Default: 50000

Result:
    object, uv_map, uv_maps, status (ok, warning or error), findings (check, severity, message,
    count), and stats: faces, islands, coverage, overlap_fraction, stacked_islands,
    out_of_bounds_faces, zero_area_faces, flipped_faces, area_distortion (p05, p50, p95 of UV share
    over surface share), texel_density (pixels per meter: mean, min_island, max_island),
    not_checked.

Coverage and overlap sample texel centres, so they are approximate at the chosen resolution and
only see the 0-1 tile; faces outside it (UDIMs, tiling) are counted but not rasterized. Two islands
count as stacked when their UV bounds and face counts match and they overlap almost completely:
the usual result of mirrored or repeated parts sharing texture space on purpose. Distortion
compares each face's share of UV area with its share of surface area; 1 is even. Texel density
uses world-space area, so object scale counts.
Read-only. Invalid input returns {"recipe_error": reason}.
"""

import math

import bmesh
import bpy

MAX_FACES = 200000


def integer(params, key, default, low, high):
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} must be an integer from {low} to {high}")
    return value


def polygon_area(points):
    return 0.5 * sum(points[i][0] * points[i - 1][1] - points[i - 1][0] * points[i][1] for i in range(len(points)))


def islands_of(bm, layer):
    parent = list(range(len(bm.faces)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for edge in bm.edges:
        if len(edge.link_faces) != 2:
            continue
        uvs = []
        for face in edge.link_faces:
            for loop in face.loops:
                if loop.edge == edge:
                    uvs.append(
                        {
                            loop.vert.index: loop[layer].uv.copy(),
                            loop.link_loop_next.vert.index: loop.link_loop_next[layer].uv.copy(),
                        }
                    )
        if len(uvs) == 2 and all((uvs[0][key] - uvs[1][key]).length < 1e-6 for key in uvs[0]):
            a, b = find(edge.link_faces[0].index), find(edge.link_faces[1].index)
            if a != b:
                parent[a] = b
    groups = {}
    for face in bm.faces:
        groups.setdefault(find(face.index), []).append(face.index)
    return list(groups.values())


def rasterize(triangles, resolution):
    """Map texel index to the set of islands whose triangles cover its centre."""
    cells = {}
    for island, (a, b, c) in triangles:
        xs, ys = (a[0], b[0], c[0]), (a[1], b[1], c[1])
        x0, x1 = max(0, math.floor(min(xs) * resolution)), min(resolution - 1, math.ceil(max(xs) * resolution))
        y0, y1 = max(0, math.floor(min(ys) * resolution)), min(resolution - 1, math.ceil(max(ys) * resolution))
        area = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
        if abs(area) < 1e-14:
            continue
        for y in range(y0, y1 + 1):
            py = (y + 0.5) / resolution
            for x in range(x0, x1 + 1):
                px = (x + 0.5) / resolution
                w0 = (b[0] - px) * (c[1] - py) - (c[0] - px) * (b[1] - py)
                w1 = (c[0] - px) * (a[1] - py) - (a[0] - px) * (c[1] - py)
                w2 = (a[0] - px) * (b[1] - py) - (b[0] - px) * (a[1] - py)
                if (w0 >= 0 and w1 >= 0 and w2 >= 0) or (w0 <= 0 and w1 <= 0 and w2 <= 0):
                    cells.setdefault(y * resolution + x, {}).setdefault(island, 0)
                    cells[y * resolution + x][island] += 1
    return cells


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * (len(ordered) - 1) + 0.5))]


def inspect(params):
    obj = bpy.data.objects.get(params["object"])
    if obj is None or obj.type != "MESH":
        raise ValueError(f"'{params['object']}' is not a mesh object")
    if obj.mode != "OBJECT":
        raise ValueError(f"'{obj.name}' must be in Object Mode")
    texture_size = integer(params, "texture_size", 1024, 16, 16384)
    resolution = integer(params, "resolution", 256, 32, 1024)
    max_faces = integer(params, "max_faces", 50000, 1, MAX_FACES)
    policy = params.get("overlap_policy", "report")
    if policy not in ("report", "error", "ignore"):
        raise ValueError("overlap_policy must be report, error or ignore")
    mesh = obj.data
    if len(mesh.polygons) > MAX_FACES:
        raise ValueError(f"The mesh has more than {MAX_FACES} faces")
    names = [layer.name for layer in mesh.uv_layers]
    findings, not_checked = [], []

    def add(check, severity, message, count=1):
        findings.append({"check": check, "severity": severity, "message": message, "count": count})

    if not names:
        add("uv_map", "error", "The mesh has no UV map; textures cannot be placed")
        return {
            "object": obj.name,
            "uv_map": None,
            "uv_maps": [],
            "status": "error",
            "findings": findings,
            "stats": None,
        }
    name = params.get("uv_map") or (mesh.uv_layers.active.name if mesh.uv_layers.active else names[0])
    if name not in names:
        raise ValueError(f"'{obj.name}' has no UV map '{name}'; it has {', '.join(names)}")

    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.transform(obj.matrix_world)
        bm.faces.ensure_lookup_table()
        layer = bm.loops.layers.uv[name]
        islands = islands_of(bm, layer)
        island_of = {}
        for number, faces in enumerate(islands):
            for index in faces:
                island_of[index] = number
        uv_area, surface_area, signed, outside, zero = [], [], [], 0, 0
        for face in bm.faces:
            points = [tuple(loop[layer].uv) for loop in face.loops]
            area = polygon_area(points)
            signed.append(area)
            uv_area.append(abs(area))
            surface_area.append(face.calc_area())
            if any(not (-1e-6 <= u <= 1 + 1e-6 and -1e-6 <= v <= 1 + 1e-6) for u, v in points):
                outside += 1
            if abs(area) < 1e-12 and face.calc_area() > 1e-12:
                zero += 1
        flipped = 0
        for faces in islands:
            positive = sum(1 for i in faces if signed[i] > 0)
            negative = sum(1 for i in faces if signed[i] < 0)
            flipped += min(positive, negative)
        total_uv, total_surface = sum(uv_area), sum(surface_area)
        ratios = [
            (uv_area[i] / total_uv) / (surface_area[i] / total_surface)
            for i in range(len(uv_area))
            if total_uv > 0 and surface_area[i] > 1e-12
        ]
        island_density = []
        for faces in islands:
            surface = sum(surface_area[i] for i in faces)
            if surface > 1e-12:
                island_density.append(math.sqrt(sum(uv_area[i] for i in faces) / surface) * texture_size)

        coverage = overlap = None
        stacked = 0
        if policy == "ignore":
            not_checked.append("overlap (overlap_policy is ignore)")
        if len(bm.faces) > max_faces:
            not_checked.append(f"coverage and overlap (more than max_faces={max_faces} faces)")
        else:
            triangles = []
            for loops in bm.calc_loop_triangles():
                triangles.append((island_of[loops[0].face.index], tuple(tuple(loop[layer].uv) for loop in loops)))
            cells = rasterize(triangles, resolution)
            coverage = len(cells) / resolution**2
            shared = {}
            painted = {}
            for owners in cells.values():
                for island in owners:
                    painted[island] = painted.get(island, 0) + 1
                if len(owners) > 1:
                    members = sorted(owners)
                    for i, a in enumerate(members):
                        for b in members[i + 1 :]:
                            shared[(a, b)] = shared.get((a, b), 0) + 1
            overlapped = sum(1 for owners in cells.values() if len(owners) > 1)
            overlap = overlapped / resolution**2
            unintended = 0
            for (a, b), count in shared.items():
                same_size = len(islands[a]) == len(islands[b])
                mostly = count >= 0.8 * min(painted[a], painted[b]) and abs(painted[a] - painted[b]) <= 0.2 * max(
                    painted[a], painted[b]
                )
                if same_size and mostly:
                    stacked += 1
                else:
                    unintended += count
            if policy != "ignore" and overlapped:
                if policy == "error":
                    add("overlap", "error", f"{overlap:.1%} of texels are covered by more than one island", overlapped)
                else:
                    if unintended:
                        add(
                            "overlap",
                            "warning",
                            "Islands overlap in part; baked or painted detail will bleed between them",
                            unintended,
                        )
                    if stacked:
                        add(
                            "stacked",
                            "info",
                            "Islands are stacked exactly, as mirrored or repeated parts often are on purpose",
                            stacked,
                        )
        if outside:
            add(
                "bounds",
                "warning",
                "Faces reach outside the 0-1 tile; fine for tiling or UDIMs, wrong for one texture",
                outside,
            )
        if zero:
            add("zero_area", "error", "Faces have no UV area and will show one stretched texel", zero)
        if flipped:
            add(
                "flipped",
                "warning",
                "Faces are mirrored against the rest of their island, a sign of folded UVs",
                flipped,
            )
        uneven = sum(1 for r in ratios if r < 0.5 or r > 2)
        if uneven:
            add("distortion", "warning", "Faces get under half or over twice their share of texture area", uneven)
        if coverage is not None and coverage < 0.4:
            add(
                "coverage", "info", f"Islands cover {coverage:.0%} of the texture; packing tighter raises texel density"
            )
    finally:
        bm.free()

    status = "ok"
    if any(f["severity"] == "error" for f in findings):
        status = "error"
    elif any(f["severity"] == "warning" for f in findings):
        status = "warning"
    return {
        "object": obj.name,
        "uv_map": name,
        "uv_maps": names,
        "status": status,
        "findings": findings,
        "stats": {
            "faces": len(uv_area),
            "islands": len(islands),
            "coverage": None if coverage is None else round(coverage, 4),
            "overlap_fraction": None if overlap is None else round(overlap, 4),
            "stacked_islands": stacked,
            "out_of_bounds_faces": outside,
            "zero_area_faces": zero,
            "flipped_faces": flipped,
            "area_distortion": {
                key: None if not ratios else round(percentile(ratios, q), 3)
                for key, q in (("p05", 0.05), ("p50", 0.5), ("p95", 0.95))
            },
            "texel_density": {
                "mean": round(math.sqrt(total_uv / total_surface) * texture_size, 2) if total_surface > 0 else None,
                "min_island": round(min(island_density), 2) if island_density else None,
                "max_island": round(max(island_density), 2) if island_density else None,
            },
            "not_checked": not_checked,
        },
    }


try:
    __result__ = inspect(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
