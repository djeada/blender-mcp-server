"""The files an asset exists as: source, game mesh, LODs, collider, atlas, icon and so on.

A derived representation remembers the fingerprint of the build steps it came from. It goes stale when that
fingerprint changes, and not when some other part of the template does. An authored one, registered by a person or
an agent, names the representations it was made from and goes stale when one of those does.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.pipeline import compiler, schemas
from blender_mcp_server.pipeline.store import digest, file_digest, require_id
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from blender_mcp_server.pipeline.store import Registry

AUTHORED = ("source", "variant")


def split(key: Any) -> tuple[str, str]:
    """'icon:large' or 'icon' to a role and a variant name."""
    role, _, name = str(key).partition(":")
    if role not in schemas.ROLES:
        raise protocol.InvalidArgumentsError(f"'{role[:40]}' is not a role. Roles: {', '.join(schemas.ROLES)}")
    return role, name or "default"


def latest(registry: Registry, asset_id: str) -> dict[str, dict]:
    with registry.read() as db:
        rows = db.execute(
            "SELECT * FROM representations WHERE asset_id = ? ORDER BY role, name, version", (asset_id,)
        ).fetchall()
    return {f"{row['role']}:{row['name']}": {**dict(row), "depends": json.loads(row["depends"])} for row in rows}


def _insert(db: sqlite3.Connection, asset_id: str, role: str, name: str, version: int, values: dict) -> None:
    db.execute(
        "INSERT INTO representations (asset_id, role, name, version, origin, run_id, step_id, path, sha256, size, "
        "fingerprint, depends, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            asset_id,
            role,
            name,
            version,
            values["origin"],
            values.get("run_id"),
            values.get("step_id"),
            values["path"],
            values["sha256"],
            values["size"],
            values.get("fingerprint"),
            json.dumps(values.get("depends", [])),
            time.time(),
        ),
    )


def record_run(
    registry: Registry, db: sqlite3.Connection, asset_id: str, run_id: str, plan: dict, files: dict[str, dict]
) -> list[str]:
    """Add the published outputs that have a role. One whose inputs did not change keeps its earlier version."""
    declared = {f"{item['role']}:{item['variant']}": item for item in plan["outputs"].values() if "role" in item}
    known = {
        f"{row['role']}:{row['name']}": row
        for row in db.execute("SELECT * FROM representations WHERE asset_id = ? ORDER BY version", (asset_id,))
    }
    added = []
    for key, output in declared.items():
        if output["file"] not in files:
            continue  # optional and not written this time
        mark = compiler.fingerprint(plan, output["step"])
        before = known.get(key)
        if before is not None and before["fingerprint"] == mark:
            path = registry.path(before["path"])
            if path.is_file() and file_digest(path) == before["sha256"]:
                continue
        behind = compiler.ancestors(plan, [output["step"]]) - {output["step"]}
        role, name = split(key)
        artifact = files[output["file"]]
        _insert(
            db,
            asset_id,
            role,
            name,
            before["version"] + 1 if before else 1,
            {
                "origin": "derived",
                "run_id": run_id,
                "step_id": output["step"],
                "fingerprint": mark,
                "depends": sorted(other for other, item in declared.items() if item["step"] in behind),
                **artifact,
            },
        )
        added.append(key)
    return added


def register(registry: Registry, asset_id: str, data: Any, authorize: Callable[[str], str]) -> dict:
    """Keep a hand-made file as a representation: the authored source, or a variant such as a damaged state."""
    if not isinstance(data, dict) or set(data) - {"role", "variant", "file", "origin", "depends_on"}:
        raise protocol.InvalidArgumentsError("'data' takes role, variant, file, origin and depends_on")
    role, _ = split(data.get("role"))
    name = require_id(data.get("variant", "default"), "variant")
    origin = data.get("origin", "source")
    if origin not in AUTHORED:
        raise protocol.InvalidArgumentsError("'origin' is 'source' or 'variant'; derived files come from builds")
    raw = data.get("file")
    if not isinstance(raw, str) or not os.path.isabs(raw):
        raise protocol.InvalidArgumentsError("Give 'file' as an absolute path")
    source = Path(authorize(raw))
    if not source.is_file():
        raise protocol.MissingResourceError(f"File not found: {source.name}")
    registry.get("asset", asset_id)
    current = latest(registry, asset_id)
    depends = []
    for key in data.get("depends_on", []):
        full = ":".join(split(key))
        if full not in current or full == f"{role}:{name}":
            raise protocol.InvalidArgumentsError(f"'{full}' is not another representation of this asset")
        depends.append({"key": full, "version": current[full]["version"], "sha256": current[full]["sha256"]})
    sha = file_digest(source)
    before = current.get(f"{role}:{name}")
    if before and before["origin"] == "derived":
        raise protocol.BridgeError("conflict", f"'{role}:{name}' is built by the template; give this file a variant")
    target = registry.path(f"authored/{asset_id}/{role}-{name}/{sha[:16]}/{source.name}")
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(f".{uuid.uuid4().hex}.partial")
        try:
            shutil.copyfile(source, staged)
            if file_digest(staged) != sha:
                raise protocol.BridgeError("conflict", f"{source.name} changed while it was copied", retryable=True)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
    version = before["version"] + 1 if before else 1
    with registry.write() as db:
        _insert(
            db,
            asset_id,
            role,
            name,
            version,
            {
                "origin": origin,
                "path": registry.relative(target),
                "sha256": sha,
                "size": target.stat().st_size,
                "depends": depends,
                "fingerprint": digest([sha, depends]),
            },
        )
        registry.event(db, "represented", kind="asset", entity_id=asset_id, data={"key": f"{role}:{name}"})
    return {"asset": asset_id, "representation": f"{role}:{name}", "version": version, "sha256": sha}


def status(registry: Registry, asset_id: str) -> dict:
    """Every declared or recorded representation: available, stale, damaged, missing or undeclared."""
    recorded = latest(registry, asset_id)
    blocked = None
    declared: dict[str, dict] = {}
    try:
        plan, _ = compiler.compile_asset(registry, asset_id)
        declared = {f"{item['role']}:{item['variant']}": item for item in plan["outputs"].values() if "role" in item}
    except (protocol.BridgeError, protocol.MissingResourceError) as exc:
        blocked, plan = str(exc)[:300], None
    states: dict[str, dict] = {}

    def state(key: str) -> dict:
        if key in states:
            return states[key]
        row = recorded.get(key)
        result: dict[str, Any] = {"representation": key, "state": "missing"}
        if row is not None:
            path = registry.path(row["path"])
            result.update(origin=row["origin"], version=row["version"], path=row["path"], state="available")
            result["depends_on"] = [item if isinstance(item, str) else item["key"] for item in row["depends"]]
            if row["run_id"]:
                result["run"] = row["run_id"]
            if not path.is_file() or file_digest(path) != row["sha256"]:
                result.update(state="damaged", reason="The file is missing or was modified")
            elif row["origin"] == "derived":
                if plan is None:
                    result.update(state="unknown", reason="The asset no longer compiles")
                elif key not in declared:
                    result.update(state="undeclared", reason="The template no longer builds it")
                elif compiler.fingerprint(plan, declared[key]["step"]) != row["fingerprint"]:
                    result.update(state="stale", reason="A step or resource it is built from changed")
            else:
                states[key] = result  # a cycle cannot form: a dependency must exist before it is named
                for item in row["depends"]:
                    if recorded[item["key"]]["sha256"] != item["sha256"] or state(item["key"])["state"] == "stale":
                        result.update(state="stale", reason=f"{item['key']} changed since this was made")
        if key in declared:
            result["required"] = declared[key]["required"]
        states[key] = result
        return result

    items = [state(key) for key in sorted({*declared, *recorded})]
    counts: dict[str, int] = {}
    for item in items:
        counts[item["state"]] = counts.get(item["state"], 0) + 1
    report = {"asset": asset_id, "representations": items, "counts": counts}
    if blocked:
        report["blocked"] = blocked
    return report


def steps_for(plan: dict, keys: list[str]) -> list[str]:
    """The build steps that write the named representations."""
    declared = {
        f"{item['role']}:{item['variant']}": item["step"] for item in plan["outputs"].values() if "role" in item
    }
    wanted = [":".join(split(key)) for key in keys]
    if unknown := [key for key in wanted if key not in declared]:
        raise protocol.InvalidArgumentsError(
            f"The template builds no '{unknown[0]}'. It builds: {', '.join(declared) or 'no representations'}"
        )
    return [declared[key] for key in wanted]
