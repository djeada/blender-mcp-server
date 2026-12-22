# Named parts and parametric generators

Two recipes let you say what to change instead of which faces: `semantic-regions` names the parts of an asset and edits one at a time, and `node-generator` builds an asset from a Geometry Nodes group or the built-in house, with checked parameters.

## Named parts

`semantic-regions` binds a name such as `blade`, `roof` or `hand.R` to something in the scene. The records are saved on the objects, so they survive saving and reloading the file.

```text
blender_recipe_run semantic-regions {"operation": "define", "regions": [
  {"id": "sword", "binding": {"type": "object", "object": "Sword"}},
  {"id": "blade", "label": "Blade", "aliases": ["edge"], "parent": "sword",
   "binding": {"type": "faces", "object": "Sword"}, "select": {"box": [[-1, -1, 0.2], [1, 1, 2]]}}]}
blender_recipe_run semantic-regions {"operation": "resolve", "names": ["edge", "pommel"]}
blender_recipe_run semantic-regions {"operation": "assign_material", "region": "blade", "material": "Steel"}
blender_recipe_run semantic-regions {"operation": "transform", "region": "blade", "scale": [1, 1, 1.2]}
```

| Binding | Points to | Needs `remap` after a topology change |
|---|---|---|
| `object` | The whole object | No |
| `faces` | Faces marked in the mesh attribute `region:<id>`, chosen with `select` (indices, box, normal, material, vertex group; several combine) | Yes |
| `vertex_group` | Vertices with weight 0.5 or more | Yes |
| `material` | Faces with that material | No |
| `bone` | A bone, including a socket such as `socket_hand.R` | No |
| `landmark` | A `humanoid_landmarks` entry | No |

- **Resolving.** A name matches an ID, a label or an alias. Names nothing matches are in `unresolved`; names that match several regions are in `ambiguous` with every candidate, and none is picked for you.
- **Editing.** `transform` moves, scales (0.1 to 10) or insets one region of one mesh. A vertex shared with an unrelated region is held still and counted in `held_vertices`, so the neighbours keep their exact shape. Before it reports success, the recipe compares every vertex that should not have moved with its old position, and undoes the edit if one differs. Meshes with shape keys, or shared by several objects, are refused.
- **Topology changes.** A faces or vertex-group region keeps a fingerprint of the mesh. After a cut, a subdivision or a remesh its status is `stale`, and no edit on that object runs until `remap` has settled it. `remap` accepts a marking Blender carried through the change when its area and place are close to the old ones, lists it in `needs_confirmation` when they are not (`confirm` accepts it), and marks it invalid when the marking is gone. It never guesses new faces.
- **Moving regions between files.** `export` returns a `blender-mcp-regions/1` document, or writes it to `path`. `import` applies stored faces only to a mesh with the same fingerprint; otherwise the region arrives invalid, with the reason.

The fingerprint covers how vertices are joined, not where they are, so moving vertices by hand keeps regions valid. Swapping the mesh for another with identical connectivity is not noticed.

## Geometry Nodes generators

```text
blender_recipe_run node-generator {"operation": "inspect", "path": "/work/fence.blend", "group": "Fence"}
blender_recipe_run node-generator {"operation": "instantiate", "path": "/work/fence.blend", "group": "Fence", "name": "Fence A",
                                   "values": {"Socket_2": 4.5}, "seed": 7, "materials": {"Wood": "Oak"}}
```

- **`inspect`** lists each parameter's ID, name, type, range and default. IDs do not change when a parameter is renamed, so store those; `values` and `materials` accept either. Types the recipe cannot set (images, for example) are in `unsupported`, and keep the group's own default. Without `group` it lists the groups. Inspecting a file leaves nothing behind in the scene.
- **`instantiate`** builds one object in a collection of its own. A value of the wrong type or outside its range is refused, not clamped. `seed` goes to the group's one integer parameter named Seed. `apply` keeps a plain mesh. If anything is refused, or the group makes no geometry, nothing is left in the scene.
- **`digest`** is a hash of the evaluated geometry. The same group, values and seed give the same digest in the same Blender version. `nondeterministic` lists nodes that can change the result between runs, such as scene time, object info and simulation.
- **What is refused.** A group is not run if it, or a group inside it, has drivers, imports files, uses an image that is not packed, or is linked from another file. Scripts inside a `.blend` are not run.

## Modular house

```text
blender_recipe_run node-generator {"operation": "house", "name": "Inn", "floors": 3, "width": 11, "depth": 7, "roof": "hip",
                                   "windows": 5, "seed": 4,
                                   "materials": {"walls": "Plaster", "roof": "Clay", "trim": "Oak", "glass": "Pane", "door": "Green"}}
```

The result is one mesh in metres, standing on the ground with its front door facing -Y: real window openings with frames and sills, a door with steps and a tiled canopy, half-timbering, storey beams, individual roof tiles and a chimney, or a parapet for a flat roof. The materials for `walls`, `roof`, `trim` and `glass` are required and must exist; `door` uses `trim` if you leave it out. Shutters appear on the ground floor where they fit. `seed` varies the tiles, the door's place and the chimney.

It is an exterior: there is no floor or room inside, and UVs are box-projected at one unit per metre. A typical house has 3,000 to 12,000 faces, mostly roof tiles, so use [`generate-lods`](game-readiness.md) for distant ones. The house is built by the recipe's own code, not by a node group, so its parameters cannot be changed afterwards: run it again with `on_exists: "replace"`.
