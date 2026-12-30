"""Provider-neutral request, response and configuration types used by every adapter."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

FinishReason = Literal["stop", "length", "tool_calls", "content_filter", "refusal", "error"]
Privacy = Literal["local", "private_cloud", "public_cloud"]
ROUTES = ("cost", "quality", "latency", "privacy")


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema of the arguments


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Message:
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    estimated: bool = False  # true when the provider reported nothing and the counts were approximated


@dataclass
class GenerateRequest:
    messages: list[Message]
    system: str | None = None
    max_tokens: int = 1024
    temperature: float | None = None
    json_schema: dict[str, Any] | None = None
    schema_name: str = "result"
    tools: list[ToolSpec] = field(default_factory=list)
    tool_choice: Literal["auto", "none", "required"] = "auto"
    stop: list[str] = field(default_factory=list)
    model: str | None = None  # overrides the provider's configured model
    effort: str | None = None  # provider hint (used where the API has such a control)

    def prompt_chars(self) -> int:
        return len(self.system or "") + sum(len(m.content) for m in self.messages)


@dataclass
class GenerateResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    structured: Any = None
    finish_reason: FinishReason = "stop"
    raw_finish: str = ""
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    provider: str = ""
    latency_ms: int = 0
    cost: float = 0.0
    cost_estimated: bool = True
    attempts: list[dict[str, Any]] = field(default_factory=list)  # routing trail (provider, outcome)


@dataclass
class StreamEvent:
    type: Literal["text", "tool_call", "usage", "end", "error"]
    text: str = ""
    tool_call: ToolCall | None = None
    usage: Usage | None = None
    finish_reason: FinishReason | None = None
    provider: str = ""


@dataclass
class EmbedResult:
    vectors: list[list[float]]
    model: str = ""
    usage: Usage = field(default_factory=Usage)
    provider: str = ""


@dataclass
class ModelInfo:
    id: str
    name: str = ""
    context_window: int | None = None
    max_output: int | None = None


@dataclass(frozen=True)
class Capabilities:
    generate: bool = True
    stream: bool = True
    structured_output: bool = False
    embeddings: bool = False
    tool_calls: bool = False
    model_discovery: bool = False
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["notes"] = list(self.notes)
        return d


@dataclass
class ProviderConfig:
    name: str
    kind: str
    endpoint: str | None = None
    credential: str | None = field(default=None, repr=False)  # resolved just before a call; never persisted here
    auth_type: str = "bearer"  # bearer | api_key | none | sigv4 | oauth
    region: str | None = None
    model: str | None = None
    embedding_model: str | None = None
    deployment: str | None = None
    api_version: str | None = None
    context_window: int | None = None
    max_output_tokens: int = 1024
    temperature: float | None = 0.2
    timeout_s: float = 60.0
    rate_limit_rpm: int | None = None
    price_in_per_mtok: float | None = None
    price_out_per_mtok: float | None = None
    currency: str = "USD"
    budget_daily: float | None = None
    budget_monthly: float | None = None
    privacy: Privacy = "public_cloud"
    destination_approved: bool = False
    sensitive_approved: bool = False  # a person also allowed personal career data at this public destination
    enabled: bool = True
    priority: int = 100
    routes: list[str] = field(default_factory=list)  # empty = any route
    quality_tier: int = 2  # 1 basic .. 3 best
    latency_tier: int = 2  # 1 fastest .. 3 slowest
    extra: dict[str, Any] = field(default_factory=dict)
    id: str | None = None

    @property
    def is_local(self) -> bool:
        return self.privacy == "local"

    def price(self, tokens_in: int, tokens_out: int) -> tuple[float, bool]:
        """(cost, estimated). Cost is an estimate from configured prices, never a billing statement."""
        if self.price_in_per_mtok is None and self.price_out_per_mtok is None:
            return 0.0, True
        cost = (tokens_in * (self.price_in_per_mtok or 0.0) + tokens_out * (self.price_out_per_mtok or 0.0)) / 1_000_000
        return round(cost, 8), True


class ProviderError(Exception):
    """Normalised adapter failure.

    kind: auth | rate_limit | timeout | unavailable | bad_request | not_found | blocked | bad_output |
          unsupported | cancelled | budget | circuit_open | refusal
    """

    RETRYABLE = {"rate_limit", "timeout", "unavailable"}

    def __init__(self, kind: str, detail: str = "", *, provider: str = "", status: int | None = None,
                 retry_after_s: float | None = None):
        super().__init__(f"{provider or 'provider'}: {kind}{': ' + detail if detail else ''}")
        self.kind, self.detail, self.provider, self.status, self.retry_after_s = kind, detail, provider, status, retry_after_s

    @property
    def retryable(self) -> bool:
        return self.kind in self.RETRYABLE


def estimate_tokens(text: str) -> int:
    """Rough token count for budgeting when a provider reports none (about four characters per token)."""
    return max(1, math.ceil(len(text) / 4)) if text else 0


def parse_json_text(text: str) -> Any:
    """Parse model output that should be JSON, tolerating a fenced block or surrounding prose."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        start = min((i for i in (t.find("{"), t.find("[")) if i >= 0), default=-1)
        end = max(t.rfind("}"), t.rfind("]"))
        if start >= 0 and end > start:
            return json.loads(t[start:end + 1])
        raise


def schema_problems(schema: dict[str, Any], value: Any, path: str = "$") -> list[str]:
    """Small structural validator (type, required, properties, items, enum) for structured output."""
    out: list[str] = []
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
    if t == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            out.append(f"{path}: expected number")
    elif t == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            out.append(f"{path}: expected integer")
    elif isinstance(t, str) and t in types and not isinstance(value, types[t]):
        return [f"{path}: expected {t}"]
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{path}: not one of the allowed values")
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                out.append(f"{path}.{k}: required")
        for k, sub in (schema.get("properties") or {}).items():
            if k in value:
                out += schema_problems(sub, value[k], f"{path}.{k}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value[:200]):
            out += schema_problems(schema["items"], item, f"{path}[{i}]")
    return out
