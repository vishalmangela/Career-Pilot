"""Profile and evidence API: documents, facts, conflicts, preferences and the case library."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import models as m
from ..config import get_settings
from ..core import Ctx, scoped
from ..deps import get_ctx, rate_limit, row, rows
from ..domain import profile, sources
from ..errors import Conflict, Forbidden

router = APIRouter(prefix="/profile", tags=["profile"])


class IdsIn(BaseModel):
    fact_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    disclosure_approved: bool | None = None


class ConflictIn(BaseModel):
    action: Literal["resolve", "dismiss"]
    resolution: str = Field(default="", max_length=1000)
    reject_fact_ids: list[uuid.UUID] = Field(default_factory=list)


def _fact(f: m.CareerFact) -> dict[str, Any]:
    d = row(f, exclude={"content_hash"})
    d["publishable"] = f.status == "verified" and f.disclosure_approved and f.confidentiality != "confidential"
    return d


@router.get("/summary")
async def summary(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await profile.profile_summary(ctx)


@router.get("/preferences")
async def get_prefs(ctx: Ctx = Depends(get_ctx)) -> profile.Prefs:
    return await profile.get_prefs(ctx)


@router.put("/preferences")
async def put_prefs(body: profile.Prefs, ctx: Ctx = Depends(get_ctx)) -> profile.Prefs:
    return await profile.put_prefs(ctx, body)


@router.post("/onboarding-draft", status_code=201)
async def onboarding_draft(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await profile.create_onboarding_draft(ctx)


# ---- documents ---------------------------------------------------------------------------------


@router.post("/documents", status_code=201)
async def upload(file: UploadFile = File(...), kind: str = Form("resume"), confidentiality: str = Form("restricted"),
                 extract: bool = Form(True), accept: bool = Form(False), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    s = get_settings()
    await rate_limit(f"upload:{ctx.user_id}", s.upload_rate_per_hour, 3600)
    if accept and not ctx.human:
        raise Forbidden("only the candidate can accept a document as correct")
    data = await file.read(s.max_upload_mb * 1024 * 1024 + 1)
    doc = await profile.upload_document(ctx, filename=file.filename or "upload", data=data, kind=kind,
                                        confidentiality=confidentiality)
    out: dict[str, Any] = {"document": row(doc)}
    if extract:
        out["extraction"] = await profile.extract_document(ctx, doc.id)
        if accept:
            if (doc.kind, doc.confidentiality) != (kind, confidentiality):  # the same file was stored before
                raise Conflict(f"this file is already stored as {doc.confidentiality} {doc.kind}; delete it first to upload it differently")
            out["accepted"] = await profile.accept_document(ctx, doc.id)
            if sources.feed_mode() == "live" and not await sources.list_sources(ctx):
                out["job_sources"] = await sources.connect_starters(ctx)
    return out


@router.get("/documents")
async def documents(origin: str = "upload", ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    items = (await ctx.db.execute(scoped(ctx, m.Document).where(m.Document.origin == origin, m.Document.deleted_at.is_(None))
                                  .order_by(m.Document.created_at.desc(), m.Document.id).limit(500))).scalars().all()
    return rows(items)


@router.get("/documents/{doc_id}")
async def document(doc_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    pages = await profile.document_pages(ctx, doc_id)
    doc = (await ctx.db.execute(scoped(ctx, m.Document).where(m.Document.id == doc_id))).scalar_one()
    return {"document": row(doc), "pages": [{"page_no": p.page_no, "text": p.text, "ocr": p.ocr} for p in pages]}


@router.get("/documents/{doc_id}/download")
async def download(doc_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    doc, data = await profile.read_document(ctx, doc_id)
    return Response(data, media_type=doc.mime, headers={
        "Content-Disposition": f'attachment; filename="{doc.filename}"', "X-Content-Type-Options": "nosniff"})


@router.post("/documents/{doc_id}/extract")
async def extract(doc_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await profile.extract_document(ctx, doc_id)


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await profile.delete_document(ctx, doc_id)


# ---- facts -------------------------------------------------------------------------------------


@router.get("/facts")
async def facts(fact_type: str | None = None, status: str | None = None, topic: str | None = None, q: str | None = None,
                document_id: uuid.UUID | None = None, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    items = await profile.list_facts(ctx, fact_type=fact_type, status=status, topic=topic, q=q, document_id=document_id)
    names = dict((await ctx.db.execute(select(m.Document.id, m.Document.filename).where(
        m.Document.tenant_id == ctx.tenant_id, m.Document.user_id == ctx.user_id))).all())
    return [{**_fact(f), "source_filename": names.get(f.source_document_id)} for f in items]


@router.post("/facts", status_code=201)
async def create_fact(body: profile.FactIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return _fact(await profile.create_fact(ctx, body))


@router.patch("/facts/{fact_id}")
async def update_fact(fact_id: uuid.UUID, body: profile.FactPatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return _fact(await profile.update_fact(ctx, fact_id, body))


@router.post("/facts/verify")
async def verify(body: IdsIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await profile.verify_facts(ctx, body.fact_ids, disclosure_approved=body.disclosure_approved)


@router.post("/facts/{fact_id}/{action}")
async def fact_action(fact_id: uuid.UUID, action: Literal["reject", "restore", "approve_disclosure", "revoke_disclosure"],
                      ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return _fact(await profile.set_fact_status(ctx, fact_id, action))


@router.get("/facts/{fact_id}/history")
async def history(fact_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return rows(await profile.fact_history(ctx, fact_id))


@router.get("/conflicts")
async def conflicts(status: str | None = "open", ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    stmt = scoped(ctx, m.FactConflict)
    if status:
        stmt = stmt.where(m.FactConflict.status == status)
    return rows((await ctx.db.execute(stmt.order_by(m.FactConflict.created_at.desc()))).scalars().all())


@router.post("/conflicts/refresh")
async def refresh(ctx: Ctx = Depends(get_ctx)) -> dict[str, int]:
    return await profile.refresh_conflicts(ctx)


@router.post("/conflicts/{conflict_id}")
async def resolve(conflict_id: uuid.UUID, body: ConflictIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return row(await profile.resolve_conflict(ctx, conflict_id, action=body.action, resolution=body.resolution,
                                              reject_fact_ids=body.reject_fact_ids))


# ---- case library ------------------------------------------------------------------------------


@router.get("/cases")
async def cases(status: str | None = None, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return rows(await profile.list_projects(ctx, status))


@router.post("/cases", status_code=201)
async def create_case(body: profile.ProjectIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return row(await profile.save_project(ctx, body))


@router.put("/cases/{case_id}")
async def update_case(case_id: uuid.UUID, body: profile.ProjectIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return row(await profile.save_project(ctx, body, case_id))


@router.post("/cases/{case_id}/{status}")
async def case_status(case_id: uuid.UUID, status: Literal["verified", "draft", "rejected"],
                      ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return row(await profile.set_project_status(ctx, case_id, status))


@router.delete("/cases/{case_id}")
async def delete_case(case_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, bool]:
    await profile.delete_project(ctx, case_id)
    return {"ok": True}
