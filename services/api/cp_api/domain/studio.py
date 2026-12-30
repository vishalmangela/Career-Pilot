"""Resume and ATS studio: evidence-linked resumes and cover letters, exports, diffs and rollback."""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any

from cp_docs import ats, render
from cp_docs.claims import check_claim
from cp_docs.resume import (
    VARIANTS,
    Claim,
    JDTerms,
    LetterContent,
    ResumeContent,
    build_cover_letter,
    build_resume,
    diff_content,
    validate_content,
    validate_letter,
)
from cp_gateway.egress import EgressBlocked, EgressPolicy, guarded_client
from sqlalchemy import func, select

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, owned, scoped, utcnow
from ..errors import Conflict, NotFound, Unprocessable
from ..security import content_hash
from ..telemetry import log
from . import gateway, profile
from .runs import agent_run

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ATS_DISCLAIMER = ats.DISCLAIMER


def variants() -> list[dict[str, Any]]:
    return [{"key": v.key, "label": v.label, "descriptor": v.descriptor, "topics": v.topics} for v in VARIANTS]


def _variant_keys() -> set[str]:
    return {v["key"] for v in variants()}


async def jd_terms(ctx: Ctx, job: m.Job, revision_id: uuid.UUID | None = None) -> tuple[JDTerms, m.JDRevision]:
    rid = revision_id or job.current_revision_id
    rev = (await ctx.db.execute(select(m.JDRevision).where(m.JDRevision.id == rid, m.JDRevision.job_id == job.id,
                                                           m.JDRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    if rev is None:
        raise NotFound("job description revision not found")
    facts = rev.parsed.get("facts") or {}
    return JDTerms(job_id=str(job.id), title=job.title, employer=job.employer_name or None,
                   mandatory=facts.get("mandatory_skills") or [], preferred=facts.get("preferred_skills") or [],
                   terms=rev.parsed.get("terms") or {}, mandatory_certs=facts.get("mandatory_certs") or [],
                   mandatory_degree=facts.get("mandatory_degree")), rev


async def convert_docx(docx_bytes: bytes) -> bytes | None:
    """Render the DOCX through the sandboxed office converter (isolated container, no egress).
    Returns None when no converter is configured or it is unavailable; the caller records that."""
    url = get_settings().converter_url
    if not url:
        return None
    policy = EgressPolicy(allow_private=True, purpose="document-converter")
    try:
        async with guarded_client(policy, timeout=90) as client:
            r = await client.post(url.rstrip("/") + "/convert", content=docx_bytes,
                                  headers={"content-type": DOCX_MIME, "accept": "application/pdf"})
        if r.status_code == 200 and r.content[:5] == b"%PDF-":
            return r.content
        log.warning("converter.bad_response", status=r.status_code)
    except (EgressBlocked, OSError, Exception) as e:  # noqa: BLE001 - converter is optional
        log.warning("converter.unavailable", error_type=type(e).__name__)
    return None


async def _next_revision_no(ctx: Ctx, model: Any, fk: Any, parent_id: uuid.UUID) -> int:
    n = (await ctx.db.execute(select(func.coalesce(func.max(model.revision_no), 0)).where(fk == parent_id))).scalar_one()
    return int(n) + 1


async def _export_resume(ctx: Ctx, resume: m.Resume, rev: m.ResumeRevision, content: ResumeContent,
                         jd: JDTerms | None) -> None:
    """Render DOCX and PDF, re-extract both and compare. Broken exports are blocked, not stored as usable."""
    docx_bytes, pdf_bytes = await asyncio.gather(asyncio.to_thread(render.render_resume_docx, content),
                                                 asyncio.to_thread(render.render_resume_pdf, content))
    reference = await convert_docx(docx_bytes)
    report = await asyncio.to_thread(ats.validate_exports, content, docx_bytes, pdf_bytes, reference_pdf=reference)
    report["converter"] = "used" if reference is not None else "unavailable"
    report["disclaimer"] = ATS_DISCLAIMER
    base = render.export_basename(content.name, (jd.employer if jd and jd.employer else "General"),
                                  (jd.title if jd and jd.title else content.meta.get("variant_label", "Resume")),
                                  utcnow().date(), rev.revision_no)
    rev.ats_report = report
    rev.filename_base = base
    rev.export_status = report["status"]
    if report["status"] != "ok":
        return
    meta = {"resume_id": str(resume.id), "revision_no": rev.revision_no, "content_hash": rev.content_hash}
    d1 = await profile.store_generated(ctx, filename=base + ".docx", data=docx_bytes, mime=DOCX_MIME, kind="resume_export",
                                       application_id=resume.application_id, meta=meta)
    d2 = await profile.store_generated(ctx, filename=base + ".pdf", data=pdf_bytes, mime="application/pdf",
                                       kind="resume_export", application_id=resume.application_id, meta=meta)
    rev.docx_document_id, rev.pdf_document_id = d1.id, d2.id


async def _store_resume_revision(ctx: Ctx, resume: m.Resume, content: ResumeContent, jd: JDTerms | None, *,
                                 created_by: str, note: str = "") -> m.ResumeRevision:
    facts = await profile.publishable_facts(ctx)
    problems = validate_content(content, facts)
    if problems:
        await audit(ctx, "resume.rejected_unsupported", "resume", resume.id, {"problems": len(problems)})
        await ctx.db.commit()
        raise Unprocessable("the resume contains personal claims without verified, disclosure-approved evidence",
                            code="unsupported_claims", detail=problems)
    data = content.model_dump(mode="json")
    rev = m.ResumeRevision(tenant_id=ctx.tenant_id, resume_id=resume.id,
                           revision_no=await _next_revision_no(ctx, m.ResumeRevision, m.ResumeRevision.resume_id, resume.id),
                           content=data, content_hash=content_hash(data), created_by=created_by, note=note[:300])
    rev.quality = ats.quality_report(content, jd=jd, unsupported=[])
    ctx.db.add(rev)
    await ctx.db.flush()
    await _export_resume(ctx, resume, rev, content, jd)
    resume.current_revision_id = rev.id
    await ctx.db.flush()
    if resume.application_id is not None and created_by != "agent:resume_writing":
        from . import applications  # late import: applications depends on this module

        await applications.on_document_changed(ctx, resume.application_id, "resume")
    return rev


async def generate_resume(ctx: Ctx, *, variant_key: str, length: str = "two_page", job_id: uuid.UUID | None = None,
                          application_id: uuid.UUID | None = None, resume_id: uuid.UUID | None = None,
                          name: str | None = None) -> tuple[m.Resume, m.ResumeRevision]:
    if variant_key not in _variant_keys():
        raise Unprocessable("unknown resume variant", detail=sorted(_variant_keys()))
    if length not in ("one_page", "two_page", "executive"):
        raise Unprocessable("length must be one_page, two_page or executive")
    facts = await profile.publishable_facts(ctx)
    if not any(f.fact_type == "employment" for f in facts):
        raise Unprocessable("verify and approve at least your identity and one employment fact before generating a resume",
                            code="insufficient_verified_facts")
    job, jd = None, None
    if job_id is not None:
        job = await owned(ctx, m.Job, job_id, what="job")
        jd, _ = await jd_terms(ctx, job)
    async with agent_run(ctx, "resume_writing", input={"variant": variant_key, "length": length,
                                                       "job_id": str(job_id) if job_id else None},
                         application_id=application_id) as run:
        content = await asyncio.to_thread(build_resume, facts, variant_key=variant_key, length=length, jd=jd)
        if resume_id is not None:
            resume = await owned(ctx, m.Resume, resume_id, lock=True, what="resume")
        else:
            label = next(v["label"] for v in variants() if v["key"] == variant_key)
            resume = m.Resume(tenant_id=ctx.tenant_id, user_id=ctx.user_id,
                              name=name or (f"{label} — {job.employer_name}" if job else label)[:200],
                              kind="tailored" if job else "master", variant_key=variant_key, length=length,
                              job_id=job.id if job else None, employer_id=job.employer_id if job else None,
                              application_id=application_id)
            ctx.db.add(resume)
            await ctx.db.flush()
        rev = await _store_resume_revision(ctx, resume, content, jd, created_by="agent:resume_writing")
        run.output = {"resume_id": str(resume.id), "revision_no": rev.revision_no, "export_status": rev.export_status,
                      "claims": len(content.claims())}
        run.decision = "every claim is linked to verified, disclosure-approved facts"
        run.evidence = [{"fact_ids": c.fact_ids[:5]} for c in content.claims()[:20]]
    async with agent_run(ctx, "ats_validation", input={"resume_revision_id": str(rev.id)},
                         application_id=application_id) as run2:
        run2.output = {"status": rev.export_status, "problems": rev.ats_report.get("problems", [])[:10]}
        run2.decision = "exports re-extracted and compared with the source content"
    await audit(ctx, "resume.generated", "resume", resume.id, {"variant": variant_key, "length": length,
                                                             "revision_no": rev.revision_no, "export_status": rev.export_status})
    return resume, rev


async def edit_resume(ctx: Ctx, resume_id: uuid.UUID, content: dict[str, Any], note: str = "") -> m.ResumeRevision:
    """Save a candidate edit as a new revision. Unsupported personal claims are rejected, never stored."""
    resume = await owned(ctx, m.Resume, resume_id, lock=True, what="resume")
    try:
        parsed = ResumeContent(**content)
    except ValueError as e:
        raise Unprocessable("resume content is not valid", detail=str(e).splitlines()[:5]) from e
    jd = None
    if resume.job_id:
        job = await owned(ctx, m.Job, resume.job_id, what="job")
        jd, _ = await jd_terms(ctx, job)
    rev = await _store_resume_revision(ctx, resume, parsed, jd, created_by=ctx.actor, note=note or "edited")
    await audit(ctx, "resume.edited", "resume", resume.id, {"revision_no": rev.revision_no})
    return rev


async def rollback_resume(ctx: Ctx, resume_id: uuid.UUID, revision_no: int) -> m.ResumeRevision:
    """Rollback is itself a new revision so history stays append-only."""
    resume = await owned(ctx, m.Resume, resume_id, lock=True, what="resume")
    old = (await ctx.db.execute(select(m.ResumeRevision).where(
        m.ResumeRevision.resume_id == resume.id, m.ResumeRevision.revision_no == revision_no,
        m.ResumeRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    if old is None:
        raise NotFound("revision not found")
    jd = None
    if resume.job_id:
        job = await owned(ctx, m.Job, resume.job_id, what="job")
        jd, _ = await jd_terms(ctx, job)
    rev = await _store_resume_revision(ctx, resume, ResumeContent(**old.content), jd, created_by=ctx.actor,
                                       note=f"rollback to v{revision_no:02d}")
    await audit(ctx, "resume.rollback", "resume", resume.id, {"to": revision_no, "new": rev.revision_no})
    return rev


async def suggest_wording(ctx: Ctx, kind: str, claims: list[Claim]) -> dict[str, Any]:
    """Ask a permitted model for better wording of some lines. Nothing is stored: the candidate compares each
    suggestion with the line, and saving goes through the same check as any other edit. A suggestion whose
    details the linked evidence does not contain is not shown at all."""
    by_id = {f.id: f for f in await profile.publishable_facts(ctx)}
    ask = [i for i, c in enumerate(claims) if c.text.strip() and "\n" not in c.text and c.fact_ids and all(x in by_id for x in c.fact_ids)]
    suggestions: list[str | None] = [None] * len(claims)
    reason: str | None = "nothing_to_reword"
    agent, prompt = {"resume": ("resume_writing", "resume.polish"), "letter": ("cover_letters", "letter.polish")}[kind]
    async with agent_run(ctx, agent, input={"suggest_wording": len(ask)}) as run:
        if ask:
            draft = "\n".join(claims[i].text for i in ask)
            out = await gateway.model_call(ctx, agent, prompt, {"draft": draft}, sensitive=True,
                                           max_tokens=min(4000, 300 + len(draft) // 2), deadline_s=45.0)
            lines = [re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", "", x).strip() for x in out.text.splitlines() if x.strip()]
            reason = out.reason if not out.used else None if len(lines) == len(ask) else "unusable_answer"
            run.cost = out.cost
            if reason is None:
                run.engine, run.provider_name = "model", out.provider
                for i, new in zip(ask, lines, strict=True):
                    old = claims[i]
                    if new != old.text and "[" not in new and len(new) <= 1.5 * len(old.text) + 20 \
                            and check_claim(new, [by_id[x] for x in old.fact_ids]) is None:
                        suggestions[i] = new
        run.output = {"asked": len(ask), "suggested": sum(x is not None for x in suggestions), "reason": reason}
        run.decision = "suggestions only: nothing was stored"
    return {"suggestions": suggestions, "reason": reason}


async def resume_revisions(ctx: Ctx, resume_id: uuid.UUID) -> list[m.ResumeRevision]:
    await owned(ctx, m.Resume, resume_id, what="resume")
    return list((await ctx.db.execute(select(m.ResumeRevision).where(
        m.ResumeRevision.resume_id == resume_id, m.ResumeRevision.tenant_id == ctx.tenant_id)
        .order_by(m.ResumeRevision.revision_no.desc()))).scalars())


async def get_resume_revision(ctx: Ctx, revision_id: uuid.UUID) -> tuple[m.Resume, m.ResumeRevision]:
    rev = (await ctx.db.execute(select(m.ResumeRevision).where(m.ResumeRevision.id == revision_id,
                                                               m.ResumeRevision.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    if rev is None:
        raise NotFound("resume revision not found")
    resume = await owned(ctx, m.Resume, rev.resume_id, what="resume")
    return resume, rev


async def diff_resume(ctx: Ctx, resume_id: uuid.UUID, a: int, b: int) -> list[dict[str, Any]]:
    revs = {r.revision_no: r for r in await resume_revisions(ctx, resume_id)}
    if a not in revs or b not in revs:
        raise NotFound("revision not found")
    return diff_content(revs[a].content, revs[b].content)


async def delete_resume(ctx: Ctx, resume_id: uuid.UUID) -> None:
    resume = await owned(ctx, m.Resume, resume_id, lock=True, what="resume")
    pinned = (await ctx.db.execute(select(func.count()).select_from(m.ResumeRevision).where(
        m.ResumeRevision.resume_id == resume.id, m.ResumeRevision.pinned.is_(True)))).scalar_one()
    if pinned:
        raise Conflict("a revision of this resume was submitted and is kept as history")
    await ctx.db.delete(resume)
    await audit(ctx, "resume.deleted", "resume", resume_id, {})


async def list_resumes(ctx: Ctx, kind: str | None = None, job_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    stmt = select(m.Resume, m.ResumeRevision).outerjoin(
        m.ResumeRevision, m.ResumeRevision.id == m.Resume.current_revision_id).where(
        m.Resume.tenant_id == ctx.tenant_id, m.Resume.user_id == ctx.user_id)
    if kind:
        stmt = stmt.where(m.Resume.kind == kind)
    if job_id:
        stmt = stmt.where(m.Resume.job_id == job_id)
    out = []
    for r, rev in (await ctx.db.execute(stmt.order_by(m.Resume.updated_at.desc()))).all():
        out.append({"id": str(r.id), "name": r.name, "kind": r.kind, "variant_key": r.variant_key, "length": r.length,
                    "job_id": str(r.job_id) if r.job_id else None, "employer_id": str(r.employer_id) if r.employer_id else None,
                    "application_id": str(r.application_id) if r.application_id else None,
                    "updated_at": r.updated_at.isoformat(), "current_revision": revision_view(rev) if rev else None})
    return out


def revision_view(rev: m.ResumeRevision | m.CoverLetterRevision, *, full: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": str(rev.id), "revision_no": rev.revision_no, "content_hash": rev.content_hash,
        "created_at": rev.created_at.isoformat(), "created_by": rev.created_by, "pinned": rev.pinned,
        "filename_base": rev.filename_base,
        "docx_document_id": str(rev.docx_document_id) if rev.docx_document_id else None,
        "pdf_document_id": str(rev.pdf_document_id) if rev.pdf_document_id else None,
    }
    if isinstance(rev, m.ResumeRevision):
        d.update({"export_status": rev.export_status, "note": rev.note,
                  "ats_status": (rev.ats_report or {}).get("status")})
        if full:
            d.update({"ats_report": rev.ats_report})
    else:
        d["export_status"] = (rev.quality or {}).get("export", {}).get("status", "pending")
    if full:
        d.update({"content": rev.content, "quality": rev.quality})
    return d


# ----------------------------------------------------------------------------- cover letters


async def _store_letter_revision(ctx: Ctx, letter: m.CoverLetter, content: LetterContent, *, created_by: str) -> m.CoverLetterRevision:
    facts = await profile.publishable_facts(ctx)
    problems = validate_letter(content, facts)
    if problems:
        await audit(ctx, "letter.rejected_unsupported", "cover_letter", letter.id, {"problems": len(problems)})
        await ctx.db.commit()
        raise Unprocessable("the letter contains personal claims without verified, disclosure-approved evidence",
                            code="unsupported_claims", detail=problems)
    data = content.model_dump(mode="json")
    rev = m.CoverLetterRevision(
        tenant_id=ctx.tenant_id, cover_letter_id=letter.id,
        revision_no=await _next_revision_no(ctx, m.CoverLetterRevision, m.CoverLetterRevision.cover_letter_id, letter.id),
        content=data, content_hash=content_hash(data), created_by=created_by)
    ctx.db.add(rev)
    await ctx.db.flush()
    docx_bytes, pdf_bytes = await asyncio.gather(asyncio.to_thread(render.render_letter_docx, content),
                                                 asyncio.to_thread(render.render_letter_pdf, content))
    report = await asyncio.to_thread(ats.validate_letter_exports, content, docx_bytes, pdf_bytes)
    text = content.plain_text()
    rev.quality = {"export": report, "readability": ats.readability(text), "words": len(text.split()),
                   "grammar": ats.grammar_checks([c.text for c in content.paragraphs])}
    base = render.export_basename(content.name, content.employer or "General", f"CoverLetter {content.role_title or ''}",
                                  utcnow().date(), rev.revision_no)
    rev.filename_base = base
    if report["status"] == "ok":
        meta = {"cover_letter_id": str(letter.id), "revision_no": rev.revision_no, "content_hash": rev.content_hash}
        d1 = await profile.store_generated(ctx, filename=base + ".docx", data=docx_bytes, mime=DOCX_MIME,
                                           kind="letter_export", application_id=letter.application_id, meta=meta)
        d2 = await profile.store_generated(ctx, filename=base + ".pdf", data=pdf_bytes, mime="application/pdf",
                                           kind="letter_export", application_id=letter.application_id, meta=meta)
        rev.docx_document_id, rev.pdf_document_id = d1.id, d2.id
    letter.current_revision_id = rev.id
    await ctx.db.flush()
    if letter.application_id is not None and created_by != "agent:cover_letters":
        from . import applications  # late import: applications depends on this module

        await applications.on_document_changed(ctx, letter.application_id, "cover letter")
    return rev


async def generate_letter(ctx: Ctx, *, job_id: uuid.UUID, application_id: uuid.UUID | None = None,
                          recipient_name: str | None = None, letter_id: uuid.UUID | None = None
                          ) -> tuple[m.CoverLetter, m.CoverLetterRevision]:
    job = await owned(ctx, m.Job, job_id, what="job")
    jd, _ = await jd_terms(ctx, job)
    facts = await profile.publishable_facts(ctx)
    if not any(f.fact_type == "employment" for f in facts):
        raise Unprocessable("verify and approve your career facts before generating a letter",
                            code="insufficient_verified_facts")
    async with agent_run(ctx, "cover_letters", input={"job_id": str(job_id)}, application_id=application_id) as run:
        content = await asyncio.to_thread(build_cover_letter, facts, jd, recipient_name=recipient_name)
        if letter_id is not None:
            letter = await owned(ctx, m.CoverLetter, letter_id, lock=True, what="cover letter")
        else:
            letter = m.CoverLetter(tenant_id=ctx.tenant_id, user_id=ctx.user_id,
                                   name=f"Cover letter — {job.employer_name or job.title}"[:200], job_id=job.id,
                                   employer_id=job.employer_id, application_id=application_id)
            ctx.db.add(letter)
            await ctx.db.flush()
        rev = await _store_letter_revision(ctx, letter, content, created_by="agent:cover_letters")
        run.output = {"cover_letter_id": str(letter.id), "revision_no": rev.revision_no}
        run.decision = "personalised from verified facts and the job description terms"
    await audit(ctx, "letter.generated", "cover_letter", letter.id, {"revision_no": rev.revision_no})
    return letter, rev


async def edit_letter(ctx: Ctx, letter_id: uuid.UUID, content: dict[str, Any]) -> m.CoverLetterRevision:
    letter = await owned(ctx, m.CoverLetter, letter_id, lock=True, what="cover letter")
    try:
        parsed = LetterContent(**content)
    except ValueError as e:
        raise Unprocessable("letter content is not valid", detail=str(e).splitlines()[:5]) from e
    rev = await _store_letter_revision(ctx, letter, parsed, created_by=ctx.actor)
    await audit(ctx, "letter.edited", "cover_letter", letter.id, {"revision_no": rev.revision_no})
    return rev


async def letter_revisions(ctx: Ctx, letter_id: uuid.UUID) -> list[m.CoverLetterRevision]:
    await owned(ctx, m.CoverLetter, letter_id, what="cover letter")
    return list((await ctx.db.execute(select(m.CoverLetterRevision).where(
        m.CoverLetterRevision.cover_letter_id == letter_id, m.CoverLetterRevision.tenant_id == ctx.tenant_id)
        .order_by(m.CoverLetterRevision.revision_no.desc()))).scalars())


async def rollback_letter(ctx: Ctx, letter_id: uuid.UUID, revision_no: int) -> m.CoverLetterRevision:
    letter = await owned(ctx, m.CoverLetter, letter_id, lock=True, what="cover letter")
    old = next((r for r in await letter_revisions(ctx, letter_id) if r.revision_no == revision_no), None)
    if old is None:
        raise NotFound("revision not found")
    return await _store_letter_revision(ctx, letter, LetterContent(**old.content), created_by=ctx.actor)


async def list_letters(ctx: Ctx, job_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    stmt = select(m.CoverLetter, m.CoverLetterRevision).outerjoin(
        m.CoverLetterRevision, m.CoverLetterRevision.id == m.CoverLetter.current_revision_id).where(
        m.CoverLetter.tenant_id == ctx.tenant_id, m.CoverLetter.user_id == ctx.user_id)
    if job_id:
        stmt = stmt.where(m.CoverLetter.job_id == job_id)
    return [{"id": str(c.id), "name": c.name, "job_id": str(c.job_id) if c.job_id else None,
             "employer_id": str(c.employer_id) if c.employer_id else None,
             "application_id": str(c.application_id) if c.application_id else None,
             "updated_at": c.updated_at.isoformat(), "current_revision": revision_view(rev) if rev else None}
            for c, rev in (await ctx.db.execute(stmt.order_by(m.CoverLetter.updated_at.desc()))).all()]


async def resumes_for_scope(ctx: Ctx) -> list[m.Resume]:
    return list((await ctx.db.execute(scoped(ctx, m.Resume))).scalars())
