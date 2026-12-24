"""Google Gemini API and Vertex AI (same content schema, different URL and authentication).

Wire details checked against vendor documentation on 2026-12-24; not exercised live (label ``mock``).
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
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

FINISH = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter", "RECITATION": "content_filter",
          "BLOCKLIST": "content_filter", "PROHIBITED_CONTENT": "content_filter", "SPII": "content_filter"}


class GeminiAdapter(Adapter):
    kind: ClassVar[str] = "gemini"
    capabilities: ClassVar[Capabilities] = Capabilities(structured_output=True, embeddings=True, tool_calls=True,
                                                        model_discovery=True)
    default_endpoint: ClassVar[str | None] = "https://generativelanguage.googleapis.com"
    docs: ClassVar[str] = "https://ai.google.dev/api/generate-content"

    def auth_headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.cfg.credential} if self.cfg.credential else {}

    def _model_path(self, req: GenerateRequest | None = None, model: str | None = None) -> str:
        m = model or self.model(req)
        return m if m.startswith("models/") else f"models/{m}"

    def url(self, req: GenerateRequest, method: str) -> str:
        return f"{self.base}/v1beta/{self._model_path(req)}:{method}"

    def body(self, req: GenerateRequest) -> dict[str, Any]:
        contents: list[dict[str, Any]] = []
        system = req.system or ""
        for m in req.messages:
            if m.role == "system":
                system = (system + "\n\n" + m.content).strip()
            elif m.role == "tool":
                try:
                    response = json.loads(m.content)
                    response = response if isinstance(response, dict) else {"result": response}
                except json.JSONDecodeError:
                    response = {"result": m.content}
                contents.append({"role": "user", "parts": [{"functionResponse": {
                    "id": m.tool_call_id, "name": m.name or "", "response": response}}]})
            elif m.role == "assistant":
                parts: list[dict[str, Any]] = [{"text": m.content}] if m.content else []
                parts += [{"functionCall": {"id": tc.id, "name": tc.name, "args": tc.arguments}} for tc in m.tool_calls]
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": "user", "parts": [{"text": m.content}]})
        gen: dict[str, Any] = {"maxOutputTokens": req.max_tokens}
        temp = req.temperature if req.temperature is not None else self.cfg.temperature
        if temp is not None:
            gen["temperature"] = temp
        if req.stop:
            gen["stopSequences"] = req.stop
        if req.json_schema is not None:
            gen.update(self.schema_config(req.json_schema))
        body: dict[str, Any] = {"contents": contents, "generationConfig": gen}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if req.tools and req.tool_choice != "none":
            body["tools"] = [{"functionDeclarations": [{"name": t.name, "description": t.description,
                                                       "parameters": t.parameters} for t in req.tools]}]
            body["toolConfig"] = {"functionCallingConfig": {"mode": "ANY" if req.tool_choice == "required" else "AUTO"}}
        return body

    def schema_config(self, schema: dict[str, Any]) -> dict[str, Any]:
        return {"responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}}}

    def _parse(self, data: dict[str, Any]) -> tuple[str, list[ToolCall], str, Usage | None]:
        text, calls, finish = "", [], ""
        for cand in (data.get("candidates") or [])[:1]:
            for i, part in enumerate((cand.get("content") or {}).get("parts") or []):
                if part.get("thought"):
                    continue
                if "text" in part:
                    text += part["text"]
                if "functionCall" in part:
                    fc = part["functionCall"]
                    calls.append(ToolCall(id=fc.get("id") or f"call_{i}", name=fc.get("name", ""), arguments=fc.get("args") or {}))
            finish = cand.get("finishReason") or finish
        um = data.get("usageMetadata")
        usage = Usage(input_tokens=int(um.get("promptTokenCount") or 0),
                      output_tokens=int((um.get("candidatesTokenCount") or 0) + (um.get("thoughtsTokenCount") or 0))) if um else None
        return text, calls, finish, usage

    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        data = await self.post_json(self.url(req, "generateContent"), self.body(req))
        if not data.get("candidates") and (data.get("promptFeedback") or {}).get("blockReason"):
            return self.finish(req, GenerateResult(finish_reason="content_filter", raw_finish=data["promptFeedback"]["blockReason"]), t0)
        text, calls, finish, usage = self._parse(data)
        res = GenerateResult(text=text, tool_calls=calls, raw_finish=finish,
                             finish_reason="tool_calls" if calls else FINISH.get(finish, "stop"),  # type: ignore[arg-type]
                             usage=usage or Usage(), model=data.get("modelVersion") or "")
        return self.finish(req, res, t0)

    def stream_url(self, req: GenerateRequest) -> str:
        return self.url(req, "streamGenerateContent") + "?alt=sse"

    async def stream(self, req: GenerateRequest) -> AsyncIterator[StreamEvent]:
        name, finish, usage, calls, chars = self.cfg.name, "", None, [], 0
        async for _e, data in self.sse(self.stream_url(req), self.body(req)):
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            text, new_calls, fin, u = self._parse(chunk)
            if text:
                chars += len(text)
                yield StreamEvent(type="text", text=text, provider=name)
            calls += new_calls
            finish, usage = fin or finish, u or usage
        for tc in calls:
            yield StreamEvent(type="tool_call", tool_call=tc, provider=name)
        if usage is None:
            from ..types import estimate_tokens

            usage = Usage(input_tokens=estimate_tokens("x" * req.prompt_chars()), output_tokens=max(1, chars // 4), estimated=True)
        yield StreamEvent(type="usage", usage=usage, provider=name)
        yield StreamEvent(type="end", finish_reason="tool_calls" if calls else FINISH.get(finish, "stop"), provider=name)  # type: ignore[arg-type]

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        m = model or self.cfg.embedding_model
        if not m:
            raise ProviderError("bad_request", "no embedding model configured", provider=self.cfg.name)
        path = self._model_path(model=m)
        vectors = []
        for t in texts:
            body: dict[str, Any] = {"model": path, "content": {"parts": [{"text": t}]}}
            if dimensions:
                body["embedContentConfig"] = {"outputDimensionality": dimensions}
            data = await self.post_json(f"{self.base}/v1beta/{path}:embedContent", body)
            try:
                vectors.append(data["embedding"]["values"])
            except (KeyError, TypeError) as e:
                raise self.wrap(e) from e
        return EmbedResult(vectors=vectors, model=m, provider=self.cfg.name)

    async def list_models(self) -> list[ModelInfo]:
        out, token = [], None
        for _ in range(10):
            data = await self.get_json(f"{self.base}/v1beta/models", params={"pageSize": 200, **({"pageToken": token} if token else {})})
            for r in data.get("models") or []:
                out.append(ModelInfo(id=str(r.get("name", "")).removeprefix("models/"), name=r.get("displayName") or "",
                                     context_window=r.get("inputTokenLimit"), max_output=r.get("outputTokenLimit")))
            token = data.get("nextPageToken")
            if not token:
                break
        return out


class VertexAdapter(GeminiAdapter):
    """Vertex AI: OAuth bearer token (scope cloud-platform), project and region in the path."""

    kind = "vertex"
    capabilities = Capabilities(structured_output=True, embeddings=True, tool_calls=True, model_discovery=False,
                                notes=("needs an OAuth access token supplied by the operator; no token minting here",
                                       "streaming over ?alt=sse on Vertex was not confirmed in the documentation"))
    default_endpoint = None
    docs = "https://docs.cloud.google.com/vertex-ai/generative-ai/docs/model-reference/inference"

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.cfg.credential}"} if self.cfg.credential else {}

    @property
    def base(self) -> str:
        if self.cfg.endpoint:
            return self.cfg.endpoint.rstrip("/")
        region = self.cfg.region or "global"
        return "https://aiplatform.googleapis.com" if region == "global" else f"https://{region}-aiplatform.googleapis.com"

    def _prefix(self) -> str:
        project = self.cfg.extra.get("project")
        if not project:
            raise ProviderError("bad_request", "extra.project (the Google Cloud project id) is required", provider=self.cfg.name)
        return f"{self.base}/v1/projects/{project}/locations/{self.cfg.region or 'global'}/publishers/google/models"

    def url(self, req: GenerateRequest, method: str) -> str:
        return f"{self._prefix()}/{self.model(req)}:{method}"

    def schema_config(self, schema: dict[str, Any]) -> dict[str, Any]:
        return {"responseMimeType": "application/json", "responseSchema": schema}

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        m = model or self.cfg.embedding_model
        if not m:
            raise ProviderError("bad_request", "no embedding model configured", provider=self.cfg.name)
        vectors = []
        for t in texts:  # one input per request for gemini-embedding-001
            body: dict[str, Any] = {"instances": [{"content": t}]}
            if dimensions:
                body["parameters"] = {"outputDimensionality": dimensions}
            data = await self.post_json(f"{self._prefix()}/{m}:predict", body)
            try:
                vectors.append(data["predictions"][0]["embeddings"]["values"])
            except (KeyError, IndexError, TypeError) as e:
                raise self.wrap(e) from e
        return EmbedResult(vectors=vectors, model=m, provider=self.cfg.name)

    async def list_models(self) -> list[ModelInfo]:
        raise ProviderError("unsupported", "model discovery is not implemented for Vertex AI", provider=self.cfg.name)
