"""Extract a downloaded zip without trusting it.

The whole archive is refused when any entry is unsafe: a path that leaves the destination, a link or device, an
encrypted or oversized entry, a duplicate, or a suffix the caller did not allow. Only the members asked for are
written, and each is streamed with its own byte cap rather than trusting the sizes the archive declares.
"""

from __future__ import annotations

import os
import re
import stat
import uuid
import zipfile
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

MAX_MEMBERS = 256
MAX_RATIO = 200  # a member that expands more than this is a bomb, not a texture
CHUNK = 64 * 1024
_DRIVE = re.compile(r"^[A-Za-z]:")


def _unsafe(message: str) -> protocol.InvalidArgumentsError:
    return protocol.InvalidArgumentsError(f"Refusing the archive: {message}")


def safe_name(raw: str) -> PurePosixPath:
    """A member path as a relative, normalized posix path, or an error if it could leave the destination."""
    if not raw or "\0" in raw or raw.startswith(("/", "\\")) or _DRIVE.match(raw):
        raise _unsafe(f"'{raw[:60]}' is an absolute path")
    parts = [part for part in raw.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise _unsafe(f"'{raw[:60]}' climbs out of its folder")
    return PurePosixPath(*parts)


def extract(
    archive: Path,
    destination: Path,
    wanted: dict[str, str],
    *,
    suffixes: Collection[str],
    max_total: int,
    max_member: int,
) -> dict[str, Path]:
    """Write the members named in `wanted` (role -> member path) under `destination`. Returns role -> file."""
    wanted_paths = {role: safe_name(member) for role, member in wanted.items()}
    try:
        opened = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError):
        raise _unsafe("it is not a readable zip file") from None
    with opened as bundle:
        infos = bundle.infolist()
        if len(infos) > MAX_MEMBERS:
            raise _unsafe(f"it holds {len(infos)} entries; the limit is {MAX_MEMBERS}")
        seen: dict[str, zipfile.ZipInfo] = {}
        total = 0
        for info in infos:
            path = safe_name(info.filename)
            kind = stat.S_IFMT(info.external_attr >> 16)  # zero when a tool stored permissions alone
            if kind == stat.S_IFLNK:
                raise _unsafe(f"'{path}' is a symbolic link")
            if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise _unsafe(f"'{path}' is not a regular file")
            if info.flag_bits & 0x1:
                raise _unsafe(f"'{path}' is encrypted")
            if info.is_dir():
                continue
            key = str(path).lower()
            if key in seen:
                raise _unsafe(f"'{path}' appears twice")
            if path.suffix.lower() not in suffixes:
                raise _unsafe(f"'{path}' is not an allowed file type ({', '.join(sorted(suffixes))})")
            if info.file_size > max_member:
                raise _unsafe(f"'{path}' expands to {info.file_size} bytes; the limit is {max_member}")
            if info.file_size > MAX_RATIO * max(info.compress_size, 1):
                raise _unsafe(f"'{path}' expands more than {MAX_RATIO} times")
            total += info.file_size
            seen[key] = info
        if total > max_total:
            raise _unsafe(f"it expands to {total} bytes; the budget is {max_total}")

        root = destination.resolve()
        root.mkdir(parents=True, exist_ok=True)
        written: dict[str, Path] = {}
        try:
            for role, member in wanted_paths.items():
                found = seen.get(str(member).lower())
                if found is None:
                    raise protocol.InvalidArgumentsError(f"The archive has no member '{member}' for {role}")
                info = found
                target = (root / member).resolve()
                if not target.is_relative_to(root):  # the name check above makes this unreachable; keep it anyway
                    raise _unsafe(f"'{member}' leaves the destination")
                target.parent.mkdir(parents=True, exist_ok=True)
                staged = target.with_name(f".{uuid.uuid4().hex}.partial")
                try:
                    count = 0
                    with bundle.open(info) as source, staged.open("wb") as out:
                        while chunk := source.read(CHUNK):
                            count += len(chunk)
                            if count > min(info.file_size, max_member):
                                raise _unsafe(f"'{member}' is larger than the archive declared")
                            out.write(chunk)
                    os.replace(staged, target)
                finally:
                    staged.unlink(missing_ok=True)
                written[role] = target
        except BaseException:
            for done in written.values():
                done.unlink(missing_ok=True)
            raise
    return written
