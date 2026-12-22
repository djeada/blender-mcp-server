# UV, baking and material recipes

Recipes that turn a mesh into a textured, game-ready asset: inspect and unwrap UVs, bake maps, and build layered procedural materials with intentional masks. They are part of the [recipe catalog](recipes.md). For typed Principled properties, PBR texture sets and shader graphs, use the material tools and the [texturing guides](knowledge.md).

| Recipe | Does | Changes |
|---|---|---|
| `uv-inspect` | Missing maps, coverage, islands, overlaps, flips, distortion, texel density | Nothing |
| `uv-unwrap` | Smart project, seams (existing or from sharp edges) or cube projection, then pack | One UV map; seams with `seams="sharp"` |
| `bake-maps` | Normal, AO, base color and roughness, high to low or onto itself, with Cycles | PNG files only |
| `texture-atlas` | One shared atlas and material for several objects, on copies | New copies, collection, material; PNG and JSON files |
| `layered-material` | Seeded procedural material from a base and masked layers | New material |
| `mesh-curvature-mask` | Convexity and concavity as a color attribute | One attribute |
| `paint-mask` | Stroke-painted mask in an attribute or a UV-space image | One attribute or image, optional PNG |

## UV inspection

`uv-inspect` is read-only and bounded. It finds islands by UV-connected faces, then samples texel centres on a grid (`resolution`, default 256) to measure coverage and overlap in the 0-1 tile. Above `max_faces` (default 50,000) the grid checks are skipped and listed in `not_checked`.

- **Overlap policy.** Two islands with matching face counts that overlap almost completely are *stacked*: the usual result of mirrored or repeated parts that share texture space on purpose. With `overlap_policy="report"` (default) they are an `info` finding and other overlaps a `warning`. `error` makes any overlap an error, and `ignore` skips the check.
- **Faces.** Zero-area UV faces are errors. Faces mirrored against the rest of their island, a sign of folded UVs, are warnings. A whole island that is mirrored is fine and not counted. Faces outside 0-1 are warnings: correct for tiling textures and UDIMs, wrong for a single texture.
- **Distortion.** Each face's share of UV area divided by its share of surface area; 1 is even. The result gives the 5th, 50th and 95th percentiles and warns about faces under half or over twice their share.
- **Texel density.** Pixels per meter for `texture_size`, from world-space area, so object scale counts: the mean, and the lowest and highest island.

## Unwrapping

`uv-unwrap` calls Blender's UV operators in Edit Mode, then restores the mode, the active object, the object selection and the mesh's element selection, also on failure. `smart_project` needs no seams. `unwrap` uses marked seams; `seams="sharp"` first marks edges sharper than `seam_angle`, and those seams stay for later unwraps. `cube` is a box projection. `pack` (default on) packs islands into the 0-1 tile with `margin`. A new map is created when `uv_map` names one that does not exist; a failed unwrap removes it again.

## Baking

`bake-maps` bakes with Cycles on the CPU into images of `resolution` (64 to 4096), and saves `<low>_<map>.png` in `output_dir`. The folder must be inside the configured output roots: the recipe checks it through the add-on's output-path policy before baking, like render and export tools.

| Map | Bake type | Saved as | Use as |
|---|---|---|---|
| `normal` | Normal, tangent or object space | 8 or 16-bit PNG, raw values | Non-Color; OpenGL (Y+) convention |
| `ao` | Ambient occlusion | Raw values | Non-Color |
| `base_color` | Diffuse color only | sRGB | Color |
| `roughness` | Roughness | Raw values | Non-Color |

- **Source and target.** `high` lists source meshes; rays start `cage_extrusion` outside the low mesh and travel at most `max_ray_distance` (0 is unlimited). With `high` empty, the low mesh bakes onto itself: AO, or base color and roughness of its own procedural material.
- **Padding.** `margin` pixels past island edges stop seams from showing at lower mip levels.
- **Normal maps.** Tangent space follows MikkTSpace, as Blender, Unity, Unreal and Godot compute it, provided the engine uses the same UV map and imports with the same tangents. Flip green for DirectX conventions (Unreal).
- **Metallic** has no bake pass. Set it in the engine, or route it to emission and bake that yourself.
- **State.** The render engine, samples and device, the bake settings, the selection and active object, the active UV map and the low mesh's materials are restored afterwards, also on failure. A temporary image node, and a temporary material when the low mesh has none, exist only while baking. Images are removed from the file after saving.
- **Time.** A 2048 px AO bake can take minutes on a CPU. Run it with `blender_recipe_run(..., background=true)` and poll `blender_job_status`. Bridge jobs still use Blender's main thread; `transport="headless"` bakes in a separate process.

Blender 3.6 to 5.x bake with the same settings. EEVEE cannot bake.

## One atlas for several objects

`texture-atlas` gives a family of props one material: it packs all their UV islands into one square, bakes their materials into it and puts the result on copies.

```json
{"objects": ["Crate", "Barrel", "Post"], "output_dir": "/project/atlas", "name": "Props", "resolution": 2048,
 "maps": ["base_color", "normal", "ao", "roughness", "metallic"], "packing": "orm"}
```

- **Originals stay.** Copies named `<object>_Atlas` stand at the same place in a collection named after the atlas, with modifiers applied and Armature kept. Hide one set. The originals keep their materials, so a pinned [pipeline](pipelines.md) material stays bound to them.
- **Layout.** Every island gets the same pixels per meter, measured in world space, and `padding` pixels to its neighbours. Placement follows a fixed rule: the same meshes give the same `layout_hash`. `texel_density` asks for a density and is refused, with the highest that fits, when there is no room. Mirrored, stacked and folded parts are separated; an island that still overlaps itself, such as a flat projection of a spiral, is refused (`unwrap="smart"` makes a new unwrap).
- **Maps.** Base color, roughness and metallic are read from the shader's inputs, not from its light, so a metal keeps its color. Principled, Diffuse, Glossy and Emission shaders and mixes of them work; others are refused. AO is each object's own. Transparency and emission are not baked. `packing="orm"` puts AO, roughness and metallic in red, green and blue, the order glTF and Unreal use.
- **Checks.** Overlapping texels, the number of mip levels before two islands share a texel (`mip_levels` sets how many you need; texture filtering can bleed one level earlier), and texture memory against `budget_mb`, counted uncompressed with mips. `before` and `after` compare materials and draws, one draw per object and material: a count, not a frame rate.
- **Provenance.** `<name>.atlas.json` (format `blender-mcp-texture-atlas/1`) lists every island's rectangle and where it was in the source UV map, each source material with its number, faces and pinned resource, and the files' sha256. Faces of the copies keep the material's number in the attribute `mcp_source_material`.

It bakes low-poly surfaces and their own materials. For detail from a sculpt, bake each object with `bake-maps` first and use the result as its material.

## Layered materials

`layered-material` builds one Principled BSDF from a base and up to eight layers, each applied over the result so far where its mask is.

- **Base.** `color` with an optional `color_variation` mixed by seeded noise of `variation_size`, `roughness` and its variation, `metallic`, `bump_strength` and `bump_size`, `subsurface`, and `grain`: noise stretched along `x`, `y` or `z` for wood grain, fibres or brushed metal.
- **Layers** set any of `color`, `roughness`, `metallic` and `height` (raise or sink the bump) through a mask:

| Mask | Reads | Engines |
|---|---|---|
| `noise` | Seeded noise with `size`, `threshold`, `softness` | All |
| `edges`, `cavity` | Red or green of the `curvature` attribute from `mesh-curvature-mask` | All |
| `ao` | Ambient occlusion node | Cycles and EEVEE |
| `facing` | Normal against a world direction: dust on top, moss, drips | All |
| `gradient` | Object-space height or axis range: dirt near the ground | All |
| `sphere` | Distance from an object-space point: a localized scar or marking | All |
| `attribute` | Any vertex attribute, such as one from `paint-mask` | All |
| `image` | An image already in the file, by UV map | All |

Any mask takes `invert` and `breakup` (noise that breaks up its edge, with `amount` and `size`).

- **Presets.** `skin`, `leather`, `weathered_metal`, `painted_metal`, `wood`, `stone` and `fabric` fill the base and layers; values you give override them, and `layers` replaces the preset's layers. A base `color` given without a `color_variation` recolors the preset's variation with it, so `fabric` in blue has blue shading, not the preset's red. `skin` colours the lips where the mesh has a `lips` attribute, which the anatomical `humanoid-base-mesh` writes.
- **Style.** `realistic`, or `stylized`: masks and variation fall into three flat bands and the bump is halved, for hand-painted looks.
- **Scale and seeds.** With `mapping="object"` sizes are in object units, meters for unscaled objects, so a material keeps its scale across meshes. `seed` offsets every pattern: the same seed gives the same material, and different seeds keep copies from looking identical.

![Layered materials: painted metal with chipped edges, leather, weathered metal, wood grain, skin with a painted scar, stylized stone with moss on top](images/layered-materials.png)

Before and after on the same brief: a [flat-colored cylinder](../benchmarks/assets/renders/barrel-baseline-three_quarter.png) and a [lofted barrel with wood and iron layers](../benchmarks/assets/renders/barrel-enhanced-three_quarter.png), from the [asset benchmark](benchmarks.md#asset-and-lighting-quality).

Game engines do not run Blender's nodes. Bake `base_color`, `roughness` and `normal` with `bake-maps` before export, after unwrapping. Edge and cavity masks follow the mesh's vertices, so they are coarse on low-poly meshes. Bake them from a denser version, or subdivide before computing curvature.

## Masks you paint

`mesh-curvature-mask` stores convexity in red, concavity in green and the signed value in blue, per vertex. Detail is limited to the vertices: rerun it after editing the shape.

`paint-mask` draws polyline strokes with a radius, strength, hardness (1 is a hard edge) and mode (`max`, `add` or `subtract`):

- **`target="attribute"`** paints a per-vertex value from object-space strokes. Without `facing`, every vertex within the radius is painted, through the mesh. `facing` restricts it to vertices facing that way, an approximation of projecting from one side, without an occlusion test.
- **`target="image"`** paints in UV space into a packed Non-Color image (`resolution` up to 4096) with straight alpha 1. Strokes stop at UV seams and land wherever the UVs put them. `save_path` also writes a PNG, checked against the output roots.

Blender's texture-paint operators need a viewport and brush state, so these recipes write data directly instead.

A localized scar on a figure:

```text
blender_recipe_run paint-mask {"target": "attribute", "object": "Orc", "name": "scar", "facing": [0, -1, 0],
  "strokes": [{"points": [[0.05, -0.1, 1.72], [0.02, -0.11, 1.62]], "radius": 0.012, "hardness": 0.4}]}
blender_recipe_run layered-material {"name": "OrcSkin", "preset": "skin", "assign_to": "Orc", "seed": 2,
  "layers": [{"name": "scar", "color": [0.55, 0.25, 0.25], "height": -0.6,
              "mask": {"type": "attribute", "name": "scar"}}]}
```
