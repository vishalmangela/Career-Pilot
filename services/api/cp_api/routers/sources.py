"""Job sources API: capability matrix, configured public feeds and their synchronisation."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Response

from ..core import Ctx
from ..deps import get_ctx
from ..domain import sources

router = APIRouter(tags=["job sources"])


@router.get("/job-sources/matrix")
async def matrix(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """What may be done with each source, how it authenticates, where that is documented, and what has
    been verified - separately for discovery and for submission."""
    return await sources.matrix(ctx)


@router.get("/job-sources")
async def list_sources(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await sources.list_sources(ctx)


@router.post("/job-sources", status_code=201)
async def create(body: sources.SourceIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await sources.create_source(ctx, body)


@router.post("/job-sources/connect-starters")
async def connect_starters(ctx: Ctx = Depends(get_ctx)) -> dict[str, int]:
    """Connect a list of employers' public boards at once; the scheduler then reads them."""
    return await sources.connect_starters(ctx)


@router.patch("/job-sources/{source_id}")
async def update(source_id: uuid.UUID, body: sources.SourcePatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await sources.update_source(ctx, source_id, body)


@router.delete("/job-sources/{source_id}", status_code=204)
async def delete(source_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    await sources.delete_source(ctx, source_id)
    return Response(status_code=204)


@router.post("/job-sources/{source_id}/sync")
async def sync(source_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Read the source now. Incremental: only new or changed postings are imported; postings the provider
    no longer lists are marked expired."""
    return await sources.sync_source(ctx, source_id)
