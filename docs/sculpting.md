# Sculpting and retopology through data

Blender's sculpt brushes are operators that need a 3D viewport, a brush, stroke events and Sculpt Mode. Driven from a script they are fragile, depend on UI context and are hard to reproduce. This server therefore treats sculpting as data: masked, seeded displacement and smoothing, voxel remeshing within a face budget, and fitting a clean template onto a dense surface. Detail then goes to a normal map with [`bake-maps`](texturing-recipes.md#baking).

## Capability matrix

Tested on Blender 3.6, 4.5 and 5.0 in CI and 5.1 locally, through the bridge and in background (headless) Blender.

| Operation | How | Bridge | Headless | Notes |
|---|---|---|---|---|
| Soft move, scale, inflate | `deform-region` | Yes | Yes | Shape key or applied; region masks by group |
| Region proportions | `humanoid-proportions` | Yes | Yes | Named region groups, mirrored |
| Noise and ridged displacement | `surface-displace` | Yes | Yes | Seeded; detail limited to existing vertices |
| Masked smoothing and relaxing | `surface-displace` with `smooth` | Yes | Yes | Shrinks thin and curved parts unless `preserve_volume` is set; large moves are reported in `warnings` |
| Voxel remesh | `voxel-remesh` | Yes | Yes | Loses UVs, weights and edge flow; face budget |
| Template fitting onto a surface | `shrinkwrap-fit` | Yes | Yes | Keeps the template's loops, UVs and weights |
| Decimation for LODs | `generate-lods` | Yes | Yes | Collapse; distance-based quality report |
| Subdivision for detail | `blender_object_add_modifier` (Subdivision) | Yes | Yes | Apply the stack with `blender_python_exec` |
| Multiresolution sculpting | Not offered | — | — | Subdividing and applying multires levels needs operators with an active object; sculpting into them needs brushes |
| Sculpt-mode brushes (draw, clay, crease, snake hook) | Not offered | — | — | Need a viewport, a brush and stroke events |
| Dynamic topology | Not offered | — | — | Sculpt Mode only |
| QuadriFlow remesh | Not offered | — | — | Operator with an active object; slow and can fail on non-manifold input |
| Automatic retopology with edge flow for animation | Not possible | — | — | Needs an artist or a template; see below |

"Not offered" means no reviewed recipe exists. You can still try these through `blender_python_exec` with your own context overrides, but results vary between Blender versions and transports.

## Budgets and safety

- Every recipe refuses meshes over its vertex or face budget before changing anything: 200,000 vertices by default for `surface-displace` (up to 500,000 with `max_vertices`), 200,000 for `shrinkwrap-fit`, and an estimated face budget for `voxel-remesh`.
- **Destructive operations are explicit.** `shape_key` is the default mode, which keeps the base shape. `apply` rewrites vertices and is refused when the mesh has shape keys or shares its data. `voxel-remesh` lists in `lost` what it discards.
- Invalid masks, such as a missing vertex group, a missing attribute or a sphere that touches nothing, are rejected and change nothing.

## A high-to-low workflow

1. **Shape** a dense surface: subdivide a blockout or `voxel-remesh` several parts into one, then `surface-displace` with a mask for ridges, pores or erosion, and `deform-region` for larger forms.
2. **Check** it with `blender_mesh_inspect` and `blender_view_capture` from several views.
3. **Retopologize** by fitting a clean template with `shrinkwrap-fit`: a humanoid base mesh for a character, or a hand-made low-poly cage. It keeps the template's loops, UVs and weights, and reports the remaining deviation. Where the dense shape departs a lot from the template, block the template into place first, or expect folds.
4. **Bake** the difference with `bake-maps` (`high` = dense mesh, `low` = fitted template): normal and AO.
5. **Reduce** for distance with `generate-lods`.

Automatic remeshing (`voxel-remesh`) and decimation (`generate-lods`) are not retopology. They make even or fewer faces, but not the loops around eyes, mouth, shoulders, elbows and knees that deformation needs. Faces and joints need either a template made with those loops, such as the humanoid base mesh, or manual work.

![Data sculpting: a rock displaced with ridged noise and smoothed, and a 320-face template fitted to the same rock](images/sculpt-fit.png)
