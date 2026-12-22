# Recipe catalog

Recipes are reviewed scripts that run by ID with checked arguments. They cover common jobs without adding one tool per script, and they ship inside the installed package, so clients do not need to know any file paths.

| Recipe | Does |
|---|---|
| `create-mesh` | Primitive mesh through the data API |
| `create-tree` | Seeded low-poly tree with two materials |
| `scatter-objects` | Seeded linked copies across a disk |
| `emissive-material` | Glowing Principled material |
| `setup-camera` | Create or place a camera |
| `camera-flight` | Fly a camera along timed waypoints: smoothing, quaternion keys, speed and turn tables, limits, clearance checks and a contact-sheet preview ([camera flights](scenes.md#camera-flights)) |
| `rigid-body` | Rigid body physics |
| `physics-effector` | Fluid and collision obstacles |
| `apply-transforms` | Bake transforms into mesh data |

More recipes, each family on its own page:

| Family | Recipes | Page |
|---|---|---|
| Mesh modeling | Custom vertices and faces, extrusions with insets, sweeps, lofts, soft deformation, symmetry, bevels, booleans, voxel remeshing | [Mesh modeling recipes](mesh-recipes.md) |
| Scenes and rigs | Streets, buildings, facade detail, decals, street furniture, instances, fog, rigs for any mesh and for vehicles | [Whole scenes](scenes.md) |
| Landscapes | Seeded terrain, terrain materials, scattering on slopes, palms and rocks, ocean and shoreline, sky, sun and clouds, and baking the sky for animation | [Landscapes and coasts](landscapes.md) |
| Sculpting | Brush strokes into reversible layers, surface analysis, local refinement, masked displacement and smoothing, template fitting | [Sculpting through data](sculpting.md) |
| Characters | Humanoid base mesh, proportions, rig and weights, rig checks, pose tests, armor, animation clips, clip checks and gameplay events | [Character recipes](character-recipes.md) |
| Named parts and generators | Labelled regions edited one at a time, Geometry Nodes groups with checked parameters, modular houses | [Regions and generators](regions-and-generators.md) |
| Texturing | UV inspection and unwrapping, baking, layered materials, curvature and painted masks | [UV, baking and material recipes](texturing-recipes.md) |
| Optimization | LODs, game-readiness checks | [Game readiness](game-readiness.md) |
| Assets | Ready-made bodies, armor and materials with license and budget metadata | [Asset catalog](game-readiness.md#asset-catalog) |
| Sprites | Directional sprite frames from a rig with one fixed scale and anchor, then a shared-palette pixel-art atlas with engine-ready JSON; inventory icons, portraits and effect flipbooks | [Sprites for 2D games](sprites.md) |
| Review | Contact sheets with findings, comparable scene summaries, style measurements | [Reviewing assets](reviews.md) |
| Rendering | Frame ranges that skip what exists, write atomically, report seconds and memory per frame, and stop on cancel or high memory | [Render memory and crash safety](resource-safety.md) |

`blender_recipe_search(category=...)` filters by family: `modeling`, `sculpting`, `characters`, `environment`, `rigging`, `texturing`, `materials`, `optimization`, `rendering`, `sprites` or `asset`.

## Use

1. `blender_recipe_search(query="scatter rocks")` returns IDs and one-line descriptions, in pages.
2. `blender_recipe_get(recipe="scatter-objects")` returns the argument JSON schema with defaults, result fields, side effects, prerequisites, minimum Blender version and an example.
3. `blender_recipe_run(recipe="scatter-objects", arguments={"source": "Oak", "count": 12})` runs it and returns `result`.

Slow recipes such as bakes can run as jobs: `blender_recipe_run(..., background=true)` returns a `job_id` to poll with `blender_job_status`. The job's result is the recipe's result, and a rejected request appears there as `recipe_error`.

These tools form the `recipes` group. The `full` profile advertises them; other profiles reach them through [discovery](profiles.md#use-actions-that-are-not-advertised). `transport="headless"` with `blend_file` runs a recipe in background Blender. As with other headless scripts, changes are not saved unless you save them.

## Safety

A recipe is Python running in Blender, so it **needs the same permission as Python execution**: `allow_python` and, if `allowed_commands` is set, `python.execute`. The catalog grants nothing extra.

- Arguments are checked against the recipe's schema before anything is sent to Blender. Unknown names and non-finite numbers are rejected.
- IDs are looked up in the packaged manifest. No part of a request becomes a file path, and no recipe takes a path argument.
- Recipes are normally sent as inline code. If the policy or Blender preferences forbid inline code, the server sends the installed script's path instead, and Blender runs it only if its folder is in the approved script roots. `blender_recipe_get` reports that folder as `script_root_to_approve` when the shared policy forbids inline code. Approving it requires Blender and the server to see the same files.
- A [mesh modeling recipe](mesh-recipes.md) that rejects its input fails with `invalid_arguments` and the reason, and has changed nothing. Any other failure may have left part of the changes. Each run is one undo step, also when it fails part way, so inspect the scene and use `blender_history_undo` to roll it back.

To let a client run recipes but not arbitrary scripts through this server, use `--allow-groups` with `recipes` and without `scripting`. The shared policy must still allow Python execution.

Your own scripts are unaffected: run them with `blender_python_exec` and `script_path` as before.

## Sharing code across scripts

A first line such as `# mcp:include _shared/landscape.py` prepends one helper from the
script's sibling `_shared` folder. List the helper under the wheel's `only-include` entries.
File-based execution checks both paths against approved roots. Inline execution receives the
assembled source from the catalog. A directive in arbitrary inline code never opens a file.
The combined source has the same size limit as a single script, and its hash covers the helper.
Install matching server and add-on versions when updating this library.

Use `mcp_output_path(path, create_dirs=False)` to validate all user-selected paths before creating
files. A background recipe that writes progress records and observes cancellation declares
`"reports_progress": true` in the manifest. See [Python execution](tools.md#python-execution).

## Add a recipe

Add a reviewed script to `examples/library/` that reads `args` and sets `__result__`. Blender hides the messages of exceptions raised by scripts. To explain a rejected request, check everything before changing the scene and set `__result__ = {"recipe_error": reason}`. Then add an entry to `src/blender_mcp_server/recipes.json` and list the script under `only-include` in `pyproject.toml`; the script is not copied anywhere else. A recipe that writes files must pass every path through `mcp_output_path(path, extensions)`, which applies the configured output roots and creates folders, as `bake-maps` and `paint-mask` do; leave out scripts that write anywhere else. Tests validate the manifest and packaging, and the integration suite must run every recipe and check its result against `output_schema`. Increase the recipe's `version` when its arguments, result or behaviour change.

Scripts in the library that are not in the catalog either write to arbitrary paths (`save_blend.py`, and the fluid cache path in `fluid_domain.py`; use `blender_project_save` to save), set up fluids that can crash some Blender versions, or duplicate typed tools (frame range, keyframes and collections).
