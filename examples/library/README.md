# Reusable Script Library for Blender MCP

Pre-built Blender Python scripts for common tasks. Call them via
`blender_python_exec` with `script_path` pointing to the script and
structured `args`.

Eight of these scripts, the [mesh modeling scripts](../../docs/mesh-recipes.md) and the character, texturing,
sculpting and optimization scripts below are in the packaged [recipe catalog](../../docs/recipes.md), which runs them
by ID with validated arguments and works from an installed wheel.

Run a script by its approved path or use its recipe ID. A script can share a helper from
[`_shared/`](_shared/) by putting `# mcp:include _shared/name.py` on its first line.
The loader includes that file in the source checked by journals and pipelines. Keep the helper next
to the scripts when moving the library. Inline scripts are already assembled by the recipe catalog.

Blender provides `bpy`, `mathutils`, `args`, `mcp_create_mesh` and `mcp_output_path`. Rendering
scripts can also check pixel and frame limits with `mcp_check_render`, estimate memory with
`mcp_render_preflight`, sample `mcp_process_memory` and render with `mcp_render_image`.
For a standalone invocation of a script with a helper, see [the atlas example](../../docs/sprites.md#packing-sprite-atlas).

## Scripts

| Script | Description |
|---|---|
| `create_mesh.py` | Create a primitive mesh object through the data API without `bpy.ops` |
| `create_tree.py` | Create a seeded low-poly tree with bark and leaf material slots |
| `scatter_objects.py` | Scatter linked copies across a disk with seeded position, rotation, and scale |
| `create_emissive_material.py` | Create a Principled material with emission color and strength |
| `fluid_domain.py` | Create a Mantaflow fluid domain with configurable resolution and cache |
| `fluid_inflow.py` | Create or configure an inflow/flow source for fluid simulation |
| `effector.py` | Set up collision/effector objects for fluid or rigid body sims |
| `rigid_body.py` | Add rigid body physics to one or more objects |
| `frame_range.py` | Set scene frame range and optionally jump to a frame |
| `camera.py` | Create a camera, set it as active, and optionally set its transform |
| `keyframes.py` | Insert transform keyframes on objects at specified frames |
| `collections.py` | Create collections and move objects into them |
| `apply_transforms.py` | Apply location/rotation/scale transforms to objects |
| `save_blend.py` | Save the current .blend file to a specified path |
| `indexed_mesh.py` | Create a mesh from vertices and faces after checking its topology |
| `extrude_profile.py` | Extrude an outline, with taper and an inset or recessed top |
| `sweep_profile.py` | Sweep a section along a curve for horns, tusks, limbs and pipes |
| `loft_loops.py` | Resample, align and bridge 3D loops |
| `deform_region.py` | Deform a region with falloff and optional symmetry |
| `symmetrize_mesh.py` | Mirror one side of a mesh over the other |
| `bevel_edges.py` | Bevel sharp edges as a modifier or in the mesh |
| `boolean_mesh.py` | Cut, join or intersect two meshes with checks |
| `animation_check.py` | Check a clip for loop seams, foot sliding at a travel speed and root-motion drift |
| `humanoid_retarget.py` | Compare two skeletons and carry a clip from one onto the other, with rest pose and scale handled |
| `humanoid_sockets.py` | Add hand, head and back socket bones to a humanoid and attach equipment to them |
| `animation_clips.py` | List, set, play, export and import named animation clips with range, loop, rate, root-motion bone and events |
| `sprite_render.py` | Render a character or prop into transparent frames from 1, 4 or 8 directions with a fixed scale and ground anchor |
| `sprite_atlas.py` | Pack sprite frames into a pixel-art atlas with a shared palette, dithering, outline, trim and JSON metadata |
| `icon_render.py` | Render items into inventory icons and characters into portraits, in several sizes with one palette |
| `vfx_flipbook.py` | Render an animated effect, or a built-in explosion, fire, magic or smoke, into a flipbook atlas |
| `review_sheet.py` | Contact sheets from fixed views in four modes, with measured findings |
| `asset_summary.py` | Describe a scene as comparable data with a hash of each part |
| `style_measure.py` | Measure proportions, bevels, materials, palette and texel density of assets |
| `semantic_regions.py` | Name the parts of an asset, find them by label and edit one without touching the others |
| `node_generator.py` | Run a Geometry Nodes group with checked parameters, or build a modular house |
| `gameplay_motion.py` | Measure a clip's reach, travel, sliding and clipping, author typed events and check it against requirements |
| `game_weapon.py` | Fantasy swords, axes, maces, spears, staffs and shields as closed, UV-mapped meshes with the origin at the grip |
| `modular_kit.py` | Modular dungeon or village pieces on a grid |
| `tileset_render.py` | Render modular pieces into a tileset with neighbour rules |
| `level_layout.py` | Seeded dungeon or village layouts from a modular kit, with checks |
| `voxel_remesh.py` | Voxel remesh a closed mesh within a face budget |
| `surface_displace.py` | Seeded, masked noise displacement and smoothing |
| `shrinkwrap_fit.py` | Fit a template mesh onto a dense surface |
| `sculpt_stroke.py` | Brush along a 3D path: draw, inflate, crease, grab, flatten or smooth |
| `sculpt_layer.py` | Preview, merge, commit or discard sculpt layers |
| `sculpt_analyze.py` | Curvature, thickness, connectivity and probes for planning strokes |
| `sculpt_refine.py` | Local subdivision within a budget, or a dense working copy |
| `humanoid_base.py` | Closed, symmetric humanoid base mesh with landmarks and region groups |
| `humanoid_proportions.py` | Scale, move or inflate humanoid regions, mirrored |
| `humanoid_joints.py` | Place humanoid joints at given positions |
| `humanoid_rig.py` | Armature and deterministic weights from humanoid landmarks |
| `rig_inspect.py` | Check an armature binding and its weights |
| `rig_pose_test.py` | Measure deformation in test poses |
| `armor_piece.py` | Helmets, cuirasses, pauldrons, bracers, greaves and belts fitted to a figure |
| `uv_inspect.py` | UV coverage, overlaps, flips, distortion and texel density |
| `uv_unwrap.py` | Unwrap and pack UVs, restoring selection and mode |
| `bake_maps.py` | Bake normal, AO, base color and roughness maps with Cycles |
| `layered_material.py` | Layered procedural materials with masks and presets |
| `curvature_mask.py` | Convexity and concavity as a color attribute |
| `paint_mask.py` | Paint mask strokes into an attribute or a UV image |
| `generate_lods.py` | Decimated LOD copies with deviation |
| `game_readiness.py` | Check objects against game asset profiles |
| `terrain.py` | Seeded island, coast, hills or mountain grid with elevation, slope and shore-distance attributes |
| `terrain_material.py` | Sand, soil, grass and rock blended by slope, elevation and shore distance |
| `scatter_on_surface.py` | Raycast placement of weighted species with slope, water, mask, exclusion and spacing rules |
| `ocean_surface.py` | Ocean modifier water to the horizon with depth, shore distance, foam and beach masks |
| `vegetation.py` | Palm, bush, fern and grass variants at three levels of detail |
| `rock_variants.py` | Boulder, angular and layered rock variants with flat footing |
| `facade_detail.py` | Balconies, doors, signs, roof equipment, back and side walls and window interiors for buildings |
| `place_decals.py` | Cracks, patches, stains, puddles, manholes, drains and curb wear aligned to the surface |
| `street_furniture.py` | Bollards, benches, hydrants, bins and sign posts without collisions, and anchors for imported models |
| `sky_weather.py` | Physical sky, one matching sun lamp and exposure from a weather preset |
| `cloud_layer.py` | Seeded cloud cover as a bounded volume or an alpha sheet |
| `sky_bake.py` | Renders the sky and named cloud objects once to an equirectangular picture and shows it to camera rays, so animation frames skip the clouds |
| `camera_flight.py` | Camera along timed waypoints with smoothing, quaternion keys, speed and turn tables, clearance and a contact-sheet preview |
| `render_frames.py` | Frame ranges that skip what exists, write atomically, report seconds and memory, and stop on cancel or high memory |

## Usage

```json
{
  "command": "python.execute",
  "params": {
    "script_path": "/path/to/examples/library/rigid_body.py",
    "args": {
      "objects": ["Building_01", "Debris_01"],
      "rb_type": "ACTIVE",
      "mass": 500.0
    }
  }
}
```

Each script documents its accepted `args` and returned `__result__` in a
docstring at the top of the file.

For scripts executed through the live MCP bridge, prefer `create_mesh.py` or
the injected `mcp_create_mesh(...)` helper over `bpy.ops.mesh.primitive_*_add`.
That avoids Blender operator/view-layer update paths that can be unstable when
setting up Mantaflow objects.

For live Mantaflow work, also keep domain/flow modifiers hidden in the viewport
unless you specifically need them visible. Blender 4.0.x can crash during
view-layer updates when visible liquid modifiers are created or updated through
the bridge.

## End-to-End Example: Dam Break Setup

Call these scripts in sequence to set up a dam-break scene:

1. **frame_range.py** — set frame range to 1–250
2. **fluid_domain.py** — create the fluid domain
3. **fluid_inflow.py** — create the water source
4. **effector.py** — set ground plane and buildings as colliders
5. **rigid_body.py** — make debris objects active rigid bodies
6. **camera.py** — create and position the camera
7. **keyframes.py** — animate the camera
8. **collections.py** — organize into Fluid, Buildings, Camera collections
9. **save_blend.py** — save the project
