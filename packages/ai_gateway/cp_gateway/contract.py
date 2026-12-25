"""Adapter contract suite and the wire simulator behind it.

``WireSimulator`` answers requests in each provider family's wire format, built from the vendor
documentation notes in docs/research/llm-provider-wire-formats.md. It is a *simulator*: passing the
contract shows that an adapter maps the neutral types to the documented wire format and back, and that
errors, streaming and the egress boundary behave. It does not show that the real service accepts the
request - that needs an authorised live run, recorded separately. Evidence label: ``mock`` (or
``sandbox`` when the same simulator is served over HTTP by the sandbox service).

``run_contract(kind)`` runs every check that the adapter's declared capabilities call for and returns
the results; third-party adapters use the same function with their own simulator handler.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import httpx2

from .adapters.bedrock import encode_event
from .adapters.others import hash_embed
from .catalog import ADAPTERS, build_adapter, policy_for
from .egress import EgressPolicy
from .types import GenerateRequest, Message, ProviderConfig, ProviderError, ToolSpec

OPENAI_FAMILY = {"openai", "deepseek", "mistral", "groq", "openrouter", "lmstudio", "vllm", "huggingface",
                 "ollama_openai", "enterprise", "openai_compatible", "azure_openai"}
DEFAULT_TEXT = "Hello from the simulator."
INVENTED = " I also cut cloud spend by 45% and led a team of 500 engineers."


def last_draft(text: str) -> str | None:
    """The content of the last ``<draft>`` block. The instructions also *mention* the tag by name, so the
    first occurrence of ``<draft>`` is not the draft: an echo that started there returned the prompt itself."""
    end = text.rfind("</draft>")
    start = text.rfind("<draft>", 0, end) if end >= 0 else -1
    return text[start + len("<draft>"):end].strip() if start >= 0 else None

_SCHEMA_HINT = "matches this JSON schema and nothing else:\n"


def family_of(kind: str) -> str:
    if kind in OPENAI_FAMILY:
        return "openai"
    if kind in ("gemini", "vertex"):
        return "gemini"
    return kind


def instance_of(schema: dict[str, Any]) -> Any:
    """Smallest value that satisfies a JSON schema (for simulated structured output and tool arguments)."""
    if "enum" in schema:
        return schema["enum"][0]
    t = schema.get("type")
    if t == "object":
        props = schema.get("properties") or {}
        return {k: instance_of(v) for k, v in props.items() if k in (schema.get("required") or props)}
    if t == "array":
        return [instance_of(schema.get("items") or {"type": "string"})]
    if t in ("number", "integer"):
        return 1
    if t == "boolean":
        return True
    if t == "null":
        return None
    return "sample"


@dataclass
class SimResponse:
    status: int = 200
    headers: dict[str, str] = field(default_factory=lambda: {"content-type": "application/json"})
    body: bytes = b""
    chunks: list[bytes] | None = None  # streamed body

    @classmethod
    def json(cls, data: Any, status: int = 200, headers: dict[str, str] | None = None) -> SimResponse:
        return cls(status=status, headers={"content-type": "application/json", **(headers or {})}, body=json.dumps(data).encode())

    def content(self) -> bytes:
        return b"".join(self.chunks) if self.chunks is not None else self.body


@dataclass
class Parsed:
    system: str = ""
    messages: list[dict[str, str]] = field(default_factory=list)
    schema: dict[str, Any] | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    tool_result_last: bool = False
    stream: bool = False
    model: str = ""
    include_usage: bool = True

    def text(self) -> str:
        return (self.system + "\n" + "\n".join(m["content"] for m in self.messages)).strip()


class SimTimeout(Exception):
    """Raised by the simulator for the ``timeout`` fault; transports turn it into a client timeout."""


class WireSimulator:
    def __init__(self, kind: str, *, behaviour: str = "echo", fault: str | None = None, fault_count: int | None = None,
                 require_auth: bool = False):
        self.kind, self.family = kind, family_of(kind)
        self.behaviour, self.fault, self.fault_count, self.require_auth = behaviour, fault, fault_count, require_auth
        self.requests: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ entry point
    def handle(self, method: str, url: str, headers: dict[str, str], body: bytes) -> SimResponse:
        headers = {k.lower(): v for k, v in headers.items()}
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            payload = {}
        u = httpx.URL(url)
        self.requests.append({"method": method, "path": u.path, "query": str(u.query, "ascii") if u.query else "",
                              "headers": headers, "json": payload})
        fault = self._take_fault()
        if fault == "timeout":
            raise SimTimeout()
        if fault == "auth":
            return self._error(401, "invalid credentials")
        if fault == "rate_limit":
            return self._error(429, "rate limited", {"retry-after": "1"})
        if fault == "outage":
            return self._error(503, "service unavailable")
        if fault == "bad_json":
            return SimResponse(body=b"<html>not json</html>")
        if self.require_auth and not (headers.get("authorization") or headers.get("api-key") or headers.get("x-goog-api-key")
                                      or headers.get("x-api-key")):
            return self._error(401, "missing credentials")
        handler: Callable[[str, httpx.URL, dict[str, Any], dict[str, str]], SimResponse] = getattr(self, f"_{self.family}")
        resp = handler(method, u, payload, headers)
        if fault == "mid_stream" and resp.chunks:
            resp.chunks = resp.chunks[:2] + [b"\x00<<cut>>"]
        return resp

    def _take_fault(self) -> str | None:
        if not self.fault:
            return None
        if self.fault_count is None:
            return self.fault
        if self.fault_count <= 0:
            return None
        self.fault_count -= 1
        return self.fault

    def _error(self, status: int, message: str, headers: dict[str, str] | None = None) -> SimResponse:
        if self.family == "anthropic":
            types = {401: "authentication_error", 429: "rate_limit_error", 400: "invalid_request_error", 404: "not_found_error"}
            return SimResponse.json({"type": "error", "error": {"type": types.get(status, "api_error"), "message": message}},
                                    status, headers)
        return SimResponse.json({"error": {"message": message, "code": status}}, status, headers)

    # ------------------------------------------------------------------ behaviour
    def reply(self, p: Parsed) -> tuple[str, list[dict[str, Any]], str]:
        """(text, tool calls, finish) for a parsed request."""
        if p.tools and not p.tool_result_last:
            t = p.tools[0]
            return "", [{"id": "call_sim_1", "name": t["name"], "arguments": instance_of(t.get("parameters") or {"type": "object"})}], "tool"
        if p.schema is not None:
            return json.dumps(instance_of(p.schema)), [], "stop"
        text = last_draft(p.text()) or DEFAULT_TEXT
        if self.behaviour == "invent":
            text += INVENTED
        elif self.behaviour == "empty":
            text = ""
        return text, [], "stop"

    @staticmethod
    def pieces(text: str) -> list[str]:
        parts = re.findall(r"\S+\s*", text)
        return parts or ([text] if text else [])

    @staticmethod
    def tokens(p: Parsed, text: str) -> tuple[int, int]:
        return max(1, len(p.text()) // 4), max(1, len(text) // 4)

    @staticmethod
    def _schema_from_instruction(system: str) -> dict[str, Any] | None:
        if _SCHEMA_HINT in system:
            try:
                return json.loads(system.split(_SCHEMA_HINT, 1)[1].strip())
            except json.JSONDecodeError:
                return None
        return None

    def _vectors(self, texts: list[str], dims: int | None) -> list[list[float]]:
        return [hash_embed(t, dims or 8) for t in texts]

    # ------------------------------------------------------------------ OpenAI family
    def _openai(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        path = u.path
        if method == "GET" and path.endswith("/models"):
            return SimResponse.json({"object": "list", "data": [{"id": "sim-chat-1", "object": "model"},
                                                                {"id": "sim-embed-1", "object": "model"}]})
        if path.endswith("/embeddings"):
            texts = body.get("input")
            texts = [texts] if isinstance(texts, str) else list(texts or [])
            vecs = self._vectors(texts, body.get("dimensions"))
            return SimResponse.json({"object": "list", "model": body.get("model"), "usage": {"prompt_tokens": sum(len(t) // 4 + 1 for t in texts)},
                                     "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)]})
        if not path.endswith("/chat/completions") and not path.endswith(str(body.get("_chat_path", "/chat"))):
            return self._error(404, f"unknown path {path}")
        if not isinstance(body.get("messages"), list) or not body.get("model"):
            return self._error(400, "model and messages are required")
        p = Parsed(model=str(body["model"]), stream=bool(body.get("stream")),
                   include_usage=bool((body.get("stream_options") or {}).get("include_usage")))
        for m in body["messages"]:
            content = m.get("content") or ""
            if m.get("role") in ("system", "developer"):
                p.system = (p.system + "\n" + content).strip()
            else:
                p.messages.append({"role": m.get("role", "user"), "content": content})
        p.tool_result_last = bool(body["messages"]) and body["messages"][-1].get("role") == "tool"
        rf = body.get("response_format") or {}
        if rf.get("type") == "json_schema":
            p.schema = (rf.get("json_schema") or {}).get("schema")
        elif isinstance(body.get("structured_outputs"), dict):
            p.schema = body["structured_outputs"].get("json")
        elif rf.get("type") == "json_object":
            p.schema = self._schema_from_instruction(p.system) or {"type": "object"}
        if body.get("tool_choice") != "none":
            p.tools = [{"name": t["function"]["name"], "parameters": t["function"].get("parameters")} for t in body.get("tools") or []]
        text, calls, finish = self.reply(p)
        tin, tout = self.tokens(p, text)
        usage = {"prompt_tokens": tin, "completion_tokens": tout, "total_tokens": tin + tout}
        tool_calls = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}}
                      for c in calls]
        if not p.stream:
            msg: dict[str, Any] = {"role": "assistant", "content": text or None}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            return SimResponse.json({"id": "chatcmpl-sim", "object": "chat.completion", "model": p.model, "usage": usage,
                                     "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if calls else "stop"}]})
        chunks = [b": keep-alive\n\n"]

        def sse(obj: Any) -> bytes:
            return f"data: {json.dumps(obj)}\n\n".encode()

        for piece in self.pieces(text):
            chunks.append(sse({"object": "chat.completion.chunk", "model": p.model,
                               "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}))
        for i, tc in enumerate(tool_calls):
            chunks.append(sse({"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": i, "id": tc["id"], "type": "function", "function": tc["function"]}]}, "finish_reason": None}]}))
        chunks.append(sse({"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {},
                                                                         "finish_reason": "tool_calls" if calls else "stop"}]}))
        if p.include_usage:
            chunks.append(sse({"object": "chat.completion.chunk", "choices": [], "usage": usage}))
        chunks.append(b"data: [DONE]\n\n")
        return SimResponse(headers={"content-type": "text/event-stream"}, chunks=chunks)

    # ------------------------------------------------------------------ Anthropic
    def _anthropic(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        if method == "GET" and u.path.endswith("/v1/models"):
            rows = [{"type": "model", "id": "claude-opus-5-5", "display_name": "Claude Opus 5.5", "created_at": "2026-01-01T00:00:00Z",
                     "max_input_tokens": 1000000, "max_tokens": 128000}]
            return SimResponse.json({"data": rows, "has_more": False, "first_id": rows[0]["id"], "last_id": rows[0]["id"]})
        if not u.path.endswith("/v1/messages"):
            return self._error(404, f"unknown path {u.path}")
        for banned in ("temperature", "top_p", "top_k"):
            if banned in body:
                return self._error(400, f"{banned} is not supported on this API version")
        if (body.get("tool_choice") or {}).get("type") in ("any", "tool"):
            return self._error(400, 'tool_choice: type "tool" and "any" are not supported for this model.')
        if (body.get("thinking") or {}).get("type") in ("disabled", "enabled"):
            return self._error(400, "thinking cannot be configured this way on this model")
        if not body.get("model") or not body.get("max_tokens") or not isinstance(body.get("messages"), list):
            return self._error(400, "model, max_tokens and messages are required")
        system = body.get("system") or ""
        if isinstance(system, list):
            system = "\n".join(b.get("text", "") for b in system)
        p = Parsed(system=system, model=str(body["model"]), stream=bool(body.get("stream")))
        for m in body["messages"]:
            c = m.get("content")
            if isinstance(c, list):
                p.tool_result_last = any(b.get("type") == "tool_result" for b in c)
                c = "\n".join(str(b.get("text") or b.get("content") or "") for b in c)
            else:
                p.tool_result_last = False
            p.messages.append({"role": m.get("role", "user"), "content": c or ""})
        fmt = (body.get("output_config") or {}).get("format") or {}
        if fmt.get("type") == "json_schema":
            p.schema = fmt.get("schema")
        p.tools = [{"name": t["name"], "parameters": t.get("input_schema")} for t in body.get("tools") or []]
        text, calls, _ = self.reply(p)
        tin, tout = self.tokens(p, text)
        content: list[dict[str, Any]] = [{"type": "text", "text": text}] if text or not calls else []
        content += [{"type": "tool_use", "id": "toolu_sim_1", "name": c["name"], "input": c["arguments"]} for c in calls]
        stop = "tool_use" if calls else "end_turn"
        usage = {"input_tokens": tin, "output_tokens": tout, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        message = {"id": "msg_sim_1", "type": "message", "role": "assistant", "model": p.model, "content": content,
                   "stop_reason": stop, "stop_sequence": None, "usage": usage}
        if not p.stream:
            return SimResponse.json(message)

        def ev(name: str, data: dict[str, Any]) -> bytes:
            return f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n".encode()

        chunks = [ev("message_start", {"message": {**message, "content": [], "stop_reason": None,
                                                    "usage": {**usage, "output_tokens": 0}}}), ev("ping", {})]
        for i, block in enumerate(content):
            if block["type"] == "text":
                chunks.append(ev("content_block_start", {"index": i, "content_block": {"type": "text", "text": ""}}))
                for piece in self.pieces(block["text"]):
                    chunks.append(ev("content_block_delta", {"index": i, "delta": {"type": "text_delta", "text": piece}}))
            else:
                chunks.append(ev("content_block_start", {"index": i, "content_block": {**block, "input": {}}}))
                chunks.append(ev("content_block_delta", {"index": i, "delta": {"type": "input_json_delta",
                                                                              "partial_json": json.dumps(block["input"])}}))
            chunks.append(ev("content_block_stop", {"index": i}))
        chunks.append(ev("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": tout}}))
        chunks.append(ev("message_stop", {}))
        return SimResponse(headers={"content-type": "text/event-stream"}, chunks=chunks)

    # ------------------------------------------------------------------ Gemini / Vertex
    def _gemini(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        path = u.path
        if method == "GET" and path.endswith("/models"):
            return SimResponse.json({"models": [{"name": "models/sim-gemini-1", "displayName": "Sim Gemini", "inputTokenLimit": 1000000,
                                                 "outputTokenLimit": 8192, "supportedGenerationMethods": ["generateContent"]}]})
        if path.endswith(":embedContent"):
            text = "".join(pt.get("text", "") for pt in (body.get("content") or {}).get("parts") or [])
            dims = (body.get("embedContentConfig") or {}).get("outputDimensionality")
            return SimResponse.json({"embedding": {"values": self._vectors([text], dims)[0]}})
        if path.endswith(":predict"):
            texts = [i.get("content", "") for i in body.get("instances") or []]
            dims = (body.get("parameters") or {}).get("outputDimensionality")
            return SimResponse.json({"predictions": [{"embeddings": {"values": v}} for v in self._vectors(texts, dims)]})
        if not (path.endswith(":generateContent") or path.endswith(":streamGenerateContent")):
            return self._error(404, f"unknown path {path}")
        if not isinstance(body.get("contents"), list):
            return self._error(400, "contents is required")
        p = Parsed(system="\n".join(pt.get("text", "") for pt in (body.get("systemInstruction") or {}).get("parts") or []),
                   stream=path.endswith(":streamGenerateContent"), model=path.rsplit("/", 1)[-1].split(":")[0])
        for c in body["contents"]:
            parts = c.get("parts") or []
            p.tool_result_last = any("functionResponse" in pt for pt in parts)
            p.messages.append({"role": c.get("role", "user"), "content": "".join(pt.get("text", "") for pt in parts)})
        gen = body.get("generationConfig") or {}
        p.schema = ((gen.get("responseFormat") or {}).get("text") or {}).get("schema") or gen.get("responseSchema") \
            or gen.get("responseJsonSchema")
        if ((body.get("toolConfig") or {}).get("functionCallingConfig") or {}).get("mode") != "NONE":
            for t in body.get("tools") or []:
                p.tools += [{"name": d["name"], "parameters": d.get("parameters")} for d in t.get("functionDeclarations") or []]
        text, calls, _ = self.reply(p)
        tin, tout = self.tokens(p, text)
        usage = {"promptTokenCount": tin, "candidatesTokenCount": tout, "totalTokenCount": tin + tout}

        def cand(parts: list[dict[str, Any]], finish: str | None) -> dict[str, Any]:
            c: dict[str, Any] = {"content": {"role": "model", "parts": parts}, "index": 0}
            if finish:
                c["finishReason"] = finish
            return c

        call_parts = [{"functionCall": {"id": c["id"], "name": c["name"], "args": c["arguments"]}} for c in calls]
        if not p.stream:
            return SimResponse.json({"candidates": [cand(([{"text": text}] if text else []) + call_parts, "STOP")],
                                     "usageMetadata": usage, "modelVersion": p.model})
        pieces = self.pieces(text)
        chunks = [f"data: {json.dumps({'candidates': [cand([{'text': piece}], None)]})}\n\n".encode() for piece in pieces]
        chunks.append(f"data: {json.dumps({'candidates': [cand(call_parts, 'STOP')], 'usageMetadata': usage})}\n\n".encode())
        return SimResponse(headers={"content-type": "text/event-stream"}, chunks=chunks)

    # ------------------------------------------------------------------ Bedrock
    def _bedrock(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        path = u.path
        if method == "GET" and path.endswith("/foundation-models"):
            return SimResponse.json({"modelSummaries": [{"modelId": "sim.model-v1:0", "modelName": "Sim model", "providerName": "Sim"}]})
        if path.endswith("/invoke"):
            return SimResponse.json({"embedding": self._vectors([body.get("inputText", "")], body.get("dimensions"))[0],
                                     "inputTextTokenCount": len(body.get("inputText", "")) // 4 + 1})
        if not (path.endswith("/converse") or path.endswith("/converse-stream")):
            return self._error(404, f"unknown path {path}")
        if not isinstance(body.get("messages"), list):
            return self._error(400, "messages is required")
        p = Parsed(system="\n".join(s.get("text", "") for s in body.get("system") or []), stream=path.endswith("/converse-stream"))
        for m in body["messages"]:
            blocks = m.get("content") or []
            p.tool_result_last = any("toolResult" in b for b in blocks)
            p.messages.append({"role": m.get("role", "user"), "content": "".join(b.get("text", "") for b in blocks)})
        js = ((((body.get("outputConfig") or {}).get("textFormat") or {}).get("structure") or {}).get("jsonSchema") or {}).get("schema")
        if isinstance(js, str):
            p.schema = json.loads(js)
        for t in (body.get("toolConfig") or {}).get("tools") or []:
            spec = t.get("toolSpec") or {}
            p.tools.append({"name": spec.get("name"), "parameters": (spec.get("inputSchema") or {}).get("json")})
        text, calls, _ = self.reply(p)
        tin, tout = self.tokens(p, text)
        usage = {"inputTokens": tin, "outputTokens": tout, "totalTokens": tin + tout}
        stop = "tool_use" if calls else "end_turn"
        if not p.stream:
            blocks = ([{"text": text}] if text else []) + [
                {"toolUse": {"toolUseId": c["id"], "name": c["name"], "input": c["arguments"]}} for c in calls]
            return SimResponse.json({"output": {"message": {"role": "assistant", "content": blocks}}, "stopReason": stop, "usage": usage})
        chunks = [encode_event("messageStart", {"role": "assistant"})]
        for piece in self.pieces(text):
            chunks.append(encode_event("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": piece}}))
        for i, c in enumerate(calls, start=1):
            chunks.append(encode_event("contentBlockStart", {"contentBlockIndex": i, "start": {"toolUse": {"toolUseId": c["id"], "name": c["name"]}}}))
            chunks.append(encode_event("contentBlockDelta", {"contentBlockIndex": i, "delta": {"toolUse": {"input": json.dumps(c["arguments"])}}}))
            chunks.append(encode_event("contentBlockStop", {"contentBlockIndex": i}))
        chunks.append(encode_event("messageStop", {"stopReason": stop}))
        chunks.append(encode_event("metadata", {"usage": usage}))
        # split one frame across two network chunks so the decoder's buffering is exercised
        first = chunks[1] if len(chunks) > 1 else b""
        if len(first) > 12:
            chunks[1:2] = [first[:7], first[7:]]
        return SimResponse(headers={"content-type": "application/vnd.amazon.eventstream"}, chunks=chunks)

    # ------------------------------------------------------------------ Cohere
    def _cohere(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        if u.path.endswith("/v2/embed"):
            return SimResponse.json({"embeddings": {"float": self._vectors(list(body.get("texts") or []), None)}})
        if not u.path.endswith("/v2/chat"):
            return self._error(404, f"unknown path {u.path}")
        if not isinstance(body.get("messages"), list) or not body.get("model"):
            return self._error(400, "model and messages are required")
        if body.get("tools") and body.get("response_format"):
            return self._error(400, "response_format cannot be combined with tools")
        p = Parsed(stream=bool(body.get("stream")), model=str(body["model"]))
        for m in body["messages"]:
            if m.get("role") == "system":
                p.system = (p.system + "\n" + (m.get("content") or "")).strip()
            else:
                p.messages.append({"role": m.get("role", "user"), "content": m.get("content") or ""})
        p.tool_result_last = bool(body["messages"]) and body["messages"][-1].get("role") == "tool"
        p.schema = (body.get("response_format") or {}).get("json_schema")
        p.tools = [{"name": t["function"]["name"], "parameters": t["function"].get("parameters")} for t in body.get("tools") or []]
        text, calls, _ = self.reply(p)
        tin, tout = self.tokens(p, text)
        usage = {"tokens": {"input_tokens": tin, "output_tokens": tout}}
        tool_calls = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}} for c in calls]
        finish = "TOOL_CALL" if calls else "COMPLETE"
        if not p.stream:
            msg: dict[str, Any] = {"role": "assistant", "content": [{"type": "text", "text": text}] if text else []}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            return SimResponse.json({"id": "sim", "message": msg, "finish_reason": finish, "usage": usage})

        def ev(name: str, data: dict[str, Any]) -> bytes:
            return f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n".encode()

        chunks = [ev("message-start", {"delta": {"message": {"role": "assistant"}}})]
        for piece in self.pieces(text):
            chunks.append(ev("content-delta", {"index": 0, "delta": {"message": {"content": {"text": piece}}}}))
        for i, tc in enumerate(tool_calls):
            chunks.append(ev("tool-call-start", {"index": i, "delta": {"message": {"tool_calls": {
                "id": tc["id"], "type": "function", "function": {"name": tc["function"]["name"], "arguments": ""}}}}}))
            chunks.append(ev("tool-call-delta", {"index": i, "delta": {"message": {"tool_calls": {"function": {"arguments": tc["function"]["arguments"]}}}}}))
            chunks.append(ev("tool-call-end", {"index": i}))
        chunks.append(ev("message-end", {"delta": {"finish_reason": finish, "usage": usage}}))
        return SimResponse(headers={"content-type": "text/event-stream"}, chunks=chunks)

    # ------------------------------------------------------------------ Ollama (native)
    def _ollama(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        if method == "GET" and u.path.endswith("/api/tags"):
            return SimResponse.json({"models": [{"name": "sim-local:latest", "model": "sim-local:latest", "size": 1}]})
        if u.path.endswith("/api/embed"):
            texts = body.get("input")
            texts = [texts] if isinstance(texts, str) else list(texts or [])
            return SimResponse.json({"embeddings": self._vectors(texts, None), "prompt_eval_count": sum(len(t) // 4 + 1 for t in texts)})
        if not u.path.endswith("/api/chat"):
            return self._error(404, f"unknown path {u.path}")
        if not isinstance(body.get("messages"), list) or not body.get("model"):
            return self._error(400, "model and messages are required")
        p = Parsed(stream=bool(body.get("stream")), model=str(body["model"]))
        for m in body["messages"]:
            if m.get("role") == "system":
                p.system = (p.system + "\n" + (m.get("content") or "")).strip()
            else:
                p.messages.append({"role": m.get("role", "user"), "content": m.get("content") or ""})
        p.tool_result_last = bool(body["messages"]) and body["messages"][-1].get("role") == "tool"
        if isinstance(body.get("format"), dict):
            p.schema = body["format"]
        p.tools = [{"name": t["function"]["name"], "parameters": t["function"].get("parameters")} for t in body.get("tools") or []]
        text, calls, _ = self.reply(p)
        tin, tout = self.tokens(p, text)
        tool_calls = [{"function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls]
        done = {"model": p.model, "done": True, "done_reason": "stop", "prompt_eval_count": tin, "eval_count": tout}
        if not p.stream:
            msg: dict[str, Any] = {"role": "assistant", "content": text}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            return SimResponse.json({**done, "message": msg})
        chunks = [(json.dumps({"model": p.model, "message": {"role": "assistant", "content": piece}, "done": False}) + "\n").encode()
                  for piece in self.pieces(text)]
        chunks.append((json.dumps({**done, "message": {"role": "assistant", "content": "", **({"tool_calls": tool_calls} if tool_calls else {})}}) + "\n").encode())
        return SimResponse(headers={"content-type": "application/x-ndjson"}, chunks=chunks)

    # ------------------------------------------------------------------ custom REST mapping / example
    def _plain(self, prompt: str) -> Parsed:
        p = Parsed(messages=[{"role": "user", "content": prompt}])
        p.schema = self._schema_from_instruction(prompt.split("\n\nuser:")[0]) if _SCHEMA_HINT in prompt else None
        return p

    def _rest(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        if method == "GET" and u.path.endswith("/models"):
            return SimResponse.json({"items": [{"name": "sim-rest-1"}]})
        if u.path.endswith("/embed"):
            return SimResponse.json({"data": self._vectors(list(body.get("texts") or []), None)})
        if not u.path.endswith("/generate") or "input" not in body:
            return self._error(400, "expected POST /generate with an 'input' field")
        p = self._plain(str(body["input"]))
        text, _, _ = self.reply(p)
        tin, tout = self.tokens(p, text)
        return SimResponse.json({"output": {"text": text}, "usage": {"in": tin, "out": tout}})

    def _example(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        if method == "GET" and u.path.endswith("/v1/models"):
            return SimResponse.json({"models": ["sim-example-1"]})
        if not u.path.endswith("/v1/complete") or "prompt" not in body:
            return self._error(400, "expected POST /v1/complete with a 'prompt' field")
        p = self._plain(str(body["prompt"]))
        text, _, _ = self.reply(p)
        tin, tout = self.tokens(p, text)
        return SimResponse.json({"completion": text, "tokens": {"in": tin, "out": tout}})

    def _builtin(self, method: str, u: httpx.URL, body: dict[str, Any], headers: dict[str, str]) -> SimResponse:
        return self._error(404, "the built-in engine makes no network calls")

    # ------------------------------------------------------------------ transports
    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            try:
                r = self.handle(request.method, str(request.url), dict(request.headers), request.content)
            except SimTimeout as e:
                raise httpx.ReadTimeout("simulated timeout", request=request) from e
            if r.chunks is not None:
                return httpx.Response(r.status, headers=r.headers, stream=_Chunks(r.chunks))
            return httpx.Response(r.status, headers=r.headers, content=r.body)

        return httpx.MockTransport(handler)

    def transport2(self) -> httpx2.MockTransport:
        def handler(request: httpx2.Request) -> httpx2.Response:
            try:
                r = self.handle(request.method, str(request.url), dict(request.headers), request.content)
            except SimTimeout as e:
                raise httpx2.ReadTimeout("simulated timeout", request=request) from e
            return httpx2.Response(r.status, headers=r.headers, content=r.content())

        return httpx2.MockTransport(handler)


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]):
        self._chunks = chunks

    async def __aiter__(self):  # type: ignore[no-untyped-def]
        for c in self._chunks:
            if c == b"\x00<<cut>>":
                raise httpx.ReadError("simulated connection loss")
            yield c


# ============================================================================================ contract

REST_MAPPING = {"path": "/generate", "request": {"model": "{{model}}", "input": "{{prompt}}", "limit": "{{max_tokens}}"},
                "text": "output.text", "input_tokens": "usage.in", "output_tokens": "usage.out",
                "embed": {"path": "/embed", "request": {"texts": "{{texts}}"}, "vectors": "data"},
                "models": {"path": "/models", "list": "items", "id": "name"}}
SCHEMA = {"type": "object", "properties": {"label": {"type": "string", "enum": ["interview", "rejection"]},
                                           "confidence": {"type": "number"}},
          "required": ["label", "confidence"], "additionalProperties": False}
TOOL = ToolSpec(name="lookup_fact", description="Look up one verified fact",
                parameters={"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"],
                            "additionalProperties": False})
PUBLIC_IP = ["93.184.216.34"]  # documentation address: nothing is ever sent to it by these tests


def sample_config(kind: str, **over: Any) -> ProviderConfig:
    """A plausible configuration for a provider kind, pointing at a public-looking host that the
    contract resolver maps to a fixed address (no DNS query, no connection)."""
    base: dict[str, Any] = {"name": f"contract-{kind}", "kind": kind, "endpoint": f"https://{kind.replace('_', '-')}.provider.test",
                            "credential": "test-credential-not-real", "model": "sim-chat-1", "embedding_model": "sim-embed-1",
                            "privacy": "public_cloud", "destination_approved": True, "timeout_s": 5.0,
                            "price_in_per_mtok": 1.0, "price_out_per_mtok": 2.0}
    if kind == "azure_openai":
        base.update(deployment="sim-deploy", auth_type="api_key")
    if kind == "bedrock":
        base.update(region="us-east-1", model="sim.model-v1:0")
    if kind == "vertex":
        base.update(region="us-central1", extra={"project": "sim-project"}, auth_type="oauth")
    if kind == "gemini":
        base.update(auth_type="api_key")
    if kind == "anthropic":
        base.update(model="claude-opus-5-5", auth_type="api_key")
    if kind == "rest":
        base.update(extra={"mapping": REST_MAPPING})
    if kind in ("ollama", "ollama_openai", "lmstudio", "vllm"):
        base.update(privacy="local", endpoint="http://model-host.internal.test:11434" + ("" if kind == "ollama" else "/v1"),
                    auth_type="none", credential=None)
    if kind == "builtin":
        base.update(endpoint=None, privacy="local", credential=None, auth_type="none")
    base.update(over)
    return ProviderConfig(**base)


def contract_resolver(host: str) -> list[str]:
    return ["10.20.30.40"] if host.endswith(".internal.test") else PUBLIC_IP


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


async def run_contract(kind: str, *, simulator: WireSimulator | None = None, cfg: ProviderConfig | None = None) -> list[Check]:
    """Run the adapter contract for one provider kind. Returns one :class:`Check` per assertion."""
    cls = ADAPTERS[kind]
    caps = cls.capabilities
    out: list[Check] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        out.append(Check(name, bool(ok), detail if not ok else ""))

    def make(sim: WireSimulator, config: ProviderConfig | None = None, *, local_only: bool = False):  # type: ignore[no-untyped-def]
        c = config or cfg or sample_config(kind)
        policy = policy_for(c, local_only=local_only, resolver=contract_resolver)
        return c, build_adapter(c, policy, inner=sim.transport(), inner2=sim.transport2())

    async def done(adapter: Any) -> None:
        closer = getattr(adapter, "aclose", None)
        if closer is not None:
            await closer()
        await adapter.client.aclose()

    sim = simulator or WireSimulator(kind, require_auth=sample_config(kind).credential is not None)
    hello = GenerateRequest(messages=[Message(role="user", content="Say hello.")], system="Be brief.", max_tokens=64)

    if caps.generate:
        c, a = make(sim)
        try:
            res = await a.generate(hello)
            check("generate.text", res.text == DEFAULT_TEXT, repr(res.text))
            check("generate.finish", res.finish_reason == "stop", res.finish_reason)
            check("generate.usage", res.usage.input_tokens > 0 and res.usage.output_tokens > 0 and not res.usage.estimated,
                  str(res.usage))
            check("generate.cost_is_estimate", res.cost > 0 and res.cost_estimated, str(res.cost))
            check("generate.provider_named", res.provider == c.name)
            sent = sim.requests[-1]
            check("credential.not_in_url", (c.credential or "\x00") not in sent["path"] + sent["query"])
            if c.credential:
                check("credential.sent_in_header", any(c.credential in v for v in sent["headers"].values()))
        except ProviderError as e:
            check("generate.text", False, str(e))
        finally:
            await done(a)

    if caps.generate and caps.stream:
        c, a = make(sim)
        try:
            text, kinds = "", []
            async for ev in a.stream(hello):
                kinds.append(ev.type)
                text += ev.text if ev.type == "text" else ""
            check("stream.text", text == DEFAULT_TEXT, repr(text))
            check("stream.incremental", kinds.count("text") > 1, str(kinds))
            check("stream.ends_with_usage_and_end", kinds[-2:] == ["usage", "end"], str(kinds[-3:]))
        except ProviderError as e:
            check("stream.text", False, str(e))
        finally:
            await done(a)

    if caps.structured_output:
        c, a = make(sim)
        try:
            res = await a.generate(GenerateRequest(messages=[Message(role="user", content="Classify this reply.")],
                                                   json_schema=SCHEMA, schema_name="classification", max_tokens=64))
            check("structured.parsed", isinstance(res.structured, dict) and res.structured.get("label") in SCHEMA["properties"]["label"]["enum"],
                  repr(res.structured))
        except ProviderError as e:
            check("structured.parsed", False, str(e))
        finally:
            await done(a)

    if caps.tool_calls:
        c, a = make(sim)
        try:
            req = GenerateRequest(messages=[Message(role="user", content="Which fact covers Azure?")], tools=[TOOL], max_tokens=64)
            res = await a.generate(req)
            ok = len(res.tool_calls) == 1 and res.tool_calls[0].name == "lookup_fact" and "topic" in res.tool_calls[0].arguments
            check("tools.call_returned", ok, repr(res.tool_calls))
            check("tools.finish", res.finish_reason == "tool_calls", res.finish_reason)
            if ok:
                tc = res.tool_calls[0]
                follow = GenerateRequest(messages=[*req.messages, Message(role="assistant", tool_calls=[tc]),
                                                   Message(role="tool", tool_call_id=tc.id, name=tc.name, content='{"fact": "verified"}')],
                                         tools=[TOOL], max_tokens=64)
                res2 = await a.generate(follow)
                check("tools.result_round_trip", res2.text == DEFAULT_TEXT and not res2.tool_calls, repr(res2.text))
            if caps.stream:
                calls = [ev.tool_call async for ev in a.stream(req) if ev.type == "tool_call"]
                check("tools.stream_call", len(calls) == 1 and calls[0] is not None and calls[0].name == "lookup_fact"
                      and "topic" in calls[0].arguments, repr(calls))
        except ProviderError as e:
            check("tools.call_returned", False, str(e))
        finally:
            await done(a)

    if caps.embeddings:
        c, a = make(sim)
        try:
            emb = await a.embed(["cloud operations", "incident management"])
            check("embeddings.shape", len(emb.vectors) == 2 and len(emb.vectors[0]) == len(emb.vectors[1]) > 0
                  and all(isinstance(x, (int, float)) for x in emb.vectors[0]), str([len(v) for v in emb.vectors]))
        except ProviderError as e:
            check("embeddings.shape", False, str(e))
        finally:
            await done(a)

    if caps.model_discovery:
        # Bedrock lists models on its control plane, which only takes SigV4 credentials
        c, a = make(sim, sample_config(kind, auth_type="sigv4", credential="AKIDEXAMPLE:not-a-real-secret",
                                       # a client is bound to its configured origins, so discovery is declared too
                                       extra={"control_endpoint": "https://bedrock.provider.test"})
                    if kind == "bedrock" and cfg is None else None)
        try:
            models = await a.list_models()
            check("models.listed", len(models) >= 1 and all(m.id for m in models), str(models))
            health = await a.health()
            check("health.ok", health.get("ok") is True, str(health))
        except ProviderError as e:
            check("models.listed", False, str(e))
        finally:
            await done(a)

    if kind != "builtin" and (caps.generate or caps.embeddings):
        async def call(adapter: Any) -> Any:
            return await (adapter.generate(hello) if caps.generate else adapter.embed(["x"]))

        for fault, expect, retryable in (("auth", "auth", False), ("rate_limit", "rate_limit", True),
                                         ("outage", "unavailable", True), ("timeout", "timeout", True),
                                         ("bad_json", "bad_output", False)):
            _c, a = make(WireSimulator(kind, fault=fault))
            try:
                await call(a)
                check(f"errors.{fault}", False, "no error raised")
            except ProviderError as e:
                check(f"errors.{fault}", e.kind == expect and e.retryable is retryable, f"{e.kind} retryable={e.retryable}")
                if fault == "rate_limit":
                    check("errors.rate_limit.retry_after", e.retry_after_s == 1.0, str(e.retry_after_s))
            finally:
                await done(a)

        # the egress boundary: under local-only mode a public destination is refused before any request
        probe = WireSimulator(kind)
        config = cfg or sample_config(kind)
        c, a = make(probe, config, local_only=True)
        try:
            await call(a)
            check("egress.local_only", config.is_local, "a public destination was reached in local-only mode")
        except ProviderError as e:
            check("egress.local_only", e.kind == "blocked" and not probe.requests and not config.is_local,
                  f"{e.kind}, requests={len(probe.requests)}")
        finally:
            await done(a)
        if config.is_local:
            check("egress.local_provider_reaches_private_address", len(probe.requests) == 1)
            # a provider declared local must not reach a public address
            mis = sample_config(kind, endpoint="https://looks-local.provider.test" + ("" if kind == "ollama" else "/v1"))
            probe2 = WireSimulator(kind)
            _c, a = make(probe2, mis)
            try:
                await call(a)
                check("egress.declared_local_is_public", False, "public address reached by a 'local' provider")
            except ProviderError as e:
                check("egress.declared_local_is_public", e.kind == "blocked" and not probe2.requests, e.kind)
            finally:
                await done(a)
        else:
            # and a cloud provider can never be pointed at a private address (SSRF)
            ssrf = sample_config(kind, endpoint="http://db.internal.test:5432")
            if kind in ("bedrock", "vertex"):
                ssrf.endpoint = "http://db.internal.test:5432"
            probe3 = WireSimulator(kind)
            _c, a = make(probe3, ssrf)
            try:
                await call(a)
                check("egress.private_address_refused", False, "a private address was reached")
            except ProviderError as e:
                check("egress.private_address_refused", e.kind == "blocked" and not probe3.requests, e.kind)
            finally:
                await done(a)
    return out


__all__ = ["Check", "EgressPolicy", "SimResponse", "WireSimulator", "contract_resolver", "run_contract", "sample_config"]
