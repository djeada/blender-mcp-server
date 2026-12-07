# Whole scenes

Ask `blender_workflow` for something like "realistic city street scene with fog at night" and it returns a plan in the `scene` domain: plan, layout, buildings, assets, materials, lighting, atmosphere, camera and render. Each stage names the guide sections, tools and recipes to use. Other scenes get a shorter general plan, and `domain="scene"` forces one.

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
