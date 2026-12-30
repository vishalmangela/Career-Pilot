"""Routing, failover and protection in front of the adapters.

Selection is a filter followed by an ordering:

* filter - enabled, declares the needed capability, serves the route, **permitted destination**
  (local providers always; any other only when its data destination was approved; under local-only mode
  nothing but local; for sensitive requests nothing public), circuit closed, inside its rate limit;
* order  - by the route: ``cost`` cheapest first, ``quality`` best tier first, ``latency`` fastest tier
  first, ``privacy`` most private first; then priority.

Failover walks that ordered list and nothing else, so a request can never reach a destination that the
filter excluded. A refusal from a model is returned as a refusal; it is not retried somewhere else.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from .catalog import ADAPTERS, build_adapter, endpoint_of, origins_of, policy_for
from .egress import classify
from .sdk import Adapter
from .types import (
    EmbedResult,
    GenerateRequest,
    GenerateResult,
    Message,
    ProviderConfig,
    ProviderError,
    StreamEvent,
    Usage,
    estimate_tokens,
)

PRIVACY_RANK = {"local": 0, "private_cloud": 1, "public_cloud": 2}


class GatewayError(Exception):
    """No permitted provider could serve the request. ``attempts`` is the routing trail."""

    def __init__(self, code: str, message: str, attempts: list[dict[str, Any]] | None = None,
                 excluded: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.code, self.message, self.attempts, self.excluded = code, message, attempts or [], excluded or []


# --------------------------------------------------------------------------------------------- protection


@dataclass
class _Circuit:
    failures: int = 0
    opened_at: float = 0.0
    state: str = "closed"  # closed | open | half_open


class Breakers:
    """Per-provider circuit breakers (in-process). Open after ``threshold`` consecutive failures, allow one
    trial call after ``cooldown_s``."""

    def __init__(self, threshold: int = 3, cooldown_s: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self.threshold, self.cooldown_s, self.clock = threshold, cooldown_s, clock
        self._c: dict[str, _Circuit] = {}

    def allow(self, key: str) -> bool:
        c = self._c.get(key)
        if c is None or c.state == "closed":
            return True
        if c.state == "open" and self.clock() - c.opened_at >= self.cooldown_s:
            c.state = "half_open"
            return True
        return c.state == "half_open"

    def ok(self, key: str) -> None:
        self._c[key] = _Circuit()

    def failed(self, key: str) -> None:
        c = self._c.setdefault(key, _Circuit())
        c.failures += 1
        if c.state == "half_open" or c.failures >= self.threshold:
            c.state, c.opened_at = "open", self.clock()

    def state(self, key: str) -> str:
        c = self._c.get(key)
        return c.state if c else "closed"

    def reset(self, key: str | None = None) -> None:
        if key is None:
            self._c.clear()
        else:
            self._c.pop(key, None)


class RateLimits:
    """Sliding one-minute window per provider."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock, self._w = clock, {}

    def take(self, key: str, rpm: int | None) -> bool:
        if not rpm:
            return True
        now, w = self.clock(), self._w.setdefault(key, deque())
        while w and now - w[0] >= 60.0:
            w.popleft()
        if len(w) >= rpm:
            return False
        w.append(now)
        return True


class Budget(Protocol):
    async def reserve(self, provider: ProviderConfig, amount: float) -> Any: ...
    async def settle(self, token: Any, actual: float) -> None: ...
    async def release(self, token: Any) -> None: ...


BREAKERS = Breakers()
RATE_LIMITS = RateLimits()


@dataclass
class Selection:
    candidates: list[ProviderConfig]
    excluded: list[dict[str, Any]] = field(default_factory=list)


# --------------------------------------------------------------------------------------------- gateway


class Gateway:
    def __init__(self, providers: list[ProviderConfig], *, local_only: bool = False, external_mode: str = "live",
                 allow_hosts: set[str] | None = None, sandbox_origins: set[str] | None = None,
                 budget: Budget | None = None, on_usage: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
                 redact: Callable[[str], str] | None = None, breakers: Breakers | None = None,
                 rate_limits: RateLimits | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 transport2: Any = None, resolver: Callable[[str], list[str]] | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, retries: int = 1,
                 backoff_base_s: float = 0.4, backoff_cap_s: float = 4.0, local_origins: set[str] | None = None):
        self.providers = providers
        # operator allow-list of local model servers ("host:port"); None = not enforced by this caller
        self.local_origins = None if local_origins is None else {h.lower() for h in local_origins}
        self.local_only, self.external_mode = local_only, external_mode
        # "host:port" of the sandbox service; only honoured outside live mode
        self.allow_hosts = set(allow_hosts or ())
        self.sandbox_origins = {h.lower() for h in (sandbox_origins or ())} if external_mode != "live" else set()
        self.budget, self.on_usage, self.redact = budget, on_usage, redact
        self.breakers, self.rate_limits = breakers or BREAKERS, rate_limits or RATE_LIMITS
        self.transport, self.transport2, self.resolver = transport, transport2, resolver
        self.sleep, self.retries, self.backoff_base_s, self.backoff_cap_s = sleep, retries, backoff_base_s, backoff_cap_s

    # ---- selection -------------------------------------------------------------------------------
    def _key(self, p: ProviderConfig) -> str:
        return p.id or p.name

    def _host(self, p: ProviderConfig) -> str:
        url = endpoint_of(p)
        return (urlsplit(url).hostname or "").lower() if url else ""

    def _origin(self, p: ProviderConfig) -> str:
        url = endpoint_of(p)
        if not url:
            return ""
        u = urlsplit(url)
        port = u.port or (443 if u.scheme == "https" else 80)
        return f"{(u.hostname or '').lower()}:{port}"

    def is_sandbox(self, p: ProviderConfig) -> bool:
        """True only when every origin the adapter can contact is the sandbox."""
        origins = origins_of(p)
        return bool(self.sandbox_origins) and bool(origins) and all(o in self.sandbox_origins for o in origins)

    def local_permitted(self, p: ProviderConfig) -> bool:
        """A provider declared local must be on the operator's list of local model servers."""
        if not p.is_local or self.local_origins is None or p.kind == "builtin":
            return True
        allowed = self.local_origins | self.sandbox_origins
        return all(o in allowed for o in origins_of(p))

    def evidence_label(self, p: ProviderConfig) -> str:
        """How a call to this provider must be labelled: sandbox | local | live."""
        if self.is_sandbox(p):
            return "sandbox"
        return "local" if p.is_local else "live"

    def exclusion(self, p: ProviderConfig, *, need: str, route: str, sensitive: bool) -> str | None:
        cls = ADAPTERS.get(p.kind)
        if cls is None:
            return "unknown_kind"
        if not p.enabled:
            return "disabled"
        if not getattr(cls.capabilities, need, False):
            return f"no_{need}"
        if p.routes and route not in p.routes:
            return "route_not_served"
        if self.local_only and not p.is_local:
            return "local_only"
        if not self.local_permitted(p):
            return "local_host_not_allowed"
        if not p.is_local and not p.destination_approved:
            return "destination_not_approved"
        if sensitive and p.privacy == "public_cloud" and not p.sensitive_approved:
            return "sensitive_data_public_destination"
        if self.external_mode != "live" and p.kind != "builtin":
            if self.external_mode == "disabled" and not p.is_local:
                return "external_calls_disabled"
            if self.external_mode == "sandbox" and not p.is_local and not self.is_sandbox(p):
                return "paid_calls_disabled"
        if not self.breakers.allow(self._key(p)):
            return "circuit_open"
        return None

    def select(self, *, need: str = "generate", route: str = "quality", sensitive: bool = False,
               pinned: str | None = None, only: list[str] | None = None) -> Selection:
        sel = Selection(candidates=[])
        for p in self.providers:
            if only is not None and p.name not in only and (p.id or "") not in only:
                continue
            reason = self.exclusion(p, need=need, route=route, sensitive=sensitive or route == "privacy")
            if reason:
                sel.excluded.append({"provider": p.name, "reason": reason})
            else:
                sel.candidates.append(p)

        def price(p: ProviderConfig) -> float:
            return (p.price_in_per_mtok or 0.0) + (p.price_out_per_mtok or 0.0)

        order: dict[str, Callable[[ProviderConfig], tuple[Any, ...]]] = {
            "cost": lambda p: (price(p), p.priority),
            "quality": lambda p: (-p.quality_tier, p.priority),
            "latency": lambda p: (p.latency_tier, p.priority),
            "privacy": lambda p: (PRIVACY_RANK.get(p.privacy, 9), p.priority),
        }
        sel.candidates.sort(key=order.get(route, order["quality"]))
        if pinned:
            sel.candidates.sort(key=lambda p: 0 if pinned in (p.name, p.id) else 1)
        return sel

    def adapter(self, p: ProviderConfig) -> Adapter:
        allowed_local = None if self.local_origins is None else self.local_origins | self.sandbox_origins
        policy = policy_for(p, local_only=self.local_only, allow_hosts=self.allow_hosts, resolver=self.resolver,
                            local_origins=allowed_local)
        if self.is_sandbox(p) and not p.is_local:
            # the sandbox stands in for a cloud provider on a loopback address (the policy is already
            # bound to the provider's own origins, so the sandbox is the only place it can reach)
            policy.allow_private, policy.allow_hosts = True, policy.allow_hosts | {self._host(p)}
        return build_adapter(p, policy, inner=self.transport, inner2=self.transport2)

    def network_class(self, p: ProviderConfig) -> str:
        """Where the configured endpoint really resolves: local | public | mixed | unresolvable | in_process."""
        host = self._host(p)
        if not host:
            return "in_process"
        return classify(host, policy_for(p, local_only=False, resolver=self.resolver))[0]

    # ---- helpers ---------------------------------------------------------------------------------
    def _prepared(self, p: ProviderConfig, req: GenerateRequest) -> GenerateRequest:
        """Redact outbound text for destinations that are not local."""
        if self.redact is None or p.is_local:
            return req
        r = self.redact
        return GenerateRequest(
            messages=[Message(role=m.role, content=r(m.content), tool_calls=m.tool_calls, tool_call_id=m.tool_call_id,
                              name=m.name) for m in req.messages],
            system=r(req.system) if req.system else req.system, max_tokens=req.max_tokens, temperature=req.temperature,
            json_schema=req.json_schema, schema_name=req.schema_name, tools=req.tools, tool_choice=req.tool_choice,
            stop=req.stop, model=req.model, effort=req.effort)

    async def _reserve(self, p: ProviderConfig, req: GenerateRequest) -> Any:
        if self.budget is None:
            return None
        estimate, _ = p.price(estimate_tokens("x" * req.prompt_chars()), req.max_tokens)
        return await self.budget.reserve(p, estimate)

    async def _usage(self, p: ProviderConfig, *, operation: str, status: str, usage: Usage, cost: float, latency_ms: int,
                     model: str, meta: dict[str, Any]) -> None:
        if self.on_usage is not None:
            await self.on_usage({"provider_id": p.id, "provider_name": p.name, "model": model or p.model or "",
                                 "operation": operation, "status": status, "tokens_in": usage.input_tokens,
                                 "tokens_out": usage.output_tokens, "cost": cost, "cost_estimated": True,
                                 "currency": p.currency, "latency_ms": latency_ms, **meta})

    def _backoff(self, attempt: int, err: ProviderError) -> float:
        delay = min(self.backoff_cap_s, self.backoff_base_s * (2 ** attempt))
        if err.retry_after_s is not None:
            delay = min(self.backoff_cap_s, max(delay, err.retry_after_s))
        return delay * (0.5 + random.random() / 2)  # noqa: S311 - jitter, not security

    @staticmethod
    def _trail(p: ProviderConfig, outcome: str, **extra: Any) -> dict[str, Any]:
        return {"provider": p.name, "privacy": p.privacy, "outcome": outcome, **extra}

    # ---- generate --------------------------------------------------------------------------------
    async def generate(self, req: GenerateRequest, *, route: str = "quality", sensitive: bool = False,
                       pinned: str | None = None, only: list[str] | None = None, retries: int | None = None,
                       deadline_s: float | None = None, meta: dict[str, Any] | None = None) -> GenerateResult:
        meta = meta or {}
        sel = self.select(need="structured_output" if req.json_schema is not None else "generate", route=route,
                          sensitive=sensitive, pinned=pinned, only=only)
        if not sel.candidates:
            code = "local_only" if any(e["reason"] == "local_only" for e in sel.excluded) and self.local_only else "no_provider"
            raise GatewayError(code, "no permitted provider can serve this request", excluded=sel.excluded)
        started, trail = time.monotonic(), []
        max_tries = 1 + (self.retries if retries is None else retries)
        for p in sel.candidates:
            key = self._key(p)
            if not self.rate_limits.take(key, p.rate_limit_rpm):
                trail.append(self._trail(p, "rate_limited_locally"))
                continue
            try:
                token = await self._reserve(p, req)
            except ProviderError as e:
                trail.append(self._trail(p, e.kind, detail=e.detail))
                continue
            adapter = self.adapter(p)
            try:
                for attempt in range(max_tries):
                    remaining = None if deadline_s is None else deadline_s - (time.monotonic() - started)
                    if remaining is not None and remaining <= 0:
                        # the caller's time is up: stop here, do not start on another provider
                        trail.append(self._trail(p, "timeout", detail="the request deadline passed"))
                        raise GatewayError("deadline", "the request deadline passed", attempts=trail, excluded=sel.excluded)
                    t0 = time.perf_counter()
                    try:
                        timeout = p.timeout_s if remaining is None else min(p.timeout_s, remaining)
                        res = await asyncio.wait_for(adapter.generate(self._prepared(p, req)), timeout)
                    except TimeoutError:
                        err = ProviderError("timeout", f"no answer within {p.timeout_s:g}s", provider=p.name)
                    except ProviderError as e:
                        err = e
                    else:
                        self.breakers.ok(key)
                        if token is not None and self.budget is not None:
                            await self.budget.settle(token, res.cost)
                            token = None
                        trail.append(self._trail(p, "ok", attempts=attempt + 1))
                        res.attempts = trail
                        await self._usage(p, operation="generate", status="refusal" if res.finish_reason == "refusal" else "ok",
                                          usage=res.usage, cost=res.cost, latency_ms=res.latency_ms, model=res.model, meta=meta)
                        return res
                    await self._usage(p, operation="generate", status=err.kind, usage=Usage(), cost=0.0,
                                      latency_ms=int((time.perf_counter() - t0) * 1000), model=p.model or "", meta=meta)
                    if err.retryable and attempt + 1 < max_tries:
                        await self.sleep(self._backoff(attempt, err))
                        continue
                    if err.kind not in ("bad_request", "bad_output", "unsupported", "blocked"):
                        self.breakers.failed(key)
                    trail.append(self._trail(p, err.kind, status=err.status, attempts=attempt + 1, detail=err.detail[:200]))
                    break
            finally:
                if token is not None and self.budget is not None:
                    await self.budget.release(token)  # also runs when the caller cancels the request
                await _close(adapter)
        code = "local_only" if self.local_only and any(t["outcome"] == "blocked" for t in trail) else "all_failed"
        raise GatewayError(code, "every permitted provider failed", attempts=trail, excluded=sel.excluded)

    # ---- stream ----------------------------------------------------------------------------------
    async def stream(self, req: GenerateRequest, *, route: str = "latency", sensitive: bool = False,
                     pinned: str | None = None, only: list[str] | None = None,
                     meta: dict[str, Any] | None = None) -> AsyncIterator[StreamEvent]:
        """Stream from the first permitted provider that produces output. Failover happens only before
        any text was emitted; a failure after that ends the stream with an ``error`` event so the caller
        never stitches two models' output together silently."""
        meta = meta or {}
        sel = self.select(need="stream", route=route, sensitive=sensitive, pinned=pinned, only=only)
        if not sel.candidates:
            code = "local_only" if self.local_only and any(e["reason"] == "local_only" for e in sel.excluded) else "no_provider"
            raise GatewayError(code, "no permitted provider can serve this request", excluded=sel.excluded)
        trail: list[dict[str, Any]] = []
        for p in sel.candidates:
            key = self._key(p)
            if not self.rate_limits.take(key, p.rate_limit_rpm):
                trail.append(self._trail(p, "rate_limited_locally"))
                continue
            try:
                token = await self._reserve(p, req)
            except ProviderError as e:
                trail.append(self._trail(p, e.kind))
                continue
            adapter, emitted, usage, t0 = self.adapter(p), False, Usage(), time.perf_counter()
            try:
                try:
                    agen = adapter.stream(self._prepared(p, req))
                    async for ev in agen:
                        if ev.type == "text":
                            emitted = True
                        if ev.type == "usage" and ev.usage is not None:
                            usage = ev.usage
                        yield ev
                except ProviderError as e:
                    await self._usage(p, operation="stream", status=e.kind, usage=usage, cost=0.0,
                                      latency_ms=int((time.perf_counter() - t0) * 1000), model=p.model or "", meta=meta)
                    if e.kind not in ("bad_request", "bad_output", "unsupported", "blocked"):
                        self.breakers.failed(key)
                    trail.append(self._trail(p, e.kind, detail=e.detail[:200]))
                    if emitted:
                        yield StreamEvent(type="error", text=e.kind, provider=p.name)
                        return
                    continue
                self.breakers.ok(key)
                cost, _ = p.price(usage.input_tokens, usage.output_tokens)
                if token is not None and self.budget is not None:
                    await self.budget.settle(token, cost)
                    token = None
                await self._usage(p, operation="stream", status="ok", usage=usage, cost=cost,
                                  latency_ms=int((time.perf_counter() - t0) * 1000), model=p.model or "", meta=meta)
                return
            finally:
                if token is not None and self.budget is not None:
                    await self.budget.release(token)
                await _close(adapter)
        raise GatewayError("all_failed", "every permitted provider failed", attempts=trail, excluded=sel.excluded)

    # ---- embeddings ------------------------------------------------------------------------------
    async def embed(self, texts: list[str], *, route: str = "privacy", sensitive: bool = True, pinned: str | None = None,
                    dimensions: int | None = None, meta: dict[str, Any] | None = None) -> EmbedResult:
        sel = self.select(need="embeddings", route=route, sensitive=sensitive, pinned=pinned)
        if not sel.candidates:
            raise GatewayError("no_provider", "no permitted provider offers embeddings", excluded=sel.excluded)
        trail = []
        for p in sel.candidates:
            adapter, t0 = self.adapter(p), time.perf_counter()
            try:
                send = texts if (self.redact is None or p.is_local) else [self.redact(t) for t in texts]
                res = await asyncio.wait_for(adapter.embed(send, dimensions=dimensions), p.timeout_s)
            except (ProviderError, TimeoutError) as e:
                kind = e.kind if isinstance(e, ProviderError) else "timeout"
                self.breakers.failed(self._key(p))
                trail.append(self._trail(p, kind))
                continue
            finally:
                await _close(adapter)
            self.breakers.ok(self._key(p))
            cost, _ = p.price(res.usage.input_tokens, 0)
            await self._usage(p, operation="embed", status="ok", usage=res.usage, cost=cost,
                              latency_ms=int((time.perf_counter() - t0) * 1000), model=res.model, meta=meta or {})
            return res
        raise GatewayError("all_failed", "every permitted embeddings provider failed", attempts=trail, excluded=sel.excluded)

    # ---- comparison ------------------------------------------------------------------------------
    async def compare(self, req: GenerateRequest, providers: list[str], *, route: str = "quality",
                      sensitive: bool = False, meta: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Run the same request on several providers side by side. Only permitted ones are called."""
        sel = self.select(need="generate", route=route, sensitive=sensitive, only=providers)
        out: list[dict[str, Any]] = [{"provider": e["provider"], "status": "excluded", "reason": e["reason"]}
                                     for e in sel.excluded]

        async def one(p: ProviderConfig) -> dict[str, Any]:
            try:
                r = await Gateway([p], local_only=self.local_only, external_mode=self.external_mode,
                                  allow_hosts=self.allow_hosts, sandbox_origins=self.sandbox_origins, budget=self.budget,
                                  local_origins=self.local_origins,
                                  on_usage=self.on_usage, redact=self.redact, breakers=self.breakers,
                                  rate_limits=self.rate_limits, transport=self.transport, transport2=self.transport2,
                                  resolver=self.resolver, sleep=self.sleep, retries=0).generate(
                                      req, route=route, sensitive=sensitive, meta=meta)
            except GatewayError as e:
                last = e.attempts[-1] if e.attempts else {}
                return {"provider": p.name, "status": "failed", "reason": last.get("outcome", e.code)}
            return {"provider": p.name, "status": "ok", "model": r.model, "text": r.text, "finish_reason": r.finish_reason,
                    "latency_ms": r.latency_ms, "tokens_in": r.usage.input_tokens, "tokens_out": r.usage.output_tokens,
                    "usage_estimated": r.usage.estimated, "cost": r.cost, "cost_estimated": r.cost_estimated,
                    "currency": p.currency}

        out += await asyncio.gather(*(one(p) for p in sel.candidates))
        return out

    # ---- health ----------------------------------------------------------------------------------
    async def test_connection(self, p: ProviderConfig) -> dict[str, Any]:
        """A real round trip through the egress boundary. Returns a result, never raises."""
        cls = ADAPTERS.get(p.kind)
        base: dict[str, Any] = {"provider": p.name, "kind": p.kind, "network_class": self.network_class(p),
                                "capabilities": cls.capabilities.as_dict() if cls else {}}
        reason = self.exclusion(ProviderConfig(**{**p.__dict__, "enabled": True, "routes": []}), need="generate"
                                if cls and cls.capabilities.generate else "embeddings", route="quality", sensitive=False)
        if reason in ("local_only", "destination_not_approved", "external_calls_disabled", "paid_calls_disabled", "unknown_kind",
                      "local_host_not_allowed"):
            return {**base, "ok": False, "status": "not_attempted", "reason": reason}
        if p.is_local and base["network_class"] not in ("local", "in_process"):
            return {**base, "ok": False, "status": "not_attempted", "reason": "declared_local_but_not_local"}
        adapter = self.adapter(p)
        try:
            res = await asyncio.wait_for(adapter.health(), min(p.timeout_s, 30.0))
            return {**base, **res, "status": "ok"}
        except TimeoutError:
            return {**base, "ok": False, "status": "failed", "reason": "timeout"}
        except ProviderError as e:
            return {**base, "ok": False, "status": "failed", "reason": e.kind, "http_status": e.status, "detail": e.detail[:200]}
        finally:
            await _close(adapter)


async def _close(adapter: Adapter) -> None:
    try:
        closer = getattr(adapter, "aclose", None)
        if closer is not None:
            await closer()
        await adapter.client.aclose()
    except Exception:  # noqa: BLE001, S110 - closing a client must never mask the real outcome
        pass
