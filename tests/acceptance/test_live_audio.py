"""Live assistance from audio: consent, voice activity, recognition, question detection, outages and privacy.

Evidence label ``sandbox``. The audio fixtures are synthetic clips made by this repository (tone bursts, one per
word); nobody was recorded. The speech engines are the sandbox's simulators, which return the text registered for
a clip: they show the whole path from audio to answer, but they do not recognise speech, so nothing here measures
the accuracy of a real engine. No engine is installed on this host and no hosted engine was authorised.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import pytest

from tests.helpers import (
    SpanTap,
    add_engine,
    add_provider,
    import_jd,
    onboard,
    redis_text,
    select,
    send_audio,
    spoken,
    sse_events,
    stored_text,
)

pytestmark = pytest.mark.evidence("sandbox")

SIMULATED = "simulated: the sandbox returns the text registered for each synthetic clip; no speech engine ran"


async def application(api: Any) -> dict[str, Any]:
    await onboard(api)
    return await select(api, (await import_jd(api))["id"])


async def live(api: Any, app: dict[str, Any], **over: Any) -> dict[str, Any]:
    body = {"mode": "live", "consent_live_assistance": True, "capture_source": "microphone", "platform": "teams", **over}
    return await api.post(f"/applications/{app['id']}/interview/sessions", body)


async def say(api: Any, sandbox: Any, session_id: str, text: str, **params: Any) -> dict[str, Any]:
    clip = spoken(text)
    await sandbox.speech(clip, text)
    return await send_audio(api, session_id, clip, **params)


@pytest.mark.acceptance(34)
async def test_34_questions_are_detected_from_permitted_audio_fixtures(api, sandbox, evidence_note):
    app = await application(api)
    await add_engine(api, sandbox, "voice")

    # ---- audio is refused unless capture was switched on for the session, with the consent that source needs
    typed = await api.post(f"/applications/{app['id']}/interview/sessions", {"mode": "typed"})
    r = await send_audio(api, typed["id"], spoken("How do you design high availability?"))
    assert r["status"] == 409 and r["error"]["code"] == "capture_not_enabled"
    r = await api.request("POST", f"/applications/{app['id']}/interview/sessions", json={"mode": "live", "capture_source": "microphone"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "consent_required"
    r = await api.request("POST", f"/applications/{app['id']}/interview/sessions",
                          json={"mode": "live", "consent_live_assistance": True, "capture_source": "meeting_audio"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "participant_consent_required"
    assert await sandbox.stt_requests("voice") == []

    sess = await live(api, app)
    assert sess["consent"]["live_assistance"] is True and "visible" in sess["consent"]["notice"]

    # ---- a spoken question is recognised and detected
    question = "How do you design Azure high availability across two regions?"
    clip = spoken(question, lead_ms=400, tail_ms=700)
    await sandbox.speech(clip, question)
    got = await send_audio(api, sess["id"], clip)
    assert got["status"] == 200 and got["accepted"] and got["transcribed"] and got["text"] == question
    assert got["engine"] == "voice" and got["evidence"] == "sandbox" and got["recognised"] is False
    assert [q["text"] for q in got["questions"]] == [question]
    q = got["questions"][0]
    assert q["kind"] == "explicit" and q["category"] == "technical" and "azure_ha_dr" in q["topic_keys"]
    assert got["activity"]["speech"] is True and got["boundary"]["final"] is True and got["boundary"]["decided_by"] == "pause"
    seen = await sandbox.stt_requests("voice")
    assert len(seen) == 1 and seen[0]["language"] == "en-IN"
    assert seen[0]["duration_ms"] < clip.duration_ms - 500  # leading and trailing silence was not sent

    # ---- speech that is not a question produces no question
    got = await say(api, sandbox, sess["id"], "Thanks for joining us today. Let me tell you a little about the team.")
    assert got["transcribed"] and got["questions"] == []

    # ---- an unfinished sentence is held back until the speaker goes on or pauses for longer
    hanging = spoken("How would you migrate the data centre and", tail_ms=700)
    await sandbox.speech(hanging, "How would you migrate the data centre and")
    got = await send_audio(api, sess["id"], hanging)
    assert got["transcribed"] and got["boundary"]["final"] is False and got["boundary"]["threshold_ms"] == 1500 and got["questions"] == []
    got = await send_audio(api, sess["id"], hanging, final="true")  # the client may close the utterance itself
    assert got["boundary"]["decided_by"] == "client" and len(got["questions"]) == 1

    # ---- silence and room noise never reach an engine
    before = len(await sandbox.stt_requests("voice"))
    for quiet in (spoken("", lead_ms=1500, tail_ms=0), spoken("", lead_ms=1500, tail_ms=0, noise=90)):
        got = await send_audio(api, sess["id"], quiet)
        assert got["status"] == 200 and got["transcribed"] is False and got["reason"] == "no_speech" and got["questions"] == []
    assert len(await sandbox.stt_requests("voice")) == before

    # ---- other participants' audio needs its own consent
    r = await send_audio(api, sess["id"], clip, source="meeting_audio")
    assert r["status"] == 409 and r["error"]["code"] == "participant_consent_required"
    assert len(await sandbox.stt_requests("voice")) == before
    meeting = await live(api, app, capture_source="meeting_audio", consent_other_participants_audio=True)
    got = await send_audio(api, meeting["id"], clip, source="meeting_audio")
    assert got["transcribed"] and len(got["questions"]) == 1

    # ---- audio the engine has no text for yields nothing; nothing is made up
    got = await send_audio(api, meeting["id"], spoken("an utterance nobody registered a transcript for"))
    assert got["status"] == 200 and got["text"] == "" and got["questions"] == []

    # ---- malformed input is rejected before any processing
    r = await send_audio(api, meeting["id"], b"this is not audio")
    assert r["status"] == 422 and r["error"]["code"] == "bad_audio"
    r = await api.request("POST", f"/interview/sessions/{meeting['id']}/audio", content=clip.wav(), headers={"content-type": "application/octet-stream"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_audio"

    # ---- what was measured is reported with the machine it was measured on
    view = await api.get(f"/interview/sessions/{sess['id']}")
    lat = view["latency"]
    assert lat["transcription"]["n"] >= 3 and lat["detection"]["n"] >= 2 and lat["measured_on"]["logical_cpus"] >= 1
    evidence_note(recognition=SIMULATED, fixtures="synthetic tone clips generated in tests/helpers.py::spoken",
                  transcription_ms=lat["transcription"], detection_ms=lat["detection"], hardware=lat["measured_on"])


@pytest.mark.acceptance(35)
async def test_35_indian_english_and_technical_vocabulary(api, sandbox, evidence_note):
    """Language routing and vocabulary correction, on transcripts written the way engines commonly render
    Indian English speech about infrastructure (spelled-out acronyms, split product names, regional phrasing).
    Recognition itself is simulated, so this is not a measurement of accent accuracy."""
    app = await application(api)
    await add_engine(api, sandbox, "voice", priority=10)
    sess = await live(api, app, spoken_language="en-IN")

    cases = [
        ("so basically what is your are pee oh and r t o for the sequel server workload",
         "so basically what is your RPO and RTO for the SQL Server workload", ["rpo_rto"], 1),
        ("kindly tell me how you will do the needful when front door gives five oh two",
         "kindly tell me how you will do the needful when Front Door gives 502", ["http_502"], 1),
        ("what is your experience with a k s and how do you handle fin ops",
         "what is your experience with AKS and how do you handle FinOps", ["kubernetes_platform", "finops"], 2),
        ("can you revert back on how you prepone a failover drill and what is the r c a process",
         "can you revert back on how you prepone a failover drill and what is the RCA process", ["dr_testing", "incident_rca"], 2),
        ("how do you use service now and i t i l for change management in a multi cloud setup",
         "how do you use ServiceNow and ITIL for change management in a multi-cloud setup", ["itsm"], 1),
    ]
    for raw, corrected, topics, n in cases:
        got = await say(api, sandbox, sess["id"], raw, final="true")
        assert got["transcribed"] and got["text"] == corrected, (raw, got["text"])
        assert got["stt_corrections"], raw
        assert len(got["questions"]) == n, (raw, [q["text"] for q in got["questions"]])
        found = {k for q in got["questions"] for k in q["topic_keys"]}
        assert set(topics) <= found, (raw, found)
    assert {r["language"] for r in await sandbox.stt_requests("voice")} == {"en-IN"}

    # ---- Hindi, Marathi and Hinglish: the engine gets the spoken language, and the question is still understood
    for lang, code, text, detected in [
        ("hinglish", "hi-IN", "aap Azure mein high availability kaise design karte ho aur RPO kya rakhte ho", "hinglish"),
        ("hi", "hi-IN", "आप आपदा रिकवरी कैसे डिज़ाइन करते हैं?", "hi"),
        ("mr", "mr-IN", "तुम्ही उच्च उपलब्धता कशी डिझाइन करता?", "mr"),
        ("mr", "mr-IN", "tumhi high availability kashi design karta", "mr"),
    ]:
        got = await say(api, sandbox, sess["id"], text, spoken_language=lang, final="true")
        assert got["transcribed"] and len(got["questions"]) == 1, (text, got["questions"])
        assert got["questions"][0]["language"] == detected and "ha_dr_design" in got["questions"][0]["topic_keys"], (text, got["questions"][0])
        assert (await sandbox.stt_requests("voice"))[-1]["language"] == code

    # ---- the answer language is chosen separately from the spoken language
    hinglish_q = "aap disaster recovery kaise design karte ho"
    en = await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": hinglish_q})
    assert en["answers"][0]["language"] == "en" and en["answers"][0]["source"] != "none"
    hi = await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": "How do you design disaster recovery?", "language": "hi"})
    assert hi["answers"][0]["language"] == "hi" and hi["answers"][0]["language_support"] in ("full", "framing_only")
    hindi_session = await live(api, app, spoken_language="en-IN", language="hinglish")
    assert hindi_session["config"]["spoken_language"] == "en-IN" and hindi_session["config"]["language"] == "hinglish"

    # ---- engines that accept vocabulary hints are given the technical terms
    await add_engine(api, sandbox, "hinted", kind="google_speech", priority=1)
    got = await say(api, sandbox, hindi_session["id"], "what is your approach to dev sec ops", final="true")
    assert got["engine"] == "hinted" and "DevSecOps" in got["text"]
    phrases = (await sandbox.stt_requests("hinted"))[-1]["phrases"]
    assert {"AKS", "DevSecOps", "FinOps"} <= set(phrases)
    evidence_note(recognition=SIMULATED, utterances=len(cases) + 5, languages=["en-IN", "hi", "mr", "hinglish"],
                  limitation="accent robustness of a real engine was not measured; vocabulary correction and language routing were")


@pytest.mark.acceptance(36)
async def test_36_multiple_questions_in_one_utterance(api, sandbox, evidence_note):
    app = await application(api)
    await add_engine(api, sandbox, "voice")
    sess = await live(api, app)

    three = "Tell me about a major incident you handled. What was the root cause and how did you prevent it happening again?"
    got = await say(api, sandbox, sess["id"], three, final="true")
    qs = got["questions"]
    assert len(qs) == 3 and [q["part_index"] for q in qs] == [0, 1, 2] and {q["parts_total"] for q in qs} == {3}
    assert qs[0]["text"].startswith("Tell me about a major incident") and "root cause" in qs[1]["text"] and "prevent" in qs[2]["text"]
    assert qs[1]["kind"] == "follow_up" and "incident_rca" in qs[1]["topic_keys"]  # the second part is read in the context of the first

    unpunctuated = "what is your experience with a k s and how do you handle fin ops also have you done i t i l based change management"
    got = await say(api, sandbox, sess["id"], unpunctuated, final="true")
    assert len(got["questions"]) >= 2 and "AKS" in got["questions"][0]["text"]
    assert {"kubernetes_platform", "finops"} <= {k for q in got["questions"] for k in q["topic_keys"]}

    mixed = "Thanks, that is clear. How do you size the team for a follow-the-sun model? And what is your view on outsourcing level one?"
    got = await say(api, sandbox, sess["id"], mixed, final="true")
    assert len(got["questions"]) == 2 and all("Thanks" not in q["text"] for q in got["questions"])

    # ---- every question gets its own answer, in the order asked
    res = await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": three})
    assert len(res["answers"]) == 3
    assert [a["question"] for a in res["answers"]] == [q["text"] for q in qs]
    assert all(a["text"] or a["needs_clarification"] for a in res["answers"])
    raw = await api.call("POST", f"/interview/sessions/{sess['id']}/answer/stream", json={"text": mixed})
    events = sse_events(raw)
    order = [e["answer_index"] for e in events if e.get("type") == "summary"]
    assert order == [0, 1]
    evidence_note(recognition=SIMULATED, utterances=3, questions_found=[3, len(got["questions"]), 2])


@pytest.mark.acceptance(44)
async def test_44_provider_outage_during_a_session(api, sandbox, evidence_note):
    app = await application(api)
    await add_engine(api, sandbox, "primary", priority=10)
    await add_engine(api, sandbox, "backup", priority=20)
    await add_provider(api, sandbox, "cloud", privacy="private_cloud")
    await api.patch("/agents/answer_generation", {"use_model": True})
    sess = await live(api, app)
    q1, q2, q3, q4 = ("How do you design Azure high availability across two regions?", "What is your RPO and RTO for a tier one workload?",
                      "How do you run a disaster recovery drill without affecting production?", "How do you control cloud cost across subscriptions?")

    # ---- healthy: the first engine and the model both answer
    got = await say(api, sandbox, sess["id"], q1, final="true")
    assert got["engine"] == "primary" and got["failed_over"] is False
    a1 = (await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": q1}))
    m1 = a1["answers"][0]["model"]
    assert m1["used"] is True and m1["provider"] == "cloud" and m1["evidence"] == "sandbox", json.dumps(m1)

    # ---- the speech engine goes down mid-session: the next permitted engine takes over
    await sandbox.stt("primary", fault="outage")
    got = await say(api, sandbox, sess["id"], q2, final="true")
    assert got["transcribed"] and got["engine"] == "backup" and got["failed_over"] is True and len(got["questions"]) == 1
    assert [(a["engine"], a["ok"]) for a in got["attempts"]] == [("primary", False), ("backup", True)] and got["attempts"][0]["error"] == "unavailable"

    # ---- every engine is down: nothing is invented, and typing still works
    await sandbox.stt("backup", fault="rate_limit")
    got = await say(api, sandbox, sess["id"], q3, final="true")
    assert got["status"] == 200 and got["transcribed"] is False and got["reason"] == "all_engines_failed" and got["text"] == "" and got["questions"] == []
    assert "Type or paste" in got["fallback"] and [a["error"] for a in got["attempts"]] == ["unavailable", "rate_limit"]
    typed = await api.post(f"/interview/sessions/{sess['id']}/ingest", {"text": q3, "source": "manual"})
    assert typed["accepted"] and len(typed["questions"]) == 1

    # ---- the model provider goes down: the composed answer is delivered, for the question just asked
    await sandbox.llm("cloud", fault="outage")
    t0 = time.perf_counter()
    a3 = await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": q3})
    took = time.perf_counter() - t0
    ans = a3["answers"][0]
    assert ans["question"] == q3 and ans["text"] and ans["model"]["used"] is False and ans["model"]["reason"] == "provider_unavailable"
    assert "dr_testing" in ans["topic_keys"] and a3["turn_no"] > a1["turn_no"]

    # ---- a provider that hangs is abandoned at the deadline instead of holding the answer back
    await sandbox.llm("cloud", fault="timeout", timeout_hold_s=9)
    t0 = time.perf_counter()
    a4 = await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": q4})
    hung = time.perf_counter() - t0
    assert a4["answers"][0]["question"] == q4 and a4["answers"][0]["text"] and a4["answers"][0]["model"]["used"] is False
    assert hung < 9, f"the answer waited {hung:.1f} s for a hung provider"

    # ---- the stream works the same way during the outage
    events = sse_events(await api.call("POST", f"/interview/sessions/{sess['id']}/answer/stream", json={"text": q2}))
    done = [e for e in events if e.get("type") == "done"]
    assert done and done[0]["model"]["used"] is False and any(e.get("type") == "summary" and e["text"] for e in events)

    # ---- recovery: the first engine is used again as soon as it answers
    await sandbox.stt("primary")
    await sandbox.stt("backup")
    got = await say(api, sandbox, sess["id"], q4, final="true")
    assert got["engine"] == "primary" and got["failed_over"] is False

    runs = await api.get("/agents/speech_recognition/runs?limit=50")
    assert any("failed_over" in str(r) and "True" in str(r) for r in runs) and all(q1 not in str(r) and q2 not in str(r) for r in runs)
    evidence_note(recognition=SIMULATED, model="sandbox simulator", answer_during_model_outage_s=round(took, 2), answer_with_hung_provider_s=round(hung, 2),
                  speech_failover=["primary", "backup"], when_all_engines_fail="typed input")


@pytest.mark.acceptance(45)
async def test_45_allowed_local_fallback_and_safe_failure_without_it(api, sandbox, evidence_note):
    app = await application(api)
    q1, q2, q3 = ("How do you design Azure high availability across two regions?", "What is your RPO and RTO for a tier one workload?",
                  "How do you run a disaster recovery drill without affecting production?")

    # ---- speech: a hosted engine first, a local engine as the permitted fallback
    await add_engine(api, sandbox, "hosted", priority=10)
    await add_engine(api, sandbox, "on-device", kind="whisper", privacy="local", priority=20)
    await add_engine(api, sandbox, "unapproved", kind="deepgram", priority=5, approve=False)  # first by priority, but nobody approved it
    listed = {e["name"]: e for e in (await api.get("/speech/engines"))["engines"]}
    assert listed["unapproved"]["usable"] is False and listed["unapproved"]["not_usable_because"] == "destination_not_approved"
    assert listed["on-device"]["usable"] and listed["on-device"]["evidence"] == "sandbox"
    sess = await live(api, app)
    got = await say(api, sandbox, sess["id"], q1, final="true")
    assert got["engine"] == "hosted" and {"engine": "unapproved", "reason": "destination_not_approved"} in got["excluded"]
    await sandbox.stt("hosted", fault="outage")
    got = await say(api, sandbox, sess["id"], q2, final="true")
    assert got["engine"] == "on-device" and got["failed_over"] is True and len(got["questions"]) == 1
    assert await sandbox.stt_requests("unapproved") == []  # an outage never widens where audio may go

    # ---- answers: a private provider first, a local model as the permitted fallback, a public one never
    await add_provider(api, sandbox, "private", privacy="private_cloud", priority=10)
    await add_provider(api, sandbox, "local-model", privacy="local", priority=20)
    await add_provider(api, sandbox, "public", privacy="public_cloud", priority=5)
    await api.patch("/agents/answer_generation", {"use_model": True})
    a = (await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": q1}))["answers"][0]
    assert a["model"]["used"] and a["model"]["provider"] == "private", json.dumps(a["model"])
    assert {"provider": "public", "reason": "sensitive_data_public_destination"} in [{k: e[k] for k in ("provider", "reason")} for e in a["model"]["excluded"]]
    await sandbox.llm("private", fault="outage")
    a = (await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": q2}))["answers"][0]
    assert a["model"]["used"] and a["model"]["provider"] == "local-model" and a["text"]

    # ---- without a permitted fallback the failure is safe: the composed answer, and no request to the provider that is not permitted
    await sandbox.llm("local-model", fault="outage")
    a = (await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": q3}))["answers"][0]
    assert a["question"] == q3 and a["text"] and a["model"]["used"] is False and a["model"]["reason"] == "provider_unavailable"
    assert a["removed_claims"] == [] and "dr_testing" in a["topic_keys"]
    assert await sandbox.llm_requests("public") == []

    # ---- local-only mode: hosted engines and providers are out, whatever their state
    await sandbox.stt("hosted")
    await sandbox.llm("private")
    await sandbox.llm("local-model")
    hosted_before, private_before = len(await sandbox.stt_requests("hosted")), len(await sandbox.llm_requests("private"))
    assert (await api.patch("/account", {"local_only": True}))["effective_local_only"] is True
    got = await say(api, sandbox, sess["id"], q3, final="true")
    assert got["engine"] == "on-device" and {"engine": "hosted", "reason": "local_only"} in got["excluded"]
    a = (await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": q1, "action": "regenerate"}))["answers"][0]
    assert a["model"]["provider"] in ("local-model", None) and (a["model"]["used"] or a["model"]["reason"])
    await sandbox.stt("on-device", fault="outage")
    got = await say(api, sandbox, sess["id"], q1, final="true")
    assert got["transcribed"] is False and got["reason"] == "all_engines_failed" and got["text"] == "" and "Type or paste" in got["fallback"]
    listed = {e["name"]: e for e in (await api.get("/speech/engines"))["engines"]}
    await api.patch(f"/speech/engines/{listed['on-device']['id']}", {"enabled": False})
    got = await say(api, sandbox, sess["id"], q2, final="true")
    assert got["transcribed"] is False and got["reason"] == "local_only" and got["attempts"] == []
    typed = await api.post(f"/interview/sessions/{sess['id']}/ingest", {"text": q2})
    assert typed["accepted"] and len(typed["questions"]) == 1
    assert len(await sandbox.stt_requests("hosted")) == hosted_before and len(await sandbox.llm_requests("private")) == private_before
    assert await sandbox.llm_requests("public") == [] and await sandbox.stt_requests("unapproved") == []
    evidence_note(recognition=SIMULATED, local_fallback={"speech": "on-device", "model": "local-model"},
                  never_used=["unapproved speech engine", "public model provider"], without_fallback="composed answer / typed input")


@pytest.mark.acceptance(48)
async def test_48_nothing_of_the_conversation_is_kept_when_history_is_off(api, sandbox, capfd, evidence_note):
    app = await application(api)
    await add_engine(api, sandbox, "voice")
    tap = SpanTap()
    m1, m2, m3, m4 = (f"zq{uuid.uuid4().hex[:10]}" for _ in range(4))
    spoken_q = f"How do you design disaster recovery for the {m1} platform?"
    typed_q = f"What is your RPO for the {m2} workload?"
    aside = f"We call the programme {m3} internally."
    capfd.readouterr()

    sess = await live(api, app)  # history is off unless the candidate switches it on
    assert sess["history_enabled"] is False
    got = await say(api, sandbox, sess["id"], spoken_q, final="true")
    assert m1 in got["text"] and len(got["questions"]) == 1  # the candidate sees it; that is the only place it goes
    ans = await api.post(f"/interview/sessions/{sess['id']}/answer", {"text": typed_q})
    assert ans["answers"][0]["text"]
    await api.call("POST", f"/interview/sessions/{sess['id']}/answer/stream", json={"text": spoken_q})
    await api.post(f"/interview/sessions/{sess['id']}/ingest", {"text": aside})
    await api.post("/interview/answers/review", {"draft": f"I led the {m4} migration and cut cost by 90 percent."})
    await api.drain()

    def clean(text: str, where: str) -> None:
        for marker in (m1, m2, m3, m4):
            assert marker not in text, f"{where} contains conversation text"

    # ---- while the session is running: nothing readable in PostgreSQL or Redis
    db = await stored_text(api.tenant_id)
    assert str(sess["id"]) in db  # the session row itself is there, with counters and timings only
    clean(db, "PostgreSQL")
    working = await redis_text(f"cp:sess:{api.tenant_id}:*")
    assert f"{sess['id']}:state" in working  # short-term context exists, encrypted
    clean(await redis_text(), "Redis")
    assert (await api.get(f"/interview/sessions/{sess['id']}/history"))["items"] == []
    runs = await api.get("/agents/answer_generation/runs?limit=20")
    assert runs and all(m2 not in str(r) and m1 not in str(r) for r in runs)

    # ---- when it stops, the working memory goes too
    await api.post(f"/interview/sessions/{sess['id']}/state", {"action": "stop"})
    assert f"{sess['id']}:state" not in await redis_text(f"cp:sess:{api.tenant_id}:*")
    clean(await stored_text(api.tenant_id), "PostgreSQL after the session")
    clean(await redis_text(), "Redis after the session")

    # ---- logs and traces
    out = capfd.readouterr()
    clean(out.out + out.err, "log output")
    if tap.attached:
        assert tap.count > 0
        clean(tap.text(), "trace spans")

    # ---- contrast: with history switched on the turns are kept encrypted, can be read back by their owner, and can be deleted
    kept = await live(api, app, history_enabled=True, history_days=3)
    await api.post(f"/interview/sessions/{kept['id']}/answer", {"text": typed_q})
    hist = (await api.get(f"/interview/sessions/{kept['id']}/history"))["items"]
    assert len(hist) == 1 and m2 in hist[0]["question"]
    db = await stored_text(api.tenant_id)
    assert "session_turns:" in db
    clean(db, "PostgreSQL (history is stored encrypted)")
    await api.delete(f"/interview/sessions/{kept['id']}/history")
    assert (await api.get(f"/interview/sessions/{kept['id']}/history"))["items"] == []
    assert "session_turns:" not in await stored_text(api.tenant_id)
    evidence_note(recognition=SIMULATED, searched=["every PostgreSQL table with a tenant column", "every key and value in Redis", "log output", "trace spans"],
                  spans_checked=tap.count if tap.attached else "tracer provider not recording", markers=4)
