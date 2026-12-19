"""Validation and file operations shared by sprite rendering and atlas packing."""

import contextlib
import hashlib
import math
import os
import struct
import tempfile
import zlib

import numpy as np


def checked_path(path):
    """The standalone NumPy atlas builder runs without a Blender file policy."""
    if "mcp_output_path" in globals():
        return mcp_output_path(path, create_dirs=False)
    return os.path.realpath(path)


def check_outputs(paths, sources=()):
    """Check all targets before rendering or publishing, including previews."""
    used = {os.path.normcase(os.path.realpath(path)) for path in sources}
    for path in paths:
        if path is None:
            continue
        target = os.path.normcase(checked_path(path))
        if target in used:
            raise ValueError(f"Output paths must be distinct from each other and the sources: {path}")
        if os.path.isdir(path):
            raise ValueError(f"An output file is a directory: {path}")
        used.add(target)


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


def png_bytes(rgba):
    """Encode an (h, w, 4) uint8 array as a PNG. The same array always gives the same bytes."""
    height, width = rgba.shape[:2]
    rows = np.concatenate([np.zeros((height, 1), dtype=np.uint8), rgba.reshape(height, width * 4)], axis=1)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    body = zlib.compress(rows.tobytes(), 9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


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


def blender_rgba(bpy, path):
    """An 8-bit RGBA picture as an (h, w, 4) uint8 array, top row first, exactly as stored."""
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
