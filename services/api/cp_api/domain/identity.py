"""Accounts, users, sessions, MFA and optional OIDC single sign-on."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from datetime import timedelta
from typing import Any

import httpx
from cp_contracts import Role
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, utcnow
from ..errors import AppError, Conflict, Forbidden, NotFound, Unauthorized, Unprocessable
from ..security import (
    constant_eq,
    decrypt_str,
    encrypt_str,
    hash_password,
    new_recovery_codes,
    new_token,
    new_totp_secret,
    password_problems,
    token_hash,
    totp_step,
    totp_uri,
    verify_password,
    verify_totp,
)
from ..telemetry import log

MAX_FAILED = 8
LOCK_MINUTES = 15
SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(name: str) -> str:
    base = SLUG_RE.sub("-", name.lower()).strip("-")[:50] or "account"
    return f"{base}-{secrets.token_hex(3)}"


async def user_count(db: AsyncSession) -> int:
    return (await db.execute(select(func.count()).select_from(m.User))).scalar_one()


async def register(db: AsyncSession, *, email: str, password: str, full_name: str, account_name: str | None = None,
                   bootstrap_token: str | None = None, ip: str | None = None) -> tuple[m.User, m.Account]:
    """Create a user with their own tenant (owner role).

    Open registration can be disabled; the very first owner can then be created with the one-time
    bootstrap token from the environment."""
    s = get_settings()
    first = (await user_count(db)) == 0
    if not s.allow_registration:
        ok = bool(s.bootstrap_token) and bootstrap_token is not None and constant_eq(bootstrap_token, s.bootstrap_token)
        if not (ok and first):
            raise Forbidden("registration is disabled on this installation")
    email = email.strip().lower()
    problems = password_problems(password)
    if problems:
        raise Unprocessable("password is too weak", detail=problems)
    if (await db.execute(select(m.User.id).where(m.User.email == email))).first():
        raise Conflict("an account with this e-mail already exists")
    acct = m.Account(name=account_name or f"{full_name or email}'s workspace", slug=_slug(account_name or full_name or email),
                     retention_days=s.retention_days_default)
    user = m.User(email=email, full_name=full_name.strip(), password_hash=hash_password(password))
    db.add_all([acct, user])
    await db.flush()
    db.add(m.Membership(tenant_id=acct.id, user_id=user.id, role=Role.OWNER))
    db.add(m.Preference(tenant_id=acct.id, user_id=user.id, data={}))
    await db.flush()
    await audit(Ctx(db=db, tenant_id=acct.id, user_id=user.id, role=Role.OWNER, ip=ip), "account.register", "user",
                user.id, {"first_owner": first})
    return user, acct


async def _new_session(db: AsyncSession, user: m.User, tenant_id: uuid.UUID, *, kind: str = "web", label: str = "",
                       mfa_pending: bool = False, ip: str | None = None, user_agent: str | None = None,
                       ttl: timedelta | None = None) -> tuple[m.Session, str]:
    s = get_settings()
    raw, th = new_token()
    ttl = ttl or (timedelta(hours=s.session_ttl_hours) if kind == "web" else timedelta(days=s.api_token_ttl_days))
    sess = m.Session(tenant_id=tenant_id, user_id=user.id, token_hash=th, kind=kind, label=label[:120], mfa_pending=mfa_pending, expires_at=utcnow() + ttl, ip=ip,
                     user_agent=(user_agent or "")[:300])
    db.add(sess)
    await db.flush()
    return sess, raw


async def _default_tenant(db: AsyncSession, user_id: uuid.UUID) -> m.Membership:
    row = (
        await db.execute(select(m.Membership).where(m.Membership.user_id == user_id).order_by(m.Membership.created_at))
    ).scalars().first()
    if row is None:
        raise Forbidden("user has no account membership")
    return row


async def _auth_failed(db: AsyncSession, user: m.User, *, ip: str | None, event: str) -> None:
    """One failure path for the password, TOTP and SSO second-factor branches: counts, locks, audits."""
    user.failed_logins += 1
    locked = user.failed_logins >= MAX_FAILED
    if locked:
        user.locked_until = utcnow() + timedelta(minutes=LOCK_MINUTES)
        user.failed_logins = 0
    log.warning(event, user_id=str(user.id), locked=locked)  # who by id, never the address or what was typed
    mem = (await db.execute(select(m.Membership).where(m.Membership.user_id == user.id))).scalars().first()
    if mem:
        await audit(Ctx(db=db, tenant_id=mem.tenant_id, user_id=user.id, ip=ip), event, "user", user.id, {})
    await db.commit()


async def _second_factor_ok(db: AsyncSession, user: m.User, code: str) -> bool:
    """A TOTP code is accepted once per time step; a recovery code is consumed on use."""
    secret = decrypt_str(user.mfa_secret_enc or "", purpose="mfa", context=str(user.id))
    step = totp_step(secret, code)
    if step is not None:
        from ..deps import redis_client

        try:  # keyed on the time step, not on the submitted text: one acceptance per step, however it is typed
            fresh = await redis_client().set(f"cp:totp:{user.id}:{step}", "1", nx=True, ex=120)
        except Exception:  # noqa: BLE001 - Redis down: fail closed for replay protection
            return False
        return bool(fresh)
    return await _use_recovery(db, user, code)


async def login(db: AsyncSession, *, email: str, password: str, totp: str | None = None, ip: str | None = None,
                user_agent: str | None = None) -> tuple[m.Session, str, m.User]:
    email = email.strip().lower()
    user = (await db.execute(select(m.User).where(m.User.email == email).with_for_update())).scalar_one_or_none()
    now = utcnow()
    if user is not None and user.locked_until and user.locked_until > now:
        verify_password(password, None)  # constant-time path
        raise AppError("too many failed attempts; try again later", code="locked", status=429)
    ok = verify_password(password, user.password_hash if user else None)
    if not ok or user is None or user.status != "active":
        if user is not None:
            await _auth_failed(db, user, ip=ip, event="auth.login_failed")
        raise Unauthorized("invalid e-mail or password", code="invalid_credentials")
    mem = await _default_tenant(db, user.id)
    if user.mfa_enabled:
        if not totp:
            raise Unauthorized("a verification code is required", code="mfa_required")
        if not await _second_factor_ok(db, user, totp):
            await _auth_failed(db, user, ip=ip, event="auth.mfa_failed")
            raise Unauthorized("invalid verification code", code="mfa_invalid")
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    sess, raw = await _new_session(db, user, mem.tenant_id, kind="web", ip=ip, user_agent=user_agent)
    await audit(Ctx(db=db, tenant_id=mem.tenant_id, user_id=user.id, role=mem.role, ip=ip), "auth.login", "session",
                sess.id, {"mfa": user.mfa_enabled})
    return sess, raw, user


async def _use_recovery(db: AsyncSession, user: m.User, code: str) -> bool:
    h = token_hash(code.strip().lower())
    if h in (user.mfa_recovery_hashes or []):
        user.mfa_recovery_hashes = [x for x in user.mfa_recovery_hashes if x != h]
        return True
    return False


async def resolve_session(db: AsyncSession, raw_token: str) -> tuple[m.Session, m.User, str] | None:
    row = (
        await db.execute(
            select(m.Session, m.User, m.Membership.role)
            .join(m.User, m.User.id == m.Session.user_id)
            .join(m.Membership, (m.Membership.user_id == m.Session.user_id) & (m.Membership.tenant_id == m.Session.tenant_id))
            .where(m.Session.token_hash == token_hash(raw_token))
        )
    ).first()
    if row is None:
        return None
    sess, user, role = row
    if sess.revoked_at is not None or sess.expires_at <= utcnow() or user.status != "active" or sess.mfa_pending:
        return None
    return sess, user, role


async def touch_session(db: AsyncSession, sess: m.Session) -> None:
    now = utcnow()
    if sess.last_seen_at is None or (now - sess.last_seen_at) > timedelta(minutes=5):
        await db.execute(update(m.Session).where(m.Session.id == sess.id).values(last_seen_at=now))


async def revoke_session(ctx: Ctx, session_id: uuid.UUID) -> None:
    sess = (
        await ctx.db.execute(select(m.Session).where(m.Session.id == session_id, m.Session.user_id == ctx.user_id))
    ).scalar_one_or_none()
    if sess is None:
        raise NotFound("session not found")
    sess.revoked_at = utcnow()
    await audit(ctx, "auth.session_revoked", "session", sess.id, {"kind": sess.kind})


async def revoke_all(ctx: Ctx, *, except_id: uuid.UUID | None = None) -> int:
    stmt = update(m.Session).where(m.Session.user_id == ctx.user_id, m.Session.revoked_at.is_(None))
    if except_id:
        stmt = stmt.where(m.Session.id != except_id)
    res = await ctx.db.execute(stmt.values(revoked_at=utcnow()))
    await audit(ctx, "auth.sessions_revoked_all", "user", ctx.user_id, {"count": res.rowcount})
    return res.rowcount or 0


async def create_api_token(ctx: Ctx, label: str, kind: str = "api") -> tuple[m.Session, str]:
    if kind not in ("api", "desktop"):
        raise Unprocessable("kind must be api or desktop")
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id))).scalar_one()
    sess, raw = await _new_session(ctx.db, user, ctx.tenant_id, kind=kind, label=label, ip=ctx.ip)
    await audit(ctx, "auth.token_created", "session", sess.id, {"kind": kind, "label": label})
    return sess, raw


async def change_password(ctx: Ctx, current: str, new: str) -> None:
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id).with_for_update())).scalar_one()
    if not verify_password(current, user.password_hash):
        raise Unauthorized("current password is incorrect", code="invalid_credentials")
    problems = password_problems(new)
    if problems:
        raise Unprocessable("password is too weak", detail=problems)
    user.password_hash = hash_password(new)
    await revoke_all(ctx, except_id=ctx.session_id)
    await audit(ctx, "auth.password_changed", "user", user.id, {})


# ----------------------------------------------------------------------------- MFA


async def mfa_setup(ctx: Ctx) -> dict[str, str]:
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id).with_for_update())).scalar_one()
    if user.mfa_enabled:
        raise Conflict("MFA is already enabled")
    secret = new_totp_secret()
    user.mfa_secret_enc = encrypt_str(secret, purpose="mfa", context=str(user.id))
    return {"secret": secret, "otpauth_uri": totp_uri(secret, user.email)}


async def mfa_enable(ctx: Ctx, code: str) -> list[str]:
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id).with_for_update())).scalar_one()
    if not user.mfa_secret_enc:
        raise Unprocessable("start MFA setup first")
    if not verify_totp(decrypt_str(user.mfa_secret_enc, purpose="mfa", context=str(user.id)), code):
        raise Unauthorized("invalid verification code", code="mfa_invalid")
    raw, hashes = new_recovery_codes()
    user.mfa_enabled = True
    user.mfa_recovery_hashes = hashes
    await audit(ctx, "auth.mfa_enabled", "user", user.id, {})
    return raw


async def mfa_disable(ctx: Ctx, password: str, code: str) -> None:
    user = (await ctx.db.execute(select(m.User).where(m.User.id == ctx.user_id).with_for_update())).scalar_one()
    if not user.mfa_enabled:
        return
    secret = decrypt_str(user.mfa_secret_enc or "", purpose="mfa", context=str(user.id))
    if not verify_password(password, user.password_hash) or not verify_totp(secret, code):
        raise Unauthorized("password or verification code is incorrect", code="invalid_credentials")
    user.mfa_enabled = False
    user.mfa_secret_enc = None
    user.mfa_recovery_hashes = []
    await audit(ctx, "auth.mfa_disabled", "user", user.id, {})


# ----------------------------------------------------------------------------- members (RBAC)


async def list_members(ctx: Ctx) -> list[dict[str, Any]]:
    rows = (
        await ctx.db.execute(
            select(m.Membership, m.User).join(m.User, m.User.id == m.Membership.user_id)
            .where(m.Membership.tenant_id == ctx.tenant_id).order_by(m.Membership.created_at)
        )
    ).all()
    return [{"user_id": str(u.id), "email": u.email, "full_name": u.full_name, "role": mem.role,
             "mfa_enabled": u.mfa_enabled, "joined_at": mem.created_at} for mem, u in rows]


async def set_member_role(ctx: Ctx, user_id: uuid.UUID, role: str) -> None:
    ctx.require(Role.ADMIN)
    new_role = Role(role)
    mem = (
        await ctx.db.execute(
            select(m.Membership).where(m.Membership.tenant_id == ctx.tenant_id, m.Membership.user_id == user_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if mem is None:
        raise NotFound("member not found")
    if (new_role == Role.OWNER or mem.role == Role.OWNER) and ctx.role != Role.OWNER:
        raise Forbidden("only an owner can grant or remove the owner role")
    if mem.role == Role.OWNER and new_role != Role.OWNER:
        owners = (await ctx.db.execute(select(func.count()).select_from(m.Membership).where(
            m.Membership.tenant_id == ctx.tenant_id, m.Membership.role == Role.OWNER))).scalar_one()
        if owners <= 1:
            raise Conflict("an account must keep at least one owner")
    old = mem.role
    mem.role = new_role
    await audit(ctx, "rbac.role_changed", "user", user_id, {"from": old, "to": new_role})


async def add_member(ctx: Ctx, *, email: str, full_name: str, password: str, role: str) -> m.User:
    """Create a user inside the caller's tenant (admin only)."""
    ctx.require(Role.ADMIN)
    new_role = Role(role)
    if new_role == Role.OWNER and ctx.role != Role.OWNER:
        raise Forbidden("only an owner can add another owner")
    problems = password_problems(password)
    if problems:
        raise Unprocessable("password is too weak", detail=problems)
    email = email.strip().lower()
    if (await ctx.db.execute(select(m.User.id).where(m.User.email == email))).first():
        raise Conflict("an account with this e-mail already exists")
    user = m.User(email=email, full_name=full_name, password_hash=hash_password(password))
    ctx.db.add(user)
    await ctx.db.flush()
    ctx.db.add(m.Membership(tenant_id=ctx.tenant_id, user_id=user.id, role=new_role))
    ctx.db.add(m.Preference(tenant_id=ctx.tenant_id, user_id=user.id, data={}))
    await audit(ctx, "rbac.member_added", "user", user.id, {"role": new_role})
    return user


# ----------------------------------------------------------------------------- OIDC single sign-on

OIDC = {
    "microsoft": {
        "discovery": "https://login.microsoftonline.com/{tenant}/v2.0/.well-known/openid-configuration",
        "docs": "https://learn.microsoft.com/entra/identity-platform/v2-protocols-oidc",
    },
    "google": {
        "discovery": "https://accounts.google.com/.well-known/openid-configuration",
        "docs": "https://developers.google.com/identity/openid-connect/openid-connect",
    },
}


def sso_configured(provider: str) -> bool:
    s = get_settings()
    return bool(getattr(s, f"oidc_{provider}_client_id", "")) if provider in OIDC else False


def _state_key() -> bytes:
    return hashlib.sha256(b"sso-state|" + get_settings().master_key_bytes()).digest()


def _sign_state(payload: dict[str, Any]) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(_state_key(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def _read_state(state: str) -> dict[str, Any]:
    try:
        body, sig = state.rsplit(".", 1)
    except ValueError as e:
        raise Unauthorized("invalid SSO state") from e
    if not hmac.compare_digest(sig, hmac.new(_state_key(), body.encode(), hashlib.sha256).hexdigest()):
        raise Unauthorized("invalid SSO state")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if payload.get("exp", 0) < time.time():
        raise Unauthorized("SSO state expired")
    return payload


async def _discovery(provider: str) -> dict[str, Any]:
    s = get_settings()
    url = OIDC[provider]["discovery"].format(tenant=s.oidc_microsoft_tenant)
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.json()


SSO_TTL_S = 600


def _sso_subject(provider: str, claims: dict[str, Any]) -> str:
    """The immutable identity key. E-mail style claims are never used to find an account."""
    sub = str(claims.get("sub") or "")
    if not sub:
        raise Unauthorized("the provider returned no subject")
    if provider == "microsoft":
        tid = str(claims.get("tid") or "")
        if not tid:
            raise Unauthorized("the provider returned no tenant")
        return f"{tid}|{sub}"
    return sub


async def sso_start(provider: str, *, link_user_id: uuid.UUID | None = None) -> dict[str, str]:
    """Build the authorisation URL (authorisation-code flow with PKCE, state and nonce).

    The verifier and nonce stay on the server and are consumed once. The returned ``binding`` must be set
    as an HttpOnly cookie by the caller; the callback is refused unless the same browser presents it."""
    from ..deps import redis_client

    if provider not in OIDC or not sso_configured(provider):
        raise NotFound("this sign-in provider is not configured")
    s = get_settings()
    disc = await _discovery(provider)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    nonce = secrets.token_urlsafe(16)
    binding = secrets.token_urlsafe(32)
    sid = secrets.token_urlsafe(24)
    await redis_client().set(f"cp:sso:{sid}", json.dumps({
        "p": provider, "v": verifier, "n": nonce, "b": hashlib.sha256(binding.encode()).hexdigest(),
        "link": str(link_user_id) if link_user_id else None,
    }), ex=SSO_TTL_S)
    state = _sign_state({"s": sid, "p": provider, "exp": int(time.time()) + SSO_TTL_S})
    params = httpx.QueryParams({
        "client_id": getattr(s, f"oidc_{provider}_client_id"), "response_type": "code", "scope": "openid email profile",
        "redirect_uri": f"{s.public_url}/api/auth/sso/{provider}/callback", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    return {"authorization_url": f"{disc['authorization_endpoint']}?{params}", "state": state, "binding": binding}


async def sso_callback(db: AsyncSession, provider: str, code: str, state: str, *, binding: str | None,
                       current_user_id: uuid.UUID | None = None, ip: str | None = None,
                       user_agent: str | None = None) -> dict[str, Any]:
    """Exchange the code, validate the ID token, then either link or sign in.

    * Sign-in matches only an identity that was linked earlier from an authenticated session.
      An account is never found, created or linked through an e-mail claim.
    * Linking happens only when the flow was started by a signed-in user and the same user returns.
    * An account with local MFA still has to pass it: the result is then ``{"pending": token}``."""
    import os

    from ..deps import redis_client

    if provider not in OIDC or not sso_configured(provider):
        raise NotFound("this sign-in provider is not configured")
    s = get_settings()
    st = _read_state(state)
    if st.get("p") != provider or not st.get("s"):
        raise Unauthorized("invalid SSO state")
    raw_rec = await redis_client().getdel(f"cp:sso:{st['s']}")
    if not raw_rec:
        raise Unauthorized("SSO state expired or already used")
    rec = json.loads(raw_rec)
    if rec.get("p") != provider or not binding or not constant_eq(
            hashlib.sha256(binding.encode()).hexdigest(), rec.get("b", "")):
        raise Unauthorized("this sign-in was not started in this browser")
    disc = await _discovery(provider)
    secret_env = getattr(s, f"oidc_{provider}_client_secret_ref", "")
    data = {
        "grant_type": "authorization_code", "code": code, "code_verifier": rec["v"],
        "client_id": getattr(s, f"oidc_{provider}_client_id"),
        "redirect_uri": f"{s.public_url}/api/auth/sso/{provider}/callback",
    }
    if secret_env and os.environ.get(secret_env):
        data["client_secret"] = os.environ[secret_env]
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(disc["token_endpoint"], data=data)
        if r.status_code != 200:
            raise Unauthorized("sign-in provider rejected the request")
        tokens = r.json()
        jwks = (await client.get(disc["jwks_uri"])).json()
    claims = _verify_id_token(tokens.get("id_token", ""), jwks, audience=data["client_id"], nonce=rec["n"],
                              issuer=disc.get("issuer", ""))
    subject = _sso_subject(provider, claims)
    linked = (await db.execute(select(m.User).where(m.User.sso_provider == provider,
                                                    m.User.sso_subject == subject))).scalar_one_or_none()

    if rec.get("link"):
        if current_user_id is None or str(current_user_id) != rec["link"]:
            raise Unauthorized("sign in to CareerPilot again before linking an identity")
        if linked is not None and linked.id != current_user_id:
            raise Conflict("this identity is already linked to another account")
        user = await db.get(m.User, current_user_id)
        if user is None or user.status != "active":
            raise Forbidden("this account cannot link an identity")
        user.sso_provider, user.sso_subject = provider, subject
        mem = await _default_tenant(db, user.id)
        await audit(Ctx(db=db, tenant_id=mem.tenant_id, user_id=user.id, role=mem.role, ip=ip), "auth.sso_linked",
                    "user", user.id, {"provider": provider})
        return {"linked": True, "user": user}

    user = linked
    if user is None or user.status != "active":
        raise Forbidden("no CareerPilot account is linked to this identity; sign in with your password and link it "
                        "under Settings, Security")
    if user.locked_until and user.locked_until > utcnow():
        raise AppError("too many failed attempts; try again later", code="locked", status=429)
    if user.mfa_enabled:
        pending = secrets.token_urlsafe(32)
        await redis_client().set(f"cp:ssopending:{token_hash(pending)}",
                                 json.dumps({"u": str(user.id), "p": provider}), ex=300)
        return {"pending": pending, "user": user}
    return await _sso_session(db, user, provider, ip=ip, user_agent=user_agent)


async def _sso_session(db: AsyncSession, user: m.User, provider: str, *, ip: str | None,
                       user_agent: str | None) -> dict[str, Any]:
    mem = await _default_tenant(db, user.id)
    sess, raw = await _new_session(db, user, mem.tenant_id, kind="web", ip=ip, user_agent=user_agent)
    user.failed_logins = 0
    user.last_login_at = utcnow()
    await audit(Ctx(db=db, tenant_id=mem.tenant_id, user_id=user.id, role=mem.role, ip=ip), "auth.sso_login",
                "session", sess.id, {"provider": provider, "mfa": user.mfa_enabled})
    return {"session": sess, "raw": raw, "user": user}


async def sso_complete(db: AsyncSession, pending: str, code: str, *, ip: str | None = None,
                       user_agent: str | None = None) -> dict[str, Any]:
    """Second step of an SSO sign-in for an account with local MFA."""
    from ..deps import redis_client

    key = f"cp:ssopending:{token_hash(pending)}"
    raw_rec = await redis_client().get(key)
    if not raw_rec:
        raise Unauthorized("this sign-in has expired; start again", code="sso_pending_expired")
    rec = json.loads(raw_rec)
    user = (await db.execute(select(m.User).where(m.User.id == uuid.UUID(rec["u"])).with_for_update())
            ).scalar_one_or_none()
    if user is None or user.status != "active":
        await redis_client().delete(key)
        raise Unauthorized("this sign-in has expired; start again", code="sso_pending_expired")
    if user.locked_until and user.locked_until > utcnow():
        raise AppError("too many failed attempts; try again later", code="locked", status=429)
    if not await _second_factor_ok(db, user, code):
        await _auth_failed(db, user, ip=ip, event="auth.mfa_failed")
        raise Unauthorized("invalid verification code", code="mfa_invalid")
    await redis_client().delete(key)
    return await _sso_session(db, user, rec["p"], ip=ip, user_agent=user_agent)


async def sso_unlink(ctx: Ctx, password: str) -> None:
    user = await ctx.db.get(m.User, ctx.user_id)
    if user is None:
        raise NotFound("user not found")
    if not user.password_hash or not verify_password(password, user.password_hash):
        raise Unauthorized("the password is not correct", code="invalid_credentials")
    provider = user.sso_provider
    user.sso_provider, user.sso_subject = None, None
    await audit(ctx, "auth.sso_unlinked", "user", user.id, {"provider": provider})


def _verify_id_token(token: str, jwks: dict[str, Any], *, audience: str, nonce: str, issuer: str) -> dict[str, Any]:
    """Validate an RS256 ID token against the provider's published keys."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    def b64(x: str) -> bytes:
        return base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))

    try:
        h_b64, p_b64, s_b64 = token.split(".")
        header, claims = json.loads(b64(h_b64)), json.loads(b64(p_b64))
    except (ValueError, json.JSONDecodeError) as e:
        raise Unauthorized("malformed ID token") from e
    if header.get("alg") != "RS256":
        raise Unauthorized("unsupported ID token algorithm")
    key = next((k for k in jwks.get("keys", []) if k.get("kid") == header.get("kid")), None)
    if key is None:
        raise Unauthorized("unknown signing key")
    pub = rsa.RSAPublicNumbers(int.from_bytes(b64(key["e"]), "big"), int.from_bytes(b64(key["n"]), "big")).public_key()
    try:
        pub.verify(b64(s_b64), f"{h_b64}.{p_b64}".encode(), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as e:
        raise Unauthorized("ID token signature is invalid") from e
    aud = claims.get("aud")
    if audience not in (aud if isinstance(aud, list) else [aud]):
        raise Unauthorized("ID token audience mismatch")
    if claims.get("exp", 0) < time.time() or claims.get("nonce") != nonce:
        raise Unauthorized("ID token expired or replayed")
    iss = claims.get("iss", "")
    if issuer and "{tenantid}" not in issuer and iss != issuer:
        raise Unauthorized("ID token issuer mismatch")
    if "{tenantid}" in issuer and not re.fullmatch(
            r"https://login\.microsoftonline\.com/[0-9a-f-]{36}/v2\.0", iss):
        raise Unauthorized("ID token issuer mismatch")
    return claims
