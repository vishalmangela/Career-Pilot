"""Deterministic guards for external actions: emergency stop, action mode, daily caps and approvals.

Nothing in this module consults a model. It is the single place that decides whether an e-mail or a
submission may leave the platform.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from cp_contracts import Role, Topic
from cp_policies.automation import Limits, PolicyDefinition, evaluate, local_day
from sqlalchemy import select

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, cap_used, emit, notify, release_cap, reserve_cap, tenant_flags, utcnow
from ..errors import PolicyBlocked
from ..telemetry import EXTERNAL_ACTIONS, POLICY_BLOCKS, log

CAP_KEYS = {"application": "applications", "email": "emails"}


def _block(reason: str, message: str, detail: Any = None) -> PolicyBlocked:
    POLICY_BLOCKS.labels(reason).inc()
    log.info("policy.blocked", reason=reason)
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


@dataclass(frozen=True)
class Grant:
    """A standing permission the candidate gave by enabling one policy revision."""

    policy: m.Policy
    revision: m.PolicyRevision
    definition: PolicyDefinition


async def enabled_policies(ctx: Ctx) -> list[Grant]:
    """This user's enabled policies with the revision each one is actually running, oldest first."""
    rows = (await ctx.db.execute(
        select(m.Policy, m.PolicyRevision).join(m.PolicyRevision, m.PolicyRevision.id == m.Policy.active_revision_id)
        .where(m.Policy.tenant_id == ctx.tenant_id, m.Policy.user_id == ctx.user_id, m.Policy.enabled.is_(True))
        .order_by(m.Policy.created_at, m.Policy.id))).all()
    return [Grant(pol, rev, PolicyDefinition(**rev.definition)) for pol, rev in rows]


async def effective_limits(ctx: Ctx) -> tuple[Limits, str]:
    """Daily caps for every external action of this user, whoever triggers it.

    Each cap is the lowest value any enabled policy sets, so enabling a second policy can only tighten a
    cap, never loosen one. With no policy enabled the product defaults apply. The day boundary follows the
    oldest enabled scheduled policy's timezone (Asia/Kolkata otherwise)."""
    grants = await enabled_policies(ctx)
    if not grants:
        return Limits(), "Asia/Kolkata"
    lims = [g.definition.limits for g in grants]
    first = lims[0]
    merged = first.model_copy(update={
        "max_applications_per_day": min(x.max_applications_per_day for x in lims),
        "max_emails_per_day": min(x.max_emails_per_day for x in lims),
        "max_followups": min(x.max_followups for x in lims),
    })
    tz = next((g.definition.trigger.schedule.timezone for g in grants if g.definition.trigger.schedule), "Asia/Kolkata")
    return merged, tz


_GRANT_FIELD = {"send_email": "email", "submit_application": "submission"}


async def any_policy_permits(ctx: Ctx, action: str) -> bool:
    """Whether the candidate has enabled any policy that dispatches this action without a per-item approval."""
    return any(getattr(g.definition.approvals, _GRANT_FIELD[action]) == "policy" for g in await enabled_policies(ctx))


async def policy_grant(ctx: Ctx, action: str, job_id: uuid.UUID | None, now: datetime | None = None) -> Grant | None:
    """The *executing* policy's own permission to dispatch one action for one job without asking.

    It exists only when all of these hold at this moment:

    * the caller is a policy run (the actor is set by the server, never by a request);
    * that policy belongs to this user, is enabled, and the revision it is running permits this kind of
      action without a per-item approval;
    * the job is still active and still satisfies a branch of that revision which contains the action.

    A person, an API token or an agent calling send/submit directly never gets a grant from here, and one
    policy's permission is never lent to another policy or to anything the policy did not select itself."""
    if ctx.actor_type != "policy" or job_id is None or action not in _GRANT_FIELD:
        return None
    grant = next((g for g in await enabled_policies(ctx) if str(g.policy.id) == ctx.actor_id), None)
    if grant is None or getattr(grant.definition.approvals, _GRANT_FIELD[action]) != "policy":
        return None
    from . import jobs  # local import: jobs does not depend on this module, but its imports are heavy

    views = await jobs.job_views(ctx, job_id=job_id)
    if not views:
        return None
    fired, _ = evaluate(grant.definition, views[0], now or utcnow())
    if not any(a.type == action for b in fired for a in b.actions):
        return None
    return grant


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
    log.info("external.action", kind=kind, outcome=outcome)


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
