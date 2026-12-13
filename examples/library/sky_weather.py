"""Set up a coherent physical sky, sun and exposure from a named weather preset.

Presets: clear-tropical-midday, hazy-humid, golden-hour and overcast. Each one fixes the sun's position, the air,
aerosol and ozone density, the sun's strength and a starting exposure, so the same preset gives the same look. Every
value can be overridden.

The sun is counted once. With sun "lamp" (the default) the sky's own sun disc is switched off and a SUN light supplies
the direct light, aimed at the same azimuth and elevation, with the same angular size, and with a strength and colour
that follow the disc it replaces. That works in Cycles and in EEVEE. With sun "sky" the disc stays and no lamp is made,
which is exact in Cycles only. With sun "none" there is only skylight. A lamp made by an earlier call is updated or
removed, never duplicated.

Args:
    name (str): Prefix of the sun light and of a new world. Default: Sky
    preset (str): clear-tropical-midday, hazy-humid, golden-hour or overcast. Default: clear-tropical-midday
    azimuth (float): Compass direction of the sun in degrees: 0 is +Y, 90 is +X, clockwise from above. Default: by preset
    elevation (float): Sun height above the horizon, 0.5 to 90 degrees. Default: by preset
    sun (str): lamp, sky or none. Overcast has no sun. Default: lamp
    sun_size (float): Angular diameter of the sun in degrees, 0.05 to 20. Default: 0.545
    sun_intensity (float): Multiplier of the sun's strength, 0 to 10. Default: by preset
    air, dust, ozone (float): Air, dust or aerosol, and ozone density, 0 to 10, as in the sky model. Default: by preset
    altitude (float): Viewer altitude in metres, 0 to 60000. Default: 0
    exposure (float): Scene exposure in stops. Default: by preset; with set_exposure false it is left alone
    set_exposure (bool): Change the scene's exposure. Default: true
    new_world (bool): Give the scene its own new world and keep the current one. Default: false
    on_exists (str): error: a world with nodes this recipe did not make is refused. update: change only this recipe's
        own sky node in place, so nodes and links someone added around it stay; a rerun with the same arguments changes
        nothing. replace: rebuild this recipe's own nodes (to switch between the physical sky and the overcast dome) and
        put back the links between them and anyone else's; a node that was fed by the old sky is left unwired. On a
        world this recipe has not built yet, both just build it. Default: error

Result:
    preset, sky_type, orientation (azimuth, elevation, direction), sun (mode, lamp, strength, color, angle),
    parameters (what was set and the node property each one used), unsupported (what this Blender lacks), exposure,
    fog (a real-world density to pass to fog-volume), capabilities, world, engine_notes and notes.

The physical sky is an approximation: its aerosol, air and ozone sliders do not model weather. The lamp's strength
and colour are fitted to the sky's own sun disc, measured by rendering both: within 1% for the presets, and within
about 7% for other settings down to a 3 degree sun, rougher below that. Blender 5 renames the sky models and the dust
control; the capabilities field says what this build offers. Overcast is a smooth dome, not clouds: add
cloud-layer for those. Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy

TAG = "mcp_world_role"  # the custom property world_set uses to recognise nodes it may rebuild
OWNER = "mcp_sky"  # marks a sun light made by this recipe
PRESETS = {
    "clear-tropical-midday": {
        "elevation": 68.0,
        "azimuth": 150.0,
        "air": 1.0,
        "dust": 0.4,
        "ozone": 1.0,
        "intensity": 1.0,
        "exposure": -6.0,
        "visibility": 40000.0,
    },
    "hazy-humid": {
        "elevation": 52.0,
        "azimuth": 150.0,
        "air": 1.1,
        "dust": 5.0,
        "ozone": 1.0,
        "intensity": 0.8,
        "exposure": -5.6,
        "visibility": 6000.0,
    },
    "golden-hour": {
        "elevation": 7.0,
        "azimuth": 250.0,
        "air": 1.0,
        "dust": 1.5,
        "ozone": 1.0,
        "intensity": 1.0,
        "exposure": -3.0,
        "visibility": 18000.0,
    },
    "overcast": {
        "elevation": 90.0,
        "azimuth": 0.0,
        "air": 1.0,
        "dust": 1.0,
        "ozone": 1.0,
        "intensity": 0.0,
        "exposure": -1.2,
        "visibility": 12000.0,
    },
}
# A sun lamp that matches the sky's own sun disc, measured by rendering both onto a white plane with the sky's
# defaults (air, dust and ozone 1), once per generation of the sky: the Nishita sky of Blender 3.6 to 4.5, and the
# multiple-scattering sky of Blender 5. A generation is named by its dust control. Per elevation:
# (degrees, the green channel's share of the strength at the zenith, colour relative to green).
CALIBRATION = {
    "dust_density": (
        127.0,  # W/m2 of a lamp that matches the disc at the zenith
        (
            (0.5, 0.0132, (4.426, 1.0, 0.0)),
            (1, 0.0294, (3.739, 1.0, 0.0)),
            (2, 0.0822, (2.872, 1.0, 0.002)),
            (3, 0.1505, (2.393, 1.0, 0.078)),
            (4, 0.2225, (2.103, 1.0, 0.149)),
            (5, 0.2916, (1.914, 1.0, 0.213)),
            (7, 0.4119, (1.687, 1.0, 0.319)),
            (10, 0.5472, (1.514, 1.0, 0.434)),
            (15, 0.6908, (1.382, 1.0, 0.555)),
            (20, 0.7779, (1.319, 1.0, 0.628)),
            (28, 0.8609, (1.268, 1.0, 0.698)),
            (35, 0.9048, (1.243, 1.0, 0.736)),
            (50, 0.9572, (1.216, 1.0, 0.78)),
            (70, 0.9871, (1.201, 1.0, 0.806)),
            (90, 1.0, (1.197, 1.0, 0.813)),
        ),
    ),
    "aerosol_density": (
        141.9,
        (
            (0.5, 0.0127, (5.352, 1.0, 0.02)),
            (1, 0.0261, (4.47, 1.0, 0.02)),
            (2, 0.0696, (3.232, 1.0, 0.02)),
            (3, 0.1264, (2.59, 1.0, 0.084)),
            (4, 0.1883, (2.218, 1.0, 0.157)),
            (5, 0.2501, (1.982, 1.0, 0.222)),
            (7, 0.3635, (1.708, 1.0, 0.33)),
            (10, 0.4993, (1.507, 1.0, 0.444)),
            (15, 0.6518, (1.358, 1.0, 0.561)),
            (20, 0.7477, (1.288, 1.0, 0.631)),
            (28, 0.8413, (1.231, 1.0, 0.697)),
            (35, 0.8915, (1.204, 1.0, 0.731)),
            (50, 0.9523, (1.174, 1.0, 0.773)),
            (70, 0.9875, (1.158, 1.0, 0.797)),
            (90, 1.0, (1.154, 1.0, 0.803)),
        ),
    ),
}
# How much each control dims the disc, per unit away from its default of 1 and per air mass, as (red, green, blue).
# The disc follows exp(-k * change * air mass): measured at 7, 20 and 50 degrees, it holds at all three.
EXTINCTION = {
    "dust_density": {"air": (0.052, 0.102, 0.24), "dust": (0.0265, 0.0265, 0.0265), "ozone": (0.0, 0.0, 0.0)},
    "aerosol_density": {"air": (0.045, 0.10, 0.25), "dust": (0.013, 0.016, 0.022), "ozone": (0.038, 0.032, 0.0)},
}
PHYSICAL = ("MULTIPLE_SCATTERING", "NISHITA", "SINGLE_SCATTERING")
SUN_MODES = ("lamp", "sky", "none")
OVERCAST_RADIANCE = 2.0  # zenith radiance: about an eighth of a clear day's light on the ground
SUN_DEGREES = 0.545


def number(value, label, low, high):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError(f"{label} must be a number from {low} to {high}")
    return float(value)


def sun_direction(azimuth, elevation):
    """Unit vector toward the sun: azimuth 0 is +Y and 90 is +X, as the sky texture orients it."""
    a, e = math.radians(azimuth), math.radians(elevation)
    return (math.cos(e) * math.sin(a), math.cos(e) * math.cos(a), math.sin(e))


def lamp_rotation(azimuth, elevation):
    """Euler angles that point a sun light's local +Z, the way back toward the sun, along sun_direction."""
    return (math.radians(90.0 - elevation), 0.0, math.radians(180.0 - azimuth))


def air_mass(elevation):
    """Length of the path through the atmosphere that the sky model dims the sun by: 1/sin, shorter below 3 degrees."""
    return 1.0 / (math.sin(math.radians(elevation)) + 0.0086 * math.exp(-(elevation - 1.0) / 1.6))


def sun_fit(elevation, intensity, controls, dust_name):
    """Strength and colour of a sun lamp equal to the sky's sun disc: the table, dimmed by air, dust and ozone."""
    name = dust_name if dust_name in CALIBRATION else "aerosol_density"
    zenith, rows = CALIBRATION[name]
    for (low, g_low, c_low), (high, g_high, c_high) in zip(rows, rows[1:], strict=False):
        if elevation <= high:
            t = max(0.0, (elevation - low) / (high - low))
            share = g_low + (g_high - g_low) * t
            ratio = tuple(a + (b - a) * t for a, b in zip(c_low, c_high, strict=True))
            break
    else:
        share, ratio = rows[-1][1], rows[-1][2]
    mass = air_mass(elevation)
    k = EXTINCTION[name]
    green = zenith * intensity * share
    channels = [
        green
        * ratio[i]
        * math.exp(-mass * sum(k[control][i] * (controls[control] - 1.0) for control in ("air", "dust", "ozone")))
        for i in range(3)
    ]
    top = max(channels)
    return top, tuple(value / top for value in channels) if top > 0 else (1.0, 1.0, 1.0)


def capabilities(sky):
    """What the sky node of this Blender build can be given."""
    kinds = [item.identifier for item in sky.bl_rna.properties["sky_type"].enum_items]
    physical = next((name for name in PHYSICAL if name in kinds), None)
    names = {prop.identifier for prop in sky.bl_rna.properties}
    return {
        "blender": bpy.app.version_string,
        "sky_types": kinds,
        "physical_sky": physical,
        "air": "air_density" in names,
        "dust": "dust_density"
        if "dust_density" in names
        else "aerosol_density"
        if "aerosol_density" in names
        else None,
        "ozone": "ozone_density" in names,
        "altitude": "altitude" in names,
        "sun_size": "sun_size" in names,
        "turbidity": "turbidity" in names,
    }


def has_own_nodes(world):
    return (
        world is not None
        and world.use_nodes
        and world.node_tree is not None
        and any(node.get(TAG) for node in world.node_tree.nodes)
    )


def world_problem(world, scene, own_nodes=False):
    """Why this world should not be rebuilt in place, or None. Mirrors blender_world_set.

    With own_nodes, the world may hold nodes of someone else's as well: they are left alone."""
    if world is None:
        return None
    others = [other.name for other in bpy.data.scenes if other.world == world and other != scene]
    if others:
        return f"World '{world.name}' is shared with scene(s) {', '.join(sorted(others)[:5])}"
    if world.library is not None:
        return f"World '{world.name}' is linked from another file"
    if own_nodes or not world.use_nodes or world.node_tree is None:
        return None
    outputs = [node for node in world.node_tree.nodes if node.type == "OUTPUT_WORLD"]
    output = next((node for node in outputs if node.is_active_output), outputs[0] if outputs else None)
    chain = upstream([output.inputs["Surface"]]) if output is not None else []
    if all(node.get(TAG) for node in chain):
        return None
    if len(chain) == 1 and chain[0].type == "BACKGROUND" and not any(socket.links for socket in chain[0].inputs):
        return None
    return f"World '{world.name}' has a custom node setup"


def upstream(sockets):
    seen, queue = [], [link.from_node for socket in sockets for link in socket.links]
    while queue:
        node = queue.pop()
        if node not in seen:
            seen.append(node)
            queue.extend(link.from_node for socket in node.inputs for link in socket.links)
    return seen


def boundary_links(tree):
    """Links between this recipe's nodes and anyone else's, by node name, role and socket, so they can be restored."""
    inbound, outbound = [], []
    for link in tree.links:
        source, target = link.from_node.get(TAG), link.to_node.get(TAG)
        if source is None and target is not None:
            inbound.append((link.from_node.name, link.from_socket.identifier, target, link.to_socket.identifier))
        elif source is not None and target is None:
            outbound.append((source, link.from_socket.identifier, link.to_node.name, link.to_socket.identifier))
    return inbound, outbound


def restore_links(tree, saved):
    """Reconnect what boundary_links found to the nodes built since. Returns the roles whose outputs were reused.

    A node of someone else's that lost its input (the node it was fed by is gone) is left unwired at its output too,
    so the new nodes keep their own link instead of being fed by a node with nothing in it."""
    inbound, outbound = saved
    roles = {node[TAG]: node for node in tree.nodes if node.get(TAG)}

    def socket_of(node, sockets, identifier):
        return next((socket for socket in sockets if socket.identifier == identifier), None) if node else None

    reused, starved = set(), set()
    for role, from_id, to_name, to_id in outbound:
        source, target = roles.get(role), tree.nodes.get(to_name)
        out = socket_of(source, source.outputs, from_id) if source else None
        into = socket_of(target, target.inputs, to_id) if target else None
        if out is not None and into is not None:
            tree.links.new(out, into)
            reused.add(role)
        elif target is not None:
            starved.add(to_name)
    for from_name, from_id, role, to_id in inbound:
        source, target = tree.nodes.get(from_name), roles.get(role)
        out = socket_of(source, source.outputs, from_id) if source else None
        into = socket_of(target, target.inputs, to_id) if target else None
        if out is not None and into is not None and from_name not in starved:
            tree.links.new(out, into)
    return reused


def configure_sky(sky, settings, sky_type):
    """Set a physical sky node from the settings. Returns what was applied and what this Blender lacks."""
    applied, skipped = {}, []
    sky.sky_type = sky_type
    sky.sun_elevation = math.radians(settings["elevation"])
    sky.sun_rotation = math.radians(settings["azimuth"])
    sky.sun_disc = settings["sun"] == "sky"
    sky.sun_intensity = settings["intensity"]
    sky.sun_size = math.radians(settings["sun_size"])
    for key, value, attributes in (
        ("air", settings["air"], ("air_density",)),
        ("dust", settings["dust"], ("dust_density", "aerosol_density")),
        ("ozone", settings["ozone"], ("ozone_density",)),
        ("altitude", settings["altitude"], ("altitude",)),
    ):
        found = next((attribute for attribute in attributes if hasattr(sky, attribute)), None)
        if found is None:
            skipped.append(key)
        else:
            setattr(sky, found, value)
            applied[key] = found
    return applied, skipped


def update_sky(world, settings, sky_type):
    """Change only this recipe's sky node, in place. Every other node and link, and the recipe's own wiring, stay."""
    mine = {node[TAG]: node for node in world.node_tree.nodes if node.get(TAG)}
    if sky_type is None:
        if "dome-tint" not in mine:
            raise ValueError("The world has no overcast dome made by this recipe; use on_exists replace")
        return {}, []  # the dome has no settings of its own
    if "sky" not in mine:
        raise ValueError("The world has no physical sky made by this recipe; use on_exists replace")
    return configure_sky(mine["sky"], settings, sky_type)


def build_sky(world, settings, sky_type, mode="error"):
    """Replace the nodes of the surface chain. A volume chain (haze) is kept. Returns what was applied.

    With mode replace, only this recipe's own nodes go, and links between them and anyone else's are put back."""
    world.use_nodes = True
    tree = world.node_tree
    outputs = [node for node in tree.nodes if node.type == "OUTPUT_WORLD"]
    output = next((node for node in outputs if node.is_active_output), outputs[0] if outputs else None)
    keep = upstream([output.inputs["Volume"]]) if output is not None and output.inputs.get("Volume") else []
    own = {node for node in tree.nodes if node.get(TAG)}
    saved = boundary_links(tree) if mode == "replace" else None
    old = own if mode == "replace" else own | set(upstream([output.inputs["Surface"]]) if output else [])
    for node in old:
        if node != output and node not in keep:
            tree.nodes.remove(node)
    if output is None:
        output = tree.nodes.new("ShaderNodeOutputWorld")

    def add(kind, role, x, y=0.0):
        node = tree.nodes.new(kind)
        node[TAG] = role
        node.name = f"MCP {role}"
        node.location = (output.location[0] + x, output.location[1] + y)
        return node

    lighting = add("ShaderNodeBackground", "lighting", -300)
    lighting.inputs["Strength"].default_value = 1.0
    applied, skipped = {}, []
    if sky_type is None:
        # A smooth overcast dome: radiance follows the standard overcast law (1 + 2 sin(elevation)) / 3.
        coordinates = add("ShaderNodeTexCoord", "dome-coordinates", -1200)
        split = add("ShaderNodeSeparateXYZ", "dome-split", -1000)
        normalize = add("ShaderNodeVectorMath", "dome-normalize", -1100)
        normalize.operation = "NORMALIZE"
        tree.links.new(coordinates.outputs["Object"], normalize.inputs[0])
        tree.links.new(normalize.outputs["Vector"], split.inputs["Vector"])
        up = add("ShaderNodeMath", "dome-up", -800)
        up.operation = "MAXIMUM"
        up.inputs[1].default_value = 0.0
        tree.links.new(split.outputs["Z"], up.inputs[0])
        scaled = add("ShaderNodeMath", "dome-scaled", -650)
        scaled.operation = "MULTIPLY_ADD"
        scaled.inputs[1].default_value = 2.0
        scaled.inputs[2].default_value = 1.0
        tree.links.new(up.outputs["Value"], scaled.inputs[0])
        level = add("ShaderNodeMath", "dome-level", -500)
        level.operation = "MULTIPLY"
        level.inputs[1].default_value = OVERCAST_RADIANCE / 3.0
        tree.links.new(scaled.outputs["Value"], level.inputs[0])
        tint = add("ShaderNodeMix", "dome-tint", -400, 200)
        tint.data_type = "RGBA"
        tint.blend_type = "MULTIPLY"
        tint.inputs[0].default_value = 1.0
        tint.inputs[6].default_value = (0.78, 0.82, 0.9, 1.0)
        tree.links.new(level.outputs["Value"], tint.inputs[7])  # a float into a colour socket reads as grey
        tree.links.new(tint.outputs[2], lighting.inputs["Color"])
    else:
        sky = add("ShaderNodeTexSky", "sky", -600)
        applied, skipped = configure_sky(sky, settings, sky_type)
        tree.links.new(sky.outputs["Color"], lighting.inputs["Color"])
    reused = restore_links(tree, saved) if saved is not None else set()
    if "lighting" not in reused:  # someone's own wiring after the sky is not replaced by a direct link
        tree.links.new(lighting.outputs["Background"], output.inputs["Surface"])
    return applied, skipped


def sky_weather(params):
    name = params.get("name") or "Sky"
    preset_name = params.get("preset", "clear-tropical-midday")
    if preset_name not in PRESETS:
        raise ValueError(f"preset must be one of {', '.join(PRESETS)}")
    preset = PRESETS[preset_name]
    overcast = preset_name == "overcast"
    sun = params.get("sun", "none" if overcast else "lamp")
    if sun not in SUN_MODES:
        raise ValueError(f"sun must be one of {', '.join(SUN_MODES)}")
    if overcast and sun != "none":
        raise ValueError("The overcast preset has no sun; use sun none, or another preset")
    settings = {
        "azimuth": number(params.get("azimuth", preset["azimuth"]), "azimuth", -360, 360) % 360,
        "elevation": number(params.get("elevation", preset["elevation"]), "elevation", 0.5, 90),
        "sun": sun,
        "sun_size": number(params.get("sun_size", SUN_DEGREES), "sun_size", 0.05, 20),
        "intensity": number(params.get("sun_intensity", preset["intensity"]), "sun_intensity", 0, 10),
        "air": number(params.get("air", preset["air"]), "air", 0, 10),
        "dust": number(params.get("dust", preset["dust"]), "dust", 0, 10),
        "ozone": number(params.get("ozone", preset["ozone"]), "ozone", 0, 10),
        "altitude": number(params.get("altitude", 0.0), "altitude", 0, 60000),
    }
    exposure = number(params.get("exposure", preset["exposure"]), "exposure", -20, 20)
    set_exposure = bool(params.get("set_exposure", True))
    new_world = bool(params.get("new_world", False))
    on_exists = params.get("on_exists", "error")
    if on_exists not in ("error", "update", "replace"):
        raise ValueError("on_exists must be one of error, update, replace")
    scene = bpy.context.scene
    lamp_name = f"{name}_sun"
    existing = bpy.data.objects.get(lamp_name)
    if existing is not None and (existing.get(OWNER) is None or existing.type != "LIGHT"):
        raise ValueError(f"An object named '{lamp_name}' exists and was not made by this recipe; choose another name")
    world = scene.world
    mine = on_exists != "error" and not new_world and has_own_nodes(world)
    if not new_world and (problem := world_problem(world, scene, own_nodes=mine)):
        raise ValueError(f"{problem}. Pass new_world true to give this scene its own world and keep that one")

    probe = bpy.data.worlds.new("mcp_sky_probe")
    probe.use_nodes = True
    probe_sky = probe.node_tree.nodes.new("ShaderNodeTexSky")
    found = capabilities(probe_sky)
    bpy.data.worlds.remove(probe)
    physical = found["physical_sky"]
    if physical is None and not overcast:
        raise ValueError("This Blender build has no physical sky; use blender_world_set with an analytic sky")

    created_world = world is None or new_world
    previous = world
    if created_world:
        world = bpy.data.worlds.new(f"{name}_world")
    try:
        if on_exists == "update" and mine:
            applied, skipped = update_sky(world, settings, None if overcast else physical)
            nodes = "updated"
        else:
            applied, skipped = build_sky(
                world,
                settings,
                None if overcast else physical,
                "replace" if on_exists == "replace" and mine else "error",
            )
            nodes = "rebuilt" if on_exists == "replace" and mine else "built"
    except Exception:
        if created_world:
            bpy.data.worlds.remove(world)
        raise
    if created_world:
        if previous is not None:
            previous.use_fake_user = True
        scene.world = world

    strength, color, lamp = None, None, None
    if sun == "lamp":
        strength, color = sun_fit(
            settings["elevation"],
            settings["intensity"],
            {name: settings[name] for name in ("air", "dust", "ozone")},
            found["dust"],
        )
        if existing is None:
            data = bpy.data.lights.new(lamp_name, "SUN")
            lamp = bpy.data.objects.new(lamp_name, data)
            scene.collection.objects.link(lamp)
        else:
            lamp = existing
        lamp[OWNER] = preset_name
        lamp.data.energy = strength
        lamp.data.color = color
        lamp.data.angle = math.radians(settings["sun_size"])
        lamp.rotation_euler = lamp_rotation(settings["azimuth"], settings["elevation"])
    elif existing is not None:
        data = existing.data
        bpy.data.objects.remove(existing)
        if data.users == 0:
            bpy.data.lights.remove(data)
    if set_exposure:
        scene.view_settings.exposure = exposure

    direction = sun_direction(settings["azimuth"], settings["elevation"])
    notes = []
    if overcast:
        notes.append("Overcast is a smooth dome with no sun; add cloud-layer for visible clouds")
    if skipped:
        notes.append(f"This Blender has no sky control for: {', '.join(skipped)}")
    if sun == "sky" and scene.render.engine != "CYCLES":
        notes.append("The sky's own sun disc casts shadows only in Cycles; use sun lamp for EEVEE")
    return {
        "preset": preset_name,
        "sky_type": "overcast-dome" if overcast else physical,
        "orientation": {
            "azimuth": round(settings["azimuth"], 3),
            "elevation": round(settings["elevation"], 3),
            "direction": [round(value, 6) for value in direction],
        },
        "sun": {
            "mode": sun,
            "lamp": lamp.name if lamp is not None else None,
            "strength": round(strength, 3) if strength is not None else None,
            "color": [round(value, 4) for value in color] if color is not None else None,
            "angle_degrees": settings["sun_size"],
            "sky_disc": bool(sun == "sky"),
        },
        "parameters": applied,
        "unsupported": skipped,
        "exposure": round(exposure, 3) if set_exposure else None,
        "fog": {
            "visibility_m": preset["visibility"],
            "density": float(f"{3.912 / preset['visibility']:.4g}"),  # significant figures: it is small
            "use_with": "fog-volume: a bounded box, so density stays per metre and nothing absorbs outside it",
        },
        "capabilities": found,
        "world": world.name,
        "world_nodes": nodes,
        "engine_notes": [
            "Cycles renders the sky and the lamp as set; EEVEE uses the lamp for shadows and the sky for ambient light",
            "A physical sky is far brighter than a studio setup: the preset exposure assumes the scene's view transform",
        ],
        "notes": notes,
    }


try:
    __result__ = sky_weather(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
