"""Mail accounts, recruiter CRM, inbox, drafts, follow-ups and calendar API."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import uuid
from typing import Any, Literal

from cp_connectors import mail as mailc
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, EmailStr, Field

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, is_local_only, owned
from ..deps import get_ctx, redis_client, row, rows
from ..domain import mail
from ..errors import PolicyBlocked, Unprocessable

router = APIRouter(tags=["mail"])


# ----------------------------------------------------------------------------- accounts


class SandboxIn(BaseModel):
    address: EmailStr


@router.get("/mail/accounts")
async def accounts(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [mail.account_view(a) for a in await mail.list_accounts(ctx)]


@router.post("/mail/accounts/sandbox", status_code=201)
async def connect_sandbox(body: SandboxIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return mail.account_view(await mail.connect_sandbox(ctx, str(body.address)))


@router.post("/mail/accounts/smtp", status_code=201)
async def connect_smtp(body: mail.SmtpIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return mail.account_view(await mail.connect_smtp(ctx, body))


@router.delete("/mail/accounts/{account_id}", status_code=204)
async def disconnect(account_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    await mail.disconnect(ctx, account_id)
    return Response(status_code=204)


class OAuthStartIn(BaseModel):
    provider: Literal["graph", "gmail"]
    address: EmailStr


def _oauth_client(provider: str) -> tuple[str, str | None, str]:
    s = get_settings()
    if provider == "graph":
        cid, ref = s.oidc_microsoft_client_id, s.oidc_microsoft_client_secret_ref
    else:
        cid, ref = s.oidc_google_client_id, s.oidc_google_client_secret_ref
    if not cid:
        raise PolicyBlocked(f"{provider} mail is not configured on this installation: set the OAuth client id and secret "
                            "reference, then restart", code="provider_not_configured")
    return cid, (os.environ.get(ref) if ref else None), f"{s.public_url.rstrip('/')}/api/mail/oauth/callback"


@router.post("/mail/oauth/start")
async def oauth_start(body: OAuthStartIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """Begin the provider's consent flow (authorization code with PKCE). The candidate signs in on the
    provider's own page; this application never sees the password."""
    if await is_local_only(ctx.db, ctx.tenant_id):
        raise PolicyBlocked("local-only mode is on: cloud mailboxes cannot be connected", code="local_only")
    client_id, _, redirect = _oauth_client(body.provider)
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    await redis_client().setex(f"mailoauth:{state}", 600, "|".join(
        [str(ctx.tenant_id), str(ctx.user_id), body.provider, str(body.address).lower(), verifier]))
    url = mailc.authorize_url(body.provider, client_id=client_id, redirect_uri=redirect, state=state,
                              code_challenge=challenge, tenant=get_settings().oidc_microsoft_tenant)
    await audit(ctx, "mail_account.oauth_started", "mail_account", None, {"provider": body.provider})
    return {"authorize_url": url, "expires_in": 600}


@router.get("/mail/oauth/callback")
async def oauth_callback(state: str = Query(max_length=200), code: str = Query(max_length=4000),
                         ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    raw = await redis_client().getdel(f"mailoauth:{state}")
    if not raw:
        raise Unprocessable("this sign-in link expired or was already used", code="oauth_state")
    tenant_id, user_id, provider, address, verifier = (raw.decode() if isinstance(raw, bytes) else raw).split("|")
    if tenant_id != str(ctx.tenant_id) or user_id != str(ctx.user_id):
        raise Unprocessable("this sign-in was started by a different user", code="oauth_state")
    client_id, client_secret, redirect = _oauth_client(provider)
    tokens = await mailc.exchange_token(provider, client_id=client_id, client_secret=client_secret, redirect_uri=redirect,
                                        code=code, code_verifier=verifier, tenant=get_settings().oidc_microsoft_tenant)
    return mail.account_view(await mail.connect_oauth(ctx, provider, address, tokens))


# ----------------------------------------------------------------------------- CRM


@router.get("/recruiters")
async def recruiters(q: str | None = Query(default=None, max_length=80), ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await mail.list_recruiters(ctx, q)


@router.put("/recruiters", status_code=200)
async def save_recruiter(body: mail.RecruiterIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return row(await mail.upsert_recruiter(ctx, body))


class RecruiterFlags(BaseModel):
    authorized: bool | None = None
    opted_out: bool | None = None


@router.patch("/recruiters/{recruiter_id}")
async def recruiter_flags(recruiter_id: uuid.UUID, body: RecruiterFlags, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return row(await mail.set_recruiter(ctx, recruiter_id, authorized=body.authorized, opted_out=body.opted_out))


@router.delete("/recruiters/{recruiter_id}", status_code=204)
async def delete_recruiter(recruiter_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    r = await owned(ctx, m.Recruiter, recruiter_id, lock=True, what="recruiter")
    await ctx.db.delete(r)
    await audit(ctx, "recruiter.deleted", "recruiter", recruiter_id, {})
    return Response(status_code=204)


@router.get("/employers")
async def employers(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await mail.list_employers(ctx)


@router.patch("/employers/{employer_id}")
async def update_employer(employer_id: uuid.UUID, body: mail.EmployerPatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return row(await mail.update_employer(ctx, employer_id, body))


@router.get("/suppressions")
async def suppressions(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return rows(await mail.list_suppressions(ctx))


class SuppressIn(BaseModel):
    email: EmailStr


@router.post("/suppressions", status_code=201)
async def add_suppression(body: SuppressIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, bool]:
    return {"added": await mail.suppress(ctx, str(body.email), "manual")}


@router.delete("/suppressions/{suppression_id}", status_code=204)
async def remove_suppression(suppression_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    await mail.remove_suppression(ctx, suppression_id)
    return Response(status_code=204)


# ----------------------------------------------------------------------------- inbox and messages


@router.get("/mail/kinds", dependencies=[Depends(get_ctx)])  # a catalogue, but only for people who are signed in
async def kinds() -> list[str]:
    return list(mail.KINDS)


@router.get("/mail/threads")
async def threads(box: Literal["all", "inbox", "drafts", "sent"] = "all", q: str | None = Query(default=None, max_length=80),
                  application_id: uuid.UUID | None = None, needs_review: bool = False,
                  ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await mail.list_threads(ctx, box=box, q=q, application_id=application_id, needs_review=needs_review)


@router.get("/mail/threads/{thread_id}")
async def thread(thread_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await mail.thread_detail(ctx, thread_id)


class ResolveIn(BaseModel):
    application_id: uuid.UUID | None = None


@router.post("/mail/threads/{thread_id}/resolve")
async def resolve_thread(thread_id: uuid.UUID, body: ResolveIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    t = await mail.resolve_thread(ctx, thread_id, body.application_id)
    return {"id": str(t.id), "application_id": str(t.application_id) if t.application_id else None, "match_status": t.match_status,
            "status": t.status, "needs_review": False}


@router.post("/mail/sync")
async def sync(account_id: uuid.UUID | None = None, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await mail.sync_inbox(ctx, account_id)


@router.post("/mail/drafts", status_code=201)
async def create_draft(body: mail.DraftIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return mail.message_view(await mail.create_draft(ctx, body))


@router.get("/mail/messages/{message_id}")
async def message(message_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await mail.message_detail(ctx, message_id)


@router.patch("/mail/messages/{message_id}")
async def edit_message(message_id: uuid.UUID, body: mail.DraftPatch, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return mail.message_view(await mail.edit_draft(ctx, message_id, body))


@router.delete("/mail/messages/{message_id}", status_code=204)
async def discard_message(message_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    await mail.discard_draft(ctx, message_id)
    return Response(status_code=204)


class ApprovalIn(BaseModel):
    ttl_hours: int = Field(default=72, ge=1, le=336)


@router.post("/mail/messages/{message_id}/approval", status_code=201)
async def request_approval(message_id: uuid.UUID, body: ApprovalIn | None = None, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    from ..domain.applications import approval_view

    return approval_view(await mail.request_send_approval(ctx, message_id, ttl_hours=(body or ApprovalIn()).ttl_hours))


@router.post("/mail/messages/{message_id}/send")
async def send(message_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await mail.send(ctx, message_id)


@router.post("/mail/messages/{message_id}/reconcile")
async def reconcile(message_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await mail.reconcile_message(ctx, message_id)


class ResolveSendIn(BaseModel):
    sent: bool


@router.post("/mail/messages/{message_id}/resolve")
async def resolve_send(message_id: uuid.UUID, body: ResolveSendIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return mail.message_view(await mail.resolve_uncertain(ctx, message_id, body.sent))


# ----------------------------------------------------------------------------- follow-ups


@router.get("/followups")
async def followups(application_id: uuid.UUID | None = None, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await mail.list_followups(ctx, application_id)


@router.post("/applications/{app_id}/followups")
async def schedule_followups(app_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return await mail.schedule_followups(ctx, app_id)


@router.post("/followups/process-due")
async def process_due(ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await mail.process_due_followups(ctx)


# ----------------------------------------------------------------------------- calendar


@router.get("/calendar/events")
async def events(upcoming: bool = False, ctx: Ctx = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await mail.list_events(ctx, upcoming_only=upcoming)


@router.post("/calendar/events", status_code=201)
async def create_event(body: mail.EventIn, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return mail.event_view(await mail.create_event(ctx, body))


@router.delete("/calendar/events/{event_id}", status_code=200)
async def cancel_event(event_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return mail.event_view(await mail.cancel_event(ctx, event_id))


@router.get("/calendar/events/{event_id}/ics")
async def event_ics(event_id: uuid.UUID, ctx: Ctx = Depends(get_ctx)) -> Response:
    ev = await owned(ctx, m.CalendarEvent, event_id, what="event")
    return Response(content=mail.event_ics(ev), media_type="text/calendar",
                    headers={"Content-Disposition": f'attachment; filename="interview-{ev.id}.ics"'})
