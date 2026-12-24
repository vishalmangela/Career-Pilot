"""The first complete path from specification section 1, exercised over HTTP against the sandbox:

onboarding -> verified facts -> JD import -> scoring -> tailored PDF/DOCX -> approved sandbox delivery ->
tracking -> interview workspace -> mock follow-up -> feedback.
"""

from __future__ import annotations

import pytest

from tests import helpers as h

pytestmark = [pytest.mark.evidence("sandbox")]


async def test_first_complete_path(api, sandbox, evidence_note):
    # onboarding: upload a synthetic resume; extracted facts start unverified
    doc = await h.upload_resume(api)
    assert doc["document"]["scan_status"] == "clean"
    facts = await api.get("/profile/facts")
    assert facts and all(f["status"] != "verified" for f in facts)
    assert all(f["source_document_id"] == doc["document"]["id"] for f in facts if f["origin"] == "import")

    # the candidate verifies them and approves disclosure
    facts = await h.verify_all(api)
    assert {f["status"] for f in facts} <= {"verified", "expired"}  # an expired certification stays expired
    prefs = await api.get("/profile/preferences")
    await api.put("/profile/preferences", {**prefs, **h.PREFS})
    await api.drain()

    # JD import and explainable scoring
    job = await h.import_sandbox_job(api, sandbox)
    match = job["score"]
    assert "not a hiring probability" in match["label"]
    assert 0 <= match["score"] <= 100 and match["band"]
    assert len(match["components"]) == 8
    assert abs(sum(c["weight"] for c in match["components"]) - 100) < 1e-6

    # select -> application + workspace; tailored documents
    app = await h.select(api, job["id"])
    assert app["created"] is True and app["status"] == "analyzed"
    pkg = await h.package(api, app["id"])
    detail = await h.answer_questionnaire(api, app["id"])
    detail = await api.get(f"/applications/{app['id']}")
    assert detail["package"]["ready"], detail["package"]["problems"]
    files = detail["package"]["files"]
    assert files and all(f["sha256"] and f["filename"] for f in files)
    rrev = detail["resume"]["revision"]
    assert rrev["export_status"] == "ok" and rrev["docx_document_id"] and rrev["pdf_document_id"]
    pdf = await api.get(f"/profile/documents/{rrev['pdf_document_id']}/download")
    docx = await api.get(f"/profile/documents/{rrev['docx_document_id']}/download")
    assert pdf[:5] == b"%PDF-" and docx[:2] == b"PK"

    # nothing goes out without an approval
    r = await api.request("POST", f"/applications/{app['id']}/submit")
    assert r.status_code in (403, 409), r.text
    assert (await sandbox.stats())["applications"] == 0

    # approved sandbox delivery with a receipt
    res = await h.submit_approved(api, app["id"])
    assert res["state"] == "confirmed", res
    apps_at_sandbox = await sandbox.applications()
    assert len(apps_at_sandbox) == 1
    detail = await api.get(f"/applications/{app['id']}")
    assert detail["status"] == "submitted"
    assert detail["receipts"] and detail["receipts"][0]["external_ref"]
    assert detail["receipts"][0]["evidence_label"] == "sandbox"

    # tracking: the status history shows every step
    history = [e["to"] for e in detail["timeline"] if e.get("to")]
    assert history[0] == "discovered" and history[-1] == "submitted"
    await api.drain()

    # interview workspace, linked to the same application and pinned to the submitted documents
    ws = await api.get(f"/applications/{app['id']}/workspace")
    assert ws["application_id"] == app["id"]
    assert ws["documents"]["state"] == "submitted"
    assert ws["documents"]["resume_revision_id"] == detail["pinned"]["resume_revision_id"] == rrev["id"]

    lib = await api.post(f"/applications/{app['id']}/questions/build", {"batch": 250})
    assert lib["complete"] and lib["total"] == 220 and not lib["missing_coverage"]

    # mock interview with a probing follow-up, then scored feedback
    sess = await api.post(f"/applications/{app['id']}/interview/sessions", {"mode": "mock", "round_minutes": 10, "clock": "reported"})
    q1 = (await api.post(f"/interview/sessions/{sess['id']}/mock/next"))["question"]
    assert q1["kind"] == "question"
    a1 = await api.post(f"/interview/sessions/{sess['id']}/mock/answer",
                        {"answer": "First I confirm the scope and impact, then I stabilise the service. Because the business needs a clear "
                                   "answer, I agree one owner and a communication rhythm. Finally I review the result with the team.",
                         "duration_s": 55})
    assert a1["accepted"] and a1["follow_up"] and a1["follow_up"]["kind"] == "probe"
    q2 = (await api.post(f"/interview/sessions/{sess['id']}/mock/next"))["question"]
    assert q2["kind"] == "probe" and q2["text"] == a1["follow_up"]["text"]
    await api.post(f"/interview/sessions/{sess['id']}/mock/answer", {"answer": "I would add monitoring and test the failover every quarter, "
                                                                           "then report the result to stakeholders.", "duration_s": 30})
    fb = await api.post(f"/interview/sessions/{sess['id']}/finish")
    assert 0 <= fb["overall"] <= 100
    assert set(fb["scores"]) >= {"correctness", "relevance", "clarity", "duration", "repetition", "leadership", "communication"}
    assert len(fb["evidence"]) == 2 and fb["plan"]["items"]
    practice = await api.get(f"/practice?application_id={app['id']}")
    assert practice["items"]
    evidence_note(score=match["score"], band=match["band"], sandbox_ref=detail["receipts"][0]["external_ref"], feedback_overall=fb["overall"],
                  package_files=[f["filename"] for f in files], resume_revision=pkg["resume"]["revision"]["revision_no"])
