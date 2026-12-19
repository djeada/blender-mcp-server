<!-- {"version": 1, "domain": "animation", "title": "Animation clips and playback",
"summary": "Plan timing, transfer motion between rigs and check loops, root motion and foot contact.",
"tags": ["animation", "motion", "keyframe", "retarget", "clip", "walk cycle", "foot sliding", "root motion"],
"related": ["rigging", "sprite-sheets", "game-optimization"]} -->
# Animation clips and playback

## Use when
A named action must play at the right speed, loop cleanly or move to another rig. For a single object's transform, use `blender_keyframe_add` and inspect the keys with `blender_keyframe_list`.

## Avoid when
An object should always follow a parent or a driver. Keying every frame makes later changes difficult.

## Tradeoffs
A clip exported by `animation-clips` carries local bone motion, timing and events. Import it directly when the rigs share bone names, rest axes and hierarchy. For different proportions, compare rest poses with `humanoid-retarget` and transfer the motion into a new action. Compare the stride in world units after scaling.

## Pattern
Choose a frame rate and duration first. Sampling both endpoints at inclusive integer frames produces one more sample than the number of intervals between them. The playback rate includes Blender's FPS base.

```python
scene = bpy.context.scene
fps = scene.render.fps / scene.render.fps_base
first, last = scene.frame_start, scene.frame_end
__result__ = {"fps": fps, "samples": last - first + 1, "seconds_between_endpoints": (last - first) / fps}
```

Name the action before creating the next one. Use `animation-clips` to set its range, loop, FPS, root bone and events. Apply the clip, then inspect contact, passing and extreme poses. Test the first two frames again after the last.

## Pitfalls
A duplicated endpoint can add a visible pause to a loop. A character can move twice as far as intended if both the engine and the root bone move it. Choose who supplies translation. Record contact events at the actual planted frames.

## Checks
Run `animation-check` at the intended travel speed. Compare the first and last poses, horizontal root travel, and the distance each planted foot moves. Check a representative stride in the target viewer after export.
