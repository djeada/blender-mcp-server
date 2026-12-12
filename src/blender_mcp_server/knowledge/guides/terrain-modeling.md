<!-- {"version": 1, "domain": "scene", "title": "Procedural terrain and landforms",
"summary": "Choose a landform preset, fix the sea level and verify slope and elevation before surfacing or scattering.",
"tags": ["terrain", "heightfield", "island", "mountain", "hills", "erosion", "slope", "heightmap", "elevation", "landform"],
"related": ["coastal-terrain", "landscape-composition", "ecosystem-scattering", "ocean-shoreline", "environment-art"]} -->
# Procedural terrain and landforms

## Use when
The scene needs ground that is bigger than a prop: an island, a coast, hills or a mountain range that must be editable, seeded and measured.

## Avoid when
An approved local terrain mesh exists. Import it with `blender_import_file` and measure it instead. Also avoid it for caves or overhangs, which a single-height grid cannot hold.

## Tradeoffs
- The `terrain` recipe builds one height per grid point. It is cheap, UV-mapped and deterministic, and it records `elevation`, `slope` and `shore_distance` for later steps. A heightmap image already in the file can supply the base shape.
- Resolution sets the smallest feature. Cell size is `size / resolution`, so a 400 m island at 192 cells resolves features of about 2 m. Raise it only where the camera can see the difference.
- Erosion is a thermal approximation that relaxes steep slopes and removes spikes. It is not a water or sediment simulation, so do not promise river valleys.
- Name the sea level, or the share of land (`land_fraction`), before building. Everything that touches water depends on it.

## Pattern
Pick the preset for the landform, set `size` from the shot, then read the result before going on. The result states the real land fraction, elevation range and bounds, and `height_hash` is the same for the same seed. Check slopes against what will stand on them: grass and trees tolerate less than rock. Surface the terrain with `terrain-material`, add water with `ocean-surface`, then scatter.

This example measures the steepest slope in a sampled profile of heights taken `cell` metres apart.

```python
heights = args.get("heights", [0.0, 0.4, 1.1, 2.6, 3.0, 3.1])
cell = float(args.get("cell", 2.0))
import math

slopes = [math.degrees(math.atan2(abs(b - a), cell)) for a, b in zip(heights, heights[1:], strict=False)]
__result__ = {"max_slope_degrees": round(max(slopes), 1), "steep_cells": sum(1 for s in slopes if s > 35)}
```

## Pitfalls
- Judging a shape from a lit render. Check `slope` and the elevation range first, because lighting can hide a plateau or a spike.
- Building the island before choosing the camera. A shot of the shore needs its resolution at the shore, not everywhere.
- Moving the terrain after placing assets. Scatter and ocean read world positions, so rerun them or move them together.
- Raising `sea_level` by hand afterwards. Rerun `ocean-surface` so `shore_distance`, `beach` and `wetness` follow.

## Checks
The recorded elevation range and land fraction match the plan. The median slope suits the landform. The same seed gives the same `height_hash` at another location. Top and side views show the shore where the brief puts it.
