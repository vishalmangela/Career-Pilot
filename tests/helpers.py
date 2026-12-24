"""Reusable steps for the acceptance tests. Every step goes through the public HTTP API."""

from __future__ import annotations

import json
from typing import Any

from tests.fixtures import synthetic

PREFS = {"target_roles": ["Cloud Operations Head", "VP Cloud", "Director Cloud Infrastructure"], "locations": ["Mumbai", "Pune", "Remote"],
         "notice_days": 60, "work_authorization": ["India"], "timezone": "Asia/Kolkata", "answer_language": "en"}


async def upload_resume(api: Any, *, kind: str = "resume", content: bytes | None = None, filename: str = "aarav-resume.pdf",
                        mime: str = "application/pdf") -> dict[str, Any]:
    return await api.post("/profile/documents", files={"file": (filename, content or synthetic.resume_pdf(), mime)},
                          data={"kind": kind, "extract": "true"}, json=None)


async def verify_all(api: Any, *, disclosure: bool = True) -> list[dict[str, Any]]:
    """The candidate reviews the extracted facts and verifies them (optionally approving disclosure)."""
    ids = [f["id"] for f in await api.get("/profile/facts") if f["status"] in ("unverified", "needs_review")]
    if ids:
        await api.post("/profile/facts/verify", {"fact_ids": ids, "disclosure_approved": disclosure})
    return await api.get("/profile/facts")


async def onboard(api: Any) -> list[dict[str, Any]]:
    """Upload the synthetic resume, verify the facts and set preferences."""
    await upload_resume(api)
    facts = await verify_all(api)
    prefs = await api.get("/profile/preferences")
    await api.put("/profile/preferences", {**prefs, **PREFS})
    await api.drain()
    return facts


async def import_jd(api: Any, text: str = synthetic.JD_CLOUD_OPS_HEAD, *, url: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"description": text}
    if url:
        body["url"] = url
    res = await api.post("/jobs/import/text", body)
    return await api.get(f"/jobs/{res['items'][0]['job_id']}")


async def import_sandbox_job(api: Any, sandbox: Any, text: str = synthetic.JD_CLOUD_OPS_HEAD, *, index: int = 0) -> dict[str, Any]:
    """Import a posting that lives on the sandbox ATS, so automated (sandbox) submission is available."""
    jobs = (await sandbox.http.get("/ats/jobs")).json()
    ref = jobs[index % len(jobs)]["ref"] if jobs else f"SBX-{index}"
    res = await api.post("/jobs/import/items", {"items": [{"source_key": "sandbox_ats", "source_job_id": ref, "description": text}]})
    return await api.get(f"/jobs/{res['items'][0]['job_id']}")


async def select(api: Any, job_id: str) -> dict[str, Any]:
    return await api.post("/applications", {"job_id": job_id})


async def package(api: Any, app_id: str, **kw: Any) -> dict[str, Any]:
    return await api.post(f"/applications/{app_id}/package", kw)


async def answer_questionnaire(api: Any, app_id: str) -> dict[str, Any]:
    """The candidate confirms every open review item of the application questionnaire."""
    d = await api.get(f"/applications/{app_id}")
    q = d.get("questionnaire") or {}
    types = {x["key"]: x.get("type") for x in q.get("questions", [])}
    decisions = []
    for item in q.get("review_items", []):
        if item.get("resolved"):
            continue
        dec: dict[str, Any] = {"key": item["key"], "confirmed": True}
        if item.get("kind") != "assessment" and (q.get("answers") or {}).get(item["key"]) in (None, ""):
            dec["answer"] = {"number": 60, "boolean": True}.get(types.get(item["key"]), "To be discussed")
        decisions.append(dec)
    if decisions:
        d = await api.post(f"/applications/{app_id}/questionnaire/review", {"decisions": decisions})
    return d


async def approve(api: Any, approval_id: str, decision: str = "approve") -> dict[str, Any]:
    return await api.post(f"/approvals/{approval_id}/decision", {"decision": decision})


async def ready_application(api: Any, sandbox: Any, text: str = synthetic.JD_CLOUD_OPS_HEAD, *, index: int = 0) -> dict[str, Any]:
    """Onboarded user -> sandbox job -> application with a complete, reviewed package."""
    job = await import_sandbox_job(api, sandbox, text, index=index)
    app = await select(api, job["id"])
    await package(api, app["id"])
    await answer_questionnaire(api, app["id"])
    return await api.get(f"/applications/{app['id']}")


async def submit_approved(api: Any, app_id: str) -> dict[str, Any]:
    approval = await api.post(f"/applications/{app_id}/approval")
    await approve(api, approval["id"])
    return await api.post(f"/applications/{app_id}/submit")


def sse_events(raw: bytes | str) -> list[dict[str, Any]]:
    text = raw.decode() if isinstance(raw, bytes) else raw
    out = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
    return out


async def add_provider(api: Any, sandbox: Any, slot: str, *, kind: str = "openai", privacy: str = "public_cloud",
                       approve: bool = True, enabled: bool = True, credential: bool = True, **over: Any) -> dict[str, Any]:
    """Configure a model provider that points at one of the sandbox's simulated providers."""
    body: dict[str, Any] = {"name": slot, "kind": kind, "endpoint": sandbox.llm_url(slot, kind), "privacy": privacy,
                            "model": "sim-chat-1", "embedding_model": "sim-embed-1", "enabled": enabled, "timeout_s": 5,
                            "price_in_per_mtok": 1.0, "price_out_per_mtok": 2.0}
    if kind == "rest":
        from cp_gateway.contract import REST_MAPPING

        body["extra"] = {"mapping": REST_MAPPING}
    if credential and privacy != "local":
        ref = await api.call("PUT", "/secrets", json={"name": f"{slot}-key", "value": SANDBOX_CREDENTIAL})
        body["secret_ref_id"] = ref["id"]
    else:
        body["auth_type"] = "none"
    body.update(over)
    p = await api.post("/providers", body)
    if approve and privacy != "local":
        p = await api.post(f"/providers/{p['id']}/destination", {"approved": True})
    return p


# a made-up value that only the sandbox ever receives; it is not a credential for any real service
SANDBOX_CREDENTIAL = "sandbox-only-credential-0000"
