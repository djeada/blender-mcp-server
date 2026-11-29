<!-- {"version": 1, "domain": "delivery", "title": "Exporting assets to Unreal Engine",
"summary": "Units, collision names, normal map direction and texture packing to check when delivering to Unreal Engine.",
"tags": ["unreal", "ue5", "export", "fbx", "gltf", "collision", "ucx", "normal-map", "orm", "texture", "game"],
"related": ["game-optimization", "texture-pipeline"], "engines": ["unreal"]} -->
# Exporting assets to Unreal Engine

## Use when
The asset will be imported into Unreal Engine.

## Avoid when
The target is another engine or an offline render.

## Tradeoffs
FBX is the long-established route and supports named collision meshes. glTF also imports in Unreal Engine 5 and carries metallic-roughness materials with less manual wiring. Test the route the project already uses.

## Pattern
Name a static mesh `SM_Name` and give it a convex collision hull named `UCX_SM_Name_01`, which the FBX importer recognizes.

```python
import bmesh


def box(name, size):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=size)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


visible = box("SM_GuideUnrealCrate", 1.0)
hull = box("UCX_SM_GuideUnrealCrate_01", 1.02)
hull.display_type = "WIRE"
hull.hide_render = True
__result__ = [visible.name, hull.name]
```

## Pitfalls
- Unreal is Z-up and left-handed and works in centimetres, while Blender's default unit is a metre. Check the imported size against a known object.
- Unreal expects DirectX-style (-Y) normal maps, the green channel inverted from Blender's. Flip it once, on import or in the texture, and check whether the importer already did.
- A collision hull must be convex and closed. Split concave shapes into `_01`, `_02` and so on.
- A packed occlusion, roughness, metallic texture (R, G, B) suits a common Unreal material layout; turn sRGB off for it.

## Checks
`blender_mesh_inspect` on the mesh and on each hull, then `blender_export_fbx` or `blender_export_gltf`. These tools use Blender's default exporter settings. Import one test asset and check size, facing direction, collision and normal shading before exporting the rest.
