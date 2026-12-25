"""Interview workspace: knowledge pack, question library, typed / mock / live sessions, streaming
answers, feedback and practice.

Privacy rules enforced here:
* session context lives in Redis only and expires; nothing a participant said is written to the
  database, logs or traces unless the candidate switched on encrypted history for that session;
* live assistance needs explicit consent, and processing other participants' audio needs a second one;
* answers are composed from publishable facts and non-confidential, redacted cases only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any, Literal

from cp_agents import answering, evaluation, listening
from cp_agents import question_bank as qb
from cp_agents.answering import Answer, CaseDoc
from cp_contracts import POST_SUBMISSION, AppStatus, EmailClass, Role, can_transition
from cp_contracts.taxonomy import CERT_BY_KEY, SKILL_BY_KEY
from cp_docs.claims import PFact
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import models as m
from ..core import Ctx, audit, notify, owned, scoped, utcnow
from ..db import session_scope
from ..deps import redis_client
from ..errors import Conflict, Forbidden, PolicyBlocked, Unprocessable
from ..security import content_hash, decrypt_json, encrypt_json
from ..telemetry import ANSWER_LATENCY, log
from . import profile, retrieval
from .runs import agent_run

SESSION_TTL_S = 6 * 3600
ANSWER_CACHE_TTL_S = 3600
PLATFORMS = {
    # capability per meeting platform. "tested" stays False until an authorised live run is recorded.
    "zoom": {"label": "Zoom", "inputs": ["manual", "microphone", "pasted_captions"], "captions_api": "host-enabled captions; no candidate API", "tested": False},
    "teams": {"label": "Microsoft Teams", "inputs": ["manual", "microphone", "pasted_captions"], "captions_api": "meeting transcripts need organiser permission", "tested": False},
    "meet": {"label": "Google Meet", "inputs": ["manual", "microphone", "pasted_captions"], "captions_api": "no candidate API", "tested": False},
    "webex": {"label": "Webex", "inputs": ["manual", "microphone", "pasted_captions"], "captions_api": "host-controlled", "tested": False},
    "other": {"label": "Other", "inputs": ["manual", "microphone", "pasted_captions"], "captions_api": "unknown", "tested": False},
}
SCREEN_SHARE_WARNING = ("Anything in a shared window or screen is visible to other participants. This view is not hidden from screen "
                        "sharing. Share a specific window and keep private notes in the main workspace.")
LATENCY_TARGETS_MS = {"partial_transcript": 1000, "detection": 1500, "first_token": 2000, "concise": 4000, "expanded": 8000}


# ----------------------------------------------------------------------------- material


async def _cases(ctx: Ctx) -> list[CaseDoc]:
    out = []
    for p in await profile.list_projects(ctx, status="verified"):
        if p.confidentiality == "confidential":
            continue
        d = profile.redact_case(p)
        out.append(CaseDoc(**{k: d.get(k) or "" for k in ("problem", "constraints", "architecture", "role", "investigation", "root_cause",
                                                           "technical_actions", "managerial_actions", "resolution", "impact", "lessons")},
                           id=d["id"], title=d["title"], industry=d["industry"], tags=[str(t) for t in d["tags"] or []],
                           evidence_fact_ids=[str(x) for x in d["evidence_fact_ids"] or []], confidentiality=d["confidentiality"],
                           redacted=d["redacted"]))
    return out


async def _hr_answers(ctx: Ctx) -> dict[str, str]:
    rows = (await ctx.db.execute(scoped(ctx, m.ReusableAnswer).where(m.ReusableAnswer.sensitivity.in_(["normal", "compensation"])))).scalars().all()
    out: dict[str, str] = {}
    for r in rows:
        try:
            v = decrypt_json(r.answer_enc, purpose="answers", context=str(ctx.user_id))
        except Exception:  # noqa: BLE001, S112 - an unreadable answer is simply not offered
            continue
        if isinstance(v, (str, int, float)) and str(v).strip():
            out[r.question_key] = f"My approved answer: {v}."
    return out


async def material(ctx: Ctx) -> tuple[list[PFact], list[CaseDoc], dict[str, str], str]:
    """Everything an answer may draw on, plus a revision key that changes whenever any of it changes."""
    facts = await profile.publishable_facts(ctx)
    cases = await _cases(ctx)
    hr = await _hr_answers(ctx)
    rev = content_hash({"f": sorted(f"{f.id}:{f.statement}" for f in facts), "c": sorted(f"{c.id}:{c.text()}" for c in cases),
                        "h": sorted(hr.items())})[:16]
    return facts, cases, hr, rev


def _jd_context(job: m.Job, rev: m.JDRevision | None) -> qb.JDContext:
    parsed = (rev.parsed if rev else None) or {}
    topics = list(parsed.get("topics") or [])
    must: list[str] = []
    keys: dict[str, list[str]] = {}
    terms_by_topic: dict[str, str] = {}
    for r in parsed.get("requirements") or []:
        key = r.get("key") or ""
        sk, cert = SKILL_BY_KEY.get(key), CERT_BY_KEY.get(key)
        topic = sk.topic if sk else cert.topic if cert else "leadership" if r.get("category") == "leadership" else None
        if topic is None:
            continue
        keys.setdefault(topic, []).append(key)
        if topic not in topics:
            topics.append(topic)
        if r.get("importance") == "must" and topic not in must:
            must.append(topic)
        if sk and topic not in terms_by_topic:
            terms_by_topic[topic] = (parsed.get("terms") or {}).get(key) or sk.label
    return qb.JDContext(title=job.title or "", employer=job.employer_name or "", topics=topics, must_topics=must, terms=terms_by_topic,
                        requirement_keys=keys, seniority=job.seniority)


async def _pointers(ctx: Ctx, app: m.Application) -> tuple[uuid.UUID | None, uuid.UUID | None, str]:
    """Which JD and resume revisions the workspace shows: the pinned (submitted) ones when they exist."""
    job = await owned(ctx, m.Job, app.job_id, what="job")
    if app.pinned_resume_revision_id or (AppStatus(app.status) in POST_SUBMISSION and app.pinned_jd_revision_id):
        return app.pinned_jd_revision_id or job.current_revision_id, app.pinned_resume_revision_id, "submitted"
    rrev = None
    if app.resume_id:
        rrev = (await ctx.db.execute(select(m.Resume.current_revision_id).where(m.Resume.id == app.resume_id,
                                                                                m.Resume.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    return job.current_revision_id, rrev, "draft"


# ----------------------------------------------------------------------------- workspace


async def ensure_workspace(ctx: Ctx, application_id: uuid.UUID) -> m.Workspace:
    """Create the application's workspace, or reopen it. One workspace per application, always."""
    app = await owned(ctx, m.Application, application_id, what="application")
    jd_id, rrev_id, state = await _pointers(ctx, app)
    await ctx.db.execute(pg_insert(m.Workspace).values(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=app.id, jd_revision_id=jd_id, resume_revision_id=rrev_id,
        documents_state=state, library_config=dict(qb.CATEGORIES)).on_conflict_do_nothing(index_elements=["application_id"]))
    ws = (await ctx.db.execute(scoped(ctx, m.Workspace).where(m.Workspace.application_id == app.id).with_for_update())).scalar_one()
    created = not ws.index_revision
    ws.jd_revision_id, ws.resume_revision_id, ws.documents_state = jd_id, rrev_id, state
    if created:
        await _refresh_pack(ctx, ws, app)
        await audit(ctx, "workspace.created", "workspace", ws.id, {"application_id": str(app.id)})
    return ws


async def _refresh_pack(ctx: Ctx, ws: m.Workspace, app: m.Application) -> None:
    """Rebuild the derived knowledge pack: employer research, skill gaps and the retrieval index."""
    job = await owned(ctx, m.Job, app.job_id, what="job")
    research: dict[str, Any] = {"items": [], "technology": [], "notes": "", "industry": job.industry}
    if app.employer_id:
        emp = (await ctx.db.execute(scoped(ctx, m.Employer).where(m.Employer.id == app.employer_id))).scalar_one_or_none()
        if emp is not None:
            r = emp.research or {}
            research.update(items=[i for i in r.get("items", []) if i.get("source") and i.get("as_of")], technology=r.get("technology", []),
                            notes=r.get("notes", ""), industry=emp.industry or job.industry, employer=emp.name)
    research["jd_changes"] = (ws.research or {}).get("jd_changes", [])
    ws.research = research
    match = (await ctx.db.execute(scoped(ctx, m.Match).where(m.Match.job_id == job.id, m.Match.is_current.is_(True))
                                  .order_by(m.Match.created_at.desc()).limit(1))).scalar_one_or_none()
    gaps: list[dict[str, Any]] = []
    if match is not None:
        for c in match.components or []:
            for g in c.get("gaps", []):
                gaps.append({"dimension": c.get("key"), "gap": g, "kind": "gap"})
            for u in c.get("unknowns", []):
                gaps.append({"dimension": c.get("key"), "gap": u, "kind": "unknown"})
    ws.skill_gaps = gaps[:60]
    parts = []
    if ws.jd_revision_id:
        jd = (await ctx.db.execute(select(m.JDRevision).where(m.JDRevision.id == ws.jd_revision_id, m.JDRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
        if jd is not None:
            from cp_agents.safety import neutralise

            await retrieval.index_owner(ctx, owner_type="jd", owner_id=jd.id, content=neutralise(jd.raw_text), revision_key=jd.text_hash[:16],
                                        application_id=app.id)
            parts.append(jd.text_hash[:16])
    if ws.resume_revision_id:
        rr = (await ctx.db.execute(select(m.ResumeRevision).where(m.ResumeRevision.id == ws.resume_revision_id,
                                                                  m.ResumeRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
        if rr is not None:
            await retrieval.index_owner(ctx, owner_type="resume", owner_id=rr.id, content=_resume_text(rr.content), revision_key=rr.content_hash[:16],
                                        application_id=app.id)
            parts.append(rr.content_hash[:16])
    ws.index_revision = (hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]) or "empty"


def _resume_text(content: dict[str, Any]) -> str:
    out: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            if len(v) > 2:
                out.append(v)
        elif isinstance(v, dict):
            for k, x in v.items():
                if k not in ("fact_ids", "id", "structural"):
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(content)
    return "\n".join(out)


async def reindex_user(ctx: Ctx) -> dict[str, int]:
    """Rebuild the user-level index (verified cases). Called when facts or cases change."""
    await ctx.db.execute(delete(m.Embedding).where(m.Embedding.tenant_id == ctx.tenant_id, m.Embedding.user_id == ctx.user_id,
                                                   m.Embedding.owner_type == "case"))
    n = 0
    for c in await _cases(ctx):
        n += await retrieval.index_owner(ctx, owner_type="case", owner_id=uuid.UUID(c.id), content=c.text(), revision_key=content_hash(c.text())[:16],
                                         confidentiality=c.confidentiality)
    return {"case_chunks": n}


async def workspace_view(ctx: Ctx, application_id: uuid.UUID, *, presentation: bool = False) -> dict[str, Any]:
    ws = await ensure_workspace(ctx, application_id)
    app = await owned(ctx, m.Application, application_id, what="application")
    job = await owned(ctx, m.Job, app.job_id, what="job")
    interviews = (await ctx.db.execute(scoped(ctx, m.Interview).where(m.Interview.application_id == app.id)
                                       .order_by(m.Interview.scheduled_at.nulls_last()))).scalars().all()
    base = {
        "application_id": str(app.id), "workspace_id": str(ws.id), "job": {"id": str(job.id), "title": job.title, "employer": job.employer_name,
                                                                         "location": job.location, "seniority": job.seniority},
        "documents": {"state": ws.documents_state,
                      "label": "Submitted documents (pinned)" if ws.documents_state == "submitted" else "Draft documents - not yet submitted",
                      "jd_revision_id": str(ws.jd_revision_id) if ws.jd_revision_id else None,
                      "resume_revision_id": str(ws.resume_revision_id) if ws.resume_revision_id else None},
    }
    if presentation:
        # built from an explicit allow-list: no notes, gaps, research, evidence internals, meeting links or
        # interviewer details
        return {**base, "interviews": [interview_public_view(i) for i in interviews], "view": "presentation",
                "screen_share_warning": SCREEN_SHARE_WARNING}
    base["interviews"] = [interview_view(i) for i in interviews]
    threads = (await ctx.db.execute(scoped(ctx, m.EmailThread).where(m.EmailThread.application_id == app.id)
                                    .order_by(m.EmailThread.last_message_at.desc().nulls_last()).limit(20))).scalars().all()
    cases = await _cases(ctx)
    return {**base, "view": "workspace", "status": app.status, "research": ws.research, "skill_gaps": ws.skill_gaps,
            "private_notes": ws.private_notes, "library_config": ws.library_config or dict(qb.CATEGORIES), "library_status": ws.library_status,
            "communications": [{"thread_id": str(t.id), "subject": t.subject, "classification": t.classification,
                                "last_message_at": t.last_message_at.isoformat() if t.last_message_at else None} for t in threads],
            "approved_cases": [{"id": c.id, "title": c.title, "industry": c.industry, "redacted": c.redacted} for c in cases],
            "index_revision": ws.index_revision, "platforms": PLATFORMS, "latency_targets_ms": LATENCY_TARGETS_MS}


class WorkspacePatch(BaseModel):
    private_notes: str | None = Field(default=None, max_length=50_000)
    library_config: dict[str, int] | None = None


async def update_workspace(ctx: Ctx, application_id: uuid.UUID, patch: WorkspacePatch) -> m.Workspace:
    ws = await ensure_workspace(ctx, application_id)
    if patch.private_notes is not None:
        ws.private_notes = patch.private_notes
    if patch.library_config is not None:
        bad = [k for k in patch.library_config if k not in qb.CATEGORIES]
        if bad:
            raise Unprocessable(f"unknown library categories: {', '.join(bad)}")
        pools = qb.pool_sizes()
        cfg = {k: max(0, min(int(v), pools[k])) for k, v in patch.library_config.items()}
        ws.library_config = {**qb.CATEGORIES, **(ws.library_config or {}), **cfg}
    await audit(ctx, "workspace.updated", "workspace", ws.id, {"notes": patch.private_notes is not None})
    return ws


# ----------------------------------------------------------------------------- question library


def _answers_for(item: qb.BankItem, facts: list[PFact], cases: list[CaseDoc], hr: dict[str, str], persona: str) -> dict[str, Any]:
    det = (listening.detect_questions(item.text) or [None])[0]
    if det is None:
        det = listening.Detected(text=item.text, resolved_text=item.text, kind="implied", category="general")
    if item.category == "hr":
        det.category = "hr"
    if item.personal and not det.personal:
        det.personal = True
        if det.category in ("technical", "general"):
            det.category = "behavioral"
    hint = {"knowledge_key": item.knowledge_key}
    concise = answering.compose(det, facts=facts, cases=cases, fmt="short_60_75", persona=persona, hr_answers=hr, library_hint=hint)
    detailed = answering.compose(det, facts=facts, cases=cases, fmt="star" if det.personal else "detailed", persona=persona, hr_answers=hr,
                                 library_hint=hint)
    mistakes = detailed.mistakes or (qb.MISTAKES_HR if item.category == "hr" else qb.MISTAKES_PERSONAL if item.personal else [])
    return {"concise_answer": concise.text, "detailed_answer": detailed.text, "example": detailed.case or {}, "evidence": detailed.evidence,
            "follow_ups": detailed.follow_ups, "mistakes": mistakes, "keywords": detailed.keywords, "references": detailed.references,
            "uncertainty": detailed.uncertainty, "source": detailed.source, "labels": detailed.labels}


async def build_library(ctx: Ctx, application_id: uuid.UUID, *, batch: int = 60) -> dict[str, Any]:
    """Build the next batch of the question library. Call repeatedly until ``complete`` is true."""
    ws = await ensure_workspace(ctx, application_id)
    app = await owned(ctx, m.Application, application_id, what="application")
    job = await owned(ctx, m.Job, app.job_id, what="job")
    jd_rev_id = job.current_revision_id  # preparation follows the latest JD; submitted history stays pinned on the application
    rev = (await ctx.db.execute(select(m.JDRevision).where(m.JDRevision.id == jd_rev_id, m.JDRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none() if jd_rev_id else None
    jd = _jd_context(job, rev)
    config = {**qb.CATEGORIES, **(ws.library_config or {})}
    plan = qb.build_library(jd, config)
    existing = set((await ctx.db.execute(select(m.Question.norm_hash).where(m.Question.application_id == app.id,
                                                                            m.Question.tenant_id == ctx.tenant_id))).scalars().all())
    todo = [it for it in plan if it.norm_hash not in existing][: max(1, min(batch, 250))]
    async with agent_run(ctx, "question_prediction", input={"application_id": str(app.id), "batch": len(todo)}, application_id=app.id) as run:
        facts, cases, hr, mrev = await material(ctx)
        prefs = await profile.get_prefs(ctx)
        persona = _persona_for(job)
        rows = []
        for it in todo:
            ans = _answers_for(it, facts, cases, hr, persona)
            rows.append({
                "tenant_id": ctx.tenant_id, "user_id": ctx.user_id, "application_id": app.id, "category": it.category, "priority": it.priority,
                "topic": it.topic, "competency": it.competency, "text": it.text, "norm_hash": it.norm_hash, "rationale": it.rationale,
                "concise_answer": ans["concise_answer"], "detailed_answer": ans["detailed_answer"], "example": ans["example"],
                "evidence": ans["evidence"], "follow_ups": ans["follow_ups"], "mistakes": ans["mistakes"], "keywords": ans["keywords"],
                "references": ans["references"], "uncertainty": ans["uncertainty"], "practice_status": "new", "is_prediction": True,
                "jd_revision_id": jd_rev_id, "requirement_keys": it.requirement_keys, "stale": False,
                "answer_revision_key": f"{mrev}:{prefs.answer_language}"})
        if rows:
            await ctx.db.execute(pg_insert(m.Question).values(rows).on_conflict_do_nothing(index_elements=["application_id", "norm_hash"]))
        built = dict((await ctx.db.execute(select(m.Question.category, func.count()).where(
            m.Question.application_id == app.id, m.Question.tenant_id == ctx.tenant_id, m.Question.stale.is_(False))
            .group_by(m.Question.category))).all())
        target = {k: sum(1 for it in plan if it.category == k) for k in qb.CATEGORIES}
        remaining = len([it for it in plan if it.norm_hash not in existing]) - len(rows)
        all_rows = (await ctx.db.execute(select(m.Question.category, m.Question.topic).where(
            m.Question.application_id == app.id, m.Question.tenant_id == ctx.tenant_id, m.Question.stale.is_(False)))).all()
        cov = qb.coverage_report([{"category": c, "topic": t} for c, t in all_rows])
        ws.library_status = {"target": target, "built": {k: int(built.get(k, 0)) for k in qb.CATEGORIES}, "remaining": max(0, remaining),
                             "complete": remaining <= 0, "coverage": cov["required_coverage"], "missing_coverage": cov["missing_coverage"],
                             "total": cov["total"], "jd_revision_id": str(jd_rev_id) if jd_rev_id else None, "material_revision": mrev,
                             "updated_at": utcnow().isoformat(),
                             "note": "Questions are predictions for practice, not a statement of what will be asked."}
        run.output = {"added": len(rows), "remaining": max(0, remaining), "total": cov["total"]}
        run.decision = "library batch built deterministically from the job description"
    return ws.library_status


def _persona_for(job: m.Job) -> str:
    title = (job.title or "").lower()
    if any(w in title for w in ("architect",)):
        return "architect"
    if any(w in title for w in ("delivery", "service", "operations", "managed")) and not any(w in title for w in ("vp", "vice president", "cio", "cto", "chief")):
        return "delivery"
    if any(w in title for w in ("vp", "vice president", "cio", "cto", "chief", "head", "director", "avp")):
        return "executive"
    if "engineer" in title:
        return "engineer"
    return "architect"


def question_view(q: m.Question, *, full: bool = True) -> dict[str, Any]:
    d = {"id": str(q.id), "category": q.category, "category_label": qb.CATEGORY_LABELS.get(q.category, q.category), "priority": q.priority,
         "topic": q.topic, "competency": q.competency, "text": q.text, "rationale": q.rationale, "practice_status": q.practice_status,
         "is_prediction": q.is_prediction, "label": "Predicted question - practice material", "stale": q.stale,
         "uncertainty": q.uncertainty}
    if full:
        d.update(concise_answer=q.concise_answer, detailed_answer=q.detailed_answer, example=q.example, evidence=q.evidence,
                 follow_ups=q.follow_ups, mistakes=q.mistakes, keywords=q.keywords, references=q.references,
                 requirement_keys=q.requirement_keys, answer_revision_key=q.answer_revision_key)
    return d


async def list_questions(ctx: Ctx, application_id: uuid.UUID, *, category: str | None = None, priority: str | None = None,
                         topic: str | None = None, q: str | None = None, status: str | None = None, include_stale: bool = False,
                         full: bool = False, limit: int = 500) -> list[dict[str, Any]]:
    await owned(ctx, m.Application, application_id, what="application")
    stmt = scoped(ctx, m.Question).where(m.Question.application_id == application_id)
    if not include_stale:
        stmt = stmt.where(m.Question.stale.is_(False))
    for col, val in ((m.Question.category, category), (m.Question.priority, priority), (m.Question.topic, topic),
                     (m.Question.practice_status, status)):
        if val:
            stmt = stmt.where(col == val)
    if q:
        stmt = stmt.where(m.Question.text.ilike(f"%{q.strip()[:80]}%"))
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    rows = (await ctx.db.execute(stmt.limit(limit))).scalars().all()
    cat_order = list(qb.CATEGORIES)
    rows.sort(key=lambda r: (cat_order.index(r.category) if r.category in cat_order else 99, rank.get(r.priority, 9), r.created_at, r.text))
    return [question_view(r, full=full) for r in rows]


async def get_question(ctx: Ctx, question_id: uuid.UUID, *, refresh: bool = True) -> dict[str, Any]:
    """Question with answers. Answers are regenerated when the verified material changed since they were built."""
    qrow = await owned(ctx, m.Question, question_id, lock=refresh, what="question")
    if refresh:
        facts, cases, hr, mrev = await material(ctx)
        prefs = await profile.get_prefs(ctx)
        key = f"{mrev}:{prefs.answer_language}"
        if qrow.answer_revision_key != key:
            job = (await ctx.db.execute(select(m.Job).join(m.Application, m.Application.job_id == m.Job.id).where(
                m.Application.id == qrow.application_id, m.Job.tenant_id == ctx.tenant_id))).scalar_one()
            item = qb.BankItem(category=qrow.category, topic=qrow.topic, competency=qrow.competency, text=qrow.text, norm_hash=qrow.norm_hash,
                               priority=qrow.priority, rationale=qrow.rationale, knowledge_key=qb.TOPIC_MAP.get(qrow.topic, ((), None))[1],
                               personal=qrow.category in qb.PERSONAL_CATEGORIES)
            ans = _answers_for(item, facts, cases, hr, _persona_for(job))
            for k in ("concise_answer", "detailed_answer", "example", "evidence", "follow_ups", "mistakes", "keywords", "references", "uncertainty"):
                setattr(qrow, k, ans[k])
            qrow.answer_revision_key = key
    return question_view(qrow)


async def set_practice_status(ctx: Ctx, question_id: uuid.UUID, status: Literal["new", "practising", "confident", "needs_work"]) -> dict[str, Any]:
    qrow = await owned(ctx, m.Question, question_id, lock=True, what="question")
    qrow.practice_status = status
    return question_view(qrow, full=False)


def jd_change_summary(diff: dict[str, Any] | None) -> dict[str, Any]:
    """What changed between two revisions of a posting, in the few terms the workspace shows. Empty parts are left out."""
    d = diff or {}

    def side(key: str, which: str) -> list[str]:
        return list((d.get(key) or {}).get(which) or [])

    summary = {
        "title": d.get("title"),
        "skills_added": list(d.get("added_skill_keys") or []), "skills_removed": list(d.get("removed_skill_keys") or []),
        "certifications_added": side("certifications", "added"), "certifications_removed": side("certifications", "removed"),
        "topics_added": side("topics", "added"), "topics_removed": side("topics", "removed"),
        "locations_added": side("locations", "added"), "locations_removed": side("locations", "removed"),
        "fields_changed": d.get("fields") or {}, "affected_topics": list(d.get("affected_topics") or []),
    }
    return {k: v for k, v in summary.items() if v}


async def on_jd_changed(ctx: Ctx, job_id: uuid.UUID, diff: dict[str, Any] | None = None) -> dict[str, Any]:
    """A job description changed: refresh affected preparation. Submitted history (pinned revisions) is not touched."""
    apps_ = (await ctx.db.execute(scoped(ctx, m.Application).where(m.Application.job_id == job_id))).scalars().all()
    out = {"workspaces": 0, "stale": 0, "added": 0}
    for app in apps_:
        ws = (await ctx.db.execute(scoped(ctx, m.Workspace).where(m.Workspace.application_id == app.id).with_for_update())).scalar_one_or_none()
        if ws is None:
            continue
        job = await owned(ctx, m.Job, job_id, what="job")
        rev = (await ctx.db.execute(select(m.JDRevision).where(m.JDRevision.id == job.current_revision_id))).scalar_one_or_none()
        jd = _jd_context(job, rev)
        plan = {it.norm_hash: it for it in qb.build_library(jd, {**qb.CATEGORIES, **(ws.library_config or {})})}
        rows = (await ctx.db.execute(scoped(ctx, m.Question).where(m.Question.application_id == app.id).with_for_update())).scalars().all()
        had_library = bool(rows)
        stale = 0
        for qrow in rows:
            keep = qrow.norm_hash in plan
            if qrow.stale == keep:
                qrow.stale = not keep
                stale += int(not keep)
            if keep:
                it = plan[qrow.norm_hash]
                qrow.rationale, qrow.priority, qrow.requirement_keys, qrow.jd_revision_id = it.rationale, it.priority, it.requirement_keys, job.current_revision_id
        research = dict(ws.research or {})
        changes = list(research.get("jd_changes", []))
        changes.append({"at": utcnow().isoformat(), "jd_revision_id": str(job.current_revision_id) if job.current_revision_id else None,
                        "summary": jd_change_summary(diff),
                        "submitted_history": "unchanged" if ws.documents_state == "submitted" else "not submitted yet"})
        research["jd_changes"] = changes[-20:]
        ws.research = research
        added = 0
        if had_library:
            before = len(rows)
            await ctx.db.flush()
            status = await build_library(ctx, app.id, batch=250)
            added = max(0, int(status.get("total", before)) - (before - stale))
        if ws.documents_state != "submitted":
            ws.jd_revision_id = job.current_revision_id
            await _refresh_pack(ctx, ws, app)
        out["workspaces"] += 1
        out["stale"] += stale
        out["added"] += added
        await notify(ctx, "jd_changed", f"Job description changed: {job.title}",
                     "Preparation was refreshed for the changed topics. Submitted documents are unchanged.",
                     link=f"/interview/{app.id}", dedupe_key=f"jdchg:{app.id}:{job.current_revision_id}")
    return out


# ----------------------------------------------------------------------------- interviews


class InterviewIn(BaseModel):
    round_name: str = Field(default="Round 1", max_length=120)
    round_type: Literal["screening", "technical", "leadership", "hr", "executive", "panel", "other"] = "technical"
    scheduled_at: datetime | None = None
    duration_min: int = Field(default=60, ge=10, le=480)
    platform: Literal["zoom", "teams", "meet", "webex", "other", "onsite", "phone"] | None = None
    meeting_url: str | None = Field(default=None, max_length=600)
    interviewers: list[str] = Field(default_factory=list, max_length=12)
    notes: str = Field(default="", max_length=5000)


def interview_view(i: m.Interview) -> dict[str, Any]:
    return {"id": str(i.id), "application_id": str(i.application_id), "round_name": i.round_name, "round_type": i.round_type,
            "scheduled_at": i.scheduled_at.isoformat() if i.scheduled_at else None, "duration_min": i.duration_min, "platform": i.platform,
            "meeting_url": i.meeting_url, "interviewers": i.interviewers, "status": i.status, "notes": i.notes}


def interview_public_view(i: m.Interview) -> dict[str, Any]:
    """What may appear on a shared screen: no notes, no meeting link, no interviewer details."""
    return {"id": str(i.id), "round_name": i.round_name, "round_type": i.round_type,
            "scheduled_at": i.scheduled_at.isoformat() if i.scheduled_at else None, "duration_min": i.duration_min,
            "status": i.status}


async def create_interview(ctx: Ctx, application_id: uuid.UUID, body: InterviewIn, *, source_message_id: uuid.UUID | None = None) -> m.Interview:
    from . import applications as apps
    from . import mail

    app = await owned(ctx, m.Application, application_id, lock=True, what="application")
    job = await owned(ctx, m.Job, app.job_id, what="job")
    iv = m.Interview(tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=app.id, round_name=body.round_name, round_type=body.round_type,
                     scheduled_at=body.scheduled_at, duration_min=body.duration_min, platform=body.platform, meeting_url=body.meeting_url,
                     interviewers=body.interviewers, notes=body.notes, source_message_id=source_message_id,
                     status="scheduled" if body.scheduled_at else "to_schedule")
    ctx.db.add(iv)
    await ctx.db.flush()
    if body.scheduled_at:
        await mail.create_event(ctx, mail.EventIn(
            title=f"Interview: {job.title} at {job.employer_name}"[:300], starts_at=body.scheduled_at,
            ends_at=body.scheduled_at + timedelta(minutes=body.duration_min), platform=body.platform, location=body.meeting_url,
            application_id=app.id, interview_id=iv.id, timezone=(await profile.get_prefs(ctx)).timezone), source_message_id=source_message_id)
        if app.status != AppStatus.SCHEDULED and can_transition(app.status, AppStatus.SCHEDULED):
            await apps.transition(ctx, app, AppStatus.SCHEDULED, reason="interview scheduled")
    await ensure_workspace(ctx, app.id)
    await audit(ctx, "interview.created", "interview", iv.id, {"application_id": str(app.id), "scheduled": bool(body.scheduled_at)})
    return iv


async def on_invitation(ctx: Ctx, app: m.Application, msg: m.EmailMessage, cls: Any) -> list[str]:
    """A matched interview invitation arrived: record the interview, schedule it when a time was found, open the workspace."""
    from . import applications as apps

    effects: list[str] = []
    dup = (await ctx.db.execute(scoped(ctx, m.Interview).where(m.Interview.source_message_id == msg.id))).scalar_one_or_none()
    if dup is not None:
        return effects
    n = (await ctx.db.execute(select(func.count()).select_from(m.Interview).where(m.Interview.application_id == app.id))).scalar_one()
    platform = cls.platform if cls.platform in ("zoom", "teams", "meet", "webex") else ("other" if cls.platform else None)
    iv = await create_interview(ctx, app.id, InterviewIn(round_name=f"Round {n + 1}", scheduled_at=cls.interview_at, platform=platform,
                                                         meeting_url=(cls.meeting_url or None)), source_message_id=msg.id)
    effects.append(f"interview:{iv.status}")
    if cls.interview_at is None:
        if app.status not in (AppStatus.SCREENING, AppStatus.SCHEDULED) and can_transition(app.status, AppStatus.SCREENING):
            await apps.transition(ctx, app, AppStatus.SCREENING, reason="interview invitation without a confirmed time")
            effects.append("status:screening")
        await notify(ctx, "interview_to_schedule", "Interview invitation needs a time",
                     "No date and time could be read from the invitation. Open it to confirm the schedule.", severity="warning",
                     link=f"/interview/{app.id}", dedupe_key=f"ivtime:{iv.id}")
    else:
        effects.append("status:scheduled")
    effects.append("workspace:opened")
    return effects


async def update_interview(ctx: Ctx, interview_id: uuid.UUID, *, status: str | None = None, notes: str | None = None) -> m.Interview:
    from . import applications as apps

    iv = await owned(ctx, m.Interview, interview_id, lock=True, what="interview")
    if notes is not None:
        iv.notes = notes[:5000]
    if status:
        if status not in ("scheduled", "to_schedule", "completed", "cancelled", "no_show"):
            raise Unprocessable("unknown interview status")
        iv.status = status
        if status == "completed":
            app = await owned(ctx, m.Application, iv.application_id, lock=True, what="application")
            if can_transition(app.status, AppStatus.INTERVIEWED):
                await apps.transition(ctx, app, AppStatus.INTERVIEWED, reason="interview completed")
        if status == "cancelled":
            await ctx.db.execute(update(m.CalendarEvent).where(m.CalendarEvent.interview_id == iv.id, m.CalendarEvent.tenant_id == ctx.tenant_id)
                                 .values(status="cancelled"))
    return iv


# ----------------------------------------------------------------------------- session state (Redis only)


def _k(kind: str, *parts: Any) -> str:
    return "cp:" + kind + ":" + ":".join(str(p) for p in parts)


def _seal(value: Any, context: Any) -> str:
    """Working memory is encrypted before it leaves the process: Redis never holds readable interview text."""
    return encrypt_json(value, purpose="session_memory", context=str(context))


def _unseal(raw: str | None, context: Any) -> Any:
    if not raw:
        return None
    try:
        return decrypt_json(raw, purpose="session_memory", context=str(context))
    except Exception:  # noqa: BLE001 - unreadable working memory is treated as absent
        return None


async def _load_state(ctx: Ctx, s: m.InterviewSession) -> listening.ConversationState:
    """The session's short-term context. It lives in Redis, encrypted, until the session stops or the key expires."""
    data = _unseal(await redis_client().get(_k("sess", ctx.tenant_id, ctx.user_id, s.id, "state")), s.id)
    if data:
        return listening.ConversationState.model_validate(data)
    return listening.ConversationState(application_id=str(s.application_id))


async def _save_state(ctx: Ctx, s: m.InterviewSession, state: listening.ConversationState) -> None:
    await redis_client().setex(_k("sess", ctx.tenant_id, ctx.user_id, s.id, "state"), SESSION_TTL_S, _seal(state.model_dump(mode="json"), s.id))


async def _bump(ctx: Ctx, session_id: uuid.UUID) -> int:
    """New stream generation for a session: every stream started under an older generation stops."""
    r = redis_client()
    k = _k("sess", ctx.tenant_id, ctx.user_id, session_id, "gen")
    n = int(await r.incr(k))
    await r.expire(k, SESSION_TTL_S)
    return n


async def _gen(tenant_id: Any, user_id: Any, session_id: Any) -> int:
    return int(await redis_client().get(_k("sess", tenant_id, user_id, session_id, "gen")) or 0)


async def _set_active(ctx: Ctx, s: m.InterviewSession) -> None:
    """Make this session the user's active one. Streams of the previously active session are cancelled."""
    r = redis_client()
    k = _k("active", ctx.tenant_id, ctx.user_id)
    prev = await r.get(k)
    if prev and prev != str(s.id):
        await _bump(ctx, uuid.UUID(prev))
    await r.setex(k, SESSION_TTL_S, str(s.id))


async def _purge_session_keys(ctx: Ctx, session_id: uuid.UUID) -> None:
    r = redis_client()
    keys = [_k("sess", ctx.tenant_id, ctx.user_id, session_id, x) for x in ("state", "mock", "evals", "last")]
    await r.delete(*keys)


# ----------------------------------------------------------------------------- sessions


class SessionIn(BaseModel):
    mode: Literal["typed", "mock", "live"] = "typed"
    interview_id: uuid.UUID | None = None
    persona: Literal["engineer", "architect", "delivery", "executive"] | None = None
    language: Literal["en", "hi", "mr", "hinglish"] | None = None  # language of the answers
    spoken_language: Literal["en", "en-IN", "hi", "mr", "hinglish"] | None = None  # language spoken in the interview
    answer_format: str | None = None
    history_enabled: bool = False
    history_days: int = Field(default=7, ge=1, le=90)
    # live assistance
    consent_live_assistance: bool = False
    consent_other_participants_audio: bool = False
    platform: Literal["zoom", "teams", "meet", "webex", "other"] | None = None
    capture_source: Literal["manual", "pasted_captions", "microphone", "meeting_audio"] = "manual"
    # mock interview
    interviewer_seniority: Literal["peer", "senior", "director", "executive"] = "senior"
    round_type: Literal["technical", "leadership", "behavioral", "hr", "executive", "mixed"] = "mixed"
    round_minutes: int = Field(default=30, ge=5, le=120)
    question_seconds: int = Field(default=150, ge=30, le=600)
    probing: bool = True
    clock: Literal["wall", "reported"] = "wall"


def session_view(s: m.InterviewSession) -> dict[str, Any]:
    return {"id": str(s.id), "application_id": str(s.application_id), "mode": s.mode, "status": s.status, "config": s.config,
            "consent": s.consent, "history_enabled": s.history_enabled,
            "history_expires_at": s.history_expires_at.isoformat() if s.history_expires_at else None,
            "started_at": s.started_at.isoformat() if s.started_at else None, "ended_at": s.ended_at.isoformat() if s.ended_at else None,
            "metrics": s.metrics, "capture": {"active": s.status == "active" and s.mode == "live", "source": (s.config or {}).get("capture_source"),
                                              "indicator": "Capture is active" if s.status == "active" and s.mode == "live" else "Capture is off"},
            "storage": "Encrypted history is on for this session" if s.history_enabled else "Nothing said in this session is stored"}


async def start_session(ctx: Ctx, application_id: uuid.UUID, body: SessionIn) -> m.InterviewSession:
    ctx.require(Role.MEMBER)
    app = await owned(ctx, m.Application, application_id, what="application")
    await ensure_workspace(ctx, app.id)
    consent: dict[str, Any] = {}
    if body.mode == "live":
        if not body.consent_live_assistance:
            raise PolicyBlocked("live assistance needs your explicit permission for this session", code="consent_required")
        if body.capture_source == "meeting_audio" and not body.consent_other_participants_audio:
            raise PolicyBlocked("processing other participants' audio needs explicit permission, and theirs where the law or the "
                                "employer's rules require it", code="participant_consent_required")
        consent = {"live_assistance": True, "other_participants_audio": bool(body.consent_other_participants_audio),
                   "granted_at": utcnow().isoformat(), "granted_by": str(ctx.user_id), "platform": body.platform,
                   "notice": "Check the employer's interview rules before using live assistance. Capture is always visible and can be paused or stopped at any time."}
    prefs = await profile.get_prefs(ctx)
    job = await owned(ctx, m.Job, app.job_id, what="job")
    cfg = {"persona": body.persona or _persona_for(job), "language": body.language or prefs.answer_language or "en",
           "spoken_language": body.spoken_language or "en-IN",
           "answer_format": body.answer_format if body.answer_format in answering.FORMATS else None, "capture_source": body.capture_source,
           "platform": body.platform, "interviewer_seniority": body.interviewer_seniority, "round_type": body.round_type,
           "round_minutes": body.round_minutes, "question_seconds": body.question_seconds, "probing": body.probing, "clock": body.clock}
    s = m.InterviewSession(tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=app.id, interview_id=body.interview_id, mode=body.mode,
                           status="active", config=cfg, consent=consent, history_enabled=body.history_enabled,
                           history_expires_at=utcnow() + timedelta(days=body.history_days) if body.history_enabled else None,
                           metrics={"turns": 0, "questions": 0, "latency_ms": {}, "evals": []})
    ctx.db.add(s)
    await ctx.db.flush()
    await _set_active(ctx, s)
    await _bump(ctx, s.id)
    await audit(ctx, "interview_session.started", "interview_session", s.id,
                {"mode": body.mode, "history": body.history_enabled, "consent": bool(consent), "capture_source": body.capture_source})
    return s


async def _session(ctx: Ctx, session_id: uuid.UUID, *, lock: bool = False) -> m.InterviewSession:
    return await owned(ctx, m.InterviewSession, session_id, lock=lock, what="session")


async def list_sessions(ctx: Ctx, application_id: uuid.UUID, *, limit: int = 50) -> list[m.InterviewSession]:
    """The caller's sessions for one application, newest first (state and settings only; never what was said)."""
    app = await owned(ctx, m.Application, application_id, what="application")
    stmt = scoped(ctx, m.InterviewSession).where(m.InterviewSession.application_id == app.id)
    return list((await ctx.db.execute(stmt.order_by(m.InterviewSession.started_at.desc()).limit(limit))).scalars())


async def set_session_state(ctx: Ctx, session_id: uuid.UUID, action: Literal["pause", "resume", "stop", "activate", "clear"]) -> m.InterviewSession:
    s = await _session(ctx, session_id, lock=True)
    if s.status == "ended" and action != "clear":
        raise Conflict("this session has ended", code="session_ended")
    if action == "pause":
        s.status = "paused"
        await _bump(ctx, s.id)  # pending streams stop; input is ignored until resumed
    elif action == "resume":
        s.status = "active"
        await _set_active(ctx, s)
    elif action == "activate":
        await _set_active(ctx, s)
    elif action == "clear":
        await _bump(ctx, s.id)
        await _purge_session_keys(ctx, s.id)
    elif action == "stop":
        await _bump(ctx, s.id)
        s.status, s.ended_at = "ended", utcnow()
        await _purge_session_keys(ctx, s.id)
    await audit(ctx, f"interview_session.{action}", "interview_session", s.id, {})
    return s


async def _remember(ctx: Ctx, s: m.InterviewSession, turn_no: int, payload: dict[str, Any]) -> None:
    """Opt-in encrypted history. Does nothing unless the candidate enabled it for this session."""
    if not s.history_enabled or s.history_expires_at is None:
        return
    await ctx.db.execute(pg_insert(m.SessionTurn).values(
        tenant_id=ctx.tenant_id, session_id=s.id, turn_no=turn_no, expires_at=s.history_expires_at,
        payload_enc=encrypt_json(payload, purpose="session_turn", context=str(s.id))).on_conflict_do_nothing(
        index_elements=["session_id", "turn_no"]))


async def session_history(ctx: Ctx, session_id: uuid.UUID) -> list[dict[str, Any]]:
    s = await _session(ctx, session_id)
    rows = (await ctx.db.execute(select(m.SessionTurn).where(m.SessionTurn.session_id == s.id, m.SessionTurn.tenant_id == ctx.tenant_id,
                                                             m.SessionTurn.expires_at > utcnow()).order_by(m.SessionTurn.turn_no))).scalars().all()
    return [{"turn_no": r.turn_no, **decrypt_json(r.payload_enc, purpose="session_turn", context=str(s.id))} for r in rows]


async def delete_history(ctx: Ctx, session_id: uuid.UUID) -> int:
    s = await _session(ctx, session_id, lock=True)
    r = await ctx.db.execute(delete(m.SessionTurn).where(m.SessionTurn.session_id == s.id, m.SessionTurn.tenant_id == ctx.tenant_id))
    s.history_enabled, s.history_expires_at = False, None
    await audit(ctx, "interview_session.history_deleted", "interview_session", s.id, {"turns": r.rowcount or 0})
    return r.rowcount or 0


def _record_latency(s: m.InterviewSession, name: str, ms: float) -> None:
    ANSWER_LATENCY.labels(name).observe(ms / 1000.0)
    met = dict(s.metrics or {})
    lat = dict(met.get("latency_ms", {}))
    lat[name] = [*lat.get(name, [])[-499:], round(ms, 1)]
    met["latency_ms"] = lat
    s.metrics = met


def percentiles(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "p99": None, "max": None}
    v = sorted(values)

    def pct(p: float) -> float:
        i = (len(v) - 1) * p
        lo, hi = int(i), min(int(i) + 1, len(v) - 1)
        return round(v[lo] + (v[hi] - v[lo]) * (i - lo), 1)

    return {"n": len(v), "p50": pct(0.50), "p95": pct(0.95), "p99": pct(0.99), "max": round(v[-1], 1)}


def hardware() -> dict[str, Any]:
    """The machine the API process runs on. Latency percentiles mean nothing without it."""
    import os
    import platform

    mem_gb: float | None = None
    try:
        if platform.system() == "Windows":
            import ctypes

            class _Mem(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), *[(n, ctypes.c_ulonglong) for n in (
                    "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]]

            st = _Mem()
            st.dwLength = ctypes.sizeof(_Mem)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):  # type: ignore[attr-defined]
                mem_gb = round(st.ullTotalPhys / 2**30, 1)
        else:
            mem_gb = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (OSError, ValueError, AttributeError):
        mem_gb = None
    return {"os": f"{platform.system()} {platform.release()}", "machine": platform.machine(), "processor": platform.processor() or None,
            "logical_cpus": os.cpu_count(), "memory_gb": mem_gb, "python": platform.python_version()}


def latency_report(s: m.InterviewSession) -> dict[str, Any]:
    """Percentiles of what this session measured, against the targets. A miss is counted and shown, never hidden."""
    lat = (s.metrics or {}).get("latency_ms", {})
    out: dict[str, Any] = {}
    for name, target in LATENCY_TARGETS_MS.items():
        p = percentiles([float(x) for x in lat.get(name, [])])
        out[name] = {**p, "target_ms": target, "met": None if p["p95"] is None else p["p95"] <= target,
                     "misses": sum(1 for x in lat.get(name, []) if x > target)}
    out["transcription"] = {**percentiles([float(x) for x in lat.get("transcription", [])]), "target_ms": None, "met": None, "misses": 0,
                            "note": "time spent in the speech engine per chunk; part of partial_transcript"}
    out["measured_on"] = hardware()
    out["fallbacks"] = {"transcription": "if no permitted speech engine answers, typed or pasted input is used",
                        "answer": f"a model re-wording slower than {POLISH_DEADLINE_S:.0f} s is abandoned and the composed answer is shown"}
    return out


# ----------------------------------------------------------------------------- listening and answering


class IngestIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    final: bool = True
    source: Literal["manual", "pasted_captions", "microphone", "meeting_audio", "stt"] = "manual"
    speech_started_ms: float | None = None  # client clock: when speech began (for latency reporting)
    client_received_ms: float | None = None  # client clock: when this text became available


async def ingest(ctx: Ctx, session_id: uuid.UUID, body: IngestIn) -> dict[str, Any]:
    """Process recognised or typed text. Ignored entirely while the session is paused or ended."""
    t0 = time.perf_counter()
    s = await _session(ctx, session_id, lock=True)
    if s.status != "active":
        return {"accepted": False, "reason": s.status, "questions": []}
    if s.mode == "live" and not (s.consent or {}).get("live_assistance"):
        raise PolicyBlocked("live assistance was not permitted for this session", code="consent_required")
    if body.source == "meeting_audio" and not (s.consent or {}).get("other_participants_audio"):
        raise PolicyBlocked("other participants' audio may not be processed in this session", code="participant_consent_required")
    state = await _load_state(ctx, s)
    found = listening.detect_questions(body.text, state) if body.final else []
    det_ms = (time.perf_counter() - t0) * 1000.0
    if body.speech_started_ms is not None and body.client_received_ms is not None:
        _record_latency(s, "partial_transcript", max(0.0, body.client_received_ms - body.speech_started_ms))
    if body.final:
        _record_latency(s, "detection", det_ms)
        met = dict(s.metrics or {})
        met["turns"], met["questions"] = int(met.get("turns", 0)) + 1, int(met.get("questions", 0)) + len(found)
        s.metrics = met
    if any(f.injection_flags for f in found):
        await audit(ctx, "interview_session.injection_flagged", "interview_session", s.id,
                    {"patterns": [p["pattern"] for f in found for p in f.injection_flags]})
    return {"accepted": True, "final": body.final, "questions": [f.model_dump() for f in found], "detection_ms": round(det_ms, 1),
            "corrections": found[0].corrections if found else listening.correct_vocabulary(body.text)[1]}


class AudioOpts(BaseModel):
    final: bool | None = None  # None: the server decides from the pause after the last word
    source: Literal["microphone", "meeting_audio"] = "microphone"
    spoken_language: Literal["en", "en-IN", "hi", "mr", "hinglish"] | None = None
    speech_started_ms: float | None = None  # client clock: when speech began in this chunk
    client_sent_ms: float | None = None  # client clock: when the chunk was sent
    engine: str | None = Field(default=None, max_length=120)


_TRAILING_OPEN = ("and", "or", "but", "so", "because", "also", "then", "plus", "with", "like", "aur", "ya", "lekin", "toh", "ani", "pan")


def utterance_boundary(text: str, trailing_silence_ms: int) -> dict[str, Any]:
    """Decide whether the speaker has finished. The pause that counts as an ending adapts to what was said:
    a complete question ends on a short pause, a sentence left hanging on a joining word needs a long one."""
    words = text.strip().rstrip(".,").lower().split()
    if not words:
        threshold, why = 900, "nothing recognised yet"
    elif words[-1] in _TRAILING_OPEN:
        threshold, why = 1500, "the sentence ends on a joining word"
    elif text.rstrip().endswith("?") or any(listening.is_question(q)[0] for q in listening.split_questions(text)[-1:]):
        threshold, why = 450, "a complete question was heard"
    else:
        threshold, why = 800, "a statement so far"
    return {"final": trailing_silence_ms >= threshold, "trailing_silence_ms": trailing_silence_ms, "threshold_ms": threshold, "reason": why}


async def audio(ctx: Ctx, session_id: uuid.UUID, wav: bytes, opts: AudioOpts) -> dict[str, Any]:
    """Recognise one chunk of audio and pass the text to the listener.

    The audio exists only in this call's memory: it is not written to the database, a file, a cache, a log or
    a trace, and neither is the recognised text. Capture must have been switched on for the session, with
    the consent that source needs. While the session is paused or ended the audio is dropped unread."""
    from cp_gateway import speech as sp

    from . import speech as stt

    t0 = time.perf_counter()
    s = await _session(ctx, session_id, lock=True)
    if s.status != "active":
        return {"accepted": False, "reason": s.status, "questions": [], "transcribed": False}
    cfg, consent = s.config or {}, s.consent or {}
    if s.mode == "live" and not consent.get("live_assistance"):
        raise PolicyBlocked("live assistance was not permitted for this session", code="consent_required")
    if cfg.get("capture_source") not in ("microphone", "meeting_audio"):
        raise PolicyBlocked("audio capture was not switched on for this session", code="capture_not_enabled")
    if opts.source == "meeting_audio" and (cfg.get("capture_source") != "meeting_audio" or not consent.get("other_participants_audio")):
        raise PolicyBlocked("other participants' audio may not be processed in this session", code="participant_consent_required")
    try:
        clip = sp.Audio.from_wav(wav)
    except sp.SpeechError as e:
        raise Unprocessable(e.detail or "unreadable audio", code="bad_audio") from e
    vad = sp.voice_activity(clip)
    activity = {"speech": vad.speech, "speech_ms": vad.speech_ms, "audio_ms": clip.duration_ms, "snr_db": vad.snr_db,
                "trailing_silence_ms": clip.duration_ms - vad.segments[-1][1] if vad.segments else clip.duration_ms}
    if not vad.speech:  # silence and background noise are never sent to an engine
        return {"accepted": True, "transcribed": False, "reason": "no_speech", "activity": activity, "questions": [], "text": "",
                "boundary": utterance_boundary("", activity["trailing_silence_ms"])}
    try:
        rec = await stt.recognise(ctx, sp.trim_to_speech(clip, vad), language=opts.spoken_language or cfg.get("spoken_language") or "en-IN",
                                  only=opts.engine)
    except PolicyBlocked as e:
        if e.code != "agent_disabled":
            raise
        rec = {"transcribed": False, "reason": "capability_disabled", "attempts": [], "excluded": [], "text": ""}
    server_ms = (time.perf_counter() - t0) * 1000.0
    out: dict[str, Any] = {"accepted": True, "transcribed": rec["transcribed"], "activity": activity, "engine": rec.get("engine"),
                           "evidence": rec.get("evidence"), "attempts": rec["attempts"], "excluded": rec["excluded"],
                           "failed_over": bool(rec.get("failed_over")), "server_ms": round(server_ms, 1), "questions": [], "text": ""}
    if not rec["transcribed"]:
        out |= {"reason": rec.get("reason"), "fallback": "Type or paste the question: typed input needs no speech engine."}
        return out
    _record_latency(s, "transcription", float(rec.get("latency_ms") or 0.0))
    if opts.speech_started_ms is not None and opts.client_sent_ms is not None:
        _record_latency(s, "partial_transcript", max(0.0, opts.client_sent_ms - opts.speech_started_ms) + server_ms)
    boundary = utterance_boundary(rec["text"], activity["trailing_silence_ms"])
    final = boundary["final"] if opts.final is None else opts.final
    out |= {"text": rec["text"], "interim": rec["interim"], "segments": rec["segments"], "speakers": rec.get("speakers", []),
            "recognised": rec.get("recognised"), "boundary": boundary | {"final": final, "decided_by": "pause" if opts.final is None else "client"},
            "stt_corrections": rec["corrections"]}
    if rec["text"].strip():
        fed = await ingest(ctx, session_id, IngestIn(text=rec["text"][:4000], final=final, source=opts.source))
        out |= {"questions": fed["questions"], "detection_ms": fed.get("detection_ms"), "corrections": fed.get("corrections", [])}
    return out


class AskIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    format: str | None = None
    persona: Literal["engineer", "architect", "delivery", "executive"] | None = None
    language: Literal["en", "hi", "mr", "hinglish"] | None = None
    action: Literal["answer", "regenerate", "simplify", "expand"] = "answer"


def _apply_action(fmt: str | None, action: str) -> str | None:
    if action == "simplify":
        return "short_60_75" if fmt not in ("short_30_40", "short_60_75") else "short_30_40"
    if action == "expand":
        return "technical_deep_dive" if fmt in ("detailed", "technical_deep_dive", None) else "detailed"
    return fmt


async def _snippets(ctx: Ctx, application_id: uuid.UUID, query: str) -> list[dict[str, Any]]:
    """JD and resume excerpts for this application, fetched on a separate connection so retrieval can run concurrently."""
    async with session_scope() as db:
        c2 = Ctx(db=db, tenant_id=ctx.tenant_id, user_id=ctx.user_id, role=ctx.role, actor_type=ctx.actor_type, actor_id=ctx.actor_id, session_kind=ctx.session_kind,
                 correlation_id=ctx.correlation_id)
        return await retrieval.search(c2, query, application_id=application_id, owner_types=["jd", "resume"], k=4)


async def _material_parallel(ctx: Ctx) -> tuple[list[PFact], list[CaseDoc], dict[str, str], str, list[str]]:
    async with session_scope() as db:
        c2 = Ctx(db=db, tenant_id=ctx.tenant_id, user_id=ctx.user_id, role=ctx.role, actor_type=ctx.actor_type, actor_id=ctx.actor_id, session_kind=ctx.session_kind,
                 correlation_id=ctx.correlation_id)
        return (*await material(c2), await confidential_terms(c2))


async def confidential_terms(ctx: Ctx) -> list[str]:
    """Strings that must not appear in an answer or in anything sent to a model provider: customers whose
    identity was not cleared, terms marked internal on a case, the title and customer of a confidential case,
    and the statements of confidential facts."""
    terms: list[str] = []
    for p in await profile.list_projects(ctx):
        terms += [str(t) for t in (p.internal_terms or []) if t]
        if p.customer_name and (not p.customer_identity_cleared or p.confidentiality == "confidential"):
            terms.append(p.customer_name)
        if p.confidentiality == "confidential":
            terms.append(p.title)
    rows = await ctx.db.execute(scoped(ctx, m.CareerFact).where(m.CareerFact.confidentiality == "confidential"))
    terms += [f.statement for f in rows.scalars() if f.statement]
    return sorted({t.strip() for t in terms if t and len(t.strip()) >= 3}, key=len, reverse=True)


POLISH_DEADLINE_S = 3.0  # a re-wording that takes longer than this is abandoned: the composed answer is already there


def _scrub(a: Answer, terms: list[str]) -> int:
    """Last line of defence: replace any confidential term that reached an answer. Returns how many were replaced."""
    import re

    n = 0
    for t in terms:
        pat = re.compile(re.escape(t), re.IGNORECASE)
        for field_name in ("text", "expanded", "diagram"):
            new, k = pat.subn("[redacted]", getattr(a, field_name))
            if k:
                setattr(a, field_name, new)
                n += k
        pts = []
        for pt in a.talking_points:
            new, k = pat.subn("[redacted]", pt)
            n += k
            pts.append(new)
        a.talking_points = pts
    return n


async def _polish(ctx: Ctx, det: listening.Detected, a: Answer, facts: list[PFact], cases: list[CaseDoc], terms: list[str]) -> dict[str, Any]:
    """Optional re-wording of a composed answer by a model.

    The composed answer stands unless a permitted provider answered in time and its text passed every check:
    no personal claim that is not in the verified material, no confidential term, not empty and not much longer
    than the format allows. A provider outage therefore changes nothing the candidate relies on."""
    from . import gateway as gw

    if a.needs_clarification or not a.text.strip():
        return {"used": False, "reason": "nothing_to_reword"}
    shown = "\n".join(f"- {f.statement}" for f in facts[:40])
    try:
        out = await gw.model_call(ctx, "answer_generation", "answer.polish",
                                  {"question": det.resolved_text, "facts": shown, "draft": a.text, "format": a.format},
                                  sensitive=True, confidential_terms=terms, deadline_s=POLISH_DEADLINE_S)
    except PolicyBlocked:
        return {"used": False, "reason": "capability_disabled"}
    info = out.public() | {"excluded": out.excluded}
    if not out.used:
        return info
    text = out.text.strip()
    review = answering.review_draft(text, facts, cases)
    low = text.lower()
    problems = [*(["unsupported_claims"] if not review["ok"] else []), *(["confidential_term"] if any(t.lower() in low for t in terms) else []),
                *(["empty"] if not text else []), *(["too_long"] if a.word_limits[1] and len(text.split()) > a.word_limits[1] * 1.25 else [])]
    if problems:
        return info | {"used": False, "reason": "rewrite_rejected", "rejected_because": problems,
                       "removed_claims": len(review["removed"])}
    a.text, a.word_count = text, len(text.split())
    a.within_limits = not a.word_limits[1] or a.word_limits[0] <= a.word_count <= a.word_limits[1]
    return info


async def prepare_answers(ctx: Ctx, session_id: uuid.UUID, body: AskIn) -> tuple[m.InterviewSession, int, list[Answer], dict[str, float]]:
    """Detect the question(s) in ``body.text`` and compose a grounded answer for each."""
    t0 = time.perf_counter()
    s = await _session(ctx, session_id, lock=True)
    if s.status != "active":
        raise Conflict(f"the session is {s.status}; resume it to continue", code=f"session_{s.status}")
    cfg = s.config or {}
    gen = await _bump(ctx, s.id)  # supersedes any stream still running for an older question
    await _set_active(ctx, s)
    state = await _load_state(ctx, s)
    found = listening.detect_questions(body.text, state)
    if not found:
        found = [listening.Detected(text=body.text, resolved_text=body.text, kind="implied", category="general",
                                    needs_clarification=True, clarification="I did not find a question in that. What would you like answered?")]
    t_detect = time.perf_counter()
    (facts, cases, hr, mrev, terms), snippets = await asyncio.gather(_material_parallel(ctx), _snippets(ctx, s.application_id, found[0].resolved_text))
    t_retrieve = time.perf_counter()
    from .runs import agent_settings

    settings = await agent_settings(ctx, "answer_generation")
    reword = bool(settings["enabled"] and settings["use_model"])
    persona = body.persona or cfg.get("persona") or "architect"
    language = body.language or cfg.get("language") or "en"
    fmt = _apply_action(body.format or cfg.get("answer_format"), body.action)
    r = redis_client()
    answers: list[Answer] = []
    for det in found:
        ck = _k("ans", ctx.tenant_id, ctx.user_id, s.application_id,
                hashlib.sha256(f"{det.resolved_text}|{fmt}|{persona}|{language}|{state.last_case_id}|{mrev}".encode()).hexdigest()[:32])
        cached = None if body.action == "regenerate" or det.kind == "follow_up" else _unseal(await r.get(ck), ck)
        if cached:
            # the cache holds the composed answer only; the question as asked comes from this request
            a = Answer.model_validate(cached | {"question": det.text, "resolved_question": det.resolved_text})
        else:
            a = answering.compose(det, facts=facts, cases=cases, fmt=fmt, persona=persona, language=language, state=state, hr_answers=hr)
            for sn in snippets[:2]:
                if sn["similarity"] > 0.12 or sn["keyword_rank"] > 0.01:
                    a.evidence.append({"type": sn["owner_type"], "id": sn["owner_id"], "excerpt": sn["content"][:240]})
            if not a.needs_clarification and not a.removed_claims:
                await r.setex(ck, ANSWER_CACHE_TTL_S, _seal(a.model_dump(mode="json") | {"question": "", "resolved_question": ""}, ck))
        a.model = await _polish(ctx, det, a, facts, cases, terms) if reword else {"used": False, "reason": "model_not_enabled_for_capability"}
        scrubbed = _scrub(a, terms)
        if scrubbed:
            a.model["confidential_terms_removed"] = scrubbed
        answers.append(a)
        if not a.needs_clarification:
            listening.update_state(state, det, answer_points=a.talking_points, answer_text=a.text, fmt=a.format,
                                   case_id=(a.case or {}).get("id") if a.source == "verified_case" else None,
                                   open_issue=a.uncertainty if a.source in ("hypothetical", "none") else None)
            await _remember(ctx, s, state.turn_no, {"question": det.text, "resolved": det.resolved_text, "answer": a.text,
                                                    "format": a.format, "source": a.source})
    await _save_state(ctx, s, state)
    timings = {"detection": (t_detect - t0) * 1000.0, "retrieval": (t_retrieve - t_detect) * 1000.0,
               "compose": (time.perf_counter() - t_retrieve) * 1000.0}
    met = dict(s.metrics or {})
    met["questions"] = int(met.get("questions", 0)) + len(found)
    met["answers"] = int(met.get("answers", 0)) + len(answers)
    s.metrics = met
    return s, gen, answers, timings


async def ask(ctx: Ctx, session_id: uuid.UUID, body: AskIn) -> dict[str, Any]:
    """Non-streaming answer(s) for a typed or pasted question."""
    t0 = time.perf_counter()
    async with agent_run(ctx, "answer_generation", input={"session_id": str(session_id), "chars": len(body.text)}) as run:
        s, gen, answers, timings = await prepare_answers(ctx, session_id, body)
        total = (time.perf_counter() - t0) * 1000.0
        for name, v in (("detection", timings["detection"]), ("first_token", timings["detection"] + timings["retrieval"] + timings["compose"]),
                        ("concise", total), ("expanded", total)):
            _record_latency(s, name, v)
        run.output = {"answers": len(answers), "sources": [a.source for a in answers], "removed_claims": sum(len(a.removed_claims) for a in answers),
                      "model": [{k: a.model.get(k) for k in ("used", "provider", "reason", "evidence")} for a in answers]}
        if any(a.model.get("used") for a in answers):
            run.engine, run.provider_name = "model", next(a.model.get("provider") for a in answers if a.model.get("used"))
        run.evidence = [e for a in answers for e in a.evidence if e.get("type") in ("case", "fact")][:8]
        run.decision = "answers composed from verified material and sourced general knowledge"
    state = await _load_state(ctx, s)
    return {"session_id": str(s.id), "application_id": str(s.application_id), "turn_no": state.turn_no, "generation": gen,
            "answers": [a.model_dump() for a in answers], "context": state.summary(), "timings_ms": {k: round(v, 1) for k, v in timings.items()},
            "total_ms": round(total, 1)}


async def stream(tenant_id: uuid.UUID, user_id: uuid.UUID, session_id: uuid.UUID, application_id: uuid.UUID, gen: int, answers: list[Answer],
                 started: float, turn_no: int, *, pace_s: float = 0.0) -> AsyncIterator[dict[str, Any]]:
    """Yield answer events while this stream is still the current one for its session.

    The stream stops as soon as a newer question, a pause, a stop or a switch to another application
    supersedes it, so a stale answer is never delivered as current.
    """
    seq = 0
    marks: dict[str, float] = {}
    cancelled = False
    for ai, a in enumerate(answers):
        for ev in answering.stream_events(a):
            if await _gen(tenant_id, user_id, session_id) != gen:
                cancelled = True
                break
            now = (time.perf_counter() - started) * 1000.0
            if ev["type"] == "talking_point" and "first_token" not in marks:
                marks["first_token"] = now
            if ev["type"] == "summary" and "concise" not in marks:
                marks["concise"] = now
            seq += 1
            yield {**ev, "seq": seq, "answer_index": ai, "turn_no": turn_no, "generation": gen, "application_id": str(application_id),
                   "session_id": str(session_id), "question": a.question if ev["type"] in ("talking_point", "summary") and ev.get("index", 0) == 0 else None,
                   "t_ms": round(now, 1)}
            if pace_s:
                await asyncio.sleep(pace_s)
        if cancelled:
            break
    marks["expanded"] = (time.perf_counter() - started) * 1000.0
    seq += 1
    if cancelled:
        yield {"type": "cancelled", "seq": seq, "turn_no": turn_no, "generation": gen, "application_id": str(application_id),
               "session_id": str(session_id), "reason": "superseded"}
        return
    try:
        async with session_scope() as db:
            srow = (await db.execute(select(m.InterviewSession).where(m.InterviewSession.id == session_id,
                                                                      m.InterviewSession.tenant_id == tenant_id).with_for_update())).scalar_one_or_none()
            if srow is not None:
                for name in ("first_token", "concise", "expanded"):
                    if name in marks:
                        _record_latency(srow, name, marks[name])
    except Exception as e:  # noqa: BLE001 - metrics must never break a finished answer
        log.warning("interview.metrics_failed", error=type(e).__name__)
    yield {"type": "end", "seq": seq, "turn_no": turn_no, "generation": gen, "application_id": str(application_id), "session_id": str(session_id),
           "latency_ms": {k: round(v, 1) for k, v in marks.items()}, "targets_ms": LATENCY_TARGETS_MS,
           "misses": [k for k, v in marks.items() if v > LATENCY_TARGETS_MS.get(k, 1e12)]}


def sse(event: dict[str, Any]) -> str:
    return f"id: {event.get('seq', 0)}\nevent: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


async def review_draft(ctx: Ctx, draft: str) -> dict[str, Any]:
    facts, cases, _hr, _rev = await material(ctx)
    res = answering.review_draft(draft, facts, cases)
    if not res["ok"]:
        await audit(ctx, "answer_draft.claims_blocked", "user", ctx.user_id, {"removed": len(res["removed"])})
    return res


async def compare(ctx: Ctx, application_id: uuid.UUID, question: str, formats: list[str], persona: str | None = None) -> list[dict[str, Any]]:
    app = await owned(ctx, m.Application, application_id, what="application")
    job = await owned(ctx, m.Job, app.job_id, what="job")
    facts, cases, _hr, _rev = await material(ctx)
    bad = [f for f in formats if f not in answering.FORMATS]
    if bad:
        raise Unprocessable(f"unknown formats: {', '.join(bad)}")
    return answering.compare_formats(question, facts=facts, cases=cases, formats=formats, persona=persona or _persona_for(job))


# ----------------------------------------------------------------------------- mock interviews

_ROUND_CATS = {"technical": ["high_priority", "advanced_technical", "troubleshooting", "scenario"], "leadership": ["leadership", "scenario", "behavioral"],
               "behavioral": ["behavioral", "leadership"], "hr": ["hr", "behavioral"], "executive": ["executive", "scenario", "leadership"],
               "mixed": ["high_priority", "advanced_technical", "scenario", "leadership", "behavioral", "troubleshooting", "executive", "hr"]}


async def _mock_state(ctx: Ctx, s: m.InterviewSession) -> dict[str, Any]:
    data = _unseal(await redis_client().get(_k("sess", ctx.tenant_id, ctx.user_id, s.id, "mock")), s.id)
    return data or {"asked": [], "current": None, "elapsed_s": 0.0, "probes": [], "index": 0}


async def _save_mock(ctx: Ctx, s: m.InterviewSession, st: dict[str, Any]) -> None:
    await redis_client().setex(_k("sess", ctx.tenant_id, ctx.user_id, s.id, "mock"), SESSION_TTL_S, _seal(st, s.id))


def _elapsed(s: m.InterviewSession, st: dict[str, Any]) -> float:
    if (s.config or {}).get("clock") == "reported":
        return float(st.get("elapsed_s", 0.0))
    return max(float(st.get("elapsed_s", 0.0)), (utcnow() - s.started_at).total_seconds() if s.started_at else 0.0)


async def mock_next(ctx: Ctx, session_id: uuid.UUID) -> dict[str, Any]:
    """The interviewer's next question, or the end of the round when the time is used up."""
    s = await _session(ctx, session_id, lock=True)
    if s.mode != "mock":
        raise Conflict("this is not a mock interview session", code="not_mock")
    if s.status != "active":
        return {"done": False, "paused": s.status == "paused", "status": s.status, "question": None}
    cfg = s.config or {}
    st = await _mock_state(ctx, s)
    budget = float(cfg.get("round_minutes", 30)) * 60.0
    elapsed = _elapsed(s, st)
    if elapsed >= budget:
        return {"done": True, "reason": "time", "elapsed_s": round(elapsed, 1), "asked": len(st["asked"])}
    if st.get("current") and not st["current"].get("answered"):
        cur = st["current"]
        return {"done": False, "question": cur, "elapsed_s": round(elapsed, 1), "remaining_s": round(budget - elapsed, 1), "repeat": True}
    cats = _ROUND_CATS.get(cfg.get("round_type", "mixed"), _ROUND_CATS["mixed"])
    rows = (await ctx.db.execute(scoped(ctx, m.Question).where(m.Question.application_id == s.application_id, m.Question.stale.is_(False),
                                                               m.Question.category.in_(cats)))).scalars().all()
    if not rows:
        await build_library(ctx, s.application_id, batch=250)
        rows = (await ctx.db.execute(scoped(ctx, m.Question).where(m.Question.application_id == s.application_id, m.Question.stale.is_(False),
                                                                   m.Question.category.in_(cats)))).scalars().all()
    asked = set(st["asked"])
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    # rotate through the round's categories so a round is not all one kind of question
    pool = sorted([r for r in rows if str(r.id) not in asked], key=lambda r: (rank.get(r.priority, 9), cats.index(r.category), r.text))
    if not pool:
        return {"done": True, "reason": "no_more_questions", "elapsed_s": round(elapsed, 1), "asked": len(st["asked"])}
    want = cats[len(st["asked"]) % len(cats)]
    pick = next((r for r in pool if r.category == want), pool[0])
    st["index"] = int(st.get("index", 0)) + 1
    st["current"] = {"question_id": str(pick.id), "text": pick.text, "category": pick.category, "topic": pick.topic, "kind": "question",
                     "index": st["index"], "time_limit_s": int(cfg.get("question_seconds", 150)), "answered": False,
                     "label": "Predicted question - practice material"}
    st["asked"].append(str(pick.id))
    await _save_mock(ctx, s, st)
    return {"done": False, "question": st["current"], "elapsed_s": round(elapsed, 1), "remaining_s": round(budget - elapsed, 1),
            "interviewer": {"seniority": cfg.get("interviewer_seniority"), "round_type": cfg.get("round_type")}}


class MockAnswerIn(BaseModel):
    answer: str = Field(default="", max_length=12_000)
    duration_s: float | None = Field(default=None, ge=0, le=3600)
    skipped: bool = False


async def mock_answer(ctx: Ctx, session_id: uuid.UUID, body: MockAnswerIn) -> dict[str, Any]:
    """Score the candidate's answer to the current mock question and return the interviewer's reaction."""
    s = await _session(ctx, session_id, lock=True)
    if s.mode != "mock":
        raise Conflict("this is not a mock interview session", code="not_mock")
    if s.status != "active":
        return {"accepted": False, "reason": s.status}
    st = await _mock_state(ctx, s)
    cur = st.get("current")
    if not cur or cur.get("answered"):
        raise Conflict("there is no open question; ask for the next one", code="no_open_question")
    cfg = s.config or {}
    qrow = (await ctx.db.execute(scoped(ctx, m.Question).where(m.Question.id == uuid.UUID(cur["question_id"])))).scalar_one_or_none()
    kkey = qb.TOPIC_MAP.get(cur["topic"], ((), None))[1]
    personal = cur["category"] in qb.PERSONAL_CATEGORIES or (qrow is not None and bool((qrow.example or {}).get("kind")) and cur["category"] == "behavioral")
    facts, cases, _hr, _rev = await material(ctx)
    answer_text = "" if body.skipped else body.answer
    claims = answering.review_draft(answer_text, facts, cases) if answer_text.strip() else {"ok": True, "removed": []}
    ev = evaluation.evaluate_answer(question=cur["text"], answer=answer_text, category=cur["category"],
                                    expected_keywords=list(qrow.keywords or []) if qrow is not None and cur["kind"] == "question" else [],
                                    knowledge_key=kkey, duration_s=body.duration_s, personal=personal)
    state = await _load_state(ctx, s)
    contradictions = listening.find_contradictions(state, answer_text) if answer_text else []
    for k, v in listening.extract_claims(answer_text).items():
        state.claims.setdefault(k, v)
    state.turn_no += 1
    await _save_state(ctx, s, state)
    used = float(body.duration_s) if body.duration_s is not None else ev.metrics.get("seconds", 0.0)
    st["elapsed_s"] = float(st.get("elapsed_s", 0.0)) + used + 8.0  # a short allowance for the interviewer asking
    record = {"index": cur["index"], "question_id": cur["question_id"], "kind": cur["kind"], "category": cur["category"], "topic": cur["topic"],
              "knowledge_key": kkey, "eval": ev.model_dump(), "unsupported_claims": len(claims["removed"]), "contradictions": len(contradictions)}
    met = dict(s.metrics or {})
    met["evals"] = [*met.get("evals", []), record][-400:]
    met["turns"] = int(met.get("turns", 0)) + 1
    s.metrics = met
    await _remember(ctx, s, cur["index"], {"question": cur["text"], "answer": answer_text, "overall": ev.overall})
    cur["answered"] = True
    nxt = None
    budget = float(cfg.get("round_minutes", 30)) * 60.0
    if cfg.get("probing", True) and cur["kind"] == "question" and not body.skipped and _elapsed(s, st) < budget:
        p = evaluation.probe(category=cur["category"], missing=ev.missing, follow_ups=list(qrow.follow_ups or []) if qrow is not None else [],
                             knowledge_key=kkey, seniority=cfg.get("interviewer_seniority", "senior"), asked=set(st.get("probes", [])))
        if p:
            st["probes"] = [*st.get("probes", []), p][-100:]
            st["index"] = int(st.get("index", 0)) + 1
            nxt = {"question_id": cur["question_id"], "text": p, "category": cur["category"], "topic": cur["topic"], "kind": "probe",
                   "index": st["index"], "time_limit_s": int(cfg.get("question_seconds", 150)), "answered": False,
                   "label": "Follow-up from the mock interviewer"}
    st["current"] = nxt
    await _save_mock(ctx, s, st)
    if qrow is not None and cur["kind"] == "question":
        qrow.practice_status = "confident" if ev.overall >= 80 else "practising" if ev.overall >= 60 else "needs_work"
    return {"accepted": True, "evaluation": {"overall": ev.overall, "scores": ev.scores, "covered": ev.covered, "missing": ev.missing,
                                             "notes": ev.notes, "metrics": ev.metrics},
            "unsupported_claims": claims["removed"], "contradictions": contradictions, "follow_up": nxt,
            "elapsed_s": round(_elapsed(s, st), 1), "remaining_s": round(max(0.0, budget - _elapsed(s, st)), 1)}


# ----------------------------------------------------------------------------- feedback and practice


async def finish_session(ctx: Ctx, session_id: uuid.UUID) -> dict[str, Any]:
    """End a session. A mock session produces a scored coaching report and a practice plan."""
    s = await _session(ctx, session_id, lock=True)
    existing = (await ctx.db.execute(scoped(ctx, m.Feedback).where(m.Feedback.session_id == s.id))).scalar_one_or_none()
    if existing is not None:
        return feedback_view(existing)
    evals = list((s.metrics or {}).get("evals", []))
    await _bump(ctx, s.id)
    s.status, s.ended_at = "ended", utcnow()
    await _purge_session_keys(ctx, s.id)
    if s.mode != "mock" or not evals:
        await audit(ctx, "interview_session.stop", "interview_session", s.id, {"mode": s.mode})
        return {"session": session_view(s), "feedback": None, "latency": latency_report(s)}
    async with agent_run(ctx, "performance_evaluation", input={"session_id": str(s.id), "answers": len(evals)}, application_id=s.application_id) as run:
        report = evaluation.build_report(evals, mode=s.mode, config=s.config)
        qids = [uuid.UUID(e["question_id"]) for e in evals if e.get("question_id")]
        qtext = {str(q.id): q for q in (await ctx.db.execute(scoped(ctx, m.Question).where(m.Question.id.in_(qids)))).scalars()} if qids else {}
        questions = [{"index": e["index"], "text": qtext[e["question_id"]].text, "topic": e.get("topic"), "question_id": e["question_id"]}
                     for e in evals if e.get("kind") == "question" and e.get("question_id") in qtext]
        today = utcnow().date()
        plan = evaluation.build_plan(report, today=today, questions=questions)
        fb = m.Feedback(tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=s.application_id, session_id=s.id,
                        overall=report["overall"], scores=report["scores"], evidence=report["evidence"],
                        missing_topics=report["missing_topics"], report={k: v for k, v in report.items() if k != "evidence"}, plan=plan)
        ctx.db.add(fb)
        await ctx.db.flush()
        rows = [{"tenant_id": ctx.tenant_id, "user_id": ctx.user_id, "application_id": s.application_id, "feedback_id": fb.id,
                 "question_id": uuid.UUID(it["question_id"]) if it.get("question_id") else None, "kind": it["kind"], "topic": str(it["topic"])[:80],
                 "prompt": it["prompt"], "due_on": datetime.fromisoformat(it["due_on"]).date(), "interval_days": it["interval_days"],
                 "ease": it["ease"], "repetitions": 0, "last_score": it.get("last_score"), "status": "due", "position": pos}
                for pos, it in enumerate(plan["items"])]
        if rows:
            await ctx.db.execute(pg_insert(m.PracticeItem).values(rows))
        run.output = {"overall": report["overall"], "readiness": report["readiness"], "practice_items": len(rows)}
        run.evidence = [{"answers_scored": report["answered"]}]
        run.decision = "scored from the answers given; indicators only"
    await audit(ctx, "feedback.created", "feedback", fb.id, {"session_id": str(s.id), "overall": fb.overall})
    await notify(ctx, "feedback_ready", "Your mock interview report is ready", f"Overall {fb.overall:.0f}/100 - {report['readiness']}.",
                 link=f"/interview/{s.application_id}/feedback/{fb.id}", dedupe_key=f"fb:{fb.id}")
    return feedback_view(fb)


def feedback_view(fb: m.Feedback) -> dict[str, Any]:
    return {"id": str(fb.id), "application_id": str(fb.application_id), "session_id": str(fb.session_id) if fb.session_id else None,
            "overall": fb.overall, "scores": fb.scores, "missing_topics": fb.missing_topics, "report": fb.report, "evidence": fb.evidence,
            "plan": fb.plan, "created_at": fb.created_at.isoformat() if fb.created_at else None}


async def list_feedback(ctx: Ctx, application_id: uuid.UUID) -> list[dict[str, Any]]:
    await owned(ctx, m.Application, application_id, what="application")  # somebody else's id is "not found", not an empty list
    rows = (await ctx.db.execute(scoped(ctx, m.Feedback).where(m.Feedback.application_id == application_id)
                                 .order_by(m.Feedback.created_at))).scalars().all()
    return [feedback_view(r) for r in rows]


async def list_practice(ctx: Ctx, application_id: uuid.UUID | None = None, *, due_only: bool = False, today: Any = None) -> list[dict[str, Any]]:
    stmt = scoped(ctx, m.PracticeItem)
    if application_id:
        stmt = stmt.where(m.PracticeItem.application_id == application_id)
    if due_only:
        stmt = stmt.where(m.PracticeItem.due_on <= (today or utcnow().date()), m.PracticeItem.status == "due")
    rows = (await ctx.db.execute(stmt.order_by(m.PracticeItem.due_on, m.PracticeItem.created_at, m.PracticeItem.position, m.PracticeItem.id).limit(500))).scalars().all()
    return [practice_view(p) for p in rows]


def practice_view(p: m.PracticeItem) -> dict[str, Any]:
    return {"id": str(p.id), "application_id": str(p.application_id), "question_id": str(p.question_id) if p.question_id else None,
            "kind": p.kind, "topic": p.topic, "prompt": p.prompt, "due_on": p.due_on.isoformat(), "interval_days": p.interval_days,
            "ease": p.ease, "repetitions": p.repetitions, "last_score": p.last_score, "status": p.status}


class PracticeAttempt(BaseModel):
    answer: str | None = Field(default=None, max_length=12_000)
    self_score: float | None = Field(default=None, ge=0, le=100)
    duration_s: float | None = Field(default=None, ge=0, le=3600)


async def attempt_practice(ctx: Ctx, item_id: uuid.UUID, body: PracticeAttempt) -> dict[str, Any]:
    """Record a practice attempt and schedule the next review (spaced repetition). The answer text is not stored."""
    p = await owned(ctx, m.PracticeItem, item_id, lock=True, what="practice item")
    ev = None
    if body.answer and body.answer.strip():
        kkey = qb.TOPIC_MAP.get(p.topic, ((), None))[1] if p.kind != "drill" else None
        qrow = await owned(ctx, m.Question, p.question_id, what="question") if p.question_id else None
        ev = evaluation.evaluate_answer(question=p.prompt, answer=body.answer, category=qrow.category if qrow else "technical",
                                        expected_keywords=list(qrow.keywords or []) if qrow else [], knowledge_key=kkey,
                                        duration_s=body.duration_s, personal=bool(qrow and qrow.category in qb.PERSONAL_CATEGORIES))
        score = ev.overall
    elif body.self_score is not None:
        score = body.self_score
    else:
        raise Unprocessable("give an answer to score or a self-assessed score")
    nxt = evaluation.reschedule(interval_days=p.interval_days, ease=p.ease, repetitions=p.repetitions, score=score, today=utcnow().date())
    p.interval_days, p.ease, p.repetitions, p.due_on, p.status, p.last_score = (nxt["interval_days"], nxt["ease"], nxt["repetitions"], nxt["due_on"],
                                                                               nxt["status"], score)
    return {"item": practice_view(p), "score": score, "scored_by": "evaluator" if ev else "self",
            "evaluation": {"scores": ev.scores, "missing": ev.missing, "notes": ev.notes} if ev else None}


async def readiness(ctx: Ctx, application_id: uuid.UUID) -> dict[str, Any]:
    await owned(ctx, m.Application, application_id, what="application")
    fbs = (await ctx.db.execute(scoped(ctx, m.Feedback).where(m.Feedback.application_id == application_id).order_by(m.Feedback.created_at))).scalars().all()
    lib = dict((await ctx.db.execute(select(m.Question.practice_status, func.count()).where(
        m.Question.application_id == application_id, m.Question.tenant_id == ctx.tenant_id, m.Question.stale.is_(False))
        .group_by(m.Question.practice_status))).all())
    due = (await ctx.db.execute(select(func.count()).select_from(m.PracticeItem).where(
        m.PracticeItem.application_id == application_id, m.PracticeItem.tenant_id == ctx.tenant_id, m.PracticeItem.status == "due",
        m.PracticeItem.due_on <= utcnow().date()))).scalar_one()
    rep = evaluation.readiness([{"overall": f.overall} for f in fbs], {k: int(v) for k, v in lib.items()})
    return {**rep, "practice_due_today": int(due), "label": "Practice indicator, not a prediction of the interview outcome"}


async def purge_application_data(ctx: Ctx, application_id: uuid.UUID) -> dict[str, int]:
    """Remove derived interview data for an application (index, cached answers)."""
    n = await retrieval.purge_application(ctx, application_id)
    r = redis_client()
    keys = [k async for k in r.scan_iter(match=_k("ans", ctx.tenant_id, ctx.user_id, application_id, "*"), count=200)]
    if keys:
        await r.delete(*keys)
    return {"embeddings": n, "cached_answers": len(keys)}


_ = (EmailClass, Forbidden)  # re-exported for callers that match on these
