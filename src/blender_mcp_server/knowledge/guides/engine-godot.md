<!-- {"version": 1, "domain": "delivery", "title": "Exporting assets to Godot",
"summary": "Why glTF suits Godot, plus collision name suffixes and material settings to check on import.",
"tags": ["godot", "export", "gltf", "glb", "collision", "colonly", "normal-map", "orm", "texture", "game"],
"related": ["game-optimization", "texture-pipeline"], "engines": ["godot"]} -->
# Exporting assets to Godot

## Use when
The asset will be imported into Godot 4.

## Avoid when
The target is another engine or an offline render.

## Tradeoffs
glTF (`.glb`) is the format to prefer: Godot imports it directly and shares its Y-up, right-handed, metre-based convention. Blender's glTF exporter converts from Z-up.

## Pattern
Godot's scene importer reads name suffixes. A mesh ending in `-colonly` becomes static collision with no visible mesh; `-convcolonly` makes a convex shape.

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


visible = box("GuideGodotCrate", 1.0)
collision = box("GuideGodotCrate-convcolonly", 1.02)
collision.display_type = "WIRE"
collision.hide_render = True
__result__ = [visible.name, collision.name]
```

## Pitfalls
- A suffix stops working when Blender adds `.001` after it for a duplicate name, so check the final object names.
- Godot reads OpenGL-style (+Y) normal maps, like Blender and glTF.
- glTF cannot carry most procedural shader nodes; bake them to image textures first.
- Transparent materials need an intended alpha mode; check it with `blender_material_diagnose(profile="gltf")`.

## Checks
`blender_mesh_inspect` on each mesh, then `blender_export_gltf`, which uses Blender's default exporter settings. Import one test asset and check size, facing direction, collision and materials before exporting the rest.
