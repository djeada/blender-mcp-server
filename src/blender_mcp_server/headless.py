"""Execute shared Blender commands in a background process with bounded output."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from blender_mcp_server.shared import ADDON_PATH, policy, protocol

logger = logging.getLogger(__name__)

MAX_FINISHED_JOBS = 100
MEMORY_CAP_ENV = "BLENDER_MCP_HEADLESS_MEMORY_MB"
CANCEL_GRACE_SECONDS = 10.0  # how long a job that can stop between frames gets to do so before it is killed
PROGRESS_RECORDS = 50  # most recent progress lines a job's status carries
OUTPUT_BYTES = 50_000
REQUEST_BYTES = 16 * 1024 * 1024


MIN_MEMORY_MB, MAX_MEMORY_MB = 256, 4_194_304


def check_memory_request(value: Any) -> int | None:
    """A per-call memory limit in MB, or None for no request. Refuses anything that is not a sensible whole number."""
    if value is None:
        return None
    if not isinstance(value, int) or not MIN_MEMORY_MB <= value <= MAX_MEMORY_MB:  # True is 1: below the minimum
        raise protocol.InvalidArgumentsError(
            f"max_memory_mb must be a whole number of MB from {MIN_MEMORY_MB} to {MAX_MEMORY_MB}"
        )
    return value


def memory_cap(requested: int | None = None) -> tuple[list[str], int | None]:
    """The command prefix that limits a headless Blender's memory, and the limit in MB.

    Two things set the limit, and the smaller one wins: BLENDER_MCP_HEADLESS_MEMORY_MB, which the person running the
    server sets for everything, and `requested`, which one call asks for (it can lower the limit, never raise it).
    On Linux with systemd the process runs in a user scope with that MemoryMax, so the kernel stops it when it goes
    over and nothing else on the machine is starved. The environment setting is reported and ignored where that is
    not possible; a call that asks for a limit it cannot get is refused, because it is relying on it."""
    limits: list[int] = []
    raw = os.environ.get(MEMORY_CAP_ENV, "").strip()
    if raw:
        try:
            configured = int(raw)
            if configured < MIN_MEMORY_MB:
                raise ValueError
            limits.append(configured)
        except ValueError:
            logger.warning(
                "%s must be a whole number of MB, %d or more; no memory limit applied", MEMORY_CAP_ENV, MIN_MEMORY_MB
            )
    if requested is not None:
        limits.append(requested)
    if not limits:
        return [], None
    limit = min(limits)
    runner = shutil.which("systemd-run") if sys.platform.startswith("linux") else None
    if runner is None:
        if requested is not None:
            raise protocol.UnsupportedError(
                "max_memory_mb needs Linux with systemd-run, which this machine does not have, so the limit cannot be "
                "applied. Check the scene with blender_scene_query render_memory instead, or leave max_memory_mb out."
            )
        logger.warning("%s needs Linux with systemd-run; no memory limit applied", MEMORY_CAP_ENV)
        return [], None
    return [runner, "--user", "--scope", "--quiet", "-p", f"MemoryMax={limit}M", "-p", "MemorySwapMax=0"], limit


HEADLESS_COMMANDS = frozenset(
    {
        "python.execute",
        "python.execute_async",
        "project.get_info",
        "project.save",
        "scene.query",
        "render.still",
        "render.animation",
        "view.capture",
        "material.diagnose",
        "material.preview",
        "export.gltf",
        "export.obj",
        "export.fbx",
    }
)

HEADLESS_JOB_COMMANDS = frozenset({"job.status", "job.cancel", "job.list"})
# One step of an asset pipeline. Not a client command: the operations inside it are authorized one by one.
PIPELINE_STEP = "pipeline.step"
# The commands each non-command operation of a pipeline step stands for.
_PIPELINE_OPERATIONS = {
    "recipe": ("python.execute",),
    "apply_material": ("material.create", "material.assign"),
    "check_bindings": (),
    "contact_sheet": (),
}


def validate_source(code: str | None, script_path: str | None) -> None:
    if code and script_path:
        raise ValueError("Provide either 'code' or 'script_path', not both")
    if not code and not script_path:
        raise ValueError("Either 'code' or 'script_path' must be provided")


def _wrapper(request: Path, response: Path) -> str:
    return f"""
import importlib.util
import sys
spec = importlib.util.spec_from_file_location(
    "_mcp_blender_addon", {str(ADDON_PATH / "__init__.py")!r},
    submodule_search_locations=[{str(ADDON_PATH)!r}],
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
from _mcp_blender_addon.headless_runner import run
run({str(request)!r}, {str(response)!r})
"""


async def _read_output(stream: asyncio.StreamReader) -> str:
    output = bytearray()
    total = 0
    while chunk := await stream.read(65536):
        output.extend(chunk[: max(0, OUTPUT_BYTES - len(output))])
        total += len(chunk)
    text = output.decode("utf-8", errors="replace")
    if total > OUTPUT_BYTES:
        text += f"\n… (truncated, {total} total bytes)"
    return text


class HeadlessBlenderExecutor:
    """Run typed Blender operations or explicitly authorized Python in background Blender."""

    _active = 0

    def __init__(self, blender_binary: str | None = None, configured_policy: policy.Policy | None = None):
        self.blender_binary = blender_binary or os.environ.get("BLENDER_BIN", "blender")
        self.policy = configured_policy if configured_policy is not None else policy.Policy.load()

    @staticmethod
    def available_commands(config: policy.Policy) -> list[str]:
        names = []
        for name in sorted(HEADLESS_COMMANDS | HEADLESS_JOB_COMMANDS):
            try:
                config.require_command(name)
            except PermissionError:
                continue
            names.append(name)
        return names

    def prepare(self, command: str, params: dict, blend_file: str | None) -> str:
        self.policy.require_transport("headless")
        if command == PIPELINE_STEP:
            self._prepare_operations(params["operations"])
        elif command not in HEADLESS_COMMANDS:
            raise protocol.UnsupportedError("Command is unavailable in headless Blender")
        else:
            self.policy.require_command(command)
        source = ""
        if blend_file:
            source = policy.resolve_path(blend_file, "")
            if Path(blend_file).suffix.lower() != ".blend" or Path(source).suffix.lower() != ".blend":
                raise ValueError("Headless input must be a .blend file")
            if self.policy.output_roots is not None:
                if not self.policy.output_roots:
                    raise PermissionError("Configure explicit output_roots to load a headless .blend project")
                policy.require_within(source, self.policy.output_roots, "Project is outside configured output roots")
            if not os.path.isfile(source):
                raise FileNotFoundError("Headless input project does not exist")
        if command in {"python.execute", "python.execute_async"}:
            validate_source(params.get("code"), params.get("script_path"))
            if params.get("code") and not self.policy.allow_inline_code:
                raise PermissionError("Inline code execution is disabled by policy")
            if script_path := params.get("script_path"):
                resolved = policy.resolve_path(script_path, source)
                roots = self.policy.script_roots or (policy.project_directory(source),)
                policy.require_within(resolved, roots, "Script path is outside approved script roots")
                if Path(resolved).suffix.lower() != ".py":
                    raise ValueError("Script must be a .py file")
                if not os.path.isfile(resolved):
                    raise FileNotFoundError("Script file does not exist")
                params["script_path"] = resolved
        return source

    def _prepare_operations(self, operations: list[dict]) -> None:
        """Refuse a pipeline step before starting Blender if the policy forbids any part of it."""
        for operation in operations:
            if "command" in operation:
                self.policy.require_command(operation["command"])
                continue
            for command in _PIPELINE_OPERATIONS[next(iter(operation))]:
                self.policy.require_command(command)
            recipe = operation.get("recipe")
            if recipe and recipe.get("code") and not self.policy.allow_inline_code:
                raise PermissionError("Inline code execution is disabled by policy")

    async def execute(
        self,
        *,
        code: str | None = None,
        script_path: str | None = None,
        args: dict[str, Any] | None = None,
        timeout_seconds: int | None = None,
        blend_file: str | None = None,
        factory_startup: bool | None = None,
        command: str = "python.execute",
        max_memory_mb: int | None = None,
    ) -> dict:
        return await self.execute_command(
            command,
            {"code": code, "script_path": script_path, "args": args},
            blend_file=blend_file,
            factory_startup=factory_startup,
            timeout_seconds=timeout_seconds,
            max_memory_mb=max_memory_mb,
        )

    async def execute_command(
        self,
        command: str,
        params: dict,
        *,
        blend_file: str | None = None,
        factory_startup: bool | None = None,
        timeout_seconds: int | None = None,
        legacy_result: bool = False,
        max_memory_mb: int | None = None,
    ) -> dict:
        requested = check_memory_request(max_memory_mb)
        params = {k: v for k, v in params.items() if v is not None}
        source = self.prepare(command, params, blend_file)
        limit = (
            self.policy.long_timeout
            if command in protocol.LONG_COMMANDS or command in {"python.execute_async", PIPELINE_STEP}
            else self.policy.command_timeout
        )
        if command in {"python.execute", "python.execute_async", PIPELINE_STEP}:
            limit = min(limit, self.policy.max_script_seconds)
        if timeout_seconds is not None and (type(timeout_seconds) is not int or timeout_seconds <= 0):
            raise ValueError("Headless timeout_seconds must be a positive integer")
        default = policy.env_seconds("BLENDER_MCP_HEADLESS_TIMEOUT", limit)
        timeout = min(limit, timeout_seconds if timeout_seconds is not None else default)
        payload = json.dumps({"command": command, "params": params, "policy": asdict(self.policy)}, allow_nan=False)
        if len(payload.encode()) > REQUEST_BYTES:
            raise ValueError("Headless request exceeds the byte limit")
        if HeadlessBlenderExecutor._active >= self.policy.max_jobs:
            raise protocol.BridgeError("busy", "Headless Blender process capacity reached", retryable=True)
        HeadlessBlenderExecutor._active += 1
        try:
            return await self._run(payload, source, factory_startup, timeout, command, legacy_result, requested)
        finally:
            HeadlessBlenderExecutor._active -= 1

    async def _run(
        self,
        payload: str,
        source: str,
        factory_startup: bool | None,
        timeout: float,
        command: str,
        legacy_result: bool,
        requested_memory_mb: int | None = None,
    ) -> dict:
        start = time.monotonic()
        script_command = command in {"python.execute", "python.execute_async"}
        with tempfile.TemporaryDirectory(prefix="blender-mcp-headless-") as directory:
            tmp = Path(directory)
            request, response, wrapper = tmp / "request.json", tmp / "result.json", tmp / "wrapper.py"
            request.write_text(payload, encoding="utf-8")
            wrapper.write_text(_wrapper(request, response), encoding="utf-8")
            prefix, cap = memory_cap(requested_memory_mb)
            cmd = [*prefix, self.blender_binary, "-b", "--disable-autoexec"]
            if factory_startup is not False:
                cmd.append("--factory-startup")
            if source:
                cmd.append(source)
            cmd.extend(["--python-exit-code", "1", "--python", str(wrapper)])
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                )
            except FileNotFoundError as exc:
                raise FileNotFoundError("Blender executable not found. Install Blender or set BLENDER_BIN") from exc

            async def collect():
                assert proc.stdout is not None and proc.stderr is not None
                stdout, stderr, _ = await asyncio.gather(
                    _read_output(proc.stdout), _read_output(proc.stderr), proc.wait()
                )
                return stdout, stderr

            try:
                stdout, stderr = await asyncio.wait_for(collect(), timeout=timeout)
            except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=5)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                message = f"Headless Blender exceeded the {timeout:g}s deadline"
                if not script_command:
                    raise protocol.RequestTimeoutError("execution_timeout", message, command=command) from exc
                return {
                    "result": None,
                    "stdout": "",
                    "stderr": "",
                    "error": message,
                    "duration_seconds": round(time.monotonic() - start, 4),
                    "timed_out": True,
                    "cancelled": False,
                }

            if proc.returncode is not None and (proc.returncode < 0 or proc.returncode == 137):
                signal_number = -proc.returncode if proc.returncode < 0 else proc.returncode - 128
                if cap and cap == requested_memory_mb:
                    limit = f" The limit for this call, max_memory_mb, is {cap} MB."
                else:
                    limit = f" The limit in {MEMORY_CAP_ENV} is {cap} MB." if cap else ""
                raise protocol.BridgeError(
                    "command_failed",
                    f"Headless Blender was killed (signal {signal_number}) before returning a result. That is "
                    f"usually the operating system stopping it for using too much memory.{limit} Check the scene "
                    "with blender_scene_query render_memory, and lower subdivision render levels or resolution.",
                    command=command,
                    details={"signal": signal_number, "memory_cap_mb": cap},
                )
            if proc.returncode != 0 or not response.is_file():
                raise protocol.BridgeError(
                    "command_failed", "Headless Blender exited before returning a result", command=command
                )
            with response.open(encoding="utf-8") as handle:
                raw_response = handle.read(protocol.MAX_RESPONSE_BYTES + 1)
            if len(raw_response) > protocol.MAX_RESPONSE_BYTES:
                raise protocol.BridgeError(
                    "response_too_large", "Blender response exceeds the byte limit", command=command
                )
            envelope = json.loads(raw_response)
            if not envelope["success"]:
                error = envelope["error_details"]
                raise protocol.BridgeError(
                    error["code"],
                    error["message"],
                    command=command,
                    retryable=error["retryable"],
                    details=error["details"],
                )
            result: dict = envelope["result"]
            if legacy_result:
                return {
                    "result": result,
                    "stdout": stdout,
                    "stderr": stderr,
                    "error": None,
                    "duration_seconds": round(time.monotonic() - start, 4),
                    "timed_out": False,
                    "cancelled": False,
                }
            if script_command:
                result["duration_seconds"] = round(time.monotonic() - start, 4)
                for field, output in (("stdout", stdout), ("stderr", stderr)):
                    result[field] = (output + result[field])[: 2 * OUTPUT_BYTES]
            return result


class HeadlessJobManager:
    """Track async headless Blender executions inside the MCP server process."""

    def __init__(self):
        self._jobs: dict[str, dict[str, Any]] = {}

    async def create_job(
        self,
        executor: HeadlessBlenderExecutor,
        *,
        code: str | None = None,
        script_path: str | None = None,
        args: dict[str, Any] | None = None,
        timeout_seconds: int | None = None,
        blend_file: str | None = None,
        factory_startup: bool | None = None,
        progress: bool = False,
    ) -> str:
        """Start a script in a background Blender. With progress, the script is given two file names in its args,
        _progress_file to append JSON lines to and _cancel_file whose existence asks it to stop between steps; the
        status reads the progress back and cancel writes the flag before it resorts to killing the process."""
        executor.prepare("python.execute_async", {"code": code, "script_path": script_path, "args": args}, blend_file)
        if sum(job["status"] in {"queued", "running"} for job in self._jobs.values()) >= executor.policy.max_jobs:
            raise protocol.BridgeError("busy", "Headless job capacity reached", retryable=True)
        self._prune_finished_jobs()
        job_id = f"headless-job-{uuid.uuid4().hex[:8]}"
        folder = None
        if progress:
            folder = Path(tempfile.mkdtemp(prefix="blender-mcp-job-"))
            args = {
                **(args or {}),
                "_progress_file": str(folder / "progress.jsonl"),
                "_cancel_file": str(folder / "cancel"),
            }
        job: dict[str, Any] = {
            "folder": folder,
            "job_id": job_id,
            "status": "queued",
            "created_at": time.time(),
            "started_at": None,
            "completed_at": None,
            "result": None,
            "stdout": "",
            "stderr": "",
            "error": None,
            "cancelled": False,
            "timed_out": False,
            "task": None,
        }
        self._jobs[job_id] = job

        async def runner():
            job["status"] = "running"
            job["started_at"] = time.time()
            try:
                result = await executor.execute(
                    code=code,
                    script_path=script_path,
                    args=args,
                    timeout_seconds=timeout_seconds,
                    blend_file=blend_file,
                    factory_startup=factory_startup,
                    command="python.execute_async",
                )
            except asyncio.CancelledError:
                job["status"] = "cancelled"
                job["cancelled"] = True
                job["error"] = "Execution cancelled"
                job["completed_at"] = time.time()
                raise
            except Exception as exc:  # e.g. missing Blender binary or unreadable script_path
                job["status"] = "failed"
                error = protocol.command_error(exc, "python.execute_async", job_id)
                job["error"] = str(error)
                job["error_details"] = error.as_dict()
                job["completed_at"] = time.time()
                return
            job["result"] = result.get("result")
            job["stdout"] = result.get("stdout", "")
            job["stderr"] = result.get("stderr", "")
            job["error"] = result.get("error")
            job["cancelled"] = bool(result.get("cancelled"))
            job["timed_out"] = bool(result.get("timed_out"))
            job["completed_at"] = time.time()
            if job["cancelled"]:
                job["status"] = "cancelled"
            elif job["error"]:
                job["status"] = "failed"
            else:
                job["status"] = "succeeded"

        job["task"] = asyncio.create_task(runner())
        return job_id

    def _prune_finished_jobs(self) -> None:
        finished = [j for j in self._jobs.values() if j["status"] in {"succeeded", "failed", "cancelled"}]
        excess = len(finished) - MAX_FINISHED_JOBS + 1
        for job in sorted(finished, key=lambda j: j["created_at"])[: max(excess, 0)]:
            self._forget(job)

    def _forget(self, job: dict[str, Any]) -> None:
        if job.get("folder"):
            shutil.rmtree(job["folder"], ignore_errors=True)
        self._jobs.pop(job["job_id"], None)

    @staticmethod
    def _progress(job: dict[str, Any]) -> dict[str, Any] | None:
        """What the script has reported so far. Only the job's own file is read, whatever the script wrote to it."""
        if not job.get("folder"):
            return None
        records: list[Any] = []
        try:
            with (job["folder"] / "progress.jsonl").open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    with contextlib.suppress(ValueError):
                        records.append(json.loads(line))
        except OSError:
            pass
        return {"count": len(records), "recent": records[-PROGRESS_RECORDS:]}

    def get_status(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if not job:
            raise protocol.MissingResourceError("Unknown job")
        return {
            "job_id": job["job_id"],
            "status": job["status"],
            "created_at": job["created_at"],
            "started_at": job["started_at"],
            "completed_at": job["completed_at"],
            "result": job["result"],
            "stdout": job["stdout"],
            "stderr": job["stderr"],
            "error": job["error"],
            "error_details": job.get("error_details"),
            "cancelled": job["cancelled"],
            "timed_out": job["timed_out"],
            **({"progress": self._progress(job)} if job.get("folder") else {}),
        }

    def list_jobs(self) -> dict[str, Any]:
        jobs = [
            {
                "job_id": job["job_id"],
                "status": job["status"],
                "created_at": job["created_at"],
            }
            for job in self._jobs.values()
        ]
        return {"jobs": jobs}

    async def cancel(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if not job:
            raise protocol.MissingResourceError("Unknown job")

        task = job.get("task")
        if task is not None and not task.done() and job.get("folder"):
            # A script that watches for the flag stops between frames, leaving whole files and a result to read.
            with contextlib.suppress(OSError):
                (job["folder"] / "cancel").touch()
            await asyncio.wait({task}, timeout=CANCEL_GRACE_SECONDS)
            if task.done() and job["status"] == "succeeded":
                job["status"], job["cancelled"] = "cancelled", True
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if job["status"] in {"queued", "running"}:
            job["status"] = "cancelled"
            job["completed_at"] = time.time()
            job["cancelled"] = True
        return {"job_id": job_id, "status": job["status"]}

    async def close(self) -> None:
        tasks = [job["task"] for job in self._jobs.values() if not job["task"].done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for job in list(self._jobs.values()):
            self._forget(job)
        self._jobs.clear()
