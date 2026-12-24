"""OpenAI chat-completions wire format and the providers that speak a dialect of it.

Wire details were checked against vendor documentation on 2026-12-24 (docs/research/llm-provider-wire-formats.md).
Nothing here has been exercised against a live endpoint: evidence label ``mock`` until an authorised run.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, ClassVar

from ..sdk import Adapter
from ..types import (
    Capabilities,
    EmbedResult,
    GenerateRequest,
    GenerateResult,
    ModelInfo,
    ProviderError,
    StreamEvent,
    ToolCall,
    Usage,
)

FINISH = {"stop": "stop", "length": "length", "tool_calls": "tool_calls", "function_call": "tool_calls",
          "content_filter": "content_filter"}


@dataclass(frozen=True)
class Dialect:
    max_tokens_field: str = "max_completion_tokens"
    json_schema: bool = True          # response_format {"type": "json_schema"}
    json_object: bool = True          # response_format {"type": "json_object"} as the fallback
    structured_outputs_field: bool = False  # vLLM: structured_outputs.json instead of response_format
    tool_choice: bool = True
    stream_usage: bool = True         # stream_options.include_usage
    embeddings: bool = True
    send_temperature: bool = True
    chat_path: str = "/chat/completions"
    models_path: str = "/models"
    embeddings_path: str = "/embeddings"


class OpenAICompatAdapter(Adapter):
    kind: ClassVar[str] = "openai_compatible"
    dialect: ClassVar[Dialect] = Dialect()
    capabilities: ClassVar[Capabilities] = Capabilities(structured_output=True, embeddings=True, tool_calls=True,
                                                        model_discovery=True)
    docs: ClassVar[str] = "https://developers.openai.com/api/reference/resources/chat"

    # ---- request ---------------------------------------------------------------------------------
    def chat_url(self, req: GenerateRequest | None = None) -> str:
        return self.base + self.dialect.chat_path

    def _messages(self, req: GenerateRequest) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        system = req.system or ""
        if req.json_schema is not None and not self._native_schema():
            system = (system + "\n\n" + self.schema_instruction(req)).strip()
        if system:
            out.append({"role": "system", "content": system})
        for m in req.messages:
            if m.role == "tool":
                out.append({"role": "tool", "tool_call_id": m.tool_call_id or "", "content": m.content})
            elif m.role == "assistant" and m.tool_calls:
                out.append({"role": "assistant", "content": m.content or None, "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}} for tc in m.tool_calls]})
            else:
                out.append({"role": m.role, "content": m.content})
        return out

    def _native_schema(self) -> bool:
        return self.dialect.json_schema or self.dialect.structured_outputs_field

    def body(self, req: GenerateRequest, *, stream: bool = False) -> dict[str, Any]:
        d = self.dialect
        body: dict[str, Any] = {"model": self.model(req), "messages": self._messages(req),
                                d.max_tokens_field: req.max_tokens}
        temp = req.temperature if req.temperature is not None else self.cfg.temperature
        if d.send_temperature and temp is not None:
            body["temperature"] = temp
        if req.stop:
            body["stop"] = req.stop
        if req.json_schema is not None:
            if d.structured_outputs_field:
                body["structured_outputs"] = {"json": req.json_schema}
            elif d.json_schema:
                body["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": req.schema_name[:64], "schema": req.json_schema, "strict": True}}
            elif d.json_object:
                body["response_format"] = {"type": "json_object"}
        if req.tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                              "parameters": t.parameters}} for t in req.tools]
            if d.tool_choice and req.tool_choice != "auto":
                body["tool_choice"] = req.tool_choice
        if stream:
            body["stream"] = True
            if d.stream_usage:
                body["stream_options"] = {"include_usage": True}
        return body

    # ---- calls -----------------------------------------------------------------------------------
    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        data = await self.post_json(self.chat_url(req), self.body(req))
        try:
            choice = data["choices"][0]
            msg = choice.get("message") or {}
            calls = [ToolCall(id=tc.get("id") or f"call_{i}", name=tc["function"]["name"],
                              arguments=_args(tc["function"].get("arguments")))
                     for i, tc in enumerate(msg.get("tool_calls") or [])]
            raw = choice.get("finish_reason") or ""
            res = GenerateResult(text=msg.get("content") or "", tool_calls=calls, raw_finish=raw,
                                 finish_reason="refusal" if msg.get("refusal") else FINISH.get(raw, "stop"),
                                 usage=_usage(data.get("usage")), model=data.get("model") or "")
        except (KeyError, IndexError, TypeError) as e:
            raise self.wrap(e) from e
        return self.finish(req, res, t0)

    async def stream(self, req: GenerateRequest) -> AsyncIterator[StreamEvent]:
        name = self.cfg.name
        pending: dict[int, dict[str, Any]] = {}
        finish, usage, text_len = "stop", None, 0
        async for _event, data in self.sse(self.chat_url(req), self.body(req, stream=True)):
            if data.strip() == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if isinstance(chunk, dict) and chunk.get("error"):
                err = chunk["error"]
                raise ProviderError("unavailable", str(err.get("message") if isinstance(err, dict) else err)[:300],
                                    provider=name)
            if chunk.get("usage"):
                usage = _usage(chunk["usage"])
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    text_len += len(delta["content"])
                    yield StreamEvent(type="text", text=delta["content"], provider=name)
                for tc in delta.get("tool_calls") or []:
                    slot = pending.setdefault(int(tc.get("index", 0)), {"id": "", "name": "", "args": ""})
                    slot["id"] = tc.get("id") or slot["id"]
                    fn = tc.get("function") or {}
                    slot["name"] = fn.get("name") or slot["name"]
                    slot["args"] += fn.get("arguments") or ""
                if choice.get("finish_reason"):
                    finish = FINISH.get(choice["finish_reason"], "stop")
        for i in sorted(pending):
            slot = pending[i]
            yield StreamEvent(type="tool_call", provider=name,
                              tool_call=ToolCall(id=slot["id"] or f"call_{i}", name=slot["name"], arguments=_args(slot["args"])))
        if usage is None:
            from ..types import estimate_tokens

            usage = Usage(input_tokens=estimate_tokens("x" * req.prompt_chars()), output_tokens=max(1, text_len // 4),
                          estimated=True)
        yield StreamEvent(type="usage", usage=usage, provider=name)
        yield StreamEvent(type="end", finish_reason=finish, provider=name)  # type: ignore[arg-type]

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        if not self.dialect.embeddings:
            raise ProviderError("unsupported", "this provider has no embeddings endpoint", provider=self.cfg.name)
        m = model or self.cfg.embedding_model
        if not m:
            raise ProviderError("bad_request", "no embedding model configured", provider=self.cfg.name)
        body: dict[str, Any] = {"model": m, "input": texts}
        if dimensions:
            body["dimensions"] = dimensions
        data = await self.post_json(self.base + self.dialect.embeddings_path, body)
        try:
            rows = sorted(data["data"], key=lambda r: r.get("index", 0))
            return EmbedResult(vectors=[r["embedding"] for r in rows], model=data.get("model") or m, provider=self.cfg.name,
                               usage=Usage(input_tokens=int((data.get("usage") or {}).get("prompt_tokens") or 0)))
        except (KeyError, TypeError) as e:
            raise self.wrap(e) from e

    async def list_models(self) -> list[ModelInfo]:
        data = await self.get_json(self.base + self.dialect.models_path)
        rows = data if isinstance(data, list) else (data.get("data") or data.get("models") or [])
        return [ModelInfo(id=str(r.get("id") or r.get("name")), name=str(r.get("name") or r.get("id") or ""),
                          context_window=r.get("context_length") or r.get("max_context_length"))
                for r in rows if isinstance(r, dict) and (r.get("id") or r.get("name"))]


def _args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(raw or "{}")
        return v if isinstance(v, dict) else {"value": v}
    except (json.JSONDecodeError, TypeError):
        return {"_unparsed": str(raw)[:2000]}


def _usage(u: Any) -> Usage:
    if not isinstance(u, dict):
        return Usage()
    return Usage(input_tokens=int(u.get("prompt_tokens") or 0), output_tokens=int(u.get("completion_tokens") or 0))


# ------------------------------------------------------------------------------------------- dialects


class OpenAIAdapter(OpenAICompatAdapter):
    kind = "openai"
    default_endpoint = "https://api.openai.com/v1"


class DeepSeekAdapter(OpenAICompatAdapter):
    kind = "deepseek"
    default_endpoint = "https://api.deepseek.com"
    dialect = Dialect(max_tokens_field="max_tokens", json_schema=False, embeddings=False, stream_usage=False)
    capabilities = Capabilities(structured_output=True, embeddings=False, tool_calls=True, model_discovery=True,
                                notes=("structured output uses json_object plus a schema instruction",))
    docs = "https://api-docs.deepseek.com/"


class MistralAdapter(OpenAICompatAdapter):
    kind = "mistral"
    default_endpoint = "https://api.mistral.ai/v1"
    dialect = Dialect(max_tokens_field="max_tokens", stream_usage=False)
    docs = "https://docs.mistral.ai/api/"

    def body(self, req: GenerateRequest, *, stream: bool = False) -> dict[str, Any]:
        body = super().body(req, stream=stream)
        if body.get("tool_choice") == "required":
            body["tool_choice"] = "any"
        return body


class GroqAdapter(OpenAICompatAdapter):
    kind = "groq"
    default_endpoint = "https://api.groq.com/openai/v1"
    dialect = Dialect(embeddings=False)
    capabilities = Capabilities(structured_output=True, embeddings=False, tool_calls=True, model_discovery=True)
    docs = "https://console.groq.com/docs/api-reference"


class OpenRouterAdapter(OpenAICompatAdapter):
    kind = "openrouter"
    default_endpoint = "https://openrouter.ai/api/v1"
    dialect = Dialect(max_tokens_field="max_tokens")
    docs = "https://openrouter.ai/docs/api-reference"


class LMStudioAdapter(OpenAICompatAdapter):
    kind = "lmstudio"
    default_endpoint = "http://localhost:1234/v1"
    dialect = Dialect(max_tokens_field="max_tokens", stream_usage=False)
    docs = "https://lmstudio.ai/docs/developer/openai-compat"


class VllmAdapter(OpenAICompatAdapter):
    kind = "vllm"
    default_endpoint = "http://localhost:8000/v1"
    dialect = Dialect(max_tokens_field="max_tokens", json_schema=False, structured_outputs_field=True)
    docs = "https://docs.vllm.ai/en/latest/serving/openai_compatible_server.html"


class HuggingFaceAdapter(OpenAICompatAdapter):
    kind = "huggingface"
    default_endpoint = "https://router.huggingface.co/v1"
    dialect = Dialect(max_tokens_field="max_tokens", json_schema=False)
    docs = "https://huggingface.co/docs/inference-providers"


class OllamaOpenAIAdapter(OpenAICompatAdapter):
    kind = "ollama_openai"
    default_endpoint = "http://localhost:11434/v1"
    dialect = Dialect(max_tokens_field="max_tokens", tool_choice=False, stream_usage=False)
    docs = "https://docs.ollama.com/openai"


class EnterpriseAdapter(OpenAICompatAdapter):
    """A private OpenAI-compatible gateway (custom headers and paths come from ``extra``)."""

    kind = "enterprise"

    def chat_url(self, req: GenerateRequest | None = None) -> str:
        return self.base + str(self.cfg.extra.get("chat_path") or self.dialect.chat_path)


class AzureOpenAIAdapter(OpenAICompatAdapter):
    """Azure OpenAI. ``/openai/v1/`` (no api-version, body model = deployment) by default; the dated
    deployments path is used when ``api_version`` is configured."""

    kind = "azure_openai"
    docs = "https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle"

    def _legacy(self) -> bool:
        return bool(self.cfg.api_version)

    def auth_headers(self) -> dict[str, str]:
        if not self.cfg.credential:
            return {}
        if self.cfg.auth_type in ("oauth", "bearer_entra"):
            return {"Authorization": f"Bearer {self.cfg.credential}"}
        return {"api-key": self.cfg.credential}

    def _root(self) -> str:
        base = self.base
        return base.split("/openai")[0] if "/openai" in base else base

    def chat_url(self, req: GenerateRequest | None = None) -> str:
        if self._legacy():
            return f"{self._root()}/openai/deployments/{self.model(req)}/chat/completions?api-version={self.cfg.api_version}"
        return f"{self._root()}/openai/v1/chat/completions"

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        m = model or self.cfg.embedding_model
        if not m:
            raise ProviderError("bad_request", "no embedding deployment configured", provider=self.cfg.name)
        url = (f"{self._root()}/openai/deployments/{m}/embeddings?api-version={self.cfg.api_version}" if self._legacy()
               else f"{self._root()}/openai/v1/embeddings")
        body: dict[str, Any] = {"model": m, "input": texts}
        if dimensions:
            body["dimensions"] = dimensions
        data = await self.post_json(url, body)
        try:
            rows = sorted(data["data"], key=lambda r: r.get("index", 0))
            return EmbedResult(vectors=[r["embedding"] for r in rows], model=m, provider=self.cfg.name,
                               usage=Usage(input_tokens=int((data.get("usage") or {}).get("prompt_tokens") or 0)))
        except (KeyError, TypeError) as e:
            raise self.wrap(e) from e

    async def list_models(self) -> list[ModelInfo]:
        if self._legacy():
            raise ProviderError("unsupported", "model discovery needs the /openai/v1 surface", provider=self.cfg.name)
        data = await self.get_json(f"{self._root()}/openai/v1/models")
        return [ModelInfo(id=str(r["id"]), name=str(r.get("id"))) for r in data.get("data") or [] if r.get("id")]
