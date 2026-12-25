"""Account settings, members, secret references, notifications, audit, privacy and the emergency stop."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, EmailStr, Field

from ..core import Ctx, put_secret
from ..deps import get_ctx, rate_limit
from ..domain import account, guard, identity

router = APIRouter(tags=["account"])


class AccountPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    local_only: bool | None = None
    retention_days: int | None = Field(default=None, ge=30, le=3650)
    settings: dict[str, Any] | None = None


@router.get("/account")
async def get_account(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await account.get_account(ctx)


@router.patch("/account")
async def patch_account(body: AccountPatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await account.update_account(ctx, body.model_dump(exclude_unset=True))


class StopIn(BaseModel):
    active: bool
    reason: str = Field(default="", max_length=500)


@router.post("/account/emergency-stop")
async def emergency_stop(body: StopIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await guard.set_emergency_stop(ctx, body.active, body.reason)


# ----------------------------------------------------------------------------- members


class MemberIn(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=12, max_length=200)
    role: str = Field(default="member", pattern=r"^(owner|admin|member|viewer)$")


class RoleIn(BaseModel):
    role: str = Field(pattern=r"^(owner|admin|member|viewer)$")


@router.get("/account/members")
async def members(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await identity.list_members(ctx)


@router.post("/account/members", status_code=201)
async def add_member(body: MemberIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    user = await identity.add_member(ctx, email=str(body.email), full_name=body.full_name, password=body.password, role=body.role)
    return {"user_id": str(user.id), "email": user.email, "role": body.role}


@router.put("/account/members/{user_id}/role")
async def set_role(user_id: uuid.UUID, body: RoleIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await identity.set_member_role(ctx, user_id, body.role)
    return {"user_id": str(user_id), "role": body.role}


# ----------------------------------------------------------------------------- secret references


class SecretIn(BaseModel):
    """Exactly one of value / env / file. The value is encrypted at rest and never returned."""

    name: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
    value: str | None = Field(default=None, min_length=1, max_length=8000)
    env: str | None = None
    file: str | None = Field(default=None, max_length=400)


@router.get("/secrets")
async def secrets(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await account.list_secrets(ctx)


@router.put("/secrets", status_code=201)
async def set_secret(body: SecretIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    ref = await put_secret(ctx, body.name, value=body.value, env=body.env, file=body.file)
    await ctx.db.refresh(ref)
    return account.secret_view(ref)


@router.delete("/secrets/{secret_id}", status_code=204)
async def delete_secret(secret_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    await account.delete_secret(ctx, secret_id)
    return Response(status_code=204)


# ----------------------------------------------------------------------------- notifications / audit


class ReadIn(BaseModel):
    ids: list[uuid.UUID] | None = None  # None = everything


@router.get("/notifications")
async def notifications(unread: bool = False, limit: int = Query(50, ge=1, le=200), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await account.list_notifications(ctx, unread=unread, limit=limit)


@router.post("/notifications/read")
async def read_notifications(body: ReadIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, int]:
    return {"marked": await account.mark_read(ctx, body.ids)}


@router.get("/audit")
async def audit_log(action: str | None = None, target_type: str | None = None, limit: int = Query(100, ge=1, le=500),
                    before_seq: int | None = None, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await account.list_audit(ctx, action=action, target_type=target_type, limit=limit, before_seq=before_seq)


@router.get("/audit/integrity")
async def audit_integrity(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await account.audit_integrity(ctx)


# ----------------------------------------------------------------------------- privacy


class DeleteIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    confirm: str = Field(pattern=r"^DELETE MY ACCOUNT$")


@router.get("/privacy/storage")
async def storage_usage(ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await account.storage_usage(ctx)


@router.post("/privacy/export")
async def export(ctx: Ctx = Depends(get_ctx)) -> Response:
    await rate_limit(f"privacy-export:{ctx.user_id}", 6, 3600)
    data, _ = await account.export_user_data(ctx)
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="careerpilot-export.zip"', "Cache-Control": "no-store"})


@router.post("/privacy/delete-account")
async def delete_account(body: DeleteIn, response: Response, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    await rate_limit(f"delete-account:{ctx.user_id}", 5, 3600)
    out = await account.delete_my_account(ctx, body.password)
    response.delete_cookie("cp_session", path="/")
    return out


@router.post("/privacy/retention/run")
async def retention(ctx: Ctx = Depends(get_ctx)) -> dict[str, int]:
    return await account.run_retention(ctx)
