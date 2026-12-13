"""MCP tools for lighting."""

from typing import Annotated, Literal

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server.app import bridge, bridge_result, mcp, page_limit

AreaShape = Literal["SQUARE", "RECTANGLE", "DISK", "ELLIPSE"]


@mcp.tool(
    name="blender_lighting_inspect",
    description=(
        "Report the scene's lighting without changing it: each light's world position, direction, energy, color and "
        "type-specific settings, shared light data, the active camera, the world, render engine and color "
        "management. include_options=true also lists valid view transforms, looks and displays."
    ),
)
async def lighting_inspect(
    ctx: Context,
    include_options: bool = False,
    limit: Annotated[int | None, Field(ge=1)] = None,
    offset: Annotated[int | None, Field(ge=0)] = None,
) -> dict:
    return {
        "result": await bridge_result(
            ctx, "lighting.inspect", include_options=include_options, limit=page_limit(limit), offset=offset
        )
    }


@mcp.tool(
    name="blender_color_management_set",
    description=(
        "Change render color management: view_transform, look, exposure (stops, -32 to 32), gamma (0-5) and "
        "display_device. Only the given settings change. Valid names vary by Blender version; see "
        "blender_lighting_inspect with include_options."
    ),
)
async def color_management_set(
    ctx: Context,
    view_transform: str | None = None,
    look: str | None = None,
    exposure: Annotated[float | None, Field(ge=-32, le=32)] = None,
    gamma: Annotated[float | None, Field(ge=0, le=5)] = None,
    display_device: str | None = None,
) -> dict:
    return {
        "result": await bridge_result(
            ctx,
            "render.set_color_management",
            view_transform=view_transform,
            look=look,
            exposure=exposure,
            gamma=gamma,
            display_device=display_device,
        )
    }


@mcp.tool(
    name="blender_light_create",
    description=(
        "Create a light. type is POINT, SUN, SPOT, or AREA (default POINT). Optionally set name, location, "
        "orientation via rotation (degrees) or look_at [x, y, z] target (not both), color [r, g, b] (0-1), "
        "energy, size (POINT/SPOT radius, AREA size), size_y (AREA rectangle only), angle in degrees (SUN "
        "only), spot_angle in degrees (SPOT only), spot_blend 0-1 (SPOT only), shape (AREA) and temperature in "
        "kelvin instead of color. Parameters that do not fit the type are rejected and nothing is created."
    ),
)
async def light_create(
    ctx: Context,
    light_type: str = "POINT",
    name: str | None = None,
    location: list[float] | None = None,
    rotation: list[float] | None = None,
    look_at: list[float] | None = None,
    color: list[float] | None = None,
    energy: float | None = None,
    size: float | None = None,
    size_y: float | None = None,
    angle: float | None = None,
    spot_angle: float | None = None,
    spot_blend: float | None = None,
    shape: AreaShape | None = None,
    temperature: float | None = None,
) -> str:
    return await bridge(
        ctx,
        "light.create",
        type=light_type,
        name=name,
        location=location,
        rotation=rotation,
        look_at=look_at,
        color=color,
        energy=energy,
        size=size,
        size_y=size_y,
        angle=angle,
        spot_angle=spot_angle,
        spot_blend=spot_blend,
        shape=shape,
        temperature=temperature,
    )


@mcp.tool(
    name="blender_light_update",
    description=(
        "Update an existing light by name. Optionally change type (POINT, SUN, SPOT, AREA), location, "
        "orientation via rotation (degrees) or look_at [x, y, z] target (not both), color [r, g, b] (0-1), "
        "energy, size (POINT/SPOT radius, AREA size), size_y (AREA rectangle only), angle in degrees (SUN "
        "only), spot_angle in degrees (SPOT only), spot_blend 0-1 (SPOT only), shape (AREA) and temperature in "
        "kelvin instead of color. A rejected update changes nothing. If other objects share the light data, set "
        "shared_data to 'update_all' or 'make_single_user'."
    ),
)
async def light_update(
    ctx: Context,
    name: str,
    light_type: str | None = None,
    location: list[float] | None = None,
    rotation: list[float] | None = None,
    look_at: list[float] | None = None,
    color: list[float] | None = None,
    energy: float | None = None,
    size: float | None = None,
    size_y: float | None = None,
    angle: float | None = None,
    spot_angle: float | None = None,
    spot_blend: float | None = None,
    shape: AreaShape | None = None,
    temperature: float | None = None,
    shared_data: Literal["error", "update_all", "make_single_user"] | None = None,
) -> str:
    return await bridge(
        ctx,
        "light.update",
        name=name,
        type=light_type,
        location=location,
        rotation=rotation,
        look_at=look_at,
        color=color,
        energy=energy,
        size=size,
        size_y=size_y,
        angle=angle,
        spot_angle=spot_angle,
        spot_blend=spot_blend,
        shape=shape,
        temperature=temperature,
        shared_data=shared_data,
    )


@mcp.tool(
    name="blender_world_get",
    description=(
        "Inspect the world that provides environment light and background: its settings, whether it can be edited "
        "safely, and the sky models this Blender supports."
    ),
)
async def world_get(ctx: Context) -> dict:
    return {"result": await bridge_result(ctx, "world.get")}


@mcp.tool(
    name="blender_world_set",
    description=(
        "Set environment light. mode='color' (linear color), 'environment' (local HDR or image filepath, rotation in "
        "degrees about Z) or 'sky' (sun_elevation, sun_rotation). strength scales the light. camera_background shows "
        "a different plain color, or camera_background_image (an equirectangular picture, such as a sky-bake, with "
        "camera_background_rotation in degrees) to the camera while the environment still lights the scene; "
        "reflections keep seeing the live sky. Only the given "
        "settings change. A custom or shared world needs on_conflict='new_world' (keeps it) or 'replace'."
    ),
)
async def world_set(
    ctx: Context,
    mode: Literal["color", "environment", "sky"] | None = None,
    color: list[float] | None = None,
    strength: Annotated[float | None, Field(ge=0, le=10_000)] = None,
    filepath: str | None = None,
    rotation: float | None = None,
    sky_type: str | None = None,
    sun_elevation: float | None = None,
    sun_rotation: float | None = None,
    sun_intensity: float | None = None,
    sun_disc: bool | None = None,
    turbidity: float | None = None,
    camera_background: list[float] | None = None,
    camera_background_image: str | None = None,
    camera_background_rotation: float | None = None,
    clear_camera_background: bool = False,
    on_conflict: Literal["error", "new_world", "replace"] = "error",
) -> dict:
    return {
        "result": await bridge_result(
            ctx,
            "world.set",
            mode=mode,
            color=color,
            strength=strength,
            filepath=filepath,
            rotation=rotation,
            sky_type=sky_type,
            sun_elevation=sun_elevation,
            sun_rotation=sun_rotation,
            sun_intensity=sun_intensity,
            sun_disc=sun_disc,
            turbidity=turbidity,
            camera_background=camera_background,
            camera_background_image=camera_background_image,
            camera_background_rotation=camera_background_rotation,
            clear_camera_background=clear_camera_background,
            on_conflict=on_conflict,
        )
    }


RigName = Literal["three_point", "studio_softbox", "turntable", "portrait", "low_key"]


@mcp.tool(
    name="blender_lighting_rig_apply",
    description=(
        "Light a subject with a rig fitted to its size and arranged around the camera: three_point, studio_softbox, "
        "turntable (even, for inspection), portrait or low_key. Give 'object' or 'collection'. ratios sets each "
        "role's strength relative to the key; exposure_stops brightens or darkens the whole rig. Creates lights only "
        "in its own collection; existing lights and cameras are untouched."
    ),
)
async def lighting_rig_apply(
    ctx: Context,
    rig: RigName,
    object: str | None = None,
    collection: str | None = None,
    include_children: bool = True,
    name: str | None = None,
    camera: str | None = None,
    rotation: Annotated[float, Field(ge=-360, le=360)] = 0.0,
    exposure_stops: Annotated[float, Field(ge=-10, le=10)] = 0.0,
    distance_scale: Annotated[float, Field(ge=0.25, le=10)] = 1.0,
    size_scale: Annotated[float, Field(ge=0.05, le=10)] = 1.0,
    ratios: dict[str, float] | None = None,
    temperatures: dict[str, float] | None = None,
    colors: dict[str, list[float]] | None = None,
    on_existing: Literal["error", "replace"] = "error",
) -> dict:
    return {
        "result": await bridge_result(
            ctx,
            "lighting.rig_apply",
            rig=rig,
            object=object,
            collection=collection,
            include_children=include_children,
            name=name,
            camera=camera,
            rotation=rotation,
            exposure_stops=exposure_stops,
            distance_scale=distance_scale,
            size_scale=size_scale,
            ratios=ratios,
            temperatures=temperatures,
            colors=colors,
            on_existing=on_existing,
        )
    }


@mcp.tool(
    name="blender_lighting_rig_remove",
    description="Remove a lighting rig's own lights by name. Other objects, including any moved into its collection, stay.",
)
async def lighting_rig_remove(ctx: Context, name: str) -> dict:
    return {"result": await bridge_result(ctx, "lighting.rig_remove", name=name)}


@mcp.tool(
    name="blender_light_link",
    description=(
        "Choose which objects a light shines on and which cast its shadows (Blender 4.0+). operation list "
        "(light optional), set (light; receivers: only these objects or collections are lit; blockers: only these "
        "cast the light's shadows; [] removes that side) or clear (light). With no receivers a light reaches "
        "everything. A link collection made by hand is refused unless replace is true; it is unlinked, not deleted."
    ),
)
async def light_link(
    ctx: Context,
    operation: Literal["list", "set", "clear"] = "list",
    light: str | None = None,
    receivers: list[str] | None = None,
    blockers: list[str] | None = None,
    replace: bool = False,
    limit: int | None = None,
    offset: int | None = None,
) -> str:
    if operation == "list":
        return await bridge(ctx, "light.link_get", light=light, limit=page_limit(limit), offset=offset)
    return await bridge(
        ctx, "light.link_set", operation=operation, light=light, receivers=receivers, blockers=blockers, replace=replace
    )
