"""Validation, pixels, files and a render studio shared by the recipes that make pictures of assets."""

import contextlib
import hashlib
import json
import math
import os
import shutil
import struct
import tempfile
import zlib

import numpy as np

try:
    import bpy
except ImportError:  # the pixel work needs only numpy, so it also runs outside Blender
    bpy = None

DITHER_AMOUNT = 24  # RGB levels the ordered pattern moves a pixel before it is matched to the palette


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


# --- palettes and moving pictures


def to_hex(color):
    return "#{:02x}{:02x}{:02x}".format(*(int(value) for value in color))


def from_hex(text):
    return tuple(int(text[index : index + 2], 16) for index in (1, 3, 5))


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


# --- scene changes that are put back


class Scope:
    """Remembers what it changes so every setting can be put back, in reverse order, even after an error."""

    def __init__(self):
        self.saved = []

    def put(self, owner, attribute, value):
        self.saved.append((owner, attribute, getattr(owner, attribute)))
        setattr(owner, attribute, value)

    def put_if(self, owner, attribute, value):
        if hasattr(owner, attribute):
            self.put(owner, attribute, value)

    def keep(self, owner, *attributes):
        """Remember values that setting another one changes too: a file format resets the colour depth, for one."""
        self.saved += [(owner, attribute, getattr(owner, attribute)) for attribute in attributes]

    def undo(self):
        for owner, attribute, before in reversed(self.saved):
            with contextlib.suppress(Exception):
                setattr(owner, attribute, before)
        self.saved.clear()


def remove_created(created):
    for kind, item in reversed(created):
        with contextlib.suppress(Exception):
            if kind == "object":
                bpy.data.objects.remove(item, do_unlink=True)
            elif kind == "light":
                bpy.data.lights.remove(item)
            elif kind == "world":
                bpy.data.worlds.remove(item)
            elif kind == "camera":
                bpy.data.cameras.remove(item)


# --- the studio: subjects, camera, lights and linear pictures

DRAWN = {"MESH", "CURVE", "SURFACE", "FONT", "META", "CURVES", "POINTCLOUD", "VOLUME", "GREASEPENCIL", "GPENCIL"}
# Lamps in camera space: (direction the light travels, strength, angle, colour), and the ambient level.
STUDIO_LIGHTS = {
    "studio": (
        [
            ((0.55, -0.60, -0.70), 2.1, 0.35, (1.0, 0.97, 0.92)),
            ((-0.80, -0.10, -0.45), 0.6, 0.6, (0.85, 0.92, 1.0)),
            ((-0.35, -0.55, 0.75), 2.0, 0.3, (1.0, 1.0, 1.0)),
        ],
        0.30,
    ),
    "dramatic": (
        [
            ((0.80, -0.55, -0.35), 3.6, 0.15, (1.0, 0.88, 0.72)),
            ((-0.70, -0.20, 0.70), 4.0, 0.2, (0.55, 0.72, 1.0)),
        ],
        0.10,
    ),
    "flat": ([], 1.0),
}


def subject_objects(name):
    """A collection's objects, or an object with its children and the meshes its armature deforms, sorted by name."""
    collection, obj = bpy.data.collections.get(name), bpy.data.objects.get(name)
    if collection is None and obj is None:
        raise ValueError(f"No collection or object named {name!r}")
    members = list(collection.all_objects) if obj is None else [obj, *obj.children_recursive]
    chosen = {item.name: item for item in members}
    rigs = [item for item in members if item.type == "ARMATURE"]
    for candidate in bpy.context.scene.objects:
        if any(modifier.type == "ARMATURE" and modifier.object in rigs for modifier in candidate.modifiers):
            chosen.setdefault(candidate.name, candidate)
    objects = [chosen[key] for key in sorted(chosen)]
    drawn = [item for item in objects if item.type in DRAWN]
    if not drawn:
        raise ValueError(f"{name!r} has nothing that renders: it needs a mesh, curve or similar object")
    layer = set(bpy.context.view_layer.objects.keys())
    if hidden := [item.name for item in drawn if item.name not in layer]:
        raise ValueError(f"These are in a collection excluded from the view layer: {', '.join(hidden[:5])}")
    return objects


def subject_points(objects):
    """World positions the evaluated objects and what they instance reach: vertices of meshes, box corners of the rest."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    names, parts = {item.name for item in objects}, []
    for instance in depsgraph.object_instances:
        owner = instance.parent if instance.is_instance else instance.object
        item = instance.object
        if owner is None or owner.original.name not in names or item.type not in DRAWN or item.hide_render:
            continue
        matrix = np.array(instance.matrix_world, dtype=np.float64)
        if item.type == "MESH" and len(item.data.vertices):
            points = np.empty(len(item.data.vertices) * 3, dtype=np.float32)
            item.data.vertices.foreach_get("co", points)
            points = points.reshape(-1, 3).astype(np.float64)
        elif item.type == "MESH":
            continue
        else:
            points = np.array([list(corner) for corner in item.bound_box], dtype=np.float64)
        parts.append(points @ matrix[:3, :3].T + matrix[:3, 3])
    return np.concatenate(parts) if parts else np.zeros((0, 3))


def view_axes(azimuth, elevation, roll=0.0):
    """Right, up and toward-the-camera axes of a view. Azimuth 0 sees the front (-Y side); 90 sees the +X side."""
    a, e, r = (math.radians(value) for value in (azimuth, elevation, roll))
    back = np.array([math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)])
    right = np.array([math.cos(a), math.sin(a), 0.0])
    up = np.cross(back, right)
    return right * math.cos(r) + up * math.sin(r), up * math.cos(r) - right * math.sin(r), back


class Studio:
    """An orthographic camera and view-fixed lights around some objects. `close` puts the scene back as it was."""

    def __init__(self, objects, samples, lighting, transparent=True):
        self.scene, self.scope, self.created = bpy.context.scene, Scope(), []
        self.frame = (self.scene.frame_current, self.scene.frame_subframe)
        self.lamps = []
        self.folder = tempfile.mkdtemp(prefix="blender-mcp-studio-")
        try:
            self._build(objects, samples, lighting, transparent)
        except BaseException:
            self.close()
            raise

    def _build(self, objects, samples, lighting, transparent):
        scene, put = self.scene, self.scope.put
        keep = {item.name for item in objects}
        for item in scene.objects:
            inside = item.name in keep and (item.type != "LIGHT" or lighting == "scene")
            if not inside and not (lighting == "scene" and item.type == "LIGHT") and not item.hide_render:
                put(item, "hide_render", True)
        render, picture, view, cycles = scene.render, scene.render.image_settings, scene.view_settings, scene.cycles
        put(render, "engine", "CYCLES")
        put(render, "resolution_percentage", 100)
        put(render, "film_transparent", transparent)
        put(render, "resolution_x", render.resolution_x)
        put(render, "resolution_y", render.resolution_y)
        for name, value in (
            ("pixel_aspect_x", 1.0),
            ("pixel_aspect_y", 1.0),
            ("dither_intensity", 0.0),
            ("use_motion_blur", False),
            ("use_border", False),
            ("use_stamp", False),
            ("use_compositing", False),
            ("use_sequencer", False),
        ):
            self.scope.put_if(render, name, value)
        self.scope.keep(picture, "color_depth", "color_mode")
        put(picture, "file_format", "OPEN_EXR")  # linear light, so alpha and glow are handled here, not by a PNG writer
        put(picture, "color_mode", "RGBA")
        put(picture, "color_depth", "32")
        put(view, "view_transform", "Standard")
        put(view, "exposure", 0.0)
        put(view, "gamma", 1.0)
        put(cycles, "samples", samples)
        put(cycles, "use_denoising", False)
        put(cycles, "device", "CPU")
        for name, value in (
            ("use_adaptive_sampling", False),
            ("seed", 0),
            ("use_animated_seed", False),
            ("film_exposure", 1.0),
            ("transparent_max_bounces", 64),
        ):
            self.scope.put_if(cycles, name, value)
        if lighting != "scene":
            lamps, ambient = STUDIO_LIGHTS[lighting]
            world = bpy.data.worlds.new("StudioWorld")
            self.created.append(("world", world))
            world.use_nodes = True
            for node in world.node_tree.nodes:
                if node.type == "BACKGROUND":
                    node.inputs[0].default_value = (ambient, ambient, ambient, 1.0)
                    node.inputs[1].default_value = 1.0
            put(scene, "world", world)
            for toward, energy, angle, color in lamps:
                data = bpy.data.lights.new("StudioSun", "SUN")
                self.created.append(("light", data))
                data.energy, data.angle, data.color = energy, angle, color
                lamp = bpy.data.objects.new("StudioSun", data)
                self.created.append(("object", lamp))
                scene.collection.objects.link(lamp)
                self.lamps.append((lamp, toward))
        data = bpy.data.cameras.new("StudioCamera")
        self.created.append(("camera", data))
        data.type = "ORTHO"
        data.sensor_fit = "AUTO"
        self.camera = bpy.data.objects.new("StudioCamera", data)
        self.created.append(("object", self.camera))
        scene.collection.objects.link(self.camera)
        put(scene, "camera", self.camera)

    def aim(self, center, axes, width_units, reach, size):
        """Look at `center` along `axes`, showing `width_units` across the longer side of the picture."""
        from mathutils import Matrix, Vector

        right, up, back = (Vector(axis.tolist()) for axis in axes)
        rotation = Matrix((right, up, back)).transposed()
        placed = rotation.to_4x4()
        distance = max(1.0, reach * 3)
        placed.translation = Vector([float(value) for value in center]) + back * distance
        self.camera.matrix_world = placed
        self.camera.data.ortho_scale = max(1e-6, width_units)
        self.camera.data.clip_start, self.camera.data.clip_end = distance * 0.01, distance * 3
        self.scene.render.resolution_x, self.scene.render.resolution_y = size
        for lamp, toward in self.lamps:
            lamp.matrix_world = (rotation @ Vector(toward)).to_track_quat("-Z", "Y").to_matrix().to_4x4()

    def shoot(self):
        """Render, and return linear light with premultiplied alpha, (h, w, 4) float32, top row first."""
        path = os.path.join(self.folder, "shot.exr")
        mcp_render_image()
        bpy.data.images["Render Result"].save_render(path, scene=self.scene)
        image = bpy.data.images.load(path, check_existing=False)
        try:
            width, height = image.size
            flat = np.empty(width * height * 4, dtype=np.float32)
            image.pixels.foreach_get(flat)
            return np.nan_to_num(flat.reshape(height, width, 4)[::-1], nan=0.0, posinf=0.0, neginf=0.0)
        finally:
            bpy.data.images.remove(image)
            os.unlink(path)

    def close(self):
        self.scope.undo()
        self.scene.frame_set(self.frame[0], subframe=self.frame[1])
        remove_created(self.created)
        shutil.rmtree(self.folder, ignore_errors=True)


def srgb_encode(linear):
    value = np.clip(linear, 0.0, 1.0)
    return np.where(value <= 0.0031308, value * 12.92, 1.055 * np.power(value, 1 / 2.4) - 0.055)


def straight_rgba(shot, keep_glow=False):
    """8-bit straight-alpha sRGB from a linear premultiplied picture. keep_glow raises alpha to hold light without cover."""
    alpha = np.clip(shot[..., 3], 0.0, 1.0)
    if keep_glow:
        alpha = np.maximum(alpha, np.clip(shot[..., :3].max(axis=2), 0.0, 1.0))
    color = np.divide(shot[..., :3], alpha[..., None], out=np.zeros_like(shot[..., :3]), where=alpha[..., None] > 1e-5)
    out = np.concatenate([srgb_encode(color), alpha[..., None]], axis=2)
    out = np.rint(out * 255).astype(np.uint8)
    out[out[..., 3] == 0] = 0
    return out


def edges_touched(rgba, threshold=16):
    solid = rgba[..., 3] >= threshold
    sides = {"left": solid[:, 0], "right": solid[:, -1], "top": solid[0], "bottom": solid[-1]}
    return [side for side, line in sides.items() if line.any()]


def over(front, back):
    """Straight-alpha 8-bit `front` over an opaque 8-bit RGB `back`, as RGB."""
    alpha = front[..., 3:4].astype(np.float32) / 255
    return np.rint(front[..., :3] * alpha + back[..., :3] * (1 - alpha)).astype(np.uint8)


def opaque(rgb):
    return np.concatenate([rgb, np.full((*rgb.shape[:2], 1), 255, dtype=np.uint8)], axis=2)


# --- fingerprints of what a scene holds


def rounded(value, digits=5):
    """Plain, order-stable data for a digest: floats rounded (never -0.0), vectors as lists, pointers dropped."""
    if isinstance(value, float):
        return round(value, digits) + 0.0
    if isinstance(value, (bool, int, str)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(key): rounded(value[key], digits) for key in sorted(value, key=str)}
    if hasattr(value, "name") and hasattr(value, "bl_rna"):
        return f"{type(value).__name__}:{value.name}"
    try:
        return [rounded(item, digits) for item in value]
    except TypeError:
        return None


def digest_of(value):
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def settings_of(item, skip=()):
    """The editable plain settings of a node or modifier, and the names of what it points at."""
    found = {}
    for prop in item.bl_rna.properties:
        if prop.identifier in skip or prop.identifier == "rna_type":
            continue
        if prop.type == "POINTER":
            target = getattr(item, prop.identifier, None)
            if isinstance(target, bpy.types.ID):
                found[prop.identifier] = rounded(target)
        elif not prop.is_readonly and prop.type in {"BOOLEAN", "INT", "FLOAT", "STRING", "ENUM"}:
            value = getattr(item, prop.identifier)
            found[prop.identifier] = sorted(value) if isinstance(value, set) else rounded(value)
    return found


def array_digest(*arrays):
    digest = hashlib.sha256()
    for array in arrays:
        array = np.ascontiguousarray(array)
        if array.dtype.kind == "f":
            array = np.round(array.astype(np.float64), 5) + 0.0
        digest.update(f"{array.dtype.str}{array.shape}".encode())
        digest.update(array.tobytes())
    return digest.hexdigest()[:32]


def read_array(items, attribute, dtype, width=1):
    out = np.empty(len(items) * width, dtype=dtype)
    items.foreach_get(attribute, out)
    return out


def mesh_hashes(mesh):
    """(geometry, uv or None): positions, faces, face materials and shape keys; then every UV map. Before modifiers."""
    parts = [
        read_array(mesh.vertices, "co", np.float32, 3),
        read_array(mesh.edges, "vertices", np.int32, 2),
        read_array(mesh.loops, "vertex_index", np.int32),
        read_array(mesh.polygons, "loop_total", np.int32),
        read_array(mesh.polygons, "material_index", np.int32),
    ]
    if mesh.shape_keys:
        parts += [read_array(block.data, "co", np.float32, 3) for block in mesh.shape_keys.key_blocks]
    layers = sorted(mesh.uv_layers, key=lambda layer: layer.name)
    uv = array_digest(*[read_array(layer.data, "uv", np.float32, 2) for layer in layers]) if layers else None
    return array_digest(*parts), uv


def image_hash(image):
    """A digest of an image's content: its packed or external file, else its pixels. None when it cannot be read."""
    if image.packed_file:
        return hashlib.sha256(bytes(image.packed_file.data)).hexdigest()[:32]
    if image.source == "GENERATED" and not image.is_dirty:
        kept = (image.generated_type, list(image.size), rounded(image.generated_color))
        return digest_of([str(kept[0]), kept[1], kept[2]])
    path = bpy.path.abspath(image.filepath, library=image.library)
    if image.source in {"FILE", "TILED", "SEQUENCE", "MOVIE"} and not image.is_dirty:
        return sha256_file(path)[:32] if path and os.path.isfile(path) else None
    if not image.has_data or not image.size[0]:
        return None
    return array_digest(read_array_pixels(image))


def read_array_pixels(image):
    flat = np.empty(image.size[0] * image.size[1] * image.channels, dtype=np.float32)
    image.pixels.foreach_get(flat)
    return flat


def tree_data(tree, images, seen=()):
    """What a node tree computes: node types, settings, unlinked inputs, ramps, curves, groups and links."""
    layout = set(bpy.types.Node.bl_rna.properties.keys())
    nodes = []
    for node in sorted(tree.nodes, key=lambda item: item.name):
        if node.bl_idname in {"NodeFrame", "NodeReroute"}:
            continue
        entry = [node.name, node.bl_idname, settings_of(node, layout), bool(node.mute)]
        entry.append(
            [
                [socket.identifier, rounded(getattr(socket, "default_value", None))]
                for socket in node.inputs
                if not socket.is_linked
            ]
        )
        if node.bl_idname in {"ShaderNodeValue", "ShaderNodeRGB"}:
            entry.append(rounded(node.outputs[0].default_value))
        if ramp := getattr(node, "color_ramp", None):
            entry.append([ramp.interpolation, [[rounded(s.position), rounded(s.color)] for s in ramp.elements]])
        if curves := getattr(getattr(node, "mapping", None), "curves", None):
            entry.append([[rounded(point.location) for point in curve.points] for curve in curves])
        if image := getattr(node, "image", None):
            images[image.name] = image
            entry.append(image_hash(image))
        group = getattr(node, "node_tree", None)
        if group is not None and group.name not in seen:
            entry.append(tree_data(group, images, (*seen, group.name)))
        nodes.append(entry)
    links = sorted(
        [link.from_node.name, link.from_socket.identifier, link.to_node.name, link.to_socket.identifier]
        for link in tree.links
        if link.from_node and link.to_node
    )
    return [nodes, links]


def material_hash(material, images=None):
    images = {} if images is None else images
    if material.node_tree is None:
        return digest_of(rounded(material.diffuse_color))
    return digest_of(tree_data(material.node_tree, images))


def source_digest(objects):
    """One digest of the shape, pose and materials of some objects, to tell whether a picture of them is out of date."""
    records, materials = [], {}
    depsgraph = bpy.context.evaluated_depsgraph_get()
    for item in objects:
        record = [item.name, item.type, rounded([list(row) for row in item.matrix_world], 4)]
        if item.type in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
            evaluated = item.evaluated_get(depsgraph)
            mesh = evaluated.to_mesh()
            if mesh is not None:
                record.append(mesh_hashes(mesh))
                evaluated.to_mesh_clear()
        for slot in item.material_slots:
            if slot.material:
                materials.setdefault(slot.material.name, material_hash(slot.material))
        records.append(record)
    return digest_of([records, materials])
