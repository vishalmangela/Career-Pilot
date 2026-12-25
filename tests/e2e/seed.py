"""Create one synthetic candidate with realistic records for the browser tests, through the public API only.

    python tests/e2e/seed.py [--api http://127.0.0.1:4201] [--sandbox http://127.0.0.1:4202] [--shapes DIR]

Everything is invented (see tests/fixtures/synthetic.py). Nothing leaves this machine: the stack started by
scripts/e2e_stack.py runs with external actions, model calls and job feeds in sandbox mode. The sign-in details
of the generated account are written to tests/e2e/.state/seed.json (git-ignored) and are never printed.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
for _p in (*(ROOT / "packages").glob("*"), *(ROOT / "services").glob("*")):
    if _p.is_dir():
        sys.path.append(str(_p))

from tests.fixtures import synthetic  # noqa: E402

STATE = Path(__file__).resolve().parent / ".state"
SANDBOX_CREDENTIAL = "sandbox-only-credential-0000"  # a made-up value only the local sandbox ever receives
PRIVATE_NOTE = "PRIVATE-NOTE-7Q4: ask about on-call compensation; do not mention the Northwind exit."


class Api:
    def __init__(self, base: str) -> None:
        self.http = httpx.Client(base_url=base + "/api", timeout=180)
        self.csrf: str | None = None

    def call(self, method: str, path: str, **kw: Any) -> Any:
        headers = dict(kw.pop("headers", {}) or {})
        if self.csrf and method not in ("GET", "HEAD"):
            headers["x-csrf-token"] = self.csrf
        r = self.http.request(method, path, headers=headers, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code} {r.text[:400]}")
        ct = r.headers.get("content-type", "")
        return r.json() if ct.startswith("application/json") else r.content

    def get(self, path: str, **kw: Any) -> Any:
        return self.call("GET", path, **kw)

    def post(self, path: str, json: Any = None, **kw: Any) -> Any:
        return self.call("POST", path, json=json, **kw) if "files" not in kw else self.call("POST", path, **kw)

    def put(self, path: str, json: Any = None) -> Any:
        return self.call("PUT", path, json=json)

    def patch(self, path: str, json: Any = None) -> Any:
        return self.call("PATCH", path, json=json)


def role_jd(title: str, employer: str, location: str) -> str:
    body = synthetic.JD_CLOUD_OPS_HEAD.split("About the role", 1)[1].replace("Cloud Operations Head", title)
    body = body.replace("Harbourline Technologies", employer)
    return f"{title}\nEmployer: {employer}\nLocation: {location}\n\nAbout the role{body}"


def settle(api: Api, seconds: float = 2.5) -> None:
    """The inline runtime delivers queued events about once a second."""
    time.sleep(seconds)
    api.get("/notifications")


def seed(api_base: str, sandbox_base: str) -> dict[str, Any]:
    api = Api(api_base)
    sbx = httpx.Client(base_url=sandbox_base, timeout=60)
    problems: list[str] = []
    out: dict[str, Any] = {"api": api_base, "sandbox": sandbox_base, "problems": problems, "private_note": PRIVATE_NOTE}

    def optional(name: str, fn: Any) -> Any:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - recorded, the core records above are what the tests depend on
            problems.append(f"{name}: {str(e)[:300]}")
            return None

    tag = secrets.token_hex(4)
    email, password = f"aarav.deshmukh+{tag}@example.com", "Sx-" + secrets.token_urlsafe(18)
    reg = api.post("/auth/register", {"email": email, "password": password, "full_name": synthetic.NAME, "account_name": "Deshmukh career search"})
    api.csrf = reg["csrf_token"]
    out.update(email=email, password=password, account_id=reg["account"]["id"], user_id=reg["user"]["id"])

    # ---- profile: resume, verification, a contradicting letter, preferences
    api.post("/profile/documents", files={"file": ("aarav-resume.pdf", synthetic.resume_pdf(), "application/pdf")},
             data={"kind": "resume", "extract": "true"})
    ids = [f["id"] for f in api.get("/profile/facts") if f["status"] in ("unverified", "needs_review")]
    api.post("/profile/facts/verify", {"fact_ids": ids, "disclosure_approved": True})
    optional("letter", lambda: api.post("/profile/documents", files={"file": ("northwind-letter.pdf", synthetic.letter_pdf(), "application/pdf")},
                                        data={"kind": "letter", "extract": "true"}))
    prefs = api.get("/profile/preferences")
    api.put("/profile/preferences", {**prefs, "target_roles": ["Cloud Operations Head", "VP Cloud", "Director Cloud Infrastructure"],
                                     "locations": ["Mumbai", "Pune", "Remote"], "notice_days": 60, "work_authorization": ["India"],
                                     "timezone": "Asia/Kolkata", "answer_language": "en"})
    facts = api.get("/profile/facts")
    verified = [f for f in facts if f["status"] == "verified"]
    case = optional("case", lambda: api.post("/profile/cases", {
        "title": "Data centre exit to Azure", "industry": "BFSI", "problem": "Two ageing data centres with lease expiry in nine months.",
        "constraints": "No change freeze during quarter end; regulated workloads.", "architecture": "Hub and spoke landing zone with Azure Site Recovery.",
        "role": "Programme owner for migration and operations readiness.", "investigation": "Dependency mapping of 450 servers in migration waves.",
        "root_cause": "", "technical_actions": "Azure Migrate assessments, wave plans, rehearsal failovers.",
        "managerial_actions": "Weekly steering with the customer CIO; vendor exit plan.", "resolution": "All workloads moved before lease expiry.",
        "impact": "450 servers migrated; RPO 15 minutes and RTO 2 hours achieved.", "lessons": "Rehearse failover before every wave.",
        "tags": ["migration", "azure", "disaster recovery"], "evidence_fact_ids": [f["id"] for f in verified if "450 servers" in f.get("statement", "")][:1],
        "customer_name": "Northwind banking customer", "customer_identity_cleared": False, "confidentiality": "restricted"}))
    if case:
        optional("case verify", lambda: api.post(f"/profile/cases/{case['id']}/verified"))
        out["case_id"] = case["id"]
    settle(api)

    # ---- discovery: a sandbox ATS posting plus pasted and bulk postings
    ats = sbx.get("/ats/jobs").json()
    ref = ats[0]["ref"] if ats else "SBX-0"
    res = api.post("/jobs/import/items", {"items": [{"source_key": "sandbox_ats", "source_job_id": ref, "description": synthetic.JD_CLOUD_OPS_HEAD}]})
    job_main = res["items"][0]["job_id"]
    pasted = {}
    for key, text in (("remote", synthetic.JD_VP_CLOUD_REMOTE), ("unknowns", synthetic.JD_UNKNOWNS), ("hard_gate", synthetic.JD_HARD_GATE)):
        pasted[key] = api.post("/jobs/import/text", {"description": text})["items"][0]["job_id"]
    now = datetime.now(UTC)
    bulk = api.post("/jobs/import/items", {"items": [
        {"source_key": "manual_feed", "source_job_id": f"{emp}-{title}".replace(" ", "-"), "title": title, "employer": emp, "location": loc,
         "posted_at": (now - timedelta(days=days)).isoformat(), "description": role_jd(title, emp, loc)}
        for title, emp, loc, days in (("VP Cloud", "Quillfield Labs", "Pune, India", 2), ("Cloud Delivery Head", "Tarnwick Systems", "Mumbai, India", 3),
                                      ("Director Cloud Infrastructure", "Fennimore Systems", "Bengaluru, India", 5))]})
    bulk_ids = [i["job_id"] for i in bulk["items"]]
    optional("save job", lambda: api.post(f"/jobs/{pasted['remote']}/save"))
    out["jobs"] = {"main": job_main, **pasted, "bulk": bulk_ids}

    # ---- the main application: package, review, approval, sandbox submission
    app = api.post("/applications", {"job_id": job_main})
    app_id = app["id"]
    api.post(f"/applications/{app_id}/package", {})
    detail = api.get(f"/applications/{app_id}")
    q = detail.get("questionnaire") or {}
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
        api.post(f"/applications/{app_id}/questionnaire/review", {"decisions": decisions})
    approval = api.post(f"/applications/{app_id}/approval")
    api.post(f"/approvals/{approval['id']}/decision", {"decision": "approve"})
    api.post(f"/applications/{app_id}/submit")
    settle(api)
    api.patch(f"/applications/{app_id}/workspace", {"private_notes": PRIVATE_NOTE})
    out["application_id"] = app_id

    # ---- a second application that is still waiting for the candidate's approval
    app2 = api.post("/applications", {"job_id": bulk_ids[0]})
    optional("package 2", lambda: api.post(f"/applications/{app2['id']}/package", {"variant_key": "vp_managed_services", "length": "two_page"}))
    out["application_draft_id"] = app2["id"]
    app3 = optional("application 3", lambda: api.post("/applications", {"job_id": bulk_ids[1]}))
    if app3:
        optional("shortlist 3", lambda: api.post(f"/applications/{app3['id']}/shortlist"))

    # ---- mail (sandbox mailbox only), a recruiter and a follow-up draft waiting for approval
    optional("mailbox", lambda: api.post("/mail/accounts/sandbox", {"address": email}))
    optional("recruiter", lambda: api.put("/recruiters", {"email": "talent@harbourline.example.com", "name": "Talent Team",
                                                          "employer_name": "Harbourline Technologies", "authorized": True}))
    draft = optional("draft", lambda: api.post("/mail/drafts", {"kind": "follow_up", "application_id": app_id, "to": ["talent@harbourline.example.com"]}))
    if draft:
        ap = optional("draft approval", lambda: api.post(f"/mail/messages/{draft['id']}/approval", {}))
        out["mail_draft_id"], out["mail_approval_id"] = draft["id"], (ap or {}).get("id")

    # ---- interview: schedule, question library, a finished mock session, a typed session
    when = (now + timedelta(days=3)).replace(microsecond=0)
    optional("interview", lambda: api.post(f"/applications/{app_id}/interviews", {"round_name": "Technical round", "round_type": "technical",
                                                                                 "scheduled_at": when.isoformat(), "platform": "teams"}))
    optional("library", lambda: api.post(f"/applications/{app_id}/questions/build", {"batch": 250}))
    mock = optional("mock session", lambda: api.post(f"/applications/{app_id}/interview/sessions", {"mode": "mock", "round_minutes": 10, "clock": "reported"}))
    if mock:
        def run_mock() -> None:
            api.post(f"/interview/sessions/{mock['id']}/mock/next")
            api.post(f"/interview/sessions/{mock['id']}/mock/answer", {
                "answer": "First I confirm the scope and impact, then I stabilise the service. Because the business needs a clear answer, "
                          "I agree one owner and a communication rhythm. Finally I review the result with the team.", "duration_s": 55})
            api.post(f"/interview/sessions/{mock['id']}/mock/next")
            api.post(f"/interview/sessions/{mock['id']}/mock/answer", {"answer": "I would add monitoring and test the failover every quarter, "
                                                                                 "then report the result to stakeholders.", "duration_s": 30})
            api.post(f"/interview/sessions/{mock['id']}/finish")
        optional("mock run", run_mock)
        out["mock_session_id"] = mock["id"]
    typed = optional("typed session", lambda: api.post(f"/applications/{app_id}/interview/sessions", {"mode": "typed"}))
    if typed:
        out["typed_session_id"] = typed["id"]
        optional("typed answer", lambda: api.post(f"/interview/sessions/{typed['id']}/answer", {"text": "How do you design disaster recovery on Azure?"}))

    # ---- supporting records for the other pages
    optional("salary", lambda: api.post("/salary", {"role": "VP Cloud", "location": "Mumbai", "currency": "INR", "low": 9.0e6, "high": 1.4e7,
                                                    "source": "Synthetic survey used for tests", "as_of": now.date().isoformat()}))
    optional("calendar", lambda: api.post("/calendar/events", {"title": "Practice block: disaster recovery", "starts_at": (now + timedelta(days=1)).isoformat(),
                                                              "ends_at": (now + timedelta(days=1, hours=1)).isoformat()}))

    def provider() -> None:
        ref_ = api.put("/secrets", {"name": "sandbox-model-key", "value": SANDBOX_CREDENTIAL})
        p = api.post("/providers", {"name": "sandbox-private", "kind": "openai", "endpoint": f"{sandbox_base}/llm/sandbox-private/openai/v1",
                                    "privacy": "private_cloud", "model": "sim-chat-1", "embedding_model": "sim-embed-1", "enabled": True,
                                    "timeout_s": 5, "price_in_per_mtok": 1.0, "price_out_per_mtok": 2.0, "secret_ref_id": ref_["id"]})
        api.post(f"/providers/{p['id']}/destination", {"approved": True})
        out["provider_id"] = p["id"]
    optional("provider", provider)

    def engine() -> None:
        e = api.post("/speech/engines", {"name": "sandbox-voice", "kind": "sandbox", "endpoint": f"{sandbox_base}/stt/sandbox-voice",
                                         "privacy": "public_cloud", "enabled": True, "timeout_s": 5})
        api.post(f"/speech/engines/{e['id']}/destination", {"approved": True})
        out["engine_id"] = e["id"]
    optional("speech engine", engine)

    def source() -> None:
        sbx.post("/_control/feeds", json={"kind": "greenhouse", "board": "harbourline", "status": None, "postings": [
            {"id": 7001, "title": "Head of Cloud Operations", "location": "Mumbai, India", "updated_at": now.isoformat(), "first_published": now.isoformat(),
             "released": now.isoformat(), "created_ms": int(now.timestamp() * 1000), "city": "Mumbai",
             "description": role_jd("Head of Cloud Operations", "Harbourline Technologies", "Mumbai, India").split("About the role", 1)[1]}]}).raise_for_status()
        s = api.post("/job-sources", {"source_key": "greenhouse", "label": "Harbourline Technologies", "config": {"board_token": "harbourline"}})
        api.post(f"/job-sources/{s['id']}/sync")
        out["source_id"] = s["id"]
    optional("job source", source)

    def policy() -> None:
        pols = api.get("/policies")["policies"]
        preset = next((p for p in pols if p.get("preset_key")), None)
        out["policy_id"] = preset["id"] if preset else None
        if preset:
            api.post(f"/policies/{preset['id']}/simulate")
    optional("policy", policy)
    optional("assistant", lambda: api.post("/assistant/ask", {"question": "How is my search going?"}))
    settle(api)
    return out


SHAPES = ["/auth/me", "/account", "/account/members", "/agent-runs?limit=5", "/agents", "/analytics/costs", "/analytics/funnel", "/analytics/overview",
          "/analytics/resume-performance", "/analytics/skills", "/analytics/time-saved", "/analytics/trends", "/answers", "/applications",
          "/applications/kanban", "/applications/{app}", "/applications/{app}/feedback", "/applications/{app}/interviews",
          "/applications/{app}/questions?full=false", "/applications/{app}/readiness", "/applications/{app}/workspace",
          "/applications/{app}/workspace?view=presentation", "/approvals", "/assistant", "/audit?limit=5", "/audit/integrity", "/auth/sessions",
          "/auth/sso/providers", "/automation/status", "/calendar/events", "/caps", "/costs/budgets", "/costs/usage", "/dashboard", "/employers",
          "/followups", "/interview/meta", "/interview/sessions/{mock}", "/interview/sessions/{typed}", "/job-sources", "/job-sources/matrix", "/jobs",
          "/jobs/{job}", "/mail/accounts", "/mail/kinds", "/mail/threads", "/notifications", "/policies", "/policies/schema", "/policies/{policy}",
          "/policies/{policy}/history", "/policies/{policy}/revisions", "/policy-runs", "/practice", "/privacy/storage", "/profile/cases",
          "/profile/conflicts", "/profile/documents", "/profile/facts", "/profile/preferences", "/profile/summary", "/providers", "/providers/catalog",
          "/providers/routing/preview?route=quality", "/recruiters", "/reports", "/salary", "/secrets", "/speech", "/speech/engines", "/studio/letters",
          "/studio/resumes", "/studio/variants", "/suppressions"]


def dump_shapes(out: dict[str, Any], target: Path) -> None:
    api = Api(out["api"])
    login = api.post("/auth/login", {"email": out["email"], "password": out["password"]})
    api.csrf = login["csrf_token"]
    target.mkdir(parents=True, exist_ok=True)
    subs = {"{app}": out["application_id"], "{job}": out["jobs"]["main"], "{mock}": out.get("mock_session_id", ""),
            "{typed}": out.get("typed_session_id", ""), "{policy}": out.get("policy_id") or ""}
    for path in SHAPES:
        real = path
        for k, v in subs.items():
            real = real.replace(k, str(v))
        name = path.strip("/").replace("/", "_").replace("?", "_").replace("=", "-").replace("{", "").replace("}", "")
        try:
            data = api.get(real)
        except Exception as e:  # noqa: BLE001
            data = {"__error__": str(e)[:300]}
        (target / f"{name}.json").write_text(json.dumps(data, indent=1, default=str)[:400000], encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:4201")
    ap.add_argument("--sandbox", default="http://127.0.0.1:4202")
    ap.add_argument("--shapes", default="", help="also write every GET response of the seeded account into this folder (development aid)")
    args = ap.parse_args()
    out = seed(args.api, args.sandbox)
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "seed.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    if args.shapes:
        dump_shapes(out, Path(args.shapes))
    print(json.dumps({"seeded": True, "application_id": out["application_id"], "problems": out["problems"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
