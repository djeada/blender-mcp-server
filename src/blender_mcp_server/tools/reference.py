"""Reference pictures: put one in a camera's view, keep named regions, and measure a render against it."""

from typing import Annotated, Any, Literal

from mcp import types
from mcp.server.fastmcp import Context
from pydantic import BaseModel, ConfigDict, Field

from blender_mcp_server.app import bridge, bridge_result, mcp
from blender_mcp_server.wire import dumps

COMPACT_IMAGE_SIZE, DEFAULT_IMAGE_SIZE = 384, 512
Picture = Literal["side_by_side", "overlay", "edges"]


class Region(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str, Field(min_length=1, max_length=40, description="Short unique label, such as 'sky' or 'far water'")
    ]
    box: Annotated[
        list[float],
        Field(
            min_length=4,
            max_length=4,
            description="[x0, y0, x1, y1] as fractions of the picture, 0 to 1, from its top left. Values outside 0-1 are clamped.",
        ),
    ]


@mcp.tool(
    name="blender_reference_set",
    description=(
        "Keep a reference picture with the scene. attach puts filepath in a camera's view (camera, default the scene "
        "camera) with opacity, scale and offset, for lining up horizon and landmarks in the viewport; attaching again "
        "updates it. remove takes it off. save_regions stores named boxes (name, regions) in the project so every "
        "checkpoint compares the same areas; replace=true overwrites a saved set; remove_regions deletes one. list "
        "shows pictures and saved sets. Background pictures show in the viewport, not in renders: "
        "blender_reference_compare draws the overlay for a render."
    ),
)
async def reference_set(
    ctx: Context,
    operation: Literal["list", "attach", "remove", "save_regions", "remove_regions"] = "list",
    camera: str | None = None,
    filepath: str | None = None,
    opacity: Annotated[float, Field(ge=0, le=1)] = 0.5,
    scale: Annotated[float, Field(ge=0.1, le=4)] = 1.0,
    offset: Annotated[list[float] | None, Field(min_length=2, max_length=2)] = None,
    display: Literal["FRONT", "BACK"] = "FRONT",
    frame: Literal["FIT", "CROP", "STRETCH"] = "FIT",
    name: str | None = None,
    regions: Annotated[list[Region] | None, Field(max_length=40)] = None,
    replace: bool = False,
) -> str:
    if operation == "list":
        return await bridge(ctx, "reference.list", camera=camera)
    return await bridge(
        ctx,
        "reference.set",
        operation=operation,
        camera=camera,
        filepath=filepath,
        opacity=opacity,
        scale=scale,
        offset=offset,
        display=display,
        frame=frame,
        name=name,
        regions=[Region.model_validate(region).model_dump() for region in regions] if regions else None,
        replace=replace,
    )


def _content(report: dict[str, Any]) -> list[types.TextContent | types.ImageContent]:
    """One text block with the numbers, then each requested picture with its label."""
    pictures: list[types.TextContent | types.ImageContent] = []
    for entry in report.get("images", ()):
        if data := entry.pop("png_base64", None):
            pictures.append(types.TextContent(type="text", text=f"comparison: {entry['name']}"))
            pictures.append(types.ImageContent(type="image", data=data, mimeType="image/png"))
    return [types.TextContent(type="text", text=dumps(report)), *pictures]


@mcp.tool(
    name="blender_reference_compare",
    description=(
        "Measure a render against a reference picture, numerically. Give render (a picture file) or let it render "
        "camera (default the scene camera, at resolution pixels on the long side, with optional samples); the "
        "reference is 'reference' or the one attached to the camera. For each named region ('regions' as {name, box}, "
        "box = [x0, y0, x1, y1] fractions of the picture from its top left, or 'region_set' saved with "
        "blender_reference_set) it returns mean colour, luminance and the render-to-reference ratios (1 = same, "
        "below 1 = render darker), plus whole-picture ratios and a histogram distance. images asks for "
        "side_by_side, overlay (opacity) or edges pictures with the regions outlined. fit='crop' compares only the "
        "part two differently shaped pictures share. It measures; it does not judge."
    ),
    structured_output=False,
)
async def reference_compare(
    ctx: Context,
    render: str | None = None,
    camera: str | None = None,
    reference: str | None = None,
    regions: Annotated[list[Region] | None, Field(max_length=40)] = None,
    region_set: str | None = None,
    fit: Literal["stretch", "crop"] = "stretch",
    resolution: Annotated[int, Field(ge=64, le=1024)] = 512,
    samples: Annotated[int | None, Field(ge=1)] = None,
    images: Annotated[list[Picture] | None, Field(max_length=3)] = None,
    opacity: Annotated[float, Field(ge=0, le=1)] = 0.5,
    image_size: Annotated[int | None, Field(ge=128, le=1024)] = None,
    draw_regions: bool = True,
    include_images: bool = True,
    save_directory: str | None = None,
    max_bytes: Annotated[int, Field(ge=10_000, le=5_000_000)] = 4_000_000,
):
    report = await bridge_result(
        ctx,
        "reference.compare",
        render=render,
        camera=camera,
        reference=reference,
        regions=[Region.model_validate(region).model_dump() for region in regions] if regions else None,
        region_set=region_set,
        fit=fit,
        resolution=resolution,
        samples=samples,
        images=images,
        opacity=opacity,
        image_size=image_size or (COMPACT_IMAGE_SIZE if mcp.exposure.compact_output else DEFAULT_IMAGE_SIZE),
        draw_regions=draw_regions,
        include_images=include_images,
        save_directory=save_directory,
        max_bytes=max_bytes,
    )
    return _content(report)
