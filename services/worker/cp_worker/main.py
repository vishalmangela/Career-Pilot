"""Worker entry point.

    python -m cp_worker                 # Temporal mode (default when CP_TEMPORAL_ENABLED=true)
    python -m cp_worker --standalone    # no Temporal: the same loop the API can run in-process

Run the API with ``CP_INLINE_RUNTIME=false`` when a worker is deployed, so only one of them dispatches.
(Running both is safe - delivery is claimed per event - it only wastes work.)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
from datetime import timedelta
from typing import Any

from . import TASK_QUEUE_DEFAULT

DISPATCHER_ID = "careerpilot-outbox-dispatcher"
SCHEDULES = {
    # id -> (every, tasks)
    "careerpilot-maintenance": (timedelta(minutes=1), None),
    "careerpilot-retention": (timedelta(hours=1), ["retention"]),
}


async def connect(address: str, namespace: str) -> Any:
    from temporalio.client import Client

    return await Client.connect(address, namespace=namespace)


async def ensure_schedules(client: Any, task_queue: str, *, prefix: str = "", only_tasks: list[str] | None = None) -> list[str]:
    """Create the periodic schedules if they do not exist. Existing schedules are left as the operator set them.
    ``only_tasks`` narrows what each pass does (used by tests that share a database with many other users)."""
    from temporalio.client import (
        Schedule,
        ScheduleActionStartWorkflow,
        ScheduleAlreadyRunningError,
        ScheduleIntervalSpec,
        ScheduleOverlapPolicy,
        SchedulePolicy,
        ScheduleSpec,
    )

    from .workflows import Maintenance, MaintenanceParams

    made = []
    for sid, (every, tasks) in SCHEDULES.items():
        params = MaintenanceParams() if tasks is None else MaintenanceParams(tasks=tasks)
        if only_tasks is not None:
            params = MaintenanceParams(tasks=[t for t in params.tasks if t in only_tasks])
        schedule = Schedule(
            action=ScheduleActionStartWorkflow(Maintenance.run, params, id=f"{prefix}{sid}-run", task_queue=task_queue,
                                               execution_timeout=timedelta(minutes=45)),
            spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=every)]),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP, catchup_window=timedelta(minutes=1)))
        try:
            await client.create_schedule(f"{prefix}{sid}", schedule)
            made.append(f"{prefix}{sid}")
        except ScheduleAlreadyRunningError:
            pass
    return made


async def ensure_dispatcher(client: Any, task_queue: str, *, workflow_id: str = DISPATCHER_ID, params: Any = None) -> Any:
    """Start the outbox dispatcher, or return the handle of the one already running."""
    from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

    from .workflows import DispatchParams, OutboxDispatcher

    return await client.start_workflow(
        OutboxDispatcher.run, params or DispatchParams(), id=workflow_id, task_queue=task_queue,
        id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE, id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING)


def build_worker(client: Any, task_queue: str) -> Any:
    from temporalio.worker import Worker

    from . import activities, workflows

    return Worker(client, task_queue=task_queue, workflows=workflows.ALL, activities=activities.ALL,
                  max_concurrent_activities=8, graceful_shutdown_timeout=timedelta(seconds=20))


async def run_temporal(stop: asyncio.Event) -> int:
    from cp_api.config import get_settings
    from cp_api.telemetry import log

    s = get_settings()
    queue = s.temporal_task_queue or TASK_QUEUE_DEFAULT
    try:
        client = await asyncio.wait_for(connect(s.temporal_address, s.temporal_namespace), timeout=30)
    except Exception as e:  # noqa: BLE001
        log.error("worker.temporal_unreachable", address=s.temporal_address, error=type(e).__name__)
        print(f"Temporal is not reachable at {s.temporal_address} ({type(e).__name__}). Start it, or run "
              "`python -m cp_worker --standalone`.", file=sys.stderr)
        return 2
    made = await ensure_schedules(client, queue)
    await ensure_dispatcher(client, queue)
    log.info("worker.started", mode="temporal", task_queue=queue, namespace=s.temporal_namespace, schedules_created=made)
    async with build_worker(client, queue):
        await stop.wait()
    log.info("worker.stopped", mode="temporal")
    return 0


async def run_standalone(stop: asyncio.Event) -> int:
    """Without Temporal: dispatch the outbox and run periodic work in this process."""
    from cp_api.config import get_settings
    from cp_api.domain import runtime
    from cp_api.telemetry import log

    from .activities import heartbeat

    s = get_settings()
    log.info("worker.started", mode="standalone")
    runtime._stop.clear()
    loop = asyncio.create_task(runtime._loop(float(s.runtime_interval_s)), name="cp-runtime")

    async def beat() -> None:
        while not stop.is_set():
            with contextlib.suppress(Exception):
                await heartbeat("standalone")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=30)

    beats = asyncio.create_task(beat(), name="cp-heartbeat")
    await stop.wait()
    runtime._stop.set()
    for t in (loop, beats):
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await t
    log.info("worker.stopped", mode="standalone")
    return 0


async def amain(argv: list[str] | None = None) -> int:
    from cp_api.config import get_settings

    ap = argparse.ArgumentParser(prog="cp_worker", description="CareerPilot background worker")
    ap.add_argument("--standalone", action="store_true", help="run without Temporal")
    args = ap.parse_args(argv)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows: fall back to the default handler raising KeyboardInterrupt
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    standalone = args.standalone or not get_settings().temporal_enabled
    return await (run_standalone(stop) if standalone else run_temporal(stop))


def main() -> None:
    try:
        raise SystemExit(asyncio.run(amain()))
    except KeyboardInterrupt:
        raise SystemExit(0) from None


if __name__ == "__main__":
    main()
