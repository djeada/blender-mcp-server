<!-- {"version": 1, "domain": "scene", "title": "Landscape composition and camera blockout",
"summary": "Set a camera and horizon early. Use terrain masses, sight lines and depth layers to lead the eye.",
"tags": ["landscape", "composition", "camera", "horizon", "blockout", "forest", "mountain", "valley", "outdoor"],
"related": ["environment-art", "coastal-terrain", "lighting-composition", "environment-review"]} -->
# Landscape composition and camera blockout

## Use when
The land, sky and depth of a shot carry its story, from a forest opening to a view of the ocean.

## Avoid when
A turntable or an orthographic plan drawing already defines the viewpoint.

## Tradeoffs
- Low cameras make near objects large and can hide ground shape. Elevated cameras expose paths and water boundaries.
- A wide lens includes foreground context. Frame a distant landmark with a longer lens when you want less of that context.
- Group nearby shapes and leave space around the focal landmark. Compare its outline against the sky and adjacent terrain at thumbnail size.

## Pattern
Set land and water masses with proxy meshes. Mark foreground, middle distance and horizon, then establish the viewpoint with `blender_camera_create` or `blender_camera_update` and `set_active=true`. Use top and side views to confirm geometry and a small `blender_render_still` at the intended aspect to confirm the shot.

For a perspective or orthographic camera, project world landmarks to frame coordinates. Both horizontal and vertical positions should fall within 0 to 1 for landmarks intended to be visible. Depth is positive in front of the camera.

```python
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

scene = bpy.context.scene
camera = scene.camera
points = args.get("landmarks", [[0, 0, 0], [0, 5, 0], [0, 15, 0]])
projected = [list(world_to_camera_view(scene, camera, Vector(point))) for point in points] if camera else []
__result__ = {"camera": camera.name if camera else None, "frame_coordinates": projected}
```

## Pitfalls
- Placing details before a camera test. A hill or tree row may hide an entire area once you settle on a lens.
- Fine repetitive patterns in the distance. Use a few readable groups and check instance contact on slopes.
- Mistaking an auto-framed inspection view for the composition. Compare active-camera renders at the same aspect.

## Checks
The key landmark fits inside the camera and foreground, middle distance and horizon have room to read. Record camera height and focal length or orthographic scale. Check that the view has no accidental gaps, clipped ground or empty squares at the edge.
