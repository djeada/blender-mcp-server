"""Build a stylized fantasy weapon or shield as one game-ready mesh: sword, sabre, dagger, axe, mace, spear, staff, shield.

Args:
    kind (str): sword, sabre, dagger, axe, mace, spear, staff or shield. Default: sword
    name (str): Object name. Default: the kind, capitalized
    length (float): Overall length in metres (shield: height), 0.2 to 3. Default: by kind
    width (float): Width of the blade, head or shield, as a factor of the usual one, 0.5 to 2. Default: 1
    style (str): What the kind offers. sword: straight, leaf, flame. axe: single, double, bearded. mace: flanged,
        spiked. staff: crystal, crescent. shield: round, heater, kite, tower. Default: the first
    guard (str): sword, sabre, dagger: cross, swept, disc or none. Default: cross
    pommel (str): sword, sabre, dagger: ball, disc, gem or spike. Default: ball
    field (str): shield: plain, halved, quartered or gyronny (eight wedges). Default: plain
    emblem (str): shield: none, cross, chevron or star, raised from the face. Default: none
    colors (dict): Base colours [r, g, b] (linear, 0 to 1) per part, for the materials made here. Parts below
    materials (dict): Existing materials to use per part instead. Parts: blade (or head), trim, grip, wood, field,
        field2 (second colour of the field) and gem. Emblems use trim
    glow (float): Emission strength of the gem, 0 to 50. Default: 0
    detail (str): low (background or crowds) or high. Default: high
    location (list[float]): World position of the grip. Default: [0, 0, 0]
    on_exists (str): error, or replace this recipe's own object of that name if nobody edited it. Default: error

Result:
    name, kind, style, dimensions, triangles, parts (faces per material part), materials, tip (highest point above the
    grip, in object space), reach and notes.

The origin is where the hand holds it. Weapons stand upright (+Z) with the edge toward -Y; a shield faces -Y with its
strap at the origin. That is how humanoid-sockets expects an item, so it can be equipped with no offset. For a picture
of the broad side of a blade, look along X (icon-render azimuth 90).
The mesh is closed parts pushed into each other, with metric box-projected UVs (1 UV unit = 1 metre). Unwrap it, or use
texture-atlas, before baking. Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import hashlib
import math
import struct

import bpy
from mathutils import Vector

TAG = "mcp_weapon"
LENGTH = {
    "sword": 1.05,
    "sabre": 0.98,
    "dagger": 0.42,
    "axe": 0.85,
    "mace": 0.72,
    "spear": 2.1,
    "staff": 1.75,
    "shield": 0.9,
}
STYLES = {
    "sword": ("straight", "leaf", "flame"),
    "sabre": ("curved",),
    "dagger": ("straight", "leaf", "flame"),
    "axe": ("single", "double", "bearded"),
    "mace": ("flanged", "spiked"),
    "spear": ("leaf", "straight"),
    "staff": ("crystal", "crescent"),
    "shield": ("round", "heater", "kite", "tower"),
}
CHOICES = {
    "guard": ("cross", "swept", "disc", "none"),
    "pommel": ("ball", "disc", "gem", "spike"),
    "field": ("plain", "halved", "quartered", "gyronny"),
    "emblem": ("none", "cross", "chevron", "star"),
}
HILTED = ("sword", "sabre", "dagger")
# part: colour, metallic, roughness
LOOK = {
    "blade": ((0.58, 0.6, 0.64), 1.0, 0.24),
    "trim": ((0.62, 0.4, 0.13), 1.0, 0.32),
    "grip": ((0.09, 0.035, 0.018), 0.0, 0.68),
    "wood": ((0.12, 0.052, 0.022), 0.0, 0.6),
    "field": ((0.035, 0.09, 0.27), 0.0, 0.48),
    "field2": ((0.72, 0.62, 0.42), 0.0, 0.5),
    "gem": ((0.02, 0.42, 0.6), 0.0, 0.08),
}
KNOWN = {
    *("kind", "name", "length", "width", "style", "colors", "materials", "glow", "detail", "location", "on_exists"),
    *CHOICES,
}


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"'{name}' must be a number")
    if not low <= value <= high:
        raise ValueError(f"'{name}' must be from {low} to {high}")
    return float(value)


def triple(value, name, low, high):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"'{name}' must be three numbers")
    return [number(item, name, low, high) for item in value]


def one_of(value, name, choices):
    if value not in choices:
        raise ValueError(f"'{name}' must be one of: {', '.join(choices)}")
    return value


class Builder:
    """Collects closed parts, then becomes one mesh."""

    def __init__(self, segments):
        self.verts, self.faces, self.parts, self.smooth = [], [], [], []
        self.segments = segments

    def add(self, verts, faces, part, smooth=False):
        base = len(self.verts)
        self.verts += [tuple(v) for v in verts]
        for number_, face in enumerate(faces):
            self.faces.append([base + index for index in face])
            self.parts.append(part[number_] if isinstance(part, list) else part)
            self.smooth.append(smooth)

    def loft(self, rings, part, smooth=False):
        """Closed skin over rings of equal length, capped at both ends. A ring of one repeated point is a tip."""
        count = len(rings[0])
        verts, index = [], []
        for ring in rings:
            points = [Vector(p) for p in ring]
            if max((p - points[0]).length for p in points) < 1e-6:
                index.append([len(verts)] * count)
                verts.append(points[0])
            else:
                index.append(list(range(len(verts), len(verts) + count)))
                verts += points
        faces = []
        for low, high in zip(index, index[1:], strict=False):
            for i in range(count):
                j = (i + 1) % count
                face = list(dict.fromkeys((low[i], low[j], high[j], high[i])))
                if len(face) > 2:
                    faces.append(face)
        if index[0][0] != index[0][1]:
            faces.append(index[0][::-1])
        if index[-1][0] != index[-1][1]:
            faces.append(index[-1])
        self.add(verts, faces, part, smooth)

    def lathe(self, profile, part, center=(0, 0, 0), axis="Z", smooth=True, segments=None):
        """Turn (radius, height) pairs around an axis through `center`."""
        count = segments or self.segments
        rings = []
        for radius, height in profile:
            ring = []
            for i in range(count):
                a = 2 * math.pi * i / count
                x, y = radius * math.cos(a), radius * math.sin(a)
                ring.append(Vector(center) + (Vector((x, y, height)) if axis == "Z" else Vector((x, -height, y))))
            rings.append(ring)
        self.loft(rings, part, smooth)

    def ball(self, center, radius, part, stretch=1.0, segments=None):
        steps = 6 if self.segments < 12 else 10
        arc = [math.pi * i / steps for i in range(steps + 1)]
        self.lathe(
            [(radius * math.sin(a), -radius * stretch * math.cos(a)) for a in arc], part, center, segments=segments
        )

    def tube(self, path, radius, part, ridges=0.0, turns=0.0, squash=1.0):
        """A bar along a mostly vertical path; `ridges` wraps it with a raised spiral cord."""
        rings = []
        for step, point in enumerate(path):
            t = step / (len(path) - 1)
            r = radius(t) if callable(radius) else radius
            ring = []
            for i in range(self.segments):
                a = 2 * math.pi * i / self.segments
                wave = 1 + ridges * abs(math.sin(a / 2 + math.pi * turns * t))
                ring.append(Vector(point) + Vector((r * squash * wave * math.cos(a), r * wave * math.sin(a), 0)))
            rings.append(ring)
        self.loft(rings, part, True)

    def slab(self, outline, thickness, part, tilt=1.0):
        """A plate from an outline in the YZ plane, narrower at its faces so its rim catches light."""
        middle = sum((Vector((0, *p)) for p in outline), Vector()) / len(outline)
        rings = []
        for x, scale in ((-thickness / 2, 0.93), (-thickness / 4, 1), (thickness / 4, 1), (thickness / 2, 0.93)):
            scale = 1 + (scale - 1) * tilt
            rings.append([middle + (Vector((0, *p)) - middle) * scale + Vector((x, 0, 0)) for p in outline])
        self.loft(rings, part)


def blade(build, base, length, width, thickness, style):
    """Diamond section with a fuller, edges along Y, tip up."""
    steps = 28 if build.segments > 12 else 12
    rings = []
    for step in range(steps + 1):
        t = step / steps
        # Straight for most of its length, then drawn to a point.
        point = min(1.0, ((1 - t) / 0.16) ** 0.62) if t > 0.84 else 1.0
        half, shift = width / 2, 0.0
        if style == "leaf":
            half *= 0.72 + 0.5 * math.sin(math.pi * min(1, t * 1.05) ** 1.5)
        elif style == "flame":
            shift = 0.16 * width * math.sin(t * 6 * math.pi) * min(1, 4 * (1 - t))
            half *= 1 - 0.25 * t
        elif style == "curved":
            shift = 1.15 * length * 0.16 * (t * t)
            half *= 0.86 + 0.26 * math.sin(math.pi * t)
        else:
            half *= 1 - 0.28 * t
        half *= point
        depth = thickness / 2 * (1 - 0.45 * t) * (0.35 + 0.65 * point)
        fuller = 0.42 if 0.03 < t < 0.7 and style != "curved" else 1.0
        z = base + length * t
        if step == steps:
            rings.append([(0, shift, z)] * 8)
            continue
        across = ((-1, 0), (-0.42, 1), (0, fuller), (0.42, 1), (1, 0), (0.42, -1), (0, -fuller), (-0.42, -1))
        rings.append([(depth * h, shift + half * w, z) for w, h in across])
    build.loft(rings, "blade")


def hilt(build, grip, options):
    """Grip centred on the origin, guard above, pommel below. Returns where the blade starts."""
    top, scale = grip / 2, grip / 0.2
    steps = 40 if build.segments > 12 else 8
    path = [(0, 0, -top + grip * i / steps) for i in range(steps + 1)]
    build.tube(path, lambda t: 0.0145 * scale * (1 + 0.16 * math.sin(math.pi * t)), "grip", 0.16, 9, 0.82)
    for z in (-top, top):
        build.lathe(
            [
                (0, z - 0.007),
                (0.021 * scale, z - 0.007),
                (0.024 * scale, z),
                (0.021 * scale, z + 0.007),
                (0, z + 0.007),
            ],
            "trim",
        )
    guard = options["guard"]
    if guard == "disc":
        r = 0.052 * scale
        rim = [(0, 0), (r * 0.8, 0), (r, 0.004), (r, 0.009), (r * 0.8, 0.013), (0, 0.016)]
        build.lathe([(a, top + b) for a, b in rim], "trim")
    elif guard != "none":
        reach, rings = 0.105 * scale, []
        for i in range(17):
            s = i / 8 - 1
            lift = (0.03 if guard == "cross" else 0.075) * scale * s * s * (1 if guard == "cross" else s)
            size = (0.0115 + 0.0075 * (1 - abs(s)) + (0.007 if abs(s) > 0.93 else 0)) * scale
            y, z = reach * s, top + 0.012 + lift
            rings.append(
                [(size * 0.95 * math.cos(a), y, z + size * math.sin(a)) for a in (math.pi * k / 4 for k in range(8))]
            )
        build.loft(rings, "trim")
        build.lathe(
            [(0, top - 0.004), (0.021, top), (0.023, top + 0.012), (0.017, top + 0.026), (0, top + 0.03)], "trim"
        )
    low, r, pommel = -top - 0.021 * scale, 0.026 * scale, options["pommel"]
    if pommel == "spike":
        build.lathe(
            [(0, low - 0.05 * scale), (r * 0.6, low - 0.012), (r, low), (r * 0.5, low + 0.02)],
            "trim",
            segments=6,
            smooth=False,
        )
    elif pommel == "disc":
        rim = [(0, -0.011), (r, -0.009), (r * 1.32, -0.004), (r * 1.32, 0.004), (r, 0.009), (0, 0.011)]
        turned = [(a, b * scale) for a, b in rim]
        rings = [
            [
                (h, a * math.cos(k), low + a * math.sin(k))
                for k in (2 * math.pi * i / build.segments for i in range(build.segments))
            ]
            for a, h in turned
        ]
        build.loft(rings, "trim", True)
        for side in (-1, 1):
            build.ball((side * 0.009 * scale, 0, low), r * 0.55, "gem", 1)
    elif pommel == "gem":
        build.lathe([(0, low + 0.016), (r * 0.9, low + 0.012), (r * 0.95, low + 0.002), (0, low)], "trim")
        facets = [(0, low - 0.03 * scale), (r * 0.95, low - 0.01 * scale), (r * 0.8, low + 0.005), (0, low + 0.008)]
        build.lathe(facets, "gem", segments=8, smooth=False)
    else:
        build.ball((0, 0, low), r, "trim", 0.92)
        build.ball((0, 0, low - r * 0.85), r * 0.32, "trim")
    return top + (0.02 if guard != "none" else 0.0)


def haft(build, bottom, top, radius, bend=0.0):
    steps = 24 if build.segments > 12 else 8
    path = [(0, bend * math.sin(math.pi * i / steps), bottom + (top - bottom) * i / steps) for i in range(steps + 1)]
    build.tube(path, lambda t: radius * (1.12 - 0.16 * math.sin(math.pi * t)), "wood", squash=0.8)


def wrapped(build, radius, low, high):
    steps = 48 if build.segments > 12 else 8
    path = [(0, 0, low + (high - low) * i / steps) for i in range(steps + 1)]
    build.tube(path, radius * 1.18, "grip", 0.12, 11, 0.82)
    for z in (low, high):
        r = radius * 1.35
        build.lathe([(0, z - 0.007), (r, z - 0.006), (r * 1.08, z), (r, z + 0.006), (0, z + 0.007)], "trim")


def axe_head(build, z, size, side, bearded=False):
    """A flaring wedge from the haft to a curved edge toward side * -Y."""
    steps, rings = (14 if build.segments > 12 else 6), []
    for i in range(steps + 1):
        t = i / steps
        high = 0.2 + 0.36 * t**2.3
        low = 0.2 + (0.78 if bearded else 0.36) * t**2.3
        bow = 0.14 * t**3
        depth = 0.019 * (1 - t) ** 0.8 + (0.0045 if t < 0.93 else 0.0006)
        ring = []
        for k in range(9):
            v = k / 4 - 1
            ring.append(
                (depth, -side * size * (0.05 + t * 0.78 + bow * (1 - v * v)), z + size * (high if v > 0 else low) * v)
            )
        rings.append(ring + [(-x, y, h) for x, y, h in reversed(ring)])
    build.loft(rings, "blade")


def shield_outline(style, count):
    """Points around the shield, scaled so its height is 1, starting at +X and going up."""
    points = []
    for i in range(count):
        a = 2 * math.pi * i / count
        c, s = math.cos(a), math.sin(a)
        if style == "round":
            points.append((0.5 * c, 0.5 * s))
            continue
        # Superellipse above the middle, a drawn-out point below it.
        wide = {"heater": 0.42, "kite": 0.31, "tower": 0.33}[style]
        if style == "tower" or s >= 0:
            power = {"heater": 0.42, "kite": 1.0, "tower": 0.3}[style]
            x = wide * math.copysign(abs(c) ** power, c)
            y = math.copysign(abs(s) ** power, s) * {"heater": 0.36, "kite": 0.31, "tower": 0.5}[style]
        else:
            t = -s  # 0 at the side, 1 at the point
            y = -t * {"heater": 0.64, "kite": 0.69}[style]
            x = math.copysign(wide * (1 - t ** (2.1 if style == "heater" else 1.55)), c)
        points.append((x, y))
    return points


def shield(build, height, widen, options):
    count = 64 if build.segments > 12 else 24
    outline = [(x * height * widen, z * height) for x, z in shield_outline(options["style"], count)]
    half = max(x for x, _ in outline)
    bulge = (0.12 if options["style"] == "round" else 0.09) * height
    front = 0.075

    def surface(x, z, lift=0.0):
        away = (x / half) ** 2 if options["style"] != "round" else (x * x + z * z) / half**2
        return -(front + bulge * (1 - min(1.0, away)) + lift)

    rings = [0.0, 0.18, 0.4, 0.62, 0.82, 0.97]
    verts, faces, parts = [], [], []
    for offset in (0.0, -0.012):  # the painted face, then the wooden back
        for r in rings[1:]:
            verts += [(x * r, surface(x * r, z * r, offset), z * r) for x, z in outline]
        verts.append((0, surface(0, 0, offset), 0))
    layer = count * (len(rings) - 1) + 1
    for side in (0, 1):
        base = side * layer
        center = base + layer - 1
        for i in range(count):
            j = (i + 1) % count
            wedge = int(8 * (i + 0.5) / count)
            odd = {
                "plain": False,
                "halved": wedge in (2, 3, 4, 5),
                "quartered": (wedge // 2) % 2 == 1,
                "gyronny": wedge % 2 == 1,
            }[options["field"]]
            part = "wood" if side else "field2" if odd else "field"
            for k in range(-1, len(rings) - 2):
                inner = [center] if k < 0 else [base + k * count + i, base + k * count + j]
                outer = [base + (k + 1) * count + j, base + (k + 1) * count + i]
                face = inner + outer
                faces.append(face if side else face[::-1])
                parts.append(part)
    last = (len(rings) - 2) * count
    for i in range(count):
        j = (i + 1) % count
        faces.append([layer + last + i, layer + last + j, last + j, last + i])
        parts.append("trim")
    build.add(verts, faces, parts, True)
    # A rolled metal rim along the outline.
    thick, sides, ring_v, ring_f = 0.0135, 8, [], []
    for i, (x, z) in enumerate(outline):
        before, after = outline[i - 1], outline[(i + 1) % count]
        out = Vector((after[1] - before[1], 0, before[0] - after[0])).normalized()
        middle = Vector((x * 0.97, surface(x * 0.97, z * 0.97, -0.006), z * 0.97))
        for k in range(sides):
            a = 2 * math.pi * k / sides
            ring_v.append(middle + out * thick * math.cos(a) + Vector((0, thick * math.sin(a), 0)))
    for i in range(count):
        j = (i + 1) % count
        for k in range(sides):
            m = (k + 1) % sides
            ring_f.append([i * sides + k, i * sides + m, j * sides + m, j * sides + k])
    build.add(ring_v, ring_f, "trim", True)
    for i in range(0, count, count // (16 if build.segments > 12 else 8)):
        x, z = outline[i][0] * 0.885, outline[i][1] * 0.885
        build.ball((x, surface(x, z, 0.001), z), 0.0085, "trim", segments=8)

    def strip(points, wide, lift=0.004):
        """A raised band across the face, following its curve."""
        ring = []
        for i, (x, z) in enumerate(points):
            a, b = points[max(0, i - 1)], points[min(len(points) - 1, i + 1)]
            side = Vector((b[1] - a[1], 0, a[0] - b[0])).normalized() * wide / 2
            corners = []
            for sign, up in ((-1, -0.004), (-1, lift), (1, lift), (1, -0.004)):
                px, pz = x + sign * side.x, z + sign * side.z
                corners.append((px, surface(px, pz, up), pz))
            ring.append(corners)
        build.loft(ring, "trim")

    def between(a, b, steps=16):
        return [(a[0] + (b[0] - a[0]) * i / steps, a[1] + (b[1] - a[1]) * i / steps) for i in range(steps + 1)]

    top, bottom = max(z for _, z in outline), min(z for _, z in outline)
    if options["emblem"] == "cross":
        strip(between((0, bottom * 0.86), (0, top * 0.9)), half * 0.26)
        strip(between((-half * 0.88, 0), (half * 0.88, 0)), half * 0.26, 0.0045)
    elif options["emblem"] == "chevron":
        for shift in (0.12, -0.2):
            peak = (0, height * (shift + 0.1))
            ends = [(side * half * 0.66, height * (shift - 0.1)) for side in (-1, 1)]
            strip([*between(ends[0], peak), *between(peak, ends[1])[1:]], half * 0.2)
    elif options["emblem"] == "star":
        rays, big = 8, half * 0.72
        points = []
        for i in range(rays * 2):
            a = math.pi * i / rays + math.pi / 2
            r = big if i % 2 == 0 else big * 0.42
            points.append((r * math.cos(a), r * math.sin(a)))
        inner = [
            [(x * f, surface(x * f, z * f, lift), z * f) for x, z in points]
            for f, lift in ((1, -0.004), (1, 0.004), (0.8, 0.007), (0.6, 0.009), (0.4, 0.011), (0.2, 0.012))
        ]
        build.loft([ring[::-1] for ring in inner], "trim")
    boss = half * (0.24 if options["style"] == "round" else 0.2)
    profile = [(0, -0.009), (boss * 1.3, -0.01), (boss * 1.34, 0.004), (boss * 1.05, 0.009)]
    profile += [
        (boss * math.cos(a), 0.009 + boss * 0.62 * math.sin(a)) for a in (math.pi / 2 * k / 6 for k in range(7))
    ]
    build.lathe(profile, "blade", (0, surface(0, 0, 0), 0), "Y", segments=max(16, build.segments))
    # The hand holds a bar across the back.
    bar = 0.075
    rings = []
    for i in range(9):
        s = i / 4 - 1
        y = -0.052 * abs(s) ** 4
        rings.append(
            [(bar * s, y + 0.012 * math.cos(a), 0.012 * math.sin(a)) for a in (math.pi * k / 4 for k in range(8))]
        )
    build.loft(rings, "grip", True)
    for side in (-1, 1):
        build.lathe(
            [(0, 0.044), (0.02, 0.046), (0.02, front + bulge * 0.95), (0, front + bulge * 0.96)],
            "trim",
            (side * bar, 0, 0),
            "Y",
            segments=8,
        )


def make(build, options):
    kind, length, widen, style = options["kind"], options["length"], options["width"], options["style"]
    if kind == "shield":
        shield(build, length, widen, options)
    elif kind in HILTED:
        grip = min(0.24, max(0.1, length * 0.2))
        start = hilt(build, grip, options)
        size = length - grip - 0.05
        wide = (0.042 if kind == "dagger" else 0.066) * widen
        blade(build, start - 0.012, size, wide, wide * 0.19, style)
    elif kind == "spear":
        low, high = -length * 0.45, length * 0.55
        haft(build, low, high - 0.26, 0.0145)
        wrapped(build, 0.0145, -0.11, 0.11)
        build.lathe(
            [(0, high - 0.3), (0.019, high - 0.3), (0.016, high - 0.2), (0.011, high - 0.17), (0, high - 0.17)], "trim"
        )
        blade(build, high - 0.2, 0.2 + 0.02, 0.055 * widen, 0.016, style)
        build.lathe([(0, low - 0.05), (0.011, low - 0.015), (0.018, low), (0.018, low + 0.04), (0, low + 0.04)], "trim")
    elif kind == "axe":
        top = length * 0.72
        haft(build, length * -0.28, top, 0.0165, 0.012)
        wrapped(build, 0.0165, -0.09, 0.09)
        z, size = top - 0.08, 0.2 * widen * min(1.4, length / 0.85)
        axe_head(build, z, size, 1, style == "bearded")
        if style == "double":
            axe_head(build, z, size, -1)
        else:
            build.loft(
                [
                    [
                        (x, size * 0.02, z + h)
                        for x, h in ((-0.017, -0.03), (0.017, -0.03), (0.017, 0.03), (-0.017, 0.03))
                    ],
                    [(0, size * 0.55, z - 0.01)] * 4,
                ],
                "blade",
            )
        half = size * 0.24
        build.lathe(
            [
                (0, z - half),
                (0.021, z - half),
                (0.026, z - half + 0.012),
                (0.026, z + half - 0.012),
                (0.021, z + half),
                (0, z + half),
            ],
            "trim",
        )
        build.lathe([(0, top - 0.02), (0.017, top - 0.02), (0.02, top + 0.012), (0, top + 0.035)], "trim")
        build.lathe(
            [
                (0, length * -0.28 - 0.02),
                (0.02, length * -0.28 - 0.012),
                (0.022, length * -0.28 + 0.02),
                (0, length * -0.28 + 0.03),
            ],
            "trim",
        )
    elif kind == "mace":
        top, r = length * 0.7, 0.056 * widen
        haft(build, length * -0.25, top, 0.0145)
        wrapped(build, 0.0145, -0.085, 0.085)
        core = [
            (0, top - 0.02),
            (0.022, top - 0.015),
            (r * 0.75, top + r * 0.5),
            (r * 0.8, top + r * 1.3),
            (r * 0.4, top + r * 2.1),
            (0, top + r * 2.25),
        ]
        build.lathe(core, "blade")
        count = 7 if style == "flanged" else 8
        for i in range(count):
            a = 2 * math.pi * i / count
            c, s = math.cos(a), math.sin(a)
            if style == "flanged":
                outline = [(0.2, 0), (0.95, 0.35), (1.75, 1.0), (1.35, 1.35), (0.85, 1.95), (0.2, 2.3)]
                rings = []
                for x, scale in ((-0.0055, 0.9), (-0.003, 1), (0.003, 1), (0.0055, 0.9)):
                    rings.append(
                        [(c * y * r * scale - s * x, s * y * r * scale + c * x, top + z * r) for y, z in outline]
                    )
                build.loft(rings, "trim")
            else:
                for row, z in enumerate((0.55, 1.15, 1.7)):
                    b = a + row * math.pi / count
                    out = Vector((math.cos(b), math.sin(b), 0.35 * (row - 1)))
                    root = Vector((math.cos(b) * r * 0.62, math.sin(b) * r * 0.62, top + z * r))
                    u = Vector((-math.sin(b), math.cos(b), 0))
                    ring = [
                        root + (u * math.cos(k) + Vector((0, 0, 1)) * math.sin(k)) * r * 0.2
                        for k in (2 * math.pi * q / 6 for q in range(6))
                    ]
                    build.loft([ring, [root + out * r * 0.95] * 6], "trim")
        build.lathe(
            [
                (0, length * -0.25 - 0.03),
                (0.02, length * -0.25 - 0.015),
                (0.022, length * -0.25),
                (0, length * -0.25 + 0.02),
            ],
            "trim",
        )
    else:  # staff
        low, high = -length * 0.52, length * 0.48 - 0.16
        steps = 60 if build.segments > 12 else 14
        path = [
            (0.006 * math.sin(9 * i / steps), 0.006 * math.cos(7 * i / steps), low + (high - low) * i / steps)
            for i in range(steps + 1)
        ]
        build.tube(path, lambda t: 0.016 * (0.85 + 0.45 * t**3), "wood", 0.14, 7, 1)
        wrapped(build, 0.0175, -0.1, 0.1)
        build.lathe([(0, low - 0.045), (0.012, low - 0.02), (0.019, low), (0.019, low + 0.05), (0, low + 0.05)], "trim")
        build.lathe(
            [
                (0, high - 0.045),
                (0.027, high - 0.04),
                (0.031, high - 0.02),
                (0.026, high),
                (0.034, high + 0.012),
                (0, high + 0.016),
            ],
            "trim",
        )
        size = 0.13 * widen
        if style == "crescent":
            for_ring, count = [], 28
            for i in range(count + 1):
                a = math.radians(-218 + 256 * i / count) + math.pi
                t = abs(i / count * 2 - 1)
                thick = 0.021 * (1 - t**2.4) + 0.0004
                c, s = math.cos(a), math.sin(a)
                for_ring.append(
                    [
                        (
                            0.55 * thick * math.sin(k),
                            size * c + thick * math.cos(k) * c,
                            high + size * 1.02 + size * s + thick * math.cos(k) * s,
                        )
                        for k in (math.pi * q / 4 for q in range(8))
                    ]
                )
            build.loft(for_ring, "trim")
        else:
            for i in range(4):
                a = math.pi / 2 * i + math.pi / 4
                rings = []
                for q in range(13):
                    t = q / 12
                    out = 0.02 + 0.075 * widen * math.sin(math.pi * min(1, t * 1.12)) ** 0.8 * (1 - 0.3 * t)
                    p, w = (
                        Vector((math.cos(a) * out, math.sin(a) * out, high + t * size * 1.75)),
                        0.0105 * (1 - t) ** 0.7,
                    )
                    if q == 12:
                        rings.append([p] * 6)
                    else:
                        rings.append(
                            [
                                p + Vector((w * math.cos(k), w * math.sin(k), 0))
                                for k in (2 * math.pi * z / 6 for z in range(6))
                            ]
                        )
                build.loft(rings, "wood", True)
        r = size * (0.36 if style == "crescent" else 0.33)
        gem = high + size * (1.02 if style == "crescent" else 0.95)
        build.lathe(
            [(0, gem - r * 1.75), (r * 0.92, gem - r * 0.45), (r, gem + r * 0.35), (0, gem + r * 1.9)],
            "gem",
            segments=6,
            smooth=False,
        )


def digest(mesh):
    data = b"".join(struct.pack("<3f", *(round(c, 5) + 0.0 for c in v.co)) for v in mesh.vertices)
    return hashlib.sha256(data + bytes(p.material_index for p in mesh.polygons)).hexdigest()[:16]


def read(args):
    if unknown := sorted(set(args) - KNOWN):
        raise ValueError(f"Unknown argument: {unknown[0]}")
    kind = one_of(args.get("kind", "sword"), "kind", tuple(LENGTH))
    options = {
        "kind": kind,
        "style": one_of(args.get("style", STYLES[kind][0]), "style", STYLES[kind]),
        "length": number(args.get("length", LENGTH[kind]), "length", 0.2, 3),
        "width": number(args.get("width", 1), "width", 0.5, 2),
        "glow": number(args.get("glow", 0), "glow", 0, 50),
        "location": triple(args.get("location", [0, 0, 0]), "location", -1e5, 1e5),
        "detail": one_of(args.get("detail", "high"), "detail", ("low", "high")),
        "on_exists": one_of(args.get("on_exists", "error"), "on_exists", ("error", "replace")),
        "name": args.get("name", kind.capitalize()),
    }
    if not isinstance(options["name"], str) or not 0 < len(options["name"].encode()) <= 63:
        raise ValueError("'name' must be text of at most 63 bytes")
    least = {"spear": 0.8, "staff": 0.8, "axe": 0.4, "mace": 0.4}.get(kind, 0.2)
    if options["length"] < least:
        raise ValueError(f"A {kind} needs a 'length' of at least {least}")
    for key, choices in CHOICES.items():
        applies = kind in HILTED if key in ("guard", "pommel") else kind == "shield"
        if key in args and not applies:
            raise ValueError(f"'{key}' does not apply to a {kind}")
        options[key] = one_of(args.get(key, choices[0]), key, choices)
    colors, materials = args.get("colors") or {}, args.get("materials") or {}
    for name, given in (("colors", colors), ("materials", materials)):
        if not isinstance(given, dict):
            raise ValueError(f"'{name}' must map parts to values")
        if unknown := sorted(set(given) - set(LOOK)):
            raise ValueError(f"'{name}' has no part '{unknown[0]}'. Parts: {', '.join(LOOK)}")
    options["colors"] = {part: triple(value, f"colors.{part}", 0, 1) for part, value in colors.items()}
    options["materials"] = {}
    for part, name in materials.items():
        if part in colors:
            raise ValueError(f"Give '{part}' a colour or a material, not both")
        found = bpy.data.materials.get(name) if isinstance(name, str) else None
        if found is None:
            raise ValueError(f"No material '{name}' for '{part}'")
        options["materials"][part] = found
    if bpy.context.mode != "OBJECT":
        raise ValueError("Leave edit or pose mode first")
    old = bpy.data.objects.get(options["name"])
    if old is not None:
        if options["on_exists"] == "error":
            raise ValueError(f"'{old.name}' already exists; pass on_exists='replace' or another name")
        if TAG not in old or old.library or old.type != "MESH":
            raise ValueError(f"'{old.name}' was not made by this recipe, so it is not replaced")
        if old[TAG] != digest(old.data) or old.modifiers or old.children:
            raise ValueError(f"'{old.name}' was edited, so it is not replaced; rename it first")
    options["old"] = old
    return options


def material_for(part, options, name):
    if part in options["materials"]:
        return options["materials"][part]
    color, metallic, roughness = LOOK[part]
    material = bpy.data.materials.new(f"{name} {part}")
    material.use_nodes = True
    shader = next(node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    rgba = (*options["colors"].get(part, color), 1)
    shader.inputs["Base Color"].default_value = rgba
    shader.inputs["Metallic"].default_value = metallic
    shader.inputs["Roughness"].default_value = roughness
    if part == "gem" and options["glow"]:
        socket = shader.inputs.get("Emission Color") or shader.inputs["Emission"]
        socket.default_value = rgba
        shader.inputs["Emission Strength"].default_value = options["glow"]
    material.diffuse_color = rgba
    material[TAG] = name
    return material


def run(args):
    options = read(args)
    build = Builder(24 if options["detail"] == "high" else 10)
    make(build, options)
    name, old = options["name"], options["old"]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(build.verts, [], build.faces)
    if mesh.validate():
        bpy.data.meshes.remove(mesh)
        raise ValueError("These proportions give a broken mesh; change length or width")
    used = [part for part in LOOK if part in build.parts]
    index = {part: number_ for number_, part in enumerate(used)}
    layer = mesh.uv_layers.new(name="UVMap")
    for polygon, part, smooth in zip(mesh.polygons, build.parts, build.smooth, strict=True):
        polygon.material_index, polygon.use_smooth = index[part], smooth
        normal = polygon.normal
        axis = max(range(3), key=lambda k: abs(normal[k]))
        u, v = [k for k in range(3) if k != axis]
        for loop in polygon.loop_indices:
            co = mesh.vertices[mesh.loops[loop].vertex_index].co
            layer.data[loop].uv = (co[u], co[v])
    # Smooth curves, but keep a crease where two faces meet at more than 40 degrees.
    faces_of = {}
    for polygon in mesh.polygons:
        for key in polygon.edge_keys:
            faces_of.setdefault(key, []).append(polygon.normal)
    for edge in mesh.edges:
        normals = faces_of[edge.key]
        edge.use_edge_sharp = len(normals) != 2 or normals[0].dot(normals[1]) < math.cos(math.radians(40))
    if hasattr(mesh, "use_auto_smooth"):  # before 4.1 sharp edges need it
        mesh.use_auto_smooth, mesh.auto_smooth_angle = True, math.pi
    collections = [bpy.context.collection]
    if old is not None:
        collections = list(old.users_collection) or collections
        data, made = old.data, [slot.material for slot in old.material_slots if slot.material and TAG in slot.material]
        bpy.data.objects.remove(old)
        if data.users == 0:
            bpy.data.meshes.remove(data)
        for material in made:
            if material.users == 0:
                bpy.data.materials.remove(material)
    for part in used:
        mesh.materials.append(material_for(part, options, name))
    mesh.name = name
    obj = bpy.data.objects.new(name, mesh)
    for collection in collections:
        collection.objects.link(obj)
    obj.location = options["location"]
    obj[TAG] = digest(mesh)
    bpy.context.view_layer.update()
    tip = max((v.co for v in mesh.vertices), key=lambda co: co.z)
    notes = []
    if set(options["materials"]) - set(used):
        notes.append(f"Unused materials: {', '.join(sorted(set(options['materials']) - set(used)))}")
    return {
        "name": obj.name,
        "kind": options["kind"],
        "style": options["style"],
        "dimensions": [round(v, 4) for v in obj.dimensions],
        "triangles": sum(len(p.vertices) - 2 for p in mesh.polygons),
        "parts": {part: build.parts.count(part) for part in used},
        "materials": {part: mesh.materials[index[part]].name for part in used},
        "tip": [round(v, 4) for v in tip],
        "reach": round(max(v.co.length for v in mesh.vertices), 4),
        "notes": notes,
    }


try:
    __result__ = run(dict(args or {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
