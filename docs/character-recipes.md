# Character recipes

Recipes for humanoid characters: a procedural base mesh with landmarks, proportion edits, a rig with weights, deformation checks, eyes that look and blink, clothing, modular armor, and walk, run, jump and idle animation. They are part of the [recipe catalog](recipes.md) and add no tools. Species are presets and proportion data, not separate tools.

| Recipe | Does | Changes |
|---|---|---|
| `humanoid-base-mesh` | Closed, symmetric humanoid with UVs, landmarks and region groups; light or anatomical | New object |
| `humanoid-proportions` | Scale, move or inflate named regions, mirrored | Shape key, or vertices and landmarks |
| `humanoid-joints` | Place joints at given positions, for example to match a reference | Vertices and landmarks |
| `humanoid-rig` | Armature from the landmarks, distance weights, optional IK | New armature; groups, modifier and parent on the mesh |
| `rig-inspect` | Armature binding, bone and group references, weights | Nothing |
| `rig-pose-test` | Test poses with collapse, stretch, fold and volume measures | Nothing, or an action |
| `face-parts` | Eyes that turn, lids that blink, lashes and strand eyebrows | New objects and materials |
| `humanoid-clothing` | Shirt, trousers, shorts or shoes that bend with the body | New object and material; optional mask on the figure |
| `humanoid-hair` | Strand hair inside a natural hairline: crop, buzz cut or swept back | New Curves object and material |
| `humanoid-motion` | Walk, run, jump or idle, with glances and blinks | Actions on the rig and its eyes |
| `armor-piece` | Helmet, pauldron, bracer, greave or belt fitted to the figure | New objects, parented to bones, or to an unrigged figure |

The `asset-*` entries in `blender_recipe_search(category="asset")` are ready-made starting points built by these recipes; see [game readiness](game-readiness.md#asset-catalog).

![Presets: neutral, stylized, heroic, stocky, slender, brute](images/humanoid-presets.png)
![The same presets from three-quarter view](images/humanoid-presets-side.png)

## Base mesh

`humanoid-base-mesh` is original and procedural: a Skin modifier over a joint graph (pelvis, spine, chest, neck, head, and per side clavicle, shoulder, elbow, wrist, palm, thumb, hip, knee, ankle, heel, ball and toe), mirrored, subdivided, made exactly symmetric and applied. Nothing is downloaded or bundled, so there is no third-party license.

- **Units and axes.** Meters, Z up, facing -Y. +X is the figure's left, so `.L` names sit at positive X. The soles touch the object origin's XY plane and the mesh is mirror-symmetric across X = 0 (`symmetry_error` reports the largest mismatch).
- **Topology.** One closed, outward-facing quad mesh, with edge loops around each limb and joint: about 1,100 faces at `detail="low"`, 1,300 at `medium` and 5,000 at `high`, depending on the preset. Hands are mittens with a thumb. Ears and the brow ridge are pushed out of the head. There is no mouth, eye socket or separate finger, because skinned branches that close together intersect. Add them as separate parts or model them by hand.
- **UVs.** Smart UV Project, when the operator can run (it can in background Blender and through the bridge). Seams are automatic, not artist-placed.
- **Presets.** `neutral`, `stylized` (large head, short legs), `heroic`, `stocky` (dwarf-like), `slender` (elf-like, pointed ears) and `brute` (orc or troll: broad, long arms, wide jaw). `proportions` multiplies a preset's factors. The value you give is from 0.5 to 2, or 0 to 3 for `brow_depth` and `ear_size`, where 0 removes the feature. The product with the preset must also stay within 0.35 to 2.5 (0 to 3 for those two), so `brute`, with `brow_depth` 1.8, accepts at most 1.66. A refusal names the product and the values the preset accepts, and so are extremes that would make a non-closed surface.
- **Landmarks.** Joint centres plus `brow`, `chin`, `eye.L/R`, `ear.L/R` and `sole`, in object space, are stored on the object as `humanoid_landmarks`. Joint radii are stored as `humanoid_radii` and the factors as `humanoid_proportions`. The result lists the landmark names.
- **Regions.** Vertex groups named `region.<part>` with smooth weights: `head`, `jaw`, `brow`, `neck`, `chest`, `belly`, `hips`, and per side `shoulder`, `upper_arm`, `forearm`, `hand`, `thigh`, `shin`, `foot`, plus `<joint>_joint` falloffs around shoulders, elbows, wrists, hips, knees and ankles. Every listed region has weighted vertices: where neighbours cover a short part such as the neck, belly or hips, its region takes the surface closest to it and overlaps them. `humanoid-proportions` accepts these names with or without `region.`.

This is **blockout geometry**. It deforms and bakes, and it is a sound start for sculpting or retopology, but it is not production topology: there are no face loops for expressions, and the shoulder and hip junctions come from the Skin modifier, not from an artist's edge flow.

## Anatomical body

`body="anatomical"` builds the same joint graph as rounded volumes (muscle masses, collarbones, kneecaps, ankle bones, five fingers and toes, brow, nose with nostrils, lips and ears), joins them with a voxel remesh, smooths, mirrors and cuts definition lines. The head is remeshed on a grid 1.7 times finer than the body's, so the face holds lids and lips at every `detail`. Presets, proportions, landmarks and region groups work as for the blockout. `muscle` from 0 to 2 sets bulk and definition, and `ear_size` above 1 makes pointed ears.

- **Use it for** sculpting and renders. It has about 24,000 to 38,000 faces at `detail="low"`, 54,000 to 86,000 at `medium` and 107,000 to 168,000 at `high` for the presets as they are (slender is the lightest, brute the heaviest). Larger proportions, or a retry on a finer grid, add faces (a brute with big head, hands and feet reached 98,000 at `medium`).
- **Not for** game or animation topology: there are no edge loops. Retopologize or bake first. `sculpt-stroke` counts new self-intersections, but not ones the mesh already had, so also look at close-up renders (`blender_view_capture` with `focus`).
- **Order.** Edit proportions with `mode="apply"`, sculpt, commit the layers with `sculpt-layer`, then rig: `humanoid-rig` refuses shape keys.
- **Welding.** Surfaces that nearly touch can weld in the remesh. The recipe retries on shifted grids, and reports any remaining loops in `notes`. Very fat limbs, or very large hands with a narrow stance, can still weld.
- **Head.** The head is one egg, the hull of skull, brow, cheekbones, jaw corners and chin, so cheeks and forehead are clean planes; nose, lips and ears are added and the eye sockets and folds are cut in. The eyes sit at half its height, and the figure is about seven and a half heads tall.
- **Eyes.** The lids are open: an almond in which the surface of an eyeball shows, as on a statue. The `eye.L/R` landmarks are the eyeball centres, and `face-parts` puts real eyes there.
- **Lips.** A `lips` float attribute marks them; the `skin` preset of `layered-material` colours them from it.
- It has no teeth, mouth opening or nails.

Poses are `a_pose`, `t_pose` and `relaxed`, whose arms hang near the sides without touching the hips. The `stance` proportion sets how far apart knees and feet stand.

## Proportions

`humanoid-proportions` moves vertices by region weights. A region without a side suffix changes both sides, mirrored, and on a symmetric mesh the edit stays exactly symmetric; `upper_arm.L` changes one side. `warnings` reports a one-sided edit, an X translation of a centre region, and a mesh that was already asymmetric (`symmetry_error_before`). Each edit's `scale` works about the region's weighted centre. Topology, UVs and every vertex group are kept. In `apply` mode the stored landmarks move with their nearest vertices, so rig after applying. `shape_key` mode keeps the base shape and leaves the landmarks alone.

```json
{"object": "Orc", "mode": "apply",
 "edits": [{"region": "jaw", "scale": [1.3, 1.1, 1]}, {"region": "upper_arm", "inflate": 0.01},
           {"region": "hand", "scale": 1.2}]}
```

## Placing joints

`humanoid-joints` takes positions for joints and bends the mesh so they land there, for example to match a drawing. Positions are in object space; `humanoid-rig`'s bones run between the same names. A paired name such as `elbow` gives the left (+X) joint and mirrors it, and `elbow.R` sets one side. Joints you leave out move along with the joint before them, so place every joint you care about.

```text
blender_view_capture                {"object": "Orc", "views": ["front"], "reference": {"filepath": "//reference.png"}}
blender_recipe_run humanoid-joints  {"object": "Orc", "joints": {"shoulder": [0.24, 0, 1.46], "elbow": [0.44, 0, 1.2], "wrist": [0.52, -0.05, 0.93]}}
```

Bones turn and change length, while cross-sections keep their thickness; use `humanoid-proportions` for bulk. Run it before `humanoid-rig`, armor and shape keys.

## Rig and weights

<img src="showcase/hand.gif" alt="A bronze hand curling its fingers one after another" width="360">

`humanoid-rig` reads the landmarks and builds 23 deforming bones: `hips`, `spine`, `chest`, `neck`, `head`, and per side `shoulder`, `upper_arm`, `forearm`, `hand`, `thumb`, `thigh`, `shin`, `foot`, `toe`, under a non-deforming `root` at the soles. Bone Z axes point forward (-Y), or up for feet and toes, so mirrored bones rotate alike. The rest pose is the mesh's own A pose or T pose. With `ik=true`, arms and legs get IK targets (`hand_ik`, `foot_ik`) and poles. With `fingers=true`, anatomical bodies add two bones each for the index, middle, ring and pinky fingers (`index_01.L`, `index_02.L`, ...), 39 deforming bones in all, and the hand bone ends at the knuckles. For other meshes, use [`armature-rig`](scenes.md#rigs).

Weights are a soft minimum over each bone's distance divided by its thickness, limited to `max_influences` (default 4) and normalized. They are deterministic and valid, every vertex is weighted, and joints blend over a short span. They are not hand-quality weights. Armpits, the groin, the neck and the thumb usually need painting, and nothing prevents candy-wrapper twisting at the wrists. `weights="none"` binds with empty groups to paint yourself.

`rig-inspect` is read-only. It reports a missing or misconfigured Armature modifier, deforming bones without groups, weighted groups that no bone uses (`region.*` and `mask.*` groups are skipped), unweighted vertices, vertices over the influence limit, weight sums away from 1, zero-length bones and a scaled armature object.

`rig-pose-test` poses the rig through `shoulders_raise`, `arms_forward`, `elbows_bend`, `wrists_twist`, `hips_flex`, `knees_bend`, `squat`, `spine_twist` and `head_turn`, and compares each with the rest pose: faces that lost over 75% of their area, edges stretched by over 60%, faces folded against their neighbours, and the closed volume ratio. IK and other constraints are muted while measuring. Without `keyframes` the pose is restored; with it, the poses become an action with the rest pose first and last.

![Test poses: rest, shoulders, elbows, wrists, hips, knees, squat, spine](images/humanoid-poses.png)

The thresholds flag likely problems. They do not judge the look, so render the poses too.

## Armor

`armor-piece` makes closed shells with thickness: `helmet`, `pauldron`, `bracer`, `greave` and `belt`. With `fit_to`, it sizes and places them from the figure's landmarks and parents them to the matching bone (`head`, `upper_arm`, `forearm`, `shin`, `hips`) when the figure is rigged, so they follow poses rigidly. An unrigged figure becomes the piece's parent instead, so the piece follows moves but not poses; `attach=false` leaves it free. The object origin stays at the figure's origin, as modular game parts expect; `centers` reports where each piece sits. Without `fit_to` they are sized for a 1.8 m neutral figure. They are separate objects: tusks, horns, eyes and armor are intentional components, not part of the base mesh.

On an anatomical body, `belt`, `bracer` and `greave` wrap the measured surface instead of the joint radii. `span` sets where a bracer or greave starts and ends along its limb, `trim` adds a fur roll as `<name>_Trim`, and `buckle` adds `<name>_Buckle` to a belt. For a belt, `level` sets where its middle sits (0 at the pelvis, 1 at the spine landmark) and `width` multiplies the band's height. `helmet` and `pauldron` still follow the joint radii, so check them for muscle showing through.

## Face parts

`face-parts` adds `eyes`, `lids`, `lashes` and `brows` from the landmarks. Run it after shaping and after assigning the skin material, which the lids take. Parts follow the head bone when the figure is rigged.

- **Eyes** are two spheres, `<prefix>_Eye.L` and `.R`, behind the lid openings of an anatomical body. One material draws pupil, iris (with `iris_color`) and white around the axis the eye looks along, so turning the object turns the gaze. A body without lid openings gets eyes that sit on its surface.
- **Lids** are shells hidden under the upper lids, `<prefix>_Lid.L` and `.R`. Turned 60 degrees about X, a lid closes the eye.
- **Lashes** (`<prefix>_Lashes`, anatomical body only) are a dark line and short hairs along the upper lids. They frame the eye, which makes it read at a distance, and do not move with a blink.
- **Brows** are 700 fine flat strands per side laid on the brow ridge, combed up at the nose and out to the temple, in `brow_color`.

Eyes and lids rest with no rotation and turn about their own centre in the figure's axes: X looks down, Z looks to the figure's left. `humanoid-motion` keys both.

## Clothing

`humanoid-clothing` makes `tshirt`, `long_sleeve`, `trousers`, `shorts` or `shoes` for a rigged figure. A garment is the part of the body's surface that it covers, moved outward by `offset`, smoothed and given a thickness. It keeps the body's bone weights and gets the same armature, so it bends exactly as the body does and no cloth simulation is needed.

- Hems are straight: the vertices along a hem are moved onto it.
- `loose` lets a shirt hang from the chest (1) or follow the body (0).
- `hide_body` (the default) adds a `clothed` vertex group and one Mask modifier named `Clothing` to the figure, so skin cannot poke through in any pose. The body's mesh is not edited; removing the modifier shows the skin again. With the skin hidden, cloth spans the hollows between muscles instead of following them.
- Wear order is call order: make trousers before a shirt that hangs over them. Dress the figure in its rest pose, after proportion edits.
- Garments get a plain material in `color`. For woven cloth, assign a `layered-material` with `preset="fabric"` afterwards.

These are fitted garments, not simulated cloth: no folds, no swing in a skirt or coat.

## Hair

`humanoid-hair` grows strand hair on the scalp as a Curves object: 40,000 strands by default, which Cycles shades as hair and other engines as a matte surface.

- **Hairline.** Roots lie inside a hairline that dips at the middle of the forehead, recedes at the temples, runs down in front of the ear as a sideburn, over the ear and down to the nape. Strands thin out and shorten toward it, so it has no edge. Ears and face stay clear.
- **Lay.** Strands leave the scalp at an angle and turn into the direction the hair lies in: away from a whorl at the back of the crown, down the sides. They gather in irregular tufts.
- **Styles.** `crop` has short sides and a textured top, `buzz` a few millimetres all over, `swept` longer hair combed back. `length` scales a style, `color` and `seed` vary it.
- On a rigged figure the hair is parented to the head bone, so it follows every pose. It is not simulated: long, swinging hair is out of scope.
- Blender before 4 cannot fill a Curves object from a script. There the hair is a curve object of thin tubes, which renders the same way, and `notes` says so.

## Motion

`humanoid-motion` keys `walk`, `run`, `jump` or `idle` on a rig from `humanoid-rig`.

- **Gait.** Joint angles follow measured gait. The heel strikes with a nearly straight knee, the foot lies flat while the body passes over it, then the heel and the toes lift. Arms swing against the legs, the chest turns against the hips and the head stays level.
- **Ground.** The hips are placed so that the lower foot always touches the ground, which gives a step its rise and fall. With `travel=true` the root bone advances by exactly what the planted foot covers, so feet do not slide (the integration suite measures under a millimetre per frame). Without it the figure walks in place, and `distance` reports what one stride would cover.
- **Jump.** A crouch, an arm swing, flight for as long as gravity allows for the height, and a landing through the toes. `distance` sets how far it travels in the air.
- **Gaze.** With the eyes and lids of `face-parts`, the eyes glance at seeded moments, the head follows with part of the turn, and the lids blink at each glance and every few seconds. Without them only the head turns.
- **Loop.** Every frame is keyed. The last frame repeats the first pose, so frames `frame_start` to `frame_end - 1` loop.
- `cycle_frames` sets the pace, `energy` the size of the swing, and `replace=true` replaces earlier animation. IK constraints would override the keys, so they are muted and named in `notes`.

The motion is generated, not captured: it has no personality, and it does not react to slopes, stairs or obstacles.

## Export

Export the armature and its mesh together with `blender_export_gltf` or `blender_export_fbx`. The integration suite exports a rigged humanoid to GLB, where the file has one skin with 23 joints plus the root, and the mesh carries `JOINTS_0` and `WEIGHTS_0`, and to FBX, which imports back with the armature and its vertex groups. Engines expect at most four influences per vertex, the default. Bone names use `.L` and `.R`; Unreal and Unity accept them, and the [engine guides](knowledge.md) cover axis and scale settings.

## A full example

```text
blender_recipe_run humanoid-base-mesh   {"name": "Orc", "preset": "brute"}
blender_recipe_run humanoid-proportions {"object": "Orc", "mode": "apply", "edits": [{"region": "jaw", "scale": 1.25}]}
blender_recipe_run humanoid-rig         {"object": "Orc", "ik": true}
blender_recipe_run rig-inspect          {"object": "Orc"}
blender_recipe_run rig-pose-test        {"armature": "Orc_Rig", "mesh": "Orc"}
blender_recipe_run armor-piece          {"piece": "pauldron", "fit_to": "Orc", "side": "both"}
blender_recipe_run face-parts           {"fit_to": "Orc", "parts": ["eyes", "lids", "lashes", "brows"]}
blender_recipe_run humanoid-clothing    {"fit_to": "Orc", "garment": "trousers"}
blender_recipe_run humanoid-hair        {"fit_to": "Orc", "style": "crop"}
blender_recipe_run humanoid-motion      {"armature": "Orc_Rig", "motion": "walk", "cycles": 2}
blender_view_capture                    {"object": "Orc_Rig", "views": ["front", "right"]}
```
