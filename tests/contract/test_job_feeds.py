"""Contract tests for the public job-feed adapters against recorded response shapes (label: mock).

The shapes follow the providers' documentation (Greenhouse Job Board API, Lever Postings API, SmartRecruiters
Posting API). No network is used: requests are answered by an in-memory transport, which also records
exactly what the adapter asked for.
"""

from __future__ import annotations

import httpx
import pytest
from cp_connectors.sources import FeedError, feed_base, read_feed, text_of

pytestmark = [pytest.mark.evidence("mock")]


def transport(routes: dict[str, object], seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = routes.get(request.url.path)
        if callable(body):
            body = body(request)
        if body is None:
            return httpx.Response(404, json={"status": 404})
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, json=body)
    return httpx.MockTransport(handler)


async def test_greenhouse_reads_the_documented_endpoint_once():
    seen: list[httpx.Request] = []
    routes = {"/v1/boards/acme/jobs": {"jobs": [
        {"id": 127817, "internal_job_id": 144381, "title": "Vault Designer", "updated_at": "2026-01-14T10:55:28-05:00",
         "requisition_id": "50", "location": {"name": "NYC"}, "absolute_url": "https://boards.greenhouse.io/acme/jobs/127817",
         "content": "&lt;p&gt;Design &amp;amp; build vaults.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;10+ years&lt;/li&gt;&lt;/ul&gt;",
         "departments": [], "offices": []}], "meta": {"total": 1}}}
    base = feed_base("greenhouse", {})
    assert base == "https://boards-api.greenhouse.io"
    res = await read_feed("greenhouse", {"board_token": "acme"}, {}, base_url=base, transport=transport(routes, seen))
    assert len(seen) == 1 and seen[0].method == "GET" and str(seen[0].url) == f"{base}/v1/boards/acme/jobs?content=true"
    assert "authorization" not in seen[0].headers
    job = res.items[0]
    assert (job.source_key, job.source_job_id, job.title, job.location) == ("greenhouse", "127817", "Vault Designer", "NYC")
    assert job.description == "Design & build vaults.\n10+ years" and job.url.endswith("/acme/jobs/127817")
    assert job.posted_at.isoformat() == "2026-01-14T10:55:28-05:00" and res.complete and res.markers == {"127817": "2026-01-14T10:55:28-05:00"}
    # unchanged postings are not handed back a second time
    again = await read_feed("greenhouse", {"board_token": "acme"}, res.markers, base_url=base, transport=transport(routes, seen))
    assert again.items == [] and again.markers == res.markers


async def test_lever_pages_with_skip_and_limit_and_selects_the_region():
    assert feed_base("lever", {"region": "eu"}) == "https://api.eu.lever.co" and feed_base("lever", {}) == "https://api.lever.co"
    rows = [{"id": f"id-{i}", "text": f"Role {i}", "hostedUrl": f"https://jobs.lever.co/acme/id-{i}", "workplaceType": "remote",
             "categories": {"location": "Pune", "commitment": "Full-time"}, "descriptionPlain": f"About role {i}",
             "lists": [{"text": "Requirements", "content": "<li>Azure</li><li>ITIL</li>"}], "additionalPlain": "Benefits"}
            for i in range(250)]
    seen: list[httpx.Request] = []

    def page(request: httpx.Request) -> list[dict]:
        skip, limit = int(request.url.params["skip"]), int(request.url.params["limit"])
        return rows[skip: skip + limit]

    res = await read_feed("lever", {"site": "acme"}, {}, base_url="https://api.lever.co",
                          transport=transport({"/v0/postings/acme": page}, seen))
    assert [(r.url.params["mode"], r.url.params["skip"], r.url.params["limit"]) for r in seen] == [
        ("json", "0", "100"), ("json", "100", "100"), ("json", "200", "100")]
    assert len(res.items) == 250 and res.complete and res.requests == 3
    first = res.items[0]
    assert first.location == "Pune (Remote)" and first.employment_type == "Full-time"
    assert first.description == "About role 0\n\nRequirements\nAzure\nITIL\n\nBenefits"


async def test_smartrecruiters_lists_with_limit_offset_then_reads_each_posting():
    listing = [{"id": str(i), "name": f"Role {i}", "releasedDate": "2026-11-01T09:00:00.000Z", "company": {"name": "Acme"},
                "location": {"city": "Mumbai", "region": "MH", "country": "in", "remote": i == 2}} for i in range(1, 4)]
    seen: list[httpx.Request] = []
    routes: dict[str, object] = {"/v1/companies/Acme/postings": lambda r: {
        "offset": int(r.url.params["offset"]), "limit": 100, "totalFound": 3, "content": listing}}
    for p in listing:
        routes[f"/v1/companies/Acme/postings/{p['id']}"] = {
            "id": p["id"], "postingUrl": f"https://jobs.smartrecruiters.com/Acme/{p['id']}",
            "jobAd": {"sections": {"jobDescription": {"title": "Job Description", "text": "<p>Run cloud operations.</p>"},
                                   "qualifications": {"title": "Qualifications", "text": "<ul><li>15+ years</li></ul>"}}}}
    res = await read_feed("smartrecruiters", {"company": "Acme"}, {}, base_url="https://api.smartrecruiters.com",
                          transport=transport(routes, seen))
    assert seen[0].url.path == "/v1/companies/Acme/postings" and dict(seen[0].url.params) == {"limit": "100", "offset": "0"}
    assert [r.url.path for r in seen[1:]] == [f"/v1/companies/Acme/postings/{i}" for i in (1, 2, 3)]
    assert res.items[1].location == "Mumbai, MH, IN (Remote)" and res.items[0].employer == "Acme"
    assert res.items[0].description == "Job Description\nRun cloud operations.\n\nQualifications\n15+ years"
    assert res.items[0].posted_at.isoformat() == "2026-11-01T09:00:00+00:00" and res.complete


async def test_adapters_fail_closed():
    seen: list[httpx.Request] = []
    gh = "https://boards-api.greenhouse.io"
    for body, reason in ((httpx.Response(500), "http_error"), (httpx.Response(429), "rate_limited"),
                         (httpx.Response(200, text="<html>maintenance</html>"), "bad_response"),
                         ({"error": "nope"}, "bad_response"), (None, "not_found")):
        with pytest.raises(FeedError) as e:
            await read_feed("greenhouse", {"board_token": "acme"}, {}, base_url=gh,
                            transport=transport({"/v1/boards/acme/jobs": body}, seen))
        assert e.value.reason == reason
    # a redirect is not followed, and the client is bound to the one documented origin
    with pytest.raises(FeedError) as e:
        await read_feed("greenhouse", {"board_token": "acme"}, {}, base_url=gh, transport=transport(
            {"/v1/boards/acme/jobs": httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})}, seen))
    assert e.value.reason == "http_error" and all(r.url.host == "boards-api.greenhouse.io" for r in seen)
    # the board name cannot steer the request anywhere else
    for token in ("../../v1/other", "acme/jobs/1", "acme?x=1", "acme#frag", "", "a" * 101, "acme%2f.."):
        with pytest.raises(FeedError) as e:
            await read_feed("greenhouse", {"board_token": token}, {}, base_url=gh, transport=transport({}, seen))
        assert e.value.reason == "bad_config"
    # a private address is refused unless the caller is the sandbox path
    with pytest.raises(FeedError) as e:
        await read_feed("greenhouse", {"board_token": "acme"}, {}, base_url="http://127.0.0.1:9")
    assert e.value.reason == "blocked"


def test_text_extraction_keeps_structure_and_drops_markup():
    assert text_of("&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;script&gt;x()&lt;/script&gt;") == "Hello & welcome"
    assert text_of("<h2>Role</h2><ul><li>One</li><li>Two</li></ul><p>End&nbsp;here</p><style>p{color:red}</style>") == "Role\nOne\nTwo\nEnd here"
    assert text_of(None) == "" and text_of("plain text") == "plain text"
