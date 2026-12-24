"""Permitted import paths for job postings: pasted text, links, CSV/XLSX files and job-alert e-mails.

Nothing here fetches a web page. A link import records the link next to the text the candidate pasted;
feeds with a documented public API live in ``cp_connectors.feeds``.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from .dedupe import canonical_url

MAX_ROWS = 2000
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)

HEADER_SYNONYMS: dict[str, tuple[str, ...]] = {
    "title": ("title", "job title", "role", "position", "designation", "job"),
    "employer": ("company", "employer", "organisation", "organization", "company name", "hiring company"),
    "location": ("location", "city", "job location", "place", "locations"),
    "url": ("url", "link", "job url", "apply link", "job link", "apply url", "posting url"),
    "description": ("description", "job description", "jd", "details", "summary", "responsibilities"),
    "posted_at": ("posted", "date posted", "posted on", "posted date", "date", "published"),
    "source_job_id": ("id", "job id", "requisition", "req id", "reference", "ref", "requisition id"),
    "source_key": ("source", "portal", "board", "site"),
    "salary_text": ("salary", "ctc", "compensation", "package"),
    "employment_type": ("type", "employment type", "job type"),
}
SOURCE_BY_HOST = {
    "linkedin.com": "linkedin", "naukri.com": "naukri", "indeed.com": "indeed", "in.indeed.com": "indeed",
    "foundit.in": "foundit", "glassdoor.com": "glassdoor", "glassdoor.co.in": "glassdoor", "cutshort.io": "cutshort",
    "hirist.tech": "hirist", "hirist.com": "hirist", "instahyre.com": "instahyre", "wellfound.com": "wellfound",
    "shine.com": "shine", "timesjobs.com": "timesjobs", "iimjobs.com": "iimjobs", "careers.microsoft.com": "microsoft",
    "jobs.careers.microsoft.com": "microsoft", "amazon.jobs": "amazon", "careers.google.com": "google_careers",
    "google.com": "google_careers", "greenhouse.io": "greenhouse", "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse", "lever.co": "lever", "jobs.lever.co": "lever",
    "smartrecruiters.com": "smartrecruiters", "jobs.smartrecruiters.com": "smartrecruiters",
    "myworkdayjobs.com": "workday", "successfactors.com": "successfactors", "oraclecloud.com": "oracle",
}


class RawJob(BaseModel):
    """One posting as received from a permitted source, before analysis."""

    source_key: str = "paste"
    source_job_id: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=600)
    title: str | None = Field(default=None, max_length=300)
    employer: str | None = Field(default=None, max_length=200)
    location: str | None = Field(default=None, max_length=200)
    description: str = Field(default="", max_length=60000)
    posted_at: datetime | None = None
    expires_at: datetime | None = None
    employment_type: str | None = None
    salary_text: str | None = Field(default=None, max_length=200)

    @field_validator("url")
    @classmethod
    def _http_only(cls, v: str | None) -> str | None:
        if v and not re.match(r"^https?://", v.strip(), re.I):
            raise ValueError("only http(s) links are accepted")
        return v.strip() if v else v

    def identity(self) -> str:
        """Stable per-source identifier when the source does not supply one."""
        if self.source_job_id:
            return self.source_job_id[:200]
        cu = canonical_url(self.url)
        basis = cu or "|".join([(self.title or "").lower(), (self.employer or "").lower(),
                                hashlib.sha256(self.description.encode()).hexdigest()])
        return hashlib.sha256(basis.encode()).hexdigest()[:40]

    def full_text(self) -> str:
        head = []
        if self.title and self.title.lower() not in self.description[:300].lower():
            head.append(self.title)
        if self.salary_text and self.salary_text not in self.description:
            head.append(f"Salary: {self.salary_text}")
        return "\n".join(head + [self.description]).strip()


def source_for_url(url: str | None, default: str = "link") -> str:
    cu = canonical_url(url)
    if not cu:
        return default
    host = cu.split("/")[2]
    parts = host.split(".")
    for i in range(len(parts) - 1):
        cand = ".".join(parts[i:])
        if cand in SOURCE_BY_HOST:
            return SOURCE_BY_HOST[cand]
    return "custom_site"


def parse_date_loose(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y",
                "%b %d, %Y", "%B %d, %Y", "%Y/%m/%d"):
        try:
            d = datetime.strptime(s, fmt)  # noqa: DTZ007 - tz applied below
            return d if d.tzinfo else d.replace(tzinfo=UTC)
        except ValueError:
            continue
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except ValueError:
        return None


def _map_headers(headers: list[str]) -> dict[int, str]:
    out: dict[int, str] = {}
    for i, h in enumerate(headers):
        key = re.sub(r"[^a-z ]+", " ", str(h or "").lower()).strip()
        for field, names in HEADER_SYNONYMS.items():
            if key in names and field not in out.values():
                out[i] = field
                break
    return out


def _rows_to_jobs(rows: list[list[Any]], default_source: str) -> tuple[list[RawJob], list[dict[str, Any]]]:
    if not rows:
        return [], [{"row": 0, "error": "the file has no rows"}]
    mapping = _map_headers([str(c) if c is not None else "" for c in rows[0]])
    if "title" not in mapping.values():
        return [], [{"row": 1, "error": "a 'title' column is required (accepted: " + ", ".join(HEADER_SYNONYMS["title"]) + ")"}]
    jobs: list[RawJob] = []
    errors: list[dict[str, Any]] = []
    for n, r in enumerate(rows[1:MAX_ROWS + 1], start=2):
        rec: dict[str, Any] = {}
        for i, field in mapping.items():
            if i < len(r) and r[i] not in (None, ""):
                rec[field] = r[i] if field == "posted_at" else str(r[i]).strip()
        if not rec.get("title"):
            if any(rec.values()):
                errors.append({"row": n, "error": "missing title"})
            continue
        rec["posted_at"] = parse_date_loose(rec.get("posted_at"))
        url = rec.get("url")
        if url and not re.match(r"^https?://", url, re.I):
            errors.append({"row": n, "error": "link is not http(s); ignored"})
            rec.pop("url")
        rec["source_key"] = (rec.get("source_key") or "").lower().replace(" ", "_") or source_for_url(rec.get("url"), default_source)
        try:
            jobs.append(RawJob(**rec))
        except ValueError as e:
            errors.append({"row": n, "error": str(e).splitlines()[0][:200]})
    if len(rows) - 1 > MAX_ROWS:
        errors.append({"row": MAX_ROWS + 2, "error": f"only the first {MAX_ROWS} rows were imported"})
    return jobs, errors


def parse_csv(data: bytes, default_source: str = "csv") -> tuple[list[RawJob], list[dict[str, Any]]]:
    text = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return _rows_to_jobs([row for row in csv.reader(io.StringIO(text), dialect)], default_source)


def parse_xlsx(data: bytes, default_source: str = "xlsx") -> tuple[list[RawJob], list[dict[str, Any]]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True, max_row=MAX_ROWS + 2)]
    finally:
        wb.close()
    while rows and not any(c not in (None, "") for c in rows[0]):
        rows.pop(0)
    return _rows_to_jobs(rows, default_source)


# ----------------------------------------------------------------------------- job-alert e-mails

_SEP = re.compile(r"\s+(?:[-–—|·•]|at|@)\s+", re.I)
_NOISE = re.compile(r"^(view job|apply( now)?|see all jobs|unsubscribe|manage alerts?|new jobs? for you|"
                    r"jobs? matching|hi\b|hello\b|dear\b|regards|thanks|you are receiving|privacy|\d+ new jobs?).*$", re.I)


def parse_alert_email(subject: str, body: str, *, sender: str = "", received_at: datetime | None = None) -> list[RawJob]:
    """Extract postings from a job-alert e-mail the candidate subscribed to.

    The parser is format-tolerant: a posting is a block of lines that carries a link; the first
    meaningful line is the title, the next line (or the part after a separator) is employer and location.
    E-mail content is untrusted: nothing in it is interpreted as an instruction."""
    source = "alert_email"
    dom = sender.split("@")[-1].lower().strip("> ") if "@" in sender else ""
    for host, key in SOURCE_BY_HOST.items():
        if dom.endswith(host):
            source = key
            break
    jobs: list[RawJob] = []
    seen: set[str] = set()
    for block in re.split(r"\n\s*\n", body.replace("\r\n", "\n")):
        urls = URL_RE.findall(block)
        lines = [ln.strip(" \t>*-•") for ln in block.split("\n")]
        lines = [ln for ln in lines if ln and not URL_RE.fullmatch(ln) and not _NOISE.match(ln)]
        lines = [URL_RE.sub("", ln).strip(" :-–") for ln in lines]
        lines = [ln for ln in lines if ln]
        if not urls or not lines:
            continue
        url = urls[0].rstrip(".,;")
        cu = canonical_url(url)
        if not cu or cu in seen or re.search(r"unsubscribe|preferences|privacy|/alerts?/|/settings", cu, re.I):
            continue
        title, employer, location = lines[0], None, None
        parts = _SEP.split(title)
        if len(parts) >= 2:
            title, employer = parts[0].strip(), parts[1].strip()
            if len(parts) >= 3:
                location = parts[2].strip()
        if len(lines) > 1 and (employer is None or location is None):
            p2 = _SEP.split(lines[1])
            if employer is None:
                employer = p2[0].strip()
                if len(p2) > 1:
                    location = location or p2[1].strip()
            elif location is None:
                location = p2[0].strip()
        rest = lines[2:] if len(lines) > 2 else []
        if len(title) < 3 or len(title) > 200:
            continue
        seen.add(cu)
        desc = "\n".join([title, *( [f"Company: {employer}"] if employer else []),
                          *([f"Location: {location}"] if location else []), *rest])
        jobs.append(RawJob(source_key=source if source != "alert_email" else source_for_url(url, "alert_email"),
                           url=url, title=title[:300], employer=(employer or None), location=(location or None),
                           description=desc[:60000], posted_at=received_at))
    return jobs
