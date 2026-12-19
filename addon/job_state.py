"""Public script job state shared by Blender timers and headless tasks. Each owner handles synchronization."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from . import protocol

MAX_FINISHED_JOBS = 100


@dataclass(kw_only=True)
class Job:
    job_id: str
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    completed_at: float | None = None
    cancellation_requested: bool = False
    _outcome: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def status(self) -> str:
        if self.completed_at is None:
            return "queued" if self.started_at is None else "running"
        if self._outcome.get("cancelled"):
            return "cancelled"
        return "failed" if self._outcome.get("error") or self._outcome.get("timed_out") else "succeeded"

    def summary(self) -> dict:
        return {"job_id": self.job_id, "status": self.status, "created_at": self.created_at}

    def snapshot(self) -> dict:
        """Expose only the public fields, even if a transport adds private handles or diagnostic data."""
        return {
            **self.summary(),
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "cancellation_requested": self.cancellation_requested,
            "result": self._outcome.get("result"),
            "stdout": self._outcome.get("stdout", ""),
            "stderr": self._outcome.get("stderr", ""),
            "error": self._outcome.get("error"),
            "error_details": self._outcome.get("error_details"),
            "cancelled": self.status == "cancelled",
            "timed_out": bool(self._outcome.get("timed_out")),
        }

    def failure(self, exc: BaseException) -> dict:
        error = protocol.command_error(exc, "python.execute_async", self.job_id)
        return {"error": str(error), "error_details": error.as_dict()}


J = TypeVar("J", bound=Job)


class JobTable(Generic[J]):
    def __init__(self) -> None:
        self._jobs: dict[str, J] = {}

    def _add(self, job: J, limit: int) -> None:
        if sum(item.completed_at is None for item in self._jobs.values()) >= limit:
            raise protocol.BridgeError("busy", "Async job capacity reached", retryable=True)
        self._jobs[job.job_id] = job

    def _require(self, job_id: str) -> J:
        try:
            return self._jobs[job_id]
        except KeyError:
            raise protocol.MissingResourceError("Unknown job") from None

    def _finish(self, job: J, outcome: dict) -> None:
        if job.completed_at is not None:
            return
        job._outcome = outcome
        job.completed_at = time.time()
        # Prune on completion so even a burst of simultaneous jobs stays within the history limit.
        finished = [item for item in self._jobs.values() if item.completed_at is not None]
        if len(finished) > MAX_FINISHED_JOBS:
            oldest = min(finished, key=lambda item: item.completed_at or 0)
            del self._jobs[oldest.job_id]

    def get_status(self, job_id: str) -> dict:
        return self._require(job_id).snapshot()

    def list_jobs(self) -> dict:
        return {"jobs": [job.summary() for job in self._jobs.values()]}
