# Benchmarks

A smaller tool list saves context. It does not follow that a model does better with it. This page measures both, and `scripts/context_benchmark.py` reproduces them.

```sh
python scripts/context_benchmark.py sizes                 # tool list bytes; no Blender
python scripts/context_benchmark.py trace --live          # fixed task sequences against a running Blender
python scripts/context_benchmark.py model --model qwen2.5:3b --budgets 4096,8192,32768   # local model
```

For `--live` and `model`, start a throwaway Blender with the bridge and set `BLENDER_MCP_PORT` and `BLENDER_MCP_TOKEN_FILE` to match it. Each task first deletes the scene's objects.

## Limits checked in CI

[`tests/context_budgets.json`](../tests/context_budgets.json) caps each profile's tool count and tool list bytes, discovery pages, action descriptions, guide cards and sections, workflow stages, recipe cards and the server-side bytes of five compact task traces. CI fails when one grows past its limit. Raise a limit only on purpose, and explain why.

## Fixed task traces

Each task is one fixed, successful tool sequence, replayed in both profiles. It shows what the **protocol** costs when a client makes no mistakes. It says nothing about whether a model finds that sequence. Measured against Blender 5.1.1; context bytes are the tool list plus all arguments and result text. Server instructions are empty (0 bytes). All ten runs passed every scene check, and compact results carried no duplicate structured copy.

| Task | Compact bytes | Calls | Full bytes | Calls |
|---|---:|---:|---:|---:|
| Basic prop | 14,119 | 12 | 68,813 | 5 |
| Stylized orc blockout | 16,695 | 12 | 67,838 | 4 |
| PBR material | 12,184 | 10 | 66,282 | 4 |
| Three-point lighting | 9,566 | 6 | 66,664 | 4 |
| Export | 8,154 | 4 | 65,389 | 2 |

Compact used 4 to 8 times fewer bytes and made 1.5 to 3 times as many calls. Images are counted separately because their token cost depends on the client. [Full data](benchmarks/trace-baseline.json).

## Small local model

`qwen2.5:3b` (3.1B parameters, Q4_K_M) on Ollama 0.30.8, temperature 0, seed 0, at most 14 turns, one run per cell, on three tasks that need no scripts. Model-written Python was disabled. Quality is the fraction of checks that pass **in the Blender scene**, whatever the model claims. This run used the server with 79 tools. [Full data](benchmarks/model-qwen2.5-3b.json).

| Context window | Profile | Basic prop | Lighting | Export | Mean |
|---|---|---:|---:|---:|---:|
| 8,192 | compact | 0.25 | 0.00 | 0.50 | 0.25 |
| 8,192 | full | does not fit | does not fit | does not fit | — |
| 16,384 | compact | 0.25 | 0.00 | 0.50 | 0.25 |
| 16,384 | full | 0.00 | 0.00 | 1.00 | 0.33 |
| 32,768 | compact | 0.25 | 0.00 | 1.00 | 0.42 |
| 32,768 | full | 0.00 | 0.50 | 1.00 | 0.50 |

Prompt sizes for this model, with a one-sentence task: **compact about 1,400 tokens, standard about 9,500, full about 10,700.**

### How this changed as tools were added

An earlier run of the same tasks, model and settings used a server with 62 tools. The full list was about 6,300 tokens then.

| Context window | Full, 62 tools | Full, 79 tools | Compact, 62 tools | Compact, 79 tools |
|---|---:|---:|---:|---:|
| 8,192 | 0.67 | does not fit | 0.25 | 0.25 |
| 32,768 | 0.92 | 0.50 | 0.58 | 0.42 |

Seventeen more tools pushed the full list past an 8,192 window, and `standard` with it. At 32,768 the full list scored much lower in this run. One run per cell cannot show that the extra tools caused that drop, but it is a reason to trim what a small model sees.

**What this shows:** a growing tool list costs real context, and this small model remains unreliable with either profile. Where the full list fit, it still scored at least as well as compact on average. It is poor at discovery: it often did not search at all, or invented names.

**What it does not show:** one run of one very small model on three tasks is not a ranking of profiles. Results moved a lot with small changes. In the 62-tool tests, compact lighting scored between 0.0 and 0.75 across runs that differed only in tool wording or window size, even at temperature 0. Larger models may behave very differently. Measure your model before choosing.

While building this benchmark, transcripts led to three changes: the search tool says what it can find, an early `invoke` returns the parameter list, and an unknown action ID suggests close real ones. Each addresses a failure that was observed. With this much variance, the runs do not show that they raised the scores.

## Choosing a profile

- **The full list fits with plenty of room to work** (for this model, a window of 16,000 tokens or more): `full` is the simplest. To trim it without losing direct calls, enable only the groups you need: `--profile compact --enable-groups materials,rendering`.
- **It does not fit:** use `compact`, and add the groups you use often with `--enable-groups` while there is room. Expect extra round trips and some tool-selection errors, and check results with `blender_mesh_inspect` and `blender_view_capture`.
- **Your client cannot change tool lists:** nothing to do; discovery uses a fixed list.

No profile guarantees that a particular small model will complete a task.

## Asset and lighting quality

Context size says nothing about what a model builds. `scripts/asset_benchmark.py` measures the result: fourteen briefs (eleven for assets and lighting, three for [whole scenes](#scenes-streets-and-an-island)) in [`benchmarks/assets/briefs.json`](../benchmarks/assets/briefs.json) (stylized sword, barrel, humanoid head, low-poly orc, rigged humanoid, medieval house, procedural tree, and four lighting cases), a [result schema](../benchmarks/assets/result.schema.json), and committed results with their renders.

```sh
python scripts/asset_benchmark.py validate                     # schema and rubric check; CI runs this, no Blender
python scripts/asset_benchmark.py run --live                   # scripted baseline and enhanced runs
python scripts/asset_benchmark.py model --live --briefs barrel --model qwen3:4b --allow-python
```

`run` replays fixed tool sequences. **Baseline** uses only what existed before recipes: primitives, scale, flat materials and one point light. **Enhanced** uses recipes, a lighting rig and checks. `model` gives the brief's prompt to a local model, as in the context benchmark, and measures whatever it built. Lighting briefs start from a fixture scene (a row of material spheres, a metal bottle), since lighting needs a subject.

### Rubric

Scores are computed from measurements only, so the same scene always gets the same score, and `validate` recomputes every committed score.

| Asset part | Weight | Measures |
|---|---|---|
| Budget | 20 | Triangles inside the brief's range; below it scores `triangles / minimum`, above it `maximum / triangles`; too few objects scale it down |
| Topology | 20 | Share of objects that are closed, manifold surfaces |
| UVs | 15 | Share of objects with a UV map |
| Materials | 15 | Share of objects with a material, times distinct materials over the brief's minimum |
| Readiness | 20 | `game-readiness` under the brief's profile: pass 1, warn or declared exception 0.5, fail 0 |
| Rig | 10 | Bound to an armature; only for briefs that need one |

| Lighting part | Weight | Measures (subject pixels, from `blender_view_capture` statistics) |
|---|---|---|
| Exposure | 30 | Display mean inside the brief's range, falling to 0 at 0.25 outside it |
| Contrast | 25 | Dynamic range in stops inside the range, falling to 0 at 3 stops outside it |
| Clipping | 25 | Clipped share at most the brief's limit, falling to 0 at 10 points above it |
| Separation | 20 | Subject and background means differ by more than about 15% |

What the rubric cannot see is judged by a person from the renders, recorded as an optional `review` (silhouette, proportion, surface and lighting, 0–3 each) that CI does not score: whether a sword reads as a sword, whether proportions are appealing, whether materials look like what they claim. A high score means a technically sound asset, not a good-looking one.

### Results

Blender 5.1.1, scripted runs, renders in [`benchmarks/assets/renders`](../benchmarks/assets/renders). Context is the bytes of tool arguments and results, without the tool list.

| Brief | Kind | Baseline | Enhanced | Calls | Context bytes | What changed |
|---|---|---|---|---|---|---|
| `barrel` | hard surface | 52.3 | 99.1 | 4 → 12 | 690 → 12,879 | 92-triangle cylinder without UVs becomes a lofted barrel with two hoops, UVs and two layered materials |
| `rigged-humanoid` | organic | 67.1 | 99.0 | 19 → 4 | 3,587 → 4,470 | Six separate primitives become one closed, rigged, UV-mapped body; readiness fails drop from 12 to 0 |
| `material-chart` | lighting | 86.7 | 100 | 1 → 1 | 301 → 1,826 | One point light leaves the subject dark (display mean 0.14); a softbox rig lifts it to 0.37 |
| `reflective-product` | lighting | 69.3 | 100 | 1 → 2 | 301 → 2,189 | Dynamic range on the bottle rises from 1.3 to 8.6 stops |

Two findings from building these runs: a uniform bright world made a mirror-like bottle exactly as bright as its background, which the separation check flagged (a darker world fixed it), and readiness counts a declared exception as half a pass, so an exception is not free.

The other seven briefs have no scripted workflow. They exist for `model` runs, and for comparing models or server versions against the same prompts.

## Scenes: streets and an island

A technical rubric does not make a scene photographic. The three scene briefs measure what can be counted on a whole outdoor environment, and keep what only a viewer can judge apart from it. Each is versioned (`revision`) and fixes its camera, real-world scale, look and budgets:

| Brief | Camera | Look | Must hold |
|---|---|---|---|
| `street-day` | 32 mm at eye height down a 70 m street | clear day, dry, weathered asphalt, facades with depth | street 12–24 m wide, buildings 12–45 m tall, furniture on the sidewalk |
| `street-night-wet` | the same | wet night, puddles, lit lamps and windows, mist | the same, and exposure that keeps shadows readable without clipped lights |
| `tropical-island` | 30 mm from the sea | clear day, beach to rock by slope, water meeting the shore | terrain 200–800 m across, palms 4–16 m, water level crossing the terrain |

```sh
python scripts/asset_benchmark.py run --briefs street-day,street-night-wet,tropical-island --live
python scripts/asset_benchmark.py model --briefs tropical-island --model qwen3:4b --allow-python --live
```

A run resets the scene, places the brief's camera, and runs three stages (`blockout`, `materials`, `lighting`). After each it renders a small preview from that camera (a flat Workbench render for the unlit blockout, Cycles after), then renders the final picture (960×540, Cycles, 64 samples, CPU, denoised), measures the scene, and builds it a second time to compare. The full set takes about a minute and a half.

- **Baseline** is what an agent has without the recipes: boxes, cylinders and cones for buildings, posts and palms, flat materials, a sun and a colored world. Placement is computed by formula, so it is a careful baseline.
- **Enhanced** is the recipe sequence: `street-block`, `building`, `facade-detail`, `place-decals`, `street-furniture` and `sky-weather` for the streets (`fog-volume` at night); `terrain`, `terrain-material`, `ocean-surface`, `vegetation`, `rock-variants`, `scatter-on-surface` and `sky-weather` for the island.
- **Autonomous** runs use `model` with the same prompt, so a model builds the scene from words. The camera is placed after it finishes (the prompt says where), so models are judged on the scene, not on cinematography. Results record `autonomy` (`scripted` or `autonomous`, and `recipe-only` or `python-enabled`), calls, errors, retries (a call repeated after the same failure), context bytes, time and render settings, so a scripted success is never reported as an autonomous one. **No autonomous scene result is committed:** no model is installed where these were produced. The path was exercised with a stand-in model, not a real one.

### Objective checks

Computed from measurements, recomputed by `validate`. A part a brief does not ask for is left out rather than given full marks.

| Part | Weight | Measures |
|---|---|---|
| Budget | 15 | Triangles and objects inside the brief's range (below it scores `n / minimum`, above it `maximum / n`), image megapixels within budget |
| Contact | 15 | Share of placed objects (furniture, palms, bushes, rocks) whose lowest vertex is within a tolerance of the ground directly below it: neither floating nor buried |
| Shore | 10 | Island only: water exists, the terrain crosses the water level, the water reaches past the terrain, and the land share is in range |
| Scale | 10 | Extents of named groups against the brief's real-world ranges |
| Materials | 15 | Objects with a material, distinct materials over the minimum, and image textures that loaded |
| UVs | 5 | Objects whose materials sample an image or UV map and have UVs; not scored where none do (these scenes are procedural) |
| Camera | 10 | Required groups (road, buildings, furniture; island, ocean, palms) with enough objects inside the frame |
| Exposure, contrast | 7, 3 | Display mean and dynamic range of the final render inside the brief's ranges |
| Clipping | 10 | Clipped share and crushed share of the final render within limits |
| Reproducible | 10 | Building it again gives the same scene (names, transforms, geometry hash); left out for a model's run, which cannot be replayed |

### Visual review

`visual_review` holds a judgment of the pictures and is never added to the score. It is `unreviewed` until someone looks. A review scores composition, depth, scale, materials, lighting, atmosphere, repetition and artifacts (and vegetation for the island) from 0 (unacceptable) to 3 (convincing), names who looked, and carries the hash of the render it judged; `validate` refuses a review of a picture other than the committed one, and a new run drops a review whose render changed. The scores must come from a person or a vision model that has looked at the render; the previews are for a quick look at the stages.

The committed reviews of the six final renders were made by a vision model (Claude Sonnet 5.5) looking at the pictures, and say so in `reviewer`. That is the same model family that wrote the scenes. Treat the scores as a second look that someone should repeat, not as a verdict. The protocol of issue #81 does not exist as a separate tool in this repository, so the scales here are the ones the issue names.

### Results

Blender 5.1.1, scripted runs, a 20-thread desktop CPU. Renders and previews are in [`benchmarks/assets/renders`](../benchmarks/assets/renders), small JPEGs, and each result stores its manifest (every call with its arguments and seeds), the hash of every picture and the scene digest, so a run can be repeated without a `.blend` file. Nothing is downloaded: every material is procedural, so the manifest lists no [acquired resources](acquisition.md).

| Brief | Objective score | Calls | Context bytes | Triangles | Final render | Visual review (of 24; island of 27) |
|---|---|---|---|---|---|---|
| `street-day` | 82.4 → 100 | 64 → 10 | 12,026 → 18,231 | 684 → 55,246 | 4.5 → 13.0 s | 9 → 14 |
| `street-night-wet` | 82.9 → 99.6 | 67 → 12 | 13,288 → 18,781 | 684 → 55,298 | 5.5 → 27.6 s | 10 → 18 |
| `tropical-island` | 82.1 → 99.2 | 172 → 10 | 34,421 → 17,601 | 2,370 → 763,563 | 2.6 → 19.4 s | 6 → 15 |

What these show, and what they do not:

- **The objective score barely separates a box street from a detailed one** (82 against 100) because boxes placed by formula touch the ground, sit in frame, are the right size and expose well. The budget check is what the baseline fails (it has under 700 triangles). The pictures differ far more than the scores, which is why the review exists, and why a high objective score is not a claim of realism.
- **The recipes need 5.6 to 17 times fewer calls** (10 to 12 against 64 to 172) and build each scene in about a second or less; rendering is the cost.
- **Even the best enhanced pictures are far from photographs.** The reviews list what is missing: haze and dust on the day street, glow around the lamps, repeated palm shapes in an evenly spaced row, boulders with weak contact shadows, a dark flat sky.

Two things went wrong while building this and are why the checks are written as they are. The first contact check measured bounding-box corners, which read 131 of 420 palms as floating because a crown several metres wide on a slope puts its corners far from the ground; it now uses the lowest vertex, where a palm actually stands. And the sky preset exposes for open ground in full sun (−6 EV); on the street, in the shade of its buildings, it gave a display mean of 0.13, and no sun direction fixed it, so the sequence sets −3.5 EV, as a photographer exposing for the shade would.

### Limits

- Contact looks straight down from the lowest vertex, so an object on a vertical face or under an overhang is measured against the wrong surface.
- Camera coverage counts objects with a bounding-box corner in the frame; it does not test occlusion.
- Exposure is read from an 8-bit render, so highlights above white count as clipped but their size is lost.
- Reproducibility compares the scene, not the pixels; a render can differ in noise.
- The island is a height grid with no overhangs, and the water and sky are shading approximations (see [Landscapes](landscapes.md)).
- Only these three briefs exist. They cover one camera each and say nothing about other angles, times of day or Blender versions other than 5.1.1.

## Baked sky against live clouds

Volumetric clouds are the most expensive thing in a sea-level island shot, and they are paid for again on every frame of an animation. `sky-bake` renders the sky and the clouds once into an equirectangular picture that camera rays show, and the clouds are then hidden from rendering. The test scene is a 300 m island (`terrain`, `terrain-material`), an animated ocean, one palm, a `sky-weather` sky and a `cloud-layer` cumulus layer (20 km × 7 km, 500 m thick, 9 km away), seen by a 28 mm camera and rendered with Cycles on the CPU at 960 × 540, 32 samples and denoising. The same three frames (1, 9 and 17) are timed in both runs. Measured on Blender 5.1.1; [full data](benchmarks/sky-bake.json).

| | Seconds per frame (3 frames) | Mean |
|---|---|---:|
| Live cloud volume | 26.56, 26.68, 26.3 | 26.51 |
| Baked sky picture | 6.59, 6.4, 6.32 | 6.44 |

The baked frame costs 24% of the live one (4.12× faster). The bake itself took 14.86 s at 2048 × 1024 and 32 samples, wrote a 1.1 MB EXR and needed an estimated 224 MB of buffers, so it paid for itself on the first frame. A 48-frame animation takes about 324 s that way and about 1272 s with live volumes. The last live and baked frames were compared by eye and by the sky: over the top 18% of the picture the mean display value is 0.400 live and 0.400 baked, and the mean absolute difference per pixel is 0.004.

This is one machine and one scene, and the ratio depends on how much of the frame the clouds fill and on the volume settings. The absolute times will differ on another computer; compare the two rows. Reproduce it with:

```sh
blender -b --factory-startup --python scripts/sky_bake_benchmark.py -- --out sky-bake-benchmark.json
```

The first version of this benchmark exposed two defects in `sky-bake`, now fixed and covered by tests: the bake camera kept Blender's 100 m clip end, so clouds kilometres away were missing from the picture, and a sun lamp that was not listed left the baked clouds lit by the sky alone (the recipe now says so in its notes).

## Sculpting

`scripts/sculpt_benchmark.py` checks organic forms, surface isolation and smoothing shrinkage. See [Sculpting through data](sculpting.md#benchmark).

## Measurement notes

- The full list grows with every feature; check the current size with `python scripts/context_benchmark.py sizes`.
- Bytes are exact for the MCP messages. Clients may reformat schemas.
- `bytes / 4` is only a rough token estimate. For qwen2.5 on these schemas it **overstated** tokens by about half.
- The model benchmark uses the model server's own counts. Ollama silently truncates a prompt that exceeds its window, so before each turn the script measures the prompt in a large window and reports `context_overflow` instead of sending a request that would be cut. With `--api openai`, configure the server's window yourself.
- Image tokens vary by client and are not included.
