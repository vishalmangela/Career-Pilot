"""Job import, JD revisions, deduplication, filtering and deterministic scoring."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from cp_agents.jd_analysis import ParsedJD, diff_jd, parse_jd
from cp_connectors.dedupe import (
    canonical_url,
    dedupe_key,
    fingerprint_hex,
    is_duplicate,
    is_stub,
    original_url,
)
from cp_connectors.importers import RawJob
from cp_contracts import AppStatus, Topic
from cp_contracts.taxonomy import (
    COUNTRY_OF_CITY,
    find_cities,
    normalize_employer,
    normalize_title,
    role_fit,
    title_matches_role,
)
from cp_policies import scoring
from cp_policies.automation import JobView
from cp_policies.scoring import JobFacts, score_job
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update

from .. import models as m
from ..core import Ctx, audit, emit, owned, scoped, utcnow
from ..errors import Unprocessable
from . import profile
from .runs import agent_run

PRE_SUBMISSION = {AppStatus.DISCOVERED, AppStatus.ANALYZED, AppStatus.SHORTLISTED, AppStatus.RESUME_GENERATED,
                  AppStatus.REVIEW, AppStatus.APPROVED}


async def ensure_employer(ctx: Ctx, name: str | None) -> m.Employer | None:
    if not name or not name.strip():
        return None
    norm = normalize_employer(name)
    if not norm:
        return None
    row = (await ctx.db.execute(scoped(ctx, m.Employer).where(m.Employer.normalized_name == norm))).scalar_one_or_none()
    if row is None:
        prefs = await profile.get_prefs(ctx)
        excluded = norm in {normalize_employer(x) for x in prefs.excluded_employers}
        row = m.Employer(tenant_id=ctx.tenant_id, user_id=ctx.user_id, name=name.strip()[:200], normalized_name=norm,
                         excluded=excluded)
        ctx.db.add(row)
        await ctx.db.flush()
    return row


async def _current_text(ctx: Ctx, job: m.Job) -> tuple[m.JDRevision | None, str]:
    if job.current_revision_id is None:
        return None, ""
    rev = (await ctx.db.execute(select(m.JDRevision).where(m.JDRevision.id == job.current_revision_id,
                                                           m.JDRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    return rev, (rev.raw_text if rev else "")


async def _find_existing(ctx: Ctx, raw: RawJob, sid: str, cu: str | None, dkey: str, fp: str, text: str,
                         employer_norm: str) -> tuple[m.Job | None, str, dict[str, Any]]:
    """Resolve an incoming posting to a stored job. Returns (job, how, detail)."""
    job = (await ctx.db.execute(scoped(ctx, m.Job).where(m.Job.source_key == raw.source_key, m.Job.source_job_id == sid)
                                .with_for_update())).scalar_one_or_none()
    if job is not None:
        return job, "same_source_id", {}
    if cu:
        job = (await ctx.db.execute(scoped(ctx, m.Job).where(m.Job.canonical_url == cu).with_for_update())).scalars().first()
        if job is not None:
            return job, "same_url", {}
    job = (await ctx.db.execute(scoped(ctx, m.Job).where(
        m.Job.seen_sources.contains([{"source_key": raw.source_key, "source_job_id": sid}])).with_for_update())).scalars().first()
    if job is not None:
        return job, "known_cross_posting", {}
    cond = [m.Job.dedupe_key == dkey]
    if employer_norm:
        cond.append(func.lower(m.Job.employer_name) == (raw.employer or "").strip().lower())
    cands = (await ctx.db.execute(scoped(ctx, m.Job).where(or_(*cond), m.Job.status.in_(["active", "expired"]))
                                  .order_by(m.Job.first_seen_at).limit(200).with_for_update())).scalars().all()
    for cand in cands:
        same_key = cand.dedupe_key == dkey
        if not same_key and any(s.get("source_key") == raw.source_key for s in [{"source_key": cand.source_key}, *(cand.seen_sources or [])]):
            # The same board lists this as a separate posting. Shared boilerplate does not make two of an
            # employer's openings one job; only employer, title and city agreeing marks a re-post.
            continue
        _, cand_text = await _current_text(ctx, cand)
        dup, detail = is_duplicate(text_a=text, fp_a=fp, text_b=cand_text, fp_b=cand.fingerprint, same_key=same_key)
        if dup:
            return cand, "similar_text", detail
    return None, "new", {}


def _apply_parsed(job: m.Job, parsed: ParsedJD, raw: RawJob) -> None:
    f = parsed.facts
    job.title = (raw.title or parsed.title or job.title or "Untitled role")[:300]
    job.normalized_title = normalize_title(job.title)[:300]
    job.employer_name = (raw.employer or parsed.employer or job.employer_name or "")[:200]
    job.location = (raw.location or parsed.location_text or job.location)
    job.locations = f.locations
    job.work_mode = f.work_mode
    job.seniority = parsed.seniority
    job.employment_type = raw.employment_type if raw.employment_type in ("permanent", "contract") else f.employment_type
    job.industry = f.industries[0] if f.industries else None
    job.salary_min, job.salary_max = f.salary_min, f.salary_max
    job.salary_currency, job.salary_period = f.salary_currency, f.salary_period
    job.posted_at = raw.posted_at or parsed.posted_at or job.posted_at
    job.expires_at = raw.expires_at or job.expires_at


async def _write_revision(ctx: Ctx, job: m.Job, parsed: ParsedJD, text: str, prev: m.JDRevision | None) -> m.JDRevision:
    diff = {}
    if prev is not None:
        diff = diff_jd(ParsedJD(**prev.parsed), parsed)
    n = (await ctx.db.execute(select(func.coalesce(func.max(m.JDRevision.revision_no), 0)).where(
        m.JDRevision.job_id == job.id))).scalar_one()
    rev = m.JDRevision(tenant_id=ctx.tenant_id, job_id=job.id, revision_no=n + 1, raw_text=text,
                       text_hash=parsed.text_hash, parsed=parsed.model_dump(mode="json"),
                       injection_flags=parsed.injection_flags, diff_from_prev=diff)
    ctx.db.add(rev)
    await ctx.db.flush()
    for r in parsed.requirements:
        ctx.db.add(m.Requirement(tenant_id=ctx.tenant_id, job_id=job.id, jd_revision_id=rev.id, category=r.category,
                                 key=r.key[:80], text=r.text, importance=r.importance, value=r.value,
                                 source_excerpt=r.source_excerpt))
    job.current_revision_id = rev.id
    await ctx.db.flush()
    return rev


async def import_jobs(ctx: Ctx, items: list[RawJob], *, score: bool = True, now: datetime | None = None) -> dict[str, Any]:
    """Import postings from a permitted source. Idempotent: re-importing the same posting changes nothing,
    a changed description creates a new immutable JD revision with a diff."""
    if len(items) > 2000:
        raise Unprocessable("at most 2000 postings per import")
    now = now or utcnow()
    out: dict[str, Any] = {"created": 0, "updated": 0, "duplicates": 0, "revised": 0, "unchanged": 0, "items": []}
    async with agent_run(ctx, "job_discovery", input={"count": len(items),
                                                      "sources": sorted({i.source_key for i in items})}) as run:
        for idx, raw in enumerate(items):
            text = raw.full_text()
            if len(text.strip()) < 3:
                out["items"].append({"index": idx, "outcome": "skipped", "reason": "empty description"})
                continue
            parsed = parse_jd(text, now=now, title=raw.title, employer=raw.employer, location=raw.location,
                              posted_at=raw.posted_at)
            sid, cu = raw.identity(), canonical_url(raw.url)
            employer_name = raw.employer or parsed.employer or ""
            dkey = dedupe_key(employer_name, raw.title or parsed.title, raw.location or parsed.location_text)
            fp = fingerprint_hex(text)
            job, how, detail = await _find_existing(ctx, raw, sid, cu, dkey, fp, text, normalize_employer(employer_name))
            seen = {"source_key": raw.source_key, "source_job_id": sid, "url": cu, "original_url": original_url(raw.url),
                    "seen_at": now.isoformat()}
            if job is None:
                employer = await ensure_employer(ctx, employer_name)
                job = m.Job(tenant_id=ctx.tenant_id, user_id=ctx.user_id, employer_id=employer.id if employer else None,
                            source_key=raw.source_key, source_job_id=sid, canonical_url=cu, title="", normalized_title="",
                            fingerprint=fp, dedupe_key=dkey, seen_sources=[seen], first_seen_at=now, last_seen_at=now)
                _apply_parsed(job, parsed, raw)
                ctx.db.add(job)
                await ctx.db.flush()
                rev = await _write_revision(ctx, job, parsed, text, None)
                out["created"] += 1
                out["items"].append({"index": idx, "outcome": "created", "job_id": str(job.id)})
                await emit(ctx, Topic.JOB_IMPORTED, {"job_id": str(job.id), "jd_revision_id": str(rev.id)},
                           dedupe_key=f"job.imported:{job.id}")
                if score:
                    await score_job_for(ctx, job)
                continue
            job.last_seen_at = now
            if job.status == "expired" and (job.expires_at is None or job.expires_at > now):
                job.status = "active"
            prev, prev_text = await _current_text(ctx, job)
            if how in ("same_source_id",) and prev is not None and prev.text_hash != parsed.text_hash:
                # the same posting, edited by the employer
                known = (await ctx.db.execute(select(m.JDRevision).where(
                    m.JDRevision.job_id == job.id, m.JDRevision.text_hash == parsed.text_hash))).scalar_one_or_none()
                if known is not None:
                    job.current_revision_id = known.id
                    rev = known
                else:
                    _apply_parsed(job, parsed, raw)
                    job.fingerprint, job.dedupe_key = fp, dkey
                    rev = await _write_revision(ctx, job, parsed, text, prev)
                out["revised"] += 1
                out["items"].append({"index": idx, "outcome": "revised", "job_id": str(job.id), "revision": rev.revision_no})
                await emit(ctx, Topic.JD_CHANGED, {"job_id": str(job.id), "old_revision_id": str(prev.id),
                                                   "new_revision_id": str(rev.id)},
                           dedupe_key=f"jd.changed:{job.id}:{rev.id}")
                if score:
                    await score_job_for(ctx, job)
                continue
            if how == "same_source_id":
                out["unchanged"] += 1
                out["items"].append({"index": idx, "outcome": "unchanged", "job_id": str(job.id)})
                continue
            # an alert repeat or a cross-posting of a job we already hold
            known_keys = {(s.get("source_key"), s.get("source_job_id")) for s in job.seen_sources}
            if (raw.source_key, sid) not in known_keys:
                job.seen_sources = [*job.seen_sources, seen]
            if not job.canonical_url and cu:
                job.canonical_url = cu
            enriched = False
            if prev is not None and is_stub(prev_text) and not is_stub(text):
                # we only held the headline from an alert; this is the description itself. The job keeps its
                # identity and history, takes the fuller text as a new revision, and from now on follows the
                # source that carries the description (so later edits and the apply link come from there).
                _apply_parsed(job, parsed, raw)
                job.fingerprint, job.dedupe_key = fp, dkey
                job.source_key, job.source_job_id, job.canonical_url = raw.source_key, sid, cu or job.canonical_url
                rev = await _write_revision(ctx, job, parsed, text, prev)
                await emit(ctx, Topic.JD_CHANGED, {"job_id": str(job.id), "old_revision_id": str(prev.id),
                                                   "new_revision_id": str(rev.id)},
                           dedupe_key=f"jd.changed:{job.id}:{rev.id}")
                if score:
                    await score_job_for(ctx, job)
                enriched = True
            out["duplicates"] += 1
            out["items"].append({"index": idx, "outcome": "duplicate", "job_id": str(job.id), "matched_by": how,
                                 "enriched": enriched, **detail})
        await ctx.db.flush()
        run.output = {k: v for k, v in out.items() if k != "items"}
        run.decision = "imported through permitted sources; duplicates merged into the first-seen posting"
    await audit(ctx, "jobs.imported", "job", None, run.output)
    return out


# ----------------------------------------------------------------------------- scoring


async def score_job_for(ctx: Ctx, job: m.Job, *, cached_profile: tuple[Any, str, Any] | None = None) -> m.Match | None:
    """Deterministic relevance score for the job's current JD revision against verified facts."""
    rev, _ = await _current_text(ctx, job)
    if rev is None:
        return None
    cand, digest, prefs = cached_profile or await profile.candidate_profile(ctx)
    existing = (await ctx.db.execute(scoped(ctx, m.Match).where(
        m.Match.job_id == job.id, m.Match.jd_revision_id == rev.id, m.Match.profile_hash == digest))).scalar_one_or_none()
    prev_current = (await ctx.db.execute(scoped(ctx, m.Match).where(m.Match.job_id == job.id, m.Match.is_current.is_(True))
                                         .order_by(m.Match.created_at.desc()))).scalars().first()
    if existing is not None and existing.is_current:
        return existing
    facts = JobFacts(**(rev.parsed.get("facts") or {}))
    if not facts.employer:
        facts.employer = job.employer_name or None
    result = score_job(facts, cand, prefs.weights)
    await ctx.db.execute(update(m.Match).where(m.Match.job_id == job.id, m.Match.tenant_id == ctx.tenant_id,
                                               m.Match.user_id == ctx.user_id).values(is_current=False))
    if existing is not None:
        existing.is_current = True
        match = existing
    else:
        match = m.Match(
            tenant_id=ctx.tenant_id, user_id=ctx.user_id, job_id=job.id, jd_revision_id=rev.id, weights=result.weights,
            earned_points=result.earned_points, unknown_weight=result.unknown_weight, known_weight=result.known_weight,
            score=result.score, band=result.band, eligibility=result.eligibility,
            components=[c.model_dump(mode="json") for c in result.components],
            gates=[g.model_dump(mode="json") for g in result.gates], profile_hash=digest,
            engine_version=result.engine_version, is_current=True)
        ctx.db.add(match)
    await ctx.db.flush()
    if prev_current is not None and prev_current.eligibility != match.eligibility:
        await emit(ctx, Topic.ELIGIBILITY_CHANGED, {"job_id": str(job.id), "from": prev_current.eligibility,
                                                    "to": match.eligibility},
                   dedupe_key=f"elig:{job.id}:{match.id}")
    return match


async def rescore_all(ctx: Ctx) -> dict[str, int]:
    cached = await profile.candidate_profile(ctx)
    jobs = (await ctx.db.execute(scoped(ctx, m.Job).where(m.Job.status == "active"))).scalars().all()
    n = 0
    async with agent_run(ctx, "matching", input={"jobs": len(jobs)}) as run:
        for job in jobs:
            if await score_job_for(ctx, job, cached_profile=cached):
                n += 1
        run.output = {"scored": n}
        run.decision = "scores recomputed deterministically from verified facts"
    return {"scored": n}


async def current_match(ctx: Ctx, job_id: uuid.UUID) -> m.Match | None:
    return (await ctx.db.execute(scoped(ctx, m.Match).where(m.Match.job_id == job_id, m.Match.is_current.is_(True))
                                 .order_by(m.Match.created_at.desc()))).scalars().first()


# ----------------------------------------------------------------------------- expiry


async def expire_jobs(ctx: Ctx, now: datetime | None = None, stale_days: int = 45) -> dict[str, int]:
    """Mark postings past their expiry date (or unseen for a long time) as expired and signal the change."""
    now = now or utcnow()
    jobs = (await ctx.db.execute(scoped(ctx, m.Job).where(
        m.Job.status == "active",
        or_(m.Job.expires_at < now, m.Job.last_seen_at < now - timedelta(days=stale_days))).with_for_update())).scalars().all()
    for job in jobs:
        job.status = "expired"
        await emit(ctx, Topic.ELIGIBILITY_CHANGED, {"job_id": str(job.id), "from": "active", "to": "expired"},
                   dedupe_key=f"expired:{job.id}:{now.date()}")
    await ctx.db.flush()
    return {"expired": len(jobs)}


# ----------------------------------------------------------------------------- listing & filters


class JobFilter(BaseModel):
    q: str | None = None
    roles: list[str] = Field(default_factory=list)
    employer: str | None = None
    industry: str | None = None
    locations: list[str] = Field(default_factory=list)
    work_mode: str | None = None
    seniority: str | None = None
    max_required_years: float | None = None
    min_salary: float | None = None
    max_notice_days: int | None = None
    employment_type: str | None = None
    max_age_days: int | None = None
    skills: list[str] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    leadership: bool | None = None
    exclude_excluded_employers: bool = True
    exclude_applied: bool = False
    saved: bool | None = None
    status: str | None = "active"
    source: str | None = None
    min_score: float | None = None
    band: str | None = None
    eligibility: str | None = None
    sort: str = "score"
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


async def list_jobs(ctx: Ctx, f: JobFilter, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    stmt = (select(m.Job, m.Match, m.JDRevision, m.Application)
            .outerjoin(m.Match, (m.Match.job_id == m.Job.id) & m.Match.is_current.is_(True) & (m.Match.user_id == ctx.user_id))
            .outerjoin(m.JDRevision, m.JDRevision.id == m.Job.current_revision_id)
            .outerjoin(m.Application, (m.Application.job_id == m.Job.id) & (m.Application.user_id == ctx.user_id))
            .where(m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id))
    if f.status:
        stmt = stmt.where(m.Job.status == f.status)
    if f.source:
        stmt = stmt.where(m.Job.source_key == f.source)
    if f.work_mode:
        stmt = stmt.where(m.Job.work_mode == f.work_mode)
    if f.seniority:
        stmt = stmt.where(m.Job.seniority == f.seniority)
    if f.employment_type:
        stmt = stmt.where(m.Job.employment_type == f.employment_type)
    if f.industry:
        stmt = stmt.where(m.Job.industry == f.industry)
    if f.saved is not None:
        stmt = stmt.where(m.Job.saved.is_(f.saved))
    if f.employer:
        stmt = stmt.where(m.Job.employer_name.ilike(f"%{f.employer.strip()[:80]}%"))
    if f.q:
        like = f"%{f.q.strip()[:80]}%"
        stmt = stmt.where(or_(m.Job.title.ilike(like), m.Job.employer_name.ilike(like), m.Job.location.ilike(like)))
    if f.max_age_days is not None:
        stmt = stmt.where(func.coalesce(m.Job.posted_at, m.Job.first_seen_at) >= now - timedelta(days=f.max_age_days))
    if f.min_score is not None:
        stmt = stmt.where(m.Match.score >= f.min_score)
    if f.band:
        stmt = stmt.where(m.Match.band == f.band)
    if f.eligibility:
        stmt = stmt.where(m.Match.eligibility == f.eligibility)
    if f.exclude_applied:
        stmt = stmt.where(m.Application.id.is_(None))
    rows = (await ctx.db.execute(stmt.limit(5000))).all()
    excluded = set()
    prefs = await profile.get_prefs(ctx)
    if f.exclude_excluded_employers:
        excluded = {normalize_employer(x) for x in prefs.excluded_employers}
    want_cities = {c for loc in f.locations for c in (find_cities(loc) or [loc.lower()])}
    out = []
    for job, match, rev, app in rows:
        facts = (rev.parsed.get("facts") if rev else None) or {}
        if excluded and normalize_employer(job.employer_name) in excluded:
            continue
        if f.roles and not any(title_matches_role(job.title, r) for r in f.roles):
            continue
        if want_cities and not (want_cities & set(job.locations or [])) and not (
                "remote" in want_cities and job.work_mode == "remote"):
            continue
        if f.max_required_years is not None and (facts.get("min_years") or 0) > f.max_required_years:
            continue
        if f.min_salary is not None and (job.salary_max is None or float(job.salary_max) < f.min_salary):
            continue
        if f.max_notice_days is not None and facts.get("max_notice_days") is not None \
                and facts["max_notice_days"] < f.max_notice_days:
            continue
        if f.skills and not set(f.skills) <= set((facts.get("mandatory_skills") or []) + (facts.get("preferred_skills") or [])):
            continue
        if f.certifications and not set(f.certifications) & set(
                (facts.get("required_certs") or []) + (facts.get("preferred_certs") or []) + (facts.get("mandatory_certs") or [])):
            continue
        if f.leadership is not None and bool(facts.get("leadership_required")) != f.leadership:
            continue
        out.append((job, match, rev, app))
    fit = {r[0].id: role_fit(r[0].title, prefs.target_roles) for r in out} if prefs.target_roles else {}
    key = {
        # the score rates requirements, not the field: a payroll role that asks for little must not outrank a target role
        "score": lambda r: (-fit.get(r[0].id, 0), -(r[1].score if r[1] else -1), r[0].title),
        "posted": lambda r: (-(r[0].posted_at or r[0].first_seen_at).timestamp(), r[0].title),
        "title": lambda r: (r[0].title.lower(),),
        "employer": lambda r: (r[0].employer_name.lower(), r[0].title.lower()),
    }.get(f.sort, lambda r: (-(r[1].score if r[1] else -1),))
    out.sort(key=key)
    page = out[f.offset:f.offset + f.limit]
    return {"total": len(out), "items": [{**job_card(j, mt, rv, ap, now), "role_fit": fit.get(j.id)} for j, mt, rv, ap in page]}


def original_link(job: m.Job) -> str | None:
    """The posting's link as its source gave it, for the candidate to open and apply by hand."""
    seen = [s for s in (job.seen_sources or []) if s.get("original_url")]
    own = [s for s in seen if s.get("source_key") == job.source_key and s.get("source_job_id") == job.source_job_id]
    return (own or seen)[0]["original_url"] if (own or seen) else job.canonical_url


def job_card(job: m.Job, match: m.Match | None, rev: m.JDRevision | None, app: m.Application | None,
             now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    posted = job.posted_at or job.first_seen_at
    return {
        "id": str(job.id), "title": job.title, "employer": job.employer_name, "employer_id": str(job.employer_id) if job.employer_id else None,
        "location": job.location, "locations": job.locations, "work_mode": job.work_mode, "seniority": job.seniority,
        "employment_type": job.employment_type, "industry": job.industry, "source": job.source_key,
        "source_job_id": job.source_job_id, "url": job.canonical_url, "original_url": original_link(job),
        "status": job.status, "saved": job.saved,
        "salary": {"min": float(job.salary_min) if job.salary_min is not None else None,
                   "max": float(job.salary_max) if job.salary_max is not None else None,
                   "currency": job.salary_currency, "period": job.salary_period},
        "posted_at": job.posted_at.isoformat() if job.posted_at else None,
        "first_seen_at": job.first_seen_at.isoformat(), "age_days": max(0, (now - posted).days),
        "seen_sources": len(job.seen_sources or []),
        "jd_revision": {"id": str(rev.id), "revision_no": rev.revision_no,
                        "injection_flags": len(rev.injection_flags or [])} if rev else None,
        "match": None if match is None else {
            "score": match.score, "band": match.band, "eligibility": match.eligibility,
            "earned_points": match.earned_points, "unknown_weight": match.unknown_weight,
            "label": "Internal relevance score (not a hiring probability)"},
        "application": None if app is None else {"id": str(app.id), "status": app.status},
    }


async def job_detail(ctx: Ctx, job_id: uuid.UUID) -> dict[str, Any]:
    job = await owned(ctx, m.Job, job_id, what="job")
    rev, _ = await _current_text(ctx, job)
    match = await current_match(ctx, job.id)
    app = (await ctx.db.execute(scoped(ctx, m.Application).where(m.Application.job_id == job.id))).scalar_one_or_none()
    revs = (await ctx.db.execute(select(m.JDRevision).where(m.JDRevision.job_id == job.id, m.JDRevision.tenant_id == ctx.tenant_id)
                                 .order_by(m.JDRevision.revision_no.desc()))).scalars().all()
    reqs = (await ctx.db.execute(select(m.Requirement).where(
        m.Requirement.jd_revision_id == (rev.id if rev else None), m.Requirement.tenant_id == ctx.tenant_id))).scalars().all()
    card = job_card(job, match, rev, app)
    card.update({
        "description": rev.raw_text if rev else "",
        "parsed": rev.parsed if rev else {},
        "injection_flags": rev.injection_flags if rev else [],
        "requirements": [{"category": r.category, "key": r.key, "text": r.text, "importance": r.importance,
                          "value": r.value, "source_excerpt": r.source_excerpt} for r in reqs],
        "revisions": [{"id": str(r.id), "revision_no": r.revision_no, "created_at": r.created_at.isoformat(),
                       "diff_from_prev": r.diff_from_prev} for r in revs],
        "sources": job.seen_sources,
        "score": None if match is None else {
            "label": "Internal relevance score (not a hiring probability)", "score": match.score, "band": match.band,
            "eligibility": match.eligibility, "earned_points": match.earned_points, "known_weight": match.known_weight,
            "unknown_weight": match.unknown_weight, "weights": match.weights, "components": match.components,
            "score_of_known": scoring.score_of_known(match.earned_points, match.known_weight),
            "gates": match.gates, "review_reasons": scoring.review_reasons(match.gates or [], match.unknown_weight),
            "engine_version": match.engine_version, "scored_at": match.created_at.isoformat()},
    })
    return card


async def set_saved(ctx: Ctx, job_id: uuid.UUID, saved: bool) -> m.Job:
    job = await owned(ctx, m.Job, job_id, lock=True, what="job")
    job.saved = saved
    return job


async def set_status(ctx: Ctx, job_id: uuid.UUID, status: str) -> m.Job:
    if status not in ("active", "archived"):
        raise Unprocessable("status must be active or archived")
    job = await owned(ctx, m.Job, job_id, lock=True, what="job")
    before = job.status
    job.status = status
    await audit(ctx, "job.status", "job", job.id, {"status": status})
    if status == "archived" and before != "archived":
        # an archived job is no longer eligible: approvals and follow-ups scheduled for it are cancelled
        await emit(ctx, Topic.ELIGIBILITY_CHANGED, {"job_id": str(job.id), "from": before, "to": "archived"},
                   dedupe_key=f"archived:{job.id}:{utcnow().isoformat()}")
    return job


async def job_views(ctx: Ctx, *, limit: int = 2000, job_id: uuid.UUID | None = None) -> list[JobView]:
    """Typed view of the candidate's active jobs (or of one of them) for policy evaluation and simulation."""
    stmt = (select(m.Job, m.Match, m.Application)
            .outerjoin(m.Match, (m.Match.job_id == m.Job.id) & m.Match.is_current.is_(True) & (m.Match.user_id == ctx.user_id))
            .outerjoin(m.Application, (m.Application.job_id == m.Job.id) & (m.Application.user_id == ctx.user_id))
            .where(m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id, m.Job.status == "active"))
    if job_id is not None:
        stmt = stmt.where(m.Job.id == job_id)
    rows = (await ctx.db.execute(stmt.order_by(m.Job.first_seen_at.desc()).limit(limit))).all()
    out = []
    for job, match, app in rows:
        cities = list(job.locations or [])
        country = next((COUNTRY_OF_CITY[c] for c in cities if c in COUNTRY_OF_CITY), None)
        if country is None and job.location:
            loc = job.location.lower()
            country = "india" if "india" in loc else None
        out.append(JobView(
            job_id=str(job.id), title=job.title, employer=job.employer_name, source=job.source_key, locations=cities,
            country=country, work_mode=job.work_mode, seniority=job.seniority, posted_at=job.posted_at or job.first_seen_at,
            score=match.score if match else None, band=match.band if match else None,
            eligibility=match.eligibility if match else None, unknown_weight=match.unknown_weight if match else None,
            has_application=app is not None, application_status=app.status if app else None))
    return out
