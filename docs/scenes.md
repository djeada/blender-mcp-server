# Whole scenes

Start with `blender_workflow(task=...)`. The first response gives the workflow ID, stage IDs and the current stage's guides, actions and checkpoint. Read the indicated guide sections, then pass the same brief with `stage=next_stage` to move on. Use `domain="scene"` to choose scene planning explicitly. See [workflow discovery](knowledge.md).

| Example brief | Workflow |
|---|---|
| Model a realistic city street with brick, asphalt and midday light | `street-scene` |
| Create a wet city street at night with shop lights and fog | `street-scene` |
| Build a mountain landscape with a forest, rock and hazy light | `landscape-scene` |
| Make a rocky coastline with wet sand and an ocean horizon | `coastal-scene` |
| Create a tropical island with a lagoon, palms and midday sun | `tropical-island-scene` |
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

## What it does not do

The recipes give a convincing mid-distance street, not a photograph. They make no vehicles, people, vegetation beyond `create-tree`, or lettering on signs; building sides and backs are plain; and surfaces are procedural, without UVs. For close-up realism, import your own models with `blender_import_file`, and use photo textures and an HDRI.

## Importing

`blender_import_file` reads local `.glb`, `.gltf`, `.fbx`, `.obj` and `.usd*` files, and appends objects or collections from `.blend` files named in `names` (omit `names` to list them). It returns the new objects and their world bounds, so a wrong unit scale shows at once. Nothing is downloaded, a failed import removes what it added, and USD imports leave the world and frame range alone.

File access follows the [policy](policy.md): with restricted roots, the file, the files a glTF refers to and any images or libraries the result points at must lie inside them. Appended `.blend` data can carry drivers; Blender's "Auto Run Python Scripts" preference decides whether they run, so keep it off for files you do not trust.

## Fog

Prefer the bounded box of `fog-volume` to a world volume, which in Cycles absorbs all sun and sky light. `blender_shader_graph_edit` accepts volume shader nodes, `blender_world_set` keeps a world volume in place, and `blender_lighting_inspect` lists volumes under `atmosphere`.

## Rendering

`blender_render_still` and `blender_render_animation` take `samples`, and for Cycles `denoise` and `device`. Samples and denoising stay set on the scene. `device` applies to that render only; the GPU choice in Blender's preferences is restored afterwards. For depth of field, give a camera `f_stop` with `focus_distance` or `focus_object`.

## Rigs

| Recipe | For |
|---|---|
| `humanoid-rig` | Bodies from `humanoid-base-mesh`; `fingers` needs an anatomical body. See [character recipes](character-recipes.md#rig-and-weights) |
| `armature-rig` | Any mesh, from joint positions you give. `weights`: `auto` (bone heat), `distance`, `rigid` (each separate part follows one bone) or `none` |
| `wheel-rig` | Vehicles: one control, wheels that roll with the distance and steer. Straight travel only |

There is no walk-cycle or motion retargeting recipe.
