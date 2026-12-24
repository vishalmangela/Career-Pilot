"""Deterministic guards for external actions: emergency stop, action mode, daily caps and approvals.

Nothing in this module consults a model. It is the single place that decides whether an e-mail or a
submission may leave the platform.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from cp_contracts import Role, Topic
from cp_policies.automation import Limits, PolicyDefinition, local_day
from sqlalchemy import select

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, cap_used, emit, notify, release_cap, reserve_cap, tenant_flags, utcnow
from ..errors import PolicyBlocked
from ..telemetry import EXTERNAL_ACTIONS, POLICY_BLOCKS

CAP_KEYS = {"application": "applications", "email": "emails"}


def _block(reason: str, message: str, detail: Any = None) -> PolicyBlocked:
    POLICY_BLOCKS.labels(reason).inc()
    return PolicyBlocked(message, code=reason, detail=detail)


async def ensure_external_allowed(ctx: Ctx, kind: str, *, evidence_label: str = "sandbox") -> None:
    """Raise unless an external action of this kind may be dispatched right now."""
    s = get_settings()
    acct = await tenant_flags(ctx.db, ctx.tenant_id)
    if acct.emergency_stop:
        raise _block("emergency_stop", "the emergency stop is active: no external action is dispatched")
    if s.external_actions == "disabled":
        raise _block("external_actions_disabled", "external actions are disabled on this installation")
    if s.external_actions == "sandbox" and evidence_label != "sandbox":
        raise _block("sandbox_only", f"this installation only dispatches {kind} actions to the sandbox")
    if ctx.role == Role.VIEWER:
        raise _block("role", "viewers cannot trigger external actions")


async def effective_policy(ctx: Ctx) -> tuple[PolicyDefinition | None, m.PolicyRevision | None]:
    """The enabled policy revision that governs external actions for this user (most restrictive caps win)."""
    rows = (await ctx.db.execute(
        select(m.Policy, m.PolicyRevision).join(m.PolicyRevision, m.PolicyRevision.id == m.Policy.active_revision_id)
        .where(m.Policy.tenant_id == ctx.tenant_id, m.Policy.user_id == ctx.user_id, m.Policy.enabled.is_(True)))).all()
    best: tuple[PolicyDefinition, m.PolicyRevision] | None = None
    for _pol, rev in rows:
        d = PolicyDefinition(**rev.definition)
        if best is None or (d.limits.max_applications_per_day, d.limits.max_emails_per_day) < (
                best[0].limits.max_applications_per_day, best[0].limits.max_emails_per_day):
            best = (d, rev)
    return best if best else (None, None)


async def effective_limits(ctx: Ctx) -> tuple[Limits, str]:
    defn, _ = await effective_policy(ctx)
    if defn is None:
        return Limits(), "Asia/Kolkata"
    tz = defn.trigger.schedule.timezone if defn.trigger.schedule else "Asia/Kolkata"
    return defn.limits, tz


async def today_for(ctx: Ctx, now: datetime | None = None) -> date:
    _, tz = await effective_limits(ctx)
    return local_day(now or utcnow(), tz)


async def take_daily_cap(ctx: Ctx, kind: str, now: datetime | None = None) -> date:
    """Reserve one unit of today's cap for 'application' or 'email'. Atomic across concurrent workers."""
    limits, tz = await effective_limits(ctx)
    day = local_day(now or utcnow(), tz)
    limit = limits.max_applications_per_day if kind == "application" else limits.max_emails_per_day
    if not await reserve_cap(ctx, CAP_KEYS[kind], limit, day):
        used = await cap_used(ctx, CAP_KEYS[kind], day)
        raise _block("daily_cap", f"daily {kind} limit reached ({used}/{limit})", {"used": used, "limit": limit,
                                                                                 "day": day.isoformat()})
    return day


async def give_back_cap(ctx: Ctx, kind: str, day: date) -> None:
    await release_cap(ctx, CAP_KEYS[kind], day)


async def caps_status(ctx: Ctx) -> dict[str, Any]:
    limits, tz = await effective_limits(ctx)
    day = local_day(utcnow(), tz)
    return {"day": day.isoformat(), "timezone": tz,
            "applications": {"used": await cap_used(ctx, "applications", day), "limit": limits.max_applications_per_day},
            "emails": {"used": await cap_used(ctx, "emails", day), "limit": limits.max_emails_per_day},
            "max_followups": limits.max_followups, "followup_business_days": limits.followup_business_days}


def count_external(kind: str, outcome: str) -> None:
    EXTERNAL_ACTIONS.labels(kind, outcome).inc()


async def set_emergency_stop(ctx: Ctx, active: bool, reason: str = "") -> dict[str, Any]:
    """Tenant-wide stop for every external action and scheduled run. Any member may stop; only an
    admin may release it."""
    if active:
        ctx.require(Role.MEMBER)
    else:
        ctx.require(Role.ADMIN)
    acct = (await ctx.db.execute(select(m.Account).where(m.Account.id == ctx.tenant_id).with_for_update())).scalar_one()
    acct.emergency_stop = active
    acct.emergency_stop_at = utcnow() if active else None
    acct.emergency_stop_reason = reason[:500] if active else None
    await ctx.db.flush()
    await audit(ctx, "emergency_stop.on" if active else "emergency_stop.off", "account", ctx.tenant_id, {"reason": reason})
    await emit(ctx, Topic.EMERGENCY_STOP, {"active": active})
    await notify(ctx, "emergency_stop", "Emergency stop activated" if active else "Emergency stop released",
                 reason, severity="critical" if active else "info", link="/policies")
    return {"emergency_stop": active, "at": acct.emergency_stop_at.isoformat() if acct.emergency_stop_at else None}
