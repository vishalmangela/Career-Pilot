"""Job sources: what the platform is allowed to do with each one, and the feed adapters that exist.

The matrix is deliberately conservative. Discovery is automated only where the provider publishes a
documented, unauthenticated endpoint for public postings (checked against the provider's own
documentation on 2026-12-24):

* Greenhouse Job Board API  - ``GET boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true``
* Lever Postings API        - ``GET api.lever.co/v0/postings/{site}?mode=json&skip=&limit=``
* SmartRecruiters Posting API - ``GET api.smartrecruiters.com/v1/companies/{id}/postings?limit=&offset=``

Every other source is reached only through material the candidate brings: their own job-alert e-mails,
pasted descriptions, links (recorded, never fetched) and CSV/XLSX files. There is no scraping, no
automated sign-in and no CAPTCHA or MFA handling anywhere in this package.

Submission is ``manual`` for every real source: applying through these providers' APIs needs a key the
*employer* issues, which a candidate does not have. The only automated submission connector is the
bundled sandbox ATS.

``repository_evidence`` says what this repository's tests have exercised (``mock`` / ``sandbox`` /
``untested``). It is never ``live``: live verification is recorded per configured source, per user,
after an authorised run against the real service.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import httpx
from cp_gateway.egress import EgressBlocked, EgressPolicy, guarded_client
from pydantic import BaseModel, Field

from .importers import RawJob

Operation = Literal["public_feed", "email_alert", "link_import", "paste", "file_import"]
CANDIDATE_SUPPLIED: list[Operation] = ["email_alert", "link_import", "paste", "file_import"]
NO_API_NOTE = ("No documented public API for candidate-side search or applications was identified. Jobs arrive only "
               "through your own alert e-mails, links, pasted text or files; you apply on the provider's site.")
EMPLOYER_KEY_NOTE = "Applying through the provider's API needs a key issued by the employer, so you apply on the employer's page."
TENANT_NOTE = ("Each employer runs its own tenant; its API needs credentials issued by that employer. Jobs arrive through "
               "your links, pasted text or files; you apply on the employer's site.")


class SourceCapability(BaseModel):
    key: str
    label: str
    category: Literal["job_board", "aggregator", "ats", "employer_site", "custom", "sandbox"]
    discovery: list[Operation]
    discovery_auth: str = "none"
    submission: Literal["manual", "sandbox_connector"] = "manual"
    submission_auth: str = "not available to candidates"
    documentation: str | None = None  # official documentation the adapter was written against
    feed_kind: str | None = None  # adapter key when discovery can be automated
    config_fields: list[str] = Field(default_factory=list)
    notes: str = ""
    repository_evidence: dict[str, str] = Field(default_factory=lambda: {"discovery": "untested", "submission": "untested"})
    live_verified: bool = False  # never set here; see module docstring


def _board(key: str, label: str, category: str = "job_board") -> SourceCapability:
    return SourceCapability(key=key, label=label, category=category, discovery=list(CANDIDATE_SUPPLIED),  # type: ignore[arg-type]
                            discovery_auth="your own alert e-mails and links", notes=NO_API_NOTE,
                            repository_evidence={"discovery": "mock", "submission": "untested"})


def _tenant_ats(key: str, label: str) -> SourceCapability:
    return SourceCapability(key=key, label=label, category="ats", discovery=["link_import", "paste", "file_import"],
                            discovery_auth="employer-issued credentials (not available to candidates)", notes=TENANT_NOTE,
                            repository_evidence={"discovery": "mock", "submission": "untested"})


CAPABILITIES: list[SourceCapability] = [
    _board("linkedin", "LinkedIn"),
    _board("naukri", "Naukri"),
    _board("indeed", "Indeed", "aggregator"),
    _board("foundit", "Foundit"),
    _board("glassdoor", "Glassdoor"),
    _board("cutshort", "Cutshort"),
    _board("hirist", "Hirist"),
    _board("instahyre", "Instahyre"),
    _board("wellfound", "Wellfound"),
    _board("shine", "Shine"),
    _board("timesjobs", "TimesJobs"),
    _board("iimjobs", "iimjobs"),
    _board("google_jobs", "Google job search results", "aggregator"),
    _board("microsoft", "Microsoft Careers", "employer_site"),
    _board("amazon", "Amazon Jobs", "employer_site"),
    _board("google_careers", "Google Careers", "employer_site"),
    SourceCapability(
        key="greenhouse", label="Greenhouse", category="ats", discovery=["public_feed", *CANDIDATE_SUPPLIED],
        discovery_auth="none (public job board token)", documentation="https://developers.greenhouse.io/job-board.html",
        feed_kind="greenhouse", config_fields=["board_token"], submission_auth="employer's Job Board API key",
        notes="Public postings of one employer's board. The listing has no pagination. " + EMPLOYER_KEY_NOTE,
        repository_evidence={"discovery": "sandbox", "submission": "untested"}),
    SourceCapability(
        key="lever", label="Lever", category="ats", discovery=["public_feed", *CANDIDATE_SUPPLIED],
        discovery_auth="none (public site name)", documentation="https://github.com/lever/postings-api",
        feed_kind="lever", config_fields=["site", "region"], submission_auth="employer's postings API key",
        notes="Published postings of one employer's site, paged with skip/limit. " + EMPLOYER_KEY_NOTE,
        repository_evidence={"discovery": "sandbox", "submission": "untested"}),
    SourceCapability(
        key="smartrecruiters", label="SmartRecruiters", category="ats", discovery=["public_feed", *CANDIDATE_SUPPLIED],
        discovery_auth="none for public postings (company identifier)",
        documentation="https://developers.smartrecruiters.com/reference/v1listpostings",
        feed_kind="smartrecruiters", config_fields=["company"], submission_auth="employer or partner credentials",
        notes="Public postings of one company, paged with limit/offset (at most 100 a page); the description is read "
              "from the posting itself. " + EMPLOYER_KEY_NOTE,
        repository_evidence={"discovery": "sandbox", "submission": "untested"}),
    _tenant_ats("workday", "Workday"),
    _tenant_ats("successfactors", "SAP SuccessFactors"),
    _tenant_ats("oracle", "Oracle Recruiting"),
    SourceCapability(
        key="custom", label="Other employer sites", category="custom", discovery=["link_import", "paste", "file_import"],
        discovery_auth="none", notes="Any other careers page: paste the description or import a file. The link is kept "
                                     "for reference and is never fetched.",
        repository_evidence={"discovery": "mock", "submission": "untested"}),
    SourceCapability(
        key="sandbox_ats", label="Sandbox ATS (testing only)", category="sandbox", discovery=["public_feed", "paste"],
        submission="sandbox_connector", submission_auth="none (bundled test service)", feed_kind="sandbox_ats",
        notes="The bundled test service. Nothing sent to it reaches a real employer.",
        repository_evidence={"discovery": "sandbox", "submission": "sandbox"}),
]
BY_KEY = {c.key: c for c in CAPABILITIES}
# keys other parts of the product use for candidate-supplied material
ALIASES = {"paste": "custom", "link": "custom", "csv": "custom", "xlsx": "custom", "manual_feed": "custom", "alert": "custom"}


def capability(key: str) -> SourceCapability | None:
    return BY_KEY.get(key) or BY_KEY.get(ALIASES.get(key, ""))


# ============================================================================================ feed adapters

MAX_POSTINGS = 2000
_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</(p|div|li|h[1-6]|ul|ol|tr|section)>|<br\s*/?>", re.I)
_HIDDEN = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")


class FeedError(Exception):
    """The feed could not be read completely. Nothing may be concluded about postings that are missing."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class FeedResult(BaseModel):
    items: list[RawJob]
    markers: dict[str, str]  # source_job_id -> change marker (so unchanged postings are not re-imported)
    complete: bool  # the whole listing was read: postings absent from it have been taken down
    requests: int
    truncated: bool = False


def text_of(markup: str | None) -> str:
    """Readable text from a provider's HTML fragment (possibly entity-escaped once)."""
    if not markup:
        return ""
    s = markup
    if "&lt;" in s and "<" not in s:  # Greenhouse returns the editor's HTML entity-escaped
        s = html.unescape(s)
    s = _BLOCK.sub("\n", _HIDDEN.sub("", s))
    s = html.unescape(_TAG.sub("", s)).replace("\xa0", " ")
    lines = (re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in s.split("\n"))
    return "\n".join(ln for ln in lines if ln)


def _token(value: Any, what: str) -> str:
    v = str(value or "").strip()
    if not _TOKEN.match(v):
        raise FeedError("bad_config", f"{what} must be the short name from the employer's careers URL (letters, digits, - _ .)")
    return v


def _when(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):  # epoch milliseconds
            return datetime.fromtimestamp(float(value) / 1000, UTC)
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


class FeedAdapter(Protocol):
    kind: str
    default_base: str

    def validate(self, config: dict[str, Any]) -> dict[str, Any]: ...

    async def fetch(self, http: _Http, config: dict[str, Any], known: dict[str, str]) -> FeedResult: ...


class _Http:
    """A guarded client bound to one origin, with a request counter and uniform error mapping."""

    def __init__(self, base_url: str, *, allow_private: bool, timeout_s: float = 15.0,
                 transport: httpx.AsyncBaseTransport | None = None, max_requests: int = 400):
        self.base_url = base_url.rstrip("/")
        u = httpx.URL(self.base_url)
        origin = f"{u.host}:{u.port or (443 if u.scheme == 'https' else 80)}"
        # a real provider must resolve to public addresses only; the SSRF exemption exists for the sandbox alone
        self.policy = EgressPolicy(allow_private=allow_private, allow_hosts={u.host} if allow_private else set(),
                                   only_origins={origin}, purpose="job-feed")
        self._timeout, self._transport = timeout_s, transport
        self.requests, self.max_requests = 0, max_requests
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> _Http:
        self._client = guarded_client(self.policy, timeout=self._timeout, inner=self._transport)
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._client is not None:
            await self._client.__aexit__(*exc)

    async def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        assert self._client is not None
        if self.requests >= self.max_requests:
            raise FeedError("too_many_requests", "the feed needs more requests than one sync allows")
        self.requests += 1
        try:
            r = await self._client.get(f"{self.base_url}{path}", params=params, headers={"accept": "application/json"},
                                       follow_redirects=False)
        except EgressBlocked as e:
            raise FeedError("blocked", f"destination refused by egress policy: {e.reason}") from e
        except httpx.TimeoutException as e:
            raise FeedError("timeout", "the provider did not answer in time") from e
        except httpx.HTTPError as e:
            raise FeedError("network", f"could not reach the provider ({type(e).__name__})") from e
        if r.status_code == 404:
            raise FeedError("not_found", "the provider has no public board with that name")
        if r.status_code == 429:
            raise FeedError("rate_limited", "the provider is rate limiting requests; the next sync will try again")
        if r.status_code != 200:
            raise FeedError("http_error", f"the provider answered HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            raise FeedError("bad_response", "the provider's answer was not JSON") from e


class GreenhouseFeed:
    """https://developers.greenhouse.io/job-board.html - one unauthenticated request, no pagination."""

    kind = "greenhouse"
    default_base = "https://boards-api.greenhouse.io"

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        return {"board_token": _token(config.get("board_token"), "board_token")}

    async def fetch(self, http: _Http, config: dict[str, Any], known: dict[str, str]) -> FeedResult:
        token = config["board_token"]
        data = await http.get_json(f"/v1/boards/{token}/jobs", {"content": "true"})
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            raise FeedError("bad_response", "the provider's answer has no job list")
        items, markers = [], {}
        for j in jobs[:MAX_POSTINGS]:
            if not isinstance(j, dict) or j.get("id") is None:
                continue
            sid = str(j["id"])
            marker = str(j.get("updated_at") or "")
            markers[sid] = marker
            if known.get(sid) == marker and marker:
                continue
            loc = (j.get("location") or {}).get("name") if isinstance(j.get("location"), dict) else None
            items.append(RawJob(
                source_key="greenhouse", source_job_id=sid, url=j.get("absolute_url"), title=(j.get("title") or "")[:300] or None,
                employer=(config.get("employer") or None), location=(loc or "")[:200] or None,
                description=text_of(j.get("content"))[:60000],
                # the listing carries the last update; the first publication date only when the board supplies it
                posted_at=_when(j.get("first_published")) or _when(j.get("updated_at"))))
        return FeedResult(items=items, markers=markers, complete=True, requests=http.requests, truncated=len(jobs) > MAX_POSTINGS)


class LeverFeed:
    """https://github.com/lever/postings-api - published postings, paged with skip/limit."""

    kind = "lever"
    default_base = "https://api.lever.co"
    bases = {"global": "https://api.lever.co", "eu": "https://api.eu.lever.co"}
    page = 100

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        region = str(config.get("region") or "global").lower()
        if region not in self.bases:
            raise FeedError("bad_config", "region must be 'global' or 'eu'")
        return {"site": _token(config.get("site"), "site"), "region": region}

    async def fetch(self, http: _Http, config: dict[str, Any], known: dict[str, str]) -> FeedResult:
        site, skip, rows = config["site"], 0, []
        while len(rows) < MAX_POSTINGS:
            data = await http.get_json(f"/v0/postings/{site}", {"mode": "json", "skip": skip, "limit": self.page})
            if not isinstance(data, list):
                raise FeedError("bad_response", "the provider's answer is not a list of postings")
            rows.extend(x for x in data if isinstance(x, dict) and x.get("id"))
            if len(data) < self.page:
                break
            skip += self.page
        else:
            return self._result(rows[:MAX_POSTINGS], config, known, http, truncated=True)
        return self._result(rows, config, known, http, truncated=False)

    def _result(self, rows: list[dict[str, Any]], config: dict[str, Any], known: dict[str, str], http: _Http, *,
                truncated: bool) -> FeedResult:
        items, markers = [], {}
        for p in rows:
            sid = str(p["id"])
            cats = p.get("categories") if isinstance(p.get("categories"), dict) else {}
            parts = [p.get("openingPlain") or text_of(p.get("opening")), p.get("descriptionPlain") or text_of(p.get("description"))]
            for lst in p.get("lists") or []:
                if isinstance(lst, dict):
                    parts.append(f"{lst.get('text') or ''}\n{text_of(lst.get('content'))}")
            parts.append(p.get("additionalPlain") or text_of(p.get("additional")))
            text = "\n\n".join(x.strip() for x in parts if x and x.strip())
            # the public API has no update time: the marker is the content itself
            marker = f"{len(text)}:{hash_text(text)}"
            markers[sid] = marker
            if known.get(sid) == marker:
                continue
            loc = cats.get("location")
            if p.get("workplaceType") == "remote" and loc and "remote" not in str(loc).lower():
                loc = f"{loc} (Remote)"
            items.append(RawJob(
                source_key="lever", source_job_id=sid, url=p.get("hostedUrl"), title=(p.get("text") or "")[:300] or None,
                employer=(config.get("employer") or None), location=(str(loc) if loc else "")[:200] or None,
                description=text[:60000], posted_at=_when(p.get("createdAt")),
                employment_type=(cats.get("commitment") or None), salary_text=(p.get("salaryDescriptionPlain") or "")[:200] or None))
        return FeedResult(items=items, markers=markers, complete=not truncated, requests=http.requests, truncated=truncated)


class SmartRecruitersFeed:
    """https://developers.smartrecruiters.com/reference/v1listpostings - limit/offset, description per posting."""

    kind = "smartrecruiters"
    default_base = "https://api.smartrecruiters.com"
    page = 100
    max_details = 200  # per sync; the rest are picked up by the next one

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        return {"company": _token(config.get("company"), "company")}

    async def fetch(self, http: _Http, config: dict[str, Any], known: dict[str, str]) -> FeedResult:
        company, offset, rows, total = config["company"], 0, [], None
        while len(rows) < MAX_POSTINGS:
            data = await http.get_json(f"/v1/companies/{company}/postings", {"limit": self.page, "offset": offset})
            content = data.get("content") if isinstance(data, dict) else None
            if not isinstance(content, list):
                raise FeedError("bad_response", "the provider's answer has no posting list")
            rows.extend(x for x in content if isinstance(x, dict) and x.get("id"))
            total = data.get("totalFound") if isinstance(data.get("totalFound"), int) else None
            offset += self.page
            if not content or (total is not None and offset >= total) or len(content) < self.page:
                break
        truncated = len(rows) >= MAX_POSTINGS and (total or 0) > len(rows)
        items, markers, details, deferred = [], {}, 0, False
        for p in rows[:MAX_POSTINGS]:
            sid = str(p["id"])
            marker = str(p.get("releasedDate") or "")
            if known.get(sid) == marker and marker:
                markers[sid] = marker
                continue
            if details >= self.max_details:
                deferred = True  # still listed, so it must not be treated as taken down; imported by a later sync
                if sid in known:
                    markers[sid] = known[sid]
                continue
            details += 1
            d = await http.get_json(f"/v1/companies/{company}/postings/{sid}")
            if not isinstance(d, dict):
                raise FeedError("bad_response", "the provider's posting is not an object")
            sections = ((d.get("jobAd") or {}).get("sections") or {}) if isinstance(d.get("jobAd"), dict) else {}
            parts = []
            for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
                sec = sections.get(key)
                if isinstance(sec, dict) and sec.get("text"):
                    parts.append(f"{sec.get('title') or ''}\n{text_of(sec.get('text'))}".strip())
            loc = p.get("location") if isinstance(p.get("location"), dict) else {}
            place = ", ".join(str(x) for x in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper() or None) if x)
            if loc.get("remote"):
                place = f"{place} (Remote)" if place else "Remote"
            company_name = (p.get("company") or {}).get("name") if isinstance(p.get("company"), dict) else None
            markers[sid] = marker
            items.append(RawJob(
                source_key="smartrecruiters", source_job_id=sid, url=d.get("postingUrl") or d.get("applyUrl"),
                title=(p.get("name") or "")[:300] or None, employer=(config.get("employer") or company_name or None),
                location=place[:200] or None, description="\n\n".join(parts)[:60000], posted_at=_when(p.get("releasedDate")),
                employment_type=((p.get("typeOfEmployment") or {}).get("label") if isinstance(p.get("typeOfEmployment"), dict) else None)))
        return FeedResult(items=items, markers=markers, complete=not truncated and not deferred, requests=http.requests,
                          truncated=truncated or deferred)


class SandboxAtsFeed:
    """The bundled sandbox ATS's own listing, used by tests and demos."""

    kind = "sandbox_ats"
    default_base = ""

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        return {}

    async def fetch(self, http: _Http, config: dict[str, Any], known: dict[str, str]) -> FeedResult:
        data = await http.get_json("/ats/jobs")
        if not isinstance(data, list):
            raise FeedError("bad_response", "the sandbox answer is not a list")
        items, markers = [], {}
        for j in data:
            sid = str(j.get("ref"))
            marker = str(j.get("updated_at") or j.get("title") or "")
            markers[sid] = marker
            if known.get(sid) == marker:
                continue
            items.append(RawJob(source_key="sandbox_ats", source_job_id=sid, title=j.get("title"), employer=j.get("employer"),
                                location=j.get("location"), description=j.get("description") or "", posted_at=_when(j.get("posted_at"))))
        return FeedResult(items=items, markers=markers, complete=True, requests=http.requests)


def hash_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()[:20]


FEEDS: dict[str, FeedAdapter] = {a.kind: a for a in (GreenhouseFeed(), LeverFeed(), SmartRecruitersFeed(), SandboxAtsFeed())}


def feed_base(kind: str, config: dict[str, Any]) -> str:
    """The provider's documented API origin for this configuration (never taken from user input)."""
    if kind == "lever":
        return LeverFeed.bases[str(config.get("region") or "global")]
    return FEEDS[kind].default_base


async def read_feed(kind: str, config: dict[str, Any], known: dict[str, str], *, base_url: str, allow_private: bool = False,
                    transport: httpx.AsyncBaseTransport | None = None, timeout_s: float = 15.0) -> FeedResult:
    """Read one source's public listing. ``base_url`` is chosen by the caller from ``feed_base`` or, in
    sandbox mode, the sandbox's own address; it is never user input."""
    adapter = FEEDS[kind]
    cfg = {**config, **adapter.validate(config)}
    async with _Http(base_url, allow_private=allow_private, timeout_s=timeout_s, transport=transport) as http:
        return await adapter.fetch(http, cfg, known)
