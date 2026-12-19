"""Blender script execution, source policy, output capture, and last-run status."""

from __future__ import annotations

import builtins
import io
import json
import logging
import math
import sys
import time
import traceback
import uuid
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from typing import TYPE_CHECKING, Any

import bpy

from .objects import create_primitive_mesh_object
from .rendering import check_render_budget, render_image, render_preflight
from .resources import process_memory
from .script_source import read_script

if TYPE_CHECKING:
    import threading

    from .paths import PathPolicy
    from .settings import RuntimeSettings

logger = logging.getLogger(__name__)


SCRIPT_NAME = "<mcp-script>"
MAX_ERROR_MESSAGE = 500
DEFAULT_SYNC_TIMEOUT = 30
DEFAULT_ASYNC_TIMEOUT = 300
MAX_SYNC_TIMEOUT = 300
MAX_ASYNC_TIMEOUT = 3600
MAX_OUTPUT_SIZE = 50000  # Cap stdout/stderr returned to client


def truncate(text: str, limit: int) -> str:
    """Truncate text with an ellipsis indicator."""
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def make_exec_builtins(blocked_modules: set[str]) -> dict[str, Any]:
    """Create a per-execution builtins dict with a guarded __import__."""
    exec_builtins = dict(builtins.__dict__)
    original_import = exec_builtins["__import__"]

    def guarded_import(name, *a, **kw):
        top_level = name.split(".")[0]
        if top_level in blocked_modules:
            raise ImportError(f"Import of '{name}' is blocked by MCP safety policy")
        return original_import(name, *a, **kw)

    exec_builtins["__import__"] = guarded_import
    return exec_builtins


def push_undo_step(name: str) -> None:
    """Record the state after a change. Blender undo restores the previous checkpoint."""
    undo_push = bpy.ops.ed.undo_push
    poll = getattr(undo_push, "poll", None)
    try:
        if not callable(poll) or poll():
            undo_push(message=f"MCP: {name}")
    except RuntimeError:
        logger.debug("Blender undo checkpoint unavailable for %s", name)


class CapturedOutput(io.StringIO):
    """Bound captured output while preserving the stream's write contract."""

    def __init__(self):
        super().__init__()
        self.total = 0

    def write(self, text: str) -> int:
        remaining = max(0, MAX_OUTPUT_SIZE - self.total)
        self.total += len(text)
        super().write(text[:remaining])
        return len(text)

    def getvalue(self) -> str:
        text = super().getvalue()
        if self.total > MAX_OUTPUT_SIZE:
            return f"{text}\n… (truncated, {self.total} total chars)"
        return text


class ScriptExecutionTimeout(BaseException):
    """Raised when script execution exceeds the configured timeout."""


class ScriptExecutionCancelled(BaseException):
    """Raised when script execution is cancelled cooperatively."""


def safe_json(value: Any) -> Any:
    """Ensure a value is JSON-serializable, falling back to repr()."""
    if value is None:
        return None
    try:
        json.dumps(value, allow_nan=False)
        return value
    except (TypeError, ValueError, RecursionError):
        try:
            return truncate(repr(value), MAX_OUTPUT_SIZE)
        except (ScriptExecutionTimeout, ScriptExecutionCancelled):
            raise
        except BaseException:  # A script-defined __repr__ can fail, including with SystemExit.
            return "<unrepresentable result>"


def script_line(exc: BaseException) -> int | None:
    """Return the line of the user's script that failed."""
    if isinstance(exc, SyntaxError) and exc.filename == SCRIPT_NAME:
        return exc.lineno
    lines = [frame.lineno for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == SCRIPT_NAME]
    return lines[-1] if lines else None


def describe_failure(exc: BaseException) -> tuple[str, str]:
    """Return the caller's error text, with the exception message, and a summary without it.

    The summary goes to the status report and the add-on panel, which others can see, so it carries no script data.
    """
    kind = type(exc).__name__
    line = script_line(exc)
    where = f" (script line {line})" if line else ""
    try:
        message = exc.msg if isinstance(exc, SyntaxError) else str(exc)
        message = truncate(" ".join(str(message).split()), MAX_ERROR_MESSAGE)
    except BaseException:  # a script's own exception type may fail to print
        message = ""
    summary = f"{kind}: Blender script failed{where}"
    return (f"{kind}: {message}{where}" if message else summary), summary


class ScriptExecutor:
    """Run scripts on Blender's main thread with capture and cooperative cancellation."""

    def __init__(self, settings: RuntimeSettings, policy: PathPolicy):
        self.settings = settings
        self.policy = policy
        self.last_execution: dict[str, Any] = {
            "request_id": None,
            "source": None,
            "status": None,
            "duration_seconds": None,
            "error_summary": None,
        }

    def prepare_source(self, params: dict) -> tuple[str, str]:
        """Resolve and authorize the same script source for sync and async execution."""
        code = params.get("code")
        script_path = params.get("script_path")
        if code and script_path:
            raise ValueError("Provide either 'code' or 'script_path', not both")
        if not code and not script_path:
            raise ValueError("Either 'code' or 'script_path' must be provided")
        if code:
            if not self.settings.inline_enabled:
                raise PermissionError(
                    "Inline code execution is disabled (Allow Inline Code is off or Safe Mode is on). "
                    "Use script_path instead."
                )
            return code, "inline"
        return read_script(str(script_path), validate=self.policy.validate_script_path), "file"

    def output_path(
        self, filepath: str, extensions: tuple[str, ...] | list[str] = (), *, create_dirs: bool = True
    ) -> str:
        """Let scripts write files only where render and export tools may: resolve, check and create the folder."""
        if not isinstance(filepath, str) or not filepath:
            raise ValueError("The output path must be a non-empty string")
        return self.policy.prepare_output_path(filepath, tuple(extensions), create_dirs=create_dirs)

    def make_namespace(self, args: dict, cancel_event: threading.Event | None = None) -> dict:
        """Build the execution namespace for exec()."""
        import mathutils

        ns: dict[str, Any] = {
            "bpy": bpy,
            "math": math,
            "mathutils": mathutils,
            "mcp_create_mesh": create_primitive_mesh_object,
            "mcp_process_memory": process_memory,
            "mcp_check_render": partial(check_render_budget, policy=self.policy),
            "mcp_render_preflight": partial(render_preflight, policy=self.policy),
            "mcp_render_image": partial(render_image, policy=self.policy),
            "mcp_output_path": self.output_path,
            "args": args or {},
            "__result__": None,
            "__builtins__": make_exec_builtins(self.settings.blocked_modules),
        }
        if cancel_event is not None:
            ns["__cancel_event__"] = cancel_event
        return ns

    def run_code(
        self,
        code: str,
        namespace: dict,
        timeout_seconds: float,
        request_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict:
        """Execute code with stdout/stderr capture and cooperative timeout checks."""
        stdout_buf = CapturedOutput()
        stderr_buf = CapturedOutput()
        start = time.monotonic()
        previous_trace = sys.gettrace()

        def trace_calls(frame, event, arg):
            if event == "line" or (event == "return" and frame.f_code.co_filename == SCRIPT_NAME):
                if cancel_event is not None and cancel_event.is_set():
                    raise ScriptExecutionCancelled("Execution cancelled")
                if timeout_seconds > 0 and (time.monotonic() - start) > timeout_seconds:
                    raise ScriptExecutionTimeout(f"Execution exceeded timeout of {timeout_seconds:.3f}s")
            return trace_calls

        try:
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                try:
                    sys.settrace(trace_calls)
                    exec(compile(code, SCRIPT_NAME, "exec"), namespace)
                    result = safe_json(namespace.get("__result__"))
                finally:
                    # A timeout during a redirector's __exit__ would leave Blender's streams redirected.
                    sys.settrace(previous_trace)
        except BaseException as exc:  # Includes SystemExit/KeyboardInterrupt, which must not reach Blender
            elapsed = time.monotonic() - start
            if isinstance(exc, (ScriptExecutionTimeout, ScriptExecutionCancelled)):
                error_str = summary = str(exc)
            else:
                error_str, summary = describe_failure(exc)
            logger.warning("Script execution failed [%s] after %.3fs", request_id or "?", elapsed)
            return {
                "result": None,
                "stdout": stdout_buf.getvalue(),
                "stderr": stderr_buf.getvalue(),
                "error": error_str,
                "error_summary": summary,
                "duration_seconds": round(elapsed, 4),
                "timed_out": isinstance(exc, ScriptExecutionTimeout),
                "cancelled": isinstance(exc, ScriptExecutionCancelled),
            }

        elapsed = time.monotonic() - start
        logger.info(
            "Script execution succeeded [%s] in %.3fs",
            request_id or "?",
            elapsed,
        )
        return {
            "result": result,
            "stdout": stdout_buf.getvalue(),
            "stderr": stderr_buf.getvalue(),
            "error": None,
            "duration_seconds": round(elapsed, 4),
            "timed_out": False,
            "cancelled": False,
        }

    def execute(self, params: dict) -> dict:
        args = params.get("args", {})
        timeout_seconds = min(
            params.get("timeout_seconds", DEFAULT_SYNC_TIMEOUT),
            MAX_SYNC_TIMEOUT,
            self.settings.policy.max_script_seconds,
        )

        request_id = f"exec-{uuid.uuid4().hex[:8]}"

        code, source_label = self.prepare_source(params)

        logger.info("python.execute [%s] starting: %s", request_id, source_label)

        namespace = self.make_namespace(args)
        result = self.run_code(code, namespace, timeout_seconds, request_id, cancel_event=None)
        self.remember(request_id, source_label, "error" if result.get("error") else "ok", result)
        return result

    def remember(self, request_id: str, source: str, status: str, outcome: dict, elapsed: float | None = None) -> None:
        """Keep only the redacted summary for the Blender panel and status command."""
        summary = outcome.pop("error_summary", None)
        self.last_execution = {
            "request_id": request_id,
            "source": source,
            "status": status,
            "duration_seconds": round(elapsed, 4) if elapsed is not None else outcome.get("duration_seconds"),
            "error_summary": truncate(summary, 200) if summary else None,
        }
