"""Find licensed HDRIs, PBR texture sets and models, and bring them into an asset project on request.

`find` only reads a provider's catalog. `acquire` is the one step that downloads, and it checks everything it can
before it writes: that the policy allows the network, that the license is recognized and allowed and was accepted
by name, that file types and sizes are within the allowlist and budget. Downloads are verified against the hashes
the provider publishes, cached by content, and registered as ordinary project resources that keep their license
and provenance. Importing them into a scene stays with the existing tools.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.acquire import archive, net, providers
from blender_mcp_server.pipeline import library, resources
from blender_mcp_server.pipeline.store import file_digest
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    import re
    from collections.abc import Callable

    from blender_mcp_server.pipeline.store import Registry
    from blender_mcp_server.shared import policy

SIDECAR = "acquired.json"
DEFAULT_LIMIT = 10
PROVIDERS = ("polyhaven", "manifest")


def provider_for(name: str, manifest: str | None, authorize: Callable[[str], str]) -> providers.Provider:
    if name == "polyhaven":
        return providers.PolyHaven()
    if name == "manifest":
        if not manifest or not os.path.isabs(manifest):
            raise protocol.InvalidArgumentsError(
                "The manifest provider needs 'manifest': the absolute path of a JSON file"
            )
        return providers.Manifest(Path(authorize(manifest)))
    raise protocol.InvalidArgumentsError(f"provider must be one of {', '.join(PROVIDERS)}")


def _license_state(raw: object, configured: policy.Policy) -> tuple[str | None, str | None]:
    """The normalized license and, when it cannot be used, why not."""
    spdx = providers.normalize_license(raw)
    if spdx is None:
        shown = raw if isinstance(raw, str) and raw.strip() else "no license"
        return None, f"the license is unknown ({str(shown)[:60]}); only recognized licenses are used"
    if spdx not in configured.allowed_licenses:
        allowed = ", ".join(configured.allowed_licenses) or "none"
        return spdx, f"{spdx} is not in allowed_licenses ({allowed}); the policy file can add it"
    return spdx, None


def find(
    configured: policy.Policy,
    authorize: Callable[[str], str],
    *,
    provider: str,
    query: str | None,
    asset_type: str | None,
    manifest: str | None,
    limit: int,
) -> dict[str, Any]:
    """Candidates matching a query, with the license each would be acquired under. Downloads nothing."""
    if asset_type is not None and asset_type not in providers.KINDS:
        raise protocol.InvalidArgumentsError(f"asset_type must be one of {', '.join(providers.KINDS)}")
    source = provider_for(provider, manifest, authorize)
    fetcher = net.Fetcher(configured, source.hosts)
    found = source.search(fetcher, query, asset_type, max(1, min(limit, providers.MAX_LIMIT)))
    for candidate in found["candidates"]:
        spdx, problem = _license_state(candidate["license"], configured)
        candidate["license_id"] = spdx
        candidate["attribution_required"] = spdx != "CC0-1.0"
        candidate["acquirable"] = problem is None
        if problem:
            candidate["reason"] = problem
    return {
        "provider": source.name,
        "query": query,
        "candidates": found["candidates"],
        "notes": [
            *found["notes"],
            "Nothing was downloaded. Acquire one with action 'acquire', data {provider, asset, resolution, "
            "accept_license} and an 'id' for the new resource",
        ],
    }


def _cache_dir(registry: Registry, provider: str, asset: str, resolution: str, fmt: str | None) -> Path:
    return registry.path(f"cache/downloads/{provider}/{asset}/{resolution}-{fmt or 'default'}")


def _check_name(value: object, pattern: re.Pattern[str], what: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise protocol.InvalidArgumentsError(f"Give {what} as a plain string such as {pattern.pattern}")
    return value


def acquire(
    registry: Registry,
    authorize: Callable[[str], str],
    configured: policy.Policy,
    *,
    resource_id: str,
    provider: str,
    asset: str,
    resolution: str,
    fmt: str | None,
    accept_license: str | None,
    manifest: str | None,
) -> dict[str, Any]:
    """Bring one asset into the project as a resource. The only step that downloads."""
    asset = _check_name(asset, providers.ASSET_ID, "'asset'")
    resolution = _check_name(resolution, providers.RESOLUTION, "'resolution'")
    if fmt is not None:
        fmt = _check_name(fmt, providers.FORMAT, "'format'")
    source = provider_for(provider, manifest, authorize)
    identity = {"provider": source.name, "asset": asset, "resolution": resolution}

    held = _held(registry, resource_id, identity, fmt, configured)
    if held is not None:
        return held

    directory = _cache_dir(registry, source.name, asset, resolution, fmt)
    cached = None if provider == "manifest" else _read_sidecar(directory, configured)
    if cached is not None:
        resolved, files, origin = cached
        _require_accepted(resolved["license"], accept_license, configured)
        downloaded = 0
    else:
        fetcher = net.Fetcher(configured, source.hosts)
        resolved_asset = source.resolve(fetcher, asset, resolution, fmt)
        _require_accepted(resolved_asset.license, accept_license, configured)
        files, downloaded = _fetch(resolved_asset, directory, fetcher, configured)
        resolved = _provenance(resolved_asset)
        _write_sidecar(directory, resolved, files)
        remote = any(spec.url for spec in resolved_asset.files) or bool(
            resolved_asset.archive and resolved_asset.archive.url
        )
        origin = "network" if remote else "offline"
    return _register(registry, authorize, resource_id, resolved, files, origin, downloaded, directory)


def _held(
    registry: Registry, resource_id: str, identity: dict[str, str], fmt: str | None, configured: policy.Policy
) -> dict[str, Any] | None:
    """The resource already in the project, when it is this asset; a conflict when the name is taken otherwise."""
    if resource_id not in registry.ids("resource"):
        return None
    record = registry.get("resource", resource_id)
    held = record["data"].get("data", {}).get("provenance", {})
    same = all(held.get(key) == value for key, value in identity.items()) and fmt in (None, held.get("format"))
    if not same:
        raise protocol.BridgeError(
            "conflict", f"A resource named '{resource_id}' already exists and is not this asset; choose another id"
        )
    problems = resources.check_files(registry, record["data"])
    _, why = _license_state(held.get("license"), configured)
    if problems or why:
        raise protocol.BridgeError(
            "conflict",
            f"Resource '{resource_id}' is this asset but cannot be used as it is: "
            f"{why or problems[0]['problem'] + ' files; run verify'}",
        )
    return _summary(registry, resource_id, record["version"], record["data"], "project", 0, reused=True)


def _require_accepted(raw_license: str, accepted: str | None, configured: policy.Policy) -> None:
    spdx, problem = _license_state(raw_license, configured)
    if problem:
        raise protocol.BridgeError("permission_denied", f"Not acquired: {problem}")
    if accepted != spdx:
        raise protocol.InvalidArgumentsError(
            f"This asset is licensed {spdx}. Pass accept_license: '{spdx}' to confirm you have seen the license "
            "(action 'find' lists it, with its license_url)"
        )


def _provenance(asset: providers.Resolved) -> dict[str, Any]:
    spdx = providers.normalize_license(asset.license)
    return {
        "provider": asset.provider,
        "asset": asset.id,
        "title": asset.title,
        "type": asset.kind,
        "resolution": asset.resolution,
        "format": asset.format,
        "license": spdx,
        "license_url": asset.license_url,
        "authors": asset.authors,
        "source_url": asset.source_url,
        "attribution": asset.attribution,
        "attribution_required": spdx != "CC0-1.0",
        "acquired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        **asset.extra,
    }


def _copy_verified(source: Path, target: Path, sha256: str, limit: int) -> dict[str, Any]:
    """Copy a local file into the cache, keeping it only if it is the file the manifest names."""
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(f".{uuid.uuid4().hex}.partial")
    digest, total = hashlib.sha256(), 0
    try:
        with source.open("rb") as src, staged.open("wb") as out:
            while chunk := src.read(net.CHUNK):
                total += len(chunk)
                if total > limit:
                    raise protocol.BridgeError(
                        "budget_exceeded", f"{source.name} is larger than the {limit} byte budget"
                    )
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != sha256.lower():
            raise protocol.BridgeError("command_failed", f"{source.name} does not match the sha256 in the manifest")
        os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    return {"size": total, "sha256": digest.hexdigest()}


def _fetch(
    asset: providers.Resolved, directory: Path, fetcher: net.Fetcher, configured: policy.Policy
) -> tuple[dict[str, dict[str, Any]], int]:
    """Download or copy every file of an asset into the cache. Removes what it wrote if anything fails."""
    names = [spec.name for spec in asset.files]
    if len(set(names)) != len(names):
        raise protocol.InvalidArgumentsError("Two files of this asset would have the same name")
    budget = configured.max_download_bytes
    listed = sum(spec.size or 0 for spec in ([asset.archive] if asset.archive else asset.files))
    if listed > budget:
        raise protocol.BridgeError("budget_exceeded", f"The files total {listed} bytes; the budget is {budget}")
    for spec in asset.files:
        if not (spec.md5 or spec.sha256) and asset.archive is None:
            raise protocol.InvalidArgumentsError(
                f"{spec.role} has no published hash to verify; nothing unverified is used"
            )

    directory.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    stored: dict[str, dict[str, Any]] = {}
    remaining = budget
    try:
        if asset.archive is not None:
            work = directory / f".archive-{uuid.uuid4().hex}"
            created.append(work)
            record = _obtain(asset.archive, work / "bundle.zip", remaining, fetcher)
            remaining -= record["size"]
            members = {spec.role: spec.member or "" for spec in asset.files}
            unpacked = archive.extract(
                work / "bundle.zip",
                work / "files",
                members,
                suffixes=providers.SUFFIXES[asset.kind],
                max_total=remaining,
                max_member=resources.MAX_FILE_BYTES,
            )
            downloaded = record["size"]
            for spec in asset.files:
                target = directory / spec.name
                created.append(target)
                os.replace(unpacked[spec.role], target)
                digest = file_digest(target)
                if spec.sha256 and digest != spec.sha256.lower():
                    raise protocol.BridgeError(
                        "command_failed", f"{spec.name} does not match its sha256 in the manifest"
                    )
                stored[spec.role] = {"name": spec.name, "sha256": digest, "size": target.stat().st_size}
            shutil.rmtree(work, ignore_errors=True)
            return stored, downloaded
        downloaded = 0
        for spec in asset.files:
            target = directory / spec.name
            reusable = target.is_file() and _matches(target, spec)
            if not reusable:
                created.append(target)
                record = _obtain(spec, target, min(remaining, resources.MAX_FILE_BYTES), fetcher)
                remaining -= record["size"]
                downloaded += record["size"] if spec.url else 0
            stored[spec.role] = {"name": spec.name, "sha256": file_digest(target), "size": target.stat().st_size}
        return stored, downloaded
    except BaseException:
        for path in created:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        raise


def _matches(path: Path, spec: providers.FileSpec) -> bool:
    if spec.sha256:
        return file_digest(path) == spec.sha256.lower()
    if spec.md5:
        digest = hashlib.md5(usedforsecurity=False)  # noqa: S324 - the provider publishes md5; it detects damage only
        with path.open("rb") as handle:
            while chunk := handle.read(net.CHUNK):
                digest.update(chunk)
        return digest.hexdigest() == spec.md5
    return False


def _obtain(spec: providers.FileSpec, target: Path, limit: int, fetcher: net.Fetcher) -> dict[str, Any]:
    if spec.url:
        return fetcher.download(spec.url, target, limit=limit, size=spec.size, md5=spec.md5, sha256=spec.sha256)
    assert spec.path is not None and spec.sha256 is not None
    return _copy_verified(spec.path, target, spec.sha256, limit)


def _write_sidecar(directory: Path, provenance: dict[str, Any], files: dict[str, dict[str, Any]]) -> None:
    staged = directory / f".{uuid.uuid4().hex}.partial"
    staged.write_text(
        json.dumps({"provenance": provenance, "files": files}, indent=2, sort_keys=True), encoding="utf-8"
    )
    os.replace(staged, directory / SIDECAR)


def _read_sidecar(
    directory: Path, configured: policy.Policy
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], str] | None:
    """A previous acquisition whose files are all still intact, so no network is needed."""
    path = directory / SIDECAR
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        provenance, files = record["provenance"], record["files"]
        for entry in files.values():
            target = directory / entry["name"]
            if not target.is_file() or file_digest(target) != entry["sha256"]:
                return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return provenance, files, "cache"


def _register(
    registry: Registry,
    authorize: Callable[[str], str],
    resource_id: str,
    provenance: dict[str, Any],
    files: dict[str, dict[str, Any]],
    origin: str,
    downloaded: int,
    directory: Path,
) -> dict[str, Any]:
    kind = provenance["type"]
    paths = {role: str(directory / entry["name"]) for role, entry in files.items()}
    definition: dict[str, Any] = {
        "kind": providers.RESOURCE_KIND[kind],
        "title": provenance["title"],
        "license": provenance["license"],
        "source": provenance["source_url"],
        "data": {"provenance": provenance, "color_spaces": _color_spaces(kind, files)},
    }
    if "real_world_size_m" in provenance:
        definition["data"]["real_world_size_m"] = provenance["real_world_size_m"]
    if kind == "texture":
        definition["files"] = paths  # a PBR set: one file per map
    else:
        definition["file"] = paths["file"]  # an HDRI or a model is one file
    stored = library.create(
        registry, "resource", resource_id, definition, [provenance["provider"], kind, "acquired"], authorize
    )
    data = registry.get("resource", resource_id)["data"]
    return _summary(registry, resource_id, stored["version"], data, origin, downloaded)


def _color_spaces(kind: str, files: dict[str, dict[str, Any]]) -> dict[str, str]:
    """How each file must be read: colors are sRGB, data maps are not, and an HDRI is scene-linear."""
    if kind == "hdri":
        return {"file": "linear"}
    if kind == "model":
        return {}
    return {role: "sRGB" if role == "base_color" else "non-color" for role in files}


def _summary(
    registry: Registry,
    resource_id: str,
    version: int,
    data: dict,
    origin: str,
    downloaded: int,
    *,
    reused: bool = False,
) -> dict[str, Any]:
    provenance = data["data"]["provenance"]
    kind = provenance["type"]
    files = {
        entry["role"]: {
            "path": str(registry.path(entry["path"])),
            "project_path": entry["path"],
            "sha256": entry["sha256"],
            "size": entry["size"],
        }
        for entry in data["files"]
    }
    result: dict[str, Any] = {
        "resource": f"{resource_id}@{version}",
        "kind": data["kind"],
        "asset": {key: provenance[key] for key in ("provider", "asset", "title", "type", "resolution", "format")},
        "license": {
            "id": provenance["license"],
            "url": provenance["license_url"],
            "attribution_required": provenance["attribution_required"],
            "attribution": provenance["attribution"],
        },
        "source": origin,
        "reused": reused,
        "bytes_downloaded": downloaded,
        "files": files,
        "use_with": _use_with(kind, files),
        "notes": [
            "Provenance and license are stored in the resource; read them with action 'get'",
            *(
                ["Credit the author as given in license.attribution wherever the asset is shown"]
                if provenance["attribution_required"]
                else []
            ),
        ],
    }
    if "real_world_size_m" in provenance:
        result["real_world_size_m"] = provenance["real_world_size_m"]
    return result


def _use_with(kind: str, files: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The existing tool call that brings the files into a scene. Nothing is imported by acquiring."""
    path = {role: entry["path"] for role, entry in files.items()}
    if kind == "hdri":
        return {"tool": "blender_world_set", "arguments": {"mode": "environment", "filepath": path["file"]}}
    if kind == "model":
        return {"tool": "blender_import_file", "arguments": {"filepath": path["file"]}}
    maps: dict[str, Any] = {}
    for role, where in path.items():
        if role == "normal":
            maps[role] = {"path": where, "convention": "opengl"}
        elif role == "ao":
            maps[role] = {"path": where, "mode": "multiply"}
        elif role == "height":
            maps[role] = {"path": where, "mode": "bump"}
        else:
            maps[role] = where
    return {"tool": "blender_material_set_texture_set", "arguments": {"name": "<material>", "maps": maps}}
