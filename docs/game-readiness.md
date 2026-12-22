# Asset catalog and game readiness

## Asset catalog

`blender_recipe_search(category="asset")` lists starting assets. Each one is a reviewed recipe with fixed arguments: running it builds the asset in the open file, offline, from code shipped in the package. No binary asset, remote download or third-party data is bundled, so the catalog adds nothing to the package size and needs no attribution beyond this project's MIT license.

| Asset | Type | Built by | Notes |
|---|---|---|---|
| `asset-humanoid-neutral` | Character body | `humanoid-base-mesh` | Head, mitten hands and feet; UVs, landmarks and region groups |
| `asset-humanoid-stylized` | Character body | `humanoid-base-mesh` | Large head, short legs |
| `asset-humanoid-brute` | Character body | `humanoid-base-mesh` | Orc, troll or ogre start |
| `asset-humanoid-slender` | Character body | `humanoid-base-mesh` | Elf start, pointed ears |
| `asset-humanoid-stocky` | Character body | `humanoid-base-mesh` | Dwarf start, 1.35 m |
| `asset-armor-helmet` | Armor | `armor-piece` | Fits a humanoid; parents to `head` when rigged |
| `asset-armor-pauldrons` | Armor | `armor-piece` | A pair; parents to the upper arms |
| `asset-material-skin` | Material | `layered-material` | Procedural; bake for engines |
| `asset-material-leather` | Material | `layered-material` | Needs `mesh-curvature-mask` |
| `asset-material-weathered-metal` | Material | `layered-material` | Needs `mesh-curvature-mask` |

`blender_recipe_get` on an asset adds an `asset` block with its license, source, attribution, units (meters), orientation (Z up, facing -Y), triangle and texture budget, readiness profile and compatible rigs. Only the listed parameters can be changed: name, height, placement and detail for bodies, the target figure for armor, seed and style for materials. The preset is fixed.

The manifest is `src/blender_mcp_server/assets.json`. To add an asset, add an entry that names an existing recipe, its fixed `arguments` and the `parameters` a client may set. Tests check that every asset builds and that its metadata is complete.

Assets are created by Python execution like other recipes, so they need the same permission. They read no files, and they add objects or materials without touching anything else in the scene; the integration suite checks that.

## Game-readiness profiles

`game-readiness` is read-only. It checks up to 32 mesh objects against a profile and returns one status per check: `pass`, `warn`, `fail`, `not_checked`, or `exception` when you declared the deviation intentional.

| Limit | `mobile_prop` | `pc_prop` | `character` | `environment_modular` |
|---|---|---|---|---|
| Triangles (evaluated, with modifiers) | 3,000 | 20,000 | 40,000 | 8,000 |
| Materials | 1 | 3 | 4 | 2 |
| Largest texture | 1024 | 4096 | 4096 | 2048 |
| UV map required | yes | yes | yes | yes |
| N-gons allowed | no | yes | no | yes |
| Closed (manifold) required | no | no | yes | no |
| Origin at bottom centre | yes | yes | yes | no |
| LODs required | 0 | 0 | 0 | 2 |
| Rig required | no | no | yes, at most 4 influences | no |
| Dimensions | — | — | 0.4 to 6 m tall | — |

`profile="custom"` starts from no limits; `overrides` replaces any limit, including `name_pattern` (a regex; the default asks for letters, digits, `_` and `-`, which catches `.001` suffixes) and `warn_fraction` (default 0.9 of a budget warns).

Checks: `triangles`, `topology` (loose parts and zero-area faces fail; open edges warn, or fail when manifold is required; n-gons warn when not allowed), `uv` (missing map, zero-area UV faces), `materials` (count and empty slots), `textures` (size, power of two, missing files; `not_checked` for purely procedural materials, which need baking), `transforms` (unapplied rotation or scale warns, negative scale fails), `origin`, `naming`, `modifiers` (unapplied ones other than Armature warn), `dimensions`, `lods` (`<name>_LOD1` … objects) and `rig` (Armature modifier, unweighted vertices, influences). `export` is always `not_checked`: export with [`game-export`](#exporting-for-an-engine), `blender_export_gltf` or `blender_export_fbx` and import the file in the engine to confirm it.

UV overlaps and deformation are not repeated here: run `uv-inspect` and `rig-pose-test` for them.

```json
{"objects": ["Orc"], "profile": "character",
 "exceptions": [{"check": "materials", "reason": "materials are assigned in the engine"}]}
```

A `pass` means these measurable checks pass under the chosen limits. It is not an engine's certification, and it says nothing about how the asset looks.

## LODs

`generate-lods` makes `<name>_LOD1`, `<name>_LOD2` … from the evaluated source by collapse decimation, at `ratios` (default 0.5, 0.25, 0.1) or target `triangles`. Unity's LOD groups and Unreal's FBX import recognise these names. Each result reports triangles, the achieved ratio, and the largest and mean distance from LOD vertices to the source surface.

Decimation damages UV seams, thin parts and silhouettes first, and the deviation is a distance, not a visual check. View each LOD at the distance where it will switch in, and use `symmetry` for symmetric assets.

## Collision proxies

`collision-proxy` makes the simple meshes an engine turns into colliders. They are not Blender rigid bodies: nothing is added to the scene's physics (`rigid-body` does that).

| `shape` | Made from | Closed and convex |
|---|---|---|
| `box`, `sphere`, `capsule` | A fit in the object's own axes, grown until every vertex is inside | yes |
| `convex` (default) | The convex hull, reduced to `max_triangles` (default 128) and grown until every vertex is inside again | yes |
| `simplified` | Decimation to `max_triangles` (default 500); may be concave, so only for static objects | not guaranteed |

`per_part` makes one proxy per loose part, which fits an arch or a table far better than one hull. `engine` picks the names:

| Engine | Name | What the importer does |
|---|---|---|
| `godot` | `Crate-convcolonly`, or `Crate-colonly` for `simplified` | Makes a static body with that shape and drops the mesh |
| `unreal` | `UBX_Crate_01`, `USP_…`, `UCP_…`, `UCX_…` | Documented by Epic, not tried here. No name exists for a concave proxy, so `simplified` is refused |
| `unity`, `plain` | `Crate_COL` | Nothing: Unity needs an import script or a MeshCollider added by hand |

Each proxy is measured against the source: `closed`, `convex`, `triangles`, `coverage` (share of vertices inside or within `tolerance`), `uncovered_distance`, `overshoot` (how far it reaches past the surface) and `volume_ratio`. An open or concave box, sphere, capsule or hull fails; one that reaches past the surface by more than `max_overshoot` of the object's size warns. An `mcp_collision` property records source, shape and engine. `on_exists="replace"` rebuilds proxies of the same object, unless someone edited them.

## Exporting for an engine

`game-export` writes one model from named `objects`, or one `collection`, and nothing else. Armatures the meshes are bound to, `<name>_LODn` meshes and collision proxies come along unless switched off. The result lists what was left out, and `related` says why a child, LOD or collider stayed behind. After a glTF export the file is read back and its nodes and animations are compared with the request.

```json
{"objects": ["Knight"], "engine": "godot", "clips": ["Knight_Walk", "Knight_Attack"], "output_dir": "/project/export",
 "center_on": "Knight_Rig", "limits": {"max_triangles": 15000},
 "exceptions": [{"check": "material", "object": "Gem", "reason": "the engine supplies this shader"}]}
```

| Engine | Format | Units and axes | Verified |
|---|---|---|---|
| `godot`, `generic` | glb | Meters, Y up, Blender's -Y front becomes +Z | Imported in Godot 4.7.2 by the tests: size, facing, materials, a texture, a looping clip and a convex collider |
| `unity` | fbx | -Z forward, Y up, all scaling in the file's unit | **Not verified in Unity.** Re-imported into Blender only |
| `unreal` | fbx | -Z forward, Y up, scale kept on the objects | **Not verified in Unreal.** Re-imported into Blender only |

For fbx, `axes` and `scale` override the preset. glTF fixes both, so they are refused there.

- **Clips.** Only the actions in `clips` are exported, each from time 0 at its own frame rate; by default none are, and a note names the ones that fit. Clips in one file must share a frame rate. For Godot, a looping clip is exported as `<name>-loop`, which its importer reads as the loop flag. The manifest keeps events with frame and seconds.
- **Checks.** These stop the export: missing texture files, empty material slots, negative scale, a texture without UVs, vertices that follow no bone, a rig that is left out, a procedural or non-Principled material (engines cannot read Blender's nodes: [bake](texturing-recipes.md) it), an open or concave collider, LODs that do not shrink, and your `limits`. An entry in `exceptions` with a reason lets one through and is written to the manifest. `dry_run` reports the checks without writing.
- **Textures.** Packed in a glb, beside a gltf, embedded or copied for fbx, or left out with `textures="none"`.
- **Scene.** Selection, visibility, transforms, poses, actions, NLA and frame rate are put back, also after a failure.
- **Files.** The model and its textures are written to a temporary folder and moved into place. `on_exists="replace"` overwrites only files an earlier export of that name listed.

The manifest, `<name>.export.json` (format `blender-mcp-export/1`), holds objects with triangles and dimensions, clips, collisions, LODs, materials with their pinned resource, checks, exceptions, settings and the sha256 of every file. In a [pipeline](pipelines.md) give the step `"output_dir": {"$workdir": "export"}`: the model and manifest become the run's artifacts, and a failed check fails the step.

Passing checks are not an engine's approval. Physics settings, collision layers, LOD switching distances and materials beyond base color, metallic, roughness, normal, occlusion and emission are set in the engine.

## Looking at and comparing assets

`game-readiness` checks limits. Three more recipes help to judge the rest: `review-sheet` renders contact sheets from fixed views with measured findings, `asset-summary` hashes every part of a scene to show what changed between two versions, and `style-measure` describes proportions, bevels, colours and density so that assets can be compared. See [Reviewing, comparing and measuring assets](reviews.md).
