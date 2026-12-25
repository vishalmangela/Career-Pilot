"""The whole path under one application ID.

Acceptance test 55: profile -> job -> application -> documents -> approval -> submission -> e-mail -> interview
workspace -> practice -> feedback -> analytics, with the same application ID in every record and the document
revisions that were submitted pinned for good.

The applicant-tracking system, the mailbox and the recruiter's reply are the sandbox in this repository. Nothing
leaves the machine.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from tests import helpers as h

RECRUITER = "talent@harbourline.example.com"


async def rows_by_application(tenant_id: Any) -> dict[str, set[str]]:
    """For every table that has an ``application_id`` column: the distinct values stored for this tenant."""
    import asyncpg

    from tests.conftest import TEST_DB_URL

    conn = await asyncpg.connect(TEST_DB_URL.replace("postgresql+asyncpg://", "postgresql://"), timeout=15)
    try:
        tables = [r["table_name"] for r in await conn.fetch(
            "SELECT c.table_name FROM information_schema.columns c JOIN information_schema.columns t ON t.table_name = c.table_name "
            "AND t.table_schema = c.table_schema AND t.column_name = 'tenant_id' "
            "WHERE c.table_schema = 'public' AND c.column_name = 'application_id' ORDER BY 1")]
        out: dict[str, set[str]] = {}
        for t in tables:
            got = await conn.fetch(f'SELECT DISTINCT application_id::text AS a FROM "{t}" WHERE tenant_id = $1 AND application_id IS NOT NULL',  # noqa: S608
                                   tenant_id)
            if got:
                out[t] = {r["a"] for r in got}
        return out
    finally:
        await conn.close()


@pytest.mark.acceptance(55)
@pytest.mark.evidence("sandbox")
async def test_55_complete_flow_with_one_application_id_and_pinned_revisions(api, sandbox, evidence_note):
    # ------------------------------------------------------------------ profile and job
    facts = await h.onboard(api)
    await h.mailbox(api)
    assert sum(1 for f in facts if f["publishable"]) >= 10
    job = await h.import_sandbox_job(api, sandbox)
    assert 0 < job["score"]["score"] <= 100 and "not a hiring probability" in job["score"]["label"]
    jd_rev = job["jd_revision"]["id"]

    # ------------------------------------------------------------------ one application for the job
    app = await h.select(api, job["id"])
    A = app["id"]
    assert (await h.select(api, job["id"]))["id"] == A  # selecting again is the same application, not a second one
    assert [a["id"] for a in await api.get("/applications")] == [A]

    # ------------------------------------------------------------------ documents written for it
    await h.package(api, A)
    await h.answer_questionnaire(api, A)
    d = await api.get(f"/applications/{A}")
    rrev, lrev = d["resume"]["revision"], d["cover_letter"]["revision"]
    assert d["package"]["ready"] and d["documents_state"] == "draft" and d["job"]["id"] == job["id"]
    package_files = {f["filename"]: f["sha256"] for f in d["package"]["files"]}
    downloads = {}
    for rev in (rrev, lrev):
        for key in ("pdf_document_id", "docx_document_id"):
            if rev[key]:
                downloads[rev[key]] = hashlib.sha256(await api.get(f"/profile/documents/{rev[key]}/download")).hexdigest()
    assert package_files and set(package_files.values()) <= set(downloads.values())  # the package is exactly the files the candidate can download

    # ------------------------------------------------------------------ approval bound to these revisions, then submission
    approval = await api.post(f"/applications/{A}/approval")
    b = approval["binding"]
    assert approval["application_id"] == A and b["application_id"] == A and b["content_hash"] == d["package"]["content_hash"]
    assert b["revisions"]["jd"] == jd_rev and b["revisions"]["resume"] == rrev["id"] and b["revisions"]["cover_letter"] == lrev["id"]
    assert {f["sha256"] for f in b["files"]} == set(package_files.values())
    await h.approve(api, approval["id"])
    res = await api.post(f"/applications/{A}/submit")
    assert res["state"] == "confirmed" and res["dispatched"] is True
    received = await sandbox.applications()
    assert len(received) == 1 and received[0]["application_ref"] == res["external_ref"] and received[0]["content_hash"] == b["content_hash"]
    assert {f["sha256"] for f in received[0]["files"]} == set(package_files.values())

    s = await api.get(f"/applications/{A}")
    pinned = s["pinned"]
    assert s["id"] == A and s["status"] == "submitted" and s["documents_state"] == "submitted" and all(pinned.values())
    assert (pinned["jd_revision_id"], pinned["resume_revision_id"], pinned["cover_letter_revision_id"]) == (jd_rev, rrev["id"], lrev["id"])
    assert pinned["questionnaire_revision_id"] == b["revisions"]["questionnaire"]
    assert [r["external_ref"] for r in s["receipts"]] == [res["external_ref"]] and [a["state"] for a in s["attempts"]] == ["confirmed"]

    # ------------------------------------------------------------------ later edits never change what was submitted
    content = (await api.get(f"/studio/resume-revisions/{rrev['id']}"))["content"]
    newer = await api.post(f"/studio/resumes/{d['resume']['id']}/revisions", {"content": content, "note": "after submission"})
    newer_id = newer["revision"]["id"] if "revision" in newer else newer["id"]
    assert newer_id != rrev["id"]
    r = await api.request("POST", f"/applications/{A}/package", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "frozen_after_submission"
    after = await api.get(f"/applications/{A}")
    assert after["pinned"] == pinned and after["resume"]["revision"]["id"] == rrev["id"]  # the application still shows what was sent
    assert (await api.get(f"/studio/resume-revisions/{rrev['id']}"))["pinned"] is True
    r = await api.request("POST", f"/studio/resumes/{d['resume']['id']}/rollback/{newer.get('revision', newer)['revision_no']}")
    assert r.status_code in (200, 201, 409)  # whatever studio allows, the pin below must hold
    assert (await api.get(f"/applications/{A}"))["pinned"] == pinned

    # ------------------------------------------------------------------ e-mail on the same application
    await h.recruiter(api, "Harbourline Technologies Pvt Ltd", RECRUITER)
    draft = await api.post("/mail/drafts", {"kind": "follow_up", "application_id": A, "to": [RECRUITER], "attach": ["resume"]})
    assert draft["application_id"] == A
    assert [a["sha256"] for a in draft["attachments"]] == [downloads[rrev["pdf_document_id"]]]  # the submitted resume, not the newer edit
    mail_ok = await api.post(f"/mail/messages/{draft['id']}/approval")
    assert mail_ok["application_id"] == A and mail_ok["binding"]["application_id"] == A
    await h.approve(api, mail_ok["id"])
    assert (await api.post(f"/mail/messages/{draft['id']}/send"))["state"] == "sent"
    out = await sandbox.outbox()
    assert len(out) == 1 and out[0]["to"] == [RECRUITER]
    await sandbox.inject(to=api.email, from_addr=RECRUITER, subject=f"Re: {out[0]['subject']} - interview",
                         body="We would like to invite you for a technical interview on 14 January 2027 at 3:00 PM IST over Microsoft Teams. "
                              "Please confirm your availability.", in_reply_to=out[0]["message_id"], thread_id=out[0]["thread_id"])
    assert (await api.post("/mail/sync"))["by_class"] == {"interview": 1}
    threads = await api.get(f"/mail/threads?application_id={A}")
    assert len(threads) == 1
    messages = (await api.get(f"/mail/threads/{threads[0]['id']}"))["messages"]
    assert [m["direction"] for m in messages] == ["out", "in"] and {m["application_id"] for m in messages} == {A}
    rounds = (await api.get(f"/applications/{A}/workspace"))["interviews"]
    assert len(rounds) == 1 and rounds[0]["platform"] == "teams" and rounds[0]["application_id"] == A
    assert [r["id"] for r in (await api.get(f"/applications/{A}/interviews"))["items"]] == [rounds[0]["id"]]
    events = await api.get("/calendar/events")
    events = events["items"] if isinstance(events, dict) else events
    assert [(e["application_id"], e["interview_id"]) for e in events] == [(A, rounds[0]["id"])]
    assert (await api.get(f"/applications/{A}"))["pinned"] == pinned

    # ------------------------------------------------------------------ interview workspace, practice and feedback
    ws = await api.get(f"/applications/{A}/workspace")
    assert ws["application_id"] == A and ws["job"]["id"] == job["id"] and ws["documents"]["state"] == "submitted"
    assert ws["documents"]["jd_revision_id"] == jd_rev and ws["documents"]["resume_revision_id"] == rrev["id"]
    lib = await api.post(f"/applications/{A}/questions/build", {"batch": 60})
    assert lib["jd_revision_id"] == jd_rev and lib["total"] == 60
    sess = await api.post(f"/applications/{A}/interview/sessions", {"mode": "mock", "interview_id": rounds[0]["id"], "round_type": "technical",
                                                                     "round_minutes": 10, "clock": "reported"})
    assert sess["application_id"] == A
    for text in (h.GOOD_ANSWER, h.WEAK_ANSWER, h.GOOD_ANSWER):
        nxt = await api.post(f"/interview/sessions/{sess['id']}/mock/next")
        assert nxt["done"] is False
        got = await api.post(f"/interview/sessions/{sess['id']}/mock/answer", {"answer": text, "duration_s": 80})
        assert got["accepted"]
    fb = await api.post(f"/interview/sessions/{sess['id']}/finish")
    assert fb["application_id"] == A and fb["session_id"] == sess["id"] and fb["report"]["answers"] == 3 and fb["plan"]["items"]
    practice = await api.get(f"/practice?application_id={A}")
    practice = practice["items"] if isinstance(practice, dict) else practice
    assert practice and {p["application_id"] for p in practice} == {A}
    typed = await api.post(f"/applications/{A}/interview/sessions", {"mode": "typed"})
    ans = await api.post(f"/interview/sessions/{typed['id']}/answer", {"text": "How do you design Azure high availability across two regions?"})
    assert ans["application_id"] == A and ans["answers"][0]["text"]
    follow = await api.post(f"/interview/sessions/{typed['id']}/answer", {"text": "What happens if the entire region fails?"})
    assert follow["application_id"] == A and follow["turn_no"] == ans["turn_no"] + 1 and "azure_ha_dr" in follow["context"]["topic_keys"]
    # the next practice session comes from the report, on the same application
    assert fb["plan"]["next_session"]["suggested_on"] and fb["plan"]["next_session"]["focus"]
    tried = await api.post(f"/practice/{practice[0]['id']}/attempt", {"answer": h.GOOD_ANSWER, "duration_s": 80})
    assert tried["item"]["application_id"] == A and tried["item"]["repetitions"] >= 0 and tried["scored_by"] in ("evaluator", "self")

    # ------------------------------------------------------------------ analytics, the trail and the stored rows
    funnel = {x["key"]: x["count"] for x in (await api.get("/analytics/funnel"))["stages"]}
    assert funnel["discovered"] == 1 and funnel["submitted"] == 1
    final = await api.get(f"/applications/{A}")
    statuses = [e["to"] for e in final["timeline"] if e.get("to")]
    assert statuses[:1] and "submitted" in statuses and statuses.index("approved") < statuses.index("submitting") < statuses.index("submitted")
    assert final["pinned"] == pinned and final["status"] in ("scheduled", "screening", "responded")
    audit = await api.get("/audit?limit=300")
    about_app = [e["action"] for e in audit if e.get("target_id") == A or A in json.dumps(e.get("detail") or {})]
    assert len(about_app) >= 4 and (await api.get("/audit/integrity"))["ok"] is True
    stored = await rows_by_application(api.tenant_id)
    assert all(v == {A} for v in stored.values()), {t: v for t, v in stored.items() if v != {A}}
    for table in ("approvals", "submission_attempts", "submission_receipts", "application_events", "email_messages", "interviews",
                  "calendar_events", "workspaces", "questions", "interview_sessions", "feedback", "practice_items"):
        assert table in stored, (table, sorted(stored))
    assert await sandbox.applications() == received  # and still exactly one submission out there
    evidence_note(application_id="one id throughout", tables_carrying_it=sorted(stored), pinned_revisions=4, sandbox_submissions=1,
                  sandbox_emails_sent=1, interview_rounds=1, practice_items=len(practice), audit_events_about_it=len(about_app))
