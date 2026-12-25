"""Applications: the right documents, approvals bound to exactly what is sent, sandbox submission,
no duplicates under concurrency, reconciliation after a timeout, and what a recruiter's reply changes.

Acceptance tests 11-16. Evidence label ``sandbox``: submissions go to this repository's sandbox ATS and e-mail
goes to its mail sink. Nothing here reaches a real employer, job board or mailbox, and no real ATS or mail
integration is verified by these tests.
"""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import update

from tests import helpers as h
from tests.fixtures import synthetic

pytestmark = pytest.mark.evidence("sandbox")

FILENAME = re.compile(r"AaravDeshmukh_[A-Za-z0-9]+_[A-Za-z0-9]+_\d{8}_v\d{2}\.(pdf|docx)")  # Candidate_Employer_Role_YYYYMMDD_vNN


async def prepared(api: Any, job_id: str) -> dict[str, Any]:
    app = await h.select(api, job_id)
    await h.package(api, app["id"])
    await h.answer_questionnaire(api, app["id"])
    return await api.get(f"/applications/{app['id']}")


async def approved(api: Any, app_id: str) -> dict[str, Any]:
    approval = await api.post(f"/applications/{app_id}/approval")
    return await h.approve(api, approval["id"])


def blocked(r: Any, code: str) -> dict[str, Any]:
    assert r.status_code in (403, 409), r.text
    assert r.json()["error"]["code"] == code, r.text
    return r.json()["error"]


@pytest.fixture
def quick_connector(sandbox):
    """The sandbox connector with a short timeout, so a simulated hang costs seconds, not the production timeout."""
    from cp_api.domain import applications as apps
    from cp_connectors.submission import SandboxAtsConnector

    apps.register_connector("sandbox_ats", lambda: SandboxAtsConnector(sandbox.base, timeout_s=1.5))
    yield
    apps._connector_factories.pop("sandbox_ats", None)  # noqa: SLF001


@pytest.mark.acceptance(11)
async def test_11_the_correct_employer_specific_resume_is_attached(api, sandbox, evidence_note):
    await h.onboard(api)
    await h.mailbox(api)
    jobs = await h.import_roles(api, [
        {"key": "a", "title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai, India"},
        {"key": "b", "title": "Cloud Operations Head", "employer": "Corvane Digital", "location": "Pune, India"}])
    a, b = await prepared(api, jobs["a"]["id"]), await prepared(api, jobs["b"]["id"])

    # each application carries the resume and letter written for its own employer and role
    for d, employer, role in ((a, "HarbourlineTechnologies", "VpCloud"), (b, "CorvaneDigital", "CloudOperationsHead")):
        names = [f["filename"] for f in d["package"]["files"]]
        assert len(names) == 2 and all(FILENAME.fullmatch(n) for n in names), names
        assert all(employer in n for n in names) and role in names[0], names
        assert d["resume"]["revision"]["filename_base"] in names[0].rsplit(".", 1)[0] or names[0].startswith(d["resume"]["revision"]["filename_base"])
    assert a["resume"]["id"] != b["resume"]["id"] and a["resume"]["revision"]["content_hash"] != b["resume"]["revision"]["content_hash"]
    assert {f["sha256"] for f in a["package"]["files"]}.isdisjoint({f["sha256"] for f in b["package"]["files"]})

    # the other employer's resume cannot be attached
    err = blocked(await api.request("POST", f"/applications/{a['id']}/resume", json={"resume_id": b["resume"]["id"]}), "wrong_resume")
    assert "different" in err["message"]
    assert (await api.get(f"/applications/{a['id']}"))["resume"]["id"] == a["resume"]["id"]
    # a general (not employer-specific) resume may be attached on purpose, and doing so needs a fresh approval
    general = await api.post("/studio/resumes", {"variant_key": "cloud_ops_head", "name": "General"})
    first = await api.post(f"/applications/{a['id']}/approval")
    swapped = await api.post(f"/applications/{a['id']}/resume", {"resume_id": general["id"]})
    assert swapped["resume"]["id"] == general["id"]
    assert next(x for x in await api.get("/approvals?status=") if x["id"] == first["id"])["status"] == "invalidated"
    await api.post(f"/applications/{a['id']}/resume", {"resume_id": a["resume"]["id"]})

    # an e-mail for application A attaches A's documents; B's file is refused
    await h.recruiter(api, "Harbourline Technologies", "talent@harbourline.example.com")
    draft = await api.post("/mail/drafts", {"kind": "application", "application_id": a["id"], "to": ["talent@harbourline.example.com"],
                                            "attach": ["resume", "cover_letter"]})
    attached = {x["filename"]: x for x in draft["attachments"]}
    assert set(attached) == {f["filename"] for f in a["package"]["files"]}
    assert {x["sha256"] for x in attached.values()} == {f["sha256"] for f in a["package"]["files"]}
    b_pdf = b["resume"]["revision"]["pdf_document_id"]
    r = await api.request("PATCH", f"/mail/messages/{draft['id']}", json={"attach": [b_pdf]})
    if r.status_code == 200:  # stored as a draft, but it can never be approved or sent like that
        why = blocked(await api.request("POST", f"/mail/messages/{draft['id']}/approval"), "message_not_ready")
        assert any("attach" in x.lower() or "application" in x.lower() for x in why["detail"]), why
    else:
        assert r.status_code in (409, 422), r.text
    assert await sandbox.outbox() == []
    evidence_note(files_a=[f["filename"] for f in a["package"]["files"]], files_b=[f["filename"] for f in b["package"]["files"]])


@pytest.mark.acceptance(12)
async def test_12_unapproved_sends_are_blocked_and_edits_invalidate_approvals(api, sandbox, evidence_note):
    from cp_api import models as m
    from cp_api.core import utcnow
    from cp_api.db import session_scope

    await h.onboard(api)
    await h.mailbox(api)
    app = await h.ready_application(api, sandbox)
    await h.recruiter(api, "Harbourline Technologies Pvt Ltd", "talent@harbourline.example.com")

    async def status_of(approval_id: str) -> dict[str, Any]:
        return next(x for x in await api.get("/approvals?status=") if x["id"] == approval_id)

    # ---------------- e-mail
    draft = await api.post("/mail/drafts", {"kind": "recruiter_intro", "application_id": app["id"], "to": ["talent@harbourline.example.com"],
                                            "attach": ["resume"]})
    blocked(await api.request("POST", f"/mail/messages/{draft['id']}/send"), "approval_required")
    ap1 = await api.post(f"/mail/messages/{draft['id']}/approval")
    bind = ap1["binding"]
    assert ap1["status"] == "pending" and ap1["action_type"] == "send_email" and bind["recipient"] == "talent@harbourline.example.com"
    assert bind["files"] and all(f["sha256"] and f["filename"] for f in bind["files"]) and bind["content_hash"] and ap1["expires_at"]
    blocked(await api.request("POST", f"/mail/messages/{draft['id']}/send"), "approval_required")  # requested is not approved
    # the candidate edits the text: what was asked for no longer exists
    await api.patch(f"/mail/messages/{draft['id']}", {"body": draft["body"] + "\n\nI am available for a call this week."})
    gone = await status_of(ap1["id"])
    assert gone["status"] == "invalidated" and gone["invalidated_reason"]
    r = await api.request("POST", f"/approvals/{ap1['id']}/decision", json={"decision": "approve"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "approval_not_pending"
    blocked(await api.request("POST", f"/mail/messages/{draft['id']}/send"), "approval_required")
    # changing the recipient after approval also invalidates it
    ap2 = await api.post(f"/mail/messages/{draft['id']}/approval")
    assert ap2["binding_hash"] != ap1["binding_hash"]
    await h.recruiter(api, "Harbourline Technologies Pvt Ltd", "hiring@harbourline.example.com", name="Hiring Lead")
    await api.patch(f"/mail/messages/{draft['id']}", {"to": ["hiring@harbourline.example.com"]})
    assert (await status_of(ap2["id"]))["status"] == "invalidated"
    # an approval that has expired cannot be used
    ap3 = await api.post(f"/mail/messages/{draft['id']}/approval")
    async with session_scope() as db:
        await db.execute(update(m.Approval).where(m.Approval.id == ap3["id"]).values(expires_at=utcnow() - timedelta(minutes=1)))
    r = await api.request("POST", f"/approvals/{ap3['id']}/decision", json={"decision": "approve"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "approval_expired"
    # a rejected request sends nothing
    ap4 = await api.post(f"/mail/messages/{draft['id']}/approval")
    await h.approve(api, ap4["id"], "reject")
    blocked(await api.request("POST", f"/mail/messages/{draft['id']}/send"), "approval_required")
    assert await sandbox.outbox() == []
    # approved as it stands now: exactly that text goes to exactly that recipient, once
    ap5 = await api.post(f"/mail/messages/{draft['id']}/approval")
    await h.approve(api, ap5["id"])
    assert (await api.get(f"/mail/messages/{draft['id']}"))["status"] == "approved" and await sandbox.outbox() == []  # approving is not sending
    went = await api.post(f"/mail/messages/{draft['id']}/send")
    assert went["state"] == "sent" and went["dispatched"] is True, went
    sent = await api.get(f"/mail/messages/{draft['id']}")
    assert sent["status"] == "sent" and sent["evidence_label"] == "sandbox"
    out = await sandbox.outbox()
    assert len(out) == 1 and out[0]["to"] == ["hiring@harbourline.example.com"] and "available for a call this week" in out[0]["body"]
    again = await api.post(f"/mail/messages/{draft['id']}/send")
    assert again["state"] == "already_sent" and again["dispatched"] is False and len(await sandbox.outbox()) == 1
    r = await api.request("PATCH", f"/mail/messages/{draft['id']}", json={"body": "changed after sending"})
    assert r.status_code == 409  # sent mail is history

    # ---------------- application
    blocked(await api.request("POST", f"/applications/{app['id']}/submit"), "approval_required")
    q1 = await api.post(f"/applications/{app['id']}/approval")
    qb = q1["binding"]
    assert q1["action_type"] == "submit_application" and len(qb["files"]) == 2 and qb["revisions"]["resume"] == app["resume"]["revision"]["id"]
    assert qb["revisions"]["jd"] and qb["content_hash"] and "policy_revision_id" in qb
    await h.approve(api, q1["id"])
    # the resume is edited after approval: a new revision, so the approval no longer covers what would be sent
    content = app["resume"]["revision"]["content"] if "content" in app["resume"]["revision"] else (
        await api.get(f"/studio/resume-revisions/{app['resume']['revision']['id']}"))["content"]
    content = {**content, "headline": content["headline"] + " | Mumbai"}
    await api.post(f"/studio/resumes/{app['resume']['id']}/revisions", {"content": content, "note": "headline"})
    after = await status_of(q1["id"])
    if after["status"] == "invalidated":
        blocked(await api.request("POST", f"/applications/{app['id']}/submit"), "approval_required")
    else:  # still marked approved, but the dispatch-time re-check refuses it
        blocked(await api.request("POST", f"/applications/{app['id']}/submit"), "approval_stale")
    assert (await sandbox.stats())["applications"] == 0
    # questionnaire answers are part of the binding too
    q2 = await api.post(f"/applications/{app['id']}/approval")
    assert q2["binding_hash"] != q1["binding_hash"] and q2["binding"]["revisions"]["resume"] != qb["revisions"]["resume"]
    await h.approve(api, q2["id"])
    res = await api.post(f"/applications/{app['id']}/submit")
    assert res["state"] == "confirmed" and (await sandbox.stats())["applications"] == 1
    assert (await status_of(q2["id"]))["status"] == "consumed"
    r = await api.request("POST", f"/applications/{app['id']}/resume", json={"resume_id": app["resume"]["id"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "frozen_after_submission"
    acts = [a["action"] for a in await api.get("/audit?limit=200")]
    assert "approval.invalidated" in acts or any("invalidat" in a for a in acts)
    evidence_note(email_approvals={"invalidated_by_edit": 2, "expired": 1, "rejected": 1, "used": 1}, sandbox_mail=1, sandbox_applications=1)


@pytest.mark.acceptance(13)
async def test_13_submission_through_the_authorised_sandbox_connector(api, sandbox, evidence_note):
    await h.onboard(api)
    app = await h.ready_application(api, sandbox)
    assert app["package"]["ready"] and app["package"]["manual_link"] is None
    await approved(api, app["id"])
    res = await api.post(f"/applications/{app['id']}/submit")
    assert res["state"] == "confirmed" and res["dispatched"] is True and res["external_ref"].startswith("SBX-APP-")

    got = await sandbox.applications()
    assert len(got) == 1
    rec = got[0]
    assert rec["application_ref"] == res["external_ref"] and rec["job_ref"].startswith("SBX-")
    assert rec["candidate_name"] == "Aarav Deshmukh" and rec["candidate_email"] == "aarav.deshmukh@example.com"
    assert {(f["filename"], f["sha256"]) for f in rec["files"]} == {(f["filename"], f["sha256"]) for f in app["package"]["files"]}
    assert all(FILENAME.fullmatch(f["filename"]) for f in rec["files"]) and rec["content_hash"] == app["package"]["content_hash"]
    assert rec["answers"] == app["questionnaire"]["answers"] and len(rec["idempotency_key"]) >= 16

    d = await api.get(f"/applications/{app['id']}")
    assert d["status"] == "submitted" and d["documents_state"] == "submitted"
    assert [(r["kind"], r["external_ref"], r["evidence_label"]) for r in d["receipts"]] == [("connector_receipt", res["external_ref"], "sandbox")]
    assert d["pinned"]["resume_revision_id"] == app["resume"]["revision"]["id"] and all(d["pinned"].values())
    assert [(a["state"], a["connector"], a["dispatch_count"]) for a in d["attempts"]] == [("confirmed", "sandbox_ats", 1)]
    statuses = [e["to"] for e in d["timeline"] if e.get("to")]
    assert statuses[-3:] == ["approved", "submitting", "submitted"]
    assert (await api.get("/caps"))["applications"]["used"] == 1

    # the sandbox can refuse: nothing is recorded as submitted, and the daily allowance is given back
    second = await h.ready_application(api, sandbox, index=1)
    await approved(api, second["id"])
    await sandbox.fault("reject_422")
    rej = await api.post(f"/applications/{second['id']}/submit")
    assert rej["state"] == "failed" and rej["application_status"] == "review" and len(await sandbox.applications()) == 1
    assert (await api.get(f"/applications/{second['id']}"))["receipts"] == [] and (await api.get("/caps"))["applications"]["used"] == 1

    # a posting on a real board has no automated submission here: a prepared package, the original link, and the
    # candidate's own confirmation
    job = await h.import_jd(api, synthetic.JD_VP_CLOUD_REMOTE, url="https://www.linkedin.com/jobs/view/4000000001")
    manual = await prepared(api, job["id"])
    assert manual["package"]["manual_link"] == "https://www.linkedin.com/jobs/view/4000000001"
    await approved(api, manual["id"])
    blocked(await api.request("POST", f"/applications/{manual['id']}/submit"), "manual_submission_required")
    assert (await api.get(f"/applications/{manual['id']}"))["status"] != "submitted"
    r = await api.request("POST", f"/applications/{manual['id']}/transition", json={"to": "submitted"})
    assert r.status_code in (409, 422)  # "submitted" needs a receipt or the candidate's explicit confirmation
    done = await api.post(f"/applications/{manual['id']}/confirm-manual", {"reference": "LI-4000000001", "note": "applied on the site"})
    assert done["status"] == "submitted" and done["receipts"][0]["evidence_label"] == "manual" and len(await sandbox.applications()) == 1
    matrix = {s["key"]: s for s in (await api.get("/job-sources/matrix"))["sources"]}
    # the sandbox connector is the only automated route, and a sandbox run is never called live
    assert matrix["sandbox_ats"]["submission"] == "sandbox_connector" and matrix["sandbox_ats"]["submission_status"]["verification"] == "sandbox"
    assert matrix["sandbox_ats"]["submission_status"]["live_verified"] is False and matrix["sandbox_ats"]["live_verified"] is False
    assert matrix["linkedin"]["submission"] == "manual" and matrix["linkedin"]["submission_status"]["verification"] == "untested"
    evidence_note(external_ref=res["external_ref"], files=[f["filename"] for f in rec["files"]], manual_board="linkedin: manual confirmation only",
                  live_verified=False)


@pytest.mark.acceptance(14)
async def test_14_no_duplicate_submission_under_concurrent_workers(api, sandbox, evidence_note):
    await h.onboard(api)
    job = await h.import_sandbox_job(api, sandbox)

    # ---- one application per job, however many times it is selected at once
    picks = await asyncio.gather(*[api.request("POST", "/applications", json={"job_id": job["id"]}) for _ in range(6)])
    assert all(p.status_code == 201 for p in picks)
    assert len({p.json()["id"] for p in picks}) == 1 and sum(1 for p in picks if p.json()["created"]) == 1
    app_id = picks[0].json()["id"]
    await h.package(api, app_id)
    await h.answer_questionnaire(api, app_id)
    await approved(api, app_id)

    # ---- eight workers submit the same approved application at the same moment
    results = await asyncio.gather(*[api.request("POST", f"/applications/{app_id}/submit") for _ in range(8)])
    bodies = [r.json() for r in results]
    assert all(r.status_code in (200, 409) for r in results), [r.text[:120] for r in results]
    dispatched = [b for r, b in zip(results, bodies, strict=True) if r.status_code == 200 and b.get("dispatched")]
    assert len(dispatched) == 1 and dispatched[0]["state"] == "confirmed"
    for r, b in zip(results, bodies, strict=True):
        if r.status_code == 200 and not b.get("dispatched"):
            assert b["state"] in ("already_in_progress", "already_submitted")
    stats = await sandbox.stats()
    assert stats["applications"] == 1 and list(stats["deliveries"].values()) == [1]  # the destination saw one request
    d = await api.get(f"/applications/{app_id}")
    assert d["status"] == "submitted" and len(d["attempts"]) == 1 and len(d["receipts"]) == 1 and d["attempts"][0]["dispatch_count"] == 1
    assert (await api.get("/caps"))["applications"]["used"] == 1  # the daily allowance was charged once

    # ---- afterwards, every further attempt is a no-op
    late = await asyncio.gather(*[api.post(f"/applications/{app_id}/submit") for _ in range(3)])
    assert {x["state"] for x in late} == {"already_submitted"} and (await sandbox.stats())["applications"] == 1
    recon = await asyncio.gather(*[api.post(f"/submissions/{d['attempts'][0]['id']}/reconcile") for _ in range(3)])
    assert all(x["state"] == "confirmed" and x["dispatched"] is False for x in recon)
    assert list((await sandbox.stats())["deliveries"].values()) == [1]

    # ---- approving twice at once: one decision wins
    job2 = await h.import_sandbox_job(api, sandbox, index=1)
    app2 = await prepared(api, job2["id"])
    ap = await api.post(f"/applications/{app2['id']}/approval")
    both = await asyncio.gather(*[api.request("POST", f"/approvals/{ap['id']}/decision", json={"decision": "approve"}) for _ in range(4)])
    assert sorted(r.status_code for r in both) == [200, 409, 409, 409]
    evidence_note(concurrent_submits=8, dispatched=1, destination_requests=1, concurrent_selects=6, applications_created=1)


@pytest.mark.acceptance(15)
async def test_15_a_timeout_is_reconciled_and_never_resubmitted_blindly(api, sandbox, quick_connector, evidence_note):
    await h.onboard(api)

    # ---- A: the destination stored the application, but we never heard back
    a = await h.ready_application(api, sandbox)
    await approved(api, a["id"])
    await sandbox.fault("timeout_after_accept", delay_s=4)
    res = await api.post(f"/applications/{a['id']}/submit")
    assert res["state"] == "uncertain" and res["application_status"] == "uncertain" and res["external_ref"] is None
    assert len(await sandbox.applications()) == 1  # it is there; we just do not know it yet
    d = await api.get(f"/applications/{a['id']}")
    assert d["status"] == "uncertain" and d["receipts"] == [] and d["attempts"][0]["reconcile_after"]
    notes = await api.get("/notifications")
    assert any(n["kind"] == "submission_uncertain" for n in (notes["items"] if isinstance(notes, dict) else notes))
    # trying again does not send again
    retry = await api.post(f"/applications/{a['id']}/submit")
    assert retry["state"] == "already_in_progress" and retry["dispatched"] is False
    r = await api.request("POST", f"/applications/{a['id']}/transition", json={"to": "submitted"})
    assert r.status_code in (409, 422)  # not without a receipt
    key_a = next(iter((await sandbox.stats())["deliveries"]))
    assert (await sandbox.stats())["deliveries"][key_a] == 1
    # reconciliation asks the destination what it holds, finds it, and records the receipt
    rec = await api.post(f"/submissions/{d['attempts'][0]['id']}/reconcile")
    assert rec["state"] == "confirmed" and rec["dispatched"] is False  # learned, not sent
    d = await api.get(f"/applications/{a['id']}")
    assert d["status"] == "submitted" and d["receipts"][0]["external_ref"] == (await sandbox.applications())[0]["application_ref"]
    assert (await sandbox.stats())["deliveries"][key_a] == 1 and d["attempts"][0]["dispatch_count"] == 1  # one request, ever

    # ---- B: the request never arrived, and at first the destination cannot even be asked
    b = await h.ready_application(api, sandbox, index=1)
    await approved(api, b["id"])
    await sandbox.fault("timeout_before_accept", delay_s=4)
    res = await api.post(f"/applications/{b['id']}/submit")
    assert res["state"] == "uncertain" and len(await sandbox.applications()) == 1
    attempt_b = (await api.get(f"/applications/{b['id']}"))["attempts"][0]["id"]
    key_b = next(k for k in (await sandbox.stats())["deliveries"] if k != key_a)
    await sandbox.fault("lookup_down")
    held = await api.post(f"/submissions/{attempt_b}/reconcile")
    assert held["state"] == "uncertain" and held["dispatched"] is False and "nothing was re-sent" in held["detail"]
    assert (await sandbox.stats())["deliveries"][key_b] == 1 and len(await sandbox.applications()) == 1
    # the destination answers "never received": only now is it sent again, under the same idempotency key
    fixed = await api.post(f"/submissions/{attempt_b}/reconcile")
    assert fixed["state"] == "confirmed" and fixed["dispatched"] is True
    stats = await sandbox.stats()
    assert stats["deliveries"][key_b] == 2 and stats["applications"] == 2
    assert sum(1 for x in await sandbox.applications() if x["idempotency_key"] == key_b) == 1
    db = await api.get(f"/applications/{b['id']}")
    assert db["status"] == "submitted" and len(db["attempts"]) == 1 and db["attempts"][0]["dispatch_count"] == 2 and len(db["receipts"]) == 1

    # ---- C: the due-queue does the same without anyone asking, and leaves settled attempts alone
    c = await h.ready_application(api, sandbox, index=2)
    await approved(api, c["id"])
    await sandbox.fault("timeout_after_accept", delay_s=4)
    assert (await api.post(f"/applications/{c['id']}/submit"))["state"] == "uncertain"
    from cp_api import models as m
    from cp_api.core import utcnow
    from cp_api.db import session_scope

    async with session_scope() as s:  # the back-off period has passed
        await s.execute(update(m.SubmissionAttempt).where(m.SubmissionAttempt.application_id == c["id"])
                        .values(reconcile_after=utcnow() - timedelta(seconds=1)))
    swept = await api.post("/submissions/reconcile-due")
    assert [x["state"] for x in swept] == ["confirmed"]
    assert await api.post("/submissions/reconcile-due") == []
    stats = await sandbox.stats()
    assert stats["applications"] == 3 and sorted(stats["deliveries"].values()) == [1, 1, 2]
    assert (await api.get("/caps"))["applications"]["used"] == 3
    evidence_note(stored_but_timed_out={"requests": 1, "result": "receipt recorded by lookup"},
                  never_arrived={"requests": 2, "same_idempotency_key": True, "stored_once": True},
                  lookup_unavailable="held as uncertain; nothing re-sent", connector_timeout_s=1.5)


REPLIES = [
    # key, subject, body, expected class, expected application status afterwards, follow-ups cancelled?
    ("receipt", "Application received", "Thank you for applying. This is an automated acknowledgement; we have received your application.",
     "receipt", "submitted", False),
    ("shortlist", "Your application - shortlisted", "We are pleased to inform you that you have been shortlisted for the next stage.",
     "shortlist", "screening", True),
    ("assessment", "Online assessment", "As a next step, please complete the online assessment using the test link within 3 days.",
     "assessment", "screening", True),
    ("documents", "Documents required", "Could you please share your last three payslips and your relieving letter?",
     "document_request", "responded", True),
    ("rejection", "Update on your application", "Thank you for your interest. Unfortunately we have decided not to move forward with your application.",
     "rejection", "rejected", True),
    ("offer", "Offer of employment", "We are delighted to extend an offer of employment for the position. The offer letter is attached.",
     "offer", "offer", True),
    ("other", "Quick question", "Thanks for the note. Are you open to relocating to Pune if needed?", "other", "responded", True),
]


@pytest.mark.acceptance(16)
async def test_16_replies_are_classified_update_status_and_cancel_followups(api, sandbox, evidence_note):
    await h.onboard(api)
    await h.mailbox(api)
    roles = [{"key": k, "title": "Cloud Operations Head", "employer": f"{k.title()}wick Systems", "location": "Mumbai, India"}
             for k, *_ in REPLIES] + [{"key": "interview", "title": "VP Cloud", "employer": "Interwick Systems", "location": "Mumbai, India"},
                                      {"key": "optout", "title": "VP Cloud", "employer": "Optwick Systems", "location": "Pune, India"},
                                      {"key": "bounce", "title": "VP Cloud", "employer": "Bouncewick Systems", "location": "Pune, India"}]
    jobs = await h.import_roles(api, roles)
    apps, sent, contact = {}, {}, {}
    for r in roles:
        k = r["key"]
        contact[k] = f"talent@{k}wick.example.com"
        await h.recruiter(api, r["employer"], contact[k])
        app = await h.select(api, jobs[k]["id"])
        await h.package(api, app["id"])
        # the application itself goes by e-mail to the employer's recruiter, with approval
        draft = await api.post("/mail/drafts", {"kind": "application", "application_id": app["id"], "to": [contact[k]], "attach": ["resume"]})
        ap = await api.post(f"/mail/messages/{draft['id']}/approval")
        await h.approve(api, ap["id"])
        went = await api.post(f"/mail/messages/{draft['id']}/send")
        assert went["state"] == "sent", went
        apps[k], sent[k] = app["id"], await api.get(f"/mail/messages/{draft['id']}")
        assert sent[k]["status"] == "sent"
    await api.drain()
    out = {x["to"][0]: x for x in await sandbox.outbox()}
    assert len(out) == len(roles)
    for k in apps:
        d = await api.get(f"/applications/{apps[k]}")
        assert d["status"] == "submitted" and d["receipts"], k  # the sent e-mail is the receipt for an e-mail application
        res = await api.post(f"/applications/{apps[k]}/followups")
        fu = await api.get(f"/followups?application_id={apps[k]}")
        assert [f["status"] for f in fu] == ["scheduled", "scheduled"] and [f["sequence_no"] for f in fu] == [1, 2], (k, res)

    async def reply(k: str, subject: str, body: str, **extra: Any) -> None:
        o = out[contact[k]]
        await sandbox.inject(to=api.email, from_addr=extra.pop("from_addr", contact[k]), subject=f"Re: {o['subject']} - {subject}", body=body,
                             in_reply_to=o["message_id"], thread_id=o["thread_id"], **extra)

    # ---- one reply of each kind
    for k, subject, body, *_ in REPLIES:
        await reply(k, subject, body, **({"headers": {"Auto-Submitted": "auto-replied"}} if k == "receipt" else {}))
    summary = await api.post("/mail/sync")
    assert summary["new"] == len(REPLIES) and summary["errors"] == []
    assert summary["by_class"] == {cls: 1 for _k, _s, _b, cls, *_ in REPLIES}
    for k, _s, _b, cls, status, cancels in REPLIES:
        d = await api.get(f"/applications/{apps[k]}")
        assert d["status"] == status, (k, d["status"])
        fu = await api.get(f"/followups?application_id={apps[k]}")
        if cancels:
            assert {f["status"] for f in fu} == {"cancelled"} and all(f["cancel_reason"] for f in fu), k
        else:
            assert {f["status"] for f in fu} == {"scheduled"}, k  # an automatic acknowledgement is not a reply
        thread = (await api.get(f"/mail/threads?application_id={apps[k]}"))[0]
        inbound = [x for x in (await api.get(f"/mail/threads/{thread['id']}"))["messages"] if x["direction"] == "in"]
        assert len(inbound) == 1 and inbound[0]["classification"] == cls and inbound[0]["classification_evidence"], k
    # a second sync changes nothing
    assert (await api.post("/mail/sync"))["new"] == 0

    # ---- an interview invitation creates the interview and its calendar entry
    await reply("interview", "Interview invitation", "We would like to invite you for a technical interview on 14 January 2027 at 3:00 PM IST "
                "over Microsoft Teams. Please confirm your availability.")
    assert (await api.post("/mail/sync"))["by_class"] == {"interview": 1}
    d = await api.get(f"/applications/{apps['interview']}")
    assert d["status"] in ("scheduled", "screening", "responded")
    rounds = (await api.get(f"/applications/{apps['interview']}/workspace"))["interviews"]
    assert len(rounds) == 1 and rounds[0]["platform"] == "teams"
    shared = (await api.get(f"/applications/{apps['interview']}/interviews"))["items"]  # the list safe to show on a shared screen
    assert [r["id"] for r in shared] == [rounds[0]["id"]] and "platform" not in shared[0] and "meeting_url" not in shared[0]
    assert {f["status"] for f in await api.get(f"/followups?application_id={apps['interview']}")} == {"cancelled"}

    # ---- an opt-out stops everything to that address
    await reply("optout", "Please stop", "Please do not contact me again and remove me from your mailing list.")
    assert (await api.post("/mail/sync"))["by_class"] == {"opt_out": 1}
    assert contact["optout"] in [s["email"] for s in await api.get("/suppressions")]
    assert {f["status"] for f in await api.get(f"/followups?application_id={apps['optout']}")} == {"cancelled"}
    r = await api.request("POST", "/mail/drafts", json={"kind": "follow_up", "application_id": apps["optout"], "to": [contact["optout"]]})
    if r.status_code in (200, 201):
        why = blocked(await api.request("POST", f"/mail/messages/{r.json()['id']}/approval"), "message_not_ready")
        assert any("suppression list" in x or "opted out" in x for x in why["detail"]), why
    else:
        assert r.status_code in (409, 422)

    # ---- a permanent bounce suppresses the address and stops its follow-ups; it is not a reply from a person
    o = out[contact["bounce"]]
    await sandbox.inject(to=api.email, from_addr="MAILER-DAEMON@sandbox.careerpilot.test", subject="Undelivered Mail Returned to Sender",
                         body=f"Delivery to the following recipient failed permanently:\n\n    {contact['bounce']}\n\n550 5.1.1 The email account "
                              "that you tried to reach does not exist.", in_reply_to=o["message_id"], thread_id=o["thread_id"],
                         headers={"X-Failed-Recipients": contact["bounce"], "Auto-Submitted": "auto-replied"})
    assert (await api.post("/mail/sync"))["by_class"] == {"bounce": 1}
    assert contact["bounce"] in [s["email"] for s in await api.get("/suppressions")]
    assert (await api.get(f"/mail/messages/{sent['bounce']['id']}"))["status"] == "bounced"
    assert {f["status"] for f in await api.get(f"/followups?application_id={apps['bounce']}")} == {"cancelled"}
    assert (await api.get(f"/applications/{apps['bounce']}"))["status"] == "submitted"

    # ---- mail that cannot be tied to one application is held for review and changes nothing
    await sandbox.inject(to=api.email, from_addr="someone@unknown-agency.example.net", subject="Regarding your profile",
                         body="We have decided not to move forward. Regards, Recruitment")
    amb = await api.post("/mail/sync")
    assert amb["new"] == 1 and amb["needs_review"] == 1
    review = await api.get("/mail/threads?needs_review=true")
    assert len(review) == 1 and review[0]["application_id"] is None
    assert (await api.get(f"/applications/{apps['receipt']}"))["status"] == "submitted"
    # the candidate links it by hand; only then does it belong to the application
    linked = await api.post(f"/mail/threads/{review[0]['id']}/resolve", {"application_id": apps["receipt"]})
    assert linked["application_id"] == apps["receipt"] and linked["needs_review"] is False

    # ---- a follow-up that became due is not sent once the conversation has moved on
    due = await api.post("/followups/process-due")
    assert due == [] or all(x.get("status") != "sent" for x in due)
    assert len(await sandbox.outbox()) == len(roles)
    evidence_note(classified={cls: status for _k, _s, _b, cls, status, _c in REPLIES}, interview="created from the invitation",
                  opt_out="suppressed", permanent_bounce="suppressed", ambiguous="held for review", mail="sandbox mail sink")
