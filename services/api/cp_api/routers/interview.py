"""Interview workspace API: knowledge pack, question library, sessions, streaming answers, mock
interviews, feedback and practice."""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from cp_agents import answering
from cp_agents import question_bank as qb
from cp_gateway.speech import MAX_AUDIO_BYTES
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..core import Ctx
from ..deps import get_ctx, rate_limit
from ..domain import interview as iv
from ..domain.runs import agent_run
from ..errors import Unprocessable

router = APIRouter(tags=["interview"])


@router.get("/interview/meta")
async def meta(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"formats": [{"key": k, "label": answering.FORMAT_LABELS[k], "min_words": v[0], "max_words": v[1]} for k, v in answering.FORMATS.items()],
            "personas": [{"key": k, "focus": answering.PERSONA_FOCUS[k]} for k in answering.PERSONAS],
            "languages": [{"key": "en", "label": "English"}, {"key": "hi", "label": "Hindi"}, {"key": "mr", "label": "Marathi"},
                          {"key": "hinglish", "label": "Hinglish"}],
            "categories": [{"key": k, "label": qb.CATEGORY_LABELS[k], "default": v, "available": qb.pool_sizes()[k]} for k, v in qb.CATEGORIES.items()],
            "platforms": iv.PLATFORMS, "latency_targets_ms": iv.LATENCY_TARGETS_MS, "screen_share_warning": iv.SCREEN_SHARE_WARNING,
            "labels": {"hypothetical": answering.HYPOTHETICAL_LABEL, "general": answering.GENERAL_LABEL, "case": answering.CASE_LABEL}}


# ----------------------------------------------------------------------------- workspace


@router.get("/applications/{application_id}/workspace")
async def get_workspace(application_id: uuid.UUID, view: Literal["workspace", "presentation"] = "workspace",
                        ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.workspace_view(ctx, application_id, presentation=view == "presentation")


@router.patch("/applications/{application_id}/workspace")
async def patch_workspace(application_id: uuid.UUID, body: iv.WorkspacePatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await iv.update_workspace(ctx, application_id, body)
    return await iv.workspace_view(ctx, application_id)


@router.post("/applications/{application_id}/workspace/refresh")
async def refresh_workspace(application_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    from .. import models as m
    from ..core import owned

    ws = await iv.ensure_workspace(ctx, application_id)
    app = await owned(ctx, m.Application, application_id, what="application")
    await iv._refresh_pack(ctx, ws, app)  # noqa: SLF001 - same bounded context
    await iv.reindex_user(ctx)
    return await iv.workspace_view(ctx, application_id)


@router.get("/applications/{application_id}/readiness")
async def readiness(application_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.readiness(ctx, application_id)


# ----------------------------------------------------------------------------- question library


class BuildIn(BaseModel):
    batch: int = Field(default=60, ge=1, le=250)


@router.post("/applications/{application_id}/questions/build")
async def build(application_id: uuid.UUID, body: BuildIn | None = None, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.build_library(ctx, application_id, batch=(body or BuildIn()).batch)


@router.get("/applications/{application_id}/questions")
async def questions(application_id: uuid.UUID, category: str | None = None, priority: str | None = None, topic: str | None = None,
                    q: str | None = Query(default=None, max_length=80), status: str | None = None, include_stale: bool = False,
                    full: bool = False, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    items = await iv.list_questions(ctx, application_id, category=category, priority=priority, topic=topic, q=q, status=status,
                                    include_stale=include_stale, full=full)
    counts: dict[str, int] = {}
    for it in items:
        counts[it["category"]] = counts.get(it["category"], 0) + 1
    return {"items": items, "total": len(items), "by_category": counts,
            "note": "Predicted questions for practice. They are not a statement of what will be asked."}


@router.get("/questions/{question_id}")
async def question(question_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.get_question(ctx, question_id)


class PracticeStatusIn(BaseModel):
    status: Literal["new", "practising", "confident", "needs_work"]


@router.patch("/questions/{question_id}")
async def set_status(question_id: uuid.UUID, body: PracticeStatusIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.set_practice_status(ctx, question_id, body.status)


class CompareIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    formats: list[str] = Field(min_length=1, max_length=10)
    persona: Literal["engineer", "architect", "delivery", "executive"] | None = None


@router.post("/applications/{application_id}/answers/compare")
async def compare(application_id: uuid.UUID, body: CompareIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"items": await iv.compare(ctx, application_id, body.question, body.formats, body.persona)}


class AnswerDraftIn(BaseModel):
    draft: str = Field(min_length=1, max_length=12_000)


@router.post("/interview/answers/review")
async def review(body: AnswerDraftIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Check an answer draft for invented personal claims. Unsupported sentences are removed, never rewritten into fact."""
    async with agent_run(ctx, "technical_validation", input={"chars": len(body.draft)}) as run:
        res = await iv.review_draft(ctx, body.draft)
        run.output = {"ok": res["ok"], "removed": len(res["removed"])}
        run.decision = "claims checked against verified facts and cases"
    return res


# ----------------------------------------------------------------------------- interviews


@router.get("/applications/{application_id}/interviews")
async def interviews(application_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"items": (await iv.workspace_view(ctx, application_id, presentation=True))["interviews"]}


@router.post("/applications/{application_id}/interviews", status_code=201)
async def add_interview(application_id: uuid.UUID, body: iv.InterviewIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return iv.interview_view(await iv.create_interview(ctx, application_id, body))


class InterviewPatch(BaseModel):
    status: Literal["scheduled", "to_schedule", "completed", "cancelled", "no_show"] | None = None
    notes: str | None = Field(default=None, max_length=5000)


@router.patch("/interviews/{interview_id}")
async def patch_interview(interview_id: uuid.UUID, body: InterviewPatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return iv.interview_view(await iv.update_interview(ctx, interview_id, status=body.status, notes=body.notes))


# ----------------------------------------------------------------------------- sessions


@router.post("/applications/{application_id}/interview/sessions", status_code=201)
async def start(application_id: uuid.UUID, body: iv.SessionIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return iv.session_view(await iv.start_session(ctx, application_id, body))


@router.get("/applications/{application_id}/interview/sessions")
async def list_sessions(application_id: uuid.UUID, limit: int = Query(50, ge=1, le=200), ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [iv.session_view(s) for s in await iv.list_sessions(ctx, application_id, limit=limit)]


@router.get("/interview/sessions/{session_id}")
async def get_session(session_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    s = await iv._session(ctx, session_id)  # noqa: SLF001
    return {**iv.session_view(s), "latency": iv.latency_report(s)}


class StateIn(BaseModel):
    action: Literal["pause", "resume", "stop", "activate", "clear"]


@router.post("/interview/sessions/{session_id}/state")
async def set_state(session_id: uuid.UUID, body: StateIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    if body.action == "stop":
        out = await iv.finish_session(ctx, session_id)
        s = await iv._session(ctx, session_id)  # noqa: SLF001
        return {**iv.session_view(s), "feedback": out if "overall" in out else None}
    return iv.session_view(await iv.set_session_state(ctx, session_id, body.action))


@router.post("/interview/sessions/{session_id}/ingest")
async def ingest(session_id: uuid.UUID, body: iv.IngestIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Feed recognised or typed text to the listener. Returns detected questions; nothing is stored."""
    await rate_limit(f"ingest:{ctx.user_id}", 600, 60)
    return await iv.ingest(ctx, session_id, body)


@router.post("/interview/sessions/{session_id}/audio")
async def audio(session_id: uuid.UUID, request: Request, opts: iv.AudioOpts = Depends(), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Recognise one chunk of consented audio (body: a WAV file, 16-bit PCM, at most 60 s) and detect questions in it.

    Nothing is stored: not the audio, and not the recognised text."""
    await rate_limit(f"audio:{ctx.user_id}", 240, 60)
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype not in ("audio/wav", "audio/x-wav", "audio/wave"):
        raise Unprocessable("send the audio as audio/wav", code="bad_audio")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_AUDIO_BYTES:
        raise Unprocessable("audio is limited to 60 seconds per request", code="bad_audio")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_AUDIO_BYTES:
            raise Unprocessable("audio is limited to 60 seconds per request", code="bad_audio")
    return await iv.audio(ctx, session_id, bytes(data), opts)


@router.post("/interview/sessions/{session_id}/answer")
async def answer(session_id: uuid.UUID, body: iv.AskIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await rate_limit(f"answer:{ctx.user_id}", 240, 60)
    return await iv.ask(ctx, session_id, body)


@router.post("/interview/sessions/{session_id}/answer/stream")
async def answer_stream(session_id: uuid.UUID, body: iv.AskIn, pace_ms: int = Query(default=0, ge=0, le=500),
                        ctx: Ctx = Depends(get_ctx)) -> StreamingResponse:
    """Server-sent events: talking points first, then the concise answer, then the expansion.

    Every event carries the session, application, turn number and stream generation, so a client can
    drop anything that does not belong to the question now on screen.
    """
    await rate_limit(f"answer:{ctx.user_id}", 240, 60)
    started = time.perf_counter()
    async with agent_run(ctx, "answer_generation", input={"session_id": str(session_id), "chars": len(body.text), "stream": True}) as run:
        s, gen, answers, _timings = await iv.prepare_answers(ctx, session_id, body)
        run.output = {"answers": len(answers), "sources": [a.source for a in answers]}
        run.decision = "answers composed from verified material and sourced general knowledge"
    state = await iv._load_state(ctx, s)  # noqa: SLF001
    tenant_id, user_id, app_id, turn_no = ctx.tenant_id, ctx.user_id, s.application_id, state.turn_no
    await ctx.db.commit()  # release the session row before streaming; the stream itself only reads Redis

    async def body_iter() -> Any:
        async for ev in iv.stream(tenant_id, user_id, session_id, app_id, gen, answers, started, turn_no, pace_s=pace_ms / 1000.0):
            yield iv.sse(ev)

    return StreamingResponse(body_iter(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


@router.get("/interview/sessions/{session_id}/history")
async def history(session_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"items": await iv.session_history(ctx, session_id)}


@router.delete("/interview/sessions/{session_id}/history")
async def drop_history(session_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"deleted": await iv.delete_history(ctx, session_id)}


# ----------------------------------------------------------------------------- mock interview


@router.post("/interview/sessions/{session_id}/mock/next")
async def mock_next(session_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.mock_next(ctx, session_id)


@router.post("/interview/sessions/{session_id}/mock/answer")
async def mock_answer(session_id: uuid.UUID, body: iv.MockAnswerIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.mock_answer(ctx, session_id, body)


@router.post("/interview/sessions/{session_id}/finish")
async def finish(session_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.finish_session(ctx, session_id)


# ----------------------------------------------------------------------------- feedback and practice


@router.get("/applications/{application_id}/feedback")
async def feedback(application_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"items": await iv.list_feedback(ctx, application_id)}


@router.get("/practice")
async def practice(application_id: uuid.UUID | None = None, due_only: bool = False, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"items": await iv.list_practice(ctx, application_id, due_only=due_only)}


@router.post("/practice/{item_id}/attempt")
async def attempt(item_id: uuid.UUID, body: iv.PracticeAttempt, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await iv.attempt_practice(ctx, item_id, body)
