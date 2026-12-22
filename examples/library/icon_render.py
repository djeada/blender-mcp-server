# mcp:include _shared/sprite_io.py
"""Render inventory icons and portraits from 3D objects: fixed framing, lighting and palette, several sizes.

Args:
    objects (list[str]): Each entry (object with its children, or collection) becomes one icon, 1 to 64. Required
    output_dir (str): Folder for the pictures and icons.json. Required
    kind (str): icon (the whole subject) or portrait (head and shoulders). Default: icon
    name (str): Prefix of the file names. Default: none
    sizes (list[int]): Square sizes in pixels, 16 to 1024, up to 6. Default: [128]
    margin (float): Free border as a share of the side, 0 to 0.4. Default: 0.08
    framing (str): fit (each icon fills the picture) or shared (one scale, so sizes compare). Default: fit
    azimuth, elevation, roll (float): View in degrees. Azimuth 0 sees the front (-Y). Roll tilts long items, such as a
        sword at 45. Default: 30, 20, 0 for icons and 20, 5, 0 for portraits
    bone (str): Portrait: the head bone. Default: a bone named head; without one, the top quarter of the subject
    lighting (str): studio, dramatic or flat; the lights are fixed to the view. Default: studio
    background (str): transparent, rarity (a glow in the rarity colour) or "#rrggbb". Default: transparent
    rarity (str): common, uncommon, rare, epic or legendary; colours the background glow and frame
    frame (bool): Draw a border in the rarity colour (grey without one). Default: false
    palette (dict): {size: 2 to 256} for one palette found across all icons, or {colors: ["#rrggbb", ...]}
    samples (int): Cycles samples, 1 to 1024. Default: 48
    on_exists (str): error or replace. Default: error

Result:
    output_dir, manifest, icons (object, file, size, bbox, clipped, sha256, source_digest), palette, checks (ok, empty,
    clipped) and notes. source_digest covers shape, pose and materials: when it changes, the icon is out of date.

The same scene gives the same bytes. The scene is put back as it was. Invalid input returns {"recipe_error": reason}
and writes nothing.
"""

import json
import os
import re

import bpy
import numpy as np

FORMAT = "blender-mcp-icons/1"
KNOWN = {
    "objects",
    "output_dir",
    "kind",
    "name",
    "sizes",
    "margin",
    "framing",
    "azimuth",
    "elevation",
    "roll",
    "bone",
    "lighting",
    "background",
    "rarity",
    "frame",
    "palette",
    "samples",
    "on_exists",
}
RARITY = {
    "common": (157, 163, 170),
    "uncommon": (76, 187, 92),
    "rare": (58, 134, 240),
    "epic": (163, 82, 232),
    "legendary": (247, 158, 40),
}
HEX = re.compile(r"#[0-9a-fA-F]{6}$")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
HEAD = re.compile(r"(^|[^a-z])head($|[^a-z])", re.IGNORECASE)


def choice(args, name, options, default):
    value = args.get(name, default)
    if value not in options:
        raise ValueError(f"'{name}' must be one of {', '.join(options)}")
    return value


def read_arguments(args):
    if unknown := sorted(set(args) - KNOWN):
        raise ValueError(f"Unknown argument: {unknown[0]}")
    names, output = args.get("objects"), args.get("output_dir")
    if not isinstance(names, list) or not 1 <= len(names) <= 64 or not all(isinstance(n, str) and n for n in names):
        raise ValueError("'objects' must list 1 to 64 object or collection names")
    if len(set(names)) != len(names):
        raise ValueError("'objects' lists a name twice")
    if not isinstance(output, str) or not os.path.isabs(output):
        raise ValueError("'output_dir' must be an absolute folder path")
    portrait = choice(args, "kind", ("icon", "portrait"), "icon") == "portrait"
    prefix = args.get("name")
    if prefix is not None and (not isinstance(prefix, str) or not NAME.match(prefix)):
        raise ValueError("'name' must be 1 to 32 letters, digits, '_' or '-'")
    sizes = args.get("sizes", [128])
    if not isinstance(sizes, list) or not 1 <= len(sizes) <= 6 or len(set(map(str, sizes))) != len(sizes):
        raise ValueError("'sizes' must list 1 to 6 different sizes")
    background = args.get("background", "transparent")
    if background not in ("transparent", "rarity") and not (isinstance(background, str) and HEX.match(background)):
        raise ValueError("'background' must be transparent, rarity or #rrggbb")
    rarity = args.get("rarity")
    if rarity is not None and rarity not in RARITY:
        raise ValueError(f"'rarity' must be one of {', '.join(RARITY)}")
    if background == "rarity" and rarity is None:
        raise ValueError("background 'rarity' needs 'rarity'")
    palette = args.get("palette")
    if palette is not None:
        if not isinstance(palette, dict) or len(palette) != 1 or set(palette) - {"size", "colors"}:
            raise ValueError("'palette' takes size or colors")
        if "size" in palette:
            whole(palette["size"], "palette.size", 2, 256)
        elif (
            not isinstance(palette["colors"], list)
            or not 1 <= len(palette["colors"]) <= 256
            or not all(isinstance(c, str) and HEX.match(c) for c in palette["colors"])
        ):
            raise ValueError("'palette.colors' must list 1 to 256 #rrggbb colours")
    if not isinstance(args.get("frame", False), bool):
        raise ValueError("'frame' must be true or false")
    return {
        "names": names,
        "output": checked_path(output),
        "portrait": portrait,
        "prefix": f"{prefix}_" if prefix else "",
        "sizes": [whole(size, f"sizes[{i}]", 16, 1024) for i, size in enumerate(sizes)],
        "margin": number(args.get("margin", 0.08), "margin", 0, 0.4),
        "shared": choice(args, "framing", ("fit", "shared"), "fit") == "shared",
        "azimuth": number(args.get("azimuth", 20 if portrait else 30), "azimuth", -360, 360),
        "elevation": number(args.get("elevation", 5 if portrait else 20), "elevation", -89, 89),
        "roll": number(args.get("roll", 0), "roll", -180, 180),
        "bone": args.get("bone"),
        "lighting": choice(args, "lighting", ("studio", "dramatic", "flat"), "studio"),
        "background": background,
        "rarity": rarity,
        "frame": args.get("frame", False),
        "palette": palette,
        "samples": whole(args.get("samples", 48), "samples", 1, 1024),
        "replace": choice(args, "on_exists", ("error", "replace"), "error") == "replace",
    }


def head_box(objects, points, bone_name, label):
    """The world points a portrait frames: round the head bone, or the top quarter of the subject."""
    bones = [(rig, bone) for rig in objects if rig.type == "ARMATURE" for bone in rig.pose.bones]
    if bone_name is not None:
        found = next(((rig, bone) for rig, bone in bones if bone.name == bone_name), None)
        if found is None:
            raise ValueError(f"{label!r} has no bone named {bone_name!r}")
    else:
        named = [(rig, bone) for rig, bone in bones if HEAD.search(bone.name)]
        found = min(named, key=lambda item: len(item[1].name)) if named else None
    top = float(points[:, 2].max())
    if found:
        rig, bone = found
        base = np.array(rig.matrix_world @ bone.head)
        head = max(top - float(base[2]), 1e-3)
    else:
        head = (top - float(points[:, 2].min())) / 6
        near = points[points[:, 2] >= top - head]
        base = np.array([*(near[:, :2].min(axis=0) + near[:, :2].max(axis=0)) / 2, top - head])
    # The head and the start of the shoulders: a square 1.6 heads high, its top just above the crown.
    center = np.array([base[0], base[1], top - head * 0.62])
    return center, head * 0.8, found[1].name if found else None


def plan(wanted):
    axes = view_axes(wanted["azimuth"], wanted["elevation"], wanted["roll"])
    views = []
    for name in wanted["names"]:
        objects = subject_objects(name)
        points = subject_points(objects)
        if not len(points):
            raise ValueError(f"{name!r} has no visible geometry")
        middle = (points.min(axis=0) + points.max(axis=0)) / 2
        reach = float(np.linalg.norm(points - middle, axis=1).max())
        bone = None
        if wanted["portrait"]:
            center, half, bone = head_box(objects, points, wanted["bone"], name)
        else:
            flat = np.stack([points @ axes[0], points @ axes[1]], axis=1)
            low, high = flat.min(axis=0), flat.max(axis=0)
            middle2 = (low + high) / 2
            center = axes[0] * middle2[0] + axes[1] * middle2[1] + axes[2] * float(middle @ axes[2])
            half = max(float((high - low).max()) / 2, 1e-6)
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")[:48] or "icon"
        reach = max(reach + float(np.linalg.norm(center - middle)), half)
        views.append(
            {
                "name": name,
                "slug": slug,
                "objects": objects,
                "center": center,
                "half": half,
                "reach": reach,
                "bone": bone,
            }
        )
    if len({view["slug"] for view in views}) != len(views):
        raise ValueError("Two entries of 'objects' would get the same file name; rename one")
    if wanted["shared"]:
        largest = max(view["half"] for view in views)
        for view in views:
            view["half"] = largest
            view["reach"] = max(view["reach"], largest)
    return axes, views


def rounded_mask(size, inset, radius):
    """Coverage (0 to 1) of a rounded square, smooth over one pixel."""
    axis = np.abs(np.arange(size) + 0.5 - size / 2) - (size / 2 - inset - radius)
    dx, dy = np.maximum(axis, 0)[None, :], np.maximum(axis, 0)[:, None]
    inside = np.minimum(np.maximum(axis[None, :], axis[:, None]), 0)
    return np.clip(radius - (np.sqrt(dx**2 + dy**2) + inside) + 0.5, 0, 1)


def compose(icon, wanted):
    """Put the picture on its background and frame. Works on 8-bit display values, so it is exact everywhere."""
    size = icon.shape[0]
    tint = np.array(RARITY.get(wanted["rarity"], (120, 124, 130)), dtype=np.float64)
    if wanted["background"] == "transparent" and not wanted["frame"]:
        return icon
    radius = size * 0.1
    plate = rounded_mask(size, 0, radius)
    if wanted["background"] == "transparent":
        base, cover = np.zeros((size, size, 3)), np.zeros((size, size))
    else:
        cover = plate
        if wanted["background"] == "rarity":
            axis = (np.arange(size) + 0.5) / size * 2 - 1
            distance = np.sqrt(axis[None, :] ** 2 + (axis[:, None] + 0.1) ** 2)
            glow = np.clip(1 - distance / 1.25, 0, 1)[..., None] ** 1.4
            base = tint * 0.16 + 12 + (tint * 0.72 - tint * 0.16) * glow
        else:
            base = np.broadcast_to(np.array(from_hex(wanted["background"]), dtype=np.float64), (size, size, 3)).copy()
    alpha = icon[..., 3] / 255.0 * (plate if cover.any() else 1.0)
    total = alpha + cover * (1 - alpha)
    color = icon[..., :3] * alpha[..., None] + base * (cover * (1 - alpha))[..., None]
    if wanted["frame"]:
        width = max(1.0, size / 28)
        ring = plate - rounded_mask(size, width, max(radius - width, 0))
        shade = np.linspace(1.25, 0.7, size)[:, None, None]  # lit from above
        color = color * (1 - ring)[..., None] + np.clip(tint * shade, 0, 255) * ring[..., None]
        total = total * (1 - ring) + ring
    color = np.divide(color, total[..., None], out=np.zeros_like(color), where=total[..., None] > 1e-6)
    out = np.concatenate([np.clip(color, 0, 255), total[..., None] * 255], axis=2)
    out = np.rint(out).astype(np.uint8)
    out[out[..., 3] == 0] = 0
    return out


def apply_palette(pictures, spec):
    if "colors" in spec:
        palette = sort_palette([from_hex(color) for color in spec["colors"]])
    else:
        seen = np.concatenate([picture[picture[..., 3] > 0][:, :3] for picture in pictures])
        if not len(seen):
            return pictures, []
        colors, counts = np.unique(seen, axis=0, return_counts=True)
        palette = sort_palette(median_cut(colors.astype(np.int64), counts, spec["size"]))
    return [quantize(picture, palette, "none") for picture in pictures], [to_hex(color) for color in palette]


def icon_render(args):
    wanted = read_arguments(args)
    axes, views = plan(wanted)
    jobs = [(view, size) for view in views for size in wanted["sizes"]]
    files = [os.path.join(wanted["output"], f"{wanted['prefix']}{view['slug']}_{size}.png") for view, size in jobs]
    manifest_path = os.path.join(wanted["output"], f"{wanted['prefix']}icons.json")
    check_outputs([*files, manifest_path])
    existing = [os.path.basename(path) for path in [*files, manifest_path] if os.path.exists(path)]
    if existing and not wanted["replace"]:
        raise ValueError(
            f"{existing[0]} already exists: set on_exists to replace, or choose another output_dir or name"
        )
    mcp_check_render(max(wanted["sizes"]), max(wanted["sizes"]), 100, frames=len(jobs))
    os.makedirs(wanted["output"], exist_ok=True)

    digests = {view["name"]: source_digest(view["objects"]) for view in views}
    raw = []
    for view in views:
        studio = Studio(view["objects"], wanted["samples"], wanted["lighting"])
        try:
            for size in wanted["sizes"]:
                across = view["half"] * 2 / (1 - 2 * wanted["margin"])
                studio.aim(view["center"], axes, across, view["reach"], (size, size))
                raw.append(straight_rgba(studio.shoot()))
        finally:
            studio.close()

    pictures = [compose(picture, wanted) for picture in raw]
    palette = None
    if wanted["palette"]:
        pictures, palette = apply_palette(pictures, wanted["palette"])
    icons, empty, clipped = [], [], []
    for (view, size), path, shot, picture in zip(jobs, files, raw, pictures, strict=True):
        edges = edges_touched(shot)
        if wanted["portrait"]:
            edges = [edge for edge in edges if edge == "top"]  # shoulders are meant to leave the picture
        rows, columns = np.nonzero(shot[..., 3] >= 16)
        file = os.path.basename(path)
        if not len(rows):
            empty.append(file)
        if edges:
            clipped.append({"file": file, "edges": edges})
        write_atomic(path, png_bytes(picture))
        icons.append(
            {
                "object": view["name"],
                "file": file,
                "size": size,
                "bbox": [int(columns.min()), int(rows.min()), int(columns.max()) + 1, int(rows.max()) + 1]
                if len(rows)
                else None,
                "clipped": edges,
                "pixels_per_unit": round(size * (1 - 2 * wanted["margin"]) / (view["half"] * 2), 4),
                "sha256": sha256_file(path),
                "source_digest": digests[view["name"]],
                **({"bone": view["bone"]} if wanted["portrait"] else {}),
            }
        )
    notes = []
    if wanted["portrait"] and any(view["bone"] is None for view in views):
        notes.append("No head bone was found for some subjects; the top of each was framed. Name one with 'bone'")
    checks = {"ok": not empty and not clipped, "empty": empty, "clipped": clipped}
    look = {key: wanted[key] for key in ("margin", "azimuth", "elevation", "roll", "lighting", "background", "rarity")}
    document = {
        "format": FORMAT,
        "recipe": "icon-render",
        "blender": bpy.app.version_string,
        "kind": "portrait" if wanted["portrait"] else "icon",
        "look": {**look, "framing": "shared" if wanted["shared"] else "fit", "frame": wanted["frame"]},
        "samples": wanted["samples"],
        "palette": palette,
        "icons": icons,
        "checks": checks,
    }
    write_atomic(manifest_path, (json.dumps(document, indent=1) + "\n").encode())
    return {
        "output_dir": wanted["output"],
        "manifest": manifest_path,
        "icons": icons,
        "palette": palette,
        "checks": checks,
        "notes": notes,
    }


try:
    __result__ = icon_render(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
