"""Licensed asset acquisition without a network: policy, guarded downloads, archives, providers and the flow.

Every request goes to a fake transport that records what was asked, so the tests can also prove what was not.
"""

import hashlib
import json
import os
import struct
import zipfile
from pathlib import Path

import pytest

from blender_mcp_server import acquire
from blender_mcp_server.acquire import archive, net, providers
from blender_mcp_server.pipeline import library, resources
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import policy, protocol
from tests.server import test_pipeline
from tests.server.helpers import FakeWeb, hdr_bytes, png_bytes

client = test_pipeline.client  # the MCP session fixture, shared with the other pipeline tool tests

API = "https://api.polyhaven.com"
CDN = "https://dl.polyhaven.org/file/ph-assets"
ANY_PATH = resources.authorizer(policy.Policy())
ONLINE = policy.Policy(allow_network=True)


def md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def forget_listings():
    providers.PolyHaven._listings.clear()
    yield
    providers.PolyHaven._listings.clear()


@pytest.fixture
def web(monkeypatch):
    fake = FakeWeb()
    monkeypatch.setattr(net, "TRANSPORT", fake)
    return fake


@pytest.fixture
def registry(tmp_path):
    return Registry.create(tmp_path / "project", "Acquire")


# -- policy ------------------------------------------------------------------------------


def test_the_network_is_off_by_default_and_opted_into_by_a_person(monkeypatch, tmp_path):
    monkeypatch.delenv(policy.POLICY_ENV, raising=False)
    monkeypatch.delenv(policy.NETWORK_ENV, raising=False)
    default = policy.Policy.load()
    assert not default.allow_network and default.allowed_licenses == ("CC0-1.0",) and default.network_hosts == ()
    assert default.max_download_bytes == 256 * 1024 * 1024 and default.download_timeout == 60
    monkeypatch.setenv(policy.NETWORK_ENV, "1")
    assert policy.Policy.load().allow_network

    file = tmp_path / "policy.json"
    file.write_text(json.dumps({"output_roots": [str(tmp_path)]}))
    monkeypatch.setenv(policy.POLICY_ENV, str(file))
    assert not policy.Policy.load().allow_network  # a policy file is authoritative; the variable does not override it

    file.write_text(
        json.dumps(
            {
                "allow_network": True,
                "network_hosts": ["Assets.Example.ORG", "cdn.example.org"],
                "allowed_licenses": ["CC0-1.0", "CC-BY-4.0"],
                "max_download_bytes": 5_000_000,
                "download_timeout": 12.5,
            }
        )
    )
    loaded = policy.Policy.load()
    assert loaded.allow_network and loaded.network_hosts == ("assets.example.org", "cdn.example.org")
    assert loaded.allowed_licenses == ("CC-BY-4.0", "CC0-1.0") and loaded.max_download_bytes == 5_000_000
    summary = loaded.summary()
    assert summary["network"] == {
        "allowed": True,
        "extra_hosts": ["assets.example.org", "cdn.example.org"],
        "licenses": ["CC-BY-4.0", "CC0-1.0"],
    }
    assert summary["limits"]["max_download_bytes"] == 5_000_000 and summary["limits"]["download_timeout"] == 12.5


@pytest.mark.parametrize(
    "setting",
    [
        {"allow_network": "yes"},
        {"network_hosts": ["https://cdn.example.org"]},
        {"network_hosts": ["cdn.example.org/path"]},
        {"network_hosts": ["a..b"]},
        {"network_hosts": "cdn.example.org"},
        {"allowed_licenses": [""]},
        {"max_download_bytes": -1},
        {"max_download_bytes": 1.5},
        {"download_timeout": 0},
    ],
)
def test_a_malformed_network_policy_is_refused(monkeypatch, tmp_path, setting):
    file = tmp_path / "policy.json"
    file.write_text(json.dumps(setting))
    monkeypatch.setenv(policy.POLICY_ENV, str(file))
    with pytest.raises(ValueError):
        policy.Policy.load()


# -- guarded downloads -------------------------------------------------------------------


def fetcher(**changes):
    return net.Fetcher(policy.Policy(allow_network=True, **changes), ("dl.polyhaven.org", "api.polyhaven.com"))


def test_nothing_connects_unless_the_policy_allows_it(web, tmp_path):
    off = net.Fetcher(policy.Policy(), ("dl.polyhaven.org",))
    with pytest.raises(PermissionError, match="Network access is off"):
        off.get_json(f"{API}/assets")
    with pytest.raises(PermissionError, match="Network access is off"):
        off.download(f"{CDN}/a.jpg", tmp_path / "a.jpg", limit=10)
    assert web.requests == [] and not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("url", "match"),
    [
        ("http://dl.polyhaven.org/a.jpg", "Only https"),
        ("ftp://dl.polyhaven.org/a.jpg", "Only https"),
        ("file:///etc/passwd", "Only https"),
        ("https://user:pw@dl.polyhaven.org/a.jpg", "credentials"),
        ("https://dl.polyhaven.org:8443/a.jpg", "custom port"),
        ("https://evil.example.com/a.jpg", "not allowed"),
        ("https://dl.polyhaven.org.evil.com/a.jpg", "not allowed"),
        ("https://127.0.0.1/a.jpg", "not allowed"),
    ],
)
def test_only_https_urls_on_allowlisted_hosts_are_fetched(web, tmp_path, url, match):
    with pytest.raises((protocol.InvalidArgumentsError, PermissionError), match=match):
        fetcher().download(url, tmp_path / "a.jpg", limit=100)
    assert web.requests == [] and not (tmp_path / "a.jpg").exists()


def test_the_policy_can_add_a_host_and_nothing_else(web, tmp_path):
    web.routes["https://assets.example.org/a.png"] = b"data"
    extra = net.Fetcher(policy.Policy(allow_network=True, network_hosts=("assets.example.org",)), ())
    assert extra.download("https://assets.example.org/a.png", tmp_path / "a.png", limit=100)["size"] == 4
    with pytest.raises(PermissionError, match="dl.polyhaven.org"):
        extra.download(f"{CDN}/a.png", tmp_path / "b.png", limit=100)


def test_redirects_are_followed_only_to_allowed_hosts(web, tmp_path):
    web.routes[f"{CDN}/a.jpg"] = ("redirect", "https://dl.polyhaven.org/real/a.jpg")
    web.routes["https://dl.polyhaven.org/real/a.jpg"] = b"pixels"
    assert fetcher().download(f"{CDN}/a.jpg", tmp_path / "a.jpg", limit=100)["size"] == 6
    assert (tmp_path / "a.jpg").read_bytes() == b"pixels"

    web.routes[f"{CDN}/b.jpg"] = ("redirect", "https://evil.example.com/b.jpg")
    web.requests.clear()
    with pytest.raises(PermissionError, match="evil.example.com"):
        fetcher().download(f"{CDN}/b.jpg", tmp_path / "b.jpg", limit=100)
    assert web.requests == [f"{CDN}/b.jpg"]  # the second hop was refused before it was requested
    web.routes[f"{CDN}/c.jpg"] = ("redirect", "http://dl.polyhaven.org/c.jpg")
    with pytest.raises(protocol.InvalidArgumentsError, match="Only https"):
        fetcher().download(f"{CDN}/c.jpg", tmp_path / "c.jpg", limit=100)
    web.routes[f"{CDN}/loop"] = ("redirect", f"{CDN}/loop")
    with pytest.raises(protocol.BridgeError, match="redirected more than"):
        fetcher().download(f"{CDN}/loop", tmp_path / "d.jpg", limit=100)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.jpg"]


def test_the_size_budget_holds_with_and_without_a_content_length(web, tmp_path):
    web.routes[f"{CDN}/big.jpg"] = b"x" * 5000
    with pytest.raises(protocol.BridgeError, match="budget") as sized:
        fetcher().download(f"{CDN}/big.jpg", tmp_path / "big.jpg", limit=1000)
    assert sized.value.code == "budget_exceeded"
    assert web.responses[-1].closed

    web.routes[f"{CDN}/stream.jpg"] = ("unsized", b"y" * 5000)  # no header: only counting the stream can stop it
    with pytest.raises(protocol.BridgeError, match="larger than") as streamed:
        fetcher().download(f"{CDN}/stream.jpg", tmp_path / "stream.jpg", limit=1000)
    assert streamed.value.code == "budget_exceeded"
    assert list(tmp_path.iterdir()) == []  # no file and no half-written leftover

    web.routes[f"{API}/huge"] = {"pad": "z" * 5000}
    with pytest.raises(protocol.BridgeError, match="more than"):
        fetcher().get_json(f"{API}/huge", limit=1000)
    assert fetcher(max_download_bytes=10).get_json(f"{API}/huge")["pad"]  # the file budget is not the metadata limit


def test_a_file_must_match_its_published_hashes_and_size(web, tmp_path):
    data = png_bytes()
    web.routes[f"{CDN}/a.png"] = data
    good = fetcher().download(
        f"{CDN}/a.png", tmp_path / "a.png", limit=10_000, size=len(data), md5=md5(data), sha256=sha(data)
    )
    assert good == {"size": len(data), "md5": md5(data), "sha256": sha(data)}
    for changes, text in (
        ({"md5": md5(b"other")}, "md5 check"),
        ({"sha256": sha(b"other")}, "sha256 check"),
        ({"size": len(data) + 1}, "not the"),
    ):
        with pytest.raises(protocol.BridgeError, match=text):
            fetcher().download(f"{CDN}/a.png", tmp_path / "bad.png", limit=10_000, **changes)
        assert not (tmp_path / "bad.png").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.png"]  # no partial files stay behind


def test_failures_are_reported_without_secrets(web, tmp_path):
    secret = "s3cr3t-token-value"
    web.routes[f"{CDN}/a.jpg?api_key={secret}"] = ("status", 503)
    with pytest.raises(protocol.BridgeError) as error:
        fetcher().download(f"{CDN}/a.jpg?api_key={secret}", tmp_path / "a.jpg", limit=100)
    assert error.value.retryable and "503" in str(error.value) and secret not in str(error.value)
    assert "api_key" not in str(error.value)  # the query string is dropped from messages altogether

    web.routes[f"{CDN}/gone.jpg"] = ("status", 404)
    with pytest.raises(protocol.BridgeError, match="404") as missing:
        fetcher().download(f"{CDN}/gone.jpg", tmp_path / "g.jpg", limit=100)
    assert not missing.value.retryable
    web.routes[f"{CDN}/slow.jpg"] = TimeoutError("timed out talking to host?api_key=" + secret)
    with pytest.raises(protocol.BridgeError, match="Could not reach") as slow:
        fetcher().download(f"{CDN}/slow.jpg", tmp_path / "s.jpg", limit=100)
    assert slow.value.retryable and secret not in str(slow.value)


def test_redaction_removes_anything_shaped_like_a_credential():
    text = "GET https://x.org/a?key=ABC123&token=T0K3N&size=3 with Authorization: Bearer abcdef123456 and Cookie: s=1"
    clean = net.redact(text)
    for secret in ("ABC123", "T0K3N", "abcdef123456", "s=1"):
        assert secret not in clean
    assert "size=3" in clean
    assert net.label("https://u:p@host.org/a/b.jpg?x=1#frag") == "https://host.org/a/b.jpg"


def test_a_slow_download_is_stopped(web, tmp_path, monkeypatch):
    web.routes[f"{CDN}/a.jpg"] = b"a" * 200_000
    clock = iter(range(0, 10_000, 1000))
    monkeypatch.setattr(net.time, "monotonic", lambda: next(clock))
    with pytest.raises(protocol.BridgeError, match="took too long"):
        fetcher(download_timeout=5).download(f"{CDN}/a.jpg", tmp_path / "a.jpg", limit=10**9)
    assert list(tmp_path.iterdir()) == []


def test_json_answers_must_be_json(web):
    web.routes[f"{API}/x"] = b"<html>not json</html>"
    with pytest.raises(protocol.BridgeError, match="did not answer with JSON"):
        fetcher().get_json(f"{API}/x")


# -- archives ----------------------------------------------------------------------------


def make_zip(path: Path, members: dict[str, bytes], **info) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in members.items():
            entry = zipfile.ZipInfo(name)
            entry.compress_type = zipfile.ZIP_DEFLATED
            for key, value in info.get(name, {}).items():
                setattr(entry, key, value)
            bundle.writestr(entry, data)
    return path


def extract(zipped, tmp_path, wanted, **limits):
    settings = {"suffixes": (".png", ".jpg"), "max_total": 10**6, "max_member": 10**6, **limits}
    return archive.extract(zipped, tmp_path / "out", wanted, **settings)


def test_an_archive_yields_only_the_members_asked_for(tmp_path):
    zipped = make_zip(
        tmp_path / "a.zip", {"maps/c.png": png_bytes(), "maps/r.png": png_bytes(rgb=(9, 9, 9)), "z/other.jpg": b"x"}
    )
    written = extract(zipped, tmp_path, {"base_color": "maps/c.png"})
    assert list(written) == ["base_color"] and written["base_color"].read_bytes() == png_bytes()
    assert sorted(p.name for p in (tmp_path / "out").rglob("*") if p.is_file()) == ["c.png"]


@pytest.mark.parametrize(
    ("name", "match"),
    [
        ("../evil.png", "climbs out"),
        ("a/../../evil.png", "climbs out"),
        ("..\\evil.png", "climbs out"),
        ("/etc/evil.png", "absolute"),
        ("\\evil.png", "absolute"),
        ("C:\\evil.png", "absolute"),
        ("c:evil.png", "absolute"),
        ("run.py", "not an allowed file type"),
        ("tool.exe", "not an allowed file type"),
        ("scene.blend", "not an allowed file type"),
        ("noext", "not an allowed file type"),
    ],
)
def test_an_archive_with_one_unsafe_entry_is_refused_whole(tmp_path, name, match):
    zipped = make_zip(tmp_path / "a.zip", {"good.png": png_bytes(), name: b"payload"})
    with pytest.raises(protocol.InvalidArgumentsError, match=match):
        extract(zipped, tmp_path, {"base_color": "good.png"})
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").rglob("*"))
    assert not (tmp_path.parent / "evil.png").exists() and not (tmp_path / "evil.png").exists()


def test_links_encryption_duplicates_and_bombs_are_refused(tmp_path):
    link = make_zip(tmp_path / "l.zip", {"a.png": b"../../x"}, **{"a.png": {"external_attr": (0o120777 << 16)}})
    with pytest.raises(protocol.InvalidArgumentsError, match="symbolic link"):
        extract(link, tmp_path, {"r": "a.png"})
    device = make_zip(tmp_path / "d.zip", {"a.png": b"x"}, **{"a.png": {"external_attr": (0o060644 << 16)}})
    with pytest.raises(protocol.InvalidArgumentsError, match="not a regular file"):
        extract(device, tmp_path, {"r": "a.png"})
    locked = make_zip(tmp_path / "e.zip", {"a.png": b"x"})
    raw = bytearray(locked.read_bytes())
    raw[raw.index(b"PK\x03\x04") + 6] |= 1  # the "encrypted" bit, in the local header
    raw[raw.index(b"PK\x01\x02") + 8] |= 1  # and in the central directory, which is the one the reader trusts
    locked.write_bytes(bytes(raw))
    with pytest.raises(protocol.InvalidArgumentsError, match="encrypted"):
        extract(locked, tmp_path, {"r": "a.png"})
    twice = make_zip(tmp_path / "t.zip", {"a.png": b"1", "A.PNG": b"2"})
    with pytest.raises(protocol.InvalidArgumentsError, match="twice"):
        extract(twice, tmp_path, {"r": "a.png"})
    bomb = make_zip(tmp_path / "b.zip", {"a.png": b"\0" * 2_000_000})
    with pytest.raises(protocol.InvalidArgumentsError, match="expands more than"):
        extract(bomb, tmp_path, {"r": "a.png"}, max_member=10**7, max_total=10**8)


def test_archive_budgets_and_shape_are_enforced(tmp_path):
    many = make_zip(tmp_path / "m.zip", {f"f{i}.png": i.to_bytes(2, "big") for i in range(archive.MAX_MEMBERS + 1)})
    with pytest.raises(protocol.InvalidArgumentsError, match="entries"):
        extract(many, tmp_path, {"r": "f0.png"})
    noisy = os.urandom(5000)
    big = make_zip(tmp_path / "big.zip", {"a.png": noisy})
    with pytest.raises(protocol.InvalidArgumentsError, match="expands to"):
        extract(big, tmp_path, {"r": "a.png"}, max_member=1000)
    two = make_zip(tmp_path / "two.zip", {"a.png": noisy, "b.png": noisy})
    with pytest.raises(protocol.InvalidArgumentsError, match="budget"):
        extract(two, tmp_path, {"r": "a.png"}, max_total=6000)
    with pytest.raises(protocol.InvalidArgumentsError, match="no member 'missing.png'"):
        extract(two, tmp_path, {"r": "missing.png"})
    (tmp_path / "text.zip").write_text("not a zip")
    with pytest.raises(protocol.InvalidArgumentsError, match="not a readable zip"):
        extract(tmp_path / "text.zip", tmp_path, {"r": "a.png"})
    assert not any(p.is_file() for p in (tmp_path / "out").rglob("*")) if (tmp_path / "out").exists() else True


def test_an_understated_size_cannot_smuggle_a_large_member(tmp_path):
    zipped = make_zip(tmp_path / "a.zip", {"a.png": os.urandom(4000)})
    raw = bytearray(zipped.read_bytes())
    # Declare a smaller uncompressed size in both the local header and the central directory.
    for marker in (b"PK\x03\x04", b"PK\x01\x02"):
        at = raw.index(marker) + (22 if marker == b"PK\x03\x04" else 24)
        raw[at : at + 4] = struct.pack("<I", 100)
    zipped.write_bytes(bytes(raw))
    with pytest.raises(Exception):  # noqa: B017 - Python's zip reader or our own cap, whichever sees the lie first
        extract(zipped, tmp_path, {"r": "a.png"})
    assert not any(p.is_file() for p in (tmp_path / "out").rglob("*")) if (tmp_path / "out").exists() else True


# -- licenses and providers --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "spdx"),
    [
        ("CC0-1.0", "CC0-1.0"),
        ("cc0", "CC0-1.0"),
        (" CC0 1.0 ", "CC0-1.0"),
        ("CC-0", "CC0-1.0"),
        ("CC BY 4.0", "CC-BY-4.0"),
        ("cc_by_sa_4.0", "CC-BY-SA-4.0"),
        ("CC-BY-NC-4.0", "CC-BY-NC-4.0"),
        ("", None),
        ("   ", None),
        ("GPL-3.0", None),
        ("free to use", None),
        ("CC0-2.0", None),
        (None, None),
        (7, None),
    ],
)
def test_licenses_are_recognized_by_name_or_not_at_all(raw, spdx):
    assert providers.normalize_license(raw) == spdx


def polyhaven_data(files: dict[str, bytes] | None = None):
    """A small Poly Haven in the shape of its public API: listings, asset info and file trees."""
    diffuse, rough, normal, ao, disp = (png_bytes(rgb=(i, i, i)) for i in (10, 20, 30, 40, 50))
    hdr = hdr_bytes()
    exr = b"\x76\x2f\x31\x01" + b"exr-data" * 8

    def entry(url, data):
        return {"url": url, "size": len(data), "md5": md5(data)}

    sets = {
        "Diffuse": diffuse,
        "Rough": rough,
        "nor_gl": normal,
        "AO": ao,
        "Displacement": disp,
    }
    names = {"Diffuse": "diffuse", "Rough": "rough", "nor_gl": "nor_gl", "AO": "ao", "Displacement": "displacement"}
    routes: dict = {
        f"{API}/assets?t=textures": {
            "brick_wall_001": {
                "type": 1,
                "name": "Brick Wall 001",
                "tags": ["red", "rough", "industrial"],
                "categories": ["brick", "wall"],
                "category": "Brick & Block",
                "authors": {"Rob Tuytel": "Processing"},
                "max_resolution": [8192, 8192],
                "thumbnail_url": "https://cdn.polyhaven.com/asset_img/thumbs/brick_wall_001.png",
                "download_count": 100,
            },
            "rock_wall_08": {
                "type": 1,
                "name": "Rock Wall 08",
                "tags": ["rock", "grey"],
                "categories": ["rock", "wall"],
                "authors": {"Rob Tuytel": "Processing"},
                "download_count": 500,
            },
            "wood_floor": {"type": 1, "name": "Wood Floor", "tags": ["wood"], "authors": {}, "download_count": 900},
        },
        f"{API}/assets?t=hdris": {
            "kloppenheim_06": {
                "type": 0,
                "name": "Kloppenheim 06",
                "tags": ["sunset", "clear"],
                "category": "Skies/Clear",
                "authors": {"Greg Zaal": "photography"},
                "download_count": 700,
            }
        },
        f"{API}/info/brick_wall_001": {
            "type": 1,
            "name": "Brick Wall 001",
            "authors": {"Rob Tuytel": "Processing", "Dimitrios Savva": "Photography"},
            "dimensions": [3000, 3000],
        },
        f"{API}/info/kloppenheim_06": {"type": 0, "name": "Kloppenheim 06", "authors": {"Greg Zaal": "photography"}},
        f"{API}/info/old_crate": {"type": 2, "name": "Old Crate", "authors": {"A": "x"}},
        f"{API}/files/old_crate": {
            "gltf": {"1k": {"gltf": {"url": f"{CDN}/Models/old_crate.gltf", "size": 1, "md5": md5(b"")}}}
        },
    }
    tree: dict = {
        "arm": {"1k": {"jpg": entry(f"{CDN}/arm.jpg", b"arm")}},
        "blend": {"1k": {"blend": entry(f"{CDN}/x.blend", b"b")}},
    }
    for source, data in sets.items():
        tree[source] = {}
        for resolution in ("1k", "2k"):
            tree[source][resolution] = {
                "jpg": entry(
                    f"{CDN}/Textures/jpg/{resolution}/brick_wall_001/brick_wall_001_{names[source]}_{resolution}.jpg",
                    data,
                ),
                "png": entry(
                    f"{CDN}/Textures/png/{resolution}/brick_wall_001/brick_wall_001_{names[source]}_{resolution}.png",
                    data,
                ),
            }
            for kind in ("jpg", "png"):
                routes[tree[source][resolution][kind]["url"]] = data
    routes[f"{API}/files/brick_wall_001"] = tree
    hdri_tree = {
        "hdri": {
            "1k": {
                "hdr": entry(f"{CDN}/HDRIs/hdr/1k/kloppenheim_06_1k.hdr", hdr),
                "exr": entry(f"{CDN}/HDRIs/exr/1k/kloppenheim_06_1k.exr", exr),
            }
        }
    }
    routes[f"{API}/files/kloppenheim_06"] = hdri_tree
    routes[f"{CDN}/HDRIs/hdr/1k/kloppenheim_06_1k.hdr"] = hdr
    routes[f"{CDN}/HDRIs/exr/1k/kloppenheim_06_1k.exr"] = exr
    routes.update(files or {})
    return routes


def test_polyhaven_search_ranks_by_the_words_asked_for_and_downloads_nothing(web):
    web.routes.update(polyhaven_data())
    found = acquire.find(
        ONLINE, ANY_PATH, provider="polyhaven", query="red brick", asset_type="texture", manifest=None, limit=5
    )
    assert [c["id"] for c in found["candidates"]] == ["brick_wall_001"]
    brick = found["candidates"][0]
    assert brick["license"] == "CC0-1.0" and brick["license_id"] == "CC0-1.0" and brick["acquirable"]
    assert brick["authors"] == ["Rob Tuytel"] and brick["source_url"] == "https://polyhaven.com/a/brick_wall_001"
    assert brick["preview_url"].startswith("https://cdn.polyhaven.com/") and brick["attribution_required"] is False
    assert "Nothing was downloaded" in found["notes"][-1]
    assert all(url.startswith(API) for url in web.requests)  # the thumbnail is named, never fetched

    web.requests.clear()
    wall = acquire.find(
        ONLINE, ANY_PATH, provider="polyhaven", query="wall", asset_type="texture", manifest=None, limit=5
    )
    assert [c["id"] for c in wall["candidates"]] == ["rock_wall_08", "brick_wall_001"]  # more downloads first on a tie
    assert web.requests == []  # the listing is kept for ten minutes
    sky = acquire.find(
        ONLINE, ANY_PATH, provider="polyhaven", query="sunset", asset_type="hdri", manifest=None, limit=5
    )
    assert [c["id"] for c in sky["candidates"]] == ["kloppenheim_06"] and sky["candidates"][0]["type"] == "hdri"
    assert (
        acquire.find(
            ONLINE, ANY_PATH, provider="polyhaven", query="nothing like it", asset_type=None, manifest=None, limit=5
        )["candidates"]
        == []
    )


def test_polyhaven_models_are_listed_as_unsupported_not_downloaded(web):
    web.routes.update(polyhaven_data())
    found = acquire.find(
        ONLINE, ANY_PATH, provider="polyhaven", query="crate", asset_type="model", manifest=None, limit=5
    )
    assert found["candidates"] == [] and "multi-file" in found["notes"][0]
    with pytest.raises(protocol.UnsupportedError, match="multi-file"):
        providers.PolyHaven().resolve(fetcher(), "old_crate", "1k", None)


def test_polyhaven_texture_sets_map_to_material_roles(web):
    web.routes.update(polyhaven_data())
    resolved = providers.PolyHaven().resolve(fetcher(), "brick_wall_001", "2k", None)
    roles = {spec.role: spec for spec in resolved.files}
    assert sorted(roles) == ["ao", "base_color", "height", "normal", "roughness"]  # arm and blend are not used
    assert roles["normal"].url.endswith("nor_gl_2k.jpg") and roles["base_color"].name == "brick_wall_001_diffuse_2k.jpg"
    assert all(spec.md5 and spec.size for spec in resolved.files) and resolved.format == "jpg"
    assert resolved.extra == {"real_world_size_m": [3.0, 3.0]}
    assert resolved.authors == ["Dimitrios Savva", "Rob Tuytel"] and resolved.license == "CC0-1.0"
    png = providers.PolyHaven().resolve(fetcher(), "brick_wall_001", "1k", "png")
    assert {spec.name.rsplit(".", 1)[1] for spec in png.files} == {"png"}
    with pytest.raises(protocol.InvalidArgumentsError, match="No 4k version; choose from 1k, 2k"):
        providers.PolyHaven().resolve(fetcher(), "brick_wall_001", "4k", None)
    with pytest.raises(protocol.InvalidArgumentsError, match="jpg or png"):
        providers.PolyHaven().resolve(fetcher(), "brick_wall_001", "1k", "exr")


def test_polyhaven_hdris_default_to_hdr_and_can_be_exr(web):
    web.routes.update(polyhaven_data())
    hdr = providers.PolyHaven().resolve(fetcher(), "kloppenheim_06", "1k", None)
    assert [(s.role, s.name) for s in hdr.files] == [("file", "kloppenheim_06_1k.hdr")] and hdr.kind == "hdri"
    assert providers.PolyHaven().resolve(fetcher(), "kloppenheim_06", "1k", "exr").files[0].name.endswith(".exr")
    with pytest.raises(protocol.InvalidArgumentsError, match="No tif file"):
        providers.PolyHaven().resolve(fetcher(), "kloppenheim_06", "1k", "tif")


def test_a_provider_cannot_send_files_to_another_host(web):
    routes = polyhaven_data()
    routes[f"{API}/files/kloppenheim_06"]["hdri"]["1k"]["hdr"]["url"] = "https://evil.example.com/x.hdr"
    web.routes.update(routes)
    with pytest.raises(protocol.InvalidArgumentsError, match="host it does not use"):
        providers.PolyHaven().resolve(fetcher(), "kloppenheim_06", "1k", "hdr")


# -- manifests ---------------------------------------------------------------------------


def make_library(root: Path, **changes) -> Path:
    """A small offline catalog: a brick texture set, a sky and a crate, with the hashes they must have."""
    files = {
        "brick/diffuse_1k.png": png_bytes(rgb=(150, 60, 50)),
        "brick/rough_1k.png": png_bytes(rgb=(200, 200, 200)),
        "brick/normal_1k.png": png_bytes(rgb=(128, 128, 255)),
        "sky/sky_1k.hdr": hdr_bytes(),
        "crate/crate.glb": b"glTF" + b"\x02\x00\x00\x00" + b"\0" * 20,
    }
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)

    def entry(name):
        return {"path": name, "sha256": sha(files[name])}

    manifest = {
        "version": 1,
        "provider": "studio-library",
        "title": "Studio library",
        "assets": [
            {
                "id": "brick_red",
                "title": "Red Brick",
                "type": "texture",
                "license": "CC0",
                "license_url": "https://example.org/license",
                "authors": ["A. Scanner"],
                "source_url": "https://example.org/brick_red",
                "tags": ["brick", "red", "wall"],
                "real_world_size_m": [2.0, 2.0],
                "variants": [
                    {
                        "resolution": "1k",
                        "format": "png",
                        "files": {
                            "base_color": entry("brick/diffuse_1k.png"),
                            "roughness": entry("brick/rough_1k.png"),
                            "normal": entry("brick/normal_1k.png"),
                        },
                    }
                ],
            },
            {
                "id": "evening_sky",
                "title": "Evening Sky",
                "type": "hdri",
                "license": "CC0-1.0",
                "authors": ["B. Photographer"],
                "source_url": "https://example.org/evening_sky",
                "tags": ["sky", "sunset"],
                "variants": [{"resolution": "1k", "format": "hdr", "files": {"file": entry("sky/sky_1k.hdr")}}],
            },
            {
                "id": "wood_crate",
                "title": "Wooden Crate",
                "type": "model",
                "license": "CC-BY-4.0",
                "authors": ["C. Modeller"],
                "source_url": "https://example.org/wood_crate",
                "attribution": "Wooden Crate by C. Modeller, CC BY 4.0",
                "tags": ["crate", "prop"],
                "variants": [{"resolution": "1k", "format": "glb", "files": {"file": entry("crate/crate.glb")}}],
            },
            {
                "id": "mystery_rock",
                "title": "Mystery Rock",
                "type": "texture",
                "license": "free for personal use",
                "source_url": "https://example.org/rock",
                "variants": [
                    {"resolution": "1k", "format": "png", "files": {"base_color": entry("brick/diffuse_1k.png")}}
                ],
            },
        ],
    }
    manifest.update(changes)
    path = root / "manifest.json"
    path.write_text(json.dumps(manifest))
    return path


@pytest.fixture
def catalog(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    return root, make_library(root)


def run_acquire(registry, library_manifest, configured=None, **changes):
    arguments = {
        "resource_id": "brick",
        "provider": "manifest",
        "asset": "brick_red",
        "resolution": "1k",
        "fmt": None,
        "accept_license": "CC0-1.0",
        "manifest": str(library_manifest),
        **changes,
    }
    return acquire.acquire(registry, ANY_PATH, configured or policy.Policy(), **arguments)


def test_an_offline_manifest_lists_assets_with_their_license_state(catalog, web):
    root, manifest = catalog
    found = acquire.find(
        policy.Policy(), ANY_PATH, provider="manifest", query=None, asset_type=None, manifest=str(manifest), limit=10
    )
    state = {c["id"]: (c["license_id"], c["acquirable"], c.get("offline")) for c in found["candidates"]}
    assert state == {
        "brick_red": ("CC0-1.0", True, True),
        "evening_sky": ("CC0-1.0", True, True),
        "wood_crate": ("CC-BY-4.0", False, True),  # recognized, but the default policy allows only CC0
        "mystery_rock": (None, False, True),  # an unknown license is never acquirable
    }
    reasons = {c["id"]: c.get("reason", "") for c in found["candidates"]}
    assert "not in allowed_licenses" in reasons["wood_crate"] and "unknown" in reasons["mystery_rock"]
    assert web.requests == []
    only = acquire.find(
        policy.Policy(), ANY_PATH, provider="manifest", query="sky", asset_type="hdri", manifest=str(manifest), limit=10
    )
    assert [c["id"] for c in only["candidates"]] == ["evening_sky"]


def test_acquiring_a_texture_set_registers_a_verified_resource_with_provenance(catalog, registry, web):
    root, manifest = catalog
    result = run_acquire(registry, manifest)
    assert result["resource"] == "brick@1" and result["kind"] == "material" and result["source"] == "offline"
    assert result["bytes_downloaded"] == 0 and result["reused"] is False and web.requests == []
    assert sorted(result["files"]) == ["base_color", "normal", "roughness"]
    for role, name in (("base_color", "diffuse_1k.png"), ("normal", "normal_1k.png")):
        entry = result["files"][role]
        assert Path(entry["path"]).is_file() and entry["project_path"].startswith("resources/brick/")
        assert entry["sha256"] == sha((root / "brick" / name).read_bytes()) == sha(Path(entry["path"]).read_bytes())
    stored = registry.get("resource", "brick")["data"]
    provenance = stored["data"]["provenance"]
    assert stored["license"] == "CC0-1.0" and stored["source"] == "https://example.org/brick_red"
    assert provenance["provider"] == "studio-library" and provenance["authors"] == ["A. Scanner"]
    assert provenance["license_url"] == "https://example.org/license" and provenance["attribution_required"] is False
    assert stored["data"]["color_spaces"] == {"base_color": "sRGB", "roughness": "non-color", "normal": "non-color"}
    assert stored["data"]["real_world_size_m"] == [2.0, 2.0] == result["real_world_size_m"]
    assert resources.check_files(registry, stored) == [] and resources.verify(registry)["ok"]
    hint = result["use_with"]
    assert hint["tool"] == "blender_material_set_texture_set"
    assert hint["arguments"]["maps"]["normal"] == {"path": result["files"]["normal"]["path"], "convention": "opengl"}
    assert hint["arguments"]["maps"]["base_color"] == result["files"]["base_color"]["path"]
    assert [t for t in registry.get("resource", "brick")["tags"]] == ["acquired", "studio-library", "texture"]


def test_an_hdri_and_a_model_register_as_single_file_resources(catalog, registry, web):
    root, manifest = catalog
    sky = run_acquire(registry, manifest, resource_id="sky", asset="evening_sky")
    assert sky["kind"] == "texture" and list(sky["files"]) == ["file"]
    assert sky["use_with"] == {
        "tool": "blender_world_set",
        "arguments": {"mode": "environment", "filepath": sky["files"]["file"]["path"]},
    }
    assert registry.get("resource", "sky")["data"]["data"]["color_spaces"] == {"file": "linear"}
    allowed = policy.Policy(allowed_licenses=("CC-BY-4.0", "CC0-1.0"))
    crate = acquire.acquire(
        registry,
        ANY_PATH,
        allowed,
        resource_id="crate",
        provider="manifest",
        asset="wood_crate",
        resolution="1k",
        fmt="glb",
        accept_license="CC-BY-4.0",
        manifest=str(manifest),
    )
    assert crate["kind"] == "mesh" and crate["use_with"]["tool"] == "blender_import_file"
    assert (
        crate["license"]["attribution_required"]
        and crate["license"]["attribution"] == "Wooden Crate by C. Modeller, CC BY 4.0"
    )
    assert any("Credit the author" in note for note in crate["notes"])


def test_the_license_must_be_known_allowed_and_accepted_by_name(catalog, registry, web):
    root, manifest = catalog
    cache = Path(registry.root) / "cache"
    with pytest.raises(protocol.InvalidArgumentsError, match="Pass accept_license: 'CC0-1.0'"):
        run_acquire(registry, manifest, accept_license=None)
    with pytest.raises(protocol.InvalidArgumentsError, match="accept_license"):
        run_acquire(registry, manifest, accept_license="CC-BY-4.0")
    for asset, accepted, match in (
        ("mystery_rock", "free for personal use", "license is unknown"),
        ("wood_crate", "CC-BY-4.0", "not in allowed_licenses"),
    ):
        with pytest.raises(protocol.BridgeError, match=match) as denied:
            run_acquire(registry, manifest, asset=asset, accept_license=accepted, fmt=None)
        assert denied.value.code == "permission_denied"
    assert registry.ids("resource") == [] and not cache.exists()  # nothing was copied or registered on the way


def test_a_tampered_or_unsafe_file_is_refused_and_leaves_nothing(catalog, registry, web):
    root, manifest = catalog
    (root / "brick" / "rough_1k.png").write_bytes(png_bytes(rgb=(1, 2, 3)))  # changed after the manifest was written
    with pytest.raises(protocol.BridgeError, match="does not match the sha256"):
        run_acquire(registry, manifest)
    assert registry.ids("resource") == []
    cached = list((Path(registry.root) / "cache").rglob("*.png"))
    assert cached == [] and not list((Path(registry.root) / "cache").rglob("*.partial"))


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda a: a["variants"][0]["files"]["base_color"].update(path="../outside.png"), "outside the manifest"),
        (lambda a: a["variants"][0]["files"]["base_color"].update(path="brick/missing.png"), "is missing"),
        (lambda a: a["variants"][0]["files"]["base_color"].pop("sha256"), "Invalid manifest|needs a sha256"),
        (lambda a: a["variants"][0]["files"]["base_color"].update(path="brick/x.blend"), "not an allowed file type"),
        (lambda a: a["variants"][0]["files"]["base_color"].update(path="brick/x.py"), "not an allowed file type"),
        (
            lambda a: a["variants"][0]["files"]["base_color"].update(url="https://a.org/x.png"),
            "exactly one of path and url",
        ),
        (
            lambda a: a["variants"][0]["files"].update(shine={"path": "brick/rough_1k.png", "sha256": "0" * 64}),
            "not a map role",
        ),
    ],
)
def test_the_manifest_cannot_reach_outside_its_folder_or_name_unsafe_files(tmp_path, registry, change, match):
    root = tmp_path / "library"
    root.mkdir()
    manifest = make_library(root)
    (root.parent / "outside.png").write_bytes(png_bytes())
    data = json.loads(manifest.read_text())
    (root / "brick" / "x.blend").write_bytes(b"BLENDER")
    (root / "brick" / "x.py").write_bytes(b"import os")
    change(data["assets"][0])
    manifest.write_text(json.dumps(data))
    with pytest.raises((protocol.InvalidArgumentsError, protocol.MissingResourceError), match=match):
        run_acquire(registry, manifest)
    assert registry.ids("resource") == []


def test_an_existing_resource_is_reused_or_refused_never_overwritten(catalog, registry, web):
    root, manifest = catalog
    first = run_acquire(registry, manifest)
    again = run_acquire(registry, manifest)
    assert again["reused"] is True and again["source"] == "project" and again["resource"] == first["resource"]
    assert registry.get("resource", "brick")["version"] == 1 and web.requests == []
    with pytest.raises(protocol.BridgeError, match="not this asset") as clash:
        run_acquire(registry, manifest, asset="evening_sky")
    assert clash.value.code == "conflict"
    Path(first["files"]["base_color"]["path"]).write_bytes(b"damaged")  # a changed managed copy is not served silently
    with pytest.raises(protocol.BridgeError, match="modified files"):
        run_acquire(registry, manifest)


def test_a_zip_archive_variant_is_extracted_safely(tmp_path, registry, web):
    root = tmp_path / "library"
    root.mkdir()
    zipped = make_zip(
        root / "wall.zip", {"wall/color.png": png_bytes(rgb=(9, 9, 9)), "wall/rough.png": png_bytes(rgb=(8, 8, 8))}
    )
    base = {
        "version": 1,
        "provider": "zips",
        "assets": [
            {
                "id": "zip_wall",
                "title": "Zip Wall",
                "type": "texture",
                "license": "CC0-1.0",
                "source_url": "https://example.org/zip_wall",
                "variants": [
                    {
                        "resolution": "1k",
                        "format": "png",
                        "archive": {"path": "wall.zip", "sha256": sha(zipped.read_bytes())},
                        "files": {
                            "base_color": {"member": "wall/color.png"},
                            "roughness": {"member": "wall/rough.png"},
                        },
                    }
                ],
            }
        ],
    }
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(base))
    result = run_acquire(registry, manifest, asset="zip_wall", resource_id="zipwall")
    assert sorted(result["files"]) == ["base_color", "roughness"]
    assert Path(result["files"]["base_color"]["path"]).read_bytes() == png_bytes(rgb=(9, 9, 9))
    cache = Path(registry.root) / "cache"
    assert not list(cache.rglob("bundle.zip")) and not list(cache.rglob(".archive-*"))  # the archive itself is not kept

    evil = make_zip(root / "evil.zip", {"ok/color.png": png_bytes(), "../../escape.png": png_bytes()})
    base["assets"][0]["variants"][0]["archive"] = {"path": "evil.zip", "sha256": sha(evil.read_bytes())}
    base["assets"][0]["variants"][0]["files"] = {"base_color": {"member": "ok/color.png"}}
    manifest.write_text(json.dumps(base))
    with pytest.raises(protocol.InvalidArgumentsError, match="climbs out"):
        run_acquire(registry, manifest, asset="zip_wall", resource_id="evilwall")
    assert not (root.parent / "escape.png").exists() and not (tmp_path / "escape.png").exists()
    assert "evilwall" not in registry.ids("resource")
    wrong = {"path": "evil.zip", "sha256": "0" * 64}
    base["assets"][0]["variants"][0]["archive"] = wrong
    manifest.write_text(json.dumps(base))
    with pytest.raises(protocol.BridgeError, match="sha256"):
        run_acquire(registry, manifest, asset="zip_wall", resource_id="wrongwall")


def test_the_download_budget_applies_to_local_files_and_archives(catalog, registry):
    root, manifest = catalog
    with pytest.raises(protocol.BridgeError, match="budget") as budget:
        run_acquire(registry, manifest, configured=policy.Policy(max_download_bytes=40))
    assert budget.value.code == "budget_exceeded" and registry.ids("resource") == []
    assert not list((Path(registry.root) / "cache").rglob("*.png"))


def test_manifest_requests_are_validated_before_anything_is_read(catalog, registry):
    root, manifest = catalog
    for changes, match in (
        ({"asset": "Brick Red"}, "'asset'"),
        ({"resolution": "huge"}, "'resolution'"),
        ({"fmt": "PNG!"}, "'format'"),
        ({"manifest": "relative.json"}, "absolute path"),
        ({"manifest": None}, "absolute path"),
        ({"provider": "somewhere"}, "provider must be one of"),
        ({"asset": "nothing_here"}, "no asset"),
        ({"fmt": "jpg"}, "No such variant"),
    ):
        with pytest.raises((protocol.InvalidArgumentsError, protocol.MissingResourceError), match=match):
            run_acquire(registry, manifest, **changes)
    (root / "bad.json").write_text("{not json")
    with pytest.raises(protocol.InvalidArgumentsError, match="not valid JSON"):
        run_acquire(registry, root / "bad.json")
    (root / "empty.json").write_text(json.dumps({"version": 2, "provider": "x", "assets": []}))
    with pytest.raises(protocol.InvalidArgumentsError, match="Invalid manifest"):
        run_acquire(registry, root / "empty.json")
    dup = json.loads(manifest.read_text())
    dup["assets"].append(dup["assets"][0])
    (root / "dup.json").write_text(json.dumps(dup))
    with pytest.raises(protocol.InvalidArgumentsError, match="repeats an asset id"):
        run_acquire(registry, root / "dup.json")
    assert registry.ids("resource") == []


# -- network acquisition through a fake Poly Haven --------------------------------------


def poly_acquire(registry, configured=ONLINE, **changes):
    arguments = {
        "resource_id": "brick",
        "provider": "polyhaven",
        "asset": "brick_wall_001",
        "resolution": "1k",
        "fmt": None,
        "accept_license": "CC0-1.0",
        "manifest": None,
        **changes,
    }
    return acquire.acquire(registry, ANY_PATH, configured, **arguments)


def test_polyhaven_needs_the_network_switch_and_asks_nothing_without_it(registry, web):
    web.routes.update(polyhaven_data())
    with pytest.raises(PermissionError, match="Network access is off"):
        poly_acquire(registry, configured=policy.Policy())
    with pytest.raises(PermissionError, match="Network access is off"):
        acquire.find(
            policy.Policy(), ANY_PATH, provider="polyhaven", query="brick", asset_type=None, manifest=None, limit=3
        )
    assert web.requests == [] and registry.ids("resource") == []
    assert not (Path(registry.root) / "cache").exists()


def test_a_polyhaven_texture_set_is_downloaded_verified_cached_and_registered(registry, web):
    web.routes.update(polyhaven_data())
    result = poly_acquire(registry)
    assert result["source"] == "network" and result["resource"] == "brick@1" and not result["reused"]
    assert sorted(result["files"]) == ["ao", "base_color", "height", "normal", "roughness"]
    assert result["bytes_downloaded"] == sum(entry["size"] for entry in result["files"].values())
    assert {url.split("/")[2] for url in web.requests} == {
        "api.polyhaven.com",
        "dl.polyhaven.org",
    }  # nothing else was asked
    assert all(r.closed for r in web.responses)
    stored = registry.get("resource", "brick")["data"]
    provenance = stored["data"]["provenance"]
    assert provenance["provider"] == "polyhaven" and provenance["license"] == "CC0-1.0"
    assert provenance["authors"] == ["Dimitrios Savva", "Rob Tuytel"] and "Poly Haven" in provenance["attribution"]
    assert provenance["source_url"] == "https://polyhaven.com/a/brick_wall_001" and stored["data"][
        "real_world_size_m"
    ] == [3.0, 3.0]
    tree = polyhaven_data()[f"{API}/files/brick_wall_001"]
    served = {"base_color": "Diffuse", "roughness": "Rough", "normal": "nor_gl", "ao": "AO", "height": "Displacement"}
    for role, entry in result["files"].items():
        assert Path(entry["path"]).read_bytes() == web.routes[tree[served[role]]["1k"]["jpg"]["url"]]
    assert resources.verify(registry)["ok"]


def test_a_repeat_request_needs_no_network_and_neither_does_a_surviving_cache(registry, web):
    web.routes.update(polyhaven_data())
    poly_acquire(registry)
    web.requests.clear()
    again = poly_acquire(registry, configured=policy.Policy())  # the network may even be switched off by now
    assert again["reused"] and again["source"] == "project" and web.requests == []

    registry.archive("resource", "brick")
    library.delete(registry, "resource", "brick")  # the managed copies go too; only the download cache is left
    assert not (Path(registry.root) / "resources" / "brick").exists()
    revived = poly_acquire(registry, configured=policy.Policy())
    assert revived["source"] == "cache" and revived["bytes_downloaded"] == 0 and web.requests == []
    assert revived["files"]["normal"]["sha256"] == again["files"]["normal"]["sha256"]
    with pytest.raises(
        protocol.InvalidArgumentsError, match="accept_license"
    ):  # the cache does not skip the acceptance
        poly_acquire(registry, resource_id="other", configured=policy.Policy(), accept_license=None)


def test_a_cache_with_a_damaged_file_is_downloaded_again(registry, web):
    web.routes.update(polyhaven_data())
    first = poly_acquire(registry)
    registry.archive("resource", "brick")
    library.delete(registry, "resource", "brick")
    cached = next((Path(registry.root) / "cache").rglob("*_diffuse_1k.jpg"))
    cached.write_bytes(b"bit rot")
    web.requests.clear()
    again = poly_acquire(registry)
    assert again["source"] == "network" and web.requests  # the damage was noticed, not served
    assert again["files"]["base_color"]["sha256"] == first["files"]["base_color"]["sha256"]


def test_a_failed_download_leaves_no_files_and_no_resource(registry, web):
    routes = polyhaven_data()
    web.routes.update(routes)
    broken = routes[f"{API}/files/brick_wall_001"]["nor_gl"]["1k"]["jpg"]["url"]
    web.routes[broken] = ("status", 500)
    with pytest.raises(protocol.BridgeError, match="500") as failed:
        poly_acquire(registry)
    assert failed.value.retryable and registry.ids("resource") == []
    cache = Path(registry.root) / "cache"
    assert not [p for p in cache.rglob("*") if p.is_file()]  # the maps that did arrive were removed

    web.routes[broken] = png_bytes(rgb=(77, 77, 77))  # served bytes that are not what the provider lists
    with pytest.raises(protocol.BridgeError, match="md5 check"):
        poly_acquire(registry)
    assert not [p for p in cache.rglob("*") if p.is_file()] and registry.ids("resource") == []


def test_the_size_budget_and_redirects_stop_a_polyhaven_download(registry, web):
    web.routes.update(polyhaven_data())
    with pytest.raises(protocol.BridgeError, match="budget") as budget:
        poly_acquire(registry, configured=policy.Policy(allow_network=True, max_download_bytes=300))
    assert budget.value.code == "budget_exceeded" and registry.ids("resource") == []
    target = polyhaven_data()[f"{API}/files/brick_wall_001"]["Diffuse"]["1k"]["jpg"]["url"]
    web.routes[target] = ("redirect", "https://evil.example.com/steal.jpg")
    with pytest.raises(PermissionError, match="evil.example.com"):
        poly_acquire(registry)
    assert "https://evil.example.com/steal.jpg" not in web.requests and registry.ids("resource") == []


def test_a_file_without_a_published_hash_is_never_used(registry, web):
    routes = polyhaven_data()
    del routes[f"{API}/files/kloppenheim_06"]["hdri"]["1k"]["hdr"]["md5"]
    web.routes.update(routes)
    with pytest.raises(protocol.InvalidArgumentsError, match="no published hash"):
        poly_acquire(registry, resource_id="sky", asset="kloppenheim_06")
    assert registry.ids("resource") == [] and not [p for p in (Path(registry.root) / "cache").rglob("*") if p.is_file()]
    assert not any(url.endswith(".hdr") for url in web.requests)  # refused before the file was requested


def test_a_polyhaven_hdri_registers_as_a_texture_resource(registry, web):
    web.routes.update(polyhaven_data())
    result = poly_acquire(registry, resource_id="sky", asset="kloppenheim_06")
    assert result["kind"] == "texture" and result["asset"]["format"] == "hdr" and list(result["files"]) == ["file"]
    assert result["use_with"]["tool"] == "blender_world_set"
    assert Path(result["files"]["file"]["path"]).read_bytes() == hdr_bytes()
    exr = poly_acquire(registry, resource_id="sky_exr", asset="kloppenheim_06", fmt="exr")
    assert exr["files"]["file"]["project_path"].endswith(".exr")


def test_manifest_urls_follow_the_same_rules_and_never_leak_keys(tmp_path, registry, web):
    root = tmp_path / "library"
    root.mkdir()
    data = png_bytes(rgb=(33, 44, 55))
    manifest = root / "manifest.json"
    secret = "k3y-9f8e7d"
    base = {
        "version": 1,
        "provider": "hosted",
        "assets": [
            {
                "id": "hosted_wall",
                "title": "Hosted Wall",
                "type": "texture",
                "license": "CC0-1.0",
                "source_url": "https://assets.example.org/a/hosted_wall",
                "variants": [
                    {
                        "resolution": "1k",
                        "format": "png",
                        "files": {
                            "base_color": {
                                "url": f"https://assets.example.org/wall.png?api_key={secret}",
                                "sha256": sha(data),
                                "size": len(data),
                            }
                        },
                    }
                ],
            }
        ],
    }
    manifest.write_text(json.dumps(base))
    web.routes[f"https://assets.example.org/wall.png?api_key={secret}"] = data
    off = policy.Policy()
    with pytest.raises(PermissionError, match="Network access is off"):
        run_acquire(registry, manifest, asset="hosted_wall", configured=off)
    no_host = policy.Policy(allow_network=True)
    with pytest.raises(PermissionError, match="assets.example.org' is not allowed") as refused:
        run_acquire(registry, manifest, asset="hosted_wall", configured=no_host)
    assert secret not in str(refused.value) and web.requests == []

    allowed = policy.Policy(allow_network=True, network_hosts=("assets.example.org",))
    result = run_acquire(registry, manifest, asset="hosted_wall", configured=allowed)
    assert result["source"] == "network" and result["bytes_downloaded"] == len(data)
    assert secret not in json.dumps(result) and secret not in json.dumps(registry.get("resource", "brick")["data"])
    base["assets"][0]["variants"][0]["files"]["base_color"]["sha256"] = "1" * 64
    manifest.write_text(json.dumps(base))
    with pytest.raises(protocol.BridgeError, match="sha256 check") as bad:
        run_acquire(registry, manifest, asset="hosted_wall", resource_id="other", configured=allowed)
    assert secret not in str(bad.value)


# -- through the MCP tool ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_library_tool_finds_and_acquires_under_the_policy(client, catalog, tmp_path, web):
    root, manifest = catalog
    web.routes.update(polyhaven_data())
    project = str(tmp_path / "game")
    Registry.create(Path(project), "Game")
    options = {"provider": "manifest", "manifest": str(manifest)}
    async with client() as call:
        found = await call("library", action="find", query="brick", data=options)
        assert [c["id"] for c in found["candidates"]] == ["brick_red"] and found["candidates"][0]["acquirable"]
        offline = await call("library", action="find", query="brick", data={"provider": "polyhaven"})
        assert offline["error"]["code"] == "permission_denied" and web.requests == []  # the default policy is offline

        for arguments, code in (
            (
                {"action": "acquire", "data": {**options, "asset": "brick_red", "accept_license": "CC0-1.0"}},
                "invalid_arguments",
            ),
            ({"action": "acquire", "id": "brick", "data": options}, "invalid_arguments"),
            (
                {
                    "action": "acquire",
                    "id": "brick",
                    "data": {**options, "asset": "brick_red", "accept_license": "CC0-1.0", "surprise": 1},
                },
                "invalid_arguments",
            ),
            ({"action": "find", "data": {"provider": "manifest"}}, "invalid_arguments"),
        ):
            assert (await call("library", **arguments))["error"]["code"] == code, arguments
        got = await call(
            "library", action="acquire", id="brick", data={**options, "asset": "brick_red", "accept_license": "CC0-1.0"}
        )
        assert got["resource"] == "brick@1" and got["source"] == "offline"
        assert (await call("library", action="get", kind="resource", id="brick"))["data"]["data"]["provenance"][
            "asset"
        ] == "brick_red"
        assert (await call("library", action="verify"))["ok"] is True


@pytest.mark.asyncio
async def test_the_network_switch_and_roots_come_from_the_policy_file(client, catalog, tmp_path, web):
    root, manifest = catalog
    web.routes.update(polyhaven_data())
    Registry.create(tmp_path / "game", "Game")
    online = {"allow_network": True, "output_roots": [str(tmp_path)]}
    async with client(configured=online) as call:
        found = await call(
            "library", action="find", query="brick", data={"provider": "polyhaven", "asset_type": "texture"}
        )
        assert [c["id"] for c in found["candidates"]] == ["brick_wall_001"]
        got = await call(
            "library",
            action="acquire",
            id="wall",
            data={"provider": "polyhaven", "asset": "brick_wall_001", "accept_license": "CC0-1.0"},
        )
        assert got["source"] == "network" and got["resource"] == "wall@1"
        outside = tmp_path.parent / "elsewhere.json"
        outside.write_text("{}")
        denied = await call("library", action="find", data={"provider": "manifest", "manifest": str(outside)})
        assert denied["error"]["code"] == "permission_denied"

    read_only = {"allowed_commands": ["pipeline.read"], "allow_network": True, "output_roots": [str(tmp_path)]}
    async with client(configured=read_only) as call:
        assert (await call("library", action="find", data={"provider": "manifest", "manifest": str(manifest)}))[
            "candidates"
        ]
        blocked = await call(
            "library",
            action="acquire",
            id="x",
            data={"provider": "manifest", "manifest": str(manifest), "asset": "brick_red", "accept_license": "CC0-1.0"},
        )
        assert blocked["error"]["code"] == "permission_denied"
        assert "x" not in Registry(tmp_path / "game").ids("resource")
