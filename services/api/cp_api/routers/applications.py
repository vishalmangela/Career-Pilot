"""Applications, approvals and submissions API."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import models as m
from ..core import Ctx, owned
from ..deps import get_ctx
from ..domain import applications as apps
from ..domain import guard

router = APIRouter(tags=["applications"])


class SelectIn(BaseModel):
    job_id: uuid.UUID


class PackageIn(BaseModel):
    variant_key: str = "custom_jd"
    length: Literal["one_page", "two_page", "executive"] = "two_page"
    with_letter: bool = True
    recipient_name: str | None = Field(default=None, max_length=120)


class MetaIn(BaseModel):
    notes: str | None = None
    priority: str | None = None
    recipient: str | None = None
    connector_key: str | None = None
    submission_mode: str | None = None


class TransitionIn(BaseModel):
    to: str
    reason: str = Field(default="", max_length=500)


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=2000)


class ReviewIn(BaseModel):
    decisions: list[apps.ReviewDecision] = Field(min_length=1, max_length=100)


class ManualIn(BaseModel):
    reference: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=1000)


class AttachIn(BaseModel):
    resume_id: uuid.UUID


@router.post("/applications", status_code=201)
async def select_job(body: SelectIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Select a job: creates the application (or reopens the existing one) and its workspace."""
    app, created = await apps.ensure_application(ctx, body.job_id)
    try:
        from ..domain import interview

        await interview.ensure_workspace(ctx, app.id)
    except ModuleNotFoundError:
        pass
    return {**await apps.application_detail(ctx, app.id), "created": created}


@router.get("/applications")
async def list_applications(status: str | None = None, q: str | None = None,
                            ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await apps.list_applications(ctx, status=status, q=q)


@router.get("/applications/kanban")
async def kanban(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await apps.kanban(ctx)


@router.get("/applications/{app_id}")
async def detail(app_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await apps.application_detail(ctx, app_id)


@router.patch("/applications/{app_id}")
async def update(app_id: uuid.UUID, body: MetaIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await apps.set_meta(ctx, app_id, **body.model_dump(exclude_unset=True))
    return await apps.application_detail(ctx, app_id)


@router.post("/applications/{app_id}/transition")
async def transition(app_id: uuid.UUID, body: TransitionIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    await apps.transition(ctx, app, body.to, reason=body.reason or "changed by candidate")
    return await apps.application_detail(ctx, app_id)


@router.post("/applications/{app_id}/shortlist")
async def shortlist(app_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    await apps.advance(ctx, app, "shortlisted", reason="shortlisted by candidate")
    return await apps.application_detail(ctx, app_id)


@router.post("/applications/{app_id}/package")
async def package(app_id: uuid.UUID, body: PackageIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await apps.prepare_package(ctx, app_id, **body.model_dump())


@router.post("/applications/{app_id}/resume")
async def attach_resume(app_id: uuid.UUID, body: AttachIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await apps.attach_resume(ctx, app_id, body.resume_id)
    return await apps.application_detail(ctx, app_id)


@router.post("/applications/{app_id}/questionnaire/review")
async def review(app_id: uuid.UUID, body: ReviewIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await apps.review_questionnaire(ctx, app_id, body.decisions)
    return await apps.application_detail(ctx, app_id)


@router.post("/applications/{app_id}/approval", status_code=201)
async def request_approval(app_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return apps.approval_view(await apps.request_approval(ctx, app_id))


@router.post("/applications/{app_id}/submit")
async def submit(app_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await apps.submit_application(ctx, app_id)


@router.post("/applications/{app_id}/confirm-manual")
async def confirm_manual(app_id: uuid.UUID, body: ManualIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await apps.confirm_manual_submission(ctx, app_id, reference=body.reference, note=body.note)
    return await apps.application_detail(ctx, app_id)


@router.post("/submissions/{attempt_id}/reconcile")
async def reconcile(attempt_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await apps.reconcile_attempt(ctx, attempt_id)


@router.post("/submissions/reconcile-due")
async def reconcile_due(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await apps.reconcile_due(ctx)


@router.get("/approvals")
async def approvals(status: str | None = "pending", ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [apps.approval_view(a) for a in await apps.list_approvals(ctx, status)]


@router.post("/approvals/{approval_id}/decision")
async def decide(approval_id: uuid.UUID, body: DecisionIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    a = await apps.decide_approval(ctx, approval_id, body.decision, body.note)
    if a.action_type == "send_email":
        try:
            from ..domain import mail

            await mail.on_send_approval(ctx, a)
        except ModuleNotFoundError:
            pass
    return apps.approval_view(a)


@router.get("/answers")
async def answers(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await apps.list_answers(ctx)


@router.put("/answers")
async def save_answer(body: apps.AnswerIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    r = await apps.save_answer(ctx, body)
    return {"id": str(r.id), "question_key": r.question_key, "sensitivity": r.sensitivity, "always_review": r.always_review}


@router.delete("/answers/{answer_id}")
async def delete_answer(answer_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, bool]:
    await apps.delete_answer(ctx, answer_id)
    return {"ok": True}


@router.get("/caps")
async def caps(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await guard.caps_status(ctx)
