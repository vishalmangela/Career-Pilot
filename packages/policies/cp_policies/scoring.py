"""Deterministic internal-relevance scoring.

The result is an *internal relevance* figure for prioritising the candidate's own effort.
It is not, and must never be presented as, a hiring probability.

Rules
* weights are configurable and must total 100
* a dimension the JD or the profile does not describe is UNKNOWN: it earns 0 points and its
  weight is reported as ``unknown_weight`` instead of being guessed
* hard eligibility gates are evaluated separately from points; any failed gate makes the job
  ineligible and any unknown gate requires candidate review
* when ``REVIEW_UNKNOWN_WEIGHT`` or more of the 100 points could not be assessed, the posting says too
  little to call the candidate eligible: that also requires review
"""

from __future__ import annotations

from typing import Any, Literal

from cp_contracts import ENGINE_VERSION
from pydantic import BaseModel, Field, model_validator

REVIEW_UNKNOWN_WEIGHT = 30.0
# how a country key reads in a sentence shown to the candidate
COUNTRY_NAMES = {"usa": "the United States", "uk": "the United Kingdom", "uae": "the United Arab Emirates", "india": "India",
                 "singapore": "Singapore", "canada": "Canada", "australia": "Australia", "germany": "Germany"}

DEFAULT_WEIGHTS: dict[str, float] = {
    "mandatory_skills": 25,
    "experience": 20,
    "leadership": 15,
    "technical_fit": 15,
    "industry": 10,
    "location": 5,
    "salary": 5,
    "certifications": 5,
}
DEFAULT_BANDS: list[tuple[float, str]] = [(90, "highest"), (80, "strong"), (70, "review"), (60, "low"), (0, "archive")]
LABEL = "Internal relevance score (not a hiring probability)"


class Weights(BaseModel):
    mandatory_skills: float = 25
    experience: float = 20
    leadership: float = 15
    technical_fit: float = 15
    industry: float = 10
    location: float = 5
    salary: float = 5
    certifications: float = 5

    @model_validator(mode="after")
    def _total(self) -> Weights:
        vals = self.model_dump().values()
        if any(v < 0 for v in vals):
            raise ValueError("weights must be non-negative")
        if abs(sum(vals) - 100) > 1e-6:
            raise ValueError(f"weights must total 100, got {sum(vals):g}")
        return self


class JobFacts(BaseModel):
    """What the JD states. ``None`` / empty always means *not stated* — never a default."""

    mandatory_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    min_years: float | None = None
    max_years: float | None = None
    leadership_required: bool | None = None
    min_leadership_years: float | None = None
    min_team_size: int | None = None
    industries: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    work_mode: Literal["onsite", "hybrid", "remote"] | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    required_certs: list[str] = Field(default_factory=list)
    preferred_certs: list[str] = Field(default_factory=list)
    employment_type: Literal["permanent", "contract"] | None = None
    # hard gates the JD states explicitly
    work_authorization: list[str] = Field(default_factory=list)  # countries where authorisation is demanded
    sponsorship_available: bool | None = None
    max_notice_days: int | None = None
    mandatory_degree: str | None = None  # e.g. "bachelor", "master"
    hard_min_years: float | None = None  # "minimum 15 years mandatory"
    mandatory_certs: list[str] = Field(default_factory=list)
    relocation_required: bool | None = None
    employer: str | None = None


class Evidence(BaseModel):
    fact_id: str | None = None
    text: str


class CandidateFacts(BaseModel):
    """Built only from verified, disclosure-approved facts and the candidate's own preferences."""

    skills: dict[str, list[Evidence]] = Field(default_factory=dict)
    total_years: float | None = None
    total_years_evidence: list[Evidence] = Field(default_factory=list)
    leadership_years: float | None = None
    leadership_evidence: list[Evidence] = Field(default_factory=list)
    max_team_size: int | None = None
    industries: dict[str, list[Evidence]] = Field(default_factory=dict)
    certs: dict[str, list[Evidence]] = Field(default_factory=dict)  # active certifications only
    expired_certs: list[str] = Field(default_factory=list)
    degree_level: Literal["diploma", "bachelor", "master", "doctorate"] | None = None
    degree_evidence: list[Evidence] = Field(default_factory=list)
    # preferences (candidate stated, not inferred)
    preferred_locations: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    remote_ok: bool | None = None
    relocation_ok: bool | None = None
    work_modes: list[str] = Field(default_factory=list)
    salary_min: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    notice_days: int | None = None
    work_authorization: list[str] = Field(default_factory=list)
    accepts_contract: bool | None = None
    excluded_employers: list[str] = Field(default_factory=list)


class Component(BaseModel):
    key: str
    weight: float
    earned: float
    unknown_weight: float
    state: Literal["scored", "unknown", "partial_unknown"]
    evidence: list[Evidence] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    detail: dict[str, Any] = Field(default_factory=dict)


class Gate(BaseModel):
    key: str
    status: Literal["pass", "fail", "unknown"]
    requirement: str
    reason: str
    evidence: list[Evidence] = Field(default_factory=list)


class ScoreResult(BaseModel):
    label: str = LABEL
    engine_version: str = ENGINE_VERSION
    weights: dict[str, float]
    earned_points: float
    unknown_weight: float
    known_weight: float
    score: float  # == earned_points; unknown dimensions earn nothing
    score_of_known: float | None  # earned / known * 100, for reference only
    band: str
    eligibility: Literal["eligible", "ineligible", "review"]
    components: list[Component]
    gates: list[Gate]
    review_reasons: list[str] = Field(default_factory=list)


DEGREE_RANK = {"diploma": 1, "bachelor": 2, "master": 3, "doctorate": 4}


def band_for(score: float, bands: list[tuple[float, str]] | None = None) -> str:
    for threshold, name in sorted(bands or DEFAULT_BANDS, key=lambda b: -b[0]):
        if score >= threshold:
            return name
    return "archive"


def _r(x: float) -> float:
    return round(x + 1e-9, 2)


def _unknown(key: str, w: float, why: str) -> Component:
    return Component(key=key, weight=w, earned=0, unknown_weight=w, state="unknown", unknowns=[why])


def _coverage(key: str, w: float, required: list[str], have: dict[str, list[Evidence]], what: str) -> Component:
    required = list(dict.fromkeys(required))
    if not required:
        return _unknown(key, w, f"the JD does not state {what}")
    matched = [k for k in required if k in have]
    missing = [k for k in required if k not in have]
    ev = [e for k in matched for e in have[k][:1]]
    return Component(
        key=key, weight=w, earned=_r(w * len(matched) / len(required)), unknown_weight=0, state="scored",
        evidence=ev, gaps=[f"no verified evidence for {k}" for k in missing],
        detail={"required": required, "matched": matched, "missing": missing},
    )


def score_of_known(earned: float, known: float) -> float | None:
    """Points earned as a share of the weight that could be assessed. Shown for reference; never used as the score."""
    return _r(earned / known * 100) if known > 0 else None


def review_reasons(gates: list[dict[str, Any]], unknown_weight: float) -> list[str]:
    """Why a person has to look at this match before it counts as eligible (empty: nothing to review).

    Works on stored gate records as well, so a saved match explains itself without being re-scored."""
    out = [f"gate '{g['key']}' is unknown: {g.get('reason') or 'not stated'}" for g in gates if g.get("status") == "unknown"]
    if unknown_weight >= REVIEW_UNKNOWN_WEIGHT:
        out.append(f"{unknown_weight:g} of 100 points could not be assessed")
    return out


def score_job(job: JobFacts, cand: CandidateFacts, weights: Weights | None = None,
              bands: list[tuple[float, str]] | None = None) -> ScoreResult:
    w = (weights or Weights()).model_dump()
    comps: list[Component] = []

    # 1. mandatory skills ---------------------------------------------------------------
    comps.append(_coverage("mandatory_skills", w["mandatory_skills"], job.mandatory_skills, cand.skills,
                           "mandatory skills"))

    # 2. experience ---------------------------------------------------------------------
    k, wt = "experience", w["experience"]
    if job.min_years is None:
        comps.append(_unknown(k, wt, "the JD does not state required years of experience"))
    elif cand.total_years is None:
        comps.append(_unknown(k, wt, "no verified total experience in the profile"))
    else:
        ratio = 1.0 if job.min_years <= 0 else min(1.0, cand.total_years / job.min_years)
        gaps = []
        if ratio < 1:
            gaps.append(f"JD asks for {job.min_years:g}+ years; verified experience is {cand.total_years:g} years")
        if job.max_years is not None and cand.total_years > job.max_years + 5:
            gaps.append(f"verified experience ({cand.total_years:g} y) is well above the stated range "
                        f"(up to {job.max_years:g} y)")
        comps.append(Component(key=k, weight=wt, earned=_r(wt * ratio), unknown_weight=0, state="scored",
                               evidence=cand.total_years_evidence[:2], gaps=gaps,
                               detail={"required_min": job.min_years, "required_max": job.max_years,
                                       "candidate": cand.total_years}))

    # 3. leadership ---------------------------------------------------------------------
    k, wt = "leadership", w["leadership"]
    states_leadership = bool(job.leadership_required or job.min_leadership_years or job.min_team_size)
    if not states_leadership:
        comps.append(_unknown(k, wt, "the JD does not state a leadership requirement"))
    elif cand.leadership_years is None and cand.max_team_size is None:
        comps.append(_unknown(k, wt, "no verified leadership experience in the profile"))
    else:
        parts: list[float] = []
        gaps, unknowns = [], []
        if job.min_leadership_years:
            if cand.leadership_years is None:
                unknowns.append("verified leadership tenure is missing")
            else:
                parts.append(min(1.0, cand.leadership_years / job.min_leadership_years))
                if cand.leadership_years < job.min_leadership_years:
                    gaps.append(f"JD asks for {job.min_leadership_years:g}+ years of leadership; verified "
                                f"{cand.leadership_years:g}")
        if job.min_team_size:
            if cand.max_team_size is None:
                unknowns.append("verified team size is missing")
            else:
                parts.append(min(1.0, cand.max_team_size / job.min_team_size))
                if cand.max_team_size < job.min_team_size:
                    gaps.append(f"JD asks for a team of {job.min_team_size}+; verified largest team "
                                f"{cand.max_team_size}")
        if not job.min_leadership_years and not job.min_team_size:
            parts.append(1.0 if (cand.leadership_years or 0) > 0 or (cand.max_team_size or 0) > 0 else 0.0)
        n_checks = len(parts) + len(unknowns)
        earned = wt * (sum(parts) / n_checks) if n_checks else 0.0
        unk_w = wt * (len(unknowns) / n_checks) if n_checks else wt
        comps.append(Component(key=k, weight=wt, earned=_r(earned), unknown_weight=_r(unk_w),
                               state="partial_unknown" if unknowns and parts else ("unknown" if unknowns else "scored"),
                               evidence=cand.leadership_evidence[:2], gaps=gaps, unknowns=unknowns,
                               detail={"required_years": job.min_leadership_years, "required_team": job.min_team_size,
                                       "candidate_years": cand.leadership_years,
                                       "candidate_team": cand.max_team_size}))

    # 4. technical fit (preferred / wider technical vocabulary) ------------------------
    comps.append(_coverage("technical_fit", w["technical_fit"], job.preferred_skills, cand.skills,
                           "preferred or wider technical skills"))

    # 5. industry -----------------------------------------------------------------------
    k, wt = "industry", w["industry"]
    if not job.industries:
        comps.append(_unknown(k, wt, "the JD does not state an industry"))
    elif not cand.industries:
        comps.append(_unknown(k, wt, "no verified industry experience in the profile"))
    else:
        hit = [i for i in job.industries if i in cand.industries]
        comps.append(Component(
            key=k, weight=wt, earned=_r(wt if hit else 0), unknown_weight=0, state="scored",
            evidence=[e for i in hit for e in cand.industries[i][:1]],
            gaps=[] if hit else [f"no verified experience in {', '.join(job.industries)}"],
            detail={"job": job.industries, "matched": hit}))

    # 6. location -----------------------------------------------------------------------
    k, wt = "location", w["location"]
    if not job.locations and job.work_mode is None:
        comps.append(_unknown(k, wt, "the JD does not state a location or work mode"))
    elif not cand.preferred_locations and cand.remote_ok is None:
        comps.append(_unknown(k, wt, "location preferences are not set"))
    else:
        loc_hit = [c for c in job.locations if c in cand.preferred_locations]
        if job.work_mode == "remote" and cand.remote_ok:
            earned, gaps, why = wt, [], "remote role and remote is acceptable"
        elif loc_hit:
            earned, gaps, why = wt, [], f"located in preferred {', '.join(loc_hit)}"
        elif job.locations and cand.relocation_ok:
            earned, gaps, why = wt * 0.5, [f"{', '.join(job.locations)} is outside preferred locations (relocation acceptable)"], "relocation"
        elif not job.locations:
            earned, gaps, why = 0.0, [f"work mode {job.work_mode} with no stated location"], "no location"
        else:
            earned, gaps, why = 0.0, [f"{', '.join(job.locations)} is outside preferred locations"], "outside"
        comps.append(Component(key=k, weight=wt, earned=_r(earned), unknown_weight=0, state="scored", gaps=gaps,
                               evidence=[Evidence(text=f"preference: {why}")] if earned else [],
                               detail={"job": job.locations, "work_mode": job.work_mode, "matched": loc_hit}))

    # 7. salary -------------------------------------------------------------------------
    k, wt = "salary", w["salary"]
    if job.salary_max is None and job.salary_min is None:
        comps.append(_unknown(k, wt, "the JD does not state compensation"))
    elif cand.salary_min is None:
        comps.append(_unknown(k, wt, "no compensation expectation is set"))
    elif (job.salary_currency and cand.salary_currency and job.salary_currency != cand.salary_currency) or (
        job.salary_period and cand.salary_period and job.salary_period != cand.salary_period
    ):
        comps.append(_unknown(k, wt, "JD compensation is in a different currency or period; not converted"))
    else:
        top = job.salary_max if job.salary_max is not None else job.salary_min
        ok = top is not None and top >= cand.salary_min
        comps.append(Component(
            key=k, weight=wt, earned=_r(wt if ok else 0), unknown_weight=0, state="scored",
            gaps=[] if ok else ["stated compensation is below the minimum expectation"],
            evidence=[Evidence(text="stated range meets the minimum expectation")] if ok else [],
            detail={"job_min": job.salary_min, "job_max": job.salary_max, "currency": job.salary_currency}))

    # 8. certifications -----------------------------------------------------------------
    wanted = list(dict.fromkeys([*job.required_certs, *job.preferred_certs]))
    c = _coverage("certifications", w["certifications"], wanted, cand.certs, "certifications")
    for key in wanted:
        if key in cand.expired_certs and key not in cand.certs:
            c.gaps = [g for g in c.gaps if not g.endswith(f" {key}")] + [f"{key} is held but expired"]
    comps.append(c)

    # ---- hard gates ---------------------------------------------------------------------
    gates: list[Gate] = []
    for country in job.work_authorization:
        place = COUNTRY_NAMES.get(country, country.title())
        req = f"work authorisation for {place}"
        if country in cand.work_authorization:
            gates.append(Gate(key=f"work_authorization:{country}", status="pass", requirement=req,
                              reason="candidate declared authorisation"))
        elif not cand.work_authorization:
            gates.append(Gate(key=f"work_authorization:{country}", status="unknown", requirement=req,
                              reason="work authorisation is not declared in preferences"))
        elif job.sponsorship_available:
            gates.append(Gate(key=f"work_authorization:{country}", status="unknown", requirement=req,
                              reason="not authorised; JD mentions sponsorship — needs candidate review"))
        else:
            gates.append(Gate(key=f"work_authorization:{country}", status="fail", requirement=req,
                              reason=f"candidate is not authorised to work in {place}"))
    if job.max_notice_days is not None:
        req = f"joining within {job.max_notice_days} days"
        if cand.notice_days is None:
            gates.append(Gate(key="notice_period", status="unknown", requirement=req,
                              reason="notice period is not set in preferences"))
        else:
            ok = cand.notice_days <= job.max_notice_days
            gates.append(Gate(key="notice_period", status="pass" if ok else "fail", requirement=req,
                              reason=f"candidate notice period is {cand.notice_days} days"))
    if job.mandatory_degree:
        req = f"{job.mandatory_degree} degree"
        if cand.degree_level is None:
            gates.append(Gate(key="degree", status="unknown", requirement=req,
                              reason="no verified education fact"))
        else:
            ok = DEGREE_RANK[cand.degree_level] >= DEGREE_RANK.get(job.mandatory_degree, 2)
            gates.append(Gate(key="degree", status="pass" if ok else "fail", requirement=req,
                              reason=f"verified highest degree level: {cand.degree_level}",
                              evidence=cand.degree_evidence[:1]))
    if job.hard_min_years is not None:
        req = f"minimum {job.hard_min_years:g} years (stated as mandatory)"
        if cand.total_years is None:
            gates.append(Gate(key="minimum_experience", status="unknown", requirement=req,
                              reason="no verified total experience"))
        else:
            ok = cand.total_years >= job.hard_min_years
            gates.append(Gate(key="minimum_experience", status="pass" if ok else "fail", requirement=req,
                              reason=f"verified experience {cand.total_years:g} years",
                              evidence=cand.total_years_evidence[:1]))
    for cert in job.mandatory_certs:
        req = f"certification {cert} (stated as mandatory)"
        if cert in cand.certs:
            gates.append(Gate(key=f"certification:{cert}", status="pass", requirement=req,
                              reason="verified active certification", evidence=cand.certs[cert][:1]))
        elif cert in cand.expired_certs:
            gates.append(Gate(key=f"certification:{cert}", status="fail", requirement=req,
                              reason="certification is expired"))
        else:
            gates.append(Gate(key=f"certification:{cert}", status="fail", requirement=req,
                              reason="no verified certification"))
    if job.employment_type == "contract":
        req = "contract engagement"
        if cand.accepts_contract is None:
            gates.append(Gate(key="employment_type", status="unknown", requirement=req,
                              reason="contract preference is not set"))
        else:
            gates.append(Gate(key="employment_type", status="pass" if cand.accepts_contract else "fail",
                              requirement=req,
                              reason="candidate accepts contract roles" if cand.accepts_contract
                              else "candidate excluded contract roles"))
    if job.work_mode == "onsite" and job.locations:
        req = f"on-site presence in {', '.join(job.locations)}"
        if any(loc in cand.preferred_locations for loc in job.locations):
            gates.append(Gate(key="onsite_location", status="pass", requirement=req,
                              reason="location is in the preferred list"))
        elif cand.relocation_ok is None and not cand.preferred_locations:
            gates.append(Gate(key="onsite_location", status="unknown", requirement=req,
                              reason="location preferences are not set"))
        elif cand.relocation_ok:
            gates.append(Gate(key="onsite_location", status="unknown", requirement=req,
                              reason="outside preferred locations; relocation acceptable — confirm"))
        else:
            gates.append(Gate(key="onsite_location", status="fail", requirement=req,
                              reason="outside preferred locations and relocation not acceptable"))
    if job.employer and job.employer.lower() in {e.lower() for e in cand.excluded_employers}:
        gates.append(Gate(key="excluded_employer", status="fail", requirement="employer not on exclusion list",
                          reason=f"{job.employer} is on the candidate's exclusion list"))

    earned = _r(sum(c.earned for c in comps))
    unknown = _r(sum(c.unknown_weight for c in comps))
    known = _r(100 - unknown)
    failed = [g for g in gates if g.status == "fail"]
    unk_gates = [g for g in gates if g.status == "unknown"]
    review = review_reasons([g.model_dump() for g in unk_gates], unknown)
    # a failed gate decides; otherwise anything that could not be established needs a person, never a guess
    eligibility: Literal["eligible", "ineligible", "review"] = "ineligible" if failed else "review" if review else "eligible"
    return ScoreResult(
        weights=w, earned_points=earned, unknown_weight=unknown, known_weight=known, score=earned,
        score_of_known=score_of_known(earned, known), band=band_for(earned, bands),
        eligibility=eligibility, components=comps, gates=gates, review_reasons=review,
    )
