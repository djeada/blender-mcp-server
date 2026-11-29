<!-- {"version": 1, "domain": "delivery", "title": "Exporting assets to Unity",
"summary": "File format, axes, units, LOD names and texture packing to check when delivering to Unity.",
"tags": ["unity", "export", "fbx", "gltf", "lod", "pivot", "normal-map", "smoothness", "texture", "game"],
"related": ["game-optimization", "texture-pipeline"], "engines": ["unity"]} -->
# Exporting assets to Unity

## Use when
The asset will be imported into Unity.

## Avoid when
The target is another engine or an offline render.

## Tradeoffs
Unity imports FBX and OBJ itself. glTF needs an importer package such as glTFast, but keeps the metallic-roughness material setup closer to what Blender exports. Prefer FBX when the project expects it, especially for rigs.

## Pattern
Put the pivot where the object will be placed, apply scale, and name levels of detail `Name_LOD0`, `Name_LOD1` so that Unity's model importer can group them.

```python
import bmesh
from mathutils import Matrix

mesh = bpy.data.meshes.new("GuideUnityCrate_LOD0")
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=1.0)
bm.to_mesh(mesh)
bm.free()
mesh.transform(Matrix.Translation((0.0, 0.0, 0.5)))  # the origin sits on the floor
base = bpy.data.objects.new("GuideUnityCrate_LOD0", mesh)
bpy.context.scene.collection.objects.link(base)
lower = bpy.data.objects.new("GuideUnityCrate_LOD1", mesh.copy())
bpy.context.scene.collection.objects.link(lower)
__result__ = [base.name, lower.name, list(base.scale)]
```

In a real asset, give `LOD1` fewer triangles.

## Pitfalls
- Unity is Y-up and left-handed with one unit as one metre. After an FBX import, check the root's rotation and scale; unexpected 90 degree or 100x values come from export axis and unit settings.
- Unity reads OpenGL-style (+Y) normal maps, like Blender. Mark the texture as a normal map on import.
- Unity's Lit shaders read smoothness, which is 1 minus roughness, packed in an alpha channel. The packing differs between render pipelines, so check the project's before converting. A glTF ORM texture does not drop in.
- Color textures stay sRGB; turn sRGB off for data textures.

## Checks
`blender_mesh_inspect` on each level, then `blender_export_fbx` or `blender_export_gltf`. These tools use Blender's default exporter settings. Import one test asset and compare size, facing direction, pivot and materials in the engine before exporting the rest.
