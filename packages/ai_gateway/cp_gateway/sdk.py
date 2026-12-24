"""Adapter SDK.

A provider adapter is a small class: subclass :class:`Adapter`, declare ``kind`` and ``capabilities``,
and implement ``generate`` (plus ``stream``, ``embed``, ``list_models`` where the provider has them).
The base class supplies the HTTP helpers, error normalisation and stream parsers, so an adapter only
maps between the neutral types in :mod:`cp_gateway.types` and one wire format.

Rules every adapter follows:

* all traffic goes through the ``httpx.AsyncClient`` it is given - that client is built by
  :func:`cp_gateway.egress.guarded_client`, so the egress policy applies to every request;
* credentials come from ``cfg.credential`` at call time and are sent only in headers;
* failures are raised as :class:`ProviderError` with a normalised ``kind``;
* nothing is logged by the adapter.

``cp_gateway.adapters.example`` is a complete worked example and ``cp_gateway.contract`` is the
suite every adapter (including third-party ones) must pass.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import httpx

from .egress import EgressBlocked
from .types import (
    Capabilities,
    EmbedResult,
    GenerateRequest,
    GenerateResult,
    ModelInfo,
    ProviderConfig,
    ProviderError,
    StreamEvent,
    Usage,
    estimate_tokens,
    parse_json_text,
    schema_problems,
)


class Adapter:
    kind: ClassVar[str] = ""
    capabilities: ClassVar[Capabilities] = Capabilities()
    default_endpoint: ClassVar[str | None] = None
    docs: ClassVar[str] = ""

    def __init__(self, cfg: ProviderConfig, client: httpx.AsyncClient):
        self.cfg, self.client = cfg, client

    # ------------------------------------------------------------------ to implement
    async def generate(self, req: GenerateRequest) -> GenerateResult:
        raise ProviderError("unsupported", "generate is not implemented", provider=self.cfg.name)

    async def stream(self, req: GenerateRequest) -> AsyncIterator[StreamEvent]:
        """Default: one non-streaming call delivered as a single chunk."""
        res = await self.generate(req)
        if res.text:
            yield StreamEvent(type="text", text=res.text, provider=self.cfg.name)
        for tc in res.tool_calls:
            yield StreamEvent(type="tool_call", tool_call=tc, provider=self.cfg.name)
        yield StreamEvent(type="usage", usage=res.usage, provider=self.cfg.name)
        yield StreamEvent(type="end", finish_reason=res.finish_reason, provider=self.cfg.name)

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        raise ProviderError("unsupported", "this provider has no embeddings endpoint", provider=self.cfg.name)

    async def list_models(self) -> list[ModelInfo]:
        raise ProviderError("unsupported", "this provider has no model discovery", provider=self.cfg.name)

    async def health(self) -> dict[str, Any]:
        """Cheapest real round trip the provider offers: model discovery, else a one-token generation."""
        t0 = time.perf_counter()
        if self.capabilities.model_discovery:
            try:
                models = await self.list_models()
            except ProviderError as e:
                if e.kind != "unsupported":  # e.g. discovery needs a different credential type: fall through
                    raise
            else:
                return {"ok": True, "via": "model_discovery", "models": len(models),
                        "latency_ms": int((time.perf_counter() - t0) * 1000)}
        from .types import Message

        res = await self.generate(GenerateRequest(messages=[Message(role="user", content="ping")], max_tokens=8))
        return {"ok": True, "via": "generate", "model": res.model, "latency_ms": int((time.perf_counter() - t0) * 1000)}

    # ------------------------------------------------------------------ helpers
    @property
    def base(self) -> str:
        url = (self.cfg.endpoint or self.default_endpoint or "").rstrip("/")
        if not url:
            raise ProviderError("bad_request", "no endpoint configured", provider=self.cfg.name)
        return url

    def model(self, req: GenerateRequest | None = None) -> str:
        m = (req.model if req else None) or self.cfg.deployment or self.cfg.model
        if not m:
            raise ProviderError("bad_request", "no model configured", provider=self.cfg.name)
        return m

    def auth_headers(self) -> dict[str, str]:
        cred, kind = self.cfg.credential, self.cfg.auth_type
        if kind == "none" or not cred:
            return {}
        if kind == "api_key":
            return {str(self.cfg.extra.get("api_key_header", "api-key")): cred}
        return {"Authorization": f"Bearer {cred}"}

    def headers(self) -> dict[str, str]:
        extra = {str(k): str(v) for k, v in (self.cfg.extra.get("headers") or {}).items()}
        return {"content-type": "application/json", **extra, **self.auth_headers()}

    def fail(self, resp: httpx.Response) -> ProviderError:
        status = resp.status_code
        try:
            body = resp.json()
            err = body.get("error") if isinstance(body, dict) else None
            msg = (err.get("message") if isinstance(err, dict) else err) or (body.get("message") if isinstance(body, dict) else "")
        except (ValueError, json.JSONDecodeError):
            msg = ""
        detail = str(msg or "")[:300]
        retry_after = None
        try:
            retry_after = float(resp.headers.get("retry-after", "")) if resp.headers.get("retry-after") else None
        except ValueError:
            pass
        if status in (401, 403):
            kind = "auth"
        elif status == 404:
            kind = "not_found"
        elif status in (408, 504):
            kind = "timeout"
        elif status == 429:
            kind = "rate_limit"
        elif status >= 500:
            kind = "unavailable"
        else:
            kind = "bad_request"
        return ProviderError(kind, detail, provider=self.cfg.name, status=status, retry_after_s=retry_after)

    def wrap(self, e: Exception) -> ProviderError:
        if isinstance(e, ProviderError):
            return e
        if isinstance(e, EgressBlocked):
            return ProviderError("blocked", e.reason, provider=self.cfg.name)
        if isinstance(e, httpx.TimeoutException):
            return ProviderError("timeout", type(e).__name__, provider=self.cfg.name)
        if isinstance(e, httpx.HTTPError):
            return ProviderError("unavailable", type(e).__name__, provider=self.cfg.name)
        if isinstance(e, (ValueError, KeyError, TypeError, IndexError)):
            return ProviderError("bad_output", f"unexpected response shape ({type(e).__name__})", provider=self.cfg.name)
        return ProviderError("unavailable", type(e).__name__, provider=self.cfg.name)

    async def post_json(self, url: str, body: dict[str, Any], *, headers: dict[str, str] | None = None) -> dict[str, Any]:
        try:
            r = await self.client.post(url, json=body, headers=headers or self.headers(), timeout=self.cfg.timeout_s)
        except Exception as e:  # noqa: BLE001 - normalised below
            raise self.wrap(e) from e
        if r.status_code >= 400:
            raise self.fail(r)
        try:
            return r.json()
        except ValueError as e:
            raise ProviderError("bad_output", "response was not JSON", provider=self.cfg.name) from e

    async def get_json(self, url: str, *, headers: dict[str, str] | None = None,
                       params: dict[str, Any] | None = None) -> Any:
        try:
            r = await self.client.get(url, headers=headers or self.headers(), params=params, timeout=self.cfg.timeout_s)
        except Exception as e:  # noqa: BLE001
            raise self.wrap(e) from e
        if r.status_code >= 400:
            raise self.fail(r)
        try:
            return r.json()
        except ValueError as e:
            raise ProviderError("bad_output", "response was not JSON", provider=self.cfg.name) from e

    async def stream_lines(self, url: str, body: dict[str, Any], *, headers: dict[str, str] | None = None
                           ) -> AsyncIterator[str]:
        try:
            async with self.client.stream("POST", url, json=body, headers=headers or self.headers(),
                                          timeout=self.cfg.timeout_s) as r:
                if r.status_code >= 400:
                    await r.aread()
                    raise self.fail(r)
                async for line in r.aiter_lines():
                    yield line
        except ProviderError:
            raise
        except Exception as e:  # noqa: BLE001
            raise self.wrap(e) from e

    async def sse(self, url: str, body: dict[str, Any], *, headers: dict[str, str] | None = None
                  ) -> AsyncIterator[tuple[str, str]]:
        """Yield (event name, data) pairs from a server-sent-event response."""
        event, data = "", []
        async for line in self.stream_lines(url, body, headers=headers):
            if line == "":
                if data:
                    yield event, "\n".join(data)
                event, data = "", []
            elif line.startswith(":"):
                continue  # comment / keep-alive
            elif line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
        if data:
            yield event, "\n".join(data)

    # ------------------------------------------------------------------ result helpers
    def finish(self, req: GenerateRequest, res: GenerateResult, t0: float) -> GenerateResult:
        """Fill in the fields every adapter reports the same way (usage fallback, cost, structured data)."""
        res.provider = self.cfg.name
        res.model = res.model or self.model(req)
        res.latency_ms = int((time.perf_counter() - t0) * 1000)
        if not (res.usage.input_tokens or res.usage.output_tokens):
            res.usage = Usage(input_tokens=estimate_tokens("x" * req.prompt_chars()),
                              output_tokens=estimate_tokens(res.text), estimated=True)
        res.cost, res.cost_estimated = self.cfg.price(res.usage.input_tokens, res.usage.output_tokens)
        if req.json_schema is not None and res.finish_reason not in ("refusal", "content_filter") and not res.tool_calls:
            try:
                res.structured = parse_json_text(res.text)
            except ValueError as e:
                raise ProviderError("bad_output", "structured output was not valid JSON", provider=self.cfg.name) from e
            problems = schema_problems(req.json_schema, res.structured)
            if problems:
                raise ProviderError("bad_output", "structured output does not match the schema: " + "; ".join(problems[:3]),
                                    provider=self.cfg.name)
        return res

    @staticmethod
    def schema_instruction(req: GenerateRequest) -> str:
        return ("Reply with a single JSON value that matches this JSON schema and nothing else:\n"
                + json.dumps(req.json_schema, separators=(",", ":")))
