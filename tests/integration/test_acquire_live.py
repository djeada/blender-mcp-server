"""One opt-in test against the real Poly Haven API: search, a verified download, and use in Blender.

It needs the network and downloads a few megabytes, so it is skipped unless both are asked for:

    BLENDER_MCP_INTEGRATION=1 BLENDER_MCP_LIVE_ASSETS=1 pytest tests/integration/test_acquire_live.py --no-cov
"""

import os
from pathlib import Path

import pytest

from blender_mcp_server import acquire
from blender_mcp_server.pipeline.resources import authorizer
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import policy
from tests.integration.test_blender_bridge import bridge, call  # noqa: F401
from tests.integration.test_blender_bridge import pytestmark as _integration
from tests.integration.test_mesh_recipes import _python

pytestmark = [
    *(_integration if isinstance(_integration, list) else [_integration]),
    pytest.mark.skipif(
        os.environ.get("BLENDER_MCP_LIVE_ASSETS") != "1", reason="set BLENDER_MCP_LIVE_ASSETS=1 to use the network"
    ),
]

ONLINE = policy.Policy(allow_network=True, max_download_bytes=40 * 1024 * 1024)


def test_a_real_texture_set_and_hdri_are_found_verified_and_usable(call, bridge):
    registry = Registry.create(bridge["tmp"] / "live" / "project", "Live")
    authorize = authorizer(policy.Policy())
    found = acquire.find(
        ONLINE, authorize, provider="polyhaven", query="brick wall", asset_type="texture", manifest=None, limit=3
    )
    assert found["candidates"], "Poly Haven returned no brick textures"
    choice = found["candidates"][0]
    assert (
        choice["license_id"] == "CC0-1.0"
        and choice["acquirable"]
        and choice["source_url"].startswith("https://polyhaven.com/")
    )

    got = acquire.acquire(
        registry,
        authorize,
        ONLINE,
        resource_id="live_wall",
        provider="polyhaven",
        asset=choice["id"],
        resolution="1k",
        fmt=None,
        accept_license="CC0-1.0",
        manifest=None,
    )
    assert got["source"] == "network" and got["bytes_downloaded"] > 100_000 and "base_color" in got["files"]
    assert all(Path(entry["path"]).stat().st_size == entry["size"] > 0 for entry in got["files"].values())
    again = acquire.acquire(
        registry,
        authorize,
        policy.Policy(),
        resource_id="live_wall",
        provider="polyhaven",
        asset=choice["id"],
        resolution="1k",
        fmt=None,
        accept_license=None,
        manifest=None,
    )
    assert again["reused"] and again["bytes_downloaded"] == 0  # nothing more was asked of the network

    call("material_create", name="LiveWall", color=[0.5, 0.5, 0.5])
    call("material_set_texture_set", **{**got["use_with"]["arguments"], "name": "LiveWall"})
    sizes = _python(
        call,
        "__result__ = sorted(set(tuple(n.image.size) for n in bpy.data.materials['LiveWall'].node_tree.nodes if n.type == 'TEX_IMAGE'))",
    )
    assert sizes == [[1024, 1024]]  # a 1k set, every map at the size it was published

    sky = acquire.find(ONLINE, authorize, provider="polyhaven", query="sky", asset_type="hdri", manifest=None, limit=3)[
        "candidates"
    ][0]
    hdri = acquire.acquire(
        registry,
        authorize,
        ONLINE,
        resource_id="live_sky",
        provider="polyhaven",
        asset=sky["id"],
        resolution="1k",
        fmt="hdr",
        accept_license="CC0-1.0",
        manifest=None,
    )
    call("world_set", **hdri["use_with"]["arguments"], on_conflict="new_world")
    width = _python(
        call,
        "__result__ = [n.image.size[0] for n in bpy.context.scene.world.node_tree.nodes if n.type == 'TEX_ENVIRONMENT']",
    )
    assert width == [1024]
