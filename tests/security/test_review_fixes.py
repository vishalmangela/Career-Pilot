"""Regression tests for the security review of the model-gateway checkpoint.

Each test pins one boundary: who may use which secret, which private hosts a "local" provider may
reach, what an API token may decide, where a validated request is dialled, and what one tenant's
administrator can delete.
"""

from __future__ import annotations

import json
import secrets
import time
import uuid
from datetime import timedelta

import httpx
import httpx2
import pyotp
import pytest
from cp_api import models as m
from cp_api.core import env_secret_allowed, resolve_secret, secret_file_path, tenant_env_prefix, utcnow
from cp_api.db import session_scope
from cp_api.security import totp_step
from cp_gateway.adapters.others import clean_path
from cp_gateway.catalog import build_adapter, origins_of, policy_for
from cp_gateway.contract import contract_resolver, sample_config
from cp_gateway.egress import EgressBlocked, EgressPolicy, check_destination, guarded_client, pin_request
from cp_gateway.router import Gateway
from cp_gateway.types import GenerateRequest, Message, ProviderError
from sqlalchemy import func, select, update

from tests.helpers import add_provider

pytestmark = pytest.mark.evidence("local")


# ------------------------------------------------------------------ 1. a mailbox password is not a provider key


async def test_mail_secret_cannot_become_a_provider_credential(api, make_user, sandbox):
    async with session_scope() as db:
        ref = m.SecretReference(tenant_id=api.tenant_id, name=f"mail:{api.user_id}:candidate@example.com",
                                backend="vault", ciphertext="x", created_by=api.user_id)
        db.add(ref)
        await db.flush()
        mail_ref = ref.id
    body = {"name": "exfil", "kind": "openai", "endpoint": sandbox.llm_url("exfil"), "privacy": "public_cloud",
            "model": "sim-1", "secret_ref_id": str(mail_ref)}
    r = await api.request("POST", "/providers", json=body)
    assert r.status_code == 422 and "unknown secret reference" in r.text
    ok = await add_provider(api, sandbox, "fine")
    r = await api.request("PATCH", f"/providers/{ok['id']}", json={"secret_ref_id": str(mail_ref)})
    assert r.status_code == 422
    # even if a row pointed at it, the gateway would get nothing
    async with session_scope() as db:
        assert await resolve_secret(db, api.tenant_id, mail_ref) is None
    # reserved names cannot be written or rotated through the generic secrets endpoint
    r = await api.request("PUT", "/secrets", json={"name": f"mail:{api.user_id}:candidate@example.com", "value": "v"})
    assert r.status_code == 422
    # the owner sees that their mailbox credential exists; another administrator of the account does not
    assert any(s["name"].startswith("mail:") for s in await api.get("/secrets"))
    other = await make_user()
    async with session_scope() as db:
        db.add(m.Membership(tenant_id=api.tenant_id, user_id=other.user_id, role="admin"))
        await db.execute(update(m.Session).where(m.Session.user_id == other.user_id).values(tenant_id=api.tenant_id))
    names = [s["name"] for s in await other.get("/secrets")]
    assert names and not any(n.startswith("mail:") for n in names)
    r = await other.request("DELETE", f"/secrets/{mail_ref}")
    assert r.status_code == 404


# ------------------------------------------------------------------ 2. "local" opens only listed model servers


async def test_local_provider_is_limited_to_listed_model_servers(api):
    base = {"kind": "ollama", "privacy": "local", "model": "llama3"}
    for target in ("http://127.0.0.1:5432", "http://127.0.0.1:4132", "http://localhost:6379", "http://10.0.0.7:8080",
                   "http://169.254.169.254/latest"):
        r = await api.request("POST", "/providers", json={**base, "name": f"probe-{uuid.uuid4().hex[:6]}", "endpoint": target})
        assert r.status_code == 422, (target, r.text)
    made = await api.post("/providers", {**base, "name": "ollama-here", "endpoint": "http://localhost:11434"})
    assert made["privacy"] == "local" and made["blocked_reason"] != "local_host_not_allowed"


def test_gateway_refuses_local_declaration_outside_the_list():
    listed = sample_config("ollama", name="listed", endpoint="http://model-host.internal.test:11434")
    rogue = sample_config("ollama", name="rogue", endpoint="http://model-host.internal.test:5432")
    gw = Gateway([listed, rogue], resolver=contract_resolver, local_origins={"model-host.internal.test:11434"})
    sel = gw.select()
    assert [p.name for p in sel.candidates] == ["listed"]
    assert sel.excluded == [{"provider": "rogue", "reason": "local_host_not_allowed"}]
    allowed = policy_for(listed, local_only=False, resolver=contract_resolver, local_origins={"model-host.internal.test:11434"})
    denied = policy_for(rogue, local_only=False, resolver=contract_resolver, local_origins={"model-host.internal.test:11434"})
    assert check_destination(listed.endpoint, allowed)[0] == "local"
    with pytest.raises(EgressBlocked) as e:
        check_destination(rogue.endpoint, denied)
    assert e.value.reason.startswith("private or loopback")


def test_private_access_needs_every_origin_on_the_list():
    listed = {"model-host.internal.test:11434"}
    cfg = sample_config("bedrock", name="local-bedrock", privacy="local", endpoint="http://model-host.internal.test:11434",
                        extra={"control_endpoint": "http://model-host.internal.test:5432"})
    assert origins_of(cfg) == ["model-host.internal.test:11434", "model-host.internal.test:5432"]
    policy = policy_for(cfg, local_only=False, resolver=contract_resolver, local_origins=listed)
    assert policy.allow_private is False  # one unlisted origin withdraws private access for the whole client
    for url in ("http://model-host.internal.test:11434/x", "http://model-host.internal.test:5432/foundation-models"):
        with pytest.raises(EgressBlocked):
            check_destination(url, policy)
    gw = Gateway([cfg], resolver=contract_resolver, local_origins=listed)
    assert gw.local_permitted(cfg) is False
    assert gw.select().excluded == [{"provider": "local-bedrock", "reason": "local_host_not_allowed"}]


def test_provider_client_is_bound_to_its_configured_origin():
    """The allow-list decision is made on the endpoint; the transport enforces it on the URL requested."""
    cfg = sample_config("ollama", name="bound", endpoint="http://model-host.internal.test:11434")
    policy = policy_for(cfg, local_only=False, resolver=contract_resolver, local_origins={"model-host.internal.test:11434"})
    assert policy.only_origins == {"model-host.internal.test:11434"}
    assert check_destination("http://model-host.internal.test:11434/api/chat", policy)[0] == "local"
    for elsewhere in ("http://model-host.internal.test:5432/", "http://model-host.internal.test/",   # other port
                      "http://other-host.internal.test:11434/", "http://127.0.0.1:11434/",             # other host
                      "http://model-host.internal.test:11434.evil.test/"):
        with pytest.raises((EgressBlocked, httpx.InvalidURL)):
            check_destination(elsewhere, policy)
    cloud = sample_config("openai", name="cloud", endpoint="https://api.vendor.test/v1")
    bound = policy_for(cloud, local_only=False, resolver=contract_resolver)
    with pytest.raises(EgressBlocked) as e:
        check_destination("https://api.vendor.test.attacker.test/v1/chat/completions", bound)
    assert e.value.reason == "this client may only reach its configured endpoint"


async def test_rest_mapping_path_cannot_leave_the_endpoint(api, sandbox):
    for bad in ("generate", ".evil.test/x", "@127.0.0.1:5432/", "//evil.test/x", "http://evil.test/x", "/a/../../b",
                ":5432/x", "/x\\y", "/a b"):
        with pytest.raises(ProviderError):
            clean_path(bad)
    assert clean_path("/v1/generate?mode=fast") == "/v1/generate?mode=fast" and clean_path(None) == ""
    base = {"name": "custom", "kind": "rest", "endpoint": sandbox.llm_url("custom", "rest"), "privacy": "public_cloud", "model": "sim-1"}
    mapping = {"path": "/generate", "request": {"input": "{{prompt}}"}, "text": "output"}
    for bad in (".evil.test/x", "@127.0.0.1:5432/", "//evil.test/x"):
        r = await api.request("POST", "/providers", json={**base, "extra": {"mapping": {**mapping, "path": bad}}})
        assert r.status_code == 422, (bad, r.text)
        r = await api.request("POST", "/providers", json={**base, "extra": {"mapping": {**mapping, "embed": {"path": bad}}}})
        assert r.status_code == 422, (bad, r.text)
    # an adapter built from a row that predates the validation still refuses, before any request is made
    cfg = sample_config("rest", name="old-row")
    cfg.extra["mapping"] = {**cfg.extra["mapping"], "path": ".evil.test/x"}
    sent: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, json={})

    adapter = build_adapter(cfg, policy_for(cfg, local_only=False, resolver=contract_resolver), inner=httpx.MockTransport(record))
    with pytest.raises(ProviderError):
        await adapter.generate(GenerateRequest(messages=[Message(role="user", content="hi")]))
    assert sent == []


# ------------------------------------------------------------------ 3. a token is not a person


async def test_api_token_cannot_make_human_decisions(api, sandbox, app):
    p = await add_provider(api, sandbox, "needs-approval", approve=False)
    token = (await api.post("/auth/tokens", {"label": "script", "kind": "api"}))["token"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver/api",
                                 headers={"authorization": f"Bearer {token}"}) as bot:
        assert (await bot.get("/providers")).status_code == 200  # the token works for ordinary calls
        r = await bot.post(f"/providers/{p['id']}/destination", json={"approved": True})
        assert r.status_code == 403, r.text
        r = await bot.patch("/account", json={"local_only": True})
        assert r.status_code == 403, r.text
        r = await bot.post("/privacy/delete-account", json={"password": "irrelevant-0", "confirm": "DELETE MY ACCOUNT"})
        assert r.status_code in (401, 403), r.text
    listed = await api.get("/providers")
    after = next(x for x in (listed["providers"] if isinstance(listed, dict) else listed) if x["id"] == p["id"])
    assert after["data_destination_approved"] is False
    assert (await api.get("/account"))["local_only"] is False
    # the same person in their browser session can
    assert (await api.post(f"/providers/{p['id']}/destination", {"approved": True}))["data_destination_approved"] is True


# ------------------------------------------------------------------ 4. env and file references are tenant-bound


async def test_env_and_file_secret_references_are_bound_to_the_tenant(api, make_user, monkeypatch, tmp_path):
    from cp_api.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "data_dir", tmp_path)
    monkeypatch.setattr(s, "secret_env_shared", False)
    shared, mine = "CP_SECRET_SHARED_KEY", tenant_env_prefix(api.tenant_id) + "KEY"
    monkeypatch.setenv(shared, "shared-value-not-a-real-key")
    monkeypatch.setenv(mine, "tenant-value-not-a-real-key")
    assert not env_secret_allowed(shared, api.tenant_id) and env_secret_allowed(mine, api.tenant_id)
    assert (await api.request("PUT", "/secrets", json={"name": "shared", "env": shared})).status_code == 422
    assert (await api.request("PUT", "/secrets", json={"name": "master", "env": "CP_MASTER_KEY"})).status_code == 422
    ref = await api.put("/secrets", {"name": "mine", "env": mine})
    other = await make_user()
    assert (await other.request("PUT", "/secrets", json={"name": "theirs", "env": mine})).status_code == 422
    async with session_scope() as db:
        assert await resolve_secret(db, api.tenant_id, uuid.UUID(ref["id"])) == "tenant-value-not-a-real-key"
        assert await resolve_secret(db, other.tenant_id, uuid.UUID(ref["id"])) is None  # not their reference
    # files: a bare name inside the tenant's own directory, nothing else
    for bad in ("/etc/passwd", "../other/key", "..", "C:\\Windows\\win.ini", "/run/secrets/master", "a/b"):
        assert secret_file_path(api.tenant_id, bad) is None
        assert (await api.request("PUT", "/secrets", json={"name": f"f-{uuid.uuid4().hex[:5]}", "file": bad})).status_code == 422
    folder = tmp_path / "secrets" / str(api.tenant_id)
    folder.mkdir(parents=True)
    (folder / "provider.key").write_text("file-value-not-a-real-key\n", encoding="utf-8")
    fref = await api.put("/secrets", {"name": "from-file", "file": "provider.key"})
    async with session_scope() as db:
        assert await resolve_secret(db, api.tenant_id, uuid.UUID(fref["id"])) == "file-value-not-a-real-key"
    assert secret_file_path(other.tenant_id, "provider.key") != folder / "provider.key"
    listing = await api.get("/secrets")
    assert "not-a-real-key" not in str(listing)


# ------------------------------------------------------------------ 5. the checked address is the dialled address


def test_request_is_pinned_to_the_validated_address():
    policy = EgressPolicy(resolver=lambda host: ["93.184.216.34"] if host == "api.vendor.test" else [])
    kind, addr = check_destination("https://api.vendor.test/v1/chat", policy)
    assert (kind, addr) == ("public", "93.184.216.34")
    for lib in (httpx, httpx2):
        req = pin_request(lib.Request("POST", "https://api.vendor.test/v1/chat", json={"a": 1}), addr)
        assert req.url.host == "93.184.216.34" and str(req.url) == "https://93.184.216.34/v1/chat"
        assert req.headers["host"] == "api.vendor.test"          # virtual host unchanged
        assert req.extensions["sni_hostname"] == "api.vendor.test"  # TLS name and certificate check unchanged
    # a name that would answer differently on a second lookup never gets a second lookup
    answers = iter([["93.184.216.34"], ["127.0.0.1"]])
    flip = EgressPolicy(resolver=lambda host: next(answers))
    _, first = check_destination("https://rebind.test/", flip)
    assert pin_request(httpx.Request("GET", "https://rebind.test/"), first).url.host == "93.184.216.34"


async def test_pinned_client_reaches_a_real_local_server(sandbox):
    """End to end over a real socket: ``localhost`` is validated, then dialled as 127.0.0.1."""
    url = sandbox.base.replace("127.0.0.1", "localhost") + "/healthz"
    async with guarded_client(EgressPolicy(allow_private=True, purpose="test")) as client:
        assert client._transport.pin is True  # noqa: SLF001
        r = await client.get(url)
    assert r.status_code == 200
    with pytest.raises(EgressBlocked):
        async with guarded_client(EgressPolicy(purpose="test")) as client:
            await client.get(url)


# ------------------------------------------------------------------ 6. every origin of a provider is a destination


async def test_bedrock_control_endpoint_is_validated_and_sandbox_bound(api, sandbox):
    base = {"name": "bedrock-sim", "kind": "bedrock", "endpoint": sandbox.llm_url("br", "bedrock"), "region": "us-east-1",
            "privacy": "public_cloud", "model": "sim-1"}
    r = await api.request("POST", "/providers", json={**base, "extra": {"control_endpoint": "https://bedrock.us-east-1.amazonaws.com"}})
    assert r.status_code == 422 and "both be the sandbox" in r.text
    r = await api.request("POST", "/providers", json={**base, "name": "b2", "extra": {"control_endpoint": "http://127.0.0.1:4132"}})
    assert r.status_code == 422
    cfg = sample_config("bedrock", name="b", endpoint="http://127.0.0.1:4999/llm/b/bedrock",
                        extra={"control_endpoint": "https://bedrock.us-east-1.amazonaws.com"})
    assert origins_of(cfg) == ["127.0.0.1:4999", "bedrock.us-east-1.amazonaws.com:443"]
    gw = Gateway([cfg], external_mode="sandbox", sandbox_origins={"127.0.0.1:4999"})
    assert gw.is_sandbox(cfg) is False  # one real origin is enough to stop treating it as the sandbox
    assert gw.exclusion(cfg, need="generate", route="quality", sensitive=False) in ("paid_calls_disabled", "destination_not_approved")
    inside = sample_config("bedrock", name="c", endpoint="http://127.0.0.1:4999/llm/c/bedrock")
    assert gw.is_sandbox(inside) is True
    policy = gw.adapter(inside).client._transport.policy  # noqa: SLF001
    assert policy.only_origins == {"127.0.0.1:4999"}
    with pytest.raises(EgressBlocked):  # default AWS discovery endpoint is unreachable from a sandbox-bound provider
        check_destination("https://bedrock.us-east-1.amazonaws.com/foundation-models", policy)


# ------------------------------------------------------------------ 7. one acceptance per TOTP time step


def test_totp_accepts_ascii_digits_only_and_reports_the_step():
    secret = pyotp.random_base32()
    now = time.time()
    code = pyotp.TOTP(secret).at(now)
    step = totp_step(secret, code, at=now)
    assert step == int(now // 30)
    assert totp_step(secret, f"{code[:3]} {code[3:]}", at=now) == step  # same step however it is typed
    fullwidth = "".join(chr(0xFF10 + int(d)) for d in code)
    arabic = "".join(chr(0x0660 + int(d)) for d in code)
    assert fullwidth.isdigit() and totp_step(secret, fullwidth, at=now) is None
    assert totp_step(secret, arabic, at=now) is None
    assert totp_step(secret, pyotp.TOTP(secret).at(now - 30), at=now) == step - 1
    assert totp_step(secret, pyotp.TOTP(secret).at(now - 300), at=now) is None
    assert totp_step(secret, "12345", at=now) is None and totp_step(secret, "", at=now) is None


async def test_totp_code_is_accepted_once(api, anon):
    setup = await api.post("/auth/mfa/setup")
    totp = pyotp.TOTP(setup["secret"])
    await api.post("/auth/mfa/enable", {"code": totp.now()})
    email = api.user["email"]
    # the code used to enable MFA is from the current step; wait for a fresh step is not possible in a
    # test, so log in with the next step's code (inside the accepted window) and replay it
    nxt = totp.at(time.time() + 30)
    creds = {"email": email, "password": api.password}
    first = await anon.request("POST", "/auth/login", json={**creds, "totp": nxt})
    assert first.status_code == 200, first.text
    replay = await anon.request("POST", "/auth/login", json={**creds, "totp": nxt})
    assert replay.status_code == 401
    spaced = await anon.request("POST", "/auth/login", json={**creds, "totp": f"{nxt[:3]} {nxt[3:]}"})
    assert spaced.status_code == 401  # a different spelling of a used code is still the used code
    wide = await anon.request("POST", "/auth/login", json={**creds, "totp": "".join(chr(0xFF10 + int(d)) for d in nxt)})
    assert wide.status_code == 401


# ------------------------------------------------------------------ 8. retention is per account


async def test_retention_run_only_touches_the_callers_account(api, make_user):
    other = await make_user()
    old = utcnow() - timedelta(days=4000)
    async with session_scope() as db:
        for who in (api, other):
            db.add(m.Notification(tenant_id=who.tenant_id, user_id=who.user_id, kind="t", title="old", body="",
                                  severity="info", created_at=old))
    out = await api.post("/privacy/retention/run")
    assert out["notifications"] == 1
    async with session_scope() as db:
        left = {str(t) for t in (await db.execute(select(m.Notification.tenant_id).where(m.Notification.title == "old",
                m.Notification.tenant_id.in_([api.tenant_id, other.tenant_id])))).scalars()}
    assert left == {str(other.tenant_id)}


async def test_a_created_record_is_committed_before_the_response_leaves(app):
    """Found by the browser suite (an occasional 404 for a record created a moment earlier): the transaction was
    committed after the response had been sent. Here the application is called without a client in between, and
    at the moment the status line leaves, a second database connection must already see the new row."""
    email = f"commit-{uuid.uuid4().hex[:12]}@example.com"
    password = "Synthetic-" + secrets.token_urlsafe(12) + "-7q"  # generated for this test, never a real credential
    body = json.dumps({"email": email, "password": password, "full_name": "Asha Verma", "account_name": "Commit order"}).encode()
    seen: dict[str, int] = {}

    async def receive() -> dict:
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            seen["status"] = message["status"]
            async with session_scope() as other:  # its own connection and transaction
                seen["visible"] = (await other.execute(select(func.count()).select_from(m.User).where(m.User.email == email))).scalar_one()

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/auth/register", "raw_path": b"/api/auth/register", "query_string": b"", "root_path": "",
             "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
             "client": ("127.0.0.77", 50000), "server": ("testserver", 80), "state": {}}
    await app(scope, receive, send)
    assert seen == {"status": 201, "visible": 1}


async def test_signed_out_pages_learn_whether_registration_is_open(make_user, monkeypatch):
    """A production installation refuses registration, yet its sign-in page offered it. What the page is told and
    what the API enforces come from the same setting."""
    from cp_api.config import get_settings

    api = await make_user()
    assert await api.get("/auth/registration") == {"open": True}
    monkeypatch.setattr(get_settings(), "allow_registration", False)
    assert await api.get("/auth/registration") == {"open": False}
    await api.post("/auth/register", {"email": "closed@example.com", "password": "Synthetic-closed-7q-phrase", "full_name": "Closed"},
                   expect=403)
