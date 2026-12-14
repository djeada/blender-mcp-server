<!-- {"version": 1, "domain": "scene", "title": "Scattering vegetation and rocks on terrain",
"summary": "Place weighted species by raycast with slope, water, mask and spacing rules, and read the rejection counts.",
"tags": ["scatter", "vegetation", "palm", "grass", "fern", "bush", "rocks", "forest", "ecosystem", "instances", "lod", "raycast"],
"related": ["terrain-modeling", "ocean-shoreline", "scene-building", "environment-art", "landscape-composition"]} -->
# Scattering vegetation and rocks on terrain

## Use when
Plants, rocks or debris must sit on uneven ground, avoid water, paths and buildings, and stay deterministic and cheap.

## Avoid when
A few hero objects need hand-placed contact. Place and inspect those directly. Also avoid it where `place-instances` is enough: a regular row or a path on flat ground.

## Tradeoffs
- `scatter-on-surface` shares one mesh across copies and caps a run at 5000 copies. Source variants from `vegetation` or `rock-variants`, which have their origin at the base, or import licensed plants and rocks. Generated plants and rocks suit distance and mid-range. Foreground species usually need scanned or hand-modelled assets.
- Three levels of detail trade triangles for closeness: `hero` for the foreground, `mid` for the middle distance, `distant` for the rest. Scatter each from its own collection and keep them in separate bands.
- Several species with weights read as a plant community. A single species looks planted.
- Rules reject candidates, they do not move them. A request for more copies than the rules allow stops at the attempt limit and says so.

## Pattern
Build the terrain and water first, so the sea level and shore masks exist. Then list species with weights, radius and slope limits, add `masks` on `shore_distance` or a painted attribute, and `exclude` the roads, buildings and camera path. Run it, then read `rejected` by reason, `placed` against `requested` and `stopped`. Tune the rule that rejects the most.

This example checks that candidate positions keep a minimum spacing with a grid, the same idea the recipe uses.

```python
import math

spacing = float(args.get("spacing", 2.0))
points = args.get("points", [[0, 0], [1.2, 0.5], [4, 4], [4.5, 4.4], [9, 1]])
cells, conflicts = {}, 0
for index, (x, y) in enumerate(points):
    cx, cy = math.floor(x / spacing), math.floor(y / spacing)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for other in cells.get((cx + dx, cy + dy), []):
                ox, oy = points[other]
                conflicts += math.hypot(x - ox, y - oy) < spacing
    cells.setdefault((cx, cy), []).append(index)
__result__ = {"points": len(points), "pairs_too_close": conflicts}
```

## Pitfalls
- Scattering before the water exists, then finding palms in the sea. Give the terrain a sea level or pass `water_level`.
- One tall radius for every species, which empties the surface. Give small plants a small radius.
- Using `align` at 1 for trees. Upright trunks read as natural. Align rocks and debris.
- Judging density from a top view. Read the contact in side views and the render.

## Checks
`placed` equals `requested`, or `stopped` explains why not. Rejections are dominated by the rules you meant. Bases sit on the ground in a side view. Nothing stands in the water, on the road, or inside the excluded boxes. Rerunning with the same seed gives the same `placement_hash`.
