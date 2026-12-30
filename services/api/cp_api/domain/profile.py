"""Candidate memory: documents, source-traceable facts, conflicts, preferences and the case library."""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import subprocess
import uuid
from datetime import date
from typing import Any, Literal

from cp_contracts import Confidentiality, FactStatus, Topic
from cp_contracts.taxonomy import TOPICS
from cp_docs.claims import PFact
from cp_docs.extract import FactView, detect_conflicts, extract_facts
from cp_docs.parse import ALLOWED, Page, RejectedUpload, parse_document, scan, sniff
from cp_policies.scoring import CandidateFacts, Evidence, Weights
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, emit, notify, owned, sanitize_filename, scoped, storage, utcnow
from ..errors import AppError, Conflict, Forbidden, Unprocessable
from ..security import canonical_json
from .runs import agent_run

DOC_KINDS = {"resume", "letter", "certificate", "education", "project", "achievement", "review", "portfolio",
             "profile_export", "job_description", "other"}
FACT_TYPES = {"identity", "contact", "summary", "employment", "achievement", "metric", "education", "certification",
              "skill", "industry", "project", "award", "preference", "other"}


# ----------------------------------------------------------------------------- preferences


class Prefs(BaseModel):
    """Candidate-editable search and disclosure preferences."""

    target_roles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    remote_countries: list[str] = Field(default_factory=list)
    international: list[str] = Field(default_factory=list)
    work_modes: list[Literal["onsite", "hybrid", "remote"]] = Field(default_factory=list)
    relocation_ok: bool | None = None
    salary_min: float | None = Field(default=None, ge=0)
    salary_currency: str | None = Field(default=None, max_length=8)
    salary_period: Literal["year", "month", "day", "hour"] | None = None
    notice_days: int | None = Field(default=None, ge=0, le=365)
    work_authorization: list[str] = Field(default_factory=list)
    accepts_contract: bool | None = None
    excluded_employers: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=lambda: list(TOPICS))
    weights: Weights = Field(default_factory=Weights)
    timezone: str = "Asia/Kolkata"
    answer_language: str = "en"
    theme: Literal["system", "light", "dark"] = "system"

    @field_validator("target_roles", "locations", "excluded_employers", "remote_countries", "international")
    @classmethod
    def _strip(cls, v: list[str]) -> list[str]:
        return [x.strip() for x in v if x and x.strip()][:60]


async def get_prefs(ctx: Ctx) -> Prefs:
    row = (await ctx.db.execute(scoped(ctx, m.Preference))).scalar_one_or_none()
    return Prefs(**(row.data if row else {}))


async def put_prefs(ctx: Ctx, prefs: Prefs) -> Prefs:
    data = prefs.model_dump(mode="json")
    stmt = pg_insert(m.Preference).values(tenant_id=ctx.tenant_id, user_id=ctx.user_id, data=data)
    # merged, not replaced: the row also keeps settings owned by other screens (e.g. the time-saved assumptions)
    await ctx.db.execute(stmt.on_conflict_do_update(index_elements=["tenant_id", "user_id"], set_={
        "data": m.Preference.data.op("||")(stmt.excluded.data), "updated_at": func.now()}))
    await audit(ctx, "preferences.updated", "preference", ctx.user_id, {"keys": sorted(data)})
    await emit(ctx, Topic.FACT_CHANGED, {"reason": "preferences"})
    return prefs


# ----------------------------------------------------------------------------- uploads


def ocr_image(image: bytes) -> str:
    """OCR through the local Tesseract binary (no network). Returns '' when it is not installed."""
    exe = shutil.which("tesseract")
    if not exe or not get_settings().ocr_enabled:
        return ""
    try:
        out = subprocess.run([exe, "stdin", "stdout", "-l", "eng", "--psm", "6"], input=image,  # noqa: S603
                             capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.decode("utf-8", "replace") if out.returncode == 0 else ""


async def storage_used(ctx: Ctx) -> int:
    v = (await ctx.db.execute(
        select(func.coalesce(func.sum(m.Document.size), 0)).where(
            m.Document.tenant_id == ctx.tenant_id, m.Document.user_id == ctx.user_id,
            m.Document.deleted_at.is_(None)))).scalar_one()
    return int(v)


async def upload_document(ctx: Ctx, *, filename: str, data: bytes, kind: str = "resume",
                          confidentiality: str = Confidentiality.RESTRICTED) -> m.Document:
    """Validate, scan, parse and store an upload. Nothing is stored when validation or the scan fails."""
    s = get_settings()
    if kind not in DOC_KINDS:
        raise Unprocessable("unknown document kind", detail=sorted(DOC_KINDS))
    Confidentiality(confidentiality)
    if not data:
        raise Unprocessable("the file is empty", code="upload_rejected")
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise AppError(f"files larger than {s.max_upload_mb} MB are not accepted", code="too_large", status=413)
    if await storage_used(ctx) + len(data) > s.user_storage_quota_mb * 1024 * 1024:
        raise AppError("storage quota exceeded", code="quota_exceeded", status=413)
    safe_name = sanitize_filename(filename, "upload")
    try:
        ext = sniff(data, safe_name)
        result = scan(data, ext)
        if result["status"] != "clean":
            raise RejectedUpload("the file failed the security scan: " + "; ".join(result["findings"]), "scan_blocked")
        parsed = await asyncio.to_thread(parse_document, data, safe_name, ocr=ocr_image)
    except RejectedUpload as e:
        await audit(ctx, "document.rejected", "document", None, {"filename": safe_name, "reason": e.code})
        await ctx.db.commit()
        raise Unprocessable(str(e), code="upload_rejected", detail={"reason": e.code}) from e
    sha = hashlib.sha256(data).hexdigest()
    existing = (await ctx.db.execute(scoped(ctx, m.Document).where(
        m.Document.sha256 == sha, m.Document.deleted_at.is_(None), m.Document.origin == "upload"))).scalars().first()
    if existing is not None:
        if (existing.kind, existing.confidentiality) != (kind, confidentiality):
            raise Conflict(f"this file is already stored as {existing.confidentiality} {existing.kind}; delete it first to upload it differently")
        return existing
    key = storage().put(ctx.tenant_id, ctx.user_id, data)
    doc = m.Document(tenant_id=ctx.tenant_id, user_id=ctx.user_id, kind=kind, filename=safe_name, mime=ALLOWED[ext],
                     size=len(data), sha256=sha, storage_key=key, page_count=len(parsed.pages),
                     scan_status=result["status"], scan_detail=result, confidentiality=confidentiality,
                     status="parsed", origin="upload", meta={"warnings": parsed.warnings, **parsed.meta})
    ctx.db.add(doc)
    await ctx.db.flush()
    for p in parsed.pages:
        ctx.db.add(m.DocumentPage(tenant_id=ctx.tenant_id, document_id=doc.id, page_no=p.page_no, text=p.text, ocr=p.ocr))
    await ctx.db.flush()
    await audit(ctx, "document.uploaded", "document", doc.id, {"kind": kind, "mime": doc.mime, "pages": doc.page_count,
                                                            "sha256": sha})
    await emit(ctx, Topic.DOCUMENT_INGESTED, {"document_id": str(doc.id), "kind": kind})
    return doc


async def store_generated(ctx: Ctx, *, filename: str, data: bytes, mime: str, kind: str,
                          application_id: uuid.UUID | None = None, meta: dict[str, Any] | None = None) -> m.Document:
    """Store a file produced by the platform (exports, reports)."""
    key = storage().put(ctx.tenant_id, ctx.user_id, data)
    doc = m.Document(tenant_id=ctx.tenant_id, user_id=ctx.user_id, kind=kind, filename=sanitize_filename(filename),
                     mime=mime, size=len(data), sha256=hashlib.sha256(data).hexdigest(), storage_key=key,
                     status="stored", origin="generated", application_id=application_id, meta=meta or {},
                     confidentiality=Confidentiality.RESTRICTED)
    ctx.db.add(doc)
    await ctx.db.flush()
    return doc


async def read_document(ctx: Ctx, doc_id: uuid.UUID | str) -> tuple[m.Document, bytes]:
    doc = await owned(ctx, m.Document, doc_id, what="document")
    if doc.deleted_at is not None:
        raise AppError("document not found", code="not_found", status=404)
    return doc, storage().get(ctx.tenant_id, doc.storage_key)


async def document_pages(ctx: Ctx, doc_id: uuid.UUID) -> list[m.DocumentPage]:
    await owned(ctx, m.Document, doc_id, what="document")
    return list((await ctx.db.execute(
        select(m.DocumentPage).where(m.DocumentPage.document_id == doc_id, m.DocumentPage.tenant_id == ctx.tenant_id)
        .order_by(m.DocumentPage.page_no))).scalars())


async def delete_document(ctx: Ctx, doc_id: uuid.UUID) -> dict[str, int]:
    """Delete a document, its stored bytes, page text and every unverified fact derived only from it."""
    doc = await owned(ctx, m.Document, doc_id, lock=True, what="document")
    pinned = (await ctx.db.execute(
        select(func.count()).select_from(m.ResumeRevision).where(
            m.ResumeRevision.pinned.is_(True),
            or_(m.ResumeRevision.pdf_document_id == doc.id, m.ResumeRevision.docx_document_id == doc.id)))).scalar_one()
    if pinned:
        raise Conflict("this file belongs to a submitted application and is kept as submission history")
    facts = (await ctx.db.execute(scoped(ctx, m.CareerFact).where(m.CareerFact.source_document_id == doc.id))).scalars().all()
    removed = 0
    for f in facts:
        if f.status in (FactStatus.UNVERIFIED, FactStatus.CONFLICTING, FactStatus.REJECTED):
            await ctx.db.delete(f)
            removed += 1
    storage().delete(ctx.tenant_id, doc.storage_key)
    await ctx.db.delete(doc)
    await ctx.db.flush()
    await refresh_conflicts(ctx)
    await audit(ctx, "document.deleted", "document", doc_id, {"facts_removed": removed})
    await emit(ctx, Topic.DOCUMENT_DELETED, {"document_id": str(doc_id)})
    return {"facts_removed": removed}


# ----------------------------------------------------------------------------- facts


def _fact_hash(fact_type: str, title: str, statement: str, value: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json([fact_type, title.strip().lower(), statement.strip().lower(), value]).encode()).hexdigest()


def fact_snapshot(f: m.CareerFact) -> dict[str, Any]:
    return {
        "fact_type": f.fact_type, "topic": f.topic, "title": f.title, "statement": f.statement, "value": f.value,
        "start_date": f.start_date.isoformat() if f.start_date else None,
        "end_date": f.end_date.isoformat() if f.end_date else None, "is_current": f.is_current,
        "expires_on": f.expires_on.isoformat() if f.expires_on else None, "confidentiality": f.confidentiality,
        "disclosure_approved": f.disclosure_approved, "status": f.status, "confidence": f.confidence,
    }


async def _revise(ctx: Ctx, f: m.CareerFact, reason: str) -> None:
    ctx.db.add(m.FactRevision(tenant_id=ctx.tenant_id, fact_id=f.id, revision=f.revision, snapshot=fact_snapshot(f),
                              changed_by=ctx.actor, reason=reason[:200]))
    f.revision += 1


async def extract_document(ctx: Ctx, doc_id: uuid.UUID) -> dict[str, Any]:
    """Run profile extraction on a parsed document. New facts are always *unverified*."""
    doc = await owned(ctx, m.Document, doc_id, what="document")
    pages = await document_pages(ctx, doc.id)
    async with agent_run(ctx, "profile_extraction", input={"document_id": str(doc.id), "pages": len(pages)}) as run:
        extracted = await asyncio.to_thread(
            extract_facts, [Page(p.page_no, p.text, p.ocr) for p in pages], doc_kind=doc.kind)
        stored = list((await ctx.db.execute(scoped(ctx, m.CareerFact))).scalars())
        existing = {f.content_hash for f in stored}
        order = list(Confidentiality)  # public, restricted, confidential
        created: list[m.CareerFact] = []
        for ef in extracted:
            h = hashlib.sha256(ef.content_key().encode()).hexdigest()
            for old in stored:
                # the stricter label wins, also on a fact that outlived its document or whose hash changed in an edit
                same = old.content_hash == h or (old.fact_type, old.title, old.statement) == (ef.fact_type, ef.title[:300], ef.statement)
                if same and order.index(Confidentiality(old.confidentiality)) < order.index(Confidentiality(doc.confidentiality)):
                    await _revise(ctx, old, "read again from a document with a stricter label")
                    old.confidentiality = doc.confidentiality
                    old.disclosure_approved = old.disclosure_approved and doc.confidentiality != Confidentiality.CONFIDENTIAL
            if h in existing:
                continue
            existing.add(h)
            fact = m.CareerFact(
                tenant_id=ctx.tenant_id, user_id=ctx.user_id, fact_type=ef.fact_type, topic=ef.topic, title=ef.title[:300],
                statement=ef.statement, value=ef.value, source_document_id=doc.id, source_page=ef.page,
                source_excerpt=ef.excerpt, confidence=ef.confidence, start_date=ef.start_date, end_date=ef.end_date,
                is_current=ef.is_current, expires_on=ef.expires_on, confidentiality=doc.confidentiality,
                status=FactStatus.UNVERIFIED, origin="import", content_hash=h)
            ctx.db.add(fact)
            created.append(fact)
        await ctx.db.flush()
        conflicts = await refresh_conflicts(ctx)
        run.output = {"facts_created": len(created), "facts_seen": len(extracted), "open_conflicts": conflicts["open"]}
        run.decision = "facts stored as unverified; the candidate must verify them before use"
        run.evidence = [{"fact_id": str(f.id), "page": f.source_page} for f in created[:50]]
    await audit(ctx, "facts.extracted", "document", doc.id, run.output)
    await emit(ctx, Topic.FACT_CHANGED, {"reason": "extraction", "document_id": str(doc.id)})
    return {**run.output, "fact_ids": [str(f.id) for f in created]}


async def refresh_conflicts(ctx: Ctx, today: date | None = None) -> dict[str, int]:
    """Recompute conflicts across all non-rejected facts and keep fact status in step with them."""
    facts = list((await ctx.db.execute(scoped(ctx, m.CareerFact).where(m.CareerFact.status != FactStatus.REJECTED))).scalars())
    views = [FactView(id=str(f.id), fact_type=f.fact_type, title=f.title, value=f.value, start_date=f.start_date,
                      end_date=f.end_date, is_current=f.is_current, expires_on=f.expires_on, status=f.status,
                      source_document_id=str(f.source_document_id) if f.source_document_id else None) for f in facts]
    found = detect_conflicts(views, today or utcnow().date())
    current = {c.fingerprint: c for c in found}
    rows = {r.fingerprint: r for r in (await ctx.db.execute(scoped(ctx, m.FactConflict))).scalars()}
    new = 0
    for fp, c in current.items():
        if fp not in rows:
            ctx.db.add(m.FactConflict(tenant_id=ctx.tenant_id, user_id=ctx.user_id, kind=c.kind, fact_ids=c.fact_ids,
                                      description=c.description, fingerprint=fp))
            new += 1
        elif rows[fp].status == "resolved" and rows[fp].resolution == "no longer detected":
            rows[fp].status, rows[fp].resolution = "open", None
    for fp, r in rows.items():
        if fp not in current and r.status == "open":
            r.status, r.resolution = "resolved", "no longer detected"
    await ctx.db.flush()
    open_rows = list((await ctx.db.execute(scoped(ctx, m.FactConflict).where(m.FactConflict.status == "open"))).scalars())
    in_conflict = {fid for r in open_rows if r.kind != "expired_credential" for fid in r.fact_ids}
    expired = {fid for c in found if c.kind == "expired_credential" for fid in c.fact_ids}
    for f in facts:
        fid = str(f.id)
        if fid in expired and f.status != FactStatus.EXPIRED:
            was_verified = f.status == FactStatus.VERIFIED
            await _revise(ctx, f, "credential expiry date has passed")
            f.status = FactStatus.EXPIRED
            if was_verified:
                await notify(ctx, "fact_expired", f"Verified credential has expired: {f.title}", severity="warning",
                             link="/profile", dedupe_key=f"expired:{f.id}:{f.revision}")
        elif fid in in_conflict and f.status == FactStatus.UNVERIFIED:
            f.status = FactStatus.CONFLICTING
        elif fid not in in_conflict and f.status == FactStatus.CONFLICTING:
            f.status = FactStatus.UNVERIFIED
        elif fid not in expired and f.status == FactStatus.EXPIRED:
            f.status = FactStatus.UNVERIFIED
    if new:
        await notify(ctx, "fact_conflict", f"{new} new conflict(s) found in your career evidence", severity="warning",
                     link="/profile?tab=conflicts", dedupe_key=f"conflicts:{sorted(current)[0][:16]}:{len(current)}")
    await ctx.db.flush()
    return {"open": len(open_rows), "new": new}


class FactIn(BaseModel):
    fact_type: str
    title: str = Field(min_length=1, max_length=300)
    statement: str = Field(min_length=1, max_length=4000)
    topic: str | None = None
    value: dict[str, Any] = Field(default_factory=dict)
    start_date: date | None = None
    end_date: date | None = None
    is_current: bool = False
    expires_on: date | None = None
    confidentiality: Confidentiality = Confidentiality.RESTRICTED

    @field_validator("fact_type")
    @classmethod
    def _ft(cls, v: str) -> str:
        if v not in FACT_TYPES:
            raise ValueError("unknown fact type")
        return v


class FactPatch(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    statement: str | None = Field(default=None, max_length=4000)
    topic: str | None = None
    value: dict[str, Any] | None = None
    start_date: date | None = None
    end_date: date | None = None
    is_current: bool | None = None
    expires_on: date | None = None
    confidentiality: Confidentiality | None = None
    reason: str = ""


async def create_fact(ctx: Ctx, body: FactIn, *, origin: str = "manual") -> m.CareerFact:
    h = _fact_hash(body.fact_type, body.title, body.statement, body.value)
    dup = (await ctx.db.execute(scoped(ctx, m.CareerFact).where(m.CareerFact.content_hash == h))).scalars().first()
    if dup is not None:
        return dup
    f = m.CareerFact(tenant_id=ctx.tenant_id, user_id=ctx.user_id, fact_type=body.fact_type, topic=body.topic,
                     title=body.title, statement=body.statement, value=body.value, start_date=body.start_date,
                     end_date=body.end_date, is_current=body.is_current, expires_on=body.expires_on,
                     confidentiality=body.confidentiality.value, confidence=0.5, status=FactStatus.UNVERIFIED,
                     origin=origin, content_hash=h)
    ctx.db.add(f)
    await ctx.db.flush()
    await refresh_conflicts(ctx)
    await audit(ctx, "fact.created", "fact", f.id, {"type": f.fact_type, "origin": origin})
    await emit(ctx, Topic.FACT_CHANGED, {"fact_id": str(f.id), "reason": "created"})
    return f


def _candidate_only(ctx: Ctx, what: str) -> None:
    if not ctx.human:
        # agents, policies and workers can propose; only the candidate decides what is true about them
        raise Forbidden(f"only the candidate can {what}")


async def update_fact(ctx: Ctx, fact_id: uuid.UUID, patch: FactPatch) -> m.CareerFact:
    _candidate_only(ctx, "edit facts")
    f = await owned(ctx, m.CareerFact, fact_id, lock=True, what="fact")
    changes = patch.model_dump(exclude_unset=True, exclude={"reason"})
    if not changes:
        return f
    was_verified = f.status == FactStatus.VERIFIED
    await _revise(ctx, f, patch.reason or "edited by candidate")
    for k, v in changes.items():
        setattr(f, k, v.value if isinstance(v, Confidentiality) else v)
    f.content_hash = _fact_hash(f.fact_type, f.title, f.statement, f.value)
    content_changed = bool(set(changes) - {"confidentiality"})
    if was_verified and content_changed:
        # an edited fact is no longer the statement that was verified
        f.status, f.verified_at, f.verified_by = FactStatus.UNVERIFIED, None, None
    await ctx.db.flush()
    await refresh_conflicts(ctx)
    await audit(ctx, "fact.updated", "fact", f.id, {"fields": sorted(changes), "reverification_needed": was_verified and content_changed})
    await emit(ctx, Topic.FACT_CHANGED, {"fact_id": str(f.id), "reason": "updated"})
    return f


async def verify_facts(ctx: Ctx, fact_ids: list[uuid.UUID], *, disclosure_approved: bool | None = None) -> dict[str, Any]:
    _candidate_only(ctx, "verify facts")
    done, skipped = [], []
    for fid in fact_ids:
        f = await owned(ctx, m.CareerFact, fid, lock=True, what="fact")
        if f.status in (FactStatus.CONFLICTING, FactStatus.EXPIRED):
            skipped.append({"id": str(f.id), "reason": f"fact is {f.status}; resolve it first"})
            continue
        if f.status != FactStatus.VERIFIED:
            await _revise(ctx, f, "verified by candidate")
            f.status, f.verified_at, f.verified_by, f.confidence = FactStatus.VERIFIED, utcnow(), ctx.user_id, 1.0
        if disclosure_approved is not None:
            f.disclosure_approved = disclosure_approved and f.confidentiality != Confidentiality.CONFIDENTIAL
        done.append(str(f.id))
    await ctx.db.flush()
    await audit(ctx, "fact.verified", "fact", None, {"count": len(done), "skipped": len(skipped),
                                                   "disclosure_approved": disclosure_approved})
    await emit(ctx, Topic.FACT_CHANGED, {"reason": "verified", "count": len(done)})
    return {"verified": done, "skipped": skipped}


async def accept_document(ctx: Ctx, doc_id: uuid.UUID) -> dict[str, Any]:
    """The candidate vouches for a whole document: verify what was read from it and fill empty preferences.

    Contradicting and expired facts still wait for a decision; preferences already set are never changed."""
    _candidate_only(ctx, "accept a document as correct")
    facts = await list_facts(ctx, document_id=doc_id, limit=2000)
    result = await verify_facts(ctx, [f.id for f in facts if f.status == FactStatus.UNVERIFIED], disclosure_approved=True)
    verified = [f for f in facts if f.status == FactStatus.VERIFIED]
    found = {
        "target_roles": [f.value.get("title") for f in verified if f.fact_type == "employment" and f.is_current],
        "locations": [f.value["city"].title() for f in verified if f.fact_type == "contact" and f.value.get("city")],
        "industries": [f.value.get("industry_key") for f in verified if f.fact_type == "industry"],
    }
    prefs = (await get_prefs(ctx)).model_dump()
    filled = {k: list(dict.fromkeys(x for x in v if x)) for k, v in found.items() if not prefs[k] and any(v)}
    if filled:
        await put_prefs(ctx, Prefs(**{**prefs, **filled}))
    waiting = sum(f.status in (FactStatus.CONFLICTING, FactStatus.EXPIRED) for f in facts)
    return {"verified": len(result["verified"]), "waiting": waiting, "preferences_filled": sorted(filled)}


async def set_fact_status(ctx: Ctx, fact_id: uuid.UUID, action: Literal["reject", "restore", "approve_disclosure",
                                                                         "revoke_disclosure"]) -> m.CareerFact:
    _candidate_only(ctx, "change fact status")
    f = await owned(ctx, m.CareerFact, fact_id, lock=True, what="fact")
    await _revise(ctx, f, action)
    if action == "reject":
        f.status, f.disclosure_approved = FactStatus.REJECTED, False
    elif action == "restore":
        f.status = FactStatus.UNVERIFIED
    elif action == "approve_disclosure":
        if f.confidentiality == Confidentiality.CONFIDENTIAL:
            raise Unprocessable("confidential facts cannot be approved for disclosure; lower the confidentiality first")
        f.disclosure_approved = True
    else:
        f.disclosure_approved = False
    await ctx.db.flush()
    await refresh_conflicts(ctx)
    await audit(ctx, f"fact.{action}", "fact", f.id, {})
    await emit(ctx, Topic.FACT_CHANGED, {"fact_id": str(f.id), "reason": action})
    return f


async def list_facts(ctx: Ctx, *, fact_type: str | None = None, status: str | None = None, topic: str | None = None,
                     q: str | None = None, document_id: uuid.UUID | None = None, limit: int = 500) -> list[m.CareerFact]:
    stmt = scoped(ctx, m.CareerFact)
    if fact_type:
        stmt = stmt.where(m.CareerFact.fact_type == fact_type)
    if status:
        stmt = stmt.where(m.CareerFact.status == status)
    if topic:
        stmt = stmt.where(m.CareerFact.topic == topic)
    if document_id:
        stmt = stmt.where(m.CareerFact.source_document_id == document_id)
    if q:
        like = f"%{q.strip()[:80]}%"
        stmt = stmt.where(or_(m.CareerFact.title.ilike(like), m.CareerFact.statement.ilike(like)))
    stmt = stmt.order_by(m.CareerFact.fact_type, m.CareerFact.start_date.desc().nulls_last(), m.CareerFact.created_at, m.CareerFact.id)  # the id settles ties: one import stores many facts at one instant
    return list((await ctx.db.execute(stmt.limit(min(limit, 2000)))).scalars())


async def fact_history(ctx: Ctx, fact_id: uuid.UUID) -> list[m.FactRevision]:
    await owned(ctx, m.CareerFact, fact_id, what="fact")
    return list((await ctx.db.execute(select(m.FactRevision).where(
        m.FactRevision.fact_id == fact_id, m.FactRevision.tenant_id == ctx.tenant_id)
        .order_by(m.FactRevision.revision.desc()))).scalars())


async def resolve_conflict(ctx: Ctx, conflict_id: uuid.UUID, *, action: Literal["resolve", "dismiss"],
                           resolution: str = "", reject_fact_ids: list[uuid.UUID] | None = None) -> m.FactConflict:
    _candidate_only(ctx, "resolve conflicts")
    c = await owned(ctx, m.FactConflict, conflict_id, lock=True, what="conflict")
    for fid in reject_fact_ids or []:
        if str(fid) not in c.fact_ids:
            raise Unprocessable("that fact is not part of this conflict")
        f = await owned(ctx, m.CareerFact, fid, lock=True, what="fact")
        await _revise(ctx, f, f"rejected while resolving conflict {c.id}")
        f.status, f.disclosure_approved = FactStatus.REJECTED, False
    c.status = "resolved" if action == "resolve" else "dismissed"
    c.resolution = resolution or ("dismissed by candidate" if action == "dismiss" else "resolved by candidate")
    await ctx.db.flush()
    await refresh_conflicts(ctx)
    await audit(ctx, f"conflict.{action}", "fact_conflict", c.id, {"rejected": len(reject_fact_ids or [])})
    return c


# ----------------------------------------------------------------------------- onboarding draft

ONBOARDING_DRAFT: list[dict[str, Any]] = [
    {"fact_type": "identity", "title": "Full name", "statement": "Vishal Mangela", "value": {"name": "Vishal Mangela"}},
    {"fact_type": "contact", "title": "Location", "statement": "Mumbai", "value": {"city": "mumbai"}},
    {"fact_type": "education", "title": "B.Sc. IT", "statement": "B.Sc. IT",
     "value": {"level": "bachelor", "level_label": "Bachelor's degree", "degree_text": "B.Sc. IT"}},
    {"fact_type": "metric", "title": "Total experience", "statement": "17+ years of professional experience",
     "value": {"metric": "total_experience_years", "number": 17}},
    {"fact_type": "metric", "title": "Leadership experience", "statement": "Approximately 10 years in leadership roles",
     "topic": "leadership", "value": {"metric": "leadership_years", "number": 10, "approximate": True}},
]
ONBOARDING_PREFS = {
    "target_roles": ["Head of Cloud Operations", "AVP Cloud Infrastructure", "VP Managed Services", "Director Cloud Delivery",
                     "Head of Cloud Engineering", "Cloud Practice Head", "Head of AIOps", "Digital Transformation Leader",
                     "Principal Cloud Architect", "Enterprise Cloud Architect", "CIO", "CTO"],
    "locations": ["Mumbai", "Navi Mumbai", "Pune", "Bengaluru", "Hyderabad"],
    "remote_countries": ["India"],
    "work_modes": ["onsite", "hybrid", "remote"],
}


async def create_onboarding_draft(ctx: Ctx) -> dict[str, Any]:
    """Optional, editable starting draft. Everything it creates is unverified until the candidate confirms it."""
    _candidate_only(ctx, "create the onboarding draft")
    created = []
    for item in ONBOARDING_DRAFT:
        f = await create_fact(ctx, FactIn(**item), origin="onboarding_draft")
        created.append(str(f.id))
    prefs = await get_prefs(ctx)
    merged = prefs.model_dump()
    for k, v in ONBOARDING_PREFS.items():
        if not merged.get(k):
            merged[k] = v
    await put_prefs(ctx, Prefs(**merged))
    return {"fact_ids": created, "status": "unverified", "note": "review, edit and verify each item before it is used"}


# ----------------------------------------------------------------------------- views for other modules


def _usable(f: m.CareerFact) -> bool:
    return f.status == FactStatus.VERIFIED


async def verified_facts(ctx: Ctx) -> list[m.CareerFact]:
    return list((await ctx.db.execute(scoped(ctx, m.CareerFact).where(m.CareerFact.status == FactStatus.VERIFIED)
                                      .order_by(m.CareerFact.created_at, m.CareerFact.id))).scalars())


# Which fact is shown first as evidence for a score: a specific accomplishment before a bare skill entry.
_EVIDENCE_RANK = {"achievement": 0, "metric": 1, "project": 2, "employment": 2, "certification": 2, "education": 2, "skill": 3}


def evidence_order(f: m.CareerFact) -> tuple[int, str, str, str]:
    """Order facts for scoring by what they say, not by when or with which id they were stored, so that the same
    profile always shows the same evidence (the id only separates facts whose wording is identical)."""
    return (_EVIDENCE_RANK.get(f.fact_type, 4), (f.statement or "").casefold(), (f.title or "").casefold(), str(f.id))


async def publishable_facts(ctx: Ctx) -> list[PFact]:
    """Facts that may appear as personal claims: verified, disclosure-approved and not confidential."""
    out = []
    for f in await verified_facts(ctx):
        if not f.disclosure_approved or f.confidentiality == Confidentiality.CONFIDENTIAL:
            continue
        out.append(PFact(id=str(f.id), fact_type=f.fact_type, title=f.title, statement=f.statement, topic=f.topic,
                         value=f.value or {}, start_date=f.start_date, end_date=f.end_date, is_current=f.is_current,
                         expires_on=f.expires_on, confidentiality=f.confidentiality))
    return out


async def candidate_name(ctx: Ctx) -> str:
    for f in await verified_facts(ctx):
        if f.fact_type == "identity" and f.value.get("name"):
            return str(f.value["name"])
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id))).scalar_one()
    return user.full_name


async def candidate_profile(ctx: Ctx, today: date | None = None) -> tuple[CandidateFacts, str, Prefs]:
    """Build the scoring view from verified facts and preferences, with its content hash."""
    today = today or utcnow().date()
    prefs = await get_prefs(ctx)
    facts = sorted(await verified_facts(ctx), key=evidence_order)
    cf = CandidateFacts(
        preferred_locations=[x.lower() for x in prefs.locations],
        countries=[x.lower() for x in prefs.remote_countries + prefs.international],
        remote_ok=("remote" in prefs.work_modes) if prefs.work_modes else None,
        relocation_ok=prefs.relocation_ok, work_modes=list(prefs.work_modes), salary_min=prefs.salary_min,
        salary_currency=prefs.salary_currency, salary_period=prefs.salary_period, notice_days=prefs.notice_days,
        work_authorization=[x.lower() for x in prefs.work_authorization], accepts_contract=prefs.accepts_contract,
        excluded_employers=prefs.excluded_employers)
    starts: list[date] = []
    ends: list[date] = []
    for f in facts:
        ev = Evidence(fact_id=str(f.id), text=f.statement[:240])
        v = f.value or {}
        if f.fact_type == "skill" and v.get("skill_key"):
            cf.skills.setdefault(v["skill_key"], []).append(ev)
        elif f.fact_type == "achievement":
            for sk in v.get("skills") or []:
                cf.skills.setdefault(sk, []).append(ev)
        elif f.fact_type == "metric":
            n = v.get("number")
            if v.get("metric") == "total_experience_years" and n is not None:
                if cf.total_years is None or n > cf.total_years:
                    cf.total_years = float(n)
                cf.total_years_evidence.append(ev)
            elif v.get("metric") == "leadership_years" and n is not None:
                if cf.leadership_years is None or n > cf.leadership_years:
                    cf.leadership_years = float(n)
                cf.leadership_evidence.append(ev)
            elif v.get("metric") == "team_size" and n is not None:
                cf.max_team_size = max(cf.max_team_size or 0, int(n))
                cf.leadership_evidence.append(ev)
        elif f.fact_type == "industry" and v.get("industry_key"):
            cf.industries.setdefault(v["industry_key"], []).append(ev)
        elif f.fact_type == "certification" and v.get("cert_key"):
            if f.expires_on and f.expires_on < today:
                cf.expired_certs.append(v["cert_key"])
            else:
                cf.certs.setdefault(v["cert_key"], []).append(ev)
        elif f.fact_type == "education" and v.get("level"):
            order = ["diploma", "bachelor", "master", "doctorate"]
            if v["level"] in order and (cf.degree_level is None or order.index(v["level"]) > order.index(cf.degree_level)):
                cf.degree_level = v["level"]
            cf.degree_evidence.append(ev)
        elif f.fact_type == "employment" and f.start_date:
            starts.append(f.start_date)
            ends.append(today if f.is_current or f.end_date is None else f.end_date)
    for f in await list_facts(ctx, fact_type="certification", status=FactStatus.EXPIRED):
        if (f.value or {}).get("cert_key"):
            cf.expired_certs.append(f.value["cert_key"])
    if cf.total_years is None and starts:
        cf.total_years = round((max(ends) - min(starts)).days / 365.25, 1)
        cf.total_years_evidence.append(Evidence(text="computed from verified employment dates"))
    digest = hashlib.sha256(canonical_json({
        "facts": sorted(f"{f.id}:{f.revision}" for f in facts),
        "expired": sorted(set(cf.expired_certs)),
        "prefs": prefs.model_dump(mode="json", exclude={"theme", "answer_language", "topics"}),
    }).encode()).hexdigest()
    return cf, digest, prefs


async def profile_summary(ctx: Ctx) -> dict[str, Any]:
    counts = dict((await ctx.db.execute(
        select(m.CareerFact.status, func.count()).where(m.CareerFact.tenant_id == ctx.tenant_id,
                                                        m.CareerFact.user_id == ctx.user_id).group_by(m.CareerFact.status))).all())
    by_type = dict((await ctx.db.execute(
        select(m.CareerFact.fact_type, func.count()).where(m.CareerFact.tenant_id == ctx.tenant_id,
                                                           m.CareerFact.user_id == ctx.user_id).group_by(m.CareerFact.fact_type))).all())
    docs = (await ctx.db.execute(select(func.count()).select_from(m.Document).where(
        m.Document.tenant_id == ctx.tenant_id, m.Document.user_id == ctx.user_id, m.Document.origin == "upload"))).scalar_one()
    open_conflicts = (await ctx.db.execute(select(func.count()).select_from(m.FactConflict).where(
        m.FactConflict.tenant_id == ctx.tenant_id, m.FactConflict.user_id == ctx.user_id,
        m.FactConflict.status == "open"))).scalar_one()
    publishable = len(await publishable_facts(ctx))
    return {"facts_by_status": counts, "facts_by_type": by_type, "documents": docs, "open_conflicts": open_conflicts,
            "publishable_facts": publishable, "storage_used_bytes": await storage_used(ctx),
            "storage_quota_bytes": get_settings().user_storage_quota_mb * 1024 * 1024}


# ----------------------------------------------------------------------------- case library


class ProjectIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    industry: str | None = None
    problem: str = ""
    constraints: str = ""
    architecture: str = ""
    role: str = ""
    investigation: str = ""
    root_cause: str = ""
    technical_actions: str = ""
    managerial_actions: str = ""
    resolution: str = ""
    impact: str = ""
    lessons: str = ""
    tags: list[str] = Field(default_factory=list)
    evidence_fact_ids: list[uuid.UUID] = Field(default_factory=list)
    customer_name: str | None = None
    customer_identity_cleared: bool = False
    internal_terms: list[str] = Field(default_factory=list)
    confidentiality: Confidentiality = Confidentiality.RESTRICTED


CASE_FIELDS = ["problem", "constraints", "architecture", "role", "investigation", "root_cause", "technical_actions",
               "managerial_actions", "resolution", "impact", "lessons"]


async def save_project(ctx: Ctx, body: ProjectIn, project_id: uuid.UUID | None = None) -> m.Project:
    _candidate_only(ctx, "edit the case library")
    for fid in body.evidence_fact_ids:
        await owned(ctx, m.CareerFact, fid, what="fact")
    data = body.model_dump()
    data["evidence_fact_ids"] = [str(x) for x in body.evidence_fact_ids]
    data["confidentiality"] = body.confidentiality.value
    if project_id is None:
        p = m.Project(tenant_id=ctx.tenant_id, user_id=ctx.user_id, **data)
        ctx.db.add(p)
    else:
        p = await owned(ctx, m.Project, project_id, lock=True, what="case")
        for k, v in data.items():
            setattr(p, k, v)
        if p.status == "verified":
            p.status, p.verified_at = "draft", None  # edited cases must be verified again
    await ctx.db.flush()
    await ctx.db.refresh(p)  # server-side timestamps are read here, not lazily while the response is serialised
    await audit(ctx, "case.saved", "project", p.id, {"new": project_id is None})
    await emit(ctx, Topic.FACT_CHANGED, {"project_id": str(p.id), "reason": "case_saved"})
    return p


async def set_project_status(ctx: Ctx, project_id: uuid.UUID, status: Literal["verified", "draft", "rejected"]) -> m.Project:
    _candidate_only(ctx, "verify cases")
    p = await owned(ctx, m.Project, project_id, lock=True, what="case")
    p.status = status
    p.verified_at = utcnow() if status == "verified" else None
    await ctx.db.flush()
    await ctx.db.refresh(p)  # see save_project: without this the changed row's updated_at is loaded lazily and fails
    await audit(ctx, f"case.{status}", "project", p.id, {})
    await emit(ctx, Topic.FACT_CHANGED, {"project_id": str(p.id), "reason": f"case_{status}"})
    return p


async def delete_project(ctx: Ctx, project_id: uuid.UUID) -> None:
    p = await owned(ctx, m.Project, project_id, lock=True, what="case")
    await ctx.db.delete(p)
    await audit(ctx, "case.deleted", "project", project_id, {})
    await emit(ctx, Topic.FACT_CHANGED, {"project_id": str(project_id), "reason": "case_deleted"})


def redact_case(p: m.Project) -> dict[str, Any]:
    """Case content safe to use in answers: customer identity and internal terms are replaced unless cleared."""
    import re

    terms = [t for t in (p.internal_terms or []) if t]
    if p.customer_name and not p.customer_identity_cleared:
        terms.append(p.customer_name)

    def clean(text: str) -> str:
        for t in sorted(terms, key=len, reverse=True):
            text = re.sub(re.escape(t), "[redacted]" if t != p.customer_name else "a client", text, flags=re.IGNORECASE)
        return text

    out = {k: clean(getattr(p, k) or "") for k in CASE_FIELDS}
    out.update({"id": str(p.id), "title": clean(p.title), "industry": p.industry, "tags": p.tags,
                "evidence_fact_ids": p.evidence_fact_ids, "confidentiality": p.confidentiality,
                "customer": p.customer_name if p.customer_identity_cleared else None,
                "redacted": bool(terms)})
    return out


async def list_projects(ctx: Ctx, status: str | None = None) -> list[m.Project]:
    stmt = scoped(ctx, m.Project)
    if status:
        stmt = stmt.where(m.Project.status == status)
    return list((await ctx.db.execute(stmt.order_by(m.Project.updated_at.desc()))).scalars())
