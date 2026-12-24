"""CareerPilot sandbox: an isolated applicant-tracking endpoint and mailbox used for sandbox evidence.

It never talks to the internet. Fault injection lets the test-suite reproduce timeouts after acceptance,
hard rejections and an unavailable lookup, which is what the reconciliation logic must survive.

  ATS      POST /ats/applications            (Idempotency-Key header required)
           GET  /ats/applications/by-key/{k}
           GET  /ats/jobs, /ats/jobs/{ref}/questions
  Mail     POST /mail/send                   (HTTP submission used by the sandbox mail provider)
           GET  /mail/outbox, /mail/inbox?address=…&after=…
           POST /mail/inject                 (simulate an inbound reply)
  Control  POST /_control/faults, /_control/reset   GET /_control/stats
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

FaultMode = Literal["timeout_after_accept", "timeout_before_accept", "error_500", "reject_422", "lookup_down",
                    "mail_bounce", "mail_timeout_after_accept"]


class Fault(BaseModel):
    mode: FaultMode
    count: int = Field(default=1, ge=1, le=100)
    delay_s: float = Field(default=0.0, ge=0, le=120)


class FileIn(BaseModel):
    filename: str
    sha256: str
    size: int
    content_b64: str | None = None


class ApplicationIn(BaseModel):
    job_ref: str
    candidate_name: str
    candidate_email: str
    files: list[FileIn] = Field(default_factory=list)
    answers: dict[str, Any] = Field(default_factory=dict)
    content_hash: str | None = None


class MailIn(BaseModel):
    from_addr: str
    to: list[str]
    cc: list[str] = Field(default_factory=list)
    subject: str
    body: str
    attachments: list[FileIn] = Field(default_factory=list)
    in_reply_to: str | None = None
    thread_id: str | None = None


class InjectIn(BaseModel):
    to: str
    from_addr: str
    subject: str
    body: str
    in_reply_to: str | None = None
    thread_id: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)


JOBS: dict[str, dict[str, Any]] = {
    "SBX-1001": {"ref": "SBX-1001", "title": "Head of Cloud Operations", "employer": "Harbourline Technologies Pvt Ltd",
                 "location": "Mumbai", "questions": [
                     {"key": "notice_period", "text": "What is your notice period in days?", "type": "number"},
                     {"key": "work_authorization_india", "text": "Are you authorised to work in India?", "type": "boolean"},
                     {"key": "expected_ctc", "text": "What is your expected annual CTC (INR)?", "type": "number"},
                     {"key": "relocation", "text": "Are you willing to work from the Mumbai office?", "type": "boolean"}]},
    "SBX-1002": {"ref": "SBX-1002", "title": "VP Cloud", "employer": "Meridian Cloudworks", "location": "Remote, India",
                 "questions": [
                     {"key": "notice_period", "text": "What is your notice period in days?", "type": "number"},
                     {"key": "non_compete", "text": "Do you accept a 12-month non-compete agreement?", "type": "boolean"},
                     {"key": "coding_assessment", "text": "Complete the attached architecture assessment yourself.",
                      "type": "assessment"}]},
}


class State:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.applications: dict[str, dict[str, Any]] = {}  # idempotency key -> record
        self.deliveries: dict[str, int] = {}  # idempotency key -> number of POSTs received
        self.faults: list[Fault] = []
        self.outbox: list[dict[str, Any]] = []
        self.inbox: list[dict[str, Any]] = []
        self.mail_keys: dict[str, dict[str, Any]] = {}
        self.mail_deliveries: dict[str, int] = {}
        self.seq = 0

    def take_fault(self, *modes: str) -> Fault | None:
        for f in self.faults:
            if f.mode in modes and f.count > 0:
                f.count -= 1
                if f.count == 0:
                    self.faults.remove(f)
                return f
        return None

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq


S = State()
app = FastAPI(title="CareerPilot sandbox", docs_url=None, redoc_url=None)


def _now() -> str:
    return datetime.now(UTC).isoformat()


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "careerpilot-sandbox", "evidence": "sandbox"}


# --------------------------------------------------------------------------- ATS


@app.get("/ats/jobs")
async def ats_jobs() -> list[dict[str, Any]]:
    return [{k: v for k, v in j.items() if k != "questions"} for j in JOBS.values()]


@app.get("/ats/jobs/{ref}/questions")
async def ats_questions(ref: str) -> list[dict[str, Any]]:
    if ref not in JOBS:
        return [{"key": "notice_period", "text": "What is your notice period in days?", "type": "number"},
                {"key": "work_authorization_india", "text": "Are you authorised to work in India?", "type": "boolean"}]
    return JOBS[ref]["questions"]


@app.post("/ats/applications", status_code=201)
async def ats_apply(body: ApplicationIn, idempotency_key: str = Header(min_length=16, max_length=128)) -> dict[str, Any]:
    S.deliveries[idempotency_key] = S.deliveries.get(idempotency_key, 0) + 1
    fault = S.take_fault("timeout_before_accept", "error_500", "reject_422")
    if fault is not None:
        if fault.mode == "timeout_before_accept":
            await asyncio.sleep(fault.delay_s or 30)
            raise HTTPException(504, "upstream timeout (nothing stored)")
        if fault.mode == "error_500":
            raise HTTPException(500, "sandbox injected failure (nothing stored)")
        raise HTTPException(422, "sandbox rejected the application: missing mandatory document")
    existing = S.applications.get(idempotency_key)
    if existing is None:
        if not body.files:
            raise HTTPException(422, "at least one file is required")
        existing = {
            "application_ref": f"SBX-APP-{S.next_seq():06d}", "received_at": _now(), "job_ref": body.job_ref,
            "candidate_name": body.candidate_name, "candidate_email": body.candidate_email,
            "files": [{"filename": f.filename, "sha256": f.sha256, "size": f.size} for f in body.files],
            "answers": body.answers, "content_hash": body.content_hash, "idempotency_key": idempotency_key,
        }
        S.applications[idempotency_key] = existing
        duplicate = False
    else:
        duplicate = True
    after = S.take_fault("timeout_after_accept")
    if after is not None:
        # the application IS stored, but the caller never learns it: the classic uncertain outcome
        await asyncio.sleep(after.delay_s or 30)
        raise HTTPException(504, "upstream timeout")
    return {"application_ref": existing["application_ref"], "received_at": existing["received_at"],
            "duplicate": duplicate, "evidence": "sandbox"}


@app.get("/ats/applications/by-key/{key}")
async def ats_lookup(key: str) -> dict[str, Any]:
    if S.take_fault("lookup_down") is not None:
        raise HTTPException(503, "lookup temporarily unavailable")
    rec = S.applications.get(key)
    if rec is None:
        raise HTTPException(404, "no application with this idempotency key")
    return {**rec, "evidence": "sandbox"}


@app.get("/ats/applications")
async def ats_list() -> list[dict[str, Any]]:
    return list(S.applications.values())


# --------------------------------------------------------------------------- mail


@app.post("/mail/send", status_code=202)
async def mail_send(body: MailIn, idempotency_key: str = Header(min_length=16, max_length=128)) -> dict[str, Any]:
    S.mail_deliveries[idempotency_key] = S.mail_deliveries.get(idempotency_key, 0) + 1
    rec = S.mail_keys.get(idempotency_key)
    duplicate = rec is not None
    if rec is None:
        mid = f"<{uuid.uuid4().hex}@sandbox.careerpilot.test>"
        rec = {"message_id": mid, "thread_id": body.thread_id or hashlib.sha256(mid.encode()).hexdigest()[:16],
               "accepted_at": _now(), **body.model_dump(), "idempotency_key": idempotency_key}
        rec["attachments"] = [{"filename": a.filename, "sha256": a.sha256, "size": a.size} for a in body.attachments]
        S.mail_keys[idempotency_key] = rec
        S.outbox.append(rec)
        if S.take_fault("mail_bounce") is not None:
            for rcpt in body.to:
                S.inbox.append({
                    "seq": S.next_seq(), "received_at": _now(), "to": body.from_addr,
                    "from_addr": "MAILER-DAEMON@sandbox.careerpilot.test", "message_id": f"<{uuid.uuid4().hex}@sandbox>",
                    "subject": "Undelivered Mail Returned to Sender", "in_reply_to": mid, "thread_id": rec["thread_id"],
                    "body": f"Delivery to the following recipient failed permanently:\n\n    {rcpt}\n\n"
                            "550 5.1.1 The email account that you tried to reach does not exist.",
                    "headers": {"X-Failed-Recipients": rcpt, "Auto-Submitted": "auto-replied"}})
    after = S.take_fault("mail_timeout_after_accept")
    if after is not None:
        await asyncio.sleep(after.delay_s or 30)
        raise HTTPException(504, "upstream timeout")
    return {"message_id": rec["message_id"], "thread_id": rec["thread_id"], "accepted_at": rec["accepted_at"],
            "duplicate": duplicate, "evidence": "sandbox"}


@app.get("/mail/by-key/{key}")
async def mail_lookup(key: str) -> dict[str, Any]:
    if S.take_fault("lookup_down") is not None:
        raise HTTPException(503, "lookup temporarily unavailable")
    rec = S.mail_keys.get(key)
    if rec is None:
        raise HTTPException(404, "no message with this idempotency key")
    return {"message_id": rec["message_id"], "thread_id": rec["thread_id"], "accepted_at": rec["accepted_at"],
            "evidence": "sandbox"}


@app.get("/mail/outbox")
async def mail_outbox(to: str | None = None) -> list[dict[str, Any]]:
    return [m for m in S.outbox if to is None or to in m["to"]]


@app.post("/mail/inject", status_code=201)
async def mail_inject(body: InjectIn) -> dict[str, Any]:
    rec = {"seq": S.next_seq(), "received_at": _now(), "message_id": f"<{uuid.uuid4().hex}@sandbox.careerpilot.test>",
           **body.model_dump()}
    S.inbox.append(rec)
    return rec


@app.get("/mail/inbox")
async def mail_inbox(address: str, after: int = 0) -> list[dict[str, Any]]:
    return [m for m in S.inbox if m["to"].lower() == address.lower() and m["seq"] > after]


# --------------------------------------------------------------------------- control


@app.post("/_control/faults")
async def faults(body: Fault) -> dict[str, Any]:
    S.faults.append(body)
    return {"queued": [f.model_dump() for f in S.faults]}


@app.post("/_control/reset")
async def reset() -> dict[str, bool]:
    S.reset()
    return {"ok": True}


@app.get("/_control/stats")
async def stats() -> dict[str, Any]:
    return {"applications": len(S.applications), "deliveries": S.deliveries, "mail_sent": len(S.outbox),
            "mail_deliveries": S.mail_deliveries, "inbox": len(S.inbox), "faults": [f.model_dump() for f in S.faults],
            "pid": os.getpid(), "time": time.time()}


@app.middleware("http")
async def _no_store(request: Request, call_next):  # type: ignore[no-untyped-def]
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Sandbox"] = "careerpilot"
    return resp
