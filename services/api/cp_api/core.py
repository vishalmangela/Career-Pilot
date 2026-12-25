"""Request context, audit trail, encrypted storage, secrets, outbox and notifications.

These are the cross-cutting primitives every domain module builds on.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cp_contracts import ROLE_RANK, Role
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from . import models as m
from .config import get_settings
from .errors import AppError, Forbidden, NotFound, Unprocessable
from .redaction import redact, remember_secret
from .security import canonical_json, decrypt_bytes, decrypt_str, encrypt_bytes, encrypt_str

_last_now = datetime.min.replace(tzinfo=UTC)


def utcnow() -> datetime:
    """Current UTC time, strictly increasing within this process. The operating system clock can return the
    same value twice in a row; records written one after the other must still sort in the order written."""
    global _last_now
    now = datetime.now(UTC)
    if now <= _last_now:
        now = _last_now + timedelta(microseconds=1)
    _last_now = now
    return now


def new_correlation_id() -> str:
    return uuid.uuid4().hex


@dataclass
class Ctx:
    """Everything a domain function needs to act on behalf of one user in one tenant."""

    db: AsyncSession
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    role: str = Role.MEMBER
    actor_type: str = "user"  # user | agent | policy | worker | system
    actor_id: str | None = None
    correlation_id: str = field(default_factory=new_correlation_id)
    ip: str | None = None
    session_id: uuid.UUID | None = None
    session_kind: str | None = None  # web | api | desktop (None for non-request contexts)

    @property
    def human(self) -> bool:
        """True only for a person in an interactive browser session.

        Decisions that the specification reserves for the candidate (approvals, verification, data
        destinations, deletion) check this: an API or desktop token, an agent, a policy or a worker
        cannot make them, even with the same account and role."""
        return self.actor_type == "user" and self.session_kind == "web"

    def require(self, role: Role) -> None:
        if ROLE_RANK[Role(self.role)] < ROLE_RANK[role]:
            raise Forbidden(f"requires role {role.value}")

    @property
    def actor(self) -> str:
        return f"{self.actor_type}:{self.actor_id or self.user_id}"

    def as_actor(self, actor_type: str, actor_id: str) -> Ctx:
        """Same scope, different actor (an agent or policy acting for the user). Role is never raised."""
        return Ctx(
            db=self.db, tenant_id=self.tenant_id, user_id=self.user_id, role=self.role,
            actor_type=actor_type, actor_id=actor_id, correlation_id=self.correlation_id, ip=self.ip,
        )


async def owned(ctx: Ctx, model: Any, obj_id: uuid.UUID | str, *, lock: bool = False, what: str | None = None) -> Any:
    """Load a row scoped to the caller's tenant *and* user. Anything else is a 404, never a 403,
    so that the existence of other tenants' records is not disclosed."""
    try:
        oid = obj_id if isinstance(obj_id, uuid.UUID) else uuid.UUID(str(obj_id))
    except ValueError as e:
        raise NotFound(f"{what or model.__name__} not found") from e
    stmt = select(model).where(model.id == oid, model.tenant_id == ctx.tenant_id)
    if hasattr(model, "user_id"):
        stmt = stmt.where(model.user_id == ctx.user_id)
    if lock:
        stmt = stmt.with_for_update()
    row = (await ctx.db.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise NotFound(f"{what or model.__name__} not found")
    return row


def scoped(ctx: Ctx, model: Any):
    stmt = select(model).where(model.tenant_id == ctx.tenant_id)
    if hasattr(model, "user_id"):
        stmt = stmt.where(model.user_id == ctx.user_id)
    return stmt


# ----------------------------------------------------------------------------- audit


async def audit(
    ctx: Ctx, action: str, target_type: str | None = None, target_id: Any = None, detail: dict[str, Any] | None = None
) -> None:
    """Append a hash-chained audit event in the caller's transaction."""
    db = ctx.db
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"audit:{ctx.tenant_id}"})
    last = (
        await db.execute(
            select(m.AuditEvent.seq, m.AuditEvent.hash)
            .where(m.AuditEvent.tenant_id == ctx.tenant_id)
            .order_by(m.AuditEvent.seq.desc())
            .limit(1)
        )
    ).first()
    seq = (last.seq + 1) if last else 1
    prev = last.hash if last else "0" * 64
    clean = redact(detail or {}, pii=True)
    body = canonical_json(
        {"seq": seq, "actor": ctx.actor, "action": action, "tt": target_type, "tid": str(target_id) if target_id else None,
         "detail": clean, "prev": prev}
    )
    db.add(
        m.AuditEvent(
            tenant_id=ctx.tenant_id, seq=seq, actor_type=ctx.actor_type, actor_id=str(ctx.actor_id or ctx.user_id),
            action=action, target_type=target_type, target_id=str(target_id) if target_id else None, detail=clean,
            ip=ctx.ip, correlation_id=ctx.correlation_id, prev_hash=prev,
            hash=hashlib.sha256(body.encode()).hexdigest(),
        )
    )
    await db.flush()


async def verify_audit_chain(db: AsyncSession, tenant_id: uuid.UUID) -> dict[str, Any]:
    rows = (
        await db.execute(select(m.AuditEvent).where(m.AuditEvent.tenant_id == tenant_id).order_by(m.AuditEvent.seq))
    ).scalars().all()
    prev = "0" * 64
    for r in rows:
        body = canonical_json(
            {"seq": r.seq, "actor": f"{r.actor_type}:{r.actor_id}", "action": r.action, "tt": r.target_type,
             "tid": r.target_id, "detail": r.detail, "prev": prev}
        )
        if r.prev_hash != prev or r.hash != hashlib.sha256(body.encode()).hexdigest():
            return {"ok": False, "events": len(rows), "broken_at": r.seq}
        prev = r.hash
    return {"ok": True, "events": len(rows), "broken_at": None}


# ----------------------------------------------------------------------------- notifications & outbox


async def notify(
    ctx: Ctx, kind: str, title: str, body: str = "", *, severity: str = "info", link: str | None = None,
    dedupe_key: str | None = None,
) -> None:
    stmt = pg_insert(m.Notification).values(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, kind=kind, title=title[:200], body=body, severity=severity,
        link=link, dedupe_key=dedupe_key,
    )
    if dedupe_key:
        stmt = stmt.on_conflict_do_nothing(index_elements=["tenant_id", "user_id", "dedupe_key"])
    await ctx.db.execute(stmt)


async def emit(ctx: Ctx, topic: str, payload: dict[str, Any], *, dedupe_key: str | None = None) -> None:
    """Transactional outbox: the event is committed atomically with the state change that caused it."""
    stmt = pg_insert(m.Outbox).values(
        tenant_id=ctx.tenant_id, topic=topic, correlation_id=ctx.correlation_id, dedupe_key=dedupe_key,
        payload={**payload, "tenant_id": str(ctx.tenant_id), "user_id": str(ctx.user_id)},
    )
    if dedupe_key:
        stmt = stmt.on_conflict_do_nothing(index_elements=["dedupe_key"])
    await ctx.db.execute(stmt)


async def claim_event(db: AsyncSession, consumer: str, event_id: uuid.UUID) -> bool:
    """Idempotent consumer guard. Returns False when this consumer already handled the event."""
    res = await db.execute(
        pg_insert(m.ProcessedEvent).values(consumer=consumer, event_id=event_id).on_conflict_do_nothing()
    )
    return bool(res.rowcount)


async def once(ctx: Ctx, effect_key: str, kind: str) -> tuple[bool, m.EffectLedger]:
    """Claim an external side effect. ``(True, row)`` means the caller owns it and must finish it;
    ``(False, row)`` means it was already started or completed elsewhere — never repeat it."""
    res = await ctx.db.execute(
        pg_insert(m.EffectLedger)
        .values(tenant_id=ctx.tenant_id, effect_key=effect_key, kind=kind)
        .on_conflict_do_nothing(index_elements=["tenant_id", "effect_key"])
    )
    row = (
        await ctx.db.execute(
            select(m.EffectLedger)
            .where(m.EffectLedger.tenant_id == ctx.tenant_id, m.EffectLedger.effect_key == effect_key)
            .with_for_update()
        )
    ).scalar_one()
    return bool(res.rowcount), row


# ----------------------------------------------------------------------------- storage (private, encrypted)

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(name: str, default: str = "file") -> str:
    name = os.path.basename(name.replace("\\", "/")).strip().strip(".")
    name = _SAFE.sub("_", name)[:180]
    return name or default


class Storage:
    """Private filesystem store. Objects are encrypted with a per-tenant key (AES-256-GCM)."""

    def __init__(self, root: Path | None = None):
        self.root = (root or get_settings().storage_dir).resolve()

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise AppError("invalid storage key")
        return p

    def put(self, tenant_id: uuid.UUID, user_id: uuid.UUID, data: bytes) -> str:
        key = f"{tenant_id}/{user_id}/{uuid.uuid4().hex}.bin"
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(encrypt_bytes(data, purpose="storage", context=str(tenant_id), aad=key.encode()))
        os.replace(tmp, p)
        return key

    def get(self, tenant_id: uuid.UUID, key: str) -> bytes:
        if not key.startswith(f"{tenant_id}/"):
            raise NotFound("document not found")
        p = self._path(key)
        if not p.exists():
            raise NotFound("document content missing")
        return decrypt_bytes(p.read_bytes(), purpose="storage", context=str(tenant_id), aad=key.encode())

    def delete(self, tenant_id: uuid.UUID, key: str) -> None:
        if key.startswith(f"{tenant_id}/"):
            p = self._path(key)
            if p.exists():
                p.unlink()

    def purge_user(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> int:
        d = self._path(f"{tenant_id}/{user_id}")
        n = 0
        if d.exists():
            for f in d.glob("*"):
                f.unlink()
                n += 1
            d.rmdir()
        return n

    def usage_bytes(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> int:
        d = self._path(f"{tenant_id}/{user_id}")
        return sum(f.stat().st_size for f in d.glob("*")) if d.exists() else 0


def storage() -> Storage:
    return Storage()


# ----------------------------------------------------------------------------- secrets


RESERVED_SECRET_PREFIXES = ("mail:", "sso:", "system:")


def secret_purpose(name: str) -> str:
    """What a secret may be used for. Mailbox credentials are written by the mail module under a
    reserved name and can only ever be handed to that user's mail connection."""
    return "mail" if name.startswith("mail:") else "reserved" if name.startswith(RESERVED_SECRET_PREFIXES) else "provider"


def tenant_env_prefix(tenant_id: uuid.UUID) -> str:
    return f"CP_SECRET_T{tenant_id.hex.upper()}_"


def env_secret_allowed(name: str, tenant_id: uuid.UUID) -> bool:
    """Environment variables are shared by every tenant of the process, so a reference must be bound to
    the tenant by name unless the operator declared the installation single-account."""
    if not name.startswith("CP_SECRET_"):
        return False
    return name.startswith(tenant_env_prefix(tenant_id)) or get_settings().secret_env_shared


def secret_file_path(tenant_id: uuid.UUID, locator: str) -> Path | None:
    """A file-backed secret lives in the tenant's own directory and nowhere else.

    The locator is a bare file name: anything with a directory part or a traversal is refused."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", locator or ""):
        return None
    root = (get_settings().data_dir / "secrets" / str(tenant_id)).resolve()
    p = (root / locator).resolve()
    return p if p.parent == root else None


async def put_secret(ctx: Ctx, name: str, *, value: str | None = None, env: str | None = None,
                     file: str | None = None) -> m.SecretReference:
    """Create or rotate a secret reference. Exactly one of value/env/file."""
    ctx.require(Role.ADMIN)
    if secret_purpose(name) != "provider":
        raise Unprocessable("this name is reserved for credentials the platform manages itself")
    if sum(x is not None for x in (value, env, file)) != 1:
        raise Unprocessable("provide exactly one of value, env or file")
    row = (
        await ctx.db.execute(scoped(ctx, m.SecretReference).where(m.SecretReference.name == name))
    ).scalar_one_or_none()
    rotated = row is not None
    if row is None:
        row = m.SecretReference(tenant_id=ctx.tenant_id, name=name, backend="vault", created_by=ctx.user_id)
        ctx.db.add(row)
    if value is not None:
        row.backend, row.locator = "vault", None
        row.ciphertext = encrypt_str(value, purpose="secret", context=str(ctx.tenant_id))
        remember_secret(value)
    elif env is not None:
        # only variables the operator provisioned for this purpose: a reference must never be able to
        # read the process's own secrets (master key, database URL, other tenants' credentials)
        if not re.fullmatch(r"CP_SECRET_[A-Z0-9_]{1,70}", env):
            raise Unprocessable("env must name a variable that starts with CP_SECRET_")
        if not env_secret_allowed(env, ctx.tenant_id):
            raise Unprocessable(
                f"this variable is not bound to this account: name it {tenant_env_prefix(ctx.tenant_id)}<NAME>, or let "
                "the operator set CP_SECRET_ENV_SHARED=true on a single-account installation")
        row.backend, row.locator, row.ciphertext = "env", env, None
    else:
        if secret_file_path(ctx.tenant_id, file or "") is None:
            raise Unprocessable("file must be the name of a file inside this account's secrets directory "
                                "(<data dir>/secrets/<account id>/)")
        row.backend, row.locator, row.ciphertext = "file", file, None
    if rotated:
        row.key_version += 1
        row.rotated_at = utcnow()
    await ctx.db.flush()
    await audit(ctx, "secret.rotate" if rotated else "secret.create", "secret_reference", row.id,
                {"name": name, "backend": row.backend})
    return row


async def resolve_secret(db: AsyncSession, tenant_id: uuid.UUID, ref_id: uuid.UUID | None, *,
                         purpose: str = "provider") -> str | None:
    """Return secret material for internal use only. Callers must never log or return it.

    ``purpose`` must match what the secret was stored for: a mailbox password is never returned to the
    model gateway, and a provider key is never returned to a mail connection."""
    if ref_id is None:
        return None
    row = (
        await db.execute(
            select(m.SecretReference).where(m.SecretReference.id == ref_id, m.SecretReference.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if row is None or secret_purpose(row.name) != purpose:
        return None
    value: str | None = None
    if row.backend == "env":
        name = row.locator or ""
        value = os.environ.get(name) if env_secret_allowed(name, tenant_id) else None
    elif row.backend == "file":
        p = secret_file_path(tenant_id, row.locator or "")
        value = await asyncio.to_thread(_read_secret_file, p) if p is not None else None
    elif row.ciphertext:
        value = decrypt_str(row.ciphertext, purpose="secret", context=str(tenant_id))
    remember_secret(value)  # from here on it is masked in anything this process logs, traces or stores as history
    return value


def _read_secret_file(p: Path) -> str | None:
    return p.read_text(encoding="utf-8").strip() if p.is_file() else None


# ----------------------------------------------------------------------------- tenant switches


async def tenant_flags(db: AsyncSession, tenant_id: uuid.UUID) -> m.Account:
    acct = (await db.execute(select(m.Account).where(m.Account.id == tenant_id))).scalar_one_or_none()
    if acct is None:
        raise NotFound("account not found")
    return acct


async def is_local_only(db: AsyncSession, tenant_id: uuid.UUID) -> bool:
    if get_settings().local_only:
        return True
    return bool((await tenant_flags(db, tenant_id)).local_only)


# ----------------------------------------------------------------------------- daily caps


async def reserve_cap(ctx: Ctx, counter_key: str, limit: int, day: Any) -> bool:
    """Atomically take one unit of a daily cap. Safe across concurrent workers: the increment and the
    limit check happen in a single statement guarded by the row's unique key."""
    if limit <= 0:
        return False
    await ctx.db.execute(
        pg_insert(m.PolicyCounter)
        .values(tenant_id=ctx.tenant_id, user_id=ctx.user_id, counter_key=counter_key, day=day, count=0)
        .on_conflict_do_nothing(index_elements=["tenant_id", "user_id", "counter_key", "day"])
    )
    res = await ctx.db.execute(
        update(m.PolicyCounter)
        .where(
            m.PolicyCounter.tenant_id == ctx.tenant_id, m.PolicyCounter.user_id == ctx.user_id,
            m.PolicyCounter.counter_key == counter_key, m.PolicyCounter.day == day, m.PolicyCounter.count < limit,
        )
        .values(count=m.PolicyCounter.count + 1)
    )
    return bool(res.rowcount)


async def release_cap(ctx: Ctx, counter_key: str, day: Any) -> None:
    await ctx.db.execute(
        update(m.PolicyCounter)
        .where(
            m.PolicyCounter.tenant_id == ctx.tenant_id, m.PolicyCounter.user_id == ctx.user_id,
            m.PolicyCounter.counter_key == counter_key, m.PolicyCounter.day == day, m.PolicyCounter.count > 0,
        )
        .values(count=m.PolicyCounter.count - 1)
    )


async def cap_used(ctx: Ctx, counter_key: str, day: Any) -> int:
    v = (
        await ctx.db.execute(
            select(m.PolicyCounter.count).where(
                m.PolicyCounter.tenant_id == ctx.tenant_id, m.PolicyCounter.user_id == ctx.user_id,
                m.PolicyCounter.counter_key == counter_key, m.PolicyCounter.day == day,
            )
        )
    ).scalar_one_or_none()
    return int(v or 0)


# ----------------------------------------------------------------------------- housekeeping


class _AccountScope:
    """``purge_expired`` scopes every table by ``tenant_id``; for accounts that column is ``id``."""

    tenant_id = m.Account.id


async def purge_expired(db: AsyncSession, tenant_id: uuid.UUID | None = None) -> dict[str, int]:
    """Retention sweep: expired sessions, expired opt-in transcripts, read notifications past retention.

    With ``tenant_id`` only that account's rows are touched and counted (the administrator's button).
    Without it every account is swept (the maintenance worker)."""
    now = utcnow()
    out: dict[str, int] = {}

    def mine(stmt: Any, model: Any) -> Any:
        return stmt if tenant_id is None else stmt.where(model.tenant_id == tenant_id)

    r = await db.execute(mine(delete(m.SessionTurn).where(m.SessionTurn.expires_at < now), m.SessionTurn))
    out["session_turns"] = r.rowcount or 0
    r = await db.execute(mine(delete(m.Session).where(m.Session.expires_at < now - timedelta(days=7)), m.Session))
    out["sessions"] = r.rowcount or 0
    r = await db.execute(mine(
        delete(m.QuotaReservation).where(m.QuotaReservation.expires_at < now, m.QuotaReservation.status == "held"),
        m.QuotaReservation))
    out["quota_reservations"] = r.rowcount or 0
    accounts = (await db.execute(mine(select(m.Account.id, m.Account.retention_days), _AccountScope))).all()
    n_audit = n_runs = n_notif = 0
    for acct_id, days in accounts:
        cutoff = now - timedelta(days=days or 730)
        n_runs += (await db.execute(
            delete(m.AgentRun).where(m.AgentRun.tenant_id == acct_id, m.AgentRun.created_at < cutoff))).rowcount or 0
        n_notif += (await db.execute(
            delete(m.Notification).where(m.Notification.tenant_id == acct_id, m.Notification.created_at < cutoff)
        )).rowcount or 0
        n_audit += (await db.execute(
            select(func.count()).select_from(m.AuditEvent).where(
                m.AuditEvent.tenant_id == acct_id, m.AuditEvent.created_at < cutoff)
        )).scalar_one()
    out.update(agent_runs=n_runs, notifications=n_notif, audit_events_past_retention=n_audit)
    return out
