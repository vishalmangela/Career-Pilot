"""Latency and endurance: what is measured, on which machine, and what is reported when a target is missed.

Acceptance tests 18, 42, 43 and 46.

What these numbers are, and are not:

* Answer latency (first token, concise answer, complete answer) is the time the API process in this repository
  takes, measured inside the server and again by the test client, on the machine named in each report. It is
  real for the deterministic engines. No model provider is involved unless a test says so, and then it is the
  sandbox simulator.
* Transcription latency is the time spent calling the sandbox speech simulator, which returns the text
  registered for a synthetic clip. It exercises the whole path and its timing, but it is not the latency of a
  real speech engine: none is installed on this host and no hosted engine was authorised.
* Targets are asserted on the median only. p95 and p99 are measured and reported with their misses; this host is
  shared with other workloads, and a missed percentile is recorded as a miss, never turned into a pass.
* Test 46 runs a 60-minute mock interview on the session's reported clock (the speaking time the client reports)
  unless ``CP_SOAK_REAL=1`` is set, in which case it really takes sixty minutes. The evidence says which one ran.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import time
import tracemalloc
from typing import Any

import psutil
import pytest

from tests import helpers as h
from tests.helpers import GOOD_ANSWER as GOOD
from tests.helpers import WEAK_ANSWER as WEAK

TARGETS = {"partial_transcript": 1000, "detection": 1500, "first_token": 2000, "concise": 4000, "expanded": 8000}
SIMULATED_STT = "sandbox speech simulator: returns the registered text for a synthetic clip; not a real engine's latency"

QUESTIONS = [
    "How do you design Azure high availability across two regions?", "What is your RPO and RTO for a tier one workload?",
    "How do you run a disaster recovery drill without affecting production?", "How do you control cloud cost across subscriptions?",
    "How do you run a major incident bridge?", "How do you write a root cause analysis that prevents recurrence?",
    "How would you plan a data centre migration to the cloud?", "How do you apply zero trust in a hybrid estate?",
    "How do you define SLOs and error budgets for a managed service?", "How do you manage a vendor that keeps missing its SLA?",
    "How do you handle a customer escalation from a CIO?", "How do you govern change in a regulated environment?",
    "How do you structure a cloud operations team of sixty engineers?", "How would you introduce AIOps without creating alert noise?",
    "What is your approach to capacity planning?", "How do you secure privileged access for administrators?",
    "How do you decide between active-active and warm standby?", "How do you reduce mean time to recovery?",
    "What would you do in your first ninety days in this role?", "How do you manage a profit and loss account for a delivery unit?",
    "How do you negotiate a contract renewal with a difficult customer?", "How do you make a platform compliant with ISO 27001?",
    "How do you troubleshoot intermittent HTTP 502 errors at a gateway?", "How do you plan a zero-downtime database migration?",
    "How do you keep a transformation programme on schedule?",
]


def pct(values: list[float], p: float) -> float:
    """The same linear-interpolation percentile the server reports, computed independently here."""
    v = sorted(values)
    i = (len(v) - 1) * p
    lo, hi = int(i), min(int(i) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (i - lo), 1)


def check_block(block: dict[str, Any], n: int, target: int | None) -> None:
    """One metric of a latency report: count, ordered percentiles, and misses that agree with the target."""
    assert block["n"] == n, block
    assert 0 <= block["p50"] <= block["p95"] <= block["p99"] <= block["max"], block
    assert block["target_ms"] == target
    if target is None:
        assert block["met"] is None and block["misses"] == 0
    else:
        assert block["met"] is (block["p95"] <= target) and 0 <= block["misses"] <= n
        assert (block["misses"] == 0) or block["max"] > target  # a miss is only counted when a value exceeded the target
        assert (block["max"] <= target) or block["misses"] >= 1  # ... and every time one did


def check_hardware(hw: dict[str, Any]) -> None:
    import platform

    assert hw["machine"] == platform.machine() and hw["logical_cpus"] == os.cpu_count() and hw["python"] == platform.python_version()
    assert hw["os"].startswith(platform.system()) and (hw["memory_gb"] is None or hw["memory_gb"] > 1)


async def workspace(api: Any) -> dict[str, Any]:
    await h.onboard(api)
    return await h.select(api, (await h.import_jd(api))["id"])


async def live(api: Any, app: dict[str, Any], **over: Any) -> dict[str, Any]:
    body = {"mode": "live", "consent_live_assistance": True, "capture_source": "microphone", "platform": "teams", **over}
    return await api.post(f"/applications/{app['id']}/interview/sessions", body)


async def stream(api: Any, session_id: str, text: str, **body: Any) -> tuple[list[dict[str, Any]], float, float]:
    """Stream one answer. Returns (events, client ms to the first event, client ms to the end).

    Uses the incremental in-process transport, so the first-event time is when the first event really arrived,
    not when the whole response had been collected."""
    t0 = time.perf_counter()
    first: float | None = None
    buf = ""
    async with api.stream("POST", f"/interview/sessions/{session_id}/answer/stream", json={"text": text, **body}) as resp:
        assert resp.status_code == 200, await resp.aread()
        async for chunk in resp.aiter_text():
            if first is None and "data: " in chunk:
                first = (time.perf_counter() - t0) * 1000.0
            buf += chunk
    return h.sse_events(buf), first or 0.0, (time.perf_counter() - t0) * 1000.0


@pytest.mark.acceptance(18)
@pytest.mark.evidence("sandbox")
async def test_18_transcription_and_streaming_latency_are_measured(api, sandbox, evidence_note):
    app = await workspace(api)
    await h.add_engine(api, sandbox, "voice")
    sess = await live(api, app)
    sid = sess["id"]
    empty = (await api.get(f"/interview/sessions/{sid}"))["latency"]
    assert all(empty[k]["n"] == 0 and empty[k]["p50"] is None and empty[k]["met"] is None for k in TARGETS)  # nothing measured, nothing claimed

    # ---- spoken questions: the client reports when speech began and when it sent the chunk (here: 250 ms later)
    n = 10
    for i, q in enumerate(QUESTIONS[:n]):
        clip = h.spoken(q)
        await sandbox.speech(clip, q)
        started = 1000.0 * i
        got = await h.send_audio(api, sid, clip, speech_started_ms=started, client_sent_ms=started + 250.0)
        assert got["status"] == 200 and got["transcribed"] and got["text"] == q and len(got["questions"]) == 1, got
        assert got["server_ms"] > 0 and got["attempts"][0]["latency_ms"] >= 0 and got["detection_ms"] >= 0
        events, _first, _total = await stream(api, sid, q)
        end = events[-1]
        assert end["type"] == "end" and set(end["latency_ms"]) == {"first_token", "concise", "expanded"} and end["targets_ms"] == TARGETS
        assert end["latency_ms"]["first_token"] <= end["latency_ms"]["concise"] <= end["latency_ms"]["expanded"]
        assert end["misses"] == [k for k, v in end["latency_ms"].items() if v > TARGETS[k]]

    rep = (await api.get(f"/interview/sessions/{sid}"))["latency"]
    for name in ("partial_transcript", "detection", "first_token", "concise", "expanded"):
        check_block(rep[name], n, TARGETS[name])
    check_block(rep["transcription"], n, None)
    check_hardware(rep["measured_on"])
    assert rep["partial_transcript"]["p50"] >= 250.0  # the client's own delay is part of it
    assert rep["transcription"]["p50"] <= rep["partial_transcript"]["p50"] and "part of partial_transcript" in rep["transcription"]["note"]
    assert "typed or pasted input" in rep["fallbacks"]["transcription"] and "abandoned" in rep["fallbacks"]["answer"]

    # ---- a slow engine: the misses are counted and the target is reported as not met
    await sandbox.stt("voice", delay_ms=1300)
    for i, q in enumerate(QUESTIONS[n:n + 3]):
        clip = h.spoken(q)
        await sandbox.speech(clip, q)
        got = await h.send_audio(api, sid, clip, speech_started_ms=0.0, client_sent_ms=250.0)
        assert got["transcribed"] and got["attempts"][0]["latency_ms"] >= 1300, got["attempts"]
    await sandbox.stt("voice", delay_ms=0)
    slow = (await api.get(f"/interview/sessions/{sid}"))["latency"]
    pt = slow["partial_transcript"]
    assert pt["n"] == n + 3 and pt["misses"] >= 3 and pt["max"] > 1500 and pt["met"] is False and pt["p95"] > TARGETS["partial_transcript"]
    assert slow["transcription"]["max"] >= 1300

    # ---- the measurements are numbers only: no recognised text or audio is kept with them
    stored = await h.stored_text(api.tenant_id)
    assert not any(q in stored for q in QUESTIONS[:n + 3])
    finished = await api.post(f"/interview/sessions/{sid}/finish")
    assert finished["feedback"] is None and finished["latency"]["partial_transcript"]["n"] == n + 3
    evidence_note(hardware=rep["measured_on"], clips=n, speech_engine=SIMULATED_STT, client_delay_ms=250,
                  percentiles_ms={k: {x: rep[k][x] for x in ("p50", "p95", "p99", "max")} for k in (*TARGETS, "transcription")},
                  targets_ms=TARGETS, met={k: rep[k]["met"] for k in TARGETS}, misses={k: rep[k]["misses"] for k in TARGETS},
                  slow_engine={"delay_ms": 1300, "partial_transcript_misses": pt["misses"], "met": pt["met"]})


@pytest.mark.acceptance(42)
@pytest.mark.evidence("sandbox")
async def test_42_transcription_percentiles_against_named_hardware(api, sandbox, evidence_note):
    app = await workspace(api)
    await h.add_engine(api, sandbox, "voice")
    sid = (await live(api, app))["id"]

    n = 40
    engine_ms: list[float] = []
    server_ms: list[float] = []
    for i in range(n):
        q = QUESTIONS[i % len(QUESTIONS)] if i < len(QUESTIONS) else f"{QUESTIONS[i % len(QUESTIONS)][:-1]} in a regulated bank?"
        clip = h.spoken(q, lead_ms=200 + 10 * (i % 5), tail_ms=700)
        await sandbox.speech(clip, q)
        got = await h.send_audio(api, sid, clip, speech_started_ms=0.0, client_sent_ms=200.0)
        assert got["status"] == 200 and got["transcribed"] and got["engine"] == "voice" and got["evidence"] == "sandbox", got
        assert got["recognised"] is False  # the simulator did not recognise anything, and says so
        engine_ms.append(float(got["attempts"][0]["latency_ms"]))
        server_ms.append(float(got["server_ms"]))

    rep = (await api.get(f"/interview/sessions/{sid}"))["latency"]
    tr, pt = rep["transcription"], rep["partial_transcript"]
    check_block(tr, n, None)
    check_block(pt, n, TARGETS["partial_transcript"])
    # the report is the percentiles of exactly what each request returned, computed here independently
    assert (tr["p50"], tr["p95"], tr["p99"]) == (pct(engine_ms, 0.50), pct(engine_ms, 0.95), pct(engine_ms, 0.99)), (tr, sorted(engine_ms))
    assert tr["max"] == round(max(engine_ms), 1)
    assert abs(pt["p50"] - (200.0 + pct(server_ms, 0.50))) < 1.0  # client delay + time in this server
    # named hardware
    hw = rep["measured_on"]
    check_hardware(hw)
    assert set(hw) == {"os", "machine", "processor", "logical_cpus", "memory_gb", "python"}
    # what is kept of forty spoken questions: timings, and none of the words
    stored = await h.stored_text(api.tenant_id)
    assert "high availability across two regions" not in stored and "major incident bridge" not in stored
    evidence_note(hardware=hw, clips=n, speech_engine=SIMULATED_STT,
                  transcription_ms={k: tr[k] for k in ("p50", "p95", "p99", "max")},
                  partial_transcript_ms={k: pt[k] for k in ("p50", "p95", "p99", "max")}, partial_transcript_target_ms=1000,
                  partial_transcript_met=pt["met"], partial_transcript_misses=pt["misses"],
                  real_engine="not measured: no speech engine is installed on this host and no hosted engine was authorised")


@pytest.mark.acceptance(43)
@pytest.mark.evidence("local")
async def test_43_first_token_summary_and_complete_latency(api, sandbox, evidence_note):
    app = await workspace(api)
    sid = (await api.post(f"/applications/{app['id']}/interview/sessions", {"mode": "typed"}))["id"]
    await stream(api, sid, "How do you plan a cloud migration?")  # warm-up: imports, caches and connections; reported separately
    warm = (await api.get(f"/interview/sessions/{sid}"))["latency"]["first_token"]["max"]
    await api.post(f"/interview/sessions/{sid}/state", {"action": "clear"})
    sid = (await api.post(f"/applications/{app['id']}/interview/sessions", {"mode": "typed"}))["id"]

    n = len(QUESTIONS)
    server: dict[str, list[float]] = {"first_token": [], "concise": [], "expanded": []}
    client_first: list[float] = []
    client_total: list[float] = []
    for q in QUESTIONS:
        events, first_ms, total_ms = await stream(api, sid, q)
        kinds = [e["type"] for e in events]
        end = events[-1]
        # the order the candidate sees: talking points, then the concise answer, then the rest, then the end
        assert kinds[0] == "talking_point" and "summary" in kinds and kinds[-1] == "end" and kinds.index("summary") > 0
        assert all(k == "talking_point" for k in kinds[:kinds.index("summary")])
        lat = end["latency_ms"]
        assert 0 < lat["first_token"] <= lat["concise"] <= lat["expanded"]
        ts = [e["t_ms"] for e in events[:-1]]
        assert ts == sorted(ts) and ts[0] == lat["first_token"] and events[kinds.index("summary")]["t_ms"] == lat["concise"]
        # the client cannot see an event before the server produced it
        assert first_ms >= lat["first_token"] - 1.0 and total_ms >= lat["expanded"] - 1.0
        for k in server:
            server[k].append(lat[k])
        client_first.append(first_ms)
        client_total.append(total_ms)

    rep = (await api.get(f"/interview/sessions/{sid}"))["latency"]
    for k in server:
        check_block(rep[k], n, TARGETS[k])
        assert (rep[k]["p50"], rep[k]["p95"], rep[k]["p99"]) == (pct(server[k], 0.50), pct(server[k], 0.95), pct(server[k], 0.99))
        assert rep[k]["misses"] == sum(1 for v in server[k] if v > TARGETS[k])
    check_hardware(rep["measured_on"])
    # the median meets each target on this machine; the tail is reported, whatever it is
    assert rep["first_token"]["p50"] <= 2000 and rep["concise"]["p50"] <= 4000 and rep["expanded"]["p50"] <= 8000, rep

    # ---- with a model re-wording that is too slow, the composed answer is delivered and the re-wording abandoned
    await h.add_provider(api, sandbox, "slow", privacy="private_cloud")
    await api.patch("/agents/answer_generation", {"use_model": True})
    await sandbox.llm("slow", delay_ms=6000)
    t0 = time.perf_counter()
    res = await api.post(f"/interview/sessions/{sid}/answer", {"text": "How do you plan a zero-downtime database migration?", "action": "regenerate"})
    took = (time.perf_counter() - t0) * 1000.0
    a = res["answers"][0]
    assert a["model"]["used"] is False and a["text"] and a["within_limits"], a["model"]
    assert took < 6000, took  # it did not wait for the slow provider
    await sandbox.llm("slow", delay_ms=0)
    evidence_note(hardware=rep["measured_on"], answers=n, engine="deterministic composition; no model provider",
                  server_ms={k: {x: rep[k][x] for x in ("p50", "p95", "p99", "max")} for k in server}, targets_ms={k: TARGETS[k] for k in server},
                  met_p95={k: rep[k]["met"] for k in server}, misses={k: rep[k]["misses"] for k in server},
                  client_ms={"first_event": {"p50": pct(client_first, 0.5), "p95": pct(client_first, 0.95), "p99": pct(client_first, 0.99)},
                             "complete": {"p50": pct(client_total, 0.5), "p95": pct(client_total, 0.95), "p99": pct(client_total, 0.99)}},
                  first_answer_after_start_ms=warm, transport="in-process ASGI (no network hop)",
                  slow_model_fallback={"provider_delay_ms": 6000, "answer_returned_ms": round(took, 1), "reason": a["model"].get("reason")})


SOAK_REAL = os.environ.get("CP_SOAK_REAL") == "1"


@pytest.mark.acceptance(46)
@pytest.mark.evidence("local")
@pytest.mark.slow
@pytest.mark.timeout(4500 if SOAK_REAL else 600)
async def test_46_continuous_sixty_minute_mock_session_and_memory_use(api, evidence_note):
    """Sixty minutes of mock interview in one session, with the memory of the API process sampled throughout.

    By default the sixty minutes are the session's reported clock: each answer reports how long the candidate
    spoke, and the test does not sleep. With ``CP_SOAK_REAL=1`` each answer really takes that long."""
    from cp_api.deps import redis_client

    app = await workspace(api)
    status = {"complete": False}
    while not status["complete"]:
        status = await api.post(f"/applications/{app['id']}/questions/build", {"batch": 250})
    sess = await api.post(f"/applications/{app['id']}/interview/sessions",
                          {"mode": "mock", "round_type": "mixed", "round_minutes": 60, "question_seconds": 150, "interviewer_seniority": "director",
                           "clock": "wall" if SOAK_REAL else "reported"})
    sid = sess["id"]
    proc = psutil.Process()
    gc.collect()
    tracemalloc.start()
    rss0, heap0 = proc.memory_info().rss, tracemalloc.get_traced_memory()[0]
    samples: list[dict[str, float]] = [{"minute": 0.0, "rss_mb": round(rss0 / 2**20, 1)}]
    r = redis_client()

    async def session_bytes() -> int:
        total = 0
        async for k in r.scan_iter(match=f"*{sid}*", count=500):
            total += int(await r.strlen(k)) if await r.type(k) in ("string", b"string") else 0
        return total

    t0 = time.perf_counter()
    asked: list[str] = []
    probes = turns = 0
    redis_peak = 0
    last: dict[str, Any] = {}
    next_sample = 5.0
    for turn in range(400):
        nxt = await api.post(f"/interview/sessions/{sid}/mock/next")
        if nxt["done"]:
            last = nxt
            break
        q = nxt["question"]
        if q["kind"] == "question":
            assert q["question_id"] not in asked  # sixty minutes without repeating a question
            asked.append(q["question_id"])
        else:
            probes += 1
        speak = 95.0 + (turn % 5) * 10.0  # 95-135 s per answer
        if SOAK_REAL:
            await asyncio.sleep(speak)
        body = {"answer": GOOD if turn % 4 else WEAK, "duration_s": None if SOAK_REAL else speak}
        if turn % 11 == 10:
            body = {"skipped": True}
        out = await api.post(f"/interview/sessions/{sid}/mock/answer", {k: v for k, v in body.items() if v is not None})
        assert out["accepted"], out
        turns += 1
        minute = out["elapsed_s"] / 60.0
        if minute >= next_sample:
            samples.append({"minute": round(minute, 1), "rss_mb": round(proc.memory_info().rss / 2**20, 1)})
            redis_peak = max(redis_peak, await session_bytes())
            next_sample += 5.0
    wall_s = time.perf_counter() - t0
    assert last.get("done") is True and last["reason"] == "time" and last["elapsed_s"] >= 3600, last
    if SOAK_REAL:
        assert wall_s >= 3600
    assert turns >= 24 and len(asked) >= 14 and len(samples) >= 12

    # ---- memory: the process does not grow with the length of the session
    gc.collect()
    rss1, heap1 = proc.memory_info().rss, tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    rss_growth_mb, heap_growth_mb = (rss1 - rss0) / 2**20, (heap1 - heap0) / 2**20
    assert heap_growth_mb < 48, heap_growth_mb
    assert rss_growth_mb < 200, rss_growth_mb
    # the second half of the hour did not keep climbing compared with the first half
    half = len(samples) // 2
    assert max(s["rss_mb"] for s in samples[half:]) - max(s["rss_mb"] for s in samples[:half]) < 96, samples
    # the session's working state in Redis stays small and bounded
    assert 0 < redis_peak < 256_000, redis_peak
    view = await api.get(f"/interview/sessions/{sid}")
    assert view["status"] == "active" and view["metrics"]["turns"] == turns and len(view["metrics"]["evals"]) == turns
    assert len(json.dumps(view["metrics"])) < 400_000

    # ---- and it still ends properly: a report, a plan, and nothing of what was said kept
    fb = await api.post(f"/interview/sessions/{sid}/finish")
    assert fb["report"]["answers"] == turns and fb["plan"]["items"] and 0 < fb["overall"] <= 100
    stored = await h.stored_text(api.tenant_id)
    assert h.GOOD_MARK not in stored and h.WEAK_MARK not in stored
    assert await session_bytes() < 64  # working state was removed when the session ended; only a stream counter remains
    nothing = await api.post(f"/interview/sessions/{sid}/mock/next")
    assert nothing["question"] is None and nothing["status"] == "ended"
    evidence_note(clock="wall (real sixty minutes)" if SOAK_REAL else "reported speaking time (the test did not sleep)",
                  session_minutes=round(last["elapsed_s"] / 60.0, 1), wall_seconds=round(wall_s, 1), turns=turns, questions=len(asked), probes=probes,
                  rss_start_mb=round(rss0 / 2**20, 1), rss_end_mb=round(rss1 / 2**20, 1), rss_growth_mb=round(rss_growth_mb, 1),
                  python_heap_growth_mb=round(heap_growth_mb, 2), rss_samples=samples, redis_session_state_peak_bytes=redis_peak,
                  process="the API runs in the test process (in-process ASGI), so this is the memory of the API code plus the test runner",
                  hardware=(await api.get(f"/interview/sessions/{sid}"))["latency"]["measured_on"])
