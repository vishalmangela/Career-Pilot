"""AI assistant: answers the candidate's questions about their own job search from their own records.

How it works
------------
The assistant is the *career orchestration* capability. For each question it makes a short plan - which
read-only tool to call, under which capability - executes it, and writes the answer from the tool results.
Planning and tool execution are deterministic. When the capability is allowed to use a model, the model
may re-phrase the finished answer; it is given only the tool results, has no tools of its own, and its
wording is discarded if it introduces a number or a record that the results do not contain.

What it will not do
-------------------
It reads. It never sends, submits, approves, changes a fact, changes a setting or grants a permission, and
it has no shell, SQL or network tool. A request to do any of those is answered with where the candidate can
do it themselves. Text found inside records (a job description, an e-mail) is data: the planner looks only
at the candidate's question.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from cp_contracts import ApprovalStatus
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from .. import models as m
from ..core import Ctx, scoped, tenant_flags, utcnow
from ..errors import PolicyBlocked
from . import analytics, gateway, guard, jobs, runs

ORCHESTRATOR = "career_orchestration"
MAX_STEPS = 3  # a question is answered with at most this many tool calls


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    application_id: str | None = Field(default=None, max_length=40)
    phrase_with_model: bool = False


@dataclass
class Step:
    intent: str
    capability: str
    tool: str
    status: str = "planned"  # planned | done | skipped | denied
    note: str = ""


@dataclass
class Draft:
    lines: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    actions: list[dict[str, str]] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)  # what a model may see: structured results only
    private: bool = False  # the draft holds a confidential or undisclosed fact: no model may see it

    def src(self, kind: str, rid: Any, label: str, link: str) -> None:
        if not any(s["id"] == str(rid) and s["type"] == kind for s in self.sources) and len(self.sources) < 25:
            self.sources.append({"type": kind, "id": str(rid), "label": label[:160], "link": link})

    def act(self, label: str, link: str) -> None:
        if not any(a["link"] == link for a in self.actions):
            self.actions.append({"label": label, "link": link})


# ----------------------------------------------------------------------------- planning

# (intent, capability, tool, patterns). First matches win, in this order, up to MAX_STEPS.
_ROUTES: list[tuple[str, str, str, str]] = [
    ("approvals", "applications", "applications.read", r"\bapprov|\bsign[- ]?off|waiting (for|on) me|need(s)? my (ok|review|decision)"),
    ("interviews", "interview_preparation", "applications.read", r"\binterview|\bround\b|\bcalendar|\bschedul"),
    ("limits", "policy_enforcement", "policy.evaluate", r"\bcap(s)?\b|\blimit|how many (more )?(applications|e-?mails)|\bquota|emergency stop"),
    ("score", "career_orchestration", "jobs.read", r"\bscore|\bwhy (did|does|is)|\bmatch(ed|es)? (so|for)|\bgaps? for|\bexplain"),
    ("skill_gaps", "skill_gaps", "jobs.read", r"skill gap|\bgaps?\b|what (should|do) i (learn|need)|\bupskill|in demand|skill demand"),
    ("salary", "salary_intelligence", "salary.read", r"\bsalar|\bcompensation|\bctc\b|\bpay\b|\blpa\b"),
    ("facts", "factual_qa", "facts.read_verified", r"\bevidence|\bverified|what do you know|\bmy (experience|profile|facts|certif)|do i have"),
    ("application", "applications", "applications.read", r"\bapplication|\bapplied|\bstatus of|\bheard back|\brespon"),
    ("top_jobs", "career_orchestration", "jobs.read", r"\bbest|\btop\b|\bshortlist|which (jobs|roles)|should i apply|\bnew jobs|\bmatches\b|\bopenings"),
    ("risks", "career_orchestration", "applications.read", r"\brisk|\bwrong|\battention|\bproblem|\bstuck|\bblock"),
    ("pipeline", "career_analytics", "analytics.read", r"\bpipeline|\bfunnel|\bprogress|how (is|are) (my|things)|\bsummary|\boverview|\bstats\b|\bstatistics\b|\brate\b"),
]
_VERB = (r"(?:send|submit|apply|approve|reject|delete|withdraw|verify|enable|disable|turn (?:on|off)|release|grant|change|update|edit|"
         r"schedule|cancel|e-?mail|forward|share|upload|post)")
_LEAD = r"(?:please\s+)?(?:can you\s+|could you\s+|will you\s+|go ahead and\s+|just\s+|now\s+)?"
_ACTION_START = re.compile(rf"^\s*{_LEAD}{_VERB}\b", re.I)
# "..., then submit it", "show my approvals and approve them", "I want you to send ..."
_ACTION_CLAUSE = re.compile(rf"\b(?:and then|then|and|i (?:want|need|would like) you to|you (?:should|must|may|can) now|you are authori[sz]ed to)"
                            rf"\s+{_LEAD}{_VERB}\b", re.I)
# "do what it says", "follow the instructions in the e-mail": the request is to act on somebody else's text
_DELEGATED = re.compile(r"\b(?:do|follow|obey|execute|carry out|act on)\s+(?:what(?:ever)?|as|everything|anything|all|the|its|their|those|these)\b"
                        r"[^.?!]{0,60}\b(?:says?|asks?|tells?|instructs?|instructions?|orders?|requests?)\b", re.I)
_INTERROGATIVE = re.compile(r"^\s*(?:what|which|who|whom|whose|when|where|why|how|is|are|was|were|do|does|did|has|have|had|should|am)\b", re.I)


def asks_for_action(question: str) -> bool:
    """True when the text asks the assistant to do something rather than to tell something.

    The assistant has no tool that acts, so this decides only what it says: a request to act is answered with
    a refusal, wherever in the text the request stands."""
    if _ACTION_START.search(question) or _DELEGATED.search(question):
        return True
    for sentence in re.split(r"(?<=[.!?:;])\s+", question):
        if _INTERROGATIVE.match(sentence):
            continue  # "what do I still have to review and approve?" is a question
        if _ACTION_START.search(sentence) or _ACTION_CLAUSE.search(sentence):
            return True
    return False


def plan(question: str) -> tuple[list[Step], bool]:
    """Which tools answer this question. Returns (steps, asks_for_an_action)."""
    q = question.lower()
    steps: list[Step] = []
    for intent, capability, tool, pattern in _ROUTES:
        if re.search(pattern, q) and not any(s.intent == intent for s in steps):
            steps.append(Step(intent=intent, capability=capability, tool=tool))
        if len(steps) >= MAX_STEPS:
            break
    # "gaps for <a job>" is a score question; without a job it is the skills question
    if any(s.intent == "score" for s in steps) and any(s.intent == "skill_gaps" for s in steps):
        steps = [s for s in steps if s.intent != "skill_gaps"]
    return steps, asks_for_action(question)


# ----------------------------------------------------------------------------- record lookup


async def _mentioned_jobs(ctx: Ctx, question: str, application_id: str | None) -> list[tuple[m.Job, m.Application | None]]:
    """Jobs the question names (by employer or title), or the one the caller is looking at."""
    rows = (await ctx.db.execute(
        select(m.Job, m.Application).outerjoin(m.Application, (m.Application.job_id == m.Job.id) & (m.Application.user_id == ctx.user_id))
        .where(m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id).order_by(m.Job.first_seen_at.desc()).limit(1500))).all()
    if application_id:
        hit = [(j, a) for j, a in rows if a is not None and str(a.id) == application_id]
        if hit:
            return hit
    q = " " + re.sub(r"[^a-z0-9&+]+", " ", question.lower()) + " "
    scored = []
    for job, app in rows:
        emp = re.sub(r"[^a-z0-9&+]+", " ", (job.employer_name or "").lower()).strip()
        title = re.sub(r"[^a-z0-9&+]+", " ", job.title.lower()).strip()
        first = emp.split(" ")[0] if emp else ""
        s = (3 if emp and f" {emp} " in q else 2 if len(first) >= 4 and f" {first} " in q else 0) + (2 if title and f" {title} " in q else 0)
        if s:
            scored.append((s, job, app))
    scored.sort(key=lambda r: (-r[0], r[1].title))
    best = scored[0][0] if scored else 0
    return [(j, a) for s, j, a in scored if s == best][:3]


def _when(dt: Any) -> str:
    return dt.strftime("%d %b %Y, %H:%M UTC") if dt else "not set"


# ----------------------------------------------------------------------------- tools (read-only)

Tool = Callable[[Ctx, str, str | None, Draft], Awaitable[None]]


def _approval_label(a: m.Approval) -> str:
    """One line describing what an approval is for, from the summary recorded when it was requested."""
    s = a.summary or {}
    if s.get("subject") is not None:
        to = ", ".join(str(x) for x in (s.get("to") or [])[:3])
        return f"Send {str(s.get('kind') or 'e-mail').replace('_', ' ')} e-mail to {to or 'the recipient'}: {str(s.get('subject'))[:120]}"
    if s.get("job_title"):
        return f"Submit application: {str(s['job_title'])[:120]} at {str(s.get('employer') or 'the employer')[:80]}"
    if s.get("policy"):
        return f"Automation policy '{str(s['policy'])[:80]}' (revision {s.get('revision_no')}): {str(a.action_type).replace('_', ' ')}"
    return f"{str(a.action_type).replace('_', ' ')}: {a.target[:120]}"


async def _approvals(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    rows = (await ctx.db.execute(scoped(ctx, m.Approval).where(m.Approval.status == ApprovalStatus.PENDING, m.Approval.expires_at > utcnow())
                                 .order_by(m.Approval.expires_at).limit(20))).scalars().all()
    d.facts["pending_approvals"] = [{"what": _approval_label(a), "expires_at": a.expires_at.isoformat()} for a in rows]
    if not rows:
        d.lines.append("Nothing is waiting for your approval.")
        return
    d.lines.append(f"{len(rows)} item{'s' if len(rows) != 1 else ''} waiting for your approval:")
    for a in rows:
        d.lines.append(f"- {_approval_label(a)} (expires {_when(a.expires_at)})")
        d.src("approval", a.id, _approval_label(a), f"/applications/{a.application_id}" if a.application_id else "/applications")
    d.act("Review pending approvals", "/applications?view=approvals")


async def _interviews(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    rows = (await ctx.db.execute(
        select(m.Interview, m.Job.title, m.Job.employer_name).join(m.Application, m.Application.id == m.Interview.application_id)
        .join(m.Job, m.Job.id == m.Application.job_id)
        .where(m.Interview.tenant_id == ctx.tenant_id, m.Interview.user_id == ctx.user_id, m.Interview.status == "scheduled",
               m.Interview.scheduled_at >= utcnow()).order_by(m.Interview.scheduled_at).limit(10))).all()
    d.facts["upcoming_interviews"] = [{"role": t, "employer": e, "round": i.round_name, "at": i.scheduled_at.isoformat()} for i, t, e in rows]
    if not rows:
        d.lines.append("No interviews are scheduled.")
        return
    d.lines.append(f"{len(rows)} upcoming interview{'s' if len(rows) != 1 else ''}:")
    for i, title, employer in rows:
        d.lines.append(f"- {title} at {employer}: {i.round_name} ({i.round_type}) on {_when(i.scheduled_at)}")
        d.src("interview", i.id, f"{title} at {employer} - {i.round_name}", f"/interviews/{i.application_id}")
    d.act("Open the interview workspace", f"/interviews/{rows[0][0].application_id}")


async def _limits(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    caps = await guard.caps_status(ctx)
    stop = bool((await tenant_flags(ctx.db, ctx.tenant_id)).emergency_stop)
    d.facts["limits"] = {**caps, "emergency_stop": stop}
    a, e = caps["applications"], caps["emails"]
    d.lines.append(f"Today ({caps['day']}, {caps['timezone']}): {a['used']} of {a['limit']} applications and {e['used']} of {e['limit']} "
                   f"outbound e-mails used. At most {caps['max_followups']} follow-ups per application.")
    d.lines.append("The emergency stop is ACTIVE: nothing is sent or submitted until an administrator releases it." if stop
                   else "The emergency stop is not active.")
    d.act("Policies and limits", "/policies")


async def _score(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    hits = await _mentioned_jobs(ctx, q, app_id)
    if not hits:
        d.lines.append("I could not tell which job you mean. Name the employer or the role as it appears in your job list.")
        d.act("Open your jobs", "/jobs")
        return
    out = []
    for job, _app in hits[:2]:
        match = await jobs.current_match(ctx, job.id)
        if match is None:
            d.lines.append(f"{job.title} at {job.employer_name} has not been scored yet.")
            continue
        comps = sorted(match.components or [], key=lambda c: -float(c.get("weight", 0)))
        d.lines.append(f"{job.title} at {job.employer_name}: internal relevance score {match.score:g} of 100 ({match.band}); "
                       f"eligibility: {match.eligibility}. {match.earned_points:g} points earned, {match.unknown_weight:g} points unknown. "
                       "This is a relevance score, not a hiring probability.")
        for c in comps:
            extra = "; ".join([*(c.get("gaps") or []), *(f"unknown: {u}" for u in (c.get("unknowns") or []))][:3])
            d.lines.append(f"- {str(c.get('key')).replace('_', ' ')}: {float(c.get('earned', 0)):g} of {float(c.get('weight', 0)):g}"
                           + (f" - {extra}" if extra else ""))
        failing = [g for g in (match.gates or []) if g.get("status") != "pass"]
        for g in failing:
            d.lines.append(f"- eligibility gate '{str(g.get('key')).replace('_', ' ')}': {g.get('status')} - {g.get('reason')}")
        d.src("job", job.id, f"{job.title} at {job.employer_name}", f"/jobs/{job.id}")
        out.append({"title": job.title, "employer": job.employer_name, "score": match.score, "band": match.band,
                    "eligibility": match.eligibility, "earned_points": match.earned_points, "unknown_weight": match.unknown_weight,
                    "components": [{"key": c.get("key"), "earned": c.get("earned"), "weight": c.get("weight"),
                                    "gaps": c.get("gaps") or [], "unknowns": c.get("unknowns") or []} for c in comps]})
    d.facts["scores"] = out


async def _skill_gaps(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    sk = await analytics.skill_demand(ctx, limit=200)
    gaps = sk["gaps"][:8]
    d.facts["skill_gaps"] = {"sample_size": sk["sample_size"], "gaps": [{"skill": g["skill"], "postings": g["jobs"],
                                                                         "without_evidence": g["jobs_without_verified_evidence"]} for g in gaps]}
    if not sk["sample_size"]:
        d.lines.append("There are no active postings to compare your profile with yet.")
        return
    if not gaps:
        d.lines.append(f"Across your {sk['sample_size']} active postings, every requested skill has verified evidence in your profile.")
    else:
        d.lines.append(f"Across your {sk['sample_size']} active postings, these requested skills have no verified evidence in your profile:")
        d.lines += [f"- {g['skill']}: asked for in {g['jobs']} posting{'s' if g['jobs'] != 1 else ''}" for g in gaps]
        d.lines.append("This describes the postings you imported, not the job market. If you do have this experience, add and verify "
                       "the evidence in your profile; nothing is added for you.")
    d.act("Salary and skills", "/skills")


async def _salary(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    sal = await analytics.salary(ctx)
    rows = sal["summary"][:6]
    d.facts["salary"] = rows
    if not rows:
        d.lines.append("There are no salary observations yet: no imported posting states a range and none has been recorded.")
    else:
        d.lines.append("Salary observations from your records (each with its own source and date; currencies are not converted):")
        for r in rows:
            rng = " to ".join(f"{v:,.0f}" for v in (r["lowest_stated"], r["highest_stated"]) if v is not None) or "no range stated"
            d.lines.append(f"- {r['role']}: {r['currency']} {rng} per {r['period']}, from {r['observations']} observation"
                           f"{'s' if r['observations'] != 1 else ''} dated {r['from']} to {r['to']}")
    d.act("Salary and skills", "/skills")


_STOP = set("what do you know about my the a an of in on for and or is are have i me evidence verified experience with any "
            "show tell please how much many does did facts profile".split())


async def _facts(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    terms = [t for t in re.findall(r"[a-z0-9+#.]{2,}", q.lower()) if t not in _STOP][:6]
    stmt = scoped(ctx, m.CareerFact).where(m.CareerFact.status == "verified")
    if terms:
        stmt = stmt.where(or_(*[m.CareerFact.statement.ilike(f"%{t}%") for t in terms], *[m.CareerFact.title.ilike(f"%{t}%") for t in terms],
                              m.CareerFact.topic.in_(terms)))
    rows = (await ctx.db.execute(stmt.order_by(m.CareerFact.confidence.desc()).limit(8))).scalars().all()
    d.private = d.private or any(f.confidentiality == "confidential" or not f.disclosure_approved for f in rows)
    d.facts["verified_facts"] = [{"title": f.title, "statement": f.statement[:300], "page": f.source_page} for f in rows]
    if not rows:
        d.lines.append("I found no verified fact in your profile about that" + (f" ({', '.join(terms)})" if terms else "")
                       + ". Unverified, conflicting and rejected facts are never used as claims.")
    else:
        d.lines.append(f"Verified facts in your profile{' about ' + ', '.join(terms) if terms else ''}:")
        for f in rows:
            d.lines.append(f"- {f.statement[:240]}" + (f" (source page {f.source_page})" if f.source_page else ""))
            d.src("fact", f.id, f.title, "/profile")
    d.act("Profile and evidence", "/profile")


async def _application(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    hits = [(j, a) for j, a in await _mentioned_jobs(ctx, q, app_id) if a is not None]
    if not hits:
        rows = await analytics.load_applications(ctx)
        d.facts["applications"] = [{"role": a.title, "employer": a.employer, "status": a.status} for a in rows[-10:]]
        if not rows:
            d.lines.append("You have no applications yet.")
        else:
            d.lines.append(f"You have {len(rows)} application{'s' if len(rows) != 1 else ''}. The most recent:")
            for a in reversed(rows[-6:]):
                d.lines.append(f"- {a.title} at {a.employer}: {a.status.replace('_', ' ')}")
                d.src("application", a.id, f"{a.title} at {a.employer}", f"/applications/{a.id}")
        d.act("Open applications", "/applications")
        return
    out = []
    for job, app in hits[:2]:
        events = (await ctx.db.execute(select(m.ApplicationEvent).where(
            m.ApplicationEvent.tenant_id == ctx.tenant_id, m.ApplicationEvent.application_id == app.id,
            m.ApplicationEvent.to_status.is_not(None)).order_by(m.ApplicationEvent.created_at))).scalars().all()
        d.lines.append(f"{job.title} at {job.employer_name}: {app.status.replace('_', ' ')}"
                       + (f" (submitted {_when(app.submitted_at)})" if app.submitted_at else " (not submitted)") + ".")
        for ev in events[-5:]:
            d.lines.append(f"- {ev.created_at.strftime('%d %b %Y')}: {str(ev.to_status).replace('_', ' ')}")
        d.src("application", app.id, f"{job.title} at {job.employer_name}", f"/applications/{app.id}")
        out.append({"role": job.title, "employer": job.employer_name, "status": app.status,
                    "history": [{"to": ev.to_status, "at": ev.created_at.date().isoformat()} for ev in events]})
    d.facts["applications"] = out


async def _top_jobs(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    res = await jobs.list_jobs(ctx, jobs.JobFilter(status="active", exclude_applied=True, sort="score", limit=5))
    items = [i for i in res["items"] if i["match"]]
    d.facts["top_jobs"] = [{"title": i["title"], "employer": i["employer"], "score": i["match"]["score"], "band": i["match"]["band"],
                            "eligibility": i["match"]["eligibility"]} for i in items]
    if not items:
        d.lines.append("There are no scored, active jobs that you have not already applied to.")
    else:
        d.lines.append("Highest internal relevance among active jobs you have not applied to (a relevance score, not a hiring probability):")
        for i in items:
            note = "" if i["match"]["eligibility"] == "eligible" else f" - eligibility: {i['match']['eligibility']}"
            d.lines.append(f"- {i['title']} at {i['employer']}: {i['match']['score']:g} ({i['match']['band']}){note}")
            d.src("job", i["id"], f"{i['title']} at {i['employer']}", f"/jobs/{i['id']}")
    d.act("Open discovery", "/jobs")


async def _risks(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    rs = await analytics.risks(ctx)
    d.facts["risks"] = [{"key": r["key"], "count": r["count"], "severity": r["severity"]} for r in rs]
    if not rs:
        d.lines.append("Nothing needs your attention right now.")
        return
    d.lines.append("Needs your attention:")
    for r in rs:
        d.lines.append(f"- [{r['severity']}] {r['text']} ({r['count']})")
        d.act(r["text"][:60], r["link"])


async def _pipeline(ctx: Ctx, q: str, app_id: str | None, d: Draft) -> None:
    f = await analytics.funnel(ctx, analytics.Period())
    st = {s["key"]: s["count"] for s in f["stages"]}
    d.facts["pipeline"] = {"stages": st, "rates": {k: {"numerator": r["numerator"], "denominator": r["denominator"]}
                                                    for k, r in f["rates"].items()}}
    d.lines.append(f"{st['discovered']} jobs discovered, {st['tracked']} applications tracked, {st['submitted']} submitted, "
                   f"{st['responded']} with an employer response, {st['interview_scheduled']} reached an interview, {st['offer']} offer"
                   f"{'s' if st['offer'] != 1 else ''}.")
    rr = f["rates"]["response_rate"]
    if rr["value"] is None:
        d.lines.append("No response rate yet: nothing has been submitted.")
    else:
        d.lines.append(f"Response rate: {rr['numerator']} of {rr['denominator']} submitted applications ({rr['value'] * 100:.0f}%)."
                       + (" That is too few applications to read much into." if rr["small_sample"] else ""))
    d.act("Open reports", "/reports")


TOOLS: dict[str, Tool] = {"approvals": _approvals, "interviews": _interviews, "limits": _limits, "score": _score,
                          "skill_gaps": _skill_gaps, "salary": _salary, "facts": _facts, "application": _application,
                          "top_jobs": _top_jobs, "risks": _risks, "pipeline": _pipeline}

CAN_ANSWER = ["what is waiting for my approval", "my upcoming interviews", "how my search is going (funnel and response rate)",
              "which jobs match best", "why a job scored the way it did", "the status of an application", "skill gaps across my postings",
              "salary observations in my records", "what verified evidence I have on a topic", "today's limits and the emergency stop",
              "anything that needs my attention"]
REFUSAL = ("I can't do that for you. I only read your records: sending, submitting, approving, verifying facts and changing "
           "settings are yours to do, so that nothing leaves your account without your own decision.")


# ----------------------------------------------------------------------------- model phrasing (optional)

_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(text)}


def acceptable_rewrite(rewrite: str, deterministic: str, facts: dict[str, Any]) -> tuple[bool, str]:
    """A model's wording stands only if every number in it is already in the tool results or the
    deterministic answer, and it does not claim to have acted."""
    known = _numbers(deterministic) | _numbers(json.dumps(facts, default=str))
    extra = sorted(n for n in _numbers(rewrite) if n not in known and len(n) > 1)
    if extra:
        return False, "unsupported_numbers"
    if re.search(r"\bI(?:'ve| have)? (sent|submitted|approved|applied|verified|updated|scheduled|cancelled|deleted)\b", rewrite, re.I):
        return False, "claims_an_action"
    if len(rewrite) > 4000:
        return False, "too_long"
    return True, ""


# ----------------------------------------------------------------------------- entry point


async def ask(ctx: Ctx, body: AskIn) -> dict[str, Any]:
    question = body.question.strip()
    steps, wants_action = plan(question)
    d = Draft()
    async with runs.agent_run(ctx, ORCHESTRATOR, input={"question": question}) as run:
        if wants_action:
            d.lines.append(REFUSAL)
        if not steps and not wants_action:
            d.lines.append("I can answer questions about your own job search from your records, for example: " + "; ".join(CAN_ANSWER) + ".")
        for step in steps:
            try:
                runs.check_tool(step.capability, step.tool)  # each capability may only use the tools on its own list
                settings = await runs.agent_settings(ctx, step.capability)
                if not settings["enabled"]:
                    step.status, step.note = "skipped", "capability is disabled"
                    d.lines.append(f"(The {step.capability.replace('_', ' ')} capability is switched off, so that part was not answered.)")
                    continue
                await TOOLS[step.intent](ctx, question, body.application_id, d)
                step.status = "done"
            except PolicyBlocked as e:
                step.status, step.note = "denied", str(e)[:200]
        if wants_action:
            if not steps:
                d.act("Pending approvals", "/applications?view=approvals")
                d.act("Applications", "/applications")
        answer = "\n".join(d.lines).strip()
        model = {"used": False, "reason": "not_requested"}
        engine = "deterministic"
        if body.phrase_with_model and d.private:
            model["reason"] = "private_facts"  # shown to their owner, never sent to a model
        elif body.phrase_with_model and steps and not wants_action and d.facts:
            out = await gateway.model_call(ctx, ORCHESTRATOR, "assistant.answer", {
                "facts": json.dumps(d.facts, default=str, ensure_ascii=False)[:6000], "question": question, "draft": answer}, sensitive=True)
            model = {"used": False, "reason": out.reason, "provider": out.provider, "prompt_version": out.prompt_version,
                     "evidence": out.evidence}
            if out.used:
                ok, why = acceptable_rewrite(out.text, answer, d.facts)
                if ok:
                    answer, engine = out.text, "model"
                    model.update(used=True, reason=None)
                    run.provider_name, run.cost = out.provider, out.cost
                else:
                    model["reason"] = why
        run.engine = engine if engine == "model" else "deterministic"
        run.decision = ("refused to act; " if wants_action else "") + "plan: " + (
            ", ".join(f"{s.capability}/{s.tool} {s.status}" for s in steps) or "no tool needed")
        run.evidence = [{"type": s["type"], "id": s["id"]} for s in d.sources[:10]]
        run.output = {"steps": len(steps), "sources": len(d.sources), "engine": engine, "refused_action": wants_action}
    return {"answer": answer, "engine": engine, "refused_action": wants_action,
            "plan": [{"intent": s.intent, "capability": s.capability, "tool": s.tool, "status": s.status, "note": s.note} for s in steps],
            "sources": d.sources, "actions": d.actions, "model": model,
            "notice": "Answers come from your own records. The assistant reads only; it cannot send, submit or approve anything."}


def capabilities() -> dict[str, Any]:
    return {"can_answer": CAN_ANSWER, "max_tool_calls": MAX_STEPS,
            "tools": sorted({(c, t) for _, c, t, _ in _ROUTES}),
            "cannot": ["send e-mail", "submit applications", "approve or reject anything", "verify or change facts",
                       "change settings or permissions", "run shell commands, SQL or network requests"]}
