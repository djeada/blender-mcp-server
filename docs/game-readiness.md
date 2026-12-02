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

Checks: `triangles`, `topology` (loose parts and zero-area faces fail; open edges warn, or fail when manifold is required; n-gons warn when not allowed), `uv` (missing map, zero-area UV faces), `materials` (count and empty slots), `textures` (size, power of two, missing files; `not_checked` for purely procedural materials, which need baking), `transforms` (unapplied rotation or scale warns, negative scale fails), `origin`, `naming`, `modifiers` (unapplied ones other than Armature warn), `dimensions`, `lods` (`<name>_LOD1` … objects) and `rig` (Armature modifier, unweighted vertices, influences). `export` is always `not_checked`: export with `blender_export_gltf` or `blender_export_fbx` and import the file in the engine to confirm it.

UV overlaps and deformation are not repeated here: run `uv-inspect` and `rig-pose-test` for them.

```json
{"objects": ["Orc"], "profile": "character",
 "exceptions": [{"check": "materials", "reason": "materials are assigned in the engine"}]}
```

A `pass` means these measurable checks pass under the chosen limits. It is not an engine's certification, and it says nothing about how the asset looks.

## LODs

`generate-lods` makes `<name>_LOD1`, `<name>_LOD2` … from the evaluated source by collapse decimation, at `ratios` (default 0.5, 0.25, 0.1) or target `triangles`. Unity's LOD groups and Unreal's FBX import recognise these names. Each result reports triangles, the achieved ratio, and the largest and mean distance from LOD vertices to the source surface.

Decimation damages UV seams, thin parts and silhouettes first, and the deviation is a distance, not a visual check. View each LOD at the distance where it will switch in, and use `symmetry` for symmetric assets.
