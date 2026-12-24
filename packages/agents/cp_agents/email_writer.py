"""Recruiter e-mail drafting from verified facts.

Templates are deterministic. Every first-person achievement sentence is built from a publishable
fact and re-checked with the claim guard, so a draft can never introduce a fact the candidate has
not verified. Tone options change wording only.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from cp_docs.claims import PFact, check_personal_claims
from cp_docs.resume import JDTerms
from pydantic import BaseModel, Field

KINDS: tuple[str, ...] = (
    "application", "recruiter_intro", "referral", "confirmation", "reschedule", "thank_you", "follow_up", "availability",
    "document_response", "status_inquiry", "salary_discussion", "offer_clarification", "joining_date", "decline",
    "withdrawal", "reply")
EmailKind = Literal[
    "application", "recruiter_intro", "referral", "confirmation", "reschedule", "thank_you", "follow_up", "availability",
    "document_response", "status_inquiry", "salary_discussion", "offer_clarification", "joining_date", "decline",
    "withdrawal", "reply"]


class EmailDraft(BaseModel):
    kind: str
    subject: str
    body: str
    fact_ids: list[str] = Field(default_factory=list)
    problems: list[dict[str, Any]] = Field(default_factory=list)


def _one(facts: list[PFact], fact_type: str, key: str) -> tuple[Any, PFact | None]:
    for f in facts:
        if f.fact_type == fact_type and f.value.get(key) not in (None, ""):
            return f.value[key], f
    return None, None


def _metric(facts: list[PFact], name: str) -> tuple[int | None, PFact | None]:
    best: tuple[int | None, PFact | None] = (None, None)
    for f in facts:
        if f.fact_type == "metric" and f.value.get("metric") == name and isinstance(f.value.get("number"), (int, float)):
            n = int(f.value["number"])
            if best[0] is None or n > best[0]:
                best = (n, f)
    return best


def _signature(facts: list[PFact], used: list[str]) -> str:
    name, nf = _one(facts, "identity", "name")
    if not name:
        raise ValueError("a verified name is required before an e-mail can be drafted")
    used.append(nf.id)  # type: ignore[union-attr]
    lines = [str(name)]
    phone, pf = _one(facts, "contact", "phone")
    if phone and pf:
        lines.append(str(phone))
        used.append(pf.id)
    return "\n".join(lines)


def draft_email(kind: str, *, facts: list[PFact], jd: JDTerms | None = None, recipient_name: str | None = None,
                sequence_no: int = 1, attachments: list[str] | None = None, interview_round: str | None = None,
                availability: list[str] | None = None, documents: list[str] | None = None,
                submitted_on: date | None = None, reference: str | None = None, note: str | None = None,
                interview_when: str | None = None, referrer_name: str | None = None, amount_text: str | None = None,
                questions: list[str] | None = None, joining_on: str | None = None) -> EmailDraft:
    if kind not in KINDS:
        raise ValueError(f"unknown e-mail kind '{kind}'")
    used: list[str] = []
    hello = f"Dear {recipient_name}," if recipient_name else "Dear Hiring Team,"
    role = jd.title if jd and jd.title else None
    employer = jd.employer if jd and jd.employer else None
    role_at = f"the {role} position" + (f" at {employer}" if employer else "") if role else "the position"
    ref = f" (reference {reference})" if reference else ""
    sign = _signature(facts, used)
    paras: list[str] = []
    if kind == "application":
        subject = f"Application for {role}" if role else "Application"
        paras.append(f"I would like to apply for {role_at}.")
        total, tf = _metric(facts, "total_experience_years")
        lead, lf = _metric(facts, "leadership_years")
        if total and tf:
            s = f"I bring {total}+ years of professional experience"
            used.append(tf.id)
            if lead and lf:
                s += f", including {lead}+ years in leadership roles"
                used.append(lf.id)
            paras.append(s + ".")
        if attachments:
            paras.append("Attached: " + ", ".join(attachments) + ".")
        paras.append("I would welcome the opportunity to discuss the role. Thank you for your time and consideration.")
    elif kind == "follow_up":
        subject = f"Following up: {role} application" if role else "Following up on my application"
        when = f" on {submitted_on.strftime('%d %B %Y')}" if submitted_on else ""
        if sequence_no <= 1:
            paras.append(f"I am following up on my application for {role_at}{ref}, submitted{when}." if when
                         else f"I am following up on my application for {role_at}{ref}.")
            paras.append("I remain interested in the role and would be glad to provide any further information you need.")
        else:
            paras.append(f"I am writing once more regarding my application for {role_at}{ref}.")
            paras.append("If the position has been filled or the timeline has changed, a short note would be appreciated. "
                         "This is my final follow-up on this application.")
        paras.append("Thank you for your time.")
    elif kind == "thank_you":
        subject = f"Thank you: {role} discussion" if role else "Thank you for the discussion"
        rnd = f" for the {interview_round}" if interview_round else ""
        paras.append(f"Thank you for your time today{rnd} regarding {role_at}.")
        paras.append("I appreciated the conversation and the detail you shared about the role and the team.")
        paras.append("Please let me know if any further information would help with the next steps.")
    elif kind == "availability":
        subject = f"Availability: {role} interview" if role else "Interview availability"
        paras.append(f"Thank you for the invitation to interview for {role_at}.")
        if availability:
            paras.append("I am available at the following times:\n" + "\n".join(f"- {a}" for a in availability))
        else:
            paras.append("I will confirm suitable times shortly.")
        paras.append("Please let me know which slot works best, or suggest an alternative.")
    elif kind == "document_response":
        subject = f"Requested documents: {role}" if role else "Requested documents"
        paras.append(f"Thank you for your message regarding {role_at}.")
        if documents:
            paras.append("Please find attached:\n" + "\n".join(f"- {d}" for d in documents))
        else:
            paras.append("I will send the requested documents shortly.")
        paras.append("Please let me know if anything else is required.")
    elif kind == "status_inquiry":
        subject = f"Status of my application: {role}" if role else "Status of my application"
        paras.append(f"I would be grateful for an update on the status of my application for {role_at}{ref}.")
        paras.append("Thank you for your time.")
    elif kind == "withdrawal":
        subject = f"Withdrawal of application: {role}" if role else "Withdrawal of application"
        paras.append(f"I am writing to withdraw my application for {role_at}{ref}.")
        paras.append("Thank you for your time and consideration. I wish you and the team well.")
    elif kind == "recruiter_intro":
        subject = f"Introduction: {role}" if role else "Introduction"
        paras.append(f"I am writing regarding {role_at}." if role else "I am writing to introduce myself.")
        total, tf = _metric(facts, "total_experience_years")
        if total and tf:
            paras.append(f"I bring {total}+ years of professional experience.")
            used.append(tf.id)
        paras.append("If my background is relevant to roles you are working on, I would welcome a short conversation.")
    elif kind == "referral":
        subject = f"Referral request: {role}" if role else "Referral request"
        paras.append(f"I am interested in {role_at} and wondered whether you would be comfortable referring me."
                     if role else "I wondered whether you would be comfortable referring me for a suitable role.")
        if referrer_name:
            paras.append(f"{referrer_name} suggested that I contact you.")
        paras.append("I have attached my resume and would be glad to share anything else that helps. "
                     "Please feel free to decline if this is not convenient.")
    elif kind == "confirmation":
        subject = f"Confirmation: {role} interview" if role else "Interview confirmation"
        when = f" on {interview_when}" if interview_when else ""
        paras.append(f"Thank you. I confirm my attendance for the interview for {role_at}{when}.")
        paras.append("Please let me know if anything is required from me beforehand.")
    elif kind == "reschedule":
        subject = f"Request to reschedule: {role} interview" if role else "Request to reschedule the interview"
        when = f" scheduled for {interview_when}" if interview_when else ""
        paras.append(f"I am writing regarding the interview for {role_at}{when}. Unfortunately I am unable to attend at that time.")
        if availability:
            paras.append("Could we consider one of these alternatives?\n" + "\n".join(f"- {a}" for a in availability))
        else:
            paras.append("Could we arrange an alternative time? I will share suitable slots promptly.")
        paras.append("I apologise for the inconvenience and remain very interested in the role.")
    elif kind == "salary_discussion":
        subject = f"Compensation discussion: {role}" if role else "Compensation discussion"
        paras.append(f"Thank you for the discussion regarding {role_at}.")
        # a figure appears only when the candidate typed it for this message; nothing is inferred
        paras.append(f"My expectation is {amount_text}." if amount_text
                     else "Could you share the compensation range and structure budgeted for this role?")
        paras.append("I would be glad to discuss the overall structure, including fixed and variable components.")
    elif kind == "offer_clarification":
        subject = f"Clarification on the offer: {role}" if role else "Clarification on the offer"
        paras.append(f"Thank you for the offer for {role_at}.")
        if questions:
            paras.append("Before I respond, could you clarify the following?\n" + "\n".join(f"- {q}" for q in questions))
        else:
            paras.append("Before I respond, I would appreciate clarification on a few points and will list them shortly.")
        paras.append("Thank you for your patience.")
    elif kind == "joining_date":
        subject = f"Joining date: {role}" if role else "Joining date"
        paras.append(f"Thank you for the update regarding {role_at}.")
        paras.append(f"I can join on {joining_on}." if joining_on
                     else "I will confirm my joining date once my notice period has been agreed with my current employer.")
        paras.append("Please let me know the onboarding steps and any documents required.")
    elif kind == "decline":
        subject = f"Regarding the {role} opportunity" if role else "Regarding the opportunity"
        paras.append(f"Thank you for considering me for {role_at}.")
        paras.append("After careful thought I have decided not to proceed. I appreciate the time you and the team invested.")
        paras.append("I wish you every success in filling the role.")
    else:  # reply
        subject = f"Re: {role}" if role else "Re: your message"
        paras.append("Thank you for your message.")
    if note:
        paras.insert(len(paras) - 1 if len(paras) > 1 else len(paras), note.strip())
    body = "\n\n".join([hello, *paras, "Kind regards,", sign])
    report = check_personal_claims("\n".join(paras), facts)
    problems = [{"text": p.text, "reason": p.reason, "unsupported": p.unsupported} for p in report.problems]
    return EmailDraft(kind=kind, subject=subject, body=body, fact_ids=sorted(set(used)), problems=problems)


def check_draft(subject: str, body: str, facts: list[PFact]) -> list[dict[str, Any]]:
    """Guard for candidate edits: an edited draft may not assert unverified personal facts."""
    report = check_personal_claims(f"{subject}\n{body}", facts)
    return [{"text": p.text, "reason": p.reason, "unsupported": p.unsupported} for p in report.problems]
