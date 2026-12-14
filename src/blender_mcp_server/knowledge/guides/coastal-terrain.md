<!-- {"version": 1, "domain": "scene", "title": "Coastal terrain and shore blockouts",
"summary": "Establish a common sea level and derive land, dry beach and shore placement from measured terrain.",
"tags": ["coast", "coastal", "shoreline", "terrain", "sea level", "beach", "island", "water", "slope"],
"related": ["environment-art", "landscape-composition", "pbr-materials", "environment-lighting"]} -->
# Coastal terrain and shore blockouts

## Use when
An island, beach or cliff meets water in the shot, or a landscape needs a measurable elevation profile.

## Avoid when
The task is to tune an existing water material or run a fluid simulation.

## Tradeoffs
- A simple plane at sea level and a coarse terrain mesh are enough to test composition and shore contact.
- Use an approved local terrain mesh, a seeded `terrain` with its `ocean-surface`, or supply vertices and faces to `indexed-mesh`. Small-scale displacement can refine a mesh while preserving the approved landform. Recheck contact after changing elevations.
- Use image textures with prepared UVs or real-scale procedural mapping. Keep rock, dry sand and wet sand separate enough to tune roughness and normal detail.
- Use licensed local plants and rocks for recognizable foreground species and geology. Place them at measured contact points on slopes.

## Pattern
Record land extents, vertical range and sea level in the same world units. Move a water plane to that level and size it to fill the camera. Use terrain profiles to find where the shore actually crosses the water surface. Place sand, wet bands and beach assets around those crossings.

This example linearly interpolates the shore along one sampled transect, specified as pairs of distance and world elevation.

```python
sea_level = float(args.get("sea_level", 0))
profile = args.get("profile", [[0, -0.5], [2, 0.5], [4, 2]])
crossings = []
for (start, low), (end, high) in zip(profile, profile[1:], strict=False):
    if (low < sea_level) != (high < sea_level):
        crossings.append(start + (sea_level - low) * (end - start) / (high - low))
__result__ = {"sea_level": sea_level, "shore_distances": sorted(set(crossings))}
```

## Pitfalls
- Adding bands of foam to a guessed outline. Test contact at the real sea level first, especially in coves and on slopes.
- Floating vegetation or rocks across a fixed-height scatter grid. Inspect placement in side views.
- Treating wet sand as a darker color alone. Tune roughness and check the glancing reflection under the scene's lighting.

## Checks
Top and side views show the water plane meeting the terrain at the recorded elevation. The water fills the camera to the horizon. Dry assets stay above water, and contact is visible in close views.
