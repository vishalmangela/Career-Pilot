"""Request dependencies: authentication, CSRF, rate limiting and serialisation helpers."""

from __future__ import annotations

import time
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import redis.asyncio as aioredis
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .core import Ctx
from .db import get_db
from .domain import identity
from .errors import Forbidden, RateLimited, Unauthorized
from .security import csrf_token
from .telemetry import correlation_var

COOKIE = "cp_session"
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

_redis: aioredis.Redis | None = None
_local_windows: dict[str, tuple[int, int]] = {}


def redis_client() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(get_settings().redis_url, decode_responses=True, socket_timeout=2,
                                   socket_connect_timeout=2)
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()
    _redis = None


async def rate_limit(key: str, limit: int, window_s: int) -> None:
    """Fixed-window limiter backed by Redis; degrades to a per-process window when Redis is unreachable."""
    bucket = int(time.time()) // window_s
    k = f"rl:{key}:{bucket}"
    try:
        r = redis_client()
        n = await r.incr(k)
        if n == 1:
            await r.expire(k, window_s + 5)
    except Exception:  # noqa: BLE001 - limiter must not take the API down
        b, n = _local_windows.get(key, (bucket, 0))
        n = n + 1 if b == bucket else 1
        _local_windows[key] = (bucket, n)
        if len(_local_windows) > 20000:
            _local_windows.clear()
    if n > limit:
        raise RateLimited("too many requests; slow down", detail={"retry_after_s": window_s})


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True
    s = get_settings()
    return origin.rstrip("/") in {s.web_origin.rstrip("/"), s.public_url.rstrip("/")}


async def get_ctx(request: Request, db: AsyncSession = Depends(get_db, scope="function")) -> Ctx:
    """Authenticate the caller. Cookie sessions need a matching CSRF header on unsafe methods; bearer
    tokens (API / desktop) do not use ambient credentials, so they are exempt."""
    raw: str | None = None
    via_cookie = False
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
    elif request.cookies.get(COOKIE):
        raw, via_cookie = request.cookies[COOKIE], True
    if not raw:
        raise Unauthorized("authentication required")
    resolved = await identity.resolve_session(db, raw)
    if resolved is None:
        raise Unauthorized("session is invalid or has expired")
    sess, user, role = resolved
    if via_cookie and request.method in UNSAFE:
        if not _origin_ok(request):
            raise Forbidden("cross-origin request refused", code="bad_origin")
        sent = request.headers.get("x-csrf-token", "")
        if not sent or not identity.constant_eq(sent, csrf_token(raw)):
            raise Forbidden("missing or invalid CSRF token", code="csrf")
    await identity.touch_session(db, sess)
    ctx = Ctx(db=db, tenant_id=sess.tenant_id, user_id=user.id, role=role, correlation_id=correlation_var.get(),
              ip=client_ip(request), session_id=sess.id, session_kind=sess.kind)
    request.state.ctx = ctx
    request.state.session = sess
    request.state.csrf_token = csrf_token(raw)
    request.state.user = user
    return ctx


# ----------------------------------------------------------------------------- serialisation

SENSITIVE_COLUMNS = {"password_hash", "mfa_secret_enc", "mfa_recovery_hashes", "token_hash",
                     "ciphertext", "answer_enc", "answers_enc", "payload_enc", "storage_key", "embedding", "tsv",
                     "lock_token"}


def jsonable(v: Any) -> Any:
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, dict):
        return {k: jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [jsonable(x) for x in v]
    return v


def row(obj: Any, *, exclude: set[str] | None = None, only: set[str] | None = None) -> dict[str, Any]:
    """Serialise an ORM row. Secret-bearing columns are never included."""
    if obj is None:
        return {}
    skip = SENSITIVE_COLUMNS | (exclude or set())
    out: dict[str, Any] = {}
    for col in obj.__table__.columns:
        if col.key in skip or (only and col.key not in only):
            continue
        out[col.key] = jsonable(getattr(obj, col.key))
    return out


def rows(items: Any, **kw: Any) -> list[dict[str, Any]]:
    return [row(i, **kw) for i in items]
