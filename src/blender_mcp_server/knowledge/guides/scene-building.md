<!-- {"version": 2, "domain": "scene", "title": "Building a realistic scene",
"summary": "Set real scale and test the shot early, then build detail, surface, light and review the scene.",
"tags": ["scene", "city", "street", "cityscape", "urban", "environment", "realistic", "photorealistic", "cinematic", "night", "composition"],
"related": ["modular-modeling", "atmosphere", "environment-art", "landscape-composition", "environment-review"]} -->
# Building a realistic scene

## Use when
Several models, lights and a camera must work together in one picture: a street, a square, a yard, a room.

## Avoid when
One asset is the deliverable; use the modeling and surfacing workflows.

## Tradeoffs
- **Generated** (`street-block`, `building`, `place-instances`): fast, consistent, free; detail stops at mid distance.
- **Imported** (`blender_import_file`): cars, people, furniture and scans that carry realism up close. You supply the files and check their licenses.
- **HDRI and photo textures:** the largest step toward realism for little work (`blender_world_set`, `blender_material_set_texture_set`).
- **Detail where the camera is:** spend geometry in the foreground; far things need only silhouette and light.

## Pattern
Work at real size (a storey is about 3 m, an eye is 1.7 m) and repeat linked data, so a change reaches every copy.

```python
collection = bpy.data.collections.new("GuideBollards")
bpy.context.scene.collection.children.link(collection)
side, height = 0.08, 0.9
verts = [(sx * side, sy * side, z) for sx in (-1, 1) for sy in (-1, 1) for z in (0, height)]
faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
mesh = bpy.data.meshes.new("GuideBollard")
mesh.from_pydata(verts, [], faces)
for index in range(int(args.get("count", 5))):
    post = bpy.data.objects.new(f"GuideBollard_{index}", mesh)
    post.location = (0.0, index * 2.0, 0.0)
    collection.objects.link(post)
__result__ = {"collection": collection.name, "users": mesh.users}
```

Choose the shot and block out its main masses. Set the camera, then test sky, sun and exposure in a small render. Replace the proxies with full geometry, choose base colors and prepare UVs where maps need them. Refine materials before final lighting and atmosphere. Save the blockout, surface and review checkpoints with `blender_project_save`.

## Pitfalls
- Using an auto-framed capture to judge the shot. Use active-camera renders for composition and exposure.
- Every surface clean and new: vary roughness, add grime, wet patches and small objects.
- Equal brightness everywhere. Let a few pools of light lead the eye.
- Identical repeats in a row: vary width, height, rotation and gaps by seed.
- Imported models at the wrong scale: compare the returned bounds with real sizes.

## Checks
In a low-sample render, look for a clear subject and readable near, middle and far shapes. Confirm scale, contact, visible materials and the direction of light, then save the reviewed .blend and render at delivery settings.
