"""Turn rendered sprite frames into a pixel-art sprite atlas: a PNG and JSON metadata for a game engine.

The frames come from the sprites.json that `sprite-render` writes. Each frame is reduced (nearest or box), its alpha is
hardened, it is quantized to ONE palette shared by every frame of the atlas (so colours do not shift between frames,
directions or clips), optionally dithered with a fixed ordered pattern and outlined, then packed into a fixed grid. All
of it is deterministic: the same frames and arguments give the same bytes. The pixel work needs only numpy; Blender is
used to read the pictures when this runs inside it.

Args:
    manifests (list[str]): sprites.json files from sprite-render, one per clip, in the order they appear. Required
    output_dir (str): Folder for the atlas PNG and JSON; created if missing. Required
    name (str): File name start: <name>.png and <name>.json. Default: atlas
    downscale (int): Reduce each frame by this whole factor (the frame size must divide by it), 1 to 16. Default: 1
    resample (str): nearest (the centre pixel of each block) or box (the average, by alpha). Default: box
    upscale (int): Repeat every pixel this many times in both directions at the end, 1 to 8. Default: 1
    alpha_threshold (int): Alpha from this value becomes opaque and the rest clear; 0 keeps partial alpha. Default: 128
    palette (dict): {size: colours to find across all frames, 2 to 256} or {colors: ["#rrggbb", ...]}. Default: none
    dither (str): none, bayer2, bayer4 or bayer8 (ordered, in frame coordinates so a still area does not flicker)
    outline (dict): {color: "#rrggbb", connectivity: 4 or 8}; one pixel round the subject, kept in the palette
    trim (bool): Cut each frame to its opaque box and record the offset. Default: false
    layout (str): rows (a row per clip and direction, frames across) or grid (in order, `columns` wide). Default: rows
    columns (int): Cells per row for grid. Default: about square
    padding (int): Clear pixels round every cell, 0 to 16. Default: 1
    extrude (int): Repeat each frame's edge pixels outward this far (stops filtering bleed), 0 to 8. Default: 0
    max_size (int): Largest atlas side in pixels, 64 to 8192; larger is refused. Default: 2048
    power_of_two (bool): Round the atlas up to powers of two. Default: false
    fps (float): Frames per second written to the metadata, 0.1 to 240. Default: 12
    expect_frames (dict): {clip: frames per direction}; a different count is reported
    preview (dict): {path: .png file, inline: bool, scale: whole number, animation: .png file, clip: name}; the atlas
        on a checkerboard. With no path it comes back as a picture. A picture over 3 MB stays a file and says so.
        animation writes an animated PNG of one clip (default: the first), every direction side by side, played at the
        clip's rate and loop setting, on the same checkerboard.

Result:
    image and metadata (paths), size, cell, frames (count), clips, palette (null or the colours), checks (ok, empty,
    clipped, palette_violations, frame_counts, anchor_drift, bounds), preview and notes. The JSON lists, for every
    clip and direction in order, each frame's rect [x, y, w, h], offset (where the trimmed rect sits in the full frame),
    source_size, pivot (the anchor, in pixels from the rect's top left), duration_ms and the source file.

Invalid input returns {"recipe_error": reason} and writes nothing.
"""

import base64
import contextlib
import hashlib
import json
import math
import os
import re
import struct
import tempfile
import zlib

import numpy as np

try:
    import bpy
except ImportError:  # the pixel work needs only numpy, so the script also runs outside Blender
    bpy = None

OWNER = "sprite-atlas"
VERSION = 1
FORMAT = "blender-mcp-sprite-atlas/1"
SOURCE_FORMAT = "blender-mcp-sprites/1"
MAX_MANIFESTS = 16
MAX_FRAMES = 4096
MAX_PIXELS = 300_000_000  # all source frames together, since they are held in memory at once
MAX_LISTED = 25
INLINE_MAX_BYTES = 3_000_000
ANIMATION_MAX_BYTES = 16_000_000  # an animated preview is a file for a person to open, not a picture to send inline
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
HEX = re.compile(r"#[0-9a-fA-F]{6}$")
KNOWN = {
    "manifests",
    "output_dir",
    "name",
    "downscale",
    "resample",
    "upscale",
    "alpha_threshold",
    "palette",
    "dither",
    "outline",
    "trim",
    "layout",
    "columns",
    "padding",
    "extrude",
    "max_size",
    "power_of_two",
    "fps",
    "expect_frames",
    "preview",
}

# --- pixels: begin

DITHER_AMOUNT = 24  # RGB levels the ordered pattern moves a pixel before it is matched to the palette


def to_hex(color):
    return "#{:02x}{:02x}{:02x}".format(*(int(value) for value in color))


def from_hex(text):
    return tuple(int(text[index : index + 2], 16) for index in (1, 3, 5))


def png_bytes(rgba):
    """Encode an (h, w, 4) uint8 array as a PNG. The same array always gives the same bytes."""
    height, width = rgba.shape[:2]
    rows = np.concatenate([np.zeros((height, 1), dtype=np.uint8), rgba.reshape(height, width * 4)], axis=1)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    body = zlib.compress(rows.tobytes(), 9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def decode_png(data):
    """Decode a non-interlaced PNG of 8 or 16 bits into an (h, w, 4) uint8 array; for use outside Blender."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file")
    position, header, palette, transparency, joined = 8, None, None, None, []
    while position + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[position : position + 8])
        body = data[position + 8 : position + 8 + size]
        position += 12 + size
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = np.frombuffer(body, dtype=np.uint8).reshape(-1, 3)
        elif kind == b"tRNS":
            transparency = np.frombuffer(body, dtype=np.uint8)
        elif kind == b"IDAT":
            joined.append(body)
        elif kind == b"IEND":
            break
    if header is None or not joined:
        raise ValueError("the PNG has no image data")
    width, height, depth, color, _, _, interlace = header
    if interlace:
        raise ValueError("interlaced PNG files are not supported")
    if depth not in (8, 16) or color not in (0, 2, 3, 4, 6) or (color == 3 and depth != 8):
        raise ValueError("this PNG's bit depth or colour type is not supported")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    step = channels * depth // 8
    stride = width * step
    raw = np.frombuffer(zlib.decompress(b"".join(joined)), dtype=np.uint8).reshape(height, stride + 1)
    out = np.zeros((height, stride), dtype=np.uint8)
    for row in range(height):
        kind, line = int(raw[row, 0]), raw[row, 1:].astype(np.int32)
        before = out[row - 1].astype(np.int32) if row else np.zeros(stride, dtype=np.int32)
        if kind == 0:
            current = line
        elif kind == 2:
            current = line + before
        else:
            current = line.copy()
            for index in range(stride):
                left = current[index - step] if index >= step else 0
                up = before[index]
                if kind == 1:
                    guess = left
                elif kind == 3:
                    guess = (left + up) >> 1
                elif kind == 4:
                    corner = before[index - step] if index >= step else 0
                    estimate = left + up - corner
                    near = (abs(estimate - left), abs(estimate - up), abs(estimate - corner))
                    guess = (left, up, corner)[near.index(min(near))]
                else:
                    raise ValueError("a PNG row has an unknown filter")
                current[index] = (line[index] + guess) & 255
        out[row] = (current & 255).astype(np.uint8)
    pixels = out.reshape(height, width, channels * (2 if depth == 16 else 1))
    if depth == 16:
        pixels = pixels.reshape(height, width, channels, 2)[..., 0]
    if color == 0:
        return np.concatenate([np.repeat(pixels, 3, axis=2), np.full((height, width, 1), 255, np.uint8)], axis=2)
    if color == 4:
        return np.concatenate([np.repeat(pixels[..., :1], 3, axis=2), pixels[..., 1:2]], axis=2)
    if color == 2:
        return np.concatenate([pixels, np.full((height, width, 1), 255, np.uint8)], axis=2)
    if color == 3:
        if palette is None:
            raise ValueError("the PNG has a palette type but no palette")
        alpha = np.full(len(palette), 255, dtype=np.uint8)
        if transparency is not None:
            alpha[: len(transparency)] = transparency
        index = pixels[..., 0]
        return np.concatenate([palette[index], alpha[index][..., None]], axis=2)
    return pixels


def read_rgba(path):
    """An 8-bit RGBA picture as an (h, w, 4) uint8 array, top row first, exactly as stored."""
    if bpy is None:
        with open(path, "rb") as handle:
            return decode_png(handle.read())
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = int(image.size[0]), int(image.size[1])
        if width < 1 or height < 1 or image.channels != 4:
            raise ValueError(f"{os.path.basename(path)} is not an RGBA picture")
        flat = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(flat)
        return np.rint(flat.reshape(height, width, 4)[::-1] * 255).astype(np.uint8)
    finally:
        bpy.data.images.remove(image)


def downscale_frame(rgba, factor, method):
    """Reduce by a whole factor. nearest keeps the centre pixel of each block; box averages the block, by alpha."""
    if factor == 1:
        return rgba
    height, width = rgba.shape[:2]
    if height % factor or width % factor:
        raise ValueError(f"A {width}x{height} frame does not divide by {factor}")
    if method == "nearest":
        return rgba[factor // 2 :: factor, factor // 2 :: factor].copy()
    blocks = rgba.reshape(height // factor, factor, width // factor, factor, 4).astype(np.float64)
    alpha = blocks[..., 3] / 255.0
    weight = alpha.sum(axis=(1, 3))
    color = (blocks[..., :3] * alpha[..., None]).sum(axis=(1, 3))
    out = np.zeros((height // factor, width // factor, 4), dtype=np.uint8)
    seen = weight > 0
    out[..., :3] = np.where(seen[..., None], np.rint(color / np.where(seen, weight, 1)[..., None]), 0).astype(np.uint8)
    out[..., 3] = np.rint(alpha.mean(axis=(1, 3)) * 255).astype(np.uint8)
    return out


def harden_alpha(rgba, threshold):
    """Alpha from `threshold` becomes 255 and the rest 0, with the colour of a clear pixel zeroed. 0 keeps the alpha."""
    out = rgba.copy()
    if threshold:
        solid = out[..., 3] >= threshold
        out[..., 3] = np.where(solid, 255, 0)
    out[out[..., 3] == 0] = 0
    return out


def median_cut(colors, counts, size):
    """At most `size` colours standing for the weighted `colors` (n, 3): split the widest box at its weighted middle."""
    order = np.lexsort((colors[:, 2], colors[:, 1], colors[:, 0]))
    colors, counts = colors[order], counts[order]
    if len(colors) <= size:
        return colors.copy()
    boxes = [np.arange(len(colors))]
    while len(boxes) < size:
        best, best_span = None, 0
        for position, members in enumerate(boxes):
            if len(members) < 2:
                continue
            span = int((colors[members].max(axis=0) - colors[members].min(axis=0)).max())
            if span > best_span:
                best, best_span = position, span
        if best is None:
            break
        members = boxes.pop(best)
        channel = int(np.argmax(colors[members].max(axis=0) - colors[members].min(axis=0)))
        keys = (
            colors[members][:, (channel + 2) % 3],
            colors[members][:, (channel + 1) % 3],
            colors[members][:, channel],
        )
        sorted_members = members[np.lexsort(keys)]
        running = np.cumsum(counts[sorted_members])
        cut = int(np.searchsorted(running, running[-1] / 2.0)) + 1
        cut = min(max(cut, 1), len(sorted_members) - 1)
        boxes[best:best] = [sorted_members[:cut], sorted_members[cut:]]
    chosen = []
    for members in boxes:
        weight = counts[members].astype(np.float64)
        chosen.append(np.rint((colors[members] * weight[:, None]).sum(axis=0) / weight.sum()).astype(np.int64))
    return np.unique(np.array(chosen), axis=0)


def sort_palette(colors):
    """A stable order: dark to light, then by channel, so the same colours always give the same palette file."""
    colors = np.asarray(colors, dtype=np.int64).reshape(-1, 3)
    luma = colors[:, 0] * 299 + colors[:, 1] * 587 + colors[:, 2] * 114
    return colors[np.lexsort((colors[:, 2], colors[:, 1], colors[:, 0], luma))]


def nearest_palette(rgb, palette):
    """Index of the closest palette colour for each row of rgb (n, 3), ties to the lowest index."""
    flat = rgb.reshape(-1, 3).astype(np.int32)
    table = palette.astype(np.int32)
    out = np.empty(len(flat), dtype=np.int64)
    for start in range(0, len(flat), 4096):
        block = flat[start : start + 4096]
        distance = ((block[:, None, :] - table[None, :, :]) ** 2).sum(axis=2)
        out[start : start + 4096] = np.argmin(distance, axis=1)
    return out.reshape(rgb.shape[:-1])


def bayer(size):
    """The ordered-dither matrix of side 2, 4 or 8, as offsets from -0.5 to 0.5."""
    matrix = np.array([[0, 2], [3, 1]], dtype=np.int64)
    while matrix.shape[0] < size:
        matrix = np.block([[4 * matrix, 4 * matrix + 2], [4 * matrix + 3, 4 * matrix + 1]])
    return (matrix + 0.5) / (size * size) - 0.5


def quantize(rgba, palette, dither):
    """Map every opaque pixel to the palette. Ordered dithering uses frame coordinates, so frames agree."""
    out = rgba.copy()
    solid = out[..., 3] > 0
    if not solid.any():
        return out
    rgb = out[..., :3].astype(np.float64)
    if dither != "none":
        size = int(dither[5:])
        height, width = out.shape[:2]
        pattern = bayer(size)[np.arange(height)[:, None] % size, np.arange(width)[None, :] % size]
        rgb = np.clip(rgb + pattern[..., None] * DITHER_AMOUNT * 2, 0, 255)
    chosen = nearest_palette(np.rint(rgb[solid]).astype(np.int32), palette)
    out[..., :3][solid] = palette[chosen].astype(np.uint8)
    return out


def add_outline(rgba, color, connectivity):
    """One pixel of `color` round the opaque shape, on a canvas already padded by one."""
    solid = rgba[..., 3] > 0
    near = np.zeros_like(solid)
    near[1:, :] |= solid[:-1, :]
    near[:-1, :] |= solid[1:, :]
    near[:, 1:] |= solid[:, :-1]
    near[:, :-1] |= solid[:, 1:]
    if connectivity == 8:
        near[1:, 1:] |= solid[:-1, :-1]
        near[1:, :-1] |= solid[:-1, 1:]
        near[:-1, 1:] |= solid[1:, :-1]
        near[:-1, :-1] |= solid[1:, 1:]
    out = rgba.copy()
    out[near & ~solid] = (*color, 255)
    return out


def opaque_box(rgba):
    """[x0, y0, x1, y1) of the pixels with any alpha, or None when the frame is empty."""
    rows, columns = np.nonzero(rgba[..., 3] > 0)
    if not len(rows):
        return None
    return [int(columns.min()), int(rows.min()), int(columns.max()) + 1, int(rows.max()) + 1]


def touched_edges(rgba):
    solid = rgba[..., 3] > 0
    return [
        name
        for name, hit in (
            ("left", solid[:, 0]),
            ("right", solid[:, -1]),
            ("top", solid[0, :]),
            ("bottom", solid[-1, :]),
        )
        if hit.any()
    ]


def layout_cells(sequences, layout, columns, cell, padding, extrude, max_size, power_of_two):
    """Positions of every frame. `sequences` is a list of frame counts; frames are numbered in order.

    Returns (atlas width, height, [(x, y) of each frame's top left]). Refuses an atlas over max_size."""
    outer_w, outer_h = cell[0] + 2 * extrude, cell[1] + 2 * extrude
    total = sum(sequences)
    if layout == "rows":
        spots = [(column, row) for row, count in enumerate(sequences) for column in range(count)]
        across, down = max(sequences), len(sequences)
    else:
        across = columns or max(1, math.ceil(math.sqrt(total)))
        across = min(across, total)
        down = math.ceil(total / across)
        spots = [(index % across, index // across) for index in range(total)]
    width = padding + across * (outer_w + padding)
    height = padding + down * (outer_h + padding)
    if power_of_two:
        width, height = 1 << (width - 1).bit_length(), 1 << (height - 1).bit_length()
    if width > max_size or height > max_size:
        raise ValueError(
            f"The atlas would be {width}x{height}, over max_size {max_size}: use downscale or trim, a smaller layout "
            "(grid with fewer columns), or raise max_size"
        )
    where = [
        (padding + c * (outer_w + padding) + extrude, padding + r * (outer_h + padding) + extrude) for c, r in spots
    ]
    return width, height, where


def paste(atlas, frame, x, y, extrude):
    """Put the frame at (x, y) and repeat its edge pixels `extrude` pixels outward."""
    height, width = frame.shape[:2]
    atlas[y : y + height, x : x + width] = frame
    if extrude:
        padded = np.pad(frame, ((extrude, extrude), (extrude, extrude), (0, 0)), mode="edge")
        atlas[y - extrude : y + height + extrude, x - extrude : x + width + extrude] = padded


def checker_background(height, width):
    cells = ((np.arange(height)[:, None] // 8 + np.arange(width)[None, :] // 8) % 2).astype(np.uint8)
    grey = np.where(cells == 0, 70, 96).astype(np.uint8)
    return np.repeat(grey[..., None], 3, axis=2)


def preview_picture(atlas, scale, limit=1600):
    """The atlas over a checkerboard, enlarged by whole pixels so the pixel art stays sharp."""
    scale = max(1, min(scale, max(1, limit // max(atlas.shape[:2]))))
    big = np.repeat(np.repeat(atlas, scale, axis=0), scale, axis=1)
    back = checker_background(*big.shape[:2])
    alpha = big[..., 3:4].astype(np.float32) / 255.0
    rgb = np.rint(big[..., :3] * alpha + back * (1 - alpha)).astype(np.uint8)
    return np.concatenate([rgb, np.full(rgb.shape[:2] + (1,), 255, dtype=np.uint8)], axis=2), scale


def clip_pictures(document, atlas, name):
    """Every frame of one clip as a full picture, the directions side by side, rebuilt from the atlas and its JSON."""
    clip = next(item for item in document["clips"] if item["name"] == name)
    width = max(entry["source_size"][0] for direction in clip["directions"] for entry in direction["frames"])
    height = max(entry["source_size"][1] for direction in clip["directions"] for entry in direction["frames"])
    pictures = []
    for index in range(len(clip["directions"][0]["frames"])):
        sheet = np.zeros((height, width * len(clip["directions"]), 4), dtype=np.uint8)
        for column, direction in enumerate(clip["directions"]):
            x, y, w, h = direction["frames"][index]["rect"]
            left, top = direction["frames"][index]["offset"]
            sheet[top : top + h, column * width + left : column * width + left + w] = atlas[y : y + h, x : x + w]
        pictures.append(sheet)
    return pictures, [entry["duration_ms"] for entry in clip["directions"][0]["frames"]], clip["loop"]


def apng_bytes(frames, delays_ms, loops):
    """An animated PNG: every frame is the whole (h, w, 4) picture. loops is 0 to repeat forever. Deterministic."""
    height, width = frames[0].shape[:2]

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    out = [b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))]
    out.append(chunk(b"acTL", struct.pack(">II", len(frames), loops)))
    sequence = 0
    for index, (frame, delay) in enumerate(zip(frames, delays_ms, strict=True)):
        rows = np.concatenate([np.zeros((height, 1), dtype=np.uint8), frame.reshape(height, width * 4)], axis=1)
        body = zlib.compress(rows.tobytes(), 9)
        header = struct.pack(">IIIIIHHBB", sequence, width, height, 0, 0, max(1, round(delay)), 1000, 0, 0)
        out.append(chunk(b"fcTL", header))
        sequence += 1
        if index == 0:
            out.append(chunk(b"IDAT", body))
        else:
            out.append(chunk(b"fdAT", struct.pack(">I", sequence) + body))
            sequence += 1
    out.append(chunk(b"IEND", b""))
    return b"".join(out)


# --- pixels: end


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"'{name}' must be a number")
    if not low <= value <= high:
        raise ValueError(f"'{name}' must be from {low} to {high}")
    return float(value)


def whole(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"'{name}' must be a whole number from {low} to {high}")
    return value


def write_atomic(path, data):
    """Write the bytes under a temporary name and rename, so a file that exists is whole."""
    descriptor, temporary = tempfile.mkstemp(prefix=".part-", dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_arguments(args):
    unknown = sorted(set(args) - KNOWN)
    if unknown:
        raise ValueError(f"Unknown argument: {unknown[0]}")
    manifests = args.get("manifests")
    if not isinstance(manifests, list) or not 1 <= len(manifests) <= MAX_MANIFESTS:
        raise ValueError(f"'manifests' must list 1 to {MAX_MANIFESTS} sprites.json paths")
    for path in manifests:
        if not isinstance(path, str) or not os.path.isabs(path):
            raise ValueError("'manifests' must be absolute paths")
    output = args.get("output_dir")
    if not isinstance(output, str) or not os.path.isabs(output) or len(output) > 400:
        raise ValueError("'output_dir' must be an absolute folder path")
    if os.path.exists(output) and not os.path.isdir(output):
        raise ValueError(f"'output_dir' exists and is not a folder: {output}")
    name = args.get("name", "atlas")
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError("'name' must be 1 to 64 letters, digits, '.', '_' or '-'")
    wanted = {"manifests": manifests, "output_dir": os.path.abspath(output), "name": name}
    wanted["downscale"] = whole(args.get("downscale", 1), "downscale", 1, 16)
    wanted["resample"] = args.get("resample", "box")
    if wanted["resample"] not in ("nearest", "box"):
        raise ValueError("'resample' must be nearest or box")
    wanted["upscale"] = whole(args.get("upscale", 1), "upscale", 1, 8)
    wanted["alpha_threshold"] = whole(args.get("alpha_threshold", 128), "alpha_threshold", 0, 255)
    wanted["palette"] = read_palette(args.get("palette"))
    wanted["dither"] = args.get("dither", "none")
    if wanted["dither"] not in ("none", "bayer2", "bayer4", "bayer8"):
        raise ValueError("'dither' must be none, bayer2, bayer4 or bayer8")
    if wanted["dither"] != "none" and wanted["palette"] is None:
        raise ValueError("'dither' needs a 'palette' to dither towards")
    wanted["outline"] = read_outline(args.get("outline"))
    wanted["trim"] = bool(args.get("trim", False))
    wanted["layout"] = args.get("layout", "rows")
    if wanted["layout"] not in ("rows", "grid"):
        raise ValueError("'layout' must be rows or grid")
    wanted["columns"] = whole(args["columns"], "columns", 1, 512) if args.get("columns") is not None else None
    wanted["padding"] = whole(args.get("padding", 1), "padding", 0, 16)
    wanted["extrude"] = whole(args.get("extrude", 0), "extrude", 0, 8)
    wanted["max_size"] = whole(args.get("max_size", 2048), "max_size", 64, 8192)
    wanted["power_of_two"] = bool(args.get("power_of_two", False))
    wanted["fps"] = number(args.get("fps", 12), "fps", 0.1, 240)
    expect = args.get("expect_frames")
    if expect is not None:
        if not isinstance(expect, dict):
            raise ValueError("'expect_frames' must map clip names to frame counts")
        expect = {str(key): whole(value, f"expect_frames.{key}", 1, 100000) for key, value in expect.items()}
    wanted["expect_frames"] = expect
    wanted["preview"] = read_preview(args["preview"]) if args.get("preview") is not None else None
    return wanted


def read_palette(spec):
    if spec is None:
        return None
    if not isinstance(spec, dict) or set(spec) - {"size", "colors"} or len(spec) != 1:
        raise ValueError("'palette' takes either size or colors")
    if "size" in spec:
        return {"size": whole(spec["size"], "palette.size", 2, 256)}
    colors = spec["colors"]
    if not isinstance(colors, list) or not 2 <= len(colors) <= 256:
        raise ValueError("'palette.colors' must list 2 to 256 colours")
    for color in colors:
        if not isinstance(color, str) or not HEX.match(color):
            raise ValueError(f"Not a #rrggbb colour: {color!r}")
    return {"colors": [color.lower() for color in colors]}


def read_outline(spec):
    if spec is None:
        return None
    if not isinstance(spec, dict) or set(spec) - {"color", "connectivity"}:
        raise ValueError("'outline' takes color and connectivity")
    color = spec.get("color", "#000000")
    if not isinstance(color, str) or not HEX.match(color):
        raise ValueError(f"Not a #rrggbb colour: {color!r}")
    connectivity = spec.get("connectivity", 4)
    if connectivity not in (4, 8):
        raise ValueError("'outline.connectivity' must be 4 or 8")
    return {"color": from_hex(color), "connectivity": connectivity}


def read_preview(spec):
    if not isinstance(spec, dict) or set(spec) - {"path", "inline", "scale", "animation", "clip"}:
        raise ValueError("'preview' takes path, inline, scale, animation and clip")
    paths = {}
    for key in ("path", "animation"):
        paths[key] = spec.get(key)
        value = paths[key]
        if value is not None and (
            not isinstance(value, str) or not value.lower().endswith(".png") or not os.path.isabs(value)
        ):
            raise ValueError(f"'preview.{key}' must be an absolute .png path")
    inline = spec.get("inline", paths["path"] is None and paths["animation"] is None)
    if not isinstance(inline, bool):
        raise ValueError("'preview.inline' must be true or false")
    if paths["path"] is None and paths["animation"] is None and not inline:
        raise ValueError("'preview' needs a path, an animation path, or inline true, to put the picture somewhere")
    clip = spec.get("clip")
    if clip is not None and (not isinstance(clip, str) or not clip or paths["animation"] is None):
        raise ValueError("'preview.clip' is the name of the clip to animate, and needs 'preview.animation'")
    return {
        "path": paths["path"],
        "animation": paths["animation"],
        "clip": clip,
        "inline": inline,
        "scale": whole(spec.get("scale", 2), "preview.scale", 1, 16),
    }


# --- reading the sprite manifests


def load_manifests(paths):
    """The frames of every manifest as dicts in atlas order, and the problems found in the sources."""
    frames, clips, seen, pixels = [], [], set(), 0
    for path in paths:
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as error:
            raise ValueError(f"Cannot read {path}: {error}") from None
        if not isinstance(data, dict) or data.get("format") != SOURCE_FORMAT:
            raise ValueError(f"{path} is not a sprites.json from sprite-render")
        clip = data["clip"]["name"]
        if clip in seen:
            raise ValueError(f"Two manifests are both the clip {clip!r}: render one of them under another clip name")
        seen.add(clip)
        folder = os.path.dirname(path)
        clips.append(
            {"name": clip, "loop": bool(data["clip"].get("loop")), "fps": data["clip"].get("fps"), "path": path}
        )
        size = data.get("view", {}).get("size", [0, 0])
        pixels += len(data["frames"]) * int(size[0]) * int(size[1])
        if pixels > MAX_PIXELS:
            raise ValueError(f"The frames hold over {MAX_PIXELS} pixels together; make the atlas from fewer clips")
        for record in sorted(data["frames"], key=lambda item: (item["direction_index"], item["index"])):
            full = os.path.join(folder, record["file"])
            if not os.path.isfile(full):
                raise ValueError(f"{record['file']} listed in {path} is missing")
            if record.get("sha256") and sha256_file(full) != record["sha256"]:
                raise ValueError(f"{record['file']} changed after it was rendered: render it again")
            frames.append({**record, "path": full, "clip": clip, "source_anchor": list(record["anchor"])})
    if not frames:
        raise ValueError("The manifests list no frames")
    if len(frames) > MAX_FRAMES:
        raise ValueError(f"{len(frames)} frames is over the limit of {MAX_FRAMES}")
    return frames, clips


# --- the recipe


def reduce_frame(rgba, wanted):
    """The frame reduced and with its alpha hardened: what the palette is found from."""
    return harden_alpha(downscale_frame(rgba, wanted["downscale"], wanted["resample"]), wanted["alpha_threshold"])


def build_palette(pictures, wanted):
    """None, or the (k, 3) palette shared by every frame."""
    spec = wanted["palette"]
    reserved = [wanted["outline"]["color"]] if wanted["outline"] else []
    if spec is None:
        return None
    if "colors" in spec:
        return _with([from_hex(color) for color in spec["colors"]], reserved)
    seen = [picture[picture[..., 3] > 0][:, :3] for picture in pictures]
    pool = np.concatenate(seen) if seen else np.zeros((0, 3), dtype=np.uint8)
    if not len(pool):
        raise ValueError("Every frame is empty, so there is no palette to find")
    unique, counts = np.unique(pool.astype(np.int64), axis=0, return_counts=True)
    chosen = median_cut(unique, counts, max(1, spec["size"] - len(reserved)))
    return _with([tuple(int(v) for v in color) for color in chosen], reserved)


def _with(colors, reserved):
    merged = {tuple(int(v) for v in color) for color in [*colors, *reserved]}
    return sort_palette(np.array(sorted(merged)))


def make_atlas(wanted):
    frames, clips = load_manifests(wanted["manifests"])
    originals = [read_rgba(item["path"]) for item in frames]
    for item, picture in zip(frames, originals, strict=True):
        item["source_size"] = [int(picture.shape[1]), int(picture.shape[0])]
    reduced = [reduce_frame(picture, wanted) for picture in originals]
    clipped = [
        {"id": frame_id(item), "edges": touched_edges(picture)}
        for item, picture in zip(frames, reduced, strict=True)
        if touched_edges(picture)
    ]
    palette = build_palette(reduced, wanted)
    pad = 1 if wanted["outline"] else 0
    finished, empty = [], []
    for item, picture in zip(frames, reduced, strict=True):
        if palette is not None:
            picture = quantize(picture, palette, wanted["dither"])
        if pad:
            picture = np.pad(picture, ((pad, pad), (pad, pad), (0, 0)))
            picture = add_outline(picture, wanted["outline"]["color"], wanted["outline"]["connectivity"])
        if wanted["upscale"] > 1:
            picture = np.repeat(np.repeat(picture, wanted["upscale"], axis=0), wanted["upscale"], axis=1)
        box = opaque_box(picture)
        if box is None:
            empty.append(frame_id(item))
        item["box"] = box
        finished.append(picture)
    scale = wanted["upscale"]
    for item, picture in zip(frames, finished, strict=True):
        item["frame_size"] = [int(picture.shape[1]), int(picture.shape[0])]
        # the anchor, in the finished frame: reduced, moved by the outline padding, then enlarged
        item["pivot_full"] = [
            round((item["source_anchor"][0] / wanted["downscale"] + pad) * scale, 3),
            round((item["source_anchor"][1] / wanted["downscale"] + pad) * scale, 3),
        ]
        if wanted["trim"] and item["box"]:
            x0, y0, x1, y1 = item["box"]
            item["offset"] = [x0, y0]
            item["trimmed"] = picture[y0:y1, x0:x1]
        elif wanted["trim"]:
            item["offset"], item["trimmed"] = [0, 0], picture[:1, :1]
        else:
            item["offset"], item["trimmed"] = [0, 0], picture
    cell = [max(item["trimmed"].shape[1] for item in frames), max(item["trimmed"].shape[0] for item in frames)]
    order = list(dict.fromkeys((item["clip"], item["direction"]) for item in frames))
    counts = [sum(1 for item in frames if (item["clip"], item["direction"]) == key) for key in order]
    width, height, spots = layout_cells(
        counts if wanted["layout"] == "rows" else [len(frames)],
        wanted["layout"],
        wanted["columns"],
        cell,
        wanted["padding"],
        wanted["extrude"],
        wanted["max_size"],
        wanted["power_of_two"],
    )
    atlas = np.zeros((height, width, 4), dtype=np.uint8)
    for item, (x, y) in zip(frames, spots, strict=True):
        paste(atlas, item["trimmed"], x, y, wanted["extrude"])
        item["rect"] = [x, y, int(item["trimmed"].shape[1]), int(item["trimmed"].shape[0])]
    checks = verify(wanted, frames, atlas, palette, empty, clipped)
    return frames, clips, atlas, palette, cell, checks


def frame_id(item):
    return f"{item['clip']}/{item['direction']}/{item['index']:03d}"


def verify(wanted, frames, atlas, palette, empty, clipped):
    """Checks that read the finished atlas and the frames, not the intentions behind them."""
    height, width = atlas.shape[:2]
    solid = atlas[..., 3] > 0
    violations = 0
    if palette is not None:
        known = {tuple(int(v) for v in color) for color in palette}
        seen = np.unique(atlas[solid][:, :3].astype(np.int64), axis=0)
        violations = sum(1 for color in seen if tuple(int(v) for v in color) not in known)
    by_sequence = {}
    for item in frames:
        by_sequence.setdefault((item["clip"], item["direction"]), []).append(item)
    counts = {}
    for (clip, direction), items in by_sequence.items():
        counts.setdefault(clip, {})[direction] = len(items)
    mismatched = []
    for clip, per_direction in counts.items():
        wanted_count = (wanted["expect_frames"] or {}).get(clip)
        if wanted_count is None and len(set(per_direction.values())) > 1:
            mismatched.append(
                {"clip": clip, "counts": per_direction, "reason": "the directions have different frame counts"}
            )
        elif wanted_count is not None and any(count != wanted_count for count in per_direction.values()):
            mismatched.append({"clip": clip, "counts": per_direction, "expected": wanted_count})
    for clip in wanted["expect_frames"] or {}:
        if clip not in counts:
            mismatched.append(
                {"clip": clip, "counts": {}, "expected": wanted["expect_frames"][clip], "reason": "no such clip"}
            )
    drift = []
    for (clip, direction), items in by_sequence.items():
        anchors = {tuple(item["source_anchor"]) for item in items}
        if len(anchors) > 1:
            drift.append(
                {"clip": clip, "direction": direction, "anchors": [list(anchor) for anchor in sorted(anchors)][:5]}
            )
    occupied = np.zeros((height, width), dtype=np.int16)
    outside = []
    for item in frames:
        x, y, w, h = item["rect"]
        pad = wanted["extrude"]
        if x - pad < 0 or y - pad < 0 or x + w + pad > width or y + h + pad > height:
            outside.append(frame_id(item))
            continue
        occupied[y - pad : y + h + pad, x - pad : x + w + pad] += 1
    overlaps = int((occupied > 1).sum())
    bounds = {
        "atlas": [width, height],
        "max_size": wanted["max_size"],
        "within_max": width <= wanted["max_size"] and height <= wanted["max_size"],
        "outside": outside[:MAX_LISTED],
        "overlapping_pixels": overlaps,
    }
    ok = not empty and not clipped and violations == 0 and not mismatched and not drift and not outside and not overlaps
    return {
        "ok": bool(ok),
        "empty": empty[:MAX_LISTED],
        "clipped": clipped[:MAX_LISTED],
        "palette_violations": violations,
        "frame_counts": {"clips": counts, "mismatched": mismatched},
        "anchor_drift": drift[:MAX_LISTED],
        "bounds": bounds,
    }


def metadata(wanted, frames, clips, atlas, palette, cell, checks):
    height, width = atlas.shape[:2]
    by_clip = {}
    for item in frames:
        by_clip.setdefault(item["clip"], {}).setdefault(item["direction"], []).append(item)
    listed = []
    for clip in clips:
        directions = []
        for direction, items in by_clip[clip["name"]].items():
            entries = []
            for item in sorted(items, key=lambda entry: entry["index"]):
                x, y, w, h = item["rect"]
                entries.append(
                    {
                        "id": frame_id(item),
                        "rect": item["rect"],
                        "offset": item["offset"],
                        "source_size": item["frame_size"],
                        "pivot": [
                            round(item["pivot_full"][0] - item["offset"][0], 3),
                            round(item["pivot_full"][1] - item["offset"][1], 3),
                        ],
                        "duration_ms": round(1000.0 / wanted["fps"], 3),
                        "source_frame": item["frame"],
                        "file": item["file"],
                    }
                )
            directions.append({"name": direction, "frames": entries})
        listed.append({"name": clip["name"], "fps": wanted["fps"], "loop": clip["loop"], "directions": directions})
    return {
        "format": FORMAT,
        "recipe": {"id": OWNER, "version": VERSION},
        "image": f"{wanted['name']}.png",
        "size": [width, height],
        "cell": cell,
        "layout": wanted["layout"],
        "padding": wanted["padding"],
        "extrude": wanted["extrude"],
        "trimmed": wanted["trim"],
        "pivot": "pixels from the top left of the rect; offset places the rect inside source_size",
        "pixel_art": {
            "downscale": wanted["downscale"],
            "resample": wanted["resample"],
            "upscale": wanted["upscale"],
            "alpha_threshold": wanted["alpha_threshold"],
            "dither": wanted["dither"],
            "outline": {"color": to_hex(wanted["outline"]["color"]), "connectivity": wanted["outline"]["connectivity"]}
            if wanted["outline"]
            else None,
            "palette": [to_hex(color) for color in palette] if palette is not None else None,
        },
        "clips": listed,
        "sources": [{"path": clip["path"], "sha256": sha256_file(clip["path"])} for clip in clips],
        "checks": checks,
    }


def sprite_atlas(args):
    wanted = read_arguments(args)
    frames, clips, atlas, palette, cell, checks = make_atlas(wanted)
    image_path = os.path.join(wanted["output_dir"], f"{wanted['name']}.png")
    data_path = os.path.join(wanted["output_dir"], f"{wanted['name']}.json")
    picture = png_bytes(atlas)
    document = metadata(wanted, frames, clips, atlas, palette, cell, checks)
    movie = None
    if wanted["preview"] and wanted["preview"]["animation"]:
        movie = build_animation(wanted["preview"], atlas, document)  # may refuse: before anything is written
    os.makedirs(wanted["output_dir"], exist_ok=True)
    if not os.access(wanted["output_dir"], os.W_OK):
        raise ValueError(f"'output_dir' cannot be written: {wanted['output_dir']}")
    write_atomic(image_path, picture)
    write_atomic(data_path, (json.dumps(document, indent=1) + "\n").encode("utf-8"))
    result = {
        "image": image_path,
        "metadata": data_path,
        "size": [int(atlas.shape[1]), int(atlas.shape[0])],
        "cell": cell,
        "frames": len(frames),
        "clips": [{"name": item["name"], "loop": item["loop"]} for item in clips],
        "palette": document["pixel_art"]["palette"],
        "checks": checks,
        "sha256": hashlib.sha256(picture).hexdigest(),
        "notes": [],
    }
    if palette is not None and len(palette) > 64:
        result["palette"] = result["palette"][:64]
        result["notes"].append(
            f"the palette has {len(palette)} colours; the first 64 are listed here, all are in the JSON"
        )
    if wanted["preview"]:
        result["preview"] = make_preview(wanted, atlas, movie)
    return result


def make_preview(wanted, atlas, movie):
    spec = wanted["preview"]
    shown = {}
    if spec["path"] or spec["inline"]:
        sheet, scale = preview_picture(atlas, spec["scale"])
        data = png_bytes(sheet)
        shown = {"path": spec["path"], "scale": scale, "size": [int(sheet.shape[1]), int(sheet.shape[0])]}
        if spec["path"]:
            os.makedirs(os.path.dirname(spec["path"]), exist_ok=True)
            write_atomic(spec["path"], data)
        if spec["inline"]:
            if len(data) <= INLINE_MAX_BYTES:
                shown["png_base64"] = base64.b64encode(data).decode("ascii")
            else:
                shown["inline_skipped"] = f"the picture is {len(data)} bytes, over {INLINE_MAX_BYTES}; lower the scale"
    if movie is not None:
        os.makedirs(os.path.dirname(spec["animation"]), exist_ok=True)
        write_atomic(spec["animation"], movie[0])
        shown["animation"] = movie[1]
    return shown


def build_animation(spec, atlas, document):
    """The animated preview's bytes and its description, made before anything is written so a refusal leaves no files."""
    clips = {clip["name"]: clip for clip in document["clips"]}
    name = spec["clip"] or document["clips"][0]["name"]
    if name not in clips:
        raise ValueError(f"'preview.clip' names no clip in this atlas; it has: {', '.join(clips)}")
    pictures, delays, loops = clip_pictures(document, atlas, name)
    shown_frames, scale = [], 1
    for picture in pictures:
        shown, scale = preview_picture(picture, spec["scale"])
        shown_frames.append(shown)
    data = apng_bytes(shown_frames, delays, 0 if loops else 1)
    if len(data) > ANIMATION_MAX_BYTES:
        raise ValueError(
            f"the animated preview would be {len(data)} bytes, over {ANIMATION_MAX_BYTES}; lower the scale"
        )
    return data, {
        "path": spec["animation"],
        "clip": name,
        "frames": len(pictures),
        "directions": [direction["name"] for direction in clips[name]["directions"]],
        "loop": bool(loops),
        "scale": scale,
        "size": [int(shown_frames[0].shape[1]), int(shown_frames[0].shape[0])],
        "bytes": len(data),
    }


try:
    __result__ = sprite_atlas(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
