"""Mail providers behind one interface.

``sandbox``   HTTP mail sink bundled with the platform (evidence label ``sandbox``).
``smtp_imap`` SMTP submission + IMAP fetch with a password or XOAUTH2 access token.
``graph``     Microsoft Graph v1.0: create draft -> send; inbox delta sync.
``gmail``     Gmail API v1: users.messages.send (raw RFC 2822); list/history sync.

Wire formats follow docs/research/job-mail-stt-access.md (checked 2026-12-24). Graph, Gmail and SMTP have not
been exercised against the real services in this repository; they are contract-tested with recorded
shapes only and remain ``untested`` until an authorised live run.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import email
import email.policy
import imaplib
import socket
import ssl
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage as MimeMessage
from email.utils import format_datetime, make_msgid, parseaddr, parsedate_to_datetime
from typing import Any, Literal, Protocol

import httpx
from cp_gateway.egress import EgressBlocked, EgressPolicy, guarded_client
from pydantic import BaseModel, Field

TokenSupplier = Callable[[], Awaitable[str]]


class Attachment(BaseModel):
    document_id: str | None = None
    filename: str
    sha256: str
    size: int
    mime: str = "application/octet-stream"
    content: bytes | None = None


class OutMessage(BaseModel):
    from_addr: str
    to: list[str]
    cc: list[str] = Field(default_factory=list)
    subject: str
    body: str
    attachments: list[Attachment] = Field(default_factory=list)
    in_reply_to: str | None = None
    thread_id: str | None = None
    message_id: str | None = None  # RFC 5322 Message-ID fixed before the first attempt, reused on any retry


class SendResult(BaseModel):
    outcome: Literal["accepted", "rejected", "uncertain"]
    message_id: str | None = None
    thread_id: str | None = None
    detail: str = ""
    duplicate: bool = False


class LookupResult(BaseModel):
    outcome: Literal["found", "not_found", "unavailable"]
    message_id: str | None = None
    thread_id: str | None = None
    detail: str = ""


class InMessage(BaseModel):
    provider_message_id: str
    thread_id: str | None = None
    from_addr: str
    to: list[str] = Field(default_factory=list)
    subject: str = ""
    body: str = ""
    in_reply_to: str | None = None
    received_at: datetime | None = None
    headers: dict[str, str] = Field(default_factory=dict)


class MailProvider(Protocol):
    key: str
    evidence_label: str
    supports_lookup: bool

    async def send(self, msg: OutMessage, idempotency_key: str) -> SendResult: ...

    async def lookup(self, idempotency_key: str, msg: OutMessage | None = None) -> LookupResult: ...

    async def fetch(self, address: str, cursor: dict[str, Any]) -> tuple[list[InMessage], dict[str, Any]]: ...


def _err(r: httpx.Response) -> str:
    try:
        d = r.json()
        d = d.get("error", d) if isinstance(d, dict) else d
        msg = d.get("message") or d.get("detail") if isinstance(d, dict) else d
        return f"HTTP {r.status_code}: {str(msg)[:240]}"
    except ValueError:
        return f"HTTP {r.status_code}: {r.text[:240]}"


def build_mime(msg: OutMessage) -> MimeMessage:
    mime = MimeMessage(policy=email.policy.SMTP)
    mime["From"], mime["To"], mime["Subject"] = msg.from_addr, ", ".join(msg.to), msg.subject
    if msg.cc:
        mime["Cc"] = ", ".join(msg.cc)
    mime["Date"] = format_datetime(datetime.now(UTC))
    mime["Message-ID"] = msg.message_id or make_msgid(domain=(msg.from_addr.rsplit("@", 1)[-1] or "localhost"))
    if msg.in_reply_to:
        mime["In-Reply-To"] = msg.in_reply_to
        mime["References"] = msg.in_reply_to
    mime.set_content(msg.body)
    for a in msg.attachments:
        main, _, sub = a.mime.partition("/")
        mime.add_attachment(a.content or b"", maintype=main or "application", subtype=sub or "octet-stream", filename=a.filename)
    return mime


# --------------------------------------------------------------------------- sandbox


class SandboxMailProvider:
    key = "sandbox"
    evidence_label = "sandbox"
    supports_lookup = True

    def __init__(self, base_url: str, *, timeout_s: float = 8.0, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.policy = EgressPolicy(allow_private=True, allow_hosts={httpx.URL(self.base_url).host}, purpose="sandbox-mail")
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return guarded_client(self.policy, timeout=self.timeout_s, inner=self._transport)

    async def send(self, msg: OutMessage, idempotency_key: str) -> SendResult:
        body = {"from_addr": msg.from_addr, "to": msg.to, "cc": msg.cc, "subject": msg.subject, "body": msg.body,
                "in_reply_to": msg.in_reply_to, "thread_id": msg.thread_id,
                "attachments": [{"filename": a.filename, "sha256": a.sha256, "size": a.size} for a in msg.attachments]}
        try:
            async with self._client() as c:
                r = await c.post(f"{self.base_url}/mail/send", json=body, headers={"Idempotency-Key": idempotency_key})
        except EgressBlocked as e:
            return SendResult(outcome="rejected", detail=f"destination refused by egress policy: {e.reason}")
        except httpx.ConnectError as e:
            return SendResult(outcome="rejected", detail=f"could not connect: {type(e).__name__}")
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
            return SendResult(outcome="uncertain", detail=f"no response: {type(e).__name__}")
        if r.status_code in (200, 202):
            d = r.json()
            return SendResult(outcome="accepted", message_id=d.get("message_id"), thread_id=d.get("thread_id"),
                              duplicate=bool(d.get("duplicate")))
        if 400 <= r.status_code < 500:
            return SendResult(outcome="rejected", detail=_err(r))
        return SendResult(outcome="uncertain", detail=_err(r))

    async def lookup(self, idempotency_key: str, msg: OutMessage | None = None) -> LookupResult:
        try:
            async with self._client() as c:
                r = await c.get(f"{self.base_url}/mail/by-key/{idempotency_key}")
        except (httpx.HTTPError, EgressBlocked) as e:
            return LookupResult(outcome="unavailable", detail=type(e).__name__)
        if r.status_code == 200:
            d = r.json()
            return LookupResult(outcome="found", message_id=d.get("message_id"), thread_id=d.get("thread_id"))
        return LookupResult(outcome="not_found" if r.status_code == 404 else "unavailable", detail=_err(r))

    async def fetch(self, address: str, cursor: dict[str, Any]) -> tuple[list[InMessage], dict[str, Any]]:
        after = int(cursor.get("seq", 0))
        async with self._client() as c:
            r = await c.get(f"{self.base_url}/mail/inbox", params={"address": address, "after": after})
            r.raise_for_status()
        out, top = [], after
        for d in r.json():
            top = max(top, int(d["seq"]))
            out.append(InMessage(
                provider_message_id=d["message_id"], thread_id=d.get("thread_id"), from_addr=d["from_addr"], to=[d["to"]],
                subject=d.get("subject", ""), body=d.get("body", ""), in_reply_to=d.get("in_reply_to"),
                received_at=datetime.fromisoformat(d["received_at"]), headers=d.get("headers") or {}))
        return out, {"seq": top}


# --------------------------------------------------------------------------- SMTP + IMAP


class SmtpImapConfig(BaseModel):
    smtp_host: str
    smtp_port: int = 587
    smtp_tls: Literal["starttls", "tls", "none"] = "starttls"
    imap_host: str | None = None
    imap_port: int = 993
    username: str
    auth: Literal["password", "xoauth2"] = "password"
    folder: str = "INBOX"


def xoauth2(user: str, token: str) -> str:
    return base64.b64encode(f"user={user}\x01auth=Bearer {token}\x01\x01".encode()).decode()


class SmtpImapProvider:
    """SMTP has no idempotent submission and no lookup, so an uncertain send is never retried
    automatically: it stays ``uncertain`` until the candidate confirms what happened."""

    key = "smtp_imap"
    evidence_label = "live"
    supports_lookup = False

    def __init__(self, config: SmtpImapConfig, secret: TokenSupplier, *, timeout_s: float = 30.0,
                 pinned: dict[str, str] | None = None):
        self.cfg, self._secret, self.timeout_s = config, secret, timeout_s
        # host name -> address validated by the caller just before this use; the connection goes to that
        # address and the host name is used only for TLS (SNI and certificate check)
        self.pinned = pinned or {}

    async def send(self, msg: OutMessage, idempotency_key: str) -> SendResult:
        import aiosmtplib

        mime = build_mime(msg)
        mime["X-CareerPilot-Idempotency"] = idempotency_key
        secret = await self._secret()
        sock = None
        ip = self.pinned.get(self.cfg.smtp_host)
        if ip:
            try:
                sock = await asyncio.to_thread(socket.create_connection, (ip, self.cfg.smtp_port), self.timeout_s)
            except (OSError, TimeoutError) as e:
                return SendResult(outcome="rejected", detail=f"could not connect: {type(e).__name__}")
        smtp = aiosmtplib.SMTP(hostname=self.cfg.smtp_host, port=None if sock else self.cfg.smtp_port,
                               timeout=self.timeout_s, use_tls=self.cfg.smtp_tls == "tls",
                               start_tls=self.cfg.smtp_tls == "starttls", sock=sock)
        try:
            await smtp.connect()
        except (aiosmtplib.SMTPConnectError, OSError, TimeoutError) as e:
            return SendResult(outcome="rejected", detail=f"could not connect: {type(e).__name__}")
        try:
            if self.cfg.auth == "xoauth2":
                code, text = await smtp.execute_command(b"AUTH", b"XOAUTH2", xoauth2(self.cfg.username, secret).encode())
                if code != 235:
                    return SendResult(outcome="rejected", detail=f"authentication failed ({code})")
            elif self.cfg.smtp_tls != "none" or secret:
                await smtp.login(self.cfg.username, secret)
        except aiosmtplib.SMTPAuthenticationError as e:
            await _quit(smtp)
            return SendResult(outcome="rejected", detail=f"authentication failed ({e.code})")
        except aiosmtplib.SMTPException as e:
            await _quit(smtp)
            return SendResult(outcome="rejected", detail=f"SMTP error before submission: {type(e).__name__}")
        try:
            await smtp.send_message(mime)
        except aiosmtplib.SMTPRecipientsRefused as e:
            await _quit(smtp)
            return SendResult(outcome="rejected", detail=f"recipients refused: {str(e)[:200]}")
        except aiosmtplib.SMTPResponseException as e:
            await _quit(smtp)
            if 500 <= e.code < 600:
                return SendResult(outcome="rejected", detail=f"{e.code} {e.message[:200]}")
            return SendResult(outcome="uncertain", detail=f"{e.code} {e.message[:200]}")
        except (aiosmtplib.SMTPException, OSError, TimeoutError) as e:
            return SendResult(outcome="uncertain", detail=f"connection lost during submission: {type(e).__name__}")
        await _quit(smtp)
        return SendResult(outcome="accepted", message_id=str(mime["Message-ID"]), thread_id=msg.thread_id)

    async def lookup(self, idempotency_key: str, msg: OutMessage | None = None) -> LookupResult:
        return LookupResult(outcome="unavailable", detail="SMTP offers no delivery lookup")

    async def fetch(self, address: str, cursor: dict[str, Any]) -> tuple[list[InMessage], dict[str, Any]]:
        if not self.cfg.imap_host:
            return [], cursor
        secret = await self._secret()
        return await asyncio.to_thread(self._fetch_sync, secret, dict(cursor))

    def _fetch_sync(self, secret: str, cursor: dict[str, Any]) -> tuple[list[InMessage], dict[str, Any]]:
        box = _PinnedImap(self.cfg.imap_host or "", self.cfg.imap_port, timeout=self.timeout_s,
                          address=self.pinned.get(self.cfg.imap_host or ""))
        try:
            if self.cfg.auth == "xoauth2":
                box.authenticate("XOAUTH2", lambda _: f"user={self.cfg.username}\x01auth=Bearer {secret}\x01\x01".encode())
            else:
                box.login(self.cfg.username, secret)
            typ, data = box.select(self.cfg.folder, readonly=True)  # read-only: never marks anything as seen
            if typ != "OK":
                raise RuntimeError("could not open the mailbox folder")
            validity = (box.response("UIDVALIDITY")[1] or [b""])[0]
            validity = validity.decode() if isinstance(validity, bytes) else str(validity or "")
            last = int(cursor.get("uid", 0)) if cursor.get("uidvalidity") == validity else 0
            # a new connection starts with the last 14 days, as for Gmail: never the whole history of a mailbox
            since = datetime.now(UTC) - timedelta(days=14)
            month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[since.month - 1]
            typ, found = box.uid("SEARCH", None, f"UID {last + 1}:*" if last else f"SINCE {since.day}-{month}-{since.year}")
            uids = [int(u) for u in (found[0] or b"").split() if int(u) > last][:200]
            out: list[InMessage] = []
            for uid in uids:
                typ, parts = box.uid("FETCH", str(uid), "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if raw:
                    out.append(parse_rfc822(raw))
                last = max(last, uid)
            return out, {"uid": last, "uidvalidity": validity}
        finally:
            try:
                box.logout()
            except (imaplib.IMAP4.error, OSError):
                pass


class _PinnedImap(imaplib.IMAP4_SSL):
    """IMAP over TLS with certificate verification, connecting to an address the caller validated."""

    def __init__(self, host: str, port: int, *, timeout: float, address: str | None):
        self._address = address
        super().__init__(host, port, ssl_context=ssl.create_default_context(), timeout=timeout)

    def _create_socket(self, timeout: float | None) -> socket.socket:
        raw = socket.create_connection((self._address or self.host, self.port), timeout)
        return self.ssl_context.wrap_socket(raw, server_hostname=self.host)


async def _quit(smtp: Any) -> None:
    with contextlib.suppress(Exception):  # the connection is being discarded either way
        await smtp.quit()


def parse_rfc822(raw: bytes) -> InMessage:
    mime = email.message_from_bytes(raw, policy=email.policy.default)
    body_part = mime.get_body(preferencelist=("plain", "html"))
    body = body_part.get_content() if body_part is not None else ""
    if body_part is not None and body_part.get_content_type() == "text/html":
        import re

        body = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", body, flags=re.I)
        body = re.sub(r"<[^>]+>", " ", body)
    try:
        received = parsedate_to_datetime(str(mime["Date"])) if mime["Date"] else None
    except (TypeError, ValueError):
        received = None
    keep = ("auto-submitted", "x-failed-recipients", "list-unsubscribe", "x-autoreply", "references", "precedence")
    return InMessage(
        provider_message_id=str(mime["Message-ID"] or "").strip(), from_addr=parseaddr(str(mime["From"] or ""))[1],
        to=[parseaddr(a)[1] for a in str(mime["To"] or "").split(",") if a.strip()], subject=str(mime["Subject"] or ""),
        body=str(body)[:200_000], in_reply_to=(str(mime["In-Reply-To"]).strip() if mime["In-Reply-To"] else None),
        received_at=received, headers={k: str(mime[k]) for k in keep if mime[k]})


# --------------------------------------------------------------------------- Microsoft Graph

GRAPH = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPES = ["offline_access", "Mail.Send", "Mail.ReadWrite", "Calendars.ReadWrite"]
INLINE_ATTACHMENT_LIMIT = 3 * 1024 * 1024


class GraphMailProvider:
    key = "graph"
    evidence_label = "live"
    supports_lookup = True

    def __init__(self, token: TokenSupplier, *, timeout_s: float = 30.0, transport: httpx.AsyncBaseTransport | None = None,
                 base_url: str = GRAPH):
        self._token, self.timeout_s, self._transport, self.base = token, timeout_s, transport, base_url.rstrip("/")
        self.policy = EgressPolicy(allow_hosts={httpx.URL(self.base).host}, purpose="graph-mail")

    async def _client(self) -> httpx.AsyncClient:
        return guarded_client(self.policy, timeout=self.timeout_s, inner=self._transport,
                              headers={"Authorization": f"Bearer {await self._token()}"})

    def _payload(self, msg: OutMessage, idempotency_key: str) -> dict[str, Any]:
        too_big = [a.filename for a in msg.attachments if (a.size or len(a.content or b"")) >= INLINE_ATTACHMENT_LIMIT]
        if too_big:
            raise ValueError(f"attachments of 3 MB or more need an upload session: {', '.join(too_big)}")
        return {
            "subject": msg.subject, "body": {"contentType": "Text", "content": msg.body},
            "toRecipients": [{"emailAddress": {"address": a}} for a in msg.to],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in msg.cc],
            # custom headers are only accepted at creation and must start with "x-"
            "internetMessageHeaders": [{"name": "x-careerpilot-idempotency", "value": idempotency_key}],
            "attachments": [{"@odata.type": "#microsoft.graph.fileAttachment", "name": a.filename, "contentType": a.mime,
                             "contentBytes": base64.b64encode(a.content or b"").decode()} for a in msg.attachments],
        }

    async def send(self, msg: OutMessage, idempotency_key: str) -> SendResult:
        try:
            payload = self._payload(msg, idempotency_key)
        except ValueError as e:
            return SendResult(outcome="rejected", detail=str(e))
        try:
            async with await self._client() as c:
                if msg.in_reply_to and msg.thread_id:
                    # reply inside the conversation: createReply on the newest message of the thread is a separate
                    # call; a plain draft keeps this path to two documented requests
                    payload["conversationId"] = msg.thread_id
                r = await c.post(f"{self.base}/me/messages", json=payload)
                if r.status_code != 201:
                    return SendResult(outcome="rejected", detail=_err(r))  # nothing was sent: only a draft failed
                draft = r.json()
                try:
                    s = await c.post(f"{self.base}/me/messages/{draft['id']}/send")
                except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                    return SendResult(outcome="uncertain", message_id=draft.get("internetMessageId"),
                                      thread_id=draft.get("conversationId"), detail=f"no response to send: {type(e).__name__}")
        except EgressBlocked as e:
            return SendResult(outcome="rejected", detail=f"destination refused by egress policy: {e.reason}")
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            return SendResult(outcome="rejected", detail=f"could not connect: {type(e).__name__}")
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
            return SendResult(outcome="uncertain", detail=f"no response: {type(e).__name__}")
        if s.status_code == 202:
            return SendResult(outcome="accepted", message_id=draft.get("internetMessageId"), thread_id=draft.get("conversationId"))
        if 400 <= s.status_code < 500 and s.status_code != 429:
            return SendResult(outcome="rejected", detail=_err(s))
        return SendResult(outcome="uncertain", message_id=draft.get("internetMessageId"), thread_id=draft.get("conversationId"),
                          detail=_err(s))

    async def lookup(self, idempotency_key: str, msg: OutMessage | None = None) -> LookupResult:
        """Was the message sent? Look for its Message-ID in Sent Items."""
        if msg is None or not msg.message_id:
            return LookupResult(outcome="unavailable", detail="no message id to look up")
        try:
            async with await self._client() as c:
                r = await c.get(f"{self.base}/me/mailFolders/sentitems/messages",
                                params={"$filter": f"internetMessageId eq '{msg.message_id}'",
                                        "$select": "id,internetMessageId,conversationId", "$top": "1"})
        except (httpx.HTTPError, EgressBlocked) as e:
            return LookupResult(outcome="unavailable", detail=type(e).__name__)
        if r.status_code != 200:
            return LookupResult(outcome="unavailable", detail=_err(r))
        items = r.json().get("value", [])
        if items:
            return LookupResult(outcome="found", message_id=items[0].get("internetMessageId"), thread_id=items[0].get("conversationId"))
        return LookupResult(outcome="not_found")

    async def fetch(self, address: str, cursor: dict[str, Any]) -> tuple[list[InMessage], dict[str, Any]]:
        url = cursor.get("delta_link") or (
            f"{self.base}/me/mailFolders/inbox/messages/delta"
            "?$select=id,subject,from,toRecipients,receivedDateTime,conversationId,internetMessageId,body,internetMessageHeaders")
        out: list[InMessage] = []
        async with await self._client() as c:
            for _ in range(20):
                if httpx.URL(url).host != httpx.URL(self.base).host:
                    raise RuntimeError("delta link points outside Microsoft Graph")
                r = await c.get(url, headers={"Prefer": 'odata.maxpagesize=50, outlook.body-content-type="text"'})
                r.raise_for_status()
                d = r.json()
                for it in d.get("value", []):
                    if "@removed" in it or not it.get("internetMessageId"):
                        continue
                    hdrs = {h["name"].lower(): h["value"] for h in it.get("internetMessageHeaders") or []}
                    out.append(InMessage(
                        provider_message_id=it["internetMessageId"], thread_id=it.get("conversationId"),
                        from_addr=((it.get("from") or {}).get("emailAddress") or {}).get("address", ""),
                        to=[(t.get("emailAddress") or {}).get("address", "") for t in it.get("toRecipients") or []],
                        subject=it.get("subject") or "", body=((it.get("body") or {}).get("content") or "")[:200_000],
                        in_reply_to=hdrs.get("in-reply-to"),
                        received_at=datetime.fromisoformat(it["receivedDateTime"].replace("Z", "+00:00")) if it.get("receivedDateTime") else None,
                        headers={k: v for k, v in hdrs.items() if k in ("auto-submitted", "x-failed-recipients", "list-unsubscribe")}))
                if d.get("@odata.nextLink"):
                    url = d["@odata.nextLink"]
                    continue
                return out, {"delta_link": d.get("@odata.deltaLink") or cursor.get("delta_link")}
        return out, {"delta_link": url}

    async def create_event(self, *, subject: str, start: datetime, end: datetime, timezone: str, location: str | None,
                           body: str, transaction_id: str) -> dict[str, Any]:
        payload = {"subject": subject, "body": {"contentType": "Text", "content": body}, "transactionId": transaction_id,
                   "start": {"dateTime": start.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"},
                   "end": {"dateTime": end.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"},
                   "location": {"displayName": location or ""}}
        async with await self._client() as c:
            r = await c.post(f"{self.base}/me/events", json=payload, headers={"Prefer": f'outlook.timezone="{timezone}"'})
            r.raise_for_status()
            return {"id": r.json().get("id"), "web_link": r.json().get("webLink")}


# --------------------------------------------------------------------------- Gmail

GMAIL = "https://gmail.googleapis.com"
GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly"]


class GmailProvider:
    key = "gmail"
    evidence_label = "live"
    supports_lookup = True

    def __init__(self, token: TokenSupplier, *, timeout_s: float = 30.0, transport: httpx.AsyncBaseTransport | None = None,
                 base_url: str = GMAIL):
        self._token, self.timeout_s, self._transport, self.base = token, timeout_s, transport, base_url.rstrip("/")
        self.policy = EgressPolicy(allow_hosts={httpx.URL(self.base).host}, purpose="gmail")

    async def _client(self) -> httpx.AsyncClient:
        return guarded_client(self.policy, timeout=self.timeout_s, inner=self._transport,
                              headers={"Authorization": f"Bearer {await self._token()}"})

    async def send(self, msg: OutMessage, idempotency_key: str) -> SendResult:
        mime = build_mime(msg)
        body: dict[str, Any] = {"raw": base64.urlsafe_b64encode(mime.as_bytes()).decode()}
        if msg.thread_id:
            body["threadId"] = msg.thread_id
        try:
            async with await self._client() as c:
                r = await c.post(f"{self.base}/gmail/v1/users/me/messages/send", json=body)
        except EgressBlocked as e:
            return SendResult(outcome="rejected", detail=f"destination refused by egress policy: {e.reason}")
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            return SendResult(outcome="rejected", detail=f"could not connect: {type(e).__name__}")
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
            return SendResult(outcome="uncertain", message_id=str(mime["Message-ID"]), detail=f"no response: {type(e).__name__}")
        if r.status_code == 200:
            return SendResult(outcome="accepted", message_id=str(mime["Message-ID"]), thread_id=r.json().get("threadId"))
        if 400 <= r.status_code < 500 and r.status_code != 429:
            return SendResult(outcome="rejected", detail=_err(r))
        return SendResult(outcome="uncertain", message_id=str(mime["Message-ID"]), detail=_err(r))

    async def lookup(self, idempotency_key: str, msg: OutMessage | None = None) -> LookupResult:
        if msg is None or not msg.message_id:
            return LookupResult(outcome="unavailable", detail="no message id to look up")
        try:
            async with await self._client() as c:
                r = await c.get(f"{self.base}/gmail/v1/users/me/messages",
                                params={"q": f"rfc822msgid:{msg.message_id.strip('<>')} in:sent", "maxResults": 1})
        except (httpx.HTTPError, EgressBlocked) as e:
            return LookupResult(outcome="unavailable", detail=type(e).__name__)
        if r.status_code != 200:
            return LookupResult(outcome="unavailable", detail=_err(r))
        items = r.json().get("messages") or []
        if items:
            return LookupResult(outcome="found", message_id=msg.message_id, thread_id=items[0].get("threadId"))
        return LookupResult(outcome="not_found")

    async def fetch(self, address: str, cursor: dict[str, Any]) -> tuple[list[InMessage], dict[str, Any]]:
        out: list[InMessage] = []
        async with await self._client() as c:
            ids: list[str] = []
            history_id = cursor.get("history_id")
            if history_id:
                r = await c.get(f"{self.base}/gmail/v1/users/me/history",
                                params={"startHistoryId": history_id, "historyTypes": "messageAdded", "labelId": "INBOX",
                                        "maxResults": 200})
                if r.status_code == 404:
                    history_id = None  # cursor too old: fall back to a bounded full listing
                else:
                    r.raise_for_status()
                    d = r.json()
                    ids = [a["message"]["id"] for h in d.get("history", []) for a in h.get("messagesAdded", [])]
                    history_id = d.get("historyId", history_id)
            if not history_id:
                r = await c.get(f"{self.base}/gmail/v1/users/me/messages", params={"q": "in:inbox newer_than:14d", "maxResults": 100})
                r.raise_for_status()
                ids = [m["id"] for m in r.json().get("messages") or []]
            for mid in dict.fromkeys(ids):
                r = await c.get(f"{self.base}/gmail/v1/users/me/messages/{mid}", params={"format": "raw"})
                if r.status_code == 404:
                    continue
                r.raise_for_status()
                d = r.json()
                parsed = parse_rfc822(base64.urlsafe_b64decode(d["raw"] + "=" * (-len(d["raw"]) % 4)))
                parsed.thread_id = d.get("threadId")
                history_id = max(str(history_id or "0"), str(d.get("historyId", "0")), key=lambda s: int(s))
                if parsed.provider_message_id:
                    out.append(parsed)
        return out, {"history_id": history_id}


# --------------------------------------------------------------------------- OAuth 2.0 (authorization code + PKCE)

OAUTH = {
    "graph": {"authorize": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
              "token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", "scopes": GRAPH_SCOPES},
    "gmail": {"authorize": "https://accounts.google.com/o/oauth2/v2/auth", "token": "https://oauth2.googleapis.com/token",
              "scopes": GMAIL_SCOPES},
}


def authorize_url(provider: str, *, client_id: str, redirect_uri: str, state: str, code_challenge: str, tenant: str = "common") -> str:
    cfg = OAUTH[provider]
    params = {"client_id": client_id, "response_type": "code", "redirect_uri": redirect_uri, "scope": " ".join(cfg["scopes"]),
              "state": state, "code_challenge": code_challenge, "code_challenge_method": "S256"}
    if provider == "gmail":
        params.update(access_type="offline", prompt="consent")
    return str(httpx.URL(cfg["authorize"].format(tenant=tenant), params=params))


async def exchange_token(provider: str, *, client_id: str, client_secret: str | None, redirect_uri: str | None = None,
                         code: str | None = None, code_verifier: str | None = None, refresh_token: str | None = None,
                         tenant: str = "common", transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    cfg = OAUTH[provider]
    url = cfg["token"].format(tenant=tenant)
    form = {"client_id": client_id}
    if client_secret:
        form["client_secret"] = client_secret  # confidential web clients only; public clients must not send one
    if refresh_token:
        form.update(grant_type="refresh_token", refresh_token=refresh_token)
    else:
        form.update(grant_type="authorization_code", code=code or "", redirect_uri=redirect_uri or "",
                    code_verifier=code_verifier or "")
    policy = EgressPolicy(allow_hosts={httpx.URL(url).host}, purpose=f"{provider}-oauth")
    async with guarded_client(policy, timeout=20, inner=transport) as c:
        r = await c.post(url, data=form)
    if r.status_code != 200:
        raise RuntimeError(f"token endpoint refused the request ({r.status_code})")
    return r.json()
