# Reviewing, comparing and measuring assets

Three recipes give a person or an assistant evidence about an asset. None of them calls a model, sends anything away or changes the scene. They keep apart what is measured and what someone has to judge.

| Recipe | Gives |
|---|---|
| `review-sheet` | Pictures from fixed views in four modes, and measured problems |
| `asset-summary` | What the scene holds, with a hash of each part, to compare two versions |
| `style-measure` | Numbers that describe an asset's style, to compare it with others |

## Review sheets

```text
blender_recipe_run review-sheet {"objects": ["Crate"], "output_dir": "/work/review", "name": "crate_v1"}
```

This writes one PNG per mode, each with the front, side, top and perspective view in a row, and `crate_v1.json`:

- `shaded`: neutral clay under fixed light, for form.
- `material`: the asset's own materials under the same light.
- `silhouette`: black on white, for how it reads at a distance.
- `wireframe`: triangle edges over clay. Cycles draws triangles, so a quad shows its diagonal.

The camera is orthographic and depends only on the size of the subject. To compare two versions, pass the `camera` of the first result to the second call: a part that shrank then looks smaller instead of being framed again. `path` adds a reference picture as the last cell of the shaded and material sheets.

`source_digest` identifies the shape, pose and materials shown, and each sheet has a `sha256`, so a stored review can be tied to exactly what was looked at.

### Findings

Each is `{check, severity, object, evidence, objective: true}`:

| Severity | Checks |
|---|---|
| `error` | `no-faces`, `zero-area-faces`, `non-manifold`, `inconsistent-normals`, `inverted-normals`, `missing-image`, `empty-material-slot`, `unweighted-vertices`, `no-armature`, `negative-scale`, `invalid-uv`; `no-uv` and `zero-area-uv` when a material uses images |
| `warn` | `loose-vertices`, `duplicate-vertices`, `no-material`, `many-influences` (more than 4 bones), `uneven-scale`, `zero-area-uv` |
| `info` | `open-edges`, `ngons`, `uv-outside`, `no-uv` without images, `mesh-size` |

`status` is `fail` with an error, `warn` with a warning, else `pass`. A pass says these measurements found nothing. Whether the asset looks right, and matches its art direction, is for whoever looks at the sheets. UV overlap is checked by `uv-inspect`, budgets by [`game-readiness`](game-readiness.md) and deformation by `rig-pose-test`.

## Summaries

`asset-summary` returns compact data and writes nothing. It gives each object its type, parent, transform, dimensions, evaluated vertex and triangle counts, materials, vertex groups and modifiers, and a hash of its geometry, UVs, weights and semantic regions. Materials, images, armatures and actions have a hash each.

- Hashes are the same after saving, loading and in another Blender process of the same version. Moving a node in the editor does not change a material's hash; changing one of its values does.
- `geometry_hash` covers the mesh before modifiers and posing. A posed rig keeps it, and a changed modifier shows under `modifiers` and in the triangle count.
- An image whose file cannot be read has a null hash.
- Settings that a newer Blender adds to a node or modifier change its hash, so compare summaries made by the same Blender version.

## Style

```text
blender_recipe_run style-measure {"objects": ["Crate", "Barrel", "Cart"], "path": "/work/style.png"}
```

`style-measure` reports for each asset its proportions, triangle density, how much of its corner length is bevelled and how wide, materials, palette by surface share, texel density, naming convention and rig. What could not be measured is listed under `missing` with the reason: a base colour made by nodes has no single value, and an asset without textures has no texel density. `path` adds a contact sheet.

The server turns such measurements into a proposed [profile](pipelines.md#profiles) and compares other assets with it (`src/blender_mcp_server/pipeline/style.py`). This is arithmetic, and the same input gives the same result:

- **Facts**: ranges and medians, the palette, naming, and outliers (from four assets on).
- **Inferences**, such as "Corners are bevelled", each with a confidence from 0 to 1 and what it is based on.
- **A proposal**: limits a little wider than the measured range without the outliers, the palette, budgets, and a template that checks a model against them. Confidence is lower when the assets disagree, when a feature could be measured on few of them, and with fewer than five assets. Nothing is stored until someone creates the definitions.
- **A comparison** of one asset with a profile lists objective deviations, what was not measured, and separately the questions only looking can answer.

A bevel is recognised as a narrow strip of up to 16 four-sided faces that turns a corner of 45 degrees or more between wider faces. Triangulated, sculpted and organic meshes have none to find, so the share says little about them.
