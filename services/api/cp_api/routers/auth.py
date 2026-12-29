"""Authentication, sessions, MFA and single sign-on."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models as m
from ..config import get_settings
from ..core import Ctx, utcnow
from ..db import get_db
from ..deps import COOKIE, client_ip, get_ctx, rate_limit, row
from ..domain import identity
from ..errors import Unauthorized
from ..security import csrf_token, token_hash

router = APIRouter(prefix="/auth", tags=["auth"])


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=200)
    full_name: str = Field(min_length=1, max_length=200)
    account_name: str | None = Field(default=None, max_length=200)
    bootstrap_token: str | None = None


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    totp: str | None = Field(default=None, max_length=20)


class TokenIn(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    kind: str = "api"


class PasswordIn(BaseModel):
    current: str
    new: str = Field(min_length=12, max_length=200)


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=20)


class MfaDisableIn(BaseModel):
    password: str
    code: str


def _set_cookie(resp: Response, raw: str) -> None:
    s = get_settings()
    resp.set_cookie(COOKIE, raw, max_age=s.session_ttl_hours * 3600, httponly=True, secure=s.cookie_secure,
                    samesite="lax", path="/")


def _user(u: m.User) -> dict[str, Any]:
    return {"id": str(u.id), "email": u.email, "full_name": u.full_name, "mfa_enabled": u.mfa_enabled,
            "sso_provider": u.sso_provider, "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


@router.get("/registration")
async def registration() -> dict[str, bool]:
    """Whether anyone may create an account here, so that a signed-out page does not offer what would be refused.
    The refusal itself is enforced by POST /register."""
    return {"open": get_settings().allow_registration}


@router.post("/register", status_code=201)
async def register(body: RegisterIn, request: Request, response: Response,
                   db: AsyncSession = Depends(get_db, scope="function")) -> dict[str, Any]:
    ip = client_ip(request)
    await rate_limit(f"register:{ip}", 20, 3600)
    user, acct = await identity.register(db, email=body.email, password=body.password, full_name=body.full_name,
                                         account_name=body.account_name, bootstrap_token=body.bootstrap_token, ip=ip)
    sess, raw = await identity._new_session(db, user, acct.id, kind="web", ip=ip,
                                            user_agent=request.headers.get("user-agent"))
    _set_cookie(response, raw)
    return {"user": _user(user), "account": {"id": str(acct.id), "name": acct.name}, "role": "owner",
            "csrf_token": csrf_token(raw)}


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response,
                db: AsyncSession = Depends(get_db, scope="function")) -> dict[str, Any]:
    ip = client_ip(request)
    await rate_limit(f"login:{ip}", 30, 300)
    await rate_limit(f"login:{token_hash(body.email.lower())[:32]}", 15, 300)  # the address itself is not kept in Redis
    sess, raw, user = await identity.login(db, email=body.email, password=body.password, totp=body.totp, ip=ip,
                                           user_agent=request.headers.get("user-agent"))
    _set_cookie(response, raw)
    return {"user": _user(user), "csrf_token": csrf_token(raw)}


@router.post("/logout")
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_db, scope="function")) -> dict[str, bool]:
    raw = request.cookies.get(COOKIE)
    if raw:
        resolved = await identity.resolve_session(db, raw)
        if resolved:
            resolved[0].revoked_at = utcnow()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
async def me(request: Request, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    acct = (await ctx.db.execute(select(m.Account).where(m.Account.id == ctx.tenant_id))).scalar_one()
    s = get_settings()
    return {
        "user": _user(request.state.user), "role": ctx.role, "csrf_token": request.state.csrf_token,
        "account": {"id": str(acct.id), "name": acct.name, "local_only": acct.local_only or s.local_only,
                    "emergency_stop": acct.emergency_stop, "retention_days": acct.retention_days},
        "environment": {"external_actions": s.external_actions, "env": s.env},
    }


@router.get("/sessions")
async def sessions(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    items = (
        await ctx.db.execute(
            select(m.Session).where(m.Session.user_id == ctx.user_id, m.Session.revoked_at.is_(None),
                                    m.Session.expires_at > utcnow()).order_by(m.Session.created_at.desc())
        )
    ).scalars().all()
    return [{**row(s, only={"id", "kind", "label", "created_at", "expires_at", "last_seen_at", "ip", "user_agent"}),
             "current": s.id == ctx.session_id} for s in items]


@router.delete("/sessions/{session_id}")
async def revoke(session_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, bool]:
    await identity.revoke_session(ctx, session_id)
    return {"ok": True}


@router.post("/sessions/revoke-all")
async def revoke_all(ctx: Ctx = Depends(get_ctx)) -> dict[str, int]:
    return {"revoked": await identity.revoke_all(ctx, except_id=ctx.session_id)}


@router.post("/tokens", status_code=201)
async def create_token(body: TokenIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    sess, raw = await identity.create_api_token(ctx, body.label, body.kind)
    # the token is shown exactly once and stored only as a hash
    return {"id": str(sess.id), "token": raw, "kind": sess.kind, "expires_at": sess.expires_at.isoformat()}


@router.post("/password")
async def change_password(body: PasswordIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, bool]:
    await identity.change_password(ctx, body.current, body.new)
    return {"ok": True}


@router.post("/mfa/setup")
async def mfa_setup(ctx: Ctx = Depends(get_ctx)) -> dict[str, str]:
    return await identity.mfa_setup(ctx)


@router.post("/mfa/enable")
async def mfa_enable(body: CodeIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return {"recovery_codes": await identity.mfa_enable(ctx, body.code)}


@router.post("/mfa/disable")
async def mfa_disable(body: MfaDisableIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, bool]:
    await identity.mfa_disable(ctx, body.password, body.code)
    return {"ok": True}


@router.get("/sso/providers")
async def sso_providers() -> list[dict[str, Any]]:
    return [{"provider": p, "configured": identity.sso_configured(p), "docs": meta["docs"]}
            for p, meta in identity.OIDC.items()]


SSO_COOKIE = "cp_sso"


class SsoCompleteIn(BaseModel):
    pending: str = Field(min_length=20, max_length=200)
    code: str = Field(min_length=6, max_length=20)


class SsoUnlinkIn(BaseModel):
    password: str


def _sso_started(started: dict[str, str]) -> JSONResponse:
    s = get_settings()
    resp = JSONResponse({"authorization_url": started["authorization_url"]})
    resp.set_cookie(SSO_COOKIE, started["binding"], max_age=identity.SSO_TTL_S, httponly=True, secure=s.cookie_secure,
                    samesite="lax", path="/api/auth/sso")
    return resp


@router.get("/sso/{provider}/start")
async def sso_start(provider: str, request: Request) -> JSONResponse:
    await rate_limit(f"sso:{client_ip(request)}", 30, 300)
    return _sso_started(await identity.sso_start(provider))


@router.post("/sso/{provider}/link")
async def sso_link(provider: str, ctx: Ctx = Depends(get_ctx)) -> JSONResponse:
    """Start linking an identity to the signed-in account. Linking is never done from an e-mail claim."""
    await rate_limit(f"ssolink:{ctx.user_id}", 10, 300)
    return _sso_started(await identity.sso_start(provider, link_user_id=ctx.user_id))


@router.post("/sso/unlink")
async def sso_unlink(body: SsoUnlinkIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, bool]:
    await identity.sso_unlink(ctx, body.password)
    return {"ok": True}


@router.get("/sso/{provider}/callback")
async def sso_callback(provider: str, request: Request, code: str = "", state: str = "",
                       db: AsyncSession = Depends(get_db, scope="function")) -> Response:
    await rate_limit(f"ssocb:{client_ip(request)}", 30, 300)
    if not code or not state:
        raise Unauthorized("sign-in was cancelled or failed")
    current = None
    raw_cookie = request.cookies.get(COOKIE)
    if raw_cookie:
        found = await identity.resolve_session(db, raw_cookie)
        current = found[1].id if found else None
    out = await identity.sso_callback(db, provider, code, state, binding=request.cookies.get(SSO_COOKIE),
                                      current_user_id=current, ip=client_ip(request),
                                      user_agent=request.headers.get("user-agent"))
    origin = get_settings().web_origin
    if out.get("linked"):
        resp = RedirectResponse(origin + "/settings?sso=linked", status_code=303)
    elif out.get("pending"):
        # the pending token travels in the fragment so it never reaches server logs or referrers
        resp = RedirectResponse(origin + "/login#sso_pending=" + out["pending"], status_code=303)
    else:
        resp = RedirectResponse(origin + "/", status_code=303)
        _set_cookie(resp, out["raw"])
    resp.delete_cookie(SSO_COOKIE, path="/api/auth/sso")
    return resp


@router.post("/sso/complete")
async def sso_complete(body: SsoCompleteIn, request: Request, response: Response,
                       db: AsyncSession = Depends(get_db, scope="function")) -> dict[str, Any]:
    await rate_limit(f"ssomfa:{client_ip(request)}", 20, 300)
    out = await identity.sso_complete(db, body.pending, body.code, ip=client_ip(request),
                                      user_agent=request.headers.get("user-agent"))
    _set_cookie(response, out["raw"])
    return {"ok": True, "csrf_token": csrf_token(out["raw"])}
