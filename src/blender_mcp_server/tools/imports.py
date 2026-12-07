"""MCP tools for importing local model files."""

from typing import Annotated

from mcp.server.fastmcp import Context
from pydantic import Field

from blender_mcp_server.app import bridge_result, mcp


@mcp.tool(
    name="blender_import_file",
    description=(
        "Import a local model into the scene: .glb/.gltf, .fbx, .obj, .usd* or append from .blend (give 'names'; "
        "omit them once to list what the file holds). Optional: new collection, location offset, uniform scale. "
        "Returns the new objects and their world bounds in metres; check the size. Nothing is downloaded."
    ),
)
async def import_file(
    ctx: Context,
    filepath: str,
    collection: str | None = None,
    names: list[str] | None = None,
    location: list[float] | None = None,
    scale: Annotated[float | None, Field(gt=0)] = None,
) -> dict:
    return {
        "result": await bridge_result(
            ctx,
            "import.file",
            filepath=filepath,
            collection=collection,
            names=names,
            location=location,
            scale=scale,
        )
    }
