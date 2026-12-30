"""Providers, routing, budgets, usage and the capability registry."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from ..core import Ctx
from ..deps import get_ctx, rate_limit, row
from ..domain import gateway, runs

router = APIRouter(tags=["providers"])


# ----------------------------------------------------------------------------- providers


@router.get("/providers/catalog")
async def provider_catalog(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return gateway.provider_catalog()


@router.get("/providers")
async def providers(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await gateway.list_providers(ctx)


@router.post("/providers", status_code=201)
async def create_provider(body: gateway.ProviderIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await gateway.create_provider(ctx, body)


@router.patch("/providers/{provider_id}")
async def update_provider(provider_id: uuid.UUID, body: gateway.ProviderPatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await gateway.update_provider(ctx, provider_id, body)


@router.delete("/providers/{provider_id}", status_code=204)
async def delete_provider(provider_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    await gateway.delete_provider(ctx, provider_id)
    return Response(status_code=204)


class ApprovalIn(BaseModel):
    approved: bool
    sensitive: bool = False  # also allow personal career data at a public service


@router.post("/providers/{provider_id}/destination")
async def approve_destination(provider_id: uuid.UUID, body: ApprovalIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await gateway.approve_destination(ctx, provider_id, body.approved, body.sensitive)


@router.post("/providers/{provider_id}/test")
async def test_provider(provider_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await rate_limit(f"provider-test:{ctx.user_id}", 30, 60)
    return await gateway.test_provider(ctx, provider_id)


@router.get("/providers/{provider_id}/models")
async def provider_models(provider_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await rate_limit(f"provider-test:{ctx.user_id}", 30, 60)
    return await gateway.discover_models(ctx, provider_id)


@router.get("/providers/routing/preview")
async def routing_preview(route: str = "quality", sensitive: bool = False, need: str = "generate",
                          ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await gateway.routing_preview(ctx, route=route, sensitive=sensitive, need=need)


class CompareIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    providers: list[str] = Field(min_length=1, max_length=6)
    route: str = "quality"
    sensitive: bool = False
    max_tokens: int = Field(default=400, ge=16, le=400)


@router.post("/providers/compare")
async def compare(body: CompareIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await rate_limit(f"provider-compare:{ctx.user_id}", 20, 60)
    return await gateway.compare(ctx, prompt=body.prompt, providers=body.providers, route=body.route,
                                 sensitive=body.sensitive, max_tokens=body.max_tokens)


class GenerateIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    route: str = "quality"
    sensitive: bool = False
    provider: str | None = Field(default=None, max_length=120)
    max_tokens: int = Field(default=400, ge=16, le=400)


@router.post("/providers/generate")
async def generate(body: GenerateIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await rate_limit(f"provider-generate:{ctx.user_id}", 60, 60)
    return await gateway.playground(ctx, prompt=body.prompt, route=body.route, sensitive=body.sensitive,
                                    provider=body.provider, max_tokens=body.max_tokens)


# ----------------------------------------------------------------------------- costs


@router.get("/costs/usage")
async def usage(days: int = Query(30, ge=1, le=366), mine: bool = False, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await gateway.usage_report(ctx, days=days, mine=mine)


@router.get("/costs/budgets")
async def budgets(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await gateway.budget_status(ctx)


# ----------------------------------------------------------------------------- capabilities


class AgentPatch(BaseModel):
    enabled: bool | None = None
    route: str | None = Field(default=None, pattern=r"^(cost|quality|latency|privacy)$")
    provider_id: str | None = None
    use_model: bool | None = None
    budget_per_run: float | None = Field(default=None, ge=0, le=1000)
    budget_daily: float | None = Field(default=None, ge=0, le=100000)
    timeout_s: float | None = Field(default=None, ge=1, le=600)
    retries: int | None = Field(default=None, ge=0, le=5)
    permitted_tools: list[str] | None = None


@router.get("/agents")
async def agents(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await runs.list_agents(ctx)


@router.get("/agents/{agent_key}")
async def agent(agent_key: str, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await runs.agent_settings(ctx, agent_key)


@router.patch("/agents/{agent_key}")
async def configure_agent(agent_key: str, body: AgentPatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await runs.configure_agent(ctx, agent_key, body.model_dump(exclude_unset=True))


@router.get("/agents/{agent_key}/runs")
async def agent_runs(agent_key: str, limit: int = Query(50, ge=1, le=200), ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    await runs.agent_settings(ctx, agent_key)  # 404 for an unknown capability
    return [row(r) for r in await runs.list_runs(ctx, agent_key=agent_key, limit=limit)]


@router.get("/agent-runs")
async def all_runs(limit: int = Query(50, ge=1, le=200), ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [row(r) for r in await runs.list_runs(ctx, limit=limit)]
