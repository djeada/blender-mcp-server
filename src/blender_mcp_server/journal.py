"""An append-only journal of what a session did to a project: recipe runs, saved scripts, renders and saves.

It is JSON Lines next to the saved project (`scene.blend` gets `scene.mcp-journal.jsonl`), written by this server and
never by Blender, so it records what was asked and what came back, in order. Its purpose is to rebuild a scene
(`plan` and `blender_journal_replay`) and to hand over a reproducible manifest (`manifest_row`).

What it keeps and what it does not:

- Recipe runs: the recipe, its version and source hash, the full arguments (after defaults, so a changed default
  cannot alter a replay), the seed, the result's `*_hash` fields and a hash of the whole result.
- Scripts run by path: the path and the SHA-256 of the file, never its contents. Inline code is only a hash and a
  length unless `BLENDER_MCP_JOURNAL_CODE=1`.
- Values under keys that look like secrets are replaced, long strings are cut, and nothing is read from disk to be
  copied in. An entry whose arguments lost anything is marked and is never replayed.
- Nothing is written while the project is unsaved. The last few entries wait in memory and join the journal at the
  first save, or in the folder named by `BLENDER_MCP_JOURNAL_DIR`. `BLENDER_MCP_JOURNAL=0` turns it off. The file
  goes through the policy's `output_roots` like every other file this server causes to be written.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import re
import stat
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blender_mcp_server.shared import policy, script_source

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from blender_mcp_server.connection import BlenderConnection

logger = logging.getLogger(__name__)

# Failures after which the scene is as it was: the request never reached a script, or the script refused it.
NOTHING_RAN = {
    "invalid_arguments",
    "resource_limit",
    "permission_denied",
    "not_found",
    "queue_timeout",
    "busy",
    "tool_not_enabled",
    "discovery_required",
    "unsupported",
}

SUFFIX = ".mcp-journal.jsonl"
KINDS = ("recipe_run", "script", "render", "save", "open")
REPLAYABLE = ("recipe_run", "script")
MANIFEST_SCHEMA = "blender-mcp-journal-manifest/1"
MAX_LINE_BYTES = 16_384
MAX_ENTRIES = 20_000
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_BUFFER = 500
MAX_STRING = 2_000
MAX_ITEMS = 200
REDACTED = "<redacted>"
SECRET = re.compile(r"token|secret|passw|credential|api[_-]?key|authorization|private[_-]?key|cookie", re.I)
VOLATILE = {"seconds", "elapsed", "duration", "time", "stdout", "stderr", "png_base64"}
FALSE_WORDS = {"0", "off", "false", "no"}


# --- what goes into an entry


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=repr, ensure_ascii=True)


def sha256(text: str | bytes) -> str:
    return hashlib.sha256(text if isinstance(text, bytes) else text.encode()).hexdigest()


def sanitize(value: Any, flags: set[str] | None = None, depth: int = 0) -> tuple[Any, set[str]]:
    """A copy that is safe to write down: secrets replaced, long things cut. `flags` says what was lost."""
    flags = set() if flags is None else flags
    if depth > 8:
        flags.add("truncated")
        return "<too deep>", flags
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in list(value.items())[:MAX_ITEMS]:
            name = str(key)[:80]
            if SECRET.search(name):
                clean[name] = REDACTED
                flags.add("redacted")
            else:
                clean[name] = sanitize(item, flags, depth + 1)[0]
        if len(value) > MAX_ITEMS:
            flags.add("truncated")
        return clean, flags
    if isinstance(value, (list, tuple)):
        if len(value) > MAX_ITEMS:
            flags.add("truncated")
        return [sanitize(item, flags, depth + 1)[0] for item in value[:MAX_ITEMS]], flags
    if isinstance(value, str):
        if len(value) > MAX_STRING:
            flags.add("truncated")
            return f"{value[:100]}…[{len(value)} characters]", flags
        return value, flags
    if isinstance(value, float) and not math.isfinite(value):
        return str(value), flags
    if value is None or isinstance(value, (bool, int, float)):
        return value, flags
    return repr(value)[:80], flags


def hashes_of(result: Any) -> dict[str, str]:
    """The fields a recipe reports as proof of what it made (`height_hash`, `placement_hash`, ...)."""
    if not isinstance(result, dict):
        return {}
    return {
        key: value
        for key, value in sorted(result.items())
        if key.endswith("_hash") and isinstance(value, str) and len(value) <= 80
    }


def _stable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items() if k not in VOLATILE and not k.endswith(("_seconds", "_ms"))}
    if isinstance(value, list):
        return [_stable(item) for item in value]
    return value


def result_sha256(result: Any) -> str:
    """A hash of a whole result without its timings, which differ from one run to the next."""
    return sha256(canonical(_stable(result)))


def _outcome(entry: dict, result: Any, error: str | None) -> dict:
    if (hashes := hashes_of(result)) and not error:
        entry["hashes"] = hashes
        entry["result_sha256"] = result_sha256(result)
    if error:
        entry["error"] = error[:300]
    return entry


def recipe_entry(
    recipe: Any,
    values: dict,
    *,
    result: Any = None,
    seconds: float = 0.0,
    status: str = "ok",
    error: str | None = None,
    job_id: str | None = None,
) -> dict:
    """status: ok, started (a background job, outcome unknown), rejected (it changed nothing) or failed."""
    arguments, flags = sanitize(values)
    entry: dict[str, Any] = {
        "kind": "recipe_run",
        "status": status,
        "recipe": recipe.id,
        "version": recipe.version,
        "recipe_sha256": sha256(recipe.source()),
        "arguments": arguments,
        "seconds": round(seconds, 2),
    }
    if flags:
        entry["arguments_incomplete"] = sorted(flags)
    if isinstance(values.get("seed"), (int, float)) and not isinstance(values.get("seed"), bool):
        entry["seed"] = values["seed"]
    if job_id:
        entry["job_id"] = job_id
    return _outcome(entry, result, error)


def _read_hash(path: str) -> str | None:
    try:
        return sha256(script_source.read_script(path))
    except (OSError, ValueError):
        return None


def script_entry(
    *,
    code: str | None,
    script_path: str | None,
    arguments: dict | None,
    project_directory: str | None = None,
    result: Any = None,
    seconds: float = 0.0,
    status: str = "ok",
    error: str | None = None,
    job_id: str | None = None,
    keep_code: bool | None = None,
) -> dict:
    keep = (
        os.environ.get("BLENDER_MCP_JOURNAL_CODE", "0").lower() not in FALSE_WORDS if keep_code is None else keep_code
    )
    clean, flags = sanitize(arguments or {})
    entry: dict[str, Any] = {"kind": "script", "status": status, "arguments": clean, "seconds": round(seconds, 2)}
    if script_path:
        path = script_path
        if not os.path.isabs(path) and project_directory:
            path = os.path.join(project_directory, path)
        path = os.path.abspath(os.path.expanduser(path))
        entry.update(path=path, sha256=_read_hash(path))
    elif code is not None:
        entry.update(code_sha256=sha256(code), code_bytes=len(code.encode()))
        if keep:
            text, cut = sanitize(code)
            if not cut:
                entry["code"] = text
    if flags:
        entry["arguments_incomplete"] = sorted(flags)
    if job_id:
        entry["job_id"] = job_id
    return _outcome(entry, result, error)


def render_entry(tool: str, output: str | None, settings: dict, transport: str, seconds: float) -> dict:
    clean, _ = sanitize({k: v for k, v in settings.items() if v is not None})
    return {
        "kind": "render",
        "status": "ok",
        "tool": tool,
        "output": output,
        "settings": clean,
        "transport": transport,
        "seconds": round(seconds, 2),
    }


def project_entry(kind: str, path: str | None) -> dict:
    return {"kind": kind, "status": "ok", "path": path}


# --- the file


class JournalFullError(Exception):
    """The journal reached its size limit; nothing more is added."""


def _regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _parse(line: bytes) -> dict | None:
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    if isinstance(entry, dict) and type(entry.get("n")) is int and entry.get("kind") in KINDS:
        return entry
    return None


def entries(path: Path):
    """Valid entries in order. Lines that are cut off, too long or not entries are skipped and counted by `invalid`."""
    state = {"invalid": 0}
    if not _regular(path) or os.path.getsize(path) > MAX_FILE_BYTES:
        return iter(()), state

    def generate():
        with open(path, "rb") as handle:
            while line := handle.readline(MAX_LINE_BYTES + 2):
                if not line.strip():
                    continue
                entry = _parse(line) if len(line) <= MAX_LINE_BYTES + 1 else None
                if entry is None:
                    state["invalid"] += 1
                    while line and not line.endswith(b"\n"):  # drop the rest of an over-long line
                        line = handle.readline(MAX_LINE_BYTES + 2)
                    continue
                yield entry

    return generate(), state


def last_number(path: Path) -> int:
    count = 0
    if not _regular(path):
        return 0
    stream, _ = entries(path)
    for entry in stream:
        count = max(count, entry["n"])
    return count


def _fit(entry: dict) -> str:
    """One line no longer than MAX_LINE_BYTES; arguments that do not fit are replaced by their hash and size."""
    line = json.dumps(entry, separators=(",", ":"), ensure_ascii=True, allow_nan=False, default=repr)
    if len(line) <= MAX_LINE_BYTES:
        return line
    shrunk = dict(entry)
    if "arguments" in shrunk:
        text = canonical(shrunk["arguments"])
        shrunk["arguments"] = {"sha256": sha256(text), "bytes": len(text)}
        shrunk["arguments_incomplete"] = sorted({*shrunk.get("arguments_incomplete", []), "too_large"})
    for key in ("code", "error", "settings", "hashes"):
        line = json.dumps(shrunk, separators=(",", ":"), ensure_ascii=True, allow_nan=False, default=repr)
        if len(line) <= MAX_LINE_BYTES:
            return line
        shrunk.pop(key, None)
    line = json.dumps(shrunk, separators=(",", ":"), ensure_ascii=True, allow_nan=False, default=repr)
    if len(line) <= MAX_LINE_BYTES:
        return line
    stub = {key: entry[key] for key in ("n", "time", "kind", "status") if key in entry}
    return json.dumps({**stub, "error": "entry too large to record"}, separators=(",", ":"))


def _append_rows(path: Path, rows: Iterable[dict]) -> Iterator[dict]:
    """Scan once for a batch. Yield each completed row so a failed flush can resume without duplicates."""
    if path.exists() and not _regular(path):
        raise OSError("A journal must be a regular file")
    first = last_number(path) + 1
    flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        size = os.fstat(descriptor).st_size
        prefix = b""
        if size:
            os.lseek(descriptor, -1, os.SEEK_END)
            if os.read(descriptor, 1) != b"\n":
                prefix = b"\n"
        for number, entry in enumerate(rows, start=first):
            if number > MAX_ENTRIES:
                raise JournalFullError(f"The journal has {MAX_ENTRIES} entries")
            line = _fit({**entry, "n": number})
            data = memoryview(prefix + line.encode() + b"\n")
            if size + len(data) > MAX_FILE_BYTES:
                raise JournalFullError(f"The journal would exceed {MAX_FILE_BYTES // (1024 * 1024)} MiB")
            size += len(data)
            while data:
                count = os.write(descriptor, data)
                if count <= 0:
                    raise OSError("Journal write made no progress")
                data = data[count:]
            prefix = b""
            yield json.loads(line)
    finally:
        os.close(descriptor)


def append(path: Path, entry: dict) -> dict:
    """Append one numbered entry, preserving any torn final line for diagnostics."""
    (written,) = _append_rows(path, [entry])
    return written


def read(path: Path, offset: int = 0, limit: int = 50, kind: str | None = None) -> dict:
    stream, state = entries(path)
    page: list[dict] = []
    total = 0
    for entry in stream:
        if kind and entry["kind"] != kind:
            continue
        if offset <= total < offset + limit:
            page.append(entry)
        total += 1
    end = offset + len(page)
    return {
        "total": total,
        "offset": offset,
        "next_offset": end if end < total else None,
        "entries": page,
        "invalid_lines": state["invalid"],
    }


# --- where it lives


def location(info: dict | None, config: policy.Policy, port: int) -> tuple[Path | None, str | None]:
    """The journal file for the project described by `project.get_info`, or None and the reason there is none."""
    if os.environ.get("BLENDER_MCP_JOURNAL", "1").lower() in FALSE_WORDS:
        return None, "turned off by BLENDER_MCP_JOURNAL"
    filepath = (info or {}).get("filepath")
    if filepath:
        blend = Path(filepath)
        path = blend.with_name(blend.stem + SUFFIX)
    elif approved := os.environ.get("BLENDER_MCP_JOURNAL_DIR"):
        directory = Path(approved).expanduser()
        if not directory.is_absolute():
            return None, "BLENDER_MCP_JOURNAL_DIR must be an absolute path"
        path = directory / f"unsaved-{port}{SUFFIX}"
    else:
        return None, "the project is not saved"
    if config.output_roots is not None:
        try:
            if not config.output_roots:
                raise PermissionError("The policy allows no output folders")
            policy.require_within(
                str(path), config.output_roots, "The journal would be outside the policy's output_roots"
            )
        except PermissionError as exc:
            return None, str(exc)
    return path, None


def _timestamped(entry: dict) -> dict:
    return {"time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **entry}


def record_headless(entry: dict, blend_file: str, config: policy.Policy) -> None:
    """A headless render belongs only to its input project, independently of any live session."""
    try:
        project = policy.resolve_path(blend_file, "")
        path, _ = location({"filepath": project}, config, 0)
        if path and Path(project).is_file():
            append(path, _timestamped(entry))
    except Exception:
        logger.debug("journal: could not record headless render", exc_info=True)


@dataclass
class Recorder:
    """Pending entries and write status for a single live Blender connection."""

    connection: BlenderConnection
    buffer: deque[dict] = field(default_factory=deque)
    dropped: int = 0
    path: Path | None = None
    reason: str | None = None
    written: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def forget_unsaved(self) -> None:
        self.buffer.clear()
        self.dropped = 0

    def status(self) -> dict:
        return {
            "path": str(self.path) if self.path else None,
            "written": self.written,
            "waiting_for_a_save": len(self.buffer),
            "dropped": self.dropped,
            "reason": self.reason,
        }

    async def record(self, entry: dict, *, forget_unsaved: bool = False) -> None:
        """Journal failures never turn a completed Blender command into a failed tool call."""
        async with self.lock:
            if forget_unsaved:
                self.forget_unsaved()
                self.path = None
            if os.environ.get("BLENDER_MCP_JOURNAL", "1").lower() in FALSE_WORDS:
                self.reason = "turned off by BLENDER_MCP_JOURNAL"
                return
            conn = self.connection
            if conn.host not in {"127.0.0.1", "localhost", "::1"}:
                self.reason = "Blender is on another machine"
                return
            try:
                conn.policy.require_command("project.get_info")
                info = await conn.send_command("project.get_info", {})
            except Exception:
                # A disconnected or unauthorized session cannot tell us which project the entry belongs to.
                self.reason = "project information unavailable"
                logger.debug("journal: project info unavailable", exc_info=True)
                return
            try:
                path, self.reason = location(info, conn.policy, conn.port)
                entry = _timestamped(entry)
                if self.path and path != self.path:
                    self.forget_unsaved()  # A partially flushed batch belongs only to the original project.
                self.path = path
                if path is None:
                    if self.reason == "the project is not saved":
                        self.buffer.append(entry)
                        if len(self.buffer) > MAX_BUFFER:
                            self.buffer.popleft()
                            self.dropped += 1
                    return
                for _ in _append_rows(path, chain(tuple(self.buffer), (entry,))):
                    if self.buffer:
                        self.buffer.popleft()
                    self.written += 1
            except Exception as exc:
                self.reason = f"could not write: {type(exc).__name__}"
                logger.debug("journal: not written", exc_info=True)


# --- manifest and replay


def manifest_row(entry: dict) -> dict:
    """The part of an entry that says how to rebuild its effect, without timings, job ids or error text."""
    keep = (
        "n",
        "kind",
        "status",
        "recipe",
        "version",
        "recipe_sha256",
        "seed",
        "arguments",
        "arguments_incomplete",
        "hashes",
        "path",
        "sha256",
        "code_sha256",
        "tool",
        "output",
        "settings",
    )
    return {key: entry[key] for key in keep if key in entry}


@dataclass
class Plan:
    operations: list[dict] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)  # one per operation: the entry it came from
    skipped: dict[str, int] = field(default_factory=dict)
    refused: dict | None = None


def plan(
    items: list[dict],
    until: int | None,
    *,
    find_recipe: Callable[[str], Any],
    inline_allowed: bool,
    file_hash: Callable[[str], str | None] = _read_hash,
    skip: tuple[int, ...] = (),
) -> Plan:
    """What a replay would run, in order, up to entry `until`. The first entry that cannot be replayed refuses the
    whole plan and names itself, so nothing runs against a scene that would end up different. `skip` names entries
    the caller knows changed nothing, such as an inline script that only read the scene."""
    made = Plan()

    def refuse(entry: dict, why: str) -> Plan:
        made.refused = {"entry": entry["n"], "reason": why}
        return made

    for entry in items:
        if until is not None and entry["n"] > until:
            break
        kind, status = entry["kind"], entry.get("status", "ok")
        if entry["n"] in skip:
            made.skipped["chosen"] = made.skipped.get("chosen", 0) + 1
            continue
        if kind not in REPLAYABLE:
            made.skipped[kind] = made.skipped.get(kind, 0) + 1
            continue
        if status == "rejected":
            made.skipped["rejected"] = made.skipped.get("rejected", 0) + 1
            continue
        if status == "failed":
            return refuse(
                entry, "it failed when it was recorded and may have changed the scene; replay up to the entry before it"
            )
        if entry.get("arguments_incomplete"):
            return refuse(entry, f"its arguments are incomplete ({', '.join(entry['arguments_incomplete'])})")
        arguments = entry.get("arguments")
        if not isinstance(arguments, dict):
            return refuse(entry, "it has no arguments to run with")
        expect = entry.get("hashes") or None
        if kind == "recipe_run":
            try:
                recipe = find_recipe(str(entry.get("recipe")))
            except Exception:
                return refuse(entry, f"recipe '{str(entry.get('recipe'))[:60]}' does not exist in this server")
            if recipe.version != entry.get("version"):
                return refuse(
                    entry, f"recipe {recipe.id} is version {recipe.version} now; the journal has {entry.get('version')}"
                )
            if sha256(recipe.source()) != entry.get("recipe_sha256"):
                return refuse(entry, f"recipe {recipe.id} has changed since it was recorded")
            try:
                values = recipe.arguments(arguments)
            except Exception as exc:
                return refuse(entry, f"its arguments no longer fit recipe {recipe.id}: {str(exc)[:200]}")
            source = {
                "id": recipe.id,
                "code": recipe.source() if inline_allowed else None,
                "script_path": None if inline_allowed else str(recipe.path),
                "args": values,
            }
        else:
            path = entry.get("path")
            if path:
                current = file_hash(path)
                if current is None:
                    return refuse(entry, f"the script {os.path.basename(path)} is missing")
                if current != entry.get("sha256"):
                    return refuse(entry, f"the script {os.path.basename(path)} has changed since it was recorded")
                source = {"id": os.path.basename(path), "code": None, "script_path": path, "args": arguments}
            elif entry.get("code") is not None and sha256(entry["code"]) == entry.get("code_sha256"):
                if not inline_allowed:
                    return refuse(entry, "it ran inline code and the policy does not allow inline code")
                source = {"id": "inline code", "code": entry["code"], "script_path": None, "args": arguments}
            else:
                return refuse(entry, "it ran inline code that was recorded as a hash only")
        operation: dict[str, Any] = {"recipe": source}
        if expect:
            operation["expect"] = expect
        made.operations.append(operation)
        made.rows.append(entry)
    return made


def tidy(path: str) -> Path:
    """A journal path the caller named: absolute, a regular file with the journal suffix."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        raise ValueError("journal must be an absolute path")
    if not candidate.name.endswith(".jsonl"):
        raise ValueError("journal must be a .jsonl file")
    with contextlib.suppress(OSError):
        candidate = candidate.resolve()
    return candidate
