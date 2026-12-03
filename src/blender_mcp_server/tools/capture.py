"""Inspection views returned as MCP image content."""

from typing import Annotated, Any, Literal

from mcp import types
from mcp.server.fastmcp import Context
from pydantic import BaseModel, ConfigDict, Field

from blender_mcp_server.app import Transport, bridge_result, headless_executor, mcp
from blender_mcp_server.wire import dumps

View = Literal["front", "back", "right", "left", "top", "bottom", "three_quarter"]


class Variant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=32)]
    exposure: Annotated[float, Field(ge=-10, le=10)] = 0.0
    light_scale: Annotated[float, Field(ge=0, le=100)] = 1.0
    world_strength: Annotated[float, Field(ge=0, le=100)] = 1.0
    override: Literal["none", "clay"] = "none"


# Compact output starts smaller; image tokens grow with resolution.
COMPACT_RESOLUTION, DEFAULT_RESOLUTION = 384, 512


def image_content(report: dict[str, Any]) -> list[types.TextContent | types.ImageContent]:
    """Split a capture report into one metadata block and a labelled image per view."""
    images: list[types.TextContent | types.ImageContent] = []
    for entry in report.get("views", ()):
        if data := entry.pop("png_base64", None):
            label = f"view: {entry['view']}" + (f", variant: {entry['variant']}" if "variant" in entry else "")
            images.append(types.TextContent(type="text", text=label))
            images.append(types.ImageContent(type="image", data=data, mimeType="image/png"))
    return [types.TextContent(type="text", text=dumps(report)), *images]


@mcp.tool(
    name="blender_view_capture",
    description=(
        "See an object or collection: returns labelled PNG images from chosen directions, framed to fit, without "
        "changing the scene, camera or lights. Give 'object' or 'collection'. mode 'solid' shows shape, 'material' "
        "shows materials, 'wireframe' shows topology. For material views, lighting='world' or 'scene' previews the "
        "project's own environment and lights. include_images=false returns framing data, or file paths with save_directory, for "
        "clients that cannot view images. In material mode, statistics adds luminance "
        "data and variants adds A/B renders made on copies. focus={center, radius} frames that world region; "
        "reference={filepath, opacity, scale, offset} blends a picture over each view."
    ),
    structured_output=False,
)
async def view_capture(
    ctx: Context,
    object: str | None = None,
    collection: str | None = None,
    views: Annotated[list[View] | None, Field(max_length=6)] = None,
    mode: Literal["solid", "material", "wireframe"] = "solid",
    lighting: Literal["rig", "world", "scene"] = "rig",
    projection: Literal["orthographic", "perspective"] = "orthographic",
    resolution: Annotated[int | None, Field(ge=64, le=1024)] = None,
    include_children: bool = True,
    include_images: bool = True,
    save_directory: str | None = None,
    max_bytes: int | None = None,
    statistics: bool = False,
    variants: Annotated[list[Variant] | None, Field(max_length=4)] = None,
    focus: dict[str, Any] | None = None,
    reference: dict[str, Any] | None = None,
    transport: Transport = "bridge",
    blend_file: str | None = None,
    factory_startup: bool | None = None,
):
    params: dict[str, Any] = {
        "object": object,
        "collection": collection,
        "views": views,
        "mode": mode,
        "lighting": lighting,
        "projection": projection,
        "resolution": resolution or (COMPACT_RESOLUTION if mcp.exposure.compact_output else DEFAULT_RESOLUTION),
        "include_children": include_children,
        "include_images": include_images,
        "save_directory": save_directory,
        "max_bytes": max_bytes,
    }
    # Sent only when used, so add-ons from before these options still accept the request.
    if statistics:
        params["statistics"] = True
    if variants:
        params["variants"] = [Variant.model_validate(variant).model_dump(exclude_none=True) for variant in variants]
    if focus:
        params["focus"] = focus
    if reference:
        params["reference"] = reference
    if transport == "headless":
        executor = await headless_executor(ctx, "view.capture")
        report = await executor.execute_command(
            "view.capture", params, blend_file=blend_file, factory_startup=factory_startup
        )
    else:
        report = await bridge_result(ctx, "view.capture", **params)
    return image_content(report)


@mcp.tool(
    name="blender_material_preview",
    description=(
        "See a material on a neutral temporary sphere, plane or cube under fixed lighting, returned as images. The "
        "scene is not changed. To see it on a real object, use blender_view_capture with mode='material'."
    ),
    structured_output=False,
)
async def material_preview(
    ctx: Context,
    material: str,
    shape: Literal["sphere", "plane", "cube"] = "sphere",
    views: Annotated[list[View] | None, Field(max_length=6)] = None,
    resolution: Annotated[int | None, Field(ge=64, le=1024)] = None,
    include_images: bool = True,
    save_directory: str | None = None,
    transport: Transport = "bridge",
    blend_file: str | None = None,
    factory_startup: bool | None = None,
):
    params = {
        "material": material,
        "shape": shape,
        "views": views,
        "resolution": resolution or (COMPACT_RESOLUTION if mcp.exposure.compact_output else DEFAULT_RESOLUTION),
        "include_images": include_images,
        "save_directory": save_directory,
    }
    if transport == "headless":
        executor = await headless_executor(ctx, "material.preview")
        report = await executor.execute_command(
            "material.preview", params, blend_file=blend_file, factory_startup=factory_startup
        )
    else:
        report = await bridge_result(ctx, "material.preview", **params)
    return image_content(report)
