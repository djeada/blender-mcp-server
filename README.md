# Blender MCP Server

Tell an AI assistant what you want, and it models, textures, lights, rigs, animates and renders it in your own Blender. This server gives any MCP client typed tools for that, 45 reviewed recipes for the hard parts, and offline guides that plan the work. It runs over stdio and connects to an authenticated add-on in Blender.

![A wet city street at night with lit shopfronts, street lamps, fog and a parked red car](https://raw.githubusercontent.com/djeada/blender-mcp-server/main/docs/showcase/city_night.jpg)

> *"Build a wet city street at night with lit shopfronts, street lamps and low fog, park a red car by the kerb, and shoot it from street level with a shallow depth of field."*

![A still life with a green glass bottle, a blue glazed vase, a copper cup, a metal bowl and a brass ball on a wooden table](https://raw.githubusercontent.com/djeada/blender-mcp-server/main/docs/showcase/still_life.jpg)

> *"Make a product-style still life on a walnut table: green glass bottle, glazed blue vase, copper cup, old metal bowl and a polished brass ball, lit like a room with a window to the left."*

## Rigs in motion

<table>
<tr>
<td width="50%" valign="top"><img src="https://raw.githubusercontent.com/djeada/blender-mcp-server/main/docs/showcase/character.gif" alt="A bronze humanoid waving, then flexing both arms with clenched fists"></td>
<td width="50%" valign="top"><img src="https://raw.githubusercontent.com/djeada/blender-mcp-server/main/docs/showcase/hand.gif" alt="A close-up hand curling its fingers one after another"><br><br><img src="https://raw.githubusercontent.com/djeada/blender-mcp-server/main/docs/showcase/tentacle.gif" alt="A tentacle swaying on a chain of bones"></td>
</tr>
<tr>
<td valign="top"><em>"Create a muscular bronze figure, rig it with finger bones, and animate a wave and then a double biceps flex."</em></td>
<td valign="top"><em>"Close up on the hand and curl the fingers one by one."</em><br><br><em>"Model a tentacle with suckers, give it a 12-bone spine and make it sway."</em></td>
</tr>
</table>

<img src="https://raw.githubusercontent.com/djeada/blender-mcp-server/main/docs/showcase/car.gif" alt="A yellow car driving down the wet street with its wheels turning" width="100%">

> *"Rig this car so I only move one control and the wheels roll by themselves, then drive it down the street."*

## What is behind these pictures

The quotes show the kind of request to make; they are not transcripts. The images come from [`scripts/render_showcase.py`](scripts/render_showcase.py), which sends the MCP calls an assistant would send, so you can reproduce and change every one:

```sh
./scripts/start.sh none
.venv/bin/python scripts/render_showcase.py        # --preview for a quick pass, --cpu without a GPU
```

- **Recipes and typed tools** build the street, buildings, fog, humanoid, rigs, turned vessels, lights, cameras and renders.
- **Custom `bpy` code**, sent through `blender_python_exec`, models the car, sets glass, metal and skin materials and keys the poses. An assistant writes this kind of code too, and your policy has to allow it.
- **Lighting** uses Cycles and the CC0 HDRIs that ship with Blender ([Poly Haven](https://polyhaven.com), by Greg Zaal). Everything else is generated; no downloaded models or textures.

Not there yet: lifelike skin, hair and faces, walk cycles, and detailed vehicles, plants and props, which you can [import](docs/scenes.md#importing) instead.

## What it can do

| Area | Highlights |
|---|---|
| Modeling | Sweeps, lofts, extrusions, booleans, bevels, remeshing ([mesh recipes](docs/mesh-recipes.md)) |
| Sculpting | Brush strokes, layers, surface displacement, shrinkwrap fitting ([sculpting](docs/sculpting.md)) |
| Texturing | UV unwrap and checks, layered procedural materials, PBR texture sets, baking ([texturing](docs/texturing-recipes.md)) |
| Characters and rigs | Humanoid bodies, armor, weights and pose tests; rigs for any mesh and for wheels ([characters](docs/character-recipes.md)) |
| Scenes | Streets, buildings, facade detail, weathering decals, street furniture, instancing, fog, HDRI and sky, lighting rigs ([scenes](docs/scenes.md)) |
| Landscapes | Seeded terrain, slope-aware materials, scattering, palms, rocks, ocean, physical sky, sun and clouds ([landscapes](docs/landscapes.md)) |
| Delivery | Render stills and animations, import and export glTF, FBX, OBJ, LODs and budget checks ([game readiness](docs/game-readiness.md)) |
| Asset production | Saved projects with shared materials, versioned templates and resumable batch builds ([pipelines](docs/pipelines.md)) |
| Licensed assets | Opt-in search and verified download of CC0 HDRIs, PBR sets and models with license and provenance kept ([acquisition](docs/acquisition.md)) |

[All tools](docs/tools.md) · [Recipes](docs/recipes.md) · [More demos](docs/demos/README.md)

## Get started

Install Python 3.10+ and Blender 3.6+. Clone the repository and run the commands from its root.

On macOS or Linux, run setup and start your client.

```sh
./scripts/setup.sh
./scripts/start.sh codex
```

Use `claude` for Claude Code or `none` to launch Blender by itself. Run `./scripts/stop.sh` to stop the launched Blender instance.

For a second Blender window, give it its own port. Each port has its own PID and log files, and `stop.sh` stops only that one:

```bash
BLENDER_MCP_PORT=9877 ./scripts/start.sh none
BLENDER_MCP_PORT=9877 ./scripts/stop.sh
```

Each MCP server process talks to one port, so a client that drives both windows needs one server entry per port.

On Windows, run setup, start, and status from PowerShell.

```powershell
.\scripts\windows.ps1 Setup
.\scripts\windows.ps1 Start
.\scripts\windows.ps1 Status
```

`Status` makes an authenticated `scene.get_info` call. Setup also writes `.venv/blender-mcp.json` for your client. See the [Windows client instructions](docs/setup.md#windows) for Claude Desktop, Codex, and alternative install paths.

For manual install, client configuration, and Docker, see [Setup](docs/setup.md). Check the [compatibility matrix](docs/compatibility.md) for the releases and platforms exercised by CI.

## Try it

Confirm that **3D Viewport → N → MCP** shows the bridge listening, then ask your client:

> Create a beveled copper cube on a dark plane. Set up a camera and a warm key light, render a preview, and save the scene to a new .blend file.

Start with `blender_scene_get_info` to inspect the scene and `blender_status` to check the connection. Use `blender_scene_execute_batch` for ordered edits and `blender_project_save` to persist them. The [tool reference](docs/tools.md) includes a batch example, modifier settings, and project lifecycle details.

![The Midnight Observatory project open in Blender with the MCP Bridge panel visible](https://raw.githubusercontent.com/djeada/blender-mcp-server/main/docs/images/observatory-viewport.jpg)

## Modeling guidance

For complex creation, start with `blender_workflow` and read the guide sections it suggests. The packaged guides and staged workflows work offline and cover tasks from a single asset to a whole scene. See [guides and workflows](docs/knowledge.md).

For [whole scenes](docs/scenes.md), a model gets a plan from layout to final render, with recipes for streets, buildings and fog, import of your own models, and render settings. The same page covers rigging for any mesh and for vehicles. For islands, coasts and landscapes, [landscape recipes](docs/landscapes.md) build seeded terrain, a slope-aware surface, palms, rocks, scattering and an ocean that meets the shore.

For shapes that stacked primitives cannot make well, [mesh modeling recipes](docs/mesh-recipes.md) sweep horns and limbs, loft loops, extrude hard-surface parts and run bevels and booleans with input checks.

[Character recipes](docs/character-recipes.md) build an original humanoid base mesh in six presets, edit its proportions, rig and weight it, test it in poses and fit armor to it. [UV, baking and material recipes](docs/texturing-recipes.md) unwrap and inspect UVs, bake normal, AO and color maps, and build layered procedural materials with edge wear, dirt and painted masks. [Game readiness](docs/game-readiness.md) checks assets against mobile, PC and character budgets and makes LODs, and [sculpting through data](docs/sculpting.md) covers displacement, remeshing and template fitting. [Asset benchmarks](docs/benchmarks.md#asset-and-lighting-quality) measure the results, and [scene benchmarks](docs/benchmarks.md#scenes-streets-and-an-island) score street and island builds objectively while keeping a visual review separate.

![Six humanoid presets built by humanoid-base-mesh](https://raw.githubusercontent.com/djeada/blender-mcp-server/main/docs/images/humanoid-presets.png)

## Small-context clients

By default the server advertises every tool. If that list does not fit your model's context window, start the server with `--profile compact`: it advertises 15 tools (5.9 KB of schemas instead of 73.1 KB), pages listings and bounds long responses, and the model finds and runs other actions on demand, at the cost of extra calls. A smaller list is not automatically better, and the full list has grown large: more than 10,000 tokens for the model in our [small-model benchmark](docs/benchmarks.md), too big for an 8,192-token window. See [Tool profiles](docs/profiles.md) for client configurations.

## Policy and recovery

The add-on listens on loopback and authenticates requests using a private token. A shared policy file can restrict commands, paths, and execution budgets. Headless Blender requires explicit opt-in. Python scripts run with the permissions of the Blender process, so only enable script execution for trusted code.

If a command times out after starting, inspect the scene before retrying a mutation. `blender_status` checks that Blender's main thread can answer. See [Policy and recovery](docs/policy.md) for setup, headless migration, timeouts, and error codes.

## Development

```sh
python -m pip install -e '.[dev]'
pytest
BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
```

[Contributing](CONTRIBUTING.md) · [Architecture](docs/architecture.md) · [MIT license](LICENSE)
