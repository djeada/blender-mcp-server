# Character recipes

Recipes for humanoid characters: a procedural base mesh with landmarks, proportion edits, a rig with weights, deformation checks, eyes that look and blink, clothing, modular armor, and walk, run, jump, idle, attack, hit and death animation with sockets for equipment. They are part of the [recipe catalog](recipes.md) and add no tools. Species are presets and proportion data, not separate tools.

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
| `humanoid-motion` | Walk, run, jump, idle, attack, hit or death, with glances and blinks, events and license | Actions on the rig and its eyes |
| `animation-clips` | List, set, play, export and import named clips: range, loop, rate, root-motion bone, events, license | Action properties and markers; a clip file; or an action on a rig |
| `animation-check` | Measure a clip's loop seam, planted-foot sliding at a travel speed, and root drift | Nothing |
| `humanoid-retarget` | Compare two skeletons and retarget a clip from one onto the other | An action on the target; nothing for compare |
| `humanoid-sockets` | Hand, head and back socket bones, and equipment that follows them | Non-deforming bones on the rig; an object parented to a bone |
| `armor-piece` | Helmet, cuirass, pauldron, bracer, greave or belt fitted to the figure | New objects, parented to bones, or to an unrigged figure |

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

Weights are a soft minimum over each bone's distance divided by its thickness, limited to `max_influences` (default 4) and normalized. Limb thickness tapers between landmark radii so the two bones agree at each elbow, wrist, knee and ankle. The rig enables **Preserve Volume** to keep bends and twists from collapsing. Clothing copies that setting from the body when fitted. Armpits, the groin, the neck and thumbs usually need manual painting. `weights="none"` binds with empty groups to paint yourself.

`rig-inspect` is read-only. It reports a missing or misconfigured Armature modifier, deforming bones without groups, weighted groups that no bone uses (`region.*` and `mask.*` groups are skipped), unweighted vertices, vertices over the influence limit, weight sums away from 1, zero-length bones and a scaled armature object.

`rig-pose-test` poses the rig through `shoulders_raise`, `arms_forward`, `elbows_bend`, `wrists_twist`, `hips_flex`, `knees_bend`, `squat`, `spine_twist` and `head_turn`, and compares each with the rest pose: faces that lost over 75% of their area, edges stretched by over 60%, faces folded against their neighbours, and the closed volume ratio. IK and other constraints are muted while measuring. Without `keyframes` the pose is restored; with it, the poses become an action with the rest pose first and last.

![Test poses: rest, shoulders, elbows, wrists, hips, knees, squat, spine](images/humanoid-poses.png)

The thresholds flag likely problems. They do not judge the look, so render the poses too.

## Armor

`armor-piece` makes closed shells with thickness: `helmet`, `cuirass`, `pauldron`, `bracer`, `greave` and `belt`. With `fit_to`, it sizes and places them from the figure's landmarks and parents them to the matching bone (`head`, `upper_arm`, `forearm`, `shin`, `hips`) when the figure is rigged, so they follow poses rigidly. An unrigged figure becomes the piece's parent instead, so the piece follows moves but not poses; `attach=false` leaves it free. The object origin stays at the figure's origin, as modular game parts expect; `centers` reports where each piece sits. Without `fit_to` they are sized for a 1.8 m neutral figure. They are separate objects: tusks, horns, eyes and armor are intentional components, not part of the base mesh.

On an anatomical body, `belt`, `bracer` and `greave` wrap the measured surface instead of the joint radii. `span` sets where a bracer or greave starts and ends along its limb, `trim` adds a fur roll as `<name>_Trim`, and `buckle` adds `<name>_Buckle` to a belt. For a belt, `level` sets where its middle sits (0 at the pelvis, 1 at the spine landmark) and `width` multiplies the band's height. A `helmet` leaves the face open below the brow. A `cuirass` worn over clothing needs a `clearance` near 1. `helmet` and `pauldron` still follow the joint radii, so check them for muscle showing through.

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

`humanoid-motion` keys `walk`, `run`, `jump`, `idle`, `attack`, `hit` or `death` on a rig from `humanoid-rig`.

- **Gait.** Joint angles follow measured gait. The heel strikes with a nearly straight knee, the foot lies flat while the body passes over it, then the heel and the toes lift. Arms swing against the legs, the chest turns against the hips and the head stays level.
- **Ground.** The hips are placed so that the lower foot always touches the ground, which gives a step its rise and fall. With `travel=true` the root bone advances by exactly what the planted foot covers, so feet do not slide (the integration suite measures under a millimetre per frame). Without it the figure walks in place, and `distance` reports what one stride would cover.
- **Jump.** A crouch, an arm swing, flight for as long as gravity allows for the height, and a landing through the toes. `distance` sets how far it travels in the air.
- **Attack, hit and death.** An `attack` is an overhead slash with the right hand: wind-up, cut, follow-through, recovery, with the feet planted where they stand (the integration suite measures them within 12 mm) and the pelvis square, so the twist goes through the spine and chest. A `hit` is a flinch from a blow to the chest: the head and trunk recoil and recover, arms thrown forward. A `death` staggers, buckles and falls onto its back as one piece pivoting about the heels, bounces slightly and stays down; with a skinned mesh bound to the rig, every frame lifts the figure by exactly what its skin has sunk into the floor, so it lies on the ground whatever the body's depth, and without one it estimates. Attack and hit start and end in the same pose, so they chain into idle and into themselves; a death happens once (`cycles` must be 1) and does not loop. Gaze defaults to off for all three. These are starter motions: they read clearly in a sprite sheet or a quick prototype and do not replace hand animation or captured data.
- **Gaze.** With the eyes and lids of `face-parts`, the eyes glance at seeded moments, the head follows with part of the turn, and the lids blink at each glance and every few seconds. Without them only the head turns.
- **Loop.** Every frame is keyed. The last frame repeats the first pose, so frames `frame_start` to `frame_end - 1` loop.
- **Clip data.** Every motion comes with what a game needs, in the form [`animation-clips`](#clips) reads: the rate, the source (`humanoid-motion walk`), the license of this project (MIT), the loop flag, `root` as the root-motion bone when `travel` is on, and events as pose markers: `footstep` at each frame a foot comes down on the ground (a foot skimming the floor in mid-swing is not counted), `takeoff` and `land` for a jump, `impact` at an attack's fastest point and at a hit's blow, and `land` when a death first lies flat. The result lists them in `events`.
- `cycle_frames` sets the pace, `energy` the size of the swing, and `replace=true` replaces earlier animation. IK constraints would override the keys, so they are muted and named in `notes`.

The motion is generated, not captured: it has no personality, and it does not react to slopes, stairs or obstacles.

## Clips

`animation-clips` treats an action as a game clip: the frames it plays, whether it loops, the rate it was made for, which bone carries the root motion, and named events. The loop flag, the range and the events are the action's own (cyclic, manual range, markers); the rate, root-motion bone, source and license live in an `mcp_clip` property on the action. All of it is saved in the `.blend`.

```text
blender_recipe_run animation-clips {"operation": "list", "armature": "Hero_Rig"}
blender_recipe_run animation-clips {"operation": "set", "clip": "walk", "loop": true, "fps": 24, "root_motion": "root",
                                    "events": [{"frame": 7, "name": "footstep"}, {"frame": 19, "name": "footstep"}],
                                    "source": "humanoid-motion", "license": "CC0-1.0"}
blender_recipe_run animation-clips {"operation": "export", "clip": "walk", "armature": "Hero_Rig", "path": "/work/clips/walk.json"}
blender_recipe_run animation-clips {"operation": "import", "path": "/work/clips/walk.json", "armature": "Orc_Rig",
                                    "bone_map": {"thigh.L": "leg_upper.L"}, "clip": "orc_walk"}
blender_recipe_run animation-clips {"operation": "apply", "clip": "orc_walk", "armature": "Orc_Rig"}
```

- **A clip file** (`blender-mcp-clip/1`, JSON) holds every bone transform channel (`location`, the three rotation forms and `scale`) and the armature's own transform, with each key's frame, value, interpolation, handles and easing. An exported and imported clip plays the same pose on every frame; the integration suite compares sampled poses. Custom properties, shape keys and constraints are counted as `skipped`.
- **Import** checks the whole file and every bone first and creates nothing if it refuses. Bones the target rig lacks are listed in `missing_bones` and their channels left out; a `bone_map` renames bones on the way in. It switches a bone's rotation mode to the one the clip keys (and says which), and with an armature it plays the clip. `on_exists` is `error`, `rename` (Blender adds a suffix) or `replace`, which refuses a clip an object still plays.
- **Blender versions.** Blender 4.4 and later store actions in slots, layers and strips, 5.0 removed the older `action.fcurves`, and 3.6 has only the older layout. The recipe reads and writes either, so a clip exported on one imports on another, and `apply` picks the slot that matches the rig.
- A clip file is a retargeting input, not a retargeter: the bone names, rest pose and proportions of the target decide how it looks, and the recipe does not correct them.

### Checking a clip

`animation-check` plays a clip on its rig and measures what players notice, without changing anything (the rig's action and the scene frame are put back).

```text
blender_recipe_run animation-check {"armature": "Hero_Rig", "clip": "walk"}
blender_recipe_run animation-check {"armature": "Hero_Rig", "clip": "run", "travel_speed": 4.2, "slide_limit": 0.015}
blender_recipe_run animation-check {"armature": "Hero_Rig", "clip": "walk", "checks": ["seam", "feet", "root"], "root_motion": "root"}
```

- **Seam.** Each bone's own rotation and location on the last frame is compared with the first. A clip that repeats its first pose (as `humanoid-motion` does) reads as `repeat`. One that does not must close with a step no bigger than three of its own average steps (`wrap`); anything else is `open`, with the worst bone named. The root-motion bone's location is left out, since travelling is its job.
- **Feet.** Each foot bone is judged at three contact points on the sole: the heel, the ball (the bone's far end) and the toe tip (the end of its first child), placed on the plane of the lowest bone end in the rest pose. A point is planted while it is within `contact_height` of the lowest point reached, is not moving up or down faster than a tenth of the figure's height a second, and is not swinging forward on the figure (a foot skimming the floor on its way forward is not standing). A planted stretch must last 0.15 s, and its first and last frame are left out because the foot rolls there. Over each stance the point's movement over the ground is added to the figure's movement at `travel_speed` along its front, and the remainder is the slide. Without a `travel_speed`, the median speed at which planted points move back on the figure is used and returned as `suggested_travel_speed`: how fast the game should move this clip. For an in-place `humanoid-motion` walk it comes within 3% of the speed that recipe built the walk for. A clip that carries the figure with root motion is judged as it is (`in_place` is false), and the figure's own travel is taken out before stances are found, so a root that runs ahead of the feet shows up as sliding instead of hiding it.
- **Root.** The root-motion bone's net travel is split into forward, sideways and vertical parts; sideways drift and rise are warnings above 5% of the way travelled or the figure's height.
- Limits are fractions of the rig's height, so one setting works for a child and a giant. A status is `ok` or `warning`; the recipe measures, it does not judge whether the motion looks good (render it, and see [pose tests](#rig-and-weights)).

### Gameplay motion

`gameplay-motion` answers what a designer asks of a clip: how long is it, how far does the blade reach and when, does the figure travel, does the sword pass through the leg. It also writes the events a game reacts to.

```text
blender_recipe_run gameplay-motion {"armature": "Hero_Rig", "clip": "attack", "points": ["hand.R", "Sword"], "equipment": ["Sword"]}
blender_recipe_run gameplay-motion {"operation": "events", "armature": "Hero_Rig", "clip": "attack", "events": [
  {"type": "hit", "time": 0.5, "end_time": 0.6, "socket": "hand.R",
   "volume": {"shape": "capsule", "radius": 0.15, "size": [0.1, 0.1, 0.9], "offset": [0, 0, 0.5]}},
  {"type": "recovery", "time": 0.8}]}
blender_recipe_run gameplay-motion {"operation": "validate", "armature": "Hero_Rig", "clip": "attack", "points": ["Sword"],
  "requirements": {"duration": {"max": 1.3}, "reach": {"Sword": {"min": 1.0}},
                   "events": [{"type": "hit", "window": [0.4, 0.7], "reach": {"point": "Sword", "min": 0.9}}]},
  "path": "/work/attack.png"}
```

- **Conventions.** Times are seconds from the first frame and lengths are scene units. Forward is the figure's front (-Y unless `forward` says otherwise) and left its left, both on the first frame. The body's position is the root-motion bone, or the armature object without one. `reach.forward` is how far a point gets in front of the body, so a dash adds speed and not reach. `rate` sets the samples per second; the last frame is always sampled.
- **Events** are `hit`, `footstep`, `projectile_release`, `recovery` or `custom`, with an optional end, socket bone and hit volume (sphere, capsule or box, in metres in the socket's axes). A time is rounded to the nearest frame. They are the action's markers plus details in its `mcp_clip` property, and an exported [clip file](#clips) carries both. If you drag a marker, its socket and volume no longer apply to it: write the event again. The markers `humanoid-motion` makes, such as `impact`, read as `custom` until you type them.
- **Validation** returns one check per requirement with the expected and measured values, and for a failure up to 12 frames that show it. An event rule also fails if a matching event lies outside its `window`. `path` draws the clip as a strip of pictures, with a red bar near failures and a yellow one near events.
- **Approximations.** The body tested against `equipment` is one capsule per bone, with the median radius of the vertices that bone leads; the bone that holds the item and its neighbours are left out. Between samples nothing is seen, and clothes are not tested. Treat an intersection as a place to look, not as what your engine's collision will report. Foot sliding uses the rules of `animation-check` above, without its wrap-around stances.

## Sockets and equipment

`humanoid-sockets` adds attachment points to a rigged figure as bones, because a bone is the one kind of socket every export keeps: a game engine finds `socket_hand.R` in the skeleton and attaches whatever it likes.

```text
blender_recipe_run humanoid-sockets {"operation": "add", "armature": "Hero_Rig"}
blender_recipe_run humanoid-sockets {"operation": "equip", "armature": "Hero_Rig", "item": "Sword", "socket": "hand.R", "rotation": [0, 90, 0]}
blender_recipe_run humanoid-sockets {"operation": "list", "armature": "Hero_Rig"}
blender_recipe_run humanoid-sockets {"operation": "release", "armature": "Hero_Rig", "item": "Sword"}
```

| Socket bone | Parent | Where |
| --- | --- | --- |
| `socket_hand.L`, `socket_hand.R` | `hand.L`, `hand.R` | 40% of the way along the hand bone: the palm |
| `socket_head` | `head` | The middle of the head bone |
| `socket_back` | `chest` | On the figure's back at chest height: on the surface of the bound mesh (the outermost one, when a pack or cape is bound too), else a body depth of 5% of the figure's height behind the chest bone |

Sockets do not deform anything and have no vertex group, so adding them changes neither the mesh nor its weights. Every socket's axes are the rest pose's own (Z up, the figure facing -Y, X toward the figure's left), so an item modelled upright and facing -Y stands upright at the socket with no offset or rotation and turns with the bone from there. Aim a held item with `rotation` (degrees) and shift it with `offset` (metres), both in the socket's axes. An item keeps its own scale.

`equip` puts the item's origin at the socket, plus the offset, in the pose the rig has at that moment, and parents it to the socket bone, so it keeps that place relative to the socket in every pose and every frame after. This holds for any clip: the integration suite plays a walk and compares the item's world matrix with the socket's at seven frames, and exports to GLB, where the sword is a child node of `socket_hand.R`. An item that already has a parent is moved only with `replace`. `release` unparents the item where it stands. Rebuilding sockets with `on_exists: replace` is refused while one holds an item.

Body variants share a skeleton. Build the figures with `humanoid-base-mesh` presets and `height`, rig each with `humanoid-rig`, add sockets to each, and one clip from `animation-clips` drives them all: the bones have the same names and rest axes, so a clip exported from one imports on another unchanged. Each body's sockets land on its own hands, head and back. A clip does not scale for a body of another size: a walk made for a 1.8 m figure planted on a 1.5 m figure slides its feet, which `animation-check` shows.

## Retargeting

`humanoid-retarget` carries a clip from one armature to another. The humanoid skeleton the recipes share is the one `humanoid-rig` builds: `root`, `hips`, `spine`, `chest`, `neck`, `head`, and per side `shoulder`, `upper_arm`, `forearm`, `hand`, `thumb`, `thigh`, `shin`, `foot`, `toe` with `.L` and `.R`. Each rig's bones are recognised by the naming scheme they follow, and the same part of the body is paired with the same part: `humanoid-rig` names, Mixamo (`mixamorig:Hips`, `LeftUpLeg`, with or without the prefix), the Unreal mannequin (`pelvis`, `spine_01`, `upperarm_l`, `calf_l`, `ball_l`, UE4's three spine bones or UE5's five) and Rigify's human metarig (whose `spine` is the hips). Other bones with the same name correspond too, and `bone_map` ({source bone: target bone}) adds or overrides pairs for anything else; it always wins. `naming: "exact"` turns the recognition off and pairs identical names only. `compare` says which scheme it found on each rig and names any humanoid part the source lacks or the target has no partner for.

```text
blender_recipe_run humanoid-retarget {"source": "Hero_Rig", "target": "Imp_Rig"}
blender_recipe_run humanoid-retarget {"operation": "retarget", "source": "Hero_Rig", "target": "Imp_Rig", "clip": "Hero_Rig_Walk"}
blender_recipe_run humanoid-retarget {"operation": "retarget", "source": "Hero_Rig", "target": "Mixamo_Rig"}
blender_recipe_run humanoid-retarget {"operation": "retarget", "source": "Hero_Rig", "target": "Odd_Rig", "bone_map": {"hips": "pelvis_ctrl"}}
```

- **Compare** changes nothing. It reports, for every pair, how far the two bones' rest directions differ, how much they are twisted about their own axis, and the ratio of their lengths, whether the parents correspond, the ratio of the figures' sizes, and warnings: which bones have no partner, which parents do not match, and how many bones rest more than 10 degrees apart (a T-posed source and an A-posed target).
- **Rest pose and orientation.** A pose is judged in the armature's own space, so it means the same on both rigs whatever each bone's roll. With `rest: "match"` (the default) every target bone is first turned to point where the source's does at rest, and the clip's turn of each source bone from its rest orientation is added to that: a T-posed source's raised arm raises an A-posed target's arm just as far, and the target ends in the pose the clip says (the integration suite measures every bone's direction against the source's, frame by frame, to under a twentieth of a degree). With `rest: "keep"` the clip's turns are added to the target's own rest instead, which suits rigs that already share a rest pose and keeps the target's resting stance; where rests differ it misses by the rest difference.
- **Scale.** Rotations carry over as they are. Bones the clip moves in location (the hips and the root, usually) are placed where they are at the target's rest plus how far the source's moved, times `scale`, by default the target's hips height over the source's. A uniformly smaller body walks with a smaller bob and its feet planted (`animation-check` shows the speed that plants them is in the same ratio); `scale` overrides it. A body of other proportions gets the same motion in a stride its legs can make, which is not always one that plants the feet: run `animation-check` on the result.
- **Result.** A new action on the target (`name`, else the target's name and the clip's), keyed every frame on the bones that have a partner, with the clip's loop flag, rate, license, events and root-motion bone (under its name on the target), and a source that says where it came from. The target's own animation is replaced only with `replace`, its IK constraints are muted (they would override the keys) and named, and the source's action and the scene frame are put back. Bones without a partner keep their rest pose and follow their parents; keyed source bones with no partner are named in `notes`.

Scale, shear, constraints other than IK, and bones that change their parent between the rigs are not transferred. Where a scheme has more bones than `humanoid-rig` (Mixamo's `Spine1`, Rigify's `spine.002`, Unreal's middle spine bones), the extra ones stay at rest and follow their parents, and the part that carries the shoulders is the chest. How well the schemes are known: Rigify's metarig is checked against the one Blender generates (the suite pairs it, retargets a walk onto it and measures every paired bone); Mixamo and Unreal follow their published bone lists and are checked on armatures renamed to them, not on files downloaded from Mixamo or Epic; Rigify's *generated* rig (`DEF-` bones) is not recognised, and a skeleton from anywhere else needs a `bone_map`.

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
