"""Read a job's append-only JSON Lines progress without retaining or rereading its whole history."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Any

MAX_RECORD_BYTES = 16 * 1024
RECENT_RECORDS = 50


class Progress:
    def __init__(self) -> None:
        self.directory: Path | None = None
        self._position = 0
        self._count = 0
        self._recent: deque[Any] = deque(maxlen=RECENT_RECORDS)

    def attach(self, directory: str, args: dict | None) -> dict:
        self.directory = Path(directory)
        return {
            **(args or {}),
            "_progress_file": str(self.directory / "progress.jsonl"),
            "_cancel_file": str(self.directory / "cancel"),
        }

    def request_cancel(self) -> bool:
        if self.directory is None:
            return False
        try:
            (self.directory / "cancel").touch()
        except OSError:
            return False
        return True

    def _read(self, *, final: bool) -> None:
        if self.directory is None:
            return
        path = self.directory / "progress.jsonl"
        try:
            if path.is_symlink() or not path.is_file():
                return
            with path.open("rb") as handle:
                handle.seek(self._position)
                while line := handle.readline(MAX_RECORD_BYTES + 1):
                    too_large = len(line) > MAX_RECORD_BYTES
                    if too_large:
                        while line and not line.endswith(b"\n"):
                            line = handle.readline(MAX_RECORD_BYTES)
                    if not final and not line.endswith(b"\n"):
                        break  # Writer is between writes. Read this line again when complete.
                    self._position = handle.tell()
                    if too_large:
                        continue
                    try:
                        record = json.loads(line)
                        json.dumps(record, allow_nan=False)
                    except (ValueError, RecursionError):
                        continue
                    self._count += 1
                    self._recent.append(record)
        except OSError:
            pass  # The script may be starting, stopping or have removed its progress file.

    def finish(self) -> None:
        self._read(final=True)
        self.directory = None

    def snapshot(self) -> dict:
        self._read(final=False)
        return {"count": self._count, "recent": list(self._recent)}
