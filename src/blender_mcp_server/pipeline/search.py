"""Find existing definitions before making new ones: text, structured filters, dependencies and compatibility."""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import shlex
import sqlite3
from typing import TYPE_CHECKING, Any

from blender_mcp_server.pipeline import compiler, representations
from blender_mcp_server.pipeline.store import KINDS
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from blender_mcp_server.pipeline.store import Registry

EMBED_ENV = "BLENDER_MCP_EMBED_COMMAND"
EMBED_SECONDS = 60
FILTERS = {
    "kinds",
    "type",
    "tags",
    "material",
    "profile",
    "template",
    "skeleton",
    "license",
    "status",
    "uses",
    "accepts_clip",
    "min_size",
    "max_size",
    "max_triangles",
    "semantic",
    "variants",
}
STATUSES = ("available", "stale", "damaged", "missing", "unbuilt")


def _words(value: Any) -> list[str]:
    """Every name and text in a definition, without numbers or hashes."""
    if isinstance(value, dict):
        return [
            word
            for key, item in value.items()
            if key not in ("sha256", "origin", "path")
            for word in [key, *_words(item)]
        ]
    if isinstance(value, list):
        return [word for item in value for word in _words(item)]
    return [value] if isinstance(value, str) else []


def _sync(db: sqlite3.Connection) -> bool:
    """Bring the full-text index up to date with the definitions. False where SQLite has no FTS5."""
    try:
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(kind UNINDEXED, id, tags, body)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS search_state (kind TEXT, id TEXT, updated_at REAL, PRIMARY KEY (kind, id))"
        )
    except sqlite3.OperationalError:
        return False
    current = {(row["kind"], row["id"]): row for row in db.execute("SELECT * FROM entities")}
    indexed = {(row["kind"], row["id"]): row["updated_at"] for row in db.execute("SELECT * FROM search_state")}
    for key in [
        *(key for key in indexed if key not in current),
        *(k for k, r in current.items() if indexed.get(k) != r["updated_at"]),
    ]:
        db.execute("DELETE FROM search WHERE kind = ? AND id = ?", key)
        db.execute("DELETE FROM search_state WHERE kind = ? AND id = ?", key)
        if key not in current:
            continue
        row = db.execute(
            "SELECT data FROM revisions WHERE kind = ? AND id = ? AND version = ?", (*key, current[key]["version"])
        ).fetchone()
        tags = [item["tag"] for item in db.execute("SELECT tag FROM tags WHERE kind = ? AND id = ?", key)]
        # IDs are split so that 'oak' finds 'oak-wood'; the tokenizer does that for '-' but not for '_'.
        body = " ".join(_words(json.loads(row["data"]))).replace("_", " ")
        db.execute("INSERT INTO search VALUES (?, ?, ?, ?)", (key[0], key[1], " ".join(tags), body))
        db.execute("INSERT INTO search_state VALUES (?, ?, ?)", (*key, current[key]["updated_at"]))
    return True


def _matches(registry: Registry, query: str) -> tuple[dict[tuple[str, str], tuple[float, list[str]]], str]:
    """Definitions containing the words, with a score (higher is better) and where they matched."""
    words = [word for word in "".join(c if c.isalnum() else " " for c in query).split() if word][:12]
    if not words:
        raise protocol.InvalidArgumentsError("'query' needs at least one word")
    found: dict[tuple[str, str], tuple[float, list[str]]] = {}
    with registry.write() as db:
        fts = _sync(db)
        if fts:
            expression = " AND ".join(f'"{word}"*' for word in words)
            rows = db.execute(
                "SELECT kind, id, tags, bm25(search, 0, 10.0, 6.0, 1.0) AS score FROM search WHERE search MATCH ?",
                (expression,),
            ).fetchall()
            scored = [(row["kind"], row["id"], row["tags"], -row["score"]) for row in rows]
        else:
            rows = db.execute(
                "SELECT e.kind, e.id, r.data, (SELECT group_concat(tag, ' ') FROM tags t WHERE t.kind = e.kind AND "
                "t.id = e.id) AS tags FROM entities e JOIN revisions r ON r.kind = e.kind AND r.id = e.id "
                "AND r.version = e.version"
            ).fetchall()
            scored = []
            for row in rows:
                text = f"{row['id']} {row['tags'] or ''} {' '.join(_words(json.loads(row['data'])))}".lower()
                if all(word.lower() in text for word in words):
                    hits = sum(word.lower() in row["id"] for word in words)
                    scored.append((row["kind"], row["id"], row["tags"] or "", 1.0 + 5.0 * hits))
    for kind, entity_id, tags, score in scored:
        reasons = []
        for word in words:
            place = "id" if word.lower() in entity_id else "tag" if word.lower() in tags.lower() else "definition"
            reasons.append(f"'{word}' in {place}")
        found[kind, entity_id] = (score, reasons)
    return found, "fts5" if fts else "substring (this SQLite has no FTS5)"


def facts(registry: Registry, kind: str, entity_id: str, version: int) -> dict | None:
    """Measurements of a definition's geometry, if any were taken: from action 'measure' or stated in its data."""
    for record in registry.records("facts", f"{kind}:{entity_id}"):
        return {**record["data"], "outdated": record["data"]["version"] != version}
    return None


def condense(summary: dict) -> dict:
    """The searchable part of an asset-summary result."""
    objects = summary.get("objects", {})
    meshes = [item for item in objects.values() if item.get("type") == "MESH"]
    sizes = [item["dimensions"] for item in meshes if item.get("dimensions")]
    totals = summary.get("totals", {})
    return {
        "dimensions": totals.get("dimensions")
        or ([max(size[axis] for size in sizes) for axis in range(3)] if sizes else None),
        "triangles": totals.get("triangles", sum(item.get("triangles") or 0 for item in meshes)),
        "materials": sorted(summary.get("materials", {})),
        "bones": sorted({bone for rig in summary.get("armatures", {}).values() for bone in rig.get("bones", [])}),
        "actions": sorted(summary.get("actions", {})),
    }


def clip_bones(registry: Registry, clip_id: str) -> set[str]:
    """The bones a clip resource animates."""
    data = registry.get("resource", clip_id)["data"]
    if data["kind"] != "clip":
        raise protocol.InvalidArgumentsError(f"'{clip_id}' is a {data['kind']}, not a clip")
    document = json.loads(registry.path(data["files"][0]["path"]).read_text(encoding="utf-8"))
    return {str(channel["bone"]) for channel in document["channels"] if channel.get("bone")}


def _uses(registry: Registry, resource_id: str) -> dict[tuple[str, str], str]:
    """What names a definition, directly or through a template or profile, and how."""
    kinds = [kind for kind in KINDS if _exists(registry, kind, resource_id)]
    if not kinds:
        raise protocol.MissingResourceError(f"Nothing named '{resource_id[:64]}'")
    found: dict[tuple[str, str], str] = {}
    queue = [(kind, resource_id, resource_id) for kind in kinds]
    while queue:
        kind, entity_id, path = queue.pop(0)
        for name in registry.dependents(kind, entity_id):
            other_kind, _, other = name.partition(":")
            if (other_kind, other) not in found and len(found) < 2000:
                found[other_kind, other] = f"uses {path}"
                queue.append((other_kind, other, f"{path} through {name}"))
    if "resource" in kinds:
        # A profile offers resources to every asset built on it; only those with a slot for one use it.
        for kind, entity_id in [key for key in found if key[0] == "asset"]:
            try:
                plan, _ = compiler.compile_asset(registry, entity_id)
            except protocol.BridgeError:
                continue  # it cannot be built now, so what it names is all there is to go by
            if resource_id not in {item["id"] for item in plan["resources"].values()}:
                del found[kind, entity_id]
    return found


def _exists(registry: Registry, kind: str, entity_id: str) -> bool:
    try:
        registry.get(kind, entity_id)
    except protocol.MissingResourceError:
        return False
    return True


async def _vectors(texts: list[str]) -> list[list[float]]:
    """Ask the configured local program for embeddings: JSON {"texts"} in, {"vectors"} out."""
    command = os.environ.get(EMBED_ENV, "").strip()
    if not command:
        raise protocol.UnsupportedError(
            f"Semantic ranking needs a local program in {EMBED_ENV}; none is configured. Leave out 'semantic'"
        )
    try:
        process = await asyncio.create_subprocess_exec(
            *shlex.split(command),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as exc:
        raise protocol.BridgeError("command_failed", f"Cannot run the program in {EMBED_ENV}") from exc
    try:
        output, _ = await asyncio.wait_for(process.communicate(json.dumps({"texts": texts}).encode()), EMBED_SECONDS)
        vectors = json.loads(output)["vectors"]
        if len(vectors) != len(texts):
            raise ValueError
        return [[float(value) for value in vector] for vector in vectors]
    except (asyncio.TimeoutError, ValueError, KeyError, TypeError) as exc:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise protocol.BridgeError("command_failed", f"The program in {EMBED_ENV} returned no usable vectors") from exc


def _cosine(a: list[float], b: list[float]) -> float:
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=False)) / size if size else 0.0


def _state(registry: Registry, entity_id: str) -> str:
    report = representations.status(registry, entity_id)
    states = {item["state"] for item in report["representations"]}
    for name in ("damaged", "stale", "missing"):
        if name in states:
            return name
    if states:
        return "available"
    with registry.read() as db:
        built = db.execute("SELECT 1 FROM runs WHERE asset_id = ? AND status = 'succeeded'", (entity_id,)).fetchone()
    return "available" if built else "unbuilt"


def _check(
    registry: Registry, record: dict, filters: dict, bones: set[str] | None
) -> tuple[bool, list[str], dict[str, Any]]:
    """Whether one definition passes the structured filters, why, and what is known about it."""
    data, kind = record["data"], record["kind"]
    reasons: list[str] = []
    extra: dict[str, Any] = {}
    if "type" in filters:
        if data.get("kind") != filters["type"]:
            return False, [], {}
        reasons.append(f"type is {filters['type']}")
    if "license" in filters:
        if data.get("license") != filters["license"]:
            return False, [], {}
        reasons.append(f"license is {filters['license']}")
    for name in ("profile", "template"):
        if name in filters:
            if str(data.get(name, "")).split("@")[0] != filters[name]:
                return False, [], {}
            reasons.append(f"{name} is {filters[name]}")
    known = facts(registry, kind, record["id"], record["version"])
    if known:
        extra["measured"] = {key: known[key] for key in ("dimensions", "triangles", "outdated") if key in known}
    if "material" in filters:
        wanted = filters["material"]
        slots = data.get("resources", {}) if kind != "resource" else {}
        named = {str(s.get("resource") if isinstance(s, dict) else s).split("@")[0] for s in slots.values()}
        if wanted in named:
            reasons.append(f"names the material {wanted}")
        elif known and wanted in known["materials"]:
            reasons.append(f"its geometry uses the material {wanted}")
        else:
            return False, [], {}
    for name in ("min_size", "max_size", "max_triangles"):
        if name not in filters:
            continue
        measured = known and (known["triangles"] if name == "max_triangles" else known["dimensions"])
        if measured is None:
            return False, [], {}  # unknown is not a match; 'measure' supplies the number
        if name == "max_triangles":
            passed = measured <= filters[name]
        else:
            pairs = list(zip(measured, filters[name], strict=False))
            passed = all(a >= b if name == "min_size" else a <= b for a, b in pairs)
        if not passed:
            return False, [], {}
        reasons.append(f"measured {measured} against {name} {filters[name]}")
    if bones is not None:
        available = set(known["bones"]) if known else set(data.get("data", {}).get("bones", []))
        if not available:
            return False, [], {}
        missing = sorted(bones - available)
        extra["compatibility"] = {"needs": len(bones), "has": len(bones) - len(missing), "missing": missing[:10]}
        if missing:
            return False, [], extra
        reasons.append(f"has all {len(bones)} bones")
    if "status" in filters:
        if kind != "asset" or _state(registry, record["id"]) != filters["status"]:
            return False, [], {}
        reasons.append(f"status is {filters['status']}")
    return True, reasons, extra


async def search(registry: Registry, query: str | None, filters: dict | None, limit: int, offset: int) -> dict:
    """Definitions that pass every filter, best text match first. Filters always decide; ranking only orders."""
    wanted = dict(filters or {})
    if unknown := sorted(set(wanted) - FILTERS):
        raise protocol.InvalidArgumentsError(f"Unknown filter '{unknown[0]}'. Filters: {', '.join(sorted(FILTERS))}")
    kinds = wanted.get("kinds") or list(KINDS)
    if not isinstance(kinds, list) or set(kinds) - set(KINDS):
        raise protocol.InvalidArgumentsError(f"'kinds' lists some of: {', '.join(KINDS)}")
    if "status" in wanted and wanted["status"] not in STATUSES:
        raise protocol.InvalidArgumentsError(f"'status' is one of: {', '.join(STATUSES)}")
    texts, engine = _matches(registry, query) if query else ({}, None)
    uses = _uses(registry, str(wanted["uses"])) if "uses" in wanted else None
    bones = None
    if "accepts_clip" in wanted:
        bones = clip_bones(registry, str(wanted["accepts_clip"]))
    elif "skeleton" in wanted:
        record = registry.get("resource", str(wanted["skeleton"]))
        known = facts(registry, "resource", record["id"], record["version"])
        bones = set(known["bones"]) if known else set(record["data"].get("data", {}).get("bones", []))
        if not bones:
            raise protocol.InvalidArgumentsError(
                f"The bones of '{record['id']}' are unknown; run action 'measure' on it"
            )
    from blender_mcp_server.pipeline import explore

    variants = set() if wanted.get("variants") else explore.ids(registry)
    items, incompatible = [], []
    for kind in kinds:
        names = registry.tagged(kind, wanted["tags"]) if wanted.get("tags") else registry.ids(kind)
        for entity_id in names:
            if query and (kind, entity_id) not in texts or uses is not None and (kind, entity_id) not in uses:
                continue
            if kind == "asset" and entity_id in variants:
                continue
            record = registry.get(kind, entity_id)
            passed, reasons, extra = _check(registry, record, wanted, bones)
            if not passed:
                if extra.get("compatibility"):
                    incompatible.append({"kind": kind, "id": entity_id, **extra["compatibility"]})
                continue
            score, why = texts.get((kind, entity_id), (0.0, []))
            if uses is not None:
                why = [*why, uses[kind, entity_id]]
            if wanted.get("tags"):
                why = [*why, f"tagged {', '.join(wanted['tags'])}"]
            item = {"kind": kind, "id": entity_id, "version": record["version"], "score": round(score, 3)}
            if title := record["data"].get("title"):
                item["title"] = str(title)[:80]
            if kind == "asset":
                previews = representations.latest(registry, entity_id)
                shown = next(
                    (row for key, row in previews.items() if key.split(":")[0] in ("preview", "icon", "portrait")), None
                )
                if shown:
                    item["preview"] = shown["path"]
            items.append({**item, **extra, "why": [*why, *reasons]})
    if meaning := wanted.get("semantic"):
        described = [f"{item['id']} {item.get('title', '')}" for item in items]
        vectors = await _vectors([str(meaning), *described]) if items else []
        for item, vector in zip(items, vectors[1:], strict=True):
            item["semantic"] = round(_cosine(vectors[0], vector), 4)
        items.sort(key=lambda item: (-item["semantic"], item["kind"], item["id"]))
    else:
        items.sort(key=lambda item: (-item["score"], item["kind"], item["id"]))
    page = items[offset : offset + limit]
    result: dict[str, Any] = {
        "items": page,
        "total": len(items),
        "next_offset": offset + len(page) if offset + len(page) < len(items) else None,
    }
    if engine:
        result["text_search"] = engine
    if incompatible:
        result["incompatible"] = incompatible[:10]
    return result
