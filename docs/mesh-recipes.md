# Mesh modeling recipes

Reusable algorithms for the shapes that stacked primitives cannot make well. They are part of the [recipe catalog](recipes.md), so they add no tools to a client's context. Find one with `blender_recipe_search`, read its schema with `blender_recipe_get` and run it with `blender_recipe_run`.

| Recipe | Does | Changes |
|---|---|---|
| `indexed-mesh` | Mesh from your own vertices and faces, with topology checks | New object |
| `extrude-profile` | Extrude an outline, with taper, rim, pocket or raised panel | New object |
| `sweep-profile` | Sweep a circle or outline along a path: horns, tusks, tails, pipes, rings | New object |
| `game-weapon` | Sword, sabre, dagger, axe, mace, spear, staff or shield as one closed, UV-mapped mesh | New object |
| `loft-loops` | Resample, align and bridge loops: limbs, torsos, vessels, sheets | New object |
| `deform-region` | Soft move, scale or inflate near a point, with symmetry, through space or along the surface | Shape key, or vertices |
| `symmetrize-mesh` | Copy one side over the other and weld | Rewrites the mesh |
| `bevel-edges` | Bevel edges sharper than an angle | Modifier, or rewrites |
| `boolean-mesh` | Difference, union or intersect with closed-surface checks | Modifier, or rewrites |
| `voxel-remesh` | Fuse and rebuild as voxel quads within a face budget | Modifier, or rewrites |
| `surface-displace` | Seeded noise or ridged displacement and smoothing inside a mask | Shape key, or vertices |
| `shrinkwrap-fit` | Fit a template onto a dense surface, keeping its loops, UVs and weights | Shape key, or vertices |

The last two are [sculpting through data](sculpting.md), with a capability matrix of what scripted sculpting can and cannot do.

For modifier stacks without these checks, use `blender_object_add_modifier`.

Two more modeling recipes have a page of their own, [Regions and generators](regions-and-generators.md): `semantic-regions` names the parts of a mesh and edits one at a time, and `node-generator` runs Geometry Nodes groups and builds modular houses.

## Shared rules

- **Coordinates.** Blender units, right-handed, Z up. Points are in the object's local space; `location` places the object. `extrude-profile` takes its outline in XY and extrudes along +Z from Z 0.
- **Mode and context.** Meshes you edit must be in Object Mode. `boolean-mesh` and `voxel-remesh` refuse objects that Blender does not evaluate, such as ones disabled in viewports. The recipes use the data API and `bmesh`, not `bpy.ops`, so they need no 3D viewport.
- **All or nothing.** Input is checked before the scene changes. A rejected request fails with `invalid_arguments`, says why and changes nothing. Run outside `blender_recipe_run`, for example with `blender_python_exec`, the same rejection appears as `{"recipe_error": "..."}` in `result`.
- **Determinism.** No randomness. The same arguments give the same geometry on the same Blender version. Boolean, remesh and bevel results come from Blender and can differ between versions.
- **Winding.** Closed results face outward. `indexed-mesh` keeps the winding you give it and reports `outward`, unless you set `recalculate_normals`.
- **UVs.** The four recipes that create meshes make none. Unwrap before using image textures.
- **Verify.** Check results with `blender_mesh_inspect` and look at them with `blender_view_capture`. The recipes do not detect faces that pass through each other.
- **Permission and undo.** Like all recipes they need Python execution permission, and each run is one undo step.

## Destructive or not

| Recipe | Keeps the original with | Rewrites with | `apply` refuses |
|---|---|---|---|
| `deform-region` | `mode="shape_key"` (default) | `mode="apply"` | Shape keys |
| `bevel-edges` | `mode="modifier"` (default) | `mode="apply"` | Shared mesh data, shape keys |
| `boolean-mesh` | `mode="modifier"` (default) | `mode="apply"` | Shared mesh data, shape keys, any modifier on the target |
| `voxel-remesh` | `mode="modifier"` (default) | `mode="apply"` | Shared mesh data, shape keys, any modifier |
| `symmetrize-mesh` | Use a Mirror modifier instead | Always | Shared mesh data, shape keys |

`deform-region` refuses shared mesh data in both modes, since a shape key also belongs to the mesh. A live boolean follows the cutter, so keep the cutter in the file.

What survives:

| Recipe | Topology | UVs and vertex weights |
|---|---|---|
| `deform-region` | Unchanged | Preserved |
| `bevel-edges` | New faces along edges | Carried over by Blender |
| `symmetrize-mesh` | One side replaced | Copied from the kept side: UVs overlap, and `.L`/`.R` groups are not swapped |
| `boolean-mesh` | Cut and rebuilt | Interpolated by Blender; check them afterwards |
| `voxel-remesh` | Completely new | Lost, with color attributes and per-face material choices. The result lists them in `lost` |

## Topology and limits

| Recipe | Topology | Limits |
|---|---|---|
| `indexed-mesh` | As given | 20,000 vertices and faces, 64 corners per face |
| `extrude-profile` | `N*segments` side quads, one N-gon per cap; a rim adds `N` quads, a non-zero `inset_depth` adds `N` more | 256 corners, 64 segments |
| `sweep-profile` | `rings × sides` quads, triangle fans at pointed tips, N-gon caps | 64 path points, 128 sides, 100,000 vertices |
| `loft-loops` | `(loops-1) × points` quads (`points-1` per band when open), N-gon caps | 64 loops, 128 points per loop |
| `deform-region` | Unchanged | 200,000 vertices |
| `symmetrize-mesh` | Cuts faces crossing the plane | 100,000 vertices |
| `bevel-edges` | Blender's bevel | 100,000 edges, 16 segments |
| `boolean-mesh` | Blender's boolean | 100,000 faces per input |
| `voxel-remesh` | About `area / voxel_size²` quads | `max_faces` up to 500,000, 2,000 voxels per axis |

N-gon caps may be concave. Triangulate them if your engine or exporter needs it.

Degenerate input is refused: repeated points, faces without area, self-crossing outlines, insets that would fold, paths that turn back more than 150 degrees and loops that coincide. Two problems are warnings instead, because the result can still be useful: a sweep that bends more tightly than its cross-section, and a loft cap on a loop that is not flat.

## How the algorithms behave

- **Sweep frames** use rotation-minimizing transport (double reflection), so a section does not flip where the curve straightens or reverses its bend. On closed paths the leftover rotation is spread along the whole length. Corners are mitered. `catmull_rom` is centripetal, which avoids cusps within a segment.
- **Radii** are spread evenly over the path length, whatever the control point spacing.
- **Lofts** run straight from loop to loop. Add loops for a rounder profile. Resampling keeps each loop's first point but can cut other corners; use `resample=false` to keep your own points. Alignment compares each loop with the previous one after removing the offset between them. Set `align=false` if you have already ordered them.
- **Insets** use mitered offsets and are rejected unless the whole inner outline stays that distance inside the outer one.
- **Symmetric deforms** average overlapping brushes, so vertices on the mirror plane stay on it. The recipe does not make an asymmetric mesh symmetric.
- **Bevel clamping** can silently use a smaller width. The result warns when `width` is more than half the shortest sharp edge, which booleans often create.

Voxel remeshing is not retopology: it does not give animation-friendly edge flow.

## Examples

Each block is the `arguments` of one `blender_recipe_run` call.

### Curved horn or tusk

`recipe="sweep-profile"`. A final radius of 0 makes a pointed tip.

```json
{"name": "Horn", "path": [[0, 0, 0], [0.35, 0, 0.45], [0.45, 0, 1.0], [0.25, 0, 1.45]],
 "radii": [0.22, 0.17, 0.09, 0], "sides": 20}
```

### Continuous tapered limb

`recipe="sweep-profile"` works when the cross-section stays round:

```json
{"name": "Leg", "path": [[0, 0, 0], [0.04, 0, 0.5], [0, 0, 1.0]],
 "radii": [0.09, 0.13, 0.1, 0.17, 0.2], "sides": 16, "samples_per_segment": 6}
```

Use `recipe="loft-loops"` when the section changes shape. Loops may have different point counts:

```json
{"name": "Forearm", "points": 8, "loops": [
  [[0.2, 0, 0], [0, 0.18, 0], [-0.2, 0, 0], [0, -0.18, 0]],
  [[0.28, 0, 0.45], [0.2, 0.17, 0.45], [0, 0.23, 0.45], [-0.2, 0.17, 0.45],
   [-0.28, 0, 0.45], [-0.2, -0.17, 0.45], [0, -0.23, 0.45], [0.2, -0.17, 0.45]],
  [[0.11, 0, 1.2], [0, 0.08, 1.2], [-0.11, 0, 1.2], [0, -0.08, 1.2]]
]}
```

### Weapons and shields

`recipe="game-weapon"` builds stylized fantasy gear with its origin at the grip, ready for a [hand socket](character-recipes.md):

```json
{"kind": "sword", "name": "Runeblade", "style": "leaf", "guard": "swept", "pommel": "gem",
 "colors": {"gem": [0.1, 0.5, 1.0]}, "glow": 6}
```

`style` depends on `kind`, and shields take a `field` pattern and an `emblem`. Each part (`blade`, `trim`, `grip`, `wood`, `field`, `field2`, `gem`) has its own material: set `colors`, or name existing ones in `materials`. `detail="low"` lowers the triangle count.

### Beveled hard-surface prop

A recessed plate with a drilled hole, then beveled. Run four calls in order.

`recipe="extrude-profile"`:

```json
{"name": "Plate", "profile": [[-1, -0.6], [1, -0.6], [1, 0.3], [0.7, 0.6], [-0.7, 0.6], [-1, 0.3]],
 "depth": 0.35, "inset": 0.15, "inset_depth": -0.12}
```

`recipe="sweep-profile"`, a cylinder that passes right through the plate:

```json
{"name": "Drill", "path": [[0, 0, -0.5], [0, 0, 1]], "interpolation": "linear",
 "samples_per_segment": 1, "radii": [0.2], "sides": 24}
```

`recipe="boolean-mesh"`:

```json
{"target": "Plate", "cutter": "Drill", "mode": "apply"}
```

`recipe="bevel-edges"`:

```json
{"object": "Plate", "width": 0.02, "segments": 2}
```
