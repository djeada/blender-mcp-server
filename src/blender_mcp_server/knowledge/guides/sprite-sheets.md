<!-- {"version": 1, "domain": "animation", "title": "Directional sprite sheets",
"summary": "Keep pixel scale and ground contact consistent across poses, directions and trimmed atlas frames.",
"tags": ["sprite", "spritesheet", "sprite sheet", "pixel art", "atlas", "palette", "anchor", "pivot", "direction"],
"related": ["animation-clips", "rigging", "engine-godot"]} -->
# Directional sprite sheets

## Use when
A prop or animated character should look stable when a 2D game swaps frames or directions. Start with a fixed orthographic view, a measured scale and one ground point.

## Avoid when
The player can move the camera freely around the subject. Consider a 3D asset for arbitrary view angles.

## Tradeoffs
More directions smooth turns and increase render time and texture memory. Trimming saves space but the game must place each rectangle by its own pivot. A shared palette helps prevent flicker between frames.

## Pattern
Choose canvas size, pixels per unit and a ground anchor. Reserve room for the widest pose, including equipment. Use `sprite-render` on a few extreme frames first. Inspect the contact sheet for every direction, then render the full clip into its own directory. Keep scale, anchor and forward axis fixed for the next clip.

This example estimates the raw RGBA bytes before packing. Replace the sample counts with those of the planned clips.

```python
width, height = 128, 128
directions = 8
frames = {"walk": 12, "idle": 4}
count = sum(frames.values()) * directions
__result__ = {"frames": count, "rgba_bytes": width * height * 4 * count}
```

## Pitfalls
A new crop or a moving origin can make feet slide. For a translating character use `follow_root` when the game supplies the motion. Put each clip in a separate directory so a saved manifest still points to the right frames. Re-render after changing a pose or camera.

## Checks
Require `checks.ok` from the frame render. Review ground drift and bounds warnings. Pass all manifests to `sprite-atlas` with `expect_frames` set to the number of frames per direction for each clip. Check for overlap, missing frames and palette errors. Preview the loop, then test the pivots and frame durations in the game with nearest-neighbour filtering.
