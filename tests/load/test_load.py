"""Load: many candidates using the API at once.

What this measures: the API process of this repository, in-process (no network hop, no reverse proxy), against
the PostgreSQL and Redis of the development compose project, on the machine named in the evidence. It is a
regression guard for correctness under concurrency (no errors, no cross-talk between accounts) with latency
percentiles recorded next to it. It is not a capacity figure for a production deployment: that needs the
deployed stack and a load generator outside the process.
"""

from __future__ import annotations

import asyncio
import os
import platform
import time
from typing import Any

import pytest

from tests import helpers as h

USERS = int(os.environ.get("CP_LOAD_USERS", "12"))
ROUNDS = int(os.environ.get("CP_LOAD_ROUNDS", "6"))

READS = ["/jobs", "/applications", "/profile/facts", "/analytics/overview", "/notifications", "/approvals", "/studio/resumes"]
QUESTIONS = ["How do you design Azure high availability across two regions?", "How do you run a major incident bridge?",
             "How do you control cloud cost across subscriptions?", "What is your RPO and RTO for a tier one workload?"]


def pct(values: list[float], p: float) -> float:
    v = sorted(values)
    i = (len(v) - 1) * p
    lo, hi = int(i), min(int(i) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (i - lo), 1)


@pytest.mark.slow
@pytest.mark.evidence("local")
@pytest.mark.timeout(900)
async def test_concurrent_candidates_get_correct_answers_and_only_their_own_data(make_user, evidence_note):
    # ---- set up: every virtual user is its own account with its own profile, job and application
    users: list[dict[str, Any]] = []
    for i in range(USERS):
        u = await make_user()
        await h.onboard(u)
        job = await h.import_jd(u, h.role_jd("Cloud Operations Head", f"Loadwick {i:02d} Systems", "Mumbai, India"))
        app = await h.select(u, job["id"])
        sess = await u.post(f"/applications/{app['id']}/interview/sessions", {"mode": "typed"})
        users.append({"api": u, "job": job["id"], "app": app["id"], "session": sess["id"], "employer": f"Loadwick {i:02d} Systems"})

    timings: dict[str, list[float]] = {"read": [], "answer": [], "score": []}
    failures: list[tuple[str, int, str]] = []
    leaks: list[str] = []

    async def one(u: dict[str, Any], n: int) -> None:
        api = u["api"]
        for r in range(ROUNDS):
            path = READS[(n + r) % len(READS)]
            t0 = time.perf_counter()
            resp = await api.request("GET", path)
            timings["read"].append((time.perf_counter() - t0) * 1000.0)
            if resp.status_code != 200:
                failures.append((path, resp.status_code, resp.text[:120]))
            elif "Loadwick" in resp.text and any(o["employer"] in resp.text for o in users if o is not u):
                leaks.append(path)
            t0 = time.perf_counter()
            resp = await api.request("POST", f"/interview/sessions/{u['session']}/answer", json={"text": QUESTIONS[(n + r) % len(QUESTIONS)]})
            timings["answer"].append((time.perf_counter() - t0) * 1000.0)
            if resp.status_code != 200:
                failures.append(("answer", resp.status_code, resp.text[:120]))
            elif resp.json()["application_id"] != u["app"]:
                leaks.append("answer")
            t0 = time.perf_counter()
            resp = await api.request("POST", f"/jobs/{u['job']}/score")
            timings["score"].append((time.perf_counter() - t0) * 1000.0)
            if resp.status_code != 200:
                failures.append(("score", resp.status_code, resp.text[:120]))
            elif resp.json()["id"] != u["job"]:
                leaks.append("score")

    t0 = time.perf_counter()
    await asyncio.gather(*[one(u, n) for n, u in enumerate(users)])
    wall = time.perf_counter() - t0
    total = sum(len(v) for v in timings.values())

    assert total == USERS * ROUNDS * 3
    assert failures == [], failures[:5]
    assert leaks == [], leaks[:5]
    # every account still sees exactly its own job and application
    for u in users:
        jobs = await u["api"].get("/jobs")
        items = jobs["items"] if isinstance(jobs, dict) else jobs
        assert [j["id"] for j in items] == [u["job"]] and [a["id"] for a in await u["api"].get("/applications")] == [u["app"]]
    summary = {k: {"n": len(v), "p50": pct(v, 0.50), "p95": pct(v, 0.95), "p99": pct(v, 0.99), "max": round(max(v), 1)} for k, v in timings.items()}
    # a generous ceiling: this host shares its database VM with other workloads, so this guards against collapse, not slowness
    assert summary["answer"]["p95"] < 20_000 and summary["read"]["p95"] < 20_000, summary
    evidence_note(virtual_users=USERS, rounds=ROUNDS, requests=total, errors=0, cross_account_leaks=0, wall_seconds=round(wall, 1),
                  requests_per_second=round(total / wall, 1), latency_ms=summary, transport="in-process ASGI; PostgreSQL and Redis over forwarded ports",
                  hardware={"os": platform.platform(), "machine": platform.machine(), "logical_cpus": os.cpu_count()},
                  note="regression guard under concurrency, not a production capacity figure")
