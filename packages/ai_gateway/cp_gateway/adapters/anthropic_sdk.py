"""Anthropic (Claude) through the official ``anthropic`` SDK.

The SDK is built on ``httpx2``; it is handed a client whose transport runs the same egress policy as
every other adapter (see :class:`Httpx2Guard`), so local-only mode and SSRF protection hold here too.

Request shape follows the current Messages API:

* sampling parameters are not sent (they are rejected on the current API version);
* thinking is left at the model's adaptive default and depth is set through ``output_config.effort``;
* structured output uses ``output_config.format``; forced tool choice is not used (it is rejected on
  current models) - "required" is expressed in the system prompt with ``strict`` tools;
* a ``refusal`` stop reason is reported as such, never as an answer. Server-side refusal fallback
  (``fallbacks="default"``) is enabled unless ``extra.refusal_fallback`` is false; the fallback model
  runs at the same provider, so the data destination does not change.

Not exercised against the live API in this repository: evidence label ``mock``.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import httpx
import httpx2

from ..egress import EgressBlocked, EgressPolicy, check_destination, pin_request
from ..sdk import Adapter
from ..types import (
    Capabilities,
    GenerateRequest,
    GenerateResult,
    ModelInfo,
    ProviderConfig,
    ProviderError,
    StreamEvent,
    ToolCall,
    Usage,
)

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# models on which the server-side refusal fallback applies
FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")
STOP = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls",
        "refusal": "refusal", "pause_turn": "stop", "model_context_window_exceeded": "length"}
ROUTE_EFFORT = {"cost": "low", "latency": "low", "quality": "high", "privacy": "medium"}


class _LazySdk:
    """The ``anthropic`` package, imported on first use.

    Importing the SDK takes several seconds (far longer on a busy disk). Every process that loads the provider
    catalogue would pay for it, including the ones that never call Claude, so it is loaded when first needed."""

    _module: Any = None

    def __getattr__(self, name: str) -> Any:
        if _LazySdk._module is None:
            import anthropic as real

            _LazySdk._module = real
        return getattr(_LazySdk._module, name)


anthropic = _LazySdk()


class Httpx2Guard(httpx2.AsyncBaseTransport):
    """The egress policy as an httpx2 transport: every request is checked before a socket is opened,
    and the connection goes to the address that was checked (see ``egress.pin_request``)."""

    def __init__(self, policy: EgressPolicy, inner: httpx2.AsyncBaseTransport | None = None, *, pin: bool | None = None):
        self.policy, self.pin = policy, (inner is None) if pin is None else pin
        self.inner, self.requests_sent = inner or httpx2.AsyncHTTPTransport(retries=0), 0

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        _, address = check_destination(str(request.url), self.policy)
        if self.pin:
            request = pin_request(request, address)
        self.requests_sent += 1
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class AnthropicAdapter(Adapter):
    kind: ClassVar[str] = "anthropic"
    capabilities: ClassVar[Capabilities] = Capabilities(structured_output=True, embeddings=False, tool_calls=True,
                                                        model_discovery=True,
                                                        notes=("no embeddings endpoint", "sampling parameters are not sent"))
    default_endpoint: ClassVar[str | None] = "https://api.anthropic.com"
    docs: ClassVar[str] = "https://platform.claude.com/docs/en/api/messages/create"

    def __init__(self, cfg: ProviderConfig, client: httpx.AsyncClient, *, policy: EgressPolicy | None = None,
                 inner: httpx2.AsyncBaseTransport | None = None):
        super().__init__(cfg, client)
        self.guard = Httpx2Guard(policy or EgressPolicy(purpose="llm"), inner)
        kwargs: dict[str, Any] = {
            "base_url": cfg.endpoint or self.default_endpoint, "timeout": cfg.timeout_s,
            "max_retries": 0,  # the gateway owns retries, backoff and failover
            "http_client": anthropic.DefaultAsyncHttpxClient(transport=self.guard, trust_env=False),
            "default_headers": {str(k): str(v) for k, v in (cfg.extra.get("headers") or {}).items()} or None,
        }
        if cfg.auth_type == "api_key":
            kwargs["api_key"] = cfg.credential or ""
        else:
            kwargs["auth_token"] = cfg.credential or ""
        self.sdk = anthropic.AsyncAnthropic(**kwargs)

    # ---- request ---------------------------------------------------------------------------------
    def model(self, req: GenerateRequest | None = None) -> str:
        return (req.model if req else None) or self.cfg.model or DEFAULT_MODEL

    def _params(self, req: GenerateRequest) -> dict[str, Any]:
        system = req.system or ""
        if req.tools and req.tool_choice == "required":
            system = (system + "\n\nYou must answer by calling one of the provided tools.").strip()
        messages: list[dict[str, Any]] = []
        for m in req.messages:
            if m.role == "system":
                system = (system + "\n\n" + m.content).strip()
            elif m.role == "tool":
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": m.tool_call_id or "", "content": m.content}]})
            elif m.role == "assistant" and m.tool_calls:
                blocks: list[dict[str, Any]] = [{"type": "text", "text": m.content}] if m.content else []
                blocks += [{"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments} for tc in m.tool_calls]
                messages.append({"role": "assistant", "content": blocks})
            else:
                messages.append({"role": m.role, "content": m.content})
        headroom = int(self.cfg.extra.get("thinking_headroom", 4096))  # thinking shares the max_tokens budget
        params: dict[str, Any] = {"model": self.model(req), "max_tokens": req.max_tokens + headroom, "messages": messages}
        if system:
            params["system"] = system
        if req.stop:
            params["stop_sequences"] = req.stop
        output_config: dict[str, Any] = {"effort": req.effort or str(self.cfg.extra.get("effort") or "medium")}
        if req.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": req.json_schema}
        params["output_config"] = output_config
        if req.tools and req.tool_choice != "none":
            params["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                               for t in req.tools]
            params["tool_choice"] = {"type": "auto"}
        return params

    def _use_fallback(self, model: str) -> bool:
        return bool(self.cfg.extra.get("refusal_fallback", True)) and model in FALLBACK_MODELS

    def _error(self, e: Exception) -> ProviderError:
        name = self.cfg.name
        cause = e.__cause__
        if isinstance(e, EgressBlocked) or isinstance(cause, EgressBlocked):
            blocked = e if isinstance(e, EgressBlocked) else cause
            return ProviderError("blocked", getattr(blocked, "reason", "egress blocked"), provider=name)
        if isinstance(e, anthropic.APITimeoutError):
            return ProviderError("timeout", "request timed out", provider=name)
        if isinstance(e, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
            return ProviderError("auth", "credentials were rejected", provider=name, status=e.status_code)
        if isinstance(e, anthropic.NotFoundError):
            return ProviderError("not_found", "model or endpoint not found", provider=name, status=404)
        if isinstance(e, anthropic.RateLimitError):
            retry = None
            try:
                retry = float(e.response.headers.get("retry-after") or "") if e.response is not None else None
            except ValueError:
                pass
            return ProviderError("rate_limit", "rate limited", provider=name, status=429, retry_after_s=retry)
        if isinstance(e, anthropic.APIStatusError):
            kind = "unavailable" if e.status_code >= 500 else "bad_request"
            return ProviderError(kind, str(getattr(e, "message", ""))[:300], provider=name, status=e.status_code)
        if isinstance(e, anthropic.APIConnectionError):
            return ProviderError("unavailable", "could not reach the API", provider=name)
        return self.wrap(e)

    def _result(self, req: GenerateRequest, msg: Any, t0: float) -> GenerateResult:
        text = "".join(b.text for b in msg.content if b.type == "text")
        calls = [ToolCall(id=b.id, name=b.name, arguments=dict(b.input or {})) for b in msg.content if b.type == "tool_use"]
        u = msg.usage
        usage = Usage(input_tokens=int((u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0)
                                       + (getattr(u, "cache_read_input_tokens", 0) or 0)),
                      output_tokens=int(u.output_tokens or 0))
        raw = msg.stop_reason or ""
        res = GenerateResult(text=text, tool_calls=calls, raw_finish=raw, finish_reason=STOP.get(raw, "stop"),  # type: ignore[arg-type]
                             usage=usage, model=msg.model or "")
        if raw == "schema_enforcement_failed":
            raise ProviderError("bad_output", "the model could not produce output matching the schema",
                                provider=self.cfg.name)
        return self.finish(req, res, t0)

    # ---- calls -----------------------------------------------------------------------------------
    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        params = self._params(req)
        try:
            if self._use_fallback(params["model"]):
                msg = await self.sdk.beta.messages.create(**params, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                msg = await self.sdk.messages.create(**params)
        except Exception as e:  # noqa: BLE001 - normalised
            raise self._error(e) from e
        return self._result(req, msg, t0)

    async def stream(self, req: GenerateRequest) -> AsyncIterator[StreamEvent]:
        name = self.cfg.name
        params = self._params(req)
        t0 = time.perf_counter()
        try:
            if self._use_fallback(params["model"]):
                manager = self.sdk.beta.messages.stream(**params, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                manager = self.sdk.messages.stream(**params)
            async with manager as stream:
                async for text in stream.text_stream:
                    if text:
                        yield StreamEvent(type="text", text=text, provider=name)
                final = await stream.get_final_message()
        except Exception as e:  # noqa: BLE001
            raise self._error(e) from e
        res = self._result(GenerateRequest(messages=req.messages, system=req.system, tools=req.tools), final, t0)
        for tc in res.tool_calls:
            yield StreamEvent(type="tool_call", tool_call=tc, provider=name)
        yield StreamEvent(type="usage", usage=res.usage, provider=name)
        yield StreamEvent(type="end", finish_reason=res.finish_reason, provider=name)

    async def list_models(self) -> list[ModelInfo]:
        out: list[ModelInfo] = []
        try:
            async for m in self.sdk.models.list():
                out.append(ModelInfo(id=m.id, name=m.display_name or m.id,
                                     context_window=getattr(m, "max_input_tokens", None),
                                     max_output=getattr(m, "max_tokens", None)))
        except Exception as e:  # noqa: BLE001
            raise self._error(e) from e
        return out

    async def aclose(self) -> None:
        await self.sdk.close()
