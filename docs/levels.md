# Levels: kits, tilesets and layouts

Three recipes that work alone or as a chain:

| Recipe | Makes |
| --- | --- |
| `modular-kit` | A family of grid-snapped 3D pieces, dungeon stone or village timber, with sockets |
| `tileset-render` | A 2D autotile set from two materials or floor pieces, top-down or isometric |
| `level-layout` | A dungeon or village plan as JSON, built from a kit and checked for walkability |

## A kit

```json
{"name": "Kit", "style": "dungeon", "grid": 2, "seed": 1}
```

Every piece stands on the same grid, so a level is built by placing pieces at multiples of `grid`:

| Piece | Pivot |
| --- | --- |
| `floor`, `stairs`, `roof`, `foundation` | Centre of a cell. Stairs climb towards +Y; a roof's ridge is at +Y |
| `wall`, `door`, `window` | Middle of a cell edge, along X. The outside is -Y |
| `corner` | Grid point |
| `gable` | Grid point between two cells, at wall-top height |
| `pillar`, `torch`, `barrel`, `crate`, `well`, `lamp` | Their own foot; a torch hangs on a wall and stands out towards +Y |

Each piece carries its sockets as JSON in the object property `mcp_sockets`: `id`, `position`, `direction`, `label` and
`accepts`. Two sockets fit when each accepts the other's label and they face each other. The result's `validation`
says what was measured: size and pivot of each piece, the outline of every pair of pieces that can stand side by side,
and that all pieces share the kit's materials.

The roles in `materials` (`wall`, `trim`, `floor`, `wood`, `roof`, `metal`, `glow`, `glass`) take your own material names.
`on_exists: "replace"` rebuilds the kit in place: copies already placed in a level get the new meshes. If a piece's mesh
was edited by hand, it stops and names the piece unless you set `discard_edits`.

## A level

```json
{"operation": "generate", "type": "dungeon", "name": "Crypt", "seed": 3, "dungeon": {"rooms": 8, "loops": 0.3}}
{"operation": "build", "name": "Crypt"}
{"operation": "validate", "name": "Crypt", "agent": {"radius": 0.35, "height": 1.8, "step": 0.3}}
```

`generate` writes the plan to the text datablock `Crypt.layout`, and to `output_path` if you give one. Nothing is placed
until `build`. The same seed and arguments give the same plan.

A dungeon's rooms are always joined: a shortest tree of corridors first, then `loops` extra ones. The entrance is
in the first room and the exit in the room farthest from it, both behind stairs. Map `treasure` in `assets` to your own chest to replace the crate.

A village has a main road and a side road that meet at a plaza with a landmark (a well, or your own `landmark`), houses
that face the road, lamps, and plants by rule. Name a mesh in `terrain` and everything follows its height:

```json
{"operation": "generate", "type": "village", "name": "Hamlet", "kit": "Timber", "seed": 5, "terrain": "Hills",
 "biomes": [{"asset": "Oak", "count": 45, "max_slope": 25, "clearance": 2.5}]}
```

**What could not be met is listed.** `unsatisfied` names the rule, the reason and the numbers: 5 of 10 houses because the
ground was too steep, a biome's asset that does not exist, two of your own pieces that overlap.

### The layout format

`blender-mcp-layout/1` is one JSON object: `type`, `seed`, `grid`, `size`, `origin`, `kit`, `terrain`, `assets`, then
`zones`, `rooms`, `connections`, `roads`, `landmarks`, `biomes`, `entrances`, `groups` (houses), `placements` and
`unsatisfied`. A placement:

```json
{"id": "barrel-3-4", "asset": "barrel", "position": [7.1, 8.3, 0], "rotation_z": 12.5}
```

`asset` is a kit piece, a key of `assets`, or the name of an object or collection.

### Your own pieces

Pass `placements` to `generate`. They go in first, generated pieces keep clear of them, and they are `locked`, so later
runs keep them. Instead of a position, a piece can join another by its sockets:

```json
[{"id": "gate", "asset": "door", "position": [0, -30, 0]},
 {"asset": "wall", "attach": {"to": "gate", "socket": "right", "with": "left"}}]
```

To keep something you moved in Blender, give the object the custom property `mcp_locked` with the value 1. The next
`generate` and `build` read where it stands and leave it there. Moved objects without that property make `build` stop and
name them, unless you set `discard_edits`. Objects you added to the collection yourself are never touched.

### What validate checks

Rays sample the ground on a grid. A spot counts when the floor is level enough, there is room for the agent's height, and
the ground is good out to its radius. From the entrance (a village: the middle of the main road), steps no higher than
`step` spread out. Rooms and landmarks that are not reached, doorways narrower than the agent and overlapping footprints
are listed. `preview` draws it: green is reachable, orange can be stood on but not reached.

This is an approximation in Blender, **not a runtime navmesh**. It knows nothing about jumping, moving doors or your
engine's agent settings. Houses are not entered: their doors are closed, and the check covers the way up to them. Bake the
navigation mesh in the engine as well.

## A tileset

```json
{"base": {"material": "Dirt"}, "over": {"material": "Grass"}, "output_dir": "/tmp/tiles", "tile_px": 32, "colors": 32,
 "preview": {"path": "/tmp/tiles/map.png"}}
```

- `set: "blob47"` holds every combination of edges and corners. `edges16` holds edges only, so an inner corner looks
  filled; use it for paths and simple shapes.
- `projection: "isometric"` makes 2:1 diamonds. One step east on the map goes down-right, one step south down-left.
- `base` and `over` also take `{"object": "Kit_floor"}`: a floor piece exactly `tile_size` wide.
- `pieces` renders walls, pillars or props at the same pixels per unit. `anchor` is where the piece's origin falls in its
  region.

`<name>.json` (format `blender-mcp-tileset/1`) gives each tile's `cell`, `region`, `terrain` and `mask`. The mask adds
up the neighbours that hold the same terrain: N 1, NE 2, E 4, SE 8, S 16, SW 32, W 64, NW 128, with a corner counted
only when both sides next to it are there. In `edges16` it is N 1, E 2, S 4, W 8. Either way `mask_bits` has the values.

`checks.seams` compares every pair of tiles that can meet: `mismatch` is the part of the border where one tile shows
grass and the other dirt, `ratio` is the colour step across the border over the largest step just inside the tiles. A
ratio up to 1.6 passes. The same scene and arguments give the same bytes.

### Godot 4

This builds a `TileSet` with terrains, so the editor's terrain brush and `set_cells_terrain_connect` pick the tiles:

```gdscript
const SQUARE := {
    "N": TileSet.CELL_NEIGHBOR_TOP_SIDE, "NE": TileSet.CELL_NEIGHBOR_TOP_RIGHT_CORNER,
    "E": TileSet.CELL_NEIGHBOR_RIGHT_SIDE, "SE": TileSet.CELL_NEIGHBOR_BOTTOM_RIGHT_CORNER,
    "S": TileSet.CELL_NEIGHBOR_BOTTOM_SIDE, "SW": TileSet.CELL_NEIGHBOR_BOTTOM_LEFT_CORNER,
    "W": TileSet.CELL_NEIGHBOR_LEFT_SIDE, "NW": TileSet.CELL_NEIGHBOR_TOP_LEFT_CORNER,
}
const DIAMOND := {
    "N": TileSet.CELL_NEIGHBOR_TOP_RIGHT_SIDE, "NE": TileSet.CELL_NEIGHBOR_RIGHT_CORNER,
    "E": TileSet.CELL_NEIGHBOR_BOTTOM_RIGHT_SIDE, "SE": TileSet.CELL_NEIGHBOR_BOTTOM_CORNER,
    "S": TileSet.CELL_NEIGHBOR_BOTTOM_LEFT_SIDE, "SW": TileSet.CELL_NEIGHBOR_LEFT_CORNER,
    "W": TileSet.CELL_NEIGHBOR_TOP_LEFT_SIDE, "NW": TileSet.CELL_NEIGHBOR_TOP_CORNER,
}

func load_tileset(json_path: String, atlas: Texture2D) -> TileSet:
    var data: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(json_path))
    var size := Vector2i(data["tile"][0], data["tile"][1])
    var isometric: bool = data["projection"] == "isometric"
    var tiles := TileSet.new()
    tiles.tile_size = size
    if isometric:
        tiles.tile_shape = TileSet.TILE_SHAPE_ISOMETRIC
        tiles.tile_layout = TileSet.TILE_LAYOUT_DIAMOND_DOWN
    tiles.add_terrain_set()
    var corners: bool = data["set"] == "blob47"
    tiles.set_terrain_set_mode(0, TileSet.TERRAIN_MODE_MATCH_CORNERS_AND_SIDES if corners else TileSet.TERRAIN_MODE_MATCH_SIDES)
    var terrain_index := {}
    for terrain in data["terrains"]:
        terrain_index[terrain["id"]] = tiles.get_terrains_count(0)
        tiles.add_terrain(0)
        tiles.set_terrain_name(0, terrain_index[terrain["id"]], terrain["id"])
        tiles.set_terrain_color(0, terrain_index[terrain["id"]], Color.from_hsv(0.3 * terrain_index[terrain["id"]], 0.7, 0.8))
    var source := TileSetAtlasSource.new()
    source.texture = atlas
    source.texture_region_size = size
    source.margins = Vector2i.ONE * int(data["layout"]["margin"])
    source.separation = Vector2i.ONE * int(data["layout"]["separation"])
    tiles.add_source(source, 0)
    var bits := DIAMOND if isometric else SQUARE
    for tile in data["tiles"]:
        var cell := Vector2i(tile["cell"][0], tile["cell"][1])
        source.create_tile(cell)
        var info := source.get_tile_data(cell, 0)
        info.terrain_set = 0
        info.terrain = terrain_index[tile["terrain"]]
        for side in data["mask_bits"]:
            var same: bool = tile["mask"] == null or side in tile["neighbours"]
            info.set_terrain_peering_bit(bits[side], info.terrain if same else 0)
    return tiles

# layer: TileMapLayer
#   layer.tile_set = load_tileset("res://tiles.json", preload("res://tiles.png"))
#   layer.texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST
#   layer.set_cells_terrain_connect(ground_cells, 0, 0, false)  # the base first, everywhere; false keeps its rim
#   layer.set_cells_terrain_connect(grass_cells, 0, 1, false)   # then the terrain on it
```

## Pictures of a level

- Dungeon: look down at 45 to 55 degrees with a 32 mm lens, a nearly black world, a weak cool sun and exposure 1. The
  torches do the rest.
- Village: a low, warm sun (strength 3.5), a blue world at 0.9 and a camera 20 m up. Plant trees with `clearance` 2.5 or
  more so they do not hide the houses.
