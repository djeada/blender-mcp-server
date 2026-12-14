"""Import checks that need no Blender: which files a glTF asks for, and where it may reach."""

import json
import struct
import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def importing(runtime, monkeypatch):
    mathutils = ModuleType("mathutils")
    mathutils.Vector = MagicMock()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mathutils", mathutils)
    return sys.modules[type(runtime.handler).__module__.rsplit(".", 1)[0] + ".importing"]


def _gltf(uri):
    return json.dumps({"asset": {"version": "2.0"}, "images": [{"uri": uri}], "buffers": [{"uri": "data:x,"}]})


def _glb(text):
    body = text.encode()
    return struct.pack("<4sII", b"glTF", 2, 20 + len(body)) + struct.pack("<I4s", len(body), b"JSON") + body


@pytest.mark.parametrize("name", ["a.gltf", "a.glb"])
def test_referenced_files_are_read_from_text_and_binary(importing, tmp_path, name):
    path = tmp_path / name
    text = _gltf("../secret%20name.png")
    path.write_bytes(_glb(text) if name.endswith("glb") else text.encode())
    assert importing._gltf_uris(str(path)) == ["../secret%20name.png"]  # data: URIs carry their own bytes


def test_restricted_access_refuses_a_reference_outside_the_roots(importing, tmp_path):
    path = tmp_path / "a.gltf"
    path.write_text(_gltf("../outside.png"))
    policy = MagicMock(restricts_outputs=True)
    policy.validate_filepath.side_effect = PermissionError("outside")
    with pytest.raises(PermissionError):
        importing._check_references(str(path), policy)
    assert policy.validate_filepath.call_args.args[0] == str(tmp_path.parent / "outside.png")
    importing._check_references(str(path), MagicMock(restricts_outputs=False))


@pytest.mark.parametrize("content", [b"junk", b"[1]"])
def test_malformed_gltf_is_an_argument_error(importing, tmp_path, content):
    path = tmp_path / "a.gltf"
    path.write_bytes(content)
    with pytest.raises(ValueError, match="valid glTF"):
        importing._gltf_uris(str(path))
