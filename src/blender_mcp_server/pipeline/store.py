"""The SQLite registry of one asset project.

A project is a directory. Its database holds versioned definitions, run state and the paths and
hashes of files; the files themselves stay in the directory. Paths in the database are relative
to the project, so the directory can be moved or copied.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    import os
    from collections.abc import Iterator

DATABASE = "pipeline.db"
KINDS = ("profile", "resource", "template", "asset", "generator")
ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
MAX_DEFINITION_BYTES = 256 * 1024
BUSY_SECONDS = 15
EXPORT_FORMAT = 1
# Run states in which a run still holds, or will take back, its working files.
OPEN_RUNS = ("pending", "running", "waiting")

# Each entry upgrades the schema by one version. Append; never edit a released entry.
MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE entities (
        kind TEXT NOT NULL CHECK (kind IN ('profile', 'resource', 'template', 'asset')),
        id TEXT NOT NULL,
        version INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (kind, id)
    );
    CREATE TABLE revisions (
        kind TEXT NOT NULL,
        id TEXT NOT NULL,
        version INTEGER NOT NULL,
        data TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        note TEXT,
        created_at REAL NOT NULL,
        PRIMARY KEY (kind, id, version),
        FOREIGN KEY (kind, id) REFERENCES entities (kind, id) ON DELETE CASCADE
    );
    CREATE TABLE tags (
        kind TEXT NOT NULL,
        id TEXT NOT NULL,
        tag TEXT NOT NULL,
        PRIMARY KEY (kind, id, tag),
        FOREIGN KEY (kind, id) REFERENCES entities (kind, id) ON DELETE CASCADE
    );
    CREATE INDEX tags_by_tag ON tags (tag);
    CREATE TABLE runs (
        id TEXT PRIMARY KEY,
        asset_kind TEXT NOT NULL DEFAULT 'asset' CHECK (asset_kind = 'asset'),
        asset_id TEXT NOT NULL,
        asset_version INTEGER NOT NULL,
        status TEXT NOT NULL,
        plan TEXT NOT NULL,
        plan_hash TEXT NOT NULL,
        owner TEXT,
        pid INTEGER,
        heartbeat REAL,
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        FOREIGN KEY (asset_kind, asset_id) REFERENCES entities (kind, id) ON DELETE RESTRICT
    );
    CREATE INDEX runs_by_asset ON runs (asset_id, created_at);
    CREATE INDEX runs_by_status ON runs (status);
    CREATE TABLE run_steps (
        run_id TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        step_id TEXT NOT NULL,
        status TEXT NOT NULL,
        input_hash TEXT,
        result TEXT,
        error TEXT,
        scene_path TEXT,
        scene_sha256 TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        started_at REAL,
        completed_at REAL,
        PRIMARY KEY (run_id, step_id)
    );
    CREATE INDEX steps_by_input ON run_steps (input_hash, status);
    CREATE TABLE dependencies (
        run_id TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        id TEXT NOT NULL,
        version INTEGER NOT NULL,
        FOREIGN KEY (kind, id) REFERENCES entities (kind, id) ON DELETE RESTRICT,
        PRIMARY KEY (run_id, kind, id, version)
    );
    CREATE INDEX dependencies_by_entity ON dependencies (kind, id);
    CREATE TABLE artifacts (
        run_id TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
        step_id TEXT NOT NULL,
        name TEXT NOT NULL,
        path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size INTEGER NOT NULL,
        published INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (run_id, name)
    );
    CREATE TABLE events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        at REAL NOT NULL,
        type TEXT NOT NULL,
        run_id TEXT,
        kind TEXT,
        id TEXT,
        data TEXT NOT NULL
    );
    CREATE INDEX events_by_run ON events (run_id, sequence);
    """,
    # Generators, saved revisions, representations and review records.
    """
    CREATE TABLE entities_new (
        kind TEXT NOT NULL CHECK (kind IN ('profile', 'resource', 'template', 'asset', 'generator')),
        id TEXT NOT NULL,
        version INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (kind, id)
    );
    INSERT INTO entities_new SELECT * FROM entities;
    DROP TABLE entities;
    ALTER TABLE entities_new RENAME TO entities;
    CREATE TABLE snapshots (
        id TEXT PRIMARY KEY,
        asset_kind TEXT NOT NULL DEFAULT 'asset' CHECK (asset_kind = 'asset'),
        asset_id TEXT NOT NULL,
        parents TEXT NOT NULL,
        data TEXT NOT NULL,
        author TEXT,
        note TEXT,
        created_at REAL NOT NULL,
        FOREIGN KEY (asset_kind, asset_id) REFERENCES entities (kind, id) ON DELETE RESTRICT
    );
    CREATE INDEX snapshots_by_asset ON snapshots (asset_id, created_at);
    CREATE TABLE snapshot_files (
        snapshot_id TEXT NOT NULL REFERENCES snapshots (id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size INTEGER NOT NULL,
        PRIMARY KEY (snapshot_id, name)
    );
    CREATE INDEX snapshot_files_by_hash ON snapshot_files (sha256);
    CREATE TABLE branches (
        asset_id TEXT NOT NULL,
        name TEXT NOT NULL,
        head TEXT NOT NULL REFERENCES snapshots (id) ON DELETE RESTRICT,
        updated_at REAL NOT NULL,
        PRIMARY KEY (asset_id, name)
    );
    CREATE TABLE representations (
        asset_kind TEXT NOT NULL DEFAULT 'asset' CHECK (asset_kind = 'asset'),
        asset_id TEXT NOT NULL,
        role TEXT NOT NULL,
        name TEXT NOT NULL,
        version INTEGER NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('source', 'variant', 'derived')),
        run_id TEXT REFERENCES runs (id) ON DELETE RESTRICT,
        step_id TEXT,
        path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size INTEGER NOT NULL,
        fingerprint TEXT,
        depends TEXT NOT NULL,
        created_at REAL NOT NULL,
        PRIMARY KEY (asset_id, role, name, version),
        FOREIGN KEY (asset_kind, asset_id) REFERENCES entities (kind, id) ON DELETE RESTRICT
    );
    CREATE TABLE records (
        id TEXT PRIMARY KEY,
        type TEXT NOT NULL,
        subject TEXT NOT NULL,
        status TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1,
        data TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE INDEX records_by_subject ON records (type, subject, created_at);
    """,
)
SCHEMA_VERSION = len(MIGRATIONS)


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def file_digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            sha.update(chunk)
    return sha.hexdigest()


def conflict(message: str, **details: Any) -> protocol.BridgeError:
    return protocol.BridgeError("conflict", message, details=details)


def require_id(value: Any, label: str = "id") -> str:
    if not isinstance(value, str) or not ID_PATTERN.match(value):
        raise protocol.InvalidArgumentsError(
            f"'{label}' must be 1-64 lowercase letters, digits, '-' or '_', starting with a letter or digit"
        )
    return value


def require_kind(kind: Any) -> str:
    if kind not in KINDS:
        raise protocol.InvalidArgumentsError(f"'kind' must be one of: {', '.join(KINDS)}")
    return str(kind)


class Registry:
    """Open a project's database. Every operation uses its own short transaction."""

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root)
        self.database = self.root / DATABASE
        if not self.database.is_file():
            raise protocol.MissingResourceError("No asset project here; create one with action 'init'")
        self._migrate()

    @classmethod
    def create(cls, root: str | os.PathLike[str], name: str | None = None) -> Registry:
        path = Path(root)
        path.mkdir(parents=True, exist_ok=True)
        database = path / DATABASE
        if database.exists():
            raise conflict("This directory already holds an asset project")
        database.touch()
        registry = cls(path)
        with registry.write() as db:
            db.execute("INSERT OR IGNORE INTO meta VALUES ('project_id', ?)", (uuid.uuid4().hex,))
            db.execute("INSERT OR IGNORE INTO meta VALUES ('name', ?)", ((name or path.name)[:100],))
            db.execute("INSERT OR IGNORE INTO meta VALUES ('created_at', ?)", (str(time.time()),))
        return registry

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=BUSY_SECONDS, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @contextlib.contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        db = self._connect()
        try:
            db.execute("BEGIN")  # one consistent snapshot for the whole operation
            yield db
        finally:
            db.close()

    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One atomic change. The write lock is taken up front, so checks inside cannot go stale."""
        db = self._connect()
        try:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise protocol.BridgeError(
                    "busy", "The project database is locked by another process", retryable=True
                ) from exc
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            db.commit()
        finally:
            db.close()

    def _migrate(self) -> None:
        try:
            db = self._connect()
            try:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == SCHEMA_VERSION:
                    return
                if version > SCHEMA_VERSION:
                    raise protocol.UnsupportedError("This project was written by a newer blender-mcp-server")
                db.execute("PRAGMA journal_mode = WAL")  # readers keep working while a run writes
                # Rebuilding a table that others reference needs the checks off; they are verified below instead.
                db.execute("PRAGMA foreign_keys = OFF")
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]  # another process may have migrated
                for number in range(version, SCHEMA_VERSION):
                    for statement in MIGRATIONS[number].split(";"):
                        if statement.strip():
                            db.execute(statement)
                    db.execute(f"PRAGMA user_version = {number + 1}")
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    db.rollback()
                    raise sqlite3.IntegrityError("The migration would leave dangling references")
                db.commit()
            finally:
                db.close()
        except sqlite3.DatabaseError as exc:
            raise protocol.BridgeError("command_failed", "The project database cannot be opened or migrated") from exc

    # -- paths ---------------------------------------------------------------------------

    def path(self, relative: str) -> Path:
        """Resolve a stored path. Nothing outside the project is ever reachable through the database."""
        candidate = (self.root / relative).resolve()
        if not candidate.is_relative_to(self.root.resolve()):
            raise PermissionError("A stored path leaves the project directory")
        return candidate

    def relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.root.resolve()).as_posix()

    # -- events --------------------------------------------------------------------------

    @staticmethod
    def event(
        db: sqlite3.Connection,
        event_type: str,
        *,
        run_id: str | None = None,
        kind: str | None = None,
        entity_id: str | None = None,
        data: dict | None = None,
    ) -> None:
        db.execute(
            "INSERT INTO events (at, type, run_id, kind, id, data) VALUES (?, ?, ?, ?, ?, ?)",
            (time.time(), event_type, run_id, kind, entity_id, canonical(data or {})),
        )

    def events(self, *, run_id: str | None = None, limit: int = 20, offset: int = 0) -> dict:
        where, params = ("WHERE run_id = ?", [run_id]) if run_id else ("", [])
        with self.read() as db:
            total = db.execute(f"SELECT COUNT(*) FROM events {where}", params).fetchone()[0]
            rows = db.execute(
                f"SELECT * FROM events {where} ORDER BY sequence LIMIT ? OFFSET ?", [*params, limit, offset]
            ).fetchall()
        items = [
            {
                key: value
                for key, value in {
                    "sequence": row["sequence"],
                    "at": row["at"],
                    "type": row["type"],
                    "run_id": row["run_id"],
                    "kind": row["kind"],
                    "id": row["id"],
                    "data": json.loads(row["data"]),
                }.items()
                if value is not None
            }
            for row in rows
        ]
        return {"events": items, **_page(total, offset, len(items))}

    # -- entities ------------------------------------------------------------------------

    @staticmethod
    def _entity(db: sqlite3.Connection, kind: str, entity_id: str) -> sqlite3.Row:
        row: sqlite3.Row | None = db.execute(
            "SELECT * FROM entities WHERE kind = ? AND id = ?", (kind, entity_id)
        ).fetchone()
        if row is None:
            raise protocol.MissingResourceError(f"No {kind} named '{entity_id[:64]}'")
        return row

    @staticmethod
    def _insert_revision(
        db: sqlite3.Connection, kind: str, entity_id: str, version: int, data: dict, note: str | None
    ) -> str:
        text = canonical(data)
        if len(text.encode()) > MAX_DEFINITION_BYTES:
            raise protocol.InvalidArgumentsError(f"A definition may use at most {MAX_DEFINITION_BYTES} bytes")
        sha = hashlib.sha256(text.encode()).hexdigest()
        db.execute(
            "INSERT INTO revisions VALUES (?, ?, ?, ?, ?, ?, ?)",
            (kind, entity_id, version, text, sha, note, time.time()),
        )
        return sha

    @staticmethod
    def _set_tags(db: sqlite3.Connection, kind: str, entity_id: str, tags: list[str]) -> None:
        db.execute("DELETE FROM tags WHERE kind = ? AND id = ?", (kind, entity_id))
        db.executemany("INSERT INTO tags VALUES (?, ?, ?)", [(kind, entity_id, tag) for tag in sorted(set(tags))])

    def create_entity(self, kind: str, entity_id: str, data: dict, tags: list[str] | None = None) -> dict:
        require_id(entity_id)
        now = time.time()
        with self.write() as db:
            if db.execute("SELECT 1 FROM entities WHERE kind = ? AND id = ?", (kind, entity_id)).fetchone():
                raise conflict(f"A {kind} named '{entity_id}' already exists; use 'update' to add a version")
            db.execute("INSERT INTO entities VALUES (?, ?, 1, 0, ?, ?)", (kind, entity_id, now, now))
            sha = self._insert_revision(db, kind, entity_id, 1, data, None)
            self._set_tags(db, kind, entity_id, tags or [])
            self.event(db, "created", kind=kind, entity_id=entity_id, data={"version": 1})
        return {"kind": kind, "id": entity_id, "version": 1, "sha256": sha}

    def add_version(
        self,
        kind: str,
        entity_id: str,
        data: dict,
        *,
        expected_version: int | None = None,
        tags: list[str] | None = None,
        note: str | None = None,
    ) -> dict:
        """Append an immutable revision. An unchanged definition creates no new version."""
        with self.write() as db:
            entity = self._entity(db, kind, entity_id)
            if entity["archived"]:
                raise conflict(f"The {kind} '{entity_id}' is archived; restore it before changing it")
            current = entity["version"]
            if expected_version is not None and expected_version != current:
                raise conflict(
                    f"The {kind} '{entity_id}' is at version {current}, not {expected_version}; read it again",
                    current_version=current,
                )
            if tags is not None:
                self._set_tags(db, kind, entity_id, tags)
                db.execute(
                    "UPDATE entities SET updated_at = ? WHERE kind = ? AND id = ?", (time.time(), kind, entity_id)
                )
            previous = db.execute(
                "SELECT sha256 FROM revisions WHERE kind = ? AND id = ? AND version = ?", (kind, entity_id, current)
            ).fetchone()
            if previous["sha256"] == digest(data):
                return {
                    "kind": kind,
                    "id": entity_id,
                    "version": current,
                    "sha256": previous["sha256"],
                    "changed": False,
                }
            sha = self._insert_revision(db, kind, entity_id, current + 1, data, note)
            db.execute(
                "UPDATE entities SET version = ?, updated_at = ? WHERE kind = ? AND id = ?",
                (current + 1, time.time(), kind, entity_id),
            )
            self.event(db, "updated", kind=kind, entity_id=entity_id, data={"version": current + 1, "note": note})
        return {"kind": kind, "id": entity_id, "version": current + 1, "sha256": sha, "changed": True}

    def get(self, kind: str, entity_id: str, version: int | None = None) -> dict:
        with self.read() as db:
            entity = self._entity(db, kind, entity_id)
            wanted = entity["version"] if version is None else version
            revision = db.execute(
                "SELECT * FROM revisions WHERE kind = ? AND id = ? AND version = ?", (kind, entity_id, wanted)
            ).fetchone()
            if revision is None:
                raise protocol.MissingResourceError(f"The {kind} '{entity_id}' has no version {wanted}")
            tags = db.execute(
                "SELECT tag FROM tags WHERE kind = ? AND id = ? ORDER BY tag", (kind, entity_id)
            ).fetchall()
        return {
            "kind": kind,
            "id": entity_id,
            "version": wanted,
            "latest_version": entity["version"],
            "archived": bool(entity["archived"]),
            "tags": [row["tag"] for row in tags],
            "sha256": revision["sha256"],
            "created_at": revision["created_at"],
            "note": revision["note"],
            "data": json.loads(revision["data"]),
        }

    def search(
        self,
        kind: str,
        *,
        query: str | None = None,
        tag: str | None = None,
        archived: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """List one kind compactly. `query` matches the ID or the latest definition's text."""
        clauses = ["e.kind = ?", "e.archived = ?"]
        params: list[Any] = [kind, int(archived)]
        if query:
            pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clauses.append("(e.id LIKE ? ESCAPE '\\' OR r.data LIKE ? ESCAPE '\\')")
            params += [pattern, pattern]
        if tag:
            clauses.append("EXISTS (SELECT 1 FROM tags t WHERE t.kind = e.kind AND t.id = e.id AND t.tag = ?)")
            params.append(tag)
        source = (
            "FROM entities e JOIN revisions r ON r.kind = e.kind AND r.id = e.id AND r.version = e.version "
            f"WHERE {' AND '.join(clauses)}"
        )
        with self.read() as db:
            total = db.execute(f"SELECT COUNT(*) {source}", params).fetchone()[0]
            rows = db.execute(
                f"SELECT e.id, e.version, e.updated_at, r.data {source} ORDER BY e.id LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        items = []
        for row in rows:
            data = json.loads(row["data"])
            item = {"id": row["id"], "version": row["version"]}
            for key in ("title", "kind", "template"):
                if isinstance(data.get(key), str):
                    item[key] = data[key][:80]
            items.append(item)
        return {"items": items, **_page(total, offset, len(items))}

    def tagged(self, kind: str, tags: list[str]) -> list[str]:
        """IDs of the unarchived entities that carry every tag."""
        placeholders = ",".join("?" * len(tags))
        with self.read() as db:
            rows = db.execute(
                f"SELECT t.id FROM tags t JOIN entities e ON e.kind = t.kind AND e.id = t.id "
                f"WHERE t.kind = ? AND e.archived = 0 AND t.tag IN ({placeholders}) "
                "GROUP BY t.id HAVING COUNT(*) = ? ORDER BY t.id",
                [kind, *tags, len(set(tags))],
            ).fetchall()
        return [row["id"] for row in rows]

    def ids(self, kind: str) -> list[str]:
        with self.read() as db:
            rows = db.execute("SELECT id FROM entities WHERE kind = ? AND archived = 0 ORDER BY id", (kind,))
            return [row["id"] for row in rows]

    def dependents(self, kind: str, entity_id: str) -> list[str]:
        """Definitions whose latest version names this one, as 'kind:id'."""
        found = []
        with self.read() as db:
            rows = db.execute(
                "SELECT e.kind, e.id, r.data FROM entities e "
                "JOIN revisions r ON r.kind = e.kind AND r.id = e.id AND r.version = e.version "
                "ORDER BY e.kind, e.id"
            ).fetchall()
        for row in rows:
            if (row["kind"], row["id"]) == (kind, entity_id):
                continue
            if _names(row["kind"], json.loads(row["data"]), kind, entity_id):
                found.append(f"{row['kind']}:{row['id']}")
        return found

    def archive(self, kind: str, entity_id: str, archived: bool = True) -> dict:
        with self.write() as db:
            self._entity(db, kind, entity_id)
            db.execute(
                "UPDATE entities SET archived = ?, updated_at = ? WHERE kind = ? AND id = ?",
                (int(archived), time.time(), kind, entity_id),
            )
            self.event(db, "archived" if archived else "restored", kind=kind, entity_id=entity_id)
        return {"kind": kind, "id": entity_id, "archived": archived}

    def delete(self, kind: str, entity_id: str) -> dict:
        """Permanently remove an archived definition that nothing names and no run has used."""
        dependents = self.dependents(kind, entity_id)
        with self.write() as db:
            if not self._entity(db, kind, entity_id)["archived"]:
                raise conflict("Archive it first; deletion is permanent")
            if dependents:
                raise conflict(f"Still named by: {', '.join(dependents[:8])}", dependents=dependents[:20])
            try:
                db.execute("DELETE FROM entities WHERE kind = ? AND id = ?", (kind, entity_id))
                db.execute("DELETE FROM records WHERE subject = ?", (f"{kind}:{entity_id}",))
            except sqlite3.IntegrityError as exc:
                raise conflict("Runs or saved revisions record this definition, so it can only stay archived") from exc
            self.event(db, "deleted", kind=kind, entity_id=entity_id)
        return {"kind": kind, "id": entity_id, "deleted": True}

    # -- records -------------------------------------------------------------------------

    def add_record(self, record_type: str, subject: str, data: dict, status: str = "open") -> str:
        """Keep a document about a definition: a review, an exploration, runtime evidence, regions or facts."""
        record_id, now = f"{record_type}-{uuid.uuid4().hex[:12]}", time.time()
        with self.write() as db:
            db.execute(
                "INSERT INTO records VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                (record_id, record_type, subject, status, canonical(data), now, now),
            )
            self.event(db, f"{record_type}_created", data={"record": record_id, "subject": subject})
        return record_id

    def record(self, record_id: str, record_type: str | None = None) -> dict:
        with self.read() as db:
            row = db.execute("SELECT * FROM records WHERE id = ?", (record_id,)).fetchone()
        if row is None or (record_type is not None and row["type"] != record_type):
            raise protocol.MissingResourceError(f"Unknown {record_type or 'record'} '{str(record_id)[:64]}'")
        return {**dict(row), "data": json.loads(row["data"])}

    def records(self, record_type: str, subject: str | None = None) -> list[dict]:
        """Newest first."""
        where, params = ("type = ? AND subject = ?", [record_type, subject]) if subject else ("type = ?", [record_type])
        with self.read() as db:
            rows = db.execute(f"SELECT * FROM records WHERE {where} ORDER BY created_at DESC, rowid DESC", params)
            return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def update_record(self, record: dict, *, status: str | None = None) -> dict:
        """Store a changed document, refusing if someone else changed it since it was read."""
        with self.write() as db:
            changed = db.execute(
                "UPDATE records SET data = ?, status = ?, revision = revision + 1, updated_at = ? "
                "WHERE id = ? AND revision = ?",
                (
                    canonical(record["data"]),
                    status or record["status"],
                    time.time(),
                    record["id"],
                    record["revision"],
                ),
            ).rowcount
            if not changed:
                raise conflict("The record was changed by someone else; read it again")
            self.event(db, f"{record['type']}_updated", data={"record": record["id"], "status": status})
        return self.record(record["id"])

    # -- project -------------------------------------------------------------------------

    def info(self) -> dict:
        with self.read() as db:
            meta = {row["key"]: row["value"] for row in db.execute("SELECT * FROM meta")}
            counts = {
                row["kind"]: row[1]
                for row in db.execute("SELECT kind, COUNT(*) FROM entities WHERE archived = 0 GROUP BY kind")
            }
            runs = {row["status"]: row[1] for row in db.execute("SELECT status, COUNT(*) FROM runs GROUP BY status")}
            schema = db.execute("PRAGMA user_version").fetchone()[0]
        return {
            "project": str(self.root),
            "project_id": meta.get("project_id"),
            "name": meta.get("name"),
            "schema_version": schema,
            "entities": {kind: counts.get(kind, 0) for kind in KINDS},
            "runs": runs,
        }

    def backup(self) -> dict:
        """Copy the database consistently while it is in use. Project files are not copied."""
        directory = self.root / "backups"
        directory.mkdir(exist_ok=True)
        target = directory / f"pipeline-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.db"
        source, copy = self._connect(), sqlite3.connect(target)
        try:
            source.backup(copy)
        finally:
            copy.close()
            source.close()
        return {"backup": self.relative(target), "size": target.stat().st_size}

    def export(self) -> dict:
        """Definitions and their history as portable JSON. Run history and files are not included."""
        with self.read() as db:
            entities = db.execute("SELECT * FROM entities ORDER BY kind, id").fetchall()
            result = []
            for entity in entities:
                key = (entity["kind"], entity["id"])
                revisions = db.execute("SELECT * FROM revisions WHERE kind = ? AND id = ? ORDER BY version", key)
                tags = db.execute("SELECT tag FROM tags WHERE kind = ? AND id = ? ORDER BY tag", key)
                result.append(
                    {
                        "kind": entity["kind"],
                        "id": entity["id"],
                        "archived": bool(entity["archived"]),
                        "tags": [row["tag"] for row in tags],
                        "versions": [
                            {"version": row["version"], "note": row["note"], "data": json.loads(row["data"])}
                            for row in revisions
                        ],
                    }
                )
        return {"format": EXPORT_FORMAT, "entities": result}

    def import_definitions(self, document: Any) -> dict:
        """Add exported definitions, all or none. Existing identical ones are skipped; different ones conflict."""
        if not isinstance(document, dict) or document.get("format") != EXPORT_FORMAT:
            raise protocol.InvalidArgumentsError(f"Not a pipeline export of format {EXPORT_FORMAT}")
        added, skipped, now = [], [], time.time()
        try:
            with self.write() as db:
                for entry in document["entities"]:
                    kind, entity_id = require_kind(entry["kind"]), require_id(entry["id"])
                    versions = sorted(entry["versions"], key=lambda item: item["version"])
                    if [item["version"] for item in versions] != list(range(1, len(versions) + 1)) or not versions:
                        raise protocol.InvalidArgumentsError(f"The {kind} '{entity_id}' has gaps in its versions")
                    existing = db.execute(
                        "SELECT version, sha256 FROM revisions WHERE kind = ? AND id = ? ORDER BY version",
                        (kind, entity_id),
                    ).fetchall()
                    if existing:
                        if [row["sha256"] for row in existing] != [digest(item["data"]) for item in versions]:
                            raise conflict(f"The {kind} '{entity_id}' already exists with different content")
                        skipped.append(f"{kind}:{entity_id}")
                        continue
                    db.execute(
                        "INSERT INTO entities VALUES (?, ?, ?, ?, ?, ?)",
                        (kind, entity_id, len(versions), int(bool(entry.get("archived"))), now, now),
                    )
                    for item in versions:
                        self._insert_revision(db, kind, entity_id, item["version"], item["data"], item.get("note"))
                    self._set_tags(db, kind, entity_id, [str(tag) for tag in entry.get("tags", [])])
                    self.event(db, "imported", kind=kind, entity_id=entity_id)
                    added.append(f"{kind}:{entity_id}")
        except (KeyError, TypeError, AttributeError) as exc:
            raise protocol.InvalidArgumentsError("The export document is malformed") from exc
        return {"added": added, "skipped": skipped}


def _names(source: str, data: Any, kind: str, entity_id: str) -> bool:
    """Whether a definition of kind `source` refers to the entity, as 'id' or 'id@version'."""

    def matches(value: Any) -> bool:
        return isinstance(value, str) and value.split("@", 1)[0] == entity_id

    if kind == "profile":
        return matches(data.get("profile")) or (source == "profile" and matches(data.get("extends")))
    if kind == "template":
        return matches(data.get("template")) or (source == "template" and matches(data.get("extends")))
    if kind == "generator":
        return source == "template" and any(matches(step.get("generate")) for step in data.get("steps", []))
    if kind == "resource":
        if source == "generator" and matches((data.get("source") or {}).get("resource")):
            return True
        slots = data.get("resources") or {}
        return any(
            matches(slot) or (isinstance(slot, dict) and matches(slot.get("resource"))) for slot in slots.values()
        )
    return False


def _page(total: int, offset: int, count: int) -> dict:
    return {"total": total, "next_offset": offset + count if offset + count < total else None}
