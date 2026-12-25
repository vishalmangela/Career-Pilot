"""Dashboard, analytics, salary observations and report exports."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from ..core import Ctx
from ..deps import get_ctx, rate_limit
from ..domain import analytics
from ..errors import Unprocessable

router = APIRouter(tags=["analytics"])


def period(since: date | None = Query(default=None), until: date | None = Query(default=None)) -> analytics.Period:
    if since and until and since > until:
        raise Unprocessable("since must not be after until")
    return analytics.Period(since=since, until=until)


@router.get("/dashboard")
async def dashboard(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Live agent activity, decisions with evidence, pending approvals, risks and upcoming interviews."""
    return await analytics.dashboard(ctx)


@router.get("/analytics/overview")
async def overview(p: analytics.Period = Depends(period), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await analytics.overview(ctx, p)


@router.get("/analytics/funnel")
async def funnel(p: analytics.Period = Depends(period), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await analytics.funnel(ctx, p)


@router.get("/analytics/trends")
async def trends(p: analytics.Period = Depends(period), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await analytics.trends(ctx, p)


@router.get("/analytics/resume-performance")
async def resume_performance(p: analytics.Period = Depends(period), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await analytics.resume_performance(ctx, p)


@router.get("/analytics/skills")
async def skills(limit: int = Query(default=40, ge=1, le=500), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await analytics.skill_demand(ctx, limit=limit)


@router.get("/analytics/costs")
async def costs(p: analytics.Period = Depends(period), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await analytics.costs(ctx, p)


@router.get("/analytics/time-saved")
async def time_saved(p: analytics.Period = Depends(period), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """An estimate: completed work multiplied by assumed manual minutes (listed in the response)."""
    return await analytics.time_saved(ctx, p)


@router.put("/analytics/time-saved/assumptions")
async def set_assumptions(body: analytics.AssumptionsIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Replace the assumed manual minutes per task with your own; an empty object restores the defaults."""
    return await analytics.set_assumptions(ctx, body)


@router.get("/salary")
async def salary(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await analytics.salary(ctx)


@router.post("/salary", status_code=201)
async def add_salary(body: analytics.SalaryIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await analytics.add_salary(ctx, body)


@router.delete("/salary/{datum_id}", status_code=204)
async def delete_salary(datum_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    await analytics.delete_salary(ctx, datum_id)
    return Response(status_code=204)


@router.get("/reports", dependencies=[Depends(get_ctx)])  # a catalogue, but only for people who are signed in
async def reports() -> dict[str, Any]:
    return {"reports": list(analytics.REPORTS), "formats": ["csv", "xlsx", "pdf"]}


@router.get("/reports/{report}/export")
async def export(report: str, format: str = Query(default="csv"), p: analytics.Period = Depends(period),  # noqa: A002
                 ctx: Ctx = Depends(get_ctx)) -> Response:
    await rate_limit(f"report-export:{ctx.user_id}", 60, 3600)
    content, media, name = await analytics.export(ctx, report, format, p)
    return Response(content=content, media_type=media, headers={
        "content-disposition": f'attachment; filename="{name}"', "cache-control": "no-store", "x-content-type-options": "nosniff"})
