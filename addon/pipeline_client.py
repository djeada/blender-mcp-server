"""Talk to the asset pipeline's service process. Blender never opens the project database itself.

The service is `python -m blender_mcp_server.pipeline.service`, started with the Python that has the server installed.
A thread reads its answers into a queue; the panel's timer collects them on Blender's main thread. This module needs
no bpy, so it can be tested without Blender.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import queue
import subprocess
import threading
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

MODULE = "blender_mcp_server.pipeline.service"
STDERR_BYTES = 4000


class ServiceClient:
    """One service process and the callbacks waiting for its answers."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None
        self._answers: queue.Queue[tuple[subprocess.Popen[bytes], dict | None]] = queue.Queue()
        self._waiting: dict[int, Callable[[Any, str | None], None]] = {}
        self._numbers = itertools.count(1)
        self._log = b""
        self.error: str | None = None

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    @property
    def busy(self) -> bool:
        return bool(self._waiting)

    def start(self, python: str, environment: dict[str, str] | None = None) -> None:
        """Start the service. Raises OSError with a readable reason if the program cannot run."""
        self.stop()
        if not os.path.isabs(python) or not os.path.isfile(python):
            raise OSError("Set 'Server Python' in the add-on preferences to the Python that has blender-mcp-server")
        clean = {key: value for key, value in os.environ.items() if key not in ("PYTHONHOME", "PYTHONPATH")}
        self._log, self.error = b"", None
        process = subprocess.Popen(
            [python, "-m", MODULE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**clean, **(environment or {})},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._process = process
        threading.Thread(target=self._read, args=(process,), name="mcp-pipeline", daemon=True).start()
        threading.Thread(target=self._read_log, args=(process,), name="mcp-pipeline-log", daemon=True).start()

    def _read(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            with contextlib.suppress(ValueError):
                self._answers.put((process, json.loads(line)))
        self._answers.put((process, None))

    def _read_log(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stderr is not None
        for line in process.stderr:
            if process is self._process:
                self._log = (self._log + line)[-STDERR_BYTES:]

    def request(self, method: str, project: str, params: dict | None, done: Callable[[Any, str | None], None]) -> None:
        """Send a request. `done(result, error)` runs later, from `collect`."""
        process = self._process
        if process is None or process.poll() is not None or process.stdin is None:
            done(None, self.error or "The pipeline service is not running")
            return
        number = next(self._numbers)
        self._waiting[number] = done
        line = json.dumps({"id": number, "method": method, "project": project, "params": params or {}}) + "\n"
        try:
            process.stdin.write(line.encode())
            process.stdin.flush()
        except OSError:
            self._waiting.pop(number, None)
            done(None, "The pipeline service stopped")

    def collect(self) -> int:
        """Run the callbacks of answers that arrived. Call it on the main thread; it never waits."""
        handled = 0
        while True:
            try:
                process, answer = self._answers.get_nowait()
            except queue.Empty:
                return handled
            if process is not self._process:
                continue  # from a service that was replaced
            if answer is None:
                last = self._log.decode(errors="replace").strip().splitlines()
                self.error = "The pipeline service stopped" + (f": {last[-1][:200]}" if last else "")
                waiting, self._waiting = self._waiting, {}
                for done in waiting.values():
                    done(None, self.error)
                handled += len(waiting)
                continue
            reply_to = answer.get("id")
            if reply_to in self._waiting:
                error = answer.get("error")
                self._waiting.pop(reply_to)(answer.get("result"), str(error["message"]) if error else None)
                handled += 1

    def stop(self) -> None:
        """End the service. Closing its input lets it mark its runs interrupted, so they can be resumed."""
        process, self._process = self._process, None
        self._waiting.clear()
        if process is None:
            return
        with contextlib.suppress(OSError):
            if process.stdin is not None:
                process.stdin.close()
        deadline = time.monotonic() + 3
        while process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if process.poll() is None:
            process.terminate()
