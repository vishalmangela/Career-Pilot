"""Redaction of secrets and personal data before anything is logged, traced or stored as run history."""

from __future__ import annotations

import re
from typing import Any

SECRET_KEY_RE = re.compile(
    r"(pass(word)?|secret|token|api[-_]?key|authorization|cookie|credential|private[-_]?key|mfa|otp|answer_enc|ciphertext)",
    re.I,
)
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("aws_key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("conn_string", re.compile(r"(?i)\b([a-z][a-z0-9+]*://[^\s:/@]+):([^\s@/]+)@")),
]
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?<![\w.])(\+?\d[\d\s().-]{8,}\d)(?![\w.])")

MAX_STRING = 400


def redact_text(text: str, *, pii: bool = True, limit: int | None = MAX_STRING) -> str:
    out = text
    for name, pat in PATTERNS:
        if name == "conn_string":
            out = pat.sub(r"\1:[REDACTED]@", out)
        else:
            out = pat.sub(f"[REDACTED:{name}]", out)
    if pii:
        out = EMAIL_RE.sub("[email]", out)
        out = PHONE_RE.sub("[phone]", out)
    if limit is not None and len(out) > limit:
        out = out[:limit] + f"…[+{len(out) - limit} chars]"
    return out


def redact(value: Any, *, pii: bool = True, depth: int = 0) -> Any:
    """Recursively redact a JSON-like structure. Keys that look secret lose their values entirely."""
    if depth > 8:
        return "[depth-limit]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if SECRET_KEY_RE.search(str(k)):
                out[str(k)] = "[REDACTED]"
            else:
                out[str(k)] = redact(v, pii=pii, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        red = [redact(v, pii=pii, depth=depth + 1) for v in items[:50]]
        if len(items) > 50:
            red.append(f"[+{len(items) - 50} items]")
        return red
    if isinstance(value, str):
        return redact_text(value, pii=pii)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_text(str(value), pii=pii)


def find_secrets(text: str) -> list[str]:
    """Names of secret patterns present in ``text`` (used by the log/bundle scanners)."""
    return [name for name, pat in PATTERNS if name != "conn_string" and pat.search(text)]
