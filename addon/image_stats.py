"""Image statistics for lighting and material previews.

These numbers describe pixels, not quality. Display values are what the PNG shows after the view
transform (0-1, encoded); linear values are the render's scene-linear light before it. Clipping in
the display image can come from a view transform that clips (Standard) or from truly very bright
light; linear values above 1 show the second. The subject mask separates the target from the
background so a bright sky does not hide a dark subject.
"""

from __future__ import annotations

import math
from typing import Any

LUMA = (0.2126, 0.7152, 0.0722)  # Rec. 709 weights
DARK, BRIGHT, CLIPPED = 0.05, 0.95, 254.5 / 255
HISTOGRAM_BINS = 10


def luminance(np, rgb):
    return rgb[..., 0] * LUMA[0] + rgb[..., 1] * LUMA[1] + rgb[..., 2] * LUMA[2]


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


def summarize(np, display, linear, mask=None) -> dict[str, Any]:
    """Summarize HxWx3 display and linear arrays, optionally inside a boolean HxW mask."""
    if mask is not None:
        display, linear = display[mask], linear[mask]
    else:
        display, linear = display.reshape(-1, 3), linear.reshape(-1, 3)
    if display.shape[0] == 0:
        return {"pixels": 0}
    luma = luminance(np, display)
    light = luminance(np, linear)
    positive = light[light > 1e-6]
    stops = None
    if positive.size:
        low, high = np.percentile(positive, [1, 99])
        stops = math.log2(high / low) if low > 0 else None
    return {
        "pixels": int(display.shape[0]),
        "display_mean": _round(luma.mean()),
        "display_median": _round(np.median(luma)),
        "display_p01": _round(np.percentile(luma, 1)),
        "display_p99": _round(np.percentile(luma, 99)),
        "dark_fraction": _round((luma < DARK).mean()),
        "bright_fraction": _round((luma > BRIGHT).mean()),
        "clipped_fraction": _round((display.max(axis=-1) >= CLIPPED).mean()),
        "linear_mean": _round(light.mean()),
        "linear_p99": _round(np.percentile(light, 99)),
        "linear_max": _round(light.max()),
        "above_one_fraction": _round((linear.max(axis=-1) > 1.0).mean()),
        "dynamic_range_stops": _round(stops, 2),
    }


def histogram(np, display) -> list[float]:
    counts, _edges = np.histogram(luminance(np, display), bins=HISTOGRAM_BINS, range=(0.0, 1.0))
    total = counts.sum() or 1
    return [round(float(c) / total, 4) for c in counts]


def hints(subject: dict, background: dict | None, view_transform: str) -> list[str]:
    """Heuristic observations, phrased as such; none is a verdict on the image."""
    found = []
    if not subject.get("pixels"):
        return ["The subject covers no pixel; statistics describe only the background"]
    mean = subject["display_mean"]
    if mean is not None and mean < 0.15:
        found.append("Heuristic: the subject reads dark (display mean under 0.15)")
    if mean is not None and mean > 0.8:
        found.append("Heuristic: the subject reads washed out (display mean over 0.8)")
    if (subject.get("clipped_fraction") or 0) > 0.02:
        cause = (
            "scene-linear values above 1 under a clipping view transform"
            if (subject.get("above_one_fraction") or 0) > 0.02 and view_transform == "Standard"
            else "bright or saturated pixels"
        )
        found.append(f"Heuristic: over 2% of subject pixels clip in the display image ({cause})")
    stops = subject.get("dynamic_range_stops")
    if stops is not None and stops < 2:
        found.append("Heuristic: little tonal range on the subject (under 2 stops); lighting may look flat")
    if background and background.get("pixels") and subject.get("display_mean") is not None:
        other = background.get("display_mean") or 0
        if other and 0.85 <= subject["display_mean"] / other <= 1.18:
            found.append("Heuristic: the subject's brightness is close to the background's; it may not separate")
    return found


def analyze(np, display, linear, mask, view_transform: str) -> dict[str, Any]:
    """Statistics for one render: whole frame, subject and background."""
    subject = summarize(np, display, linear, mask)
    background = summarize(np, display, linear, ~mask)
    whole = summarize(np, display, linear)
    return {
        "frame": whole,
        "histogram": histogram(np, display.reshape(-1, 3)),
        "subject": subject,
        "background": background,
        "subject_coverage": _round(mask.mean()),
        "view_transform": view_transform,
        "hints": hints(subject, background, view_transform),
    }
