# Whole scenes

Start with `blender_workflow(task=...)`. The first response gives the workflow ID, stage IDs and the current stage's guides, actions and checkpoint. Read the indicated guide sections, then pass that ID with `stage=next_stage` to move on: `blender_workflow(workflow="tropical-island-scene", stage="layout", style="realistic", target="render")`. The task text is not matched again, so rewording it cannot switch plans (see [how a workflow is chosen](knowledge.md#how-a-workflow-is-chosen)). Use `domain="scene"` to choose scene planning explicitly. See [workflow discovery](knowledge.md).

| Example brief | Workflow |
|---|---|
| Model a realistic city street with brick, asphalt and midday light | `street-scene` |
| Create a wet city street at night with shop lights and fog | `street-scene` |
| Build a mountain landscape with a forest, rock and hazy light | `landscape-scene` |
| Make a rocky coastline with wet sand and an ocean horizon | `coastal-scene` |
| Create a tropical island with a lagoon, palms and midday sun | `tropical-island-scene` |
| Tropical island cove matching a reference image, with granite boulders and cumulus | `tropical-island-scene` |
| Build a full indoor scene with a focal table and window light | `general-scene` |

## Plan, preview and review

1. Define shot, references, scale, palette and budgets. Block out the main shapes and set the camera, lens, aspect and horizon before building detail.
2. Test provisional sky, sun and exposure with a small active-camera render. Save separate preview images and stage files such as `blockout.blend`, `surfaces.blend` and `review.blend` using policy-approved output paths.
3. Replace proxies with assets, assign base colors, inspect UVs where needed and bind approved local texture sets. Refine materials, place environmental detail and tune final lighting and atmosphere. Landscapes and coasts can use an editable indexed mesh or local terrain, a water plane, and measured asset placement.
4. Compare a camera render and contact views before the final render. At each stage with `max_revisions`, make at most two targeted correction passes and save the last viable checkpoint with any unresolved findings. Record technical checks and visual review status separately. Use `unreviewed` when nobody has viewed the images. The visual review checklist follows the proposed protocol in [visual review issue #81](https://github.com/djeada/blender-mcp-server/issues/81).
5. Deliver the editable .blend and camera render with a manifest recording camera and render settings, scene units, recipe IDs and versions, seeds and asset provenance.

These are advisory stages and each action is a separate MCP call. Use a scene brief and project files for standalone work. If the scene already uses a persistent asset project, reuse its profile and pinned references. See [pipeline art direction](pipelines.md#profiles).

![A night street with a parked car, rendered with Cycles](showcase/city_night.jpg)

## Recipes

| Recipe | Does |
|---|---|
| `street-block` | Road, curbs, sidewalks, road paint and lamps with lights, wet or dry. Returns where buildings go |
| `building` | One building or a varied row: recessed windows, lit rooms, floor bands, shopfronts, roofs |
| `place-instances` | An object or collection along a path or on a grid, with jitter and gaps |
| `fog-volume` | Bounded fog that thins with height and can be patchy |
| `facade-detail` | Balconies, doors, blade signs, rooftop equipment, treated back and side walls and window interiors for `building` |
| `place-decals` | Cracks, patches, stains, puddles, damp patches, manholes, drains and curb wear, aligned to the surface |
| `street-furniture` | Bollards, benches, hydrants, bins and sign posts without collisions, and anchors for imported cars and people |

Islands, coasts and landscapes add terrain, a slope and shore-aware material, scattering, palms, rocks, an ocean and a sky with a matching sun and clouds. They have their own page: [Landscapes and coasts](landscapes.md).

The picture comes from `python scripts/render_showcase.py city`, which adds a car. The street itself needs only these calls:

```text
blender_recipe_run street-block {"length": 70, "wetness": 0.65, "crosswalk_at": -18, "seed": 3}
blender_recipe_run building     {"name": "Right", "row_length": 70, "location": [7.5, 0, 0], "rotation_z": -90, "floors": 6, "seed": 4}
blender_recipe_run building     {"name": "Left", "row_length": 70, "location": [-7.5, 0, 0], "rotation_z": 90, "floors": 5, "seed": 11}
blender_recipe_run building     {"name": "End", "row_length": 30, "location": [0, 44, 0], "floors": 8, "seed": 7, "lit_fraction": 0.35}
blender_world_set    mode="color" color=[0.012, 0.018, 0.035] on_conflict="new_world"
blender_light_create light_type="SUN" energy=0.08 color=[0.5, 0.65, 1.0] rotation=[50, 20, 30]
blender_recipe_run fog-volume   {"size": [26, 90, 16], "location": [0, 5, 0], "density": 0.018, "patchiness": 0.5}
blender_camera_create location=[2.2, -31, 1.7] look_at=[-0.3, 5, 4.2] lens=32 f_stop=2.8 focus_distance=18 set_active=true
blender_render_still engine="CYCLES" samples=96 denoise=true device="gpu" resolution_x=1280 resolution_y=720
```

## Street detail

`street-block` and `building` keep their fast mid-distance look, and their defaults and output are unchanged: a test pins the geometry they generate. They now also record what they made, so the detail recipes can fit it. A building stores `mcp_building` (size, floors, bays, the shop door and which windows are lit) and a street collection stores `mcp_street` (road and sidewalk widths, curb height, lamp positions and crosswalk). Street objects carry `mcp_region` (`road`, `sidewalk` or `markings`), a small step toward semantic regions ([#80](https://github.com/djeada/blender-mcp-server/issues/80)).

![The same wet night street with balconies, blade signs, weathering decals, furniture and a parked car](showcase/city_detail.jpg)

The picture is `python scripts/render_showcase.py street_detail`: the `city` street plus the three recipes below, through the MCP server.

**`facade-detail`** adds one mesh per building, parented to it, so both move together. `style` is `residential` (balconies with railings, fire escapes), `commercial` (blade signs, air conditioners) or `industrial` (pipes, fire escapes), or `mixed`, which picks a style per building by seed. It adds a street door in place of a ground-floor window on buildings without a shopfront, coping on the parapet, a water tank, vents, air conditioners, a stair bulkhead and an antenna on the roof (placed clear of the building's own roof boxes), pipes, small windows and a fire escape on the back wall (`sides` adds the left and right walls), and curtains, plants, lamps and shelves in front of the lit windows. The interior is silhouettes, not a furnished room, because the building's windows are opaque glass. Measured over four seeds, a 14 m, six-floor residential building with its left wall treated gets 2,400 to 3,800 triangles, and a row of five or six buildings gets 10,000 to 14,800; the same row styled commercial costs 50 to 80% as much and industrial 37 to 50%. `max_triangles` (60,000 by default) makes the recipe refuse before it adds anything.

**`place-decals`** casts a ray to find the surface, turns each decal to the normal, and casts four more to check that the whole footprint lies on one flat piece of surface, so nothing hangs over a curb or a sidewalk edge. Overlapping decals sit at different heights above the surface, 0.4 mm apart, so they never share a depth, and the lowest is `offset` (6 mm) above it. A decal is a quad with UVs. Each kind shares one mesh and one procedural material, and the pattern differs per decal. Two choices keep decals visible on real surfaces. `tone` picks light cracks, patches and stains on dark asphalt and dark ones on pale paving, by the surface's viewport colour. Wetness is separate from darkening: a puddle is dark and mirror-smooth (roughness 0.02), a damp patch is half-smooth (0.22) and a stain is only darker (0.55), and the result lists each kind's roughness. `custom` decals take a loaded image by name, with optional roughness and normal images; paths are never read. Decals cost two triangles each and the default cap is 120. At long range in EEVEE, raise `offset` if they flicker.

**`street-furniture`** puts bollards (in short rows), benches, hydrants, bins and sign posts on the sidewalks, facing the road. It keeps clear of the lamps, the crosswalk, the curb, the building line and each other (`clearance`, 0.3 m), and reports what it rejected and why. Copies of a kind share one mesh. `anchors` makes empties for models you bring: cars parked along the curb and people on the sidewalk, each with a footprint size and a facing in its `mcp_anchor` record. Import or instance a model and give it the anchor's pose (`model.matrix_world = anchor.matrix_world`); the recipe does not make vehicles or people.

Materials on the street and buildings are procedural in object space, in real-world metres, so they need no UVs and tile at a fixed scale whatever the mesh size. Decals have UVs from 0 to 1 on a unit quad. To use photographic PBR sets, give them to a surface with `blender_material_set_texture_set`, or lay them over it as `custom` decals.

For a daytime street, use `sky-weather` and the default decal preset, and put the sun along the street so the road is lit:

```text
blender_recipe_run street-block   {"length": 70, "wetness": 0.15, "crosswalk_at": -17, "seed": 3}
blender_recipe_run building       {"name": "Right", "row_length": 70, "location": [7.5, 0, 0], "rotation_z": -90, "seed": 4}
blender_recipe_run facade-detail  {"target": "Right", "style": "residential", "seed": 1}
blender_recipe_run place-decals   {"target": "Street", "name": "Wear", "seed": 3}
blender_recipe_run street-furniture {"street": "Street", "anchors": {"cars": 3, "people": 4}}
blender_recipe_run sky-weather    {"preset": "clear-tropical-midday", "azimuth": 180, "elevation": 58}
```

For the wet night, raise the street's `wetness`, light the windows, and use the `wet-night` preset, which swaps cracks and stains for puddles and damp patches. Puddles need something to reflect, so keep the lit windows, the lamps and a little sky:

```text
blender_recipe_run street-block   {"length": 70, "wetness": 0.9, "crosswalk_at": -17, "seed": 3}
blender_recipe_run building       {"name": "Right", "row_length": 70, "location": [7.5, 0, 0], "rotation_z": -90, "lit_fraction": 0.6, "seed": 4}
blender_recipe_run facade-detail  {"target": "Right", "style": "mixed", "seed": 6}
blender_recipe_run place-decals   {"target": "Street", "preset": "wet-night", "seed": 5}
blender_world_set    mode="color" color=[0.01, 0.018, 0.04] on_conflict="new_world"
```

One close render of each, 1000 × 640 at 64 Cycles samples with denoising, took 13 s (day) and 17 s (night) on a 20-thread desktop CPU.

## What it does not do

The street recipes give a convincing street from the mid distance to a few metres, not a photograph. They make no vehicles, people or lettering on signs (signs are blank glowing boards), and for plants they rely on `create-tree` or the [landscape recipes](landscapes.md). Balconies are slabs with rails and doors do not open. For close-up realism, import your own models with `blender_import_file`, and use photo textures and an HDRI. Modular kits ([#74](https://github.com/djeada/blender-mcp-server/issues/74)) are not built; the anchors and `mcp_building` records are the hooks for them.

## Importing

`blender_import_file` reads local `.glb`, `.gltf`, `.fbx`, `.obj` and `.usd*` files, and appends objects or collections from `.blend` files named in `names` (omit `names` to list them). It returns the new objects and their world bounds, so a wrong unit scale shows at once. Nothing is downloaded, a failed import removes what it added, and USD imports leave the world and frame range alone.

File access follows the [policy](policy.md): with restricted roots, the file, the files a glTF refers to and any images or libraries the result points at must lie inside them. Appended `.blend` data can carry drivers; Blender's "Auto Run Python Scripts" preference decides whether they run, so keep it off for files you do not trust.

## Fog

Prefer the bounded box of `fog-volume` to a world volume, which in Cycles absorbs all sun and sky light. `blender_shader_graph_edit` accepts volume shader nodes, `blender_world_set` keeps a world volume in place, and `blender_lighting_inspect` lists volumes under `atmosphere`.

## Rendering

`blender_render_still` and `blender_render_animation` take `samples`, and for Cycles `denoise` and `device`. Samples and denoising stay set on the scene. `device` applies to that render only; the GPU choice in Blender's preferences is restored afterwards. For depth of field, give a camera `f_stop` with `focus_distance` or `focus_object`.

## Camera flights

`camera-flight` flies a camera along timed waypoints and checks the flight before anything is rendered. Positions are `{t, xyz}` pairs in seconds. The camera aims at a `target` path of its own, or, with none, at where it will be `look_ahead` seconds later. Both paths are joined with straight segments and smoothed with a Gaussian of `smoothing` seconds (0.35 by default), which rounds corners and leaves the first and last waypoint exactly where they are. Every frame gets a key on `location` and `rotation_quaternion`, so near-vertical views do not flip or wind as Euler keys do, and `roll` banks the camera about its view axis.

```
blender_recipe_run camera-flight {"camera": "Fly", "fps": 24,
  "position": [{"t": 0, "xyz": [0, -40, 8]}, {"t": 4, "xyz": [0, 0, 10]}, {"t": 8, "xyz": [40, 30, 12]}],
  "target": [{"t": 0, "xyz": [0, 0, 2]}, {"t": 8, "xyz": [10, 10, 2]}],
  "limits": {"max_speed": 20, "max_turn_rate": 45},
  "clearance": {"objects": ["Palms", "Buildings"], "surfaces": ["Terrain"], "water_level": 0, "margin": 2},
  "preview": {"frames": 8}}
```

- The result has speed, pitch and turn rate for each second (`per_window`), so the motion can be judged without rendering. A path over `max_speed`, `max_turn_rate` or `max_pitch` is refused with the worst value and its frame, and nothing is changed.
- `clearance` checks every frame against the bounding boxes of the named objects and collections, the height above each surface (straight down) and the distance to its nearest point, and the water level. It names each object that comes within `margin`, with its frames, the closest distance and the frame it happens at. With `fail`, a violation refuses the flight. Move a waypoint, run it again and compare. Distances to objects are to bounding boxes, a lower bound.
- Running it again replaces its own keys and gives the same ones (`key_hash` is the same for the same input). Animation on the camera that it did not make is refused unless `replace_other_keys` is set.
- The flight camera becomes the scene camera, and the scene's frame range and fps are set to the flight, so `blender_render_animation` renders it as it is. For long ranges use `render-frames` ([render memory and crash safety](resource-safety.md)).
- `preview` renders evenly spaced frames into one contact sheet (in Workbench, or with a few Cycles samples on the CPU when Blender runs in the background, since that has no GPU), to review a path before an expensive render. With no `path` the sheet comes back as a picture the client can see; with a `path` it is written there, and `inline: true` returns the picture as well. A sheet over 3 MB stays a file and says so (`inline_skipped`). Pictures come back from a foreground run; give a `path` when running as a background job.

A camera that passes exactly over the vertical (looking straight down, then on to the other side) turns a half circle about its view axis at that frame, because world up has no meaning there. Keep the aim off the vertical, or use `roll`, to avoid it.

## Rigs

| Recipe | For |
|---|---|
| `humanoid-rig` | Bodies from `humanoid-base-mesh`; `fingers` needs an anatomical body. See [character recipes](character-recipes.md#rig-and-weights) |
| `armature-rig` | Any mesh, from joint positions you give. `weights`: `auto` (bone heat), `distance`, `rigid` (each separate part follows one bone) or `none` |
| `wheel-rig` | Vehicles: one control, wheels that roll with the distance and steer. Straight travel only |

`humanoid-motion` animates a walk, run, jump, idle, attack, hit or death on a humanoid rig, and `humanoid-retarget` carries a clip onto another humanoid skeleton (see [character recipes](character-recipes.md#retargeting)).

<table>
<tr>
<td width="50%" valign="top"><img src="showcase/car.gif" alt="A yellow car driving down the wet street with its wheels turning" width="100%"></td>
<td width="50%" valign="top"><img src="showcase/tentacle.gif" alt="A tentacle swaying on a chain of bones" width="100%"></td>
</tr>
<tr>
<td valign="top"><code>wheel-rig</code>: one control moves the car and the wheels roll by themselves.</td>
<td valign="top"><code>armature-rig</code>: a 12-bone spine makes a tentacle sway.</td>
</tr>
</table>
