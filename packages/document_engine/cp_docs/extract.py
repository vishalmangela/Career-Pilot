"""Deterministic fact extraction from career documents, plus conflict detection.

Every extracted fact carries the page it came from and the exact excerpt that supports it, so a
reviewer can check it against the source before verifying it. Extraction never invents: a field
that is not present in the text is simply absent.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from cp_contracts.taxonomy import (
    CERT_BY_KEY,
    SKILL_BY_KEY,
    find_certs,
    find_cities,
    find_industries,
    find_skills,
    normalize_employer,
)

from .parse import Page

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE = rf"(?:{_MON}\.?\s*[’',]?\s*\d{{2,4}}|\d{{1,2}}\s*[/.-]\s*\d{{4}}|(?:19|20)\d{{2}})"
_PRESENT = r"(?:present|current|currently|till\s*date|to\s*date|now|ongoing|today)"
RANGE_RE = re.compile(rf"(?P<a>{_DATE})\s*(?:–|—|-|to|until|till|upto|up to)\s*(?P<b>{_DATE}|{_PRESENT})", re.I)
SINGLE_DATE_RE = re.compile(_DATE, re.I)

HEADINGS: dict[str, tuple[str, ...]] = {
    "summary": ("summary", "professional summary", "executive summary", "profile", "career summary",
                "career objective", "objective", "about me", "about", "executive profile", "career profile"),
    "experience": ("experience", "work experience", "professional experience", "employment history",
                   "career history", "work history", "employment", "career experience", "experience summary",
                   "professional background"),
    "education": ("education", "academic qualifications", "academics", "educational qualifications",
                  "qualifications", "academic background", "education and training"),
    "certifications": ("certifications", "certification", "certificates", "licenses and certifications",
                       "professional certifications", "credentials", "training and certifications",
                       "licenses & certifications"),
    "skills": ("skills", "technical skills", "core competencies", "key skills", "areas of expertise",
               "core skills", "technical expertise", "competencies", "skill set", "technology stack",
               "tools and technologies", "expertise"),
    "projects": ("projects", "key projects", "notable projects", "selected projects", "project experience",
                 "case studies"),
    "achievements": ("achievements", "key achievements", "awards", "awards and recognition", "accomplishments",
                     "honors", "honours", "recognition", "career highlights", "highlights"),
    "personal": ("personal details", "personal information", "personal profile", "languages", "references",
                 "declaration", "interests", "hobbies"),
}
_HEAD_LOOKUP = {name: sec for sec, names in HEADINGS.items() for name in names}

TITLE_WORDS = re.compile(
    r"\b(head|director|manager|president|vp|avp|svp|lead|leader|architect|engineer|consultant|analyst|officer|"
    r"administrator|specialist|associate|executive|cio|cto|principal|partner|founder|advisor|coordinator|"
    r"supervisor|developer|trainee|intern)\b", re.I)
ORG_WORDS = re.compile(
    r"\b(ltd|limited|pvt|private|inc|llc|llp|corp|corporation|technologies|technology|solutions|services|systems|"
    r"consulting|consultancy|bank|group|labs|software|infotech|infosystems|networks|communications|industries|"
    r"enterprises|global|international|university|college|institute)\b\.?", re.I)
BULLET_RE = re.compile(r"^\s*(?:[•●▪■◦○∙·*\-–—➢➤►✓✔]|\d{1,2}[.)])\s+")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<![\w/.-])(\+?\d[\d\s().-]{8,16}\d)(?![\w/-])")
LINKEDIN_RE = re.compile(r"(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?", re.I)
URL_RE = re.compile(r"https?://[^\s)>\]]+", re.I)
YEARS_RE = re.compile(
    r"(?<![\w.])(\d{1,2})(?:\.\d)?\s*\+?\s*(?:years|yrs)\b(?:\s+of)?(?:\s+(?:overall|total|rich|extensive|progressive|"
    r"professional|it|industry|relevant|hands-on|diverse))*\s*(?:experience|exp\b|in\b|across\b)?", re.I)
LEAD_YEARS_RE = re.compile(
    r"(?<![\w.])(\d{1,2})\s*\+?\s*(?:years|yrs)\b[^.\n]{0,40}?\b(?:leadership|leading|managerial|people management|"
    r"management roles?|senior management|team management)\b|"
    r"\b(?:leadership|managerial|people management)\b[^.\n]{0,30}?(?<![\w.])(\d{1,2})\s*\+?\s*(?:years|yrs)\b", re.I)
TEAM_RE = re.compile(
    r"\b(?:team|teams|organisation|organization|workforce|staff|headcount)\s+of\s+(?:over\s+|more than\s+|about\s+|"
    r"approximately\s+|~)?(\d{1,5})\s*\+?|"
    r"(?<![\w.])(\d{1,5})\s*\+?\s*(?:-\s*)?(?:member|person|people|engineers?|professionals|resources|staff|fte|ftes|"
    r"associates|employees)\b(?:[^.\n]{0,20}\bteam\b)?", re.I)
METRIC_RE = re.compile(
    r"(?:(?:₹|rs\.?|inr|usd|\$|€|£)\s*\d[\d,.]*\s*(?:k|m|mn|million|bn|billion|cr|crore|crores|lakh|lakhs|l)?\b"
    r"|\d[\d,.]*\s*(?:%|percent\b|x\b|mn\b|million\b|billion\b|crore\b|crores\b|cr\b|lakh\b|lakhs\b)"
    r"|\d[\d,.]*\s*\+?\s*(?:servers|vms|virtual machines|workloads|applications|apps|customers|clients|"
    r"subscriptions|accounts|sites|countries|datacenters|data centers|users|incidents|tickets|nodes|clusters|"
    r"engineers|members|people|hours|minutes|days|weeks|months)\b)", re.I)
DEGREES: list[tuple[str, str, re.Pattern[str]]] = [
    ("doctorate", "Doctorate", re.compile(r"\b(ph\.?\s?d|doctorate|doctor of philosophy)\b", re.I)),
    ("master", "Master's degree", re.compile(
        r"\b(m\.?\s?b\.?\s?a|m\.?\s?tech|m\.?\s?e\b|m\.?\s?sc|m\.?\s?c\.?\s?a|m\.?\s?s\b|master(?:'s)? of|masters? in|"
        r"post[- ]graduate|pgdm|pgdba|executive mba|m\.?\s?com)\b\.?", re.I)),
    ("bachelor", "Bachelor's degree", re.compile(
        r"\b(b\.?\s?sc|b\.?\s?e\b|b\.?\s?tech|b\.?\s?c\.?\s?a|b\.?\s?com|b\.?\s?a\b|b\.?\s?s\b|bachelor(?:'s)? of|"
        r"bachelors? in|b\.?\s?b\.?\s?a|graduate in|graduation)\b\.?", re.I)),
    ("diploma", "Diploma", re.compile(r"\b(diploma|polytechnic)\b", re.I)),
]
EXPIRY_RE = re.compile(
    rf"\b(?:valid\s+(?:until|till|through|to|upto)|expires?(?:\s+on)?|expiry(?:\s+date)?|expiration(?:\s+date)?|"
    rf"valid\s+thru)\s*[:\-]?\s*({_DATE}|\d{{1,2}}[/.-]\d{{1,2}}[/.-]\d{{2,4}})", re.I)
ISSUED_RE = re.compile(rf"\b(?:issued|obtained|earned|certified|completed|awarded)(?:\s+(?:on|in))?\s*[:\-]?\s*({_DATE})",
                       re.I)


@dataclass
class ExtractedFact:
    fact_type: str
    title: str
    statement: str
    page: int
    excerpt: str
    confidence: float
    topic: str | None = None
    value: dict[str, Any] = field(default_factory=dict)
    start_date: date | None = None
    end_date: date | None = None
    is_current: bool = False
    expires_on: date | None = None

    def content_key(self) -> str:
        basis = f"{self.fact_type}|{self.title.lower()}|{self.start_date}|{self.end_date}|{self.statement.lower()}"
        return hashlib.sha256(basis.encode()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("start_date", "end_date", "expires_on"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


# ----------------------------------------------------------------------------- dates


def parse_date(token: str, *, end: bool = False) -> tuple[date, str] | None:
    """Parse one date token. Returns ``(date, precision)`` with precision ``month`` or ``year``.
    Year-only tokens become 1 January (start) or 31 December (end)."""
    t = token.strip().lower().replace("’", "'")
    mm = re.fullmatch(rf"({_MON})\.?\s*[',]?\s*(\d{{2,4}})", t, re.I)
    if mm:
        mon = MONTHS[mm.group(1)[:3]]
        yr = int(mm.group(2))
        if yr < 100:
            yr += 2000 if yr <= (date.today().year % 100) + 1 else 1900
        return _month_edge(yr, mon, end), "month"
    mm = re.fullmatch(r"(\d{1,2})\s*[/.-]\s*(\d{4})", t)
    if mm and 1 <= int(mm.group(1)) <= 12:
        return _month_edge(int(mm.group(2)), int(mm.group(1)), end), "month"
    mm = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", t)
    if mm:
        d, mo, yr = int(mm.group(1)), int(mm.group(2)), int(mm.group(3))
        if yr < 100:
            yr += 2000
        try:
            return date(yr, mo, d), "day"
        except ValueError:
            return None
    mm = re.fullmatch(r"((?:19|20)\d{2})", t)
    if mm:
        yr = int(mm.group(1))
        return (date(yr, 12, 31) if end else date(yr, 1, 1)), "year"
    return None


def _month_edge(year: int, month: int, end: bool) -> date:
    if not 1950 <= year <= 2100:
        year = max(1950, min(2100, year))
    if not end:
        return date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def parse_range(text: str) -> tuple[date, date | None, bool, str, tuple[int, int]] | None:
    """First date range in ``text`` → ``(start, end, is_current, precision, span)``."""
    mm = RANGE_RE.search(text)
    if not mm:
        return None
    a = parse_date(mm.group("a"))
    if not a:
        return None
    b_tok = mm.group("b")
    if re.fullmatch(_PRESENT, b_tok.strip(), re.I):
        return a[0], None, True, a[1], mm.span()
    b = parse_date(b_tok, end=True)
    if not b or b[0] < a[0]:
        return None
    return a[0], b[0], False, ("year" if "year" in (a[1], b[1]) else "month"), mm.span()


def fmt_month(d: date | None) -> str:
    return d.strftime("%b %Y") if d else "Present"


# ----------------------------------------------------------------------------- sectioning


@dataclass
class Line:
    page: int
    text: str
    section: str = "header"


def _heading(line: str) -> str | None:
    s = line.strip().strip(":").strip()
    if not s or len(s) > 45:
        return None
    key = re.sub(r"[^a-z& ]", "", s.lower()).replace("&", "and")
    key = re.sub(r"\s+", " ", key).strip()
    if key in _HEAD_LOOKUP and (s.isupper() or s.istitle() or len(s.split()) <= 4):
        return _HEAD_LOOKUP[key]
    return None


def lines_of(pages: list[Page]) -> list[Line]:
    out: list[Line] = []
    section = "header"
    for p in pages:
        for raw in p.text.split("\n"):
            if not raw.strip():
                continue
            h = _heading(raw)
            if h:
                section = h
                continue
            out.append(Line(p.page_no, raw.rstrip(), section))
    return out


def _excerpt(text: str, start: int = 0, end: int | None = None, width: int = 160) -> str:
    end = len(text) if end is None else end
    a = max(0, start - 40)
    b = min(len(text), max(end + 60, a + width))
    snippet = text[a:b].strip()
    return re.sub(r"\s+", " ", snippet)[:300]


# ----------------------------------------------------------------------------- extractors


STRONG_ORG = re.compile(r"\b(ltd|limited|pvt|private|inc|llc|llp|corp|corporation|plc|gmbh|bank|university|college)\b\.?",
                        re.I)


def _split_fields(text: str) -> list[str]:
    """Split a role header into fragments. Pipes and wide gaps are field separators; a dash is only a
    separator when no stronger separator is present, so "Senior Manager – Infrastructure Operations"
    stays one title."""
    strip = " ,;:()[]-–—|"
    if re.search(r"[|•·\t]|\s{3,}", text):
        parts = re.split(r"\s*[|•·]\s*|\t+|\s{3,}", text)
    else:
        parts = re.split(r"\s+[–—]\s+|\s+-\s+|\s+@\s+|\s+at\s+(?=[A-Z])|,\s*(?=[A-Z])", text)
    return [p.strip(strip) for p in parts if p and p.strip(strip)]


def _classify(fields: list[str]) -> tuple[str | None, str | None, str | None]:
    """Pick (title, employer, location) from header fragments by scoring each fragment."""
    location = None
    rest: list[str] = []
    for f in fields:
        if location is None and find_cities(f) and len(f.split()) <= 4 and not ORG_WORDS.search(f) \
                and not TITLE_WORDS.search(f):
            location = f
        else:
            rest.append(f)

    def org_score(f: str) -> float:
        return 3.0 * bool(STRONG_ORG.search(f)) + 1.0 * bool(ORG_WORDS.search(f)) - 1.5 * bool(TITLE_WORDS.search(f))

    def title_score(f: str) -> float:
        return 2.0 * bool(TITLE_WORDS.search(f)) - 3.0 * bool(STRONG_ORG.search(f))

    title = employer = None
    if rest:
        best_org = max(rest, key=org_score)
        if org_score(best_org) > 0 or len(rest) > 1:
            if org_score(best_org) > 0 or not TITLE_WORDS.search(best_org):
                employer = best_org
        others = [f for f in rest if f is not employer]
        if others:
            best_title = max(others, key=title_score)
            if title_score(best_title) > 0 or employer is not None:
                title = best_title
            elif employer is None:
                employer = others[0]
        if employer is None and title is None:
            if TITLE_WORDS.search(rest[0]):
                title = rest[0]
            else:
                employer = rest[0]
    return title, employer, location


def _employment(lines: list[Line]) -> list[ExtractedFact]:
    facts: list[ExtractedFact] = []
    exp = [(i, ln) for i, ln in enumerate(lines) if ln.section in ("experience", "header", "summary", "projects")]
    idxs = [i for i, ln in exp if ln.section == "experience" and parse_range(ln.text) and not BULLET_RE.match(ln.text)]
    if not idxs:  # résumés without an "Experience" heading
        idxs = [i for i, ln in exp if parse_range(ln.text) and not BULLET_RE.match(ln.text)
                and (TITLE_WORDS.search(ln.text) or ORG_WORDS.search(ln.text))]
    for n, i in enumerate(idxs):
        ln = lines[i]
        start, end, current, precision, span = parse_range(ln.text)  # type: ignore[misc]
        head = (ln.text[: span[0]] + " " + ln.text[span[1]:]).strip(" ()[],|–—-")
        fields = _split_fields(head)
        ctx_lines = [ln]
        # a header often spans two lines: look one line up and one down (non-bullet, short, no dates)
        prev_ok = i > 0 and lines[i - 1].section == ln.section and not BULLET_RE.match(lines[i - 1].text) \
            and len(lines[i - 1].text) < 90 and not parse_range(lines[i - 1].text) and (n == 0 or i - 1 > idxs[n - 1])
        nxt_ok = i + 1 < len(lines) and lines[i + 1].section == ln.section and not BULLET_RE.match(lines[i + 1].text) \
            and len(lines[i + 1].text) < 90 and not parse_range(lines[i + 1].text) \
            and not lines[i + 1].text.rstrip().endswith(".")
        if len(fields) < 2 and prev_ok:
            fields = _split_fields(lines[i - 1].text) + fields
            ctx_lines.insert(0, lines[i - 1])
        if len(fields) < 2 and nxt_ok:
            fields = fields + _split_fields(lines[i + 1].text)
            ctx_lines.append(lines[i + 1])
        title, employer, location = _classify(fields)
        if not employer and not title:
            continue
        conf = 0.55 + 0.15 * bool(title) + 0.15 * bool(employer) + 0.05 * (precision == "month")
        excerpt = " / ".join(c.text.strip() for c in ctx_lines)[:300]
        statement = f"{title or 'Role'} at {employer or 'employer not stated'}, {fmt_month(start)} – {fmt_month(end)}"
        emp_fact = ExtractedFact(
            "employment", f"{title or 'Role'} — {employer or 'Unknown employer'}", statement, ln.page, excerpt,
            round(min(conf, 0.9), 2), topic=None,
            value={"employer": employer, "employer_key": normalize_employer(employer) if employer else None,
                   "title": title, "location": location, "date_precision": precision},
            start_date=start, end_date=end, is_current=current)
        facts.append(emp_fact)
        # bullets that belong to this role
        stop = idxs[n + 1] if n + 1 < len(idxs) else len(lines)
        for j in range(i + 1, stop):
            b = lines[j]
            if b.section != ln.section or b in ctx_lines:
                continue
            body = BULLET_RE.sub("", b.text).strip()
            if parse_range(b.text) or (len(body) < 25 and not BULLET_RE.match(b.text)):
                continue
            # join wrapped continuation lines
            k = j + 1
            while k < stop and lines[k].section == b.section and not BULLET_RE.match(lines[k].text) \
                    and BULLET_RE.match(b.text) and not parse_range(lines[k].text) and len(lines[k].text) > 3 \
                    and lines[k].page == b.page and lines[k].text.strip()[:1].islower():
                body += " " + lines[k].text.strip()
                k += 1
            if not BULLET_RE.match(b.text) and b.text.strip()[:1].islower():
                continue  # continuation already merged into the previous bullet
            metrics = [mm.group(0).strip() for mm in METRIC_RE.finditer(body)]
            skills = sorted(find_skills(body))
            topic = SKILL_BY_KEY[skills[0]].topic if skills else None
            facts.append(ExtractedFact(
                "achievement", body[:110] + ("…" if len(body) > 110 else ""), body, b.page, body[:300],
                0.7 if metrics else 0.6, topic=topic,
                value={"employer": employer, "employer_key": normalize_employer(employer) if employer else None,
                       "title": title, "metrics": metrics, "skills": skills},
                start_date=start, end_date=end, is_current=current))
    return facts


def _contact(lines: list[Line], pages: list[Page]) -> list[ExtractedFact]:
    facts: list[ExtractedFact] = []
    if not pages:
        return facts
    first = pages[0].text
    head = [ln for ln in lines if ln.page == pages[0].page_no][:8]
    for ln in head:
        s = ln.text.strip()
        words = s.split()
        if (2 <= len(words) <= 4 and all(re.fullmatch(r"[A-Za-z][A-Za-z.'-]*", w) for w in words)
                and not _heading(s) and not TITLE_WORDS.search(s) and not ORG_WORDS.search(s)
                and (s.istitle() or s.isupper())):
            name = " ".join(w.capitalize() if w.isupper() else w for w in words)
            facts.append(ExtractedFact("identity", "Full name", name, ln.page, s, 0.8, value={"name": name}))
            break
    mm = EMAIL_RE.search(first)
    if mm:
        facts.append(ExtractedFact("contact", "Email", mm.group(0), pages[0].page_no,
                                   _excerpt(first, *mm.span()), 0.95, value={"email": mm.group(0).lower()}))
    for mm in PHONE_RE.finditer(first[:1500]):
        digits = re.sub(r"\D", "", mm.group(1))
        if 10 <= len(digits) <= 13 and not re.fullmatch(r"(19|20)\d{2}(19|20)\d{2}.*", digits):
            facts.append(ExtractedFact("contact", "Phone", mm.group(1).strip(), pages[0].page_no,
                                       _excerpt(first, *mm.span()), 0.85, value={"phone": mm.group(1).strip()}))
            break
    mm = LINKEDIN_RE.search(first)
    if mm:
        facts.append(ExtractedFact("contact", "LinkedIn", mm.group(0), pages[0].page_no,
                                   _excerpt(first, *mm.span()), 0.95, value={"linkedin": mm.group(0)}))
    for ln in head:
        cities = find_cities(ln.text)
        if cities and len(ln.text) < 120 and not parse_range(ln.text):
            facts.append(ExtractedFact("contact", "Location", cities[0].title(), ln.page, ln.text.strip()[:200], 0.7,
                                       value={"city": cities[0]}))
            break
    return facts


def _summary(lines: list[Line]) -> list[ExtractedFact]:
    body = [ln for ln in lines if ln.section == "summary"]
    if not body:
        return []
    text = " ".join(BULLET_RE.sub("", ln.text).strip() for ln in body)
    return [ExtractedFact("summary", "Professional summary", text[:1200], body[0].page, text[:300], 0.6)]


def _metrics(pages: list[Page]) -> list[ExtractedFact]:
    facts: list[ExtractedFact] = []
    seen: set[tuple[str, Any]] = set()
    for p in pages:
        text = p.text
        for mm in LEAD_YEARS_RE.finditer(text):
            yrs = int(mm.group(1) or mm.group(2))
            if 1 <= yrs <= 45 and ("leadership_years", yrs) not in seen:
                seen.add(("leadership_years", yrs))
                facts.append(ExtractedFact(
                    "metric", "Leadership experience", f"{yrs}+ years in leadership roles", p.page_no,
                    _excerpt(text, *mm.span()), 0.75, topic="leadership",
                    value={"metric": "leadership_years", "number": yrs}))
        lead_spans = [mm.span() for mm in LEAD_YEARS_RE.finditer(text)]
        for mm in YEARS_RE.finditer(text):
            if any(a <= mm.start() < b for a, b in lead_spans):
                continue
            tail = text[mm.start(): mm.end() + 50].lower()
            if "experience" not in tail and "exp" not in tail:
                continue
            yrs = int(mm.group(1))
            ctx = text[max(0, mm.start() - 60): mm.end() + 70].lower()
            # "8 years of experience in Azure" is skill tenure, not total experience
            overall = bool(re.search(r"\b(overall|total|career|professional|industry|it industry|of experience\b(?! in))", ctx)) \
                or p.page_no == 1 and mm.start() < 900
            if 1 <= yrs <= 50 and overall and ("total_experience_years", yrs) not in seen:
                seen.add(("total_experience_years", yrs))
                facts.append(ExtractedFact(
                    "metric", "Total experience", f"{yrs}+ years of professional experience", p.page_no,
                    _excerpt(text, *mm.span()), 0.75, value={"metric": "total_experience_years", "number": yrs}))
        for mm in TEAM_RE.finditer(text):
            n = int(mm.group(1) or mm.group(2))
            ctx = text[max(0, mm.start() - 80): mm.end() + 40].lower()
            if n >= 3 and re.search(r"\b(led|lead|leading|manag|head|built|build|mentor|direct|oversee|oversaw|team)", ctx) \
                    and ("team_size", n) not in seen:
                seen.add(("team_size", n))
                facts.append(ExtractedFact(
                    "metric", "Team size", f"Led a team of {n}", p.page_no, _excerpt(text, *mm.span()), 0.65,
                    topic="leadership", value={"metric": "team_size", "number": n}))
    return facts


def _education(lines: list[Line]) -> list[ExtractedFact]:
    facts: list[ExtractedFact] = []
    seen: set[str] = set()
    pool = [ln for ln in lines if ln.section == "education"] or [
        ln for ln in lines if ln.section in ("header", "personal") and any(p.search(ln.text) for _, _, p in DEGREES)]
    for i, ln in enumerate(pool):
        for level, label, pat in DEGREES:
            mm = pat.search(ln.text)
            if not mm:
                continue
            text = ln.text.strip()
            key = re.sub(r"\W+", "", text.lower())[:60]
            if key in seen:
                break
            seen.add(key)
            ctx = text + (" " + pool[i + 1].text.strip() if i + 1 < len(pool) and len(text) < 60 else "")
            years = [int(y) for y in re.findall(r"\b((?:19|20)\d{2})\b", ctx)]
            inst = next((f for f in _split_fields(ctx) if re.search(r"\b(university|college|institute|school|iit|iim|nit)\b", f, re.I)), None)
            facts.append(ExtractedFact(
                "education", BULLET_RE.sub("", text)[:200], BULLET_RE.sub("", ctx)[:300], ln.page, ctx[:300], 0.8,
                value={"level": level, "level_label": label, "institution": inst,
                       "year": max(years) if years else None, "degree_text": mm.group(0)},
                end_date=date(max(years), 12, 31) if years else None))
            break
    return facts


def _certifications(lines: list[Line], pages: list[Page], today: date) -> list[ExtractedFact]:
    facts: list[ExtractedFact] = []
    seen: set[str] = set()
    cert_lines = [ln for ln in lines if ln.section == "certifications"]
    pool = cert_lines or [ln for ln in lines if re.search(r"\bcertif", ln.text, re.I)]
    for ln in pool:
        hits = find_certs(ln.text)
        for key in hits:
            if key in seen:
                continue
            seen.add(key)
            cert = CERT_BY_KEY[key]
            exp = EXPIRY_RE.search(ln.text)
            issued = ISSUED_RE.search(ln.text)
            expires = parse_date(exp.group(1), end=True)[0] if exp and parse_date(exp.group(1), end=True) else None
            issued_on = parse_date(issued.group(1))[0] if issued and parse_date(issued.group(1)) else None
            if issued_on is None and not exp:
                yrs = [int(y) for y in re.findall(r"\b((?:19|20)\d{2})\b", ln.text)]
                if yrs:
                    issued_on = date(max(yrs), 1, 1)
            facts.append(ExtractedFact(
                "certification", cert.label, BULLET_RE.sub("", ln.text).strip()[:300], ln.page, ln.text.strip()[:300],
                0.85, topic=cert.topic,
                value={"cert_key": key, "issued_on": issued_on.isoformat() if issued_on else None,
                       "typical_validity_months": cert.typical_validity_months,
                       "expiry_stated": bool(expires)},
                start_date=issued_on, expires_on=expires))
        if not hits and ln.section == "certifications":
            body = BULLET_RE.sub("", ln.text).strip()
            if 6 < len(body) < 160 and body.lower() not in seen:
                seen.add(body.lower())
                exp = EXPIRY_RE.search(body)
                expires = parse_date(exp.group(1), end=True)[0] if exp and parse_date(exp.group(1), end=True) else None
                facts.append(ExtractedFact("certification", body[:200], body, ln.page, body, 0.6,
                                           value={"cert_key": None, "expiry_stated": bool(expires)},
                                           expires_on=expires))
    return facts


def _skills(pages: list[Page], lines: list[Line]) -> list[ExtractedFact]:
    facts: list[ExtractedFact] = []
    seen: set[str] = set()
    skill_section_pages = {ln.page for ln in lines if ln.section == "skills"}
    for p in pages:
        for key, hits in find_skills(p.text).items():
            if key in seen:
                continue
            seen.add(key)
            sk = SKILL_BY_KEY[key]
            s, e, _ = hits[0]
            mentions = len(hits)
            conf = min(0.9, 0.55 + 0.05 * mentions + (0.1 if p.page_no in skill_section_pages else 0))
            facts.append(ExtractedFact(
                "skill", sk.label, f"Experience with {sk.label}", p.page_no, _excerpt(p.text, s, e), round(conf, 2),
                topic=sk.topic, value={"skill_key": key, "kind": sk.kind, "mentions_on_page": mentions}))
    return facts


def _industries(pages: list[Page]) -> list[ExtractedFact]:
    facts: list[ExtractedFact] = []
    seen: set[str] = set()
    for p in pages:
        for ind in find_industries(p.text):
            if ind in seen:
                continue
            seen.add(ind)
            from cp_contracts.taxonomy import INDUSTRIES, INDUSTRY_LABELS, term_regex

            mm = term_regex(INDUSTRIES[ind]).search(p.text)
            label = INDUSTRY_LABELS.get(ind, ind.replace("_", " ").title())
            facts.append(ExtractedFact(
                "industry", label, f"Experience in the {label} sector",
                p.page_no, _excerpt(p.text, *(mm.span() if mm else (0, 0))), 0.55, value={"industry_key": ind}))
    return facts


def extract_facts(pages: list[Page], *, doc_kind: str = "resume", today: date | None = None) -> list[ExtractedFact]:
    """Extract source-traceable facts. Certificates and letters use the same pipeline; sections that
    do not apply simply yield nothing."""
    today = today or date.today()
    pages = [p for p in pages if p.text.strip()]
    if not pages:
        return []
    lines = lines_of(pages)
    facts: list[ExtractedFact] = []
    if doc_kind in ("resume", "profile_export", "portfolio"):
        facts += _contact(lines, pages)
        facts += _summary(lines)
        facts += _employment(lines)
        facts += _education(lines)
        facts += _metrics(pages)
        facts += _industries(pages)
    elif doc_kind == "education":
        facts += _education([Line(ln.page, ln.text, "education") for ln in lines])
    elif doc_kind in ("letter", "review"):
        facts += _employment(lines)
        facts += _metrics(pages)
    facts += _certifications(lines if doc_kind != "certificate" else [Line(ln.page, ln.text, "certifications") for ln in lines],
                             pages, today)
    if doc_kind != "education":
        facts += _skills(pages, lines)
    # de-duplicate within the document
    out: list[ExtractedFact] = []
    keys: set[str] = set()
    for f in facts:
        k = f.content_key()
        if k not in keys:
            keys.add(k)
            out.append(f)
    return out


# ----------------------------------------------------------------------------- conflicts


@dataclass
class FactView:
    """Minimal read model of a stored fact for conflict detection."""

    id: str
    fact_type: str
    title: str
    value: dict[str, Any]
    start_date: date | None
    end_date: date | None
    is_current: bool
    expires_on: date | None
    status: str
    source_document_id: str | None = None


@dataclass
class Conflict:
    kind: str  # date_conflict | overlap | expired_credential | metric_inconsistency
    fact_ids: list[str]
    description: str

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.kind}|{'|'.join(sorted(self.fact_ids))}".encode()).hexdigest()


def _same_role(a: FactView, b: FactView) -> bool:
    ta, tb = (a.value.get("title") or "").lower(), (b.value.get("title") or "").lower()
    if not ta or not tb:
        return True
    wa, wb = set(re.findall(r"[a-z]+", ta)), set(re.findall(r"[a-z]+", tb))
    return bool(wa & wb) and len(wa & wb) / max(1, min(len(wa), len(wb))) >= 0.5


def detect_conflicts(facts: list[FactView], today: date | None = None, *, overlap_tolerance_days: int = 45,
                     tenure_tolerance_years: float = 2.0) -> list[Conflict]:
    today = today or date.today()
    live = [f for f in facts if f.status != "rejected"]
    out: list[Conflict] = []
    emp = [f for f in live if f.fact_type == "employment" and f.start_date]

    # 1. same employer + same role stated with different dates (usually across two documents)
    for i, a in enumerate(emp):
        for b in emp[i + 1:]:
            ka, kb = a.value.get("employer_key"), b.value.get("employer_key")
            if not ka or ka != kb or not _same_role(a, b):
                continue
            ea, eb = a.end_date or today, b.end_date or today
            start_gap = abs((a.start_date - b.start_date).days)  # type: ignore[operator]
            end_gap = abs((ea - eb).days) if not (a.is_current and b.is_current) else 0
            year_only = "year" in (a.value.get("date_precision"), b.value.get("date_precision"))
            tol = 366 if year_only else 31
            if start_gap > tol or end_gap > tol or a.is_current != b.is_current and end_gap > tol:
                out.append(Conflict(
                    "date_conflict", [a.id, b.id],
                    f"Employment at {a.value.get('employer')} is stated as {fmt_month(a.start_date)} – "
                    f"{fmt_month(a.end_date)} in one source and {fmt_month(b.start_date)} – "
                    f"{fmt_month(b.end_date)} in another."))

    # 2. overlapping tenures at different employers
    conflicting_pairs = {tuple(sorted(c.fact_ids)) for c in out}
    for i, a in enumerate(emp):
        for b in emp[i + 1:]:
            ka, kb = a.value.get("employer_key"), b.value.get("employer_key")
            if not ka or not kb or ka == kb or tuple(sorted([a.id, b.id])) in conflicting_pairs:
                continue
            lo = max(a.start_date, b.start_date)  # type: ignore[type-var]
            hi = min(a.end_date or today, b.end_date or today)
            days = (hi - lo).days
            if days > overlap_tolerance_days:
                out.append(Conflict(
                    "overlap", [a.id, b.id],
                    f"{a.value.get('employer')} ({fmt_month(a.start_date)} – {fmt_month(a.end_date)}) overlaps "
                    f"{b.value.get('employer')} ({fmt_month(b.start_date)} – {fmt_month(b.end_date)}) by about "
                    f"{round(days / 30.4)} month(s)."))

    # 3. expired credentials
    for f in live:
        if f.fact_type == "certification" and f.expires_on and f.expires_on < today:
            out.append(Conflict("expired_credential", [f.id],
                                f"{f.title} expired on {f.expires_on.isoformat()}."))

    # 4. inconsistent metrics
    by_metric: dict[str, list[FactView]] = {}
    for f in live:
        if f.fact_type == "metric" and f.value.get("metric") in ("total_experience_years", "leadership_years"):
            by_metric.setdefault(f.value["metric"], []).append(f)
    for metric, group in by_metric.items():
        nums = sorted({int(g.value.get("number", 0)) for g in group})
        if len(nums) > 1 and nums[-1] - nums[0] >= 2:
            out.append(Conflict(
                "metric_inconsistency", [g.id for g in group],
                f"{metric.replace('_', ' ').capitalize()} is stated with different values: "
                f"{', '.join(str(n) for n in nums)}."))
    stated = [f for f in by_metric.get("total_experience_years", [])]
    if stated and emp:
        first = min(f.start_date for f in emp)  # type: ignore[type-var]
        span = (today - first).days / 365.25
        for f in stated:
            n = float(f.value.get("number", 0))
            if n - span > tenure_tolerance_years:
                out.append(Conflict(
                    "metric_inconsistency", [f.id, *[e.id for e in emp]],
                    f"Stated total experience ({n:g} years) exceeds the span of the listed employment history "
                    f"({span:.1f} years from {fmt_month(first)})."))
    lead = by_metric.get("leadership_years", [])
    if lead and stated:
        worst = max(int(f.value.get("number", 0)) for f in lead)
        least_total = min(int(f.value.get("number", 0)) for f in stated)
        if worst > least_total:
            out.append(Conflict(
                "metric_inconsistency", [f.id for f in lead + stated],
                f"Leadership tenure ({worst} years) is longer than total experience ({least_total} years)."))
    # stable order, unique fingerprints
    uniq: dict[str, Conflict] = {}
    for c in out:
        uniq.setdefault(c.fingerprint, c)
    return list(uniq.values())
