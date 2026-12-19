# Blender guides and workflows

The installed server includes short guides for scene building, modeling, surfacing, lighting, rigging and animation. They work offline, without Blender or a language model.

## Get only what the task needs

1. Start complex creation with `blender_workflow`. Pass a task such as `"low poly orc for a game"` or `"model a realistic city street with textures and lights"`. The result includes the stage IDs and the first stage's goal, guide sections, actions and checkpoint. Pass `stage` to read another.
2. `blender_guide_get(guide="organic-modeling", section="pattern")` reads one section.
3. `blender_guide_search(query="sword blade")` finds guides by task words. With no query it returns the index.

`blender_guide_get(guide)` without a section returns a card with the section IDs. Every guide has `use-when`, `avoid-when`, `tradeoffs`, `pattern`, `pitfalls` and `checks`. `section="all"` returns the whole guide, which is under 7,000 characters.

These tools form the `knowledge` group. `standard` and `full` advertise them. In the `compact` profile, reach them through [discovery](profiles.md#use-actions-that-are-not-advertised).

`blender_guide_search` also accepts a guide `domain` (`foundations`, `modeling`, `art-direction`, `surfacing`, `lighting`, `animation`, `scene` or `delivery`), a workflow `stage` such as `uvs`, `style` and `target`. The last three keep only guides that matching workflow stages use. Each result lists up to three `matched_sections` that mention your words, and the first page lists up to three `related_recipes` from the [recipe catalog](recipes.md). `blender_recipe_search` can filter by `blender_version`. `engine` (`unity`, `unreal` or `godot`) hides the other engines' guides and lists that engine's [delivery guide](#engine-guides) first among the matches. Used alone, it returns only that guide.

### Small and full context

Both use the same content. Only the amount retrieved differs.

| | Small context (`compact` profile) | Full context |
|---|---|---|
| Start | `blender_workflow` through discovery: one stage, under 1 KB | `blender_workflow`, or the `blender_modeling_workflow` prompt |
| Read | One section at a time with `blender_guide_get` | `section="all"` or `blender://guides/{id}` |
| Act | The stage's `actions` and `recipes` | The same |
| Move on | `blender_workflow(..., stage=next_stage)` | The same |

Responses longer than the compact budget are paged like [any other response](profiles.md#compact-output).

## Engine guides

`engine-unity`, `engine-unreal` and `engine-godot` cover the file format, axes and units, naming for collision or levels of detail, normal map direction and texture packing. Guides that name no engine apply to all of them. The Python patterns run in Blender in the integration suite, but **the statements about each engine have not been verified inside that engine**. Import one test asset before relying on them.

## Resources and prompt

| MCP item | Content |
|---|---|
| Resource `blender://guides` | JSON index by domain |
| Template `blender://guides/{guide_id}` | One guide as Markdown |
| Template `blender://guides/{guide_id}/{section}` | One section |
| Prompt `blender_modeling_workflow` | A short start for a task: the chosen workflow and its first stage |

Nothing is loaded automatically. Clients that ignore resources can use the tools.

## How a workflow is chosen

Selection uses fixed keyword rules. Pass `domain` to choose directly.

1. A brief whose main subject is a whole place, such as a city street, island, coast, beach, forest or landscape, gets a `scene` plan. A request to “model a city street with textures and lights” keeps the same scene scope throughout.
2. Requests to light or texture that place select `lighting` or `surfacing` from the requested edit. For example, “relight a city street” gets a lighting plan.
3. A request to animate, retarget motion or make a sprite sheet selects `animation`. A specific operation takes priority over words describing the subject. For example, “retarget a character walk cycle with root motion” selects `retarget-animation`.
4. For other tasks a modeling verb selects `modeling`, followed in precedence by lighting and surfacing terms. A bare material such as `wood` selects `surfacing` when no modeling subject matches. “Wood cabin” selects `modeling`, the default domain.

| Domain | Workflows (each domain has a general fallback) |
|---|---|
| `animation` | `sprite-sheet`, `character-animation`, `retarget-animation`, `general-animation` |
| `modeling` | `creature`, `weapon-prop`, `building`, `hard-surface-prop`, `rigging` |
| `surfacing` | `character-surfacing`, `metal-surfacing`, `wood-surfacing` |
| `lighting` | `inspection-lighting`, `portrait-lighting`, `product-lighting`, `night-lighting`, `exterior-lighting`, `interior-lighting` |
| `scene` | `street-scene`, `tropical-island-scene`, `coastal-scene`, `landscape-scene`, `general-scene` |

Within the domain, the subject words pick the workflow. When two match equally, table order breaks the tie. When nothing matches, the domain's general plan has `matched=false`. The reply then has a `note` in place of the plan's `summary`, so a generic plan is never mistaken for a match.

### Keep the plan with its ID

Choosing a plan from the text on every call lets a reworded task land on another plan. The first reply names its plan in `workflow`. Pass that ID back with `stage` and routing is skipped, so `task` can be left out:

```text
blender_workflow task="Tropical island cove matching a reference image" style="realistic" target="render"
  -> workflow "tropical-island-scene", stage_ids ["plan", "layout", "camera", ...]
blender_workflow workflow="tropical-island-scene" stage="layout" style="realistic" target="render"
```

`style` and `target` decide which stages a plan includes, and without a task they fall back to the plan's own defaults, so pass back the values the first reply echoed. When the stage is not in the plan, the error names the plan the task was routed to and lists up to four plans that have the stage, the ones whose keywords the task mentions first: `'layout' is in tropical-island-scene, coastal-scene; pass workflow='tropical-island-scene' to use it`. An unknown ID lists every valid one. The router remembers nothing between calls, so a client that passes neither `workflow` nor the same task text can still land on another plan. Style (`lowpoly`, `stylized`, `realistic`) and target (`render`, `game`) come from the arguments, then words in the task, then defaults. They decide which stages apply. For example, realistic scene plans include optional weathering, and game targets include delivery checks.

Scene stages can name earlier stages in `requires` and suggest a limit on correction passes in `max_revisions`. The client checks each checkpoint and chooses whether to proceed, revise, or save the current state and report issues. See [whole scenes and example briefs](scenes.md).

Lighting guides give light levels as ratios, stops and irradiance, and compute power from distance, because no power value suits every scale. The light-unit statements in them were checked against Cycles renders on Blender 5.1. The art direction advice is a starting point and has not been reviewed by a specialist.

## Adding a workflow

Use `src/blender_mcp_server/knowledge/workflows.json` for the order of steps, task keywords, defaults
and checkpoints. Put a recurring step in `shared_stages` and reference its key in each plan.
A stage can name catalog recipes and suggest arguments for one of its listed actions.
The client still chooses the subject and invokes the action.

For example, `blender_workflow(workflow="portrait-lighting", stage="key")` suggests
`{"rig":"portrait"}` for `blender_lighting_rig_apply`. Add an object or collection to apply it.
Named layouts are in `lighting_rigs.json` in the same directory.
`blender_workflow(task="make a directional sprite sheet")` starts with subject size and anchor,
then covers optional motion, frame rendering and atlas verification.

## Writing guides

Guides live in `src/blender_mcp_server/knowledge/guides/`. Each is Markdown with a JSON header (`version`, `domain`, `title`, `summary`, `tags`, `related`, and `engines` only for engine-specific advice), and `##` headings become section IDs. Increase `version` when the advice changes. In `workflows.json`, a scene plan can include its own stage or reference one from `scene_stages` by name.

Tests check the headers, sections, links, tool names and sizes. Every `python` block runs through the real bridge in the integration suite, and any mesh it creates must pass `blender_mesh_inspect` without errors or warnings. Examples must work on every [supported Blender version](compatibility.md), so test for attributes where APIs differ.
