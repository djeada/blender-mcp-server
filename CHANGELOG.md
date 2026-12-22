# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.5.0] — 2026-12-22

### Added
- `blender_pipeline_asset`: revisions, comparisons, reviews, variants, named regions, style profiles and engine
  checks for pipeline assets. A rebuild repeats only the representations that are out of date.
- Pipeline generators, resource surface values (`metallic`, `roughness`), library search and run storage controls.
- Engine checks import an exported asset into a temporary Godot project. The engine's path must be listed in the
  policy (`engine_binaries`) or `BLENDER_MCP_ENGINES`; it is off by default.
- An Asset Pipeline panel in the add-on, backed by a local JSON-lines service.
- The `rpg-pack` pipeline example, `scripts/rpg_pack.py` that builds it through MCP calls, and a playable Godot
  sample in `examples/godot/rpg-pack`.
- `blender_object_add_modifier` adds Decimate modifiers.
- Recipes for games: `game-export`, `collision-proxy`, `texture-atlas`, `icon-render`, `vfx-flipbook`,
  `tileset-render`, `modular-kit`, `level-layout`, `game-weapon`, `node-generator`, `semantic-regions`,
  `gameplay-motion`, `review-sheet`, `asset-summary` and `style-measure`.
- `armor-piece` makes a `cuirass`, and `humanoid-motion` can close the hands around a `grip`.

### Changed
- `blender_python_exec` and its async form return an object instead of JSON text.
- Workflow library 8 adds directional sprites, character clips, retargeting and general animation.
  Lighting stages suggest a preset. The rig tool also accepts custom light layouts.
- Recipes share source for landscape replacement and sprite file handling. Update the Blender add-on
  with the server to use these recipes. Journal and pipeline fingerprints include the shared source.
- Headless scripts and recipes support per-call memory limits in the foreground and background.
  Custom background scripts can opt into progress and cooperative cancellation.
- The compact, standard and full tool lists measure 5.9 KB, 72.9 KB and 90.5 KB respectively.

### Fixed
- `armor-piece` helmets leave the face open. `humanoid-clothing` shirts close around the throat and cover the
  shoulders of heavy builds.
- `game-export` applies modifiers once instead of on every animation frame; a dressed character with four clips
  took 107 seconds and now takes 7. It also accepts `Scene Collection`.
- A pipeline resource can be updated with the data `get` returned.
- `animation-clips` keeps every clip it sets when the file is saved.
- `sprite-render` restores the color depth it changed.
- Job and journal state belongs to one MCP session. Cancelling a completed job keeps its result.
  Interrupted journal flushes preserve the remaining entries without duplicating successful writes.
- Render estimates account for resolution percentage, partial resolution overrides, denoising and
  distinct material node trees. Frame rendering restores the scene and respects managed limits.
- Landscape rebuilds preserve other collection members and check edits to generated meshes and materials.
  Sprite outputs and previews are checked for conflicts and approved paths before writing.

## [0.4.1] — 2026-12-14

0.4.0 was withdrawn after bugs were found in it. This release contains everything that was in 0.4.0 and everything
added since, listed here and in the 0.4.0 section below.

### Added
- Epic #106, the gaps found building a tropical island scene.
- `blender_scene_query` (#108): read-only questions about a scene, answered without a script: ground height and slope
  at points, distance to shore, rays, bounds, clearance between objects, camera projection, frame coverage and what
  is visible or occluded. Bounded, with the numbers a script would have computed by hand.
- Placement at named positions (#109): `scatter-on-surface` takes `placements`, an exact list of positions with
  rotation, scale and the source to use, instead of a random scatter.
- Resource safety (#110): render memory is estimated before a render starts (`memory_budget_mb`, `transport: "auto"`),
  headless runs have a memory cap, progress and cancellation, and `render-frames` renders long ranges in resumable
  parts. See `docs/resource-safety.md`. `blender_status` also reports GPU video memory (NVIDIA through
  `nvidia-smi`, AMD through `/sys`) and warns when little is left. `blender_python_exec` on the headless transport takes
  `max_memory_mb`, a kernel-enforced limit for that one call through a systemd scope (the smaller of it and
  `BLENDER_MCP_HEADLESS_MEMORY_MB` applies; refused, not ignored, where it cannot be applied). The full tool list grows by
  134 bytes to 89.4 KB.
- `camera-flight` recipe (#111): keyed camera paths through named points with ease, banking, look-at targets and a
  preview, checked against the scene so the camera does not pass through objects. The preview contact sheet comes
  back as a picture the client sees (or a file with `path`).
- `sprite-render` and `sprite-atlas` recipes (#70, #71): directional sprite frames from a rig (1, 4 or 8 views, one
  fixed orthographic scale, canvas and ground anchor, a manifest and checks for empty, clipped and drifting frames),
  then an atlas with downscaling, hard alpha, one shared palette, ordered dithering, outline, trim and a verified
  grid layout, written as a PNG and JSON for engines, and an animated PNG preview of a clip (`preview.animation`: every
  direction side by side, at the clip's rate). Same scene, same bytes. See `docs/sprites.md`, which includes a Godot import
  example; the tests run that exact code in Godot 4.7.2 and compare every rebuilt frame with the rendered one. The
  `animated-sprite` pipeline example builds a rigged humanoid's walk into a four-direction atlas with that preview.
- Game animation assets (#72): `animation-clips` lists an armature's actions as clips (range, rate, loop flag,
  root-motion bone, events, source and license), sets those, plays a clip, and exports it to a JSON file that imports
  on another rig through a bone map (every key keeps its value, interpolation and handles, on Blender 3.6 through
  5.1). `animation-check` plays a clip and measures the jump where it loops, how far planted feet slide for a travel
  speed (and the speed that plants them best) and root-motion drift. `humanoid-retarget` compares two skeletons (bone
  partners, recognised by naming scheme: this project's, Mixamo, the Unreal mannequin and Rigify's human metarig, which
  the suite checks against the one Blender generates; rest directions, size, humanoid bones with no partner) and carries a clip from one onto the other with
  rest pose, bone roll and scale handled explicitly: a T-posed source drives an A-posed target, and a smaller body
  gets its hips and root travel scaled. `humanoid-sockets` adds hand, head and back socket bones to a humanoid and
  attaches equipment that follows every pose, and survives glTF export as child nodes. `humanoid-motion` gains
  `attack`, `hit` and `death` (the feet planted, the skin kept above the floor), and every motion now comes with its
  rate, source, license, loop flag, root-motion bone and events (`footstep`, `takeoff`, `land`, `impact`). Clips are
  pipeline resources (`kind: "clip"`, an `animation-clips` export pinned by content), so a template can play one on
  its own character and the sprite recipes render it; skeletons were already a resource kind. See `docs/sprites.md`.
- `blender_render_settings`, `blender_light_link` and `blender_driver` (#112): sampling, light paths, film, motion blur
  and compute devices, each checked against Blender's range before anything is set; light and shadow linking with its
  own collections; and drivers from validated expressions of the frame, variables and listed math functions. Version
  differences are in `docs/compatibility.md`.
- `blender_reference_set` and `blender_reference_compare` (#113): attach a reference picture to a camera, save named
  regions with the project, and measure a render against the reference per region (luminance and colour ratios,
  histogram distance, side-by-side, overlay and edge pictures). The island workflow's `review` stage uses them.
- Recipes own their output (#114): `cloud-layer`, `terrain`, `ocean-surface`, `vegetation`, `rock-variants`,
  `sky-weather`, `scatter-on-surface` and `terrain-material` take `on_exists` (`error` or `replace`). A rerun
  removes only its own unedited output and refuses an object somebody edited.
- Ground-level clouds and a baked sky (#115): `cloud-layer` `style: "cumulus"` makes separate heaps with flat bases, a
  bluish underside and clear sky between them, and `camera` checks the result with a small transparent render and says
  whether it reads as heaps, a flat block, a thin band or an overcast sheet. `sky-bake` renders the sky and chosen
  objects once to an equirectangular EXR and shows it to camera rays (`blender_world_set` `camera_background_image`),
  so an animation stops paying for volumes every frame: 26.5 s against 6.4 s per frame in the benchmark in
  `docs/benchmarks.md`, reproduced by `scripts/sky_bake_benchmark.py`.
- A journal of recipe runs and scripts (#116): an append-only JSON Lines file next to the saved project records recipe
  runs (version, source hash, arguments, seed, result hashes), scripts by path and SHA-256, renders and saves. Nothing
  is written while the project is unsaved, secrets and inline code are never stored, and `blender_journal_get` pages it
  or exports a manifest. `blender_journal_replay` rebuilds the scene in headless Blender from an empty file or a base
  `.blend`, runs only what the journal names, and stops at the first entry that fails or returns other hashes. See
  `docs/tools.md`.
- `humanoid-motion` recipe: a walk, run, jump or idle keyed on a humanoid rig from measured gait. The hips are placed
  so the lower foot always touches the ground; with `travel` the root advances by what the planted foot covers, so
  feet do not slide. Arms swing against the legs, the chest turns against the hips, the eyes glance, the head follows
  and the lids blink. A jump stays in the air for as long as gravity allows for its height.
- `humanoid-hair` recipe: strand hair as a Curves object, 40,000 strands inside a natural hairline, laid away from a
  whorl and gathered in tufts, as a crop, a buzz cut or swept back. It follows the head bone.
- `humanoid-clothing` recipe: T-shirt, long-sleeved shirt, trousers, shorts and shoes made from the
  body's own surface with its bone weights, so a garment bends exactly as the body does. Hems are straight, and a
  Mask modifier hides the skin underneath.
- `sculpt-stroke` takes `curve` (a smooth curve through the path's points) and `taper` (radius multipliers along
  the path, for strokes that start or end narrow).
- `scripts/render_showcase.py walk`, `portrait` and `jump` render the new README animations.

- Asset pipelines (#66-#69): a project directory with a SQLite registry of resources, art-direction profiles,
  versioned templates, assets and runs. Templates mandate materials and textures by version and hash, lock settings,
  record overrides and compile to a checked build plan of reviewed recipes, typed actions, quality gates and review
  checkpoints. Builds run in headless Blender, resume after a failure or restart, publish outputs with a provenance
  manifest, and rebuild only what changed. Three tools, `blender_pipeline_project`, `blender_pipeline_library` and
  `blender_pipeline_run`, in a new `pipeline` group. See `docs/pipelines.md`.
- Staged environment workflows for streets, landscapes, coasts and tropical islands, with early camera and light
  tests, saved review checkpoints and four offline environment guides (#93).

- Landscape recipes (#94-#97): `terrain` (seeded island, coast, hills, mountains or a heightmap, with `elevation`, `slope` and
  `shore_distance` attributes), `terrain-material` (sand, soil, grass and rock by slope, elevation and shore distance),
  `scatter-on-surface` (raycast placement of weighted species with slope, water, mask, exclusion and spacing rules),
  `ocean-surface` (Ocean modifier water to the horizon with measured depth, shore distance and foam), `vegetation` (palm,
  bush, fern and grass at three levels of detail) and `rock-variants`. Three guides, `terrain-modeling`,
  `ecosystem-scattering` and `ocean-shoreline`, and the island, coast and landscape workflows use them. See
  `docs/landscapes.md`. `scripts/render_showcase.py island` renders the new showcase picture.
- Street detail recipes (#98): `facade-detail` (balconies, doors, blade signs, roof equipment, back and side walls,
  window interiors, by style and seed), `place-decals` (cracks, patches, stains, puddles, manholes, drains and curb
  wear aligned to the surface, with layered heights against z-fighting, tone chosen from the surface and wetness kept
  apart from darkening) and `street-furniture` (collision-free furniture and anchors for imported cars and people).
  `building` and `street-block` now record `mcp_building` and `mcp_street` layouts; their defaults and geometry are
  unchanged. `scripts/render_showcase.py street_detail` renders the new picture.
- Sky and weather recipes (#99): `sky-weather` (clear midday, hazy, golden hour and overcast presets; one sun counted
  once as a lamp or the sky's disc; exposure; capability report across Blender 3.6 to 5; a haze density for
  `fog-volume`) and `cloud-layer` (a bounded volume or an alpha sheet). The `sky-weather` guide and the outdoor
  workflows' lighting and atmosphere stages use them.
- Licensed asset acquisition (#100): the `find` and `acquire` actions of `blender_pipeline_library` search Poly Haven
  or an offline manifest and register a downloaded HDRI, PBR set or single-file model as a project resource with its
  license, authors and source. The network is off until the policy sets `allow_network`; `allowed_licenses` (CC0 by
  default), `network_hosts`, `max_download_bytes` and `download_timeout` bound it. Downloads are https-only, checked
  against published hashes and size budgets, and archives are refused for path traversal, links and bombs. Nothing
  executable or `.blend` is acquired. See `docs/acquisition.md`.
- Scene benchmarks (#101): three versioned briefs (`street-day`, `street-night-wet`, `tropical-island`) with fixed
  cameras, real-world scale, look and budgets, in `scripts/asset_benchmark.py` with `scripts/scene_benchmark.py`.
  Scripted baseline and enhanced runs are staged with previews, rendered from the fixed camera, measured (budgets,
  ground contact, shore alignment, materials, UVs, camera coverage, scale, exposure and clipping), rebuilt to prove
  reproducibility, and stored as manifests with hashes instead of `.blend` files. A visual review is kept apart from the
  objective score and may be `unreviewed`; the committed reviews are by a vision model and say so. The autonomous
  `model` mode accepts scene briefs, but no autonomous scene result is committed. See `docs/benchmarks.md`.

### Changed
- The anatomical `humanoid-base-mesh` has a rebuilt figure: a head built as one egg (the hull of skull, brow,
  cheekbones, jaw corners and chin) with the eyes at half its height, about seven and a half heads to the body,
  wider shoulders, a trunk that ends below the hip joints, fuller arms, a rib cage and waist with a side profile, larger
  pectorals and glutes, collarbones, kneecaps, calf heads and ankle bones, a nose with wings and nostrils, lips with a
  clean seam, ears that lie close to the head, and open eyelids around an eyeball surface. The head is remeshed on a
  grid 1.7 times finer than the body's, so the face holds at every `detail`; faces grow by about a fifth. The
  `eye.L/R` landmarks are now the eyeball centres, and a `lips` attribute marks the lips.
- `face-parts` makes two eyeballs that turn (`<prefix>_Eye.L/.R`, replacing `_Eyes` and `_Irises`) with a
  material that draws pupil, iris and white, optional `lids` that blink, `lashes` that frame the eye, and brows of
  fine strands instead of a tube.
- `layered-material`: the `skin` preset is less glossy, has finer pores and colours the lips; a base `color` given
  without a `color_variation` now recolors the preset's variation instead of keeping the preset's hue.
- The README is rewritten: it leads with a person walking a night street, a portrait, a jump and two stills, and is
  about half as long. The setup details, the rig animations and the guidance text moved to the pages under `docs/`.
- The README links images and pages by relative path, so it reads right on every branch and fork;
  `hatch-fancy-pypi-readme` points the copy published to PyPI at the repository.
- The tool lists are now 5.9 KB (compact, unchanged), 72.9 KB (standard, 76 tools) and 89.4 KB (full, 91 tools). The
  eight tools below cost about 15 KB; the compact profile reaches them through `blender_capability_search`. The limits in
  `tests/context_budgets.json` were raised to match, and `recipe_card` to 4,400 bytes and `workflow_stage` to 950: the island
  recipes carry `on_exists`, many options and an output record, and the island `review` stage names the two reference tools.
- `blender_world_set` takes `camera_background_image` and `camera_background_rotation`; `blender_world_get` reports them.
- `cloud-layer` takes `style`, `base_tint` and `camera`; `scatter-on-surface` takes `placements`; the recipes that make
  objects take `on_exists` (see Added).
- The policy's `allowed_commands` also takes `journal.read` and `journal.replay`.
- `blender_render_still`, `blender_render_animation` and `blender_python_exec` check an estimate first and can refuse
  (see Added: resource safety).
- The `pipeline.step` command accepts `report_failure` and per-operation `expect`, used by the journal replay.
- The policy's `allowed_commands` also takes `pipeline.read`, `pipeline.write` and `pipeline.run`.
- The policy file accepts `allow_network`, `network_hosts`, `allowed_licenses`, `max_download_bytes` and
  `download_timeout`, and `blender_status` reports them.

### Fixed
- `blender_workflow` no longer sends a brief that names several domains to the wrong workflow, and a later call with a
  complete-scene brief re-routes to the scene workflow (#107).
- Whole-scene briefs select the scene workflow even when they mention modeling, textures and lighting (#92).
- `humanoid-base-mesh` (anatomical): a limb pointing nearly straight down had the width and depth of its muscle
  volumes swapped, which could weld heavy thighs together.

### Removed
- Unused constants and parameters in the add-on, the acquisition and pipeline packages and a benchmark script.

## 0.4.0 — 2026-12-07 (withdrawn)

Everything below is part of 0.4.1.

### Added
- Whole scenes: `blender_workflow` has a `scene` domain whose plans run from layout to the final render, with a
  city street plan, a rigging plan for existing models, and `atmosphere` and `scene-building` guides.
- Fog: the `fog-volume` recipe, volume nodes in `blender_shader_graph_edit`, and an `atmosphere` section in
  `blender_lighting_inspect`.
- `blender_import_file` imports local glTF, FBX, OBJ and USD files and appends from `.blend`. The tool lists are now
  5.9 KB (compact), 61.2 KB (standard) and 69.4 KB (full).
- `blender_render_still` and `blender_render_animation` take `samples`, `denoise` and `device`; the camera tools
  take `depth_of_field`, `f_stop`, `focus_distance` and `focus_object`.
- City recipes: `street-block`, `building` and `place-instances`.
- Rigging recipes: `armature-rig` binds any mesh to a skeleton from joint positions, `wheel-rig` drives vehicle
  wheels, and `humanoid-rig` takes `fingers` for anatomical bodies, which now store finger landmarks.
- `humanoid-joints` recipe: places joints at given positions, for example to match a reference, and bends
  the mesh and landmarks to follow.
- `humanoid-base-mesh` takes `body="anatomical"`: a dense muscled body with fingers, toes and a face for sculpting
  and rendering, with `muscle` from 0 to 2. It also gains the `relaxed` pose and the `stance` proportion.
- `armor-piece` wraps belts, bracers and greaves around an anatomical body's surface, and takes `span`, `trim` (fur
  roll) and `buckle`.
- `face-parts` recipe: eyes and eyebrows placed from a humanoid's landmarks.
- Sculpting recipes: `sculpt-stroke` (draw, inflate, crease, grab, flatten and smooth along a 3D path, with pressure,
  symmetry, surface distance and quality checks), `sculpt-layer`, `sculpt-analyze` and `sculpt-refine` (local
  subdivision or a dense working copy), with `scripts/sculpt_benchmark.py`. See `docs/sculpting.md`.
- Surface-distance masks: `deform-region` takes `distance="surface"` and `surface-displace` a `geodesic` mask.
- `shrinkwrap-fit` reports a mesh `quality` check apart from deviation and can reject a failed fit.
- Character recipes: `humanoid-base-mesh` builds an original, closed, symmetric humanoid from six presets (neutral,
  stylized, heroic, stocky, slender, brute) with proportion factors, UVs, landmarks and region vertex groups.
  `humanoid-proportions` edits regions, mirrored. `humanoid-rig` builds a deforming rig with deterministic weights
  and optional IK, `rig-inspect` checks the binding and weights, and `rig-pose-test` measures collapse, stretch,
  folds and volume in nine test poses. `armor-piece` fits helmets, pauldrons, bracers, greaves and belts to a
  figure and parents them to its bones. See `docs/character-recipes.md`.
- UV and baking recipes: `uv-inspect` (coverage, overlaps with a stacking policy, flips, distortion, texel density),
  `uv-unwrap`, and `bake-maps` (normal, AO, base color and roughness with Cycles, saved within the output roots,
  with every render and bake setting restored).
- Material recipes: `layered-material` builds seeded procedural materials from a base and masked layers (noise,
  edges, cavity, AO, facing, gradient, sphere, attribute, image), with seven presets and a stylized look.
  `mesh-curvature-mask` and `paint-mask` make masks to paint with. See `docs/texturing-recipes.md`.
- Sculpting through data: `surface-displace` (seeded, masked displacement and smoothing) and `shrinkwrap-fit`
  (fit a template onto a dense surface), with a capability matrix in `docs/sculpting.md`.
- `generate-lods` and `game-readiness`, which checks objects against mobile, PC, character and modular
  environment profiles and accepts declared exceptions. See `docs/game-readiness.md`.
- An asset catalog: `blender_recipe_search(category="asset")` lists starting bodies, armor and materials built
  offline by recipes, with license, units, budgets and compatible rigs in `blender_recipe_get`.
- `blender_recipe_run(background=true)` starts a job for slow recipes such as bakes.
- `blender_view_capture` takes `statistics` (subject and background luminance, clipping, dynamic range and
  heuristic hints) and up to four `variants` (exposure, light scale, world strength, clay) rendered on temporary
  copies. Older add-ons still accept requests that do not use them.
- `scripts/asset_benchmark.py` with eleven asset and lighting briefs, a result schema, a deterministic rubric that
  CI checks, and committed baseline and enhanced results. See `docs/benchmarks.md`.
- Recipe scripts get `mcp_output_path`, which checks a file path against the configured output roots.
- A README showcase of stills and rig animations made through the MCP server, reproducible with
  `scripts/render_showcase.py`.

### Changed
- `blender_world_set` leaves a world's volume in place instead of treating it as a custom setup.
- The tool list grew to 66.4 KB in the full profile (compact: 5.9 KB).
- Tools and batch steps reject unknown parameter names, listing the valid ones, instead of running with defaults.
- `blender_python_exec`, async script jobs and recipes each record an undo step, so undo no longer rolls back past
  script edits. `blender_history_undo` and `redo` report what was removed, added and changed.
- `armor-piece` parents pieces to an unrigged figure and reports their `parent` and `centers`.

### Fixed
- `humanoid-rig` distance weights keep the back of the skull on the head bone.
- `humanoid-base-mesh` anatomical bodies need less cleanup: a flat chest instead of rounded pouches, smoother
  limbs, buttocks and shoulders, a neck that leaves the chin clear, and a face with lids, nose, lips and ears.
  The same arguments therefore give a different shape than before.
- `sculpt-stroke` checks for new self-intersections around the faces it moved, so meshes over 50,000 faces are
  checked too (up to 200,000 moved faces).
- `blender_view_capture` takes `focus` to frame a region and `reference` to blend a picture over the views. The tool
  list grew to 66.8 KB in the full profile (compact: 5.9 KB).
- `armor-piece` takes `level` and `width` for a belt, to set where it sits and how tall the band is.
- `humanoid-rig` with `ik=true` no longer moves the rest pose: the pole angle follows each limb's bones, where a
  fixed angle turned both legs 180 degrees and turned arms with off-axis elbows.
- `humanoid-rig` distance weights follow the surface: fingers beside a thigh stay with the arm, and the face and
  chin follow the head instead of the neck.
- `rig-pose-test` accepts meshes up to 500,000 vertices (was 100,000), measuring them with array maths.
- `humanoid-base-mesh` anatomical bodies build several times faster, so they no longer exceed the 30 s script
  timeout on Blender 3.6.
- `blender_project_save` reports `dirty: false` after a successful save.
- A failed script reports the exception message and line number to the caller; the status report and add-on panel
  leave the message out.
- `scripts/start.sh` and `stop.sh` keep PID, log and client config files per bridge port.
- `deform-region`, `surface-displace` and `shrinkwrap-fit` measure from the visible shape-key mix by default
  (`source="basis"` for the old behaviour) and no longer count other shape keys twice.
- `voxel-remesh` enforces `max_faces` on the real result, not only on its estimate.
- `humanoid-base-mesh` no longer leaves the `neck`, `belly` or `hips` region without vertices, and a refused
  proportion names the product with the preset and the values that preset accepts.
- `humanoid-proportions` keeps centre-region edits of a symmetric mesh exactly symmetric and warns about asymmetry.
- `surface-displace` can smooth with `preserve_volume`, and warns when smoothing changes the shape a lot.

## [0.3.0] — 2026-12-01

### Changed
- `light.update` now refuses to change light data shared by several objects unless `shared_data` is `update_all`
  or `make_single_user`. Moving or rotating such a light works as before.

### Added
- Nine mesh modeling recipes: `indexed-mesh`, `extrude-profile`, `sweep-profile`, `loft-loops`, `deform-region`,
  `symmetrize-mesh`, `bevel-edges`, `boolean-mesh` and `voxel-remesh`. They check input before changing the scene,
  report why a request was rejected, have size limits and are documented in `docs/mesh-recipes.md`. Workflow stages
  name them, and capability search leads to the recipe catalog for tasks such as `curved horn`.
- `blender_capability_describe` returns sample arguments with `detail="example"` or `"schema"`. Every sample is
  checked against the add-on validators and run against Blender.
- Unity, Unreal Engine and Godot delivery guides, and an `engine` filter for `blender_guide_search`.
- Fourteen texturing and lighting guides with tested examples, and surfacing and lighting workflows.
  `blender_workflow` chooses a `domain` (modeling, surfacing or lighting) from the task, or takes it as an
  argument. The guide index now lists IDs only.
- `blender_lighting_rig_apply` / `remove` build three-point, softbox, turntable, portrait and low-key rigs fitted to
  a subject, with the same exposure at any scale, in their own collection. `blender_camera_frame` fits a camera to
  a subject for a given aspect ratio without changing the active camera unless asked.
- `blender_material_diagnose` finds missing textures, wrong color spaces, broken chains, unused nodes, texture
  budget overruns, unexpected alpha modes, unpacked or misplaced channels and glTF export limits, separating errors, warnings, heuristics and unchecked items.
  `blender_material_preview` renders a material on a temporary sphere, plane or cube.
- `blender_shader_graph_inspect` and `blender_shader_graph_edit` read and patch material, world and shader group
  nodes. Patches are limited to listed node types and settings and are all-or-nothing.
- `blender_material_set_texture_set` binds PBR texture sets, including packed ORM, with required choices for normal
  convention, occlusion, opacity and height modes. It validates and loads every file before changing the material,
  never changes a shared image's color space, and warns when a binding will not survive glTF export.
- Material slot tools: `blender_material_slots`, `blender_material_slot_append` / `replace` / `remove` and
  `blender_material_assign_faces` (by face index, vertex group or current slot). Shared meshes need an explicit
  choice, and removing a slot keeps what every other face and object showed, which Blender's own removal does not.
- `blender_world_get` and `blender_world_set` control environment light: plain color, HDRI with rotation, and
  procedural sky, with an optional camera-only background. Custom or shared worlds are never changed without an
  explicit `on_conflict` choice. `blender_view_capture` can preview with `lighting="world"` or `"scene"`.
- `blender_lighting_inspect` reports every light, the camera, world, render settings and color management.
  `blender_color_management_set` changes view transform, look, exposure, gamma and display device with all-or-nothing
  validation. Light tools accept area `shape` and color `temperature`, and report the effective type settings.
- `scripts/context_benchmark.py` measures tool list sizes, replays task traces and can score a local model against
  the Blender scene. CI enforces context limits from `tests/context_budgets.json`. Results and trade-offs are in
  `docs/benchmarks.md`.
- Workflow stages name relevant recipe IDs. Guide search reports matching section IDs and related recipes and
  filters by stage, style and target; recipe search filters by Blender version.
- A recipe catalog (`blender_recipe_search`, `blender_recipe_get`, `blender_recipe_run`) that packages eight
  reviewed library scripts in the wheel and runs them by ID with schema-validated arguments, under the same policy as
  Python execution. `jsonschema` is now a declared dependency.
- Fifteen packaged modeling, surfacing and rigging guides with tested `bpy` examples, plus staged workflows chosen
  from the task, style and target: `blender_workflow`, `blender_guide_search`, `blender_guide_get`, the
  `blender://guides` resources and the `blender_modeling_workflow` prompt.
- `blender_view_capture` returns labelled PNG views of an object or collection as MCP image content, in solid,
  material or wireframe mode, framed from evaluated bounds in a temporary scene that leaves the project unchanged.
  Also works headless.
- Tool profiles (`--profile compact|standard|full`, `--enable-groups`, `--allow-groups`, or the matching
  environment variables). `compact` advertises 15 tools in 5.9 KB instead of every schema (65.4 KB). The default
  stays `full`.
- Compact output (`--output compact`, on by default in the compact profile) pages listings, keeps log tails and
  turns oversized responses into previews that `blender_output_read` can finish without rerunning anything. Budgets
  are set with `--max-response-bytes`, `--page-size` and `--log-tail-chars`.
- Material, collection, keyframe and job listings accept `limit` and `offset`; the hierarchy accepts `max_nodes`,
  `max_depth` and `offset`. Omitting them keeps the previous complete results in full output.
- On-demand discovery: `blender_capability_search` / `describe` / `invoke` / `reset` reach unadvertised actions
  with the same validation, handlers and policy checks as direct calls.
- `blender_status` reports the active profile and accepts `detail` (`auto`, `summary`, `full`).
- `blender_mesh_inspect` reports raw and evaluated mesh counts, local and world bounds, material slots, vertex
  groups, modifiers, connected components and topology findings with sample element IDs, without changing the
  scene. Duplicate-vertex and per-region checks are opt-in, and meshes over `element_budget` fail with
  `budget_exceeded`. Also available as `mesh.inspect` in batches.
- Typed timeline and keyframe tools: `blender_timeline_get` / `blender_timeline_set` and
  `blender_keyframe_add` / `blender_keyframe_list` / `blender_keyframe_remove` over a small allowlist of
  object transforms (`location`, `rotation` in degrees, `scale`) with explicit interpolation modes,
  inserted-vs-overwritten reporting, and clear failures for absent objects/actions.
- Scene organization tools: `blender_collection_create` / `blender_collection_list` /
  `blender_collection_rename` / `blender_collection_add_object` / `blender_collection_remove_object` and
  `blender_object_rename` / `blender_object_parent` / `blender_object_unparent`, including keep-world-transform
  parenting, cycle detection, orphan re-linking, and canonical (collision-suffixed) name reporting.
- `blender_scene_list_objects` gained filters (`name` substring, `collection`, `visibility`) and pagination
  (`limit`, `offset`) with total-match counts; existing callers are unaffected.
- First-class camera and light tools: `blender_camera_create` / `blender_camera_update` (projection, focal
  length or orthographic scale, clipping ranges, rotation or look-at orientation, set active scene camera) and
  `blender_light_create` / `blender_light_update` (`POINT`, `SUN`, `SPOT`, `AREA` with color, energy and
  type-specific shape parameters). Parameters that do not apply to the chosen type return explicit errors.
- `blender_export_gltf` / `blender_export_obj` / `blender_export_fbx` accept `transport="headless"`, exporting
  a `.blend` file in a separate `blender -b` process without a live Blender session (same resolution rules as
  renders: absolute path returned, missing folders created, extensions appended only when absent).

### Fixed
- On Blender 5, `blender_view_capture` with `lighting="world"` or `"scene"` lit a scene that had no world with
  Blender's default grey background, while reporting that there was no environment light. The preview is now black.
- A rejected `light.create` (for example `size` on a SUN light) left a light object and its data in the scene, and a
  rejected type-changing `light.update` left the new type applied. Requests are now validated before any change.
- Rejected mutation requests no longer add undo entries, and the bridge also rejects oversized
  requests when their terminating newline has already arrived.
- Parenting and unparenting with `keep_transform=true` restore a copy of the world matrix after
  changing the parent, so moved children retain their world transform.
- `blender_render_still` / `blender_render_animation` failed with their default output path in an unsaved
  Blender file (`cannot save: 'render.png'`). `//` paths now resolve next to the `.blend` file, or to
  `<temp dir>/blender-mcp/` while the file is unsaved, on both transports.
- Render engine names work across Blender versions: `EEVEE`, `BLENDER_EEVEE` and `BLENDER_EEVEE_NEXT` all
  select EEVEE (its identifier differs between Blender 4.2–4.5 and other releases), `WORKBENCH` is accepted,
  and an unknown engine is reported with the available ones before anything renders.
- Exports accept `//` paths, create missing folders, and no longer turn `model.OBJ` into `model.OBJ.obj`.
- `blender_object_duplicate` failed on Empties (`'NoneType' object has no attribute 'copy'`).
- `blender_material_assign` on a camera, light or Empty now explains that the object cannot have materials.
- A failed `blender_material_set_texture` no longer leaves a stray Image Texture node in the material, and
  setting a texture again reuses the linked node instead of stacking a new one each time.
- Script files are read as UTF-8 by the add-on regardless of the platform's default encoding.

### Changed
- Replaced the add-on entrypoint and monolithic command handler with feature modules, an explicit
  runtime, and a single command registry for validation, undo, and worker-thread dispatch.
- Moved MCP tool definitions into feature modules while preserving all 44 tool names and schemas;
  organized add-on and server tests by feature.
- Moved runnable scenes and workflow recipes into `examples/demos/` and `examples/library/`.
  Saved script paths and approved roots must use the new locations.
- Tree generation, object scattering, and emissive material creation are example scripts executed
  through `blender_python_exec`; their dedicated MCP tools and bridge commands were removed.
- Split TCP transport, headless script templates, and primitive geometry into focused core modules.
- Render and export tools return the absolute path that was written.
- Clearer errors when Blender is not running (`Cannot reach Blender at host:port …`) and when the headless
  transport cannot find the Blender executable (points at `BLENDER_BIN`).

## [0.2.0] — 2026-09-23

### Added
- `scripts/setup.sh`: one-command setup on macOS and Linux (venv, add-on install as a Blender 4.2+
  extension or legacy add-on, replacing old copies; optional `--register claude,codex,claude-desktop`).
- `scripts/start.sh claude|codex|none`: opens Blender with the bridge and launches the client already
  connected to it (MCP server passed on the command line, no client config changes); `scripts/stop.sh`.
- `docs/demos/`: three demos recorded end to end with Claude Code and Codex against a live Blender
  (prompt, tool calls, agent reply, render and Blender screenshot), re-recordable with
  `scripts/record_demos.sh`.
- Plain Blender Python scripts for each demo and `scripts/run_demo.sh` to run them without an AI
  (GUI, background, or through the bridge).
- The add-on honours `BLENDER_MCP_PORT`, so one variable sets the port for both sides.

### Removed
- `scripts/server_start.sh` and `scripts/launch_blender_gui.py` (superseded by `setup.sh` / `start.sh`).

### Security
- The bridge now requires a shared-secret token on every request. The add-on creates
  `~/.blender-mcp/token` (mode 0600); the server and helper scripts read it
  (`BLENDER_MCP_TOKEN` / `BLENDER_MCP_TOKEN_FILE` override). **Update the add-on and server together.**
- Any malformed line now closes the bridge connection, blocking cross-protocol requests
  (e.g. a web page POSTing a JSON command to `localhost:9876`).
- Safe Mode path checks resolve symlinks and no longer accept sibling directories that share a prefix.
- Safe Mode now disables inline code. With no approved roots and an unsaved `.blend`, script and
  Safe Mode paths are refused instead of falling back to the working directory.
- Added the **Allowed Commands** preference (the previously documented tool whitelist was never wired up).
- Docs now describe the module blocklist accurately (it is not a sandbox; `shutil` was never blocked).
- `BLENDER_MCP_HEADLESS=0` disables the headless transport.

### Fixed
- Request timeouts now raise `TimeoutError` instead of being reported as a lost connection on
  Python 3.11+, where `asyncio.TimeoutError` is a subclass of `OSError`.
- `blender_material_set_color` and `blender_material_set_texture` always failed validation.
- Bridge responses larger than 64 KiB failed; the client stream limit is now 32 MiB.
- Responses are matched by request `id`, and the connection is reset after a cancelled or timed-out
  request so a late reply can no longer be returned to the next tool call.
- `SystemExit`/`KeyboardInterrupt` in a script no longer hang the bridge or stop its request timer.
- Script timeouts and cancellation can no longer be swallowed by `except Exception:`.
- `job.status`/`job.cancel`/`job.list` no longer wait behind a running async job, so cancelling
  a running bridge job works.
- Headless jobs that fail to start (bad `BLENDER_BIN`, missing code) are marked `failed` instead of
  staying `running`; invalid requests are rejected before a job is created.
- Headless cancellation kills Blender and propagates; headless runs default to a 3600 s timeout
  (`BLENDER_MCP_HEADLESS_TIMEOUT`); `sys.exit()` in headless scripts still returns a result payload.
- Changing the add-on's Port preference rebinds the bridge.
- `object.translate` rejects `location` and `offset` together; colors accept RGBA; non-finite numbers are rejected.
- Finished jobs are pruned (100 kept) in both job managers; oversized bridge requests are rejected.

### Changed
- Server host/port are configurable via `BLENDER_MCP_HOST`/`BLENDER_MCP_PORT`, plus an optional
  `BLENDER_MCP_TIMEOUT`.
- `transport` is a `"bridge" | "headless"` enum in tool schemas.
- Requires `mcp>=1.2.0,<2` (FastMCP was added in 1.2.0); dropped the unused `pydantic` dependency.
- Add-on ships a `blender_manifest.toml` (Blender 4.2+ extension) and its version matches the package.
- Docker image runs as a non-root user and documents host networking and token mounting.

### CI
- The add-on test suite, mypy checks for the add-on, and add-on coverage now run in CI.
- New end-to-end job runs the bridge and headless transports against a real Blender.
- The publish workflow runs once per GitHub release, grants `id-token` only to the publish job,
  pins actions by SHA, and attaches the add-on zip to the release.

## [0.1.3] — 2026-06-21

### Fixed
- Packaged `models.py` in the Blender add-on zip.
- Removed the Blender add-on's runtime dependency on third-party validation packages.
- Switched the add-on model import to package-relative import for installed zip compatibility.

## [0.1.2] — 2026-06-21

### Added
- CI pipeline (`ci.yml`): ruff lint, ruff format, mypy, pytest with coverage across Python 3.10–3.13.
- Publish workflow now gates on CI passing before releasing to PyPI.
- Ruff configuration (pycodestyle, pyflakes, isort, pep8-naming, pyupgrade, bugbear, simplify, type-checking).
- Mypy configuration with `check_untyped_defs` and `ignore_missing_imports`.
- pytest-cov integration with 50 % minimum coverage threshold.
- `CONTRIBUTING.md` with development workflow, code style, and PR guidelines.
- This `CHANGELOG.md`.
- Runtime validation models for all bridge command parameters (`addon/models.py`).
- `Dockerfile` and `.dockerignore` for containerized deployment.
- Explicit `pydantic>=2.0` dependency (removed again in the next release; it was unused).

### Fixed
- Import sorting and formatting across all source files.
- Ambiguous variable names flagged by ruff (`l` → `line`, `label`).
- Replaced bare `try/except pass` with `contextlib.suppress` in headless executor.
- Kept the Blender bridge request queue timer alive across `.blend` file loads.

## [0.1.1] — 2026-03-08

### Fixed
- Blender bridge execution reliability.
- Documented Codex CLI setup in README.

## [0.1.0] — 2026-02-28

### Added
- Initial MCP server with 27 tools across 7 namespaces: scene inspection,
  object mutation, materials, rendering & export, history, and Python execution.
- Blender add-on with TCP bridge server, command handler, and job manager.
- Headless Blender execution transport (`blender -b --python`).
- Async job system (create, poll, cancel, list) for long-running scripts.
- Safety model: module blocklist, output bounding, cooperative timeouts,
  script path validation, optional tool whitelist.
- Automatic undo for mutation commands.
- Script library with 11 reusable Blender scripts.
- Demo scenes (dam-break simulation, pipe studies).
- PyPI packaging with OIDC-based GitHub Actions publishing.
- Architecture documentation and Python execution design spec.
- Unit tests for MCP server and add-on (mocked `bpy`).

[Unreleased]: https://github.com/djeada/blender-mcp-server/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/djeada/blender-mcp-server/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/djeada/blender-mcp-server/compare/v0.3.0...v0.4.1
[0.3.0]: https://github.com/djeada/blender-mcp-server/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/djeada/blender-mcp-server/compare/v0.1.3...v0.2.0
[0.1.3]: https://github.com/djeada/blender-mcp-server/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/djeada/blender-mcp-server/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/djeada/blender-mcp-server/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/djeada/blender-mcp-server/releases/tag/v0.1.0
