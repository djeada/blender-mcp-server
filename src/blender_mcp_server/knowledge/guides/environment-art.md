<!-- {"version": 1, "domain": "scene", "title": "Art direction for outdoor environments",
"summary": "Turn an outdoor brief and references into a shot, a scale, a palette and a budget before building.",
"tags": ["environment", "art direction", "brief", "references", "palette", "scale", "weather", "street", "landscape", "island"],
"related": ["scene-building", "landscape-composition", "coastal-terrain", "environment-review"]} -->
# Art direction for outdoor environments

## Use when
A street, landscape or island needs a coherent sense of place, time of day and weather.

## Avoid when
The shot and art direction are already approved and the remaining task is a local asset or material edit.

## Tradeoffs
- A scale reference such as a curb, doorway or species with a known height keeps kit pieces, ground detail and haze consistent.
- Give each reference a job. One can define framing and another can define ground materials. Pick a limited value and color palette and test it before adding maps.
- Allocate geometry and texture budgets by distance and screen coverage. Reserve close detail for silhouettes, the focal point and reflective surfaces in the shot.
- Use local, licensed references and assets. Record author, source, license and version so replacements can be reviewed.

## Pattern
Write one sentence naming the place, subject, viewpoint, time and weather. Record output aspect, intended camera height, metre scale, image references, palette and geometry, texture and render budgets. Inspect the active project and save a baseline with `blender_project_save`.

For an existing scene, record the unit conversion and active camera before importing reference-sized objects.

```python
scene = bpy.context.scene
units = scene.unit_settings
__result__ = {
    "unit_system": units.system,
    "meters_per_blender_unit": units.scale_length if units.system != "NONE" else None,
    "camera": scene.camera.name if scene.camera else None,
    "resolution": [scene.render.resolution_x, scene.render.resolution_y],
}
```

In a unitless scene, choose and record a convention, such as one Blender unit per metre. A managed pipeline's art direction profile can supply the palette, reference assets and budgets. For a standalone scene, record them alongside the .blend.

## Pitfalls
- Picking separate references with incompatible sun height, shadow color or moisture.
- Putting the same wear on every surface. Tie dirt to drainage and traffic, and use reflections and roughness to show wetness.
- Letting the output aspect or camera height drift after placing detailed assets.

## Checks
The brief names the point of interest, weather and shot. At least one reference dimension agrees with the blockout. Palette, provenance and budgets are written where the next session can find them.
