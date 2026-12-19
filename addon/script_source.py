"""Read an approved script and its optional shared prelude without changing Python's import path."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

MAX_SOURCE_SIZE = 16 * 1024 * 1024
_INCLUDE = re.compile(r"# mcp:include (_shared/[a-z][a-z0-9_]*\.py)")


def _read(path: Path, limit: int) -> str:
    with path.open(encoding="utf-8", newline="") as handle:
        source = handle.read(limit + 1)
    if len(source) > limit:
        raise ValueError("Script file exceeds the source size limit")
    return source


def read_script(path: str | Path, *, validate: Callable[[str], str] | None = None) -> str:
    """Only a directive on line one can load a sibling helper. Inline code never reads from disk."""
    script = Path(validate(str(path)) if validate else path)
    source = _read(script, MAX_SOURCE_SIZE)
    if not source.startswith("# mcp:include "):
        return source
    match = _INCLUDE.fullmatch(source.partition("\n")[0].rstrip("\r"))
    if not match:
        raise ValueError("Expected # mcp:include _shared/name.py on the first line")
    helper = script.parent / match[1]
    if validate:
        helper = Path(validate(str(helper)))
    if not helper.resolve().is_relative_to(script.parent.resolve()):
        raise PermissionError("Shared helper must be inside the script directory")
    prelude = _read(helper, MAX_SOURCE_SIZE - len(source) - 1)
    return prelude + "\n" + source
