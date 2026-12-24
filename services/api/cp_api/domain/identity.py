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
    totp_uri,
    verify_password,
    verify_totp,
)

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
    sess = m.Session(tenant_id=tenant_id, user_id=user.id, token_hash=th, csrf_token=secrets.token_urlsafe(24),
                     kind=kind, label=label[:120], mfa_pending=mfa_pending, expires_at=utcnow() + ttl, ip=ip,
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
            user.failed_logins += 1
            if user.failed_logins >= MAX_FAILED:
                user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
                user.failed_logins = 0
            mem = (await db.execute(select(m.Membership).where(m.Membership.user_id == user.id))).scalars().first()
            if mem:
                await audit(Ctx(db=db, tenant_id=mem.tenant_id, user_id=user.id, ip=ip), "auth.login_failed", "user",
                            user.id, {})
            await db.commit()
        raise Unauthorized("invalid e-mail or password", code="invalid_credentials")
    mem = await _default_tenant(db, user.id)
    if user.mfa_enabled:
        if not totp:
            raise Unauthorized("a verification code is required", code="mfa_required")
        secret = decrypt_str(user.mfa_secret_enc or "", purpose="mfa", context=str(user.id))
        if not verify_totp(secret, totp) and not await _use_recovery(db, user, totp):
            user.failed_logins += 1
            await db.commit()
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


async def sso_start(provider: str) -> dict[str, str]:
    """Build the authorisation URL (authorisation-code flow with PKCE, state and nonce)."""
    if provider not in OIDC or not sso_configured(provider):
        raise NotFound("this sign-in provider is not configured")
    s = get_settings()
    disc = await _discovery(provider)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    nonce = secrets.token_urlsafe(16)
    state = _sign_state({"p": provider, "v": verifier, "n": nonce, "exp": int(time.time()) + 600})
    params = httpx.QueryParams({
        "client_id": getattr(s, f"oidc_{provider}_client_id"), "response_type": "code", "scope": "openid email profile",
        "redirect_uri": f"{s.public_url}/api/auth/sso/{provider}/callback", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    return {"authorization_url": f"{disc['authorization_endpoint']}?{params}", "state": state}


async def sso_callback(db: AsyncSession, provider: str, code: str, state: str, *, ip: str | None = None,
                       user_agent: str | None = None) -> tuple[m.Session, str, m.User]:
    """Exchange the code, validate the ID token and sign the user in.

    Only an existing account with a matching verified e-mail (or an already linked subject) is signed
    in; SSO never creates privileges on its own."""
    import os

    if provider not in OIDC or not sso_configured(provider):
        raise NotFound("this sign-in provider is not configured")
    s = get_settings()
    st = _read_state(state)
    if st.get("p") != provider:
        raise Unauthorized("invalid SSO state")
    disc = await _discovery(provider)
    secret_env = getattr(s, f"oidc_{provider}_client_secret_ref", "")
    data = {
        "grant_type": "authorization_code", "code": code, "code_verifier": st["v"],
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
    claims = _verify_id_token(tokens.get("id_token", ""), jwks, audience=data["client_id"], nonce=st["n"],
                              issuer=disc.get("issuer", ""))
    email = (claims.get("email") or claims.get("preferred_username") or "").lower()
    if provider == "google" and claims.get("email_verified") is not True:
        raise Unauthorized("the provider did not confirm this e-mail address")
    user = (await db.execute(select(m.User).where(m.User.sso_provider == provider,
                                                  m.User.sso_subject == claims["sub"]))).scalar_one_or_none()
    if user is None and email:
        user = (await db.execute(select(m.User).where(m.User.email == email))).scalar_one_or_none()
        if user is not None:
            user.sso_provider, user.sso_subject = provider, claims["sub"]
    if user is None or user.status != "active":
        raise Forbidden("no CareerPilot account is linked to this identity")
    mem = await _default_tenant(db, user.id)
    sess, raw = await _new_session(db, user, mem.tenant_id, kind="web", ip=ip, user_agent=user_agent)
    user.last_login_at = utcnow()
    await audit(Ctx(db=db, tenant_id=mem.tenant_id, user_id=user.id, role=mem.role, ip=ip), "auth.sso_login",
                "session", sess.id, {"provider": provider})
    return sess, raw, user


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
