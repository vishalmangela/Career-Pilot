"""Discovery: acceptance test 10 (dedupe of alerts and cross-postings) and the public-feed sync
(incremental, paged, expiry with cancellation, failure handling, capability matrix).

Alert e-mails are synthetic text (``mock`` input); the Greenhouse / Lever / SmartRecruiters boards are the
sandbox's simulated feeds, which answer on the providers' documented paths. Evidence label: ``sandbox``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cp_connectors import sources as feeds
from cp_contracts.taxonomy import role_fit

from tests import helpers as h
from tests.fixtures import synthetic

pytestmark = [pytest.mark.evidence("sandbox")]

ALERT = """Jobs you may be interested in

VP Cloud
Harbourline Technologies - Mumbai
https://www.linkedin.com/jobs/view/4100200300?trk=eml-jobalert&refId=abc123

Cloud Operations Head
Corvane Digital - Pune
https://www.linkedin.com/jobs/view/4100200301?trk=eml-jobalert&refId=def456

See all jobs
https://www.linkedin.com/jobs/search/alerts/

Unsubscribe
https://www.linkedin.com/comm/psettings/unsubscribe?x=1
"""


async def board(sandbox, kind: str, name: str, postings: list[dict] | None = None, status: int | None = None) -> dict:
    r = await sandbox.http.post("/_control/feeds", json={"kind": kind, "board": name, "postings": postings, "status": status})
    r.raise_for_status()
    return r.json()


async def feed_requests(sandbox) -> list[dict]:
    return (await sandbox.http.get("/_control/feeds/requests")).json()


def posting(pid: int, title: str, location: str, employer: str, *, days: int = 1, extra: str = "") -> dict:
    when = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    return {"id": pid, "title": title, "location": location, "updated_at": when, "first_published": when, "released": when,
            "created_ms": int((datetime.now(UTC) - timedelta(days=days)).timestamp() * 1000), "city": location.split(",")[0],
            "description": h.role_jd(title, employer, location).split("About the role", 1)[1] + extra}


async def all_jobs(api, status: str = "active") -> list[dict]:
    return (await api.get(f"/jobs?status={status}&limit=200&exclude_excluded_employers=false"))["items"]


@pytest.mark.acceptance(10)
async def test_10_dedupe_alerts_and_cross_postings(api, sandbox, evidence_note):
    await h.onboard(api)

    # 1. a job-alert e-mail: two postings; navigation and unsubscribe links are not jobs
    first = await api.post("/jobs/import/alert", {"subject": "2 new jobs for VP Cloud", "body": ALERT,
                                                  "sender": "jobalerts-noreply@linkedin.com"})
    assert first["parsed"] == 2 and first["created"] == 2
    jobs = await all_jobs(api)
    assert sorted(j["title"] for j in jobs) == ["Cloud Operations Head", "VP Cloud"]
    assert {j["source"] for j in jobs} == {"linkedin"}
    vp = next(j for j in jobs if j["title"] == "VP Cloud")

    # 2. the same alert again the next day, with different tracking parameters on the links
    again = await api.post("/jobs/import/alert", {"subject": "2 new jobs", "sender": "jobalerts-noreply@linkedin.com",
                                                  "body": ALERT.replace("refId=abc123", "refId=zzz999&utm_source=mail")})
    assert again["created"] == 0 and again["unchanged"] + again["duplicates"] == 2
    assert len(await all_jobs(api)) == 2

    # 3. another board announces the same role: employer, title and city agree, and an alert carries nothing else
    naukri = await api.post("/jobs/import/alert", {
        "subject": "VP Cloud jobs in Mumbai", "sender": "info@naukri.com",
        "body": "VP Cloud\nHarbourline Technologies Pvt Ltd - Mumbai\nhttps://www.naukri.com/job-listings-vp-cloud-harbourline-140925001\n"})
    assert naukri["created"] == 0 and naukri["duplicates"] == 1
    assert naukri["items"][0]["job_id"] == vp["id"] and naukri["items"][0]["matched_by"] == "similar_text"

    # 4. the employer's own board (Greenhouse feed) carries the full description of that role, and one more role
    await board(sandbox, "greenhouse", "harbourline", [
        posting(7001, "VP Cloud", "Mumbai, India", "Harbourline Technologies"),
        posting(7002, "Director Cloud Infrastructure", "Mumbai, India", "Harbourline Technologies")])
    src = await api.post("/job-sources", {"source_key": "greenhouse", "label": "Harbourline Technologies",
                                          "config": {"board_token": "harbourline"}})
    sync = await api.post(f"/job-sources/{src['id']}/sync")
    assert (sync["listed"], sync["created"], sync["duplicates"]) == (2, 1, 1), sync
    merged = next(i for i in sync["jobs"] if i["outcome"] == "duplicate")
    assert merged["job_id"] == vp["id"] and merged["enriched"] is True
    jobs = await all_jobs(api)
    assert sorted(j["title"] for j in jobs) == ["Cloud Operations Head", "Director Cloud Infrastructure", "VP Cloud"]
    detail = await api.get(f"/jobs/{vp['id']}")
    # one job, three sightings; it now carries the real description and points at the employer's page
    assert sorted(s["source_key"] for s in detail["sources"]) == ["greenhouse", "linkedin", "naukri"]
    assert detail["source"] == "greenhouse" and "greenhouse.io/harbourline/jobs/7001" in detail["url"]
    assert detail["jd_revision"]["revision_no"] == 2 and "disaster recovery" in detail["description"].lower()
    assert [r["revision_no"] for r in detail["revisions"]] == [2, 1]  # the headline is kept as history
    assert detail["score"]["score"] > vp["match"]["score"]  # scored on the description, not on a headline

    # 5. the same description pasted from an aggregator, wrapped in that site's boilerplate
    wrapped = ("VP Cloud\nHarbourline Technologies\nMumbai, Maharashtra\nApply now\n\n" + detail["description"]
               + "\n\nReport job. Indeed may be compensated by this employer.")
    pasted = await api.post("/jobs/import/text", {"description": wrapped, "url": "https://in.indeed.com/viewjob?jk=9f3a1c&from=serp",
                                                  "title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai"})
    assert pasted["created"] == 0 and pasted["items"][0]["outcome"] == "duplicate" and pasted["items"][0]["job_id"] == vp["id"]

    # 6. not over-merged: a different role at the same employer and city, and the same title at another employer
    other = await api.post("/jobs/import/items", {"items": [
        {"source_key": "custom", "title": "VP Cloud", "employer": "Quillfield Labs", "location": "Mumbai, India",
         "description": h.role_jd("VP Cloud", "Quillfield Labs", "Mumbai, India")},
        {"source_key": "custom", "title": "Head of Cloud Security", "employer": "Harbourline Technologies", "location": "Mumbai, India",
         "description": h.role_jd("Head of Cloud Security", "Harbourline Technologies", "Mumbai, India", strong=False)}]})
    assert other["created"] == 2 and other["duplicates"] == 0
    assert len(await all_jobs(api)) == 5

    # 7. nothing is duplicated by syncing again, and nothing unchanged is re-imported
    resync = await api.post(f"/job-sources/{src['id']}/sync")
    assert (resync["listed"], resync["changed"], resync["created"], resync["expired"]) == (2, 0, 0, 0)
    assert len(await all_jobs(api)) == 5
    evidence_note(alert_postings=2, sightings_of_one_job=3, jobs_after_all_imports=5, merged_by=["same link", "employer+title+city",
                  "similar text"], alert_input="mock", feed="sandbox")


async def test_starter_employers_connect_in_one_step_and_only_their_local_jobs_arrive(api, sandbox, monkeypatch):
    from cp_api.domain import sources

    monkeypatch.setattr(sources, "STARTER_BOARDS", {"greenhouse": {"harbourline": "Harbourline Technologies"}, "lever": {"corvane": "Corvane Digital"}})
    await board(sandbox, "greenhouse", "harbourline", [
        posting(7101, "VP Cloud", "Mumbai, India", "Harbourline Technologies"),
        posting(7102, "Director Cloud", "Indianapolis, Indiana", "Harbourline Technologies")])
    assert await api.post("/job-sources/connect-starters") == {"connected": 2, "already": 0}
    assert await api.post("/job-sources/connect-starters") == {"connected": 0, "already": 2}
    src = next(s for s in await api.get("/job-sources") if s["source_key"] == "greenhouse")
    sync = await api.post(f"/job-sources/{src['id']}/sync")
    assert (sync["listed"], sync["created"]) == (2, 1), sync
    assert [j["title"] for j in await all_jobs(api)] == ["VP Cloud"]


async def test_target_roles_come_before_other_fields(api):
    await h.onboard(api)
    assert [role_fit(t, ["VP Cloud"]) for t in ("Vice President, Cloud", "Senior Cloud Engineer", "Head of Payroll")] == [2, 1, 0]
    await api.post("/jobs/import/items", {"items": [
        {"source_key": "custom", "title": t, "employer": e, "location": "Mumbai, India", "description": d} for t, e, d in (
            ("Payroll Associate", "Corvane Digital", h.role_jd("Payroll Associate", "Corvane Digital", "Mumbai, India")),
            ("VP Cloud", "Harbourline Technologies", "VP Cloud. Runs our cloud platforms from Mumbai. Fifteen years of banking expected."))]})
    items = (await api.get("/jobs?status=active&sort=score"))["items"]
    assert [(j["title"], j["role_fit"]) for j in items] == [("VP Cloud", 2), ("Payroll Associate", 0)]
    assert items[0]["match"]["score"] < items[1]["match"]["score"]


async def test_feed_sync_is_incremental_paged_and_expires_removed_postings(api, sandbox, make_user, evidence_note, monkeypatch):
    await h.onboard(api)
    monkeypatch.setattr(feeds.LeverFeed, "page", 2)            # small pages so paging is exercised with few postings
    monkeypatch.setattr(feeds.SmartRecruitersFeed, "page", 2)

    # ---- Lever: skip/limit paging
    lever = [posting(100 + i, t, "Pune, India", "Corvane Digital") for i, t in enumerate(
        ["VP Cloud", "Cloud Delivery Head", "Cloud Operations Head", "Director Cloud Infrastructure", "Head of Managed Services"])]
    for p in lever:
        p["id"] = f"0a1b2c3d-0000-4000-8000-{p['id']:012d}"
    await board(sandbox, "lever", "corvane", lever)
    src = await api.post("/job-sources", {"source_key": "lever", "config": {"site": "corvane", "employer": "Corvane Digital"}})
    assert src["label"] == "Corvane Digital" and src["discovery"]["verification"] == "untested"
    first = await api.post(f"/job-sources/{src['id']}/sync")
    assert (first["listed"], first["created"], first["requests"], first["complete"]) == (5, 5, 3, True)
    assert first["evidence_label"] == "sandbox" and first["source"]["discovery"]["verification"] == "sandbox"
    reqs = [r for r in await feed_requests(sandbox) if r["kind"] == "lever"]
    assert [r["path"] for r in reqs] == ["/feeds/lever/v0/postings/corvane"] * 3
    assert [(r["query"]["mode"], r["query"]["skip"], r["query"]["limit"]) for r in reqs] == [("json", "0", "2"), ("json", "2", "2"),
                                                                                           ("json", "4", "2")]

    # ---- incremental: one posting edited, one new, the rest untouched
    lever[1]["description"] += "\n- Must have: FinOps practice ownership and cloud cost governance\n"
    lever.append(posting(0, "Cloud Programme Director", "Pune, India", "Corvane Digital") | {"id": "0a1b2c3d-0000-4000-8000-000000000199"})
    await board(sandbox, "lever", "corvane", lever)
    second = await api.post(f"/job-sources/{src['id']}/sync")
    assert (second["listed"], second["changed"], second["created"], second["revised"], second["unchanged_skipped"]) == (6, 2, 1, 1, 4)
    edited = next(i for i in second["jobs"] if i["outcome"] == "revised")
    jd = await api.get(f"/jobs/{edited['job_id']}")
    assert jd["jd_revision"]["revision_no"] == 2 and "finops practice ownership" in jd["description"].lower()
    assert jd["revisions"][0]["diff_from_prev"]  # what changed is recorded against the previous revision

    # ---- expiry: the employer takes a posting down while an approval for it is waiting
    target = next(j for j in await all_jobs(api) if j["title"] == "VP Cloud")
    app = await h.select(api, target["id"])
    await h.package(api, app["id"])
    await h.mailbox(api)
    await h.recruiter(api, "Corvane Digital", "hiring@corvane.example.com")
    draft = await api.post("/mail/drafts", {"kind": "application", "application_id": app["id"], "to": ["hiring@corvane.example.com"],
                                            "attach": ["resume"]})
    approval = await api.post(f"/mail/messages/{draft['id']}/approval")
    assert approval["status"] == "pending"
    await board(sandbox, "lever", "corvane", [p for p in lever if p["title"] != "VP Cloud"])
    third = await api.post(f"/job-sources/{src['id']}/sync")
    assert (third["listed"], third["expired"], third["changed"]) == (5, 1, 0)
    await api.drain()
    assert (await api.get(f"/jobs/{target['id']}"))["status"] == "expired"
    assert target["id"] not in {j["id"] for j in await all_jobs(api)}
    after = next(a for a in await api.get("/approvals?status=invalidated") if a["id"] == approval["id"])
    assert "expired" in after["invalidated_reason"]
    r = await api.request("POST", f"/mail/messages/{draft['id']}/send")
    assert r.status_code in (403, 409) and await sandbox.outbox() == []  # nothing goes out for a job that was taken down

    # ---- a provider failure records the error and expires nothing
    await board(sandbox, "lever", "corvane", status=500)
    r = await api.request("POST", f"/job-sources/{src['id']}/sync")
    assert r.status_code == 503 and r.json()["error"]["code"] == "feed_http_error"
    state = next(s for s in await api.get("/job-sources") if s["id"] == src["id"])
    assert "HTTP 500" in state["last_error"] and state["discovery"]["verification"] == "sandbox"  # still the last proven state
    assert len(await all_jobs(api)) == 5
    await board(sandbox, "lever", "corvane", status=200)

    # ---- SmartRecruiters: limit/offset paging, description read per posting, only for new or changed ones
    sr = [posting(900 + i, t, "Mumbai, India", "Tessaract Systems") for i, t in enumerate(["VP Cloud", "Cloud Operations Head", "SRE Lead"])]
    await board(sandbox, "smartrecruiters", "Tessaract", sr)
    s2 = await api.post("/job-sources", {"source_key": "smartrecruiters", "config": {"company": "Tessaract"}})
    one = await api.post(f"/job-sources/{s2['id']}/sync")
    assert (one["listed"], one["created"], one["requests"]) == (3, 3, 2 + 3)  # two list pages, three postings read
    two = await api.post(f"/job-sources/{s2['id']}/sync")
    assert (two["listed"], two["changed"], two["requests"]) == (3, 0, 2)      # nothing changed: no posting is read again
    made = next(j for j in await all_jobs(api) if j["employer"] == "Tessaract" and j["title"] == "SRE Lead")
    assert "smartrecruiters.com/Tessaract/902" in (await api.get(f"/jobs/{made['id']}"))["url"]

    # ---- configuration is validated; sources without a permitted feed cannot be configured; unknown boards fail closed
    for bad in ({"source_key": "greenhouse", "config": {"board_token": "../../etc"}},
                {"source_key": "greenhouse", "config": {"board_token": "acme/jobs?x=1"}},
                {"source_key": "lever", "config": {"site": "acme", "region": "moon"}}):
        r = await api.request("POST", "/job-sources", json=bad)
        assert r.status_code == 422 and r.json()["error"]["code"] == "bad_source_config", r.text
    r = await api.request("POST", "/job-sources", json={"source_key": "linkedin", "config": {"company": "acme"}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_feed"
    ghost = await api.post("/job-sources", {"source_key": "greenhouse", "config": {"board_token": "no-such-board"}})
    r = await api.request("POST", f"/job-sources/{ghost['id']}/sync")
    assert r.status_code == 503 and r.json()["error"]["code"] == "feed_not_found"
    assert next(s for s in await api.get("/job-sources") if s["id"] == ghost["id"])["discovery"]["verification"] == "failed"

    # ---- another tenant sees and reaches none of it
    stranger = await make_user()
    assert await stranger.get("/job-sources") == []
    assert (await stranger.request("POST", f"/job-sources/{src['id']}/sync")).status_code == 404
    assert (await stranger.request("DELETE", f"/job-sources/{src['id']}")).status_code == 404
    evidence_note(lever_pages=3, incremental_changed=2, expired_on_removal=1, approvals_invalidated=1,
                  smartrecruiters_requests_first=5, smartrecruiters_requests_second=2)


async def test_capability_matrix_separates_discovery_and_submission(api, sandbox):
    m = await api.get("/job-sources/matrix")
    by = {s["key"]: s for s in m["sources"]}
    named_in_spec = {"linkedin", "naukri", "indeed", "foundit", "glassdoor", "cutshort", "hirist", "instahyre", "wellfound", "shine",
                     "timesjobs", "iimjobs", "google_jobs", "microsoft", "amazon", "google_careers", "greenhouse", "lever", "workday",
                     "smartrecruiters", "successfactors", "oracle", "custom"}
    assert named_in_spec <= set(by) and m["mode"] == "sandbox"
    for key in named_in_spec:
        s = by[key]
        assert s["submission"] == "manual", key                      # no real source is submitted to automatically
        assert s["live_verified"] is False and s["discovery_status"]["live_verified"] is False
        assert s["submission_status"] == {"verification": "untested", "verified_at": None, "live_verified": False}
        assert s["discovery_status"]["verification"] == "untested" and s["last_sync_at"] is None and s["last_error"] is None
        assert s["notes"] and s["discovery_auth"] and s["submission_auth"]
    automated = {k for k in named_in_spec if by[k]["automated_discovery"]}
    assert automated == {"greenhouse", "lever", "smartrecruiters"}
    for key in automated:
        assert by[key]["documentation"].startswith("https://") and "public_feed" in by[key]["discovery"]
    for key in named_in_spec - automated:
        assert "public_feed" not in by[key]["discovery"] and by[key]["documentation"] is None
    assert by["linkedin"]["discovery"] == ["email_alert", "link_import", "paste", "file_import"]

    # after a real run the row shows it, still separately for discovery and submission
    await sandbox.http.post("/_control/feeds", json={"kind": "greenhouse", "board": "acme", "postings": []})
    src = await api.post("/job-sources", {"source_key": "greenhouse", "config": {"board_token": "acme"}})
    await api.post(f"/job-sources/{src['id']}/sync")
    gh = next(s for s in (await api.get("/job-sources/matrix"))["sources"] if s["key"] == "greenhouse")
    assert gh["discovery_status"]["verification"] == "sandbox" and gh["discovery_status"]["live_verified"] is False
    assert gh["submission_status"]["verification"] == "untested" and gh["last_sync_at"] and len(gh["configured"]) == 1
    assert synthetic.NAME not in str(m)
