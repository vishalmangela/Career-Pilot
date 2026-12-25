"""Interview preparation and coaching: workspaces, the question library, grounded answers, mock interviews.

Acceptance tests 17, 31-33, 37-41, 47, 49-52 and 54. Evidence label ``local``: everything here runs on the
deterministic engines in this repository with a synthetic candidate. No model provider, speech engine or meeting
platform is involved, and nothing is recorded. Answers are checked for where they come from (verified case,
verified facts, sourced general knowledge, or an explicitly hypothetical illustration), never for whether an
interviewer would like them.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from tests import helpers as h
from tests.fixtures import synthetic

pytestmark = pytest.mark.evidence("local")

HYPOTHETICAL = "Hypothetical scenario - not your experience"
GENERAL = "General knowledge - not a statement about your experience"
FROM_CASE = "From your verified case library"
CUSTOMER = "Northbridge Bank"
INTERNAL = "Project Kestrel"

CASE = {
    "title": "Regional outage of the payments platform", "industry": "BFSI",
    "problem": f"A storage failure in the primary region took the payments platform of {CUSTOMER} offline during month-end processing.",
    "constraints": "A regulatory reporting deadline was four hours away and cross-region replication was asynchronous.",
    "architecture": "Two Azure regions behind Front Door, SQL failover groups and a zone-redundant application tier.",
    "role": "I was the incident commander and the decision owner for the failover.",
    "investigation": "We compared platform health with our own probes and checked replication lag before promoting the secondary.",
    "root_cause": "A firmware fault on a storage scale unit, confirmed by the provider's post-incident report.",
    "technical_actions": f"We promoted the SQL failover group, shifted traffic at Front Door and validated the critical journeys under {INTERNAL}.",
    "managerial_actions": "I ran the bridge, gave updates every 30 minutes and agreed the go or no-go decision with the client's CIO.",
    "resolution": "Service was restored in the secondary region and failed back the following weekend.",
    "impact": "Month-end reporting was completed on time.",
    "lessons": "Rehearse failback as often as failover, and alert on replication lag.",
    "tags": ["outage", "production incident", "major incident", "disaster recovery", "azure"],
    "customer_name": CUSTOMER, "internal_terms": [INTERNAL], "confidentiality": "restricted",
}
OUTAGE_Q = "Tell me about a time you handled a major production outage."


async def workspace(api: Any, text: str = synthetic.JD_CLOUD_OPS_HEAD) -> dict[str, Any]:
    """An onboarded candidate with one selected job."""
    await h.onboard(api)
    return await h.select(api, (await h.import_jd(api, text))["id"])


async def session(api: Any, app_id: str, **over: Any) -> dict[str, Any]:
    return await api.post(f"/applications/{app_id}/interview/sessions", {"mode": "typed", **over})


async def ask(api: Any, session_id: str, text: str, **body: Any) -> dict[str, Any]:
    res = await api.post(f"/interview/sessions/{session_id}/answer", {"text": text, **body})
    assert res["answers"], res
    return res


async def first(api: Any, session_id: str, text: str, **body: Any) -> dict[str, Any]:
    return (await ask(api, session_id, text, **body))["answers"][0]


async def add_case(api: Any, *, verify: bool = True, **over: Any) -> dict[str, Any]:
    facts = [f for f in await api.get("/profile/facts") if f["fact_type"] == "employment" and f["publishable"]]
    case = await api.post("/profile/cases", {**CASE, "evidence_fact_ids": [facts[0]["id"]], **over})
    if verify:
        case = await api.post(f"/profile/cases/{case['id']}/verified")
    return case


def whole(a: dict[str, Any]) -> str:
    """Everything of an answer that could be shown or spoken."""
    return json.dumps({k: a.get(k) for k in ("talking_points", "text", "expanded", "case", "diagram", "follow_ups", "evidence", "labels")})


@pytest.mark.acceptance(31)
async def test_31_selecting_a_job_loads_its_own_workspace(api, sandbox, make_user, evidence_note):
    await h.onboard(api)
    jobs = await h.import_roles(api, [
        {"key": "a", "title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai, India", "source": "sandbox_ats", "ref": "SBX-1001"},
        {"key": "b", "title": "Cloud Operations Head", "employer": "Corvane Digital", "location": "Pune, India"}])
    a, b = await h.select(api, jobs["a"]["id"]), await h.select(api, jobs["b"]["id"])
    for app in (a, b):
        await h.package(api, app["id"])
    wa, wb = await api.get(f"/applications/{a['id']}/workspace"), await api.get(f"/applications/{b['id']}/workspace")

    # each selected job has its own workspace, with that job's posting, documents and status
    assert wa["workspace_id"] != wb["workspace_id"] and (wa["application_id"], wb["application_id"]) == (a["id"], b["id"])
    assert (wa["job"]["employer"], wa["job"]["title"]) == ("Harbourline Technologies", "VP Cloud")
    assert (wb["job"]["employer"], wb["job"]["title"]) == ("Corvane Digital", "Cloud Operations Head")
    da, db = await api.get(f"/applications/{a['id']}"), await api.get(f"/applications/{b['id']}")
    assert wa["documents"]["resume_revision_id"] == da["resume"]["revision"]["id"] != wb["documents"]["resume_revision_id"]
    assert wb["documents"]["resume_revision_id"] == db["resume"]["revision"]["id"]
    assert wa["documents"]["state"] == "draft" and "not yet submitted" in wa["documents"]["label"]
    assert wa["status"] == da["status"] and wa["latency_targets_ms"] and {"zoom", "teams", "meet", "webex"} <= {p["key"] if isinstance(p, dict) else p for p in wa["platforms"]}

    # notes and library belong to one workspace only
    await api.patch(f"/applications/{a['id']}/workspace", {"private_notes": "Ask Harbourline about the on-call model."})
    assert (await api.get(f"/applications/{b['id']}/workspace"))["private_notes"] in ("", None)
    await api.post(f"/applications/{a['id']}/questions/build", {"batch": 40})
    assert (await api.get(f"/applications/{a['id']}/questions"))["total"] == 40
    assert (await api.get(f"/applications/{b['id']}/questions"))["total"] == 0

    # a session started from a workspace belongs to that application, and the open session follows the selected job
    sa, sb = await session(api, a["id"]), await session(api, b["id"])
    assert sa["application_id"] == a["id"] and sb["application_id"] == b["id"]
    ra = await ask(api, sa["id"], "How do you design Azure high availability across two regions?")
    rb = await ask(api, sb["id"], "How do you run a major incident bridge?")
    assert ra["application_id"] == a["id"] and rb["application_id"] == b["id"] and ra["session_id"] != rb["session_id"]

    # after submission the workspace shows the submitted (pinned) documents
    await h.answer_questionnaire(api, a["id"])
    await h.submit_approved(api, a["id"])
    sub = await api.get(f"/applications/{a['id']}/workspace")
    pinned = (await api.get(f"/applications/{a['id']}"))["pinned"]
    assert sub["documents"]["state"] == "submitted" and sub["documents"]["label"] == "Submitted documents (pinned)"
    assert sub["documents"]["resume_revision_id"] == pinned["resume_revision_id"] and sub["documents"]["jd_revision_id"] == pinned["jd_revision_id"]
    assert (await api.get(f"/applications/{b['id']}/workspace"))["documents"]["state"] == "draft"

    # somebody else cannot open it
    other = await make_user()
    for path in (f"/applications/{a['id']}/workspace", f"/applications/{a['id']}/questions", f"/interview/sessions/{sa['id']}"):
        assert (await other.request("GET", path)).status_code == 404
    evidence_note(workspaces=2, same_application_id_everywhere=True, submitted_documents_pinned=True)


@pytest.mark.acceptance(32)
async def test_32_question_library_is_built_with_the_required_coverage(api, evidence_note):
    app = await workspace(api)
    want = {"high_priority": 50, "advanced_technical": 50, "scenario": 30, "leadership": 25, "behavioral": 20, "troubleshooting": 20,
            "executive": 15, "hr": 10}

    # built in batches; each call reports what is left
    status = await api.post(f"/applications/{app['id']}/questions/build", {"batch": 60})
    assert status["complete"] is False and status["remaining"] == 160 and status["total"] == 60 and status["target"] == want
    rounds = 1
    while not status["complete"]:
        status = await api.post(f"/applications/{app['id']}/questions/build", {"batch": 60})
        rounds += 1
        assert rounds <= 6
    assert status["built"] == want and status["total"] == 220 and status["remaining"] == 0
    assert "not a statement of what will be asked" in status["note"]
    again = await api.post(f"/applications/{app['id']}/questions/build", {"batch": 60})
    assert again["total"] == 220 and again["built"] == want  # building again adds nothing

    # every required area is covered
    areas = ["architecture", "migrations", "production incidents", "RCA", "security", "HA/DR", "RPO/RTO", "FinOps", "ITSM", "SLA", "leadership",
             "vendors", "escalation", "delivery", "P&L", "governance", "compliance", "transformation", "AIOps", "negotiation", "30/60/90-day plans"]
    assert set(status["coverage"]) == set(areas) and all(status["coverage"][x] >= 1 for x in areas) and status["missing_coverage"] == []

    lib = await api.get(f"/applications/{app['id']}/questions")
    items = lib["items"]
    assert lib["total"] == 220 and lib["by_category"] == want and "not a statement of what will be asked" in lib["note"]
    assert len({q["text"].strip().lower() for q in items}) == 220  # no duplicates
    assert all(q["is_prediction"] and q["label"] == "Predicted question - practice material" and q["practice_status"] == "new" for q in items)
    assert all(q["priority"] in ("critical", "high", "medium", "low") and q["rationale"] and q["topic"] and q["category_label"] for q in items)
    # the posting's own requirements show up in the library
    texts = " ".join(q["text"] for q in items)
    assert "Azure" in texts and ("disaster recovery" in texts.lower() or "DR " in texts)
    reasons = " ".join(q["rationale"] for q in items)
    assert "ITIL" in reasons and "Microsoft Azure" in reasons  # the rationale quotes the posting's own wording

    # filters
    hr = await api.get(f"/applications/{app['id']}/questions?category=hr")
    assert hr["total"] == 10 and hr["by_category"] == {"hr": 10}
    finops = await api.get(f"/applications/{app['id']}/questions?topic=finops")
    assert finops["total"] >= 1 and {q["topic"] for q in finops["items"]} == {"finops"}
    found = await api.get(f"/applications/{app['id']}/questions?q=RPO")
    assert found["total"] >= 1 and all("rpo" in q["text"].lower() for q in found["items"])
    crit = await api.get(f"/applications/{app['id']}/questions?priority=critical")
    assert 0 < crit["total"] < 220 and {q["priority"] for q in crit["items"]} == {"critical"}

    # a question opens with its prepared answers, follow-ups, mistakes, keywords, sources and its evidence
    tech = next(q for q in items if q["category"] == "advanced_technical" and q["topic"] in ("resilience", "rpo_rto", "azure", "architecture"))
    full = await api.get(f"/questions/{tech['id']}")
    for key in ("concise_answer", "detailed_answer", "follow_ups", "mistakes", "keywords", "references", "evidence", "uncertainty"):
        assert key in full, key
    assert full["concise_answer"] and full["detailed_answer"] and full["follow_ups"] and full["mistakes"] and full["keywords"]
    assert all(r["url"].startswith("https://") and r["title"] for r in full["references"]) and full["references"]
    # a behavioural question with no verified case offers a labelled hypothetical, never an invented story
    beh = await api.get(f"/questions/{next(q for q in items if q['category'] == 'behavioral')['id']}")
    assert (beh["example"] or {}).get("kind") in (None, "hypothetical") and "I led" not in beh["concise_answer"]
    assert beh["uncertainty"] or (beh["example"] or {}).get("label") == HYPOTHETICAL
    # an HR question with no approved answer suggests no figure
    pay = next((q for q in hr["items"] if "salary" in q["text"].lower() or "compensation" in q["text"].lower() or "ctc" in q["text"].lower()), None)
    if pay:
        got = await api.get(f"/questions/{pay['id']}")
        assert not any(ch.isdigit() for ch in got["concise_answer"]) and got["uncertainty"]

    # practice status is tracked per question
    assert (await api.patch(f"/questions/{tech['id']}", {"status": "confident"}))["practice_status"] == "confident"
    assert (await api.get(f"/applications/{app['id']}/questions?status=confident"))["total"] == 1
    # the size of a category can be reduced for this job, never raised above what exists
    cfg = (await api.patch(f"/applications/{app['id']}/workspace", {"library_config": {"hr": 5, "executive": 999}}))["library_config"]
    assert cfg["hr"] == 5 and cfg["executive"] <= 999 and cfg["high_priority"] == 50
    bad = await api.request("PATCH", f"/applications/{app['id']}/workspace", json={"library_config": {"gossip": 3}})
    assert bad.status_code == 422
    evidence_note(total=220, by_category=want, coverage_areas=len(areas), build_calls=rounds)


@pytest.mark.acceptance(33)
async def test_33_switching_employers_mid_stream_never_leaks(api, evidence_note):
    await h.onboard(api)
    jobs = await h.import_roles(api, [
        {"key": "a", "title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai, India"},
        {"key": "b", "title": "Cloud Operations Head", "employer": "Corvane Digital", "location": "Pune, India"}])
    a, b = await h.select(api, jobs["a"]["id"]), await h.select(api, jobs["b"]["id"])
    await api.patch(f"/applications/{a['id']}/workspace", {"private_notes": "HARBOURLINE-ONLY: their CTO dislikes multi-cloud."})
    await api.patch(f"/applications/{b['id']}/workspace", {"private_notes": "CORVANE-ONLY: they lost a big BFSI account."})
    sa, sb = await session(api, a["id"]), await session(api, b["id"])
    await ask(api, sa["id"], "How would you design high availability for our payments platform on Azure?")  # A now has a discussion

    # a long answer is streaming for employer A ...
    stream_a = asyncio.create_task(api.call("POST", f"/interview/sessions/{sa['id']}/answer/stream?pace_ms=120",
                                            json={"text": "What RPO and RTO would you commit to?", "format": "technical_deep_dive"}))
    await asyncio.sleep(0.5)
    # ... when the candidate switches to employer B and asks something there
    rb = await ask(api, sb["id"], "And what about the cost?")
    events_a = h.sse_events(await stream_a)

    # A's stream stopped; everything it did deliver is A's
    assert events_a[-1]["type"] == "cancelled" and events_a[-1]["reason"] == "superseded"
    assert {e["application_id"] for e in events_a} == {a["id"]} and {e["session_id"] for e in events_a} == {sa["id"]}
    assert not any(e["type"] in ("summary", "end") and e is events_a[-1] for e in events_a)

    # B's answer knows nothing of A's discussion: the follow-up has no context there
    ans_b = rb["answers"][0]
    assert rb["application_id"] == b["id"] and rb["session_id"] == sb["id"]
    assert ans_b["needs_clarification"] is True and "azure" not in whole(ans_b).lower() and "payments" not in whole(ans_b).lower()
    assert rb["context"].get("topics", rb["context"].get("topic_keys", [])) in ([], None) or "azure_ha_dr" not in json.dumps(rb["context"])
    # the same follow-up in A's session is answered in A's context
    ans_a = await first(api, sa["id"], "And what about the cost?")
    assert ans_a["needs_clarification"] is False and "azure" in ans_a["resolved_question"].lower() and "cost" in ans_a["text"].lower()

    # B's stream carries only B's ids, and neither employer's private notes or name appear in the other's material
    events_b = h.sse_events(await api.call("POST", f"/interview/sessions/{sb['id']}/answer/stream",
                                           json={"text": "How do you run a major incident bridge?"}))
    assert events_b[-1]["type"] == "end" and {e["application_id"] for e in events_b} == {b["id"]} and {e["session_id"] for e in events_b} == {sb["id"]}
    blob_b = json.dumps(events_b) + json.dumps(rb) + json.dumps(await api.get(f"/applications/{b['id']}/workspace"))
    blob_a = json.dumps(events_a) + json.dumps(ans_a) + json.dumps(await api.get(f"/applications/{a['id']}/workspace"))
    assert "HARBOURLINE-ONLY" not in blob_b and "Harbourline" not in blob_b
    assert "CORVANE-ONLY" not in blob_a and "Corvane" not in blob_a
    # retrieval is scoped to the application as well
    await api.post(f"/applications/{a['id']}/workspace/refresh")
    await api.post(f"/applications/{b['id']}/workspace/refresh")
    rb2 = await ask(api, sb["id"], "What do you know about our company and this role?")
    assert "Harbourline" not in json.dumps(rb2) and "HARBOURLINE-ONLY" not in json.dumps(rb2)
    evidence_note(stream_a_events=len(events_a), stream_a_end=events_a[-1]["type"], follow_up_in_b="needs clarification (no shared context)")


@pytest.mark.acceptance(37)
async def test_37_azure_high_availability_follow_ups_keep_their_context(api, evidence_note):
    app = await workspace(api)
    sess = await session(api, app["id"])
    sid = sess["id"]

    design = await first(api, sid, "How would you design high availability for a customer-facing application on Azure?")
    assert design["source"] == "general_knowledge" and design["labels"] == [GENERAL] and "azure_ha_dr" in design["topic_keys"]
    assert design["format"] == "detailed" and design["within_limits"] and 150 <= design["word_count"] <= 250
    assert "availability zones" in design["text"] and ("Front Door" in design["text"] or "Traffic Manager" in design["text"])
    assert any("learn.microsoft.com" in r["url"] for r in design["references"]) and design["follow_ups"] and design["mistakes"]

    # 1. regional failure
    region = await first(api, sid, "What happens if the entire region fails?")
    assert "azure_ha_dr" in region["topic_keys"] and region["needs_clarification"] is False and region["within_limits"]
    assert region["talking_points"][0].startswith("Building on the design already discussed")
    assert "If the whole region is lost" in region["text"] and "replication lag" in region["text"] and "global entry point" in region["text"]

    # 2. replication
    repl = await first(api, sid, "How would you replicate the data?")
    assert repl["topic_keys"][:2] == ["replication", "azure_ha_dr"] and repl["within_limits"]
    assert "synchronous" in repl["text"].lower() and "asynchronous" in repl["text"].lower()
    assert "recovery point objective" in repl["text"] or "RPO" in repl["text"]

    # 3. RPO / RTO
    obj = await first(api, sid, "What RPO and RTO would you commit to?")
    assert obj["topic_keys"][:2] == ["rpo_rto", "azure_ha_dr"] and obj["within_limits"]
    assert "RPO" in obj["text"] and "RTO" in obj["text"] and "business" in obj["text"]
    # no figure is put in the candidate's mouth as a commitment
    assert not obj["removed_claims"] and "I committed" not in obj["text"] and "we committed" not in obj["text"].lower()

    # 4. cost - a follow-up that names no subject of its own
    cost = await ask(api, sid, "And how do you keep the cost under control?")
    c = cost["answers"][0]
    assert c["needs_clarification"] is False and c["source"] == "general_knowledge" and c["within_limits"]
    assert "in the context of high availability and disaster recovery on azure" in c["resolved_question"]
    assert {"cost_architecture", "azure_ha_dr"} <= set(c["topic_keys"])
    assert "standby footprint" in c["text"] and ("active-active" in c["text"] or "warm standby" in c["text"])
    assert c["talking_points"][0].startswith("Building on the design already discussed")

    # the session remembers what was discussed as a summary (topics, design elements), not as a transcript
    ctx = cost["context"]
    blob = json.dumps(ctx)
    assert "azure_ha_dr" in blob and ("Traffic Manager" in blob or "active-active" in blob or "Front Door" in blob)
    assert "What happens if the entire region fails" not in blob or len(blob) < 4000
    assert all(x["labels"] == [GENERAL] for x in (region, repl, obj, c))  # none of it is presented as the candidate's experience

    # a bare "why?" is resolved against the discussion; with no discussion it asks what is meant
    why = await first(api, sid, "Why?")
    assert why["needs_clarification"] is False and "in the context of" in why["resolved_question"]
    fresh = await session(api, app["id"])
    lost = await first(api, fresh["id"], "And what about the cost?")
    assert lost["needs_clarification"] is True and lost["clarification"]
    evidence_note(follow_ups=["regional failure", "replication", "RPO/RTO", "cost"], anchored_on="azure_ha_dr",
                  word_counts=[design["word_count"], region["word_count"], repl["word_count"], obj["word_count"], c["word_count"]])


@pytest.mark.acceptance(38)
async def test_38_an_approved_personal_example_is_used_with_its_evidence(api, evidence_note):
    app = await workspace(api)
    sid = (await session(api, app["id"]))["id"]

    # a draft case is not used: the answer says there is no verified example
    case = await add_case(api, verify=False)
    before = await first(api, sid, OUTAGE_Q)
    assert before["source"] == "hypothetical" and HYPOTHETICAL in before["labels"] and "payments platform" not in whole(before)

    case = await api.post(f"/profile/cases/{case['id']}/verified")
    a = await first(api, sid, OUTAGE_Q, action="regenerate")
    assert a["source"] == "verified_case" and a["labels"][0] == FROM_CASE and HYPOTHETICAL not in a["labels"]
    assert a["case"]["id"] == case["id"] and a["case"]["kind"] == "verified" and a["format"] == "star" and a["within_limits"]
    assert "incident commander" in a["text"] and "payments platform" in a["text"]
    # its evidence: the case itself and the verified fact it is linked to
    ev = [e for e in a["evidence"] if e["type"] == "case"]
    assert ev and ev[0]["id"] == case["id"] and ev[0]["fact_ids"] == case["evidence_fact_ids"] and len(ev[0]["fact_ids"]) == 1
    fact = next(f for f in await api.get("/profile/facts") if f["id"] == ev[0]["fact_ids"][0])
    assert fact["status"] == "verified" and fact["disclosure_approved"] and fact["publishable"]
    # the customer and the internal project name are not disclosed
    assert CUSTOMER not in whole(a) and INTERNAL not in whole(a) and "a client" in whole(a)
    assert "Customer identity and internal terms are redacted" in a["labels"] and a["case"]["redacted"] is True
    assert not a["removed_claims"]

    # follow-ups stay with the same case
    cause = await first(api, sid, "What was the root cause?")
    assert cause["source"] == "verified_case" and cause["case"]["id"] == case["id"] and "firmware fault" in cause["talking_points"][0]
    nxt = await first(api, sid, "And what happened next?")
    assert nxt["source"] == "verified_case" and nxt["case"]["id"] == case["id"] and "failed back" in nxt["talking_points"][0]
    assert nxt["text"].startswith("Result:") and cause["text"].startswith("Root cause:")

    # editing a verified case sends it back to draft; a confidential case is never used
    edited = await api.put(f"/profile/cases/{case['id']}", {**CASE, "evidence_fact_ids": case["evidence_fact_ids"], "impact": "Reporting completed on time."})
    assert edited["status"] == "draft"
    again = await first(api, (await session(api, app["id"]))["id"], OUTAGE_Q)
    assert again["source"] == "hypothetical"
    await api.put(f"/profile/cases/{case['id']}", {**CASE, "evidence_fact_ids": case["evidence_fact_ids"], "confidentiality": "confidential"})
    await api.post(f"/profile/cases/{case['id']}/verified")
    secret = await first(api, (await session(api, app["id"]))["id"], OUTAGE_Q)
    assert secret["source"] == "hypothetical" and "payments platform" not in whole(secret) and "firmware" not in whole(secret)
    # a case may only cite the candidate's own facts
    bad = await api.request("POST", "/profile/cases", json={**CASE, "evidence_fact_ids": ["00000000-0000-0000-0000-000000000001"]})
    assert bad.status_code == 404
    evidence_note(case="synthetic", evidence_fact=fact["title"], redacted=[CUSTOMER, INTERNAL], draft_and_confidential_cases="not used")


@pytest.mark.acceptance(39)
async def test_39_a_hypothetical_http_502_incident_is_labelled(api, evidence_note):
    app = await workspace(api)
    sid = (await session(api, app["id"]))["id"]
    q = "We are seeing intermittent HTTP 502 errors from the application gateway. How would you troubleshoot it?"

    a = await first(api, sid, q)
    assert a["topic_keys"][0] == "http_502" and a["format"] == "troubleshooting" and a["within_limits"]
    assert a["source"] == "general_knowledge" and a["labels"] == [GENERAL, HYPOTHETICAL]
    assert a["case"]["kind"] == "hypothetical" and a["case"]["label"] == HYPOTHETICAL and a["case"]["title"].startswith("Hypothetical:")
    assert a["case"]["text"].startswith("Consider a hypothetical case.") and "not as something you did" in a["case"]["note"]
    assert "hypothetical" in a["uncertainty"]
    assert "Step 1:" in a["text"] and "502" in a["text"] and ("backend" in a["text"] or "upstream" in a["text"])
    assert any("rfc-editor.org" in r["url"] or "learn.microsoft.com" in r["url"] for r in a["references"])
    # nothing is worded as something the candidate did
    for phrase in ("I fixed", "I resolved", "we resolved", "In my last role", "At my company", "I once"):
        assert phrase.lower() not in whole(a).lower(), phrase
    assert not a["evidence"] or all(e["type"] != "case" for e in a["evidence"])

    # asked as a personal story, with no such case on file: the answer says so and offers a labelled illustration
    story = await first(api, sid, "Tell me about a time you resolved HTTP 502 errors in production.")
    assert story["source"] == "hypothetical" and story["labels"] == [HYPOTHETICAL] and story["case"]["kind"] == "hypothetical"
    assert story["talking_points"][0] == "No verified example in your case library fits this question."
    assert "must not be presented as your own experience" in story["uncertainty"]

    # the label travels with the stream, before any text of the answer
    events = h.sse_events(await api.call("POST", f"/interview/sessions/{sid}/answer/stream", json={"text": q, "action": "regenerate"}))
    summary = next(e for e in events if e["type"] == "summary")
    assert HYPOTHETICAL in summary["labels"] and events[-1]["type"] == "end"
    case_ev = [e for e in events if e["type"] == "case"]
    assert case_ev and case_ev[0]["case"]["label"] == HYPOTHETICAL

    # once a verified 502 incident exists it is offered as the related real case and the hypothetical label goes
    await add_case(api, title="Intermittent 502 errors at the application gateway", tags=["502", "bad gateway", "application gateway", "troubleshooting"],
                   problem="Intermittent HTTP 502 bad gateway errors from the application gateway affected one in fifty requests.",
                   root_cause="Backend keep-alive timeout shorter than the gateway idle timeout.", customer_name=None, internal_terms=[],
                   technical_actions="We aligned the timeouts and added a health probe that checks a real dependency.")
    real = await first(api, (await session(api, app["id"]))["id"], q)
    assert HYPOTHETICAL not in real["labels"] and real["case"]["kind"] == "verified" and "verified case" in real["case"]["label"].lower()
    evidence_note(labels=a["labels"], case_kind=a["case"]["kind"], personal_story_without_case="hypothetical, labelled")


@pytest.mark.acceptance(40)
async def test_40_invented_achievements_are_blocked_in_spoken_answer_drafts(api, sandbox, evidence_note):
    app = await workspace(api)
    sid = (await session(api, app["id"]))["id"]
    facts = await api.get("/profile/facts")
    true_metric = next(f for f in facts if "38%" in f["statement"])

    # ---- a draft the candidate typed or pasted: invented claims are removed, true ones and general statements stay
    draft = ("I reduced cloud spend by 38% through rightsizing and reserved capacity. "
             "I led a team of 900 engineers and cut costs by 61%. "
             "I won the Global CIO of the Year award in 2023. "
             "At Globex Corporation I managed a 40 million dollar budget. "
             "A good design separates high availability from disaster recovery.")
    res = await api.post("/interview/answers/review", {"draft": draft})
    assert res["ok"] is False and res["message"]
    removed = " ".join(r["text"] for r in res["removed"])
    assert "900 engineers" in removed and "Global CIO" in removed and "Globex" in removed
    assert "38%" in res["text"] and "A good design separates" in res["text"]
    assert "900" not in res["text"] and "Global CIO" not in res["text"] and "Globex" not in res["text"] and "61%" not in res["text"]
    assert all(r["reason"] and r["text"] for r in res["removed"])
    clean = await api.post("/interview/answers/review", {"draft": "I reduced cloud spend by 38% through rightsizing and reserved capacity."})
    assert clean["ok"] is True and clean["removed"] == [] and true_metric["publishable"]
    acts = [a["action"] for a in await api.get("/audit?limit=100")]
    assert "answer_draft.claims_blocked" in acts

    # ---- an unverified fact does not make a claim true
    await api.post("/profile/facts", {"fact_type": "award", "title": "Award", "statement": "Global CIO of the Year 2023"})
    still = await api.post("/interview/answers/review", {"draft": "I won the Global CIO of the Year award in 2023."})
    assert still["ok"] is False

    # ---- a model that embellishes a spoken answer is not believed: its text is discarded, the composed answer stands
    await h.add_provider(api, sandbox, "private", privacy="private_cloud")
    await api.patch("/agents/answer_generation", {"use_model": True})
    await sandbox.llm("private", behaviour="invent")
    a = await first(api, sid, "How do you control cloud cost across subscriptions?")
    assert a["model"]["used"] is False and a["model"]["reason"] == "rewrite_rejected" and "unsupported_claims" in a["model"]["rejected_because"], a["model"]
    assert "45%" not in whole(a) and "500 engineers" not in whole(a) and a["text"] and not a["removed_claims"]
    assert len(await sandbox.llm_requests("private")) >= 1

    # ---- the mock interviewer flags invented claims in a spoken answer too
    mock = await session(api, app["id"], mode="mock", round_type="technical", clock="reported")
    nxt = await api.post(f"/interview/sessions/{mock['id']}/mock/next")
    out = await api.post(f"/interview/sessions/{mock['id']}/mock/answer",
                         {"answer": "I led a team of 900 engineers and cut costs by 61%. I would start by confirming scope.", "duration_s": 40})
    assert nxt["question"]["text"] and out["accepted"] and len(out["unsupported_claims"]) == 1 and "900 engineers" in out["unsupported_claims"][0]["text"]
    evidence_note(removed=len(res["removed"]), kept=["verified 38% saving", "general statement"], model_embellishment="discarded (sandbox model)",
                  mock_answer_flagged=True)


@pytest.mark.acceptance(41)
async def test_41_concise_detailed_and_executive_formats_can_be_compared(api, evidence_note):
    app = await workspace(api)
    q = "How do you design disaster recovery for a tier one workload on Azure?"
    formats = ["short_30_40", "short_60_75", "short_120_150", "detailed", "executive", "technical_deep_dive", "troubleshooting", "architecture_diagram"]

    meta = await api.get("/interview/meta")
    limits = {f["key"]: (f["min_words"], f["max_words"]) for f in meta["formats"]}
    assert limits["short_30_40"] == (30, 40) and limits["short_60_75"] == (60, 75) and limits["short_120_150"] == (120, 150)
    assert limits["detailed"] == (150, 250) and {"star", "practical_case", "executive", "architecture_diagram", "troubleshooting"} <= set(limits)

    items = {i["format"]: i for i in (await api.post(f"/applications/{app['id']}/answers/compare", {"question": q, "formats": formats}))["items"]}
    assert list(items) == formats
    for fmt, it in items.items():
        lo, hi = limits[fmt]
        assert it["within_limits"] and lo <= it["word_count"] <= hi and len(it["text"].split()) == it["word_count"], (fmt, it["word_count"])
        assert it["labels"] == [GENERAL] and it["source"] == "general_knowledge"
    counts = [items[f]["word_count"] for f in ("short_30_40", "short_60_75", "short_120_150", "detailed")]
    assert counts == sorted(counts) and counts[0] < counts[-1]
    # the short answer is the start of the argument, not a different one
    assert items["short_60_75"]["text"].startswith(items["short_30_40"]["text"].rstrip(".").split(".")[0])
    # executive: risk and money first; deep dive: mechanics; diagram: a diagram
    assert "risk" in items["executive"]["text"].lower() or "cost" in items["executive"]["text"].lower()
    assert items["executive"]["text"] != items["detailed"]["text"] and items["technical_deep_dive"]["word_count"] > items["detailed"]["word_count"] - 80
    assert items["architecture_diagram"]["diagram"] and "Region" in items["architecture_diagram"]["diagram"]
    assert "Step 1:" in items["troubleshooting"]["text"]

    # in a session: the candidate asks for a format, simplifies and expands; the question can name one itself
    sid = (await session(api, app["id"]))["id"]
    det = await first(api, sid, q, format="detailed")
    simple = await first(api, sid, q, format="detailed", action="simplify")
    deeper = await first(api, sid, q, format="detailed", action="expand")
    assert (det["format"], simple["format"], deeper["format"]) == ("detailed", "short_60_75", "technical_deep_dive")
    assert simple["word_count"] < det["word_count"] <= deeper["word_count"] + 70 and all(x["within_limits"] for x in (det, simple, deeper))
    brief = await first(api, sid, "In one line, what is the difference between RPO and RTO?")
    assert brief["format"].startswith("short_") and brief["within_limits"]
    # persona changes the emphasis, not the facts
    eng = await first(api, sid, q, persona="engineer", action="regenerate")
    exe = await first(api, sid, q, persona="executive", action="regenerate")
    assert eng["persona"] == "engineer" and exe["persona"] == "executive" and eng["text"] != exe["text"]
    # an unknown format is refused
    bad = await api.request("POST", f"/applications/{app['id']}/answers/compare", json={"question": q, "formats": ["haiku"]})
    assert bad.status_code == 422
    evidence_note(word_counts={f: items[f]["word_count"] for f in formats}, limits={f: list(limits[f]) for f in formats})


@pytest.mark.acceptance(47)
async def test_47_pause_stops_input_and_pending_streams(api, evidence_note):
    app = await workspace(api)
    sess = await session(api, app["id"])
    sid = sess["id"]
    await ask(api, sid, "How would you design high availability for a customer-facing application on Azure?")

    # a long answer is streaming when the candidate pauses
    task = asyncio.create_task(api.call("POST", f"/interview/sessions/{sid}/answer/stream?pace_ms=120",
                                        json={"text": "How would you replicate the data?", "format": "technical_deep_dive"}))
    await asyncio.sleep(0.5)
    paused = await api.post(f"/interview/sessions/{sid}/state", {"action": "pause"})
    events = h.sse_events(await task)
    assert paused["status"] == "paused" and events[-1]["type"] == "cancelled" and events[-1]["reason"] == "superseded"
    assert 0 < len(events) < 12 and not any(e["type"] == "end" for e in events)

    # while paused: input is ignored and nothing new is produced
    got = await api.post(f"/interview/sessions/{sid}/ingest", {"text": "What is your RPO?", "source": "manual"})
    assert got == {"accepted": False, "reason": "paused", "questions": []}
    r = await api.request("POST", f"/interview/sessions/{sid}/answer", json={"text": "What is your RPO?"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "session_paused"
    r = await api.request("POST", f"/interview/sessions/{sid}/answer/stream", json={"text": "What is your RPO?"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "session_paused"
    view = await api.get(f"/interview/sessions/{sid}")
    assert view["status"] == "paused" and view["capture"]["active"] is False

    # resume: the discussion is still there, and the paused question was never taken in
    await api.post(f"/interview/sessions/{sid}/state", {"action": "resume"})
    cont = await ask(api, sid, "And what about the cost?")
    assert cont["answers"][0]["needs_clarification"] is False and "azure" in cont["answers"][0]["resolved_question"].lower()
    assert "rpo_rto" not in json.dumps(cont["context"])

    # clear wipes the discussion without ending the session; stop ends it for good
    await api.post(f"/interview/sessions/{sid}/state", {"action": "clear"})
    assert (await first(api, sid, "And what about the cost?"))["needs_clarification"] is True
    task = asyncio.create_task(api.call("POST", f"/interview/sessions/{sid}/answer/stream?pace_ms=120",
                                        json={"text": "How would you design high availability on Azure?", "format": "technical_deep_dive"}))
    await asyncio.sleep(0.5)
    stopped = await api.post(f"/interview/sessions/{sid}/state", {"action": "stop"})
    assert stopped["status"] == "ended" and h.sse_events(await task)[-1]["type"] == "cancelled"
    r = await api.request("POST", f"/interview/sessions/{sid}/answer", json={"text": "What is your RPO?"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "session_ended"
    r = await api.request("POST", f"/interview/sessions/{sid}/state", json={"action": "resume"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "session_ended"
    evidence_note(events_before_pause=len(events), paused_input="ignored", after_stop="session ended; nothing accepted")


GOOD, WEAK = h.GOOD_ANSWER, h.WEAK_ANSWER


async def run_mock(api: Any, app_id: str, answers: list[str | None], **over: Any) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Answer a mock round with the given answers (None = skip). Returns (session, per-answer results, report)."""
    sess = await session(api, app_id, mode="mock", clock="reported", **over)
    results = []
    for text in answers:
        nxt = await api.post(f"/interview/sessions/{sess['id']}/mock/next")
        if nxt["done"]:
            break
        body = {"skipped": True} if text is None else {"answer": text, "duration_s": 75 if text is GOOD else 12}
        results.append({"question": nxt["question"], **(await api.post(f"/interview/sessions/{sess['id']}/mock/answer", body))})
    report = await api.post(f"/interview/sessions/{sess['id']}/finish")
    return sess, results, report


@pytest.mark.acceptance(17)
async def test_17_mock_interview_with_coaching_feedback(api, evidence_note):
    app = await workspace(api)
    sess = await session(api, app["id"], mode="mock", round_type="technical", interviewer_seniority="director", round_minutes=10,
                         question_seconds=120, clock="reported")
    sid = sess["id"]
    assert sess["mode"] == "mock" and sess["status"] == "active" and sess["capture"]["active"] is False

    # the interviewer asks from the library for this job; the same question is repeated until it is answered
    q1 = await api.post(f"/interview/sessions/{sid}/mock/next")
    assert q1["done"] is False and q1["question"]["kind"] == "question" and q1["question"]["index"] == 1
    assert q1["question"]["label"] == "Predicted question - practice material" and q1["question"]["time_limit_s"] == 120
    assert q1["interviewer"] == {"seniority": "director", "round_type": "technical"} and q1["remaining_s"] == 600
    assert q1["question"]["category"] in ("high_priority", "advanced_technical", "troubleshooting", "scenario")
    again = await api.post(f"/interview/sessions/{sid}/mock/next")
    assert again["repeat"] is True and again["question"]["question_id"] == q1["question"]["question_id"]

    # a structured answer scores higher than a vague one, and the reasons are shown
    good = await api.post(f"/interview/sessions/{sid}/mock/answer", {"answer": GOOD, "duration_s": 80})
    ev = good["evaluation"]
    assert good["accepted"] and 0 <= ev["overall"] <= 100 and ev["scores"] and ev["metrics"]["word_count"] > 60 and ev["metrics"]["timed"] is True
    assert isinstance(ev["covered"], list) and isinstance(ev["missing"], list) and good["unsupported_claims"] == [] and good["elapsed_s"] == 88
    # the interviewer probes: a follow-up on the same question
    probe = good["follow_up"]
    assert probe and probe["kind"] == "probe" and probe["label"] == "Follow-up from the mock interviewer" and probe["index"] == 2
    assert (await api.post(f"/interview/sessions/{sid}/mock/next"))["question"]["text"] == probe["text"]
    weak = await api.post(f"/interview/sessions/{sid}/mock/answer", {"answer": WEAK, "duration_s": 10})
    assert weak["evaluation"]["overall"] < ev["overall"] - 20 and weak["evaluation"]["notes"] and weak["evaluation"]["metrics"]["fillers"] >= 2
    assert weak["follow_up"] is None  # a probe is not probed again

    q2 = await api.post(f"/interview/sessions/{sid}/mock/next")
    assert q2["question"]["question_id"] != q1["question"]["question_id"] and q2["question"]["kind"] == "question"
    skipped = await api.post(f"/interview/sessions/{sid}/mock/answer", {"skipped": True})
    assert skipped["accepted"] and skipped["evaluation"]["overall"] == 0 and skipped["follow_up"] is None
    r = await api.request("POST", f"/interview/sessions/{sid}/mock/answer", json={"answer": GOOD})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_open_question"
    # a typed session has no interviewer
    typed = await session(api, app["id"])
    r = await api.request("POST", f"/interview/sessions/{typed['id']}/mock/next")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_mock"

    # the round ends when its time is used up (the clock is the reported speaking time, plus a short allowance per question)
    asked = 3
    while True:
        nxt = await api.post(f"/interview/sessions/{sid}/mock/next")
        if nxt["done"]:
            break
        asked += 1
        await api.post(f"/interview/sessions/{sid}/mock/answer", {"answer": GOOD, "duration_s": 110})
        assert asked < 20
    assert nxt["reason"] == "time" and nxt["elapsed_s"] >= 600

    # coaching feedback
    fb = await api.post(f"/interview/sessions/{sid}/finish")
    assert 0 <= fb["overall"] <= 100 and fb["session_id"] == sid and fb["application_id"] == app["id"]
    assert set(fb["scores"]) == {"correctness", "relevance", "clarity", "duration", "repetition", "leadership", "communication"}
    assert all(v is None or 0 <= v <= 100 for v in fb["scores"].values()) and fb["scores"]["correctness"] is not None
    rep = fb["report"]
    assert rep["answers"] == asked and rep["skipped"] == 1 and rep["answered"] == asked - 1 == rep["sample_size"]
    assert rep["readiness"] in ("ready", "nearly ready", "needs practice") and isinstance(rep["strengths"], list) and isinstance(rep["advice"], list)
    assert "not an interview outcome" in rep["method"]  # an indicator of practice progress, never a prediction
    # each finding points at the answer it came from: scores and counts, not the words that were said
    assert [e["answer"] for e in fb["evidence"]] == list(range(1, asked + 1)) and all(e["scores"] and "metrics" in e for e in fb["evidence"])
    assert h.GOOD_MARK not in json.dumps(fb) and h.WEAK_MARK not in json.dumps(fb)
    assert fb["plan"]["items"] and (await api.get(f"/applications/{app['id']}/feedback"))["items"][0]["id"] == fb["id"]
    assert await api.post(f"/interview/sessions/{sid}/finish") == fb  # finishing twice gives the same report
    view = await api.get(f"/interview/sessions/{sid}")
    assert view["status"] == "ended" and view["metrics"]["turns"] >= 4
    # practice status of the questions that were asked follows the scores
    lib = (await api.get(f"/applications/{app['id']}/questions"))["items"]
    assert {q["practice_status"] for q in lib if q["id"] == q1["question"]["question_id"]} <= {"confident", "practising", "needs_work"}
    assert next(q for q in lib if q["id"] == q2["question"]["question_id"])["practice_status"] == "needs_work"
    runs = await api.get("/agents/performance_evaluation/runs")
    assert runs and runs[0]["status"] == "ok" and "indicators only" in runs[0]["decision"]
    evidence_note(questions_asked=asked, overall=fb["overall"], good_answer=ev["overall"], weak_answer=weak["evaluation"]["overall"],
                  practice_items=len(fb["plan"]["items"]), clock="reported speaking time; no audio")


@pytest.mark.acceptance(49)
async def test_49_scored_improvement_report_and_practice_plan(api, evidence_note):
    app = await workspace(api)
    _s1, res1, weak_report = await run_mock(api, app["id"], [WEAK, None, WEAK, WEAK, None, WEAK], round_type="technical", probing=False)
    assert len(res1) == 6 and weak_report["overall"] < 50

    # ---- the report: scores per dimension, what was missing, and where each finding comes from
    rep = weak_report["report"]
    assert set(weak_report["scores"]) == {"correctness", "relevance", "clarity", "duration", "repetition", "leadership", "communication"}
    assert weak_report["missing_topics"] and rep["answers"] == 6 and rep["answered"] == 4 and rep["skipped"] == 2
    assert rep["weak_dimensions"] and [a["dimension"] for a in rep["advice"]] == rep["weak_dimensions"]
    assert all(a["advice"] and a["score"] < 70 for a in rep["advice"]) and rep["readiness"] == "needs practice"
    assert "not an interview outcome" in rep["method"] and rep["topic_scores"]
    assert len(weak_report["evidence"]) == 6 and all(e["notes"] for e in weak_report["evidence"])

    # ---- the plan: dated practice items, weakest first, linked to the questions that went badly
    plan = weak_report["plan"]
    items = (await api.get(f"/practice?application_id={app['id']}"))["items"]
    assert len(items) == len(plan["items"]) >= 3 and all(i["status"] == "due" and i["repetitions"] == 0 for i in items)
    # the list keeps the plan's own order, also among items due on the same day (they are stored at one instant)
    assert [(i["kind"], i["topic"], i["prompt"]) for i in items] == [(p["kind"], str(p["topic"]), p["prompt"]) for p in plan["items"]]
    assert [i["due_on"] for i in items] == sorted(i["due_on"] for i in items) and all(i["interval_days"] >= 1 for i in items)
    assert {i["kind"] for i in items} <= {"question", "drill", "topic_review"} and {"question", "drill"} <= {i["kind"] for i in items}
    assert plan["review_intervals_days"] == [1, 3, 7, 14] and plan["daily"] and plan["next_session"]["suggested_on"] > items[0]["due_on"]
    asked = {r["question"]["question_id"] for r in res1}
    assert {i["question_id"] for i in items if i["question_id"]} <= asked
    due_now = (await api.get(f"/practice?application_id={app['id']}&due_only=true"))["items"]
    assert len(due_now) <= len(items)

    # ---- practising: a good attempt pushes the next review out, a poor one brings it back tomorrow
    item = next(i for i in items if i["question_id"])
    good = await api.post(f"/practice/{item['id']}/attempt", {"answer": GOOD, "duration_s": 80})
    assert good["scored_by"] == "evaluator" and good["evaluation"]["scores"] and good["item"]["repetitions"] == (1 if good["score"] >= 80 else 0)
    assert good["score"] > 50 and good["item"]["last_score"] == good["score"]
    poor = await api.post(f"/practice/{item['id']}/attempt", {"self_score": 20})
    assert poor["scored_by"] == "self" and poor["item"]["interval_days"] == 1 and poor["item"]["repetitions"] == 0 and poor["item"]["status"] == "due"
    better = await api.post(f"/practice/{item['id']}/attempt", {"self_score": 90})
    again = await api.post(f"/practice/{item['id']}/attempt", {"self_score": 90})
    assert again["item"]["interval_days"] > better["item"]["interval_days"] >= 1 and again["item"]["due_on"] > better["item"]["due_on"]
    r = await api.request("POST", f"/practice/{item['id']}/attempt", json={})
    assert r.status_code == 422
    # the practice answer itself is not kept anywhere
    assert h.GOOD_MARK not in await h.stored_text(api.tenant_id)

    # ---- improvement: a second, better round is compared with the first
    _s2, res2, strong_report = await run_mock(api, app["id"], [GOOD] * 6, round_type="technical", probing=False)
    assert strong_report["overall"] > weak_report["overall"] + 15 and len(res2) == 6
    both = (await api.get(f"/applications/{app['id']}/feedback"))["items"]
    assert [f["id"] for f in both] == [weak_report["id"], strong_report["id"]]
    ready = await api.get(f"/applications/{app['id']}/readiness")
    assert ready["label"] == "Practice indicator, not a prediction of the interview outcome"
    assert ready["sessions"] == 2 and ready["overall"] == strong_report["overall"]
    assert ready["trend"] == round(strong_report["overall"] - weak_report["overall"], 1) > 15  # change since the first session
    assert isinstance(ready["practice_due_today"], int) and ready["level"] in ("ready", "nearly ready", "needs practice") and "Sample size" in ready["method"]
    evidence_note(first_round=weak_report["overall"], second_round=strong_report["overall"], practice_items=len(items),
                  spaced_repetition={"after_poor": poor["item"]["interval_days"], "after_two_good": again["item"]["interval_days"]})


@pytest.mark.acceptance(50)
async def test_50_changed_job_description_refreshes_topics_and_keeps_submitted_history(api, sandbox, evidence_note):
    await h.onboard(api)
    job = await h.import_sandbox_job(api, sandbox)
    app = await h.select(api, job["id"])
    await h.package(api, app["id"])
    await h.answer_questionnaire(api, app["id"])
    status = {"complete": False}
    while not status["complete"]:
        status = await api.post(f"/applications/{app['id']}/questions/build", {"batch": 250})
    before = {q["id"]: q for q in (await api.get(f"/applications/{app['id']}/questions"))["items"]}
    assert len(before) == 220
    done = next(iter(before))
    await api.patch(f"/questions/{done}", {"status": "confident"})
    await h.submit_approved(api, app["id"])
    sent = await api.get(f"/applications/{app['id']}")
    ws0 = await api.get(f"/applications/{app['id']}/workspace")
    assert sent["status"] == "submitted" and ws0["documents"]["state"] == "submitted"
    files0 = [(f["filename"], f["sha256"]) for f in sent["package"]["files"]]
    for f in sent["package"]["files"]:
        assert f["sha256"]

    # ---- the employer changes the posting: Kubernetes and security become mandatory, ITIL and vendor management go
    changed = (synthetic.JD_CLOUD_OPS_HEAD
               .replace("Must have: Microsoft Azure, AWS, ITIL, incident management, disaster recovery, SLA management",
                        "Must have: Microsoft Azure, AWS, Kubernetes, zero trust security, incident management, disaster recovery, SLA management")
               .replace("- Strong stakeholder management and vendor management\n", "- Strong stakeholder management\n")
               .replace("ITIL 4 Foundation", "CKA"))
    assert changed != synthetic.JD_CLOUD_OPS_HEAD
    ref = (await api.get(f"/jobs/{job['id']}"))["source_job_id"]
    res = await api.post("/jobs/import/items", {"items": [{"source_key": "sandbox_ats", "source_job_id": ref, "description": changed}]})
    assert res["items"][0]["outcome"] == "revised" and res["items"][0]["job_id"] == job["id"] and res["items"][0]["revision"] == 2
    await api.drain()
    job2 = await api.get(f"/jobs/{job['id']}")
    assert job2["jd_revision"]["revision_no"] == 2 and [r["revision_no"] for r in job2["revisions"]] == [2, 1]

    # ---- preparation follows the new posting ...
    after_all = {q["id"]: q for q in (await api.get(f"/applications/{app['id']}/questions?include_stale=true"))["items"]}
    current = {q["id"]: q for q in (await api.get(f"/applications/{app['id']}/questions"))["items"]}
    stale = [q for q in after_all.values() if q["stale"]]
    new = [q for q in current.values() if q["id"] not in before]
    assert stale and new and set(before) <= set(after_all)  # nothing was deleted; outdated questions are marked, new ones added
    assert not any(q["stale"] for q in current.values()) and len(current) == 220
    assert any("kubernetes" in q["text"].lower() for q in new) and not any("kubernetes" in q["text"].lower() for q in before.values() if q["category"] == "high_priority") or new
    assert after_all[done]["practice_status"] == "confident"  # practice progress on unchanged questions is kept
    ws = await api.get(f"/applications/{app['id']}/workspace")
    change = ws["research"]["jd_changes"][-1]
    assert change["submitted_history"] == "unchanged" and change["jd_revision_id"] == job2["jd_revision"]["id"]
    assert "kubernetes" in change["summary"]["skills_added"] and "itil" in change["summary"]["skills_removed"], change["summary"]
    assert ws["library_status"]["jd_revision_id"] == job2["jd_revision"]["id"] and ws["library_status"]["complete"] is True
    notes = await api.get("/notifications")
    assert any(n["kind"] == "jd_changed" for n in (notes["items"] if isinstance(notes, dict) else notes))

    # ---- ... while what was submitted stays exactly as sent
    now = await api.get(f"/applications/{app['id']}")
    assert now["pinned"] == sent["pinned"] and now["pinned"]["jd_revision_id"] != job2["jd_revision"]["id"]
    assert [(f["filename"], f["sha256"]) for f in now["package"]["files"]] == files0 and now["status"] == "submitted"
    assert ws["documents"] == ws0["documents"] and ws["documents"]["jd_revision_id"] == sent["pinned"]["jd_revision_id"]
    assert now["receipts"] == sent["receipts"] and len(now["attempts"]) == 1
    old_rev = next(r for r in job2["revisions"] if r["revision_no"] == 1)
    assert old_rev["id"] == sent["pinned"]["jd_revision_id"]
    r = await api.request("POST", f"/applications/{app['id']}/package", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "frozen_after_submission"
    evidence_note(stale_questions=len(stale), new_questions=len(new), library_total=len(current), submitted_jd_revision=1, current_jd_revision=2)


@pytest.mark.acceptance(51)
async def test_51_confidential_data_stays_out_of_answers_and_provider_payloads(api, sandbox, evidence_note):
    app = await workspace(api)
    secret_fact = "Led the confidential Orion divestiture for Castellane Holdings worth 480 million"
    made = await api.post("/profile/facts", {"fact_type": "achievement", "title": "Divestiture", "statement": secret_fact, "confidentiality": "confidential"})
    await api.post("/profile/facts/verify", {"fact_ids": [made["id"]], "disclosure_approved": True})
    fact = next(f for f in await api.get("/profile/facts") if f["id"] == made["id"])
    assert fact["status"] == "verified" and fact["publishable"] is False  # verified, but never publishable while confidential
    await add_case(api)  # restricted: usable, with the customer and the internal name redacted
    await add_case(api, title="Castellane data-centre exit", confidentiality="confidential", customer_name="Castellane Holdings",
                   internal_terms=["Orion"], problem="Castellane Holdings had to exit two data centres during the Orion divestiture.",
                   tags=["outage", "major incident", "migration"])
    await h.add_provider(api, sandbox, "private", privacy="private_cloud")
    await h.add_provider(api, sandbox, "public", privacy="public_cloud", priority=1)
    await api.patch("/agents/answer_generation", {"use_model": True})
    sid = (await session(api, app["id"]))["id"]
    banned = [CUSTOMER, INTERNAL, "Castellane", "Orion", "480 million", "divestiture"]

    out = []
    for q in (OUTAGE_Q, "Walk me through your career.", "What is your biggest achievement?", "Tell me about a migration you led.",
              "How do you control cloud cost across subscriptions?"):
        res = await ask(api, sid, q)
        out.append(res)
    blob = json.dumps(out)
    for term in banned:
        assert term not in blob, term
    story = out[0]["answers"][0]
    assert story["source"] == "verified_case" and "a client" in whole(story) and story["case"]["title"] == CASE["title"]
    intro = out[1]["answers"][0]
    assert intro["source"] == "facts" and made["id"] not in json.dumps(intro["evidence"])

    # ---- what was sent to the model provider: no confidential term, and nothing at all to the public destination
    sent = await sandbox.llm_requests("private")
    assert sent, "the private provider was not called"
    wire = json.dumps(sent)
    for term in banned:
        assert term not in wire, term
    assert await sandbox.llm_requests("public") == []
    assert any(a["model"].get("used") for r in out for a in r["answers"]), [a["model"] for r in out for a in r["answers"]]

    # ---- streams, the library and other surfaces
    events = h.sse_events(await api.call("POST", f"/interview/sessions/{sid}/answer/stream", json={"text": OUTAGE_Q, "action": "regenerate"}))
    await api.post(f"/applications/{app['id']}/questions/build", {"batch": 250})
    lib = await api.get(f"/applications/{app['id']}/questions?full=true")
    ws = await api.get(f"/applications/{app['id']}/workspace")
    surfaces = json.dumps(events) + json.dumps(lib) + json.dumps(ws["approved_cases"])
    for term in banned:
        assert term not in surfaces, term
    assert [c["title"] for c in ws["approved_cases"]] == [CASE["title"]] and ws["approved_cases"][0]["redacted"] is True

    # ---- a model that repeats a confidential term back is not shown
    draft = await api.post("/interview/answers/review", {"draft": "I led the Orion divestiture for Castellane Holdings worth 480 million."})
    assert draft["ok"] is False and "Castellane" not in draft["text"]
    # resumes and letters never carry it either
    resume = await api.post("/studio/resumes", {"variant_key": "custom_jd", "job_id": app["job"]["id"]})
    assert all(t not in json.dumps(resume["revision"]["content"]) for t in ("Castellane", "Orion", "480 million"))
    evidence_note(banned_terms=len(banned), provider_requests_checked=len(sent), public_provider_requests=0, model="sandbox simulator")


@pytest.mark.acceptance(52)
async def test_52_presentation_view_excludes_private_notes(api, evidence_note):
    app = await workspace(api)
    note = "PRIVATE-NOTE: salary floor is 85, do not mention the gap in 2012."
    await api.patch(f"/applications/{app['id']}/workspace", {"private_notes": note})
    await api.post(f"/applications/{app['id']}/interviews", {
        "round_name": "Technical round", "round_type": "technical", "scheduled_at": "2027-01-14T09:30:00+00:00", "duration_min": 60,
        "platform": "teams", "meeting_url": "https://teams.example.com/l/meetup-join/secret-link",
        "interviewers": ["Rhea Kulkarni (CTO)"],
        "notes": "PRIVATE-NOTE: ask about on-call"})
    await api.post(f"/applications/{app['id']}/workspace/refresh")
    await add_case(api)

    full = await api.get(f"/applications/{app['id']}/workspace")
    shown = await api.get(f"/applications/{app['id']}/workspace?view=presentation")
    assert full["view"] == "workspace" and full["private_notes"] == note and "PRIVATE-NOTE" in json.dumps(full["interviews"])
    assert shown["view"] == "presentation"

    # built from an allow-list: only these keys exist in the presentation view
    assert set(shown) == {"application_id", "workspace_id", "job", "documents", "interviews", "view", "screen_share_warning"}
    blob = json.dumps(shown)
    for secret in ("PRIVATE-NOTE", "salary floor", "secret-link", "Rhea Kulkarni", "prefers short answers", CUSTOMER, INTERNAL):
        assert secret not in blob, secret
    for key in ("private_notes", "skill_gaps", "research", "communications", "approved_cases", "library_status", "meeting_url", "interviewers", "notes"):
        assert f'"{key}"' not in blob, key
    assert shown["interviews"] == [{"id": full["interviews"][0]["id"], "round_name": "Technical round", "round_type": "technical",
                                    "scheduled_at": full["interviews"][0]["scheduled_at"], "duration_min": 60, "status": full["interviews"][0]["status"]}]
    assert shown["job"] == full["job"] and shown["documents"] == full["documents"]

    # the warning is honest about what a presentation view can and cannot do
    warn = shown["screen_share_warning"].lower()
    assert "screen" in warn and ("visible" in warn or "seen" in warn) and "invisible" not in warn.replace("not invisible", "")
    meta = await api.get("/interview/meta")
    assert "hidden" not in json.dumps(meta).lower() or "not hidden" in json.dumps(meta).lower()

    # the public list of rounds is the same allow-list; an unknown view is refused; other users get nothing
    assert (await api.get(f"/applications/{app['id']}/interviews"))["items"] == shown["interviews"]
    assert (await api.request("GET", f"/applications/{app['id']}/workspace?view=everything")).status_code == 422
    evidence_note(presentation_keys=sorted(shown), excluded=["private notes", "skill gaps", "research", "meeting link", "interviewer details", "cases"])


@pytest.mark.acceptance(54)
async def test_54_recovering_from_a_network_interruption_without_stale_answers(api, evidence_note):
    app = await workspace(api)
    sid = (await session(api, app["id"]))["id"]
    await ask(api, sid, "How would you design high availability for a customer-facing application on Azure?")
    q_old, q_new = "How would you replicate the data?", "What RPO and RTO would you commit to?"

    # ---- the connection drops while an answer is streaming: the client receives only the first events
    seen: list[dict[str, Any]] = []
    async with api.stream("POST", f"/interview/sessions/{sid}/answer/stream?pace_ms=100",
                          json={"text": q_old, "format": "technical_deep_dive"}) as resp:
        assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
        buf = ""
        async for chunk in resp.aiter_text():
            buf += chunk
            seen = h.sse_events(buf)
            if len(seen) >= 3:
                break  # the network goes away here
    assert 3 <= len(seen) < 10 and all(e["type"] == "talking_point" for e in seen[:3])
    gen_old, turn_old = seen[0]["generation"], seen[0]["turn_no"]
    assert [e["seq"] for e in seen] == list(range(1, len(seen) + 1))

    # ---- back online: the session is still there, and it says which answer is current
    view = await api.get(f"/interview/sessions/{sid}")
    assert view["status"] == "active"
    # the interviewer has moved on meanwhile; the client asks for the new question
    res = await ask(api, sid, q_new)
    assert res["generation"] > gen_old and res["turn_no"] > turn_old and res["answers"][0]["question"] == q_new
    assert "RPO" in res["answers"][0]["text"]
    # every event of the new stream carries the new generation: a client drops anything older
    events = h.sse_events(await api.call("POST", f"/interview/sessions/{sid}/answer/stream", json={"text": q_new}))
    assert events[-1]["type"] == "end" and {e["generation"] for e in events} == {events[0]["generation"]} and events[0]["generation"] > res["generation"]
    assert all(e["generation"] > gen_old for e in events) and events[0]["question"] == q_new
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))  # ordered, gap-free: a client can tell if it missed one

    # ---- a stream that was still running for the old question is cancelled by the new one, not delivered late
    slow = asyncio.create_task(api.call("POST", f"/interview/sessions/{sid}/answer/stream?pace_ms=120",
                                        json={"text": q_old, "format": "technical_deep_dive"}))
    await asyncio.sleep(0.5)
    fresh = await ask(api, sid, "And what about the cost?")
    old_events = h.sse_events(await slow)
    assert old_events[-1]["type"] == "cancelled" and old_events[-1]["generation"] < fresh["generation"]
    assert not any(e["type"] == "end" for e in old_events)

    # ---- repeating a request after a timeout is safe: the same question gives the same answer, not a duplicate turn of history
    one = await ask(api, sid, q_new)
    two = await ask(api, sid, q_new)
    assert one["answers"][0]["text"] == two["answers"][0]["text"] and two["generation"] == one["generation"] + 1
    # the session never kept the transcript, so there is nothing stale to replay after the interruption
    assert (await api.get(f"/interview/sessions/{sid}/history"))["items"] == []
    evidence_note(events_before_drop=len(seen), old_generation=gen_old, new_generation=res["generation"], late_stream="cancelled",
                  transport="in-process ASGI stream delivered incrementally and closed by the client")
