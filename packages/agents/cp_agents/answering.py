"""Grounded interview answers.

An answer is assembled from three kinds of material that are kept visibly apart:

* the candidate's **verified cases and facts** (the only source of first-person claims),
* **general knowledge** from the curated knowledge base, with references,
* an explicitly labelled **hypothetical scenario** when no verified example fits.

The composer never invents personal evidence. Every draft passes the personal-claim check before it
is returned, and anything unsupported is removed and reported.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, Literal

from cp_docs.claims import PFact, check_personal_claims, sentences, strip_unsupported
from pydantic import BaseModel, Field

from . import knowledge as kb
from .listening import ConversationState, Detected

FORMATS: dict[str, tuple[int, int]] = {
    "short_30_40": (30, 40), "short_60_75": (60, 75), "short_120_150": (120, 150), "detailed": (150, 250),
    "star": (70, 230), "practical_case": (70, 230), "technical_deep_dive": (180, 330), "executive": (80, 160),
    "architecture_diagram": (50, 220), "troubleshooting": (90, 240),
}
FORMAT_LABELS = {
    "short_30_40": "Short (30-40 words)", "short_60_75": "Short (60-75 words)", "short_120_150": "Short (120-150 words)",
    "detailed": "Detailed (150-250 words)", "star": "STAR", "practical_case": "Practical case", "technical_deep_dive": "Technical deep dive",
    "executive": "Executive", "architecture_diagram": "Architecture diagram", "troubleshooting": "Troubleshooting",
}
Persona = Literal["engineer", "architect", "delivery", "executive"]
PERSONAS: tuple[str, ...] = ("engineer", "architect", "delivery", "executive")
PERSONA_FOCUS = {"engineer": "execution", "architect": "trade-offs", "delivery": "customers and operations",
                 "executive": "strategy, risk and financial impact"}
HYPOTHETICAL_LABEL = "Hypothetical scenario - not your experience"
GENERAL_LABEL = "General knowledge - not a statement about your experience"
CASE_LABEL = "From your verified case library"

FRAMES: dict[str, dict[str, str]] = {
    "en": {"points": "Key points", "detail": "In more detail", "case": "Example", "follow": "Likely follow-ups", "hypo": HYPOTHETICAL_LABEL},
    "hi": {"points": "मुख्य बिंदु", "detail": "विस्तार से", "case": "उदाहरण", "follow": "संभावित अगले प्रश्न", "hypo": "काल्पनिक परिदृश्य - आपका अनुभव नहीं"},
    "mr": {"points": "मुख्य मुद्दे", "detail": "सविस्तर", "case": "उदाहरण", "follow": "संभाव्य पुढील प्रश्न", "hypo": "काल्पनिक परिस्थिती - तुमचा अनुभव नाही"},
    "hinglish": {"points": "Main points", "detail": "Thoda detail mein", "case": "Example", "follow": "Aage ke possible sawaal",
                 "hypo": "Hypothetical scenario - aapka experience nahi"},
}

_STOP = set("a an the of to in on for with and or but is are was were be been being it its this that these those as at by from you your "
            "we our i me my they them their he she his her do does did how what why when where which who whom can could would should "
            "will shall may might have has had not no yes about into over under than then so if there here tell describe explain give "
            "time example situation walk through please kindly us handled handle handling one some any all more most very also just".split())


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9+#./-]*", text.lower()) if w not in _STOP and len(w) > 2}


def words(text: str) -> int:
    return len(re.findall(r"\S+", text))


class CaseDoc(BaseModel):
    """A verified, already redacted case from the candidate's case library."""

    id: str
    title: str = ""
    industry: str | None = None
    problem: str = ""
    constraints: str = ""
    architecture: str = ""
    role: str = ""
    investigation: str = ""
    root_cause: str = ""
    technical_actions: str = ""
    managerial_actions: str = ""
    resolution: str = ""
    impact: str = ""
    lessons: str = ""
    tags: list[str] = Field(default_factory=list)
    evidence_fact_ids: list[str] = Field(default_factory=list)
    confidentiality: str = "internal"
    redacted: bool = False

    def text(self) -> str:
        return " ".join([self.title, self.industry or "", self.problem, self.constraints, self.architecture, self.role, self.investigation,
                         self.root_cause, self.technical_actions, self.managerial_actions, self.resolution, self.impact, self.lessons,
                         " ".join(self.tags)])

    def as_fact(self) -> PFact:
        return PFact(id=f"case:{self.id}", fact_type="case", title=self.title, statement=self.text())


class Answer(BaseModel):
    question: str
    resolved_question: str
    format: str
    persona: str
    language: str = "en"
    language_support: Literal["full", "framing_only"] = "full"
    source: Literal["verified_case", "general_knowledge", "hypothetical", "facts", "none"]
    labels: list[str] = Field(default_factory=list)
    talking_points: list[str] = Field(default_factory=list)
    text: str = ""
    expanded: str = ""
    case: dict[str, Any] | None = None
    diagram: str = ""
    follow_ups: list[str] = Field(default_factory=list)
    mistakes: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    references: list[dict[str, str]] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    uncertainty: str = ""
    needs_clarification: bool = False
    clarification: str = ""
    word_count: int = 0
    word_limits: tuple[int, int] = (0, 0)
    within_limits: bool = True
    removed_claims: list[dict[str, Any]] = Field(default_factory=list)
    contradictions: list[dict[str, str]] = Field(default_factory=list)
    frames: dict[str, str] = Field(default_factory=dict)
    topic_keys: list[str] = Field(default_factory=list)
    revision_key: str = ""
    # whether a model re-worded the composed answer, and if not, why the composed answer stands
    model: dict[str, Any] = Field(default_factory=dict)


# ----------------------------------------------------------------------------- retrieval of cases and facts


def case_score(query: str, topic_keys: list[str], case: CaseDoc) -> tuple[float, int]:
    q = _tokens(query)
    for k in topic_keys[:2]:
        t = kb.TOPIC_BY_KEY.get(k)
        if t:
            q |= _tokens(" ".join(t.keywords)) | _tokens(t.title)
    if not q:
        return 0.0, 0
    c = _tokens(case.text())
    tags = _tokens(" ".join(case.tags) + " " + case.title)
    hit = q & c
    score = (len(hit) + len(q & tags)) / (len(q) + 4)
    return score, len(hit)


def best_case(query: str, topic_keys: list[str], cases: list[CaseDoc], *, min_score: float = 0.14, min_hits: int = 2) -> CaseDoc | None:
    """The closest verified case, or ``None`` when nothing fits well enough to be presented as an example."""
    best: tuple[float, CaseDoc] | None = None
    for c in cases:
        if c.confidentiality == "confidential":
            continue
        s, hits = case_score(query, topic_keys, c)
        if hits >= min_hits and s >= min_score and (best is None or s > best[0]):
            best = (s, c)
    return best[1] if best else None


def relevant_facts(topic_keys: list[str], query: str, facts: list[PFact], limit: int = 3) -> list[PFact]:
    tax = {kb.TOPIC_BY_KEY[k].topic for k in topic_keys if k in kb.TOPIC_BY_KEY}
    q = _tokens(query)
    scored: list[tuple[int, PFact]] = []
    for f in facts:
        if f.confidentiality == "confidential" or f.fact_type in ("identity", "contact"):
            continue
        s = (3 if f.topic in tax else 0) + len(q & _tokens(f"{f.title} {f.statement}"))
        if s >= 2:
            scored.append((s, f))
    scored.sort(key=lambda x: -x[0])
    return [f for _, f in scored[:limit]]


# ----------------------------------------------------------------------------- word fitting

_CLAUSE = re.compile(r"(?<=[,;:])\s+|\s+(?=(?:and|but|so|because|while|which)\b)")


def _first(text: str, n: int = 1) -> str:
    return " ".join(sentences(text)[:n]).strip()


def _end(s: str) -> str:
    s = s.strip().rstrip(",;:")
    return s if s.endswith((".", "!", "?")) else s + "."


def fit(pool: list[str], lo: int, hi: int) -> tuple[str, bool]:
    """Join sentences from ``pool`` (most important first) into a text of ``lo``..``hi`` words."""
    out: list[str] = []
    n = 0
    for s in pool:
        s = s.strip()
        if not s:
            continue
        w = words(s)
        if n + w <= hi:
            out.append(_end(s))
            n += w
        elif n < lo:
            # take the longest clause-prefix of this sentence that still fits
            parts = _CLAUSE.split(s)
            for k in range(len(parts) - 1, 0, -1):
                cand = " ".join(parts[:k])
                cw = words(cand)
                if cw >= 4 and n + cw <= hi:
                    out.append(_end(cand))
                    n += cw
                    break
        if n >= lo and n + 6 > hi:
            break
    if n < lo:
        # last resort: fill from remaining material word by word, ending on a whole word
        rest = " ".join(p for p in pool if _end(p.strip()) not in out).split()
        take = rest[: max(0, min(hi, lo + (hi - lo) // 2) - n)]
        if len(take) >= 3:
            out.append(_end(" ".join(take)))
            n += len(take)
    text = " ".join(out)
    n = words(text)
    return text, lo <= n <= hi


# ----------------------------------------------------------------------------- composition


def _persona_lens(t: kb.KTopic, persona: str) -> list[str]:
    return {"engineer": t.execution or t.steps, "architect": t.tradeoffs, "delivery": t.delivery, "executive": t.executive}.get(persona, []) or []


def _points_for(t: kb.KTopic, persona: str, n: int = 5) -> list[str]:
    lens = _persona_lens(t, persona)
    if persona == "executive":
        pts = [*lens[:2], *t.points[:n]]
    elif persona == "architect":
        pts = [*t.points[:3], *lens[:2], *t.points[3:]]
    elif persona == "delivery":
        pts = [*t.points[:2], *lens[:2], *t.points[2:]]
    else:
        pts = [*t.points[:2], *lens[:2], *t.points[2:]]
    return list(dict.fromkeys(pts))[:n]


def _case_view(c: CaseDoc) -> dict[str, Any]:
    return {"kind": "verified", "label": CASE_LABEL, "id": c.id, "title": c.title, "industry": c.industry,
            "situation": _first(c.problem, 2), "constraints": _first(c.constraints, 1), "role": _first(c.role, 2),
            "investigation": _first(c.investigation, 2), "root_cause": _first(c.root_cause, 2),
            "actions": " ".join(x for x in [_first(c.technical_actions, 2), _first(c.managerial_actions, 2)] if x),
            "result": " ".join(x for x in [_first(c.resolution, 1), _first(c.impact, 2)] if x), "lessons": _first(c.lessons, 1),
            "redacted": c.redacted, "evidence_fact_ids": c.evidence_fact_ids}


def _star_pool(c: CaseDoc) -> list[str]:
    cv = _case_view(c)
    pool = [f"Situation: {cv['situation']}" if cv["situation"] else "", f"My role: {cv['role']}" if cv["role"] else "",
            f"Actions: {cv['actions']}" if cv["actions"] else "", f"Result: {cv['result']}" if cv["result"] else "",
            f"Root cause: {cv['root_cause']}" if cv["root_cause"] else "", f"Lesson: {cv['lessons']}" if cv["lessons"] else "",
            f"Constraints: {cv['constraints']}" if cv["constraints"] else "", f"Investigation: {cv['investigation']}" if cv["investigation"] else ""]
    return [p for p in pool if p]


def _hypothetical(t: kb.KTopic | None, question: str) -> dict[str, Any]:
    steps = (t.steps or t.points)[:6] if t else []
    text = ("Consider a hypothetical case. " + " ".join(f"Step {i + 1}: {s}" for i, s in enumerate(steps))) if steps else ""
    return {"kind": "hypothetical", "label": HYPOTHETICAL_LABEL, "title": f"Hypothetical: {t.title}" if t else "Hypothetical scenario",
            "text": text, "steps": steps,
            "note": "No verified case in your library fits this question. Present this as how you would approach it, not as something you did."}


_GENERIC_POINTS = ["Restate the question briefly to confirm scope before answering.", "State your approach in one sentence, then give two or three supporting points.",
                   "Name the trade-off or risk you would watch for.", "Offer to go deeper on the part the interviewer cares about."]


def compose(question: Detected | str, *, facts: list[PFact] | None = None, cases: list[CaseDoc] | None = None, fmt: str | None = None,
            persona: str = "architect", language: str = "en", state: ConversationState | None = None,
            hr_answers: dict[str, str] | None = None, library_hint: dict[str, Any] | None = None) -> Answer:
    """Build a grounded answer. ``facts`` must be publishable facts; ``cases`` verified, redacted cases."""
    from .listening import detect_questions, find_contradictions

    if isinstance(question, str):
        found = detect_questions(question, state)
        det = found[0] if found else Detected(text=question, resolved_text=question, kind="implied", category="general")
    else:
        det = question
    facts = [f for f in (facts or []) if f.confidentiality != "confidential"]
    cases = [c for c in (cases or []) if c.confidentiality != "confidential"]
    persona = persona if persona in PERSONAS else "architect"
    language = language if language in FRAMES else "en"
    topic_keys = list(det.topic_keys) or ([library_hint["knowledge_key"]] if library_hint and library_hint.get("knowledge_key") else [])
    topics = [kb.TOPIC_BY_KEY[k] for k in topic_keys if k in kb.TOPIC_BY_KEY]
    main = topics[0] if topics else None
    auto_format = fmt is None and not det.format_hint  # nobody asked for a length: it follows the material available
    if fmt is None:
        fmt = det.format_hint or {"behavioral": "star", "leadership": "star" if det.personal else "detailed", "troubleshooting": "troubleshooting",
                                  "executive": "executive", "hr": "short_60_75"}.get(det.category, "detailed")
    if fmt not in FORMATS:
        fmt = "detailed"
    lo, hi = FORMATS[fmt]
    a = Answer(question=det.text, resolved_question=det.resolved_text, format=fmt, persona=persona, language=language,
               language_support="full" if language == "en" else "framing_only", source="none", word_limits=(lo, hi),
               frames=FRAMES[language], topic_keys=topic_keys)
    if det.needs_clarification:
        a.needs_clarification, a.clarification = True, det.clarification
        a.talking_points = [det.clarification]
        a.text, a.uncertainty = det.clarification, "The question could not be resolved against the current discussion."
        a.word_count, a.within_limits = words(a.text), True
        return a

    query = det.resolved_text
    follow_case = None
    if det.kind == "follow_up" and state and state.last_case_id:
        follow_case = next((c for c in cases if c.id == state.last_case_id), None)
    wants_example = det.personal or fmt in ("star", "practical_case")
    case = follow_case or (best_case(query, topic_keys, cases) if (wants_example or det.category in ("scenario", "troubleshooting", "technical")) else None)
    pool: list[str] = []

    intro = bool(_INTRO_RE.search(query))
    if intro:
        order = {"metric": 0, "experience": 1, "employment": 1, "role": 1, "education": 3, "certification": 4, "achievement": 2, "skill": 5}
        usable = sorted([f for f in facts if f.fact_type in order and (f.statement or f.title)], key=lambda f: order[f.fact_type])
        if usable:
            a.source, a.labels = "facts", ["Built only from your verified facts"]
            a.talking_points = [f.statement or f.title for f in usable[:5]]
            pool = [f.statement or f.title for f in usable[:12]]
            a.evidence += [{"type": "fact", "id": f.id, "statement": f.statement or f.title} for f in usable[:12]]
            a.follow_ups = ["Why this role, and why now?", "Which of these experiences is most relevant here?"]
            a.mistakes = ["Reciting the resume line by line.", "Running longer than two minutes."]
        else:
            a.talking_points = ["No verified facts are available yet, so no career summary is suggested.",
                                "Verify your profile facts first; nothing about your background is invented."]
            pool = list(a.talking_points)
            a.uncertainty = "No verified facts on file."
    elif det.category == "hr":
        hr_answers = hr_answers or {}
        key = next((k for k, pat in _HR_KEYS if pat.search(query)), None)
        known = hr_answers.get(key or "")
        a.source = "facts" if known else "none"
        if known:
            a.talking_points = [known, "Keep the answer short and consistent with your application.", "Offer flexibility only where you genuinely have it."]
            pool = [known, "This matches what is recorded in your approved answers."]
            a.evidence.append({"type": "approved_answer", "key": key})
        else:
            a.talking_points = ["No approved answer is recorded for this question, so no figure or commitment is suggested.",
                                "Decide your position beforehand and state it plainly.",
                                "It is acceptable to say you would like to understand the full role and package before giving a number."]
            pool = list(a.talking_points)
            a.uncertainty = "No approved personal answer on file. Add one under reusable answers; nothing is invented here."
        a.mistakes = ["Volunteering a figure or commitment you have not decided on.", "Contradicting your application."]
    elif wants_example and case is not None:
        a.source, a.labels = "verified_case", [CASE_LABEL]
        cv = _case_view(case)
        a.case = cv
        a.talking_points = [p for p in [cv["situation"], f"My role: {cv['role']}" if cv["role"] else "", cv["actions"], cv["result"],
                                        f"Lesson: {cv['lessons']}" if cv["lessons"] else ""] if p][:5]
        pool = _star_pool(case)
        if det.kind == "follow_up":
            focus = {"root cause": "root_cause", "what caused": "root_cause", "happened next": "result", "what happened": "result",
                     "then what": "result", "what next": "result", "outcome": "result", "result": "result", "how did it end": "result",
                     "why": "investigation", "how did you find": "investigation", "learn": "lessons", "differently": "lessons",
                     "cost": "constraints", "constraint": "constraints"}
            # what was actually asked decides the lead; the resolved text also names the earlier subject, which must not win
            for hay in (det.text.lower(), query.lower()):
                field = next((f for needle, f in focus.items() if needle in hay and cv.get(f)), None)
                if field:
                    pool = [f"{field.replace('_', ' ').capitalize()}: {cv[field]}", *pool]
                    a.talking_points = [cv[field], *[p for p in a.talking_points if p != cv[field]]][:5]
                    break
        a.evidence.append({"type": "case", "id": case.id, "title": case.title, "fact_ids": case.evidence_fact_ids})
        if main:
            a.keywords, a.follow_ups, a.mistakes = main.keywords[:8], main.follow_ups[:4], main.mistakes[:3]
            a.references = [r.model_dump() for r in main.refs[:3]]
        if case.redacted:
            a.labels.append("Customer identity and internal terms are redacted")
    elif wants_example:
        a.source, a.labels = "hypothetical", [HYPOTHETICAL_LABEL]
        a.case = _hypothetical(main, query)
        base = (main.points[:4] if main else _GENERIC_POINTS[:4])
        a.talking_points = ["No verified example in your case library fits this question.", *[f"A strong answer would show: {p[0].lower()}{p[1:]}" for p in base[:3]],
                            "If you have a real example, add it to the case library and verify it before using it."][:5]
        pool = ["No verified example from your experience matches this question, so the following is a hypothetical illustration.",
                *( [a.case["text"]] if a.case["text"] else []), *base]
        a.uncertainty = "No verified case matches. This is a hypothetical illustration and must not be presented as your own experience."
        if main:
            a.keywords, a.follow_ups, a.mistakes = main.keywords[:8], main.follow_ups[:4], main.mistakes[:3]
            a.references = [r.model_dump() for r in main.refs[:3]]
    elif main is not None:
        a.source, a.labels = "general_knowledge", [GENERAL_LABEL]
        pts = _points_for(main, persona)
        # a question about one aspect of the design under discussion (what if the region fails, replication, objectives,
        # cost) is answered for that design first, then in general
        anchor = next((t for t in topics if t.key in kb.PLATFORM_TOPICS), None)
        focus = kb.aspects_of(det.text) if (anchor is not None or det.kind == "follow_up") else []
        continuing = bool(state and state.turn_no > 0 and anchor is not None and anchor.key in state.topic_keys and anchor.key != main.key)
        lead = list(dict.fromkeys(s for asp in focus for t in ([anchor] if anchor is not None else topics) for s in kb.aspect_sentences(t, asp)))
        if lead and (continuing or det.kind == "follow_up" or main.key != (anchor.key if anchor else main.key)):
            pts = list(dict.fromkeys([*lead[:3], *pts]))[:5]
        else:
            lead = []
        if state and state.architecture and (det.kind == "follow_up" or continuing):
            pts = [f"Building on the design already discussed ({', '.join(state.architecture[-3:])}):", *pts][:5]
        a.talking_points = pts[:5]
        lens = _persona_lens(main, persona)
        extra = [p for t in topics[1:] for p in t.points[:2]]
        if fmt == "troubleshooting":
            steps = main.steps or main.points
            pool = [main.points[0], *[f"Step {i + 1}: {s}" for i, s in enumerate(steps)], *main.deep[:2], *lens]
        elif fmt == "architecture_diagram":
            a.diagram = main.diagram or kb.TOPIC_BY_KEY["architecture_tradeoffs"].diagram
            pool = [*main.points[:4], *main.tradeoffs[:2], *lens]
        elif fmt == "executive":
            pool = [*(main.executive or []), *main.points[:3], *main.tradeoffs[:1], *main.deep[:2]]
        elif fmt == "technical_deep_dive":
            pool = [*main.points, *main.deep, *main.tradeoffs, *(main.execution or []), *extra]
        elif persona == "executive":
            pool = [*(main.executive or []), *main.points, *main.deep]
        else:
            pool = [*pts, *lens, *main.deep, *[p for p in main.points if p not in pts], *extra, *main.tradeoffs, *main.execution,
                    *main.delivery, *main.executive]
        if lead:
            pool = [*lead, *[p for p in pool if p not in lead and not p.endswith(":")]]
        a.expanded = " ".join(_end(s) for s in list(dict.fromkeys([*lead, *main.deep, *lens, *main.tradeoffs]))[:9])
        a.keywords, a.follow_ups, a.mistakes = main.keywords[:10], main.follow_ups[:5], main.mistakes[:4]
        a.references = [r.model_dump() for t in topics[:2] for r in t.refs[:3]]
        if not a.diagram and fmt in ("technical_deep_dive",) and main.diagram:
            a.diagram = main.diagram
        if case is not None:
            a.case = {**_case_view(case), "label": f"Related verified case: {CASE_LABEL.lower()}"}
            a.evidence.append({"type": "case", "id": case.id, "title": case.title, "fact_ids": case.evidence_fact_ids})
        elif det.category in ("troubleshooting", "scenario"):
            a.case = _hypothetical(main, query)
            a.labels.append(HYPOTHETICAL_LABEL)
            a.uncertainty = "No verified incident in your case library matches; the worked example is hypothetical."
    else:
        a.source = "none"
        a.talking_points = _GENERIC_POINTS[:4]
        pool = list(_GENERIC_POINTS)
        a.uncertainty = "No grounded material matches this question. These points give structure only; add your own verified content."
        a.needs_clarification = det.category == "general"
        a.clarification = "Could you say a little more about what you would like covered?" if a.needs_clarification else ""

    for f in relevant_facts(topic_keys, query, facts):
        a.evidence.append({"type": "fact", "id": f.id, "statement": f.statement or f.title})
    a.talking_points = [_end(p) if not p.endswith(":") else p for p in dict.fromkeys(a.talking_points) if p][:5]
    while len(a.talking_points) < 3 and main is not None:
        nxt = next((p for p in [*main.points, *main.deep] if _end(p) not in a.talking_points), None)
        if nxt is None:
            break
        a.talking_points.append(_end(nxt))
    pool = [p for p in dict.fromkeys(pool) if not p.endswith(":")]
    text, ok = fit(pool, lo, hi)
    if not ok and auto_format and fmt == "detailed" and a.source != "none" and words(text) < lo:
        # there is not enough grounded material for a detailed answer: give the longest format it does fill,
        # rather than padding it or labelling a short answer "detailed"
        available = words(" ".join(pool))
        for alt in ("short_120_150", "short_60_75", "short_30_40"):
            if available >= FORMATS[alt][0]:
                fmt, (lo, hi) = alt, FORMATS[alt]
                text, ok = fit(pool, lo, hi)
                a.format, a.word_limits = fmt, (lo, hi)
                break
    support = [*facts, *[c.as_fact() for c in cases]]
    cleaned, removed = strip_unsupported(text, support)
    if removed:
        a.removed_claims = [p.model_dump() for p in removed]
        text = cleaned
        ok = lo <= words(text) <= hi
    a.talking_points = [p for p in a.talking_points if check_personal_claims(p, support).ok]
    if not a.expanded:
        a.expanded = " ".join(_end(s) for s in pool[:10])
    a.expanded, removed2 = strip_unsupported(a.expanded, support)
    a.removed_claims += [p.model_dump() for p in removed2]
    if a.source == "none":
        a.word_limits, ok = (0, hi), words(text) <= hi  # nothing grounded to fill a length target with
    a.text, a.word_count, a.within_limits = text, words(text), ok
    if state is not None:
        a.contradictions = find_contradictions(state, text)
    a.revision_key = f"{fmt}:{persona}:{language}:{a.source}:{','.join(topic_keys[:2])}"
    return a


_INTRO_RE = re.compile(r"\b(walk me through your (?:career|background|profile|resume|cv|journey)|tell me about yourself|introduce yourself|"
                       r"your (?:background|career so far|professional journey)|about yourself)\b", re.I)
_HR_KEYS: list[tuple[str, re.Pattern[str]]] = [
    ("notice_period", re.compile(r"notice period|how soon|join", re.I)), ("expected_ctc", re.compile(r"salary|compensation|ctc|package|expected pay", re.I)),
    ("relocation", re.compile(r"relocat|travel", re.I)), ("work_mode", re.compile(r"hybrid|remote|work from|office", re.I)),
    ("work_authorization", re.compile(r"work (?:authori[sz]ation|permit|visa)|right to work", re.I)),
    ("reason_for_change", re.compile(r"why (?:are you|do you want to) (?:leaving|leave|looking)|reason for (?:change|leaving)", re.I)),
]


def review_draft(draft: str, facts: list[PFact], cases: list[CaseDoc] | None = None) -> dict[str, Any]:
    """Check a spoken-answer draft (typed, pasted or produced by a model) and remove invented personal claims."""
    support = [*[f for f in facts if f.confidentiality != "confidential"], *[c.as_fact() for c in (cases or []) if c.confidentiality != "confidential"]]
    cleaned, removed = strip_unsupported(draft, support)
    return {"ok": not removed, "text": cleaned, "removed": [p.model_dump() for p in removed],
            "message": "" if not removed else "Statements that are not supported by your verified facts were removed."}


def stream_events(a: Answer) -> Iterator[dict[str, Any]]:
    """Ordered stream: talking points first, then the concise answer, the expanded explanation, the case
    and likely follow-ups."""
    for i, p in enumerate(a.talking_points):
        yield {"type": "talking_point", "index": i, "text": p}
    yield {"type": "summary", "text": a.text, "word_count": a.word_count, "format": a.format, "labels": a.labels}
    for s in sentences(a.expanded):
        yield {"type": "expanded", "text": s}
    if a.diagram:
        yield {"type": "diagram", "text": a.diagram}
    if a.case:
        yield {"type": "case", "case": a.case}
    yield {"type": "follow_ups", "items": a.follow_ups}
    yield {"type": "done", "source": a.source, "uncertainty": a.uncertainty, "keywords": a.keywords, "references": a.references,
           "evidence": a.evidence, "within_limits": a.within_limits, "removed_claims": len(a.removed_claims),
           "needs_clarification": a.needs_clarification, "contradictions": a.contradictions, "language_support": a.language_support, "model": a.model}


def compare_formats(question: str, *, facts: list[PFact], cases: list[CaseDoc], formats: list[str], persona: str = "architect") -> list[dict[str, Any]]:
    out = []
    for f in formats:
        a = compose(question, facts=facts, cases=cases, fmt=f, persona=persona)
        out.append({"format": f, "label": FORMAT_LABELS.get(f, f), "word_count": a.word_count, "limits": list(a.word_limits),
                    "within_limits": a.within_limits, "text": a.text, "talking_points": a.talking_points, "source": a.source,
                    "labels": a.labels, "diagram": a.diagram or None})
    return out
