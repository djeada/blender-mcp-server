"""Provider adapters: where assets come from and what each one says about its license.

A provider answers two questions. `search` lists candidates with their license and provenance, and downloads
nothing. `resolve` names the exact files of one candidate at one resolution, with the hashes the provider
publishes. Neither writes to the project; acquisition does that, after the license check.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, ClassVar

from jsonschema import Draft202012Validator

from blender_mcp_server.pipeline import resources
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from blender_mcp_server.acquire.net import Fetcher

KINDS = ("hdri", "texture", "model")
# Only formats that cannot carry code or point at other files. .blend files can hold drivers and scripts, and a
# .gltf names external buffers and images, so neither is downloaded.
SUFFIXES: dict[str, tuple[str, ...]] = {
    "hdri": (".hdr", ".exr"),
    "texture": resources.IMAGES,
    "model": (".glb", ".fbx", ".obj", ".usd", ".usda", ".usdc", ".usdz"),
}
RESOURCE_KIND = {"hdri": "texture", "texture": "material", "model": "mesh"}
ASSET_ID = re.compile(r"^[a-z0-9][a-z0-9_]{0,79}$")
RESOLUTION = re.compile(r"^[1-9][0-9]?k$")
FORMAT = re.compile(r"^[a-z0-9]{2,5}$")
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_LIMIT = 25
LISTING_TTL = 600.0  # seconds; a listing is about a megabyte, so it is fetched once per ten minutes

# Every spelling accepted for a license, by its SPDX identifier. Anything else is an unknown license.
SPDX = (
    "CC0-1.0",
    "CC-BY-4.0",
    "CC-BY-3.0",
    "CC-BY-SA-4.0",
    "CC-BY-SA-3.0",
    "CC-BY-NC-4.0",
    "CC-BY-NC-SA-4.0",
    "CC-BY-ND-4.0",
)
_ALIASES = {"cc0": "CC0-1.0", "cc-0": "CC0-1.0", "cc0-1": "CC0-1.0", "cc0-1.0-universal": "CC0-1.0"}


def normalize_license(raw: object) -> str | None:
    """The SPDX identifier a license string means, or None when it is empty or not recognized."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    key = re.sub(r"[\s_]+", "-", raw.strip().lower())
    key = _ALIASES.get(key, key).lower()
    return next((spdx for spdx in SPDX if spdx.lower() == key), None)


@dataclass(frozen=True)
class FileSpec:
    role: str
    name: str
    url: str | None = None
    path: Path | None = None
    member: str | None = None  # the entry inside the asset's archive
    size: int | None = None
    md5: str | None = None
    sha256: str | None = None


@dataclass
class Resolved:
    provider: str
    id: str
    title: str
    kind: str
    license: str  # as the provider states it; acquisition normalizes and checks it
    license_url: str | None
    authors: list[str]
    source_url: str
    attribution: str
    resolution: str
    format: str
    files: list[FileSpec]
    archive: FileSpec | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def file_name(raw: str, allowed: tuple[str, ...]) -> str:
    """A safe local name for a file, and a refusal for a type that is not allowed.

    From a URL only the path counts: a query string may carry a credential and must never reach a file name.
    """
    if "://" in raw:
        raw = urllib.parse.urlsplit(raw).path
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", PurePosixPath(raw.replace("\\", "/")).name).lstrip(".")[-80:] or "file"
    if Path(name).suffix.lower() not in allowed:
        raise protocol.InvalidArgumentsError(f"'{name}' is not an allowed file type ({', '.join(allowed)})")
    return name


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def rank(
    query: str | None, entries: list[tuple[str, dict[str, Any]]], fields: tuple[tuple[str, int], ...]
) -> list[str]:
    """Asset ids best first: every query word must appear somewhere, and weighted fields count for more."""
    tokens = list(_words(query or ""))
    scored: list[tuple[int, int, str]] = []
    for asset_id, info in entries:
        haystacks = [(_words(" ".join(map(str, _as_list(info.get(key, ""))))), weight) for key, weight in fields]
        haystacks.append((_words(asset_id.replace("_", " ")), 3))
        points = [sum(weight for words, weight in haystacks if token in words) for token in tokens]
        score = sum(points)
        if tokens and (not all(points) or not score):
            continue
        scored.append((-score, -int(info.get("download_count", 0) or 0), asset_id))
    return [asset_id for *_, asset_id in sorted(scored)]


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, dict):
        return list(value)
    return value if isinstance(value, list) else [value]


class Provider:
    name = ""
    hosts: tuple[str, ...] = ()

    def search(self, fetcher: Fetcher, query: str | None, kind: str | None, limit: int) -> dict[str, Any]:
        raise NotImplementedError

    def resolve(self, fetcher: Fetcher, asset_id: str, resolution: str, fmt: str | None) -> Resolved:
        raise NotImplementedError


class PolyHaven(Provider):
    """Poly Haven (polyhaven.com): HDRIs, PBR texture sets and models, all published under CC0 1.0."""

    name = "polyhaven"
    hosts = ("api.polyhaven.com", "dl.polyhaven.org")
    api = "https://api.polyhaven.com"
    license_url = "https://polyhaven.com/license"
    listing_names: ClassVar[dict[str, str]] = {"hdri": "hdris", "texture": "textures", "model": "models"}
    maps: ClassVar[dict[str, str]] = {
        "Diffuse": "base_color",
        "Rough": "roughness",
        "nor_gl": "normal",  # the OpenGL convention, which is Blender's
        "AO": "ao",
        "Displacement": "height",
        "Metal": "metallic",
    }
    _listings: ClassVar[dict[str, tuple[float, dict[str, Any]]]] = {}

    def _listing(self, fetcher: Fetcher, kind: str) -> dict[str, Any]:
        cached = self._listings.get(kind)
        if cached and time.monotonic() - cached[0] < LISTING_TTL:
            return cached[1]
        listing = fetcher.get_json(f"{self.api}/assets?t={self.listing_names[kind]}")
        if not isinstance(listing, dict):
            raise protocol.BridgeError("command_failed", "Poly Haven answered with an unexpected listing")
        self._listings[kind] = (time.monotonic(), listing)
        return listing

    def search(self, fetcher: Fetcher, query: str | None, kind: str | None, limit: int) -> dict[str, Any]:
        kinds = [kind] if kind else ["texture", "hdri"]
        notes: list[str] = []
        candidates: list[dict[str, Any]] = []
        for each in kinds:
            if each == "model":
                notes.append(
                    "Poly Haven models are multi-file bundles (glTF, FBX or .blend) and are not downloaded; "
                    "use the manifest provider or blender_import_file for models"
                )
                continue
            listing = self._listing(fetcher, each)
            entries = list(listing.items())
            for asset_id in rank(query, entries, (("name", 3), ("tags", 2), ("categories", 1), ("category", 1)))[
                :limit
            ]:
                info = listing[asset_id]
                candidates.append(
                    {
                        "provider": self.name,
                        "id": asset_id,
                        "title": info.get("name", asset_id),
                        "type": each,
                        "license": "CC0-1.0",
                        "license_url": self.license_url,
                        "authors": sorted(info.get("authors", {})),
                        "source_url": f"https://polyhaven.com/a/{asset_id}",
                        "preview_url": info.get("thumbnail_url"),
                        "tags": list(info.get("tags", []))[:8],
                        "category": info.get("category"),
                        "max_resolution": info.get("max_resolution"),
                        "downloads": info.get("download_count"),
                    }
                )
        return {"candidates": candidates[:limit], "notes": notes}

    def resolve(self, fetcher: Fetcher, asset_id: str, resolution: str, fmt: str | None) -> Resolved:
        info = fetcher.get_json(f"{self.api}/info/{asset_id}")
        tree = fetcher.get_json(f"{self.api}/files/{asset_id}")
        if not isinstance(info, dict) or not isinstance(tree, dict):
            raise protocol.BridgeError("command_failed", "Poly Haven answered with unexpected asset data")
        kind = {0: "hdri", 1: "texture", 2: "model"}.get(info.get("type", -1), "")
        if kind == "model" or not kind:
            raise protocol.UnsupportedError(
                f"'{asset_id}' is a model: Poly Haven models ship as multi-file bundles, which are not downloaded"
            )
        fmt = fmt or ("hdr" if kind == "hdri" else "jpg")
        files = (
            self._hdri_files(tree, resolution, fmt) if kind == "hdri" else self._texture_files(tree, resolution, fmt)
        )
        authors = sorted(info.get("authors", {}))
        title = str(info.get("name", asset_id))
        extra: dict[str, Any] = {}
        if kind == "texture" and isinstance(info.get("dimensions"), list) and len(info["dimensions"]) == 2:
            extra["real_world_size_m"] = [round(float(value) / 1000, 4) for value in info["dimensions"]]
        return Resolved(
            provider=self.name,
            id=asset_id,
            title=title,
            kind=kind,
            license="CC0-1.0",
            license_url=self.license_url,
            authors=authors,
            source_url=f"https://polyhaven.com/a/{asset_id}",
            attribution=f"{title} by {', '.join(authors) or 'Poly Haven'}, Poly Haven (polyhaven.com), CC0 1.0",
            resolution=resolution,
            format=fmt,
            files=files,
            extra=extra,
        )

    def _spec(self, role: str, entry: Any, kind: str) -> FileSpec:
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            raise protocol.BridgeError("command_failed", f"Poly Haven listed no file for {role}")
        url = entry["url"]
        if (urllib.parse.urlsplit(url).hostname or "") not in self.hosts:
            raise protocol.InvalidArgumentsError(f"Poly Haven pointed {role} at a host it does not use")
        md5 = str(entry["md5"]).lower() if re.fullmatch(r"[0-9a-fA-F]{32}", str(entry.get("md5", ""))) else None
        size = entry.get("size") if isinstance(entry.get("size"), int) else None
        return FileSpec(role, file_name(url, SUFFIXES[kind]), url=url, size=size, md5=md5)

    def _hdri_files(self, tree: dict, resolution: str, fmt: str) -> list[FileSpec]:
        levels = tree.get("hdri", {})
        if resolution not in levels:
            raise protocol.InvalidArgumentsError(f"No {resolution} version; choose from {', '.join(sorted(levels))}")
        if fmt not in ("hdr", "exr") or fmt not in levels[resolution]:
            raise protocol.InvalidArgumentsError(
                f"No {fmt} file at {resolution}; choose from {sorted(levels[resolution])}"
            )
        return [self._spec("file", levels[resolution][fmt], "hdri")]

    def _texture_files(self, tree: dict, resolution: str, fmt: str) -> list[FileSpec]:
        if fmt not in ("jpg", "png"):
            raise protocol.InvalidArgumentsError("Texture maps come as jpg or png")
        files = []
        for source, role in self.maps.items():
            levels = tree.get(source)
            if not isinstance(levels, dict):
                continue
            if resolution not in levels:
                raise protocol.InvalidArgumentsError(
                    f"No {resolution} version; choose from {', '.join(sorted(levels, key=lambda r: int(r[:-1])))}"
                )
            if fmt in levels[resolution]:
                files.append(self._spec(role, levels[resolution][fmt], "texture"))
        if not any(spec.role == "base_color" for spec in files):
            raise protocol.InvalidArgumentsError(f"This set has no base color map as {fmt} at {resolution}")
        return files


_HASH = {"type": "string", "pattern": "^[0-9a-fA-F]{64}$"}
_FILE = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 300},
        "url": {"type": "string", "pattern": "^https://", "maxLength": 600},
        "member": {"type": "string", "minLength": 1, "maxLength": 300},
        "sha256": _HASH,
        "size": {"type": "integer", "minimum": 0},
    },
    "additionalProperties": False,
}
MANIFEST_SCHEMA = {
    "type": "object",
    "properties": {
        "version": {"const": 1},
        "provider": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,39}$"},
        "title": {"type": "string", "maxLength": 200},
        "assets": {
            "type": "array",
            "maxItems": 2000,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": ASSET_ID.pattern},
                    "title": {"type": "string", "maxLength": 200},
                    "type": {"enum": list(KINDS)},
                    "license": {"type": "string", "maxLength": 60},
                    "license_url": {"type": "string", "maxLength": 300},
                    "authors": {"type": "array", "items": {"type": "string", "maxLength": 100}, "maxItems": 16},
                    "source_url": {"type": "string", "maxLength": 300},
                    "attribution": {"type": "string", "maxLength": 400},
                    "tags": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 16},
                    "real_world_size_m": {
                        "type": "array",
                        "items": {"type": "number", "exclusiveMinimum": 0},
                        "minItems": 2,
                        "maxItems": 2,
                    },
                    "variants": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 16,
                        "items": {
                            "type": "object",
                            "properties": {
                                "resolution": {"type": "string", "pattern": RESOLUTION.pattern},
                                "format": {"type": "string", "pattern": FORMAT.pattern},
                                "archive": _FILE,
                                "files": {
                                    "type": "object",
                                    "propertyNames": {"maxLength": 24},
                                    "additionalProperties": _FILE,
                                    "minProperties": 1,
                                    "maxProperties": 16,
                                },
                            },
                            "required": ["resolution", "format", "files"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["id", "title", "type", "license", "source_url", "variants"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["version", "provider", "assets"],
    "additionalProperties": False,
}


class Manifest(Provider):
    """A catalog in a JSON file: offline by default, and the way to use a library you host or curate yourself.

    Files are local paths next to the manifest, or https URLs on hosts the policy allows. Every file carries the
    sha256 it must have. A variant may name a zip `archive`, with each file given as a `member` of it.
    """

    def __init__(self, path: Path):
        try:
            raw = path.read_bytes() if path.stat().st_size <= MAX_MANIFEST_BYTES else b""
        except OSError:
            raw = b""
        if not raw:
            raise protocol.MissingResourceError(f"No manifest at {path.name}, or it is over {MAX_MANIFEST_BYTES} bytes")
        try:
            data = json.loads(raw)
        except ValueError:
            raise protocol.InvalidArgumentsError(f"{path.name} is not valid JSON") from None
        errors = sorted(Draft202012Validator(MANIFEST_SCHEMA).iter_errors(data), key=lambda e: str(list(e.path)))
        if errors:
            where = ".".join(map(str, errors[0].path)) or "manifest"
            raise protocol.InvalidArgumentsError(f"Invalid manifest. {where}: {errors[0].message[:140]}")
        self.root = path.resolve().parent
        self.name = data["provider"]
        self.data = data
        self.assets = {item["id"]: item for item in data["assets"]}
        if len(self.assets) != len(data["assets"]):
            raise protocol.InvalidArgumentsError("The manifest repeats an asset id")

    def search(self, fetcher: Fetcher, query: str | None, kind: str | None, limit: int) -> dict[str, Any]:
        pool = [(key, item) for key, item in self.assets.items() if kind in (None, item["type"])]
        found = rank(query, pool, (("title", 3), ("tags", 2)))[:limit]
        candidates = []
        for asset_id in found:
            item = self.assets[asset_id]
            candidates.append(
                {
                    "provider": self.name,
                    "id": asset_id,
                    "title": item["title"],
                    "type": item["type"],
                    "license": item["license"],
                    "license_url": item.get("license_url"),
                    "authors": item.get("authors", []),
                    "source_url": item["source_url"],
                    "preview_url": None,
                    "tags": item.get("tags", []),
                    "variants": [{"resolution": v["resolution"], "format": v["format"]} for v in item["variants"]],
                    "offline": all(_offline(v) for v in item["variants"]),
                }
            )
        return {"candidates": candidates, "notes": []}

    def resolve(self, fetcher: Fetcher, asset_id: str, resolution: str, fmt: str | None) -> Resolved:
        item = self.assets.get(asset_id)
        if item is None:
            raise protocol.MissingResourceError(f"The manifest has no asset '{asset_id}'")
        kind = item["type"]
        matching = [v for v in item["variants"] if v["resolution"] == resolution and fmt in (None, v["format"])]
        if not matching:
            have = ", ".join(f"{v['resolution']} {v['format']}" for v in item["variants"])
            raise protocol.InvalidArgumentsError(f"No such variant of '{asset_id}'; it has {have}")
        variant = matching[0]
        archive = None
        if "archive" in variant:
            archive = self._spec("archive", variant["archive"], f"{asset_id}.zip", (".zip",))
        files = []
        for role, entry in variant["files"].items():
            if kind == "texture" and role not in resources.MAPS:
                raise protocol.InvalidArgumentsError(f"'{role}' is not a map role ({', '.join(resources.MAPS)})")
            if kind != "texture" and role != "file":
                raise protocol.InvalidArgumentsError(f"A {kind} has one file, named 'file', not '{role}'")
            if archive is not None:
                if "member" not in entry:
                    raise protocol.InvalidArgumentsError(f"{role} needs a member of the archive")
                name = file_name(entry["member"], SUFFIXES[kind])
                files.append(FileSpec(role, name, member=entry["member"], sha256=entry.get("sha256")))
            else:
                files.append(self._spec(role, entry, entry.get("path") or entry.get("url", ""), SUFFIXES[kind]))
        license_text = item["license"]
        authors = item.get("authors", [])
        extra = {"real_world_size_m": item["real_world_size_m"]} if "real_world_size_m" in item else {}
        return Resolved(
            provider=self.name,
            id=asset_id,
            title=item["title"],
            kind=kind,
            license=license_text,
            license_url=item.get("license_url"),
            authors=authors,
            source_url=item["source_url"],
            attribution=item.get("attribution")
            or f"{item['title']} by {', '.join(authors) or 'unknown author'} ({license_text})",
            resolution=resolution,
            format=variant["format"],
            files=files,
            archive=archive,
            extra=extra,
        )

    def _spec(self, role: str, entry: dict, name_from: str, allowed: tuple[str, ...]) -> FileSpec:
        if not entry.get("sha256"):
            raise protocol.InvalidArgumentsError(f"{role} needs a sha256 in the manifest: nothing unverified is used")
        if ("path" in entry) == ("url" in entry):
            raise protocol.InvalidArgumentsError(f"{role} needs exactly one of path and url")
        size = entry.get("size")
        if "url" in entry:
            return FileSpec(role, file_name(name_from, allowed), url=entry["url"], size=size, sha256=entry["sha256"])
        local = (self.root / entry["path"]).resolve()
        if not local.is_relative_to(self.root):
            raise protocol.InvalidArgumentsError(f"{role} points outside the manifest's folder")
        if not local.is_file():
            raise protocol.MissingResourceError(f"{role} is missing: {entry['path']}")
        return FileSpec(role, file_name(entry["path"], allowed), path=local, size=size, sha256=entry["sha256"])


def _offline(variant: dict) -> bool:
    """True when every file a variant needs is on disk next to the manifest."""
    entries = [variant["archive"]] if "archive" in variant else list(variant["files"].values())
    return all("path" in entry for entry in entries)


def builtin(name: str) -> Provider | None:
    return PolyHaven() if name == "polyhaven" else None
