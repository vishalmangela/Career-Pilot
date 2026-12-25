"""Dashboard, career analytics, salary observations, skill demand and exports.

Every figure here is computed from the user's own stored records at the time of the request. Nothing is
seeded, smoothed or projected. Each rate carries its numerator, its denominator and a plain statement of
how it was computed; a rate with an empty denominator is ``null``, not zero, and samples under
``SMALL_SAMPLE`` are flagged so the screen can say "too few to read anything into".

Time saved is an *estimate* and is labelled as one: counts of work the product actually completed,
multiplied by a published, editable table of minutes a person typically spends on that task by hand.
Costs are provider-reported where the provider reports them and otherwise estimates from configured prices.
"""

from __future__ import annotations

import csv
import io
import statistics
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from cp_contracts import ROLE_RANK, ApprovalStatus, AppStatus, Role
from cp_contracts.taxonomy import normalize_title
from cp_docs.render import render_text_pdf
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from .. import models as m
from ..core import Ctx, audit, owned, scoped, tenant_flags, utcnow
from ..errors import Unprocessable
from . import guard

SMALL_SAMPLE = 10

# order of the pipeline; reaching a later stage implies the earlier ones
RANK = {s: i for i, s in enumerate([
    AppStatus.DISCOVERED, AppStatus.ANALYZED, AppStatus.SHORTLISTED, AppStatus.RESUME_GENERATED, AppStatus.REVIEW,
    AppStatus.APPROVED, AppStatus.SUBMITTING, AppStatus.UNCERTAIN, AppStatus.SUBMITTED, AppStatus.RESPONDED,
    AppStatus.SCREENING, AppStatus.SCHEDULED, AppStatus.INTERVIEWED, AppStatus.OFFER])}
OFF_PATH = (AppStatus.REJECTED, AppStatus.WITHDRAWN, AppStatus.CLOSED)
FUNNEL = [("tracked", "Applications tracked", AppStatus.DISCOVERED), ("shortlisted", "Shortlisted", AppStatus.SHORTLISTED),
          ("documents", "Documents prepared", AppStatus.RESUME_GENERATED), ("submitted", "Submitted", AppStatus.SUBMITTED),
          ("responded", "Employer responded", AppStatus.RESPONDED), ("screening", "Screening", AppStatus.SCREENING),
          ("interview_scheduled", "Interview scheduled", AppStatus.SCHEDULED),
          ("interviewed", "Interviewed", AppStatus.INTERVIEWED), ("offer", "Offer", AppStatus.OFFER)]

# Minutes a person typically spends doing the task by hand. These are assumptions, shown with every
# estimate and editable per request; they are not measurements of this user.
MANUAL_MINUTES: dict[str, tuple[str, float]] = {
    "jd_analysis": ("Reading a posting and checking it against your profile", 8.0),
    "resume_tailoring": ("Tailoring a resume to one role", 45.0),
    "cover_letter": ("Writing a cover letter", 25.0),
    "email_draft": ("Drafting an application or follow-up e-mail", 10.0),
    "inbox_classification": ("Reading and filing one recruiter e-mail", 2.0),
    "question_library": ("Preparing an interview question bank for one role", 90.0),
    "application_tracking": ("Logging a submission and its documents", 5.0),
}


# ============================================================================================ shared loading


class Period(BaseModel):
    since: date | None = None
    until: date | None = None

    def where(self, col: Any) -> list[Any]:
        out = []
        if self.since:
            out.append(col >= datetime.combine(self.since, time.min, tzinfo=UTC))
        if self.until:
            out.append(col < datetime.combine(self.until + timedelta(days=1), time.min, tzinfo=UTC))
        return out

    def view(self) -> dict[str, str | None]:
        return {"since": self.since.isoformat() if self.since else None, "until": self.until.isoformat() if self.until else None}


class AppRow(BaseModel):
    """One application with what it reached, derived from its recorded status history."""

    id: str
    job_id: str
    title: str
    role: str
    employer: str
    source: str
    location: str
    status: str
    created_at: datetime
    reached: int  # highest pipeline rank ever recorded
    reached_at: dict[str, datetime] = Field(default_factory=dict)  # status -> first time it was recorded
    rejected: bool = False
    rejected_after_submission: bool = False
    withdrawn: bool = False
    score: float | None = None
    resume_variant: str | None = None
    resume_length: str | None = None
    submission_mode: str = "approval"
    priority: str = "normal"

    def at_least(self, status: str) -> bool:
        return self.reached >= RANK[status]

    @property
    def responded(self) -> bool:
        """The employer answered in some way: any stage past submission, or a rejection after submitting."""
        return self.at_least(AppStatus.RESPONDED) or self.rejected_after_submission


def _place(job: m.Job) -> str:
    if job.work_mode == "remote":
        return "Remote"
    cities = list(job.locations or [])
    return str(cities[0]).title() if cities else (job.location or "Unspecified")[:60]


async def load_applications(ctx: Ctx, period: Period | None = None) -> list[AppRow]:
    period = period or Period()
    rows = (await ctx.db.execute(
        select(m.Application, m.Job, m.Match, m.Resume)
        .join(m.Job, m.Job.id == m.Application.job_id)
        .outerjoin(m.Match, (m.Match.job_id == m.Job.id) & m.Match.is_current.is_(True) & (m.Match.user_id == ctx.user_id))
        .outerjoin(m.Resume, m.Resume.id == m.Application.resume_id)
        .where(m.Application.tenant_id == ctx.tenant_id, m.Application.user_id == ctx.user_id, *period.where(m.Application.created_at))
        .order_by(m.Application.created_at))).all()
    ids = [a.id for a, *_ in rows]
    history: dict[Any, list[tuple[str | None, str | None, datetime]]] = defaultdict(list)
    if ids:
        for ev in (await ctx.db.execute(select(m.ApplicationEvent).where(
                m.ApplicationEvent.tenant_id == ctx.tenant_id, m.ApplicationEvent.application_id.in_(ids),
                m.ApplicationEvent.to_status.is_not(None)).order_by(m.ApplicationEvent.created_at))).scalars():
            history[ev.application_id].append((ev.from_status, ev.to_status, ev.created_at))
    out = []
    for app, job, match, resume in rows:
        reached, first, rejected, after, withdrawn = RANK.get(app.status, 0), {}, False, False, False
        for frm, to, at in history[app.id]:
            first.setdefault(to, at)
            if to in RANK:
                reached = max(reached, RANK[to])
            if to == AppStatus.REJECTED:
                rejected = True
                after = after or (frm in RANK and RANK[frm] >= RANK[AppStatus.SUBMITTED])
            if to == AppStatus.WITHDRAWN:
                withdrawn = True
        if app.status == AppStatus.REJECTED:
            rejected = True
        out.append(AppRow(
            id=str(app.id), job_id=str(job.id), title=job.title, role=role_label(job.title),
            employer=job.employer_name or "Unknown", source=job.source_key, location=_place(job), status=app.status,
            created_at=app.created_at, reached=reached, reached_at=first, rejected=rejected,
            rejected_after_submission=after or (rejected and reached >= RANK[AppStatus.SUBMITTED]), withdrawn=withdrawn,
            score=match.score if match else None, resume_variant=resume.variant_key if resume else None,
            resume_length=resume.length if resume else None, submission_mode=app.submission_mode, priority=app.priority))
    return out


def rate(numerator: int, denominator: int, method: str) -> dict[str, Any]:
    """A proportion with everything needed to judge it."""
    return {"value": round(numerator / denominator, 4) if denominator else None, "numerator": numerator,
            "denominator": denominator, "sample_size": denominator, "small_sample": denominator < SMALL_SAMPLE,
            "method": method}


def _rates(apps: list[AppRow]) -> dict[str, Any]:
    sub = [a for a in apps if a.at_least(AppStatus.SUBMITTED)]
    n = len(sub)
    interviewed = [a for a in apps if a.at_least(AppStatus.INTERVIEWED)]
    return {
        "application_rate": rate(n, len([a for a in apps if a.at_least(AppStatus.SHORTLISTED)]),
                                 "submitted applications / applications that were shortlisted"),
        "response_rate": rate(len([a for a in sub if a.responded]), n,
                              "submitted applications with any employer answer (a later stage, or a rejection after "
                              "submitting) / submitted applications"),
        "interview_rate": rate(len([a for a in sub if a.at_least(AppStatus.SCHEDULED)]), n,
                               "submitted applications that reached a scheduled interview / submitted applications"),
        "offer_rate": rate(len([a for a in sub if a.at_least(AppStatus.OFFER)]), n,
                           "submitted applications that reached an offer / submitted applications"),
        "offer_per_interview": rate(len([a for a in interviewed if a.at_least(AppStatus.OFFER)]), len(interviewed),
                                    "applications with an offer / applications that were interviewed"),
        "rejection_rate": rate(len([a for a in sub if a.rejected_after_submission]), n,
                               "submitted applications later rejected / submitted applications"),
    }


# ============================================================================================ dashboard


async def dashboard(ctx: Ctx) -> dict[str, Any]:
    """What is happening now: agent activity, decisions with their evidence, pending approvals, risks and
    upcoming interviews. Every item links to the record it describes."""
    now = utcnow()
    apps = await load_applications(ctx)
    runs = (await ctx.db.execute(select(m.AgentRun).where(
        m.AgentRun.tenant_id == ctx.tenant_id, m.AgentRun.user_id == ctx.user_id)
        .order_by(m.AgentRun.created_at.desc()).limit(15))).scalars().all()
    pending = (await ctx.db.execute(scoped(ctx, m.Approval).where(m.Approval.status == ApprovalStatus.PENDING)
                                    .order_by(m.Approval.expires_at))).scalars().all()
    interviews = (await ctx.db.execute(
        select(m.Interview, m.Job.title, m.Job.employer_name).join(m.Application, m.Application.id == m.Interview.application_id)
        .join(m.Job, m.Job.id == m.Application.job_id)
        .where(m.Interview.tenant_id == ctx.tenant_id, m.Interview.user_id == ctx.user_id, m.Interview.scheduled_at >= now,
               m.Interview.status == "scheduled").order_by(m.Interview.scheduled_at).limit(10))).all()
    acct = await tenant_flags(ctx.db, ctx.tenant_id)
    jobs_active = (await ctx.db.execute(select(func.count()).select_from(m.Job).where(
        m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id, m.Job.status == "active"))).scalar_one()
    columns = Counter(a.status for a in apps)
    return {
        "as_of": now.isoformat(),
        "counts": {"active_jobs": int(jobs_active), "applications": len(apps),
                   "submitted": len([a for a in apps if a.at_least(AppStatus.SUBMITTED)]),
                   "pending_approvals": len(pending), "upcoming_interviews": len(interviews)},
        "kanban": [{"status": s.value, "count": columns.get(s.value, 0)} for s in AppStatus],
        "agent_activity": [{"id": str(r.id), "agent": r.agent_key, "status": r.status, "engine": r.engine,
                            "at": r.created_at.isoformat(), "latency_ms": r.latency_ms,
                            "application_id": str(r.application_id) if r.application_id else None} for r in runs],
        "decisions": [{"run_id": str(r.id), "agent": r.agent_key, "decision": r.decision, "evidence": list(r.evidence or [])[:5],
                       "at": r.created_at.isoformat(), "application_id": str(r.application_id) if r.application_id else None}
                      for r in runs if r.decision][:8],
        "pending_approvals": [{"id": str(a.id), "action": a.action_type, "target": a.target, "summary": a.summary,
                               "requested_by": a.requested_by, "expires_at": a.expires_at.isoformat(),
                               "application_id": str(a.application_id) if a.application_id else None} for a in pending[:20]],
        "upcoming_interviews": [{"id": str(i.id), "application_id": str(i.application_id), "role": title, "employer": employer,
                                 "round": i.round_name, "type": i.round_type, "at": i.scheduled_at.isoformat(),
                                 "platform": i.platform} for i, title, employer in interviews],
        "risks": await risks(ctx, now),
        "caps": await guard.caps_status(ctx),
        "emergency_stop": bool(acct.emergency_stop),
    }


async def risks(ctx: Ctx, now: datetime | None = None) -> list[dict[str, Any]]:
    """Things that need the candidate's attention, each counted from live records."""
    now = now or utcnow()
    out: list[dict[str, Any]] = []

    def add(key: str, severity: str, count: int, text: str, link: str) -> None:
        if count:
            out.append({"key": key, "severity": severity, "count": int(count), "text": text, "link": link})

    acct = await tenant_flags(ctx.db, ctx.tenant_id)
    add("emergency_stop", "critical", int(bool(acct.emergency_stop)), "The emergency stop is active: nothing is sent or submitted.",
        "/policies")

    async def count(model: Any, *where: Any) -> int:
        stmt = select(func.count()).select_from(model).where(model.tenant_id == ctx.tenant_id, *where)
        if hasattr(model, "user_id"):
            stmt = stmt.where(model.user_id == ctx.user_id)
        return int((await ctx.db.execute(stmt)).scalar_one())

    add("uncertain_submissions", "high", await count(m.Application, m.Application.status.in_([AppStatus.UNCERTAIN, AppStatus.SUBMITTING])),
        "Submissions whose outcome is not confirmed. They are being reconciled and will not be re-sent blindly.", "/applications")
    add("uncertain_emails", "high", await count(m.EmailMessage, m.EmailMessage.direction == "out",
                                                m.EmailMessage.status.in_(["uncertain", "sending"])),
        "E-mails whose delivery is not confirmed.", "/inbox")
    add("approvals_expiring", "medium", await count(m.Approval, m.Approval.status == ApprovalStatus.PENDING,
                                                    m.Approval.expires_at <= now + timedelta(hours=24)),
        "Approval requests that expire within a day.", "/applications")
    add("fact_conflicts", "medium", await count(m.CareerFact, m.CareerFact.status == "conflicting"),
        "Profile facts that contradict each other and are kept out of documents until you resolve them.", "/profile")
    add("expired_credentials", "low", await count(m.CareerFact, m.CareerFact.status == "expired"),
        "Certifications recorded as expired.", "/profile")
    add("unverified_facts", "low", await count(m.CareerFact, m.CareerFact.status == "unverified"),
        "Imported facts waiting for your verification. Unverified facts are never used as personal claims.", "/profile")
    add("failing_sources", "low", await count(m.JobSource, m.JobSource.enabled.is_(True), m.JobSource.last_error.is_not(None)),
        "Job sources whose last synchronisation failed.", "/integrations")
    add("mail_disconnected", "medium", await count(m.MailAccount, m.MailAccount.status != "connected"),
        "Mailboxes that need to be reconnected.", "/integrations")
    return out


# ============================================================================================ funnel and trends


async def funnel(ctx: Ctx, period: Period) -> dict[str, Any]:
    apps = await load_applications(ctx, period)
    jobs_seen = (await ctx.db.execute(select(func.count()).select_from(m.Job).where(
        m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id, *period.where(m.Job.first_seen_at)))).scalar_one()
    stages = [{"key": "discovered", "label": "Jobs discovered", "count": int(jobs_seen)}]
    stages += [{"key": key, "label": label,
                "count": len([a for a in apps if (a.responded if key == "responded" else a.at_least(status))])}
               for key, label, status in FUNNEL]
    for prev, cur in zip(stages, stages[1:], strict=False):
        cur["of_previous"] = round(cur["count"] / prev["count"], 4) if prev["count"] else None
    return {
        "period": period.view(), "stages": stages,
        "outcomes": {"rejected": len([a for a in apps if a.rejected]),
                     "rejected_after_submission": len([a for a in apps if a.rejected_after_submission]),
                     "withdrawn": len([a for a in apps if a.withdrawn])},
        "rates": _rates(apps),
        "method": {
            "cohort": "Applications created in the period; jobs counted by the date they were first seen.",
            "stage": "An application counts for a stage when its recorded status history shows that stage or any later "
                     "one. Rejection and withdrawal do not remove it from the stages it had already reached. A rejection "
                     "received after submitting counts as an employer response.",
            "small_sample": f"Rates with a denominator under {SMALL_SAMPLE} are flagged: they describe too few applications "
                            "to generalise from.",
            "empty": "A rate with an empty denominator is shown as not available, never as 0%."},
    }


def _breakdown(apps: list[AppRow], key: str) -> list[dict[str, Any]]:
    groups: dict[str, list[AppRow]] = defaultdict(list)
    for a in apps:
        groups[getattr(a, key)].append(a)
    out = []
    for name, rows in groups.items():
        sub = [a for a in rows if a.at_least(AppStatus.SUBMITTED)]
        out.append({
            "name": name, "applications": len(rows), "submitted": len(sub),
            "responded": len([a for a in sub if a.responded]),
            "interviews": len([a for a in sub if a.at_least(AppStatus.SCHEDULED)]),
            "offers": len([a for a in sub if a.at_least(AppStatus.OFFER)]),
            "rejections": len([a for a in sub if a.rejected_after_submission]),
            "response_rate": rate(len([a for a in sub if a.responded]), len(sub), "responded / submitted, within this group"),
            "average_match_score": round(statistics.fmean(s), 1) if (s := [a.score for a in rows if a.score is not None]) else None,
        })
    return sorted(out, key=lambda r: (-r["applications"], r["name"]))


def _week(d: datetime) -> str:
    monday = (d - timedelta(days=d.weekday())).date()
    return monday.isoformat()


async def trends(ctx: Ctx, period: Period) -> dict[str, Any]:
    apps = await load_applications(ctx, period)
    jobs = (await ctx.db.execute(select(m.Job.source_key, m.Job.first_seen_at).where(
        m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id, *period.where(m.Job.first_seen_at)))).all()
    weeks: dict[str, Counter[str]] = defaultdict(Counter)
    for _src, seen in jobs:
        weeks[_week(seen)]["jobs_discovered"] += 1
    for a in apps:
        for status, name in ((AppStatus.SUBMITTED, "submitted"), (AppStatus.RESPONDED, "responded"),
                             (AppStatus.SCHEDULED, "interviews"), (AppStatus.OFFER, "offers"), (AppStatus.REJECTED, "rejections")):
            if status in a.reached_at:
                weeks[_week(a.reached_at[status])][name] += 1
    series = [{"week_starting": w, **{k: weeks[w].get(k, 0) for k in ("jobs_discovered", "submitted", "responded", "interviews",
                                                                        "offers", "rejections")}} for w in sorted(weeks)]
    by_source_jobs = Counter(src for src, _ in jobs)
    by_source = _breakdown(apps, "source")
    for row in by_source:
        row["jobs_discovered"] = by_source_jobs.get(row["name"], 0)
    return {"period": period.view(), "weekly": series, "by_source": by_source, "by_role": _breakdown(apps, "role"),
            "by_location": _breakdown(apps, "location"),
            "sample": {"applications": len(apps), "jobs": len(jobs)},
            "method": {"weekly": "Each event is counted in the week (Monday start, UTC) in which that status was first recorded.",
                       "role": "Roles are grouped by normalised job title.",
                       "location": "The first recognised city of the posting, or Remote.",
                       "rates": "Response rate per group = responded / submitted within the group; see sample_size."}}


async def resume_performance(ctx: Ctx, period: Period) -> dict[str, Any]:
    apps = [a for a in await load_applications(ctx, period) if a.resume_variant]
    groups: dict[tuple[str, str], list[AppRow]] = defaultdict(list)
    for a in apps:
        groups[(a.resume_variant or "", a.resume_length or "")].append(a)
    rows = []
    for (variant, length), items in groups.items():
        sub = [a for a in items if a.at_least(AppStatus.SUBMITTED)]
        rows.append({"variant": variant, "length": length, "applications": len(items), "submitted": len(sub),
                     "response_rate": rate(len([a for a in sub if a.responded]), len(sub), "responded / submitted with this variant"),
                     "interview_rate": rate(len([a for a in sub if a.at_least(AppStatus.SCHEDULED)]), len(sub),
                                            "reached a scheduled interview / submitted with this variant")})
    return {"period": period.view(), "variants": sorted(rows, key=lambda r: (-r["submitted"], r["variant"])),
            "method": "Applications are grouped by the resume variant and length attached when they were prepared. Differences "
                      "between variants are descriptive only: roles and employers differ between groups, so they are not "
                      "evidence that one variant causes more responses."}


# ============================================================================================ skills and salary


SKILL_CATEGORIES = ("mandatory_skill", "technical", "certification")


async def skill_demand(ctx: Ctx, *, limit: int = 40) -> dict[str, Any]:
    """How often each skill is asked for across the user's active postings, and where verified evidence is missing."""
    jobs = (await ctx.db.execute(select(m.Job.id, m.Job.current_revision_id).where(
        m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id, m.Job.status == "active",
        m.Job.current_revision_id.is_not(None)))).all()
    revs = {rev: job for job, rev in jobs}
    demand: dict[str, dict[str, Any]] = {}
    if revs:
        for r in (await ctx.db.execute(select(m.Requirement).where(
                m.Requirement.tenant_id == ctx.tenant_id, m.Requirement.jd_revision_id.in_(list(revs)),
                m.Requirement.category.in_(SKILL_CATEGORIES)))).scalars():
            d = demand.setdefault(r.key, {"skill": r.key, "category": r.category, "jobs": set(), "must": set(), "preferred": set()})
            d["jobs"].add(r.job_id)
            d["must" if r.importance == "must" else "preferred"].add(r.job_id)
    gaps: dict[str, set[Any]] = defaultdict(set)
    for job_id, comps in (await ctx.db.execute(select(m.Match.job_id, m.Match.components).where(
            m.Match.tenant_id == ctx.tenant_id, m.Match.user_id == ctx.user_id, m.Match.is_current.is_(True)))).all():
        for c in comps or []:
            for g in c.get("gaps") or []:
                for prefix, suffix in (("no verified evidence for ", ""), ("", " is held but expired")):
                    if g.startswith(prefix) and g.endswith(suffix) and (prefix or suffix):
                        gaps[g[len(prefix): len(g) - len(suffix) if suffix else None]].add(job_id)
    n = len(jobs)
    rows = []
    for d in demand.values():
        missing = len(gaps.get(d["skill"], set()) & d["jobs"])
        rows.append({"skill": d["skill"], "category": d["category"], "jobs": len(d["jobs"]), "required_in": len(d["must"]),
                     "preferred_in": len(d["preferred"]), "share_of_jobs": round(len(d["jobs"]) / n, 4) if n else None,
                     "jobs_without_verified_evidence": missing, "gap": missing > 0})
    rows.sort(key=lambda r: (-r["jobs"], r["skill"]))
    return {"sample_size": n, "small_sample": n < SMALL_SAMPLE, "skills": rows[:limit],
            "gaps": [r for r in rows if r["gap"]][:limit],
            "method": "Counted over your active postings with a parsed description (sample_size). A skill is a gap for a "
                      "posting when the scoring engine found no verified, current evidence for it in your profile. This "
                      "describes the postings you have imported, not the job market."}


class SalaryIn(BaseModel):
    role: str = Field(min_length=2, max_length=200)
    location: str | None = Field(default=None, max_length=120)
    employer: str | None = Field(default=None, max_length=200)
    currency: str = Field(min_length=3, max_length=8)
    period: str = Field(default="year", pattern="^(year|month|day|hour)$")
    low: float | None = Field(default=None, ge=0)
    median: float | None = Field(default=None, ge=0)
    high: float | None = Field(default=None, ge=0)
    source: str = Field(min_length=2, max_length=200)  # where the figure comes from: required
    source_url: str | None = Field(default=None, max_length=600)
    as_of: date  # the date the figure refers to: required
    notes: str = Field(default="", max_length=2000)

    @field_validator("source_url")
    @classmethod
    def _http(cls, v: str | None) -> str | None:
        if v and not v.lower().startswith(("http://", "https://")):
            raise ValueError("only http(s) links")
        return v


async def add_salary(ctx: Ctx, body: SalaryIn) -> dict[str, Any]:
    ctx.require(Role.MEMBER)
    if body.low is None and body.median is None and body.high is None:
        raise Unprocessable("give at least one of low, median or high")
    if body.as_of > utcnow().date():
        raise Unprocessable("as_of cannot be in the future")
    row = m.SalaryDatum(tenant_id=ctx.tenant_id, user_id=ctx.user_id, **body.model_dump())
    row.currency = body.currency.upper()
    ctx.db.add(row)
    await ctx.db.flush()
    await audit(ctx, "salary.added", "salary_datum", row.id, {"role": body.role, "source": body.source})
    return _salary_view(row)


async def delete_salary(ctx: Ctx, datum_id: Any) -> None:
    ctx.require(Role.MEMBER)
    row = await owned(ctx, m.SalaryDatum, datum_id, lock=True, what="salary entry")
    await ctx.db.delete(row)


_ACRONYMS = {"vp", "avp", "svp", "evp", "cio", "cto", "ciso", "coo", "ceo", "it", "ai", "ml", "sre", "aiops", "finops", "devops"}
_CASED = {"aiops": "AIOps", "finops": "FinOps", "devops": "DevOps"}


def role_label(title: str) -> str:
    """Display name of a role, the same for a posting title and a hand-entered one ("vp cloud" -> "VP Cloud")."""
    words = (normalize_title(title) or title or "").split()
    return " ".join(_CASED.get(w.lower()) or (w.upper() if w.lower() in _ACRONYMS else w.capitalize()) for w in words) or "Unspecified"


def _salary_view(r: m.SalaryDatum) -> dict[str, Any]:
    def f(v: Any) -> float | None:
        return float(v) if v is not None else None

    return {"id": str(r.id), "role": r.role, "location": r.location, "employer": r.employer, "currency": r.currency,
            "period": r.period, "low": f(r.low), "median": f(r.median), "high": f(r.high), "source": r.source,
            "source_url": r.source_url, "as_of": r.as_of.isoformat(), "notes": r.notes, "kind": "entered"}


async def salary(ctx: Ctx) -> dict[str, Any]:
    """Salary observations with their source, currency and date: figures the candidate recorded, and ranges
    stated in imported postings. Nothing is estimated and currencies are never converted or mixed."""
    entered = [_salary_view(r) for r in (await ctx.db.execute(scoped(ctx, m.SalaryDatum).order_by(m.SalaryDatum.as_of.desc()))).scalars()]
    stated = []
    for j in (await ctx.db.execute(scoped(ctx, m.Job).where(m.Job.salary_currency.is_not(None), m.Job.status.in_(["active", "expired"]))
                                   .order_by(m.Job.first_seen_at.desc()).limit(500))).scalars():
        if j.salary_min is None and j.salary_max is None:
            continue
        stated.append({"id": str(j.id), "role": role_label(j.title), "title": j.title, "location": _place(j),
                       "employer": j.employer_name, "currency": j.salary_currency, "period": j.salary_period or "year",
                       "low": float(j.salary_min) if j.salary_min is not None else None, "median": None,
                       "high": float(j.salary_max) if j.salary_max is not None else None,
                       "source": f"stated in the posting ({j.source_key})", "source_url": j.canonical_url,
                       "as_of": (j.posted_at or j.first_seen_at).date().isoformat(), "kind": "posting"})
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for o in stated + entered:
        groups[(role_label(o["role"]), o["currency"], o["period"])].append(o)
    summary = []
    for (role, currency, period), obs in groups.items():
        lows = [o["low"] for o in obs if o["low"] is not None]
        highs = [o["high"] for o in obs if o["high"] is not None]
        dates = sorted(o["as_of"] for o in obs)
        summary.append({"role": role, "currency": currency, "period": period, "observations": len(obs),
                        "small_sample": len(obs) < SMALL_SAMPLE,
                        "lowest_stated": min(lows) if lows else None, "highest_stated": max(highs) if highs else None,
                        "median_of_lows": statistics.median(lows) if lows else None,
                        "median_of_highs": statistics.median(highs) if highs else None,
                        "from": dates[0], "to": dates[-1], "sources": sorted({o["source"] for o in obs})})
    summary.sort(key=lambda r: (-r["observations"], r["role"]))
    return {"observations": stated + entered, "summary": summary,
            "method": "Each row is one observation with its own source, currency and date. Summaries group by role, currency "
                      "and pay period and report the range and medians of the stated bounds over those observations only. "
                      "Nothing is converted between currencies, annualised or extrapolated."}


# ============================================================================================ costs and time saved


async def costs(ctx: Ctx, period: Period) -> dict[str, Any]:
    """Model usage for this user's work. Tenant admins see the whole tenant."""
    where = [m.Usage.tenant_id == ctx.tenant_id, *period.where(m.Usage.created_at)]
    scope = "tenant"
    if ROLE_RANK[Role(ctx.role)] < ROLE_RANK[Role.ADMIN]:
        where.append(m.Usage.user_id == ctx.user_id)
        scope = "user"
    rows = (await ctx.db.execute(select(m.Usage).where(*where).order_by(m.Usage.created_at))).scalars().all()

    def agg(key: Any) -> list[dict[str, Any]]:
        groups: dict[Any, dict[str, Any]] = {}
        for u in rows:
            k = key(u)
            g = groups.setdefault(k, {"calls": 0, "failed": 0, "tokens_in": 0, "tokens_out": 0, "cost": 0.0, "estimated_cost": 0.0,
                                      "currency": u.currency})
            g["calls"] += 1
            g["failed"] += int(u.status != "ok")
            g["tokens_in"] += u.tokens_in
            g["tokens_out"] += u.tokens_out
            g["cost"] += float(u.cost or 0)
            g["estimated_cost"] += float(u.cost or 0) if u.cost_estimated else 0.0
        out = []
        for k, g in groups.items():
            name = k if isinstance(k, tuple) else (k,)
            out.append({"key": " / ".join(str(x) for x in name if x), **g, "cost": round(g["cost"], 6),
                        "estimated_cost": round(g["estimated_cost"], 6)})
        return sorted(out, key=lambda r: (-r["cost"], r["key"]))

    total = {c: round(sum(float(u.cost or 0) for u in rows if u.currency == c), 6) for c in sorted({u.currency for u in rows})}
    return {"period": period.view(), "scope": scope, "calls": len(rows), "total_by_currency": total,
            "all_estimated": all(u.cost_estimated for u in rows) if rows else None,
            "by_provider": agg(lambda u: (u.provider_name, u.currency)), "by_model": agg(lambda u: (u.provider_name, u.model, u.currency)),
            "by_agent": agg(lambda u: (u.agent_key or "direct", u.currency)),
            "by_day": agg(lambda u: (u.created_at.date().isoformat(), u.currency)),
            "method": "Sum of recorded model calls. A cost is marked estimated when it was computed from the token counts and the "
                      "prices configured for the provider rather than reported by the provider. Deterministic engines make no "
                      "model calls and cost nothing here. Currencies are totalled separately."}


class AssumptionsIn(BaseModel):
    minutes: dict[str, float] = Field(default_factory=dict)

    @field_validator("minutes")
    @classmethod
    def _known(cls, v: dict[str, float]) -> dict[str, float]:
        for k, n in v.items():
            if k not in MANUAL_MINUTES:
                raise ValueError(f"unknown task '{k}'; tasks: {', '.join(MANUAL_MINUTES)}")
            if not 0 <= n <= 600:
                raise ValueError("minutes must be between 0 and 600")
        return v


async def _assumptions(ctx: Ctx) -> dict[str, float]:
    pref = (await ctx.db.execute(scoped(ctx, m.Preference))).scalar_one_or_none()
    saved = (pref.data or {}).get("time_saved_minutes") if pref else None
    return {k: float(v) for k, v in (saved or {}).items() if k in MANUAL_MINUTES}


async def set_assumptions(ctx: Ctx, body: AssumptionsIn) -> dict[str, Any]:
    ctx.require(Role.MEMBER)
    pref = (await ctx.db.execute(scoped(ctx, m.Preference).with_for_update())).scalar_one_or_none()
    if pref is None:
        pref = m.Preference(tenant_id=ctx.tenant_id, user_id=ctx.user_id, data={})
        ctx.db.add(pref)
    pref.data = {**(pref.data or {}), "time_saved_minutes": dict(body.minutes)}
    await ctx.db.flush()
    return await time_saved(ctx, Period())


async def time_saved(ctx: Ctx, period: Period) -> dict[str, Any]:
    """Estimated time saved: actual completed work x assumed manual minutes. An estimate, labelled as one."""
    minutes = await _assumptions(ctx)
    table = {k: (label, float(minutes.get(k, default))) for k, (label, default) in MANUAL_MINUTES.items()}

    async def count(model: Any, col: Any, *where: Any) -> int:
        stmt = select(func.count()).select_from(model).where(model.tenant_id == ctx.tenant_id, *where, *period.where(col))
        return int((await ctx.db.execute(stmt)).scalar_one())

    mine_jobs = (m.Job.user_id == ctx.user_id,)
    counts = {
        "jd_analysis": await count(m.JDRevision, m.JDRevision.created_at, m.JDRevision.job_id.in_(
            select(m.Job.id).where(m.Job.tenant_id == ctx.tenant_id, *mine_jobs))),
        "resume_tailoring": await count(m.ResumeRevision, m.ResumeRevision.created_at, m.ResumeRevision.resume_id.in_(
            select(m.Resume.id).where(m.Resume.tenant_id == ctx.tenant_id, m.Resume.user_id == ctx.user_id, m.Resume.kind == "tailored"))),
        "cover_letter": await count(m.CoverLetterRevision, m.CoverLetterRevision.created_at, m.CoverLetterRevision.cover_letter_id.in_(
            select(m.CoverLetter.id).where(m.CoverLetter.tenant_id == ctx.tenant_id, m.CoverLetter.user_id == ctx.user_id))),
        "email_draft": await count(m.EmailMessage, m.EmailMessage.created_at, m.EmailMessage.user_id == ctx.user_id,
                                   m.EmailMessage.direction == "out"),
        "inbox_classification": await count(m.EmailMessage, m.EmailMessage.created_at, m.EmailMessage.user_id == ctx.user_id,
                                            m.EmailMessage.direction == "in", m.EmailMessage.classification.is_not(None)),
        "question_library": await count(m.Workspace, m.Workspace.created_at, m.Workspace.user_id == ctx.user_id,
                                        m.Workspace.application_id.in_(select(m.Question.application_id).where(
                                            m.Question.tenant_id == ctx.tenant_id, m.Question.user_id == ctx.user_id))),
        "application_tracking": await count(m.SubmissionReceipt, m.SubmissionReceipt.created_at, m.SubmissionReceipt.application_id.in_(
            select(m.Application.id).where(m.Application.tenant_id == ctx.tenant_id, m.Application.user_id == ctx.user_id))),
    }
    items = [{"task": k, "label": table[k][0], "completed": counts[k], "assumed_manual_minutes_each": table[k][1],
              "default_minutes_each": MANUAL_MINUTES[k][1], "customised": k in minutes,
              "estimated_minutes": round(counts[k] * table[k][1], 1)} for k in MANUAL_MINUTES]
    total = round(sum(i["estimated_minutes"] for i in items), 1)
    return {"period": period.view(), "estimate": True, "estimated_minutes": total, "estimated_hours": round(total / 60, 1),
            "items": items, "sample": {"completed_items": sum(counts.values())},
            "method": "Estimate. Each completed item is counted from stored records and multiplied by an assumed number of "
                      "minutes a person would spend doing the same task by hand. The assumptions are listed per task and can "
                      "be changed; they are not measurements of your own speed, and review time you spend in the product is "
                      "not subtracted."}


async def overview(ctx: Ctx, period: Period) -> dict[str, Any]:
    return {"funnel": await funnel(ctx, period), "trends": await trends(ctx, period),
            "resume_performance": await resume_performance(ctx, period), "skill_demand": await skill_demand(ctx),
            "costs": await costs(ctx, period), "time_saved": await time_saved(ctx, period)}


# ============================================================================================ exports

REPORTS = ("applications", "jobs", "funnel", "sources", "skills", "salary", "costs", "time_saved")
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: Any) -> Any:
    """Spreadsheet-safe value: text that a spreadsheet would run as a formula is neutralised."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    s = str(value)
    return "'" + s if s.startswith(_FORMULA) else s


def _pct(r: dict[str, Any]) -> str:
    return "n/a" if r["value"] is None else f"{r['value'] * 100:.1f}%"


async def report_table(ctx: Ctx, report: str, period: Period) -> tuple[str, list[str], list[list[Any]], list[str]]:
    """(title, header, rows, notes) for one report, from the same functions the screens use."""
    if report == "applications":
        apps = await load_applications(ctx, period)
        head = ["Role", "Employer", "Location", "Source", "Status", "Match score", "Created", "Submitted", "First response",
                "Interview scheduled", "Offer", "Rejected", "Resume variant", "Submission mode", "Application ID"]

        def at(a: AppRow, s: str) -> str:
            return a.reached_at[s].date().isoformat() if s in a.reached_at else ""

        rows = [[a.title, a.employer, a.location, a.source, a.status, a.score if a.score is not None else "",
                 a.created_at.date().isoformat(), at(a, AppStatus.SUBMITTED), at(a, AppStatus.RESPONDED), at(a, AppStatus.SCHEDULED),
                 at(a, AppStatus.OFFER), at(a, AppStatus.REJECTED), a.resume_variant or "", a.submission_mode, a.id] for a in apps]
        return "Applications", head, rows, ["Match score is an internal relevance score, not a hiring probability."]
    if report == "jobs":
        q = (select(m.Job, m.Match).outerjoin(m.Match, (m.Match.job_id == m.Job.id) & m.Match.is_current.is_(True)
                                             & (m.Match.user_id == ctx.user_id))
             .where(m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id, *period.where(m.Job.first_seen_at))
             .order_by(m.Job.first_seen_at.desc()).limit(5000))
        head = ["Title", "Employer", "Location", "Work mode", "Source", "Status", "Score", "Band", "Eligibility", "Posted",
                "First seen", "Link"]
        rows = [[j.title, j.employer_name, j.location or "", j.work_mode or "", j.source_key, j.status,
                 mt.score if mt else "", mt.band if mt else "", mt.eligibility if mt else "",
                 j.posted_at.date().isoformat() if j.posted_at else "", j.first_seen_at.date().isoformat(), j.canonical_url or ""]
                for j, mt in (await ctx.db.execute(q)).all()]
        return "Jobs", head, rows, ["Score is an internal relevance score, not a hiring probability."]
    if report == "funnel":
        f = await funnel(ctx, period)
        head = ["Measure", "Value", "Numerator", "Denominator", "Method"]
        rows = [[s["label"], s["count"], "", "", "count"] for s in f["stages"]]
        rows += [[k.replace("_", " ").capitalize(), _pct(r), r["numerator"], r["denominator"], r["method"]] for k, r in f["rates"].items()]
        rows += [[k.replace("_", " ").capitalize(), v, "", "", "count"] for k, v in f["outcomes"].items()]
        return "Funnel", head, rows, list(f["method"].values())
    if report == "sources":
        t = await trends(ctx, period)
        head = ["Dimension", "Name", "Applications", "Submitted", "Responded", "Interviews", "Offers", "Rejections",
                "Response rate", "Sample size"]
        rows = [[dim, r["name"], r["applications"], r["submitted"], r["responded"], r["interviews"], r["offers"], r["rejections"],
                 _pct(r["response_rate"]), r["response_rate"]["sample_size"]]
                for dim, key in (("Source", "by_source"), ("Role", "by_role"), ("Location", "by_location")) for r in t[key]]
        return "Trends by source, role and location", head, rows, list(t["method"].values())
    if report == "skills":
        s = await skill_demand(ctx, limit=500)
        head = ["Skill", "Category", "Postings", "Required in", "Preferred in", "Share of postings", "Postings without verified evidence"]
        rows = [[r["skill"], r["category"], r["jobs"], r["required_in"], r["preferred_in"],
                 f"{r['share_of_jobs'] * 100:.0f}%" if r["share_of_jobs"] is not None else "n/a", r["jobs_without_verified_evidence"]]
                for r in s["skills"]]
        return "Skill demand", head, rows, [s["method"], f"Sample size: {s['sample_size']} postings."]
    if report == "salary":
        s = await salary(ctx)
        head = ["Role", "Employer", "Location", "Currency", "Period", "Low", "Median", "High", "Source", "As of", "Link"]
        rows = [[o["role"], o.get("employer") or "", o.get("location") or "", o["currency"], o["period"], o["low"] if o["low"] is not None else "",
                 o["median"] if o["median"] is not None else "", o["high"] if o["high"] is not None else "", o["source"], o["as_of"],
                 o.get("source_url") or ""] for o in s["observations"]]
        return "Salary observations", head, rows, [s["method"]]
    if report == "costs":
        c = await costs(ctx, period)
        head = ["Provider / model", "Calls", "Failed", "Tokens in", "Tokens out", "Cost", "Of which estimated", "Currency"]
        rows = [[r["key"], r["calls"], r["failed"], r["tokens_in"], r["tokens_out"], r["cost"], r["estimated_cost"], r["currency"]]
                for r in c["by_model"]]
        return "Model usage and cost", head, rows, [c["method"]]
    if report == "time_saved":
        t = await time_saved(ctx, period)
        head = ["Task", "Completed", "Assumed manual minutes each", "Estimated minutes"]
        rows = [[i["label"], i["completed"], i["assumed_manual_minutes_each"], i["estimated_minutes"]] for i in t["items"]]
        rows.append(["Total (estimate)", t["sample"]["completed_items"], "", t["estimated_minutes"]])
        return "Estimated time saved", head, rows, [t["method"]]
    raise Unprocessable(f"unknown report; choose one of: {', '.join(REPORTS)}")


async def export(ctx: Ctx, report: str, fmt: str, period: Period) -> tuple[bytes, str, str]:
    """(content, media type, filename). CSV, Excel or PDF of one report, built from actual records."""
    if fmt not in ("csv", "xlsx", "pdf"):
        raise Unprocessable("format must be csv, xlsx or pdf")
    title, head, rows, notes = await report_table(ctx, report, period)
    stamp = utcnow()
    span = " to ".join(x or "…" for x in (period.view()["since"], period.view()["until"])) if (period.since or period.until) else "all dates"
    meta = [f"Generated {stamp.strftime('%Y-%m-%d %H:%M UTC')} from your CareerPilot records ({span}). Rows: {len(rows)}.", *notes]
    name = f"careerpilot_{report}_{stamp.strftime('%Y%m%d')}.{fmt}"
    await audit(ctx, "report.exported", "report", None, {"report": report, "format": fmt, "rows": len(rows)})
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(head)
        w.writerows([[safe_cell(v) for v in r] for r in rows])
        return ("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv; charset=utf-8", name
    if fmt == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font

        wb = Workbook()
        ws = wb.active
        ws.title = title[:31]
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append([safe_cell(v) for v in r])
        for row in ws.iter_rows(min_row=2):
            for c in row:
                if isinstance(c.value, str):
                    c.data_type = "s"  # never a formula, whatever the text looks like
        ws.freeze_panes = "A2"
        for i, h in enumerate(head, start=1):
            width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows[:200]])
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(60, max(10, width + 2))
        info = wb.create_sheet("About this report")
        for line in meta:
            info.append([safe_cell(line)])
        info.column_dimensions["A"].width = 120
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", name
    lines = [*meta, "# " + " | ".join(head)]
    lines += [" | ".join("" if v is None else str(v) for v in r) for r in rows] or ["No records in this period."]
    return render_text_pdf(f"CareerPilot report: {title}", lines), "application/pdf", name
