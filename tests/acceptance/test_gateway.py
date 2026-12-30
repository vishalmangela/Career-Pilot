"""Acceptance tests 07-09: provider capabilities and connection checks, failover only to permitted
providers, and local-only mode.

The providers here are the sandbox's simulated providers (wire-format simulators served over HTTP on
the loopback interface). No request leaves the machine and no paid API is called: evidence is
``sandbox``. Nothing in this file shows that a real vendor accepts these requests.
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from cp_gateway.egress import EgressBlocked, EgressPolicy, blocked_events, guarded_client
from cp_gateway.router import BREAKERS

from tests import helpers
from tests.helpers import SANDBOX_CREDENTIAL, add_provider

REQUIRED_KINDS = {"openai", "anthropic", "gemini", "azure_openai", "bedrock", "vertex", "deepseek", "mistral", "groq",
                  "openrouter", "cohere", "ollama", "lmstudio", "vllm", "huggingface", "enterprise", "openai_compatible",
                  "rest"}
OPERATIONS = ("generate", "stream", "structured_output", "embeddings", "tool_calls", "model_discovery")


@pytest.fixture(autouse=True)
def _fresh_breakers():
    BREAKERS.reset()
    yield
    BREAKERS.reset()


@pytest.mark.acceptance(7)
@pytest.mark.evidence("sandbox")
async def test_07_provider_capabilities_and_connection_checks(api, sandbox, evidence_note):
    cat = await api.get("/providers/catalog")
    kinds = {k["kind"]: k for k in cat["kinds"]}
    assert REQUIRED_KINDS <= set(kinds), sorted(REQUIRED_KINDS - set(kinds))
    for k in kinds.values():
        assert set(OPERATIONS) <= set(k["capabilities"]), k["kind"]
        assert k["live_verified"] is False and k["verification"] == "mock"  # nothing is claimed as live
        assert k["docs"]
    assert kinds["anthropic"]["capabilities"]["embeddings"] is False  # capabilities differ per provider and are declared
    assert kinds["openai"]["capabilities"]["embeddings"] is True
    assert cat["model_calls"] == "sandbox"

    made = {}
    for slot, kind, privacy in (("p-openai", "openai", "public_cloud"), ("p-claude", "anthropic", "public_cloud"),
                                ("p-gemini", "gemini", "public_cloud"), ("p-cohere", "cohere", "public_cloud"),
                                ("p-rest", "rest", "private_cloud"), ("p-ollama", "ollama", "local")):
        made[slot] = await add_provider(api, sandbox, slot, kind=kind, privacy=privacy)
    checked = {}
    for slot, p in made.items():
        res = await api.post(f"/providers/{p['id']}/test")
        assert res["ok"] is True and res["status"] == "ok", (slot, res)
        assert res["evidence"] == "sandbox"  # also for the "local" one: it is a simulated local model, and labelled so
        assert res["capabilities"] == kinds[p["kind"]]["capabilities"]
        checked[slot] = {"via": res["via"], "evidence": res["evidence"], "latency_ms": res["latency_ms"]}
    assert len(await sandbox.llm_requests("p-openai")) == 1  # a connection check is a real round trip
    listed = {p["name"]: p for p in await api.get("/providers")}
    assert listed["p-openai"]["last_health"]["ok"] is True
    assert all(p["live_verified"] is False for p in listed.values())  # sandbox evidence never counts as live
    assert listed["built-in"]["capabilities"]["embeddings"] is True

    models = await api.get(f"/providers/{made['p-openai']['id']}/models")
    assert models["ok"] and {x["id"] for x in models["models"]} >= {"sim-chat-1"}

    # failing checks are reported as failures with a reason
    await sandbox.llm("p-openai", fault="auth")
    bad = await api.post(f"/providers/{made['p-openai']['id']}/test")
    assert bad["ok"] is False and bad["status"] == "failed" and bad["reason"] == "auth"
    await sandbox.llm("p-claude", fault="outage")
    bad = await api.post(f"/providers/{made['p-claude']['id']}/test")
    assert bad["ok"] is False and bad["reason"] == "unavailable"
    await sandbox.llm("p-gemini", fault="timeout", timeout_hold_s=8)
    bad = await api.post(f"/providers/{made['p-gemini']['id']}/test")
    assert bad["ok"] is False and bad["reason"] == "timeout"

    # a destination nobody approved is not contacted at all
    pending = await add_provider(api, sandbox, "p-unapproved", approve=False)
    res = await api.post(f"/providers/{pending['id']}/test")
    assert res == {**res, "ok": False, "status": "not_attempted", "reason": "destination_not_approved"}
    assert await sandbox.llm_requests("p-unapproved") == []

    # a real vendor endpoint is configurable, but this environment never calls it
    ref = await api.call("PUT", "/secrets", json={"name": "vendor-key", "value": SANDBOX_CREDENTIAL})
    real = await api.post("/providers", {"name": "vendor", "kind": "openai", "model": "any", "secret_ref_id": ref["id"],
                                         "enabled": True})
    assert real["effective_endpoint"] == "https://api.openai.com/v1" and real["evidence"] == "live"
    real = await api.post(f"/providers/{real['id']}/destination", {"approved": True})
    res = await api.post(f"/providers/{real['id']}/test")
    assert res["status"] == "not_attempted" and res["reason"] == "paid_calls_disabled" and res["ok"] is False

    # credentials are references: no response carries the secret, the simulated provider received it in a header
    dump = json.dumps([await api.get("/providers"), await api.get("/secrets"), cat, checked])
    assert SANDBOX_CREDENTIAL not in dump
    sent = (await sandbox.llm_requests("p-cohere"))[0]
    assert sent["headers"].get("authorization") == "[present]" and SANDBOX_CREDENTIAL not in json.dumps(sent)

    # unsafe configurations are refused
    base = {"name": "x", "kind": "openai", "model": "m"}
    for body, why in (({**base, "endpoint": "https://user:pw@api.example.com/v1"}, "credentials in the URL"),
                      ({**base, "endpoint": "http://api.example.com/v1"}, "plain http to a public host"),
                      ({**base, "endpoint": "https://10.1.2.3/v1"}, "private address for a cloud provider"),
                      ({**base, "extra": {"headers": {"x-api-key": "abc"}}}, "secret in extra"),
                      ({**base, "kind": "nope"}, "unknown kind"),
                      ({**base, "kind": "ollama", "privacy": "local", "endpoint": "https://93.184.216.34"}, "public address declared local")):
        r = await api.request("POST", "/providers", json=body)
        assert r.status_code == 422, (why, r.status_code, r.text[:200])
    evidence_note(kinds=len(kinds), connection_checks=checked,
                  caveat="simulated providers on the loopback interface; no vendor service was contacted")


@pytest.mark.acceptance(8)
@pytest.mark.evidence("sandbox")
async def test_08_failover_only_to_permitted_providers(api, sandbox, evidence_note):
    await add_provider(api, sandbox, "primary", quality_tier=3)
    await add_provider(api, sandbox, "unapproved", quality_tier=3, approve=False)  # healthy, but never approved
    await add_provider(api, sandbox, "backup", quality_tier=1)
    await add_provider(api, sandbox, "switched-off", quality_tier=3, enabled=False)

    ok = await api.post("/providers/generate", {"prompt": "Say hello."})
    assert ok["provider"] == "primary" and ok["text"] and ok["evidence"] == "sandbox"
    assert [a["provider"] for a in ok["attempts"]] == ["primary"]

    await sandbox.llm("primary", fault="outage")
    res = await api.post("/providers/generate", {"prompt": "Say hello."})
    assert res["provider"] == "backup"
    assert [(a["provider"], a["outcome"]) for a in res["attempts"]] == [("primary", "unavailable"), ("backup", "ok")]
    excluded = {e["provider"]: e["reason"] for e in res["excluded"]}
    assert excluded == {"unapproved": "destination_not_approved", "switched-off": "disabled",
                        "built-in": "no_generate"}  # the built-in engine only embeds; it never pretends to write
    assert await sandbox.llm_requests("unapproved") == []  # healthy and better ranked, still never contacted
    assert await sandbox.llm_requests("switched-off") == []

    # when every permitted provider fails the request fails; it does not spill over
    await sandbox.llm("backup", fault="rate_limit")
    r = await api.request("POST", "/providers/generate", json={"prompt": "Say hello."})
    assert r.status_code == 503 and r.json()["error"]["code"] == "all_failed", r.text[:300]
    tried = {a["provider"] for a in r.json()["error"]["detail"]["attempts"]}
    assert tried <= {"primary", "backup"} and await sandbox.llm_requests("unapproved") == []

    # sensitive material never goes to a public destination, even as a fallback
    await sandbox.llm("primary")
    await sandbox.llm("backup")
    BREAKERS.reset()
    await add_provider(api, sandbox, "private", privacy="private_cloud", quality_tier=1)
    before = len(await sandbox.llm_requests("primary")) + len(await sandbox.llm_requests("backup"))
    res = await api.post("/providers/generate", {"prompt": "Summarise my notice period.", "sensitive": True})
    assert res["provider"] == "private"
    assert {e["provider"]: e["reason"] for e in res["excluded"]}["primary"] == "sensitive_data_public_destination"
    await sandbox.llm("private", fault="outage")
    r = await api.request("POST", "/providers/generate", json={"prompt": "Summarise my notice period.", "sensitive": True})
    assert r.status_code == 503
    assert len(await sandbox.llm_requests("primary")) + len(await sandbox.llm_requests("backup")) == before
    await sandbox.llm("private")
    BREAKERS.reset()

    # a provider that has used its budget is skipped, and failover stays inside the permitted set
    primary = next(p for p in await api.get("/providers") if p["name"] == "primary")
    await api.patch(f"/providers/{primary['id']}", {"budget_daily": 0.0000001})
    res = await api.post("/providers/generate", {"prompt": "Say hello."})
    assert res["provider"] == "backup" and res["attempts"][0] == {**res["attempts"][0], "provider": "primary", "outcome": "budget"}
    budgets = {b["provider"]: b for b in await api.get("/costs/budgets")}
    assert budgets["primary"]["budget_daily"] == pytest.approx(1e-7) and budgets["primary"]["reserved"] == 0

    # repeated failures open the circuit: the provider is skipped without being called
    await api.patch(f"/providers/{primary['id']}", {"budget_daily": 5})
    await sandbox.llm("primary", fault="outage")
    for _ in range(3):
        await api.post("/providers/generate", {"prompt": "Say hello."})
    n = len(await sandbox.llm_requests("primary"))
    preview = await api.get("/providers/routing/preview?route=quality")
    assert {e["provider"]: e["reason"] for e in preview["excluded"]}["primary"] == "circuit_open"
    res = await api.post("/providers/generate", {"prompt": "Say hello."})
    assert res["provider"] == "backup" and len(await sandbox.llm_requests("primary")) == n

    # moving a provider to a new destination voids the earlier approval
    backup = next(p for p in await api.get("/providers") if p["name"] == "backup")
    moved = await api.patch(f"/providers/{backup['id']}", {"endpoint": sandbox.llm_url("elsewhere")})
    assert moved["data_destination_approved"] is False and moved["usable"] is False

    usage = await api.get("/costs/usage?days=1")
    by = {r["provider_name"]: r for r in usage["by_provider"]}
    assert by["primary"]["failed"] >= 4 and by["backup"]["calls"] >= 4 and "unapproved" not in by
    assert usage["cost_basis"].startswith("estimate")
    evidence_note(usage_rows=usage["sample_size"], routing="quality order primary > backup; unapproved and disabled excluded")


@pytest.mark.acceptance(9)
@pytest.mark.evidence("sandbox")
async def test_09_local_only_blocks_cloud_requests(api, sandbox, evidence_note):
    cloud = await add_provider(api, sandbox, "cloud", quality_tier=3)
    assert (await api.post("/providers/generate", {"prompt": "Say hello."}))["provider"] == "cloud"
    before = len(await sandbox.llm_requests("cloud"))

    acct = await api.patch("/account", {"local_only": True})
    assert acct["local_only"] is True and acct["effective_local_only"] is True

    # with only a cloud provider configured nothing is sent and the caller is told why
    r = await api.request("POST", "/providers/generate", json={"prompt": "Say hello."})
    assert r.status_code == 409 and r.json()["error"]["code"] == "local_only", r.text[:300]
    res = await api.post(f"/providers/{cloud['id']}/test")
    assert res["status"] == "not_attempted" and res["reason"] == "local_only"
    r = await api.request("POST", "/providers/compare", json={"prompt": "Say hello.", "providers": ["cloud"]})
    assert r.status_code == 200 and r.json()["results"] == [{"provider": "cloud", "status": "excluded", "reason": "local_only"}]
    preview = await api.get("/providers/routing/preview")
    assert preview["local_only"] is True and preview["order"] == []
    assert {e["provider"]: e["reason"] for e in preview["excluded"]}["cloud"] == "local_only"
    assert len(await sandbox.llm_requests("cloud")) == before

    # a local model keeps working, and the cloud provider is still never contacted
    await add_provider(api, sandbox, "on-device", kind="ollama", privacy="local")
    res = await api.post("/providers/generate", {"prompt": "Say hello."})
    assert res["provider"] == "on-device" and res["evidence"] == "sandbox"  # simulated local model
    emb = await api.get("/providers/routing/preview?need=embeddings&route=privacy")
    assert [p["provider"] for p in emb["order"]][0] in ("on-device", "built-in")
    assert len(await sandbox.llm_requests("cloud")) == before

    # other network boundaries follow the same switch
    r = await api.request("POST", "/mail/oauth/start", json={"provider": "gmail", "address": "someone@example.com"})
    assert r.status_code == 409, r.text[:200]

    # the egress boundary itself: a public address is refused before any request is made, whatever the caller does
    blocked_events(clear=True)
    policy = EgressPolicy(local_only=True, purpose="test-09", resolver=lambda host: ["93.184.216.34"])
    seen: list[httpx.Request] = []
    client = guarded_client(policy, inner=httpx.MockTransport(lambda req: seen.append(req) or httpx.Response(200)))
    with pytest.raises(EgressBlocked):
        await client.get("https://api.vendor.example/v1/models")
    await client.aclose()
    assert seen == [] and any(e["host"] == "api.vendor.example" and e["reason"] == "local_only" for e in blocked_events())

    # a "local" provider that really points at a public address is refused as well
    policy = EgressPolicy(allow_private=True, require_local=True, purpose="test-09", resolver=lambda host: ["93.184.216.34"])
    client = guarded_client(policy, inner=httpx.MockTransport(lambda req: seen.append(req) or httpx.Response(200)))
    with pytest.raises(EgressBlocked):
        await client.post("https://pretend-local.example/api/chat", json={})
    await client.aclose()
    assert seen == []

    # switching local-only off is an administrator's decision and is audited
    await api.patch("/account", {"local_only": False})
    assert (await api.post("/providers/generate", {"prompt": "Say hello.", "provider": "cloud"}))["provider"] == "cloud"
    actions = [e["action"] for e in await api.get("/audit?action=account.updated")]
    assert len(actions) == 2
    evidence_note(cloud_requests_while_local_only=0, boundary="router exclusion and egress refusal both asserted")


@pytest.mark.evidence("sandbox")
async def test_provider_settings_are_tenant_scoped_and_role_checked(api, make_user, sandbox):
    """Supports tests 07 and 21: another tenant cannot see, test or pin this tenant's providers."""
    mine = await add_provider(api, sandbox, "mine")
    other = await make_user()
    assert [p["name"] for p in await other.get("/providers")] == ["built-in"]
    for method, path, body in (("POST", f"/providers/{mine['id']}/test", None), ("PATCH", f"/providers/{mine['id']}", {"enabled": False}),
                               ("DELETE", f"/providers/{mine['id']}", None), ("GET", f"/providers/{mine['id']}/models", None),
                               ("POST", f"/providers/{mine['id']}/destination", {"approved": True})):
        r = await other.request(method, path, json=body)
        assert r.status_code == 404, (method, path, r.status_code)
    r = await other.request("PATCH", "/agents/cover_letters", json={"provider_id": mine["id"]})
    assert r.status_code == 422
    r = await other.request("POST", "/providers", json={"name": "x", "kind": "openai", "model": "m", "secret_ref_id": mine["secret_ref_id"]})
    assert r.status_code == 422  # a secret reference of another tenant cannot be attached
    assert helpers.SANDBOX_CREDENTIAL not in str(await other.get("/providers"))


async def test_personal_data_reaches_a_public_service_only_after_its_own_approval(api, sandbox):
    p = await add_provider(api, sandbox, "primary")
    ask = {"prompt": "Summarise my notice period.", "sensitive": True}
    where = f"/providers/{p['id']}"
    assert (await api.request("POST", "/providers/generate", json=ask)).status_code == 503  # approved, but not for this
    # the decision cannot be slipped in through the settings
    assert (await api.request("PATCH", where, json={"extra": {"sensitive_approved": True}})).status_code == 422
    assert (await api.post(f"{where}/destination", {"approved": True, "sensitive": True}))["sensitive_approved"] is True
    assert (await api.post("/providers/generate", ask))["provider"] == "primary"
    # another region is another destination: both approvals end
    assert (await api.patch(where, {"region": "elsewhere"}))["sensitive_approved"] is False
    assert (await api.post(f"{where}/destination", {"approved": True}))["sensitive_approved"] is False
    assert (await api.request("POST", "/providers/generate", json=ask)).status_code == 503


async def test_among_equally_ranked_providers_the_first_added_wins(api, sandbox):
    from datetime import timedelta

    from cp_api.db import session_scope
    from cp_api.models import Provider

    await add_provider(api, sandbox, "one")
    two = await add_provider(api, sandbox, "two")
    # both ways round, so that no storage order can satisfy it by chance
    for days, winner in ((-1, "two"), (2, "one")):
        async with session_scope() as db:
            row = await db.get(Provider, uuid.UUID(two["id"]))
            row.created_at += timedelta(days=days)
        assert (await api.get("/providers/routing/preview?route=quality"))["order"][0]["provider"] == winner
