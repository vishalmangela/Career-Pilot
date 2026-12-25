"""Applications: state machine, packages, questionnaires, bound approvals, idempotent submission and
reconciliation of uncertain results."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from cp_connectors.submission import FilePart, SandboxAtsConnector, SubmissionConnector, SubmissionPayload
from cp_contracts import (
    KANBAN_ORDER,
    OUTREACH_STOP,
    POST_SUBMISSION,
    ActionType,
    ApprovalStatus,
    AppStatus,
    EvidenceLabel,
    Role,
    SubmissionMode,
    Topic,
    can_transition,
)
from cp_policies import approvals as approval_rules
from cp_policies.approvals import Binding, FileBinding
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, emit, notify, owned, scoped, storage, utcnow
from ..errors import Conflict, Forbidden, NotFound, PolicyBlocked, Unprocessable
from ..security import content_hash, decrypt_json, encrypt_json
from . import guard, jobs, profile, studio
from .runs import agent_run

APPROVAL_TTL_HOURS = 72
OPEN_ATTEMPT = ("pending", "dispatched", "uncertain", "confirmed")
RECONCILE_BACKOFF_S = [30, 120, 600, 1800, 7200]

SENSITIVE_Q = re.compile(r"disab|gender|caste|religio|ethnic|race\b|veteran|crimin|convict|health|medical|pregnan|marital|"
                         r"date of birth|\bage\b|sexual|politic|union", re.I)
WORKAUTH_Q = re.compile(r"work.?authori[sz]|visa|sponsor|citizen|right to work|work permit|legally (?:allowed|entitled)", re.I)
COMP_Q = re.compile(r"\bctc\b|salary|compensation|expected pay|remuneration|package|day rate", re.I)
LEGAL_Q = re.compile(r"non.?compete|non.?solicit|\bbond\b|agree(?:ment)?|declar|certif(?:y|ication that)|consent|"
                     r"terms and conditions|background (?:check|verification)|undertak|indemn|liab", re.I)
ASSESS_Q = re.compile(r"assessment|assignment|coding (?:test|challenge)|case study|take.?home|aptitude|psychometric|"
                      r"\btest\b", re.I)


# ----------------------------------------------------------------------------- connectors

_connector_factories: dict[str, Any] = {}


def register_connector(key: str, factory: Any) -> None:
    _connector_factories[key] = factory


def get_connector(key: str | None) -> SubmissionConnector | None:
    """Resolve a submission connector. Only destinations with authorised automated submission exist here."""
    if key in _connector_factories:
        return _connector_factories[key]()
    if key == "sandbox_ats":
        return SandboxAtsConnector(get_settings().sandbox_url)
    return None


def default_connector_key(job: m.Job) -> str:
    return "sandbox_ats" if job.source_key == "sandbox_ats" else "manual"


# ----------------------------------------------------------------------------- application & state machine


async def ensure_application(ctx: Ctx, job_id: uuid.UUID) -> tuple[m.Application, bool]:
    """Create the application for a job, or return the existing one (one application per job and user)."""
    job = await owned(ctx, m.Job, job_id, what="job")
    stmt = (pg_insert(m.Application)
            .values(tenant_id=ctx.tenant_id, user_id=ctx.user_id, job_id=job.id, employer_id=job.employer_id,
                    status=AppStatus.DISCOVERED, submission_mode=SubmissionMode.APPROVAL,
                    connector_key=default_connector_key(job))
            .on_conflict_do_nothing(index_elements=["tenant_id", "user_id", "job_id"]).returning(m.Application.id))
    new_id = (await ctx.db.execute(stmt)).scalar_one_or_none()
    app = (await ctx.db.execute(scoped(ctx, m.Application).where(m.Application.job_id == job.id).with_for_update())).scalar_one()
    if new_id is not None:
        ctx.db.add(m.ApplicationEvent(tenant_id=ctx.tenant_id, application_id=app.id, kind="created", to_status=app.status,
                                      created_at=utcnow(), actor=ctx.actor, correlation_id=ctx.correlation_id, detail={"job_id": str(job.id)}))
        await audit(ctx, "application.created", "application", app.id, {"job_id": str(job.id)})
        await emit(ctx, Topic.APPLICATION_STATUS, {"application_id": str(app.id), "from": None, "to": app.status,
                                                   "job_id": str(job.id)}, dedupe_key=f"app:{app.id}:created")
        if await jobs.current_match(ctx, job.id) is not None:
            await transition(ctx, app, AppStatus.ANALYZED, reason="job already analysed")
    return app, new_id is not None


async def transition(ctx: Ctx, app: m.Application, to: str, *, reason: str = "", detail: dict[str, Any] | None = None,
                     receipt: m.SubmissionReceipt | None = None) -> m.Application:
    """Validated state change. ``submitted`` needs a receipt or an explicit candidate confirmation."""
    to = AppStatus(to).value
    if app.status == to and to not in (AppStatus.SCHEDULED, AppStatus.RESUME_GENERATED):
        return app
    if not can_transition(app.status, to):
        raise Conflict(f"an application cannot move from '{app.status}' to '{to}'", code="invalid_transition",
                       detail={"from": app.status, "to": to})
    if to == AppStatus.SUBMITTED:
        if receipt is None:
            raise PolicyBlocked("'submitted' requires a receipt or an explicit candidate confirmation",
                                code="receipt_required")
        app.submitted_at = app.submitted_at or utcnow()
    prev = app.status
    app.status = to
    app.version += 1
    ctx.db.add(m.ApplicationEvent(tenant_id=ctx.tenant_id, application_id=app.id, kind="status", created_at=utcnow(), from_status=prev,
                                  to_status=to, actor=ctx.actor, correlation_id=ctx.correlation_id,
                                  detail={"reason": reason, **(detail or {})}))
    await ctx.db.flush()
    await emit(ctx, Topic.APPLICATION_STATUS, {"application_id": str(app.id), "from": prev, "to": to,
                                               "job_id": str(app.job_id)}, dedupe_key=f"app:{app.id}:v{app.version}")
    if to in OUTREACH_STOP or to in (AppStatus.RESPONDED, AppStatus.SCREENING, AppStatus.SCHEDULED, AppStatus.INTERVIEWED):
        await cancel_followups(ctx, app.id, reason=f"status:{to}")
    if to in (AppStatus.WITHDRAWN, AppStatus.CLOSED, AppStatus.REJECTED):
        await invalidate_approvals(ctx, app.id, f"application {to}")
    return app


async def advance(ctx: Ctx, app: m.Application, target: str, reason: str = "") -> m.Application:
    """Walk forward through the pre-submission chain to ``target`` (never past ``approved``)."""
    chain = [AppStatus.DISCOVERED, AppStatus.ANALYZED, AppStatus.SHORTLISTED, AppStatus.RESUME_GENERATED,
             AppStatus.REVIEW, AppStatus.APPROVED]
    tgt = AppStatus(target)
    if tgt not in chain or AppStatus(app.status) not in chain:
        return await transition(ctx, app, tgt, reason=reason)
    i, j = chain.index(AppStatus(app.status)), chain.index(tgt)
    for nxt in chain[i + 1:j + 1]:
        await transition(ctx, app, nxt, reason=reason)
    return app


async def cancel_followups(ctx: Ctx, application_id: uuid.UUID, reason: str) -> int:
    res = await ctx.db.execute(
        update(m.FollowUp).where(m.FollowUp.application_id == application_id, m.FollowUp.tenant_id == ctx.tenant_id,
                                 m.FollowUp.status.in_(["scheduled", "drafted", "awaiting_approval"]))
        .values(status="cancelled", cancel_reason=reason[:60]))
    return res.rowcount or 0


async def set_meta(ctx: Ctx, app_id: uuid.UUID, *, notes: str | None = None, priority: str | None = None,
                   recipient: str | None = None, connector_key: str | None = None,
                   submission_mode: str | None = None) -> m.Application:
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    if notes is not None:
        app.notes = notes[:20000]
    if priority is not None:
        if priority not in ("low", "normal", "high"):
            raise Unprocessable("priority must be low, normal or high")
        app.priority = priority
    if submission_mode is not None:
        mode = SubmissionMode(submission_mode)
        if mode == SubmissionMode.POLICY:
            if not await guard.any_policy_permits(ctx, "submit_application"):
                raise PolicyBlocked("policy-based submission needs an enabled policy that explicitly permits it",
                                    code="policy_mode_not_enabled")
        app.submission_mode = mode.value
    binding_changed = False
    if connector_key is not None and connector_key != app.connector_key:
        if connector_key not in ("manual", "email") and get_connector(connector_key) is None:
            raise Unprocessable("no authorised submission connector with that key")
        app.connector_key, binding_changed = connector_key, True
    if recipient is not None and recipient != app.recipient:
        app.recipient, binding_changed = recipient[:320] or None, True
    if binding_changed:
        await invalidate_approvals(ctx, app.id, "recipient or connector changed")
    await ctx.db.flush()
    return app


# ----------------------------------------------------------------------------- reusable answers & questionnaire


class AnswerIn(BaseModel):
    question_key: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9_]+$")
    question_text: str = Field(min_length=1, max_length=1000)
    answer: Any
    always_review: bool = False


def classify_question(key: str, text: str) -> str:
    blob = f"{key.replace('_', ' ')} {text}"
    if ASSESS_Q.search(blob):
        return "assessment"
    if SENSITIVE_Q.search(blob):
        return "sensitive"
    if WORKAUTH_Q.search(blob):
        return "work_authorization"
    if COMP_Q.search(blob):
        return "compensation"
    if LEGAL_Q.search(blob):
        return "legal"
    return "normal"


async def save_answer(ctx: Ctx, body: AnswerIn) -> m.ReusableAnswer:
    sens = classify_question(body.question_key, body.question_text)
    enc = encrypt_json(body.answer, purpose="answers", context=str(ctx.user_id))
    stmt = pg_insert(m.ReusableAnswer).values(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, question_key=body.question_key, question_text=body.question_text,
        answer_enc=enc, sensitivity=sens, always_review=body.always_review or sens in ("sensitive", "legal", "assessment"))
    stmt = stmt.on_conflict_do_update(
        index_elements=["tenant_id", "user_id", "question_key"],
        set_={"question_text": body.question_text, "answer_enc": enc, "sensitivity": sens,
              "always_review": body.always_review or sens in ("sensitive", "legal", "assessment"), "updated_at": func.now()})
    await ctx.db.execute(stmt)
    row = (await ctx.db.execute(scoped(ctx, m.ReusableAnswer).where(m.ReusableAnswer.question_key == body.question_key))).scalar_one()
    await audit(ctx, "answer.saved", "reusable_answer", row.id, {"key": body.question_key, "sensitivity": sens})
    return row


async def list_answers(ctx: Ctx) -> list[dict[str, Any]]:
    rows = (await ctx.db.execute(scoped(ctx, m.ReusableAnswer).order_by(m.ReusableAnswer.question_key))).scalars().all()
    return [{"id": str(r.id), "question_key": r.question_key, "question_text": r.question_text,
             "answer": decrypt_json(r.answer_enc, purpose="answers", context=str(ctx.user_id)),
             "sensitivity": r.sensitivity, "always_review": r.always_review, "updated_at": r.updated_at.isoformat()}
            for r in rows]


async def delete_answer(ctx: Ctx, answer_id: uuid.UUID) -> None:
    row = await owned(ctx, m.ReusableAnswer, answer_id, lock=True, what="answer")
    await ctx.db.delete(row)
    await audit(ctx, "answer.deleted", "reusable_answer", answer_id, {})


async def _latest_questionnaire(ctx: Ctx, app_id: uuid.UUID) -> m.QuestionnaireRevision | None:
    return (await ctx.db.execute(select(m.QuestionnaireRevision).where(
        m.QuestionnaireRevision.application_id == app_id, m.QuestionnaireRevision.tenant_id == ctx.tenant_id)
        .order_by(m.QuestionnaireRevision.revision_no.desc()).limit(1))).scalar_one_or_none()


async def _write_questionnaire(ctx: Ctx, app: m.Application, answers: dict[str, Any], review_items: list[dict[str, Any]],
                               questions: list[dict[str, Any]]) -> m.QuestionnaireRevision:
    prev = await _latest_questionnaire(ctx, app.id)
    payload = {"questions": questions, "answers": answers}
    rev = m.QuestionnaireRevision(
        tenant_id=ctx.tenant_id, application_id=app.id, revision_no=(prev.revision_no + 1) if prev else 1,
        answers_enc=encrypt_json(payload, purpose="questionnaire", context=str(app.id)), review_items=review_items,
        content_hash=content_hash(payload))
    ctx.db.add(rev)
    await ctx.db.flush()
    return rev


def read_questionnaire(app_id: uuid.UUID, rev: m.QuestionnaireRevision) -> dict[str, Any]:
    return decrypt_json(rev.answers_enc, purpose="questionnaire", context=str(app_id))


async def build_questionnaire(ctx: Ctx, app: m.Application, questions: list[dict[str, Any]] | None = None
                              ) -> m.QuestionnaireRevision:
    """Fill application questions from stored answers. Anything uncertain or sensitive is left for the
    candidate: unknown answers, sensitive declarations, ambiguous work authorisation, compensation
    outside limits, legal commitments and independent assessments."""
    job = await owned(ctx, m.Job, app.job_id, what="job")
    if questions is None:
        conn = get_connector(app.connector_key)
        questions = await conn.questions(job.source_job_id) if conn is not None else []
    prefs = await profile.get_prefs(ctx)
    stored = {r.question_key: r for r in (await ctx.db.execute(scoped(ctx, m.ReusableAnswer))).scalars()}
    answers: dict[str, Any] = {}
    review: list[dict[str, Any]] = []

    def flag(q: dict[str, Any], reason: str, kind: str) -> None:
        review.append({"key": q["key"], "text": q.get("text", ""), "reason": reason, "kind": kind, "resolved": False})

    for q in questions:
        key, text = q["key"], q.get("text", "")
        kind = "assessment" if q.get("type") == "assessment" else classify_question(key, text)
        row = stored.get(key)
        value = decrypt_json(row.answer_enc, purpose="answers", context=str(ctx.user_id)) if row else None
        if kind == "assessment":
            flag(q, "independent assessment: it must be completed by the candidate personally", kind)
            continue
        if row is None:
            flag(q, "no stored answer for this question", "unknown")
            continue
        answers[key] = value
        if kind == "sensitive":
            flag(q, "sensitive declaration: confirm before it is shared", kind)
        elif kind == "legal":
            flag(q, "legal commitment: only the candidate can accept it", kind)
        elif kind == "work_authorization":
            countries = {c.lower() for c in prefs.work_authorization}
            mentioned = [c for c in ("india", "usa", "united states", "uk", "united kingdom", "uae", "singapore", "canada",
                                     "germany", "australia", "europe") if c in f"{key.replace('_', ' ')} {text}".lower()]
            if not mentioned or not countries or not all(any(mm in c or c in mm for c in countries) for mm in mentioned):
                flag(q, "work authorisation is ambiguous for this role's location", kind)
        elif kind == "compensation":
            try:
                amount = float(value)
            except (TypeError, ValueError):
                flag(q, "compensation answer is not a number", kind)
                continue
            lo = float(job.salary_min) if job.salary_min is not None else None
            hi = float(job.salary_max) if job.salary_max is not None else None
            if prefs.salary_min is not None and amount < prefs.salary_min:
                flag(q, "stored figure is below your configured minimum", kind)
            elif hi is not None and amount > hi or lo is not None and amount < lo:
                flag(q, "stored figure is outside the range stated for this role", kind)
            elif lo is None and hi is None:
                flag(q, "the role states no range: confirm the figure you want to disclose", kind)
        elif row.always_review:
            flag(q, "marked 'always review'", "always_review")
    rev = await _write_questionnaire(ctx, app, answers, review, questions)
    await audit(ctx, "questionnaire.built", "application", app.id, {"questions": len(questions), "review": len(review),
                                                                  "revision_no": rev.revision_no})
    return rev


class ReviewDecision(BaseModel):
    key: str
    answer: Any = None
    confirmed: bool = True


async def review_questionnaire(ctx: Ctx, app_id: uuid.UUID, decisions: list[ReviewDecision]) -> m.QuestionnaireRevision:
    """The candidate resolves review items. Writing a new revision invalidates any existing approval."""
    if not ctx.human:
        raise Forbidden("only the candidate can answer review items")
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    _editable(app)
    prev = await _latest_questionnaire(ctx, app.id)
    if prev is None:
        raise NotFound("no questionnaire for this application")
    payload = read_questionnaire(app.id, prev)
    answers = dict(payload["answers"])
    items = [dict(i) for i in prev.review_items]
    by_key = {i["key"]: i for i in items}
    for d in decisions:
        if d.key not in by_key:
            raise Unprocessable(f"'{d.key}' is not a review item of this questionnaire")
        item = by_key[d.key]
        if item["kind"] == "assessment":
            answers[d.key] = "completed independently by the candidate" if d.confirmed else None
        elif d.answer is not None:
            answers[d.key] = d.answer
        if d.confirmed and answers.get(d.key) is None:
            raise Unprocessable(f"'{d.key}' needs an answer before it can be confirmed")
        item["resolved"] = bool(d.confirmed)
    rev = await _write_questionnaire(ctx, app, answers, items, payload["questions"])
    await invalidate_approvals(ctx, app.id, "questionnaire edited")
    await audit(ctx, "questionnaire.reviewed", "application", app.id, {"revision_no": rev.revision_no,
                                                                     "open": sum(1 for i in items if not i["resolved"])})
    return rev


def _frozen(app: m.Application) -> bool:
    """Dispatched (or being dispatched): what was sent is history and is shown and reused exactly as pinned."""
    return AppStatus(app.status) in POST_SUBMISSION or app.status in (AppStatus.SUBMITTING, AppStatus.UNCERTAIN)


def _editable(app: m.Application) -> None:
    if _frozen(app):
        raise Conflict("the application has been dispatched; its submitted documents are frozen history",
                       code="frozen_after_submission")


# ----------------------------------------------------------------------------- package


async def prepare_package(ctx: Ctx, app_id: uuid.UUID, *, variant_key: str = "custom_jd", length: str = "two_page",
                          with_letter: bool = True, recipient_name: str | None = None) -> dict[str, Any]:
    """Generate the tailored resume, cover letter and questionnaire for one application."""
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    _editable(app)
    async with agent_run(ctx, "applications", input={"application_id": str(app.id)}, application_id=app.id) as run:
        resume, rrev = await studio.generate_resume(ctx, variant_key=variant_key, length=length, job_id=app.job_id,
                                                    application_id=app.id, resume_id=app.resume_id)
        app.resume_id = resume.id
        lrev = None
        if with_letter:
            letter, lrev = await studio.generate_letter(ctx, job_id=app.job_id, application_id=app.id,
                                                        recipient_name=recipient_name, letter_id=app.cover_letter_id)
            app.cover_letter_id = letter.id
        qrev = await build_questionnaire(ctx, app)
        await invalidate_approvals(ctx, app.id, "package regenerated")
        if AppStatus(app.status) in (AppStatus.DISCOVERED, AppStatus.ANALYZED, AppStatus.SHORTLISTED):
            await advance(ctx, app, AppStatus.RESUME_GENERATED, reason="package prepared")
        else:
            if app.status == AppStatus.APPROVED:
                await transition(ctx, app, AppStatus.REVIEW, reason="package regenerated")
            if app.status == AppStatus.REVIEW:
                await transition(ctx, app, AppStatus.RESUME_GENERATED, reason="package regenerated")
        run.output = {"resume_revision": rrev.revision_no, "letter_revision": lrev.revision_no if lrev else None,
                      "questionnaire_revision": qrev.revision_no, "export_status": rrev.export_status,
                      "review_items": sum(1 for i in qrev.review_items if not i["resolved"])}
        run.decision = "package prepared; approval is requested from the candidate, never granted by an agent"
    return await application_detail(ctx, app.id)


async def _package_state(ctx: Ctx, app: m.Application) -> dict[str, Any]:
    """The revisions of everything in the application's package.

    Before dispatch these are the current revisions (what would be sent). Once the application has been
    dispatched they are the pinned revisions (what was sent): a later edit to the resume or letter creates a new
    revision for future use and never changes what this application shows, attaches or is checked against."""
    job = await owned(ctx, m.Job, app.job_id, what="job")
    frozen = _frozen(app)
    resume = rrev = letter = lrev = None
    if app.resume_id:
        resume = (await ctx.db.execute(scoped(ctx, m.Resume).where(m.Resume.id == app.resume_id))).scalar_one_or_none()
        rid = (app.pinned_resume_revision_id if frozen else None) or (resume.current_revision_id if resume else None)
        if resume and rid:
            rrev = (await ctx.db.execute(select(m.ResumeRevision).where(
                m.ResumeRevision.id == rid, m.ResumeRevision.resume_id == resume.id,
                m.ResumeRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    if app.cover_letter_id:
        letter = (await ctx.db.execute(scoped(ctx, m.CoverLetter).where(m.CoverLetter.id == app.cover_letter_id))).scalar_one_or_none()
        lid = (app.pinned_cover_letter_revision_id if frozen else None) or (letter.current_revision_id if letter else None)
        if letter and lid:
            lrev = (await ctx.db.execute(select(m.CoverLetterRevision).where(
                m.CoverLetterRevision.id == lid, m.CoverLetterRevision.cover_letter_id == letter.id,
                m.CoverLetterRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    qrev = None
    if frozen and app.pinned_questionnaire_revision_id:
        qrev = (await ctx.db.execute(select(m.QuestionnaireRevision).where(
            m.QuestionnaireRevision.id == app.pinned_questionnaire_revision_id, m.QuestionnaireRevision.application_id == app.id,
            m.QuestionnaireRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    if qrev is None:
        qrev = await _latest_questionnaire(ctx, app.id)
    return {"job": job, "resume": resume, "rrev": rrev, "letter": letter, "lrev": lrev, "qrev": qrev}


def check_resume_belongs(app: m.Application, resume: m.Resume | None) -> list[str]:
    """An employer-specific resume may only travel with an application to that employer."""
    if resume is None:
        return ["no resume is attached"]
    problems = []
    if resume.application_id is not None and resume.application_id != app.id:
        problems.append("the attached resume was tailored for a different application")
    if resume.job_id is not None and resume.job_id != app.job_id:
        problems.append("the attached resume was tailored for a different job")
    if resume.employer_id is not None and app.employer_id is not None and resume.employer_id != app.employer_id:
        problems.append("the attached resume was tailored for a different employer")
    return problems


async def attach_resume(ctx: Ctx, app_id: uuid.UUID, resume_id: uuid.UUID) -> m.Application:
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    _editable(app)
    resume = await owned(ctx, m.Resume, resume_id, what="resume")
    problems = check_resume_belongs(app, resume)
    if problems:
        raise PolicyBlocked("; ".join(problems), code="wrong_resume")
    app.resume_id = resume.id
    await invalidate_approvals(ctx, app.id, "resume changed")
    await audit(ctx, "application.resume_attached", "application", app.id, {"resume_id": str(resume.id)})
    return app


async def _files_for(ctx: Ctx, st: dict[str, Any]) -> list[m.Document]:
    ids = [d for d in (st["rrev"].pdf_document_id if st["rrev"] else None,
                       st["lrev"].pdf_document_id if st["lrev"] else None) if d]
    if not ids:
        return []
    docs = {d.id: d for d in (await ctx.db.execute(scoped(ctx, m.Document).where(m.Document.id.in_(ids)))).scalars()}
    return [docs[i] for i in ids if i in docs]


async def current_binding(ctx: Ctx, app: m.Application, *, policy_revision_id: uuid.UUID | None = None
                          ) -> tuple[Binding, dict[str, Any], list[str]]:
    """What exactly would be dispatched right now, plus anything that blocks dispatch."""
    st = await _package_state(ctx, app)
    job: m.Job = st["job"]
    problems = check_resume_belongs(app, st["resume"])
    if st["rrev"] is None:
        problems.append("the resume has no revision")
    elif st["rrev"].export_status != "ok":
        problems.append("the resume export is blocked by the ATS validation")
    if st["qrev"] is not None and any(not i.get("resolved") for i in st["qrev"].review_items):
        problems.append("application questions still need your review")
    files = await _files_for(ctx, st)
    recipient = app.recipient or (f"{app.connector_key}:{job.source_job_id}" if app.connector_key != "manual"
                                  else (job.canonical_url or f"manual:{job.id}"))
    revisions = {"jd": str(job.current_revision_id) if job.current_revision_id else None,
                 "resume": str(st["rrev"].id) if st["rrev"] else None,
                 "cover_letter": str(st["lrev"].id) if st["lrev"] else None,
                 "questionnaire": str(st["qrev"].id) if st["qrev"] else None}
    digest = content_hash({
        "jd": revisions["jd"], "resume": st["rrev"].content_hash if st["rrev"] else None,
        "letter": st["lrev"].content_hash if st["lrev"] else None,
        "questionnaire": st["qrev"].content_hash if st["qrev"] else None, "connector": app.connector_key})
    binding = Binding(
        action=ActionType.SUBMIT_APPLICATION, recipient=recipient, application_id=str(app.id), subject_type="application",
        subject_id=str(app.id), files=[FileBinding(document_id=str(d.id), sha256=d.sha256, filename=d.filename) for d in files],
        content_hash=digest, policy_revision_id=str(policy_revision_id) if policy_revision_id else None, revisions=revisions)
    return binding, st, problems


# ----------------------------------------------------------------------------- approvals


async def invalidate_approvals(ctx: Ctx, application_id: uuid.UUID, reason: str, *, action_type: str | None = None,
                               subject_id: uuid.UUID | None = None) -> int:
    stmt = update(m.Approval).where(
        m.Approval.tenant_id == ctx.tenant_id, m.Approval.application_id == application_id,
        m.Approval.status.in_([ApprovalStatus.PENDING, ApprovalStatus.APPROVED]))
    if action_type:
        stmt = stmt.where(m.Approval.action_type == action_type)
    if subject_id:
        stmt = stmt.where(m.Approval.subject_id == subject_id)
    res = await ctx.db.execute(stmt.values(status=ApprovalStatus.INVALIDATED, invalidated_reason=reason[:200]))
    n = res.rowcount or 0
    if n:
        await audit(ctx, "approval.invalidated", "application", application_id, {"count": n, "reason": reason})
        if action_type in (None, ActionType.SUBMIT_APPLICATION):
            app = (await ctx.db.execute(scoped(ctx, m.Application).where(m.Application.id == application_id)
                                        .with_for_update())).scalar_one_or_none()
            if app is not None and app.status == AppStatus.APPROVED:
                await transition(ctx, app, AppStatus.REVIEW, reason=f"approval invalidated: {reason}")
    return n


async def on_document_changed(ctx: Ctx, application_id: uuid.UUID | None, what: str) -> None:
    """Called whenever a resume or letter revision is written for an application."""
    if application_id is not None:
        await invalidate_approvals(ctx, application_id, f"{what} edited after approval was requested")


async def request_approval(ctx: Ctx, app_id: uuid.UUID, *, ttl_hours: int = APPROVAL_TTL_HOURS,
                           policy_revision_id: uuid.UUID | None = None) -> m.Approval:
    """Ask the candidate to approve exactly what would be submitted. Agents may request, never decide."""
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    _editable(app)
    binding, st, problems = await current_binding(ctx, app, policy_revision_id=policy_revision_id)
    if problems:
        raise PolicyBlocked("the package is not ready for approval", code="package_not_ready", detail=problems)
    await ctx.db.execute(update(m.Approval).where(
        m.Approval.tenant_id == ctx.tenant_id, m.Approval.application_id == app.id,
        m.Approval.action_type == ActionType.SUBMIT_APPLICATION,
        m.Approval.status.in_([ApprovalStatus.PENDING, ApprovalStatus.APPROVED]))
        .values(status=ApprovalStatus.INVALIDATED, invalidated_reason="superseded by a new request"))
    job: m.Job = st["job"]
    approval = m.Approval(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=app.id, action_type=ActionType.SUBMIT_APPLICATION,
        target=binding.recipient[:400], subject_type="application", subject_id=app.id, binding=binding.canonical(),
        binding_hash=binding.digest(), policy_revision_id=policy_revision_id, status=ApprovalStatus.PENDING,
        requested_by=ctx.actor, expires_at=utcnow() + timedelta(hours=max(1, min(ttl_hours, 24 * 14))),
        summary={"job_title": job.title, "employer": job.employer_name, "connector": app.connector_key,
                 "files": [f.filename for f in binding.files], "recipient": binding.recipient,
                 "resume_revision_no": st["rrev"].revision_no if st["rrev"] else None,
                 "letter_revision_no": st["lrev"].revision_no if st["lrev"] else None,
                 "questionnaire_revision_no": st["qrev"].revision_no if st["qrev"] else None})
    ctx.db.add(approval)
    await ctx.db.flush()
    if AppStatus(app.status) in (AppStatus.DISCOVERED, AppStatus.ANALYZED, AppStatus.SHORTLISTED, AppStatus.RESUME_GENERATED):
        await advance(ctx, app, AppStatus.REVIEW, reason="approval requested")
    elif app.status == AppStatus.APPROVED:
        await transition(ctx, app, AppStatus.REVIEW, reason="new approval requested")
    await audit(ctx, "approval.requested", "approval", approval.id, {"application_id": str(app.id),
                                                                    "binding_hash": approval.binding_hash})
    await notify(ctx, "approval_pending", f"Approval needed: {job.title} at {job.employer_name}",
                 "Review the exact files and recipient before anything is sent.", link=f"/applications/{app.id}",
                 dedupe_key=f"approval:{approval.id}")
    return approval


async def decide_approval(ctx: Ctx, approval_id: uuid.UUID, decision: str, note: str = "") -> m.Approval:
    """Only a human member of the account decides. Agents, policies and workers are refused."""
    if not ctx.human:
        raise Forbidden("approvals can only be decided by the candidate", code="approval_requires_human")
    ctx.require(Role.MEMBER)
    if decision not in ("approve", "reject"):
        raise Unprocessable("decision must be approve or reject")
    approval = await owned(ctx, m.Approval, approval_id, lock=True, what="approval")
    now = utcnow()
    if approval.status != ApprovalStatus.PENDING:
        raise Conflict(f"this approval is already {approval.status}", code="approval_not_pending")
    if approval.expires_at <= now:
        approval.status = ApprovalStatus.EXPIRED
        await ctx.db.commit()
        raise Conflict("this approval request has expired; request a new one", code="approval_expired")
    app = None
    if approval.application_id and approval.action_type == ActionType.SUBMIT_APPLICATION:
        app = await owned(ctx, m.Application, approval.application_id, lock=True, what="application")
        if decision == "approve":
            binding, _, problems = await current_binding(
                ctx, app, policy_revision_id=approval.policy_revision_id)
            chk = approval_rules.check(status=ApprovalStatus.APPROVED, approved_binding=approval.binding,
                                       approved_hash=approval.binding_hash, expires_at=approval.expires_at,
                                       current=binding, now=now)
            if not chk.ok or problems:
                approval.status = ApprovalStatus.INVALIDATED
                approval.invalidated_reason = "; ".join(chk.reasons + problems)[:200]
                await ctx.db.commit()
                raise Conflict("the package changed after this approval was requested; request a new approval",
                               code="approval_stale", detail=chk.reasons + problems)
    approval.status = ApprovalStatus.APPROVED if decision == "approve" else ApprovalStatus.REJECTED
    approval.decided_by, approval.decided_at, approval.decision_note = ctx.user_id, now, note[:2000] or None
    await ctx.db.flush()
    if app is not None:
        if decision == "approve":
            await advance(ctx, app, AppStatus.APPROVED, reason="approved by candidate")
        elif app.status == AppStatus.REVIEW:
            await transition(ctx, app, AppStatus.RESUME_GENERATED, reason="approval rejected by candidate")
    await audit(ctx, f"approval.{decision}", "approval", approval.id, {"action": approval.action_type,
                                                                       "binding_hash": approval.binding_hash})
    await emit(ctx, Topic.APPROVAL_DECIDED, {"approval_id": str(approval.id), "decision": decision,
                                             "application_id": str(approval.application_id) if approval.application_id else None,
                                             "action_type": approval.action_type}, dedupe_key=f"approval:{approval.id}:{decision}")
    return approval


async def expire_approvals(ctx: Ctx) -> int:
    res = await ctx.db.execute(update(m.Approval).where(
        m.Approval.tenant_id == ctx.tenant_id, m.Approval.expires_at <= utcnow(),
        m.Approval.status.in_([ApprovalStatus.PENDING, ApprovalStatus.APPROVED]))
        .values(status=ApprovalStatus.EXPIRED))
    return res.rowcount or 0


async def list_approvals(ctx: Ctx, status: str | None = "pending") -> list[m.Approval]:
    await expire_approvals(ctx)
    stmt = scoped(ctx, m.Approval)
    if status:
        stmt = stmt.where(m.Approval.status == status)
    return list((await ctx.db.execute(stmt.order_by(m.Approval.created_at.desc(), m.Approval.id).limit(300))).scalars())


# ----------------------------------------------------------------------------- submission


def _idempotency_key(app: m.Application, binding_hash: str) -> str:
    return hashlib.sha256(f"submit|{app.tenant_id}|{app.id}|{binding_hash}".encode()).hexdigest()


async def _policy_grant(ctx: Ctx, app: m.Application) -> m.Approval | None:
    """Policy-based submission: only for the running policy, for a job it selected, on an application
    that is in policy mode (see ``guard.policy_grant``)."""
    if app.submission_mode != SubmissionMode.POLICY:
        return None
    grant = await guard.policy_grant(ctx, "submit_application", app.job_id)
    if grant is None:
        return None
    pol, rev = grant.policy, grant.revision
    binding, st, problems = await current_binding(ctx, app, policy_revision_id=rev.id)
    if problems:
        raise PolicyBlocked("the package is not ready", code="package_not_ready", detail=problems)
    approval = m.Approval(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=app.id, action_type=ActionType.SUBMIT_APPLICATION,
        target=binding.recipient[:400], subject_type="application", subject_id=app.id, binding=binding.canonical(),
        binding_hash=binding.digest(), policy_revision_id=rev.id, status=ApprovalStatus.APPROVED,
        requested_by=f"policy:{pol.id}", decided_by=ctx.user_id, decided_at=utcnow(),
        decision_note=f"granted by policy revision {rev.revision_no} which the candidate explicitly enabled",
        expires_at=utcnow() + timedelta(hours=1), summary={"policy": pol.name, "revision_no": rev.revision_no})
    ctx.db.add(approval)
    await ctx.db.flush()
    await advance(ctx, app, AppStatus.APPROVED, reason="granted by enabled policy")
    return approval


async def submit_application(ctx: Ctx, app_id: uuid.UUID) -> dict[str, Any]:
    """Dispatch an approved application exactly once.

    Phase 1 claims the attempt under a row lock and commits. Phase 2 calls the connector with the
    idempotency key outside any transaction. Phase 3 records the outcome. A crash between phases leaves
    a claimed attempt that only reconciliation may resolve — it is never re-sent blindly."""
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    open_attempt = (await ctx.db.execute(select(m.SubmissionAttempt).where(
        m.SubmissionAttempt.application_id == app.id, m.SubmissionAttempt.state.in_(OPEN_ATTEMPT)))).scalar_one_or_none()
    if open_attempt is not None or app.status in (AppStatus.SUBMITTING, AppStatus.UNCERTAIN) \
            or AppStatus(app.status) in POST_SUBMISSION:
        return {"state": "already_in_progress" if open_attempt and open_attempt.state != "confirmed" else "already_submitted",
                "application_status": app.status, "attempt_id": str(open_attempt.id) if open_attempt else None,
                "dispatched": False}
    if app.connector_key in (None, "manual"):
        raise PolicyBlocked("this destination has no authorised submission connector: submit on the employer's site "
                            "and confirm it here", code="manual_submission_required")
    connector = get_connector(app.connector_key)
    if connector is None:
        raise PolicyBlocked("no authorised submission connector for this application", code="no_connector")
    await guard.ensure_external_allowed(ctx, "application", evidence_label=connector.evidence_label)
    approval = (await ctx.db.execute(scoped(ctx, m.Approval).where(
        m.Approval.application_id == app.id, m.Approval.action_type == ActionType.SUBMIT_APPLICATION,
        m.Approval.status == ApprovalStatus.APPROVED).order_by(m.Approval.decided_at.desc()).with_for_update())).scalars().first()
    if approval is None:
        approval = await _policy_grant(ctx, app)
    if approval is None:
        guard.count_external("application", "blocked_unapproved")
        await audit(ctx, "submission.blocked", "application", app.id, {"reason": "no approval"})
        await ctx.db.commit()
        raise PolicyBlocked("this application has not been approved", code="approval_required")
    binding, st, problems = await current_binding(ctx, app, policy_revision_id=approval.policy_revision_id)
    chk = approval_rules.check(status=approval.status, approved_binding=approval.binding, approved_hash=approval.binding_hash,
                               expires_at=approval.expires_at, current=binding, now=utcnow())
    if not chk.ok or problems:
        approval.status = ApprovalStatus.EXPIRED if "expired" in " ".join(chk.reasons) else ApprovalStatus.INVALIDATED
        approval.invalidated_reason = "; ".join(chk.reasons + problems)[:200]
        if app.status == AppStatus.APPROVED:
            await transition(ctx, app, AppStatus.REVIEW, reason="approval no longer matches the package")
        guard.count_external("application", "blocked_stale_approval")
        await audit(ctx, "submission.blocked", "application", app.id, {"reason": "stale approval", "detail": chk.reasons + problems})
        await ctx.db.commit()
        raise PolicyBlocked("the approval no longer matches what would be sent; request a new approval",
                            code="approval_stale", detail=chk.reasons + problems)
    if app.status != AppStatus.APPROVED:
        raise Conflict(f"only approved applications can be submitted (current status: {app.status})",
                       code="not_approved")
    day = await guard.take_daily_cap(ctx, "application")
    files = await _files_for(ctx, st)
    key = _idempotency_key(app, approval.binding_hash)
    attempt = m.SubmissionAttempt(
        tenant_id=ctx.tenant_id, application_id=app.id, approval_id=approval.id, connector_key=app.connector_key,
        idempotency_key=key, state="pending", request_hash=approval.binding_hash, correlation_id=ctx.correlation_id)
    ctx.db.add(attempt)
    # pin the exact revisions that are about to be sent: they become immutable submission history
    job: m.Job = st["job"]
    app.pinned_jd_revision_id = job.current_revision_id
    app.pinned_resume_revision_id = st["rrev"].id
    app.pinned_cover_letter_revision_id = st["lrev"].id if st["lrev"] else None
    app.pinned_questionnaire_revision_id = st["qrev"].id if st["qrev"] else None
    st["rrev"].pinned = True
    if st["lrev"] is not None:
        st["lrev"].pinned = True
    if st["qrev"] is not None:
        st["qrev"].pinned = True
    approval.status, approval.consumed_at = ApprovalStatus.CONSUMED, utcnow()
    await transition(ctx, app, AppStatus.SUBMITTING, reason="dispatching", detail={"attempt": key[:12]})
    answers = read_questionnaire(app.id, st["qrev"])["answers"] if st["qrev"] else {}
    contact = [f for f in await profile.verified_facts(ctx) if f.fact_type == "contact" and f.value.get("email")]
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id))).scalar_one()
    payload = SubmissionPayload(
        job_ref=job.source_job_id, candidate_name=await profile.candidate_name(ctx),
        candidate_email=contact[0].value["email"] if contact else user.email, answers=answers, content_hash=binding.content_hash,
        files=[FilePart(document_id=str(d.id), filename=d.filename, sha256=d.sha256, size=d.size,
                        content=storage().get(ctx.tenant_id, d.storage_key)) for d in files])
    attempt_id = attempt.id
    await audit(ctx, "submission.claimed", "application", app.id, {"connector": app.connector_key, "attempt": str(attempt_id)})
    await ctx.db.commit()  # ---- phase 1 complete: the claim is durable before any external call

    await ctx.db.execute(update(m.SubmissionAttempt).where(m.SubmissionAttempt.id == attempt_id)
                         .values(state="dispatched", dispatched_at=utcnow(), dispatch_count=m.SubmissionAttempt.dispatch_count + 1))
    await ctx.db.commit()
    result = await connector.submit(payload, key)  # ---- phase 2: no transaction held
    return await _record_outcome(ctx, app_id, attempt_id, result.outcome, external_ref=result.external_ref,
                                 received_at=result.received_at, detail=result.detail, raw=result.raw,
                                 evidence_label=connector.evidence_label, cap_day=day)


async def _record_outcome(ctx: Ctx, app_id: uuid.UUID, attempt_id: uuid.UUID, outcome: str, *, external_ref: str | None,
                          received_at: str | None, detail: str, raw: dict[str, Any], evidence_label: str,
                          cap_day: Any = None, dispatched: bool = True) -> dict[str, Any]:
    """Record what the destination said. ``dispatched`` tells the caller whether this call sent a request to the
    destination, or only learned the result of an earlier one."""
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    attempt = (await ctx.db.execute(select(m.SubmissionAttempt).where(m.SubmissionAttempt.id == attempt_id)
                                    .with_for_update())).scalar_one()
    if outcome == "accepted":
        attempt.state, attempt.external_ref, attempt.last_error = "confirmed", external_ref, None
        stmt = pg_insert(m.SubmissionReceipt).values(
            tenant_id=ctx.tenant_id, application_id=app.id, attempt_id=attempt.id, kind="connector_receipt",
            external_ref=external_ref, evidence_label=evidence_label,
            payload={"received_at": received_at, "connector": attempt.connector_key, "duplicate": bool(raw.get("duplicate"))},
        ).on_conflict_do_nothing(index_elements=["application_id", "kind", "external_ref"])
        await ctx.db.execute(stmt)
        receipt = (await ctx.db.execute(select(m.SubmissionReceipt).where(
            m.SubmissionReceipt.application_id == app.id, m.SubmissionReceipt.kind == "connector_receipt",
            m.SubmissionReceipt.external_ref == external_ref))).scalar_one()
        if app.status in (AppStatus.SUBMITTING, AppStatus.UNCERTAIN, AppStatus.APPROVED):
            await transition(ctx, app, AppStatus.SUBMITTED, reason="receipt received", receipt=receipt,
                             detail={"external_ref": external_ref, "evidence": evidence_label})
        guard.count_external("application", "submitted")
        await audit(ctx, "submission.confirmed", "application", app.id, {"external_ref": external_ref,
                                                                       "evidence": evidence_label})
    elif outcome == "rejected":
        attempt.state, attempt.last_error = "failed", detail[:1000]
        if app.status in (AppStatus.SUBMITTING, AppStatus.UNCERTAIN):
            await transition(ctx, app, AppStatus.APPROVED, reason="destination rejected the submission; nothing was sent",
                             detail={"error": detail[:300]})
            await transition(ctx, app, AppStatus.REVIEW, reason="needs attention after a rejected submission")
        if cap_day is not None:
            await guard.give_back_cap(ctx, "application", cap_day)
        guard.count_external("application", "rejected")
        await audit(ctx, "submission.rejected", "application", app.id, {"detail": detail[:300]})
        await notify(ctx, "submission_failed", "Submission was rejected by the destination", detail[:300],
                     severity="warning", link=f"/applications/{app.id}", dedupe_key=f"subfail:{attempt.id}")
    else:
        n = attempt.reconcile_count
        attempt.state, attempt.last_error = "uncertain", detail[:1000]
        attempt.reconcile_after = utcnow() + timedelta(seconds=RECONCILE_BACKOFF_S[min(n, len(RECONCILE_BACKOFF_S) - 1)])
        if app.status == AppStatus.SUBMITTING:
            await transition(ctx, app, AppStatus.UNCERTAIN, reason="no confirmation from the destination",
                             detail={"error": detail[:300]})
        guard.count_external("application", "uncertain")
        await audit(ctx, "submission.uncertain", "application", app.id, {"detail": detail[:300]})
        await notify(ctx, "submission_uncertain", "Submission result is uncertain",
                     "The destination did not confirm. It will be reconciled before anything is sent again.",
                     severity="warning", link=f"/applications/{app.id}", dedupe_key=f"subunc:{attempt.id}")
    await ctx.db.flush()
    return {"state": attempt.state, "application_status": app.status, "attempt_id": str(attempt.id),
            "external_ref": attempt.external_ref, "dispatched": dispatched, "detail": detail or None}


async def reconcile_attempt(ctx: Ctx, attempt_id: uuid.UUID) -> dict[str, Any]:
    """Resolve an uncertain or interrupted attempt by asking the destination what it holds.

    found      -> record the receipt (no second dispatch)
    not found  -> the earlier dispatch never arrived: re-dispatch with the *same* idempotency key
    unavailable-> stay uncertain and try again later"""
    attempt = (await ctx.db.execute(select(m.SubmissionAttempt).where(
        m.SubmissionAttempt.id == attempt_id, m.SubmissionAttempt.tenant_id == ctx.tenant_id).with_for_update())).scalar_one_or_none()
    if attempt is None:
        raise NotFound("submission attempt not found")
    app = await owned(ctx, m.Application, attempt.application_id, lock=True, what="application")
    if attempt.state in ("confirmed", "failed"):
        return {"state": attempt.state, "application_status": app.status, "attempt_id": str(attempt.id), "dispatched": False}
    connector = get_connector(attempt.connector_key)
    if connector is None:
        raise PolicyBlocked("the connector for this attempt is no longer available", code="no_connector")
    await guard.ensure_external_allowed(ctx, "application", evidence_label=connector.evidence_label)
    attempt.reconcile_count += 1
    key, app_id, n, approved_hash = attempt.idempotency_key, app.id, attempt.reconcile_count, attempt.request_hash
    if app.status == AppStatus.SUBMITTING:
        # interrupted before an outcome was recorded
        await transition(ctx, app, AppStatus.UNCERTAIN, reason="recovered an interrupted dispatch")
    await ctx.db.commit()
    found = await connector.lookup(key)
    if found.outcome == "found":
        return await _record_outcome(ctx, app_id, attempt_id, "accepted", external_ref=found.external_ref,
                                     received_at=found.received_at, detail="confirmed by reconciliation", raw=found.raw,
                                     evidence_label=connector.evidence_label, dispatched=False)
    if found.outcome == "unavailable":
        attempt = (await ctx.db.execute(select(m.SubmissionAttempt).where(m.SubmissionAttempt.id == attempt_id)
                                        .with_for_update())).scalar_one()
        attempt.reconcile_after = utcnow() + timedelta(seconds=RECONCILE_BACKOFF_S[min(n, len(RECONCILE_BACKOFF_S) - 1)])
        attempt.last_error = f"lookup unavailable: {found.detail}"[:1000]
        if n >= len(RECONCILE_BACKOFF_S):
            await notify(ctx, "submission_manual_check", "Please check this submission manually",
                         "The destination could not be reached to confirm the result.", severity="warning",
                         link=f"/applications/{app_id}", dedupe_key=f"submanual:{attempt_id}")
        await audit(ctx, "submission.reconcile_pending", "application", app_id, {"attempts": n})
        return {"state": "uncertain", "application_status": AppStatus.UNCERTAIN, "attempt_id": str(attempt_id),
                "dispatched": False, "detail": "destination lookup unavailable; nothing was re-sent"}
    # definitively not received: safe to send again, with the same key so the destination can dedupe
    st_app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    binding, st, problems = await current_binding(ctx, st_app)
    if problems or binding.digest() != approved_hash:
        # the package no longer matches what was approved for this attempt: never send different content
        # under an old approval. The attempt is closed and the application goes back for review.
        await audit(ctx, "submission.redispatch_blocked", "application", app_id,
                    {"attempt": str(attempt_id), "reason": "package_changed" if not problems else "package_not_ready"})
        return await _record_outcome(
            ctx, app_id, attempt_id, "rejected", external_ref=None, received_at=None, raw={},
            detail="the package changed after it was approved; nothing was sent again and a new approval is required",
            evidence_label=connector.evidence_label, dispatched=False)
    files = await _files_for(ctx, st)
    job: m.Job = st["job"]
    qrev = None
    if st_app.pinned_questionnaire_revision_id:
        qrev = (await ctx.db.execute(select(m.QuestionnaireRevision).where(
            m.QuestionnaireRevision.id == st_app.pinned_questionnaire_revision_id))).scalar_one_or_none()
    contact = [f for f in await profile.verified_facts(ctx) if f.fact_type == "contact" and f.value.get("email")]
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id))).scalar_one()
    payload = SubmissionPayload(
        job_ref=job.source_job_id, candidate_name=await profile.candidate_name(ctx),
        candidate_email=contact[0].value["email"] if contact else user.email,
        answers=read_questionnaire(app_id, qrev)["answers"] if qrev else {}, content_hash=binding.content_hash,
        files=[FilePart(document_id=str(d.id), filename=d.filename, sha256=d.sha256, size=d.size,
                        content=storage().get(ctx.tenant_id, d.storage_key)) for d in files])
    await ctx.db.execute(update(m.SubmissionAttempt).where(m.SubmissionAttempt.id == attempt_id)
                         .values(state="dispatched", dispatched_at=utcnow(), dispatch_count=m.SubmissionAttempt.dispatch_count + 1))
    await audit(ctx, "submission.redispatch_after_reconcile", "application", app_id, {"attempt": str(attempt_id)})
    await ctx.db.commit()
    result = await connector.submit(payload, key)
    return await _record_outcome(ctx, app_id, attempt_id, result.outcome, external_ref=result.external_ref,
                                 received_at=result.received_at, detail=result.detail, raw=result.raw,
                                 evidence_label=connector.evidence_label)


async def reconcile_due(ctx: Ctx, now: datetime | None = None, *, stale_after_s: int = 120) -> list[dict[str, Any]]:
    """Reconcile every uncertain attempt that is due and every attempt left 'pending'/'dispatched' by an
    interrupted worker."""
    now = now or utcnow()
    rows = (await ctx.db.execute(
        select(m.SubmissionAttempt.id).join(m.Application, m.Application.id == m.SubmissionAttempt.application_id)
        .where(m.SubmissionAttempt.tenant_id == ctx.tenant_id, m.Application.user_id == ctx.user_id,
               ((m.SubmissionAttempt.state == "uncertain") & (func.coalesce(m.SubmissionAttempt.reconcile_after, now) <= now))
               | (m.SubmissionAttempt.state.in_(["pending", "dispatched"])
                  & (m.SubmissionAttempt.updated_at < now - timedelta(seconds=stale_after_s)))))).scalars().all()
    out = []
    for attempt_id in rows:
        try:
            out.append(await reconcile_attempt(ctx, attempt_id))
        except PolicyBlocked as e:
            out.append({"attempt_id": str(attempt_id), "state": "blocked", "detail": e.message})
        await ctx.db.commit()
    return out


async def confirm_manual_submission(ctx: Ctx, app_id: uuid.UUID, *, reference: str = "", note: str = "") -> m.Application:
    """Explicit candidate confirmation that they submitted the prepared package themselves."""
    if not ctx.human:
        raise Forbidden("only the candidate can confirm a manual submission")
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    if AppStatus(app.status) in POST_SUBMISSION:
        return app
    if app.status in (AppStatus.SUBMITTING, AppStatus.UNCERTAIN):
        raise Conflict("an automated submission is being reconciled; wait for its result", code="attempt_open")
    binding, st, problems = await current_binding(ctx, app)
    if st["rrev"] is None:
        raise PolicyBlocked("prepare the package before confirming a submission", code="package_not_ready", detail=problems)
    job: m.Job = st["job"]
    app.pinned_jd_revision_id = job.current_revision_id
    app.pinned_resume_revision_id = st["rrev"].id
    st["rrev"].pinned = True
    if st["lrev"] is not None:
        app.pinned_cover_letter_revision_id, st["lrev"].pinned = st["lrev"].id, True
    if st["qrev"] is not None:
        app.pinned_questionnaire_revision_id, st["qrev"].pinned = st["qrev"].id, True
    ref = reference.strip()[:200] or f"manual-{utcnow().strftime('%Y%m%dT%H%M%S')}"
    receipt = m.SubmissionReceipt(tenant_id=ctx.tenant_id, application_id=app.id, kind="candidate_confirmation",
                                  external_ref=ref, evidence_label=EvidenceLabel.MANUAL,
                                  payload={"note": note[:1000], "confirmed_by": str(ctx.user_id),
                                           "content_hash": binding.content_hash})
    ctx.db.add(receipt)
    await ctx.db.flush()
    await invalidate_approvals(ctx, app.id, "submitted manually by the candidate")
    await advance(ctx, app, AppStatus.APPROVED, reason="candidate submitted manually")
    await transition(ctx, app, AppStatus.SUBMITTED, reason="candidate confirmed manual submission", receipt=receipt,
                     detail={"external_ref": ref, "evidence": "manual"})
    await audit(ctx, "submission.manual_confirmed", "application", app.id, {"reference": ref})
    return app


async def record_email_submission(ctx: Ctx, app_id: uuid.UUID, *, message_ref: str, evidence_label: str) -> m.Application:
    """An approved application e-mail was accepted by the mail service: pin what was sent and record the
    dispatch as the receipt. Does nothing once the application is already past submission."""
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    if AppStatus(app.status) in POST_SUBMISSION or app.status in (AppStatus.SUBMITTING, AppStatus.UNCERTAIN,
                                                                  AppStatus.WITHDRAWN, AppStatus.CLOSED, AppStatus.REJECTED):
        return app
    st = await _package_state(ctx, app)
    job: m.Job = st["job"]
    app.pinned_jd_revision_id = job.current_revision_id
    if st["rrev"] is not None:
        app.pinned_resume_revision_id, st["rrev"].pinned = st["rrev"].id, True
    if st["lrev"] is not None:
        app.pinned_cover_letter_revision_id, st["lrev"].pinned = st["lrev"].id, True
    if st["qrev"] is not None:
        app.pinned_questionnaire_revision_id, st["qrev"].pinned = st["qrev"].id, True
    await ctx.db.execute(pg_insert(m.SubmissionReceipt).values(
        tenant_id=ctx.tenant_id, application_id=app.id, kind="email_dispatch", external_ref=message_ref[:200],
        evidence_label=evidence_label, payload={"channel": "email"})
        .on_conflict_do_nothing(index_elements=["application_id", "kind", "external_ref"]))
    receipt = (await ctx.db.execute(select(m.SubmissionReceipt).where(
        m.SubmissionReceipt.application_id == app.id, m.SubmissionReceipt.kind == "email_dispatch",
        m.SubmissionReceipt.external_ref == message_ref[:200]))).scalar_one()
    await invalidate_approvals(ctx, app.id, "application sent by e-mail", action_type=ActionType.SUBMIT_APPLICATION)
    await advance(ctx, app, AppStatus.APPROVED, reason="application e-mail approved by the candidate")
    await transition(ctx, app, AppStatus.SUBMITTED, reason="application e-mail accepted by the mail service", receipt=receipt,
                     detail={"external_ref": message_ref[:200], "evidence": evidence_label, "channel": "email"})
    await audit(ctx, "submission.email_dispatched", "application", app.id, {"evidence": evidence_label})
    return app


# ----------------------------------------------------------------------------- views


async def application_detail(ctx: Ctx, app_id: uuid.UUID) -> dict[str, Any]:
    app = await owned(ctx, m.Application, app_id, what="application")
    st = await _package_state(ctx, app)
    job: m.Job = st["job"]
    match = await jobs.current_match(ctx, job.id)
    events = (await ctx.db.execute(select(m.ApplicationEvent).where(
        m.ApplicationEvent.application_id == app.id, m.ApplicationEvent.tenant_id == ctx.tenant_id)
        .order_by(m.ApplicationEvent.created_at))).scalars().all()
    approvals_ = (await ctx.db.execute(scoped(ctx, m.Approval).where(m.Approval.application_id == app.id)
                                       .order_by(m.Approval.created_at.desc()))).scalars().all()
    attempts = (await ctx.db.execute(select(m.SubmissionAttempt).where(
        m.SubmissionAttempt.application_id == app.id, m.SubmissionAttempt.tenant_id == ctx.tenant_id)
        .order_by(m.SubmissionAttempt.created_at))).scalars().all()
    receipts = (await ctx.db.execute(select(m.SubmissionReceipt).where(
        m.SubmissionReceipt.application_id == app.id, m.SubmissionReceipt.tenant_id == ctx.tenant_id))).scalars().all()
    binding, _, problems = await current_binding(ctx, app)
    q = None
    if st["qrev"] is not None:
        payload = read_questionnaire(app.id, st["qrev"])
        q = {"revision_no": st["qrev"].revision_no, "questions": payload["questions"], "answers": payload["answers"],
             "review_items": st["qrev"].review_items, "pinned": st["qrev"].pinned}
    submitted = AppStatus(app.status) in POST_SUBMISSION
    return {
        "id": str(app.id), "status": app.status, "version": app.version, "priority": app.priority, "notes": app.notes,
        "submission_mode": app.submission_mode, "connector_key": app.connector_key, "recipient": app.recipient,
        "submitted_at": app.submitted_at.isoformat() if app.submitted_at else None,
        "created_at": app.created_at.isoformat(), "updated_at": app.updated_at.isoformat(),
        "job": jobs.job_card(job, match, None, None),
        "documents_state": "submitted" if submitted else "draft",
        "pinned": {"jd_revision_id": str(app.pinned_jd_revision_id) if app.pinned_jd_revision_id else None,
                   "resume_revision_id": str(app.pinned_resume_revision_id) if app.pinned_resume_revision_id else None,
                   "cover_letter_revision_id": str(app.pinned_cover_letter_revision_id) if app.pinned_cover_letter_revision_id else None,
                   "questionnaire_revision_id": str(app.pinned_questionnaire_revision_id) if app.pinned_questionnaire_revision_id else None},
        "resume": None if st["resume"] is None else {"id": str(st["resume"].id), "name": st["resume"].name,
                                                    "revision": studio.revision_view(st["rrev"]) if st["rrev"] else None},
        "cover_letter": None if st["letter"] is None else {"id": str(st["letter"].id), "name": st["letter"].name,
                                                          "revision": studio.revision_view(st["lrev"]) if st["lrev"] else None},
        "questionnaire": q,
        "package": {"ready": not problems, "problems": problems, "recipient": binding.recipient,
                    "files": [f.model_dump() for f in binding.files], "content_hash": binding.content_hash,
                    "manual_link": jobs.original_link(job) if app.connector_key == "manual" else None},
        "approvals": [approval_view(a) for a in approvals_],
        "attempts": [{"id": str(a.id), "state": a.state, "connector": a.connector_key, "external_ref": a.external_ref,
                      "dispatch_count": a.dispatch_count, "reconcile_count": a.reconcile_count, "last_error": a.last_error,
                      "reconcile_after": a.reconcile_after.isoformat() if a.reconcile_after else None,
                      "created_at": a.created_at.isoformat()} for a in attempts],
        "receipts": [{"id": str(r.id), "kind": r.kind, "external_ref": r.external_ref, "evidence_label": r.evidence_label,
                      "received_at": r.received_at.isoformat()} for r in receipts],
        "timeline": [{"at": e.created_at.isoformat(), "kind": e.kind, "from": e.from_status, "to": e.to_status,
                      "actor": e.actor, "detail": e.detail} for e in events],
        "allowed_transitions": sorted(s.value for s in AppStatus if can_transition(app.status, s.value)),
    }


def approval_view(a: m.Approval) -> dict[str, Any]:
    return {"id": str(a.id), "application_id": str(a.application_id) if a.application_id else None,
            "action_type": a.action_type, "target": a.target, "status": a.status, "requested_by": a.requested_by,
            "created_at": a.created_at.isoformat(), "expires_at": a.expires_at.isoformat(),
            "decided_at": a.decided_at.isoformat() if a.decided_at else None, "decision_note": a.decision_note,
            "invalidated_reason": a.invalidated_reason, "binding": a.binding, "binding_hash": a.binding_hash,
            "summary": a.summary, "subject_type": a.subject_type, "subject_id": str(a.subject_id)}


async def list_applications(ctx: Ctx, *, status: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
    stmt = (select(m.Application, m.Job, m.Match)
            .join(m.Job, m.Job.id == m.Application.job_id)
            .outerjoin(m.Match, (m.Match.job_id == m.Job.id) & m.Match.is_current.is_(True) & (m.Match.user_id == ctx.user_id))
            .where(m.Application.tenant_id == ctx.tenant_id, m.Application.user_id == ctx.user_id))
    if status:
        stmt = stmt.where(m.Application.status == status)
    if q:
        like = f"%{q.strip()[:80]}%"
        stmt = stmt.where(m.Job.title.ilike(like) | m.Job.employer_name.ilike(like))
    rows = (await ctx.db.execute(stmt.order_by(m.Application.updated_at.desc()).limit(1000))).all()
    return [{"id": str(a.id), "status": a.status, "priority": a.priority, "job_id": str(j.id), "title": j.title,
             "employer": j.employer_name, "location": j.location, "source": j.source_key,
             "score": mt.score if mt else None, "band": mt.band if mt else None,
             "submitted_at": a.submitted_at.isoformat() if a.submitted_at else None,
             "updated_at": a.updated_at.isoformat(), "created_at": a.created_at.isoformat(),
             "connector_key": a.connector_key} for a, j, mt in rows]


async def kanban(ctx: Ctx) -> dict[str, Any]:
    items = await list_applications(ctx)
    cols: dict[str, list[dict[str, Any]]] = {s: [] for s in KANBAN_ORDER}
    for it in items:
        cols[it["status"]].append(it)
    return {"order": KANBAN_ORDER, "columns": cols, "total": len(items)}

