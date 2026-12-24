"""JD analysis: turn a job description into structured, source-quoted requirements.

Deterministic. Anything the JD does not state stays ``None`` / empty so that scoring can report it
as unknown instead of assuming a value. The JD is untrusted input: this module only reads fields
out of it and records instruction-like text as injection findings.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from cp_contracts.taxonomy import (
    CERT_BY_KEY,
    COUNTRY_OF_CITY,
    SKILL_BY_KEY,
    find_certs,
    find_cities,
    find_industries,
    find_skills,
    normalize_title,
    seniority_of,
)
from cp_policies.scoring import JobFacts
from pydantic import BaseModel, Field

from .safety import screen

_NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
         "ten": 10, "twelve": 12, "fifteen": 15, "eighteen": 18, "twenty": 20}
SECTION_RE: list[tuple[str, re.Pattern[str]]] = [
    ("preferred", re.compile(r"^\W*(good to have|nice to have|preferred( qualifications| skills)?|desirable|bonus|"
                             r"plus points?|added advantage|what would be a plus)\b", re.I)),
    ("mandatory", re.compile(r"^\W*(requirements?|must[- ]haves?|required( skills| qualifications)?|"
                             r"qualifications?|what you need|what we need|who you are|essential( skills)?|"
                             r"mandatory( skills)?|key skills|skills required|eligibility|"
                             r"minimum qualifications|basic qualifications|candidate profile|desired profile)\b",
                             re.I)),
    ("responsibilities", re.compile(r"^\W*(responsibilities|key responsibilities|what you(’|')?ll do|"
                                    r"what you will do|role( overview| description| and responsibilities)?|"
                                    r"about the role|the role|job description|duties|scope)\b", re.I)),
    ("about", re.compile(r"^\W*(about (us|the company|the employer|\w+)|company overview|who we are|benefits|perks|"
                         r"why join us|what we offer|compensation)\b", re.I)),
]
PREF_INLINE = re.compile(r"\b(good to have|nice to have|preferred|preferably|desirable|a plus|is a plus|bonus|"
                         r"added advantage|advantageous|optional|ideally)\b", re.I)
MUST_INLINE = re.compile(r"\b(must have|must-have|must possess|mandatory|required|essential|need to have|"
                         r"should have|minimum)\b", re.I)
HARD_INLINE = re.compile(r"\b(is mandatory|are mandatory|mandatory\b|is a must|non-negotiable|strictly required|"
                         r"will not be considered|only candidates)\b", re.I)
YEARS = re.compile(
    r"(?:(?:minimum|min\.?|at least|over|more than)\s+(?:of\s+)?)?(?<![\w.])(\d{1,2})(?:\s*(?:-|–|to)\s*(\d{1,2}))?\s*\+?"
    r"\s*(?:years|yrs)\b", re.I)
LEADERSHIP_CTX = re.compile(r"\b(leadership|leading|managerial|people management|managing teams?|team management|"
                            r"senior management|management experience|in a leadership|heading|leading teams?)\b", re.I)
TEAM = re.compile(r"\b(?:teams?|organi[sz]ation|workforce)\s+of\s+(?:over\s+|more than\s+|about\s+)?(\d{1,5})\s*\+?|"
                  r"(?<![\w.])(\d{2,5})\s*\+?\s*(?:-\s*)?(?:member|person|people|engineers?|professionals|resources|fte)\b",
                  re.I)
LABEL = re.compile(r"^\s*(employer|company|organi[sz]ation|client|hiring company)\s*[:\-–]\s*(.+)$", re.I)
TITLE_LABEL = re.compile(r"^\s*(job title|title|role|position|designation)\s*[:\-–]\s*(.+)$", re.I)
LOC_LABEL = re.compile(r"^\s*(location|job location|work location|base location|city)\s*[:\-–]\s*(.+)$", re.I)
POSTED = re.compile(r"\bposted\s*(?:on)?\s*[:\-]?\s*(?:(\d{1,3}|a|an|one|two|three|four|five|six|seven)\s+"
                    r"(minute|hour|day|week|month)s?\s+ago|(today|yesterday|just now)|"
                    r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{4}-\d{2}-\d{2}))", re.I)
SALARY = re.compile(
    r"(?P<cur>₹|rs\.?|inr|usd|\$|sgd|aed|gbp|£|eur|€)?\s*(?P<a>\d[\d,.]*)\s*(?P<ua>k|lpa|lakhs?|lacs?|l|cr|crores?|"
    r"million|mn)?\s*(?:-|–|to)\s*(?P<cur2>₹|rs\.?|inr|usd|\$|sgd|aed|gbp|£|eur|€)?\s*(?P<b>\d[\d,.]*)\s*"
    r"(?P<ub>k|lpa|lakhs?|lacs?|l|cr|crores?|million|mn)?\s*(?P<per>per annum|p\.?a\.?|per year|annually|/year|"
    r"per month|/month|ctc|lpa)?", re.I)
SALARY_CTX = re.compile(r"\b(salary|compensation|ctc|package|pay range|remuneration|lpa|per annum|base pay)\b", re.I)
NOTICE = re.compile(r"\bnotice(?:\s+period)?\b[^.\n]{0,40}?(\d{1,3})\s*(days?|weeks?|months?)|"
                    r"\b(?:join|joining)\s+within\s+(\d{1,3})\s*(days?|weeks?|months?)", re.I)
IMMEDIATE = re.compile(r"\bimmediate\s+(joiners?|joining|start)\b", re.I)
WORK_AUTH = re.compile(
    r"\b(?:authori[sz]ed|authori[sz]ation|eligible|right|permit|visa)\b[^.\n]{0,40}\bwork\b[^.\n]{0,20}\bin\s+(?:the\s+)?"
    r"([A-Z][A-Za-z. ]{1,30})|\b(?:must\s+be\s+)?(?:a\s+)?(US|U\.S\.|UK|Singapore|UAE|EU)\s+(?:citizens?|nationals?|"
    r"residents?)\b", re.I)
SPONSOR_NO = re.compile(r"\b(no|not|without|unable to)\b[^.\n]{0,30}\bsponsor|sponsorship\b[^.\n]{0,20}\b(not|un)\s*"
                        r"available|sponsorship is not", re.I)
SPONSOR_YES = re.compile(r"\b(visa\s+)?sponsorship\s+(is\s+)?(available|provided|offered)\b", re.I)
DEGREE_REQ = re.compile(
    r"\b(bachelor(?:'s|’s)?|b\.?\s?e\b|b\.?\s?tech|graduate|graduation|master(?:'s|’s)?|m\.?\s?tech|mba|post[- ]graduate|"
    r"ph\.?d)\b[^.\n]{0,60}\b(required|mandatory|must|essential)\b|\b(required|mandatory|must have)\b[^.\n]{0,40}"
    r"\b(bachelor|master|mba|ph\.?d|graduate)", re.I)
COUNTRY_ALIASES = {"united states": "usa", "usa": "usa", "us": "usa", "u.s.": "usa", "america": "usa",
                   "uk": "uk", "united kingdom": "uk", "singapore": "singapore", "uae": "uae", "dubai": "uae",
                   "india": "india", "eu": "eu", "europe": "eu", "canada": "canada", "australia": "australia",
                   "germany": "germany"}


class Req(BaseModel):
    category: str
    key: str
    text: str
    importance: str = "must"
    value: dict[str, Any] = Field(default_factory=dict)
    source_excerpt: str | None = None


class ParsedJD(BaseModel):
    title: str | None = None
    normalized_title: str | None = None
    employer: str | None = None
    location_text: str | None = None
    seniority: str | None = None
    posted_at: datetime | None = None
    facts: JobFacts
    requirements: list[Req]
    terms: dict[str, str] = Field(default_factory=dict)  # skill_key -> wording used in the JD
    injection_flags: list[dict[str, Any]] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    text_hash: str


def _n(tok: str) -> int | None:
    tok = tok.lower()
    return int(tok) if tok.isdigit() else _NUMW.get(tok, 1 if tok in ("a", "an") else None)


def _money(num: str, unit: str | None) -> float | None:
    try:
        v = float(num.replace(",", ""))
    except ValueError:
        return None
    u = (unit or "").lower()
    if u in ("lpa", "l") or u.startswith(("lakh", "lac")):
        return v * 100_000
    if u.startswith("cr"):
        return v * 10_000_000
    if u == "k":
        return v * 1_000
    if u in ("million", "mn"):
        return v * 1_000_000
    return v


def _currency(tok: str | None) -> str | None:
    t = (tok or "").lower().strip(".")
    return {"₹": "INR", "rs": "INR", "inr": "INR", "usd": "USD", "$": "USD", "sgd": "SGD", "aed": "AED",
            "gbp": "GBP", "£": "GBP", "eur": "EUR", "€": "EUR"}.get(t)


def parse_jd(text: str, *, now: datetime | None = None, title: str | None = None, employer: str | None = None,
             location: str | None = None, posted_at: datetime | None = None) -> ParsedJD:
    """Parse a JD. Explicit ``title`` / ``employer`` / ``location`` / ``posted_at`` (for example from a
    structured feed) win over what is inferred from the text."""
    now = now or datetime.now(UTC)
    raw = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.rstrip() for ln in raw.split("\n")]
    nonempty = [ln for ln in lines if ln.strip()]
    flags = screen(raw)
    reqs: list[Req] = []

    # ---- header fields
    for ln in nonempty[:12]:
        mm = TITLE_LABEL.match(ln)
        if mm and not title:
            title = mm.group(2).strip()
        mm = LABEL.match(ln)
        if mm and not employer:
            employer = mm.group(2).strip().rstrip(".")
        mm = LOC_LABEL.match(ln)
        if mm and not location:
            location = mm.group(2).strip()
    if not title and nonempty:
        first = nonempty[0].strip()
        if len(first) <= 120 and not LABEL.match(first):
            title = first
    if not employer:
        mm = re.search(r"^(?:.{0,80}?)\b([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*){0,4})\s*,?\s+(?:an?|is)\b[^.\n]{0,120}\b"
                       r"(?:hiring|looking for|seeking)\b", "\n".join(nonempty[:8]), re.M)
        if mm:
            employer = mm.group(1).strip()
    head_zone = "\n".join(nonempty[:10])
    loc_source = location or head_zone
    cities = find_cities(loc_source)
    work_mode = None
    mode_zone = (location or "") + "\n" + head_zone
    if re.search(r"\b(remote|work from home|wfh|work from anywhere)\b", mode_zone, re.I):
        work_mode = "remote"
    if re.search(r"\bhybrid\b", mode_zone, re.I):
        work_mode = "hybrid"
    elif re.search(r"\b(on-?site|work from office|wfo|in-office|in office)\b", mode_zone, re.I):
        work_mode = "onsite"
    if work_mode is None and re.search(r"\b(fully remote|100% remote|remote role|remote position)\b", raw, re.I):
        work_mode = "remote"
    countries = sorted({COUNTRY_OF_CITY[c] for c in cities if c in COUNTRY_OF_CITY} | {
        v for k, v in COUNTRY_ALIASES.items() if re.search(rf"(?<![A-Za-z]){re.escape(k)}(?![A-Za-z])", loc_source, re.I)
        and (len(k) > 2 or re.search(rf"\b{re.escape(k.upper())}\b", loc_source))})
    if posted_at is None:
        mm = POSTED.search(raw)
        if mm:
            if mm.group(3):
                posted_at = now - (timedelta(days=1) if mm.group(3).lower() == "yesterday" else timedelta())
            elif mm.group(4):
                for fmt in ("%d %B %Y", "%d %b %Y", "%Y-%m-%d"):
                    try:
                        posted_at = datetime.strptime(mm.group(4), fmt).replace(tzinfo=UTC)
                        break
                    except ValueError:
                        continue
            else:
                n = _n(mm.group(1)) or 1
                unit = mm.group(2).lower()
                posted_at = now - {"minute": timedelta(minutes=n), "hour": timedelta(hours=n), "day": timedelta(days=n),
                                   "week": timedelta(weeks=n), "month": timedelta(days=30 * n)}[unit]

    # ---- line-by-line requirements with section awareness
    mandatory: dict[str, str] = {}
    preferred: dict[str, str] = {}
    terms: dict[str, str] = {}
    req_certs: dict[str, str] = {}
    pref_certs: dict[str, str] = {}
    mand_certs: dict[str, str] = {}
    section = "about"
    min_years = max_years = lead_years = hard_min = None
    team_size = None
    leadership_required = None
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        for name, pat in SECTION_RE:
            if pat.match(s) and len(s) < 60:
                section = name
                break
        inline_pref = bool(PREF_INLINE.search(s))
        inline_must = bool(MUST_INLINE.search(s))
        # a line such as "Must have: A, B. Good to have: C" switches importance part-way through
        segments: list[tuple[str, str]] = []
        cut = PREF_INLINE.search(s)
        if inline_must and cut and cut.start() > MUST_INLINE.search(s).start():  # type: ignore[union-attr]
            segments = [(s[: cut.start()], "must"), (s[cut.start():], "preferred")]
        else:
            imp = "preferred" if inline_pref or (section in ("preferred", "responsibilities", "about") and not inline_must) \
                else "must"
            segments = [(s, imp)]
        for seg, imp in segments:
            for key, hits in find_skills(seg).items():
                terms.setdefault(key, hits[0][2])
                (mandatory if imp == "must" else preferred).setdefault(key, s[:240])
            for key in find_certs(seg):
                if imp == "must" and HARD_INLINE.search(seg):
                    mand_certs.setdefault(key, s[:240])
                elif imp == "must" and section == "mandatory" and not re.search(r"\bcertifications?\s*:", seg, re.I):
                    req_certs.setdefault(key, s[:240])
                elif imp == "must":
                    req_certs.setdefault(key, s[:240])
                else:
                    pref_certs.setdefault(key, s[:240])
        # years of experience
        year_hits = list(YEARS.finditer(s))
        for idx, mm in enumerate(year_hits):
            lo = int(mm.group(1))
            hi = int(mm.group(2)) if mm.group(2) else None
            ctx = s[max(0, mm.start() - 50): mm.end() + 70]
            if not re.search(r"\b(experience|exp\b|leadership|leading|managing|management|in a|as a|career)", ctx, re.I):
                continue
            # the words that qualify this number sit between it and the next number on the line
            nxt = year_hits[idx + 1].start() if idx + 1 < len(year_hits) else len(s)
            tail = s[mm.end(): min(nxt, mm.end() + 45)]
            lead_before = s[max(0, mm.start() - 30): mm.start()]
            is_lead = bool(LEADERSHIP_CTX.search(tail)) or (
                bool(LEADERSHIP_CTX.search(lead_before)) and not re.search(r"\b(overall|total)\b", tail, re.I)
                and not re.search(r"\bexperience\b", tail, re.I))
            if is_lead and not re.search(r"\b(overall|total)\b", tail, re.I):
                lead_years = max(lead_years or 0, lo)
                leadership_required = True
                reqs.append(Req(category="leadership", key="leadership_years", text=s[:240],
                                value={"min_years": lo}, source_excerpt=s[:240]))
            else:
                if min_years is None or re.search(r"\b(overall|total)\b", ctx, re.I):
                    min_years, max_years = lo, hi
                    reqs.append(Req(category="experience", key="total_years", text=s[:240],
                                    value={"min_years": lo, "max_years": hi}, source_excerpt=s[:240]))
                if HARD_INLINE.search(s):
                    hard_min = lo
        mm = TEAM.search(s)
        if mm and re.search(r"\b(lead|leading|manage|managing|head|team)\b", s, re.I):
            n = int(mm.group(1) or mm.group(2))
            if n >= 5:
                team_size = max(team_size or 0, n)
                leadership_required = True
                reqs.append(Req(category="leadership", key="team_size", text=s[:240], value={"min_team": n},
                                source_excerpt=s[:240]))

    # skills named both ways count as mandatory only
    for k in list(preferred):
        if k in mandatory:
            preferred.pop(k)
    if title:
        for key, hits in find_skills(title).items():
            terms.setdefault(key, hits[0][2])
            if key not in mandatory:
                preferred.setdefault(key, f"job title: {title}")
    lead_keys = [k for k in [*mandatory, *preferred] if SKILL_BY_KEY[k].kind == "leadership"]
    if leadership_required is None and (seniority_of(title or "") in ("cxo", "vp", "head", "director") or lead_keys):
        leadership_required = True
        reqs.append(Req(category="leadership", key="leadership_expected",
                        text="Leadership is implied by the seniority of the role or the listed skills",
                        importance="must", value={"implied": True}))

    for k, src in mandatory.items():
        reqs.append(Req(category="mandatory_skill", key=k, text=SKILL_BY_KEY[k].label, importance="must",
                        value={"jd_term": terms.get(k)}, source_excerpt=src))
    for k, src in preferred.items():
        reqs.append(Req(category="technical", key=k, text=SKILL_BY_KEY[k].label, importance="preferred",
                        value={"jd_term": terms.get(k)}, source_excerpt=src))
    for k in pref_certs:
        if k in req_certs or k in mand_certs:
            continue
        reqs.append(Req(category="certification", key=k, text=CERT_BY_KEY[k].label, importance="preferred",
                        source_excerpt=pref_certs[k]))
    for k, src in req_certs.items():
        if k not in mand_certs:
            reqs.append(Req(category="certification", key=k, text=CERT_BY_KEY[k].label, importance="must",
                            source_excerpt=src))

    # ---- salary (only where the text clearly talks about pay)
    sal_min = sal_max = None
    sal_cur = sal_per = None
    for ln in lines:
        if not SALARY_CTX.search(ln):
            continue
        mm = SALARY.search(ln)
        if not mm:
            continue
        ua, ub = mm.group("ua"), mm.group("ub")
        a, b = _money(mm.group("a"), ua or ub), _money(mm.group("b"), ub or ua)
        if a is None or b is None or b < a:
            continue
        sal_min, sal_max = a, b
        sal_cur = _currency(mm.group("cur") or mm.group("cur2")) or (
            "INR" if re.search(r"\b(lpa|lakh|lac|crore|cr|ctc)\b", ln, re.I) else None)
        sal_per = "month" if re.search(r"per month|/month", ln, re.I) else "year"
        reqs.append(Req(category="salary", key="range", text=ln.strip()[:240],
                        value={"min": a, "max": b, "currency": sal_cur, "period": sal_per},
                        source_excerpt=ln.strip()[:240]))
        break

    industries = find_industries(raw)
    for ind in industries:
        reqs.append(Req(category="industry", key=ind, text=ind.replace("_", " "), importance="preferred"))
    if cities or work_mode:
        reqs.append(Req(category="location", key="location", text=location or ", ".join(cities) or (work_mode or ""),
                        value={"cities": cities, "work_mode": work_mode, "countries": countries}))

    # ---- hard gates
    max_notice = None
    mm = NOTICE.search(raw)
    if mm:
        n = int(mm.group(1) or mm.group(3))
        unit = (mm.group(2) or mm.group(4)).lower()
        max_notice = n * (30 if unit.startswith("month") else 7 if unit.startswith("week") else 1)
    if IMMEDIATE.search(raw):
        max_notice = min(max_notice, 15) if max_notice is not None else 15
    if max_notice is not None:
        reqs.append(Req(category="eligibility_gate", key="notice_period", text=f"join within {max_notice} days",
                        value={"max_days": max_notice,
                               "note": "'immediate joiners' is interpreted as 15 days" if IMMEDIATE.search(raw) else None}))
    auth: list[str] = []
    for mm in WORK_AUTH.finditer(raw):
        token = (mm.group(1) or mm.group(2) or "").strip().lower().rstrip(".")
        for alias, country in COUNTRY_ALIASES.items():
            if token.startswith(alias) and country not in auth:
                auth.append(country)
    sponsorship = False if SPONSOR_NO.search(raw) else True if SPONSOR_YES.search(raw) else None
    for c in auth:
        reqs.append(Req(category="eligibility_gate", key=f"work_authorization:{c}", text=f"work authorisation for {c}",
                        value={"country": c, "sponsorship": sponsorship}))
    degree = None
    mm = DEGREE_REQ.search(raw)
    if mm:
        token = (mm.group(1) or mm.group(4) or "").lower()
        degree = "doctorate" if "ph" in token else "master" if re.search(r"master|m\.?\s?tech|mba|post", token) else "bachelor"
        reqs.append(Req(category="eligibility_gate", key="degree", text=f"{degree} degree required",
                        value={"level": degree}, source_excerpt=mm.group(0)[:240]))
    if hard_min is not None:
        reqs.append(Req(category="eligibility_gate", key="minimum_experience",
                        text=f"minimum {hard_min} years stated as mandatory", value={"min_years": hard_min}))
    for k, src in mand_certs.items():
        reqs.append(Req(category="eligibility_gate", key=f"certification:{k}", text=f"{CERT_BY_KEY[k].label} mandatory",
                        source_excerpt=src))
    emp_type = "contract" if re.search(r"\b(contract role|contract position|on contract|contractual|c2h|"
                                       r"contract[- ]to[- ]hire|fixed[- ]term)\b", raw, re.I) else (
        "permanent" if re.search(r"\b(permanent|full[- ]time)\b", raw, re.I) else None)

    facts = JobFacts(
        mandatory_skills=list(mandatory), preferred_skills=list(preferred), min_years=min_years, max_years=max_years,
        leadership_required=leadership_required, min_leadership_years=lead_years, min_team_size=team_size,
        industries=industries, locations=cities, countries=countries, work_mode=work_mode, salary_min=sal_min,
        salary_max=sal_max, salary_currency=sal_cur, salary_period=sal_per,
        required_certs=[k for k in req_certs if k not in mand_certs] + list(mand_certs),
        preferred_certs=[k for k in pref_certs if k not in req_certs and k not in mand_certs],
        employment_type=emp_type, work_authorization=auth, sponsorship_available=sponsorship,
        max_notice_days=max_notice, mandatory_degree=degree, hard_min_years=hard_min, mandatory_certs=list(mand_certs),
        employer=employer,
    )
    topics = sorted({SKILL_BY_KEY[k].topic for k in [*mandatory, *preferred]})
    return ParsedJD(
        title=title, normalized_title=normalize_title(title) if title else None, employer=employer,
        location_text=location, seniority=seniority_of(title or ""), posted_at=posted_at, facts=facts,
        requirements=reqs, terms=terms, injection_flags=flags, topics=topics,
        text_hash=hashlib.sha256(re.sub(r"\s+", " ", raw).strip().encode()).hexdigest(),
    )


def diff_jd(old: ParsedJD, new: ParsedJD) -> dict[str, Any]:
    """Structured difference between two JD revisions, used to refresh only the affected preparation."""
    o, n = old.facts, new.facts

    def setdiff(a: list[str], b: list[str]) -> dict[str, list[str]]:
        return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b))}

    changed: dict[str, Any] = {}
    for name in ("min_years", "max_years", "min_leadership_years", "min_team_size", "work_mode", "salary_min",
                 "salary_max", "max_notice_days", "mandatory_degree", "hard_min_years", "employment_type"):
        if getattr(o, name) != getattr(n, name):
            changed[name] = {"from": getattr(o, name), "to": getattr(n, name)}
    skills = {"mandatory": setdiff(o.mandatory_skills, n.mandatory_skills),
              "preferred": setdiff(o.preferred_skills, n.preferred_skills)}
    certs = setdiff([*o.required_certs, *o.preferred_certs], [*n.required_certs, *n.preferred_certs])
    topics = setdiff(old.topics, new.topics)
    affected = sorted({SKILL_BY_KEY[k].topic for part in skills.values() for side in part.values() for k in side}
                      | set(topics["added"]) | set(topics["removed"]))
    return {
        "title": {"from": old.title, "to": new.title} if old.title != new.title else None,
        "skills": skills, "certifications": certs, "topics": topics, "fields": changed,
        "locations": setdiff(o.locations, n.locations),
        "affected_topics": affected,
        "added_skill_keys": sorted(set(skills["mandatory"]["added"]) | set(skills["preferred"]["added"])),
        "removed_skill_keys": sorted((set(o.mandatory_skills) | set(o.preferred_skills))
                                     - (set(n.mandatory_skills) | set(n.preferred_skills))),
        "material": bool(changed or affected or certs["added"] or certs["removed"]
                         or skills["mandatory"]["added"] or skills["mandatory"]["removed"]),
    }
