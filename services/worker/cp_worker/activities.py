"""Temporal activities. Each one wraps an idempotent domain function, so a retried or repeated activity
never repeats an external effect: delivery is claimed per (consumer, event), sends and submissions go
through their own ledgers and are reconciled before anything is retried."""

from __future__ import annotations

import asyncio
from typing import Any

from temporalio import activity

MAINTENANCE_TASKS = ("reconcile", "followups", "reminders", "expire", "discovery", "policies", "inbox")


def _plain(d: dict[str, Any]) -> dict[str, Any]:
    """Counts only: activity results are stored in workflow history, so no record content goes into them."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, bool) or not isinstance(v, (int, float, dict)):
            continue
        out[k] = _plain(v) if isinstance(v, dict) else v
    return out


async def _beating(work: Any, every: float = 5.0) -> Any:
    """Run ``work`` while telling Temporal this worker is alive. If the worker dies, the server notices at the
    heartbeat timeout and gives the work to another worker instead of waiting for the full activity timeout."""
    if not activity.in_activity():
        return await work

    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(every)

    task = asyncio.create_task(beat())
    try:
        return await work
    finally:
        task.cancel()


@activity.defn(name="dispatch_outbox")
async def dispatch_outbox(limit: int = 100) -> dict[str, Any]:
    """Deliver a batch of pending outbox events to their consumers."""
    from cp_api.domain import runtime

    return _plain(await _beating(runtime.dispatch_batch(max(1, min(int(limit), 500)))))


@activity.defn(name="run_maintenance")
async def run_maintenance(tasks: list[str]) -> dict[str, Any]:
    """Periodic work for every user: reconciliation, follow-ups, reminders, expiry, discovery, policies, inbox."""
    from cp_api.domain import runtime

    allowed = (*MAINTENANCE_TASKS, "retention")
    unknown = [t for t in tasks if t not in allowed]
    if unknown:
        raise ValueError(f"unknown maintenance task(s): {', '.join(unknown)}")
    return _plain(await _beating(runtime.run_maintenance(tasks=tuple(tasks))))


@activity.defn(name="heartbeat")
async def heartbeat(mode: str) -> str:
    """Record that a worker is alive, for the API's readiness report."""
    from cp_api.core import utcnow
    from cp_api.deps import redis_client

    now = utcnow().isoformat()
    await redis_client().set("cp:worker:heartbeat", f"{mode}|{now}", ex=180)
    return now


ALL = [dispatch_outbox, run_maintenance, heartbeat]
