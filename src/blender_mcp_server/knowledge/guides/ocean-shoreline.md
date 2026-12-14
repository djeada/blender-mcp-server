<!-- {"version": 1, "domain": "scene", "title": "Ocean water and shoreline contact",
"summary": "Build water out to the horizon, measure depth and shore distance on the terrain and check contact and coverage.",
"tags": ["ocean", "sea", "water", "waves", "shoreline", "foam", "horizon", "depth", "beach", "wetness", "coast"],
"related": ["coastal-terrain", "terrain-modeling", "ecosystem-scattering", "environment-lighting", "landscape-composition"]} -->
# Ocean water and shoreline contact

## Use when
A shot shows open water that must meet land at a real waterline and reach the horizon behind it.

## Avoid when
The task is a fluid simulation, a swimming pool, rain on a surface or a close shot of a single splash. Those need simulation or a different shader.

## Tradeoffs
- `ocean-surface` uses Blender's Ocean modifier on a graded grid: fine near the shore, coarse toward the horizon. It is a visual approximation, with no caustics and no interaction with objects.
- Wave height is the significant wave height in metres. Small values keep contact readable. Large values need a larger `extent` to hide the grid.
- Depth is measured by ray on the real terrain and shore distance to the sea-level contour, so colour, transmission and foam follow the actual shoreline instead of a drawn outline.
- Cycles and EEVEE render water transparency differently. Review in the engine you deliver with.

## Pattern
Make the terrain first and fix the sea level. Run `ocean-surface` with `terrain` and the shot's `camera`. Read `shoreline.points`, `depth_range` and `camera`: `covered` should be true and `uncovered` zero. Give the terrain the masks it writes to `terrain-material` and the scatter. Change the sea level only by rerunning the recipe with a new `sea_level`.

This example estimates significant wave height from sampled displacements, as four times their standard deviation.

```python
import statistics

samples = args.get("samples", [0.12, -0.2, 0.31, -0.05, 0.18, -0.27, 0.02, 0.22])
height = 4 * statistics.pstdev(samples)
__result__ = {"significant_height": round(height, 3), "needs_wide_extent": height > 1.5}
```

## Pitfalls
- A flat plane at the right height with foam painted along a guessed outline. Test contact at the real sea level.
- A short horizon that shows an edge at the top of the frame. Use the camera coverage report.
- Raising the sea after placing assets. Rerun the scatter so nothing floats or drowns.
- Waves taller than the beach profile. They hide the shore, so lower them for contact shots.

## Checks
The waterline matches the terrain at the recorded sea level. The water fills the frame to the horizon, with no edge. Foam sits at the shore and breaks up with noise. Depth is positive over water and negative over land. A small render in the delivery engine looks right.
