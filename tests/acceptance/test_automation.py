"""Acceptance tests 19, 20 and 27: the 8 AM policy, scheduling with daily caps and the emergency stop,
and recovery of an interrupted run without duplicate effects.

Jobs are synthetic postings imported through the API; mail goes to the sandbox mail sink; submissions go
to the sandbox ATS. Evidence label: ``sandbox``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from cp_api.core import Ctx
from cp_api.db import session_scope
from cp_api.domain import automation, mail
from cp_policies.automation import EIGHT_AM_INSTRUCTION

from tests import helpers as h

pytestmark = [pytest.mark.evidence("sandbox")]
IST = ZoneInfo("Asia/Kolkata")

ROLES = [
    {"key": "mumbai", "title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai, India", "days_old": 2},
    {"key": "pune_old", "title": "Cloud Delivery Head", "employer": "Corvane Digital", "location": "Pune, India", "days_old": 10},
    {"key": "remote", "title": "Cloud Operations Head", "employer": "Quillfield Labs", "location": "Remote (India)", "days_old": 1},
    {"key": "bengaluru", "title": "VP Cloud", "employer": "Tessaract Systems", "location": "Bengaluru, India", "days_old": 1},
    {"key": "other_title", "title": "Java Developer", "employer": "Brindle Software", "location": "Mumbai, India", "days_old": 1},
    {"key": "weak", "title": "Cloud Operations Head", "employer": "Ostrava Research", "location": "Mumbai, India", "days_old": 1,
     "strong": False},
]


async def _user_ctx(api, db, **kw) -> Ctx:
    return Ctx(db=db, tenant_id=api.tenant_id, user_id=api.user_id, role="owner", actor_type="worker", actor_id="test-scheduler", **kw)


async def _preset(api, key: str) -> dict:
    return next(p for p in (await api.get("/policies"))["policies"] if p["preset_key"] == key)


@pytest.mark.acceptance(19)
async def test_19_compile_and_simulate_the_8am_policy(api, sandbox, evidence_note):
    await h.onboard(api)
    jobs = await h.import_roles(api, ROLES)
    scores = {k: j["score"]["score"] for k, j in jobs.items()}

    out = await api.post("/policies/compile", {"instruction": EIGHT_AM_INSTRUCTION})
    d = out["definition"]
    assert d["trigger"] == {"type": "schedule", "schedule": {"kind": "daily", "every_hours": None, "at": "08:00",
                                                           "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                                                           "timezone": "Asia/Kolkata"}}
    assert d["search"]["roles"] == ["Cloud Operations Head", "Cloud Delivery Head", "VP Cloud"]
    assert d["search"]["locations"] == ["mumbai", "pune"] and d["search"]["remote_countries"] == ["india"]
    assert d["search"]["max_posting_age_days"] == 7
    branch = d["branches"][0]
    assert {"field": "score", "op": ">=", "value": 85.0} in branch["when"]
    assert [a["type"] for a in branch["actions"]] == ["prepare_resume", "prepare_cover_letter", "prepare_email", "request_approval"]
    # "for my approval": nothing is sent or submitted by the policy itself
    assert d["approvals"] == {"email": "always", "submission": "always"} and out["automatic_external_actions"] == []
    assert out["schedule"] == {"cron": "0 8 * * 1,2,3,4,5,6,0", "timezone": "Asia/Kolkata"}
    for iso in out["next_runs"]:
        local = datetime.fromisoformat(iso).astimezone(IST)
        assert (local.hour, local.minute) == (8, 0)
    assert {n["type"] for n in out["graph"]["nodes"]} >= {"trigger", "search", "branch", "action", "approval"}

    # the simulation names every record it would touch and why the others are left alone
    sim = out["simulation"]
    matched = {a["job_id"] for a in sim["affected"]}
    assert matched == {jobs["mumbai"]["id"], jobs["remote"]["id"]}, (scores, sim["excluded"])
    assert all(scores[k] >= 85 for k in ("mumbai", "remote")) and scores["weak"] < 85
    why = {e["job_id"]: " ".join(e["reasons"]) for e in sim["excluded"]}
    assert "more than 7 days ago" in why[jobs["pune_old"]["id"]]
    assert "outside the searched locations" in why[jobs["bengaluru"]["id"]]
    assert "does not match any searched role" in why[jobs["other_title"]["id"]]
    assert "no branch condition met" in why[jobs["weak"]["id"]]
    assert sim["jobs_considered"] == 6 and sim["jobs_matched"] == 2
    assert [p["action"] for p in sim["planned"] if p["job_id"] == jobs["mumbai"]["id"]] == [
        "prepare_resume", "prepare_cover_letter", "prepare_email", "request_approval"]
    assert sim["external_actions"] == []

    # the preset ships with the product, identical to the compiled instruction, and is disabled
    preset = await _preset(api, "morning_8am")
    assert preset["enabled"] is False and preset["next_run_at"] is None
    full = await api.get(f"/policies/{preset['id']}")
    assert full["current"]["source_text"] == EIGHT_AM_INSTRUCTION
    assert {k: v for k, v in full["current"]["definition"].items() if k != "name"} == {k: v for k, v in d.items() if k != "name"}
    default = await _preset(api, "default")
    assert default["enabled"] is True and default["schedule"]["every_hours"] == 4 and default["automatic_external_actions"] == []
    assert default["limits"]["max_applications_per_day"] == 10 and default["limits"]["max_emails_per_day"] == 10
    assert default["limits"]["followup_business_days"] == [5, 10] and default["limits"]["max_followups"] == 2

    # a dry run walks the same jobs and records what it would do
    dry = await api.post(f"/policies/{preset['id']}/dry-run")
    assert dry["dry_run"] is True and dry["status"] == "completed" and dry["jobs_done"] == 2
    assert {a["outcome"] for s in dry["steps"] for a in s["actions"]} == {"would_do"}

    # simulating and dry-running changed nothing
    assert await api.get("/applications") == []
    assert await api.get("/approvals") == []
    assert (await sandbox.stats())["applications"] == 0 and await sandbox.outbox() == []
    assert (await _preset(api, "morning_8am"))["enabled"] is False

    # an instruction the compiler does not fully understand is refused, never guessed
    r = await api.request("POST", "/policies/compile", json={"instruction": "Do something useful with my jobs every so often."})
    assert r.status_code == 422 and r.json()["error"]["code"] == "cannot_compile"
    # "send" without "without approval" still means approval
    cautious = await api.post("/policies/compile", {"instruction": EIGHT_AM_INSTRUCTION.replace(
        "prepare the resume, cover letter and email for my approval", "prepare the resume and send the email")})
    assert cautious["automatic_external_actions"] == [] and cautious["definition"]["approvals"]["email"] == "always"
    evidence_note(scores=scores, matched=sorted(matched), next_runs=out["next_runs"], excluded=len(sim["excluded"]))


# ----------------------------------------------------------------------------------------------- shared setup

OUTREACH_ROLES = [
    {"key": "a", "title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai, India"},
    {"key": "b", "title": "Cloud Operations Head", "employer": "Corvane Digital", "location": "Mumbai, India"},
    {"key": "c", "title": "Cloud Delivery Head", "employer": "Quillfield Labs", "location": "Mumbai, India"},
    {"key": "d", "title": "VP Cloud", "employer": "Tessaract Systems", "location": "Mumbai, India"},
]
CONTACTS = {"a": "talent@harbourline.example.com", "b": "hiring@corvane.example.com", "c": "careers@quillfield.example.com",
            "d": "recruiting@tessaract.example.com"}


def outreach_definition(name: str, *, emails_per_day: int) -> dict:
    """Typed definition, as the visual editor would send it: prepare, draft and send without a per-item
    approval. This is the explicit grant the candidate has to acknowledge before it can be enabled."""
    return {"name": name,
            "trigger": {"type": "schedule", "schedule": {"kind": "daily", "at": "08:00", "timezone": "Asia/Kolkata"}},
            "search": {"roles": ["VP Cloud", "Cloud Operations Head", "Cloud Delivery Head"], "locations": ["mumbai"],
                       "max_posting_age_days": 7},
            "branches": [{"name": "strong match", "when": [{"field": "score", "op": ">=", "value": 85}],
                          "actions": [{"type": "prepare_resume"}, {"type": "prepare_cover_letter"}, {"type": "prepare_email"},
                                      {"type": "send_email"}]}],
            "limits": {"max_emails_per_day": emails_per_day, "max_applications_per_day": 10},
            "approvals": {"email": "policy", "submission": "always"}}


async def outreach_setup(api) -> dict:
    await h.onboard(api)
    await h.mailbox(api)
    jobs = await h.import_roles(api, OUTREACH_ROLES)
    for key, role in zip(CONTACTS, OUTREACH_ROLES, strict=True):
        await h.recruiter(api, role["employer"], CONTACTS[key])
    assert all(j["score"]["score"] >= 85 for j in jobs.values()), {k: j["score"]["score"] for k, j in jobs.items()}
    return jobs


def recipients(outbox: list[dict]) -> list[str]:
    return sorted(a for msg in outbox for a in msg["to"])


@pytest.mark.acceptance(20)
async def test_20_schedule_daily_caps_and_emergency_stop(api, sandbox, app, evidence_note, monkeypatch):
    import asyncio

    import httpx

    await outreach_setup(api)
    pol = await api.post("/policies", {"definition": outreach_definition("Auto outreach", emails_per_day=2)})
    assert pol["enabled"] is False and pol["automatic_external_actions"] == ["send_email"]

    # ---- turning it on is a person's explicit, acknowledged decision
    r = await api.request("POST", f"/policies/{pol['id']}/enable", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "acknowledgement_required"
    sim = r.json()["error"]["detail"]["simulation"]
    assert len(sim["external_actions"]) == 4
    assert [p["blocked_by"] for p in sim["external_actions"]].count("daily e-mail cap reached") == 2  # cap is 2 a day
    token = (await api.post("/auth/tokens", {"label": "script", "kind": "api"}))["token"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver/api",
                                 headers={"authorization": f"Bearer {token}"}) as bot:
        r = await bot.post(f"/policies/{pol['id']}/enable", json={"acknowledge_external": True})
        assert r.status_code == 403, r.text  # a token cannot grant itself permission to send
    on = await api.post(f"/policies/{pol['id']}/enable", {"acknowledge_external": True})
    assert on["enabled"] is True and on["active_revision_no"] == 1

    # ---- schedule: next fire is the next 08:00 in Asia/Kolkata
    fire = datetime.fromisoformat(on["next_run_at"])
    local = fire.astimezone(IST)
    assert (local.hour, local.minute) == (8, 0) and timedelta(0) < fire - datetime.now(UTC) <= timedelta(hours=24)

    async def tick(now: datetime) -> dict:
        async with session_scope() as db:
            return await automation.run_due(await _user_ctx(api, db), now=now)

    async def runs() -> list[dict]:
        return await api.get(f"/policy-runs?policy_id={pol['id']}")

    await tick(fire - timedelta(minutes=1))
    assert await runs() == [] and await sandbox.outbox() == []  # not yet due: nothing ran
    await tick(fire + timedelta(seconds=5))
    first = await runs()
    assert len(first) == 1 and first[0]["trigger"] == "schedule" and first[0]["status"] == "completed"
    assert datetime.fromisoformat(first[0]["scheduled_for"]) == fire

    # ---- daily cap: four matches, two e-mails a day -> two sent, two held back
    run = await api.get(f"/policy-runs/{first[0]['id']}")
    sends = [a for s in run["steps"] for a in s["actions"] if a["action"] == "send_email"]
    assert [a["outcome"] for a in sends].count("done") == 2
    blocked = [a for a in sends if a["outcome"] == "blocked"]
    assert len(blocked) == 2 and {a["reason"] for a in blocked} == {"daily_cap"}
    sent = recipients(await sandbox.outbox())
    assert len(sent) == 2 and len(set(sent)) == 2 and set(sent) < set(CONTACTS.values())
    caps = (await api.get("/automation/status"))["caps"]
    assert caps["emails"] == {"used": 2, "limit": 2}

    # ---- the same fire time is never run twice; two workers on the next fire produce one run
    await tick(fire + timedelta(seconds=30))
    assert len(await runs()) == 1
    next_fire = datetime.fromisoformat((await api.get(f"/policies/{pol['id']}"))["next_run_at"])
    assert next_fire == fire + timedelta(days=1)
    await asyncio.gather(tick(next_fire + timedelta(seconds=1)), tick(next_fire + timedelta(seconds=1)))
    second = await runs()
    assert len(second) == 2 and len({r["scheduled_for"] for r in second}) == 2
    assert len(await sandbox.outbox()) == 2  # still capped (the cap counts the real calendar day)

    # ---- emergency stop: nothing starts, nothing is dispatched
    stop = await api.post("/account/emergency-stop", {"active": True, "reason": "acceptance test 20"})
    assert stop["emergency_stop"] is True
    await api.drain()
    assert (await tick(next_fire + timedelta(days=1, seconds=1)))["skipped"] == 1 and len(await runs()) == 2
    r = await api.request("POST", f"/policies/{pol['id']}/run")
    assert r.status_code == 409 and r.json()["error"]["code"] == "emergency_stop"
    assert len(await sandbox.outbox()) == 2
    released = await api.post("/account/emergency-stop", {"active": False})
    assert released["emergency_stop"] is False

    # ---- emergency stop during a run: the action in flight finishes, the next one never starts
    await api.put(f"/policies/{pol['id']}", {"definition": outreach_definition("Auto outreach", emails_per_day=10)})
    assert (await api.get(f"/policies/{pol['id']}"))["pending_activation"] is True  # an edit alone changes nothing
    assert (await api.post(f"/policies/{pol['id']}/enable", {"acknowledge_external": True}))["active_revision_no"] == 2
    real_act, state = automation._act, {"stopped": False}  # noqa: SLF001

    async def act_then_stop(ctx, action, *a, **kw):
        out = await real_act(ctx, action, *a, **kw)
        if action == "send_email" and out[0] == "done" and not state["stopped"]:
            state["stopped"] = True
            await ctx.db.commit()
            await api.post("/account/emergency-stop", {"active": True, "reason": "stop while a run is in flight"})
        return out

    monkeypatch.setattr(automation, "_act", act_then_stop)
    halted = await api.post(f"/policies/{pol['id']}/run")
    monkeypatch.setattr(automation, "_act", real_act)
    assert state["stopped"], halted["steps"]
    assert halted["status"] == "cancelled" and halted["error"] == "emergency stop", halted
    assert len(await sandbox.outbox()) == 3  # exactly one more went out before the stop took effect
    assert halted["jobs_done"] < halted["jobs_planned"] or any(s.get("halt") for s in halted["steps"])
    await api.drain()

    # ---- after release a cancelled run stays cancelled; a new run finishes the work without repeating any of it
    await api.post("/account/emergency-stop", {"active": False})
    async with session_scope() as db:
        assert await automation.recover_interrupted(await _user_ctx(api, db), datetime.now(UTC) + timedelta(hours=1)) == []
    final = await api.post(f"/policies/{pol['id']}/run")
    assert final["status"] == "completed"
    assert recipients(await sandbox.outbox()) == sorted(CONTACTS.values())  # four contacts, one message each
    hist = await api.get(f"/policies/{pol['id']}/history")
    actions = [e["action"] for e in hist["events"]]
    assert actions.count("policy.enabled") == 2 and "policy.revised" in actions and "policy.run_started" in actions
    assert [r["revision_no"] for r in hist["revisions"]] == [2, 1]
    evidence_note(first_fire=fire.isoformat(), next_fire=next_fire.isoformat(), emails_cap=2, sent_after_first_run=2,
                  sent_before_stop_took_effect=1, sent_total=4, runs=len(await runs()))


@pytest.mark.acceptance(27)
async def test_27_recover_interrupted_run_without_duplicate_effects(api, sandbox, evidence_note, monkeypatch):
    jobs = await outreach_setup(api)
    pol = await api.post("/policies", {"definition": outreach_definition("Auto outreach", emails_per_day=10)})
    await api.post(f"/policies/{pol['id']}/enable", {"acknowledge_external": True})

    class WorkerKilled(BaseException):
        """Stands in for the process dying: nothing after the last commit survives."""

    real_act, seen = automation._act, {"sends": 0, "killed": False}  # noqa: SLF001

    async def act_then_die(ctx, action, *a, **kw):
        out = await real_act(ctx, action, *a, **kw)
        if action == "send_email" and out[0] == "done":
            seen["sends"] += 1
            if seen["sends"] == 3 and not seen["killed"]:
                seen["killed"] = True
                raise WorkerKilled  # the third message has left; its step was never recorded
        return out

    monkeypatch.setattr(automation, "_act", act_then_die)
    with pytest.raises(WorkerKilled):
        async with session_scope() as db:  # the worker process that dies half-way through the run
            await automation.run_now(await _user_ctx(api, db), uuid.UUID(pol["id"]))
    monkeypatch.setattr(automation, "_act", real_act)

    before = recipients(await sandbox.outbox())
    assert len(before) == 3 and len(set(before)) == 3
    stuck = (await api.get(f"/policy-runs?policy_id={pol['id']}"))[0]
    assert stuck["status"] == "running" and stuck["jobs_done"] == 2 and stuck["jobs_planned"] == 4

    async def recover(now: datetime) -> list[dict]:
        async with session_scope() as db:
            return await automation.recover_interrupted(await _user_ctx(api, db), now)

    # while the lease is live another worker may still own the run: nobody else touches it
    assert await recover(datetime.now(UTC)) == []
    assert (await api.get(f"/policy-runs/{stuck['id']}"))["status"] == "running"

    # after the lease the scheduler resumes it from the recorded steps
    resumed = await recover(datetime.now(UTC) + timedelta(seconds=automation.LEASE_S + 5))
    assert len(resumed) == 1 and resumed[0]["id"] == stuck["id"]
    assert resumed[0]["status"] == "completed" and resumed[0]["resumed"] == 1 and resumed[0]["jobs_done"] == 4

    # no duplicate effects anywhere
    after = recipients(await sandbox.outbox())
    assert after == sorted(CONTACTS.values()), after  # four contacts, exactly one message each
    applications = await api.get("/applications")
    assert len(applications) == 4 and len({a["job_id"] for a in applications}) == 4
    for a in applications:
        detail = await api.get(f"/applications/{a['id']}")
        assert detail["resume"]["revision"]["revision_no"] == 1 and detail["cover_letter"]["revision"]["revision_no"] == 1
    third, fourth = resumed[0]["steps"][2], resumed[0]["steps"][3]
    # the third message left just before the crash and the crash lost the record of it. The resumed run finds
    # the message still marked "sending" and does not send it again ...
    assert [(a["action"], a["outcome"]) for a in third["actions"]] == [
        ("prepare_resume", "already_done"), ("prepare_cover_letter", "already_done"), ("prepare_email", "already_done"),
        ("send_email", "done")]
    assert third["actions"][-1]["detail"] == "the application e-mail is sending"
    # the fourth job had not been started: it is done in full, once
    assert [(a["action"], a["outcome"]) for a in fourth["actions"]] == [
        ("prepare_resume", "done"), ("prepare_cover_letter", "done"), ("prepare_email", "done"), ("send_email", "done")]
    assert fourth["actions"][-1]["detail"]["state"] == "sent"

    # ... and reconciliation asks the mail service by idempotency key what really happened, without re-sending
    async with session_scope() as db:
        settled = await mail.reconcile_due_mail(await _user_ctx(api, db), stale_after_s=0)
    assert [(x["state"], x["detail"]) for x in settled] == [("sent", "confirmed by reconciliation")]
    assert recipients(await sandbox.outbox()) == sorted(CONTACTS.values())
    assert set((await sandbox.stats())["mail_deliveries"].values()) == {1}  # the mail service saw each message exactly once
    assert {a["status"] for a in await api.get("/applications")} == {"submitted"}

    # recovering again, or the next scheduler tick, changes nothing
    assert await recover(datetime.now(UTC) + timedelta(hours=2)) == []
    again = await api.post(f"/policies/{pol['id']}/run")
    assert again["status"] == "completed"
    assert again["steps"] == [] and again["jobs_planned"] == 0  # every application has gone out: nothing left in scope
    assert recipients(await sandbox.outbox()) == sorted(CONTACTS.values())
    await api.drain()
    await api.drain()  # event redelivery is idempotent too
    assert len(await api.get("/applications")) == 4
    evidence_note(sent_before_crash=3, sent_after_recovery=4, duplicates=0, resumed_runs=1, jobs=len(jobs))

