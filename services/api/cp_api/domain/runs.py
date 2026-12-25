"""Agent capability configuration and redacted run history."""

from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from cp_agents.registry import BY_KEY, CAPABILITIES, Capability, ToolCall, authorise_tool
from cp_contracts import Role
from sqlalchemy import select

from .. import models as m
from ..core import Ctx, audit
from ..db import session_scope
from ..errors import NotFound, PolicyBlocked, Unprocessable
from ..redaction import redact, redact_text
from ..telemetry import AGENT_RUNS, no_content_var


@dataclass
class Run:
    agent_key: str
    engine: str = "deterministic"
    provider_name: str | None = None
    output: dict[str, Any] = field(default_factory=dict)
    decision: str | None = None
    evidence: list[Any] = field(default_factory=list)
    cost: float = 0.0
    status: str = "ok"


async def agent_settings(ctx: Ctx, agent_key: str) -> dict[str, Any]:
    cap = BY_KEY.get(agent_key)
    if cap is None:
        raise NotFound("unknown capability")
    cfg = (
        await ctx.db.execute(select(m.AgentConfig).where(m.AgentConfig.tenant_id == ctx.tenant_id,
                                                         m.AgentConfig.agent_key == agent_key))
    ).scalar_one_or_none()
    return _merge(cap, cfg)


def _merge(cap: Capability, cfg: m.AgentConfig | None) -> dict[str, Any]:
    base = cap.schema()
    base.update({
        "enabled": True if cfg is None else cfg.enabled,
        "route": cap.route.value if cfg is None else cfg.route,
        "provider_id": None if cfg is None or cfg.provider_id is None else str(cfg.provider_id),
        "use_model": (cap.engine == "hybrid" and cap.model_default) if cfg is None else (cfg.use_model and cap.engine == "hybrid"),
        "budget_per_run": cap.budget_per_run if cfg is None or cfg.budget_per_run is None else cfg.budget_per_run,
        "budget_daily": None if cfg is None else cfg.budget_daily,
        "timeout_s": cap.timeout_s if cfg is None else cfg.timeout_s,
        "retries": cap.retries if cfg is None else cfg.retries,
        "permitted_tools": cap.tools if cfg is None or not cfg.permitted_tools
        else [t for t in cfg.permitted_tools if t in cap.tools],
        "status": "ready" if (cfg is None or cfg.enabled) else "disabled",
    })
    return base


async def list_agents(ctx: Ctx) -> list[dict[str, Any]]:
    cfgs = {c.agent_key: c for c in (await ctx.db.execute(
        select(m.AgentConfig).where(m.AgentConfig.tenant_id == ctx.tenant_id))).scalars()}
    return [_merge(cap, cfgs.get(cap.key)) for cap in CAPABILITIES]


async def configure_agent(ctx: Ctx, agent_key: str, changes: dict[str, Any]) -> dict[str, Any]:
    ctx.require(Role.ADMIN)
    cap = BY_KEY.get(agent_key)
    if cap is None:
        raise NotFound("unknown capability")
    cfg = (
        await ctx.db.execute(select(m.AgentConfig).where(m.AgentConfig.tenant_id == ctx.tenant_id,
                                                         m.AgentConfig.agent_key == agent_key).with_for_update())
    ).scalar_one_or_none()
    if cfg is None:
        cfg = m.AgentConfig(tenant_id=ctx.tenant_id, agent_key=agent_key, route=cap.route.value,
                            use_model=cap.engine == "hybrid" and cap.model_default,  # configuring one setting changes no other
                            timeout_s=cap.timeout_s, retries=cap.retries, permitted_tools=list(cap.tools))
        ctx.db.add(cfg)
    if "permitted_tools" in changes:
        extra = [t for t in changes["permitted_tools"] if t not in cap.tools]
        if extra:
            # a tenant may narrow the allow-list, never widen it
            raise Unprocessable("tools outside the capability's allow-list cannot be granted", detail=extra)
    for k in ("enabled", "route", "use_model", "budget_per_run", "budget_daily", "timeout_s", "retries",
              "permitted_tools"):
        if k in changes and changes[k] is not None:
            setattr(cfg, k, changes[k])
    if "provider_id" in changes:
        pid = None
        if changes["provider_id"]:
            try:
                pid = uuid.UUID(str(changes["provider_id"]))
            except ValueError as e:
                raise Unprocessable("unknown provider") from e
            known = (await ctx.db.execute(select(m.Provider.id).where(
                m.Provider.id == pid, m.Provider.tenant_id == ctx.tenant_id))).scalar_one_or_none()
            if known is None:
                raise Unprocessable("unknown provider")
        cfg.provider_id = pid
    await ctx.db.flush()
    await audit(ctx, "agent.configured", "agent", agent_key, {k: v for k, v in changes.items()})
    return _merge(cap, cfg)


def check_tool(agent_key: str, tool: str, permitted: list[str] | None = None) -> None:
    ok, reason = authorise_tool(agent_key, ToolCall(tool=tool), permitted)
    if not ok:
        raise PolicyBlocked(reason, code="tool_denied")


@asynccontextmanager
async def agent_run(ctx: Ctx, agent_key: str, *, input: dict[str, Any] | None = None,
                    application_id: uuid.UUID | None = None):
    """Record one capability run with redacted input/output. A disabled capability refuses to run."""
    settings = await agent_settings(ctx, agent_key)
    started = time.perf_counter()
    run = Run(agent_key=agent_key)
    hide = no_content_var.get()
    clean_in = {} if hide else redact(input or {}, pii=True)
    if not settings["enabled"]:
        ctx.db.add(m.AgentRun(tenant_id=ctx.tenant_id, user_id=ctx.user_id, agent_key=agent_key, status="skipped",
                              input_redacted=clean_in, decision="capability is disabled",
                              application_id=application_id, correlation_id=ctx.correlation_id))
        AGENT_RUNS.labels(agent_key, "skipped", "none").inc()
        await ctx.db.flush()
        raise PolicyBlocked(f"capability '{agent_key}' is disabled", code="agent_disabled")
    try:
        yield run
    except Exception as e:
        latency = int((time.perf_counter() - started) * 1000)
        AGENT_RUNS.labels(agent_key, "failed", run.engine).inc()
        # the caller's transaction will roll back; keep the failure record in its own transaction
        try:
            async with session_scope() as db2:
                db2.add(m.AgentRun(
                    tenant_id=ctx.tenant_id, user_id=ctx.user_id, agent_key=agent_key,
                    status="denied" if isinstance(e, PolicyBlocked) else "failed", engine=run.engine,
                    provider_name=run.provider_name, input_redacted=clean_in,
                    error=redact_text(f"{type(e).__name__}: {e}", limit=500), latency_ms=latency,
                    application_id=application_id, correlation_id=ctx.correlation_id))
        except Exception:  # noqa: BLE001, S110 - never mask the original error
            pass
        raise
    latency = int((time.perf_counter() - started) * 1000)
    ctx.db.add(m.AgentRun(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, agent_key=agent_key, status=run.status, engine=run.engine,
        provider_name=run.provider_name, input_redacted=clean_in,
        output_redacted={} if hide else redact(run.output, pii=True),
        decision=None if hide or run.decision is None else redact_text(run.decision, limit=1000),
        evidence=[] if hide else redact(run.evidence, pii=True), latency_ms=latency, cost=run.cost,
        application_id=application_id, correlation_id=ctx.correlation_id))
    AGENT_RUNS.labels(agent_key, run.status, run.engine).inc()


async def list_runs(ctx: Ctx, *, agent_key: str | None = None, limit: int = 50) -> list[m.AgentRun]:
    stmt = select(m.AgentRun).where(m.AgentRun.tenant_id == ctx.tenant_id, m.AgentRun.user_id == ctx.user_id)
    if agent_key:
        stmt = stmt.where(m.AgentRun.agent_key == agent_key)
    return list((await ctx.db.execute(stmt.order_by(m.AgentRun.created_at.desc(), m.AgentRun.id).limit(min(limit, 200)))).scalars())
