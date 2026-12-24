"""Amazon Bedrock (Converse API).

Authentication is either a Bedrock API key (``Authorization: Bearer``) or SigV4 with operator-supplied
keys (credential format ``ACCESS_KEY_ID:SECRET_ACCESS_KEY[:SESSION_TOKEN]``). Streaming decodes the AWS
event-stream binary framing; that decoder was written from the public encoding description and is
verified against generated fixtures only. Not exercised live (label ``mock``).
"""

from __future__ import annotations

import binascii
import hashlib
import hmac
import json
import struct
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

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

STOP = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls",
        "guardrail_intervened": "content_filter", "content_filtered": "content_filter"}


def sigv4_headers(*, method: str, url: str, body: bytes, region: str, service: str, access_key: str, secret_key: str,
                  session_token: str | None = None, now: datetime | None = None,
                  extra: dict[str, str] | None = None) -> dict[str, str]:
    """AWS Signature Version 4 for a JSON request."""
    now = now or datetime.now(UTC)
    amz_date, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    parts = urlsplit(url)
    headers = {"host": parts.netloc, "x-amz-date": amz_date, "content-type": "application/json", **(extra or {})}
    if session_token:
        headers["x-amz-security-token"] = session_token
    payload_hash = hashlib.sha256(body).hexdigest()
    headers["x-amz-content-sha256"] = payload_hash
    signed = ";".join(sorted(headers))
    canonical_headers = "".join(f"{k}:{headers[k].strip()}\n" for k in sorted(headers))
    canonical_path = quote(parts.path or "/", safe="/-_.~%")
    query = "&".join(sorted(parts.query.split("&"))) if parts.query else ""
    canonical = "\n".join([method, canonical_path, query, canonical_headers, signed, payload_hash])
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])

    def h(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    key = h(h(h(h(("AWS4" + secret_key).encode(), date), region), service), "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}"
    return headers


def decode_event_stream(buffer: bytearray) -> list[tuple[dict[str, str], bytes]]:
    """Pop every complete AWS event-stream message from ``buffer``: (headers, payload) pairs."""
    out = []
    while len(buffer) >= 16:
        total, headers_len = struct.unpack(">II", buffer[:8])
        if total < 16 or total > 16 * 1024 * 1024:
            raise ValueError("invalid event-stream frame")
        if len(buffer) < total:
            break
        frame = bytes(buffer[:total])
        del buffer[:total]
        if binascii.crc32(frame[:8]) & 0xFFFFFFFF != struct.unpack(">I", frame[8:12])[0]:
            raise ValueError("event-stream prelude checksum mismatch")
        if binascii.crc32(frame[:-4]) & 0xFFFFFFFF != struct.unpack(">I", frame[-4:])[0]:
            raise ValueError("event-stream message checksum mismatch")
        headers, pos, end = {}, 12, 12 + headers_len
        while pos < end:
            n = frame[pos]
            name = frame[pos + 1:pos + 1 + n].decode()
            pos += 1 + n
            typ = frame[pos]
            pos += 1
            if typ == 7:  # string
                (ln,) = struct.unpack(">H", frame[pos:pos + 2])
                headers[name] = frame[pos + 2:pos + 2 + ln].decode()
                pos += 2 + ln
            elif typ in (0, 1):
                headers[name] = str(typ == 0)
            elif typ == 2:
                pos += 1
            elif typ == 3:
                pos += 2
            elif typ == 4:
                pos += 4
            elif typ in (5, 8):
                pos += 8
            elif typ == 6:
                (ln,) = struct.unpack(">H", frame[pos:pos + 2])
                pos += 2 + ln
            elif typ == 9:
                pos += 16
            else:
                raise ValueError("unknown event-stream header type")
        out.append((headers, frame[end:-4]))
    return out


def encode_event(event_type: str, payload: dict[str, Any]) -> bytes:
    """Build one event-stream message (used by the contract fixtures and the sandbox)."""
    def header(name: str, value: str) -> bytes:
        return bytes([len(name)]) + name.encode() + b"\x07" + struct.pack(">H", len(value)) + value.encode()

    headers = header(":event-type", event_type) + header(":content-type", "application/json") + header(":message-type", "event")
    body = json.dumps(payload).encode()
    total = 16 + len(headers) + len(body)
    prelude = struct.pack(">II", total, len(headers))
    msg = prelude + struct.pack(">I", binascii.crc32(prelude) & 0xFFFFFFFF) + headers + body
    return msg + struct.pack(">I", binascii.crc32(msg) & 0xFFFFFFFF)


class BedrockAdapter(Adapter):
    kind: ClassVar[str] = "bedrock"
    capabilities: ClassVar[Capabilities] = Capabilities(structured_output=True, embeddings=True, tool_calls=True,
                                                        model_discovery=True,
                                                        notes=("event-stream decoding is fixture-tested only",
                                                               "model discovery needs SigV4 credentials"))
    docs: ClassVar[str] = "https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html"

    @property
    def base(self) -> str:
        if self.cfg.endpoint:
            return self.cfg.endpoint.rstrip("/")
        if not self.cfg.region:
            raise ProviderError("bad_request", "an AWS region is required", provider=self.cfg.name)
        return f"https://bedrock-runtime.{self.cfg.region}.amazonaws.com"

    def _signed(self, method: str, url: str, raw: bytes, *, service: str = "bedrock",
                accept: str | None = None) -> dict[str, str]:
        extra = {"accept": accept} if accept else {}
        cred = self.cfg.credential or ""
        if self.cfg.auth_type != "sigv4":
            return {"content-type": "application/json", **extra, **({"Authorization": f"Bearer {cred}"} if cred else {})}
        parts = cred.split(":")
        if len(parts) < 2:
            raise ProviderError("auth", "SigV4 needs ACCESS_KEY_ID:SECRET_ACCESS_KEY", provider=self.cfg.name)
        return sigv4_headers(method=method, url=url, body=raw, region=self.cfg.region or "", service=service,
                             access_key=parts[0], secret_key=parts[1], session_token=parts[2] if len(parts) > 2 else None,
                             extra=extra)

    def body(self, req: GenerateRequest) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        system = req.system or ""
        for m in req.messages:
            if m.role == "system":
                system = (system + "\n\n" + m.content).strip()
            elif m.role == "tool":
                messages.append({"role": "user", "content": [{"toolResult": {
                    "toolUseId": m.tool_call_id or "", "content": [{"text": m.content}], "status": "success"}}]})
            elif m.role == "assistant" and m.tool_calls:
                blocks: list[dict[str, Any]] = [{"text": m.content}] if m.content else []
                blocks += [{"toolUse": {"toolUseId": tc.id, "name": tc.name, "input": tc.arguments}} for tc in m.tool_calls]
                messages.append({"role": "assistant", "content": blocks})
            else:
                messages.append({"role": m.role, "content": [{"text": m.content}]})
        inference: dict[str, Any] = {"maxTokens": req.max_tokens}
        temp = req.temperature if req.temperature is not None else self.cfg.temperature
        if temp is not None and not self.cfg.extra.get("omit_temperature"):
            inference["temperature"] = temp
        if req.stop:
            inference["stopSequences"] = req.stop
        body: dict[str, Any] = {"messages": messages, "inferenceConfig": inference}
        if system:
            body["system"] = [{"text": system}]
        if req.json_schema is not None:
            body["outputConfig"] = {"textFormat": {"type": "json_schema", "structure": {"jsonSchema": {
                "schema": json.dumps(req.json_schema), "name": req.schema_name[:64]}}}}
        if req.tools and req.tool_choice != "none":
            body["toolConfig"] = {
                "tools": [{"toolSpec": {"name": t.name, "description": t.description, "inputSchema": {"json": t.parameters}}}
                          for t in req.tools],
                "toolChoice": {"any": {}} if req.tool_choice == "required" else {"auto": {}}}
        return body

    def _url(self, req: GenerateRequest, op: str) -> str:
        return f"{self.base}/model/{quote(self.model(req), safe='')}/{op}"

    async def _post(self, url: str, body: dict[str, Any], **kw: Any) -> dict[str, Any]:
        raw = json.dumps(body).encode()
        try:
            r = await self.client.post(url, content=raw, headers=self._signed("POST", url, raw, **kw), timeout=self.cfg.timeout_s)
        except Exception as e:  # noqa: BLE001
            raise self.wrap(e) from e
        if r.status_code >= 400:
            raise self.fail(r)
        try:
            return r.json()
        except ValueError as e:
            raise ProviderError("bad_output", "response was not JSON", provider=self.cfg.name) from e

    async def generate(self, req: GenerateRequest) -> GenerateResult:
        t0 = time.perf_counter()
        data = await self._post(self._url(req, "converse"), self.body(req))
        try:
            blocks = data["output"]["message"]["content"]
            text = "".join(b["text"] for b in blocks if "text" in b)
            calls = [ToolCall(id=b["toolUse"]["toolUseId"], name=b["toolUse"]["name"], arguments=b["toolUse"].get("input") or {})
                     for b in blocks if "toolUse" in b]
            u = data.get("usage") or {}
            raw = data.get("stopReason") or ""
            res = GenerateResult(text=text, tool_calls=calls, raw_finish=raw, finish_reason=STOP.get(raw, "stop"),  # type: ignore[arg-type]
                                 usage=Usage(input_tokens=int(u.get("inputTokens") or 0), output_tokens=int(u.get("outputTokens") or 0)))
        except (KeyError, TypeError) as e:
            raise self.wrap(e) from e
        return self.finish(req, res, t0)

    async def stream(self, req: GenerateRequest) -> AsyncIterator[StreamEvent]:
        name, url = self.cfg.name, self._url(req, "converse-stream")
        raw = json.dumps(self.body(req)).encode()
        buffer, tools, finish, usage, chars = bytearray(), {}, "stop", None, 0
        try:
            async with self.client.stream("POST", url, content=raw, timeout=self.cfg.timeout_s,
                                          headers=self._signed("POST", url, raw, accept="application/vnd.amazon.eventstream")) as r:
                if r.status_code >= 400:
                    await r.aread()
                    raise self.fail(r)
                async for chunk in r.aiter_bytes():
                    buffer += chunk
                    for headers, payload in decode_event_stream(buffer):
                        if headers.get(":message-type") == "exception":
                            raise ProviderError("unavailable", headers.get(":exception-type", "stream error"), provider=name)
                        data = json.loads(payload or b"{}")
                        kind = headers.get(":event-type", "")
                        if kind == "contentBlockStart":
                            tu = (data.get("start") or {}).get("toolUse")
                            if tu:
                                tools[data.get("contentBlockIndex", 0)] = {"id": tu.get("toolUseId", ""), "name": tu.get("name", ""), "args": ""}
                        elif kind == "contentBlockDelta":
                            delta = data.get("delta") or {}
                            if delta.get("text"):
                                chars += len(delta["text"])
                                yield StreamEvent(type="text", text=delta["text"], provider=name)
                            if "toolUse" in delta:
                                slot = tools.setdefault(data.get("contentBlockIndex", 0), {"id": "", "name": "", "args": ""})
                                slot["args"] += delta["toolUse"].get("input") or ""
                        elif kind == "messageStop":
                            finish = STOP.get(data.get("stopReason") or "", "stop")
                        elif kind == "metadata":
                            u = data.get("usage") or {}
                            usage = Usage(input_tokens=int(u.get("inputTokens") or 0), output_tokens=int(u.get("outputTokens") or 0))
        except ProviderError:
            raise
        except Exception as e:  # noqa: BLE001
            raise self.wrap(e) from e
        for i in sorted(tools):
            try:
                args = json.loads(tools[i]["args"] or "{}")
            except json.JSONDecodeError:
                args = {"_unparsed": tools[i]["args"][:2000]}
            yield StreamEvent(type="tool_call", provider=name,
                              tool_call=ToolCall(id=tools[i]["id"] or f"call_{i}", name=tools[i]["name"], arguments=args))
        if usage is None:
            from ..types import estimate_tokens

            usage = Usage(input_tokens=estimate_tokens("x" * req.prompt_chars()), output_tokens=max(1, chars // 4), estimated=True)
        yield StreamEvent(type="usage", usage=usage, provider=name)
        yield StreamEvent(type="end", finish_reason=finish, provider=name)  # type: ignore[arg-type]

    async def embed(self, texts: list[str], *, model: str | None = None, dimensions: int | None = None) -> EmbedResult:
        m = model or self.cfg.embedding_model or "amazon.titan-embed-text-v2:0"
        vectors, tokens = [], 0
        for t in texts:
            body: dict[str, Any] = {"inputText": t, "normalize": True}
            if dimensions in (256, 512, 1024):
                body["dimensions"] = dimensions
            data = await self._post(f"{self.base}/model/{quote(m, safe='')}/invoke", body)
            try:
                vectors.append(data["embedding"])
                tokens += int(data.get("inputTextTokenCount") or 0)
            except (KeyError, TypeError) as e:
                raise self.wrap(e) from e
        return EmbedResult(vectors=vectors, model=m, provider=self.cfg.name, usage=Usage(input_tokens=tokens))

    async def list_models(self) -> list[ModelInfo]:
        if self.cfg.auth_type != "sigv4":
            raise ProviderError("unsupported", "model discovery on the control plane needs SigV4 credentials", provider=self.cfg.name)
        root = str(self.cfg.extra.get("control_endpoint") or f"https://bedrock.{self.cfg.region}.amazonaws.com").rstrip("/")
        url = f"{root}/foundation-models"
        try:
            r = await self.client.get(url, headers=self._signed("GET", url, b""), timeout=self.cfg.timeout_s)
        except Exception as e:  # noqa: BLE001
            raise self.wrap(e) from e
        if r.status_code >= 400:
            raise self.fail(r)
        return [ModelInfo(id=s["modelId"], name=s.get("modelName") or "") for s in r.json().get("modelSummaries") or []]
