"""Automation: policies, revisions, simulation, dry runs, scheduled runs and their recovery.

A policy is a typed definition (``cp_policies.automation.PolicyDefinition``) kept as immutable,
numbered revisions. Editing creates a new revision; only an explicit activation by a person changes
what runs. A run pins the revision and the list of jobs it will touch when it starts, records one
step per job, and commits after every action, so a crashed or stopped run can be resumed without
repeating anything:

* every action is claimed in the effect ledger under ``policy:<policy>:<job>:<action>``;
* e-mail and submission keep their own idempotency keys and reconcile uncertain results;
* the emergency stop and the run's own status are re-read before every job and every action.

A policy never approves anything. It can prepare documents, draft messages and *request* approval.
It dispatches on its own only when the candidate enabled a revision that says so, acknowledged it,
and the server-side caps, suppression list and emergency stop still allow the action at that moment.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from cp_contracts import ActionType, ApprovalStatus, AppStatus, Role, SubmissionMode
from cp_policies.automation import (
    EIGHT_AM_INSTRUCTION,
    EXTERNAL_ACTIONS,
    OPEN_FOR_POLICY,
    PREPARE_ACTIONS,
    CompileError,
    JobView,
    PolicyDefinition,
    compile_instruction,
    default_policy,
    evaluate,
    local_day,
    next_runs,
    simulate,
    temporal_schedule_spec,
    to_graph,
)
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import models as m
from ..core import Ctx, audit, cap_used, notify, once, owned, scoped, tenant_flags, utcnow
from ..errors import Conflict, Forbidden, NotFound, PolicyBlocked, Unprocessable
from ..telemetry import WORKFLOW_RUNS, log
from . import applications as apps
from . import jobs, mail

RUN_KIND = "policy_run"
LEASE_S = 300  # a run that has not written a step for this long is treated as interrupted
PRESET_DEFAULT, PRESET_MORNING = "default", "morning_8am"


class PolicyIn(BaseModel):
    """Either plain English (``instruction``) or the typed definition from the visual editor."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    instruction: str | None = Field(default=None, max_length=2000)
    definition: dict[str, Any] | None = None
    timezone: str = Field(default="Asia/Kolkata", max_length=60)


# ============================================================================================ compile / validate


def parse_definition(data: dict[str, Any]) -> PolicyDefinition:
    try:
        return PolicyDefinition(**data)
    except ValidationError as e:
        problems = [{"field": ".".join(str(x) for x in err["loc"]), "message": err["msg"]} for err in e.errors()]
        raise Unprocessable("the policy definition is not valid", detail=problems) from e
    except (ValueError, KeyError) as e:  # an unknown timezone is raised by zoneinfo outside pydantic
        raise Unprocessable(f"the policy definition is not valid: {e}") from e


def compile_text(text: str, *, timezone: str = "Asia/Kolkata", name: str | None = None) -> tuple[PolicyDefinition, list[str]]:
    try:
        return compile_instruction(text, timezone=timezone, name=name)
    except CompileError as e:
        raise Unprocessable(str(e), code="cannot_compile", detail={"notes": getattr(e, "notes", [])}) from e
    except ValidationError as e:
        raise Unprocessable("the instruction compiles to an invalid policy", detail=[x["msg"] for x in e.errors()]) from e
    except (ValueError, KeyError) as e:
        raise Unprocessable(f"cannot compile the instruction: {e}", code="cannot_compile") from e


def _from_body(body: PolicyIn) -> tuple[PolicyDefinition, list[str], str]:
    if (body.instruction is None) == (body.definition is None):
        raise Unprocessable("provide either instruction (plain English) or definition (typed), not both")
    if body.instruction is not None:
        defn, notes = compile_text(body.instruction, timezone=body.timezone, name=body.name)
        return defn, notes, body.instruction
    data = dict(body.definition or {})
    if body.name:
        data["name"] = body.name
    return parse_definition(data), [], ""


def automatic_external(defn: PolicyDefinition) -> list[str]:
    """External actions this definition would dispatch without a per-item approval."""
    out = set()
    for b in defn.branches:
        for a in b.actions:
            if a.type == "send_email" and defn.approvals.email == "policy":
                out.add("send_email")
            if a.type == "submit_application" and defn.approvals.submission == "policy":
                out.add("submit_application")
    return sorted(out)


def describe(defn: PolicyDefinition, notes: list[str] | None = None) -> dict[str, Any]:
    sch = defn.trigger.schedule
    return {"definition": defn.model_dump(mode="json"), "digest": defn.digest(), "notes": notes or [],
            "graph": to_graph(defn), "automatic_external_actions": automatic_external(defn),
            "schedule": temporal_schedule_spec(sch) if sch and defn.trigger.type == "schedule" else None,
            "next_runs": [d.isoformat() for d in next_runs(sch, utcnow(), 3)] if sch and defn.trigger.type == "schedule" else []}


async def simulate_definition(ctx: Ctx, defn: PolicyDefinition, now: datetime | None = None) -> dict[str, Any]:
    """Dry evaluation against the candidate's current jobs. Reads only; performs and stores nothing."""
    now = now or utcnow()
    tz = defn.trigger.schedule.timezone if defn.trigger.schedule else "Asia/Kolkata"
    day = local_day(now, tz)
    acct = await tenant_flags(ctx.db, ctx.tenant_id)
    sim = simulate(defn, await jobs.job_views(ctx), now, applications_today=await cap_used(ctx, "applications", day),
                   emails_today=await cap_used(ctx, "emails", day), emergency_stop=bool(acct.emergency_stop))
    return sim.model_dump(mode="json")


# ============================================================================================ storage


def revision_view(rev: m.PolicyRevision, *, full: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {"id": str(rev.id), "revision_no": rev.revision_no, "digest": rev.definition_hash,
                           "created_by": rev.created_by, "created_at": rev.created_at.isoformat() if rev.created_at else None,
                           "activated_at": rev.activated_at.isoformat() if rev.activated_at else None,
                           "source_text": rev.source_text, "notes": list(rev.compile_notes or [])}
    if full:
        defn = PolicyDefinition(**rev.definition)
        out.update(definition=rev.definition, graph=to_graph(defn), automatic_external_actions=automatic_external(defn),
                   simulation=rev.simulation or None)
    return out


async def _revision(ctx: Ctx, rev_id: uuid.UUID | None) -> m.PolicyRevision | None:
    if rev_id is None:
        return None
    return (await ctx.db.execute(select(m.PolicyRevision).where(
        m.PolicyRevision.id == rev_id, m.PolicyRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()


async def policy_view(ctx: Ctx, pol: m.Policy, *, full: bool = False) -> dict[str, Any]:
    cur, act = await _revision(ctx, pol.current_revision_id), await _revision(ctx, pol.active_revision_id)
    defn = PolicyDefinition(**cur.definition) if cur else None
    sch = defn.trigger.schedule if defn else None
    out: dict[str, Any] = {
        "id": str(pol.id), "name": pol.name, "preset_key": pol.preset_key, "enabled": pol.enabled,
        "description": defn.description if defn else "", "trigger": defn.trigger.type if defn else None,
        "schedule": sch.model_dump(mode="json") if sch else None,
        "current_revision_no": cur.revision_no if cur else None, "active_revision_no": act.revision_no if act else None,
        "pending_activation": bool(pol.enabled and cur and act and cur.id != act.id),
        "automatic_external_actions": automatic_external(defn) if defn else [],
        "approvals": defn.approvals.model_dump() if defn else None, "limits": defn.limits.model_dump() if defn else None,
        "last_run_at": pol.last_run_at.isoformat() if pol.last_run_at else None,
        "next_run_at": pol.next_run_at.isoformat() if pol.next_run_at else None,
    }
    if full:
        out["current"] = revision_view(cur) if cur else None
        out["active"] = revision_view(act) if act and (not cur or act.id != cur.id) else None
    return out


async def _save_revision(ctx: Ctx, pol: m.Policy, defn: PolicyDefinition, notes: list[str], source_text: str,
                         *, created_by: str | None = None) -> m.PolicyRevision:
    last = (await ctx.db.execute(select(func.coalesce(func.max(m.PolicyRevision.revision_no), 0)).where(
        m.PolicyRevision.policy_id == pol.id))).scalar_one()
    rev = m.PolicyRevision(tenant_id=ctx.tenant_id, policy_id=pol.id, revision_no=int(last) + 1, source_text=source_text,
                           definition=defn.model_dump(mode="json"), definition_hash=defn.digest(), compile_notes=notes,
                           simulation=await simulate_definition(ctx, defn), created_by=created_by or ctx.actor)
    ctx.db.add(rev)
    await ctx.db.flush()
    pol.current_revision_id = rev.id
    await ctx.db.flush()
    return rev


def _first_fire(defn: PolicyDefinition, now: datetime) -> datetime | None:
    sch = defn.trigger.schedule
    return next_runs(sch, now, 1)[0] if sch and defn.trigger.type == "schedule" else None


async def ensure_presets(ctx: Ctx) -> None:
    """The specification's defaults: an active discover-and-shortlist policy (nothing external) and the
    8 AM preparation preset, which stays disabled until the candidate turns it on."""
    have = set((await ctx.db.execute(select(m.Policy.preset_key).where(
        m.Policy.tenant_id == ctx.tenant_id, m.Policy.user_id == ctx.user_id, m.Policy.preset_key.is_not(None)))).scalars())
    now = utcnow()
    morning, notes = compile_instruction(EIGHT_AM_INSTRUCTION, name="8 AM cloud leadership preparation")
    presets = [(PRESET_DEFAULT, default_policy(), [], "", True), (PRESET_MORNING, morning, notes, EIGHT_AM_INSTRUCTION, False)]
    for key, defn, n, src, enabled in presets:
        if key in have:
            continue
        new_id = (await ctx.db.execute(pg_insert(m.Policy).values(
            tenant_id=ctx.tenant_id, user_id=ctx.user_id, name=defn.name, preset_key=key, enabled=False)
            .on_conflict_do_nothing(index_elements=["tenant_id", "user_id", "name"]).returning(m.Policy.id))).scalar_one_or_none()
        if new_id is None:
            continue  # created concurrently, or the candidate already has a policy with this name
        pol = (await ctx.db.execute(select(m.Policy).where(m.Policy.id == new_id).with_for_update())).scalar_one()
        rev = await _save_revision(ctx, pol, defn, n, src, created_by="system:preset")
        if enabled:  # internal actions only: it shortlists and notifies, it never contacts anyone
            pol.enabled, pol.active_revision_id, rev.activated_at = True, rev.id, now
            pol.next_run_at, pol.schedule_id = _first_fire(defn, now), f"policy-{pol.id}"
        await ctx.db.flush()


async def list_policies(ctx: Ctx) -> list[dict[str, Any]]:
    await ensure_presets(ctx)
    rows = (await ctx.db.execute(scoped(ctx, m.Policy).order_by(m.Policy.created_at))).scalars().all()
    return [await policy_view(ctx, p) for p in rows]


async def get_policy(ctx: Ctx, policy_id: uuid.UUID) -> dict[str, Any]:
    return await policy_view(ctx, await owned(ctx, m.Policy, policy_id, what="policy"), full=True)


async def create_policy(ctx: Ctx, body: PolicyIn) -> dict[str, Any]:
    ctx.require(Role.MEMBER)
    defn, notes, src = _from_body(body)
    clash = (await ctx.db.execute(select(m.Policy.id).where(
        m.Policy.tenant_id == ctx.tenant_id, m.Policy.user_id == ctx.user_id, m.Policy.name == defn.name))).first()
    if clash:
        raise Conflict("you already have a policy with this name")
    pol = m.Policy(tenant_id=ctx.tenant_id, user_id=ctx.user_id, name=defn.name, enabled=False)
    ctx.db.add(pol)
    await ctx.db.flush()
    rev = await _save_revision(ctx, pol, defn, notes, src)
    await audit(ctx, "policy.created", "policy", pol.id, {"name": pol.name, "revision_no": rev.revision_no, "digest": rev.definition_hash})
    await ctx.db.refresh(pol)
    return await policy_view(ctx, pol, full=True)


async def update_policy(ctx: Ctx, policy_id: uuid.UUID, body: PolicyIn) -> dict[str, Any]:
    """Save a new revision. An enabled policy keeps running its active revision until a person activates
    the new one: an edit never silently changes what runs."""
    ctx.require(Role.MEMBER)
    pol = await owned(ctx, m.Policy, policy_id, lock=True, what="policy")
    if body.name is None and body.definition is None:
        body = body.model_copy(update={"name": pol.name})
    defn, notes, src = _from_body(body)
    if defn.name != pol.name:
        clash = (await ctx.db.execute(select(m.Policy.id).where(
            m.Policy.tenant_id == ctx.tenant_id, m.Policy.user_id == ctx.user_id, m.Policy.name == defn.name,
            m.Policy.id != pol.id))).first()
        if clash:
            raise Conflict("you already have a policy with this name")
        pol.name = defn.name
    cur = await _revision(ctx, pol.current_revision_id)
    if cur is not None and cur.definition_hash == defn.digest():
        return await policy_view(ctx, pol, full=True)  # nothing changed: no new revision
    rev = await _save_revision(ctx, pol, defn, notes, src)
    await audit(ctx, "policy.revised", "policy", pol.id, {"revision_no": rev.revision_no, "digest": rev.definition_hash,
                                                         "active_unchanged": bool(pol.enabled)})
    await ctx.db.refresh(pol)
    return await policy_view(ctx, pol, full=True)


async def delete_policy(ctx: Ctx, policy_id: uuid.UUID) -> None:
    ctx.require(Role.MEMBER)
    pol = await owned(ctx, m.Policy, policy_id, lock=True, what="policy")
    if pol.enabled:
        raise Conflict("disable the policy before deleting it")
    await audit(ctx, "policy.deleted", "policy", pol.id, {"name": pol.name})
    await ctx.db.delete(pol)
    await ctx.db.flush()


async def list_revisions(ctx: Ctx, policy_id: uuid.UUID) -> list[dict[str, Any]]:
    pol = await owned(ctx, m.Policy, policy_id, what="policy")
    rows = (await ctx.db.execute(select(m.PolicyRevision).where(m.PolicyRevision.policy_id == pol.id)
                                 .order_by(m.PolicyRevision.revision_no.desc()))).scalars().all()
    return [{**revision_view(r, full=False), "is_current": r.id == pol.current_revision_id,
             "is_active": r.id == pol.active_revision_id and pol.enabled} for r in rows]


async def _revision_no(ctx: Ctx, pol: m.Policy, revision_no: int) -> m.PolicyRevision:
    rev = (await ctx.db.execute(select(m.PolicyRevision).where(
        m.PolicyRevision.policy_id == pol.id, m.PolicyRevision.revision_no == revision_no))).scalar_one_or_none()
    if rev is None:
        raise NotFound("revision not found")
    return rev


async def get_revision(ctx: Ctx, policy_id: uuid.UUID, revision_no: int) -> dict[str, Any]:
    pol = await owned(ctx, m.Policy, policy_id, what="policy")
    return revision_view(await _revision_no(ctx, pol, revision_no))


async def set_enabled(ctx: Ctx, policy_id: uuid.UUID, enabled: bool, *, revision_no: int | None = None,
                      acknowledge_external: bool = False) -> dict[str, Any]:
    """Turn a policy on (activating a revision) or off.

    Turning on is a grant of permission, so only a person in their browser session can do it, and a
    revision that would send or submit without a per-item approval needs an explicit acknowledgement.
    Turning off is always allowed to any member and stops the policy's running work."""
    ctx.require(Role.MEMBER)
    pol = await owned(ctx, m.Policy, policy_id, lock=True, what="policy")
    now = utcnow()
    if not enabled:
        pol.enabled, pol.next_run_at = False, None
        n = (await ctx.db.execute(update(m.WorkflowRun).where(
            m.WorkflowRun.tenant_id == ctx.tenant_id, m.WorkflowRun.policy_id == pol.id, m.WorkflowRun.status == "running")
            .values(status="cancelled", ended_at=now, error="policy disabled"))).rowcount or 0
        await audit(ctx, "policy.disabled", "policy", pol.id, {"runs_cancelled": n})
        await ctx.db.flush()
        await ctx.db.refresh(pol)
        return await policy_view(ctx, pol, full=True)
    if not ctx.human:
        raise Forbidden("only you, signed in to the application, can turn a policy on")
    rev = await _revision_no(ctx, pol, revision_no) if revision_no is not None else await _revision(ctx, pol.current_revision_id)
    if rev is None:
        raise Conflict("this policy has no revision to activate")
    defn = PolicyDefinition(**rev.definition)
    auto = automatic_external(defn)
    if auto and not acknowledge_external:
        raise PolicyBlocked(
            "this revision would act without asking you each time; review the simulation and confirm", status=409,
            code="acknowledgement_required", detail={"automatic_external_actions": auto, "simulation": await simulate_definition(ctx, defn)})
    pol.enabled, pol.active_revision_id, rev.activated_at = True, rev.id, now
    pol.next_run_at, pol.schedule_id = _first_fire(defn, now), f"policy-{pol.id}"
    await ctx.db.flush()
    await audit(ctx, "policy.enabled", "policy", pol.id, {"revision_no": rev.revision_no, "digest": rev.definition_hash,
                                                         "automatic_external_actions": auto, "acknowledged": bool(auto)})
    await ctx.db.refresh(pol)
    return await policy_view(ctx, pol, full=True)


async def rollback(ctx: Ctx, policy_id: uuid.UUID, revision_no: int) -> dict[str, Any]:
    """Make an earlier definition current again as a *new* revision, so history is never rewritten.
    An enabled policy starts running it immediately, which is why this is a person's decision."""
    ctx.require(Role.MEMBER)
    pol = await owned(ctx, m.Policy, policy_id, lock=True, what="policy")
    old = await _revision_no(ctx, pol, revision_no)
    defn = PolicyDefinition(**old.definition)
    if pol.enabled and not ctx.human:
        raise Forbidden("only you, signed in to the application, can change what an enabled policy runs")
    if pol.enabled and automatic_external(defn):
        raise PolicyBlocked("that revision acts without asking each time: disable the policy, roll back, then enable it "
                            "again with the acknowledgement", status=409, code="acknowledgement_required")
    rev = await _save_revision(ctx, pol, defn, [f"rolled back to revision {old.revision_no}"], old.source_text)
    if pol.enabled:
        pol.active_revision_id, rev.activated_at = rev.id, utcnow()
        pol.next_run_at = _first_fire(defn, utcnow())
    await audit(ctx, "policy.rolled_back", "policy", pol.id, {"to_revision_no": old.revision_no, "new_revision_no": rev.revision_no})
    await ctx.db.flush()
    await ctx.db.refresh(pol)
    return await policy_view(ctx, pol, full=True)


async def simulate_policy(ctx: Ctx, policy_id: uuid.UUID, *, revision_no: int | None = None) -> dict[str, Any]:
    pol = await owned(ctx, m.Policy, policy_id, what="policy")
    rev = await _revision_no(ctx, pol, revision_no) if revision_no is not None else await _revision(ctx, pol.current_revision_id)
    if rev is None:
        raise NotFound("revision not found")
    sim = await simulate_definition(ctx, PolicyDefinition(**rev.definition))
    rev.simulation = sim
    await ctx.db.flush()
    return {"policy_id": str(pol.id), "revision_no": rev.revision_no, **sim}


async def history(ctx: Ctx, policy_id: uuid.UUID) -> dict[str, Any]:
    pol = await owned(ctx, m.Policy, policy_id, what="policy")
    events = (await ctx.db.execute(select(m.AuditEvent).where(
        m.AuditEvent.tenant_id == ctx.tenant_id, m.AuditEvent.target_type == "policy", m.AuditEvent.target_id == str(pol.id))
        .order_by(m.AuditEvent.seq.desc()).limit(200))).scalars().all()
    return {"revisions": await list_revisions(ctx, pol.id),
            "events": [{"at": e.created_at.isoformat(), "action": e.action, "actor": f"{e.actor_type}:{e.actor_id}",
                        "detail": e.detail} for e in events],
            "runs": await list_runs(ctx, policy_id=pol.id, limit=20)}


# ============================================================================================ runs


def run_view(run: m.WorkflowRun, *, full: bool = False) -> dict[str, Any]:
    res = dict(run.result or {})
    out: dict[str, Any] = {
        "id": str(run.id), "policy_id": str(run.policy_id) if run.policy_id else None, "status": run.status,
        "dry_run": run.dry_run, "trigger": (run.input or {}).get("trigger"), "revision_no": (run.input or {}).get("revision_no"),
        "scheduled_for": (run.input or {}).get("scheduled_for"), "engine": run.engine,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "ended_at": run.ended_at.isoformat() if run.ended_at else None, "error": run.error,
        "jobs_planned": len((run.input or {}).get("job_ids") or []), "jobs_done": len(run.steps or []),
        "summary": res.get("summary"), "resumed": res.get("resumed", 0),
    }
    if full:
        out["steps"] = list(run.steps or [])
    return out


async def list_runs(ctx: Ctx, *, policy_id: uuid.UUID | None = None, limit: int = 50) -> list[dict[str, Any]]:
    stmt = select(m.WorkflowRun).where(m.WorkflowRun.tenant_id == ctx.tenant_id, m.WorkflowRun.user_id == ctx.user_id,
                                       m.WorkflowRun.kind == RUN_KIND)
    if policy_id is not None:
        stmt = stmt.where(m.WorkflowRun.policy_id == policy_id)
    rows = (await ctx.db.execute(stmt.order_by(m.WorkflowRun.started_at.desc()).limit(min(limit, 200)))).scalars().all()
    return [run_view(r) for r in rows]


async def get_run(ctx: Ctx, run_id: uuid.UUID) -> dict[str, Any]:
    run = (await ctx.db.execute(select(m.WorkflowRun).where(
        m.WorkflowRun.id == run_id, m.WorkflowRun.tenant_id == ctx.tenant_id, m.WorkflowRun.user_id == ctx.user_id,
        m.WorkflowRun.kind == RUN_KIND))).scalar_one_or_none()
    if run is None:
        raise NotFound("run not found")
    return run_view(run, full=True)


def _run_correlation(run_id: uuid.UUID) -> str:
    return f"policy-run-{run_id}"


async def _halt_reason(ctx: Ctx, run_id: uuid.UUID, defn: PolicyDefinition | None = None) -> str | None:
    """Re-read, from the database, whether this run may continue."""
    if (await ctx.db.execute(select(m.Account.emergency_stop).where(m.Account.id == ctx.tenant_id))).scalar_one():
        return "emergency stop"
    status = (await ctx.db.execute(select(m.WorkflowRun.status).where(m.WorkflowRun.id == run_id))).scalar_one_or_none()
    if status != "running":
        return f"run is {status}"
    budget = defn.limits.budget_per_run if defn is not None else None
    if budget is not None:
        spent = (await ctx.db.execute(select(func.coalesce(func.sum(m.Usage.cost), 0.0)).where(
            m.Usage.tenant_id == ctx.tenant_id, m.Usage.correlation_id == _run_correlation(run_id)))).scalar_one()
        if float(spent) >= budget:
            return f"run budget reached ({float(spent):.4f} of {budget:.4f}, estimated)"
    return None


async def _ledger_state(ctx: Ctx, policy_id: uuid.UUID) -> tuple[dict[str, set[str]], set[str]]:
    """From the effect ledger: job id -> actions this policy has finished (or given up on), and every job
    it has touched at all."""
    prefix = f"policy:{policy_id}:"
    rows = (await ctx.db.execute(select(m.EffectLedger.effect_key, m.EffectLedger.state).where(
        m.EffectLedger.tenant_id == ctx.tenant_id, m.EffectLedger.kind == "policy_action",
        m.EffectLedger.effect_key.like(prefix + "%")))).all()
    done: dict[str, set[str]] = {}
    seen: set[str] = set()
    for key, state in rows:
        job_id, _, action = key[len(prefix):].partition(":")
        seen.add(job_id)
        if state in ("done", "failed"):
            done.setdefault(job_id, set()).add(action)
    return done, seen


async def _start(ctx: Ctx, pol: m.Policy, rev: m.PolicyRevision, *, trigger: str, key: str, now: datetime,
                 dry_run: bool = False, only_job: uuid.UUID | None = None, scheduled_for: datetime | None = None) -> uuid.UUID | None:
    """Create the run row. The workflow id is unique, so a second worker starting the same scheduled run
    gets ``None`` and does nothing."""
    defn = PolicyDefinition(**rev.definition)
    views = await jobs.job_views(ctx)
    if only_job is not None:
        views = [v for v in views if v.job_id == str(only_job)]
    tz = defn.trigger.schedule.timezone if defn.trigger.schedule else "Asia/Kolkata"
    day = local_day(now, tz)
    # plan over every match, drop jobs this policy has nothing left to do for, then apply the per-run limit:
    # finished work must not crowd new matches out of a run
    wide = defn.model_copy(update={"limits": defn.limits.model_copy(update={"max_jobs_per_run": 500})})
    sim = simulate(wide, views, now, applications_today=await cap_used(ctx, "applications", day),
                   emails_today=await cap_used(ctx, "emails", day))
    done, seen = ({}, set()) if dry_run else await _ledger_state(ctx, pol.id)
    todo = [a for a in sim.affected if dry_run or not set(a["actions"]) <= done.get(a["job_id"], set())]
    todo.sort(key=lambda a: a["job_id"] in seen)  # stable: matches this policy has not touched yet come first
    job_ids = [a["job_id"] for a in todo][: defn.limits.max_jobs_per_run]
    wid = f"policy:{pol.id}:{'dry:' if dry_run else ''}{trigger}:{key}"[:200]
    run_id = (await ctx.db.execute(pg_insert(m.WorkflowRun).values(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, kind=RUN_KIND, engine="inline", workflow_id=wid, status="running",
        policy_id=pol.id, policy_revision_id=rev.id, dry_run=dry_run, correlation_id=ctx.correlation_id, steps=[],
        input={"trigger": trigger, "scheduled_for": scheduled_for.isoformat() if scheduled_for else None,
               "revision_no": rev.revision_no, "digest": rev.definition_hash, "job_ids": job_ids,
               "jobs_considered": sim.jobs_considered, "at": now.isoformat()},
        result={"lease_until": (utcnow() + timedelta(seconds=LEASE_S)).isoformat()})
        .on_conflict_do_nothing(index_elements=["workflow_id"]).returning(m.WorkflowRun.id))).scalar_one_or_none()
    if run_id is None:
        return None
    if not dry_run:
        pol.last_run_at = now
    await audit(ctx, "policy.run_started", "policy", pol.id, {"run_id": str(run_id), "trigger": trigger, "dry_run": dry_run,
                                                             "revision_no": rev.revision_no, "jobs": len(job_ids)})
    await ctx.db.commit()  # the run exists before any of its work starts
    return run_id


async def execute_run(ctx: Ctx, run_id: uuid.UUID, *, now: datetime | None = None, resumed: bool = False) -> dict[str, Any]:
    """Work through the run's pinned job list, one committed step per job. Safe to call again on a run
    that stopped half-way: finished jobs are skipped and every action is claimed before it happens."""
    now = now or utcnow()
    run = (await ctx.db.execute(select(m.WorkflowRun).where(
        m.WorkflowRun.id == run_id, m.WorkflowRun.tenant_id == ctx.tenant_id).with_for_update())).scalar_one()
    if run.status != "running":
        return run_view(run, full=True)
    rev = (await ctx.db.execute(select(m.PolicyRevision).where(m.PolicyRevision.id == run.policy_revision_id))).scalar_one()
    pol = (await ctx.db.execute(select(m.Policy).where(m.Policy.id == run.policy_id))).scalar_one()
    defn, pol_id, rev_id, rev_no, dry = PolicyDefinition(**rev.definition), pol.id, rev.id, rev.revision_no, run.dry_run
    planned: list[str] = list((run.input or {}).get("job_ids") or [])
    steps: list[dict[str, Any]] = list(run.steps or [])
    meta = dict(run.result or {})
    meta["resumed"] = int(meta.get("resumed", 0)) + (1 if resumed else 0)
    meta["lease_until"] = (utcnow() + timedelta(seconds=LEASE_S)).isoformat()
    run.result = meta
    await ctx.db.commit()

    views = {v.job_id: v for v in await jobs.job_views(ctx)}
    done = {s["job_id"] for s in steps}
    halted: str | None = None
    for jid in planned:
        if jid in done:
            continue
        halted = await _halt_reason(ctx, run_id, defn)
        if halted:
            break
        view = views.get(jid)
        if view is None:
            step: dict[str, Any] = {"job_id": jid, "actions": [], "skipped": "job is no longer active"}
        else:
            step = await _process_job(ctx, run_id, pol_id, rev_id, rev_no, defn, view, now, dry)
        steps.append(step)
        await _checkpoint(ctx, run_id, steps, meta)
        if step.get("halt"):
            halted = step["halt"]
            break
    return await _finish(ctx, run_id, pol_id, steps, meta, halted, dry)


async def _checkpoint(ctx: Ctx, run_id: uuid.UUID, steps: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    meta["lease_until"] = (utcnow() + timedelta(seconds=LEASE_S)).isoformat()
    await ctx.db.execute(update(m.WorkflowRun).where(m.WorkflowRun.id == run_id, m.WorkflowRun.status == "running")
                         .values(steps=list(steps), result=dict(meta)))
    await ctx.db.commit()


async def _finish(ctx: Ctx, run_id: uuid.UUID, pol_id: uuid.UUID, steps: list[dict[str, Any]], meta: dict[str, Any],
                  halted: str | None, dry: bool) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for s in steps:
        for a in s.get("actions", []):
            counts[a["outcome"]] = counts.get(a["outcome"], 0) + 1
    meta.pop("lease_until", None)
    meta["summary"] = {"jobs": len(steps), "outcomes": counts, "halted": halted}
    run = (await ctx.db.execute(select(m.WorkflowRun).where(m.WorkflowRun.id == run_id).with_for_update())).scalar_one()
    if run.status == "running":
        run.status = "cancelled" if halted else "completed"
        run.error = halted
        WORKFLOW_RUNS.labels("dry_run" if dry else run.kind, run.status).inc()
    run.steps, run.result, run.ended_at = list(steps), dict(meta), utcnow()
    await audit(ctx, "policy.run_finished", "policy", pol_id, {"run_id": str(run_id), "status": run.status, "dry_run": dry,
                                                              "outcomes": counts, "halted": halted})
    await ctx.db.commit()
    return run_view(run, full=True)


# ---- one job ------------------------------------------------------------------------------------
#
# Outcomes of one action for one job:
#   done                  finished, or there is nothing to do because the goal already holds   -> never repeated
#   skipped               cannot be done yet (no contact, no draft, manual mode)               -> looked at again next run
#   waiting_for_approval  the policy asks first; the candidate's approval dispatches it        -> looked at again next run
#   blocked               a guard refused (daily cap, emergency stop, package not ready)       -> looked at again next run
#   failed / gave_up      an error; retried on later runs up to the policy's retry limit, then left to the candidate


async def _recipient(ctx: Ctx, app: m.Application) -> tuple[str | None, str | None]:
    """Who an application e-mail may go to: the recipient the candidate set, else a recruiting contact
    the candidate marked as authorised for that employer. Never an address guessed from a posting."""
    if app.recipient and mail._EMAIL_RE.match(app.recipient):  # noqa: SLF001
        return app.recipient, None
    if app.employer_id is None:
        return None, None
    rec = (await ctx.db.execute(scoped(ctx, m.Recruiter).where(
        m.Recruiter.employer_id == app.employer_id, m.Recruiter.authorized.is_(True), m.Recruiter.opted_out.is_(False))
        .order_by(m.Recruiter.created_at).limit(1))).scalar_one_or_none()
    return (rec.email, rec.name or None) if rec else (None, None)


async def _application_message(ctx: Ctx, app_id: uuid.UUID) -> m.EmailMessage | None:
    """The application e-mail for this application, in whatever state it is: a draft, awaiting approval,
    being sent, of uncertain outcome, or sent. Only a cancelled or bounced one is ignored, so a message
    that may already have left is never drafted a second time."""
    return (await ctx.db.execute(scoped(ctx, m.EmailMessage).where(
        m.EmailMessage.application_id == app_id, m.EmailMessage.direction == "out", m.EmailMessage.kind == "application",
        m.EmailMessage.status.not_in(["cancelled", "bounced"]))
        .order_by(m.EmailMessage.created_at.desc()).limit(1))).scalar_one_or_none()


_UNSENT = ("draft", "pending_approval", "approved")


async def _act(ctx: Ctx, action: str, types: list[str], defn: PolicyDefinition, rev_id: uuid.UUID, job_id: uuid.UUID,
               title: str) -> tuple[str, Any]:
    """Perform one action for one job. Returns ``(outcome, detail)``; raises ``PolicyBlocked`` when a
    guard refuses it. Every branch is written so that doing it twice changes nothing the second time."""
    app, _ = await apps.ensure_application(ctx, job_id)
    if action == "shortlist":
        if app.status in (AppStatus.DISCOVERED, AppStatus.ANALYZED):
            await apps.advance(ctx, app, AppStatus.SHORTLISTED, reason="policy threshold met")
            return "done", {"application_id": str(app.id)}
        return "done", f"application is already {app.status}"
    if action == "prioritize":
        if app.priority != "high":
            app.priority = "high"
            await ctx.db.flush()
        return "done", None
    if action == "notify":
        await notify(ctx, "policy_match", f"Strong match: {title}"[:200], "A policy flagged this role for you.",
                     link=f"/jobs/{job_id}", dedupe_key=f"policy-match:{job_id}")
        return "done", None
    if action == "archive":
        await jobs.set_status(ctx, job_id, "archived")
        return "done", None
    if action == "schedule_followups":
        out = await mail.schedule_followups(ctx, app.id)
        return ("done" if out.get("scheduled") else "skipped"), out
    if app.status not in OPEN_FOR_POLICY:
        return "done", f"application is {app.status}: nothing further for a policy to do"
    if action in ("prepare_resume", "prepare_cover_letter"):
        want_letter = "prepare_cover_letter" in types
        if app.resume_id is not None and (app.cover_letter_id is not None or not want_letter):
            return "done", "documents already prepared"
        if action == "prepare_cover_letter" and "prepare_resume" in types and app.resume_id is None:
            return "skipped", "prepared together with the resume"
        detail = await apps.prepare_package(ctx, app.id, with_letter=want_letter)
        return "done", {"application_id": str(app.id), "status": detail.get("status")}
    msg = await _application_message(ctx, app.id)
    if action == "prepare_email":
        if msg is not None:
            return "done", f"an application e-mail already exists ({msg.status})"
        to, name = await _recipient(ctx, app)
        if to is None:
            return "skipped", "no authorised recruiting contact for this employer"
        if await mail.suppressed(ctx, [to]):
            return "skipped", "the contact has opted out or bounced"
        attach = [k for k, have in (("resume", app.resume_id), ("cover_letter", app.cover_letter_id)) if have]
        new = await mail.create_draft(ctx, mail.DraftIn(kind="application", application_id=app.id, to=[to],
                                                         recipient_name=name, attach=attach), created_by_agent=True)
        return "done", {"message_id": str(new.id)}
    if action == "request_approval":
        asked: list[str] = []
        if msg is not None and msg.status == "draft":
            a = await mail.request_send_approval(ctx, msg.id, policy_revision_id=rev_id)
            asked.append(f"send_email:{a.id}")
        if app.connector_key not in (None, "manual") and app.submission_mode != SubmissionMode.MANUAL:
            pending = (await ctx.db.execute(select(m.Approval.id).where(
                m.Approval.tenant_id == ctx.tenant_id, m.Approval.application_id == app.id,
                m.Approval.action_type == ActionType.SUBMIT_APPLICATION,
                m.Approval.status.in_([ApprovalStatus.PENDING, ApprovalStatus.APPROVED])))).first()
            if pending is None:
                a = await apps.request_approval(ctx, app.id, policy_revision_id=rev_id)
                asked.append(f"submit_application:{a.id}")
        await notify(ctx, "approval_requested", f"Ready for your review: {title}"[:200],
                     "Documents are prepared. Nothing is sent or submitted until you approve it.",
                     link=f"/applications/{app.id}", dedupe_key=f"policy-review:{app.id}")
        return "done", {"approvals": asked, "note": None if asked else "ready for manual review"}
    if action == "send_email":
        if defn.approvals.email != "policy":
            return "waiting_for_approval", None  # sent by the candidate's approval, never by the run
        if app.submission_mode == SubmissionMode.MANUAL:
            return "skipped", "you set this application to manual submission"
        if msg is None:
            return "skipped", "no draft to send"
        if msg.status not in _UNSENT:
            # sent, being sent, or of uncertain outcome: the mail module reconciles it; a policy never re-sends
            return "done", f"the application e-mail is {msg.status}"
        out = await mail.send(ctx, msg.id)
        return "done", {"state": out.get("state"), "message_id": str(msg.id)}
    if action == "submit_application":
        if defn.approvals.submission != "policy":
            return "waiting_for_approval", None
        if app.connector_key in (None, "manual"):
            return "skipped", "this employer has no authorised submission connector: submit on their site"
        if app.submission_mode == SubmissionMode.MANUAL:
            return "skipped", "you set this application to manual submission"
        if app.submission_mode != SubmissionMode.POLICY:
            # the enabled, acknowledged revision is the candidate's grant; the switch is recorded on the application
            app.submission_mode = SubmissionMode.POLICY
            await audit(ctx, "application.policy_mode", "application", app.id, {"policy_revision_id": str(rev_id)})
            await ctx.db.flush()
        out = await apps.submit_application(ctx, app.id)
        return "done", {"state": out.get("state")}
    return "skipped", "unknown action"


async def _note_failure(ctx: Ctx, key: str, limit: int, error: str) -> int:
    """Count a failed attempt in the ledger (own transaction). After ``limit`` retries the action is parked."""
    _, ledger = await once(ctx, key, "policy_action")
    attempts = int((ledger.result or {}).get("attempts", 0)) + 1
    ledger.state = "failed" if attempts > limit else "started"
    ledger.result = {**(ledger.result or {}), "attempts": attempts, "last_error": error[:200]}
    await ctx.db.commit()
    return attempts


async def _process_job(ctx: Ctx, run_id: uuid.UUID, pol_id: uuid.UUID, rev_id: uuid.UUID, rev_no: int, defn: PolicyDefinition,
                       view: JobView, now: datetime, dry: bool) -> dict[str, Any]:
    fired, why = evaluate(defn, view, now)
    step: dict[str, Any] = {"job_id": view.job_id, "title": view.title, "employer": view.employer, "score": view.score,
                            "branches": [b.name for b in fired], "actions": []}
    if not fired:
        step["skipped"] = "; ".join(why) or "no longer matches"
        return step
    types = [a.type for b in fired for a in b.actions]
    # the run's own correlation id tags every model call it causes, so the per-run budget can be enforced
    pctx = replace(ctx.as_actor("policy", str(pol_id)), correlation_id=_run_correlation(run_id))
    job_id = uuid.UUID(view.job_id)
    for action in types:
        external = action in EXTERNAL_ACTIONS
        if dry:
            needs = external and ((action == "send_email" and defn.approvals.email == "always")
                                  or (action == "submit_application" and defn.approvals.submission == "always"))
            step["actions"].append({"action": action, "outcome": "would_wait_for_approval" if needs else "would_do",
                                    "external": external})
            continue
        halted = await _halt_reason(ctx, run_id, defn)
        if halted:
            step["halt"] = halted
            break
        key = f"policy:{pol_id}:{view.job_id}:{action}"
        try:
            mine, ledger = await once(ctx, key, "policy_action")
            if not mine and ledger.state in ("done", "failed"):
                step["actions"].append({"action": action, "external": external,
                                        "outcome": "already_done" if ledger.state == "done" else "gave_up"})
                await ctx.db.commit()
                if ledger.state == "failed":
                    break  # later actions for this job depend on it
                continue
            outcome, detail = await _act(pctx, action, types, defn, rev_id, job_id, view.title)
            # sending and submitting commit inside themselves, so claim the ledger row again before closing it
            _, ledger = await once(ctx, key, "policy_action")
            if outcome == "done":
                ledger.state = "done"
            ledger.result = {**(ledger.result or {}), "outcome": outcome, "revision_no": rev_no, "run_id": str(run_id)}
            await ctx.db.commit()
            step["actions"].append({"action": action, "outcome": outcome, "detail": detail, "external": external})
        except PolicyBlocked as e:
            await ctx.db.rollback()
            step["actions"].append({"action": action, "outcome": "blocked", "reason": e.code, "detail": str(e), "external": external})
            if e.code == "emergency_stop":
                step["halt"] = "emergency stop"
                break
            if e.code in ("package_not_ready", "message_not_ready"):
                break  # later actions for this job depend on it; the candidate is told what needs review
        except Exception as e:  # noqa: BLE001 - one job's failure must not stop the run or leak a stack trace into it
            await ctx.db.rollback()
            attempts = await _note_failure(ctx, key, defn.limits.max_retries, type(e).__name__)
            log.warning("policy.action_failed", policy_id=str(pol_id), job_id=view.job_id, action=action,
                        error=type(e).__name__, detail=str(e)[:300], attempts=attempts)
            gave_up = attempts > defn.limits.max_retries
            if gave_up:
                await notify(ctx, "policy_action_failed", f"A policy could not finish: {view.title}"[:200],
                             f"'{action}' failed {attempts} times and will not be retried automatically.",
                             link=f"/jobs/{view.job_id}", dedupe_key=f"policy-failed:{key}")
                await ctx.db.commit()
            step["actions"].append({"action": action, "outcome": "gave_up" if gave_up else "failed", "reason": type(e).__name__,
                                    "attempts": attempts, "external": external})
            break
    return step


# ---- entry points -------------------------------------------------------------------------------


async def _active(ctx: Ctx, pol: m.Policy) -> m.PolicyRevision:
    rev = await _revision(ctx, pol.active_revision_id if pol.enabled else pol.current_revision_id)
    if rev is None:
        raise Conflict("this policy has no revision")
    return rev


async def run_now(ctx: Ctx, policy_id: uuid.UUID, *, dry_run: bool = False, now: datetime | None = None) -> dict[str, Any]:
    """Run a policy once, now. A dry run records what would happen and changes nothing. A real manual run
    needs the policy to be enabled, so it can only do what the candidate has already switched on."""
    ctx.require(Role.MEMBER)
    pol = await owned(ctx, m.Policy, policy_id, lock=True, what="policy")
    if not dry_run and not pol.enabled:
        raise PolicyBlocked("enable the policy before running it (a dry run works without)", status=409, code="policy_disabled")
    if not dry_run and (await tenant_flags(ctx.db, ctx.tenant_id)).emergency_stop:
        raise PolicyBlocked("the emergency stop is active: no policy runs", status=409, code="emergency_stop")
    rev = await _active(ctx, pol)
    now = now or utcnow()
    run_id = await _start(ctx, pol, rev, trigger="manual", key=uuid.uuid4().hex, now=now, dry_run=dry_run)
    assert run_id is not None  # the key is random
    return await execute_run(ctx, run_id, now=now)


async def recover_interrupted(ctx: Ctx, now: datetime | None = None) -> list[dict[str, Any]]:
    """Resume this user's runs whose worker disappeared (no step written within the lease)."""
    now = now or utcnow()
    rows = (await ctx.db.execute(select(m.WorkflowRun.id, m.WorkflowRun.result).where(
        m.WorkflowRun.tenant_id == ctx.tenant_id, m.WorkflowRun.user_id == ctx.user_id, m.WorkflowRun.kind == RUN_KIND,
        m.WorkflowRun.status == "running"))).all()
    out = []
    for run_id, result in rows:
        lease = (result or {}).get("lease_until")
        if lease and datetime.fromisoformat(lease) > now:
            continue  # another worker is on it
        out.append(await execute_run(ctx, run_id, now=now, resumed=True))
    return out


async def run_due(ctx: Ctx, now: datetime | None = None) -> dict[str, int]:
    """Scheduler tick for one user: resume interrupted runs, then start every enabled scheduled policy
    whose time has come. A missed window produces one catch-up run, not one per missed fire."""
    now = now or utcnow()
    out = {"started": 0, "resumed": 0, "skipped": 0}
    if (await tenant_flags(ctx.db, ctx.tenant_id)).emergency_stop:
        out["skipped"] = 1
        return out
    out["resumed"] = len(await recover_interrupted(ctx, now))
    due = (await ctx.db.execute(scoped(ctx, m.Policy).where(
        m.Policy.enabled.is_(True), m.Policy.active_revision_id.is_not(None), m.Policy.next_run_at.is_not(None),
        m.Policy.next_run_at <= now).order_by(m.Policy.next_run_at).with_for_update(skip_locked=True))).scalars().all()
    started: list[uuid.UUID] = []
    for pol in due:
        rev = await _revision(ctx, pol.active_revision_id)
        if rev is None:
            continue
        defn = PolicyDefinition(**rev.definition)
        fire = pol.next_run_at
        pol.next_run_at = _first_fire(defn, now)
        run_id = await _start(ctx, pol, rev, trigger="schedule", key=fire.strftime("%Y%m%dT%H%M%SZ"), now=now, scheduled_for=fire)
        if run_id is not None:
            started.append(run_id)
    for run_id in started:
        await execute_run(ctx, run_id, now=now)
    out["started"] = len(started)
    return out


async def on_job_imported(ctx: Ctx, job_id: uuid.UUID) -> dict[str, int]:
    """Event consumer: policies triggered by a new job evaluate just that job."""
    if (await tenant_flags(ctx.db, ctx.tenant_id)).emergency_stop:
        return {"runs": 0}
    rows = (await ctx.db.execute(scoped(ctx, m.Policy).where(
        m.Policy.enabled.is_(True), m.Policy.active_revision_id.is_not(None)))).scalars().all()
    started: list[uuid.UUID] = []
    now = utcnow()
    for pol in rows:
        rev = await _revision(ctx, pol.active_revision_id)
        if rev is None or PolicyDefinition(**rev.definition).trigger.type != "job_imported":
            continue
        run_id = await _start(ctx, pol, rev, trigger="job", key=str(job_id), now=now, only_job=job_id)
        if run_id is not None:
            started.append(run_id)
    for run_id in started:
        await execute_run(ctx, run_id, now=now)
    return {"runs": len(started)}


async def cancel_all_running(ctx: Ctx, reason: str) -> dict[str, int]:
    """Emergency stop: every running policy run in the tenant is cancelled. A worker in the middle of a
    run sees the status (and the stop flag) before its next action and does nothing further."""
    n = (await ctx.db.execute(update(m.WorkflowRun).where(
        m.WorkflowRun.tenant_id == ctx.tenant_id, m.WorkflowRun.kind == RUN_KIND, m.WorkflowRun.status == "running")
        .values(status="cancelled", ended_at=utcnow(), error=reason[:200]))).rowcount or 0
    return {"cancelled": n}


async def cancel_for_application(ctx: Ctx, application_id: uuid.UUID, reason: str) -> int:
    """Eligibility changed (the job expired, closed or was archived): requests a policy made for this
    application are withdrawn so nothing can be dispatched on a stale approval."""
    res = await ctx.db.execute(update(m.Approval).where(
        m.Approval.tenant_id == ctx.tenant_id, m.Approval.application_id == application_id,
        m.Approval.status.in_([ApprovalStatus.PENDING, ApprovalStatus.APPROVED]), m.Approval.requested_by.like("policy:%"))
        .values(status=ApprovalStatus.INVALIDATED, invalidated_reason=reason[:200]))
    return res.rowcount or 0


async def status(ctx: Ctx) -> dict[str, Any]:
    from . import guard

    acct = await tenant_flags(ctx.db, ctx.tenant_id)
    running = (await ctx.db.execute(select(func.count()).select_from(m.WorkflowRun).where(
        m.WorkflowRun.tenant_id == ctx.tenant_id, m.WorkflowRun.user_id == ctx.user_id, m.WorkflowRun.kind == RUN_KIND,
        m.WorkflowRun.status == "running"))).scalar_one()
    nxt = (await ctx.db.execute(scoped(ctx, m.Policy).where(m.Policy.enabled.is_(True), m.Policy.next_run_at.is_not(None))
                                .order_by(m.Policy.next_run_at).limit(1))).scalar_one_or_none()
    return {"emergency_stop": {"active": bool(acct.emergency_stop), "reason": acct.emergency_stop_reason,
                               "at": acct.emergency_stop_at.isoformat() if acct.emergency_stop_at else None},
            "caps": await guard.caps_status(ctx), "running": int(running),
            "next_run": {"policy": nxt.name, "at": nxt.next_run_at.isoformat()} if nxt else None,
            "preparation_actions": sorted(PREPARE_ACTIONS), "external_actions": sorted(EXTERNAL_ACTIONS)}
