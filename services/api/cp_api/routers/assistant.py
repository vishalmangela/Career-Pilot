"""AI assistant API: questions about the candidate's own job search, answered from their records."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ..core import Ctx
from ..deps import get_ctx, rate_limit
from ..domain import assistant

router = APIRouter(tags=["assistant"])


@router.get("/assistant", dependencies=[Depends(get_ctx)])
async def about() -> dict[str, Any]:
    """What the assistant can answer, which read-only tools it uses, and what it will never do."""
    return assistant.capabilities()


@router.post("/assistant/ask")
async def ask(body: assistant.AskIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await rate_limit(f"assistant:{ctx.user_id}", 30, 60)
    return await assistant.ask(ctx, body)
