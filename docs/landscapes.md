# Landscapes and coasts

Eight recipes build a landscape from the ground up: terrain, its surface material, scattered vegetation and rocks, an ocean that meets the shore, and the sky, sun and clouds above it. They share one convention. The terrain records what it is (`elevation`, `slope` and `shore_distance` point attributes and an `mcp_terrain` custom property), and the later recipes read those facts instead of guessing. Every recipe is seeded, bounded, and changes nothing when it rejects a request. See the [recipe catalog](recipes.md) for how recipes run and [whole scenes](scenes.md) for the staged workflow around them.

| Recipe | Does |
|---|---|
| `terrain` | Seeded island, coast, hills, mountains or plain as one editable grid mesh, optionally from a heightmap image |
| `terrain-material` | One shader that blends sand, soil, grass and rock by slope, elevation and shore distance |
| `scatter-on-surface` | Linked copies placed by raycast with slope, water, mask, exclusion, spacing and cluster rules |
| `vegetation` | Palm, bush, fern and grass variants at hero, mid and distant detail |
| `rock-variants` | Boulder, fractured and layered rock variants with flat footing |
| `ocean-surface` | Ocean-modifier water to the horizon, with depth and shore measured on the terrain |
| `sky-weather` | A physical sky, one matching sun and the exposure from a preset: clear midday, hazy, golden hour or overcast |
| `cloud-layer` | Seeded cloud cover as a bounded Cycles volume (a slab, or separate cumulus heaps) or a cheap alpha sheet, with a camera check that warns when it reads as a flat sheet |
| `sky-bake` | Renders the sky and clouds once to an equirectangular picture that camera rays show, so animation stops paying for volumes on every frame |

![A palm island with a beach, boulders and scattered undergrowth beside a turquoise sea](showcase/island.jpg)

The picture is made only from these recipes, through the MCP server, by `python scripts/render_showcase.py island`. It uses a Blender sky, no photographs or downloaded assets.

## An island, step by step

```text
blender_recipe_run terrain          {"name": "Isle", "size": [400, 400], "resolution": 192, "seed": 3}
blender_recipe_run terrain-material {"object": "Isle"}
blender_recipe_run ocean-surface    {"terrain": "Isle", "waves": {"height": 0.5}}
blender_recipe_run vegetation       {"kind": "palm", "name": "Palm", "height": 9, "variants": 4, "lod": "mid"}
blender_recipe_run rock-variants    {"name": "Rock", "style": "angular", "size": 1.5}
blender_recipe_run scatter-on-surface {"surface": "Isle", "name": "Palms", "count": 400, "max_slope": 25,
    "species": [{"source": "Palm_01"}, {"source": "Palm_02"}, {"source": "Palm_03"}],
    "masks": [{"attribute": "shore_distance", "min": 6}]}
blender_recipe_run scatter-on-surface {"surface": "Isle", "name": "Boulders", "count": 60, "max_slope": 55,
    "species": [{"source": "Rock_01", "align": 1}, {"source": "Rock_02", "align": 1}]}
```

The sources stay in the scene where the recipes made them. Hide their collections for rendering once the copies are placed. The scatter takes the sea level from the terrain's `mcp_terrain` record, so the palms keep out of the water without a rule. Pass a different `sea_level` to `ocean-surface` and it updates that record and the terrain masks.

## Running a recipe again

By default a recipe refuses a name that is taken, so a second run never stacks `Isle.001` beside `Isle`. Pass `on_exists="replace"` to `terrain`, `terrain-material`, `scatter-on-surface`, `ocean-surface`, `cloud-layer`, `vegetation` or `rock-variants` and the recipe removes its own earlier output of that name and builds again, with no `.001` objects, meshes or materials left behind. Re-run the same arguments and you get the same `height_hash` or `placement_hash`.

The recipe only removes what it can show it made and you have not changed:

- The `mcp_recipe` custom property records the recipe, original name, a hash of its arguments and an output signature. Collection members carry their own names and signatures so a manual duplicate stays in the scene.
- The signature covers vertex positions, face topology, named float, vector, UV and color attributes, modifier settings and material nodes. A change stops replacement and the message names the affected object. You can still reposition, rotate or scale the island and rebuild it.
- `ocean-surface` refreshes the terrain signature after updating its shoreline masks only if it matched before the update. A previous edit still blocks a rebuild.
- An object or collection with the same name that the recipe did not make is refused with "was not made by …".
- A collection of copies (`scatter-on-surface`, `vegetation`, `rock-variants`) loses only the objects the recipe placed. Anything you added to it stays, the new copies join it, and the result lists it under `replaced.kept`.
- `terrain-material` hands the new material to every object that wore the old one.

The result of a replace carries `replaced: {removed, kept}`, so you can see what went. The checks run before anything is removed, so a refusal leaves the scene as it was.

`sky-weather` works on the world rather than on named objects, so it takes `on_exists` with three values. `error` is the default and refuses a world with nodes of someone else's, as before. `update` changes only the recipe's own sky node, in place: nodes and links you added around it stay, and running it again with the same arguments changes nothing. `replace` rebuilds the recipe's own nodes, which is how you switch between the physical sky and the overcast dome, and puts back the links between them and your nodes. A node that was fed by the old sky node is left unwired, because the dome has no equivalent output. On a world the recipe has not built yet, both just build it. `world_nodes` in the result says `built`, `updated` or `rebuilt`.

## Terrain

`terrain` builds a regular grid of `resolution` × `resolution` cells over `size` metres. Heights come from seeded gradient noise, so the same seed gives the same shape wherever you place it. Four things shape it:

- **Preset.** `island` is surrounded by water and has an irregular outline. `coast` has sea along `shore_edge` and land behind it. `hills`, `mountains` and `plain` have no sea unless you give a `sea_level`. Elevations are fractions of the shorter side, so a preset scales with `size`.
- **Sea level.** `sea_level` sets it explicitly. `land_fraction` instead picks the level that leaves that share of the surface above water.
- **Shore.** `shore` chooses the profile where land meets water: a gentle `beach`, a steep `cliff`, or `none`.
- **Erosion.** `erosion` runs a few passes that slide material down slopes steeper than a talus angle. This is a cheap, mass-conserving approximation. It makes slopes plausible and removes spikes. It does not simulate water, rivers or sediment.

`heightmap` names an image already in the file. Its red channel becomes the base shape, sampled bilinearly, and `detail` adds seeded noise on top. The recipe never reads a path, so file access stays under your [policy](policy.md): load or generate the image first. The grid has one height per point, so terrain has no overhangs or caves. Use `boolean-mesh` or sculpting on the result if you need them.

The result reports vertices, `cell_size`, the elevation range, the real land fraction, bounds and a `height_hash`. Compare hashes to check that two builds match.

## Surface material

`terrain-material` builds one Principled material from the terrain's attributes. Sand sits near the waterline, grass on gentle ground, rock on slopes steeper than `rock_min_slope` or above `rock_line` (a share of the elevation range), and soil elsewhere. Noise breaks up the borders, and a wet band darkens and glosses the ground near the water. Every layer has procedural colour, roughness and bump. In `layers` you can give a layer local images by name (`color`, `roughness`, `height`), which are projected from all sides at `texture_scale` metres. Normal maps are not supported here: bind them with `blender_material_set_texture_set` on a separate material if you need them. The material shades the terrain but does not displace it.

## Scattering

`scatter-on-surface` casts rays straight down onto the evaluated surface, so copies sit on the ground that renders, with the object's transform and modifiers applied. Each species has a source object or collection, a weight, a scale range, a ground offset, an alignment (`0` upright, `1` along the surface normal), a clearance `radius` and optional slope and height limits. Global rules then apply: `max_slope`, `water_level` with `water_margin`, per-vertex attribute `masks`, `exclude` regions (a box, a circle or another object's footprint), `min_spacing`, and `clusters` that gather placements into groups.

Copies share their source's mesh. A collection source becomes collection-instance empties. Placement stops at `count`, at 5000 copies, at `max_triangles`, or when attempts run out, and `stopped` says which. The result counts every rejection by reason (`water`, `slope`, `mask`, `spacing`, `excluded`, `no_hit` and others), which is the first thing to read when fewer copies appear than you asked for. `placement_hash` is the same for the same inputs.

### Exact spots

Matching a reference needs this palm here and that boulder there, not a random spread. Pass `placements` instead of `species`: up to 500 entries of `{source, xy, yaw, scale, tilt_to_normal, pivot, name}`, where `source` is an object or a collection, `xy` is the world position, `yaw` is in degrees and `tilt_to_normal` is `0` (upright) to `1` (along the surface normal). Each one is dropped onto the surface with the same ray as a random placement, so it lands on the evaluated mesh, modifiers and displacement included. With `pivot: base` the lowest point of the source's bounds rests on the ground at any scale, which is what you want for a tree whose origin is in the middle of its trunk.

```text
blender_recipe_run scatter-on-surface {"surface": "Isle", "name": "Hero", "placements": [
    {"source": "Palm_01", "xy": [12, -30], "yaw": 40, "scale": 1.3, "pivot": "base", "name": "PalmNearCamera"},
    {"source": "Palm_02", "xy": [-8, -22], "pivot": "base", "tilt_to_normal": 0.3},
    {"source": "Rock_01", "xy": [4, -18], "pivot": "base", "radius": 1.2}], "max_slope": 30}
```

The rules still apply to every entry: `max_slope`, `water_level` with `water_margin`, `masks`, `exclude`, and each entry's own `radius`, which keeps it clear of the entries before it in the list. An entry that fails is reported, not moved: `rejected_items` gives its index, name, spot, the rule and a sentence such as "the ground slopes 41.2 degrees and max_slope is 35". `placed_items` gives each copy's name, final position, the ground height under it and `gap`, how far the lowest point of its bounds is above the ground (`0` means resting on it). Both lists show the first 50. `count`, `area`, `clusters` and `min_spacing` do not apply and `species` cannot be combined with `placements`.

A copy is named `<name>_<position in the list>`, or the `name` you gave it, so a rejection in the middle never renames the others, and the same list gives the same `placement_hash`. A name you chose must not belong to another object. Running it again with `on_exists="replace"` follows the [rules above](#running-a-recipe-again). To check where something ended up, ask `blender_scene_query` for the ground height under a point or the clearance along a path.

## Ocean

`ocean-surface` builds water as a graded grid that is fine over `extent` and coarser out to `horizon`, with Blender's Ocean modifier displacing it. `waves.height` is the significant wave height in metres. The recipe measures the terrain, not the other way round: each water point stores its `depth` to the ground below and its `shore_distance` to the sea-level contour, and the shader reads them for shallow-to-deep colour, transmission fade and shore foam. With `update_terrain` the terrain also receives `shore_distance`, `beach` and `wetness` masks, so `terrain-material` and the scatter follow the same waterline. Give a `camera` to get a coverage report: whether the water reaches the horizon in the frame and how far the edge dips.

The water is an artistic approximation. There are no caustics, fluid simulation or interaction with objects, foam follows the shore and wave crests, and Cycles and EEVEE render the transparency differently. Check the result in the engine you will deliver with.

## Sky, sun and clouds

`sky-weather` sets the world's sky, the sun and the scene exposure in one call. It keeps one rule: the sun is counted once. With `sun` set to `lamp` (the default) the sky's own disc is switched off and a sun light takes its place, aimed at the same azimuth and elevation, with the same angular size and a strength and colour fitted to the disc. That works in Cycles and EEVEE. With `sky` the disc stays and no lamp is made, which gives exact shadows in Cycles only. With `none` there is skylight alone. Running it again updates the one lamp. It refuses to overwrite an object that it did not make.

| Preset | Sun | Air and dust | Exposure | Suggested haze |
|---|---|---|---|---|
| `clear-tropical-midday` | 68° high, azimuth 150° | clear, little dust | −6.0 | 40 km visibility |
| `hazy-humid` | 52° high, azimuth 150° | much dust | −5.6 | 6 km |
| `golden-hour` | 7° high, azimuth 250° | some dust | −3.0 | 18 km |
| `overcast` | none: a smooth dome, brighter overhead | | −1.2 | 12 km |

Every number can be overridden. Azimuth is a compass bearing in degrees with 0 along +Y and 90 along +X, the same convention `blender_world_set` uses, and the recipe's tests check it by rendering a pole's shadow. A shadow falls away from the sun. The result gives `orientation.direction`, the unit vector toward the sun, so the shot can be planned before rendering.

The preset exposures were measured: they put a mid-grey ground near the middle of the display range with the sky's own light. They assume the scene's current view transform, so a different one needs a different exposure. To change the look, change `exposure`, not the sun strength, or the sun and sky fall out of balance.

Blender 3.6 to 4.5 has the Nishita sky and a dust control. Blender 5 renames the dust control to aerosol and adds multiple scattering, and it has no Nishita type. The recipe uses whichever this build has, and its `capabilities` field names the sky types, the controls it found and any it could not set. The lamp fit was measured by rendering the lamp and the disc on a white plane in both sky generations: within 1% per colour channel for the presets, and within about 7% for other settings down to a 3° sun (the test accepts 10% for those), rougher for a sun below that. The sky and the lamp keep agreeing when air, dust and ozone move, because the fit follows how those dim the disc.

`overcast` builds a dome from the standard overcast law, with no sun and soft shadows. It has no visible clouds. `cloud-layer` makes them:

```text
blender_recipe_run sky-weather {"preset": "golden-hour", "azimuth": 250}
blender_recipe_run cloud-layer {"mode": "sheet", "location": [0, 0, 900], "size": [8000, 8000], "coverage": 0.5}
blender_recipe_run fog-volume  {"density": 0.000217, "size": [400, 400, 80]}
```

The fog density in the last call is the `fog.density` from the first call's result. It comes from a visibility distance (density = 3.912 ÷ visibility), in real metres, and `fog-volume` keeps it inside a box so that nothing is absorbed outside it. A world volume would absorb light across the whole scene, so the recipe does not make one. If the world already has a volume, the recipe keeps it.

`cloud-layer` has two modes. `volume` is a Principled Volume confined to a box with a flat base and a rounded top. Cycles lights and shadows it physically, but a cloud lights up only through volume bounces, so the recipe raises the scene's Cycles volume bounces to 3 (never lowering a higher value, and reporting what it did). On one desktop CPU a 640 × 360 render of a 6 km layer took about 15 s with no bounces, where the cloud comes out nearly black, and about 30 s with three. `sheet` is one alpha plane that is lit from both sides, takes about 2 s in the same test, works in EEVEE, and suits distant sky. A cloud HDRI through `blender_world_set` mode `environment` is the lightest option when the clouds do not need to cast shadows.

### Cumulus heaps and the camera check

`style: "cumulus"` (volume mode) makes separate heaps instead of one noisy slab. Each heap is a Voronoi cell with a flat base at the bottom of the box, a rounded top that falls to nothing at its own edge, some billowing on the dome, and a bluish tint low down that turns white at the top, with clear sky between heaps. `coverage` is the share of heaps that exist, `feature_size` their spacing, `thickness` the tallest tower and `base_tint` the colour of the underside. A thickness of about half the `feature_size` gives round heaps, and more gives towering ones. Seen from sea level a layer reads as a slab and the heaps read as clouds. At a low angle the heaps in front hide those behind them, so a deep layer fills its band almost whatever the `coverage` (a camera 4° above the horizon, looking at a layer eight heaps deep, measured 0.16 cloud at 0.25 and 0.18 at 0.8 on Blender 5.0 and 5.1, and 0.09 and 0.16 on 3.6 and 4.5, against a threefold change in `coverage`); `coverage` shows best from above or in a shallow layer, so make `size` shorter in depth for a sparser sky.

Pass `camera` to check a layer before spending a real render on it. The recipe renders the clouds alone, transparent, at about 160 pixels wide (two to three seconds), and reports the coverage, the opacity, how many separate clouds there are, how ragged the top edge is and a plain reading: `heaps`, `one cloud`, `flat block`, `thin band`, `overcast sheet`, `cut off at the top` or `none`, with warnings that say what to change. It also warns when the camera's clip end stops short of the far side of the clouds. The reading comes from the shape of the top edge and the number of clouds, so it is a guide: a layer seen from a few hundred metres, or one that fills the frame, cannot be told from a flat sheet.

## Baking the sky for animation

A live cloud volume is rendered again on every frame. For any animation with volumetric clouds, bake the sky once and let the camera see a picture:

```text
blender_recipe_run cloud-layer {"style": "cumulus", "location": [0, 9000, 900], "size": [20000, 7000], "camera": "Cam"}
blender_recipe_run sky-bake    {"path": "//bakes/sky.exr", "resolution": 4096, "objects": ["Clouds", "Sky_sun"]}
```

`sky-bake` renders the world and the objects you list from the camera's position, as a 2:1 equirectangular EXR, and sets it as the world's camera background (`blender_world_set` `camera_background_image` does the same for a picture you already have). Then set the cloud object's `hide_render`, so the frames no longer pay for it. The benchmark in [benchmarks.md](benchmarks.md#baked-sky-against-live-clouds) measured 26.5 s against 6.4 s per frame.

- List a sun lamp as well as the clouds. A baked object is lit only by what is in the bake, and a lamp that is not listed leaves the clouds dark. The recipe notes when it finds an unlisted sun.
- Only camera rays see the picture. Light, shadows and reflections still come from the live sky, so baked clouds do not appear in water reflections, and a baked sky does not light the scene any differently.
- The picture is right near the point it was baked from. Move the camera far, or change the sky, the sun or the clouds, and bake again with `on_exists: "replace"`. The recipe never overwrites a file it did not make.
- The bake needs about 112 bytes per pixel of memory; `memory_budget_mb` refuses before rendering when it would be over.

These are stylised clouds and a model sky, not weather. Aerosol, air and ozone are artistic sliders, not measurements, and the preset values are starting points. The sky has no moving clouds, rain, lightning or time of day animation. The recipes do not model a moon or stars, and a night sky needs a different setup. The volume layer becomes slow when it is thick and seen from below, so test with a small render, and set the camera's clip end high enough to reach the layer.

## Vegetation and rocks

`vegetation` makes `variants` seeded shapes of one `kind` at one level of detail. `hero` models leaflets as geometry, `mid` uses one alpha-masked card per frond and `distant` uses a few cards. Each variant is a separate mesh with its origin at the centre of its base, so a scatter puts the base on the ground. Foliage materials use an alpha mask and a per-object colour tint. `rock-variants` carves an icosphere in one of three styles and flattens the base. Both create their materials once and share them across variants, and both refuse to build past `max_triangles`.

These are generated stand-ins. Licensed or photoscanned assets look better up close, and `blender_import_file` brings them in. Use the generators when you need many varied, cheap, deterministic plants and rocks for distance and mid-range shots, or a first pass before assets are chosen. Variants from either source are valid scatter sources as long as the origin is at the base. For a reviewed, repeatable library of generated assets, see the [asset pipelines](pipelines.md) and [issue #79](https://github.com/djeada/blender-mcp-server/issues/79).

## Budgets

A 512 × 512 terrain has 263,169 vertices and builds in about a second. The ocean has about 39,000 vertices at the default `resolution` and about 196,000 at the maximum, however far the horizon is. A scatter reports triangles and an estimated memory figure, and stops at 5,000,000 triangles unless you raise `max_triangles`. Hero palms are about 2,500 triangles, mid about 500 and distant under 200. A cloud sheet is one quad and a cloud volume is a box with eight vertices; their cost is render time, not geometry.
