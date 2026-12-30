"""Evidence-linked resume and cover-letter composition.

Content is assembled only from publishable facts (verified and disclosure-approved). Every claim in
the output lists the fact ids that support it. Nothing is paraphrased into a stronger statement:
achievement bullets are the candidate's own verified wording, and generated connective sentences
state only values that exist in the cited facts.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from cp_contracts.taxonomy import SKILL_BY_KEY, TOPICS, find_skills
from pydantic import BaseModel, Field

from .claims import PFact, check_claim, numbers_in
from .extract import fmt_month

Length = Literal["one_page", "two_page", "executive"]


class Claim(BaseModel):
    text: str
    fact_ids: list[str] = Field(default_factory=list)
    structural: bool = False  # connective text that asserts nothing checkable


class Role(BaseModel):
    employer: str
    title: str
    location: str | None = None
    start: date | None = None
    end: date | None = None
    is_current: bool = False
    fact_ids: list[str] = Field(default_factory=list)
    bullets: list[Claim] = Field(default_factory=list)

    @property
    def dates(self) -> str:
        return f"{fmt_month(self.start)} – {fmt_month(self.end) if not self.is_current else 'Present'}"


class ResumeContent(BaseModel):
    name: str
    headline: str
    contact: list[Claim] = Field(default_factory=list)
    summary: list[Claim] = Field(default_factory=list)
    highlights: list[Claim] = Field(default_factory=list)
    competencies: list[Claim] = Field(default_factory=list)
    experience: list[Role] = Field(default_factory=list)
    education: list[Claim] = Field(default_factory=list)
    certifications: list[Claim] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)

    def claims(self) -> list[Claim]:
        out = [*self.contact, *self.summary, *self.highlights, *self.competencies, *self.education,
               *self.certifications]
        for r in self.experience:
            out.append(Claim(text=f"{r.title} {r.employer} {r.dates}", fact_ids=r.fact_ids))
            out.extend(r.bullets)
        return out

    def plain_text(self) -> str:
        parts = [self.name, self.headline, " | ".join(c.text for c in self.contact)]
        parts += [c.text for c in self.summary + self.highlights]
        parts.append(", ".join(c.text for c in self.competencies))
        for r in self.experience:
            parts.append(f"{r.title} | {r.employer} | {r.dates}")
            parts += [b.text for b in r.bullets]
        parts += [c.text for c in self.education + self.certifications]
        return "\n".join(p for p in parts if p)


class Variant(BaseModel):
    key: str
    label: str
    descriptor: str  # used in headline and summary; neutral wording, not a claimed job title
    topics: list[str]


VARIANTS: list[Variant] = [
    Variant(key="cloud_ops_head", label="Cloud Operations Head", descriptor="Cloud Operations Leadership",
            topics=["operations", "itsm", "resilience", "azure", "aws", "leadership", "finops"]),
    Variant(key="vp_managed_services", label="VP Managed Services", descriptor="Managed Services Leadership",
            topics=["operations", "customer_management", "pnl", "delivery", "itsm", "leadership"]),
    Variant(key="it_infra_director", label="IT Infrastructure Director", descriptor="IT Infrastructure Leadership",
            topics=["operations", "resilience", "security", "governance", "leadership", "azure"]),
    Variant(key="delivery_head", label="Delivery Head", descriptor="Service and Delivery Leadership",
            topics=["delivery", "customer_management", "pnl", "leadership", "itsm", "operations"]),
    Variant(key="enterprise_architect", label="Enterprise Architect", descriptor="Enterprise Cloud Architecture",
            topics=["architecture", "migration", "security", "governance", "azure", "aws", "gcp"]),
    Variant(key="azure_architect", label="Azure Architect", descriptor="Azure Architecture",
            topics=["azure", "architecture", "migration", "security", "iac", "kubernetes", "resilience"]),
    Variant(key="multi_cloud_architect", label="Multi-cloud Architect", descriptor="Multi-cloud Architecture",
            topics=["architecture", "azure", "aws", "gcp", "kubernetes", "iac", "migration"]),
    Variant(key="it_ops_head", label="IT Operations Head", descriptor="IT Operations Leadership",
            topics=["operations", "itsm", "resilience", "leadership", "governance", "security"]),
    Variant(key="cloud_security_leader", label="Cloud Security Leader", descriptor="Cloud Security Leadership",
            topics=["security", "governance", "azure", "aws", "leadership", "resilience"]),
    Variant(key="ai_transformation", label="AI Transformation", descriptor="AI and AIOps Transformation",
            topics=["ai", "devops", "delivery", "architecture", "leadership", "operations"]),
    Variant(key="digital_transformation", label="Digital Transformation",
            descriptor="Digital and Cloud Transformation",
            topics=["delivery", "migration", "ai", "leadership", "pnl", "customer_management"]),
    Variant(key="finops", label="FinOps", descriptor="Cloud FinOps and Cost Governance",
            topics=["finops", "pnl", "governance", "azure", "aws", "operations"]),
    Variant(key="executive", label="Executive", descriptor="Technology Executive Leadership",
            topics=["leadership", "pnl", "customer_management", "delivery", "operations", "governance"]),
    Variant(key="custom_jd", label="Custom JD", descriptor="Cloud and Infrastructure Leadership", topics=[]),
]
VARIANT_BY_KEY = {v.key: v for v in VARIANTS}

LIMITS: dict[str, dict[str, int]] = {
    "one_page": {"roles": 4, "bullets_first": 4, "bullets": 2, "competencies": 10, "highlights": 0, "summary": 2,
                 "pages": 1, "bullet_chars": 210},
    "two_page": {"roles": 7, "bullets_first": 6, "bullets": 4, "competencies": 16, "highlights": 0, "summary": 3,
                 "pages": 2, "bullet_chars": 320},
    "executive": {"roles": 8, "bullets_first": 3, "bullets": 2, "competencies": 12, "highlights": 6, "summary": 4,
                  "pages": 2, "bullet_chars": 280},
}


class JDTerms(BaseModel):
    """What the target JD emphasises, used for ordering and accurate terminology."""

    job_id: str | None = None
    title: str | None = None
    employer: str | None = None
    mandatory: list[str] = Field(default_factory=list)
    preferred: list[str] = Field(default_factory=list)
    terms: dict[str, str] = Field(default_factory=dict)  # skill_key -> exact wording used in the JD
    mandatory_certs: list[str] = Field(default_factory=list)  # certification keys the JD states as mandatory
    mandatory_degree: str | None = None  # "bachelor" | "master" | "doctorate" when the JD requires one


def _by_type(facts: list[PFact], t: str) -> list[PFact]:
    return [f for f in facts if f.fact_type == t]


def _first_value(facts: list[PFact], t: str, key: str) -> tuple[Any, PFact | None]:
    for f in _by_type(facts, t):
        if f.value.get(key):
            return f.value[key], f
    return None, None


def _metric(facts: list[PFact], name: str, pick: str = "max") -> tuple[int | None, PFact | None]:
    cands = [f for f in _by_type(facts, "metric") if f.value.get("metric") == name and f.value.get("number")]
    if not cands:
        return None, None
    best = (max if pick == "max" else min)(cands, key=lambda f: f.value["number"])
    return int(best.value["number"]), best


def _clip(text: str, limit: int) -> str:
    """Shorten at a clause boundary. Never cuts inside a number or adds words."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("; ", ", ", " — ", " – ", " - ", " and "):
        i = cut.rfind(sep)
        if i > limit * 0.55:
            return cut[:i].rstrip(" ,;") + "."
    return cut[: cut.rfind(" ")].rstrip(" ,;") + "."


def _topic_rank(variant: Variant, jd: JDTerms | None) -> dict[str, float]:
    topics = list(variant.topics)
    if jd:
        for k in [*jd.mandatory, *jd.preferred]:
            if k in SKILL_BY_KEY and SKILL_BY_KEY[k].topic not in topics:
                topics.append(SKILL_BY_KEY[k].topic)
    n = len(topics) or 1
    return {t: (n - i) / n for i, t in enumerate(topics)}


def _bullet_score(f: PFact, rank: dict[str, float], jd: JDTerms | None) -> float:
    skills = set(f.value.get("skills") or []) | set(find_skills(f.statement))
    score = 0.0
    for k in skills:
        score += rank.get(SKILL_BY_KEY[k].topic, 0.0)
        if jd and k in jd.mandatory:
            score += 2.0
        elif jd and k in jd.preferred:
            score += 1.0
    if f.topic:
        score += rank.get(f.topic, 0.0)
    if f.value.get("metrics"):
        score += 0.75
    return score


def build_resume(facts: list[PFact], *, variant_key: str = "cloud_ops_head", length: Length = "two_page",
                 jd: JDTerms | None = None, today: date | None = None) -> ResumeContent:
    """Compose a resume from publishable facts for one role variant and length."""
    if variant_key not in VARIANT_BY_KEY:
        raise ValueError(f"unknown variant '{variant_key}'")
    variant = VARIANT_BY_KEY[variant_key]
    lim = LIMITS[length]
    today = today or date.today()
    rank = _topic_rank(variant, jd)

    name, name_fact = _first_value(facts, "identity", "name")
    if not name:
        raise ValueError("a verified name is required before a resume can be generated")
    contact: list[Claim] = []
    for key in ("email", "phone", "linkedin"):
        val, f = _first_value(facts, "contact", key)
        if val and f:
            contact.append(Claim(text=str(val), fact_ids=[f.id]))
    city, f = _first_value(facts, "contact", "city")
    if city and f:
        contact.append(Claim(text=str(city).title(), fact_ids=[f.id]))

    # ---- competencies: verified skills only, ordered by variant focus, labelled with JD wording when equivalent
    skill_facts = {f.value.get("skill_key"): f for f in _by_type(facts, "skill") if f.value.get("skill_key")}

    def skill_order(k: str) -> tuple[float, str]:
        s = SKILL_BY_KEY.get(k)
        bonus = (3 if jd and k in jd.mandatory else 1.5 if jd and k in jd.preferred else 0)
        return (-(rank.get(s.topic, 0) + bonus) if s else 0, s.label if s else k)

    ordered_skills = sorted((k for k in skill_facts if k in SKILL_BY_KEY), key=skill_order)
    competencies = [
        Claim(text=(jd.terms.get(k) if jd and jd.terms.get(k) else SKILL_BY_KEY[k].label),
              fact_ids=[skill_facts[k].id])
        for k in ordered_skills[: lim["competencies"]]
    ]

    # ---- summary: only values present in facts
    summary: list[Claim] = []
    total, total_f = _metric(facts, "total_experience_years")
    lead, lead_f = _metric(facts, "leadership_years")
    team, team_f = _metric(facts, "team_size")
    descriptor = variant.descriptor
    if jd and variant.key == "custom_jd":
        top_topics = [SKILL_BY_KEY[k].topic for k in jd.mandatory if k in SKILL_BY_KEY and k in skill_facts][:2]
        if top_topics:
            descriptor = " and ".join(dict.fromkeys(TOPICS[t] for t in top_topics))
    # the descriptor positions the candidate, so it may only name areas backed by verified skills
    desc_keys = sorted(find_skills(descriptor))
    if all(k in skill_facts for k in desc_keys):
        desc_ids = [skill_facts[k].id for k in desc_keys]
    else:
        descriptor, desc_ids = "Technology", []
    if total and total_f:
        ids = [total_f.id, *desc_ids]
        s = f"{descriptor} professional with {total}+ years of experience"
        if lead and lead_f:
            s += f", including {lead}+ years in leadership roles"
            ids.append(lead_f.id)
        summary.append(Claim(text=s + ".", fact_ids=ids))
    top = ordered_skills[:6]
    if top:
        labels = [(jd.terms.get(k) if jd and jd.terms.get(k) else SKILL_BY_KEY[k].label) for k in top]
        summary.append(Claim(text="Experience spans " + ", ".join(labels[:-1]) +
                             (" and " if len(labels) > 1 else "") + labels[-1] + ".",
                             fact_ids=[skill_facts[k].id for k in top]))
    if team and team_f and lim["summary"] >= 3:
        summary.append(Claim(text=f"Has led teams of up to {team}.", fact_ids=[team_f.id]))
    inds = _by_type(facts, "industry")
    if inds and lim["summary"] >= 4:
        summary.append(Claim(text="Industry exposure: " + ", ".join(i.title for i in inds[:4]) + ".",
                             fact_ids=[i.id for i in inds[:4]]))
    summary = summary[: lim["summary"]]

    # ---- experience
    emp = sorted(_by_type(facts, "employment"),
                 key=lambda f: (f.is_current, f.start_date or date.min), reverse=True)
    ach = _by_type(facts, "achievement")
    roles: list[Role] = []
    used: set[str] = set()
    for idx, e in enumerate(emp[: lim["roles"]]):
        ekey = e.value.get("employer_key")
        mine = [a for a in ach if a.id not in used and a.value.get("employer_key") == ekey and (
            not a.start_date or not e.start_date or a.start_date == e.start_date
            or (a.value.get("title") or "") == (e.value.get("title") or ""))]
        mine.sort(key=lambda a: -_bullet_score(a, rank, jd))
        n = lim["bullets_first"] if idx == 0 else lim["bullets"]
        bullets = []
        for a in mine[:n]:
            used.add(a.id)
            bullets.append(Claim(text=_clip(a.statement, lim["bullet_chars"]), fact_ids=[a.id]))
        roles.append(Role(
            employer=e.value.get("employer") or "", title=e.value.get("title") or "",
            location=e.value.get("location"), start=e.start_date, end=e.end_date, is_current=e.is_current,
            fact_ids=[e.id], bullets=bullets))

    # ---- executive highlights: best achievements across the whole career
    highlights: list[Claim] = []
    if lim["highlights"]:
        best = sorted(ach, key=lambda a: -_bullet_score(a, rank, jd))[: lim["highlights"]]
        highlights = [Claim(text=_clip(a.statement, lim["bullet_chars"]), fact_ids=[a.id]) for a in best]

    education = [Claim(text=f.title, fact_ids=[f.id]) for f in _by_type(facts, "education")]
    certs = []
    for f in _by_type(facts, "certification"):
        if f.expires_on and f.expires_on < today:
            continue  # an expired credential is never presented as current
        certs.append(Claim(text=f.title, fact_ids=[f.id]))

    top_labels = [c.text for c in competencies[:3]]
    headline = descriptor + (" — " + " · ".join(top_labels) if top_labels else "")
    return ResumeContent(
        name=str(name), headline=headline, contact=contact, summary=summary, highlights=highlights,
        competencies=competencies, experience=roles, education=education, certifications=certs,
        meta={"variant_key": variant.key, "variant_label": variant.label, "length": length,
              "job_id": jd.job_id if jd else None, "job_title": jd.title if jd else None,
              "employer": jd.employer if jd else None, "name_fact_id": name_fact.id if name_fact else None,
              "max_pages": lim["pages"], "descriptor": descriptor, "descriptor_fact_ids": desc_ids},
    )


def validate_content(content: ResumeContent, facts: list[PFact]) -> list[dict[str, Any]]:
    """Factual QA over a (possibly hand-edited) resume. Returns one entry per unsupported claim."""
    by_id = {f.id: f for f in facts}
    problems: list[dict[str, Any]] = []
    name_ok = any(f.fact_type == "identity" and f.value.get("name") == content.name for f in facts)
    if not name_ok:
        problems.append({"section": "header", "text": content.name, "reason": "name does not match a verified fact",
                         "unsupported": [content.name]})

    def run(section: str, claim: Claim) -> None:
        unknown = [i for i in claim.fact_ids if i not in by_id]
        if unknown:
            problems.append({"section": section, "text": claim.text,
                             "reason": "cites evidence that is not verified and disclosure-approved",
                             "unsupported": unknown})
            return
        p = check_claim(claim.text, [by_id[i] for i in claim.fact_ids], structural=claim.structural)
        if p:
            problems.append({"section": section, "text": claim.text, "reason": p.reason,
                             "unsupported": p.unsupported})

    run("header", Claim(text=content.headline, structural=True, fact_ids=[
        *content.meta.get("descriptor_fact_ids", []), *[i for c in content.competencies[:3] for i in c.fact_ids]]))
    for sec in ("contact", "summary", "highlights", "competencies", "education", "certifications"):
        for c in getattr(content, sec):
            run(sec, c)
    for r in content.experience:
        if not r.fact_ids or any(i not in by_id for i in r.fact_ids):
            problems.append({"section": "experience", "text": f"{r.title} — {r.employer}",
                             "reason": "role is not backed by a verified employment fact", "unsupported": [r.employer]})
        else:
            e = by_id[r.fact_ids[0]]
            if (e.value.get("employer") or "") != r.employer or (e.value.get("title") or "") != r.title \
                    or e.start_date != r.start or (e.end_date != r.end and not r.is_current):
                problems.append({"section": "experience", "text": f"{r.title} — {r.employer} ({r.dates})",
                                 "reason": "role title, employer or dates differ from the verified fact",
                                 "unsupported": [f"{r.title} — {r.employer} ({r.dates})"]})
        for b in r.bullets:
            run("experience", b)
    return problems


# ----------------------------------------------------------------------------- cover letters

_VERB_INITIAL = re.compile(
    r"^(led|managed|headed|built|delivered|reduced|cut|saved|increased|improved|grew|achieved|migrated|designed|"
    r"architected|implemented|launched|drove|owned|won|negotiated|transformed|automated|established|created|scaled|"
    r"optimi[sz]ed|spearheaded|oversaw|directed|handled|resolved|defined|developed|introduced|consolidated|"
    r"standardi[sz]ed|streamlined|governed|ran|set up|rolled out|partnered|mentored|coached|steered)\b", re.I)


class LetterContent(BaseModel):
    name: str
    contact: list[Claim] = Field(default_factory=list)
    date_line: str
    employer: str
    role_title: str
    salutation: str
    paragraphs: list[Claim]
    closing: str = "Yours sincerely,"
    meta: dict[str, Any] = Field(default_factory=dict)

    def plain_text(self) -> str:
        head = [self.name, " | ".join(c.text for c in self.contact), self.date_line, self.employer,
                f"Subject: Application for {self.role_title}", self.salutation]
        return "\n\n".join([*head, *[p.text for p in self.paragraphs], self.closing, self.name])

    def claims(self) -> list[Claim]:
        return [*self.contact, *self.paragraphs]


def build_cover_letter(facts: list[PFact], jd: JDTerms, *, recipient_name: str | None = None,
                       today: date | None = None, variant_key: str = "custom_jd") -> LetterContent:
    """Personalised cover letter. States only verified facts; promises nothing about outcomes."""
    today = today or date.today()
    if not jd.title or not jd.employer:
        raise ValueError("a cover letter needs the role title and employer")
    name, _ = _first_value(facts, "identity", "name")
    if not name:
        raise ValueError("a verified name is required before a cover letter can be generated")
    contact = []
    for key in ("email", "phone"):
        val, f = _first_value(facts, "contact", key)
        if val and f:
            contact.append(Claim(text=str(val), fact_ids=[f.id]))
    variant = VARIANT_BY_KEY.get(variant_key, VARIANT_BY_KEY["custom_jd"])
    rank = _topic_rank(variant, jd)
    paragraphs: list[Claim] = []

    total, total_f = _metric(facts, "total_experience_years")
    lead, lead_f = _metric(facts, "leadership_years")
    opening = f"I am writing to apply for the {jd.title} position at {jd.employer}."
    paragraphs.append(Claim(text=opening, structural=True))
    if total and total_f:
        s, ids = f"I bring {total}+ years of professional experience", [total_f.id]
        if lead and lead_f:
            s += f", including {lead}+ years in leadership roles"
            ids.append(lead_f.id)
        paragraphs.append(Claim(text=s + ".", fact_ids=ids))

    emp_by_key = {f.value.get("employer_key"): f for f in _by_type(facts, "employment")}
    best = sorted(_by_type(facts, "achievement"), key=lambda a: -_bullet_score(a, rank, jd))[:3]
    for a in best:
        stmt = a.statement.strip().rstrip(".")
        e = emp_by_key.get(a.value.get("employer_key"))
        ids = [a.id] + ([e.id] if e else [])
        where = f"At {e.value.get('employer')}, " if e and e.value.get("employer") else ""
        if _VERB_INITIAL.match(stmt):
            text = f"{where}I {stmt[0].lower()}{stmt[1:]}." if where else f"I {stmt[0].lower()}{stmt[1:]}."
        else:
            text = f"{where}my work included the following: {stmt}." if where else f"My work included the following: {stmt}."
        paragraphs.append(Claim(text=text, fact_ids=ids))

    skill_facts = {f.value.get("skill_key"): f for f in _by_type(facts, "skill") if f.value.get("skill_key")}
    matched = [k for k in [*jd.mandatory, *jd.preferred] if k in skill_facts][:5]
    if matched:
        labels = [jd.terms.get(k) or SKILL_BY_KEY[k].label for k in matched]
        paragraphs.append(Claim(
            text="The role's emphasis on " + ", ".join(labels[:-1]) + (" and " if len(labels) > 1 else "") +
                 labels[-1] + " matches areas in which I have direct experience.",
            fact_ids=[skill_facts[k].id for k in matched]))
    paragraphs.append(Claim(
        text=f"I would welcome the opportunity to discuss how this experience could support {jd.employer}. "
             "Thank you for your time and consideration.", structural=True))
    return LetterContent(
        name=str(name), contact=contact, date_line=today.strftime("%d %B %Y"), employer=jd.employer,
        role_title=jd.title, salutation=f"Dear {recipient_name}," if recipient_name else "Dear Hiring Team,",
        paragraphs=paragraphs,
        meta={"job_id": jd.job_id, "employer": jd.employer, "job_title": jd.title, "variant_key": variant.key},
    )


# the only words a rewording may add: they carry no achievement, name, rank or scope
_NEUTRAL = ("""a an and also as at both but by during each for from had has have i in including into is it its my of on
or role so such that the their them these they this those through to used using was well were when where which while with
within work""")


def _stems(text: str) -> set[str]:
    return {re.sub(r"(?:'s|ing|ed|es|s|e)$", "", w) if len(w) > 4 else w for w in re.findall(r"[^\W_]+(?:['\u2019]s)?", text.lower())}


def faithful_rewrite(old: str, new: str) -> bool:
    """Whether a model's wording of one line says no more than the line it replaces. Every word must come from
    the draft or be neutral, so a new name, verb or superlative is refused without having to be listed.
    ``check_claim`` still compares the result with the evidence."""
    return (0.6 * len(old) <= len(new) <= 1.25 * len(old) + 10 and numbers_in(new) == numbers_in(old)
            and _stems(new) <= _stems(f"{old} {_NEUTRAL}"))


def validate_letter(content: LetterContent, facts: list[PFact]) -> list[dict[str, Any]]:
    by_id = {f.id: f for f in facts}
    problems: list[dict[str, Any]] = []
    for c in content.claims():
        unknown = [i for i in c.fact_ids if i not in by_id]
        if unknown:
            problems.append({"section": "letter", "text": c.text,
                             "reason": "cites evidence that is not verified and disclosure-approved",
                             "unsupported": unknown})
            continue
        text = c.text
        if c.structural:
            # the employer and role named in the letter are the addressee, not a personal claim
            for token in (content.employer, content.role_title):
                text = text.replace(token, "")
        p = check_claim(text, [by_id[i] for i in c.fact_ids], structural=c.structural)
        if p:
            problems.append({"section": "letter", "text": c.text, "reason": p.reason, "unsupported": p.unsupported})
    return problems


# ----------------------------------------------------------------------------- diffs


def diff_content(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    """Side-by-side diff of two structured documents, section by section."""
    import difflib

    def lines(c: dict[str, Any]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        out["header"] = [c.get("name", ""), c.get("headline", "")]
        for sec in ("contact", "summary", "highlights", "competencies", "education", "certifications", "paragraphs"):
            if sec in c:
                out[sec] = [x.get("text", "") for x in c.get(sec) or []]
        exp: list[str] = []
        for r in c.get("experience") or []:
            exp.append(f"{r.get('title', '')} | {r.get('employer', '')} | {r.get('start')} – "
                       f"{'Present' if r.get('is_current') else r.get('end')}")
            exp += ["  • " + b.get("text", "") for b in r.get("bullets") or []]
        if exp or "experience" in c:
            out["experience"] = exp
        return out

    a, b = lines(old), lines(new)
    result: list[dict[str, Any]] = []
    for sec in dict.fromkeys([*a.keys(), *b.keys()]):
        la, lb = a.get(sec, []), b.get(sec, [])
        rows: list[dict[str, Any]] = []
        sm = difflib.SequenceMatcher(a=la, b=lb, autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                rows += [{"op": "equal", "left": x, "right": x} for x in la[i1:i2]]
            else:
                left, right = la[i1:i2], lb[j1:j2]
                for k in range(max(len(left), len(right))):
                    lv = left[k] if k < len(left) else None
                    rv = right[k] if k < len(right) else None
                    rows.append({"op": "replace" if lv is not None and rv is not None else
                                 "delete" if rv is None else "insert", "left": lv, "right": rv})
        result.append({"section": sec, "changed": any(r["op"] != "equal" for r in rows), "rows": rows})
    return result
