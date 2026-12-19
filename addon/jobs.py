"""Manage scripts queued on Blender's main thread. Status and cancellation also run on worker threads."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import bpy

from .execution import DEFAULT_ASYNC_TIMEOUT, MAX_ASYNC_TIMEOUT, push_undo_step
from .job_state import Job, JobTable

if TYPE_CHECKING:
    from .execution import ScriptExecutor

logger = logging.getLogger(__name__)


@dataclass(kw_only=True)
class LiveJob(Job):
    inputs: tuple[str, dict, float] | None = field(repr=False)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)


class JobManager(JobTable[LiveJob]):
    def __init__(self, executor: ScriptExecutor):
        super().__init__()
        self.executor = executor
        self._lock = threading.Lock()

    def create_job(self, code: str, args: dict, timeout_seconds: float) -> str:
        job_id = f"job-{uuid.uuid4().hex[:8]}"
        job = LiveJob(job_id=job_id, inputs=(code, args, timeout_seconds))
        with self._lock:
            self._add(job, self.executor.settings.policy.max_jobs)
        try:
            bpy.app.timers.register(lambda: self._execute_job(job_id), first_interval=0.01)
        except Exception:
            with self._lock:
                self._jobs.pop(job_id, None)
            raise
        return job_id

    def _finish(self, job: LiveJob, outcome: dict) -> None:
        job.inputs = None
        super()._finish(job, outcome)

    def _execute_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != "queued" or job.inputs is None:
                return
            job.started_at = time.time()
            code, args, timeout = job.inputs

        started = time.monotonic()
        try:
            namespace = self.executor.make_namespace(args, job.cancel_event)
            outcome = self.executor.run_code(code, namespace, timeout, job_id, cancel_event=job.cancel_event)
            push_undo_step("python.execute_async")
        except Exception as exc:
            # Even a setup failure must release the queued source and the job slot.
            outcome = job.failure(exc)
            outcome["error_summary"] = f"{type(exc).__name__}: Blender job failed"
        with self._lock:
            self._finish(job, outcome)
        elapsed = time.monotonic() - started
        logger.info("Job [%s] %s in %.3fs", job_id, job.status, elapsed)
        self.executor.remember(job_id, "async job", job.status, outcome, elapsed)

    def invalidate_queued(self, reason: str) -> None:
        with self._lock:
            for job in list(self._jobs.values()):
                if job.status == "queued":
                    self._finish(job, {"error": reason})

    def get_status(self, job_id: str) -> dict:
        with self._lock:
            return super().get_status(job_id)

    def cancel(self, job_id: str) -> dict:
        with self._lock:
            job = self._require(job_id)
            if job.completed_at is None:
                job.cancellation_requested = True
                job.cancel_event.set()
                if job.status == "queued":
                    self._finish(job, {"cancelled": True})
            return {"job_id": job_id, "status": job.status, "cancellation_requested": job.cancellation_requested}

    def list_jobs(self) -> dict:
        with self._lock:
            return super().list_jobs()

    def execute_async(self, params: dict) -> dict:
        code, source_label = self.executor.prepare_source(params)
        timeout = min(
            params.get("timeout_seconds", DEFAULT_ASYNC_TIMEOUT),
            MAX_ASYNC_TIMEOUT,
            self.executor.settings.policy.max_script_seconds,
        )
        job_id = self.create_job(code, params.get("args", {}), timeout)
        logger.info("python.execute_async [%s] queued: %s", job_id, source_label)
        return {"job_id": job_id}
