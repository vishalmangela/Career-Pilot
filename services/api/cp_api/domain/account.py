"""Account settings, secret references, notifications, audit access, data export and deletion."""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from typing import Any

from cp_contracts import Role
from sqlalchemy import delete, func, select, update
from sqlalchemy import text as sql_text

from .. import models as m
from ..core import Ctx, audit, purge_expired, secret_purpose, storage, utcnow, verify_audit_chain
from ..deps import SENSITIVE_COLUMNS, jsonable, redis_client, row
from ..errors import Conflict, Forbidden, NotFound, Unauthorized, Unprocessable
from ..security import decrypt_json, verify_password

# ============================================================================================ account


def account_view(acct: m.Account) -> dict[str, Any]:
    return {"id": str(acct.id), "name": acct.name, "slug": acct.slug, "status": acct.status,
            "local_only": acct.local_only, "emergency_stop": acct.emergency_stop,
            "emergency_stop_at": acct.emergency_stop_at.isoformat() if acct.emergency_stop_at else None,
            "emergency_stop_reason": acct.emergency_stop_reason, "retention_days": acct.retention_days,
            "settings": acct.settings or {}}


async def get_account(ctx: Ctx) -> dict[str, Any]:
    from ..config import get_settings

    acct = (await ctx.db.execute(select(m.Account).where(m.Account.id == ctx.tenant_id))).scalar_one()
    view = account_view(acct)
    s = get_settings()
    view["deployment"] = {"local_only": s.local_only, "external_actions": s.external_actions, "model_calls": s.model_mode}
    view["effective_local_only"] = s.local_only or acct.local_only
    return view


async def update_account(ctx: Ctx, changes: dict[str, Any]) -> dict[str, Any]:
    ctx.require(Role.ADMIN)
    acct = (await ctx.db.execute(select(m.Account).where(m.Account.id == ctx.tenant_id).with_for_update())).scalar_one()
    done: dict[str, Any] = {}
    if changes.get("name") is not None:
        acct.name = done["name"] = str(changes["name"])[:200]
    if changes.get("local_only") is not None:
        if not ctx.human:
            raise Forbidden("only a signed-in administrator can change local-only mode")
        acct.local_only = done["local_only"] = bool(changes["local_only"])
    if changes.get("retention_days") is not None:
        days = int(changes["retention_days"])
        if not 30 <= days <= 3650:
            raise Unprocessable("retention_days must be between 30 and 3650")
        acct.retention_days = done["retention_days"] = days
    if changes.get("settings") is not None:
        merged = {**(acct.settings or {}), **changes["settings"]}
        if len(json.dumps(merged)) > 20_000:
            raise Unprocessable("settings are limited to 20 kB")
        acct.settings = merged
        done["settings"] = sorted(changes["settings"])
    await ctx.db.flush()
    if done:
        await audit(ctx, "account.updated", "account", ctx.tenant_id, done)
    await ctx.db.refresh(acct)
    return await get_account(ctx)


# ============================================================================================ secrets


def secret_view(s: m.SecretReference) -> dict[str, Any]:
    """Metadata only. Secret material is never returned by any endpoint."""
    return {"id": str(s.id), "name": s.name, "backend": s.backend,
            "locator": s.locator if s.backend in ("env", "file") else None, "key_version": s.key_version,
            "rotated_at": s.rotated_at.isoformat() if s.rotated_at else None,
            "created_at": s.created_at.isoformat() if s.created_at else None}


async def list_secrets(ctx: Ctx) -> list[dict[str, Any]]:
    ctx.require(Role.ADMIN)
    rows = (await ctx.db.execute(select(m.SecretReference).where(m.SecretReference.tenant_id == ctx.tenant_id)
                                 .order_by(m.SecretReference.name))).scalars()
    # a member's mailbox credential is theirs: other administrators do not see that it exists
    return [secret_view(s) for s in rows if secret_purpose(s.name) == "provider" or s.created_by == ctx.user_id]


async def delete_secret(ctx: Ctx, secret_id: uuid.UUID) -> None:
    ctx.require(Role.ADMIN)
    s = (await ctx.db.execute(select(m.SecretReference).where(
        m.SecretReference.id == secret_id, m.SecretReference.tenant_id == ctx.tenant_id).with_for_update())).scalar_one_or_none()
    if s is None or (secret_purpose(s.name) != "provider" and s.created_by != ctx.user_id):
        raise NotFound("secret reference not found")
    if secret_purpose(s.name) != "provider":
        raise Conflict("this credential belongs to a mail connection: disconnect the mailbox instead")
    used = (await ctx.db.execute(select(m.Provider.name).where(m.Provider.secret_ref_id == s.id))).scalars().all()
    if used:
        raise Conflict("this secret is still used by a provider", detail=list(used))
    await audit(ctx, "secret.delete", "secret_reference", s.id, {"name": s.name})
    await ctx.db.delete(s)
    await ctx.db.flush()


# ============================================================================================ notifications / audit


async def list_notifications(ctx: Ctx, *, unread: bool = False, limit: int = 50) -> dict[str, Any]:
    base = [m.Notification.tenant_id == ctx.tenant_id, m.Notification.user_id == ctx.user_id]
    stmt = select(m.Notification).where(*base)
    if unread:
        stmt = stmt.where(m.Notification.read_at.is_(None))
    items = (await ctx.db.execute(stmt.order_by(m.Notification.created_at.desc(), m.Notification.id).limit(min(limit, 200)))).scalars()
    n_unread = (await ctx.db.execute(select(func.count()).select_from(m.Notification).where(
        *base, m.Notification.read_at.is_(None)))).scalar_one()
    return {"unread": n_unread, "items": [row(n, exclude={"dedupe_key"}) for n in items]}


async def mark_read(ctx: Ctx, ids: list[uuid.UUID] | None) -> int:
    stmt = update(m.Notification).where(m.Notification.tenant_id == ctx.tenant_id, m.Notification.user_id == ctx.user_id,
                                        m.Notification.read_at.is_(None))
    if ids is not None:
        stmt = stmt.where(m.Notification.id.in_(ids))
    return (await ctx.db.execute(stmt.values(read_at=utcnow()))).rowcount or 0


async def list_audit(ctx: Ctx, *, action: str | None = None, target_type: str | None = None, limit: int = 100,
                     before_seq: int | None = None) -> list[dict[str, Any]]:
    """Admins see the tenant's trail; other members see the entries of their own actions."""
    stmt = select(m.AuditEvent).where(m.AuditEvent.tenant_id == ctx.tenant_id)
    if ctx.role not in (Role.ADMIN, Role.OWNER):
        stmt = stmt.where(m.AuditEvent.actor_id == str(ctx.user_id))
    if action:
        stmt = stmt.where(m.AuditEvent.action.like(action.replace("%", "") + "%"))
    if target_type:
        stmt = stmt.where(m.AuditEvent.target_type == target_type)
    if before_seq:
        stmt = stmt.where(m.AuditEvent.seq < before_seq)
    items = (await ctx.db.execute(stmt.order_by(m.AuditEvent.seq.desc()).limit(min(limit, 500)))).scalars()
    return [row(e) for e in items]


async def audit_integrity(ctx: Ctx) -> dict[str, Any]:
    ctx.require(Role.ADMIN)
    return await verify_audit_chain(ctx.db, ctx.tenant_id)


async def run_retention(ctx: Ctx) -> dict[str, int]:
    ctx.require(Role.ADMIN)
    out = await purge_expired(ctx.db, ctx.tenant_id)  # this account only; the worker sweeps the installation
    await audit(ctx, "retention.purged", "account", ctx.tenant_id, out)
    return out


# ============================================================================================ export / deletion

ENCRYPTED = {  # table -> (column, purpose, column whose value is the encryption context; None = the user id)
    "reusable_answers": ("answer_enc", "answers", None),
    "questionnaire_revisions": ("answers_enc", "questionnaire", "application_id"),
    "session_turns": ("payload_enc", "session_turn", "session_id"),
}
EXPORT_SKIP = {"sessions", "effect_ledger", "outbox", "consumed_events", "policy_counters", "quota_reservations"}


def _owned_tables() -> list[Any]:
    return [t for t in m.Base.metadata.sorted_tables if "user_id" in t.c and "tenant_id" in t.c]


def _child_links(known: set[str]) -> list[tuple[Any, Any, str]]:
    """(child table, fk column, parent table name) for tables that hang off an already collected table
    and carry no user_id of their own."""
    out = []
    for t in m.Base.metadata.sorted_tables:
        if t.name in known or "user_id" in t.c:
            continue
        for fk in t.foreign_keys:
            parent = fk.column.table.name
            if parent in known and fk.column.name == "id" and parent not in ("accounts", "users"):
                out.append((t, fk.parent, parent))
                break
    return out


async def collect_user_data(ctx: Ctx) -> dict[str, list[dict[str, Any]]]:
    """Every row that belongs to the caller in this tenant, keyed by table name."""
    data: dict[str, list[dict[str, Any]]] = {}
    ids: dict[str, list[Any]] = {}

    def clean(table: Any, r: Any) -> dict[str, Any]:
        d = dict(r._mapping)
        enc = ENCRYPTED.get(table.name)
        out: dict[str, Any] = {}
        for k, v in d.items():
            if enc and k == enc[0]:
                try:
                    context = str(ctx.user_id) if enc[2] is None else str(d[enc[2]])
                    out[k.removesuffix("_enc")] = decrypt_json(v, purpose=enc[1], context=context)
                except Exception:  # noqa: BLE001 - an unreadable value is reported, never silently dropped
                    out[k.removesuffix("_enc")] = "[could not be decrypted]"
            elif k in SENSITIVE_COLUMNS:
                continue
            else:
                out[k] = jsonable(v)
        return out

    for t in _owned_tables():
        if t.name in EXPORT_SKIP:
            continue
        rows_ = (await ctx.db.execute(select(t).where(t.c.tenant_id == ctx.tenant_id, t.c.user_id == ctx.user_id))).all()
        ids[t.name] = [r._mapping["id"] for r in rows_ if "id" in r._mapping]
        if rows_:
            data[t.name] = [clean(t, r) for r in rows_]
    known = {t.name for t in _owned_tables()}
    while True:
        links = _child_links(known)
        if not links:
            break
        for t, col, parent in links:
            known.add(t.name)
            parent_ids = ids.get(parent) or []
            if not parent_ids or t.name in EXPORT_SKIP:
                ids[t.name] = []
                continue
            stmt = select(t).where(col.in_(parent_ids))
            if "tenant_id" in t.c:
                stmt = stmt.where(t.c.tenant_id == ctx.tenant_id)
            rows_ = (await ctx.db.execute(stmt)).all()
            ids[t.name] = [r._mapping["id"] for r in rows_ if "id" in r._mapping]
            if rows_:
                data[t.name] = [clean(t, r) for r in rows_]
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id))).scalar_one()
    data["users"] = [row(user)]
    mems = (await ctx.db.execute(select(m.Membership).where(m.Membership.tenant_id == ctx.tenant_id,
                                                            m.Membership.user_id == ctx.user_id))).scalars()
    data["memberships"] = [row(x) for x in mems]
    events = (await ctx.db.execute(select(m.AuditEvent).where(
        m.AuditEvent.tenant_id == ctx.tenant_id, m.AuditEvent.actor_id == str(ctx.user_id)).order_by(m.AuditEvent.seq))).scalars()
    data["audit_events"] = [row(e) for e in events]
    return data


async def export_user_data(ctx: Ctx) -> tuple[bytes, dict[str, Any]]:
    """A ZIP with one JSON file per table, the stored files and a manifest with SHA-256 digests."""
    data = await collect_user_data(ctx)
    buf = io.BytesIO()
    manifest: dict[str, Any] = {"format": "careerpilot-export/1", "generated_at": utcnow().isoformat(),
                                "user_id": str(ctx.user_id), "tenant_id": str(ctx.tenant_id), "tables": {}, "files": []}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(data):
            raw = json.dumps(data[name], indent=1, sort_keys=True, default=str).encode()
            z.writestr(f"data/{name}.json", raw)
            manifest["tables"][name] = {"rows": len(data[name]), "sha256": hashlib.sha256(raw).hexdigest()}
        st = storage()
        keys = (await ctx.db.execute(sql_text(
            "SELECT id, filename, storage_key, sha256 FROM documents WHERE tenant_id = :t AND user_id = :u"),
            {"t": ctx.tenant_id, "u": ctx.user_id})).all()
        for doc_id, filename, key, sha in keys:
            try:
                content = st.get(ctx.tenant_id, key)
            except Exception:  # noqa: BLE001
                manifest["files"].append({"document_id": str(doc_id), "filename": filename, "missing": True})
                continue
            safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in (filename or "file"))[:120]
            z.writestr(f"files/{doc_id}_{safe}", content)
            manifest["files"].append({"document_id": str(doc_id), "filename": filename, "bytes": len(content),
                                      "sha256": hashlib.sha256(content).hexdigest(), "matches_record": sha in (None, hashlib.sha256(content).hexdigest())})
        z.writestr("manifest.json", json.dumps(manifest, indent=1, sort_keys=True))
    await audit(ctx, "privacy.exported", "user", ctx.user_id,
                {"tables": len(manifest["tables"]), "rows": sum(t["rows"] for t in manifest["tables"].values()),
                 "files": len(manifest["files"])})
    return buf.getvalue(), manifest


async def purge_ephemeral(tenant_id: uuid.UUID, user_id: uuid.UUID, *, whole_tenant: bool) -> int:
    """Remove what Redis holds for an erased user: interview working memory, answer caches, the active-session
    marker and rate-limit counters. They would expire on their own; erasure does not wait for that."""
    r = redis_client()
    patterns = [f"cp:*:{tenant_id}:{user_id}*", f"rl:*{user_id}*"]
    if whole_tenant:
        patterns.append(f"cp:*:{tenant_id}*")
    removed = 0
    for pattern in patterns:
        batch: list[Any] = []
        async for key in r.scan_iter(match=pattern, count=500):
            batch.append(key)
            if len(batch) >= 500:
                removed += int(await r.delete(*batch))
                batch = []
        if batch:
            removed += int(await r.delete(*batch))
    return removed


async def delete_my_account(ctx: Ctx, password: str) -> dict[str, Any]:
    """Erase the caller's data. When the caller is the only member the whole tenant is erased."""
    if not ctx.human:
        raise Forbidden("only the signed-in person can delete their account")
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id).with_for_update())).scalar_one()
    if user.password_hash and not verify_password(password, user.password_hash):
        raise Unauthorized("the password is not correct")
    members = (await ctx.db.execute(select(m.Membership).where(m.Membership.tenant_id == ctx.tenant_id))).scalars().all()
    others = [x for x in members if x.user_id != ctx.user_id]
    if others and ctx.role == Role.OWNER and not any(x.role == Role.OWNER for x in others):
        raise Conflict("transfer ownership to another member before deleting your account")
    other_tenants = (await ctx.db.execute(select(func.count()).select_from(m.Membership).where(
        m.Membership.user_id == ctx.user_id, m.Membership.tenant_id != ctx.tenant_id))).scalar_one()
    counts: dict[str, int] = {}
    for t in reversed(_owned_tables()):
        res = await ctx.db.execute(delete(t).where(t.c.tenant_id == ctx.tenant_id, t.c.user_id == ctx.user_id))
        if res.rowcount:
            counts[t.name] = res.rowcount
    files = storage().purge_user(ctx.tenant_id, ctx.user_id)
    whole_tenant = not others
    if whole_tenant:
        await ctx.db.execute(delete(m.Account).where(m.Account.id == ctx.tenant_id))  # cascades to all tenant rows
    else:
        await audit(ctx, "privacy.account_deleted", "user", ctx.user_id, {"rows": sum(counts.values()), "files": files})
    if not other_tenants:
        await ctx.db.execute(delete(m.User).where(m.User.id == ctx.user_id))
    await ctx.db.flush()
    cached = await purge_ephemeral(ctx.tenant_id, ctx.user_id, whole_tenant=whole_tenant)
    return {"deleted": True, "tenant_deleted": whole_tenant, "user_deleted": not other_tenants,
            "rows_by_table": counts, "files_removed": files, "cache_entries_removed": cached}


async def storage_usage(ctx: Ctx) -> dict[str, Any]:
    from ..config import get_settings

    used = storage().usage_bytes(ctx.tenant_id, ctx.user_id)
    quota = get_settings().user_storage_quota_mb * 1024 * 1024
    return {"used_bytes": used, "quota_bytes": quota, "used_pct": round(100 * used / quota, 2) if quota else None}


__all__ = ["account_view", "get_account", "update_account", "list_secrets", "delete_secret", "list_notifications",
           "mark_read", "list_audit", "audit_integrity", "run_retention", "collect_user_data", "export_user_data",
           "delete_my_account", "storage_usage"]
