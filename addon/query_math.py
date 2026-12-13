"""Geometry for read-only scene queries, in plain numpy so it can be tested without Blender."""

from __future__ import annotations

import math

import numpy as np


def densify(path: np.ndarray, step: float) -> tuple[np.ndarray, np.ndarray]:
    """Points along a polyline at most `step` apart, with the fractional vertex index of each.

    A sample on segment i at fraction t has index i + t, so index 3.5 is halfway between vertices 3 and 4.
    """
    path = np.asarray(path, dtype=np.float64)
    points = [path[:1]]
    indices = [np.zeros(1)]
    for i in range(len(path) - 1):
        length = float(np.linalg.norm(path[i + 1] - path[i]))
        pieces = max(1, math.ceil(length / step))
        t = np.arange(1, pieces + 1) / pieces
        points.append(path[i] + np.outer(t, path[i + 1] - path[i]))
        indices.append(i + t)
    return np.concatenate(points), np.concatenate(indices)


def polyline_length(path: np.ndarray) -> float:
    return float(np.linalg.norm(np.diff(np.asarray(path, dtype=np.float64), axis=0), axis=1).sum())


def point_box_distances(points: np.ndarray, low: np.ndarray, high: np.ndarray) -> np.ndarray:
    """Distance from each point to each axis-aligned box: shape (points, boxes). Inside a box is 0."""
    gap = np.maximum(low[None, :, :] - points[:, None, :], 0.0) + np.maximum(points[:, None, :] - high[None, :, :], 0.0)
    return np.asarray(np.sqrt((gap * gap).sum(axis=2)))


def nearest_boxes(
    points: np.ndarray, low: np.ndarray, high: np.ndarray, block: int = 4_000_000
) -> tuple[np.ndarray, np.ndarray]:
    """For each box, its least distance to any point and the index of that point.

    Processed in blocks of points so the work array stays small however many boxes there are.
    """
    best = np.full(len(low), np.inf)
    where = np.zeros(len(low), dtype=np.int64)
    rows = max(1, block // max(1, len(low) * 3))
    for start in range(0, len(points), rows):
        distance = point_box_distances(points[start : start + rows], low, high)
        arg = distance.argmin(axis=0)
        least = distance[arg, np.arange(len(low))]
        better = least < best
        best[better] = least[better]
        where[better] = arg[better] + start
    return best, where


def waterline_segments(points: np.ndarray, triangles: np.ndarray, level: float) -> np.ndarray:
    """Where a surface crosses a water level, as (n, 2, 2) segments in x and y.

    Each triangle with corners on both sides of the level contributes the chord between its two edge crossings.
    """
    if not len(triangles):
        return np.empty((0, 2, 2))
    height = points[triangles, 2] - level
    above = height > 0
    crossing = above.any(axis=1) & ~above.all(axis=1)
    tri = triangles[crossing]
    if not len(tri):
        return np.empty((0, 2, 2))
    corners = points[tri]  # (n, 3, 3)
    heights = height[crossing]
    chords = []
    for a, b in ((0, 1), (1, 2), (2, 0)):
        straddle = (heights[:, a] > 0) != (heights[:, b] > 0)
        denominator = np.where(straddle, heights[:, a] - heights[:, b], 1.0)
        t = np.where(straddle, heights[:, a] / denominator, 0.0)
        chords.append((straddle, corners[:, a, :2] + t[:, None] * (corners[:, b, :2] - corners[:, a, :2])))
    # A triangle straddling the level crosses exactly two of its three edges.
    first = np.where(chords[0][0][:, None], chords[0][1], chords[1][1])
    second = np.where(chords[2][0][:, None], chords[2][1], chords[1][1])
    return np.stack([first, second], axis=1)


def distances_to_segments(xy: np.ndarray, segments: np.ndarray) -> np.ndarray:
    """Least distance from each (x, y) point to any of the (n, 2, 2) segments; infinity when there are none."""
    if not len(segments):
        return np.full(len(xy), np.inf)
    start, end = segments[:, 0, :], segments[:, 1, :]
    edge = end - start
    length2 = np.maximum((edge * edge).sum(axis=1), 1e-18)
    result = np.empty(len(xy))
    rows = max(1, 2_000_000 // len(segments))
    for first in range(0, len(xy), rows):
        offset = xy[first : first + rows, None, :] - start[None, :, :]
        t = np.clip((offset * edge[None, :, :]).sum(axis=2) / length2[None, :], 0.0, 1.0)
        closest = offset - t[:, :, None] * edge[None, :, :]
        result[first : first + rows] = np.sqrt((closest * closest).sum(axis=2)).min(axis=1)
    return result


def barycentric(point: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Weights of a point inside triangle abc, clipped to the triangle and summing to 1."""
    v0, v1, v2 = b - a, c - a, point - a
    d00, d01, d11 = v0 @ v0, v0 @ v1, v1 @ v1
    d20, d21 = v2 @ v0, v2 @ v1
    denominator = d00 * d11 - d01 * d01
    if abs(denominator) < 1e-18:
        return np.array([1.0, 0.0, 0.0])
    v = (d11 * d20 - d01 * d21) / denominator
    w = (d00 * d21 - d01 * d20) / denominator
    weights = np.clip([1 - v - w, v, w], 0.0, 1.0)
    return np.asarray(weights / weights.sum())


def slope_degrees(normal) -> float:
    """Angle between a surface normal and straight up."""
    z = min(1.0, max(-1.0, float(normal[2]) / (float(np.linalg.norm(normal)) or 1.0)))
    return math.degrees(math.acos(z))


def box_corners(low, high) -> np.ndarray:
    low, high = np.asarray(low, dtype=np.float64), np.asarray(high, dtype=np.float64)
    return np.array([[x, y, z] for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])])
