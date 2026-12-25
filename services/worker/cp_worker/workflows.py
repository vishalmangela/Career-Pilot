"""Temporal workflows. Deterministic orchestration only: all I/O happens in activities."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from .activities import MAINTENANCE_TASKS

RETRY = RetryPolicy(initial_interval=timedelta(seconds=1), backoff_coefficient=2.0, maximum_interval=timedelta(seconds=60))


@dataclass
class DispatchParams:
    batch: int = 100
    idle_seconds: float = 1.0
    # history stays bounded: after this many activity calls the workflow continues as a new run
    calls_per_run: int = 500
    # carried across continue-as-new so the totals describe the whole life of the dispatcher
    delivered_total: int = 0
    runs: int = 0


@workflow.defn(name="OutboxDispatcher")
class OutboxDispatcher:
    """The one dispatcher of the transactional outbox. Started once with a fixed workflow id, so a second
    worker or a restart joins the same run instead of starting a competing dispatcher."""

    def __init__(self) -> None:
        self._stop = False
        self._delivered = 0
        self._last: dict[str, Any] = {}
        self._calls = 0

    @workflow.run
    async def run(self, params: DispatchParams) -> dict[str, Any]:
        self._delivered = params.delivered_total
        beat = 0
        while not self._stop and self._calls < params.calls_per_run:
            result = await workflow.execute_activity(
                "dispatch_outbox", params.batch, start_to_close_timeout=timedelta(minutes=5),
                heartbeat_timeout=timedelta(seconds=30), retry_policy=RETRY)
            self._calls += 1
            self._last = dict(result)
            self._delivered += int(result.get("dispatched", 0))
            beat += 1
            if beat % 30 == 1:
                await workflow.execute_activity("heartbeat", "temporal", start_to_close_timeout=timedelta(seconds=20),
                                                retry_policy=RetryPolicy(maximum_attempts=2))
            if not int(result.get("dispatched", 0)):
                try:
                    await workflow.wait_condition(lambda: self._stop, timeout=timedelta(seconds=params.idle_seconds))
                except TimeoutError:
                    pass
        if self._stop:
            return self.stats()
        workflow.continue_as_new(DispatchParams(batch=params.batch, idle_seconds=params.idle_seconds,
                                                calls_per_run=params.calls_per_run, delivered_total=self._delivered,
                                                runs=params.runs + 1))

    @workflow.signal
    def stop(self) -> None:
        self._stop = True

    @workflow.query
    def stats(self) -> dict[str, Any]:
        return {"delivered_total": self._delivered, "calls_this_run": self._calls, "last_batch": self._last, "stopping": self._stop}


@dataclass
class MaintenanceParams:
    tasks: list[str] = field(default_factory=lambda: list(MAINTENANCE_TASKS))


@workflow.defn(name="Maintenance")
class Maintenance:
    """One scheduled pass of periodic work. Started by a Temporal schedule; overlapping passes are skipped."""

    @workflow.run
    async def run(self, params: MaintenanceParams) -> dict[str, Any]:
        return await workflow.execute_activity(
            "run_maintenance", params.tasks, start_to_close_timeout=timedelta(minutes=30), heartbeat_timeout=timedelta(seconds=60),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=5), maximum_attempts=3))


ALL = [OutboxDispatcher, Maintenance]
