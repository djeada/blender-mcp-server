"""Acquired assets in real Blender: they go in through the existing validated tools and keep their meaning.

The provider is an offline manifest, so the files are known exactly. Acquisition itself is tested without Blender in
tests/server/test_acquire.py, and against the live Poly Haven API in test_acquire_live.py.

Opt in like the rest of the integration suite:

    BLENDER_MCP_INTEGRATION=1 pytest tests/integration --no-cov
"""

import hashlib
import json
from pathlib import Path

import pytest

from blender_mcp_server import acquire
from blender_mcp_server.pipeline.resources import authorizer
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import policy, protocol
from tests.integration.test_blender_bridge import bridge, call, pytestmark  # noqa: F401 - shared fixtures
from tests.integration.test_mesh_recipes import _python
from tests.server.helpers import hdr_bytes, png_bytes


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(root: Path, assets: list[dict]) -> Path:
    path = root / "manifest.json"
    path.write_text(json.dumps({"version": 1, "provider": "studio", "assets": assets}))
    return path


def _acquire(registry, manifest, resource_id, asset, **changes):
    arguments = {
        "resource_id": resource_id,
        "provider": "manifest",
        "asset": asset,
        "resolution": "1k",
        "fmt": None,
        "accept_license": "CC0-1.0",
        "manifest": str(manifest),
        **changes,
    }
    return acquire.acquire(registry, authorizer(policy.Policy()), policy.Policy(), **arguments)


@pytest.fixture
def project(bridge):
    root = bridge["tmp"] / "acquire"
    root.mkdir(exist_ok=True)
    folder = root / f"library{len(list(root.iterdir()))}"
    folder.mkdir()
    return Registry.create(folder / "project", "Acquire"), folder


def test_an_acquired_pbr_set_binds_with_the_right_color_spaces_and_real_paths(call, project):
    registry, folder = project
    maps = {
        "base_color": png_bytes(8, 8, (150, 60, 50)),
        "roughness": png_bytes(8, 8, (190, 190, 190)),
        "normal": png_bytes(8, 8, (128, 128, 255)),
        "ao": png_bytes(8, 8, (230, 230, 230)),
    }
    entries = {}
    for role, data in maps.items():
        (folder / f"{role}.png").write_bytes(data)
        entries[role] = {"path": f"{role}.png", "sha256": _sha(data)}
    manifest = _manifest(
        folder,
        [
            {
                "id": "brick_red",
                "title": "Red Brick",
                "type": "texture",
                "license": "CC0-1.0",
                "source_url": "https://example.org/brick_red",
                "real_world_size_m": [2.0, 2.0],
                "variants": [{"resolution": "1k", "format": "png", "files": entries}],
            }
        ],
    )
    got = _acquire(registry, manifest, "brick", "brick_red")
    hint = got["use_with"]
    assert hint["tool"] == "blender_material_set_texture_set"

    call("material_create", name="AcquiredBrick", color=[0.5, 0.5, 0.5])
    call("material_set_texture_set", **{**hint["arguments"], "name": "AcquiredBrick"})  # exactly as the hint gives it
    state = _python(
        call,
        """
mat = bpy.data.materials['AcquiredBrick']
images = {}
for node in mat.node_tree.nodes:
    if node.type == 'TEX_IMAGE':
        images[node.image.filepath] = [node.image.colorspace_settings.name, list(node.image.size)]
__result__ = {'images': images, 'normal_map': any(n.type == 'NORMAL_MAP' for n in mat.node_tree.nodes)}
""",
    )
    roles = {Path(entry["path"]).resolve(): role for role, entry in got["files"].items()}
    assert {Path(path).resolve() for path in state["images"]} == set(roles)  # the project's copies, not the originals
    by_role = {roles[Path(path).resolve()]: value for path, value in state["images"].items()}
    assert by_role["base_color"][0] == "sRGB"
    assert {by_role[role][0] for role in ("roughness", "normal", "ao")} == {
        "Non-Color"
    }  # data maps are never color managed
    assert all(size == [8, 8] for _, size in by_role.values()) and state["normal_map"]
    assert got["real_world_size_m"] == [2.0, 2.0] and registry.get("resource", "brick")["data"]["license"] == "CC0-1.0"


def test_an_acquired_hdri_lights_the_world_as_linear_data(call, project):
    registry, folder = project
    data = hdr_bytes(8, 4)
    (folder / "sky.hdr").write_bytes(data)
    manifest = _manifest(
        folder,
        [
            {
                "id": "evening_sky",
                "title": "Evening Sky",
                "type": "hdri",
                "license": "CC0",
                "source_url": "https://example.org/sky",
                "variants": [
                    {"resolution": "1k", "format": "hdr", "files": {"file": {"path": "sky.hdr", "sha256": _sha(data)}}}
                ],
            }
        ],
    )
    got = _acquire(registry, manifest, "sky", "evening_sky")
    assert got["license"]["id"] == "CC0-1.0"  # "CC0" in the manifest is the same license
    arguments = got["use_with"]["arguments"]
    assert arguments["mode"] == "environment"
    call("world_set", **arguments, on_conflict="new_world")
    state = _python(
        call,
        """
world = bpy.context.scene.world
nodes = [n for n in world.node_tree.nodes if n.type == 'TEX_ENVIRONMENT']
__result__ = {'count': len(nodes), 'path': nodes[0].image.filepath if nodes else None,
              'space': nodes[0].image.colorspace_settings.name if nodes else None}
""",
    )
    assert state["count"] == 1 and Path(state["path"]).resolve() == Path(arguments["filepath"]).resolve()
    assert state["space"] != "sRGB"  # an HDRI holds light, not display colors


def test_an_acquired_model_imports_at_its_real_size(call, project):
    registry, folder = project
    _python(
        call,
        "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\nbpy.ops.mesh.primitive_cube_add(size=2.0)\nbpy.context.object.name = 'SourceCrate'",
    )
    exported = folder / "crate.glb"
    call("export_gltf", filepath=str(exported))
    data = exported.read_bytes()
    manifest = _manifest(
        folder,
        [
            {
                "id": "wood_crate",
                "title": "Wooden Crate",
                "type": "model",
                "license": "CC0-1.0",
                "source_url": "https://example.org/crate",
                "variants": [
                    {
                        "resolution": "1k",
                        "format": "glb",
                        "files": {"file": {"path": "crate.glb", "sha256": _sha(data)}},
                    }
                ],
            }
        ],
    )
    got = _acquire(registry, manifest, "crate", "wood_crate", fmt="glb")
    assert got["kind"] == "mesh" and got["use_with"]["tool"] == "blender_import_file"
    _python(call, "for o in list(bpy.data.objects): bpy.data.objects.remove(o)")
    added = call("import_file", **got["use_with"]["arguments"], collection="Acquired")
    assert added["types"]["MESH"] == 1
    assert added["bounds"]["size"] == pytest.approx(
        [2.0, 2.0, 2.0], abs=1e-3
    )  # one glTF unit is a metre: scale survived


def test_nothing_acquired_can_run_code_or_carry_drivers(project):
    """Executable and driver-bearing formats never get as far as a download."""
    registry, folder = project
    for name in ("scene.blend", "setup.py", "helper.pyc", "model.gltf"):
        (folder / name).write_bytes(b"payload")
        manifest = _manifest(
            folder,
            [
                {
                    "id": "risky",
                    "title": "Risky",
                    "type": "model" if name == "model.gltf" else "texture",
                    "license": "CC0-1.0",
                    "source_url": "https://example.org/risky",
                    "variants": [
                        {
                            "resolution": "1k",
                            "format": "glb" if name == "model.gltf" else "png",
                            "files": {
                                "file" if name == "model.gltf" else "base_color": {
                                    "path": name,
                                    "sha256": _sha(b"payload"),
                                }
                            },
                        }
                    ],
                }
            ],
        )
        with pytest.raises(protocol.InvalidArgumentsError, match="not an allowed file type"):
            _acquire(registry, manifest, "risky", "risky", fmt=None)
        assert registry.ids("resource") == []
