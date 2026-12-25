"""Recruiter CRM, mail accounts, drafting, bound send approvals, idempotent dispatch, inbox processing,
follow-ups and calendar.

Inbound mail is untrusted. It is classified by fixed rules and can only change an application when it
matches exactly one application with sufficient confidence. Nothing an e-mail says is treated as an
instruction."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from email.utils import make_msgid
from typing import Any

from cp_agents import inbox
from cp_agents.email_writer import KINDS, check_draft, draft_email
from cp_connectors import importers
from cp_connectors import mail as mailc
from cp_contracts import (
    POST_SUBMISSION,
    ActionType,
    ApprovalStatus,
    AppStatus,
    EmailClass,
    Role,
    Topic,
    can_transition,
)
from cp_contracts.taxonomy import normalize_employer
from cp_gateway.egress import EgressPolicy, classify
from cp_policies import approvals as approval_rules
from cp_policies.approvals import Binding, FileBinding
from cp_policies.automation import followup_due_dates
from pydantic import BaseModel, EmailStr, Field, SecretStr
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import models as m
from ..config import get_settings
from ..core import (
    Ctx,
    audit,
    emit,
    is_local_only,
    notify,
    owned,
    resolve_secret,
    scoped,
    storage,
    tenant_flags,
    utcnow,
)
from ..errors import Conflict, Forbidden, PolicyBlocked, Unprocessable
from ..redaction import remember_secret
from ..security import content_hash, encrypt_str
from . import applications as apps
from . import guard, jobs, profile, studio
from .runs import agent_run

APPROVAL_TTL_HOURS = 72
OPEN_SEND = ("sending", "uncertain")
FOLLOWUP_OPEN = ("scheduled", "drafted", "awaiting_approval")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

_provider_factories: dict[str, Any] = {}
_access_tokens: dict[uuid.UUID, tuple[str, datetime]] = {}


def register_provider(key: str, factory: Any) -> None:
    """Test seam: replace how a provider key is constructed."""
    _provider_factories[key] = factory


def _norm(addr: str) -> str:
    return addr.strip().lower()


# ----------------------------------------------------------------------------- mail accounts


class SmtpIn(BaseModel):
    address: EmailStr
    smtp_host: str = Field(min_length=1, max_length=255)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_tls: str = Field(default="starttls", pattern="^(starttls|tls)$")
    imap_host: str | None = Field(default=None, max_length=255)
    imap_port: int = Field(default=993, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=320)
    password: SecretStr


async def _store_secret(ctx: Ctx, name: str, value: str) -> m.SecretReference:
    row = (await ctx.db.execute(scoped(ctx, m.SecretReference).where(m.SecretReference.name == name))).scalar_one_or_none()
    if row is None:
        row = m.SecretReference(tenant_id=ctx.tenant_id, name=name, backend="vault", created_by=ctx.user_id)
        ctx.db.add(row)
    else:
        row.key_version += 1
        row.rotated_at = utcnow()
    row.backend, row.locator = "vault", None
    row.ciphertext = encrypt_str(value, purpose="secret", context=str(ctx.tenant_id))
    remember_secret(value)
    await ctx.db.flush()
    await audit(ctx, "secret.stored", "secret_reference", row.id, {"name": name})
    return row


async def _upsert_account(ctx: Ctx, provider: str, address: str, **fields: Any) -> m.MailAccount:
    address = _norm(address)
    row = (await ctx.db.execute(scoped(ctx, m.MailAccount).where(
        m.MailAccount.provider == provider, m.MailAccount.address == address))).scalar_one_or_none()
    if row is None:
        row = m.MailAccount(tenant_id=ctx.tenant_id, user_id=ctx.user_id, provider=provider, address=address)
        ctx.db.add(row)
    for k, v in fields.items():
        setattr(row, k, v)
    await ctx.db.flush()
    await audit(ctx, "mail_account.connected", "mail_account", row.id, {"provider": provider, "address": address})
    return row


async def connect_sandbox(ctx: Ctx, address: str) -> m.MailAccount:
    """Connect the bundled sandbox mailbox. Mail sent through it never leaves the installation."""
    ctx.require(Role.MEMBER)
    if not _EMAIL_RE.match(address):
        raise Unprocessable("a valid address is required")
    return await _upsert_account(ctx, "sandbox", address, status="connected", can_send=True, verification="sandbox",
                                 config={"base_url": get_settings().sandbox_url}, last_error=None)


SMTP_PORTS = {25, 465, 587, 2525}
IMAP_PORTS = {143, 993}


def mail_host_address(host: str, port: int, *, role: str, local_only: bool) -> str | None:
    """Validate one mail host and return the address the connection must use.

    Runs when an account is saved **and again before every connection**, so a name that is re-pointed
    at a private address after it was saved is refused. The connection is then made to the returned
    address while the host name is kept for TLS verification."""
    allow = {h.lower() for h in get_settings().host_list(get_settings().ssrf_allow_hosts)}
    exempt = host.lower() in allow
    kind, addrs = classify(host, EgressPolicy(purpose="smtp"))
    if kind == "unresolvable" or (kind == "mixed" and not exempt):
        raise Unprocessable(f"mail host '{host}' could not be resolved safely")
    if kind == "local" and not exempt:
        raise Unprocessable(f"mail host '{host}' is a private address; an administrator must allow-list it first")
    if kind != "local" and local_only:
        raise PolicyBlocked("local-only mode is on: external mail servers are blocked", code="local_only")
    if not exempt and port not in (SMTP_PORTS if role == "smtp" else IMAP_PORTS):
        raise Unprocessable(f"port {port} is not a standard {role.upper()} port")
    return addrs[0] if addrs else None


async def connect_smtp(ctx: Ctx, body: SmtpIn) -> m.MailAccount:
    ctx.require(Role.MEMBER)
    local_only = await is_local_only(ctx.db, ctx.tenant_id)
    mail_host_address(body.smtp_host, body.smtp_port, role="smtp", local_only=local_only)
    if body.imap_host:
        mail_host_address(body.imap_host, body.imap_port, role="imap", local_only=local_only)
    ref = await _store_secret(ctx, f"mail:{ctx.user_id}:{_norm(body.address)}", body.password.get_secret_value())
    cfg = body.model_dump(exclude={"password", "address"})
    return await _upsert_account(ctx, "smtp_imap", body.address, status="connected", can_send=True, verification="untested",
                                 config=cfg, secret_ref_id=ref.id, last_error=None)


async def connect_oauth(ctx: Ctx, provider: str, address: str, tokens: dict[str, Any]) -> m.MailAccount:
    """Store the refresh token returned by the provider's OAuth consent (authorization code + PKCE)."""
    if provider not in ("graph", "gmail"):
        raise Unprocessable("unknown provider")
    if not tokens.get("refresh_token"):
        raise Unprocessable("the provider did not return a refresh token (offline access was not granted)")
    ref = await _store_secret(ctx, f"mail:{ctx.user_id}:{provider}:{_norm(address)}", tokens["refresh_token"])
    return await _upsert_account(ctx, provider, address, status="connected", can_send=True, verification="untested",
                                 config={"scopes": tokens.get("scope", "")}, secret_ref_id=ref.id, last_error=None)


async def list_accounts(ctx: Ctx) -> list[m.MailAccount]:
    return list((await ctx.db.execute(scoped(ctx, m.MailAccount).order_by(m.MailAccount.created_at))).scalars())


async def disconnect(ctx: Ctx, account_id: uuid.UUID) -> None:
    acct = await owned(ctx, m.MailAccount, account_id, lock=True, what="mail account")
    acct.status, acct.can_send, acct.secret_ref_id = "disconnected", False, None
    _access_tokens.pop(acct.id, None)
    await audit(ctx, "mail_account.disconnected", "mail_account", acct.id, {"provider": acct.provider})


async def sending_account(ctx: Ctx, account_id: uuid.UUID | None = None) -> m.MailAccount:
    if account_id:
        acct = await owned(ctx, m.MailAccount, account_id, what="mail account")
    else:
        acct = (await ctx.db.execute(scoped(ctx, m.MailAccount).where(
            m.MailAccount.status == "connected", m.MailAccount.can_send.is_(True))
            .order_by(m.MailAccount.created_at).limit(1))).scalar_one_or_none()
    if acct is None or acct.status != "connected" or not acct.can_send:
        raise PolicyBlocked("connect a mailbox that is allowed to send first", code="no_mail_account")
    return acct


async def provider_for(ctx: Ctx, acct: m.MailAccount) -> mailc.MailProvider:
    s = get_settings()
    if acct.provider in _provider_factories:
        return _provider_factories[acct.provider](acct)
    if acct.provider == "sandbox":
        return mailc.SandboxMailProvider(s.sandbox_url)
    tenant_id, ref_id, db = ctx.tenant_id, acct.secret_ref_id, ctx.db
    local_only = await is_local_only(ctx.db, ctx.tenant_id)
    if acct.provider == "smtp_imap":
        cfg = mailc.SmtpImapConfig(**acct.config)
        try:
            pinned = {cfg.smtp_host: mail_host_address(cfg.smtp_host, cfg.smtp_port, role="smtp", local_only=local_only)}
            if cfg.imap_host:
                pinned[cfg.imap_host] = mail_host_address(cfg.imap_host, cfg.imap_port, role="imap",
                                                          local_only=local_only)
        except Unprocessable as e:
            raise PolicyBlocked(e.message, code="mail_host_blocked") from e

        async def secret() -> str:
            return await resolve_secret(db, tenant_id, ref_id, purpose="mail") or ""

        return mailc.SmtpImapProvider(cfg, secret, pinned={k: v for k, v in pinned.items() if v})
    if acct.provider in ("graph", "gmail"):
        client_id = s.oidc_microsoft_client_id if acct.provider == "graph" else s.oidc_google_client_id
        secret_name = s.oidc_microsoft_client_secret_ref if acct.provider == "graph" else s.oidc_google_client_secret_ref
        if not client_id:
            raise PolicyBlocked(f"{acct.provider} is not configured on this installation (no OAuth client id)",
                                code="provider_not_configured")
        acct_id = acct.id

        async def token() -> str:
            cached = _access_tokens.get(acct_id)
            if cached and cached[1] > utcnow() + timedelta(seconds=60):
                return cached[0]
            refresh = await resolve_secret(db, tenant_id, ref_id, purpose="mail")
            if not refresh:
                raise RuntimeError("mail account has no stored authorisation; reconnect it")
            import os

            data = await mailc.exchange_token(acct.provider, client_id=client_id, client_secret=os.environ.get(secret_name) or None,
                                              refresh_token=refresh, tenant=s.oidc_microsoft_tenant)
            _access_tokens[acct_id] = (data["access_token"], utcnow() + timedelta(seconds=int(data.get("expires_in", 3000))))
            return data["access_token"]

        prov: Any = mailc.GraphMailProvider(token) if acct.provider == "graph" else mailc.GmailProvider(token)
        prov.policy.local_only = local_only
        return prov
    raise PolicyBlocked("unsupported mail provider", code="no_mail_provider")


def account_view(a: m.MailAccount) -> dict[str, Any]:
    return {"id": str(a.id), "provider": a.provider, "address": a.address, "status": a.status, "can_send": a.can_send,
            "verification": a.verification, "last_sync_at": a.last_sync_at.isoformat() if a.last_sync_at else None,
            "last_error": a.last_error, "config": {k: v for k, v in (a.config or {}).items() if k != "password"}}


# ----------------------------------------------------------------------------- recruiter CRM


class RecruiterIn(BaseModel):
    email: EmailStr
    name: str = Field(default="", max_length=200)
    phone: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, max_length=200)
    employer_name: str | None = Field(default=None, max_length=200)
    authorized: bool = False
    notes: str = Field(default="", max_length=5000)
    source: str = Field(default="manual", max_length=60)


async def upsert_recruiter(ctx: Ctx, body: RecruiterIn) -> m.Recruiter:
    """Add or update a recruiting contact. ``authorized`` is the candidate's confirmation that this is a
    recruiting contact they may write to; only the candidate can set it."""
    email = _norm(str(body.email))
    if body.authorized and not ctx.human:
        raise Forbidden("only the candidate can authorise a recruiting contact")
    employer = await jobs.ensure_employer(ctx, body.employer_name) if body.employer_name else None
    row = (await ctx.db.execute(scoped(ctx, m.Recruiter).where(m.Recruiter.email == email).with_for_update())).scalar_one_or_none()
    if row is None:
        row = m.Recruiter(tenant_id=ctx.tenant_id, user_id=ctx.user_id, email=email, source=body.source)
        ctx.db.add(row)
    row.name, row.phone, row.title, row.notes = body.name, body.phone, body.title, body.notes
    if employer is not None:
        row.employer_id = employer.id
        dom = email.rsplit("@", 1)[-1]
        if dom not in inbox._FREE_MAIL and dom not in (employer.domains or []):
            employer.domains = [*(employer.domains or []), dom]
    if ctx.human:
        row.authorized = body.authorized
    await ctx.db.flush()
    await audit(ctx, "recruiter.saved", "recruiter", row.id, {"authorized": row.authorized})
    return row


async def set_recruiter(ctx: Ctx, recruiter_id: uuid.UUID, *, authorized: bool | None = None,
                        opted_out: bool | None = None) -> m.Recruiter:
    if not ctx.human:
        raise Forbidden("only the candidate can change a recruiting contact's permissions")
    row = await owned(ctx, m.Recruiter, recruiter_id, lock=True, what="recruiter")
    if authorized is not None:
        row.authorized = authorized
    if opted_out is not None:
        row.opted_out = opted_out
        if opted_out:
            await suppress(ctx, row.email, "opt_out")
    await audit(ctx, "recruiter.permissions", "recruiter", row.id, {"authorized": row.authorized, "opted_out": row.opted_out})
    return row


async def list_recruiters(ctx: Ctx, q: str | None = None) -> list[dict[str, Any]]:
    stmt = select(m.Recruiter, m.Employer.name).outerjoin(m.Employer, m.Employer.id == m.Recruiter.employer_id).where(
        m.Recruiter.tenant_id == ctx.tenant_id, m.Recruiter.user_id == ctx.user_id)
    if q:
        like = f"%{q.strip()[:80]}%"
        stmt = stmt.where(m.Recruiter.name.ilike(like) | m.Recruiter.email.ilike(like) | m.Employer.name.ilike(like))
    rows = (await ctx.db.execute(stmt.order_by(m.Recruiter.name, m.Recruiter.email).limit(1000))).all()
    return [{"id": str(r.id), "name": r.name, "email": r.email, "phone": r.phone, "title": r.title, "employer": emp,
             "employer_id": str(r.employer_id) if r.employer_id else None, "authorized": r.authorized, "opted_out": r.opted_out,
             "source": r.source, "notes": r.notes, "updated_at": r.updated_at.isoformat()} for r, emp in rows]


async def list_employers(ctx: Ctx) -> list[dict[str, Any]]:
    rows = (await ctx.db.execute(scoped(ctx, m.Employer).order_by(m.Employer.name).limit(2000))).scalars().all()
    return [{"id": str(e.id), "name": e.name, "industry": e.industry, "website": e.website, "domains": e.domains,
             "excluded": e.excluded, "research": e.research} for e in rows]


class ResearchItem(BaseModel):
    claim: str = Field(min_length=3, max_length=1000)
    source: str = Field(min_length=2, max_length=200)
    url: str | None = Field(default=None, max_length=600)
    as_of: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class EmployerPatch(BaseModel):
    industry: str | None = None
    website: str | None = None
    domains: list[str] | None = None
    excluded: bool | None = None
    technology: list[str] | None = None
    notes: str | None = None
    research_items: list[ResearchItem] | None = None


async def update_employer(ctx: Ctx, employer_id: uuid.UUID, patch: EmployerPatch) -> m.Employer:
    """Employer research is entered or confirmed by the candidate; every item carries its source and date."""
    e = await owned(ctx, m.Employer, employer_id, lock=True, what="employer")
    for k in ("industry", "website", "excluded"):
        v = getattr(patch, k)
        if v is not None:
            setattr(e, k, v)
    if patch.domains is not None:
        e.domains = sorted({d.strip().lower() for d in patch.domains if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", d.strip().lower())})
    research = dict(e.research or {})
    if patch.technology is not None:
        research["technology"] = patch.technology[:50]
    if patch.notes is not None:
        research["notes"] = patch.notes[:5000]
    if patch.research_items is not None:
        research["items"] = [i.model_dump() for i in patch.research_items][:100]
    e.research = research
    await ctx.db.flush()
    await audit(ctx, "employer.updated", "employer", e.id, {"excluded": e.excluded})
    return e


# ----------------------------------------------------------------------------- suppression


async def suppress(ctx: Ctx, email: str, reason: str, source_message_id: uuid.UUID | None = None) -> bool:
    email = _norm(email)
    res = await ctx.db.execute(pg_insert(m.Suppression).values(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, email=email, reason=reason, source_message_id=source_message_id)
        .on_conflict_do_nothing(index_elements=["tenant_id", "user_id", "email"]))
    if res.rowcount:
        await audit(ctx, "suppression.added", "suppression", None, {"reason": reason, "domain": email.rsplit("@", 1)[-1]})
    await cancel_followups_for_address(ctx, email, reason)
    return bool(res.rowcount)


async def suppressed(ctx: Ctx, addrs: list[str]) -> list[str]:
    if not addrs:
        return []
    rows = (await ctx.db.execute(select(m.Suppression.email).where(
        m.Suppression.tenant_id == ctx.tenant_id, m.Suppression.user_id == ctx.user_id,
        m.Suppression.email.in_([_norm(a) for a in addrs])))).scalars().all()
    return list(rows)


async def list_suppressions(ctx: Ctx) -> list[m.Suppression]:
    return list((await ctx.db.execute(scoped(ctx, m.Suppression).order_by(m.Suppression.created_at.desc()))).scalars())


async def remove_suppression(ctx: Ctx, suppression_id: uuid.UUID) -> None:
    """Only the candidate may lift a suppression, and never one caused by the recipient's own opt-out."""
    if not ctx.human:
        raise Forbidden("only the candidate can remove a suppression")
    row = await owned(ctx, m.Suppression, suppression_id, lock=True, what="suppression")
    if row.reason == "opt_out":
        raise PolicyBlocked("this contact asked not to be contacted; the suppression cannot be removed",
                            code="opt_out_is_permanent")
    await ctx.db.delete(row)
    await audit(ctx, "suppression.removed", "suppression", suppression_id, {"reason": row.reason})


async def cancel_followups_for_address(ctx: Ctx, email: str, reason: str) -> int:
    thread_ids = (await ctx.db.execute(select(m.EmailThread.id).where(
        m.EmailThread.tenant_id == ctx.tenant_id, m.EmailThread.user_id == ctx.user_id,
        m.EmailThread.counterpart == _norm(email)))).scalars().all()
    if not thread_ids:
        return 0
    res = await ctx.db.execute(update(m.FollowUp).where(
        m.FollowUp.tenant_id == ctx.tenant_id, m.FollowUp.user_id == ctx.user_id, m.FollowUp.thread_id.in_(thread_ids),
        m.FollowUp.status.in_(FOLLOWUP_OPEN)).values(status="cancelled", cancel_reason=reason[:60]))
    return res.rowcount or 0


# ----------------------------------------------------------------------------- drafting


class DraftIn(BaseModel):
    kind: str = "application"
    application_id: uuid.UUID | None = None
    to: list[EmailStr] = Field(min_length=1, max_length=5)
    cc: list[EmailStr] = Field(default_factory=list, max_length=5)
    recipient_name: str | None = Field(default=None, max_length=120)
    attach: list[str] = Field(default_factory=list)  # "resume" | "cover_letter" | document ids
    note: str | None = Field(default=None, max_length=2000)
    availability: list[str] = Field(default_factory=list, max_length=8)
    documents: list[str] = Field(default_factory=list, max_length=12)
    questions: list[str] = Field(default_factory=list, max_length=12)
    interview_round: str | None = None
    interview_when: str | None = None
    referrer_name: str | None = None
    amount_text: str | None = Field(default=None, max_length=120)
    joining_on: str | None = Field(default=None, max_length=60)
    reply_to_message_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    sequence_no: int = Field(default=1, ge=1, le=5)


async def _thread_for(ctx: Ctx, *, acct: m.MailAccount, application_id: uuid.UUID | None, counterpart: str, subject: str,
                      employer_id: uuid.UUID | None, reply_to: m.EmailMessage | None) -> m.EmailThread:
    if reply_to is not None:
        return (await ctx.db.execute(scoped(ctx, m.EmailThread).where(m.EmailThread.id == reply_to.thread_id))).scalar_one()
    stmt = scoped(ctx, m.EmailThread).where(m.EmailThread.counterpart == counterpart, m.EmailThread.mail_account_id == acct.id)
    stmt = stmt.where(m.EmailThread.application_id == application_id) if application_id else stmt.where(
        m.EmailThread.application_id.is_(None))
    thread = (await ctx.db.execute(stmt.order_by(m.EmailThread.created_at.desc()).limit(1))).scalar_one_or_none()
    if thread is None:
        rec = (await ctx.db.execute(scoped(ctx, m.Recruiter).where(m.Recruiter.email == counterpart))).scalar_one_or_none()
        thread = m.EmailThread(tenant_id=ctx.tenant_id, user_id=ctx.user_id, mail_account_id=acct.id,
                               application_id=application_id, employer_id=employer_id, recruiter_id=rec.id if rec else None,
                               subject=subject[:500], counterpart=counterpart,
                               match_status="matched" if application_id else "unmatched")
        ctx.db.add(thread)
        await ctx.db.flush()
    return thread


async def _attachments(ctx: Ctx, app: m.Application | None, attach: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in attach:
        doc: m.Document | None = None
        if item in ("resume", "cover_letter"):
            if app is None:
                raise Unprocessable(f"'{item}' can only be attached to an e-mail that belongs to an application")
            st = await apps._package_state(ctx, app)
            rev = st["rrev"] if item == "resume" else st["lrev"]
            if rev is None or rev.pdf_document_id is None:
                raise PolicyBlocked(f"this application has no exported {item.replace('_', ' ')} yet", code="package_not_ready")
            if item == "resume":
                problems = apps.check_resume_belongs(app, st["resume"])
                if problems or rev.export_status != "ok":
                    raise PolicyBlocked("; ".join(problems) or "the resume export is blocked by ATS validation", code="wrong_resume")
            doc = await owned(ctx, m.Document, rev.pdf_document_id, what="document")
        else:
            doc = await owned(ctx, m.Document, item, what="document")
        if doc.deleted_at is not None or doc.scan_status != "clean":
            raise PolicyBlocked("an attachment is deleted or did not pass the file scan", code="attachment_blocked")
        if doc.application_id is not None and (app is None or doc.application_id != app.id):
            raise PolicyBlocked(f"'{doc.filename}' was prepared for a different application", code="wrong_attachment")
        if str(doc.id) not in seen:
            seen.add(str(doc.id))
            out.append({"document_id": str(doc.id), "filename": doc.filename, "sha256": doc.sha256, "size": doc.size, "mime": doc.mime})
    return out


async def create_draft(ctx: Ctx, body: DraftIn, *, created_by_agent: bool = False) -> m.EmailMessage:
    """Draft a recruiter e-mail from verified facts. Nothing is sent."""
    ctx.require(Role.MEMBER)
    if body.kind not in KINDS:
        raise Unprocessable(f"unknown e-mail kind; allowed: {', '.join(KINDS)}")
    acct = await sending_account(ctx, body.account_id)
    app = await owned(ctx, m.Application, body.application_id, what="application") if body.application_id else None
    job = await owned(ctx, m.Job, app.job_id, what="job") if app else None
    reply_to = await owned(ctx, m.EmailMessage, body.reply_to_message_id, what="message") if body.reply_to_message_id else None
    facts = await profile.publishable_facts(ctx)
    jd = (await studio.jd_terms(ctx, job))[0] if job else None
    attachments = await _attachments(ctx, app, body.attach)
    async with agent_run(ctx, "recruiter_communication", input={"kind": body.kind, "application_id": str(app.id) if app else None},
                         application_id=app.id if app else None) as run:
        try:
            draft = draft_email(
                body.kind, facts=facts, jd=jd, recipient_name=body.recipient_name, sequence_no=body.sequence_no,
                attachments=[a["filename"] for a in attachments], interview_round=body.interview_round,
                availability=body.availability, documents=body.documents or [a["filename"] for a in attachments],
                submitted_on=app.submitted_at.date() if app and app.submitted_at else None, note=body.note,
                interview_when=body.interview_when, referrer_name=body.referrer_name, amount_text=body.amount_text,
                questions=body.questions, joining_on=body.joining_on)
        except ValueError as e:
            raise PolicyBlocked(str(e), code="facts_required") from e
        if draft.problems:
            raise Unprocessable("the draft contains personal claims that are not supported by verified facts",
                                code="unsupported_claims", detail=draft.problems)
        to = [_norm(str(a)) for a in body.to]
        subject = draft.subject if reply_to is None or body.kind != "reply" else f"Re: {re.sub(r'^(re:\\s*)+', '', reply_to.subject, flags=re.I)}"
        thread = await _thread_for(ctx, acct=acct, application_id=app.id if app else None, counterpart=to[0], subject=subject,
                                   employer_id=app.employer_id if app else None, reply_to=reply_to)
        msg = m.EmailMessage(
            tenant_id=ctx.tenant_id, user_id=ctx.user_id, thread_id=thread.id, application_id=app.id if app else thread.application_id,
            direction="out", kind=body.kind, from_addr=acct.address, to_addrs=to, cc_addrs=[_norm(str(a)) for a in body.cc],
            subject=subject[:500], body_text=draft.body, body_hash=content_hash(draft.body), attachments=attachments, status="draft",
            in_reply_to=reply_to.provider_message_id if reply_to else None)
        ctx.db.add(msg)
        await ctx.db.flush()
        run.output = {"message_id": str(msg.id), "kind": body.kind, "attachments": len(attachments)}
        run.evidence = [{"fact_id": f} for f in draft.fact_ids]
        run.decision = "draft only; sending requires the candidate's approval"
    await audit(ctx, "email.drafted", "email_message", msg.id, {"kind": body.kind, "by_agent": created_by_agent})
    return msg


class DraftPatch(BaseModel):
    subject: str | None = Field(default=None, max_length=500)
    body: str | None = Field(default=None, max_length=50_000)
    to: list[EmailStr] | None = Field(default=None, min_length=1, max_length=5)
    cc: list[EmailStr] | None = Field(default=None, max_length=5)
    attach: list[str] | None = None


async def edit_draft(ctx: Ctx, message_id: uuid.UUID, patch: DraftPatch) -> m.EmailMessage:
    """Edit an unsent message. Any edit invalidates an approval that was requested or granted for it."""
    msg = await owned(ctx, m.EmailMessage, message_id, lock=True, what="message")
    if msg.direction != "out" or msg.status not in ("draft", "pending_approval", "approved"):
        raise Conflict("only unsent messages can be edited", code="not_editable")
    if patch.subject is not None or patch.body is not None:
        subject = patch.subject if patch.subject is not None else msg.subject
        body = patch.body if patch.body is not None else msg.body_text
        problems = check_draft(subject, body, await profile.publishable_facts(ctx))
        if problems:
            await audit(ctx, "email.edit_rejected", "email_message", msg.id, {"problems": len(problems)})
            await ctx.db.commit()
            raise Unprocessable("the edit adds personal claims that are not supported by verified facts",
                                code="unsupported_claims", detail=problems)
        msg.subject, msg.body_text, msg.body_hash = subject, body, content_hash(body)
    if patch.to is not None:
        msg.to_addrs = [_norm(str(a)) for a in patch.to]
    if patch.cc is not None:
        msg.cc_addrs = [_norm(str(a)) for a in patch.cc]
    if patch.attach is not None:
        app = await owned(ctx, m.Application, msg.application_id, what="application") if msg.application_id else None
        msg.attachments = await _attachments(ctx, app, patch.attach)
    n = await _invalidate_send_approvals(ctx, msg, "message edited")
    msg.status = "draft"
    await ctx.db.flush()
    await audit(ctx, "email.edited", "email_message", msg.id, {"approvals_invalidated": n})
    return msg


async def _invalidate_send_approvals(ctx: Ctx, msg: m.EmailMessage, reason: str) -> int:
    res = await ctx.db.execute(update(m.Approval).where(
        m.Approval.tenant_id == ctx.tenant_id, m.Approval.subject_id == msg.id, m.Approval.action_type == ActionType.SEND_EMAIL,
        m.Approval.status.in_([ApprovalStatus.PENDING, ApprovalStatus.APPROVED]))
        .values(status=ApprovalStatus.INVALIDATED, invalidated_reason=reason[:200]))
    if res.rowcount:
        await audit(ctx, "approval.invalidated", "email_message", msg.id, {"count": res.rowcount, "reason": reason})
    return res.rowcount or 0


async def discard_draft(ctx: Ctx, message_id: uuid.UUID) -> None:
    msg = await owned(ctx, m.EmailMessage, message_id, lock=True, what="message")
    if msg.direction != "out" or msg.status not in ("draft", "pending_approval", "approved", "failed"):
        raise Conflict("only unsent messages can be discarded", code="not_editable")
    await _invalidate_send_approvals(ctx, msg, "message discarded")
    msg.status = "cancelled"
    await ctx.db.execute(update(m.FollowUp).where(m.FollowUp.message_id == msg.id, m.FollowUp.status.in_(FOLLOWUP_OPEN))
                         .values(status="cancelled", cancel_reason="draft discarded"))
    await audit(ctx, "email.discarded", "email_message", msg.id, {})


# ----------------------------------------------------------------------------- validation, approval, dispatch


async def _documents(ctx: Ctx, msg: m.EmailMessage) -> list[m.Document]:
    ids = [uuid.UUID(a["document_id"]) for a in msg.attachments or []]
    if not ids:
        return []
    docs = {d.id: d for d in (await ctx.db.execute(scoped(ctx, m.Document).where(m.Document.id.in_(ids)))).scalars()}
    return [docs[i] for i in ids if i in docs]


async def validate_message(ctx: Ctx, msg: m.EmailMessage) -> list[str]:
    """Recipient, employer, role and attachment checks. Deterministic; run at approval and again at dispatch."""
    problems: list[str] = []
    recipients = [*msg.to_addrs, *msg.cc_addrs]
    if not msg.to_addrs:
        problems.append("no recipient")
    bad = [a for a in recipients if not _EMAIL_RE.match(a)]
    if bad:
        problems.append("invalid recipient address")
    for a in await suppressed(ctx, recipients):
        problems.append(f"{a} is on the suppression list")
    recs = {r.email: r for r in (await ctx.db.execute(scoped(ctx, m.Recruiter).where(m.Recruiter.email.in_(recipients)))).scalars()}
    # anyone who already wrote to the candidate in this thread may be answered
    wrote_in = set((await ctx.db.execute(select(m.EmailMessage.from_addr).where(
        m.EmailMessage.thread_id == msg.thread_id, m.EmailMessage.direction == "in"))).scalars().all())
    app = None
    if msg.application_id:
        app = (await ctx.db.execute(scoped(ctx, m.Application).where(m.Application.id == msg.application_id))).scalar_one_or_none()
    for a in recipients:
        r = recs.get(a)
        if r is not None and r.opted_out:
            problems.append(f"{a} opted out of contact")
        elif a in wrote_in:
            pass
        elif r is None or not r.authorized:
            problems.append(f"{a} is not an authorised recruiting contact")
        if r is not None and app is not None and r.employer_id and app.employer_id and r.employer_id != app.employer_id:
            problems.append(f"{a} belongs to a different employer than this application")
    if app is not None:
        job = (await ctx.db.execute(scoped(ctx, m.Job).where(m.Job.id == app.job_id))).scalar_one()
        text = f"{msg.subject}\n{msg.body_text}".lower()
        others = (await ctx.db.execute(
            select(m.Job.employer_name, m.Job.title).join(m.Application, m.Application.job_id == m.Job.id).where(
                m.Application.tenant_id == ctx.tenant_id, m.Application.user_id == ctx.user_id, m.Application.id != app.id))).all()
        mine = normalize_employer(job.employer_name or "")
        for emp, _title in others:
            other = normalize_employer(emp or "")
            if other and other != mine and len(other) >= 4 and re.search(rf"\b{re.escape(other)}\b", text) and (
                    not mine or not re.search(rf"\b{re.escape(mine)}\b", text)):
                problems.append(f"the text names a different employer ({emp}) than this application ({job.employer_name})")
                break
        if msg.kind == "application" and job.title and job.title.lower() not in text:
            problems.append("the application e-mail does not name the role it applies for")
    docs = {str(d.id): d for d in await _documents(ctx, msg)}
    for a in msg.attachments or []:
        d = docs.get(a["document_id"])
        if d is None or d.deleted_at is not None:
            problems.append(f"attachment '{a['filename']}' no longer exists")
        elif d.sha256 != a["sha256"]:
            problems.append(f"attachment '{a['filename']}' changed after it was attached")
        elif d.application_id is not None and d.application_id != msg.application_id:
            problems.append(f"attachment '{a['filename']}' was prepared for a different application")
    return list(dict.fromkeys(problems))


def binding_for(msg: m.EmailMessage, policy_revision_id: uuid.UUID | None = None) -> Binding:
    return Binding(
        action=ActionType.SEND_EMAIL, recipient=",".join(sorted({*msg.to_addrs, *msg.cc_addrs})),
        application_id=str(msg.application_id) if msg.application_id else None, subject_type="email_message",
        subject_id=str(msg.id), files=[FileBinding(document_id=a["document_id"], sha256=a["sha256"], filename=a["filename"])
                                       for a in msg.attachments or []],
        content_hash=content_hash({"subject": msg.subject, "body": msg.body_text, "from": msg.from_addr,
                                   "in_reply_to": msg.in_reply_to, "kind": msg.kind}),
        policy_revision_id=str(policy_revision_id) if policy_revision_id else None)


async def request_send_approval(ctx: Ctx, message_id: uuid.UUID, *, ttl_hours: int = APPROVAL_TTL_HOURS,
                                policy_revision_id: uuid.UUID | None = None) -> m.Approval:
    msg = await owned(ctx, m.EmailMessage, message_id, lock=True, what="message")
    if msg.direction != "out" or msg.status not in ("draft", "pending_approval", "approved"):
        raise Conflict("this message cannot be submitted for approval", code="not_editable")
    problems = await validate_message(ctx, msg)
    if problems:
        raise PolicyBlocked("the message is not ready to send", code="message_not_ready", detail=problems)
    await _invalidate_send_approvals(ctx, msg, "superseded by a new request")
    binding = binding_for(msg, policy_revision_id)
    approval = m.Approval(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=msg.application_id, action_type=ActionType.SEND_EMAIL,
        target=binding.recipient[:400], subject_type="email_message", subject_id=msg.id, binding=binding.canonical(),
        binding_hash=binding.digest(), policy_revision_id=policy_revision_id, status=ApprovalStatus.PENDING,
        requested_by=ctx.actor, expires_at=utcnow() + timedelta(hours=max(1, min(ttl_hours, 24 * 14))),
        summary={"kind": msg.kind, "subject": msg.subject, "to": msg.to_addrs, "cc": msg.cc_addrs, "from": msg.from_addr,
                 "files": [a["filename"] for a in msg.attachments or []], "preview": msg.body_text[:600]})
    ctx.db.add(approval)
    msg.status = "pending_approval"
    await ctx.db.flush()
    await audit(ctx, "approval.requested", "approval", approval.id, {"message_id": str(msg.id), "binding_hash": approval.binding_hash})
    await notify(ctx, "approval_pending", f"Approval needed: e-mail to {msg.to_addrs[0]}", msg.subject,
                 link=f"/inbox/messages/{msg.id}", dedupe_key=f"approval:{approval.id}")
    return approval


async def on_send_approval(ctx: Ctx, approval: m.Approval) -> dict[str, Any] | None:
    """Called after the candidate decided a send approval. An approved follow-up is dispatched at once;
    every other message waits for an explicit send."""
    msg = (await ctx.db.execute(scoped(ctx, m.EmailMessage).where(m.EmailMessage.id == approval.subject_id).with_for_update())).scalar_one_or_none()
    if msg is None or msg.status not in ("pending_approval", "draft"):
        return None
    if approval.status != ApprovalStatus.APPROVED:
        msg.status = "draft"
        await ctx.db.execute(update(m.FollowUp).where(m.FollowUp.message_id == msg.id, m.FollowUp.status.in_(FOLLOWUP_OPEN))
                             .values(status="cancelled", cancel_reason="approval rejected"))
        return None
    msg.status = "approved"
    await ctx.db.flush()
    is_followup = (await ctx.db.execute(select(m.FollowUp.id).where(m.FollowUp.message_id == msg.id))).first() is not None
    if is_followup:
        try:
            return await send(ctx, msg.id)
        except PolicyBlocked as e:
            await notify(ctx, "followup_blocked", "Follow-up was not sent", e.message, severity="warning",
                         link=f"/inbox/messages/{msg.id}", dedupe_key=f"fublocked:{msg.id}")
    return None


def _send_key(msg: m.EmailMessage, binding_hash: str) -> str:
    return hashlib.sha256(f"send|{msg.tenant_id}|{msg.id}|{binding_hash}".encode()).hexdigest()


async def _out_message(ctx: Ctx, msg: m.EmailMessage, thread: m.EmailThread) -> mailc.OutMessage:
    docs = {str(d.id): d for d in await _documents(ctx, msg)}
    atts = []
    for a in msg.attachments or []:
        d = docs[a["document_id"]]
        atts.append(mailc.Attachment(document_id=a["document_id"], filename=a["filename"], sha256=a["sha256"], size=d.size,
                                     mime=d.mime, content=storage().get(ctx.tenant_id, d.storage_key)))
    return mailc.OutMessage(from_addr=msg.from_addr, to=list(msg.to_addrs), cc=list(msg.cc_addrs), subject=msg.subject,
                            body=msg.body_text, attachments=atts, in_reply_to=msg.in_reply_to,
                            thread_id=thread.provider_thread_id, message_id=msg.provider_message_id)


async def send(ctx: Ctx, message_id: uuid.UUID) -> dict[str, Any]:
    """Dispatch an approved e-mail exactly once (claim -> dispatch -> record), re-checking everything first."""
    msg = await owned(ctx, m.EmailMessage, message_id, lock=True, what="message")
    if msg.direction != "out":
        raise Conflict("only outbound messages can be sent", code="not_outbound")
    if msg.status == "sent":
        return {"state": "already_sent", "message_id": str(msg.id), "provider_message_id": msg.provider_message_id, "dispatched": False}
    if msg.status in OPEN_SEND:
        return {"state": "already_in_progress", "message_id": str(msg.id), "dispatched": False}
    if msg.status in ("cancelled", "bounced"):
        raise Conflict(f"this message is {msg.status}", code="not_sendable")
    thread = (await ctx.db.execute(scoped(ctx, m.EmailThread).where(m.EmailThread.id == msg.thread_id))).scalar_one()
    acct = await sending_account(ctx, thread.mail_account_id)
    provider = await provider_for(ctx, acct)
    try:
        await guard.ensure_external_allowed(ctx, "e-mail", evidence_label=provider.evidence_label)
    except PolicyBlocked as e:
        await audit(ctx, "email.blocked", "email_message", msg.id, {"reason": e.code})
        await ctx.db.commit()
        raise
    approval = (await ctx.db.execute(scoped(ctx, m.Approval).where(
        m.Approval.subject_id == msg.id, m.Approval.action_type == ActionType.SEND_EMAIL,
        m.Approval.status == ApprovalStatus.APPROVED).order_by(m.Approval.decided_at.desc()).with_for_update())).scalars().first()
    if approval is None:
        approval = await _policy_grant(ctx, msg)
    if approval is None:
        guard.count_external("email", "blocked_unapproved")
        await audit(ctx, "email.blocked", "email_message", msg.id, {"reason": "no approval"})
        await ctx.db.commit()
        raise PolicyBlocked("this e-mail has not been approved", code="approval_required")
    binding = binding_for(msg, approval.policy_revision_id)
    chk = approval_rules.check(status=approval.status, approved_binding=approval.binding, approved_hash=approval.binding_hash,
                               expires_at=approval.expires_at, current=binding, now=utcnow())
    problems = await validate_message(ctx, msg)
    if not chk.ok or problems:
        approval.status = ApprovalStatus.EXPIRED if "expired" in " ".join(chk.reasons) else ApprovalStatus.INVALIDATED
        approval.invalidated_reason = "; ".join(chk.reasons + problems)[:200]
        msg.status = "draft"
        guard.count_external("email", "blocked_stale_approval")
        await audit(ctx, "email.blocked", "email_message", msg.id, {"reason": "stale approval", "detail": chk.reasons + problems})
        await ctx.db.commit()
        raise PolicyBlocked("the approval no longer matches what would be sent; request a new approval",
                            code="approval_stale", detail=chk.reasons + problems)
    day = await guard.take_daily_cap(ctx, "email")
    key = _send_key(msg, approval.binding_hash)
    msg.idempotency_key = key
    if not msg.provider_message_id:
        # fixed before the first attempt so that a later lookup can find exactly this message
        msg.provider_message_id = make_msgid(idstring=key[:16], domain=msg.from_addr.rsplit("@", 1)[-1] or "localhost")
    msg.status, msg.error = "sending", None
    approval.status, approval.consumed_at = ApprovalStatus.CONSUMED, utcnow()
    out = await _out_message(ctx, msg, thread)
    await audit(ctx, "email.claimed", "email_message", msg.id, {"provider": acct.provider, "to_count": len(out.to) + len(out.cc)})
    msg_id = msg.id
    await ctx.db.commit()  # the claim is durable before any external call
    result = await provider.send(out, key)
    return await _record_send(ctx, msg_id, result.outcome, provider_message_id=result.message_id, thread_ref=result.thread_id,
                              detail=result.detail, evidence_label=provider.evidence_label, cap_day=day)


async def _policy_grant(ctx: Ctx, msg: m.EmailMessage) -> m.Approval | None:
    """Policy-based sending: only for the running policy and only for the application e-mail of a job that
    policy selected (see ``guard.policy_grant``). Replies, follow-ups and anything else always need approval."""
    if msg.kind != "application" or msg.application_id is None:
        return None
    job_id = (await ctx.db.execute(select(m.Application.job_id).where(
        m.Application.id == msg.application_id, m.Application.tenant_id == ctx.tenant_id,
        m.Application.user_id == ctx.user_id))).scalar_one_or_none()
    grant = await guard.policy_grant(ctx, "send_email", job_id)
    if grant is None:
        return None
    rev = grant.revision
    problems = await validate_message(ctx, msg)
    if problems:
        raise PolicyBlocked("the message is not ready to send", code="message_not_ready", detail=problems)
    binding = binding_for(msg, rev.id)
    approval = m.Approval(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=msg.application_id, action_type=ActionType.SEND_EMAIL,
        target=binding.recipient[:400], subject_type="email_message", subject_id=msg.id, binding=binding.canonical(),
        binding_hash=binding.digest(), policy_revision_id=rev.id, status=ApprovalStatus.APPROVED,
        requested_by=f"policy:{rev.policy_id}", decided_by=ctx.user_id, decided_at=utcnow(),
        decision_note=f"granted by policy revision {rev.revision_no} which the candidate explicitly enabled",
        expires_at=utcnow() + timedelta(hours=1), summary={"kind": msg.kind, "subject": msg.subject, "to": msg.to_addrs})
    ctx.db.add(approval)
    await ctx.db.flush()
    return approval


async def _record_send(ctx: Ctx, message_id: uuid.UUID, outcome: str, *, provider_message_id: str | None, thread_ref: str | None,
                       detail: str, evidence_label: str, cap_day: Any = None) -> dict[str, Any]:
    msg = await owned(ctx, m.EmailMessage, message_id, lock=True, what="message")
    thread = (await ctx.db.execute(scoped(ctx, m.EmailThread).where(m.EmailThread.id == msg.thread_id).with_for_update())).scalar_one()
    now = utcnow()
    if outcome == "accepted":
        msg.status, msg.sent_at, msg.error, msg.evidence_label = "sent", now, None, evidence_label
        if provider_message_id:
            msg.provider_message_id = provider_message_id
        if thread_ref and not thread.provider_thread_id:
            thread.provider_thread_id = thread_ref
        thread.last_message_at = now
        await ctx.db.execute(update(m.FollowUp).where(m.FollowUp.message_id == msg.id, m.FollowUp.status.in_(FOLLOWUP_OPEN))
                             .values(status="sent"))
        guard.count_external("email", "sent")
        await audit(ctx, "email.sent", "email_message", msg.id, {"evidence": evidence_label, "kind": msg.kind})
        await emit(ctx, Topic.EMAIL_SENT, {"message_id": str(msg.id), "application_id": str(msg.application_id) if msg.application_id else None,
                                           "kind": msg.kind}, dedupe_key=f"email-sent:{msg.id}")
        if msg.kind == "application" and msg.application_id:
            await apps.record_email_submission(ctx, msg.application_id, message_ref=msg.provider_message_id or str(msg.id),
                                               evidence_label=evidence_label)
    elif outcome == "rejected":
        msg.status, msg.error = "draft", detail[:1000]
        if cap_day is not None:
            await guard.give_back_cap(ctx, "email", cap_day)
        guard.count_external("email", "rejected")
        await audit(ctx, "email.rejected", "email_message", msg.id, {"detail": detail[:300]})
        await notify(ctx, "email_failed", "E-mail was not sent", detail[:300], severity="warning",
                     link=f"/inbox/messages/{msg.id}", dedupe_key=f"mailfail:{msg.id}:{now.date()}")
    else:
        msg.status, msg.error = "uncertain", detail[:1000]
        guard.count_external("email", "uncertain")
        await audit(ctx, "email.uncertain", "email_message", msg.id, {"detail": detail[:300]})
        await notify(ctx, "email_uncertain", "E-mail delivery is uncertain",
                     "The mail service did not confirm. It will be checked before anything is sent again.", severity="warning",
                     link=f"/inbox/messages/{msg.id}", dedupe_key=f"mailunc:{msg.id}")
    await ctx.db.flush()
    return {"state": msg.status, "message_id": str(msg.id), "provider_message_id": msg.provider_message_id,
            "dispatched": True, "detail": detail or None, "evidence_label": msg.evidence_label}


async def reconcile_message(ctx: Ctx, message_id: uuid.UUID) -> dict[str, Any]:
    """Resolve an uncertain or interrupted send by asking the mail service. A provider without a lookup
    (plain SMTP) is never retried automatically."""
    msg = await owned(ctx, m.EmailMessage, message_id, lock=True, what="message")
    if msg.status not in OPEN_SEND:
        return {"state": msg.status, "message_id": str(msg.id), "dispatched": False}
    thread = (await ctx.db.execute(scoped(ctx, m.EmailThread).where(m.EmailThread.id == msg.thread_id))).scalar_one()
    acct = await sending_account(ctx, thread.mail_account_id)
    provider = await provider_for(ctx, acct)
    await guard.ensure_external_allowed(ctx, "e-mail", evidence_label=provider.evidence_label)
    out = await _out_message(ctx, msg, thread)
    key, msg_id = msg.idempotency_key or "", msg.id
    if msg.status == "sending":
        msg.status = "uncertain"
    await ctx.db.commit()
    found = await provider.lookup(key, out)
    if found.outcome == "found":
        return await _record_send(ctx, msg_id, "accepted", provider_message_id=found.message_id, thread_ref=found.thread_id,
                                  detail="confirmed by reconciliation", evidence_label=provider.evidence_label)
    if found.outcome == "unavailable" or not provider.supports_lookup:
        await audit(ctx, "email.reconcile_pending", "email_message", msg_id, {"detail": found.detail})
        await notify(ctx, "email_manual_check", "Please check whether this e-mail was sent",
                     "The mail service cannot confirm delivery. Check your Sent folder, then mark the result.",
                     severity="warning", link=f"/inbox/messages/{msg_id}", dedupe_key=f"mailmanual:{msg_id}")
        return {"state": "uncertain", "message_id": str(msg_id), "dispatched": False,
                "detail": "delivery could not be confirmed; nothing was re-sent"}
    await audit(ctx, "email.redispatch_after_reconcile", "email_message", msg_id, {})
    await ctx.db.commit()
    result = await provider.send(out, key)
    return await _record_send(ctx, msg_id, result.outcome, provider_message_id=result.message_id, thread_ref=result.thread_id,
                              detail=result.detail, evidence_label=provider.evidence_label)


async def resolve_uncertain(ctx: Ctx, message_id: uuid.UUID, sent: bool) -> m.EmailMessage:
    """The candidate checked their mailbox and states what happened."""
    if not ctx.human:
        raise Forbidden("only the candidate can resolve an uncertain delivery")
    msg = await owned(ctx, m.EmailMessage, message_id, lock=True, what="message")
    if msg.status != "uncertain":
        raise Conflict("this message is not uncertain", code="not_uncertain")
    if sent:
        await _record_send(ctx, msg.id, "accepted", provider_message_id=None, thread_ref=None,
                           detail="confirmed by the candidate", evidence_label="manual")
    else:
        msg.status, msg.error = "draft", "candidate confirmed it was not sent"
        await audit(ctx, "email.confirmed_not_sent", "email_message", msg.id, {})
    return msg


async def reconcile_due_mail(ctx: Ctx, *, stale_after_s: int = 120) -> list[dict[str, Any]]:
    now = utcnow()
    ids = (await ctx.db.execute(select(m.EmailMessage.id).where(
        m.EmailMessage.tenant_id == ctx.tenant_id, m.EmailMessage.user_id == ctx.user_id, m.EmailMessage.direction == "out",
        or_(m.EmailMessage.status == "uncertain",
            (m.EmailMessage.status == "sending") & (m.EmailMessage.updated_at < now - timedelta(seconds=stale_after_s)))))).scalars().all()
    out = []
    for mid in ids:
        try:
            out.append(await reconcile_message(ctx, mid))
        except PolicyBlocked as e:
            out.append({"message_id": str(mid), "state": "blocked", "detail": e.message})
        await ctx.db.commit()
    return out


# ----------------------------------------------------------------------------- inbound


async def _app_refs(ctx: Ctx) -> list[inbox.AppRef]:
    rows = (await ctx.db.execute(
        select(m.Application, m.Job, m.Employer).join(m.Job, m.Job.id == m.Application.job_id)
        .outerjoin(m.Employer, m.Employer.id == m.Application.employer_id)
        .where(m.Application.tenant_id == ctx.tenant_id, m.Application.user_id == ctx.user_id,
               m.Application.status != AppStatus.CLOSED).limit(2000))).all()
    if not rows:
        return []
    app_ids = [a.id for a, _, _ in rows]
    refs: dict[uuid.UUID, list[str]] = {}
    for app_id, ref in (await ctx.db.execute(select(m.SubmissionAttempt.application_id, m.SubmissionAttempt.external_ref).where(
            m.SubmissionAttempt.application_id.in_(app_ids), m.SubmissionAttempt.external_ref.is_not(None)))).all():
        refs.setdefault(app_id, []).append(ref)
    threads: dict[uuid.UUID, list[str]] = {}
    for app_id, tid in (await ctx.db.execute(select(m.EmailThread.application_id, m.EmailThread.provider_thread_id).where(
            m.EmailThread.application_id.in_(app_ids), m.EmailThread.provider_thread_id.is_not(None)))).all():
        threads.setdefault(app_id, []).append(tid)
    mids: dict[uuid.UUID, list[str]] = {}
    for app_id, mid in (await ctx.db.execute(select(m.EmailMessage.application_id, m.EmailMessage.provider_message_id).where(
            m.EmailMessage.application_id.in_(app_ids), m.EmailMessage.direction == "out",
            m.EmailMessage.provider_message_id.is_not(None)))).all():
        mids.setdefault(app_id, []).append(mid)
    recs: dict[uuid.UUID, list[str]] = {}
    for emp_id, email in (await ctx.db.execute(select(m.Recruiter.employer_id, m.Recruiter.email).where(
            m.Recruiter.tenant_id == ctx.tenant_id, m.Recruiter.user_id == ctx.user_id, m.Recruiter.employer_id.is_not(None)))).all():
        recs.setdefault(emp_id, []).append(email)
    return [inbox.AppRef(application_id=str(a.id), employer=j.employer_name or "", employer_domains=list(e.domains or []) if e else [],
                         title=j.title, status=a.status, recruiter_emails=recs.get(a.employer_id, []) if a.employer_id else [],
                         external_refs=refs.get(a.id, []), thread_ids=threads.get(a.id, []), message_ids=mids.get(a.id, []))
            for a, j, e in rows]


async def sync_inbox(ctx: Ctx, account_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Fetch new inbound mail for the user's connected mailboxes and process it."""
    stmt = scoped(ctx, m.MailAccount).where(m.MailAccount.status == "connected")
    if account_id:
        stmt = stmt.where(m.MailAccount.id == account_id)
    summary: dict[str, Any] = {"fetched": 0, "new": 0, "by_class": {}, "needs_review": 0, "errors": []}
    for acct in (await ctx.db.execute(stmt)).scalars().all():
        try:
            provider = await provider_for(ctx, acct)
            items, cursor = await provider.fetch(acct.address, dict(acct.sync_cursor or {}))
        except Exception as e:  # noqa: BLE001 - a failing mailbox must not stop the others
            acct.last_error = f"{type(e).__name__}"[:300]
            summary["errors"].append({"account": acct.address, "error": type(e).__name__})
            continue
        summary["fetched"] += len(items)
        for im in items:
            res = await ingest(ctx, acct, im)
            if res is not None:
                summary["new"] += 1
                summary["by_class"][res["classification"]] = summary["by_class"].get(res["classification"], 0) + 1
                summary["needs_review"] += int(res["needs_review"])
        acct.sync_cursor, acct.last_sync_at, acct.last_error = cursor, utcnow(), None
        await ctx.db.commit()
    return summary


async def ingest(ctx: Ctx, acct: m.MailAccount, im: mailc.InMessage, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Store, classify, match and act on one inbound message. Idempotent on the provider message id."""
    now = now or utcnow()
    if not im.provider_message_id:
        return None
    exists = (await ctx.db.execute(select(m.EmailMessage.id).where(
        m.EmailMessage.tenant_id == ctx.tenant_id, m.EmailMessage.user_id == ctx.user_id, m.EmailMessage.direction == "in",
        m.EmailMessage.provider_message_id == im.provider_message_id))).first()
    if exists:
        return None
    sender = _norm(im.from_addr)
    async with agent_run(ctx, "inbox_classification", input={"from_domain": sender.rsplit("@", 1)[-1]}) as run:
        prefs = await profile.get_prefs(ctx)
        cls = inbox.classify_email(subject=im.subject, body=im.body, from_addr=sender, headers=im.headers, now=now,
                                   default_tz=getattr(prefs, "timezone", None) or get_settings().default_timezone)
        parent = None
        if im.in_reply_to:
            parent = (await ctx.db.execute(scoped(ctx, m.EmailMessage).where(
                m.EmailMessage.direction == "out", m.EmailMessage.provider_message_id == im.in_reply_to))).scalar_one_or_none()
        thread = None
        if parent is not None:
            thread = (await ctx.db.execute(scoped(ctx, m.EmailThread).where(m.EmailThread.id == parent.thread_id).with_for_update())).scalar_one()
        elif im.thread_id:
            thread = (await ctx.db.execute(scoped(ctx, m.EmailThread).where(
                m.EmailThread.provider_thread_id == im.thread_id, m.EmailThread.mail_account_id == acct.id)
                .order_by(m.EmailThread.created_at).limit(1).with_for_update())).scalar_one_or_none()
        match = inbox.match_application(from_addr=sender, subject=im.subject, body=im.body, in_reply_to=im.in_reply_to,
                                        thread_id=im.thread_id, apps=await _app_refs(ctx))
        if cls.label in (EmailClass.BOUNCE, EmailClass.JOB_ALERT):
            # a bounce belongs to the message that bounced; an alert belongs to no application
            match = inbox.MatchResult(status="matched" if parent is not None and parent.application_id else "unmatched",
                                      application_id=str(parent.application_id) if parent is not None and parent.application_id else None)
        app_id = uuid.UUID(match.application_id) if match.status == "matched" and match.application_id else None
        if thread is None:
            thread = m.EmailThread(tenant_id=ctx.tenant_id, user_id=ctx.user_id, mail_account_id=acct.id, subject=im.subject[:500],
                                   provider_thread_id=im.thread_id, counterpart=sender, application_id=app_id)
            ctx.db.add(thread)
            await ctx.db.flush()
        elif thread.application_id is None and app_id is not None:
            thread.application_id = app_id
        elif thread.application_id is not None and app_id is None and match.status != "ambiguous":
            app_id = thread.application_id
        thread.classification, thread.last_message_at = cls.label, im.received_at or now
        thread.match_status = "matched" if app_id else match.status
        thread.match_candidates = match.candidates if match.status == "ambiguous" else []
        msg = m.EmailMessage(
            tenant_id=ctx.tenant_id, user_id=ctx.user_id, thread_id=thread.id, application_id=app_id, direction="in",
            kind="reply" if parent is not None else "inbound", provider_message_id=im.provider_message_id, in_reply_to=im.in_reply_to,
            from_addr=sender, to_addrs=[_norm(a) for a in im.to], subject=im.subject[:500], body_text=im.body,
            body_hash=content_hash(im.body), status="received", classification=cls.label,
            classification_confidence=cls.confidence, classification_evidence=cls.evidence[:5],
            injection_flags=cls.injection_flags, received_at=im.received_at or now, evidence_label=acct.verification
            if acct.verification in ("sandbox", "mock", "live") else None)
        ctx.db.add(msg)
        await ctx.db.flush()
        effects = await _apply_inbound(ctx, acct, thread, msg, cls, match, app_id, parent, now)
        needs_review = match.status == "ambiguous" or bool(cls.injection_flags) or (
            cls.label not in (EmailClass.OTHER, EmailClass.JOB_ALERT, EmailClass.BOUNCE) and app_id is None) or (
            app_id is not None and not cls.may_change_state and cls.label != EmailClass.OTHER)
        if needs_review:
            thread.status = "review"  # stays in the review queue until the candidate resolves it
            await notify(ctx, "inbox_review", "An e-mail needs your review",
                         f"{cls.label.replace('_', ' ')} from {sender}: {match.reason or 'classification is uncertain'}"[:500],
                         severity="warning", link=f"/inbox/threads/{thread.id}", dedupe_key=f"inboxreview:{msg.id}")
        if cls.injection_flags:
            await audit(ctx, "inbound.injection_flagged", "email_message", msg.id,
                        {"patterns": [f["pattern"] for f in cls.injection_flags]})
        run.output = {"classification": cls.label, "confidence": cls.confidence, "match": thread.match_status, "effects": effects}
        run.evidence = [{"excerpt": e} for e in cls.evidence[:3]]
        run.decision = ("state changed by deterministic rule" if effects else "no state change")
    await emit(ctx, Topic.EMAIL_RECEIVED, {"message_id": str(msg.id), "application_id": str(app_id) if app_id else None,
                                           "classification": cls.label}, dedupe_key=f"email-in:{msg.id}")
    return {"message_id": str(msg.id), "classification": cls.label, "confidence": cls.confidence, "match": thread.match_status,
            "application_id": str(app_id) if app_id else None, "effects": effects, "needs_review": needs_review}


async def _move(ctx: Ctx, app: m.Application, target: str, reason: str, effects: list[str]) -> bool:
    if app.status != target and can_transition(app.status, target):
        await apps.transition(ctx, app, target, reason=reason)
        effects.append(f"status:{target}")
        return True
    return False


async def _apply_inbound(ctx: Ctx, acct: m.MailAccount, thread: m.EmailThread, msg: m.EmailMessage, cls: inbox.Classification,
                         match: inbox.MatchResult, app_id: uuid.UUID | None, parent: m.EmailMessage | None,
                         now: datetime) -> list[str]:
    effects: list[str] = []
    label = cls.label
    if label == EmailClass.BOUNCE:
        if parent is None:
            # nothing we sent matches this report: anyone can forge one, so it changes no state
            await notify(ctx, "bounce_unmatched", "A delivery report could not be matched",
                         "It does not correspond to a message sent from here, so no address was suppressed.",
                         severity="info", link=f"/inbox/threads/{thread.id}", dedupe_key=f"bounceunmatched:{msg.id}")
            return ["bounce:unmatched"]
        sent_to = {_norm(a) for a in [*(parent.to_addrs or []), *(parent.cc_addrs or [])]}
        failed = [a for a in (cls.failed_recipients or sorted(sent_to)) if _norm(a) in sent_to]
        if parent.status == "sent":
            parent.status, parent.error = "bounced", (cls.evidence[0] if cls.evidence else "bounced")[:1000]
            effects.append("message:bounced")
        if cls.permanent_bounce is True:
            for a in failed:
                await suppress(ctx, a, "permanent_bounce", msg.id)
                effects.append("suppressed")
        elif failed:
            await notify(ctx, "bounce_temporary", "An e-mail bounced temporarily",
                         "The address was not suppressed because the failure does not look permanent.", severity="warning",
                         link=f"/inbox/threads/{thread.id}", dedupe_key=f"softbounce:{msg.id}")
        return effects
    if label == EmailClass.OPT_OUT and cls.may_change_state and not cls.automated:
        await suppress(ctx, msg.from_addr, "opt_out", msg.id)
        await ctx.db.execute(update(m.Recruiter).where(
            m.Recruiter.tenant_id == ctx.tenant_id, m.Recruiter.user_id == ctx.user_id, m.Recruiter.email == msg.from_addr)
            .values(opted_out=True))
        effects.append("suppressed:opt_out")
        return effects
    if label == EmailClass.JOB_ALERT:
        items = importers.parse_alert_email(msg.subject, msg.body_text, sender=msg.from_addr, received_at=msg.received_at)
        if items:
            res = await jobs.import_jobs(ctx, items)
            effects.append(f"jobs_imported:{res.get('created', 0)}")
        return effects
    if app_id is None:
        return effects
    app = await owned(ctx, m.Application, app_id, lock=True, what="application")
    human_reply = not cls.automated
    if label != EmailClass.RECEIPT and (human_reply or label != EmailClass.OTHER):
        n = await apps.cancel_followups(ctx, app.id, reason=f"reply:{label}")
        if n:
            effects.append(f"followups_cancelled:{n}")
    if label == EmailClass.RECEIPT:
        await ctx.db.execute(pg_insert(m.SubmissionReceipt).values(
            tenant_id=ctx.tenant_id, application_id=app.id, kind="email_receipt", external_ref=msg.provider_message_id[:200],
            evidence_label=msg.evidence_label or "live", payload={"from_domain": msg.from_addr.rsplit("@", 1)[-1]})
            .on_conflict_do_nothing(index_elements=["application_id", "kind", "external_ref"]))
        effects.append("receipt_recorded")
        return effects
    if AppStatus(app.status) not in POST_SUBMISSION:
        return effects  # replies never move an application that has not been submitted
    if not cls.may_change_state:
        # What kind of reply this is, is not certain enough to act on. That a person at the employer replied to
        # this application's thread is not a judgement, so a submitted application becomes "responded" - never more.
        if human_reply and app.status == AppStatus.SUBMITTED:
            await _move(ctx, app, AppStatus.RESPONDED, "reply received", effects)
        return effects
    if label == EmailClass.REJECTION:
        await _move(ctx, app, AppStatus.REJECTED, "rejection e-mail", effects)
    elif label == EmailClass.OFFER:
        await _move(ctx, app, AppStatus.OFFER, "offer e-mail", effects)
    elif label in (EmailClass.SHORTLIST, EmailClass.ASSESSMENT):
        await _move(ctx, app, AppStatus.SCREENING, f"{label} e-mail", effects)
    elif label == EmailClass.DOCUMENT_REQUEST:
        await _move(ctx, app, AppStatus.RESPONDED, "document request", effects)
    elif label == EmailClass.INTERVIEW:
        from . import interview as interview_domain

        res = await interview_domain.on_invitation(ctx, app, msg, cls)
        effects.extend(res)
    elif label == EmailClass.OTHER and human_reply:
        await _move(ctx, app, AppStatus.RESPONDED, "reply received", effects)
    return effects


async def resolve_thread(ctx: Ctx, thread_id: uuid.UUID, application_id: uuid.UUID | None) -> m.EmailThread:
    """The candidate assigns an ambiguous thread to an application (or to none). No status is changed
    automatically: the candidate moves the application themselves."""
    if not ctx.human:
        raise Forbidden("only the candidate can resolve an ambiguous thread")
    thread = await owned(ctx, m.EmailThread, thread_id, lock=True, what="thread")
    if application_id is not None:
        await owned(ctx, m.Application, application_id, what="application")
    thread.application_id = application_id
    thread.match_status, thread.match_candidates = ("matched" if application_id else "unmatched"), []
    thread.status = "open"  # reviewed
    await ctx.db.execute(update(m.EmailMessage).where(m.EmailMessage.thread_id == thread.id, m.EmailMessage.tenant_id == ctx.tenant_id)
                         .values(application_id=application_id))
    await audit(ctx, "thread.resolved", "email_thread", thread.id, {"application_id": str(application_id) if application_id else None})
    return thread


# ----------------------------------------------------------------------------- follow-ups


async def followup_target(ctx: Ctx, app: m.Application) -> tuple[m.EmailThread | None, str | None]:
    """Who a follow-up would go to: the recipient of the application e-mail, else the application's
    e-mail recipient when it is an authorised recruiting contact."""
    sent = (await ctx.db.execute(scoped(ctx, m.EmailMessage).where(
        m.EmailMessage.application_id == app.id, m.EmailMessage.direction == "out", m.EmailMessage.status == "sent")
        .order_by(m.EmailMessage.sent_at).limit(1))).scalar_one_or_none()
    if sent is not None:
        thread = (await ctx.db.execute(scoped(ctx, m.EmailThread).where(m.EmailThread.id == sent.thread_id))).scalar_one()
        return thread, sent.to_addrs[0]
    if app.recipient and _EMAIL_RE.match(app.recipient):
        return None, _norm(app.recipient)
    return None, None


async def schedule_followups(ctx: Ctx, application_id: uuid.UUID, *, initial_at: datetime | None = None) -> dict[str, Any]:
    """Schedule follow-ups counted in business days from the initial contact. Idempotent per application."""
    app = await owned(ctx, m.Application, application_id, lock=True, what="application")
    if app.status != AppStatus.SUBMITTED:
        return {"scheduled": 0, "reason": f"application is {app.status}"}
    thread, to = await followup_target(ctx, app)
    if to is None:
        return {"scheduled": 0, "reason": "no recruiting contact to follow up with"}
    if await suppressed(ctx, [to]):
        return {"scheduled": 0, "reason": "contact is suppressed"}
    limits, tz = await guard.effective_limits(ctx)
    initial = initial_at or app.submitted_at or utcnow()
    n = 0
    for i, due in enumerate(followup_due_dates(initial, limits, tz), start=1):
        res = await ctx.db.execute(pg_insert(m.FollowUp).values(
            tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=app.id, thread_id=thread.id if thread else None,
            sequence_no=i, due_at=due, status="scheduled").on_conflict_do_nothing(index_elements=["application_id", "sequence_no"]))
        n += res.rowcount or 0
    if n:
        await audit(ctx, "followups.scheduled", "application", app.id, {"count": n})
    return {"scheduled": n, "to": to, "max": limits.max_followups}


async def process_due_followups(ctx: Ctx, now: datetime | None = None) -> list[dict[str, Any]]:
    """Turn due follow-ups into drafts awaiting approval. Eligibility is re-checked at the due time: a
    reply, rejection, closure, opt-out, bounce or limit cancels the follow-up instead."""
    now = now or utcnow()
    out: list[dict[str, Any]] = []
    acct_flags = await tenant_flags(ctx.db, ctx.tenant_id)
    if acct_flags.emergency_stop:
        return [{"state": "held", "reason": "emergency stop is active"}]
    rows = (await ctx.db.execute(scoped(ctx, m.FollowUp).where(m.FollowUp.status == "scheduled", m.FollowUp.due_at <= now)
                                 .order_by(m.FollowUp.due_at).limit(100).with_for_update(skip_locked=True))).scalars().all()
    limits, _ = await guard.effective_limits(ctx)
    for fu in rows:
        app = await owned(ctx, m.Application, fu.application_id, lock=True, what="application")

        def cancel(reason: str, fu: m.FollowUp = fu) -> None:
            fu.status, fu.cancel_reason = "cancelled", reason[:60]
            out.append({"follow_up_id": str(fu.id), "state": "cancelled", "reason": reason})

        if app.status != AppStatus.SUBMITTED:
            cancel(f"status:{app.status}")
            continue
        if fu.sequence_no > limits.max_followups:
            cancel("limit")
            continue
        thread, to = await followup_target(ctx, app)
        if to is None:
            cancel("no contact")
            continue
        if await suppressed(ctx, [to]):
            cancel("suppressed")
            continue
        replied = (await ctx.db.execute(select(func.count()).select_from(m.EmailMessage).where(
            m.EmailMessage.application_id == app.id, m.EmailMessage.direction == "in",
            m.EmailMessage.classification.notin_([EmailClass.RECEIPT, EmailClass.BOUNCE, EmailClass.JOB_ALERT])))).scalar_one()
        if replied:
            cancel("reply received")
            continue
        try:
            last_out = (await ctx.db.execute(scoped(ctx, m.EmailMessage).where(
                m.EmailMessage.application_id == app.id, m.EmailMessage.direction == "out", m.EmailMessage.status == "sent")
                .order_by(m.EmailMessage.sent_at.desc()).limit(1))).scalar_one_or_none()
            agent_ctx = ctx.as_actor("agent", "follow_ups")
            msg = await create_draft(agent_ctx, DraftIn(kind="follow_up", application_id=app.id, to=[to], sequence_no=fu.sequence_no,
                                                        reply_to_message_id=last_out.id if last_out else None), created_by_agent=True)
            approval = await request_send_approval(agent_ctx, msg.id)
            fu.status, fu.message_id = "awaiting_approval", msg.id
            out.append({"follow_up_id": str(fu.id), "state": "awaiting_approval", "message_id": str(msg.id),
                        "approval_id": str(approval.id)})
        except (PolicyBlocked, Unprocessable) as e:
            cancel(e.code)
    await ctx.db.flush()
    return out


async def list_followups(ctx: Ctx, application_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    stmt = scoped(ctx, m.FollowUp)
    if application_id:
        stmt = stmt.where(m.FollowUp.application_id == application_id)
    rows = (await ctx.db.execute(stmt.order_by(m.FollowUp.due_at).limit(500))).scalars().all()
    return [{"id": str(f.id), "application_id": str(f.application_id), "sequence_no": f.sequence_no, "due_at": f.due_at.isoformat(),
             "status": f.status, "cancel_reason": f.cancel_reason, "message_id": str(f.message_id) if f.message_id else None}
            for f in rows]


# ----------------------------------------------------------------------------- calendar


class EventIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    starts_at: datetime
    ends_at: datetime | None = None
    timezone: str = "Asia/Kolkata"
    location: str | None = Field(default=None, max_length=500)
    platform: str | None = Field(default=None, max_length=30)
    application_id: uuid.UUID | None = None
    interview_id: uuid.UUID | None = None
    reminder_minutes: int = Field(default=60, ge=0, le=7 * 24 * 60)


async def create_event(ctx: Ctx, body: EventIn, *, source_message_id: uuid.UUID | None = None) -> m.CalendarEvent:
    if body.application_id:
        await owned(ctx, m.Application, body.application_id, what="application")
    starts = body.starts_at if body.starts_at.tzinfo else body.starts_at.replace(tzinfo=UTC)
    ends = body.ends_at or starts + timedelta(hours=1)
    if ends <= starts:
        raise Unprocessable("the event must end after it starts")
    ev = m.CalendarEvent(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, application_id=body.application_id, interview_id=body.interview_id,
        provider="internal", provider_event_id=f"cp-{uuid.uuid4().hex}", title=body.title, starts_at=starts, ends_at=ends,
        timezone=body.timezone, location=body.location, platform=body.platform, status="confirmed",
        reminder_at=starts - timedelta(minutes=body.reminder_minutes) if body.reminder_minutes else None,
        source_message_id=source_message_id)
    ctx.db.add(ev)
    await ctx.db.flush()
    await audit(ctx, "calendar.event_created", "calendar_event", ev.id, {"application_id": str(body.application_id) if body.application_id else None})
    return ev


async def list_events(ctx: Ctx, *, upcoming_only: bool = False) -> list[dict[str, Any]]:
    stmt = scoped(ctx, m.CalendarEvent)
    if upcoming_only:
        stmt = stmt.where(m.CalendarEvent.starts_at >= utcnow() - timedelta(hours=2), m.CalendarEvent.status != "cancelled")
    rows = (await ctx.db.execute(stmt.order_by(m.CalendarEvent.starts_at).limit(500))).scalars().all()
    return [event_view(e) for e in rows]


def event_view(e: m.CalendarEvent) -> dict[str, Any]:
    return {"id": str(e.id), "title": e.title, "starts_at": e.starts_at.isoformat(), "ends_at": e.ends_at.isoformat() if e.ends_at else None,
            "timezone": e.timezone, "location": e.location, "platform": e.platform, "status": e.status,
            "application_id": str(e.application_id) if e.application_id else None,
            "interview_id": str(e.interview_id) if e.interview_id else None, "provider": e.provider,
            "reminder_at": e.reminder_at.isoformat() if e.reminder_at else None,
            "reminder_sent_at": e.reminder_sent_at.isoformat() if e.reminder_sent_at else None}


async def cancel_event(ctx: Ctx, event_id: uuid.UUID) -> m.CalendarEvent:
    ev = await owned(ctx, m.CalendarEvent, event_id, lock=True, what="event")
    ev.status = "cancelled"
    await audit(ctx, "calendar.event_cancelled", "calendar_event", ev.id, {})
    return ev


async def send_due_reminders(ctx: Ctx, now: datetime | None = None) -> int:
    now = now or utcnow()
    rows = (await ctx.db.execute(scoped(ctx, m.CalendarEvent).where(
        m.CalendarEvent.status == "confirmed", m.CalendarEvent.reminder_at <= now, m.CalendarEvent.reminder_sent_at.is_(None),
        m.CalendarEvent.starts_at > now - timedelta(hours=1)).with_for_update(skip_locked=True))).scalars().all()
    for ev in rows:
        await notify(ctx, "interview_reminder", f"Upcoming: {ev.title}",
                     f"Starts {ev.starts_at.isoformat()} ({ev.timezone})" + (f" on {ev.platform}" if ev.platform else ""),
                     severity="info", link=f"/interviews/{ev.interview_id}" if ev.interview_id else "/calendar",
                     dedupe_key=f"reminder:{ev.id}")
        ev.reminder_sent_at = now
    return len(rows)


def event_ics(e: m.CalendarEvent) -> str:
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    fmt = "%Y%m%dT%H%M%SZ"
    end = e.ends_at or e.starts_at + timedelta(hours=1)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//CareerPilot AI//EN", "CALSCALE:GREGORIAN", "BEGIN:VEVENT",
             f"UID:{e.provider_event_id or e.id}@careerpilot", f"DTSTAMP:{utcnow().strftime(fmt)}",
             f"DTSTART:{e.starts_at.astimezone(UTC).strftime(fmt)}", f"DTEND:{end.astimezone(UTC).strftime(fmt)}",
             f"SUMMARY:{esc(e.title)}"]
    if e.location:
        lines.append(f"LOCATION:{esc(e.location)}")
    lines += [f"STATUS:{'CANCELLED' if e.status == 'cancelled' else 'CONFIRMED'}", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


# ----------------------------------------------------------------------------- views


def message_view(x: m.EmailMessage, *, full: bool = True) -> dict[str, Any]:
    d = {"id": str(x.id), "thread_id": str(x.thread_id), "application_id": str(x.application_id) if x.application_id else None,
         "direction": x.direction, "kind": x.kind, "from": x.from_addr, "to": x.to_addrs, "cc": x.cc_addrs, "subject": x.subject,
         "status": x.status, "classification": x.classification, "classification_confidence": x.classification_confidence,
         "classification_evidence": x.classification_evidence, "injection_flags": x.injection_flags,
         "attachments": x.attachments, "error": x.error, "evidence_label": x.evidence_label,
         "sent_at": x.sent_at.isoformat() if x.sent_at else None,
         "received_at": x.received_at.isoformat() if x.received_at else None, "created_at": x.created_at.isoformat()}
    if full:
        d["body"] = x.body_text
    return d


def _in_review(t: Any) -> Any:
    """A thread waits for the candidate when its application is ambiguous or one of its messages was held for review
    (unmatched but meaningful, uncertain classification, or instructions found in it). Works on a row and on the model."""
    return (t.match_status == "ambiguous") | (t.status == "review")


async def list_threads(ctx: Ctx, *, box: str = "all", q: str | None = None, application_id: uuid.UUID | None = None,
                       needs_review: bool = False) -> list[dict[str, Any]]:
    stmt = scoped(ctx, m.EmailThread)
    if application_id:
        stmt = stmt.where(m.EmailThread.application_id == application_id)
    if needs_review:
        stmt = stmt.where(_in_review(m.EmailThread))
    if q:
        like = f"%{q.strip()[:80]}%"
        stmt = stmt.where(m.EmailThread.subject.ilike(like) | m.EmailThread.counterpart.ilike(like))
    threads = (await ctx.db.execute(stmt.order_by(func.coalesce(m.EmailThread.last_message_at, m.EmailThread.created_at).desc())
                                    .limit(300))).scalars().all()
    if not threads:
        return []
    counts = {(tid, direction, status): n for tid, direction, status, n in (await ctx.db.execute(
        select(m.EmailMessage.thread_id, m.EmailMessage.direction, m.EmailMessage.status, func.count())
        .where(m.EmailMessage.thread_id.in_([t.id for t in threads])).group_by(
            m.EmailMessage.thread_id, m.EmailMessage.direction, m.EmailMessage.status))).all()}
    out = []
    for t in threads:
        mine = {k: v for k, v in counts.items() if k[0] == t.id}
        n_in = sum(v for k, v in mine.items() if k[1] == "in")
        n_draft = sum(v for k, v in mine.items() if k[1] == "out" and k[2] in ("draft", "pending_approval", "approved"))
        n_sent = sum(v for k, v in mine.items() if k[1] == "out" and k[2] in ("sent", "bounced"))
        if box == "inbox" and not n_in or box == "drafts" and not n_draft or box == "sent" and not n_sent:
            continue
        out.append({"id": str(t.id), "subject": t.subject, "counterpart": t.counterpart, "classification": t.classification,
                    "application_id": str(t.application_id) if t.application_id else None, "match_status": t.match_status,
                    "match_candidates": t.match_candidates, "status": t.status, "needs_review": _in_review(t),
                    "last_message_at": t.last_message_at.isoformat() if t.last_message_at else None,
                    "counts": {"inbound": n_in, "drafts": n_draft, "sent": n_sent}})
    return out


async def thread_detail(ctx: Ctx, thread_id: uuid.UUID) -> dict[str, Any]:
    t = await owned(ctx, m.EmailThread, thread_id, what="thread")
    msgs = (await ctx.db.execute(scoped(ctx, m.EmailMessage).where(m.EmailMessage.thread_id == t.id)
                                 .order_by(m.EmailMessage.created_at))).scalars().all()
    return {"id": str(t.id), "subject": t.subject, "counterpart": t.counterpart, "classification": t.classification,
            "application_id": str(t.application_id) if t.application_id else None, "match_status": t.match_status,
            "match_candidates": t.match_candidates, "status": t.status, "needs_review": _in_review(t),
            "messages": [message_view(x) for x in msgs]}


async def message_detail(ctx: Ctx, message_id: uuid.UUID) -> dict[str, Any]:
    x = await owned(ctx, m.EmailMessage, message_id, what="message")
    approvals_ = (await ctx.db.execute(scoped(ctx, m.Approval).where(m.Approval.subject_id == x.id)
                                       .order_by(m.Approval.created_at.desc()))).scalars().all()
    problems = await validate_message(ctx, x) if x.direction == "out" and x.status in ("draft", "pending_approval", "approved") else []
    return {**message_view(x), "approvals": [apps.approval_view(a) for a in approvals_], "problems": problems}
