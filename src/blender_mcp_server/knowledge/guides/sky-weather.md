<!-- {"version": 1, "domain": "lighting", "title": "Physical sky, sun, clouds and weather",
"summary": "Set a believable outdoor sky with the sun counted once, matching exposure, a haze density and clouds that fit the shot.",
"tags": ["sky", "sun", "weather", "clouds", "cloud", "overcast", "golden-hour", "sunset", "daylight", "haze", "physical-sky", "nishita", "azimuth", "elevation", "exposure"],
"related": ["environment-lighting", "atmosphere", "lighting-exposure", "ocean-shoreline", "landscape-composition"]} -->
# Physical sky, sun, clouds and weather

## Use when
An outdoor shot needs a known time of day and weather: tropical midday, humid haze, golden hour or an overcast day. The sun's direction must agree with the shadows and with the water and terrain below it.

## Avoid when
The brief fixes an HDRI, or the scene is an interior, a product or a night scene. Use `blender_world_set` with an environment image or a studio rig for those. Do not use it for forecasts or real meteorology: the sky model is an artistic approximation.

## Tradeoffs
- `sky-weather` builds the sky, one sun and the exposure from a preset. The sun is counted once: `lamp` turns the sky's disc off and adds a sun light aimed at the same azimuth and elevation with the same size and a matching strength and colour (works in Cycles and EEVEE). `sky` keeps the disc and adds no light (exact in Cycles only). Never both.
- The compass is fixed: azimuth 0 is +Y and 90 is +X. The shadow of a pole falls to the opposite side of the sun. Aim the sun to suit the camera: from the side or behind for contrast, into the lens for a rim.
- Blender 3.6 to 4.5 has the Nishita sky and a dust control. Blender 5 has a multiple-scattering sky and an aerosol control. The result's `capabilities` names what this build offers, and `unsupported` lists any control it lacks.
- `overcast` is a smooth dome, brighter overhead, with no sun and soft shadows. It has no visible clouds: add `cloud-layer`.
- `cloud-layer` mode `volume` is lit and shadowed physically in Cycles and costs render time: it needs volume bounces (the recipe raises them to 3) and gets slow when thick. Mode `sheet` is one alpha plane, cheap and works in EEVEE, and suits distant sky. A cloud volume stays inside its box, so it never absorbs light elsewhere.
- A world volume absorbs light across the whole scene. Use the `fog` density `sky-weather` returns with the bounded `fog-volume` recipe instead.
- The preset exposure assumes a physical sky and the scene's current view transform. Review a small render and change `exposure` rather than the sun strength.

## Pattern
Pick the preset that matches the brief, then override only what the camera needs: `azimuth` and `elevation`. Read `orientation.direction` and `sun`, then render a small test. For haze run `fog-volume` with the returned `fog.density`. For clouds run `cloud-layer` above the tallest object and set the camera clip end high enough to reach them.

This example keeps a sun above the horizon and finds where a vertical pole's shadow ends.

```python
import math

elevation = args.get("elevation", 35.0)
height = args.get("height", 8.0)
shadow = height / math.tan(math.radians(elevation))
__result__ = {"shadow_length": round(shadow, 2), "long_shadow": shadow > 2 * height}
```

## Pitfalls
- A sun lamp and the sky disc both on: highlights double and shadows get a second edge. Use one source.
- Compass confusion. Check the first small render: the shadow must point away from where the sun is meant to be.
- Raising `sun_intensity` to fix a dark render. Raise `exposure` instead, or the sky and sun fall out of balance.
- A cloud volume that is thick, near the camera and rendered at full quality. Test small, or switch to `sheet`.
- Clouds below the horizon line of a tall island, or a camera clip end that cuts them off.
- Editing the world by hand after the recipe, then running it again with a different sun. The recipe takes its own nodes back; give a custom world `new_world`.

## Checks
Shadows point away from the intended sun direction. One sun source exists. Exposure keeps mid greys and the ground away from black and clipped white. Haze is bounded and the foreground stays clear. Clouds sit above the scene and inside the camera's clip range. A small render in the delivery engine looks right.
