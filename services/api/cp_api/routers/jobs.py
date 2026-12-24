"""Discovery and saved jobs API."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from cp_connectors.importers import RawJob, parse_alert_email, parse_csv, parse_xlsx, source_for_url
from cp_docs.parse import RejectedUpload, check_archive
from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, Field

from ..core import Ctx
from ..deps import get_ctx, rate_limit
from ..domain import jobs
from ..errors import Unprocessable

router = APIRouter(prefix="/jobs", tags=["jobs"])


class PasteIn(BaseModel):
    description: str = Field(min_length=20, max_length=60000)
    title: str | None = Field(default=None, max_length=300)
    employer: str | None = Field(default=None, max_length=200)
    location: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=600)


class AlertIn(BaseModel):
    subject: str = Field(default="", max_length=500)
    body: str = Field(min_length=10, max_length=200000)
    sender: str = Field(default="", max_length=320)


class BulkIn(BaseModel):
    items: list[RawJob] = Field(min_length=1, max_length=500)


@router.post("/import/text", status_code=201)
async def import_text(body: PasteIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Import a pasted job description, optionally with the original link (the link is recorded, not fetched)."""
    raw = RawJob(source_key=source_for_url(body.url, "paste") if body.url else "paste", url=body.url, title=body.title,
                 employer=body.employer, location=body.location, description=body.description)
    return await jobs.import_jobs(ctx, [raw])


@router.post("/import/items", status_code=201)
async def import_items(body: BulkIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await jobs.import_jobs(ctx, body.items)


@router.post("/import/alert", status_code=201)
async def import_alert(body: AlertIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    items = parse_alert_email(body.subject, body.body, sender=body.sender)
    if not items:
        raise Unprocessable("no postings with links were found in this e-mail")
    return {**await jobs.import_jobs(ctx, items), "parsed": len(items)}


@router.post("/import/file", status_code=201)
async def import_file(file: UploadFile = File(...), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await rate_limit(f"jobimport:{ctx.user_id}", 30, 3600)
    data = await file.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        raise Unprocessable("import files are limited to 5 MB")
    name = (file.filename or "").lower()
    if name.endswith(".xlsx") and data[:2] == b"PK":
        try:
            check_archive(data)  # entry count, expanded size and ratio (decompression-bomb guard)
        except RejectedUpload as e:
            raise Unprocessable(f"this workbook was refused: {e}") from e
        items, errors = await asyncio.to_thread(parse_xlsx, data)
    elif name.endswith(".csv"):
        items, errors = await asyncio.to_thread(parse_csv, data)
    else:
        raise Unprocessable("only .csv and .xlsx files are accepted")
    if not items:
        raise Unprocessable("no importable rows were found", detail=errors)
    return {**await jobs.import_jobs(ctx, items), "row_errors": errors}


@router.get("")
async def list_jobs(
    q: str | None = None, roles: list[str] = Query(default=[]), employer: str | None = None, industry: str | None = None,
    locations: list[str] = Query(default=[]), work_mode: str | None = None, seniority: str | None = None,
    max_required_years: float | None = None, min_salary: float | None = None, max_notice_days: int | None = None,
    employment_type: str | None = None, max_age_days: int | None = None, skills: list[str] = Query(default=[]),
    certifications: list[str] = Query(default=[]), leadership: bool | None = None, exclude_applied: bool = False,
    exclude_excluded_employers: bool = True, saved: bool | None = None, status: str | None = "active",
    source: str | None = None, min_score: float | None = None, band: str | None = None, eligibility: str | None = None,
    sort: str = "score", limit: int = 100, offset: int = 0, ctx: Ctx = Depends(get_ctx),
) -> dict[str, Any]:
    f = jobs.JobFilter(q=q, roles=roles, employer=employer, industry=industry, locations=locations, work_mode=work_mode,
                       seniority=seniority, max_required_years=max_required_years, min_salary=min_salary,
                       max_notice_days=max_notice_days, employment_type=employment_type, max_age_days=max_age_days,
                       skills=skills, certifications=certifications, leadership=leadership,
                       exclude_applied=exclude_applied, exclude_excluded_employers=exclude_excluded_employers,
                       saved=saved, status=status, source=source, min_score=min_score, band=band,
                       eligibility=eligibility, sort=sort, limit=limit, offset=offset)
    return await jobs.list_jobs(ctx, f)


@router.post("/rescore")
async def rescore(ctx: Ctx = Depends(get_ctx)) -> dict[str, int]:
    return await jobs.rescore_all(ctx)


@router.post("/expire")
async def expire(ctx: Ctx = Depends(get_ctx)) -> dict[str, int]:
    return await jobs.expire_jobs(ctx)


@router.get("/{job_id}")
async def detail(job_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await jobs.job_detail(ctx, job_id)


@router.post("/{job_id}/save")
async def save(job_id: uuid.UUID, saved: bool = True, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    job = await jobs.set_saved(ctx, job_id, saved)
    return {"id": str(job.id), "saved": job.saved}


@router.post("/{job_id}/status/{status}")
async def set_status(job_id: uuid.UUID, status: str, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    job = await jobs.set_status(ctx, job_id, status)
    return {"id": str(job.id), "status": job.status}


@router.post("/{job_id}/score")
async def score(job_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    from .. import models as m
    from ..core import owned

    job = await owned(ctx, m.Job, job_id, what="job")
    await jobs.score_job_for(ctx, job)
    return await jobs.job_detail(ctx, job_id)
