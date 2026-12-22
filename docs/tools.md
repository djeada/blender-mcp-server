# Tool Reference

The server advertises all of these by default. [Tool profiles](profiles.md) explains how to advertise fewer and discover the rest on demand.

Object, material, collection, keyframe and job listings accept `limit` and `offset`, and then report `total` and `next_offset`. Without them they return everything, except in [compact output](profiles.md#compact-output).

### Recipes

`blender_recipe_search`, `blender_recipe_get` and `blender_recipe_run` run reviewed scripts by ID. See [Recipe catalog](recipes.md).

`blender_journal_get` reads the project's journal of those runs and `blender_journal_replay` rebuilds a scene from it. See [Journal and replay](#journal-and-replay).

### Modeling Knowledge

`blender_workflow`, `blender_guide_search` and `blender_guide_get` give staged modeling, surfacing and lighting plans and short technique guides offline. See [Modeling knowledge](knowledge.md).

### Asset Pipelines

| Tool | Description |
|---|---|
| `blender_pipeline_project` | Create (`init`), inspect, back up, export and import an asset project |
| `blender_pipeline_library` | Versioned resources, profiles, templates and assets; verify, impact and contact sheets; `find` and `acquire` licensed HDRIs, PBR sets and models ([acquisition](acquisition.md)) |
| `blender_pipeline_run` | Plan, start, review, resume, cancel and rebuild headless builds |
| `blender_pipeline_asset` | Files by role, saved revisions and diffs, reviews, variants, named parts, style, engine checks and disk use |

See [Asset pipelines](pipelines.md) and [Acquiring licensed assets](acquisition.md).

### Scene Inspection

| Tool | Description |
|---|---|
| `blender_scene_get_info` | Scene metadata — name, frame range, render engine, resolution, object count |
| `blender_scene_list_objects` | List objects with stable name sorting, optional filters (`type`, `name` substring, `collection`, `visibility`) and pagination (`limit`, `offset`); returns total matches |
| `blender_object_get_transform` | Get position, rotation, and scale of an object by name |
| `blender_object_get_hierarchy` | Parent/child hierarchy tree (full scene or subtree), optionally limited by `max_nodes` and `max_depth`, with `offset` paging the top level |

### Scene queries

`blender_scene_query` answers bounded, read-only questions that otherwise need a script. It never changes the scene, the selection or the active object, it reads evaluated objects (so modifiers and displacement count), and the same arguments give the same numbers, rounded to four decimals. It also runs in ordered batches (as `scene.query`) and, in the compact profile, through `blender_capability_describe`, as one action with an `operation`.

| `operation` | Arguments | Returns |
|---|---|---|
| `surface_sample` | `points`: up to 2,000 `[x, y]`; `surfaces`: mesh objects; optional `water_level` or `water` (an object), `attributes` | Per point the first surface hit from above: `z`, face `normal`, `slope_degrees`, and `hit: false` off the surface. With a water level, `distance_to_water`: horizontal distance to the waterline, positive on land and negative under water, `null` if the surface never meets the level. `attributes` such as `elevation` or `color.g` are interpolated from per-vertex values. The level defaults to the sea level in a terrain's `mcp_terrain` record. With several surfaces the highest hit wins and the row names it |
| `project` | `points`: `[x, y, z]`, and/or `objects` (names or collections, sorted by name); optional `camera` (default: the active one), `anchor` (`origin`, `center` or `base`), `occlusion` | `x` and `y` from the top left of the frame (0 to 1), `depth` in metres along the view axis, `inside` for the anchor, and for objects the projected `bounds` `[x0, y0, x1, y1]` with `overlaps` (any part in the frame), or `partly_behind`. With `occlusion`, whether another object is hit first (`occluded`, `occluder`) |
| `clearance` | `points`: a path of 2 to 2,000 `[x, y, z]` vertices; `objects`, `surfaces` and/or `water_level` or `water`; `margin`, `step`, `mesh` | `min_distance` to the nearest object and where (`path_index`: vertex number plus the fraction along the next leg, so 3.5 is halfway between vertices 3 and 4), `closest` offenders, then per surface `min_height` (above the ground under the path) and `min_distance` (3D), and the water's `min_height`. A `margin` adds `violations`: everything nearer than that |
| `bounds` | `objects`: names or collections | Per name its world `min`, `max`, `size`, `center` and object count, and the `combined` box. An instanced collection counts as the instanced geometry |
| `render_memory` | optional `resolution` `[width, height]` and `engine` | A rough estimate of the memory a render needs on top of what the process holds: `triangles` (subdivision at render level), `instances`, `images`, `volumes`, the three `largest` objects with their `render_factor`, `parts_mb`, `needed_mb`, `process_mb`, `predicted_peak_mb` and `available_mb`. See [render memory](resource-safety.md) |

Distances to objects use their bounding boxes by default, which are a lower bound and 0 inside the box. `mesh=true` measures the evaluated surface instead (from each path sample, not from inside) for the nearest meshes, up to 300, and says how many it measured. The path is sampled every `step` metres (default 0.25), widened when the path and obstacles would make more than 20,000 samples or 60 million box distances, and the reply states the `step` used, so a minimum can overestimate by at most half of it. `limit` and `offset` page `samples`, `items` and `closest`, as in other listings.

```text
blender_scene_query operation="surface_sample" surfaces=["Terrain"] points=[[12, -4], [30, 9]] attributes=["shore_distance"]
blender_scene_query operation="project" objects=["Palms"] camera="Cam" occlusion=true limit=20
blender_scene_query operation="clearance" points=[[0, -40, 6], [0, 0, 5], [30, 40, 9]] objects=["Scatter"] surfaces=["Terrain"] water_level=0 margin=1.5
```

### Mesh Diagnostics

`blender_mesh_inspect` checks one mesh object by `name` without changing the scene, selection, mode or geometry. It works through the live bridge and in ordered batches (as `mesh.inspect`).

| Parameter | Default | Meaning |
|---|---|---|
| `source` | `raw` | Mesh described by bounds, vertex groups, components, material face counts, findings and element IDs: `raw` (the object's mesh data) or `evaluated` (after modifiers and shape keys) |
| `check_duplicates` | `false` | Also look for vertices within `tolerance` of each other |
| `include_regions` | `false` | Add local bounds for each vertex group and each used material index |
| `tolerance` | `1e-5` | Distance in local units (0–1,000) for duplicate vertices and zero-area faces |
| `max_ids` | `10` | Sample element IDs per finding, and the number of components listed (0–100) |
| `element_budget` | `500000` | Largest mesh to analyze, counted as vertices + edges + face corners (up to 2,000,000) |

`counts.raw` and `counts.evaluated` are always reported. `evaluated` uses **viewport** settings, so a modifier hidden in the viewport is left out and Subdivision uses its viewport level, not its render level. Blender does not evaluate objects that are disabled in viewports or excluded from the view layer. For those, `counts.evaluated` is `null`, `world_transform_current` is `false` (world bounds may be out of date), and `source="evaluated"` fails. Element IDs from an evaluated mesh do not index the raw mesh.

Coordinates are Blender's right-handed, Z-up system. `bounds.local` is in object space, before the object's transform. `bounds.world` is the axis-aligned box around the transformed vertices. Both use Blender units, as `[x, y, z]` rounded to six decimals. Component and region bounds are local. `tolerance` ignores object scale.

| Check | Severity | Reports |
|---|---|---|
| `non_finite_vertices` | error | NaN or infinite coordinates (left out of bounds) |
| `non_manifold_edges` | error | Edges with more than two faces |
| `zero_area_faces` | error | Faces whose width (twice the area over the longest side) is within `tolerance` |
| `inconsistent_winding` | error | Two adjacent faces whose normals disagree |
| `loose_vertices`, `loose_edges` | warning | Geometry that is not part of an edge or a face |
| `duplicate_vertices` | warning | Opt-in. Vertices within `tolerance` of an earlier one; chains are not merged transitively |
| `boundary_edges` | info | Edges with one face: a hole, or an intentionally open surface |

`summary.status` is `errors`, `warnings` or `ok`. It only covers `checks_run`; `checks_skipped` lists the rest. Boundary edges and separate components are often intentional and do not change the status. `summary.closed_edge_manifold` means every edge has exactly two faces. Faces that meet only at a vertex, self-intersections and inward-facing normals on a consistently wound mesh are not detected.

Lists of material slots, vertex groups, modifiers and regions stop at 64 entries and set `truncated`. A mesh over `element_budget` fails with `budget_exceeded`, and the error details include the element counts. Meshes in Edit Mode are rejected because their stored data is stale.

### Scene Organization

| Tool | Description |
|---|---|
| `blender_collection_create` | Create a collection, optionally under a `parent` collection |
| `blender_collection_list` | List collections with object counts |
| `blender_collection_rename` | Rename a collection (returns the canonical name — Blender appends `.001` on collision) |
| `blender_collection_add_object` | Move an object into a collection, leaving its previous collection(s) |
| `blender_collection_remove_object` | Remove an object from a collection; orphans are re-linked to the scene root |
| `blender_object_rename` | Rename an object (returns the canonical name after collision handling) |
| `blender_object_parent` | Parent an object; `keep_transform=true` preserves the world transform. Self/descendant parenting is refused |
| `blender_object_unparent` | Clear an object's parent; `keep_transform=true` bakes the world transform first |
| `blender_import_file` | Import a local `.glb`, `.gltf`, `.fbx`, `.obj` or `.usd*` file, or append from `.blend`; see [importing](scenes.md#importing) |

### Timeline & Animation

| Tool | Description |
|---|---|
| `blender_timeline_get` | Get current frame and scene frame range |
| `blender_timeline_set` | Set current frame and/or frame range |
| `blender_keyframe_add` | Insert a keyframe on `location`, `rotation` (degrees) or `scale`, optionally setting its value and interpolation (`BEZIER`, `LINEAR`, `CONSTANT`); reports inserted vs. overwritten |
| `blender_keyframe_list` | List keys per channel (index, frame, value — rotation stored as radians) |
| `blender_keyframe_remove` | Remove key(s) at a frame; reports how many were removed |
| `blender_driver` | List, add or remove drivers. A driver makes a property follow an expression of `frame`, numbers, named variables and math functions (`frame / 24`, `sin(frame * 0.1)`): it is parsed, never run as Python, so attribute access, indexing, strings and other calls are refused. See [drivers](#drivers) |

Keyframe tools cover a small allowlist of object transforms; full rigging, constraints and fcurve editing remain
available through `blender_python_exec` and the script library (e.g. `examples/library/keyframes.py`).

### Object Manipulation

| Tool | Description |
|---|---|
| `blender_object_create` | Create primitives: `cube`, `sphere`, `cylinder`, `plane`, `cone`, `torus` |
| `blender_object_delete` | Delete an object by name |
| `blender_object_translate` | Move — absolute `location` or relative `offset` |
| `blender_object_rotate` | Set rotation `[x, y, z]` in degrees (default) or radians |
| `blender_object_scale` | Set scale `[x, y, z]` |
| `blender_object_duplicate` | Duplicate with optional new name |

### Camera & Lighting

| Tool | Description |
|---|---|
| `blender_camera_create` | Create a camera — `name`, `location`, orientation via `rotation` (degrees) or `look_at` `[x, y, z]` target, `projection` (`PERSP`/`ORTHO`), `lens` (mm, PERSP), `ortho_scale` (ORTHO), `clip_start`/`clip_end`, `set_active`; depth of field with `f_stop` and `focus_distance` or `focus_object`, off with `depth_of_field=false` |
| `blender_camera_update` | Update an existing camera by `name` with any of the camera settings above |
| `blender_light_create` | Create a light — `light_type` (`POINT`, `SUN`, `SPOT`, `AREA`), `color` `[r, g, b]` (0–1), `energy`, `size`, `size_y` (AREA), `angle` (SUN, degrees), `spot_angle`/`spot_blend` (SPOT), `look_at` |
| `blender_light_update` | Update an existing light by `name` with any of the light settings above |
| `blender_light_link` | Light linking (Blender 4.0+): `receivers` limit which objects a light shines on, `blockers` which objects cast its shadows; `list`, `set` and `clear`. See [light linking](#light-linking) |
| `blender_lighting_inspect` | Read-only report of the scene's lights, active camera, world, render engine and color management |
| `blender_color_management_set` | Change `view_transform`, `look`, `exposure`, `gamma` or `display_device` |

Both light tools also accept `shape` (`SQUARE`, `RECTANGLE`, `DISK`, `ELLIPSE`; AREA only; `size_y` needs
`RECTANGLE` or `ELLIPSE`) and `temperature` in kelvin (1667–25000) instead of `color`.

`energy` is in watts, except for `SUN` lights, where it is irradiance in W/m². `size` is a radius for `POINT` and
`SPOT` and a width for `AREA`, in Blender units. `angle`, `spot_angle` and `rotation` are in degrees.
`temperature` sets the light's linear color to an approximation of a black body at that temperature, scaled so the
strongest channel is 1. It changes color, not energy. On Blender 4.5+ it also turns off the light's own
`use_temperature` option, which would otherwise apply a second time.

A request is checked against the light's final type before anything changes: a rejected create makes nothing, and a
rejected update leaves the light as it was. Parameters that do not apply to the chosen type (e.g. `spot_angle` on
a `POINT` light) return an explicit error instead of being silently ignored.

If several objects share a light's data (linked duplicates), changing anything except the transform fails and names
them. Pass `shared_data="update_all"` to change every user, or `"make_single_user"` to give this object its own copy
first.

#### Inspect and color management

`blender_lighting_inspect` lists lights in name order (`limit`, `offset`; paged automatically in compact output).
Each has its world position, the direction it shines (except `POINT`), energy and unit, linear color, settings for
its type, shadow and visibility flags, its data name, and `data_shared_by` when shared. The report also has the
active camera, a world summary (`color`, `environment`, `sky`, `custom` or `none`), engine, resolution and samples,
and the color management settings. `include_options=true` adds the valid view transforms, looks and display devices.

Valid names come from Blender's color configuration and differ between versions; the `look` list also depends on the
view transform. `blender_color_management_set` changes only the settings you pass, in the order display, view
transform, look, exposure (stops, −32 to 32), gamma (0–5). If any is invalid, nothing changes and the error lists
the valid values. When Blender adjusts a setting you did not pass, such as resetting an incompatible look,
`adjusted_by_blender` reports it. Color management affects renders and image output, not light energy. For advanced camera rigging, see [`examples/library/camera.py`](../examples/library/camera.py).

Example — frame and light a product shot:

```
blender_camera_create(name="ProductCam", location=[3, -3, 2], look_at=[0, 0, 0.5],
                      lens=85, clip_start=0.1, clip_end=100, set_active=true)
blender_light_create(light_type="AREA", name="KeyLight", location=[2, -2, 3],
                     look_at=[0, 0, 0.5], energy=400, color=[1.0, 0.97, 0.92],
                     size=2, size_y=3)
```

### Lighting rigs and framing

![The five rigs on a character and a metal product: three-point, softbox, portrait, low-key and turntable](images/lighting-rigs.png)

*Columns: `three_point`, `studio_softbox`, `portrait`, `low_key`, `turntable`. Reproduce with `blender -b --factory-startup --python scripts/render_lighting_examples.py -- sheet.png` (Cycles on the CPU, generated subjects, nearly black world).*

`blender_lighting_rig_apply(rig=..., object=... | collection=...)` places area lights around a subject, sized from the evaluated bounds of its renderable geometry.

Choose a named `rig` or provide a `layout` of 1–16 named lights. Each role requires `azimuth`
and `elevation` in degrees. Defaults are 4 subject radii for `distance`, 1.5 radii for `size`,
a `ratio` of 1 and 5600 `kelvin`. Existing per-role overrides also apply to custom layouts.

```json
{
  "object": "Cube",
  "name": "Window",
  "layout": {
    "window": {"azimuth": -30, "elevation": 45, "size": 2},
    "bounce": {"azimuth": 60, "elevation": -20, "ratio": 0.2}
  }
}
```

| Rig | Lights (strength relative to key) | For |
|---|---|---|
| `three_point` | key 1, fill 0.35, rim 0.8 | General subjects |
| `studio_softbox` | key 1, fill 0.6, top 0.5, all large | Products; broad, soft reflections |
| `turntable` | four equal lights at 0.6 | Even inspection from any side |
| `portrait` | warm key 1, fill 0.3, rim 0.6 | Faces and characters |
| `low_key` | small side key 1, fill 0.05, rim 0.9 | Dramatic, mostly shadow |

**Scale.** With R as half the diagonal of the subject's world bounding box, each light sits 3.5R to 4.5R from the center, its disk is a multiple of R across, and its power is `3 W/m² × strength × π × distance²`. This is accurate for small sources; large ones deliver somewhat less (about 10% less for a disk 0.75 times its distance), so the softbox rig runs a little darker than the others. A subject and rig scaled together are geometrically identical, so exposure does not change with size; the test suite renders a 2 cm and a 200 m subject and compares them. 3 W/m² suits a mid-grey surface in an otherwise dark scene under the Standard view. It is a starting point: **the world and other lights add to it**, and the result lists other lights that will. Brighten or darken with `exposure_stops`, which doubles the light per stop. Long, thin subjects get lights fitted to their length, so check them. Very small or large scenes can still reach render engine limits such as light clamping.

**Orientation.** Light directions are measured from the camera (`camera`, else the scene camera; the front view if neither exists): positive angles toward the camera's right. `rotation` turns the whole rig. Elevations are relative to the horizon.

**Controls.** `ratios`, `temperatures` and `colors` are keyed by role, such as `{"fill": 0.15}`; a ratio of 0 leaves that light out. `size_scale` makes shadows softer or harder. `distance_scale` moves lights while keeping the light reaching the subject. Rigs are deterministic and use no random seeds.

**Isolation.** A rig's lights go into the collection `MCP Rig <name>` (the name defaults to the rig type). It leaves other lights and cameras alone. Applying a name again fails with `conflict` unless `on_existing="replace"`, which builds the new lights before removing the old ones. Replacement and `blender_lighting_rig_remove(name)` keep lights you renamed or duplicated and objects you moved into the collection. A subject whose geometry is all at one point is rejected. Each call is one undo step.

`blender_camera_frame(camera=..., object=... | collection=...)` places a camera so the subject fits. `azimuth` 0 looks from the front and 90 from the right; `elevation` tilts up. It sets `projection`, `lens` (perspective) or the orthographic scale, and clip distances, so that every bounding box corner is inside the frame with `margin` to spare, for the render's aspect ratio or the `aspect` you give. It does not change render settings and says when the aspects differ. A new name creates a camera in the `MCP Cameras` collection. The scene camera changes only with `set_active=true`. Parented, constrained or shared-data cameras are refused. Framing uses bounding boxes, so round shapes seen at an angle can have extra space.

### World and Environment

`blender_world_get` describes the scene's world: its settings, whether it can be edited in place (and why not), the sky models this Blender offers, and whether the film is transparent. `blender_world_set` changes it. Only the settings you pass change, and the mode is kept unless you pass `mode`. `camera_background_image` shows a picture, usually an equirectangular sky from the `sky-bake` recipe, to camera rays only, with `camera_background_rotation` turning it about Z. It replaces a `camera_background` colour and the other way round, `clear_camera_background` removes either, and `blender_world_get` reports which one is set. Light, shadows and reflections still come from the live sky, so the picture changes only what the camera sees (see [baking a sky](landscapes.md#baking-the-sky-for-animation)).

| Mode | Settings |
|---|---|
| `color` | `color`: linear RGB, may exceed 1 |
| `environment` | `filepath` to a local `.hdr`, `.exr`, `.png`, `.jpg`, `.tif` or `.webp`; `rotation` in degrees |
| `sky` | `sun_elevation` and `sun_rotation` in degrees; `sky_type`. Physical models also take `sun_intensity` and `sun_disc`; `PREETHAM` and `HOSEK_WILKIE` take `turbidity` (1–10) |

`strength` (0–10,000) multiplies the light in every mode. `camera_background` (linear RGB) shows a plain color to the camera while the environment still lights and reflects in the scene; `clear_camera_background` removes it. To make the background transparent in the output instead, enable the scene's *Film > Transparent* setting; these tools report it but do not change it.

**Orientation.** For an equirectangular image at `rotation=0`, the **horizontal center of the image faces +X**, +Y is a quarter of the width from the left edge, and −X is at the left and right edges. Moving right across the image turns clockwise seen from above. A positive `rotation` turns the environment **counterclockwise** seen from above (about +Z). `sun_rotation` is Blender's compass heading and turns the **other** way: at 0 the sun is toward +Y, and at 90 toward +X. Both were checked from rendered pixels.

**Sky models** differ between versions: `physical` (the default) picks the newest physical model available, such as Multiple Scattering on Blender 5 or Nishita before it. Physical skies are very bright. Reduce `strength` or lower `exposure` with `blender_color_management_set`. They are dark below the horizon, so add ground geometry if the camera looks down. EEVEE support for physical skies depends on the Blender version; compare with Cycles if a sky renders black.

**Color space.** `.hdr` and `.exr` hold linear light; other formats are treated as sRGB by Blender and cannot represent a bright sun. The tools never change an image's color space, because the image may be used elsewhere.

**Your work is protected.** A plain color world, such as Blender's default, or a world these tools built is edited in place. Nodes you added that do not feed the output are left alone. If the world has a custom node setup, is used by another scene, or is linked from a library, the call fails with `conflict` and changes nothing. Choose:

- `on_conflict="new_world"`: give this scene a new world. The old one is kept unchanged, with a fake user so that saving does not discard it.
- `on_conflict="replace"`: replace what feeds the world's output, **for every scene that uses it**. Linked worlds cannot be replaced.

All inputs are validated, and an image is loaded and checked (at most 256 MB and 16384×8192 pixels), before anything changes. Only local files are read, under the [policy's](policy.md) path rules. Each change is one undo step.

**Preview.** `blender_view_capture(..., mode="material", lighting="world")` shows a subject lit only by this world, using the scene's color management; `lighting="scene"` adds the scene's lights. Neither changes the project. The default `lighting="rig"` ignores both, so it cannot judge environment lighting.

### Materials

| Tool | Description |
|---|---|
| `blender_material_list` | List all materials in the file |
| `blender_material_create` | Create a material with optional base color `[r, g, b]` (0–1) |
| `blender_material_assign` | Assign a material to an object |
| `blender_material_set_color` | Set the Principled BSDF base color |
| `blender_material_set_texture` | Set an image texture as base color |

#### PBR texture sets

`blender_material_set_texture_set` binds several image maps to a material's Principled BSDF in one step. `blender_material_set_texture` still binds a single base color image.

```json
{
  "name": "Crate",
  "orm": "/project/textures/crate_orm.png",
  "maps": {
    "base_color": "/project/textures/crate_basecolor.png",
    "normal": {"path": "/project/textures/crate_normal.png", "convention": "opengl"}
  },
  "mapping": {"scale": [2, 2]}
}
```

| Map | Color space | Settings | Connects to |
|---|---|---|---|
| `base_color` | sRGB | | Base Color |
| `metallic`, `roughness` | Non-Color | `channel` | Metallic, Roughness |
| `normal` | Non-Color | **`convention`** `opengl` or `directx`; `strength` 0–10 | Normal Map node (tangent space) → Normal |
| `ao` | Non-Color | **`mode`** `gltf` or `multiply`; `channel` | See below. Principled BSDF has no occlusion input |
| `emission` | sRGB | `strength` (default 1) | Emission Color and Strength |
| `opacity` | Non-Color | **`mode`** `blend` or `clip`; `channel`; `threshold` for clip | Alpha, and the material's transparency setting |
| `height` | Non-Color | **`mode`** `bump` or `displacement`; `channel`; `strength`, `distance`, and `midlevel` for displacement | Bump node in front of the normal map, or Displacement on the material output |

Settings in **bold** are required, because they change the result in ways that cannot be guessed. A map can be given as a bare path when it needs none. `channel` is `R` (default), `G`, `B` or `A`. `orm` is shorthand for the glTF packed layout: occlusion in red, roughness in green and metallic in blue, with occlusion in `gltf` mode. Give maps explicit channels for any other packing. Maps that use one file share one texture node.

`uv_map` names a UV layer. `mapping` takes `scale` and `offset` as `[u, v]` and `rotation` in degrees. Both apply to every texture bound by this tool.

**Safety.** The whole request is checked, and every file is validated and loaded, before the material changes. A missing or unreadable file changes nothing. Only local files are read, under the [policy's](policy.md) path rules, at most 256 MB and 16384×8192 pixels each. A color space belongs to the image, so if a loaded image already uses another one, a separate copy is loaded and the original is left alone. Calls only add to or replace bindings made by this tool; maps you do not list are kept, and `remove` unbinds maps. If an input is fed by a node you made, the call fails with `conflict`; `on_conflict="replace"` disconnects your link and keeps your node. The change is one undo step.

The result lists the effective `bindings`, what was `replaced` and `removed`, `warnings`, and how many users the material has.

**glTF export.** These behaviours were checked by inspecting exported GLB files:

| Binding | In the GLB |
|---|---|
| Base color, normal (OpenGL), metallic, roughness, emission | Exported |
| `orm`, or occlusion, roughness and metallic from one file | One shared texture |
| `ao` mode `gltf` | Exported as occlusion, through the `glTF Material Output` node group the exporter looks for |
| `ao` mode `multiply` | **Occlusion is lost**: base color is written without it |
| `opacity` `clip` / `blend` | `alphaMode` `MASK` with the threshold as cutoff / `BLEND` |
| `mapping` | `KHR_texture_transform`; the viewer must support it |
| Normal with `convention="directx"` | **Wrong in glTF viewers**: the original image is written without the green flip |
| `height`, bump or displacement | Not exported. Bake bump detail into the normal map |

In Blender, `directx` renders identically to the OpenGL version of the same map: the green channel is inverted with nodes and the file is not modified. For export, convert the file itself to OpenGL and bind it as `opengl`. Displacement needs geometry fine enough to move, and Cycles and EEVEE support it differently. Normals are tangent space only.

#### Shader node graphs

`blender_shader_graph_inspect` and `blender_shader_graph_edit` read and change the nodes of a `material`, or of the scene's world with `world=true`. `group_path` is a list of group node IDs (up to three deep) to work inside node groups. A node's ID is its Blender node name.

**Inspect.** Without options you get a page of node IDs and types, plus the links that feed those nodes. `sockets=true`, or `nodes=[ids]` (up to 50), adds each socket's `id`, name, type, whether it is linked and its value when not, the settings you may change, and color ramp stops. `limit` and `offset` page the nodes. Sockets disabled by a node's settings are left out. Unsupported node types are listed with `supported: false` and can still be connected to or removed.

**Edit.** `operations` holds 1–64 of these:

| `op` | Keys |
|---|---|
| `add_node` | `id`, `type`; optional `properties`, `inputs`, `location`, `label` |
| `remove_node` | `node` (output nodes cannot be removed) |
| `set_input` | `node`, `socket`, `value` (the input must be unlinked) |
| `set_property` | `node`, `property`, `value` |
| `set_color_ramp` | `node`, `stops` (`position`, `color`), optional `interpolation` |
| `connect` | `from`, `from_socket`, `to`, `to_socket`; `replace: true` to take over a linked input |
| `disconnect` | `to`, `to_socket` |
| `move_node` | `node`, `location` |

Address sockets by `id`. A name also works when only one enabled socket has it; nodes such as Mix repeat names. Socket and setting names can differ between Blender versions, so inspect before editing.

```json
{
  "material": "Stone",
  "operations": [
    {"op": "add_node", "id": "noise", "type": "ShaderNodeTexNoise", "inputs": {"Scale": 6}},
    {"op": "add_node", "id": "bump", "type": "ShaderNodeBump", "inputs": {"Strength": 0.4}},
    {"op": "connect", "from": "noise", "from_socket": "Fac", "to": "bump", "to_socket": "Height"},
    {"op": "connect", "from": "bump", "from_socket": "Normal", "to": "Principled BSDF", "to_socket": "Normal"}
  ]
}
```

**All or nothing.** The patch is first applied to a temporary copy of the tree, so Blender's own rules, including sockets that appear only after a setting changes, are checked before your tree is touched. If any operation fails, the error names its index and nothing changes. A successful patch is one undo step. The same patch is then applied to the real tree. If that second pass failed despite the dry run, earlier operations would remain; undo restores the previous graph.

Rejected: links between a shader and a value, links that would form a loop (Blender itself accepts them), replacing a link without `replace`, and duplicate node IDs.

**Supported nodes** are common inputs (texture coordinates, UV map, attribute, geometry, object info, layer weight, Fresnel), mapping, noise, Voronoi, wave, gradient, checker, brick, image and environment textures, color ramp, math, vector math, mix, map range, clamp, separate and combine, RGB and value, invert, hue/saturation, brightness/contrast, bump, normal map, displacement, the Principled, diffuse, transparent, emission and background shaders, mix and add shader, reroute and frame. Each has a fixed list of settings that may be changed. Script (OSL) nodes cannot be added, no general property can be set, and no operation reads files: `image` refers to an image that is already loaded. Group nodes cannot be added, but existing groups can be edited.

**Shared data.** Editing a material changes every object that uses it, as usual. A node group used more than once, or a world used by several scenes, needs `shared_data="update_all"`; groups also allow `"make_single_user"`.

#### Diagnostics and preview

`blender_material_diagnose` checks materials without changing anything. Give `material`, or `object` for the materials in its slots, or neither for every material used in the scene (32 per page).

| Profile | Largest texture | Texture memory budget | Expected alpha modes | Unpacked metallic and roughness | glTF checks |
|---|---:|---:|---|---|---|
| `gltf` (default) | 4,096 | 256 MB | any | heuristic | Yes |
| `mobile` | 2,048 | 64 MB | `OPAQUE`, `MASK` | warning | Yes |
| `render` | 16,384 | 4,096 MB | any | not checked | No |

`max_texture_size`, `max_texture_memory_mb` and `alpha_modes` override a profile. These are starting points, not platform requirements. Each material reports its `alpha_mode`: `MASK` when a greater-than or round node feeds Alpha, `BLEND` for any other link or a constant below 1, otherwise `OPAQUE`.

| Severity | Meaning | Checks |
|---|---|---|
| `error` | Will look or export wrong | `missing_file`, `unreadable_image`, `no_image`, `broken_shader_chain`, `invalid_link`, `normal_without_normal_map`, `color_space` for data read as sRGB, `texture_size`, `texture_memory`, `gltf_unsupported` |
| `warning` | Probably a problem | `alpha_mode`, `channel_layout` (one image, not roughness in green and metallic in blue), `channel_packing` (mobile), `color_space` for color read as linear, `mixed_use`, `unused_nodes`, `empty_normal_map`, `normal_space`, `empty_slot`, `no_material` |
| `heuristic` | A guess, or a matter of preference | `channel_packing` (gltf), `name_mismatch`, `partial_metallic`, `non_power_of_two` |

A channel read from an image's **alpha** is never a color-space error, because alpha is linear in any color space.

**Intentional exceptions.** `allow` lists checks to excuse: `"unused_nodes"` everywhere, `"color_space:mask.png"` for one image or node, or `"texture_size:Hero"` for one material. Excused findings move to `allowed_findings` and do not affect the status.

**What it does not know.** `unchecked` lists what was not judged: node groups (not traversed), surfaces other than Principled BSDF, other linked Principled inputs, image sequences and tiles, and files outside the [policy's](policy.md) approved roots, which are never opened. A status of `ok_with_unchecked_items` is not a clean bill of health. Each material's `gltf_export` verdict is `supported`, `unsupported` (a pattern known not to export, such as procedural nodes or non-UV coordinates) or `unknown`. `supported` means the graph uses only patterns known to export; verify the exported file for your target.

The report lists each material's texture `bindings` (semantic, image, node, channel) and each image's color space, storage (`packed`, `external`, `generated`), size and estimated memory. Only file names are reported, not paths. `estimated_texture_bytes` is explained by `memory_assumption`: uncompressed memory with mipmaps, which real engines usually improve on with compression.

`blender_material_preview(material, shape="sphere")` renders the material on a temporary `sphere`, `plane` or `cube` with UVs, under the same fixed lighting and settings as [view captures](#visual-inspection), then removes everything it made. To see it on a real asset, use `blender_view_capture(object=..., mode="material")`. Both tools also work with `transport="headless"`.

#### Material slots and face regions

One mesh can use several materials, such as skin, eyes and armor. `blender_material_assign` still sets the mesh's first slot (or adds one). These tools manage the others. They work on mesh objects outside Edit Mode.

| Tool | Does |
|---|---|
| `blender_material_slots` | Read-only: each slot's `index`, `material`, `link` (`DATA` or `OBJECT`) and face count; `faces_without_slot`; other objects sharing the mesh (`limit`, `offset`) |
| `blender_material_slot_append` | Add a slot, empty or with a material |
| `blender_material_slot_replace` | Set or empty one slot's material, optionally changing its link |
| `blender_material_slot_remove` | Remove a slot; `remap_to` names the slot that takes its faces |
| `blender_material_assign_faces` | Move faces to a slot, given by `slot` or by a `material` already in a slot |

`blender_material_assign_faces` takes exactly one selector:

- `face_indices`: raw mesh face indices (up to 100,000), such as those reported by `blender_mesh_inspect` with `source="raw"`.
- `vertex_group`: faces whose vertices are in the group with weight above `min_weight` (default 0). `match="all"` (default) needs every vertex of a face; `match="any"` needs one.
- `from_slot`: every face now using that slot.

**Shared meshes.** Linked duplicates share a mesh, including its slots, data-linked materials and face assignments. Changing any of those fails and names the objects unless you pass `shared_data="update_all"` or `"make_single_user"`, which gives this object its own copy first. Replacing a material with `link="OBJECT"` affects only one object and needs no choice. Appending an object-linked slot still adds a slot to the shared mesh.

**Removal.** If faces use the slot, `remap_to` is required, using the slot numbers from before the removal. Every other face, and every object's object-linked materials, show the same material afterwards. These tools restore that explicitly, because Blender's own slot removal can drop or misplace object-linked materials.

Each change is checked completely before anything is modified and is one undo step.

### Rendering & Export

| Tool | Description |
|---|---|
| `blender_render_still` | Render still image — output path, resolution, engine (`EEVEE`, `CYCLES`, `WORKBENCH`), `samples`, and for Cycles `denoise` and `device` (`cpu`, `gpu`); `transport="headless"` renders a `.blend` file without opening Blender; `memory_budget_mb` refuses a render whose estimate is over it, and `transport="auto"` renders a saved project headless when the live Blender cannot fit it ([render memory](resource-safety.md)) |
| `blender_reference_set` | Keep a reference picture with the scene: `attach` it to a camera's view with `opacity`, `scale` and `offset`; `remove`, `list`, and `save_regions` / `remove_regions` for named boxes saved in the project. See [reference matching](#reference-matching) |
| `blender_reference_compare` | Measure a render (a file, or a camera it renders) against the reference, per named region and overall, and optionally draw a side-by-side, overlay or edge picture |
| `blender_render_settings` | Read and set render and light-path settings (`get`, `set`, `devices`): sampling, bounces, clamps, caustics, film, motion blur, persistent data, threads, tile size and the Cycles compute device. See [render settings](#render-settings) |
| `blender_render_animation` | Render animation — frame range, output path, engine and the quality settings above; also works headless, with the same `memory_budget_mb` and `transport="auto"`. For long ranges use the resumable `render-frames` recipe |
| `blender_export_gltf` | Export as glTF/GLB; `transport="headless"` exports a `.blend` file without opening Blender |
| `blender_export_obj` | Export as OBJ; also works headless |
| `blender_export_fbx` | Export as FBX; also works headless |

### Reference matching

Two tools answer "how close is this render to the reference?" with numbers, not opinions.

`blender_reference_set` attaches a picture to a camera so the viewport's camera view shows it at `opacity` (default 0.5), for lining up the horizon, waterline and landmarks while you work. Attaching again to the same camera updates it, and `remove` takes it off and frees the picture unless something else uses it. Pictures somebody else put on a camera are listed (`made_by_tool: false`) and never changed or removed. Camera background pictures show in the viewport only; they are not in a render, so the comparison tool draws the overlay for renders.

`save_regions` stores named boxes in the project (on the scene, so they are saved in the `.blend`): `name` for the set and `regions: [{name, box}]`. A box is `[x0, y0, x1, y1]` as fractions of the picture, 0 to 1, measured from its **top left** (`[0, 0, 1, 0.3]` is the top 30%). Values outside 0 to 1 are clamped and the row says `clamped`; a box with no area, or entirely outside the picture, is refused. A set holds up to 40 regions, a project up to 20 sets, and saving over an existing set needs `replace=true`.

`blender_reference_compare` takes the render as `render` (a picture file) or renders `camera` itself (default the scene camera) at `resolution` pixels on the long side, optionally with `samples`; the scene's camera, resolution, output format and samples are put back afterwards, also if the render fails. The reference is `reference`, or the one attached to the camera. Regions come from `regions` or a saved `region_set`. It returns, for each region, the mean colour and luminance in the render and in the reference, `luminance_ratio` and `rgb_ratio` (render divided by reference: 1 is the same, 0.5 means the render is half as bright), the signed `luminance_difference`, and `low_signal` when the reference is so dark that a ratio says little. `whole_image` has the same ratios for the full picture plus `histogram.distance`, the average brightness shift between the two luminance histograms (0 for identical pictures, 1 at most) and `histogram.overlap`. `furthest_from_reference` names the three regions whose luminance ratio is furthest from 1.

All values are display values, as the pictures look: 8-bit PNG and JPEG as stored, float pictures (16-bit PNG, EXR, HDR) converted with the sRGB curve and clipped at 1. Pictures larger than 1024 pixels on their long side are reduced before measuring. If the two have different shapes the same box covers different parts of each, so the reply says so; `fit="crop"` trims the wider one around its centre to compare what they share.

`images` asks for up to three pictures, each with the regions outlined in its own colour (`draw_regions=false` turns that off): `side_by_side` (render left, reference right), `overlay` (the reference over the render at `opacity`) and `edges` (render edges red, reference edges cyan, white where they line up). They come back as image content no larger than `image_size` per picture (384 in the compact profile, 512 otherwise) and `max_bytes` in total; a picture that would pass the limit is left out with a note and the numbers still come back. `save_directory` writes them as `reference_side_by_side.png`, `reference_overlay.png` and `reference_edges.png`; `include_images=false` returns only the paths.

The tools measure; they do not judge. Visual or model review of the same render is a separate step, and a ratio far from 1 is a lead to tune (a shaded rock at 0.5 against the reference tells you where to add light), not a verdict. The island workflow's `review` stage uses them: save the regions once, then rerun `blender_reference_compare` with `region_set` at every checkpoint.

```
blender_reference_set operation="attach" filepath="/refs/island.jpg" opacity=0.5
blender_reference_set operation="save_regions" name="island" regions=[{"name":"sky","box":[0,0,1,0.3]},{"name":"far water","box":[0,0.45,1,0.55]},{"name":"sand lit","box":[0.1,0.7,0.4,0.9]}]
blender_reference_compare region_set="island" resolution=512 images=["side_by_side"]
```

### Render settings

`blender_render_settings` has three operations. `get` returns the settings in five groups (`sampling`, `light_paths`, `film`, `motion_blur`, `performance`); `ranges=true` adds each one's type and valid range. `set` takes `settings`, an object of names and values, checks every one against Blender's own range for the property, and changes nothing if any is wrong: the error names the valid range. It returns what changed (from and to), what was already that value, and the values now in effect. A name that this Blender does not have (for example a newer sampling option on 3.6) is reported as unavailable rather than guessed.

| Group | Settings |
|---|---|
| `sampling` | `samples` (EEVEE's render samples while EEVEE is the engine), `adaptive_sampling`, `adaptive_threshold`, `adaptive_min_samples`, `time_limit`, `denoise`, `denoiser`, `seed`, `light_tree` |
| `light_paths` | `max_bounces`, `diffuse_bounces`, `glossy_bounces`, `transmission_bounces`, `volume_bounces`, `transparent_bounces`, `clamp_direct`, `clamp_indirect`, `caustics_reflective`, `caustics_refractive`, `filter_glossy` |
| `film` | `film_transparent`, `exposure`, `filter_width`, `pixel_filter` |
| `motion_blur` | `motion_blur`, `shutter`, `motion_blur_position` |
| `performance` | `persistent_data`, `threads` (0 for automatic; Blender's `-t` option overrides it), `tile_size`, `auto_tile`, `device` (`CPU` or `GPU`) |

Cycles settings can be set while another engine is active; they take effect when the engine is Cycles, and the reply says so. `devices` lists the Cycles compute devices and, with `device_type` (`CUDA`, `OPTIX`, `HIP`, `METAL`, `ONEAPI` or `NONE`, as this build offers) and `enable` (device names, or `["all"]`), chooses them. The compute device is a Blender preference, not a scene setting, so the reply has `persists`: false unless this Blender saves its preferences on exit. A background Blender never does, so the choice is lost on restart; set it again at the start of each session, and set the scene's `device` to `GPU` to use it. Measured on one scene at 480 px, `persistent_data` and a lower `clamp_indirect` cut a frame's time by more than half; set them from here instead of through Python.

### Light linking

`blender_light_link` limits a light to some objects. `receivers` is a list of object or collection names: only these are lit. `blockers` is a list of names: only these cast the light's shadows. `[]` removes that side; with no receivers a light reaches everything. The names are kept in a collection of the tool's own (`LL_<light>_receivers` and `LL_<light>_blockers`, marked `mcp_recipe: light-link`), which is replaced when you set the list again and deleted by `clear`. A receiver or blocker collection that someone made by hand is refused unless `replace` is true, and then it is unlinked, never deleted or changed. Light linking needs Blender 4.0 or later (EEVEE honours it from 4.2) and is refused with `unsupported` before that.

### Drivers

`blender_driver add` needs `id_type` (`OBJECT`, `MATERIAL`, `WORLD`, `CAMERA`, `LIGHT`, `SCENE`, `MESH`), `name`, a data `path` and an `expression`; an array property needs `index`. For nodes use `node_tree.nodes["Mapping"].inputs[1].default_value`; a material is only evaluated while an object uses it. `variables` are `{name, id, path}` (and `id_type`, default `OBJECT`), each reading one property. Allowed in an expression: numbers, `frame`, `pi`, variables, `+ - * / % **`, comparisons, `and`, `or`, `not`, `x if c else y`, and `abs min max round floor ceil trunc fmod pow radians degrees sin cos tan asin acos atan atan2 sinh cosh tanh exp log sqrt clamp lerp smoothstep`. Blender evaluates such an expression itself, so it works with script auto-execution off, and anything else is refused. The result says whether Blender judged the driver `valid` and `simple`. `replace` changes an existing driver; `list` shows every driver with its variables.

```
blender_driver operation="add" id_type="OBJECT" name="Sea" path='modifiers["Ocean"].time' expression="frame / 24"
blender_driver operation="add" id_type="MATERIAL" name="Water" path='node_tree.nodes["Mapping"].inputs[1].default_value' index=2 expression="frame * 0.05"
```

Render and export tools return the absolute path they wrote. A path starting with `//` is relative to the
`.blend` file; while the file is unsaved it goes to `blender-mcp/` in the system temp directory. Missing
folders are created.

### Visual Inspection

`blender_view_capture` lets the model see its work. It returns one metadata text block, then a `view: <name>` text block and a PNG image for each requested view. The client and model must accept MCP image content.

| Parameter | Default | Meaning |
|---|---|---|
| `object` or `collection` | | The subject. Give exactly one. An object includes its children unless `include_children=false` |
| `views` | `["three_quarter"]` | Up to six of `front`, `back`, `right`, `left`, `top`, `bottom`, `three_quarter`. `front` looks along +Y, as in Blender |
| `mode` | `solid` | `solid` (neutral shading for shape), `material`, or `wireframe` (edges of the evaluated mesh over a shaded surface; meshes only) |
| `lighting` | `rig` | With `mode="material"`: `rig` (fixed, comparable lights), `world` (the scene's environment and color management) or `scene` (also the scene's lights) |
| `projection` | `orthographic` | Or `perspective` (70 mm lens) |
| `resolution` | 512, or 384 in compact output | Square image size, 64–1024 pixels |
| `include_images` | `true` | `false` returns framing metadata only |
| `save_directory` | | Also write `capture_<view>.png` files there and report their paths. Existing files are replaced. With `include_images=false`, this is the fallback for text-only clients |
| `max_bytes` | 4,000,000 | Limit on the PNG bytes returned (10,000–5,000,000). Over it, the call fails with `budget_exceeded` and returns no images |

The metadata lists the engine, world bounds, each camera's direction and position, `ortho_scale` or `lens`, and any objects left out with the reason: hidden from render, disabled in viewports, without a renderable surface, or not a mesh in wireframe mode. Framing uses the bounding boxes of evaluated geometry and instances, so every subject is in the picture; a rotated view of a round shape can have extra space around it.

**Your project is not changed.** The subject is linked into a temporary scene with its own camera, lights, background and render settings, and that scene and everything made for it are removed afterwards, also when rendering fails. Wireframe draws on private copies. The active camera, your lights, selection, visibility and render settings are not touched. Like any render, a capture updates Blender's *Render Result* image and runs registered render handlers. It adds no undo step. Objects are shown at the current frame. Images are renders, so in every mode modifiers use their **render** settings (Subdivision uses its render level). Framing and `blender_mesh_inspect` use viewport settings. When the two differ, `notes` says so, because geometry added only at render time can fall outside the frame.

| Where Blender runs | `solid` and `wireframe` | `material` |
|---|---|---|
| With its window open | Workbench | EEVEE |
| In the background, including `transport="headless"` | Cycles, CPU | Cycles, CPU |

Background captures use Cycles so that they do not need a GPU. If a build lacks Cycles, they fail with `unsupported`. By default lighting is a fixed rig that follows the camera, so material views compare shape and color. To judge your own lighting, use `lighting="world"` or `"scene"`, or `blender_render_still`.

**Close-ups.** `focus={"center": [x, y, z], "radius": r}` frames that world-space region from each view instead of the whole subject. In orthographic views nothing in front is cut away, so pick a direction that can see the region.

**Reference overlay.** `reference={"filepath": ..., "opacity": 0.5, "scale": 1, "offset": [0, 0]}` blends a picture over every view, to compare proportions. The picture is first fitted inside the square view, then multiplied by `scale` and moved by `offset` (fractions of the view, x right and y up). It is aligned by those two settings only. The file must be readable under the same path rules as textures, and statistics are measured before the overlay.

Captures follow the [policy](policy.md): the `view.capture` command, the render pixel and frame limits (one frame per view), output roots for `save_directory`, and the long command deadline. They run on Blender's main thread, so the interface is busy while rendering.

### History

| Tool | Description |
|---|---|
| `blender_history_undo` | Undo one step |
| `blender_history_redo` | Redo the last undone step |

Every editing tool call, `blender_python_exec` run, async script job and recipe records one undo step, so undo rolls back only the latest one. A script that only reads also records a step; undoing it changes nothing. Both tools return `changes`: the objects, materials and collections that were removed, added or changed, up to 25 names each. Changes to settings or node values are not detected, and `note` says when nothing was. Background Blender has no undo history.

### Python Execution

| Tool | Description |
|---|---|
| `blender_python_exec` | Run a Python script synchronously. Accepts `code` or `script_path`, optional `args`, `timeout_seconds`, and `transport` (`bridge` or `headless`). |
| `blender_python_exec_async` | Start a long-running script asynchronously. Returns a `job_id`. |
| `blender_job_status` | Poll an async job's status, result, stdout, stderr, and error. |
| `blender_job_cancel` | Cancel a running or queued async job. |
| `blender_job_list` | List known async jobs with IDs, status, and creation time. |


Headless jobs are private to the MCP session that started them. Both transports expose
`cancellation_requested`, `cancelled` and `timed_out`. A completed job keeps its status if a
cancellation arrives late. Live Blender scripts run on the main thread.

Use `progress=true` with `blender_python_exec_async` and `transport="headless"` to receive
two reserved paths in `args`. Append one JSON record per line to `_progress_file`. If
`_cancel_file` exists, stop at a safe boundary and return `{"stopped":"cancelled"}` with any
partial results. The server waits up to ten seconds before forcing a stop. Status includes
`progress.count` and the most recent 50 valid records, each up to 16 KiB. Temporary files are
removed when the job ends. See [resource safety](resource-safety.md) for per-call memory caps.

### Ordered batches

`blender_scene_execute_batch` accepts 1–32 commands. Each step has a bridge command name and optional parameter object. This batch relies on the first step to create the object used by later steps.

```json
{
  "commands": [
    {"command": "object.create_mesh", "params": {"type": "cube", "name": "Copper block"}},
    {"command": "object.translate", "params": {"name": "Copper block", "location": [0, 0, 1]}},
    {"command": "material.create", "params": {"name": "Copper", "color": [0.63, 0.25, 0.11]}},
    {"command": "material.assign", "params": {"object": "Copper block", "material": "Copper"}}
  ],
  "stop_on_error": true
}
```

Allowlist and parameter-shape checks run before any step starts. State-dependent checks run in order. Each result has a zero-based `index` and a `status` of `succeeded`, `failed`, or `skipped`. Earlier changes persist after a failure. Each successful mutation records an undo checkpoint after the change, just like its standalone tool, when Blender's context supports undo. A timeout after execution begins can leave completed edits in the scene. The batch stops starting new steps at its command deadline.

The batch supports mesh inspection and ordinary scene, object, modifier, material, camera, light, timeline, keyframe, and collection operations. Unknown parameter names are rejected, in batch steps as in every tool call. Use standalone tools for project files, textures, renders, exports, Python, jobs, and history. The entire input is capped at 64 KiB. Results larger than 16 KiB per step are marked with `result_omitted: "size_limit"`.

### Modifier stack

Use `blender_object_list_modifiers` to read names, types, settings, and stack order. Use `blender_object_add_modifier`, `blender_object_update_modifier`, and `blender_object_remove_modifier` to edit local meshes. A supplied modifier name must be unique on the object. The result reports the effective name and settings. Other modifier types can be listed by name and type.

| Type | Editable settings |
|---|---|
| `BEVEL` | `width`, `segments` (1–32), `profile` (0–1) |
| `SUBSURF` | `levels` (0–4), `render_levels` (0–6), `show_only_control_edges` |
| `MIRROR` | `use_axis` (three booleans for X/Y/Z), `use_clip`, `use_mirror_merge`, `merge_threshold` (0–1) |
| `SOLIDIFY` | `thickness`, `offset` (−1 to 1), `use_even_offset`, `use_rim` |
| `DECIMATE` | `ratio` (0.001 to 1), `use_collapse_triangulate` |

Width is limited to 0–1,000 and thickness to −1,000 to 1,000 in Blender units. The running Blender version may restrict a property further.

### Project lifecycle

`blender_project_get_info` returns the current absolute path, save state, Blender version, and dirty state. The dirty value can be `null` on builds where Blender cannot report it reliably.

`blender_project_save` saves the current file when called without arguments. Provide a `.blend` path to save a new file. Provide `overwrite: true` to replace a different existing file. Blender uses its configured Save Versions setting for backups such as `.blend1`.

`blender_project_open` loads an existing `.blend`. Use `discard_changes: true` only when you intend to discard changes in the current project. Opening a file changes the bridge generation and fails queued requests from the previous project. An acknowledged open returns the loaded path. If the connection drops, reconnect using `blender_status` and verify the path with `blender_project_get_info`. `blender_project_revert` reloads the current file when given `confirm: true`.

For a headless save, supply the output filepath and, when cloning a saved scene, the input `blend_file`. The output must be distinct from the input.

See [Policy and recovery](policy.md) for status, structured error codes, and command budgets.

### Journal and replay

A session that builds a scene with recipe runs and saved scripts leaves a record only in the conversation. The server now also writes an append-only journal, a JSON Lines file next to the saved project (`island.blend` gets `island.mcp-journal.jsonl`), one entry per line, numbered in order:

| Entry `kind` | What it records |
|---|---|
| `recipe_run` | The recipe, its `version`, a SHA-256 of its source (`recipe_sha256`), the full `arguments` after defaults, the `seed`, the result's `*_hash` fields (`height_hash`, `placement_hash`, ...) as `hashes`, a hash of the whole result without timings (`result_sha256`) and the `seconds` |
| `script` | A script run by `script_path`: the absolute `path`, the file's `sha256`, its `arguments` and any `hashes` in its result. Inline `code` is a `code_sha256` and a length only |
| `render` | The tool, the output path, the settings asked for and the transport. The picture is not copied |
| `save`, `open` | The project path |

`status` is `ok`, `started` (a background job, outcome unknown), `rejected` (the request changed nothing) or `failed` (it stopped and may have changed the scene). `python_exec` and `recipe_run` entries are recorded for the live Blender only; `transport: "headless"` runs work on a separate scene and are not.

What it never keeps: the text of a script (only its path and hash), inline code (unless you set `BLENDER_MCP_JOURNAL_CODE=1`), a rendered picture, or a value under a key that looks like a secret (`token`, `secret`, `password`, `api_key`, `credential`, ...), which becomes `<redacted>`. Long strings are cut and an entry whose arguments lost anything has `arguments_incomplete` and is never replayed. Entries are at most 16 KB, a journal at most 20,000 entries or 8 MiB, and the file is private to the user (mode `0600`) and never written through a symbolic link.

Nothing is written while the project is unsaved. The last 500 entries wait in memory and join the journal at the first `blender_project_save`, and `blender_project_open` forgets them because they belong to another scene. To journal an unsaved session anyway, name a folder in `BLENDER_MCP_JOURNAL_DIR` (an absolute path; the file is `unsaved-<port>.mcp-journal.jsonl`). `BLENDER_MCP_JOURNAL=0` turns the journal off. The file is subject to the policy's `output_roots` like any other file the server causes to be written, and the server writes it only for a Blender on the same machine.

`blender_journal_get` returns entries in pages (`offset`, `limit`, `kind`), with the `journal` path and the recorder's state (entries written, entries waiting for a save, why a journal was not written). `format: "manifest"` returns only what rebuilds the scene, without timings, job ids or error text, and names what is not recorded: edits made with typed tools, imported assets and where they came from, and work done in Blender's own interface. It is the recipes, versions, seeds, arguments, hashes, script hashes and render settings; it is not a full scene manifest.

`blender_journal_replay` rebuilds the scene in one separate headless Blender, from an empty file or from `base` (a `.blend`), running the `recipe_run` and `script` entries in order up to entry `until`. It runs only what the journal names:

- Each recipe must still be the same version with the same source hash, and each script the same file with the same SHA-256, or the replay refuses before it starts and names the entry.
- A script must be in an approved folder: `script_roots` in the policy, or the folder of `base`. An empty file has none, so name one in `script_roots`.
- It stops at the first entry that fails, or that returns other `*_hash` values than the original, and reports that entry's number, the code and the reason. Nothing after it runs and nothing is saved.
- Entries that cannot be repeated refuse the replay: a `failed` entry, one with incomplete arguments, and an inline script (it has only a hash). When an inline script only read the scene, list its entry in `skip` to leave it out. `rejected` entries and renders and saves are skipped.
- `dry_run` lists what would run, and `save_to` saves the rebuilt scene.

The result has `ran` (each entry with the hashes it produced and whether they `match` the journal), `stopped` (null when it finished), `complete`, `skipped` counts and `saved`. A replay of a journal of three recipe runs and one script onto an empty file gave the same `height_hash`, `placement_hash` and script hash as the live session. The replay needs the headless transport in the [policy](policy.md); `journal.read` and `journal.replay` are the names to allow in `allowed_commands`.
