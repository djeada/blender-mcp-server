# Asset pipelines

An asset project keeps the decisions behind a family of game assets, so that a later session can build them again without the chat that made them: the shared materials and textures, the art direction, what each kind of asset must contain, and every build with its inputs and outputs.

It is separate from `blender_workflow`, which only suggests a plan, and from scene batches, which edit the open scene. A pipeline builds in its own headless Blender and never touches your open file.

## Set up

Builds use the `headless` transport, which the default configuration does not enable. Give the server a [policy file](policy.md) that allows it:

```json
{
  "transports": ["headless"],
  "allow_python": true,
  "allow_inline_code": true,
  "output_roots": ["/home/me/game-assets"]
}
```

Set `BLENDER_MCP_POLICY_FILE` to its path, and `BLENDER_BIN` if `blender` is not on `PATH`. To keep the bridge as well, use `"transports": ["bridge", "headless"]` and give Blender the same policy file.

- `output_roots` must contain the project directory and any file you register from.
- Recipe steps need the same permission as Python execution. Without `allow_inline_code`, add the recipe directory (`blender_recipe_get` reports it) to `script_roots`.
- With `allowed_commands`, add `pipeline.read` (look), `pipeline.write` (define), `pipeline.run` (build) and every command your steps use.

Defining and inspecting work without the headless transport.

## Walkthrough

Four tools: `blender_pipeline_project`, `blender_pipeline_library`, `blender_pipeline_run` and, for what comes after a build, `blender_pipeline_asset`. Each takes `project`, the absolute path of the project directory.

```
blender_pipeline_project(project="/home/me/game-assets", action="init", name="Village")
blender_pipeline_library(project=..., action="examples", id="prop")
```

The `prop` example returns definitions to create in order: two materials, a `medieval` profile that locks them, a crate and a post template, and three assets.

```
blender_pipeline_library(project=..., action="create", kind="resource", id="oak-wood",
                         data={"kind": "material", "color": [0.35, 0.2, 0.09]})
...
blender_pipeline_run(project=..., action="plan", asset="crate-small")
blender_pipeline_run(project=..., action="start", assets=["crate-small", "crate-large", "fence-post"])
blender_pipeline_run(project=..., action="status", run="run-1a2b3c4d5e6f")
```

All three assets export a GLB with the same `oak-wood` and `dark-iron`. Change the wood and rebuild what depends on it:

```
blender_pipeline_library(project=..., action="update", kind="resource", id="oak-wood",
                         data={"kind": "material", "color": [0.5, 0.3, 0.12]})
blender_pipeline_library(project=..., action="impact", id="oak-wood")
blender_pipeline_run(project=..., action="stale")
blender_pipeline_run(project=..., action="rebuild")
```

The rebuild reuses the geometry steps and redoes only what the new material affects. The other examples are `humanoid` (a review checkpoint, rigging and a GLB) `tile` (a top-down render), `sprite` (a crate rendered from four directions and packed into a pixel-art atlas by the [sprite recipes](sprites.md), with a gate on each step's checks) and `animated-sprite` (a rigged humanoid with a walk clip, rendered from four directions, packed into an atlas, with an animated preview; `build`, `directions`, `frame_step` and `colors` are parameters). Files a recipe step writes into a `$workdir` folder are kept as the run's artifacts under that folder's name, such as `atlas/crate.png`.

Resources can also come from a licensed catalog. `find` searches without downloading and `acquire` downloads one asset into a resource that keeps its license and provenance; both are off until the policy allows the network. See [acquiring licensed assets](acquisition.md).

## Definitions

Every definition is versioned. `update` takes the whole new definition and adds a version; pass `version` to refuse the change if someone else got there first. `name@3` pins a version, a plain name means the latest. `examples` with a `kind` returns its JSON schema.

### Resources

| Kind | Files |
|---|---|
| `texture` | One image as `file`, or `files` named by map: `base_color`, `metallic`, `roughness`, `normal`, `ao`, `emission`, `opacity`, `height` |
| `material` | A `.blend` `file` with the material's name in `datablock`; or map `files` and/or a `color` |
| `mesh`, `skeleton` | One model `file`: `.blend` (with `names`), `.glb`, `.fbx`, `.obj` or USD |
| `clip` | The `.json` file `animation-clips` writes with `export` (format `blender-mcp-clip/1`), checked when registered. A step imports it with `animation-clips` and `{"$resource": "walk"}` as `path` |
| `reference` | Any files, such as concept art |

Registering copies the files into the project, so a version always means the same bytes. Record `license` and `source`. Normal maps default to the OpenGL convention; set `{"data": {"maps": {"normal": {"convention": "directx"}}}}` otherwise.

`verify` reports `broken` when a copy in the project is missing or modified, and `source_changed` when the original file has changed since it was registered. `contact_sheet` renders materials and images into one PNG for review, with a legend naming each cell. This is separate from the built-in [asset catalog](recipes.md).

Only the registered file is copied. Keep textures packed in `.blend` materials (a material that reads external files is refused), and prefer self-contained model files: an `.obj` leaves its `.mtl` behind.

### Profiles

Art direction shared by many assets: `settings` (palette, color roles, budgets, dimensions, naming, anything your templates read), default `resources` by slot, `locked` paths and an optional `extends`.

### Generators

A part that several templates build the same way, such as a sword or a house: a recipe or a Geometry Nodes `group` from a pinned `.blend` as `source`, the `parameters` that may vary with their limits, and the `materials` it needs. A step uses it with `{"id": "weapon", "generate": "guild-weapon", "values": {...}, "materials": {"blade": "steel"}}`. Each build pins the generator's version. A material marked `"required": true` must end up on something; the others may go unused.

### Templates

A contract for a family of assets:

| Field | Meaning |
|---|---|
| `parameters` | What may vary: a JSON Schema per name, with `default`; `"locked": true` fixes it |
| `values` | New defaults for parameters of a template this one `extends` |
| `resources` | Slots, each with `kind`, a mandatory `resource` (ID or `{"tags": [...]}`), `required`, `overridable`, `maps` |
| `settings`, `profile`, `locked` | Art direction used and fixed here |
| `prompts` | Named review instructions, each used by a checkpoint step |
| `steps` | What builds the asset |
| `outputs` | Files that must exist for the build to succeed |
| `extends` | A parent template; steps with the same `id` replace its steps, new ones are added |

### Assets

An asset names a `template` and supplies `parameters`, and optionally `profile`, `resources` and `settings`.

Precedence, lowest first: profile chain, template chain, asset. A `locked` path cannot change in a later layer. A resource a template mandates can only be replaced if the slot says `overridable`. When an asset overrides an inherited setting or resource, it must give `override_reason`, and every run records the override.

## Steps

Each step has an `id` and one of:

| Step | Example |
|---|---|
| Reviewed recipe | `{"id": "body", "recipe": "humanoid-base-mesh", "arguments": {...}}` |
| Typed action | `{"id": "bevel", "command": "object.add_modifier", "params": {...}}` |
| Generator | `{"id": "axe", "generate": "guild-weapon", "values": {"kind": "axe"}, "materials": {"trim": "brass"}}` |
| Pinned material | `{"id": "wood", "material": "wood", "objects": ["Crate"]}` |
| Export | `{"id": "model", "export": "glb", "file": "model.glb"}` (`glb`, `gltf`, `obj`, `fbx`) |
| Still render | `{"id": "icon", "render": "still", "file": "icon.png", "params": {...}}` |
| Save the scene | `{"id": "source", "save": true, "file": "source.blend"}` |
| Review | `{"id": "look", "checkpoint": "equipment"}` |

There is no step for arbitrary Python. A command step takes the bridge command name; an unknown one lists those allowed. Parameters are those of the matching `blender_*` tool, as the add-on receives them.

Inside arguments and parameters:

| Reference | Value |
|---|---|
| `{"$param": "size"}`, `"${size}"` | A parameter; the second form also works inside text. `${asset}` is the asset ID |
| `{"$setting": "budgets.max"}` | A merged setting |
| `{"$resource": "slot", "role": "normal"}` | The path of a pinned file (`role` defaults to `file`) |
| `{"$step": "body", "path": "name"}` | Part of an earlier step's result |
| `{"$workdir": "maps"}` | A folder or file in this step's own directory, for outputs such as bakes |

File parameters must use `$resource` or `$workdir`: a literal path would be an input nothing pins.

`needs` lists the steps that must run first; without it a step follows the one before. All steps work on one scene, one at a time, in dependency order. The first starts from an empty scene.

**Quality gates** are `expect` on a step: `{"status": {"in": ["pass", "warn"]}}` on the `game-readiness` recipe, or `{"unweighted_vertices": 0}` on a rig. Rules are a value, or `equals`, `min`, `max`, `in`. A failed gate stops the run before anything is published.

**Mandatory materials** are checked again before every export, render and save. If a later step replaced or edited one, the run fails.

**Checkpoints** pause the run with the instructions and referenced files. No model is called. Answer with:

```
blender_pipeline_run(project=..., action="approve", run=..., data={
  "approved": true, "kind": "human", "reviewer": "Sam", "notes": "Silhouette reads at 64 px", "files": []})
```

The evidence is stored with the run. The server cannot verify who answered: a prompt that says `"reviewer": "human"` refuses a review declared as `agent`, but it is the assistant's job not to declare itself human. A prompt records an instruction and a judgment; it does not guarantee what the asset looks like.

## Runs

`start` returns at once; poll `status`. At most two runs execute at a time. `status` with `step` shows one step's result.

| Status | Meaning |
|---|---|
| `pending`, `running` | Queued or building |
| `waiting` | At a checkpoint |
| `succeeded` | Every step passed and the outputs are published |
| `failed` | `error` and `failed_step` say why |
| `cancelled` | Stopped on request |
| `interrupted` | The server process ended during the run |

`resume` continues a failed, cancelled or interrupted run with the **same locked plan**: the versions it started with, even if newer ones exist. Steps whose files are intact are kept; a retried step starts from the previous checkpoint. To adopt new definitions, `start` a new run.

Each step writes a new checkpoint under `runs/`, and outputs move together into `artifacts/<asset>/<run>/` with a `manifest.json` of versions, file hashes, recipes, Blender version, overrides and approvals. Nothing published is written again.

A step is reused from an earlier run when its definition, inputs, everything before it, the recipe, server and Blender version are all the same, and the earlier files are unmodified. Baking and painting recipes are always run again, as is everything after them.

`stale` compares each asset's last successful build with what it would be now:

| State | Meaning |
|---|---|
| `current` | Nothing relevant changed |
| `stale` | A definition, resource, recipe, server or Blender version differs |
| `damaged` | A published file is missing or modified |
| `blocked` | It no longer compiles, with the reason |
| `never_built` | No successful run yet |

`rebuild` starts runs for stale and damaged assets, up to 20 at a time.

When every output of the template has a `role`, `rebuild` repeats only the steps that lead to the outdated files. `start` with `data: {"representations": ["icon"]}` builds only those.

### Limits of reproduction

The same plan builds the same content, not necessarily the same bytes: renders vary between GPUs and Blender builds, exported files may differ in metadata, checkpoint judgments are made anew, and baking can differ slightly.

## After the build

`blender_pipeline_asset(project, action, asset, record, data)` works on built assets.

**Files by role.** `representations` lists what an asset has (`source`, `game_mesh`, `icon`, `sprite_atlas`...) and whether each file is `available`, `stale`, `missing` or `damaged`. `represent` adds a file you made by hand (`{role, variant, file, depends_on}`); builds never overwrite it.

**Revisions.** `snapshot` saves the definition, files and scene under a content hash. `history` lists them, `diff` compares two (`{from, to, render: true}` adds a side-by-side picture), and `branch` names one. `restore` writes a revision's files to a new folder and changes nothing else; `{"into": "current"}` also makes its definition the asset's next version, and is refused while there are unsaved changes.

**Reviews.** `review_start` renders fixed views and collects measured findings. Add your own with `review_update`, which records them as opinions. `review_correct` saves a revision, applies a new definition and rebuilds; `review_check` measures again. Corrections stop at `max_attempts` (3) or `max_minutes` (60). See [reviews](reviews.md).

**Variants.** `explore` builds up to 24 variants without touching the asset:

```
blender_pipeline_asset(project=..., action="explore", asset="guard-shield", data={
  "axes": {"style": ["round", "heater", "kite", "tower"], "emblem": ["cross", "chevron", "star"]}, "count": 12})
```

An axis is a list or `{"min", "max", "steps"}`. `variant_sheet` puts them in one numbered picture, `judge` records verdicts (`{"verdicts": {"1": "rejected"}}`), and `promote` (`{"number": 7}`) makes one the asset's next version, or a new asset with `as`.

![Twelve shields in four shapes with three emblems, numbered](showcase/shields.png)

**Measuring.** `measure` stores dimensions, triangles, materials and bones for `search`. `style` derives a candidate profile from finished assets, or lists how one differs from a profile (`compare`). It stores nothing: create the profile yourself if you agree with it.

**Engine check.** `engine_check` imports the published files into a temporary Godot project and reports sizes, materials, clips and colliders, with `expect` for what they should be. The result is kept with the files' hashes (`evidence`). It runs the engine only if the [policy](policy.md) lists its path in `engine_binaries`. It checks an import, not how the game plays; there are no adapters for Unity or Unreal.

**Disk use.** `usage` reports it and sets a limit with `{"max_mb": 5000}`, above which no build starts. `prune` lists old runs that nothing needs, and deletes them with `{"apply": true}`.

## Finding things

`blender_pipeline_library` with `search` takes a `query` and filters in `data`: `uses` (every asset with a resource), `material`, `accepts_clip` (rigs a clip fits), `max_triangles`, `status` and more; an unknown filter is answered with the list. Each result says why it matched. Ranking by meaning (`semantic`) is optional and needs a local program in `BLENDER_MCP_EMBED_COMMAND`.

## The panel in Blender

The add-on's **N panel → MCP → Asset Pipeline** browses a project, creates assets from templates, starts builds and answers reviews without an AI client. In the add-on preferences, set **Server Python** to the Python that has `blender-mcp-server` installed (`.venv/bin/python` in a checkout) and **Pipeline Policy** to the server's policy file.

The panel starts a local service with that policy, so the same checks apply, and an MCP session can work on the same project at the same time. Closing the panel's project interrupts the builds it started; they can be resumed.

## Example: an RPG pack

The `rpg-pack` example builds a knight, a raider and a mage on one rig type with idle, walk, attack and death clips, four items, a spell effect, and a dungeon. Every character comes out as a sprite sheet, a portrait, an animated `.glb` and a `.blend`; items as icons and models with colliders; the spell as a flipbook; the dungeon as a layout and an autotile set.

```sh
python scripts/rpg_pack.py build/rpg-pack    # two to four minutes; needs Blender, and Godot for the game check
godot --path build/rpg-pack/game             # arrow keys or WASD move, space attacks
```

![A knight fights a raider and a mage in a torch-lit dungeon](showcase/game.gif)

The script sends only MCP calls. After the first build it starts a new server, changes the paint color of the shields, and rebuilds. On 2026-12-22 (Blender 5.1.1, Godot 4.7.2, 20 cores), that marked the shield and the knight as stale and rebuilt those two; the files of the other seven assets stayed identical.

| | From a template | Without one |
|---|---|---|
| Calls for a character | 2 | 42 to 44 |
| Calls for a weapon or shield | 2 | 5 |

These are counts of build steps, not a test with a language model: the right column assumes one call per step and no mistakes. Defining the pack takes 27 calls and 26 KB once ([full report](benchmarks/rpg-pack.json)). The script approves the reviews itself, so look at the results before you use them.

## The project directory

```
pipeline.db     definitions, runs, events and file hashes (SQLite)
resources/      content-addressed copies of registered files
runs/           working checkpoints, one folder per run and step
artifacts/      published outputs
reviews/        contact sheets and review pictures
objects/        files of saved revisions
working/        restored revisions
backups/        database copies from 'backup'
```

Paths in the database are relative, so you can move or copy the directory. `runs/` grows with every build; you may delete the folder of a run you will not resume, and later builds repeat the work instead of reusing it.

- `backup` copies the database while it is in use, not the files.
- `export` writes all definitions and their history as JSON; `import` adds them to another project, refusing a definition that exists with different content. Copy `resources/` along with it. Run history is not exported.
- `archive` hides a definition from lists and new builds. `delete` is permanent and only works on an archived definition that nothing names and no run used.

Several server processes may open one project: changes are transactional, and a run is executed by one process at a time.

## Security

The project holds files and a database that decide what Blender runs. Open only projects you trust. The tools run only reviewed recipes and listed actions, under the policy and the server's `--allow-groups`; there is no SQL or script tool. Imported `.blend` data can carry drivers; headless Blender runs with automatic script execution disabled. Acquired assets never include `.blend` files or anything executable, and the network is off unless the policy turns it on ([details](acquisition.md#what-is-checked)).
