"""Disk use of a project: what takes the space, an optional limit, and removing what nothing needs."""

from __future__ import annotations

import json
import re
import shutil
import time
from typing import TYPE_CHECKING, Any

from blender_mcp_server.pipeline.store import OPEN_RUNS, conflict, file_digest
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from pathlib import Path

    from blender_mcp_server.pipeline.store import Registry

FOLDERS = ("resources", "runs", "artifacts", "authored", "objects", "working", "reviews", "backups")
MB = 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def _size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file() and not item.is_symlink())


def blob(registry: Registry, sha: str) -> Path:
    if not _SHA.match(sha):
        raise PermissionError("Not a content hash")
    return registry.path(f"objects/{sha[:2]}/{sha}")


def budget(registry: Registry) -> int | None:
    with registry.read() as db:
        row = db.execute("SELECT value FROM meta WHERE key = 'max_bytes'").fetchone()
    return int(row["value"]) if row else None


def usage(registry: Registry) -> dict[str, Any]:
    sizes = {name: _size(registry.root / name) for name in FOLDERS if (registry.root / name).is_dir()}
    total, limit = sum(sizes.values()), budget(registry)
    return {
        "bytes": sizes,
        "total_bytes": total,
        "limit_bytes": limit,
        "over_limit": limit is not None and total > limit,
    }


def set_budget(registry: Registry, max_mb: Any) -> None:
    """A limit on the project's size, which new builds refuse to start beyond. None removes it."""
    if max_mb is not None and (isinstance(max_mb, bool) or not isinstance(max_mb, (int, float)) or max_mb <= 0):
        raise protocol.InvalidArgumentsError("'max_mb' must be a positive number, or null for no limit")
    with registry.write() as db:
        db.execute("DELETE FROM meta WHERE key = 'max_bytes'")
        if max_mb is not None:
            db.execute("INSERT INTO meta VALUES ('max_bytes', ?)", (str(int(max_mb * MB)),))


def require_space(registry: Registry) -> None:
    if budget(registry) is None:
        return
    used = usage(registry)
    if used["over_limit"]:
        raise conflict(
            f"The project uses {used['total_bytes'] // MB} MB, over its limit of {used['limit_bytes'] // MB} MB. "
            "Free space with action 'prune', or raise the limit with 'usage'"
        )


def prune(registry: Registry, data: dict | None) -> dict[str, Any]:
    """Remove working files of old runs and unreferenced saved content. Reports only, unless 'apply' is true.

    Kept always: published artifacts, every saved revision's files, open runs, and the newest successful runs of
    each asset with their scenes. `delete_runs` also removes the history of finished runs nothing refers to.
    """
    options = data or {}
    if set(options) - {"apply", "keep_runs", "delete_runs"}:
        raise protocol.InvalidArgumentsError("'data' takes apply, keep_runs and delete_runs")
    keep = options.get("keep_runs", 2)
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
        raise protocol.InvalidArgumentsError("'keep_runs' must be a whole number of at least 1")
    apply = options.get("apply") is True
    with registry.read() as db:
        runs = [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY created_at DESC, rowid DESC")]
        kept_hashes = {row["sha256"] for row in db.execute("SELECT DISTINCT sha256 FROM snapshot_files")}
        newest = "SELECT MAX(version) FROM representations n WHERE (n.asset_id, n.role, n.name) = (r.asset_id, r.role, r.name)"
        named = {
            row["run_id"]
            for row in db.execute(
                f"SELECT run_id FROM representations r WHERE run_id IS NOT NULL AND version = ({newest})"
            )
        }
        named |= {json.loads(row["data"]).get("run") for row in db.execute("SELECT data FROM snapshots")}
        records = " ".join(row["data"] for row in db.execute("SELECT data FROM records"))
    seen: dict[str, int] = {}
    folders, deletable = [], []
    for run in runs:
        count = seen.get(run["asset_id"], 0)
        if run["status"] == "succeeded":
            seen[run["asset_id"]] = count + 1
        # A failed run stays resumable until a newer success makes it pointless.
        needed = run["status"] in OPEN_RUNS or count < keep and (run["status"] == "succeeded" or count == 0)
        folder = registry.path(f"runs/{run['id']}")
        if not needed and folder.is_dir():
            folders.append(folder)
    for run_id in options.get("delete_runs", []):
        known = {item["id"]: item for item in runs}
        if run_id not in known:
            raise protocol.MissingResourceError(f"Unknown run '{str(run_id)[:40]}'")
        run = known[run_id]
        if run["status"] in OPEN_RUNS:
            raise conflict(f"{run_id} is {run['status']}; cancel it first")
        if run_id in named or run_id in records:
            raise conflict(f"{run_id} is referred to by a representation, a saved revision or a review")
        deletable.append(run)
    objects = registry.root / "objects"
    blobs = [item for item in objects.glob("*/*") if item.is_file() and item.name not in kept_hashes]
    freed = sum(map(_size, folders)) + sum(item.stat().st_size for item in blobs)
    for run in deletable:
        for folder in (registry.path(f"runs/{run['id']}"), registry.path(f"artifacts/{run['asset_id']}/{run['id']}")):
            if folder.is_dir() and folder not in folders:
                freed += _size(folder)
                folders.append(folder)
    if apply:
        with registry.write() as db:
            for run in deletable:
                db.execute("DELETE FROM representations WHERE run_id = ?", (run["id"],))  # superseded ones
                db.execute("DELETE FROM runs WHERE id = ?", (run["id"],))
            registry.event(db, "pruned", data={"bytes": freed, "runs": [run["id"] for run in deletable]})
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)
        cutoff = time.time() - 60
        for item in blobs:
            if item.stat().st_mtime < cutoff:  # a snapshot being taken right now writes its files first
                item.unlink(missing_ok=True)
    return {
        "applied": apply,
        "freed_bytes" if apply else "would_free_bytes": freed,
        "run_folders": [folder.name for folder in folders][:50],
        "unreferenced_files": len(blobs),
        "deleted_runs" if apply else "would_delete_runs": [run["id"] for run in deletable],
    }


def store_blob(registry: Registry, source: Path) -> tuple[str, int]:
    """Copy a file into content-addressed storage, once per content."""
    import os
    import uuid

    sha = file_digest(source)
    target = blob(registry, sha)
    if target.is_file():
        os.utime(target)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(f".{uuid.uuid4().hex}.partial")
        try:
            shutil.copyfile(source, staged)
            if file_digest(staged) != sha:
                raise protocol.BridgeError("conflict", f"{source.name} changed while it was saved", retryable=True)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
    return sha, target.stat().st_size
