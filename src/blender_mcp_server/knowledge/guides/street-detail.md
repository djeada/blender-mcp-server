<!-- {"version": 1, "domain": "scene", "title": "Street detail: facades, weathering decals and furniture",
"summary": "Add close-range detail to a generated street without z-fighting, floating props or flat, dry puddles.",
"tags": ["street", "city", "facade", "balcony", "decal", "decals", "crack", "puddle", "wet", "manhole", "drain", "bench", "bollard", "hydrant", "anchor", "furniture", "weathering", "z-fighting"],
"related": ["scene-building", "environment-art", "material-layering", "pbr-materials", "modular-modeling", "environment-review"]} -->
# Street detail: facades, weathering decals and furniture

## Use when
A generated street must hold up from the pavement, a few metres from a facade or a puddle. The `street-block` and `building` recipes already read well from the middle distance. Close shots need balconies, doors, signs, roof equipment, cracks, puddles and street furniture on top of them.

## Avoid when
The shot is a distant skyline, where more triangles show nothing. Or a hero building needs modelled, textured detail: import or model that one by hand and keep the recipes for the rest.

## Tradeoffs
- `facade-detail` adds one parented mesh per building, so it moves with the building and can be removed or rebuilt (`replace`) without touching the walls. Interiors are silhouettes in front of the lit windows, not furnished rooms. Raise `interior` only where the camera sees windows.
- `place-decals` costs two triangles per decal and shares one mesh and one material per kind. Cracks, patches and stains darken or lighten. Puddles and damp patches change roughness, so they reflect, and only show if something bright is there to reflect: lit windows, lamps or a sky.
- `street-furniture` places props by rule and keeps clear of lamps, the crosswalk and each other. Cars and people are anchors, empties that hold the footprint and facing for a model you import.
- Decals sit a few millimetres above the surface. In EEVEE at long range raise `offset`. Cycles needs no change.

## Pattern
Build the street and the building rows first, because the detail recipes read what they recorded (`mcp_street`, `mcp_building`). Then add detail in the order the camera needs it.

1. `facade-detail` on each row with one `style`, or `mixed` for a varied block. Read `skipped` and `triangles`.
2. `place-decals` on the street with the `daytime` or `wet-night` preset. Read `counts` against the request, `rejected` by reason, and `layers`.
3. `street-furniture` with the counts you want and `anchors` for each car and person. Move an imported model to the anchor's pose.

This example checks furniture footprints for the clearance the recipe keeps, using the same rectangle test.

```python
clearance = float(args.get("clearance", 0.3))
boxes = args.get("boxes", [[0, 0.6, 0, 0.5], [1.0, 1.4, 0, 0.5], [0.8, 1.2, 0.6, 1.0]])  # x0, x1, y0, y1
too_close = []
for i, a in enumerate(boxes):
    for j in range(i + 1, len(boxes)):
        b = boxes[j]
        gap = max(a[0] - b[1], b[0] - a[1], a[2] - b[3], b[2] - a[3])
        if gap < clearance:
            too_close.append([i, j, round(gap, 3)])
__result__ = {"footprints": len(boxes), "too_close": too_close}
```

## Pitfalls
- Running `place-decals` before the street has a wetness, so the road reads as dry paint. Set `wetness` on `street-block` first, then pick `wet-night`.
- Light decals on pale paving or dark ones on black asphalt, which vanish. Leave `tone` on `auto` unless you have a reason.
- Raising `offset` to hide a flicker so far that decals float in a close view. Keep it under about 2 cm.
- Placing furniture by hand and parking cars on sidewalks. Use the anchors, and keep imported scale in metres.
- Repeating one `seed` for every building row, which stamps the same balconies on each. Use a different seed per row.

## Checks
A close render shows balconies, doors and signs on each seen facade, with no detail standing in the street. Every decal lies on its surface with no floating corner, and overlapping decals do not flicker. Puddles reflect and stains do not. No prop stands on a lamp, the crosswalk or another prop. Rerunning with the same seeds gives the same `placement_hash`.
