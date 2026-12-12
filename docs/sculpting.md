# Sculpting and retopology through data

Blender's sculpt brushes are operators that need a 3D viewport, a brush, stroke events and Sculpt Mode. Driven from a script they are fragile, depend on UI context and are hard to reproduce. This server therefore treats sculpting as data: brush strokes along 3D paths, reversible layers, masked and seeded displacement and smoothing, local refinement and voxel remeshing within budgets, and fitting a clean template onto a dense surface. Detail then goes to a normal map with [`bake-maps`](texturing-recipes.md#baking).

## Capability matrix

Tested on Blender 3.6, 4.5 and 5.0 in CI and 5.1 locally, through the bridge and in background (headless) Blender. All are [recipes](recipes.md): they add no tools.

| Operation | How | Notes |
|---|---|---|
| Draw, carve, inflate, crease, grab, flatten, smooth | `sculpt-stroke` | Along a straight or curved 3D path, with pressure, taper and symmetry, into a layer |
| Preview, merge, commit, discard | `sculpt-layer` | Layers are relative shape keys |
| Measure and probe before sculpting | `sculpt-analyze` | Read-only: density, parts, curvature, thickness, regions, landmarks |
| Local subdivision, dense working copy | `sculpt-refine` | To a target edge length within a face budget |
| Soft move, scale, inflate | `deform-region` | Through space or along the surface |
| Region proportions | `humanoid-proportions` | Named region groups, mirrored |
| Noise and ridged displacement, masked smoothing | `surface-displace` | Seeded; Laplacian or volume-preserving (Taubin) |
| Voxel remesh | `voxel-remesh` | Loses UVs, weights and edge flow |
| Template fitting onto a surface | `shrinkwrap-fit` | Keeps the template's loops; checks the result's quality |
| Decimation for LODs | `generate-lods` | Collapse; distance-based quality report |
| Multiresolution sculpting, dynamic topology | Not offered | Sculpt Mode and its operators only |
| Viewport brushes (clay, snake hook and others) | Not offered | Need a viewport, a brush and stroke events |
| QuadriFlow remesh | Not offered | Operator with an active object; can fail on non-manifold input |
| Automatic retopology with edge flow for animation | Not possible | Needs an artist or a template; see below |

"Not offered" means no reviewed recipe exists. You can still try these through `blender_python_exec` with your own context overrides, but results vary between Blender versions and transports.

## Analyze, plan, sculpt, inspect, refine

1. **Analyze** with `sculpt-analyze`. `edge_length` says how fine a brush the mesh can carry (aim for a radius of at least three edges), `components` which surfaces are separate, and `convex`, `concave`, `regions` and `landmarks` where things are. Pass `points` to snap rough coordinates onto the surface.
2. **Plan** large forms first: grab and inflate, then draw, then crease. Decide a layer for each feature, and call `sculpt-refine` where detail needs more vertices.
3. **Sculpt** one stroke at a time with `sculpt-stroke`. `dry_run` reports reach and quality without changing anything. `curve=true` bends the path into a smooth curve through its points, so three or four points draw a brow or a lip without corners. `taper` multiplies the radius along the path as `pressure` multiplies the effect: `[0.2, 1, 0.2]` is a spindle, like a muscle.
4. **Inspect** the result's `quality` and `warnings`, then look at it with `blender_view_capture` from at least two views.
5. **Refine**: lower a layer with `sculpt-layer` `set`, discard what did not work, and `commit` what did.

```json
{"object": "Head", "layer": "Brow", "path": [[0.08, -0.87, 0.3], [0.3, -0.8, 0.34]],
 "radius": 0.17, "strength": 0.09, "symmetry": "x"}
```

Coordinates and sizes are in the object's local space. Ridges and folds are `crease` strokes with positive or negative strength; cavities are `draw` with negative strength; horns are `grab` strokes with `sculpt-refine` between them, or `sweep-profile` for a separate part.

## What an edit starts from

- `sculpt-stroke`, `deform-region`, `surface-displace` and `shrinkwrap-fit` measure from `source="mix"`, the shape you see with every shape key at its value, and write only their own change. Repeating an edit therefore builds on the last one, and never counts it twice. `source="basis"` ignores the shape keys.
- `sculpt-stroke` adds to the shape key named by `layer`, creating it if needed. The others add a new key per call. `mode="apply"` moves the vertices and is refused when shape keys exist.
- `humanoid-proportions` always measures from the Basis, so its keys are independent of one another.
- **Modifiers are not part of the source.** Edits move base vertices, and a Subdivision, Mirror or Remesh modifier then changes what you see. To sculpt the evaluated surface, make a dense working copy: `sculpt-refine` with `copy_to` (and `edge_length` to subdivide it further). The original is untouched; shape keys and modifiers are baked into the copy.

## Smoothing dense meshes

`preserve_volume=true` (Taubin) removes fine noise and keeps thickness, so forms much wider than the vertex spacing,
such as ring-shaped bulges on a dense limb, barely change even after many passes. To flatten those, use
`preserve_volume=false` (Laplacian) in a few short passes, check the result, and restore lost volume with `inflate`.
The effect goes into a layer, so it can be discarded.

## Staying on the intended surface

Distance through space reaches the other lip, the next finger or the far side of a thin shell. `sculpt-stroke` therefore measures along the mesh by default (`distance="straight"` turns this off). `deform-region` takes `distance="surface"`, and `surface-displace` a `{"type": "geodesic", ...}` mask. The distance follows edges and face diagonals, so it is approximate, and a point between two surfaces starts on the nearer one.

`symmetry` mirrors a stroke across an object-space plane. On a mesh that is already symmetric the result stays exactly symmetric; otherwise a warning says it cannot.

## Quality checks

- `sculpt-stroke` reports `affected`, displacement, `symmetry_error` and `quality`: flipped and collapsed faces, the largest edge stretch and new self-intersections (checked when the stroke moves at most 200,000 faces, whatever the size of the mesh; `null` otherwise).
- `shrinkwrap-fit` reports `quality` apart from `deviation`: a close fit can still be folded. `on_failure="reject"` refuses a failed fit and changes nothing.
- `surface-displace` warns when smoothing moves a vertex more than 2% of the object's diagonal. Use `preserve_volume`.
- These are geometric checks. They do not say whether a form looks right: capture it.

## Budgets and safety

- Every recipe refuses meshes over its budget before changing anything: 200,000 vertices by default for `sculpt-stroke`, `sculpt-analyze` and `surface-displace` (up to 500,000 with `max_vertices`), and 200,000 for `shrinkwrap-fit`. A path has at most 64 points.
- `sculpt-refine` and `voxel-remesh` have a `max_faces` budget (default 100,000). `voxel-remesh` first estimates, then counts the real result and rejects it before keeping the mesh or the modifier.
- `sculpt-refine` keeps UVs, vertex weights, color attributes, materials and shape keys, interpolated onto the new vertices; refine a region and its edge keeps some triangles and larger faces (`non_quads`). Vertex indices change.
- **Destructive operations are explicit.** Shape keys are the default. `voxel-remesh` lists in `lost` what it discards.
- Invalid masks, such as a missing vertex group or a sphere that touches nothing, are rejected and change nothing.

## A high-to-low workflow

1. **Shape** a dense surface: `sculpt-refine` a blockout or `voxel-remesh` several parts into one, model forms with `sculpt-stroke` and `deform-region`, then `surface-displace` with a mask for pores or erosion.
2. **Check** it with `blender_mesh_inspect` and `blender_view_capture` from several views.
3. **Retopologize** by fitting a clean template with `shrinkwrap-fit`: a humanoid base mesh for a character, or a hand-made low-poly cage. It keeps the template's loops, UVs and weights, and reports the remaining deviation. Where the dense shape departs a lot from the template, block the template into place first, or expect folds.
4. **Bake** the difference with `bake-maps` (`high` = dense mesh, `low` = fitted template): normal and AO.
5. **Reduce** for distance with `generate-lods`.

Automatic remeshing (`voxel-remesh`) and decimation (`generate-lods`) are not retopology. They make even or fewer faces, but not the loops around eyes, mouth, shoulders, elbows and knees that deformation needs. Faces and joints need either a template made with those loops, such as the humanoid base mesh, or manual work.

![Data sculpting: a rock displaced with ridged noise and smoothed, and a 320-face template fitted to the same rock](images/sculpt-fit.png)

## Benchmark

`scripts/sculpt_benchmark.py` runs headlessly and checks geometry: it models a brow, eye sockets, a nose, a mouth crease and a jaw on an egg with strokes only, pulls a horn out of a ball, creases one of two sheets 0.04 apart, and compares volume kept by the two smoothing methods.

```bash
blender -b --factory-startup --python scripts/sculpt_benchmark.py -- --output results.json --render sheet.png
```

![Before and after: brow, eye sockets, nose, mouth and jaw modelled with strokes, from front, three-quarter and side](images/sculpt-benchmark.png)

[Committed results](../benchmarks/sculpt/results.json) (Blender 5.1.1): the back of the head did not move, symmetry error was below 1e-6, and there were no flipped faces or self-intersections. The surface-distance crease moved 0 vertices of the other sheet, against 427 through space. Twenty smoothing passes kept 104% of a ball's volume with Taubin and 23% with Laplacian. The checks show that the requested forms exist and the mesh is sound; they do not judge artistic quality.
