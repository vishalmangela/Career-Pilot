"""Factual QA: every personal claim must be supported by verified, disclosure-approved facts.

This module is deliberately deterministic and conservative. A claim is *supported* only when every
checkable assertion it makes — a number, a metric, a year, an employer, a certification, a degree or
a skill used as personal experience — appears in the facts it is linked to. Anything else is reported
as unsupported so that it can be removed or sent back to the candidate; it is never silently kept.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from typing import Any

from cp_contracts.taxonomy import CERT_BY_KEY, SKILL_BY_KEY, find_certs, find_skills
from pydantic import BaseModel, Field

from .extract import DEGREES, METRIC_RE, ORG_WORDS


class PFact(BaseModel):
    """Publishable fact: the caller guarantees status == verified and disclosure_approved."""

    id: str
    fact_type: str
    title: str = ""
    statement: str = ""
    topic: str | None = None
    value: dict[str, Any] = Field(default_factory=dict)
    start_date: date | None = None
    end_date: date | None = None
    is_current: bool = False
    expires_on: date | None = None
    confidentiality: str = "public"

    def haystack(self) -> str:
        vals = " ".join(str(v) for v in _flatten(self.value))
        dates = " ".join(str(d.year) for d in (self.start_date, self.end_date, self.expires_on) if d)
        return f"{self.title} {self.statement} {vals} {dates}"


def _flatten(v: Any) -> list[Any]:
    if isinstance(v, dict):
        return [x for val in v.values() for x in _flatten(val)]
    if isinstance(v, (list, tuple)):
        return [x for val in v for x in _flatten(val)]
    return [] if v is None else [v]


NUM_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
FIRST_PERSON_RE = re.compile(
    r"\b(i|i've|i'd|i'm|my|me|mine|we|we've|our|ours|myself)\b", re.I)
ACHIEVEMENT_VERBS = re.compile(
    r"\b(led|lead|leading|managed|manage|managing|headed|built|build|delivered|deliver|reduced|cut|saved|increased|"
    r"improved|grew|achieved|migrated|designed|architected|implemented|launched|drove|owned|own|won|negotiated|"
    r"transformed|automated|established|created|scaled|optimi[sz]ed|spearheaded|oversaw|directed|handled|resolved|"
    r"worked|served|joined|was responsible|am responsible|have \d|had \d|hold|holds|certified|awarded|promoted)\b",
    re.I)
HEDGE_RE = re.compile(
    r"\b(hypothetical|hypothetically|for example|suppose|imagine|in general|typically|generally|a common approach|"
    r"one would|you would|a team would|an engineer would|would typically|best practice|as a rule)\b", re.I)


def _norm_num(tok: str) -> str:
    t = tok.replace(",", "").rstrip(".")
    if "." in t:
        t = t.rstrip("0").rstrip(".")
    return t


def numbers_in(text: str) -> set[str]:
    return {_norm_num(mm.group(0)) for mm in NUM_RE.finditer(text)}


@dataclass
class Assertions:
    numbers: set[str] = field(default_factory=set)
    metrics: list[str] = field(default_factory=list)
    skills: set[str] = field(default_factory=set)
    certs: set[str] = field(default_factory=set)
    degrees: set[str] = field(default_factory=set)
    orgs: set[str] = field(default_factory=set)
    honours: list[str] = field(default_factory=list)  # named awards, titles and distinctions the text claims

    def any(self) -> bool:
        return bool(self.numbers or self.metrics or self.skills or self.certs or self.degrees or self.orgs or self.honours)


ORG_NAME_RE = re.compile(
    r"\b((?:[A-Z][A-Za-z0-9&.'-]*\s+){0,4}(?:Ltd|Limited|Pvt|Inc|LLC|LLP|Corp|Corporation|Technologies|Technology|"
    r"Solutions|Services|Systems|Consulting|Consultancy|Bank|Group|Labs|Software|Infotech|Networks|Industries|"
    r"Enterprises)\b\.?)")


# A sentence that claims a distinction ("won the ... award", "named ...", "recognised as ...") is checked for the
# name of that distinction: a year or a skill that happens to be true elsewhere does not make an invented award true.
HONOUR_RE = re.compile(
    r"\b(awards?|awarded|prize|medal|honou?r(?:ed|s)?|recogni[sz]ed|recognition|fellowship|scholarship|patent(?:s|ed)?|"
    r"keynote|winner|felicitated|named|ranked|won)\b", re.I)
PROPER_PHRASE_RE = re.compile(r"[A-Z][A-Za-z0-9&'-]*(?:\s+(?:(?:of|the|for|and|in)\s+)*[A-Z][A-Za-z0-9&'-]*)*")
_NAME_STOP = {"the", "and", "for", "year", "award", "awards", "prize", "best", "top", "won", "named", "awarded", "received",
              "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
              "november", "december", "also", "with", "from"}


def name_words(phrase: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9&]+", phrase.lower()) if len(w) >= 3 and w not in _NAME_STOP]


def honours_in(text: str, skip: list[tuple[int, int]] | None = None) -> list[str]:
    """Named distinctions claimed in ``text``: the capitalised names in a sentence that has an award-like cue.
    Names already checked as skills, certifications or employers are passed in ``skip``."""
    if not HONOUR_RE.search(text):
        return []
    out: list[str] = []
    for mm in PROPER_PHRASE_RE.finditer(text):
        if any(s0 <= mm.start() and e0 >= mm.end() for s0, e0 in skip or []):
            continue
        parts = mm.group(0).split()
        while parts and (parts[0].lower() in _NAME_STOP or parts[0].lower() in ("of", "in", "i") or HONOUR_RE.fullmatch(parts[0])):
            parts.pop(0)  # "Won the Global ..." at the start of a sentence: the name starts at "Global"
        phrase = " ".join(parts)
        if len(name_words(phrase)) >= 2 or (len(parts) >= 2 and name_words(phrase)):
            out.append(phrase)
    return out


def honours_missing(honours: list[str], hay_low: str) -> list[str]:
    return [h for h in honours if any(not re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", hay_low) for w in name_words(h))]


def assertions_in(text: str) -> Assertions:
    a = Assertions()
    a.metrics = [mm.group(0).strip() for mm in METRIC_RE.finditer(text)]
    a.numbers = numbers_in(text)
    skill_hits = find_skills(text)
    a.skills = set(skill_hits)
    a.certs = set(find_certs(text))
    for level, _, pat in DEGREES:
        if pat.search(text):
            a.degrees.add(level)
    skill_spans = [(s, e) for hits in skill_hits.values() for s, e, _ in hits]
    for mm in ORG_NAME_RE.finditer(text):
        name = mm.group(1).strip()
        start, end = mm.start(1), mm.start(1) + len(name.rstrip("."))
        if any(s <= start and e >= end for s, e in skill_spans):
            continue  # a technology name such as "Amazon Web Services": already checked as a skill, not an employer
        if ORG_WORDS.search(name) and len(name.split()) >= 2:
            a.orgs.add(name.lower().rstrip("."))
    a.honours = honours_in(text, skill_spans)
    return a


class ClaimProblem(BaseModel):
    text: str
    reason: str
    unsupported: list[str] = Field(default_factory=list)


def check_claim(text: str, linked: list[PFact], *, structural: bool = False) -> ClaimProblem | None:
    """Check one resume/letter claim against the facts it cites.

    ``structural`` marks connective text that makes no checkable assertion (for example a letter's
    salutation); such text passes only if it truly contains none.
    """
    a = assertions_in(text)
    if not linked:
        if a.numbers or a.metrics or a.certs or a.degrees or a.orgs or a.honours:
            return ClaimProblem(text=text, reason="no evidence linked to a claim that states facts",
                                unsupported=sorted([*a.numbers, *a.certs, *a.degrees, *a.orgs, *a.honours]))
        if a.skills and not structural:
            return ClaimProblem(text=text, reason="no evidence linked to a claimed skill",
                                unsupported=sorted(SKILL_BY_KEY[k].label for k in a.skills))
        if FIRST_PERSON_RE.search(text) and ACHIEVEMENT_VERBS.search(text) and not structural:
            return ClaimProblem(text=text, reason="personal achievement without linked evidence")
        return None
    hay = " ".join(f.haystack() for f in linked)
    hay_low = hay.lower()
    hay_nums = numbers_in(hay)
    hay_skills = set(find_skills(hay)) | {f.value.get("skill_key") for f in linked if f.value.get("skill_key")}
    hay_certs = set(find_certs(hay)) | {f.value.get("cert_key") for f in linked if f.value.get("cert_key")}
    hay_degrees = {f.value.get("level") for f in linked if f.fact_type == "education"}
    missing: list[str] = []
    for n in sorted(a.numbers):
        if n not in hay_nums:
            missing.append(n)
    for k in sorted(a.certs):
        if k not in hay_certs:
            missing.append(CERT_BY_KEY[k].label)
    for d in sorted(a.degrees):
        if d not in hay_degrees and not any(pat.search(hay) for lvl, _, pat in DEGREES if lvl == d):
            missing.append(f"{d} degree")
    for o in sorted(a.orgs):
        core = re.sub(r"\b(ltd|limited|pvt|private|inc|llc|llp|corp|corporation)\b\.?", "", o).strip()
        if core and core not in hay_low:
            missing.append(o)
    for k in sorted(a.skills):
        if k not in hay_skills:
            missing.append(SKILL_BY_KEY[k].label)
    missing += honours_missing(a.honours, hay_low)
    if missing:
        return ClaimProblem(text=text, reason="claim states details that the linked evidence does not contain",
                            unsupported=missing)
    return None


class PersonalClaimReport(BaseModel):
    ok: bool
    problems: list[ClaimProblem] = Field(default_factory=list)
    personal_sentences: int = 0
    supported_sentences: int = 0


SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])|\n+")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SENT_SPLIT.split(text) if s and s.strip()]


def is_personal_claim(sentence: str) -> bool:
    """A sentence that asserts something the speaker did, holds or achieved."""
    if HEDGE_RE.search(sentence):
        return False
    return bool(FIRST_PERSON_RE.search(sentence) and ACHIEVEMENT_VERBS.search(sentence))


@lru_cache(maxsize=128)
def _support_index(hay: str) -> tuple[str, Any, frozenset[str]]:
    """Derived view of one set of facts. Cached because a document or answer is checked sentence by
    sentence against the same facts, and scanning them for skills is the expensive part."""
    return hay.lower(), numbers_in(hay), frozenset(find_skills(hay))


def check_personal_claims(text: str, facts: list[PFact]) -> PersonalClaimReport:
    """Check free text (an answer draft, an edited paragraph, model output) against all publishable facts.

    Every first-person achievement sentence must be traceable: each number, employer, certification
    and degree it mentions must appear in a verified fact, and each skill it claims as experience must
    be a verified skill. General, hedged or third-person statements are not personal claims.
    """
    hay = " ".join(f.haystack() for f in facts)
    hay_low, hay_nums, hay_skills = _support_index(hay)
    skills = {f.value.get("skill_key") for f in facts if f.fact_type == "skill"} | hay_skills
    certs = set(find_certs(hay)) | {f.value.get("cert_key") for f in facts if f.fact_type == "certification"}
    degrees = {f.value.get("level") for f in facts if f.fact_type == "education"}
    degrees |= {lvl for lvl, _, pat in DEGREES if any(pat.search(f.haystack()) for f in facts if f.fact_type == "education")}
    problems: list[ClaimProblem] = []
    personal = supported = 0
    for s in sentences(text):
        if not is_personal_claim(s):
            continue
        personal += 1
        a = assertions_in(s)
        missing: list[str] = []
        missing += [n for n in sorted(a.numbers) if n not in hay_nums]
        missing += [CERT_BY_KEY[k].label for k in sorted(a.certs) if k not in certs]
        missing += [f"{d} degree" for d in sorted(a.degrees) if d not in degrees]
        for o in sorted(a.orgs):
            core = re.sub(r"\b(ltd|limited|pvt|private|inc|llc|llp|corp|corporation)\b\.?", "", o).strip()
            if core and core not in hay_low:
                missing.append(o)
        missing += [SKILL_BY_KEY[k].label for k in sorted(a.skills) if k not in skills]
        missing += honours_missing(a.honours, hay_low)
        if missing:
            problems.append(ClaimProblem(text=s, reason="first-person claim is not supported by verified facts",
                                         unsupported=missing))
        elif not a.any() and not facts:
            problems.append(ClaimProblem(text=s, reason="first-person claim with no verified facts available"))
        else:
            supported += 1
    return PersonalClaimReport(ok=not problems, problems=problems, personal_sentences=personal,
                               supported_sentences=supported)


def strip_unsupported(text: str, facts: list[PFact]) -> tuple[str, list[ClaimProblem]]:
    """Remove unsupported first-person sentences from a draft. Returns the cleaned text and what was removed."""
    report = check_personal_claims(text, facts)
    if report.ok:
        return text, []
    bad = {p.text for p in report.problems}
    kept = [s for s in sentences(text) if s not in bad]
    return " ".join(kept), report.problems
