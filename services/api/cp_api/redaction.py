"""Redaction of secrets and personal data before anything is logged, traced or stored as run history."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections import OrderedDict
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
    # "my API key is ...", "password: ...", "token=...": the value is kept only when it cannot be a credential
    # (shorter than 12 characters or without a digit, as in "the token is unavailable")
    ("stated_secret", re.compile(
        r"(?i)\b((?:api[ _-]?key|secret(?:[ _-]key)?|access[ _-]?token|token|password|passwd|passphrase|credential)s?\b"
        r"\s*(?:is|was|=|:)\s*[\"'`]?)(?=[^\s\"'`,;<>]*\d)[^\s\"'`,;<>]{12,}")),
]
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?<![\w.])(\+?\d[\d\s().-]{8,}\d)(?![\w.])")

MAX_STRING = 400


# ----------------------------------------------------------------------------- values this process knows are secret
# A credential has no shape the patterns above could rely on (an Azure OpenAI or Deepgram key is plain hex, an
# app password is whatever the user chose). So every value stored in the vault through this process, or decrypted
# by it for use, is remembered as a keyed fingerprint - never as the value - and masked wherever it turns up
# again: in a provider's error message that echoes the key, in a question the user pasted it into, in a log line.
_MASK_KEY = secrets.token_bytes(32)  # per process; a fingerprint means nothing outside it
_KNOWN: OrderedDict[bytes, int] = OrderedDict()  # fingerprint -> length of the value
_KNOWN_LENGTHS: frozenset[int] = frozenset()
MAX_KNOWN = 4096
MIN_KNOWN_LENGTH = 12  # shorter values would also mask ordinary words
_CANDIDATE = re.compile(r"[^\s\"'`<>()\[\]{},;]{12,}")


def _fingerprint(value: str) -> bytes:
    return hmac.new(_MASK_KEY, value.encode("utf-8", "replace"), hashlib.sha256).digest()


def remember_secret(value: str | None) -> None:
    """Mask this value from now on wherever text is redacted. Values with white space are left to the patterns
    (a PEM key is matched by its armour); values shorter than twelve characters are not remembered."""
    global _KNOWN_LENGTHS
    v = (value or "").strip()
    if len(v) < MIN_KNOWN_LENGTH or any(c.isspace() for c in v):
        return
    fp = _fingerprint(v)
    _KNOWN[fp] = len(v)
    _KNOWN.move_to_end(fp)
    while len(_KNOWN) > MAX_KNOWN:
        _KNOWN.popitem(last=False)
    _KNOWN_LENGTHS = frozenset(_KNOWN.values())


def _known_span(token: str) -> tuple[int, int] | None:
    """Where a remembered value sits inside one run of non-space characters: the whole run, the run without the
    punctuation that ends a sentence, or what follows the last ``=`` / ``:`` (``key=VALUE``, ``x-api-key:VALUE``)."""
    end = len(token.rstrip(".:!?"))
    starts = {0}
    for sep in "=:":
        cut = token.rfind(sep, 0, end)
        if cut >= 0:
            starts.add(cut + 1)
    for start in sorted(starts):
        for stop in (len(token), end):
            if stop - start in _KNOWN_LENGTHS and _fingerprint(token[start:stop]) in _KNOWN:
                return start, stop
    return None


def _mask_known(text: str) -> str:
    if not _KNOWN_LENGTHS:
        return text

    def sub(match: re.Match[str]) -> str:
        token = match.group(0)
        span = _known_span(token)
        return token if span is None else token[:span[0]] + "[REDACTED:stored_secret]" + token[span[1]:]

    return _CANDIDATE.sub(sub, text)


def redact_text(text: str, *, pii: bool = True, limit: int | None = MAX_STRING) -> str:
    out = _mask_known(text)
    for name, pat in PATTERNS:
        if name == "conn_string":
            out = pat.sub(r"\1:[REDACTED]@", out)
        elif name == "stated_secret":
            out = pat.sub(r"\1[REDACTED:stated_secret]", out)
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
