"""Understanding what an interviewer said: vocabulary correction, question detection, follow-up
resolution, adaptive utterance boundaries and contradiction checks.

All of this is rule based and runs locally. Transcript text is untrusted: it is analysed, never obeyed.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from . import knowledge as kb
from .safety import screen

# ----------------------------------------------------------------------------- vocabulary

# (pattern, replacement). Ordered: longer / more specific first. Patterns are matched case-insensitively.
_VOCAB: list[tuple[str, str]] = [
    (r"\b(?:as your|azur|a zure|azore|asure|ajure|azhar)\b(?=\s+(?:cloud|ad\b|active directory|devops|sql|portal|front door|policy|monitor|functions?|kubernetes|region|regions|subscription|landing|migrate|site recovery|firewall|storage|vm|vms|virtual|app service|architecture|environment|high availability|ha\b|dr\b|platform|services?|infrastructure|tenant))", "Azure"),
    (r"\b(?:azur|azore|asure|ajure)\b", "Azure"),
    (r"\ba\.? ?w\.? ?s\.?(?=\W|$)", "AWS"),
    (r"\bg\.? ?c\.? ?p\.?(?=\W|$)", "GCP"),
    (r"\b(?:cuber ?net(?:es|ties|ees)|kuber ?net(?:ties|ees|is)|cooper ?net(?:ties|es)|cube ?er ?net(?:es|ties)|kubernet(?:ties|ees)|k eight s|k 8 s)\b", "Kubernetes"),
    (r"\bterra ?form\b", "Terraform"),
    (r"\b(?:r\.? ?t\.? ?o\.?|are tee oh|are tio|ar tio|artio|r tio)(?=\W|$)", "RTO"),
    (r"\b(?:r\.? ?p\.? ?o\.?|are pee oh|are pio|ar pio|arpio|r pio)(?=\W|$)", "RPO"),
    (r"\bs\.? ?l\.? ?a\.?s?(?=\W|$)", "SLA"),
    (r"\bs\.? ?l\.? ?o\.?s?(?=\W|$)", "SLO"),
    (r"\b(?:fin ?ops|phin ?ops|fin-ops)\b", "FinOps"),
    (r"\bdev ?sec ?ops\b", "DevSecOps"),
    (r"\bdev ?ops\b", "DevOps"),
    (r"\b(?:a\.? ?i\.? ?ops|ai-ops)\b", "AIOps"),
    (r"\bi\.? ?t\.? ?s\.? ?m\.?(?=\W|$)", "ITSM"),
    (r"\bi\.? ?t\.? ?i\.? ?l\.?(?=\W|$)", "ITIL"),
    (r"\bc\.? ?i\.? ?(?:/|slash|and)? ?c\.? ?d\.?(?=\W|$)", "CI/CD"),
    (r"\b(?:v ?net|vee net)s?\b", "VNet"),
    (r"\bv\.? ?p\.? ?c\.?(?=\W|$)", "VPC"),
    (r"\bfive[ -]?(?:oh|o|zero)[ -]?two\b|\b5 0 2\b", "502"),
    (r"\bfive[ -]?(?:oh|o|zero)[ -]?four\b|\b5 0 4\b", "504"),
    (r"\bfive[ -]?(?:oh|o|zero)[ -]?three\b|\b5 0 3\b", "503"),
    (r"\bsequel server\b", "SQL Server"),
    (r"\bmy ?sequel\b", "MySQL"),
    (r"\bpost ?gres(?: ?q ?l| sequel)?\b", "PostgreSQL"),
    (r"\bh\.? ?a\.? ?(?:and|/|slash)? ?d\.? ?r\.?(?=\W|$)", "HA/DR"),
    (r"\bi\.? ?a\.? ?c\.?(?=\W|$)", "IaC"),
    (r"\binfrastructure as a code\b", "infrastructure as code"),
    (r"\bp ?(?:and|n|&) ?l\b", "P&L"),
    (r"\br\.? ?c\.? ?a\.?(?=\W|$)", "RCA"),
    (r"\bm\.? ?t\.? ?t\.? ?r\.?(?=\W|$)", "MTTR"),
    (r"\ba\.? ?k\.? ?s\.?(?=\W|$)", "AKS"),
    (r"\be\.? ?k\.? ?s\.?(?=\W|$)", "EKS"),
    (r"\bg\.? ?k\.? ?e\.?(?=\W|$)", "GKE"),
    (r"\bservice ?now\b", "ServiceNow"),
    (r"\bexpress ?route\b", "ExpressRoute"),
    (r"\bfront ?door\b", "Front Door"),
    (r"\bload ?balance?r\b", "load balancer"),
    (r"\bfail ?over\b", "failover"),
    (r"\bfail ?back\b", "failback"),
    (r"\bmulti ?cloud\b", "multi-cloud"),
    (r"\bmicro ?services\b", "microservices"),
    (r"\bfin ops\b", "FinOps"),
]
_VOCAB_RE = [(re.compile(p, re.I), r) for p, r in _VOCAB]
_PLURAL = {"SLA", "SLO", "VNet"}  # terms whose pattern also accepts a plural "s"
TECH_TERMS = sorted({r for _, r in _VOCAB})


def correct_vocabulary(text: str) -> tuple[str, list[dict[str, str]]]:
    """Fix common speech-recognition errors for technical vocabulary. Returns (text, corrections)."""
    fixes: list[dict[str, str]] = []
    for pat, rep in _VOCAB_RE:
        def sub(mm: re.Match[str], rep: str = rep) -> str:
            heard = mm.group(0)
            # "SLOs", "SLAs", "VNets": the plural the speaker used is kept, only the spelling is fixed
            out = rep + "s" if rep in _PLURAL and heard.rstrip(". ").lower().endswith("s") else rep
            if heard != out:
                fixes.append({"heard": heard, "corrected": out})
            return out

        text = pat.sub(sub, text)
    return text, fixes


# ----------------------------------------------------------------------------- language

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_MR_WORDS = re.compile(r"(आहे|आहेत|काय|कसे|कसा|कशी|आणि|नाही|तुम्ही|सांगा|तुमच्या|तुमचा|मला|होते|केले|कसं)")
_HI_WORDS = re.compile(r"(है|हैं|क्या|कैसे|और|नहीं|आप|बताइए|बताएं|क्यों|आपने|किया|था|थी|कीजिए)")
_HINGLISH = re.compile(r"\b(kya|kaise|kaisa|kyun|kyon|kyu|batao|bataiye|batayein|aap|aapne|aapka|aapki|hai|hain|kiya|karte|karenge|samjhao|samjhaiye|matlab|agar|toh|phir|uske baad|"
                       r"kaun|kab|kahan|kitna|kitne|thoda|zara|accha|theek|haan|nahi|nahin|hoga|hota|karna|kuch|iske|uska|mein|ke liye|ke baare)\b", re.I)
_MR_ROMAN = re.compile(r"\b(kay|kasa|kase|kashi|kashe|sanga|ahe|ahet|tumhi|tumcha|tumchya|mhanje|nantar|kiti|kuthe|kadhi|kela|kele|zala|mala|amhi|"
                       r"karta|karto|karte ka|konta|kontya|aahe)\b", re.I)

Language = Literal["en", "hi", "mr", "hinglish"]


def detect_language(text: str) -> Language:
    if _DEVANAGARI.search(text):
        return "mr" if len(_MR_WORDS.findall(text)) > len(_HI_WORDS.findall(text)) else "hi"
    words = max(1, len(text.split()))
    hing, mr = len(_HINGLISH.findall(text)), len(_MR_ROMAN.findall(text))
    if mr >= 2 and mr > hing:
        return "mr"
    if hing >= 2 or hing / words > 0.15:
        return "hinglish"
    return "en"


# ----------------------------------------------------------------------------- detection

_INTERROG = (r"what|what's|whats|why|how|when|where|which|who|whom|whose|can you|could you|would you|will you|do you|did you|"
             r"have you|has your|are you|were you|is there|is it|are there|should|shall we|may i ask|what all|how come")
# speech has no punctuation and starts with fillers: "so basically what is your RPO"
_INTERROG_RE = re.compile(rf"^\W*(?:so|and|okay|ok|right|now|also|then|but|well|alright|fine|great|sure|good|yes|no|hmm|um|uh|basically|actually|"
                          rf"firstly|first|secondly|next|see|look|you know|i mean|tell me|,|\s)*\b({_INTERROG})\b", re.I)
_EMBEDDED_RE = re.compile(r"(?:,|\bso\b|\bthen\b|\band\b|\bnow\b)\s*(?:how|what|why|where|when|which|who)\s+"
                          r"(?:will|would|do|does|did|can|could|should|are|is|was|were|have|has|might)\b", re.I)
# glosses let the English knowledge matcher see the topic of Hindi, Marathi and Hinglish questions
_GLOSS: list[tuple[re.Pattern[str], str]] = [(re.compile(p, re.I), g) for p, g in [
    (r"टीम|संघ|\bteam\b", "team"), (r"नेतृत्व|netritva|netrutva", "leadership"), (r"सांभाळ|संभाल|sambhal|sambhaal|sambhal", "manage team leadership"),
    (r"माइग्रेशन|मायग्रेशन|स्थलांतर|sthalantar", "migration"), (r"सुरक्षा|suraksha", "security"), (r"खर्च|लागत|kharch|kharcha|laagat|lagat", "cloud cost"),
    (r"आउटेज|बंद पड|band pad|outage", "production outage"), (r"ग्राहक|grahak|customer", "customer escalation"), (r"क्लाउड", "cloud"),
    (r"अज़ूर|अझूर|एज़्योर|अजूर", "Azure"), (r"आपदा|आपत्ती|disaster", "disaster recovery"), (r"उपलब्धता|uplabdhata", "high availability"),
    (r"समस्या निवारण|troubleshoot", "troubleshoot"), (r"विक्रेता|vendor", "vendor"), (r"अनुपालन|compliance", "compliance governance"),
]]
_PERSONAL_INDIC = re.compile(r"(आपने|तुम्ही .{0,40}(केले|केलं|सांभाळ)|aapne|apne|tumhi .{0,40}(kela|kele|sambhal))", re.I)


def gloss(text: str) -> str:
    """Append English topic words for recognised Hindi, Marathi and Hinglish terms (for topic matching only)."""
    extra = [g for pat, g in _GLOSS if pat.search(text)]
    return f"{text} [{' '.join(extra)}]" if extra else text


_IMPLIED_RE = re.compile(
    r"\b(tell me|tell us|walk me through|walk us through|walk through|take me through|talk me through|describe|explain|talk about|speak about|"
    r"compare|contrast|differentiate|define|list the|"
    r"give me an example|give an example|give us an example|share (?:an|a|your|some)|elaborate|help me understand|let'?s discuss|"
    r"i(?:'d| would) like to (?:hear|know|understand)|i(?: am|'m) curious|i want(?:ed)? to (?:know|understand)|i am interested in (?:how|what|your)|"
    r"kindly (?:tell|explain|share|elaborate)|please (?:tell|explain|share|describe|elaborate|walk)|brief me|outline|summari[sz]e|"
    r"your (?:view|views|thoughts|take|approach|experience) (?:on|with|about|to)|thoughts on|let me know how|interested to (?:know|hear))\b", re.I)
_INDIC_Q = re.compile(r"(क्या|कैसे|क्यों|कब|कहाँ|कौन|बताइए|बताएं|समझाइए|काय|कसे|कसा|का\b|सांगा|कधी|कुठे|किती)|"
                      r"\b(kya|kaise|kaisa|kyun|kyon|kyu|kab|kahan|kaun|kitna|kitne|batao|bataiye|batayein|samjhao|samjhaiye|"
                      r"kay|kasa|kase|kashi|kashe|sanga|kiti|kuthe|kadhi|konta|kontya)\b", re.I)
_FOLLOWUP_RE = re.compile(
    r"^\W*(?:and|so|ok|okay|but|right|hmm|,|\s)*\b(why|why not|why so|why that|how so|how come|and then|then what|what next|what happened next|"
    r"what happened then|what happened after that|what about|how about|can you elaborate|could you elaborate|elaborate|go on|"
    r"such as|for example|for instance|meaning|really|and the (?:cost|result|outcome|impact)|what was the (?:result|outcome|impact|root cause)|"
    r"how did (?:it|that) (?:go|end|turn out)|what did you (?:do|learn) (?:next|then|from (?:it|that))|and (?:after|before) that|"
    r"kyun|kyon|phir|phir kya|uske baad|aur|nantar|pudhe kay|ka)\b", re.I)
_PRONOUN_ONLY = re.compile(r"\b(it|that|this|those|these|they|them|there|then|the same|such)\b", re.I)
# "And how do you keep the cost under control?" continues the discussion even though it names no subject of its own
_CONTINUATION_RE = re.compile(r"^\W*(?:and|so|but|then|also|ok|okay|right|now)\b[\s,]", re.I)
_SPLIT_RE = re.compile(
    rf"(?<=[?])\s+|;\s+|\s+(?:and also|and secondly|secondly|also,|additionally,|on top of that,|plus,)\s+|"
    rf",?\s+and\s+(?=(?:{_INTERROG}|tell me|walk me|describe|explain)\b)|,\s+(?=(?:{_INTERROG})\b[^,]{{12,}}\?)", re.I)

_PERSONAL_RE = re.compile(r"\b(tell me about a time|tell us about a time|describe a (?:time|situation)|give (?:me |us )?an example|have you ever|"
                          r"your experience (?:with|in|of)|a time (?:when|you)|an occasion|in your (?:career|current role|previous role|last role)|"
                          r"what did you do|how did you (?:handle|manage|deal|resolve|lead|build|fix)|your (?:biggest|greatest|proudest|most) |"
                          r"you(?:'ve| have) (?:led|managed|handled|built|delivered)|"
                          r"(?:incident|outage|escalation|project|program(?:me)?|migration|transformation|situation|conflict|challenge|decision|failure|"
                          r"mistake|team|customer|client) (?:that |which )?you (?:personally )?(?:handled|led|managed|resolved|delivered|faced|owned|"
                          r"ran|turned around|recovered|made|built|inherited)|apne|aapne)\b", re.I)
_TROUBLE_RE = re.compile(
    r"\b(troubleshoot\w*|debug\w*|diagnos\w*|what (?:do|would|will) you check|how (?:do|would|will) you (?:investigate|isolate|find (?:the )?(?:cause|source|leak)|catch it)|"
    r"not working|is down|went down|goes down unexpectedly|keeps? (?:failing|crashing|restarting|dropping|growing)|"
    r"(?:seeing|getting|get|gets|report(?:s|ing)?|return(?:s|ing|ed)?|throw(?:s|ing)?) .{0,40}(?:errors?|timeouts?|50[0-4])|"
    r"\b50[0-4]\b|bad gateway|gateway timeouts?|timing out|crashloop\w*|cannot (?:connect|reach|resolve)|can't (?:connect|reach)|"
    r"unreachable|stuck in|not ?ready|access denied|did not (?:fire|add|come back)|has become slow|fills? up|what might have gone wrong|"
    r"how do you (?:diagnose|approach it))\b", re.I)
_DESIGN_RE = re.compile(r"\b(how (?:do|would|will|should) (?:you|we|i) (?:design|architect|plan|structure|approach|set up|build)|"
                        r"design (?:a|an|the|for)|architecture for|strategy for|approach to)\b", re.I)
_SCENARIO_RE = re.compile(r"\b(what would you do|what will you do|how would you (?:handle|respond|react|deal|approach|manage)|suppose|imagine|"
                          r"let'?s say|assume (?:that )?|if (?:a|the|your|you|we|our) .{3,80}(?:what|how)|in a situation where|scenario)\b", re.I)
_HR_RE = re.compile(r"\b(notice period|how soon (?:can|could) you join|when can you join|joining date|salary|compensation expectations?|\bctc\b|"
                    r"(?:salary|compensation) package|expected pay|relocat\w*|regular travel|why (?:are you|do you want to) (?:leaving|leave|looking)|"
                    r"in five years|provide references|references from|work (?:authori[sz]ation|permit|visa)|right to work|"
                    r"(?:office, hybrid|hybrid or remote|remote working|work from (?:home|office))|other offers|interviewing elsewhere|"
                    r"questions (?:do you have )?for (?:us|me)|look for in an employer|career history)\b", re.I)
_EXEC_RE = re.compile(r"\b(strategy|strategic|vision|board|three[- ]year|five[- ]year|business plan|market|investors?|portfolio|"
                      r"operating model|where is .{3,40} heading|position ourselves|acquisition|merger)\b", re.I)
_LEAD_RE = re.compile(r"\b(lead|leader|leadership|team|manage|manager|hire|hiring|attrition|retention|motivat|conflict|delegate|"
                      r"mentor|coach|culture|underperform|stakeholder)\b", re.I)
_FORMAT_HINTS: list[tuple[str, re.Pattern[str]]] = [
    ("architecture_diagram", re.compile(r"\b(draw|diagram|whiteboard|sketch|architecture (?:diagram|picture)|high[- ]level design)\b", re.I)),
    ("short_30_40", re.compile(r"\b(in one line|in a sentence|very briefly|in short|one[- ]liner|quickly(?=,))\b", re.I)),
    ("short_60_75", re.compile(r"\b(briefly|in brief|short answer|in a nutshell|summari[sz]e|high level)\b", re.I)),
    ("technical_deep_dive", re.compile(r"\b(in detail|deep dive|go deep|technically|under the hood|step by step|in depth)\b", re.I)),
]


class Detected(BaseModel):
    text: str
    resolved_text: str
    kind: Literal["explicit", "implied", "follow_up"]
    category: Literal["behavioral", "leadership", "troubleshooting", "scenario", "hr", "executive", "technical", "general"]
    personal: bool = False
    topic_keys: list[str] = Field(default_factory=list)
    part_index: int = 0
    parts_total: int = 1
    language: Language = "en"
    confidence: float = 0.8
    needs_clarification: bool = False
    clarification: str = ""
    format_hint: str | None = None
    seen_before: bool = False
    corrections: list[dict[str, str]] = Field(default_factory=list)
    injection_flags: list[dict[str, Any]] = Field(default_factory=list)


class ConversationState(BaseModel):
    """Short-term context of the current discussion. Lives only for the session."""

    application_id: str = ""
    turn_no: int = 0
    topic_keys: list[str] = Field(default_factory=list)
    last_question: str = ""
    last_category: str = ""
    last_case_id: str | None = None
    architecture: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    choices: list[str] = Field(default_factory=list)
    answers: list[dict[str, Any]] = Field(default_factory=list)  # summaries: turn, topic, format, points (no transcript)
    open_issues: list[str] = Field(default_factory=list)
    claims: dict[str, str] = Field(default_factory=dict)
    asked: list[str] = Field(default_factory=list)  # normalised question hashes

    def summary(self) -> dict[str, Any]:
        return {"turn_no": self.turn_no, "topic_keys": self.topic_keys, "architecture": self.architecture[-6:],
                "constraints": self.constraints[-6:], "choices": self.choices[-6:], "open_issues": self.open_issues[-6:],
                "claims": self.claims, "answered": len(self.answers)}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9\u0900-\u097F]+", " ", text.lower()).strip()


def split_questions(text: str) -> list[str]:
    parts = [p.strip(" ,;") for p in _SPLIT_RE.split(text) if p and p.strip(" ,;")]
    out: list[str] = []
    for p in parts:
        # sentences that are not questions are dropped later; keep order
        for s in re.split(r"(?<=[.!])\s+(?=[A-Z\u0900-\u097F])", p):
            if s.strip():
                out.append(s.strip())
    return out


def is_question(sentence: str) -> tuple[bool, str]:
    s = sentence.strip()
    if len(_norm(s).split()) < 1:
        return False, ""
    if s.endswith("?") or _INTERROG_RE.search(s) or _EMBEDDED_RE.search(s):
        return True, "explicit"
    if _IMPLIED_RE.search(s):
        return True, "implied"
    if _INDIC_Q.search(s):
        return True, "explicit"
    return False, ""


def classify(text: str, topic_keys: list[str]) -> tuple[str, bool]:
    personal = bool(_PERSONAL_RE.search(text) or _PERSONAL_INDIC.search(text))
    if _HR_RE.search(text):
        return "hr", personal
    if _TROUBLE_RE.search(text) and not personal and not _DESIGN_RE.search(text):
        return "troubleshooting", personal
    if personal:
        return ("leadership" if _LEAD_RE.search(text) else "behavioral"), True
    if _SCENARIO_RE.search(text):
        return "scenario", False
    if _EXEC_RE.search(text):
        return "executive", False
    if topic_keys:
        first = kb.TOPIC_BY_KEY[topic_keys[0]]
        if first.topic in ("leadership",):
            return "leadership", False
        return "technical", False
    if _LEAD_RE.search(text):
        return "leadership", False
    return "general", False


_FOLLOW_TEMPLATES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"what happened (?:next|then|after)|and then|then what|what next|phir|uske baad|nantar|pudhe", re.I),
     "What happened next in the situation just discussed ({ctx})?"),
    (re.compile(r"\bwhy not\b", re.I), "Why not the alternative, in the context of {ctx}?"),
    (re.compile(r"why did (?:it|that|this) happen|what caused (?:it|that|this)|what was the (?:root )?cause", re.I),
     "What was the cause in the situation just discussed ({ctx})?"),
    (re.compile(r"\b(why|kyun|kyon|how so|how come)\b", re.I), "Why was that the right approach, in the context of {ctx}?"),
    (re.compile(r"what about (?:the )?cost|and the cost|how about cost|cost\?", re.I), "What about cost in the context of {ctx}?"),
    (re.compile(r"what (?:was|were) the (?:result|outcome|impact)|how did (?:it|that) (?:go|end|turn out)|and the (?:result|outcome|impact)", re.I),
     "What was the outcome of the situation just discussed ({ctx})?"),
    (re.compile(r"root cause", re.I), "What was the root cause in the situation just discussed ({ctx})?"),
    (re.compile(r"elaborate|go on|such as|for example|for instance|meaning", re.I), "Please expand on the previous answer about {ctx}."),
    (re.compile(r"what about|how about", re.I), "{raw} (in the context of {ctx})"),
]


def detect_questions(text: str, state: ConversationState | None = None) -> list[Detected]:
    """Find the questions in an utterance. Returns one item per question, in spoken order."""
    corrected, fixes = correct_vocabulary(text)
    flags = screen(corrected)
    lang = detect_language(corrected)
    found: list[tuple[str, str]] = []
    asks: list[str] = []  # each question as it was put, before a preceding statement is folded into it
    context: list[str] = []
    for part in split_questions(corrected):
        ok, kind = is_question(part)
        if not ok:
            context.append(part)
            continue
        # "In one line, what is ...?" - a short lead-in says how to answer; it is not part of the question, but it is not noise
        asks.append(f"{context[-1]}, {part}" if context and len(context[-1].split()) <= 4 else part)
        if context and not kb.find_topics(gloss(part)) and len(part.split()) <= 14 and not _HR_RE.search(part) and (
                kb.find_topics(gloss(" ".join(context[-2:]))) or not _FOLLOWUP_RE.search(part)):
            # "We see 502 errors on the load balancer, how will you troubleshoot?" - the statement carries the subject
            part = f"{' '.join(context[-2:]).rstrip('. ')}, {part[0].lower()}{part[1:]}"
        context = []
        found.append((part, kind))
    out: list[Detected] = []
    first_topics: list[str] = []
    for i, (q, kind) in enumerate(found):
        topics = [t.key for t in kb.find_topics(gloss(q), prefer=state.topic_keys if state else None)]
        words = len(_norm(q).split())
        standalone = bool(_HR_RE.search(q) or _PERSONAL_RE.search(q))
        has_context = bool(i > 0 or (state and (state.topic_keys or state.last_question)))
        platform_named = any(t in kb.PLATFORM_TOPICS for t in topics)
        follow = not standalone and (
            (bool(_FOLLOWUP_RE.search(q)) and (words <= 9 or not topics)) or (words <= 2 and not topics)
            or (not topics and bool(_PRONOUN_ONLY.search(q)) and words <= 12)
            or (has_context and bool(_CONTINUATION_RE.search(q)) and words <= 14
                and all(t in kb.RESILIENCE_FAMILY and t not in kb.PLATFORM_TOPICS for t in topics)))
        resolved, needs, clar = q, False, ""
        if follow:
            # a follow-up inside one utterance refers to that utterance's first question, not to older context
            ctx_topics = first_topics if i > 0 else (state.topic_keys if state else [])
            ctx_q = found[0][0] if i > 0 else (state.last_question if state else "")
            if not ctx_q and not ctx_topics:
                needs, clar = True, "Could you tell me which point you would like me to expand on?"
            else:
                # name the design under discussion (the platform), not the last detail that was asked about
                ctx_main = next((k for k in ctx_topics if k in kb.PLATFORM_TOPICS), ctx_topics[0] if ctx_topics else None)
                label = kb.TOPIC_BY_KEY[ctx_main].title.lower() if ctx_main else f"the earlier question: {ctx_q.rstrip('?.')}"
                for pat, tpl in _FOLLOW_TEMPLATES:
                    if pat.search(q):
                        resolved = tpl.format(ctx=label, raw=q.rstrip("?. "))
                        break
                else:
                    resolved = f"{q.rstrip('?. ')} (in the context of {label})"
                extra = [t.key for t in kb.find_topics(gloss(q))]
                topics = list(dict.fromkeys([*extra, *ctx_topics]))[:3]
            kind = "follow_up"
        elif i > 0 and not topics and first_topics and _PRONOUN_ONLY.search(q):
            topics = first_topics[:2]
            resolved = f"{q.rstrip('?. ')} (regarding {kb.TOPIC_BY_KEY[first_topics[0]].title.lower()})"
        anchor = next((k for k in (state.topic_keys if state else []) if k in kb.PLATFORM_TOPICS), None)
        if (kind != "follow_up" and anchor and topics and anchor not in topics and not platform_named
                and any(t in kb.RESILIENCE_FAMILY for t in topics)):
            # stay with the platform already under discussion: "how would you replicate the data?" is about that design
            topics = [topics[0], anchor, *topics[1:]][:3]
        if i == 0:
            first_topics = topics
        category, personal = classify(gloss(q), topics)
        if kind == "follow_up" and i > 0 and out:
            category, personal = out[0].category, out[0].personal
        elif kind == "follow_up" and state and state.last_category and category in ("general", "technical"):
            category = state.last_category  # type: ignore[assignment]
            personal = category in ("behavioral",) or (state.last_case_id is not None)
        if category == "general" and not topics and words <= 3 and not needs:
            needs, clar = True, "Could you clarify what you would like to know?"
        hint = next((name for name, pat in _FORMAT_HINTS if pat.search(asks[i])), None)
        nq = _norm(resolved)
        out.append(Detected(
            text=q, resolved_text=resolved, kind=kind, category=category, personal=personal, topic_keys=topics, part_index=i,  # type: ignore[arg-type]
            parts_total=len(found), language=lang, confidence=0.9 if kind == "explicit" else 0.8 if kind == "implied" else 0.75,
            needs_clarification=needs, clarification=clar, format_hint=hint, seen_before=bool(state and nq in state.asked),
            corrections=fixes if i == 0 else [], injection_flags=flags if i == 0 else []))
    return out


# ----------------------------------------------------------------------------- session memory

_NUMW = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10, "fifteen": 15, "thirty": 30}
_UNIT_S = {"second": 1, "seconds": 1, "sec": 1, "secs": 1, "minute": 60, "minutes": 60, "min": 60, "mins": 60, "hour": 3600, "hours": 3600}
_CLAIM_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("rpo", re.compile(r"\bRPO\b[^.\n]{0,40}?(?:(\d+(?:\.\d+)?|zero|one|two|five|ten|fifteen|thirty)\s*(seconds?|secs?|minutes?|mins?|hours?)|(zero|near[- ]zero|no data loss))", re.I)),
    ("rto", re.compile(r"\bRTO\b[^.\n]{0,40}?(?:(\d+(?:\.\d+)?|zero|one|two|five|ten|fifteen|thirty)\s*(seconds?|secs?|minutes?|mins?|hours?)|(zero|near[- ]zero))", re.I)),
    ("team_size", re.compile(r"\bteam of (?:about |around |over |more than )?(\d{1,5})\b", re.I)),
    ("regions", re.compile(r"\b(\d|two|three|four|single|one)\s+regions?\b", re.I)),
]
_MODE = [("replication", "synchronous", re.compile(r"(?<!a)\bsynchronous(?:ly)?\b|\bsync replication\b", re.I)),
         ("replication", "asynchronous", re.compile(r"\basynchronous(?:ly)?\b|\basync\b", re.I)),
         ("pattern", "active-active", re.compile(r"\bactive[- ]active\b", re.I)),
         ("pattern", "active-passive", re.compile(r"\bactive[- ]passive\b|\bwarm standby\b|\bpilot light\b|\bcold standby\b", re.I))]
_ARCH = re.compile(r"\b(availability zones?|paired regions?|Front Door|Traffic Manager|load balancer|geo[- ]replication|failover groups?|"
                   r"hub[- ]and[- ]spoke|landing zone|AKS|EKS|GKE|Kubernetes|multi[- ]region|active[- ]active|warm standby|pilot light|"
                   r"read replicas?|CDN|WAF|API gateway|service mesh|message queue|event stream(?:ing)?)\b", re.I)
_CONSTRAINT = re.compile(r"\b(?:budget|must|cannot|can't|only|no more than|at most|within|regulat\w+|data residency|compliance|legacy|deadline|"
                         r"limited|constraint)\b[^.?!\n]{0,90}", re.I)


def extract_claims(text: str) -> dict[str, str]:
    claims: dict[str, str] = {}
    for key, pat in _CLAIM_PATTERNS:
        mm = pat.search(text)
        if not mm:
            continue
        if key in ("rpo", "rto"):
            if mm.group(3):
                claims[key] = "0s"
            else:
                num = mm.group(1).lower()
                n = float(_NUMW[num]) if num in _NUMW else float(num)
                claims[key] = f"{int(n * _UNIT_S[mm.group(2).lower()])}s"
        elif key == "regions":
            g = mm.group(1).lower()
            claims[key] = str({"single": 1, **_NUMW}.get(g, g))
        else:
            claims[key] = mm.group(1)
    for key, value, pat in _MODE:
        if pat.search(text):
            claims[key] = value if key not in claims or claims[key] == value else f"{claims[key]}+{value}"
    return claims


def find_contradictions(state: ConversationState, text: str) -> list[dict[str, str]]:
    """Statements in ``text`` that conflict with what was established earlier in the session."""
    new = extract_claims(text)
    out: list[dict[str, str]] = []
    for k, v in new.items():
        old = state.claims.get(k)
        if old and old != v and "+" not in v and "+" not in old:
            out.append({"key": k, "earlier": old, "now": v, "message": f"Earlier the {k.replace('_', ' ')} was {old}; this says {v}."})
    merged = {**state.claims, **new}
    if merged.get("rpo") == "0s" and merged.get("replication") == "asynchronous":
        out.append({"key": "rpo_vs_replication", "earlier": state.claims.get("replication", merged["replication"]), "now": "RPO 0s",
                    "message": "An RPO of zero conflicts with asynchronous replication, which can lose committed data."})
    return out


def update_state(state: ConversationState, question: Detected, *, answer_points: list[str], answer_text: str, fmt: str,
                 case_id: str | None = None, open_issue: str | None = None) -> ConversationState:
    """Fold a completed turn into the session context. Stores summaries, never the transcript."""
    state.turn_no += 1
    if question.topic_keys:
        state.topic_keys = list(dict.fromkeys([*question.topic_keys, *state.topic_keys]))[:4]
    state.last_question = question.resolved_text[:300]
    state.last_category = question.category
    state.last_case_id = case_id if case_id else (state.last_case_id if question.kind == "follow_up" else None)
    both = f"{question.resolved_text}\n{answer_text}"
    for mm in _ARCH.finditer(both):
        term = mm.group(0)
        if term.lower() not in {a.lower() for a in state.architecture}:
            state.architecture.append(term)
    for mm in _CONSTRAINT.finditer(question.text):
        c = mm.group(0).strip()
        if c not in state.constraints:
            state.constraints.append(c[:120])
    for k, v in extract_claims(answer_text).items():
        if k in ("replication", "pattern") and v not in state.choices:
            state.choices.append(f"{k}: {v}")
        state.claims.setdefault(k, v)
    state.answers.append({"turn": state.turn_no, "topics": question.topic_keys[:2], "format": fmt, "category": question.category,
                          "points": len(answer_points)})
    state.answers = state.answers[-50:]
    if open_issue and open_issue not in state.open_issues:
        state.open_issues.append(open_issue[:200])
    nq = _norm(question.resolved_text)
    if nq not in state.asked:
        state.asked.append(nq)
    state.asked = state.asked[-200:]
    state.architecture, state.constraints, state.choices = state.architecture[-20:], state.constraints[-20:], state.choices[-20:]
    return state


# ----------------------------------------------------------------------------- adaptive boundaries

_HANGING = {"and", "but", "so", "because", "or", "the", "a", "an", "of", "to", "in", "on", "with", "for", "that", "which", "if", "when",
            "how", "what", "is", "are", "was", "your", "you", "about", "like", "as", "then", "also", "aur", "ki", "ka", "ke", "toh"}


class BoundaryDetector:
    """Decides when a spoken question has ended, adapting the pause threshold to the speaker's pace."""

    def __init__(self, base_ms: float = 650.0, min_ms: float = 350.0, max_ms: float = 1600.0) -> None:
        self.base_ms, self.min_ms, self.max_ms = base_ms, min_ms, max_ms
        self._gap_ewma: float | None = None
        self._buf: list[str] = []
        self._last_end: float | None = None

    def threshold_ms(self) -> float:
        t = self.base_ms if self._gap_ewma is None else 2.4 * self._gap_ewma + 260.0
        text = " ".join(self._buf).strip()
        last = re.sub(r"[^\w]", "", text.split()[-1].lower()) if text.split() else ""
        if text.endswith("?"):
            t *= 0.7
        elif last in _HANGING or text.endswith(","):
            t *= 2.2
        return max(self.min_ms, min(self.max_ms, t))

    def feed(self, text: str, start_s: float, end_s: float, *, final: bool = False) -> list[str]:
        """Add a recognised segment. Returns the utterances completed *before* this segment, if any."""
        done: list[str] = []
        if self._last_end is not None and self._buf:
            gap_ms = max(0.0, (start_s - self._last_end) * 1000.0)
            if gap_ms >= self.threshold_ms():
                done.append(" ".join(self._buf).strip())
                self._buf = []
            else:
                self._gap_ewma = gap_ms if self._gap_ewma is None else 0.7 * self._gap_ewma + 0.3 * gap_ms
        if text.strip():
            self._buf.append(text.strip())
        self._last_end = end_s
        if final and self._buf:
            done.append(" ".join(self._buf).strip())
            self._buf = []
        return done

    def silence(self, now_s: float) -> list[str]:
        """Call on a timer: closes the utterance when the pause since the last segment exceeds the threshold."""
        if self._buf and self._last_end is not None and (now_s - self._last_end) * 1000.0 >= self.threshold_ms():
            text = " ".join(self._buf).strip()
            self._buf = []
            return [text]
        return []

    def pending(self) -> str:
        return " ".join(self._buf).strip()

    def reset(self) -> None:
        self._buf, self._last_end = [], None
