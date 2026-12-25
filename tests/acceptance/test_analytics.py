"""Dashboard, analytics, salary observations, report exports and the live event stream.

Every figure is checked against records this test created, including the denominators and sample sizes
shown with each rate. Evidence label: ``sandbox`` (model calls go to the sandbox's simulated provider).
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
from datetime import UTC, date, datetime, timedelta

import fitz
import pytest
from openpyxl import load_workbook

from tests import helpers as h

pytestmark = [pytest.mark.evidence("sandbox")]

EVIL = '=HYPERLINK("http://203.0.113.9/x","Quarterly bonus")'
ROLES = [
    {"key": "offer", "title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai, India", "source": "linkedin"},
    {"key": "rejected", "title": "Cloud Operations Head", "employer": "Corvane Digital", "location": "Pune, India", "source": "linkedin"},
    {"key": "responded", "title": "Cloud Delivery Head", "employer": "Tessaract Systems", "location": "Mumbai, India", "source": "naukri"},
    {"key": "waiting", "title": "Director Cloud Infrastructure", "employer": "Quillfield Labs", "location": "Pune, India", "source": "naukri"},
    {"key": "prepared", "title": "Head of Managed Services", "employer": EVIL, "location": "Mumbai, India", "source": "custom"},
    {"key": "untouched", "title": "Principal Compiler Engineer", "employer": "Ferrowick Research", "location": "Mumbai, India",
     "source": "custom", "strong": False},
]


async def move(api, app_id: str, *statuses: str) -> None:
    for s in statuses:
        await api.post(f"/applications/{app_id}/transition", {"to": s, "reason": "recorded by the candidate"})


async def scenario(api) -> dict[str, dict]:
    """Six postings; five applications; four submitted; outcomes: offer, rejection, a reply, silence."""
    await h.onboard(api)
    jobs = await h.import_roles(api, ROLES)
    apps = {}
    for key in ("offer", "rejected", "responded", "waiting", "prepared"):
        app = await h.select(api, jobs[key]["id"])
        await h.package(api, app["id"])
        apps[key] = app
    for key in ("offer", "rejected", "responded", "waiting"):
        await api.post(f"/applications/{apps[key]['id']}/confirm-manual", {"reference": f"portal-{key}"})
    await move(api, apps["offer"]["id"], "responded", "scheduled", "interviewed", "offer")
    await move(api, apps["rejected"]["id"], "rejected")
    await move(api, apps["responded"]["id"], "responded")
    return {"jobs": jobs, "apps": apps}


def stage(funnel: dict, key: str) -> int:
    return next(s["count"] for s in funnel["stages"] if s["key"] == key)


async def test_analytics_use_actual_records_and_show_their_denominators(api, sandbox, make_user, evidence_note):
    # ---- an account with nothing in it reports "not available", never 0% or invented numbers
    empty = await api.get("/analytics/funnel")
    assert all(s["count"] == 0 for s in empty["stages"])
    for r in empty["rates"].values():
        assert r["value"] is None and r["denominator"] == 0 and r["sample_size"] == 0 and r["small_sample"] is True and r["method"]
    assert (await api.get("/analytics/time-saved"))["estimated_minutes"] == 0
    assert (await api.get("/analytics/skills"))["skills"] == [] and (await api.get("/salary"))["observations"] == []
    board = await api.get("/dashboard")
    assert board["counts"] == {"active_jobs": 0, "applications": 0, "submitted": 0, "pending_approvals": 0, "upcoming_interviews": 0}
    assert board["agent_activity"] == [] and board["upcoming_interviews"] == [] and board["pending_approvals"] == []

    sc = await scenario(api)
    apps, jobs = sc["apps"], sc["jobs"]

    # ---- funnel: counts from status history, rates with numerator / denominator / sample size / method
    f = await api.get("/analytics/funnel")
    assert {s["key"]: s["count"] for s in f["stages"]} == {
        "discovered": 6, "tracked": 5, "shortlisted": 5, "documents": 5, "submitted": 4, "responded": 3, "screening": 1,
        "interview_scheduled": 1, "interviewed": 1, "offer": 1}
    assert f["outcomes"] == {"rejected": 1, "rejected_after_submission": 1, "withdrawn": 0}
    want = {"application_rate": (4, 5), "response_rate": (3, 4), "interview_rate": (1, 4), "offer_rate": (1, 4),
            "offer_per_interview": (1, 1), "rejection_rate": (1, 4)}
    for name, (num, den) in want.items():
        r = f["rates"][name]
        assert (r["numerator"], r["denominator"], r["sample_size"]) == (num, den, den), name
        assert r["value"] == round(num / den, 4) and r["small_sample"] is True and len(r["method"]) > 20
    assert "empty denominator" in f["method"]["empty"] and "too few" in f["method"]["small_sample"]

    # ---- trends by source, role and location
    t = await api.get("/analytics/trends")
    src = {r["name"]: r for r in t["by_source"]}
    assert (src["linkedin"]["applications"], src["linkedin"]["submitted"], src["linkedin"]["responded"], src["linkedin"]["offers"],
            src["linkedin"]["rejections"], src["linkedin"]["jobs_discovered"]) == (2, 2, 2, 1, 1, 2)
    assert (src["naukri"]["submitted"], src["naukri"]["responded"], src["naukri"]["response_rate"]["value"]) == (2, 1, 0.5)
    assert (src["custom"]["applications"], src["custom"]["submitted"], src["custom"]["jobs_discovered"]) == (1, 0, 2)
    assert src["custom"]["response_rate"]["value"] is None  # nothing submitted from that source: not 0%
    loc = {r["name"]: r for r in t["by_location"]}
    assert (loc["Mumbai"]["applications"], loc["Pune"]["applications"]) == (3, 2)
    assert {r["name"] for r in t["by_role"]} >= {"VP Cloud", "Cloud Operations Head"}
    week = (datetime.now(UTC) - timedelta(days=datetime.now(UTC).weekday())).date().isoformat()
    this_week = next(w for w in t["weekly"] if w["week_starting"] == week)
    assert (this_week["jobs_discovered"], this_week["submitted"], this_week["interviews"], this_week["offers"],
            this_week["rejections"]) == (6, 4, 1, 1, 1)
    assert t["sample"] == {"applications": 5, "jobs": 6}

    # a period that contains nothing yields nothing
    past = await api.get("/analytics/funnel?until=2020-01-01")
    assert stage(past, "discovered") == 0 and past["rates"]["response_rate"]["value"] is None
    r = await api.request("GET", "/analytics/funnel?since=2026-02-01&until=2026-01-01")
    assert r.status_code == 422

    # ---- resume performance: grouped by the variant actually attached; descriptive only
    rp = await api.get("/analytics/resume-performance")
    assert sum(v["applications"] for v in rp["variants"]) == 5 and sum(v["submitted"] for v in rp["variants"]) == 4
    assert "not" in rp["method"] and "evidence" in rp["method"]

    # ---- skill demand and gaps, with the sample it is computed over
    sk = await api.get("/analytics/skills?limit=200")
    assert sk["sample_size"] == 6 and sk["small_sample"] is True and "not the job market" in sk["method"]
    by = {r["skill"]: r for r in sk["skills"]}
    assert by["azure"]["jobs"] == 5 and by["azure"]["share_of_jobs"] == round(5 / 6, 4) and by["azure"]["gap"] is False
    # the sixth posting asks for SAP and Oracle Cloud, which the synthetic candidate has no evidence of
    assert by["sap"]["jobs"] == 1 and by["sap"]["jobs_without_verified_evidence"] == 1 and by["sap"]["gap"] is True
    assert {"sap", "oci"} <= {g["skill"] for g in sk["gaps"]} and "azure" not in {g["skill"] for g in sk["gaps"]}

    # ---- salary: only sourced, dated observations; currencies are never mixed
    sal = await api.get("/salary")
    posted = [o for o in sal["observations"] if o["kind"] == "posting"]
    assert len(posted) == 5 and all(o["currency"] == "INR" and o["as_of"] and "stated in the posting" in o["source"] for o in posted)
    for bad in ({"role": "VP Cloud", "currency": "INR", "median": 1.2e7, "as_of": date.today().isoformat()},          # no source
                {"role": "VP Cloud", "currency": "INR", "median": 1.2e7, "source": "Recruiter call"},                  # no date
                {"role": "VP Cloud", "currency": "INR", "source": "Recruiter call", "as_of": date.today().isoformat()},  # no figure
                {"role": "VP Cloud", "currency": "INR", "median": 1, "source": "x" * 5, "as_of": "2999-01-01"},        # future
                {"role": "VP Cloud", "currency": "INR", "median": 1, "source": "site", "as_of": "2026-01-01", "source_url": "javascript:alert(1)"}):
        assert (await api.request("POST", "/salary", json=bad)).status_code == 422, bad
    await api.post("/salary", {"role": "VP Cloud", "location": "Mumbai", "currency": "inr", "low": 9.0e6, "high": 1.4e7,
                               "source": "Recruiter call, Harbourline", "as_of": "2026-11-30"})
    usd = await api.post("/salary", {"role": "VP Cloud", "location": "Remote", "currency": "USD", "median": 210000,
                                     "source": "Offer letter (own record)", "as_of": "2026-10-15"})
    sal = await api.get("/salary")
    rows = [s for s in sal["summary"] if s["role"] == "VP Cloud"]
    assert sorted(r["currency"] for r in rows) == ["INR", "USD"]
    inr = next(r for r in rows if r["currency"] == "INR")
    assert inr["observations"] == 2 and inr["small_sample"] is True and "Recruiter call, Harbourline" in inr["sources"]
    assert "Nothing is converted" in sal["method"]
    await api.delete(f"/salary/{usd['id']}")
    assert [s["currency"] for s in (await api.get("/salary"))["summary"] if s["role"] == "VP Cloud"] == ["INR"]

    # ---- time saved is an estimate built from counted work and stated, editable assumptions
    ts = await api.get("/analytics/time-saved")
    done = {i["task"]: i for i in ts["items"]}
    assert ts["estimate"] is True and ts["method"].startswith("Estimate.")
    assert done["jd_analysis"]["completed"] == 6 and done["application_tracking"]["completed"] == 4
    assert done["resume_tailoring"]["completed"] >= 5 and done["cover_letter"]["completed"] >= 5
    assert ts["estimated_minutes"] == round(sum(i["completed"] * i["assumed_manual_minutes_each"] for i in ts["items"]), 1)
    changed = await api.put("/analytics/time-saved/assumptions", {"minutes": {"resume_tailoring": 20}})
    item = next(i for i in changed["items"] if i["task"] == "resume_tailoring")
    assert item["assumed_manual_minutes_each"] == 20 and item["default_minutes_each"] == 45 and item["customised"] is True
    assert changed["estimated_minutes"] == round(ts["estimated_minutes"] - done["resume_tailoring"]["completed"] * 25, 1)
    assert (await api.request("PUT", "/analytics/time-saved/assumptions", json={"minutes": {"made_up_task": 5}})).status_code == 422
    await api.put("/profile/preferences", {**h.PREFS})  # saving other preferences does not wipe the assumption
    assert next(i for i in (await api.get("/analytics/time-saved"))["items"] if i["task"] == "resume_tailoring")["customised"] is True

    # ---- costs: nothing was sent to a model, so nothing is reported; then one real (sandbox) call appears
    c0 = await api.get("/analytics/costs")
    assert c0["calls"] == 0 and c0["total_by_currency"] == {} and c0["all_estimated"] is None
    await h.add_provider(api, sandbox, "primary")
    await api.post("/providers/generate", {"prompt": "Say hello in five words.", "provider": "primary"})
    c1 = await api.get("/analytics/costs")
    assert c1["calls"] == 1 and c1["by_provider"][0]["key"].startswith("primary") and c1["by_provider"][0]["tokens_out"] > 0
    assert c1["all_estimated"] is True and list(c1["total_by_currency"]) == ["USD"] and c1["total_by_currency"]["USD"] > 0
    assert "estimated" in c1["method"]

    # ---- dashboard: what is pending now, each item pointing at its record
    when = (datetime.now(UTC) + timedelta(days=3)).replace(microsecond=0)
    await api.post(f"/applications/{apps['offer']['id']}/interviews", {"round_name": "Final round", "round_type": "executive",
                                                                       "scheduled_at": when.isoformat(), "platform": "teams"})
    await h.mailbox(api)
    await h.recruiter(api, "Quillfield Labs", "talent@quillfield.example.com")
    draft = await api.post("/mail/drafts", {"kind": "follow_up", "application_id": apps["waiting"]["id"],
                                            "to": ["talent@quillfield.example.com"]})
    approval = await api.post(f"/mail/messages/{draft['id']}/approval")
    await api.post("/profile/facts", {"fact_type": "achievement", "title": "Cost programme",
                                      "statement": "Led a cost optimisation programme across three business units."})
    await api.post("/account/emergency-stop", {"active": True, "reason": "analytics test"})
    d = await api.get("/dashboard")
    assert d["counts"] == {"active_jobs": 6, "applications": 5, "submitted": 4, "pending_approvals": 1, "upcoming_interviews": 1}
    assert d["pending_approvals"][0]["id"] == approval["id"] and d["pending_approvals"][0]["application_id"] == apps["waiting"]["id"]
    nxt = d["upcoming_interviews"][0]
    assert (nxt["application_id"], nxt["round"], nxt["employer"]) == (apps["offer"]["id"], "Final round", "Harbourline Technologies")
    assert {k["status"]: k["count"] for k in d["kanban"] if k["count"]} == {"resume_generated": 1, "submitted": 1, "responded": 1,
                                                                             "offer": 1, "rejected": 1} or sum(
        k["count"] for k in d["kanban"]) == 5
    risks = {r["key"]: r for r in d["risks"]}
    assert risks["emergency_stop"]["severity"] == "critical" and d["emergency_stop"] is True
    assert "unverified_facts" in risks and risks["unverified_facts"]["count"] >= 1
    assert d["agent_activity"] and all(a["agent"] and a["at"] for a in d["agent_activity"])
    assert all(x["evidence"] is not None and x["decision"] for x in d["decisions"])
    await api.post("/account/emergency-stop", {"active": False})

    # ---- none of it is visible to another tenant
    other = await make_user()
    assert stage(await other.get("/analytics/funnel"), "discovered") == 0
    assert (await other.get("/salary"))["observations"] == [] and (await other.get("/dashboard"))["counts"]["applications"] == 0
    assert (await other.request("DELETE", f"/salary/{usd['id']}")).status_code == 404
    evidence_note(jobs=6, applications=5, submitted=4, response_rate="3/4", offer_rate="1/4", skill_sample=6, model_calls=1,
                  empty_account_rates="null", _first_job=jobs["offer"]["id"])


async def test_reports_export_as_csv_excel_and_pdf_from_the_same_records(api, anon, make_user, evidence_note):
    sc = await scenario(api)
    listed = await api.get("/reports")
    assert listed["formats"] == ["csv", "xlsx", "pdf"] and "applications" in listed["reports"]
    sizes = {}
    for report in listed["reports"]:
        for fmt, media, magic in (("csv", "text/csv", b"\xef\xbb\xbf"), ("xlsx", "spreadsheetml", b"PK"), ("pdf", "application/pdf", b"%PDF")):
            r = await api.request("GET", f"/reports/{report}/export?format={fmt}")
            assert r.status_code == 200, (report, fmt, r.text[:200])
            assert media in r.headers["content-type"] and r.content.startswith(magic)
            assert r.headers["content-disposition"] == (
                f'attachment; filename="careerpilot_{report}_{datetime.now(UTC).strftime("%Y%m%d")}.{fmt}"')
            assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
            sizes[f"{report}.{fmt}"] = len(r.content)

    # CSV: one row per application, same values as the API
    raw = (await api.request("GET", "/reports/applications/export?format=csv")).content.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(raw)))
    assert len(rows) == 5 and {r["Application ID"] for r in rows} == {a["id"] for a in sc["apps"].values()}
    offer = next(r for r in rows if r["Application ID"] == sc["apps"]["offer"]["id"])
    assert (offer["Role"], offer["Employer"], offer["Status"], offer["Source"]) == ("VP Cloud", "Harbourline Technologies", "offer", "linkedin")
    assert offer["Submitted"] == offer["Offer"] == datetime.now(UTC).date().isoformat() and offer["Rejected"] == ""
    # text that a spreadsheet would execute is neutralised in both spreadsheet formats
    evil = next(r for r in rows if r["Status"] == "resume_generated")
    assert evil["Employer"].startswith("'=HYPERLINK")

    wb = load_workbook(io.BytesIO((await api.request("GET", "/reports/applications/export?format=xlsx")).content))
    ws = wb["Applications"]
    assert [c.value for c in ws[1]][:5] == ["Role", "Employer", "Location", "Source", "Status"] and ws.max_row == 6
    cells = [c for row in ws.iter_rows(min_row=2) for c in row]
    assert not any(c.data_type == "f" for c in cells)
    assert any(isinstance(c.value, str) and c.value.startswith("'=HYPERLINK") for c in cells)
    about = " ".join(str(r[0].value) for r in wb["About this report"].iter_rows())
    assert "Rows: 5" in about and "not a hiring probability" in about

    # funnel export carries numerators, denominators and the method next to every rate
    frows = list(csv.DictReader(io.StringIO((await api.request("GET", "/reports/funnel/export?format=csv")).content.decode("utf-8-sig"))))
    resp = next(r for r in frows if r["Measure"] == "Response rate")
    assert (resp["Value"], resp["Numerator"], resp["Denominator"]) == ("75.0%", "3", "4") and "submitted applications" in resp["Method"]

    # PDF: readable text with the same records
    pdf = fitz.open(stream=(await api.request("GET", "/reports/applications/export?format=pdf")).content, filetype="pdf")
    text = " ".join(page.get_text() for page in pdf)
    assert "CareerPilot report: Applications" in text and "Harbourline Technologies" in text and "Rows: 5" in text

    # a period filter applies to exports too; bad input is refused
    old = (await api.request("GET", "/reports/applications/export?format=csv&until=2020-01-01")).content.decode("utf-8-sig")
    assert len(list(csv.DictReader(io.StringIO(old)))) == 0
    assert (await api.request("GET", "/reports/applications/export?format=exe")).status_code == 422
    assert (await api.request("GET", "/reports/everything/export?format=csv")).status_code == 422

    # another tenant's export holds none of these records
    other = await make_user()
    theirs = (await other.request("GET", "/reports/applications/export?format=csv")).content.decode("utf-8-sig")
    assert "Harbourline" not in theirs and len(list(csv.DictReader(io.StringIO(theirs)))) == 0
    assert (await anon.request("GET", "/reports/applications/export?format=csv")).status_code == 401
    assert len(await api.get("/audit?action=report.exported&limit=200")) >= 24  # every export is on the audit trail
    evidence_note(reports=len(listed["reports"]), formats=3, files=len(sizes), bytes=sum(sizes.values()))


async def test_event_stream_is_authenticated_scoped_and_carries_ids_only(api, anon, make_user, monkeypatch, evidence_note):
    from cp_api.config import get_settings
    from cp_api.routers import realtime

    s = get_settings()
    monkeypatch.setattr(s, "sse_max_seconds", 15.0)
    monkeypatch.setattr(s, "sse_heartbeat_s", 1.0)

    assert (await anon.request("GET", "/events")).status_code == 401
    other = await make_user()
    await h.onboard(api)
    job = (await h.import_roles(api, ROLES[:1]))["offer"]  # its event is queued; nothing is delivered until the drain below

    async def act() -> None:
        await asyncio.sleep(1.5)  # after both streams have subscribed
        await api.drain()

    mine, theirs, _ = await asyncio.gather(api.request("GET", "/events"), other.request("GET", "/events"), act())
    assert mine.status_code == 200 and mine.headers["content-type"].startswith("text/event-stream")
    assert mine.headers["cache-control"] == "no-store"
    names = [ln[7:] for ln in mine.text.splitlines() if ln.startswith("event: ")]
    assert names[0] == "ready" and names[-1] == "reconnect" and "job.imported" in names
    events = h.sse_events(mine.text)
    imported = next(e for e in events if e.get("topic") == "job.imported")
    assert imported["job_id"] == job["id"] and set(imported) <= {"topic", "id", "at", "job_id", "application_id"}
    assert job["title"] not in mine.text and "Harbourline" not in mine.text  # identifiers only, never content
    assert ": keep-alive" in mine.text
    # the other tenant's stream received nothing about it
    assert "job.imported" not in theirs.text and job["id"] not in theirs.text

    # a revoked session ends its stream at the next check
    monkeypatch.setattr(realtime, "RECHECK_S", 0.5)
    monkeypatch.setattr(s, "sse_max_seconds", 20.0)

    async def revoke() -> None:
        await asyncio.sleep(1.0)
        async with realtime.session_scope() as db:
            from cp_api import models as m
            from sqlalchemy import update

            await db.execute(update(m.Session).where(m.Session.user_id == other.user_id).values(revoked_at=datetime.now(UTC)))

    started = asyncio.get_event_loop().time()
    ended, _ = await asyncio.gather(other.request("GET", "/events"), revoke())
    assert asyncio.get_event_loop().time() - started < 10
    closed = [e for e in h.sse_events(ended.text) if e.get("reason")]
    assert closed and closed[-1]["reason"] == "session_ended"
    assert (await other.request("GET", "/events")).status_code == 401
    assert realtime._open == {}  # every stream released its slot
    evidence_note(events_seen=names, cross_tenant_leak=False, closed_on_revocation=True, payload_keys=sorted(imported))
    assert json.dumps(events)  # frames are valid JSON
