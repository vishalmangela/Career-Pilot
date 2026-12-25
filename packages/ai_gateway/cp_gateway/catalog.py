"""Registry of provider kinds: adapter class plus the facts an operator needs to configure one.

``verification`` is the evidence label of the adapter itself. Every adapter here is ``mock``: its wire
mapping was written from vendor documentation and is covered by the contract suite with fixture
transports. None has been run against the real service from this repository.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx

from .adapters.anthropic_sdk import AnthropicAdapter
from .adapters.bedrock import BedrockAdapter
from .adapters.example import ExampleAdapter
from .adapters.google import GeminiAdapter, VertexAdapter
from .adapters.openai_compat import (
    AzureOpenAIAdapter,
    DeepSeekAdapter,
    EnterpriseAdapter,
    GroqAdapter,
    HuggingFaceAdapter,
    LMStudioAdapter,
    MistralAdapter,
    OllamaOpenAIAdapter,
    OpenAIAdapter,
    OpenAICompatAdapter,
    OpenRouterAdapter,
    VllmAdapter,
)
from .adapters.others import BuiltinAdapter, CohereAdapter, OllamaAdapter, RestMappingAdapter
from .egress import EgressPolicy, guarded_client
from .sdk import Adapter
from .types import ProviderConfig

ADAPTERS: dict[str, type[Adapter]] = {a.kind: a for a in (
    OpenAIAdapter, AnthropicAdapter, GeminiAdapter, AzureOpenAIAdapter, BedrockAdapter, VertexAdapter, DeepSeekAdapter,
    MistralAdapter, GroqAdapter, OpenRouterAdapter, CohereAdapter, OllamaAdapter, OllamaOpenAIAdapter, LMStudioAdapter,
    VllmAdapter, HuggingFaceAdapter, EnterpriseAdapter, OpenAICompatAdapter, RestMappingAdapter, BuiltinAdapter,
    ExampleAdapter,
)}

_META: dict[str, dict[str, Any]] = {
    "openai": {"label": "OpenAI", "auth": ["bearer"], "privacy": "public_cloud", "needs": ["credential", "model"]},
    "anthropic": {"label": "Anthropic (Claude)", "auth": ["bearer", "api_key"], "privacy": "public_cloud",
                  "needs": ["credential"], "default_model": "claude-opus-5-5",
                  "setup": "ant auth login (browser sign-in) or an API key stored as a secret reference"},
    "gemini": {"label": "Google Gemini API", "auth": ["api_key"], "privacy": "public_cloud", "needs": ["credential", "model"]},
    "azure_openai": {"label": "Azure OpenAI", "auth": ["api_key", "oauth"], "privacy": "private_cloud",
                     "needs": ["endpoint", "credential", "deployment"]},
    "bedrock": {"label": "Amazon Bedrock", "auth": ["bearer", "sigv4"], "privacy": "private_cloud",
                "needs": ["region", "credential", "model"]},
    "vertex": {"label": "Google Vertex AI", "auth": ["oauth"], "privacy": "private_cloud",
               "needs": ["region", "credential", "model", "extra.project"]},
    "deepseek": {"label": "DeepSeek", "auth": ["bearer"], "privacy": "public_cloud", "needs": ["credential", "model"]},
    "mistral": {"label": "Mistral", "auth": ["bearer"], "privacy": "public_cloud", "needs": ["credential", "model"]},
    "groq": {"label": "Groq", "auth": ["bearer"], "privacy": "public_cloud", "needs": ["credential", "model"]},
    "openrouter": {"label": "OpenRouter", "auth": ["bearer"], "privacy": "public_cloud", "needs": ["credential", "model"]},
    "cohere": {"label": "Cohere", "auth": ["bearer"], "privacy": "public_cloud", "needs": ["credential", "model"]},
    "ollama": {"label": "Ollama (native API)", "auth": ["none"], "privacy": "local", "needs": ["model"]},
    "ollama_openai": {"label": "Ollama (OpenAI-compatible API)", "auth": ["none", "bearer"], "privacy": "local", "needs": ["model"]},
    "lmstudio": {"label": "LM Studio", "auth": ["none", "bearer"], "privacy": "local", "needs": ["model"]},
    "vllm": {"label": "vLLM", "auth": ["none", "bearer"], "privacy": "local", "needs": ["model"]},
    "huggingface": {"label": "Hugging Face Inference Providers", "auth": ["bearer"], "privacy": "public_cloud",
                    "needs": ["credential", "model"]},
    "enterprise": {"label": "Enterprise endpoint (OpenAI-compatible, custom headers)", "auth": ["bearer", "api_key", "none"],
                   "privacy": "private_cloud", "needs": ["endpoint", "model"]},
    "openai_compatible": {"label": "OpenAI-compatible endpoint", "auth": ["bearer", "none"], "privacy": "public_cloud",
                          "needs": ["endpoint", "model"]},
    "rest": {"label": "Custom REST mapping", "auth": ["bearer", "api_key", "none"], "privacy": "private_cloud",
             "needs": ["endpoint", "extra.mapping"]},
    "builtin": {"label": "Built-in local engine (embeddings)", "auth": ["none"], "privacy": "local", "needs": []},
    "example": {"label": "Example adapter (SDK reference)", "auth": ["bearer", "none"], "privacy": "private_cloud",
                "needs": ["endpoint", "model"]},
}


def catalog() -> list[dict[str, Any]]:
    out = []
    for kind, cls in ADAPTERS.items():
        meta = _META.get(kind, {})
        out.append({"kind": kind, "label": meta.get("label", kind), "default_endpoint": cls.default_endpoint,
                    "auth_types": meta.get("auth", ["bearer"]), "default_privacy": meta.get("privacy", "public_cloud"),
                    "requires": meta.get("needs", []), "default_model": meta.get("default_model"),
                    "setup": meta.get("setup"), "capabilities": cls.capabilities.as_dict(), "docs": cls.docs,
                    "verification": "local" if kind == "builtin" else "mock",
                    "live_verified": False})
    return out


def endpoint_of(cfg: ProviderConfig) -> str | None:
    """The URL an adapter would call (for classification and display); None for in-process engines."""
    if cfg.kind == "builtin":
        return None
    cls = ADAPTERS.get(cfg.kind)
    if cfg.endpoint:
        return cfg.endpoint
    if cfg.kind == "bedrock" and cfg.region:
        return f"https://bedrock-runtime.{cfg.region}.amazonaws.com"
    if cfg.kind == "vertex":
        region = cfg.region or "global"
        return "https://aiplatform.googleapis.com" if region == "global" else f"https://{region}-aiplatform.googleapis.com"
    return cls.default_endpoint if cls else None


def origin_of(url: str | None) -> str:
    """``host:port`` of a URL, lower-cased, with the scheme's default port filled in."""
    if not url:
        return ""
    u = urlsplit(url)
    return f"{(u.hostname or '').lower()}:{u.port or (443 if u.scheme == 'https' else 80)}"


def origins_of(cfg: ProviderConfig) -> list[str]:
    """Every origin the adapter for this provider can contact (inference and, for Bedrock, discovery)."""
    out = [origin_of(endpoint_of(cfg))]
    if cfg.kind == "bedrock":
        control = (cfg.extra or {}).get("control_endpoint")
        if control:
            out.append(origin_of(str(control)))
        elif not cfg.endpoint and cfg.region:
            out.append(origin_of(f"https://bedrock.{cfg.region}.amazonaws.com"))  # default model-discovery endpoint
    return [o for o in dict.fromkeys(out) if o]


def policy_for(cfg: ProviderConfig, *, local_only: bool, allow_hosts: set[str] | None = None,
               resolver: Any = None, local_origins: set[str] | None = None) -> EgressPolicy:
    """Egress policy for one provider. A provider declared ``local`` may reach private addresses and may
    reach *only* those; any other provider may never reach a private address.

    ``local_origins`` is the operator's allow-list of local model servers (``host:port``). When it is
    given, declaring a provider local opens a private address only for an origin on that list, so the
    declaration alone cannot be used to reach other services on the internal network. ``None`` means
    the caller applies no list (library use and the contract suite); the API always passes one."""
    # private access is granted only when *every* origin the adapter can contact is on the list
    permitted = cfg.is_local and (local_origins is None or all(o in local_origins for o in origins_of(cfg)))
    # the client is bound to the provider's own origins: the check runs on every URL actually requested,
    # so the allow-list decision above cannot be side-stepped by a path or mapping that names another host
    return EgressPolicy(local_only=local_only, allow_private=permitted, require_local=cfg.is_local,
                        allow_hosts=set(allow_hosts or ()), purpose=f"llm:{cfg.name}", resolver=resolver,
                        only_origins=set(origins_of(cfg)))


def build_adapter(cfg: ProviderConfig, policy: EgressPolicy, *, inner: httpx.AsyncBaseTransport | None = None,
                  inner2: Any = None) -> Adapter:
    """Create the adapter with a client that enforces ``policy``. ``inner``/``inner2`` replace the real
    network transports (httpx / httpx2) in tests."""
    cls = ADAPTERS.get(cfg.kind)
    if cls is None:
        from .types import ProviderError

        raise ProviderError("bad_request", f"unknown provider kind '{cfg.kind}'", provider=cfg.name)
    client = guarded_client(policy, timeout=cfg.timeout_s, inner=inner)
    if cls is AnthropicAdapter:
        return AnthropicAdapter(cfg, client, policy=policy, inner=inner2)
    return cls(cfg, client)
