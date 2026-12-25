"""CareerPilot sandbox: an isolated applicant-tracking endpoint and mailbox used for sandbox evidence.

It never talks to the internet. Fault injection lets the test-suite reproduce timeouts after acceptance,
hard rejections and an unavailable lookup, which is what the reconciliation logic must survive.

  ATS      POST /ats/applications            (Idempotency-Key header required)
           GET  /ats/applications/by-key/{k}
           GET  /ats/jobs, /ats/jobs/{ref}/questions
  Mail     POST /mail/send                   (HTTP submission used by the sandbox mail provider)
           GET  /mail/outbox, /mail/inbox?address=…&after=…
           POST /mail/inject                 (simulate an inbound reply)
  Models   ANY  /llm/{slot}/{kind}/...       simulated model provider in the wire format of ``kind``
                                             (openai, anthropic, gemini, bedrock, cohere, ollama, ...);
                                             ``slot`` names one simulated provider instance
  Speech   POST /stt/{slot}/transcribe       simulated speech-to-text: returns the transcript that the
                                             fixture declares, with timings; it does no recognition
           POST /stt/{slot}/<kind>/...       the same in each provider's wire format (see speech_sim.py)
           POST /_control/stt/fixtures       register the text spoken in an audio fixture
  Control  POST /_control/faults, /_control/reset   GET /_control/stats
           POST /_control/llm                (behaviour and faults of one slot)
           GET  /_control/llm/requests       (payloads the simulated providers received)
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from cp_gateway.contract import SimTimeout, WireSimulator
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from . import speech_sim
from .timing import hold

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


class LlmControl(BaseModel):
    slot: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    behaviour: Literal["echo", "invent", "empty"] = "echo"
    fault: Literal["outage", "timeout", "rate_limit", "auth", "bad_json", "mid_stream"] | None = None
    fault_count: int | None = Field(default=None, ge=1, le=1000)  # None = until changed
    delay_ms: int = Field(default=0, ge=0, le=30000)  # before the first byte
    chunk_delay_ms: int = Field(default=0, ge=0, le=5000)  # between streamed chunks
    timeout_hold_s: float = Field(default=5.0, ge=0, le=60)  # how long a "timeout" fault keeps the caller waiting


class LlmSlot:
    def __init__(self) -> None:
        self.control = LlmControl(slot="default")
        self.requests: list[dict[str, Any]] = []
        self.remaining: int | None = None

    def take_fault(self) -> str | None:
        c = self.control
        if not c.fault:
            return None
        if self.remaining is None:
            return c.fault
        if self.remaining <= 0:
            return None
        self.remaining -= 1
        return c.fault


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
        self.llm: dict[str, LlmSlot] = {}
        self.stt_requests: list[dict[str, Any]] = []
        speech_sim.reset()
        self.feeds: dict[str, list[dict[str, Any]]] = {}  # "<kind>/<board>" -> postings
        self.feed_status: dict[str, int] = {}  # "<kind>/<board>" -> HTTP status to answer with
        self.feed_requests: list[dict[str, Any]] = []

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
app.include_router(speech_sim.router)
speech_sim.slot_of = lambda name: S.llm.setdefault(name, LlmSlot())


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


# --------------------------------------------------------------------------- simulated model providers


@app.api_route("/llm/{slot}/{kind}/{rest:path}", methods=["GET", "POST"])
async def llm(slot: str, kind: str, rest: str, request: Request) -> Response:
    st = S.llm.setdefault(slot, LlmSlot())
    c = st.control
    try:
        sim = WireSimulator(kind, behaviour=c.behaviour, fault=st.take_fault(), fault_count=1)
        getattr(sim, f"_{sim.family}")
    except AttributeError as e:
        raise HTTPException(404, f"no simulated wire format for '{kind}'") from e
    body = await request.body()
    if c.delay_ms:
        await hold(c.delay_ms / 1000)
    try:
        resp = sim.handle(request.method, str(request.url), dict(request.headers), body)
    except SimTimeout:
        st.requests += [{**r, "kind": kind, "slot": slot, "outcome": "timeout", "at": _now()} for r in sim.requests]
        await asyncio.sleep(c.timeout_hold_s)
        return Response(status_code=504, content=b'{"error": {"message": "simulated timeout"}}', media_type="application/json")
    for r in sim.requests:
        r["headers"] = {k: ("[present]" if k in ("authorization", "api-key", "x-api-key", "x-goog-api-key") else v)
                        for k, v in r["headers"].items()}
        st.requests.append({**r, "kind": kind, "slot": slot, "outcome": resp.status, "at": _now()})
    del st.requests[:-500]
    if resp.chunks is None:
        return Response(status_code=resp.status, content=resp.body, headers=resp.headers)

    async def body_iter():  # type: ignore[no-untyped-def]
        for chunk in resp.chunks or []:
            if chunk == b"\x00<<cut>>":
                raise RuntimeError("simulated connection loss")  # the server drops the connection mid-stream
            yield chunk
            if c.chunk_delay_ms:
                await hold(c.chunk_delay_ms / 1000)

    return StreamingResponse(body_iter(), status_code=resp.status, headers=resp.headers)


class SttIn(BaseModel):
    """A consented audio fixture. ``declared_transcript`` is the fixture's sidecar text: this endpoint
    performs no speech recognition and exists to exercise the adapter, streaming and latency paths."""

    audio_sha256: str
    duration_ms: int = Field(ge=0, le=4 * 3600 * 1000)
    language: str = "en-IN"
    declared_transcript: str | None = Field(default=None, max_length=20000)
    interim: bool = True


@app.post("/stt/{slot}/transcribe")
async def stt(slot: str, body: SttIn) -> dict[str, Any]:
    st = S.llm.setdefault(f"stt-{slot}", LlmSlot())
    fault = st.take_fault()
    text = body.declared_transcript
    if text is None:
        text = str((speech_sim.fixtures.get(body.audio_sha256) or {}).get("transcript") or "")
    S.stt_requests.append({"slot": slot, "kind": "sandbox", "audio_sha256": body.audio_sha256, "duration_ms": body.duration_ms,
                           "language": body.language, "chars": len(text), "at": _now()})
    del S.stt_requests[:-500]
    if st.control.delay_ms:
        await hold(st.control.delay_ms / 1000)
    if fault == "timeout":
        await asyncio.sleep(st.control.timeout_hold_s)
        raise HTTPException(504, "simulated timeout")
    if fault in ("outage", "mid_stream"):
        raise HTTPException(503, "simulated outage")
    if fault == "rate_limit":
        raise HTTPException(429, "simulated rate limit", headers={"retry-after": "1"})
    if fault == "auth":
        raise HTTPException(401, "simulated credential failure")
    words = text.split()
    per = (body.duration_ms / len(words)) if words else 0
    segments = [{"text": w, "start_ms": int(i * per), "end_ms": int((i + 1) * per)} for i, w in enumerate(words)]
    return {"text": text, "language": body.language, "segments": segments,
            "engine": "sandbox-declared-transcript", "recognised": False}


@app.post("/_control/llm")
async def llm_control(body: LlmControl) -> dict[str, Any]:
    st = S.llm.setdefault(body.slot, LlmSlot())
    st.control, st.remaining = body, body.fault_count
    return {"slot": body.slot, "control": body.model_dump()}


@app.get("/_control/llm/requests")
async def llm_requests(slot: str | None = None) -> dict[str, Any]:
    rows = [r for name, st in S.llm.items() if slot in (None, name) for r in st.requests]
    stt = [*S.stt_requests, *speech_sim.requests]
    return {"requests": rows, "stt": stt if slot is None else [r for r in stt if r["slot"] == slot]}


# --------------------------------------------------------------------------- simulated public job feeds
#
# Same paths and response shapes as the providers' documented public endpoints, under /feeds/<kind>:
#   greenhouse       GET /v1/boards/{token}/jobs?content=true
#   lever            GET /v0/postings/{site}?mode=json&skip=&limit=
#   smartrecruiters  GET /v1/companies/{company}/postings?limit=&offset=   and   .../postings/{id}


class FeedControl(BaseModel):
    kind: str = Field(pattern="^(greenhouse|lever|smartrecruiters)$")
    board: str = Field(min_length=1, max_length=100)
    postings: list[dict[str, Any]] | None = None  # replace the board's postings: id, title, location, description, ...
    status: int | None = Field(default=None, ge=200, le=599)  # answer every request for this board with this status


@app.post("/_control/feeds")
async def feed_control(body: FeedControl) -> dict[str, Any]:
    key = f"{body.kind}/{body.board}"
    if body.postings is not None:
        S.feeds[key] = body.postings
    if body.status is not None:
        if body.status == 200:
            S.feed_status.pop(key, None)
        else:
            S.feed_status[key] = body.status
    return {"board": key, "postings": len(S.feeds.get(key, [])), "status": S.feed_status.get(key, 200)}


@app.get("/_control/feeds/requests")
async def feed_requests() -> list[dict[str, Any]]:
    return S.feed_requests


def _feed(kind: str, board: str, request: Request) -> list[dict[str, Any]]:
    key = f"{kind}/{board}"
    S.feed_requests.append({"kind": kind, "board": board, "path": request.url.path, "query": dict(request.query_params)})
    if key in S.feed_status:
        raise HTTPException(S.feed_status[key], "simulated provider error")
    if key not in S.feeds:
        raise HTTPException(404, "no such board")
    return S.feeds[key]


def _escape(markup: str) -> str:
    return markup.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _as_html(text: str) -> str:
    return "".join(f"<p>{line}</p>" if not line.startswith("- ") else f"<li>{line[2:]}</li>" for line in text.splitlines() if line.strip())


@app.get("/feeds/greenhouse/v1/boards/{token}/jobs")
async def greenhouse_jobs(token: str, request: Request, content: str = "false") -> dict[str, Any]:
    rows = _feed("greenhouse", token, request)
    jobs = []
    for p in rows:
        job: dict[str, Any] = {"id": p["id"], "internal_job_id": p.get("internal_job_id", p["id"]), "title": p["title"],
                               "updated_at": p.get("updated_at"), "requisition_id": p.get("requisition_id"),
                               "location": {"name": p.get("location")}, "language": "en", "metadata": None,
                               "absolute_url": p.get("url") or f"https://boards.greenhouse.io/{token}/jobs/{p['id']}"}
        if "first_published" in p:
            job["first_published"] = p["first_published"]
        if content == "true":
            job["content"] = _escape(_as_html(p.get("description", "")))  # the real API entity-escapes the HTML
            job["departments"], job["offices"] = [], []
        jobs.append(job)
    return {"jobs": jobs, "meta": {"total": len(jobs)}}


@app.get("/feeds/lever/v0/postings/{site}")
async def lever_postings(site: str, request: Request, skip: int = 0, limit: int = 100) -> list[dict[str, Any]]:
    rows = _feed("lever", site, request)
    out = []
    for p in rows[skip: skip + max(0, limit)]:
        text = p.get("description", "")
        out.append({"id": str(p["id"]), "text": p["title"], "hostedUrl": p.get("url") or f"https://jobs.lever.co/{site}/{p['id']}",
                    "applyUrl": f"https://jobs.lever.co/{site}/{p['id']}/apply",
                    "categories": {"location": p.get("location"), "commitment": p.get("commitment", "Full-time"), "team": p.get("team")},
                    "country": p.get("country"), "workplaceType": p.get("workplace", "unspecified"),
                    "description": _as_html(text), "descriptionPlain": text, "lists": p.get("lists", []),
                    "additional": "", "additionalPlain": "", "createdAt": p.get("created_ms")})
    return out


@app.get("/feeds/smartrecruiters/v1/companies/{company}/postings")
async def sr_postings(company: str, request: Request, limit: int = 10, offset: int = 0) -> dict[str, Any]:
    rows = _feed("smartrecruiters", company, request)
    limit = min(max(limit, 0), 100)
    content = [{"id": str(p["id"]), "uuid": str(p["id"]), "name": p["title"], "refNumber": p.get("ref"),
                "company": {"identifier": company, "name": p.get("company", company)}, "releasedDate": p.get("released"),
                "location": {"city": p.get("city"), "region": p.get("region"), "country": p.get("country", "in"),
                             "remote": bool(p.get("remote"))},
                "typeOfEmployment": {"id": "permanent", "label": "Full-time"}} for p in rows[offset: offset + limit]]
    return {"offset": offset, "limit": limit, "totalFound": len(rows), "content": content}


@app.get("/feeds/smartrecruiters/v1/companies/{company}/postings/{posting_id}")
async def sr_posting(company: str, posting_id: str, request: Request) -> dict[str, Any]:
    rows = _feed("smartrecruiters", company, request)
    p = next((x for x in rows if str(x["id"]) == posting_id), None)
    if p is None:
        raise HTTPException(404, "no such posting")
    return {"id": str(p["id"]), "name": p["title"], "active": True, "releasedDate": p.get("released"),
            "postingUrl": p.get("url") or f"https://jobs.smartrecruiters.com/{company}/{p['id']}",
            "applyUrl": f"https://jobs.smartrecruiters.com/{company}/{p['id']}?oga=true",
            "company": {"identifier": company, "name": p.get("company", company)},
            "jobAd": {"sections": {"jobDescription": {"title": "Job Description", "text": _as_html(p.get("description", ""))},
                                   "qualifications": {"title": "Qualifications", "text": _as_html(p.get("qualifications", ""))}}}}


@app.post("/_control/reset")
async def reset() -> dict[str, bool]:
    S.reset()
    return {"ok": True}


@app.get("/_control/stats")
async def stats() -> dict[str, Any]:
    return {"applications": len(S.applications), "deliveries": S.deliveries, "mail_sent": len(S.outbox),
            "mail_deliveries": S.mail_deliveries, "inbox": len(S.inbox), "faults": [f.model_dump() for f in S.faults],
            "llm_requests": {name: len(st.requests) for name, st in S.llm.items()},
            "pid": os.getpid(), "time": time.time()}


@app.middleware("http")
async def _no_store(request: Request, call_next):  # type: ignore[no-untyped-def]
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Sandbox"] = "careerpilot"
    return resp
