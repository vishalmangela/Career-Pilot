"""Authenticated server-sent events: "something changed" notifications for the signed-in user.

Events carry identifiers only, never content - the client re-reads the affected record through the normal,
authorised API. A stream is bound to the session that opened it: the session is re-checked while the stream
is open, and the stream ends when it is revoked or expires. Streams also end after a fixed lifetime so that
clients reconnect and authenticate again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable

import redis.asyncio as aioredis
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..config import get_settings
from ..core import utcnow
from ..db import session_scope
from ..deps import COOKIE
from ..domain import identity
from ..errors import RateLimited, Unauthorized
from ..telemetry import log

router = APIRouter(tags=["realtime"])

MAX_STREAMS_PER_USER = 6
RECHECK_S = 30.0
_open: Counter[str] = Counter()


async def _session(request: Request) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]:
    """Authenticate without holding a database connection for the life of the stream."""
    raw = ""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
    elif request.cookies.get(COOKIE):
        raw = request.cookies[COOKIE]
    if not raw:
        raise Unauthorized("authentication required")
    async with session_scope() as db:
        resolved = await identity.resolve_session(db, raw)
    if resolved is None:
        raise Unauthorized("session is invalid or has expired")
    sess, user, _role = resolved
    return sess.tenant_id, user.id, sess.id, raw


def frame(event: str, data: dict | None = None, event_id: str | None = None) -> str:
    out = [f"event: {event}"]
    if event_id:
        out.append(f"id: {event_id}")
    out.append("data: " + json.dumps(data or {}, separators=(",", ":")))
    return "\n".join(out) + "\n\n"


async def event_stream(tenant_id: uuid.UUID, user_id: uuid.UUID, still_valid: Callable[[], Awaitable[bool]],
                       disconnected: Callable[[], Awaitable[bool]], *, max_seconds: float, heartbeat_s: float,
                       recheck_s: float) -> AsyncIterator[str]:
    """Yield SSE frames for one user until the client leaves, the session ends or the lifetime is reached."""
    s = get_settings()
    client = aioredis.from_url(s.redis_url, decode_responses=True, socket_connect_timeout=2)
    pubsub = client.pubsub()
    started = last_beat = last_check = time.monotonic()
    try:
        await pubsub.subscribe(f"cp:events:{tenant_id}:{user_id}")
        yield "retry: 3000\n\n" + frame("ready", {"at": utcnow().isoformat(), "reconnect_after_s": int(max_seconds)})
        while True:
            now = time.monotonic()
            if now - started >= max_seconds:
                yield frame("reconnect", {"reason": "lifetime"})
                return
            with contextlib.suppress(Exception):
                if await disconnected():
                    return
            if now - last_check >= recheck_s:
                last_check = now
                if not await still_valid():
                    yield frame("closed", {"reason": "session_ended"})
                    return
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=min(1.0, heartbeat_s))
            if msg and msg.get("type") == "message":
                try:
                    data = json.loads(msg["data"])
                except (TypeError, ValueError):
                    continue
                yield frame(str(data.get("topic") or "change"), data, str(data.get("id") or "") or None)
                last_beat = time.monotonic()
            elif time.monotonic() - last_beat >= heartbeat_s:
                last_beat = time.monotonic()
                yield ": keep-alive\n\n"
    except (aioredis.RedisError, OSError) as e:
        log.warning("realtime.redis_unavailable", error=type(e).__name__)
        yield frame("reconnect", {"reason": "unavailable"})
    finally:
        with contextlib.suppress(Exception):
            await pubsub.aclose()
        with contextlib.suppress(Exception):
            await client.aclose()


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    """Subscribe to change notifications for the signed-in user (``text/event-stream``)."""
    tenant_id, user_id, session_id, raw = await _session(request)
    key = f"{tenant_id}:{user_id}"
    if _open[key] >= MAX_STREAMS_PER_USER:
        raise RateLimited("too many open event streams for this account", detail={"limit": MAX_STREAMS_PER_USER})
    s = get_settings()

    async def still_valid() -> bool:
        try:
            async with session_scope() as db:
                resolved = await identity.resolve_session(db, raw)
        except Exception:  # noqa: BLE001 - if the session cannot be checked, the stream ends (fail closed)
            return False
        return resolved is not None and resolved[0].id == session_id

    async def body() -> AsyncIterator[str]:
        _open[key] += 1
        try:
            async for chunk in event_stream(tenant_id, user_id, still_valid, request.is_disconnected,
                                            max_seconds=s.sse_max_seconds, heartbeat_s=s.sse_heartbeat_s,
                                            recheck_s=RECHECK_S):
                yield chunk
        except asyncio.CancelledError:
            raise
        finally:
            _open[key] -= 1
            if _open[key] <= 0:
                _open.pop(key, None)

    return StreamingResponse(body(), media_type="text/event-stream", headers={
        "cache-control": "no-store", "x-accel-buffering": "no", "connection": "keep-alive"})
