"""Policies and automation API: plain-English and typed editors, simulation, dry runs, runs and history."""

from __future__ import annotations

import uuid
from typing import Any

from cp_policies.automation import ACTION_TYPES, EIGHT_AM_INSTRUCTION, FIELDS, PolicyDefinition
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from ..core import Ctx
from ..deps import get_ctx
from ..domain import automation as auto

router = APIRouter(tags=["automation"])


class CompileIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=2000)
    timezone: str = Field(default="Asia/Kolkata", max_length=60)
    name: str | None = Field(default=None, max_length=200)


class ValidateIn(BaseModel):
    definition: dict[str, Any]


class EnableIn(BaseModel):
    revision_no: int | None = Field(default=None, ge=1)
    acknowledge_external: bool = False


class RollbackIn(BaseModel):
    revision_no: int = Field(ge=1)


@router.get("/policies")
async def policies(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"policies": await auto.list_policies(ctx), "status": await auto.status(ctx)}


@router.get("/policies/schema")
async def schema(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Everything the visual editor needs to build a valid definition."""
    return {"schema": PolicyDefinition.model_json_schema(), "fields": sorted(FIELDS),
            "actions": list(ACTION_TYPES.__args__), "example_instruction": EIGHT_AM_INSTRUCTION}


@router.post("/policies/compile")
async def compile_(body: CompileIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Plain English to a typed policy, with a simulation against current jobs. Nothing is saved."""
    defn, notes = auto.compile_text(body.instruction, timezone=body.timezone, name=body.name)
    return {**auto.describe(defn, notes), "simulation": await auto.simulate_definition(ctx, defn)}


@router.post("/policies/validate")
async def validate(body: ValidateIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Typed definition (visual editor) to its normalised form, graph and simulation. Nothing is saved."""
    defn = auto.parse_definition(body.definition)
    return {**auto.describe(defn), "simulation": await auto.simulate_definition(ctx, defn)}


@router.post("/policies", status_code=201)
async def create(body: auto.PolicyIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.create_policy(ctx, body)


@router.get("/policies/{policy_id}")
async def get(policy_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.get_policy(ctx, policy_id)


@router.put("/policies/{policy_id}")
async def update(policy_id: uuid.UUID, body: auto.PolicyIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.update_policy(ctx, policy_id, body)


@router.delete("/policies/{policy_id}", status_code=204)
async def delete(policy_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    await auto.delete_policy(ctx, policy_id)
    return Response(status_code=204)


@router.post("/policies/{policy_id}/enable")
async def enable(policy_id: uuid.UUID, body: EnableIn | None = None, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    body = body or EnableIn()
    return await auto.set_enabled(ctx, policy_id, True, revision_no=body.revision_no, acknowledge_external=body.acknowledge_external)


@router.post("/policies/{policy_id}/disable")
async def disable(policy_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.set_enabled(ctx, policy_id, False)


@router.post("/policies/{policy_id}/rollback")
async def rollback(policy_id: uuid.UUID, body: RollbackIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.rollback(ctx, policy_id, body.revision_no)


@router.post("/policies/{policy_id}/simulate")
async def simulate(policy_id: uuid.UUID, revision_no: int | None = None, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.simulate_policy(ctx, policy_id, revision_no=revision_no)


@router.post("/policies/{policy_id}/dry-run")
async def dry_run(policy_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.run_now(ctx, policy_id, dry_run=True)


@router.post("/policies/{policy_id}/run")
async def run(policy_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.run_now(ctx, policy_id)


@router.get("/policies/{policy_id}/revisions")
async def revisions(policy_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await auto.list_revisions(ctx, policy_id)


@router.get("/policies/{policy_id}/revisions/{revision_no}")
async def revision(policy_id: uuid.UUID, revision_no: int, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.get_revision(ctx, policy_id, revision_no)


@router.get("/policies/{policy_id}/history")
async def history(policy_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.history(ctx, policy_id)


@router.get("/policy-runs")
async def runs(policy_id: uuid.UUID | None = None, limit: int = 50, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await auto.list_runs(ctx, policy_id=policy_id, limit=limit)


@router.get("/policy-runs/{run_id}")
async def run_detail(run_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.get_run(ctx, run_id)


@router.get("/automation/status")
async def status(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await auto.status(ctx)
