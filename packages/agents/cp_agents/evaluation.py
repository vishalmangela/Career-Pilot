"""Evidence-based evaluation of practice answers, coaching reports and practice plans.

Scores are computed from observable properties of an answer (coverage of expected points, structure,
length, pace, repetition, filler words). They are practice indicators, not a prediction of an interview
outcome. The functions return metrics and matched keywords only, so nothing here needs the transcript
to be stored.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from pydantic import BaseModel, Field

from . import knowledge as kb

DIMENSIONS = ("correctness", "relevance", "clarity", "duration", "repetition", "leadership", "communication")
WEIGHTS = {"correctness": 0.26, "relevance": 0.18, "clarity": 0.14, "duration": 0.10, "repetition": 0.08, "leadership": 0.10, "communication": 0.14}
TARGET_SECONDS = {"hr": (15, 60), "behavioral": (75, 150), "leadership": (75, 150), "scenario": (75, 165), "troubleshooting": (60, 150),
                  "technical": (60, 150), "advanced_technical": (60, 165), "executive": (60, 135), "high_priority": (60, 150), "general": (45, 120)}
WPM = 140.0

_FILLER = re.compile(r"\b(um+|uh+|er+|ah+|hmm+|you know|i mean|basically|actually|literally|kind of|sort of|like i said|so yeah|right\?|okay so)\b", re.I)
_HEDGE = re.compile(r"\b(maybe|perhaps|i think|i guess|probably|not sure|i believe|somewhat|more or less)\b", re.I)
_STRUCT = re.compile(r"\b(first(?:ly)?|second(?:ly)?|third(?:ly)?|then|next|finally|because|therefore|as a result|so that|for example|"
                     r"in summary|the result|the outcome|my role|situation|step \d)\b", re.I)
_OWNERSHIP = re.compile(r"\b(i (?:led|decided|owned|drove|set|built|hired|coached|negotiated|took|introduced|restructured|escalated|agreed)|"
                        r"my (?:role|decision|team|responsibility)|i was (?:responsible|accountable))\b", re.I)
_PEOPLE = re.compile(r"\b(team|stakeholder|customer|client|manager|engineer|people|coach|mentor|feedback|trust|morale|communicat\w+)\b", re.I)
_OUTCOME = re.compile(r"\b(result|outcome|reduced|improved|increased|saved|delivered|restored|achieved|within \d|by \d+|\d+ ?%|percent)\b", re.I)
_STAR = {"situation": re.compile(r"\b(situation|context|at the time|we had|there was|the problem|faced|when i)\b", re.I),
         "action": re.compile(r"\b(i (?:did|led|decided|set|built|introduced|worked|took|asked|created|ran|moved|raised)|we (?:did|built|moved|ran|raised|added))\b", re.I),
         "result": _OUTCOME}
_STOP = set("a an the of to in on for with and or but is are was were be been it its this that as at by from you your we our i me my they "
            "them do does did how what why when where which who can could would should will have has had not so if then there".split())


def _tok(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9+#/&-]*", text.lower())]


def _content(text: str) -> set[str]:
    return {w for w in _tok(text) if w not in _STOP and len(w) > 2}


def _covered(keyword: str, low: str, tokens: set[str]) -> bool:
    k = keyword.lower()
    if k in low:
        return True
    parts = [p for p in _tok(k) if p not in _STOP and len(p) > 2]
    return bool(parts) and all(any(t.startswith(p[: max(4, len(p) - 2)]) for t in tokens) for p in parts)


class AnswerEval(BaseModel):
    scores: dict[str, float]
    overall: float
    covered: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    applicable: list[str] = Field(default_factory=list)


def _band(value: float, lo: float, hi: float, slack: float) -> float:
    if lo <= value <= hi:
        return 100.0
    d = (lo - value) if value < lo else (value - hi)
    return max(0.0, 100.0 - 100.0 * d / slack)


def evaluate_answer(*, question: str, answer: str, category: str = "technical", expected_keywords: list[str] | None = None,
                    knowledge_key: str | None = None, duration_s: float | None = None, personal: bool = False) -> AnswerEval:
    """Score one answer. ``answer`` is used transiently; only metrics and keyword names are returned."""
    topic = kb.TOPIC_BY_KEY.get(knowledge_key or "")
    expected = list(dict.fromkeys([*(expected_keywords or []), *(topic.keywords if topic else [])]))[:12]
    low = answer.lower()
    toks = _tok(answer)
    tokset = set(toks)
    n = len(toks)
    sents = [s for s in re.split(r"(?<=[.!?])\s+|\n+", answer.strip()) if s.strip()]
    notes: list[str] = []
    if n < 5:
        return AnswerEval(scores={d: 0.0 for d in DIMENSIONS}, overall=0.0, missing=expected, applicable=list(DIMENSIONS),
                          metrics={"word_count": n, "sentences": len(sents)}, notes=["No substantive answer was given."])
    covered = [k for k in expected if _covered(k, low, tokset)]
    missing = [k for k in expected if k not in covered]
    star = {k: bool(p.search(answer)) for k, p in _STAR.items()}
    if personal:
        specifics = bool(re.search(r"\d", answer))
        correctness = 25.0 * sum(star.values()) + (25.0 if specifics else 0.0)
        if not star["result"]:
            notes.append("No clear result or outcome was stated.")
        if not specifics:
            notes.append("No specific figure, date or scale was given.")
    elif expected:
        correctness = min(100.0, 100.0 * len(covered) / max(4, min(len(expected), 7)))
    else:
        correctness = 60.0 if n >= 40 else 40.0
        notes.append("No reference points exist for this question, so correctness is a neutral estimate.")
    q = _content(question) | ({w for k in expected for w in _content(k)})
    rel_hits = len(q & tokset)
    relevance = min(100.0, 100.0 * rel_hits / max(3, min(len(q), 8)))
    avg_len = n / max(1, len(sents))
    struct = len(_STRUCT.findall(answer))
    clarity = 0.6 * _band(avg_len, 9, 26, 22) + 0.4 * min(100.0, 34.0 * struct)
    secs = duration_s if duration_s and duration_s > 0 else n / WPM * 60.0
    lo, hi = TARGET_SECONDS.get(category, TARGET_SECONDS["general"])
    duration = _band(secs, lo, hi, max(45.0, hi * 0.6))
    wpm = n / secs * 60.0 if secs > 0 else 0.0
    tri = [" ".join(toks[i:i + 3]) for i in range(max(0, n - 2))]
    rep_ratio = 1.0 - len(set(tri)) / len(tri) if tri else 0.0
    repetition = max(0.0, 100.0 - 400.0 * rep_ratio)
    fillers = len(_FILLER.findall(answer))
    hedges = len(_HEDGE.findall(answer))
    per100 = (fillers + 0.5 * hedges) * 100.0 / n
    communication = max(0.0, 100.0 - 14.0 * per100) * (1.0 if duration_s is None else 0.5 + 0.5 * _band(wpm, 110, 175, 70) / 100.0)
    lead_applicable = category in ("leadership", "behavioral", "executive", "scenario") or personal
    leadership = (34.0 * bool(_OWNERSHIP.search(answer)) + 33.0 * bool(_PEOPLE.search(answer)) + 33.0 * bool(_OUTCOME.search(answer))
                  ) if lead_applicable else 0.0
    scores = {"correctness": correctness, "relevance": relevance, "clarity": clarity, "duration": duration, "repetition": repetition,
              "leadership": leadership, "communication": communication}
    applicable = [d for d in DIMENSIONS if d != "leadership" or lead_applicable]
    wsum = sum(WEIGHTS[d] for d in applicable)
    overall = sum(scores[d] * WEIGHTS[d] for d in applicable) / wsum
    if secs < lo:
        notes.append(f"Short for this kind of question: about {int(secs)} s against a target of {lo}-{hi} s.")
    elif secs > hi:
        notes.append(f"Long for this kind of question: about {int(secs)} s against a target of {lo}-{hi} s.")
    if fillers >= 3:
        notes.append(f"{fillers} filler words were used.")
    if rep_ratio > 0.08:
        notes.append("Several phrases were repeated.")
    if missing and not personal:
        notes.append("Not mentioned: " + ", ".join(missing[:4]) + ".")
    return AnswerEval(scores={k: round(v, 1) for k, v in scores.items()}, overall=round(overall, 1), covered=covered, missing=missing,
                      applicable=applicable, notes=notes,
                      metrics={"word_count": n, "sentences": len(sents), "avg_sentence_words": round(avg_len, 1), "seconds": round(secs, 1),
                               "wpm": round(wpm), "fillers": fillers, "hedges": hedges, "repeated_trigram_ratio": round(rep_ratio, 3),
                               "structure_markers": struct, "star": star if personal else None, "timed": duration_s is not None})


def probe(*, category: str, missing: list[str], follow_ups: list[str], knowledge_key: str | None, seniority: str = "senior",
          asked: set[str] | None = None) -> str | None:
    """The interviewer's next probing question for a mock interview."""
    asked = asked or set()
    topic = kb.TOPIC_BY_KEY.get(knowledge_key or "")
    options: list[str] = []
    if missing and category not in ("hr",):
        options.append(f"You did not mention {missing[0]}. How does that fit into your answer?")
    if seniority in ("executive", "cxo", "vp") and topic and topic.executive:
        options.append("What is the business impact of that, in terms of risk and cost?")
    if seniority in ("senior", "architect", "director") and topic and topic.tradeoffs:
        options.append("What trade-off did you accept with that approach, and why?")
    options += follow_ups
    if topic:
        options += topic.follow_ups
    if category in ("behavioral", "leadership"):
        options += ["What would you do differently next time?", "What was your own contribution, as distinct from the team's?"]
    return next((o for o in options if o not in asked), None)


# ----------------------------------------------------------------------------- reports and plans

ADVICE = {
    "correctness": "Rehearse the core points for each weak topic until you can state them without notes.",
    "relevance": "Answer the question asked in the first sentence, then support it.",
    "clarity": "Use a visible structure: a one-line answer, two or three points, then the result.",
    "duration": "Practise to a timer so answers land between one and two and a half minutes.",
    "repetition": "Plan the closing sentence in advance so you stop instead of repeating a point.",
    "leadership": "Make your own decisions and their outcomes explicit, and include the people dimension.",
    "communication": "Slow down slightly and replace filler words with a pause.",
}


def build_report(evals: list[dict[str, Any]], *, mode: str = "mock", config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Aggregate per-answer evaluations into a coaching report.

    Each item: {"index", "category", "topic", "knowledge_key", "eval": AnswerEval dict, "question_id"}.
    """
    answered = [e for e in evals if e["eval"]["metrics"].get("word_count", 0) >= 5]
    dims: dict[str, list[float]] = {d: [] for d in DIMENSIONS}
    for e in answered:
        for d in e["eval"].get("applicable", DIMENSIONS):
            dims[d].append(float(e["eval"]["scores"][d]))
    avg = {d: round(sum(v) / len(v), 1) if v else None for d, v in dims.items()}
    present = {d: v for d, v in avg.items() if v is not None}
    overall = round(sum(present[d] * WEIGHTS[d] for d in present) / sum(WEIGHTS[d] for d in present), 1) if present else 0.0
    missing: dict[str, int] = {}
    by_topic: dict[str, list[float]] = {}
    for e in answered:
        for k in e["eval"].get("missing", [])[:6]:
            missing[k] = missing.get(k, 0) + 1
        by_topic.setdefault(e.get("topic") or "general", []).append(float(e["eval"]["overall"]))
    topic_avg = {t: round(sum(v) / len(v), 1) for t, v in by_topic.items()}
    weak_dims = sorted([d for d, v in present.items() if v < 70], key=lambda d: present[d])
    weak_topics = sorted([t for t, v in topic_avg.items() if v < 70], key=lambda t: topic_avg[t])
    strengths = sorted([d for d, v in present.items() if v >= 80], key=lambda d: -present[d])
    readiness = "ready" if overall >= 80 else "nearly ready" if overall >= 65 else "needs practice"
    evidence = [{"answer": e["index"], "category": e.get("category"), "topic": e.get("topic"), "overall": e["eval"]["overall"],
                 "scores": e["eval"]["scores"], "metrics": {k: v for k, v in e["eval"]["metrics"].items() if k != "star"},
                 "covered": e["eval"].get("covered", []), "missing": e["eval"].get("missing", []), "notes": e["eval"].get("notes", [])}
                for e in evals]
    return {
        "overall": overall, "scores": avg, "readiness": readiness, "answers": len(evals), "answered": len(answered),
        "skipped": len(evals) - len(answered), "strengths": strengths, "weak_dimensions": weak_dims, "weak_topics": weak_topics,
        "topic_scores": topic_avg, "missing_topics": [k for k, _ in sorted(missing.items(), key=lambda kv: -kv[1])][:12],
        "advice": [{"dimension": d, "score": present[d], "advice": ADVICE[d]} for d in weak_dims], "evidence": evidence, "mode": mode,
        "method": ("Scores are computed from the answers given in this session: coverage of expected points, structure, length against a target "
                   "window, repeated phrases, filler words and ownership language. They indicate practice progress, not an interview outcome."),
        "sample_size": len(answered),
    }


SCHEDULE = [1, 3, 7, 14]


def build_plan(report: dict[str, Any], *, today: date, questions: list[dict[str, Any]] | None = None, daily_minutes: int = 30) -> dict[str, Any]:
    """Practice plan: drills for weak dimensions, topic reviews for missed points and question repeats, spaced over two weeks."""
    items: list[dict[str, Any]] = []
    for d in report.get("weak_dimensions", [])[:4]:
        items.append({"kind": "drill", "topic": d, "prompt": ADVICE[d], "minutes": 10})
    for t in report.get("weak_topics", [])[:5]:
        items.append({"kind": "topic_review", "topic": t, "prompt": f"Review and rehearse the key points for {t.replace('_', ' ')}.", "minutes": 15})
    for k in report.get("missing_topics", [])[:6]:
        items.append({"kind": "drill", "topic": k, "prompt": f"Explain {k} in under a minute, with one example of when it matters.", "minutes": 5})
    weak_answers = sorted([e for e in report.get("evidence", []) if e["overall"] < 70], key=lambda e: e["overall"])[:8]
    qmap = {q["index"]: q for q in (questions or [])}
    for e in weak_answers:
        q = qmap.get(e["answer"])
        if q:
            items.append({"kind": "question", "topic": q.get("topic") or "general", "prompt": q["text"], "question_id": q.get("question_id"),
                          "minutes": 5, "last_score": e["overall"]})
    if not items:
        items.append({"kind": "drill", "topic": "maintenance", "prompt": "Rehearse two high-priority questions aloud to keep answers fresh.", "minutes": 10})
    out = []
    for i, it in enumerate(items):
        first = SCHEDULE[0] if i < 4 else SCHEDULE[1] if i < 9 else SCHEDULE[2]
        out.append({**it, "due_on": (today + timedelta(days=first)).isoformat(), "interval_days": first, "ease": 2.3, "repetitions": 0})
    daily: dict[str, list[int]] = {}
    for idx, it in enumerate(out):
        daily.setdefault(it["due_on"], []).append(idx)
    return {"items": out, "daily": [{"date": d, "items": ix, "minutes": sum(out[i]["minutes"] for i in ix)} for d, ix in sorted(daily.items())],
            "daily_minutes_target": daily_minutes, "review_intervals_days": SCHEDULE,
            "next_session": {"suggested_on": (today + timedelta(days=SCHEDULE[1])).isoformat(),
                             "focus": (report.get("weak_topics") or report.get("weak_dimensions") or ["maintenance"])[:3]}}


def reschedule(*, interval_days: int, ease: float, repetitions: int, score: float, today: date) -> dict[str, Any]:
    """Spaced repetition update after a practice attempt (score 0-100)."""
    if score >= 80:
        repetitions += 1
        interval = SCHEDULE[min(repetitions, len(SCHEDULE) - 1)] if repetitions < len(SCHEDULE) else round(interval_days * ease)
        ease = min(3.0, ease + 0.1)
        status = "mastered" if repetitions >= 4 else "due"
    elif score >= 60:
        interval, status = max(2, round(interval_days * 1.2)), "due"
    else:
        repetitions, interval, ease, status = 0, 1, max(1.3, ease - 0.2), "due"
    return {"interval_days": int(interval), "ease": round(ease, 2), "repetitions": repetitions, "due_on": today + timedelta(days=int(interval)),
            "status": status}


def readiness(reports: list[dict[str, Any]], library: dict[str, int]) -> dict[str, Any]:
    """Readiness summary across sessions. ``library`` = counts of questions by practice status."""
    if not reports:
        return {"level": "not assessed", "overall": None, "sessions": 0, "trend": None, "library": library,
                "method": "No practice session has been scored yet."}
    scores = [r["overall"] for r in reports]
    latest = scores[-1]
    trend = round(scores[-1] - scores[0], 1) if len(scores) > 1 else None
    practised = sum(v for k, v in library.items() if k != "new")
    total = sum(library.values()) or 1
    level = "ready" if latest >= 80 and practised / total >= 0.3 else "nearly ready" if latest >= 65 else "needs practice"
    return {"level": level, "overall": latest, "sessions": len(reports), "trend": trend, "library": library,
            "practised_share": round(practised / total, 3),
            "method": "Latest session score, change since the first session and the share of library questions practised. Sample size: "
                      f"{len(reports)} session(s)."}
