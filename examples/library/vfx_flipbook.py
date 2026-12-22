# mcp:include _shared/sprite_io.py
"""Render an animated effect into a flipbook: a grid of frames in one PNG, JSON for the engine and a moving preview.

The effect is either objects of the scene or a built-in preset. One orthographic camera covers everything the effect
reaches in any sampled frame, so nothing is reframed while it plays.

Args:
    output_dir (str): Folder for <name>.png, <name>.json and <name>_preview.png. Required
    objects (list[str]): Animated objects or collections to render. Give this or preset
    preset (str): explosion, fire, magic or smoke: a generated effect, removed again after rendering
    color (str): "#rrggbb" of the magic preset. Default: "#58b8ff"
    seed (int): Variation of the preset. Default: 0
    name (str): File name start. Default: the preset, or flipbook
    frames (int): Pictures in the flipbook, 2 to 256. Default: 16. With objects they are spread evenly over the range
    frame_start, frame_end (int): Range of the scene to sample (objects only). Default: the scene's range
    loop (bool): The effect repeats, so the last picture leads into the first. A looping range leaves out frame_end when
        spreading, because it equals the first frame. Default: true for fire and magic, else false
    size (list[int]): [width, height] of one picture, 16 to 1024. Default: [128, 128]
    columns (int): Pictures per row. Default: about square
    margin (float): Free border as a share of the picture, 0 to 0.4. Default: 0.06
    azimuth, elevation (float): View in degrees; azimuth 0 sees the front (-Y). Default: 0, 0
    lighting (str): studio, dramatic, flat or scene (objects only). Default: studio
    alpha (str): straight (blend normally; glow becomes opacity) or premultiplied (blend One, OneMinusSrcAlpha; glow
        keeps its light without covering what is behind). Default: straight
    fps (float): Playback rate written to the JSON, 1 to 120. Default: 24 for presets, else the scene's
    samples (int): Cycles samples, 1 to 1024. Default: 16
    max_size (int): Largest atlas side, 64 to 8192. Default: 4096
    on_exists (str): error or replace. Default: error

Result:
    image, metadata and preview (paths), size, cell, grid [columns, rows], frames (count), loop, alpha, source_digest,
    checks (ok, empty, clipped, seam) and notes. seam compares the step from the last picture to the first with the
    usual step between pictures: ratio near 1 is seamless. ok needs no clipped picture, no empty picture between
    visible ones, and for a loop a seam ratio of at most 2.

Presets are textured cards that face the camera, not simulations. The same request gives the same bytes. The scene is
put back as it was. Invalid input returns {"recipe_error": reason} and writes nothing.
"""

import json
import math
import os
import random
import re

import bpy
import numpy as np

FORMAT = "blender-mcp-flipbook/1"
PRESETS = {"explosion": False, "fire": True, "magic": True, "smoke": False}  # name -> loops
SEAM_LIMIT = 2.0
MAX_PIXELS = 100_000_000
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
HEX = re.compile(r"#[0-9a-fA-F]{6}$")
KNOWN = {
    "output_dir",
    "objects",
    "preset",
    "color",
    "seed",
    "name",
    "frames",
    "frame_start",
    "frame_end",
    "loop",
    "size",
    "columns",
    "margin",
    "azimuth",
    "elevation",
    "lighting",
    "alpha",
    "fps",
    "samples",
    "max_size",
    "on_exists",
}


def read_arguments(args):
    if unknown := sorted(set(args) - KNOWN):
        raise ValueError(f"Unknown argument: {unknown[0]}")
    output = args.get("output_dir")
    if not isinstance(output, str) or not os.path.isabs(output):
        raise ValueError("'output_dir' must be an absolute folder path")
    preset, names = args.get("preset"), args.get("objects")
    if (preset is None) == (names is None):
        raise ValueError("Give either 'preset' or 'objects'")
    if preset is not None and preset not in PRESETS:
        raise ValueError(f"'preset' must be one of {', '.join(PRESETS)}")
    if names is not None and (not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names)):
        raise ValueError("'objects' must list object or collection names")
    if preset and (misplaced := [key for key in ("frame_start", "frame_end") if args.get(key) is not None]):
        raise ValueError(f"'{misplaced[0]}' applies to 'objects', not to a preset")
    if args.get("color") is not None:
        if preset != "magic":
            raise ValueError("'color' applies to the magic preset")
        if not isinstance(args["color"], str) or not HEX.match(args["color"]):
            raise ValueError("'color' must be #rrggbb")
    name = args.get("name", preset or "flipbook")
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError("'name' must be 1 to 48 letters, digits, '_' or '-'")
    size = args.get("size", [128, 128])
    if not isinstance(size, list) or len(size) != 2:
        raise ValueError("'size' must be [width, height]")
    loop = args.get("loop", PRESETS.get(preset, False))
    if not isinstance(loop, bool):
        raise ValueError("'loop' must be true or false")
    if preset and loop != PRESETS[preset]:
        raise ValueError(f"The {preset} preset {'always loops' if PRESETS[preset] else 'plays once and cannot loop'}")
    for key, options in (
        ("lighting", ("studio", "dramatic", "flat", "scene")),
        ("alpha", ("straight", "premultiplied")),
        ("on_exists", ("error", "replace")),
    ):
        if args.get(key) is not None and args[key] not in options:
            raise ValueError(f"'{key}' must be one of {', '.join(options)}")
    scene = bpy.context.scene
    count = whole(args.get("frames", 16), "frames", 2, 256)
    start = whole(args.get("frame_start", scene.frame_start), "frame_start", -99999, 999999)
    end = whole(args.get("frame_end", scene.frame_end), "frame_end", -99999, 999999)
    if not preset and end <= start:
        raise ValueError("'frame_end' must be after 'frame_start'")
    size = [whole(value, f"size[{i}]", 16, 1024) for i, value in enumerate(size)]
    columns = whole(args.get("columns", math.ceil(math.sqrt(count))), "columns", 1, 256)
    columns = min(columns, count)
    rows = math.ceil(count / columns)
    largest = whole(args.get("max_size", 4096), "max_size", 64, 8192)
    atlas = [columns * size[0], rows * size[1]]
    if max(atlas) > largest or atlas[0] * atlas[1] > MAX_PIXELS:
        raise ValueError(f"The atlas would be {atlas[0]}x{atlas[1]}, over the limit; use fewer or smaller pictures")
    return {
        "output": checked_path(output),
        "preset": preset,
        "names": names,
        "color": from_hex(args.get("color") or "#58b8ff"),
        "seed": whole(args.get("seed", 0), "seed", 0, 2**31 - 1),
        "name": name,
        "count": count,
        # A loop's last frame shows the same as its first, so an even spread stops one step short of it.
        "times": [start + (end - start) * i / (count if loop else count - 1) for i in range(count)],
        "loop": loop,
        "size": size,
        "columns": columns,
        "rows": rows,
        "atlas": atlas,
        "margin": number(args.get("margin", 0.06), "margin", 0, 0.4),
        "azimuth": number(args.get("azimuth", 0), "azimuth", -360, 360),
        "elevation": number(args.get("elevation", 0), "elevation", -89, 89),
        "lighting": args.get("lighting", "studio"),
        "alpha": args.get("alpha", "straight"),
        "fps": number(args.get("fps", 24 if preset else scene.render.fps / scene.render.fps_base), "fps", 1, 120),
        "samples": whole(args.get("samples", 16), "samples", 1, 1024),
        "replace": args.get("on_exists", "error") == "replace",
    }


# --- presets: cards with one procedural material; each card's object colour carries (heat, opacity, noise time)


def card_material(name, ramp, glow, additive, edge):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()

    def node(kind, **settings):
        made = tree.nodes.new(kind)
        for key, value in settings.items():
            setattr(made, key, value)
        return made

    def math_node(operation, first, second):
        made = node("ShaderNodeMath", operation=operation)
        for socket, value in zip(made.inputs, (first, second), strict=False):
            if isinstance(value, (int, float)):
                socket.default_value = value
            else:
                tree.links.new(value, socket)
        return made.outputs[0]

    place, info = node("ShaderNodeTexCoord"), node("ShaderNodeObjectInfo")
    split = node("ShaderNodeSeparateColor")
    tree.links.new(info.outputs["Color"], split.inputs[0])
    heat, opacity, time = split.outputs[0], split.outputs[1], split.outputs[2]
    noise = node("ShaderNodeTexNoise", noise_dimensions="4D")
    noise.inputs["Scale"].default_value = 1.7
    noise.inputs["Detail"].default_value = 4.0
    noise.inputs["Roughness"].default_value = 0.6
    tree.links.new(place.outputs["Object"], noise.inputs["Vector"])
    tree.links.new(math_node("MULTIPLY", time, 60.0), noise.inputs["W"])
    distance = node("ShaderNodeVectorMath", operation="LENGTH")
    tree.links.new(place.outputs["Object"], distance.inputs[0])
    lumps = math_node("MULTIPLY", math_node("SUBTRACT", noise.outputs[0], 0.5), edge)
    body = math_node("ADD", math_node("SUBTRACT", 0.72, distance.outputs["Value"]), lumps)
    mask = node("ShaderNodeMapRange", interpolation_type="SMOOTHSTEP")
    tree.links.new(body, mask.inputs["Value"])
    mask.inputs["From Min"].default_value, mask.inputs["From Max"].default_value = 0.0, 0.32
    covered = math_node("MULTIPLY", mask.outputs[0], opacity)
    inner = math_node("ADD", math_node("MULTIPLY", body, 0.7), 0.35)
    warm = math_node("MULTIPLY", heat, inner)
    # Cool parts are smoke: shade them as if lit from the upper left.
    split_place = node("ShaderNodeSeparateXYZ")
    tree.links.new(place.outputs["Object"], split_place.inputs[0])
    lean = math_node("SUBTRACT", split_place.outputs[1], math_node("MULTIPLY", split_place.outputs[0], 0.6))
    shade = math_node(
        "ADD", math_node("MULTIPLY", lean, 0.32), math_node("ADD", 0.72, math_node("MULTIPLY", lumps, 0.6))
    )
    colors = node("ShaderNodeValToRGB")
    stops = colors.color_ramp.elements
    while len(stops) < len(ramp):
        stops.new(1.0)
    for stop, (position, color) in zip(stops, ramp, strict=True):
        stop.position, stop.color = position, (*color, 1.0)
    tree.links.new(warm, colors.inputs[0])
    hot = math_node("MULTIPLY", warm, glow)
    strength = math_node("ADD", hot, shade if not additive else 0.4)
    emission = node("ShaderNodeEmission")
    tree.links.new(colors.outputs[0], emission.inputs["Color"])
    clear, output = node("ShaderNodeBsdfTransparent"), node("ShaderNodeOutputMaterial")
    if additive:
        tree.links.new(math_node("MULTIPLY", strength, covered), emission.inputs["Strength"])
        blend = node("ShaderNodeAddShader")
        tree.links.new(clear.outputs[0], blend.inputs[0])
        tree.links.new(emission.outputs[0], blend.inputs[1])
    else:
        tree.links.new(strength, emission.inputs["Strength"])
        blend = node("ShaderNodeMixShader")
        tree.links.new(covered, blend.inputs[0])
        tree.links.new(clear.outputs[0], blend.inputs[1])
        tree.links.new(emission.outputs[0], blend.inputs[2])
    tree.links.new(blend.outputs[0], output.inputs["Surface"])
    return material


FIRE = [
    (0.0, (0.035, 0.032, 0.036)),
    (0.22, (0.10, 0.035, 0.02)),
    (0.38, (0.75, 0.07, 0.008)),
    (0.58, (1.0, 0.30, 0.02)),
    (0.80, (1.0, 0.72, 0.18)),
]
SMOKE = [(0.0, (0.55, 0.56, 0.60)), (1.0, (0.75, 0.75, 0.78))]


class Effect:
    """Cards of a preset. `pose(t)` places them for time t in [0, 1); a looping preset is periodic in t."""

    def __init__(self, wanted, axes):
        self.kind, self.axes = wanted["preset"], axes
        self.random = random.Random(f"{wanted['preset']}:{wanted['seed']}")
        self.objects, self.meshes, self.materials, self.cards = [], [], [], []
        tint = tuple(((value / 255) ** 2.2) for value in wanted["color"])
        pale = tuple(0.45 + 0.55 * value for value in tint)
        try:
            if self.kind == "magic":
                ramp = [(0.0, tuple(v * 0.25 for v in tint)), (0.4, tint), (0.85, pale)]
                self.puff = self._material(ramp, 2.0, True, 1.0)
                self.spark = self._material([(0.0, tint), (0.5, tint), (1.0, pale)], 1.6, True, 0.0)
            elif self.kind == "smoke":
                self.puff = self._material(SMOKE, 0.0, False, 1.1)
                self.spark = self.puff
            else:
                self.puff = self._material(FIRE, 3.2, False, 1.25)
                self.spark = self._material([(0.0, (1.0, 0.25, 0.02)), (0.7, (1.0, 0.8, 0.35))], 9.0, True, 0.0)
            getattr(self, f"make_{self.kind}")()
        except BaseException:
            self.close()
            raise

    def _material(self, *settings):
        material = card_material(f"Flipbook_{self.kind}", *settings)
        self.materials.append(material)
        return material

    def card(self, material, motion):
        mesh = bpy.data.meshes.new("FlipbookCard")
        self.meshes.append(mesh)
        corners = [(-1.4, -1.4, 0), (1.4, -1.4, 0), (1.4, 1.4, 0), (-1.4, 1.4, 0)]
        mesh.from_pydata(corners, [], [(0, 1, 2, 3)])
        mesh.materials.append(material)
        obj = bpy.data.objects.new("FlipbookCard", mesh)
        self.objects.append(obj)
        bpy.context.scene.collection.objects.link(obj)
        self.cards.append((obj, motion))

    def pose(self, t):
        from mathutils import Matrix, Vector

        right, up, back = (Vector(axis.tolist()) for axis in self.axes)
        for index, (obj, motion) in enumerate(self.cards):
            x, y, scale_x, scale_y, turn, heat, opacity, time = motion(t)
            local = Matrix((right, up, back)).transposed().to_4x4()
            local.translation = right * x + up * y + back * (index * 0.004)
            grow = Matrix.Diagonal((max(scale_x, 1e-5), max(scale_y, 1e-5), 1.0, 1.0))
            obj.matrix_world = local @ Matrix.Rotation(turn, 4, "Z") @ grow
            obj.color = (max(0.0, heat), min(1.0, max(0.0, opacity)), time, 1.0)
        bpy.context.view_layer.update()

    def make_explosion(self):
        rng = self.random
        for index in range(20):
            angle, reach = rng.uniform(0, math.tau), rng.uniform(0.15, 1.0) ** 0.7
            size, spin, seed = rng.uniform(0.38, 0.62), rng.uniform(-1, 1), rng.random()
            late = rng.uniform(0, 0.12) if index else 0.0

            def puff(t, angle=angle, reach=reach, size=size, spin=spin, seed=seed, late=late):
                age = max(0.0, (t - late) / (1 - late))
                out = 1 - (1 - age) ** 3.2
                rise = 0.32 * age**1.6
                grow = size * (0.25 + 0.95 * out)
                heat = 1.9 * (1 - age) ** 2.0
                fade = min(1.0, age * 14) * (1 - smooth(0.55, 1.0, age))
                return (
                    math.cos(angle) * reach * out * 0.72,
                    math.sin(angle) * reach * out * 0.62 + rise,
                    grow,
                    grow,
                    angle + spin * age,
                    heat,
                    fade,
                    seed + age * 0.02,
                )

            self.card(self.puff, puff)
        for _ in range(26):
            angle, speed, size = rng.uniform(0, math.tau), rng.uniform(0.75, 1.15), rng.uniform(0.014, 0.026)
            life = rng.uniform(0.35, 0.75)

            def spark(t, angle=angle, speed=speed, size=size, life=life):
                age = min(1.0, t / life)
                out = speed * (1 - (1 - age) ** 2)
                x, y = math.cos(angle) * out, math.sin(angle) * out - 0.5 * age**2
                stretch = size * (1 + 7 * (1 - age))
                fade = min(1.0, age * 20) * (1 - age) ** 0.7 if t < life else 0.0
                heading = math.atan2(
                    math.sin(angle) * speed * (1 - age) - 0.5 * age, math.cos(angle) * speed * (1 - age)
                )
                return x, y, stretch, size, heading, 1.2 - age, fade, 0.5

            self.card(self.spark, spark)

    def make_fire(self):
        rng, count = self.random, 26
        for index in range(count):
            # Whole numbers of lives per loop keep every card periodic.
            lives, phase, seed = rng.choice((1, 1, 2)), (index + rng.random()) / count, rng.random()
            side, size, sway = rng.uniform(-0.26, 0.26), rng.uniform(0.30, 0.44), rng.uniform(-0.12, 0.12)

            def flame(t, lives=lives, phase=phase, seed=seed, side=side, size=size, sway=sway):
                age = (t * lives + phase) % 1.0
                narrow = 1 - 0.78 * age
                x = side * narrow + sway * math.sin(math.pi * 1.5 * age)
                fade = smooth(0, 0.12, age) * (1 - smooth(0.62, 1.0, age))
                grow = size * (0.55 + 0.6 * math.sin(math.pi * min(1.0, age * 1.1 + 0.15)))
                heat = 1.75 * (1 - age) ** 0.9 * (1 - 1.1 * abs(side))
                return x, 1.75 * age, grow * narrow + 0.05, grow * 1.35, 0.0, heat, fade, seed + age * 0.03

            self.card(self.puff, flame)
        for _ in range(12):
            phase, side, size = rng.random(), rng.uniform(-0.35, 0.35), rng.uniform(0.012, 0.022)

            def ember(t, phase=phase, side=side, size=size):
                age = (t + phase) % 1.0
                fade = smooth(0, 0.1, age) * (1 - smooth(0.6, 1.0, age))
                x = side * (1 + age * 0.6) + 0.07 * math.sin(math.tau * (age * 1.5 + phase))
                return x, 0.2 + 2.1 * age, size, size * 1.6, 0.0, 1.0, fade, 0.5

            self.card(self.spark, ember)

    def make_magic(self):
        rng = self.random

        def core(t):
            beat = 1 + 0.08 * math.sin(math.tau * t)
            around = math.tau * t
            return 0, 0, 0.46 * beat, 0.46 * beat, around, 1.15, 0.9, 0.3 + 0.012 * math.sin(around)

        self.card(self.puff, core)
        for arm in range(3):
            for step in range(40):
                lag = step / 40

                def trail(t, arm=arm, lag=lag):
                    turn = math.tau * (t + arm / 3 - lag * 0.42)
                    tilt = math.tau * arm / 3
                    x, y = 0.92 * math.cos(turn), 0.34 * math.sin(turn)
                    size = 0.15 * (1 - lag) + 0.03
                    x, y = x * math.cos(tilt) - y * math.sin(tilt), x * math.sin(tilt) + y * math.cos(tilt)
                    return x, y, size, size, 0.0, 1.5 - lag, 0.6 * (1 - lag) ** 1.6, 0.5

                self.card(self.spark, trail)
        for _ in range(26):
            phase, angle, size = rng.random(), rng.uniform(0, math.tau), rng.uniform(0.012, 0.03)
            reach = rng.uniform(0.65, 1.15)

            def mote(t, phase=phase, angle=angle, size=size, reach=reach):
                age = (t + phase) % 1.0
                out, turn = reach * (1 - age), angle + 2.2 * age  # drawn in, turning
                fade = smooth(0, 0.25, age) * (1 - smooth(0.8, 1.0, age))
                return math.cos(turn) * out, math.sin(turn) * out, size, size, 0.0, 1.0, fade, 0.5

            self.card(self.spark, mote)

    def make_smoke(self):
        rng = self.random
        for _ in range(16):
            angle, reach = rng.uniform(0, math.tau), rng.uniform(0.2, 1.0)
            size, seed, lift = rng.uniform(0.34, 0.56), rng.random(), rng.uniform(0.25, 0.65)

            def puff(t, angle=angle, reach=reach, size=size, seed=seed, lift=lift):
                out = 1 - (1 - t) ** 2.6
                grow = size * (0.3 + 0.9 * out)
                fade = min(1.0, t * 12) * (1 - smooth(0.3, 0.97, t)) * 0.9
                x, y = math.cos(angle) * reach * out * 0.8, 0.34 * math.sin(angle) * reach * out + lift * out * 0.8
                return x, y, grow, grow, angle + 0.5 * out, 0.0, fade, seed + 0.018 * t

            self.card(self.puff, puff)

    def close(self):
        for obj in self.objects:
            bpy.data.objects.remove(obj, do_unlink=True)
        for mesh in self.meshes:
            bpy.data.meshes.remove(mesh)
        for material in self.materials:
            bpy.data.materials.remove(material)


def smooth(low, high, value):
    x = min(1.0, max(0.0, (value - low) / (high - low)))
    return x * x * (3 - 2 * x)


# --- pictures


def encode(shot, alpha):
    """8-bit picture and the same picture as straight alpha, for the preview and the checks."""
    straight = straight_rgba(shot, keep_glow=True)
    if alpha == "straight":
        return straight, straight
    cover = np.rint(np.clip(shot[..., 3], 0, 1) * 255).astype(np.uint8)
    color = np.rint(straight[..., :3].astype(np.float64) * straight[..., 3:4] / 255).astype(np.uint8)
    return np.concatenate([color, cover[..., None]], axis=2), straight


def centre(picture):
    """The middle of what is visible, in pixels, or None for an empty picture."""
    weight = picture[..., 3].astype(np.float64)
    total = weight.sum()
    if not total:
        return None
    return (
        np.array([weight.sum(axis=0) @ np.arange(weight.shape[1]), weight.sum(axis=1) @ np.arange(weight.shape[0])])
        / total
    )


def seam(pictures):
    """How the step from the last picture to the first compares with the steps in between: in pixels that change, and
    in how far the middle of the effect jumps, since a small object that jumps far changes no more pixels than one that
    moves a little. ratio is the worse of the two."""
    flat = [picture[..., :3].astype(np.float32) * (picture[..., 3:4] / 255.0) for picture in pictures]
    middles = [centre(picture) for picture in pictures]

    def moved(first, second):
        return 0.0 if first is None or second is None else float(np.linalg.norm(first - second))

    steps = [float(np.abs(a - b).mean()) for a, b in zip(flat, flat[1:], strict=False)]
    jumps = [moved(a, b) for a, b in zip(middles, middles[1:], strict=False)]
    usual, last = float(np.median(steps)), float(np.abs(flat[-1] - flat[0]).mean())
    changed = last / usual if usual > 1e-6 else (0.0 if last <= 1e-6 else 999.0)
    travelled = moved(middles[-1], middles[0]) / max(float(np.median(jumps)), 1.5)
    return {
        "last_to_first": round(last, 4),
        "typical_step": round(usual, 4),
        "jump_px": round(moved(middles[-1], middles[0]), 2),
        "ratio": round(max(changed, travelled), 3),
    }


def judge(pictures, loop):
    visible = [bool((picture[..., 3] >= 8).any()) for picture in pictures]
    empty = [index for index, shown in enumerate(visible) if not shown]
    shown = [index for index, value in enumerate(visible) if value]
    gaps = [index for index in empty if loop or not shown or shown[0] < index < shown[-1]]
    clipped = [{"frame": i, "edges": edges} for i, picture in enumerate(pictures) if (edges := edges_touched(picture))]
    ends = seam(pictures)
    ok = not gaps and not clipped and (not loop or ends["ratio"] <= SEAM_LIMIT)
    return {"ok": ok, "empty": empty, "clipped": clipped, "seam": ends}


def bounds(point_sets, axes):
    flat = [np.stack([points @ axis for axis in axes], axis=1) for points in point_sets if len(points)]
    if not flat:
        raise ValueError("Nothing of the effect is visible in the sampled frames")
    return np.min([item.min(axis=0) for item in flat], axis=0), np.max([item.max(axis=0) for item in flat], axis=0)


def vfx_flipbook(args):
    wanted = read_arguments(args)
    scene = bpy.context.scene
    paths = {
        "image": os.path.join(wanted["output"], f"{wanted['name']}.png"),
        "metadata": os.path.join(wanted["output"], f"{wanted['name']}.json"),
        "preview": os.path.join(wanted["output"], f"{wanted['name']}_preview.png"),
    }
    check_outputs(paths.values())
    existing = [os.path.basename(path) for path in paths.values() if os.path.exists(path)]
    if existing and not wanted["replace"]:
        raise ValueError(f"{existing[0]} already exists: set on_exists to replace, or choose another name")
    objects = []
    for name in wanted["names"] or []:
        objects += [item for item in subject_objects(name) if item not in objects]
    mcp_check_render(*wanted["size"], 100, frames=wanted["count"])

    axes = view_axes(wanted["azimuth"], wanted["elevation"])
    before = (scene.frame_current, scene.frame_subframe)
    effect = studio = None
    try:
        if wanted["preset"]:
            effect = Effect(wanted, axes)
            objects = effect.objects

            def move(index):
                # A one-shot effect ends just before it is gone; a loop's steps are all equal.
                effect.pose(index / wanted["count"] if wanted["loop"] else (index + 0.5) / wanted["count"])

        else:

            def move(index):
                time = wanted["times"][index]
                scene.frame_set(math.floor(time), subframe=time - math.floor(time))

        reached = []
        for index in range(wanted["count"]):
            move(index)
            if effect:  # a card's corners are clear and its hidden cards reach nowhere
                for obj in objects:
                    if obj.color[1] > 0.01:
                        spread = np.array(obj.matrix_world, dtype=np.float64)
                        corners = np.array([[x, y, 0.0] for x in (-0.95, 0.95) for y in (-0.95, 0.95)])
                        reached.append(corners @ spread[:3, :3].T + spread[:3, 3])
            else:
                reached.append(subject_points(objects))
        low, high = bounds(reached, axes)
        middle, extent = (low + high) / 2, high - low
        width, height = wanted["size"]
        room = 1 - 2 * wanted["margin"]
        per_pixel = max(extent[0] / (width * room), extent[1] / (height * room), 1e-6)
        center = sum(axis * value for axis, value in zip(axes, middle, strict=True))
        reach = max(float(np.linalg.norm(extent)), per_pixel * max(width, height))
        move(0)
        digest = digest_of([wanted["preset"], wanted["seed"], wanted["color"]]) if effect else source_digest(objects)
        studio = Studio(objects, wanted["samples"], "flat" if effect else wanted["lighting"])
        shots = []
        for index in range(wanted["count"]):
            move(index)
            studio.aim(center, axes, per_pixel * max(width, height), reach, (width, height))
            shots.append(encode(studio.shoot(), wanted["alpha"]))
    finally:
        if studio:
            studio.close()
        if effect:
            effect.close()
        scene.frame_set(before[0], subframe=before[1])

    atlas = np.zeros((wanted["atlas"][1], wanted["atlas"][0], 4), dtype=np.uint8)
    records = []
    for index, (picture, _) in enumerate(shots):
        x, y = index % wanted["columns"] * width, index // wanted["columns"] * height
        atlas[y : y + height, x : x + width] = picture
        records.append(
            {"index": index, "rect": [x, y, width, height]}
            | ({} if effect else {"scene_frame": round(wanted["times"][index], 3)})
        )
    straight = [picture for _, picture in shots]
    checks = judge(straight, wanted["loop"])
    delay = 1000 / wanted["fps"]
    backdrop = np.full((height, width, 3), (38, 40, 48), dtype=np.uint8)
    movie = apng_bytes([opaque(over(picture, backdrop)) for picture in straight], [delay] * len(straight), 0)
    blend = {
        "straight": "SrcAlpha, OneMinusSrcAlpha",
        "premultiplied": "One, OneMinusSrcAlpha",
    }[wanted["alpha"]]
    grid = [wanted["columns"], wanted["rows"]]
    os.makedirs(wanted["output"], exist_ok=True)
    write_atomic(paths["image"], png_bytes(atlas))
    write_atomic(paths["preview"], movie)
    document = {
        "format": FORMAT,
        "recipe": "vfx-flipbook",
        "blender": bpy.app.version_string,
        "image": os.path.basename(paths["image"]),
        "image_sha256": sha256_file(paths["image"]),
        "size": wanted["atlas"],
        "cell": wanted["size"],
        "grid": grid,
        "frames": records,
        "fps": wanted["fps"],
        "duration_ms": round(delay * len(records), 3),
        "loop": wanted["loop"],
        "alpha": wanted["alpha"],
        "blend": blend,
        "world_size": [round(per_pixel * width, 5), round(per_pixel * height, 5)],
        "source": {
            "preset": wanted["preset"],
            "seed": wanted["seed"] if effect else None,
            "objects": wanted["names"],
            "digest": digest,
        },
        "checks": checks,
    }
    write_atomic(paths["metadata"], (json.dumps(document, indent=1) + "\n").encode())
    notes = []
    if wanted["loop"] and checks["seam"]["ratio"] > SEAM_LIMIT:
        notes.append("The last picture does not lead into the first; check the range, or set loop to false")
    if checks["clipped"]:
        notes.append("Some pictures touch the edge; raise margin")
    return {
        **paths,
        "size": wanted["atlas"],
        "cell": wanted["size"],
        "grid": grid,
        "frames": len(records),
        "loop": wanted["loop"],
        "alpha": wanted["alpha"],
        "source_digest": digest,
        "checks": checks,
        "notes": notes,
    }


try:
    __result__ = vfx_flipbook(globals().get("args", {}))
except (ValueError, PermissionError) as error:
    __result__ = {"recipe_error": str(error)}
