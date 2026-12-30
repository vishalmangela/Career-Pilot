"""Resume and ATS studio and cover letters API."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from cp_docs.resume import Claim
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..core import Ctx
from ..deps import get_ctx, rate_limit
from ..domain import studio

router = APIRouter(prefix="/studio", tags=["studio"])


class GenerateIn(BaseModel):
    variant_key: str = "cloud_ops_head"
    length: Literal["one_page", "two_page", "executive"] = "two_page"
    job_id: uuid.UUID | None = None
    resume_id: uuid.UUID | None = None
    name: str | None = Field(default=None, max_length=200)


class EditIn(BaseModel):
    content: dict[str, Any]
    note: str = Field(default="", max_length=300)


class LetterIn(BaseModel):
    job_id: uuid.UUID
    recipient_name: str | None = Field(default=None, max_length=120)
    letter_id: uuid.UUID | None = None


class WordingLine(BaseModel):
    text: str = Field(max_length=2000)
    fact_ids: list[str] = Field(default_factory=list, max_length=50)


class WordingIn(BaseModel):
    kind: Literal["resume", "letter"]
    lines: list[WordingLine] = Field(min_length=1, max_length=80)


@router.post("/wording")
async def wording(body: WordingIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Suggestions for better wording from the approved AI service. Stores nothing."""
    await rate_limit(f"wording:{ctx.user_id}", 10, 60)
    return await studio.suggest_wording(ctx, body.kind, [Claim(text=x.text, fact_ids=x.fact_ids) for x in body.lines])


@router.get("/variants", dependencies=[Depends(get_ctx)])  # a catalogue, but only for people who are signed in
async def variants() -> dict[str, Any]:
    return {"variants": studio.variants(), "lengths": ["one_page", "two_page", "executive"],
            "disclaimer": studio.ATS_DISCLAIMER}


@router.get("/resumes")
async def resumes(kind: str | None = None, job_id: uuid.UUID | None = None, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await studio.list_resumes(ctx, kind, job_id)


@router.post("/resumes", status_code=201)
async def generate(body: GenerateIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    resume, rev = await studio.generate_resume(ctx, variant_key=body.variant_key, length=body.length, job_id=body.job_id,
                                               resume_id=body.resume_id, name=body.name)
    return {"id": str(resume.id), "name": resume.name, "kind": resume.kind, "variant_key": resume.variant_key,
            "length": resume.length, "revision": studio.revision_view(rev, full=True)}


@router.get("/resumes/{resume_id}/revisions")
async def revisions(resume_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [studio.revision_view(r) for r in await studio.resume_revisions(ctx, resume_id)]


@router.get("/resume-revisions/{revision_id}")
async def revision(revision_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    resume, rev = await studio.get_resume_revision(ctx, revision_id)
    return {"resume_id": str(resume.id), "name": resume.name, **studio.revision_view(rev, full=True)}


@router.post("/resumes/{resume_id}/revisions", status_code=201)
async def edit(resume_id: uuid.UUID, body: EditIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return studio.revision_view(await studio.edit_resume(ctx, resume_id, body.content, body.note), full=True)


@router.post("/resumes/{resume_id}/rollback/{revision_no}", status_code=201)
async def rollback(resume_id: uuid.UUID, revision_no: int, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return studio.revision_view(await studio.rollback_resume(ctx, resume_id, revision_no), full=True)


@router.get("/resumes/{resume_id}/diff")
async def diff(resume_id: uuid.UUID, a: int, b: int, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await studio.diff_resume(ctx, resume_id, a, b)


@router.delete("/resumes/{resume_id}")
async def delete(resume_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, bool]:
    await studio.delete_resume(ctx, resume_id)
    return {"ok": True}


@router.get("/letters")
async def letters(job_id: uuid.UUID | None = None, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await studio.list_letters(ctx, job_id)


@router.post("/letters", status_code=201)
async def generate_letter(body: LetterIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    letter, rev = await studio.generate_letter(ctx, job_id=body.job_id, recipient_name=body.recipient_name,
                                               letter_id=body.letter_id)
    return {"id": str(letter.id), "name": letter.name, "revision": studio.revision_view(rev, full=True)}


@router.get("/letters/{letter_id}/revisions")
async def letter_revisions(letter_id: uuid.UUID, full: bool = False, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [studio.revision_view(r, full=full) for r in await studio.letter_revisions(ctx, letter_id)]


@router.post("/letters/{letter_id}/revisions", status_code=201)
async def edit_letter(letter_id: uuid.UUID, body: EditIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return studio.revision_view(await studio.edit_letter(ctx, letter_id, body.content), full=True)


@router.post("/letters/{letter_id}/rollback/{revision_no}", status_code=201)
async def rollback_letter(letter_id: uuid.UUID, revision_no: int, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return studio.revision_view(await studio.rollback_letter(ctx, letter_id, revision_no), full=True)
