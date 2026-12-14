<!-- {"version": 1, "domain": "scene", "title": "Reviewing photorealistic environments",
"summary": "Save comparable camera renders, check measurable scene properties and record visual review evidence.",
"tags": ["photorealism", "environment", "review", "render", "checkpoint", "composition", "exposure", "contact sheet"],
"related": ["environment-art", "landscape-composition", "lighting-diagnosis", "render-engines", "scene-building"]} -->
# Reviewing photorealistic environments

## Use when
A complete scene needs evidence for composition, materials, lighting and delivery.

## Avoid when
A single diagnostic, such as mesh topology or a missing map, can answer the request on its own.

## Tradeoffs
- A low-resolution render from the active camera shows composition and exposure cheaply. A detail crop or contact view exposes floating assets, material seams and repetition.
- Keep camera, aspect and viewing transform fixed between comparisons. Change one variable at a time and use the same lighting unless lighting itself is under review.
- Record measurable checks and visual judgments in separate fields. A person or a client that can read images can review the render. Use `unreviewed` when nobody has viewed it.

## Pattern
Use `blender_render_still` for the actual shot and `blender_view_capture` for top, side and detail inspection of a named object or collection. Save separate .blend and image files for the blockout, surface pass and final review. At a stage with `max_revisions`, make up to that many targeted changes and rerender after each. Record unresolved findings with the last viable saved checkpoint.

Include render and camera settings with the evidence so later reviews can reproduce the framing.

```python
scene = bpy.context.scene
render = scene.render
camera = scene.camera
__result__ = {
    "camera": camera.name if camera else None,
    "camera_to_world": [list(row) for row in camera.matrix_world] if camera else None,
    "lens_mm": camera.data.lens if camera and camera.data.type == "PERSP" else None,
    "engine": render.engine,
    "resolution": [render.resolution_x, render.resolution_y, render.resolution_percentage],
    "view_transform": scene.view_settings.view_transform,
    "exposure": scene.view_settings.exposure,
}
```

## Pitfalls
- Changing framing to hide an issue during a material comparison.
- Tuning high sample counts before checking silhouette, exposure and asset contact.
- Losing provenance by overwriting the previous render or leaving the scene settings undocumented.

## Checks
- Technical evidence covers scale, ground and water contact, image bindings, UVs where used, geometry and texture budgets, camera coverage and exposure or clipping.
- Visual evidence uses the camera view and contact views to assess focal point, depth, plausible scale and materials, vegetation, lighting, atmosphere, repetition and artifacts. Record the reviewer kind, status and evidence.
- The final .blend and image reopen. The accompanying manifest records camera and render settings, scene units, recipe IDs and versions, seeds and asset sources and licenses.
