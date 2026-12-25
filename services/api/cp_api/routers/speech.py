"""Speech-to-text settings: which engines exist, where each sends audio, and whether that was approved."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..core import Ctx
from ..deps import get_ctx, rate_limit
from ..domain import speech

router = APIRouter(tags=["speech"])


class DestinationIn(BaseModel):
    approved: bool


@router.get("/speech", dependencies=[Depends(get_ctx)])  # a catalogue, but only for people who are signed in
async def about() -> dict[str, Any]:
    """Supported engine kinds, languages and the audio format the API accepts."""
    return speech.catalog()


@router.get("/speech/engines")
async def list_engines(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await speech.list_engines(ctx)


@router.post("/speech/engines", status_code=201)
async def create_engine(body: speech.EngineIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await speech.create_engine(ctx, body)


@router.patch("/speech/engines/{engine_id}")
async def update_engine(engine_id: uuid.UUID, body: speech.EnginePatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await speech.update_engine(ctx, engine_id, body)


@router.delete("/speech/engines/{engine_id}", status_code=204)
async def delete_engine(engine_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> None:
    await speech.delete_engine(ctx, engine_id)


@router.post("/speech/engines/{engine_id}/destination")
async def approve_destination(engine_id: uuid.UUID, body: DestinationIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """An administrator decides whether audio may be sent to this engine's endpoint."""
    return await speech.approve_destination(ctx, engine_id, body.approved)


@router.post("/speech/engines/{engine_id}/test")
async def test_engine(engine_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Connection check with a one-second tone. No speech is sent."""
    await rate_limit(f"speech-test:{ctx.user_id}", 20, 60)
    return await speech.test_engine(ctx, engine_id)
