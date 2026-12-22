# Sprites for 2D games

Two recipes turn a 3D character or prop into a sprite sheet. `sprite-render` renders transparent frames from 1, 4 or 8 directions with one fixed scale, canvas and ground anchor. `sprite-atlas` packs those frames into one picture, reduces them to pixel art if you want, and writes JSON a game engine can read. They are catalog recipes, so they run by ID with validated arguments (see the [recipe catalog](recipes.md)); each also runs as a plain script from `examples/library/`.

| Recipe | Does |
|---|---|
| `sprite-render` | Renders a subject (a collection, or an object with its children and the meshes its armature deforms) into `<name>_<clip>_<direction>_<frame>.png` files and a `sprites.json` manifest, then checks every frame for clipping and drift |
| `sprite-atlas` | Reads one or more manifests and writes `<name>.png` and `<name>.json`: reduced, hard-edged, one shared palette, dithered, outlined, trimmed and packed on a grid, then verified |

Both change nothing when they refuse a request, and put the scene back as they found it.

## From a rig to an atlas

```text
blender_recipe_run sprite-render {"subject": "Hero", "output_dir": "/work/hero/walk", "action": "walk",
                                  "directions": 8, "size": [128, 128], "pixels_per_unit": 32,
                                  "preview": {"columns": 8}}
blender_recipe_run sprite-render {"subject": "Hero", "output_dir": "/work/hero/idle", "action": "idle",
                                  "directions": 8, "size": [128, 128], "pixels_per_unit": 32}
blender_recipe_run sprite-atlas  {"manifests": ["/work/hero/walk/sprites.json", "/work/hero/idle/sprites.json"],
                                  "output_dir": "/work/hero/atlas", "name": "hero",
                                  "downscale": 2, "palette": {"size": 24}, "dither": "bayer4",
                                  "outline": {"color": "#10101a"}, "trim": true,
                                  "expect_frames": {"walk": 12, "idle": 4}}
```

Without `path` the `preview` comes back as a picture the client sees: a contact sheet with a row per direction and the anchor marked in red. Give it a `path` for a background job or to keep the file.

To build sheets in a repeatable, versioned way, the pipeline example `sprite` (`blender_pipeline_library action="examples" id="sprite"`) runs both recipes as steps inside a headless run. Each step's `expect` gate fails the run when `checks.ok` is false, so an atlas is never packed from clipped frames. The frames, contact sheet and atlas are kept as the run's artifacts ([pipelines](pipelines.md)).

### Reusing a clip across characters

A clip is a resource of kind `clip`: the `.json` file `animation-clips` writes with `export`, pinned by content like a texture. One build makes the motion and exports it to its `$workdir`; its artifact is registered once, and any template that names the resource plays it on its own character:

```
blender_pipeline_library(project=..., action="create", kind="resource", id="hero-walk-clip",
                         data={"kind": "clip", "file": "<project>/runs/.../walk.json", "license": "MIT"})
```

```json
{"resources": {"walk": {"kind": "clip", "resource": "hero-walk-clip"}},
 "steps": [
   {"id": "body", "recipe": "humanoid-base-mesh", "arguments": {"name": "Imp", "preset": "stocky"}},
   {"id": "rig", "recipe": "humanoid-rig", "arguments": {"object": "Imp"}},
   {"id": "play", "recipe": "animation-clips",
    "arguments": {"operation": "import", "path": {"$resource": "walk"}, "armature": "Imp_Rig", "clip": "imp-walk"},
    "expect": {"missing_bones": []}},
   {"id": "frames", "recipe": "sprite-render",
    "arguments": {"subject": "Imp_Rig", "action": "imp-walk", "clip": "walk", "output_dir": {"$workdir": "frames"}},
    "expect": {"checks.ok": true}}]}
```

A new version of the clip (`update`) marks every asset built from the old one as outdated, and `rebuild` renders them again. The import copies local bone turns, so it fits a rig built the same way; for a skeleton of another size or rest pose use `humanoid-retarget` from a rig that already plays the clip, in an earlier step. The file is checked when registered: it must be a `blender-mcp-clip/1` export with animated channels. The test suite builds exactly this (a clip made in one build, played on a second character in another, four directions, atlas packed).

## Rendering: `sprite-render`

**One camera, never reframed.** The camera is orthographic and orbits the anchor by a set angle for each direction. It never zooms or re-centres, so a clip does not wobble as limbs swing, and frames from different directions, clips and assets line up when a game draws them at the same point. `pixels_per_unit` is the scale (32 by default: a figure 2 units tall measures about 55 pixels from feet to head at 30° elevation, plus the depth of its body), `size` the canvas (16 to 1024 pixels a side), and `elevation` the angle above the ground (30° by default; 90° looks straight down).

**The anchor.** `anchor_px` is the pixel, counted from the top left, where `anchor` falls in every frame. By default `anchor` is the subject's origin dropped to its lowest point, and `anchor_px` is the middle of the canvas width, an eighth of the height up from the bottom. Feet stand on that pixel, a game places the sprite by it, and the manifest records both. `follow_root` keeps the anchor under the origin on every frame, so root motion renders in place.

**Directions.** `directions` is 1, 4 or 8, or a list of names. The names are compass headings on a north-up map seen from the south: `S` faces the viewer, `E` faces the right of the picture, `W` the left, `N` away. Eight views are `S SW W NW N NE E SE`; four are `S W N E`; one is `S`. `forward` says which world axis is the subject's front (`-Y` by default, what Blender's front view shows).

**Frames.** `action` is played on the subject's armature and put back afterwards. `frames` lists frames, or `frame_start`, `frame_end` and `frame_step` give a range; with an action the range defaults to the action's, otherwise to the scene's current frame. One call renders up to 2048 frames, directions times sampled frames.

**Light.** `lighting: "key"` fixes one light and the ambient to the camera, so every direction is lit the same way. `flat` is ambient only, and `scene` keeps the scene's lights, which stay fixed in the world and light each direction differently. The render is Cycles on the CPU with direct light only, a fixed seed and no dithering. The same scene and arguments give the same bytes, because frames are written from their pixels with no date or render time in them. Everything that is not the subject is hidden from the render.

**Checks.** Each frame is measured after it is written. `checks.ok` is false when a frame is empty or its subject touches an edge of the canvas (`clipped`, with the edges), which means the canvas is too small for the pose at that scale. `bounds_outliers` and `ground` are warnings: a frame whose subject is far larger than the others, and ground contact that drifts between frames of a direction.

**Long runs.** `on_exists` is `error` by default; `skip` keeps whole frames that are already there, so a cancelled or crashed run carries on where it stopped, and `replace` writes them again. Run it in the background with `background=true` on a headless transport and it reports progress and honours cancellation like `render-frames` ([render memory and crash safety](resource-safety.md)).

`sprites.json` (format `blender-mcp-sprites/1`) holds the view settings, the render settings, the clip (name, loop, frames, fps) and one record per frame: file, direction, frame, anchor, opaque bounding box and sha256. `complete` is false until every frame is there.

## Packing: `sprite-atlas`

The steps run in this order, and each is optional:

1. **Reduce** (`downscale`, `resample`): shrink by a whole factor, by the centre pixel (`nearest`) or the average weighted by alpha (`box`). Reduce a 128-pixel render by 2 to 4 for chunky pixel art.
2. **Harden alpha** (`alpha_threshold`): every pixel becomes opaque or clear, so edges are not blurred against the background. `0` keeps partial alpha.
3. **Palette** (`palette`): one palette for every frame of every clip, so the sheet does not shimmer between frames. `size` finds that many colours by median cut over all frames, and `colors` gives fixed `#rrggbb` values.
4. **Dither** (`dither`): `bayer2`, `bayer4` or `bayer8` ordered dithering toward the palette, stable between frames because the pattern follows the pixel, not the subject.
5. **Outline** (`outline`): one pixel of `color` around the subject, with 4 or 8 connectivity.
6. **Enlarge** (`upscale`): repeats every pixel, for engines that cannot scale nearest-neighbour.
7. **Trim and pack** (`trim`, `layout`, `columns`, `padding`, `extrude`, `max_size`, `power_of_two`): each frame is cut to its opaque box and the offset recorded; `rows` puts a row per clip and direction, `grid` fills in order. `extrude` repeats edge pixels outward so filtering does not bleed, and an atlas over `max_size` is refused, never shrunk.

**Verification.** `checks` reports empty and clipped frames, pixels outside the palette, a frame count that differs from `expect_frames` (`{clip: frames per direction}`), anchor drift between frames, and overlapping or out-of-bounds rects. `ok` is false if any of them fails. Manifests are checked for their format and each frame's sha256 before it is used, so a stale or edited frame is refused.

**Output.** `<name>.png` is the atlas, written deterministically; `<name>.json` (format `blender-mcp-sprite-atlas/1`) lists, per clip and direction, each frame's `rect` in the atlas, its `offset` and `source_size` (where the trimmed rect sits inside the full frame), its `pivot` (the anchor, in pixels from the top left of the rect), `duration_ms` and the source file, plus the pixel-art settings, the palette, the source manifests with their hashes and the checks. `preview` returns the atlas on a checkerboard, and with `animation` (an absolute `.png` path, and `clip` to pick the clip; the first by default) also writes an animated PNG of that clip: every direction side by side at the clip's rate and loop setting, on the same checkerboard, so a walk cycle can be watched before it goes into an engine. It is lossless and reproducible, and a refusal (an unknown clip, a preview over 16 MB) happens before any file is written.

The atlas builder also runs outside Blender with NumPy. From the repository root, load the shared
PNG helpers along with the recipe. The tests compare the hashes produced with and without Blender.

```python
from addon.script_source import read_script

source = read_script("examples/library/sprite_atlas.py")
scope = {"args": {"manifests": ["/work/hero/walk/sprites.json"], "output_dir": "/work/hero/atlas"}}
exec(source, scope)
print(scope["__result__"])
```

With the installed server, `get_recipe("sprite-atlas").source()` from
`blender_mcp_server.recipes` returns the same assembled code. Give the preview, atlas and
animation distinct paths so none of them overwrites a source frame or manifest.

## Using the atlas in Godot

This GDScript builds a `SpriteFrames` resource from the JSON, one animation per clip and direction (`walk_S`, `walk_SE` and so on). The anchor is the node's origin, so `offset` is minus the pivot taken in the full frame (`pivot` plus `offset`). The test suite runs exactly this code in Godot 4.7.2 (headless, when a `godot` binary is available): it rebuilds every frame of a walk and an idle clip from the atlas, and each one matches the rendered picture pixel for pixel when the atlas only trims and packs (`alpha_threshold: 0`).

```gdscript
func load_frames(json_path: String, atlas: Texture2D) -> SpriteFrames:
    var data: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(json_path))
    var frames := SpriteFrames.new()
    frames.remove_animation("default")
    for clip in data["clips"]:
        for direction in clip["directions"]:
            var animation := "%s_%s" % [clip["name"], direction["name"]]
            frames.add_animation(animation)
            frames.set_animation_speed(animation, clip["fps"])
            frames.set_animation_loop(animation, clip["loop"])
            for frame in direction["frames"]:
                var rect: Array = frame["rect"]
                var offset: Array = frame["offset"]
                var source: Array = frame["source_size"]
                var texture := AtlasTexture.new()
                texture.atlas = atlas
                texture.region = Rect2(rect[0], rect[1], rect[2], rect[3])
                texture.margin = Rect2(offset[0], offset[1], source[0] - rect[2], source[1] - rect[3])
                frames.add_frame(animation, texture)
    return frames

func pivot_of(data: Dictionary) -> Vector2:
    var frame: Dictionary = data["clips"][0]["directions"][0]["frames"][0]
    return Vector2(frame["pivot"][0] + frame["offset"][0], frame["pivot"][1] + frame["offset"][1])

# sprite: AnimatedSprite2D
#   sprite.sprite_frames = load_frames("res://hero.json", preload("res://hero.png"))
#   sprite.centered = false
#   sprite.offset = -pivot_of(data)
#   sprite.texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST
#   sprite.play("walk_S")
```

Pick the animation from the character's heading: with 8 directions, round the angle to the nearest 45° and use that direction's name. `fps` in the metadata is what you set in `sprite-atlas` (12 by default); the frames carry no timing of their own beyond `duration_ms`.

## Limits

- `sprite-render`: 2048 frames per call, 1024 pixels a side, 400 million pixels over all frames.
- `sprite-atlas`: 16 manifests, 4096 frames, 300 million source pixels (the frames are held in memory together), atlas side up to `max_size` (2048 by default, 8192 at most).
- Cycles on the CPU is the default and the reproducible choice; `device: "gpu"` is faster, but its output is not promised to repeat across machines.
- Direct light only, so there is no bounce light or soft contact shadow. Add a baked shadow blob under the character in the game, or set `shadows: true` for self-shadowing.

## Icons and portraits: `icon-render`

`icon-render` turns 3D items into inventory icons and characters into portraits. Each entry of `objects` (an object with its children, or a collection) becomes one square picture per entry of `sizes`, written as `<object>_<size>.png` beside an `icons.json` manifest.

```text
blender_recipe_run icon-render {"objects": ["Sword", "Shield", "Potion"], "output_dir": "/work/icons",
                                "sizes": [64, 128], "roll": 45, "background": "rarity", "rarity": "epic",
                                "frame": true, "palette": {"size": 32}}
blender_recipe_run icon-render {"objects": ["Hero_Rig"], "kind": "portrait", "output_dir": "/work/portraits",
                                "name": "hero", "sizes": [256]}
```

- **Framing.** `fit` fills each picture up to `margin`, whatever the item's size. `shared` gives all icons of the call one scale, so a dagger stays smaller than a greatsword.
- **View.** `azimuth` 0 looks at the front (-Y), `elevation` looks down, and `roll` tilts the picture: 45 suits swords and staffs.
- **Portraits** frame a square 1.6 heads high round the bone named `head` (or `bone`). Without one the top of the subject is used, and a note says so. Shoulders are meant to leave the picture, so only the top edge is checked.
- **Look.** Three `lighting` presets are fixed to the view, so every item is lit the same. `background` is transparent, a colour, or a glow in the `rarity` colour (common grey, uncommon green, rare blue, epic purple, legendary gold); `frame` adds a border. One `palette` covers every icon of the call.
- **Regenerating.** Each record carries a `source_digest` of the shape, pose and materials. When it differs from the digest of a new call, the icon is out of date. In a [pipeline](pipelines.md) a changed resource already marks the asset stale, and `rebuild` renders it again.

## Effect flipbooks: `vfx-flipbook`

`vfx-flipbook` renders an animated effect into one grid of pictures, the format particle systems in game engines read. It writes `<name>.png`, `<name>.json` and `<name>_preview.png`, an animated PNG to look at.

```text
blender_recipe_run vfx-flipbook {"preset": "explosion", "output_dir": "/work/vfx", "frames": 16, "size": [128, 128]}
blender_recipe_run vfx-flipbook {"objects": ["Portal"], "output_dir": "/work/vfx", "name": "portal", "frames": 24,
                                 "frame_start": 1, "frame_end": 49, "loop": true, "alpha": "premultiplied"}
```

- **Source.** `objects` renders what is animated in the scene, sampled evenly over the range. `preset` generates an `explosion`, `fire`, `magic` (with `color`) or `smoke` effect from textured cards that face the camera, and removes it again. `seed` varies it. Presets are stylized cards, not fluid simulations.
- **One camera** covers everything the effect reaches in any sampled frame, so nothing is reframed or cut while it plays.
- **Loops.** With `loop` the sampling stops one step short of `frame_end`, which shows the same as the first frame. `checks.seam` compares the step from the last picture to the first with the usual step, both in changed pixels and in how far the effect jumps; `checks.ok` needs a ratio of at most 2.
- **Alpha.** `straight` is what most sprite shaders expect; light that covers nothing, such as a glow, becomes opacity. `premultiplied` keeps such light with little or no alpha, for a blend of One, OneMinusSrcAlpha. In Godot set the material's blend mode to *Premult Alpha*.
- **Playing it in Godot:** give a `Sprite2D` the PNG, set `hframes` and `vframes` to the JSON's `grid`, and step `frame` at its `fps`; or use a `CanvasItemMaterial` with `particles_animation` for particles.

Icons and flipbooks are rendered with Cycles on the CPU with a fixed seed: the same scene and Blender build give the same bytes, and another build can differ slightly.
