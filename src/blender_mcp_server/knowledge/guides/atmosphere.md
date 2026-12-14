<!-- {"version": 1, "domain": "lighting", "title": "Fog, haze and atmosphere",
"summary": "Add depth, halos and light shafts with a bounded volume, at a density that keeps the scene readable.",
"tags": ["fog", "foggy", "mist", "haze", "atmosphere", "volume", "volumetric", "smoke", "god-rays", "shafts", "weather", "depth", "night"],
"related": ["lighting-mood", "environment-lighting", "render-engines"]} -->
# Fog, haze and atmosphere

## Use when
Distance should separate layers, lamps should glow, or sun should cut shafts: night streets, mornings, forests, large interiors.

## Avoid when
Product and asset previews, and any shot where the fog would only hide unfinished work. Add it after lighting, not before.

## Tradeoffs
- **Bounded box (recommended):** `fog-volume` fills only where you need it; sun and sky still reach in.
- **World volume:** unbounded. In Cycles it absorbs sun and sky light completely, so the scene turns black.
- **Density per metre:** 0.003-0.008 thin haze, 0.015-0.025 city fog, 0.06 and up hides anything past 30 m.
- **Anisotropy:** positive (0.3-0.6) gives halos around lamps facing the camera; 0 is even.
- **Engines:** Cycles is accurate and noisy; EEVEE is fast but limited to `volumetric_end` metres.

## Pattern
A box whose density is a plain value. Build at real size, so density per metre means what it says.

```python
size = (20.0, 30.0, 8.0)
x, y, z = size[0] / 2, size[1] / 2, size[2]
verts = [(sx * x, sy * y, sz) for sx in (-1, 1) for sy in (-1, 1) for sz in (0, z)]
faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
mesh = bpy.data.meshes.new("GuideHaze")
mesh.from_pydata(verts, [], faces)
material = bpy.data.materials.new("GuideHaze")
material.use_nodes = True
tree = material.node_tree
tree.nodes.clear()
volume = tree.nodes.new("ShaderNodeVolumePrincipled")
volume.inputs["Density"].default_value = float(args.get("density", 0.01))
volume.inputs["Anisotropy"].default_value = 0.35
output = tree.nodes.new("ShaderNodeOutputMaterial")
tree.links.new(volume.outputs[0], output.inputs["Volume"])
mesh.materials.append(material)
box = bpy.data.objects.new("GuideHaze", mesh)
box.display_type = "WIRE"
bpy.context.scene.collection.objects.link(box)
__result__ = {"object": box.name}
```

Usually run `blender_recipe_run(recipe="fog-volume")` instead: it adds height falloff and patches. Tune afterwards with `blender_shader_graph_edit` on its material.

## Pitfalls
- A surface shader on the box: it renders as a solid block. Connect only Volume.
- Scaling the box object changes the apparent size, not the density.
- Too dense: lamps vanish and blacks turn grey. Halve the density before raising light power.
- Viewport captures do not show volumes faithfully; judge fog in a render.

## Checks
`blender_lighting_inspect` lists volumes under `atmosphere`. Render small with `blender_render_still` and compare with the box hidden: far objects should fade, near ones keep contrast.
