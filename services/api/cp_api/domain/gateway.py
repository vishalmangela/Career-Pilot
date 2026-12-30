"""Model providers of a tenant: settings, connection tests, routing, budgets, usage and guarded calls.

A provider row stores a *reference* to its credential. The credential is resolved just before a call and
never appears in a view, a log line, an audit entry, a usage row or an error message.

Three rules that everything else in this module serves:

* a destination other than ``local`` is only used after a human administrator approved it, and changing
  where a provider points voids that approval;
* under local-only mode nothing but local providers is selected, and the egress boundary refuses a
  public address even if selection were wrong;
* a model is an optional enhancement. When no permitted provider can serve a request the caller gets a
  reason, not a fabricated answer.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from cp_agents.registry import BY_KEY
from cp_contracts import Role
from cp_gateway import prompts
from cp_gateway.adapters.others import clean_path
from cp_gateway.catalog import ADAPTERS, catalog, endpoint_of, origins_of
from cp_gateway.egress import EgressPolicy, classify
from cp_gateway.router import Gateway, GatewayError
from cp_gateway.types import ROUTES, GenerateRequest, Message, ProviderConfig, ProviderError, estimate_tokens
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, is_local_only, resolve_secret, secret_purpose, utcnow
from ..db import session_scope
from ..errors import Conflict, Forbidden, NotFound, PolicyBlocked, Unprocessable
from ..redaction import find_secrets, redact_text
from ..telemetry import PROVIDER_CALLS, PROVIDER_LATENCY, log
from .runs import agent_settings

PRIVACY = ("local", "private_cloud", "public_cloud")
AUTH_TYPES = ("bearer", "api_key", "none", "sigv4", "oauth")
# changing any of these changes where data goes, so an earlier destination approval no longer applies
SENSITIVE_KEY = "sensitive_approved"  # kept in ``extra``; only approve_destination may write it
DESTINATION_FIELDS = ("kind", "endpoint", "region", "privacy", "deployment", "extra")
BUILTIN_NAME = "built-in"
RESERVATION_TTL = timedelta(minutes=10)


class ProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str
    endpoint: str | None = Field(default=None, max_length=500)
    secret_ref_id: uuid.UUID | None = None
    auth_type: str = "bearer"
    region: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=160)
    embedding_model: str | None = Field(default=None, max_length=160)
    deployment: str | None = Field(default=None, max_length=160)
    api_version: str | None = Field(default=None, max_length=40)
    context_window: int | None = Field(default=None, ge=256, le=10_000_000)
    max_output_tokens: int = Field(default=1024, ge=16, le=200_000)
    temperature: float = Field(default=0.2, ge=0, le=2)
    timeout_s: float = Field(default=60, ge=1, le=600)
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=100_000)
    price_in_per_mtok: float | None = Field(default=None, ge=0, le=100_000)
    price_out_per_mtok: float | None = Field(default=None, ge=0, le=100_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    budget_daily: float | None = Field(default=None, ge=0, le=1_000_000)
    budget_monthly: float | None = Field(default=None, ge=0, le=10_000_000)
    privacy: str = "public_cloud"
    enabled: bool = False
    priority: int = Field(default=100, ge=0, le=10_000)
    routes: list[str] = Field(default_factory=list)
    quality_tier: int = Field(default=2, ge=1, le=3)
    latency_tier: int = Field(default=2, ge=1, le=3)
    extra: dict[str, Any] = Field(default_factory=dict)


class ProviderPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    endpoint: str | None = Field(default=None, max_length=500)
    secret_ref_id: uuid.UUID | None = None
    auth_type: str | None = None
    region: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=160)
    embedding_model: str | None = Field(default=None, max_length=160)
    deployment: str | None = Field(default=None, max_length=160)
    api_version: str | None = Field(default=None, max_length=40)
    context_window: int | None = Field(default=None, ge=256, le=10_000_000)
    max_output_tokens: int | None = Field(default=None, ge=16, le=200_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    timeout_s: float | None = Field(default=None, ge=1, le=600)
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=100_000)
    price_in_per_mtok: float | None = Field(default=None, ge=0, le=100_000)
    price_out_per_mtok: float | None = Field(default=None, ge=0, le=100_000)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    budget_daily: float | None = Field(default=None, ge=0, le=1_000_000)
    budget_monthly: float | None = Field(default=None, ge=0, le=10_000_000)
    privacy: str | None = None
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=0, le=10_000)
    routes: list[str] | None = None
    quality_tier: int | None = Field(default=None, ge=1, le=3)
    latency_tier: int | None = Field(default=None, ge=1, le=3)
    extra: dict[str, Any] | None = None


# ============================================================================================ configuration


def _local_origins() -> set[str]:
    """The operator's list of local model servers, as ``host:port``."""
    return get_settings().host_list(get_settings().local_model_hosts)


def _settings() -> tuple[str, set[str], set[str]]:
    """(model mode, sandbox origins, hosts exempt from the private-address block)."""
    s = get_settings()
    mode = s.model_mode
    origins: set[str] = set()
    if mode != "live":
        u = urlsplit(s.sandbox_url)
        if u.hostname:
            origins.add(f"{u.hostname.lower()}:{u.port or (443 if u.scheme == 'https' else 80)}")
    return mode, origins, {h.lower() for h in s.host_list(s.ssrf_allow_hosts)}


def builtin_config() -> ProviderConfig:
    return ProviderConfig(name=BUILTIN_NAME, kind="builtin", privacy="local", auth_type="none", enabled=True,
                          priority=10_000, destination_approved=True, quality_tier=1, latency_tier=1)


def to_config(row: m.Provider, credential: str | None = None) -> ProviderConfig:
    return ProviderConfig(
        id=str(row.id), name=row.name, kind=row.kind, endpoint=row.endpoint, credential=credential,
        auth_type=row.auth_type, region=row.region, model=row.model, embedding_model=row.embedding_model,
        deployment=row.deployment, api_version=row.api_version, context_window=row.context_window,
        max_output_tokens=row.max_output_tokens, temperature=row.temperature, timeout_s=row.timeout_s,
        rate_limit_rpm=row.rate_limit_rpm, price_in_per_mtok=row.price_in_per_mtok,
        price_out_per_mtok=row.price_out_per_mtok, currency=row.currency, budget_daily=row.budget_daily,
        budget_monthly=row.budget_monthly, privacy=row.privacy,  # type: ignore[arg-type]
        destination_approved=row.data_destination_approved,
        sensitive_approved=row.data_destination_approved and (row.extra or {}).get(SENSITIVE_KEY) is True, enabled=row.enabled, priority=row.priority,
        routes=list(row.routes or []), quality_tier=row.quality_tier, latency_tier=row.latency_tier,
        extra=dict(row.extra or {}))


def _origin(url: str | None) -> str:
    if not url:
        return ""
    u = urlsplit(url)
    return f"{(u.hostname or '').lower()}:{u.port or (443 if u.scheme == 'https' else 80)}"


# setting names that carry a credential ("input_tokens" in a REST mapping is not one)
_CREDENTIAL_KEY = re.compile(r"(?i)(^|[_\-. ])(api[_-]?key|secret|password|passwd|authorization|bearer|credentials?|"
                             r"private[_-]?key|access[_-]?key|token|cookie)$")


def _no_self_approval(extra: dict[str, Any] | None) -> None:
    if SENSITIVE_KEY in (extra or {}):
        raise Unprocessable("sending personal data is allowed through the destination approval only")


def _secretish(value: Any, path: str = "extra") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if _CREDENTIAL_KEY.search(str(k)):
                found.append(f"{path}.{k}")
            found += _secretish(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            found += _secretish(v, f"{path}[{i}]")
    elif isinstance(value, str) and find_secrets(value):
        found.append(path)
    return found


async def _validate(data: dict[str, Any]) -> None:
    """Reject a configuration that could not be used safely. ``data`` is the complete provider."""
    mode, sandbox, allow = _settings()
    kind = data["kind"]
    cls = ADAPTERS.get(kind)
    if cls is None:
        raise Unprocessable(f"unknown provider kind '{kind}'", detail=sorted(ADAPTERS))
    if kind == "builtin":
        raise Unprocessable("the built-in local engine is always available and is not configured as a provider")
    if data["privacy"] not in PRIVACY:
        raise Unprocessable("privacy must be one of local, private_cloud, public_cloud")
    if data["auth_type"] not in AUTH_TYPES:
        raise Unprocessable(f"auth_type must be one of {', '.join(AUTH_TYPES)}")
    bad_routes = [r for r in data.get("routes") or [] if r not in ROUTES]
    if bad_routes:
        raise Unprocessable("unknown routing class", detail=bad_routes)
    extra = data.get("extra") or {}
    if len(json.dumps(extra)) > 20_000:
        raise Unprocessable("extra is limited to 20 kB")
    secretish = _secretish(extra)
    if secretish:
        raise Unprocessable("credentials belong in a secret reference, not in the provider's extra settings",
                            detail=secretish)
    if kind == "rest" and not isinstance(extra.get("mapping"), dict):
        raise Unprocessable("a custom REST provider needs extra.mapping")
    if kind == "rest":
        mapping = extra["mapping"]
        sections = [mapping, *(v for k, v in mapping.items() if k in ("embed", "models", "stream") and isinstance(v, dict))]
        for sec in sections:
            try:
                clean_path(sec.get("path"))
            except ProviderError as e:
                raise Unprocessable(e.detail or "invalid mapping path", detail={"path": str(sec.get("path"))[:200]}) from e
    if kind == "vertex" and not extra.get("project"):
        raise Unprocessable("Vertex AI needs extra.project")
    if kind == "bedrock" and not data.get("region") and not data.get("endpoint"):
        raise Unprocessable("Amazon Bedrock needs a region")
    cfg = ProviderConfig(name=data["name"], kind=kind, endpoint=data.get("endpoint"), region=data.get("region"),
                         privacy=data["privacy"], extra=extra)
    url = endpoint_of(cfg)
    if not url:
        raise Unprocessable("this provider kind needs an endpoint")
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Unprocessable("endpoint must be an http(s) URL")
    if u.username or u.password:
        raise Unprocessable("credentials must not be part of the endpoint URL")
    if u.query or u.fragment:
        raise Unprocessable("endpoint must not carry a query string or fragment")
    is_local = data["privacy"] == "local"
    is_sandbox = _origin(url) in sandbox
    where, _ = await asyncio.to_thread(classify, u.hostname, EgressPolicy(allow_private=True, allow_hosts=allow))
    if is_local:
        if where == "public":
            raise Unprocessable("this endpoint resolves to a public address, so it cannot be declared local")
        if where == "mixed":
            raise Unprocessable("this endpoint resolves to both private and public addresses")
        if not is_sandbox and _origin(url) not in _local_origins():
            # "local" opens a private address, so it is limited to model servers the operator listed
            raise Unprocessable("this host and port are not on the installation's list of local model servers "
                                "(CP_LOCAL_MODEL_HOSTS)", detail={"origin": _origin(url)})
    else:
        if u.scheme != "https" and not is_sandbox and u.hostname.lower() not in allow:
            raise Unprocessable("a provider that is not local must use https")
        if where in ("local", "mixed") and not is_sandbox and u.hostname.lower() not in allow:
            raise Unprocessable("this endpoint resolves to a private address; declare the provider local or use its "
                                "public endpoint")


    control = extra.get("control_endpoint")
    if control is not None:
        # the discovery endpoint is a destination like any other: same rules, same sandbox boundary
        c = urlsplit(str(control))
        if kind != "bedrock":
            raise Unprocessable("control_endpoint only applies to Amazon Bedrock")
        if c.scheme not in ("http", "https") or not c.hostname or c.username or c.password or c.query or c.fragment:
            raise Unprocessable("control_endpoint must be a plain http(s) URL")
        c_sandbox = _origin(str(control)) in sandbox
        if c_sandbox != is_sandbox:
            raise Unprocessable("control_endpoint and endpoint must both be the sandbox, or neither")
        if not c_sandbox and is_local:
            # a local provider reaches private addresses, so each of its origins must be on the operator's list
            if _origin(str(control)) not in _local_origins():
                raise Unprocessable("control_endpoint is not on the installation's list of local model servers "
                                    "(CP_LOCAL_MODEL_HOSTS)", detail={"origin": _origin(str(control))})
        elif not c_sandbox:
            c_where, _ = await asyncio.to_thread(classify, c.hostname, EgressPolicy(allow_private=True, allow_hosts=allow))
            if c.scheme != "https" or c_where != "public":
                raise Unprocessable("control_endpoint must be a public https address")


async def _row(ctx: Ctx, provider_id: uuid.UUID | str, *, lock: bool = False) -> m.Provider:
    try:
        pid = provider_id if isinstance(provider_id, uuid.UUID) else uuid.UUID(str(provider_id))
    except ValueError as e:
        raise NotFound("provider not found") from e
    stmt = select(m.Provider).where(m.Provider.id == pid, m.Provider.tenant_id == ctx.tenant_id)
    row = (await ctx.db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if row is None:
        raise NotFound("provider not found")
    return row


async def _check_secret(ctx: Ctx, ref_id: uuid.UUID | None) -> None:
    if ref_id is None:
        return
    name = (await ctx.db.execute(select(m.SecretReference.name).where(
        m.SecretReference.id == ref_id, m.SecretReference.tenant_id == ctx.tenant_id))).scalar_one_or_none()
    # a mailbox password is never a provider credential: attaching it would send it to the provider's endpoint
    if name is None or secret_purpose(name) != "provider":
        raise Unprocessable("unknown secret reference")


def provider_view(row: m.Provider) -> dict[str, Any]:
    mode, sandbox, _ = _settings()
    cls = ADAPTERS.get(row.kind)
    cfg = to_config(row)
    url = endpoint_of(cfg)
    is_sandbox = _origin(url) in sandbox
    health = dict(row.last_health or {})
    # a "local" provider is only usable while its host is on the operator's list of local model servers
    local_ok = row.privacy != "local" or is_sandbox or row.kind == "builtin" or _origin(url) in _local_origins()
    usable = row.enabled and local_ok and (row.privacy == "local" or row.data_destination_approved)
    return {
        "id": str(row.id), "name": row.name, "kind": row.kind, "endpoint": row.endpoint, "effective_endpoint": url,
        "has_credential": row.secret_ref_id is not None,
        "secret_ref_id": str(row.secret_ref_id) if row.secret_ref_id else None, "auth_type": row.auth_type,
        "region": row.region, "model": row.model, "embedding_model": row.embedding_model, "deployment": row.deployment,
        "api_version": row.api_version, "context_window": row.context_window,
        "max_output_tokens": row.max_output_tokens, "temperature": row.temperature, "timeout_s": row.timeout_s,
        "rate_limit_rpm": row.rate_limit_rpm, "price_in_per_mtok": row.price_in_per_mtok,
        "price_out_per_mtok": row.price_out_per_mtok, "currency": row.currency, "budget_daily": row.budget_daily,
        "budget_monthly": row.budget_monthly, "privacy": row.privacy,
        "data_destination_approved": row.data_destination_approved,
        "sensitive_approved": row.data_destination_approved and (row.extra or {}).get(SENSITIVE_KEY) is True, "enabled": row.enabled, "priority": row.priority,
        "routes": list(row.routes or []), "quality_tier": row.quality_tier, "latency_tier": row.latency_tier,
        "extra": row.extra or {}, "capabilities": cls.capabilities.as_dict() if cls else {},
        "docs": cls.docs if cls else None, "last_health": health,
        "evidence": "sandbox" if is_sandbox else ("local" if row.privacy == "local" else "live"),
        # true only after a real, authorised round trip to the real service was recorded
        "live_verified": bool(health.get("ok")) and health.get("evidence") == "live",
        "usable": usable,
        "blocked_reason": None if usable else ("disabled" if not row.enabled else "local_host_not_allowed" if not local_ok
                                               else "destination_not_approved"),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if getattr(row, "updated_at", None) else None,
    }


async def list_providers(ctx: Ctx) -> list[dict[str, Any]]:
    rows = (await ctx.db.execute(select(m.Provider).where(m.Provider.tenant_id == ctx.tenant_id)
                                 .order_by(m.Provider.priority, m.Provider.name))).scalars()
    builtin = {"id": None, "name": BUILTIN_NAME, "kind": "builtin", "privacy": "local", "enabled": True,
               "usable": True, "evidence": "local", "live_verified": False, "builtin": True,
               "capabilities": ADAPTERS["builtin"].capabilities.as_dict(), "model": None,
               "embedding_model": "hash-256-v1", "data_destination_approved": True, "priority": 10_000}
    return [*[provider_view(r) for r in rows], builtin]


async def create_provider(ctx: Ctx, body: ProviderIn) -> dict[str, Any]:
    ctx.require(Role.ADMIN)
    data = body.model_dump()
    _no_self_approval(data["extra"])
    await _validate(data)
    await _check_secret(ctx, body.secret_ref_id)
    exists = (await ctx.db.execute(select(m.Provider.id).where(m.Provider.tenant_id == ctx.tenant_id,
                                                               m.Provider.name == body.name))).scalar_one_or_none()
    if exists is not None or body.name == BUILTIN_NAME:
        raise Conflict("a provider with this name already exists")
    cls = ADAPTERS[body.kind]
    row = m.Provider(tenant_id=ctx.tenant_id, **data, data_destination_approved=False,
                     capabilities=cls.capabilities.as_dict(), last_health={})
    ctx.db.add(row)
    await ctx.db.flush()
    await audit(ctx, "provider.created", "provider", row.id, {"name": row.name, "kind": row.kind, "privacy": row.privacy,
                                                              "endpoint": row.endpoint})
    await ctx.db.refresh(row)
    return provider_view(row)


async def update_provider(ctx: Ctx, provider_id: uuid.UUID | str, body: ProviderPatch) -> dict[str, Any]:
    ctx.require(Role.ADMIN)
    row = await _row(ctx, provider_id, lock=True)
    changes = body.model_dump(exclude_unset=True)
    _no_self_approval(changes.get("extra"))
    if "name" in changes and changes["name"] != row.name:
        clash = (await ctx.db.execute(select(m.Provider.id).where(
            m.Provider.tenant_id == ctx.tenant_id, m.Provider.name == changes["name"]))).scalar_one_or_none()
        if clash is not None or changes["name"] == BUILTIN_NAME:
            raise Conflict("a provider with this name already exists")
    if "secret_ref_id" in changes:
        await _check_secret(ctx, changes["secret_ref_id"])
    current = {k: getattr(row, k) for k in ProviderIn.model_fields}
    merged = {**current, **changes}
    await _validate(merged)
    moved = [k for k in DESTINATION_FIELDS if k in changes and changes[k] != current.get(k)]
    for k, v in changes.items():
        setattr(row, k, v)
    if moved and row.data_destination_approved:
        row.data_destination_approved = False  # the approval was for the previous destination
    if moved:
        row.last_health = {}
        row.extra = {k: v for k, v in (row.extra or {}).items() if k != SENSITIVE_KEY}
    await ctx.db.flush()
    await audit(ctx, "provider.updated", "provider", row.id,
                {"fields": sorted(changes), "destination_approval_voided": bool(moved)})
    await ctx.db.refresh(row)
    return provider_view(row)


async def delete_provider(ctx: Ctx, provider_id: uuid.UUID | str) -> None:
    ctx.require(Role.ADMIN)
    row = await _row(ctx, provider_id, lock=True)
    await audit(ctx, "provider.deleted", "provider", row.id, {"name": row.name})
    await ctx.db.delete(row)
    await ctx.db.flush()


async def approve_destination(ctx: Ctx, provider_id: uuid.UUID | str, approved: bool, sensitive: bool = False) -> dict[str, Any]:
    """Record a human administrator's decision that candidate data may be sent to this destination.

    ``sensitive`` is a second, separate decision: whether personal career data may go to a public service."""
    ctx.require(Role.ADMIN)
    if not ctx.human:
        raise Forbidden("only a signed-in administrator can approve a data destination")
    row = await _row(ctx, provider_id, lock=True)
    row.data_destination_approved = bool(approved)
    row.extra = {**{k: v for k, v in (row.extra or {}).items() if k != SENSITIVE_KEY}, **({SENSITIVE_KEY: True} if approved and sensitive else {})}
    await ctx.db.flush()
    await audit(ctx, "provider.destination_approved" if approved else "provider.destination_revoked", "provider", row.id,
                {"name": row.name, "privacy": row.privacy, "sensitive": bool(approved and sensitive), "endpoint": endpoint_of(to_config(row)),
                 "origins": origins_of(to_config(row))})
    await ctx.db.refresh(row)
    return provider_view(row)


# ============================================================================================ gateway


class DbBudget:
    """Daily and monthly provider budgets with reservations, safe across concurrent workers.

    A reservation is taken under a row lock on the provider and committed immediately, so two workers
    cannot both spend the last of a budget. Periods are UTC days and UTC calendar months."""

    def __init__(self, tenant_id: uuid.UUID, correlation_id: str | None = None):
        self.tenant_id, self.correlation_id = tenant_id, correlation_id

    async def reserve(self, provider: ProviderConfig, amount: float) -> Any:
        if not provider.id or (provider.budget_daily is None and provider.budget_monthly is None):
            return None
        pid = uuid.UUID(provider.id)
        async with session_scope() as db:
            row = (await db.execute(select(m.Provider).where(m.Provider.id == pid, m.Provider.tenant_id == self.tenant_id)
                                    .with_for_update())).scalar_one_or_none()
            if row is None:
                raise ProviderError("budget", "the provider no longer exists", provider=provider.name)
            now = utcnow()
            day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
            month0 = day0.replace(day=1)
            spent = dict((await db.execute(select(
                func.coalesce(func.sum(m.Usage.cost).filter(m.Usage.created_at >= day0), 0.0).label("day"),
                func.coalesce(func.sum(m.Usage.cost), 0.0).label("month"),
            ).where(m.Usage.provider_id == pid, m.Usage.created_at >= month0))).one()._mapping)
            held = float((await db.execute(select(func.coalesce(func.sum(m.QuotaReservation.amount), 0.0)).where(
                m.QuotaReservation.provider_id == pid, m.QuotaReservation.status == "held",
                m.QuotaReservation.expires_at > now))).scalar_one())
            if row.budget_daily is not None and float(spent["day"]) + held + amount > row.budget_daily:
                raise ProviderError("budget", "the daily budget of this provider would be exceeded", provider=provider.name)
            if row.budget_monthly is not None and float(spent["month"]) + held + amount > row.budget_monthly:
                raise ProviderError("budget", "the monthly budget of this provider would be exceeded", provider=provider.name)
            res = m.QuotaReservation(tenant_id=self.tenant_id, provider_id=pid, amount=amount, status="held",
                                     expires_at=now + RESERVATION_TTL, correlation_id=self.correlation_id)
            db.add(res)
            await db.flush()
            return res.id

    async def settle(self, token: Any, actual: float) -> None:
        async with session_scope() as db:
            await db.execute(update(m.QuotaReservation).where(m.QuotaReservation.id == token)
                             .values(status="settled", amount=actual))

    async def release(self, token: Any) -> None:
        async with session_scope() as db:
            await db.execute(update(m.QuotaReservation).where(m.QuotaReservation.id == token, m.QuotaReservation.status == "held")
                             .values(status="released"))


def _usage_recorder(ctx: Ctx):  # type: ignore[no-untyped-def]
    tenant_id, user_id, corr = ctx.tenant_id, ctx.user_id, ctx.correlation_id

    async def record(info: dict[str, Any]) -> None:
        PROVIDER_CALLS.labels(info["provider_name"], info["operation"], info["status"]).inc()
        PROVIDER_LATENCY.labels(info["provider_name"], info["operation"]).observe(info["latency_ms"] / 1000)
        if info["status"] != "ok":  # which provider failed and how - never the request, the endpoint or the credential
            log.warning("provider.call_failed", provider=info["provider_name"], operation=info["operation"], status=info["status"],
                        model=info.get("model") or "", latency_ms=info["latency_ms"])
        try:
            async with session_scope() as db:  # own transaction: the cost was incurred whatever the caller does next
                db.add(m.Usage(
                    tenant_id=tenant_id, user_id=user_id,
                    provider_id=uuid.UUID(info["provider_id"]) if info.get("provider_id") else None,
                    provider_name=info["provider_name"], agent_key=info.get("agent_key"), model=info.get("model") or "",
                    operation=info["operation"], prompt_version=info.get("prompt_version"),
                    tokens_in=info["tokens_in"], tokens_out=info["tokens_out"], cost=info["cost"],
                    cost_estimated=True, currency=info.get("currency") or "USD", latency_ms=info["latency_ms"],
                    status=info["status"][:16], correlation_id=corr))
        except Exception as e:  # noqa: BLE001 - accounting must never break the call it accounts for
            log.warning("usage_record_failed", error=type(e).__name__)

    return record


def _masker(terms: list[str] | None):  # type: ignore[no-untyped-def]
    """Outbound redaction for destinations that are not local: secrets, e-mail addresses, phone numbers
    and any term the caller marked confidential."""
    plain = {t.strip() for t in (terms or []) if t and len(t.strip()) >= 3}
    # structured records are sent as JSON, where quotes and accented letters are written differently
    forms = plain | {json.dumps(t, ensure_ascii=a)[1:-1] for t in plain for a in (True, False)}
    # a lookahead finds every start, so terms that overlap each other are all found
    pats = [re.compile(f"(?=({re.escape(t)}))", re.IGNORECASE) for t in forms]

    def mask(text: str) -> str:
        out = redact_text(text, pii=True, limit=None)
        spans: list[list[int]] = []
        for start, end in sorted(hit.span(1) for pat in pats for hit in pat.finditer(out)):
            if spans and start < spans[-1][1]:
                spans[-1][1] = max(spans[-1][1], end)
            else:
                spans.append([start, end])
        for start, end in reversed(spans):
            out = out[:start] + "[confidential]" + out[end:]
        return out

    return mask


async def gateway_for(ctx: Ctx, *, confidential_terms: list[str] | None = None, include_disabled: bool = True) -> Gateway:
    # among equally ranked providers the first one added wins; an unordered read changes with every update
    rows = list((await ctx.db.execute(select(m.Provider).where(m.Provider.tenant_id == ctx.tenant_id)
                                      .order_by(m.Provider.created_at, m.Provider.name))).scalars())
    configs = []
    for r in rows:
        if not r.enabled and not include_disabled:
            continue
        cred = await resolve_secret(ctx.db, ctx.tenant_id, r.secret_ref_id) if r.enabled else None
        configs.append(to_config(r, cred))
    mode, sandbox, allow = _settings()
    return Gateway([*configs, builtin_config()], local_only=await is_local_only(ctx.db, ctx.tenant_id),
                   external_mode=mode, allow_hosts=allow, sandbox_origins=sandbox, local_origins=_local_origins(),
                   budget=DbBudget(ctx.tenant_id, ctx.correlation_id), on_usage=_usage_recorder(ctx),
                   redact=_masker(confidential_terms))


async def _one(ctx: Ctx, provider_id: uuid.UUID | str) -> tuple[m.Provider, ProviderConfig, Gateway]:
    row = await _row(ctx, provider_id)
    cfg = to_config(row, await resolve_secret(ctx.db, ctx.tenant_id, row.secret_ref_id))
    gw = await gateway_for(ctx)
    return row, cfg, gw


async def test_provider(ctx: Ctx, provider_id: uuid.UUID | str) -> dict[str, Any]:
    """A real round trip through the egress boundary. The result is stored with its evidence label."""
    ctx.require(Role.ADMIN)
    row, cfg, gw = await _one(ctx, provider_id)
    result = await gw.test_connection(cfg)
    result.pop("provider", None)
    result.update(checked_at=utcnow().isoformat(), evidence=gw.evidence_label(cfg))
    row.last_health = result
    await ctx.db.flush()
    await audit(ctx, "provider.tested", "provider", row.id, {"ok": bool(result.get("ok")), "status": result.get("status"),
                                                             "reason": result.get("reason"), "evidence": result["evidence"]})
    return {"provider": row.name, **result}


async def discover_models(ctx: Ctx, provider_id: uuid.UUID | str) -> dict[str, Any]:
    ctx.require(Role.ADMIN)
    row, cfg, gw = await _one(ctx, provider_id)
    reason = gw.exclusion(ProviderConfig(**{**cfg.__dict__, "enabled": True, "routes": []}), need="model_discovery",
                          route="quality", sensitive=False)
    if reason:
        return {"provider": row.name, "ok": False, "reason": reason, "models": []}
    adapter = gw.adapter(cfg)
    try:
        models = await asyncio.wait_for(adapter.list_models(), min(cfg.timeout_s, 30))
    except TimeoutError:
        return {"provider": row.name, "ok": False, "reason": "timeout", "models": []}
    except ProviderError as e:
        return {"provider": row.name, "ok": False, "reason": e.kind, "models": []}
    finally:
        closer = getattr(adapter, "aclose", None)
        if closer is not None:
            await closer()
        await adapter.client.aclose()
    return {"provider": row.name, "ok": True, "evidence": gw.evidence_label(cfg),
            "models": [{"id": x.id, "name": x.name, "context_window": x.context_window,
                        "max_output_tokens": x.max_output} for x in models[:500]]}


async def routing_preview(ctx: Ctx, *, route: str = "quality", sensitive: bool = False, need: str = "generate") -> dict[str, Any]:
    if route not in ROUTES:
        raise Unprocessable("unknown routing class", detail=list(ROUTES))
    if need not in ("generate", "stream", "structured_output", "embeddings", "tool_calls"):
        raise Unprocessable("unknown capability")
    gw = await gateway_for(ctx)
    sel = gw.select(need=need, route=route, sensitive=sensitive)
    return {"route": route, "sensitive": sensitive or route == "privacy", "need": need, "local_only": gw.local_only,
            "model_calls": gw.external_mode,
            "order": [{"provider": p.name, "privacy": p.privacy, "priority": p.priority, "quality_tier": p.quality_tier,
                       "latency_tier": p.latency_tier, "evidence": gw.evidence_label(p),
                       "price_per_mtok": (p.price_in_per_mtok or 0) + (p.price_out_per_mtok or 0)} for p in sel.candidates],
            "excluded": sel.excluded}


async def compare(ctx: Ctx, *, prompt: str, providers: list[str], route: str = "quality", sensitive: bool = False,
                  max_tokens: int = 400) -> dict[str, Any]:
    """Send the same request to several providers side by side. Only permitted providers are called."""
    ctx.require(Role.MEMBER)
    if route not in ROUTES:
        raise Unprocessable("unknown routing class", detail=list(ROUTES))
    p, user = prompts.render("compare.freeform", {"prompt": prompt})
    gw = await gateway_for(ctx)
    req = GenerateRequest(messages=[Message(role="user", content=user)], system=p.system, max_tokens=min(max_tokens, p.max_tokens))
    results = await gw.compare(req, providers, route=route, sensitive=sensitive,
                               meta={"agent_key": None, "prompt_version": p.ref})
    await audit(ctx, "provider.compared", "provider", None, {"providers": providers, "route": route})
    return {"prompt_version": p.ref, "results": results,
            "note": "cost figures are estimates from the configured prices, not billing data"}


async def playground(ctx: Ctx, *, prompt: str, route: str = "quality", sensitive: bool = False,
                     provider: str | None = None, max_tokens: int = 400) -> dict[str, Any]:
    """One routed request, with the routing trail: which providers were tried, which were excluded and why."""
    ctx.require(Role.MEMBER)
    if route not in ROUTES:
        raise Unprocessable("unknown routing class", detail=list(ROUTES))
    p, user = prompts.render("compare.freeform", {"prompt": prompt})
    gw = await gateway_for(ctx)
    req = GenerateRequest(messages=[Message(role="user", content=user)], system=p.system, max_tokens=min(max_tokens, p.max_tokens))
    by_name = {c.name: c for c in gw.providers}
    try:
        res = await gw.generate(req, route=route, sensitive=sensitive, pinned=provider,
                                meta={"agent_key": None, "prompt_version": p.ref})
    except GatewayError as e:
        raise PolicyBlocked("no permitted provider could answer", code=e.code, status=409 if e.code == "local_only" else 503,
                            detail={"attempts": e.attempts, "excluded": e.excluded}) from e
    return {"text": res.text, "provider": res.provider, "model": res.model, "finish_reason": res.finish_reason,
            "evidence": gw.evidence_label(by_name[res.provider]) if res.provider in by_name else None,
            "tokens_in": res.usage.input_tokens, "tokens_out": res.usage.output_tokens,
            "usage_estimated": res.usage.estimated, "cost_estimate": res.cost, "latency_ms": res.latency_ms,
            "attempts": res.attempts, "excluded": gw.select(need="generate", route=route, sensitive=sensitive).excluded,
            "prompt_version": p.ref}


# ============================================================================================ usage


async def usage_report(ctx: Ctx, *, days: int = 30, mine: bool = False) -> dict[str, Any]:
    days = max(1, min(days, 366))
    since = utcnow() - timedelta(days=days)
    base = [m.Usage.tenant_id == ctx.tenant_id, m.Usage.created_at >= since]
    if mine or ctx.role not in (Role.ADMIN, Role.OWNER):
        base.append(m.Usage.user_id == ctx.user_id)  # members only see their own usage

    async def grouped(*cols: Any) -> list[dict[str, Any]]:
        stmt = select(*cols, func.count().label("calls"),
                      func.count().filter(m.Usage.status != "ok").label("failed"),
                      func.coalesce(func.sum(m.Usage.tokens_in), 0).label("tokens_in"),
                      func.coalesce(func.sum(m.Usage.tokens_out), 0).label("tokens_out"),
                      func.coalesce(func.sum(m.Usage.cost), 0.0).label("cost"),
                      func.coalesce(func.avg(m.Usage.latency_ms), 0).label("avg_latency_ms")).where(*base).group_by(*cols)
        out = []
        for r in (await ctx.db.execute(stmt)).all():
            d = dict(r._mapping)
            d["cost"], d["avg_latency_ms"] = round(float(d["cost"]), 6), int(d["avg_latency_ms"])
            if "day" in d:
                d["day"] = d["day"].isoformat() if d["day"] is not None else None
            out.append(d)
        return out

    day = func.date_trunc("day", m.Usage.created_at).label("day")
    by_provider = await grouped(m.Usage.provider_name, m.Usage.currency)
    totals: dict[str, Any] = {"calls": sum(r["calls"] for r in by_provider), "failed": sum(r["failed"] for r in by_provider),
                              "tokens_in": sum(r["tokens_in"] for r in by_provider),
                              "tokens_out": sum(r["tokens_out"] for r in by_provider), "cost_by_currency": {}}
    for r in by_provider:
        totals["cost_by_currency"][r["currency"]] = round(totals["cost_by_currency"].get(r["currency"], 0.0) + r["cost"], 6)
    return {"days": days, "scope": "user" if len(base) == 3 else "tenant", "sample_size": totals["calls"], "totals": totals,
            "by_provider": by_provider, "by_model": await grouped(m.Usage.provider_name, m.Usage.model),
            "by_agent": await grouped(m.Usage.agent_key), "by_operation": await grouped(m.Usage.operation, m.Usage.status),
            "by_day": sorted(await grouped(day), key=lambda r: r["day"] or ""),
            "cost_basis": "estimate from configured prices and reported or estimated token counts; not billing data"}


async def budget_status(ctx: Ctx) -> list[dict[str, Any]]:
    now = utcnow()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month0 = day0.replace(day=1)
    rows = list((await ctx.db.execute(select(m.Provider).where(m.Provider.tenant_id == ctx.tenant_id)
                                      .order_by(m.Provider.name))).scalars())
    out = []
    for r in rows:
        spent = (await ctx.db.execute(select(
            func.coalesce(func.sum(m.Usage.cost).filter(m.Usage.created_at >= day0), 0.0),
            func.coalesce(func.sum(m.Usage.cost), 0.0)).where(m.Usage.provider_id == r.id, m.Usage.created_at >= month0))).one()
        held = float((await ctx.db.execute(select(func.coalesce(func.sum(m.QuotaReservation.amount), 0.0)).where(
            m.QuotaReservation.provider_id == r.id, m.QuotaReservation.status == "held",
            m.QuotaReservation.expires_at > now))).scalar_one())
        out.append({"provider_id": str(r.id), "provider": r.name, "currency": r.currency,
                    "budget_daily": r.budget_daily, "spent_today": round(float(spent[0]), 6),
                    "budget_monthly": r.budget_monthly, "spent_month": round(float(spent[1]), 6), "reserved": round(held, 6),
                    "daily_remaining": None if r.budget_daily is None else round(max(0.0, r.budget_daily - float(spent[0]) - held), 6),
                    "monthly_remaining": None if r.budget_monthly is None else round(max(0.0, r.budget_monthly - float(spent[1]) - held), 6),
                    "period": "UTC day / UTC calendar month", "cost_basis": "estimate"})
    return out


def provider_catalog() -> dict[str, Any]:
    mode, sandbox, _ = _settings()
    return {"kinds": [k for k in catalog() if k["kind"] != "builtin"], "routes": list(ROUTES), "privacy": list(PRIVACY),
            "model_calls": mode, "prompts": prompts.catalog(),
            "routing": {"cost": "cheapest configured price first", "quality": "highest quality tier first",
                        "latency": "fastest latency tier first", "privacy": "most private destination first; "
                        "public destinations are never used for sensitive requests"}}


# ============================================================================================ guarded model calls


@dataclass
class ModelOutcome:
    """Result of an optional model enhancement. ``used`` is False whenever the deterministic result
    must stand, and ``reason`` then says why."""

    used: bool = False
    text: str = ""
    structured: Any = None
    provider: str | None = None
    model: str | None = None
    reason: str | None = None
    evidence: str | None = None
    prompt_version: str | None = None
    cost: float = 0.0
    latency_ms: int = 0
    attempts: list[dict[str, Any]] = field(default_factory=list)
    excluded: list[dict[str, Any]] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {"used": self.used, "provider": self.provider, "model": self.model, "reason": self.reason,
                "evidence": self.evidence, "prompt_version": self.prompt_version, "cost_estimate": self.cost,
                "latency_ms": self.latency_ms, "attempts": self.attempts}


async def _agent_gate(ctx: Ctx, agent_key: str, gw: Gateway, prompt_chars: int, max_tokens: int, route: str,
                      sensitive: bool, need: str, pinned: str | None) -> tuple[str | None, list[ProviderConfig], list[dict[str, Any]], dict[str, Any]]:
    """Capability-level checks before a model call. Returns (refusal reason, candidates, excluded, settings)."""
    settings = await agent_settings(ctx, agent_key)
    if not settings["enabled"]:
        raise PolicyBlocked(f"capability '{agent_key}' is disabled", code="agent_disabled")
    if not settings["use_model"]:
        return "model_not_enabled_for_capability", [], [], settings
    sel = gw.select(need=need, route=route, sensitive=sensitive, pinned=pinned)
    candidates = [p for p in sel.candidates if p.kind != "builtin"]
    if not candidates:
        reason = "local_only" if gw.local_only and any(e["reason"] == "local_only" for e in sel.excluded) else "no_permitted_provider"
        return reason, [], sel.excluded, settings
    per_run = settings.get("budget_per_run")
    if per_run is not None:
        est, _ = candidates[0].price(estimate_tokens("x" * prompt_chars), max_tokens)
        if est > per_run:
            return "over_capability_run_budget", [], sel.excluded, settings
    daily = settings.get("budget_daily")
    if daily is not None:
        day0 = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        spent = float((await ctx.db.execute(select(func.coalesce(func.sum(m.Usage.cost), 0.0)).where(
            m.Usage.tenant_id == ctx.tenant_id, m.Usage.agent_key == agent_key, m.Usage.created_at >= day0))).scalar_one())
        if spent >= daily:
            return "capability_daily_budget_exhausted", [], sel.excluded, settings
    return None, candidates, sel.excluded, settings


async def model_call(ctx: Ctx, agent_key: str, prompt_key: str, variables: dict[str, Any], *, route: str | None = None,
                     sensitive: bool | None = None, confidential_terms: list[str] | None = None,
                     max_tokens: int | None = None, deadline_s: float | None = None) -> ModelOutcome:
    """Run one versioned prompt through the gateway for a capability. Never raises for provider trouble:
    the outcome says whether a model answered and, if not, why."""
    cap = BY_KEY.get(agent_key)
    if cap is None:
        raise NotFound("unknown capability")
    p, user = prompts.render(prompt_key, variables)
    if confidential_terms is None:  # no caller can forget them
        from .interview import confidential_terms as load_terms

        confidential_terms = await load_terms(ctx)
    gw = await gateway_for(ctx, confidential_terms=confidential_terms, include_disabled=False)
    need = "structured_output" if p.schema is not None else "generate"
    sens = cap.sensitive if sensitive is None else sensitive
    settings_route = (await agent_settings(ctx, agent_key))["route"]
    use_route = route or settings_route
    req = GenerateRequest(messages=[Message(role="user", content=user)], system=p.system,
                          max_tokens=max_tokens or p.max_tokens, json_schema=p.schema, schema_name=p.schema_name)
    refusal, candidates, excluded, settings = await _agent_gate(
        ctx, agent_key, gw, req.prompt_chars(), req.max_tokens, use_route, sens, need, None)
    out = ModelOutcome(prompt_version=p.ref, excluded=excluded)
    if refusal:
        out.reason = refusal
        return out
    pinned = settings.get("provider_id")
    try:
        res = await gw.generate(req, route=use_route, sensitive=sens, pinned=pinned, only=[c.name for c in candidates],
                                retries=int(settings.get("retries") or 0),
                                deadline_s=deadline_s or float(settings.get("timeout_s") or 30),
                                meta={"agent_key": agent_key, "prompt_version": p.ref})
    except GatewayError as e:
        out.reason, out.attempts = ("provider_unavailable" if e.code == "all_failed" else e.code), e.attempts
        return out
    by_name = {c.name: c for c in candidates}
    out.attempts, out.provider, out.model = res.attempts, res.provider, res.model
    out.cost, out.latency_ms = res.cost, res.latency_ms
    out.evidence = gw.evidence_label(by_name[res.provider]) if res.provider in by_name else None
    if res.finish_reason == "refusal":
        out.reason = "model_refused"
        return out
    if p.schema is not None and res.structured is None:
        out.reason = "invalid_structured_output"
        return out
    if not res.text.strip() and res.structured is None:
        out.reason = "empty_output"
        return out
    out.used, out.text, out.structured = True, res.text.strip(), res.structured
    return out
