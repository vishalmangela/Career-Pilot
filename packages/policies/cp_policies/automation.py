"""Automation policies: typed schema, plain-English compiler, schedule maths and dry-run simulation.

Everything here is deterministic and free of I/O so that a policy can be compiled, diffed,
simulated and replayed with identical results.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from cp_contracts.taxonomy import CITY_ALIASES, COUNTRY_OF_CITY, term_regex, title_matches_role
from pydantic import BaseModel, Field, field_validator, model_validator

SCHEMA_VERSION = 1
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
EXTERNAL_ACTIONS = {"send_email", "submit_application"}
PREPARE_ACTIONS = {"prepare_resume", "prepare_cover_letter", "prepare_email"}
ACTION_TYPES = Literal[
    "shortlist", "prioritize", "prepare_resume", "prepare_cover_letter", "prepare_email", "request_approval",
    "send_email", "submit_application", "schedule_followups", "archive", "notify",
]
FIELDS = {"score", "band", "eligibility", "unknown_weight", "posting_age_days", "work_mode", "location",
          "employer", "source", "seniority", "title"}
OPS = Literal[">=", ">", "<=", "<", "==", "!=", "in", "not_in", "contains"]


class Schedule(BaseModel):
    kind: Literal["interval", "daily"] = "interval"
    every_hours: int | None = Field(default=4, ge=1, le=24)
    at: str | None = None  # "HH:MM" local time, for kind == "daily"
    days: list[str] = Field(default_factory=lambda: list(DAYS))
    timezone: str = "Asia/Kolkata"

    @field_validator("at")
    @classmethod
    def _at(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
            raise ValueError("at must be HH:MM (24h)")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        ZoneInfo(v)
        return v

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[str]) -> list[str]:
        bad = [d for d in v if d not in DAYS]
        if bad or not v:
            raise ValueError(f"days must be a non-empty subset of {DAYS}")
        return [d for d in DAYS if d in v]

    @model_validator(mode="after")
    def _shape(self) -> Schedule:
        if self.kind == "daily" and not self.at:
            raise ValueError("daily schedules need 'at'")
        if self.kind == "daily":
            self.every_hours = None
        else:
            self.at = None
        if self.kind == "interval" and not self.every_hours:
            raise ValueError("interval schedules need 'every_hours'")
        return self


class Trigger(BaseModel):
    type: Literal["schedule", "job_imported", "manual"] = "schedule"
    schedule: Schedule | None = Field(default_factory=Schedule)


class Search(BaseModel):
    roles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)  # canonical city keys
    remote_countries: list[str] = Field(default_factory=list)  # remote roles based in these countries
    max_posting_age_days: int | None = Field(default=7, ge=1, le=365)
    sources: list[str] = Field(default_factory=list)  # empty = all enabled sources
    exclude_employers: list[str] = Field(default_factory=list)
    exclude_prior_applications: bool = True


class Condition(BaseModel):
    field: str
    op: OPS
    value: Any

    @field_validator("field")
    @classmethod
    def _field(cls, v: str) -> str:
        if v not in FIELDS:
            raise ValueError(f"unknown field '{v}'; allowed: {sorted(FIELDS)}")
        return v


class Action(BaseModel):
    type: ACTION_TYPES
    params: dict[str, Any] = Field(default_factory=dict)


class Branch(BaseModel):
    name: str
    when: list[Condition] = Field(default_factory=list)  # all must hold; empty = always
    actions: list[Action]
    stop: bool = True  # first matching branch wins unless stop is False


class Limits(BaseModel):
    max_applications_per_day: int = Field(default=10, ge=0, le=200)
    max_emails_per_day: int = Field(default=10, ge=0, le=500)
    max_followups: int = Field(default=2, ge=0, le=5)
    followup_business_days: list[int] = Field(default_factory=lambda: [5, 10])
    max_retries: int = Field(default=3, ge=0, le=10)
    max_jobs_per_run: int = Field(default=50, ge=1, le=500)
    budget_per_run: float | None = Field(default=None, ge=0)  # model spend ceiling, provider currency


class Approvals(BaseModel):
    """Separate permissions for e-mail and for submission. Both default to always-ask."""

    email: Literal["always", "policy"] = "always"
    submission: Literal["always", "policy"] = "always"


class Thresholds(BaseModel):
    shortlist: float = 80
    prioritize: float = 90


class PolicyDefinition(BaseModel):
    schema_version: int = SCHEMA_VERSION
    name: str
    description: str = ""
    trigger: Trigger = Field(default_factory=Trigger)
    search: Search = Field(default_factory=Search)
    branches: list[Branch]
    limits: Limits = Field(default_factory=Limits)
    approvals: Approvals = Field(default_factory=Approvals)
    thresholds: Thresholds = Field(default_factory=Thresholds)

    @model_validator(mode="after")
    def _guard(self) -> PolicyDefinition:
        for b in self.branches:
            types = [a.type for a in b.actions]
            if "send_email" in types and self.approvals.email == "always" and "request_approval" not in types:
                raise ValueError(f"branch '{b.name}': send_email requires request_approval while e-mail approval is 'always'")
            if ("submit_application" in types and self.approvals.submission == "always"
                    and "request_approval" not in types):
                raise ValueError(
                    f"branch '{b.name}': submit_application requires request_approval while submission approval is 'always'")
        if len(self.limits.followup_business_days) < self.limits.max_followups:
            raise ValueError("followup_business_days must list a delay for every allowed follow-up")
        if sorted(self.limits.followup_business_days) != self.limits.followup_business_days:
            raise ValueError("followup_business_days must be ascending")
        return self

    def digest(self) -> str:
        return hashlib.sha256(
            json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


def default_policy() -> PolicyDefinition:
    """Specification defaults: discovery every four hours (Asia/Kolkata), postings up to seven days old,
    shortlist at 80, prioritise at 90, ten applications and ten e-mails a day, follow-ups after five and
    ten business days, at most two. Every e-mail and submission needs approval."""
    return PolicyDefinition(
        name="Default discovery and shortlisting",
        description="Discover, score and shortlist. Nothing is sent or submitted without approval.",
        trigger=Trigger(type="schedule", schedule=Schedule(kind="interval", every_hours=4, timezone="Asia/Kolkata")),
        search=Search(max_posting_age_days=7),
        branches=[
            Branch(name="prioritise", when=[Condition(field="score", op=">=", value=90),
                                            Condition(field="eligibility", op="!=", value="ineligible")],
                   actions=[Action(type="shortlist"), Action(type="prioritize"), Action(type="notify")]),
            Branch(name="shortlist", when=[Condition(field="score", op=">=", value=80),
                                           Condition(field="eligibility", op="!=", value="ineligible")],
                   actions=[Action(type="shortlist")]),
        ],
    )


EIGHT_AM_INSTRUCTION = (
    "Every morning at 8 AM find Cloud Operations Head, Cloud Delivery Head and VP Cloud roles in Mumbai, Pune or "
    "remote India posted in the last seven days. For matches of at least 85%, prepare the resume, cover letter and "
    "email for my approval."
)

# ----------------------------------------------------------------------------- plain-English compiler

_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
        "ten": 10, "eleven": 11, "twelve": 12, "fourteen": 14, "fifteen": 15, "twenty": 20, "thirty": 30,
        "a": 1, "an": 1}
_COUNTRIES = {"india": "india", "singapore": "singapore", "uae": "uae", "uk": "uk", "usa": "usa", "us": "usa"}


class CompileError(ValueError):
    def __init__(self, message: str, notes: list[str]):
        super().__init__(message)
        self.notes = notes


def _num(tok: str) -> int | None:
    tok = tok.lower()
    if tok.isdigit():
        return int(tok)
    return _NUM.get(tok)


def _split_list(text: str) -> list[str]:
    parts = re.split(r"\s*,\s*|\s+and\s+|\s+or\s+|\s*/\s*", text.strip())
    return [p.strip(" .") for p in parts if p.strip(" .")]


def _parse_time(text: str) -> str | None:
    mm = re.search(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?", text, re.I)
    if not mm:
        return None
    h, mi, ap = int(mm.group(1)), int(mm.group(2) or 0), (mm.group(3) or "").lower().replace(".", "")
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if not ap and re.search(r"\b(evening|night)\b", text, re.I) and h < 12:
        h += 12
    if h > 23 or mi > 59:
        return None
    return f"{h:02d}:{mi:02d}"


def compile_instruction(text: str, *, timezone: str = "Asia/Kolkata", name: str | None = None
                        ) -> tuple[PolicyDefinition, list[str]]:
    """Compile one plain-English automation instruction into a typed policy.

    The compiler only accepts what it fully understands. It never widens permissions: unless the
    instruction explicitly says to send or submit *without approval*, nothing external is automatic.
    """
    notes: list[str] = []
    src = " ".join(text.strip().split())
    low = src.lower()
    if not src:
        raise CompileError("instruction is empty", notes)

    # --- schedule
    sched: Schedule | None = None
    mm = re.search(r"\bevery\s+(\w+)\s+hours?\b", low)
    if mm and _num(mm.group(1)):
        sched = Schedule(kind="interval", every_hours=_num(mm.group(1)), timezone=timezone)
    elif re.search(r"\b(hourly|every hour)\b", low):
        sched = Schedule(kind="interval", every_hours=1, timezone=timezone)
    else:
        at = _parse_time(low)
        daily = re.search(r"\b(every|each)\s+(morning|day|evening|night|weekday|working day)\b|\bdaily\b", low)
        if daily and not at:
            default = {"morning": "08:00", "evening": "18:00", "night": "21:00"}.get(daily.group(2) or "", "08:00")
            at = default
            notes.append(f"no time given; using {default}")
        if at and daily:
            days = DAYS[:5] if re.search(r"\b(weekday|working day)", low) else list(DAYS)
            sched = Schedule(kind="daily", at=at, days=days, timezone=timezone)
        elif at:
            sched = Schedule(kind="daily", at=at, timezone=timezone)
            notes.append("no recurrence given; assuming every day")
    if sched is None:
        raise CompileError("could not find a schedule (for example 'every morning at 8 AM' or 'every 4 hours')", notes)

    # --- roles: text between the search verb and the word "role(s)"/"job(s)"/"position(s)"
    mm = re.search(r"\b(?:find|search for|look for|discover|get)\s+(.+?)\s+(?:roles?|jobs?|positions?|openings?)\b",
                   src, re.I)
    if not mm:
        raise CompileError("could not find which roles to search for (expected '... find A, B and C roles ...')", notes)
    roles = _split_list(mm.group(1))
    if not roles:
        raise CompileError("no roles listed", notes)
    after_roles = src[mm.end():]

    # --- locations: "in X, Y or remote Z" up to the next clause
    locations: list[str] = []
    remote: list[str] = []
    lm = re.match(r"\s*in\s+(.+?)(?=\s+posted\b|\s+from\b|\s+with\b|\.|$)", after_roles, re.I)
    if lm:
        for item in _split_list(lm.group(1)):
            il = item.lower()
            rm = re.fullmatch(r"remote(?:\s+(?:in|within|across))?\s+(\w+)", il)
            if rm and rm.group(1) in _COUNTRIES:
                remote.append(_COUNTRIES[rm.group(1)])
                continue
            if il == "remote":
                remote.append("any")
                continue
            city = next((c for c, al in CITY_ALIASES.items() if term_regex(al).fullmatch(il)), None)
            if city:
                locations.append(city)
            else:
                raise CompileError(f"unknown location '{item}'", notes)
    else:
        notes.append("no location given; all locations are searched")

    # --- posting age
    age: int | None = None
    am = re.search(r"\b(?:posted|published)\s+(?:in|within)\s+the\s+(?:last|past)\s+(\w+)\s+(day|days|week|weeks|hours?)\b", low)
    if am and _num(am.group(1)):
        n = _num(am.group(1)) or 0
        unit = am.group(2)
        age = n * 7 if unit.startswith("week") else max(1, n // 24) if unit.startswith("hour") else n
    elif re.search(r"\bposted\s+today\b", low):
        age = 1
    else:
        age = 7
        notes.append("no posting age given; using 7 days")

    # --- threshold
    tm = re.search(r"\b(?:at least|minimum(?: of)?|>=|above|over|more than)\s*(\d{1,3})\s*(?:%|percent)", low)
    op: OPS = ">="
    if tm:
        threshold = float(tm.group(1))
        if re.search(r"\b(above|over|more than)\s*\d", low):
            op = ">"
    else:
        tm2 = re.search(r"\b(\d{1,3})\s*(?:%|percent)\s*(?:or (?:more|higher|above)|\+|and above)", low)
        if not tm2:
            raise CompileError("could not find a match threshold (for example 'at least 85%')", notes)
        threshold = float(tm2.group(1))
    if not 0 <= threshold <= 100:
        raise CompileError("threshold must be between 0 and 100", notes)

    # --- actions (only inside the clause that follows the threshold)
    clause = low[tm.end():] if tm else low
    actions: list[Action] = []
    if re.search(r"\bresumes?\b|\bcv\b", clause):
        actions.append(Action(type="prepare_resume"))
    if re.search(r"\bcover letters?\b", clause):
        actions.append(Action(type="prepare_cover_letter"))
    if re.search(r"\be-?mails?\b", clause):
        actions.append(Action(type="prepare_email"))
    wants_send = bool(re.search(r"\b(send|submit|apply)\b", clause))
    no_approval = bool(re.search(r"\b(without|no)\s+(my\s+)?approval\b|\bautomatically\b|\bauto[- ]?(send|submit|apply)\b",
                                 clause))
    asks_approval = bool(re.search(r"\bfor\s+(my\s+)?(approval|review)\b|\bwith\s+(my\s+)?approval\b", clause))
    if not actions and not wants_send:
        raise CompileError("could not find what to do with matches (resume, cover letter, e-mail …)", notes)
    approvals = Approvals()
    if wants_send and no_approval:
        # explicit, separate grant per channel — still subject to server-side caps and the emergency stop
        if re.search(r"\b(send|e-?mail)\b", clause):
            approvals.email = "policy"
            actions.append(Action(type="send_email"))
        if re.search(r"\b(submit|apply)\b", clause):
            approvals.submission = "policy"
            actions.append(Action(type="submit_application"))
        notes.append("instruction explicitly grants automatic dispatch; caps and emergency stop still apply")
    else:
        actions.append(Action(type="request_approval"))
        if wants_send and not asks_approval:
            notes.append("'send/submit' without an explicit 'without approval' is treated as approval-required")

    definition = PolicyDefinition(
        name=name or "Morning shortlist preparation",
        description=src,
        trigger=Trigger(type="schedule", schedule=sched),
        search=Search(roles=roles, locations=locations, remote_countries=remote, max_posting_age_days=age),
        branches=[Branch(
            name=f"match {op} {threshold:g}",
            when=[Condition(field="score", op=op, value=threshold),
                  Condition(field="eligibility", op="!=", value="ineligible")],
            actions=actions,
        )],
        approvals=approvals,
    )
    return definition, notes


# ----------------------------------------------------------------------------- schedule maths


def next_runs(schedule: Schedule, after: datetime, n: int = 1) -> list[datetime]:
    """Next ``n`` fire times strictly after ``after`` (timezone-aware, returned in UTC)."""
    tz = ZoneInfo(schedule.timezone)
    local = after.astimezone(tz)
    out: list[datetime] = []
    if schedule.kind == "interval":
        # anchored at local midnight so that fire times are stable across restarts
        step = schedule.every_hours or 4
        day = local.date()
        while len(out) < n:
            for h in range(0, 24, step):
                cand = datetime.combine(day, time(h, 0), tzinfo=tz)
                if cand > local and DAYS[cand.weekday()] in schedule.days and len(out) < n:
                    out.append(cand.astimezone(UTC))
            day += timedelta(days=1)
        return out
    hh, mi = map(int, (schedule.at or "08:00").split(":"))
    day = local.date()
    while len(out) < n:
        cand = datetime.combine(day, time(hh, mi), tzinfo=tz)
        if cand > local and DAYS[cand.weekday()] in schedule.days:
            out.append(cand.astimezone(UTC))
        day += timedelta(days=1)
    return out


def temporal_schedule_spec(schedule: Schedule) -> dict[str, Any]:
    """Describe the schedule for the durable scheduler (Temporal Schedule spec fields)."""
    dow = ",".join(str((DAYS.index(d) + 1) % 7) for d in schedule.days)
    if schedule.kind == "daily":
        hh, mi = (schedule.at or "08:00").split(":")
        return {"cron": f"{int(mi)} {int(hh)} * * {dow}", "timezone": schedule.timezone}
    return {"cron": f"0 */{schedule.every_hours} * * {dow}", "timezone": schedule.timezone}


def add_business_days(start: date, n: int, holidays: set[date] | None = None) -> date:
    """Date ``n`` business days after ``start`` (Mon–Fri, minus the supplied holidays)."""
    holidays = holidays or set()
    d = start
    left = n
    while left > 0:
        d += timedelta(days=1)
        if d.weekday() < 5 and d not in holidays:
            left -= 1
    return d


def followup_due_dates(initial_contact: datetime, limits: Limits, tz: str = "Asia/Kolkata",
                       holidays: set[date] | None = None, at: time = time(10, 0)) -> list[datetime]:
    """Due times for follow-ups, counted in business days from the *initial* contact."""
    zone = ZoneInfo(tz)
    start = initial_contact.astimezone(zone).date()
    out = []
    for days in limits.followup_business_days[: limits.max_followups]:
        d = add_business_days(start, days, holidays)
        out.append(datetime.combine(d, at, tzinfo=zone).astimezone(UTC))
    return out


def local_day(now: datetime, tz: str) -> date:
    return now.astimezone(ZoneInfo(tz)).date()


# ----------------------------------------------------------------------------- evaluation & simulation


class JobView(BaseModel):
    """The slice of a job a policy may look at."""

    job_id: str
    title: str
    employer: str = ""
    source: str = ""
    locations: list[str] = Field(default_factory=list)
    country: str | None = None
    work_mode: str | None = None
    seniority: str | None = None
    posted_at: datetime | None = None
    score: float | None = None
    band: str | None = None
    eligibility: str | None = None
    unknown_weight: float | None = None
    has_application: bool = False
    application_status: str | None = None


def _cmp(op: str, left: Any, right: Any) -> bool:
    if left is None:
        return False
    try:
        if op == ">=":
            return left >= right
        if op == ">":
            return left > right
        if op == "<=":
            return left <= right
        if op == "<":
            return left < right
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op == "in":
            return left in right
        if op == "not_in":
            return left not in right
        if op == "contains":
            return str(right).lower() in str(left).lower()
    except TypeError:
        return False
    return False


# Application statuses a policy may still work on. Everything is idempotent, so an application whose
# documents are prepared but which has not gone out (a daily cap, a pending approval, an interrupted run)
# stays in scope and is finished by a later run. Once it is being submitted, or after, a policy leaves it alone.
OPEN_FOR_POLICY = (None, "discovered", "analyzed", "shortlisted", "resume_generated", "review", "approved")


def search_match(search: Search, job: JobView, now: datetime) -> tuple[bool, list[str]]:
    """Does the job fall inside the policy's search? Returns ``(matched, reasons_for_exclusion)``."""
    why: list[str] = []
    if search.roles and not any(title_matches_role(job.title, r) for r in search.roles):
        why.append("title does not match any searched role")
    if search.locations or search.remote_countries:
        in_city = any(c in job.locations for c in search.locations)
        country = job.country or next((COUNTRY_OF_CITY.get(c) for c in job.locations if c in COUNTRY_OF_CITY), None)
        remote_ok = job.work_mode == "remote" and (
            "any" in search.remote_countries or (country is not None and country in search.remote_countries))
        if not in_city and not remote_ok:
            why.append("location is outside the searched locations")
    if search.max_posting_age_days is not None:
        if job.posted_at is None:
            why.append("posting date unknown")
        elif (now - job.posted_at) > timedelta(days=search.max_posting_age_days):
            why.append(f"posted more than {search.max_posting_age_days} days ago")
    if search.sources and job.source not in search.sources:
        why.append("source not selected")
    if job.employer and job.employer.lower() in {e.lower() for e in search.exclude_employers}:
        why.append("employer excluded")
    if search.exclude_prior_applications and job.has_application and job.application_status not in OPEN_FOR_POLICY:
        why.append("already applied, or the application is closed")
    return (not why), why


def _field_value(job: JobView, field: str, now: datetime) -> Any:
    if field == "posting_age_days":
        return None if job.posted_at is None else (now - job.posted_at).total_seconds() / 86400
    if field == "location":
        return ",".join(job.locations)
    return getattr(job, field, None)


def evaluate(defn: PolicyDefinition, job: JobView, now: datetime) -> tuple[list[Branch], list[str]]:
    """Branches that fire for this job, in order, honouring ``stop``."""
    matched, why = search_match(defn.search, job, now)
    if not matched:
        return [], why
    fired: list[Branch] = []
    for b in defn.branches:
        if all(_cmp(c.op, _field_value(job, c.field, now), c.value) for c in b.when):
            fired.append(b)
            if b.stop:
                break
    if not fired:
        why.append("no branch condition met")
    return fired, why


class PlannedAction(BaseModel):
    job_id: str
    title: str
    employer: str
    branch: str
    action: str
    external: bool
    needs_approval: bool
    blocked_by: str | None = None


class Simulation(BaseModel):
    policy_digest: str
    evaluated_at: datetime
    jobs_considered: int
    jobs_matched: int
    affected: list[dict[str, Any]]
    planned: list[PlannedAction]
    external_actions: list[PlannedAction]
    excluded: list[dict[str, Any]]
    caps: dict[str, Any]
    next_runs: list[datetime]
    summary: str


def simulate(defn: PolicyDefinition, jobs: list[JobView], now: datetime, *, applications_today: int = 0,
             emails_today: int = 0, emergency_stop: bool = False) -> Simulation:
    """Dry run. Lists every record that would be touched and every external action that would be
    requested, without performing anything."""
    planned: list[PlannedAction] = []
    affected: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    apps_left = max(0, defn.limits.max_applications_per_day - applications_today)
    mails_left = max(0, defn.limits.max_emails_per_day - emails_today)
    matched = 0
    ordered = sorted(jobs, key=lambda j: (-(j.score or -1), j.job_id))
    for job in ordered:
        fired, why = evaluate(defn, job, now)
        if not fired:
            excluded.append({"job_id": job.job_id, "title": job.title, "employer": job.employer, "reasons": why})
            continue
        if matched >= defn.limits.max_jobs_per_run:
            excluded.append({"job_id": job.job_id, "title": job.title, "employer": job.employer,
                             "reasons": ["per-run job limit reached"]})
            continue
        matched += 1
        acts: list[str] = []
        for b in fired:
            for a in b.actions:
                external = a.type in EXTERNAL_ACTIONS
                needs = external and (
                    (a.type == "send_email" and defn.approvals.email == "always")
                    or (a.type == "submit_application" and defn.approvals.submission == "always"))
                blocked = None
                if external:
                    if emergency_stop:
                        blocked = "emergency stop is active"
                    elif a.type == "send_email":
                        if mails_left <= 0:
                            blocked = "daily e-mail cap reached"
                        else:
                            mails_left -= 1
                    elif a.type == "submit_application":
                        if apps_left <= 0:
                            blocked = "daily application cap reached"
                        else:
                            apps_left -= 1
                planned.append(PlannedAction(job_id=job.job_id, title=job.title, employer=job.employer,
                                             branch=b.name, action=a.type, external=external,
                                             needs_approval=needs or a.type == "request_approval", blocked_by=blocked))
                acts.append(a.type)
        affected.append({"job_id": job.job_id, "title": job.title, "employer": job.employer, "score": job.score,
                         "band": job.band, "eligibility": job.eligibility, "actions": acts})
    external = [p for p in planned if p.external]
    nxt = next_runs(defn.trigger.schedule, now, 3) if defn.trigger.schedule else []
    auto = [p for p in external if not p.needs_approval and not p.blocked_by]
    summary = (
        f"{matched} of {len(jobs)} jobs match. {len([p for p in planned if p.action in PREPARE_ACTIONS])} documents "
        f"or drafts would be prepared; {len(external)} external action(s) would be requested, "
        f"{len(auto)} of them without a per-item approval."
    )
    return Simulation(
        policy_digest=defn.digest(), evaluated_at=now, jobs_considered=len(jobs), jobs_matched=matched,
        affected=affected, planned=planned, external_actions=external, excluded=excluded,
        caps={"applications_per_day": defn.limits.max_applications_per_day, "applications_used": applications_today,
              "emails_per_day": defn.limits.max_emails_per_day, "emails_used": emails_today,
              "applications_remaining_after": apps_left, "emails_remaining_after": mails_left},
        next_runs=nxt, summary=summary,
    )


# ----------------------------------------------------------------------------- visual editor graph


def to_graph(defn: PolicyDefinition) -> dict[str, Any]:
    """Nodes and edges for the visual editor (React Flow). The typed definition stays the source of truth."""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    sch = defn.trigger.schedule
    trig = (f"Every day at {sch.at} ({sch.timezone})" if sch and sch.kind == "daily"
            else f"Every {sch.every_hours} h ({sch.timezone})" if sch else defn.trigger.type)
    nodes.append({"id": "trigger", "type": "trigger", "label": trig, "data": defn.trigger.model_dump(mode="json")})
    s = defn.search
    nodes.append({"id": "search", "type": "search",
                  "label": f"{len(s.roles) or 'All'} role(s) · {len(s.locations) + len(s.remote_countries) or 'any'} "
                           f"location(s) · ≤{s.max_posting_age_days} d",
                  "data": s.model_dump(mode="json")})
    edges.append({"id": "e-trigger-search", "source": "trigger", "target": "search"})
    prev = "search"
    for i, b in enumerate(defn.branches):
        bid = f"branch-{i}"
        cond = " and ".join(f"{c.field} {c.op} {c.value}" for c in b.when) or "always"
        nodes.append({"id": bid, "type": "branch", "label": f"If {cond}", "data": b.model_dump(mode="json")})
        edges.append({"id": f"e-{prev}-{bid}", "source": prev, "target": bid,
                      "label": "" if prev == "search" else "else"})
        last = bid
        for j, a in enumerate(b.actions):
            aid = f"{bid}-action-{j}"
            nodes.append({"id": aid, "type": "external" if a.type in EXTERNAL_ACTIONS else
                          "approval" if a.type == "request_approval" else "action",
                          "label": a.type.replace("_", " "), "data": a.model_dump(mode="json")})
            edges.append({"id": f"e-{last}-{aid}", "source": last, "target": aid, "label": "then" if j == 0 else ""})
            last = aid
        prev = bid
    return {"nodes": nodes, "edges": edges}
