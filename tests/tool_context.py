"""Small MCP contexts using the real per-session resources and an optional test connection."""

from unittest.mock import MagicMock

from blender_mcp_server.app import BlenderSession


def tool_context(connection=None):
    ctx = MagicMock()
    ctx.request_context.lifespan_context = BlenderSession(connection if connection is not None else MagicMock())
    return ctx
