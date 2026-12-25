"""Speech recognition: engine settings, destination rules, and transcription of consented audio.

Audio is processed in memory and discarded. Nothing in this module writes audio or recognised text to the
database, a file, a log line or a trace. The only record of a request is a usage row (engine, latency, status)
and a capability run with counts (milliseconds of audio, characters recognised).

Where audio may go follows the same rules as model calls:

* an engine is used only when it is enabled and, unless it is local, an administrator approved its destination;
* in local-only mode only engines declared local are used, and the network layer refuses anything else;
* an engine declared local must be on the installation's list of local servers (``CP_LOCAL_MODEL_HOSTS``);
* outside live mode (``CP_MODEL_CALLS``) only local engines and the sandbox simulator are reachable;
* fail-over tries the next permitted engine and never one that the rules above exclude.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

from cp_agents import listening
from cp_contracts import Role
from cp_gateway import speech as sp
from cp_gateway.egress import EgressPolicy, classify, guarded_client
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import models as m
from ..core import Ctx, audit, is_local_only, resolve_secret
from ..errors import Conflict, NotFound, Unprocessable
from ..telemetry import log
from . import gateway as gw
from .runs import agent_run, check_tool

PRIVACY = ("local", "private_cloud", "public_cloud")
CAPABILITY = "speech_recognition"
MAX_ENGINES = 20


class EngineIn(BaseModel):
    name: str = Field(min_length=1, max_length=120, pattern=r"^[\w .:()/-]+$")
    kind: str = Field(max_length=30)
    endpoint: str | None = Field(default=None, max_length=500)
    secret_ref_id: uuid.UUID | None = None
    region: str | None = Field(default=None, max_length=40, pattern=r"^[a-z0-9-]+$")
    model: str | None = Field(default=None, max_length=160)
    timeout_s: float = Field(default=20, ge=1, le=60)
    privacy: str = "public_cloud"
    enabled: bool = False
    priority: int = Field(default=100, ge=0, le=10_000)
    diarize: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)


class EnginePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"^[\w .:()/-]+$")
    endpoint: str | None = Field(default=None, max_length=500)
    secret_ref_id: uuid.UUID | None = None
    region: str | None = Field(default=None, max_length=40, pattern=r"^[a-z0-9-]+$")
    model: str | None = Field(default=None, max_length=160)
    timeout_s: float | None = Field(default=None, ge=1, le=60)
    privacy: str | None = None
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=0, le=10_000)
    diarize: bool | None = None
    extra: dict[str, Any] | None = None


# ----------------------------------------------------------------------------- destinations


def endpoint_of(kind: str, endpoint: str | None, region: str | None) -> str | None:
    if endpoint:
        return endpoint.rstrip("/")
    if kind == "azure_speech" and region:
        return f"https://{region}.stt.speech.microsoft.com"
    if kind == "aws_transcribe" and region:
        return f"https://transcribestreaming.{region}.amazonaws.com"
    cls = sp.SPEECH_ADAPTERS.get(kind)
    return cls.default_endpoint if cls else None


def _origin(url: str | None) -> str:
    return gw._origin(url)  # noqa: SLF001 - one definition of "origin" for every outbound destination


def _in_process(kind: str) -> bool:
    return kind == "faster_whisper"


async def _validate(data: dict[str, Any]) -> None:
    """Reject a configuration that could not be used safely. ``data`` is the complete engine."""
    _mode, sandbox, allow = gw._settings()  # noqa: SLF001
    kind = data["kind"]
    if kind not in sp.SPEECH_ADAPTERS:
        raise Unprocessable(f"unknown speech engine kind '{kind}'", detail=sorted(sp.SPEECH_ADAPTERS))
    if data["privacy"] not in PRIVACY:
        raise Unprocessable("privacy must be one of local, private_cloud, public_cloud")
    extra = data.get("extra") or {}
    if len(json.dumps(extra)) > 10_000:
        raise Unprocessable("extra is limited to 10 kB")
    secretish = gw._secretish(extra)  # noqa: SLF001
    if secretish:
        raise Unprocessable("credentials belong in a secret reference, not in the engine's extra settings", detail=secretish)
    if _in_process(kind):
        if data["privacy"] != "local" or data.get("endpoint"):
            raise Unprocessable("an in-process engine is local and has no endpoint")
        return
    url = endpoint_of(kind, data.get("endpoint"), data.get("region"))
    if not url:
        raise Unprocessable("this engine kind needs an endpoint (or a region)")
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Unprocessable("endpoint must be an http(s) URL")
    if u.username or u.password or u.query or u.fragment:
        raise Unprocessable("endpoint must be a plain URL without credentials, query string or fragment")
    is_sandbox = _origin(url) in sandbox
    if kind == "sandbox" and not is_sandbox:
        raise Unprocessable("the sandbox engine can only point at this installation's sandbox service")
    where, _ = await asyncio.to_thread(classify, u.hostname, EgressPolicy(allow_private=True, allow_hosts=allow))
    if data["privacy"] == "local":
        if where in ("public", "mixed"):
            raise Unprocessable("this endpoint resolves to a public address, so it cannot be declared local")
        if not is_sandbox and _origin(url) not in gw._local_origins():  # noqa: SLF001
            raise Unprocessable("this host and port are not on the installation's list of local servers (CP_LOCAL_MODEL_HOSTS)",
                                detail={"origin": _origin(url)})
    else:
        if u.scheme != "https" and not is_sandbox and u.hostname.lower() not in allow:
            raise Unprocessable("an engine that is not local must use https")
        if where in ("local", "mixed") and not is_sandbox and u.hostname.lower() not in allow:
            raise Unprocessable("this endpoint resolves to a private address; declare the engine local or use its public endpoint")


def _policy(row: m.SpeechEngine, *, local_only: bool) -> EgressPolicy | None:
    """Network policy of one engine's client: bound to its own origin; private addresses only when permitted."""
    if _in_process(row.kind):
        return None
    _mode, sandbox, allow = gw._settings()  # noqa: SLF001
    url = endpoint_of(row.kind, row.endpoint, row.region) or ""
    origin = _origin(url)
    is_local = row.privacy == "local"
    host = (urlsplit(url).hostname or "").lower()
    private_ok = origin in sandbox or (is_local and origin in gw._local_origins())  # noqa: SLF001
    return EgressPolicy(local_only=local_only, allow_private=private_ok, require_local=is_local and origin not in sandbox,
                        allow_hosts=set(allow) | ({host} if origin in sandbox else set()), purpose=f"stt:{row.name}",
                        only_origins={origin})


def exclusion(row: m.SpeechEngine, *, local_only: bool) -> str | None:
    """Why this engine may not be used right now, or None."""
    mode, sandbox, _allow = gw._settings()  # noqa: SLF001
    if row.kind not in sp.SPEECH_ADAPTERS:
        return "unknown_kind"
    if not row.enabled:
        return "disabled"
    is_local = row.privacy == "local"
    origin = _origin(endpoint_of(row.kind, row.endpoint, row.region))
    is_sandbox = bool(origin) and origin in sandbox
    if local_only and not is_local:
        return "local_only"
    if is_local and not _in_process(row.kind) and not is_sandbox and origin not in gw._local_origins():  # noqa: SLF001
        return "local_host_not_allowed"
    if not is_local and not row.data_destination_approved:
        return "destination_not_approved"
    if mode == "disabled" and not is_local:
        return "external_calls_disabled"
    if mode == "sandbox" and not is_local and not is_sandbox:
        return "paid_calls_disabled"
    return None


def evidence_label(row: m.SpeechEngine) -> str:
    _mode, sandbox, _allow = gw._settings()  # noqa: SLF001
    if _origin(endpoint_of(row.kind, row.endpoint, row.region)) in sandbox:
        return "sandbox"
    return "local" if row.privacy == "local" else "live"


# ----------------------------------------------------------------------------- settings


def view(row: m.SpeechEngine, *, local_only: bool = False) -> dict[str, Any]:
    cls = sp.SPEECH_ADAPTERS.get(row.kind)
    return {"id": str(row.id), "name": row.name, "kind": row.kind, "label": cls.label if cls else row.kind,
            "endpoint": row.endpoint, "effective_endpoint": endpoint_of(row.kind, row.endpoint, row.region),
            "has_credential": row.secret_ref_id is not None, "secret_ref_id": str(row.secret_ref_id) if row.secret_ref_id else None,
            "region": row.region, "model": row.model, "timeout_s": row.timeout_s, "privacy": row.privacy,
            "data_destination_approved": row.data_destination_approved, "enabled": row.enabled, "priority": row.priority,
            "diarize": row.diarize, "extra": row.extra, "last_health": row.last_health,
            "capabilities": sp.asdict(cls.capabilities) if cls else {}, "usable": exclusion(row, local_only=local_only) is None,
            "not_usable_because": exclusion(row, local_only=local_only), "evidence": evidence_label(row), "live_verified": False}


async def _rows(ctx: Ctx) -> list[m.SpeechEngine]:
    return list((await ctx.db.execute(select(m.SpeechEngine).where(m.SpeechEngine.tenant_id == ctx.tenant_id)
                                      .order_by(m.SpeechEngine.priority, m.SpeechEngine.name))).scalars())


async def _row(ctx: Ctx, engine_id: uuid.UUID | str, *, lock: bool = False) -> m.SpeechEngine:
    try:
        eid = uuid.UUID(str(engine_id))
    except ValueError as e:
        raise NotFound("speech engine not found") from e
    stmt = select(m.SpeechEngine).where(m.SpeechEngine.id == eid, m.SpeechEngine.tenant_id == ctx.tenant_id)
    row = (await ctx.db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if row is None:
        raise NotFound("speech engine not found")
    return row


async def list_engines(ctx: Ctx) -> dict[str, Any]:
    local_only = await is_local_only(ctx.db, ctx.tenant_id)
    rows = await _rows(ctx)
    return {"engines": [view(r, local_only=local_only) for r in rows], "local_only": local_only,
            "usable": [r.name for r in rows if exclusion(r, local_only=local_only) is None],
            "fallback": "Typing or pasting the question always works and needs no speech engine."}


async def create_engine(ctx: Ctx, body: EngineIn) -> dict[str, Any]:
    ctx.require(Role.ADMIN)
    data = body.model_dump()
    await _validate(data)
    await gw._check_secret(ctx, body.secret_ref_id)  # noqa: SLF001 - only a provider credential may be attached
    existing = await _rows(ctx)
    if len(existing) >= MAX_ENGINES:
        raise Conflict(f"at most {MAX_ENGINES} speech engines per account")
    if any(r.name.lower() == body.name.lower() for r in existing):
        raise Conflict("a speech engine with this name already exists", code="duplicate_name")
    row = m.SpeechEngine(tenant_id=ctx.tenant_id, **data)
    ctx.db.add(row)
    await ctx.db.flush()
    await audit(ctx, "speech_engine.created", "speech_engine", row.id, {"name": row.name, "kind": row.kind, "privacy": row.privacy})
    return view(row, local_only=await is_local_only(ctx.db, ctx.tenant_id))


async def update_engine(ctx: Ctx, engine_id: uuid.UUID | str, body: EnginePatch) -> dict[str, Any]:
    ctx.require(Role.ADMIN)
    row = await _row(ctx, engine_id, lock=True)
    change = body.model_dump(exclude_unset=True)
    before = (endpoint_of(row.kind, row.endpoint, row.region), row.privacy)
    merged = {c: getattr(row, c) for c in ("name", "kind", "endpoint", "region", "model", "privacy", "extra")} | change
    await _validate(merged)
    if "secret_ref_id" in change:
        await gw._check_secret(ctx, change["secret_ref_id"])  # noqa: SLF001
    for k, v in change.items():
        setattr(row, k, v)
    if (endpoint_of(row.kind, row.endpoint, row.region), row.privacy) != before:
        row.data_destination_approved = False  # approval is for one destination: a new one needs a new decision
        row.last_health = {}
    await ctx.db.flush()
    await audit(ctx, "speech_engine.updated", "speech_engine", row.id, {"fields": sorted(change)})
    return view(row, local_only=await is_local_only(ctx.db, ctx.tenant_id))


async def delete_engine(ctx: Ctx, engine_id: uuid.UUID | str) -> None:
    ctx.require(Role.ADMIN)
    row = await _row(ctx, engine_id, lock=True)
    await audit(ctx, "speech_engine.deleted", "speech_engine", row.id, {"name": row.name})
    await ctx.db.delete(row)


async def approve_destination(ctx: Ctx, engine_id: uuid.UUID | str, approved: bool) -> dict[str, Any]:
    """A person with the admin role decides that audio may be sent to this engine's destination."""
    ctx.require(Role.ADMIN)
    if not ctx.human:
        raise Unprocessable("a destination is approved by a signed-in administrator, not by an API token")
    row = await _row(ctx, engine_id, lock=True)
    row.data_destination_approved = approved
    await audit(ctx, "speech_engine.destination_approved" if approved else "speech_engine.destination_revoked", "speech_engine", row.id,
                {"endpoint": endpoint_of(row.kind, row.endpoint, row.region), "privacy": row.privacy})
    return view(row, local_only=await is_local_only(ctx.db, ctx.tenant_id))


# ----------------------------------------------------------------------------- recognition


async def _adapter(ctx: Ctx, row: m.SpeechEngine, *, local_only: bool) -> tuple[sp.SpeechAdapter, Any]:
    cred = await resolve_secret(ctx.db, ctx.tenant_id, row.secret_ref_id)
    cfg = sp.SpeechConfig(name=row.name, kind=row.kind, endpoint=endpoint_of(row.kind, row.endpoint, row.region), credential=cred,
                          region=row.region, model=row.model, timeout_s=row.timeout_s, privacy=row.privacy, extra=dict(row.extra or {}))
    policy = _policy(row, local_only=local_only)
    client = guarded_client(policy, timeout=row.timeout_s) if policy is not None else None
    return sp.build(cfg, client), client  # type: ignore[arg-type]


def _usage(ctx: Ctx, row: m.SpeechEngine, *, status: str, latency_ms: float) -> None:
    ctx.db.add(m.Usage(tenant_id=ctx.tenant_id, user_id=ctx.user_id, provider_id=None, provider_name=row.name, agent_key=CAPABILITY,
                       model=row.model or row.kind, operation="transcribe", tokens_in=0, tokens_out=0, cost=0.0, cost_estimated=True,
                       latency_ms=int(latency_ms), status=status, correlation_id=ctx.correlation_id))


async def recognise(ctx: Ctx, audio: sp.Audio, *, language: str = "en-IN", only: str | None = None) -> dict[str, Any]:
    """Transcribe one utterance with the first permitted engine that answers.

    Returns ``{"transcribed": bool, "text", "engine", "evidence", "attempts", "excluded", ...}``. It never raises for an
    engine failure: with no usable engine the caller falls back to typed input."""
    local_only = await is_local_only(ctx.db, ctx.tenant_id)
    rows = await _rows(ctx)
    excluded = [{"engine": r.name, "reason": why} for r in rows if (why := exclusion(r, local_only=local_only))]
    candidates = [r for r in rows if exclusion(r, local_only=local_only) is None and only in (None, str(r.id), r.name)]
    out: dict[str, Any] = {"transcribed": False, "text": "", "engine": None, "evidence": None, "attempts": [], "excluded": excluded,
                           "audio_ms": audio.duration_ms, "interim": [], "segments": [], "corrections": []}
    if not candidates:
        out["reason"] = "local_only" if local_only and any(e["reason"] == "local_only" for e in excluded) else "no_engine_available"
        return out
    async with agent_run(ctx, CAPABILITY, input={"audio_ms": audio.duration_ms, "language": language}) as run:
        check_tool(CAPABILITY, "speech.transcribe")
        for row in candidates:
            t0 = time.perf_counter()
            client = None
            try:
                adapter, client = await _adapter(ctx, row, local_only=local_only)
                tr = await sp.timed(adapter, audio, language=language, hints=listening.TECH_TERMS[:60], diarize=row.diarize)
            except sp.SpeechError as e:
                ms = (time.perf_counter() - t0) * 1000.0
                out["attempts"].append({"engine": row.name, "ok": False, "error": e.kind, "latency_ms": round(ms, 1)})
                _usage(ctx, row, status=e.kind[:16], latency_ms=ms)
                log.warning("speech.engine_failed", engine=row.name, kind=row.kind, error=e.kind)
                continue
            finally:
                if client is not None:
                    await client.aclose()
            text, corrections = listening.correct_vocabulary(tr.text)
            out["attempts"].append({"engine": row.name, "ok": True, "latency_ms": tr.latency_ms})
            _usage(ctx, row, status="ok", latency_ms=tr.latency_ms)
            out.update(transcribed=True, text=text, raw_text=tr.text, engine=row.name, kind=row.kind, evidence=evidence_label(row),
                       recognised=tr.recognised, latency_ms=tr.latency_ms, corrections=corrections, confidence=tr.confidence,
                       interim=[listening.correct_vocabulary(t)[0] for t in tr.interim],
                       segments=[{"start_ms": s.start_ms, "end_ms": s.end_ms, "speaker": s.speaker, "text": s.text} for s in tr.segments],
                       speakers=sorted({s.speaker for s in tr.segments if s.speaker}),
                       failed_over=len(out["attempts"]) > 1)
            break
        else:
            out["reason"] = "all_engines_failed"
        run.engine = "model" if out["transcribed"] else "deterministic"
        run.provider_name = out["engine"]
        run.decision = (f"transcribed by {out['engine']}" if out["transcribed"] else "no engine answered; typed input remains available")
        run.output = {"audio_ms": audio.duration_ms, "chars": len(out["text"]), "attempts": len(out["attempts"]),
                      "failed_over": bool(out.get("failed_over"))}
    return out


def _probe() -> sp.Audio:
    """One second of a quiet 220 Hz tone: enough for an engine to accept and answer."""
    import math
    import struct

    rate = 16000
    return sp.Audio(struct.pack(f"<{rate}h", *(int(2500 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(rate))), rate)


async def test_engine(ctx: Ctx, engine_id: uuid.UUID | str) -> dict[str, Any]:
    """Connection check: sends a one-second tone (no speech) and records whether the engine answered."""
    ctx.require(Role.ADMIN)
    row = await _row(ctx, engine_id, lock=True)
    local_only = await is_local_only(ctx.db, ctx.tenant_id)
    why = exclusion(row, local_only=local_only)
    if why and why != "disabled":  # a disabled engine may be tested before it is switched on; other rules still hold
        result = {"ok": False, "error": why, "checked": False}
    elif not row.enabled and not (row.privacy == "local" or row.data_destination_approved):
        result = {"ok": False, "error": "destination_not_approved", "checked": False}
    else:
        t0 = time.perf_counter()
        client = None
        try:
            adapter, client = await _adapter(ctx, row, local_only=local_only)
            await adapter.transcribe(_probe(), language="en")
            result = {"ok": True, "checked": True, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1)}
        except sp.SpeechError as e:
            result = {"ok": False, "checked": True, "error": e.kind, "detail": e.detail[:200],
                      "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1)}
        finally:
            if client is not None:
                await client.aclose()
    from ..core import utcnow

    result |= {"at": utcnow().isoformat(), "evidence": evidence_label(row)}
    row.last_health = result
    await audit(ctx, "speech_engine.tested", "speech_engine", row.id, {"ok": result["ok"], "error": result.get("error")})
    return result


def catalog() -> dict[str, Any]:
    return {"kinds": sp.speech_catalog(), "privacy": list(PRIVACY),
            "languages": [{"key": k, **{f: v[f] for f in ("label", "bcp47")}} for k, v in sp.LANGUAGES.items()],
            "audio": {"format": "WAV, 16-bit PCM, mono or stereo, 8-48 kHz", "max_seconds": sp.MAX_AUDIO_S, "max_bytes": sp.MAX_AUDIO_BYTES},
            "notice": "No hosted engine has been verified against the real service from this installation. Audio and "
                      "recognised text are not stored."}
