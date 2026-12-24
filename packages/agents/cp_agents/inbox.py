"""Inbox classification and matching. Deterministic, explainable and conservative.

Inbound mail is untrusted third-party content. It is classified by fixed patterns, screened for
instruction-like text and never executed. A classification only changes application state when the
message is matched to exactly one application with sufficient confidence.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from cp_contracts import EmailClass
from pydantic import BaseModel, Field

from .safety import screen

STATE_CHANGE_CONFIDENCE = 0.8

_RULES: list[tuple[str, float, re.Pattern[str]]] = [
    (EmailClass.BOUNCE, 0.97, re.compile(
        r"mailer-daemon|postmaster@|undeliver(?:ed|able)|delivery (?:status notification|has failed|failure)|"
        r"returned to sender|address (?:not found|rejected)|recipient address rejected|user unknown|"
        r"mailbox (?:unavailable|not found|full|does not exist)|\b5\d\d[ -]\d\.\d\.\d\b", re.I)),
    (EmailClass.OPT_OUT, 0.93, re.compile(
        r"\bunsubscribe me\b|\bremove me from\b|\bstop (?:e-?mailing|contacting|sending)\b|"
        r"\bdo not (?:contact|e-?mail|write to) (?:me|us)\b|\bplease (?:don'?t|do not) (?:contact|e-?mail)\b|"
        r"\btake me off\b|\bno longer wish to (?:receive|be contacted)\b|\bopt(?:ing)? out\b", re.I)),
    (EmailClass.OFFER, 0.9, re.compile(
        r"\b(?:pleased|delighted|happy|glad) to (?:offer|extend)\b|\boffer (?:letter|of employment)\b|"
        r"\bwe would like to (?:offer|extend an offer)\b|\bformal offer\b|\byour offer\b", re.I)),
    (EmailClass.REJECTION, 0.9, re.compile(
        r"\bregret to inform\b|\bunfortunately\b[^.]{0,140}\b(?:not|unable|won'?t|cannot)\b|"
        r"\b(?:not|won'?t) (?:be )?(?:moving|proceeding|progressing|taking) (?:forward|ahead|further)\b|"
        r"\bdecided (?:not to|to (?:move|proceed|go) (?:forward |ahead )?with (?:other|another))\b|"
        r"\bposition has been filled\b|\bnot (?:been )?(?:selected|shortlisted|successful)\b|"
        r"\bpursue other candidates\b|\bwill not be (?:progressing|considered)\b|\bunsuccessful\b", re.I)),
    (EmailClass.INTERVIEW, 0.88, re.compile(
        r"\binterview\b[^.]{0,160}\b(?:schedul|invit|slot|availab|confirm|arrang|on \w+day|at \d)|"
        r"\b(?:schedul|invit|arrang|set up)\w*[^.]{0,80}\binterview\b|\binterview (?:invitation|invite|call|round|panel)\b|"
        r"\b(?:teams|zoom|google meet|webex) (?:meeting|link|invite)\b[^.]{0,120}\b(?:discuss|interview|round)\b|"
        r"\b(?:technical|hr|managerial|final|first|second) round\b", re.I)),
    (EmailClass.ASSESSMENT, 0.86, re.compile(
        r"\b(?:online |coding |technical |aptitude |psychometric )?(?:assessment|test)\b[^.]{0,100}\b(?:complete|link|deadline|"
        r"within|attempt|invite)|\bhackerrank\b|\bcodility\b|\btake-?home (?:assignment|exercise)\b|\bcase study\b[^.]{0,60}\bsubmit\b",
        re.I)),
    (EmailClass.DOCUMENT_REQUEST, 0.84, re.compile(
        r"\b(?:please|kindly|could you|can you)\b[^.]{0,80}\b(?:share|send|provide|submit|upload|forward)\b[^.]{0,80}\b(?:"
        r"documents?|certificates?|payslips?|salary slips?|id proof|pan card|aadhaar|passport|relieving letter|offer letter|"
        r"updated (?:resume|cv)|references?|ctc details|notice period)\b", re.I)),
    (EmailClass.SHORTLIST, 0.84, re.compile(
        r"\b(?:you have|you've|your profile has) been shortlisted\b|\bshortlisted (?:for|you)\b|"
        r"\b(?:would like|like) to (?:take|move) (?:your application|you) (?:forward|ahead|to the next)\b|"
        r"\bnext (?:stage|step|round) of (?:the|our) (?:process|selection)\b|\bprofile (?:looks|is) (?:a )?(?:good|strong) (?:fit|match)\b",
        re.I)),
    (EmailClass.RECEIPT, 0.86, re.compile(
        r"\b(?:thank you|thanks) for (?:applying|your application|your interest|submitting)\b|"
        r"\b(?:we have|we've|have) received your application\b|\bapplication (?:has been |was )?(?:received|submitted)\b|"
        r"\bapplication (?:confirmation|acknowledg(?:e)?ment)\b|\bsuccessfully (?:applied|submitted)\b", re.I)),
    (EmailClass.JOB_ALERT, 0.82, re.compile(
        r"\bjob alert\b|\bnew jobs? (?:for you|matching|that match)\b|\bjobs? you may be interested\b|\brecommended jobs\b|"
        r"\bjobs matching your (?:profile|search|preferences)\b|\b\d+ new jobs?\b", re.I)),
]
_PERMANENT = re.compile(r"\b5\.\d\.\d\b|\b55\d\b|permanent(?:ly)?|does not exist|user unknown|no such user|"
                        r"address (?:not found|rejected)|account (?:disabled|does not exist)|invalid (?:recipient|address)", re.I)
_TRANSIENT = re.compile(r"\b4\.\d\.\d\b|\b45\d\b|temporar|try again later|mailbox full|over quota|delayed|will (?:be )?retr", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_URL = re.compile(r"https?://[^\s<>\"')]+", re.I)
_PLATFORMS = [("teams", re.compile(r"teams\.microsoft\.com|teams\.live\.com|microsoft teams|\bteams (?:meeting|call|link)\b", re.I)),
              ("zoom", re.compile(r"zoom\.us|\bzoom\b", re.I)),
              ("google_meet", re.compile(r"meet\.google\.com|google meet", re.I)),
              ("webex", re.compile(r"webex\.com|\bwebex\b", re.I)),
              ("phone", re.compile(r"\b(?:phone|telephonic|call you on)\b", re.I)),
              ("onsite", re.compile(r"\b(?:in person|in-person|at our office|face to face|onsite)\b", re.I))]
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])}
_MONTHS.update({k[:3]: v for k, v in list(_MONTHS.items())})
_MON = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE1 = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MON})\.?,?\s*(\d{{4}})?", re.I)
_DATE2 = re.compile(rf"\b({_MON})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s*(\d{{4}})?", re.I)
_DATE3 = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b|\b([01]?\d|2[0-3]):([0-5]\d)\b(?!\s*(?:a\.?m|p\.?m))", re.I)
_TZ = [("Asia/Kolkata", re.compile(r"\bIST\b|india(?:n)? (?:standard )?time", re.I)),
       ("Asia/Singapore", re.compile(r"\bSGT\b", re.I)), ("Asia/Dubai", re.compile(r"\bGST\b", re.I)),
       ("Europe/London", re.compile(r"\b(?:GMT|BST)\b")), ("UTC", re.compile(r"\bUTC\b")),
       ("America/New_York", re.compile(r"\b(?:EST|EDT|ET)\b")), ("America/Los_Angeles", re.compile(r"\b(?:PST|PDT|PT)\b"))]


class Classification(BaseModel):
    label: str = EmailClass.OTHER
    confidence: float = 0.3
    evidence: list[str] = Field(default_factory=list)
    alternatives: list[dict[str, Any]] = Field(default_factory=list)
    permanent_bounce: bool | None = None
    failed_recipients: list[str] = Field(default_factory=list)
    interview_at: datetime | None = None
    interview_timezone: str | None = None
    platform: str | None = None
    meeting_url: str | None = None
    automated: bool = False
    injection_flags: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def may_change_state(self) -> bool:
        return self.confidence >= STATE_CHANGE_CONFIDENCE


def _excerpt(text: str, mm: re.Match[str]) -> str:
    a, b = max(0, mm.start() - 30), min(len(text), mm.end() + 50)
    return re.sub(r"\s+", " ", text[a:b]).strip()[:180]


def parse_interview_time(text: str, *, now: datetime, default_tz: str = "Asia/Kolkata") -> tuple[datetime | None, str | None]:
    """Extract an explicit interview date and time. Returns (None, tz) unless both a date and a time are stated."""
    tz = next((name for name, pat in _TZ if pat.search(text)), default_tz)
    zone = ZoneInfo(tz)
    local_now = now.astimezone(zone)
    day = month = year = None
    if mm := _DATE3.search(text):
        year, month, day = int(mm.group(1)), int(mm.group(2)), int(mm.group(3))
    elif mm := _DATE1.search(text):
        day, month, year = int(mm.group(1)), _MONTHS[mm.group(2).lower()], int(mm.group(3)) if mm.group(3) else None
    elif mm := _DATE2.search(text):
        month, day, year = _MONTHS[mm.group(1).lower()], int(mm.group(2)), int(mm.group(3)) if mm.group(3) else None
    tm = _TIME.search(text)
    if day is None or month is None or tm is None:
        return None, tz
    if tm.group(1):
        hh, mi, ap = int(tm.group(1)), int(tm.group(2) or 0), tm.group(3).lower().replace(".", "")
        if ap == "pm" and hh < 12:
            hh += 12
        if ap == "am" and hh == 12:
            hh = 0
    else:
        hh, mi = int(tm.group(4)), int(tm.group(5))
    try:
        cand = datetime(year or local_now.year, month, day, hh, mi, tzinfo=zone)
        if year is None and cand < local_now - timedelta(days=1):
            cand = cand.replace(year=local_now.year + 1)
    except ValueError:
        return None, tz
    return cand.astimezone(UTC), tz


def classify_email(*, subject: str, body: str, from_addr: str = "", headers: dict[str, str] | None = None,
                   now: datetime | None = None, default_tz: str = "Asia/Kolkata") -> Classification:
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    now = now or datetime.now(UTC)
    text = f"{subject}\n{body}"
    hay = f"{from_addr}\n{text}"
    hits: list[tuple[str, float, str]] = []
    for label, conf, pat in _RULES:
        mm = pat.search(hay if label == EmailClass.BOUNCE else text)
        if mm:
            hits.append((str(label), conf, _excerpt(hay if label == EmailClass.BOUNCE else text, mm)))
    out = Classification(injection_flags=screen(text))
    out.automated = bool(headers.get("auto-submitted", "no").lower() != "no" or headers.get("x-autoreply")
                         or re.search(r"no-?reply|do-?not-?reply|mailer-daemon|notifications?@", from_addr, re.I))
    if "x-failed-recipients" in headers or (hits and hits[0][0] == EmailClass.BOUNCE):
        failed = _EMAIL.findall(headers.get("x-failed-recipients", "")) or [
            e for e in _EMAIL.findall(body) if not re.search(r"mailer-daemon|postmaster", e, re.I)]
        out.label, out.confidence = EmailClass.BOUNCE, 0.97
        out.evidence = [h[2] for h in hits if h[0] == EmailClass.BOUNCE][:2] or ["X-Failed-Recipients header present"]
        out.failed_recipients = sorted({e.lower() for e in failed})
        perm, trans = bool(_PERMANENT.search(text)), bool(_TRANSIENT.search(text))
        out.permanent_bounce = True if perm and not trans else False if trans and not perm else None
        if out.permanent_bounce is None:
            out.confidence = 0.75  # ambiguous permanence: never suppress on a guess
        return out
    if not hits:
        out.evidence = ["no known pattern matched"]
        return out
    hits.sort(key=lambda h: -h[1])
    # a rejection that also thanks the candidate for applying is still a rejection; an interview invitation
    # that mentions an assessment is an interview. Otherwise two different strong signals lower confidence.
    primary = hits[0]
    labels = {h[0] for h in hits}
    if EmailClass.REJECTION in labels and labels <= {EmailClass.REJECTION, EmailClass.RECEIPT}:
        primary = next(h for h in hits if h[0] == EmailClass.REJECTION)
    elif EmailClass.OFFER in labels and EmailClass.REJECTION in labels:
        primary = (EmailClass.OTHER, 0.4, "conflicting offer and rejection wording")
    out.label, out.confidence, out.evidence = primary[0], primary[1], [primary[2]]
    others = [h for h in hits if h[0] != primary[0]]
    compatible = {EmailClass.RECEIPT, EmailClass.JOB_ALERT}
    if any(h[0] not in compatible for h in others) and primary[0] not in (EmailClass.REJECTION, EmailClass.OPT_OUT):
        out.confidence = round(min(out.confidence, 0.7), 2)
    out.alternatives = [{"label": h[0], "confidence": h[1], "evidence": h[2]} for h in others]
    if out.label == EmailClass.OPT_OUT and out.automated:
        out.confidence = 0.6  # list footers say "unsubscribe"; only a person's request suppresses
    if out.label == EmailClass.INTERVIEW:
        out.interview_at, out.interview_timezone = parse_interview_time(text, now=now, default_tz=default_tz)
        out.platform = next((name for name, pat in _PLATFORMS if pat.search(text)), None)
        urls = _URL.findall(body)
        out.meeting_url = next((u.rstrip(".,;") for u in urls if re.search(r"teams\.|zoom\.us|meet\.google|webex", u, re.I)), None)
    if out.injection_flags:
        out.confidence = round(min(out.confidence, 0.75), 2)  # instruction-like content: a person reviews it
        out.evidence.append("instruction-like content detected; state changes need review")
    return out


class AppRef(BaseModel):
    application_id: str
    employer: str = ""
    employer_domains: list[str] = Field(default_factory=list)
    title: str = ""
    status: str = ""
    recruiter_emails: list[str] = Field(default_factory=list)
    external_refs: list[str] = Field(default_factory=list)
    thread_ids: list[str] = Field(default_factory=list)
    message_ids: list[str] = Field(default_factory=list)


class MatchResult(BaseModel):
    status: str  # matched | ambiguous | unmatched
    application_id: str | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    reason: str = ""


_FREE_MAIL = {"gmail.com", "outlook.com", "hotmail.com", "yahoo.com", "yahoo.co.in", "live.com", "icloud.com", "proton.me",
              "protonmail.com", "rediffmail.com", "aol.com"}


def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].lower().strip("> ") if "@" in addr else ""


def match_application(*, from_addr: str, subject: str, body: str, in_reply_to: str | None, thread_id: str | None,
                      apps: list[AppRef]) -> MatchResult:
    """Match an inbound message to one application. Any tie is reported as ambiguous and changes nothing."""
    # 1. hard identifiers: a reply to something we sent, or the same provider thread
    for a in apps:
        if in_reply_to and in_reply_to in a.message_ids:
            return MatchResult(status="matched", application_id=a.application_id, reason="reply to a message sent for this application")
    exact = [a for a in apps if thread_id and thread_id in a.thread_ids]
    if len(exact) == 1:
        return MatchResult(status="matched", application_id=exact[0].application_id, reason="same conversation thread")
    text = f"{subject}\n{body}".lower()
    dom = _domain(from_addr)
    scored: list[tuple[float, AppRef, list[str]]] = []
    for a in apps:
        score, why = 0.0, []
        if any(r and r in text for r in (x.lower() for x in a.external_refs)):
            score += 3
            why.append("application reference quoted")
        if from_addr.lower() in {e.lower() for e in a.recruiter_emails}:
            score += 2
            why.append("known recruiter address")
        if dom and dom not in _FREE_MAIL and dom in {d.lower() for d in a.employer_domains}:
            score += 1.5
            why.append("sender domain belongs to the employer")
        emp = re.sub(r"\b(pvt|private|ltd|limited|inc|llc|llp|technologies|solutions|systems|services|india)\b\.?", "",
                     a.employer.lower()).strip()
        if emp and len(emp) >= 4 and re.search(rf"\b{re.escape(emp)}\b", text):
            score += 1.5
            why.append("employer named")
        if a.title and re.search(rf"\b{re.escape(a.title.lower())}\b", text):
            score += 1.5
            why.append("role title named")
        if score > 0:
            scored.append((score, a, why))
    if not scored:
        return MatchResult(status="unmatched", reason="no application shares a reference, sender, employer or title")
    scored.sort(key=lambda s: -s[0])
    cands = [{"application_id": a.application_id, "employer": a.employer, "title": a.title, "score": s, "why": why}
             for s, a, why in scored[:5]]
    top = scored[0]
    if top[0] >= 2.5 and (len(scored) == 1 or top[0] - scored[1][0] >= 1.5):
        return MatchResult(status="matched", application_id=top[1].application_id, candidates=cands, reason="; ".join(top[2]))
    return MatchResult(status="ambiguous", candidates=cands,
                       reason="more than one application fits, or the evidence is too weak to change any status")
