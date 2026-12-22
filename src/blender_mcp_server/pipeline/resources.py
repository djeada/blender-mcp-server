"""User resources: textures, materials, meshes, skeletons, animation clips and references.

Registering copies the files into the project, keyed by content, so a version always means the
same bytes even when the original file is later edited. These are separate from the built-in
asset catalog in assets.json.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.pipeline import schemas
from blender_mcp_server.pipeline.store import file_digest, require_id
from blender_mcp_server.shared import policy, protocol

if TYPE_CHECKING:
    from collections.abc import Callable

    from blender_mcp_server.pipeline.store import Registry

SURFACE = ("metallic", "roughness")  # plain values a material resource may give in its data
MAPS = ("base_color", "metallic", "roughness", "normal", "ao", "emission", "opacity", "height")
IMAGES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".tga", ".bmp", ".hdr", ".exr")
# Self-contained formats: a .gltf would leave its buffers and textures behind when copied.
MODELS = (".blend", ".glb", ".fbx", ".obj", ".usd", ".usda", ".usdc", ".usdz")
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_CLIP_BYTES = 32 * 1024 * 1024


def _check_files(definition: dict, files: dict[str, str]) -> None:
    kind = definition["kind"]
    suffixes = {role: Path(path).suffix.lower() for role, path in files.items()}

    def invalid(message: str) -> protocol.InvalidArgumentsError:
        return protocol.InvalidArgumentsError(f"A {kind} resource {message}")

    if kind == "texture":
        if not files:
            raise invalid("needs 'file' or 'files'")
        if bad := sorted(role for role in files if role not in (*MAPS, "file")):
            raise invalid(f"names its files after maps ({', '.join(MAPS)}), not '{bad[0]}'")
        if any(suffix not in IMAGES for suffix in suffixes.values()):
            raise invalid(f"holds images: {', '.join(IMAGES)}")
    elif kind == "material":
        if ".blend" in suffixes.values():
            if list(files) != ["file"] or not definition.get("datablock"):
                raise invalid("from a .blend takes one 'file' and the material's name in 'datablock'")
        elif bad := sorted(role for role in files if role not in MAPS):
            raise invalid(f"is a .blend or a set of maps ({', '.join(MAPS)}), not '{bad[0]}'")
        elif any(suffix not in IMAGES for suffix in suffixes.values()):
            raise invalid("takes image files for its maps")
        elif not files and "color" not in definition:
            raise invalid("needs a .blend 'file', map 'files' or a 'color'")
        for name in SURFACE:
            value = definition.get("data", {}).get(name, 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise invalid(f"has a '{name}' in 'data' that is not a number from 0 to 1")
    elif kind in ("mesh", "skeleton"):
        if list(files) != ["file"] or suffixes["file"] not in MODELS:
            raise invalid(f"takes one model 'file': {', '.join(MODELS)}")
        if suffixes["file"] == ".blend" and not definition.get("names"):
            raise invalid("from a .blend lists the objects or collections to append in 'names'")
    elif kind == "clip":
        if list(files) != ["file"] or suffixes["file"] != ".json":
            raise invalid("takes one 'file', the .json an animation-clips export wrote")
    elif kind == "nodes":
        if list(files) != ["file"] or suffixes["file"] != ".blend" or not definition.get("names"):
            raise invalid("takes one .blend 'file' and lists its Geometry Nodes groups in 'names'")
    elif kind == "layout":
        if list(files) != ["file"] or suffixes["file"] != ".json":
            raise invalid("takes one 'file', the .json a level-layout export wrote")
    elif not files:
        raise invalid("needs 'file' or 'files'")


def _check_clip(source: Path) -> None:
    """A clip resource must be what animation-clips export writes, so a later import cannot fail on the file."""
    if source.stat().st_size > MAX_CLIP_BYTES:
        raise protocol.InvalidArgumentsError(
            f"{source.name} exceeds {MAX_CLIP_BYTES // (1024 * 1024)} MB, too large for a clip"
        )
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise protocol.InvalidArgumentsError(f"{source.name} is not a JSON file") from None
    if not isinstance(document, dict) or document.get("format") != schemas.CLIP_FORMAT:
        raise protocol.InvalidArgumentsError(
            f"{source.name} is not a {schemas.CLIP_FORMAT} clip (see animation-clips export)"
        )
    if not isinstance(document.get("channels"), list) or not document["channels"]:
        raise protocol.InvalidArgumentsError(f"{source.name} holds a clip with no animated channels")


def _check_layout(source: Path) -> None:
    if source.stat().st_size > MAX_CLIP_BYTES:
        raise protocol.InvalidArgumentsError(f"{source.name} is too large for a layout")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise protocol.InvalidArgumentsError(f"{source.name} is not a JSON file") from None
    if not isinstance(document, dict) or document.get("format") != schemas.LAYOUT_FORMAT:
        raise protocol.InvalidArgumentsError(f"{source.name} is not a {schemas.LAYOUT_FORMAT} layout")


def prepare(registry: Registry, resource_id: str, data: Any, authorize: Callable[[str], str]) -> dict:
    """Validate a registration and copy its files into the project. Returns the stored definition.

    `authorize` resolves a source path and refuses one the policy does not let the server read.
    """
    require_id(resource_id)
    schemas.validate("resource", data)
    if "file" in data and "files" in data:
        raise protocol.InvalidArgumentsError("Give 'file' or 'files', not both")
    supplied: dict[str, str] = data.get("files") or ({"file": data["file"]} if "file" in data else {})
    _check_files(data, supplied)

    sources: dict[str, Path] = {}
    for role, raw in supplied.items():
        if "://" in raw:
            raise protocol.InvalidArgumentsError("Resource files must be local; nothing is downloaded")
        if not os.path.isabs(raw):
            raise protocol.InvalidArgumentsError("Give resource files as absolute paths")
        source = Path(authorize(raw))
        if not source.is_file():
            raise protocol.MissingResourceError(f"Resource file not found: {source.name}")
        if source.stat().st_size > MAX_FILE_BYTES:
            raise protocol.InvalidArgumentsError(f"{source.name} exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB")
        sources[role] = source
    if data["kind"] == "clip":
        _check_clip(sources["file"])
    elif data["kind"] == "layout":
        _check_layout(sources["file"])

    files = []
    for role, source in sorted(sources.items()):
        sha = file_digest(source)
        target = registry.path(f"resources/{resource_id}/{sha[:16]}/{source.name}")
        if not (target.is_file() and file_digest(target) == sha):
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = target.with_name(f".{uuid.uuid4().hex}.partial")
            try:
                shutil.copyfile(source, staged)
                if file_digest(staged) != sha:
                    raise protocol.BridgeError("conflict", f"{source.name} changed while it was copied", retryable=True)
                os.replace(staged, target)
            finally:
                staged.unlink(missing_ok=True)
        files.append(
            {
                "role": role,
                "path": registry.relative(target),
                "sha256": sha,
                "size": target.stat().st_size,
                "origin": str(source),
            }
        )
    stored = {key: value for key, value in data.items() if key not in ("file", "files")}
    stored["files"] = files
    return stored


def check_files(registry: Registry, definition: dict) -> list[dict]:
    """Problems with a stored version's managed copies. An empty list means the bytes are intact."""
    problems = []
    for entry in definition.get("files", []):
        path = registry.path(entry["path"])
        if not path.is_file():
            problems.append({"role": entry["role"], "problem": "missing", "path": entry["path"]})
        elif file_digest(path) != entry["sha256"]:
            problems.append({"role": entry["role"], "problem": "modified", "path": entry["path"]})
    return problems


def verify(registry: Registry, ids: list[str] | None = None) -> dict:
    """Check the latest version of resources: managed copies intact, and whether originals have moved on."""
    report = []
    for resource_id in ids if ids is not None else registry.ids("resource"):
        record = registry.get("resource", resource_id)
        problems = check_files(registry, record["data"])
        changed = []
        for entry in record["data"].get("files", []):
            origin = Path(entry["origin"])
            try:
                if origin.is_file() and file_digest(origin) != entry["sha256"]:
                    changed.append(entry["role"])
            except OSError:
                pass
        status = "broken" if problems else "source_changed" if changed else "ok"
        item: dict[str, Any] = {"id": resource_id, "version": record["version"], "status": status}
        if problems:
            item["problems"] = problems
            item["action"] = "Restore the project files, or register the resource again with action 'update'"
        if changed:
            item["changed_sources"] = changed
            item.setdefault("action", "Register a new version with action 'update' to adopt the new file")
        report.append(item)
    return {
        "resources": report,
        "ok": all(item["status"] == "ok" for item in report),
    }


def impact(registry: Registry, resource_id: str) -> dict:
    """Which definitions name a resource, and which assets were built with which version of it."""
    latest = registry.get("resource", resource_id)["version"]
    with registry.read() as db:
        rows = db.execute(
            "SELECT r.asset_id, r.id AS run_id, d.version FROM runs r "
            "JOIN dependencies d ON d.run_id = r.id "
            "WHERE d.kind = 'resource' AND d.id = ? AND r.status = 'succeeded' ORDER BY r.created_at, r.rowid",
            (resource_id,),
        ).fetchall()
    built = {row["asset_id"]: (row["run_id"], row["version"]) for row in rows}  # the newest run wins
    return {
        "resource": resource_id,
        "latest_version": latest,
        "named_by": registry.dependents("resource", resource_id),
        "built_assets": [
            {"asset": asset, "run": run_id, "version": version, "outdated": version < latest}
            for asset, (run_id, version) in sorted(built.items())
        ],
    }


def authorizer(configured: policy.Policy) -> Callable[[str], str]:
    """Resolve a path the server reads or writes itself, under the same roots Blender is limited to."""

    def authorize(raw: str) -> str:
        if not raw.strip() or "\0" in raw:
            raise protocol.InvalidArgumentsError("Provide a nonempty filesystem path")
        resolved = os.path.realpath(raw)
        if configured.output_roots is not None:
            if not configured.output_roots:
                raise PermissionError("Configure explicit output_roots in the policy to use asset projects")
            policy.require_within(resolved, configured.output_roots, "Path is outside configured output roots")
        return resolved

    return authorize
