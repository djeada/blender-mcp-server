# Blender MCP Server

An MCP server that lets an AI assistant work in your own Blender. It models, sculpts, textures, rigs, animates, lights and renders through typed tools, 83 reviewed recipes for the hard parts, and offline guides that plan the work.

<img src="docs/showcase/duel.gif" alt="In a torch-lit stone hall a knight with sword and kite shield trades blows with a raider in plate armor, who falls on his back" width="100%">

> *"Make me an RPG pack: a knight, a raider and a mage with weapons, attack and death animations, and a dungeon for them to fight in."*

<table>
<tr>
<td width="60%" valign="top"><img src="docs/showcase/game.gif" alt="The same knight as a pixel-art sprite walks through a torch-lit dungeon in Godot and defeats the raider and the mage in bursts of teal magic" width="100%"></td>
<td width="40%" valign="top"><img src="docs/showcase/shields.png" alt="Twelve numbered shields: round, heater, kite and tower shapes with a cross, a chevron and a star" width="100%"></td>
</tr>
<tr>
<td valign="top"><em>"Now the same characters as sprites, in a small game I can play."</em> It runs in Godot: move with WASD, attack with space.</td>
<td valign="top"><em>"Show me twelve shields for the guild and let me pick one."</em></td>
</tr>
</table>

Build the pack yourself with one command, two to four minutes on a fast desktop. Every character comes out as an animated `.glb`, a sprite sheet, a portrait and a `.blend`:

```sh
python scripts/rpg_pack.py build/rpg-pack
godot --path build/rpg-pack/game
```

Change the guild's paint, and only the assets that use it are built again. [How the pack works](docs/pipelines.md#example-an-rpg-pack).

## Whole scenes too

<img src="docs/showcase/walk.gif" alt="A person in a red jumper walks along a wet pavement at night toward the camera, past lit shopfronts reflected in the road, glancing to the side" width="100%">

> *"Build a wet city street at night with lit shopfronts and low fog. Put a person on the pavement, have them walk toward the camera and look around, and track back with them."*

<table>
<tr>
<td width="50%" valign="top"><img src="docs/showcase/portrait.gif" alt="Head and shoulders of the same person: the eyes glance, the head follows and the eyelids blink" width="100%"></td>
<td width="50%" valign="top"><img src="docs/showcase/jump.gif" alt="The person crouches, swings both arms, jumps forward and lands with bent knees" width="100%"></td>
</tr>
<tr>
<td valign="top"><em>"Close up on the face while they stand and look around."</em></td>
<td valign="top"><em>"Now a standing jump, a bit under a metre forward."</em></td>
</tr>
<tr>
<td valign="top"><img src="docs/showcase/city_night.jpg" alt="A wet city street at night with lit shopfronts, street lamps, fog and a parked red car" width="100%"></td>
<td valign="top"><img src="docs/showcase/still_life.jpg" alt="A green glass bottle, a blue glazed vase, a copper cup, a metal bowl and a brass ball on a wooden table" width="100%"></td>
</tr>
<tr>
<td valign="top"><em>"Park a red car by the kerb and shoot the street from low down with a shallow depth of field."</em></td>
<td valign="top"><em>"A still life on a walnut table: green glass, glazed blue, copper, old metal and polished brass, lit by a window."</em></td>
</tr>
</table>

Nothing here is downloaded or motion-captured. Recipes generate the armor, the weapons, the dungeon, the street, the buildings, the fog, and the person with face, eyes, strand hair, clothes and gait; the car's model and the glass and metal materials are `bpy` code of the kind an assistant writes. Lighting is Cycles with the CC0 HDRIs that ship with Blender ([Poly Haven](https://polyhaven.com)). The quotes show the kind of request to make, not transcripts: [`scripts/rpg_pack.py`](scripts/rpg_pack.py) and [`scripts/render_showcase.py`](scripts/render_showcase.py) send the MCP calls an assistant would send, and [`scripts/lib/rpg_scene.py`](scripts/lib/rpg_scene.py) films the fight, so every picture can be reproduced and changed.

The people are stylized figures, not photoreal ones. Lifelike skin, long hair and cloth that folds are not there yet, and detailed vehicles, plants and props are better [imported](docs/scenes.md#importing).

## Install

You need Python 3.10+ and Blender 3.6+. Clone the repository and run from its root:

```sh
./scripts/setup.sh           # virtual environment and the Blender add-on
./scripts/start.sh claude    # or: codex, none (Blender only)
```

On Windows, use `.\scripts\windows.ps1 Setup` and `.\scripts\windows.ps1 Start`. [Setup](docs/setup.md) covers manual install, client configuration, Docker and a second Blender window; the [compatibility matrix](docs/compatibility.md) lists the releases and platforms that CI exercises.

## First request

Check that **3D Viewport → N → MCP** shows the bridge listening, then ask your client:

> Create a beveled copper cube on a dark plane. Set up a camera and a warm key light, render a preview, and save the scene to a new .blend file.

For anything larger, the assistant starts with `blender_workflow`, which returns a staged plan and the guide sections and recipes for each stage.

## What it can do

| Area | Highlights |
|---|---|
| Modeling | Sweeps, lofts, extrusions, booleans, bevels, remeshing ([mesh recipes](docs/mesh-recipes.md)) |
| Sculpting | Brush strokes along curves, layers, surface displacement, shrinkwrap fitting ([sculpting](docs/sculpting.md)) |
| Texturing | UV unwrap and checks, layered procedural materials, PBR texture sets, baking ([texturing](docs/texturing-recipes.md)) |
| Characters | Humanoid bodies with faces, eyes that look and blink, strand hair, clothing and armor; walk, run, jump, idle, attack, hit and death animation with equipment sockets ([characters](docs/character-recipes.md)) |
| Rigs | Humanoids, any mesh from joint positions, and vehicles whose wheels roll and steer ([rigs](docs/scenes.md#rigs)) |
| Scenes | Streets, buildings, facade detail, weathering, street furniture, fog, HDRI and sky, lighting rigs ([scenes](docs/scenes.md)) |
| Landscapes | Seeded terrain, slope-aware materials, scattering, palms, rocks, ocean, physical sky ([landscapes](docs/landscapes.md)) |
| Game kits | Swords, axes, staffs and shields, modular dungeon pieces, seeded levels, autotiles, icons and effect flipbooks ([levels](docs/levels.md)) |
| Sprites | Characters and props rendered into directional sprite frames with a fixed scale and anchor, then packed into a pixel-art atlas with a shared palette and engine-ready JSON ([sprites](docs/sprites.md)) |
| Delivery | Stills and animations, glTF, FBX and OBJ import and export, LODs and budget checks ([game readiness](docs/game-readiness.md)) |
| Asset production | Saved projects with shared materials, versioned templates, resumable batch builds, variants to pick from, revisions to go back to, reviews and a Godot import check ([pipelines](docs/pipelines.md)) |
| Licensed assets | Opt-in search and verified download of CC0 HDRIs, PBR sets and models, with license and provenance kept ([acquisition](docs/acquisition.md)) |

## Documentation

- [Tools](docs/tools.md) and [recipes](docs/recipes.md): every tool and recipe with its arguments.
- [Guides and workflows](docs/knowledge.md): the offline planning material the assistant reads.
- [Demos](docs/demos/README.md): three worked sessions, from a still life to a headless animation.
- [Benchmarks](docs/benchmarks.md): measured asset, lighting, scene and small-model results.
- [Render memory and crash safety](docs/resource-safety.md): estimates, budgets, resumable frame renders and what happens when Blender is lost.
- [Architecture](docs/architecture.md): how the server and the add-on fit together.

## Small-context clients

By default the server advertises every tool: 90.5 KB of schemas, more than 20,000 tokens. With `--profile compact` it advertises 15 tools (5.9 KB), pages listings and bounds long responses, and the model finds and runs the other actions on demand, at the cost of extra calls. See [tool profiles](docs/profiles.md).

## Security

The add-on listens on loopback and authenticates every request with a private token. A policy file can restrict commands, paths, network access and execution budgets, and headless Blender needs an explicit opt-in. Python scripts run with the permissions of the Blender process, so enable script execution only for code you trust. If a command times out after starting, inspect the scene before retrying a mutation. See [policy and recovery](docs/policy.md).

## Development

```sh
python -m pip install -e '.[dev]'
pytest
BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
```

[Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [MIT license](LICENSE)
