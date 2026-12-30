"""Reusable steps for the acceptance tests. Every step goes through the public HTTP API."""

from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from tests.fixtures import synthetic


def usable_bash() -> str | None:
    """Path of a Bash that can run the repository's scripts, or None.

    On Windows ``bash`` on PATH may be the WSL launcher in System32, which starts a Linux distribution (or fails
    when none is installed) and does not see Windows paths. Git's Bash is used there instead."""
    found = shutil.which("bash")
    if os.name != "nt":
        return found
    candidates = []
    git = shutil.which("git")
    if git:   # <Git>/cmd/git.exe or <Git>/bin/git.exe -> <Git>/bin/bash.exe
        candidates.append(Path(git).resolve().parents[1] / "bin" / "bash.exe")
    if found and "system32" not in found.lower():
        candidates.insert(0, Path(found))
    return next((str(c) for c in candidates if c.is_file()), None)


PREFS = {"target_roles": ["Cloud Operations Head", "VP Cloud", "Director Cloud Infrastructure"], "locations": ["Mumbai", "Pune", "Remote"],
         "notice_days": 60, "work_authorization": ["India"], "timezone": "Asia/Kolkata", "answer_language": "en"}


async def upload_resume(api: Any, *, kind: str = "resume", content: bytes | None = None, filename: str = "aarav-resume.pdf",
                        mime: str = "application/pdf") -> dict[str, Any]:
    return await api.post("/profile/documents", files={"file": (filename, content or synthetic.resume_pdf(), mime)},
                          data={"kind": kind, "extract": "true"}, json=None)


async def verify_all(api: Any, *, disclosure: bool = True) -> list[dict[str, Any]]:
    """The candidate reviews the extracted facts and verifies them (optionally approving disclosure)."""
    ids = [f["id"] for f in await api.get("/profile/facts") if f["status"] in ("unverified", "needs_review")]
    if ids:
        await api.post("/profile/facts/verify", {"fact_ids": ids, "disclosure_approved": disclosure})
    return await api.get("/profile/facts")


async def onboard(api: Any) -> list[dict[str, Any]]:
    """Upload the synthetic resume, verify the facts and set preferences."""
    await upload_resume(api)
    facts = await verify_all(api)
    prefs = await api.get("/profile/preferences")
    await api.put("/profile/preferences", {**prefs, **PREFS})
    await api.drain()
    return facts


async def import_jd(api: Any, text: str = synthetic.JD_CLOUD_OPS_HEAD, *, url: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"description": text}
    if url:
        body["url"] = url
    res = await api.post("/jobs/import/text", body)
    return await api.get(f"/jobs/{res['items'][0]['job_id']}")


SANDBOX_EMPLOYERS = ("Harbourline Technologies", "Corvane Digital", "Tessaline Networks", "Orrin Cloudworks", "Velmora Systems")


async def import_sandbox_job(api: Any, sandbox: Any, text: str | None = None, *, index: int = 0) -> dict[str, Any]:
    """Import a posting that lives on the sandbox ATS, so automated (sandbox) submission is available.

    ``index`` gives a different posting each time: another reference and another employer. The same text
    under a second reference would (correctly) be recognised as a cross-posting of the first job.
    """
    jobs = (await sandbox.http.get("/ats/jobs")).json()
    ref = jobs[0]["ref"] if index == 0 and jobs else f"SBX-2{index:03d}"
    if text is None:
        text = synthetic.JD_CLOUD_OPS_HEAD if index == 0 else role_jd("Cloud Operations Head", SANDBOX_EMPLOYERS[index % len(SANDBOX_EMPLOYERS)],
                                                                      "Mumbai, India")
    res = await api.post("/jobs/import/items", {"items": [{"source_key": "sandbox_ats", "source_job_id": ref, "description": text}]})
    return await api.get(f"/jobs/{res['items'][0]['job_id']}")


async def select(api: Any, job_id: str) -> dict[str, Any]:
    return await api.post("/applications", {"job_id": job_id})


async def package(api: Any, app_id: str, **kw: Any) -> dict[str, Any]:
    return await api.post(f"/applications/{app_id}/package", kw)


async def answer_questionnaire(api: Any, app_id: str) -> dict[str, Any]:
    """The candidate confirms every open review item of the application questionnaire."""
    d = await api.get(f"/applications/{app_id}")
    q = d.get("questionnaire") or {}
    types = {x["key"]: x.get("type") for x in q.get("questions", [])}
    decisions = []
    for item in q.get("review_items", []):
        if item.get("resolved"):
            continue
        dec: dict[str, Any] = {"key": item["key"], "confirmed": True}
        if item.get("kind") != "assessment" and (q.get("answers") or {}).get(item["key"]) in (None, ""):
            dec["answer"] = {"number": 60, "boolean": True}.get(types.get(item["key"]), "To be discussed")
        decisions.append(dec)
    if decisions:
        d = await api.post(f"/applications/{app_id}/questionnaire/review", {"decisions": decisions})
    return d


async def approve(api: Any, approval_id: str, decision: str = "approve") -> dict[str, Any]:
    return await api.post(f"/approvals/{approval_id}/decision", {"decision": decision})


async def ready_application(api: Any, sandbox: Any, text: str | None = None, *, index: int = 0) -> dict[str, Any]:
    """Onboarded user -> sandbox job -> application with a complete, reviewed package."""
    job = await import_sandbox_job(api, sandbox, text, index=index)
    app = await select(api, job["id"])
    await package(api, app["id"])
    await answer_questionnaire(api, app["id"])
    return await api.get(f"/applications/{app['id']}")


async def submit_approved(api: Any, app_id: str) -> dict[str, Any]:
    approval = await api.post(f"/applications/{app_id}/approval")
    await approve(api, approval["id"])
    return await api.post(f"/applications/{app_id}/submit")


def sse_events(raw: bytes | str) -> list[dict[str, Any]]:
    text = raw.decode() if isinstance(raw, bytes) else raw
    out = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
    return out


async def add_provider(api: Any, sandbox: Any, slot: str, *, kind: str = "openai", privacy: str = "public_cloud",
                       approve: bool = True, enabled: bool = True, credential: bool = True, **over: Any) -> dict[str, Any]:
    """Configure a model provider that points at one of the sandbox's simulated providers."""
    body: dict[str, Any] = {"name": slot, "kind": kind, "endpoint": sandbox.llm_url(slot, kind), "privacy": privacy,
                            "model": "sim-chat-1", "embedding_model": "sim-embed-1", "enabled": enabled, "timeout_s": 5,
                            "price_in_per_mtok": 1.0, "price_out_per_mtok": 2.0}
    if kind == "rest":
        from cp_gateway.contract import REST_MAPPING

        body["extra"] = {"mapping": REST_MAPPING}
    if credential and privacy != "local":
        ref = await api.call("PUT", "/secrets", json={"name": f"{slot}-key", "value": SANDBOX_CREDENTIAL})
        body["secret_ref_id"] = ref["id"]
    else:
        body["auth_type"] = "none"
    body.update(over)
    p = await api.post("/providers", body)
    if approve and privacy != "local":
        p = await api.post(f"/providers/{p['id']}/destination", {"approved": True})
    return p


# a made-up value that only the sandbox ever receives; it is not a credential for any real service
SANDBOX_CREDENTIAL = "sandbox-only-credential-0000"
SANDBOX_AWS_ACCESS_KEY = "SANDBOXACCESSKEY0001"


# ----------------------------------------------------------------------------- audio fixtures


def spoken(text: str, *, lead_ms: int = 300, tail_ms: int = 700, rate: int = 16000, level: int = 7000, noise: int = 0) -> Any:
    """A synthetic clip standing in for ``text``: one tone burst per word, between leading and trailing silence.

    It is not speech and no engine could recognise it. The speech simulators return the text registered for the
    clip (``sandbox.speech``), so the clip only has to be unique per text and to look like speech to the
    voice-activity detector."""
    import hashlib
    import math
    import random
    import struct

    from cp_gateway import speech as sp

    rnd = random.Random(int(hashlib.sha256(text.encode()).hexdigest()[:12], 16))
    out: list[int] = [rnd.randint(-noise, noise) if noise else 0 for _ in range(int(rate * lead_ms / 1000))]
    for word in text.split():
        hz = 140 + int(hashlib.sha256(word.lower().encode()).hexdigest()[:4], 16) % 260
        n = int(rate * (0.09 + 0.015 * min(len(word), 10)))
        out += [int(level * math.sin(2 * math.pi * hz * i / rate)) + (rnd.randint(-noise, noise) if noise else 0) for i in range(n)]
        out += [rnd.randint(-noise, noise) if noise else 0 for _ in range(int(rate * 0.04))]
    out += [rnd.randint(-noise, noise) if noise else 0 for _ in range(int(rate * tail_ms / 1000))]
    return sp.Audio(struct.pack(f"<{len(out)}h", *out), rate)


async def add_engine(api: Any, sandbox: Any, slot: str, *, kind: str = "sandbox", privacy: str = "public_cloud", approve: bool = True,
                     enabled: bool = True, **over: Any) -> dict[str, Any]:
    """Configure a speech engine that points at one of the sandbox's simulated speech services."""
    body: dict[str, Any] = {"name": slot, "kind": kind, "endpoint": sandbox.stt_url(slot, kind), "privacy": privacy, "enabled": enabled,
                            "timeout_s": 5}
    if kind != "sandbox":
        value = f"{SANDBOX_AWS_ACCESS_KEY}:{SANDBOX_CREDENTIAL}" if kind == "aws_transcribe" else SANDBOX_CREDENTIAL
        ref = await api.call("PUT", "/secrets", json={"name": f"{slot}-stt-key", "value": value})
        body["secret_ref_id"] = ref["id"]
    if kind == "aws_transcribe":
        body["region"] = "ap-south-1"
    if kind == "custom":
        body["extra"] = CUSTOM_STT
    body.update(over)
    e = await api.post("/speech/engines", body)
    if approve and privacy != "local":
        e = await api.post(f"/speech/engines/{e['id']}/destination", {"approved": True})
    return e


CUSTOM_STT = {"auth_header": "x-api-key", "auth_prefix": "", "language_field": "lang", "text_path": "output.transcript",
              "segments_path": "output.parts", "segment_fields": {"text": "t", "start": "from", "end": "to", "speaker": "who"}}


async def send_audio(api: Any, session_id: str, clip: Any, **params: Any) -> dict[str, Any]:
    r = await api.request("POST", f"/interview/sessions/{session_id}/audio", content=clip if isinstance(clip, bytes) else clip.wav(),
                          params={k: v for k, v in params.items() if v is not None}, headers={"content-type": "audio/wav"})
    return {"status": r.status_code, **(r.json() if r.content else {})}


# ----------------------------------------------------------------------------- automation fixtures


def role_jd(title: str, employer: str, location: str, *, strong: bool = True) -> str:
    """A posting for the synthetic candidate. ``strong`` asks for what the candidate has evidence for;
    the weak form asks for things the candidate has no evidence of."""
    if strong:
        body = synthetic.JD_CLOUD_OPS_HEAD.split("About the role", 1)[1].replace("Cloud Operations Head", title)
        body = body.replace("Harbourline Technologies", employer)
    else:
        body = ("\nWe need a deeply hands-on engineer for our research platform.\n\nRequirements\n"
                "- 25+ years of experience building compilers\n"
                "- Must have: Rust, Haskell, formal verification, FPGA design, SAP HANA, Oracle Cloud Infrastructure (OCI)\n"
                "- PhD in computer science is required\n")
    return f"{title}\nEmployer: {employer}\nLocation: {location}\n\nAbout the role{body}"


async def import_roles(api: Any, roles: list[dict[str, Any]], *, source: str = "manual_feed") -> dict[str, dict[str, Any]]:
    """Import several postings in one call. Each role: title, employer, location, days_old, strong, ref."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    items = [{"source_key": r.get("source", source), "source_job_id": r.get("ref") or f"{r['employer']}-{r['title']}".replace(" ", "-"),
              "title": r["title"], "employer": r["employer"], "location": r["location"],
              "posted_at": (now - timedelta(days=r.get("days_old", 1))).isoformat(),
              "description": role_jd(r["title"], r["employer"], r["location"], strong=r.get("strong", True))} for r in roles]
    res = await api.post("/jobs/import/items", {"items": items})
    out = {}
    for r, item in zip(roles, res["items"], strict=True):
        out[r.get("key") or r["employer"]] = await api.get(f"/jobs/{item['job_id']}")
    return out


async def mailbox(api: Any, address: str | None = None) -> dict[str, Any]:
    """Connect the sandbox mailbox (the only kind tests may send from)."""
    return await api.post("/mail/accounts/sandbox", {"address": address or api.email})


async def recruiter(api: Any, employer: str, email: str, name: str = "Talent Team") -> dict[str, Any]:
    """Record a recruiting contact the candidate has confirmed for an employer."""
    return await api.put("/recruiters", {"email": email, "name": name, "employer_name": employer, "authorized": True})


# ----------------------------------------------------------------------------- "was this ever written anywhere?"


async def stored_text(tenant_id: Any, user_id: Any = None) -> str:
    """Every PostgreSQL row that belongs to a tenant - and, when given, the user's own row, which belongs to no
    tenant - as text."""
    import asyncpg

    from tests.conftest import TEST_DB_URL

    conn = await asyncpg.connect(TEST_DB_URL.replace("postgresql+asyncpg://", "postgresql://"), timeout=15)
    try:
        own: list[str] = []
        if user_id is not None:
            rows = await conn.fetch("SELECT row_to_json(x)::text AS j FROM users x WHERE id = $1", uuid.UUID(str(user_id)))
            own = [f"users: {r['j']}" for r in rows]
            assert own, "the user's row was not found"
        tables = [r["table_name"] for r in await conn.fetch(
            "SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name = 'tenant_id' ORDER BY 1")]
        out: list[str] = []
        for t in tables:
            rows = await conn.fetch(f'SELECT row_to_json(x)::text AS j FROM "{t}" x WHERE tenant_id = $1', tenant_id)  # noqa: S608 - names from the catalogue
            out += [f"{t}: {r['j']}" for r in rows]
        return "\n".join(own + out)
    finally:
        await conn.close()


async def redis_text(match: str = "*") -> str:
    """Every key and value in the test Redis database, as text."""
    from cp_api.deps import redis_client

    r = redis_client()
    out: list[str] = []
    async for k in r.scan_iter(match=match, count=500):
        kind = await r.type(k)
        if kind == "string":
            v: Any = await r.get(k)
        elif kind == "list":
            v = await r.lrange(k, 0, -1)
        elif kind == "hash":
            v = await r.hgetall(k)
        elif kind == "set":
            v = sorted(await r.smembers(k))
        elif kind == "zset":
            v = await r.zrange(k, 0, -1)
        elif kind == "stream":
            v = await r.xrange(k)
        else:
            v = kind
        out.append(f"{k} = {v}")
    return "\n".join(out)


class SpanTap:
    """Collects finished trace spans while a test runs, so their names, attributes and events can be searched."""

    def __init__(self) -> None:
        from opentelemetry import trace
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        self.exporter = InMemorySpanExporter()
        provider = trace.get_tracer_provider()
        self.attached = hasattr(provider, "add_span_processor")
        if self.attached:
            provider.add_span_processor(SimpleSpanProcessor(self.exporter))

    def text(self) -> str:
        out = []
        for sp in self.exporter.get_finished_spans():
            out.append(f"{sp.name} {dict(sp.attributes or {})} {[(e.name, dict(e.attributes or {})) for e in sp.events]}")
        return "\n".join(out)

    @property
    def count(self) -> int:
        return len(self.exporter.get_finished_spans())


# ----------------------------------------------------------------------------- spoken answers for mock interviews

GOOD_ANSWER = ("I would start from the business impact: which journeys must survive, and the RPO and RTO for each tier. "
               "Then within a region I spread the application across availability zones behind a zone-redundant load balancer, "
               "and for a regional failure I run a second region with health-probed global routing. "
               "Data is the hard part, so I state the replication mode, monitor replication lag and rehearse failover and failback. "
               "The trade-off is cost against recovery time, so I tier workloads and report the tested result against the objective.")
WEAK_ANSWER = "Um, I think we would basically just use the cloud and it should be fine, you know."
# words that only the candidate's own spoken answers contain (the product's knowledge text also says
# "zone-redundant load balancer", so that phrase proves nothing about what was stored)
GOOD_MARK, WEAK_MARK = "health-probed global routing", "it should be fine"


class StreamingASGITransport:
    """In-process transport that hands over the response body as the application sends it, and tells the
    application when the client goes away. ``httpx.ASGITransport`` collects the whole body first, so a stream
    cannot be watched, timed or dropped half-way through it."""

    def __init__(self, app: Any, client: tuple[str, int] = ("127.0.0.1", 50000)) -> None:
        self.app, self.client = app, client

    async def handle_async_request(self, request: Any) -> Any:
        import asyncio
        import contextlib

        import httpx

        body = await request.aread()
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": request.method,
                 "headers": [(k.lower(), v) for k, v in request.headers.raw], "scheme": request.url.scheme,
                 "path": request.url.path, "raw_path": request.url.raw_path.split(b"?")[0], "query_string": request.url.query,
                 "server": (request.url.host, request.url.port or 80), "client": self.client, "root_path": ""}
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        gone = asyncio.Event()
        delivered = False

        async def receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def run() -> None:
            try:
                await self.app(scope, receive, queue.put)
            except Exception as e:  # noqa: BLE001 - handed to the reader below
                await queue.put({"type": "error", "error": e})
            finally:
                await queue.put({"type": "done"})

        task = asyncio.create_task(run())
        first = await queue.get()
        if first["type"] == "error":
            raise first["error"]
        assert first["type"] == "http.response.start", first

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self) -> Any:
                while True:
                    msg = await queue.get()
                    if msg["type"] == "error":
                        raise msg["error"]
                    if msg["type"] == "done":
                        return
                    if msg["type"] == "http.response.body":
                        if msg.get("body"):
                            yield msg["body"]
                        if not msg.get("more_body"):
                            return

            async def aclose(self) -> None:
                gone.set()  # the application sees a disconnect, exactly as when a socket closes
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(task), 5)
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(Exception, asyncio.CancelledError):
                        await task

        return httpx.Response(first["status"], headers=first.get("headers") or [], stream=Body(), request=request)

    async def aclose(self) -> None:
        return None

    async def __aenter__(self) -> StreamingASGITransport:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None
