"""Cohere v2, Ollama (native API), a configurable REST mapping and the built-in local engine."""

from __future__ import annotations

import hashlib
import json
import math
import re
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
from .openai_compat import _args


class CohereAdapter(Adapter):
    kind: ClassVar[str] = "cohere"
    capabilities: ClassVar[Capabilities] = Capabilities(structured_output=True, embeddings=True, tool_calls=True,
                                                        model_discovery=False,
                                                        notes=("structured output cannot be combined with tools",))
    default_endpoint: ClassVar[str | None] = "https://api.cohere.com"
    docs: ClassVar[str] = "https://docs.cohere.com/reference/chat"
    FINISH: ClassVar[dict[str, str]] = {"COMPLETE": "stop", "STOP_SEQUENCE": "stop", "MAX_TOKENS": "length",
                                        "TOOL_CALL": "tool_calls", "ERROR": "error", "TIMEOUT": "error"}

    def body(self, req: GenerateRequest, stream: bool = False) -> dict[str, Any]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": req.system}] if req.system else []
        for m in req.messages:
            if m.role == "tool":
                messages.append({"role": "tool", "tool_call_id": m.tool_call_id or "", "content": m.content})
            elif m.role == "assistant" and m.tool_calls:
                messages.append({"role": "assistant", "tool_calls": [
                    {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
                    for tc in m.tool_calls]})
            else:
                messages.append({"role": m.role, "content": m.content})
        body: dict[str, Any] = {"model": self.model(req), "messages": messages, "stream": stream, "max_tokens": req.max_tokens}
        temp = req.temperature if req.temperature is not None else self.cfg.temperature
        if temp is not None:
            body["temperature"] = temp
        if req.stop:
            body["stop_sequences"] = req.stop
        if req.tools and req.tool_choice != "none":
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                              "parameters": t.parameters}} for t in req.tools]
        elif req.json_schema is not None:
            body["response_format"] = {"type": "json_object", "json_schema": req.json_schema}
        return body

    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        data = await self.post_json(f"{self.base}/v2/chat", self.body(req))
        try:
            msg = data.get("message") or {}
            text = "".join(b.get("text", "") for b in msg.get("content") or [] if b.get("type") == "text")
            calls = [ToolCall(id=tc.get("id") or f"call_{i}", name=tc["function"]["name"], arguments=_args(tc["function"].get("arguments")))
                     for i, tc in enumerate(msg.get("tool_calls") or [])]
            tokens = ((data.get("usage") or {}).get("tokens")) or {}
            raw = data.get("finish_reason") or ""
            res = GenerateResult(text=text, tool_calls=calls, raw_finish=raw, finish_reason=self.FINISH.get(raw, "stop"),  # type: ignore[arg-type]
                                 usage=Usage(input_tokens=int(tokens.get("input_tokens") or 0),
                                             output_tokens=int(tokens.get("output_tokens") or 0)))
        except (KeyError, TypeError) as e:
            raise self.wrap(e) from e
        return self.finish(req, res, t0)

    async def stream(self, req: GenerateRequest) -> AsyncIterator[StreamEvent]:
        name, finish, usage, chars = self.cfg.name, "stop", None, 0
        tools: dict[int, dict[str, str]] = {}
        async for event, data in self.sse(f"{self.base}/v2/chat", self.body(req, stream=True)):
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            kind = event or chunk.get("type", "")
            delta = chunk.get("delta") or {}
            if kind == "content-delta":
                text = (((delta.get("message") or {}).get("content")) or {}).get("text") or ""
                if text:
                    chars += len(text)
                    yield StreamEvent(type="text", text=text, provider=name)
            elif kind == "tool-call-start":
                tc = ((delta.get("message") or {}).get("tool_calls")) or {}
                tools[chunk.get("index", 0)] = {"id": tc.get("id", ""), "name": (tc.get("function") or {}).get("name", ""),
                                                "args": (tc.get("function") or {}).get("arguments", "") or ""}
            elif kind == "tool-call-delta":
                tc = ((delta.get("message") or {}).get("tool_calls")) or {}
                tools.setdefault(chunk.get("index", 0), {"id": "", "name": "", "args": ""})["args"] += (tc.get("function") or {}).get("arguments", "") or ""
            elif kind == "message-end":
                finish = self.FINISH.get(delta.get("finish_reason") or "", "stop")
                tokens = ((delta.get("usage") or {}).get("tokens")) or {}
                if tokens:
                    usage = Usage(input_tokens=int(tokens.get("input_tokens") or 0), output_tokens=int(tokens.get("output_tokens") or 0))
        for i in sorted(tools):
            yield StreamEvent(type="tool_call", provider=name,
                              tool_call=ToolCall(id=tools[i]["id"] or f"call_{i}", name=tools[i]["name"], arguments=_args(tools[i]["args"])))
        if usage is None:
            from ..types import estimate_tokens

            usage = Usage(input_tokens=estimate_tokens("x" * req.prompt_chars()), output_tokens=max(1, chars // 4), estimated=True)
        yield StreamEvent(type="usage", usage=usage, provider=name)
        yield StreamEvent(type="end", finish_reason=finish, provider=name)  # type: ignore[arg-type]

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        m = model or self.cfg.embedding_model
        if not m:
            raise ProviderError("bad_request", "no embedding model configured", provider=self.cfg.name)
        vectors: list[list[float]] = []
        for i in range(0, len(texts), 96):
            data = await self.post_json(f"{self.base}/v2/embed", {
                "model": m, "input_type": "search_document", "texts": texts[i:i + 96], "embedding_types": ["float"]})
            try:
                vectors += data["embeddings"]["float"]
            except (KeyError, TypeError) as e:
                raise self.wrap(e) from e
        return EmbedResult(vectors=vectors, model=m, provider=self.cfg.name)


class OllamaAdapter(Adapter):
    kind: ClassVar[str] = "ollama"
    capabilities: ClassVar[Capabilities] = Capabilities(structured_output=True, embeddings=True, tool_calls=True,
                                                        model_discovery=True, notes=("runs on the operator's machine",))
    default_endpoint: ClassVar[str | None] = "http://localhost:11434"
    docs: ClassVar[str] = "https://docs.ollama.com/api/chat"

    def body(self, req: GenerateRequest, stream: bool = False) -> dict[str, Any]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": req.system}] if req.system else []
        for m in req.messages:
            if m.role == "tool":
                messages.append({"role": "tool", "tool_name": m.name or "", "content": m.content})
            elif m.role == "assistant" and m.tool_calls:
                messages.append({"role": "assistant", "content": m.content, "tool_calls": [
                    {"function": {"name": tc.name, "arguments": tc.arguments}} for tc in m.tool_calls]})
            else:
                messages.append({"role": m.role, "content": m.content})
        options: dict[str, Any] = {"num_predict": req.max_tokens}
        temp = req.temperature if req.temperature is not None else self.cfg.temperature
        if temp is not None:
            options["temperature"] = temp
        if req.stop:
            options["stop"] = req.stop
        body: dict[str, Any] = {"model": self.model(req), "messages": messages, "stream": stream, "options": options}
        if req.json_schema is not None:
            body["format"] = req.json_schema
        if req.tools and req.tool_choice != "none":
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                              "parameters": t.parameters}} for t in req.tools]
        return body

    @staticmethod
    def _calls(msg: dict[str, Any]) -> list[ToolCall]:
        return [ToolCall(id=f"call_{i}", name=(tc.get("function") or {}).get("name", ""),
                         arguments=_args((tc.get("function") or {}).get("arguments")))
                for i, tc in enumerate(msg.get("tool_calls") or [])]

    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        data = await self.post_json(f"{self.base}/api/chat", self.body(req))
        msg = data.get("message") or {}
        calls = self._calls(msg)
        raw = data.get("done_reason") or ""
        res = GenerateResult(text=msg.get("content") or "", tool_calls=calls, raw_finish=raw, model=data.get("model") or "",
                             finish_reason="tool_calls" if calls else ("length" if raw == "length" else "stop"),
                             usage=Usage(input_tokens=int(data.get("prompt_eval_count") or 0),
                                         output_tokens=int(data.get("eval_count") or 0)))
        return self.finish(req, res, t0)

    async def stream(self, req: GenerateRequest) -> AsyncIterator[StreamEvent]:
        name, calls, usage, finish = self.cfg.name, [], Usage(), "stop"
        async for line in self.stream_lines(f"{self.base}/api/chat", self.body(req, stream=True)):
            if not line.strip():
                continue
            try:
                chunk = json.loads(line)
            except json.JSONDecodeError:
                continue
            if chunk.get("error"):
                raise ProviderError("unavailable", str(chunk["error"])[:300], provider=name)
            msg = chunk.get("message") or {}
            if msg.get("content"):
                yield StreamEvent(type="text", text=msg["content"], provider=name)
            calls += self._calls(msg)
            if chunk.get("done"):
                usage = Usage(input_tokens=int(chunk.get("prompt_eval_count") or 0), output_tokens=int(chunk.get("eval_count") or 0))
                finish = "length" if chunk.get("done_reason") == "length" else "stop"
        for tc in calls:
            yield StreamEvent(type="tool_call", tool_call=tc, provider=name)
        yield StreamEvent(type="usage", usage=usage, provider=name)
        yield StreamEvent(type="end", finish_reason="tool_calls" if calls else finish, provider=name)  # type: ignore[arg-type]

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        m = model or self.cfg.embedding_model
        if not m:
            raise ProviderError("bad_request", "no embedding model configured", provider=self.cfg.name)
        data = await self.post_json(f"{self.base}/api/embed", {"model": m, "input": texts})
        try:
            return EmbedResult(vectors=data["embeddings"], model=m, provider=self.cfg.name,
                               usage=Usage(input_tokens=int(data.get("prompt_eval_count") or 0)))
        except (KeyError, TypeError) as e:
            raise self.wrap(e) from e

    async def list_models(self) -> list[ModelInfo]:
        data = await self.get_json(f"{self.base}/api/tags")
        return [ModelInfo(id=str(r.get("model") or r.get("name")), name=str(r.get("name") or "")) for r in data.get("models") or []]


_PATH = re.compile(r"[^.\[\]]+|\[\d+\]")


def json_path(data: Any, path: str) -> Any:
    """Read ``a.b[0].c`` from nested JSON; returns None when any step is missing."""
    cur = data
    for step in _PATH.findall(path or ""):
        try:
            cur = cur[int(step[1:-1])] if step.startswith("[") else cur[step]
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    return cur


def render_template(template: Any, values: dict[str, Any]) -> Any:
    """Fill ``{{name}}`` placeholders in a JSON template. A string that is exactly one placeholder keeps
    the value's type (so ``"{{messages}}"`` becomes the list itself)."""
    if isinstance(template, dict):
        return {k: render_template(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [render_template(v, values) for v in template]
    if isinstance(template, str):
        whole = re.fullmatch(r"\{\{\s*(\w+)\s*\}\}", template)
        if whole:
            return values.get(whole.group(1))
        return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda mm: str(values.get(mm.group(1), "")), template)
    return template


_SAFE_PATH = re.compile(r"/[A-Za-z0-9._~!$&'()*+,;=:@%/?-]*")


def clean_path(path: Any) -> str:
    """Validate a REST mapping path. Empty means the endpoint itself."""
    text = "" if path is None else str(path)
    if text == "":
        return ""
    if not _SAFE_PATH.fullmatch(text) or text.startswith("//") or "\\" in text or ".." in text.split("?")[0].split("/"):
        raise ProviderError("bad_request", "a mapping path must start with '/' and stay on the configured endpoint")
    return text


class RestMappingAdapter(Adapter):
    """Any JSON-over-HTTP model endpoint, described by a mapping in ``extra.mapping``:

    ``{"path": "/generate", "request": {"model": "{{model}}", "input": "{{prompt}}", "limit": "{{max_tokens}}"},
       "text": "output.text", "input_tokens": "usage.in", "output_tokens": "usage.out",
       "embed": {"path": "/embed", "request": {"texts": "{{texts}}"}, "vectors": "data"},
       "models": {"path": "/models", "list": "items", "id": "name"}}``

    Placeholders: model, prompt (flattened conversation), system, messages (role/content list), max_tokens,
    temperature, texts."""

    kind: ClassVar[str] = "rest"
    docs: ClassVar[str] = "docs/adapters.md"
    capabilities: ClassVar[Capabilities] = Capabilities(stream=False, structured_output=True, embeddings=True,
                                                        tool_calls=False, model_discovery=True,
                                                        notes=("capabilities depend on the configured mapping",
                                                               "structured output is requested by instruction and validated locally"))

    def _mapping(self) -> dict[str, Any]:
        mapping = self.cfg.extra.get("mapping")
        if not isinstance(mapping, dict) or "request" not in mapping or "text" not in mapping:
            raise ProviderError("bad_request", "extra.mapping needs at least 'request' and 'text'", provider=self.cfg.name)
        return mapping

    def url_for(self, path: Any) -> str:
        """Join a mapping path to the endpoint. A path is a path: it starts with ``/`` and cannot name a
        host, a port, credentials or a scheme (the transport also pins the origin)."""
        return self.base + clean_path(path)

    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        mapping = self._mapping()
        system = req.system or ""
        if req.json_schema is not None:
            system = (system + "\n\n" + self.schema_instruction(req)).strip()
        messages = [{"role": m.role, "content": m.content} for m in req.messages]
        prompt = "\n\n".join(([system] if system else []) + [f"{m['role']}: {m['content']}" for m in messages])
        values = {"model": self.cfg.model or "", "prompt": prompt, "system": system, "messages": messages,
                  "max_tokens": req.max_tokens, "temperature": req.temperature if req.temperature is not None else self.cfg.temperature}
        data = await self.post_json(self.url_for(mapping.get("path")), render_template(mapping["request"], values))
        text = json_path(data, str(mapping["text"]))
        if not isinstance(text, str):
            raise ProviderError("bad_output", "the mapped text field was not found in the response", provider=self.cfg.name)
        res = GenerateResult(text=text, model=self.cfg.model or "", usage=Usage(
            input_tokens=int(json_path(data, str(mapping.get("input_tokens", ""))) or 0),
            output_tokens=int(json_path(data, str(mapping.get("output_tokens", ""))) or 0)))
        return self.finish(req, res, t0)

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        emb = self.cfg.extra.get("mapping", {}).get("embed")
        if not isinstance(emb, dict):
            raise ProviderError("unsupported", "the mapping defines no embedding call", provider=self.cfg.name)
        m = model or self.cfg.embedding_model or ""
        data = await self.post_json(self.url_for(emb.get("path")),
                                    render_template(emb.get("request", {}), {"model": m, "texts": texts, "dimensions": dimensions}))
        vectors = json_path(data, str(emb.get("vectors", "")))
        if not isinstance(vectors, list):
            raise ProviderError("bad_output", "the mapped vectors field was not found", provider=self.cfg.name)
        return EmbedResult(vectors=vectors, model=m, provider=self.cfg.name)

    async def list_models(self) -> list[ModelInfo]:
        mm = self.cfg.extra.get("mapping", {}).get("models")
        if not isinstance(mm, dict):
            raise ProviderError("unsupported", "the mapping defines no model listing", provider=self.cfg.name)
        data = await self.get_json(self.url_for(mm.get("path")))
        rows = json_path(data, str(mm.get("list", ""))) if mm.get("list") else data
        key = str(mm.get("id", "id"))
        return [ModelInfo(id=str(r[key])) for r in rows or [] if isinstance(r, dict) and key in r]

    async def health(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        if isinstance(self.cfg.extra.get("mapping", {}).get("models"), dict):
            return {"ok": True, "via": "model_discovery", "models": len(await self.list_models()),
                    "latency_ms": int((time.perf_counter() - t0) * 1000)}
        from ..types import Message

        await self.generate(GenerateRequest(messages=[Message(role="user", content="ping")], max_tokens=8))
        return {"ok": True, "via": "generate", "latency_ms": int((time.perf_counter() - t0) * 1000)}


# ------------------------------------------------------------------------------------- built-in local engine

EMBED_DIMS = 256
EMBED_MODEL = "hash-256-v1"
_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#./&-]*")


def hash_embed(text: str, dims: int = EMBED_DIMS) -> list[float]:
    """Deterministic hashing embedder (unigrams and bigrams, signed buckets, L2-normalised).

    It is a lexical model: good enough for retrieval over a candidate's own material and it works with
    no model download and no network. It is not a semantic embedding."""
    vec = [0.0] * dims
    tokens = _TOKEN.findall(text.lower())
    for gram in tokens + [f"{a} {b}" for a, b in zip(tokens, tokens[1:], strict=False)]:
        h = hashlib.blake2b(gram.encode(), digest_size=8).digest()
        vec[int.from_bytes(h[:4], "big") % dims] += 1.0 if h[4] & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class BuiltinAdapter(Adapter):
    """Always-available local engine: embeddings only. Text generation in this product is done by the
    deterministic engines; a language model is an optional enhancement, so nothing here pretends to be one."""

    kind: ClassVar[str] = "builtin"
    docs: ClassVar[str] = "docs/adapters.md"
    capabilities: ClassVar[Capabilities] = Capabilities(generate=False, stream=False, embeddings=True, model_discovery=True,
                                                        notes=("lexical hashing embedder; no text generation",))

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        return EmbedResult(vectors=[hash_embed(t, dimensions or EMBED_DIMS) for t in texts], model=EMBED_MODEL,
                           provider=self.cfg.name, usage=Usage())

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(id=EMBED_MODEL, name="Local hashing embedder (256 dimensions)")]

    async def health(self) -> dict[str, Any]:
        return {"ok": True, "via": "in_process", "latency_ms": 0}
