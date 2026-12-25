"""Event runtime: transactional-outbox dispatcher, idempotent consumers and scheduled maintenance.

Events are written in the same transaction as the state change that caused them (``core.emit``).
The dispatcher delivers each event to every consumer registered for its topic. A consumer claims
``(consumer, event id)`` before it runs, so a redelivered event never repeats its effect. A failed
event is retried with backoff and parked as ``dead`` after ``MAX_ATTEMPTS``.

The same functions are driven three ways: the in-process loop (single-node installs), the Temporal
worker (activities call ``dispatch_batch`` / ``run_maintenance``) and tests (``drain``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from cp_contracts import POST_SUBMISSION, AppStatus, Topic
from sqlalchemy import select, update

from .. import models as m
from ..config import get_settings
from ..core import Ctx, claim_event, notify, purge_expired, scoped, utcnow
from ..db import session_scope
from ..deps import redis_client
from ..telemetry import OUTBOX_PENDING, log

MAX_ATTEMPTS = 8
Handler = Callable[[Ctx, dict[str, Any]], Awaitable[Any]]
_task: asyncio.Task[None] | None = None
_stop = asyncio.Event()


# ----------------------------------------------------------------------------- consumers


async def _jd_refresh_interview(ctx: Ctx, p: dict[str, Any]) -> Any:
    from . import interview

    diff = None
    rev = (await ctx.db.execute(select(m.JDRevision).where(m.JDRevision.id == uuid.UUID(p["new_revision_id"]),
                                                           m.JDRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    if rev is not None:
        diff = rev.diff_from_prev
    return await interview.on_jd_changed(ctx, uuid.UUID(p["job_id"]), diff)


async def _jd_recheck_packages(ctx: Ctx, p: dict[str, Any]) -> Any:
    """Approvals given against the old job description no longer describe what would be sent."""
    from . import applications as apps

    rows = (await ctx.db.execute(scoped(ctx, m.Application).where(m.Application.job_id == uuid.UUID(p["job_id"])))).scalars().all()
    n = 0
    for app in rows:
        if AppStatus(app.status) in POST_SUBMISSION:
            continue  # submitted history is pinned and stays as sent
        k = await apps.invalidate_approvals(ctx, app.id, "job description changed")
        if k:
            n += k
            await notify(ctx, "approval_invalidated", "Approval withdrawn: the job description changed",
                         "Review the package against the new description and approve again.", severity="warning",
                         link=f"/applications/{app.id}", dedupe_key=f"jdinv:{app.id}:{p.get('new_revision_id')}")
    return {"approvals_invalidated": n}


async def _eligibility_cancel(ctx: Ctx, p: dict[str, Any]) -> Any:
    """A job stopped being eligible (or expired): cancel what was scheduled for it."""
    from . import applications as apps

    if p.get("to") not in ("ineligible", "expired"):
        return {"cancelled": 0}
    rows = (await ctx.db.execute(scoped(ctx, m.Application).where(m.Application.job_id == uuid.UUID(p["job_id"])))).scalars().all()
    out = {"approvals": 0, "followups": 0, "policy_actions": 0}
    for app in rows:
        if app.status in (AppStatus.REJECTED, AppStatus.WITHDRAWN, AppStatus.CLOSED):
            continue
        pre = AppStatus(app.status) not in POST_SUBMISSION
        if pre:
            out["approvals"] += await apps.invalidate_approvals(ctx, app.id, f"job became {p['to']}")
        out["followups"] += await apps.cancel_followups(ctx, app.id, f"job {p['to']}")
        with contextlib.suppress(ModuleNotFoundError):
            from . import automation

            out["policy_actions"] += await automation.cancel_for_application(ctx, app.id, f"job became {p['to']}")
        if pre or out["followups"]:
            await notify(ctx, "eligibility_changed", f"Scheduled actions cancelled: job is {p['to']}",
                         "Pending approvals and scheduled follow-ups for this job were cancelled.", severity="warning",
                         link=f"/applications/{app.id}", dedupe_key=f"elig:{app.id}:{p['to']}")
    return out


async def _facts_rescore(ctx: Ctx, p: dict[str, Any]) -> Any:
    from . import jobs

    return await jobs.rescore_all(ctx)


async def _facts_reindex(ctx: Ctx, p: dict[str, Any]) -> Any:
    from . import interview

    return await interview.reindex_user(ctx)


async def _status_followups(ctx: Ctx, p: dict[str, Any]) -> Any:
    from . import mail

    if p.get("to") != AppStatus.SUBMITTED:
        return None
    return await mail.schedule_followups(ctx, uuid.UUID(p["application_id"]))


async def _status_workspace(ctx: Ctx, p: dict[str, Any]) -> Any:
    from . import interview

    if p.get("to") not in (AppStatus.SCREENING, AppStatus.SCHEDULED, AppStatus.INTERVIEWED):
        return None
    ws = await interview.ensure_workspace(ctx, uuid.UUID(p["application_id"]))
    return {"workspace_id": str(ws.id)}


async def _document_purge(ctx: Ctx, p: dict[str, Any]) -> Any:
    from . import retrieval

    return {"embeddings": await retrieval.purge_owner(ctx, "document", uuid.UUID(p["document_id"]))}


async def _job_imported_policies(ctx: Ctx, p: dict[str, Any]) -> Any:
    try:
        from . import automation
    except ModuleNotFoundError:
        return None
    return await automation.on_job_imported(ctx, uuid.UUID(p["job_id"]))


async def _stop_cancel(ctx: Ctx, p: dict[str, Any]) -> Any:
    """Emergency stop: nothing scheduled may fire. Runs in progress are cancelled; schedules stay paused until release."""
    if not p.get("active"):
        return None
    try:
        from . import automation
    except ModuleNotFoundError:
        return None
    return await automation.cancel_all_running(ctx, "emergency stop")


CONSUMERS: dict[str, list[tuple[str, Handler]]] = {
    Topic.JD_CHANGED: [("interview.refresh", _jd_refresh_interview), ("applications.recheck", _jd_recheck_packages)],
    Topic.ELIGIBILITY_CHANGED: [("scheduler.cancel", _eligibility_cancel)],
    Topic.FACT_CHANGED: [("jobs.rescore", _facts_rescore), ("interview.reindex", _facts_reindex)],
    Topic.APPLICATION_STATUS: [("mail.followups", _status_followups), ("interview.workspace", _status_workspace)],
    Topic.DOCUMENT_DELETED: [("retrieval.purge", _document_purge)],
    Topic.JOB_IMPORTED: [("automation.policies", _job_imported_policies)],
    Topic.EMERGENCY_STOP: [("automation.stop", _stop_cancel)],
}
# several of these in a row for one user describe one change; only the newest needs the expensive consumers
COALESCE = {Topic.FACT_CHANGED}


# ----------------------------------------------------------------------------- dispatcher


async def _fanout(row: m.Outbox) -> None:
    """Tell connected clients that something changed. Carries ids only, never content."""
    p = row.payload or {}
    user = p.get("user_id")
    if not user:
        return
    msg = {"topic": row.topic, "id": str(row.id), "at": utcnow().isoformat(),
           **{k: p[k] for k in ("application_id", "job_id", "message_id", "approval_id", "to", "from", "decision", "active") if k in p}}
    with contextlib.suppress(Exception):
        await redis_client().publish(f"cp:events:{row.tenant_id}:{user}", json.dumps(msg))


async def _deliver(event_id: uuid.UUID, *, skip_consumers: bool = False) -> str:
    """Deliver one event in its own transaction. Returns dispatched | retry | dead | gone."""
    try:
        async with session_scope() as db:
            row = (await db.execute(select(m.Outbox).where(m.Outbox.id == event_id, m.Outbox.status == "pending")
                                    .with_for_update(skip_locked=True))).scalar_one_or_none()
            if row is None:
                return "gone"
            p = row.payload or {}
            if not skip_consumers and p.get("user_id"):
                ctx = Ctx(db=db, tenant_id=row.tenant_id, user_id=uuid.UUID(p["user_id"]), role="member", actor_type="system",
                          actor_id="outbox", correlation_id=row.correlation_id or str(row.id))
                for name, handler in CONSUMERS.get(row.topic, []):
                    if await claim_event(db, name, row.id):
                        await handler(ctx, p)
            row.status, row.dispatched_at = "dispatched", utcnow()
            snapshot = row
        await _fanout(snapshot)
        return "dispatched"
    except Exception as e:  # noqa: BLE001 - one bad event must not stop the queue
        log.warning("outbox.delivery_failed", event_id=str(event_id), error=type(e).__name__, detail=str(e)[:300])
        async with session_scope() as db:
            row = (await db.execute(select(m.Outbox).where(m.Outbox.id == event_id).with_for_update())).scalar_one_or_none()
            if row is None or row.status != "pending":
                return "gone"
            row.attempts += 1
            row.last_error = f"{type(e).__name__}: {e}"[:2000]
            if row.attempts >= MAX_ATTEMPTS:
                row.status = "dead"
                return "dead"
            row.available_at = utcnow() + timedelta(seconds=min(900, 2 ** row.attempts))
            return "retry"


async def dispatch_batch(limit: int = 100, *, tenant_id: uuid.UUID | None = None) -> dict[str, int]:
    async with session_scope() as db:
        stmt = select(m.Outbox.id, m.Outbox.topic, m.Outbox.tenant_id, m.Outbox.payload["user_id"].astext).where(
            m.Outbox.status == "pending", m.Outbox.available_at <= utcnow()).order_by(m.Outbox.created_at, m.Outbox.id).limit(limit)
        if tenant_id is not None:
            stmt = stmt.where(m.Outbox.tenant_id == tenant_id)
        rows = (await db.execute(stmt)).all()
    last: dict[tuple[str, Any, Any], uuid.UUID] = {}
    for eid, topic, tid, uid in rows:
        if topic in COALESCE:
            last[(topic, tid, uid)] = eid
    out = {"dispatched": 0, "retry": 0, "dead": 0, "gone": 0, "coalesced": 0}
    for eid, topic, tid, uid in rows:
        skip = topic in COALESCE and last[(topic, tid, uid)] != eid
        res = await _deliver(eid, skip_consumers=skip)
        out[res] += 1
        out["coalesced"] += int(skip and res == "dispatched")
    return out


async def drain(max_rounds: int = 50, *, tenant_id: uuid.UUID | None = None) -> dict[str, int]:
    """Deliver until nothing deliverable is left (consumers may emit further events)."""
    total = {"dispatched": 0, "retry": 0, "dead": 0, "gone": 0, "coalesced": 0, "rounds": 0}
    for _ in range(max_rounds):
        r = await dispatch_batch(200, tenant_id=tenant_id)
        total["rounds"] += 1
        for k, v in r.items():
            total[k] += v
        if r["dispatched"] + r["dead"] == 0:
            break
    return total


async def outbox_stats(db: Any, tenant_id: uuid.UUID | None = None) -> dict[str, Any]:
    from sqlalchemy import func

    stmt = select(m.Outbox.status, func.count(), func.min(m.Outbox.created_at)).group_by(m.Outbox.status)
    if tenant_id is not None:
        stmt = stmt.where(m.Outbox.tenant_id == tenant_id)
    rows = (await db.execute(stmt)).all()
    by = {s: int(n) for s, n, _ in rows}
    oldest = next((o for s, _, o in rows if s == "pending"), None)
    return {"pending": by.get("pending", 0), "dead": by.get("dead", 0), "dispatched": by.get("dispatched", 0),
            "oldest_pending_age_s": round((utcnow() - oldest).total_seconds(), 1) if oldest else 0.0}


# ----------------------------------------------------------------------------- scheduled maintenance


async def _users(db: Any, tenant_id: uuid.UUID | None = None) -> list[tuple[uuid.UUID, uuid.UUID, str]]:
    stmt = select(m.Membership.tenant_id, m.Membership.user_id, m.Membership.role).join(m.Account, m.Account.id == m.Membership.tenant_id).where(
        m.Account.status == "active")
    if tenant_id is not None:
        stmt = stmt.where(m.Membership.tenant_id == tenant_id)
    return [(t, u, r) for t, u, r in (await db.execute(stmt)).all()]


async def run_maintenance(now: datetime | None = None, *, tenant_id: uuid.UUID | None = None,
                          tasks: tuple[str, ...] = ("reconcile", "followups", "reminders", "expire", "discovery", "policies",
                                                    "inbox")) -> dict[str, Any]:
    """Periodic work for every user, each task in its own transaction so one failure does not block the rest.

    Every task is idempotent and re-checks eligibility, limits and suppression at the time it runs.
    """
    from . import applications as apps
    from . import jobs, mail

    now = now or utcnow()
    async with session_scope() as db:
        users = await _users(db, tenant_id)
    out: dict[str, Any] = {"users": len(users), "errors": 0}

    async def one(name: str, tid: uuid.UUID, uid: uuid.UUID, role: str, fn: Callable[[Ctx], Awaitable[Any]]) -> None:
        try:
            async with session_scope() as db:
                ctx = Ctx(db=db, tenant_id=tid, user_id=uid, role=role, actor_type="worker", actor_id=f"maintenance.{name}")
                res = await fn(ctx)
            if isinstance(res, list):
                res = {"count": len(res)}
            elif isinstance(res, int) and not isinstance(res, bool):
                res = {"count": res}
            if isinstance(res, dict):
                agg = out.setdefault(name, {})
                for k, v in res.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        agg[k] = agg.get(k, 0) + v
        except Exception as e:  # noqa: BLE001
            out["errors"] += 1
            log.warning("maintenance.task_failed", task=name, error=type(e).__name__, detail=str(e)[:300])

    for tid, uid, role in users:
        if "reconcile" in tasks:
            await one("reconcile_submissions", tid, uid, role, lambda c: apps.reconcile_due(c))
            await one("reconcile_mail", tid, uid, role, lambda c: mail.reconcile_due_mail(c))
        if "expire" in tasks:
            await one("expire_jobs", tid, uid, role, lambda c: jobs.expire_jobs(c, now))
        if "discovery" in tasks:
            from . import sources

            await one("discovery", tid, uid, role, lambda c: sources.sync_due(c, now))
        if "followups" in tasks:
            await one("followups", tid, uid, role, lambda c: mail.process_due_followups(c, now=now))
        if "reminders" in tasks:
            await one("reminders", tid, uid, role, lambda c: mail.send_due_reminders(c, now=now))
        if "inbox" in tasks:
            await one("inbox", tid, uid, role, _sync_all_inboxes)
        if "policies" in tasks:
            try:
                from . import automation
            except ModuleNotFoundError:
                continue
            await one("policies", tid, uid, role, lambda c: automation.run_due(c, now=now))
    if "retention" in tasks:
        async with session_scope() as db:
            out["retention"] = await purge_expired(db)
    return out


async def _sync_all_inboxes(ctx: Ctx) -> Any:
    from . import mail

    return await mail.sync_inbox(ctx)


# ----------------------------------------------------------------------------- process lifecycle


async def _loop(interval_s: float) -> None:
    ticks = 0
    while not _stop.is_set():
        try:
            r = await dispatch_batch(100)
            ticks += 1
            if ticks % max(1, int(60 / max(interval_s, 0.1))) == 0:
                async with session_scope() as db:
                    OUTBOX_PENDING.set((await outbox_stats(db))["pending"])  # the backlog, once a minute
                await run_maintenance()
            if ticks % max(1, int(3600 / max(interval_s, 0.1))) == 0:
                await run_maintenance(tasks=("retention",))
            if r["dispatched"]:
                continue
        except Exception as e:  # noqa: BLE001
            log.warning("runtime.loop_error", error=type(e).__name__, detail=str(e)[:300])
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(_stop.wait(), timeout=interval_s)


async def startup(app: Any) -> None:
    """Start the in-process dispatcher unless a dedicated worker owns it (CP_INLINE_RUNTIME=false)."""
    global _task
    s = get_settings()
    if not getattr(s, "inline_runtime", True):
        return
    _stop.clear()
    _task = asyncio.create_task(_loop(float(getattr(s, "runtime_interval_s", 1.0))), name="cp-runtime")


async def shutdown(app: Any) -> None:
    global _task
    _stop.set()
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await _task
    _task = None


async def requeue_dead(db: Any, tenant_id: uuid.UUID) -> int:
    r = await db.execute(update(m.Outbox).where(m.Outbox.tenant_id == tenant_id, m.Outbox.status == "dead")
                         .values(status="pending", attempts=0, available_at=utcnow()))
    return r.rowcount or 0
