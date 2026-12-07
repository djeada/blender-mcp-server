"""Rig a vehicle: one control moves it, wheels roll with the distance travelled and front wheels steer.

Args:
    body (str): Body object.
    wheels (list[str]): 1 to 16 wheel objects, each with its origin on its axle.
    steering (list[str]): Wheels that also steer. Default: none
    forward (str): Direction the vehicle faces now: -y, y, -x or x. Default: -y
    radius (float): Wheel radius; omit to measure each wheel.
    name (str): Control object name. Default: <body>_Drive

Result:
    control, hubs, radius, travel_axis and notes. Animate the control's location along travel_axis (keyframe it
    with blender_keyframe_add); set its "steer" property in degrees to turn the steering wheels.

Each wheel is parented to a hub empty that carries the drivers, so the wheel keeps its own rotation.
The drivers are simple expressions, which run without enabling Python auto-execution. Rolling follows
straight travel along travel_axis; curved paths need hand-keyed rolling.
Invalid input returns {"recipe_error": reason} and changes nothing.
"""

import math

import bpy
from mathutils import Matrix, Vector

# forward -> (travel axis index, sign, hub rotation order, axle channel, rolling sign)
FORWARD = {
    "-y": (1, -1, "XYZ", 0, 1),
    "y": (1, 1, "XYZ", 0, -1),
    "-x": (0, -1, "YXZ", 1, -1),
    "x": (0, 1, "YXZ", 1, 1),
}


def mesh_object(name):
    obj = bpy.data.objects.get(name or "")
    if obj is None:
        raise ValueError(f"No object named '{name}'")
    if obj.library:
        raise ValueError(f"'{name}' is linked from another file")
    return obj


def driver(target, channel, index, expression, variables):
    curve = target.driver_add(channel, index)
    curve.driver.type = "SCRIPTED"
    for name, source, path in variables:
        variable = curve.driver.variables.new()
        variable.name = name
        variable.type = "SINGLE_PROP"
        variable.targets[0].id = source
        variable.targets[0].data_path = path
    curve.driver.expression = expression


def wheel_radius(wheel, axle):
    corners = [wheel.matrix_world @ Vector(corner) for corner in wheel.bound_box]
    spans = [max(c[i] for c in corners) - min(c[i] for c in corners) for i in range(3)]
    return max(span for i, span in enumerate(spans) if i != axle) / 2


def wheel_rig(params):
    body = mesh_object(params.get("body"))
    names = params.get("wheels")
    if not names or not 1 <= len(names) <= 16 or len(set(names)) != len(names):
        raise ValueError("wheels must list 1 to 16 different objects")
    wheels = [mesh_object(name) for name in names]
    steering = params.get("steering") or []
    if set(steering) - set(names):
        raise ValueError("Every steering wheel must also be listed in wheels")
    if body in wheels:
        raise ValueError("The body cannot also be a wheel")
    parented = [o.name for o in (body, *wheels) if o.parent is not None and o.parent not in (body, *wheels)]
    if parented:
        raise ValueError(f"'{parented[0]}' already has a parent; unparent it first")
    forward = params.get("forward", "-y")
    if forward not in FORWARD:
        raise ValueError(f"forward must be one of {', '.join(FORWARD)}")
    axis, sign, order, axle, roll_sign = FORWARD[forward]
    radius = params.get("radius")
    if radius is not None and not (isinstance(radius, (int, float)) and 0.001 <= radius <= 100):
        raise ValueError("radius must be from 0.001 to 100")
    bpy.context.view_layer.update()
    radii = [radius or wheel_radius(wheel, axle) for wheel in wheels]
    if min(radii) < 0.001:
        raise ValueError("A wheel has no size, so its radius cannot be measured; pass radius")
    name = params.get("name") or f"{body.name}_Drive"
    if bpy.data.objects.get(name) is not None:
        raise ValueError(f"An object named '{name}' already exists")

    collection = body.users_collection[0] if body.users_collection else bpy.context.scene.collection
    places = {o: o.matrix_world.copy() for o in (body, *wheels)}
    control = bpy.data.objects.new(name, None)
    control.empty_display_type = "ARROWS"
    control.empty_display_size = max(radii) * 3
    collection.objects.link(control)
    base = places[body].translation.copy()
    base.z = min(places[w].translation.z - r for w, r in zip(wheels, radii, strict=True))
    control.location = base
    control["steer"] = 0.0
    control.id_properties_ui("steer").update(min=-45.0, max=45.0, description="Degrees")
    inverse = Matrix.Translation(base).inverted()

    def adopt(child, parent, parent_inverse, world):
        # With no parent the world matrix is the object's own transform; the inverse then cancels the new
        # parent's place without waiting for Blender to evaluate it.
        child.parent = None
        child.matrix_world = world
        child.parent = parent
        child.matrix_parent_inverse = parent_inverse

    adopt(body, control, inverse, places[body])
    hubs = []
    for wheel, own in zip(wheels, radii, strict=True):
        hub = bpy.data.objects.new(f"{wheel.name}_hub", None)
        hub.empty_display_size = own
        collection.objects.link(hub)
        hub.rotation_mode = order
        position = places[wheel].translation
        hub.parent = control
        hub.location = position - base
        adopt(wheel, hub, Matrix.Translation(position).inverted(), places[wheel])
        start = base[axis]
        travelled = f"(d - ({start:.6f})) * {sign}"
        driver(
            hub, "rotation_euler", axle, f"{travelled} * {roll_sign} / {own:.6f}", [("d", control, f"location[{axis}]")]
        )
        if wheel.name in steering:
            driver(hub, "rotation_euler", 2, f"s * {math.pi / 180:.8f}", [("s", control, '["steer"]')])
        hubs.append(hub.name)
    return {
        "control": control.name,
        "hubs": hubs,
        "radius": [round(value, 4) for value in radii],
        "travel_axis": "XY"[axis],
        "notes": [
            f"Move {control.name} along {'-' if sign < 0 else '+'}{'XY'[axis]} to drive forward",
            "Rolling follows straight travel only",
        ],
    }


try:
    __result__ = wheel_rig(globals().get("args", {}))
except ValueError as error:
    __result__ = {"recipe_error": str(error)}
