"""The measuring behind blender_reference_compare, which needs numpy but not Blender.

Images are float arrays of shape (height, width, 3) with the TOP row first and values as stored in
the file (sRGB-encoded for PNG and JPEG, 0-1), so a render and a reference photo are compared the
way they look. Boxes are fractions of the image, [x0, y0, x1, y1], measured from the top left.
Nothing here judges the result: it returns numbers, and the caller decides what they mean.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

LUMA = np.array((0.2126, 0.7152, 0.0722))  # Rec. 709 weights, as image_stats uses
MAX_REGIONS = 40
MAX_NAME = 40
HISTOGRAM_BINS = 64
LOW_SIGNAL = 0.03  # a reference this dark makes a brightness ratio meaningless
OUTLINES = ((1.0, 0.2, 0.2), (0.2, 0.9, 0.3), (0.3, 0.5, 1.0), (1.0, 0.85, 0.1), (0.9, 0.3, 0.9), (0.2, 0.9, 0.9))


def luminance(rgb):
    return rgb @ LUMA


def srgb_encode(linear):
    """Linear light to display values, for float pictures (EXR, HDR) that are stored linear."""
    clipped = np.clip(linear, 0.0, 1.0)
    return np.where(clipped <= 0.0031308, clipped * 12.92, 1.055 * np.power(clipped, 1 / 2.4) - 0.055)


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


# --- boxes and regions


def parse_box(value: Any, label: str) -> tuple[list[float], bool]:
    """Return a box clamped to the image and whether clamping changed it; reject what cannot be a box."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError(f"{label} must be [x0, y0, x1, y1]: fractions of the image from its top left")
    numbers = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            raise ValueError(f"{label} must hold four finite numbers")
        numbers.append(float(item))
    x0, y0, x1, y1 = numbers
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"{label} needs x1 greater than x0 and y1 greater than y0 (got {numbers})")
    box = [min(1.0, max(0.0, item)) for item in numbers]
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError(f"{label} lies outside the image; boxes run from 0 to 1")
    return box, box != numbers


def parse_regions(given: Any) -> list[dict]:
    """Validate a list of {name, box} and return it with clamped boxes. Names are unique."""
    if not isinstance(given, (list, tuple)) or not 0 < len(given) <= MAX_REGIONS:
        raise ValueError(f"'regions' must list from 1 to {MAX_REGIONS} items of {{name, box}}")
    regions, seen = [], set()
    for position, item in enumerate(given):
        if not isinstance(item, dict) or set(item) - {"name", "box"} or "box" not in item:
            raise ValueError(f"regions[{position}] must be {{name, box}}")
        name = item.get("name", f"region{position + 1}")
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
            raise ValueError(f"regions[{position}].name must be 1-{MAX_NAME} characters")
        if name in seen:
            raise ValueError(f"Region name '{name}' is used twice")
        seen.add(name)
        box, clamped = parse_box(item["box"], f"regions[{position}] '{name}' box")
        regions.append({"name": name, "box": [_round(value, 6) for value in box], "clamped": clamped})
    return regions


def pixel_box(box, width: int, height: int) -> tuple[int, int, int, int]:
    """Whole pixels covering the box: never empty, never past the edge."""
    x0, x1 = int(math.floor(box[0] * width)), int(math.ceil(box[2] * width))
    y0, y1 = int(math.floor(box[1] * height)), int(math.ceil(box[3] * height))
    x0, y0 = min(x0, width - 1), min(y0, height - 1)
    return x0, y0, min(max(x1, x0 + 1), width), min(max(y1, y0 + 1), height)


def _mean(image, box) -> tuple[Any, int]:
    height, width = image.shape[:2]
    x0, y0, x1, y1 = pixel_box(box, width, height)
    part = image[y0:y1, x0:x1]
    return part.reshape(-1, 3).mean(axis=0, dtype=np.float64), int(part.shape[0] * part.shape[1])


def _summary(mean, pixels: int | None = None) -> dict:
    return {
        "rgb": [_round(v) for v in mean],
        "luminance": _round(float(luminance(mean))),
        **({} if pixels is None else {"pixels": pixels}),
    }


def region_stats(image, box) -> dict:
    """Mean colour and luminance of the pixels inside a box."""
    mean, pixels = _mean(image, box)
    return _summary(mean, pixels)


def _ratio(render: float | None, reference: float | None) -> float | None:
    if render is None or reference is None or reference < 1e-4:
        return None
    return _round(render / reference)


def compare_region(render, reference, region: dict) -> dict:
    """One row of the table: the numbers in each image, the render-to-reference ratios and the differences."""
    (a, na), (b, nb) = _mean(render, region["box"]), _mean(reference, region["box"])
    la, lb = float(luminance(a)), float(luminance(b))
    return {
        "name": region["name"],
        "box": region["box"],
        **({"clamped": True} if region.get("clamped") else {}),
        "render": _summary(a, na),
        "reference": _summary(b, nb),
        "luminance_ratio": _ratio(la, lb),
        "rgb_ratio": [_ratio(float(x), float(y)) for x, y in zip(a, b, strict=True)],
        "luminance_difference": _round(la - lb),
        **({"low_signal": True} if lb < LOW_SIGNAL else {}),
    }


# --- whole images


def histogram_distance(render, reference, bins: int = HISTOGRAM_BINS) -> dict:
    """How far apart the two luminance histograms are.

    `distance` is the earth mover's distance in luminance units (the average brightness shift that turns
    one histogram into the other: 0 for the same picture, up to 1). `overlap` is the share of pixels
    the two histograms have in common.
    """
    a = np.histogram(luminance(render), bins=bins, range=(0.0, 1.0))[0].astype(float)
    b = np.histogram(luminance(reference), bins=bins, range=(0.0, 1.0))[0].astype(float)
    a, b = a / max(a.sum(), 1), b / max(b.sum(), 1)
    return {
        "distance": _round(float(np.abs(np.cumsum(a - b)).sum() / bins)),
        "overlap": _round(float(np.minimum(a, b).sum())),
        "bins": bins,
    }


def whole_image(render, reference) -> dict:
    a = render.reshape(-1, 3).mean(axis=0, dtype=np.float64)
    b = reference.reshape(-1, 3).mean(axis=0, dtype=np.float64)
    return {
        "render": _summary(a),
        "reference": _summary(b),
        "luminance_ratio": _ratio(float(luminance(a)), float(luminance(b))),
        "rgb_ratio": [_ratio(float(x), float(y)) for x, y in zip(a, b, strict=True)],
        "histogram": histogram_distance(render, reference),
    }


def match_aspect(render, reference, fit: str) -> tuple[Any, Any, dict]:
    """Make the two pictures the same shape. `stretch` keeps them whole; `crop` trims the wider one around its centre."""
    ra, rb = render.shape[1] / render.shape[0], reference.shape[1] / reference.shape[0]
    info = {"render_aspect": _round(ra), "reference_aspect": _round(rb), "fit": fit}
    if abs(ra - rb) / max(ra, rb) < 0.01:
        return render, reference, {**info, "matched": True}
    if fit == "crop":
        render, reference = (_crop_to(render, rb), reference) if ra > rb else (render, _crop_to(reference, ra))
        return render, reference, {**info, "matched": True, "cropped": "render" if ra > rb else "reference"}
    return render, reference, {**info, "matched": False}


def _crop_to(image, aspect: float):
    height, width = image.shape[:2]
    if width / height > aspect:
        keep = max(1, round(height * aspect))
        left = (width - keep) // 2
        return image[:, left : left + keep]
    keep = max(1, round(width / aspect))
    top = (height - keep) // 2
    return image[top : top + keep]


# --- pictures of the comparison


def _weights(old: int, new: int):
    """Area-averaging weights that turn `old` samples into `new`, exact for any ratio."""
    step = old / new
    low = np.arange(new)[:, None] * step
    high = low + step
    pixel = np.arange(old)[None, :]
    overlap = np.clip(np.minimum(high, pixel + 1) - np.maximum(low, pixel), 0, None)
    return overlap / step


def resize(image, width: int, height: int):
    """Resample by area, so shrinking averages instead of skipping pixels."""
    if image.shape[0] == height and image.shape[1] == width:
        return image
    rows = _weights(image.shape[0], height)
    columns = _weights(image.shape[1], width)
    across = np.einsum("jkc,lk->jlc", image, columns)
    return np.einsum("ij,jlc->ilc", rows, across).astype(np.float32)


def fit_inside(image, longest: int):
    """Shrink so the longer side is at most `longest`; never enlarges."""
    height, width = image.shape[:2]
    scale = min(1.0, longest / max(height, width))
    return resize(image, max(1, round(width * scale)), max(1, round(height * scale)))


def draw_boxes(image, regions: list[dict], thickness: int = 2):
    """A copy of the picture with each region outlined in its own colour."""
    out = image.copy()
    height, width = out.shape[:2]
    for position, region in enumerate(regions):
        x0, y0, x1, y1 = pixel_box(region["box"], width, height)
        colour = OUTLINES[position % len(OUTLINES)]
        t = max(1, min(thickness, (x1 - x0) // 2, (y1 - y0) // 2))
        out[y0 : y0 + t, x0:x1] = colour
        out[max(y1 - t, y0) : y1, x0:x1] = colour
        out[y0:y1, x0 : x0 + t] = colour
        out[y0:y1, max(x1 - t, x0) : x1] = colour
    return out


def side_by_side(render, reference, regions: list[dict], gap: int = 4):
    """Render on the left, reference on the right, with the regions outlined on both."""
    divider = np.full((render.shape[0], gap, 3), 0.5, dtype=np.float32)
    return np.concatenate([draw_boxes(render, regions), divider, draw_boxes(reference, regions)], axis=1)


def overlay(render, reference, opacity: float):
    """The reference blended over the render."""
    return np.clip(render * (1 - opacity) + reference * opacity, 0, 1)


def edge_strength(image):
    """Gradient size of the luminance, scaled so the strongest 1% of edges are 1."""
    light = luminance(image)
    gy, gx = np.gradient(light)
    magnitude = np.hypot(gx, gy)
    top = float(np.percentile(magnitude, 99)) or 1.0
    return np.clip(magnitude / top, 0, 1)


def edges(render, reference):
    """Render edges in red and reference edges in cyan on black; where they line up they turn white."""
    a, b = edge_strength(render), edge_strength(reference)
    return np.stack([a, b, b], axis=-1).astype(np.float32)
