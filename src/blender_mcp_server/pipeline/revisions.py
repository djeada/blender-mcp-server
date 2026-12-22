"""Saved revisions of an asset: immutable snapshots with parents, branches, comparison and safe restore.

A revision holds the asset's definition, the exact versions of everything it used and copies of its files by
content. Nothing here merges geometry: two branches are compared, and a person or an agent picks one.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.pipeline import compiler, representations, storage
from blender_mcp_server.pipeline.store import canonical, conflict, digest, file_digest, require_id
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from collections.abc import Callable

    from blender_mcp_server.pipeline.store import Registry

MAX_CHANGES = 60


def _last_run(registry: Registry, asset_id: str) -> dict | None:
    with registry.read() as db:
        row = db.execute(
            "SELECT * FROM runs WHERE asset_id = ? AND status = 'succeeded' ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (asset_id,),
        ).fetchone()
    return dict(row) if row else None


def last_scene(registry: Registry, run_id: str) -> Path | None:
    """The newest working scene a run saved, if it is still there."""
    with registry.read() as db:
        rows = db.execute(
            "SELECT scene_path FROM run_steps WHERE run_id = ? AND scene_path IS NOT NULL ORDER BY position DESC",
            (run_id,),
        ).fetchall()
    for row in rows:
        if (path := registry.path(row["scene_path"])).is_file():
            return path
    return None


def _collect(registry: Registry, asset_id: str, extra: dict[str, Path]) -> tuple[dict, dict[str, Path]]:
    """The asset as it is now: what to record, and the files that belong to it by name."""
    record = registry.get("asset", asset_id)
    data: dict[str, Any] = {"definition": record["data"], "definition_version": record["version"], "run": None}
    files: dict[str, Path] = {}
    try:
        plan, _ = compiler.compile_asset(registry, asset_id)
        data["dependencies"] = [
            {"kind": item["kind"], "id": item["id"], "version": item["version"]}
            for item in plan["dependencies"]
            if item["kind"] != "asset"
        ]
        data["generators"] = {step["id"]: step["generator"] for step in plan["steps"] if "generator" in step}
        data["server_version"] = plan["server_version"]
        for slot, pinned in plan["resources"].items():
            for role, path in pinned["files"].items():
                files[f"resources/{slot}/{role}{Path(path).suffix}"] = registry.path(path)
    except (protocol.BridgeError, protocol.MissingResourceError) as exc:
        data["blocked"] = str(exc)[:300]
    if run := _last_run(registry, asset_id):
        data["run"], data["plan_hash"] = run["id"], run["plan_hash"]
        if scene := last_scene(registry, run["id"]):
            files["scene.blend"] = scene
        with registry.read() as db:
            for item in db.execute("SELECT * FROM artifacts WHERE run_id = ? AND published = 1", (run["id"],)):
                files[f"artifacts/{item['name']}"] = registry.path(item["path"])
    for key, row in representations.latest(registry, asset_id).items():
        path = registry.path(row["path"])
        files[f"representations/{key.replace(':', '-')}{path.suffix}"] = path
    files.update(extra)
    return data, files


def _load(registry: Registry, revision: Any) -> dict:
    with registry.read() as db:
        row = db.execute("SELECT * FROM snapshots WHERE id = ?", (revision,)).fetchone()
        files = db.execute("SELECT * FROM snapshot_files WHERE snapshot_id = ? ORDER BY name", (revision,)).fetchall()
    if row is None:
        raise protocol.MissingResourceError(f"Unknown revision '{str(revision)[:64]}'")
    return {
        **dict(row),
        "parents": json.loads(row["parents"]),
        "data": json.loads(row["data"]),
        "files": {item["name"]: {"sha256": item["sha256"], "size": item["size"]} for item in files},
    }


def branches(registry: Registry, asset_id: str) -> dict[str, str]:
    with registry.read() as db:
        rows = db.execute("SELECT name, head FROM branches WHERE asset_id = ? ORDER BY name", (asset_id,)).fetchall()
    return {row["name"]: row["head"] for row in rows}


def resolve(registry: Registry, asset_id: str, name: str | None) -> dict:
    """A revision by its ID or a branch name; None means the head of main."""
    heads = branches(registry, asset_id)
    wanted = heads.get(name or "main", name)
    if wanted is None:
        raise protocol.MissingResourceError(f"'{asset_id}' has no saved revision yet; use action 'snapshot'")
    found = _load(registry, wanted)
    if found["asset_id"] != asset_id:
        raise protocol.InvalidArgumentsError(f"Revision '{wanted}' belongs to asset '{found['asset_id']}'")
    return found


def _content(data: dict, files: dict[str, dict]) -> str:
    """What makes two revisions the same. When, by whom and in which run it was made does not count."""
    kept = {key: data.get(key) for key in ("definition", "dependencies", "generators", "server_version")}
    # Saved scenes and models differ in bytes between equal builds, so the build plan stands for them.
    listed = {
        name: item["sha256"]
        for name, item in files.items()
        if name.startswith(("resources/", "representations/", "edited/"))
    }
    return digest([kept, data.get("plan_hash"), listed])


def _write(
    registry: Registry,
    asset_id: str,
    branch: str,
    parents: list[str],
    data: dict,
    files: dict[str, dict],
    note: str | None,
    author: str | None,
    expected_head: str | None,
) -> str:
    revision = "rev-" + digest([asset_id, parents, data, files])[:16]
    now = time.time()
    with registry.write() as db:
        row = db.execute("SELECT head FROM branches WHERE asset_id = ? AND name = ?", (asset_id, branch)).fetchone()
        if (row["head"] if row else None) != expected_head:
            raise conflict(f"Branch '{branch}' moved while this revision was being saved; try again")
        db.execute(
            "INSERT OR IGNORE INTO snapshots (id, asset_id, parents, data, author, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (revision, asset_id, canonical(parents), canonical(data), author, note, now),
        )
        db.executemany(
            "INSERT OR IGNORE INTO snapshot_files VALUES (?, ?, ?, ?)",
            [(revision, name, item["sha256"], item["size"]) for name, item in files.items()],
        )
        db.execute(
            "INSERT INTO branches VALUES (?, ?, ?, ?) "
            "ON CONFLICT (asset_id, name) DO UPDATE SET head = excluded.head, updated_at = excluded.updated_at",
            (asset_id, branch, revision, now),
        )
        registry.event(
            db, "revision_saved", kind="asset", entity_id=asset_id, data={"revision": revision, "branch": branch}
        )
    return revision


def _text(value: Any, name: str, limit: int) -> str | None:
    if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > limit):
        raise protocol.InvalidArgumentsError(f"'{name}' must be text of at most {limit} characters")
    return value


def snapshot(
    registry: Registry,
    asset_id: str,
    data: dict | None = None,
    *,
    authorize: Callable[[str], str] | None = None,
    summary: dict | None = None,
) -> dict:
    """Save the asset as it is now on a branch. Saving something unchanged returns the existing revision."""
    options = data or {}
    if set(options) - {"branch", "note", "author", "files"}:
        raise protocol.InvalidArgumentsError("'data' takes branch, note, author and files")
    branch = require_id(options.get("branch", "main"), "branch")
    note, author = _text(options.get("note"), "note", 500), _text(options.get("author"), "author", 100)
    extra = {}
    for name, raw in (options.get("files") or {}).items():
        path = Path(authorize(str(raw)) if authorize else str(raw))
        if not path.is_file():
            raise protocol.MissingResourceError(f"File not found: {path.name}")
        extra[f"edited/{require_id(name, 'file name')}{path.suffix}"] = path
    state, paths = _collect(registry, asset_id, extra)
    if summary is not None:
        state["summary"] = summary
    if missing := [name for name, path in paths.items() if not path.is_file()]:
        raise conflict(f"{missing[0]} is missing, so this state cannot be saved; rebuild the asset or run 'verify'")
    files = {}
    for name, path in sorted(paths.items()):
        sha, size = storage.store_blob(registry, path)
        files[name] = {"sha256": sha, "size": size}
    head = branches(registry, asset_id).get(branch)
    if head is not None:
        saved = _load(registry, head)
        if _content(saved["data"], saved["files"]) == _content(state, files):
            return {"asset": asset_id, "revision": head, "branch": branch, "changed": False}
    parents = [head] if head else []
    revision = _write(registry, asset_id, branch, parents, state, files, note, author, head)
    return {
        "asset": asset_id,
        "revision": revision,
        "branch": branch,
        "parents": parents,
        "changed": True,
        "files": len(files),
        "bytes": sum(item["size"] for item in files.values()),
    }


def history(registry: Registry, asset_id: str, branch: str | None, limit: int, offset: int) -> dict:
    """The revisions reachable from a branch, newest first, and whether the asset has unsaved changes."""
    registry.get("asset", asset_id)
    heads = branches(registry, asset_id)
    if branch is not None and branch not in heads:
        raise protocol.MissingResourceError(f"'{asset_id}' has no branch '{branch[:64]}'")
    queue = [heads[branch]] if branch else list(heads.values())
    found: dict[str, dict] = {}
    while queue:
        revision = queue.pop()
        if revision not in found:
            found[revision] = _load(registry, revision)
            queue += found[revision]["parents"]
    ordered = sorted(found.values(), key=lambda item: item["created_at"], reverse=True)
    page = ordered[offset : offset + limit]
    return {
        "asset": asset_id,
        "branches": heads,
        "unsaved": unsaved(registry, asset_id, heads.get(branch or "main")),
        "revisions": [
            {
                "revision": item["id"],
                "parents": item["parents"],
                "note": item["note"],
                "author": item["author"],
                "created_at": item["created_at"],
                "definition_version": item["data"]["definition_version"],
                "run": item["data"]["run"],
                "files": len(item["files"]),
            }
            for item in page
        ],
        "total": len(ordered),
        "next_offset": offset + len(page) if offset + len(page) < len(ordered) else None,
    }


def unsaved(registry: Registry, asset_id: str, head: str | None) -> list[str] | None:
    """What differs between the asset now and a saved revision; None when nothing was ever saved."""
    if head is None:
        return None
    saved = _load(registry, head)
    state, paths = _collect(registry, asset_id, {})
    changes = [
        name
        for name in ("definition", "dependencies", "generators", "server_version", "plan_hash")
        if state.get(name) != saved["data"].get(name)
    ]
    for name, path in paths.items():
        if not name.startswith(("resources/", "representations/")):
            continue
        before = saved["files"].get(name)
        if before is None or not path.is_file() or file_digest(path) != before["sha256"]:
            changes.append(name)
    return changes[:MAX_CHANGES]


def branch(registry: Registry, asset_id: str, data: dict | None) -> dict:
    options = data or {}
    if set(options) - {"name", "from"}:
        raise protocol.InvalidArgumentsError("'data' takes name and from")
    name = require_id(options.get("name"), "name")
    source = resolve(registry, asset_id, options.get("from"))
    with registry.write() as db:
        if db.execute("SELECT 1 FROM branches WHERE asset_id = ? AND name = ?", (asset_id, name)).fetchone():
            raise conflict(f"Branch '{name}' already exists")
        db.execute("INSERT INTO branches VALUES (?, ?, ?, ?)", (asset_id, name, source["id"], time.time()))
        registry.event(db, "branched", kind="asset", entity_id=asset_id, data={"branch": name, "from": source["id"]})
    return {"asset": asset_id, "branch": name, "head": source["id"]}


def _leaves(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict) and value:
        found: dict[str, Any] = {}
        for key, item in value.items():
            found.update(_leaves(item, f"{prefix}.{key}" if prefix else str(key)))
        return found
    return {prefix: value}


def changes(before: Any, after: Any) -> list[dict]:
    """The paths at which two documents differ."""
    old, new = _leaves(before), _leaves(after)
    return [
        {"path": path, "from": old.get(path), "to": new.get(path)}
        for path in sorted({*old, *new})
        if old.get(path) != new.get(path)
    ][:MAX_CHANGES]


def compare_summaries(before: dict | None, after: dict | None) -> dict | None:
    """What changed inside the scenes, section by section, from two asset-summary results."""
    if before is None or after is None:
        return None
    report: dict[str, Any] = {}
    for section in ("objects", "materials", "images", "armatures", "actions"):
        old, new = before.get(section) or {}, after.get(section) or {}
        if not isinstance(old, dict) or not isinstance(new, dict):
            continue
        entry = {
            "added": sorted(set(new) - set(old)),
            "removed": sorted(set(old) - set(new)),
            "changed": {name: diff for name in sorted(set(old) & set(new)) if (diff := changes(old[name], new[name]))},
        }
        if any(entry.values()):
            report[section] = entry
    return report


def diff(registry: Registry, asset_id: str, data: dict | None) -> dict:
    """Compare two saved revisions, by default the previous one and the head of main."""
    options = data or {}
    if set(options) - {"from", "to", "render"}:
        raise protocol.InvalidArgumentsError("'data' takes from, to and render")
    after = resolve(registry, asset_id, options.get("to"))
    wanted = options.get("from") or (after["parents"][0] if after["parents"] else None)
    if wanted is None:
        raise protocol.InvalidArgumentsError("That revision has no parent to compare with; name one in 'from'")
    before = resolve(registry, asset_id, wanted)
    old = {(item["kind"], item["id"]): item["version"] for item in before["data"].get("dependencies", [])}
    new = {(item["kind"], item["id"]): item["version"] for item in after["data"].get("dependencies", [])}
    names = {*before["files"], *after["files"]}
    contents = compare_summaries(before["data"].get("summary"), after["data"].get("summary"))
    report: dict[str, Any] = {
        "asset": asset_id,
        "from": before["id"],
        "to": after["id"],
        "definition": changes(before["data"]["definition"], after["data"]["definition"]),
        "dependencies": [
            {"kind": key[0], "id": key[1], "from": old.get(key), "to": new.get(key)}
            for key in sorted({*old, *new})
            if old.get(key) != new.get(key)
        ],
        "files": {
            "added": sorted(name for name in names if name not in before["files"]),
            "removed": sorted(name for name in names if name not in after["files"]),
            "changed": sorted(
                name
                for name in set(before["files"]) & set(after["files"])
                if before["files"][name]["sha256"] != after["files"][name]["sha256"]
            ),
        },
        "contents": contents,
    }
    if contents is None:
        report["contents_note"] = (
            "No scene summary was saved with both revisions, so only definitions and files compare"
        )
    return report


def materialize(registry: Registry, revision: dict, target: Path, only: tuple[str, ...] = ()) -> dict[str, Path]:
    """Copy a revision's files out of storage, checking each against its hash."""
    written = {}
    for name, item in revision["files"].items():
        if only and name not in only:
            continue
        source = storage.blob(registry, item["sha256"])
        if not source.is_file() or file_digest(source) != item["sha256"]:
            raise conflict(f"The stored copy of {name} is missing or was modified; restore 'objects' from a backup")
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        written[name] = destination
    return written


def restore(registry: Registry, asset_id: str, data: dict | None) -> dict:
    """Bring a revision back: as files on a new branch, or as the asset's next version.

    Files always go to a new folder. The current definition only changes with `into: "current"`, which is refused
    while the asset has unsaved changes or when it is not at `expected_version`.
    """
    options = data or {}
    if set(options) - {"revision", "into", "branch", "expected_version"}:
        raise protocol.InvalidArgumentsError("'data' takes revision, into, branch and expected_version")
    if not options.get("revision"):
        raise protocol.InvalidArgumentsError("Name the 'revision' to restore")
    source = resolve(registry, asset_id, options["revision"])
    into = options.get("into", "branch")
    if into not in ("branch", "current"):
        raise protocol.InvalidArgumentsError("'into' is 'branch' or 'current'")
    result: dict[str, Any] = {"asset": asset_id, "restored": source["id"], "into": into}
    folder, number = registry.path(f"working/{asset_id}/{source['id']}"), 1
    while folder.exists():
        number += 1
        folder = registry.path(f"working/{asset_id}/{source['id']}-{number}")
    staging = folder.with_name(f".{folder.name}.partial")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        # Every stored file is checked before the definition or a branch changes.
        written = sorted(materialize(registry, source, staging))
        if into == "current":
            expected = options.get("expected_version")
            current = registry.get("asset", asset_id)
            if expected != current["version"]:
                raise conflict(
                    f"State the version this replaces in 'expected_version': the asset is at {current['version']}",
                    current_version=current["version"],
                )
            head = branches(registry, asset_id).get("main")
            if head is None:
                raise conflict("The asset was never saved on 'main'; save it with 'snapshot' first")
            if dirty := unsaved(registry, asset_id, head):
                raise conflict(
                    f"The asset has unsaved changes ({', '.join(dirty[:5])}); save them with 'snapshot' first"
                )
            compiler.compile_plan(registry, asset=(asset_id, source["data"]["definition"]))
            changed = registry.add_version(
                "asset",
                asset_id,
                source["data"]["definition"],
                expected_version=expected,
                note=f"Restored {source['id']}",
            )
            state = {**source["data"], "definition_version": changed["version"], "restored_from": source["id"]}
            parents = list(dict.fromkeys([head, source["id"]]))
            result.update(
                version=changed["version"],
                revision=_write(
                    registry, asset_id, "main", parents, state, source["files"], f"Restored {source['id']}", None, head
                ),
            )
        else:
            name = require_id(options.get("branch") or f"restore-{source['id'][4:12]}", "branch")
            result.update(branch=branch(registry, asset_id, {"name": name, "from": source["id"]})["branch"])
        staging.replace(folder)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    moved = []
    for item in source["data"].get("dependencies", []):
        try:
            newest = registry.get(item["kind"], item["id"])["version"]
        except protocol.MissingResourceError:
            newest = None
        if newest != item["version"]:
            moved.append({"kind": item["kind"], "id": item["id"], "saved": item["version"], "latest": newest})
    result.update(directory=str(folder), files=written[:MAX_CHANGES])
    if moved:
        result["newer_dependencies"] = moved
        result["note"] = "A rebuild uses the newest versions of these; pin 'name@version' to repeat the saved build"
    return result
