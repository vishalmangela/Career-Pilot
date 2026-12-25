"""The background worker: activities (always run) and the Temporal workflows (run when the project's
Temporal dev server is reachable on its reserved port; otherwise skipped with the reason recorded).

Evidence label: ``local`` - a real Temporal server from this project's compose file, no external service.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid

import pytest
from cp_api import models as m
from cp_api.db import session_scope
from cp_worker import activities, main, workflows
from sqlalchemy import func, select

from tests import helpers as h

pytestmark = [pytest.mark.evidence("local")]

TEMPORAL = "127.0.0.1:4133"
NAMESPACE = "careerpilot"


async def pending(tenant_id) -> int:
    async with session_scope() as db:
        return int((await db.execute(select(func.count()).select_from(m.Outbox).where(
            m.Outbox.tenant_id == uuid.UUID(str(tenant_id)), m.Outbox.status == "pending"))).scalar_one())


async def deliveries(tenant_id) -> dict[str, int]:
    """How many times each (consumer, event) pair was processed for this tenant's events."""
    async with session_scope() as db:
        ids = [r for (r,) in (await db.execute(select(m.Outbox.id).where(m.Outbox.tenant_id == uuid.UUID(str(tenant_id))))).all()]
        rows = (await db.execute(select(m.ProcessedEvent.consumer, m.ProcessedEvent.event_id).where(
            m.ProcessedEvent.event_id.in_(ids)))).all() if ids else []
    out: dict[str, int] = {}
    for consumer, event_id in rows:
        out[f"{consumer}:{event_id}"] = out.get(f"{consumer}:{event_id}", 0) + 1
    return out


async def wait_for(check, *, within: float = 240.0, every: float = 0.5):  # the outbox is shared with every other test's leftovers
    deadline = asyncio.get_event_loop().time() + within
    while True:
        value = await check()
        if value:
            return value
        if asyncio.get_event_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(every)


async def test_activities_deliver_events_once_and_report_counts_only(api, anon):
    await h.onboard(api)
    await h.import_roles(api, [{"title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai, India"}])
    assert await pending(api.tenant_id) > 0
    for _ in range(40):  # the queue is shared with other tests' tenants; keep delivering until ours is empty
        result = await activities.dispatch_outbox(200)
        assert set(result) <= {"dispatched", "retry", "dead", "gone", "coalesced"} and all(isinstance(v, int) for v in result.values())
        if await pending(api.tenant_id) == 0:
            break
    assert await pending(api.tenant_id) == 0
    first = await deliveries(api.tenant_id)
    assert first and set(first.values()) == {1}
    await activities.dispatch_outbox(200)  # running it again repeats nothing
    assert await deliveries(api.tenant_id) == first

    with pytest.raises(ValueError, match="unknown maintenance task"):
        await activities.run_maintenance(["drop_everything"])

    # the readiness report says who is doing the background work
    ready = (await anon.http.get("/readyz")).json()
    assert ready["status"] == "ready" and ready["checks"]["worker"] in ("not_seen", "standalone", "temporal")
    await activities.heartbeat("standalone")
    assert (await anon.http.get("/readyz")).json()["checks"]["worker"] == "standalone"


@pytest.fixture
async def temporal():
    from temporalio.api.workflowservice.v1 import GetSystemInfoRequest
    from temporalio.client import Client

    try:
        client = await asyncio.wait_for(Client.connect(TEMPORAL, namespace=NAMESPACE), timeout=8)
        await asyncio.wait_for(client.workflow_service.get_system_info(GetSystemInfoRequest()), timeout=8)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"Temporal dev server is not reachable at {TEMPORAL} ({type(e).__name__}); start it with "
                    "`docker compose -p careerpilot-dev -f infrastructure/docker/compose.dev.yml --profile temporal up -d temporal`")
    return client


@pytest.mark.temporal
async def test_temporal_dispatcher_survives_a_worker_restart_without_duplicate_delivery(api, temporal, evidence_note):
    queue = f"cp-test-{uuid.uuid4().hex[:10]}"
    wid = f"cp-test-dispatcher-{uuid.uuid4().hex[:10]}"
    params = workflows.DispatchParams(batch=200, idle_seconds=0.3, calls_per_run=12)  # small, so continue-as-new is exercised
    await h.onboard(api)

    before = set(await deliveries(api.tenant_id))  # delivered inline during onboarding, before any worker ran
    handle = await main.ensure_dispatcher(temporal, queue, workflow_id=wid, params=params)
    again = await main.ensure_dispatcher(temporal, queue, workflow_id=wid, params=params)
    assert again.result_run_id == handle.result_run_id  # a second start joins the running dispatcher

    try:
        # ---- worker 1 delivers the first events
        async with main.build_worker(temporal, queue):
            await h.import_roles(api, [{"title": "VP Cloud", "employer": "Harbourline Technologies", "location": "Mumbai, India"}])
            await wait_for(lambda: _empty(api.tenant_id))
            first = await deliveries(api.tenant_id)
            assert first and set(first.values()) == {1}
            n_first = len({k.split(":", 1)[1] for k in first if k not in before})
            assert n_first >= 1

            async def counted() -> bool:  # the workflow adds a batch to its total when the activity returns
                st = await temporal.get_workflow_handle(wid).query(workflows.OutboxDispatcher.stats)
                return st["delivered_total"] >= n_first

            await wait_for(counted)
            stats = await temporal.get_workflow_handle(wid).query(workflows.OutboxDispatcher.stats)
            assert stats["stopping"] is False

        # ---- the worker is gone: events queue up, nothing is lost
        await h.import_roles(api, [{"title": "Cloud Operations Head", "employer": "Corvane Digital", "location": "Pune, India"}])
        queued = await pending(api.tenant_id)
        assert queued > 0
        await asyncio.sleep(1.5)
        assert await pending(api.tenant_id) == queued  # no worker, no delivery

        # ---- worker 2 picks the same workflow up where it was
        async with main.build_worker(temporal, queue):
            await wait_for(lambda: _empty(api.tenant_id))
            after = await deliveries(api.tenant_id)
            assert len(after) > len(first) and set(after.values()) == {1}  # every (consumer, event) exactly once
            assert {k: v for k, v in after.items() if k in first} == first
            desc = await temporal.get_workflow_handle(wid).describe()
            assert desc.status is not None and desc.status.name == "RUNNING"
            runs = [w async for w in temporal.list_workflows(f'WorkflowId = "{wid}"')]
            await temporal.get_workflow_handle(wid).signal(workflows.OutboxDispatcher.stop)
            final = await asyncio.wait_for(temporal.get_workflow_handle(wid).result(), timeout=240)
            by_worker = {k.split(":", 1)[1] for k in after if k not in before}
            assert final["stopping"] is True and final["delivered_total"] >= len(by_worker)
        evidence_note(events_delivered=len(by_worker), consumer_deliveries=len(after) - len(before),
                      duplicate_deliveries=0, workflow_runs_seen=len(runs), server=TEMPORAL)
    finally:
        with contextlib.suppress(Exception):
            await temporal.get_workflow_handle(wid).terminate(reason="test cleanup")


async def _empty(tenant_id) -> bool:
    return await pending(tenant_id) == 0


@pytest.mark.temporal
async def test_temporal_schedules_are_created_once_and_run_maintenance(api, temporal, evidence_note):
    queue = f"cp-test-{uuid.uuid4().hex[:10]}"
    prefix = f"cp-test-{uuid.uuid4().hex[:8]}-"
    # the test database holds the users of every earlier test; one cheap task per pass keeps this about scheduling
    made = await main.ensure_schedules(temporal, queue, prefix=prefix, only_tasks=["reminders", "retention"])
    try:
        assert made == [f"{prefix}careerpilot-maintenance", f"{prefix}careerpilot-retention"]
        assert await main.ensure_schedules(temporal, queue, prefix=prefix, only_tasks=["reminders", "retention"]) == []  # existing ones are left alone
        sched = temporal.get_schedule_handle(made[0])
        desc = await sched.describe()
        assert desc.schedule.spec.intervals[0].every.total_seconds() == 60
        assert desc.schedule.policy.overlap.name == "SKIP"
        async with main.build_worker(temporal, queue):
            await sched.trigger()

            async def ran():
                d = await sched.describe()
                return d.info.recent_actions or None

            actions = await wait_for(ran, within=60)
            run = temporal.get_workflow_handle(actions[-1].action.workflow_id, run_id=actions[-1].action.first_execution_run_id)
            result = await asyncio.wait_for(run.result(), timeout=240)
        assert result["users"] >= 1 and result["errors"] == 0
        assert not any(isinstance(v, str) for v in result.values())  # counts only in workflow history
        evidence_note(schedules=made, maintenance_users=result["users"], maintenance_errors=result["errors"])
    finally:
        for sid in made:
            with contextlib.suppress(Exception):
                await temporal.get_schedule_handle(sid).delete()
